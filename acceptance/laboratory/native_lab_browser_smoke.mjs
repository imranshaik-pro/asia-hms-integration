import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { isAbsolute } from "node:path";

const require = createRequire(import.meta.url);
assert.equal(process.platform, "linux");
assert.equal(process.arch, "x64");
assert.equal(process.env.GITHUB_ACTIONS, "true");
assert.equal(process.env.RUNNER_ENVIRONMENT, "github-hosted");
assert.equal(process.env.GITHUB_REPOSITORY, "imranshaik-pro/asia-hms-integration");
assert.equal(process.env.GITHUB_REF, "refs/heads/test/native-stage-a");
assert.equal(process.env.GITHUB_RUN_ATTEMPT, "1");
assert.ok(isAbsolute(process.env.PLAYWRIGHT_BROWSERS_PATH ?? ""));
assert.equal(require("playwright-core/package.json").version, "1.56.1");

const { chromium } = require("playwright-core");
const browser = await chromium.launch({ headless: true, timeout: 15_000 });
try {
    assert.equal(browser.version(), "141.0.7390.37");
    const page = await browser.newPage();
    await page.goto("data:text/html,<title>ASIA synthetic smoke</title>", { timeout: 5_000 });
    assert.equal(await page.title(), "ASIA synthetic smoke");
} finally {
    await browser.close();
}
