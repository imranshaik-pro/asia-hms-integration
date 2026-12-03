"""Real batch stock acceptance on the job-owned Stage A database."""

import json
import os
import re
from decimal import Decimal

import frappe
from erpnext.stock.doctype.batch.batch import get_batch_qty
from frappe.permissions import add_permission, update_permission_property
from frappe.utils import add_days, nowdate


def require_job_site():
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or os.environ.get("GITHUB_REPOSITORY") != "imranshaik-pro/asia-hms-integration"
        or os.environ.get("GITHUB_REF") != "refs/heads/test/native-stage-a"
        or not re.fullmatch(r"[0-9]+", run_id)
        or frappe.local.site != f"phase2b-{run_id}.test"
        or frappe.conf.db_host != "127.0.0.1"
        or frappe.session.user != "Administrator"
    ):
        raise RuntimeError("Native stock fixtures require the job-owned source database and fixture session.")


def seed_native_stock(insert, pharmacy, clinic, warehouse, item, batch, available, expiry):
    require_job_site()
    assert pharmacy.name == "ASIA CI Pharmacy" and clinic.name == "ASIA CI Clinic"
    assert item.name == "ASIA-CI-MED" and batch.item == item.name
    alternate_warehouse = frappe.db.get_value("Warehouse", {
        "company": pharmacy.name, "is_group": 0, "name": ["!=", warehouse],
    }, "name", order_by="name")
    assert alternate_warehouse and alternate_warehouse != warehouse

    def make_batch(label, expiration, manufacture_date=None):
        return insert("Batch", batch_id=f"ASIA-CI-{label}", item=item.name,
                      manufacturing_date=manufacture_date or nowdate(), expiry_date=expiration)

    def receive(company, target, stock_batch, qty):
        assert frappe.db.get_value("Warehouse", target, "company") == company.name
        stock_entry = frappe.get_doc({
            "doctype": "Stock Entry", "company": company.name,
            "purpose": "Material Receipt", "stock_entry_type": "Material Receipt",
            "items": [{
                "item_code": item.name, "qty": qty, "uom": item.stock_uom,
                "stock_uom": item.stock_uom, "conversion_factor": 1,
                "t_warehouse": target, "use_serial_batch_fields": 1, "batch_no": stock_batch.name,
                "basic_rate": 10, "set_basic_rate_manually": 1,
            }],
        }).insert()
        stock_entry.submit()
        stock_entry.reload()
        assert stock_entry.docstatus == 1
        row = stock_entry.items[0]
        assert (row.item_code, row.t_warehouse) == (item.name, target)
        assert row.serial_and_batch_bundle
        bundle = frappe.get_doc("Serial and Batch Bundle", row.serial_and_batch_bundle)
        assert (bundle.company, bundle.item_code, bundle.warehouse, bundle.voucher_no) == (
            company.name, item.name, target, stock_entry.name,
        )
        assert len(bundle.entries) == 1 and bundle.entries[0].batch_no == stock_batch.name
        assert Decimal(str(bundle.entries[0].qty)) == qty
        assert frappe.db.count("Stock Ledger Entry", {
            "voucher_type": "Stock Entry", "voucher_no": stock_entry.name,
            "company": company.name, "warehouse": target, "item_code": item.name,
            "actual_qty": qty, "is_cancelled": 0,
        }) == 1
        assert available_qty(stock_batch.name, target, item.name) == qty

    small = make_batch("LOW-STOCK", expiry)
    wrong_warehouse = make_batch("ALTERNATE-WAREHOUSE", expiry)
    expired = make_batch("EXPIRED", str(add_days(nowdate(), -1)), str(add_days(nowdate(), -2)))
    receive(pharmacy, warehouse, batch, available)
    receive(pharmacy, warehouse, small, 1)
    receive(pharmacy, alternate_warehouse, wrong_warehouse, available)
    assert available_qty(wrong_warehouse.name, warehouse, item.name) == 0
    return frappe._dict(
        small=small.name, wrong_warehouse=wrong_warehouse.name, expired=expired.name,
        expired_date=str(expired.expiry_date),
    )


def grant_batch_lookup(insert, role, user, allowed_batches):
    require_job_site()
    add_permission("Batch", role, ptype="select")
    update_permission_property("Batch", role, 0, "read", value=0)
    for name in allowed_batches:
        insert("User Permission", user=user, allow="Batch", for_value=name,
               apply_to_all_doctypes=0, applicable_for="Batch")
    assert frappe.has_permission("Batch", "select", user=user)
    assert not frappe.has_permission("Batch", "write", user=user)
    assert not frappe.has_permission("Stock Entry", "create", user=user)
    assert not frappe.has_permission("Stock Entry", "submit", user=user)


def available_qty(batch, warehouse, item, *, ignore_reserved_stock=False):
    return Decimal(str(get_batch_qty(
        batch_no=batch, warehouse=warehouse, item_code=item,
        ignore_reserved_stock=ignore_reserved_stock,
    )))


def reserve_stock(insert, fixtures, quantity, rate):
    require_job_site()
    settings = frappe.get_single("Stock Settings")
    settings.enable_stock_reservation = 1
    settings.auto_reserve_serial_and_batch = 1
    settings.save()
    order = insert(
        "Sales Order", company=fixtures.pharmacy, customer=fixtures.customer,
        transaction_date=nowdate(), delivery_date=nowdate(), selling_price_list="Standard Selling",
        set_warehouse=fixtures.warehouse, reserve_stock=1,
        items=[{
            "item_code": fixtures.item, "warehouse": fixtures.warehouse, "rate": rate,
            "qty": quantity, "delivery_date": nowdate(), "reserve_stock": 1,
        }],
    )
    order.submit()
    rows = frappe.get_all("Stock Reservation Entry", filters={
        "voucher_type": "Sales Order", "voucher_no": order.name, "item_code": fixtures.item,
        "warehouse": fixtures.warehouse, "docstatus": 1,
    }, pluck="name")
    assert len(rows) == 1
    reservation = frappe.get_doc("Stock Reservation Entry", rows[0])
    assert Decimal(str(reservation.reserved_qty)) == quantity
    assert {row.batch_no for row in reservation.sb_entries} == {fixtures.batch, fixtures.stock_cases.small}
    assert sum(Decimal(str(row.qty)) for row in reservation.sb_entries) == quantity
    return order


def assert_validation_denial(result, expected_message, scenario):
    status, payload = result
    exception = payload.get("exc_type")
    if exception not in (
        "ValidationError", "PermissionError", "AuthenticationError",
        "QueryDeadlockError", "DoesNotExistError", "DataError", "TypeError",
    ):
        exception = "unavailable"
    assert status == 417 and exception == "ValidationError", (
        f"Native batch case {scenario}: HTTP {status}, exception={exception}; "
        "expected HTTP 417 ValidationError"
    )
    messages = json.loads(payload.get("_server_messages", "[]"))
    assert any(expected_message in json.loads(message).get("message", "")
               for message in messages), "Unexpected validation reason."


def ledger_rows(ledgers):
    """Compare disposable records in memory while keeping raw rows out of job output."""
    return {
        table: frappe.get_all(table, fields=["*"], order_by="name")
        for table in (*ledgers, "Serial and Batch Entry", "Stock Entry", "Stock Entry Detail",
                      "Sales Order", "Sales Order Item", "Bin")
    }
