"""Pure validation for a proposed single-line dispensing event."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction


def _quantity(value, label):
    try:
        quantity = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{label} must be a finite quantity.") from exc
    if not quantity.is_finite() or quantity < 0:
        raise ValueError(f"{label} must be finite and nonnegative.")
    return quantity


@dataclass(frozen=True)
class DispensingRequest:
    """Canonical payload for a request scoped to one handoff."""

    handoff: str
    request_key: str
    encounter: str
    prescription_line: str
    item: str
    batch: str
    warehouse: str
    pharmacist: str
    quantity: Decimal

    def __post_init__(self):
        for value in (self.handoff, self.request_key, self.encounter, self.prescription_line,
                      self.item, self.batch, self.warehouse, self.pharmacist):
            if not isinstance(value, str) or not value or value != value.strip():
                raise ValueError("Dispensing identifiers must be nonempty and canonical.")
        quantity = _quantity(self.quantity, "Requested quantity")
        if quantity == 0:
            raise ValueError("Requested quantity must be positive.")
        object.__setattr__(self, "quantity", quantity)


def validate_dispensing_request(request, *, authorized, committed, existing=None, allow_partial=False):
    """Return 'new' or 'retry' using a caller-supplied, locked history snapshot."""
    if existing is not None:
        if existing != request:
            raise ValueError("Dispensing request key conflicts with the committed event.")
        return "retry"

    ceiling = Fraction(_quantity(authorized, "Authorized quantity"))
    used = Fraction(_quantity(committed, "Committed quantity"))
    remaining = ceiling - used
    demand = Fraction(request.quantity)
    if demand > remaining:
        raise ValueError("Requested quantity exceeds the authorized remainder.")
    if demand < remaining and allow_partial is not True:
        raise ValueError("Partial dispensing is not enabled.")
    return "new"
