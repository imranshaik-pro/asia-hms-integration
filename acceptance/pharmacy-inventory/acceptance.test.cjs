"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { cases } = require("./acceptance.cjs");

for (const item of cases) {
  test(item.id + " recognizes valid evidence and rejects absent or altered observations", () => {
    assert.doesNotThrow(() => item.check(item.synthetic));
    assert.throws(() => item.check({}));
    const key = Object.keys(item.synthetic)[0];
    assert.throws(() => item.check({ ...item.synthetic, [key]: null }));
  });
}
