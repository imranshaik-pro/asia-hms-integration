import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from asia_hms_integration.native_initial_release import PreparationRecovery, savepoint


class QueryDeadlockError(Exception):
    pass


def conflict(code=1020):
    error = QueryDeadlockError()
    error.__cause__ = RuntimeError(code)
    return error


class TestPreparationRecovery(unittest.TestCase):
    def setUp(self):
        self.db = Mock(db_type="mariadb", transaction_writes=0, _disable_transaction_control=False)
        self.frappe = SimpleNamespace(
            db=self.db, QueryDeadlockError=QueryDeadlockError,
            request=SimpleNamespace(method="POST", path="/api/method/prepare"),
        )
        self.original = conflict()

    def run_preparation(self, read, write=lambda: None, authorize=lambda: None):
        recovery = PreparationRecovery(self.frappe, "prepare")

        def attempt():
            with savepoint(self.frappe, recovery):
                authorize()
                with recovery.ownership_read():
                    existing = read()
                return existing if existing is not None else write()

        return recovery.run(attempt)

    def test_fresh_replay_returns_committed_owner_without_second_write(self):
        read = Mock(side_effect=[self.original, "existing"])
        write = Mock()
        authorize = Mock()
        self.assertEqual(self.run_preparation(read, write, authorize), "existing")
        self.db.rollback.assert_called_once_with()
        self.assertEqual(authorize.call_count, 2)
        write.assert_not_called()

    def test_exhaustion_preserves_original_chain_of_final_attempt(self):
        last = conflict()
        with self.assertRaises(QueryDeadlockError) as caught:
            self.run_preparation(Mock(side_effect=[self.original, last]))
        self.assertIs(caught.exception, last)
        self.assertEqual(caught.exception.__cause__.args, (1020,))
        self.assertEqual(self.db.rollback.call_count, 2)

    def test_missing_savepoint_cannot_replace_original(self):
        self.db.rollback.side_effect = RuntimeError(1305)
        with self.assertRaises(QueryDeadlockError) as caught:
            self.run_preparation(Mock(side_effect=self.original))
        self.assertIs(caught.exception, self.original)
        self.assertEqual(caught.exception.__cause__.args, (1020,))
        self.db.rollback.assert_called_once_with()

    def test_other_error_preserved_when_savepoint_is_missing(self):
        self.db.rollback.side_effect = RuntimeError(1305)
        original = ValueError("invoice validation")
        with self.assertRaises(ValueError) as caught:
            self.run_preparation(Mock(side_effect=original))
        self.assertIs(caught.exception, original)
        self.assertIn("savepoint rollback failed", caught.exception.__notes__[0])
        self.assertIn("save_point", self.db.rollback.call_args.kwargs)

    def test_rollback_failure_never_replays(self):
        self.db.rollback.side_effect = ConnectionError()
        read = Mock(side_effect=self.original)
        with self.assertRaises(QueryDeadlockError) as caught:
            self.run_preparation(read)
        self.assertIs(caught.exception, self.original)
        self.assertIn("replay suppressed", caught.exception.__notes__[0])
        read.assert_called_once()

    def test_revocation_on_replay_prevents_second_read_and_write(self):
        read = Mock(side_effect=self.original)
        write = Mock()
        with self.assertRaises(PermissionError):
            self.run_preparation(read, write, Mock(side_effect=[None, PermissionError()]))
        read.assert_called_once()
        write.assert_not_called()

    def test_post_write_conflict_never_replays(self):
        read = Mock(return_value=None)
        write = Mock(side_effect=self.original)
        with self.assertRaises(QueryDeadlockError):
            self.run_preparation(read, write)
        write.assert_called_once()
        self.assertIn("save_point", self.db.rollback.call_args.kwargs)

    def test_unrelated_error_and_non_rpc_never_replay(self):
        cases = [(conflict(1213), "POST", 0), (PermissionError(), "POST", 0),
                 (self.original, "GET", 0), (self.original, "POST", 1)]
        for error, method, writes in cases:
            with self.subTest(error=type(error), method=method, writes=writes):
                self.frappe.request.method = method
                self.db.transaction_writes = writes
                read = Mock(side_effect=error)
                with self.assertRaises(type(error)):
                    self.run_preparation(read)
                read.assert_called_once()
                self.assertIn("save_point", self.db.rollback.call_args.kwargs)

    def test_appointment_deadlock_replays_only_after_read_only_full_rollback(self):
        for writes in (0, 1):
            with self.subTest(writes=writes):
                self.db.reset_mock()
                self.db.transaction_writes = writes
                recovery = PreparationRecovery(self.frappe, "prepare", conflict_codes=(1020, 1213))
                operation = Mock(side_effect=[conflict(1213), "fresh"])

                def attempt():
                    with savepoint(self.frappe, recovery), recovery.ownership_read():
                        return operation()

                if writes:
                    with self.assertRaises(QueryDeadlockError):
                        recovery.run(attempt)
                    operation.assert_called_once()
                    self.assertIn("save_point", self.db.rollback.call_args.kwargs)
                else:
                    self.assertEqual(recovery.run(attempt), "fresh")
                    self.assertEqual(operation.call_count, 2)
                    self.db.rollback.assert_called_once_with()
