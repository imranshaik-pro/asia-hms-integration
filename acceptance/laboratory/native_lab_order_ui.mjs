import assert from "node:assert/strict";
import { isDeepStrictEqual } from "node:util";

// The caller supplies an authenticated, isolated browser context and a
// privileged read-only snapshot of synthetic records from that same site.
export async function verifyLabOrderUiDenial({ page, origin, restrictedUser, snapshot, directWrite }) {
    const site = new URL(origin);
    assert.equal(site.protocol, "http:");
    assert.ok(["localhost", "127.0.0.1", "[::1]"].includes(site.hostname));
    assert.ok(site.port && site.pathname === "/" && !site.username && !site.password && !site.search && !site.hash);
    assert.match(restrictedUser, /^asia-native-[a-z0-9-]+@example\.invalid$/);

    const session = await page.request.get(new URL("/api/method/frappe.auth.get_logged_user", site).href);
    assert.equal(session.status(), 200);
    assert.ok((await session.json()).message === restrictedUser, "Unexpected browser session identity");
    const before = await snapshot();
    const route = new URL("/app/service-request", site);
    await page.goto(route.href);
    assert.equal(new URL(page.url()).origin, site.origin);

    const title = page.getByRole("heading", { name: "Service Request", exact: true });
    const denial = page.getByText(/Not Permitted|You do not have permission to access this page/i);
    await title.or(denial).first().waitFor({ state: "visible" });
    assert.equal(await page.getByRole("button", { name: /^(Add Service Request|New Service Request)$/i }).count(), 0);
    assert.equal(await page.getByRole("link", { name: /^(Add Service Request|New Service Request)$/i }).count(), 0);

    // Load the ordinary Desk new-document route so hidden navigation alone
    // cannot satisfy the denial. Do not submit a clinical order from the UI.
    await page.goto(new URL("/app/service-request/new-service-request-1", site).href);
    assert.equal(new URL(page.url()).origin, site.origin);
    await denial.first().waitFor({ state: "visible" });
    assert.equal(await page.getByRole("button", { name: "Save", exact: true }).count(), 0);

    const enforced = await directWrite(page.request);
    assert.equal(enforced.status, 403);
    assert.equal(enforced.exception, "PermissionError");
    const after = await snapshot();
    assert.ok(isDeepStrictEqual(after, before), "Synthetic clinical or downstream records changed");
    return { routes: { ui: "deny", directWrite: "deny" }, before, after, createdOrders: [], createdResults: [] };
}

// Invoke on a disposable synthetic Desk only. The caller provides fixture names
// and a field/value shown to be valid on a separate positive-control document,
// plus read-only snapshots of both targets, their children and downstream state.
export async function verifyLabRecordUiDenial({ page, origin, restrictedUser, fixtures, snapshot }) {
    const site = new URL(origin);
    assert.equal(site.protocol, "http:");
    assert.ok(["localhost", "127.0.0.1", "[::1]"].includes(site.hostname));
    assert.ok(site.port && site.pathname === "/" && !site.username && !site.password && !site.search && !site.hash);
    assert.match(restrictedUser, /^asia-native-[a-z0-9-]+@example\.invalid$/);

    const session = await page.request.get(new URL("/api/method/frappe.auth.get_logged_user", site).href);
    assert.equal(session.status(), 200);
    assert.equal((await session.json()).message, restrictedUser);
    const before = await snapshot();
    const targets = [
        { doctype: "Lab Test", route: "lab-test", fixture: fixtures.result },
        { doctype: "Sample Collection", route: "sample-collection", fixture: fixtures.specimen },
    ];
    for (const target of targets) {
        const { name, field, value } = target.fixture;
        assert.ok(typeof name === "string" && name.length > 0);
        assert.match(field, /^[a-z][a-z0-9_]*$/);
        assert.ok(typeof value === "string" && value.length > 0);
        await page.goto(new URL("/app/" + target.route + "/" + encodeURIComponent(name), site).href);
        assert.equal(new URL(page.url()).origin, site.origin);
        const denied = page.getByText(/Not Permitted|You do not have permission to access this page/i);
        const form = page.getByRole("heading", { name, exact: true });
        await denied.or(form).first().waitFor({ state: "visible" });
        for (const action of ["Save", "Submit", "Cancel", "Amend"]) {
            assert.equal(await page.getByRole("button", { name: action, exact: true }).count(), 0);
        }
        const attempt = await page.evaluate(async ({ doctype, name, field, value }) => {
            const token = globalThis.frappe?.csrf_token;
            if (!token) throw new Error("Synthetic Desk CSRF state is unavailable");
            const reply = await fetch("/api/method/frappe.client.set_value", {
                method: "POST",
                headers: { "Content-Type": "application/json", "X-Frappe-CSRF-Token": token },
                body: JSON.stringify({ doctype, name, fieldname: field, value }),
            });
            return { status: reply.status, exception: (await reply.json()).exc_type };
        }, { doctype: target.doctype, name, field, value });
        assert.deepEqual(attempt, { status: 403, exception: "PermissionError" });
        assert.ok(isDeepStrictEqual(await snapshot(), before), "Synthetic laboratory or downstream records changed");
    }
}

