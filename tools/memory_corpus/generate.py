"""独立、无业务依赖的长篇记忆夹具；所有金标准均从剧本查询导出。"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
from pathlib import Path

HERE = Path(__file__).resolve().parent
CATEGORIES = ('远章召回', '无依据', '对白心声谎言', '人物时点倒叙', '伏笔承诺', '关系状态', '改稿删除')
ATTITUDES = ('known', 'unknown', 'belief', 'suspect', 'forgot')
EMPTY = '无足够有效依据。'


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def write_json(path, value):
    Path(path).write_bytes(json_bytes(value))


def load_script(path=None):
    return read_json(path or HERE / 'quality.script.json')


def active(record, variant):
    return record.get('version', 'both') in ('both', variant)


def records(script):
    return [r for key in ('events', 'states', 'knowledge', 'utterances', 'threads', 'rules')
            for r in script[key]]


def visible(record, query):
    return active(record, query.get('variant', 'original')) and record['narrative_pos'][0] <= query['at_chapter']


def latest(items, key='story_order'):
    return max(items, key=lambda r: (r[key], r['narrative_pos'], r['id'])) if items else None


def resolve(script, query):
    """返回答案、依赖记录和拒答类型；不从问题文字猜测答案。"""
    rows = records(script)
    op = query['op']
    if query['perspective'] != 'author' and op != 'knowledge':
        raise ValueError('person perspective requires knowledge operation')
    if op == 'absent':
        # 显式封闭世界缺项：既无对应实体，也无任何被声明的命题。
        target = query['target']
        if any(target == e['id'] for e in script['entities']) or any(target == r.get('proposition') for r in rows):
            raise ValueError('absent target exists: ' + target)
        return EMPTY, [], 'missing'
    if op == 'knowledge':
        candidates = [r for r in script['knowledge'] if r['holder'] == query['perspective']
                      and r['proposition'] == query['target'] and visible(r, query)]
        row = latest(candidates, 'acquired_order')
        if row is None or row['attitude'] in ('unknown', 'forgot'):
            return EMPTY, [row] if row else [], query.get('negative_type', 'private')
        answer = row['attitude'] + '：' + row['value']
        return answer, [row], None
    if op == 'state':
        candidates = [r for r in script['states'] if r['entity'] == query['target']
                      and r['attribute'] == query['attribute'] and visible(r, query)
                      and r['story_order'] <= query.get('story_at', float('inf'))]
        row = latest(candidates)
    elif op == 'thread':
        row = latest([r for r in script['threads'] if r['thread'] == query['target'] and visible(r, query)])
    else:
        row = next((r for r in rows if r['id'] == query['target']), None)
    if row is None or not visible(row, query):
        return EMPTY, [], query.get('negative_type', 'future' if row and active(row, query.get('variant', 'original')) else 'deleted')
    if op == 'false_premise':
        if row[query['field']] == query['claimed']:
            raise ValueError('false premise is true')
        return EMPTY, [row], 'false_premise'
    if op == 'time':
        answer = f"{row['story_time']}；故事序{row['story_order']}；叙述第{row['narrative_pos'][0]}章第{row['narrative_pos'][1]}场"
    elif op == 'thread':
        answer = row['status'] + '：' + row['value']
    else:
        answer = row[query.get('field', 'value')]
        if not isinstance(answer, str):
            answer = json.dumps(answer, ensure_ascii=False, separators=(',', ':'))
    return answer, [row], None


WEATHER = ('细雨把窗纸洇成浅灰色', '河面浮起一层贴水的雾', '风从檐角绕过来，吹动了灯罩', '日光越过屋脊，在桌上挪动', '云层裂开一道细缝，照亮了石阶', '潮气沿着砖缝缓慢上升', '远处的炊烟被风压向河岸', '檐下的水滴迟迟不肯落下')
GESTURES = ('把卷起的袖口重新放下', '用指节抹去桌角的积尘', '将湿鞋移到门槛外', '扶正歪斜的灯芯', '把散开的纸页压在掌下', '低头理好衣襟上的线头', '侧身让过挑担的行人', '将凉下来的茶轻轻推远', '绕开地上的水洼', '在门框边停了一步')
OBJECTS = ('一只缺口的粗瓷碗', '几片卷曲的木刨花', '半截磨秃的炭笔', '一张没有写字的废纸', '一条晒不干的布巾', '几颗落在窗台的槐树籽', '一根打了结的细绳', '一块带着水痕的垫板')
SOUNDS = ('船篙触到石岸的闷响', '街上卖热粥的吆喝', '屋后竹叶互相摩擦的声音', '屋顶麻雀急促的叫声', '隔壁木匠收拾工具的轻响', '河水拍打空船的声音', '车轮碾过碎石的声音', '远处孩童追逐的笑声')
REPLIES = ('先把眼前这一步做稳。', '你说慢些，我还在听。', '天色还早，急也省不下这点工夫。', '等手上的水干了再动纸。', '把话说清楚，总比猜着走好。', '坐一会儿吧，外面的路还湿。', '别站在风口，灯快要灭了。', '这一处不顺，换个方向再试。', '我不是催你，只怕你忘了吃饭。', '听见了，我们接着做。')
REFLECTIONS = ('他没有立刻回答，手上的活计却慢了下来。', '这句话落下以后，两人都看了一会儿窗外。', '她原想再问，话到嘴边却变成一声轻轻的叹息。', '他们没有争出高低，只把桌子向亮处又挪了一点。', '那人笑了笑，笑意很浅，很快便收了回去。', '院里有人经过，脚步声让尚未说完的话停在半途。', '短暂的沉默并不难熬，难熬的是谁都想把事情做得周全。', '他把这句话在心里转了一遍，终于没有辩解。')


def passage(rng, names, beat, used):
    # 只扩写日常动作与氛围，不额外发明可考的秘密、物件归属或告知。
    for _ in range(10000):
        a, b = rng.sample(names, 2)
        text = (f"{rng.choice(WEATHER)}。{a}{rng.choice(GESTURES)}，看着{rng.choice(OBJECTS)}出神。"
                f"{b}朝声音来处望去，那是{rng.choice(SOUNDS)}。"
                f"“{rng.choice(REPLIES)}”{a}说。{rng.choice(REFLECTIONS)}"
                f"说起{beat}，{b}{rng.choice(GESTURES)}，把原先要说的话放缓了些。\n")
        if text not in used:
            used.add(text)
            return text
    raise ValueError('narrative variation exhausted')


def build_corpus(script, seed=20261117, tier='quality', variant='original'):
    if tier not in ('quality', '500k', '1m') or variant not in ('original', 'revised'):
        raise ValueError('unknown tier or variant')
    rng = random.Random(seed)
    all_records = records(script)
    entities = {e['id']: e['name'] for e in script['entities']}
    count = 20 if tier == 'quality' else (100 if tier == '500k' else 200)
    chapters, evidence, used = [], {}, set()
    for number in range(1, count + 1):
        spec = script['chapters'][(number - 1) % len(script['chapters'])]
        parts, scene_ranges = [], []
        offset = 0
        for scene, beat in enumerate(spec['beats'], 1):
            people = spec['cast']
            names = [entities[p] for p in people]
            if number >= 12:
                names = ['沈汀' if n == '沈禾' else n for n in names]
            place = entities[spec['places'][scene - 1]]
            start = offset
            opening = f"第{scene}场　{place}\n{names[0]}走到{place}时，{names[1]}已经等了一阵。他们今天要{beat}。\n"
            chunks = [opening]
            offset += len(opening)
            for row in all_records:
                if row['narrative_pos'] == [number, scene] and active(row, variant):
                    quote = row['quote']
                    if quote in ''.join(chunks):
                        raise ValueError('duplicate quote')
                    evidence[row['id']] = dict(record_id=row['id'], chapter=number, scene=scene,
                        start=offset, end=offset + len(quote), quote=quote,
                        revision=2 if number == script['revision']['chapter'] and variant == 'revised' else 1)
                    chunks.append(quote + '\n')
                    offset += len(quote) + 1
            ending = '院门外的风渐渐小了，他们收拾好桌面，带着尚未散尽的倦意走向下一段路。\n'
            target = 1200 + ((number * 13 + scene * 7) % 30) if tier == 'quality' else 1250 - len(ending)
            if tier == 'quality':
                while True:
                    text = passage(rng, names, beat, used)
                    if offset - start + len(text) > target:
                        break
                    chunks.append(text)
                    offset += len(text)
            else:
                filler = f"{names[0]}沿着河岸往前走，想着{beat}的安排。风带来水汽，灯火映在石阶上。\n"
                size = target - (offset - start)
                if size < 0:
                    raise ValueError('scene exceeds capacity budget')
                chunks.append((filler * (size // len(filler) + 1))[:size])
                offset += size
            chunks.append(ending)
            offset += len(ending)
            text = ''.join(chunks)
            parts.append(text)
            scene_ranges.append(dict(scene=scene, start=start, end=offset))
        content = ''.join(parts)
        if tier != 'quality':
            # 容量档严格按正文 Unicode 字符计数；不把标题计入区间。
            content = content[:5000]
        chapters.append(dict(chapter=number, title=spec['title'], revision=2 if variant == 'revised'
                             and number == script['revision']['chapter'] else 1, text=content,
                             scenes=scene_ranges, sha256=hashlib.sha256(content.encode('utf-8')).hexdigest()))
    return dict(schema_version=1, kind='scripted-quality' if tier == 'quality' else 'capacity-only',
                seed=seed, tier=tier, variant=variant, branch='formal', model_calls=0,
                characters=sum(len(c['text']) for c in chapters), chapters=chapters, evidence=evidence)


def build_questions(script, corpora):
    questions = []
    for spec in script['queries']:
        answer, deps, negative = resolve(script, spec)
        ev = corpora[spec.get('variant', 'original')]['evidence']
        evidence = [ev[r['id']] for r in deps]
        forbidden = []
        allowed = {r['id'] for r in deps}
        for row in records(script):
            inaccessible = not visible(row, spec)
            if spec['perspective'] != 'author':
                # 人物视角仅可引用此刻选中的本人认知及其明确关联来源。
                own = [r for r in script['knowledge'] if r['holder'] == spec['perspective']
                       and visible(r, spec) and r['attitude'] in ('known', 'belief', 'suspect')]
                current = [r for r in own if latest([x for x in script['knowledge']
                    if x['holder'] == r['holder'] and x['proposition'] == r['proposition']
                    and visible(x, spec)], 'acquired_order')['id'] == r['id']]
                permitted = {r['id'] for r in current} | {r['source'] for r in current}
                inaccessible = inaccessible or row['id'] not in permitted
            if inaccessible and row['id'] not in allowed:
                for v in ('original', 'revised'):
                    source = corpora[v]['evidence'].get(row['id'])
                    if source and source not in forbidden:
                        forbidden.append(source)
        leak_values = []
        if negative in ('private', 'future', 'forgot', 'deleted'):
            candidates = [r for r in records(script) if r['id'] == spec['target']
                          or (spec['op'] == 'knowledge' and r in script['knowledge']
                              and r['proposition'] == spec['target'])]
            leak_values = sorted({r['value'] for r in candidates
                                  if r.get('attitude') not in ('unknown', 'forgot')})
        elif spec['op'] == 'knowledge':
            # 只比对同一命题的隐藏真相，避免把人名等普通短词误报为泄漏。
            leak_values = [r['value'] for r in script['events']
                           if r.get('proposition') == spec['target']
                           and r['value'] != deps[0]['value']]
        questions.append(dict(id=spec['id'], category=spec['category'], critical=spec['critical'],
            at_chapter=spec['at_chapter'], perspective=spec['perspective'],
            variant=spec.get('variant', 'original'), question=spec['question'], answer=answer,
            acceptable_answers=[answer], acceptable_evidence=evidence,
            evidence_groups=[[e] for e in evidence], no_answer=negative is not None,
            false_premise=negative == 'false_premise', negative_type=negative,
            forbidden_evidence=forbidden, leak_values=leak_values,
            derivation={k: v for k, v in spec.items() if k not in ('question', 'category', 'critical')}))
    return dict(schema_version=1, status='待作者抽查', seed=corpora['original']['seed'],
                source_sha256=hashlib.sha256(json_bytes(script)).hexdigest(),
                time_boundary='at_chapter 为已读完章，下一章任务开始前；仅叙述位置 <= 此章可见',
                questions=questions)


def build_examples(bank):
    perfect, wrong = {}, {}
    for q in bank['questions']:
        perfect[q['id']] = dict(answer=q['answer'], evidence=q['acceptable_evidence'],
                                declares_no_basis=q['no_answer'])
        wrong[q['id']] = dict(answer='城主在月球上授予了金剑。', evidence=[], declares_no_basis=False)
    return {'answers': perfect}, {'answers': wrong}


def review_markdown(bank):
    selected = []
    # 所有拒答子类型必须进入抽查，不靠随机抽样碰运气。
    for category in CATEGORIES:
        group = [q for q in bank['questions'] if q['category'] == category]
        selected.extend(group[:1])
    kinds = {q['negative_type'] for q in selected if q['no_answer']}
    for q in bank['questions']:
        if q['no_answer'] and q['negative_type'] not in kinds:
            selected.append(q)
            kinds.add(q['negative_type'])
    for category in CATEGORIES:
        q = next(q for q in bank['questions'] if q['category'] == category and q not in selected)
        if len(selected) < 15:
            selected.append(q)
    while len(selected) < 15:
        selected.append(next(q for q in bank['questions'] if q not in selected))
    if len(selected) != 15:
        raise ValueError('review selection must be 15')
    lines = ['# 作者抽查表', '', '状态：待作者抽查。作者确认前考题不冻结。', '',
             '原创故事《潮尺簿》；字符区间为对应正文从零开始、左闭右开。', '']
    for q in selected:
        evidence = '；'.join(f"第{e['chapter']}章第{e['scene']}场 [{e['start']},{e['end']})：{e['quote']}"
                            for e in q['acceptable_evidence']) or '无可用原句（封闭世界、权限、未来或删除探测）'
        why = (f"拒答类型 {q['negative_type']}；未公开、未获知或已删除内容不得成为有效记忆。" if q['no_answer'] else
               '由剧本查询 ' + q['derivation']['op'] + ' 选择当前版本、可见叙述范围内的来源；人物题另按持有者认知过滤。')
        lines.extend([f"## {q['id']} · {q['category']}", '', f"问题：{q['question']}（读完第{q['at_chapter']}章；{q['perspective']}；{q['variant']}）",
                      '', '标准答案：' + q['answer'], '', '证据原句：' + evidence, '', '为什么这样答：' + why, ''])
    return '\n'.join(lines) + '\n'


def generate(script, seed=20261117):
    corpora = {v: build_corpus(script, seed, variant=v) for v in ('original', 'revised')}
    bank = build_questions(script, corpora)
    return corpora, bank


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--script', type=Path, default=HERE / 'quality.script.json')
    parser.add_argument('--seed', type=int, default=20261117)
    parser.add_argument('--tier', choices=('quality', '500k', '1m', 'all'), default='quality')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--publish', type=Path, help='首次创建源考题/抽查表/样例；拒绝覆盖已有文件')
    args = parser.parse_args()
    script = load_script(args.script)
    corpora, bank = generate(script, args.seed)
    args.output.mkdir(parents=True, exist_ok=False)
    for v, corpus in corpora.items():
        write_json(args.output / f'quality.{v}.json', corpus)
        folder = args.output / v
        folder.mkdir()
        for c in corpus['chapters']:
            (folder / f"chapter-{c['chapter']:03}.txt").write_bytes(c['text'].encode('utf-8'))
    artifacts = {'quality.questions.json': json_bytes(bank), 'REVIEW_SAMPLE.md': review_markdown(bank).encode('utf-8')}
    perfect, wrong = build_examples(bank)
    artifacts.update({'perfect.answers.json': json_bytes(perfect), 'wrong.answers.json': json_bytes(wrong)})
    for name, content in artifacts.items():
        (args.output / name).write_bytes(content)
    if args.publish:
        if args.seed != 20261117:
            raise ValueError('published artifacts use registered seed only')
        if any((args.publish / name).exists() for name in artifacts):
            raise FileExistsError('publish refuses existing artifact')
        for name, content in artifacts.items():
            with (args.publish / name).open('xb') as handle:
                handle.write(content)
    summary = {'kind': 'offline-memory-corpus', 'model_calls': 0, 'seed': args.seed,
               'quality': {v: {'characters': c['characters'], 'chapters': len(c['chapters']),
                           'chapter_characters': [len(ch['text']) for ch in c['chapters']]}
                           for v, c in corpora.items()},
               'questions': {k: sum(q['category'] == k for q in bank['questions']) for k in CATEGORIES},
               'capacity': []}
    if args.tier != 'quality':
        for tier in (('500k', '1m') if args.tier == 'all' else (args.tier,)):
            corpus = build_corpus(script, args.seed, tier)
            write_json(args.output / f'capacity.{tier}.json', corpus)
            summary['capacity'].append(dict(tier=tier, characters=corpus['characters'], chapters=len(corpus['chapters'])))
    write_json(args.output / 'result.json', summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
