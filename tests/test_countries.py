"""Unit tests: 11-country config mapping + country evidence classification.
Run: python -m unittest discover -s tests"""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from providers.countries import (COUNTRIES, COUNTRY_CONFIG, code_for, classify_country_evidence,
                                 EVIDENCE_VERIFIED, EVIDENCE_LIKELY, EVIDENCE_UNCERTAIN)

EXPECTED = {
    "Pakistan": "PK", "India": "IN", "United Arab Emirates (UAE)": "AE", "Saudi Arabia": "SA",
    "Germany": "DE", "France": "FR", "Italy": "IT", "United States (USA)": "US",
    "United Kingdom (UK)": "GB", "Australia": "AU", "New Zealand": "NZ",
}

class TestCountryMapping(unittest.TestCase):
    def test_exactly_11_countries(self):
        self.assertEqual(len(COUNTRIES), 11)
        self.assertEqual(set(COUNTRIES), set(EXPECTED.keys()))
    def test_old_countries_removed(self):
        for old in ("Canada", "Spain", "Netherlands", "Sweden", "Norway", "Switzerland", "United States", "United Kingdom"):
            self.assertNotIn(old, COUNTRIES)
    def test_iso_codes(self):
        for name, code in EXPECTED.items():
            self.assertEqual(code_for(name), code)
            cfg = COUNTRY_CONFIG[name]
            self.assertEqual(cfg["region"], code)
            self.assertTrue(cfg["language"])
            self.assertTrue(cfg["local_terms"])

class TestEvidenceClassification(unittest.TestCase):
    def test_verified_country(self):
        t, s = classify_country_evidence("PK", "Pakistan", text="anything")
        self.assertEqual(t, EVIDENCE_VERIFIED); self.assertEqual(s, 1.0)
    def test_verified_case_insensitive(self):
        t, s = classify_country_evidence("de", "Germany")
        self.assertEqual(t, EVIDENCE_VERIFIED)
    def test_api_country_differs_is_uncertain_low(self):
        t, s = classify_country_evidence("US", "Pakistan", text="pakistan urdu")
        self.assertEqual(t, EVIDENCE_UNCERTAIN); self.assertLess(s, 0.5)
    def test_likely_target_audience(self):
        # No API country, but country term + local script in content + country query match.
        t, s = classify_country_evidence(None, "Pakistan", text="best pakistan کہانی channel", matched_country_query=True)
        self.assertEqual(t, EVIDENCE_LIKELY); self.assertEqual(s, 0.7)
    def test_uncertain_no_evidence(self):
        t, s = classify_country_evidence(None, "Germany", text="generic cooking channel")
        self.assertEqual(t, EVIDENCE_UNCERTAIN); self.assertLessEqual(s, 0.4)
    def test_ranking_order(self):
        _, v = classify_country_evidence("FR", "France")
        _, l = classify_country_evidence(None, "France", text="france français vidéos", matched_country_query=True)
        _, u = classify_country_evidence(None, "France", text="nothing relevant")
        self.assertGreater(v, l); self.assertGreater(l, u)

if __name__ == "__main__":
    unittest.main()
