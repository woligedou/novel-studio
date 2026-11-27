"""六阶向 Bot 的交付回执：绑定本次产物，正文和审阅不再只剩编号。"""
from ..errors import ApiError
from ..util import sha256_text
from . import creation_context, graph, prompts, store, workflows

VERSION = 'writing-handoff-v1'


def preflight_writing(conn, pid, cid, providers):
    """只读预检本次接续路径；有效前稿不重跑，也不要求无关岗位配置。"""
    creation_context.require_chapter_turn(conn, pid, cid)
    row = store.workflow_row(conn, cid)
    graph_value = store.loads(row['graph'], {}) if row else graph.default_graph()
    settings = store.loads(row['settings'], {}) if row else graph.default_settings()
    artifacts = store.latest_artifacts_for(conn, cid)
    if row and not workflows.fingerprint_matches(conn, pid, cid, row['input_fingerprint']):
        # 启动时 Engine 会真正标过期；此处仅计算，不能让 Bot 的观察快照被预检改写。
        artifacts = [dict(item, stale=True) for item in artifacts]
    selection = workflows.automatic_start(conn, cid, graph_value, artifacts)
    if selection['complete']:
        raise ApiError('AUTO_ALREADY_COMPLETE', '当前章已有最新有效定稿，请先审阅；未重复调用六阶。', status=409)
    if selection['blocked']:
        raise ApiError('AUTO_AUTHOR_DECISION_REQUIRED', selection['reason'], status=409)
    missing, minimum = [], 0
    for role in selection['plan']:
        try:
            minimum += 1 if providers.resolve(role)['mode']=='demo' else 2
        except ApiError as exc:
            missing.append({'role': role, 'code': exc.code})
    if missing:
        names = '、'.join(prompts.NODE_TITLES[item['role']] for item in missing)
        raise ApiError('BOT_ROUTES_MISSING', f'本次接续缺少可用模型路由：{names}。未启动六阶子任务。',
                       status=409, details={'missing_roles': missing})
    return min(int(settings.get('max_calls') or 8),minimum)


def _reference(item):
    return {key: item[key] for key in ('id', 'node_id', 'revision', 'parent_ids', 'stale')} | {
        'content_hash': sha256_text(item['content']),
    }


def writing_result(conn, pid, child):
    cid = child['chapter_id']
    artifacts = store.artifacts_for(conn, cid)
    produced = [a for a in artifacts if a['run_id'] == child['id']]
    final = next((a for a in reversed(produced) if a['node_id'] == 'final'), None)
    draft = next((a for a in reversed(produced) if a['node_id'] in graph.AUTHORITY_NODES), None)
    source = final or draft
    parents = set(source['parent_ids']) if source else set()
    reports = [a for a in artifacts if a['node_id'] in {'actor', 'judge'} and
               (a['id'] in parents or a['run_id'] == child['id'])]
    status = 'ready' if final and child['status'] == 'completed' else 'partial' if produced else 'missing'
    reason = '' if status == 'ready' else child.get('error') or '本次任务尚未形成可交付定稿。'
    result = {
        'chapter_id': cid, 'run_id': child['id'], 'child_status': child['status'],
        'artifact_id': final['id'] if final else '',
        'content': final['content'] if final else '',
        'partial_draft': {'source': _reference(draft), 'content': draft['content']} if draft and not final else None,
        'source_artifacts': [_reference(a) for a in produced],
        'review_reports': [{'source': _reference(a), 'report': a['review']} for a in reports],
        'completion_checks': final['review'] if final else None,
        'input_fingerprint': child['baseline'], 'calls': len(store.loads(child['calls'], [])),
        'stopped_at': child.get('current_node') or '',
        'stop_code': (child.get('error') or '').partition(':')[0],
        'consultations': [call['consultation'] for call in store.loads(child['calls'], []) if call.get('consultation')],
        'handoff': {'version': VERSION, 'status': status, 'reason': reason},
        'summary': '六阶交付正文候选，尚未由作者签收。' if status == 'ready' else '六阶尚未形成定稿；本次已有稿件和停点保留。',
    }
    if source:
        current, why = writing_current(conn, pid, result)
        if not current:
            result['handoff'].update(status='stale', reason=why)
            result['summary'] = '本次六阶产物的来源已变化，需要复核，不能当作当前有效交付。'
    return result


def writing_current(conn, pid, result):
    cid = result['chapter_id']
    current_fingerprint = workflows.input_fingerprint(conn, pid, cid)
    if not workflows.fingerprint_matches(conn, pid, cid, result['input_fingerprint']):
        final = store.latest_artifact(conn, cid, 'final')
        adoption = (final.get('review') or {}).get('author_adoption', {}) if final else {}
        chapter = store.chapter_row(conn, pid, cid)
        # 只承认原服务在精确采用事务中留下的来源映射；作者后续任何输入改动仍不能冒充采用。
        if not (final and chapter and result.get('artifact_id') == final['id']
                and result['input_fingerprint'] in {adoption.get('source_input_fingerprint'), adoption.get('source_legacy_input_fingerprint')}
                and adoption.get('adopted_input_fingerprint') == current_fingerprint
                and adoption.get('chapter_revision') == chapter['revision'] and chapter['content'] == final['content']):
            return False, '作品设定、章计划、前文或记忆已变化。'
    for source in result['source_artifacts']:
        current = store.latest_artifact(conn, cid, source['node_id'])
        if not current or current['id'] != source['id'] or current['stale']:
            return False, '本次稿件已经过期或有较新版本。'
        if sha256_text(current['content']) != source['content_hash']:
            return False, '稿件正文与交付时记录不一致。'
    # 约束/拓扑会使稿件过期；不凭任务 completed 状态覆盖这些失效标记。
    return True, ''
