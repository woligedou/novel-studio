"""全书草案、作者许可与当节可用资料。完整设计永不作为写作提示词。"""
from ..errors import validation
from ..util import new_id, request_hash, canonical_json
from .plot_store import string, stop

STEPS = ('意图与阅读回报','开篇和结局状态','转','承','起','天平与伏笔','逐条确认假设')


def rows(x, label, low=0, high=1000):
    if not isinstance(x,list) or not low <= len(x) <= high or any(not isinstance(r,dict) for r in x):
        raise validation(f'{label}应为 {low} 至 {high} 条记录。')
    return x


def fields(obj, keys):
    return {k:string(obj.get(k),k) for k in keys.split()}


def check_draft(draft):
    """未锁定的规划允许留空，但要能在拟稿中断后重新打开。"""
    if not isinstance(draft,dict) or len(canonical_json(draft))>300000:
        raise validation('规划草案格式或长度无效。')
    if (not isinstance(draft.get('answers'),list) or len(draft['answers'])!=7
            or any(not isinstance(a,str) for a in draft['answers']) or not isinstance(draft.get('start'),str)
            or not isinstance(draft.get('targets'),list) or not draft['targets']
            or any(not isinstance(t,dict) or any(not isinstance(t.get(k),str) for k in ('goal','constraints')) for t in draft['targets'])):
        raise validation('规划草案须含七项规划文字、起点和分节目标。')


def validate(plan):
    if not isinstance(plan,dict):
        raise validation('缺少规划。')
    answers = plan.get('answers')
    if not isinstance(answers,list) or len(answers)!=len(STEPS):
        raise validation('请依次确认七项规划。')
    answers = [string(a,k) for a,k in zip(answers,STEPS)]
    start = string(plan.get('start'),'批准的公开起点')
    cast = [fields(x,'id name') for x in rows(plan.get('cast',[]),'人物')]
    ids = {x['id'] for x in cast}
    if len(ids)!=len(cast):
        raise validation('人物编号重复。')
    targets=[]
    for i,r in enumerate(rows(plan.get('targets'),'后续节点',1),1):
        t=fields(r,'goal constraints')
        t.update(id=f'N{i}',arc=string(r.get('arc','主线'),'所属纲'),disclosures=[],branches=[],effects=[])
        for g in rows(r.get('disclosures',[]),'披露许可'):
            if type(g.get('scene')) is not int or g['scene']<1 or type(g.get('time')) is not int or g.get('audience') not in ['reader',*ids]:
                raise validation('披露须指定场次、故事时间和已登记受众。')
            t['disclosures'].append(dict(fields(g,'audience text'),scene=g['scene'],time=g['time']))
        for branch in rows(r.get('branches',[]),'支线'):
            t['branches'].append(fields(branch,'choice handoff pending'))
        for effect in rows(r.get('effects',[]),'得失'):
            x=fields(effect,'trade person effect change')
            if x['person'] not in ids or effect.get('weight') not in (None,'轻','重','拿不回来'):
                raise validation('得失须引用登记人物；重量只能留空、轻、重、拿不回来。')
            t['effects'].append(dict(x,weight=effect.get('weight')))
        if len({(x['trade'],x['person'],x['effect']) for x in t['effects']})!=len(t['effects']):
            raise validation('同一人物的同笔效果不得重复登记。')
        targets.append(t)
    clues=[]
    for item in rows(plan.get('clues',[]),'伏笔'):
        x=fields(item,'truth reader')
        people=item.get('people')
        if not isinstance(people,dict) or set(people)!=ids:
            raise validation('伏笔须逐人说明揭晓节点或永不获知。')
        for place in [x['reader'],*people.values()]:
            if not isinstance(place,str) or (place not in [t['id'] for t in targets] and not (place.startswith('书外:') and place[3:].strip()) and place!='永不获知'):
                raise validation('未知揭晓位置，请填节点、书外:位置或永不获知。')
        if x['reader']=='永不获知':
            raise validation('请指定读者揭晓位置。')
        clues.append(dict(x,people=people))
    out=dict(answers=answers,start=start,cast=cast,targets=targets,clues=clues)
    for i,t in enumerate(targets):
        # 私密答案不能借公开字段、同名角色或更早场次透传。
        public = canonical_json([cast,start,{k:v for k,v in t.items() if k!='disclosures'}])
        for x in clues:
            if x['truth'] in public:
                raise validation('公开起点或目标包含私密真相；请改用场次许可。')
            for g in t['disclosures']:
                if x['truth'] in g['text']:
                    reveal=x['reader'] if g['audience']=='reader' else x['people'][g['audience']]
                    if reveal not in [v['id'] for v in targets[:i+1]]:
                        raise validation('披露早于获准的揭晓节点。')
    return out


