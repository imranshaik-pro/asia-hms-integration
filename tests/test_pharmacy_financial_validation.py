import unittest
from dataclasses import replace
from types import SimpleNamespace as Facts

from asia_hms_integration.pharmacy_financial_validation import (
    FinancialClaim, Line, validate_financial_claim, validate_invoice_totals,
)


class PharmacyFinanceTests(unittest.TestCase):
    def setUp(self):
        self.line = Line(("L", "ITEM", "BATCH", "W", "Nos"), "2", "10", "1")
        self.approved = {self.line.allocation: Facts(
            quantity="2", unit_price="10", max_discount="1", tax_rates={"synthetic-a": ".05", "synthetic-b": ".05"},
        )}
        self.reported = {"subtotal": 1900, "tax": 190, "total": 2090, "outstanding": 1590}
        self.claim = FinancialClaim("credit", "KEY", "INV", "APPROVED-RETURN", 500)

    def check_invoice(self, lines=None, **overrides):
        options = dict(precision=2, rounding="half_up", reported=self.reported, reported_components={"synthetic-a": 95, "synthetic-b": 95}, applied=500)
        options.update(overrides)
        return validate_invoice_totals([self.line] if lines is None else lines, self.approved, **options)

    def approval(self, claim=None, **overrides):
        claim = claim or self.claim
        facts = dict(authorized=True, source_approved=True, invoice_submitted=True, kind=claim.kind,
                     invoice=claim.invoice, source=claim.source, source_limit=600, invoice_limit=800)
        facts.update(overrides)
        return Facts(**facts)

    def test_approved_prices_discount_configured_tax_and_balance_match(self):
        self.assertEqual(self.check_invoice(), self.reported)

    def test_amount_rounding_is_explicit_and_exact_at_half_minor_unit(self):
        line = replace(self.line, unit_price=".5025", discount="0")
        approval = self.approved[line.allocation]
        approval.unit_price = ".5025"
        approval.tax_rates = {}
        for mode, amount in (("half_up", 101), ("half_even", 100)):
            with self.subTest(mode=mode):
                reported = {"subtotal": amount, "tax": 0, "total": amount, "outstanding": amount}
                self.assertEqual(self.check_invoice([line], rounding=mode, reported=reported, reported_components={}, applied=0), reported)

    def test_wrong_allocations_price_quantity_discount_or_tax_are_rejected(self):
        for line in (replace(self.line, quantity=3), replace(self.line, unit_price=11), replace(self.line, discount=2),
                     replace(self.line, allocation=("L", "ITEM", "OTHER", "W", "Nos")),
                     replace(self.line, allocation=("L", "ITEM", "BATCH", "W", "Box"))):
            with self.subTest(line=line), self.assertRaises(ValueError):
                self.check_invoice([line])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.check_invoice([self.line, self.line])
        with self.assertRaisesRegex(ValueError, "tax components"):
            self.check_invoice(reported_components={"synthetic-a": 94, "synthetic-b": 96})
        self.approved[self.line.allocation].tax_rates = None
        with self.assertRaisesRegex(ValueError, "tax configuration"):
            self.check_invoice()

    def test_untrusted_or_inconsistent_balance_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "balance"):
            self.check_invoice(applied=3000)
        with self.assertRaisesRegex(ValueError, "totals differ"):
            self.check_invoice(reported={**self.reported, "outstanding": 0})

    def test_physical_return_alone_and_unsubmitted_invoice_do_not_authorize_credit(self):
        for options in ({"authorized": False}, {"source_approved": False}, {"invoice_submitted": False}):
            with self.subTest(options=options), self.assertRaises(PermissionError):
                validate_financial_claim(self.claim, self.approval(**options), [])

    def test_credit_retries_and_competing_invoices_cannot_double_own_source(self):
        approval = self.approval()
        self.assertEqual(validate_financial_claim(self.claim, approval, []), "new")
        self.assertEqual(validate_financial_claim(self.claim, approval, [self.claim]), "retry")
        with self.assertRaisesRegex(ValueError, "conflicts"):
            validate_financial_claim(replace(self.claim, amount=550), approval, [self.claim])
        with self.assertRaisesRegex(ValueError, "committed action"):
            validate_financial_claim(replace(self.claim, request_key="OTHER"), approval, [self.claim])
        with self.assertRaisesRegex(ValueError, "another invoice"):
            validate_financial_claim(self.claim, approval, [replace(self.claim, invoice="OTHER")])

    def test_bill_and_refund_require_distinct_approved_sources_and_single_ownership(self):
        for kind, source in (("bill", "FILL"), ("refund", "SUBMITTED-CREDIT-NOTE")):
            claim = replace(self.claim, kind=kind, source=source)
            approval = self.approval(claim)
            with self.subTest(kind=kind):
                self.assertEqual(validate_financial_claim(claim, approval, []), "new")
                with self.assertRaisesRegex(ValueError, "committed action"):
                    validate_financial_claim(replace(claim, request_key="SECOND"), approval, [claim])

    def test_invoice_and_source_ceiling_fail_closed(self):
        prior = replace(self.claim, source="OTHER-RETURN", request_key="OTHER", amount=400)
        with self.assertRaisesRegex(ValueError, "remaining"):
            validate_financial_claim(self.claim, self.approval(), [prior])
        with self.assertRaisesRegex(ValueError, "remaining"):
            validate_financial_claim(self.claim, self.approval(source_limit=499), [])
