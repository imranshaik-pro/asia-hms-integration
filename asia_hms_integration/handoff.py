"""Create an idempotent pharmacy work queue entry on signed encounter submission.

The queue is stored in the same Frappe transaction as the finalized encounter.
Nothing is sent for drafts. Submission does not reserve inventory or create a bill.
"""

import frappe
from frappe.utils import now_datetime

from asia_hms_integration.handoff_policy import handoff_sharing_enabled, is_submitted_outpatient_encounter
from asia_hms_integration.handoff_transaction import handoff_service_write


def on_encounter_submit(encounter, method=None):
    settings = frappe.get_single("ASIA Integration Settings")
    if not handoff_sharing_enabled(settings):
        return
    if not settings.pharmacy_company or not is_submitted_outpatient_encounter(encounter, settings.clinic_company):
        return
    rows = encounter.get("drug_prescription") or []
    if not rows:
        return

    if frappe.db.exists("ASIA Rx Handoff", {"source_encounter": encounter.name}):
        return

    handoff = frappe.get_doc({
        "doctype": "ASIA Rx Handoff",
        "source_encounter": encounter.name,
        "clinic_company": encounter.company,
        "pharmacy_company": settings.pharmacy_company,
        "patient": encounter.patient,
        "patient_name": encounter.patient_name,
        "practitioner": encounter.practitioner,
        "created_at": now_datetime(),
        "status": "Pending",
    })
    for row in rows:
        # This version does not guess a dispensable quantity from the regimen.
        # Pharmacist must reconcile with Marley Medication Request and verify qty.
        handoff.append("items", {
            "source_row": row.name,
            "medication_item": row.drug_code,
            "medicine_name": row.drug_name or row.medication or row.drug_code,
            "dosage": row.dosage,
            "period": row.period,
            "quantity_to_dispense": 0,
            "quantity_needs_review": 1,
        })
    with handoff_service_write(handoff):
        handoff.insert(ignore_permissions=True)


def on_encounter_cancel(encounter, method=None):
    handoff_name = frappe.db.get_value(
        "ASIA Rx Handoff", {"source_encounter": encounter.name}, "name", for_update=True
    )
    if not handoff_name:
        return
    # Frappe has already written and locked the encounter before on_cancel.
    handoff = frappe.get_doc("ASIA Rx Handoff", handoff_name, for_update=True)
    if handoff.status == "Pending":
        handoff.status = "Cancelled"
    elif handoff.status != "Cancelled":
        # Never imply an already processed pharmacy sale was reversed.
        handoff.status = "Review Required"
    with handoff_service_write(handoff):
        handoff.save(ignore_permissions=True)
