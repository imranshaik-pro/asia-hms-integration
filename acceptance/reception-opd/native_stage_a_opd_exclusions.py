"""Exercise native outpatient handoff exclusions through authenticated submit."""

import json

import frappe
from healthcare.healthcare.doctype.inpatient_record.inpatient_record import create_inpatient_record


ENCOUNTER = "Patient Encounter"
HANDOFF = "ASIA Rx Handoff"
SETTINGS = "ASIA Integration Settings"
SHARING_FLAG = "sharing_policy_approved"


def run(site, fixtures, site_connection, insert, rpc_request, required_message):
    """Use the existing job-owned fixture site and authenticated Physician."""
    with site_connection(site):
        handoff = frappe.get_doc(HANDOFF, fixtures.opd_cancellations["pending"][0])
        source = frappe.get_doc(ENCOUNTER, handoff.source_encounter)
        patient = frappe.get_doc("Patient", source.patient)
        row = source.drug_prescription[0]
        prescription = {
            field: row.get(field) for field in (
                "drug_code", "drug_name", "period", "dosage_form", "dosage_by_interval", "interval", "interval_uom",
            )
        }
        inpatient = insert("Patient", first_name="ASIA CI Inpatient Exclusion", sex=patient.sex)
        referral = insert(
            ENCOUNTER, patient=inpatient.name, company=fixtures.clinic,
            practitioner=source.practitioner, appointment_type=source.appointment_type,
        )
        inpatient_record = create_inpatient_record({
            "patient": inpatient.name, "admission_encounter": referral.name,
            "company": fixtures.clinic, "referring_practitioner": source.practitioner,
        })
        assert frappe.db.get_value("Patient", inpatient.name, "inpatient_record") == inpatient_record
        assert frappe.db.get_value("Inpatient Record", inpatient_record, "status") == "Admission Scheduled"
        original_sharing = frappe.db.get_single_value(SETTINGS, SHARING_FLAG)
        assert int(original_sharing) == 1
        baseline = frappe.db.count(HANDOFF)
        frappe.db.commit()

    evidence = {}
    names = set()
    for scenario in ("noMedication", "sharingDisabled", "wrongClinic", "inpatient"):
        company = fixtures.pharmacy if scenario == "wrongClinic" else fixtures.clinic
        medications = [] if scenario == "noMedication" else [prescription.copy()]
        fields = {
            "doctype": ENCOUNTER, "patient": inpatient.name if scenario == "inpatient" else source.patient,
            "company": company, "practitioner": source.practitioner,
            "appointment_type": source.appointment_type, "drug_prescription": medications,
        }
        if scenario == "inpatient":
            fields.update(inpatient_record=inpatient_record, inpatient_status="Admission Scheduled")

        try:
            if scenario == "sharingDisabled":
                with site_connection(site):
                    frappe.db.set_single_value(SETTINGS, SHARING_FLAG, 0)
                    frappe.db.commit()

            draft = required_message(
                rpc_request(site, "frappe.client.insert", fixtures.opd_physician_auth, doc=fields),
                f"OPD-03 {scenario} draft",
            )
            assert draft["docstatus"] == 0 and draft["name"] not in names
            names.add(draft["name"])
            signed = required_message(
                rpc_request(site, "frappe.client.submit", fixtures.opd_physician_auth, doc=draft),
                f"OPD-03 {scenario} submit",
            )
            assert signed["name"] == draft["name"] and signed["docstatus"] == 1

            with site_connection(site):
                encounter = frappe.get_doc(ENCOUNTER, signed["name"])
                assert encounter.docstatus == 1 and encounter.company == company
                assert len(encounter.drug_prescription) == len(medications)
                assert (encounter.inpatient_record or None) == (
                    inpatient_record if scenario == "inpatient" else None
                )
                assert int(frappe.db.get_single_value(SETTINGS, SHARING_FLAG)) == int(scenario != "sharingDisabled")
                evidence[scenario] = frappe.db.count(HANDOFF, {"source_encounter": encounter.name})
                assert evidence[scenario] == 0 and frappe.db.count(HANDOFF) == baseline
        finally:
            if scenario == "sharingDisabled":
                with site_connection(site):
                    frappe.db.set_single_value(SETTINGS, SHARING_FLAG, original_sharing)
                    frappe.db.commit()

    print("Stage A native case OPD-03: " + json.dumps(evidence, sort_keys=True), flush=True)
