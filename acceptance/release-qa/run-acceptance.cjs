"use strict";

const { createHash } = require("node:crypto");
const { execFileSync } = require("node:child_process");

const groups = [
  "reception-opd", "ipd-nursing", "laboratory", "finance-admin", "pharmacy-inventory",
];

const repository = "imranshaik-pro/asia-hms-integration";
const jobName = "native-stage-a";
const stepName = "Verify R8 checkout and run disposable acceptance";
const workflowPath = ".github/workflows/native-stage-a.yml";
const evidencePrefix = "Stage A verified evidence v1: ";
const ipdWrapperPin = "a2abce93d2134616fe757c3840ffd81fa24de65f91c12cce46344b978e675c78";
const appointmentWrapperPin = "305206ffd3a4a3c81c68c07e99641888204dc177e0c7e4758510fa219c33c693";
const consultationWrapperPin = "d9bba2d278f50f41c95767e2ae7cb154e35e63e75bd306845f0eb6d2d57ac592";
const registrationWrapperPin = "314ee98f7ca5b7840230b569e8ede6335df3942ceebff7a9f128c5d910d50498";
const reviewedEvidenceFiles = {
  [workflowPath]: ["fa248bb473bdb049be452a830e2d6db776877397503ec5351726da0727d8ac21"],
  "acceptance/release-qa/native-stage-a-evidence.py": [
    "77493ad3edb84ff13e7e7a9adda2851c473b1c530bcbe08bf4fd942b38fd4fb9",
    "c6835cf97c64014cf024115b0e1d7fbcb91142e0d131530ac8abfc11f9bc9988",
    ipdWrapperPin,
    appointmentWrapperPin,
    consultationWrapperPin,
    registrationWrapperPin,
  ],
};
const caseMarker = /^Stage A native case (REG-01|REG-03|FA-03|OPD-01|OPD-03|OPD-04|OPD-05|PH-05|PH-07|LAB-01|IPD-01-v1|APT-01-v1|APT-02-v1|FA-01-v1|REG-02-v1): (.*)$/;
const appointmentIds = ["APT-01", "APT-02"];
const schedulingMarker = "PASS OPD-02 synthetic scheduling role denied native encounter insert, save and submit.";
const opdLinks = { patient: "string", encounter: "string", handoff: "string", downstream: "string-array" };
const cancellation = {
  beforeStatus: "string", afterStatus: "string", encounterDocstatus: "number",
  beforeLinks: opdLinks, afterLinks: opdLinks,
};
const signedHandoffLinks = {
  appointment: "string", encounter: "string", sourceRow: "string", patient: "string",
  practitioner: "string", clinicCompany: "string", pharmacyCompany: "string",
};
const admissionLinks = { admission: "string", patient: "string", encounter: "string", company: "string" };
const schemas = new Map([
  ["reception-opd/REG-02", {
    policyApproved: "boolean", verifiedIdentityMatches: "number", ambiguousRoutedForReview: "boolean",
    sameNameKeptSeparate: "boolean", unrelatedChanges: "number", writerActor: "string", importActor: "string",
    engineeringPrinciplesApproved: "boolean", demographicCorrectionQualified: "boolean",
    releaseWriterInventoryQualified: "boolean",
    supervisorConfirmed: "boolean", identityReplayVerified: "boolean",
    identityScopeDenialVerified: "boolean", identityRollbackVerified: "boolean",
    scope: "string", guardedRequestStatus: "number", writersDenied: "string-array", configuredCustomProvider: "boolean",
    importStartStatus: "number", importOwnerMatches: "boolean", importTerminalStatus: "string",
    importGuardRejected: "boolean", protectedStateUnchanged: "boolean",
  }],
  ["finance-admin/FA-01", {
    signed: "boolean", draftCount: "number", sameDraftOnReplay: "boolean", scopeMatched: "boolean",
    wrongPatientDenied: "boolean", unsignedDenied: "boolean", accountingDelta: "number",
  }],
  ["reception-opd/APT-01", {
    validBooking: { allowed: "boolean", persistedChanges: "number", calendarEvents: "number",
      durationMinutes: "number", nativeAuthorization: "boolean", downstreamUnchanged: "boolean" },
    unavailableBooking: { allowed: "boolean", persistedChanges: "number", httpStatus: "number" },
  }],
  ["reception-opd/APT-02", {
    capacity: "number", independentSessions: "number", completedTransactions: "number",
    committedBookings: "number", availableSpotsAfter: "number", calendarEvents: "number", capacityRejected: "boolean",
    outcomes: ["number", "number"], patientOverlapRejected: "boolean", practitionerOverlapRejected: "boolean",
    serviceUnitOverlapRejected: "boolean", downstreamUnchanged: "boolean",
  }],
  ["ipd-nursing/IPD-01", {
    expected: { ...admissionLinks, bed: "string" }, scheduled: { occupancyCount: "number" },
    final: { activeAdmissions: [admissionLinks], occupancies: [{ admission: "string", patient: "string",
      company: "string", bed: "string", actor: "string", start: "number", end: null }] },
  }],
  ["laboratory/LAB-01", { actor: "string", outcome: "string", order: {
    id: "string", patient: "string", encounter: "string", clinic: "string",
    collectedCount: "number", releasedCount: "number",
  } }],
  ["reception-opd/OPD-01", {
    draftHandoffs: "number", submittedHandoffs: "number", replayedHandoffs: "number", signedDocstatus: "number",
    status: "string", replayIdsMatch: "boolean", observedLinks: signedHandoffLinks, sourceLinks: signedHandoffLinks,
  }],
  ["reception-opd/REG-01", { patients: "number", encounters: "number", handoffs: "number", invoices: "number" }],
  ["reception-opd/REG-03", {
    listContainsOtherClinicPatient: "boolean", directReadAllowed: "boolean", directUpdateAllowed: "boolean",
    disclosedRecords: "number", persistedChanges: "number",
  }],
  ["pharmacy-inventory/PH-07", {
    isolatedRestoreVerified: "boolean", orphanReported: "boolean", mismatchReported: "boolean",
    repairPerformed: "boolean",
  }],
  ["reception-opd/OPD-03", {
    noMedication: "number", sharingDisabled: "number", wrongClinic: "number", inpatient: "number",
  }],
  ["pharmacy-inventory/PH-05", {
    submissionRejected: "boolean", unsafeEditRejected: "boolean", stockDelta: "number",
    glDelta: "number", paymentDelta: "number",
  }],
  ["reception-opd/OPD-04", { pending: cancellation, reviewed: cancellation }],
  ["reception-opd/OPD-05", {
    scopedReadAllowed: "boolean", crossClinicReadAllowed: "boolean", disclosedRecords: "number",
    sourceEdit: { allowed: "boolean", persistedChanges: "number" },
  }],
  ["finance-admin/FA-03", {
    sameDraftOnReplay: "boolean", taxReviewPending: "boolean", docstatus: "number", updateStock: "number",
    submitDenied: "boolean", updateStockEditDenied: "boolean", accountingDelta: "number", stockDelta: "number",
  }],
]);
const hostedEvidence = new WeakMap();

