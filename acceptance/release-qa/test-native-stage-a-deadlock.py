"""Focused tests for the disposable MariaDB deadlock report sanitizer."""

import ast
import contextlib
import io
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock


PARSER = Path(__file__).with_name("native-stage-a-deadlock.py")
correlated_deadlock = runpy.run_path(str(PARSER))["correlated_deadlock"]
REPORT = """2026-12-03 15:41:13 40 [Note] InnoDB: Transactions deadlock detected, dumping detailed information.
2026-12-03 15:41:13 40 [Note] InnoDB:
*** (1) TRANSACTION:
TRANSACTION 101, ACTIVE 0 sec
MariaDB thread id 40, OS thread handle 0, query id 15 secret-user
SELECT 'patient-secret', 'password-secret' FOR UPDATE
*** WAITING FOR THIS LOCK TO BE GRANTED:
RECORD LOCKS space id 1 page no 4 n bits 72 index PRIMARY of table {q}private_schema{q}.{q}tabASIA Rx Handoff{q} trx id 101 lock_mode X locks rec but not gap waiting
Record lock, heap no 2 PHYSICAL RECORD: patient-secret
*** CONFLICTING WITH:
RECORD LOCKS space id 1 page no 4 n bits 72 index PRIMARY of table {q}private_schema{q}.{q}tabASIA Rx Handoff{q} trx id 102 lock mode S
*** (2) TRANSACTION:
TRANSACTION 102, ACTIVE 0 sec
MariaDB thread id 41, OS thread handle 0, query id 16
*** WAITING FOR THIS LOCK TO BE GRANTED:
RECORD LOCKS space id 1 page no 5 n bits 72 index parent of table {q}private_schema{q}.{q}tabDrug Prescription{q} trx id 102 lock mode S locks gap before rec waiting
2026-12-03 15:41:13 40 [Note] InnoDB: *** CONFLICTING WITH:
RECORD LOCKS space id 1 page no 5 n bits 72 index parent of table {q}private_schema{q}.{q}tabDrug Prescription{q} trx id 101 lock_mode X locks gap before rec
2026-12-03 15:41:13 40 [Note] InnoDB: *** WE ROLL BACK TRANSACTION (1)
""".format(q=chr(96))


class DeadlockReportTests(unittest.TestCase):
    def test_incomplete_cycle(self):
        incomplete = REPORT.replace("*** (2) TRANSACTION:", "omitted")
        self.assertEqual(correlated_deadlock(incomplete, 40), ("incomplete_cycle", None))

    def test_unrelated_report(self):
        self.assertEqual(correlated_deadlock(REPORT, 42), ("unrelated_request_sessions", None))

    def test_missing_or_inconsistent_victim_marker(self):
        for marker in ("", "*** WE ROLL BACK TRANSACTION (2)"):
            with self.subTest(marker=marker):
                text = REPORT.replace("*** WE ROLL BACK TRANSACTION (1)", marker)
                status, evidence = correlated_deadlock(text, 40)
                self.assertEqual(status, "correlated_victim_slot_unavailable")
                self.assertIsNone(evidence["victim_slot"])
                self.assertEqual(len(evidence["transactions"]), 2)

    def test_event_selection_rejects_ambiguous_victim(self):
        unrelated = REPORT.replace("thread id 40,", "thread id 90,").replace("thread id 41,", "thread id 91,")
        self.assertEqual(correlated_deadlock(unrelated + REPORT + unrelated, 40)[0], "correlated")
        self.assertEqual(correlated_deadlock(REPORT + unrelated + REPORT, 40), ("ambiguous_victim_events", None))
        self.assertEqual(correlated_deadlock("unrelated startup log", 40), ("missing_deadlock_event", None))

    def test_report_order_does_not_invent_missing_conflict(self):
        text = REPORT.replace("trx id 102 lock mode S", "trx id 999 lock mode S", 1)
        _, evidence = correlated_deadlock(text, 40)
        self.assertEqual(evidence["transactions"][0]["reported_conflicting_slots"], [])
        self.assertEqual(evidence["transactions"][1]["reported_conflicting_slots"], [1])

    def test_valid_cycle_and_redacted_cli(self):
        status, evidence = correlated_deadlock(REPORT, 40)
        self.assertEqual(status, "correlated")
        waiting, blocking = evidence["transactions"]
        self.assertEqual((waiting["session"], waiting["reported_conflicting_slots"]), (40, [2]))
        self.assertEqual((blocking["session"], blocking["reported_conflicting_slots"]), (41, [1]))
        self.assertEqual(waiting["locks"][0]["scope"], "record")
        self.assertEqual(waiting["locks"][1]["owner_transaction"], 102)
        self.assertEqual(blocking["locks"][0]["scope"], "gap")
        with tempfile.TemporaryDirectory() as directory:
            signal = Path(directory) / "victim"
            signal.write_text("40", encoding="ascii")
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-S", str(PARSER), str(signal)],
                input=REPORT, text=True, capture_output=True, check=True,
            )
        for value in ("SELECT", "FOR UPDATE", "patient-secret", "password-secret",
                      "secret-user", "private_schema", "PHYSICAL RECORD"):
            self.assertNotIn(value, result.stdout)
        self.assertIn('"owner_transaction": 102', result.stdout)
        self.assertEqual(result.stderr, "")


