"""Dormant, read-only preparation for a future dispensing transaction."""

from decimal import Decimal, Inexact, localcontext

import frappe

from asia_hms_integration.api import _require_handoff_sharing, _settings
from asia_hms_integration.dispensing_request_validation import validate_dispensing_request
from asia_hms_integration.dispensing_stock_validation import has_sufficient_observed_stock
from asia_hms_integration.handoff_transaction import lock_prescription
from asia_hms_integration.invoice_draft_validation import assert_source_prescription


def prepare_locked_dispensing(request, uom, *, read_history, read_stock):
    """Read through future transaction adapters without writing or releasing locks.

    History must be a current, complete read for the locked handoff. Stock
    observations must be fresh and scoped to the requested item/batch/warehouse.
    No production adapters or posting caller are registered.
    """
    actor = frappe.session.user
    if (actor in (None, "Guest", "Administrator") or actor != request.pharmacist
            or "ASIA Pharmacist" not in frappe.get_roles(actor)):
        frappe.throw("An authorized pharmacist must own the dispensing request.", frappe.PermissionError)

    settings = _settings()
    _require_handoff_sharing(settings)
    encounter, handoff = lock_prescription(request.handoff, settings)
    if request.encounter != encounter.name or request.warehouse != settings.pharmacy_warehouse:
        raise ValueError("Dispensing source or warehouse differs from the approved scope.")
    assert_source_prescription(encounter, handoff)
    rows = [row for row in handoff.items if row.get("source_row") == request.prescription_line]
    if len(rows) != 1 or rows[0].get("medication_item") != request.item:
        raise ValueError("Dispensing line does not match the source prescription.")
    row = rows[0]

    history = tuple(read_history(request.handoff))
    if any(event.request.handoff != request.handoff or not event.stock_voucher_identity for event in history):
        raise ValueError("Dispensing history requires reconciliation.")
    by_request = {event.request.request_key: event for event in history}
    if len(by_request) != len(history):
        raise ValueError("Dispensing request identity is duplicated.")
    if len({event.stock_voucher_identity for event in history}) != len(history):
        raise ValueError("Dispensing voucher ownership requires reconciliation.")
    event = by_request.get(request.request_key)
    if event is not None:
        if event.uom != uom:
            raise ValueError("Dispensing request key conflicts with the committed event.")
        validate_dispensing_request(request, authorized=None, committed=None, existing=event.request)
        return "retry", event.name

    if handoff.status != "Batch Data Reviewed" or not (
        handoff.quantity_reviewed_at and handoff.batch_reviewed_at and handoff.batch_stock_checked_at
    ) or row.get("quantity_needs_review") or row.get("reviewed_batch_no") != request.batch:
        raise ValueError("Complete quantity and batch data review before preparing dispensing.")

    line_history = [event for event in history if event.request.prescription_line == request.prescription_line]
    if any(event.uom != uom or event.request.item != request.item for event in line_history):
        raise ValueError("Dispensing history has inconsistent item or stock UOM.")
    with localcontext() as context:
        context.traps[Inexact] = True
        committed = sum((event.request.quantity for event in line_history), Decimal(0))
    validate_dispensing_request(request, authorized=row.get("quantity_to_dispense"), committed=committed)

    stock = read_stock(request.item, request.batch, request.warehouse)
    if (not stock or not stock.item_eligible or stock.stock_uom != uom
            or (stock.whole_units_only and request.quantity != request.quantity.to_integral_value())
            or stock.batch_item != request.item or stock.batch_disabled or not stock.expiry
            or stock.expiry.isoformat() != str(row.get("reviewed_batch_expiry")) or stock.expiry <= stock.today):
        raise ValueError("Item, stock UOM, batch or expiry requires fresh review.")
    if not (has_sufficient_observed_stock(request.quantity, stock.batch_actual)
            and has_sufficient_observed_stock(request.quantity, stock.actual, stock.reserved)):
        raise ValueError("Insufficient or invalid current stock.")
    return "new", None
