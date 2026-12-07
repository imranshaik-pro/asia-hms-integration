import importlib
from types import SimpleNamespace
import sys
from unittest import TestCase
from unittest.mock import Mock, patch


class AppointmentWriterGuardTests(TestCase):
    def setUp(self):
        self.frappe = Mock()
        self.frappe.whitelist.return_value = lambda f: f
        self.frappe.PermissionError = PermissionError
        self.frappe.session.user = "receptionist"
        self.frappe.conf = {}
        with patch.dict(sys.modules, {"frappe": self.frappe}):
            self.api = importlib.import_module("asia_hms_integration.appointment_writer_guard")
        self.old, self.current = Mock(company="clinic"), Mock(company="clinic")
        self.frappe.get_doc.side_effect = [self.old, Mock(), self.current]
        self.upstream = Mock()
        module = "healthcare.healthcare.doctype.patient_appointment.patient_appointment"
        self.modules = {module: SimpleNamespace(update_status=self.upstream)}

    def test_authorized_legacy_writer_locks_company_then_current_appointment(self):
        with patch.dict(sys.modules, self.modules):
            self.api.guarded_update_status("appointment", "Checked In")
        self.assertEqual(self.frappe.get_doc.call_args_list[1].args, ("Company", "clinic"))
        self.assertEqual(self.frappe.get_doc.call_args_list[2].args, ("Patient Appointment", "appointment"))
        self.assertTrue(self.frappe.get_doc.call_args_list[1].kwargs["for_update"])
        self.assertTrue(self.frappe.get_doc.call_args_list[2].kwargs["for_update"])
        self.old.check_permission.assert_called_once_with("write")
        self.current.check_permission.assert_called_once_with("write")
        self.upstream.assert_called_once_with("appointment", "Checked In")

    def test_guarded_clinic_cannot_use_legacy_write_or_cancellation(self):
        self.frappe.conf["asia_contained_appointment_clinic"] = "clinic"
        with patch.dict(sys.modules, self.modules), self.assertRaises(PermissionError):
            self.api.guarded_update_status("appointment", "Cancelled")
        self.upstream.assert_not_called()

    def test_current_permission_revocation_or_company_change_denies_write(self):
        for changed in (False, True):
            with self.subTest(company_change=changed):
                self.frappe.get_doc.side_effect = [self.old, Mock(), self.current]
                self.current.company = "other" if changed else "clinic"
                self.current.check_permission.side_effect = None if changed else PermissionError()
                with patch.dict(sys.modules, self.modules), self.assertRaises(PermissionError):
                    self.api.guarded_update_status("appointment", "Checked In")
        self.upstream.assert_not_called()
