import json
import unittest

from novel_studio.v2 import prompts


class OpenReviewTests(unittest.TestCase):
    def test_open_and_empty_options_keep_both_author_decisions_blocking(self):
        issue = {'location': '渡口', 'evidence': '铜铃响了', 'problem': '需要作者选择', 'severity': 'major'}
        raw = json.dumps({'summary': '两处待决', 'issues': [issue, {**issue, 'options': []}]})
        current = prompts.parse_review('judge', raw, source_text='铜铃响了。', open_questions=True)
        self.assertTrue(current['valid'], current)
        self.assertEqual([i['options'] for i in prompts.review_blocking_issues(current)], [[], []])
        self.assertFalse(prompts.parse_review('judge', raw, source_text='铃被取走。', open_questions=True)['valid'])
        self.assertFalse(prompts.parse_review('judge', raw, source_text='铜铃响了。')['valid'])
