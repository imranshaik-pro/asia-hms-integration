"""Capacity-one appointment booking for the isolated native acceptance site."""

import os
from dataclasses import asdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import get_datetime, get_system_timezone, now_datetime

from asia_hms_integration.native_initial_release import transition_appointment
from asia_hms_integration.scoped_appointment_workflow import Appointment


ROLE = "ASIA CI Appointment Receptionist"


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
        return unit.company == clinic and not unit.is_group and not unit.inpatient_occupancy

    @staticmethod
    def site_timezone():
        return ZoneInfo(get_system_timezone())

    def appointment_type(self, proposed):
        kind = frappe.get_doc("Appointment Type", self.config["appointment_type"], for_update=True)
        kind.check_permission("read")
        if kind.default_duration != 15:
            raise ValueError("Unsupported appointment duration.")
        return kind.name

    def slot_available(self, appointment, *, exclude):
        return appointment.start.replace(tzinfo=None) >= now_datetime() and not any(
            frappe.db.get_single_value("Healthcare Settings", name) for name in (
                "show_payment_popup", "send_appointment_confirmation", "send_appointment_reminder",
                "default_google_calendar",
            )
        )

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
        saved.add_comment("Info", "Scoped appointment booked.")


@frappe.whitelist(methods=["POST"])
def book_appointment(clinic, patient, practitioner, service_unit, start):
    config = frappe.conf.get("asia_disposable_appointment_booking")
    if not isinstance(config, dict) or config.get("clinic") != clinic:
        raise frappe.PermissionError("Scoped appointment booking is disabled.")
    policy = BookingPolicy(config)
    if not policy.route_containment_verified():
        raise frappe.PermissionError("Scoped appointment booking is disabled.")
    try:
        if any(type(value) is not str or not value or len(value) > 140
               for value in (clinic, patient, practitioner, service_unit, start)):
            raise ValueError
        local_start = datetime.fromisoformat(start)
        if local_start.tzinfo is not None or local_start.second or local_start.microsecond:
            raise ValueError
        local_start = local_start.replace(tzinfo=policy.site_timezone())
        booking = Appointment(clinic, patient, practitioner, service_unit, local_start,
                              local_start + timedelta(minutes=15))
        booked = transition_appointment(frappe, policy, action="book", booking=booking)
    except (PermissionError, frappe.DoesNotExistError):
        raise frappe.PermissionError("Appointment booking denied.") from None
    except ValueError:
        raise frappe.ValidationError("Appointment booking rejected.") from None
    result = asdict(booked)
    result["start"] = booked.start.isoformat()
    result["end"] = booked.end.isoformat()
    return result
