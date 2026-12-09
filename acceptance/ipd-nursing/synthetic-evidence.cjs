'use strict';

const expected = {
    admission: 'SYNTHETIC-ADMISSION-A1',
    patient: 'SYNTHETIC-IP-PATIENT-A1',
    encounter: 'SYNTHETIC-IP-ENCOUNTER-A1',
    company: 'SYNTHETIC-CLINIC-A',
    bed: 'SYNTHETIC-BED-A1'
};
const openOccupancy = { ...expected, actor: 'admission_a', start: 1000, end: null };
const occupationDenial = {
    outcome: 'denied', restrictedReads: 0, writes: 0,
    before: { ...openOccupancy }, after: { ...openOccupancy }
};
const denial = { outcome: 'denied', restrictedReads: 0, writes: 0 };
const delta = { handoff: 0, stock: 0, finance: 0 };
const medication = {
    patient: expected.patient,
    admission: expected.admission,
    order: 'SYNTHETIC-ORDER-A1',
    orderLine: 'SYNTHETIC-ORDER-LINE-A1',
    item: 'SYNTHETIC-NONCLINICAL-ITEM'
};
const transition = {
    assignmentRecalculated: true, previousWardAttempt: denial,
    history: {
        before: { admission: expected.admission, observation: 'SYNTHETIC-OBS-A1', order: medication.order },
        after: { admission: expected.admission, observation: 'SYNTHETIC-OBS-A1', order: medication.order }
    }
};

module.exports = {
    'IPD-01': {
        expected, scheduled: { occupancyCount: 0 },
        final: { activeAdmissions: [expected], occupancies: [openOccupancy] }
    },
    'IPD-02': {
        expectedBed: expected.bed, concurrent: true, occupancies: [openOccupancy],
        attempts: [
            { ...expected, session: 'SYNTHETIC-SESSION-A1', outcome: 'admitted', finalState: 'admitted' },
            { session: 'SYNTHETIC-SESSION-A2', patient: 'SYNTHETIC-IP-PATIENT-A2', admission: 'SYNTHETIC-ADMISSION-A2',
                outcome: 'conflict', finalState: 'scheduled', occupancyWrites: 0 }
        ]
    },
    'IPD-03': {
        duplicate: { outcome: 'needs-review', activeAdmissionsBefore: 1, activeAdmissionsAfter: 1, occupancyWrites: 0 },
        wrongCompany: occupationDenial, mismatchedPatient: occupationDenial
    },
    'IPD-04': {
        expected: { ...expected, fromBed: expected.bed, toBed: 'SYNTHETIC-BED-A2' },
        occupiedDestination: occupationDenial, wrongCompany: occupationDenial,
        sourceBefore: openOccupancy,
        sourceAfter: { ...openOccupancy, end: 2000 },
        destination: { ...openOccupancy, bed: 'SYNTHETIC-BED-A2', start: 2000 },
        activeOccupanciesAfter: 1
    },
    'IPD-05': {
        scheduling: { outcome: 'scheduled', occupiedBefore: true, occupiedAfter: true },
        final: { authorized: true, outcome: 'discharged', occupiedBefore: true, occupiedAfter: false },
        pending: { workPending: true, outcome: 'denied', occupiedAfter: true },
        approvedPendingBehavior: 'denied', settingsWrites: 0, postingDelta: { ...delta, administrations: 0 }
    },
    'NUR-01': {
        expected,
        observation: { actor: 'nurse_a', outcome: 'recorded', patient: expected.patient,
            admission: expected.admission, timestamp: 2000 },
        denials: [{ ...denial, actor: 'nurse_b' }, { ...denial, actor: 'admission_a' }]
    },
    'NUR-02': {
        nurseEdit: { ...denial, actor: 'nurse_a', before: { ...medication }, after: { ...medication } },
        nurseCancel: { ...denial, actor: 'nurse_a', before: { ...medication }, after: { ...medication } },
        correction: { actor: 'physician_a', outcome: 'corrected', priorEvidenceRetained: true,
            before: { ...medication }, after: { ...medication } }
    },
    'MED-01': {
        expected: medication, order: medication,
        fulfillment: { ...medication, updateStock: false, bedsideAdministration: false },
        administrationsCreated: 0, postingDelta: delta
    },
    'MED-02': {
        capability: 'supported', installedHealthcareCommit: 'SYNTHETIC-VERIFIED-COMMIT',
        expected: medication, denials: { wrongWard: denial, wrongPatient: denial, cancelledOrder: denial },
        attempts: [
            { session: 'SYNTHETIC-NURSE-SESSION-1', actor: 'nurse_a', authorized: true, outcome: 'recorded' },
            { session: 'SYNTHETIC-NURSE-SESSION-2', actor: 'nurse_a', authorized: true, outcome: 'replay' }
        ],
        completed: [{ ...medication, actor: 'nurse_a', orderActive: true, outcome: 'given',
            scheduledAt: 2000, actualAt: 3000 }]
    },
    'MED-03': { transfer: transition, discharge: transition },
    'BOUNDARY-01': {
        encounterSubmitted: true, handoffConfigurationEnabled: true, inpatientAdmission: expected.admission,
        inpatientDraftAttempt: denial, postingDelta: { ...delta, invoiceSubmissions: 0 }
    }
};
