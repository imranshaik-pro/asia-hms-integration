"""Exercise an authenticated synthetic inpatient encounter against Stage A."""

import json

import frappe


def run(site, fixtures, admission_name, auth, site_connection, rpc, message, inventory):
    """Record only partial BOUNDARY-01 evidence when no handoff exists."""
    handoff_type = "ASIA Rx Handoff"
    encounter_type = "Patient Encounter"
    downstream = (handoff_type, "Sales Invoice", "Sales Invoice Item", "ASIA Invoice Origin",
                  "Stock Entry", "Stock Entry Detail")

    def snapshot():
        return inventory(), tuple(frappe.db.count(table) for table in downstream)

    with site_connection(site):
        admission = frappe.get_doc("Inpatient Record", admission_name)
        assert admission.company == fixtures.clinic and admission.status == "Admitted"
        assert any(not row.left and not row.check_out for row in admission.inpatient_occupancies)
        referral = frappe.get_doc(encounter_type, admission.admission_encounter)
        settings = frappe.get_single("ASIA Integration Settings")
        assert settings.clinic_company == fixtures.clinic
        assert all(int(settings.get(flag) or 0) == 1 for flag in (
            "enabled", "enable_rx_handoff", "sharing_policy_approved",
        ))
        handoff = frappe.get_doc(handoff_type, fixtures.handoffs["creation"][0])
        source = frappe.get_doc(encounter_type, handoff.source_encounter)
        prescription = {field: source.drug_prescription[0].get(field) for field in (
            "drug_code", "drug_name", "period", "dosage_form", "dosage_by_interval", "interval", "interval_uom",
        )}
        before = snapshot()

    draft = message(rpc(site, "frappe.client.insert", auth, doc={
        "doctype": encounter_type, "patient": admission.patient, "company": admission.company,
        "practitioner": referral.practitioner, "appointment_type": referral.appointment_type,
        "inpatient_record": admission_name, "inpatient_status": "Admitted", "drug_prescription": [prescription],
    }), "BOUNDARY-01 inpatient encounter insert")
    signed = message(rpc(site, "frappe.client.submit", auth, doc=draft),
                     "BOUNDARY-01 inpatient encounter submit")
    assert signed["name"] == draft["name"] and signed["docstatus"] == 1

    with site_connection(site):
        encounter = frappe.get_doc(encounter_type, signed["name"])
        assert (encounter.docstatus, encounter.patient, encounter.company, encounter.inpatient_record) == (
            1, admission.patient, fixtures.clinic, admission_name,
        )
        assert len(encounter.drug_prescription) == 1
        assert encounter.drug_prescription[0].drug_code == prescription["drug_code"]
        assert not frappe.db.exists(handoff_type, {"source_encounter": encounter.name})
        assert not frappe.db.exists(handoff_type, encounter.name)
        assert snapshot() == before

    status, payload = rpc(
        site, "asia_hms_integration.invoice_draft.prepare_invoice_draft", fixtures.pharmacist_auth,
        handoff_name=encounter.name, demo_acknowledged=1,
    )
    assert (status, payload.get("exc_type")) == (404, "DoesNotExistError")
    with site_connection(site):
        assert not frappe.db.exists(handoff_type, {"source_encounter": encounter.name})
        assert snapshot() == before

    print("Stage A partial BOUNDARY-01: " + json.dumps({
        "submittedInpatientEncounter": True, "outpatientHandoffs": 0,
        "draftDenial": "missing-handoff", "draftHttpStatus": status, "downstreamUnchanged": True,
    }, sort_keys=True), flush=True)
