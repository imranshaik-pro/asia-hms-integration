from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import importlib
import sys


class RegistrationRouteTests(TestCase):
    def setUp(self):
        self.frappe = Mock()
        self.frappe.whitelist.return_value = lambda function: function
        self.frappe.PermissionError = PermissionError
        self.frappe.ValidationError = ValueError
        self.frappe.DoesNotExistError = LookupError
        self.frappe.conf = {}
        self.frappe.session.user = "reviewer"
        with patch.dict(sys.modules, {
            "frappe": self.frappe, "frappe.utils": SimpleNamespace(now_datetime=lambda: None),
        }):
            self.route = importlib.import_module("asia_hms_integration.registration_preparation_api")

    def test_disabled_route_without_site_configuration(self):
        with self.assertRaises(PermissionError):
            self.route.prepare_identity("clinic", "1" * 32, "Synthetic")
        self.frappe.db.get_value.assert_not_called()

    def test_cross_clinic_rejected_without_patient_lookup(self):
        self.frappe.conf["asia_registration_preparation"] = {"clinic": "clinic", "signing_key": "11" * 32}
        with self.assertRaises(PermissionError):
            self.route.prepare_identity("other", "1" * 32, "Synthetic")
        self.frappe.db.get_value.assert_not_called()

    def test_revoked_role_cannot_read_or_replay(self):
        self.frappe.db.get_value.side_effect = [1, None]
        self.assertFalse(self.route.RegistrationScope("clinic").can_register("reviewer", "clinic"))
        self.frappe.db.get_values.assert_not_called()

    def test_only_explicit_clinic_and_patient_grants_qualify(self):
        self.frappe.db.get_value.side_effect = [1, "role", 1, "role"]
        self.frappe.db.get_values.side_effect = [["clinic"], ["clinic", "other"]]
        scope = self.route.RegistrationScope("clinic")
        self.assertTrue(scope.can_register("reviewer", "clinic"))
        self.assertFalse(scope.can_register("reviewer", "clinic"))
        self.frappe.db.get_values.return_value = ["patient"]
        self.frappe.db.get_values.side_effect = None
        self.assertTrue(scope.has_patient("reviewer", "clinic", "patient"))
        filters = self.frappe.db.get_values.call_args.args[1]
        self.assertEqual(filters, {"user": "reviewer", "allow": "Patient", "applicable_for": "Patient",
                                   "apply_to_all_doctypes": 0, "for_value": "patient"})
        self.assertFalse(scope.has_patient("reviewer", "other", "patient"))

    def test_roster_requires_full_grant_coverage_before_discovery(self):
        scope = self.route.RegistrationScope("clinic", require_roster=True)
        self.frappe.db.table_exists.return_value = True
        self.frappe.db.get_values.side_effect = [
            ["one", "two", "other-clinic-grant"], ["one", "two"],
            ["one"], ["one", "two"], ["one"], [],
        ]
        self.assertEqual(scope.patient_ids("actor", "clinic"), {"one", "two"})
        with self.assertRaises(PermissionError):
            scope.patient_ids("actor", "clinic")
        self.assertFalse(scope.has_patient("actor", "clinic", "one"))
        self.assertEqual(scope.patient_ids("actor", "wrong-clinic"), set())
        for call in self.frappe.db.get_values.call_args_list:
            self.assertTrue(call.kwargs["for_update"])

    def test_roster_mode_denies_missing_or_empty_roster(self):
        scope = self.route.RegistrationScope("clinic", require_roster=True)
        self.frappe.db.get_values.return_value = []
        self.frappe.db.table_exists.side_effect = [False, True]
        for _ in range(2):
            with self.assertRaises(PermissionError):
                scope.patient_ids("actor", "clinic")

    def test_supervisor_resolution_is_default_disabled(self):
        with self.assertRaises(PermissionError):
            self.route.resolve_existing_identity("clinic", "a" * 64, "patient", "Synthetic", "2000-01-01")
        self.frappe.db.savepoint.assert_not_called()

    def test_supervisor_resolution_requires_scope_fingerprint_and_separation(self):
        from datetime import date
        route = self.route
        self.frappe.session.user = "supervisor"
        config = {"clinic": "clinic", "signing_key": "11" * 32, "allow_supervisor_resolution": True}
        self.frappe.conf["asia_registration_preparation"] = config
        self.frappe.db.table_exists.return_value = True
        company, decision, patient = Mock(), Mock(), Mock()
        decision.clinic, decision.actor, decision.owner = "clinic", "intake", "intake"
        decision.decided_at, decision.decision, decision.review_state = "today", "review", "Pending"
        decision.reason_code, decision.patient, decision.request_id = "possible-duplicate", None, "1" * 32
        identity = route.Identity("Synthetic", date(2000, 1, 1))
        decision.request_fingerprint = route.registration_fingerprint(
            bytes.fromhex(config["signing_key"]), "intake", "clinic", decision.request_id, identity, None,
        )
        patient.name, patient.patient_name, patient.dob = "patient", "Synthetic", date(2000, 1, 1)
        args = ("clinic", "a" * 64, "patient", "Synthetic", "2000-01-01")
        with patch.object(route, "RegistrationScope") as scope, patch.object(
                route, "record_registration_review") as record:
            scope.return_value.can_supervise.return_value = True
            scope.return_value.has_patient.return_value = True
            self.frappe.get_doc.side_effect = [company, decision, patient]
            self.assertEqual(route.resolve_existing_identity(*args), {
                "action": "existing", "patient_id": "patient",
            })
            record.assert_called_once_with(self.frappe, decision, "supervisor", "patient",
                                           "verified-internal-id", None)
            company.check_permission.assert_called_once_with("read")
            decision.check_permission.assert_called_once_with("read")
            patient.check_permission.assert_called_once_with("read")
            record.reset_mock()
            for condition in ("revoked", "self-review", "wrong-fingerprint", "wrong-patient"):
                with self.subTest(condition=condition):
                    scope.return_value.can_supervise.return_value = condition != "revoked"
                    self.frappe.session.user = "intake" if condition == "self-review" else "supervisor"
                    self.frappe.get_doc.side_effect = [company, decision, patient]
                    patient.dob = date(2001 if condition == "wrong-patient" else 2000, 1, 1)
                    input_args = (*args[:3], "Other", args[-1]) if condition == "wrong-fingerprint" else args
                    with self.assertRaises(PermissionError):
                        route.resolve_existing_identity(*input_args)
            record.assert_not_called()
            self.assertEqual(self.frappe.db.rollback.call_count, 4)

    def test_consultation_hook_preserves_pharmacy_registration_and_skips_absent_schema(self):
        from asia_hms_integration.hooks import doc_events
        events = doc_events["Sales Invoice"]
        for method in ("validate", "before_submit", "on_trash", "before_rename"):
            self.assertTrue(events[method][0].startswith("asia_hms_integration.invoice_draft."))
            self.assertTrue(events[method][1].endswith("guard_consultation_invoice"))
        with patch.dict(sys.modules, {"frappe": self.frappe}):
            module = importlib.import_module("asia_hms_integration.initial_release_hooks")
        self.frappe.db.table_exists.return_value = False
        module.guard_consultation_invoice(SimpleNamespace(name="existing"), "validate")
        self.frappe.db.get_value.assert_not_called()
