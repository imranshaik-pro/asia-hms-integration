"""Prepare a tax-pending Sales Invoice draft from a demo reviewed handoff.

Drafting is not dispensing. This endpoint never submits an invoice, reserves
stock, creates a payment, or certifies physical batch inspection. A separate,
not-yet-implemented Stage B is required before any invoice may be submitted.
"""

from collections import defaultdict
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import getdate, nowdate, now_datetime

from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
from erpnext.stock.doctype.batch.batch import get_batch_qty

from asia_hms_integration.api import _require_handoff_sharing, _require_roles, _settings
from asia_hms_integration.dispensing_stock_validation import has_sufficient_observed_stock
from asia_hms_integration.handoff_transaction import handoff_service_write, lock_prescription
from asia_hms_integration.invoice_draft_validation import (
    assert_draft_safety,
    assert_source_prescription,
    choose_active_price,
    positive_quantity,
)
from asia_hms_integration.invoice_draft_snapshot import assert_snapshot_matches, snapshot_hash
from asia_hms_integration.invoice_origin import DOCTYPE as ORIGIN_DOCTYPE, record_origin, require_matching_origin

# Known staging configuration, not a GST/tax policy. Change only after review.
DEMO_PRICE_LIST = "Standard Selling"
MAX_INVOICE_LINES = 30
STAGE_A_WARNING = "ASIA DEMO ONLY | TAX REVIEW PENDING | NOT A FINAL BILL."


def _linked_draft_response(handoff, invoice, reused=False):
    if invoice.docstatus != 0 or invoice.company != handoff.pharmacy_company:
        frappe.throw(_("Linked invoice was changed; administrator review is required."))
    if invoice.customer != frappe.db.get_value("Patient", handoff.patient, "customer"):
        frappe.throw(_("Linked invoice customer does not match the patient."))
    if not handoff.invoice_tax_review_pending:
        frappe.throw(_("Linked draft lost its tax-pending audit flag; administrator review required."))
    if len(invoice.items) != len(handoff.items):
        frappe.throw(_("Linked invoice items were changed; administrator review required."))
    for invoiced, reviewed in zip(invoice.items, handoff.items):
        if (
            invoiced.item_code != reviewed.medication_item
            or invoiced.batch_no != reviewed.reviewed_batch_no
            or Decimal(str(invoiced.qty)) != Decimal(str(reviewed.quantity_to_dispense))
        ):
            frappe.throw(_("Linked invoice no longer matches the reviewed prescription."))
    try:
        assert_draft_safety(invoice)
    except ValueError as exc:
        frappe.throw(_(str(exc)))
    if reused:
        try:
            assert_snapshot_matches(
                invoice, handoff.get("invoice_snapshot_hash"), get_accounting_dimensions(), allow_legacy=True
            )
        except ValueError as exc:
            frappe.throw(_(str(exc)))
    return {
        "name": invoice.name,
        "handoff": handoff.name,
        "status": "Draft",
        "already_created": reused,
        "pre_tax_estimate": invoice.net_total,
        "currency": invoice.currency,
        "tax_review_pending": True,
        "billing_authorized": False,
        "dispensing_authorized": False,
        "stock_reserved": False,
        "stock_deducted": False,
        "submission_blocked": True,
    }


def _check_account(name, company, root_type):
    row = frappe.db.get_value(
        "Account", name, ["company", "disabled", "is_group", "root_type", "account_type"], as_dict=True
    ) if name else None
    if not row or row.company != company or row.disabled or row.is_group or row.root_type != root_type:
        frappe.throw(_("Invalid {0} account for pharmacy company.").format(root_type))
    if root_type == "Asset" and row.account_type != "Receivable":
        frappe.throw(_("The pharmacy receivable account must have Account Type Receivable."))


