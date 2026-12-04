"""Verify native LAB-01 order creation in the disposable acceptance site."""

import json

import frappe


ENCOUNTER = "Patient Encounter"
ORDER = "Service Request"
TEMPLATE = "Lab Test Template"
OBSERVED_TABLES = (
    "Sample Collection", "Lab Test", "Observation", "Diagnostic Report",
    "ASIA Rx Handoff", "Sales Invoice", "ASIA Invoice Origin",
)


def run(site, fixtures, site_connection, insert, actor, rpc_request, required_message, inventory):
    with site_connection(site):
        source = frappe.get_doc(ENCOUNTER, frappe.db.get_value(
            "ASIA Rx Handoff", fixtures.handoffs["creation"][0], "source_encounter",
        ))
        patient = insert(
            "Patient", first_name="ASIA CI Laboratory Patient",
            sex=frappe.db.get_value("Patient", source.patient, "sex"),
        )
        physician, authorization = actor("lab-orderer", "Physician")
        department = insert("Medical Department", department="ASIA CI Laboratory")
        practitioner = insert(
            "Healthcare Practitioner", first_name="ASIA CI Laboratory Orderer",
            user_id=physician, department=department.name,
        )
        item = insert(
            "Item", item_code="ASIA-CI-LAB-ORDER", item_name="ASIA CI Laboratory Order",
            item_group=frappe.db.get_value("Item", fixtures.item, "item_group"), stock_uom="Nos",
            is_stock_item=0, is_sales_item=0,
        )
        template = insert(
            TEMPLATE, lab_test_name="ASIA CI Laboratory Order", lab_test_code=item.name,
            lab_test_group=item.item_group, department=department.name, item=item.name,
            link_existing_item=1, is_billable=0,
        )
        baseline = {doctype: frappe.db.count(doctype) for doctype in OBSERVED_TABLES}
        ledger = inventory()
        frappe.db.commit()

    draft = required_message(rpc_request(
        site, "frappe.client.insert", authorization,
        doc={
            "doctype": ENCOUNTER, "patient": patient.name, "company": fixtures.clinic,
            "practitioner": practitioner.name, "appointment_type": source.appointment_type,
            "lab_test_prescription": [{"lab_test_code": template.name}],
        },
    ), "LAB-01 physician encounter insert")
    assert draft["docstatus"] == 0
    with site_connection(site):
        assert frappe.db.count(ORDER, {"source_doc": ENCOUNTER, "order_group": draft["name"]}) == 0

    signed = required_message(rpc_request(
        site, "frappe.client.submit", authorization, doc=draft,
    ), "LAB-01 physician encounter submit")
    assert signed["name"] == draft["name"] and signed["docstatus"] == 1
    with site_connection(site):
        encounter = frappe.get_doc(ENCOUNTER, signed["name"])
        assert encounter.modified_by == physician and encounter.docstatus == 1
        assert (encounter.patient, encounter.company, encounter.practitioner) == (
            patient.name, fixtures.clinic, practitioner.name,
        )
        assert len(encounter.lab_test_prescription) == 1
        source_row = encounter.lab_test_prescription[0]
        assert source_row.lab_test_code == template.name and source_row.service_request
        orders = frappe.get_all(
            ORDER, filters={"source_doc": ENCOUNTER, "order_group": encounter.name}, pluck="name",
        )
        assert orders == [source_row.service_request]
        order = frappe.get_doc(ORDER, orders[0])
        assert order.docstatus == 1
        assert (order.patient, order.company, order.practitioner, order.template_dt, order.template_dn) == (
            patient.name, fixtures.clinic, practitioner.name, TEMPLATE, template.name,
        )
        assert {doctype: frappe.db.count(doctype) for doctype in OBSERVED_TABLES} == baseline
        assert inventory() == ledger

    # Aliases represent the fixture records verified above. Never log document IDs.
    print("Stage A native case LAB-01: " + json.dumps({"actor": "SYN-LAB-ORDERER-A", "outcome": "allow", "order": {
        "id": "SYN-LAB-ORDER-A", "patient": "SYN-LAB-PATIENT-A",
        "encounter": "SYN-LAB-ENCOUNTER-A", "clinic": "SYN-LAB-CLINIC-A",
        "collectedCount": 0, "releasedCount": 0,
    }}, sort_keys=True), flush=True)
