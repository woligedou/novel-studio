"""模型中心：provider 持久化、每节点路由、上游模型发现与真实测试调用。

* provider 响应永不包含 api_key，只返回 has_api_key；
* 首次进入 v0.2 时把旧版 ai_settings 克隆为一个 provider（不动旧表）；
* 只有显式请求才会访问上游；demo 模式返回明确演示结果；
* 路由只允许合同规定的 8 个节点，provider 必须存在。
"""

from __future__ import annotations

import time
from typing import Any

from .. import ai
from ..db import Database
from ..credentials import protect_key, reveal_key
from ..errors import ApiError, ai_not_configured, ai_remote_error, not_found, validation
from ..util import require_bool, require_text, utc_now
from . import prompts, store, upstream
from .graph import NODE_IDS, ROLE_IDS

LEGACY_MARKER = "v2_legacy_ai_cloned"
DEFAULT_TIMEOUT = 300.0
DEFAULT_TEMPERATURE = 0.8
DEMO_MODELS = [
    {"id": "demo-local", "label": "本地确定性演示模型", "demo": True},
    {"id": "demo-review", "label": "本地演示裁判模型（占位）", "demo": True},
]


def _require_float(value: Any, field: str, *, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise validation(f"{field} 必须是数字。", details={"field": field})
    number = float(value)
    if not (minimum <= number <= maximum):
        raise validation(
            f"{field} 必须在 {minimum:g} 到 {maximum:g} 之间。",
            details={"field": field, "minimum": minimum, "maximum": maximum},
        )
    return number


class ProviderService:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------
    def ensure_legacy_clone(self) -> bool:
        if self.db.meta_get(LEGACY_MARKER) == "1":
            return False
        with self.db.read() as conn:
            if conn.execute("SELECT COUNT(*) AS value FROM v2_providers").fetchone()["value"]:
                self.db.meta_set(LEGACY_MARKER, "1")
                return False
            row = conn.execute("SELECT * FROM ai_settings WHERE id = 1").fetchone()
        if row is None or row["mode"] not in {"remote", "demo"}:
            return False
        base_url = (row["base_url"] or "").strip()
        api_key = row["api_key"] or ""
        model = (row["model"] or "").strip()
        if row["mode"] == "remote" and (not base_url or not model or not api_key):
            # 旧配置不完整：不冒险伪造一个可用 provider；留待用户显式创建。
            return False
        if row["mode"] == "demo":
            model = model or "demo-local"
        provider_id = "prv_legacy"
        now = utc_now()
        with self.db.tx() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO v2_providers(id, name, base_url, api_key, protocol, "
                "mode, timeout, temperature, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, 'openai-chat', ?, ?, ?, ?, ?)",
                (
                    provider_id,
                    "旧版 AI 设置",
                    base_url,
                    api_key,
                    row["mode"],
                    DEFAULT_TIMEOUT,
                    DEFAULT_TEMPERATURE,
                    now,
                    now,
                ),
            )
            for node_id in NODE_IDS:
                conn.execute(
                    "INSERT OR IGNORE INTO v2_routes(node_id, provider_id, model, updated_at) "
                    "VALUES(?, ?, ?, ?)",
                    (node_id, provider_id, model, now),
                )
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, '1') "
                "ON CONFLICT(key) DO UPDATE SET value='1'",
                (LEGACY_MARKER,),
            )
        return True

    # ------------------------------------------------------------------
    def list(self) -> dict:
        with self.db.read() as conn:
            rows = conn.execute("SELECT * FROM v2_providers ORDER BY created_at, rowid").fetchall()
            routes = store.routes_payload(conn)
            catalogs = {row["provider_id"]: {"models": store.loads(row["models"], []), "fetched_at": row["fetched_at"]}
                        for row in conn.execute("SELECT * FROM v2_provider_models").fetchall()}
        return {
            "providers": [store.provider_payload(row) for row in rows],
            "routes": routes,
            "model_catalogs": catalogs,
        }

    def _row(self, provider_id: str):
        with self.db.read() as conn:
            row = store.provider_row(conn, provider_id)
        if row is None:
            raise not_found("PROVIDER_NOT_FOUND", "模型 provider 不存在。")
        return {**dict(row), "api_key": reveal_key(row["api_key"])}

    def secret_values(self) -> list[str]:
        with self.db.read() as conn:
            rows = conn.execute("SELECT api_key FROM v2_providers").fetchall()
            legacy = conn.execute("SELECT api_key FROM ai_settings WHERE id = 1").fetchone()
        return [reveal_key(row["api_key"]) for row in [*rows, *([legacy] if legacy else [])] if row["api_key"]]

    def resolve(self, node_id: str) -> dict:
        if node_id not in ROLE_IDS:
            raise validation("未知运行节点。", details={"field": "node_id"})
        with self.db.read() as conn:
            route = store.route_row(conn, node_id)
            if route is None:
                raise ai_not_configured(
                    f"节点 {node_id} 尚未配置模型路由。",
                    details={"field": "node_id", "node_id": node_id},
                )
            provider = store.provider_row(conn, route["provider_id"])
        if provider is None:
            raise ai_not_configured(
                f"节点 {node_id} 的路由指向不存在的 provider。",
                details={"field": "node_id", "node_id": node_id},
            )
        return {
            "provider_id": provider["id"],
            "provider_name": provider["name"],
            "base_url": provider["base_url"],
            "api_key": reveal_key(provider["api_key"]),
            "mode": provider["mode"],
            "protocol": provider["protocol"],
            "timeout": float(provider["timeout"]),
            "temperature": float(provider["temperature"]),
            "model": route["model"],
        }

    # ------------------------------------------------------------------
    def create(self, body: dict) -> dict:
        name = require_text(body.get("name"), "name", max_length=120, allow_empty=False).strip()
        protocol = (body.get("protocol") or "openai-chat").strip().lower()
        upstream.validate_protocol(protocol)
        mode = (body.get("mode") or "remote").strip().lower()
        if mode not in {"remote", "demo"}:
            raise validation("mode 必须是 remote 或 demo。", details={"field": "mode"})
        base_url = upstream.normalize_base_url(body.get("base_url") or "")
        if mode == "remote" and not base_url:
            raise validation("remote provider 必须填写 base_url。", details={"field": "base_url"})
        api_key = require_text(
            body.get("api_key"), "api_key", max_length=10000, allow_none=True
        ).strip()
        timeout = _require_float(
            body.get("timeout", DEFAULT_TIMEOUT), "timeout", minimum=1, maximum=600
        )
        temperature = _require_float(
            body.get("temperature", DEFAULT_TEMPERATURE),
            "temperature",
            minimum=0,
            maximum=2,
        )
        provider_id = ai_new_id("prv")
        now = utc_now()
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO v2_providers(id, name, base_url, api_key, protocol, mode, timeout, "
                "temperature, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    provider_id,
                    name,
                    base_url,
                    protect_key(api_key),
                    protocol,
                    mode,
                    timeout,
                    temperature,
                    now,
                    now,
                ),
            )
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, '1') "
                "ON CONFLICT(key) DO UPDATE SET value='1'",
                (LEGACY_MARKER,),
            )
            row = store.provider_row(conn, provider_id)
        return {"provider": store.provider_payload(row)}

    # ------------------------------------------------------------------
    def update(self, provider_id: str, body: dict) -> dict:
        row = self._row(provider_id)
        previous_connection = tuple(row[field] for field in ("base_url", "protocol", "mode", "api_key"))
        name = row["name"]
        if "name" in body:
            name = require_text(
                body.get("name"), "name", max_length=120, allow_empty=False
            ).strip()
        protocol = row["protocol"]
        if "protocol" in body:
            protocol = str(body.get("protocol") or "").strip().lower()
            upstream.validate_protocol(protocol)
        mode = row["mode"]
        if "mode" in body:
            mode = str(body.get("mode") or "").strip().lower()
            if mode not in {"remote", "demo"}:
                raise validation("mode 必须是 remote 或 demo。", details={"field": "mode"})
        base_url = row["base_url"]
        if "base_url" in body:
            base_url = upstream.normalize_base_url(body.get("base_url") or "")
        if mode == "remote" and not base_url:
            raise validation("remote provider 必须填写 base_url。", details={"field": "base_url"})
        api_key = row["api_key"]
        if require_bool(body.get("clear_key"), "clear_key", default=False):
            api_key = ""
        elif "api_key" in body and body.get("api_key") not in (None, ""):
            api_key = require_text(
                body.get("api_key"), "api_key", max_length=10000, allow_empty=False
            ).strip()
        timeout = row["timeout"]
        if "timeout" in body:
            timeout = _require_float(
                body.get("timeout"), "timeout", minimum=1, maximum=600
            )
        temperature = row["temperature"]
        if "temperature" in body:
            temperature = _require_float(
                body.get("temperature"), "temperature", minimum=0, maximum=2
            )
        now = utc_now()
        with self.db.tx() as conn:
            if store.provider_row(conn, provider_id) is None:
                raise not_found("PROVIDER_NOT_FOUND", "接入已删除。")
            conn.execute(
                "UPDATE v2_providers SET name=?, base_url=?, api_key=?, protocol=?, mode=?, "
                "timeout=?, temperature=?, updated_at=? WHERE id=?",
                (
                    name,
                    base_url,
                    protect_key(api_key),
                    protocol,
                    mode,
                    timeout,
                    temperature,
                    now,
                    provider_id,
                ),
            )
            row = store.provider_row(conn, provider_id)
            if (row["base_url"], row["protocol"], row["mode"], reveal_key(row["api_key"])) != previous_connection:
                conn.execute("DELETE FROM v2_provider_models WHERE provider_id = ?", (provider_id,))
        return {"provider": store.provider_payload(row)}

    def delete(self, provider_id: str, body: dict) -> dict:
        if not require_bool(body.get("confirm"), "confirm", default=False):
            raise validation("删除接入需要明确确认。", details={"field": "confirm"})
        with self.db.tx() as conn:
            if store.provider_row(conn, provider_id) is None:
                raise not_found("PROVIDER_NOT_FOUND", "接入不存在或已删除。")
            # Do not break current or later nodes of an in-flight sequence.
            if any(conn.execute(f"SELECT 1 FROM {table} WHERE status = 'running' LIMIT 1").fetchone()
                   for table in ("v2_runs", "v2_sample_runs", "v2_steward_jobs", "v3_creation_jobs", "v3_bot_tasks")):
                raise ApiError("PROVIDER_IN_USE", "有生成任务正在运行，请停止或等待任务结束后再删除接入。", status=409)
            routes = [row["node_id"] for row in conn.execute("SELECT node_id FROM v2_routes WHERE provider_id = ?", (provider_id,))]
            conn.execute("DELETE FROM v2_routes WHERE provider_id = ?", (provider_id,))
            conn.execute("DELETE FROM v2_provider_models WHERE provider_id = ?", (provider_id,))
            conn.execute("DELETE FROM v2_providers WHERE id = ?", (provider_id,))
            # A deleted final provider must not be silently re-cloned at restart.
            conn.execute("INSERT INTO meta(key,value) VALUES(?, '1') ON CONFLICT(key) DO UPDATE SET value='1'", (LEGACY_MARKER,))
        return {"deleted": True, "provider_id": provider_id, "cleared_nodes": routes}

    # ------------------------------------------------------------------
    def list_models(self, provider_id: str) -> dict:
        row = self._row(provider_id)
        if row["mode"] == "demo":
            result = {"models": DEMO_MODELS, "demo": True}
        else:
            if not row["base_url"]:
                raise ai_not_configured("该 provider 尚未填写 base_url。")
            if not row["api_key"]:
                raise ai_not_configured("该 provider 尚未配置 API Key，未发起网络请求。")
            result = upstream.list_models(
                base_url=row["base_url"], api_key=row["api_key"],
                timeout=min(float(row["timeout"]), 30.0), protocol=row["protocol"],
            )
        fetched_at = utc_now()
        with self.db.tx() as conn:
            latest = store.provider_row(conn, provider_id)
            if latest is None:
                raise not_found("PROVIDER_NOT_FOUND", "接入已删除，未保存模型列表。")
            if any(latest[field] != row[field] for field in ("base_url", "protocol", "mode")) or reveal_key(latest["api_key"]) != row["api_key"]:
                raise validation("接入设置已变化，请重新获取模型列表。")
            conn.execute(
                "INSERT INTO v2_provider_models(provider_id, models, fetched_at) VALUES(?, ?, ?) "
                "ON CONFLICT(provider_id) DO UPDATE SET models=excluded.models, fetched_at=excluded.fetched_at",
                (provider_id, store.dumps(result["models"]), fetched_at),
            )
        result.update({"demo": row["mode"] == "demo", "provider_id": provider_id, "fetched_at": fetched_at})
        return result

    def test(self, provider_id: str, body: dict) -> dict:
        row = self._row(provider_id)
        model = require_text(
            body.get("model"), "model", max_length=200, allow_empty=False
        ).strip()
        if row["mode"] == "demo":
            return {
                "ok": True,
                "output": f"{ai.DEMO_HEADER}\n演示连接测试：{model}（未调用网络）。\n{ai.DEMO_FOOTER}",
                "elapsed_seconds": 0.0,
                "demo": True,
                "model": model,
            }
        if not row["base_url"]:
            raise ai_not_configured("该 provider 尚未填写 base_url。")
        if not row["api_key"]:
            raise ai_not_configured("该 provider 尚未配置 API Key，未发起网络请求。")
        timeout = min(float(row["timeout"]), 60.0)
        started = time.monotonic()
        result = upstream.chat_completion(
            base_url=row["base_url"],
            api_key=row["api_key"],
            model=model,
            system_prompt="你是连通性测试助手。",
            prompt="只回复 OK。",
            timeout=timeout,
            temperature=0.0,
            protocol=row["protocol"],
        )
        return {
            "ok": True,
            "output": prompts.redact_text(result["content"], self.secret_values() + [row["api_key"]]),
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "demo": False,
            "model": prompts.redact_text(result.get("model") or model, self.secret_values() + [row["api_key"]]),
            "usage": result.get("usage"),
        }

    # ------------------------------------------------------------------
    def routes(self) -> dict:
        with self.db.read() as conn:
            return {"routes": store.routes_payload(conn)}

    def put_routes(self, body: dict) -> dict:
        replace = require_bool(body.get("replace"), "replace", default=False)
        routes_value = body.get("routes")
        if not isinstance(routes_value, dict):
            raise validation("routes 必须是对象。", details={"field": "routes"})
        unknown = sorted(set(routes_value) - set(ROLE_IDS))
        if unknown:
            raise validation(
                "routes 含未知节点。", details={"field": "routes", "unknown": unknown}
            )
        cleaned: dict[str, dict] = {}
        with self.db.read() as conn:
            for node_id, route in routes_value.items():
                if not isinstance(route, dict):
                    raise validation(
                        f"routes.{node_id} 必须是对象。", details={"field": "routes"}
                    )
                provider_id = require_text(
                    route.get("provider_id"),
                    f"routes.{node_id}.provider_id",
                    max_length=200,
                    allow_empty=False,
                ).strip()
                model = require_text(
                    route.get("model"),
                    f"routes.{node_id}.model",
                    max_length=200,
                    allow_empty=False,
                ).strip()
                if store.provider_row(conn, provider_id) is None:
                    raise validation(
                        f"routes.{node_id} 指向不存在的 provider。",
                        details={"field": "routes", "node_id": node_id},
                    )
                cleaned[node_id] = {"provider_id": provider_id, "model": model}
        now = utc_now()
        with self.db.tx() as conn:
            if any(store.provider_row(conn, route["provider_id"]) is None for route in cleaned.values()):
                raise validation("接入已被删除，请刷新模型分配。")
            if replace:
                conn.execute("DELETE FROM v2_routes")
            for node_id, route in cleaned.items():
                conn.execute(
                    "INSERT INTO v2_routes(node_id, provider_id, model, updated_at) "
                    "VALUES(?, ?, ?, ?) ON CONFLICT(node_id) DO UPDATE SET "
                    "provider_id=excluded.provider_id, model=excluded.model, "
                    "updated_at=excluded.updated_at",
                    (node_id, route["provider_id"], route["model"], now),
                )
            routes = store.routes_payload(conn)
        return {"routes": routes}


def ai_new_id(prefix: str) -> str:
    from ..util import new_id

    return new_id(prefix)
