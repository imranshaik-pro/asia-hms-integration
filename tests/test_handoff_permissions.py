import importlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch


class HandoffPermissionTests(unittest.TestCase):
    def setUp(self):
        self.roles = ["ASIA Pharmacist"]
        self.settings = dict(enabled=1, enable_rx_handoff=1, sharing_policy_approved=1)
        self.doc = SimpleNamespace(clinic_company="Clinic", pharmacy_company="Pharmacy")
        config = SimpleNamespace(get=self.settings.get, clinic_company="Clinic", pharmacy_company="Pharmacy")
        self.frappe = SimpleNamespace(
            get_roles=lambda user: self.roles,
            get_single=lambda doctype: config,
            db=SimpleNamespace(escape=lambda value: repr(value)),
            session=SimpleNamespace(user="synthetic-user"),
        )
        with patch.dict(sys.modules, {"frappe": self.frappe}):
            self.policy = importlib.import_module("asia_hms_integration.handoff_permissions")

    def test_scoped_pharmacist_read_and_list(self):
        self.assertTrue(self.policy.handoff_permission(self.doc, "read"))
        sql = self.policy.handoff_query()
        self.assertIn("clinic_company` = 'Clinic'", sql)
        self.assertIn("pharmacy_company` = 'Pharmacy'", sql)

    def test_wrong_company_denied_on_direct_read(self):
        for field in ("clinic_company", "pharmacy_company"):
            with self.subTest(field=field), patch.object(self.doc, field, "Other"):
                self.assertFalse(self.policy.handoff_permission(self.doc, "read"))

    def test_disabled_sharing_and_unrelated_roles_deny_read_and_list(self):
        self.settings["sharing_policy_approved"] = 0
        self.assertEqual(self.policy.handoff_query(), "1=0")
        self.assertFalse(self.policy.handoff_permission(self.doc, "read"))
        self.settings["sharing_policy_approved"] = 1
        self.roles = ["Physician", "Accounts User", "Stock User"]
        self.assertEqual(self.policy.handoff_query(), "1=0")
        self.assertFalse(self.policy.handoff_permission(self.doc, "read"))

    def test_mutation_permissions_are_denied_despite_roles(self):
        for roles in (["ASIA Pharmacist"], ["System Manager"], ["System Manager", "ASIA Pharmacist"]):
            self.roles = roles
            for operation in ("create", "write", "delete", "submit", "cancel", "amend", "share", None):
                with self.subTest(roles=roles, operation=operation):
                    self.assertFalse(self.policy.handoff_permission(self.doc, operation))

    def test_system_manager_retains_read_for_reconciliation(self):
        self.roles = ["System Manager"]
        self.assertTrue(self.policy.handoff_permission(self.doc, "read"))
        self.assertEqual(self.policy.handoff_query(), "")
