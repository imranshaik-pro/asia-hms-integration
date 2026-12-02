"""Offline tests for the native smoke fixture's Gender setup."""

import importlib.util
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


if __name__ == "__main__":
    unittest.main()
