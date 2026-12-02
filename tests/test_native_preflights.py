import unittest
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace as Row
from unittest.mock import Mock

import test_dispensing_delivery_bundle as delivery_fixture
import test_dispensing_quarantine_projection as quarantine_fixture
from asia_hms_integration.native_billing_preflight import preflight_delivery_invoice, resolve_patient_customer
from asia_hms_integration.native_encounter_source import validate_outpatient_source
from asia_hms_integration.native_quarantine_preflight import preflight_quarantine_intake


class NativePreflightTests(unittest.TestCase):
    def setUp(self):
        self.delivery = delivery_fixture.DeliveryBundleTests()
        self.delivery.setUp()
        self.fill = self.delivery.fill
        encounter = dict(name="E", patient="P", company="CLINIC", practitioner="DOCTOR",
                         docstatus=1, appointment="APT")
        appointment = dict(name="APT", patient="P", company="CLINIC", practitioner="DOCTOR", status="Open")
        row = Row(**vars(self.delivery.item), delivery_note="DN", dn_detail="DNI", rate="20.00", discount_percentage=0)
        invoice = Row(name="DRAFT-1", patient="P", customer="C", company="PHARMACY", currency="INR", update_stock=0,
                      docstatus=0, is_return=0, is_pos=0, items=[row], discount_amount=0,
                      additional_discount_percentage=0)
        self.state = Row(
            encounter=encounter, appointment=appointment, delivery=self.delivery.delivery, invoice=invoice,
            patient=Row(name="P", customer="C", status="Active"),
            customer=Row(name="C", disabled=0, is_internal_customer=0),
            linked_patients=("P",), eligible_companies={"PHARMACY"},
            row_sources={"DNI": "L1"}, bundles={"SABB": self.delivery.bundle},
            approved_factors=self.delivery.factors, approved_prices={"DNI": ("20", "0")},
            owned_draft_name="DRAFT-1", competing_invoice_names=(), owned_fill=self.fill,
            owned_voucher=("Delivery Note", "DN"),
        )
        self.reader = Row(authorize=Mock(), transaction=nullcontext,
                          read_locked_snapshot=Mock(return_value=self.state))

    def test_outpatient_provenance_rejects_cross_patient_and_inpatient_sources(self):
        check = lambda: validate_outpatient_source(self.state.encounter, patient="P", clinic_company="CLINIC",
                                                  appointment=self.state.appointment)
        check()
        self.state.appointment["patient"] = "OTHER"
        with self.assertRaisesRegex(ValueError, "appointment"):
            check()
        self.state.encounter["inpatient_record"] = "IPD"
        with self.assertRaisesRegex(ValueError, "outpatient"):
            check()

    def test_customer_link_rejects_ambiguity_reassignment_and_out_of_company(self):
        patient, customer = self.state.patient, self.state.customer
        for linked, companies, candidate in (
            (("P", "OTHER"), {"PHARMACY"}, customer),
            (("P",), {"OTHER"}, customer),
            (("P",), {"PHARMACY"}, Row(name="NEW", disabled=0, is_internal_customer=0)),
        ):
            with self.assertRaises(ValueError):
                resolve_patient_customer(patient, candidate, patient_id="P", company="PHARMACY",
                                         linked_patients=linked, eligible_companies=companies)

    def test_owned_draft_is_reused_and_competing_invoice_or_price_is_rejected(self):
        self.assertEqual(preflight_delivery_invoice(self.fill, "DN", self.reader), "DRAFT-1")
        self.state.competing_invoice_names = ("OTHER",)
        with self.assertRaisesRegex(ValueError, "competing"):
            preflight_delivery_invoice(self.fill, "DN", self.reader)
        self.state.competing_invoice_names = ()
        self.state.invoice.items[0].rate = "19.99"
        with self.assertRaisesRegex(ValueError, "pricing"):
            preflight_delivery_invoice(self.fill, "DN", self.reader)

    def test_billing_rejects_unowned_voucher_or_draft(self):
        self.state.owned_voucher = ("Delivery Note", "OTHER")
        with self.assertRaisesRegex(ValueError, "voucher ownership"):
            preflight_delivery_invoice(self.fill, "DN", self.reader)
        self.state.owned_voucher = ("Delivery Note", "DN")
        self.state.invoice.name = "OTHER"
        with self.assertRaisesRegex(ValueError, "invoice ownership"):
            preflight_delivery_invoice(self.fill, "DN", self.reader)

    def test_billing_authorization_precedes_snapshot(self):
        self.reader.authorize.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            preflight_delivery_invoice(self.fill, "DN", self.reader)
        self.reader.read_locked_snapshot.assert_not_called()

    def test_quarantine_enforces_trusted_configuration_history_and_idempotency(self):
        fixture = quarantine_fixture.QuarantineProjectionTests()
        fixture.setUp()
        claim = fixture.claim
        state = Row(
            original=Row(identity=claim.original, scope=claim.scope, voucher=claim.original_voucher,
                         voucher_submitted=True, allocations=claim.allocations),
            quarantine_policy=Row(enabled=True, company="PHARMACY", warehouse="QUARANTINE"),
            return_history=(), delivery=fixture.original, draft=fixture.draft, rows=(fixture.row,),
        )
        self.reader.read_locked_snapshot.return_value = state
        self.assertIsNone(preflight_quarantine_intake(claim, self.reader))
        record = Row(claim=claim, name="RETURN", voucher=None)
        state.return_history = (record,)
        self.assertEqual(preflight_quarantine_intake(claim, self.reader), "RETURN")
        with self.assertRaisesRegex(ValueError, "exceeds"):
            preflight_quarantine_intake(replace(claim, request_key="OTHER"), self.reader)
        with self.assertRaisesRegex(ValueError, "conflicts"):
            preflight_quarantine_intake(replace(claim, reason="Changed"), self.reader)
        state.quarantine_policy.company = "OTHER"
        with self.assertRaisesRegex(ValueError, "configuration"):
            preflight_quarantine_intake(claim, self.reader)