function github(args) {
  return execFileSync("gh", args, {
    encoding: "utf8", stdio: ["ignore", "pipe", "pipe"], maxBuffer: 16 * 1024 * 1024, timeout: 20000,
  });
}

function transientGitHubRead(error) {
  return error?.code === "ETIMEDOUT" || /\bHTTP (429|502|503|504)\b/.test(error?.stderr ?? "");
}

function readGitHub(invoke, requests) {
  for (let attempt = 0; attempt < requests.length; attempt++) {
    try {
      return invoke(requests[attempt]);
    } catch (error) {
      if (attempt === requests.length - 1 || !transientGitHubRead(error)) throw error;
    }
  }
}

function provenanceError(code) {
  return Object.assign(new Error("Hosted acceptance provenance or evidence could not be verified"), { code });
}

function matchesSchema(value, schema) {
  if (schema === null) return value === null;
  if (Array.isArray(schema)) return Array.isArray(value) && value.length === schema.length &&
    schema.every((type, index) => matchesSchema(value[index], type));
  if (schema === "number") return Number.isSafeInteger(value);
  if (schema === "string-array") return Array.isArray(value) && value.every(item => typeof item === "string");
  if (typeof schema === "string") return typeof value === schema;
  return value !== null && typeof value === "object" && !Array.isArray(value) &&
    Object.keys(value).length === Object.keys(schema).length &&
    Object.entries(schema).every(([field, type]) => Object.hasOwn(value, field) && matchesSchema(value[field], type));
}

