"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { run, collectHostedEvidence } = require("./run-acceptance.cjs");

test("offline mode distinguishes pass, fail and not-run", () => {
  const suite = { cases: [
    { id: "PASS", synthetic: {}, check() {} },
    { id: "FAIL", synthetic: {}, check() { throw new Error("bad evidence"); } },
    { id: "SKIP", check() { throw new Error("must not run"); } },
  ] };
  assert.deepEqual(run([["sample", suite]], "offline").map(item => item.status), ["pass", "fail", "not-run"]);
});

test("native mode blocks without running a synthetic checker", () => {
  let called = false;
  const suite = { cases: [{ id: "MOCK", synthetic: {}, check() { called = true; } }] };
  assert.equal(run([["sample", suite]], "native")[0].status, "blocked");
  assert.equal(called, false);
});

test("duplicate case identity is rejected", () => {
  const entry = { id: "DUP", synthetic: {}, check() {} };
  assert.throws(() => run([["sample", { cases: [entry, entry] }]], "offline"), /duplicate/);
});

const sha = "6b0fd8e44cd5597b2a46cba7351fa6de15d206d0";
const repository = "imranshaik-pro/asia-hms-integration";
const step = "Verify R8 checkout and run disposable acceptance";
const suites = ["reception-opd", "ipd-nursing", "laboratory", "finance-admin", "pharmacy-inventory"]
  .map(name => [name, require("../" + name + "/acceptance.cjs")]);

const registration = 'Stage A native case REG-01: {"patients":1,"encounters":0,"handoffs":0,"invoices":0}';
const billing = "Stage A native case FA-03: " + JSON.stringify({
  sameDraftOnReplay: true, taxReviewPending: true, docstatus: 0, updateStock: 0,
  submitDenied: true, updateStockEditDenied: true, accountingDelta: 0, stockDelta: 0,
});
const scheduling = "PASS OPD-02 synthetic scheduling role denied native encounter insert, save and submit.";

function fixture(lines, { runOverride, jobOverride } = {}) {
  return args => {
    if (args[0] === "api") {
      assert.deepEqual(args.slice(0, 3), ["api", "--hostname", "github.com"]);
      if (args[3].endsWith("/jobs")) {
        assert.equal(args[3], "repos/" + repository + "/actions/runs/42/attempts/1/jobs");
        return JSON.stringify({ total_count: 1, jobs: [{
          id: 99, name: "native-stage-a", run_id: 42, run_attempt: 1, head_sha: sha, status: "completed", conclusion: "failure",
          steps: [{ name: step, status: "completed", conclusion: "failure" }], ...jobOverride,
        }] });
      }
      assert.equal(args[3], "repos/" + repository + "/actions/runs/42");
      return JSON.stringify({
        id: 42, repository: { full_name: repository }, head_repository: { full_name: repository },
        head_sha: sha, head_branch: "test/native-stage-a", path: ".github/workflows/native-stage-a.yml",
        event: "workflow_dispatch", run_attempt: 1, status: "completed", conclusion: "failure", ...runOverride,
      });
    }
    assert.deepEqual(args, ["run", "view", "42", "--repo", "github.com/" + repository,
      "--attempt", "1", "--job", "99", "--log"]);
    return lines.map(line => "native-stage-a\t" + step + "\t2026-12-03T14:00:00.123Z " + line).join("\n");
  };
}

test("hosted evidence verifies only three supported cases, including on a failed workflow", () => {
  const evidence = collectHostedEvidence("42", sha, fixture([registration, scheduling, billing, "PASS IPD-01"]));
  const results = run(suites, "native", evidence);
  assert.equal(results.length, 51);
  assert.deepEqual(results.filter(result => result.status === "pass").map(result => result.id), ["REG-01", "OPD-02", "FA-03"]);
  assert.equal(results.filter(result => result.status === "blocked").length, 48);
  assert.ok(run(suites, "native", { ...evidence }).every(result => result.status === "blocked"));
});

test("mismatched hosted run and job identity reject evidence", () => {
  for (const overrides of [
    { runOverride: { head_sha: "0".repeat(40) } },
    { runOverride: { event: "push" } },
    { runOverride: { run_attempt: 2 } },
    { jobOverride: { run_id: 43 } },
  ]) {
    assert.throws(() => collectHostedEvidence("42", sha, fixture([registration], overrides)), /could not be verified/);
  }
});