def _draft_items(handoff, settings, currency):
    if not handoff.items or len(handoff.items) > MAX_INVOICE_LINES:
        frappe.throw(_("A draft requires 1–30 reviewed prescription rows."))

    price_list = frappe.db.get_value(
        "Price List", DEMO_PRICE_LIST, ["enabled", "selling", "currency"], as_dict=True
    )
    if (
        not price_list or not price_list.enabled or not price_list.selling
        or price_list.currency != currency
    ):
        frappe.throw(_("Standard Selling must be an enabled INR selling Price List."))

    today = getdate(nowdate())
    line_items = []
    by_batch, by_item = defaultdict(Decimal), defaultdict(Decimal)

    for row in handoff.items:
        code = row.medication_item
        if not code or row.quantity_needs_review:
            frappe.throw(_("Every medicine requires a completed quantity review."))
        try:
            qty = positive_quantity(row.quantity_to_dispense)
        except ValueError as exc:
            frappe.throw(_(str(exc)))

        item = frappe.db.get_value(
            "Item", code,
            ["disabled", "is_stock_item", "has_batch_no", "has_expiry_date", "stock_uom"],
            as_dict=True,
        )
        if (
            not item or item.disabled or not item.is_stock_item
            or not item.has_batch_no or not item.has_expiry_date or not item.stock_uom
        ):
            frappe.throw(_("Medicine is not an active batch/expiry-tracked stock Item: {0}").format(code))
        if frappe.db.get_value("UOM", item.stock_uom, "must_be_whole_number"):
            if qty != qty.to_integral_value():
                frappe.throw(_("A whole-number quantity is required for {0}.").format(code))

        batch_no = row.reviewed_batch_no
        if not batch_no or not row.reviewed_batch_expiry:
            frappe.throw(_("Missing previously reviewed batch/expiry for {0}.").format(code))
        batch = frappe.db.get_value(
            "Batch", batch_no, ["item", "expiry_date", "disabled"], as_dict=True
        )
        if not batch or batch.disabled or batch.item != code or not batch.expiry_date:
            frappe.throw(_("Batch is missing, disabled or not assigned to {0}.").format(code))
        expiry = getdate(batch.expiry_date)
        if expiry <= today or expiry != getdate(row.reviewed_batch_expiry):
            frappe.throw(_("Batch expiry has changed or expired; repeat review."))

        prices = frappe.get_all(
            "Item Price",
            filters={
                "item_code": code, "price_list": DEMO_PRICE_LIST,
                "selling": 1, "currency": currency,
            },
            fields=["price_list_rate", "uom", "valid_from", "valid_upto"],
            page_length=100,
        )
        try:
            rate = choose_active_price(prices, item.stock_uom, today)
        except ValueError as exc:
            frappe.throw(_("{0}: {1}").format(code, str(exc)))

        by_batch[(code, batch_no)] += qty
        by_item[code] += qty
        line_items.append({
            "item_code": code,
            "qty": float(qty),
            "uom": item.stock_uom,
            "stock_uom": item.stock_uom,
            "conversion_factor": 1,
            "warehouse": settings.pharmacy_warehouse,
            "batch_no": batch_no,
            "use_serial_batch_fields": 1,
            "rate": float(rate),
            "price_list_rate": float(rate),
        })

    # Fresh observations only; they are NOT reservations or physical confirmation.
    for (code, batch_no), qty in by_batch.items():
        actual = get_batch_qty(
            batch_no=batch_no, warehouse=settings.pharmacy_warehouse, item_code=code
        )
        if not has_sufficient_observed_stock(qty, actual):
            frappe.throw(_("Insufficient current batch stock for {0}/{1}.").format(code, batch_no))

    for code, qty in by_item.items():
        bin_row = frappe.db.get_value(
            "Bin", {"item_code": code, "warehouse": settings.pharmacy_warehouse},
            ["actual_qty", "reserved_qty"], as_dict=True,
        )
        if not bin_row or not has_sufficient_observed_stock(qty, bin_row.actual_qty, bin_row.reserved_qty):
            frappe.throw(_("Insufficient current unreserved warehouse stock for {0}.").format(code))

    return line_items


def _authorize_draft(handoff_name, demo_acknowledged):
    _require_roles({"ASIA Pharmacist"})
    settings = _settings()
    _require_handoff_sharing(settings)
    if demo_acknowledged not in (1, "1", True):
        frappe.throw(_("Acknowledge this is tax-pending draft preparation only."))
    if not isinstance(handoff_name, str) or not handoff_name.strip():
        frappe.throw(_("Specify a prescription handoff."))
    return settings


