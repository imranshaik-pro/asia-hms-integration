"""Scoped appointment operations for the isolated native acceptance site."""

import os
from dataclasses import asdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import get_datetime, get_system_timezone, now_datetime

from asia_hms_integration.native_initial_release import (
    AppointmentCapacityConflict, PreparationRecovery, transition_appointment,
)
from asia_hms_integration.scoped_appointment_workflow import Appointment


ROLE = "ASIA CI Appointment Receptionist"


class AppointmentCapacityValidationError(frappe.ValidationError):
    """Stable native response for a conflict found under the schedule lock."""


class BookingPolicy:
    def __init__(self, config):
        self.config = config

    def route_containment_verified(self):
        run_id = os.environ.get("GITHUB_RUN_ID", "")
        return bool(
            self.config.get("clinic") and run_id.isdecimal()
            and os.environ.get("GITHUB_ACTIONS") == "true"
            and frappe.local.site == f"phase2b-{run_id}.test"
            and frappe.conf.db_host == "127.0.0.1"
            and frappe.conf.get("asia_contained_appointment_clinic") == self.config["clinic"]
        )

    def schedule_lock_company(self):
        return self.config["clinic"]

    def receptionist_clinics(self, actor):
        clinic = self.schedule_lock_company()
        if (
            frappe.db.get_value("User", actor, "enabled", for_update=True) == 1
            and frappe.db.get_value("Has Role", {
                "parent": actor, "parenttype": "User", "parentfield": "roles", "role": ROLE,
            }, "name", for_update=True)
            and self._grant(actor, "Company", clinic)
        ):
            return (clinic,)
        return ()

    @staticmethod
    def _grant(actor, doctype, name):
        return frappe.db.get_value("User Permission", {
            "user": actor, "allow": doctype, "for_value": name, "apply_to_all_doctypes": 1,
        }, "name", for_update=True)

    def links_in_clinic(self, clinic, patient, practitioner, service_unit):
        if (
            clinic != self.config["clinic"] or practitioner not in self.config.get("practitioners", [])
            or service_unit not in self.config.get("units", [])
            or not self._grant(frappe.session.user, "Patient", patient)
        ):
            return False
        for kind, name in (("Patient", patient), ("Healthcare Practitioner", practitioner),
                           ("Healthcare Service Unit", service_unit)):
            frappe.get_doc(kind, name, for_update=True).check_permission("read")
        unit = frappe.get_doc("Healthcare Service Unit", service_unit, for_update=True)
        unit_type = frappe.db.get_value(
            "Healthcare Service Unit Type", unit.service_unit_type,
            ["allow_appointments", "inpatient_occupancy", "overlap_appointments"],
            as_dict=True, for_update=True,
        )
        return bool(
            unit.company == clinic and not unit.is_group and not unit.inpatient_occupancy
            and unit_type and unit_type.allow_appointments and not unit_type.inpatient_occupancy
            and not unit_type.overlap_appointments
        )

    @staticmethod
    def site_timezone():
        return ZoneInfo(get_system_timezone())

    def appointment_type(self, proposed):
        kind = frappe.get_doc("Appointment Type", self.config["appointment_type"], for_update=True)
        kind.check_permission("read")
        if kind.default_duration != 15:
            raise ValueError("Unsupported appointment duration.")
        return kind.name

    @staticmethod
    def _side_effects_disabled():
        return not any(
            frappe.db.get_single_value("Healthcare Settings", name) for name in (
                "show_payment_popup", "send_appointment_confirmation", "send_appointment_reminder",
                "default_google_calendar", "enable_free_follow_ups",
            )
        )

    def slot_available(self, appointment, *, exclude):
        return appointment.start.replace(tzinfo=None) >= now_datetime() and self._side_effects_disabled()

    def can_check_in(self, appointment):
        current = now_datetime().replace(tzinfo=self.site_timezone())
        return (
            current.date() == appointment.start.date()
            and appointment.start - timedelta(minutes=15) <= current < appointment.end
            and self._side_effects_disabled()
        )

    def has_dependencies(self, document):
        if document.owner != frappe.session.user:
            raise PermissionError("Appointment transition denied.")
        return not self._side_effects_disabled()

    def cancel_native(self, appointment):
        from healthcare.healthcare.doctype.fee_validity.fee_validity import is_free_follow_up_enabled
        from healthcare.healthcare.doctype.patient_appointment.patient_appointment import update_status

        if (self.config.get("allow_native_cancel") is not True or not self.route_containment_verified()
                or appointment.owner != frappe.session.user or appointment.docstatus != 0
                or not appointment.event or appointment.get("inpatient_record")
                or appointment.get("therapy_plan") or appointment.get("add_video_conferencing")
                or not self._side_effects_disabled()
                or frappe.db.get_value("Healthcare Practitioner", appointment.practitioner,
                                       "enable_free_follow_ups", for_update=True)
                or is_free_follow_up_enabled(appointment.practitioner, appointment.doctype)):
            raise PermissionError("Appointment cancellation is unavailable.")

        references = {"reference_dt": appointment.doctype, "reference_dn": appointment.name}
        dependencies = [
            ("Fee Validity", references), ("Fee Validity Reference", references),
            ("Payment Request", {"reference_doctype": appointment.doctype, "reference_name": appointment.name}),
        ]
        if frappe.get_meta("Sales Invoice").has_field("appointment"):
            dependencies.append(("Sales Invoice", {"appointment": appointment.name}))
        for doctype, filters in dependencies:
            if frappe.db.get_value(doctype, filters, "name", for_update=True):
                raise ValueError("A linked record blocks appointment cancellation.")

        event = frappe.get_doc("Event", appointment.event, for_update=True)
        event.check_permission("write")
        if (event.owner != appointment.owner or event.status != "Open"
                or event.get("sync_with_google_calendar") or event.get("add_video_conferencing")
                or get_datetime(event.starts_on) != get_datetime(appointment.appointment_datetime)
                or get_datetime(event.ends_on) != get_datetime(appointment.appointment_end_datetime)):
            raise PermissionError("Calendar event is outside the cancellation scope.")
        update_status(appointment.name, "Cancelled")
        event.reload()
        if event.status != "Cancelled":
            raise ValueError("Native calendar cancellation did not persist.")

    @staticmethod
    def schedule_fields(proposed):
        return {"appointment_date": proposed.start.date(), "appointment_time": proposed.start.time(),
                "duration": 15}

    def project(self, document):
        zone = self.site_timezone()
        return Appointment(document.company, document.patient, document.practitioner, document.service_unit,
                           get_datetime(document.appointment_datetime).replace(tzinfo=zone),
                           get_datetime(document.appointment_end_datetime).replace(tzinfo=zone),
                           document.status, document.name)

    @staticmethod
    def audit(actor, action, appointment):
        saved = frappe.get_doc("Patient Appointment", appointment.name, for_update=True)
        if saved.owner != actor or saved.docstatus != 0:
            raise ValueError("Appointment audit ownership does not match.")
        comments = {
            "book": "Scoped appointment booked.",
            "reschedule": "Scoped appointment rescheduled.",
            "check-in": "Scoped appointment checked in.",
            "cancel": "Scoped appointment cancelled at the patient's request.",
        }
        saved.add_comment("Info", comments[action])


