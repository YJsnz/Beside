import unittest

from app.assignments.tiers import recommend_tier


class TierAdviceTests(unittest.TestCase):
    def test_conservative_suggestions(self):
        def evidence(statuses, questions=2, tier='basic'):
            return {'tier': tier, 'targetQuestions': 2, 'assignments': [
                {'status': status, 'validEnds': 1, 'validQuestions': questions} for status in statuses]}
        self.assertEqual(recommend_tier(evidence(['completed'] * 2))['suggestedTier'], 'basic')
        up = recommend_tier(evidence(['completed'] * 3))
        self.assertEqual((up['suggestedTier'], up['sampleCount']), ('advanced', 3))
        self.assertEqual(recommend_tier(evidence(['completed'] * 3, 0))['suggestedTier'], 'basic')
        self.assertEqual(recommend_tier(evidence(['reading'] * 3, tier='advanced'))['suggestedTier'], 'basic')
        self.assertEqual(recommend_tier(evidence(['completed'] * 3, tier='high'))['suggestedTier'], 'high')
        self.assertIsNone(recommend_tier(evidence(['completed'] * 3, tier=None))['suggestedTier'])
        self.assertEqual(recommend_tier({'tier': 'basic', 'targetQuestions': 2, 'assignments': [
            {'status': 'completed', 'validEnds': 0, 'validQuestions': 2}]})['sampleCount'], 0)
