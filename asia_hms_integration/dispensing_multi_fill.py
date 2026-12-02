"""Dormant multi-line fill contract. No native posting adapter is registered."""

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from asia_hms_integration.dispensing_request_validation import _quantity


def _identifier(value):
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("Canonical dispensing identifiers are required.")


@dataclass(frozen=True)
class Allocation:
    prescription_line: str
    item: str
    batch: str
    warehouse: str
    uom: str
    quantity: Decimal

    def __post_init__(self):
        for value in self.identity:
            _identifier(value)
        quantity = _quantity(self.quantity, "Allocation quantity")
        if not quantity:
            raise ValueError("Allocation quantity must be positive.")
        object.__setattr__(self, "quantity", quantity)

    @property
    def identity(self):
        return (self.prescription_line, self.item, self.batch, self.warehouse, self.uom)


@dataclass(frozen=True)
class Fill:
    handoff: str
    request_key: str
    encounter: str
    patient: str
    clinic: str
    pharmacy: str
    pharmacist: str
    allocations: tuple[Allocation, ...]

    def __post_init__(self):
        for value in self.scope + (self.request_key, self.pharmacist):
            _identifier(value)
        allocations = _ordered_allocations(self.allocations)
        object.__setattr__(self, "allocations", allocations)

    @property
    def scope(self):
        return (self.handoff, self.encounter, self.patient, self.clinic, self.pharmacy)

    @property
    def payload_hash(self):
        rows = [(line.identity, line.quantity.as_integer_ratio()) for line in self.allocations]
        payload = ("asia-multi-fill-v1", self.scope, self.request_key, self.pharmacist, rows)
        return hashlib.sha256(json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()


def _ordered_allocations(allocations):
    lines = tuple(allocations)
    keys = {(line.prescription_line, line.batch) for line in lines}
    if not lines or len(keys) != len(lines):
        raise ValueError("Missing or duplicate prescription and batch allocations.")
    return tuple(sorted(lines, key=lambda line: line.identity))


def _validate_new_fill(fill, state, committed, adapter):
    line_demands = defaultdict(Fraction)
    batch_demands = defaultdict(Fraction)
    warehouse_demands = defaultdict(Fraction)
    for line in fill.allocations:
        row = state.lines.get(line.prescription_line)
        expiry = row.reviewed_batches.get(line.batch) if row else None
        if (not row or not expiry or expiry <= state.today
                or (row.item, row.uom, state.warehouse) != (line.item, line.uom, line.warehouse)
                or (row.whole_units_only and line.quantity != line.quantity.to_integral_value())):
            raise ValueError("Allocation differs from the current prescription or batch review.")
        line_demands[line.prescription_line] += Fraction(line.quantity)
        batch_demands[line.item, line.batch, line.warehouse] += Fraction(line.quantity)
        warehouse_demands[line.item, line.warehouse] += Fraction(line.quantity)

    if committed.keys() - state.lines.keys():
        raise ValueError("Committed history references an unknown prescription line.")
    for key, row in state.lines.items():
        used = committed.get(key, 0)
        if isinstance(used, Fraction):
            if used < 0:
                raise ValueError("Committed quantity must be nonnegative.")
        else:
            used = Fraction(_quantity(used, "Committed quantity"))
        remaining = Fraction(_quantity(row.authorized, "Authorized quantity")) - used
        if line_demands[key] > remaining:
            raise ValueError("Fill exceeds the authorized remainder.")
        if line_demands[key] != remaining and getattr(state, "allow_partial", False) is not True:
            raise ValueError("Partial dispensing is not enabled.")

    # Adapter must acquire current stock observations using this deterministic order.
    warehouse_balances = {}
    for key in sorted(batch_demands):
        item, batch, warehouse = key
        stock = adapter.lock_stock(key)
        if (not stock or stock.batch_disabled or not stock.item_eligible or stock.batch_item != item
                or not stock.expiry or stock.expiry <= state.today
                or any(stock.expiry != state.lines[line.prescription_line].reviewed_batches[batch]
                       or stock.uom != line.uom for line in fill.allocations
                       if (line.item, line.batch, line.warehouse) == key)):
            raise ValueError("Stock item, batch or expiry requires fresh review.")
        if batch_demands[key] > Fraction(_quantity(stock.batch_actual, "Batch stock")):
            raise ValueError("Insufficient batch stock.")
        available = Fraction(_quantity(stock.actual, "Warehouse stock")) - Fraction(
            _quantity(stock.reserved, "Reserved stock")
        )
        warehouse_key = (item, warehouse)
        if warehouse_key in warehouse_balances and warehouse_balances[warehouse_key] != available:
            raise ValueError("Warehouse stock observations disagree.")
        warehouse_balances[warehouse_key] = available

    if any(quantity > warehouse_balances[key] for key, quantity in warehouse_demands.items()):
        raise ValueError("Insufficient unreserved warehouse stock.")


def run_multi_fill(fill, adapter):
    """Synthetic contract for an atomic header, children and submitted voucher.

    The future adapter must authorize from the session, lock using encounter
    before handoff, and read complete committed history across both schemas.
    Its transaction owns every write and must roll back on any exception.
    """
    with adapter.transaction():
        adapter.authorize(fill.pharmacist)
        state = adapter.lock_prescription(fill.handoff)
        if state.scope != fill.scope or not state.eligible:
            raise ValueError("Fill source, patient or company scope is ineligible.")
        existing, committed = adapter.read_history(fill.handoff, fill.request_key)
        if existing is not None:
            if existing.payload_hash != fill.payload_hash or not existing.voucher_identity:
                raise ValueError("Fill retry conflicts with committed history.")
            return existing.name
        if not state.reviews_current:
            raise ValueError("Current quantity and batch review is required.")
        _validate_new_fill(fill, state, committed, adapter)
        voucher = adapter.prepare_voucher(fill)
        if (not voucher.name or voucher.doctype not in ("Delivery Note", "Sales Invoice")
                or not voucher.submitted or not voucher.moves_stock or voucher.scope != fill.scope
                or _ordered_allocations(voucher.allocations) != fill.allocations):
            raise ValueError("Native voucher does not exactly match the fill.")
        # Persist through a single cross-schema voucher ownership constraint.
        return adapter.insert_header(fill, voucher)
