"""总调度观察当前项目；快照不包含供应商凭据，不授予作者确认权限。"""
from ..util import canonical_json, sha256_text
from . import creation_context, graph, store
from .steward import active_memories, project


def fingerprint(conn, pid):
    data = {'project': creation_context.project_hash(conn, pid)}
    for table, fields, order in (
        ('chapters', 'id,number,revision,draft_hash,committed_revision,committed_hash,needs_review', 'number'),
        ('v3_creation_revisions', 'id,status,decision_data', 'id'),
        ('v3_creation_links', 'chapter_id,revision_id,plan_key', 'chapter_id'),
        ('v2_memory_baselines', 'id,active,source_hash', 'id'),
        ('v2_decisions', 'id,chapter_id,artifact_id,choice,reason,issue_index', 'id'),
    ):
        data[table] = [tuple(r) for r in conn.execute(f'SELECT {fields} FROM {table} WHERE project_id=? ORDER BY {order}', (pid,))]
    workflows, stale = _workflow_state(conn, pid)
    data['workflows'] = workflows
    # 过期标记和默认工作流是派生缓存；普通 GET 刷新缓存不能伪装成作者修改。
    data['v2_artifacts'] = [
        (r['id'], r['chapter_id'], r['node_id'], r['revision'], int(bool(r['stale']) or stale.get(r['chapter_id'], False)))
        for r in conn.execute('SELECT id,chapter_id,node_id,revision,stale FROM v2_artifacts WHERE project_id=? ORDER BY id', (pid,))
    ]
    return sha256_text(canonical_json(data))


def chapter_question_sources(conn, pid, cid):
    from .workflows import input_fingerprint
    chapter = store.chapter_row(conn, pid, cid)
    if chapter is None:
        return {}
    def digest(sql, *args):
        return sha256_text(canonical_json([tuple(row) for row in conn.execute(sql, args)]))
    # 章节问题跟随本章实际输入和全书约束；其他章未签收的正文编辑可独立进行。
    workflow = store.workflow_row(conn, cid)
    topology = graph.topology_signature(store.loads(workflow['graph'], {}) if workflow else graph.default_graph())
    settings = store.loads(workflow['settings'], {}) if workflow else graph.default_settings()
    return {
        '作品设定': creation_context.project_hash(conn, pid),
        '本章资料、前文签收或适用记忆': input_fingerprint(conn, pid, cid),
        '规划版本': digest('SELECT id,status,decision_data FROM v3_creation_revisions WHERE project_id=? ORDER BY id', pid),
        '章节目录及签收记录': digest('SELECT id,number,title,committed_revision,committed_hash FROM chapters WHERE project_id=? ORDER BY number', pid),
        '本章稿件': digest('SELECT id,node_id,revision FROM v2_artifacts WHERE project_id=? AND chapter_id=? ORDER BY id', pid, cid),
        '本章工作流': sha256_text(canonical_json([sorted(topology), settings])),
        '本章裁判决定': digest('SELECT id,choice,reason FROM v2_decisions WHERE project_id=? AND chapter_id=? ORDER BY id', pid, cid),
    }


def _workflow_state(conn, pid):
    from .workflows import fingerprint_matches
    values, stale = [], {}
    for chapter in conn.execute('SELECT id FROM chapters WHERE project_id=? ORDER BY id', (pid,)):
        cid = chapter['id']
        row = store.workflow_row(conn, cid)
        graph_value = store.loads(row['graph'], {}) if row else graph.default_graph()
        settings = store.loads(row['settings'], {}) if row else graph.default_settings()
        values.append({'chapter_id': cid, 'settings': settings, 'topology': sorted(graph.topology_signature(graph_value))})
        stale[cid] = bool(row and not fingerprint_matches(conn, pid, cid, row['input_fingerprint']))
    return values, stale