@frappe.whitelist(methods=["POST"])
def prepare_invoice_draft(handoff_name, demo_acknowledged=0):
    """Create (once) an inert, visibly tax-pending pre-tax estimate."""
    request = getattr(frappe.local, "request", None)
    can_restart = (
        request is not None
        and request.method == "POST"
        and request.path in (
            f"/api/method/{__name__}.prepare_invoice_draft",
            f"/api/v1/method/{__name__}.prepare_invoice_draft",
        )
        and frappe.db.db_type == "mariadb"
        and frappe.db.transaction_writes == 0
        and not frappe.db._disable_transaction_control
    )
    settings = _authorize_draft(handoff_name, demo_acknowledged)
    try:
        encounter, handoff = lock_prescription(handoff_name, settings)
    except frappe.QueryDeadlockError as exc:
        cause = exc.__cause__
        if (not can_restart or frappe.db.transaction_writes
                or not cause or cause.args[:1] != (1020,)):
            raise
        # MariaDB rolled back the stale snapshot. Reset Frappe's transaction
        # state before reauthorizing and obtaining fresh documents and locks.
        frappe.db.rollback()
        settings = _authorize_draft(handoff_name, demo_acknowledged)
        encounter, handoff = lock_prescription(handoff_name, settings)
    if handoff.status != "Batch Data Reviewed" or not (
        handoff.quantity_reviewed_at and handoff.batch_reviewed_at and handoff.batch_stock_checked_at
    ):
        frappe.throw(_("Complete quantity and demo batch data review before drafting."))

    try:
        assert_source_prescription(encounter, handoff)
    except ValueError as exc:
        frappe.throw(_(str(exc)))

    customer = frappe.db.get_value("Patient", handoff.patient, "customer")
    customer_row = frappe.db.get_value(
        "Customer", customer, ["name", "disabled"], as_dict=True
    ) if customer else None
    if not customer_row or customer_row.disabled:
        frappe.throw(_("The Patient must link to an enabled ERPNext Customer."))

    origin_invoice = require_matching_origin(handoff)
    if origin_invoice:
        try:
            invoice = frappe.get_doc("Sales Invoice", origin_invoice, for_update=True)
        except frappe.DoesNotExistError:
            frappe.throw(_("Linked draft is missing; administrator review is required."))
        return _linked_draft_response(handoff, invoice, reused=True)

    company = frappe.db.get_value(
        "Company", settings.pharmacy_company,
        ["default_currency", "default_receivable_account", "default_income_account"],
        as_dict=True,
    )
    if not company or not company.default_currency:
        frappe.throw(_("Configure the pharmacy Company's accounting defaults."))
    _check_account(company.default_receivable_account, settings.pharmacy_company, "Asset")
    _check_account(company.default_income_account, settings.pharmacy_company, "Income")

    cost_centers = frappe.get_all(
        "Cost Center",
        filters={"company": settings.pharmacy_company, "is_group": 0, "disabled": 0},
        fields=["name"], page_length=2,
    )
    if len(cost_centers) != 1:
        frappe.throw(_("Configure exactly one active leaf pharmacy Cost Center for this demo."))
    cost_center = cost_centers[0].name

    line_items = _draft_items(handoff, settings, company.default_currency)
    for item in line_items:
        item["income_account"] = company.default_income_account
        item["cost_center"] = cost_center

    today = nowdate()
    invoice_values = {
        "doctype": "Sales Invoice",
        "company": settings.pharmacy_company,
        "customer": customer,
        "patient": handoff.patient,
        "patient_name": encounter.patient_name,
        "ref_practitioner": handoff.practitioner,
        "posting_date": today,
        "due_date": today,
        "currency": company.default_currency,
        "debit_to": company.default_receivable_account,
        "selling_price_list": DEMO_PRICE_LIST,
        "set_warehouse": settings.pharmacy_warehouse,
        "docstatus": 0,
        "is_pos": 0,
        "update_stock": 0,
        "taxes": [],
        "items": line_items,
        "remarks": (
            STAGE_A_WARNING + " Source handoff: {0}. Pre-tax estimate only. Physical packs have NOT "
            "been independently inspected; no stock is reserved, billed or dispensed. "
            "SUBMISSION IS BLOCKED pending a separately approved Stage B."
        ).format(handoff.name),
    }
    # Only this server-built document bypasses the generic invoice Create check.
    invoice = frappe.get_doc(invoice_values)
    prior_insert = frappe.flags.get("asia_invoice_insert_doc")
    frappe.flags.asia_invoice_insert_doc = invoice
    try:
        invoice.insert(ignore_permissions=True)
    finally:
        frappe.flags.asia_invoice_insert_doc = prior_insert
    invoice = frappe.get_doc("Sales Invoice", invoice.name)
    for field in ("company", "customer", "patient", "ref_practitioner", "currency",
                  "debit_to", "selling_price_list", "set_warehouse", "posting_date", "due_date", "remarks"):
        if str(invoice.get(field) or "") != str(invoice_values[field] or ""):
            frappe.throw(_("Invoice header changed during draft creation."))

    try:
        assert_draft_safety(invoice)
    except ValueError as exc:
        frappe.throw(_(str(exc)))
    if len(invoice.items) != len(line_items):
        frappe.throw(_("Invoice item count changed unexpectedly."))
    for actual, expected in zip(invoice.items, line_items):
        if (
            actual.item_code != expected["item_code"]
            or actual.batch_no != expected["batch_no"]
            or actual.warehouse != expected["warehouse"]
            or Decimal(str(actual.qty)) != Decimal(str(expected["qty"]))
            or Decimal(str(actual.rate)) != Decimal(str(expected["rate"]))
            or Decimal(str(actual.price_list_rate)) != Decimal(str(expected["price_list_rate"]))
            or actual.serial_and_batch_bundle
        ):
            frappe.throw(_("Invoice values changed during draft creation; review configuration."))

    record_origin(handoff.name, invoice.name)
    handoff.draft_sales_invoice = invoice.name
    handoff.invoice_drafted_by = frappe.session.user
    handoff.invoice_drafted_at = now_datetime()
    handoff.invoice_tax_review_pending = 1
    handoff.invoice_snapshot_hash = snapshot_hash(invoice, get_accounting_dimensions())
    with handoff_service_write(handoff):
        handoff.save(ignore_permissions=True)
    handoff.add_comment(
        "Info",
        text="Demo draft Sales Invoice {0} prepared for tax review only. "
        "No invoice submission, stock movement, reservation, payment or dispensing.".format(invoice.name),
    )
    return _linked_draft_response(handoff, invoice)


