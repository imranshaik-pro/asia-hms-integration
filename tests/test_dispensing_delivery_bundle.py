import unittest
from types import SimpleNamespace as Row

from asia_hms_integration.dispensing_delivery_billing import validate_delivery_billing
from asia_hms_integration.dispensing_delivery_bundle import (
    project_delivery_ownership,
    validate_quarantine_return_header,
)
from asia_hms_integration.dispensing_multi_fill import Allocation, Fill


class DeliveryBundleTests(unittest.TestCase):
    def setUp(self):
        self.fill = Fill("H", "KEY", "E", "P", "CLINIC", "PHARMACY", "USER", (
            Allocation("L1", "I", "A", "W", "Tablet", "10"),
            Allocation("L1", "I", "B", "W", "Tablet", "5"),
        ))
        self.item = Row(name="DNI", item_code="I", warehouse="W", qty="1.5", uom="Strip",
                        stock_uom="Tablet", stock_qty="15", conversion_factor="10",
                        serial_and_batch_bundle="SABB")
        self.delivery = Row(name="DN", company="PHARMACY", customer="C", currency="INR",
                            docstatus=1, is_return=0, items=[self.item])
        self.bundle = Row(name="SABB", company="PHARMACY", item_code="I", warehouse="W",
                          type_of_transaction="Outward", docstatus=1, is_cancelled=0,
                          voucher_type="Delivery Note", voucher_no="DN", voucher_detail_no="DNI",
                          entries=[Row(batch_no=batch, serial_no=None, warehouse="W", qty=quantity)
                                   for batch, quantity in (("B", "-5.00"), ("A", "-10"))])
        self.factors = {("I", "Strip", "Tablet"): "10"}

    def project(self):
        return project_delivery_ownership(
            self.delivery, self.fill, {"DNI": "L1"}, {"SABB": self.bundle}, approved_factors=self.factors,
        )

    def test_multilot_projection_feeds_exact_stock_neutral_invoice_check(self):
        invoice_item = Row(**vars(self.item), delivery_note="DN", dn_detail="DNI")
        invoice = Row(company="PHARMACY", customer="C", currency="INR", docstatus=0, is_return=0,
                      update_stock=0, is_pos=0, items=[invoice_item])
        owned = self.project()
        self.assertEqual(owned, {"DNI": ("I", "W", "Tablet", "15")})
        validate_delivery_billing(self.delivery, invoice, owned_rows=owned, approved_factors=self.factors)

    def test_same_total_with_substituted_batch_or_positive_entry_fails(self):
        entry = self.bundle.entries[0]
        entry.batch_no = "C"
        with self.assertRaisesRegex(ValueError, "exact owned fill"):
            self.project()
        entry.batch_no, entry.qty = "B", "5"
        with self.assertRaisesRegex(ValueError, "negative"):
            self.project()

    def test_wrong_row_or_current_cancellation_fails(self):
        self.bundle.voucher_detail_no = "OTHER"
        with self.assertRaisesRegex(ValueError, "provenance"):
            self.project()
        self.bundle.voucher_detail_no, self.bundle.is_cancelled = "DNI", 1
        with self.assertRaisesRegex(ValueError, "provenance"):
            self.project()

    def test_return_header_rejects_automatic_credit_or_wrong_origin(self):
        draft = Row(docstatus=0, is_return=1, issue_credit_note=0, return_against="DN",
                    company="PHARMACY", customer="C")
        validate_quarantine_return_header(self.delivery, draft)
        draft.issue_credit_note = 1
        with self.assertRaisesRegex(ValueError, "Issue Credit Note"):
            validate_quarantine_return_header(self.delivery, draft)
        draft.issue_credit_note, draft.return_against = 0, "OTHER"
        with self.assertRaisesRegex(ValueError, "scoped"):
            validate_quarantine_return_header(self.delivery, draft)