test("duplicate or sensitive structured evidence fails closed without exposing values", () => {
  const privateValue = "private-value";
  for (const lines of [
    [registration, registration],
    [registration.replace(/}$/, ', "credential":"' + privateValue + '"}')],
    ['Stage A native case FA-03: {"secret":"'+ privateValue + '"'],
  ]) {
    assert.throws(() => collectHostedEvidence("42", sha, fixture(lines)),
      { message: "Hosted acceptance provenance or evidence could not be verified" });
  }
});

test("failed native assertions remain distinct from missing evidence", () => {
  const evidence = collectHostedEvidence("42", sha, fixture([registration.replace('"invoices":0', '"invoices":1')]));
  assert.deepEqual(run(suites, "native", evidence).filter(result => result.status !== "blocked"),
    [{ workstream: "reception-opd", id: "REG-01", mode: "native", status: "fail", reason: "Hosted evidence failed acceptance assertions" }]);
});

test("native OPD cancellation and isolation evidence must satisfy the actual cases", () => {
  const cases = suites[0][1].cases;
  const record = (id, evidence) => "Stage A native case " + id + ": " + JSON.stringify(evidence);
  const cancellation = cases.find(entry => entry.id === "OPD-04").synthetic;
  const scope = cases.find(entry => entry.id === "OPD-05").synthetic;
  const evidence = collectHostedEvidence("42", sha, fixture([
    record("OPD-04", cancellation), record("OPD-05", { ...scope, disclosedRecords: 1 }),
  ]));
  assert.deepEqual(run(suites, "native", evidence).filter(result => result.status !== "blocked")
    .map(result => [result.id, result.status]), [["OPD-04", "pass"], ["OPD-05", "fail"]]);
  const altered = { ...scope, sourceEdit: { ...scope.sourceEdit, credential: "private-value" } };
  assert.throws(() => collectHostedEvidence("42", sha, fixture([record("OPD-05", altered)])),
    { message: "Hosted acceptance provenance or evidence could not be verified" });
});

test("OPD-03 and PH-05 require their complete native evidence", () => {
  const receipt = (id, value) => "Stage A native case " + id + ": " + JSON.stringify(value);
  const opd = suites[0][1].cases.find(entry => entry.id === "OPD-03").synthetic;
  const pharmacy = suites.find(([group]) => group === "pharmacy-inventory")[1];
  const ph = pharmacy.cases.find(entry => entry.id === "PH-05").synthetic;
  const evidence = collectHostedEvidence("42", sha,
    fixture([receipt("OPD-03", opd), receipt("PH-05", { ...ph, glDelta: 1 })]));
  assert.deepEqual(run(suites, "native", evidence).filter(result => result.status !== "blocked")
    .map(result => [result.id, result.status]), [["OPD-03", "pass"], ["PH-05", "fail"]]);
});

test("native registration scope and restore cases require exact evidence", () => {
  const record = (id, value) => "Stage A native case " + id + ": " + JSON.stringify(value);
  const reg = suites[0][1].cases.find(entry => entry.id === "REG-03").synthetic;
  const restore = suites.find(([group]) => group === "pharmacy-inventory")[1]
    .cases.find(entry => entry.id === "PH-07").synthetic;
  const evidence = collectHostedEvidence("42", sha, fixture([
    record("REG-03", reg), record("PH-07", { ...restore, repairPerformed: true }),
  ]));
  assert.deepEqual(run(suites, "native", evidence).filter(result => result.status !== "blocked")
    .map(result => [result.id, result.status]), [["REG-03", "pass"], ["PH-07", "fail"]]);
});

