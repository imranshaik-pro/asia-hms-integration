"""Audited clinician review for submitted encounters with native linked orders."""

import frappe
from frappe.utils import now_datetime

from asia_hms_integration.initial_release_stores import _current, _insert, _key
from asia_hms_integration.native_initial_release import savepoint


EVENT = "ASIA OPD Review Event"
REASONS = {
    "review": ("linked-medication", "fulfillment-uncertain"),
    "escalate": ("pharmacy-reconciliation", "clinical-policy-review"),
}


def _review_key(encounter_id, action):
    return _key(EVENT, encounter_id, action)


@frappe.whitelist(methods=["POST"])
def record_review(encounter_id, action, reason=None):
    """Record a clinician-owned review or escalation without clinical mutation."""
    config = frappe.conf.get("asia_opd_clinician_review")
    actor = frappe.session.user
    if (not isinstance(config, dict) or config.get("enabled") is not True
            or not config.get("clinic") or actor in (None, "", "Guest", "Administrator")
            or not frappe.db.table_exists(EVENT)):
        raise frappe.PermissionError("Clinical review is disabled.")
    if (type(encounter_id) is not str or not encounter_id.strip() or len(encounter_id) > 140
            or type(action) is not str or action not in REASONS
            or type(reason) is not str or reason not in REASONS[action]):
        raise frappe.ValidationError("Invalid clinical review request.")

    clinic = config["clinic"]
    try:
        with savepoint(frappe):
            enabled = frappe.db.get_value("User", actor, "enabled", for_update=True)
            role = frappe.db.get_value(
                "Has Role", {"parent": actor, "parenttype": "User", "parentfield": "roles",
                             "role": "Physician"}, "name", for_update=True,
            )
            if enabled != 1 or not role:
                raise PermissionError
            company = frappe.get_doc("Company", clinic, for_update=True)
            company.check_permission("read")
            encounter = frappe.get_doc("Patient Encounter", encounter_id, for_update=True)
            encounter.check_permission("read")
            if encounter.company != clinic or encounter.docstatus != 1 or not encounter.practitioner:
                raise PermissionError
            if frappe.db.get_value("Healthcare Practitioner", encounter.practitioner, "user_id",
                                   for_update=True) != actor:
                raise PermissionError
            if not frappe.db.get_value("Medication Request", {
                "order_group": encounter_id, "patient": encounter.patient, "docstatus": 1,
            }, "name", for_update=True):
                raise frappe.ValidationError("A submitted linked medication request is required.")

            review = _current(frappe, EVENT, _review_key(encounter_id, "review"))
            if review is not None and (
                review.owner != actor or review.clinician != actor or review.clinic != clinic
                or review.encounter != encounter_id or review.action != "review" or not review.recorded_at
            ):
                raise PermissionError
            if action == "escalate" and review is None:
                raise frappe.ValidationError("Record clinician review before escalation.")
            escalation = _current(frappe, EVENT, _review_key(encounter_id, "escalate"))
            if escalation is not None and (
                review is None or escalation.owner != actor or escalation.clinician != actor
                or escalation.clinic != clinic or escalation.encounter != encounter_id
                or escalation.action != "escalate" or not escalation.recorded_at
            ):
                raise PermissionError
            existing = review if action == "review" else escalation
            if existing is not None and existing.reason != reason:
                raise frappe.ValidationError("A recorded clinical reason cannot be changed.")
            if existing is None:
                _insert(frappe, {"doctype": EVENT, "encounter": encounter_id, "clinic": clinic,
                                 "clinician": actor, "action": action, "reason": reason,
                                 "recorded_at": now_datetime()},
                        _review_key(encounter_id, action))
            state = "escalated" if action == "escalate" or escalation is not None else "reviewed"
    except (PermissionError, frappe.PermissionError, frappe.DoesNotExistError):
        raise frappe.PermissionError("Clinical review denied.") from None
    return {"state": state, "cancellation_allowed": False}
