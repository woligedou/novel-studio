"""Agent 外部记忆：宿主绑定身份，原文可追溯，工作记忆不等于人物知识。"""
from __future__ import annotations

import json
from ..errors import ApiError, validation
from ..util import canonical_json, new_id, sha256_text, utc_now, require_text
from . import store

DDL = '''
CREATE TABLE IF NOT EXISTS v3_agent_memory_settings (project_id TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS v3_agent_memory (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL,
 content TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1, holder TEXT NOT NULL DEFAULT 'author',
 chapter_number INTEGER NOT NULL DEFAULT 0, source_id TEXT NOT NULL DEFAULT '', source_hash TEXT NOT NULL DEFAULT '',
 task_id TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'staged',
 triggers TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_v3_agent_memory_project ON v3_agent_memory(project_id,kind,status);
CREATE TABLE IF NOT EXISTS v3_agent_memory_history (id TEXT NOT NULL, revision INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(id,revision));
CREATE TABLE IF NOT EXISTS v3_agent_memory_events (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, task_id TEXT NOT NULL, role TEXT NOT NULL, session_id TEXT NOT NULL,
 tool TEXT NOT NULL, arguments TEXT NOT NULL, result TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_v3_agent_memory_events ON v3_agent_memory_events(project_id,task_id,created_at);
CREATE TABLE IF NOT EXISTS v3_agent_memory_dependencies (
 source_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, chapter_number INTEGER NOT NULL, fingerprint TEXT NOT NULL, evidence TEXT NOT NULL);
'''


def enabled(conn, pid):
    row = conn.execute('SELECT enabled FROM v3_agent_memory_settings WHERE project_id=?', (pid,)).fetchone()
    return bool(row['enabled']) if row else True


def _valid(conn, row):
    if row['kind'] == 'rule':
        return row['status'] == 'active'
    if row['status'] != 'published':
        return False
    a = conn.execute('SELECT * FROM v2_artifacts WHERE id=? AND project_id=?', (row['source_id'], row['project_id'])).fetchone()
    if a:
        latest = conn.execute('SELECT id FROM v2_artifacts WHERE chapter_id=? AND node_id=? ORDER BY revision DESC LIMIT 1', (a['chapter_id'], a['node_id'])).fetchone()
        from .workflows import fingerprint_matches
        workflow=store.workflow_row(conn,a['chapter_id'])
        return not a['stale'] and latest['id'] == a['id'] and (not workflow or fingerprint_matches(conn,a['project_id'],a['chapter_id'],workflow['input_fingerprint'])) and sha256_text(a['content']) == row['source_hash'] and source_valid(conn, a['id'])
    p = conn.execute('SELECT * FROM v3_creation_revisions WHERE id=? AND project_id=?', (row['source_id'], row['project_id'])).fetchone()
    if p:
        from .creation_context import valid
        return p['status'] == 'approved' and valid(conn, p)[0] and sha256_text(p['content']) == row['source_hash']
    for table, field in (('v2_steward_jobs','result'), ('v3_bot_tasks','reply')):
        source = conn.execute(f'SELECT * FROM {table} WHERE id=? AND project_id=?', (row['source_id'],row['project_id'])).fetchone()
        if source:
            return source['status'] in {'completed','awaiting_author'} and sha256_text(source[field]) == row['source_hash'] and source_valid(conn, row['source_id'])
    log=conn.execute('SELECT * FROM v2_logs WHERE id=? AND project_id=?',(row['source_id'],row['project_id'])).fetchone()
    if log:
        receipt = dict(log) | {'output_hash': sha256_text(log['output'])}
    else:
        dependency = conn.execute('SELECT evidence FROM v3_agent_memory_dependencies WHERE source_id=? AND project_id=?',
                                  (row['source_id'], row['project_id'])).fetchone()
        receipt = store.loads(dependency['evidence'], {}).get('archived_log', {}) if dependency else {}
    if receipt:
        parent=conn.execute('SELECT status FROM v3_bot_tasks WHERE id=? AND project_id=?',
                            (receipt['run_id'], row['project_id'])).fetchone()
        return bool(receipt['id']==row['source_id'] and receipt['project_id']==row['project_id']
                    and parent and parent['status'] in {'running','completed','awaiting_author'}
                    and receipt['status']=='completed' and receipt['output_hash']==row['source_hash']
                    and source_valid(conn,row['source_id']))
    return False


def source_valid(conn, source_id):
    row = conn.execute('SELECT * FROM v3_agent_memory_dependencies WHERE source_id=?',(source_id,)).fetchone()
    if not row:
        return True  # 历史成果没有新版回执，不伪造已查，也不重写旧历史。
    if rule_fingerprint(conn,row['project_id'],row['chapter_number']) != row['fingerprint']:
        return False
    job=conn.execute('SELECT * FROM v2_steward_jobs WHERE id=?',(source_id,)).fetchone()
    if job and job['kind'] in {'initial','chapter'}:
        from .steward import _baseline
        try:
            if _baseline(conn,job['project_id'],job['kind'],job['chapter_id'])[-1]!=job['baseline']:
                return False
        except ApiError:
            return False
    evidence = store.loads(row['evidence'],{})
    if evidence.get('basis') and evidence['basis'] != source_basis(conn,row['project_id'],row['chapter_number']):
        return False
    progress = set()
    if not evidence.get('basis'):
        plan = conn.execute('SELECT kind,id,parent_id,dependencies FROM v3_creation_revisions WHERE id=?',(source_id,)).fetchone()
        if plan and plan['kind'] in {'direction','book','arc'}:
            from .creation_context import _planned_progress, committed
            deps = store.loads(plan['dependencies'],{})
            progress = _planned_progress(conn,row['project_id'],plan['parent_id'] if plan['kind']=='arc' else plan['id'],
                deps.get('committed',[]),committed(conn,row['project_id'],deps.get('before')))
    return records_current(conn,row['project_id'],evidence.get('reads',[]),evidence.get('assemblies',[]),progress)


