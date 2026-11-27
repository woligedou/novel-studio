"""验证来源区间、认知传播、叙述/故事双时间与金标准再推导。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

try:
    from .generate import (ATTITUDES, CATEGORIES, HERE, active, build_questions, generate,
                           json_bytes, load_script, read_json, records, resolve, visible, write_json)
except ImportError:
    from generate import (ATTITUDES, CATEGORIES, HERE, active, build_questions, generate,
                          json_bytes, load_script, read_json, records, resolve, visible, write_json)


def validate(script, corpora, bank):
    errors = []
    def check(condition, message):
        if not condition:
            errors.append(message)
    rows = records(script)
    ids = {r['id']: r for r in rows}
    entities = {e['id']: e for e in script['entities']}
    check(len(ids) == len(rows), 'duplicate record id')
    check(len(entities) == len(script['entities']), 'duplicate entity id')
    check(len([e for e in entities.values() if e['type'] == 'person']) >= 6, 'need six people')
    check(len([e for e in entities.values() if e['type'] == 'place']) >= 4, 'need four places')
    for entity in entities.values():
        for alias in entity['aliases']:
            check(1 <= alias['start_chapter'] <= alias['end_chapter'] <= 20, 'alias range: ' + entity['id'])
    for row in rows:
        label = row['id']
        ch, sc = row['narrative_pos']
        check(1 <= ch <= 20 and 1 <= sc <= 4, 'invalid position: ' + label)
        check(isinstance(row['story_order'], int) and bool(row['story_time']), 'missing story time: ' + label)
        check(bool(row['quote']) and bool(row['value']), 'empty source: ' + label)
    for variant, corpus in corpora.items():
        check(corpus['variant'] == variant and corpus['tier'] == 'quality', 'corpus variant/tier mismatch')
        check(len(corpus['chapters']) == 20, 'quality needs 20 chapters')
        check(corpus['characters'] == sum(len(c['text']) for c in corpus['chapters']), 'character total')
        for chapter in corpus['chapters']:
            check(4000 <= len(chapter['text']) <= 5000, f"chapter length: {variant}/{chapter['chapter']}")
            check(hashlib.sha256(chapter['text'].encode('utf-8')).hexdigest() == chapter['sha256'], 'content hash')
            check(chapter['scenes'][0]['start'] == 0 and chapter['scenes'][-1]['end'] == len(chapter['text']), 'scene coverage')
            for left, right in zip(chapter['scenes'], chapter['scenes'][1:]):
                check(left['end'] == right['start'], 'scene continuity')
        for row in rows:
            ev = corpus['evidence'].get(row['id'])
            if not active(row, variant):
                check(ev is None, 'inactive evidence present: ' + row['id'])
                check(not any(row['quote'] in c['text'] for c in corpus['chapters']), 'deleted quote retained: ' + row['id'])
                continue
            check(ev is not None, 'missing evidence: ' + row['id'])
            if ev is None:
                continue
            chapter = corpus['chapters'][ev['chapter'] - 1]
            scene = chapter['scenes'][ev['scene'] - 1]
            check([ev['chapter'], ev['scene']] == row['narrative_pos'], 'evidence narrative position')
            check(scene['start'] <= ev['start'] < ev['end'] <= scene['end'], 'evidence scene bounds')
            check(chapter['text'][ev['start']:ev['end']] == row['quote'] == ev['quote'], 'evidence slice: ' + row['id'])
            check(chapter['text'].count(row['quote']) == 1, 'non-unique quote: ' + row['id'])
            check(chapter['revision'] == ev['revision'], 'revision mismatch')
    for event in script['events']:
        check(event['location'] in entities and entities[event['location']]['type'] == 'place', 'event location')
        check(all(p in entities for p in event['participants']), 'event participants')
        check(all(e in ids for e in event['causes'] + event['effects']), 'event causality reference')
        if event.get('flashback'):
            prior = [c['story_order'] for c in script['chapters'][:event['narrative_pos'][0] - 1]]
            check(event['story_order'] < min(prior), 'flashback story must predate earlier narrative: ' + event['id'])
    check(sum(bool(r.get('flashback')) for r in script['events']) >= 2, 'need two flashbacks')
    for state in script['states']:
        check(state['entity'] in entities, 'state entity')
    hand = sorted([s for s in script['states'] if s['entity'] == 'lin' and s['attribute'] == '右手伤势'], key=lambda s: s['story_order'])
    check(sum(a['value'] != b['value'] for a, b in zip(hand, hand[1:])) >= 3, 'need three state transitions')
    check(any(s['entity'] == 'shen' and s['attribute'] == '正式名' for s in script['states']), 'rename missing')
    for speech in script['utterances']:
        check(speech['speaker'] in entities and all(p in entities for p in speech['listeners']), 'speech participants')
    for k in script['knowledge']:
        source = ids.get(k['source'])
        check(k['holder'] in entities and k['attitude'] in ATTITUDES, 'knowledge holder/attitude')
        check(source is not None, 'knowledge source: ' + k['id'])
        if source is None:
            continue
        check(source['narrative_pos'] <= k['narrative_pos'], 'knowledge precedes revelation: ' + k['id'])
        check(source['story_order'] <= k['acquired_order'], 'knowledge precedes story event: ' + k['id'])
        check(k['story_order'] == k['acquired_order'], 'acquired story time mismatch')
        for v in corpora:
            check(not active(k, v) or active(source, v), 'knowledge survives deleted source: ' + k['id'])
        if k['attitude'] in ('belief', 'suspect') and source in script['utterances']:
            check(k['holder'] in source['listeners'], 'belief/suspect without hearing: ' + k['id'])
        if k['attitude'] == 'known':
            if source in script['utterances']:
                permitted = source['listeners'] + ([source['speaker']] if source.get('mode') == 'thought' else [])
                check(k['holder'] in permitted and source['truth'], 'private/false speech treated as knowledge: ' + k['id'])
            elif source in script['events']:
                check(k['holder'] in source['participants'], 'experience without presence: ' + k['id'])
            elif source in script['knowledge']:
                check(source['holder'] == k['holder'], 'cross-holder recall: ' + k['id'])
    thread_ids = {t['thread'] for t in script['threads']}
    check(len(thread_ids) >= 4, 'need four narrative threads')
    check({'resolved', 'advanced', 'abandoned'} <= {t['status'] for t in script['threads']}, 'thread status coverage')
    for thread in thread_ids:
        steps = sorted([t for t in script['threads'] if t['thread'] == thread], key=lambda t: t['narrative_pos'])
        check(steps[0]['status'] == 'open', 'thread must start open')
        for a, b in zip(steps, steps[1:]):
            check(a['status'] not in ('resolved', 'abandoned'), 'terminal thread reopens')
    check(any(u['truth'] is False for u in script['utterances']), 'lie missing')
    check(any(k['attitude'] == 'belief' and ids[k['source']].get('truth') is False for k in script['knowledge']), 'misbelief missing')
    revision = script['revision']
    for old, new in revision['replacements']:
        check(ids[old]['version'] == 'original' and ids[new]['version'] == 'revised', 'replacement versions')
        check(ids[old]['narrative_pos'] == ids[new]['narrative_pos'], 'replacement position')
    for rid in revision['deleted']:
        check(ids[rid].get('version') == 'original', 'deletion version')
    for a, b in zip(corpora['original']['chapters'], corpora['revised']['chapters']):
        if a['chapter'] != revision['chapter']:
            check(a == b, 'revision modified unrelated chapter')
    questions = bank['questions']
    check(len(questions) >= 60 and len({q['id'] for q in questions}) == len(questions), 'question count/id')
    check(sum(q['critical'] for q in questions) >= 15, 'critical count')
    check(sum(q['no_answer'] for q in questions) >= 8, 'negative count')
    for category in CATEGORIES:
        check(sum(q['category'] == category for q in questions) >= 6, 'category count: ' + category)
    for q in questions:
        spec = q['derivation']
        answer, deps, negative = resolve(script, spec)
        check(q['answer'] == answer and q['no_answer'] == (negative is not None), 'answer derivation: ' + q['id'])
        for dep in deps:
            check(visible(dep, spec), 'future/inactive answer dependency: ' + q['id'])
            if q['perspective'] != 'author':
                check(dep in script['knowledge'] and dep['holder'] == q['perspective'], 'viewpoint dependency: ' + q['id'])
        if q['category'] == '远章召回':
            check(bool(deps) and all(q['at_chapter'] - d['narrative_pos'][0] >= 15 for d in deps), 'remote chapter gap')
        for e in q['acceptable_evidence']:
            corpus = corpora[q['variant']]
            check(e == corpus['evidence'].get(e['record_id']), 'question evidence source: ' + q['id'])
            text = corpus['chapters'][e['chapter'] - 1]['text']
            check(text[e['start']:e['end']] == e['quote'], 'question evidence slice: ' + q['id'])
    check(bank == build_questions(script, corpora), 'bank differs from deterministic derivation')
    return dict(kind='offline-memory-corpus-validation', valid=not errors, errors=errors,
                questions=len(questions), records=len(rows), model_calls=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--script', type=Path, default=HERE / 'quality.script.json')
    parser.add_argument('--corpus-dir', type=Path, required=True)
    parser.add_argument('--questions', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    corpora = {v: read_json(args.corpus_dir / f'quality.{v}.json') for v in ('original', 'revised')}
    bank = read_json(args.questions or args.corpus_dir / 'quality.questions.json')
    result = validate(load_script(args.script), corpora, bank)
    write_json(args.output, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result['valid']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
