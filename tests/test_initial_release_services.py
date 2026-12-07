from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from threading import Lock
from types import SimpleNamespace
import unittest

from asia_hms_integration.consultation_draft_service import prepare_consultation_draft
from asia_hms_integration.patient_identity_resolution import Identity, PatientCandidate, identity_audit, match_patient
from asia_hms_integration.scoped_appointment_workflow import Appointment, change_appointment, slot_conflicts


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.identity = Identity("Ana Garci\u0301a", date(1992, 2, 1), "+15555550100")
        self.existing = PatientCandidate("TEST-PAT-1", replace(self.identity, name=" ANA GARCÍA "))

    def test_normalization_requires_confirmation(self):
        self.assertEqual(match_patient(self.identity, [self.existing]).action, "review")
        resolved = match_patient(self.identity, [self.existing], confirmed_internal_id="TEST-PAT-1")
        self.assertEqual((resolved.action, resolved.patient_id), ("existing", "TEST-PAT-1"))

    def test_ambiguity_has_no_selected_patient(self):
        other = replace(self.existing, patient_id="TEST-PAT-2")
        decision = match_patient(self.identity, [self.existing, other], confirmed_internal_id="TEST-PAT-1")
        self.assertEqual((decision.action, decision.patient_id), ("review", None))

    def test_shared_phone_and_same_name_can_be_distinct(self):
        shared_phone = replace(self.identity, name="Other Person", birth_date=date(1980, 1, 1))
        same_name = replace(self.identity, phone="+15555550101", birth_date=date(1980, 1, 1))
        for identity in (shared_phone, same_name):
            with self.subTest(identity=identity):
                self.assertEqual(match_patient(identity, [self.existing]).action, "new")

    def test_unknown_and_conflicting_data_require_review(self):
        for identity in (replace(self.identity, birth_date=None), replace(self.identity, name="Other")):
            self.assertEqual(match_patient(identity, [self.existing], confirmed_internal_id="TEST-PAT-1").action, "review")
        self.assertEqual(match_patient(self.identity, [self.existing, self.existing]).action, "review")
        same_name_without_corroboration = replace(self.identity, birth_date=date(1980, 1, 1), phone=None)
        self.assertEqual(match_patient(same_name_without_corroboration, [self.existing]).action, "review")

    def test_audit_only_contains_attribution_and_outcome(self):
        audit = identity_audit(match_patient(self.identity, [self.existing]),
                               actor_id="TEST-USER", clinic_id="TEST-CLINIC", request_id="TEST-REQ",
                               occurred_at="2026-01-01T00:00:00Z")
        self.assertEqual(set(audit), {"actor", "clinic", "request", "occurred_at", "action", "reason"})


class AppointmentStore:
    def __init__(self):
        self.appointments = {}
        self.clinics = {"reception": {"clinic"}}
        self.gate = Lock()
        self.dependencies = set()

    @contextmanager
    def transaction(self):
        with self.gate:
            yield

    def lock_schedule(self):
        assert self.gate.locked()

    def receptionist_clinics(self, actor):
        return self.clinics.get(actor, set())

    def read_appointment(self, name):
        return self.appointments.get(name)

    def links_in_clinic(self, clinic, patient, practitioner, unit):
        return clinic == "clinic" and practitioner == "p" and unit == "u" and patient in {"one", "two"}

    def slot_available(self, appointment, *, exclude):
        return not slot_conflicts(appointment, self.appointments.values(), capacity=1, exclude=exclude)

    def has_dependencies(self, appointment):
        return appointment.name in self.dependencies

    def can_check_in(self, appointment):
        return True

    def apply_native(self, actor, action, previous, proposed, *, reason):
        result = replace(proposed, name=proposed.name or str(len(self.appointments) + 1))
        self.appointments[result.name] = result
        return result


