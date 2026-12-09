"use strict";

const assert = require("node:assert/strict");

const definitions = [
  ["PH-01", { stockDeltas: { A1: -3, A2: -2 }, fillVoucherCount: 1, billedStockDelta: 0 }],
  ["PH-02", { exactRemainderAccepted: true, excessAccepted: false, rejectedVoucherCount: 0 }],
  ["PH-03", { identicalRetryReusedVoucher: true, committedVoucherCount: 1, stockBelowZero: false, allowanceBelowZero: false }],
  ["PH-04", { staleRequestRejected: true, lateFailureRolledBack: true, voucherDelta: 0, bundleDelta: 0, ledgerDelta: 0, ownershipDelta: 0 }],
  ["PH-05", { submissionRejected: true, unsafeEditRejected: true, stockDelta: 0, glDelta: 0, paymentDelta: 0 }],
  ["PH-06", { intakeRecorded: true, unapprovedRestockRejected: true, unapprovedRefundRejected: true, stockDelta: 0, paymentDelta: 0, allowanceDelta: 0 }],
  ["PH-07", { isolatedRestoreVerified: true, orphanReported: true, mismatchReported: true, repairPerformed: false }],
];

module.exports = {
  cases: definitions.map(([id, expected]) => ({
    id, synthetic: structuredClone(expected),
    check(evidence) {
      assert.ok(evidence && typeof evidence === "object", id + " evidence required");
      for (const [key, value] of Object.entries(expected)) {
        assert.deepEqual(evidence[key], value, id + " " + key);
      }
    },
  })),
};