test("jobs fallback retries only a transient read and verifies the returned job", () => {
  const requests = [];
  const primary = "/attempts/1/jobs";
  const fallback = "/jobs?filter=latest";
  const invoke = fixture([registration]);
  const evidence = collectHostedEvidence("42", sha, args => {
    requests.push(args[3]);
    if (args[3]?.endsWith(primary)) throw Object.assign(new Error(), { stderr: "gh: HTTP 502" });
    if (args[3]?.endsWith(fallback)) {
      args = [...args];
      args[3] = args[3].replace(fallback, primary);
    }
    return invoke(args);
  });
  assert.ok(requests.some(path => path?.endsWith(fallback)));
  assert.equal(run(suites, "native", evidence).filter(result => result.status === "pass").length, 1);
  assert.throws(() => collectHostedEvidence("42", sha, args => {
    if (args[3]?.endsWith(primary)) throw Object.assign(new Error(), { stderr: "gh: HTTP 403" });
    assert.ok(!args[3]?.endsWith(fallback));
    return invoke(args);
  }), { code: "JOB_METADATA" });
});

test("unattributed scenario markers remain unverified", () => {
  const invoke = fixture([registration]);
  assert.throws(() => collectHostedEvidence("42", sha, args => {
    const reply = invoke(args);
    return args[0] === "run" ? reply.replace(step, "UNKNOWN STEP") : reply;
  }), { code: "STEP_ATTRIBUTION" });
});

test("native signed handoff evidence checks exact links and document counts", () => {
  const opd = suites[0][1].cases.find(entry => entry.id === "OPD-01").synthetic;
  const marker = observation => "Stage A native case OPD-01: " + JSON.stringify(observation);
  const complete = collectHostedEvidence("42", sha, fixture([marker(opd)]));
  assert.equal(run(suites, "native", complete).find(result => result.id === "OPD-01").status, "pass");
  const broken = collectHostedEvidence("42", sha, fixture([marker({ ...opd, replayedHandoffs: 0 })]));
  assert.equal(run(suites, "native", broken).find(result => result.id === "OPD-01").status, "fail");
});