class AppointmentTests(unittest.TestCase):
    def test_overlap_protects_patient_practitioner_and_service_capacity(self):
        other = replace(self.slot, name="existing")
        for booking in (
            replace(self.slot, service_unit="another", practitioner="another"),
            replace(self.slot, patient="another", service_unit="another"),
            replace(self.slot, patient="another", practitioner="another"),
        ):
            self.assertTrue(slot_conflicts(booking, [other], capacity=1))
        shared_unit = replace(self.slot, patient="another", practitioner="another")
        self.assertFalse(slot_conflicts(shared_unit, [other], capacity=2))
        self.assertFalse(slot_conflicts(self.slot, [other], capacity=1, exclude=other.name))
        self.assertFalse(slot_conflicts(self.slot, [replace(other, status="Cancelled")], capacity=1))

    def setUp(self):
        self.store = AppointmentStore()
        start = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
        self.slot = Appointment("clinic", "one", "p", "u", start, start + timedelta(minutes=15))

    def apply(self, action, **inputs):
        return change_appointment(self.store, actor="reception", action=action, **inputs)

    def test_concurrent_bookings_admit_only_one(self):
        def book(patient):
            try:
                return self.apply("book", booking=replace(self.slot, patient=patient)).name
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(book, ("one", "two")))
        self.assertCountEqual(results, ["1", None])
        self.assertEqual(len(self.store.appointments), 1)

    def test_reschedule_check_in_cancel_and_reuse(self):
        booking = self.apply("book", booking=self.slot)
        new_window = (booking.end, booking.end + timedelta(minutes=15))
        moved = self.apply("reschedule", name=booking.name, window=new_window)
        replacement = self.apply("book", booking=self.slot)
        self.assertEqual(self.apply("check-in", name=moved.name).status, "Checked In")
        self.assertEqual(self.apply("cancel", name=replacement.name, reason="test").status, "Cancelled")
        self.assertEqual(self.apply("book", booking=self.slot).status, "Scheduled")

    def test_wrong_clinic_and_unapproved_operations_are_denied(self):
        with self.assertRaises(PermissionError):
            self.apply("book", booking=replace(self.slot, clinic="other"))
        with self.assertRaises(PermissionError):
            self.apply("set_value", name="1")
        with self.assertRaises(ValueError):
            self.apply("book", booking=replace(self.slot, status="Checked In"))
        self.assertEqual(self.store.appointments, {})

    def test_linked_cancel_and_revoked_write_preserve_original(self):
        booking = self.apply("book", booking=self.slot)
        self.store.dependencies.add(booking.name)
        with self.assertRaises(ValueError):
            self.apply("cancel", name=booking.name, reason="test")
        self.store.clinics.clear()
        with self.assertRaises(PermissionError):
            self.apply("check-in", name=booking.name)
        self.assertEqual(self.store.appointments[booking.name], booking)

    def test_linked_reschedule_and_check_in_preserve_original(self):
        booking = self.apply("book", booking=self.slot)
        self.store.dependencies.add(booking.name)
        with self.assertRaises(ValueError):
            self.apply("reschedule", name=booking.name, window=(booking.end, booking.end + timedelta(minutes=15)))
        with self.assertRaises(ValueError):
            self.apply("check-in", name=booking.name)
        self.assertEqual(self.store.appointments[booking.name], booking)

    def test_conflicting_reschedule_preserves_original(self):
        first = self.apply("book", booking=self.slot)
        second = self.apply("book", booking=replace(self.slot, patient="two", start=first.end,
                                                      end=first.end + timedelta(minutes=15)))
        with self.assertRaises(ValueError):
            self.apply("reschedule", name=second.name, window=(first.start, first.end))
        self.assertEqual(self.store.appointments[second.name], second)


