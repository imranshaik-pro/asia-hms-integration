"""Shared policy for entry points that expose or act on prescription handoffs."""


def handoff_sharing_enabled(settings):
    return all(settings.get(field) in (1, "1") for field in (
        "enabled", "enable_rx_handoff", "sharing_policy_approved",
    ))


def is_submitted_outpatient_encounter(encounter, clinic_company):
    """Allow submitted clinic encounters with or without an appointment."""
    return bool(
        clinic_company
        and encounter.get("company") == clinic_company
        and encounter.get("docstatus") == 1
        and not encounter.get("inpatient_record")
    )
