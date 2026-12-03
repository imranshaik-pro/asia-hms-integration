"""Offline tests for the native smoke fixture's Gender setup."""

import contextlib
import importlib.util
import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


class SyntheticGenderTests(unittest.TestCase):
    def setUp(self):
        self.frappe = Mock()
        spec = importlib.util.spec_from_file_location(
            "native_stage_a_smoke", Path(__file__).with_name("native-stage-a-smoke.py")
        )
        self.smoke = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"frappe": self.frappe}):
            spec.loader.exec_module(self.smoke)

    def test_existing_gender_is_reused(self):
        self.frappe.get_all.return_value = ["Existing Gender"]
        self.assertEqual(self.smoke.select_synthetic_gender(), "Existing Gender")
        self.frappe.get_doc.assert_not_called()

    def test_missing_gender_is_inserted_with_native_validation(self):
        self.frappe.get_all.return_value = []
        self.frappe.get_doc.return_value.insert.return_value = SimpleNamespace(name="Native Gender Name")
        self.assertEqual(self.smoke.select_synthetic_gender(), "Native Gender Name")
        self.frappe.get_doc.assert_called_once_with({"doctype": "Gender", "gender": "ASIA CI Synthetic"})
        self.frappe.get_doc.return_value.insert.assert_called_once_with()


    def test_registration_emits_only_aggregate_counts_after_commit(self):
        self.frappe.get_all.return_value = ["Existing Gender"]
        self.frappe.db.count.side_effect = [10, 3, 2, 1, 11, 3, 2, 1]
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            self.assertEqual(self.smoke.register_synthetic_patient("private marker"), "Existing Gender")
        self.frappe.db.commit.assert_called_once_with()
        self.assertNotIn("private marker", log.getvalue())
        self.assertEqual(json.loads(log.getvalue().split(": ", 1)[1]),
                         {"patients": 1, "encounters": 0, "handoffs": 0, "invoices": 0})

    def test_registration_rejects_each_downstream_write_before_commit(self):
        for table in range(1, 4):
            with self.subTest(table=table), contextlib.redirect_stdout(io.StringIO()) as log:
                after = [11, 3, 2, 1]
                after[table] += 1
                self.frappe.get_all.return_value = ["Existing Gender"]
                self.frappe.db.count.side_effect = [10, 3, 2, 1] + after
                with self.assertRaises(AssertionError):
                    self.smoke.register_synthetic_patient("private marker")
                self.frappe.db.commit.assert_not_called()
                self.assertEqual(log.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