def begin(s,index):
    for key in ('replace','replaces','frozen','partial_bridge','issues','post','receipt'):
        s.pop(key,None)
    plan=s['plan']
    target=plan['targets'][index]
    source=request_hash([plan,s['base'],index,s.get('bridge')])
    s.update(id=new_id('plot'),interval=f'N{index}→N{index+1}',index=index,source=source,
             target=target,start=s.get('bridge') or plan['start'],cast=plan['cast'],permit=new_id('permit'),
             phase='ready',stage='routes',candidate=None,route_id=None,scenes=[],drafts=[],routes=[],
             options=[],used=0,limit=0,repairs={},reviews=[],error='',notes=[],choices=[],rework=[],
             manifest=None,attempt=None,check_pass=0,question=None)


def options(body):
    limit=body.get('limit',0)
    if limit is not None and (type(limit) is not int or limit<1 or limit>1000000):
        raise validation('请明确本次调用上限，或明确选择不限次数。')
    if limit is None and body.get('unlimited') is not True:
        raise validation('不限次数需要明确授权。')
    return limit


def chief_request(s):
    from . import plot_context as ctx
    from .host_projection import prompt_from_projection
    draft=s['proposal']
    packet=ctx.project(s,'planner',dict(goal=draft['answers'][0],established_state=draft.get('start'),
        hard_constraint=draft.get('answers')[1:],route_requirement=list(STEPS)))
    system,text=prompt_from_projection(packet)
    return 'chief',packet,system+'\n你是创作主编。只能拟稿，由作者逐项决定，不代替作者锁定。',text+(
        '\n依次从意图、开篇与结局、转、承、起、得失与伏笔、待作者核对假设形成七项草案。'
        '七项是讨论维度，不是七节；起承转合也不是四节。start 是已成立的 N0，不得再作为第一个目标。'
        'targets 每项对应一个需要单独创作、送签的后续区间，必须推进到新的结果。遵守明确的区间数；'
        '若只要一个节点或单章单场，targets 仅一项，包含该段完整终点与全部必要条件，不分拆或丢掉结局。'
        '节点只给结果和必要条件，实际走法、对白与动作留给区间设计，不要求作者逐项补写创作细节。'
        '未定方向标明建议。公开起点与各节公开结果不得含幕后真相。'
        '只返回 JSON：{"answers":["意图","开篇结局","转","承","起","天平伏笔","待核对假设"],'
        '"start":"起点","targets":[{"arc":"纲名","goal":"本节结果","constraints":"条件"}]}。')


def chief_result(s,obj):
    if not isinstance(obj,dict):
        raise validation('主编应返回规划对象。')
    # 只接受草案字段，模型不能自行授予伏笔、演员或付费许可。
    draft=validate(dict(answers=obj.get('answers'),start=obj.get('start'),targets=[fields(t,'arc goal constraints') for t in rows(obj.get('targets'),'主编节点',1)]))
    s.update(phase='off',stage='proposed',proposal=draft,proposal_hash=request_hash(draft),preview_hash=s['base']['hash'])
