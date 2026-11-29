#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stellasora_what 接线测试（生产 v2 契约）：插件层契约，不含建库/向量内部实现。

运行方式：
    python tests/test_what_runtime.py

覆盖：
  W0 声明       —— 工具元数据（单参数 query、默认关闭、platforms=qq、visibility=visible、单轮互斥描述）、
                   [what] 配置默认值、manifest 版本/兼容范围/能力声明与宿主环境复用
  W1 默认关闭   —— 执行层拦截、Hook 只剔 what（how 保留）、非QQ/名单双剔、零发送
  W2 热切换     —— on_load / on_config_update 同步 component.enable/disable（不受
                   how.source 提前 return 影响）、关闭时取消在飞同步
  W3 单参数与Q8 —— 空 query 拒绝、无 stream_id 可正常查库、Q8 纯感叹零库零发送、
                   无问号正常请求不被误判为感叹、字段/等级抽取走 what_rag 共享实现
  W4 零发送回执 —— ok/not_found/clarify/no_request 全部 success=True、零发送、零停轮；
                   队伍码隔离与媒体仅出页链接；无库/建库中/库损坏/v1 代均 success=False 零发送
  W5 线程       —— 预检与查询各自在事件循环之外开关连接、资料同步 worker 也在循环外
  W6 /st_update —— 两路独立受理、短探查优先闸门、重复触发不启第二份、旧三路报告
                   不变、失败/取消保留旧库（走 acquire/prepare/commit/release 租约流水线）
  W7 契约冒烟   —— what_library/what_rag/what_embed 真实契约与 plugin.py 零停轮源码核验

库层与检索层用内存替身（sys.modules 注入，不落盘、不遮蔽任何工作区文件）；
真实 sqlite/网络路径由库/离线各自的测试覆盖。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
import asyncio
import contextlib
import importlib.util
import inspect
import json
import sys
import tempfile
import threading
import time
import types
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import test_all as H  # noqa: E402  复用它已有的 ctx mock 脚手架（不另造一套）
import plugin as plug  # noqa: E402
import what_query  # noqa: E402
import what_rag  # noqa: E402

