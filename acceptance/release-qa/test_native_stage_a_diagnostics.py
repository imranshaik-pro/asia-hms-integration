"""Test the actual independent-case collector without loading Frappe."""

import ast
from contextlib import redirect_stdout
import io
from pathlib import Path
from traceback import walk_tb
import unittest

from native_stage_a_diagnostics import Probe, RequiredResponseError, response_detail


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


if __name__ == "__main__":
    unittest.main()
