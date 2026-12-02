import importlib
import sys
import unittest
from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

from asia_hms_integration.dispensing_request_validation import DispensingRequest


class Doc(SimpleNamespace):
    def get(self, field):
        return getattr(self, field, None)


class DispensingTransactionTests(unittest.TestCase):
    def setUp(self):
        self.request = DispensingRequest("H", "R", "E", "L", "I", "B", "W", "pharmacist", "2")
        self.settings = Doc(clinic_company="Clinic", pharmacy_company="Pharmacy", pharmacy_warehouse="W")
        self.encounter = Doc(name="E", docstatus=1, company="Clinic", patient="P", practitioner="Doctor",
                             drug_prescription=[{"name": "L", "drug_code": "I"}])
        self.row = {"source_row": "L", "medication_item": "I", "quantity_to_dispense": "2",
                    "reviewed_batch_no": "B", "reviewed_batch_expiry": "2030-01-02"}
        self.handoff = Doc(source_encounter="E", clinic_company="Clinic", pharmacy_company="Pharmacy",
                           patient="P", practitioner="Doctor", status="Batch Data Reviewed", items=[self.row],
                           quantity_reviewed_at=1, batch_reviewed_at=1, batch_stock_checked_at=1,
                           check_permission=Mock())
        self.trace = []
        self.frappe = Doc(session=Doc(user="pharmacist"), PermissionError=PermissionError,
                          throw=self.reject, _=lambda text: text, get_roles=Mock(return_value=["ASIA Pharmacist"]),
                          get_doc=Mock(side_effect=self.read_doc))
        self.stock = Doc(item_eligible=True, stock_uom="Nos", whole_units_only=True, batch_item="I",
                         batch_disabled=False, expiry=date(2030, 1, 2), today=date(2030, 1, 1),
                         batch_actual=2, actual=3, reserved=1)
        self.history = Mock(side_effect=self.read_history)
        self.observe = Mock(return_value=self.stock)
        self.entries = []
        api = Doc(_settings=Mock(return_value=self.settings), _require_handoff_sharing=Mock())
        with patch.dict(sys.modules, {"frappe": self.frappe, "asia_hms_integration.api": api}):
            self.service = importlib.import_module("asia_hms_integration.dispensing_transaction")

    @staticmethod
    def reject(message, exception=ValueError):
        raise exception(message)

    def read_doc(self, doctype, name, *, for_update=False):
        self.trace.append((doctype, name, for_update))
        return self.encounter if doctype == "Patient Encounter" else self.handoff

    def read_history(self, handoff):
        self.trace.append(("history", handoff))
        return list(self.entries)

    def event(self, request):
        return Doc(request=request, name="EVENT", uom="Nos", stock_voucher_identity="VOUCHER")

    def prepare(self, request=None):
        return self.service.prepare_locked_dispensing(request or self.request, "Nos",
                                                       read_history=self.history, read_stock=self.observe)

    def test_authorization_denies_before_protected_reads(self):
        self.frappe.get_roles.return_value = ["System Manager"]
        with self.assertRaises(PermissionError):
            self.prepare()
        self.frappe.get_doc.assert_not_called()
        self.history.assert_not_called()

    def test_native_read_permission_denial_precedes_encounter_access(self):
        self.handoff.check_permission.side_effect = PermissionError("outside scope")
        with self.assertRaises(PermissionError):
            self.prepare()
        self.assertEqual(self.trace, [("ASIA Rx Handoff", "H", False)])

    def test_encounter_then_handoff_then_history_uses_current_lock_reads(self):
        self.assertEqual(self.prepare(), ("new", None))
        self.assertEqual(self.trace, [
            ("ASIA Rx Handoff", "H", False), ("Patient Encounter", "E", True),
            ("ASIA Rx Handoff", "H", True), ("history", "H"),
        ])
        self.observe.assert_called_once_with("I", "B", "W")

    def test_competing_request_after_commit_cannot_reuse_quantity(self):
        self.assertEqual(self.prepare(), ("new", None))
        self.entries.append(self.event(self.request))
        self.observe.reset_mock()
        with self.assertRaisesRegex(ValueError, "remainder"):
            self.prepare(replace(self.request, request_key="COMPETITOR"))
        self.observe.assert_not_called()

    def test_retry_is_read_only_and_changed_payload_fails(self):
        self.entries.append(self.event(self.request))
        self.assertEqual(self.prepare(replace(self.request, quantity="2.00")), ("retry", "EVENT"))
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.prepare(replace(self.request, batch="OTHER"))
        self.observe.assert_not_called()

    def test_changed_stock_or_expiry_requires_fresh_review(self):
        self.stock.batch_actual = 1
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            self.prepare()
        self.stock.expiry = self.stock.today
        with self.assertRaisesRegex(ValueError, "expiry"):
            self.prepare()

    def test_invalid_source_or_unposted_history_fails_closed(self):
        self.encounter.drug_prescription[0]["drug_code"] = "OTHER"
        with self.assertRaisesRegex(ValueError, "source prescription"):
            self.prepare()
        self.history.assert_not_called()
        self.encounter.drug_prescription[0]["drug_code"] = "I"
        self.entries.append(self.event(self.request))
        self.entries[0].stock_voucher_identity = None
        with self.assertRaisesRegex(ValueError, "reconciliation"):
            self.prepare()
        self.observe.assert_not_called()

    def test_history_error_propagates_before_stock(self):
        self.history.side_effect = RuntimeError("injected current read failure")
        with self.assertRaisesRegex(RuntimeError, "injected"):
            self.prepare()
        self.observe.assert_not_called()

    def test_ambiguous_history_blocks_even_an_identical_retry(self):
        retry = self.event(self.request)
        other = replace(self.request, request_key="OTHER")
        for extra, message in (
            ([self.event(other)], "ownership"),
            ([Doc(request=other, stock_voucher_identity="VOUCHER-2"),
              Doc(request=other, stock_voucher_identity="VOUCHER-3")], "duplicated"),
        ):
            with self.subTest(message=message):
                self.entries[:] = [retry, *extra]
                with self.assertRaisesRegex(ValueError, message):
                    self.prepare()
                self.observe.assert_not_called()
