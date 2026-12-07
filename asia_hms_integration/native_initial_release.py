"""Dormant Frappe transaction entry points for the approved Stage A workflows.

These functions are internal. The caller supplies reviewed scope, persistence
and lifecycle adapters. There are no whitelisted methods or installed hooks.
"""

from contextlib import contextmanager, nullcontext
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from asia_hms_integration.consultation_draft_service import prepare_consultation_draft
from asia_hms_integration.initial_release_stores import ConsultationOrigins
from asia_hms_integration.patient_identity_resolution import Identity, PatientCandidate, identity_audit, match_patient
from asia_hms_integration.scoped_appointment_workflow import WRITE_FLAG, change_appointment


class PreparationRecovery:
    """Own one read-only-before-write POST attempt and at most one fresh replay."""

    def __init__(self, frappe, endpoint, *, conflict_codes=(1020,)):
        self.conflict_codes = conflict_codes
        self.frappe = frappe
        self.conflict = None
        request = getattr(frappe, "request", None)
        self.enabled = (
            request is not None and request.method == "POST"
            and request.path in (f"/api/method/{endpoint}", f"/api/v1/method/{endpoint}")
            and self.can_rollback()
        )

    def can_rollback(self):
        db = self.frappe.db
        return (db.db_type == "mariadb" and db.transaction_writes == 0
                and not db._disable_transaction_control)

    @contextmanager
    def ownership_read(self):
        if not self.enabled:
            yield
            return
        try:
            yield
        except self.frappe.QueryDeadlockError as error:
            cause = error.__cause__
            if self.can_rollback() and cause is not None and cause.args and cause.args[0] in self.conflict_codes:
                self.conflict = error
            raise

    def run(self, prepare):
        for attempt in range(2):
            self.conflict = None
            try:
                return prepare()
            except Exception as error:
                if error is not self.conflict:
                    raise
                rolled_back = False
                try:
                    # Frappe rolls back and begins a new transaction. A savepoint
                    # cannot discard the former snapshot and may already be gone.
                    self.frappe.db.rollback()
                    rolled_back = True
                except Exception:
                    error.add_note("ASIA preparation: full rollback failed; replay suppressed.")
                if attempt or not rolled_back:
                    raise


@contextmanager
def savepoint(frappe, recovery=None):
    """Roll back this operation without committing the surrounding request."""
    name = "asia_stage_a_" + uuid4().hex
    frappe.db.savepoint(name)
    try:
        yield
    except Exception as error:
        if recovery is None or error is not recovery.conflict:
            try:
                frappe.db.rollback(save_point=name)
            except Exception:
                error.add_note("ASIA preparation: savepoint rollback failed.")
        raise


def prepare_registration(frappe, scope, intake, *, clinic, identity, request_id, confirmed_internal_id=None, recovery=None):
    """Read native Patient documents and persist a restricted preparation decision.

    Intake owns the immutable request record and review queue. Its write must
    use this transaction, and lookup must cover the entire current clinic.
    This method intentionally has no Patient write or merge operation.
    """
    actor = frappe.session.user
    if (not actor or actor in {"Guest", "Administrator"}
            or not isinstance(request_id, str) or len(request_id) != 32
            or any(character not in "0123456789abcdef" for character in request_id)):
        raise PermissionError("Registration preparation denied.")
    with savepoint(frappe, recovery):
        if not scope.can_register(actor, clinic):
            raise PermissionError("Registration preparation denied.")
        company = frappe.get_doc("Company", clinic, for_update=True)
        company.check_permission("read")
        if not scope.can_register(actor, clinic):
            raise PermissionError("Registration preparation denied.")
        with recovery.ownership_read() if recovery is not None else nullcontext():
            intake.check_request(actor, clinic, request_id, identity, confirmed_internal_id)
        previous = intake.read_decision(actor, clinic, request_id)
        if previous is not None:
            if previous.patient_id and (
                not scope.has_patient(actor, clinic, previous.patient_id)
                or not scope.can_review(actor, clinic, previous.patient_id)
            ):
                raise PermissionError("Registration preparation denied.")
            if previous.patient_id:
                frappe.get_doc("Patient", previous.patient_id, for_update=True).check_permission("read")
            return previous

        candidates = []
        for patient_id in sorted(scope.patient_ids(actor, clinic)):
            if not scope.has_patient(actor, clinic, patient_id):
                raise PermissionError("Registration preparation denied.")
            patient = frappe.get_doc("Patient", patient_id, for_update=True)
            patient.check_permission("read")
            birth = patient.dob
            if isinstance(birth, str):
                birth = date.fromisoformat(birth)
            candidates.append(PatientCandidate(patient.name, Identity(patient.patient_name, birth, patient.mobile)))

        if confirmed_internal_id is not None and not scope.can_review(actor, clinic, confirmed_internal_id):
            raise PermissionError("Registration preparation denied.")
        decision = match_patient(identity, candidates, confirmed_internal_id=confirmed_internal_id)
        audit = identity_audit(decision, actor_id=actor, clinic_id=clinic, request_id=request_id,
                               occurred_at=intake.timestamp())
        intake.record_decision(actor, clinic, request_id, decision, audit)
        return decision


