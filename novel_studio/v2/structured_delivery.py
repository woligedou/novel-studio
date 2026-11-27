"""按作品和动作灰度，读历史稿件无需启用对应协议。"""
import os

from . import store


def writing_tool(node):
    from .creation_contract import field_schema
    attribution = {k:k for k in ('anchor', 'speaker', 'channel', 'status')}
    fields = {
        'scene': {'content':'完整正文', 'dialogue_notes': [{k:k for k in ('id','anchor','speaker','addressee','intent','subtext','knowledge_boundary')}]},
        'voice': {'content':'完整正文', 'dialogue_updates':[attribution]},
        'final': {'content':'完整正文','checks':[{k:k for k in ('item','status','note','evidence')}],
                  'decision_coverage':[{'decision_id':'作者决定编号','evidence':'正文原句'}], 'dialogue_updates':[attribution]},
        'actor': {'summary':'审阅意见','issues':[{k:k for k in ('character','location','evidence','problem','suggestion')}]},
        'judge': {'summary':'裁判意见','issues':[{**{k:k for k in ('location','evidence','problem','severity')},
                  'options':[{k:k for k in ('id','label','change','impact')}]}]},
    }
    if node not in fields:
        return None
    schema = field_schema(fields[node])
    if node=='scene':
        schema['properties']['knowledge_changes']=field_schema([{
            k:k for k in ('holder','channel','attitude','proposition','acquisition','dependent_action')}])
        schema['properties']['knowledge_changes']['items']['properties']['story_order_basis']={'type':'string'}
    if node in {'voice','final'}:
        updates = schema['properties']['dialogue_updates']['items']
        updates['properties']['id'] = {'type':'string','description':'原稿已有的对白编号，新增对白时省略'}
    if node == 'judge':
        schema['properties']['issues']['items']['required'].remove('options')
    return {'name': 'submit_' + node, 'description':'提交本岗位交付，字段内容按岗位合同填写。','parameters':schema}


def enabled(db, pid, action):
    if not pid:
        return False
    if action == 'bot_direction' and pid in os.getenv('NOVEL_DIRECTION_TOOL_PROJECTS', '').split(','):
        return True
    config = store.loads(db.meta_get('v04_structured_delivery') or '{}', {})
    return action in config.get(pid, config.get('*', []))
