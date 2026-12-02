import unittest
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace as Row
from unittest.mock import Mock

from asia_hms_integration.dispensing_multi_fill import Allocation
from asia_hms_integration.dispensing_returns import ReturnClaim, reconcile_returns, rehearse_return_intake


class ReturnTests(unittest.TestCase):
    def setUp(self):
        self.scope = ("H", "E", "P", "Clinic", "Pharmacy")
        self.row = Allocation("LINE", "MED", "BATCH", "W", "Nos", ".5")
        self.original = Row(identity=("multi", "FILL"), scope=self.scope, voucher=("Delivery Note", "DN1"),
                            voucher_submitted=True, allocations=(replace(self.row, quantity=1),))
        self.claim = ReturnClaim(self.original.identity, self.original.voucher, self.scope, "KEY", "actor",
                                 "Synthetic physical return", "quarantine", (self.row,))
        self.durable = []
        self.pending = []
        self.failure = False
        self.adapter = Row(authorize=Mock(), transaction=self.transaction, lock_original=Mock(return_value=self.original),
                           read_history=lambda source: list(self.durable), insert_audit=Mock(side_effect=self.insert))

    @contextmanager
    def transaction(self):
        try:
            yield
        except BaseException:
            self.pending.clear()
            raise
        else:
            self.durable.extend(self.pending)
            self.pending.clear()

    def insert(self, claim):
        name = "RETURN" if not self.durable else "RETURN-" + str(len(self.durable) + 1)
        self.pending.append(Row(name=name, claim=claim, voucher=None))
        if self.failure:
            raise RuntimeError("synthetic insert failure")
        return name

    def run_claim(self, claim=None):
        return rehearse_return_intake(claim or self.claim, self.adapter)

    def test_authorized_intake_records_quarantine_without_voucher(self):
        self.assertEqual(self.run_claim(), "RETURN")
        self.adapter.authorize.assert_called_once_with("actor", self.scope, "quarantine")
        self.adapter.lock_original.assert_called_once_with("H", ("multi", "FILL"))
        self.assertIsNone(self.durable[0].voucher)
        self.assertEqual(self.original.allocations[0].quantity, 1)

    def test_authorization_denial_precedes_source_access(self):
        self.adapter.authorize.side_effect = PermissionError("Denied")
        with self.assertRaises(PermissionError):
            self.run_claim()
        self.adapter.lock_original.assert_not_called()

    def test_exact_source_and_allocation_match_is_required(self):
        for field, value in (("batch", "WRONG"), ("warehouse", "WRONG"), ("item", "WRONG"), ("uom", "Box")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "allocation"):
                self.run_claim(replace(self.claim, allocations=(replace(self.row, **{field: value}),)))
        for claim in (replace(self.claim, scope=("H", "E", "WRONG", "Clinic", "Pharmacy")),
                      replace(self.claim, original_voucher=("Delivery Note", "WRONG"))):
            with self.assertRaisesRegex(ValueError, "source"):
                self.run_claim(claim)
        self.assertEqual(self.durable, [])

    def test_competing_returns_use_committed_quantities(self):
        self.run_claim()
        with self.assertRaisesRegex(ValueError, "exceeds"):
            self.run_claim(replace(self.claim, request_key="COMPETING", allocations=(replace(self.row, quantity=".51"),)))
        self.run_claim(replace(self.claim, request_key="EXACT"))
        self.assertEqual(len(self.durable), 2)

    def test_equivalent_retry_is_read_only_and_conflict_is_denied(self):
        self.run_claim()
        self.assertEqual(self.run_claim(replace(self.claim, allocations=(replace(self.row, quantity=".500"),))), "RETURN")
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.run_claim(replace(self.claim, reason="Different reason"))
        self.adapter.insert_audit.assert_called_once()

    def test_reason_is_required_and_automatic_restocking_is_disabled(self):
        with self.assertRaisesRegex(ValueError, "identifiers"):
            replace(self.claim, reason="")
        with self.assertRaisesRegex(ValueError, "separate approved"):
            self.run_claim(replace(self.claim, disposition="approved_restock"))
        for disposition in ("expired", "damaged"):
            self.run_claim(replace(self.claim, disposition=disposition, request_key=disposition))
        self.assertTrue(all(record.voucher is None for record in self.durable))

    def test_insert_failure_rolls_back_and_propagates(self):
        self.failure = True
        with self.assertRaisesRegex(RuntimeError, "synthetic insert"):
            self.run_claim()
        self.assertEqual((self.pending, self.durable), ([], []))
        self.failure = False
        self.assertEqual(self.run_claim(), "RETURN")

    def test_read_only_reconciliation_flags_ownership_quantity_and_stock(self):
        voucher = ("Delivery Note", "RETURN-DN")
        records = [Row(name="ONE", claim=self.claim, voucher=voucher),
                   Row(name="TWO", claim=replace(self.claim, request_key="TWO", disposition="approved_restock"),
                       voucher=voucher),
                   Row(name="THREE", claim=replace(self.claim, request_key="THREE", disposition="approved_restock"),
                       voucher=None)]
        native = Row(scope=self.scope, voucher=voucher, submitted=True, return_against=self.original.voucher,
                     allocations=(self.row,), ledger=(replace(self.row, quantity=".4"),))
        reader = Row(authorize=Mock(), read_snapshot=Mock(return_value=(self.original, records, [native])))
        findings = reconcile_returns(self.scope, self.original.identity, reader)
        for finding in (("inconsistent_return_history", self.original.identity),
                        ("duplicate_return_voucher_ownership", "TWO"), ("missing_return_voucher", "THREE"),
                        ("unexpected_return_stock_movement", "ONE"), ("return_stock_discrepancy", "TWO")):
            self.assertIn(finding, findings)
        reader.authorize.assert_called_once_with(self.scope)
        excessive = Row(name="OVER", claim=replace(self.claim, allocations=(replace(self.row, quantity="1.1"),)),
                        voucher=None)
        reader.read_snapshot.return_value = (self.original, [excessive], [])
        self.assertEqual(reconcile_returns(self.scope, self.original.identity, reader),
                         [("return_quantity_exceeds_original", self.original.identity)])
        reader.read_snapshot.return_value = (self.original, records, [native])
        native.scope = ("H", "E", "OTHER", "Clinic", "Pharmacy")
        with self.assertRaises(PermissionError):
            reconcile_returns(self.scope, self.original.identity, reader)
