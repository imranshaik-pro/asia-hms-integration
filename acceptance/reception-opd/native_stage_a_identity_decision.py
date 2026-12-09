"""Partial REG-02 native evidence from a synthetic-only registration fixture."""

import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from threading import Barrier

import frappe
import frappe.app
from frappe.installer import update_site_config
from frappe.permissions import add_permission, update_permission_property

from asia_hms_integration.initial_release_stores import REVIEW, RegistrationIntake
from asia_hms_integration import registration_preparation_api
from asia_hms_integration.registration_preparation_api import ROSTER, SUPERVISOR
from asia_hms_integration.native_initial_release import PreparationRecovery
from native_stage_a_diagnostics import Probe, inject_late_validation, observe_native_requests

ROLE = "ASIA Registration Reviewer"
DECISION = "ASIA Registration Decision"
METHOD = "asia_hms_integration.registration_preparation_api.prepare_identity"
SEQUENTIAL_UNMATCHED = ("ASIA CI Sequential Unmatched", "1990-05-06", "+15555550102")
CONCURRENT_UNMATCHED = ("ASIA CI Concurrent Unmatched", "1992-07-08", "+15555550103")


def run(site, fixtures, site_connection, insert, actor, rpc, required_message):
    with Probe("registration").collect() as probe:
        with observe_native_requests(frappe.app, probe, rpc, PreparationRecovery) as observed_rpc:
            return run_probe(probe, site, fixtures, site_connection, insert, actor, observed_rpc)


