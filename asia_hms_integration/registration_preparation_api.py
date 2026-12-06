"""Scoped Frappe registration preparation. The site must explicitly enable it."""

from datetime import date

import frappe
from frappe.utils import now_datetime

from asia_hms_integration.initial_release_stores import RegistrationIntake
from asia_hms_integration.native_initial_release import PreparationRecovery, prepare_registration
from asia_hms_integration.patient_identity_resolution import Identity


ROLE = "ASIA Registration Reviewer"


class RegistrationScope:
    """Use current, explicit grants rather than cached roles or a broad lookup."""

    def __init__(self, clinic):
        self.clinic = clinic

    @staticmethod
    def _grants(actor, doctype, value=None):
        filters = {"user": actor, "allow": doctype, "applicable_for": doctype, "apply_to_all_doctypes": 0}
        if value is not None:
            filters["for_value"] = value
        return frappe.db.get_values("User Permission", filters, "for_value", for_update=True, pluck=True)

    def can_register(self, actor, clinic):
        if not self.clinic or clinic != self.clinic:
            return False
        user = frappe.db.get_value("User", actor, "enabled", for_update=True)
        role = frappe.db.get_value(
            "Has Role", {"parent": actor, "parenttype": "User", "parentfield": "roles", "role": ROLE},
            "name", for_update=True,
        )
        return bool(user == 1 and role and set(self._grants(actor, "Company")) == {clinic})

    def patient_ids(self, actor, clinic):
        return set(self._grants(actor, "Patient")) if clinic == self.clinic else set()

    def has_patient(self, actor, clinic, patient_id):
        return clinic == self.clinic and bool(self._grants(actor, "Patient", patient_id))

    def can_review(self, actor, clinic, patient_id):
        return self.can_register(actor, clinic) and self.has_patient(actor, clinic, patient_id)


@frappe.whitelist(methods=["POST"])
def prepare_identity(clinic, request_id, name, birth_date=None, phone=None, confirmed_internal_id=None):
    """Prepare an identity decision without creating or modifying a Patient."""
    config = frappe.conf.get("asia_registration_preparation")
    if (not isinstance(config, dict) or not config.get("clinic") or not isinstance(config.get("signing_key"), str)):
        raise frappe.PermissionError("Registration preparation is disabled.")
    if (not isinstance(name, str) or not name.strip() or len(name) > 180
            or phone is not None and (not isinstance(phone, str) or len(phone) > 32)
            or confirmed_internal_id is not None
            and (not isinstance(confirmed_internal_id, str) or not confirmed_internal_id.strip())):
        raise frappe.ValidationError("Invalid registration identity input.")
    try:
        birth = date.fromisoformat(birth_date) if birth_date is not None else None
        if birth is not None and (birth.isoformat() != birth_date or birth > date.today()):
            raise ValueError
        if clinic != config["clinic"]:
            raise PermissionError
        identity = Identity(name, birth, phone)
        recovery = PreparationRecovery(frappe, f"{__name__}.prepare_identity")
        decision = recovery.run(lambda: prepare_registration(
            frappe, RegistrationScope(config["clinic"]),
            RegistrationIntake(frappe, bytes.fromhex(config["signing_key"]), now_datetime),
            clinic=clinic, identity=identity, request_id=request_id, confirmed_internal_id=confirmed_internal_id,
            recovery=recovery,
        ))
    except PermissionError:
        raise frappe.PermissionError("Registration preparation denied.") from None
    except (TypeError, ValueError):
        raise frappe.ValidationError("Registration preparation request is invalid.") from None
    return {"action": decision.action, "reason": decision.reason, "patient_id": decision.patient_id}
