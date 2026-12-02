"""Dormant ERPNext v16.52.1 Delivery Note bundle projection."""

from decimal import Decimal, InvalidOperation
from fractions import Fraction

from asia_hms_integration.dispensing_delivery_billing import _flag, _identity, _stock_quantity


def _outbound_quantity(value):
    try:
        signed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Invalid native outbound quantity.") from exc
    if not signed.is_finite() or signed >= 0:
        raise ValueError("Native outward bundle quantities must be negative.")
    return -Fraction(signed)


def project_delivery_ownership(delivery, fill, row_sources, bundles, *, approved_factors):
    """Derive billing ownership from a submitted batch-only dispense snapshot.

    The caller supplies scoped, current native documents and an independently
    captured map from Delivery Note Item name to prescription line identity.
    Bundles alone do not prove that the native stock and GL ledgers posted.
    """
    if (not _identity(delivery.name, delivery.company) or delivery.company != fill.pharmacy
            or not _flag(delivery.docstatus, 1) or not _flag(delivery.is_return, 0)):
        raise ValueError("A submitted outbound pharmacy Delivery Note is required.")

    expected = {line.identity: Fraction(line.quantity) for line in fill.allocations}
    owned = {}
    used_bundles = set()
    for row in delivery.items:
        source = row_sources.get(row.name)
        bundle_name = row.serial_and_batch_bundle
        if (not _identity(row.name, source, bundle_name) or row.name in owned
                or bundle_name in used_bundles):
            raise ValueError("Delivery row or batch bundle ownership is incomplete or duplicated.")
        bundle = bundles.get(bundle_name)
        if (bundle is None or (bundle.name, bundle.company, bundle.item_code, bundle.warehouse,
                               bundle.voucher_type, bundle.voucher_no, bundle.voucher_detail_no,
                               bundle.type_of_transaction) != (
                bundle_name, delivery.company, row.item_code, row.warehouse,
                "Delivery Note", delivery.name, row.name, "Outward"
            ) or not _flag(bundle.docstatus, 1) or not _flag(bundle.is_cancelled, 0)):
            raise ValueError("Batch bundle provenance does not match the delivery row.")

        observed = {}
        for entry in bundle.entries:
            if (not _identity(entry.batch_no) or entry.batch_no in observed
                    or entry.serial_no or entry.warehouse != row.warehouse):
                raise ValueError("Batch bundle contains unsupported or ambiguous entries.")
            observed[entry.batch_no] = _outbound_quantity(entry.qty)
        stock_quantity = _stock_quantity(row, approved_factors)
        if not observed or sum(observed.values()) != stock_quantity:
            raise ValueError("Batch bundle total differs from the delivery stock quantity.")
        for batch, quantity in observed.items():
            identity = (source, row.item_code, batch, row.warehouse, row.stock_uom)
            if expected.pop(identity, None) != quantity:
                raise ValueError("Batch issue differs from the exact owned fill allocation.")
        used_bundles.add(bundle_name)
        owned[row.name] = (row.item_code, row.warehouse, row.stock_uom, row.stock_qty)

    if not owned or owned.keys() != row_sources.keys() or used_bundles != bundles.keys() or expected:
        raise ValueError("Delivery snapshot must cover the complete owned fill.")
    return owned


def validate_quarantine_return_header(original, draft):
    """Reject auto-credit and wrong original scope on a physical return draft.

    This is a header precondition only. Custody, authorized destination,
    exact return rows and native receipt effects must be checked separately.
    """
    if (not _identity(original.name, original.company, original.customer)
            or not _flag(original.docstatus, 1) or not _flag(original.is_return, 0)
            or not _flag(draft.docstatus, 0) or not _flag(draft.is_return, 1)
            or not _flag(draft.issue_credit_note, 0)
            or (draft.return_against, draft.company, draft.customer)
            != (original.name, original.company, original.customer)):
        raise ValueError("A scoped physical return draft with Issue Credit Note off is required.")
