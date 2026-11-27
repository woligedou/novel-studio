"""签收字符坐标上的宿主判定；无数据库、无模型，不把无引号当作事实证明。"""
import re
import heapq

ASSERTION_EXTRACT_VERSION = 'extract-v2-2026-11-18.2'
TRUTH_EXTRACT_VERSION = 'extract-v2-2026-11-18.3'
REFERENCE_EXTRACT_VERSION = 'extract-v2-2026-11-20.1'


PAIRS = {'“':'”', '‘':'’', '「':'」', '『':'』', '"':'"', "'":"'"}
THOUGHT = r'心想|暗道|暗想|心道'
LETTER = r'信中写道|信上写道|信中写着|信上写着|来信写道|信中说|信上说|信中道|信曰'
RETELL = r'转述道|转述|转引|引用|引述'
SPEECH = r'大声说道|高声喊道|当众说|悄声说|低声说|耳语道|回答道|回答|说道|喊道|问道|答道|说|问|喊'
CUE = re.compile(fr'(?P<cue>{THOUGHT}|{LETTER}|{RETELL}|{SPEECH})[：:,，]?[ \t]*$')
LEAD = re.compile(fr'(?P<cue>{THOUGHT}|{LETTER}|{RETELL})[：:,，]?[ \t]*')
STOP = re.compile(r'[。！？!?；;\n]')
ACTION = r'走进|走入|进入|进门|推门|走出|离开|出门|起身|站起|落座|坐下|推开|放下|拿起|收起'
CLAUSE = re.compile(r'[。！？!?；;：:\n”」』]')
NEGATIVE = re.compile(r'回忆|记得|想起|忆起|梦见|仿佛|好像|似乎|据说|听说|提到|声称|如果|假如|以为|并未|没有|不曾|未|不|想要|打算|将要|照片|画像|名单|转述')
# 画像/名单中的名字不是到场证据，但“把画像挂上墙”仍是普通叙事，不能复用在场黑名单。
NONFACT = re.compile(r'没|未|不|并非|绝非|否认|无人|无一|并无|毫无|无从|如果|假如|假设|假定|假使|若|倘|要是|万一|'
                     r'即使|哪怕|除非|一旦|只要|也许|可能|似乎|好像|仿佛|打算|想要|将要|以为|梦见')


def _kind(cue):
    if re.fullmatch(THOUGHT,cue): return 'thought'
    if re.fullmatch(LETTER,cue): return 'letter'
    if re.fullmatch(RETELL,cue): return 'quotation'
    return 'speech'


def _subject(text, cue_start):
    # 只收整条主语，不在“老甲”“忆起甲”等长词尾部截一个有效短名。
    return CLAUSE.split(text[max(0,cue_start-100):cue_start])[-1].strip(' ，,\t')