def observe(conn, pid, cid=''):
    p = project(conn, pid)
    plans = []
    for row in conn.execute("SELECT * FROM v3_creation_revisions WHERE project_id=? AND status IN ('approved','proposed') ORDER BY rowid DESC", (pid,)):
        content = store.loads(row['content'], {})
        valid, why = creation_context.valid(conn, row)
        plans.append({key: row[key] for key in ('id', 'kind', 'parent_id', 'target_key', 'revision', 'status', 'reason')} | {
            'valid': valid, 'invalid_reason': why, 'decision': store.loads(row['decision_data'], {}),
            'summary': (content.get('summary') or content.get('reply') or '')[:1200],
            'items': {key: [{'key': x['key'], 'title': x['title']} for x in content.get(key, [])] for key in ('options', 'arcs', 'sections', 'chapters') if key in content},
        })
    chapters = [dict(r) for r in conn.execute('SELECT id,number,title,revision,committed_revision,needs_review FROM chapters WHERE project_id=? ORDER BY number', (pid,))]
    workflow_heads = []
    _, stale = _workflow_state(conn, pid)
    for chapter in chapters:
        latest = store.latest_artifacts_for(conn, chapter['id'])
        if latest:
            workflow_heads.append({'chapter_id': chapter['id'], 'artifacts': [
                {k: a[k] for k in ('id', 'node_id', 'revision')} | {'stale': a['stale'] or stale.get(chapter['id'], False)} for a in latest]})
    history = [dict(r) for r in conn.execute('SELECT instruction,reply,status FROM v3_bot_tasks WHERE project_id=? ORDER BY rowid DESC LIMIT 6', (pid,))]
    return {
        'author_settings': p, 'selected_chapter_id': cid, 'plans': plans, 'chapters': chapters,
        'draft_progress': workflow_heads,
        'memories': [{k: m[k] for k in ('id', 'kind', 'chapter_id', 'chapter_number', 'valid')} | {'status': 'adopted'}
                     for m in active_memories(conn, pid)],
        'recent_conversation': list(reversed(history)),
        'history_window': '最近六轮；更早记录仍保留，不代表已完整装配。',
    }


def memory_guidance(conn, pid, audit):
    """宿主按实际资料选起点；这是导航建议，不代替批准、签收或生成。"""
    state=observe(conn,pid)
    p=state['author_settings']
    plans=[r for r in state['plans'] if r['status']=='approved' and r['valid']]
    chapters=state['chapters']
    review=next((c for c in chapters if c['needs_review']),None)
    pending=next((c for c in chapters if c['committed_revision'] is None),None)
    if len(p['premise'].strip())<20 or len(p['world'].strip())<20:
        start={'kind':'settings','label':'先补基础资料','view':'plan','reason':'故事前提或世界资料不足20字，请补充主角目标、冲突和世界边界。'}
    elif not p['characters']:
        start={'kind':'characters','label':'先建立人物','view':'plan','reason':'作品还没有人物资料，请先补主角与关键人物。'}
    elif not all(any(r['kind']==kind for r in plans) for kind in ('direction','book')):
        start={'kind':'direction','label':'从方向确认开始','view':'creation','reason':'还没有有效的已确认方向和全书规划，请先查看或形成方案并确认。'}
    elif review:
        start={'kind':'review','label':f"从第{review['number']}章复核开始",'view':'write','chapter_id':review['id'],'reason':'早章变化影响后续内容，先复核这个断点。'}
    elif not any(c['committed_revision'] is not None for c in chapters):
        start={'kind':'first_chapter','label':'从第1章骨架稿开始','view':'canvas','reason':'已有规划但还没有签收正文，请先完成章纲交接，再开始骨架稿。',
               'chapter_id':chapters[0]['id'] if chapters else ''}
    else:
        number=pending['number'] if pending else max((c['number'] for c in chapters),default=0)+1
        start={'kind':'next_chapter','label':f'从第{number}章继续','view':'canvas','chapter_id':pending['id'] if pending else '',
               'reason':'继续下一未签收章；尚未建章时先在工作面板新建章节。'}
    missing=audit.get('missing',[])
    descriptions=[]
    if 'characters' in missing:
        count=len(audit.get('unread_characters',[]))
        descriptions.append(f'还有{count}个人物/记忆条目没读完。' if count else '人物资料或记忆尚未完整核对。')
    if not p['characters']:
        descriptions.append('作品还没有人物资料。')
    if 'history' in missing:
        descriptions.append('历史依据尚未完成查询。')
    if 'rules' in missing or any(m.startswith('rule:') for m in missing):
        descriptions.append('适用的写作规则尚未完整阅读。')
    if not descriptions:
        descriptions.append('这次资料读取未能完成，请选择起点或明确授权继续。')
    return {'start':start,'explanation':' '.join(descriptions),'audit':audit,
            'questions':[{'id':'memory_guidance','question':'接下来从哪里开始？',
                'options':[{'id':'recommended','label':'按推荐开始','description':start['label']+'：'+start['reason']},
                           {'id':'override','label':'仍然继续（作者授权）','description':'仅本次任务越过未完成的记忆必查，仍检查来源与其他安全边界；后续任务需重新审查。'}],
                'recommended_option_id':'recommended','recommendation_reason':start['reason'],'allow_custom':True}]}
