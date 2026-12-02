"""Post-model-sync registration of verified legacy Stage A draft links."""

import frappe
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions

from asia_hms_integration.invoice_draft import STAGE_A_WARNING
from asia_hms_integration.invoice_draft_snapshot import assert_snapshot_matches
from asia_hms_integration.invoice_draft_validation import assert_draft_safety
from asia_hms_integration.invoice_origin import DOCTYPE, record_origin


def _plan_origins(*, allow_missing_origin_doctype=False):
    """Validate existing associations and return the pending insert plan.

    Run against a quiesced site so the handoff, invoice and origin reads
    describe the same migration window.
    """
    links = frappe.get_all("ASIA Rx Handoff",
                           filters={"draft_sales_invoice": ["is", "set"]},
                           fields=["name", "draft_sales_invoice", "pharmacy_company",
                                   "patient", "invoice_tax_review_pending", "invoice_snapshot_hash"])
    known = {link.draft_sales_invoice for link in links}
    marked = set(frappe.get_all("Sales Invoice", filters={"remarks": ["like", "%" + STAGE_A_WARNING + "%"]},
                                pluck="name"))
    if marked - known or len(known) != len(links):
        frappe.throw("ASIA Stage A orphan or duplicate associations require reconciliation before migration.")
    expected_origins = {link.name: link.draft_sales_invoice for link in links}
    origins = {}
    if not allow_missing_origin_doctype or frappe.db.exists("DocType", DOCTYPE):
        origins = {origin.name: origin.sales_invoice for origin in
                   frappe.get_all(DOCTYPE, fields=["name", "sales_invoice"])}
    if any(expected_origins.get(name) != invoice for name, invoice in origins.items()):
        frappe.throw("An existing ASIA origin requires reconciliation before migration.")
    dimensions = get_accounting_dimensions()
    missing_origins = []
    for link in links:
        invoice = frappe.get_doc("Sales Invoice", link.draft_sales_invoice)
        if (invoice.docstatus != 0 or invoice.company != link.pharmacy_company
                or invoice.patient != link.patient or not link.invoice_tax_review_pending
                or STAGE_A_WARNING not in (invoice.remarks or "")):
            frappe.throw("An existing ASIA draft association requires reconciliation before migration.")
        try:
            assert_draft_safety(invoice)
            assert_snapshot_matches(invoice, link.invoice_snapshot_hash, dimensions, allow_legacy=True)
        except ValueError:
            frappe.throw("An existing ASIA draft failed integrity checks; reconcile before migration.")
        if link.name not in origins:
            missing_origins.append((link.name, invoice.name))

    return len(links), missing_origins


def legacy_origin_summary():
    """Validate legacy drafts and report counts without inserting origins."""
    total, pending = _plan_origins(allow_missing_origin_doctype=True)
    return {"linked_drafts": total, "registered_origins": total - len(pending), "pending_origins": len(pending)}


def execute():
    _, missing_origins = _plan_origins()
    # Frappe owns the patch transaction. Let insertion failures propagate.
    for handoff_name, invoice_name in missing_origins:
        record_origin(handoff_name, invoice_name)
