"""Native Stage A boundary and synthetic recovery smoke for the hosted job."""

import json
import os
import re
import sys
from importlib.metadata import version

import frappe


def select_synthetic_gender():
    names = frappe.get_all("Gender", pluck="name", order_by="name asc", limit_page_length=1)
    if names:
        return names[0]
    return frappe.get_doc({"doctype": "Gender", "gender": "ASIA CI Synthetic"}).insert().name


def run(site):
    run_id = os.environ["GITHUB_RUN_ID"]
    if (os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or not re.fullmatch(r"[0-9]+", run_id)
            or site not in (f"phase2b-{run_id}.test", f"phase2b-{run_id}-restore.test")):
        raise RuntimeError("A job-owned disposable site is required.")
    frappe.init(site=site)
    try:
        if frappe.conf.db_host != "127.0.0.1":
            raise RuntimeError("Database must use the job-local address.")
        frappe.connect()
        for app, expected in {
            "frappe": "16.54.0", "erpnext": "16.52.1", "healthcare": "16.6.1",
            "asia_hms_integration": "0.1.0",
        }.items():
            if app not in frappe.get_installed_apps() or version(app) != expected:
                raise RuntimeError(f"Unexpected installed version for {app}.")
        frappe.set_user("Administrator")
        from asia_hms_integration.invoice_draft import STAGE_A_WARNING

        marker = "ASIA CI Synthetic " + run_id
        if site.endswith("-restore.test"):
            assert frappe.db.count("Patient", {"first_name": marker}) == 1
            gender = frappe.db.get_value("Patient", {"first_name": marker}, "sex")
            assert gender and frappe.db.exists("Gender", gender)
        else:
            registration_tables = {
                "patients": "Patient", "encounters": "Patient Encounter",
                "handoffs": "ASIA Rx Handoff", "invoices": "Sales Invoice",
            }
            before_registration = {
                key: frappe.db.count(doctype) for key, doctype in registration_tables.items()
            }
            gender = select_synthetic_gender()
            frappe.get_doc({"doctype": "Patient", "first_name": marker, "sex": gender}).insert()
            registration_delta = {
                key: frappe.db.count(doctype) - before_registration[key]
                for key, doctype in registration_tables.items()
            }
            assert registration_delta == {"patients": 1, "encounters": 0, "handoffs": 0, "invoices": 0}
            frappe.db.commit()
            print("Stage A native case REG-01: " + json.dumps(registration_delta, sort_keys=True), flush=True)

        tables = (
            "Sales Invoice", "GL Entry", "Stock Ledger Entry", "Payment Ledger Entry",
            "Stock Reservation Entry", "Serial and Batch Bundle",
        )
        before = {doctype: frappe.db.count(doctype) for doctype in tables}
        invoice = frappe.new_doc("Sales Invoice")
        invoice.update_stock = 0
        invoice.remarks = STAGE_A_WARNING
        try:
            invoice.run_method("before_submit")
        except frappe.PermissionError as exc:
            assert "ASIA demo invoice submission is disabled" in str(exc)
        else:
            raise AssertionError("Stage A native hook permitted submission.")
        assert invoice.docstatus == 0 and invoice.update_stock == 0
        assert {doctype: frappe.db.count(doctype) for doctype in tables} == before

        frappe.db.savepoint("asia_smoke")
        patient = frappe.get_doc(
            {"doctype": "Patient", "first_name": marker + " Rollback", "sex": gender}
        ).insert()
        assert frappe.db.exists("Patient", patient.name)
        frappe.db.rollback(save_point="asia_smoke")
        assert not frappe.db.exists("Patient", patient.name)
        print("PASS native hook denial, ledger counts and synthetic savepoint rollback.")
        if site.endswith("-restore.test"):
            print("PASS separate synthetic database restore retained the patient marker.")
    finally:
        frappe.destroy()


if __name__ == "__main__":
    run(sys.argv[1])
