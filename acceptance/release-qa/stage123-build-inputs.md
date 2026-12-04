# Stage 123 build input qualification

## Disposable LAB-02 browser

Use Playwright Core 1.56.1 and its paired Chromium headless shell 141.0.7390.37, revision 1194, on Ubuntu 24.04 x64. The tagged browser manifest confirms the pair. The Playwright driver is bundled with Playwright Core, so a separate WebDriver is unnecessary. Confirm the exact npm tarball integrity and browser archive digest before an approved disposable run. Run a local-page launch smoke before any Desk request. The browser launch, Desk authentication, and positive role control remain unverified. Do not point the test at existing sites. [Tagged browser manifest](https://raw.githubusercontent.com/microsoft/playwright/v1.56.1/packages/playwright-core/browsers.json) · [Headless shell installation](https://playwright.dev/docs/browsers#chromium-headless-shell)

## OCI and release build

Retain the qualified DuckDB, PyYAML and psycopg2-binary wheel inputs in the Stage 122 record. The target Python graph, mysqlclient source-build inputs and native ABI compatibility still need qualification, alongside the Marley/Yarn closure, frozen recipe and immutable manifest. Resolve missing package metadata from official registry endpoints in an approved zero-cost read-only context. Do not substitute revisions or use the runner preinstalled browser as a substitute for the matched pair.

The proposed probe is a standard Ubuntu 24.04 x64 job with a read-only token, exact commit SHA and manifest binding, a 55-minute job limit, 20 minutes per sequential export, in-job OCI comparison, and no uploads, paid storage or retries. A reproducibility claim requires actual matched outputs. No install, build, launch or dispatch occurred here.
