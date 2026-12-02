"""Restrict standard handoff document and list access without granting roles."""

import frappe

from asia_hms_integration.handoff_policy import handoff_sharing_enabled


def _access_scope(user):
    roles = frappe.get_roles(user)
    if user == "Administrator" or "System Manager" in roles:
        return True, None
    if "ASIA Pharmacist" in roles:
        settings = frappe.get_single("ASIA Integration Settings")
        if handoff_sharing_enabled(settings) and settings.clinic_company and settings.pharmacy_company:
            return True, settings
    return False, None


def handoff_query(user=None, doctype=None):
    allowed, settings = _access_scope(user or frappe.session.user)
    if not allowed:
        return "1=0"
    if settings is None:
        return ""
    clinic = frappe.db.escape(settings.clinic_company)
    pharmacy = frappe.db.escape(settings.pharmacy_company)
    return (
        f"(`tabASIA Rx Handoff`.`clinic_company` = {clinic} AND "
        f"`tabASIA Rx Handoff`.`pharmacy_company` = {pharmacy})"
    )


def handoff_permission(doc, ptype=None, user=None, debug=False):
    if ptype not in ("read", "select", "print", "report"):
        return False
    allowed, settings = _access_scope(user or frappe.session.user)
    if not allowed:
        return False
    return settings is None or (
        doc.clinic_company == settings.clinic_company
        and doc.pharmacy_company == settings.pharmacy_company
    )
