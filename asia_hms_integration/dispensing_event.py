"""Dormant persistence primitive for a future authorized dispensing transaction."""

import hashlib
import json

import frappe

DOCTYPE = "ASIA Dispensing Event"


def _digest(values):
    payload = json.dumps(values, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def _canonical_quantity(quantity):
    _, digits, exponent = quantity.as_tuple()
    coefficient = "".join(map(str, digits))
    significant = coefficient.rstrip("0")
    return f"{significant}e{exponent + len(coefficient) - len(significant)}"


def stock_voucher_identity(voucher_type, voucher_name):
    if voucher_type not in ("Delivery Note", "Sales Invoice") or (
        not isinstance(voucher_name, str) or not voucher_name or voucher_name != voucher_name.strip()
    ):
        raise ValueError("A canonical stock voucher reference is required.")
    return _digest(("asia-dispensing-voucher-v1", voucher_type, voucher_name))


def record_locked_dispensing_event(request, uom, *, voucher_type, voucher_name):
    """Insert once inside the caller's locked transaction; propagate conflicts."""
    actor = frappe.session.user
    if actor in (None, "Guest", "Administrator") or actor != request.pharmacist or (
        "ASIA Pharmacist" not in frappe.get_roles(actor)
    ):
        frappe.throw("An authorized pharmacist must own the dispensing request.", frappe.PermissionError)
    if not isinstance(uom, str) or not uom or uom != uom.strip():
        raise ValueError("A canonical stock UOM is required.")

    quantity = _canonical_quantity(request.quantity)
    identity = _digest(("asia-dispensing-key-v1", request.handoff, request.request_key))
    fields = {
        "request_key": request.request_key, "handoff": request.handoff, "encounter": request.encounter,
        "prescription_line": request.prescription_line, "item": request.item, "batch": request.batch,
        "warehouse": request.warehouse, "quantity": quantity, "uom": uom, "pharmacist": actor,
    }
    digest = _digest(("asia-dispensing-payload-v1", sorted(fields.items())))
    voucher_identity = stock_voucher_identity(voucher_type, voucher_name)
    fields_to_read = ["name", "docstatus"]
    if voucher_type == "Sales Invoice":
        fields_to_read.append("update_stock")
    voucher = frappe.db.get_value(voucher_type, voucher_name, fields_to_read, as_dict=True, for_update=True)
    if not voucher or voucher.name != voucher_name or voucher.docstatus != 1 or (
        voucher_type == "Sales Invoice" and voucher.update_stock != 1
    ):
        raise ValueError("A submitted stock-posting voucher is required.")

    event = frappe.get_doc({
        "doctype": DOCTYPE, "request_identity": identity, "payload_hash": digest,
        "stock_voucher_type": voucher_type, "stock_voucher_name": voucher_name,
        "stock_voucher_identity": voucher_identity, **fields,
    })
    previous = frappe.flags.get("asia_dispensing_event_insert")
    frappe.flags.asia_dispensing_event_insert = event
    try:
        event.insert(ignore_permissions=True)
    finally:
        frappe.flags.asia_dispensing_event_insert = previous
    return event.name
