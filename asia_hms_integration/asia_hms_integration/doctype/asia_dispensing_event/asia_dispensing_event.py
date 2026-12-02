import frappe
from frappe import _
from frappe.model.document import Document

from asia_hms_integration.dispensing_event import stock_voucher_identity


class ASIADispensingEvent(Document):
    def before_insert(self):
        if frappe.flags.get("asia_dispensing_event_insert") is not self:
            self.deny_change()

    def validate(self):
        if not self.is_new() or frappe.flags.get("asia_dispensing_event_insert") is not self:
            self.deny_change()
        expected = stock_voucher_identity(self.get("stock_voucher_type"), self.get("stock_voucher_name"))
        if self.get("stock_voucher_identity") != expected:
            self.deny_change()

    def deny_change(self, *args, **kwargs):
        frappe.throw(_("Dispensing events are retained as immutable audit records."), frappe.PermissionError)

    on_trash = before_rename = before_submit = before_cancel = deny_change
    before_update_after_submit = validate_share = deny_change
