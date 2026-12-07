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
        self.check_in = Mock()
        self.invoice = Mock()
        self.fee_validity = Mock()
        self.modules = {module: SimpleNamespace(update_status=self.upstream, check_in_appointment=self.check_in,
                                                invoice_appointment=self.invoice,
                                                update_fee_validity=self.fee_validity)}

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

    def test_legacy_check_in_delegates_only_after_current_write_authorization(self):
        with patch.dict(sys.modules, self.modules):
            self.api.guarded_check_in("appointment", practitioner="practitioner", service_unit="unit")
        self.current.check_permission.assert_called_once_with("write")
        self.assertEqual(self.frappe.get_doc.call_args_list[1].args, ("Company", "clinic"))
        self.assertEqual(self.frappe.get_doc.call_args_list[2].args, ("Patient Appointment", "appointment"))
        self.check_in.assert_called_once_with("appointment", practitioner="practitioner", service_unit="unit")

    def test_contained_and_revoked_check_in_never_reaches_native_writer(self):
        for contained in (True, False):
            with self.subTest(contained=contained):
                self.frappe.get_doc.side_effect = [self.old, Mock(), self.current]
                self.frappe.conf["asia_contained_appointment_clinic"] = "clinic" if contained else "other"
                self.current.check_permission.side_effect = None if contained else PermissionError()
                with patch.dict(sys.modules, self.modules), self.assertRaises(PermissionError):
                    self.api.guarded_check_in("appointment")
        self.check_in.assert_not_called()

    def test_current_permission_revocation_or_company_change_denies_write(self):
        for changed in (False, True):
            with self.subTest(company_change=changed):
                self.frappe.get_doc.side_effect = [self.old, Mock(), self.current]
                self.current.company = "other" if changed else "clinic"
                self.current.check_permission.side_effect = None if changed else PermissionError()
                with patch.dict(sys.modules, self.modules), self.assertRaises(PermissionError):
                    self.api.guarded_update_status("appointment", "Checked In")
        self.upstream.assert_not_called()

    def test_contained_clinic_denies_generic_insert_edit_rename_and_delete(self):
        self.frappe.conf["asia_contained_appointment_clinic"] = "clinic"
        self.frappe.flags = {}
        appointment = Mock(company="clinic")
        appointment.get_doc_before_save.return_value = None
        for method in ("before_insert", "before_validate", "before_submit", "before_cancel",
                       "before_update_after_submit", "before_rename", "on_trash"):
            with self.subTest(method=method), self.assertRaises(PermissionError):
                self.api.guard_appointment_document(appointment, method)

    def test_only_exact_guarded_document_can_write_and_never_move_clinics(self):
        self.frappe.conf["asia_contained_appointment_clinic"] = "clinic"
        appointment = Mock(company="clinic")
        appointment.get_doc_before_save.return_value = SimpleNamespace(company="clinic")
        self.frappe.flags = {self.api.WRITE_FLAG: appointment}
        self.api.guard_appointment_document(appointment, "before_validate")
        appointment.company = "other"
        with self.assertRaises(PermissionError):
            self.api.guard_appointment_document(appointment, "before_validate")

    def test_service_clears_document_boundary_on_native_failure(self):
        from asia_hms_integration.native_initial_release import AppointmentOperations

        old, document = object(), Mock()
        self.frappe.flags = {self.api.WRITE_FLAG: old}

        def native_write():
            self.assertIs(self.frappe.flags[self.api.WRITE_FLAG], document)
            raise ValueError("native fixture failure")

        with self.assertRaises(ValueError):
            AppointmentOperations(self.frappe, Mock())._write_appointment(document, native_write)
        self.assertIs(self.frappe.flags[self.api.WRITE_FLAG], old)

    def test_unconfigured_and_unrelated_clinics_keep_native_document_writes(self):
        appointment = Mock(company="other")
        self.api.guard_appointment_document(appointment, "before_validate")
        self.frappe.conf["asia_contained_appointment_clinic"] = "clinic"
        appointment.get_doc_before_save.return_value = SimpleNamespace(company="other")
        self.api.guard_appointment_document(appointment, "before_validate")

    def test_contained_clinic_blocks_invoice_and_untrusted_fee_validity_rpc(self):
        self.frappe.conf["asia_contained_appointment_clinic"] = "clinic"
        with patch.dict(sys.modules, self.modules):
            with self.assertRaises(PermissionError):
                self.api.guarded_invoice_appointment("appointment")
            with self.assertRaises(PermissionError):
                self.api.guarded_update_fee_validity({"company": "different-clinic"})
        self.invoice.assert_not_called()
        self.fee_validity.assert_not_called()
        self.current.check_permission.assert_called_once_with("write")

    def test_disabled_containment_preserves_native_billing_routes(self):
        with patch.dict(sys.modules, self.modules):
            self.api.guarded_invoice_appointment("appointment", 10, 20)
            self.api.guarded_update_fee_validity({"name": "appointment"})
        self.frappe.get_doc.assert_not_called()
        self.invoice.assert_called_once_with("appointment", discount_percentage=10, discount_amount=20)
        self.fee_validity.assert_called_once_with({"name": "appointment"})
