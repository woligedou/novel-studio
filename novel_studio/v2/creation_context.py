"""创作工作区的依赖合同；未来计划只进入写作上下文，不进入事实记忆。"""
from __future__ import annotations

from ..errors import ApiError, not_found, validation
from ..util import canonical_json, sha256_text
from . import store
from .steward import project, memory_context, active_memories


def project_hash(conn, pid):
    p = project(conn, pid)
    return sha256_text(canonical_json({k: p[k] for k in ('title', 'genre', 'premise', 'world', 'outline', 'characters')}))


def revision(conn, pid, rid):
    row = conn.execute('SELECT * FROM v3_creation_revisions WHERE project_id=? AND id=?', (pid, rid)).fetchone()
    if row is None:
        raise not_found('CREATION_REVISION_NOT_FOUND', '创作版本不存在或不属于此作品。')
    return row


def head(conn, pid, scope):
    row = conn.execute("SELECT id FROM v3_creation_revisions WHERE project_id=? AND scope_key=? AND status='approved'", (pid, scope)).fetchone()
    return row['id'] if row else ''


def committed(conn, pid, before=None):
    return [dict(r) for r in conn.execute(
        'SELECT c.id,c.number,c.committed_revision AS revision,v.content_hash FROM chapters c '
        'JOIN chapter_versions v ON v.chapter_id=c.id AND v.revision=c.committed_revision '
        'WHERE c.project_id=? AND (? IS NULL OR c.number<?) ORDER BY c.number', (pid, before, before))]


def memory_ids(conn, pid, before):
    return [{'id': m['id'], 'valid': m['valid']} for m in active_memories(conn, pid, before=before)]


def valid(conn, row, seen=None):
    from .agent_memory import source_valid
    if not source_valid(conn, row['id']):
        return False, '本次使用的记忆规则或来源已变化，请重新核对方案。'
    if row['status'] in {'rejected', 'superseded'}:
        return False, '此版本已被拒绝或替代。'
    if row['status'] == 'proposed' and head(conn, row['project_id'], row['scope_key']) != row['base_head']:
        return False, '此候选之后已有另一版本获确认，请按当前决定重新提交。'
    seen = set() if seen is None else set(seen)
    if row['id'] in seen:
        return False, '规划依赖出现循环。'
    seen.add(row['id'])
    # 全书蓝图包含未来章节；依照该蓝图完成正文是进度，不能反过来使蓝图过期。
    # 仅放行有已批准规划谱系的新增签收，原先已用的前文改稿仍严格失效。
    anchor = row['parent_id'] if row['kind'] == 'arc' else row['id'] if row['kind'] in {'direction', 'book'} else None
    return dependencies_valid(conn, row['project_id'], row['project_hash'], store.loads(row['dependencies'], {}), seen, progress_anchor=anchor)


def _planned_progress(conn, pid, anchor, previous, current):
    if not anchor:
        return set()
    known = {item['id'] for item in previous}
    added = set()
    for chapter in current:
        if chapter['id'] in known:
            continue
        link = conn.execute('SELECT revision_id FROM v3_creation_links WHERE project_id=? AND chapter_id=?', (pid, chapter['id'])).fetchone()
        rid, visited = link['revision_id'] if link else '', set()
        while rid and rid not in visited:
            visited.add(rid)
            plan = conn.execute('SELECT id,parent_id,status FROM v3_creation_revisions WHERE project_id=? AND id=?', (pid, rid)).fetchone()
            if plan is None or plan['status'] != 'approved':
                break
            if plan['id'] == anchor:
                added.add(chapter['id'])
                break
            rid = plan['parent_id']
    return added


