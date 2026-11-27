"""Bounded real-upstream scene trial in isolated data, never modifies existing works.

Credentials are read privately from existing configured SQLite settings, never printed.
Usage: python tools/trial_v02.py [--final] ; final is a separate author decision step.
"""
import argparse
import json
import sqlite3
import time
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from novel_studio.service import Service

DEST = Path('E:/codex/novel-v02-acceptance-20261112')
NODES = ['skeleton', 'action', 'scene', 'rhetoric', 'voice', 'actor', 'judge']


def wait(service, pid, cid, run):
    started = time.monotonic()
    while time.monotonic() - started < 350:
        current = service.v2.get_run(pid, cid, run['id'])['run']
        if current['status'] != 'running':
            return current
        time.sleep(1)
    raise RuntimeError('Run wait exceeded bound')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--final', action='store_true')
    args = parser.parse_args()
    DEST.mkdir(parents=True, exist_ok=True)
    service = Service(DEST / 'data')
    try:
        state_path = DEST / 'state.json'
        if state_path.exists():
            state = json.loads(state_path.read_text(encoding='utf-8'))
            pid, cid = state['pid'], state['cid']
        else:
            project = service.create_project({'title': '六阶成文 v0.2 · 雨檐借宿验收', 'genre': '修仙长生', 'premise': '长生者隐姓埋名，以修补日常之物换取立足之地；只写一次借宿，不借神通压人。'})
            pid = project['id']
            service.update_project(pid, {'expected_world_revision': project['world_revision'], 'title': project['title'], 'genre': project['genre'], 'premise': project['premise'], 'world': '修仙世界。陈照活过很久却不得暴露长生，身无现钱，雨夜来到小镇。七娘独居，以修补衣物为生，谨慎但并不刻薄。长生秘密仅作者与陈照知道。', 'outline': '只试写雨夜修瓦换借宿一个完整场景。七娘不因主角身份而轻易信任，陈照以修瓦劳动换得柴房一宿。', 'characters': [{'id': 'chenzhao', 'name': '陈照', 'description': '外表青年，隐瞒长生，做事有耐心，愿用劳动换取食宿。此刻又冷又饿，不愿让人知道没有去处。说话留余地，不说教。'}, {'id': 'qiniang', 'name': '七娘', 'description': '四十岁左右，独居，自己管门锁与银钱。不信空口许诺，先看对方做了什么。说话短，警惕中有一点实际的体恤，不主动倾诉身世。'}]})
            chapter = service.create_chapter(pid, {'title': '一夜的价钱', 'plan': '同一个雨夜场景：陈照敲门求借柴房，七娘不让进。陈照注意屋檐漏水正溅到灶旁，提出先修好再议。他借梯修瓦，必须有一处实际困难与克服过程；七娘在门里观察、试探。修好后她只允住一夜、不给钥匙，陈照接受条件。只写到进柴房前后，不跨到第二天，不新增重大人物/法宝/秘密。目标最终600-900字；骨架200-350字，演进400-650字，后续600-900字。'})
            cid = chapter['id']
            with sqlite3.connect(f'file:{(ROOT / "data" / "novel_studio.db").as_posix()}?mode=ro', uri=True) as conn:
                conn.row_factory = sqlite3.Row
                config = dict(conn.execute('SELECT base_url,api_key,model,mode FROM ai_settings WHERE id=1').fetchone())
            if config['mode'] != 'remote':
                raise RuntimeError('No existing remote configuration; trial not started')
            provider = service.v2.create_provider({'name': '现有上游 · 隔离小场景验收', 'base_url': config['base_url'], 'api_key': config['api_key'], 'protocol': 'openai-chat', 'mode': 'remote', 'timeout': 300, 'temperature': 0.8})['provider']
            service.v2.put_routes({'routes': {node: {'provider_id': provider['id'], 'model': config['model']} for node in NODES + ['final']}})
            wf = service.v2.get_workflow(pid, cid)
            service.v2.put_workflow(pid, cid, {'expected_revision': wf['revision'], 'settings': {'instruction': '这是六阶成文实际质量验收。每层承担不同职责，不是原文换词。骨架要像剧本骨架；后续允许重写表达，但只保留锁定因果。只输出本层稿件，不输出免责声明或解释。最终场景控制600-900字。', 'locked_facts': '陈照以修瓦劳动换得柴房一宿。七娘不给钥匙。不得暴露长生，不新增重大人物/法宝，不跨到第二天。', 'style_sample': '', 'voice_samples': '陈照：礼貌但不文绉绉，不解释自己懂的人生道理；冷与饿落实在动作上。七娘：先问具体的事，不说“我不信你”式心理说明，戒心落在站位、锁和条件上。', 'pause_after_skeleton': True, 'max_calls': 8}})
            state = {'pid': pid, 'cid': cid}
            state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
        stages = ['final'] if args.final else NODES
        if args.final:
            wf = service.v2.get_workflow(pid, cid)
            judges = [a for a in wf['artifacts'] if a['node_id'] == 'judge' and not a['stale']]
            if not judges or not judges[-1].get('review', {}).get('valid'):
                raise RuntimeError('Final trial requires a valid current judge review')
            if not any(d['artifact_id'] == judges[-1]['id'] for d in wf.get('decisions', [])):
                # This is our own isolated scene, not a decision on the user's work.
                service.v2.add_decision(pid, cid, {
                    'artifact_id': judges[-1]['id'],
                    'choice': '隔离试写作者决定：方位问题选补动作；语气问题删比喻保短句；梯子选屋外指认。',
                    'reason': '保留陈照修瓦换柴房一宿、七娘不交钥匙的锁定结果。补梯子架到西南墙根的动作，七娘只从门缝指认屋外梯子并递瓦；删去钉钉子的比喻，不新增店价事实。保持初次借宿的距离，不按演员建议把明早走误改成已被收留。仅此测试作品由试写者决定，不代表用户签收。',
                })
        for node in stages:
            wf = service.v2.get_workflow(pid, cid)
            if any(a['node_id'] == node and not a['stale'] for a in wf['artifacts']):
                print(json.dumps({'node': node, 'status': 'already_present'}, ensure_ascii=False), flush=True)
                continue
            print(json.dumps({'node': node, 'status': 'starting'}, ensure_ascii=False), flush=True)
            run = service.v2.start_run(pid, cid, {'node_id': node, 'sequence': False})['run']
            done = wait(service, pid, cid, run)
            wf = service.v2.get_workflow(pid, cid)
            (DEST / 'workflow.json').write_text(json.dumps(wf, ensure_ascii=False, indent=2), encoding='utf-8')
            (DEST / 'logs.json').write_text(json.dumps(service.v2.logs(project_id=pid), ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps({'node': node, 'status': done['status'], 'calls': done['calls'], 'error': done.get('error', '')}, ensure_ascii=False), flush=True)
            if done['status'] != 'completed':
                break
        wf = service.v2.get_workflow(pid, cid)
        (DEST / '六阶实际输出.md').write_text('\n\n---\n\n'.join(f'# {a["node_id"]} r{a["revision"]}\n\n{a["content"]}' for a in wf['artifacts']), encoding='utf-8')
        print(json.dumps({'evidence': str(DEST), 'artifacts': len(wf['artifacts']), 'signed_off': False}, ensure_ascii=False), flush=True)
    finally:
        service.close()


if __name__ == '__main__':
    main()
