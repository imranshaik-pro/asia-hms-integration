"""Guarded native Patient creation for the isolated Stage A pilot."""

from datetime import date
import hmac
import os

import frappe
from frappe.utils import now_datetime

from asia_hms_integration.initial_release_stores import _current, _insert, _key, registration_fingerprint
from asia_hms_integration.native_initial_release import PreparationRecovery, savepoint
from asia_hms_integration.patient_identity_resolution import Identity, PatientCandidate, match_patient, normalized_name
from asia_hms_integration.registration_preparation_api import ROSTER, RegistrationScope


RECEIPT = "ASIA Patient Creation"
CREATOR = "ASIA Registration Creator"
FLAG = "asia_distinct_patient_insert"
GUARD = "asia_hms_integration.registration_creation.guard_patient_writer"
IDENTITY_FIELDS = ("first_name", "middle_name", "last_name", "patient_name", "dob", "mobile", "sex")


def pilot_enabled(config):
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    return (isinstance(config, dict) and config.get("allow_distinct_creation") is True
            and config.get("require_clinic_roster") is True
            and run_id.isascii() and run_id.isdecimal()
            and frappe.local.site == f"phase2b-{run_id}.test"
            and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("GITHUB_REPOSITORY") == "imranshaik-pro/asia-hms-integration"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REF") == "refs/heads/test/native-stage-a"
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1")


def guard_patient_writer(patient, method=None, *args, **kwargs):
    if not pilot_enabled(frappe.conf.get("asia_registration_preparation")):
        return
    if method == "before_insert" and frappe.flags.get(FLAG) is patient:
        return
    if method == "validate":
        if patient.is_new() and frappe.flags.get(FLAG) is patient:
            return
        previous = patient.get_doc_before_save()
        if previous and all(patient.get(field) == previous.get(field) for field in IDENTITY_FIELDS):
            return
    raise frappe.PermissionError("Patient identity writes require the guarded registration pilot.")


def _check_side_effect_settings():
    rows = dict(frappe.db.sql(
        """SELECT field, value FROM tabSingles WHERE doctype = 'Healthcare Settings'
           AND field IN ('send_registration_msg', 'collect_registration_fee',
                         'link_customer_to_patient', 'patient_name_by') FOR UPDATE"""
    ))
    if (rows.get("patient_name_by") != "Naming Series"
            or any(rows.get(field) not in (None, "", 0, "0")
                   for field in ("send_registration_msg", "collect_registration_fee", "link_customer_to_patient"))):
        raise PermissionError("Native Patient side effects are not qualified for this pilot.")


def _create_under_lock(config, actor, clinic, request_id, identity, sex, recovery):
    scope = RegistrationScope(clinic, require_roster=True)
    if not scope.can_register(actor, clinic):
        raise PermissionError
    creator_role = frappe.db.get_value(
        "Has Role", {"parent": actor, "parenttype": "User", "parentfield": "roles", "role": CREATOR},
        "name", for_update=True,
    )
    if not creator_role or not frappe.has_permission("Patient", "create"):
        raise PermissionError
    company = frappe.get_doc("Company", clinic, for_update=True)
    company.check_permission("read")
    events = frappe.get_doc_hooks().get("Patient", {})
    if any(GUARD not in events.get(event, ()) for event in
           ("before_insert", "validate", "before_rename", "on_trash")):
        raise PermissionError
    _check_side_effect_settings()

    secret = bytes.fromhex(config.get("signing_key", ""))
    if len(secret) < 32:
        raise ValueError
    signature = registration_fingerprint(secret, actor, clinic, request_id, identity, sex)
    key = _key(RECEIPT, actor, clinic, request_id)
    with recovery.ownership_read():
        receipt = _current(frappe, RECEIPT, key)
    if receipt is not None:
        if (receipt.owner != actor or receipt.actor != actor or receipt.clinic != clinic
                or receipt.request_id != request_id
                or not hmac.compare_digest(receipt.request_fingerprint, signature)
                or not receipt.created_at or not receipt.patient
                or receipt.patient not in scope._roster(clinic, receipt.patient)):
            raise PermissionError
        return receipt.patient

    # The initial pilot is intentionally limited to a complete single-clinic
    # census. These locked identity projections are used only for comparison.
    with recovery.ownership_read():
        rows = frappe.db.get_values("Patient", {}, ["name", "patient_name", "dob", "mobile"],
                                   for_update=True, order_by="name")
        roster = scope._roster(clinic)
    if not roster or roster != {row[0] for row in rows}:
        raise PermissionError("The clinic roster does not cover the site Patient census.")
    candidates = [PatientCandidate(patient_id, Identity(full_name,
                  date.fromisoformat(dob) if isinstance(dob, str) else dob, mobile))
                  for patient_id, full_name, dob, mobile in rows]
    if match_patient(identity, candidates).action != "new":
        raise ValueError("Patient identity requires review.")

    patient = frappe.new_doc("Patient")
    patient.update({"first_name": identity.name, "dob": identity.birth_date,
                    "mobile": identity.phone, "sex": sex, "invite_user": 0})
    previous = frappe.flags.get(FLAG)
    frappe.flags[FLAG] = patient
    try:
        patient.insert()
    finally:
        frappe.flags[FLAG] = previous
    if not patient.name or normalized_name(patient.name) == normalized_name(identity.name):
        raise ValueError("Native Patient numbering did not return an internal Patient ID.")
    frappe.get_doc({"doctype": ROSTER, "clinic": clinic, "patient": patient.name, "active": 1}).insert()
    _insert(frappe, {"doctype": RECEIPT, "actor": actor, "clinic": clinic, "request_id": request_id,
                     "request_fingerprint": signature, "patient": patient.name,
                     "created_at": now_datetime()}, key)
    return patient.name


@frappe.whitelist(methods=["POST"])
def create_distinct_patient(clinic, request_id, name, birth_date, phone, sex):
    """Create an opaque native Patient ID and durable receipt after locked deduplication."""
    config = frappe.conf.get("asia_registration_preparation")
    actor = frappe.session.user
    if (not pilot_enabled(config) or clinic != config.get("clinic") or not actor
            or actor in {"Guest", "Administrator"} or not frappe.db.table_exists(RECEIPT)
            or not frappe.db.table_exists(ROSTER)):
        raise frappe.PermissionError("Patient creation pilot is disabled.")
    if (type(request_id) is not str or len(request_id) != 32
            or any(char not in "0123456789abcdef" for char in request_id)
            or type(name) is not str or not name.strip() or len(name) > 120
            or type(phone) is not str or not phone.startswith("+") or not phone[1:].isascii()
            or not phone[1:].isdecimal() or not 8 <= len(phone[1:]) <= 15 or phone[1] == "0"
            or type(sex) is not str or not sex.strip() or len(sex) > 140):
        raise frappe.ValidationError("Invalid Patient creation input.")
    try:
        birth = date.fromisoformat(birth_date)
        if birth.isoformat() != birth_date or birth > date.today():
            raise ValueError
        recovery = PreparationRecovery(frappe, f"{__name__}.create_distinct_patient")

        def attempt():
            with savepoint(frappe, recovery):
                return _create_under_lock(config, actor, clinic, request_id,
                                          Identity(name.strip(), birth, phone), sex, recovery)

        result = recovery.run(attempt)
    except (PermissionError, frappe.PermissionError, frappe.DoesNotExistError):
        raise frappe.PermissionError("Patient creation denied.") from None
    except (TypeError, ValueError):
        raise frappe.ValidationError("Patient creation requires review.") from None
    return {"patient_id": result}
