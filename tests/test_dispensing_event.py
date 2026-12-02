import importlib
import sys
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

from asia_hms_integration.dispensing_request_validation import DispensingRequest


class EventPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.request = DispensingRequest("H1", "R1", "E1", "L1", "I1", "B1", "W1", "pharmacist", ".2")
        self.flags = SimpleNamespace(asia_dispensing_event_insert=None)
        self.flags.get = lambda key: getattr(self.flags, key, None)
        self.frappe = SimpleNamespace(
            session=SimpleNamespace(user="pharmacist"), get_roles=Mock(return_value=["ASIA Pharmacist"]),
            flags=self.flags, PermissionError=PermissionError, throw=self.raise_error, _=lambda text: text,
            db=SimpleNamespace(get_value=Mock(return_value=SimpleNamespace(name="DN-1", docstatus=1))), get_doc=Mock(),
        )
        with patch.dict(sys.modules, {
            "frappe": self.frappe, "frappe.model.document": SimpleNamespace(Document=object),
        }):
            self.service = importlib.import_module("asia_hms_integration.dispensing_event")
            controller = importlib.import_module(
                "asia_hms_integration.asia_hms_integration.doctype.asia_dispensing_event.asia_dispensing_event"
            )
        self.event = controller.ASIADispensingEvent()
        self.event.name = "EVENT-1"
        self.event.is_new = Mock(return_value=True)
        self.event.get = Mock(return_value=None)
        self.event.insert = Mock(side_effect=self.insert)
        self.frappe.get_doc.side_effect = self.build_event

    @staticmethod
    def raise_error(message, exception):
        raise exception(message)

    def insert(self, **kwargs):
        self.event.before_insert()
        self.event.validate()

    def build_event(self, fields):
        self.event.get.side_effect = fields.get
        return self.event

    def record(self, request=None, uom="Nos", voucher_type="Delivery Note", voucher_name="DN-1"):
        return self.service.record_locked_dispensing_event(
            request or self.request, uom, voucher_type=voucher_type, voucher_name=voucher_name
        )

    def test_creates_immutable_event_with_current_submitted_voucher_read(self):
        self.assertEqual(self.record(), "EVENT-1")
        fields = self.frappe.get_doc.call_args.args[0]
        self.assertEqual(fields["quantity"], "2e-1")
        self.assertEqual(fields["pharmacist"], "pharmacist")
        self.assertEqual(fields["stock_voucher_identity"],
                         self.service.stock_voucher_identity("Delivery Note", "DN-1"))
        self.assertTrue(self.frappe.db.get_value.call_args.kwargs["for_update"])
        self.event.insert.assert_called_once_with(ignore_permissions=True)
        self.assertIsNone(self.flags.asia_dispensing_event_insert)

    def test_decimal_equivalent_payload_and_distinct_voucher_identity(self):
        self.record()
        first = self.frappe.get_doc.call_args.args[0]
        self.frappe.db.get_value.return_value.name = "DN-2"
        self.record(replace(self.request, quantity=".200"), voucher_name="DN-2")
        second = self.frappe.get_doc.call_args.args[0]
        self.assertEqual(first["payload_hash"], second["payload_hash"])
        self.assertEqual(first["request_identity"], second["request_identity"])
        self.assertNotEqual(first["stock_voucher_identity"], second["stock_voucher_identity"])

    def test_unauthorized_actor_rejected_before_reads_or_writes(self):
        self.frappe.get_roles.return_value = ["System Manager"]
        with self.assertRaises(PermissionError):
            self.record()
        self.frappe.db.get_value.assert_not_called()
        self.frappe.get_doc.assert_not_called()

    def test_missing_draft_and_nonstock_vouchers_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "canonical stock voucher"):
            self.record(voucher_name="")
        self.frappe.db.get_value.return_value = SimpleNamespace(name="DN-1", docstatus=0)
        with self.assertRaisesRegex(ValueError, "submitted stock-posting"):
            self.record()
        self.frappe.db.get_value.return_value = SimpleNamespace(name="INV-1", docstatus=1, update_stock=0)
        with self.assertRaisesRegex(ValueError, "submitted stock-posting"):
            self.record(voucher_type="Sales Invoice", voucher_name="INV-1")
        self.frappe.get_doc.assert_not_called()

    def test_direct_creation_mutation_and_unbound_voucher_are_denied(self):
        with self.assertRaises(PermissionError):
            self.event.before_insert()
        self.flags.asia_dispensing_event_insert = self.event
        self.event.is_new.return_value = False
        with self.assertRaises(PermissionError):
            self.event.validate()
        self.event.is_new.return_value = True
        fields = dict(stock_voucher_type="Delivery Note", stock_voucher_name="DN-1",
                      stock_voucher_identity="wrong")
        self.event.get.side_effect = fields.get
        with self.assertRaises(PermissionError):
            self.event.validate()
        for method in (self.event.on_trash, self.event.before_rename, self.event.before_submit,
                       self.event.before_cancel, self.event.validate_share, self.event.before_update_after_submit):
            with self.subTest(method=method), self.assertRaises(PermissionError):
                method()

    def test_insert_failure_propagates_and_restores_previous_context(self):
        previous = object()
        self.flags.asia_dispensing_event_insert = previous
        self.event.insert.side_effect = RuntimeError("injected insert failure")
        with self.assertRaisesRegex(RuntimeError, "injected"):
            self.record()
        self.assertIs(self.flags.asia_dispensing_event_insert, previous)
