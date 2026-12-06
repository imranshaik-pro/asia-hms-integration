"""Test the actual independent-case collector without loading Frappe."""

import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import date
import importlib.util
import json
import io
from pathlib import Path
from threading import Barrier
from traceback import walk_tb
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from native_stage_a_diagnostics import (Probe, ProbeFailure, RequiredResponseError, inject_late_validation, native_failure_detail,
                                        observe_native_requests, response_detail)


ROOT = Path(__file__).resolve().parent
SECRET = "SYNTHETIC_PRIVATE_VALUE"


def functions():
    source = ROOT / "native-stage-a-functional.py"
    tree = ast.parse(source.read_bytes(), filename=str(source))
    names = {"required_message", "run_independent_cases"}
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    scope = {"Path": Path, "walk_tb": walk_tb, "RequiredResponseError": RequiredResponseError}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), scope)
    return scope["required_message"], scope["run_independent_cases"]


class DiagnosticsTests(unittest.TestCase):
    def test_collector_retains_safe_response_and_continues_without_leaking_assertion(self):
        required, collect = functions()
        reached = []

        def failed_http():
            required((403, {"exc_type": "PermissionError", "exception": "ValueError: " + SECRET,
                            "message": {"patient": SECRET}}), SECRET)

        def failed_assertion():
            raise AssertionError(SECRET)

        with redirect_stdout(io.StringIO()) as log:
            with self.assertRaises(AssertionError) as caught:
                collect((("consultation request", failed_http), ("registration assertion", failed_assertion),
                         ("independent follow-up", lambda: reached.append(True))))
        output = log.getvalue()
        self.assertIn('"httpStatus": 403', output)
        self.assertIn('"nativeException": "PermissionError"', output)
        self.assertIn('"expectedStatus": 200', output)
        self.assertIn('"reason": "actor-or-permission"', output)
        self.assertNotIn(SECRET, output + str(caught.exception))
        self.assertEqual(reached, [True])

    def test_probe_state_reports_counts_and_equality_without_row_ids(self):
        _, collect = functions()

        def attempt():
            with Probe("consultation").collect() as probe:
                probe.at("concurrent-first")
                probe.baseline = {"invoice": ("prior",), "payment": ()}
                probe.snapshot = lambda: {"invoice": ("prior", SECRET), "payment": ()}
                probe.observe("concurrent-first", (417, {"exc_type": "ValidationError"}))
                probe.observe("concurrent-second", (500, {"exc_type": "QueryDeadlockError"}))
                probe.at("concurrent-first")
                probe.require(False, actual=SECRET)

        with redirect_stdout(io.StringIO()) as log:
            with self.assertRaises(AssertionError):
                collect((("consultation probe", attempt),))
        output = log.getvalue()
        self.assertIn('"scenario": "consultation"', output)
        self.assertIn('"checkpoint": "concurrent-first"', output)
        self.assertIn('"checkpoint": "concurrent-second"', output)
        self.assertIn('"nativeException": "QueryDeadlockError"', output)
        self.assertIn('"invoice": {"after": 2, "before": 1, "unchanged": false}', output)
        self.assertIn('"payment": {"after": 0, "before": 0, "unchanged": true}', output)
        self.assertNotIn(SECRET, output)

    def test_unknown_exception_and_unsafe_status_are_discarded(self):
        detail = response_detail((SECRET, {"exc_type": SECRET, "exception": SECRET, "message": SECRET}))
        self.assertEqual(detail, {"httpStatus": None, "nativeException": "unclassified",
                                  "reason": "unclassified", "messageIsObject": False})

    def test_known_reason_is_mapped_to_a_fixed_code(self):
        detail = response_detail((403, {
            "exc_type": "PermissionError",
            "exception": "frappe.exceptions.PermissionError: Use the guarded consultation draft operation.",
        }))
        self.assertEqual(detail["reason"], "generic-insert-guard")


    def test_identity_result_only_contains_allowlisted_decision_codes(self):
        detail = response_detail((200, {"message": {"action": "review", "reason": "possible-duplicate",
                                                   "patient_id": SECRET, "phone": SECRET}}))
        self.assertEqual((detail["decisionAction"], detail["decisionReason"]), ("review", "possible-duplicate"))
        self.assertNotIn(SECRET, json.dumps(detail))
        unknown = response_detail((200, {"message": {"action": SECRET, "reason": SECRET}}))
        self.assertEqual((unknown["decisionAction"], unknown["decisionReason"]), ("unclassified", "unclassified"))

    def test_native_trace_reports_chained_driver_code_and_exact_phase(self):
        driver_error = type("OperationalError", (Exception,), {"__module__": "MySQLdb._exceptions"})
        namespace = {"__name__": "asia_hms_integration.registration_preparation_api", "err": driver_error}
        exec("def can_register():\n    raise err(1020, 'PRIVATE')", namespace)
        try:
            try:
                namespace["can_register"]()
            except Exception as cause:
                raise RuntimeError(SECRET) from cause
        except Exception as exc:
            detail = native_failure_detail(exc)
        self.assertEqual(detail[0]["exception"], "RuntimeError")
        self.assertEqual(detail[1]["mariaDbCode"], 1020)
        self.assertEqual(detail[1]["phases"], [{"phase": "actor-lock", "line": 2}])
        self.assertNotIn(SECRET, json.dumps(detail))
        self.assertNotIn("PRIVATE", json.dumps(detail))

    def test_numeric_exception_arg_does_not_invent_mariadb_code(self):
        self.assertNotIn("mariaDbCode", native_failure_detail(RuntimeError(1020))[0])
        driver_error = type("OperationalError", (Exception,), {"__module__": "pymysql.err"})
        self.assertNotIn("mariaDbCode", native_failure_detail(driver_error("1020", SECRET))[0])

    def test_request_observer_preserves_responses_and_isolates_concurrent_labels(self):
        responses = {"first": (200, {"message": {"name": SECRET}}), "second": (500, {})}
        handled = []
        barrier = Barrier(2, timeout=5)

        def original(error):
            handled.append(error)
            return responses["second"]

        app = SimpleNamespace(handle_exception=original)
        def rpc(label):
            barrier.wait()
            if label == "second":
                return app.handle_exception(RuntimeError(SECRET))
            return responses[label]

        probe = Probe("consultation")
        probe.at("concurrent-dispatch")
        with redirect_stdout(io.StringIO()) as log:
            with observe_native_requests(app, probe, rpc) as observed:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    a = pool.submit(observed, "first", diagnostic_phase="concurrent-first")
                    b = pool.submit(observed, "second", diagnostic_phase="concurrent-second")
                    self.assertIs(a.result(timeout=10), responses["first"])
                    self.assertIs(b.result(timeout=10), responses["second"])
        self.assertIs(app.handle_exception, original)
        self.assertEqual(len(handled), 1)
        records = [json.loads(line.split(": ", 1)[1]) for line in log.getvalue().splitlines()]
        errors = [r for r in records if "chain" in r]
        self.assertEqual([(r["checkpoint"], r["boundary"]) for r in errors],
                         [("concurrent-second", "frappe-handle-exception")])
        self.assertEqual({(r["checkpoint"], r["httpStatus"]) for r in records if "httpStatus" in r},
                         {("concurrent-first", 200), ("concurrent-second", 500)})
        self.assertNotIn(SECRET, log.getvalue())

    def test_handler_failure_is_observed_but_not_swallowed_or_retried(self):
        original_error = RuntimeError(SECRET)
        handler_error = ValueError(SECRET)
        calls = []
        def original(error):
            calls.append(error)
            raise handler_error
        app = SimpleNamespace(handle_exception=original)
        probe = Probe("registration")
        probe.at("sequential-create")
        with redirect_stdout(io.StringIO()) as log:
            with self.assertRaises(ValueError) as caught:
                with observe_native_requests(app, probe, lambda: app.handle_exception(original_error)) as observed:
                    observed()
        self.assertIs(caught.exception, handler_error)
        self.assertIs(app.handle_exception, original)
        self.assertEqual(calls, [original_error])
        for boundary in ("frappe-handle-exception", "frappe-exception-handler-failed", "rpc-raised"):
            self.assertIn(boundary, log.getvalue())
        self.assertNotIn(SECRET, log.getvalue())

    def test_actual_unmatched_fixture_attributes_and_shared_review(self):
        path = ROOT.parent / "reception-opd" / "native_stage_a_identity_decision.py"
        fixture_constants = {}
        for node in ast.parse(path.read_bytes()).body:
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                if node.targets[0].id in ("SEQUENTIAL_UNMATCHED", "CONCURRENT_UNMATCHED"):
                    fixture_constants[node.targets[0].id] = ast.literal_eval(node.value)
        matcher_path = ROOT.parents[1] / "asia_hms_integration" / "patient_identity_resolution.py"
        spec = importlib.util.spec_from_file_location("stage128_matcher", matcher_path)
        module = importlib.util.module_from_spec(spec)
        import sys
        with patch.dict(sys.modules, {spec.name: module}):
            spec.loader.exec_module(module)
            def identity(values):
                name, birth, phone = values
                return module.Identity(name, date.fromisoformat(birth), phone)
            candidates = tuple(module.PatientCandidate(str(i), identity(values)) for i, values in enumerate((
                ("ASIA CI Identity Match", "1980-01-02", "+15555550100"),
                ("ASIA CI Shared Contact", "1981-02-03", "+15555550100"),
                ("ASIA CI Identity Match", "1983-03-04", "+15555550101"),
            )))
            self.assertEqual(len(fixture_constants), 2)
            first, second = fixture_constants.values()
            self.assertTrue(all(a != b for a, b in zip(first, second)))
            for values in fixture_constants.values():
                self.assertEqual(module.match_patient(identity(values), candidates),
                                 module.Match("new", "no-matching-candidate"))
            self.assertEqual(module.match_patient(identity(("ASIA CI Different Name Shared Attributes",
                                                            "1980-01-02", "+15555550100")), candidates),
                             module.Match("review", "possible-duplicate"))


    def test_evidence_wrapper_excludes_new_diagnostics_and_partial_passes(self):
        path = ROOT / "native-stage-a-evidence.py"
        spec = importlib.util.spec_from_file_location("stage128_evidence", path)
        wrapper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(wrapper)
        marker = 'Stage A native case REG-01: {"synthetic":true}'
        fake = ['Stage A native exception diagnostic: {"scenario":"registration"}',
                'Stage A native response diagnostic: {"httpStatus":200}',
                'Stage A native recovery diagnostic: {"mariaDbCode":1020,"attempt":2}',
                'PASS disposable MariaDB snapshot control: 1020 and fresh read after full rollback.',
                'PASS partial REG-02: authenticated replay.', marker]
        process = unittest.mock.MagicMock()
        process.__enter__.return_value = process
        process.stdout = [line + "\n" for line in fake]
        process.wait.return_value = 1
        identity = {"repository": "imranshaik-pro/asia-hms-integration", "attempt": "1"}
        with redirect_stdout(io.StringIO()) as log:
            with patch.object(wrapper, "job_identity", return_value=identity), patch.object(
                    wrapper.subprocess, "Popen", return_value=process):
                self.assertEqual(wrapper.main(), 1)
        record = log.getvalue().split("Stage A verified evidence v1: ")[1]
        self.assertEqual(json.loads(record), {**identity, "exitCode": 1, "records": [marker]})


    def test_recovery_evidence_requires_real_second_attempt_and_is_bounded(self):
        class QueryDeadlockError(Exception):
            pass

        class Recovery:
            def __init__(self, replay):
                self.replay = replay
                self.conflict = None
                self.frappe = SimpleNamespace(QueryDeadlockError=QueryDeadlockError)

            def run(self, prepare):
                try:
                    return prepare()
                except QueryDeadlockError:
                    if not self.replay:
                        raise
                    self.prepare_failed = True
                return prepare()

        for replay in (False, True):
            recovery = Recovery(replay)
            probe = Probe("registration")
            app = SimpleNamespace(handle_exception=lambda error: None)

            def prepare():
                if getattr(recovery, "prepare_failed", False):
                    return 200, {"message": {}}
                error = recovery.conflict = QueryDeadlockError("secret fixture data")
                raise error from RuntimeError(1020, "secret SQL")

            with redirect_stdout(io.StringIO()) as output, observe_native_requests(
                app, probe, lambda: recovery.run(prepare), Recovery,
            ) as rpc:
                if replay:
                    self.assertEqual(rpc(diagnostic_phase="concurrent-first")[0], 200)
                else:
                    with self.assertRaises(QueryDeadlockError):
                        rpc(diagnostic_phase="concurrent-first")
            raw = output.getvalue()
            self.assertNotIn("secret", raw)
            recovery_lines = [line for line in raw.splitlines() if "native recovery diagnostic:" in line]
            self.assertEqual(len(recovery_lines), int(replay))
            if replay:
                self.assertEqual(json.loads(recovery_lines[0].split(": ", 1)[1]), {
                    "scenario": "registration", "checkpoint": "concurrent-first",
                    "attempt": 2, "mariaDbCode": 1020, "fullRollbackReturned": True,
                })

    def test_late_failure_requires_observed_native_write_and_exact_exception(self):
        class ValidationError(Exception):
            pass

        changes = []
        class Store:
            def write(self):
                changes.append("native")

        def invoke():
            try:
                Store().write()
            except ValidationError:
                return 417, {"exc_type": "ValidationError"}

        inject_late_validation(Store, "write", ValidationError, invoke)
        self.assertEqual(changes, ["native"])
        with self.assertRaises(ProbeFailure):
            inject_late_validation(Store, "write", ValidationError,
                                   lambda: (417, {"exc_type": "ValidationError"}))


if __name__ == "__main__":
    unittest.main()
