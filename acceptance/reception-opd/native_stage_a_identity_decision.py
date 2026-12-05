"""Partial REG-02 native evidence from a synthetic-only registration fixture."""

import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import frappe
from frappe.installer import update_site_config
from frappe.permissions import add_permission, update_permission_property

from native_stage_a_diagnostics import Probe

ROLE = "ASIA Registration Reviewer"
DECISION = "ASIA Registration Decision"
METHOD = "asia_hms_integration.registration_preparation_api.prepare_identity"


def run(site, fixtures, site_connection, insert, actor, rpc, required_message):
    with Probe("registration").collect() as probe:
        run_probe(probe, site, fixtures, site_connection, insert, actor, rpc)


def run_probe(probe, site, fixtures, site_connection, insert, actor, rpc):
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    if (not run_id.isascii() or not run_id.isdecimal() or site != f"phase2b-{run_id}.test"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("GITHUB_REPOSITORY") != "imranshaik-pro/asia-hms-integration"
            or os.environ.get("GITHUB_REF") != "refs/heads/test/native-stage-a"
            or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"):
        raise RuntimeError("Registration fixtures require the isolated first-attempt job.")
    birth, phone = "1980-01-02", "+15555550100"
    with site_connection(site):
        if frappe.conf.get("asia_registration_preparation"):
            raise RuntimeError("Unexpected pre-existing registration configuration.")
        probe.at("schema")
        probe.require(frappe.get_meta(DECISION).name == DECISION)
        probe.at("role")
        insert("Role", role_name=ROLE)
        add_permission("Company", ROLE, ptype="read")
        add_permission("Patient", ROLE, ptype="read")
        add_permission(DECISION, ROLE, ptype="create")
        update_permission_property(DECISION, ROLE, 0, "read", value=1)
        update_permission_property(DECISION, ROLE, 0, "if_owner", value=1)
        probe.at("actor")
        reviewer, auth = actor("registration-decision", ROLE)
        probe.at("patient-fixtures")
        sex = frappe.db.get_value("Patient", fixtures.patient, "sex")
        patient = insert("Patient", first_name="ASIA CI Identity Match", dob=birth, mobile=phone, sex=sex)
        sibling = insert("Patient", first_name="ASIA CI Shared Contact", dob="1981-02-03", mobile=phone, sex=sex)
        probe.at("grants")
        for doctype, value in (("Company", fixtures.clinic), ("Patient", patient.name), ("Patient", sibling.name)):
            insert("User Permission", user=reviewer, allow=doctype, for_value=value,
                   apply_to_all_doctypes=0, applicable_for=doctype)
        distinct = insert("Patient", first_name="ASIA CI Identity Match", dob="1983-03-04",
                          mobile="+15555550101", sex=sex)
        insert("User Permission", user=reviewer, allow="Patient", for_value=distinct.name,
               apply_to_all_doctypes=0, applicable_for="Patient")
        probe.require(distinct.name != patient.name)
        probe.at("baseline")
        initial_count = frappe.db.count("Patient")
        probe.baseline = {"patient": initial_count, "decision": frappe.db.count(DECISION, {"actor": reviewer})}
        def snapshot():
            with site_connection(site):
                return {"patient": frappe.db.count("Patient"),
                        "decision": frappe.db.count(DECISION, {"actor": reviewer})}

        probe.snapshot = snapshot
        frappe.db.commit()
        probe.at("configuration")
        update_site_config("asia_registration_preparation", {"clinic": fixtures.clinic, "signing_key": secrets.token_hex(32)})

    def invoke(request_id, name=patient.patient_name, clinic=fixtures.clinic, **payload):
        return rpc(site, METHOD, auth, clinic=clinic, request_id=request_id, name=name, birth_date=birth,
                   phone=phone, **payload)

    try:
        exact_id, review_id, new_id = [uuid4().hex for _ in range(3)]
        probe.at("exact")
        exact = probe.message(invoke(exact_id, confirmed_internal_id=patient.name))
        probe.require(exact == {"action": "existing", "reason": "confirmed-internal-id", "patient_id": patient.name},
                      patientIdMatches=exact.get("patient_id") == patient.name)
        distinct_id = uuid4().hex
        probe.at("distinct")
        distinct_result = probe.message(rpc(
            site, METHOD, auth, clinic=fixtures.clinic, request_id=distinct_id, name=distinct.patient_name,
            birth_date="1983-03-04", phone="+15555550101", confirmed_internal_id=distinct.name,
        ))
        probe.require(distinct_result == {"action": "existing", "reason": "confirmed-internal-id",
                                         "patient_id": distinct.name},
                      patientIdMatches=distinct_result.get("patient_id") == distinct.name)
        probe.at("review")
        review = probe.message(invoke(review_id))
        probe.require(review == {"action": "review", "reason": "possible-duplicate", "patient_id": None},
                      patientIdPresent=review.get("patient_id") is not None)
        probe.at("concurrent-dispatch")
        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = list(workers.map(lambda _: invoke(new_id, "ASIA CI Unmatched"), range(2)))
        phases = ("concurrent-first", "concurrent-second")
        for phase, outcome in zip(phases, outcomes, strict=True):
            probe.observe(phase, outcome)
        for phase, outcome in zip(phases, outcomes, strict=True):
            probe.at(phase)
            unmatched = probe.message(outcome)
            probe.require(unmatched == {"action": "new", "reason": "no-matching-candidate", "patient_id": None},
                          patientIdPresent=unmatched.get("patient_id") is not None)
        probe.at("forged-insert")
        probe.deny(rpc(site, "frappe.client.insert", auth, doc={
            "doctype": DECISION, "actor": reviewer, "clinic": fixtures.clinic, "request_id": uuid4().hex,
            "request_fingerprint": "0" * 64, "decision": "review", "reason_code": "possible-duplicate",
            "review_state": "Pending", "decided_at": "2026-01-01 00:00:00",
        }))
        probe.at("wrong-clinic")
        probe.deny(invoke(uuid4().hex, clinic=fixtures.pharmacy))
        probe.at("persistence")
        with site_connection(site):
            probe.at("patient-count")
            count = frappe.db.count("Patient")
            probe.require(count == initial_count, expected=initial_count, actual=count)
            probe.at("decision-count")
            count = frappe.db.count(DECISION, {"actor": reviewer})
            probe.require(count == 4, expected=4, actual=count)
            probe.at("review-state")
            receipt = frappe.db.get_value(DECISION, {"actor": reviewer, "request_id": review_id},
                                          ["review_state", "patient", "reason_code"], as_dict=True)
            probe.require(bool(receipt and receipt.review_state == "Pending" and not receipt.patient))
            probe.require(receipt.reason_code == "possible-duplicate")
            probe.at("revocation")
            user = frappe.get_doc("User", reviewer)
            user.set("roles", [entry for entry in user.roles if entry.role != ROLE])
            user.save()
            frappe.db.commit()
        probe.at("revoked-request")
        probe.deny(invoke(exact_id, confirmed_internal_id=patient.name))
        probe.at("final-state")
        with site_connection(site):
            count = frappe.db.count(DECISION, {"actor": reviewer})
            probe.require(count == 4, expected=4, actual=count)
            count = frappe.db.count("Patient")
            probe.require(count == initial_count, expected=initial_count, actual=count)
        print("PASS partial REG-02: authenticated exact, review, unmatched replay, scope and revocation.", flush=True)
    finally:
        with site_connection(site):
            update_site_config("asia_registration_preparation", "None")
