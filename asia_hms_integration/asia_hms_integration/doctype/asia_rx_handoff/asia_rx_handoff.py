import frappe
from frappe import _
from frappe.model.document import Document


class ASIARxHandoff(Document):
    """Pharmacist-facing minimal handoff; no automatic dispensing or invoicing."""

    def validate(self):
        if frappe.flags.get("asia_handoff_service_write") is self:
            return
        frappe.throw(
            _("Prescription handoffs are maintained by the encounter and pharmacy workflow."),
            frappe.PermissionError,
        )

    def on_trash(self):
        frappe.throw(_("Retain prescription handoffs for reconciliation."), frappe.PermissionError)

    def before_rename(self, old, new, merge=False):
        frappe.throw(_("Prescription handoffs cannot be renamed or merged."), frappe.PermissionError)

    def validate_share(self, share):
        frappe.throw(_("Prescription handoffs cannot be shared directly."), frappe.PermissionError)
