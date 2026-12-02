"""Dormant return intake and read-only reversal reconciliation."""

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction

from asia_hms_integration.dispensing_multi_fill import Allocation, _identifier, _ordered_allocations
from asia_hms_integration.dispensing_reconciliation import _project


INTAKE_DISPOSITIONS = {"quarantine", "damaged", "expired"}


class ReturnQuantityError(ValueError):
    pass


@dataclass(frozen=True)
class ReturnClaim:
    original: tuple[str, str]
    original_voucher: tuple[str, str]
    scope: tuple[str, str, str, str, str]  # handoff, encounter, patient, clinic, pharmacy
    request_key: str
    actor: str
    reason: str
    disposition: str
    allocations: tuple[Allocation, ...]

    def __post_init__(self):
        for field, length in (("original", 2), ("original_voucher", 2), ("scope", 5)):
            values = getattr(self, field)
            if not isinstance(values, (tuple, list)) or len(values) != length:
                raise ValueError("Return source identities are incomplete.")
            for value in values:
                _identifier(value)
            object.__setattr__(self, field, tuple(values))
        if self.original[0] not in ("single", "multi") or self.original_voucher[0] not in (
            "Delivery Note", "Sales Invoice"
        ):
            raise ValueError("Return source identities are invalid.")
        for value in (self.request_key, self.actor, self.reason):
            _identifier(value)
        if self.disposition not in INTAKE_DISPOSITIONS | {"approved_restock"}:
            raise ValueError("Unknown inventory disposition.")
        object.__setattr__(self, "allocations", _ordered_allocations(self.allocations))

    @property
    def payload_hash(self):
        payload = ("asia-return-v1", self.original, self.original_voucher, self.scope, self.request_key,
                   self.actor, self.reason, self.disposition,
                   [(row.identity, row.quantity.as_integer_ratio()) for row in self.allocations])
        return hashlib.sha256(json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()


def _assert_source(claim, original):
    if (claim.original != original.identity or claim.scope != original.scope
            or claim.original_voucher != original.voucher):
        raise ValueError("Return source, patient, company or voucher does not match.")


def _consume(claim, ceilings, consumed):
    for row in claim.allocations:
        if row.identity not in ceilings:
            raise ValueError("Return allocation does not match the original dispense.")
        consumed[row.identity] += Fraction(row.quantity)
        if consumed[row.identity] > ceilings[row.identity]:
            raise ReturnQuantityError("Cumulative returned quantity exceeds the original dispense.")


def _history(original, records):
    ceilings = {row.identity: Fraction(row.quantity) for row in _ordered_allocations(original.allocations)}
    consumed = defaultdict(Fraction)
    requests, names, vouchers = {}, set(), set()
    for record in records:
        claim = record.claim
        _assert_source(claim, original)
        if not record.name or record.name in names or claim.request_key in requests:
            raise ValueError("Duplicate or incomplete return request history.")
        if record.voucher:
            if record.voucher == original.voucher or record.voucher in vouchers:
                raise ValueError("Duplicate reversal voucher ownership.")
            vouchers.add(record.voucher)
        if (claim.disposition == "approved_restock") != bool(record.voucher):
            raise ValueError("Return disposition and voucher ownership require reconciliation.")
        _consume(claim, ceilings, consumed)
        requests[claim.request_key] = record
        names.add(record.name)
    return ceilings, consumed, requests


def rehearse_return_intake(claim, adapter):
    """Synthetic audit-only transaction. No native adapter or callers exist."""
    adapter.authorize(claim.actor, claim.scope, claim.disposition)
    with adapter.transaction():
        # Adapter contract: encounter, handoff, original event, then return history.
        original = adapter.lock_original(claim.scope[0], claim.original)
        _assert_source(claim, original)
        if not original.voucher_submitted:
            raise ValueError("Original voucher requires reconciliation.")
        ceilings, consumed, requests = _history(original, adapter.read_history(claim.original))
        if claim.request_key in requests:
            existing = requests[claim.request_key]
            if existing.claim.payload_hash != claim.payload_hash:
                raise ValueError("Return request key conflicts with committed history.")
            return existing.name
        if claim.disposition == "approved_restock":
            raise ValueError("Restocking requires a separate approved workflow.")
        _consume(claim, ceilings, consumed)
        return adapter.insert_audit(claim)


def reconcile_returns(scope, original_identity, reader):
    """Report scoped ownership and positive inbound stock projections without writing."""
    reader.authorize(scope)
    original, records, native = reader.read_snapshot(scope, original_identity)
    records, native = tuple(records), tuple(native)
    if (original.scope != scope or original.identity != original_identity
            or any(row.scope != scope for row in native)
            or any(record.claim.scope != scope for record in records)):
        raise PermissionError("Return snapshot contains data outside the authorized scope.")
    issues = []
    if not original.voucher_submitted:
        issues.append(("original_voucher_inactive", original.identity))
    try:
        _history(original, records)
    except ReturnQuantityError:
        issues.append(("return_quantity_exceeds_original", original.identity))
    except ValueError:
        issues.append(("inconsistent_return_history", original.identity))
    by_voucher = {row.voucher: row for row in native}
    if len(by_voucher) != len(native):
        issues.append(("duplicate_native_return_voucher", original.identity))
    owners = set()
    for record in records:
        if not record.voucher:
            if record.claim.disposition == "approved_restock":
                issues.append(("missing_return_voucher", record.name))
            continue
        if record.voucher in owners or record.voucher == original.voucher:
            issues.append(("duplicate_return_voucher_ownership", record.name))
        owners.add(record.voucher)
        if record.claim.disposition != "approved_restock":
            issues.append(("unexpected_return_stock_movement", record.name))
        voucher = by_voucher.get(record.voucher)
        if voucher is None:
            issues.append(("missing_return_voucher", record.name))
        elif (not voucher.submitted or voucher.return_against != original.voucher
              or _project(voucher.allocations) != _project(record.claim.allocations)
              or _project(voucher.ledger) != _project(record.claim.allocations)):
            issues.append(("return_stock_discrepancy", record.name))
    issues.extend(("unowned_return_stock_movement", voucher) for voucher in sorted(by_voucher.keys() - owners))
    return issues
