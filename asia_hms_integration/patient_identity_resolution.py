"""Dormant registration matching. No repository access or patient mutation."""

from dataclasses import dataclass
from datetime import date
import unicodedata


@dataclass(frozen=True)
class Identity:
    name: str
    birth_date: date | None
    phone: str | None = None


@dataclass(frozen=True)
class PatientCandidate:
    patient_id: str
    identity: Identity


@dataclass(frozen=True)
class Match:
    action: str
    reason: str
    patient_id: str | None = None


def normalized_name(value):
    return unicodedata.normalize("NFC", " ".join(value.casefold().split()))


def _phone(value):
    """Compare only canonical international numbers supplied by validated intake."""
    if not isinstance(value, str) or not value.startswith("+"):
        return None
    digits = value[1:]
    if digits.isascii() and digits.isdecimal() and 8 <= len(digits) <= 15 and digits[0] != "0":
        return value
    return None


def match_patient(identity, candidates, *, confirmed_internal_id=None):
    """Classify a complete authorized lookup; a heuristic never resolves identity."""
    name = normalized_name(identity.name)
    if not name or type(identity.birth_date) is not date:
        return Match("review", "incomplete-identity")

    candidates = tuple(candidates)
    ids = {candidate.patient_id for candidate in candidates}
    if any(not isinstance(value, str) or not value.strip() for value in ids) or len(ids) != len(candidates):
        return Match("review", "inconsistent-candidates")

    close = []
    phone = _phone(identity.phone)
    for candidate in candidates:
        record = candidate.identity
        same_name = normalized_name(record.name) == name
        same_birth = record.birth_date == identity.birth_date
        record_phone = _phone(record.phone)
        shared_phone = bool(phone and phone == record_phone)
        if ((same_name and (same_birth or record.birth_date is None or not phone or not record_phone or shared_phone))
                or (same_birth and shared_phone)):
            close.append(candidate)

    if confirmed_internal_id is not None:
        if (len(close) == 1 and close[0].patient_id == confirmed_internal_id
                and close[0].identity.birth_date == identity.birth_date
                and normalized_name(close[0].identity.name) == name):
            return Match("existing", "confirmed-internal-id", confirmed_internal_id)
        return Match("review", "internal-id-conflict")
    if close:
        return Match("review", "possible-duplicate")
    return Match("new", "no-matching-candidate")


def identity_audit(match, *, actor_id, clinic_id, request_id, occurred_at):
    """Return attribution and outcome only, without names, dates of birth or phones."""
    if not all((actor_id, clinic_id, request_id, occurred_at)):
        raise ValueError("Complete registration audit attribution is required.")
    return {
        "actor": actor_id, "clinic": clinic_id, "request": request_id, "occurred_at": occurred_at,
        "action": match.action, "reason": match.reason,
    }
