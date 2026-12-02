"""Dormant legacy ownership registration planning and synthetic rehearsal."""

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass

from asia_hms_integration.dispensing_reconciliation import _ownership_issues, _project, cumulative_quantities


OWNER_TYPES = {"single": "ASIA Dispensing Event", "multi": "ASIA Dispensing Fill"}


def _identity(domain, *parts):
    if any(not isinstance(value, str) or not value or value != value.strip() for value in parts):
        raise ValueError("Ownership identities must be canonical and complete.")
    payload = json.dumps((domain, *parts), ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class RegistryClaim:
    owner_type: str
    owner_name: str
    handoff: str
    request_key: str
    payload_hash: str
    voucher_type: str
    voucher_name: str

    @property
    def keys(self):
        return (
            _identity("asia-dispensing-request-v1", self.handoff, self.request_key),
            _identity("asia-dispensing-voucher-v1", self.voucher_type, self.voucher_name),
            _identity("asia-dispensing-owner-v1", self.owner_type, self.owner_name),
        )


def _plan(scope, snapshot):
    events, existing, vouchers = tuple(snapshot.events), tuple(snapshot.registry), tuple(snapshot.vouchers)
    if any(row.scope != scope for rows in (events, existing, vouchers) for row in rows):
        raise PermissionError("Registration snapshot is outside the authorized scope.")
    issues, _, _ = _ownership_issues(events)
    if issues:
        raise ValueError("Dispensing history ownership requires reconciliation.")

    native = {voucher.voucher: voucher for voucher in vouchers}
    if len(native) != len(vouchers):
        raise ValueError("Native voucher history is ambiguous.")
    by_handoff = defaultdict(list)
    proposed = {}
    for event in events:
        voucher = native.get(event.voucher)
        if (not voucher or voucher.docstatus != 1 or not voucher.moves_stock
                or event.voucher[0] not in ("Delivery Note", "Sales Invoice")
                or not event.allocations or any(row.warehouse != scope[2] for row in event.allocations)
                or _project(voucher.allocations) != _project(event.allocations)):
            raise ValueError("Historical event lacks an exact submitted stock voucher.")
        if (not event.payload_verified or len(event.payload_hash) != 64 or any(char not in "0123456789abcdef" for char in event.payload_hash)):
            raise ValueError("Historical payload hash is invalid.")
        claim = RegistryClaim(OWNER_TYPES[event.model], event.name, event.handoff, event.request_key,
                              event.payload_hash, *event.voucher)
        proposed[claim.keys] = claim
        by_handoff[event.handoff].append(event)
    if set(native) != {event.voucher for event in events}:
        raise ValueError("Historical native voucher has no dispensing owner.")
    for handoff, history in by_handoff.items():
        cumulative_quantities(history, handoff, snapshot.approved_lines.get(handoff, {}))

    registered = set()
    for row in existing:
        keys = tuple(row.keys)
        if keys in registered or proposed.get(keys) != row.claim:
            raise ValueError("Existing registry ownership conflicts with validated history.")
        registered.add(keys)
    return tuple(proposed[keys] for keys in sorted(proposed.keys() - registered)), len(registered)


def registration_preflight(scope, reader):
    """Return counts from a trusted, authorized current snapshot without writes."""
    reader.authorize(scope, write=False)
    pending, registered = _plan(scope, reader.read_snapshot(scope))
    return {"registered": registered, "pending": len(pending)}


def rehearse_registration(scope, adapter):
    """Synthetic transaction contract. No migration hook or native adapter exists."""
    adapter.authorize(scope, write=True)
    with adapter.transaction():
        pending, registered = _plan(scope, adapter.read_snapshot(scope))
        for claim in pending:
            adapter.insert_claim(scope, claim)
        return {"registered": registered, "inserted": len(pending)}
