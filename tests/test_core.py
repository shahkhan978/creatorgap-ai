"""Unit tests: subscriber filter, classification, ranking. Run: python -m pytest tests/ -q  (or unittest)."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from providers.youtube import qualifies, classify_format, rank_score

class TestSubscriberFilter(unittest.TestCase):
    def test_bounds_inclusive(self):
        self.assertTrue(qualifies(1000, False)); self.assertTrue(qualifies(50000, False))
    def test_outside_excluded(self):
        self.assertFalse(qualifies(999, False)); self.assertFalse(qualifies(50001, False))
    def test_hidden_excluded(self):
        self.assertFalse(qualifies(None, True)); self.assertFalse(qualifies(20000, True))

class TestClassification(unittest.TestCase):
    def test_shorts(self): self.assertEqual(classify_format([True]*8 + [False]*2), "Shorts")
    def test_longform(self): self.assertEqual(classify_format([True]*2 + [False]*8), "Long-form")
    def test_mixed(self): self.assertEqual(classify_format([True]*5 + [False]*5), "Mixed")
    def test_needs_review(self): self.assertEqual(classify_format([True, False]), "Needs Review")
    def test_none_ignored(self): self.assertEqual(classify_format([True]*7 + [None]*3 + [False]*3), "Shorts")

class TestRanking(unittest.TestCase):
    # v1.3.0 weights: Niche 30% · Country 20% · Virality 20% · Recent 10% ·
    # Consistency 10% · Engagement 10% (virality is the 6th argument).
    def test_full(self):
        s, inc = rank_score(1.0, 1.0, 1.0, 1.0, 1.0, 1.0); self.assertEqual(s, 1.0); self.assertEqual(inc, 0)
    def test_full_without_virality_is_incomplete(self):
        s, inc = rank_score(1.0, 1.0, 1.0, 1.0, 1.0); self.assertEqual(s, 1.0); self.assertEqual(inc, 1)
    def test_incomplete_renormalised(self):
        s, inc = rank_score(0.8, None, None, None, None); self.assertEqual(s, 0.8); self.assertEqual(inc, 1)
    def test_none_all(self):
        s, inc = rank_score(None, None, None, None, None); self.assertEqual(s, 0.0); self.assertEqual(inc, 1)
    def test_virality_weight(self):
        # Virality 1.0 vs 0.0 moves the score by exactly its 20% weight.
        a, _ = rank_score(0.5, 0.5, 0.5, 0.5, 0.5, 1.0)
        b, _ = rank_score(0.5, 0.5, 0.5, 0.5, 0.5, 0.0)
        self.assertAlmostEqual(a - b, 0.2, places=2)

if __name__ == "__main__":
    unittest.main()
