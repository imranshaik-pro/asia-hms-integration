"""Opt-in HTTP integration tests for an isolated Frappe staging site.

Run from an authorized host with an existing Python runtime:
    python -B tests/phase2a_staging_integration.py

Set ASIA_PHASE2A_STAGING_FIXTURES to a local JSON manifest outside the repo.
Use a disposable staging clone and synthetic fixtures only. The manifest must
set synthetic_staging to true and provide url, site_host, and tokens (Frappe
API tokens, without the token prefix) for pharmacist, outsider, observer, and
canceller. Use distinct, disposable handoffs in the handoffs mapping for
authorized, cross_company, unreadable, concurrent, and cancel_race.
Provide cancel_encounter for the cancel_race fixture. The observer needs read
access to the tested DocTypes and Sales Invoice Submit access. The canceller
needs encounter Cancel access. Provide authorized_invoice with the expected
customer, set_warehouse, and item rates (rates in reviewed row order).

Run fault injection and hook-time identity in phase2b_inprocess_integration.py.
Run without unrelated staging activity because ledger counts are compared site-wide.
Phase 2B also requires fixture_bins (Bin names) and fixture_ledger_filters
(one set of Frappe filters per LEDGERS DocType, identifying synthetic entries).
"""

import json
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


DRAFT_METHOD = "asia_hms_integration.invoice_draft.prepare_invoice_draft"
LEDGERS = ("GL Entry", "Stock Ledger Entry", "Payment Ledger Entry",
           "Stock Reservation Entry", "Serial and Batch Bundle")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Phase2AStagingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        manifest = os.environ.get("ASIA_PHASE2A_STAGING_FIXTURES")
        if not manifest:
            raise unittest.SkipTest("No isolated staging fixture manifest supplied.")
        cls.config = json.loads(Path(manifest).read_text(encoding="utf-8"))
        url = urlsplit(cls.config["url"])
        if (cls.config.get("synthetic_staging") is not True or url.scheme not in ("http", "https")
                or not url.hostname or url.username or url.password or url.path not in ("", "/")
                or url.query or url.fragment):
            raise ValueError("Supply an explicitly authorized synthetic staging origin.")
        names = cls.config["handoffs"].values()
        if len(set(names)) != len(names):
            raise ValueError("Use a separate synthetic handoff for each scenario.")

    def request(self, actor, path, payload=None):
        headers = {"Accept": "application/json", "Host": self.config["site_host"]}
        if actor:
            headers["Authorization"] = "token " + self.config["tokens"][actor]
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        req = Request(self.config["url"].rstrip("/") + path, data=data, headers=headers)
        try:
            with build_opener(NoRedirect()).open(req, timeout=60) as response:
                return response.status, json.load(response)
        except HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def draft(self, fixture, actor="pharmacist", **overrides):
        return self.request(actor, "/api/method/" + DRAFT_METHOD, {
            "handoff_name": self.config["handoffs"][fixture], "demo_acknowledged": 1,
            **overrides,
        })

    def document(self, doctype, name):
        path = "/api/resource/" + quote(doctype, safe="") + "/" + quote(name, safe="")
        status, body = self.request("observer", path)
        self.assertEqual(status, 200)
        return body["data"]

    def handoff(self, fixture):
        return self.document("ASIA Rx Handoff", self.config["handoffs"][fixture])

    def count(self, doctype, filters=None):
        params = urlencode({"doctype": doctype, "filters": json.dumps(filters or {})})
        status, body = self.request("observer", "/api/method/frappe.client.get_count?" + params)
        self.assertEqual(status, 200)
        return body["message"]

    def invoice_count(self, fixture):
        return self.count("Sales Invoice", {
            "remarks": ["like", "%Source handoff: " + self.config["handoffs"][fixture] + ".%"],
        })

    def expect_denied(self, result):
        status, body = result
        self.assertIn(status, (401, 403, 417))
        message = body.get("message")
        if isinstance(message, dict):
            self.assertNotIn("name", message)

    def test_permissions_and_caller_overrides(self):
        self.expect_denied(self.draft("authorized", None))
        self.expect_denied(self.draft("authorized", "outsider"))
        self.expect_denied(self.draft("cross_company"))
        self.expect_denied(self.draft("unreadable"))
        self.expect_denied(self.draft("authorized", demo_acknowledged=0))
        status, body = self.draft("authorized", company="OTHER", customer="OTHER",
                                  set_warehouse="OTHER", selling_price_list="OTHER",
                                  taxes=[{}], update_stock=1, docstatus=1, items=[{"rate": 1}])
        # Frappe can discard unknown RPC arguments before calling the endpoint.
        if status == 200:
            invoice = self.document("Sales Invoice", body["message"]["name"])
            self.assertEqual(invoice["company"], self.handoff("authorized")["pharmacy_company"])
            self.assertEqual(invoice["selling_price_list"], "Standard Selling")
            expected = self.config["authorized_invoice"]
            self.assertEqual(invoice["customer"], expected["customer"])
            self.assertEqual(invoice["set_warehouse"], expected["set_warehouse"])
            self.assertEqual([row["rate"] for row in invoice["items"]], expected["rates"])
            self.assertEqual(invoice["docstatus"], 0)
            self.assertFalse(invoice.get("update_stock") or invoice.get("taxes"))
        else:
            self.assertIn(status, (400, 417))
        for fixture in ("cross_company", "unreadable"):
            self.assertFalse(self.handoff(fixture).get("draft_sales_invoice"))
            self.assertEqual(self.invoice_count(fixture), 0)
        status, _ = self.request("pharmacist", "/api/resource/Sales%20Invoice", {"customer": "OTHER"})
        self.assertEqual(status, 403)

    def test_generic_handoff_permissions(self):
        resource = "/api/resource/ASIA%20Rx%20Handoff"
        allowed = self.config["handoffs"]["authorized"]
        forbidden = self.config["handoffs"]["cross_company"]
        for actor, name in (("outsider", allowed), ("pharmacist", forbidden)):
            path = resource + "/" + quote(name, safe="")
            with self.subTest(actor=actor):
                self.expect_denied(self.request(actor, path))
                api_v2 = "/api/v2/document/ASIA%20Rx%20Handoff"
                self.expect_denied(self.request(actor, api_v2 + "/" + quote(name, safe="")))
                v2_filters = urlencode({"filters": json.dumps({"name": name})})
                status, body = self.request(actor, api_v2 + "?" + v2_filters)
                if status == 200:
                    self.assertEqual(body["data"], [])
                else:
                    self.expect_denied((status, body))
                desk = urlencode({"doctype": "ASIA Rx Handoff", "name": name})
                self.expect_denied(self.request(actor, "/api/method/frappe.desk.form.load.getdoc?" + desk))
                filters = urlencode({"filters": json.dumps({"name": name})})
                status, body = self.request(actor, resource + "?" + filters)
                if status == 200:
                    self.assertEqual(body["data"], [])
                else:
                    self.expect_denied((status, body))
                report = urlencode({"doctype": "ASIA Rx Handoff",
                                    "fields": json.dumps(["name"]), "filters": json.dumps({"name": name})})
                status, body = self.request(actor, "/api/method/frappe.desk.reportview.get?" + report)
                if status == 200:
                    self.assertNotIn(name, json.dumps(body.get("message")))
                else:
                    self.expect_denied((status, body))
        self.assertEqual(self.request("pharmacist", resource + "/" + quote(allowed, safe=""))[0], 200)

    def fixture_inventory(self):
        result = {"bins": [self.document("Bin", name) for name in self.config["fixture_bins"]]}
        for doctype in LEDGERS:
            filters = self.config["fixture_ledger_filters"][doctype]
            params = urlencode({"filters": json.dumps(filters), "fields": json.dumps(["*"]),
                                "limit_page_length": 0, "order_by": "name asc"})
            path = "/api/resource/" + quote(doctype, safe="") + "?" + params
            status, body = self.request("observer", path)
            self.assertEqual(status, 200)
            result[doctype] = body["data"]
        return result

    def test_concurrent_draft_identity_submission_and_ledgers(self):
        before = {doctype: self.count(doctype) for doctype in LEDGERS}
        fixture_before = self.fixture_inventory()
        barrier = threading.Barrier(2, timeout=10)

        def create():
            barrier.wait()
            return self.draft("concurrent")

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(create) for _ in range(2)]
            results = [attempt.result() for attempt in attempts]
        for status, _ in results:
            self.assertEqual(status, 200)
        drafts = [body["message"] for _, body in results]
        self.assertEqual(drafts[0]["name"], drafts[1]["name"])
        self.assertEqual(sum(not draft["already_created"] for draft in drafts), 1)
        self.assertEqual(self.invoice_count("concurrent"), 1)
        name = drafts[0]["name"]
        status, actor = self.request("pharmacist", "/api/method/frappe.auth.get_logged_user")
        self.assertEqual(status, 200)
        invoice = self.document("Sales Invoice", name)
        self.assertEqual(invoice["owner"], actor["message"])
        self.assertEqual(invoice["modified_by"], actor["message"])
        self.assertEqual(self.handoff("concurrent")["invoice_drafted_by"], actor["message"])
        self.assertTrue(self.handoff("concurrent")["invoice_tax_review_pending"])
        self.assertTrue(all(row["owner"] == actor["message"] for row in invoice["items"]))
        self.assertEqual(invoice["docstatus"], 0)
        for field in ("update_stock", "is_pos", "taxes", "payments", "advances"):
            self.assertFalse(invoice.get(field), field)
        status, response = self.request("observer", "/api/method/frappe.client.submit",
                                        {"doc": invoice})
        self.assertNotEqual(status, 200)
        evidence = json.dumps(response)
        self.assertTrue("Stage B" in evidence or "must remain a draft" in evidence)
        self.assertEqual({doctype: self.count(doctype) for doctype in LEDGERS}, before)
        handoff_name = self.config["handoffs"]["concurrent"]
        for doctype, docname in (("Sales Invoice", name), ("ASIA Rx Handoff", handoff_name)):
            with self.subTest(doctype=doctype):
                self.expect_denied(self.request("observer", "/api/method/frappe.client.delete",
                                                {"doctype": doctype, "name": docname}))
                self.expect_denied(self.request("observer", "/api/method/frappe.client.rename_doc", {
                    "doctype": doctype, "old_name": docname, "new_name": docname + "-blocked",
                }))
        self.assertEqual(self.handoff("concurrent")["draft_sales_invoice"], name)
        self.assertEqual(self.fixture_inventory(), fixture_before)

    def test_encounter_cancel_racing_draft(self):
        barrier = threading.Barrier(2, timeout=10)

        def cancel():
            barrier.wait()
            return self.request("canceller", "/api/method/frappe.client.cancel", {
                "doctype": "Patient Encounter", "name": self.config["cancel_encounter"],
            })

        def create():
            barrier.wait()
            return self.draft("cancel_race")

        with ThreadPoolExecutor(max_workers=2) as pool:
            cancel_request = pool.submit(cancel)
            draft_request = pool.submit(create)
            self.assertEqual(cancel_request.result()[0], 200)
            draft_status, _ = draft_request.result()
        handoff = self.handoff("cancel_race")
        self.assertEqual(handoff["status"], "Review Required")
        self.assertNotEqual(self.draft("cancel_race")[0], 200)
        self.assertEqual(self.invoice_count("cancel_race"), int(draft_status == 200))
        if handoff.get("draft_sales_invoice"):
            self.assertEqual(self.document("Sales Invoice", handoff["draft_sales_invoice"])["docstatus"], 0)


if __name__ == "__main__":
    unittest.main()
