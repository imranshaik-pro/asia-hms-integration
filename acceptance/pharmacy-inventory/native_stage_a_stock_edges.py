"""Additional native checks confined to the job-owned synthetic Stage A site."""

import json
from decimal import Decimal

import frappe
from frappe.permissions import add_permission, update_permission_property
from frappe.utils import nowdate

from native_stage_a_stock import available_qty, require_job_site

HANDOFF = "ASIA Rx Handoff"
INVOICE = "Sales Invoice"


def review_snapshot(name):
    """Compare full records locally; never emit raw clinical or audit records."""
    handoff = frappe.get_doc(HANDOFF, name)
    return {
        "handoff": handoff.as_dict(),
        "comments": frappe.get_all(
            "Comment", filters={"reference_doctype": HANDOFF, "reference_name": name},
            fields=["*"], order_by="name",
        ),
        "invoices": frappe.db.count(INVOICE),
        "origins": frappe.db.count("ASIA Invoice Origin"),
    }


def _expect_permission_denial(result, scenario):
    status, payload = result
    assert (status, payload.get("exc_type")) == (403, "PermissionError"), (
        f"Native stock edge {scenario}: expected HTTP 403 PermissionError; got HTTP {status}"
    )


def _prepare_review_fixtures(insert, fixtures):
    require_job_site()
    item = frappe.get_doc("Item", fixtures.item)
    other = insert(
        "Item", item_code="ASIA-CI-OTHER-BATCHED", item_name="ASIA CI Other Batch Item",
        item_group=item.item_group, stock_uom=item.stock_uom, is_stock_item=1,
        has_batch_no=1, has_expiry_date=1,
    )
    wrong_item_batch = insert(
        "Batch", batch_id="ASIA-CI-OTHER-ITEM-LOT", item=other.name,
        manufacturing_date=nowdate(), expiry_date=fixtures.expiry,
    )
    unrelated_batch = insert(
        "Batch", batch_id="ASIA-CI-UNRELATED-LOT", item=item.name,
        manufacturing_date=nowdate(), expiry_date=fixtures.expiry,
    )
    source_name = frappe.db.get_value(HANDOFF, fixtures.handoffs["creation"][0], "source_encounter")
    source = frappe.get_doc("Patient Encounter", source_name)
    encounter = insert(
        "Patient Encounter", patient=source.patient, company=source.company,
        practitioner=source.practitioner, appointment_type=source.appointment_type,
        drug_prescription=[{
            key: row.get(key) for key in (
                "drug_code", "drug_name", "period", "dosage_form",
                "dosage_by_interval", "interval", "interval_uom",
            )
        } for row in source.drug_prescription],
    )
    encounter.submit()
    name = frappe.db.get_value(HANDOFF, {"source_encounter": encounter.name}, "name")
    assert name
    handoff = frappe.get_doc(HANDOFF, name)
    assert len(handoff.items) == 1 and handoff.items[0].medication_item == item.name
    frappe.db.commit()
    return handoff.name, handoff.items[0].name, wrong_item_batch.name, unrelated_batch.name


def run_review_edges(site, fixtures, site_connection, insert, request, rpc_request,
                     required_message, assert_validation_denial, quantity, inventory):
    with site_connection(site):
        name, row, wrong_item_batch, unrelated_batch = _prepare_review_fixtures(insert, fixtures)
    confirmation = request(
        site, "review.confirm_quantities", fixtures.pharmacist_auth,
        handoff_name=name, quantities=[{"row_name": row, "quantity": quantity}],
        review_note="Synthetic stock-edge review",
    )
    assert required_message(confirmation, "Native stock edge quantity review")["status"] == "Quantity Reviewed"
    with site_connection(site):
        original = review_snapshot(name)
        baseline = inventory()

    def review(auth, batch, expiry):
        return request(
            site, "batch_review.review_batch_data", auth,
            handoff_name=name, reviews=[{"row_name": row, "batch_no": batch, "observed_expiry": expiry}],
            review_note="Synthetic stock-edge validation", demo_acknowledged=1,
        )

    for scenario, batch, expiry, reason in (
        ("wrong-item", wrong_item_batch, fixtures.expiry, "belongs to another Item"),
        ("malformed-expiry", fixtures.batch, "not-an-expiry", "valid expiry date"),
    ):
        assert_validation_denial(review(fixtures.pharmacist_auth, batch, expiry), reason, scenario)
        with site_connection(site):
            assert review_snapshot(name) == original
            assert inventory() == baseline
        print(f"PASS native stock edge {scenario}: HTTP 417 ValidationError; no handoff, audit or stock writes.",
              flush=True)

    _expect_permission_denial(review(fixtures.outsider_auth, fixtures.batch, fixtures.expiry), "outsider-review")
    native_result = rpc_request(
        site, "erpnext.stock.doctype.batch.batch.get_batch_qty", fixtures.outsider_auth,
        batch_no=fixtures.batch, warehouse=fixtures.warehouse, item_code=fixtures.item,
    )
    _expect_permission_denial(native_result, "outsider-native-batch-lookup")
    with site_connection(site):
        assert frappe.has_permission("Batch", "select", doc=fixtures.batch, user=fixtures.pharmacist)
        assert not frappe.has_permission("Batch", "select", doc=unrelated_batch, user=fixtures.pharmacist)
        assert not frappe.has_permission("Batch", "write", user=fixtures.pharmacist)
        assert review_snapshot(name) == original
        assert inventory() == baseline
    print("PASS native outsider denials and pharmacist Batch document select boundaries.", flush=True)


