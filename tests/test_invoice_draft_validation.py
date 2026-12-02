import unittest
from datetime import date
from decimal import Decimal

from invoice_draft_validation import (
    assert_draft_safety,
    assert_source_prescription,
    choose_active_price,
    positive_quantity,
)
from handoff_policy import handoff_sharing_enabled


class DraftInvoiceValidationTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 10, 29)

    def test_current_price(self):
        price = {"price_list_rate": 7.80, "uom": "Nos",
                 "valid_from": "2026-01-01", "valid_upto": "2027-05-31"}
        self.assertEqual(choose_active_price([price], "Nos", self.today), Decimal("7.8"))

    def test_specific_uom_overrides_generic(self):
        prices = [{"price_list_rate": 9}, {"price_list_rate": 7.8, "uom": "Nos"}]
        self.assertEqual(choose_active_price(prices, "Nos", self.today), Decimal("7.8"))

    def test_expired_or_future_price_fails(self):
        for price in [{"price_list_rate": 8, "valid_upto": "2026-01-01"},
                      {"price_list_rate": 8, "valid_from": "2027-01-01"}]:
            with self.subTest(price=price), self.assertRaises(ValueError):
                choose_active_price([price], "Nos", self.today)

    def test_ambiguous_and_zero_price_fail(self):
        for prices in [[], [{"price_list_rate": 8}, {"price_list_rate": 9}],
                       [{"price_list_rate": 0}], [{"price_list_rate": float("nan")}]]:
            with self.subTest(prices=prices), self.assertRaises(ValueError):
                choose_active_price(prices, "Nos", self.today)

    def test_wrong_uom_fails(self):
        with self.assertRaises(ValueError):
            choose_active_price([{"uom": "Box", "price_list_rate": 7}], "Nos", self.today)

    def test_positive_quantity(self):
        self.assertEqual(positive_quantity("10"), Decimal("10"))
        for value in [0, -1, "NaN", "inf", None]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                positive_quantity(value)

    def test_tax_pending_draft_is_safe(self):
        assert_draft_safety({"docstatus": 0, "update_stock": 0, "is_pos": 0,
                             "taxes": [], "total_taxes_and_charges": 0})

    def test_draft_submit_stock_pos_tax_and_payment_fail(self):
        for unsafe in [{"docstatus": 1}, {"update_stock": 1}, {"is_pos": 1},
                       {"taxes": [{"charge_type": "Actual", "tax_amount": 10}]},
                       {"total_taxes_and_charges": 10}, {"paid_amount": 1},
                       {"advances": [{"allocated_amount": 1}]}]:
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                assert_draft_safety(unsafe)


    def test_draft_rejects_additional_billing_and_stock_state(self):
        for unsafe in (
            {"is_return": 1}, {"is_debit_note": 1}, {"return_against": "INV-1"},
            {"write_off_amount": "0.01"}, {"payments": [{"amount": 0}]},
            {"base_paid_amount": "0.01"}, {"base_write_off_amount": "0.01"},
            {"taxes_and_charges": "TEMPLATE"}, {"base_total_taxes_and_charges": "0.01"},
            {"items": [{"serial_and_batch_bundle": "BUNDLE-1"}]},
            {"packed_items": [{"item_code": "COMPONENT"}]},
        ):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                assert_draft_safety({"docstatus": 0, **unsafe})


class PrescriptionIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.encounter = {
            "patient": "P-1", "patient_name": "Corrected Name", "practitioner": "DR-1",
            "drug_prescription": [
                {"name": "RX-1", "drug_code": "MED", "dosage": "1", "period": "3d"},
                {"name": "RX-2", "drug_code": "MED"},
            ],
        }
        self.handoff = {
            "patient": "P-1", "patient_name": "Old Name", "practitioner": "DR-1",
            "items": [
                {"source_row": "RX-2", "medication_item": "MED", "dosage": ""},
                {"source_row": "RX-1", "medication_item": "MED", "dosage": "1", "period": "3d"},
            ],
        }

    def test_stable_ids_allow_name_correction_and_reordering(self):
        assert_source_prescription(self.encounter, self.handoff)

    def test_inpatient_and_mismatched_identity_fail(self):
        for change in ({"patient": "P-2"}, {"patient": None},
                       {"practitioner": "DR-2"}, {"inpatient_record": "IP-1"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                assert_source_prescription({**self.encounter, **change}, self.handoff)

    def test_missing_duplicate_altered_and_extra_handoff_rows_fail(self):
        first, second = self.handoff["items"]
        for items in ([], [first], [first, first], [first, second, first],
                      [first, {**second, "source_row": "RX-3"}],
                      [first, {**second, "source_row": None}],
                      [first, {**second, "medication_item": "OTHER"}],
                      [first, {**second, "dosage": "2"}],
                      [first, {**second, "period": "2d"}]):
            with self.subTest(items=items), self.assertRaises(ValueError):
                assert_source_prescription(self.encounter, {**self.handoff, "items": items})

    def test_missing_excluded_and_duplicate_source_rows_fail(self):
        first, second = self.encounter["drug_prescription"]
        for rows in ([], [first, first], [first, {**second, "name": None}],
                     [first, {**second, "drug_code": None}],
                     [first, second, {"name": "RX-3", "drug_code": "MED"}]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                assert_source_prescription({**self.encounter, "drug_prescription": rows}, self.handoff)

    def test_sharing_requires_all_three_settings(self):
        enabled = {"enabled": 1, "enable_rx_handoff": 1, "sharing_policy_approved": 1}
        self.assertTrue(handoff_sharing_enabled(enabled))
        for field in enabled:
            with self.subTest(field=field):
                self.assertFalse(handoff_sharing_enabled({**enabled, field: 0}))
                self.assertFalse(handoff_sharing_enabled({**enabled, field: "0"}))
                self.assertFalse(handoff_sharing_enabled({key: 1 for key in enabled if key != field}))

if __name__ == "__main__":
    unittest.main()
