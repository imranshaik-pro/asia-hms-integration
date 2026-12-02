"""Pure helpers that fingerprint critical values of a draft Sales Invoice.

No Frappe import. The fingerprint detects later edits to a linked draft.
It is not a signature and cannot stop someone with direct database access.
"""

import hashlib
import hmac
import json
from decimal import Decimal, InvalidOperation

SNAPSHOT_VERSION = 2
SNAPSHOT_PREFIX = "v2:"
HEADER_TEXT = (
    "company", "customer", "patient", "ref_practitioner", "currency",
    "selling_price_list", "debit_to", "set_warehouse",
)
HEADER_FLAGS = ("update_stock", "is_pos", "is_return", "is_debit_note")
HEADER_NUMBERS = ("total_taxes_and_charges", "paid_amount", "discount_amount", "additional_discount_percentage", "write_off_amount")
LINE_TEXT = (
    "item_code", "batch_no", "uom", "stock_uom", "warehouse",
    "serial_and_batch_bundle", "income_account", "cost_center",
)
LINE_NUMBERS = ("qty", "rate", "price_list_rate", "conversion_factor", "discount_percentage", "discount_amount")


def _num(value):
    try:
        number = Decimal(str(0 if value is None else value))
        if not number.is_finite():
            raise ValueError("not finite")
        return format(number.quantize(Decimal("0.000001")), "f")
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Invalid number in invoice snapshot.") from exc


def _text(value):
    return "" if value is None else str(value)


def _legacy_snapshot(doc):
    header = {name: _text(doc.get(name)) for name in HEADER_TEXT}
    header.update({name: "1" if doc.get(name) else "0" for name in HEADER_FLAGS})
    header.update({name: _num(doc.get(name)) for name in HEADER_NUMBERS})
    header["tax_rows"] = len(doc.get("taxes") or [])
    header["advance_rows"] = len(doc.get("advances") or [])
    lines = []
    for row in doc.get("items") or []:
        line = {name: _text(row.get(name)) for name in LINE_TEXT}
        line.update({name: _num(row.get(name)) for name in LINE_NUMBERS})
        lines.append(line)
    return {"version": 1, "header": header, "lines": lines}


EXTRA_HEADER_TEXT = (
    "posting_date", "posting_time", "due_date", "remarks", "cost_center", "project",
    "finance_book", "apply_discount_on", "taxes_and_charges", "return_against",
)
EXTRA_HEADER_NUMBERS = (
    "docstatus", "conversion_rate", "plc_conversion_rate", "total", "base_total",
    "net_total", "base_net_total", "grand_total", "base_grand_total", "rounded_total",
    "base_rounded_total", "rounding_adjustment", "base_rounding_adjustment",
    "outstanding_amount", "base_total_taxes_and_charges", "base_paid_amount",
    "base_write_off_amount", "base_discount_amount", "total_advance",
)
EXTRA_LINE_TEXT = ("serial_no", "project", "expense_account", "item_tax_template")
EXTRA_LINE_NUMBERS = (
    "stock_qty", "amount", "base_amount", "base_rate", "net_rate", "base_net_rate",
    "net_amount", "base_net_amount", "use_serial_batch_fields",
)


def _exact_number(value):
    try:
        number = Decimal(str(0 if value in (None, "") else value))
        if not number.is_finite():
            raise ValueError("not finite")
        if not number:
            return "0"
        rendered = format(number, "f")
        return rendered.rstrip("0").rstrip(".") if "." in rendered else rendered
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Invalid number in invoice snapshot.") from exc


def canonical_snapshot(doc, dimensions=()):
    # Read values already normalized by ERPNext persistence. Preserve all stored
    # digits so sites with higher field precision do not share a rounded hash.
    dimensions = tuple(sorted(set(dimensions)))
    header = {field: _text(doc.get(field)) for field in HEADER_TEXT + EXTRA_HEADER_TEXT + dimensions}
    header.update({field: _exact_number(doc.get(field)) for field in HEADER_NUMBERS + EXTRA_HEADER_NUMBERS})
    header.update({field: "1" if doc.get(field) else "0" for field in HEADER_FLAGS})
    for table in ("taxes", "advances", "payments", "packed_items"):
        header[table] = len(doc.get(table) or [])
    header["payment_schedule"] = [
        {
            "due_date": _text(row.get("due_date")),
            "payment_term": _text(row.get("payment_term")),
            **{field: _exact_number(row.get(field)) for field in (
                "invoice_portion", "payment_amount", "base_payment_amount", "paid_amount",
                "outstanding", "discounted_amount",
            )},
        }
        for row in doc.get("payment_schedule") or []
    ]
    lines = []
    for row in doc.get("items") or []:
        line = {field: _text(row.get(field)) for field in LINE_TEXT + EXTRA_LINE_TEXT + dimensions}
        line.update({field: _exact_number(row.get(field)) for field in LINE_NUMBERS + EXTRA_LINE_NUMBERS})
        lines.append(line)
    return {"version": SNAPSHOT_VERSION, "header": header, "lines": lines}


def _digest(snapshot):
    text = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def snapshot_hash(doc, dimensions=()):
    return SNAPSHOT_PREFIX + _digest(canonical_snapshot(doc, dimensions))


def assert_snapshot_matches(doc, expected_hash, dimensions=(), *, allow_legacy=False):
    if not expected_hash:
        raise ValueError("The linked draft has no integrity snapshot; administrator review is required.")
    expected = str(expected_hash)
    if expected.startswith(SNAPSHOT_PREFIX):
        actual = snapshot_hash(doc, dimensions)
    elif allow_legacy and len(expected) == 64 and all(c in "0123456789abcdef" for c in expected):
        actual = _digest(_legacy_snapshot(doc))
    else:
        raise ValueError("The linked draft has a legacy or unknown snapshot; administrator review is required.")
    if not hmac.compare_digest(actual, expected):
        raise ValueError("The linked draft no longer matches its original snapshot; administrator review is required.")