test("reviewed wrapper envelope attributes evidence even with omitted GitHub step metadata", () => {
  const fs = require("node:fs");
  const path = require("node:path");
  const root = path.resolve(__dirname, "../..");
  const workflow = ".github/workflows/native-stage-a.yml";
  const wrapper = "acceptance/release-qa/native-stage-a-evidence.py";
  const envelope = {
    repository, workflowRef: repository + "/" + workflow + "@refs/heads/test/native-stage-a",
    workflowSha: sha, runId: "42", attempt: "1", job: "native-stage-a", sha,
    event: "workflow_dispatch", exitCode: 1, records: [registration],
  };
  function invokeEnvelope(overrides, options = {}) {
    const markers = options.markers ?? [registration];
    const native = fixture(options.omitEnvelope ? markers :
      [...markers, "Stage A verified evidence v1: " + JSON.stringify({ ...envelope, ...overrides })],
    { jobOverride: { steps: options.noStepsField ? undefined : options.steps ?? [] } });
    return args => {
      if (args[0] === "api" && args[3] === "-H") {
        assert.deepEqual(args.slice(0, 5), ["api", "--hostname", "github.com", "-H", "Accept: application/vnd.github.raw+json"]);
        for (const name of [workflow, wrapper]) {
          if (args[5] !== "repos/" + repository + "/contents/" + name + "?ref=" + sha) continue;
          let contents = fs.readFileSync(path.join(root, name), "utf8").replace(/\r\n/g, "\n");
          if (name === workflow) {
            contents = contents.replace("run: bash acceptance/release-qa/native-stage-a.sh",
              "run: python -I -B -S acceptance/release-qa/native-stage-a-evidence.py");
          }
          if (name === wrapper) {
            contents = contents.replace("|APT-01-v1|APT-02-v1|FA-01-v1|REG-02-v1", "")
              .replace("len(records) >= 15", "len(records) >= 11");
          }
          if (name === wrapper && (options.legacy || options.previous)) {
            contents = contents.replace("|IPD-01-v1):", "):").replace("len(records) >= 11", "len(records) >= 10");
            if (options.legacy) contents = contents.replace("|PH-07|LAB-01):", "|PH-07):");
          }
          if (name === wrapper && options.appointments) {
            contents = contents.replace("LAB-01|IPD-01-v1", "LAB-01|IPD-01-v1|APT-01-v1|APT-02-v1")
              .replace("len(records) >= 11", "len(records) >= 13");
          }
          if (name === wrapper && options.consultation) {
            contents = contents.replace("APT-02-v1):", "APT-02-v1|FA-01-v1):")
              .replace("len(records) >= 13", "len(records) >= 14");
          }
          if (name === wrapper && options.registration) {
            contents = contents.replace("FA-01-v1):", "FA-01-v1|REG-02-v1):")
              .replace("len(records) >= 14", "len(records) >= 15");
          }
          return options.tampered ? contents + "\n" : contents;
        }
        assert.fail("Unexpected content lookup");
      }
      const reply = native(args);
      return args[0] === "run" && !options.namedLog ? reply.replaceAll(step, "UNKNOWN STEP") : reply;
    };
  }

  const complete = collectHostedEvidence("42", sha, invokeEnvelope({}));
  const qualifiedRegistration = {
    policyApproved: true, verifiedIdentityMatches: 1, ambiguousRoutedForReview: true,
    engineeringPrinciplesApproved: true, demographicCorrectionQualified: true,
    releaseWriterInventoryQualified: true,
    supervisorConfirmed: true, identityReplayVerified: true,
    identityScopeDenialVerified: true, identityRollbackVerified: true,
    sameNameKeptSeparate: true, unrelatedChanges: 0, writerActor: "synthetic-registration-creator",
    importActor: "synthetic-registration-peer", scope: "synthetic-configured-clinic", guardedRequestStatus: 200,
    writersDenied: ["rpc", "rest", "desk", "importer", "internal-orm", "csv-import"], configuredCustomProvider: false,
    importStartStatus: 200, importOwnerMatches: true, importTerminalStatus: "Error",
    importGuardRejected: true, protectedStateUnchanged: true,
  };
  const collectRegistration = (value, runId = "42", registration = true) => {
    const markers = ["Stage A native case REG-02-v1: " + JSON.stringify(value)];
    return collectHostedEvidence("42", sha, invokeEnvelope({ records: markers, runId },
      { appointments: true, consultation: true, registration, markers }));
  };
  const status = value => run(suites, "native", collectRegistration(value))
    .find(entry => entry.id === "REG-02").status;
  assert.equal(status(qualifiedRegistration), "pass");
  for (const change of [
    { writersDenied: ["csv-import"] }, { importTerminalStatus: "In Progress" },
    { engineeringPrinciplesApproved: false }, { demographicCorrectionQualified: false },
    { releaseWriterInventoryQualified: false },
    { supervisorConfirmed: false }, { identityReplayVerified: false },
    { identityScopeDenialVerified: false }, { identityRollbackVerified: false },
    { protectedStateUnchanged: false }, { policyApproved: false }, { configuredCustomProvider: true },
  ]) {
    assert.equal(status({ ...qualifiedRegistration, ...change }), "blocked");
  }
  assert.throws(() => collectRegistration(qualifiedRegistration, "43"), { code: "EVIDENCE_ENVELOPE" });
  assert.throws(() => collectRegistration(qualifiedRegistration, "42", false), { code: "EVIDENCE_WORKFLOW" });
  const booking = {
    validBooking: { allowed: true, persistedChanges: 1, calendarEvents: 1, durationMinutes: 15,
      nativeAuthorization: true, downstreamUnchanged: true },
    unavailableBooking: { allowed: false, persistedChanges: 0, httpStatus: 417 },
  };
  const contention = {
    capacity: 1, independentSessions: 2, completedTransactions: 2, committedBookings: 1,
    availableSpotsAfter: 0, calendarEvents: 1, capacityRejected: true, outcomes: [200, 417], patientOverlapRejected: true,
    practitionerOverlapRejected: true, serviceUnitOverlapRejected: true, downstreamUnchanged: true,
  };
  const verifyAppointment = (id, result, options = { appointments: true }) => {
    const records = ["Stage A native case " + id + "-v1: " + JSON.stringify(result)];
    return collectHostedEvidence("42", sha, invokeEnvelope({ records }, { markers: records, ...options }));
  };
  const consultation = {
    signed: true, draftCount: 1, sameDraftOnReplay: true, scopeMatched: true,
    wrongPatientDenied: true, unsignedDenied: true, accountingDelta: 0,
  };
  const verifyConsultation = (result, options = { appointments: true, consultation: true }) =>
    verifyAppointment("FA-01", result, options);
  assert.equal(run(suites, "native", verifyConsultation(consultation)).find(entry => entry.id === "FA-01").status, "pass");
  assert.equal(run(suites, "native", verifyConsultation({ ...consultation, scopeMatched: false }))
    .find(entry => entry.id === "FA-01").status, "fail");
  assert.throws(() => verifyConsultation({ signed: true }), { code: "SCENARIO_EVIDENCE" });
  assert.throws(() => verifyConsultation(consultation, { appointments: true }), { code: "EVIDENCE_WORKFLOW" });
  assert.throws(() => collectHostedEvidence("42", sha, fixture([
    "Stage A native case FA-01-v1: " + JSON.stringify(consultation),
  ])), { code: "STEP_ATTRIBUTION" });
  const appointmentStatus = (id, result) => run(suites, "native", verifyAppointment(id, result))
    .find(record => record.id === id).status;
  assert.equal(appointmentStatus("APT-01", booking), "pass");
  assert.equal(appointmentStatus("APT-02", contention), "pass");
  assert.equal(appointmentStatus("APT-02", { ...contention, outcomes: [200, 500] }), "fail");
  assert.equal(appointmentStatus("APT-02", { ...contention, capacityRejected: false }), "fail");
  assert.equal(appointmentStatus("APT-02", { ...contention, independentSessions: 1 }), "fail");
  assert.equal(appointmentStatus("APT-01", { ...booking,
    validBooking: { ...booking.validBooking, durationMinutes: 10 } }), "fail");
  assert.throws(() => verifyAppointment("APT-02", {}, { appointments: true }), { code: "SCENARIO_EVIDENCE" });
  assert.throws(() => verifyAppointment("APT-01", booking, {}), { code: "EVIDENCE_WORKFLOW" });
  const stale = { name: step, status: "pending", conclusion: null };
  assert.doesNotThrow(() => collectHostedEvidence("42", sha,
    invokeEnvelope({}, { steps: [stale], namedLog: true })));
  assert.throws(() => collectHostedEvidence("42", sha,
    invokeEnvelope({}, { steps: [stale] })), { code: "EVIDENCE_ENVELOPE" });
  assert.throws(() => collectHostedEvidence("42", sha,
    invokeEnvelope({}, { steps: [stale], namedLog: true, omitEnvelope: true })), { code: "JOB_METADATA" });
  assert.throws(() => collectHostedEvidence("42", sha,
    invokeEnvelope({}, { steps: [{ ...stale, status: "completed", conclusion: "success" }], namedLog: true })),
    { code: "EVIDENCE_ENVELOPE" });
  assert.doesNotThrow(() => collectHostedEvidence("42", sha, invokeEnvelope({}, { noStepsField: true })));
  const legacy = collectHostedEvidence("42", sha, invokeEnvelope({}, { legacy: true }));
  assert.equal(run(suites, "native", legacy).find(result => result.id === "REG-01").status, "pass");
  const expected = { admission: "a", patient: "p", encounter: "e", company: "c", bed: "b" };
  const { bed, ...admission } = expected;
  const ipd = { expected, scheduled: { occupancyCount: 0 }, final: {
    activeAdmissions: [admission], occupancies: [{
      admission: "a", patient: "p", company: "c", bed, actor: "physician", start: 123, end: null,
    }],
  } };
  const verifyIpd = (value, options = {}) => {
    const ipdMarker = "Stage A native case IPD-01-v1: " + JSON.stringify(value);
    const records = [registration, ipdMarker];
    return collectHostedEvidence("42", sha, invokeEnvelope({ records }, { markers: records, ...options }));
  };
  assert.equal(run(suites, "native", verifyIpd(ipd)).find(record => record.id === "IPD-01").status, "pass");
  const wrong = structuredClone(ipd);
  wrong.final.occupancies[0].bed = "other";
  assert.equal(run(suites, "native", verifyIpd(wrong)).find(record => record.id === "IPD-01").status, "fail");
  assert.throws(() => verifyIpd({ ...ipd, final: { ...ipd.final, occupancies: [] } }), { code: "SCENARIO_EVIDENCE" });
  assert.throws(() => verifyIpd(ipd, { previous: true }), { code: "EVIDENCE_WORKFLOW" });
  const naked = "Stage A native case IPD-01-v1: " + JSON.stringify(ipd);
  assert.throws(() => collectHostedEvidence("42", sha, fixture([naked])), { code: "STEP_ATTRIBUTION" });
  const oldIpd = naked.replace("IPD-01-v1:", "IPD-01:");
  const previous = collectHostedEvidence("42", sha,
    invokeEnvelope({}, { markers: [registration, oldIpd], previous: true }));
  assert.equal(run(suites, "native", previous).find(record => record.id === "IPD-01").status, "blocked");
  const lab = {
    actor: "SYN-LAB-ORDERER-A", outcome: "allow",
    order: { id: "SYN-LAB-ORDER-A", patient: "SYN-LAB-PATIENT-A", encounter: "SYN-LAB-ENCOUNTER-A",
      clinic: "SYN-LAB-CLINIC-A", collectedCount: 0, releasedCount: 0 },
  };
  const marker = "Stage A native case LAB-01: " + JSON.stringify(lab);
  const labEnvelope = { records: [registration, marker] };
  const labOptions = { markers: labEnvelope.records };
  const labResult = collectHostedEvidence("42", sha, invokeEnvelope(labEnvelope, labOptions));
  assert.equal(run(suites, "native", labResult).find(result => result.id === "LAB-01").status, "pass");
  assert.throws(() => collectHostedEvidence("42", sha,
    invokeEnvelope(labEnvelope, { ...labOptions, legacy: true })), { code: "EVIDENCE_WORKFLOW" });
  assert.throws(() => collectHostedEvidence("42", sha, fixture([marker])), { code: "STEP_ATTRIBUTION" });
  assert.deepEqual(run(suites, "native", complete).filter(result => result.status === "pass").map(result => result.id), ["REG-01"]);
  for (const invalid of [{ runId: "43" }, { workflowSha: "0".repeat(40) }, { exitCode: 0 }, { records: [] }]) {
    assert.throws(() => collectHostedEvidence("42", sha, invokeEnvelope(invalid)), { code: "EVIDENCE_ENVELOPE" });
  }
  assert.throws(() => collectHostedEvidence("42", sha, invokeEnvelope({}, { tampered: true })), { code: "EVIDENCE_WORKFLOW" });
  assert.throws(() => collectHostedEvidence("42", sha, invokeEnvelope({}, { omitEnvelope: true })), { code: "JOB_METADATA" });
});


