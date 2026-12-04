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
