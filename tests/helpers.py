"""测试公共设施：临时数据目录 + 真 HTTP 服务夹具。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import unittest
import uuid
from unittest import mock
from http.client import HTTPConnection
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from novel_studio import seed  # noqa: E402
from novel_studio.http_api import App  # noqa: E402
from novel_studio.server import create_server  # noqa: E402
from novel_studio.service import Service  # noqa: E402


def design_fixture():
    from novel_studio.v2.creation_contract import DESIGN_MODULES
    return dict(characters=[dict(profile_id=None,name='药师',modules=dict(zip(DESIGN_MODULES,
        ['守约与救人相冲突','行医者','低声慢语','诊脉耗神','欠船主一诺','候选：拒绝交易','设计信物：旧药囊'])))],
        constraints='不得擅改既往',conflicts='无',world_handoff='核对诊脉代价',book_handoff='安排选择而非既成经历')


def classified_entry(entry, kind):
    person = entry["holder"] != "author"
    return entry | {"semantics":dict(nature="cognition" if person else "objective",
        established="opening_background" if kind=="initial" else "narrated_event",
        disclosed="author_setting" if kind=="initial" else "source_chapter",
        acquired=("by_opening" if kind=="initial" else "in_source") if person else None,
        channel="资料明示" if person else "", subjects=[entry["holder"]] if person else [], module=None)}


def prepare_memory(memory):
    """旧业务测试的本地真实读取；仅用于不测试工具协议的夹具。"""
    catalog = memory.execute('memory.rules', {})
    for rid in catalog.get('required_ids', []):
        offset = 0
        while True:
            result = memory.execute('memory.read', {'ids': [rid], 'offset': offset, 'limit': 8000})
            offset = result['items'][0].get('next_offset')
            if offset is None:
                break
    if 'history' in memory.required:
        with memory.db.read() as conn:
            rows = [r for r in memory.records(conn) if r['kind'] in {'chapter', 'knowledge', 'work', 'setting'}]
        memory.execute('memory.search', {'scope': 'history', 'query': rows[0]['title'] if rows else '无历史记录'})
    if 'characters' in memory.required:
        offset = 0
        while True:
            result = memory.execute('memory.character_state', {'offset': offset})
            offset = result.get('next_offset')
            if offset is None:
                break
    if memory.missing():
        raise AssertionError(f'本地测试记忆未覆盖: {memory.missing()}')


def prepared_memory_factory(original):
    def create(*args, **kwargs):
        memory = original(*args, **kwargs)
        prepare_memory(memory)
        return memory
    return create


def legacy_mock_runtime(real_complete, **kwargs):
    # 旧业务用例 mock 普通生成入口；协议/网络用例未 mock 时仍运行真实工具循环。
    from novel_studio.v2 import upstream
    if not isinstance(upstream.chat_completion, mock.Mock):
        return real_complete(**kwargs)
    memory = kwargs['memory']
    prepare_memory(memory)
    if kwargs.get('on_request'):
        kwargs['on_request'](0)
    route = kwargs['route']
    return upstream.chat_completion(
        base_url=route['base_url'], api_key=route['api_key'], model=route['model'], protocol=route['protocol'],
        system_prompt=kwargs['system_prompt'], prompt=kwargs['prompt'], timeout=kwargs.get('timeout'),
        temperature=route['temperature'], on_progress=kwargs.get('on_progress'), cancelled=kwargs.get('cancelled'),
        max_output_tokens=kwargs.get('max_output_tokens', 0),
    )


def make_temp_dir() -> Path:
    """在仓库目录下创建临时目录。

    不能用 tempfile.mkdtemp：它在 Windows 上以 0o700 调 mkdir，会被宿主沙箱
    的 ACL 策略变成当前用户不可再访问的目录（sqlite 也打不开）。这里用带随机
    后缀的普通目录，默认继承父目录权限，做法与 vendor/memory_vault/tests 一致。
    """
    path = REPO_ROOT / f".nstest-{uuid.uuid4().hex[:12]}"
    path.mkdir()
    return path


def remove_tree(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


class DemoTestCase(unittest.TestCase):
    """每个测试一个有演示工程的全新数据目录。"""

    seed_demo = True
    ai_timeout = 20.0

    def setUp(self) -> None:
        from novel_studio.v2 import agent_runtime
        original_runtime = agent_runtime.complete
        runtime_patch = mock.patch.object(agent_runtime, 'complete', side_effect=lambda **kw: legacy_mock_runtime(original_runtime, **kw))
        runtime_patch.start()
        self.addCleanup(runtime_patch.stop)
        self.data_dir = make_temp_dir()
        self.service = Service(self.data_dir, ai_timeout=self.ai_timeout)
        if self.seed_demo:
            self.assertTrue(seed.seed_if_empty(self.service.db, self.data_dir))
        bootstrap = self.service.bootstrap()
        self.pid = bootstrap["active_project_id"]
        self.project = None if self.pid is None else self.service.get_project(self.pid)["project"]

    def tearDown(self) -> None:
        self.service.close()
        remove_tree(self.data_dir)

    # ------------------------------------------------------------------
    def chapters(self, project_id: str | None = None) -> list[dict]:
        data = self.service.get_project(project_id or self.pid)
        return data["chapters"]

    def chapter(self, number: int = 1, project_id: str | None = None) -> dict:
        for item in self.chapters(project_id):
            if item["number"] == number:
                return item
        raise AssertionError(f"第{number}章不存在")

    def fresh_chapter(self, number: int = 1) -> dict:
        return self.service.get_chapter(self.pid, self.chapter(number)["id"])["chapter"]

    def check(self, number: int = 1, **payload) -> dict:
        chapter = self.fresh_chapter(number)
        body = {"expected_revision": chapter["revision"], **payload}
        return self.service.check_chapter(self.pid, chapter["id"], body)

    def commit_payload(self, number: int, check: dict, key: str, **extra) -> dict:
        chapter = self.fresh_chapter(number)
        return {
            "expected_revision": chapter["revision"],
            "check_id": check["id"],
            "idempotency_key": key,
            "acknowledge_insufficient": False,
            "acknowledgement_reason": "",
            **extra,
        }


class HttpTestCase(DemoTestCase):
    """在随机端口上启动真实 ThreadingHTTPServer。"""

    web_dist: Path | None = None

    def setUp(self) -> None:
        super().setUp()
        self._start_server(self.web_dist)

    def _start_server(self, web_dist: Path | None) -> None:
        self.app = App(self.service, web_dist=web_dist)
        self.server = create_server("127.0.0.1", 0, self.app, allow_fallback=False)
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        super().tearDown()

    # ------------------------------------------------------------------
    def request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        request_headers = {"Host": f"127.0.0.1:{self.port}"}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        if headers:
            request_headers.update(headers)
        try:
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            raw = response.read()
            response_headers = {key.lower(): value for key, value in response.getheaders()}
            return response.status, response_headers, raw
        finally:
            connection.close()

    def json_request(self, method: str, path: str, payload: dict | None = None, **kwargs):
        status, headers, raw = self.request(method, path, payload, **kwargs)
        data = json.loads(raw.decode("utf-8")) if raw else None
        return status, headers, data
