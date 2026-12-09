"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");

const { cases } = require("./acceptance.cjs");
const fixture = require("./fixture.json");

test("offline contracts cover every synthetic fixture exactly once", () => {
    assert.equal(fixture.synthetic_only, true);
    assert.deepEqual(cases.map(({ id }) => id), fixture.cases.map(({ id }) => id));
    assert.equal(new Set(cases.map(({ id }) => id)).size, 11);
});

const failures = {
    "REG-01": (state) => { state.invoices = 1; },
    "REG-02": (state) => { state.verifiedIdentityMatches = 2; },
    "REG-03": (state) => { state.directReadAllowed = true; },
    "APT-01": (state) => { state.unavailableBooking.persistedChanges = 1; },
    "APT-02": (state) => { state.committedBookings = 2; },
    "APT-03": (state) => { state.observedSlotReleased = false; },
    "OPD-01": (state) => { state.observedLinks.sourceRow = "FORGED"; },
    "OPD-02": (state) => { state.submit.allowed = true; },
    "OPD-03": (state) => { state.inpatient = 1; },
    "OPD-04": (state) => { state.reviewed.afterLinks.downstream.push("UNEXPECTED"); },
    "OPD-05": (state) => { state.sourceEdit.persistedChanges = 1; },
};

for (const { id, check, synthetic } of cases) {
    test(`${id} accepts the synthetic passing observation`, () => {
        assert.doesNotThrow(() => check(structuredClone(synthetic)));
    });
    test(`${id} denies a mismatching observation`, () => {
        const evidence = structuredClone(synthetic);
        failures[id](evidence);
        assert.throws(() => check(evidence), assert.AssertionError);
    });
}
