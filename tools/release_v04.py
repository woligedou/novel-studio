"""本机 v0.4 安装包预检、旧运行时恢复演练及构建切换。"""
import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import launch_studio as launcher


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def tree(folder):
    return {p.relative_to(folder).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.rglob('*') if p.is_file()}


def ro(path):
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)


def backup(src, dest):
    require(not dest.exists(), '目标数据库已存在')
    with closing(ro(src)) as a, closing(sqlite3.connect(dest)) as b:
        a.backup(b)
        require(b.execute('pragma integrity_check').fetchone()[0]=='ok', '数据库完整性检查失败')
        require(not b.execute('pragma foreign_key_check').fetchone(), '外键检查失败')


def logical(path):
    with closing(ro(path)) as c:
        return {name:hashlib.sha256(b''.join(sorted(hashlib.sha256(repr(r).encode()).digest() for r in c.execute('SELECT * FROM "'+name+'"')))).hexdigest()
            for name, in c.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")}


def idle():
    require(not launcher.inspect_listener(8765), '正式端口已启动，请重新核对维护窗口')
    with closing(ro(ROOT/'data/novel_studio.db')) as c:
        for table in ('v2_runs','v2_sample_runs','v2_steward_jobs','v3_creation_jobs','v3_bot_tasks'):
            require(not c.execute('SELECT 1 FROM '+table+" WHERE status='running' LIMIT 1").fetchone(), '发现活动任务')


def prepare(dest, archive):
    old=dest/'rollback'; old.mkdir(exist_ok=False)
    runtime=old/'runtime'; runtime.mkdir()
    with launcher.launch_lock(ROOT/'data'):
        idle()
        state=json.loads((ROOT/'data/launcher-state.json').read_text(encoding='utf-8'))
        with ZipFile(archive) as z:
            for n in z.namelist():
                if n.startswith('novel_studio/') and n.endswith('.py'):
                    target=(runtime/n).resolve(); require(target.is_relative_to(runtime.resolve()),'归档路径越界')
                    target.parent.mkdir(parents=True,exist_ok=True)
                    if n=='novel_studio/v2/change_card.py': shutil.copy2(ROOT/n,target)
                    else: target.write_bytes(z.read(n))
        for n in ('run_backend.py','launch_studio.py'): shutil.copy2(ROOT/n,runtime/n)
        shutil.copytree(ROOT/'vendor', runtime/'vendor',ignore=shutil.ignore_patterns('__pycache__'))
        require(launcher.backend_signature(runtime)[0]==state['signature'], '恢复源码签名与正式运行记录不一致')
        backup(ROOT/'data/novel_studio.db',old/'novel_studio.db')
        require(logical(ROOT/'data/novel_studio.db')==logical(old/'novel_studio.db'),'备份内容不一致')
        shutil.copytree(ROOT/'web/dist',old/'dist'); shutil.copytree(ROOT/'data/memory',old/'memory')
        shutil.copy2(ROOT/'data/launcher-state.json',old/'launcher-state.json')
    rehearsal=dest/'rehearsal'; rehearsal.mkdir(); backup(old/'novel_studio.db',rehearsal/'novel_studio.db')
    shutil.copytree(old/'memory',rehearsal/'memory')
    import subprocess
    code='from novel_studio.service import Service;from pathlib import Path;import sys;s=Service(Path(sys.argv[1]));s.close()'
    subprocess.run([sys.executable,'-c',code,str(rehearsal)],cwd=runtime,check=True)
    require(logical(rehearsal/'novel_studio.db')==logical(old/'novel_studio.db'),'恢复旧程序后作品状态发生变化')
    require(tree(rehearsal/'memory')==tree(old/'memory'), '恢复后记忆文件不一致')
    print('恢复演练通过',len(logical(old/'novel_studio.db')),'张表',state['signature'])


def switch(dest):
    old=dest/'rollback'; source=dest/'dist-final'; web=ROOT/'web'; stage=web/'dist.staged-v04'; previous=web/'dist.pre-v04'
    with launcher.launch_lock(ROOT/'data'):
        idle()
        require(logical(ROOT/'data/novel_studio.db')==logical(old/'novel_studio.db'),'正式数据在维护期间发生变化')
        require(tree(web/'dist')==tree(old/'dist') and tree(ROOT/'data/memory')==tree(old/'memory'),'正式文件已变化')
        require(not previous.exists() and not stage.exists() and (source/'index.html').is_file(),'暂存目录不可用')
        shutil.copytree(source,stage);require(tree(source)==tree(stage),'暂存构建校验失败')
        (web/'dist').rename(previous)
        try: stage.rename(web/'dist')
        except BaseException:
            previous.rename(web/'dist');raise
    server=launcher.ensure_running(root=ROOT,data_dir=ROOT/'data',confirm=lambda:False)
    require(launcher.probe('http://127.0.0.1:8765/api/v2/health')[1].get('version')=='0.4.0','正式版本未通过健康检查')
    require(logical(ROOT/'data/novel_studio.db')==logical(old/'novel_studio.db'),'正式启动后数据库核对失败')
    print('正式启动通过',server['pid'],launcher.backend_signature(ROOT)[0])


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('mode',choices=['prepare','switch']);p.add_argument('dest',type=Path);p.add_argument('--archive',type=Path)
    args=p.parse_args(); prepare(args.dest.resolve(),args.archive) if args.mode=='prepare' else switch(args.dest.resolve())