def regions(text, sidecar=()):
    """sidecar 为 attribution.memory_records 已核验结果；返回有序、不重叠的保护区。"""
    intervals = []

    def add(a,b,kind,subject='',*,speaker=None,uncertain=False,basis='stack',priority=1,public=False):
        if a < b:
            intervals.append((a,b,priority,dict(kind=kind,subject=subject,speaker_id=speaker,
                             uncertain=uncertain,basis=basis,public=public)))

    for r in sidecar:
        reviewed = r.get('speaker_id') is not None
        add(r['start'],r['end'],r['channel'],speaker=r.get('speaker_id'),uncertain=not reviewed,
            basis='sidecar',priority=4 if reviewed or r.get('status')=='ambiguous' else 0)

    stack = []
    for i,ch in enumerate(text):
        if ch not in PAIRS and ch not in PAIRS.values(): continue
        if ch == "'" and i and i+1<len(text) and re.fullmatch('[A-Za-z]',text[i-1]) and re.fullmatch('[A-Za-z]',text[i+1]):
            continue
        if stack and PAIRS[stack[-1][1]] == ch:
            a,_ = stack.pop()
            cue = CUE.search(text[max(0,a-32):a])
            word = cue['cue'] if cue else ''
            subject = _subject(text, max(0,a-32)+cue.start()) if cue else ''
            kind = _kind(word) if not stack else 'quotation'
            add(a,i+1,kind,subject,uncertain=not subject or bool(stack),priority=7 if stack else 5 if kind!='speech' else 1,
                public=word in {'当众说','高声喊道','大声说道'})
        elif ch in PAIRS:
            # 中文连续多段发言可每段重开同一引号，而只在最后一段闭合。
            if stack and ch==stack[-1][1] and re.fullmatch(r'[ \t]*',text[text.rfind('\n',0,i)+1:i]):
                continue
            stack.append((i,ch))
        else:
            # 孤立闭符无法证明起点；从本段起（存在未闭栈则从栈底）划为疑区。
            add(stack[0][0] if stack else text.rfind('\n',0,i)+1,i+1,'doubt',uncertain=True,priority=9)
            stack.clear()
    if stack:
        add(stack[0][0],len(text),'doubt',uncertain=True,priority=9)

    for m in LEAD.finditer(text):
        a=m.end()
        if a>=len(text) or text[a] in PAIRS: continue
        kind = _kind(m['cue'])
        if kind in {'letter','quotation'}:
            # 没有显式闭界的书信/转引不能在第一处句号就解除保护。
            stop = re.search(r'\n[ \t]*\n',text[a:]); b=a+stop.start() if stop else len(text)
        else:
            stop = STOP.search(text,a); b=stop.end() if stop else len(text)
        subject = _subject(text,m.start())
        uncertain = not subject or not stop or kind != 'thought' or text[b-1]=='\n'
        add(a,b,kind,subject,uncertain=uncertain,basis='lead',priority=6)
        if kind=='thought' and b<len(text) and text[b-1]!='\n':
            # 句号不能保证已经切回旁白；同段剩余文字不据此建立外显事实。
            tail=text.find('\n',b)
            add(b,len(text) if tail<0 else tail,'doubt',uncertain=True,basis='lead_tail',priority=0)

    # 扫描端点，畸形界限优先于侧车，嵌套转引不继承外层听众。
    events = {}
    for n,(a,b,_,_) in enumerate(intervals):
        events.setdefault(a,[]).append((True,n)); events.setdefault(b,[]).append((False,n))
    active=set(); heap=[]; result=[]; prev=0
    for pos,changes in sorted(events.items()):
        if active and pos>prev:
            while heap[0][-1] not in active: heapq.heappop(heap)
            best=heap[0][-1]
            result.append(dict(intervals[best][3],start=prev,end=pos))
        for opening,n in changes:
            if opening:
                active.add(n); heapq.heappush(heap,(-intervals[n][2],-intervals[n][0],-n,n))
            else: active.discard(n)
        prev=pos
    return result


def assertion(payload):
    value=payload.get('assertion','undetermined')
    if value not in ('established','claimed','undetermined'):
        raise ValueError('事件 assertion 无效')
    return value


def is_established_event(record):
    """在调用方已核验的有效来源集合内筛事实，不替代来源/时点/权限检查。"""
    return (record['kind']=='event' and record.get('source_kind')!='legacy'
            and record.get('confirmation_status') in ('confirmed','unconfirmed')
            and record.get('invalidation_status')=='valid' and assertion(record['payload'])=='established')


def guard(kind, payload, text, start, end, protected, *, publishing=False, people=None):
    """对同一证据重算上界；跨区不拆伪引文，非事件保留候选但拒绝发布。"""
    hits=[r for r in protected if r['start']<end and start<r['end']]
    if kind!='event':
        if hits and publishing and kind in ('state_change','world_rule','thread'):
            raise ValueError('受保护或混合证据不能发布为状态、规则或事项；请拆出独立叙述证据')
        return payload
    proposed=assertion(payload)
    if hits:
        covered=sum(min(end,r['end'])-max(start,r['start']) for r in hits)
        value='claimed' if covered==end-start and all(r['kind']!='doubt' for r in hits) else 'undetermined'
    elif proposed=='established':
        left=max(text.rfind(mark,0,start) for mark in '。！？!?\n')+1
        # 连同所在句的条件和否定核验，避免只截取“走进大厅”反转原意。
        right=end if text[end-1:end] in '。！？!?\n' else next((i for i in range(end,len(text)) if text[i] in '，,。！？!?\n'),len(text))
        value='undetermined' if NONFACT.search(text[left:right]) else 'established'
    else:
        value=proposed
    return dict(payload,assertion=value)