function appointmentEvidencePassed(id, observation) {
  if (id === "APT-01") {
    const { validBooking: valid, unavailableBooking: denied } = observation;
    return valid.calendarEvents === 1 && valid.durationMinutes === 15 && valid.nativeAuthorization &&
      valid.downstreamUnchanged && denied.httpStatus === 417;
  }
  return observation.calendarEvents === 1 && observation.capacityRejected && observation.outcomes[0] === 200 &&
    observation.outcomes[1] === 417 && observation.patientOverlapRejected &&
    observation.practitionerOverlapRejected && observation.serviceUnitOverlapRejected &&
    observation.downstreamUnchanged;
}

function collectHostedEvidence(runId, reviewedSha, invoke = github) {
  if (!/^[1-9][0-9]*$/.test(runId) || !Number.isSafeInteger(Number(runId)) || !/^[a-f0-9]{40}$/.test(reviewedSha)) {
    throw new Error("Expected a numeric hosted run ID and a full reviewed commit SHA");
  }
  const endpoint = "repos/" + repository + "/actions/runs/" + runId;
  const api = (...paths) => JSON.parse(readGitHub(invoke, paths.map(path => ["api", "--hostname", "github.com", path])));
  const attempt = 1;
  const evidence = new Map();
  let stage = "RUN_METADATA";
  try {
    const workflowRun = api(endpoint, endpoint);
    if (workflowRun.id !== Number(runId) || workflowRun.repository?.full_name !== repository ||
        workflowRun.head_repository?.full_name !== repository || workflowRun.head_sha !== reviewedSha ||
        workflowRun.head_branch !== "test/native-stage-a" || workflowRun.path !== workflowPath ||
        workflowRun.event !== "workflow_dispatch" || workflowRun.run_attempt !== attempt ||
        workflowRun.status !== "completed" || !["success", "failure"].includes(workflowRun.conclusion)) {
      throw new Error();
    }
    stage = "JOB_METADATA";
    const jobs = api(endpoint + "/attempts/1/jobs", endpoint + "/jobs?filter=latest");
    const [job] = jobs.jobs;
    const steps = job?.steps === undefined ? [] : job.steps;
    const verifiedSteps = Array.isArray(steps) ? steps.filter(step => step?.name === stepName) : [];
    if (jobs.total_count !== 1 || jobs.jobs.length !== 1 || job.name !== jobName ||
        job.run_id !== Number(runId) || job.run_attempt !== attempt || job.head_sha !== reviewedSha ||
        !Number.isSafeInteger(job.id) || job.id <= 0 || job.status !== "completed" ||
        job.conclusion !== workflowRun.conclusion || !Array.isArray(steps)) {
      throw new Error();
    }
    stage = "JOB_LOG";
    const logArgs = ["run", "view", runId, "--repo", "github.com/" + repository, "--attempt", "1",
      "--job", String(job.id), "--log"];
    const log = readGitHub(invoke, [logArgs, logArgs]);
    const lines = log.split(/\r?\n/).flatMap(line => {
      const [name, step, entry] = line.split("\t", 3);
      const payload = /^\d{4}-\d\d-\d\dT\S+Z (.*)$/.exec(entry)?.[1];
      return name === jobName && payload ? [{ step, payload }] : [];
    });
    const scenarioLines = lines.filter(({ payload }) => caseMarker.test(payload) || payload === schedulingMarker);
    const envelopes = lines.filter(({ payload }) => payload.startsWith(evidencePrefix));
    const [acceptanceStep] = verifiedSteps;
    const completedStep = acceptanceStep?.status === "completed" &&
      ["success", "failure"].includes(acceptanceStep.conclusion);
    const staleStep = ["pending", "in_progress"].includes(acceptanceStep?.status) &&
      acceptanceStep.conclusion === null;
    if (steps.length && (verifiedSteps.length !== 1 || (!completedStep && !(staleStep && envelopes.length)))) {
      throw provenanceError("JOB_METADATA");
    }
    if (envelopes.length) {
      stage = "EVIDENCE_ENVELOPE";
      if (envelopes.length !== 1 || envelopes[0].payload.length > 50000 ||
          (envelopes[0].step !== stepName && !(steps.length === 0 && envelopes[0].step === "UNKNOWN STEP"))) {
        throw new Error();
      }
      const envelope = JSON.parse(envelopes[0].payload.slice(evidencePrefix.length));
      const identity = {
        repository, workflowRef: repository + "/" + workflowPath + "@refs/heads/test/native-stage-a",
        workflowSha: reviewedSha, runId, attempt: String(attempt), job: jobName, sha: reviewedSha,
        event: "workflow_dispatch",
      };
      if (!envelope || Object.keys(envelope).length !== Object.keys(identity).length + 2 ||
          !Object.entries(identity).every(([key, value]) => envelope[key] === value) ||
          !Number.isSafeInteger(envelope.exitCode) || envelope.exitCode < -255 || envelope.exitCode > 255 ||
          (envelope.exitCode === 0) !== (job.conclusion === "success") ||
          (completedStep && acceptanceStep.conclusion !== job.conclusion) ||
          !Array.isArray(envelope.records) || envelope.records.length > 15 ||
          envelope.records.length !== scenarioLines.length ||
          !scenarioLines.every(({ step, payload }, i) => step === envelopes[0].step && payload === envelope.records[i] &&
            payload.length <= 4096) || lines.indexOf(envelopes[0]) < lines.indexOf(scenarioLines.at(-1))) {
        throw new Error();
      }
      stage = "EVIDENCE_WORKFLOW";
      for (const [path, accepted] of Object.entries(reviewedEvidenceFiles)) {
        const endpoint = "repos/" + repository + "/contents/" + path + "?ref=" + reviewedSha;
        const args = ["api", "--hostname", "github.com", "-H", "Accept: application/vnd.github.raw+json", endpoint];
        const contents = readGitHub(invoke, [args, args]);
        const pin = createHash("sha256").update(contents).digest("hex");
        if (!accepted.includes(pin) ||
            (path.endsWith(".py") && ![appointmentWrapperPin, consultationWrapperPin, registrationWrapperPin].includes(pin) &&
             (envelope.records.length > 11 || scenarioLines.some(({ payload }) =>
               /^Stage A native case APT-0[12]-v1: /.test(payload)))) ||
            (path.endsWith(".py") && ![ipdWrapperPin, appointmentWrapperPin, consultationWrapperPin, registrationWrapperPin].includes(pin) &&
             scenarioLines.some(({ payload }) => payload.startsWith("Stage A native case IPD-01-v1: "))) ||
            (path.endsWith(".py") && ![consultationWrapperPin, registrationWrapperPin].includes(pin) &&
             (envelope.records.length > 13 || scenarioLines.some(({ payload }) =>
               payload.startsWith("Stage A native case FA-01-v1: ")))) ||
            (path.endsWith(".py") && pin !== registrationWrapperPin &&
             (envelope.records.length > 14 || scenarioLines.some(({ payload }) =>
               payload.startsWith("Stage A native case REG-02-v1: ")))) ||
            (pin === "77493ad3edb84ff13e7e7a9adda2851c473b1c530bcbe08bf4fd942b38fd4fb9" &&
             scenarioLines.some(({ payload }) => payload.startsWith("Stage A native case LAB-01: ")))) {
          throw new Error();
        }
      }
    } else if (!steps.length) {
      throw provenanceError("JOB_METADATA");
    }
    stage = "SCENARIO_EVIDENCE";
    const seen = new Set();
    for (const { step, payload } of scenarioLines) {
      const structured = caseMarker.exec(payload);
      if (!envelopes.length && step !== stepName) throw provenanceError("STEP_ATTRIBUTION");
      let key;
      let observation;
      if (structured) {
        const id = structured[1].replace(/-v1$/, "");
        if (["LAB-01", "IPD-01", "FA-01", "REG-02", ...appointmentIds].includes(id) && !envelopes.length) {
          throw provenanceError("STEP_ATTRIBUTION");
        }
        const workstream = id === "IPD-01" ? "ipd-nursing" : id.startsWith("FA-") ? "finance-admin" : id === "LAB-01" ? "laboratory" :
          id.startsWith("PH-") ? "pharmacy-inventory" : "reception-opd";
        key = workstream + "/" + id;
        observation = JSON.parse(structured[2]);
        const schema = schemas.get(key);
        if (!matchesSchema(observation, schema)) {
          throw new Error();
        }
      } else {
        key = "reception-opd/OPD-02";
        const denied = { allowed: false, persistedChanges: 0 };
        observation = { create: denied, edit: denied, submit: denied, handoffs: 0 };
      }
      if (seen.has(key)) throw new Error();
      seen.add(key);
      evidence.set(key, observation);
    }
  } catch (error) {
    throw provenanceError(["STEP_ATTRIBUTION", "JOB_METADATA"].includes(error?.code) ? error.code : stage);
  }
  const handle = Object.freeze({ repository, runId, reviewedSha, attempt });
  hostedEvidence.set(handle, evidence);
  return handle;
}

