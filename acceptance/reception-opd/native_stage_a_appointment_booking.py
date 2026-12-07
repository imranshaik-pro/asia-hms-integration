"""Native capacity-one booking probe for the disposable source site."""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

import frappe
from frappe.installer import update_site_config
from frappe.permissions import add_permission, update_permission_property
from frappe.utils import getdate, nowdate

from asia_hms_integration.appointment_booking import ROLE, BookingPolicy


def run(site, fixtures, connection, insert, actor, rpc, message, inventory):
    clinic = fixtures.clinic
    unit_kind = "Healthcare Service Unit"
    appointment = "Patient Appointment"
    with connection(site):
        run_id = os.environ.get("GITHUB_RUN_ID", "")
        assert (os.environ.get("GITHUB_ACTIONS") == "true" and run_id.isdecimal()
                and site == f"phase2b-{run_id}.test" and frappe.conf.db_host == "127.0.0.1")
        assert not frappe.conf.get("asia_contained_appointment_clinic")
        assert not frappe.conf.get("asia_disposable_appointment_booking")
        practitioner = [insert("Healthcare Practitioner", first_name=f"ASIA CI Booking Practitioner {i}").name
                        for i in range(2)]
        sex = frappe.db.get_value("Gender", {}, "name")
        patients = [insert("Patient", first_name=f"ASIA CI Booking Patient {i}", sex=sex).name
                    for i in range(2)]
        unit_type = insert("Healthcare Service Unit Type", service_unit_type="ASIA CI Booking Room")
        root = frappe.db.get_value(unit_kind, {"is_group": 1, "parent_healthcare_service_unit": ["is", "not set"]})
        if not root:
            root = insert(unit_kind, healthcare_service_unit_name="ASIA CI Booking Units",
                          company=clinic, is_group=1).name
        units = [insert(unit_kind, healthcare_service_unit_name=f"ASIA CI Booking Room {i}",
                        company=clinic, parent_healthcare_service_unit=root,
                        service_unit_type=unit_type.name).name for i in range(2)]
        kind = insert("Appointment Type", appointment_type="ASIA CI Capacity One", default_duration=15)
        insert("Role", role_name=ROLE)
        for doctype in ("Company", "Patient", "Healthcare Practitioner", unit_kind, "Appointment Type", appointment):
            add_permission(doctype, ROLE, ptype="read")
        update_permission_property(appointment, ROLE, 0, "create", value=1)
        user, auth = actor("capacity-receptionist", ROLE)
        _, outsider = actor("capacity-outsider")
        for doctype, names in (("Company", [clinic]), ("Patient", patients),
                               ("Healthcare Practitioner", practitioner), (unit_kind, units)):
            for name in names:
                insert("User Permission", user=user, allow=doctype, for_value=name, apply_to_all_doctypes=1)
        date = getdate(nowdate()) + timedelta(days=1)
        frappe.db.commit()
        update_site_config("asia_contained_appointment_clinic", clinic)
        update_site_config("asia_disposable_appointment_booking", {
            "clinic": clinic, "practitioners": practitioner, "units": units, "appointment_type": kind.name,
        })

    def book(patient, provider, unit, time="09:00", credentials=auth, company=clinic):
        return rpc(site, "asia_hms_integration.appointment_booking.book_appointment", credentials,
                   clinic=company, patient=patient, practitioner=provider, service_unit=unit,
                   start=f"{date}T{time}")

    def snapshot():
        with connection(site):
            tables = ("Patient Appointment", "Event", "Comment", "Patient Encounter",
                      "Sales Invoice", "Sales Invoice Item", "GL Entry", "Payment Ledger Entry")
            return tuple(frappe.db.count(table) for table in tables), inventory()

    def denial(result, status, error):
        assert (result[0], result[1].get("exc_type")) == (status, error)

    try:
        before = snapshot()
        barrier = Barrier(2, timeout=15)

        def compete(i):
            barrier.wait()
            return book(patients[i], practitioner[i], units[0])

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete, (0, 1)))
        assert sorted(response[0] for response in results) == [200, 417]
        winner = next(i for i, response in enumerate(results) if response[0] == 200)
        denial(results[1 - winner], 417, "ValidationError")
        result = message(results[winner], "native capacity-one booking")
        with connection(site):
            saved = frappe.get_doc(appointment, result["name"])
            assert (saved.owner, saved.company, saved.patient, saved.practitioner, saved.service_unit,
                    saved.duration) == (user, clinic, patients[winner], practitioner[winner], units[0], 15)
            assert (saved.appointment_date, saved.docstatus, saved.status) == (date, 0, "Scheduled")
            assert frappe.db.exists("Event", saved.event)
        after = snapshot()
        assert after[0] == tuple(count + (i < 3) for i, count in enumerate(before[0]))
        assert after[1] == before[1]
        denial(book(patients[winner], practitioner[1 - winner], units[1], "09:05"), 417, "ValidationError")
        denial(book(patients[1 - winner], practitioner[winner], units[1], "09:05"), 417, "ValidationError")
        denial(book(patients[0], practitioner[0], units[0], credentials=outsider), 403, "PermissionError")
        denial(book(patients[0], practitioner[0], units[0], company=fixtures.pharmacy), 403, "PermissionError")
        denial(rpc(site, "frappe.client.insert", auth, doc={
            "doctype": appointment, "company": clinic, "patient": patients[0],
            "practitioner": practitioner[0], "appointment_for": "Practitioner", "service_unit": units[0],
            "appointment_type": kind.name, "appointment_date": str(date), "appointment_time": "10:00:00",
        }), 403, "PermissionError")
        native_audit = BookingPolicy.audit

        def fail_after_audit(*args):
            native_audit(*args)
            raise frappe.ValidationError("Synthetic appointment rollback probe.")

        with patch.object(BookingPolicy, "audit", staticmethod(fail_after_audit)):
            denial(book(patients[0], practitioner[0], units[1], "10:00"), 417, "ValidationError")
        assert snapshot() == after
        with connection(site):
            account = frappe.get_doc("User", user)
            account.set("roles", [row for row in account.roles if row.role != ROLE])
            account.save()
            frappe.db.commit()
        revoked = snapshot()
        denial(book(patients[0], practitioner[0], units[1], "10:00"), 403, "PermissionError")
        assert snapshot() == revoked
        print("PASS partial APT-01/02 native booking, capacity contention and rollback.", flush=True)
    finally:
        with connection(site):
            update_site_config("asia_disposable_appointment_booking", None)
            update_site_config("asia_contained_appointment_clinic", None)
