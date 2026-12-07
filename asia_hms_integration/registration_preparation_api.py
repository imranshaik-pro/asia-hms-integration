"""Scoped Frappe registration preparation. The site must explicitly enable it."""

from datetime import date
import hmac

import frappe
from frappe.utils import now_datetime

from asia_hms_integration.initial_release_stores import (
    REGISTRATION, REVIEW, RegistrationIntake, record_registration_review, registration_fingerprint,
)
from asia_hms_integration.native_initial_release import PreparationRecovery, prepare_registration, savepoint
from asia_hms_integration.patient_identity_resolution import Identity, normalized_name


ROLE = "ASIA Registration Reviewer"
SUPERVISOR = "ASIA Registration Supervisor"
ROSTER = "ASIA Clinic Patient"


class RegistrationScope:
    """Use current, explicit grants rather than cached roles or a broad lookup."""

    def __init__(self, clinic, *, require_roster=False):
        self.clinic = clinic
        self.require_roster = require_roster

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

    def can_supervise(self, actor, clinic):
        return self.can_register(actor, clinic) and bool(frappe.db.get_value(
            "Has Role", {"parent": actor, "parenttype": "User", "parentfield": "roles", "role": SUPERVISOR},
            "name", for_update=True,
        ))

    def _roster(self, clinic, patient_id=None):
        if not frappe.db.table_exists(ROSTER):
            raise PermissionError("Clinic patient roster is unavailable.")
        filters = {"clinic": clinic, "active": 1}
        if patient_id is not None:
            filters["patient"] = patient_id
        return set(frappe.db.get_values(ROSTER, filters, "patient", for_update=True, pluck=True))

    def patient_ids(self, actor, clinic):
        if clinic != self.clinic:
            return set()
        grants = set(self._grants(actor, "Patient"))
        if not self.require_roster:
            return grants
        roster = self._roster(clinic)
        if not roster or not roster <= grants:
            raise PermissionError("Registration requires access to the complete clinic roster.")
        return roster

    def has_patient(self, actor, clinic, patient_id):
        return (clinic == self.clinic and bool(self._grants(actor, "Patient", patient_id))
                and (not self.require_roster or patient_id in self._roster(clinic, patient_id)))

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
            frappe, RegistrationScope(config["clinic"], require_roster=config.get("require_clinic_roster") is True),
            RegistrationIntake(frappe, bytes.fromhex(config["signing_key"]), now_datetime),
            clinic=clinic, identity=identity, request_id=request_id, confirmed_internal_id=confirmed_internal_id,
            recovery=recovery,
        ))
    except PermissionError:
        raise frappe.PermissionError("Registration preparation denied.") from None
    except (TypeError, ValueError):
        raise frappe.ValidationError("Registration preparation request is invalid.") from None
    return {"action": decision.action, "reason": decision.reason, "patient_id": decision.patient_id}



@frappe.whitelist(methods=["POST"])
def resolve_existing_identity(clinic, decision_name, patient_id, name, birth_date, phone=None):
    """Record a supervisor's explicit existing-patient confirmation for a pending match."""
    config = frappe.conf.get("asia_registration_preparation")
    actor = frappe.session.user
    if (not isinstance(config, dict) or config.get("allow_supervisor_resolution") is not True
            or clinic != config.get("clinic") or not actor or actor in {"Guest", "Administrator"}
            or not frappe.db.table_exists(REVIEW)):
        raise frappe.PermissionError("Registration resolution is disabled.")
    if (type(decision_name) is not str or len(decision_name) != 64
            or any(value not in "0123456789abcdef" for value in decision_name)
            or type(patient_id) is not str or not patient_id.strip() or len(patient_id) > 140
            or type(name) is not str or not name.strip() or len(name) > 180
            or phone is not None and (type(phone) is not str or len(phone) > 32)):
        raise frappe.ValidationError("Invalid registration resolution input.")
    try:
        birth = date.fromisoformat(birth_date)
        key = bytes.fromhex(config.get("signing_key", ""))
        if len(key) < 32 or birth.isoformat() != birth_date or birth > date.today():
            raise ValueError
        with savepoint(frappe):
            scope = RegistrationScope(clinic, require_roster=config.get("require_clinic_roster") is True)
            if not scope.can_supervise(actor, clinic):
                raise PermissionError
            company = frappe.get_doc("Company", clinic, for_update=True)
            company.check_permission("read")
            if not scope.has_patient(actor, clinic, patient_id):
                raise PermissionError
            decision = frappe.get_doc(REGISTRATION, decision_name, for_update=True)
            decision.check_permission("read")
            if (decision.clinic != clinic or decision.actor == actor or decision.owner != decision.actor
                    or not decision.decided_at or decision.decision != "review" or decision.review_state != "Pending"
                    or decision.reason_code != "possible-duplicate" or decision.patient):
                raise PermissionError
            expected = registration_fingerprint(key, decision.actor, clinic, decision.request_id,
                                                Identity(name, birth, phone), None)
            if not hmac.compare_digest(expected, decision.request_fingerprint):
                raise PermissionError
            patient = frappe.get_doc("Patient", patient_id, for_update=True)
            patient.check_permission("read")
            if (normalized_name(patient.patient_name) != normalized_name(name)
                    or str(patient.dob) != birth.isoformat()):
                raise PermissionError
            record_registration_review(frappe, decision, actor, patient.name,
                                       "verified-internal-id", now_datetime())
    except (PermissionError, frappe.PermissionError, frappe.DoesNotExistError):
        raise frappe.PermissionError("Registration resolution denied.") from None
    except (TypeError, ValueError):
        raise frappe.ValidationError("Registration resolution is invalid.") from None
    return {"action": "existing", "patient_id": patient.name}
