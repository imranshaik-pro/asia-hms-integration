"""Opt-in Frappe request tests in a disposable bench process.

Run as a standalone Python process from the bench sites directory, using the
bench interpreter and ASIA_PHASE2A_STAGING_FIXTURES. The configured site_host
must be a local phase2b-*.test site with allow_tests enabled and independent
synthetic hook_actor, rollback, and rollback_after_backlink handoffs. No deployed app imports this file.
"""

import json
import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(os.environ.get("ASIA_PHASE2A_STAGING_FIXTURES"),
                     "No disposable staging fixture manifest supplied.")
class Phase2BRequestTransactions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture_file = Path(os.environ["ASIA_PHASE2A_STAGING_FIXTURES"])
        cls.fixtures = json.loads(fixture_file.read_text(encoding="utf-8"))
        cls.site = cls.fixtures["site_host"]
        if (cls.fixtures.get("synthetic_staging") is not True
                or not re.fullmatch(r"phase2b-[a-z0-9-]+[.]test", cls.site)):
            raise ValueError("A disposable phase2b-*.test site is required.")

        import frappe
        from frappe.app import application
        from werkzeug.test import Client

        cls.frappe = frappe
        frappe.init(site=cls.site)
        try:
            if not frappe.conf.allow_tests:
                raise ValueError("The disposable site must allow Frappe tests.")
            frappe.connect()
            from frappe.model.base_document import get_controller
            cls.invoice_type = get_controller("Sales Invoice")
            cls.handoff_type = get_controller("ASIA Rx Handoff")
            scenarios = ("hook_actor", "rollback", "rollback_after_backlink")
            if len({cls.fixtures["handoffs"][key] for key in scenarios}) != len(scenarios):
                raise ValueError("Each request test needs its own synthetic handoff.")
            for scenario in scenarios:
                handoff = cls.fixtures["handoffs"][scenario]
                if frappe.db.get_value("ASIA Rx Handoff", handoff, "status") != "Batch Data Reviewed":
                    raise ValueError("An independently reviewed synthetic handoff is required.")
                if frappe.db.get_value("ASIA Rx Handoff", handoff, "draft_sales_invoice"):
                    raise ValueError("Use an unused synthetic handoff.")
        finally:
            frappe.destroy()
        cls.client = Client(application)

    def post_draft(self, handoff):
        return self.client.post(
            "/api/method/asia_hms_integration.invoice_draft.prepare_invoice_draft",
            base_url="http://" + self.site,
            headers={"Authorization": "token " + self.fixtures["tokens"]["pharmacist"]},
            json={"handoff_name": handoff, "demo_acknowledged": 1},
        )

    def test_actor_is_preserved_in_native_after_insert(self):
        observed = []
        original = getattr(self.invoice_type, "after_insert", None)

        def after_insert(invoice):
            if original:
                original(invoice)
            observed.append((self.frappe.session.user, invoice.owner, invoice.modified_by))

        with patch.object(self.invoice_type, "after_insert", after_insert, create=True):
            response = self.post_draft(self.fixtures["handoffs"]["hook_actor"])
        self.assertEqual(response.status_code, 200)
        actor = self.fixtures["pharmacist_user"]
        self.assertNotEqual(actor, "Administrator")
        self.assertEqual(observed, [(actor, actor, actor)])

    def test_exception_after_native_insert_rolls_back_request(self):
        frappe = self.frappe
        original = getattr(self.invoice_type, "after_insert", None)
        marker = "Phase 2B disposable test failure after insert"
        observed_names = []

        def fail_after_insert(invoice):
            if original:
                original(invoice)
            observed_names.append(invoice.name)
            frappe.throw(marker)

        name = self.fixtures["handoffs"]["rollback"]
        with patch.object(self.invoice_type, "after_insert", fail_after_insert, create=True):
            response = self.post_draft(name)
        self.assertGreaterEqual(response.status_code, 400)
        self.assertIn(marker, response.get_data(as_text=True))
        self.assertEqual(len(observed_names), 1)

        self.assert_no_partial_writes(name, observed_names[0])

    def test_exception_after_comment_rolls_back_invoice_backlink_and_audit(self):
        original = self.handoff_type.add_comment
        name = self.fixtures["handoffs"]["rollback_after_backlink"]
        marker = "Phase 2B disposable test failure after comment"
        observed_names = []

        def fail_after_comment(handoff, *args, **kwargs):
            original(handoff, *args, **kwargs)
            if handoff.name == name:
                observed_names.append(handoff.draft_sales_invoice)
                self.frappe.throw(marker)

        with patch.object(self.handoff_type, "add_comment", fail_after_comment):
            response = self.post_draft(name)
        self.assertGreaterEqual(response.status_code, 400)
        self.assertIn(marker, response.get_data(as_text=True))
        self.assertEqual(len(observed_names), 1)
        self.assertTrue(observed_names[0])
        self.assert_no_partial_writes(name, observed_names[0])

    def assert_no_partial_writes(self, name, invoice_name):
        frappe = self.frappe
        # Reconnect after the WSGI request so the assertion uses a separate transaction.
        frappe.init(site=self.site)
        try:
            frappe.connect()
            self.assertFalse(frappe.db.exists("Sales Invoice", invoice_name))
            handoff = frappe.get_doc("ASIA Rx Handoff", name)
            self.assertFalse(handoff.draft_sales_invoice or handoff.invoice_snapshot_hash)
            self.assertFalse(frappe.db.exists("Comment", {
                "reference_doctype": "ASIA Rx Handoff", "reference_name": name,
                "content": ["like", "%" + invoice_name + "%"],
            }))
        finally:
            frappe.destroy()


if __name__ == "__main__":
    unittest.main()