function run(suites, mode, handle) {
  if (!["offline", "native"].includes(mode)) throw new Error("Unknown mode: " + mode);
  const results = [];
  const ids = new Set();
  for (const [workstream, { cases }] of suites) {
    for (const entry of cases) {
      const key = workstream + "/" + entry.id;
      if (!entry.id || typeof entry.check !== "function" || ids.has(key)) {
        throw new Error("Invalid or duplicate acceptance case: " + key);
      }
      ids.add(key);
      if (mode === "native") {
        const evidence = hostedEvidence.get(handle);
        if (!evidence?.has(key)) {
          results.push({ workstream, id: entry.id, mode, status: "blocked", reason: "No verified hosted evidence for this case" });
          continue;
        }
        try {
          const observation = structuredClone(evidence.get(key));
          if (workstream === "reception-opd" && appointmentIds.includes(entry.id) &&
              !appointmentEvidencePassed(entry.id, observation)) {
            throw new Error("Incomplete native appointment qualification");
          }
          if (key === "reception-opd/REG-02") {
            const requiredWriters = ["csv-import", "desk", "importer", "internal-orm", "rest", "rpc"];
            if (!observation.policyApproved || !observation.engineeringPrinciplesApproved ||
                !observation.demographicCorrectionQualified || !observation.releaseWriterInventoryQualified ||
                !observation.ambiguousRoutedForReview || !observation.supervisorConfirmed ||
                !observation.identityReplayVerified || !observation.identityScopeDenialVerified ||
                !observation.identityRollbackVerified ||
                JSON.stringify([...observation.writersDenied].sort()) !== JSON.stringify(requiredWriters) ||
                observation.writerActor !== "synthetic-registration-creator" ||
                observation.importActor !== "synthetic-registration-peer" ||
                observation.scope !== "synthetic-configured-clinic" || observation.configuredCustomProvider ||
                observation.guardedRequestStatus !== 200 || observation.importStartStatus !== 200 ||
                !observation.importOwnerMatches || observation.importTerminalStatus !== "Error" ||
                !observation.importGuardRejected || !observation.protectedStateUnchanged) {
              results.push({ workstream, id: entry.id, mode, status: "blocked", reason: "Incomplete native registration qualification" });
              continue;
            }
          }
          entry.check(observation);
          results.push({ workstream, id: entry.id, mode, status: "pass" });
        } catch {
          results.push({ workstream, id: entry.id, mode, status: "fail", reason: "Hosted evidence failed acceptance assertions" });
        }
      } else if (entry.synthetic === undefined) {
        results.push({ workstream, id: entry.id, mode, status: "not-run", reason: "No offline example evidence" });
      } else {
        try {
          entry.check(structuredClone(entry.synthetic));
          results.push({ workstream, id: entry.id, mode, status: "pass" });
        } catch (error) {
          results.push({ workstream, id: entry.id, mode, status: "fail", reason: error.message });
        }
      }
    }
  }
  return results;
}

if (require.main === module) {
  const [mode = "offline", ...extra] = process.argv.slice(2);
  if (extra.length && (mode !== "native" || extra.length !== 2)) {
    throw new Error("Usage: node run-acceptance.cjs [offline|native [run-id reviewed-commit-sha]]");
  }
  const provenance = extra.length ? collectHostedEvidence(...extra) : undefined;
  const suites = groups.map(name => [name, require("../" + name + "/acceptance.cjs")]);
  const results = run(suites, mode, provenance);
  const totals = { pass: 0, fail: 0, blocked: 0, "not-run": 0 };
  for (const result of results) totals[result.status]++;
  console.log(JSON.stringify({ mode, provenance, totals, results }, null, 2));
  process.exitCode = totals.fail ? 1 : totals.blocked || totals["not-run"] ? 2 : 0;
}

module.exports = { run, collectHostedEvidence };
