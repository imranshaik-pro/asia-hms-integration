"""Dormant pharmacy finance checks. ERPNext remains the accounting authority."""

from dataclasses import dataclass
from fractions import Fraction

from asia_hms_integration.dispensing_request_validation import _quantity


@dataclass(frozen=True)
class Line:
    allocation: tuple[str, str, str, str, str]  # source row, item, batch, warehouse, stock UOM
    quantity: str
    unit_price: str
    discount: str = "0"


def _number(value, label):
    return Fraction(_quantity(value, label))


def _round_minor(value, scale, mode):
    whole, remaining = divmod(value.numerator * scale, value.denominator)
    twice = remaining * 2
    return whole + int(twice > value.denominator or (
        twice == value.denominator and (mode == "half_up" or whole % 2 == 1)
    ))


def validate_invoice_totals(lines, approved, *, precision, rounding, reported, reported_components, applied):
    """Check a complete approved fill projection using explicit per-line policy.

    Monetary outputs and reported/applied balances are integer minor units.
    Approved facts must come from scoped fill, pricing and ERPNext snapshots.
    """
    if type(precision) is not int or not 0 <= precision <= 9 or rounding not in ("half_up", "half_even"):
        raise ValueError("An explicit supported currency rounding policy is required.")
    scale = 10 ** precision
    seen = set()
    subtotal = 0
    components = {}
    for line in lines:
        if line.allocation in seen or line.allocation not in approved:
            raise ValueError("Duplicate or unapproved billing allocation.")
        seen.add(line.allocation)
        expected = approved[line.allocation]
        quantity = _number(line.quantity, "Quantity")
        unit_price = _number(line.unit_price, "Unit price")
        discount = _number(line.discount, "Discount")
        if (not quantity or quantity != _number(expected.quantity, "Approved quantity")
                or unit_price != _number(expected.unit_price, "Approved unit price")
                or discount > _number(expected.max_discount, "Approved discount")):
            raise ValueError("Quantity, price or discount differs from approval.")
        net = quantity * unit_price - discount
        if net < 0:
            raise ValueError("Discount exceeds line value.")
        taxable_minor = _round_minor(net, scale, rounding)
        taxable = Fraction(taxable_minor, scale)
        subtotal += taxable_minor
        if expected.tax_rates is None:
            raise ValueError("An approved tax configuration is required.")
        for component, value in expected.tax_rates.items():
            rate = _number(value, "Tax rate")
            if not component or rate > 1:
                raise ValueError("Invalid approved tax component.")
            components[component] = components.get(component, 0) + _round_minor(taxable * rate, scale, rounding)
    if not seen or seen != set(approved):
        raise ValueError("Billing must account for every approved allocation.")
    if reported_components != components or any(type(value) is not int for value in reported_components.values()):
        raise ValueError("ERPNext tax components differ from the approved calculation.")
    tax_total = sum(components.values())
    total = subtotal + tax_total
    if type(applied) is not int or not 0 <= applied <= total:
        raise ValueError("Applied accounting balance is invalid.")
    expected = {"subtotal": subtotal, "tax": tax_total, "total": total, "outstanding": total - applied}
    if set(reported) != set(expected) or any(
        type(reported[key]) is not int or reported[key] != value for key, value in expected.items()
    ):
        raise ValueError("ERPNext invoice totals differ from the approved calculation.")
    return expected


@dataclass(frozen=True)
class FinancialClaim:
    kind: str
    request_key: str
    invoice: str
    source: str
    amount: int

    def __post_init__(self):
        if self.kind not in ("bill", "credit", "refund") or any(
            not isinstance(value, str) or not value or value != value.strip()
            for value in (self.request_key, self.invoice, self.source)
        ) or type(self.amount) is not int or self.amount <= 0:
            raise ValueError("Financial request identity or amount is invalid.")


def validate_financial_claim(claim, approval, history):
    """Validate an authorized intent against current history without posting.

    Approval is a trusted scoped projection. Credit sources are approved
    returns, refund sources are submitted credit notes, and bill sources are
    committed fills. History must cover the invoice and ownership of its source across invoices.
    """
    if (approval.authorized is not True or approval.source_approved is not True
            or (approval.kind, approval.invoice, approval.source) != (claim.kind, claim.invoice, claim.source)
            or (claim.kind != "bill" and approval.invoice_submitted is not True)):
        raise PermissionError("Financial action lacks explicit approval or source evidence.")

    if any(type(limit) is not int or limit < 0 for limit in (approval.source_limit, approval.invoice_limit)):
        raise ValueError("Financial approval limits must be nonnegative minor units.")
    requests = {}
    source_totals = {}
    invoice_used = 0
    for prior in history:
        if prior.invoice != claim.invoice:
            if (prior.kind, prior.source) == (claim.kind, claim.source):
                raise ValueError("Financial source is already owned by another invoice.")
            raise ValueError("Financial history is outside the approved invoice.")
        if prior.request_key in requests:
            raise ValueError("Duplicate request identity in financial history.")
        requests[prior.request_key] = prior
        if prior.kind == claim.kind:
            invoice_used += prior.amount
            source_totals[prior.source] = source_totals.get(prior.source, 0) + prior.amount
    existing = requests.get(claim.request_key)
    if existing:
        if existing != claim:
            raise ValueError("Financial request key conflicts with committed history.")
        return "retry"
    used = source_totals.get(claim.source, 0)
    if used:
        raise ValueError("Financial source already has a committed action.")
    if used + claim.amount > approval.source_limit or invoice_used + claim.amount > approval.invoice_limit:
        raise ValueError("Financial request exceeds the approved remaining amount.")
    return "new"
