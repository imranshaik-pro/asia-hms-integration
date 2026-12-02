"""Read-only provenance checks for Healthcare encounter projections."""

from asia_hms_integration.handoff_policy import is_submitted_outpatient_encounter


def validate_outpatient_source(encounter, *, patient, clinic_company, appointment=None):
    """Verify an authorized snapshot of the encounter and its linked appointment."""
    if (not patient or encounter.get("patient") != patient
            or not encounter.get("practitioner")
            or not is_submitted_outpatient_encounter(encounter, clinic_company)):
        raise ValueError("A submitted outpatient encounter for the scoped patient is required.")
    appointment_name = encounter.get("appointment")
    if not appointment_name and appointment is None:
        return
    if (not appointment_name or appointment is None or appointment.get("name") != appointment_name
            or appointment.get("docstatus") == 2 or appointment.get("status") == "Cancelled"
            or any(appointment.get(field) != encounter.get(field)
                   for field in ("patient", "company", "practitioner"))):
        raise ValueError("The encounter does not match its active appointment.")