def _deny_invoice_write(invoice_name, user, action, expected_reasons):
    frappe.set_user(user)
    try:
        invoice = frappe.get_doc(INVOICE, invoice_name)
        assert frappe.has_permission(INVOICE, "submit" if action == "submit" else "write", doc=invoice)
        try:
            if action == "submit":
                invoice.submit()
            else:
                invoice.update_stock = 1
                invoice.save()
        except frappe.PermissionError as exc:
            assert any(reason in str(exc) for reason in expected_reasons), (
                "Unexpected native invoice rejection reason."
            )
        else:
            raise AssertionError(f"Native PH-05 unexpectedly allowed {action}.")
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")


def run_invoice_guards(site, invoice_name, fixtures, site_connection, insert, actor, inventory):
    with site_connection(site):
        require_job_site()
        invoice = frappe.get_doc(INVOICE, invoice_name)
        assert invoice.company == fixtures.pharmacy and len(invoice.items) == 1
        assert invoice.items[0].item_code == fixtures.item and invoice.debit_to
        lookup = insert("Role", role_name="ASIA CI Guard Lookup").name
        add_permission("Item", lookup, ptype="read")
        add_permission("Account", lookup, ptype="select")
        update_permission_property("Account", lookup, 0, "read", value=0)
        account_user, _token = actor("accounts-guard", "Accounts Manager", lookup)
        for doctype, target in (("Item", fixtures.item), ("Account", invoice.debit_to)):
            insert("User Permission", user=account_user, allow=doctype, for_value=target,
                   apply_to_all_doctypes=0, applicable_for=doctype)
        assert frappe.has_permission("Item", "read", doc=fixtures.item, user=account_user)
        assert not frappe.has_permission("Item", "read", doc="ASIA-CI-UNRELATED", user=account_user)
        clinic_account = frappe.db.get_value("Company", fixtures.clinic, "default_receivable_account")
        assert clinic_account and clinic_account != invoice.debit_to
        assert frappe.has_permission("Account", "select", doc=invoice.debit_to, user=account_user)
        assert not frappe.has_permission("Account", "select", doc=clinic_account, user=account_user)
        frappe.db.commit()
        baseline = inventory()
        original = invoice.as_dict()
        _deny_invoice_write(invoice_name, account_user, "edit", ("Draft invoices cannot update stock or use POS.",))
        assert frappe.get_doc(INVOICE, invoice_name).as_dict() == original
        assert inventory() == baseline
        _deny_invoice_write(invoice_name, account_user, "submit", (
            "The ASIA invoice must remain a draft.", "ASIA demo invoice submission is disabled.",
        ))
        assert frappe.get_doc(INVOICE, invoice_name).as_dict() == original
        assert inventory() == baseline
    evidence = {
        "submissionRejected": True, "unsafeEditRejected": True,
        "stockDelta": 0, "glDelta": 0, "paymentDelta": 0,
    }
    print("Stage A native case PH-05: " + json.dumps(evidence, sort_keys=True), flush=True)


