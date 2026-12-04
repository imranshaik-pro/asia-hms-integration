"""Partial REG-02 native evidence from a synthetic-only registration fixture."""

import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import frappe
from frappe.installer import update_site_config
from frappe.permissions import add_permission, update_permission_property

ROLE = "ASIA Registration Reviewer"
DECISION = "ASIA Registration Decision"
METHOD = "asia_hms_integration.registration_preparation_api.prepare_identity"


def run(site, fixtures, site_connection, insert, actor, rpc, required_message):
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
        assert frappe.get_meta(DECISION).name == DECISION
        insert("Role", role_name=ROLE)
        add_permission("Company", ROLE, ptype="read")
        add_permission("Patient", ROLE, ptype="read")
        add_permission(DECISION, ROLE, ptype="create")
        update_permission_property(DECISION, ROLE, 0, "read", value=1)
        update_permission_property(DECISION, ROLE, 0, "if_owner", value=1)
        reviewer, auth = actor("registration-decision", ROLE)
        sex = frappe.db.get_value("Patient", fixtures.patient, "sex")
        patient = insert("Patient", first_name="ASIA CI Identity Match", dob=birth, mobile=phone, sex=sex)
        sibling = insert("Patient", first_name="ASIA CI Shared Contact", dob="1981-02-03", mobile=phone, sex=sex)
        for doctype, value in (("Company", fixtures.clinic), ("Patient", patient.name), ("Patient", sibling.name)):
            insert("User Permission", user=reviewer, allow=doctype, for_value=value,
                   apply_to_all_doctypes=0, applicable_for=doctype)
        distinct = insert("Patient", first_name="ASIA CI Identity Match", dob="1983-03-04",
                          mobile="+15555550101", sex=sex)
        insert("User Permission", user=reviewer, allow="Patient", for_value=distinct.name,
               apply_to_all_doctypes=0, applicable_for="Patient")
        assert distinct.name != patient.name
        initial_count = frappe.db.count("Patient")
        frappe.db.commit()
        update_site_config("asia_registration_preparation", {"clinic": fixtures.clinic, "signing_key": secrets.token_hex(32)})

    def invoke(request_id, name=patient.patient_name, clinic=fixtures.clinic, **payload):
        return rpc(site, METHOD, auth, clinic=clinic, request_id=request_id, name=name, birth_date=birth,
                   phone=phone, **payload)

    try:
        exact_id, review_id, new_id = [uuid4().hex for _ in range(3)]
        exact = required_message(invoke(exact_id, confirmed_internal_id=patient.name), "REG-02 confirmed preparation")
        assert exact == {"action": "existing", "reason": "confirmed-internal-id", "patient_id": patient.name}
        distinct_id = uuid4().hex
        distinct_result = required_message(rpc(
            site, METHOD, auth, clinic=fixtures.clinic, request_id=distinct_id, name=distinct.patient_name,
            birth_date="1983-03-04", phone="+15555550101", confirmed_internal_id=distinct.name,
        ), "REG-02 distinct synthetic patient")
        assert distinct_result == {"action": "existing", "reason": "confirmed-internal-id",
                                   "patient_id": distinct.name}
        review = required_message(invoke(review_id), "REG-02 candidate review")
        assert review == {"action": "review", "reason": "possible-duplicate", "patient_id": None}
        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = list(workers.map(lambda _: invoke(new_id, "ASIA CI Unmatched"), range(2)))
        for outcome in outcomes:
            unmatched = required_message(outcome, "REG-02 concurrent unmatched preparation")
            assert unmatched == {"action": "new", "reason": "no-matching-candidate", "patient_id": None}
        status, forged = rpc(site, "frappe.client.insert", auth, doc={
            "doctype": DECISION, "actor": reviewer, "clinic": fixtures.clinic, "request_id": uuid4().hex,
            "request_fingerprint": "0" * 64, "decision": "review", "reason_code": "possible-duplicate",
            "review_state": "Pending", "decided_at": "2026-01-01 00:00:00",
        })
        assert status == 403 and forged.get("exc_type") == "PermissionError"
        status, result = invoke(uuid4().hex, clinic=fixtures.pharmacy)
        assert status == 403 and result.get("exc_type") == "PermissionError"
        with site_connection(site):
            assert frappe.db.count("Patient") == initial_count
            assert frappe.db.count(DECISION, {"actor": reviewer}) == 4
            receipt = frappe.db.get_value(DECISION, {"actor": reviewer, "request_id": review_id},
                                          ["review_state", "patient", "reason_code"], as_dict=True)
            assert receipt and receipt.review_state == "Pending" and not receipt.patient
            assert receipt.reason_code == "possible-duplicate"
            user = frappe.get_doc("User", reviewer)
            user.set("roles", [entry for entry in user.roles if entry.role != ROLE])
            user.save()
            frappe.db.commit()
        status, result = invoke(exact_id, confirmed_internal_id=patient.name)
        assert status == 403 and result.get("exc_type") == "PermissionError"
        with site_connection(site):
            assert frappe.db.count(DECISION, {"actor": reviewer}) == 4
            assert frappe.db.count("Patient") == initial_count
        print("PASS partial REG-02: authenticated exact, review, unmatched replay, scope and revocation.", flush=True)
    finally:
        with site_connection(site):
            update_site_config("asia_registration_preparation", "None")
