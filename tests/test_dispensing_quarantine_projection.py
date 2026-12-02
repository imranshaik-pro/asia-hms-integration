import unittest
from types import SimpleNamespace as Row

from asia_hms_integration.dispensing_multi_fill import Allocation
from asia_hms_integration.dispensing_quarantine_projection import validate_quarantine_projection
from asia_hms_integration.dispensing_returns import ReturnClaim


class QuarantineProjectionTests(unittest.TestCase):
    def setUp(self):
        allocation = Allocation("L", "I", "LOT", "STOCK", "Tablet", "1.25")
        self.original = Row(name="DN", company="PHARMACY", customer="C", docstatus=1, is_return=0)
        self.draft = Row(return_against="DN", company="PHARMACY", customer="C", docstatus=0,
                         is_return=1, issue_credit_note=0)
        self.claim = ReturnClaim(("multi", "FILL"), ("Delivery Note", "DN"),
                                 ("H", "E", "P", "CLINIC", "PHARMACY"), "KEY", "USER",
                                 "Physical intake", "quarantine", (allocation,))
        self.row = Row(original_allocation=allocation.identity, warehouse="QUARANTINE", stock_quantity="1.25")

    def validate(self, *rows, warehouse="QUARANTINE"):
        validate_quarantine_projection(self.original, self.draft, self.claim, rows, approved_warehouse=warehouse)

    def test_exact_intake_enters_only_the_approved_quarantine(self):
        self.validate(self.row)
        self.row.warehouse = "STOCK"
        with self.assertRaisesRegex(ValueError, "enter quarantine"):
            self.validate(self.row, warehouse="STOCK")

    def test_substituted_allocation_and_duplicate_quantity_fail(self):
        with self.assertRaisesRegex(ValueError, "exactly"):
            self.validate(self.row, self.row)
        self.row.original_allocation = ("L", "I", "OTHER", "STOCK", "Tablet")
        with self.assertRaisesRegex(ValueError, "original allocation"):
            self.validate(self.row)