def run_probe(probe, site, fixtures, site_connection, insert, actor, rpc):
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    if (not run_id.isascii() or not run_id.isdecimal() or site != f"phase2b-{run_id}.test"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("GITHUB_REPOSITORY") != "imranshaik-pro/asia-hms-integration"
            or os.environ.get("GITHUB_REF") != "refs/heads/test/native-stage-a"
            or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"):
        raise RuntimeError("Registration fixtures require the isolated first-attempt job.")
    def state():
        return {
            key: tuple(frappe.get_all(table, filters=filters, pluck="name", order_by="name"))
            for key, table, filters in (
                ("patient", "Patient", {}), ("contact", "Contact", {}), ("customer", "Customer", {}),
                ("decision", DECISION, {"actor": reviewer}), ("comment", "Comment", {}),
                ("version", "Version", {}),
            )
        }

    birth, phone = "1980-01-02", "+15555550100"
    with site_connection(site):
        if frappe.conf.get("asia_registration_preparation"):
            raise RuntimeError("Unexpected pre-existing registration configuration.")
        probe.at("schema")
        probe.require(frappe.get_meta(DECISION).name == DECISION)
        probe.at("role")
        insert("Role", role_name=ROLE)
        insert("Role", role_name=SUPERVISOR)
        add_permission(DECISION, SUPERVISOR, ptype="read")
        add_permission(REVIEW, SUPERVISOR, ptype="create")
        update_permission_property(REVIEW, SUPERVISOR, 0, "read", value=1)
        update_permission_property(REVIEW, SUPERVISOR, 0, "if_owner", value=1)
        add_permission("Company", ROLE, ptype="read")
        add_permission("Patient", ROLE, ptype="read")
        add_permission(DECISION, ROLE, ptype="create")
        update_permission_property(DECISION, ROLE, 0, "read", value=1)
        update_permission_property(DECISION, ROLE, 0, "if_owner", value=1)
        probe.at("actor")
        reviewer, auth = actor("registration-decision", ROLE)
        supervisor, supervisor_auth = actor("registration-supervisor", ROLE, SUPERVISOR)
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
        for doctype, value in (("Company", fixtures.clinic), ("Patient", patient.name)):
            insert("User Permission", user=supervisor, allow=doctype, for_value=value,
                   apply_to_all_doctypes=0, applicable_for=doctype)
        for enrolled in (patient, sibling, distinct):
            insert(ROSTER, clinic=fixtures.clinic, patient=enrolled.name, active=1)
        probe.require(distinct.name != patient.name)
        probe.at("baseline")
        initial_count = frappe.db.count("Patient")
        probe.baseline = state()

        def snapshot():
            with site_connection(site):
                return state()

        probe.snapshot = snapshot
        frappe.db.commit()
        probe.at("configuration")
        update_site_config("asia_registration_preparation", {
            "clinic": fixtures.clinic, "signing_key": secrets.token_hex(32),
            "allow_supervisor_resolution": True, "require_clinic_roster": True,
        })

    def invoke(request_id, name=patient.patient_name, clinic=fixtures.clinic,
               birth_date=birth, contact=phone, **payload):
        return rpc(site, METHOD, auth, clinic=clinic, request_id=request_id, name=name, birth_date=birth_date,
                   phone=contact, **payload)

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
        shared_id, sequential_id = uuid4().hex, uuid4().hex
        probe.at("shared-attribute-review")
        shared = probe.message(invoke(shared_id, "ASIA CI Different Name Shared Attributes"))
        probe.require(shared == {"action": "review", "reason": "possible-duplicate", "patient_id": None})
        expected_new = {"action": "new", "reason": "no-matching-candidate", "patient_id": None}
        probe.at("sequential-create")
        def unmatched(request_id, values, **kwargs):
            name, birth_date, contact = values
            return invoke(request_id, name, birth_date=birth_date, contact=contact, **kwargs)

        probe.at("late-rollback")
        before_late = snapshot()
        late_id = uuid4().hex
        inject_late_validation(RegistrationIntake, "record_decision", frappe.ValidationError,
                               lambda: unmatched(late_id, SEQUENTIAL_UNMATCHED))
        probe.compare(before_late, snapshot())
        with site_connection(site):
            probe.require(not frappe.db.exists(DECISION, {"actor": reviewer, "request_id": late_id}))
        probe.at("sequential-create")
        sequential = probe.message(unmatched(sequential_id, SEQUENTIAL_UNMATCHED))
        probe.require(sequential == expected_new)
        probe.at("sequential-replay")
        probe.require(probe.message(unmatched(sequential_id, SEQUENTIAL_UNMATCHED)) == sequential)
        probe.at("concurrent-baseline")
        with site_connection(site):
            probe.require(frappe.db.count(DECISION, {"actor": reviewer}) == 5)
            probe.require(not frappe.db.exists(DECISION, {"actor": reviewer, "request_id": new_id}))
        probe.at("concurrent-dispatch")
        barrier = Barrier(2, timeout=15)

        def compete(phase):
            barrier.wait()
            return unmatched(new_id, CONCURRENT_UNMATCHED, diagnostic_phase=phase)

        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = list(workers.map(compete, ("concurrent-first", "concurrent-second")))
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
            probe.require(count == 6, expected=6, actual=count)
            probe.at("review-state")
            for request_id in (review_id, shared_id):
                receipt = frappe.db.get_value(DECISION, {"actor": reviewer, "request_id": request_id},
                                              ["decision", "review_state", "patient", "reason_code", "owner", "clinic", "decided_at"], as_dict=True)
                probe.require(bool(receipt and receipt.decision == "review"
                                   and receipt.review_state == "Pending" and not receipt.patient
                                   and receipt.reason_code == "possible-duplicate"
                                   and receipt.owner == reviewer and receipt.clinic == fixtures.clinic
                                   and receipt.decided_at))
            for request_id in (sequential_id, new_id):
                probe.require(frappe.db.count(DECISION, {"actor": reviewer, "request_id": request_id}) == 1)
                decision = frappe.db.get_value(DECISION, {"actor": reviewer, "request_id": request_id},
                                               ["decision", "reason_code", "patient", "review_state"], as_dict=True)
                probe.require(bool(decision and decision.decision == "new"
                                   and decision.reason_code == "no-matching-candidate"
                                   and not decision.patient and decision.review_state == "Not Required"))
            pending = frappe.db.get_value(DECISION, {"actor": reviewer, "request_id": review_id}, "name")
            probe.require(bool(pending))
            insert("User Permission", user=supervisor, allow=DECISION, for_value=pending,
                   apply_to_all_doctypes=0, applicable_for=DECISION)
            frappe.db.commit()

        def protected_source():
            return (
                frappe.db.get_value("Patient", patient.name,
                                    ["name", "patient_name", "dob", "mobile", "modified", "owner"]),
                frappe.db.get_value(DECISION, pending, [
                    "actor", "clinic", "request_id", "request_fingerprint", "decision", "reason_code",
                    "patient", "review_state", "decided_at", "modified", "owner",
                ]),
            )

        with site_connection(site):
            source_before = protected_source()
            probe.require(all(source_before))

        def resolve(credentials, **overrides):
            fields = {"clinic": fixtures.clinic, "decision_name": pending, "patient_id": patient.name,
                      "name": patient.patient_name, "birth_date": birth, "phone": phone}
            fields.update(overrides)
            return rpc(site, "asia_hms_integration.registration_preparation_api.resolve_existing_identity",
                       credentials, **fields)

        probe.at("supervisor-denial")
        probe.deny(resolve(auth))
        probe.deny(resolve(supervisor_auth, clinic=fixtures.pharmacy))
        probe.deny(resolve(supervisor_auth, patient_id=sibling.name))
        probe.deny(resolve(supervisor_auth, name="ASIA CI Different Identity"))
        probe.at("supervisor-rollback")
        before_review = snapshot()
        inject_late_validation(registration_preparation_api, "record_registration_review", frappe.ValidationError,
                               lambda: resolve(supervisor_auth))
        probe.compare(before_review, snapshot())
        with site_connection(site):
            probe.require(frappe.db.count(REVIEW, {"source_decision": pending}) == 0)
        probe.at("supervisor-resolution")
        expected = {"action": "existing", "patient_id": patient.name}
        probe.require(probe.message(resolve(supervisor_auth)) == expected)
        probe.require(probe.message(resolve(supervisor_auth)) == expected)
        with site_connection(site):
            rows = frappe.get_all(REVIEW, filters={"source_decision": pending},
                                  fields=["owner", "supervisor", "clinic", "patient", "reason_code", "reviewed_at"])
            probe.require(len(rows) == 1)
            review_row = rows[0]
            probe.require((review_row.owner, review_row.supervisor, review_row.clinic, review_row.patient,
                           review_row.reason_code) == (supervisor, supervisor, fixtures.clinic, patient.name,
                                                       "verified-internal-id"))
            probe.require(bool(review_row.reviewed_at) and frappe.db.get_value(
                DECISION, pending, "review_state",
            ) == "Pending")
            user = frappe.get_doc("User", supervisor)
            user.set("roles", [entry for entry in user.roles if entry.role != SUPERVISOR])
            user.save()
            frappe.db.commit()
        probe.at("supervisor-revocation")
        probe.deny(resolve(supervisor_auth))
        with site_connection(site):
            probe.require(frappe.db.count(REVIEW, {"source_decision": pending}) == 1)
            probe.require(protected_source() == source_before)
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
            probe.require(count == 6, expected=6, actual=count)
            count = frappe.db.count("Patient")
            probe.require(count == initial_count, expected=initial_count, actual=count)
        print("PASS partial REG-02: authenticated exact, review, unmatched replay, scope and revocation.", flush=True)
        return {
            "verifiedIdentityMatches": int(exact.get("patient_id") == patient.name),
            "ambiguousRoutedForReview": review.get("action") == "review",
            "supervisorConfirmed": True,
            "identityReplayVerified": True,
            "identityScopeDenialVerified": True,
            "identityRollbackVerified": True,
        }
    finally:
        with site_connection(site):
            update_site_config("asia_registration_preparation", "None")
