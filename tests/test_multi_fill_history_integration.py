"""Integration checks for the exact totals passed from history to fill validation."""
import unittest
from dataclasses import replace
from fractions import Fraction
from types import SimpleNamespace as Row

from asia_hms_integration.dispensing_multi_fill import Allocation, Fill, run_multi_fill
from asia_hms_integration.dispensing_reconciliation import cumulative_quantities
from test_dispensing_multi_fill import FakeAdapter


class MultiFillHistoryIntegrationTests(unittest.TestCase):
    def setUp(self):
        line = Allocation("L1", "I", "A", "W", "Nos", "1")
        self.fill = Fill("H", "NEW", "E", "P", "Clinic", "Pharmacy", "U", (line,))
        self.adapter = FakeAdapter(self.fill)
        reviewed = self.adapter.line("I", "1.5")
        reviewed.whole_units_only = False
        self.adapter.state.lines = {"L1": reviewed}
        event = Row(model="single", name="OLD", payload_hash="HASH", handoff="H", request_key="OLD",
                    voucher=("Delivery Note", "OLD-DN"), allocations=(replace(line, quantity=".5"),))
        self.adapter.committed = cumulative_quantities([event], "H", {"L1": ("I", "Nos", "1.5")})

    def test_exact_fractional_history_allows_the_full_remainder(self):
        self.assertEqual(run_multi_fill(self.fill, self.adapter), "FILL-1")
        self.assertEqual(self.adapter.durable, ["voucher", "header"])

    def test_exact_fractional_history_blocks_overfill_before_posting(self):
        oversized = replace(self.fill, allocations=(replace(self.fill.allocations[0], quantity="1.01"),))
        with self.assertRaisesRegex(ValueError, "remainder"):
            run_multi_fill(oversized, self.adapter)
        self.assertEqual(self.adapter.durable, [])

    def test_partial_fill_requires_trusted_policy_and_respects_exact_cumulative_limit(self):
        partial = replace(self.fill, allocations=(replace(self.fill.allocations[0], quantity=".4"),))
        self.adapter.state.allow_partial = "yes"
        with self.assertRaisesRegex(ValueError, "Partial"):
            run_multi_fill(partial, self.adapter)
        self.adapter.state.allow_partial = True
        self.assertEqual(run_multi_fill(partial, self.adapter), "FILL-1")
        self.adapter.committed["L1"] += Fraction(partial.allocations[0].quantity)
        with self.assertRaisesRegex(ValueError, "remainder"):
            run_multi_fill(replace(self.fill, request_key="OVER"), self.adapter)
        self.assertEqual(self.adapter.durable, ["voucher", "header"])
