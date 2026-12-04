"""Verify Frappe call contracts with synthetic documents, not a native site."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from asia_hms_integration.consultation_draft_service import ConsultationDraft
from asia_hms_integration.native_initial_release import (
    AppointmentOperations, ConsultationOperations, prepare_native_consultation,
    prepare_registration, savepoint, transition_appointment,
)
from asia_hms_integration.patient_identity_resolution import Identity, Match


class NativeAdapterTests(unittest.TestCase):
    def setUp(self):
        self.frappe = Mock()
        self.frappe.session.user = "synthetic-actor"
        self.scope = Mock()
        self.intake = Mock()
        self.intake.read_decision.return_value = None
        self.request = {
            "clinic": "clinic", "identity": Identity("Synthetic Patient", date(1991, 2, 3)),
            "request_id": "1" * 32,
        }

    def test_registration_uses_current_native_reads_and_private_review(self):
        company, patient = Mock(), Mock(name="patient-document")
        patient.name = "patient"
        patient.patient_name = "Synthetic Patient"
        patient.dob = "1991-02-03"
        patient.mobile = None
        self.scope.patient_ids.return_value = ["patient"]
        self.frappe.get_doc.side_effect = [company, patient]
        decision = prepare_registration(self.frappe, self.scope, self.intake, **self.request)
        self.assertEqual(decision, Match("review", "possible-duplicate"))
        company.check_permission.assert_called_once_with("read")
        patient.check_permission.assert_called_once_with("read")
        self.assertEqual([call.kwargs for call in self.frappe.get_doc.call_args_list], [{"for_update": True}] * 2)
        self.assertNotIn("Synthetic Patient", str(self.intake.record_decision.call_args))
        self.frappe.db.commit.assert_not_called()

    def test_initial_registration_denial_does_not_query_patient(self):
        self.scope.can_register.return_value = False
        with self.assertRaises(PermissionError):
            prepare_registration(self.frappe, self.scope, self.intake, **self.request)
        self.frappe.get_doc.assert_not_called()

    def test_registration_replay_rechecks_membership(self):
        self.intake.read_decision.return_value = Match("existing", "confirmed-internal-id", "patient")
        self.scope.has_patient.return_value = False
        with self.assertRaises(PermissionError):
            prepare_registration(self.frappe, self.scope, self.intake, **self.request)
        self.assertEqual(self.frappe.get_doc.call_count, 1)
        self.intake.record_decision.assert_not_called()

    def test_savepoint_reverts_without_committing_outer_transaction(self):
        with self.assertRaises(RuntimeError):
            with savepoint(self.frappe):
                raise RuntimeError("synthetic failure")
        name = self.frappe.db.savepoint.call_args.args[0]
        self.frappe.db.rollback.assert_called_once_with(save_point=name)
        self.frappe.db.commit.assert_not_called()

    def test_unqualified_appointment_routes_and_invoice_guard_fail_closed(self):
        policy = Mock()
        policy.route_containment_verified.return_value = False
        policy.draft_guard_verified.return_value = False
        with self.assertRaises(PermissionError):
            transition_appointment(self.frappe, policy, action="book")
        with self.assertRaises(PermissionError):
            prepare_native_consultation(self.frappe, policy, encounter_id="e", patient_id="p", company="c")
        self.frappe.get_doc.assert_not_called()

    def test_appointment_timing_and_cancellation_cannot_bypass_native_route(self):
        policy = Mock()
        policy.schedule_fields.return_value = {"appointment_date": "2026-01-01", "company": "other"}
        adapter = AppointmentOperations(self.frappe, policy)
        with self.assertRaises(ValueError):
            adapter.schedule_fields(None)
        appointment = Mock()
        adapter.documents["booking"] = appointment
        with self.assertRaises(PermissionError):
            adapter.apply_native("actor", "cancel", SimpleNamespace(name="booking"), None, reason="synthetic")
        appointment.check_permission.assert_called_once_with("write")
        appointment.save.assert_not_called()

    def test_native_invoice_insert_and_readback_reject_stock_or_wrong_charge(self):
        line = SimpleNamespace(item_code="item", reference_dt="Patient Encounter", reference_dn="enc", qty=1, rate=100)
        invoice = Mock()
        invoice.name = "draft"
        invoice.docstatus = invoice.update_stock = invoice.is_pos = 0
        invoice.company, invoice.customer, invoice.currency = "clinic", "customer", "INR"
        invoice.items = [line]
        self.frappe.get_doc.return_value = invoice
        adapter = ConsultationOperations(self.frappe, Mock())
        draft = ConsultationDraft("enc", "patient", "customer", "clinic", "item", "tariff", "INR", Decimal("100"))
        self.assertEqual(adapter.insert_draft(draft), "draft")
        invoice.insert.assert_called_once_with()
        invoice.submit.assert_not_called()
        invoice.update_stock = 1
        with self.assertRaises(ValueError):
            adapter.insert_draft(draft)
        invoice.update_stock = 0
        line.rate = 101
        with self.assertRaises(ValueError):
            adapter.insert_draft(draft)
