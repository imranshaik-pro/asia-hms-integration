"""Mock storage around the real Stage A authorization and draft path."""
import importlib
import sys
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

from asia_hms_integration.hooks import doc_events


class Doc(SimpleNamespace):
    def get(self, field):
        return getattr(self, field, None)


class QueryDeadlockError(Exception):
    pass


class StageAIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2030, 1, 1)
        self.roles = ["ASIA Pharmacist"]
        self.encounter = Doc(name="E", company="Clinic", docstatus=1, patient="P", patient_name="Synthetic",
                             practitioner="Doctor", drug_prescription=[Doc(name="L", drug_code="ITEM")])
        row = Doc(source_row="L", medication_item="ITEM", quantity_to_dispense=2, quantity_needs_review=0,
                  reviewed_batch_no="B", reviewed_batch_expiry="2030-01-02")
        self.handoff = Doc(name="H", clinic_company="Clinic", pharmacy_company="Pharmacy", source_encounter="E",
                           patient="P", practitioner="Doctor", items=[row], status="Batch Data Reviewed",
                           quantity_reviewed_at=1, batch_reviewed_at=1, batch_stock_checked_at=1,
                           draft_sales_invoice=None, check_permission=Mock(), save=Mock(), add_comment=Mock())
        self.settings = Doc(enabled=1, enable_rx_handoff=1, sharing_policy_approved=1, clinic_company="Clinic",
                            pharmacy_company="Pharmacy", pharmacy_warehouse="W")
        self.flags = Doc()
        self.invoice = None
        self.origin = None
        self.batch = Mock(return_value=2)
        self.db = Mock(side_effect=self.read_value)
        frappe = Doc(
            _=lambda text: text, throw=self.reject, PermissionError=PermissionError,
            session=Doc(user="synthetic-pharmacist"), flags=self.flags, local=Doc(),
            db=Doc(get_value=self.db, db_type="mariadb", transaction_writes=0,
                   _disable_transaction_control=False, rollback=Mock()), QueryDeadlockError=QueryDeadlockError,
            whitelist=lambda **options: lambda fn: fn, get_roles=lambda user: self.roles,
            get_single=lambda doctype: self.settings, get_doc=self.read_doc, get_all=self.read_list,
        )
        with patch.dict(sys.modules, {
            "frappe": frappe,
            "frappe.utils": Doc(flt=float, nowdate=lambda: self.today.isoformat(),
                                getdate=date.fromisoformat, now_datetime=lambda: self.today),
            "erpnext.accounts.doctype.accounting_dimension.accounting_dimension": Doc(
                get_accounting_dimensions=lambda: ()
            ),
            "erpnext.stock.doctype.batch.batch": Doc(get_batch_qty=self.batch),
        }):
            self.service = importlib.import_module("asia_hms_integration.invoice_draft")

    @staticmethod
    def reject(message, exception=ValueError):
        raise exception(message)

    def read_value(self, doctype, key, field, **kwargs):
        values = {
            "Warehouse": "Pharmacy", "Patient": "CUSTOMER", "Customer": Doc(disabled=0),
            "Company": Doc(default_currency="INR", default_receivable_account="AR", default_income_account="Sales"),
            "Account": Doc(company="Pharmacy", disabled=0, is_group=0, root_type="Asset" if key == "AR" else "Income",
                           account_type="Receivable" if key == "AR" else ""),
            "Price List": Doc(enabled=1, selling=1, currency="INR"),
            "Item": Doc(disabled=0, is_stock_item=1, has_batch_no=1, has_expiry_date=1, stock_uom="Nos"),
            "UOM": 1, "Batch": Doc(item="ITEM", disabled=0, expiry_date="2030-01-02"),
            "Bin": Doc(actual_qty=3, reserved_qty=1),
        }
        if doctype == "ASIA Invoice Origin":
            return self.origin.sales_invoice if self.origin else None
        return values[doctype]

    def read_doc(self, doctype, name=None, **kwargs):
        if isinstance(doctype, dict):
            doc = Doc(**doctype)
            if doc.doctype == "Sales Invoice":
                doc.name = "INV"
                doc.net_total = 20
                doc.items = [Doc(**row, serial_and_batch_bundle=None) for row in doc.items]
                doc.insert = Mock()
                self.invoice = doc
            elif doc.doctype == "ASIA Invoice Origin":
                doc.insert = Mock()
                self.origin = doc
            else:
                raise AssertionError("Unexpected write target")
            return doc
        return {"ASIA Rx Handoff": self.handoff, "Patient Encounter": self.encounter,
                "Sales Invoice": self.invoice}[doctype]

    @staticmethod
    def read_list(doctype, **kwargs):
        return {"Cost Center": [Doc(name="PHARMACY")],
                "Item Price": [Doc(rate=10, price_list_rate=10, uom="Nos")]}[doctype]

    def test_reviewed_stock_creates_inert_draft_and_retry_reuses_origin(self):
        result = self.service.prepare_invoice_draft("H", 1)
        self.assertTrue(result["tax_review_pending"])
        for field in ("billing_authorized", "dispensing_authorized", "stock_reserved", "stock_deducted"):
            self.assertFalse(result[field])
        self.assertEqual((self.invoice.docstatus, self.invoice.update_stock, self.invoice.taxes), (0, 0, []))
        self.assertEqual(self.handoff.invoice_tax_review_pending, 1)
        self.assertEqual(self.origin.sales_invoice, "INV")
        self.batch.return_value = 0
        self.assertTrue(self.service.prepare_invoice_draft("H", 1)["already_created"])
        self.invoice.insert.assert_called_once()
        self.origin.insert.assert_called_once()
        self.handoff.save.assert_called_once()
        self.assertIsNone(self.flags.get("asia_invoice_insert_doc"))
        self.assertIsNone(self.flags.get("asia_origin_insert"))
        self.assertIsNone(self.flags.get("asia_handoff_service_write"))

    def test_changed_stock_rejects_new_invoice_before_write(self):
        self.batch.return_value = 1
        with self.assertRaisesRegex(ValueError, "Insufficient current batch stock"):
            self.service.prepare_invoice_draft("H", 1)
        self.assertIsNone(self.invoice)
        self.assertIsNone(self.origin)
        self.handoff.save.assert_not_called()

    def test_role_and_cancelled_encounter_reject_before_stock_or_write(self):
        self.roles = ["System Manager"]
        with self.assertRaises(PermissionError):
            self.service.prepare_invoice_draft("H", 1)
        self.db.assert_not_called()
        self.roles = ["ASIA Pharmacist"]
        self.encounter.docstatus = 2
        with self.assertRaisesRegex(ValueError, "submitted outpatient"):
            self.service.prepare_invoice_draft("H", 1)
        self.batch.assert_not_called()
        self.assertIsNone(self.invoice)

    def test_registered_submit_hook_rejects_inert_draft(self):
        self.service.prepare_invoice_draft("H", 1)
        hook = doc_events["Sales Invoice"]["before_submit"][0]
        self.assertEqual(hook, "asia_hms_integration.invoice_draft.block_linked_invoice_submission")
        with self.assertRaisesRegex(PermissionError, "submission is disabled"):
            getattr(self.service, hook.rsplit(".", 1)[-1])(self.invoice)

    def enable_invoice_rpc(self):
        self.service.frappe.local.request = Doc(
            method="POST", path="/api/method/asia_hms_integration.invoice_draft.prepare_invoice_draft",
        )

    @staticmethod
    def conflict(code):
        error = QueryDeadlockError()
        error.__cause__ = RuntimeError(code, "synthetic MariaDB error")
        return error

    def test_snapshot_conflict_restarts_and_reuses_competing_committed_draft(self):
        self.service.prepare_invoice_draft("H", 1)
        winner, invoice, origin = self.handoff, self.invoice, self.origin
        self.handoff = Doc(**vars(winner))
        self.handoff.draft_sales_invoice = None
        self.enable_invoice_rpc()
        locked_reads = 0

        def read_doc(doctype, name=None, **kwargs):
            nonlocal locked_reads
            if doctype == "ASIA Rx Handoff" and kwargs.get("for_update"):
                locked_reads += 1
                if locked_reads == 1:
                    self.assertIsNone(self.handoff.draft_sales_invoice)
                    raise self.conflict(1020)
            return self.read_doc(doctype, name, **kwargs)

        def rollback():
            self.handoff = winner

        with (patch.object(self.service.frappe, "get_doc", side_effect=read_doc) as read,
              patch.object(self.service.frappe.db, "rollback", side_effect=rollback) as restart,
              patch.object(self.service, "_authorize_draft", wraps=self.service._authorize_draft) as authorize):
            response = self.service.prepare_invoice_draft("H", 1)
        self.assertTrue(response["already_created"])
        self.assertEqual(response["name"], invoice.name)
        restart.assert_called_once_with()
        self.assertEqual(authorize.call_count, 2)
        self.assertEqual(locked_reads, 2)
        self.assertFalse(any(isinstance(call.args[0], dict) for call in read.call_args_list))
        invoice.insert.assert_called_once()
        origin.insert.assert_called_once()
        winner.save.assert_called_once()
        winner.add_comment.assert_called_once()

    def test_snapshot_conflict_reruns_role_validation(self):
        self.enable_invoice_rpc()
        self.service.frappe.db.rollback.side_effect = self.roles.clear
        with patch.object(self.service, "lock_prescription", side_effect=self.conflict(1020)) as lock:
            with self.assertRaises(PermissionError):
                self.service.prepare_invoice_draft("H", 1)
        lock.assert_called_once()
        self.service.frappe.db.rollback.assert_called_once_with()
        self.assertIsNone(self.invoice)

    def test_second_snapshot_conflict_propagates_without_retry(self):
        self.enable_invoice_rpc()
        first, second = self.conflict(1020), self.conflict(1020)
        with patch.object(self.service, "lock_prescription", side_effect=[first, second]) as lock:
            with self.assertRaises(QueryDeadlockError) as raised:
                self.service.prepare_invoice_draft("H", 1)
        self.assertIs(raised.exception, second)
        self.assertEqual(lock.call_count, 2)
        self.service.frappe.db.rollback.assert_called_once_with()
        self.assertIsNone(self.invoice)

    def test_other_codes_or_non_owned_transactions_are_not_restarted(self):
        db = self.service.frappe.db
        for code, rpc, writes, transaction_control_disabled in (
            (1213, True, 0, False), (1205, True, 0, False), (1020, False, 0, False),
            (1020, True, 1, False), (1020, True, 0, True),
        ):
            with self.subTest(code=code, rpc=rpc, writes=writes, disabled=transaction_control_disabled):
                if rpc:
                    self.enable_invoice_rpc()
                else:
                    self.service.frappe.local.request = None
                db.transaction_writes = writes
                db._disable_transaction_control = transaction_control_disabled
                error = self.conflict(code)
                with patch.object(self.service, "lock_prescription", side_effect=error) as lock:
                    with self.assertRaises(QueryDeadlockError) as raised:
                        self.service.prepare_invoice_draft("H", 1)
                self.assertIs(raised.exception, error)
                lock.assert_called_once()
                db.rollback.assert_not_called()

    def test_snapshot_conflict_after_lock_acquisition_is_not_restarted(self):
        self.enable_invoice_rpc()
        error = self.conflict(1020)
        with patch.object(self.service, "require_matching_origin", side_effect=error):
            with self.assertRaises(QueryDeadlockError) as raised:
                self.service.prepare_invoice_draft("H", 1)
        self.assertIs(raised.exception, error)
        self.service.frappe.db.rollback.assert_not_called()
