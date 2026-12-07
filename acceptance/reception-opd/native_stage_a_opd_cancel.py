"""Exercise native encounter cancellation and pharmacist scope on Stage A."""

import json
import os
from functools import partial
from pathlib import Path
from runpy import run_path
from unittest.mock import patch

import frappe
from frappe.installer import update_site_config
from frappe.model import delete_doc
from frappe.permissions import add_permission, update_permission_property

from asia_hms_integration import opd_clinician_review as review


HANDOFF = "ASIA Rx Handoff"
ENCOUNTER = "Patient Encounter"
SETTINGS = "ASIA Integration Settings"


def seed_cross_handoff(insert, clinic, pharmacy, patient, practitioner, appointment_type, prescription):
    """Create a real handoff for a second synthetic clinic and restore the approved scope."""
    clinic_warehouse = frappe.db.get_value(
        "Warehouse", {"company": clinic, "is_group": 0, "warehouse_name": frappe._("Stores")}, "name",
    )
    assert clinic_warehouse
    original = frappe.get_single(SETTINGS)
    fields = ("clinic_company", "pharmacy_company", "pharmacy_warehouse")
    previous = {field: original.get(field) for field in fields}
    assert (previous["clinic_company"], previous["pharmacy_company"]) == (clinic, pharmacy)
    try:
        frappe.db.set_single_value(SETTINGS, dict(zip(fields, (pharmacy, clinic, clinic_warehouse))))
        encounter = insert(
            ENCOUNTER, patient=patient, company=pharmacy, practitioner=practitioner,
            appointment_type=appointment_type, drug_prescription=[prescription],
        )
        encounter.submit()
        handoff = frappe.db.get_value(
            HANDOFF, {"source_encounter": encounter.name, "clinic_company": pharmacy,
                       "pharmacy_company": clinic}, "name",
        )
        assert handoff
        return handoff
    finally:
        frappe.db.set_single_value(SETTINGS, previous)


def _links(encounter, handoff):
    assert handoff.patient == encounter.patient
    assert handoff.source_encounter == encounter.name
    assert frappe.db.count(HANDOFF, {"source_encounter": encounter.name}) == 1
    assert not handoff.get("draft_sales_invoice")
    assert frappe.db.count("ASIA Invoice Origin", {"handoff": handoff.name}) == 0
    assert frappe.db.count(
        "Sales Invoice", {"remarks": ["like", f"%Source handoff: {handoff.name}.%"]},
    ) == 0
    return {"patient": handoff.patient, "encounter": handoff.source_encounter,
            "handoff": handoff.name, "downstream": []}


def cancellation_snapshot(encounter, handoff, inventory):
    native_links = {
        doctype: [frappe.get_doc(doctype, name).as_dict() for name in
                  frappe.get_all(doctype, filters={"order_group": encounter.name}, order_by="name", pluck="name")]
        for doctype in ("Medication Request", "Service Request")
    }
    audit = [
        frappe.get_all("Comment", filters={"reference_doctype": doc.doctype, "reference_name": doc.name},
                       fields=["*"], order_by="name")
        for doc in (encounter, handoff)
    ]
    invoices = {doctype: frappe.db.count(doctype)
                for doctype in ("Sales Invoice", "Sales Invoice Item", "ASIA Invoice Origin")}
    dispensing = {
        doctype: frappe.get_all(doctype, fields=["*"], order_by="name")
        for doctype in (
            "ASIA Dispensing Event", "ASIA Dispensing Fill",
            "ASIA Dispensing Allocation", "ASIA Dispensing Ownership",
        )
    }
    return encounter.as_dict(), handoff.as_dict(), native_links, audit, invoices, dispensing, inventory()


