"""Internal, immutable association between a Stage A handoff and invoice."""

import frappe
from frappe import _


DOCTYPE = "ASIA Invoice Origin"


def get_origin_invoice(handoff):
    return frappe.db.get_value(DOCTYPE, handoff.name, "sales_invoice",
                               for_update=bool(handoff.draft_sales_invoice))


def require_matching_origin(handoff):
    invoice = get_origin_invoice(handoff)
    if (invoice or None) != (handoff.draft_sales_invoice or None):
        frappe.throw(_("The draft association requires controlled reconciliation."), frappe.ValidationError)
    return invoice


def record_origin(handoff_name, invoice_name):
    origin = frappe.get_doc({
        "doctype": DOCTYPE, "handoff": handoff_name, "sales_invoice": invoice_name,
    })
    previous = frappe.flags.get("asia_origin_insert")
    frappe.flags.asia_origin_insert = origin
    try:
        origin.insert(ignore_permissions=True)
    finally:
        frappe.flags.asia_origin_insert = previous
