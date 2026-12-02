"""Current reads and service writes for the encounter-to-handoff workflow."""

from contextlib import contextmanager

import frappe
from frappe import _

from asia_hms_integration.handoff_policy import is_submitted_outpatient_encounter


@contextmanager
def handoff_service_write(handoff):
    previous = frappe.flags.get("asia_handoff_service_write")
    frappe.flags.asia_handoff_service_write = handoff
    try:
        yield
    finally:
        frappe.flags.asia_handoff_service_write = previous


def lock_prescription(handoff_name, settings):
    """Lock encounter then handoff, using current reads for both documents."""
    hint = frappe.get_doc("ASIA Rx Handoff", handoff_name)
    hint.check_permission("read")
    encounter = frappe.get_doc("Patient Encounter", hint.source_encounter, for_update=True)
    handoff = frappe.get_doc("ASIA Rx Handoff", handoff_name, for_update=True)
    handoff.check_permission("read")
    if (
        handoff.source_encounter != encounter.name
        or handoff.clinic_company != settings.clinic_company
        or handoff.pharmacy_company != settings.pharmacy_company
    ):
        frappe.throw(_("Handoff source or companies do not match the approved settings."), frappe.PermissionError)
    if not is_submitted_outpatient_encounter(encounter, settings.clinic_company):
        frappe.throw(_("The source encounter must remain a submitted outpatient encounter at the configured clinic."))
    return encounter, handoff
