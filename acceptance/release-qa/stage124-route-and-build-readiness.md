# Stage 124 admission, scheduling and release boundaries

## Appointment route matrix

| Writer | Authorization | Shared locking | Dependency check | Required evidence |
| --- | --- | --- | --- | --- |
| Generic document insert/save and resource API | Native Create/Write and document permission. Dedicated receptionist roles remain absent. | Generic writes do not pass the ASIA schedule lock. | Native validate runs on normal saves. | Direct authenticated insert/save denied outside the controlled path, with unchanged rows. |
| Native booking and Desk save | Reuse native document permissions with current clinic, patient, practitioner and unit scope before the controlled adapter. | Only the local adapter currently takes the shared lock and performs the current overlap read. | Member and capacity preconditions, plus controller validation. | An allowed booking and two actors contending for the same slot. |
| Native check-in and Desk status actions | Pinned check-in calls save. The separately whitelisted status method reaches a direct DB write. | Neither raw route takes the ASIA lock. | Native check-in state test alone is insufficient for scope and linked state. | Raw status and Desk mutation paths denied for the scoped actor. |
| Reschedule and native cancellation | Controlled reschedule requires Write on the existing appointment and accepts timing fields only. Keep cancellation closed. | Guarded reschedule takes the shared lock. Raw updates remain uncontained. | Cancellation can touch prescriptions, insurance, Service Requests and billing. | Native rollback on rejected reschedule and unchanged dependencies on cancellation denial. |
| Background and internal writers | Server-side callers are independent of Desk roles. Review reminder-only writes separately from timing and status writes. | No proof that every scheduling writer participates. | Audit changes to slot, status and dependency links. | Documented writer inventory and contention tests spanning all participating paths. |

No appointment role is granted by this harness. The status route and internal writer participation are blockers. OPD-04 remains clinician review. Preserve the submitted encounter and Medication Requests, record reason and accountable reviewer, and escalate fulfilled cases or invoices for pharmacy and finance reconciliation without automatic reversals.

## Browser and build inputs

Use Playwright Core 1.56.1 with Chromium headless shell 141.0.7390.37, revision 1194. The tagged Ubuntu 24.04 x64 registry path is builds/chromium/1194/chromium-headless-shell-linux.zip. Record npm tarball integrity and the downloaded browser archive SHA-256 before approved isolated use. Those byte digests remain unverified here. After verification, launch headless in a fresh browser context, check the browser version and render a data URL before connecting to the loopback-only synthetic Desk. Authenticate a positive actor against separate result and specimen fixtures, then use the existing same-session restricted helper against untouched comparison fixtures. No LAB-02 browser step is enabled in the next native workflow. [Pinned browser pairing](https://raw.githubusercontent.com/microsoft/playwright/v1.56.1/packages/playwright-core/browsers.json) · [Pinned archive mapping](https://github.com/microsoft/playwright/blob/v1.56.1/packages/playwright-core/src/server/registry/index.ts#L119-L124)

Existing qualified wheel candidates remain pinned. Linux CPython 3.14 wheelhouse closure, Marley workspace lock, compatible base and OCI manifest remain prerequisites. No OCI build, browser install or archive extraction executed.
