const assert = require("node:assert/strict");
const fixture = require("./laboratory-scenarios.json");

const [clinicA] = fixture.scope.clinics;
const [patientA, patientB] = fixture.scope.patient_ids;
const [encounterA] = fixture.scope.encounter_ids;
const [specimenA, specimenB, recollected] = fixture.scope.specimen_ids;

function identifier(value, label) {
  assert.equal(typeof value, "string", label);
  assert.match(value, /^SYN-LAB-\S+$/, label);
}

function audit(entry, actor) {
  assert.equal(entry.actor, actor);
  assert.equal(typeof entry.at, "string");
  assert.ok(Number.isFinite(Date.parse(entry.at)), "record the audit timestamp");
}

function unchanged(evidence) {
  assert.ok(evidence.before && typeof evidence.before === "object", "record before snapshot");
  assert.deepEqual(evidence.after, evidence.before);
}

function deniedRoutes(evidence, names) {
  for (const name of names) assert.equal(evidence.routes[name], "deny", name);
}

const checks = {
  "LAB-01"(e) {
    identifier(e.order.id, "order identifier");
    assert.deepEqual([e.order.patient, e.order.encounter, e.order.clinic], [patientA, encounterA, clinicA]);
    assert.equal(e.order.collectedCount, 0);
    assert.equal(e.order.releasedCount, 0);
  },
  "LAB-02"(e) {
    deniedRoutes(e, ["ui", "directWrite"]);
    unchanged(e);
    assert.deepEqual(e.createdOrders, []);
    assert.deepEqual(e.createdResults, []);
  },
  "LAB-03"(e) {
    assert.equal(e.offeredSpecimen.id, specimenB);
    assert.equal(e.offeredSpecimen.patient, patientB);
    assert.equal(e.before.order.patient, patientA);
    unchanged(e);
  },
  "LAB-04"(e) {
    identifier(e.orderId, "order identifier");
    assert.deepEqual([e.specimen.id, e.specimen.order, e.specimen.patient], [specimenA, e.orderId, patientA]);
    audit(e.collection, e.actor);
    identifier(e.collection.id, "collection identifier");
    assert.deepEqual(e.replayActiveCollections, [e.collection.id]);
  },
  "LAB-05"(e) {
    identifier(e.orderId, "order identifier");
    assert.deepEqual([e.rejected.id, e.rejected.order, e.rejected.patient], [specimenA, e.orderId, patientA]);
    assert.equal(e.rejected.status, "rejected");
    assert.equal(typeof e.rejected.reason, "string");
    assert.ok(e.rejected.reason.trim().length > 0);
    assert.deepEqual([e.recollection.id, e.recollection.order, e.recollection.patient], [recollected, e.orderId, patientA]);
  },
  "LAB-06"(e) {
    identifier(e.draft.id, "draft identifier");
    assert.deepEqual([e.draft.patient, e.draft.specimen, e.draft.enteredBy], [patientA, specimenA, e.actor]);
    assert.equal(e.draft.released, false);
    assert.equal(e.unauthorizedResultRead, "deny");
  },
  "LAB-07"(e) {
    deniedRoutes(e, ["ui", "directWrite"]);
    unchanged(e);
    assert.deepEqual(e.emittedNotifications, []);
    assert.deepEqual(e.createdReleasedReports, []);
  },
  "LAB-08"(e) {
    identifier(e.report.id, "report identifier");
    assert.deepEqual([e.report.patient, e.report.encounter, e.report.specimen], [patientA, encounterA, specimenA]);
    assert.equal(e.report.released, true);
    assert.equal(e.verification.report, e.report.id);
    audit(e.verification, e.actor);
  },
  "LAB-09"(e) {
    deniedRoutes(e, ["ui", "directRead", "search", "restrictedReport"]);
    assert.equal(e.targetClinic, clinicA);
    assert.deepEqual(e.disclosedIdentifiers, []);
    assert.deepEqual(e.disclosedObservations, []);
  },
  "LAB-10"(e) {
    identifier(e.before.orderId, "order identifier");
    assert.equal(e.after.orderId, e.before.orderId);
    assert.equal(e.before.status, "open");
    assert.equal(e.after.status, "cancelled");
    audit(e.cancellation, e.actor);
    assert.equal(typeof e.cancellation.reason, "string");
    assert.ok(e.cancellation.reason.trim().length > 0);
    assert.deepEqual(e.after.audit.slice(0, -1), e.before.audit);
    assert.deepEqual(e.after.audit.at(-1), e.cancellation);
    assert.equal(e.releaseAfterCancellation, "deny");
  },
  "LAB-11"(e) {
    assert.equal(e.before.report.released, true);
    unchanged(e);
    identifier(e.before.report.id, "historical report identifier");
    identifier(e.correction.id, "approved correction identifier");
    assert.equal(e.correction.originalReport, e.before.report.id);
    assert.equal(e.correction.audit.originalReport, e.before.report.id);
  },
  "LAB-12"(e) {
    identifier(e.report.id, "report identifier");
    assert.equal(e.report.released, true);
    assert.equal(e.acknowledgment.report, e.report.id);
    audit(e.acknowledgment, e.actor);
    assert.ok(Array.isArray(e.beforeObservations));
    assert.deepEqual(e.afterObservations, e.beforeObservations);
  },
};