def run_uom_receipt(site, fixtures, site_connection, insert, inventory):
    """Submit a real alternate-UOM receipt and compare ledger quantities in stock UOM."""
    with site_connection(site):
        require_job_site()
        uom = insert("UOM", uom_name="ASIA CI Half-Step Pack", must_be_whole_number=0)
        stock_uom = frappe.db.get_value("Item", fixtures.item, "stock_uom")
        factor, qty, stock_qty = 2, Decimal("1.5"), Decimal("3")
        item = insert(
            "Item", item_code="ASIA-CI-UOM-MED", item_name="ASIA CI Converted Medicine",
            item_group=frappe.db.get_value("Item", fixtures.item, "item_group"), stock_uom=stock_uom,
            is_stock_item=1, has_batch_no=1, has_expiry_date=1,
            uoms=[{"uom": uom.name, "conversion_factor": factor}],
        )
        batch = insert(
            "Batch", batch_id="ASIA-CI-UOM-LOT", item=item.name,
            manufacturing_date=nowdate(), expiry_date=fixtures.expiry,
        )
        assert frappe.db.get_value("Warehouse", fixtures.warehouse, "company") == fixtures.pharmacy
        entry = insert(
            "Stock Entry", company=fixtures.pharmacy, purpose="Material Receipt",
            stock_entry_type="Material Receipt", items=[{
                "item_code": item.name, "qty": qty, "uom": uom.name, "stock_uom": stock_uom,
                "conversion_factor": factor, "t_warehouse": fixtures.warehouse,
                "use_serial_batch_fields": 1, "batch_no": batch.name,
                "basic_rate": 10, "set_basic_rate_manually": 1,
            }],
        )
        entry.submit()
        entry.reload()
        assert entry.docstatus == 1 and Decimal(str(entry.items[0].transfer_qty)) == stock_qty
        bundle = frappe.get_doc("Serial and Batch Bundle", entry.items[0].serial_and_batch_bundle)
        assert (bundle.company, bundle.item_code, bundle.warehouse, bundle.voucher_no) == (
            fixtures.pharmacy, item.name, fixtures.warehouse, entry.name,
        )
        assert len(bundle.entries) == 1 and bundle.entries[0].batch_no == batch.name
        assert Decimal(str(bundle.entries[0].qty)) == stock_qty
        assert frappe.db.count("Stock Ledger Entry", {
            "voucher_type": "Stock Entry", "voucher_no": entry.name, "company": fixtures.pharmacy,
            "warehouse": fixtures.warehouse, "item_code": item.name, "actual_qty": stock_qty, "is_cancelled": 0,
        }) == 1
        actual = frappe.db.get_value("Bin", {"item_code": item.name, "warehouse": fixtures.warehouse}, "actual_qty")
        assert Decimal(str(actual)) == stock_qty
        assert available_qty(batch.name, fixtures.warehouse, item.name) == stock_qty
        frappe.db.commit()

        # Keep the approved synthetic receipt, then try to issue more than it
        # contains using the same alternate UOM and the same batch.
        from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
            BatchNegativeStockError,
        )

        baseline = inventory()
        handoff = fixtures.handoffs["creation"][0]
        handoff_baseline = review_snapshot(handoff)
        demand = Decimal("2")
        assert demand * factor == Decimal("4")
        try:
            issue = insert(
                "Stock Entry", company=fixtures.pharmacy, purpose="Material Issue",
                stock_entry_type="Material Issue", items=[{
                    "item_code": item.name, "qty": demand, "uom": uom.name,
                    "stock_uom": stock_uom, "conversion_factor": factor,
                    "s_warehouse": fixtures.warehouse, "use_serial_batch_fields": 1,
                    "batch_no": batch.name,
                }],
            )
            assert Decimal(str(issue.items[0].transfer_qty)) == demand * factor == Decimal("4")
            issue.submit()
        except BatchNegativeStockError as exc:
            reason = str(exc)
            assert "has negative stock" in reason and all(
                value in reason for value in (batch.name, item.name, fixtures.warehouse)
            ), "Unexpected native batch shortage reason."
        else:
            raise AssertionError("Native alternate-UOM issue accepted insufficient batch stock.")
        finally:
            frappe.db.rollback()

        assert inventory() == baseline and review_snapshot(handoff) == handoff_baseline
        assert available_qty(batch.name, fixtures.warehouse, item.name) == stock_qty
        print("PASS native alternate-UOM shortage: rejected 2 packs (4 stock units) with 3 available; no residual writes.",
              flush=True)
    print("PASS native receipt UOM conversion: 1.5 packs Ã— 2 = 3 stock units in bundle, ledger, Bin and availability.",
          flush=True)