def run(site, fixtures, site_connection, request, rpc_request, required_message, quantity, inventory,
        run_independent_cases):
    """Verify each native transition independently while requiring both for OPD-04."""
    records = {}
    seen = set()

    def verify(label, before_status, after_status):
        handoff_name, row = fixtures.opd_cancellations[label]
        if label == "reviewed":
            result = request(
                site, "review.confirm_quantities", fixtures.pharmacist_auth,
                handoff_name=handoff_name, quantities=[{"row_name": row, "quantity": quantity}],
                review_note="CI cancellation quantity",
            )
            assert required_message(result, "OPD-04 quantity review")["status"] == before_status
        with site_connection(site):
            handoff = frappe.get_doc(HANDOFF, handoff_name)
            encounter = frappe.get_doc(ENCOUNTER, handoff.source_encounter)
            assert encounter.docstatus == 1
            assert handoff.status == before_status
            assert encounter.name not in seen
            seen.add(encounter.name)
            before_links = _links(encounter, handoff)
            before_state = cancellation_snapshot(encounter, handoff, inventory)
        blockers = []
        raise_link_error = delete_doc.raise_link_exists_exception

        def observe_link_error(doc, reference_doctype, reference_docname, row=""):
            if doc.doctype == ENCOUNTER and doc.name == before_links["encounter"]:
                known = {"Medication Request", "Service Request", "ASIA Rx Handoff", "Patient Appointment"}
                blockers.append(reference_doctype if reference_doctype in known else "other")
            return raise_link_error(doc, reference_doctype, reference_docname, row)

        with patch.object(delete_doc, "raise_link_exists_exception", observe_link_error):
            result = rpc_request(
                site, "frappe.client.cancel", fixtures.opd_physician_auth,
                doctype=ENCOUNTER, name=before_links["encounter"],
            )
        if result[0] == 417 and result[1].get("exc_type") == "LinkExistsError":
            with site_connection(site):
                retained = frappe.get_doc(ENCOUNTER, before_links["encounter"])
                retained_handoff = frappe.get_doc(HANDOFF, handoff_name)
                assert cancellation_snapshot(retained, retained_handoff, inventory) == before_state
                assert _links(retained, retained_handoff) == before_links
            print("Stage A OPD-04 link blocker: " + json.dumps({
                "scenario": label, "linked_doctypes": sorted(set(blockers)), "rolled_back": True,
            }, sort_keys=True), flush=True)
        assert required_message(result, f"OPD-04 physician cancellation ({label})")["docstatus"] == 2
        with site_connection(site):
            encounter = frappe.get_doc(ENCOUNTER, before_links["encounter"])
            handoff = frappe.get_doc(HANDOFF, handoff_name)
            assert encounter.docstatus == 2
            assert handoff.status == after_status
            assert _links(encounter, handoff) == before_links
            # Emit stable synthetic aliases only after verifying the actual persisted links.
            normalized = {"patient": "synthetic-patient", "encounter": f"synthetic-encounter-{label}",
                          "handoff": f"synthetic-handoff-{label}", "downstream": []}
            records[label] = {
                "beforeStatus": before_status, "afterStatus": handoff.status,
                "encounterDocstatus": int(encounter.docstatus),
                "beforeLinks": normalized, "afterLinks": normalized,
            }
    run_independent_cases((
        ("OPD-04-pending", partial(verify, "pending", "Pending", "Cancelled")),
        ("OPD-04-reviewed", partial(verify, "reviewed", "Quantity Reviewed", "Review Required")),
    ))
    print("Stage A native case OPD-04: " + json.dumps(records, sort_keys=True), flush=True)