def _policy(clinic):
    config = frappe.conf.get("asia_disposable_appointment_booking")
    if not isinstance(config, dict) or config.get("clinic") != clinic:
        raise frappe.PermissionError("Scoped appointment booking is disabled.")
    policy = BookingPolicy(config)
    if not policy.route_containment_verified():
        raise frappe.PermissionError("Scoped appointment booking is disabled.")
    return policy


def _text(value):
    return type(value) is str and bool(value.strip()) and len(value) <= 140


def _window(policy, start):
    if not _text(start):
        raise frappe.ValidationError("Appointment time is required.")
    try:
        local_start = datetime.fromisoformat(start)
    except ValueError:
        raise frappe.ValidationError("Appointment time is invalid.") from None
    if local_start.tzinfo is not None or local_start.second or local_start.microsecond:
        raise frappe.ValidationError("Appointment time is invalid.")
    local_start = local_start.replace(tzinfo=policy.site_timezone())
    return local_start, local_start + timedelta(minutes=15)


def _apply(policy, **request):
    try:
        method = "book_appointment" if request["action"] == "book" else "change_booking"
        recovery = PreparationRecovery(frappe, f"{__name__}.{method}", conflict_codes=(1020, 1213))
        booked = recovery.run(lambda: transition_appointment(frappe, policy, recovery=recovery, **request))
    except (PermissionError, frappe.DoesNotExistError):
        raise frappe.PermissionError("Appointment booking denied.") from None
    except AppointmentCapacityConflict:
        raise AppointmentCapacityValidationError("Appointment overlaps the locked schedule capacity.") from None
    except ValueError:
        raise frappe.ValidationError("Appointment booking rejected.") from None
    result = asdict(booked)
    result["start"] = booked.start.isoformat()
    result["end"] = booked.end.isoformat()
    return result



@frappe.whitelist(methods=["POST"])
def book_appointment(clinic, patient, practitioner, service_unit, start):
    policy = _policy(clinic)
    if not all(_text(value) for value in (clinic, patient, practitioner, service_unit)):
        raise frappe.ValidationError("Appointment booking rejected.")
    window = _window(policy, start)
    booking = Appointment(clinic, patient, practitioner, service_unit, *window)
    return _apply(policy, action="book", booking=booking)


@frappe.whitelist(methods=["POST"])
def change_booking(clinic, appointment, action, start=None, reason=None):
    policy = _policy(clinic)
    if not _text(appointment) or action not in ("reschedule", "check-in", "cancel"):
        raise frappe.PermissionError("Appointment action is unavailable.")
    if action == "cancel":
        if policy.config.get("allow_native_cancel") is not True:
            raise frappe.PermissionError("Appointment cancellation is unavailable.")
        if start is not None or reason != "patient-request":
            raise frappe.ValidationError("Appointment cancellation requires the approved reason.")
        return _apply(policy, action=action, name=appointment, reason=reason)
    if reason is not None:
        raise frappe.ValidationError("This transition does not accept a cancellation reason.")
    if action == "reschedule":
        return _apply(policy, action=action, name=appointment, window=_window(policy, start))
    if start is not None:
        raise frappe.ValidationError("Check-in cannot move an appointment.")
    return _apply(policy, action=action, name=appointment)
