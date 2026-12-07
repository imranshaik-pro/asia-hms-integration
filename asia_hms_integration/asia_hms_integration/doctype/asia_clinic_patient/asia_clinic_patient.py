import hashlib
import json

import frappe
from frappe.model.document import Document


class ASIAClinicPatient(Document):
    """Retain one membership per clinic and Patient, with tracked active status."""

    def membership_name(self):
        pair = json.dumps([self.clinic, self.patient], separators=(",", ":")).encode()
        return hashlib.sha256(pair).hexdigest()

    def autoname(self):
        self.name = self.membership_name()

    def validate(self):
        if not self.clinic or not self.patient or self.name != self.membership_name():
            raise frappe.ValidationError("Clinic membership requires its canonical Patient and clinic key.")
        before = self.get_doc_before_save()
        if before and (before.clinic, before.patient) != (self.clinic, self.patient):
            raise frappe.PermissionError("Clinic membership endpoints are immutable.")
        company = frappe.get_doc("Company", self.clinic, for_update=True)
        company.check_permission("read")

    def on_trash(self):
        raise frappe.PermissionError("Deactivate clinic membership to preserve its history.")

    def before_rename(self, old, new, merge=False):
        raise frappe.PermissionError("Clinic membership cannot be renamed or merged.")
