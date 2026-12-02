"""Synthetic registration snapshots. No database fixture is required."""
import importlib
import sys
import unittest
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace as Row
from unittest.mock import Mock, patch

from asia_hms_integration.dispensing_registry import registration_preflight, rehearse_registration


class SyntheticRegistry:
    def __init__(self, scope):
        self.scope = scope
        self.authorize = Mock()
        self.pending = []
        self.rows = []
        self.fail_second = False
        self.snapshot = Row(events=[], registry=self.rows, vouchers=[], approved_lines={})
        self.read_snapshot = Mock(return_value=self.snapshot)

    def add_event(self, number, model, quantity):
        line = Row(prescription_line="RX-ROW", item="MED", batch="BATCH", warehouse=self.scope[2],
                   uom="Nos", quantity=quantity)
        voucher = ("Delivery Note", "SYNTHETIC-DN-" + number)
        event = Row(scope=self.scope, model=model, name="SYNTHETIC-FILL-" + number, handoff="HANDOFF",
                    request_key="REQUEST-" + number, payload_hash=number * 64, payload_verified=True, voucher=voucher, allocations=[line])
        self.snapshot.events.append(event)
        self.snapshot.vouchers.append(Row(scope=self.scope, voucher=voucher, docstatus=1,
                                          moves_stock=True, allocations=[Row(**vars(line))]))
        self.snapshot.approved_lines["HANDOFF"] = {"RX-ROW": ("MED", "Nos", "3")}
        return event

    @contextmanager
    def transaction(self):
        try:
            yield
        except BaseException:
            self.pending.clear()
            raise
        else:
            self.rows.extend(self.pending)
            self.pending.clear()

    def insert_claim(self, scope, claim):
        if self.fail_second and self.pending:
            raise RuntimeError("synthetic unique constraint failure")
        if any(set(claim.keys).intersection(row.keys) for row in self.rows + self.pending):
            raise RuntimeError("duplicate ownership identity")
        self.pending.append(Row(scope=scope, keys=claim.keys, claim=claim))


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.scope = ("Clinic", "Pharmacy", "Warehouse")
        self.adapter = SyntheticRegistry(self.scope)
        self.first = self.adapter.add_event("1", "single", "1")
        self.second = self.adapter.add_event("2", "multi", "2")

    def test_preflight_and_idempotent_registration_preserve_source_records(self):
        self.assertEqual(registration_preflight(self.scope, self.adapter), {"registered": 0, "pending": 2})
        self.assertEqual(self.adapter.rows, [])
        self.assertEqual(rehearse_registration(self.scope, self.adapter), {"registered": 0, "inserted": 2})
        self.assertEqual(rehearse_registration(self.scope, self.adapter), {"registered": 2, "inserted": 0})
        self.assertEqual(self.adapter.snapshot.events, [self.first, self.second])
        self.assertEqual(registration_preflight(self.scope, self.adapter), {"registered": 2, "pending": 0})
        self.assertEqual(len({key for row in self.adapter.rows for key in row.keys}), 6)

    def test_cross_model_request_or_voucher_collision_is_rejected(self):
        self.second.request_key = self.first.request_key
        with self.assertRaisesRegex(ValueError, "ownership"):
            rehearse_registration(self.scope, self.adapter)
        self.second.request_key = "REQUEST-2"
        self.second.voucher = self.first.voucher
        with self.assertRaisesRegex(ValueError, "ownership"):
            rehearse_registration(self.scope, self.adapter)
        self.assertEqual(self.adapter.rows, [])

    def test_later_voucherless_cancelled_and_mismatched_records_prevent_all_writes(self):
        voucher = self.second.voucher
        self.second.voucher = None
        with self.assertRaisesRegex(ValueError, "ownership"):
            rehearse_registration(self.scope, self.adapter)
        self.second.voucher = voucher
        second_voucher = self.adapter.snapshot.vouchers[1]
        second_voucher.docstatus = 2
        with self.assertRaisesRegex(ValueError, "exact submitted"):
            rehearse_registration(self.scope, self.adapter)
        second_voucher.docstatus = 1
        second_voucher.allocations[0].batch = "OTHER"
        with self.assertRaisesRegex(ValueError, "exact submitted"):
            rehearse_registration(self.scope, self.adapter)
        self.assertEqual((self.adapter.rows, self.adapter.pending), ([], []))

    def test_cumulative_quantity_must_match_existing_authorization(self):
        self.adapter.snapshot.approved_lines["HANDOFF"]["RX-ROW"] = ("MED", "Nos", "2")
        with self.assertRaisesRegex(ValueError, "exceeds"):
            rehearse_registration(self.scope, self.adapter)
        self.assertEqual(self.adapter.rows, [])

    def test_existing_claim_cannot_be_repointed_or_repaired(self):
        rehearse_registration(self.scope, self.adapter)
        existing = self.adapter.rows[0]
        existing.claim = replace(existing.claim, voucher_name="WRONG")
        with self.assertRaisesRegex(ValueError, "Existing registry"):
            rehearse_registration(self.scope, self.adapter)
        self.assertEqual(existing.claim.voucher_name, "WRONG")
        self.assertEqual(len(self.adapter.rows), 2)

    def test_authorization_precedes_reads_and_wrong_scope_is_rejected(self):
        self.adapter.authorize.side_effect = PermissionError("Denied")
        for operation in (registration_preflight, rehearse_registration):
            with self.assertRaisesRegex(PermissionError, "Denied"):
                operation(self.scope, self.adapter)
        self.adapter.read_snapshot.assert_not_called()
        self.adapter.authorize.side_effect = None
        self.second.scope = ("Other Clinic", "Pharmacy", "Warehouse")
        with self.assertRaisesRegex(PermissionError, "outside"):
            rehearse_registration(self.scope, self.adapter)
        self.assertEqual(self.adapter.rows, [])

    def test_insert_failure_rolls_back_all_synthetic_claims_and_can_retry(self):
        self.adapter.fail_second = True
        with self.assertRaisesRegex(RuntimeError, "unique constraint"):
            rehearse_registration(self.scope, self.adapter)
        self.assertEqual((self.adapter.rows, self.adapter.pending), ([], []))
        self.adapter.fail_second = False
        self.assertEqual(rehearse_registration(self.scope, self.adapter)["inserted"], 2)

    def test_dormant_document_lifecycle_guard_rejects_every_mutation(self):
        def reject(message, error):
            raise error(message)
        with patch.dict(sys.modules, {
            "frappe": Row(throw=reject, PermissionError=PermissionError),
            "frappe.model.document": Row(Document=object),
        }):
            module = importlib.import_module("asia_hms_integration.dispensing_registry_guard")
        doc = module.DormantDispensingDocument()
        for operation in ("before_insert", "before_validate", "validate", "on_trash", "before_rename",
                          "validate_share", "before_submit", "before_cancel", "before_update_after_submit"):
            with self.subTest(operation=operation), self.assertRaises(PermissionError):
                getattr(doc, operation)()
