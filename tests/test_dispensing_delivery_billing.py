import unittest
from types import SimpleNamespace as Row

from asia_hms_integration.dispensing_delivery_billing import validate_delivery_billing


class DeliveryBillingTests(unittest.TestCase):
    def setUp(self):
        fields = dict(item_code="DRUG", warehouse="W", uom="Strip", stock_uom="Tablet",
                      qty="1.5", conversion_factor="10", stock_qty="15.00")
        header = dict(company="PHARMACY", customer="CUSTOMER", currency="INR", is_return=0)
        self.delivery = Row(**header, name="DN-1", docstatus=1, items=[Row(**fields, name="DNI-1")])
        self.invoice = Row(**header, docstatus=0, update_stock=0, is_pos=0,
                           items=[Row(**fields, delivery_note="DN-1", dn_detail="DNI-1")])
        self.owned = {"DNI-1": ("DRUG", "W", "Tablet", "15")}
        self.factors = {("DRUG", "Strip", "Tablet"): "10"}

    def check(self):
        validate_delivery_billing(self.delivery, self.invoice, owned_rows=self.owned, approved_factors=self.factors)

    def test_exact_stock_neutral_delivery_link(self):
        self.check()

    def test_wrong_scope_or_lifecycle_is_rejected(self):
        for target, field, value in (
            (self.invoice, "update_stock", 1), (self.invoice, "is_pos", 1),
            (self.invoice, "customer", "OTHER"), (self.delivery, "docstatus", 2),
        ):
            with self.subTest(field=field):
                original = getattr(target, field)
                setattr(target, field, value)
                with self.assertRaisesRegex(ValueError, "stock-neutral"):
                    self.check()
                setattr(target, field, original)

    def test_link_must_cover_each_owned_row_exactly_once(self):
        original = self.invoice.items[0]
        for rows in ([], [original, original], [Row(**{**vars(original), "dn_detail": "OTHER"})]):
            with self.subTest(rows=len(rows)), self.assertRaisesRegex(ValueError, "owned delivery"):
                self.invoice.items = rows
                self.check()

    def test_conversion_must_match_approved_factor_and_quantity(self):
        row = self.invoice.items[0]
        row.qty, row.conversion_factor = "3", "5"
        with self.assertRaisesRegex(ValueError, "conversion"):
            self.check()
        row.qty, row.conversion_factor, row.stock_qty = "1.499999", "10", "15"
        with self.assertRaisesRegex(ValueError, "conversion"):
            self.check()

    def test_ownership_rejects_item_substitution_at_same_quantity(self):
        self.owned["DNI-1"] = ("OTHER", "W", "Tablet", "15")
        with self.assertRaisesRegex(ValueError, "ownership"):
            self.check()
