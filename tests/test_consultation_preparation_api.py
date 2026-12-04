"""Local native policy and generic invoice containment contracts."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import importlib
import sys


class ConsultationApiTests(TestCase):
    def setUp(self):
        self.frappe = Mock()
        self.frappe.whitelist.return_value = lambda method: method
        self.frappe.PermissionError = PermissionError
        self.frappe.conf = {}
        with patch.dict(sys.modules, {"frappe": self.frappe}):
            self.api = importlib.import_module("asia_hms_integration.consultation_preparation_api")
            self.hooks = importlib.import_module("asia_hms_integration.initial_release_hooks")

    def test_default_disabled_and_wrong_company_make_no_native_reads(self):
        with self.assertRaises(PermissionError):
            self.api.prepare_draft("encounter", "patient", "clinic")
        policy = self.api.ConsultationPolicy({"company": "clinic"}, "other")
        self.assertFalse(policy.can_prepare("actor", "other"))
        self.frappe.db.get_value.assert_not_called()

    def test_generic_invoice_rejected_only_when_preparer_scope_enabled(self):
        invoice = SimpleNamespace()
        self.hooks.guard_consultation_insert(invoice)
        self.frappe.db.get_value.assert_not_called()
        self.frappe.conf["asia_consultation_preparation"] = {"company": "clinic"}
        self.frappe.db.get_value.return_value = "reviewed-role"
        self.frappe.flags.get.return_value = None
        with patch.dict(sys.modules, {"frappe": self.frappe}):
            with self.assertRaises(PermissionError):
                self.hooks.guard_consultation_insert(invoice)
            self.frappe.flags.get.return_value = invoice
            self.hooks.guard_consultation_insert(invoice)

    def test_guard_registration_required_for_enabled_invoice_route(self):
        from asia_hms_integration.hooks import doc_events
        policy = self.api.ConsultationPolicy({"company": "clinic"}, "clinic")
        self.frappe.db.table_exists.return_value = True
        self.frappe.get_doc_hooks.return_value = doc_events
        self.assertTrue(policy.draft_guard_verified())
        self.frappe.get_doc_hooks.return_value = {"Sales Invoice": {}}
        self.assertFalse(policy.draft_guard_verified())