class AppointmentCapacityConflict(ValueError):
    """The locked native schedule contains an overlapping appointment."""


class AppointmentOperations:
    """Use native Document insert/save with a current schedule and role boundary.

    policy supplies a trusted Frappe-backed schedule query, the shared lock,
    explicit site-time mapping, prerequisites and an atomic audit sink. Direct
    Marley route containment must be installed and verified before use.
    """

    def __init__(self, frappe, policy, recovery=None):
        self.frappe = frappe
        self.policy = policy
        self.recovery = recovery
        self.documents = {}

    def transaction(self):
        self.documents.clear()
        return savepoint(self.frappe, self.recovery)

    def current_read(self):
        return self.recovery.ownership_read() if self.recovery is not None else nullcontext()

    def lock_schedule(self):
        # The same configured company row must protect every participating writer.
        with self.current_read():
            lock = self.frappe.get_doc("Company", self.policy.schedule_lock_company(), for_update=True)
            lock.check_permission("read")

    def receptionist_clinics(self, actor):
        return self.policy.receptionist_clinics(actor)

    def read_appointment(self, name):
        document = self.frappe.get_doc("Patient Appointment", name, for_update=True)
        document.check_permission("read")
        self.documents[name] = document
        return self.policy.project(document)

    def links_in_clinic(self, clinic, patient, practitioner, service_unit):
        return self.policy.links_in_clinic(clinic, patient, practitioner, service_unit)

    def can_check_in(self, appointment):
        return self.policy.can_check_in(appointment)

    def has_dependencies(self, appointment):
        document = self.documents[appointment.name]
        if any(document.get(field) for field in (
            "service_request", "procedure_prescription", "insurance_coverage", "insurance_policy", "invoiced",
        )):
            return True
        for doctype, filters in (
            ("Patient Encounter", {"appointment": appointment.name}),
            ("Sales Invoice Item", {"reference_dt": "Patient Appointment", "reference_dn": appointment.name}),
        ):
            if self.frappe.db.get_value(doctype, filters, "name", for_update=True):
                return True
        return self.policy.has_dependencies(document)

    def slot_available(self, appointment, *, exclude):
        site = self.policy.site_timezone()
        start, end = appointment.start.astimezone(site), appointment.end.astimezone(site)
        if start.date() != end.date() or not self.policy.slot_available(appointment, exclude=exclude):
            return False
        # Capacity-one scope, with a current read under the shared lock.
        with self.current_read():
            conflict = self.frappe.db.sql(
                """SELECT name FROM `tabPatient Appointment`
                   WHERE appointment_date = %(day)s AND name != %(excluded)s
                     AND status NOT IN ('Cancelled', 'Closed')
                     AND (patient = %(patient)s OR practitioner = %(practitioner)s OR service_unit = %(unit)s)
                     AND appointment_time < %(ends)s
                     AND ADDTIME(appointment_time, SEC_TO_TIME(duration * 60)) > %(starts)s
                   LIMIT 1 FOR UPDATE""",
                {"day": start.date(), "excluded": exclude or "", "patient": appointment.patient,
                 "practitioner": appointment.practitioner, "unit": appointment.service_unit,
                 "starts": start.time(), "ends": end.time()},
            )
        if conflict:
            raise AppointmentCapacityConflict
        return True

    def schedule_fields(self, proposed):
        fields = self.policy.schedule_fields(proposed)
        if set(fields) != {"appointment_date", "appointment_time", "duration"}:
            raise ValueError("Only native appointment timing fields are accepted.")
        return fields

    def _write_appointment(self, document, write):
        previous = self.frappe.flags.get(WRITE_FLAG)
        self.frappe.flags[WRITE_FLAG] = document
        try:
            write()
        finally:
            self.frappe.flags[WRITE_FLAG] = previous

    def apply_native(self, actor, action, previous, proposed, *, reason):
        if action == "book":
            document = self.frappe.get_doc({
                "doctype": "Patient Appointment", "appointment_for": "Practitioner",
                "company": proposed.clinic, "patient": proposed.patient,
                "practitioner": proposed.practitioner, "service_unit": proposed.service_unit,
                "appointment_type": self.policy.appointment_type(proposed),
            })
            document.update(self.schedule_fields(proposed))
            self._write_appointment(document, document.insert)
        else:
            document = self.documents[previous.name]
            document.check_permission("write")
            if action == "reschedule":
                document.update(self.schedule_fields(proposed))
                self._write_appointment(document, document.save)
            elif action == "check-in":
                document.status = "Checked In"
                self._write_appointment(document, document.save)
            else:
                if reason != "patient-request" or proposed is None or proposed.status != "Cancelled":
                    raise PermissionError("Native cancellation requires an approved scoped transition.")
                self.policy.cancel_native(document)
                document.reload()
        observed = self.policy.project(document)
        if ((observed.clinic, observed.patient, observed.practitioner, observed.service_unit)
                != (proposed.clinic, proposed.patient, proposed.practitioner, proposed.service_unit)
                or (observed.start, observed.end) != (proposed.start, proposed.end)
                or (previous and observed.name != previous.name)
                or (action in ("check-in", "cancel") and observed.status != proposed.status)):
            raise ValueError("Native appointment differs from authorized operation.")
        self.policy.audit(actor, action, observed)
        return observed


