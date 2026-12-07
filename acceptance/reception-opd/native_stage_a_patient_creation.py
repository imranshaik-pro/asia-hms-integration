"""Authenticated Patient creation controls for the separate disposable run."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.installer import update_site_config
from frappe.permissions import add_permission, update_permission_property

from asia_hms_integration import registration_creation as creation
from asia_hms_integration.registration_preparation_api import ROLE, ROSTER


METHOD = "asia_hms_integration.registration_creation.create_distinct_patient"
PILOT_ROLE = creation.CREATOR
SETTINGS = {"patient_name_by": "Naming Series", "send_registration_msg": 0,
            "collect_registration_fee": 0, "link_customer_to_patient": 0}


def run(site, fixtures, site_connection, insert, actor, rpc, inventory):
    clinic = fixtures.clinic

    def state():
        return (
            tuple(tuple(frappe.get_all(kind, pluck="name", order_by="name"))
                  for kind in ("Patient", "Contact", "Customer", ROSTER, creation.RECEIPT)),
            inventory(),
        )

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
        _, outsider = actor("registration-creation-outsider")
        insert("User Permission", user=registrar, allow="Company", for_value=clinic,
               apply_to_all_doctypes=0, applicable_for="Company")
        for field, value in SETTINGS.items():
            frappe.db.set_single_value("Healthcare Settings", field, value)
        frappe.db.commit()
        baseline = state()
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
        deny_http(rpc(site, "frappe.client.insert", auth, doc={
            "doctype": "Patient", "first_name": "ASIA CI Direct Patient",
            "dob": "2001-02-03", "sex": sex,
        }), 403, "PermissionError")
        with site_connection(site):
            assert state() == baseline

        original_insert = creation._insert
        def fail_after_receipt(*args, **kwargs):
            original_insert(*args, **kwargs)
            raise frappe.ValidationError("Synthetic late Patient receipt failure.")

        with patch.object(creation, "_insert", fail_after_receipt):
            deny_http(request(auth, token), 417, "ValidationError")
        with site_connection(site):
            assert state() == baseline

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
        with site_connection(site):
            final = state()
            assert len(final[0][0]) == len(baseline[0][0]) + 2
            assert len(final[0][3]) == len(baseline[0][3]) + 2
            assert len(final[0][4]) == len(baseline[0][4]) + 2
            assert final[1] == baseline[1]
            user = frappe.get_doc("User", registrar)
            user.set("roles", [entry for entry in user.roles if entry.role != PILOT_ROLE])
            user.save()
            frappe.db.commit()
        deny_http(request(auth, token), 403, "PermissionError")
        with site_connection(site):
            assert state() == final
        print("PASS partial REG-02 Patient pilot: one concurrent creation, replay, denial and rollback.", flush=True)
    finally:
        with site_connection(site):
            update_site_config("asia_registration_preparation", None)
            for field, value in old_settings.items():
                frappe.db.set_single_value("Healthcare Settings", field, value)
            frappe.db.commit()
