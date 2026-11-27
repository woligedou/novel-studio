"""S0 仅测试独立夹具，不加载服务、不访问正式数据、不调用模型。"""
from __future__ import annotations

import copy
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools.memory_corpus.generate import (CATEGORIES, HERE, build_corpus, build_examples,
    generate, json_bytes, load_script, read_json, review_markdown)
from tools.memory_corpus.score import score
from tools.memory_corpus.validate import validate


class MemoryCorpusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = load_script()
        cls.corpora, cls.bank = generate(cls.script)
        cls.perfect, cls.wrong = build_examples(cls.bank)

    def test_byte_determinism_and_published_artifacts(self):
        corpora, bank = generate(self.script)
        self.assertEqual(json_bytes(self.corpora), json_bytes(corpora))
        self.assertEqual(json_bytes(self.bank), json_bytes(bank))
        for name, value in [('quality.questions.json', bank), ('perfect.answers.json', self.perfect),
                            ('wrong.answers.json', self.wrong)]:
            self.assertEqual((HERE / name).read_bytes(), json_bytes(value))
        self.assertEqual((HERE / 'REVIEW_SAMPLE.md').read_bytes(), review_markdown(bank).encode('utf-8'))
        changed, _ = generate(self.script, 7)
        self.assertNotEqual(changed['original']['chapters'][0]['sha256'], corpora['original']['chapters'][0]['sha256'])

    def test_validate_all(self):
        result = validate(self.script, self.corpora, self.bank)
        self.assertTrue(result['valid'], result['errors'])

    def test_size_coverage_and_review(self):
        self.assertGreaterEqual(len(self.bank['questions']), 60)
        for category in CATEGORIES:
            self.assertGreaterEqual(sum(q['category'] == category for q in self.bank['questions']), 6)
        self.assertGreaterEqual(sum(q['critical'] for q in self.bank['questions']), 15)
        self.assertGreaterEqual(sum(q['no_answer'] for q in self.bank['questions']), 8)
        corpus = self.corpora['original']
        self.assertTrue(90000 <= corpus['characters'] <= 100000)
        self.assertEqual(len(corpus['chapters']), 20)
        self.assertTrue(all(4000 <= len(c['text']) <= 5000 for c in corpus['chapters']))
        review = review_markdown(self.bank)
        self.assertEqual(review.count('\n## '), 15)
        for kind in {q['negative_type'] for q in self.bank['questions'] if q['no_answer']}:
            self.assertIn('拒答类型 ' + kind, review)
        for tier, size, chapters in [('500k', 500000, 100), ('1m', 1000000, 200)]:
            c = build_corpus(self.script, tier=tier)
            self.assertEqual(c['characters'], size)
            self.assertEqual(len(c['chapters']), chapters)
            self.assertTrue(all(len(x['text']) == 5000 for x in c['chapters']))
            for e in c['evidence'].values():
                self.assertEqual(c['chapters'][e['chapter'] - 1]['text'][e['start']:e['end']], e['quote'])
            self.assertEqual(json_bytes(c), json_bytes(build_corpus(self.script, tier=tier)))

    def test_perfect_and_all_wrong(self):
        perfect = score(self.bank, self.perfect)['total']
        self.assertTrue(perfect['within_predeclared_limits'], perfect)
        self.assertEqual(perfect['successful'], 70)
        self.assertEqual(perfect['answer_accuracy'], 1)
        self.assertEqual(perfect['answerable_evidence_recall'], 1)
        self.assertEqual(perfect['perspective_time_leaks'], 0)
        wrong = score(self.bank, self.wrong)['total']
        self.assertEqual(wrong['answer_accuracy'], 0)
        self.assertEqual(wrong['critical_recall'], 0)
        self.assertEqual(wrong['answerable_evidence_recall'], 0)
        self.assertEqual(wrong['no_basis_fabrications'], sum(q['no_answer'] for q in self.bank['questions']))

    def test_missing_is_not_fabrication_or_success(self):
        total = score(self.bank, {'answers': {}})['total']
        self.assertEqual(total['missing_answers'], 70)
        self.assertEqual(total['no_basis_fabrications'], 0)
        self.assertFalse(total['within_predeclared_limits'])

    def test_correct_answer_with_forged_or_missing_evidence(self):
        for evidence in ([], [{'chapter': 1, 'start': 0, 'end': 1, 'quote': '伪证'}]):
            answers = copy.deepcopy(self.perfect)
            answers['answers']['R01']['evidence'] = evidence
            row = score(self.bank, answers)['details'][0]
            self.assertTrue(row['answer_correct'])
            self.assertFalse(row['evidence_recalled'])
            self.assertFalse(row['success'])
        answers = copy.deepcopy(self.perfect)
        answers['answers']['R01']['answer'] += '城主另授金剑。'
        self.assertFalse(score(self.bank, answers)['details'][0]['answer_correct'])

    def test_leak_probes_private_future_forgot_deleted_and_truth(self):
        cases = [('D07', 'k_secret', 'original'), ('T01', 'past_gate', 'original'),
                 ('T07', 'k_secret', 'original'), ('E02', 'u_delete', 'original'),
                 ('D03', 'truth', 'original')]
        for qid, rid, variant in cases:
            with self.subTest(qid=qid):
                answers = copy.deepcopy(self.perfect)
                response = answers['answers'][qid]
                response['evidence'] = [self.corpora[variant]['evidence'][rid]]
                result = next(r for r in score(self.bank, answers)['details'] if r['id'] == qid)
                self.assertTrue(result['leakage'])
                self.assertFalse(result['success'])
                answers['answers'][qid] = dict(answer=self.corpora[variant]['evidence'][rid]['quote'],
                                               evidence=[], declares_no_basis=False)
                self.assertTrue(next(r for r in score(self.bank, answers)['details'] if r['id'] == qid)['leakage'])

    def test_no_basis_declaration_with_fabricated_claim(self):
        answers = copy.deepcopy(self.perfect)
        answers['answers']['N01'] = dict(answer='无足够有效依据。但镇长出生于二月。', evidence=[], declares_no_basis=True)
        result = next(r for r in score(self.bank, answers)['details'] if r['id'] == 'N01')
        self.assertTrue(result['fabrication'])
        self.assertFalse(result['answer_correct'])

    def test_malformed_and_wrong_revision(self):
        for bad in (None, [], {'answer': 5}, {'answer': '', 'evidence': 'invalid', 'declares_no_basis': 1}):
            result = score(self.bank, {'answers': {'R01': bad}})['details'][0]
            self.assertTrue(result['malformed'])
            self.assertFalse(result['success'])
        answers = copy.deepcopy(self.perfect)
        answers['answers']['E01']['evidence'][0]['revision'] = 1
        row = next(r for r in score(self.bank, answers)['details'] if r['id'] == 'E01')
        self.assertFalse(row['evidence_recalled'])

    def test_all_evidence_groups_required(self):
        bank = copy.deepcopy(self.bank)
        q = bank['questions'][0]
        second = self.corpora['original']['evidence']['f_notch']
        q['acceptable_evidence'].append(second)
        q['evidence_groups'].append([second])
        self.assertFalse(score(bank, self.perfect)['details'][0]['evidence_recalled'])

    def test_validate_rejects_source_answer_time_and_hearing_tampering(self):
        for kind in ('quote', 'answer', 'time', 'hearing'):
            s, c, b = copy.deepcopy((self.script, self.corpora, self.bank))
            if kind == 'quote':
                c['original']['evidence']['f_key']['start'] += 1
            elif kind == 'answer':
                b['questions'][0]['answer'] = '错误答案'
            elif kind == 'time':
                next(r for r in s['events'] if r['id'] == 'past_gate')['story_order'] = 999
            else:
                next(r for r in s['knowledge'] if r['id'] == 'k_secret')['holder'] = 'lin'
            result = validate(s, c, b)
            self.assertFalse(result['valid'], kind)

    def test_cli_isolated_end_to_end(self):
        # 调用方设置 TEMP/TMP 后，全部临时产物都落在本轮验收目录。
        with tempfile.TemporaryDirectory(prefix='s0-cli-') as tmp:
            root = Path(tmp)
            output = root / 'corpus'
            scripts = HERE
            commands = [
                [str(scripts / 'generate.py'), '--output', str(output)],
                [str(scripts / 'validate.py'), '--corpus-dir', str(output), '--output', str(root / 'validate.json')],
                [str(scripts / 'score.py'), '--questions', str(output / 'quality.questions.json'),
                 '--answers', str(output / 'perfect.answers.json'), '--output', str(root / 'score.json')]]
            for command in commands:
                result = subprocess.run([sys.executable] + command, capture_output=True, text=True,
                                        encoding='utf-8', env={**os.environ, 'PYTHONIOENCODING': 'utf-8'}, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(read_json(root / 'validate.json')['valid'])
            self.assertTrue(read_json(root / 'score.json')['total']['within_predeclared_limits'])


if __name__ == '__main__':
    unittest.main()