class ConsultationStore:
    def __init__(self):
        self.allowed = {("billing", "clinic")}
        self.encounter = {"name": "enc", "patient": "patient", "company": "clinic", "docstatus": 1,
                          "practitioner": "practitioner"}
        self.tariff = SimpleNamespace(company="clinic", approved=True, enabled=True, stock_item=False,
                                     item="consult", revision="v1", currency="INR", rate=Decimal("500"))
        self.projections = {}
        self.origin = None
        self.audit = []
        self.fail_audit = False
        self.linked_patients = ("patient",)

    @contextmanager
    def transaction(self):
        snapshot = self.projections.copy(), self.origin, self.audit[:]
        try:
            yield
        except Exception:
            self.projections, self.origin, self.audit = snapshot
            raise

    def can_prepare(self, actor, company):
        return (actor, company) in self.allowed

    def lock_encounter(self, encounter):
        return self.encounter

    def read_appointment(self, encounter):
        return None

    def lock_customer_scope(self, patient):
        return SimpleNamespace(patient=SimpleNamespace(name="patient", customer="customer", status="Active"),
                               customer=SimpleNamespace(name="customer", disabled=0, is_internal_customer=0),
                               linked_patients=self.linked_patients, eligible_companies=("clinic",))

    def read_owned_draft(self, encounter):
        if self.origin:
            name, expected = self.origin
            return SimpleNamespace(name=name, expected=expected, persisted=self.projections.get(name))
        return None

    def read_approved_tariff(self, encounter, company):
        return self.tariff

    def insert_draft(self, draft):
        name = "DRAFT-1"
        self.projections[name] = draft
        return name

    def read_draft_projection(self, name):
        return self.projections[name]

    def insert_origin(self, encounter, name, draft):
        self.origin = (name, draft)

    def record_preparation(self, actor, encounter, name, company):
        if self.fail_audit:
            raise RuntimeError("Injected audit failure")
        self.audit.append((actor, encounter, name, company))


class ConsultationTests(unittest.TestCase):
    def setUp(self):
        self.store = ConsultationStore()

    def prepare(self, patient="patient", company="clinic", actor="billing"):
        return prepare_consultation_draft(self.store, actor=actor, encounter_id="enc",
                                          patient_id=patient, company=company)

    def test_inert_draft_and_replay(self):
        key = self.prepare()
        draft = self.store.projections[key]
        self.assertEqual((draft.docstatus, draft.update_stock, draft.currency, draft.rate, draft.tax_review_pending),
                         (0, 0, "INR", Decimal("500"), True))
        self.store.tariff.rate = Decimal("550")
        self.assertEqual(self.prepare(), key)
        self.assertEqual(len(self.store.audit), 1)

    def test_wrong_patient_and_unsigned_denied(self):
        with self.assertRaises(ValueError):
            self.prepare(patient="other")
        self.store.encounter["docstatus"] = 0
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(self.store.projections, {})

    def test_wrong_company_cashier_and_revoked_replay_denied(self):
        self.prepare()
        for actor, company in (("billing", "other"), ("cashier", "clinic"), ("approver", "clinic")):
            with self.assertRaises(PermissionError):
                self.prepare(actor=actor, company=company)
        self.store.allowed.clear()
        with self.assertRaises(PermissionError):
            self.prepare()
        self.assertEqual(len(self.store.audit), 1)

    def test_unsafe_tariffs_and_ambiguous_customer_denied(self):
        for changes in ({"stock_item": True}, {"rate": Decimal("NaN")}, {"company": "other"}):
            original = vars(self.store.tariff).copy()
            vars(self.store.tariff).update(changes)
            with self.assertRaises(ValueError):
                self.prepare()
            vars(self.store.tariff).update(original)
        self.store.linked_patients = ("patient", "other")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(self.store.projections, {})

    def test_audit_failure_rolls_back_and_retry_is_new(self):
        self.store.fail_audit = True
        with self.assertRaises(RuntimeError):
            self.prepare()
        self.assertEqual(self.store.projections, {})
        self.assertIsNone(self.store.origin)
        self.store.fail_audit = False
        self.assertEqual(self.prepare(), "DRAFT-1")

    def test_tampered_owned_draft_denied(self):
        name = self.prepare()
        self.store.projections[name] = replace(self.store.projections[name], update_stock=1)
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(len(self.store.audit), 1)
