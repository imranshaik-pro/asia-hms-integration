"""Frappe lifecycle registration for immutable consultation ownership."""

import frappe

from asia_hms_integration.initial_release_stores import ORIGIN, protect_consultation_invoice


def guard_consultation_invoice(invoice, method, *args, **kwargs):
    # On a site without the new DocType there can be no native owned draft.
    if invoice.name and frappe.db.table_exists(ORIGIN):
        protect_consultation_invoice(frappe, invoice, method)


def guard_consultation_insert(invoice, method=None):
    """Require the server operation for the enabled consultation preparer."""
    if not frappe.conf.get("asia_consultation_preparation"):
        return
    from asia_hms_integration.consultation_preparation_api import ROLE
    has_role = frappe.db.get_value(
        "Has Role", {"parent": frappe.session.user, "parenttype": "User",
                     "parentfield": "roles", "role": ROLE}, "name", for_update=True,
    )
    if has_role and frappe.flags.get("asia_consultation_invoice") is not invoice:
        raise frappe.PermissionError("Use the guarded consultation draft operation.")
