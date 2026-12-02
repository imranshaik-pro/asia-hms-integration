"""Pure ownership and reconciliation helpers for dormant dispensing models."""

from collections import defaultdict
from fractions import Fraction

from asia_hms_integration.dispensing_request_validation import _quantity


def _ownership_issues(entries):
    issues = []
    owners, requests, vouchers = {}, {}, {}
    for entry in entries:
        if entry.model not in ("single", "multi") or not entry.name or not entry.payload_hash:
            issues.append(("invalid_owner", entry.name))
        if not entry.handoff or not entry.request_key:
            issues.append(("invalid_request", entry.name))
        request = (entry.handoff, entry.request_key)
        if (entry.model, entry.name) in owners:
            issues.append(("duplicate_owner", entry.name))
        if request in requests:
            code = "conflicting_request" if requests[request] != entry.payload_hash else "duplicate_request"
            issues.append((code, entry.name))
        if not entry.voucher or len(entry.voucher) != 2 or not all(entry.voucher):
            issues.append(("missing_voucher_reference", entry.name))
        elif entry.voucher in vouchers:
            issues.append(("duplicate_voucher_owner", entry.name))
        owners[entry.model, entry.name] = entry
        requests[request] = entry.payload_hash
        if entry.voucher:
            vouchers[entry.voucher] = entry
    return issues, owners, vouchers


def cumulative_quantities(entries, handoff, approved_lines):
    """Return exact totals from a complete current cross-model history."""
    entries = tuple(entries)
    issues, _, _ = _ownership_issues(entries)
    if issues:
        raise ValueError("Dispensing history ownership requires reconciliation.")
    totals = defaultdict(Fraction)
    for entry in entries:
        if entry.handoff != handoff or not entry.allocations:
            raise ValueError("Dispensing history references an unexpected handoff or empty fill.")
        for row in entry.allocations:
            approval = approved_lines.get(row.prescription_line)
            if not approval or approval[:2] != (row.item, row.uom):
                raise ValueError("Dispensing history has an inconsistent prescription line, item or UOM.")
            totals[row.prescription_line] += _positive_quantity(row.quantity)
            if totals[row.prescription_line] > Fraction(_quantity(approval[2], "Authorized quantity")):
                raise ValueError("Committed history exceeds the authorized quantity.")
    return dict(totals)


def _positive_quantity(value):
    quantity = _quantity(value, "Outbound quantity")
    if not quantity:
        raise ValueError("Outbound quantity must be positive.")
    return Fraction(quantity)


def _project(rows):
    quantities = defaultdict(Fraction)
    for row in rows:
        quantities[row.item, row.batch, row.warehouse, row.uom] += _positive_quantity(row.quantity)
    return quantities


def _discrepancies(expected, actual, prefix, name):
    issues = []
    for index, label in enumerate(("item", "batch", "warehouse", "uom")):
        if {key[index] for key in expected} != {key[index] for key in actual}:
            issues.append((prefix + "_" + label + "_mismatch", name))
    if expected != actual:
        issues.append((prefix + "_allocation_discrepancy", name))
    return issues


def reconcile_dispensing(scope, reader):
    """Read a scoped snapshot and report discrepancies without making corrections.

    The trusted reader must check the session role and exact clinic, company and
    warehouse grants before returning a consistent snapshot. Voucher and ledger
    projections are ASIA-attributed only, in positive outbound stock UOM.
    """
    reader.authorize(scope)
    snapshot = reader.read_snapshot(scope)
    entries, registry, vouchers, ledger = (
        tuple(snapshot.events), tuple(snapshot.registry), tuple(snapshot.vouchers), tuple(snapshot.ledger)
    )
    if any(record.scope != scope for records in (entries, registry, vouchers, ledger) for record in records):
        raise PermissionError("Reconciliation reader returned data outside the authorized scope.")

    issues, event_owners, event_vouchers = _ownership_issues(entries)
    registry_issues, registry_owners, _ = _ownership_issues(registry)
    issues.extend(("registry_" + code, name) for code, name in registry_issues)
    for key, event in event_owners.items():
        owner = registry_owners.get(key)
        if owner is None:
            issues.append(("unregistered_event", event.name))
        elif (owner.voucher, owner.handoff, owner.request_key, owner.payload_hash) != (
            event.voucher, event.handoff, event.request_key, event.payload_hash
        ):
            issues.append(("registry_mismatch", event.name))
    for key, owner in registry_owners.items():
        if key not in event_owners:
            issues.append(("orphan_registry_owner", owner.name))

    native = {}
    ledger_rows = defaultdict(list)
    for voucher in vouchers:
        if voucher.voucher in native:
            issues.append(("duplicate_native_voucher", voucher.voucher))
        native[voucher.voucher] = voucher
        if voucher.voucher not in event_vouchers:
            issues.append(("orphan_native_voucher", voucher.voucher))
    for row in ledger:
        ledger_rows[row.voucher].append(row)
    for voucher in ledger_rows.keys() - native.keys():
        issues.append(("orphan_ledger_voucher", voucher))

    for event in entries:
        voucher = native.get(event.voucher)
        if voucher is None:
            issues.append(("missing_native_voucher", event.name))
            continue
        if voucher.docstatus != 1:
            issues.append(("cancelled_native_voucher" if voucher.docstatus == 2 else "unsubmitted_native_voucher",
                           event.name))
        if not event.allocations:
            issues.append(("empty_event", event.name))
        expected = _project(event.allocations)
        issues.extend(_discrepancies(expected, _project(voucher.allocations), "voucher", event.name))
        issues.extend(_discrepancies(expected, _project(ledger_rows[event.voucher]), "ledger", event.name))
    return issues