def transition_appointment(frappe, policy, *, recovery=None, **request):
    """Internal, fail-closed until native route containment is independently verified."""
    actor = frappe.session.user
    if not actor or actor in {"Guest", "Administrator"} or not policy.route_containment_verified():
        raise PermissionError("Scoped appointment routing is unavailable.")
    return change_appointment(AppointmentOperations(frappe, policy, recovery), actor=actor, **request)


class ConsultationOperations:
    """ERPNext invoice adapter with native validation and no submission method."""

    def __init__(self, frappe, persistence, recovery=None):
        self.frappe = frappe
        self.recovery = recovery
        self.persistence = persistence
        self.origins = ConsultationOrigins(frappe)

    def transaction(self):
        return savepoint(self.frappe, self.recovery)

    def can_prepare(self, actor, company):
        return self.persistence.can_prepare(actor, company)

    def lock_encounter(self, encounter_id):
        encounter = self.frappe.get_doc("Patient Encounter", encounter_id, for_update=True)
        encounter.check_permission("read")
        return encounter

    def read_appointment(self, encounter):
        if not encounter.get("appointment"):
            return None
        appointment = self.frappe.get_doc("Patient Appointment", encounter.appointment, for_update=True)
        appointment.check_permission("read")
        return appointment

    def lock_customer_scope(self, patient_id):
        return self.persistence.lock_customer_scope(patient_id)

    def read_owned_draft(self, encounter_id):
        with self.recovery.ownership_read() if self.recovery is not None else nullcontext():
            owned = self.origins.read_owned_draft(encounter_id)
        if owned is None:
            return None
        invoice = self.frappe.get_doc("Sales Invoice", owned.name, for_update=True)
        invoice.check_permission("read")
        if invoice.owner != owned.owner or owned.owner != self.frappe.session.user:
            raise PermissionError("Consultation draft ownership does not match the authorized actor.")
        self.check_invoice(invoice, owned.expected)
        return SimpleNamespace(name=owned.name, expected=owned.expected, persisted=owned.persisted)

    def read_approved_tariff(self, encounter, company):
        return self.persistence.read_approved_tariff(encounter, company)

    def insert_draft(self, draft):
        invoice = self.frappe.get_doc({
            "doctype": "Sales Invoice", "company": draft.company, "customer": draft.customer,
            "currency": draft.currency, "docstatus": 0, "update_stock": 0, "is_pos": 0,
            "items": [{
                "item_code": draft.item, "qty": draft.quantity, "rate": draft.rate,
                "reference_dt": "Patient Encounter", "reference_dn": draft.encounter,
            }],
        })
        previous = self.frappe.flags.get("asia_consultation_invoice")
        self.frappe.flags.asia_consultation_invoice = invoice
        try:
            invoice.insert()
        finally:
            self.frappe.flags.asia_consultation_invoice = previous
        invoice.reload()
        self.check_invoice(invoice, draft)
        self.origins.stage_draft(invoice.name, draft)
        return invoice.name

    @staticmethod
    def check_invoice(invoice, draft):
        if (invoice.docstatus != 0 or invoice.update_stock or invoice.is_pos
                or (invoice.company, invoice.customer, invoice.currency) != (draft.company, draft.customer, draft.currency)
                or len(invoice.items) != 1):
            raise ValueError("Native invoice differs from approved draft.")
        line = invoice.items[0]
        if ((line.item_code, line.reference_dt, line.reference_dn, Decimal(str(line.qty)), Decimal(str(line.rate)))
                != (draft.item, "Patient Encounter", draft.encounter, draft.quantity, draft.rate)):
            raise ValueError("Native invoice item differs from approved charge.")

    def read_draft_projection(self, name):
        return self.origins.read_draft_projection(name)

    def insert_origin(self, encounter, name, draft):
        self.origins.insert_origin(encounter, name, draft)

    def record_preparation(self, actor, encounter, name, company):
        self.origins.record_preparation(actor, encounter, name, company)


def prepare_native_consultation(frappe, persistence, *, encounter_id, patient_id, company, recovery=None):
    """Require a native draft lifecycle guard before creating any Sales Invoice."""
    actor = frappe.session.user
    if not actor or actor in {"Guest", "Administrator"} or not persistence.draft_guard_verified():
        raise PermissionError("Consultation draft routing is unavailable.")
    return prepare_consultation_draft(
        ConsultationOperations(frappe, persistence, recovery), actor=actor, encounter_id=encounter_id,
        patient_id=patient_id, company=company,
    )