def run_scope(site, fixtures, site_connection, rpc_request, required_message):
    own, _ = fixtures.handoffs["creation"]
    cross = fixtures.opd_cross_handoff
    auth = fixtures.pharmacist_auth
    assert own != cross
    with site_connection(site):
        own_handoff = frappe.get_doc(HANDOFF, own)
        cross_handoff = frappe.get_doc(HANDOFF, cross)
        assert own_handoff.clinic_company == fixtures.clinic
        assert cross_handoff.clinic_company != fixtures.clinic
        source = frappe.get_doc(ENCOUNTER, own_handoff.source_encounter)
        snapshots = {
            own: own_handoff.as_json(),
            cross: cross_handoff.as_json(),
        }
        source_before = source.as_json()

    own_read = rpc_request(site, "frappe.client.get", auth, doctype=HANDOFF, name=own)
    assert required_message(own_read, "OPD-05 scoped handoff read")["name"] == own
    status, payload = rpc_request(site, "frappe.client.get", auth, doctype=HANDOFF, name=cross)
    assert status == 403 and payload.get("exc_type") == "PermissionError" and not payload.get("message")
    status, payload = rpc_request(
        site, "frappe.client.get_list", auth, doctype=HANDOFF, fields=["name"],
        filters={"name": ["in", [own, cross]]},
    )
    assert status == 200 and payload.get("message") == [{"name": own}]

    changed_source = json.loads(source_before)
    original_interval = changed_source["drug_prescription"][0]["interval"]
    changed_source["drug_prescription"][0]["interval"] = 2 if original_interval != 2 else 3
    status, payload = rpc_request(site, "frappe.client.save", auth, doc=changed_source)
    assert status == 403 and payload.get("exc_type") == "PermissionError" and not payload.get("message")
    with site_connection(site):
        assert frappe.get_doc(ENCOUNTER, source.name).as_json() == source_before
        assert {name: frappe.get_doc(HANDOFF, name).as_json() for name in snapshots} == snapshots
    evidence = {
        "scopedReadAllowed": True, "crossClinicReadAllowed": False, "disclosedRecords": 0,
        "sourceEdit": {"allowed": False, "persistedChanges": 0},
    }
    print("Stage A native case OPD-05: " + json.dumps(evidence, sort_keys=True), flush=True)


def run_clinician_review(site, fixtures, site_connection, insert, actor, rpc, message, inventory):
    endpoint = "asia_hms_integration.opd_clinician_review.record_review"
    handoff_name, _ = fixtures.opd_cancellations["clinician-review"]
    auth = fixtures.opd_physician_auth
    with site_connection(site):
        run_id = os.environ.get("GITHUB_RUN_ID", "")
        assert (os.environ.get("GITHUB_ACTIONS") == "true" and run_id.isdecimal()
                and site == f"phase2b-{run_id}.test")
        assert frappe.db.table_exists(review.EVENT)
        handoff = frappe.get_doc(HANDOFF, handoff_name)
        encounter_id = handoff.source_encounter
        encounter = frappe.get_doc(ENCOUNTER, encounter_id)
        assert encounter.docstatus == 1
        clinician = frappe.db.get_value("Healthcare Practitioner", encounter.practitioner, "user_id")
        assert clinician
        _, outsider = actor("clinician-review-outsider")
        _, other_physician = actor("clinician-review-peer", "Physician")
        role = "ASIA CI Clinician Review"
        insert("Role", role_name=role)
        add_permission("Company", role, ptype="read")
        add_permission(review.EVENT, role, ptype="create")
        update_permission_property(review.EVENT, role, 0, "read", value=1)
        update_permission_property(review.EVENT, role, 0, "if_owner", value=1)
        account = frappe.get_doc("User", clinician)
        account.append("roles", {"role": role})
        account.save()
        insert("User Permission", user=clinician, allow="Company", for_value=fixtures.clinic,
               apply_to_all_doctypes=1)
        frappe.db.commit()
        before = cancellation_snapshot(encounter, handoff, inventory)
        update_site_config("asia_opd_clinician_review", {"enabled": True, "clinic": fixtures.clinic})

    def observe():
        with site_connection(site):
            source = frappe.get_doc(ENCOUNTER, encounter_id)
            handoff = frappe.get_doc(HANDOFF, handoff_name)
            assert cancellation_snapshot(source, handoff, inventory) == before
            return frappe.get_all(review.EVENT, filters={"encounter": encounter_id},
                                  fields=["*"], order_by="action")

    def invoke(action, reason, credentials=auth):
        return rpc(site, endpoint, credentials, encounter_id=encounter_id,
                   action=action, reason=reason)

    def reject(result, status, kind):
        assert result[0] == status and result[1].get("exc_type") == kind

    try:
        assert not observe()
        reject(invoke("review", "linked-medication", outsider), 403, "PermissionError")
        reject(invoke("review", "linked-medication", other_physician), 403, "PermissionError")
        assert not observe()
        insert_review = review._insert

        injected = False

        def fail_after_insert(*args, **kwargs):
            nonlocal injected
            insert_review(*args, **kwargs)
            injected = True
            raise frappe.ValidationError("Synthetic clinician review rollback probe.")

        with patch.object(review, "_insert", fail_after_insert):
            response = invoke("review", "linked-medication")
        exception = response[1].get("exc_type")
        allowed = {"PermissionError", "ValidationError", "MandatoryError", "LinkValidationError"}
        print("Stage A clinician review rollback diagnostic: " + json.dumps({
            "httpStatus": response[0], "exception": exception if exception in allowed else "other",
            "postInsertReached": injected,
        }, sort_keys=True), flush=True)
        reject(response, 417, "ValidationError")
        assert injected
        assert not observe()
        expected = {"state": "reviewed", "cancellation_allowed": False}
        assert message(invoke("review", "linked-medication"), "clinician review") == expected
        events = observe()
        assert len(events) == 1
        assert message(invoke("review", "linked-medication"), "clinician review replay") == expected
        reject(invoke("review", "fulfillment-uncertain"), 417, "ValidationError")
        assert observe() == events
        assert message(invoke("escalate", "pharmacy-reconciliation"), "clinician escalation") == {
            "state": "escalated", "cancellation_allowed": False,
        }
        events = observe()
        assert [(row.action, row.reason) for row in events] == [
            ("escalate", "pharmacy-reconciliation"), ("review", "linked-medication"),
        ]
        assert all(row.owner == row.clinician == clinician and row.clinic == fixtures.clinic
                   and row.recorded_at for row in events)
        with site_connection(site):
            user = frappe.get_doc("User", clinician)
            user.set("roles", [role for role in user.roles if role.role != "Physician"])
            user.save()
            frappe.db.commit()
        reject(invoke("review", "linked-medication"), 403, "PermissionError")
        assert observe() == events
        print("PASS partial OPD-04 clinician review: reasons, replay, revocation and rollback.", flush=True)
    finally:
        with site_connection(site):
            update_site_config("asia_opd_clinician_review", None)