def plan_text(row):
    # 专家备选和审查回执保留在历史，不冠以已采用规划交给写作。
    value = {k:v for k,v in store.loads(row['content'],{}).items() if k not in {'specialist_opinions','memory_audits'}}
    if row['kind'] == 'direction':
        selected = store.loads(row['decision_data'], {}).get('option_key')
        # 确认一个方向不等于确认同批备选结局；完整讨论仍保留在版本历史。
        value = {'selected_option': next((item for item in value.get('options', []) if item.get('key') == selected), None)}
    return canonical_json(value)


def records_current(conn, pid, reads, assemblies=(), progress=()):
    # 来源失效沿实际读取关系传播，摘要命中也需绑定外部版本。
    catalogs, views = {}, {}
    from .task_memory import current
    if any(not current(conn,pid,receipt,views,progress) for receipt in assemblies):
        return False
    for item in reads:
        if item['kind'] == 'progress':
            from .character_progress import packet
            if packet(conn,pid,item['before'],exclude_chapters=progress)['version'] != item['hash']:
                return False
            continue
        if item['kind'] == 's3_query':
            from .structured_memory import run
            try:
                result = run(conn,pid,item['before'],item['holder'],item['tool'],item['args'],views=views)
            except ApiError:
                return False
            if sha256_text(canonical_json(result)) != item['hash']:
                return False
            continue
        if item['kind'] == 'lmem':
            from .long_memory import agent_sources
            if item['before'] not in catalogs:
                catalogs[item['before']] = agent_sources(conn,pid,item['before'])
            source = catalogs[item['before']].get(item['source_key'])
            if source is None or source['fingerprint'] != item['fingerprint']:
                return False
            continue
        table='v3_creation_revisions' if item['kind']=='plan' else 'v3_agent_memory'
        row=conn.execute(f'SELECT * FROM {table} WHERE id=? AND project_id=?',(item['id'],pid)).fetchone()
        if row is None or row['revision']!=item['revision'] or sha256_text(plan_text(row) if item['kind']=='plan' else row['content'])!=item['hash']:
            return False
        if item['kind']=='plan':
            from .creation_context import valid
            if row['status']!='approved' or not valid(conn,row)[0]:
                return False
        elif not _valid(conn,row):
            return False
    return True


def source_basis(conn, pid, number):
    from .steward import active_memories, project
    p = project(conn,pid)
    data = {'settings':{k:p[k] for k in ('title','genre','premise','world','outline','characters')},
            'memories':[(m['id'],m['valid']) for m in active_memories(conn,pid,before=number)],
            'chapters':[tuple(r) for r in conn.execute('SELECT id,number,committed_revision,committed_hash,needs_review FROM chapters WHERE project_id=? AND number<? AND committed_revision IS NOT NULL ORDER BY number',(pid,number))]}
    return sha256_text(canonical_json(data))


def bind_sessions(conn, sessions, source_id, content):
    sessions = [s for s in sessions if s is not None]
    for session in sessions:
        session.validate(conn)
    for session in sessions:
        for mid in set(session.pending):
            conn.execute("UPDATE v3_agent_memory SET status='published',source_id=?,source_hash=?,updated_at=? WHERE id=? AND task_id=? AND role=? AND status='staged'",
                         (source_id,sha256_text(content),utc_now(),mid,session.task_id,session.role))
    save_dependency(conn,sessions,source_id)


def save_dependency(conn, sessions, source_id):
    # 格式失败的定稿也保留来源凭证供本地恢复，但不能顺便发布工作笔记。
    if sessions:
        s = sessions[0]
        # 规划已有精确依赖及“按蓝图推进”的例外，不能用全量快照把正常完稿判过期。
        plan = conn.execute('SELECT 1 FROM v3_creation_revisions WHERE id=?',(source_id,)).fetchone()
        conn.execute('INSERT OR REPLACE INTO v3_agent_memory_dependencies VALUES(?,?,?,?,?)',
                     (source_id,s.pid,s.number,s.fingerprint,canonical_json({'basis':'' if plan else s.basis,'audits':[x.audit() for x in sessions],
                         'assemblies':[receipt for x in sessions for receipt in x.assembly_receipts()],
                         'reads':list({x['id']:x for session in sessions for x in session.external_reads.values()}.values())})))


def rule_fingerprint(conn, pid, chapter_number):
    # 规则目录也跟踪空查询后新增规则；普通工作记忆不进入全局基线。
    rows = conn.execute("SELECT id,revision,content,triggers FROM v3_agent_memory WHERE project_id=? AND kind='rule' AND status='active' AND chapter_number<=? ORDER BY id", (pid, chapter_number)).fetchall()
    return sha256_text(canonical_json([tuple(r) for r in rows])) if rows else ''