def _draft_link(name):
    if not name:
        return None
    fields = ["name", "invoice_snapshot_hash"]
    origin = frappe.db.get_value(ORIGIN_DOCTYPE, {"sales_invoice": name}, "handoff")
    if origin:
        linked = frappe.db.get_value(
            "ASIA Rx Handoff", {"name": origin, "draft_sales_invoice": name}, fields, as_dict=True,
        )
        # Keep lifecycle guards active even if the handoff or backlink is missing.
        return linked or frappe._dict(name=origin, invoice_snapshot_hash=None)
    return frappe.db.get_value(
        "ASIA Rx Handoff", {"draft_sales_invoice": name}, fields, as_dict=True,
    )


def _marked_draft(doc):
    return bool(doc and STAGE_A_WARNING in (doc.get("remarks") or ""))


def _block_lifecycle():
    frappe.throw(_("Retain the ASIA Stage A draft for controlled reconciliation."), frappe.PermissionError)


def block_linked_invoice_copy(doc, method=None):
    if frappe.flags.get("asia_invoice_insert_doc") is doc:
        return
    if _marked_draft(doc) or any(_draft_link(doc.get(field)) for field in ("amended_from", "return_against")):
        _block_lifecycle()


def block_linked_invoice_removal(doc, method=None):
    if _marked_draft(doc) or _draft_link(doc.name):
        _block_lifecycle()


def block_linked_invoice_rename(doc, method, old, new, merge=False):
    block_linked_invoice_removal(doc)
    if merge and new and frappe.db.exists("Sales Invoice", new):
        block_linked_invoice_removal(frappe.get_doc("Sales Invoice", new))


def protect_linked_draft(doc, method=None):
    """Protect linked drafts and quarantine marked invoices with broken links."""
    linked = _draft_link(doc.name)
    if not linked:
        if frappe.flags.get("asia_invoice_insert_doc") is not doc and (
            _marked_draft(doc) or _marked_draft(doc.get_doc_before_save())
        ):
            _block_lifecycle()
        return
    try:
        assert_draft_safety(doc)
        assert_snapshot_matches(doc, linked.invoice_snapshot_hash, get_accounting_dimensions())
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.PermissionError)


def block_linked_invoice_submission(doc, method=None):
    if _marked_draft(doc) or _draft_link(doc.name):
        frappe.throw(
            _("ASIA demo invoice submission is disabled. Taxes and physical dispensing "
              "are pending a separately approved Stage B."),
            frappe.PermissionError,
        )
