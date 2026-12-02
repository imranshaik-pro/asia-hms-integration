"""Dormant preflight for patient billing from an owned Delivery Note."""

from asia_hms_integration.dispensing_delivery_billing import _identity, validate_delivery_billing
from asia_hms_integration.dispensing_delivery_bundle import project_delivery_ownership
from asia_hms_integration.dispensing_request_validation import _quantity
from asia_hms_integration.native_encounter_source import validate_outpatient_source


def resolve_patient_customer(patient, customer, *, patient_id, company, linked_patients, eligible_companies):
    """Resolve the existing native link using a complete current reverse lookup."""
    if (not _identity(patient_id, company, patient.name, patient.customer, customer.name)
            or patient.name != patient_id or patient.customer != customer.name
            or patient.status != "Active" or type(customer.disabled) is not int or customer.disabled != 0
            or type(customer.is_internal_customer) is not int or customer.is_internal_customer != 0
            or company not in eligible_companies):
        raise ValueError("An active patient and eligible, unchanged Customer link are required.")
    if tuple(linked_patients) != (patient_id,):
        raise ValueError("Customer ownership is missing or ambiguous.")
    return customer.name


def preflight_delivery_invoice(fill, delivery_name, reader):
    """Check a current locked draft projection without creating or posting records.

    The future reader must authorize first, then lock encounter, handoff,
    Patient, Customer, fill and delivery billing ownership in a consistent
    order. Reverse links and competing invoice history must be complete.
    Existing draft names may only come from trusted ownership, never the request.
    """
    reader.authorize(fill.scope)
    with reader.transaction():
        state = reader.read_locked_snapshot(fill.scope, delivery_name)
        if state.owned_fill != fill or state.owned_voucher != ("Delivery Note", delivery_name):
            raise ValueError("Delivery voucher ownership differs from the committed fill.")
        if state.encounter.get("name") != fill.encounter:
            raise ValueError("Billing encounter differs from the owned fill.")
        validate_outpatient_source(state.encounter, patient=fill.patient, clinic_company=fill.clinic,
                                   appointment=state.appointment)
        customer = resolve_patient_customer(
            state.patient, state.customer, patient_id=fill.patient, company=fill.pharmacy,
            linked_patients=state.linked_patients, eligible_companies=state.eligible_companies,
        )
        if (state.delivery.name != delivery_name or state.delivery.customer != customer
                or state.invoice.patient != fill.patient):
            raise ValueError("Billing documents are outside the verified patient and delivery scope.")
        owned = project_delivery_ownership(
            state.delivery, fill, state.row_sources, state.bundles, approved_factors=state.approved_factors,
        )
        validate_delivery_billing(
            state.delivery, state.invoice, owned_rows=owned, approved_factors=state.approved_factors,
        )
        if state.competing_invoice_names:
            raise ValueError("Delivery already has a competing invoice or billing claim.")
        if state.owned_draft_name is not None and state.invoice.name != state.owned_draft_name:
            raise ValueError("Draft does not match committed invoice ownership.")
        if (_quantity(state.invoice.discount_amount, "Invoice discount")
                or _quantity(state.invoice.additional_discount_percentage, "Invoice discount percentage")
                or set(state.approved_prices) != owned.keys()):
            raise ValueError("Draft pricing does not match approved delivery rows.")
        for row in state.invoice.items:
            rate, discount = state.approved_prices[row.dn_detail]
            if (_quantity(row.rate, "Draft rate") != _quantity(rate, "Approved rate")
                    or _quantity(row.discount_percentage, "Draft discount percentage")
                    != _quantity(discount, "Approved discount percentage")):
                raise ValueError("Draft pricing does not match approved delivery rows.")
        return state.owned_draft_name
