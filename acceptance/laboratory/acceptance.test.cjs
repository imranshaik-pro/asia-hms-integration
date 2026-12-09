const assert = require("node:assert/strict");
const { test } = require("node:test");
const { cases } = require("./acceptance.cjs");
const fixture = require("./laboratory-scenarios.json");

const samples = Object.fromEntries(cases.map(({ id, synthetic }) => [id, synthetic]));
const [patient, otherPatient] = fixture.scope.patient_ids;
const [specimen] = fixture.scope.specimen_ids;
const order = "SYN-LAB-ORDER-A";
const report = "SYN-LAB-REPORT-A";
const technician = "SYN-LAB-TECHNICIAN-A";
const at = "2030-01-02T10:00:00Z";

const wrongField = {
  "LAB-01": ["order", { ...samples["LAB-01"].order, patient: otherPatient }],
  "LAB-02": ["createdOrders", [order]],
  "LAB-03": ["after", { order: { patient: otherPatient } }],
  "LAB-04": ["replayActiveCollections", ["SYN-LAB-COLLECTION-A", "SYN-LAB-COLLECTION-B"]],
  "LAB-05": ["recollection", { id: specimen, order, patient }],
  "LAB-06": ["unauthorizedResultRead", "allow"],
  "LAB-07": ["createdReleasedReports", [report]],
  "LAB-08": ["verification", { report, actor: technician, at }],
  "LAB-09": ["disclosedIdentifiers", [otherPatient]],
  "LAB-10": ["releaseAfterCancellation", "allow"],
  "LAB-11": ["correction", { ...samples["LAB-11"].correction, originalReport: "SYN-LAB-REPORT-B" }],
  "LAB-12": ["afterObservations", []],
};

for (const { id, synthetic: evidence, check } of cases) {
  test(id + " accepts recorded synthetic evidence and rejects a targeted mismatch", () => {
    assert.equal(check(evidence), true);
    const [field, value] = wrongField[id];
    assert.throws(() => check({ ...evidence, [field]: value }), { name: "AssertionError" });
  });
}
