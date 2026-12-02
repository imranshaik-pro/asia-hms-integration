"""Dormant orchestration. Only a synthetic adapter exists."""

from asia_hms_integration.dispensing_event import record_locked_dispensing_event
from asia_hms_integration.dispensing_transaction import prepare_locked_dispensing


def run_atomic_dispensing(request, uom, adapter):
    """Use one adapter-owned transaction for locks, stock voucher and event.

    The adapter must supply current reads, and post_stock must use the same
    connection and never commit. transaction() must roll back and propagate
    every exception, including uniqueness conflicts and deadlocks.
    """
    with adapter.transaction():
        outcome, existing = prepare_locked_dispensing(
            request, uom, read_history=adapter.read_history, read_stock=adapter.read_stock,
        )
        if outcome == "retry" and existing:
            return existing
        if outcome != "new" or existing is not None:
            raise ValueError("Unexpected dispensing preparation result.")
        voucher_type, voucher_name = adapter.post_stock(request, uom)
        return record_locked_dispensing_event(request, uom, voucher_type=voucher_type, voucher_name=voucher_name)
