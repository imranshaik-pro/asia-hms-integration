"""Exercise real batch review denial branches after locking the handoff."""

import importlib
import sys
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch


class ValidationError(Exception):
    pass


class BatchReviewDenialTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2030, 1, 2)
        self.rows = [{"row_name": "RX-ROW", "batch_no": "LOT", "observed_expiry": "2030-01-03"}]
        self.batch = SimpleNamespace(item="MED", disabled=0, expiry_date="2030-01-03")
        self.stock = Mock(return_value=1)
        self.handoff = SimpleNamespace(
            status="Quantity Reviewed",
            items=[SimpleNamespace(name="RX-ROW", medication_item="MED",
                                   quantity_to_dispense=2, quantity_needs_review=0)],
            save=Mock(), add_comment=Mock(),
        )
        frappe = SimpleNamespace(
            _=lambda text: text, throw=self.reject, whitelist=lambda **kwargs: lambda fn: fn,
            db=SimpleNamespace(get_value=self.read_value),
        )
        with patch.dict(sys.modules, {
            "frappe": frappe,
            "frappe.utils": SimpleNamespace(
                getdate=date.fromisoformat, nowdate=self.today.isoformat, now_datetime=Mock(),
            ),
            "erpnext.stock.doctype.batch.batch": SimpleNamespace(get_batch_qty=self.stock),
            "asia_hms_integration.api": SimpleNamespace(
                _require_roles=Mock(), _require_handoff_sharing=Mock(),
                _settings=lambda: SimpleNamespace(pharmacy_warehouse="WAREHOUSE"),
            ),
            "asia_hms_integration.handoff_transaction": SimpleNamespace(
                handoff_service_write=Mock(),
                lock_prescription=lambda *args: (SimpleNamespace(name="ENCOUNTER"), self.handoff),
            ),
        }):
            self.service = importlib.import_module("asia_hms_integration.batch_review")

    @staticmethod
    def reject(message):
        raise ValidationError(message)

    def read_value(self, doctype, *args, **kwargs):
        return {
            "Item": SimpleNamespace(disabled=0, is_stock_item=1, has_batch_no=1,
                                    has_expiry_date=1, stock_uom="Nos"),
            "UOM": 1, "Batch": self.batch,
        }[doctype]

    def assert_denial(self, expected):
        with self.assertRaisesRegex(ValidationError, expected):
            self.service.review_batch_data("HANDOFF", self.rows, "test batch", 1)
        self.assertEqual(self.handoff.status, "Quantity Reviewed")
        self.handoff.save.assert_not_called()
        self.handoff.add_comment.assert_not_called()

    def test_expired_batch_denied_before_reading_availability(self):
        self.batch.expiry_date = self.today.isoformat()
        self.rows[0]["observed_expiry"] = self.batch.expiry_date
        self.assert_denial("expires today or has already expired")
        self.stock.assert_not_called()

    def test_insufficient_batch_denied(self):
        self.assert_denial("Insufficient batch stock")
        self.stock.assert_called_once_with(batch_no="LOT", warehouse="WAREHOUSE", item_code="MED")

    def test_batch_for_another_item_denied(self):
        self.batch.item = "OTHER"
        self.assert_denial("belongs to another Item")
        self.stock.assert_not_called()

    def test_malformed_review_denied_after_handoff_lock(self):
        self.rows[0]["observed_expiry"] = "invalid"
        self.assert_denial("valid expiry date")
        self.stock.assert_not_called()
