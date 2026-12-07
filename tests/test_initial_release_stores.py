"""Synthetic document contracts for durable Stage A persistence."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from asia_hms_integration.consultation_draft_service import ConsultationDraft
from asia_hms_integration.initial_release_stores import (
    ConsultationOrigins, RegistrationIntake, protect_consultation_invoice, record_registration_review,
)
from asia_hms_integration.native_initial_release import (
    AppointmentCapacityConflict, AppointmentOperations, ConsultationOperations,
)
from asia_hms_integration.patient_identity_resolution import Identity, Match
from asia_hms_integration.scoped_appointment_workflow import Appointment


class MissingDocument(Exception):
    pass


class InitialReleaseStoreTests(unittest.TestCase):
    def setUp(self):
        self.frappe = Mock()
        self.frappe.DoesNotExistError = MissingDocument
        self.frappe.PermissionError = PermissionError
        self.draft = ConsultationDraft("enc", "patient", "customer", "clinic", "item", "tariff", "INR", Decimal("100"))

    def test_review_is_persisted_without_demographics_and_replayed(self):
        document = Mock()
        self.frappe.get_doc.side_effect = [MissingDocument(), document]
        intake = RegistrationIntake(self.frappe, b"a" * 32, lambda: "2026-01-01T00:00:00")
        identity = Identity("Synthetic Review", date(2000, 1, 1), "+15555550100")
        scope = ("actor", "clinic", "1" * 32)
        decision = Match("review", "possible-duplicate")
        intake.check_request(*scope, identity, None)
        intake.record_decision(*scope, decision, {"occurred_at": intake.timestamp()})
        values = self.frappe.get_doc.call_args.args[0]
        self.assertEqual(values["review_state"], "Pending")
        self.assertNotIn(identity.name, str(values))
        self.assertNotIn(identity.phone, str(values))
        self.assertNotIn(str(identity.birth_date), str(values))
        self.assertEqual(len(document.insert.call_args.kwargs["set_name"]), 64)
        for field, value in values.items():
            setattr(document, field, value)
        document.owner = scope[0]
        self.frappe.get_doc.side_effect = None
        self.frappe.get_doc.return_value = document
        intake.check_request(*scope, identity, None)
        self.assertEqual(intake.read_decision(*scope), decision)
        with self.assertRaises(ValueError):
            intake.check_request(*scope, Identity("Other Synthetic", identity.birth_date), None)
        for field, replacement in (
            ("owner", "other-actor"), ("decided_at", None), ("clinic", "other-clinic"),
            ("review_state", "Not Required"), ("patient", "unexpected-patient"),
        ):
            with self.subTest(field=field):
                original = getattr(document, field)
                setattr(document, field, replacement)
                try:
                    with self.assertRaises(ValueError):
                        intake.check_request(*scope, identity, None)
                        intake.read_decision(*scope)
                finally:
                    setattr(document, field, original)
        intake.check_request(*scope, identity, None)
        self.assertEqual(intake.read_decision(*scope), decision)
        document.insert.assert_called_once()

    def test_supervisor_review_is_one_append_and_conflicting_replay_is_denied(self):
        source = SimpleNamespace(name="decision", clinic="clinic")
        inserted = Mock()
        self.frappe.get_doc.side_effect = [MissingDocument(), inserted]
        args = (self.frappe, source, "supervisor", "patient", "verified-internal-id", "today")
        record_registration_review(*args)
        fields = self.frappe.get_doc.call_args.args[0]
        self.assertEqual(fields["source_decision"], "decision")
        self.assertEqual(fields["supervisor"], "supervisor")
        existing = Mock(owner="supervisor", reviewed_at="today")
        existing.get.side_effect = fields.get
        self.frappe.get_doc.side_effect = [existing, existing]
        record_registration_review(*args)
        with self.assertRaises(PermissionError):
            record_registration_review(*args[:3], "different-patient", *args[4:])
        inserted.insert.assert_called_once()

    def test_origin_readback_and_exact_actor_audit(self):
        origins = ConsultationOrigins(self.frappe)
        origin = Mock()
        self.frappe.get_doc.return_value = origin
        origins.stage_draft("draft", self.draft)
        origins.insert_origin("enc", "draft", self.draft)
        fields = self.frappe.get_doc.call_args.args[0]
        self.assertEqual((fields["encounter"], fields["sales_invoice"]), ("enc", "draft"))
        origin.insert.assert_called_once()
        for field, value in fields.items():
            setattr(origin, field, value)
        origin.owner, origin.creation = "actor", "synthetic timestamp"
        self.assertEqual(origins.read_owned_draft("enc").expected, self.draft)
        origins.record_preparation("actor", "enc", "draft", "clinic")
        with self.assertRaises(ValueError):
            origins.record_preparation("other", "enc", "draft", "clinic")

    def test_replay_requires_current_actor_and_consistent_origin_company_and_audit(self):
        adapter = ConsultationOperations(self.frappe, Mock())
        origin, invoice = Mock(), Mock()
        adapter.origins.stage_draft("draft", self.draft)
        self.frappe.get_doc.return_value = origin
        adapter.origins.insert_origin("enc", "draft", self.draft)
        for field, value in self.frappe.get_doc.call_args.args[0].items():
            setattr(origin, field, value)
        origin.owner, origin.creation = "preparer", "synthetic timestamp"
        invoice.owner = self.frappe.session.user = "preparer"
        self.frappe.get_doc.side_effect = [origin, invoice]
        adapter.check_invoice = Mock()
        self.assertEqual(adapter.read_owned_draft("enc").name, "draft")
        adapter.check_invoice.assert_called_once_with(invoice, self.draft)
        for owner, actor in (("different-owner", "preparer"), ("preparer", "different-actor")):
            with self.subTest(owner=owner, actor=actor):
                invoice.owner, self.frappe.session.user = owner, actor
                self.frappe.get_doc.side_effect = [origin, invoice]
                with self.assertRaises(PermissionError):
                    adapter.read_owned_draft("enc")
        self.frappe.get_doc.side_effect = [origin]
        origin.company = "wrong-company"
        with self.assertRaises(ValueError):
            adapter.read_owned_draft("enc")
        self.frappe.get_doc.side_effect = [origin]
        origin.company, origin.creation = "clinic", None
        with self.assertRaises(ValueError):
            adapter.read_owned_draft("enc")

    def test_owned_invoice_guard_blocks_direct_lifecycle_and_stock_edit(self):
        origins = ConsultationOrigins(self.frappe)
        origins.stage_draft("draft", self.draft)
        origins.insert_origin("enc", "draft", self.draft)
        self.frappe.db.get_value.return_value = self.frappe.get_doc.call_args.args[0]["draft_snapshot"]
        invoice = SimpleNamespace(name="draft", docstatus=0, update_stock=1, is_pos=0)
        for operation in ("before_submit", "on_trash", "before_rename"):
            with self.assertRaises(PermissionError):
                protect_consultation_invoice(self.frappe, invoice, operation)
        with self.assertRaises(ValueError):
            protect_consultation_invoice(self.frappe, invoice, "validate")

    def test_appointment_conflict_uses_current_locking_read(self):
        policy = Mock()
        policy.site_timezone.return_value = timezone.utc
        policy.slot_available.return_value = True
        adapter = AppointmentOperations(self.frappe, policy)
        start = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
        appointment = Appointment("clinic", "patient", "physician", "unit", start, start + timedelta(minutes=15))
        self.frappe.db.sql.return_value = [("conflict",)]
        with self.assertRaises(AppointmentCapacityConflict):
            adapter.slot_available(appointment, exclude="rescheduled")
        sql, params = self.frappe.db.sql.call_args.args
        self.assertIn("FOR UPDATE", sql)
        self.assertEqual(params["excluded"], "rescheduled")
        self.frappe.db.sql.return_value = []
        self.assertTrue(adapter.slot_available(appointment, exclude=None))

    def test_linked_clinical_and_financial_dependencies_block_cancellation(self):
        policy = Mock()
        policy.has_dependencies.return_value = False
        adapter = AppointmentOperations(self.frappe, policy)
        adapter.documents["booking"] = {}
        appointment = SimpleNamespace(name="booking")
        self.frappe.db.get_value.side_effect = ["encounter"]
        self.assertTrue(adapter.has_dependencies(appointment))
        self.frappe.db.get_value.side_effect = [None, "invoice-row"]
        self.assertTrue(adapter.has_dependencies(appointment))
