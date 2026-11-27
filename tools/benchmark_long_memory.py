"""可复现的派生索引容量冒烟；不等于 v0.4 的文学或语义召回验收。"""
from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from novel_studio import repo
from novel_studio.service import Service
from novel_studio.util import sha256_text, utc_now
from novel_studio.v2 import long_memory, agent_memory


def agent_benchmark(service, pid):
    """固定60题：单词30题，多词30题；比较前五条是否真的含预期证据。"""
    session = agent_memory.MemorySession(service.db,pid,'synthetic-agent-benchmark','voice',chapter_number=101)
    # 对照保留旧整章连续子串+前200字预览，不把命中整章误当已返回证据。
    with service.db.read() as conn:
        old_rows = session.records(conn)
    # 独立读者分支保留旧匹配实现；仅在此受控对照喂入完全相同的作者records，
    # 不把该基准会话提供给模型/业务，事务、审计和来源检查与新路径同样计时。
    old_session = agent_memory.MemorySession(service.db,pid,'synthetic-old-benchmark','voice',
        chapter_number=101,public_records=old_rows)
    latency, legacy_latency, recalled, legacy_recalled = [], [], 0, 0
    labels = ['青铜罗盘', '紫玉印章', '白石断桥', '琉璃风铃', '黑铁短剑', '银丝锦囊']
    for number in range(1,61):
        label = labels[number % len(labels)]
        evidence = f'{label}编号{number:04d}'
        query = evidence if number <= 30 else f'{label} 编号{number:04d} 旧塔'
        started = time.perf_counter()
        result = session.execute('memory.search',{'scope':'history','query':query})
        latency.append((time.perf_counter()-started)*1000)
        recalled += any(evidence in r.get('evidence','') for r in result['items'])
        started = time.perf_counter()
        old = old_session.execute('memory.search',{'scope':'history','query':query})['items']
        legacy_latency.append((time.perf_counter()-started)*1000)
        legacy_recalled += any(evidence in r['summary'] for r in old)
    def metrics(values, count):
        return {'top5_evidence_hits':count,'top5_evidence_recall':round(count/60,4),
                'p50_ms':round(statistics.median(values),3),'p95_ms':round(sorted(values)[56],3)}
    return {'queries':60,'single_term':30,'multi_term':30,
            'new_agent':metrics(latency,recalled),'old_substring':metrics(legacy_latency,legacy_recalled),
            'timing_boundary':'both execute include transaction, source/receipt checks and audit; old uses frozen same-visible records via unchanged substring branch; Service/legacy replay initialization excluded',
            'limitations':'synthetic literal evidence; not manually annotated corpus, no semantic/answer quality threshold'}


def run(data_dir, size):
    # 必须由调用者提供新的独立目录，拒绝复用正式库或先前结果。
    data_dir.mkdir(parents=True, exist_ok=False)
    service = Service(data_dir)
    try:
        pid = service.create_project({'title': f'合成容量夹具-{size}'})['id']
        labels = ['青铜罗盘', '紫玉印章', '白石断桥', '琉璃风铃', '黑铁短剑', '银丝锦囊']
        body_size = size // 100
        with service.db.tx() as conn:
            for number in range(1, 101):
                marker = f'第{number}章独有证据：{labels[number % len(labels)]}编号{number:04d}，藏在旧塔。'
                filler = '雨落在河岸，旅人沿着石阶走向城门。'
                text = marker + (filler * (body_size // len(filler) + 1))[:body_size - len(marker)]
                digest = sha256_text(text)
                cid, now = f'synthetic-{size}-{number}', utc_now()
                chapter = dict(id=cid, project_id=pid, number=number, title=f'合成章{number}', plan='',
                    content=text, annotations='', revision=1, draft_hash=digest, status='committed',
                    committed_revision=1, committed_hash=digest, extraction='partial',
                    extraction_confirmed=False, needs_review=False, committed_at=now, updated_at=now)
                repo.insert_chapter(conn, chapter)
                repo.insert_version(conn, dict(chapter, id=f'version-{size}-{number}', chapter_id=cid,
                    content_hash=digest, world_revision=0, created_at=now))
        started = time.perf_counter()
        indexed = long_memory.rebuild(service.db, pid)
        index_seconds = time.perf_counter() - started
        latencies, correct = [], 0
        # 60个字面检索，覆盖1~60章；查询时点100。刻意不伪装成自然语言问题集。
        for number in range(1, 61):
            query = f'{labels[number % len(labels)]}编号{number:04d}'
            started = time.perf_counter()
            hits = long_memory.search(service.db, pid, query=query, chapter=100, limit=10)
            latencies.append(time.perf_counter() - started)
            correct += any(hit['chapter_number'] == number and query in hit['text'] for hit in hits['items'])
        started = time.perf_counter()
        repeat = long_memory.rebuild(service.db, pid)
        repeat_seconds = time.perf_counter() - started
        agent = agent_benchmark(service,pid)
        service.db.checkpoint()
        return {'characters': size, 'chapters': 100, 'literal_queries': 60,
                'correct_literal_evidence_top10': correct, 'index_seconds': round(index_seconds, 4),
                'noop_seconds': round(repeat_seconds, 4), 'noop_processed': repeat['processed_sources'],
                'p50_seconds': round(statistics.median(latencies), 4),
                'p95_seconds': round(sorted(latencies)[56], 4),
                'database_bytes': service.db.path.stat().st_size, 'indexed_sources': indexed['indexed_sources'],
                'document_count': indexed['document_count'],
                'agent': agent,
                'within_predeclared_limits': index_seconds <= 30 and max(latencies) <= 2 and correct == 60}
    finally:
        service.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    result = {'kind': 'synthetic-index-smoke-only', 'index_version': long_memory.INDEX_VERSION,
              'python': platform.python_version(), 'sqlite': __import__('sqlite3').sqlite_version,
              'platform': platform.platform(), 'model_calls': 0,
              'registered_limits': {'index_seconds_per_tier': 30, 'max_query_seconds': 2,
                                    'literal_top10_required': 60},
              'limitations': ['重复填充合成正文，非文学语料', '无模型提炼、回答或语义质量评测',
                              '直接插入签收版本夹具，未计真实签收与旧规则库重放成本'],
              'tiers': [run(args.output / str(size), size) for size in (100000, 500000, 1000000)]}
    (args.output / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not all(tier['within_predeclared_limits'] for tier in result['tiers']):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