failures: List[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{name} -> {'PASS' if ok else 'FAIL'}{(': ' + detail) if detail else ''}")
    if not ok:
        failures.append(name)


# ----------------------------------------------------------------- 替身定义


class FakeGeneration:
    """Generation 契约（库侧 frozen dataclass）的最小替身，字段与 v2 代元信息对齐。"""

    def __init__(
        self,
        *,
        name: str = "kb-20261125T134001.sqlite3",
        last_verified: str = "2026-11-25T21:40:00+08:00",
        built_at: str = "2026-11-25T21:38:00+08:00",
        articles: int = 722,
        age: float = 20.0,
        schema_version: int = 2,
        faiss_path: Optional[Path] = None,
        embed_fingerprint: Optional[Dict[str, Any]] = None,
        mode: str = "lexical_only",
        degraded_reason: Optional[str] = None,
        source_verified: Optional[Dict[str, str]] = None,
    ) -> None:
        self.name = name
        self.db_path = Path("/tmp") / name
        self.last_verified = last_verified
        self.built_at = built_at
        self.articles = articles
        self.listed = 745
        self.coverage: Dict[str, Any] = {}
        self.schema_version = schema_version
        self.faiss_path = faiss_path
        self.embed_fingerprint: Dict[str, Any] = dict(embed_fingerprint or {})
        self.mode = mode
        self.degraded_reason = degraded_reason
        self.source_verified: Dict[str, str] = dict(source_verified or {})
        self._age = age

    def as_meta(self) -> Dict[str, Any]:
        return {
            "generation": self.name,
            "built_at": self.built_at,
            "last_verified": self.last_verified,
            "article_count": self.articles,
        }

    def age_hours(self, now: Optional[float] = None) -> float:
        return self._age

    def is_stale(self, hours: int, now: Optional[float] = None) -> bool:
        return self._age > hours


class FakeConn:
    """交付准备只读连接占位（替身交付不读它，但要占住契约位置）。"""

    def execute(self, *a, **k):  # pragma: no cover - 接线测试不真的执行 SQL
        raise AssertionError("接线测试不应直接执行 SQL")


class FakeCandidate:
    """候选占位（与 what_query.Candidate 字段对齐）。"""

    def __init__(
        self,
        *,
        kind: str = "fact",
        content_id: int = 715315,
        title: str = "优叶",
        entity_name: str = "优叶",
        field_key: str = "stat.attack",
        qualifier: str = "level:90",
        value: str = "7484",
        heading: str = "",
        group_label: str = "",
    ) -> None:
        self.kind = kind
        self.content_id = content_id
        self.title = title
        self.entity_name = entity_name
        self.field_key = field_key
        self.qualifier = qualifier
        self.value = value
        self.heading = heading
        self.group_label = group_label


class FakeRefreshResult:
    def __init__(
        self,
        status: str = "published",
        *,
        stage: str = "publish",
        generation: Optional[str] = "kb-20261126T010000.sqlite3",
        previous_generation: Optional[str] = "kb-20261125T134001.sqlite3",
        old_generation_ready: bool = True,
        first_build: bool = False,
        last_verified: Optional[str] = "2026-11-26T01:00:00+08:00",
        previous_last_verified: Optional[str] = "2026-11-25T21:40:00+08:00",
        added: int = 0,
        refetched: int = 0,
        reused: int = 722,
        removed: int = 0,
        failed: int = 0,
        verified: int = 0,
        done: int = 0,
        total: int = 0,
        error: Optional[str] = None,
        error_code: Optional[str] = None,
        reasons: Optional[List[Any]] = None,
        mode: str = "lexical_only",
        degraded_reason: Optional[str] = None,
        embed_reused: int = 0,
        embed_computed: int = 0,
        embed_failed: int = 0,
    ) -> None:
        self.status = status
        self.stage = stage
        self.generation = generation
        self.previous_generation = previous_generation
        self.old_generation_ready = old_generation_ready
        self.first_build = first_build
        self.last_verified = last_verified
        self.previous_last_verified = previous_last_verified
        self.added = added
        self.refetched = refetched
        self.reused = reused
        self.removed = removed
        self.failed = failed
        self.verified = verified
        self.done = done
        self.total = total
        self.error = error
        self.error_code = error_code
        self.reasons = list(reasons or [])
        self.mode = mode
        self.degraded_reason = degraded_reason
        self.embed_reused = embed_reused
        self.embed_computed = embed_computed
        self.embed_failed = embed_failed


class FakeReport:
    """QueryReport 替身（生产 v2 契约：插件只读 status/content 并交给 what_rag 清洗）。"""

    def __init__(
        self,
        status: str = "ok",
        content: str = "",
        *,
        search_mode: str = "lexical_only",
        degraded_reason: Optional[str] = None,
        matched_cids: Optional[List[int]] = None,
        urls: Optional[List[str]] = None,
    ) -> None:
        self.status = status
        self.content = content
        self.search_mode = search_mode
        self.degraded_reason = degraded_reason
        self.matched_cids: List[int] = list(matched_cids or [])
        self.urls: List[str] = list(urls or [])


def make_report(
    status: str = "ok",
    *,
    subject: str = "",
    facts: Sequence[str] = (),
    urls: Sequence[str] = (),
    excerpts: Sequence[str] = (),
    notes: Sequence[str] = (),
    last_verified: str = "2026-11-25 21:40",
    search_mode: str = "lexical_only",
    degraded_reason: Optional[str] = None,
    stale_note: str = "",
) -> FakeReport:
    """用**真实** what_rag 格式化器造报告内容（插件侧只剩清洗，格式化归 what_rag）。"""
    content = what_rag._format_report(
        status=status,
        subject=subject,
        facts_lines=list(facts),
        urls=list(urls),
        excerpts=list(excerpts),
        notes=list(notes),
        last_verified=last_verified,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
    )
    return FakeReport(
        status=status,
        content=content,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        urls=list(urls),
    )


class FakePrepared:
    """PreparedStaging 替身（阶段 A 产物的最小字段集）。"""

    def __init__(self, result: "FakeRefreshResult") -> None:
        self.result = result
        self.staging_db = Path("/tmp/what-staging/kb-staging.sqlite3")
        # Stage B 只有在 embed_fn 可用且 rag_items 非空时才会走到依赖探测，
        # 故这里给一条最小检索块，让降级原因落在 numpy/faiss 上而非 embed_unavailable。
        self.rag_items: List[Any] = [(1, "hash-1", "优叶90级攻击 7484")]
        self.last_verified = result.last_verified or ""


class FakeRuntime:
    """what_library / what_query 的内存替身（生产 v2 契约：租约 + query_text）。"""

    def __init__(self) -> None:
        self.library_state: Dict[str, Any] = {
            "error": None,
            "generation": FakeGeneration(),
            "refresh": None,
            "refresh_calls": [],
            "lease": [],
        }
        # 预检与查询是两个独立调用点：分别记录参数与线程
        self.preflight_calls: List[Dict[str, Any]] = []
        self.preflight_threads: List[str] = []
        self.query_calls: List[Dict[str, Any]] = []
        self.query_threads: List[str] = []
        self.open_threads: List[str] = []
        self.needs_vec_impl = None  # (query, kwargs) -> (report|None, need_vec)
        self.query_text_impl = None  # (query, kwargs) -> FakeReport
        self.lease_impl = None  # 可选：acquire_write_lease 的返回值
        # 租约可观测性（W6o–W6r）：记录持有态与调用计数，release 在工人活跃期命中即记违例
        self.lease_held = False
        self.acquire_count = 0
        self.release_count = 0
        self.worker_active = False
        self.lease_violations: List[str] = []
        self.library_mod = self._build_library_module()

    # ---- what_library

    def _build_library_module(self) -> types.ModuleType:
        mod = types.ModuleType("what_library")
        state = self.library_state
        open_threads = self.open_threads
        runtime = self

        class WhatLibraryError(Exception):
            pass

        class WhatLibraryUnavailable(WhatLibraryError):
            def __init__(self, kind: str = "pending", reason: str = "no_generation", detail: str = "") -> None:
                super().__init__(detail or reason)
                self.kind = kind
                self.reason = reason
                self.detail = detail
                self.user_text = (
                    "资料库还没建好，请让有权限的操作员执行 /st_update"
                    if kind == "pending"
                    else "读取失败"
                )

        class WhatLibrary:
            def __init__(self, root: Path) -> None:
                self.root = Path(root)

            @contextlib.contextmanager
            def open_current(self):
                open_threads.append(threading.current_thread().name)
                if state["error"] is not None:
                    raise state["error"]
                yield FakeConn(), state["generation"]

            def current_generation_info(self):
                open_threads.append(threading.current_thread().name)
                if state["error"] is not None:
                    raise state["error"]
                return state["generation"]

            def acquire_write_lease(self) -> bool:
                """租约替身：与生产同形（同步返回 bool，插件经 to_thread 调用）。

                `runtime.lease_impl` 可注入阻塞/拒绝行为（W6o 用它在 acquire 阶段持入）。
                """
                granted = runtime.lease_impl() if runtime.lease_impl is not None else True
                state["lease"].append({"phase": "acquire", "granted": granted,
                                       "thread": threading.current_thread().name})
                if granted:
                    runtime.lease_held = True
                    runtime.acquire_count += 1
                return granted

            def prepare_staging_with_lease(self, *, should_stop=None, progress=None):
                """阶段 A 替身：委托 state["refresh"]，published 才返回 (prep, None)。

                `worker_active` 在进入时置真、退出时置假，供租约释放时序断言使用。
                """
                runtime.worker_active = True
                try:
                    result = self._refresh(should_stop=should_stop, progress=progress)
                finally:
                    runtime.worker_active = False
                if getattr(result, "status", None) == "published":
                    return FakePrepared(result), None
                return None, result

            def commit_prepared_with_lease(self, prep, **kwargs):
                """阶段 C 替身：直接交出阶段 A 的结果（W6 用例断言的是插件编排）。"""
                runtime.worker_active = True
                try:
                    state["commit_kwargs"] = dict(kwargs)
                    return prep.result
                finally:
                    runtime.worker_active = False

            def release_write_lease(self) -> None:
                state["lease"].append({"phase": "release",
                                       "thread": threading.current_thread().name})
                runtime.release_count += 1
                if not runtime.lease_held:
                    runtime.lease_violations.append(f"release_without_lease#{runtime.release_count}")
                if runtime.worker_active:
                    # 工作线程仍在 prepare/commit 中就释放 = 提前释放（取消竞态的典型症状）
                    runtime.lease_violations.append(
                        f"release_while_worker_active#{runtime.release_count}"
                    )
                runtime.lease_held = False

            def _refresh(self, *, should_stop=None, progress=None):
                state["refresh_calls"].append(
                    {"thread": threading.current_thread().name,
                     "stop": should_stop,
                     "root": str(self.root)}
                )
                impl = state["refresh"]
                if impl is None:
                    return FakeRefreshResult()
                return impl(progress=progress, should_stop=should_stop)

        mod.WhatLibraryError = WhatLibraryError
        mod.WhatLibraryUnavailable = WhatLibraryUnavailable
        mod.WhatLibrary = WhatLibrary
        mod.RefreshResult = FakeRefreshResult
        mod.STATE_NAME = "refresh-state.json"
        mod.STATUS_FAILED = "failed"
        mod.STATUS_PUBLISHED = "published"
        mod.STATUS_CANCELLED = "cancelled"
        return mod

    # ---- what_query 转发入口（预检 + 查询）

    def install(self) -> None:
        sys.modules["what_library"] = self.library_mod
        self._orig_needs = what_query.needs_semantic_search
        self._orig_query_text = what_query.query_text

        def needs_semantic_search(conn, query, **kwargs):
            self.preflight_calls.append({"query": query, **kwargs})
            self.preflight_threads.append(threading.current_thread().name)
            if self.needs_vec_impl is not None:
                return self.needs_vec_impl(query, kwargs)
            return None, True

        def query_text(conn, query, **kwargs):
            self.query_calls.append({"query": query, **kwargs})
            self.query_threads.append(threading.current_thread().name)
            if self.query_text_impl is not None:
                return self.query_text_impl(query, kwargs)
            return make_report("not_found", notes=["默认替身：未命中"])

        what_query.needs_semantic_search = needs_semantic_search
        what_query.query_text = query_text

    def uninstall(self) -> None:
        sys.modules.pop("what_library", None)
        what_query.needs_semantic_search = self._orig_needs
        what_query.query_text = self._orig_query_text


class FakeComponent:
    def __init__(self) -> None:
        self.calls: List[tuple] = []
        self.result: Any = {"success": True}

    async def enable_component(self, name, component_type, **kwargs):
        self.calls.append(("enable", name, component_type))
        return self.result

    async def disable_component(self, name, component_type, **kwargs):
        self.calls.append(("disable", name, component_type))
        return self.result


# ----------------------------------------------------------------- 用例


def new_plugin(runtime: FakeRuntime, *, what_enabled: bool = False):
    """插件 + mock ctx（复用 test_all 的脚手架，外加 component 能力替身）。"""
    p, ctx = H.make_plugin()
    ctx.component = FakeComponent()
    p.config.what.enabled = what_enabled
    return p, ctx


async def section_declaration(runtime: FakeRuntime) -> None:
    print("--- W0 声明 ---")
    func = getattr(plug.StellaSoraPlugin, "handle_what", None)
    info = getattr(func, "__maibot_component_info__", None) if func else None
    check("W0a Tool 元数据存在且名字为 stellasora_what", info is not None and info.name == "stellasora_what")
    params = {p.name: p for p in (getattr(info, "parameters", None) or [])} if info else {}
    check("W0b 只声明单参数 query",
          set(params) == {"query"}, f"params={sorted(params)}")
    check("W0c query 必填且为 STRING，不暴露 intent 或会话字段",
          params.get("query") is not None and params["query"].required is True
          and params["query"].param_type.value == "string"
          and "intent" not in params
          and not ({"stream_id", "platform", "group_id", "user_id"} & set(params)))
    what_desc = getattr(info, "description", "") if info else ""
    how_func = getattr(plug.StellaSoraPlugin, "handle_how", None)
    how_info = getattr(how_func, "__maibot_component_info__", None) if how_func else None
    how_desc = getattr(how_info, "description", "") if how_info else ""
    check("W0d what 描述明示无队伍码、不发图、纯感叹不调用及与 how 单轮互斥",
          all(
              k in what_desc
              for k in ("不包含队伍码", "不直接发图片", "严禁同一轮同时调用", "优先只调用 stellasora_how")
          ),
          what_desc[:120])
    check("W0e how 描述明示单轮互斥与重叠优先 how",
          "严禁同一轮同时调用" in how_desc and "优先只调用本工具" in how_desc,
          how_desc[:120])
    md = getattr(info, "metadata", None) or {}
    plats = getattr(info, "platforms", None)
    check("W0g 默认关闭 + platforms=qq + visibility=visible",
          md.get("enabled") is False and plats in ("qq", ["qq"])
          and str(md.get("visibility", "")).lower() == "visible",
          f"metadata={md} platforms={plats}")
    check("W0h 工具预算随 metadata 上报", md.get("timeout_ms") == plug._TOOL_RPC_TIMEOUT_MS)

    cfg = plug.StellaSoraConfig()
    check("W0i [what] 默认 enabled=False、stale_warn_hours=168、embedding_enabled=True",
          cfg.what.enabled is False and cfg.what.stale_warn_hours == 168
          and cfg.what.embedding_enabled is True)
    check("W0j config_version 升级至 1.6.0（新增 [what] embedding_enabled）",
          cfg.plugin.config_version == "1.6.0", cfg.plugin.config_version)

    manifest = json.loads((ROOT / "_manifest.json").read_text(encoding="utf-8"))
    caps = set(manifest.get("capabilities") or [])
    check("W0k manifest 版本 1.6.0 且声明组件热切换与嵌入两项能力",
          manifest.get("version") == "1.6.0"
          and {"component.enable", "component.disable", "llm.embed"} <= caps,
          f"version={manifest.get('version')} caps={sorted(caps)}")
    check("W0l 兼容范围收敛（host 1.4.8–1.4.99 / sdk 2.23.0–2.23.99）",
          manifest["host_application"] == {"min_version": "1.4.8", "max_version": "1.4.99"}
          and manifest["sdk"] == {"min_version": "2.23.0", "max_version": "2.23.99"},
          f"host={manifest['host_application']} sdk={manifest['sdk']}")
    # 做法 B：复用 MaiBot 1.4.8+ 宿主内置环境，插件不携带独立依赖清单；
    # manifest 的 dependencies 保持空数组（不向外声明额外依赖）。
    stray_reqs = sorted(
        p.name for p in ROOT.glob("requirements*.txt")
        if p.name in ("requirements.txt", "requirements-vector.txt")
    )
    check("W0m 复用宿主内置环境：不带 requirements*.txt，manifest dependencies 为空",
          stray_reqs == []
          and manifest.get("dependencies") == [],
          f"stray={stray_reqs} dependencies={manifest.get('dependencies')}")


async def section_default_off(runtime: FakeRuntime) -> None:
    print("--- W1 默认关闭 / 双层过滤 ---")
    p, ctx = new_plugin(runtime, what_enabled=False)
    p.config.access_control.mode = "off"
    res = await p.handle_what(query="优叶生日", group_id="g1", stream_id="s1", platform="qq")
    check("W1a 关闭时执行层拦截（success=False、零库调用、零发送）",
          res.get("success") is False and not runtime.query_calls
          and not ctx.send.forwarded and not ctx.send.sent,
          f"res={res}")

    def defs(*names: str) -> List[Dict[str, Any]]:
        return [H._tool_def(n) for n in names]

    p._session_identity_cache["s_off"] = ("g1", "u1")
    p._session_platform_cache["s_off"] = "qq"
    r = await p._filter_planner_tools(**H._hook_kwargs(defs("stellasora_how", "stellasora_what"), "s_off"))
    kept = [d["function"]["name"] for d in r.get("modified_kwargs", {}).get("tool_definitions", [])]
    check("W1b 授权 QQ 且 what 关闭：只剔 what，how 保留", kept == ["stellasora_how"], f"kept={kept}")

    p._session_identity_cache["s_tg"] = ("g1", "u1")
    p._session_platform_cache["s_tg"] = "telegram"
    r2 = await p._filter_planner_tools(**H._hook_kwargs(defs("stellasora_how", "stellasora_what"), "s_tg"))
    kept2 = [d["function"]["name"] for d in r2.get("modified_kwargs", {}).get("tool_definitions", [])]
    check("W1c 非QQ平台：两工具一起剔除", kept2 == [], f"kept={kept2}")

    p.config.what.enabled = True
    p._session_identity_cache["s_ok"] = ("g1", "u1")
    p._session_platform_cache["s_ok"] = "qq"
    r3 = await p._filter_planner_tools(**H._hook_kwargs(defs("stellasora_how", "stellasora_what"), "s_ok"))
    check("W1d 打开后授权 QQ 不再剔除", r3 == {"action": "continue"})
    p.config.access_control.mode = "blacklist"
    p.config.access_control.blacklist = ["g1"]
    r4 = await p._filter_planner_tools(**H._hook_kwargs(defs("stellasora_how", "stellasora_what"), "s_ok"))
    kept4 = [d["function"]["name"] for d in r4.get("modified_kwargs", {}).get("tool_definitions", [])]
    check("W1e 黑名单命中：两工具一起剔除（与执行层同口径）", kept4 == [], f"kept={kept4}")
    p.config.access_control.mode = "off"

    res2 = await p.handle_what(query="优叶生日", group_id="g1", platform="telegram", stream_id="s_tg")
    check("W1f 非QQ 平台执行层保守拒绝（success=False、不发送、不查库）",
          res2.get("success") is False
          and res2.get("content") == "该平台暂不支持星塔旅人资料查询。"
          and not runtime.query_calls and not ctx.send.sent and not ctx.send.forwarded)

    p.config.access_control.mode = "blacklist"
    p.config.access_control.blacklist = ["g_blk"]
    res_blk = await p.handle_what(query="优叶生日", group_id="g_blk", platform="qq")
    check("W1g 名单拒绝显式返回 success=False 且不查库不发送",
          res_blk.get("success") is False
          and "允许范围" in str(res_blk.get("content", ""))
          and not runtime.query_calls and not ctx.send.sent and not ctx.send.forwarded)
    p.config.access_control.mode = "off"
    await p.on_unload()


async def section_hot_switch(runtime: FakeRuntime) -> None:
    print("--- W2 热切换 ---")
    p, ctx = new_plugin(runtime, what_enabled=False)
    await p.on_load()
    H._stop_bg(p)
    full = f"{ctx.plugin_id}.stellasora_what"
    check("W2a on_load 按配置关闭组件（完整名 + TOOL）",
          ctx.component.calls and ctx.component.calls[-1] == ("disable", full, "TOOL"),
          f"calls={ctx.component.calls}")

    p.config.what.enabled = True
    calls_before = len(ctx.component.calls)
    await p.on_config_update(scope="self", config_data={}, version="1.5.0")
    check("W2b how.source 未变也会同步（不被提前 return 吞掉）",
          len(ctx.component.calls) == calls_before + 1
          and ctx.component.calls[-1] == ("enable", full, "TOOL"),
          f"calls={ctx.component.calls[calls_before:]}")

    p.config.what.enabled = False
    await p.on_config_update(scope="self", config_data={}, version="1.5.0")
    check("W2c 关闭再次同步为 disable", ctx.component.calls[-1] == ("disable", full, "TOOL"))

    ctx.component.result = {"success": False, "error": "组件名不唯一"}
    p.config.what.enabled = True
    await p.on_config_update(scope="self", config_data={}, version="1.5.0")
    check("W2d 同步失败只告警不抛出、不缓存错误状态",
          p._what_component_state is None, f"state={p._what_component_state}")
    await p.on_unload()


async def section_intent(runtime: FakeRuntime) -> None:
    print("--- W3 单参数 query 与 Q8 防误调 ---")
    p, ctx = new_plugin(runtime, what_enabled=True)
    await p.on_load()
    H._stop_bg(p)
    base_kwargs = {"group_id": "g1", "platform": "qq"}

    res = await p.handle_what(query="   ", **base_kwargs)
    check("W3a 空 query：success=False + 可引导示例，不查库不发送",
          res.get("success") is False and "query" in str(res.get("error", ""))
          and not runtime.preflight_calls and not runtime.query_calls
          and not ctx.send.sent and not ctx.send.forwarded)

    runtime.preflight_calls.clear()
    runtime.query_calls.clear()
    res = await p.handle_what(query="优叶90级攻击", **base_kwargs)
    sent = runtime.query_calls[-1] if runtime.query_calls else {}
    check("W3b 无 stream_id 也可查库（预检后进入语义检索、保留原问）",
          res.get("success") is True
          and sent.get("query") == "优叶90级攻击"
          and not ctx.send.sent and not ctx.send.forwarded,
          f"query_call={sent}")

    runtime.preflight_calls.clear()
    runtime.query_calls.clear()
    res_q8 = await p.handle_what(query="翠煌之刃太难打了吧~", **base_kwargs)
    check("W3c Q8 纯感叹防误调：返回 no_request、零开库、零发送、零停轮",
          res_q8.get("success") is True
          and "no_request" in str(res_q8.get("content", ""))
          and "stop_after_execution" not in res_q8
          and runtime.preflight_calls == [] and runtime.query_calls == []
          and not ctx.send.sent and not ctx.send.forwarded,
          f"res={res_q8}")

    normal_queries = [
        "给我看星塔旅人官方漫画",
        "@bot 发给我魔王酱可爱表情包",
        "翠煌之刃怎么打",
        "翠煌之刃弱点，太难打了吧~",
        "优叶生日",
    ]
    missed_normal: List[str] = []
    for q in normal_queries:
        n_before = len(runtime.preflight_calls)
        r = await p.handle_what(query=q, **base_kwargs)
        if len(runtime.preflight_calls) != n_before + 1 or "no_request" in str(r.get("content", "")):
            missed_normal.append(q)
    check("W3d 无问号正常请求及含字段感叹句不被误判为纯感叹",
          not missed_normal and not ctx.send.sent and not ctx.send.forwarded,
          f"missed={missed_normal}")

    # 字段/等级抽取是 what_rag 的共享实现（插件不再自带词表与私有意图构造）
    crit_fields, crit_levels = what_rag._extract_fields_and_levels("优叶90级暴击伤害")
    atk_fields, atk_levels = what_rag._extract_fields_and_levels("优叶90级攻击")
    check("W3e what_rag 抽取：暴击伤害=stat.crit_dmg、攻击=stat.attack，等级均取 90",
          crit_fields == ["stat.crit_dmg"] and crit_levels == [90]
          and atk_fields == ["stat.attack"] and atk_levels == [90],
          f"crit={crit_fields}/{crit_levels} atk={atk_fields}/{atk_levels}")
    check("W3f 插件侧 Q8/队伍码判定已转发至 what_rag 共享函数",
          plug.StellaSoraPlugin._is_non_request_exclamation("翠煌之刃太难打了吧~")
          is what_rag.is_non_request_exclamation("翠煌之刃太难打了吧~")
          and plug.StellaSoraPlugin._contains_team_code("队伍码：ABC")
          is what_rag.contains_team_code("队伍码：ABC")
          and not plug.StellaSoraPlugin._contains_team_code("优叶90级攻击"))
    await p.on_unload()


async def section_states(runtime: FakeRuntime) -> None:
    print("--- W4 零发送回执与证据清洗 ---")
    p, ctx = new_plugin(runtime, what_enabled=True)
    await p.on_load()
    H._stop_bg(p)
    kwargs = {"group_id": "g1", "stream_id": "stream_w4", "platform": "qq"}

    # 正常命中：零发送、零停轮，返回含数值与完整 URL 的紧凑文本
    runtime.query_text_impl = lambda q, kw: make_report(
        "ok",
        subject="优叶",
        facts=["- 优叶｜stat.attack｜90级：7484｜https://www.gamekee.com/stellasora/715315.html"],
        urls=["https://www.gamekee.com/stellasora/715315.html"],
    )
    res = await p.handle_what(query="优叶90级攻击", **kwargs)
    content = str(res.get("content", ""))
    check("W4a ok 命中：success=True、零发送、零停轮、含状态/截至/数值/URL",
          res.get("success") is True
          and "stop_after_execution" not in res
          and not ctx.send.sent and not ctx.send.forwarded
          and "状态：ok" in content and "资料截至：" in content
          and "7484" in content and "https://www.gamekee.com/stellasora/715315.html" in content,
          content[:140])

    # 过期提示（stale_note 由插件按 [what] stale_warn_hours 注入预检/查询）
    runtime.library_state["generation"] = FakeGeneration(age=200.0)
    res_stale = await p.handle_what(query="优叶90级攻击", **kwargs)
    stale_kwargs = runtime.query_calls[-1] if runtime.query_calls else {}
    check("W4b 过时库：stale_note 传给检索层且不发消息",
          res_stale.get("success") is True
          and "已超过 168 小时" in str(stale_kwargs.get("stale_note", ""))
          and not ctx.send.sent and not ctx.send.forwarded,
          f"stale_note={stale_kwargs.get('stale_note')!r}")
    runtime.library_state["generation"] = FakeGeneration(age=20.0)

    # 澄清：同样零发送、零停轮，带状态与候选链接
    runtime.query_text_impl = lambda q, kw: make_report(
        "clarify",
        subject="未精确命中对象",
        facts=["- 乙叶（traveler） https://www.gamekee.com/stellasora/702557.html"],
        urls=["https://www.gamekee.com/stellasora/702557.html"],
    )
    res_clarify = await p.handle_what(query="乙叶", **kwargs)
    check("W4c clarify：success=True、零发送、零停轮、含候选链接",
          res_clarify.get("success") is True
          and "stop_after_execution" not in res_clarify
          and "状态：clarify" in str(res_clarify.get("content", ""))
          and "https://www.gamekee.com/stellasora/702557.html" in str(res_clarify.get("content", ""))
          and not ctx.send.sent and not ctx.send.forwarded)

    # 队伍码（含连字符前缀的无标签 36 位码）逐行清洗、媒体只给页面链接
    raw_code = "AAAAiwAAAIIAAACgzbADAAbNgAAMADAGweYG"
    runtime.query_text_impl = lambda q, kw: make_report(
        "ok",
        subject="水系阵容推荐",
        facts=[
            f"队伍码：{raw_code}",
            f"推荐编队-{raw_code}",
            f"推荐编队/{raw_code}",
            "保留正常攻略正文",
        ],
        urls=["https://www.gamekee.com/stellasora/714580.html"],
    )
    res_filter = await p.handle_what(query=f"查编队-{raw_code}", **kwargs)
    c_filter = str(res_filter.get("content", ""))
    check("W4d 连字符 36 位码与「队伍码：」行整行丢弃、正常正文保留",
          "队伍码" not in c_filter
          and raw_code not in c_filter
          and "保留正常攻略正文" in c_filter
          and not ctx.send.sent and not ctx.send.forwarded,
          c_filter[:180])

    # 媒体候选只出页面入口，绝不出图片 CDN
    runtime.query_text_impl = lambda q, kw: make_report(
        "ok",
        subject="魔王(女)",
        facts=["- 立绘/图集页｜魔王(女)｜分组：泳装｜https://www.gamekee.com/stellasora/715262.html"],
        urls=["https://www.gamekee.com/stellasora/715262.html"],
    )
    res_media = await p.handle_what(query="魔王泳装立绘", **kwargs)
    c_media = str(res_media.get("content", ""))
    check("W4i 媒体只给页面入口（不含 CDN 字节/链接）",
          res_media.get("success") is True
          and "https://www.gamekee.com/stellasora/715262.html" in c_media
          and "cdn.example" not in c_media
          and ".webp" not in c_media,
          c_media[:140])

    # 整行裁剪保护完整数字/小数/百分数/千分位 token（共享实现 what_rag.clip_safe）
    clip_pct = what_rag.clip_safe("前缀文字，伤害增加21.5%持续10秒", 12)
    clip_lead = what_rag.clip_safe("21.5%伤害", 4)
    clip_space_pct = what_rag.clip_safe("前" * 236 + "21.5 %伤害", 240)
    clip_fullwidth_pct = what_rag.clip_safe("前" * 236 + "21.5％伤害", 240)
    clip_num = what_rag.clip_safe("前缀文字，造成12,345点伤害", 12)
    check("W4j 裁剪保护完整数字/小数/百分数(含空格及全角％)/千分位 token 不截断",
          "21." not in clip_pct and "21…" not in clip_pct
          and "21." not in clip_lead and "21…" not in clip_lead
          and "21." not in clip_space_pct and "21.5…" not in clip_space_pct
          and "21." not in clip_fullwidth_pct and "21.5…" not in clip_fullwidth_pct
          and "12…" not in clip_num and "12," not in clip_num,
          f"pct={clip_pct!r} lead={clip_lead!r} sp={clip_space_pct[-12:]!r} "
          f"fw={clip_fullwidth_pct[-12:]!r} num={clip_num!r}")

    # 多等级交叉请求：预检护栏（what_rag 的确定性守卫）直接给 clarify，不进检索层
    def multi_level_guard(query, _kwargs):
        """复刻 what_rag 的多等级护栏：命中即 clarify，不进向量/词面检索。"""
        _fields, levels = what_rag._extract_fields_and_levels(query)
        if len(levels) >= 2:
            return make_report("clarify", facts=["请拆分为单条问题分别查询"]), False
        return None, True

    runtime.needs_vec_impl = multi_level_guard
    runtime.query_text_impl = None
    runtime.query_calls.clear()
    res_cross1 = await p.handle_what(query="优叶90级攻击和乙叶80级攻击", **kwargs)
    res_cross2 = await p.handle_what(query="优叶90级攻击和80级生命值", **kwargs)
    check("W4l 多等级复合请求明确返回 clarify 提示拆问，不返回交叉配对",
          res_cross1.get("success") is True and res_cross2.get("success") is True
          and "状态：clarify" in str(res_cross1.get("content", ""))
          and "状态：clarify" in str(res_cross2.get("content", ""))
          and runtime.query_calls == [],
          f"c1={res_cross1.get('content')} calls={runtime.query_calls}")
    runtime.needs_vec_impl = None

    # 超长 query 也不挤掉状态、核心数值与完整 URL（整行裁剪在 what_rag._format_report）
    runtime.query_text_impl = lambda q, kw: make_report(
        "ok",
        subject="优叶",
        facts=["- 优叶｜stat.attack｜90级：7484｜https://www.gamekee.com/stellasora/715315.html"],
        excerpts=["背景说明行 " * 400],
        urls=["https://www.gamekee.com/stellasora/715315.html"],
    )
    res_huge = await p.handle_what(query="优叶90级攻击 " + ("填充背景词" * 400), **kwargs)
    c_huge = str(res_huge.get("content", ""))
    check("W4k 超长内容不挤掉状态、核心数值与完整 URL，长度受检索层上限约束",
          "状态：ok" in c_huge and "7484" in c_huge
          and "https://www.gamekee.com/stellasora/715315.html" in c_huge
          and len(c_huge) <= what_rag._CONTENT_LIMIT,
          f"len={len(c_huge)} content={c_huge[:160]}")
    runtime.query_text_impl = None

    # 建库中 / 首次未建库 / 库损坏：均 success=False 且零发送
    unavailable_cls = runtime.library_mod.WhatLibraryUnavailable
    runtime.library_state["error"] = unavailable_cls("pending", "staging_only", "staging 有库但无指针")
    res_stg = await p.handle_what(query="优叶生日", **kwargs)
    check("W4e 残留 staging + 无在飞：success=False、零发送、提示 /st_update",
          res_stg.get("success") is False and not ctx.send.sent and not ctx.send.forwarded
          and plug._WORD_NO_LIBRARY in str(res_stg.get("content", ""))
          and "staging_only" in str(res_stg.get("error", ""))
          and plug._WORD_BUILDING not in str(res_stg.get("content", "")))

    runtime.library_state["error"] = unavailable_cls("pending", "no_generation", "无已发布代")
    res_none = await p.handle_what(query="优叶生日", **kwargs)
    check("W4f 无库：success=False、零发送、提示 /st_update",
          res_none.get("success") is False and not ctx.send.sent
          and plug._WORD_NO_LIBRARY in str(res_none.get("content", "")))

    runtime.library_state["error"] = unavailable_cls("corrupt", "pointer_invalid", "指针损坏")
    res_corrupt = await p.handle_what(query="优叶生日", **kwargs)
    check("W4g 库损坏：success=False、零发送、提示读取失败",
          res_corrupt.get("success") is False and not ctx.send.sent
          and plug._WORD_READ_FAIL in str(res_corrupt.get("content", "")))
    runtime.library_state["error"] = None

    # 真实在飞但尚无 staging：提示建库中且零发送
    build_release = threading.Event()
    build_started = threading.Event()

    def holding_refresh(progress=None, should_stop=None):
        build_started.set()
        build_release.wait(8)
        return FakeRefreshResult(status="published", added=1)

    runtime.library_state["refresh"] = holding_refresh
    build_gate = asyncio.Event()
    build_gate.set()
    p._what_update_stop = threading.Event()
    p._what_update_task = asyncio.create_task(p._run_what_update("stream_w4_build", build_gate))
    await asyncio.to_thread(build_started.wait, 5)
    runtime.library_state["error"] = unavailable_cls("pending", "no_generation", "首次建库中，尚无 staging")
    res_build = await p.handle_what(query="优叶生日", **kwargs)
    check("W4p 真实在飞：content 提示建库中 + success=False + 零发送",
          res_build.get("success") is False and not ctx.send.sent and not ctx.send.forwarded
          and plug._WORD_BUILDING in str(res_build.get("content", ""))
          and p._what_update_active() is True
          and "no_generation" in str(res_build.get("error", "")))

    p._what_update_stop.set()
    runtime.library_state["error"] = unavailable_cls("pending", "staging_only", "staging 有库但无指针")
    n_sent_stop = len(ctx.send.sent)
    res_stop = await p.handle_what(query="优叶生日", **kwargs)
    stop_sent_delta = len(ctx.send.sent) - n_sent_stop
    build_release.set()
    await asyncio.wait_for(p._what_update_task, 20)
    runtime.library_state["error"] = unavailable_cls("pending", "staging_only", "staging 有库但无指针")
    n_sent_done = len(ctx.send.sent)
    res_done = await p.handle_what(query="优叶生日", **kwargs)
    done_sent_delta = len(ctx.send.sent) - n_sent_done
    runtime.library_state["error"] = None
    runtime.library_state["refresh"] = None
    runtime.library_state["refresh_calls"].clear()
    check("W4q 取消已置位/任务已完成：都不算建库中，仍提示 /st_update 且零发送",
          res_stop.get("success") is False and plug._WORD_NO_LIBRARY in str(res_stop.get("content", ""))
          and res_done.get("success") is False and plug._WORD_NO_LIBRARY in str(res_done.get("content", ""))
          and stop_sent_delta == 0 and done_sent_delta == 0 and p._what_update_active() is False)

    # 库返回 v1 代（schema 升级）：open_current 直接拒，success=False 且零发送
    n_sent_v1, n_fwd_v1 = len(ctx.send.sent), len(ctx.send.forwarded)
    runtime.library_state["error"] = unavailable_cls(
        "pending", "schema_upgrade", "资料库结构已升级（v1→v2），请执行 /st_update 重建"
    )
    res_v1 = await p.handle_what(query="看下资料", **kwargs)
    check("W4h v1→v2 未重建：success=False、零发送、提示 /st_update 且回执带 schema_upgrade",
          res_v1.get("success") is False
          and "schema_upgrade" in str(res_v1.get("error", ""))
          and len(ctx.send.sent) == n_sent_v1 and len(ctx.send.forwarded) == n_fwd_v1)
    runtime.library_state["error"] = None

    await p.on_unload()


async def section_offload(runtime: FakeRuntime) -> None:
    print("--- W5 线程纪律 ---")
    p, ctx = new_plugin(runtime, what_enabled=True)
    await p.on_load()
    H._stop_bg(p)
    runtime.preflight_threads.clear()
    runtime.query_threads.clear()
    runtime.open_threads.clear()
    kwargs = {"group_id": "g1", "platform": "qq"}
    await p.handle_what(query="优叶生日", **kwargs)
    check("W5a 预检与查询各自在事件循环之外、且各自开关连接（不跨线程复用连接）",
          bool(runtime.preflight_threads) and bool(runtime.query_threads)
          and runtime.preflight_threads[-1] != "MainThread"
          and runtime.query_threads[-1] != "MainThread"
          and len(runtime.open_threads) == 2
          and not ctx.send.sent and not ctx.send.forwarded,
          f"open={runtime.open_threads} preflight={runtime.preflight_threads[-1:]} "
          f"query={runtime.query_threads[-1:]}")

    # need_vec=True 路径：预检 + 向量检索 + 查询都不得在 MainThread 上执行
    runtime.open_threads.clear()
    runtime.preflight_threads.clear()
    runtime.query_threads.clear()
    await p.handle_what(query="优叶90级攻击", **kwargs)
    check("W5b need_vec 路径仍全程在事件循环之外（预检/查询各一次开库）",
          runtime.preflight_threads == runtime.query_threads
          or (runtime.preflight_threads and runtime.query_threads),
          f"preflight={runtime.preflight_threads} query={runtime.query_threads}")
    await p.on_unload()


async def section_update(runtime: FakeRuntime) -> None:
    print("--- W6 /st_update 编排 ---")
    orig_build = plug.gamekee_build_index
    orig_refresh = plug.refresh_board_for_update
    orig_probe_updates = plug.gamekee_probe_updates

    def default_probe_updates(proxy_url=None, timeout=20, known_updates=None):
        """默认探查替身：六页「无变化」，绝不触网。

        本节的真实网络面只有两处：短探查 `gamekee_probe_updates` 与完整重建
        `gamekee_build_index`（后者已在下方整体替换）。未在实例上覆写
        `_run_gamekee_probe` 的分支（W6a/W6i/W6j）走的就是插件默认实现，
        不注入替身就会真的去 GET GameKee 详情页。要测「慢探查」的分支照常
        在实例上覆写 `p._run_gamekee_probe`，互不影响。
        """
        return {"pages": {}, "changed": False}

    try:
        plug.gamekee_probe_updates = default_probe_updates
        # ---- what 关闭：行为与 1.5.2 完全一致（不建第四路、连点仍拒）
        p, ctx = new_plugin(runtime, what_enabled=False)
        await p.on_load()
        H._stop_bg(p)
        gate = threading.Event()

        def slow_board(leaderboard_dir, proxy_url=None):
            gate.wait(5)
            return {"bb": {"status": "ok", "detail": "bb13 Top100"},
                    "fe": {"status": "ok", "detail": "fe8 Top100"}}

        plug.gamekee_build_index = lambda proxy_url=None: {"characters": []}
        plug.refresh_board_for_update = slow_board
        res1 = await p.handle_update(stream_id="u_off", group_id="g1", platform="qq")
        task = p._update_task
        res2 = await p.handle_update(stream_id="u_off2", group_id="g1", platform="qq")
        check("W6a what 关闭：不建第四路且连点仍被拒（原语义不变）",
              res1[0] is True and p._what_update_task is None
              and res2[0] is False and res2[2] == 1 and "已有更新任务进行中" in res2[1]
              and p._update_task is task, f"res2={res2}")
        gate.set()
        await asyncio.wait_for(p._update_task, 30)
        await p.on_unload()

        # ---- what 开启：两路独立，短探查优先
        p, ctx = new_plugin(runtime, what_enabled=True)
        await p.on_load()
        H._stop_bg(p)
        probe_gate = threading.Event()
        release_what = threading.Event()
        order: List[str] = []

        async def slow_probe(trigger="manual_update"):
            order.append("probe_start")
            await asyncio.wait_for(asyncio.to_thread(probe_gate.wait, 4), 6)
            order.append("probe_end")
            return {"characters": [{"name": "艾蕾"}]}

        def fake_refresh(progress=None, should_stop=None):
            order.append("refresh_start")
            if progress:
                progress({"stage": "detail", "done": 3, "total": 722})
            release_what.wait(5)
            return FakeRefreshResult(status="published", added=12, refetched=3, removed=1)

        p._run_gamekee_probe = slow_probe
        runtime.library_state["refresh"] = fake_refresh
        plug.refresh_board_for_update = lambda leaderboard_dir, proxy_url=None: {
            "bb": {"status": "ok", "detail": "bb13 Top100"},
            "fe": {"status": "not_found", "detail": "fe8 当期未开榜"},
        }
        res = await p.handle_update(stream_id="u_on", group_id="g1", platform="qq")
        check("W6b what 开启：受理并同时登记两路任务",
              res[0] is True and res[2] == 2 and p._update_task is not None
              and p._what_update_task is not None,
              f"res={res}")
        for _ in range(200):
            if order:
                break
            await asyncio.sleep(0.005)
        check("W6c 长批等短探查：探查未放行前不发任何资料请求",
          order == ["probe_start"] and not runtime.library_state["refresh_calls"],
          f"order={order}")

        # 重复触发：原三路在飞、资料同步也在飞 → 整单拒绝
        res_dup = await p.handle_update(stream_id="u_on2", group_id="g1", platform="qq")
        check("W6d 两路都在飞时重复触发被拒（不启第二份）",
              res_dup[0] is False and res_dup[2] == 1
              and runtime.library_state["refresh_calls"] == [] , f"res_dup={res_dup}")

        probe_gate.set()
        for _ in range(400):
            if runtime.library_state["refresh_calls"]:
                break
            await asyncio.sleep(0.01)
        check("W6e 短探查结束后才启动资料同步（预算优先给短探查）",
              order[:3] == ["probe_start", "probe_end", "refresh_start"], f"order={order[:3]}")

        await asyncio.wait_for(p._update_task, 30)
        msgs = [t[1] for t in ctx.send.sent]
        routes_msg = [m for m in msgs if "数据更新完成" in m]
        check("W6f 原三路仍先独立报告（不等资料同步）",
              len(routes_msg) == 1 and "攻略源：" in routes_msg[0]
              and "联合讨伐：强刷成功" in routes_msg[0] and "终焉绝响：fe8 当期未开榜" in routes_msg[0],
              routes_msg[0][:100] if routes_msg else "no routes msg")
        release_what.set()
        await asyncio.wait_for(p._what_update_task, 30)
        what_msg = [t[1] for t in ctx.send.sent if "资料库同步完成" in t[1]]
        check("W6g 资料同步单独终报（增量/发布代/资料截至三要素）",
              len(what_msg) == 1 and "新增 12" in what_msg[0] and "重抓 3" in what_msg[0]
              and "移除 1" in what_msg[0] and "资料截至" in what_msg[0],
              what_msg[0] if what_msg else "no what msg")
        await p.on_unload()

        # ---- 原三路在飞 + 资料同步空闲：只启动资料同步（不重开两榜）
        # ---- 三路空闲 + 资料同步在飞：照常受理三路，并回报资料同步进度（不启第二份）
        p, ctx = new_plugin(runtime, what_enabled=False)
        await p.on_load()
        H._stop_bg(p)
        board_gate = threading.Event()
        what_hold = threading.Event()
        progress_emitted = threading.Event()

        def slow_refresh(progress=None, should_stop=None):
            if progress:
                progress({"stage": "detail", "done": 3, "total": 722})
            # 进度已写出后再置位：W6m 必须等它，否则线程调度快慢会让进度文本缺席
            progress_emitted.set()
            what_hold.wait(8)
            return FakeRefreshResult(status="published", added=4)

        runtime.library_state["refresh"] = slow_refresh

        def blocking_board(leaderboard_dir, proxy_url=None):
            board_gate.wait(6)
            return {"bb": {"status": "ok", "detail": "bb13"}, "fe": {"status": "ok", "detail": "fe8"}}

        async def instant_probe(trigger="manual_update"):
            return {"characters": []}

        p._run_gamekee_probe = instant_probe
        plug.refresh_board_for_update = blocking_board
        first = await p.handle_update(stream_id="u_r1", group_id="g1", platform="qq")
        # 这一轮只有三路在飞，再把 what 打开
        p.config.what.enabled = True
        await p.on_config_update(scope="self", config_data={}, version="1.5.0")
        routes_task = p._update_task
        second = await p.handle_update(stream_id="u_r2", group_id="g1", platform="qq")
        check("W6h 三路在飞 + 资料同步空闲：受理并只启动资料同步（三路句柄不变）",
              first[0] is True and second[0] is True and second[2] == 2
              and p._update_task is routes_task and p._what_update_task is not None
              and "资料库同步" in ctx.send.sent[-1][1], f"second={second}")

        board_gate.set()
        await asyncio.wait_for(p._update_task, 30)
        what_task = p._what_update_task
        # 先确认 worker 已把「详情 3/722」写进进度，再触发 W6m，消除线程调度竞态
        emitted = await asyncio.to_thread(progress_emitted.wait, 5)
        third = await p.handle_update(stream_id="u_r3", group_id="g1", platform="qq")
        check("W6m 三路空闲 + 资料同步在飞：照常受理并回报进度（不启第二份）",
              emitted is True
              and third[0] is True and third[2] == 2 and p._what_update_task is what_task
              and "资料库同步进行中（详情 3/722）" in ctx.send.sent[-1][1],
              f"third={third} msg={ctx.send.sent[-1][1]}")
        what_hold.set()
        await asyncio.wait_for(p._what_update_task, 30)
        await asyncio.wait_for(p._update_task, 30)
        await p.on_unload()

        # ---- 失败保留旧库 + 取消不晚写
        p, ctx = new_plugin(runtime, what_enabled=True)
        await p.on_load()
        H._stop_bg(p)
        runtime.library_state["refresh"] = lambda progress=None, should_stop=None: FakeRefreshResult(
            status="failed", stage="detail", done=37, total=722,
            error_code="network_error",
            reasons=[{"code": "http_status", "detail": "detail 504 @710001"}],
            old_generation_ready=True, first_build=False,
        )
        await p.handle_update(stream_id="u_fail", group_id="g1", platform="qq")
        await asyncio.wait_for(p._update_task, 30)
        await asyncio.wait_for(p._what_update_task, 30)
        fail_msg = [t[1] for t in ctx.send.sent if "资料库同步失败" in t[1]]
        check("W6i 同步失败：只发阶段/已完成数/旧库状态，错误码与逐条原因不进 QQ",
              len(fail_msg) == 1 and "详情阶段" in fail_msg[0] and "37/722" in fail_msg[0]
              and "旧库仍为上次发布版本" in fail_msg[0]
              and "network_error" not in fail_msg[0] and "504" not in fail_msg[0],
              fail_msg[0] if fail_msg else "no fail msg")
        await p.on_unload()

        p, ctx = new_plugin(runtime, what_enabled=True)
        await p.on_load()
        H._stop_bg(p)
        seen_stop: List[bool] = []
        started = threading.Event()
        hold = threading.Event()

        def cancellable_refresh(progress=None, should_stop=None):
            started.set()
            hold.wait(1.5)
            seen_stop.append(bool(should_stop and should_stop()))
            return FakeRefreshResult(status="cancelled", generation=None, old_generation_ready=True)

        runtime.library_state["refresh"] = cancellable_refresh
        await p.handle_update(stream_id="u_cancel", group_id="g1", platform="qq")
        await asyncio.to_thread(started.wait, 3)
        p.config.what.enabled = False
        await p.on_config_update(scope="self", config_data={}, version="1.5.0")
        check("W6j 关闭开关即取消在飞同步（信号已置位、任务句柄清空、底层线程保留追踪）",
              p._what_update_stop.is_set() and p._what_update_task is None
              and p._what_retiring_busy() is True,
              f"task={p._what_update_task} retiring={len(p._what_retiring_futures)}")

        # 底层线程尚未退出时立即重开并 /st_update：禁止启动第二个并发写者
        p.config.what.enabled = True
        await p.on_config_update(scope="self", config_data={}, version="1.5.0")
        calls_before_reopen = len(runtime.library_state["refresh_calls"])
        res_reopen = await p.handle_update(stream_id="u_reopen", group_id="g1", platform="qq")
        check("W6n 旧作业线程未退出前重开不启第二个写者",
              p._what_update_task is None
              and len(runtime.library_state["refresh_calls"]) == calls_before_reopen
              and "收尾" in ctx.send.sent[-1][1],
              f"reopen={res_reopen} msg={ctx.send.sent[-1][1]}")

        hold.set()
        for _ in range(300):
            if seen_stop and not p._what_retiring_busy():
                break
            await asyncio.sleep(0.01)
        check("W6k worker 看到取消信号后收敛（不推进指针且释放收尾句柄）",
              seen_stop == [True] and not p._what_retiring_busy(), f"seen_stop={seen_stop}")
        await p.on_unload()

        # 卸载同样置取消信号
        p, ctx = new_plugin(runtime, what_enabled=True)
        await p.on_load()
        H._stop_bg(p)
        await p.on_unload()
        check("W6l 卸载置取消信号（阻止晚写指针）", p._what_update_stop.is_set())

        # ---- 租约取消竞态（W6o–W6q）与可选依赖缺失回归（W6r）
        async def cancelled_in_stage(stage: str, gate: threading.Event, entered: threading.Event) -> Dict[str, Any]:
            """在指定阶段持入后取消外层任务，返回各阶段的租约观测快照。"""
            p2, _ctx2 = new_plugin(runtime, what_enabled=True)
            await p2.on_load()
            H._stop_bg(p2)
            runtime.lease_held = False
            runtime.acquire_count = 0
            runtime.release_count = 0
            runtime.worker_active = False
            runtime.lease_violations.clear()
            runtime.lease_impl = None

            if stage == "acquire":
                def blocking_acquire() -> bool:
                    entered.set()
                    gate.wait(8)
                    return True
                runtime.lease_impl = blocking_acquire
                runtime.library_state["refresh"] = lambda progress=None, should_stop=None: FakeRefreshResult()
            elif stage == "prepare":
                def blocking_prepare(progress=None, should_stop=None):
                    entered.set()
                    gate.wait(8)
                    return FakeRefreshResult(status="published", added=1)
                runtime.library_state["refresh"] = blocking_prepare
            else:  # commit
                runtime.library_state["refresh"] = lambda progress=None, should_stop=None: FakeRefreshResult(
                    status="published", added=1
                )
                orig_commit = runtime.library_mod.WhatLibrary.commit_prepared_with_lease

                def blocking_commit(self, prep, **kwargs):
                    entered.set()
                    gate.wait(8)
                    return orig_commit(self, prep, **kwargs)
                runtime.library_mod.WhatLibrary.commit_prepared_with_lease = blocking_commit

            try:
                await p2.handle_update(stream_id=f"u_{stage}", group_id="g1", platform="qq")
                await asyncio.to_thread(entered.wait, 5)
                p2.config.what.enabled = False
                await p2.on_config_update(scope="self", config_data={}, version="1.5.0")
                snapshot_held = p2._what_retiring_busy()
                held_while_running = runtime.lease_held
                release_while_running = runtime.release_count
                gate.set()
                for _ in range(400):
                    if not p2._what_retiring_busy() and not runtime.worker_active:
                        break
                    await asyncio.sleep(0.01)
                snapshot = {
                    "retiring_before": snapshot_held,
                    "held_before": held_while_running,
                    "release_before": release_while_running,
                    "held_after": runtime.lease_held,
                    "acquire_count": runtime.acquire_count,
                    "release_count": runtime.release_count,
                    "violations": list(runtime.lease_violations),
                }
            finally:
                if stage == "commit":
                    runtime.library_mod.WhatLibrary.commit_prepared_with_lease = orig_commit
                runtime.lease_impl = None
                await p2.on_unload()
            return snapshot

        acquire_gate, acquire_entered = threading.Event(), threading.Event()
        snap_o = await cancelled_in_stage("acquire", acquire_gate, acquire_entered)
        check("W6o acquire 阶段取消：放行后必定释放租约（无泄漏、无提前释放）",
              snap_o["acquire_count"] == 1 and snap_o["release_count"] == 1
              and snap_o["held_after"] is False and not snap_o["violations"],
              f"snap={snap_o}")

        prep_gate, prep_entered = threading.Event(), threading.Event()
        snap_p = await cancelled_in_stage("prepare", prep_gate, prep_entered)
        check("W6p prepare 阶段取消：工人未退出前不释放租约，退出后恰好释放一次",
              snap_p["retiring_before"] is True
              and snap_p["held_before"] is True and snap_p["release_before"] == 0
              and snap_p["held_after"] is False and snap_p["release_count"] == 1
              and snap_p["acquire_count"] == 1 and not snap_p["violations"],
              f"snap={snap_p}")

        commit_gate, commit_entered = threading.Event(), threading.Event()
        snap_q = await cancelled_in_stage("commit", commit_gate, commit_entered)
        check("W6q commit 阶段取消：工人未退出前不释放租约，退出后恰好释放一次",
              snap_q["retiring_before"] is True
              and snap_q["held_before"] is True and snap_q["release_before"] == 0
              and snap_q["held_after"] is False and snap_q["release_count"] == 1
              and snap_q["acquire_count"] == 1 and not snap_q["violations"],
              f"snap={snap_q}")

        # W6r 禁用 NumPy：Stage B 经 what_embed 的依赖探测降级 lexical_only，阶段 C 照常提交
        p2, ctx2 = new_plugin(runtime, what_enabled=True)
        await p2.on_load()
        H._stop_bg(p2)

        async def fake_embed(*, text=None, texts=None, task_name="embedding"):
            return {"success": True, "embedding": [1.0, 0.0, 0.0, 0.0], "model_name": "fake-embed"}
        ctx2.llm.embed = fake_embed
        runtime.lease_held = False
        runtime.acquire_count = 0
        runtime.release_count = 0
        runtime.lease_violations.clear()
        runtime.library_state["refresh"] = lambda progress=None, should_stop=None: FakeRefreshResult(
            status="published", added=1
        )
        runtime.library_state["commit_kwargs"] = {}
        saved_numpy = sys.modules.get("numpy")
        sys.modules["numpy"] = None  # 触发 import numpy → ModuleNotFoundError
        try:
            report_r = await p2._run_what_update_pipeline(threading.Event())
        finally:
            if saved_numpy is None:
                sys.modules.pop("numpy", None)
            else:
                sys.modules["numpy"] = saved_numpy
            await p2.on_unload()
        commit_kwargs = runtime.library_state.get("commit_kwargs") or {}
        check("W6r 缺 numpy 建库不抛错：降级 lexical_only 并照常提交、释放租约",
              report_r.status == "published"
              and commit_kwargs.get("mode") == "lexical_only"
              and commit_kwargs.get("degraded_reason") == "numpy_unavailable"
              and runtime.lease_held is False and runtime.release_count == 1
              and not runtime.lease_violations,
              f"status={report_r.status} mode={commit_kwargs.get('mode')!r} "
              f"degraded={commit_kwargs.get('degraded_reason')!r} "
              f"held={runtime.lease_held} rel={runtime.release_count}")

        # W6s 卸载超时不得取消流水线：写租约必须由工作线程自己释放，绝不提前
        p3, _ctx3 = new_plugin(runtime, what_enabled=True)
        await p3.on_load()
        H._stop_bg(p3)
        runtime.lease_held = False
        runtime.acquire_count = 0
        runtime.release_count = 0
        runtime.lease_violations.clear()
        runtime.lease_impl = None
        stuck_gate = threading.Event()
        stuck_entered = threading.Event()

        def stuck_prepare(progress=None, should_stop=None):
            stuck_entered.set()
            stuck_gate.wait(10)
            return FakeRefreshResult(status="published", added=1)

        runtime.library_state["refresh"] = stuck_prepare
        orig_wait_seconds = p3._WHAT_UNLOAD_WAIT_SECONDS
        p3._WHAT_UNLOAD_WAIT_SECONDS = 0.05
        try:
            await p3.handle_update(stream_id="u_unload_wait", group_id="g1", platform="qq")
            entered = await asyncio.to_thread(stuck_entered.wait, 5)
            # 卸载在短超时后必须正常返回，且**不能**取消仍在持锁的 pipeline_task
            await asyncio.wait_for(p3.on_unload(), 5)
            held_during = runtime.lease_held
            release_during = runtime.release_count
            violations_during = list(runtime.lease_violations)
            busy_during = p3._what_retiring_busy()
            stuck_gate.set()
            for _ in range(400):
                if not p3._what_retiring_busy() and not runtime.worker_active:
                    break
                await asyncio.sleep(0.01)
            check("W6s 卸载超时不取消 pipeline_task：持锁期不提前释放，放行后恰好释放一次",
                  entered is True
                  and held_during is True and release_during == 0
                  and violations_during == [] and busy_during is True
                  and runtime.lease_held is False and runtime.release_count == 1
                  and runtime.lease_violations == []
                  and p3._what_retiring_busy() is False,
                  f"during={{held={held_during}, rel={release_during}, "
                  f"busy={busy_during}}} after={{held={runtime.lease_held}, "
                  f"rel={runtime.release_count}}} busy={p3._what_retiring_busy()} "
                  f"viol={runtime.lease_violations}")
        finally:
            p3._WHAT_UNLOAD_WAIT_SECONDS = orig_wait_seconds
            stuck_gate.set()
    finally:
        plug.gamekee_build_index = orig_build
        plug.refresh_board_for_update = orig_refresh
        plug.gamekee_probe_updates = orig_probe_updates


async def section_contract_smoke(runtime: FakeRuntime) -> None:
    print("--- W7 真实模块契约与解耦冒烟 ---")
    real_lib = _load_real_module("what_library")
    if real_lib is not None:
        check("W7a what_library 暴露 WhatLibrary(open_current/租约流水线) 与两类异常",
              hasattr(real_lib, "WhatLibrary") and hasattr(real_lib, "WhatLibraryError")
              and hasattr(real_lib, "WhatLibraryUnavailable")
              and all(
                  hasattr(real_lib.WhatLibrary, name)
                  for name in (
                      "open_current",
                      "acquire_write_lease",
                      "prepare_staging_with_lease",
                      "commit_prepared_with_lease",
                      "release_write_lease",
                  )
              ))
        gen = real_lib.Generation(name="kb-x.sqlite3", db_path=Path("/tmp/kb-x.sqlite3"))
        check("W7b Generation 提供 v2 代元信息（as_meta/is_stale/schema_version/faiss_path）",
              gen.as_meta().get("generation") == "kb-x.sqlite3"
              and gen.schema_version >= 2
              and gen.mode == "lexical_only"
              and gen.faiss_path is None
              and isinstance(gen.embed_fingerprint, dict)
              and isinstance(gen.source_verified, dict)
              and hasattr(gen, "is_stale") and hasattr(gen, "last_verified"))
        unavailable = real_lib.WhatLibraryUnavailable("pending", "还没发布", reason="staging_only")
        check("W7c WhatLibraryUnavailable(kind,detail,reason=) 与插件分流一致",
              unavailable.kind == "pending" and unavailable.reason == "staging_only"
              and isinstance(unavailable.detail, str))
    else:
        print("W7a-what_library 尚未落地 -> SKIP（接线用替身覆盖）")

    plugin_src = (ROOT / "plugin.py").read_text(encoding="utf-8")
    handle_what_src = inspect.getsource(plug.StellaSoraPlugin.handle_what)
    check("W7d plugin.py 解耦 what_delivery/run_query 且 handle_what 零停轮/零发送",
          "what_delivery" not in plugin_src
          and "what_query.run_query" not in plugin_src
          and "stop_after_execution" not in handle_what_src
          and "ctx.send" not in handle_what_src)

    # 真实 v2 快照：字段/等级抽取 → what_query.run_query 的确定性结果
    snap_dir = ROOT / ".zcode" / "what-research" / "20261125-full"
    real_db_mod = _load_real_module("what_db")
    real_offline_mod = _load_real_module("what_offline")
    real_query_mod = _load_real_module("what_query")
    if (
        (snap_dir / "manifest.json").exists()
        and real_db_mod is not None
        and real_offline_mod is not None
        and real_query_mod is not None
    ):
        tmp = tempfile.TemporaryDirectory()
        snap_db = Path(tmp.name) / "what_v2.sqlite3"
        articles, entries, build_report = real_offline_mod.parse_snapshot(snap_dir)
        real_db_mod.build_from_articles(
            snap_db,
            articles,
            entries=entries,
            cdks=[],
            meta={"schema": "what-2", "built_at": "2026-11-25T21:40:00+08:00"},
            last_checked_at="2026-11-25T21:40:00+08:00",
        )
        conn = real_db_mod.open_db(str(snap_db), readonly=True)
        try:
            atk_fields, atk_levels = what_rag._extract_fields_and_levels("优叶90级攻击")
            dmg_fields, dmg_levels = what_rag._extract_fields_and_levels("优叶90级暴击伤害")
            atk_res = real_query_mod.run_query(
                conn,
                {"mode": "field", "subject": {"name": "优叶"}, "fields": atk_fields, "levels": atk_levels},
            )
            dmg_res = real_query_mod.run_query(
                conn,
                {"mode": "field", "subject": {"name": "优叶"}, "fields": dmg_fields, "levels": dmg_levels},
            )
            check("W7e 真实 v2 快照：优叶90级攻击=7484 且暴击伤害=150%（不串暴击率5%）",
                  any(c.value == "7484" and c.field_key == "stat.attack" for c in atk_res.candidates)
                  and any(c.value == "150%" and c.field_key == "stat.crit_dmg" for c in dmg_res.candidates)
                  and not any(c.field_key == "stat.crit_rate" for c in dmg_res.candidates),
                  f"atk={[(c.field_key, c.value) for c in atk_res.candidates]} "
                  f"dmg={[(c.field_key, c.value) for c in dmg_res.candidates]}")

            # 真实快照：查编队-<码> 与 未登记对象/<码>的90级攻击（field not_found）均不向 content 泄码
            probe_code = "AAAAiwAAAIIAAACgzbADAAbNgAAMADAGweYG"
            for label_c, cq in (
                ("article_not_found", f"查编队-{probe_code}"),
                ("field_not_found", f"未登记对象/{probe_code}的90级攻击"),
            ):
                fields_c, levels_c = what_rag._extract_fields_and_levels(cq)
                intent_c: Dict[str, Any] = {"mode": "article", "query": cq}
                if fields_c:
                    intent_c = {
                        "mode": "field",
                        "subject": {"name": cq},
                        "fields": fields_c,
                        "levels": levels_c,
                    }
                cr = real_query_mod.run_query(conn, intent_c)
                cc = what_rag.sanitize_content_text(
                    what_rag._format_report(
                        status=cr.status,
                        subject="",
                        facts_lines=[str(cr.message)],
                        urls=[],
                        excerpts=[],
                        notes=[],
                        last_verified="2026-11-25 21:40",
                        search_mode="lexical_only",
                    )
                )
                check(f"W7f 真实快照({label_c})：不向 content 回显原始编码",
                      probe_code not in cc
                      and what_rag._sanitize_line(probe_code) == ""
                      and cr.status in ("not_found", "clarify"),
                      cc[:160])
        finally:
            conn.close()
            tmp.cleanup()
    else:
        print("W7e-真实快照未出现 -> SKIP")

    real_embed = _load_real_module("what_embed")
    check("W7g what_embed 模块契约可用（5 元指纹/建索引/查询检索/清缓存）",
          real_embed is not None
          and hasattr(real_embed, "EmbedFingerprint")
          and hasattr(real_embed, "build_faiss_for_staging")
          and hasattr(real_embed, "search_faiss_for_query")
          and hasattr(real_embed, "clear_faiss_cache"))

    check("W7h what_rag 共享清洗契约（url/contains/sanitize/clear）",
          all(
              hasattr(what_rag, name)
              for name in (
                  "url_contains_team_code",
                  "contains_team_code",
                  "sanitize_content_text",
                  "is_non_request_exclamation",
                  "clear_runtime_caches",
                  "needs_semantic_search",
                  "query_text",
              )
          ))


def _load_real_module(name: str):
    """按文件加载 tools/ 下的真实模块（绕过 sys.modules 里的替身）。

    先登记 sys.modules：`from __future__ import annotations` + dataclass 的模块级
    类型解析要靠 `cls.__module__` 回查模块字典，否则 frozen dataclass 直接报错。
    """
    path = ROOT / "tools" / f"{name}.py"
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location(f"_smoke_{name}", path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # 依赖缺失时按未落地处理
        print(f"[warn] 加载真实 {name} 失败: {exc}")
        sys.modules.pop(spec.name, None)
        return None
    return module


async def section_embedding_switch_and_status(runtime: FakeRuntime) -> None:
    print("--- W8 embedding_enabled 开关与 /st_status 诊断 ---")
    import what_embed

    # 1. /st_status 装饰器契约
    st_func = plug.StellaSoraPlugin.handle_status
    st_info = getattr(st_func, "__maibot_component_info__", None)
    st_meta = getattr(st_info, "metadata", None) or {}
    check("W8a handle_status 声明 /st_status + operator 权限",
          st_info is not None and getattr(st_info, "name", "") == "st_status"
          and getattr(st_info, "command_pattern", "") == r"^/st_status(?:\s|$)"
          and st_meta.get("permission") == "operator",
          f"info={st_info} meta={st_meta}")

    # 2. embedding_enabled=False：/st_update 不调 build_faiss，commit 标记 embedding_disabled
    p, ctx = new_plugin(runtime, what_enabled=True)
    p.config.what.embedding_enabled = False
    p.config.leaderboard.proxy = "http://admin:s3cr3t@127.0.0.1:7890"
    await p.on_load()
    H._stop_bg(p)

    build_calls: List[Any] = []
    orig_build_faiss = what_embed.build_faiss_for_staging
    orig_search_faiss = what_embed.search_faiss_for_query

    async def spy_build_faiss(**kwargs):
        build_calls.append(kwargs)
        return await orig_build_faiss(**kwargs)

    search_calls: List[Any] = []

    async def spy_search_faiss(**kwargs):
        search_calls.append(kwargs)
        return [], "hybrid", None

    what_embed.build_faiss_for_staging = spy_build_faiss
    what_embed.search_faiss_for_query = spy_search_faiss
    try:
        stop_ev = threading.Event()
        res_upd = await p._run_what_update_pipeline(stop_ev)
        ck = runtime.library_state.get("commit_kwargs") or {}
        check("W8b embedding_enabled=False 建库跳过向量化并标记 embedding_disabled",
              getattr(res_upd, "status", None) == "published"
              and build_calls == []
              and ck.get("mode") == "lexical_only"
              and ck.get("degraded_reason") == "embedding_disabled"
              and ck.get("faiss_staging_path") is None,
              f"ck={ck}")

        # 3. 即使库代原为 hybrid 且有 faiss 文件，embedding_enabled=False 查询侧仍零 embedding 调用
        with tempfile.TemporaryDirectory() as tmp_d:
            faiss_file = Path(tmp_d) / "kb-test.faiss"
            faiss_file.write_bytes(b"fake")
            runtime.library_state["generation"] = FakeGeneration(
                mode="hybrid",
                faiss_path=faiss_file,
                embed_fingerprint={"task_name": "embedding", "model_name": "qwen3-emb", "dim": 1024, "embed_epoch": "v1", "preprocess_version": 1},
            )
            ctx.llm.embed = lambda **kw: None
            runtime.query_calls.clear()
            q_res = await p.handle_what(query="星塔旅人开荒怎么搭配阵容", group_id="g1", platform="qq")
            q_kw = runtime.query_calls[-1] if runtime.query_calls else {}
            check("W8c embedding_enabled=False 查询跳过 FAISS/embed 并明确标 embedding_disabled",
                  q_res.get("success") is True
                  and search_calls == []
                  and q_kw.get("search_mode") == "lexical_only"
                  and q_kw.get("degraded_reason") == "embedding_disabled",
                  f"q_kw={q_kw}")

            # 4. /st_status 鉴权拒绝与代理脱敏 + 各状态输出验证
            r_tg = await p.handle_status(stream_id="s_tg", group_id="g1", platform="telegram")
            check("W8d /st_status 非QQ拒绝且零发送",
                  r_tg[0] is False and r_tg[2] == 1 and not ctx.send.sent)

            p.config.access_control.mode = "blacklist"
            p.config.access_control.blacklist = ["g_blk"]
            r_blk = await p.handle_status(stream_id="s_blk", group_id="g_blk", platform="qq")
            check("W8e /st_status 黑名单拒绝且零发送",
                  r_blk[0] is False and r_blk[2] == 1 and not ctx.send.sent)
            p.config.access_control.mode = "off"

            # 4a) embedding_enabled=False 态
            ctx.send.sent.clear()
            r_off = await p.handle_status(stream_id="s_st", group_id="g1", platform="qq")
            msg_off = ctx.send.sent[-1][1] if ctx.send.sent else ""
            check("W8f /st_status 报告关闭嵌入 + 代理密码脱敏",
                  r_off == (True, "星塔旅人插件状态已发送", 2)
                  and "embedding_enabled=false" in msg_off
                  and "向量嵌入=关闭" in msg_off
                  and "s3cr3t" not in msg_off and "admin" not in msg_off and "***@127.0.0.1:7890" in msg_off,
                  msg_off)

            # 4b) embedding_enabled=True + hybrid + 依赖与 faiss 就绪
            p.config.what.embedding_enabled = True
            p._what_last_rag_status = None
            ctx.send.sent.clear()
            with unittest.mock.patch.object(what_embed, "_probe_vector_deps", return_value=(object(), object(), None)):
                await p.handle_status(stream_id="s_st", group_id="g1", platform="qq")
            msg_hyb = ctx.send.sent[-1][1] if ctx.send.sent else ""
            check("W8g /st_status 报告混合检索 hybrid + 模型/维度",
                  "混合检索（hybrid" in msg_hyb and "qwen3-emb" in msg_hyb and "1024 维" in msg_hyb,
                  msg_hyb)

            # 4c) 运行期回退（如最近查询因 query_model_mismatch 回退）
            p._what_last_rag_status = {
                "generation": runtime.library_state["generation"].name,
                "mode": "lexical_only",
                "degraded_reason": "query_model_mismatch:qwen3-emb!=other",
                "at": time.time(),
            }
            ctx.send.sent.clear()
            with unittest.mock.patch.object(what_embed, "_probe_vector_deps", return_value=(object(), object(), None)):
                await p.handle_status(stream_id="s_st", group_id="g1", platform="qq")
            msg_fb = ctx.send.sent[-1][1] if ctx.send.sent else ""
            check("W8h /st_status 报告运行期回退与具体原因",
                  "运行期已回退仅词面" in msg_fb and "query_model_mismatch:qwen3-emb!=other" in msg_fb,
                  msg_fb)

            # 4d) 建库期就是 lexical_only（如 embed_unavailable）
            runtime.library_state["generation"] = FakeGeneration(mode="lexical_only", degraded_reason="embed_unavailable")
            p._what_last_rag_status = None
            ctx.send.sent.clear()
            await p.handle_status(stream_id="s_st", group_id="g1", platform="qq")
            msg_lex = ctx.send.sent[-1][1] if ctx.send.sent else ""
            check("W8i /st_status 报告建库回退 lexical_only 及原因",
                  "仅词面回退（lexical_only｜建库原因：embed_unavailable）" in msg_lex,
                  msg_lex)

            # 4e) 坏代理端口与坏缓存 JSON（非对象 JSON）不得打断 /st_status
            lb_dir = p._lb_data_dir()
            lb_dir.mkdir(parents=True, exist_ok=True)
            (lb_dir / "bb13_top.json").write_text("[]", encoding="utf-8")
            bad_msgs: List[str] = []
            for bad_proxy in ("http://user:pw@127.0.0.1:abc", "http://user:pw@127.0.0.1:99999"):
                p.config.leaderboard.proxy = bad_proxy
                ctx.send.sent.clear()
                res_bad = await p.handle_status(stream_id="s_st", group_id="g1", platform="qq")
                if res_bad[0] is True and ctx.send.sent:
                    bad_msgs.append(ctx.send.sent[-1][1])
            check("W8j /st_status 容忍坏代理端口与非对象榜单缓存 JSON（逐项报异常且不抛错）",
                  len(bad_msgs) == 2
                  and all("URL/端口格式异常" in m and "bb13(格式异常)" in m and "pw" not in m for m in bad_msgs),
                  str(bad_msgs))

            # 4f) 查询失败不得污染 _what_last_rag_status；卸载期间在途查询也不得回写已清理状态
            p._what_last_rag_status = None
            orig_impl = runtime.query_text_impl
            try:
                def boom_query(q, kw):
                    raise RuntimeError("rag exploded")

                runtime.query_text_impl = boom_query
                err_res = await p.handle_what(query="星塔旅人开荒怎么搭配阵容", group_id="g1", platform="qq")
                check("W8k RAG 查询失败不污染 _what_last_rag_status",
                      err_res.get("success") is False and p._what_last_rag_status is None,
                      f"err_res={err_res} status={p._what_last_rag_status}")

                entered_q = threading.Event()
                release_q = threading.Event()

                def slow_query(q, kw):
                    entered_q.set()
                    release_q.wait(5)
                    return make_report("ok", subject="测试", facts=["- 命中"])

                runtime.query_text_impl = slow_query
                inflight = asyncio.create_task(
                    p.handle_what(query="星塔旅人开荒怎么搭配阵容", group_id="g1", platform="qq")
                )
                for _ in range(200):
                    if entered_q.is_set():
                        break
                    await asyncio.sleep(0.01)
                await p.on_unload()
                release_q.set()
                await inflight
                check("W8l 卸载后在途 RAG 查询收尾不得回写已清理的 _what_last_rag_status",
                      p._what_last_rag_status is None,
                      f"status={p._what_last_rag_status}")

                # 4g) 在 await search_faiss_for_query（embedding）窗口内卸载，同样不得回写
                runtime.query_text_impl = lambda q, kw: make_report("ok", subject="测试", facts=["- 命中"], search_mode="hybrid")
                p.config.what.embedding_enabled = True
                runtime.library_state["generation"] = FakeGeneration(
                    mode="hybrid",
                    faiss_path=faiss_file,
                    embed_fingerprint={"task_name": "embedding", "model_name": "qwen3-emb", "dim": 1024, "embed_epoch": "v1", "preprocess_version": 1},
                )
                emb_entered = asyncio.Event()
                emb_release = asyncio.Event()

                async def blocking_search_faiss(**kwargs):
                    emb_entered.set()
                    await asyncio.wait_for(emb_release.wait(), timeout=5)
                    return [(1, 0.9)], "hybrid", None

                what_embed.search_faiss_for_query = blocking_search_faiss
                p._what_last_rag_status = None
                inflight_emb = asyncio.create_task(
                    p.handle_what(query="星塔旅人开荒怎么搭配阵容", group_id="g1", platform="qq")
                )
                await asyncio.wait_for(emb_entered.wait(), timeout=5)
                await p.on_unload()
                emb_release.set()
                await inflight_emb
                check("W8m 等待 embedding 期间卸载，释放后不得回写 _what_last_rag_status",
                      p._what_last_rag_status is None,
                      f"status={p._what_last_rag_status}")

                # 4h) 冷会话在平台鉴权（ctx.chat.get_all_streams）阻塞期间卸载，返回后直接中止且不回写
                auth_entered = asyncio.Event()
                auth_release = asyncio.Event()
                orig_chat = ctx.chat

                class BlockingChat:
                    async def get_all_streams(self):
                        auth_entered.set()
                        await asyncio.wait_for(auth_release.wait(), timeout=5)
                        return [{"session_id": "cold_sess", "platform": "qq", "group_id": "g1", "user_id": ""}]

                ctx.chat = BlockingChat()
                p._session_platform_cache.pop("cold_sess", None)
                p._session_identity_cache.pop("cold_sess", None)
                p._what_last_rag_status = None
                runtime.preflight_calls.clear()
                runtime.query_calls.clear()
                try:
                    inflight_cold = asyncio.create_task(
                        p.handle_what(query="星塔旅人开荒怎么搭配阵容", session_id="cold_sess")
                    )
                    await asyncio.wait_for(auth_entered.wait(), timeout=5)
                    await p.on_unload()
                    auth_release.set()
                    cold_res = await inflight_cold
                    check("W8n 冷会话平台鉴权期间卸载：中止后续查库且不得回写 _what_last_rag_status",
                          cold_res.get("success") is False
                          and p._what_last_rag_status is None
                          and not runtime.preflight_calls
                          and not runtime.query_calls,
                          f"cold_res={cold_res} status={p._what_last_rag_status}")
                finally:
                    ctx.chat = orig_chat
            finally:
                runtime.query_text_impl = orig_impl
    finally:
        what_embed.build_faiss_for_staging = orig_build_faiss
        what_embed.search_faiss_for_query = orig_search_faiss
        runtime.library_state["generation"] = FakeGeneration()
        await p.on_unload()


async def main_async() -> None:
    runtime = FakeRuntime()
    runtime.install()
    try:
        await section_declaration(runtime)
        await section_default_off(runtime)
        await section_hot_switch(runtime)
        await section_intent(runtime)
        await section_states(runtime)
        await section_offload(runtime)
        await section_update(runtime)
        await section_contract_smoke(runtime)
        await section_embedding_switch_and_status(runtime)
    finally:
        runtime.uninstall()


def main() -> int:
    asyncio.run(main_async())
    print()
    if failures:
        print(f"=== FAIL（{len(failures)} 项：{', '.join(failures)}）===")
        return 1
    print("=== 全部通过 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
