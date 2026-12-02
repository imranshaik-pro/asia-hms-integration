import importlib
import sys
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch


class FakeAdapter:
    def __init__(self):
        self.pending = []
        self.durable = []
        self.active = False
        self.failure = None
        self.read_history = Mock()
        self.read_stock = Mock()

    @contextmanager
    def transaction(self):
        self.active = True
        try:
            yield
        except BaseException:
            self.pending.clear()
            raise
        else:
            self.durable.extend(self.pending)
            self.pending.clear()
        finally:
            self.active = False

    def post_stock(self, request, uom):
        assert self.active
        self.pending.append("voucher")
        if self.failure:
            raise self.failure
        return "Delivery Note", "DN-1"


class AtomicDispensingTests(unittest.TestCase):
    def setUp(self):
        self.adapter = FakeAdapter()
        self.prepare = Mock(side_effect=self.prepare_locked)
        self.record = Mock(side_effect=self.insert_event)
        self.outcome = ("new", None)
        self.event_failure = None
        with patch.dict(sys.modules, {
            "asia_hms_integration.dispensing_transaction": SimpleNamespace(prepare_locked_dispensing=self.prepare),
            "asia_hms_integration.dispensing_event": SimpleNamespace(record_locked_dispensing_event=self.record),
        }):
            self.service = importlib.import_module("asia_hms_integration.dispensing_atomic")

    def prepare_locked(self, *args, **kwargs):
        self.assertTrue(self.adapter.active)
        self.assertEqual(self.adapter.pending, [])
        return self.outcome

    def insert_event(self, request, uom, *, voucher_type, voucher_name):
        self.assertTrue(self.adapter.active)
        self.assertEqual(self.adapter.pending, ["voucher"])
        self.assertEqual((voucher_type, voucher_name), ("Delivery Note", "DN-1"))
        self.adapter.pending.append("event")
        if self.event_failure:
            raise self.event_failure
        return "EVENT-1"

    def run_request(self):
        return self.service.run_atomic_dispensing("synthetic-request", "Nos", self.adapter)

    def test_new_request_commits_voucher_and_event_together(self):
        self.assertEqual(self.run_request(), "EVENT-1")
        self.assertEqual(self.adapter.durable, ["voucher", "event"])

    def test_identical_retry_posts_nothing(self):
        self.outcome = ("retry", "EXISTING")
        self.assertEqual(self.run_request(), "EXISTING")
        self.record.assert_not_called()
        self.assertEqual(self.adapter.durable, [])

    def test_invalid_preparation_result_never_posts(self):
        self.outcome = ("retry", None)
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            self.run_request()
        self.record.assert_not_called()
        self.assertEqual(self.adapter.durable, [])

    def test_failed_voucher_creation_keeps_no_event_or_voucher(self):
        self.adapter.failure = RuntimeError("voucher error")
        with self.assertRaisesRegex(RuntimeError, "voucher error"):
            self.run_request()
        self.record.assert_not_called()
        self.assertEqual(self.adapter.durable, [])
        self.assertEqual(self.adapter.pending, [])

    def test_insert_errors_roll_back_voucher_and_propagate(self):
        for message in ("duplicate request", "duplicate voucher", "deadlock", "unexpected insert error"):
            self.event_failure = RuntimeError(message)
            with self.subTest(message=message), self.assertRaisesRegex(RuntimeError, message):
                self.run_request()
            self.assertEqual(self.adapter.durable, [])
            self.assertEqual(self.adapter.pending, [])
