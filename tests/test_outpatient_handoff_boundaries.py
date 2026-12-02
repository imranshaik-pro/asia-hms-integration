"""Exercise the outpatient policy at the handoff and lock boundaries."""
import importlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch


class Encounter(SimpleNamespace):
    def get(self, field):
        return getattr(self, field, None)


class OutpatientHandoffBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.encounter = Encounter(name="SYNTHETIC-ENCOUNTER", company="Clinic", docstatus=1,
                                   appointment="SYNTHETIC-APPOINTMENT", inpatient_record=None)
        self.settings = Encounter(clinic_company="Clinic", pharmacy_company="Pharmacy",
                                  enabled=1, enable_rx_handoff=1, sharing_policy_approved=1)
        self.handoff = Mock(spec_set=["source_encounter", "clinic_company", "pharmacy_company",
                                     "status", "check_permission", "save"])
        self.handoff.source_encounter = self.encounter.name
        self.handoff.clinic_company = "Clinic"
        self.handoff.pharmacy_company = "Pharmacy"
        self.handoff.status = "Pending"
        self.frappe = Mock(spec_set=["db", "get_doc", "get_single", "throw", "flags", "_"])
        self.frappe.db = Mock(spec_set=["exists", "get_value"])
        self.frappe.flags = Mock()
        self.frappe.get_single.return_value = self.settings
        self.frappe.get_doc.side_effect = self.read_doc
        self.frappe._.side_effect = lambda message: message
        self.frappe.throw.side_effect = self.reject
        with patch.dict(sys.modules, {"frappe": self.frappe, "frappe.utils": SimpleNamespace(now_datetime=Mock())}):
            self.hooks = importlib.import_module("asia_hms_integration.handoff")
            self.transaction = importlib.import_module("asia_hms_integration.handoff_transaction")

    def read_doc(self, doctype, name, **kwargs):
        if (doctype, name) == ("Patient Encounter", self.encounter.name):
            return self.encounter
        if (doctype, name) == ("ASIA Rx Handoff", "SYNTHETIC-HANDOFF"):
            return self.handoff
        raise AssertionError("Unexpected document access")

    @staticmethod
    def reject(message):
        raise ValueError(message)

    def test_ineligible_submission_stops_before_handoff_lookup_or_write(self):
        for change in ({"inpatient_record": "ADMISSION"}, {"docstatus": 0},
                       {"docstatus": 2}, {"company": "Other Clinic"}):
            with self.subTest(change=change), patch.multiple(self.encounter, **change):
                self.hooks.on_encounter_submit(self.encounter)
        self.frappe.db.assert_not_called()
        self.assertEqual(self.frappe.db.mock_calls, [])
        self.frappe.get_doc.assert_not_called()
        self.handoff.save.assert_not_called()

    def test_ineligible_source_aborts_locked_action_without_writes(self):
        for change in ({"inpatient_record": "ADMISSION"}, {"docstatus": 0},
                       {"docstatus": 2}, {"company": "Other Clinic"}):
            with self.subTest(change=change), patch.multiple(self.encounter, **change):
                with self.assertRaisesRegex(ValueError, "submitted outpatient encounter"):
                    self.transaction.lock_prescription("SYNTHETIC-HANDOFF", self.settings)
        self.handoff.save.assert_not_called()
        self.assertEqual(self.handoff.status, "Pending")
        self.assertEqual(self.frappe.db.mock_calls, [])

    def test_locked_appointment_linked_outpatient_is_eligible(self):
        source, handoff = self.transaction.lock_prescription("SYNTHETIC-HANDOFF", self.settings)
        self.assertIs(source, self.encounter)
        self.assertIs(handoff, self.handoff)

    def test_cancelled_source_cancels_pending_or_routes_reviewed_for_reconciliation(self):
        self.encounter.docstatus = 2
        self.frappe.db.get_value.return_value = "SYNTHETIC-HANDOFF"
        for original, expected in (("Pending", "Cancelled"), ("Quantity Reviewed", "Review Required")):
            with self.subTest(status=original):
                self.handoff.status = original
                self.handoff.save.reset_mock()
                self.hooks.on_encounter_cancel(self.encounter)
                self.assertEqual(self.handoff.status, expected)
                self.handoff.save.assert_called_once_with(ignore_permissions=True)

    def test_cancellation_without_handoff_stops_after_lookup(self):
        self.encounter.docstatus = 2
        self.frappe.db.get_value.return_value = None
        self.hooks.on_encounter_cancel(self.encounter)
        self.frappe.get_doc.assert_not_called()
        self.handoff.save.assert_not_called()
