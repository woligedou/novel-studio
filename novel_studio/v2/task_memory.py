"""S4 首次请求材料。只从任务时点视图挑选，不产生工具事件或必查覆盖。"""
from collections import Counter, defaultdict
import json

from .. import repo
from ..errors import ApiError
from ..util import canonical_json, sha256_text
from . import context_budget, prompts, structured_memory

PACKET_BYTES = 6000
LABEL = '\n【章前记忆导航｜不是已读回执】\n'


def _focus(view, text):
    if view.holder is not None:
        return [], []
    entities = {eid for eid in view.names if eid in text}
    entities.update(next(iter(ids)) for name, ids in view.by_name.items() if len(ids) == 1 and name in text)
    _, terms = context_budget.relevant_terms(text)
    threads = set()
    for row in view.by_kind['thread']:
        p = row['payload']
        triggers = p.get('triggers')
        if (p['thread_id'] in text or row['evidence'] in text or
                any(term in row['evidence'] for term in terms) or
                isinstance(triggers, list) and any(isinstance(t, str) and t and t in text for t in triggers)):
            threads.add(p['thread_id'])
    return sorted(entities), sorted(threads)


def _recent(conn, pid, chapter, progress):
    valid, _ = repo.committed_sources(conn, pid, chapter, metadata_only=True)
    if progress:
        valid = [r for r in valid if r['chapter_id'] not in progress]
    if not valid:
        return None
    s = valid[-1]
    row = repo.get_version_row(conn, s['chapter_id'], s['committed_revision'])
    end = len(row['content'].rstrip()); start = max(0, end - 160)
    if end:
        return {'kind': 'prose_tail', 'id': f"chapter:{row['chapter_id']}:{row['revision']}",
                'chapter': row['number'], 'range': [start, end], 'excerpt': row['content'][start:end]}


def _groups(view, entities, threads, recent):
    groups = defaultdict(list)
    relevant = {r['id'] for eid in entities for r in view.by_entity[eid]}
    planted = {r['payload']['thread_id'] for r in view.by_kind['thread'] if r['payload']['action'] == 'plant'}
    for r in view.visible():
        kind, p = r['kind'], r['payload']
        if kind == 'thread' and p['thread_id'] in planted:
            key = kind, p['thread_id']
        elif kind == 'cognition' and (view.holder in view.people or r['id'] in relevant):
            key = kind, p['holder'], p['proposition']
        elif kind == 'state_change' and r['id'] in relevant and p['attribute'] != 'aliases':
            key = kind, p['entity_id'], p['attribute']
        elif kind in ('event', 'utterance') and (r['id'] in relevant or recent and recent['chapter'] == r['narrative_chapter']):
            key = kind, r['id']
        else:
            continue
        group = groups[key]
        # 时点视图按叙述位置排序。同场冲突成组保留，预算不足时整组省略。
        if group and (group[-1]['narrative_chapter'], group[-1]['narrative_scene']) != (r['narrative_chapter'], r['narrative_scene']):
            group.clear()
        group.append(r)
    ranked = []
    for key, rows in groups.items():
        kind = key[0]; last = rows[-1]
        priority = {'state_change': 1, 'cognition': 2, 'thread': 4, 'event': 5, 'utterance': 5}[kind]
        if kind in ('event','utterance') and last['id'] not in relevant:
            priority += 1
        if kind == 'thread':
            if not any(r['payload']['status'] in ('open', 'advanced') for r in rows):
                continue
            if key[1] in threads or any(type(d := r['payload'].get('due_chapter')) is int and 0 < d <= view.before[0] for r in rows):
                priority = 0
        items = []
        for r in rows:
            doc = view.document(r)
            if 'evidence' in doc:
                quote = doc.pop('evidence'); doc['excerpt'] = quote[:96] + ('…' if len(quote) > 96 else '')
                doc['names'] = {eid: view.aliases(eid) for eid in (r['payload'].get(k) for k in ('entity_id','holder','location','speaker')) if eid in view.names}
            items.append(doc)
        ranked.append(((priority, -last['narrative_chapter'], -last['narrative_scene'], key), kind, items))
    if recent:
        ranked.append(((3, 0, 0, ()), 'prose_tail', [recent]))
    return sorted(ranked)