// Positive writes use dedicated synthetic records, so they cannot mask a
// restricted user's change to either denial target.
export async function verifyLabRecordUiPositiveControl({
    page, origin, labUser, fixtures, restrictedFixtures, readField, downstreamSnapshot,
}) {
    const site = new URL(origin);
    assert.equal(site.protocol, "http:");
    assert.ok(["localhost", "127.0.0.1", "[::1]"].includes(site.hostname));
    assert.ok(site.port && site.pathname === "/" && !site.username && !site.password && !site.search && !site.hash);
    assert.match(labUser, /^asia-native-[a-z0-9-]+@example\.invalid$/);

    const targets = [
        ["Lab Test", "lab-test", fixtures.result, restrictedFixtures.result],
        ["Sample Collection", "sample-collection", fixtures.specimen, restrictedFixtures.specimen],
    ];
    for (const [, , fixture, restricted] of targets) {
        assert.ok(typeof fixture.name === "string" && fixture.name.length > 0);
        assert.ok(typeof restricted.name === "string" && restricted.name.length > 0);
        assert.notEqual(fixture.name, restricted.name, "Positive and restricted fixtures must be distinct");
        assert.match(fixture.field, /^[a-z][a-z0-9_]*$/);
        assert.ok(typeof fixture.value === "string" && fixture.value.length > 0);
    }

    const session = await page.request.get(new URL("/api/method/frappe.auth.get_logged_user", site).href);
    assert.equal(session.status(), 200);
    assert.equal((await session.json()).message, labUser);
    const downstreamBefore = await downstreamSnapshot();
    for (const [doctype, route, { name, field, value }] of targets) {
        assert.notEqual(await readField(doctype, name, field), value, "Positive control did not stage a new value");
        await page.goto(new URL("/app/" + route + "/" + encodeURIComponent(name), site).href, { timeout: 15_000 });
        assert.equal(new URL(page.url()).origin, site.origin);
        const input = page.locator('[data-fieldname="' + field + '"]').locator("input:visible, textarea:visible");
        await input.fill(value, { timeout: 10_000 });
        const response = page.waitForResponse((reply) => {
            const url = new URL(reply.url());
            return url.origin === site.origin && url.pathname === "/api/method/frappe.desk.form.save.savedocs"
                && reply.request().method() === "POST";
        }, { timeout: 15_000 });
        const [save] = await Promise.all([
            response,
            page.getByRole("button", { name: "Save", exact: true }).click({ timeout: 10_000 }),
        ]);
        assert.equal(save.status(), 200);
        assert.equal(await readField(doctype, name, field), value);
        assert.ok(isDeepStrictEqual(await downstreamSnapshot(), downstreamBefore),
            "A positive Desk edit changed downstream records");
    }
}
