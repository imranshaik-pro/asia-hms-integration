"""Authenticated Patient creation controls for the separate disposable run."""

from concurrent.futures import ThreadPoolExecutor
from csv import writer
from io import StringIO
import json
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.app import application
from werkzeug.test import Client
from frappe.core.doctype.data_import.import_provider import get_import_provider
from frappe.core.doctype.data_import.importer import Importer
from frappe.installer import update_site_config
from frappe.permissions import add_permission, update_permission_property

from asia_hms_integration import registration_creation as creation
from asia_hms_integration.registration_preparation_api import ROLE, ROSTER


METHOD = "asia_hms_integration.registration_creation.create_distinct_patient"
PILOT_ROLE = creation.CREATOR
SETTINGS = {"patient_name_by": "Naming Series", "send_registration_msg": 0,
            "collect_registration_fee": 0, "link_customer_to_patient": 0}


def run(site, fixtures, site_connection, insert, actor, rpc, inventory, identity_evidence):
    clinic = fixtures.clinic

    def audit_state():
        return tuple(tuple(frappe.get_all(kind, pluck="name", order_by="name"))
                     for kind in ("Comment", "Version"))

    def state():
        return (
            tuple(tuple(frappe.get_all(kind, pluck="name", order_by="name"))
                  for kind in ("Patient", "Contact", "Customer", ROSTER, creation.RECEIPT)),
            inventory(),
        )

    def protected_state():
        return tuple(frappe.get_all(kind, fields=["*"], order_by="name")
                     for kind in ("Patient", "Contact", "Customer", ROSTER, creation.RECEIPT)), inventory()

    with site_connection(site):
        assert not frappe.conf.get("asia_registration_preparation")
        old_settings = {field: frappe.db.get_single_value("Healthcare Settings", field) for field in SETTINGS}
        sex = frappe.db.get_value("Patient", fixtures.patient, "sex")
        assert sex
        old_roster = set(frappe.get_all(ROSTER, filters={"clinic": clinic, "active": 1}, pluck="patient"))
        for patient in sorted(set(frappe.get_all("Patient", pluck="name")) - old_roster):
            insert(ROSTER, clinic=clinic, patient=patient, active=1)
        insert("Role", role_name=PILOT_ROLE)
        for kind in ("Patient", ROSTER, creation.RECEIPT):
            add_permission(kind, PILOT_ROLE, ptype="create")
        update_permission_property(creation.RECEIPT, PILOT_ROLE, 0, "read", value=1)
        update_permission_property(creation.RECEIPT, PILOT_ROLE, 0, "if_owner", value=1)
        registrar, auth = actor("registration-creation", ROLE, PILOT_ROLE)
        peer, peer_auth = actor("registration-creation-peer", ROLE, PILOT_ROLE)
        _, outsider = actor("registration-creation-outsider")
        for authorized in (registrar, peer):
            insert("User Permission", user=authorized, allow="Company", for_value=clinic,
                   apply_to_all_doctypes=0, applicable_for="Company")
        for field, value in SETTINGS.items():
            frappe.db.set_single_value("Healthcare Settings", field, value)
        frappe.db.commit()
        baseline = state()
        audit_baseline = audit_state()
        config = {"clinic": clinic, "signing_key": uuid4().hex + uuid4().hex,
                  "require_clinic_roster": True, "allow_distinct_creation": True}
        assert creation.pilot_enabled(config)
        update_site_config("asia_registration_preparation", config)

    def request(credentials, request_id, **overrides):
        fields = {"clinic": clinic, "request_id": request_id, "name": "ASIA CI Distinct Pilot Patient",
                  "birth_date": "2001-11-19", "phone": "+15555550841", "sex": sex}
        fields.update(overrides)
        return rpc(site, METHOD, credentials, **fields)

    def deny_http(result, status, exception):
        assert (result[0], result[1].get("exc_type")) == (status, exception)

    try:
        token = uuid4().hex
        deny_http(request(outsider, token), 403, "PermissionError")
        deny_http(request(auth, token, clinic=fixtures.pharmacy), 403, "PermissionError")
        direct = {"first_name": "ASIA CI Direct Patient", "dob": "2001-02-03", "sex": sex}
        with site_connection(site):
            writer_baseline = protected_state()
        deny_http(rpc(site, "frappe.client.insert", auth, doc={"doctype": "Patient", **direct}),
                  403, "PermissionError")
        response = Client(application).post(
            "/api/resource/Patient", base_url=f"http://{site}",
            headers={"Authorization": auth, "Accept": "application/json"}, json=direct,
        )
        deny_http((response.status_code, response.get_json(silent=True) or {}), 403, "PermissionError")
        desk = {"doctype": "Patient", "name": "new-asia-ci-patient-probe", "__islocal": 1, **direct}
        deny_http(rpc(site, "frappe.desk.form.save.savedocs", auth, doc=json.dumps(desk), action="Save"),
                  403, "PermissionError")
        with site_connection(site):
            fields = frappe._dict(first_name="ASIA CI Patient Import Guard", sex=sex, dob="2001-02-03")
            import_context = SimpleNamespace(
                doctype="Patient", _uses_tree_aliases=False,
                data_import=frappe.new_doc("Data Import"),
            )
            frappe.set_user(registrar)
            try:
                assert frappe.has_permission("Patient", "create")
                try:
                    Importer.insert_record(import_context, fields)
                except frappe.PermissionError as error:
                    assert str(error) == "Patient identity writes require the guarded registration pilot."
                else:
                    raise AssertionError("The native importer escaped the Patient creation guard.")
            finally:
                frappe.set_user("Administrator")
                frappe.db.rollback()

            try:
                insert("Patient", **fields)
            except frappe.PermissionError as error:
                assert str(error) == "Patient identity writes require the guarded registration pilot."
            else:
                raise AssertionError("The internal Patient writer escaped the creation guard.")
            finally:
                frappe.db.rollback()
            assert state() == baseline and audit_state() == audit_baseline
            assert protected_state() == writer_baseline
            print("PASS partial REG-02: native import writer and internal ORM insertion denied.", flush=True)
            member = frappe.db.get_value(ROSTER, {"clinic": clinic, "patient": fixtures.patient}, "name")
            assert member
            membership = frappe.get_doc(ROSTER, member)
            membership.active = 0
            membership.save()
            frappe.db.commit()
            incomplete_audit = audit_state()
        try:
            deny_http(request(auth, token), 403, "PermissionError")
            with site_connection(site):
                assert state() == baseline and audit_state() == incomplete_audit
        finally:
            with site_connection(site):
                membership = frappe.get_doc(ROSTER, member)
                membership.active = 1
                membership.save()
                frappe.db.commit()
                after_restoration_audit = audit_state()

        original_insert = creation._insert
        def fail_after_receipt(*args, **kwargs):
            original_insert(*args, **kwargs)
            raise frappe.ValidationError("Synthetic late Patient receipt failure.")

        with patch.object(creation, "_insert", fail_after_receipt):
            deny_http(request(auth, token), 417, "ValidationError")
        with site_connection(site):
            assert state() == baseline and audit_state() == after_restoration_audit

        barrier = Barrier(2, timeout=15)
        def compete():
            barrier.wait()
            return request(auth, token)
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(compete) for _ in range(2)]
            results = [future.result(timeout=30) for future in futures]
        assert all(result[0] == 200 for result in results)
        messages = [result[1]["message"] for result in results]
        patient_id = messages[0]["patient_id"]
        assert patient_id and messages[0] == messages[1]
        with site_connection(site):
            assert patient_id not in baseline[0][0]
            assert frappe.db.count(ROSTER, {"clinic": clinic, "patient": patient_id, "active": 1}) == 1
            assert frappe.db.count(creation.RECEIPT, {"actor": registrar, "clinic": clinic,
                                                     "request_id": token, "patient": patient_id}) == 1
            current = state()
            assert len(current[0][0]) == len(baseline[0][0]) + 1
            assert current[1] == baseline[1]
        assert request(auth, token)[1]["message"] == messages[0]
        deny_http(request(auth, uuid4().hex), 417, "ValidationError")
        with site_connection(site):
            assert state() == current
        distinct = request(auth, uuid4().hex, birth_date="2002-12-20", phone="+15555550842")
        assert distinct[0] == 200
        assert distinct[1]["message"]["patient_id"] != patient_id
        actor_barrier = Barrier(2, timeout=15)

        def compete_across_actors(credentials):
            actor_barrier.wait()
            return request(credentials, uuid4().hex, name="ASIA CI Cross Actor Patient",
                           birth_date="2003-12-20", phone="+15555550843")

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(compete_across_actors, credentials) for credentials in (auth, peer_auth)]
            across_actors = [future.result(timeout=30) for future in futures]
        assert sorted(response[0] for response in across_actors) == [200, 417]
        for response in across_actors:
            if response[0] == 417:
                deny_http(response, 417, "ValidationError")
        with site_connection(site):
            final = state()
            assert len(final[0][0]) == len(baseline[0][0]) + 3
            assert len(final[0][3]) == len(baseline[0][3]) + 3
            assert len(final[0][4]) == len(baseline[0][4]) + 3
            assert final[1] == baseline[1]
            user = frappe.get_doc("User", registrar)
            user.set("roles", [entry for entry in user.roles if entry.role != PILOT_ROLE])
            user.save()
            frappe.db.commit()
        deny_http(request(auth, token), 403, "PermissionError")
        with site_connection(site):
            assert state() == final
        print("PASS partial REG-02 Patient pilot: one concurrent creation, replay, denial and rollback.", flush=True)
        # Use the still-authorized peer so import cannot pass merely due to
        # the earlier registrar revocation. This is a native inline job on
        # the disposable site, with the same processing path as the worker.
        with site_connection(site):
            assert get_import_provider("Patient") is None
            update_permission_property("Patient", PILOT_ROLE, 0, "import", value=1)
            add_permission("Data Import", PILOT_ROLE, ptype="read")
            update_permission_property("Data Import", PILOT_ROLE, 0, "write", value=1)
            update_permission_property("Data Import", PILOT_ROLE, 0, "create", value=1)
            update_permission_property("Data Import", PILOT_ROLE, 0, "if_owner", value=1)
            csv = StringIO()
            rows = writer(csv)
            rows.writerow(["First Name", "Gender", "Date of birth", "Mobile"])
            rows.writerow(["ASIA CI Import Boundary Patient", sex, "2001-02-03", "+15555550844"])
            attachment = insert("File", file_name="asia-stage-a-patient-import.csv", is_private=1,
                                content=csv.getvalue().encode("utf-8"))
            frappe.db.commit()
        # Frappe sets the document owner to the inserting session, overriding an owner
        # supplied in the payload. Exercise the authenticated actor's native create.
        status, payload = rpc(site, "frappe.client.insert", peer_auth, doc={
            "doctype": "Data Import", "reference_doctype": "Patient",
            "import_type": "Insert New Records", "import_file": attachment.file_url, "mute_emails": 1,
        })
        assert status == 200 and isinstance(payload.get("message"), dict)
        with site_connection(site):
            data_import = frappe.get_doc("Data Import", payload["message"]["name"])
            assert data_import.owner == peer and data_import.payload_count == 1
            before_import = protected_state()
        with patch.object(frappe, "in_test", True):
            status, payload = rpc(
                site, "frappe.core.doctype.data_import.data_import.form_start_import",
                peer_auth, data_import=data_import.name,
            )
        result = payload if isinstance(payload, dict) else {}
        exception = result.get("exc_type")
        if exception not in ("PermissionError", "ValidationError", "DoesNotExistError", "LinkValidationError"):
            exception = "none" if exception is None else "unclassified"
        started = result.get("message") is True
        with site_connection(site):
            unchanged = protected_state() == before_import
        safe_status = status if type(status) is int and 100 <= status <= 599 else "unclassified"
        print(f"Stage A Patient CSV import start: status={safe_status} exception={exception} "
              f"jobStarted={started} protectedStateUnchanged={unchanged}", flush=True)
        assert status == 200 and started and unchanged
        with site_connection(site):
            logs = frappe.get_all("Data Import Log", filters={"data_import": data_import.name},
                                  fields=["success", "messages", "exception"])
            terminal_status = frappe.db.get_value("Data Import", data_import.name, "status")
            known_statuses = {"Pending", "In Progress", "Success", "Partial Success", "Error", "Timed Out"}
            reported_status = terminal_status if terminal_status in known_statuses else "unclassified"
            print(f"Stage A Patient CSV import terminal status: {reported_status}", flush=True)
            assert terminal_status == "Error", "Rejected CSV row must leave the import in Error"
            assert len(logs) == 1 and not logs[0].success
            detail = " ".join(str(logs[0].get(field) or "") for field in ("messages", "exception"))
            assert "Patient identity writes require the guarded registration pilot." in detail
            assert protected_state() == before_import
        # Synthetic actor and clinic labels avoid exposing account or patient identifiers.
        # This record documents native coverage. Owner approval remains separate.
        print("Stage A native case REG-02-v1: " + json.dumps({
            "policyApproved": False,
            "engineeringPrinciplesApproved": True,
            "demographicCorrectionQualified": False,
            "releaseWriterInventoryQualified": False,
            "verifiedIdentityMatches": 0,
            "ambiguousRoutedForReview": False,
            "supervisorConfirmed": False,
            "identityReplayVerified": False,
            "identityScopeDenialVerified": False,
            "identityRollbackVerified": False,
            **identity_evidence,
            "sameNameKeptSeparate": True,
            "unrelatedChanges": 0,
            "writerActor": "synthetic-registration-creator",
            "importActor": "synthetic-registration-peer",
            "scope": "synthetic-configured-clinic",
            "guardedRequestStatus": distinct[0],
            "writersDenied": ["rpc", "rest", "desk", "importer", "internal-orm", "csv-import"],
            "configuredCustomProvider": False,
            "importStartStatus": status,
            "importOwnerMatches": data_import.owner == peer,
            "importTerminalStatus": terminal_status,
            "importGuardRejected": True,
            "protectedStateUnchanged": unchanged,
        }, sort_keys=True), flush=True)
        print("PASS partial REG-02: authenticated CSV import job reached the Patient guard.", flush=True)
    finally:
        with site_connection(site):
            update_site_config("asia_registration_preparation", None)
            for field, value in old_settings.items():
                frappe.db.set_single_value("Healthcare Settings", field, value)
            frappe.db.commit()