test("partial inpatient evidence and unsupported full markers earn no native credit", () => {
  const partial = {
    submittedInpatientEncounter: true,
    intakeSourceGuardDenied: true,
    outsiderDraftDenied: true,
    draftDenial: "missing-handoff",
    draftHttpStatus: 404,
    downstreamUnchanged: true,
  };
  const payload = JSON.stringify(partial);
  const evidence = collectHostedEvidence("42", sha, fixture([
    registration,
    "Stage A partial BOUNDARY-01: " + payload,
    "Stage A native case BOUNDARY-01: " + payload,
  ]));
  const results = run(suites, "native", evidence);
  assert.equal(results.find(result => result.id === "REG-01").status, "pass");
  assert.equal(results.find(result => result.id === "BOUNDARY-01").status, "blocked");
});

test("partial review and unsupported appointment and billing markers earn no native credit", () => {
  const ids = ["APT-01", "APT-02", "APT-03", "REG-02", "FA-01", "FA-09"];
  const fabricatedMarkers = ids.map(id => 'Stage A native case ' + id + ': {"pass":true}');
  const evidence = collectHostedEvidence("42", sha, fixture([
    registration,
    "PASS partial OPD-04 clinician review: reasons, replay, revocation and rollback.",
    ...fabricatedMarkers,
  ]));
  const results = run(suites, "native", evidence);
  assert.equal(results.find(result => result.id === "REG-01").status, "pass");
  for (const id of [...ids, "OPD-04"]) {
    assert.equal(results.find(result => result.id === id).status, "blocked");
  }
});
