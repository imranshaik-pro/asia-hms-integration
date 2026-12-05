"""Authenticated synthetic consultation probe, never run against existing sites."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import os

import frappe
from frappe.installer import update_site_config
from frappe.permissions import add_permission, update_permission_property

from asia_hms_integration.consultation_preparation_api import ROLE
from asia_hms_integration.initial_release_stores import ORIGIN
from native_stage_a_diagnostics import Probe


def run(site, fixtures, site_connection, insert, actor, rpc, message, inventory):
    with Probe("consultation").collect() as probe:
        run_probe(probe, site, fixtures, site_connection, insert, actor, rpc, inventory)


def run_probe(probe, site, fixtures, site_connection, insert, actor, rpc, inventory):
    def state():
        tables = {
            "invoice": "Sales Invoice", "invoiceLine": "Sales Invoice Item", "origin": ORIGIN,
            "comment": "Comment", "version": "Version", "stock": "Stock Ledger Entry",
            "gl": "GL Entry", "payment": "Payment Ledger Entry",
        }
        return {**{key: tuple(frappe.get_all(table, pluck="name", order_by="name"))
                   for key, table in tables.items()}, "ledgerSnapshot": inventory()}

    def snapshot():
        with site_connection(site):
            return state()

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
        probe.at("source")
        handoff = frappe.get_doc("ASIA Rx Handoff", fixtures.handoffs["creation"][0])
        source = frappe.get_doc("Patient Encounter", handoff.source_encounter)
        patient = frappe.get_doc("Patient", source.patient)
        company = frappe.get_doc("Company", fixtures.clinic)
        probe.require(source.docstatus == 1 and source.company == company.name and not source.get("inpatient_record"))
        probe.at("tariff")
        stock_item = frappe.get_doc("Item", fixtures.item)
        item = insert("Item", item_code="ASIA-CI-CONSULTATION", item_group=stock_item.item_group,
                      stock_uom=stock_item.stock_uom, is_stock_item=0, is_sales_item=1)
        probe.at("role")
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
        probe.at("grants")
        probe.require(bool(patient.customer and company.default_receivable_account))
        for doctype, value in (("Company", company.name), ("Patient", patient.name),
                               ("Patient Encounter", source.name), ("Customer", patient.customer),
                               ("Account", company.default_receivable_account), ("Item", item.name)):
            insert("User Permission", user=preparer, allow=doctype, for_value=value,
                   apply_to_all_doctypes=0, applicable_for=doctype)
        probe.at("baseline")
        rollback_state = state()
        probe.baseline = rollback_state
        probe.snapshot = snapshot
        ledger_before = inventory()
        before = tuple(frappe.db.count(dt) for dt in ("Sales Invoice", ORIGIN))
        frappe.db.commit()
        probe.at("configuration")
        update_site_config("asia_consultation_preparation", {
            "company": company.name, "item": item.name, "currency": company.default_currency,
            "rate": "250", "revision": "synthetic-1",
        })

    def prepare(company_id=company.name):
        return rpc(site, "asia_hms_integration.consultation_preparation_api.prepare_draft", auth,
                   encounter_id=source.name, patient_id=patient.name, company=company_id)

    try:
        probe.at("wrong-company")
        probe.deny(prepare(fixtures.pharmacy))
        probe.at("generic-insert")
        probe.deny(rpc(site, "frappe.client.insert", auth, doc={
            "doctype": "Sales Invoice", "company": company.name, "customer": patient.customer,
            "items": [{"item_code": item.name, "qty": 1, "rate": "250"}],
        }))
        probe.at("origin-disable")
        # Remove only origin Create to exercise the native transaction rollback.
        with site_connection(site):
            update_permission_property(ORIGIN, ROLE, 0, "create", value=0)
            frappe.db.commit()
        probe.at("origin-denial")
        probe.deny(prepare())
        probe.at("rollback")
        with site_connection(site):
            probe.compare(rollback_state, state())
            probe.require(tuple(frappe.db.count(dt) for dt in ("Sales Invoice", ORIGIN)) == before)
            probe.require(inventory() == ledger_before)
            probe.at("origin-enable")
            update_permission_property(ORIGIN, ROLE, 0, "create", value=1)
            frappe.db.commit()
        probe.at("concurrent-dispatch")
        with ThreadPoolExecutor(max_workers=2) as workers:
            responses = list(workers.map(lambda _: prepare(), range(2)))
        phases = ("concurrent-first", "concurrent-second")
        for phase, response in zip(phases, responses, strict=True):
            probe.observe(phase, response)
        results = []
        for phase, response in zip(phases, responses, strict=True):
            probe.at(phase)
            results.append(probe.message(response))
        probe.at("concurrent-ownership")
        name = results[0].get("name")
        probe.require(bool(name) and results[1] == results[0])
        probe.at("replay")
        probe.require(results[0] == probe.message(prepare()))
        probe.at("invoice-readback")
        with site_connection(site):
            invoice = frappe.get_doc("Sales Invoice", name)
            probe.require(invoice.docstatus == 0, expected=0, actual=invoice.docstatus)
            probe.require(invoice.update_stock == 0, expected=0, actual=invoice.update_stock)
            probe.require((invoice.company, invoice.customer) == (company.name, patient.customer))
            probe.at("invoice-line")
            probe.require(len(invoice.items) == 1, expected=1, actual=len(invoice.items))
            line = invoice.items[0]
            probe.require((line.item_code, line.reference_dt, line.reference_dn, Decimal(str(line.rate))) == (
                item.name, "Patient Encounter", source.name, Decimal("250"),
            ))
            probe.at("origin-readback")
            count = frappe.db.count(ORIGIN, {"encounter": source.name, "sales_invoice": name, "owner": preparer})
            probe.require(count == 1, expected=1, actual=count)
            probe.require(tuple(frappe.db.count(dt) for dt in ("Sales Invoice", ORIGIN)) == tuple(n + 1 for n in before))
            probe.at("neutrality")
            probe.require(inventory() == ledger_before)
            payload = frappe.as_json(invoice.as_dict())
        probe.at("submit")
        probe.deny(rpc(site, "frappe.client.submit", auth, doc=payload))
        probe.at("unsafe-edit")
        probe.deny(rpc(site, "frappe.client.set_value", auth, doctype="Sales Invoice", name=name,
                 fieldname="update_stock", value=1))
        probe.at("revocation")
        with site_connection(site):
            user = frappe.get_doc("User", preparer)
            user.set("roles", [entry for entry in user.roles if entry.role != ROLE])
            user.save()
            frappe.db.commit()
        probe.at("revoked-request")
        probe.deny(prepare())
        probe.at("final-state")
        with site_connection(site):
            probe.require(tuple(frappe.db.get_value("Sales Invoice", name, ["docstatus", "update_stock"])) == (0, 0))
            probe.require(tuple(frappe.db.count(dt) for dt in ("Sales Invoice", ORIGIN)) == tuple(n + 1 for n in before))
            probe.require(inventory() == ledger_before)
        print("PASS partial consultation: authenticated draft, ownership, replay, denial and ledger checks.", flush=True)
    finally:
        with site_connection(site):
            user = frappe.get_doc("User", preparer)
            if any(entry.role == ROLE for entry in user.roles):
                user.set("roles", [entry for entry in user.roles if entry.role != ROLE])
                user.save()
                frappe.db.commit()
            update_site_config("asia_consultation_preparation", "None")
