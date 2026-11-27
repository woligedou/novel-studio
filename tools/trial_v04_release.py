"""通过正式 HTTP 入口执行合成作品验收，中断后按保留的任务 ID 接续。"""
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
URL = 'http://127.0.0.1:8765/api'
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
ACTIONS = ['bot_settings','bot_direction','direction','book','arc','chapters','writing','review']


def api(path, method='GET', body=None):
    data = json.dumps(body,ensure_ascii=False).encode() if body is not None else None
    req = urllib.request.Request(URL+path, data=data, method=method, headers={'Content-Type':'application/json'})
    try:
        with HTTP.open(req, timeout=40) as response: return json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f'{method} {path} {exc.code}: {json.load(exc).get("error")}') from None


def enable(key):
    with sqlite3.connect(ROOT/'data/novel_studio.db', timeout=10) as conn:
        conn.execute('BEGIN IMMEDIATE')
        old = conn.execute("SELECT value FROM meta WHERE key='v04_structured_delivery'").fetchone()
        config = json.loads(old[0]) if old else {}
        config[key] = ACTIONS
        conn.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',('v04_structured_delivery', json.dumps(config)))


def trial(report):
    state = json.loads(report.read_text(encoding='utf-8')) if report.exists() else {}
    def save(**data):
        state.update(data);report.write_text(json.dumps(state,ensure_ascii=False,indent=2),encoding='utf-8')
    def wait(read, timeout=900):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            item=read()
            if item['status']!='running': return item
            time.sleep(1)
        raise RuntimeError('等待超时，任务编号已保存。')
    assert api('/v2/health')['version']=='0.4.0'
    if 'pid' not in state:
        previous = api('/bootstrap')['active_project_id']
        pid=api('/projects','POST',{'title':'v0.4 正式验收 · 渡口铜铃','premise':'雨夜，旅人向守渡人借宿一晚。','world':'普通山村，两个人物，一个渡口。',
            'characters':[{'id':'traveler','name':'旅人','description':'修补渡船的木匠'},{'id':'keeper','name':'守渡人','description':'守在渡口'}]})['id']
        save(pid=pid, previous_active=previous)
        if previous: api('/projects/'+previous+'/activate','POST',{})
    pid=state['pid']; base='/projects/'+pid; v2='/v2'+base
    assert api(base)['project']['title']=='v0.4 正式验收 · 渡口铜铃'
    enable(pid)
    if 'parent' not in state:
        t=api(v2+'/bot/tasks','POST',{'instruction':'仅派工主编做故事方向。作者明确要两个不同方案 A 和 B，雨夜渡口借宿，以铜铃的去留为冲突。每个方向各字段用一句短话，暂不需要澄清。','mode':'execute','max_calls':14})['task']
        save(parent=t['id'])
    t=wait(lambda: next(t for t in api(v2+'/bot')['tasks'] if t['id']==state['parent']))
    rows=api(v2+'/creation'); directions=[r for r in rows['revisions'] if r['kind']=='direction']
    if not directions: raise RuntimeError('方向调度停点 '+t['status']+' '+t['error'])
    direction=directions[0]; options=direction['content']['options']; assert len(options)>=2
    choice=options[1]
    if direction['status']=='proposed':
        api(v2+'/creation/revisions/'+direction['id']+'/decision','POST',{'decision':'approve','option_key':choice['key'],'reason':'正式验收作品采用方向 B。'})
    else:
        assert direction['status']=='approved' and direction['decision_data']['option_key']==choice['key']
    save(direction=direction['id'], choice=choice['key'], title=choice['title'], direction_children=len([s for s in t['steps'] if s.get('child_id')]),direction_calls=t['used_calls'])
    if 'book_job' not in state:
        j=api(v2+'/creation/jobs','POST',{'kind':'book','parent_id':direction['id'],'instruction':'只围绕已选择的第二个方向，用一句话填写每个字段，设计一个纲、一个伏笔，篇幅简短。'})['job']
        save(book_job=j['id'])
    j=wait(lambda: next(j for j in api(v2+'/creation')['jobs'] if j['id']==state['book_job']))
    if (j['status']=='failed' and j['error']=='工具参数需要完整的对象。'
            and 'failed_book_job' not in state):
        previous_job = j['id']
        retry = api(v2+'/creation/jobs','POST',{'kind':'book','parent_id':direction['id'],
            'instruction':'围绕已选方向，用短句填写一个纲、一个伏笔。用间接叙述，字段内无需引用对白。'})['job']
        save(failed_book_job=previous_job,book_job=retry['id'])
        j=wait(lambda: next(j for j in api(v2+'/creation')['jobs'] if j['id']==state['book_job']))
    if j['status']!='completed': raise RuntimeError('全书规划 '+j['status']+' '+j['error'])
    bid=j['result']['revision_id']; book=next(r for r in api(v2+'/creation')['revisions'] if r['id']==bid)
    assert book['dependencies']['selected_direction']=={'revision_id':direction['id'],'option_key':choice['key']}
    api(v2+'/creation/revisions/'+bid+'/decision','POST',{'decision':'approve','reason':'正式验收采用全书规划。'});save(book=bid)
    chapters=api(base)['chapters']
    def chapter(title):
        return next((c for c in chapters if c['title']==title),None) or api(base+'/chapters','POST',{'title':title})
    one=chapter('雨夜借宿');cid=one['id']; path=base+'/chapters/'+cid
    orig='旅人把铜铃系在门上，守渡人让他进屋。'; edited='旅人把铜铃系在窗边，守渡人让他进屋。'
    one=api(path)['chapter']
    if not one['content']: one=api(path,'PUT',{'expected_revision':one['revision'],'content':orig})
    if one['content']==orig: one=api(path,'PUT',{'expected_revision':one['revision'],'content':edited})
    assert one['content']==edited
    if one['committed_revision']!=one['revision']:
        checked=api(path+'/check','POST',{'expected_revision':one['revision']})
        api(path+'/commit','POST',{'expected_revision':one['revision'],'check_id':checked['id'],'idempotency_key':'v04-canary-sign',
            'acknowledge_insufficient':True,'acknowledgement_reason':'正式验收合成作品，已核对作者改写原句。'})
    two=chapter('再过渡口');long=v2+'/long-memory';api(long+'/index','POST',{})
    hit=api(long+'/search?'+urllib.parse.urlencode({'query':'铜铃系在窗边','chapter':two['number']}))['items'][0]
    doc=api(long+'/documents/'+hit['id']+'?chapter='+str(two['number']))['document']
    assert edited in doc['text'] and doc['reference']['chapter_id']==cid and doc['reference']['revision']==one['revision']
    save(first=cid,second=two['id'],source=doc['reference'],edited=edited)
    print('正式端到端通过', pid, choice['key'], cid, one['revision'])


if __name__=='__main__': trial(Path(sys.argv[1]))
