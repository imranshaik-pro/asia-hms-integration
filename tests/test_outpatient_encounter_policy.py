import unittest

from handoff_policy import is_submitted_outpatient_encounter


class OutpatientEncounterPolicyTests(unittest.TestCase):
    def setUp(self):
        self.encounter = {"company": "Clinic", "docstatus": 1, "inpatient_record": None}

    def test_submitted_outpatient_can_be_linked_to_an_appointment(self):
        for appointment in (None, "SYNTHETIC-APPOINTMENT"):
            with self.subTest(appointment=appointment):
                self.encounter["appointment"] = appointment
                self.assertTrue(is_submitted_outpatient_encounter(self.encounter, "Clinic"))

    def test_inpatient_record_blocks_even_an_appointment_linked_encounter(self):
        self.encounter.update(appointment="SYNTHETIC-APPOINTMENT", inpatient_record="SYNTHETIC-ADMISSION")
        self.assertFalse(is_submitted_outpatient_encounter(self.encounter, "Clinic"))

    def test_only_submitted_encounters_are_eligible(self):
        for status in (None, 0, 2):
            with self.subTest(docstatus=status):
                self.encounter["docstatus"] = status
                self.assertFalse(is_submitted_outpatient_encounter(self.encounter, "Clinic"))

    def test_approved_clinic_is_required(self):
        self.assertFalse(is_submitted_outpatient_encounter(self.encounter, "Other Clinic"))
        for company in (None, ""):
            with self.subTest(company=company):
                self.encounter["company"] = company
                self.assertFalse(is_submitted_outpatient_encounter(self.encounter, company))
