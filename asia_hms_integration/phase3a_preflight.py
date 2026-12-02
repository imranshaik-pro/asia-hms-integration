"""Admin-only inventory for legacy handoff grants. No remediation is performed."""

import frappe


def docshare_summary():
    if frappe.session.user != "Administrator":
        frappe.throw("Administrator reconciliation access required.", frappe.PermissionError)
    shares = frappe.get_all("DocShare", filters={"share_doctype": "ASIA Rx Handoff"},
                            fields=["everyone", "read", "write", "submit", "share"])
    return {
        "handoff_shares": len(shares),
        **{field: sum(bool(row.get(field)) for row in shares)
           for field in ("everyone", "read", "write", "submit", "share")},
    }