def state(db, pid):
    from .steward import project
    with db.read() as conn:
        project(conn, pid)
        entries = []
        for r in conn.execute('SELECT * FROM v3_agent_memory WHERE project_id=? ORDER BY updated_at DESC LIMIT 300', (pid,)):
            item = dict(r)
            item['valid'] = _valid(conn, r)
            item['triggers'] = store.loads(r['triggers'], [])
            entries.append(item)
        events = [dict(r) for r in conn.execute('SELECT * FROM v3_agent_memory_events WHERE project_id=? ORDER BY rowid DESC LIMIT 100', (pid,))]
        for e in events:
            e['arguments'], e['result'] = store.loads(e['arguments'], {}), store.loads(e['result'], {})
        return {'enabled': enabled(conn, pid), 'entries': entries, 'events': events,
                'mode': 'structured', 'limits': {'rounds': 4, 'total_operations': 16}}


def save_rule(db, pid, body):
    from .steward import project
    title = require_text(body.get('title'), 'title', max_length=200, allow_empty=False).strip()
    content = require_text(body.get('content'), 'content', max_length=20000, allow_empty=False).strip()
    triggers = body.get('triggers', [])
    if not isinstance(triggers, list) or len(triggers)>30 or any(not isinstance(t,str) or not t.strip() or len(t)>80 for t in triggers):
        raise validation('触发词须为最多30个非空短文本。')
    number = body.get('chapter_number', 0)
    if isinstance(number, bool) or not isinstance(number, int) or not 0 <= number <= 100000:
        raise validation('生效章必须是非负整数。')
    status = body.get('status', 'active')
    if status not in {'active','retired'}: raise validation('规则状态不正确。')
    with db.tx() as conn:
        project(conn, pid)
        from .activity import assert_bot_access
        assert_bot_access(conn, pid)
        if any(conn.execute(f"SELECT 1 FROM {t} WHERE project_id=? AND status='running'", (pid,)).fetchone() for t in ('v2_runs','v3_creation_jobs','v3_bot_tasks','v2_steward_jobs')):
            raise ApiError('RUN_ACTIVE','作品有运行中的任务，请结束后修改规则。',status=409)
        mid = body.get('id') or new_id('rule')
        old = conn.execute("SELECT * FROM v3_agent_memory WHERE id=? AND project_id=? AND kind='rule'", (mid,pid)).fetchone()
        if body.get('id') and old is None: raise validation('规则不存在。')
        if old and body.get('expected_revision') != old['revision']:
            raise ApiError('STALE_MEMORY','规则已变化，请刷新后再修改。',status=409)
        now = utc_now()
        if old:
            conn.execute('UPDATE v3_agent_memory SET title=?,content=?,triggers=?,chapter_number=?,status=?,revision=revision+1,updated_at=? WHERE id=?', (title,content,canonical_json(triggers),number,status,now,mid))
        else:
            conn.execute("INSERT INTO v3_agent_memory(id,project_id,kind,title,content,status,triggers,chapter_number,created_at,updated_at) VALUES(?,?,'rule',?,?,?,?,?,?,?)", (mid,pid,title,content,status,canonical_json(triggers),number,now,now))
        row = dict(conn.execute('SELECT * FROM v3_agent_memory WHERE id=?',(mid,)).fetchone())
        conn.execute('INSERT INTO v3_agent_memory_history VALUES(?,?,?)',(mid,row['revision'],canonical_json(row)))
    return state(db,pid)


