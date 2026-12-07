import assert from "node:assert/strict";
import test from "node:test";
import { verifyLabRecordUiPositiveControl } from "./native_lab_order_ui.mjs";

const origin = "http://127.0.0.1:8080/";
const fixtures = {
    result: { name: "result-positive", field: "comment", value: "new result" },
    specimen: { name: "specimen-positive", field: "comment", value: "new specimen" },
};
const restrictedFixtures = {
    result: { name: "result-restricted" },
    specimen: { name: "specimen-restricted" },
};

function controls({ wrongIdentity = false, downstreamMutation = false } = {}) {
    const labUser = "asia-native-lab@example.invalid";
    let current = origin;
    let staged;
    let saves = 0;
    const values = new Map();
    const page = {
        request: { get: async () => ({ status: () => 200, json: async () => ({
            message: wrongIdentity ? "another-actor" : labUser,
        }) }) },
        goto: async (url) => { current = url; },
        url: () => current,
        locator: () => ({ locator: () => ({ fill: async (value) => { staged = value; } }) }),
        waitForResponse: async (matches) => {
            const response = {
                url: () => new URL("api/method/frappe.desk.form.save.savedocs", origin).href,
                request: () => ({ method: () => "POST" }), status: () => 200,
            };
            assert.ok(matches(response));
            return response;
        },
        getByRole: () => ({ click: async () => {
            values.set(decodeURIComponent(new URL(current).pathname.split("/").at(-1)), staged);
            saves += 1;
        } }),
    };
    return {
        options: {
            page, origin, fixtures, restrictedFixtures, labUser,
            readField: async (_doctype, name) => values.get(name),
            downstreamSnapshot: async () => ({ changes: downstreamMutation ? saves : 0 }),
        },
        saves: () => saves,
    };
}

test("authenticates and saves both isolated positive controls", async () => {
    const run = controls();
    await verifyLabRecordUiPositiveControl(run.options);
    assert.equal(run.saves(), 2);
});

test("rejects reused denial records and a mismatched login before saving", async () => {
    const run = controls({ wrongIdentity: true });
    await assert.rejects(verifyLabRecordUiPositiveControl({
        ...run.options, restrictedFixtures: { ...restrictedFixtures, result: fixtures.result },
    }), /must be distinct/);
    await assert.rejects(verifyLabRecordUiPositiveControl(run.options));
    assert.equal(run.saves(), 0);
});

test("rejects downstream writes from the positive control", async () => {
    const run = controls({ downstreamMutation: true });
    await assert.rejects(verifyLabRecordUiPositiveControl(run.options), /changed downstream/);
});
