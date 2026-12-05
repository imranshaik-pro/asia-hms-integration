"""Bounded diagnostic records. These are never native acceptance markers."""

from contextlib import contextmanager
import json


EXCEPTIONS = {
    "AssertionError", "AttributeError", "DoesNotExistError", "DuplicateEntryError",
    "LinkExistsError", "LinkValidationError", "MandatoryError", "PermissionError",
    "QueryDeadlockError", "QueryTimeoutError", "RuntimeError", "TimestampMismatchError",
    "TypeError", "ValidationError", "ValueError",
}
CLASSIFICATION = {
    "DoesNotExistError": "source-or-fixture",
    "DuplicateEntryError": "ownership-or-transaction",
    "LinkValidationError": "source-or-fixture",
    "MandatoryError": "validation",
    "PermissionError": "actor-or-permission",
    "QueryDeadlockError": "locking",
    "QueryTimeoutError": "locking",
    "TimestampMismatchError": "locking",
    "ValidationError": "validation",
}
REASONS = {
    "Consultation preparation is disabled.": "actor-or-configuration",
    "Consultation preparation denied.": "actor-or-permission",
    "Use the guarded consultation draft operation.": "generic-insert-guard",
    "Consultation preparation requires reconciliation.": "source-tariff-or-validation",
    "Registration preparation denied.": "actor-or-permission",
    "Registration preparation is disabled.": "actor-or-configuration",
    "Registration preparation request is invalid.": "validation",
}
CHECKPOINTS = {
    "consultation": frozenset("""
        setup source tariff role grants native-permissions baseline configuration
        wrong-company generic-insert origin-disable origin-denial rollback origin-enable
        concurrent-dispatch concurrent-first concurrent-second concurrent-ownership replay
        invoice-readback invoice-line origin-readback neutrality submit unsafe-edit revocation
        revoked-request final-state cleanup
    """.split()),
    "registration": frozenset("""
        setup schema role actor patient-fixtures grants baseline configuration exact distinct
        review concurrent-dispatch concurrent-first concurrent-second forged-insert wrong-clinic
        persistence patient-count decision-count review-state revocation revoked-request final-state cleanup
    """.split()),
}
STATE_FIELDS = {
    "invoice", "invoiceLine", "origin", "comment", "version", "stock", "gl", "payment",
    "patient", "decision", "ledgerSnapshot",
}


def exception_name(value):
    return value if type(value) is str and value in EXCEPTIONS else "unclassified"


def response_detail(result):
    status, payload = result
    status = status if type(status) is int and 100 <= status <= 599 else None
    payload = payload if type(payload) is dict else {}
    kind = exception_name(payload.get("exc_type"))
    reason = CLASSIFICATION.get(kind, "unclassified")
    raw = payload.get("exception")
    if type(raw) is str and len(raw) <= 512:
        # Only recognize a complete reviewed message, never return any substring.
        _, separator, message = raw.rpartition(": ")
        reason = REASONS.get(message if separator else raw, reason)
    return {"httpStatus": status, "nativeException": kind, "reason": reason,
            "messageIsObject": type(payload.get("message")) is dict}


class RequiredResponseError(AssertionError):
    """Keep the original assertion contract and expose only a typed response."""

    def __init__(self, result, label):
        self.detail = response_detail(result)
        # The legacy label is intentionally absent from the emitted record.
        super().__init__(
            f"Required native response was not returned (HTTP {self.detail['httpStatus']}, "
            f"{self.detail['nativeException']})."
        )

    def report(self):
        print("Stage A required response diagnostic: " + json.dumps(
            {"expectedStatus": 200, **self.detail}, sort_keys=True,
        ), flush=True)


class ProbeFailure(AssertionError):
    """A fixed, safe assertion message with separately constructed metadata."""


class Probe:
    def __init__(self, scenario):
        if scenario not in CHECKPOINTS:
            raise ValueError("Unreviewed diagnostic scenario.")
        self.scenario = scenario
        self.phase = "setup"
        self.baseline = None
        self.snapshot = None

    def at(self, phase):
        if phase not in CHECKPOINTS[self.scenario]:
            raise ValueError("Unreviewed diagnostic checkpoint.")
        self.phase = phase

    def emit(self, **detail):
        print("Stage A probe diagnostic: " + json.dumps(
            {"scenario": self.scenario, "checkpoint": self.phase, **detail}, sort_keys=True,
        ), flush=True)

    def observe(self, phase, result):
        self.at(phase)
        self.emit(**response_detail(result))

    def require(self, condition, *, actual=False, expected=True, **detail):
        if not condition:
            expected = expected if type(expected) in (int, bool) else None
            actual = actual if type(actual) in (int, bool) else None
            self.emit(expected=expected, actual=actual, **detail)
            raise ProbeFailure("Native probe assertion failed.")

    def message(self, result):
        status, payload = result
        detail = response_detail(result)
        self.require(status == 200 and isinstance(payload.get("message"), dict),
                     expected=200, actual=detail["httpStatus"], **detail)
        return payload["message"]

    def deny(self, result):
        status, payload = result
        detail = response_detail(result)
        self.require(status == 403 and payload.get("exc_type") == "PermissionError",
                     expected=403, actual=detail["httpStatus"], **detail)

    def compare(self, before, after):
        # Values can contain raw row IDs; only emit counts and equality flags.
        summary = {}
        for key in sorted(before.keys() & after.keys() & STATE_FIELDS):
            left, right = before[key], after[key]
            state = {"unchanged": left == right}
            if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)) and key != "ledgerSnapshot":
                state.update(before=len(left), after=len(right))
            elif type(left) is int and type(right) is int:
                state.update(before=left, after=right)
            summary[key] = state
        self.emit(state=summary)
        self.require(before == after)

    @contextmanager
    def collect(self):
        try:
            yield self
        except Exception as error:
            kind = exception_name(type(error).__name__)
            reason = "assertion" if isinstance(error, AssertionError) else CLASSIFICATION.get(kind, "operation-error")
            self.emit(exception=kind, reason=reason)
            if self.snapshot is not None:
                try:
                    current = self.snapshot()
                    self.compare(self.baseline, current)
                except ProbeFailure:
                    pass  # The comparison was emitted already.
                except Exception:
                    self.emit(stateAvailable=False)
            raise
