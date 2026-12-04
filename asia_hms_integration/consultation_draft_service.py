"""Dormant consultation draft orchestration using a trusted transaction adapter."""

from dataclasses import dataclass
from decimal import Decimal

from asia_hms_integration.native_billing_preflight import resolve_patient_customer
from asia_hms_integration.native_encounter_source import validate_outpatient_source


@dataclass(frozen=True)
class ConsultationDraft:
    encounter: str
    patient: str
    customer: str
    company: str
    item: str
    tariff_revision: str
    currency: str
    rate: Decimal
    quantity: int = 1
    docstatus: int = 0
    update_stock: int = 0
    tax_review_pending: bool = True


def prepare_consultation_draft(store, *, actor, encounter_id, patient_id, company):
    """Create/replay only through trusted storage with an atomic unique source origin.

    A future native adapter must serialize on the encounter and its origin, use
    current reads, apply standard document validation and compare persisted
    draft ownership and lines (including posting flags) on readback. It must
    roll back every write if any validation or audit step fails.
    """
    with store.transaction():
        if not store.can_prepare(actor, company):
            raise PermissionError("Consultation draft access denied.")
        encounter = store.lock_encounter(encounter_id)
        if not encounter or encounter.get("name") != encounter_id:
            raise PermissionError("Consultation source is outside permitted scope.")
        validate_outpatient_source(encounter, patient=patient_id, clinic_company=company,
                                   appointment=store.read_appointment(encounter))
        customer_state = store.lock_customer_scope(patient_id)
        customer = resolve_patient_customer(
            customer_state.patient, customer_state.customer, patient_id=patient_id, company=company,
            linked_patients=customer_state.linked_patients, eligible_companies=customer_state.eligible_companies,
        )
        existing = store.read_owned_draft(encounter_id)
        if existing is not None:
            expected = existing.expected
            if (type(expected) is not ConsultationDraft
                    or (expected.encounter, expected.patient, expected.customer, expected.company)
                    != (encounter_id, patient_id, customer, company)
                    or expected.docstatus != 0
                    or expected.update_stock != 0 or expected.quantity != 1 or not expected.tax_review_pending
                    or existing.persisted != expected or not existing.name):
                raise ValueError("Existing consultation draft requires reconciliation.")
            return existing.name

        tariff = store.read_approved_tariff(encounter, company)
        if (tariff is None or tariff.company != company or tariff.approved is not True or tariff.enabled is not True
                or tariff.stock_item is not False or not tariff.item or not tariff.revision or not tariff.currency
                or not isinstance(tariff.rate, Decimal) or not tariff.rate.is_finite() or tariff.rate <= 0):
            raise ValueError("A company-approved non-stock consultation tariff is required.")
        draft = ConsultationDraft(encounter_id, patient_id, customer, company,
                                  tariff.item, tariff.revision, tariff.currency, tariff.rate)
        name = store.insert_draft(draft)
        if not name or store.read_draft_projection(name) != draft:
            raise ValueError("Persisted consultation draft differs from approved charge.")
        store.insert_origin(encounter_id, name, draft)
        store.record_preparation(actor, encounter_id, name, company)
        return name
