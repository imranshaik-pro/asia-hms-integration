"""Verify native registration access under explicit synthetic Patient scope."""

import json

import frappe


def run(site, fixtures, site_connection, insert, actor, rpc_request, required_message):
    with site_connection(site):
        handoff = frappe.get_doc("ASIA Rx Handoff", fixtures.handoffs["creation"][0])
        source = frappe.get_doc("Patient Encounter", handoff.source_encounter)
        own = frappe.get_doc("Patient", fixtures.patient)
        assert source.company == fixtures.clinic and source.patient == own.name
        other = insert("Patient", first_name="ASIA CI Other Clinic Registration", sex=own.sex)
        other_encounter = insert(
            "Patient Encounter", patient=other.name, company=fixtures.pharmacy,
            practitioner=source.practitioner, appointment_type=source.appointment_type,
        )
        assert other_encounter.company != source.company
        assert other_encounter.patient == other.name
        registrar, auth = actor("scoped-registration", "Physician")
        insert(
            "User Permission", user=registrar, allow="Patient", for_value=own.name,
            apply_to_all_doctypes=0, applicable_for="Patient",
        )
        restricted_id = other.name
        before = other.as_dict()
        audit_filters = {"ref_doctype": "Patient", "docname": restricted_id}
        previous_versions = frappe.db.count("Version", audit_filters)
        frappe.db.commit()

    def native(method, **payload):
        return rpc_request(site, "frappe.client." + method, auth, **payload)

    def assert_denied(result, label):
        status, body = result
        exception = body.get("exc_type")
        if exception not in {"PermissionError", "ValidationError", "DoesNotExistError"}:
            exception = "unclassified"
        assert status == 403 and exception == "PermissionError" and not body.get("message"), (
            f"REG-03 {label}: HTTP {status} {exception}, expected HTTP 403 PermissionError"
        )

    own_read = required_message(native("get", doctype="Patient", name=own.name), "REG-03 own Patient read")
    assert own_read["name"] == own.name
    listed_status, listed = native(
        "get_list", doctype="Patient", fields=["name"],
        filters={"name": ["in", [own.name, restricted_id]]},
    )
    assert listed_status == 200 and listed.get("message") == [{"name": own.name}]
    assert_denied(native("get", doctype="Patient", name=restricted_id), "other Patient read")
    assert_denied(native(
        "set_value", doctype="Patient", name=restricted_id,
        fieldname="first_name", value="ASIA CI Unauthorized Update",
    ), "other Patient update")
    with site_connection(site):
        assert frappe.get_doc("Patient", restricted_id).as_dict() == before
        assert frappe.db.count("Version", audit_filters) == previous_versions

    print("Stage A native case REG-03: " + json.dumps({
        "listContainsOtherClinicPatient": False, "directReadAllowed": False,
        "directUpdateAllowed": False, "disclosedRecords": 0, "persistedChanges": 0,
    }, sort_keys=True), flush=True)
