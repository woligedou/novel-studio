"""长篇记忆第一阶段：可重建索引，不另造正式记忆或人物知情。"""
from __future__ import annotations

import re
import unicodedata
import logging

from .. import repo
from ..errors import not_found, validation
from ..util import canonical_json, sha256_text, utc_now
from . import steward, store

INDEX_VERSION = 'long-memory-1'
DDL = '''
CREATE TABLE IF NOT EXISTS v4_memory_sources (
 project_id TEXT NOT NULL, source_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
 kind TEXT NOT NULL, chapter_number INTEGER NOT NULL, document_count INTEGER NOT NULL,
 indexed_at TEXT NOT NULL, PRIMARY KEY(project_id,source_key));
CREATE TABLE IF NOT EXISTS v4_memory_documents (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, source_key TEXT NOT NULL,
 kind TEXT NOT NULL, holder TEXT NOT NULL, chapter_number INTEGER NOT NULL,
 title TEXT NOT NULL, content TEXT NOT NULL, evidence TEXT NOT NULL,
 reference TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_v4_memory_docs_source
 ON v4_memory_documents(project_id,source_key,holder,chapter_number);
CREATE VIRTUAL TABLE IF NOT EXISTS v4_memory_fts USING fts5(tokens);
'''


def tokens(text):
    """中文二元词及单字、拉丁词；不依赖额外分词服务。"""
    parts = re.findall(r'[\u3400-\u9fff]+|[a-z0-9_]+', unicodedata.normalize('NFKC', text).lower())
    result = []
    for part in parts:
        if '\u3400' <= part[0] <= '\u9fff':
            result.extend('c' + ch for ch in part)
            result.extend('b' + part[i:i + 2] for i in range(len(part) - 1))
        else:
            result.append('w' + part)
    return result


