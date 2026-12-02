import unittest
from dataclasses import replace

from dispensing_request_validation import DispensingRequest, validate_dispensing_request


class DispensingRequestTests(unittest.TestCase):
    def setUp(self):
        self.request = DispensingRequest(
            "HANDOFF", "REQUEST-1", "ENCOUNTER", "LINE-1", "ITEM", "BATCH", "WAREHOUSE", "PHARMACIST", "0.2"
        )

    def test_exact_remainder_is_allowed(self):
        self.assertEqual(validate_dispensing_request(self.request, authorized="0.3", committed="0.1"), "new")

    def test_overfill_and_competing_request_after_commit_are_rejected(self):
        for committed in ("0.10000000000000000000000000001", "0.3", "0.4"):
            with self.subTest(committed=committed), self.assertRaisesRegex(ValueError, "remainder"):
                validate_dispensing_request(self.request, authorized="0.3", committed=committed)

    def test_partial_is_disabled_unless_explicitly_enabled(self):
        for setting in (False, "true", 1):
            with self.subTest(setting=setting), self.assertRaisesRegex(ValueError, "Partial"):
                validate_dispensing_request(self.request, authorized=1, committed=0, allow_partial=setting)
        self.assertEqual(
            validate_dispensing_request(self.request, authorized=1, committed=0, allow_partial=True), "new"
        )

    def test_identical_retry_after_commit_does_not_consume_remainder(self):
        retry = replace(self.request, quantity="0.200")
        self.assertEqual(validate_dispensing_request(retry, authorized="0.2", committed="0.2",
                                                     existing=self.request), "retry")

    def test_same_key_with_different_payload_conflicts(self):
        changes = {"encounter": "OTHER", "prescription_line": "LINE-2", "item": "OTHER", "batch": "OTHER",
                   "warehouse": "OTHER", "pharmacist": "OTHER", "quantity": ".25"}
        for field, value in changes.items():
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "conflicts"):
                retry = replace(self.request, **{field: value})
                validate_dispensing_request(retry, authorized=10, committed=0, existing=self.request)

    def test_invalid_quantity_or_identity_fails_closed(self):
        for value in ("NaN", "Infinity", -1, 0, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                replace(self.request, quantity=value)
        with self.assertRaisesRegex(ValueError, "identifiers"):
            replace(self.request, request_key=" REQUEST-1")
        with self.assertRaisesRegex(ValueError, "Committed quantity"):
            validate_dispensing_request(self.request, authorized=1, committed=-1)
