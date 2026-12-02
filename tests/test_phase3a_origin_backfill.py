"""Offline checks for the legacy origin registration patch."""
import importlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from invoice_draft_snapshot import _digest, _legacy_snapshot, assert_snapshot_matches, snapshot_hash
from test_invoice_draft_snapshot import make_invoice


ORIGIN = "ASIA Invoice Origin"
WARNING = "DEMO STAGE A"


def throw_validation_error(message):
    raise ValueError(message)


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.links = []
        self.invoices = {}
        self.origins = {}
        self.frappe = Mock(spec_set=["get_all", "get_doc", "db", "throw"])
        self.frappe.db = Mock(spec_set=["exists"])
        self.frappe.get_all.side_effect = self.get_all
        self.frappe.get_doc.side_effect = lambda doctype, name: self.invoices[name]
        self.frappe.db.exists.return_value = True
        self.frappe.throw.side_effect = throw_validation_error
        self.write = Mock(side_effect=self.origins.__setitem__)
        self.safety = Mock()
        modules = {
            "frappe": self.frappe,
            "erpnext.accounts.doctype.accounting_dimension.accounting_dimension": SimpleNamespace(
                get_accounting_dimensions=lambda: ()
            ),
            "asia_hms_integration.invoice_draft": SimpleNamespace(STAGE_A_WARNING=WARNING),
            "asia_hms_integration.invoice_draft_snapshot": SimpleNamespace(
                assert_snapshot_matches=assert_snapshot_matches
            ),
            "asia_hms_integration.invoice_draft_validation": SimpleNamespace(assert_draft_safety=self.safety),
            "asia_hms_integration.invoice_origin": SimpleNamespace(DOCTYPE=ORIGIN, record_origin=self.write),
        }
        with patch.dict(sys.modules, modules):
            backfill = importlib.import_module("asia_hms_integration.phase3a_origin_backfill")
        self.execute = backfill.execute
        self.summary = backfill.legacy_origin_summary

    def get_all(self, doctype, **kwargs):
        if doctype == "ASIA Rx Handoff":
            return self.links
        if doctype == "Sales Invoice":
            return list(self.invoices)
        if doctype == ORIGIN:
            return [SimpleNamespace(name=name, sales_invoice=invoice) for name, invoice in self.origins.items()]
        raise AssertionError(doctype)

    def add_invoice(self, suffix, *, legacy=False):
        fields = make_invoice()
        fields.update(name="INV-" + suffix, patient="SYNTHETIC-PATIENT", docstatus=0, remarks=WARNING)
        invoice = SimpleNamespace(**fields, get=fields.get)
        self.invoices[invoice.name] = invoice
        link = SimpleNamespace(
            name="RX-" + suffix,
            draft_sales_invoice=invoice.name,
            pharmacy_company=invoice.company,
            patient=invoice.patient,
            invoice_tax_review_pending=1,
            invoice_snapshot_hash=_digest(_legacy_snapshot(fields)) if legacy else snapshot_hash(fields),
        )
        self.links.append(link)
        return link

    def test_registers_both_snapshot_versions_and_retries_without_writes(self):
        self.add_invoice("V1", legacy=True)
        self.add_invoice("V2")
        self.frappe.db.exists.return_value = False
        self.assertEqual(self.summary(), {"linked_drafts": 2, "registered_origins": 0, "pending_origins": 2})
        self.write.assert_not_called()
        self.frappe.db.exists.return_value = True
        self.execute()
        self.assertEqual(self.origins, {"RX-V1": "INV-V1", "RX-V2": "INV-V2"})
        self.assertEqual(self.summary(), {"linked_drafts": 2, "registered_origins": 2, "pending_origins": 0})
        self.write.reset_mock()
        self.execute()
        self.write.assert_not_called()

    def test_later_bad_snapshot_leaves_earlier_link_unwritten(self):
        self.add_invoice("VALID")
        bad = self.add_invoice("BAD")
        bad.invoice_snapshot_hash = "0" * 64
        with self.assertRaises(ValueError) as rejection:
            self.execute()
        self.write.assert_not_called()
        self.assertEqual(self.origins, {})
        self.assertRegex(str(rejection.exception), "integrity")

    def test_conflicting_existing_origin_leaves_links_unwritten(self):
        self.add_invoice("VALID")
        self.origins["RX-VALID"] = "INV-OTHER"
        with self.assertRaises(ValueError) as rejection:
            self.execute()
        self.write.assert_not_called()
        self.assertEqual(self.origins, {"RX-VALID": "INV-OTHER"})
        self.assertRegex(str(rejection.exception), "reconciliation")
