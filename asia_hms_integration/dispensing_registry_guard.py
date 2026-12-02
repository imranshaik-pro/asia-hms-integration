"""Document lifecycle guards for the dormant dispensing registry models."""

import frappe
from frappe.model.document import Document


class DormantDispensingDocument(Document):
    def deny_change(self, *args, **kwargs):
        frappe.throw("Dispensing registry records are immutable and provisioning is dormant.",
                     frappe.PermissionError)

    before_insert = before_validate = validate = deny_change
    on_trash = before_rename = validate_share = deny_change
    before_submit = before_cancel = before_update_after_submit = deny_change
