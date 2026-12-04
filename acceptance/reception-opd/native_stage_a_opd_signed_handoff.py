"""Verify appointment-to-handoff identity through native Stage A operations."""
import json
from traceback import walk_tb
from unittest.mock import patch

import frappe
import frappe.app
from frappe.utils import nowdate

from asia_hms_integration.handoff import on_encounter_submit


ENCOUNTER = "Patient Encounter"
HANDOFF = "ASIA Rx Handoff"
APPOINTMENT = "Patient Appointment"


def run(site, fixtures, site_connection, insert, actor, rpc_request, required_message, inventory):
    with site_connection(site):
        existing = frappe.get_doc(HANDOFF, fixtures.handoffs["creation"][0])
        template = frappe.get_doc(ENCOUNTER, existing.source_encounter)
        source_row = template.drug_prescription[0]
        prescription = {
            field: source_row.get(field) for field in (
                "drug_code", "drug_name", "period", "dosage_form",
                "dosage_by_interval", "interval", "interval_uom",
            )
        }
        settings = frappe.get_single("ASIA Integration Settings")
        assert (settings.clinic_company, settings.pharmacy_company) == (fixtures.clinic, fixtures.pharmacy)
        physician, auth = actor("opd-signing", "Physician")
        practitioner = insert("Healthcare Practitioner", first_name="ASIA CI Signing Prescriber", user_id=physician)
        baseline = frappe.db.count(HANDOFF)
        today = nowdate()
        downstream = ("Sales Invoice", "Sales Invoice Item", "ASIA Invoice Origin")
        invoice_baseline = {doctype: frappe.db.count(doctype) for doctype in downstream}
        inventory_baseline = inventory()
        frappe.db.commit()

    def native(method, label, **fields):
        handle_exception = frappe.app.handle_exception

        def observe_error(exc):
            locations = []
            for frame, lineno in walk_tb(exc.__traceback__):
                module = frame.f_globals.get("__name__", "")
                if module.startswith(("frappe.", "healthcare.", "erpnext.", "asia_hms_integration.")):
                    locations.append(f"{module}.{frame.f_code.co_name}:{lineno}")
            print(f"{label} native error path: " + " -> ".join(locations[-14:]), flush=True)
            return handle_exception(exc)

        with patch.object(frappe.app, "handle_exception", observe_error):
            result = rpc_request(site, "frappe.client." + method, auth, **fields)
        status, payload = result
        if status != 200 or not isinstance(payload.get("message"), dict):
            exception = payload.get("exc_type")
            allowed = {"PermissionError", "DoesNotExistError", "LinkValidationError", "OverlapError",
                       "MandatoryError", "ValidationError", "TypeError", "AttributeError"}
            known_reasons = {
                "Please set a Customer linked to the Patient": "patient-customer-link",
                "Patient already has an appointment booked for the same day": "appointment-overlap",
                "Could not find": "invalid-link",
                "Value missing for": "mandatory-field",
                "Not permitted": "native-permission",
            }
            messages = payload.get("_server_messages")
            codes = sorted(code for text, code in known_reasons.items()
                           if isinstance(messages, str) and text in messages)
            print(f"{label}: HTTP {status}, exception={exception if exception in allowed else 'unavailable'}, "
                  f"reason={','.join(codes) if codes else 'unclassified'}", flush=True)
        return required_message(result, label)

    appointment = native("insert", "OPD-01 appointment", doc={
        "doctype": APPOINTMENT, "patient": template.patient, "company": fixtures.clinic,
        "appointment_for": "Practitioner", "practitioner": practitioner.name,
        "appointment_type": template.appointment_type, "appointment_date": today,
        "appointment_time": "09:00:00", "duration": 15,
    })
    draft = native("insert", "OPD-01 draft encounter", doc={
        "doctype": ENCOUNTER, "patient": template.patient, "company": fixtures.clinic,
        "practitioner": practitioner.name, "appointment": appointment["name"],
        "appointment_type": template.appointment_type, "encounter_date": today,
        "drug_prescription": [prescription],
    })
    assert draft["docstatus"] == 0
    handoff_filters = {"source_encounter": draft["name"]}
    with site_connection(site):
        draft_handoffs = frappe.db.count(HANDOFF, handoff_filters)
        assert draft_handoffs == 0 and frappe.db.count(HANDOFF) == baseline

    signed = native("submit", "OPD-01 signed encounter", doc=draft)
    assert signed["name"] == draft["name"] and signed["docstatus"] == 1
    with site_connection(site):
        encounter = frappe.get_doc(ENCOUNTER, signed["name"])
        appointment_doc = frappe.get_doc(APPOINTMENT, appointment["name"])
        assert encounter.docstatus == 1 and encounter.modified_by == physician
        assert len(encounter.drug_prescription) == 1
        assert encounter.appointment == appointment_doc.name
        assert appointment_doc.patient == encounter.patient == template.patient
        assert appointment_doc.practitioner == encounter.practitioner == practitioner.name
        assert appointment_doc.company == encounter.company == fixtures.clinic
        submitted_names = frappe.get_all(HANDOFF, filters=handoff_filters, pluck="name")
        assert len(submitted_names) == 1 and frappe.db.count(HANDOFF) == baseline + 1
        handoff = frappe.get_doc(HANDOFF, submitted_names[0])
        assert handoff.status == "Pending" and len(handoff.items) == 1
        source_links = {
            "appointment": appointment_doc.name, "encounter": encounter.name,
            "sourceRow": encounter.drug_prescription[0].name, "patient": encounter.patient,
            "practitioner": encounter.practitioner, "clinicCompany": encounter.company,
            "pharmacyCompany": fixtures.pharmacy,
        }
        source_encounter = frappe.get_doc(ENCOUNTER, handoff.source_encounter)
        observed_links = {
            "appointment": source_encounter.appointment, "encounter": handoff.source_encounter,
            "sourceRow": handoff.items[0].source_row, "patient": handoff.patient,
            "practitioner": handoff.practitioner, "clinicCompany": handoff.clinic_company,
            "pharmacyCompany": handoff.pharmacy_company,
        }
        assert observed_links == source_links and all(source_links.values())
        assert handoff.items[0].medication_item == encounter.drug_prescription[0].drug_code
        original = handoff.as_dict()

        # Replay the actual post-submit integration callback without resubmitting the document.
        frappe.set_user(physician)
        try:
            encounter.check_permission("submit")
            on_encounter_submit(encounter)
        finally:
            frappe.set_user("Administrator")
        replayed_names = frappe.get_all(HANDOFF, filters=handoff_filters, pluck="name")
        assert replayed_names == submitted_names and frappe.db.count(HANDOFF) == baseline + 1
        assert frappe.get_doc(HANDOFF, replayed_names[0]).as_dict() == original
        assert {doctype: frappe.db.count(doctype) for doctype in downstream} == invoice_baseline
        assert inventory() == inventory_baseline
        frappe.db.rollback()

    aliases = {key: "synthetic-opd01-" + key for key in source_links}
    print("Stage A native case OPD-01: " + json.dumps({
        "draftHandoffs": draft_handoffs, "submittedHandoffs": len(submitted_names),
        "replayedHandoffs": len(replayed_names), "signedDocstatus": int(encounter.docstatus),
        "status": handoff.status, "replayIdsMatch": replayed_names == submitted_names,
        "observedLinks": aliases, "sourceLinks": aliases,
    }, sort_keys=True), flush=True)
