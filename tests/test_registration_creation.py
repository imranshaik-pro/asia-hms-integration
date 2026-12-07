from datetime import date
import importlib
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import sys


class RegistrationCreationTests(TestCase):
    def setUp(self):
        self.frappe = Mock()
        self.frappe.whitelist.return_value = lambda function: function
        self.frappe.PermissionError, self.frappe.ValidationError = PermissionError, ValueError
        self.frappe.DoesNotExistError = LookupError
        self.frappe.flags = {}
        self.frappe.conf = {"asia_registration_preparation": {"clinic": "clinic", "signing_key": "11" * 32}}
        self.frappe.session.user = "registrar"
        with patch.dict(sys.modules, {
            "frappe": self.frappe, "frappe.utils": SimpleNamespace(now_datetime=lambda: "now"),
        }):
            self.api = importlib.import_module("asia_hms_integration.registration_creation")
        self.company, self.patient, self.member = Mock(), Mock(name="patient"), Mock()
        self.patient.name = "HLC-PAT-00002"
        self.frappe.get_doc.side_effect = [self.company, self.member]
        self.frappe.new_doc.return_value = self.patient
        self.frappe.get_doc_hooks.return_value = {"Patient": {
            method: [self.api.GUARD] for method in ("before_insert", "validate", "before_rename", "on_trash")
        }}
        self.frappe.db.sql.return_value = [("patient_name_by", "Naming Series")]
        self.frappe.db.get_values.return_value = [("old", "Existing", date(1990, 1, 1), "+15555550100")]
        self.args = ("clinic", "a" * 32, "Distinct", "2000-01-01", "+15555550199", "Other")
        self.pilot = patch.object(self.api, "pilot_enabled", return_value=True)
        self.scope = patch.object(self.api, "RegistrationScope")
        self.current = patch.object(self.api, "_current", return_value=None)
        self.record = patch.object(self.api, "_insert")
        self.pilot.start()
        self.actor_scope = self.scope.start().return_value
        self.actor_scope._roster.return_value = {"old"}
        self.receipt = self.current.start()
        self.write_receipt = self.record.start()
        self.addCleanup(self.pilot.stop)
        self.addCleanup(self.scope.stop)
        self.addCleanup(self.current.stop)
        self.addCleanup(self.record.stop)

    def test_creates_native_id_and_enrols_with_actor_receipt(self):
        self.assertEqual(self.api.create_distinct_patient(*self.args), {"patient_id": self.patient.name})
        self.frappe.get_doc.assert_any_call("Company", "clinic", for_update=True)
        self.frappe.db.get_values.assert_called_once_with(
            "Patient", {}, ["name", "patient_name", "dob", "mobile"], for_update=True, order_by="name",
        )
        self.patient.insert.assert_called_once_with()
        self.member.insert.assert_called_once_with()
        fields = self.write_receipt.call_args.args[1]
        self.assertEqual((fields["actor"], fields["clinic"], fields["patient"]),
                         ("registrar", "clinic", self.patient.name))
        self.assertNotIn(self.args[4], str(fields))

    def test_replay_does_not_write_and_revocation_denies_replay(self):
        self.api.create_distinct_patient(*self.args)
        fields = self.write_receipt.call_args.args[1]
        self.frappe.get_doc.side_effect = [self.company]
        self.receipt.return_value = SimpleNamespace(owner="registrar", **fields)
        self.actor_scope._roster.return_value = {self.patient.name}
        self.assertEqual(self.api.create_distinct_patient(*self.args), {"patient_id": self.patient.name})
        self.frappe.db.get_value.return_value = None
        with self.assertRaises(PermissionError):
            self.api.create_distinct_patient(*self.args)
        self.patient.insert.assert_called_once_with()
        self.write_receipt.assert_called_once()

    def test_incomplete_roster_duplicate_and_side_effects_fail_before_write(self):
        with self.subTest("incomplete census"):
            self.actor_scope._roster.return_value = {"unmatched"}
            with self.assertRaises(PermissionError):
                self.api.create_distinct_patient(*self.args)
        self.actor_scope._roster.return_value = {"old"}
        self.frappe.get_doc.side_effect = [self.company]
        with self.subTest("possible duplicate"):
            self.frappe.db.get_values.return_value = [("old", "Distinct", date(2000, 1, 1), self.args[4])]
            with self.assertRaises(ValueError):
                self.api.create_distinct_patient(*self.args)
        self.frappe.get_doc.side_effect = [self.company]
        with self.subTest("registration SMS enabled"):
            self.frappe.db.sql.return_value.append(("send_registration_msg", "1"))
            with self.assertRaises(PermissionError):
                self.api.create_distinct_patient(*self.args)
        self.patient.insert.assert_not_called()
        self.write_receipt.assert_not_called()

    def test_late_receipt_failure_rolls_back_native_writes(self):
        self.write_receipt.side_effect = RuntimeError("late synthetic failure")
        with self.assertRaises(RuntimeError):
            self.api.create_distinct_patient(*self.args)
        self.patient.insert.assert_called_once_with()
        self.member.insert.assert_called_once_with()
        self.assertTrue(self.frappe.db.rollback.call_args.kwargs.get("save_point"))
        self.assertIsNone(self.frappe.flags[self.api.FLAG])

    def test_writer_guard_rejects_unscoped_create_and_identity_change(self):
        with self.assertRaises(PermissionError):
            self.api.guard_patient_writer(self.patient, "before_insert")
        self.frappe.flags[self.api.FLAG] = self.patient
        self.api.guard_patient_writer(self.patient, "before_insert")
        self.patient.is_new.return_value = False
        self.patient.get_doc_before_save.return_value = {"patient_name": "Original"}
        self.patient.get.side_effect = {"patient_name": "Changed"}.get
        with self.assertRaises(PermissionError):
            self.api.guard_patient_writer(self.patient, "validate")
