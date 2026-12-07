import importlib
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch


class ClinicianReviewTests(TestCase):
    def setUp(self):
        self.frappe = Mock()
        self.frappe.PermissionError = PermissionError
        self.frappe.ValidationError = ValueError
        self.frappe.DoesNotExistError = LookupError
        self.frappe.whitelist.return_value = lambda method: method
        self.frappe.conf = {"asia_opd_clinician_review": {"enabled": True, "clinic": "clinic"}}
        self.frappe.session.user = "clinician"
        with patch.dict(sys.modules, {
            "frappe": self.frappe, "frappe.utils": SimpleNamespace(now_datetime=lambda: "now"),
        }):
            self.api = importlib.import_module("asia_hms_integration.opd_clinician_review")
        self.company = Mock()
        self.encounter = Mock(company="clinic", docstatus=1, practitioner="practitioner", patient="patient")
        self.frappe.get_doc.side_effect = [self.company, self.encounter]
        self.frappe.db.get_value.side_effect = [1, "physician-role", "clinician", "linked-order"]

    def test_review_then_escalation_records_only_append_only_audit_events(self):
        review = SimpleNamespace(owner="clinician", clinician="clinician", clinic="clinic",
                                 encounter="encounter", action="review", recorded_at="now")
        with patch.object(self.api, "_current", side_effect=[None, None, review, None]) as read, patch.object(
            self.api, "_insert",
        ) as append:
            self.assertEqual(self.api.record_review("encounter", "review", "linked-medication"),
                             {"state": "reviewed", "cancellation_allowed": False})
            self.frappe.get_doc.side_effect = [self.company, self.encounter]
            self.frappe.db.get_value.side_effect = [1, "physician-role", "clinician", "linked-order"]
            self.assertEqual(self.api.record_review("encounter", "escalate", "pharmacy-reconciliation"),
                             {"state": "escalated", "cancellation_allowed": False})
            self.assertEqual([call.args[1]["action"] for call in append.call_args_list],
                             ["review", "escalate"])
            self.assertEqual(read.call_count, 4)
        self.encounter.save.assert_not_called()
        self.encounter.cancel.assert_not_called()
        self.frappe.db.set_value.assert_not_called()

    def test_cross_clinic_different_practitioner_and_revocation_are_denied(self):
        for clinic, practitioner_user, enabled in (
            ("other", "clinician", 1), ("clinic", "other", 1), ("clinic", "clinician", 0),
        ):
            with self.subTest(clinic=clinic, practitioner_user=practitioner_user, enabled=enabled):
                self.encounter.company = clinic
                self.frappe.get_doc.side_effect = [self.company, self.encounter]
                self.frappe.db.get_value.side_effect = [enabled, "physician-role", practitioner_user]
                with patch.object(self.api, "_insert") as append, self.assertRaises(PermissionError):
                    self.api.record_review("encounter", "review", "linked-medication")
                append.assert_not_called()

    def test_escalation_without_review_denies_and_rolls_back(self):
        with patch.object(self.api, "_current", return_value=None), patch.object(
            self.api, "_insert",
        ) as append, self.assertRaises(ValueError):
            self.api.record_review("encounter", "escalate", "pharmacy-reconciliation")
        append.assert_not_called()
        self.assertTrue(self.frappe.db.rollback.call_args.kwargs.get("save_point"))


    def test_reason_is_required_and_exact_replay_cannot_replace_it(self):
        review = SimpleNamespace(owner="clinician", clinician="clinician", clinic="clinic",
                                 encounter="encounter", action="review", recorded_at="now",
                                 reason="linked-medication")
        with patch.object(self.api, "_current", side_effect=[review, None, review, None]), patch.object(
            self.api, "_insert",
        ) as append:
            with self.assertRaises(ValueError):
                self.api.record_review("encounter", "review")
            self.assertEqual(self.api.record_review("encounter", "review", "linked-medication")["state"],
                             "reviewed")
            self.frappe.get_doc.side_effect = [self.company, self.encounter]
            self.frappe.db.get_value.side_effect = [1, "physician-role", "clinician", "linked-order"]
            with self.assertRaises(ValueError):
                self.api.record_review("encounter", "review", "fulfillment-uncertain")
            append.assert_not_called()

    def test_audit_write_failure_rolls_back_without_changing_encounter(self):
        with patch.object(self.api, "_current", return_value=None), patch.object(
            self.api, "_insert", side_effect=RuntimeError("audit write failed"),
        ), self.assertRaisesRegex(RuntimeError, "audit write failed"):
            self.api.record_review("encounter", "review", "linked-medication")
        self.assertTrue(self.frappe.db.rollback.call_args.kwargs.get("save_point"))
        self.encounter.save.assert_not_called()
        self.encounter.cancel.assert_not_called()
