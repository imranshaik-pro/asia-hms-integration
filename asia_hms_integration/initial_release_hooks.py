"""Frappe lifecycle registration for immutable consultation ownership."""

import frappe

from asia_hms_integration.initial_release_stores import ORIGIN, protect_consultation_invoice


def guard_consultation_invoice(invoice, method, *args, **kwargs):
    # On a site without the new DocType there can be no native owned draft.
    if invoice.name and frappe.db.table_exists(ORIGIN):
        protect_consultation_invoice(frappe, invoice, method)