def dependencies_valid(conn, pid, digest, deps, seen=None, *, progress_anchor=None):
    if project_hash(conn, pid) != digest:
        return False, '作品设定已变化，请按新设定重新提交方案。'
    for rid in deps.get('plans', []):
        try:
            parent = revision(conn, pid, rid)
            ok, why = valid(conn, parent, seen)
        except ApiError:
            return False, '上层规划已不存在。'
        if parent['status'] != 'approved' or not ok:
            return False, '上层规划已更换或过期。' + (why if not ok else '')
    current = committed(conn, pid, deps.get('before')) if 'committed' in deps else []
    progress = _planned_progress(conn, pid, progress_anchor, deps.get('committed', []), current)
    if 'committed' in deps and [item for item in current if item['id'] not in progress] != deps['committed']:
        return False, '此前签收正文已变化，请重新规划或复查。'
    if 'memory' in deps:
        known_memory = {item['id'] for item in deps['memory']}
        current_memory = [{'id': m['id'], 'valid': m['valid']} for m in active_memories(conn, pid, before=deps.get('before'))
                          if m['id'] in known_memory or m['chapter_id'] not in progress]
        if current_memory != deps['memory']:
            return False, '本次使用的确认记忆已变化，请重新核对方案。'
    if deps.get('artifact'):
        a = deps['artifact']
        from .workflows import input_fingerprint
        latest = store.latest_artifact(conn, a['chapter_id'], 'final')
        if not latest or latest['id'] != a['id'] or latest['stale'] or sha256_text(latest['content']) != a['hash']:
            return False, '受审定稿已被替换或过期，需复查新版本。'
        if input_fingerprint(conn, pid, a['chapter_id']) != a['baseline']:
            return False, '受审定稿的输入已改变。'
    return True, ''


def require_valid(conn, row, approved=True):
    ok, why = valid(conn, row)
    if not ok:
        raise ApiError('CREATION_STALE', why, status=409)
    if approved and row['status'] != 'approved':
        raise validation('请先确认此版本，再展开下一级。')


def payload(conn, row):
    result = dict(row)
    for key in ('content', 'dependencies', 'decision_data'):
        result[key] = store.loads(row[key], {})
    result['valid'], result['invalid_reason'] = valid(conn, row)
    return result


def all_sections(conn, pid, book):
    """严格按全书顺序装配全部节；缺纲不能跳过直奔局部章节。"""
    require_valid(conn, book)
    sections, plans = [], [book['id']]
    for arc in store.loads(book['content'], {})['arcs']:
        rid = head(conn, pid, f"arc:{book['id']}:{arc['key']}")
        if not rid:
            raise validation(f"请先完成并确认全书所有纲节，尚缺：{arc['title']}。")
        row = revision(conn, pid, rid)
        require_valid(conn, row)
        plans.append(rid)
        for section in store.loads(row['content'], {})['sections']:
            sections.append({'arc_id': rid, 'arc_key': arc['key'], **section})
    return sections, plans


def require_section_turn(conn, pid, arc, key):
    book = revision(conn, pid, arc['parent_id'])
    sections, plans = all_sections(conn, pid, book)
    index = next((i for i, s in enumerate(sections) if s['arc_id'] == arc['id'] and s['key'] == key), -1)
    if index < 0:
        raise validation('指定节不在此版本的纲内。')
    for prior in sections[:index]:
        rid = head(conn, pid, f"chapters:{prior['arc_id']}:{prior['key']}")
        if not rid:
            raise validation(f"请先完成前节《{prior['title']}》的章纲与正文。")
        row = revision(conn, pid, rid)
        require_valid(conn, row)
        items = store.loads(row['content'], {})['chapters']
        links = conn.execute('SELECT c.* FROM v3_creation_links l JOIN chapters c ON c.id=l.chapter_id WHERE l.revision_id=?', (rid,)).fetchall()
        if len(links) != len(items) or any(c['committed_revision'] is None or c['needs_review'] or c['revision'] != c['committed_revision'] for c in links):
            raise validation(f"前节《{prior['title']}》尚未全部签收当前正文，不能把未来计划当作续写事实。")
        plans.append(rid)
    return sections[index], plans


def disclosed(conn, pid, before):
    from .. import repo
    # 公开读者也必须在第一个待复核签收章停下；遗漏数量不能提示不可见尾部。
    rows, _ = repo.committed_sources(conn, pid, before, metadata_only=True)
    return {'recent_chapters': [{'number':r['number'],'content':repo.get_version_row(conn,r['chapter_id'],r['committed_revision'])['content']}
                                for r in rows[-6:]], 'omitted_earlier_chapters': max(0,len(rows)-6)}


def chapter_link(conn, pid, cid, strict=False):
    link = conn.execute('SELECT * FROM v3_creation_links WHERE project_id=? AND chapter_id=?', (pid, cid)).fetchone()
    if not link:
        return None
    row = revision(conn, pid, link['revision_id'])
    ok, why = valid(conn, row)
    ok = ok and row['status'] == 'approved'
    if strict and not ok:
        raise ApiError('CREATION_STALE', why or '章纲版本尚未确认。', status=409)
    return {'revision_id': row['id'], 'plan_key': link['plan_key'], 'valid': ok, 'reason': why}


