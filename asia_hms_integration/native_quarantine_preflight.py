"""Read-only composition of return history and quarantine draft guards."""

from asia_hms_integration.dispensing_quarantine_projection import validate_quarantine_projection
from asia_hms_integration.dispensing_returns import _assert_source, _consume, _history


def preflight_quarantine_intake(claim, reader):
    """Use an authorized, locked intake snapshot without writing a draft."""
    if claim.disposition != "quarantine":
        raise ValueError("This preflight requires a quarantine intake.")
    reader.authorize(claim.actor, claim.scope, claim.disposition)
    with reader.transaction():
        state = reader.read_locked_snapshot(claim.scope, claim.original)
        _assert_source(claim, state.original)
        policy = state.quarantine_policy
        if (not state.original.voucher_submitted or policy.enabled is not True
                or policy.company != claim.scope[4]):
            raise ValueError("A current voucher and company quarantine configuration are required.")
        ceilings, consumed, requests = _history(state.original, state.return_history)
        existing = requests.get(claim.request_key)
        if existing is not None:
            if existing.claim.payload_hash != claim.payload_hash:
                raise ValueError("Return request key conflicts with committed history.")
            return existing.name
        _consume(claim, ceilings, consumed)
        validate_quarantine_projection(
            state.delivery, state.draft, claim, state.rows, approved_warehouse=policy.warehouse,
        )
        return None
