import unittest
from decimal import Decimal, localcontext

from dispensing_stock_validation import has_sufficient_observed_stock


class ObservedStockTests(unittest.TestCase):
    def test_exact_stock_uom_boundary(self):
        self.assertTrue(has_sufficient_observed_stock(Decimal("1.25"), "1.50", ".25"))

    def test_reservation_cannot_round_available_stock_up(self):
        with localcontext() as context:
            context.prec = 3
            self.assertFalse(has_sufficient_observed_stock("1", "1", ".0001"))
            self.assertTrue(has_sufficient_observed_stock(".9999", "1", ".0001"))

    def test_insufficient_or_missing_stock(self):
        for stock in (None, 0, -1, "2.99"):
            with self.subTest(stock=stock):
                self.assertFalse(has_sufficient_observed_stock(3, stock))

    def test_corrupt_stock_and_reservations_fail_closed(self):
        for value in ("NaN", "Infinity", "-Infinity", "bad", True):
            with self.subTest(value=value):
                self.assertFalse(has_sufficient_observed_stock(1, value))
                self.assertFalse(has_sufficient_observed_stock(1, 10, value))
        self.assertFalse(has_sufficient_observed_stock(6, 5, -1))

    def test_invalid_reviewed_demand_is_rejected(self):
        for demand in (0, -1, "NaN", "Infinity", None, True):
            with self.subTest(demand=demand):
                self.assertFalse(has_sufficient_observed_stock(demand, 10))

    def test_aggregate_and_changed_observations_are_rechecked(self):
        self.assertTrue(has_sufficient_observed_stock(2, 3))
        self.assertFalse(has_sufficient_observed_stock(2 + 2, 3))
        self.assertTrue(has_sufficient_observed_stock(2, 5, 3))
        self.assertFalse(has_sufficient_observed_stock(2, 5, 4))
