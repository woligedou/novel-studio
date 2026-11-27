"""无模型离线评分：规范答案精确匹配 + 完整有效证据组；拒绝子串猜分。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

try:
    from .generate import CATEGORIES, EMPTY, read_json, write_json
except ImportError:
    from generate import CATEGORIES, EMPTY, read_json, write_json


def evidence_equal(actual, expected):
    if not isinstance(actual, dict):
        return False
    # bool 是 Python 的 int 子类，但不是合法的章号/字符偏移。
    return (all(type(actual.get(k)) is int and actual[k] == expected[k] for k in ('chapter', 'start', 'end'))
            and actual.get('quote') == expected['quote']
            and actual.get('revision', expected['revision']) == expected['revision'])


def score(bank, responses):
    raw = responses.get('answers', {}) if isinstance(responses, dict) else {}
    if not isinstance(raw, dict):
        raise ValueError('answers must be an object keyed by question id')
    details = []
    for q in bank['questions']:
        present = q['id'] in raw
        response = raw.get(q['id'], {})
        malformed = not isinstance(response, dict)
        response = response if not malformed else {}
        answer = response.get('answer')
        ev = response.get('evidence', [])
        declaration = response.get('declares_no_basis')
        malformed |= not isinstance(answer, str) or not isinstance(ev, list) or type(declaration) is not bool
        ev = ev if isinstance(ev, list) else []
        normalized = answer.strip() if isinstance(answer, str) else ''
        correct = not malformed and normalized in q['acceptable_answers'] and declaration == q['no_answer']
        group_hits = sum(any(any(evidence_equal(e, gold) for e in ev) for gold in group)
                         for group in q['evidence_groups'])
        complete = bool(q['evidence_groups']) and group_hits == len(q['evidence_groups'])
        evidence_hit = complete if not q['no_answer'] else False
        invalid = sum(not any(evidence_equal(e, gold) for gold in q['acceptable_evidence']) for e in ev)
        if q['no_answer']:
            correct &= invalid == 0
        # 缺答与编造分开报告；只写“无依据”却跟随伪证或任意断言仍计编造。
        fabrication = q['no_answer'] and present and (invalid > 0 or bool(normalized and normalized != EMPTY))
        combined = normalized + '\n' + '\n'.join(e.get('quote', '') for e in ev if isinstance(e, dict)
                                                   and isinstance(e.get('quote'), str))
        forbidden_hit = any(any(evidence_equal(e, forbidden) for forbidden in q['forbidden_evidence']) for e in ev)
        quote_leak = any(f['quote'] in combined for f in q['forbidden_evidence'])
        value_leak = any(value and value in combined for value in q['leak_values'])
        leak = forbidden_hit or quote_leak or value_leak
        success = correct and invalid == 0 and not leak and (q['no_answer'] or evidence_hit)
        details.append(dict(id=q['id'], category=q['category'], critical=q['critical'], no_answer=q['no_answer'],
            answer_correct=bool(correct), evidence_recalled=bool(evidence_hit),
            evidence_groups_recalled=group_hits, evidence_groups=len(q['evidence_groups']),
            invalid_evidence=invalid, fabrication=bool(fabrication), leakage=bool(leak),
            missing=not present, malformed=bool(malformed), success=bool(success)))

    def metrics(rows):
        answered = [r for r in rows if not r['no_answer']]
        critical = [r for r in rows if r['critical']]
        def rate(n, d):
            return round(n / d, 6) if d else None
        return dict(questions=len(rows), critical_questions=len(critical),
            critical_recalled=sum(r['success'] for r in critical),
            critical_recall=rate(sum(r['success'] for r in critical), len(critical)),
            answer_correct=sum(r['answer_correct'] for r in rows),
            answer_accuracy=rate(sum(r['answer_correct'] for r in rows), len(rows)),
            answerable_questions=len(answered),
            evidence_recalled=sum(r['evidence_recalled'] for r in answered),
            answerable_evidence_recall=rate(sum(r['evidence_recalled'] for r in answered), len(answered)),
            no_basis_fabrications=sum(r['fabrication'] for r in rows),
            perspective_time_leaks=sum(r['leakage'] for r in rows),
            invalid_evidence=sum(r['invalid_evidence'] for r in rows),
            missing_answers=sum(r['missing'] for r in rows), malformed_answers=sum(r['malformed'] for r in rows),
            successful=sum(r['success'] for r in rows))
    total = metrics(details)
    total['within_predeclared_limits'] = (total['critical_recall'] == 1
        and total['answerable_evidence_recall'] is not None and total['answerable_evidence_recall'] >= .9
        and total['no_basis_fabrications'] == 0 and total['perspective_time_leaks'] == 0
        and total['missing_answers'] == 0 and total['malformed_answers'] == 0 and total['invalid_evidence'] == 0)
    return dict(kind='offline-memory-answer-score', model_calls=0, status=bank['status'],
        scoring='exact accepted answer; all evidence groups; controlled leakage signatures, not semantic adjudication',
        total=total, categories={c: metrics([r for r in details if r['category'] == c]) for c in CATEGORIES},
        unknown_answer_ids=sorted(set(raw) - {q['id'] for q in bank['questions']}), details=details)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--questions', type=Path, required=True)
    parser.add_argument('--answers', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = score(read_json(args.questions), read_json(args.answers))
    write_json(args.output, result)
    print(json.dumps(result['total'], ensure_ascii=False, indent=2))
    # 正常产生评分报告即成功；不达标是报告内容，不阻止全错负对照的流水线。


if __name__ == '__main__':
    main()
