"""Default-disabled native consultation invoice preparation."""

from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

import frappe

from asia_hms_integration.initial_release_stores import ORIGIN
from asia_hms_integration.native_initial_release import PreparationRecovery, prepare_native_consultation


ROLE = "ASIA Consultation Draft Preparer"
GUARD = "asia_hms_integration.initial_release_hooks.guard_consultation_invoice"


class ConsultationPolicy:
    def __init__(self, config, company):
        self.config = config
        self.company = company

    @staticmethod
    def _grant(actor, doctype, name):
        return frappe.db.get_value(
            "User Permission", {"user": actor, "allow": doctype, "for_value": name,
                                "applicable_for": doctype, "apply_to_all_doctypes": 0},
            "name", for_update=True,
        )

    def can_prepare(self, actor, company):
        if company != self.company or company != self.config.get("company"):
            return False
        if frappe.db.get_value("User", actor, "enabled", for_update=True) != 1:
            return False
        return bool(frappe.db.get_value(
            "Has Role", {"parent": actor, "parenttype": "User", "parentfield": "roles", "role": ROLE},
            "name", for_update=True,
        ) and self._grant(actor, "Company", company))

    def draft_guard_verified(self):
        events = frappe.get_doc_hooks().get("Sales Invoice", {})
        insert_guard = "asia_hms_integration.initial_release_hooks.guard_consultation_insert"
        return (frappe.db.table_exists(ORIGIN) and insert_guard in events.get("before_insert", ())
                and all(GUARD in events.get(event, ()) for event in
                        ("validate", "before_submit", "on_trash", "before_rename")))

    def lock_customer_scope(self, patient_id):
        actor = frappe.session.user
        if not self._grant(actor, "Patient", patient_id):
            raise PermissionError("Consultation patient scope denied.")
        patient = frappe.get_doc("Patient", patient_id, for_update=True)
        patient.check_permission("read")
        if not patient.customer or not self._grant(actor, "Customer", patient.customer):
            raise PermissionError("Consultation customer scope denied.")
        customer = frappe.get_doc("Customer", patient.customer, for_update=True)
        customer.check_permission("read")
        linked = frappe.db.get_values(
            "Patient", {"customer": customer.name}, "name", for_update=True, pluck=True,
        )
        return SimpleNamespace(patient=patient, customer=customer, linked_patients=linked,
                               eligible_companies=(self.company,))

    def read_approved_tariff(self, encounter, company):
        if not all(isinstance(self.config.get(key), str) and self.config[key].strip()
                   for key in ("item", "revision", "currency", "rate")):
            raise ValueError("Consultation tariff is invalid.")
        item = frappe.get_doc("Item", self.config["item"], for_update=True)
        item.check_permission("read")
        currency = frappe.db.get_value("Company", company, "default_currency", for_update=True)
        if currency != self.config["currency"] or item.is_sales_item != 1:
            raise ValueError("Consultation tariff is invalid.")
        return SimpleNamespace(company=company, approved=True, enabled=item.disabled == 0,
                               stock_item=item.is_stock_item != 0, item=item.name,
                               revision=self.config["revision"], currency=currency,
                               rate=Decimal(self.config["rate"]))


@frappe.whitelist(methods=["POST"])
def prepare_draft(encounter_id, patient_id, company):
    config = frappe.conf.get("asia_consultation_preparation")
    if not isinstance(config, dict) or not config.get("company"):
        raise frappe.PermissionError("Consultation preparation is disabled.")
    if not all(isinstance(value, str) and value.strip() for value in (encounter_id, patient_id, company)):
        raise frappe.ValidationError("Invalid consultation input.")
    try:
        recovery = PreparationRecovery(frappe, f"{__name__}.prepare_draft")
        name = recovery.run(lambda: prepare_native_consultation(
            frappe, ConsultationPolicy(config, company), encounter_id=encounter_id,
            patient_id=patient_id, company=company, recovery=recovery,
        ))
    except PermissionError:
        raise frappe.PermissionError("Consultation preparation denied.") from None
    except (ValueError, InvalidOperation):
        raise frappe.ValidationError("Consultation preparation requires reconciliation.") from None
    return {"name": name}