def chunks(text, size=1400, overlap=160):
    """原文连续偏移，块间重叠用于短语跨边界召回，绝不丢弃尾段。"""
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            newline = text.rfind('\n', start + size // 2, end)
            if newline >= 0:
                end = newline + 1
        yield start, end, text[start:end]
        if end == len(text):
            break
        start = end - overlap


def _integer(value, name, low=0, high=100000):
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise validation(f'{name}须为{low}至{high}的整数。')
    return value


def _view(p, chapter=None, holder='author'):
    number = 100000 if chapter is None or chapter == '' else _integer(chapter, 'chapter')
    if holder == 'god':
        holder = 'author'
    if not isinstance(holder, str) or holder not in {'author', *(c['id'] for c in p['characters'])}:
        raise validation('角色不存在于本作品。')
    return number, holder


def _catalog(conn, pid, before=None):
    p = steward.project(conn, pid)
    valid, invalid = repo.committed_sources(conn, pid, before, metadata_only=True)
    def chapter(row):
        return {'id': row['chapter_id'], **{key: row[key] for key in (
            'number', 'title', 'committed_revision', 'needs_review', 'content_hash')}}
    chapters = [chapter(row) for row in (*valid, *invalid)]
    sources, pending = {}, [row['chapter_id'] for row in invalid]
    for row in map(chapter, valid):
        key = 'chapter:' + row['id'] + ':' + str(row['committed_revision'])
        data = dict(row)
        sources[key] = {'key': key, 'kind': 'prose', 'chapter_number': row['number'],
                        'fingerprint': sha256_text(canonical_json([INDEX_VERSION, data])), 'chapter': data}
    memories = steward.active_memories(conn, pid, before=before)
    chapter_versions = {c['id']: (c['committed_revision'], c['content_hash']) for c in chapters}
    for snap in memories:
        if not snap['valid']:
            continue
        key = 'baseline:' + snap['id']
        sources[key] = {'key': key, 'kind': 'confirmed', 'chapter_number': snap['chapter_number'],
                        'fingerprint': sha256_text(canonical_json([
                            INDEX_VERSION, snap, chapter_versions.get(snap['chapter_id'])])), 'snapshot': snap}
    return p, sources, chapters, memories, pending


def _indexed(conn, pid, sources):
    rows = conn.execute('SELECT * FROM v4_memory_sources WHERE project_id=?', (pid,)).fetchall()
    current = {r['source_key']: dict(r) for r in rows if r['source_key'] in sources
               and r['fingerprint'] == sources[r['source_key']]['fingerprint']}
    return current, len(rows) - len(current)


def _state(conn, pid, catalog=None, indexed=None):
    _, sources, chapters, memories, pending = catalog if catalog is not None else _catalog(conn, pid)
    current, stale = indexed if indexed is not None else _indexed(conn, pid, sources)
    confirmed_chapters = {m['chapter_id'] for m in memories if m['valid'] and m['kind'] == 'chapter'}
    return {'index_version': INDEX_VERSION, 'source_count': len(sources), 'indexed_sources': len(current),
            'unindexed_sources': len(sources) - len(current), 'stale_sources': stale,
            'document_count': sum(r['document_count'] for r in current.values()),
            'signed_chapters': len(chapters), 'pending_review_chapters': len(pending),
            'chapters_without_confirmed_memory': [
                {'id': c['id'], 'number': c['number'], 'title': c['title']}
                for c in chapters if c['id'] not in pending and c['id'] not in confirmed_chapters],
            'invalid_memories': sum(not m['valid'] for m in memories),
            'mode': 'keyword-evidence', 'branch': 'formal'}


def state(db, pid):
    with db.read() as conn:
        return _state(conn, pid)


def _documents(conn, source, pid):
    if source['kind'] == 'prose':
        c = source['chapter']
        row = conn.execute('SELECT content FROM chapter_versions WHERE project_id=? AND chapter_id=? AND revision=?',
                           (pid, c['id'], c['committed_revision'])).fetchone()
        for start, end, text in chunks(row['content']):
            yield {'kind': 'prose', 'holder': 'author', 'title': f"第{c['number']}章 · {c['title']}",
                   'content': text, 'evidence': text, 'reference': {
                       'chapter_id': c['id'], 'revision': c['committed_revision'], 'field': 'content',
                       'start': start, 'end': end, 'content_hash': c['content_hash']}}
        return
    snap = source['snapshot']
    _, values, _, digest = steward.source(conn, pid, snap['kind'], snap['chapter_id'])
    chapter_ref = {}
    if snap['kind'] == 'chapter':
        c = store.chapter_row(conn, pid, snap['chapter_id'])
        chapter_ref = {'revision': c['committed_revision'], 'content_hash': c['committed_hash']}
    for i, entry in enumerate(snap['entries']):
        evidence = entry['evidence']
        original = values[entry['source']]
        # 老数据有重复引文时保留其歧义，不把第一个匹配冒充唯一证据。
        offset = original.find(evidence)
        unique = offset >= 0 and original.find(evidence, offset + 1) < 0
        yield {'kind': entry['kind'], 'holder': entry['holder'], 'title': entry['kind'],
               'content': entry['text'], 'evidence': evidence, 'reference': {
                   'baseline_id': snap['id'], 'entry_index': i, 'chapter_id': snap['chapter_id'],
                   'field': entry['source'], 'source_hash': digest, 'state': entry['state'],
                   'entry': entry, **chapter_ref, 'start': offset if unique else None,
                   'end': offset + len(evidence) if unique else None, 'unique_evidence': unique}}


def rebuild(db, pid):
    # 索引是派生数据，整个提交原子化；查询仍独立校验来源，旧索引不会自动复活。
    with db.tx() as conn:
        from .activity import assert_bot_access
        assert_bot_access(conn, pid)
        return _sync(conn, pid)


def sync_after_commit(db, pid):
    """正式提交已经完成；派生索引失败不能回滚作者决定。"""
    try:
        with db.tx() as conn:
            _sync(conn, pid)
        return None
    except Exception:  # 不把异常详情/潜在凭据写入告警。
        logging.getLogger(__name__).warning('LONG_MEMORY_SYNC_FAILED project=%s', pid)
        return {'code': 'LONG_MEMORY_SYNC_FAILED', 'message': '来源已保存，索引同步失败；Agent将使用有效来源降级检索，可稍后手动更新索引。'}


def _document_id(pid, key, fingerprint, count):
    return 'lmem_' + sha256_text(pid + ':' + key + ':' + fingerprint + ':' + str(count))[:32]


def _sync(conn, pid):
    # 内部只维护派生数据；调用者负责独立事务及作者入口权限。
    catalog = _catalog(conn, pid)
    _, sources, _, _, _ = catalog
    current, _ = _indexed(conn, pid, sources)
    stored = {r[0] for r in conn.execute('SELECT source_key FROM v4_memory_sources WHERE project_id=?', (pid,))}
    remove = stored - set(current)
    for key in remove:
        conn.execute('DELETE FROM v4_memory_fts WHERE rowid IN '
                     '(SELECT rowid FROM v4_memory_documents WHERE project_id=? AND source_key=?)', (pid, key))
        conn.execute('DELETE FROM v4_memory_documents WHERE project_id=? AND source_key=?', (pid, key))
        conn.execute('DELETE FROM v4_memory_sources WHERE project_id=? AND source_key=?', (pid, key))
    processed = 0
    for key, source in sources.items():
        if key in current:
            continue
        count = 0
        for count, doc in enumerate(_documents(conn, source, pid), 1):
            did = _document_id(pid, key, source['fingerprint'], count)
            cursor = conn.execute('INSERT INTO v4_memory_documents '
                '(id,project_id,source_key,kind,holder,chapter_number,title,content,evidence,reference) '
                'VALUES(?,?,?,?,?,?,?,?,?,?)', (did, pid, key, doc['kind'], doc['holder'],
                source['chapter_number'], doc['title'], doc['content'], doc['evidence'], canonical_json(doc['reference'])))
            searchable = doc['content'] if doc['kind'] == 'prose' else doc['content'] + '\n' + doc['evidence']
            conn.execute('INSERT INTO v4_memory_fts(rowid,tokens) VALUES(?,?)',
                         (cursor.lastrowid, ' '.join(tokens(searchable))))
        conn.execute('INSERT INTO v4_memory_sources VALUES(?,?,?,?,?,?,?)',
                     (pid, key, source['fingerprint'], source['kind'], source['chapter_number'], count, utc_now()))
        processed += 1
    return _state(conn, pid, catalog) | {'processed_sources': processed, 'removed_sources': len(remove)}


def _scope(conn, pid, chapter, holder, scope, catalog=None, indexed=None):
    p, sources, _, _, _ = catalog if catalog is not None else _catalog(conn, pid)
    number, holder = _view(p, chapter, holder)
    if scope not in {'all', 'confirmed', 'prose'}:
        raise validation('scope须为all、confirmed或prose。')
    current, _ = indexed if indexed is not None else _indexed(conn, pid, sources)
    keys = [key for key in current if sources[key]['chapter_number'] <= number
            and (scope == 'all' or sources[key]['kind'] == scope)
            and (holder == 'author' or sources[key]['kind'] == 'confirmed')]
    return keys, number, holder


def _payload(row, full=False):
    ref = store.loads(row['reference'], {})
    result = {k: row[k] for k in ('id', 'kind', 'holder', 'chapter_number', 'title')}
    result.update(text=row['content'] if full else row['content'][:240],
                  evidence=row['evidence'] if full else row['evidence'][:160],
                  state=ref.get('state'), source_key=row['source_key'])
    if full:
        result['reference'] = ref
    return result


def search(db, pid, *, query='', chapter=None, holder='author', scope='all', offset=0, limit=10):
    query = require_query(query)
    offset, limit = _integer(offset, 'offset'), _integer(limit, 'limit', 1, 30)
    with db.read() as conn:
        # 同一请求的范围筛选和覆盖统计复用同一来源目录，不跨请求缓存有效性。
        catalog = _catalog(conn, pid)
        indexed = _indexed(conn, pid, catalog[1])
        keys, number, holder = _scope(conn, pid, chapter, holder, scope, catalog, indexed)
        # holder 只是作者检查筛选，不是未来人物代理的身份凭据；仍不返回他人的覆盖元数据。
        coverage = _state(conn, pid, catalog, indexed) if holder == 'author' else None
        result = {'items': [], 'total': 0, 'next_offset': None, 'coverage': coverage,
                  'chapter': number, 'holder': holder, 'mode': 'keyword-evidence'}
        if not keys:
            return result
        args = [pid, *keys]
        where = 'd.project_id=? AND d.source_key IN (' + ','.join('?' for _ in keys) + ')'
        if holder != 'author':
            where += " AND d.holder=? AND d.kind='knowledge'"
            args.append(holder)
        # 先按来源/作品/归属限制候选，匹配表达式只含程序构造的token。
        join = ''
        if query:
            terms = list(dict.fromkeys(tokens(query)))
            bigrams = [term for term in terms if not term.startswith('c')]
            terms = (bigrams or terms)[:80]
            if not terms:
                return result
            join = ' JOIN v4_memory_fts ON v4_memory_fts.rowid=d.rowid'
            where += ' AND v4_memory_fts MATCH ?'
            args.append(' OR '.join('"' + term + '"' for term in terms))
        total = conn.execute('SELECT COUNT(*) FROM v4_memory_documents d' + join + ' WHERE ' + where, args).fetchone()[0]
        order = 'd.chapter_number DESC,d.id'
        if query:
            order = '(instr(d.content,?)>0) DESC,bm25(v4_memory_fts),d.chapter_number DESC,d.id'
        rows = conn.execute('SELECT d.* FROM v4_memory_documents d' + join + ' WHERE ' + where + ' ORDER BY ' + order + ' LIMIT ? OFFSET ?',
                            [*args, *([query] if query else []), limit, offset]).fetchall()
        return result | {'items': [_payload(r) for r in rows], 'total': total,
                         'next_offset': offset + limit if offset + limit < total else None}


def require_query(value):
    if not isinstance(value, str) or len(value) > 200:
        raise validation('query须为不超过200字符的文本。')
    return value.strip()


def agent_sources(conn, pid, before):
    # Agent时点是章前；快照必须使用active_memories的before语义，不能只过滤索引章号。
    catalog = _catalog(conn, pid, before=before)
    return {k: s for k, s in catalog[1].items()
            if (s['kind'] == 'prose' or s['snapshot']['entries'])
            and (s['chapter_number'] < before or s.get('snapshot', {}).get('kind') == 'initial')}


def _preview(text, query, limit):
    folded = text.casefold()
    words = re.findall(r'[\u3400-\u9fff]+|[a-z0-9_]+', query.casefold())
    anchors = [query.casefold(), *words]
    anchors += [w[i:i+2] for w in words for i in range(len(w)-1)]
    position = next((folded.find(word) for word in anchors if word and word in folded), 0)
    start = max(0, position - 35)
    return text[start:start+limit]


def agent_search(conn, pid, before, query):
    """同一事务核对有效来源；旧索引绝不参与，缺失来源只做原文降级。"""
    sources = agent_sources(conn, pid, before)
    current, _ = _indexed(conn, pid, sources)
    terms = list(dict.fromkeys(tokens(query)))
    terms = ([t for t in terms if not t.startswith('c')] or terms)[:80]
    hits = []
    if current and terms:
        where = 'd.project_id=? AND d.source_key IN (' + ','.join('?' for _ in current) + ')'
        rows = conn.execute('SELECT d.*,bm25(v4_memory_fts) AS rank FROM v4_memory_documents d '
            'JOIN v4_memory_fts ON v4_memory_fts.rowid=d.rowid WHERE ' + where +
            ' AND v4_memory_fts MATCH ?', [pid, *current, ' OR '.join('"'+t+'"' for t in terms)]).fetchall()
        hits.extend((dict(r), r['rank']) for r in rows)
    for key, source in sources.items():
        if key in current:
            continue
        for count, doc in enumerate(_documents(conn, source, pid), 1):
            searchable = doc['content'] if doc['kind'] == 'prose' else doc['content']+'\n'+doc['evidence']
            if query.casefold() in searchable.casefold():
                hits.append((dict(doc, id=_document_id(pid,key,source['fingerprint'],count),
                    source_key=key, chapter_number=source['chapter_number'],
                    reference=canonical_json(doc['reference'])), 0))
    def rank(item):
        row, score = item
        text = row['content']+'\n'+row['evidence']
        matched = len(set(tokens(text)) & set(terms))
        return (-int(query.casefold() in text.casefold()), -matched, score, -row['chapter_number'], row['id'])
    items = []
    for row, _ in sorted(hits, key=rank):
        ref = store.loads(row['reference'], {})
        cid = (f"chapter:{ref['chapter_id']}:{ref['revision']}"
               if ref.get('chapter_id') and ref.get('revision') is not None else None)
        items.append({k: row[k] for k in ('id','kind','chapter_number','title','holder')} | {
            'summary': _preview(row['content'],query,240), 'evidence': _preview(row['evidence'],query,160),
            'state': ref.get('state'), 'chapter_record_id': cid, 'source_key': row['source_key']})
    indexed, fallback = len(current), len(sources)-len(current)
    return items, {'indexed_sources': indexed, 'fallback_sources': fallback,
                   'mode': 'mixed' if indexed and fallback else 'fallback' if fallback else 'indexed'}, bool(sources)


def _read_document(conn, pid, did, chapter, holder, *, before=None):
    if before is None:
        keys, _, holder = _scope(conn, pid, chapter, holder, 'all')
        sources = None
    else:
        sources = agent_sources(conn, pid, before)
        keys = _indexed(conn, pid, sources)[0]
    row = conn.execute('SELECT * FROM v4_memory_documents WHERE id=? AND project_id=?', (did, pid)).fetchone()
    if row is not None and row['source_key'] in keys and (holder == 'author' or (row['holder'] == holder and row['kind'] == 'knowledge')):
        return _payload(row, full=True)
    if sources is not None:
        # 降级ID与同步后的文档ID相同；只重建当前有效来源，不信任旧存储行。
        for key, source in sources.items():
            for count, doc in enumerate(_documents(conn, source, pid), 1):
                if did == _document_id(pid,key,source['fingerprint'],count):
                    return _payload(dict(doc, id=did, source_key=key, chapter_number=source['chapter_number'],
                                         reference=canonical_json(doc['reference'])), full=True)
    raise not_found('MEMORY_DOCUMENT_NOT_FOUND', '记录不存在、来源已失效或不在当前视角/时点内。')


def read(db, pid, did, *, chapter=None, holder='author', before=None):
    with db.read() as conn:
        return {'document': _read_document(conn,pid,did,chapter,holder,before=before)}