def run_after_stock(site, fixtures, site_connection, insert, actor, request, rpc_request,
                    required_message, quantity, inventory, run_independent_cases):
    """Create OPD-only records after the stock acceptance invariants were verified."""
    with site_connection(site):
        seed = frappe.get_doc(HANDOFF, fixtures.handoffs["creation"][0])
        source = frappe.get_doc(ENCOUNTER, seed.source_encounter)
        row = source.drug_prescription[0]
        prescription = {
            field: row.get(field) for field in (
                "drug_code", "drug_name", "period", "dosage_form",
                "dosage_by_interval", "interval", "interval_uom",
            )
        }
        physician, fixtures.opd_physician_auth = actor("opd-physician", "Physician")
        practitioner = insert(
            "Healthcare Practitioner", first_name="ASIA CI Cancellation Prescriber", user_id=physician,
        )
        fixtures.opd_cancellations = {}
        for label in ("pending", "reviewed", "clinician-review"):
            encounter = insert(
                ENCOUNTER, patient=source.patient, company=fixtures.clinic,
                practitioner=practitioner.name, appointment_type=source.appointment_type,
                drug_prescription=[prescription.copy()],
            )
            encounter.submit()
            name = frappe.db.get_value(HANDOFF, {"source_encounter": encounter.name}, "name")
            assert name
            handoff = frappe.get_doc(HANDOFF, name)
            assert handoff.status == "Pending" and len(handoff.items) == 1
            assert handoff.items[0].source_row == encounter.drug_prescription[0].name
            fixtures.opd_cancellations[label] = (name, handoff.items[0].name)
        fixtures.opd_cross_handoff = seed_cross_handoff(
            insert, fixtures.clinic, fixtures.pharmacy, source.patient, practitioner.name,
            source.appointment_type, prescription.copy(),
        )
        frappe.db.commit()
    exclusions = run_path(str(Path(__file__).with_name("native_stage_a_opd_exclusions.py")))
    run_independent_cases((
        ("OPD-05", partial(run_scope, site, fixtures, site_connection, rpc_request, required_message)),
        ("OPD-03", partial(exclusions["run"], site, fixtures, site_connection, insert,
                           rpc_request, required_message)),
        ("OPD-04", partial(run, site, fixtures, site_connection, request, rpc_request,
                           required_message, quantity, inventory, run_independent_cases)),
        ("OPD-04 clinician review", partial(run_clinician_review, site, fixtures, site_connection, insert,
                                            actor, rpc_request, required_message, inventory)),
    ))
