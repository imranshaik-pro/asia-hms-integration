"use strict";
const assert = require("node:assert/strict");
const test = require("node:test");
const { cases } = require("./acceptance.cjs");
const fixture = require("./fixture.json");

test("finance contracts cover each synthetic fixture exactly once", () => {
    assert.equal(fixture.synthetic_only, true);
    assert.deepEqual(cases.map(({ id }) => id), fixture.cases.map(({ id }) => id));
    assert.equal(new Set(cases.map(({ id }) => id)).size, 10);
});

const invalidate = {
    "FA-01": (e) => { e.draftCount = 2; },
    "FA-02": (e) => { e.billedIntervals.push(e.billedIntervals[0]); },
    "FA-03": (e) => { e.updateStock = 1; },
    "FA-04": (e) => { e.observed.components.A += 1; e.observed.components.B -= 1; },
    "FA-05": (e) => { e.stockDelta = -1; },
    "FA-06": (e) => { e.assignments = 2; },
    "FA-07": (e) => { e.priorCredits = 3000; },
    "FA-08": (e) => { e.wrongCompanyDenied = false; },
    "FA-09": (e) => { e.observedPermissions.wrongCompany.push("read"); },
    "FA-10": (e) => { e.outOfScopeExportRows = 1; },
};

for (const { id, check, synthetic } of cases) {
    test(`${id} accepts matching synthetic evidence`, () => {
        assert.doesNotThrow(() => check(structuredClone(synthetic)));
    });
    test(`${id} rejects a mismatching observation`, () => {
        const evidence = structuredClone(synthetic);
        invalidate[id](evidence);
        assert.throws(() => check(evidence), assert.AssertionError);
    });
}
