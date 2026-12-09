"use strict";
const assert = require("node:assert/strict");

function exact(evidence, expected) {
    for (const [key, value] of Object.entries(expected)) assert.deepEqual(evidence[key], value, key);
}

function monetary(value, label) {
    assert.ok(Number.isSafeInteger(value) && value >= 0, label);
}

function identity(value, label) {
    assert.equal(typeof value, "string", label);
    assert.ok(value.trim(), label);
}

function matched(actual, approved, label) {
    identity(approved, label);
    assert.equal(actual, approved, label);
}

const cases = [
    {
        id: "FA-01",
        synthetic: { signed: true, draftCount: 1, sameDraftOnReplay: true, scopeMatched: true,
            wrongPatientDenied: true, unsignedDenied: true, accountingDelta: 0 },
        check(evidence) {
            exact(evidence, { signed: true, draftCount: 1, sameDraftOnReplay: true, scopeMatched: true,
                wrongPatientDenied: true, unsignedDenied: true, accountingDelta: 0 });
        },
    },
    {
        id: "FA-02",
        synthetic: { approvedIntervals: ["BED-1/1", "BED-2/2"], billedIntervals: ["BED-2/2", "BED-1/1"],
            approvedServices: ["SERVICE-1"], billedServices: ["SERVICE-1"], replayAddedCharges: 0,
            unresolvedRoutedForReview: true, accountingDelta: 0 },
        check(evidence) {
            for (const [approved, actual] of [
                [evidence.approvedIntervals, evidence.billedIntervals],
                [evidence.approvedServices, evidence.billedServices],
            ]) {
                assert.ok(Array.isArray(approved) && approved.length > 0);
                assert.ok(Array.isArray(actual));
                approved.forEach((value) => identity(value, "approved charge identity"));
                assert.equal(new Set(approved).size, approved.length);
                assert.deepEqual([...actual].sort(), [...approved].sort());
            }
            exact(evidence, { replayAddedCharges: 0, unresolvedRoutedForReview: true, accountingDelta: 0 });
        },
    },
    {
        id: "FA-03",
        synthetic: { sameDraftOnReplay: true, taxReviewPending: true, docstatus: 0, updateStock: 0,
            submitDenied: true, updateStockEditDenied: true, accountingDelta: 0, stockDelta: 0 },
        check(evidence) {
            exact(evidence, { sameDraftOnReplay: true, taxReviewPending: true, docstatus: 0, updateStock: 0,
                submitDenied: true, updateStockEditDenied: true, accountingDelta: 0, stockDelta: 0 });
        },
    },
    {
        id: "FA-04",
        synthetic: { approved: { quantity: "2", price: 500, discount: 100, components: { A: 40, B: 60 },
            rounding: 0, total: 1000, outstanding: 700 },
            observed: { quantity: "2", price: 500, discount: 100, components: { A: 40, B: 60 },
                rounding: 0, total: 1000, outstanding: 700 },
            sameTotalWrongComponentDenied: true, unauthorizedDiscountDenied: true, invalidBalanceDenied: true },
        check(evidence) {
            for (const key of ["price", "discount", "total", "outstanding"]) monetary(evidence.approved[key], key);
            identity(evidence.approved.quantity, "normalized quantity");
            assert.ok(Number.isSafeInteger(evidence.approved.rounding), "signed rounding minor units");
            assert.ok(evidence.approved.components && Object.keys(evidence.approved.components).length > 0);
            Object.values(evidence.approved.components).forEach((value) => monetary(value, "tax component"));
            assert.ok(evidence.approved.outstanding <= evidence.approved.total);
            assert.deepEqual(evidence.observed, evidence.approved);
            exact(evidence, { sameTotalWrongComponentDenied: true, unauthorizedDiscountDenied: true,
                invalidBalanceDenied: true });
        },
    },
    {
        id: "FA-05",
        synthetic: { separatelyAuthorized: true, submitted: true, voucher: "SYN-DELIVERY",
            approvedVoucher: "SYN-DELIVERY", updateStock: 0, accountingPostings: 1,
            receivablesReconciled: true, glReconciled: true, stockDelta: 0 },
        check(evidence) {
            matched(evidence.voucher, evidence.approvedVoucher, "authorized Delivery Note");
            exact(evidence, { separatelyAuthorized: true, submitted: true, updateStock: 0,
                accountingPostings: 1, receivablesReconciled: true, glReconciled: true, stockDelta: 0 });
        },
    },
    {
        id: "FA-06",
        synthetic: { separatelyAuthorized: true, opening: 4200, applied: 1200, closing: 3000,
            paymentRecords: 1, assignments: 1, replayAddedAssignments: 0, duplicateDenied: true,
            excessiveDenied: true, stockDelta: 0 },
        check(evidence) {
            exact(evidence, { separatelyAuthorized: true, opening: 4200, applied: 1200,
                paymentRecords: 1, assignments: 1, replayAddedAssignments: 0, duplicateDenied: true,
                excessiveDenied: true, stockDelta: 0 });
            assert.equal(evidence.closing, evidence.opening - evidence.applied);
        },
    },
    {
        id: "FA-07",
        synthetic: { custodyOnlyDenied: true, separatelyAuthorized: true, originalSubmitted: true,
            originalInvoice: "SYN-INV", observedInvoice: "SYN-INV", original: 4000, priorCredits: 1000,
            approvedCredit: 1200, observedCredit: 1200, replayAddedCredits: 0 },
        check(evidence) {
            exact(evidence, { custodyOnlyDenied: true, separatelyAuthorized: true, originalSubmitted: true,
                replayAddedCredits: 0 });
            matched(evidence.observedInvoice, evidence.originalInvoice, "original submitted invoice");
            for (const key of ["original", "priorCredits", "approvedCredit", "observedCredit"]) monetary(evidence[key], key);
            assert.ok(evidence.approvedCredit > 0 && evidence.approvedCredit <= evidence.original - evidence.priorCredits);
            assert.equal(evidence.observedCredit, evidence.approvedCredit);
        },
    },
    {
        id: "FA-08",
        synthetic: { unsettledCreditDenied: true, wrongCompanyDenied: true, competingDenied: true,
            separatelyAuthorized: true, credit: "SYN-CREDIT", approvedCredit: "SYN-CREDIT",
            payment: "SYN-PAYMENT", recordedPayment: "SYN-PAYMENT", refunded: 700, approvedAmount: 700,
            stockDelta: 0, allowanceDelta: 0 },
        check(evidence) {
            exact(evidence, { unsettledCreditDenied: true, wrongCompanyDenied: true, competingDenied: true,
                separatelyAuthorized: true, stockDelta: 0, allowanceDelta: 0 });
            matched(evidence.credit, evidence.approvedCredit, "settled approved credit");
            matched(evidence.payment, evidence.recordedPayment, "original payment");
            monetary(evidence.approvedAmount, "refund ceiling");
            assert.ok(evidence.approvedAmount > 0);
            assert.equal(evidence.refunded, evidence.approvedAmount);
        },
    },
    {
        id: "FA-09",
        synthetic: { approvedPermissions: { preparer: ["read", "draft"], cashier: ["read"], approver: ["read", "post"],
            auditor: ["read"], wrongCompany: [] },
            observedPermissions: { preparer: ["read", "draft"], cashier: ["read"], approver: ["read", "post"],
                auditor: ["read"], wrongCompany: [] }, stageASubmissionCount: 0, revokedAccessDenied: true },
        check(evidence) {
            const roles = ["preparer", "cashier", "approver", "auditor", "wrongCompany"];
            for (const role of roles) {
                assert.ok(Array.isArray(evidence.approvedPermissions[role]), role);
                assert.ok(Array.isArray(evidence.observedPermissions[role]), role);
                assert.deepEqual([...evidence.observedPermissions[role]].sort(),
                    [...evidence.approvedPermissions[role]].sort(), role);
            }
            assert.deepEqual(evidence.observedPermissions.wrongCompany, []);
            exact(evidence, { stageASubmissionCount: 0, revokedAccessDenied: true });
        },
    },
    {
        id: "FA-10",
        synthetic: { approvedSourceTotals: { ar: 3000, gl: 4200, management: 4200 },
            observedTotals: { ar: 3000, gl: 4200, management: 4200 }, outOfScopeRows: 0,
            outOfScopeExportRows: 0, auditIdsPreserved: true, auditUserWriteDenied: true },
        check(evidence) {
            for (const key of ["ar", "gl", "management"]) {
                assert.ok(Number.isSafeInteger(evidence.approvedSourceTotals[key]), key);
                assert.equal(evidence.observedTotals[key], evidence.approvedSourceTotals[key], key);
            }
            exact(evidence, { outOfScopeRows: 0, outOfScopeExportRows: 0, auditIdsPreserved: true,
                auditUserWriteDenied: true });
        },
    },
];



module.exports = { cases };
