"""Integration hooks for one-site Frappe/ERPNext/Marley Healthcare v16."""

app_name = "asia_hms_integration"
app_title = "ASIA HMS Integration"
app_publisher = "ASIA HMS Team"
app_description = "Clinic and pharmacy handoff with live pharmacy stock lookup"
app_email = "support@example.invalid"
app_license = "MIT"

# The installed Frappe app is named healthcare (repository: earthians/marley).
required_apps = ["erpnext", "healthcare"]

before_install = "asia_hms_integration.setup.before_install"
after_install = "asia_hms_integration.setup.after_install"
after_migrate = "asia_hms_integration.setup.after_migrate"

permission_query_conditions = {
    "ASIA Rx Handoff": "asia_hms_integration.handoff_permissions.handoff_query",
}

has_permission = {
    "ASIA Rx Handoff": "asia_hms_integration.handoff_permissions.handoff_permission",
}

_PATIENT_CREATION_GUARD = "asia_hms_integration.registration_creation.guard_patient_writer"

override_whitelisted_methods = {
    "healthcare.healthcare.doctype.patient_appointment.patient_appointment.update_status":
        "asia_hms_integration.appointment_writer_guard.guarded_update_status",
    "healthcare.healthcare.doctype.patient_appointment.patient_appointment.check_in_appointment":
        "asia_hms_integration.appointment_writer_guard.guarded_check_in",
    "healthcare.healthcare.doctype.patient_appointment.patient_appointment.invoice_appointment":
        "asia_hms_integration.appointment_writer_guard.guarded_invoice_appointment",
    "healthcare.healthcare.doctype.patient_appointment.patient_appointment.update_fee_validity":
        "asia_hms_integration.appointment_writer_guard.guarded_update_fee_validity",
}

doc_events = {
    "Patient": {
        "before_insert": _PATIENT_CREATION_GUARD,
        "validate": _PATIENT_CREATION_GUARD,
        "before_rename": _PATIENT_CREATION_GUARD,
        "on_trash": _PATIENT_CREATION_GUARD,
    },
    "Patient Appointment": {
        event: "asia_hms_integration.appointment_writer_guard.guard_appointment_document"
        for event in ("before_insert", "before_validate", "before_submit", "before_cancel",
                     "before_update_after_submit", "before_rename", "on_trash")
    },
    "Patient Encounter": {
        "on_submit": "asia_hms_integration.handoff.on_encounter_submit",
        "on_cancel": "asia_hms_integration.handoff.on_encounter_cancel",
    },
    "Sales Invoice": {
        "validate": [
            "asia_hms_integration.invoice_draft.protect_linked_draft",
            "asia_hms_integration.initial_release_hooks.guard_consultation_invoice",
        ],
        "before_insert": [
            "asia_hms_integration.invoice_draft.block_linked_invoice_copy",
            "asia_hms_integration.initial_release_hooks.guard_consultation_insert",
        ],
        "before_submit": [
            "asia_hms_integration.invoice_draft.block_linked_invoice_submission",
            "asia_hms_integration.initial_release_hooks.guard_consultation_invoice",
        ],
        "on_trash": [
            "asia_hms_integration.invoice_draft.block_linked_invoice_removal",
            "asia_hms_integration.initial_release_hooks.guard_consultation_invoice",
        ],
        "before_rename": [
            "asia_hms_integration.invoice_draft.block_linked_invoice_rename",
            "asia_hms_integration.initial_release_hooks.guard_consultation_invoice",
        ],
    },
}

doctype_js = {
    "Patient Encounter": "public/js/patient_encounter.js",
    "ASIA Rx Handoff": "public/js/asia_rx_handoff.js",
}