def _pack(view, groups, byte_limit, char_limit):
    counts = Counter()
    omitted_ids = []
    for _, kind, rows in groups:
        counts[kind] += len(rows)
    packet = {'version': 'S4.1', 'before': list(view.before), 'items': [], 'omitted': dict(counts),
              'next': ('限知：只用 memory.character_state / memory.read 续查本人认知。' if view.holder is not None else
                       '按 id 用 memory.read 展开；memory.entity / memory.threads 续查。言论不等于事实，unconfirmed 未经作者确认。')}
    def fits():
        raw = canonical_json(packet)
        return len(raw) <= char_limit and len(raw.encode()) <= byte_limit
    if not fits():
        raise ApiError('CONTEXT_TOKEN_BUDGET', '窗口不足以容纳记忆遗漏清单及续查指引；未截断底稿或发起请求。', status=422)
    for _, kind, rows in groups:
        packet['items'].extend(rows)
        counts[kind] -= len(rows)
        packet['omitted'] = {k: n for k,n in counts.items() if n}
        if not fits():
            del packet['items'][-len(rows):]
            counts[kind] += len(rows)
            packet['omitted'][kind] = counts[kind]
            omitted_ids.extend(row['id'] for row in rows[:8-len(omitted_ids)])
    # 余量允许时列具体可读编号；极小窗口仍给准确分类计数，不列不可见行。
    for index in range(len(omitted_ids), 0, -1):
        packet['omitted_ids'] = omitted_ids[:index]
        if fits():
            break
        del packet['omitted_ids']
    return packet


def _packet(conn, pid, view, spec, progress=()):
    recent = _recent(conn, pid, view.before[0], progress) if view.holder is None else None
    groups = _groups(view, spec['entities'], spec['threads'], recent)
    return _pack(view, groups, spec['bytes'], spec['chars'])


def replay(conn, pid, receipt, views, progress=()):
    key = pid, tuple(receipt['before']), receipt['holder']
    # 已批准蓝图的正常实施不倒灌其原始材料；实时调用/真正工具回执不走这个例外。
    cache_key = (*key, frozenset(progress)) if progress else key
    if cache_key not in views:
        views[cache_key] = structured_memory.View(conn, *key, exclude_chapters=progress)
    return _packet(conn, pid, views[cache_key], receipt, progress)


def current(conn, pid, receipt, views, progress=()):
    try:
        packet = replay(conn, pid, receipt, views, progress)
    except ApiError:
        return False
    return sha256_text(canonical_json(packet)) == receipt['hash']


def prepare(memory, system, prompt, tools, focus, *, settings=None, json_input=False):
    """system 已含权限目录，tools 为实际协议声明；保留输出额度，再计量整个可选字段。"""
    if memory.public_records is not None:
        raise ApiError('MEMORY_VIEW_FORBIDDEN', '独立读者不使用结构化装配。', status=403)
    settings = settings or {}
    wrapper = json.dumps(tools, ensure_ascii=False)
    base = json.loads(prompt) if json_input else None
    def render(packet):
        return canonical_json({**base, 'task_memory': packet}) if json_input else prompt + LABEL + canonical_json(packet)
    empty = render({})
    fixed_bytes = len(empty.encode()) - len(prompt.encode()) - 2
    fixed_chars = len(empty) - len(prompt) - 2
    byte_limit = PACKET_BYTES - fixed_bytes
    measure = context_budget.measure(system + wrapper, prompt, settings)
    if measure['configured_context_tokens']:
        byte_limit = min(byte_limit, measure['configured_context_tokens'] - measure['output_reserved_tokens']
                         - measure['input_token_estimate'] - fixed_bytes)
    before = [memory.number, memory.scene_number]
    with memory.db.read() as conn:
        view = structured_memory.View(conn, memory.pid, before, memory.view_holder)
        entities, threads = _focus(view, focus)
        spec = dict(before=before, holder=memory.view_holder, entities=entities, threads=threads,
                    chars=prompts.MAX_PROMPT_CHARACTERS-len(system+wrapper+prompt)-fixed_chars, bytes=byte_limit)
        packet = _packet(conn, memory.pid, view, spec)
    result = render(packet)
    memory.assembly = {**spec, 'hash': sha256_text(canonical_json(packet))}
    return result, context_budget.measure(system + wrapper, result, settings)
