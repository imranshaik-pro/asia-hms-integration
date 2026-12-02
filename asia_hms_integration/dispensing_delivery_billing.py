"""Offline validation of ERPNext Delivery Note to Sales Invoice projections."""

from fractions import Fraction

from asia_hms_integration.dispensing_request_validation import _quantity


def _identity(*values):
    return all(isinstance(value, str) and value and value == value.strip() for value in values)


def _flag(value, expected):
    return type(value) is int and value == expected


def _stock_quantity(row, approved_factors):
    if not _identity(row.item_code, row.uom, row.stock_uom, row.warehouse):
        raise ValueError("Delivery billing requires exact item, UOM and warehouse identities.")
    key = (row.item_code, row.uom, row.stock_uom)
    factor = Fraction(_quantity(row.conversion_factor, "Native conversion factor"))
    approved = Fraction(_quantity(approved_factors.get(key), "Approved conversion factor"))
    quantity = Fraction(_quantity(row.qty, "Native row quantity"))
    stock = Fraction(_quantity(row.stock_qty, "Native stock quantity"))
    if (not factor or factor != approved or (row.uom == row.stock_uom and factor != 1)
            or not quantity or stock != quantity * factor):
        raise ValueError("Native row quantity or UOM conversion differs from approval.")
    return stock


def validate_delivery_billing(delivery, invoice, *, owned_rows, approved_factors):
    """Check a full, stock-neutral invoice draft for one owned outbound delivery.

    The caller supplies trusted current ERPNext projections, a locked ASIA
    ownership snapshot mapping Delivery Note Item names to
    (item, warehouse, stock UOM, stock quantity) tuples,
    and item-specific conversion factors approved independently of the invoice.
    This does not authorize, create, submit or post a document.
    """
    if (not _identity(delivery.name, delivery.company, delivery.customer, delivery.currency)
            or not _flag(delivery.docstatus, 1) or not _flag(delivery.is_return, 0)
            or not _flag(invoice.docstatus, 0) or not _flag(invoice.update_stock, 0)
            or not _flag(invoice.is_return, 0) or not _flag(invoice.is_pos, 0)
            or (delivery.company, delivery.customer, delivery.currency)
            != (invoice.company, invoice.customer, invoice.currency)):
        raise ValueError("A submitted outbound delivery and scoped stock-neutral draft are required.")

    sources = {}
    for row in delivery.items:
        owned = owned_rows.get(row.name)
        if (not _identity(row.name) or row.name in sources or owned is None
                or (row.item_code, row.warehouse, row.stock_uom) != owned[:3]
                or _stock_quantity(row, approved_factors) != Fraction(_quantity(owned[3], "Owned stock quantity"))):
            raise ValueError("Native delivery rows differ from dispensing ownership.")
        sources[row.name] = row
    if not sources or sources.keys() != owned_rows.keys():
        raise ValueError("Dispensing ownership must cover every native delivery row.")

    seen = set()
    for row in invoice.items:
        source = sources.get(row.dn_detail)
        if (row.delivery_note != delivery.name or source is None or row.dn_detail in seen
                or (row.item_code, row.warehouse, row.stock_uom, row.uom)
                != (source.item_code, source.warehouse, source.stock_uom, source.uom)
                or _stock_quantity(row, approved_factors) != Fraction(_quantity(
                    owned_rows[row.dn_detail][3], "Owned stock quantity"
                ))):
            raise ValueError("Invoice rows must exactly reference the owned delivery rows.")
        seen.add(row.dn_detail)
    if seen != sources.keys():
        raise ValueError("Invoice draft must cover every owned delivery row.")
