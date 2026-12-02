"""Pure validation helpers for the ASIA demo-only Sales Invoice draft stage.

This module does not import Frappe. Pricing is a pre-tax estimate; there is no
authorization to submit, charge, reserve stock or dispense.
"""

from datetime import date
from decimal import Decimal, InvalidOperation


def _decimal(value):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("Invalid money or quantity value.") from exc
    if not result.is_finite():
        raise ValueError("Money and quantities must be finite.")
    return result


def positive_quantity(value):
    quantity = _decimal(value)
    if quantity <= 0:
        raise ValueError("Prescription quantity must be positive.")
    return quantity


def _date(value):
    if not value:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Malformed Item Price validity date.") from exc


def choose_active_price(prices, stock_uom, today):
    """Choose exactly one current UOM-specific rate, else one generic rate.

    The caller must already filter by Item, selling Price List, and currency.
    Ambiguous, expired, zero, negative or non-finite prices fail closed.
    """
    if not isinstance(today, date):
        raise ValueError("A valid pricing date is required.")
    specific, generic = [], []
    for price in prices:
        valid_from, valid_upto = _date(price.get("valid_from")), _date(price.get("valid_upto"))
        if (valid_from and valid_from > today) or (valid_upto and valid_upto < today):
            continue
        uom = price.get("uom")
        if uom not in (None, "", stock_uom):
            continue
        (specific if uom == stock_uom else generic).append(price)

    chosen = specific if specific else generic
    if len(chosen) != 1:
        raise ValueError("Exactly one current Item Price is required for each medicine.")
    rate = _decimal(chosen[0].get("price_list_rate"))
    if rate <= 0:
        raise ValueError("The active Item Price must be positive.")
    return rate


def _prescription_rows(rows, identifier, medicine_field):
    indexed = {}
    for row in rows:
        key = row.get(identifier)
        medicine = row.get(medicine_field)
        if not key or key in indexed or not medicine:
            raise ValueError("A prescription row is unidentified, duplicated, or lacks a stock Item.")
        indexed[key] = (medicine, row.get("dosage") or "", row.get("period") or "")
    return indexed


def assert_source_prescription(encounter, handoff):
    """Require an exact match of outpatient prescription rows and stable identities."""
    if (
        encounter.get("inpatient_record")
        or not encounter.get("patient")
        or encounter.get("patient") != handoff.get("patient")
        or encounter.get("practitioner") != handoff.get("practitioner")
    ):
        raise ValueError("Handoff identity differs from the outpatient prescription.")
    source = _prescription_rows(encounter.get("drug_prescription") or [], "name", "drug_code")
    reviewed = _prescription_rows(handoff.get("items") or [], "source_row", "medication_item")
    if not source or source != reviewed:
        raise ValueError("Handoff rows differ from the source prescription.")


def assert_draft_safety(doc):
    """Reject any billing/stock/payment behaviour beyond an inert tax-pending draft."""
    if doc.get("docstatus") not in (None, 0):
        raise ValueError("The ASIA invoice must remain a draft.")
    if doc.get("update_stock") or doc.get("is_pos"):
        raise ValueError("Draft invoices cannot update stock or use POS.")
    if doc.get("taxes") or doc.get("taxes_and_charges"):
        raise ValueError("Tax rows must not be used until Stage B is reviewed.")
    if any(_decimal(doc.get(field) or 0) != 0 for field in (
        "total_taxes_and_charges", "base_total_taxes_and_charges",
    )):
        raise ValueError("Unexpected tax calculation on tax-pending draft.")
    if doc.get("is_return") or doc.get("is_debit_note") or doc.get("return_against"):
        raise ValueError("Draft invoices cannot be returns or debit notes.")
    if doc.get("packed_items") or any(row.get("serial_and_batch_bundle") for row in doc.get("items") or []):
        raise ValueError("Draft invoices cannot attach a stock bundle.")
    if (
        _decimal(doc.get("paid_amount") or 0) != 0
        or _decimal(doc.get("base_paid_amount") or 0) != 0
        or _decimal(doc.get("write_off_amount") or 0) != 0
        or _decimal(doc.get("base_write_off_amount") or 0) != 0
        or doc.get("advances")
        or doc.get("payments")
    ):
        raise ValueError("Draft invoices cannot record or allocate payments.")
