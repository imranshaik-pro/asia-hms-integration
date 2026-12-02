"""Dormant validation of normalized physical return rows."""

from collections import defaultdict
from fractions import Fraction

from asia_hms_integration.dispensing_delivery_bundle import validate_quarantine_return_header
from asia_hms_integration.dispensing_delivery_billing import _identity
from asia_hms_integration.dispensing_request_validation import _quantity


def validate_quarantine_projection(original, draft, claim, rows, *, approved_warehouse):
    """Check an already authorized intake against a trusted draft projection.

    Each row must retain the original allocation identity and a positive inbound
    quantity in stock UOM, as resolved from the draft by a future native reader.
    The destination is a trusted company-scoped approval. This guard performs
    no writes and does not replace locked cumulative intake validation.
    """
    validate_quarantine_return_header(original, draft)
    if (claim.disposition != "quarantine" or claim.original_voucher != ("Delivery Note", original.name)
            or claim.scope[4] != original.company or not _identity(approved_warehouse)):
        raise ValueError("An approved quarantine intake for the original delivery is required.")

    expected = {allocation.identity: Fraction(allocation.quantity) for allocation in claim.allocations}
    observed = defaultdict(Fraction)
    for row in rows:
        if (row.original_allocation not in expected or row.warehouse != approved_warehouse
                or row.warehouse == row.original_allocation[3]):
            raise ValueError("Return rows must preserve the original allocation and enter quarantine.")
        quantity = Fraction(_quantity(row.stock_quantity, "Inbound stock quantity"))
        if not quantity:
            raise ValueError("Quarantine return stock quantity must be positive.")
        observed[row.original_allocation] += quantity
    if not expected or observed != expected:
        raise ValueError("Quarantine return quantities must match the approved intake exactly.")
