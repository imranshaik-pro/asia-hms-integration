"""Verify native admission and one open bed occupancy on the synthetic site."""

import json
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import get_datetime, get_system_timezone, now_datetime
from healthcare.healthcare.doctype.inpatient_record.inpatient_record import create_inpatient_record


ADMISSION = "Inpatient Record"
BED = "Healthcare Service Unit"
ENCOUNTER = "Patient Encounter"
OCCUPANCY = "Inpatient Occupancy"


def run(site, fixtures, site_connection, insert, actor, rpc_request, inventory):
    with site_connection(site):
        source_name = frappe.db.get_value(
            "ASIA Rx Handoff", fixtures.handoffs["creation"][0], "source_encounter",
        )
        source = frappe.get_doc(ENCOUNTER, source_name)
        patient = insert("Patient", first_name="ASIA CI Admission",
                         sex=frappe.db.get_value("Patient", source.patient, "sex"))
        physician, auth = actor("inpatient-admission", "Physician")
        practitioner = insert("Healthcare Practitioner", first_name="ASIA CI Admission Physician", user_id=physician)
        encounter = insert(ENCOUNTER, patient=patient.name, company=fixtures.clinic,
                           practitioner=practitioner.name, appointment_type=source.appointment_type)
        admission = create_inpatient_record({
            "patient": patient.name, "admission_encounter": encounter.name,
            "company": fixtures.clinic, "referring_practitioner": practitioner.name,
        })
        assert frappe.has_permission(ADMISSION, "write", doc=admission, user=physician)
        bed_type = insert("Healthcare Service Unit Type", service_unit_type="ASIA CI Inpatient Bed",
                          inpatient_occupancy=1, is_billable=0)
        root = frappe.db.get_value(BED, {"is_group": 1, "parent_healthcare_service_unit": ["is", "not set"]})
        if not root:
            root = insert(BED, healthcare_service_unit_name="ASIA CI Inpatient Units",
                          company=fixtures.clinic, is_group=1).name
        bed = insert(BED, healthcare_service_unit_name="ASIA CI Inpatient Bed A", company=fixtures.clinic,
                     parent_healthcare_service_unit=root, service_unit_type=bed_type.name, occupancy_status="Vacant")
        assert bed.inpatient_occupancy and bed.occupancy_status == "Vacant"
        assert frappe.db.get_value(ADMISSION, admission, "status") == "Admission Scheduled"
        scheduled_count = frappe.db.count(OCCUPANCY, {"parent": admission, "parenttype": ADMISSION})
        assert scheduled_count == 0
        check_in = now_datetime().replace(microsecond=0)
        stock_before = inventory()
        frappe.db.commit()

    status, payload = rpc_request(site, "run_doc_method", auth, dt=ADMISSION, dn=admission,
                                  method="admit", args={"service_unit": bed.name, "check_in": str(check_in)})
    assert status == 200 and not payload.get("exc_type"), f"IPD-01 admission RPC returned HTTP {status}"

    with site_connection(site):
        record = frappe.get_doc(ADMISSION, admission)
        active = frappe.get_all(ADMISSION, filters={"patient": patient.name, "status": "Admitted"}, pluck="name")
        assert active == [admission]
        assert (record.patient, record.admission_encounter, record.company) == (
            patient.name, encounter.name, fixtures.clinic,
        )
        assert record.modified_by == physician
        patient_link = frappe.db.get_value("Patient", patient.name, ["inpatient_record", "inpatient_status"])
        assert tuple(patient_link) == (admission, "Admitted")
        assert len(record.inpatient_occupancies) == 1
        occupancy = record.inpatient_occupancies[0]
        assert occupancy.service_unit == bed.name and not occupancy.left and not occupancy.check_out
        assert get_datetime(occupancy.check_in) == check_in
        assert occupancy.modified_by == physician
        assert frappe.db.count(OCCUPANCY, {"service_unit": bed.name, "left": 0}) == 1
        assert frappe.db.get_value(BED, bed.name, "occupancy_status") == "Occupied"
        assert inventory() == stock_before
        start = int(check_in.replace(tzinfo=ZoneInfo(get_system_timezone())).timestamp() * 1000)

    expected = {"admission": "SYN-IPD-ADMISSION", "patient": "SYN-IPD-PATIENT",
                "encounter": "SYN-IPD-ENCOUNTER", "company": "SYN-IPD-CLINIC", "bed": "SYN-IPD-BED"}
    evidence = {
        "expected": expected,
        "scheduled": {"occupancyCount": scheduled_count},
        "final": {
            "activeAdmissions": [{key: value for key, value in expected.items() if key != "bed"}],
            "occupancies": [{"admission": expected["admission"], "patient": expected["patient"],
                             "company": expected["company"], "bed": expected["bed"],
                             "actor": "SYN-IPD-PHYSICIAN", "start": start, "end": None}],
        },
    }
    print("Stage A native case IPD-01-v1: " + json.dumps(evidence, sort_keys=True), flush=True)
    return admission, auth
