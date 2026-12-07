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
            with self.assertRaisesRegex(ValueError, "overlaps the locked schedule capacity"):
                self.booking._apply(Mock(), action="book")
