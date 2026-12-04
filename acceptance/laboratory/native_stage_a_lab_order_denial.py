"""Check the direct-write portion of LAB-02 without claiming UI coverage."""

import frappe


TABLES = ("Patient Encounter", "Service Request", "Sample Collection", "Lab Test",
          "Observation", "Diagnostic Report", "Sales Invoice", "ASIA Rx Handoff")


def run(site, fixtures, site_connection, insert, rpc_request, inventory):
    with site_connection(site):
        source_name = frappe.db.get_value(
            "ASIA Rx Handoff", fixtures.handoffs["creation"][0], "source_encounter",
        )
        source = frappe.get_doc("Patient Encounter", source_name)
        item = insert("Item", item_code="ASIA-CI-LAB-DENIAL", item_name="ASIA CI Laboratory Denial",
                      item_group=frappe.db.get_value("Item", fixtures.item, "item_group"),
                      stock_uom="Nos", is_stock_item=0, is_sales_item=0)
        department = insert("Medical Department", department="ASIA CI Laboratory Denial")
        template = insert("Lab Test Template", lab_test_name="ASIA CI Laboratory Denial",
                          lab_test_code=item.name, lab_test_group=item.item_group, department=department.name, item=item.name,
                          link_existing_item=1, is_billable=0)
        document = {
            "doctype": "Service Request", "patient": source.patient, "company": fixtures.clinic,
            "practitioner": source.practitioner, "source_doc": "Patient Encounter",
            "order_group": source.name, "template_dt": "Lab Test Template",
            "template_dn": template.name,
        }
        records = {doctype: frappe.db.count(doctype) for doctype in TABLES}
        source_before = source.as_dict()
        stock_before = inventory()
        frappe.db.commit()

    status, payload = rpc_request(site, "frappe.client.insert", fixtures.outsider_auth, doc=document)
    assert status == 403 and payload.get("exc_type") == "PermissionError", (
        f"LAB-02 direct order RPC expected a native permission denial, received HTTP {status}"
    )
    with site_connection(site):
        assert {doctype: frappe.db.count(doctype) for doctype in TABLES} == records
        assert frappe.get_doc("Patient Encounter", source_name).as_dict() == source_before
        assert inventory() == stock_before

    print("PASS partial LAB-02 direct-write denial: HTTP 403; no observed clinical or ledger writes.", flush=True)
