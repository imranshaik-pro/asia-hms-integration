import unittest
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from types import SimpleNamespace as Row

from asia_hms_integration.dispensing_multi_fill import Allocation, Fill, run_multi_fill


class FakeAdapter:
    def __init__(self, fill):
        self.trace = []
        self.durable = []
        self.pending = []
        self.existing = None
        self.committed = {}
        self.authorized = True
        self.bad_voucher = False
        self.fail_insert = False
        self.expiry = date(2030, 2, 1)
        self.batch_actual = 3
        self.available = 4
        self.state = Row(scope=fill.scope, eligible=True, reviews_current=True, warehouse="W",
                         today=date(2030, 1, 1), lines={
                             "L1": self.line("I", 3), "L2": self.line("I", 1), "L3": self.line("J", 1),
                         })

    def line(self, item, qty):
        return Row(item=item, uom="Nos", authorized=qty, whole_units_only=True,
                   reviewed_batches={"A": self.expiry, "B": self.expiry})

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

    def authorize(self, actor):
        self.trace.append(("authorize", actor))
        if not self.authorized:
            raise PermissionError("Unauthorized")

    def lock_prescription(self, handoff):
        self.trace.extend([("encounter", "E"), ("handoff", handoff)])
        return self.state

    def read_history(self, handoff, key):
        return self.existing, self.committed

    def lock_stock(self, key):
        self.trace.append(key)
        return Row(batch_actual=self.batch_actual, actual=self.available, reserved=0, batch_disabled=False,
                   item_eligible=True, batch_item=key[0], expiry=self.expiry, uom="Nos")

    def prepare_voucher(self, fill):
        self.pending.append("voucher")
        lines = fill.allocations[:-1] if self.bad_voucher else tuple(reversed(fill.allocations))
        return Row(name="DN-1", doctype="Delivery Note", submitted=True, moves_stock=True,
                   scope=fill.scope, allocations=lines)

    def insert_header(self, fill, voucher):
        self.pending.append("header")
        if self.fail_insert:
            raise RuntimeError("duplicate voucher ownership")
        return "FILL-1"


class MultiFillTests(unittest.TestCase):
    def setUp(self):
        def line(source, item, batch, qty):
            return Allocation(source, item, batch, "W", "Nos", qty)
        self.fill = Fill("H", "KEY", "E", "PATIENT", "CLINIC", "PHARMACY", "USER", (
            line("L1", "I", "B", 1), line("L1", "I", "A", 2),
            line("L2", "I", "A", 1), line("L3", "J", "A", 1),
        ))
        self.adapter = FakeAdapter(self.fill)

    def run_fill(self, fill=None):
        return run_multi_fill(fill or self.fill, self.adapter)

    def test_multi_medicine_fill_locks_in_order_and_accepts_equivalent_voucher(self):
        self.assertEqual(self.run_fill(), "FILL-1")
        self.assertEqual(self.adapter.trace, [("authorize", "USER"), ("encounter", "E"), ("handoff", "H"),
                                              ("I", "A", "W"), ("I", "B", "W"), ("J", "A", "W")])
        self.assertEqual(self.adapter.durable, ["voucher", "header"])

    def test_same_batch_demand_is_aggregated_across_source_rows(self):
        self.adapter.batch_actual = 2
        with self.assertRaisesRegex(ValueError, "Insufficient batch"):
            self.run_fill()
        self.assertEqual(self.adapter.durable, [])

    def test_warehouse_demand_is_aggregated_across_batches(self):
        self.adapter.available = 3
        with self.assertRaisesRegex(ValueError, "Insufficient unreserved"):
            self.run_fill()
        self.assertEqual(self.adapter.durable, [])

    def test_equivalent_retry_is_read_only_and_conflicting_retry_fails(self):
        self.adapter.existing = Row(name="OLD", payload_hash=self.fill.payload_hash, voucher_identity="OWNED")
        lines = tuple(replace(line, quantity=f"{line.quantity}.00") for line in reversed(self.fill.allocations))
        self.assertEqual(self.run_fill(replace(self.fill, allocations=lines)), "OLD")
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.run_fill(replace(self.fill, allocations=lines[:-1]))
        self.assertEqual(self.adapter.trace.count(("I", "A", "W")), 0)
        self.assertEqual(self.adapter.durable, [])

    def test_duplicate_lines_partial_fill_and_competing_quantities_fail(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            replace(self.fill, allocations=self.fill.allocations + self.fill.allocations[:1])
        with self.assertRaisesRegex(ValueError, "Partial"):
            self.run_fill(replace(self.fill, allocations=self.fill.allocations[:-1]))
        self.adapter.committed = {"L1": 1}
        with self.assertRaisesRegex(ValueError, "remainder"):
            self.run_fill()
        self.assertEqual(self.adapter.durable, [])

    def test_authorization_and_scope_are_checked_before_stock(self):
        self.adapter.authorized = False
        with self.assertRaises(PermissionError):
            self.run_fill()
        self.assertEqual(self.adapter.trace, [("authorize", "USER")])
        self.adapter.authorized = True
        with self.assertRaisesRegex(ValueError, "scope"):
            self.run_fill(replace(self.fill, patient="OTHER"))
        self.assertEqual(self.adapter.durable, [])

    def test_stale_review_and_expired_stock_fail_before_posting(self):
        self.adapter.state.reviews_current = False
        with self.assertRaisesRegex(ValueError, "Current quantity"):
            self.run_fill()
        self.adapter.state.reviews_current = True
        self.adapter.expiry = self.adapter.state.today
        with self.assertRaisesRegex(ValueError, "expiry"):
            self.run_fill()
        self.assertEqual(self.adapter.durable, [])

    def test_voucher_mismatch_and_ownership_conflict_roll_back_entire_fill(self):
        self.adapter.bad_voucher = True
        with self.assertRaisesRegex(ValueError, "exactly match"):
            self.run_fill()
        self.adapter.bad_voucher = False
        self.adapter.fail_insert = True
        with self.assertRaisesRegex(RuntimeError, "ownership"):
            self.run_fill()
        self.assertEqual(self.adapter.pending, [])
        self.assertEqual(self.adapter.durable, [])
