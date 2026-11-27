"""显式运行的 A2 验收。仅 Bot 调度访问真实网关，主编使用本地演示路由。"""
import argparse
import json
import os
import secrets
import sqlite3
import sys
import time
from contextlib import closing, nullcontext
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from novel_studio.errors import ApiError
from novel_studio.service import Service
from novel_studio.v2.agent_memory import save_rule
from novel_studio.v2.providers import ProviderService
from novel_studio.v2 import agent_runtime


def load_route(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        conn.row_factory = sqlite3.Row

        class Config:
            def read(self):
                return nullcontext(conn)

        return ProviderService(Config()).resolve('steward')


def run(service, route):
    pid = service.create_project({'title': '隔离试验', 'premise': '雨夜旅人借宿。'})['id']
    marker = '雨灯' + secrets.token_hex(4)
    save_rule(service.db, pid, {'title': '信物规则', 'content': '旅人携带的信物代号是' + marker + '。'})
    v2 = service.v2
    prv = v2.create_provider({'name': '隔离主编', 'mode': 'demo'})['provider']['id']
    v2.put_routes({'routes': {role: {'provider_id': prv, 'model': 'demo-local'} for role in ('chief', 'steward')}})
    resolve = v2.providers.resolve
    original_send = agent_runtime._send
    sent = []

    def bounded_send(**kwargs):
        if len(sent) >= 5:
            raise ApiError('CALL_LIMIT', '验证请求额度已用完。', status=409)
        sent.append(1)
        return original_send(**{**kwargs, 'timeout': min(route['timeout'], 60), 'max_output_tokens': 1800})

    with patch.dict(os.environ, NOVEL_DIRECTION_TOOL_PROJECTS=pid), patch.object(v2.providers, 'resolve',
            side_effect=lambda role: route if role == 'steward' else resolve(role)), patch.object(agent_runtime, '_send', bounded_send), patch.object(
            v2.bot, '_summarize', side_effect=lambda _p, _t, _r, actual: actual):
        task = v2.bot.start(pid, {'instruction': '直接请主编提供雨夜旅人借宿的故事方向，方向指令中原样写入规则里的信物代号。',
                                  'mode': 'execute', 'max_calls': 7})['task']
        while task['status'] == 'running':
            time.sleep(.2)
            task = v2.bot.state(pid)['tasks'][0]
        logs = v2.logs(run_id=task['id'])['logs'][::-1]
        steps = [s for s in task['steps'] if s['action'] == 'direction']
        replay = None
        if steps:
            try:
                v2.bot._dispatch(pid, task['id'], steps[0])
            except ApiError as exc:
                replay = exc.code
        jobs = v2.creation.state(pid)['jobs']
        observations = [log.get('observation') or {} for log in logs]
        passed = (task['status'] == 'awaiting_author' and len(steps) == len(jobs) == 1 and
                  steps[0]['child_id'] == jobs[0]['id'] and marker in steps[0]['arguments']['instruction'] and
                  replay == 'BOT_DISPATCH_EXPIRED' and any(o.get('delivery') == 'request_story_direction' for o in observations))
        return dict(passed=passed, gateway=urlsplit(route['base_url']).hostname, protocol=route['protocol'], model=route['model'],
                    parent=task['id'], children=[j['id'] for j in jobs], requests=len(sent), status=task['status'], error=task['error'],
                    replay=replay, marker_matched=bool(steps and marker in steps[0]['arguments']['instruction']),
                    responses=[{**{k: o.get(k) for k in ('transport','finish_reason','argument_chunks','delivery')},
                                'memory_status': (o.get('memory_audit') or {}).get('status'), 'usage': log.get('usage'),
                                'returned_model': log.get('model')} for log, o in zip(logs, observations)])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path, help='全新隔离目录')
    parser.add_argument('--config-db', type=Path, default=ROOT / 'data/novel_studio.db')
    args = parser.parse_args()
    route = load_route(args.config_db)
    if route['mode'] != 'remote':
        parser.error('实际 Bot 路由须为 remote')
    args.output.mkdir(parents=True, exist_ok=False)
    service = Service(args.output)
    try:
        report = run(service, route)
    finally:
        service.close()
    text = json.dumps(report, ensure_ascii=False, indent=2)
    (args.output / 'result.json').write_text(text, encoding='utf-8')
    print(text)
    sys.exit(0 if report['passed'] else 1)
