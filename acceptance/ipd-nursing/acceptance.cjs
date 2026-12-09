'use strict';

const assert = require('node:assert/strict');
const syntheticEvidence = require('./synthetic-evidence.cjs');

function identifier(value, label) {
    assert.ok(typeof value === 'string' && value.trim() === value && value.length, label);
}

function one(rows, label) {
    assert.ok(Array.isArray(rows), label);
    assert.equal(rows.length, 1, label);
    return rows[0];
}

function denied(attempt) {
    assert.equal(attempt.outcome, 'denied');
    assert.equal(attempt.restrictedReads, 0);
    assert.equal(attempt.writes, 0);
}

function unchanged(attempt) {
    assert.ok(attempt.before && attempt.after, 'Both record snapshots are required');
    assert.deepEqual(attempt.after, attempt.before);
}

function occupancy(row, expected, closed = false) {
    for (const field of ['admission', 'patient', 'company', 'bed']) {
        identifier(expected[field], field);
        assert.equal(row[field], expected[field], field);
    }
    identifier(row.actor, 'Occupancy actor');
    timestamp(row.start);
    if (closed) {
        timestamp(row.end);
        assert.ok(row.end > row.start, 'Closed occupancy interval must have positive duration');
    } else {
        assert.equal(row.end, null, 'Open occupancy interval');
    }
}

function timestamp(value) {
    assert.ok(Number.isSafeInteger(value) && value >= 0, 'Expected a normalized epoch-millisecond timestamp');
}

function noPosting(value) {
    for (const field of ['handoff', 'stock', 'finance']) {
        assert.equal(value[field], 0, field + ' record delta');
    }
}

function deniedByActor(attempts, actors) {
    assert.ok(Array.isArray(attempts));
    assert.deepEqual(attempts.map(attempt => attempt.actor).sort(), [...actors].sort());
    for (const attempt of attempts) denied(attempt);
}

