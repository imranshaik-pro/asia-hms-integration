from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import importlib
import sys


class RegistrationRouteTests(TestCase):
    def setUp(self):
        self.frappe = Mock()
        self.frappe.whitelist.return_value = lambda function: function
        self.frappe.PermissionError = PermissionError
        self.frappe.ValidationError = ValueError
        self.frappe.conf = {}
        self.frappe.session.user = "reviewer"
        with patch.dict(sys.modules, {
            "frappe": self.frappe, "frappe.utils": SimpleNamespace(now_datetime=lambda: None),
        }):
            self.route = importlib.import_module("asia_hms_integration.registration_preparation_api")

    def test_disabled_route_without_site_configuration(self):
        with self.assertRaises(PermissionError):
            self.route.prepare_identity("clinic", "1" * 32, "Synthetic")
        self.frappe.db.get_value.assert_not_called()

    def test_cross_clinic_rejected_without_patient_lookup(self):
        self.frappe.conf["asia_registration_preparation"] = {"clinic": "clinic", "signing_key": "11" * 32}
        with self.assertRaises(PermissionError):
            self.route.prepare_identity("other", "1" * 32, "Synthetic")
        self.frappe.db.get_value.assert_not_called()

    def test_revoked_role_cannot_read_or_replay(self):
        self.frappe.db.get_value.side_effect = [1, None]
        self.assertFalse(self.route.RegistrationScope("clinic").can_register("reviewer", "clinic"))
        self.frappe.db.get_values.assert_not_called()

    def test_only_explicit_clinic_and_patient_grants_qualify(self):
        self.frappe.db.get_value.side_effect = [1, "role", 1, "role"]
        self.frappe.db.get_values.side_effect = [["clinic"], ["clinic", "other"]]
        scope = self.route.RegistrationScope("clinic")
        self.assertTrue(scope.can_register("reviewer", "clinic"))
        self.assertFalse(scope.can_register("reviewer", "clinic"))
        self.frappe.db.get_values.return_value = ["patient"]
        self.frappe.db.get_values.side_effect = None
        self.assertTrue(scope.has_patient("reviewer", "clinic", "patient"))
        filters = self.frappe.db.get_values.call_args.args[1]
        self.assertEqual(filters, {"user": "reviewer", "allow": "Patient", "applicable_for": "Patient",
                                   "apply_to_all_doctypes": 0, "for_value": "patient"})
        self.assertFalse(scope.has_patient("reviewer", "other", "patient"))

    def test_consultation_hook_preserves_pharmacy_registration_and_skips_absent_schema(self):
        from asia_hms_integration.hooks import doc_events
        events = doc_events["Sales Invoice"]
        for method in ("validate", "before_submit", "on_trash", "before_rename"):
            self.assertTrue(events[method][0].startswith("asia_hms_integration.invoice_draft."))
            self.assertTrue(events[method][1].endswith("guard_consultation_invoice"))
        with patch.dict(sys.modules, {"frappe": self.frappe}):
            module = importlib.import_module("asia_hms_integration.initial_release_hooks")
        self.frappe.db.table_exists.return_value = False
        module.guard_consultation_invoice(SimpleNamespace(name="existing"), "validate")
        self.frappe.db.get_value.assert_not_called()
