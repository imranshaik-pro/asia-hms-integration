"""Bounded diagnostic records. These are never native acceptance markers."""

from contextlib import contextmanager
from contextvars import ContextVar
import json
from traceback import walk_tb
from unittest.mock import patch


EXCEPTIONS = {
    "AssertionError", "AttributeError", "DoesNotExistError", "DuplicateEntryError",
    "LinkExistsError", "LinkValidationError", "MandatoryError", "PermissionError",
    "QueryDeadlockError", "QueryTimeoutError", "RuntimeError", "TimestampMismatchError",
    "TypeError", "ValidationError", "ValueError", "OperationalError", "InternalError",
    "IntegrityError", "DatabaseError", "ProgrammingError", "InterfaceError",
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
        unprivileged-actor missing-company-grant wrong-company missing-patient-grant missing-customer-grant unsigned-source wrong-patient missing-tariff invalid-tariff wrong-tariff-currency stock-tariff generic-insert origin-disable origin-denial rollback origin-enable late-rollback
        sequential-create sequential-replay sequential-readback concurrent-baseline
        concurrent-dispatch concurrent-first concurrent-second concurrent-ownership replay peer-owned-draft-denial
        invoice-readback invoice-line origin-readback neutrality finance-unapproved-roles submit unsafe-edit revocation
        revoked-request final-state cleanup
    """.split()),
    "registration": frozenset("""
        setup schema role actor patient-fixtures grants baseline configuration exact distinct
        review shared-attribute-review sequential-create sequential-replay concurrent-baseline
        concurrent-dispatch concurrent-first concurrent-second forged-insert wrong-clinic late-rollback
        persistence patient-count decision-count review-state supervisor-denial supervisor-rollback supervisor-resolution
        supervisor-revocation revocation revoked-request final-state cleanup
    """.split()),
}
STATE_FIELDS = {
    "invoice", "invoiceLine", "origin", "comment", "version", "stock", "gl", "payment",
    "patient", "contact", "customer", "decision", "ledgerSnapshot",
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
    detail = {"httpStatus": status, "nativeException": kind, "reason": reason,
              "messageIsObject": type(payload.get("message")) is dict}
    message = payload.get("message")
    if type(message) is dict and ("action" in message or "reason" in message):
        action, code = message.get("action"), message.get("reason")
        detail["decisionAction"] = action if type(action) is str and action in {
            "existing", "review", "new",
        } else "unclassified"
        detail["decisionReason"] = code if type(code) is str and code in {
            "confirmed-internal-id", "possible-duplicate", "no-matching-candidate",
            "incomplete-identity", "inconsistent-candidates", "internal-id-conflict",
        } else "unclassified"
    return detail


# Trace only exact source functions, not exception text, locals, SQL or request data.
# These labels describe the frames observed, not proof of transaction safety.
NATIVE_PHASES = {
    ("registration_preparation_api", "prepare_identity"): "registration-entry",
    ("registration_preparation_api", "can_register"): "actor-lock",
    ("registration_preparation_api", "_grants"): "scope-lock",
    ("native_initial_release", "prepare_registration"): "registration-transaction",
    ("initial_release_stores", "check_request"): "decision-lock",
    ("initial_release_stores", "record_decision"): "decision-write",
    ("initial_release_stores", "_insert"): "document-write",
    ("initial_release_stores", "_current"): "current-read",
    ("consultation_preparation_api", "prepare_draft"): "consultation-entry",
    ("consultation_preparation_api", "can_prepare"): "actor-lock",
    ("consultation_preparation_api", "_grant"): "scope-lock",
    ("consultation_preparation_api", "lock_customer_scope"): "customer-lock",
    ("consultation_preparation_api", "read_approved_tariff"): "tariff-read",
    ("native_initial_release", "prepare_native_consultation"): "consultation-transaction",
    ("native_initial_release", "savepoint"): "savepoint-or-rollback",
    ("native_initial_release", "lock_encounter"): "encounter-lock",
    ("native_initial_release", "read_owned_draft"): "origin-or-invoice-read",
    ("native_initial_release", "insert_draft"): "invoice-write",
    ("initial_release_stores", "insert_origin"): "origin-write",
    ("initial_release_stores", "record_preparation"): "audit-read",
    ("consultation_draft_service", "prepare_consultation_draft"): "consultation-orchestration",
}
FRAMEWORK_PHASES = {
    ("frappe.app", "application"): "native-request",
    ("frappe.app", "sync_database"): "native-request-commit",
    ("frappe.app", "handle_exception"): "native-exception-handler",
    ("frappe.database.database", "sql"): "native-sql",
    ("frappe.database.database", "rollback"): "native-rollback",
}
DB_MODULES = {"MySQLdb", "MySQLdb._exceptions", "pymysql.err", "mariadb", "mariadb._mariadb"}


def native_failure_detail(error):
    chain = []
    seen = set()
    while error is not None and id(error) not in seen and len(chain) < 6:
        seen.add(id(error))
        detail = {"exception": exception_name(type(error).__name__), "phases": []}
        if type(error).__module__ in DB_MODULES and error.args:
            code = error.args[0]
            if type(code) is int and 1000 <= code <= 9999:
                detail["mariaDbCode"] = code
        for frame, line in walk_tb(error.__traceback__):
            module = frame.f_globals.get("__name__", "")
            prefix = "asia_hms_integration."
            if type(module) is str and module.startswith(prefix):
                key = (module[len(prefix):], frame.f_code.co_name)
                if key in NATIVE_PHASES:
                    detail["phases"].append({"phase": NATIVE_PHASES[key], "line": line})
            elif type(module) is str and (module, frame.f_code.co_name) in FRAMEWORK_PHASES:
                detail["phases"].append({"phase": FRAMEWORK_PHASES[(module, frame.f_code.co_name)], "line": line})
        detail["phases"] = detail["phases"][-12:]
        chain.append(detail)
        error = error.__cause__ if error.__cause__ is not None else error.__context__
    return chain


@contextmanager
def observe_native_requests(app, probe, rpc, recovery_class=None):
    """Observe only requests in this probe; delegate unchanged to native handlers.

    The request label is context-local, including the concurrent workers. This
    harness never retries, changes responses, or intercepts application writes.
    """
    active = ContextVar("stage_a_native_request", default=None)
    original = app.handle_exception

    def report(boundary, error):
        phase = active.get()
        if phase is not None:
            print("Stage A native exception diagnostic: " + json.dumps({
                "scenario": probe.scenario, "checkpoint": phase, "boundary": boundary,
                "chain": native_failure_detail(error),
            }, sort_keys=True), flush=True)

    def handle(error):
        report("frappe-handle-exception", error)
        try:
            return original(error)
        except Exception as handler_error:
            report("frappe-exception-handler-failed", handler_error)
            raise

    def invoke(*args, diagnostic_phase=None, **kwargs):
        phase = diagnostic_phase if diagnostic_phase is not None else probe.phase
        if phase not in CHECKPOINTS[probe.scenario]:
            raise ValueError("Unreviewed request checkpoint.")
        token = active.set(phase)
        try:
            result = rpc(*args, **kwargs)
            print("Stage A native response diagnostic: " + json.dumps({
                "scenario": probe.scenario, "checkpoint": phase, **response_detail(result),
            }, sort_keys=True), flush=True)
            return result
        except Exception as error:
            report("rpc-raised", error)
            raise
        finally:
            active.reset(token)

    def observe_replay(recovery, prepare):
        original_prepare = prepare
        phase = active.get()
        attempts = 0
        eligible_conflict = False

        def observed_prepare():
            nonlocal attempts, eligible_conflict
            attempts += 1
            if attempts == 2 and eligible_conflict:
                print("Stage A native recovery diagnostic: " + json.dumps({
                    "scenario": probe.scenario, "checkpoint": phase, "attempt": 2,
                    "mariaDbCode": 1020, "fullRollbackReturned": True,
                }, sort_keys=True), flush=True)
            try:
                return original_prepare()
            except Exception as error:
                eligible_conflict = (attempts == 1 and error is recovery.conflict
                                     and isinstance(error, recovery.frappe.QueryDeadlockError)
                                     and error.__cause__ is not None
                                     and error.__cause__.args[:1] == (1020,))
                raise

        return original_run(recovery, observed_prepare if phase is not None else prepare)

    with patch.object(app, "handle_exception", handle):
        if recovery_class is None:
            yield invoke
        else:
            original_run = recovery_class.run
            with patch.object(recovery_class, "run", observe_replay):
                yield invoke


def inject_late_validation(owner_type, method, validation_error, request):
    """Raise after native persistence inside one disposable request."""
    original = getattr(owner_type, method)
    observed = False

    def fail_after_write(instance, *args, **kwargs):
        nonlocal observed
        original(instance, *args, **kwargs)
        observed = True
        raise validation_error("Synthetic late transaction rollback control.")

    with patch.object(owner_type, method, fail_after_write):
        status, payload = request()
    if (not observed or status != 417 or type(payload) is not dict
            or payload.get("exc_type") != validation_error.__name__):
        raise ProbeFailure("Late rollback control did not reach the expected failure.")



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
