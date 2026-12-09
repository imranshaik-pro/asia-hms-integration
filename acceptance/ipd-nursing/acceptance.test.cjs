'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const fixtures = require('./fixtures.json');
const { cases } = require('./acceptance.cjs');

const regressions = {
    'IPD-01': evidence => { evidence.scheduled.occupancyCount = 1; },
    'IPD-02': evidence => { evidence.attempts[1].finalState = 'admitted'; },
    'IPD-03': evidence => { evidence.mismatchedPatient.writes = 1; },
    'IPD-04': evidence => { evidence.destination.start = 1500; },
    'IPD-05': evidence => { evidence.final.occupiedAfter = true; },
    'NUR-01': evidence => { evidence.denials[0].restrictedReads = 1; },
    'NUR-02': evidence => { evidence.nurseCancel.after = { ...evidence.nurseCancel.after, order: 'WRONG-ORDER' }; },
    'MED-01': evidence => { evidence.fulfillment.bedsideAdministration = true; },
    'MED-02': evidence => { evidence.completed.push({ ...evidence.completed[0] }); },
    'MED-03': evidence => { evidence.discharge.previousWardAttempt = { outcome: 'allowed', restrictedReads: 0, writes: 1 }; },
    'BOUNDARY-01': evidence => { evidence.postingDelta.stock = 1; }
};

test('exported executable cases match the fixture inventory', () => {
    assert.deepEqual(cases.map(entry => entry.id), fixtures.cases.map(entry => entry.id));
    assert.deepEqual(cases.map(entry => entry.id).sort(), Object.keys(regressions).sort());
});

for (const entry of cases) {
    test(entry.id + ' accepts complete synthetic evidence', () => {
        assert.doesNotThrow(() => entry.check(structuredClone(entry.synthetic)));
    });
    test(entry.id + ' rejects its failure case', () => {
        const evidence = structuredClone(entry.synthetic);
        regressions[entry.id](evidence);
        assert.throws(() => entry.check(evidence), assert.AssertionError);
    });
}

test('an unverified bedside capability cannot count as native acceptance', () => {
    const bedside = cases.find(entry => entry.id === 'MED-02');
    assert.throws(() => bedside.check({ ...bedside.synthetic, capability: 'unavailable' }), /pinned version/);
});
