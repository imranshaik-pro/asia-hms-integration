"use strict";

const assert = require("node:assert/strict");

function identifier(value, label) {
    assert.equal(typeof value, "string", label);
    assert.ok(value.trim().length > 0, label);
}

function denied(attempt, label) {
    assert.equal(attempt.allowed, false, label);
    assert.equal(attempt.persistedChanges, 0, label);
}

function linkedIds(value) {
    identifier(value.patient, "patient link");
    identifier(value.encounter, "encounter link");
    identifier(value.handoff, "handoff link");
    assert.ok(Array.isArray(value.downstream), "downstream links");
    for (const link of value.downstream) identifier(link, "downstream link");
}

const cases = [
    {
        id: "REG-01",
        synthetic: { patients: 1, encounters: 0, handoffs: 0, invoices: 0 },
        check(evidence) {
            assert.equal(evidence.patients, 1);
            for (const key of ["encounters", "handoffs", "invoices"]) assert.equal(evidence[key], 0, key);
        },
    },
    {
        id: "REG-02",
        synthetic: { policyApproved: true, verifiedIdentityMatches: 1, ambiguousRoutedForReview: true,
            sameNameKeptSeparate: true, unrelatedChanges: 0 },
        check(evidence) {
            assert.equal(evidence.policyApproved, true, "identity and correction owner decision");
            assert.equal(evidence.verifiedIdentityMatches, 1);
            assert.equal(evidence.ambiguousRoutedForReview, true);
            assert.equal(evidence.sameNameKeptSeparate, true);
            assert.equal(evidence.unrelatedChanges, 0);
        },
    },
    {
        id: "REG-03",
        synthetic: { listContainsOtherClinicPatient: false, directReadAllowed: false, directUpdateAllowed: false,
            disclosedRecords: 0, persistedChanges: 0 },
        check(evidence) {
            assert.equal(evidence.listContainsOtherClinicPatient, false);
            assert.equal(evidence.directReadAllowed, false);
            assert.equal(evidence.directUpdateAllowed, false);
            assert.equal(evidence.disclosedRecords, 0);
            assert.equal(evidence.persistedChanges, 0);
        },
    },
    {
        id: "APT-01",
        synthetic: { validBooking: { allowed: true, persistedChanges: 1 },
            unavailableBooking: { allowed: false, persistedChanges: 0 } },
        check(evidence) {
            assert.equal(evidence.validBooking.allowed, true);
            assert.equal(evidence.validBooking.persistedChanges, 1);
            denied(evidence.unavailableBooking, "unavailable slot");
        },
    },
    {
        id: "APT-02",
        synthetic: { capacity: 1, independentSessions: 2, completedTransactions: 2,
            committedBookings: 1, availableSpotsAfter: 0 },
        check(evidence) {
            assert.equal(evidence.capacity, 1);
            assert.equal(evidence.independentSessions, 2);
            assert.equal(evidence.completedTransactions, 2);
            assert.equal(evidence.committedBookings, 1);
            assert.equal(evidence.availableSpotsAfter, 0);
        },
    },
    {
        id: "APT-03",
        synthetic: { policyApproved: true, observedStatuses: ["TEST RESCHEDULED", "TEST CHECKED IN", "TEST CANCELLED"],
            approvedStatuses: ["TEST RESCHEDULED", "TEST CHECKED IN", "TEST CANCELLED"],
            observedSlotReleased: true, approvedSlotReleased: true, handoffsBeforeEncounter: 0 },
        check(evidence) {
            assert.equal(evidence.policyApproved, true, "queue and cancellation owner decision");
            assert.ok(Array.isArray(evidence.approvedStatuses) && evidence.approvedStatuses.length === 3);
            evidence.approvedStatuses.forEach((status) => identifier(status, "approved native status"));
            assert.deepEqual(evidence.observedStatuses, evidence.approvedStatuses);
            assert.equal(typeof evidence.approvedSlotReleased, "boolean");
            assert.equal(evidence.observedSlotReleased, evidence.approvedSlotReleased);
            assert.equal(evidence.handoffsBeforeEncounter, 0);
        },
    },
    {
        id: "OPD-01",
        synthetic: { draftHandoffs: 0, submittedHandoffs: 1, replayedHandoffs: 1, signedDocstatus: 1,
            status: "Pending", replayIdsMatch: true, observedLinks: {
                appointment: "SYN-OPD-APPOINTMENT", encounter: "SYN-OPD-ENCOUNTER", sourceRow: "SYN-OPD-ROW",
                patient: "SYN-OPD-PATIENT", practitioner: "SYN-OPD-PRACTITIONER",
                clinicCompany: "SYN-OPD-CLINIC", pharmacyCompany: "SYN-OPD-PHARMACY",
            }, sourceLinks: {
                appointment: "SYN-OPD-APPOINTMENT", encounter: "SYN-OPD-ENCOUNTER", sourceRow: "SYN-OPD-ROW",
                patient: "SYN-OPD-PATIENT", practitioner: "SYN-OPD-PRACTITIONER",
                clinicCompany: "SYN-OPD-CLINIC", pharmacyCompany: "SYN-OPD-PHARMACY",
            } },
        check(evidence) {
            assert.equal(evidence.draftHandoffs, 0);
            assert.equal(evidence.submittedHandoffs, 1);
            assert.equal(evidence.replayedHandoffs, 1);
            assert.equal(evidence.signedDocstatus, 1);
            assert.equal(evidence.status, "Pending");
            assert.equal(evidence.replayIdsMatch, true);
            for (const key of ["appointment", "encounter", "sourceRow", "patient", "practitioner",
                "clinicCompany", "pharmacyCompany"]) {
                identifier(evidence.sourceLinks[key], key);
                assert.equal(evidence.observedLinks[key], evidence.sourceLinks[key], key);
            }
        },
    },
    {
        id: "OPD-02",
        synthetic: { create: { allowed: false, persistedChanges: 0 }, edit: { allowed: false, persistedChanges: 0 },
            submit: { allowed: false, persistedChanges: 0 }, handoffs: 0 },
        check(evidence) {
            for (const operation of ["create", "edit", "submit"]) denied(evidence[operation], operation);
            assert.equal(evidence.handoffs, 0);
        },
    },
    {
        id: "OPD-03",
        synthetic: { noMedication: 0, sharingDisabled: 0, wrongClinic: 0, inpatient: 0 },
        check(evidence) {
            for (const key of ["noMedication", "sharingDisabled", "wrongClinic", "inpatient"]) {
                assert.equal(evidence[key], 0, key);
            }
        },
    },
    {
        id: "OPD-04",
        synthetic: {
            pending: { beforeStatus: "Pending", afterStatus: "Cancelled", encounterDocstatus: 2,
                beforeLinks: { patient: "SYN-OPD-PATIENT", encounter: "SYN-OPD-ENC-A", handoff: "SYN-OPD-H-A", downstream: [] },
                afterLinks: { patient: "SYN-OPD-PATIENT", encounter: "SYN-OPD-ENC-A", handoff: "SYN-OPD-H-A", downstream: [] } },
            reviewed: { beforeStatus: "Quantity Reviewed", afterStatus: "Review Required", encounterDocstatus: 2,
                beforeLinks: { patient: "SYN-OPD-PATIENT", encounter: "SYN-OPD-ENC-B", handoff: "SYN-OPD-H-B", downstream: [] },
                afterLinks: { patient: "SYN-OPD-PATIENT", encounter: "SYN-OPD-ENC-B", handoff: "SYN-OPD-H-B", downstream: [] } },
        },
        check(evidence) {
            for (const [key, beforeStatus, afterStatus] of [
                ["pending", "Pending", "Cancelled"], ["reviewed", "Quantity Reviewed", "Review Required"],
            ]) {
                const record = evidence[key];
                assert.equal(record.beforeStatus, beforeStatus);
                assert.equal(record.afterStatus, afterStatus);
                assert.equal(record.encounterDocstatus, 2);
                linkedIds(record.beforeLinks);
                assert.deepEqual(record.afterLinks, record.beforeLinks);
            }
            assert.notEqual(evidence.pending.beforeLinks.encounter, evidence.reviewed.beforeLinks.encounter);
        },
    },
    {
        id: "OPD-05",
        synthetic: { scopedReadAllowed: true, crossClinicReadAllowed: false, disclosedRecords: 0,
            sourceEdit: { allowed: false, persistedChanges: 0 } },
        check(evidence) {
            assert.equal(evidence.scopedReadAllowed, true);
            assert.equal(evidence.crossClinicReadAllowed, false);
            assert.equal(evidence.disclosedRecords, 0);
            denied(evidence.sourceEdit, "prescription source edit");
        },
    },
];

module.exports = { cases };
