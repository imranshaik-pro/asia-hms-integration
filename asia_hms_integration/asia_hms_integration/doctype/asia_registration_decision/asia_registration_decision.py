import frappe
from frappe.model.document import Document


class ASIARegistrationDecision(Document):
    def validate(self):
        if not self.is_new() or frappe.flags.get("asia_initial_release_insert") is not self:
            raise frappe.PermissionError("Retain immutable Stage A evidence.")

    def on_trash(self):
        raise frappe.PermissionError("Retain immutable Stage A evidence.")

    def before_rename(self, old, new, merge=False):
        raise frappe.PermissionError("Retain immutable Stage A evidence.")
