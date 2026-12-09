const assert = require("node:assert/strict");
const { test } = require("node:test");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");

const fixture = JSON.parse(readFileSync(join(__dirname, "laboratory-scenarios.json"), "utf8"));

test("each synthetic scenario is uniquely identified and usable", () => {
  assert.equal(fixture.version, 1);
  const ids = new Set();
  for (const scenario of fixture.cases) {
    assert.match(scenario.id, /^LAB-\d{2}$/);
    assert.ok(!ids.has(scenario.id), scenario.id);
    ids.add(scenario.id);
    assert.ok(fixture.actors[scenario.actor], scenario.actor);
    assert.ok(scenario.setup.length > 0, scenario.id);
    assert.ok(scenario.checks.length >= 2, scenario.id);
    assert.ok(["allow", "deny"].includes(scenario.expect), scenario.id);
    if (scenario.expect === "allow") {
      assert.ok(fixture.actors[scenario.actor].actions.includes(scenario.action), scenario.id);
    }
  }
  assert.equal(ids.size, 12);
});

test("fixture covers acceptance and denial at the clinical boundaries", () => {
  for (const action of ["order", "collect", "release", "cancel_order"]) {
    const outcomes = fixture.cases.filter((scenario) => scenario.action === action)
      .map((scenario) => scenario.expect);
    assert.ok(outcomes.includes("allow") && outcomes.includes("deny"), action);
  }
  for (const action of ["recollect", "enter_draft", "acknowledge"]) {
    assert.ok(fixture.cases.some((scenario) => scenario.action === action), action);
  }
  assert.ok(fixture.cases.some((scenario) =>
    scenario.action === "read_released" && scenario.expect === "deny"
  ));
});

test("all fixture identities are synthetic and clinics distinct", () => {
  const ids = Object.values(fixture.scope).flat().concat(Object.keys(fixture.actors));
  assert.equal(new Set(ids).size, ids.length);
  assert.ok(ids.every((id) => id.startsWith("SYN-LAB-")));
  assert.equal(fixture.scope.clinics.length, 2);
  for (const actor of Object.values(fixture.actors)) {
    assert.ok(fixture.scope.clinics.includes(actor.clinic));
  }
});
