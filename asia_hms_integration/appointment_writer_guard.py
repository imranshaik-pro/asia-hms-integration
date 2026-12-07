"""Contain Marley's direct status RPC before it reaches a database write."""

import frappe


@frappe.whitelist()
def guarded_update_status(appointment_id: str, status: str):
    actor = frappe.session.user
    if not actor or actor == "Guest":
        raise frappe.PermissionError("Appointment write is not authorized.")
    initial = frappe.get_doc("Patient Appointment", appointment_id)
    initial.check_permission("write")
    frappe.get_doc("Company", initial.company, for_update=True)
    current = frappe.get_doc("Patient Appointment", appointment_id, for_update=True)
    current.check_permission("write")
    if current.company != initial.company:
        raise frappe.PermissionError("Appointment company changed during authorization.")
    if current.company == frappe.conf.get("asia_contained_appointment_clinic"):
        raise frappe.PermissionError("Use the clinic-scoped appointment operation.")

    from healthcare.healthcare.doctype.patient_appointment.patient_appointment import update_status
    return update_status(appointment_id, status)
