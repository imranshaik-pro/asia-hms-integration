# Initial-release policy decisions

## Approval state

This review copy records existing constraints and requests decisions. It grants no access and does not change native acceptance criteria. The last hosted baseline is 14/51 overall and 12/17 for initial release. A synthetic fixture, observed denial, or passing collector unit test does not record an owner approval.

| Gate | Established constraints | Decision still needed | Recommended default |
| --- | --- | --- | --- |
| REG-02 | Preserve immutable Patient identity, clinic scope, guarded creation, native import rejection, protected records and audit. The hosted pilot exercised the guarded writer and supervisor review. | Approve matching attributes and normalization, supervisor confirmation and escalation, demographic correction authority and reason codes, the allowed writer inventory, and immutable audit access and retention. Explicitly qualify any configured custom provider. | Resolve only a verified internal identifier with authorized confirmation. Route heuristic candidates and conflicts to review. Keep same-name patients separate when corroborated. Require a reason and append-only audit for corrections. Keep generic writers and unqualified providers disabled for protected creation. |
| FA-09 | Stage A remains draft-only. Preserve company and clinic isolation, rollback, zero submissions, and immediate revocation. No live role changes are authorized. | Approve the explicit preparer, cashier, approver, and auditor matrix, including visible document fields, allowed account/company scope, and revocation ownership. Historical synthetic post permission is not a Stage A approval. | Preparer may read and create an authorized scoped draft. Cashier and approver get only approved read access to eligible records. Auditor is read-only within approved scope. Wrong company has no access. No role submits, posts, collects, edits, or reverses through this path in Stage A. |
| APT-03 | Preserve approved scoped native booking controls, contention safety, downstream records and link validation. Existing hosted lifecycle probes establish native behavior under disposable configuration. | Approve queue and cancellation status mapping, actor and timing windows, reschedule and check-in authority, reason codes, slot-release behavior, and the release writer inventory. | Keep a single scoped, locked write path. Allow eligible reschedule and check-in only after policy authorization. Cancel only eligible unlinked records with an approved reason. Release the slot only after commit. Reject competing requests that would overbook and preserve appointment and event on rollback. |

## Evidence required before qualification

- REG-02 must bind exact match, ambiguity, supervisor confirmation, replay, scope denial and rollback to the same trusted run as authenticated writer checks. Confirm the configured provider inventory on the approved environment. Verify REST, Desk, generic RPC, internal ORM and CSV import containment, including persisted Error, guard rejection and unchanged rows. An approved provider needs its own equivalent tests. Record the signed policy reference before enabling the approval field.
- FA-09 must exercise the approved actors in isolated authenticated sessions, with positive scoped reads, negative write and submit checks, wrong-company denial, revocation and zero submission or ledger changes. Proposed actors without grants can prove default denial only.
- APT-03 must capture observed native transitions, old-slot reuse, new-slot rejection, linked encounter denial, event consistency, concurrency and a zero pre-encounter handoff delta. Verify all supported writers, including applicable background and import routes, against the actual approved configuration.
- OPD-04 remains in clinician review. The submitted Medication Request links to the encounter through order_group. The encounter's native cancellation handler leaves Medication Requests to their own lifecycle. A status setter alone does not clear the submitted link. Any later proposal needs a native dependency inventory, fulfillment checks, pharmacist reconciliation and explicit scope approval before eligibility is exercised. No Cancel grant or link bypass is authorized.
- BOUNDARY-01 needs a legitimate supported linked inpatient source and guard-specific denial. An earlier missing-handoff response cannot close it. LAB-02 needs separate authenticated browser execution authority and positive and restricted Desk observations. Dependency closure, mysqlclient ABI verification, immutable OCI inputs and isolated rollback qualification remain release prerequisites.

## Stage 164 owner approval

- REG-02 engineering may enforce no automatic merge, authorized supervisor confirmation for ambiguity, a recorded correction reason and immutable audit history, and default denial of unqualified writers. Matching attributes, correction roles, retention and the release provider inventory remain open.
- FA-09 engineering may support scoped preparer drafts, scoped read-only auditor access, company isolation and revocation. Keep cashier and approver privileges denied until their exact grants are approved. Stage A submission and posting remain disabled.
- APT-03 engineering may qualify scoped booking, rescheduling and check-in, reasoned cancellation by an authorized actor, linked encounter protection, post-commit slot release and conflict denial. Queue transitions, timing and exact actor assignments still require approval.

The REG-02 engineering approval is distinct from operational approval, native demographic correction qualification and release writer qualification. The completion gate requires all four.

## Requested sign-off

Record the approver, date, exact policy revision, scope and any exception for each gate independently. Until all required decisions for a gate are recorded, keep its approval field and release permissions unchanged.
