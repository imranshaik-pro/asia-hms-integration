"""Native capacity-one booking probe for the disposable source site."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from threading import Barrier, Lock
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.app import application
from frappe.core.doctype.data_import.importer import Importer
from frappe.installer import update_site_config
from frappe.permissions import add_permission, update_permission_property
from frappe.utils import getdate, nowdate
from werkzeug.test import Client

from asia_hms_integration.appointment_booking import ROLE, BookingPolicy
from asia_hms_integration.native_initial_release import AppointmentOperations, PreparationRecovery


def run(site, fixtures, connection, insert, actor, rpc, message, inventory, run_independent_cases):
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
        unit_type = insert("Healthcare Service Unit Type", service_unit_type="ASIA CI Booking Room",
                           allow_appointments=1, inpatient_occupancy=0, overlap_appointments=0)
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
        update_permission_property(appointment, ROLE, 0, "write", value=1)
        add_permission("Event", ROLE, ptype="read")
        update_permission_property("Event", ROLE, 0, "write", value=1)
        update_permission_property("Event", ROLE, 0, "if_owner", value=1)
        users, credentials = zip(*(actor(f"capacity-receptionist-{i}", ROLE) for i in range(2)), strict=True)
        _, outsider = actor("capacity-outsider")
        for user in users:
            for doctype, names in (("Company", [clinic]), ("Patient", patients),
                                   ("Healthcare Practitioner", practitioner), (unit_kind, units)):
                for name in names:
                    insert("User Permission", user=user, allow=doctype, for_value=name, apply_to_all_doctypes=1)
        date = getdate(nowdate()) + timedelta(days=1)
        for provider in practitioner:
            insert("Practitioner Availability", scope_type="Healthcare Practitioner", scope=provider,
                   type="Available", start_date=date, end_date=date, start_time="08:00:00",
                   end_time="17:00:00", service_unit=units[0]).submit()
        insert("Practitioner Availability", scope_type="Healthcare Practitioner", scope=practitioner[0],
               type="Unavailable", start_date=date, end_date=date, start_time="14:00:00",
               end_time="15:00:00", reason="Break").submit()
        frappe.db.commit()
        print("Stage A appointment checkpoint: native fixture setup committed.", flush=True)
        update_site_config("asia_contained_appointment_clinic", clinic)
        booking_config = {
            "clinic": clinic, "practitioners": practitioner, "units": units, "appointment_type": kind.name,
        }
        update_site_config("asia_disposable_appointment_booking", booking_config)

    def book(patient, provider, unit, time="09:00", token=None, company=clinic):
        return rpc(site, "asia_hms_integration.appointment_booking.book_appointment", token or credentials[0],
                   clinic=company, patient=patient, practitioner=provider, service_unit=unit,
                   start=f"{date}T{time}")

    def snapshot():
        with connection(site):
            tables = ("Patient Appointment", "Event", "Comment", "Patient Encounter",
                      "Sales Invoice", "Sales Invoice Item", "GL Entry", "Payment Ledger Entry", "ASIA Rx Handoff")
            return tuple(frappe.db.count(table) for table in tables), inventory()

    def denial(result, status, error):
        assert (result[0], result[1].get("exc_type")) == (status, error)

    def capacity_denial(result):
        denial(result, 417, "AppointmentCapacityValidationError")

    apt01 = {}

    def unavailable_slot():
        before = snapshot()
        response = book(patients[0], practitioner[0], units[0], "14:15")
        denial(response, 417, "ValidationError")
        assert "Practitioner Availability" in response[1].get("_server_messages", "")
        assert snapshot() == before
        apt01["unavailableBooking"] = {"allowed": False, "persistedChanges": 0, "httpStatus": response[0]}
        print("Stage A appointment checkpoint: native unavailable-slot rejection rolled back.", flush=True)
    def contention():
        before = snapshot()
        barrier = Barrier(2, timeout=15)

        session_ids = set()
        mutex = Lock()
        native_lock = AppointmentOperations.lock_schedule

        def record_lock(operations):
            native_lock(operations)
            connection_id = frappe.db.sql("SELECT CONNECTION_ID()")[0][0]
            with mutex:
                session_ids.add(connection_id)

        def compete(i):
            barrier.wait()
            return book(patients[i], practitioner[0], units[0], "08:00", token=credentials[i])

        native_exception = frappe.app.handle_exception

        def report_contention(error):
            if isinstance(error, frappe.QueryDeadlockError):
                cause = error.__cause__
                code = cause.args[0] if cause is not None and cause.args else None
                allowed = {1020, 1205, 1213}
                print(f"Stage A appointment deadlock code: {code if code in allowed else 'unknown'}", flush=True)
            return native_exception(error)

        native_read = AppointmentOperations.current_read
        native_replay = PreparationRecovery.run

        @contextmanager
        def report_current_read(operations):
            with native_read(operations):
                try:
                    yield
                except frappe.QueryDeadlockError as error:
                    cause = error.__cause__
                    code = cause.args[0] if cause is not None and cause.args else None
                    recovery = operations.recovery
                    zero_writes = frappe.db.transaction_writes == 0
                    eligible = bool(recovery and recovery.enabled and recovery.can_rollback()
                                    and code in recovery.conflict_codes)
                    print("Stage A appointment current-read conflict: "
                          f"code={code if code in {1020, 1205, 1213} else 'unknown'}, "
                          f"zero_writes={zero_writes}, eligible={eligible}", flush=True)
                    raise

        def report_replay(recovery, attempt):
            attempts = 0

            def run_attempt():
                nonlocal attempts
                attempts += 1
                try:
                    return attempt()
                finally:
                    if attempts == 2:
                        print("Stage A appointment fresh replay reached its outcome after full rollback.", flush=True)

            return native_replay(recovery, run_attempt)

        with (
            patch.object(AppointmentOperations, "lock_schedule", record_lock),
            patch.object(AppointmentOperations, "current_read", report_current_read),
            patch.object(PreparationRecovery, "run", report_replay),
            patch.object(frappe.app, "handle_exception", report_contention),
        ):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(compete, (0, 1)))
        for response in results:
            kind_name = response[1].get("exc_type")
            allowed = {"PermissionError", "ValidationError", "OverlapError", "MandatoryError",
                       "MaximumCapacityError", "OperationalError", "QueryDeadlockError",
                       "AppointmentCapacityValidationError"}
            print(f"Stage A appointment contention response: HTTP {response[0]}, "
                  f"exception={kind_name if kind_name in allowed else 'unreported'}", flush=True)
        print(f"Stage A booking checkpoint: {len(session_ids)} MariaDB sessions passed the schedule lock.", flush=True)
        assert len(session_ids) == 2
        assert sorted(response[0] for response in results) == [200, 417]
        winner = next(i for i, response in enumerate(results) if response[0] == 200)
        capacity_denial(results[1 - winner])
        result = message(results[winner], "native capacity-one booking")
        user, auth = users[winner], credentials[winner]
        with connection(site):
            saved = frappe.get_doc(appointment, result["name"])
            assert (saved.owner, saved.company, saved.patient, saved.practitioner, saved.service_unit,
                    saved.duration) == (user, clinic, patients[winner], practitioner[0], units[0], 15)
            assert (saved.appointment_date, saved.docstatus, saved.status) == (date, 0, "Scheduled")
            assert frappe.db.exists("Event", saved.event)
        after = snapshot()
        assert after[0] == tuple(count + (i < 3) for i, count in enumerate(before[0]))
        assert after[1] == before[1]
        capacity_denial(book(patients[winner], practitioner[1], units[1], "08:05"))
        capacity_denial(book(patients[1 - winner], practitioner[0], units[1], "08:05"))
        capacity_denial(book(patients[1 - winner], practitioner[1], units[0], "08:05"))
        assert snapshot() == after
        print("Stage A native case APT-02-v1: " + json.dumps({
            "capacity": 1, "independentSessions": len(session_ids),
            "completedTransactions": len(results), "committedBookings": after[0][0] - before[0][0],
            "availableSpotsAfter": 1 - (after[0][0] - before[0][0]),
            "calendarEvents": after[0][1] - before[0][1], "capacityRejected": True,
            "outcomes": sorted(response[0] for response in results),
            "patientOverlapRejected": True, "practitionerOverlapRejected": True,
            "serviceUnitOverlapRejected": True, "downstreamUnchanged": True,
        }, sort_keys=True), flush=True)

    def lifecycle():
        before = snapshot()
        winner = 0
        user, auth = users[winner], credentials[winner]
        result = message(book(patients[winner], practitioner[0], units[0], token=auth),
                         "independent lifecycle booking")
        with connection(site):
            persisted = frappe.get_doc(appointment, result["name"])
            assert (persisted.owner, persisted.duration, persisted.docstatus) == (user, 15, 0)
            assert frappe.db.exists("Event", persisted.event)
        after = snapshot()
        assert after[0] == tuple(count + (i < 3) for i, count in enumerate(before[0]))
        assert after[1] == before[1]
        denial(book(patients[0], practitioner[0], units[0], token=outsider), 403, "PermissionError")
        denial(book(patients[0], practitioner[0], units[0], company=fixtures.pharmacy), 403, "PermissionError")
        denial(rpc(site, "frappe.client.insert", auth, doc={
            "doctype": appointment, "company": clinic, "patient": patients[0],
            "practitioner": practitioner[0], "appointment_for": "Practitioner", "service_unit": units[0],
            "appointment_type": kind.name, "appointment_date": str(date), "appointment_time": "10:00:00",
        }), 403, "PermissionError")
        native_audit = BookingPolicy.audit

        booking_injected = False

        def fail_after_audit(*args):
            nonlocal booking_injected
            native_audit(*args)
            booking_injected = True
            raise frappe.ValidationError("Synthetic appointment rollback probe.")

        with patch.object(BookingPolicy, "audit", staticmethod(fail_after_audit)):
            denial(book(patients[0], practitioner[0], units[1], "10:00"), 417, "ValidationError")
        assert booking_injected and snapshot() == after
        apt01["validBooking"] = {
            "allowed": True, "persistedChanges": after[0][0] - before[0][0],
            "calendarEvents": after[0][1] - before[0][1], "durationMinutes": int(persisted.duration),
            "nativeAuthorization": True, "downstreamUnchanged": True,
        }

        def change(action, start=None, *, name=result["name"], token=auth):
            args = {"clinic": clinic, "appointment": name, "action": action}
            if start is not None:
                args["start"] = f"{date}T{start}"
            return rpc(site, "asia_hms_integration.appointment_booking.change_booking", token, **args)

        def saved_state():
            with connection(site):
                current = frappe.get_doc(appointment, result["name"])
                return current.as_dict(), frappe.get_doc("Event", current.event).as_dict()

        prior = saved_state()
        legacy = "healthcare.healthcare.doctype.patient_appointment.patient_appointment."
        denial(rpc(site, legacy + "invoice_appointment", auth, appointment_name=result["name"]),
               403, "PermissionError")
        denial(rpc(site, legacy + "update_fee_validity", auth,
                   appointment={"doctype": appointment, "name": result["name"]}), 403, "PermissionError")
        assert snapshot() == after and saved_state() == prior
        denial(change("reschedule", "10:00", token=credentials[1 - winner]), 403, "PermissionError")
        denial(change("cancel"), 403, "PermissionError")
        denial(change("check-in", token=credentials[1 - winner]), 403, "PermissionError")
        assert saved_state() == prior

        injected = False

        def fail_after_reschedule(*args):
            nonlocal injected
            native_audit(*args)
            injected = True
            raise frappe.ValidationError("Synthetic appointment reschedule rollback.")

        with patch.object(BookingPolicy, "audit", staticmethod(fail_after_reschedule)):
            denial(change("reschedule", "10:00"), 417, "ValidationError")
        assert injected and saved_state() == prior and snapshot() == after

        moved = message(change("reschedule", "10:00"), "atomic appointment reschedule")
        assert moved["name"] == result["name"] and moved["start"].startswith(f"{date}T10:00:")
        with connection(site):
            persisted = frappe.get_doc(appointment, result["name"])
            assert str(persisted.appointment_datetime).startswith(f"{date} 10:00:")
            assert str(persisted.appointment_end_datetime).startswith(f"{date} 10:15:")
            event = frappe.get_doc("Event", persisted.event)
            assert str(event.starts_on).startswith(f"{date} 10:00:")

        replacement = message(book(patients[winner], practitioner[0], units[0], token=auth),
                              "reuse released appointment slot")
        assert replacement["name"] != result["name"]
        capacity_denial(book(patients[winner], practitioner[0], units[0], "10:05"))
        capacity_denial(change("reschedule", "09:05"))
        assert snapshot()[0][-1] == before[0][-1], "Appointment changes must not create a pre-encounter handoff"

        with connection(site):
            insert("Patient Encounter", patient=patients[winner], practitioner=practitioner[0],
                   company=clinic, appointment=replacement["name"], appointment_type=kind.name)
            frappe.db.commit()
        linked = snapshot()
        denial(change("reschedule", "11:00", name=replacement["name"]), 417, "ValidationError")
        assert snapshot() == linked

        with patch("asia_hms_integration.appointment_booking.now_datetime",
                   return_value=datetime.combine(date, datetime.min.time()).replace(hour=10)):
            checked = message(change("check-in"), "native appointment check-in")
        assert checked["status"] == "Checked In"
        assert saved_state()[0]["status"] == "Checked In"
        final = snapshot()
        assert final[0][3:] == linked[0][3:] and final[1] == before[1]

        with connection(site):
            account = frappe.get_doc("User", user)
            account.set("roles", [row for row in account.roles if row.role != ROLE])
            account.save()
            frappe.db.commit()
        revoked = snapshot()
        denial(book(patients[0], practitioner[0], units[1], "10:00", token=auth), 403, "PermissionError")
        denial(change("reschedule", "12:00", name=replacement["name"]), 403, "PermissionError")
        assert snapshot() == revoked
        print("PASS partial APT-03: native reschedule, check-in and rollback.", flush=True)

    def writer_containment():
        before = snapshot()
        values = {
            "company": clinic, "patient": patients[1], "practitioner": practitioner[1],
            "appointment_for": "Practitioner", "service_unit": units[0],
            "appointment_type": kind.name, "appointment_date": str(date), "appointment_time": "13:00:00",
        }
        token = credentials[1]
        response = Client(application).post(
            "/api/resource/Patient%20Appointment", base_url=f"http://{site}",
            headers={"Authorization": token, "Accept": "application/json"}, json=values,
        )
        denial((response.status_code, response.get_json(silent=True) or {}), 403, "PermissionError")
        desk_document = {"doctype": appointment, "name": "new-patient-appointment-probe",
                         "__islocal": 1, **values}
        denial(rpc(site, "frappe.desk.form.save.savedocs", token,
                   doc=json.dumps(desk_document), action="Save"), 403, "PermissionError")

        def expect_hook_denial(attempt):
            try:
                attempt()
            except frappe.PermissionError as error:
                assert str(error) == "Use the clinic-scoped appointment operation."
            else:
                raise AssertionError("Appointment writer escaped the contained clinic guard.")

        with connection(site):
            importer_context = SimpleNamespace(
                doctype=appointment, _uses_tree_aliases=False, data_import=frappe.new_doc("Data Import"),
            )
            frappe.set_user(users[1])
            try:
                assert frappe.has_permission(appointment, "create")
                expect_hook_denial(lambda: Importer.insert_record(importer_context, frappe._dict(values)))
            finally:
                frappe.set_user("Administrator")
                frappe.db.rollback()
            try:
                expect_hook_denial(lambda: insert(appointment, **values))
            finally:
                frappe.db.rollback()
        assert snapshot() == before
        print("PASS partial APT-03: REST, Desk, importer and internal ORM creation denied.", flush=True)

    def cancellation():
        auth = credentials[1]
        with connection(site):
            update_site_config("asia_disposable_appointment_booking", {**booking_config, "allow_native_cancel": True})
        try:
            booked = message(book(patients[1], practitioner[1], units[0], "11:00", token=auth),
                             "independent eligible cancellation booking")

            def cancel(booking=booked["name"], token=auth, reason="patient-request"):
                return rpc(site, "asia_hms_integration.appointment_booking.change_booking", token,
                           clinic=clinic, appointment=booking, action="cancel", reason=reason)

            def cancelled_state():
                with connection(site):
                    doc = frappe.get_doc(appointment, booked["name"])
                    calendar = frappe.get_doc("Event", doc.event)
                    return doc.as_dict(), calendar.as_dict()

            before = snapshot()
            before_documents = cancelled_state()
            denial(cancel(token=outsider), 403, "PermissionError")
            denial(cancel(reason="unsupported"), 417, "ValidationError")
            assert snapshot() == before and cancelled_state() == before_documents
            native_audit = BookingPolicy.audit
            injected = False

            def fail_after_cancel(actor, action, observed):
                nonlocal injected
                native_audit(actor, action, observed)
                injected = True
                raise frappe.ValidationError("Synthetic appointment cancellation rollback.")

            with patch.object(BookingPolicy, "audit", staticmethod(fail_after_cancel)):
                denial(cancel(), 417, "ValidationError")
            assert injected and snapshot() == before and cancelled_state() == before_documents
            # A rolled-back cancellation must leave the slot occupied.
            capacity_denial(book(patients[1], practitioner[1], units[0], "11:00", token=auth))
            assert snapshot() == before and cancelled_state() == before_documents

            result = message(cancel(), "native eligible appointment cancellation")
            assert result["name"] == booked["name"] and result["status"] == "Cancelled"
            saved, calendar = cancelled_state()
            assert saved["status"] == calendar["status"] == "Cancelled"
            new = snapshot()
            assert new[0] == tuple(value + (i == 2) for i, value in enumerate(before[0]))
            assert new[1] == before[1]

            linked = message(book(patients[1], practitioner[1], units[0], "11:00", token=auth),
                             "reuse cancelled appointment slot")
            assert linked["name"] != booked["name"]
            with connection(site):
                insert("Patient Encounter", patient=patients[1], practitioner=practitioner[1],
                       company=clinic, appointment=linked["name"], appointment_type=kind.name)
                frappe.db.commit()
            def linked_documents():
                with connection(site):
                    original = frappe.get_doc(appointment, linked["name"])
                    return original.as_dict(), frappe.get_doc("Event", original.event).as_dict()

            linked_before = snapshot()
            linked_before_documents = linked_documents()
            denial(cancel(booking=linked["name"]), 417, "ValidationError")
            assert linked_documents() == linked_before_documents
            assert snapshot() == linked_before
            with connection(site):
                user = frappe.get_doc("User", users[1])
                user.set("roles", [row for row in user.roles if row.role != ROLE])
                user.save()
                frappe.db.commit()
            revoked = snapshot()
            denial(cancel(booking=linked["name"]), 403, "PermissionError")
            assert snapshot() == revoked
            print("PASS partial APT-03: disposable native cancellation, linked-record denial and revocation.", flush=True)
        finally:
            with connection(site):
                update_site_config("asia_disposable_appointment_booking", booking_config)

    try:
        run_independent_cases((
            ("APT-01 unavailable slot", unavailable_slot),
            ("APT-02 contention", contention),
            ("APT-01/03 lifecycle", lifecycle),
            ("APT-03 writer containment", writer_containment),
            ("APT-03 eligible cancellation", cancellation),
        ))
    finally:
        if set(apt01) == {"validBooking", "unavailableBooking"}:
            print("Stage A native case APT-01-v1: " + json.dumps(apt01, sort_keys=True), flush=True)
        with connection(site):
            update_site_config("asia_disposable_appointment_booking", None)
            update_site_config("asia_contained_appointment_clinic", None)
