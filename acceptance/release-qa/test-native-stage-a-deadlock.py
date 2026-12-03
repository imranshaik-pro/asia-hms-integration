"""Focused tests for the disposable MariaDB deadlock report sanitizer."""

from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest


PARSER = Path(__file__).with_name("native-stage-a-deadlock.py")
correlated_deadlock = runpy.run_path(str(PARSER))["correlated_deadlock"]
REPORT = """------------------------
LATEST DETECTED DEADLOCK
------------------------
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
*** WE ROLL BACK TRANSACTION (1)
------------
TRANSACTIONS
------------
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

    def test_valid_cycle_and_redacted_cli(self):
        status, evidence = correlated_deadlock(REPORT, 40)
        self.assertEqual(status, "correlated")
        waiting, blocking = evidence["transactions"]
        self.assertEqual((waiting["session"], waiting["waits_for_slot"]), (40, 2))
        self.assertEqual((blocking["session"], blocking["waits_for_slot"]), (41, 1))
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


if __name__ == "__main__":
    unittest.main()