def chapter_coordinate(conn, pid, cid):
    chapter = store.chapter_row(conn,pid,cid)
    result = {'project_id':pid,'branch':'formal','chapter_id':cid,'chapter_number':chapter['number'],
              'path':None,'plan_revision':None}
    link = conn.execute('SELECT * FROM v3_creation_links WHERE project_id=? AND chapter_id=?',(pid,cid)).fetchone()
    if not link:
        return result
    row = revision(conn,pid,link['revision_id'])
    arc = revision(conn,pid,row['parent_id'])
    book = revision(conn,pid,arc['parent_id'])
    lineage = [book,arc,row]
    if any(plan['status']!='approved' for plan in lineage):
        return result
    ordinals = []
    for plan, kind, key in zip(lineage,('arcs','sections','chapters'),(arc['target_key'],row['target_key'],link['plan_key'])):
        positions=[i for i,item in enumerate(store.loads(plan['content'],{})[kind],1) if item['key']==key]
        if len(positions)!=1:
            return result
        ordinals.append(positions[0])
    b = conn.execute('SELECT rowid FROM projects WHERE id=?',(pid,)).fetchone()[0]
    return dict(result,path='B{}-G{}-S{}-C{}'.format(b,*ordinals),plan_revision=row['id'],
                lineage=[plan['id'] for plan in lineage])


def chapter_context(conn, pid, cid):
    from .agent_memory import plan_text
    link = chapter_link(conn, pid, cid, strict=True)
    if not link:
        return ''
    row = revision(conn, pid, link['revision_id'])
    arc = revision(conn, pid, row['parent_id'])
    book = revision(conn, pid, arc['parent_id'])
    # 书纲采用的是最终结构字段，专项岗的候选/追问只是工作底稿，仍完整保留在版本历史。
    # 不能把未采用备选一并冠以“作者确认”传给正文和审阅，反复制造假冲突。
    book_data = store.loads(plan_text(book), {})
    arc_data = next(x for x in book_data['arcs'] if x['key'] == arc['target_key'])
    section = next(x for x in store.loads(arc['content'], {})['sections'] if x['key'] == row['target_key'])
    return '【作者确认的全书/纲/节定位｜未来计划不是既成事实，秘密不等于角色知情】\n' + canonical_json({
        'book': book_data, 'arc': arc_data, 'section': section,'coordinate':chapter_coordinate(conn,pid,cid),
        'chapter_plan_revision': row['id'], 'chapter_key': link['plan_key'],
    })


def require_chapter_turn(conn, pid, cid):
    from .plot_store import require_legacy
    require_legacy(conn, pid)
    link = chapter_link(conn, pid, cid, strict=True)
    if not link:
        return
    row = revision(conn, pid, link['revision_id'])
    require_section_turn(conn, pid, revision(conn, pid, row['parent_id']), row['target_key'])
    entries = store.loads(row['content'], {})['chapters']
    for item in entries:
        if item['key'] == link['plan_key']:
            break
        chapter = conn.execute('SELECT c.* FROM chapters c JOIN v3_creation_links l ON l.chapter_id=c.id WHERE l.revision_id=? AND l.plan_key=?', (row['id'], item['key'])).fetchone()
        if not chapter or chapter['committed_revision'] is None or chapter['revision'] != chapter['committed_revision'] or chapter['needs_review']:
            raise validation(f"请先签收前章《{item['title']}》的当前正文，再开始此章。")


def planning_context(conn, pid, deps):
    from .agent_memory import plan_text
    plans = []
    for rid in deps.get('plans', []):
        row = revision(conn, pid, rid)
        plan = payload(conn, row)
        # 工作底稿可在历史中追溯，但不能借“作者已确认”传入下一级规划。
        plan['content'] = store.loads(plan_text(row), {})
        plans.append(plan)
    from .story_sandbox import adopted
    references = adopted(conn, pid)
    return {'author_settings': project(conn, pid),
            **({'author_adopted_scenario_proposals': references} if references else {}),
            'approved_plans': plans,
            'disclosed_prose': disclosed(conn, pid, deps.get('before', 10**9)),
            'confirmed_memory': memory_context(conn, pid, deps.get('before', 10**9),summary_characters=True)}