const [clinic] = fixture.scope.clinics;
const [patient, otherPatient] = fixture.scope.patient_ids;
const [encounter] = fixture.scope.encounter_ids;
const [specimen, otherSpecimen] = fixture.scope.specimen_ids;
const order = "SYN-LAB-ORDER-A";
const report = "SYN-LAB-REPORT-A";
const collector = "SYN-LAB-COLLECTOR-A";
const reviewer = "SYN-LAB-REVIEWER-A";
const technician = "SYN-LAB-TECHNICIAN-A";
const clinician = "SYN-LAB-ORDERER-A";
const at = "2030-01-02T10:00:00Z";
const cancellation = { actor: reviewer, at, reason: "SYNTHETIC cancellation" };
const rejected = { id: specimen, order, patient, status: "rejected", reason: "SYNTHETIC invalid label" };
const released = { released: true, id: report };
const routeDeny = { ui: "deny", directWrite: "deny" };

const samples = {
  "LAB-01": { order: { id: order, patient, encounter, clinic, collectedCount: 0, releasedCount: 0 } },
  "LAB-02": { routes: routeDeny, before: {}, after: {}, createdOrders: [], createdResults: [] },
  "LAB-03": { offeredSpecimen: { id: otherSpecimen, patient: otherPatient },
    before: { order: { patient } }, after: { order: { patient } } },
  "LAB-04": { orderId: order, specimen: { id: specimen, order, patient },
    collection: { id: "SYN-LAB-COLLECTION-A", actor: collector, at }, replayActiveCollections: ["SYN-LAB-COLLECTION-A"] },
  "LAB-05": { orderId: order, rejected, recollection: { id: recollected, order, patient } },
  "LAB-06": { draft: { id: report, patient, specimen, enteredBy: technician, released: false }, unauthorizedResultRead: "deny" },
  "LAB-07": { routes: routeDeny, before: {}, after: {}, emittedNotifications: [], createdReleasedReports: [] },
  "LAB-08": { report: { ...released, patient, encounter, specimen }, verification: { report, actor: reviewer, at } },
  "LAB-09": { routes: { ui: "deny", directRead: "deny", search: "deny", restrictedReport: "deny" },
    targetClinic: clinic, disclosedIdentifiers: [], disclosedObservations: [] },
  "LAB-10": { before: { orderId: order, status: "open", audit: [] },
    after: { orderId: order, status: "cancelled", audit: [cancellation] }, cancellation, releaseAfterCancellation: "deny" },
  "LAB-11": { before: { report: released }, after: { report: released },
    correction: { id: "SYN-LAB-CORRECTION-A", originalReport: report, audit: { originalReport: report } } },
  "LAB-12": { report: released, acknowledgment: { report, actor: clinician, at },
    beforeObservations: ["SYN-LAB-OBSERVATION-A"], afterObservations: ["SYN-LAB-OBSERVATION-A"] },
};

const cases = fixture.cases.map(({ id, actor, expect }) => ({
  id,
  synthetic: { ...samples[id], actor, outcome: expect },
  check(evidence) {
    assert.equal(evidence.actor, actor, id);
    assert.equal(evidence.outcome, expect, id);
    checks[id](evidence);
    return true;
  },
}));

module.exports = { cases };
