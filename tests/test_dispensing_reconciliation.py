import unittest
from fractions import Fraction
from types import SimpleNamespace as Row
from unittest.mock import Mock

from asia_hms_integration.dispensing_reconciliation import cumulative_quantities, reconcile_dispensing


class DispensingReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.scope = ("Clinic", "Pharmacy", "W")
        self.voucher = ("Delivery Note", "DN1")
        self.line = Row(prescription_line="L", item="I", batch="B", warehouse="W", uom="Nos", quantity=".1")
        self.event = self.entry("single", "E1", "K1", self.voucher, self.line)
        self.other_voucher = ("Delivery Note", "DN2")
        self.other_line = Row(**vars(self.line))
        self.other_line.quantity = ".2"
        self.other = self.entry("multi", "E2", "K2", self.other_voucher, self.other_line)
        self.snapshot = Row(events=[self.event], registry=[Row(**vars(self.event))],
                            vouchers=[Row(scope=self.scope, voucher=self.voucher, docstatus=1,
                                          allocations=[Row(**vars(self.line))])],
                            ledger=[Row(scope=self.scope, voucher=self.voucher, **vars(self.line))])
        self.reader = Row(authorize=Mock(), read_snapshot=Mock(return_value=self.snapshot))

    def entry(self, model, name, key, voucher, allocation):
        return Row(scope=self.scope, model=model, name=name, request_key=key, handoff="H",
                   payload_hash="HASH", voucher=voucher, allocations=[allocation])

    def audit(self):
        return reconcile_dispensing(self.scope, self.reader)

    def test_cross_model_totals_are_exact_and_enforce_authorization(self):
        history = [self.event, self.other]
        self.assertEqual(cumulative_quantities(history, "H", {"L": ("I", "Nos", ".3")}), {"L": Fraction(3, 10)})
        with self.assertRaisesRegex(ValueError, "exceeds"):
            cumulative_quantities(history, "H", {"L": ("I", "Nos", ".29")})
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            cumulative_quantities(history, "H", {"L": ("I", "Box", ".3")})

    def test_duplicate_conflicting_requests_and_vouchers_across_models(self):
        self.snapshot.events.append(self.other)
        self.other.request_key = "K1"
        self.assertIn(("duplicate_request", "E2"), self.audit())
        self.other.payload_hash = "DIFFERENT"
        self.other.voucher = self.voucher
        issues = self.audit()
        self.assertIn(("conflicting_request", "E2"), issues)
        self.assertIn(("duplicate_voucher_owner", "E2"), issues)
        with self.assertRaisesRegex(ValueError, "reconciliation"):
            cumulative_quantities(self.snapshot.events, "H", {"L": ("I", "Nos", ".3")})

    def test_clean_reconciliation_is_read_only(self):
        self.assertEqual(self.audit(), [])
        self.reader.authorize.assert_called_once_with(self.scope)
        self.reader.read_snapshot.assert_called_once_with(self.scope)

    def test_reports_missing_and_orphaned_records(self):
        self.snapshot.vouchers[0].voucher = self.other_voucher
        self.snapshot.registry = [self.other]
        self.assertCountEqual(self.audit(), [
            ("unregistered_event", "E1"), ("orphan_registry_owner", "E2"),
            ("missing_native_voucher", "E1"), ("orphan_native_voucher", self.other_voucher),
            ("orphan_ledger_voucher", self.voucher),
        ])

    def test_reports_cancelled_voucher_and_allocation_mismatches(self):
        self.snapshot.vouchers[0].docstatus = 2
        self.snapshot.vouchers[0].allocations[0].item = "OTHER"
        row = self.snapshot.ledger[0]
        row.batch, row.warehouse, row.quantity = "OLD", "OTHER", ".2"
        self.assertCountEqual(self.audit(), [
            ("cancelled_native_voucher", "E1"), ("voucher_item_mismatch", "E1"),
            ("voucher_allocation_discrepancy", "E1"), ("ledger_batch_mismatch", "E1"),
            ("ledger_warehouse_mismatch", "E1"), ("ledger_allocation_discrepancy", "E1"),
        ])

    def test_quantity_only_discrepancy_is_reported(self):
        self.snapshot.ledger[0].quantity = ".2"
        self.assertEqual(self.audit(), [("ledger_allocation_discrepancy", "E1")])

    def test_authorization_and_snapshot_scope_fail_closed(self):
        self.reader.authorize.side_effect = PermissionError("Denied")
        with self.assertRaises(PermissionError):
            self.audit()
        self.reader.read_snapshot.assert_not_called()
        self.reader.authorize.side_effect = None
        self.snapshot.ledger[0].scope = ("Other", "Pharmacy", "W")
        with self.assertRaisesRegex(PermissionError, "outside"):
            self.audit()

    def test_reader_and_invalid_quantity_failures_propagate(self):
        self.snapshot.ledger[0].quantity = "NaN"
        with self.assertRaisesRegex(ValueError, "finite"):
            self.audit()
        self.reader.read_snapshot.side_effect = RuntimeError("current read failed")
        with self.assertRaisesRegex(RuntimeError, "current read failed"):
            self.audit()
