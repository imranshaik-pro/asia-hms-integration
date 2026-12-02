import frappe
from frappe import _
from frappe.model.document import Document


class ASIAInvoiceOrigin(Document):
    def validate(self):
        if (frappe.flags.get("asia_origin_insert") is not self or not self.is_new()
                or self.name != self.handoff):
            self.deny_change()

    def on_trash(self):
        self.deny_change()

    def before_rename(self, old, new, merge=False):
        self.deny_change()

    def deny_change(self):
        frappe.throw(_("Invoice origins are retained as immutable audit records."), frappe.PermissionError)