class ConflictCodeTests(unittest.TestCase):
    def setUp(self):
        # Execute the hosted hooks with controlled dependencies and no Bench site.
        source = Path(__file__).with_name("native-stage-a-functional.py")
        tree = ast.parse(source.read_bytes())
        names = {"maria_conflict_code", "diagnose_contention", "observe_request_session"}
        hooks = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name in names]
        self.conflict = type("QueryDeadlockError", (Exception,), {})
        self.original = Mock(return_value=object())
        self.signal = Mock()
        self.db = Mock()
        self.session = SimpleNamespace(id=40)
        self.execute_cmd = Mock(return_value=object())
        self.scope = dict(
            frappe=SimpleNamespace(QueryDeadlockError=self.conflict, db=self.db),
            request_session=self.session, deadlock_signal=self.signal,
            diagnose_authorized_draft=self.original, execute_cmd=self.execute_cmd,
        )
        exec(compile(ast.Module(body=hooks, type_ignores=[]), str(source), "exec"), self.scope)

    def diagnose(self, exception):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertIs(self.scope["diagnose_contention"](exception), self.original.return_value)
        self.original.assert_called_with(exception)
        return output.getvalue()

    def test_1020_reports_code_without_triggering_the_deadlock_observer(self):
        error = self.conflict("private wrapper content")
        error.__cause__ = RuntimeError(1020, "private SQL and credential")
        self.assertEqual(self.diagnose(error), "Stage A MariaDB conflict session=40 code=1020\n")
        self.signal.with_suffix.assert_not_called()

    def test_1213_signals_only_the_numeric_session_and_preserves_response(self):
        error = self.conflict("private wrapper content")
        error.__cause__ = RuntimeError(1213, "private SQL and credential")
        self.assertEqual(self.diagnose(error), "Stage A MariaDB conflict session=40 code=1213\n")
        self.signal.with_suffix.return_value.write_text.assert_called_once_with("40", encoding="ascii")
        self.signal.with_suffix.return_value.replace.assert_called_once_with(self.signal)

    def test_unexpected_or_missing_causes_do_not_expose_exception_arguments(self):
        for cause in (None, RuntimeError(), RuntimeError(1205, "private"), RuntimeError("1213", "private")):
            with self.subTest(cause=cause):
                error = self.conflict()
                error.__cause__ = cause
                self.assertEqual(self.diagnose(error), "Stage A MariaDB conflict session=40 code=unavailable\n")
        self.signal.with_suffix.assert_not_called()
        self.assertEqual(self.diagnose(ValueError("private raw value")), "")

    def test_request_observation_uses_only_read_only_session_metadata(self):
        self.db.sql.return_value = [("REPEATABLE-READ", 1, 45)]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertIs(self.scope["observe_request_session"]("guarded.method"), self.execute_cmd.return_value)
        self.db.sql.assert_called_once_with(
            "SELECT @@SESSION.transaction_isolation, @@SESSION.innodb_snapshot_isolation, CONNECTION_ID()"
        )
        self.execute_cmd.assert_called_once_with("guarded.method")
        self.assertEqual(output.getvalue(),
                         "Stage A request session 45 isolation=REPEATABLE-READ snapshot_isolation=1\n")
        self.assertEqual(self.session.id, 45)


if __name__ == "__main__":
    unittest.main()
