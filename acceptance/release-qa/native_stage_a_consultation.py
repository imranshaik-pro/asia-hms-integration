"""Authenticated synthetic consultation probe, never run against existing sites."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import os

import frappe
from frappe.installer import update_site_config
from frappe.permissions import add_permission, update_permission_property

from asia_hms_integration.consultation_preparation_api import ROLE
from asia_hms_integration.initial_release_stores import ORIGIN


def run(site, fixtures, site_connection, insert, actor, rpc, message, inventory):
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    expected = {
        "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
        "GITHUB_REPOSITORY": "imranshaik-pro/asia-hms-integration",
        "GITHUB_REF": "refs/heads/test/native-stage-a", "GITHUB_RUN_ATTEMPT": "1",
    }
    if (not run_id.isascii() or not run_id.isdecimal() or site != f"phase2b-{run_id}.test"
            or any(os.environ.get(key) != value for key, value in expected.items())):
        raise RuntimeError("Consultation requires the isolated first-attempt job.")

    with site_connection(site):
        if frappe.conf.get("asia_consultation_preparation"):
            raise RuntimeError("Unexpected consultation configuration.")
        handoff = frappe.get_doc("ASIA Rx Handoff", fixtures.handoffs["creation"][0])
        source = frappe.get_doc("Patient Encounter", handoff.source_encounter)
        patient = frappe.get_doc("Patient", source.patient)
        company = frappe.get_doc("Company", fixtures.clinic)
        stock_item = frappe.get_doc("Item", fixtures.item)
        item = insert("Item", item_code="ASIA-CI-CONSULTATION", item_group=stock_item.item_group,
                      stock_uom=stock_item.stock_uom, is_stock_item=0, is_sales_item=1)
        insert("Role", role_name=ROLE)
        for doctype in ("Company", "Patient", "Patient Encounter", "Customer", "Item"):
            add_permission(doctype, ROLE, ptype="read")
        add_permission("Account", ROLE, ptype="select")
        update_permission_property("Account", ROLE, 0, "read", value=0)
        for doctype in ("Sales Invoice", ORIGIN):
            add_permission(doctype, ROLE, ptype="create")
            update_permission_property(doctype, ROLE, 0, "read", value=1)
            update_permission_property(doctype, ROLE, 0, "if_owner", value=1)
        preparer, auth = actor("consultation-preparer", ROLE)
        assert patient.customer and company.default_receivable_account
        for doctype, value in (("Company", company.name), ("Patient", patient.name),
                               ("Patient Encounter", source.name), ("Customer", patient.customer),
                               ("Account", company.default_receivable_account), ("Item", item.name)):
            insert("User Permission", user=preparer, allow=doctype, for_value=value,
                   apply_to_all_doctypes=0, applicable_for=doctype)
        ledger_before = inventory()
        before = tuple(frappe.db.count(dt) for dt in ("Sales Invoice", ORIGIN))
        frappe.db.commit()
        update_site_config("asia_consultation_preparation", {
            "company": company.name, "item": item.name, "currency": company.default_currency,
            "rate": "250", "revision": "synthetic-1",
        })

    def prepare(company_id=company.name):
        return rpc(site, "asia_hms_integration.consultation_preparation_api.prepare_draft", auth,
                   encounter_id=source.name, patient_id=patient.name, company=company_id)

    def deny(response):
        status, data = response
        assert status == 403 and data.get("exc_type") == "PermissionError"

    try:
        deny(prepare(fixtures.pharmacy))
        deny(rpc(site, "frappe.client.insert", auth, doc={
            "doctype": "Sales Invoice", "company": company.name, "customer": patient.customer,
            "items": [{"item_code": item.name, "qty": 1, "rate": "250"}],
        }))
        # Remove only origin Create to exercise the native transaction rollback.
        with site_connection(site):
            update_permission_property(ORIGIN, ROLE, 0, "create", value=0)
            frappe.db.commit()
        deny(prepare())
        with site_connection(site):
            assert tuple(frappe.db.count(dt) for dt in ("Sales Invoice", ORIGIN)) == before
            assert inventory() == ledger_before
            update_permission_property(ORIGIN, ROLE, 0, "create", value=1)
            frappe.db.commit()
        with ThreadPoolExecutor(max_workers=2) as workers:
            responses = list(workers.map(lambda _: prepare(), range(2)))
        results = [message(response, "Consultation concurrent draft") for response in responses]
        name = results[0]["name"]
        assert name and results[1] == results[0] == message(prepare(), "Consultation replay")
        with site_connection(site):
            invoice = frappe.get_doc("Sales Invoice", name)
            assert (invoice.docstatus, invoice.update_stock, invoice.company, invoice.customer) == (
                0, 0, company.name, patient.customer,
            )
            assert len(invoice.items) == 1
            line = invoice.items[0]
            assert (line.item_code, line.reference_dt, line.reference_dn, Decimal(str(line.rate))) == (
                item.name, "Patient Encounter", source.name, Decimal("250"),
            )
            assert frappe.db.count(ORIGIN, {"encounter": source.name, "sales_invoice": name, "owner": preparer}) == 1
            assert tuple(frappe.db.count(dt) for dt in ("Sales Invoice", ORIGIN)) == tuple(n + 1 for n in before)
            assert inventory() == ledger_before
            payload = frappe.as_json(invoice.as_dict())
        deny(rpc(site, "frappe.client.submit", auth, doc=payload))
        deny(rpc(site, "frappe.client.set_value", auth, doctype="Sales Invoice", name=name,
                 fieldname="update_stock", value=1))
        with site_connection(site):
            user = frappe.get_doc("User", preparer)
            user.set("roles", [entry for entry in user.roles if entry.role != ROLE])
            user.save()
            frappe.db.commit()
        deny(prepare())
        with site_connection(site):
            assert tuple(frappe.db.get_value("Sales Invoice", name, ["docstatus", "update_stock"])) == (0, 0)
            assert tuple(frappe.db.count(dt) for dt in ("Sales Invoice", ORIGIN)) == tuple(n + 1 for n in before)
            assert inventory() == ledger_before
        print("PASS partial consultation: authenticated draft, ownership, replay, denial and ledger checks.", flush=True)
    finally:
        with site_connection(site):
            user = frappe.get_doc("User", preparer)
            if any(entry.role == ROLE for entry in user.roles):
                user.set("roles", [entry for entry in user.roles if entry.role != ROLE])
                user.save()
                frappe.db.commit()
            update_site_config("asia_consultation_preparation", "None")
