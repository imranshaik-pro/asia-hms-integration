"""Authenticated synthetic consultation probe, never run against existing sites."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
import os
from threading import Barrier

import frappe
import frappe.app
from frappe.installer import update_site_config
from frappe.permissions import add_permission, update_permission_property

from asia_hms_integration.consultation_preparation_api import ROLE
from asia_hms_integration.initial_release_stores import ORIGIN, ConsultationOrigins
from asia_hms_integration.native_initial_release import PreparationRecovery
from native_stage_a_diagnostics import Probe, inject_late_validation, observe_native_requests


def run(site, fixtures, site_connection, insert, actor, rpc, message, inventory):
    with Probe("consultation").collect() as probe:
        with observe_native_requests(frappe.app, probe, rpc, PreparationRecovery) as observed_rpc:
            run_probe(probe, site, fixtures, site_connection, insert, actor, observed_rpc, inventory)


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
        sequential_handoff = frappe.get_doc("ASIA Rx Handoff", fixtures.handoffs["denial"][0])
        sequential_source = frappe.get_doc("Patient Encounter", sequential_handoff.source_encounter)
        probe.require(sequential_source.name != source.name and sequential_source.docstatus == 1
                      and sequential_source.company == source.company
                      and sequential_source.patient == source.patient and not sequential_source.get("inpatient_record"))
        probe.require(all(not frappe.db.exists(ORIGIN, {"encounter": doc.name})
                          for doc in (source, sequential_source)))
        unsigned = insert("Patient Encounter", patient=source.patient, practitioner=source.practitioner,
                          company=source.company, encounter_date=source.encounter_date,
                          appointment_type=source.appointment_type)
        probe.require(unsigned.docstatus == 0 and not unsigned.inpatient_record)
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
        _, unprivileged_auth = actor("consultation-unprivileged")
        peer, peer_auth = actor("consultation-authorized-peer", ROLE)
        _, unscoped_auth = actor("consultation-unscoped-preparer", ROLE)
        unapproved_finance_actors = [
            actor(f"consultation-{label}")[1] for label in ("cashier", "approver", "auditor")
        ]
        restricted_actors = {}
        for missing_doctype in ("Patient", "Customer"):
            label = missing_doctype.lower()
            restricted_actors[missing_doctype] = actor(f"consultation-no-{label}-grant", ROLE)
        probe.at("grants")
        probe.require(bool(patient.customer and company.default_receivable_account))
        for doctype, value in (("Company", company.name), ("Patient", patient.name),
                               ("Patient Encounter", source.name), ("Patient Encounter", sequential_source.name),
                               ("Patient Encounter", unsigned.name),
                               ("Customer", patient.customer),
                               ("Account", company.default_receivable_account), ("Item", item.name), ("Item", stock_item.name)):
            permitted_restricted_actors = (
                user for missing_doctype, (user, _) in restricted_actors.items() if missing_doctype != doctype
            )
            for user in (preparer, peer, *permitted_restricted_actors):
                insert("User Permission", user=user, allow=doctype, for_value=value,
                       apply_to_all_doctypes=0, applicable_for=doctype)
        probe.at("baseline")
        rollback_state = state()
        probe.baseline = rollback_state
        probe.snapshot = snapshot
        ledger_before = inventory()
        before = tuple(frappe.db.count(dt) for dt in ("Sales Invoice", ORIGIN))
        frappe.db.commit()
        probe.at("configuration")
        tariff = {"company": company.name, "item": item.name, "currency": company.default_currency,
                  "rate": "250", "revision": "synthetic-1"}
        update_site_config("asia_consultation_preparation", tariff)

    def prepare(company_id=company.name, encounter=source, patient_id=patient.name, credentials=auth, **kwargs):
        return rpc(site, "asia_hms_integration.consultation_preparation_api.prepare_draft", credentials,
                   encounter_id=encounter.name, patient_id=patient_id, company=company_id, **kwargs)

    def reject_invalid(result):
        status, payload = result
        probe.require(status == 417 and payload.get("exc_type") == "ValidationError",
                      expected=417, actual=status)

    def check_draft(name, encounter, *, detailed=False):
        invoice = frappe.get_doc("Sales Invoice", name)
        probe.require(invoice.owner == preparer)
        probe.require(invoice.docstatus == 0, expected=0, actual=invoice.docstatus)
        probe.require(invoice.update_stock == 0, expected=0, actual=invoice.update_stock)
        probe.require((invoice.company, invoice.customer) == (company.name, patient.customer))
        if detailed:
            probe.at("invoice-line")
        probe.require(len(invoice.items) == 1, expected=1, actual=len(invoice.items))
        line = invoice.items[0]
        probe.require((line.item_code, line.reference_dt, line.reference_dn, Decimal(str(line.rate)), Decimal(str(line.qty))) == (
            item.name, "Patient Encounter", encounter.name, Decimal("250"), Decimal("1"),
        ))
        if detailed:
            probe.at("origin-readback")
        count = frappe.db.count(ORIGIN, {"encounter": encounter.name, "sales_invoice": name, "owner": preparer})
        probe.require(count == 1, expected=1, actual=count)
        origin = frappe.db.get_value(ORIGIN, {"encounter": encounter.name},
                                     ["company", "creation"], as_dict=True)
        probe.require(origin is not None and origin.company == company.name and bool(origin.creation))
        probe.require(frappe.db.count("Sales Invoice Item", {"parent": name}) == 1)
        if detailed:
            probe.at("neutrality")
        probe.require(inventory() == ledger_before)
        return invoice

    try:
        probe.at("unprivileged-actor")
        probe.deny(prepare(credentials=unprivileged_auth))
        probe.compare(rollback_state, snapshot())
        probe.at("missing-company-grant")
        probe.deny(prepare(credentials=unscoped_auth))
        probe.compare(rollback_state, snapshot())
        probe.at("wrong-company")
        probe.deny(prepare(fixtures.pharmacy))
        probe.compare(rollback_state, snapshot())
        for doctype, (_, credentials) in restricted_actors.items():
            probe.at(f"missing-{doctype.lower()}-grant")
            probe.deny(prepare(credentials=credentials))
            probe.compare(rollback_state, snapshot())
        probe.at("unsigned-source")
        reject_invalid(prepare(encounter=unsigned))
        probe.compare(rollback_state, snapshot())
        probe.at("wrong-patient")
        reject_invalid(prepare(patient_id="ASIA-SYNTHETIC-NOT-THE-SOURCE"))
        probe.compare(rollback_state, snapshot())
        for checkpoint, invalid in (
            ("missing-tariff", {"item": None}),
            ("invalid-tariff", {"rate": "0"}),
            ("wrong-tariff-currency", {"currency": f"{company.default_currency}-INVALID"}),
            ("stock-tariff", {"item": stock_item.name}),
        ):
            probe.at(checkpoint)
            with site_connection(site):
                update_site_config("asia_consultation_preparation", {**tariff, **invalid})
            try:
                reject_invalid(prepare())
                probe.compare(rollback_state, snapshot())
            finally:
                with site_connection(site):
                    update_site_config("asia_consultation_preparation", tariff)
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
        probe.at("late-rollback")
        before_late = snapshot()
        inject_late_validation(ConsultationOrigins, "record_preparation", frappe.ValidationError,
                               lambda: prepare(encounter=sequential_source))
        probe.compare(before_late, snapshot())
        probe.at("sequential-create")
        sequential = probe.message(prepare(encounter=sequential_source))
        probe.require(bool(sequential.get("name")))
        probe.at("sequential-replay")
        probe.require(probe.message(prepare(encounter=sequential_source)) == sequential)
        probe.at("sequential-readback")
        with site_connection(site):
            check_draft(sequential["name"], sequential_source)
            probe.require(tuple(frappe.db.count(dt) for dt in ("Sales Invoice", ORIGIN))
                          == tuple(n + 1 for n in before))
            probe.at("concurrent-baseline")
            probe.require(not frappe.db.exists(ORIGIN, {"encounter": source.name}))
            contention_state = state()
            probe.baseline = contention_state
        probe.at("concurrent-dispatch")
        barrier = Barrier(2, timeout=15)

        def compete(phase):
            barrier.wait()
            return prepare(diagnostic_phase=phase)

        with ThreadPoolExecutor(max_workers=2) as workers:
            responses = list(workers.map(compete, ("concurrent-first", "concurrent-second")))
        phases = ("concurrent-first", "concurrent-second")
        for phase, response in zip(phases, responses, strict=True):
            probe.observe(phase, response)
        results = []
        for phase, response in zip(phases, responses, strict=True):
            probe.at(phase)
            results.append(probe.message(response))
        probe.at("concurrent-ownership")
        name = results[0].get("name")
        probe.require(bool(name) and name != sequential["name"] and results[1] == results[0])
        probe.at("replay")
        replay = probe.message(prepare())
        probe.require(results[0] == replay)
        probe.at("invoice-readback")
        with site_connection(site):
            invoice = check_draft(name, source, detailed=True)
            probe.require(tuple(frappe.db.count(dt) for dt in ("Sales Invoice", ORIGIN)) == tuple(n + 2 for n in before))
            current = state()
            for key in ("invoice", "invoiceLine", "origin"):
                probe.require(len(current[key]) == len(contention_state[key]) + 1)
                probe.require(set(contention_state[key]).issubset(current[key]))
            for key in ("stock", "gl", "payment", "ledgerSnapshot"):
                probe.require(current[key] == contention_state[key])
            payload = frappe.as_json(invoice.as_dict())
            denial_baseline = current
        probe.at("peer-owned-draft-denial")
        probe.deny(prepare(credentials=peer_auth))
        probe.compare(denial_baseline, snapshot())
        probe.at("submit")
        probe.deny(rpc(site, "frappe.client.submit", auth, doc=payload))
        probe.at("unsafe-edit")
        probe.deny(rpc(site, "frappe.client.set_value", auth, doctype="Sales Invoice", name=name,
                 fieldname="update_stock", value=1))
        probe.at("revocation")
        with site_connection(site):
            probe.compare(denial_baseline, state())
            user = frappe.get_doc("User", preparer)
            user.set("roles", [entry for entry in user.roles if entry.role != ROLE])
            user.save()
            frappe.db.commit()
            # Role revocation is an intentional administrative write and can
            # itself generate audit records. Snapshot after it, before denial.
            revoked_baseline = state()
        probe.at("revoked-request")
        probe.deny(prepare())
        probe.at("final-state")
        with site_connection(site):
            probe.require(tuple(frappe.db.get_value("Sales Invoice", name, ["docstatus", "update_stock"])) == (0, 0))
            probe.require(tuple(frappe.db.count(dt) for dt in ("Sales Invoice", ORIGIN)) == tuple(n + 2 for n in before))
            probe.compare(revoked_baseline, state())
            probe.require(inventory() == ledger_before)
        # Emit the gate record only after the authenticated matrix and all persisted-state checks pass.
        print("Stage A native case FA-01-v1: " + json.dumps({
            "signed": source.docstatus == 1,
            "draftCount": len(current["origin"]) - len(contention_state["origin"]),
            "sameDraftOnReplay": results[0] == replay,
            "scopeMatched": (invoice.company, invoice.customer, invoice.owner)
            == (company.name, patient.customer, preparer),
            "wrongPatientDenied": True,
            "unsignedDenied": True,
            "accountingDelta": len(current["gl"]) - len(contention_state["gl"]),
        }, sort_keys=True), flush=True)
        print("PASS partial consultation: authenticated draft, ownership, replay, denial and ledger checks.", flush=True)
        probe.at("finance-unapproved-roles")
        probe.deny(rpc(site, "frappe.client.get", auth, doctype="Sales Invoice", name=name))
        probe.deny(rpc(site, "frappe.client.submit", auth, doc=payload))
        for credentials in unapproved_finance_actors:
            probe.deny(rpc(site, "frappe.client.get", credentials, doctype="Sales Invoice", name=name))
            probe.deny(prepare(credentials=credentials))
            probe.deny(rpc(site, "frappe.client.submit", credentials, doc=payload))
        probe.compare(revoked_baseline, snapshot())
    finally:
        with site_connection(site):
            user = frappe.get_doc("User", preparer)
            if any(entry.role == ROLE for entry in user.roles):
                user.set("roles", [entry for entry in user.roles if entry.role != ROLE])
                user.save()
                frappe.db.commit()
            update_site_config("asia_consultation_preparation", "None")
