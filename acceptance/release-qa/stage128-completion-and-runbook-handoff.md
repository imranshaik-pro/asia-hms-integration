# Stage 128 — local corrective development, 2026-12-06

## Completion register entry (append to the owner-maintained register)

Baseline: `a381018269de564f3ad4c8deefe0b9d3123c0d32`.
The candidate is a direct unpublished child of that commit; its exact SHA is
reported separately (a commit cannot contain its own hash).

- REG-02: sequential and concurrent unmatched fixtures have mutually distinct
  synthetic names, birth dates and phone attributes, all distinct from the
  three granted Patients. The original review and the separate changed-name
  shared-attribute review are preserved. Sequential creation/replay has its
  own UUID; both concurrent callers use a different, previously unused UUID.
  A barrier starts the two callers together. The probe requires six durable
  decisions, one per expected request, two pending reviews, two unmatched
  receipts with no Patient link, unchanged Patient count, scope and revocation.
- FA-01/09: two independently seeded submitted outpatient encounters, unused
  by the consultation route, are scoped explicitly to the synthetic preparer.
  The sequential source is distinct from the contention source. After the
  existing denied-origin rollback, sequential preparation and replay must
  persist one owned stock-neutral draft. A second untouched consultation
  origin is verified absent before concurrent first-write requests. Both
  responses must identify the same second draft, distinct from the sequential
  draft. Invoice, item and origin ownership, native draft flags, tariff and
  linkage, denial, full rollback and ledger checks remain required. Snapshot
  separately before and after intentional role revocation so permission
  administration audit writes do not pollute the denied-request comparison.
- Both probes observe actual Frappe handle_exception calls and exceptions
  escaping the handler or RPC. Each record has a context-local named request
  phase and bounded allowlisted exception class/trace phases; any reported
  numeric DB code must come from a chained trusted database-driver exception.
  Native responses include safe HTTP status, message-object indicator and
  allowlisted registration action/reason codes. No names, IDs, credentials,
  arbitrary messages, SQL or payload data are emitted by the new observer.
  Exceptions and responses are delegated unchanged. No retry was added.
- The old fixture's changed name with matching birth date and phone is
  classified as possible-duplicate by the pinned matcher. The corrected
  fixtures are classified as new by local tests. The actual two Stage 127
  HTTP 500 causes are still unclassified; no live conflict code was observed.
  Neither an eligible pre-write conflict nor safe retry behavior is established.
- Local CPython 3.14.10 R15: 200/200 across 31 suites; 74/74 sources;
  zero failures/errors/skips/hash mismatches. Focused diagnostics (including
  an evidence wrapper exclusion check) 11/11, smoke parser 4/4, deadlock
  parser 10/10, app-list validation, Python AST 128/128, shell and browser
  syntax, and Git diff checks passed. The external strict collector and OCI
  verifier were not present in the Git checkout and were not executed.
- Application sources and R8–R15 runners and locks were not modified; R16
  is not necessary. No native, browser or restore scenario ran locally.
  Manual/unified 11/51 and initial-release 9/17 remain the previous verified
  counts, not new acceptance. Production HOLD — NO-GO.

The original owner-maintained completion register and deployment preparation
runbook are outside this repository and were not available in this checkout.
This file supplies the exact append-ready update; do not replace those files
with this supplement.

## Deployment runbook supplement — proposed Stage 129 (not authorized)

Only after separate owner authorization for the exact candidate SHA and scope:
verify clean status, direct parent, remote expected baseline and fast-forward
ancestry, unchanged workflow and evidence wrapper, no prior candidate run,
R15 200/200 across 31 suites and 74/74 source hashes, archived locks and focused
diagnostics. Perform one normal fast-forward to `test/native-stage-a` and
one first-attempt `native-stage-a.yml` dispatch with `expected_sha` equal to
that exact candidate and `approval=APPROVED_STAGE_A_AND_SYNTHETIC_RESTORE`.
Use only the existing public Ubuntu 24.04 x64 runner, read-only token,
60-minute limit, capacity preflight, and disposable source and restore sites.
No retry, uploads, paid runner, OCI build, live permission activation,
existing-site changes or deployment.

Verify both sequential and both concurrent response pairs, actual decision
and draft readbacks, source ownership, denial and rollback, stock/GL/payment
neutrality, and the original 11 accepted markers under the strict workflow-
bound evidence envelope. If either 500 repeats, retain the native exception
chain, code only when actually reported, and trace phase. A phase label alone
does not prove a pre-write conflict; do not enable retries or count a partial
case as accepted. OPD-04 remains clinician review, LAB-02 API-only partial,
appointment writers and linked inpatient-source boundary remain unverified.
Synthetic restore must remain separate. OCI dependencies, immutable inputs,
artifact verification and isolated rehearsal are still gated.
