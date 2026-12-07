"""Native stores for the dormant initial-release adapters."""

from dataclasses import asdict
from decimal import Decimal
import hashlib
import hmac
import json
from types import SimpleNamespace

from asia_hms_integration.consultation_draft_service import ConsultationDraft
from asia_hms_integration.patient_identity_resolution import Match


REGISTRATION = "ASIA Registration Decision"
ORIGIN = "ASIA Consultation Origin"
REVIEW = "ASIA Registration Review"


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _key(*parts):
    return hashlib.sha256(_json(parts).encode()).hexdigest()


def registration_fingerprint(key, actor, clinic, request_id, identity, confirmed_internal_id):
    material = _json((actor, clinic, request_id, asdict(identity), confirmed_internal_id)).encode()
    return hmac.digest(key, material, "sha256").hex()


def _current(frappe, doctype, key):
    try:
        doc = frappe.get_doc(doctype, key, for_update=True)
    except frappe.DoesNotExistError:
        return None
    doc.check_permission("read")
    return doc


def _insert(frappe, values, key):
    doc = frappe.get_doc(values)
    previous = frappe.flags.get("asia_initial_release_insert")
    frappe.flags.asia_initial_release_insert = doc
    try:
        doc.insert(set_name=key)
    finally:
        frappe.flags.asia_initial_release_insert = previous


class RegistrationIntake:
    """Persist one decision per actor, clinic and request UUID, without raw identity."""

    def __init__(self, frappe, identity_key, clock):
        if not isinstance(identity_key, bytes) or len(identity_key) < 32:
            raise ValueError("A dedicated registration signing key is required.")
        self.frappe = frappe
        self.identity_key = identity_key
        self.clock = clock
        self.checked = None

    def check_request(self, actor, clinic, request_id, identity, confirmed_internal_id):
        self.checked = None
        key = _key(actor, clinic, request_id)
        signature = registration_fingerprint(self.identity_key, actor, clinic, request_id, identity,
                                             confirmed_internal_id)
        current = _current(self.frappe, REGISTRATION, key)
        if current is not None and (
            (current.actor, current.clinic, current.request_id) != (actor, clinic, request_id)
            or current.owner != actor or not current.decided_at
            or not hmac.compare_digest(current.request_fingerprint, signature)
        ):
            raise ValueError("Registration request does not match the recorded decision.")
        self.checked = (key, signature, current)

    def read_decision(self, actor, clinic, request_id):
        key, _, current = self.checked
        if key != _key(actor, clinic, request_id):
            raise ValueError("Registration request was not checked.")
        if current is None:
            return None
        outcome = (current.decision, current.review_state, bool(current.patient))
        if outcome not in {
            ("new", "Not Required", False),
            ("existing", "Not Required", True),
            ("review", "Pending", False),
        } or not current.reason_code:
            raise ValueError("Registration decision requires reconciliation.")
        return Match(current.decision, current.reason_code, current.patient or None)

    def timestamp(self):
        return self.clock()

    def record_decision(self, actor, clinic, request_id, decision, audit):
        key, fingerprint, current = self.checked
        if key != _key(actor, clinic, request_id) or current is not None:
            raise ValueError("Registration request was not checked for insertion.")
        _insert(self.frappe, {
            "doctype": REGISTRATION, "actor": actor, "clinic": clinic, "request_id": request_id,
            "request_fingerprint": fingerprint, "decision": decision.action,
            "reason_code": decision.reason, "patient": decision.patient_id,
            "review_state": "Pending" if decision.action == "review" else "Not Required",
            "decided_at": audit["occurred_at"],
        }, key)


def record_registration_review(frappe, decision, actor, patient, reason, timestamp):
    """Append a single immutable resolution, without updating the original decision."""
    key = _key(REVIEW, decision.name)
    fields = {"source_decision": decision.name, "clinic": decision.clinic, "supervisor": actor,
              "patient": patient, "reason_code": reason}
    existing = _current(frappe, REVIEW, key)
    if existing is not None:
        if (any(existing.get(field) != value for field, value in fields.items())
                or existing.owner != actor or not existing.reviewed_at):
            raise PermissionError("Registration review requires reconciliation.")
        return
    _insert(frappe, {"doctype": REVIEW, **fields, "reviewed_at": timestamp}, key)


def _decode(raw):
    fields = json.loads(raw)
    fields["rate"] = Decimal(fields["rate"])
    return ConsultationDraft(**fields)


class ConsultationOrigins:
    """Bind an immutable owned draft projection to the locked native encounter."""

    def __init__(self, frappe):
        self.frappe = frappe
        self.pending = None

    def read_owned_draft(self, encounter_id):
        origin = _current(self.frappe, ORIGIN, _key(encounter_id))
        if origin is None:
            return None
        expected = _decode(origin.draft_snapshot)
        if (origin.encounter != encounter_id or expected.encounter != encounter_id
                or origin.company != expected.company or not origin.sales_invoice
                or not origin.owner or not origin.creation):
            raise ValueError("Consultation origin scope differs from its encounter.")
        return SimpleNamespace(name=origin.sales_invoice, owner=origin.owner, expected=expected, persisted=expected)

    def read_draft_projection(self, name):
        """Read back the draft created in the current operation."""
        if self.pending is None or name != self.pending[0]:
            raise ValueError("Consultation draft is outside the current operation.")
        return self.pending[1]

    def stage_draft(self, name, draft):
        self.pending = (name, draft)

    def insert_origin(self, encounter, name, draft):
        if self.pending != (name, draft) or encounter != draft.encounter:
            raise ValueError("Consultation origin does not match the current draft.")
        _insert(self.frappe, {
            "doctype": ORIGIN, "encounter": encounter, "sales_invoice": name,
            "company": draft.company, "draft_snapshot": _json(asdict(draft)),
        }, _key(encounter))

    def record_preparation(self, actor, encounter, name, company):
        origin = _current(self.frappe, ORIGIN, _key(encounter))
        if origin is None or (origin.owner, origin.sales_invoice, origin.company) != (actor, name, company):
            raise ValueError("Consultation origin audit does not match the request.")
        # Frappe attributes the origin creation to the session actor.
        if not origin.creation:
            raise ValueError("Consultation origin audit timestamp is missing.")


def protect_consultation_invoice(frappe, invoice, operation):
    """Lifecycle guard for subsequent writes, after reviewed hook registration."""
    if operation not in {"validate", "before_submit", "on_trash", "before_rename"}:
        raise ValueError("Unknown consultation invoice lifecycle operation.")
    origin = frappe.db.get_value(ORIGIN, {"sales_invoice": invoice.name}, "draft_snapshot", for_update=True)
    if not origin:
        return
    if operation != "validate":
        raise frappe.PermissionError("Owned consultation invoices cannot be submitted, removed or renamed.")
    from asia_hms_integration.native_initial_release import ConsultationOperations
    ConsultationOperations.check_invoice(invoice, _decode(origin))