class MemorySession:
    CHARACTER_PAGE_CHARS = 12000

    def __init__(self, db, pid, task_id, role, *, chapter_number=None, input_ids=(), task_text='', redact=lambda s:s, public_records=None, view_holder=None, scene_number=0):
        self.db,self.pid,self.task_id,self.role = db,pid,task_id,role
        self.sid = new_id('memsession')
        self.number = chapter_number if chapter_number is not None else 100000
        self.navigation_before = chapter_number
        self.input_ids = set(input_ids)
        self.task_text,self.redact = task_text,redact
        self.covered,self.empty_scopes,self.read_ids,self.read_progress,self.queries = set(),set(),set(),{},[]
        self.character_reads = set()
        self.progress = None
        self.pending = []
        self.external_reads = {}
        self.assembly = None
        self.consultation_assemblies = []
        self.public_records = public_records
        if public_records is not None and view_holder is not None:
            raise validation('独立读者与人物限知视角不能混用。')
        if type(scene_number) is not int or scene_number < 0 or (view_holder is not None and not isinstance(view_holder,str)):
            raise validation('宿主视角或场景边界无效。')
        if (view_holder is not None or scene_number) and (type(chapter_number) is not int or not 0<=chapter_number<=100000):
            raise validation('人物或场景查询必须由宿主提供明确的章节上界。')
        self.view_holder, self.scene_number = view_holder, scene_number
        self.view_pages = set()
        self.view_unread = {}
        self.legacy_records = None
        self._records_cache = None
        self._records_epoch = None
        with db.read() as c:
            self.basis = source_basis(c,pid,self.number)
            self.fingerprint = rule_fingerprint(c,pid,self.number)
            self.required = {'rules','history'}
            if role in {'scene','voice','actor','judge','final','action','character_planner','world_planner','book_planner','arc_planner','section_planner','chapter_planner','chief','steward','bot'}:
                self.required.add('characters')
            self.rule_ids = {r['id'] for r in c.execute("SELECT * FROM v3_agent_memory WHERE project_id=? AND kind='rule' AND status='active' AND chapter_number<=?", (pid,self.number))
                             if not store.loads(r['triggers'],[]) or any(t in task_text for t in store.loads(r['triggers'],[]))}
            if public_records is not None:
                self.required, self.rule_ids = {'history'}, set()
            if view_holder is not None:
                self.required, self.rule_ids = {'characters'}, set()

    def prepare_progress(self):
        if self.public_records is not None or self.view_holder is not None or 'characters' not in self.required:
            return
        from .character_progress import packet
        with self.db.tx() as conn:
            self.check_current(conn)
            self.progress = packet(conn,self.pid,self.number,save=True)
        if self.progress['status'] == 'refresh_required':
            raise ApiError('STALE_CHARACTER_PROGRESS', self.progress['reason'], status=409)
        key = 'summary:'+self.progress['version']
        self.external_reads[key] = dict(kind='progress',id=key,before=self.number,hash=self.progress['version'])
        self.covered.add('characters')

    def catalog(self):
        from .agent_runtime import TOOL_CONTRACT_VERSION
        if self.view_holder is not None:
            return {'required_scopes':['characters'],'required_rule_ids':[],'tool_contract_version':TOOL_CONTRACT_VERSION,
                    'tools':['memory.search','memory.read','memory.entity','memory.character_state'], 'coverage':'仅绑定人物的认知，逐页读取character_state；无记录不等于明确不知。'}
        if self.progress is not None:
            return {'required_scopes': sorted(self.required), 'required_rule_ids': sorted(self.rule_ids),
                    'history_before':[self.number,self.scene_number], 'tool_contract_version':TOOL_CONTRACT_VERSION,
                    'progress':self.progress, 'coverage':'已装配有效角色总结。具体事件、原话按线索搜索后用 memory.read 精查。'}
        with self.db.read() as conn:
            characters = [r for r in self.records(conn) if r['kind'] in {'character','knowledge'}]
        pages, used = 0, 0
        for r in characters:
            size = max(1, min(2000, len(r['content'])))
            if not used or used + size > self.CHARACTER_PAGE_CHARS:
                pages += 1
                used = 0
            used += size
        return {'history_before':[self.number, self.scene_number],
                'required_scopes':sorted(self.required), 'required_rule_ids':sorted(self.rule_ids),
                'tool_contract_version': TOOL_CONTRACT_VERSION,
                **({'history_lookup':'history索引支持多词/短语；设置/确认规划/工作记录按空白分词任一词命中。只有设置或无资料时history为空覆盖，仍返回匹配设置。lmem_可展开，chapter_record_id读整章；无命中不等于不存在。'} if self.public_records is None else {}),
                'tools':['memory.search','memory.read','memory.character_state','memory.rules']+([] if self.public_records is not None else ['memory.write','memory.revise','memory.entity','memory.threads','memory.relationship']+(['memory.navigation'] if type(self.navigation_before) is int else [])),
                **({'character_lookup':'人物必查先用 memory.character_state({}) 按页读取。holder 可省略；指定时必须原样使用返回条目的 holder（作品角色 ID），不是姓名或带 character: 前缀的资料 ID。工具返回 error 时按 next 纠正，错误不算已读。'} if 'characters' in self.required else {}),
                **({'character_manifest':{'page_char_budget':self.CHARACTER_PAGE_CHARS,'pages':pages,
                    'required':[{'id':r['id'],'hash':sha256_text(r['content']),'characters':len(r['content']),
                                 'continuation_reads':max(0,(len(r['content'])-2000+7999)//8000)} for r in characters]}}
                   if 'characters' in self.required else {}),
                'coverage':'empty 表示适用数据集确实为空；insufficient 表示有资料但未命中。人物须读完全部分页，截断条目用 memory.read 展开；工作记忆不等于人物知情。'}

    def _cover_characters(self, rows):
        if self.progress is not None:
            return
        # 按实际返回的版本累计，不让跳到末页、单人筛选或关键词命中冒充全体已查。
        required = {(r['id'], sha256_text(r['content'])) for r in rows if r['kind'] in {'character','knowledge'}}
        if required <= self.character_reads:
            self.covered.add('characters')
        else:
            self.covered.discard('characters')
        if not required:
            self.empty_scopes.add('characters')

    def records(self, conn):
        if self.view_holder is not None:
            return []  # 限知路径不能从旧全文/规划/工作记录目录按ID绕回作者视图。
        if self.public_records is not None:
            # 读者只看已公开正文；所有工具共用同一过滤，不能按 ID 绕过。
            return [dict(r) for r in self.public_records]
        epoch = self._epoch(conn)
        if self._records_cache is not None and self._records_epoch == epoch:
            return [dict(r) for r in self._records_cache]
        # 同连接写入与其他连接提交都使缓存失效，包括签收、复核、笔记撤销。
        self.legacy_records = None
        result = self._load_records(conn)
        # total_changes 在 ROLLBACK 后不回退，未提交目录不能进入会话缓存。
        if not conn.in_transaction:
            self._records_cache = [dict(r) for r in result]
            self._records_epoch = epoch
        return result

    @staticmethod
    def _epoch(conn):
        return conn.total_changes, conn.execute('PRAGMA data_version').fetchone()[0]

    def _load_records(self, conn):
        from .steward import active_memories, project
        p = project(conn,self.pid)
        result=[]
        for key in ('premise','world'):
            if p.get(key): result.append({'id':'setting:'+key,'title':key,'content':p[key], 'kind':'setting','revision':sha256_text(p[key]),'source':key})
        for ch in p['characters']:
            result.append({'id':'character:'+ch['id'],'title':ch['name'],'content':canonical_json(ch),'kind':'character','holder':ch['id'],'revision':sha256_text(canonical_json(ch)),'source':'characters'})
        for snap in active_memories(conn,self.pid,before=self.number):
            if snap['valid']:
                for i,e in enumerate(snap['entries']):
                    result.append({'id':f"baseline:{snap['id']}:{i}",'title':e['kind'],'content':canonical_json(e),'kind':'knowledge','holder':e['holder'],'revision':snap['id'],'source':snap['id'],'chapter_number':snap['chapter_number']})
        if self.legacy_records is None:
            from .legacy_memory import character_records
            self.legacy_records = character_records(conn, self.db.path.parent, self.pid, self.number, p['characters'])
        result.extend(self.legacy_records)
        for r in conn.execute('SELECT * FROM v3_agent_memory WHERE project_id=?',(self.pid,)):
            if r['kind']=='rule': visible=_valid(conn,r) and r['chapter_number']<=self.number
            else:
                artifact=conn.execute('SELECT c.number FROM v2_artifacts a JOIN chapters c ON c.id=a.chapter_id WHERE a.id=?',(r['source_id'],)).fetchone()
                allowed = not artifact or artifact['number']<self.number or r['source_id'] in self.input_ids
                visible=(r['task_id']==self.task_id and r['role']==self.role and r['status']=='staged') or (allowed and r['chapter_number']<=self.number and _valid(conn,r))
            if visible: result.append({'id':r['id'],'title':r['title'],'content':r['content'],'kind':r['kind'],'revision':r['revision'],'source':r['source_id'],'holder':r['holder']})
        for rid in self.input_ids:
            row=conn.execute("SELECT * FROM v3_creation_revisions WHERE id=? AND project_id=? AND status='approved'",(rid,self.pid)).fetchone()
            if row:
                from .creation_context import valid
                if valid(conn,row)[0]:
                    result.append({'id':row['id'],'title':'已确认规划（不是已发生事实）','content':plan_text(row),'kind':'plan','revision':row['revision'],'source':row['id']})
        # 原文作为按需展开的依据，不复制为另一套正式世界事实。
        from .. import repo
        chapters, _ = repo.committed_sources(conn, self.pid, self.number)
        for r in reversed(chapters):
            result.append({'id':f"chapter:{r['chapter_id']}:{r['revision']}",'title':f"第{r['number']}章已签收正文",'content':r['content'],'kind':'chapter','revision':r['revision'],'source':r['chapter_id']})
        return result

    def missing(self, final_text=''):
        with self.db.read() as c:
            required = {r['id'] for r in c.execute("SELECT * FROM v3_agent_memory WHERE project_id=? AND kind='rule' AND status='active' AND chapter_number<=?",(self.pid,self.number))
                        if not store.loads(r['triggers'],[]) or any(t in self.task_text+final_text for t in store.loads(r['triggers'],[]))}
        if self.public_records is not None or self.view_holder is not None:
            required = set()
        # 输出首次触发的规则也更新目录，后续查询和审查回执须使用同一必查集。
        self.rule_ids.update(required)
        missing = sorted(self.required-self.covered)
        missing.extend(f'rule:{rid}' for rid in sorted(required-self.read_ids))
        return missing

    def assembly_receipts(self):
        return self.consultation_assemblies + ([self.assembly] if self.assembly else [])

    def check_current(self, conn):
        if rule_fingerprint(conn,self.pid,self.number)!=self.fingerprint:
            raise ApiError('MEMORY_CHANGED','本次规则版本已变化，请重新核对。',status=409)
        if source_basis(conn,self.pid,self.number) != self.basis:
            raise ApiError('MEMORY_CHANGED','记忆来源或作品资料已变化，请重新查询后提交。',status=409)
        if not records_current(conn,self.pid,self.external_reads.values(),self.assembly_receipts()):
            raise ApiError('MEMORY_CHANGED','本次引用的工作记录或规划已失效，请重新核对。',status=409)

    def validate(self, conn, final_text=''):
        self.check_current(conn)
        if self.missing(final_text) and not self.author_override(conn):
            raise ApiError('MEMORY_REVIEW_INCOMPLETE','记忆审查未通过：必查项缺少真实完整读取回执。',status=409,details={'memory_audit':self.audit(final_text)})

    def author_override(self, conn):
        from .activity import memory_override
        # 独立读者始终保留审查；授权只能由作者响应入口写入本次父任务。
        return None if self.public_records is not None or self.view_holder is not None else memory_override(conn,self.task_id)

    def tool_error(self, name, args, message, code='MEMORY_TOOL_ARGUMENT_ERROR'):
        result = {'error':{'code':code,'message':message},
                  'next':'按工具目录纠正参数后重试；只传该工具声明的字段。此错误未记入必查覆盖。'}
        with self.db.tx() as c:
            self.check_current(c)
            c.execute('INSERT INTO v3_agent_memory_events VALUES(?,?,?,?,?,?,?,?,?)',
                (new_id('mev'),self.pid,self.task_id,self.role,self.sid,name,self.redact(canonical_json(args)),
                 self.redact(canonical_json(result)),utc_now()))
        return result

    def execute(self, name, args):
        from .structured_memory import TOOLS
        if not isinstance(args,dict): return self.tool_error(name,args,'记忆工具参数必须是对象。')
        structured = name in TOOLS or (name=='memory.search' and args.get('scope')=='structured') or (name=='memory.read' and isinstance(args.get('ids'),list) and any(isinstance(i,str) and i.startswith('s3:') for i in args['ids']))
        if self.public_records is not None and (structured or name in {'memory.write','memory.revise'}):
            return self.tool_error(name,args,'独立读者只查询公开正文，不写入作者工作记忆。','MEMORY_TOOL_FORBIDDEN')
        if self.view_holder is not None and name not in {'memory.entity','memory.search','memory.character_state','memory.read'}:
            return self.tool_error(name,args,'此工具不在人物视角内。','MEMORY_TOOL_FORBIDDEN')
        from .agent_runtime import TOOL_SCHEMAS
        schema = next((s for s in TOOL_SCHEMAS if s['name']==name),None)
        if not schema or set(args)-set(schema['parameters']['properties']):
            return self.tool_error(name,args,'记忆工具含未知或越权字段，或工具未授权。')
        for key, value in args.items():
            if key=='holder':
                continue  # 人物精确ID错误保留已有MEMORY_HOLDER_NOT_FOUND纠正合同。
            spec=schema['parameters']['properties'][key]
            kind=spec.get('type')
            valid=(isinstance(value,str) if kind=='string' else isinstance(value,int) and not isinstance(value,bool)
                   if kind=='integer' else isinstance(value,list) if kind=='array' else True)
            if not valid:
                return self.tool_error(name,args,f'参数{key}的类型不正确。')
        try:
            if structured or self.view_holder is not None:
                return self._structured(name,args,schema)
            return self._execute_validated(name,args)
        except ApiError as exc:
            if exc.code != 'VALIDATION_ERROR':
                raise
            return self.tool_error(name,args,exc.message)

    def _structured(self,name,args,schema):
        from .structured_memory import run
        if name=='memory.navigation' and type(self.navigation_before) is not int:
            raise validation('导航需要宿主绑定实际任务章。')
        if any(key not in args for key in schema['parameters'].get('required',[])):
            raise validation('缺少必要的工具参数。')
        if name=='memory.search' and args.get('scope') not in {'structured','history','characters','all'}:
            raise validation('结构化查询范围不正确。')
        before=[self.number,self.scene_number]
        with self.db.tx() as c:
            self.check_current(c)
            result=run(c,self.pid,before,self.view_holder,name,args)
            c.execute('INSERT INTO v3_agent_memory_events VALUES(?,?,?,?,?,?,?,?,?)',
                (new_id('mev'),self.pid,self.task_id,self.role,self.sid,name,self.redact(canonical_json(args)),self.redact(canonical_json(result)),utc_now()))
        key='s3q:'+sha256_text(canonical_json([before,self.view_holder,name,args]))
        if result.get('error'):
            return result
        self.external_reads[key]=dict(id=key,kind='s3_query',before=before,holder=self.view_holder,tool=name,args=dict(args),hash=sha256_text(canonical_json(result)))
        if self.view_holder is not None and name=='memory.character_state':
            self.view_pages.update(range(args.get('offset',0),args.get('offset',0)+len(result['items'])))
            for item in result['items']:
                if item['next_offset'] and item['id'] not in self.character_reads:
                    self.view_unread.setdefault(item['id'],item['next_offset'])
            self.view_total=result['total']
            if len(self.view_pages)==self.view_total and not self.view_unread:
                self.covered.add('characters')
                if not result['total']: self.empty_scopes.add('characters')
        elif self.view_holder is not None and name=='memory.read':
            for item in result['items']:
                if self.view_unread.get(item['id'])==args.get('offset',0):
                    if item['next_offset'] is None:
                        self.view_unread.pop(item['id']); self.character_reads.add(item['id'])
                    else:
                        self.view_unread[item['id']]=item['next_offset']
            if not self.view_unread and len(self.view_pages)==getattr(self,'view_total',-1):
                self.covered.add('characters')
        elif self.view_holder is None and result.get('items') and name not in {'memory.read','memory.navigation'}:
            self.covered.add('history')
        return result

    def _execute_validated(self, name, args):
        with self.db.tx() as c:
            self.check_current(c)
            rows=self.records(c)
            before = self._epoch(c)
            result=self._execute(c,name,args,rows)
            lmem_reads = {}
            if self.public_records is None and any(r['id'].startswith('lmem_') for r in result.get('items',[])):
                from .long_memory import agent_sources
                sources = agent_sources(c,self.pid,self.number)
                for r in result['items']:
                    if r['id'].startswith('lmem_'):
                        source = sources[r['source_key']]
                        lmem_reads[r['id']] = {'id':r['id'],'kind':'lmem','before':self.number,
                            'source_key':r['source_key'],'fingerprint':source['fingerprint']}
            unchanged = before == self._epoch(c)
            # 参数和结果都经过凭据清理，日志不靠模型自报。
            c.execute('INSERT INTO v3_agent_memory_events VALUES(?,?,?,?,?,?,?,?,?)',
                      (new_id('mev'),self.pid,self.task_id,self.role,self.sid,name,self.redact(canonical_json(args)),self.redact(canonical_json(result)),utc_now()))
            committed_epoch = self._epoch(c)
        if unchanged and self.public_records is None:
            # 只有提交成功的纯审计可沿用目录；写入/修订或回滚不能更新缓存版本。
            self._records_cache = [dict(r) for r in rows]
            self._records_epoch = committed_epoch
        if name in {'memory.write','memory.revise'}:
            self.pending.append(result['id'])
        self.external_reads.update(lmem_reads)
        for r in result.get('items',[]):
            if r['kind']=='plan' or (r['kind']=='work' and r.get('source')):
                original=next(x for x in rows if x['id']==r['id'])
                self.external_reads[r['id']]={k:original[k] for k in ('id','kind','revision')}|{'hash':sha256_text(original['content'])}
        return result

    def _execute(self,c,name,a,rows):
        if name=='memory.search':
            scope=a.get('scope')
            if scope not in {'history','characters','rules','all'}: raise validation('scope需为history/characters/rules/all。')
            query=require_text(a.get('query',''),'query',max_length=300,allow_empty=False).strip()
            if not query: raise validation('memory.search 的 query 不能为空。')
            eligible=[r for r in rows if (scope=='all' or (r['kind']=='rule' if scope=='rules' else r['kind'] in {'character','knowledge'} if scope=='characters' else r['kind'] in {'chapter','knowledge','work','setting','plan'}))]
            index = None
            has_sources = False
            indexed_hits = []
            if self.public_records is None and scope in {'history','all'}:
                from . import long_memory
                indexed_hits, index, has_sources = long_memory.agent_search(c,self.pid,self.number,query)
                # 旧规则库认知/工作记录等不属于v4正式来源，继续沿原匹配与归属语义。
                eligible = [r for r in eligible if r['kind'] != 'chapter' and not r['id'].startswith('baseline:')]
            # 只有整个适用数据集确实为空时才能登记空集；关键词零命中不算完成检索。
            def matches(r):
                text=(r['title']+r['content']).casefold()
                words=query.casefold().split() if self.public_records is None and r['kind'] in {'setting','plan','work'} else [query.casefold()]
                return any(word in text for word in words)
            selected=indexed_hits + [{k:v for k,v in r.items() if k!='content'}|{'summary':r['content'][:200]}
                for r in eligible if matches(r)]
            history_empty = (scope=='history' and self.public_records is None and not has_sources
                             and not any(r['kind'] in {'chapter','knowledge','work','plan'} for r in eligible))
            offset=self._integer(a.get('offset',0),0,100000)
            hits=selected[offset:offset+5]
            if hits and (scope=='history' or (scope=='all' and any(r in indexed_hits for r in hits))):
                self.covered.add('history')
            if (history_empty or (not eligible and not has_sources)) and scope in self.required:
                self.covered.add(scope)
                self.empty_scopes.add(scope)
            self.queries.append({'scope':scope,'query':query,'matches':len(selected)})
            result = {'items':hits, 'total':len(selected),'next_offset':offset+5 if len(selected)>offset+5 else None,'coverage':'empty' if history_empty or (not eligible and not has_sources) else 'partial' if selected else 'insufficient'}
            if index is not None:
                result['index'] = index
            if (eligible or has_sources) and not selected:
                result['next'] = ('人物完整读取请用 memory.character_state({}) 并继续分页。' if scope=='characters' else
                                  'query 是连续原文片段匹配；改用一个实际姓名、标题片段或词语，不要把多个词拼成问题。'
                                  if self.public_records is not None or scope=='rules' else
                                  '设置、确认规划和工作记录按空白分词任一词匹配。无真实历史时empty表示没有历史可查；否则无命中不等于历史中不存在，请换人名或事件词。未索引正文暂用连续原文降级匹配。')
            return result
        if name=='memory.rules':
            rules=[r for r in rows if r['kind']=='rule' and r['id'] in self.rule_ids]
            if not rules:
                self.covered.add('rules')
                self.empty_scopes.add('rules')
            return {'items':[{k:v for k,v in r.items() if k!='content'} for r in rules], 'required_ids':sorted(self.rule_ids), 'coverage':'catalog' if rules else 'empty','next':'使用memory.read读取规则正文，目录不算已读。' if rules else '当前没有适用规则。'}
        if name=='memory.character_state':
            holder=a.get('holder')
            if self.progress is not None:
                items=[dict(v, kind='character_summary', id='summary:'+self.progress['version']+':'+v['holder'])
                       for v in self.progress['items'] if holder is None or v['holder']==holder]
                if holder is not None and not items:
                    return {'error':{'code':'MEMORY_HOLDER_NOT_FOUND','message':'指定人物不属于本次总结范围。'}}
                return {'items':items,'total':len(items),'next_offset':None,'coverage':'summary',
                        'version':self.progress['version']}
            chars=[r for r in rows if r['kind']=='character']
            if 'holder' in a and (not isinstance(holder,str) or not holder or not any(r.get('holder')==holder for r in chars)):
                # 查错角色是可纠正的工具输入，不终止整轮；不猜姓名、不退回全知，也不计读取覆盖。
                return {'items':[], 'coverage':'insufficient',
                        'error':{'code':'MEMORY_HOLDER_NOT_FOUND',
                                 'message':'holder 未匹配本任务可见的精确人物 ID；它不是姓名或带 character: 前缀的资料 ID。'},
                        'next':'使用 memory.character_state({}) 读取本任务可见人物，按顶层 next_offset 继续分页；指定人物时原样使用返回条目的 holder。'}
            selected=[r for r in rows if r['kind'] in {'character','knowledge'} and (not holder or r.get('holder')==holder)]
            # 不返回全知事件摘要，已知/误信保留原始归属。
            offset=self._integer(a.get('offset',0),0,100000)
            page, used = [], 0
            for r in selected[offset:]:
                size=max(1,min(2000,len(r['content'])))
                if page and used+size>self.CHARACTER_PAGE_CHARS:
                    break
                page.append(r)
                used+=size
            for r in page:
                version = (r['id'], sha256_text(r['content']))
                # 已实际返回的前缀可作为原文续读起点，避免要求模型重复读取。
                self.read_progress[version] = max(self.read_progress.get(version, 0), min(2000, len(r['content'])))
                if len(r['content']) <= 2000:
                    self.character_reads.add(version)
            self._cover_characters(rows)
            return {'items':[r|{'content':r['content'][:2000], 'truncated':len(r['content'])>2000,
                               'next_offset':2000 if len(r['content'])>2000 else None} for r in page],
                    'total':len(selected),'next_offset':offset+len(page) if len(selected)>offset+len(page) else None,
                    'coverage':'partial' if selected else 'empty'}
        if name=='memory.read':
            ids=a.get('ids')
            if not isinstance(ids,list) or not 1<=len(ids)<=4 or any(not isinstance(i,str) for i in ids): raise validation('ids必须是1到4个编号。')
            byid={r['id']:r for r in rows}
            if self.public_records is None:
                from . import long_memory
                for mid in ids:
                    if not mid.startswith('lmem_'):
                        continue
                    try:
                        doc = long_memory.read(self.db,self.pid,mid,chapter=self.number-1,holder='author',before=self.number)['document']
                    except ApiError as exc:
                        if exc.code != 'MEMORY_DOCUMENT_NOT_FOUND':
                            raise
                        raise validation('记忆不存在、已过期或不在本任务可见范围。') from exc
                    byid[mid] = doc | {'content':doc['text']}
            if any(i not in byid for i in ids): raise validation('记忆不存在、已过期或不在本任务可见范围。')
            offset=self._integer(a.get('offset',0),0,1000000)
            limit=self._integer(a.get('limit',4000),100,8000)
            result=[]
            for mid in ids:
                r=byid[mid]; end=offset+limit; complete=end>=len(r['content'])
                result.append(r|{'content':r['content'][offset:end],'truncated':not complete,'next_offset':None if complete else end})
                if r['kind'] in {'rule','character','knowledge'}:
                    version = (mid, sha256_text(r['content']))
                    progress = self.read_progress.get(version, 0)
                    if offset == progress:
                        self.read_progress[version] = end
                    if self.read_progress.get(version, 0) >= len(r['content']):
                        if r['kind']=='rule': self.read_ids.add(mid)
                        else: self.character_reads.add(version)
            if any(byid[mid]['kind'] in {'character','knowledge'} for mid in ids):
                self._cover_characters(rows)
            if self.rule_ids<=self.read_ids: self.covered.add('rules')
            return {'items':result,'coverage':'returned'}
        if name in {'memory.write','memory.revise'}:
            title=self.redact(require_text(a.get('title'),'title',max_length=200,allow_empty=False))
            content=require_text(a.get('content'),'content',max_length=6000,allow_empty=False)
            key=require_text(a.get('request_id') or new_id('write'),'request_id',max_length=100,allow_empty=False)
            mid='work_'+sha256_text(self.task_id+':'+self.role+':'+key)[:32]
            old=c.execute('SELECT * FROM v3_agent_memory WHERE id=?',(a.get('id') if name=='memory.revise' else mid,)).fetchone()
            now=utc_now()
            if name=='memory.revise':
                if not old or old['task_id']!=self.task_id or old['role']!=self.role or old['status']!='staged' or old['revision']!=a.get('expected_revision'): raise validation('只能修订本岗位本任务暂存记录，版本须一致。')
                mid=old['id']
                c.execute('UPDATE v3_agent_memory SET title=?,content=?,revision=revision+1,updated_at=? WHERE id=?',(title,self.redact(content),now,mid))
            elif old:
                if old['title']!=title or old['content']!=self.redact(content): raise validation('同一request_id不能写入不同内容。')
                return {'id':mid,'revision':old['revision'],'status':old['status'],'duplicate':True}
            else:
                c.execute("INSERT INTO v3_agent_memory(id,project_id,kind,title,content,task_id,role,chapter_number,created_at,updated_at) VALUES(?,?,'work',?,?,?,?,?,?,?)",(mid,self.pid,title,self.redact(content),self.task_id,self.role,self.number,now,now))
            row=dict(c.execute('SELECT * FROM v3_agent_memory WHERE id=?',(mid,)).fetchone())
            c.execute('INSERT INTO v3_agent_memory_history VALUES(?,?,?)',(mid,row['revision'],canonical_json(row)))
            return {'id':mid,'revision':row['revision'],'status':'staged','meaning':'工作记录，不是正式事实或人物新知识。'}
        raise validation('不支持的记忆工具。')

    @staticmethod
    def _integer(value, low, high):
        if isinstance(value,bool) or not isinstance(value,int) or not low<=value<=high: raise validation('分页参数不正确。')
        return value

    def audit(self, final_text=''):
        missing = self.missing(final_text)
        # 可纠正错误也留真实事件，但不冒充成功查询；回滚和其他会话仍不计入。
        with self.db.read() as conn:
            results = [store.loads(r['result'],{}) for r in conn.execute(
                'SELECT result FROM v3_agent_memory_events WHERE project_id=? AND task_id=? AND role=? AND session_id=?',
                (self.pid,self.task_id,self.role,self.sid))]
        error_count = sum(bool(result.get('error')) for result in results)
        with self.db.read() as conn:
            authorization = self.author_override(conn)
            unread = [{'id':r['id'],'hash':sha256_text(r['content'])} for r in self.records(conn)
                      if r['kind'] in {'character','knowledge'} and (r['id'],sha256_text(r['content'])) not in self.character_reads]
        return {'status':'author_override' if authorization else 'ready' if not missing else 'incomplete', 'role':self.role,
                'summary_version':self.progress['version'] if self.progress is not None else None,
                'author_override':authorization,'unread_characters':unread,
                'required_scopes':sorted(self.required), 'covered_scopes':sorted(self.covered),
                'empty_scopes':sorted(self.empty_scopes), 'required_rule_ids':sorted(self.rule_ids),
                'read_rule_ids':sorted(self.read_ids), 'missing':missing,
                'tool_events':len(results)-error_count, 'tool_errors':error_count,
                'tool_attempts':len(results), 'rule_fingerprint':self.fingerprint}
