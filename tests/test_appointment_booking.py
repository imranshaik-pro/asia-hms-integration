import importlib
import sys
from datetime import timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch


class NativeBookingTests(TestCase):
    def setUp(self):
        self.frappe = Mock()
        self.frappe.PermissionError = PermissionError
        self.frappe.DoesNotExistError = LookupError
        self.frappe.ValidationError = ValueError
        self.frappe.whitelist.return_value = lambda method: method
        self.frappe.local.site = "phase2b-123.test"
        self.frappe.conf = SimpleNamespace(
            db_host="127.0.0.1", get={
                "asia_contained_appointment_clinic": "clinic",
                "asia_disposable_appointment_booking": {"clinic": "clinic"},
            }.get,
        )
        with patch.dict(sys.modules, {
            "frappe": self.frappe, "frappe.utils": SimpleNamespace(
                get_datetime=Mock(), get_system_timezone=lambda: "UTC", now_datetime=Mock(),
            ),
        }):
            self.booking = importlib.import_module("asia_hms_integration.appointment_booking")

    def test_exact_disposable_source_required(self):
        policy = self.booking.BookingPolicy({"clinic": "clinic"})
        with patch.dict("os.environ", {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "123"}):
            self.assertTrue(policy.route_containment_verified())
            self.frappe.local.site = "phase2b-123-restore.test"
            self.assertFalse(policy.route_containment_verified())
            with self.assertRaises(PermissionError):
                self.booking.book_appointment("clinic", "patient", "doctor", "unit", "2026-12-10T09:00")

    def test_authorization_requires_live_role_and_company_grant(self):
        policy = self.booking.BookingPolicy({"clinic": "clinic"})
        for responses, expected in (
            ([1, "role", "grant"], ("clinic",)), ([1, None], ()), ([0], ()), ([1, "role", None], ()),
        ):
            self.frappe.db.get_value.side_effect = responses
            self.assertEqual(policy.receptionist_clinics("reception"), expected)
            self.assertTrue(self.frappe.db.get_value.call_args.kwargs["for_update"])

    def test_booking_projects_fixed_duration_and_rejects_offset_input(self):
        with patch.dict("os.environ", {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "123"}), patch.object(
            self.booking, "transition_appointment", side_effect=lambda _frappe, _policy, **args: args["booking"],
        ) as transition, patch.object(self.booking.BookingPolicy, "site_timezone", return_value=timezone.utc):
            with self.assertRaises(ValueError):
                self.booking.book_appointment("clinic", "patient", "doctor", "unit", "2026-12-10T09:00+00:00")
            transition.assert_not_called()
            result = self.booking.book_appointment("clinic", "patient", "doctor", "unit", "2026-12-10T09:00")
            self.assertEqual(result["end"], "2026-12-10T09:15:00+00:00")

    def test_change_routes_only_move_or_check_in(self):
        with patch.object(self.booking, "_policy") as policy, patch.object(
            self.booking, "_window", return_value=("start", "end"),
        ) as window, patch.object(self.booking, "_apply") as apply:
            self.booking.change_booking("clinic", "appointment", "reschedule", "tomorrow")
            apply.assert_called_once_with(policy.return_value, action="reschedule", name="appointment",
                                          window=("start", "end"))
            window.assert_called_once_with(policy.return_value, "tomorrow")
            apply.reset_mock()
            self.booking.change_booking("clinic", "appointment", "check-in")
            apply.assert_called_once_with(policy.return_value, action="check-in", name="appointment")
            apply.reset_mock()
            with self.assertRaises(PermissionError):
                self.booking.change_booking("clinic", "appointment", "cancel")
            with self.assertRaises(ValueError):
                self.booking.change_booking("clinic", "appointment", "check-in", "tomorrow")
            apply.assert_not_called()

    def test_capacity_conflict_has_a_distinct_native_denial(self):
        with patch.object(self.booking, "transition_appointment",
                          side_effect=self.booking.AppointmentCapacityConflict):
            with self.assertRaisesRegex(self.booking.AppointmentCapacityValidationError, "locked schedule capacity"):
                self.booking._apply(Mock(), action="book")

    def test_cancellation_requires_a_separate_policy_opt_in_and_coded_reason(self):
        with patch.object(self.booking, "_policy", return_value=SimpleNamespace(
            config={"allow_native_cancel": True},
        )), patch.object(self.booking, "_apply") as apply:
            with self.assertRaises(ValueError):
                self.booking.change_booking("clinic", "appointment", "cancel")
            apply.assert_not_called()
            self.booking.change_booking("clinic", "appointment", "cancel", reason="patient-request")
            apply.assert_called_once_with(
                self.booking._policy.return_value, action="cancel", name="appointment", reason="patient-request",
            )

    def test_native_cancellation_blocks_billing_and_requires_event_write_permission(self):
        policy = self.booking.BookingPolicy({"allow_native_cancel": True})
        self.frappe.session.user = "owner"
        appointment = Mock(doctype="Patient Appointment", owner="owner", docstatus=0,
                           event="calendar", practitioner="doctor")
        appointment.get.return_value = None
        event = self.frappe.get_doc.return_value
        event.check_permission.side_effect = PermissionError
        update_status = Mock()
        fee = "healthcare.healthcare.doctype.fee_validity.fee_validity"
        native = "healthcare.healthcare.doctype.patient_appointment.patient_appointment"
        with (
            patch.dict(sys.modules, {
                fee: SimpleNamespace(is_free_follow_up_enabled=Mock(return_value=False)),
                native: SimpleNamespace(update_status=update_status),
            }),
            patch.object(policy, "route_containment_verified", return_value=True),
            patch.object(policy, "_side_effects_disabled", return_value=True),
        ):
            self.frappe.db.get_value.side_effect = [0, None, None, "invoice"]
            with self.assertRaisesRegex(ValueError, "linked record"):
                policy.cancel_native(appointment)
            self.frappe.get_doc.assert_not_called()
            self.frappe.db.get_value.side_effect = [0, None, None, None, None]
            with self.assertRaises(PermissionError):
                policy.cancel_native(appointment)
            event.check_permission.assert_called_once_with("write")
            update_status.assert_not_called()
