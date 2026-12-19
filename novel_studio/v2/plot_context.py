"""区间任务唯一的出站入口。从宿主版本重建，不复用旧 Bot、工具或记忆会话。"""
from dataclasses import asdict
import re

from ..util import canonical_json, request_hash
from . import context_budget, graph, prompts, upstream
from .host_projection import (Fact, HostGrant, ProjectionDenied, Scope, project_facts,
                              prompt_from_projection, bot_summary_context)

VERSION = 'plot-interval-v1'


def prose_words(text):
    # 对齐工作台 countWords：字母数字连写算一词，标点和排版空白不计。
    return len(re.findall(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]|[A-Za-z0-9]+',text))


def project(state, role, fields, *, scene=None):
    """fields 由服务端调用方按任务构建。绝不从 HTTP / 模型接收身份或授权。"""
    scene = scene or {}
    scope = Scope(state['pid'], state['source'], state['interval'], state.get('route_id') or '-',
                  state.get('candidate') or '-', scene.get('chapter_id', '-'), scene.get('id', '-'),
                  role, scene.get('story_time', 0), scene.get('order', 0))
    facts = []
    for field, text in fields.items():
        if text in (None, '', [], {}):
            continue
        classification, status = {
            'planner': ('approved_planning', 'approved'),
            'writer': ('approved_task', 'approved'),
            'checker': ('approved_review', 'approved'),
            'bot_summary': ('approved_status', 'approved'),
            'candidate_reader': ('candidate_output', 'candidate'),
            'public_reader': ('signed_public', 'signed_public'),
        }[role]
        if field == 'public_prose':
            classification, status = 'signed_public', 'signed_public'
        if field in ('same_candidate_prior_prose','candidate_prose'):
            status = 'candidate'
            if role == 'checker':
                classification = 'candidate_output'
        if field == 'allowed_disclosure':
            classification = 'approved_disclosure'
        value = text if isinstance(text, str) else canonical_json(text)
        facts.append(Fact(request_hash([field, value, asdict(scope)]), field, value, classification,
                          scope.source_revision, scope, frozenset([role]), frozenset([role]), status))
    grant = HostGrant(state['id'], state['permit'], role, scope, frozenset(f.fact_id for f in facts), True)
    result = project_facts(facts, grant, role=role, scope=scope)
    if len(result.facts) != len(facts):
        raise ProjectionDenied('材料不在本任务白名单中，未发送。')
    return result


def summary(state):
    return bot_summary_context(project(state, 'bot_summary', {'approved_status': state['phase']}))


def reader(state, signed, *, candidate=None):
    fields = {'public_prose': signed}
    if candidate is not None:
        if not candidate or candidate != state.get('candidate'):
            raise ProjectionDenied('候选已失效')
        fields['candidate_prose'] = [c['content'] for c in state['drafts'] if c['candidate'] == candidate]
    return project(state, 'candidate_reader' if candidate else 'public_reader', fields)


def writer(state, scene, node):
    if node not in graph.NODE_IDS or scene['candidate'] != state['candidate']:
        raise ProjectionDenied('写作任务与当前候选不符')
    refs = []
    for prior in state['scenes']:
        if prior['order'] >= scene['order']:
            break
        final = prior['artifacts'].get('final')
        if not final or prior['candidate'] != state['candidate'] or final['handoff'] != 'ready':
            raise ProjectionDenied('同稿前文尚未有效交付')
        if prior['story_time'] <= scene['story_time']:
            refs.append({'id':final['id'], 'text':final['content']})
    permits = [g for g in state['target']['disclosures'] if g['scene'] == scene['order']
               and g['time'] == scene['story_time']]
    # 读者已看到的内容不能自动成为某人的认知；只带有在先获取证据的本场人物事实。
    knowledge=[]
    for prior in state['scenes']:
        if prior['order']>=scene['order'] or prior['story_time']>scene['story_time']:
            continue
        origin=prior['artifacts'].get('final',{})
        for k in (origin.get('review') or {}).get('knowledge_changes',[]):
            knowledge.append({'scene':prior['order'],'source':origin['id'],'fact':k})
    brief={k:scene[k] for k in ('goal','viewpoint','opening','ending') if k in scene}
    fields = {'chapter_goal': brief, 'scene_context': scene['steps'],
              'allowed_disclosure': permits, 'character_knowledge': {'cast':state['cast'],'acquired':knowledge},
              'evidence_constraint': state['target']['constraints'],
              'same_candidate_prior_prose': refs, 'blocked_disclosure': '其余真相均未授权，不得补全。'}
    if state.get('start'):
        fields['scene_context'] = {'current':scene['steps'], 'starting_state':state['start']}
    packet = project(state, 'writer', fields, scene=scene)
    system, text = prompt_from_projection(packet)
    inputs = [scene['artifacts'][n] for n in graph.NODE_IDS if n in scene['artifacts']]
    if any(item['scope'] != packet.receipt for item in inputs):
        raise ProjectionDenied('稿件来源或授权已变')
    extra = [text]
    if scene.get('answers'):
        extra.append('本场经授权的答复：'+canonical_json(scene['answers']))
    if scene.get('correction'):
        extra.append('本场需修订：'+canonical_json(scene['correction']))
    contract, prompt = prompts._stage_handoff(extra, node, inputs, scene.get('decisions', []))
    if node=='skeleton':
        contract+='\n只列影响本场完成的未确定项。未交给本场的后续剧情不是作者漏答，不能替后场要求作者再次裁决；确实影响本场关键取舍的缺项仍交作者。'
    if refs:
        contract+='\nstarting_state 是区间起点，不是本场的重置状态。以本场 opening 和合法同稿前文衔接物件、时点、在场者与所知。'
    if node in ('scene','rhetoric','voice','final'):
        contract+='\n如有作者篇幅要求，按汉字及连续英文数字词计，标点、空格与批注不计。章目标按整章计算，不能逐场重复套用。'
        if node!='scene':
            base=scene['artifacts'][{'rhetoric':'scene','voice':'rhetoric','final':'voice'}[node]]
            contract+=f" 本场当前底稿为 {prose_words(base['content'])} 字。保留有用的细节和停顿，不用说明或重复凑字数。"
    if node in ('action','scene'):
        contract+='\n逐个核实关键动作的距离与高度差、伸手范围、持物、姿势与视线。物件在手够不到的位置时，必须先交代人物改变姿势或物件怎样到了手边，再写接触。补足这种过渡属于本岗职责，不改变既定事件。区分局部与整个人。'
    if node=='action':
        contract+='\n交付单一 JSON 对象，场次说明和动作链全部放进 content。knowledge_plan 是独立数组，不可在末尾散列。只登记角色本场新获得且后续行动确实依赖的信息，不把既有知识、自己的动作结果或“不知道某事”当作新命题。没有时用空数组。'
    if node=='scene':
        contract+='\nknowledge_changes 中 acquisition 和 dependent_action 两项都须从本次 content 各复制一处唯一连续原句，前者体现获得信息，后者体现之后依此行动。不要填写概括，不把事后结果当作事前依据。无新增且影响行动的知识时填 []。对白 anchor 连同完整引号复制。'
        contract+='\n检查从上一动作到下一动作的必要条件是否成立。不要将人物自己刚完成的动作又登记为一条新知，用同一动作的复述充当依赖行为。'
    if node in ('scene','voice'):
        contract+='\n人物刚刚共同经历的事，无需让他们互相解说。数字与物件属性可通过行动起作用，不必把交接材料念给对方。'
    if node=='final':
        contract+='\n若改了含对白的段落或其相邻非空段落，即使只改叙述、台词未动，也须复核受影响的对白并用 dialogue_updates 交回本稿原句与说话人。'
    if node in ('rhetoric','voice','final') and inputs:
        contract+='\n底稿如有知情变化，保留 acquisition、dependent_action、story_order_basis 的非空引文原样且各只出现一次，勿因润色而改变其归属或先后。'
    if node in ('scene','rhetoric','voice','final'):
        contract+='\n把行动链中的心理说明、读者回报和信息边界当作创作依据。读者已能从人物的取舍、措辞或动作看出的意思，不再由旁白复述；未披露的事也不必反复强调其未知。'
    return packet, system + '\n' + contract + '\n只交付本场景。跨章因果不得改变。读者所见不等于人物所知；每条许可仅限所列受众。未签前文只用于本稿连续性。', prompt


def send(route, system, prompt, cancelled):
    # 限定为无工具、单次新会话。答疑、重试都另行投影和计账。
    prompts.require_prompt_budget(system, prompt)
    context_budget.measure(system, prompt)
    return upstream.chat_completion(
        **{k: route[k] for k in ('protocol','model','base_url','api_key','temperature','timeout')},
        system_prompt=system, prompt=prompt, on_progress=lambda _: None, cancelled=cancelled)