const cases = [
    {
        id: 'IPD-01',
        check(evidence) {
            const { expected, scheduled, final } = evidence;
            assert.equal(scheduled.occupancyCount, 0);
            const admission = one(final.activeAdmissions, 'Exactly one active admission');
            for (const field of ['admission', 'patient', 'encounter', 'company']) {
                identifier(expected[field], field);
                assert.equal(admission[field], expected[field]);
            }
            occupancy(one(final.occupancies, 'Exactly one open occupancy'), expected);
        }
    },
    {
        id: 'IPD-02',
        check(evidence) {
            const { attempts, expectedBed, occupancies } = evidence;
            assert.ok(Array.isArray(attempts));
            assert.equal(attempts.length, 2);
            for (const field of ['session', 'patient', 'admission']) {
                for (const attempt of attempts) identifier(attempt[field], field);
                assert.notEqual(attempts[0][field], attempts[1][field], field);
            }
            assert.equal(evidence.concurrent, true);
            const winner = one(attempts.filter(attempt => attempt.outcome === 'admitted'), 'One admitted winner');
            const loser = attempts.find(attempt => attempt !== winner);
            assert.ok(['conflict', 'scheduled'].includes(loser.outcome));
            assert.equal(winner.finalState, 'admitted');
            assert.equal(loser.finalState, 'scheduled');
            assert.equal(loser.occupancyWrites, 0);
            occupancy(one(occupancies, 'One interval attributable to this race'), { ...winner, bed: expectedBed });
        }
    },
    {
        id: 'IPD-03',
        check(evidence) {
            const { duplicate, wrongCompany, mismatchedPatient } = evidence;
            assert.ok(['denied', 'needs-review'].includes(duplicate.outcome));
            assert.equal(duplicate.activeAdmissionsBefore, 1);
            assert.equal(duplicate.activeAdmissionsAfter, 1);
            assert.equal(duplicate.occupancyWrites, 0);
            for (const attempt of [wrongCompany, mismatchedPatient]) {
                denied(attempt);
                unchanged(attempt);
            }
        }
    },
    {
        id: 'IPD-04',
        check(evidence) {
            const { occupiedDestination, wrongCompany, expected, sourceBefore, sourceAfter, destination } = evidence;
            for (const attempt of [occupiedDestination, wrongCompany]) {
                denied(attempt);
                unchanged(attempt);
            }
            const from = { ...expected, bed: expected.fromBed };
            occupancy(sourceBefore, from);
            occupancy(sourceAfter, from, true);
            occupancy(destination, { ...expected, bed: expected.toBed });
            assert.notEqual(expected.fromBed, expected.toBed);
            assert.equal(sourceAfter.start, sourceBefore.start);
            assert.ok(sourceAfter.end <= destination.start, 'Transfer intervals overlap');
            assert.equal(evidence.activeOccupanciesAfter, 1);
        }
    },
    {
        id: 'IPD-05',
        check(evidence) {
            const { scheduling, final, pending, approvedPendingBehavior, postingDelta } = evidence;
            assert.equal(scheduling.outcome, 'scheduled');
            assert.equal(scheduling.occupiedBefore, true);
            assert.equal(scheduling.occupiedAfter, true);
            assert.equal(final.authorized, true);
            assert.equal(final.outcome, 'discharged');
            assert.equal(final.occupiedBefore, true);
            assert.equal(final.occupiedAfter, false);
            assert.equal(pending.workPending, true);
            assert.ok(['denied', 'discharged'].includes(approvedPendingBehavior));
            assert.equal(pending.outcome, approvedPendingBehavior);
            assert.equal(pending.occupiedAfter, approvedPendingBehavior === 'denied');
            assert.equal(evidence.settingsWrites, 0);
            noPosting(postingDelta);
            assert.equal(postingDelta.administrations, 0);
        }
    },
    {
        id: 'NUR-01',
        check(evidence) {
            const { observation, expected, denials } = evidence;
            assert.equal(observation.outcome, 'recorded');
            assert.equal(observation.actor, 'nurse_a');
            for (const field of ['patient', 'admission']) {
                identifier(expected[field], field);
                assert.equal(observation[field], expected[field]);
            }
            timestamp(observation.timestamp);
            deniedByActor(denials, ['nurse_b', 'admission_a']);
        }
    },
    {
        id: 'NUR-02',
        check(evidence) {
            for (const attempt of [evidence.nurseEdit, evidence.nurseCancel]) {
                assert.equal(attempt.actor, 'nurse_a');
                denied(attempt);
                unchanged(attempt);
            }
            const { correction } = evidence;
            assert.equal(correction.actor, 'physician_a');
            assert.equal(correction.outcome, 'corrected');
            assert.equal(correction.priorEvidenceRetained, true);
            for (const field of ['order', 'admission', 'patient']) {
                identifier(correction.before[field], field);
                assert.equal(correction.before[field], correction.after[field]);
            }
        }
    },
    {
        id: 'MED-01',
        check(evidence) {
            const { expected, order, fulfillment, postingDelta } = evidence;
            for (const field of ['patient', 'admission', 'orderLine', 'item']) {
                identifier(expected[field], field);
                assert.equal(order[field], expected[field]);
                assert.equal(fulfillment[field], expected[field]);
            }
            assert.equal(fulfillment.updateStock, false);
            assert.equal(fulfillment.bedsideAdministration, false);
            assert.equal(evidence.administrationsCreated, 0);
            noPosting(postingDelta);
        }
    },
    {
        id: 'MED-02',
        check(evidence) {
            assert.equal(evidence.capability, 'supported',
                'Dedicated bedside administration must be confirmed on the pinned version');
            identifier(evidence.installedHealthcareCommit, 'Installed Healthcare commit');
            const { denials, attempts, completed, expected } = evidence;
            for (const kind of ['wrongWard', 'wrongPatient', 'cancelledOrder']) denied(denials[kind]);
            assert.ok(Array.isArray(attempts));
            assert.equal(attempts.length, 2);
            for (const attempt of attempts) {
                identifier(attempt.session, 'Independent session');
                identifier(attempt.actor, 'Authorized nurse');
                assert.equal(attempt.authorized, true);
            }
            assert.notEqual(attempts[0].session, attempts[1].session);
            const administration = one(completed, 'At most one completed administration for the positive case');
            const winner = one(attempts.filter(attempt => attempt.outcome === 'recorded'), 'One recorded outcome');
            assert.ok(['conflict', 'replay'].includes(attempts.find(attempt => attempt !== winner).outcome));
            assert.equal(administration.actor, winner.actor);
            for (const field of ['patient', 'admission', 'orderLine']) {
                identifier(expected[field], field);
                assert.equal(administration[field], expected[field]);
            }
            assert.equal(administration.orderActive, true);
            assert.equal(administration.outcome, 'given');
            timestamp(administration.scheduledAt);
            timestamp(administration.actualAt);
        }
    },
    {
        id: 'MED-03',
        check(evidence) {
            for (const transition of [evidence.transfer, evidence.discharge]) {
                assert.equal(transition.assignmentRecalculated, true);
                denied(transition.previousWardAttempt);
                const { before, after } = transition.history;
                for (const field of ['admission', 'observation', 'order']) identifier(before[field], field);
                assert.deepEqual(after, before);
            }
        }
    },
    {
        id: 'BOUNDARY-01',
        check(evidence) {
            assert.equal(evidence.encounterSubmitted, true);
            assert.equal(evidence.handoffConfigurationEnabled, true);
            identifier(evidence.inpatientAdmission, 'Encounter inpatient admission');
            denied(evidence.inpatientDraftAttempt);
            noPosting(evidence.postingDelta);
            assert.equal(evidence.postingDelta.invoiceSubmissions, 0);
        }
    }
];

module.exports = { cases: cases.map(entry => ({ ...entry, synthetic: structuredClone(syntheticEvidence[entry.id]) })) };
