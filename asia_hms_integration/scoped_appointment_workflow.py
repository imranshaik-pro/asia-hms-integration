"""Dormant clinic appointment operations for a trusted, transaction-scoped adapter."""

from dataclasses import dataclass, replace
from datetime import datetime


WRITE_FLAG = "asia_scoped_appointment_write"


@dataclass(frozen=True)
class Appointment:
    clinic: str
    patient: str
    practitioner: str
    service_unit: str
    start: datetime
    end: datetime
    status: str = "Scheduled"
    name: str | None = None


def slot_conflicts(proposed, active, *, capacity, exclude=None):
    """Check overlapping active bookings under the caller's shared schedule lock."""
    if type(capacity) is not int or capacity < 1:
        raise ValueError("Appointment capacity must be a positive integer.")
    shared = 0
    for other in active:
        if other.name == exclude or other.status == "Cancelled":
            continue
        if not (other.start < proposed.end and proposed.start < other.end):
            continue
        if other.patient == proposed.patient or other.practitioner == proposed.practitioner:
            return True
        if other.service_unit == proposed.service_unit:
            shared += 1
    return shared >= capacity


def change_appointment(store, *, actor, action, name=None, booking=None, window=None, reason=None):
    """Use current reads and a shared schedule lock before every native transition.

    The adapter must share its lock with all appointment writers and reject raw
    native routes separately. Eligibility, overlap reads and save are within one
    transaction. The store owns time-zone, working-window and capacity rules.
    """
    if action not in {"book", "reschedule", "check-in", "cancel"}:
        raise PermissionError("Appointment action is not permitted.")
    if ((action == "book") != (booking is not None and name is None)
            or (action != "book" and (not name or booking is not None))
            or (action == "reschedule") != (window is not None)):
        raise ValueError("Invalid appointment action inputs.")

    with store.transaction():
        store.lock_schedule()
        clinics = store.receptionist_clinics(actor)
        previous = store.read_appointment(name) if name else None
        if name and previous is None:
            raise PermissionError("Appointment is outside permitted scope.")
        proposed = previous if previous is not None else booking
        if (proposed.clinic not in clinics
                or not store.links_in_clinic(proposed.clinic, proposed.patient,
                                             proposed.practitioner, proposed.service_unit)):
            raise PermissionError("Appointment is outside permitted scope.")

        if action == "book":
            if proposed.name is not None or proposed.status != "Scheduled":
                raise ValueError("New appointments must start scheduled.")
        else:
            if proposed.status not in {"Scheduled", "Open", "Confirmed"}:
                raise ValueError("Appointment state requires separate review.")
            if action in ("reschedule", "check-in") and store.has_dependencies(previous):
                raise ValueError("Linked appointments require separate review.")
            if action == "reschedule":
                proposed = replace(proposed, start=window[0], end=window[1])
            elif action == "check-in":
                if not store.can_check_in(proposed):
                    raise ValueError("Appointment is outside the check-in window.")
                proposed = replace(proposed, status="Checked In")
            else:
                if not isinstance(reason, str) or not reason.strip() or store.has_dependencies(previous):
                    raise ValueError("Cancellation requires a reason and an unlinked appointment.")
                proposed = replace(proposed, status="Cancelled")

        if action in {"book", "reschedule"}:
            if (proposed.start.utcoffset() is None or proposed.end.utcoffset() is None
                    or proposed.start >= proposed.end
                    or not store.slot_available(proposed, exclude=name)):
                raise ValueError("Appointment slot is unavailable.")
        return store.apply_native(actor, action, previous, proposed, reason=reason if action == "cancel" else None)
