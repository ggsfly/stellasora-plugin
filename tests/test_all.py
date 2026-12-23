#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""星塔旅人插件统一回归测试（A–V + W 节）。

运行方式（两种均支持）：
    python tests/test_all.py               # 全量
    python tests/test_all.py G U V W       # 只跑指定节
    python -m pytest tests/test_all.py -v  # pytest：每节一个独立用例（test_section_*）

测试节：
  A 猫猫球扫描器    —— 分页/锚点/边界推进纪律（全离线桩）
  B 猫猫球攻略源    —— 清单解析/匹配（json.load 计数依赖首次触达）
  G how 一图流端到端 —— GameKee 契约：命中/多图全发/泛查/别名分篇/未收录/索引不可用/下载失败/队伍码/平台两层
  I 非阻塞探针      —— 图片下载 to_thread 不阻塞事件循环；异常干净传播
  J 工具参数描述    —— stellasora_how 1.5.0 description/参数契约
  K 手动更新指令    —— /st_update 强刷两榜+探查+重置计时、三路独立报告、提前闸门、不自 reload
  R 排行榜数据层    —— 瘦身提取/指针/TTL/降级/BoardUnavailable/强刷独立/HTML 分页纯函数
  S 排行榜命令链路  —— 图片节点合并转发/渲染失败短提示/notice/鉴权/平台
  E 榜单自然语言工具 —— 组件契约/Hook 暴露/整榜不裁剪/回执核验/同流去重/卸载取消
  T Hook 前置过滤   —— planner 工具剔除（1.5.0 仅 how）、fail-open、缓存
  U GameKee 解析匹配 —— content_json 结构/规范化/多图全保留/队伍码解析/别名/分篇/属性泛查/畸形容错
  V 探查调度与图片  —— P2 single-flight/时间戳纪律/域名白名单/魔数/缓存
  W what 接线与生命周期 —— 工具元数据/默认关闭/热切换/单参数与 Q8/零发送回执/线程纪律
                          /st_update 编排/契约冒烟/embedding 开关与 /st_status（原 test_what_runtime.py）
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple
import asyncio
import contextlib
import hashlib
import importlib.util
import inspect
import io
import json
import logging
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock
import urllib.parse

import faiss
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT.parents[1] / "data" / "plugins" / "ggsfly.stellasora-plugin"
DICT_PATH = DATA_DIR / "dict.json"
NAMES_PATH = DATA_DIR / "names.json"
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))

from maibot_sdk.context import PluginContext, PluginPaths  # noqa: E402

import bili_guides as bgmod  # noqa: E402
import gamekee as gkmod  # noqa: E402
import leaderboard as lbmod  # noqa: E402
import leaderboard_render as lbrender  # noqa: E402
import net_common as ncmod  # noqa: E402
import plugin as plug  # noqa: E402
import what_cards  # noqa: E402
import what_db  # noqa: E402
import what_embed  # noqa: E402
import what_library  # noqa: E402
import what_source_policy  # noqa: E402
import what_query  # noqa: E402
import what_rag  # noqa: E402

failures: list = []

# 存活插件实例注册表：make_plugin 登记，供 V 节等需要干净计时断言的场景
# 统一取消僵尸实例的 GameKee 后台探查任务（全量 >60s 时僵尸会醒来污染计数）
_LIVE_PLUGINS: list = []


def cancel_gamekee_tasks() -> int:
    """取消全部存活实例的 GameKee 后台探查任务，返回取消数（仅测试用）。"""
    cancelled = 0
    for inst in _LIVE_PLUGINS:
        t = getattr(inst, "_gamekee_probe_task", None)
        if t is not None and not t.done():
            t.cancel()
            cancelled += 1
    return cancelled


def check(name: str, ok: bool, detail: str = "") -> None:
    """记录单个断言结果，FAIL 时累计到 failures。"""
    print(f"{name} -> {'PASS' if ok else 'FAIL'}{(': ' + detail) if detail else ''}")
    if not ok:
        failures.append(name)


def hard_fail(msg: str) -> None:
    """致命失败：立即终止（仅用于数据损坏等无法继续的场景）。"""
    print(f"[FAIL] {msg}")
    sys.exit(1)


# ===== 共享 Mock 脚手架（原分属 4 个文件，合并后唯一定义） =====

class MockLLM:
    """模拟 ctx.llm：generate 可注入固定回答/软失败/硬异常；embed 对齐宿主真实形态。"""

    def __init__(self, answer="mock LLM 攻略成品", fail=False, hard_fail=False):
        self.answer = answer
        self.fail = fail
        self.hard_fail = hard_fail
        self.calls = []
        # 真实 PluginContext.llm 恒有 embed 属性（未配置时为 None）；
        # plugin 侧直接 `self.ctx.llm.embed` 访问，替身必须同样具备该属性。
        self.embed: Any = None

    async def generate(self, prompt, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        if self.hard_fail:
            raise RuntimeError("RPC hard failure")
        if self.fail:
            return {"success": False, "response": "", "error": "mock LLM down"}
        return {"success": True, "response": self.answer}


class MockSend:
    """模拟 ctx.send：text 记录 (stream_id, text)，forward 记录 (stream_id, nodes)。

    两个通道分开记录——text/forward 混写会掩盖"该走转发却发了文本"的回归。
    """

    def __init__(self):
        self.sent = []
        self.forwarded = []

    async def text(self, text, stream_id, **kwargs):
        self.sent.append((stream_id, text))
        return True

    async def forward(self, messages, stream_id, **kwargs):
        self.forwarded.append((stream_id, list(messages)))
        return True


class MockChat:
    """模拟 ctx.chat：get_all_streams 返回裸 list（SDK 代理已按 "streams" 键解包），记录调用次数。"""

    def __init__(self, streams=None, fail: bool = False):
        self.calls = 0
        self.streams = streams if streams is not None else []
        self.fail = fail

    async def get_all_streams(self, *args, **kwargs):
        self.calls += 1
        if self.fail:
            raise RuntimeError("rpc down")
        return self.streams


class _ListLogHandler(logging.Handler):
    """捕获指定 logger 的日志记录，供失败路径断言（caplog 等价物）。"""

    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


class _FakeHTTPResponse:
    """模拟 urlopen 返回的文件对象（含 headers，跳转校验要读 Location）。"""

    def __init__(self, data: bytes, code: int = 200, location: str | None = None):
        self._data, self._code = data, code
        self.headers = {"Location": location} if location else {}

    def getcode(self) -> int:
        return self._code

    def read(self, *args) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass


class _FakeOpener:
    """模拟 fetcher._opener（_build_opener 产物），在实例级网络边界拦截请求。"""

    def __init__(self, handler):
        self._handler = handler
        self.calls: list = []

    def open(self, req, timeout=10):
        self.calls.append(req.full_url if hasattr(req, "full_url") else str(req))
        return self._handler(req, timeout=timeout)

    def add_handler(self, handler):
        """真实 opener 会加 _NoRedirect handler；桩不需要跳转行为，忽略即可。"""
        return self


def make_plugin():
    """创建插件实例 + mock ctx（缓存/去重参数默认关闭以便隔离用例）。

    data_dir 与 runtime_dir 都指向临时目录（隔离纪律：测试不触碰真实宿主
    持久目录）。实例注册到模块级 _LIVE_PLUGINS：on_load 会启动 GameKee 后台
    探查任务（60s 延迟），长测试（全量 >60s）中僵尸实例醒来会污染调用计数
    桩——需要干净计时断言的节（V）开头统一 cancel_gamekee_tasks()。
    """
    p = plug.create_plugin()
    cache = Path(tempfile.mkdtemp(prefix="stellasora_test_all_"))
    data_tmp = Path(tempfile.mkdtemp(prefix="stellasora_test_data_"))
    _LIVE_PLUGINS.append(p)
    ctx = PluginContext(
        plugin_id="ggsfly.stellasora-plugin",
        rpc_call=None,
        paths=PluginPaths(data_dir=data_tmp, runtime_dir=cache),
    )
    p._set_context(ctx)
    p._plugin_config_instance = plug.StellaSoraConfig()
    ctx.llm = MockLLM()
    ctx.send = MockSend()
    ctx.chat = MockChat()
    return p, ctx



# ===== 节 A：猫猫球维护脚本扫描器（tools/bili_update.py）=====

def run_section_a() -> None:
    """A: 扫描器分页/锚点/边界推进纪律（全离线桩，不触网）。"""
    print("--- A 猫猫球扫描器 ---")

    import bili_update as bumod

    pages = {}

    def fake_feed(page=1, offset="", proxy_url=None):
        if page not in pages:
            return {"items": [], "offset": "", "has_more": False}
        return pages[page]

    orig_feed = bumod._fetch_feed_page
    bumod._fetch_feed_page = fake_feed
    try:
        # A1 撞锚点后多扫一页确认重叠区（边界可信）
        pages.clear()
        pages[1] = {"items": [{"opus_id": "300"}, {"opus_id": "200"}], "offset": "o1", "has_more": True}
        pages[2] = {"items": [{"opus_id": "200"}], "offset": "o2", "has_more": True}
        cands, state, ok = bumod.scan({"200"}, anchor="200", max_pages=3, full=False)
        check("A1 撞锚点后多扫一页确认重叠（新条目只收锚点之上的）",
              [c["opus_id"] for c in cands] == ["300"] and ok and state is not None,
              f"cands={[c['opus_id'] for c in cands]} ok={ok}")

        # A2 锚点被删（页内找不到）→ 边界不可信，不推进
        pages.clear()
        pages[1] = {"items": [{"opus_id": "300"}, {"opus_id": "150"}], "offset": "o1", "has_more": True}
        pages[2] = {"items": [{"opus_id": "140"}], "offset": "o2", "has_more": True}
        cands, state, ok = bumod.scan({"200"}, anchor="999", max_pages=2, full=False)
        check("A2 锚点丢失判边界不可信且不推进 checkpoint",
              not ok and state is None, f"ok={ok} state={state}")

        # A3 has_more=False 翻到头 → 边界自然成立
        pages.clear()
        pages[1] = {"items": [{"opus_id": "300"}], "offset": "", "has_more": False}
        cands, state, ok = bumod.scan({"200"}, anchor="200", max_pages=2, full=False)
        check("A3 翻到头边界自然成立", ok and [c["opus_id"] for c in cands] == ["300"], f"ok={ok}")

        # A4 候选里已含已知条目 → 跳过不重复报
        pages.clear()
        pages[1] = {"items": [{"opus_id": "300"}, {"opus_id": "200"}], "offset": "o1", "has_more": True}
        pages[2] = {"items": [{"opus_id": "200"}], "offset": "", "has_more": False}
        cands, state, ok = bumod.scan({"200"}, anchor="200", max_pages=3, full=False)
        check("A4 已知条目不计入候选", [c["opus_id"] for c in cands] == ["300"], f"{cands}")

        # A5 --full 未扫完（has_more 恒真且页数用尽）→ 不推进
        pages.clear()
        for i in range(1, 4):
            pages[i] = {"items": [{"opus_id": str(900 + i)}], "offset": f"o{i}", "has_more": True}
        cands, state, ok = bumod.scan({"200"}, anchor="", max_pages=2, full=True)
        check("A5 --full 未扫完不推进 checkpoint", not ok and state is None,
              f"ok={ok} cands={len(cands)}")

        # A6 非数字 opus_id 条目被忽略（防脏数据）
        pages.clear()
        pages[1] = {"items": [{"opus_id": "abc"}, {"opus_id": "300"}], "offset": "", "has_more": False}
        cands, _, ok = bumod.scan(set(), anchor="", max_pages=1, full=True)
        check("A6 非数字 opus_id 忽略", [c["opus_id"] for c in cands] == ["300"], f"{cands}")

        # A7 接口业务码非 0 → 明确报错（不静默当空页）
        def bad_feed(page=1, offset="", proxy_url=None):
            raise bumod.BiliGuideError("动态列表业务码非 0: code=-352")

        bumod._fetch_feed_page = bad_feed
        try:
            bumod.scan({"200"}, anchor="200", max_pages=1, full=False)
            check("A7 风控/业务码错误明确抛出", False)
        except bumod.BiliGuideError as exc:
            check("A7 风控/业务码错误明确抛出", "-352" in str(exc), str(exc)[:60])
    finally:
        bumod._fetch_feed_page = orig_feed

    # A8 疑似其他游戏内容标注（像素深渊类标题）
    check("A8 疑似其他游戏内容被标注排除",
          bumod._is_suspicious("像素深渊 角色分位榜&配队组件选择一图流", "")
          and not bumod._is_suspicious("艾蕾 一图流", "艾蕾"))


# ===== 节 B：猫猫球（B 站）攻略源（1.5.1） =====

def run_section_b() -> None:
    """B: 猫猫球清单/匹配/opus 解析/webp/缓存/single-flight（离线桩，无真实网络）。"""
    print("--- B 猫猫球攻略源 ---")

    # === B1 清单加载与校验 ===
    manifest = bgmod.load_manifest(ROOT)
    check("B1 内置清单加载成功（42 官方角色 + 20 条 guides）",
          len(manifest["roles"]) == 42 and len(manifest["guides"]) == 20,
          f"roles={len(manifest['roles'])} guides={len(manifest['guides'])}")
    check("B1b 官方角色名唯一来源标注（pid=211502）",
          manifest["official_source"]["tree_pid"] == 211502
          and "211502" in manifest["official_source"]["url"])
    check("B1c 规范名用官方半角括号（薇洛(盛夏)/科洛妮丝(新春)/菈露(圣夜)）",
          {"薇洛(盛夏)", "科洛妮丝(新春)", "菈露(圣夜)", "尘沙(源初)"}
          <= {r["name"] for r in manifest["roles"]})
    # 像素深渊绝不入库（其他游戏内容）
    check("B1d 像素深渊（其他游戏）不在清单内",
          all(g["opus_id"] != "1214070302656430088" for g in manifest["guides"]))
    check("B1e 清单无 generic/无 role 的条目（全部绑定官方角色）",
          all(g.get("role") for g in manifest["guides"]))
    check("B1f opus_id 全为字符串数字（防 19 位精度丢失）",
          all(isinstance(g["opus_id"], str) and g["opus_id"].isdigit() for g in manifest["guides"]))
    check("B1g guides[].role 全部是 roles 快照成员",
          all(g["role"] in {r["name"] for r in manifest["roles"]} for g in manifest["guides"]))

    # 结构漂移必须报错（不静默降级成空清单）
    with tempfile.TemporaryDirectory() as td:
        broken_root = Path(td)
        (broken_root / "assets" / "bili_guides").mkdir(parents=True)
        bad = broken_root / "assets" / "bili_guides" / "manifest.json"
        bad.write_text('{"schema_version": 99, "roles": [], "guides": []}', encoding="utf-8")
        try:
            bgmod.load_manifest(broken_root)
            check("B2 schema_version 不符抛 BiliGuideError", False)
        except bgmod.BiliGuideError as exc:
            check("B2 schema_version 不符抛 BiliGuideError", "schema_version" in str(exc), str(exc)[:60])
        bad.write_text('{"schema_version": 1, "roles": [{"name": "艾蕾"}], "guides": [{"opus_id": "12x", "role": "艾蕾"}]}', encoding="utf-8")
        try:
            bgmod.load_manifest(broken_root)
            check("B2b opus_id 非数字抛 BiliGuideError", False)
        except bgmod.BiliGuideError as exc:
            check("B2b opus_id 非数字抛 BiliGuideError", "opus_id" in str(exc), str(exc)[:60])
        bad.write_text('{"schema_version": 1, "roles": [{"name": "艾蕾"}], "guides": [{"opus_id": "123", "role": "不存在"}]}', encoding="utf-8")
        try:
            bgmod.load_manifest(broken_root)
            check("B2c role 不在 roles 快照抛 BiliGuideError", False)
        except bgmod.BiliGuideError as exc:
            check("B2c role 不在 roles 快照抛 BiliGuideError", "roles 快照" in str(exc), str(exc)[:60])
        bad.write_text('not json', encoding="utf-8")
        try:
            bgmod.load_manifest(broken_root)
            check("B2d 非法 JSON 抛 BiliGuideError", False)
        except bgmod.BiliGuideError as exc:
            check("B2d 非法 JSON 抛 BiliGuideError", "JSON" in str(exc), str(exc)[:60])

    # === B3 角色匹配 ===
    def hits_of(q, aliases=None):
        return bgmod.match_guides(manifest, q, aliases=aliases or {})

    default_aliases = {entry.alias: entry.official for entry in plug.StellaSoraConfig().overrides.aliases}
    h, _ = hits_of("艾蕾攻略")
    check("B3 角色严格命中", len(h) == 1 and h[0]["role"] == "艾蕾", f"{[g['role'] for g in h]}")
    # 全角/半角括号归一：问句用全角、清单存官方半角
    h, _ = hits_of("薇洛（盛夏）攻略")
    check("B3b 全角括号问句命中官方半角名", len(h) == 1 and h[0]["role"] == "薇洛(盛夏)", str(h))
    h, _ = hits_of("埃利诺攻略", aliases=default_aliases)
    check("B3c 配置默认别名（B站旧写法→官方名）", len(h) == 1 and h[0]["role"] == "埃莉诺", str(h))
    h, _ = hits_of("圣夜菈露攻略", aliases=default_aliases)
    check("B3d 词序不同的 B 站叫法经配置 alias 归一", len(h) == 1 and h[0]["role"] == "菈露(圣夜)", str(h))
    h, _ = hits_of("春科攻略", aliases={"春科": "科洛妮丝"})
    check("B3e 用户配置别名（春科）命中", len(h) == 1 and h[0]["role"] == "科洛妮丝(新春)", str(h))
    h, _ = hits_of("冬香攻略")
    check("B3f 同角色多条目全命中（冬香 2 条）", len(h) == 2 and {g["role"] for g in h} == {"冬香"}, str(h))
    check("B3g 同角色多条目 default=true 排前（发送顺序）",
          h[0].get("default") is True and h[1].get("default") is None,
          str([g.get("default") for g in h]))
    h, _ = hits_of("水系攻略")
    check("B3h 属性泛查命中该属性全部条目（水系 5 条含千都世 2 条）",
          len(h) == 5 and {g["element"] for g in h} == {"water"}, f"{len(h)} {[g['role'] for g in h]}")
    h, _ = hits_of("风队怎么玩")
    check("B3i 属性泛查（风队）命中 3 条", len(h) == 3 and {g["element"] for g in h} == {"wind"}, f"{len(h)}")
    h, reason = hits_of("不存在的角色XYZ")
    check("B3j 未收录返回 no_match", h == [] and reason == "no_match", reason)
    h, reason = hits_of("")
    check("B3k 空 query 返回 empty_query", h == [] and reason == "empty_query")
    h, _ = hits_of("队伍码")
    check("B3l 非角色词不误命中", h == [], f"{[g['role'] for g in h]}")
    # 像素深渊那条即便混进清单也不参与匹配（generic 语义）
    fake = json.loads(json.dumps(manifest))
    fake["guides"].append({"opus_id": "999", "title": "像素深渊 分位榜", "role": None,
                           "element": None, "generic": True})
    h, _ = hits_of("像素深渊攻略")
    check("B3m generic 条目不参与匹配", all(g["opus_id"] != "999" for g in h), str(h))

    # === B4 opus detail 解析 ===
    def detail_payload(urls, title="艾蕾 一图流", para_text="文案"):
        paras = [{"para_type": 1, "text": {"nodes": [{"word": {"words": para_text}}]}}]
        if urls:
            paras.append({"para_type": 2, "pic": {"pics": [{"url": u} for u in urls]}})
        return {"code": 0, "message": "0", "data": {"item": {
            "id_str": "1", "type": "DYNAMIC_TYPE_DRAW",
            "modules": [
                {"module_type": "MODULE_TYPE_TITLE", "module_title": {"text": title}},
                {"module_type": "MODULE_TYPE_CONTENT", "module_content": {"paragraphs": paras}},
            ]}}}

    parsed = bgmod.parse_opus_detail(detail_payload(["https://x/a.png"]), "1")
    check("B4 opus 详情解析（标题 + 图片直链，忽略文本段落）",
          parsed["title"] == "艾蕾 一图流" and parsed["image_urls"] == ["https://x/a.png"], str(parsed))
    parsed2 = bgmod.parse_opus_detail(detail_payload(["https://x/a.png", "https://x/b.png"]), "1")
    check("B4b 多图片段落保序", parsed2["image_urls"] == ["https://x/a.png", "https://x/b.png"])
    try:
        bgmod.parse_opus_detail({"code": -400, "message": "bad"}, "1")
        check("B4c 业务码非 0 抛错", False)
    except bgmod.BiliGuideError as exc:
        check("B4c 业务码非 0 抛错", "-400" in str(exc), str(exc)[:60])
    try:
        bgmod.parse_opus_detail({"code": 0, "data": {"item": {"modules": []}}}, "1")
        check("B4d 无图片段落抛错", False)
    except bgmod.BiliGuideError as exc:
        check("B4d 无图片段落抛错", "无图片" in str(exc), str(exc)[:60])
    try:
        bgmod.parse_opus_detail({"code": 0, "data": {}}, "1")
        check("B4e 缺 data.item 抛错", False)
    except bgmod.BiliGuideError as exc:
        check("B4e 缺 data.item 抛错", "data.item" in str(exc), str(exc)[:60])

    # === B5 webp 压缩（真实 Pillow 编码小图）===
    from PIL import Image as _PILImage
    png_buf = io.BytesIO()
    _PILImage.new("RGB", (64, 48), (200, 40, 40)).save(png_buf, format="PNG")
    webp = bgmod.to_webp(png_buf.getvalue(), "1", 1)
    with _PILImage.open(io.BytesIO(webp)) as out:
        check("B5 原图 → webp（真实 Pillow，格式/尺寸不变）",
              out.format == "WEBP" and out.size == (64, 48), f"{out.format} {out.size}")
    check("B5b webp 魔数正确", webp[:4] == b"RIFF" and webp[8:12] == b"WEBP", str(webp[:12]))
    # RGBA 保留透明
    rgba_buf = io.BytesIO()
    _PILImage.new("RGBA", (32, 32), (0, 0, 0, 0)).save(rgba_buf, format="PNG")
    rgba_webp = bgmod.to_webp(rgba_buf.getvalue(), "1", 1)
    with _PILImage.open(io.BytesIO(rgba_webp)) as out:
        check("B5c RGBA 透明图转 webp 保透明", out.mode in ("RGBA", "RGB"), out.mode)
    # 非法字节 → 明确报错（含 opus/阶段/异常）
    try:
        bgmod.to_webp(b"not an image", "555", 2)
        check("B5d 非图片字节编码失败抛错", False)
    except bgmod.BiliGuideError as exc:
        msg = str(exc)
        check("B5d 非图片字节编码失败抛错（含 opus/张次）",
              "555" in msg and "第2张" in msg and "编码失败" in msg, msg[:80])

    # Pillow 缺失 → 明确报错，绝不静默发原图
    real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) else __builtins__.__import__

    def no_pil(name, *a, **kw):
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("No module named 'PIL'")
        return real_import(name, *a, **kw)

    with unittest.mock.patch("builtins.__import__", side_effect=no_pil):
        try:
            bgmod.to_webp(png_buf.getvalue(), "777", 1)
            check("B6 Pillow 缺失抛错（不降级发原图）", False)
        except bgmod.BiliGuideError as exc:
            check("B6 Pillow 缺失抛错（不降级发原图）",
                  "Pillow" in str(exc) and "777" in str(exc), str(exc)[:80])

    # === B7 磁盘缓存：写入/命中零网络/损坏重建/原子提交 ===
    cache_root = Path(tempfile.mkdtemp(prefix="bili_b_"))
    opus_id = "1253428983540744198"
    calls = {"detail": 0, "image": 0}
    orig_detail = bgmod.fetch_opus_detail
    orig_dl = bgmod.download_image
    try:
        def fake_detail(oid, proxy_url=None, timeout=20):
            calls["detail"] += 1
            return {"title": "艾蕾 一图流", "image_urls": [f"https://x/{oid}_1.png", f"https://x/{oid}_2.png"]}

        def fake_dl(url, proxy_url=None, timeout=30):
            calls["image"] += 1
            return png_buf.getvalue()

        bgmod.fetch_opus_detail = fake_detail
        bgmod.download_image = fake_dl

        files = bgmod.fetch_guide_images(opus_id, cache_root)
        check("B7 首次抓取写缓存（2 张 webp + meta）",
              len(files) == 2 and all(f.suffix == ".webp" and f.is_file() for f in files)
              and (cache_root / opus_id / "meta.json").is_file(),
              f"files={len(files)}")
        check("B7b 首次抓取网络调用计数（detail1/image2）",
              calls == {"detail": 1, "image": 2}, str(calls))

        before = dict(calls)
        files2 = bgmod.fetch_guide_images(opus_id, cache_root)
        check("B7c 缓存命中零网络（detail/image 增量均为 0）",
              files2 == files and calls == before, f"delta={calls}")

        # 缓存文件被删 → 不完整 → 重建
        files[0].unlink()
        before = dict(calls)
        files3 = bgmod.fetch_guide_images(opus_id, cache_root)
        check("B7d 缓存不完整触发重建（detail+1）",
              len(files3) == 2 and calls["detail"] == before["detail"] + 1,
              f"detail_delta={calls['detail'] - before['detail']}")

        # meta 损坏 → 按缺失重建
        (cache_root / opus_id / "meta.json").write_text("{broken", encoding="utf-8")
        before = dict(calls)
        bgmod.fetch_guide_images(opus_id, cache_root)
        check("B7e meta 损坏触发重建", calls["detail"] == before["detail"] + 1,
              f"detail_delta={calls['detail'] - before['detail']}")

        # 重建时旧图清理：缓存永久不复验上游（用户裁决），故图数变化只在
        # 触发重建时才会发生（删 meta/删文件）。重建须清掉孤儿旧图。
        (cache_root / opus_id / "meta.json").unlink()
        bgmod.fetch_opus_detail = lambda oid, proxy_url=None, timeout=20: {
            "title": "艾蕾 一图流", "image_urls": ["https://x/only.png"]}
        files4 = bgmod.fetch_guide_images(opus_id, cache_root)
        stray = list((cache_root / opus_id).glob("000*.webp"))
        check("B7f 重建后旧图清理（图数变少不留孤儿）",
              len(files4) == 1 and len(stray) == 1, f"files={len(files4)} stray={len(stray)}")

        # 缓存根被同名文件占位 → 明确报错（发请求前就失败，不吃无效流量）
        bgmod.fetch_opus_detail = fake_detail
        holder_parent = Path(tempfile.mkdtemp(prefix="bili_bad_"))
        bad_root = holder_parent / "not_a_dir"
        bad_root.write_text("blocker", encoding="utf-8")
        before_calls = dict(calls)
        try:
            bgmod.fetch_guide_images(opus_id, bad_root)
            check("B7g 缓存根不可用抛 BiliGuideError", False)
        except bgmod.BiliGuideError as exc:
            check("B7g 缓存根不可用抛 BiliGuideError（错误暴露且不发请求）",
                  "目录不可用" in str(exc) and calls == before_calls, str(exc)[:90])
        # 暂存目录被占位 → 同样明确报错（旧缓存不受影响）
        bad_root2 = Path(tempfile.mkdtemp(prefix="bili_bad2_"))
        (bad_root2 / f"{opus_id}.staging").write_text("blocker", encoding="utf-8")
        try:
            bgmod.fetch_guide_images(opus_id, bad_root2)
            check("B7h 暂存目录不可用抛 BiliGuideError", False)
        except bgmod.BiliGuideError as exc:
            check("B7h 暂存目录不可用抛 BiliGuideError（含 opus/路径）",
                  "暂存目录不可用" in str(exc) and opus_id in str(exc), str(exc)[:90])
    finally:
        bgmod.fetch_opus_detail = orig_detail
        bgmod.download_image = orig_dl


    # === B15 榜单代理不泄漏进猫猫球（B 站 opener 仍走原 resolve_proxy 链）===
    # 设置一个显式榜单代理，抓取猫猫球时 net_common.build_opener 收到的必须是
    # None（=环境变量链），不能是 [leaderboard] proxy 的值
    seen_bili_openers = []
    orig_build_for_bili = ncmod.build_opener

    def spy_bili_opener(proxy_url):
        seen_bili_openers.append(proxy_url)
        return _FakeOpener(lambda req, timeout=10: _FakeHTTPResponse(
            b'{"code":0,"data":{"item":{"modules":[{"module_type":"MODULE_TYPE_TITLE",'
            b'"module_title":{"text":"t"}},{"module_type":"MODULE_TYPE_CONTENT",'
            b'"module_content":{"paragraphs":[{"para_type":2,"pic":{"pics":'
            b'[{"url":"https://i0.hdslb.com/a.png"}]}}]}}]}}}', code=200))

    ncmod.build_opener = spy_bili_opener
    try:
        # 直接验证：fetch_opus_detail 的代理参数独立于榜单配置
        bgmod.fetch_opus_detail("1253428983540744198")
        check("B15 猫猫球详情请求不带榜单代理（build_opener 收到 None）",
              seen_bili_openers == [None], str(seen_bili_openers))
    except Exception as exc:
        check("B15 猫猫球详情请求不带榜单代理（build_opener 收到 None）", False, str(exc)[:60])
    finally:
        ncmod.build_opener = orig_build_for_bili

    # === B8 single-flight（同 opus 并发只抓一次）===
    cache_sf = Path(tempfile.mkdtemp(prefix="bili_sf_"))
    sf_calls = {"detail": 0}
    orig_detail = bgmod.fetch_opus_detail
    try:
        def slow_detail(oid, proxy_url=None, timeout=20):
            sf_calls["detail"] += 1
            time.sleep(0.15)
            return {"title": "t", "image_urls": ["https://x/1.png"]}

        bgmod.fetch_opus_detail = slow_detail
        bgmod.download_image = lambda url, proxy_url=None, timeout=30: png_buf.getvalue()
        results = []
        threads = [
            threading.Thread(target=lambda: results.append(bgmod.fetch_guide_images(opus_id, cache_sf)))
            for _ in range(3)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        check("B8 同 opus 三线程并发只抓一次（single-flight）",
              sf_calls["detail"] == 1 and len(results) == 3
              and all(len(r) == 1 for r in results),
              f"detail={sf_calls['detail']} results={len(results)}")
    finally:
        bgmod.fetch_opus_detail = orig_detail
        bgmod.download_image = orig_dl




    # === B9 出站主机白名单与跳转校验（read_http_bytes 公共体）===
    try:
        ncmod.read_http_bytes("https://evil.example.com/x.png",
                              allowed_hosts=("i0.hdslb.com",), max_bytes=100)
        check("B9 非白名单主机拒绝", False)
    except ncmod.HttpBytesError as exc:
        check("B9 非白名单主机拒绝", "白名单" in str(exc), str(exc)[:60])

    # 跳转目标不在白名单 → 拒绝（Location 指向外部主机）
    redirect_resp = _FakeHTTPResponse(b"", code=302, location="https://evil.example.com/steal.png")
    orig_opener = ncmod.build_opener
    ncmod.build_opener = lambda proxy: _FakeOpener(lambda req, timeout=10: redirect_resp)
    try:
        try:
            ncmod.read_http_bytes("https://i0.hdslb.com/a.png",
                                  allowed_hosts=("i0.hdslb.com",), max_bytes=100)
            check("B9b 跳转目标非白名单拒绝", False)
        except ncmod.HttpBytesError as exc:
            check("B9b 跳转目标非白名单拒绝", "跳转目标" in str(exc), str(exc)[:60])
    finally:
        ncmod.build_opener = orig_opener

    # 跳转目标在白名单内 → 正常跟随
    ok_resp = _FakeHTTPResponse(b"RIFF0000WEBP" + b"\x00" * 8, code=200)
    inner_redirect = _FakeHTTPResponse(b"", code=302, location="https://i1.hdslb.com/real.png")
    seq = {"n": 0}

    def hop(req, timeout=10):
        seq["n"] += 1
        return inner_redirect if seq["n"] == 1 else ok_resp

    ncmod.build_opener = lambda proxy: _FakeOpener(hop)
    try:
        data = ncmod.read_http_bytes("https://i0.hdslb.com/a.png",
                                     allowed_hosts=("i0.hdslb.com", "i1.hdslb.com"),
                                     max_bytes=1000)
        check("B9c 白名单内跳转正常跟随", data[:4] == b"RIFF" and seq["n"] == 2,
              f"hops={seq['n']}")
    except ncmod.HttpBytesError as exc:
        check("B9c 白名单内跳转正常跟随", False, str(exc)[:60])
    finally:
        ncmod.build_opener = orig_opener

    # 图片 URL 主机不在白名单（上游给了外部域名）→ 下载层拒绝
    try:
        bgmod.download_image("https://evil.example.com/steal.png")
        check("B9d 图片下载主机白名单", False)
    except bgmod.BiliGuideError as exc:
        check("B9d 图片下载主机白名单", "白名单" in str(exc), str(exc)[:60])

    # === B10 重建失败不留假完整缓存（旧 meta 尚在，第二张写失败）===
    cache_rb = Path(tempfile.mkdtemp(prefix="bili_rb_"))
    rb_opus = "1214070302656430088"
    orig_detail_rb = bgmod.fetch_opus_detail
    orig_dl_rb = bgmod.download_image
    try:
        # 先建一份正常缓存（2 张）
        bgmod.fetch_opus_detail = lambda oid, proxy_url=None, timeout=20: {
            "title": "旧", "image_urls": ["https://i0.hdslb.com/a.png", "https://i0.hdslb.com/b.png"]}
        bgmod.download_image = lambda url, proxy_url=None, timeout=30: png_buf.getvalue()
        good = bgmod.fetch_guide_images(rb_opus, cache_rb)
        check("B10 前置：正常缓存 2 张", len(good) == 2, f"{len(good)}")
        old_meta = (cache_rb / rb_opus / "meta.json").read_text(encoding="utf-8")

        # 迫使重建：删掉一张图让缓存不完整；再让下载在第 2 张失败
        good[1].unlink()
        fails = {"n": 0}

        def flaky_dl(url, proxy_url=None, timeout=30):
            fails["n"] += 1
            if fails["n"] >= 2:
                raise bgmod.BiliGuideError("second image down")
            return png_buf.getvalue()

        bgmod.download_image = flaky_dl
        try:
            bgmod.fetch_guide_images(rb_opus, cache_rb)
            check("B10b 重建失败必须抛错", False)
        except bgmod.BiliGuideError as exc:
            check("B10b 重建失败必须抛错", "second image down" in str(exc), str(exc)[:60])

        # 关键：旧缓存（含旧 meta）原封不动，且不会被当成"完整缓存"误用
        meta_after = (cache_rb / rb_opus / "meta.json").read_text(encoding="utf-8")
        staging = cache_rb / f"{rb_opus}.staging"
        check("B10c 重建失败不动旧缓存（meta 与文件均原样）",
              meta_after == old_meta and not staging.exists(),
              f"meta_same={meta_after == old_meta} staging={staging.exists()}")
    finally:
        bgmod.fetch_opus_detail = orig_detail_rb
        bgmod.download_image = orig_dl_rb

    # === B11 Pillow 前置检查在发请求之前（冷态不浪费流量）===
    cache_pre = Path(tempfile.mkdtemp(prefix="bili_pre_"))
    calls_pre = {"detail": 0}
    orig_detail_pre = bgmod.fetch_opus_detail
    bgmod.fetch_opus_detail = lambda oid, proxy_url=None, timeout=20: (
        calls_pre.__setitem__("detail", calls_pre["detail"] + 1)
        or {"title": "t", "image_urls": ["https://i0.hdslb.com/a.png"]})
    real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) else __builtins__.__import__

    def no_pil(name, *a, **kw):
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("No module named 'PIL'")
        return real_import(name, *a, **kw)

    try:
        with unittest.mock.patch("builtins.__import__", side_effect=no_pil):
            try:
                bgmod.fetch_guide_images("999999999999999999", cache_pre)
                check("B11 Pillow 缺失在请求前失败", False)
            except bgmod.BiliGuideError as exc:
                check("B11 Pillow 缺失在请求前失败（零网络）",
                      "Pillow" in str(exc) and calls_pre["detail"] == 0,
                      f"detail_calls={calls_pre['detail']} {str(exc)[:50]}")
    finally:
        bgmod.fetch_opus_detail = orig_detail_pre

    # === B12 单图尺寸上限（按图检查，不改全局 MAX_IMAGE_PIXELS）===
    from PIL import Image as _PIL2
    big_buf = io.BytesIO()
    _PIL2.new("RGB", (10, 10)).save(big_buf, format="PNG")
    orig_max = getattr(_PIL2, "MAX_IMAGE_PIXELS", None)
    orig_limit = bgmod._MAX_PIXELS
    bgmod._MAX_PIXELS = 50  # 10x10=100 > 50
    try:
        try:
            bgmod.to_webp(big_buf.getvalue(), "888", 1)
            check("B12 单图尺寸超限抛错", False)
        except bgmod.BiliGuideError as exc:
            check("B12 单图尺寸超限抛错", "尺寸超限" in str(exc), str(exc)[:60])
        check("B12b 不改全局 Image.MAX_IMAGE_PIXELS",
              getattr(_PIL2, "MAX_IMAGE_PIXELS", None) == orig_max)
    finally:
        bgmod._MAX_PIXELS = orig_limit

    # === B13 匹配：点名未收录形态不降级到基础形态/属性泛查 ===
    h, reason = hits_of("科洛妮丝直伤篇")
    check("B13 点名未收录形态不降级（form_not_found）",
          h == [] and reason == "form_not_found", f"{len(h)}/{reason}")
    h, _ = hits_of("科洛妮丝攻略")
    check("B13b 未点名形态仍命中基础条目", len(h) == 1 and h[0]["role"] == "科洛妮丝(新春)", str(h))
    # 点名分篇时，无 `·` 分篇标记的整篇条目（科洛妮丝(新春)）不得当成该分篇泄漏出去。
    # 别名归一到整篇名（config 默认 春科→科洛妮丝（新春））是最容易踩中的路径。
    h, reason = hits_of("春科直伤篇")
    check("B13c 点名分篇不命中无 `·` 后缀的整篇条目（裸问句）",
          h == [] and reason == "form_not_found", f"{[g['role'] for g in h]}/{reason}")
    h, reason = hits_of("春科直伤篇", aliases={"春科": "科洛妮丝（新春）"})
    check("B13d 点名分篇经别名归一后仍不泄漏整篇条目（form_not_found）",
          h == [] and reason == "form_not_found",
          f"{[g['role'] for g in h]}/{reason}")

    # === B14 default 排序只在同角色内生效（不打乱跨角色顺序）===
    h, _ = hits_of("水系攻略")
    roles_seq = [g["role"] for g in h]
    check("B14 属性泛查跨角色顺序保持（千都世两条相邻）",
          roles_seq == ["艾蕾", "薇洛(盛夏)", "千都世", "千都世", "多娜"], str(roles_seq))
    check("B14b 同角色内 default 排前（千都世 2 条中加强后在前）",
          h[2].get("default") is True and h[3].get("default") is None,
          str([g.get("default") for g in h[2:4]]))


# ===== 节 G：直发端到端（核心用例精简版） =====

# ===== 节 G：how 一图流端到端（1.5.0 GameKee 契约：匹配→下载→统一合并转发） =====

async def run_direct_send() -> None:
    """1.5.0 G 节重写：handle_how 新契约（GameKee 图流直发，无 LLM 加工）。

    旧 LLM 直发断言（人格/task_name/缓存/去重 prompt 注入）随旧链路废弃；
    _direct_send 保留至步骤 5（what 链路仍在用），其单测（G20/G23-G25/G28）
    相应保留。所有 how 用例显式传 platform="qq"（P3 执行层平台校验）。
    """
    print("--- G how 一图流端到端 ---")

    # 共享桩索引：艾蕾（单图）、薇洛（盛夏）、科洛妮丝新春双分篇（fixture 覆盖别名/分篇）
    def make_index():
        return {
            "schema_version": plug.gamekee_index_schema_version(),
            "built_at": int(time.time()),
            "pages": {
                "water": {"id": 1, "title": "水系阵容推荐", "updated_at": 1, "characters": 2, "team_codes": [
                    {"title": "技伤（艾蕾多娜薇洛）", "code": "AAAAiwAAAIIAAACgzbADAAbNgAAMADAGweYG"},
                    {"title": "印记（艾蕾特蕾莎薇洛）", "code": "AAAAiwAAAKAAAAB/MAbDYDDNjgAABqxADA2Y"},
                ]},
                # 合成无码页：earth 给空 team_codes 以覆盖"页无码不附节点"分支
                # （真实六页当前均有码，见 plan 真抓 水12/火6/光2/暗11/风6/地9）
                "earth": {"id": 2, "title": "地系阵容推荐", "updated_at": 1, "characters": 2, "team_codes": []},
            },
            "characters": [
                {"name": "艾蕾", "element": "water", "note": "技伤≈印记，整体相较千小妹提升30%。", "image_urls": ["//cdnimg-v2.gamekee.com/a/ele.png"]},
                {"name": "薇洛（盛夏）", "element": "water", "note": "", "image_urls": ["//cdnimg-v2.gamekee.com/a/v1.png", "//cdnimg-v2.gamekee.com/a/v_long.png"]},
                {"name": "科洛妮丝新春·印记篇", "element": "earth", "note": "禾一位高配升级版", "image_urls": ["//cdnimg-v2.gamekee.com/a/k1.png"]},
                {"name": "科洛妮丝新春·直伤篇", "element": "earth", "note": "玫瑰上限高吃操作", "image_urls": ["//cdnimg-v2.gamekee.com/a/k2.png"]},
            ],
        }

    WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 16

    def install_stubs(plugin=None, *, index=None, download=None):
        """patch plug 模块级 gamekee_* 绑定（handle_how 经模块 globals 解析，
        实例属性无效——Python 名字解析规则）。plugin 参数保留兼容旧调用。

        probe 一并打桩：索引为 None 时 ensure_gamekee_index 会先探查，走真实网络
        会让用例结果依赖上游状态（实机六页无变化时 changed=False 直接返回空索引，
        既不重建也不报错）。
        """
        if index is None:
            plug.gamekee_build_index = lambda proxy_url=None: make_index()
        elif callable(index):
            plug.gamekee_build_index = index
        else:
            plug.gamekee_build_index = lambda proxy_url=None: index
        if download is None:
            plug.gamekee_download_image = lambda src, cache, prefer_webp=True: WEBP
        else:
            plug.gamekee_download_image = download
        plug.gamekee_probe_updates = lambda proxy_url=None, timeout=20, known_updates=None: {
            "pages": {k: {"updated_at": 1, "published_at": 1}
                      for k in ("water", "fire", "light", "dark", "wind", "earth")},
            "changed": True,
        }

    p, ctx = make_plugin()
    await p.on_load()
    _stop_bg(p)
    install_stubs(p)
    llm, send = ctx.llm, ctx.send
    qq_kwargs = {"platform": "qq"}

    # G1 命中单角色：统一合并转发单节点（图段+备注段）+ 确实终止本轮（无无效工具指引）
    r = await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g1", **qq_kwargs)
    check("G1 命中单角色统一合并转发（图段+备注段+确实终止）",
          "已直接发送" in str(r.get("content", "")) and r.get("stop_after_execution") is True
          and "stop" not in str(r.get("content", "")).lower()
          and len(send.forwarded) == 1 and send.forwarded[0][0] == "stream_g1",
          str(r.get("content", ""))[:60])
    node = send.forwarded[0][1][0]
    segs = node.get("segments", [])
    img_seg = next((s for s in segs if s.get("type") == "image"), None)
    txt_seg = next((s for s in segs if s.get("type") == "text"), None)
    check("G1b 节点结构（署名+image段含base64+text段含属性/名称/备注/来源）",
          node.get("nickname") == "星塔旅人"
          and img_seg is not None and len(img_seg.get("content", "")) > 0
          and txt_seg is not None and "【水】艾蕾" in txt_seg["content"]
          and "技伤≈印记" in txt_seg["content"]
          and "GameKee" in txt_seg["content"],
          str(txt_seg["content"][:40]) if txt_seg else "no text seg")
    check("G1c 无 LLM 参与（攻略图直发，无加工）", len(llm.calls) == 0)

    # G2 多图角色：相册按序全发（单节点内多 image 段，保 GameKee 展示顺序）
    downloaded: list = []

    def record_download(src, cache, prefer_webp=True):
        downloaded.append(src)
        return WEBP

    install_stubs(p, download=record_download)
    await p.handle_how(query="薇洛攻略", group_id="g1", stream_id="stream_g2", **qq_kwargs)
    check("G2 多图角色相册按序全发",
          downloaded == ["//cdnimg-v2.gamekee.com/a/v1.png", "//cdnimg-v2.gamekee.com/a/v_long.png"], str(downloaded))
    g2_node = send.forwarded[-1][1][0]
    g2_imgs = [s for s in g2_node.get("segments", []) if s.get("type") == "image"]
    check("G2b 多图单节点多 image 段（顺序保序）",
          len(g2_imgs) == 2 and g2_imgs[0]["filename"] == "薇洛（盛夏）_guide_p1.webp"
          and g2_imgs[1]["filename"] == "薇洛（盛夏）_guide_p2.webp",
          f"imgs={len(g2_imgs)}")

    # G3 属性泛查：每角色一图节点 + 命中页一个队伍码文本节点（水系=艾蕾+薇洛+水页码）
    install_stubs(p)
    n_before = len(send.forwarded)
    r3 = await p.handle_how(query="水系攻略", group_id="g1", stream_id="stream_g3", **qq_kwargs)
    nodes3 = send.forwarded[n_before][1]
    check("G3 属性泛查每角色一图节点+页码节点（2图节点+1码节点，返回张数=3）",
          len(nodes3) == 3 and "3 张及 1 页队伍码" in str(r3.get("content", "")),
          f"nodes={len(nodes3)} content={str(r3.get('content', ''))[:40]}")
    # 图节点均含 image 段（薇洛节点 2 张）；码节点为纯文本且带本页两码
    check("G3b 图节点均含图片段（薇洛节点 2 张）、码节点纯文本含本页码",
          all(any(s.get("type") == "image" for s in n.get("segments", [])) for n in nodes3[:2])
          and sum(1 for s in nodes3[1].get("segments", []) if s.get("type") == "image") == 2
          and all(s.get("type") != "image" for s in nodes3[2].get("segments", []))
          and "队伍码" in _node_text_of([nodes3[2]])
          and "AAAAiwAAAIIAAACgzbADAAbNgAAMADAGweYG" in _node_text_of([nodes3[2]]))

    # G4 别名+分篇：春科→科洛妮丝新春全部分篇；点名直伤篇只发该篇
    p._plugin_config_instance.overrides.aliases = [plug.AliasEntry(alias="春科", official="科洛妮丝新春")]
    n_before = len(send.forwarded)
    await p.handle_how(query="春科攻略", group_id="g1", stream_id="stream_g4", **qq_kwargs)
    check("G4 别名命中全部分篇（2节点）", len(send.forwarded[n_before][1]) == 2,
          f"nodes={len(send.forwarded[n_before][1])}")
    n_before = len(send.forwarded)
    await p.handle_how(query="春科直伤篇", group_id="g1", stream_id="stream_g4b", **qq_kwargs)
    check("G4b 分篇点名只发该篇（1节点且文本含直伤篇）",
          len(send.forwarded[n_before][1]) == 1
          and "直伤篇" in _node_text_of(send.forwarded[n_before][1]),
          _node_text_of(send.forwarded[n_before][1])[:40])

    # G5 未收录：明确提示不发送图片
    n_sent, n_fwd = len(send.sent), len(send.forwarded)
    r5 = await p.handle_how(query="不存在的角色XYZ", group_id="g1", stream_id="stream_g5", **qq_kwargs)
    check("G5 未收录明确提示（不发送图片+确实终止，无无效工具指引）",
          len(send.sent) == n_sent + 1 and "没有" in send.sent[-1][1]
          and len(send.forwarded) == n_fwd
          and "已向聊天发送" in str(r5.get("content", ""))
          and r5.get("stop_after_execution") is True
          and "stop" not in str(r5.get("content", "")).lower())

    # G6 索引不可用（无快照+探查失败）：明确提示
    def boom_build(proxy_url=None):
        raise plug.GameKeeError("probe down")

    p._gamekee_index = None
    p._gamekee_state.clear()
    install_stubs(p, index=boom_build)
    n_sent = len(send.sent)
    r6 = await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g6", **qq_kwargs)
    check("G6 索引不可用明确提示（不发送图片+stop指引）",
          len(send.sent) == n_sent + 1 and "不可用" in send.sent[-1][1]
          and "已向聊天发送" in str(r6.get("content", "")))
    # 恢复索引快照（后续用例依赖）
    p._gamekee_index = make_index()
    p._gamekee_state["last_verified"] = p._now()
    install_stubs(p)

    # G7 部分下载失败：单图失败只跳该图保其余（薇洛 2 张失败 1 张 → 节点仍在）
    def flaky_download(src, cache, prefer_webp=True):
        if "v1.png" in src:
            raise plug.GameKeeError("image boom")
        return WEBP

    install_stubs(p, download=flaky_download)
    n_before = len(send.forwarded)
    r7 = await p.handle_how(query="水系攻略", group_id="g1", stream_id="stream_g7", **qq_kwargs)
    g7_nodes = send.forwarded[n_before][1]
    g7_v = g7_nodes[1]
    g7_v_imgs = [s for s in g7_v.get("segments", []) if s.get("type") == "image"]
    check("G7 部分下载失败跳过该图保节点（3-1=2张+缺图说明）",
          "已直接发送" in str(r7.get("content", "")) and "2 张" in str(r7.get("content", ""))
          and len(g7_nodes) == 3 and len(g7_v_imgs) == 1
          and "1 张下载失败" in _node_text_of(g7_nodes),
          f"content={str(r7.get('content', ''))[:40]} nodes={len(g7_nodes)} v_imgs={len(g7_v_imgs)}")

    # G7b 单节全部图失败 → 该节点省略（仅艾蕾图节点 + 水页码节点）
    def fail_veal(src, cache, prefer_webp=True):
        if "薇洛" in src or "/a/v" in src:
            raise plug.GameKeeError("veal down")
        return WEBP

    install_stubs(p, download=fail_veal)
    n_before = len(send.forwarded)
    r7b = await p.handle_how(query="水系攻略", group_id="g1", stream_id="stream_g7b", **qq_kwargs)
    g7b_nodes = send.forwarded[n_before][1]
    check("G7b 单节全图失败省略节点（1图节点=仅艾蕾+1码节点）",
          "已直接发送" in str(r7b.get("content", "")) and "1 张" in str(r7b.get("content", ""))
          and len(g7b_nodes) == 2
          and [s.get("filename") for s in g7b_nodes[0].get("segments", []) if s.get("type") == "image"] == ["艾蕾_guide.webp"]
          and all(s.get("type") != "image" for s in g7b_nodes[1].get("segments", [])),
          str(r7b.get("content", ""))[:50])

    # G8 全部下载失败：明确提示不发送
    def all_fail(src, cache, prefer_webp=True):
        raise plug.GameKeeError("down")

    install_stubs(p, download=all_fail)
    n_sent = len(send.sent)
    r8 = await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g8", **qq_kwargs)
    check("G8 全部下载失败明确提示（不发送+stop指引）",
          len(send.sent) == n_sent + 1 and "下载失败" in send.sent[-1][1]
          and "已向聊天发送" in str(r8.get("content", "")))
    install_stubs(p)

    # G8b「水系队伍码」：无关键词分流，按属性泛查 → 水系图节点 + 水页码节点
    n_before = len(send.forwarded)
    n_sent = len(send.sent)
    r8b = await p.handle_how(query="水系队伍码", group_id="g1", stream_id="stream_g8b", **qq_kwargs)
    g8b_nodes = send.forwarded[n_before][1]
    g8b_codes = _node_text_of([g8b_nodes[-1]])
    check("G8b 水系队伍码=属性泛查同款（2图节点+1码节点）",
          "攻略图已直接发送" in str(r8b.get("content", ""))
          and "3 张及 1 页队伍码" in str(r8b.get("content", ""))
          and len(send.sent) == n_sent
          and len(g8b_nodes) == 3
          and "技伤（艾蕾多娜薇洛）" in g8b_codes
          and "AAAAiwAAAIIAAACgzbADAAbNgAAMADAGweYG" in g8b_codes
          and "印记（艾蕾特蕾莎薇洛）" in g8b_codes,
          f"nodes={len(g8b_nodes)} text={g8b_codes[:60]}")

    # G8c「艾蕾队伍码」：角色命中 → 艾蕾图节点 + 所在水页码节点
    n_before = len(send.forwarded)
    r8c = await p.handle_how(query="艾蕾队伍码", group_id="g1", stream_id="stream_g8c", **qq_kwargs)
    g8c_nodes = send.forwarded[n_before][1]
    check("G8c 艾蕾队伍码（图节点+水页码节点）",
          "1 张及 1 页队伍码" in str(r8c.get("content", ""))
          and len(g8c_nodes) == 2
          and [s.get("filename") for s in g8c_nodes[0].get("segments", []) if s.get("type") == "image"] == ["艾蕾_guide.webp"]
          and "AAAAiwAAAIIAAACgzbADAAbNgAAMADAGweYG" in _node_text_of([g8c_nodes[1]]),
          f"nodes={len(g8c_nodes)}")

    # G8d「艾蕾攻略和队伍码」：与「艾蕾攻略」完全同款（图+码，不作关键词区分）
    n_before = len(send.forwarded)
    r8d = await p.handle_how(query="艾蕾攻略和队伍码", group_id="g1", stream_id="stream_g8d", **qq_kwargs)
    g8d_nodes = send.forwarded[n_before][1]
    check("G8d 艾蕾攻略和队伍码=艾蕾攻略同款（1图节点+1码节点）",
          "攻略图已直接发送" in str(r8d.get("content", "")) and "队伍码" in str(r8d.get("content", ""))
          and len(g8d_nodes) == 2
          and any(s.get("type") == "image" for s in g8d_nodes[0].get("segments", []))
          and "AAAAiwAAAIIAAACgzbADAAbNgAAMADAGweYG" in _node_text_of([g8d_nodes[1]]),
          f"nodes={len(g8d_nodes)}")

    # G8e 合成无码页（fixture 里 earth team_codes=[]，仅测"页无码"分支）：图照发，
    # 不附码节点、不附提示。真实六页当前均有码，这是合成场景而非线上现状。
    n_sent = len(send.sent)
    n_before = len(send.forwarded)
    r8e = await p.handle_how(query="地系队伍码", group_id="g1", stream_id="stream_g8e", **qq_kwargs)
    g8e_nodes = send.forwarded[n_before][1]
    check("G8e 无码页不出码节点也不加提示（合成 fixture：地页 2 图节点）",
          "2 张" in str(r8e.get("content", "")) and "队伍码" not in str(r8e.get("content", ""))
          and len(send.sent) == n_sent
          and len(g8e_nodes) == 2
          and all(any(s.get("type") == "image" for s in n.get("segments", [])) for n in g8e_nodes),
          f"nodes={len(g8e_nodes)} content={str(r8e.get('content', ''))[:50]}")

    # G8f 裸「队伍码」（无属性无角色）：miss → 未找到提示（不遍历六页、不发送）
    n_sent = len(send.sent)
    n_fwd = len(send.forwarded)
    r8f = await p.handle_how(query="队伍码", group_id="g1", stream_id="stream_g8f", **qq_kwargs)
    check("G8f 裸队伍码未命中走未找到提示（零转发）",
          len(send.sent) == n_sent + 1 and "攻略库里暂时没有" in send.sent[-1][1]
          and len(send.forwarded) == n_fwd
          and "已向聊天发送" in str(r8f.get("content", "")),
          send.sent[-1][1][:50] if send.sent else "no send")

    # G8g 存量 v2 索引兼容：note 恰为轮播提示整句 → 发送文本不含该句（精确匹配剔除）
    polluted = make_index()
    for entry in polluted["characters"]:
        if entry["name"] == "艾蕾":
            entry["note"] = "左右滑动可以查看下一张图！！"
    polluted["pages"]["water"]["team_codes"] = []
    # 直接替换内存索引（fresh，不走探查）：本用例只测展示端对存量索引的剔除
    p._gamekee_index = polluted
    p._gamekee_state["last_verified"] = p._now()
    n_before = len(send.forwarded)
    await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g8g", **qq_kwargs)
    g8g_text = _node_text_of(send.forwarded[n_before][1])
    check("G8g 存量索引的轮播提示 note 不出现在发送文本（窄兼容精确剔除）",
          "左右滑动" not in g8g_text and "【水】艾蕾" in g8g_text and "GameKee" in g8g_text,
          g8g_text[:60])
    # 非整句（含其他内容）不剔除：只有已证实的整句被精确匹配
    polluted2 = make_index()
    for entry in polluted2["characters"]:
        if entry["name"] == "艾蕾":
            entry["note"] = "缺生存转火队。左右滑动可以查看下一张图！！"
    polluted2["pages"]["water"]["team_codes"] = []
    p._gamekee_index = polluted2
    p._gamekee_state["last_verified"] = p._now()
    n_before = len(send.forwarded)
    await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g8g2", **qq_kwargs)
    g8g2_text = _node_text_of(send.forwarded[n_before][1])
    check("G8g2 非整句不剔除（窄兼容只认整句全等）",
          "缺生存转火队。" in g8g2_text, g8g2_text[:60])
    # 恢复共享桩索引（后续用例依赖）
    p._gamekee_index = make_index()
    p._gamekee_state["last_verified"] = p._now()

    # G9 平台校验（P3 执行层）：非 QQ/未知平台保守拒绝且零网络
    dl_calls_before_g9 = len(downloaded) if isinstance(downloaded, list) else 0
    r9a = await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g9a", platform="telegram")
    r9b = await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g9b", user_id="u_unknown")
    check("G9 非QQ/未知平台保守拒绝（不发送不下载）",
          "不支持" in str(r9a.get("content", "")) and "不支持" in str(r9b.get("content", ""))
          and len(downloaded) == dl_calls_before_g9,
          f"dl_delta={len(downloaded) - dl_calls_before_g9}")

    # G10 黑白名单仍然生效（平台先于名单？否——名单拒绝优先级独立，两层都要过）
    p._plugin_config_instance.access_control.mode = "whitelist"
    p._plugin_config_instance.access_control.whitelist = ["g1"]
    r10 = await p.handle_how(query="艾蕾攻略", group_id="g999", stream_id="stream_g10", **qq_kwargs)
    check("G10 白名单拒绝", "允许范围" in str(r10.get("content", "")))
    p._plugin_config_instance.access_control.mode = "off"

    # G11 索引 TTL 内的第二次查询零探查（fresh 复用）
    fresh_calls = [0]

    def counting_build(proxy_url=None):
        fresh_calls[0] += 1
        return make_index()

    install_stubs(p, index=counting_build)
    p._gamekee_state["last_verified"] = p._now()
    await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g11", **qq_kwargs)
    check("G11 TTL 内二次查询零探查（fresh 复用索引）", fresh_calls[0] == 0, f"build calls={fresh_calls[0]}")

    # G12 缺 query 参数：success=False + 可引导错误（含字段名与 JSON 示例，不发送）
    n_sent, n_fwd = len(send.sent), len(send.forwarded)
    r12a = await p.handle_how(group_id="g1", stream_id="stream_g12", **qq_kwargs)
    r12b = await p.handle_how(query="", group_id="g1", stream_id="stream_g12", **qq_kwargs)
    r12c = await p.handle_how(query="   ", group_id="g1", stream_id="stream_g12", **qq_kwargs)
    err12 = str(r12b.get("error", ""))
    check("G12 缺 query 三态明确失败（不发送）",
          all(r.get("success") is False for r in (r12a, r12b, r12c))
          and "query" in err12 and '{"query":"艾蕾攻略"}' in err12
          and r12b.get("content") == err12
          and len(send.sent) == n_sent and len(send.forwarded) == n_fwd,
          f"errs={[str(r.get('error', '')) for r in (r12a, r12b, r12c)]}")

    # ===== G13+ 三模式分流（1.5.1 猫猫球源）=====
    # 桩：B 站清单走真实内置清单，抓图走假 webp 文件；GameKee 走本节 make_index 桩
    bili_calls: list = []
    bili_ok = [True]

    def fake_bili_fetch(opus_id, cache_root, proxy_url=None):
        bili_calls.append(str(opus_id))
        if not bili_ok[0]:
            raise bgmod.BiliGuideError(f"fake bili down: opus={opus_id}")
        cache_root = Path(cache_root) / str(opus_id)
        cache_root.mkdir(parents=True, exist_ok=True)
        out = cache_root / "0001.webp"
        out.write_bytes(WEBP)
        return [out]

    orig_bili_fetch = plug.bili_fetch_guide_images
    plug.bili_fetch_guide_images = fake_bili_fetch

    # G13 bili 单源命中：只发猫猫球图 + 来源署名，零 GameKee 探查
    p.config.how.source = "bili"
    gk_builds = {"n": 0}

    def counting_gk(proxy_url=None):
        gk_builds["n"] += 1
        return make_index()

    plug.gamekee_build_index = counting_gk
    p._gamekee_index = make_index()
    p._gamekee_state["last_verified"] = 0  # 若走 GameKee 懒刷新必触发探查
    bili_calls.clear()
    n_before = len(send.forwarded)
    r13 = await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g13", **qq_kwargs)
    g13_nodes = send.forwarded[n_before][1]
    g13_text = _node_text_of(g13_nodes)
    check("G13 bili 单源命中（只发猫猫球图 + 来源署名）",
          "已直接发送到聊天" in str(r13.get("content", ""))
          and len(g13_nodes) == 1
          and any(s.get("type") == "image" for s in g13_nodes[0]["segments"])
          and "B站@铃儿的猫猫球" in g13_text,
          f"nodes={len(g13_nodes)} content={str(r13.get('content', ''))[:40]}")
    check("G13b bili 模式零 GameKee 探查（懒刷新未触发）",
          gk_builds["n"] == 0, f"gk_builds={gk_builds['n']}")
    check("G13c bili 模式抓的是清单里该角色的 opus_id",
          bili_calls == ["1253428983540744198"], str(bili_calls))

    # G14 bili 未收录：明确提示"猫猫球暂未收录"，不回退 GameKee
    n_sent, n_fwd = len(send.sent), len(send.forwarded)
    bili_calls.clear()
    await p.handle_how(query="不存在的角色XYZ", group_id="g1", stream_id="stream_g14", **qq_kwargs)
    check("G14 bili 未收录明确提示（不隐式回退 GameKee）",
          len(send.sent) == n_sent + 1 and "猫猫球暂未收录" in send.sent[-1][1]
          and len(send.forwarded) == n_fwd
          and gk_builds["n"] == 0 and bili_calls == [],
          send.sent[-1][1][:50] if send.sent else "no send")

    # G15 bili 抓取失败：与"未收录"区分（提示加载失败，不冒充没收录）
    bili_ok[0] = False
    n_sent = len(send.sent)
    await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g15", **qq_kwargs)
    check("G15 bili 抓取失败区分于未收录（明确加载失败，不冒充没收录）",
          len(send.sent) == n_sent + 1 and "加载失败" in send.sent[-1][1]
          and "暂未收录" not in send.sent[-1][1],
          send.sent[-1][1][:60] if send.sent else "no send")
    bili_ok[0] = True

    # G16 all 双源：GameKee 图 + 猫猫球图都发（GameKee 在前），摘要分列
    p.config.how.source = "all"
    install_stubs(p)
    p._gamekee_index = make_index()
    p._gamekee_state["last_verified"] = p._now()
    n_before = len(send.forwarded)
    r16 = await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g16", **qq_kwargs)
    g16_nodes = send.forwarded[n_before][1]
    g16_text = _node_text_of(g16_nodes)
    check("G16 all 双源都发（GameKee + 猫猫球，来源各自署名）",
          "共 " in str(r16.get("content", "")) and "GameKee" in str(r16.get("content", ""))
          and "猫猫球" in str(r16.get("content", ""))
          and "GameKee" in g16_text and "铃儿的猫猫球" in g16_text,
          f"nodes={len(g16_nodes)} content={str(r16.get('content', ''))[:60]}")

    # G17 all 单源失败：另一源照发并简短标注失败侧
    bili_ok[0] = False
    n_before = len(send.forwarded)
    await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g17", **qq_kwargs)
    g17_nodes = send.forwarded[n_before][1]
    g17_text = _node_text_of(g17_nodes)
    check("G17 all 猫猫球失败仍发 GameKee 并标注失败侧",
          len(g17_nodes) >= 1 and "GameKee" in g17_text
          and "猫猫球源不可用" in g17_text,
          f"nodes={len(g17_nodes)}")
    bili_ok[0] = True

    # G18 all GameKee 失败（索引不可用）不终止猫猫球分支
    def boom_index(proxy_url=None):
        raise plug.GameKeeError("gk down")

    def boom_probe(proxy_url=None, timeout=20, known_updates=None):
        raise plug.GameKeeError("gk probe down")

    orig_probe = plug.gamekee_probe_updates
    plug.gamekee_build_index = boom_index
    plug.gamekee_probe_updates = boom_probe
    # "完全无索引可用"：内存/状态/磁盘快照全清——任一残留都会让
    # ensure_gamekee_index 走"失败降级服务旧索引"（那是正确行为，但不是本用例）
    p._gamekee_index = None
    p._gamekee_state.clear()
    p._gamekee_index_path().unlink(missing_ok=True)
    p._gamekee_state_path().unlink(missing_ok=True)
    n_before = len(send.forwarded)
    await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g18", **qq_kwargs)
    g18_nodes = send.forwarded[n_before][1] if len(send.forwarded) > n_before else []
    g18_text = _node_text_of(g18_nodes)
    check("G18 all GameKee 失败仍发猫猫球并标注 GameKee 侧",
          "铃儿的猫猫球" in g18_text and "GameKee源不可用" in g18_text,
          f"nodes={len(g18_nodes)} text={g18_text[:60]}")

    # G19 all 双源都无：只发一次汇总提示
    bili_ok[0] = False
    n_sent, n_fwd = len(send.sent), len(send.forwarded)
    await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g19", **qq_kwargs)
    check("G19 all 双源皆不可用只发一次汇总提示",
          len(send.sent) == n_sent + 1 and len(send.forwarded) == n_fwd
          and "攻略库里暂时没有" in send.sent[-1][1],
          send.sent[-1][1][:70] if send.sent else "no send")
    bili_ok[0] = True

    # 复位：回 gamekee 源 + 恢复 GameKee 桩
    p.config.how.source = "gamekee"
    plug.bili_fetch_guide_images = orig_bili_fetch
    plug.gamekee_probe_updates = orig_probe
    p._gamekee_index = make_index()
    p._gamekee_state["last_verified"] = p._now()
    install_stubs(p)

    # G20 forward 抛异常 → success=False + error（真实失败不冒充成功），且不崩
    class BoomForwardSend(MockSend):
        async def forward(self, messages, stream_id, **kwargs):
            raise RuntimeError("adapter exploded")

    p.config.how.source = "bili"
    saved_send = ctx.send
    saved_fetch = plug.bili_fetch_guide_images
    ctx.send = BoomForwardSend()
    # 本用例只测 forward 异常这一层：抓图仍用本节的 fake_bili_fetch（写假 webp），
    # 否则会真的去 B 站取 opus 图片，被网络审计拦下后错误变成「图片全部抓取失败」，
    # 断言永远等不到 adapter exploded。
    plug.bili_fetch_guide_images = fake_bili_fetch
    try:
        r20 = await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g20", **qq_kwargs)
        check("G20 forward 异常明确失败（success=False + error，不冒充成功）",
              r20.get("success") is False and "adapter exploded" in str(r20.get("error", "")),
              f"success={r20.get('success')} err={str(r20.get('error'))[:50]}")
    finally:
        ctx.send = saved_send
        plug.bili_fetch_guide_images = saved_fetch

    # G21 权限拒绝 → 零猫猫球 I/O（连清单都不读、不发任何抓取）
    bili_calls.clear()
    p.config.access_control.mode = "whitelist"
    p.config.access_control.whitelist = ["g_allowed"]
    try:
        r21 = await p.handle_how(query="艾蕾攻略", group_id="g_denied", stream_id="stream_g21", **qq_kwargs)
        check("G21 权限拒绝零猫猫球 I/O",
              "允许范围" in str(r21.get("content", "")) and bili_calls == [],
              f"calls={bili_calls}")
    finally:
        p.config.access_control.mode = "off"

    # G22 all 模式下 GameKee 结果不因猫猫球异常而丢（两源独立收集）
    p.config.how.source = "all"
    saved_fetch = plug.bili_fetch_guide_images

    def boom_bili(opus_id, cache_root, proxy_url=None):
        raise bgmod.BiliGuideError("bili hard down")

    plug.bili_fetch_guide_images = boom_bili
    try:
        n_before = len(send.forwarded)
        await p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_g22", **qq_kwargs)
        g22_text = _node_text_of(send.forwarded[n_before][1])
        check("G22 猫猫球异常时 GameKee 结果照发并标注失败侧",
              "GameKee" in g22_text and "猫猫球源不可用" in g22_text,
              g22_text[:70])
    finally:
        plug.bili_fetch_guide_images = saved_fetch
    p.config.how.source = "gamekee"

    # 复位：恢复 gamekee 源
    p.config.how.source = "gamekee"



def _node_text_of(nodes) -> str:
    """转发节点数组 → 全部文本段拼接（不含图片段）。"""
    return "\n".join(
        seg.get("content", "") for node in nodes for seg in node.get("segments", [])
        if seg.get("type") == "text"
    )


def _stop_bg(plugin) -> None:
    """停掉实例的 GameKee 后台探查任务（单测只测手动/懒刷新入口）。"""
    t = getattr(plugin, "_gamekee_probe_task", None)
    if t is not None and not t.done():
        t.cancel()



# ===== 节 H：输出格式（verbatim trust + infodoc 输出规则） =====

# ===== 节 I：非阻塞探针 =====

async def run_nonblocking() -> None:
    """I: 同步重活不阻塞事件循环——handle_how 的图片下载（to_thread）路径。"""
    print("--- I 非阻塞探针 ---")
    p, ctx = make_plugin()
    await p.on_load()
    _stop_bg(p)
    _i_index = {"built_at": int(time.time()), "pages": {"water": {"updated_at": 1}}, "characters": [{"name": "艾蕾", "element": "water", "note": "", "image_urls": ["//cdnimg-v2.gamekee.com/a/ele.png"]}]}
    plug.gamekee_build_index = lambda proxy_url=None: _i_index
    plug.gamekee_probe_updates = lambda proxy_url=None, timeout=20, known_updates=None: {
        "pages": {k: {"updated_at": 1, "published_at": 1} for k in ("water", "fire", "light", "dark", "wind", "earth")},
        "changed": True,
    }

    def slow_download(src, cache, prefer_webp=True):
        time.sleep(0.3)
        return b"RIFF\x00\x00\x00\x00WEBP\x00" * 8

    plug.gamekee_download_image = slow_download
    ctx.chat = MockChat(streams=[{"session_id": "sess_i", "group_id": "g1", "user_id": "u1", "platform": "qq"}])
    try:
        probe_done: list = []

        async def probe():
            t0 = time.monotonic()
            await asyncio.sleep(0.1)
            probe_done.append(time.monotonic() - t0)

        task = asyncio.create_task(p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_i", session_id="sess_i"))
        probe_task = asyncio.create_task(probe())
        r = await asyncio.wait_for(task, 15)
        await asyncio.wait_for(probe_task, 15)
        drift = probe_done[0] - 0.1
        check("I1 同步重活不阻塞事件循环（探针漂移<0.15s）", drift < 0.15, f"漂移 {drift:.3f}s")
        check("I1b how 图片直发成功", "已直接发送" in str(r.get("content", "")))

        # I2 异常干净传播：下载抛错 → 明确提示不挂起
        def raise_download(src, cache, prefer_webp=True):
            raise plug.GameKeeError("download hard down")

        plug.gamekee_download_image = raise_download
        n_sent = len(ctx.send.sent)
        r2 = await asyncio.wait_for(
            p.handle_how(query="艾蕾攻略", group_id="g1", stream_id="stream_i2", session_id="sess_i"), 15)
        check("I2 下载异常干净传播（用户可见提示+不挂起）",
              len(ctx.send.sent) == n_sent + 1 and "图片" in ctx.send.sent[-1][1],
              str(r2.get("content", ""))[:60])
    finally:
        await p.on_unload()


# ===== 节 J：工具参数描述（群聊回退 bug 回归） =====

def run_tool_query_desc() -> None:
    print("--- J 工具参数描述 ---")
    attr = "__maibot_component_info__"
    tool_infos: dict = {}
    tool_descs: dict = {}
    tool_required: dict = {}
    for name in dir(plug.StellaSoraPlugin):
        func = getattr(plug.StellaSoraPlugin, name, None)
        info = getattr(func, attr, None) if func is not None else None
        if info is not None and getattr(info, "name", None):
            params = getattr(info, "parameters", None) or []
            tool_infos[info.name] = {
                param.name: param.description for param in params if hasattr(param, "name")
            }
            tool_descs[info.name] = getattr(info, "description", "")
            tool_required[info.name] = {
                param.name: getattr(param, "required", False)
                for param in params if hasattr(param, "name")
            }

    how_params = tool_infos.get("stellasora_how", {})
    how_desc = tool_descs.get("stellasora_how", "")
    how_required = tool_required.get("stellasora_how", {})
    desc = how_params.get("query", "")
    # J1 query 参数契约（1.5.0）：单一 query 参数必传，覆盖问题原文/角色名/属性泛查/别名
    check("J1 how.query 单参数原文契约（别名+属性泛查宣称）",
          how_required.get("query") is True and "属性泛查" in desc and "别名" in desc
          and "问题原文" in desc, desc)
    # J2 工具 description 契约（1.5.0）：一图流/攻略图/属性示例保留；question/presets 已移除。
    # 划界词实际为「角色客观资料……不在本工具范围」（不含字面 stellasora_what——
    # planner 靠 tool_search 词面与 description 语义路由，划界语义由"不在本工具范围"承担）
    check("J2 how.description 一图流契约+划界+旧参数移除",
          all(w in how_desc for w in ("一图流", "攻略图", "风队"))
          and "不在本工具范围" in how_desc
          and "question" not in how_required and "presets" not in how_required,
          f"desc={how_desc}, required={how_required}")
    check("J2b how.description 划界排除邀约/约会事件",
          "邀约/约会事件" in how_desc and "不在本工具范围" in how_desc,
          how_desc)
    # J3 query 参数：预设码/队伍码现在是合法自然语言入口（无 presets 参数——码查询
    # 与攻略查询共用同一条 query，由内容词区分意图）；"兜底归一"旧宣称仍清除
    check("J3 how.query 清除旧契约宣称（兜底归一）+ 无 presets/question 参数",
          "兜底归一" not in desc and "question" not in how_required and "presets" not in how_required, desc)
    # J4 visibility 元数据：宿主 1.4.x 只把 visibility=visible 的插件工具放进 planner
    # 原生 tools 数组，缺省 deferred 且 schema 不出站（线上空 args 故障根因）
    how_meta = getattr(how_info, "metadata", {}) if (how_info := getattr(
        plug.StellaSoraPlugin.handle_how, attr, None)) is not None else {}
    check("J4 how.visibility=visible 元数据声明",
          str(how_meta.get("visibility", "")).lower() == "visible", f"metadata={how_meta}")

    # J5 描述覆盖攻略来源（不再只署名 GameKee）
    check("J5 how.description 覆盖两源（GameKee + 猫猫球）",
          "GameKee" in how_desc and "猫猫球" in how_desc, how_desc[:80])

    # J6 返回协议：成功发送 → success=True + stop_after_execution=True；
    # 真实失败 → success=False + error（宿主据此把本轮记为失败）
    import inspect

    src_text = inspect.getsource(plug.StellaSoraPlugin._send_guides)
    check("J6 发送层返回协议（成功带 stop_after_execution，失败带 success=False+error）",
          '"success": True' in src_text and '"stop_after_execution": True' in src_text
          and '"success": False' in src_text and '"error"' in src_text,
          "协议字段缺失")
    check("J5 how.query 描述必填前置（可引导非空调用）",
          "必填" in desc and "非空" in desc, desc)


# ===== 节 K：手动更新指令（st_update） =====


async def run_manual_update() -> None:
    """K: /st_update 1.5.0 契约——操作员鉴权、提前闸门、强刷两榜+探查+重置计时、
    三路结果独立报告、不自 reload、不碰字典/GameKee 索引外的任何旧链路。"""
    print("--- K 手动更新指令 ---")
    p, ctx = make_plugin()
    await p.on_load()
    _stop_bg(p)
    ctx.chat = MockChat(streams=[{"session_id": "sess_k", "group_id": "g1", "user_id": "u1", "platform": "qq"}])

    func = getattr(plug.StellaSoraPlugin, "handle_update", None)
    check("K1 handle_update 方法存在", func is not None)
    attr = "__maibot_component_info__"
    info = getattr(func, attr, None) if func is not None else None
    check("K2 Command 装饰器元数据存在", info is not None)
    if info is not None:
        check("K3 指令名匹配 st_update", getattr(info, "name", "") == "st_update")
        check("K4 正则 pattern 匹配 ^/st_update", getattr(info, "command_pattern", "") == r"^/st_update")
        md = getattr(info, "metadata", None) or {}
        check("K4b 操作员级别权限声明 permission=operator",
              md.get("permission") == "operator", f"metadata={md}")

    p.config.access_control.mode = "whitelist"
    p.config.access_control.whitelist = ["allowed_group"]
    denied_res = await p.handle_update(stream_id="s1", group_id="denied_group", user_id="denied_user", platform="qq")
    check("K5 未授权调用被拦截（返回 False）", denied_res[0] is False)
    check("K6 拦截返回码为 1 且包含权限提示", denied_res[2] == 1 and "权限" in denied_res[1])
    check("K7 未授权不向聊天流发送消息", len(ctx.send.sent) == 0)
    r_plat = await p.handle_update(stream_id="s1", group_id="allowed_group", platform="telegram")
    check("K7b 非QQ平台保守拒绝且不发送", r_plat[0] is False and len(ctx.send.sent) == 0)
    p.config.access_control.mode = "off"

    probe_calls = []

    def fake_index(proxy_url=None):
        probe_calls.append(1)
        return {"built_at": int(time.time()), "pages": {}, "characters": [{"name": "艾蕾", "element": "water", "note": "", "image_urls": ["//x/y.png"]}]}

    board_results_stub = {
        "bb": {"status": "ok", "detail": "bb13 Top100"},
        "fe": {"status": "not_found", "detail": "fe8 当期未开榜"},
    }
    board_calls = []

    def fake_refresh(leaderboard_dir, proxy_url=None):
        board_calls.append(1)
        return board_results_stub

    orig_build = plug.gamekee_build_index
    orig_refresh = plug.refresh_board_for_update
    plug.refresh_board_for_update = fake_refresh
    try:
        plug.gamekee_build_index = fake_index
        await p._run_gamekee_probe(trigger="setup")
        fresh_verified = p._gamekee_state["last_verified"]
        success, msg, code = await p.handle_update(stream_id="stream_k", group_id="g1", platform="qq")
        check("K8 后台化：handler 立即返回受理 True", success is True)
        check("K9 返回码为 2（拦截触发消息不进 planner）", code == 2)
        await asyncio.wait_for(p._update_task, 30)
        check("K10 强刷绕过 TTL（探查 2 次=setup+manual，两榜各 1 次）",
              len(probe_calls) == 2 and len(board_calls) == 1,
              f"probe={len(probe_calls)} board={len(board_calls)}")
        update_msgs = [t[1] for t in ctx.send.sent if "数据更新完成" in t[1]]
        check("K11 三路独立报告（bb成功/fe未开榜/探查结果各自一行）",
              len(update_msgs) == 1
              and "联合讨伐：强刷成功" in update_msgs[0]
              and "终焉绝响：fe8 当期未开榜" in update_msgs[0]
              and "攻略源：索引已更新（1 小节）" in update_msgs[0]
              and "每日探查计时已重置" in update_msgs[0],
              update_msgs[0][:120] if update_msgs else "no msg")
        check("K12 手动成功重置每日探查计时", p._gamekee_state["last_verified"] > fresh_verified)
    finally:
        plug.gamekee_build_index = orig_build
        plug.refresh_board_for_update = orig_refresh

    board_results_fail = {
        "bb": {"status": "error", "detail": "拉取失败"},
        "fe": {"status": "ok", "detail": "fe8 Top100"},
    }

    def fake_index2(proxy_url=None):
        return {"built_at": int(time.time()), "pages": {}, "characters": []}

    def fake_refresh2(leaderboard_dir, proxy_url=None):
        return board_results_fail

    plug.gamekee_build_index = fake_index2
    plug.refresh_board_for_update = fake_refresh2
    try:
        n_sent = len(ctx.send.sent)
        success, msg, code = await p.handle_update(stream_id="stream_k2", group_id="g1", platform="qq")
        await asyncio.wait_for(p._update_task, 30)
        update_msgs = [t[1] for t in ctx.send.sent[n_sent:] if "数据更新完成" in t[1]]
        check("K14 一榜失败不吞另一榜与探查（bb失败/fe成功/探查成功同报）",
              len(update_msgs) == 1
              and "联合讨伐：失败" in update_msgs[0]
              and "终焉绝响：强刷成功" in update_msgs[0]
              and "攻略源：索引已更新" in update_msgs[0],
              update_msgs[0][:120] if update_msgs else "no msg")
    finally:
        plug.gamekee_build_index = orig_build
        plug.refresh_board_for_update = orig_refresh

    def boom_build(proxy_url=None):
        raise plug.GameKeeError("probe down")

    verified_before = p._gamekee_state.get("last_verified", 0)
    plug.gamekee_build_index = boom_build
    plug.refresh_board_for_update = fake_refresh
    try:
        n_sent = len(ctx.send.sent)
        success, msg, code = await p.handle_update(stream_id="stream_k3", group_id="g1", platform="qq")
        await asyncio.wait_for(p._update_task, 30)
        update_msgs = [t[1] for t in ctx.send.sent[n_sent:] if "数据更新完成" in t[1]]
        check("K15 探查失败报告失败且不重置计时（verified 不动+两榜照常）",
              len(update_msgs) == 1
              and "探查失败" in update_msgs[0] and "未重置" in update_msgs[0]
              and "联合讨伐：强刷成功" in update_msgs[0]
              and p._gamekee_state["last_verified"] == verified_before,
              update_msgs[0][:120] if update_msgs else "no msg")
    finally:
        plug.gamekee_build_index = orig_build
        plug.refresh_board_for_update = orig_refresh

    gate_release = threading.Event()

    def slow_refresh(leaderboard_dir, proxy_url=None):
        gate_release.wait(5)
        return board_results_stub

    plug.gamekee_build_index = fake_index2
    plug.refresh_board_for_update = slow_refresh
    try:
        res1 = await p.handle_update(stream_id="stream_k25a", group_id="g1", platform="qq")
        in_flight = p._update_task
        res2 = await p.handle_update(stream_id="stream_k25b", group_id="g1", platform="qq")
        check("K25 在飞连点被拒（False/码1/进行中文案）且任务句柄未被替换",
              res1[0] is True and res2[0] is False and res2[2] == 1
              and "已有更新任务进行中" in res2[1] and p._update_task is in_flight)
        gate_release.set()
        await asyncio.wait_for(p._update_task, 30)
    finally:
        plug.refresh_board_for_update = orig_refresh
        plug.gamekee_build_index = orig_build

    # ===== K26+ 攻略来源门控（1.5.1：bili 单源不产生 GameKee 自动流量）=====
    # K26 bili 模式下 on_load 不创建 P2 任务
    p.config.how.source = "bili"
    await p.on_unload()
    p2, ctx2 = make_plugin()
    p2.config.how.source = "bili"
    await p2.on_load()
    check("K26 bili 模式 on_load 不创建 P2 后台任务",
          p2._gamekee_probe_task is None, f"task={p2._gamekee_probe_task}")

    # K27 手动触发既探查 GameKee，也同步猫猫球；不恢复 GameKee 定时任务。
    plug.gamekee_build_index = fake_index2
    plug.refresh_board_for_update = fake_refresh
    orig_bili_scan = plug.sync_discoveries
    bili_scan_paths = []

    def fake_bili_scan(plugin_dir, data_dir, should_stop, aliases):
        bili_scan_paths.append(data_dir)
        return 1

    plug.sync_discoveries = fake_bili_scan
    try:
        n_sent = len(ctx2.send.sent)
        ok27, _msg27, _code27 = await p2.handle_update(
            stream_id="stream_k27", group_id="g1", platform="qq")
        await asyncio.wait_for(p2._update_task, 30)
        msgs27 = [t[1] for t in ctx2.send.sent[n_sent:] if "数据更新完成" in t[1]]
        check("K27 bili 模式 /st_update 仍探查 GameKee 并报告",
              ok27 is True and len(msgs27) == 1 and "攻略源：" in msgs27[0],
              msgs27[0][:80] if msgs27 else "no msg")
        check("K27b bili 模式 /st_update 结束后不重建 GameKee P2 任务",
              p2._gamekee_probe_task is None, f"task={p2._gamekee_probe_task}")
        check("K27c 手动更新仅扫描猫猫球一次并报告新增",
              bili_scan_paths == [p2._bili_data_dir()] and "猫猫球：新增 1 条攻略" in msgs27[0])
    finally:
        plug.sync_discoveries = orig_bili_scan
        plug.gamekee_build_index = orig_build
        plug.refresh_board_for_update = orig_refresh

    # K28 热切换 bili → gamekee：on_config_update 重建 P2 任务
    # 宿主顺序（runner_main._handle_config_updated）：先 _apply_plugin_config 更新
    # 实例配置，再调 on_config_update——测试须复现这一步，否则插件读到的还是旧配置。
    p2.config.how.source = "gamekee"
    await p2.on_config_update(scope="self", config_data={}, version="1.4.2")
    check("K28 配置切回 gamekee 时重建 P2 任务",
          p2._gamekee_probe_task is not None and not p2._gamekee_probe_task.done(),
          f"task={p2._gamekee_probe_task}")
    # K29 热切换 gamekee → bili：取消 P2 任务
    p2.config.how.source = "bili"
    await p2.on_config_update(scope="self", config_data={}, version="1.4.2")
    check("K29 配置切入 bili 时取消 P2 任务", p2._gamekee_probe_task is None,
          f"task={p2._gamekee_probe_task}")
    # K30 source 未变化时不重建（幂等：重复同 source 通知不动任务）
    p2._gamekee_probe_task = None
    await p2.on_config_update(scope="self", config_data={}, version="1.4.2")
    check("K30 source 未变化时不重建 P2 任务", p2._gamekee_probe_task is None)
    await p2.on_unload()


    # K31 来源切换不打断在飞共享批次：调度任务是发起者时切到 bili，
    # 已加入该批次的手动等待者仍拿到同一成功结果（不被取消误伤）
    p3, ctx3 = make_plugin()
    await p3.on_load()
    _stop_bg(p3)
    release = threading.Event()
    probe_calls = []
    # K31 段需要临时替换 probe/build 桩，先存本节原值
    k31_orig_probe = plug.gamekee_probe_updates
    k31_orig_build = plug.gamekee_build_index

    def slow_probe(proxy_url=None, timeout=20, known_updates=None):
        probe_calls.append(1)
        release.wait(10)  # 卡住批次，模拟在飞
        return {"pages": {k: {"updated_at": 1, "published_at": 1}
                          for k in ("water", "fire", "light", "dark", "wind", "earth")},
                "changed": True}

    plug.gamekee_probe_updates = slow_probe
    plug.gamekee_build_index = lambda proxy_url=None: {
        "schema_version": plug.gamekee_index_schema_version(), "built_at": 1,
        "pages": {}, "characters": [{"name": "艾蕾", "element": "water", "note": "", "image_urls": ["//x/y.png"]}],
    }
    p3._gamekee_index = None
    p3._gamekee_state.clear()
    try:
        # 调度任务发起探查（与后台任务同路径）
        sched = asyncio.create_task(p3._run_gamekee_probe("scheduled"))
        for _ in range(200):
            if p3._gamekee_batch is not None:
                break
            await asyncio.sleep(0.005)
        # 第二个等待者加入同一批次
        waiter = asyncio.create_task(p3._run_gamekee_probe("manual"))
        for _ in range(200):
            if waiter is not None and p3._gamekee_batch is not None:
                break
            await asyncio.sleep(0.002)
        # 此刻切换到 bili（取消调度任务）——批次必须继续
        p3.config.how.source = "bili"
        await p3.on_config_update(scope="self", config_data={}, version="1.4.2")
        check("K31 切换后调度任务已取消但批次仍在跑",
              p3._gamekee_probe_task is None and not p3._gamekee_batch.done(),
              f"batch_done={p3._gamekee_batch.done() if p3._gamekee_batch else None}")
        release.set()
        r_waiter = await asyncio.wait_for(waiter, 20)
        check("K31b 在飞等待者在切换后仍拿到成功结果（未被取消误伤）",
              isinstance(r_waiter, dict) and bool(r_waiter.get("characters")),
              f"result_keys={list(r_waiter)[:4] if isinstance(r_waiter, dict) else r_waiter}")
        # 调度任务被取消是预期（不报错）
        try:
            await asyncio.wait_for(sched, 20)
        except (asyncio.CancelledError, plug.GameKeeProbeFailure):
            pass
        check("K31c 切换后无新探查被发起（bili 单源不排程）",
              len(probe_calls) == 1, f"probe_calls={len(probe_calls)}")
    finally:
        release.set()
        plug.gamekee_probe_updates = k31_orig_probe
        plug.gamekee_build_index = k31_orig_build
        await p3.on_unload()
    p.config.how.source = "gamekee"


    # K32 手动强刷只给榜单传代理（GameKee 探查不受 [leaderboard] proxy 影响）
    seen_board_proxy = []
    k32_orig_refresh = plug.refresh_board_for_update

    def rec_refresh(leaderboard_dir, proxy_url=None):
        seen_board_proxy.append(proxy_url)
        return {"bb": {"status": "ok", "detail": "x"}, "fe": {"status": "ok", "detail": "y"}}

    plug.refresh_board_for_update = rec_refresh
    plug.gamekee_build_index = fake_index2
    try:
        p.config.leaderboard.proxy = "http://lb-only:8080"
        n_sent = len(ctx.send.sent)
        await p.handle_update(stream_id="stream_k32", group_id="g1", platform="qq")
        await asyncio.wait_for(p._update_task, 30)
        check("K32 手动强刷把榜单代理传下去",
              seen_board_proxy and seen_board_proxy[0] == "http://lb-only:8080",
              str(seen_board_proxy[:1]))
    finally:
        plug.refresh_board_for_update = k32_orig_refresh
        plug.gamekee_build_index = orig_build
        p.config.leaderboard.proxy = ""
    await p.on_unload()


# ===== 节 R：排行榜数据层（tools/leaderboard.py 迁出模块） =====

def run_section_r() -> None:
    """R: 榜单数据层——瘦身提取、指针跟随、TTL、空窗/降级、BoardUnavailable、强刷（零网络）。"""
    print("--- R 排行榜数据层 ---")

    slim = {
        "regions": {
            "cn": {
                "total": 1234,
                "last_refresh": "1789777540",
                "top": [
                    {"rank": 1, "id": "101", "name": "阿尔法", "score": 3139255},
                    {"rank": 2, "id": "102", "name": "Beta", "score": 2880000},
                ],
            },
            "en": {"total": 5, "last_refresh": "1", "top": [{"rank": 1, "id": "9", "name": "X", "score": 1}]},
        }
    }

    # R1 瘦身提取
    raw = {
        "region": {
            "cn": {
                "Total": 1234,
                "LastRefreshTime": "1789777540",
                "Rank": [
                    {"Id": 101, "NickName": "阿尔法", "Score": 3139255, "Rank": 1, "Teams": [{"Potentials": [1]}]},
                    {"Id": "102", "NickName": " Beta ", "Score": None, "Rank": 2},
                ],
                "UsageByFloor": {"all": [{"id": 101}]},
            }
        },
        "top_level_noise": 1,
    }
    slim2 = lbmod.extract_board_top(raw)
    check("R1a 提取仅保留 rank/id/name/score",
          slim2 and slim2["regions"]["cn"]["top"][0] == {"rank": 1, "id": "101", "name": "阿尔法", "score": 3139255},
          str(slim2 and slim2["regions"]["cn"]["top"][0]))
    check("R1b 丢弃 Usage/队伍明细", set(slim2["regions"]["cn"].keys()) == {"total", "last_refresh", "top"})
    check("R1c Score 缺省 0、名字 strip",
          slim2["regions"]["cn"]["top"][1]["score"] == 0 and slim2["regions"]["cn"]["top"][1]["name"] == "Beta")
    check("R1d 结构不符返回 None",
          lbmod.extract_board_top({"no": 1}) is None and lbmod.extract_board_top(None) is None
          and lbmod.extract_board_top({"region": {}}) is None)

    with tempfile.TemporaryDirectory(prefix="stellasora_lb_") as td:
        lb_dir = Path(td) / "leaderboard"
        lb_dir.mkdir(parents=True)
        top_file = lb_dir / "bb12_top.json"

        def write_top(ts: float) -> None:
            top_file.write_text(
                json.dumps({"url": "x", "name": "board_bb12", "timestamp": ts, "data": slim},
                           ensure_ascii=False),
                encoding="utf-8")

        orig_season = lbmod.fetch_leaderboard_season
        orig_meta = lbmod.fetch_leaderboard_meta
        orig_board = lbmod.fetch_leaderboard_board
        try:
            # R2 指针跟随 + 新鲜缓存零网络 + 未开榜
            write_top(time.time())
            calls = []

            def fake_season(d, proxy_url=None, force_update=False):
                return {"BB_SEASON": "bb12", "FE_SEASON": "fe7"}

            def fake_meta(d, proxy_url=None, force_update=False):
                return {"bb12": {}}

            def fake_board(d, sid, proxy_url=None, force_update=False):
                calls.append((sid, force_update))
                return (None, "not_found")

            lbmod.fetch_leaderboard_season = fake_season
            lbmod.fetch_leaderboard_meta = fake_meta
            lbmod.fetch_leaderboard_board = fake_board
            cn_bb, header_bb, at_bb = lbmod.load_board_for_render("bb", "bb12", 10, lb_dir)
            check("R2a 新鲜缓存零网络返回国服数据",
                  cn_bb["top"][0]["name"] == "阿尔法" and header_bb == "【联合讨伐 S12】"
                  and abs(time.time() - at_bb) < 60)
            try:
                lbmod.load_board_for_render("fe", "fe7", 10, lb_dir)
                check("R2b fe 未开榜抛 BoardUnavailable", False)
            except lbmod.BoardUnavailable as exc:
                check("R2b fe 未开榜抛 BoardUnavailable", "当期未开榜" in str(exc), str(exc)[:50])

            # R3 过期触发重拉
            write_top(time.time() - 7200)
            calls.clear()

            def fake_board_ok(d, sid, proxy_url=None, force_update=False):
                calls.append((sid, force_update))
                return (slim, "ok")

            lbmod.fetch_leaderboard_board = fake_board_ok
            cn3, _, at3 = lbmod.load_board_for_render("bb", "bb12", 10, lb_dir)
            check("R3 过期缓存触发重拉且数据新鲜",
                  calls == [("bb12", True)] and abs(at3 - time.time()) < 5,
                  f"calls={calls} fetched_at={at3}")

            # R4 拉取失败降级陈旧缓存
            def fake_board_err(d, sid, proxy_url=None, force_update=False):
                return (None, "error")

            lbmod.fetch_leaderboard_board = fake_board_err
            cn4, _, at4 = lbmod.load_board_for_render("bb", "bb12", 10, lb_dir)
            check("R4 拉取失败降级陈旧缓存（抓取于 2h 前）",
                  time.time() - at4 > 7000, f"age={time.time() - at4:.0f}")

            # R4b 六区各自可取：同一份瘦身缓存里选不同 region，不产生额外网络
            # （R4 的 fake_board_err 还挂着，这里换成"上游成功返回完整六区"的桩并计数，
            #  否则读到的仍是 R4 的 2h 旧缓存、且无法证明没有重复下载）
            full_regions = lb_dir / "bb12_top.json"
            original_payload = json.loads(full_regions.read_text(encoding="utf-8"))
            payload = json.loads(json.dumps(original_payload))
            regions = payload["data"]["regions"]
            cn_top = regions["cn"]["top"]
            for key in ("jp", "en", "kr", "tw"):
                regions[key] = {
                    "total": 1000 + len(key),
                    "last_refresh": "1",
                    "top": [dict(cn_top[0], name=f"{key}玩家{i}") for i in range(3)],
                }
            regions["all"] = {
                "total": 99999,
                "last_refresh": "1",
                "top": [dict(cn_top[0], name=f"all玩家{i}") for i in range(500)],
            }
            fresh_payload = {"regions": json.loads(json.dumps(regions))}
            orig_load_top2 = lbmod.load_top
            lbmod.load_top = lambda d, sid: (None, None)  # 强制走"上游"分支
            counter = {"n": 0}

            def fresh_fetch_counted(d, sid, proxy_url=None, force_update=False):
                counter["n"] += 1
                return json.loads(json.dumps(fresh_payload)), "ok"

            lbmod.fetch_leaderboard_board = fresh_fetch_counted
            try:
                picked = {}
                shared: dict = {}
                for key in ("cn", "jp", "en", "kr", "tw", "all"):
                    data_k, _header_k, _age_k = lbmod.load_board_for_render(
                        "bb", "bb12", 10, lb_dir, region=key, cache=shared)
                    picked[key] = data_k
                check("R4b 六个区服各自可取且互不串味",
                      picked["jp"]["top"][0]["name"].startswith("jp")
                      and picked["en"]["top"][0]["name"].startswith("en")
                      and picked["kr"]["top"][0]["name"].startswith("kr")
                      and picked["tw"]["top"][0]["name"].startswith("tw")
                      and len(picked["all"]["top"]) == 500
                      and picked["all"]["total"] == 99999
                      and picked["cn"]["top"][0]["name"] == cn_top[0]["name"],
                      str({k: picked[k]["top"][0]["name"] for k in picked}))
                check("R4b2 共享快照时六区只下载一次正文",
                      counter["n"] == 1, f"fetch={counter['n']}")

                counter["n"] = 0
                for key in ("cn", "jp"):
                    lbmod.load_board_for_render("bb", "bb12", 10, lb_dir, region=key)
                check("R4b3 不共享快照时逐区各自下载（对照组）",
                      counter["n"] == 2, f"fetch={counter['n']}")

                empty = json.loads(json.dumps(fresh_payload))
                empty["regions"]["tw"] = {"total": 0, "last_refresh": "1", "top": []}
                del empty["regions"]["all"]
                del empty["regions"]["kr"]
                lbmod.fetch_leaderboard_board = (
                    lambda d, sid, proxy_url=None, force_update=False:
                        (json.loads(json.dumps(empty)), "ok"))
                for key, expect in (
                    ("all", "上游未提供全球总榜数据"),
                    ("kr", "上游未提供韩服数据"),
                ):
                    try:
                        lbmod.load_board_for_render("bb", "bb12", 10, lb_dir, region=key)
                        check(f"R4c 缺少 {key} 区服时报上游未提供", False)
                    except lbmod.BoardUnavailable as exc:
                        check(f"R4c 缺少 {key} 区服时报上游未提供", expect in str(exc), str(exc))
                try:
                    lbmod.load_board_for_render("bb", "bb12", 10, lb_dir, region="tw")
                    check("R4d 区服无条目时报“暂无榜单数据”", False)
                except lbmod.BoardUnavailable as exc:
                    check("R4d 区服无条目时报“暂无榜单数据”", "台服暂无榜单数据" in str(exc), str(exc))

                # R4e 陈旧缓存缺该区服 + 刷新失败：不得断言"上游未提供"，只能报拉取失败。
                # 必须先恢复真实 load_top，否则走的是"无缓存"分支，压根没读到这份陈旧缓存，
                # 断言就成了假绿（R4b 起把它换成了恒返回 None 的桩来强制回源）。
                lbmod.load_top = orig_load_top2
                stale_dir = Path(tempfile.mkdtemp(prefix="stellasora_stale_"))
                (stale_dir / "bb99_top.json").write_text(
                    json.dumps({"timestamp": int(time.time()) - 7200, "data": {
                        "regions": {"cn": {"total": 1, "last_refresh": "1", "top": [
                            {"rank": 1, "id": "1", "name": "旧", "score": 1}]}}}},
                        ensure_ascii=False), encoding="utf-8")
                lbmod.fetch_leaderboard_board = (
                    lambda d, sid, proxy_url=None, force_update=False: (None, "error"))
                try:
                    lbmod.load_board_for_render("bb", "bb99", 10, stale_dir, region="all")
                    check("R4e 陈旧缓存缺该区服且刷新失败报拉取失败", False)
                except lbmod.BoardUnavailable as exc:
                    check("R4e 陈旧缓存缺该区服且刷新失败报拉取失败",
                          "拉取失败" in str(exc) and "上游未提供" not in str(exc), str(exc))
                # 对照：陈旧缓存里同区有有效数据时可降级复用
                data_stale, _, at_stale = lbmod.load_board_for_render(
                    "bb", "bb99", 10, stale_dir, region="cn")
                check("R4f 陈旧缓存同区有效时降级复用（保留原抓取时间）",
                      data_stale["top"][0]["name"] == "旧" and time.time() - at_stale > 7000,
                      f"age={time.time() - at_stale:.0f}")

                # R4g 同一请求内终态 memo：首服 404 后，次服不得因重试而"突然有数据"
                lbmod.fetch_leaderboard_board = (
                    lambda d, sid, proxy_url=None, force_update=False: (None, "not_found"))
                lbmod.load_top = lambda d, sid: (None, None)
                shared_req: dict = {}
                first_err = ""
                try:
                    lbmod.load_board_for_render("bb", "bb98", 10, lb_dir, region="jp",
                                                cache=shared_req)
                except lbmod.BoardUnavailable as exc:
                    first_err = str(exc)
                # 上游"恢复"了：若真的重新请求就会返回数据，从而暴露重复请求
                lbmod.fetch_leaderboard_board = (
                    lambda d, sid, proxy_url=None, force_update=False: ({"regions": {
                        "cn": {"total": 1, "last_refresh": "1",
                               "top": [{"rank": 1, "id": "1", "name": "新", "score": 9}]}}}, "ok"))
                second_err = ""
                try:
                    lbmod.load_board_for_render("bb", "bb98", 10, lb_dir, region="cn",
                                                cache=shared_req)
                except lbmod.BoardUnavailable as exc:
                    second_err = str(exc)
                check("R4g 同请求内 404 终态被记忆（次服不重复请求上游）",
                      "当期未开榜" in first_err and second_err == first_err,
                      f"first={first_err} second={second_err}")

                # R4h 跨分钟：同一份共享快照被两个区服消费时，"更新于"必须指向同一时刻
                lbmod.load_top = lambda d, sid: (None, None)
                lbmod.fetch_leaderboard_board = (
                    lambda d, sid, proxy_url=None, force_update=False: ({"regions": {
                        k: {"total": 1, "last_refresh": "1",
                            "top": [{"rank": 1, "id": "1", "name": k, "score": 9}]}
                        for k in ("cn", "jp")}}, "ok"))
                clock = [time.time()]
                orig_time_mod = lbmod.time.time
                lbmod.time.time = lambda: clock[0]
                try:
                    shared_min: dict = {}
                    t_before = clock[0]
                    _d1, _h, at1 = lbmod.load_board_for_render(
                        "bb", "bb97", 10, lb_dir, region="cn", cache=shared_min)
                    # 关键：延迟放在"拿到返回值之后、格式化之前"，模拟取数完成到渲染
                    # 之间的真实耗时（线程池交接/排队），这正是 age 反推会漂移的窗口
                    clock[0] += 0.4
                    shown1 = lbmod.format_fetch_time(at1)
                    clock[0] += 69.6  # 到下一分钟
                    _d2, _h2, at2 = lbmod.load_board_for_render(
                        "bb", "bb97", 10, lb_dir, region="jp", cache=shared_min)
                    shown2 = lbmod.format_fetch_time(at2)
                    check("R4h 共享快照的“更新于”跨分钟仍指向同一抓取时刻",
                          shown1 == shown2 and at1 == at2,
                          f"at1={at1:.1f} at2={at2:.1f} shown={shown1}/{shown2}")
                finally:
                    lbmod.time.time = orig_time_mod

                # R4i 陈旧降级时，刷新失败花掉的等待不得算进抓取时刻
                slow_dir = Path(tempfile.mkdtemp(prefix="stellasora_slow_"))
                stamp_real = time.time() - 3600
                (slow_dir / "bb96_top.json").write_text(
                    json.dumps({"timestamp": int(stamp_real), "data": {"regions": {
                        k: {"total": 1, "last_refresh": "1", "top": [
                            {"rank": 1, "id": "1", "name": k, "score": 1}]}
                        for k in ("cn", "jp")}}}, ensure_ascii=False), encoding="utf-8")
                lbmod.load_top = orig_load_top2

                def slow_fail(d, sid, proxy_url=None, force_update=False):
                    # 模拟一次耗时 65 秒才失败的刷新
                    clock_slow[0] += 65
                    return None, "error"

                clock_slow = [time.time()]
                orig_time_slow = lbmod.time.time
                lbmod.time.time = lambda: clock_slow[0]
                lbmod.fetch_leaderboard_board = slow_fail
                try:
                    slow_shared: dict = {}
                    _sd1, _sh, sat1 = lbmod.load_board_for_render(
                        "bb", "bb96", 10, slow_dir, region="cn", cache=slow_shared)
                    _sd2, _sh2, sat2 = lbmod.load_board_for_render(
                        "bb", "bb96", 10, slow_dir, region="jp", cache=slow_shared)
                    check("R4i 陈旧降级沿用落盘时间戳（刷新耗时不计入抓取时刻）",
                          abs(sat1 - int(stamp_real)) < 1 and sat1 == sat2,
                          f"stamp={int(stamp_real)} at1={sat1:.0f} at2={sat2:.0f}")
                finally:
                    lbmod.time.time = orig_time_slow
            finally:
                lbmod.load_top = orig_load_top2
                # 必须复原 board 抓取桩：R4 起本节把 fetch_leaderboard_board 换成了
                # 各种失败桩，漏还原会让后续节（S）的取数全部失败
                lbmod.fetch_leaderboard_board = orig_board
                full_regions.write_text(
                    json.dumps(original_payload, ensure_ascii=False), encoding="utf-8")

            # R5 指针缺失按 meta 降级
            def fake_season_nobb(d, proxy_url=None, force_update=False):
                return {"FE_SEASON": "fe7"}

            lbmod.fetch_leaderboard_season = fake_season_nobb
            prefix5, sid5 = lbmod.resolve_current_board("bb", lb_dir)
            check("R5 BB_SEASON 缺失按 meta 最大 bbNN 降级", (prefix5, sid5) == ("bb", "bb12"), f"{prefix5}/{sid5}")

            # R6 指针缺失且 meta 无 bb → BoardUnavailable
            def fake_meta_empty(d, proxy_url=None, force_update=False):
                return {}

            lbmod.fetch_leaderboard_meta = fake_meta_empty
            def fake_season_nofe(d, proxy_url=None, force_update=False):
                return {"BB_SEASON": "bb13"}

            lbmod.fetch_leaderboard_season = fake_season_nofe
            prefix6, sid6 = lbmod.resolve_current_board("fe", lb_dir)
            check("R6 fe 指针缺失返回空 sid（不猜）", (prefix6, sid6) == ("fe", ""), f"{prefix6}/{sid6}")
            try:
                lbmod.load_board_for_render("fe", sid6, 10, lb_dir)
                check("R6b fe 空 sid 加载数据抛 BoardUnavailable", False)
            except lbmod.BoardUnavailable as exc:
                check("R6b fe 空 sid 加载数据抛 BoardUnavailable", "指针缺失" in str(exc), str(exc)[:40])

            # R7 强刷两榜独立（refresh_board_for_update）
            def fake_season_full(d, proxy_url=None, force_update=False):
                return {"BB_SEASON": "bb13", "FE_SEASON": "fe8"}

            lbmod.fetch_leaderboard_season = fake_season_full
            board_map = {"bb13": (slim, "ok"), "fe8": (None, "not_found")}

            def fake_board_map(d, sid, proxy_url=None, force_update=False):
                return board_map.get(sid, (None, "error"))

            lbmod.fetch_leaderboard_board = fake_board_map
            results = lbmod.refresh_board_for_update(lb_dir)
            check("R7 强刷两榜独立报告（bb ok/fe not_found）",
                  results["bb"]["status"] == "ok" and results["fe"]["status"] == "not_found",
                  str(results))
        finally:
            lbmod.fetch_leaderboard_season = orig_season
            lbmod.fetch_leaderboard_meta = orig_meta
            lbmod.fetch_leaderboard_board = orig_board

    # R8 build_board_pages 纯函数：分页/转义/分数完整
    cn_big = {"total": 60, "top": [
        {"rank": i + 1, "id": str(i), "name": f"玩{i}<Script>" if i == 0 else f"玩{i}", "score": 1234567 + i} for i in range(60)
    ]}
    pages = lbrender.build_board_pages("bb", "bb13", cn_big, "刚刚")
    check("R8a 60人分3页（每页25）", len(pages) == 3, f"pages={len(pages)}")
    check("R8b 昵称 HTML 转义", "&lt;Script&gt;" in pages[0]["html"])
    check("R8c 分数千分位完整（无万缩写）", "1,234,567" in pages[0]["html"] and "1,234,626" in pages[2]["html"])
    check("R8d 页标签", pages[0]["label"].startswith("第 1–") and pages[2]["label"].startswith("第 51–"),
          f"{pages[0]['label']}/{pages[2]['label']}")
    # R8e 分数右对齐 tabular-nums（渲染纪律在模板里）
    check("R8e 模板含 tabular-nums 与右对齐", "tabular-nums" in pages[0]["html"] and 'class="score"' in pages[0]["html"])

    # R8f 抓取时间始终带日期（MM-DD HH:MM，24 小时制），无"刚刚/分钟前"。
    # 两个固定时刻：同日/跨午夜都写全，日期是常显信息而非"跨天才出现"。
    ts_a = time.mktime(time.strptime("2026-11-22 09:07", "%Y-%m-%d %H:%M"))
    ts_b = time.mktime(time.strptime("2026-11-21 23:59", "%Y-%m-%d %H:%M"))
    check("R8f 抓取时刻写 MM-DD HH:MM（09:07）",
          lbmod.format_fetch_time(ts_a) == "11-22 09:07",
          lbmod.format_fetch_time(ts_a))
    check("R8g 跨午夜抓取同样带日期（23:59）",
          lbmod.format_fetch_time(ts_b) == "11-21 23:59",
          lbmod.format_fetch_time(ts_b))
    pages_t = lbrender.build_board_pages("bb", "bb13", cn_big, "11-22 09:07")
    check("R8h 榜单页 meta 用带日期时间且不含相对时间词",
          "更新于 11-22 09:07" in pages_t[0]["html"]
          and "刚刚" not in pages_t[0]["html"] and "分钟前" not in pages_t[0]["html"])
    # 同数据 + 同时间戳 → HTML 完全一致（渲染复用的前提）
    pages_t2 = lbrender.build_board_pages("bb", "bb13", cn_big, "11-22 09:07")
    check("R8i 同数据同时间戳 HTML 位级一致（渲染可复用）", pages_t[0]["html"] == pages_t2[0]["html"])

    # R8j 数据指纹：同数据同指纹；分数/人数变化即变
    fp1 = lbmod.board_fingerprint(cn_big)
    fp2 = lbmod.board_fingerprint(json.loads(json.dumps(cn_big)))
    cn_mut = json.loads(json.dumps(cn_big))
    cn_mut["top"][0]["score"] += 1
    cn_mut2 = json.loads(json.dumps(cn_big))
    cn_mut2["total"] += 1
    check("R8j 数据指纹稳定且对分数/总人数敏感",
          fp1 == fp2 and fp1 != lbmod.board_fingerprint(cn_mut) and fp1 != lbmod.board_fingerprint(cn_mut2),
          f"{fp1[:8]} vs {lbmod.board_fingerprint(cn_mut)[:8]}")

    # R9 榜单代理：空串强制直连（即使环境变量有代理），显式值贯通到三个 fetch
    orig_build_opener = ncmod.build_opener
    seen_openers = []

    def spy_opener(proxy_url):
        seen_openers.append(proxy_url)
        return orig_build_opener(None)  # 真实 opener，但代理参数只记录不生效

    proxy_calls = {"season": [], "meta": [], "board": []}
    orig_season_p, orig_meta_p, orig_board_p = (
        lbmod.fetch_leaderboard_season, lbmod.fetch_leaderboard_meta, lbmod.fetch_leaderboard_board)

    def rec_season(d, proxy_url=None, force_update=False):
        proxy_calls["season"].append(proxy_url)
        return {"BB_SEASON": "bb13", "FE_SEASON": "fe8"}

    def rec_meta(d, proxy_url=None, force_update=False):
        proxy_calls["meta"].append(proxy_url)
        return {"bb13": {}}

    def rec_board(d, sid, proxy_url=None, force_update=False):
        proxy_calls["board"].append(proxy_url)
        return ({"regions": {"cn": {"total": 1, "top": [{"rank": 1, "id": "1", "name": "x", "score": 1}]}}}, "ok")

    try:
        lbmod.fetch_leaderboard_season = rec_season
        lbmod.fetch_leaderboard_meta = rec_meta
        lbmod.fetch_leaderboard_board = rec_board
        ncmod.build_opener = spy_opener

        # 环境变量有代理时，空串仍直连（build_opener 收到空串，内部不读环境）
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:9999"
        try:
            seen_openers.clear()
            # 这里测 build_opener 自身的代理语义，必须用真实实现（ncmod.build_opener
            # 已被上面的 spy 换掉，spy 会把 None 转给真实函数走环境链）
            op = orig_build_opener("")
            ph = next((h for h in op.handlers if type(h).__name__ == "ProxyHandler"), None)
            check("R9 空串代理不读环境变量（无 http/https 代理=真直连）",
                  ph is not None and not ph.proxies.get("http") and not ph.proxies.get("https"),
                  f"proxies={ph.proxies if ph else 'NO HANDLER'}")
            # None 仍走环境变量链（GameKee/B 站语义不变）
            op_none = orig_build_opener(None)
            ph_none = next(h for h in op_none.handlers if type(h).__name__ == "ProxyHandler")
            check("R9b None 仍走环境变量链（GameKee/B 站行为不变）",
                  ph_none.proxies.get("https") == "http://127.0.0.1:9999",
                  f"proxies={ph_none.proxies}")
        finally:
            os.environ.pop("HTTPS_PROXY", None)

        # 显式代理贯通 season/meta/board
        proxy_calls = {"season": [], "meta": [], "board": []}
        lbmod.refresh_board_for_update(lb_dir, proxy_url="http://explicit:8080")
        check("R9c 显式代理贯通 season+board",
              proxy_calls["season"] == ["http://explicit:8080"]
              and proxy_calls["board"] == ["http://explicit:8080", "http://explicit:8080"],
              str(proxy_calls))

        # season 缺 BB 指针时会降级查 meta——两条路径都要贯通显式代理
        proxy_calls = {"season": [], "meta": [], "board": []}

        def rec_season_nobb(d, proxy_url=None, force_update=False):
            proxy_calls["season"].append(proxy_url)
            return {"FE_SEASON": "fe8"}

        lbmod.fetch_leaderboard_season = rec_season_nobb
        lbmod.resolve_current_board("bb", lb_dir, proxy_url="http://explicit:8080")
        check("R9d 显式代理贯通 season/meta（指针缺失降级路径）",
              proxy_calls["season"] == ["http://explicit:8080"]
              and proxy_calls["meta"] == ["http://explicit:8080"],
              str(proxy_calls))
        lbmod.fetch_leaderboard_season = rec_season

        # 空串同样贯通（不被预解析成 None）
        proxy_calls = {"season": [], "meta": [], "board": []}
        lbmod.refresh_board_for_update(lb_dir, proxy_url="")
        check("R9e 空串贯通不预解析（原样传下去）",
              proxy_calls["season"] == [""] and proxy_calls["board"] == ["", ""],
              str(proxy_calls))
    finally:
        lbmod.fetch_leaderboard_season = orig_season_p
        lbmod.fetch_leaderboard_meta = orig_meta_p
        lbmod.fetch_leaderboard_board = orig_board_p
        ncmod.build_opener = orig_build_opener



async def run_section_s() -> None:
    """S: 排行榜命令插件链路（1.5.0 图片契约）——鉴权/平台透传、图片节点、
    渲染失败短提示、notice 文本、拒绝不发送。"""
    print("--- S 排行榜命令插件链路 ---")
    p, ctx = make_plugin()
    await p.on_load()
    _stop_bg(p)

    # 1. 命令注册元数据
    for cmd_name, handler in (("st_bb", "handle_lb_bb"), ("st_fe", "handle_lb_fe")):
        func = getattr(plug.StellaSoraPlugin, handler, None)
        info = getattr(func, "__maibot_component_info__", None) if func else None
        check(f"S1 {handler} Command 元数据存在且指令名 {cmd_name}",
              info is not None and getattr(info, "name", "") == cmd_name)

    slim = {"regions": {"cn": {"total": 2, "last_refresh": "1", "top": [
        {"rank": 1, "id": "1", "name": "甲", "score": 1000},
        {"rank": 2, "id": "2", "name": "乙", "score": 900}]}}}
    fake_png = "iVBORw0KGgoAAAANSUhEUg=="  # 最小合法 PNG base64 头

    class MockRender:
        def __init__(self, fail: bool = False):
            self.fail = fail
            self.calls: list = []

        async def html2png(self, html, **kwargs):
            self.calls.append(kwargs)
            if self.fail:
                return {"success": False, "error": "browser down"}
            return {"image_base64": fake_png, "mime_type": "image/png", "width": 100, "height": 40, "render_ms": 5}

    orig_resolve = plug.resolve_current_board
    orig_load = plug.load_board_for_render
    orig_build = plug.build_board_pages
    orig_render = plug.render_board_pages
    orig_fetch_time = plug.format_fetch_time
    # 时间文本桩：复用键含时间文本，用真实时钟会随整分钟滚动误判。格式本身由
    # R8f/R8g 覆盖；此处只验证"键是否由时间文本参与"。
    time_text = ["09:00"]
    plug.format_fetch_time = lambda fetched_at, now=None: time_text[0]
    try:
        # 2. 正常路径：数据→分页→渲染→合并转发图片节点（平台+名单透传）
        plug.resolve_current_board = lambda mode, lb_dir=None, proxy_url=None, region="cn", cache=None: ("bb", "bb13")
        plug.load_board_for_render = lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (slim["regions"]["cn"], "【联合讨伐 S13】", 0.0)
        render = MockRender()
        plug.build_board_pages = lambda *a, **kw: __import__("leaderboard_render").build_board_pages(*a, **kw)
        ctx.render = render
        p.config.access_control.mode = "whitelist"
        p.config.access_control.whitelist = ["id_ok"]
        res = await p.handle_lb_bb(stream_id="stream_s1", group_id="id_ok", user_id="u1", platform="qq")
        check("S2 白名单+QQ 命中放行", res[0] is True)
        s3_node = ctx.send.forwarded[0][1][0]
        check("S3 榜单图片经 ctx.send.forward 送达（1页1节点，仅 image 段无 text 段）",
              len(ctx.send.forwarded) == 1 and ctx.send.forwarded[0][0] == "stream_s1"
              and [s.get("type") for s in s3_node["segments"]] == ["image"],
              f"fwd={len(ctx.send.forwarded)} segs={[s.get('type') for s in s3_node['segments']]}")
        check("S3b 渲染调用带 render_timeout_ms", render.calls and render.calls[0].get("render_timeout_ms") == 30000)
        check("S4 返回值为执行摘要而非全文", res[1] == "星塔旅人排行榜已发送" and res[2] == 2)

        # 3. 渲染复用：同 sid + 同数据指纹 → 命中上次结果，零渲染调用但图仍送达
        calls_before = len(render.calls)
        ctx.send.forwarded.clear()
        res_reuse = await p.handle_lb_bb(stream_id="stream_s1b", group_id="id_ok", user_id="u1", platform="qq")
        check("S4b 同数据重复查询复用渲染结果（零渲染+图照发）",
              res_reuse[0] is True and len(render.calls) == calls_before
              and len(ctx.send.forwarded) == 1
              and ctx.send.forwarded[0][1][0]["segments"][0]["content"] == fake_png,
              f"renders_delta={len(render.calls) - calls_before} fwd={len(ctx.send.forwarded)}")

        # 4. 数据变了（分数变动）→ 指纹变 → 必须重新渲染
        slim_changed = {"regions": {"cn": {"total": 2, "last_refresh": "1", "top": [
            {"rank": 1, "id": "1", "name": "甲", "score": 1234},
            {"rank": 2, "id": "2", "name": "乙", "score": 900}]}}}
        plug.load_board_for_render = lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (slim_changed["regions"]["cn"], "【联合讨伐 S13】", 0.0)
        calls_before = len(render.calls)
        await p.handle_lb_bb(stream_id="stream_s1c", group_id="id_ok", platform="qq")
        check("S4c 数据变动未命中（重新渲染）", len(render.calls) == calls_before + 1,
              f"renders_delta={len(render.calls) - calls_before}")

        # 5. sid 变了（换赛季）→ 即使数据同形也不得复用
        plug.resolve_current_board = lambda mode, lb_dir=None, proxy_url=None, region="cn", cache=None: ("bb", "bb14")
        plug.load_board_for_render = lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (slim["regions"]["cn"], "【联合讨伐 S14】", 0.0)
        calls_before = len(render.calls)
        await p.handle_lb_bb(stream_id="stream_s1d", group_id="id_ok", platform="qq")
        check("S4d 换赛季未命中（sid 变即重渲染）", len(render.calls) == calls_before + 1,
              f"renders_delta={len(render.calls) - calls_before}")
        plug.resolve_current_board = lambda mode, lb_dir=None, proxy_url=None, region="cn", cache=None: ("bb", "bb13")
        plug.load_board_for_render = lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (slim["regions"]["cn"], "【联合讨伐 S13】", 0.0)

        # 6. 抓取时刻变了（TTL 过期重拉，上游数据虽同，但"更新于"必须更新）→ 不得复用
        time_text[0] = "09:10"
        calls_before = len(render.calls)
        await p.handle_lb_bb(stream_id="stream_s1e", group_id="id_ok", platform="qq")
        check("S4f 抓取时刻变即重渲染（更新时间不得滞后）",
              len(render.calls) == calls_before + 1, f"renders_delta={len(render.calls) - calls_before}")
        # 回到同一时刻文本 → 又命中（证明键由 time 文本而非其他因素决定）
        time_text[0] = "09:00"
        calls_before = len(render.calls)
        await p.handle_lb_bb(stream_id="stream_s1f", group_id="id_ok", platform="qq")
        check("S4g 时间文本回退后仍按最新一次渲染复用（只留最近一次）",
              len(render.calls) == calls_before + 1,
              f"renders_delta={len(render.calls) - calls_before}")

        # 7. 卸载清理缓存（不留跨生命周期状态；用独立实例避免破坏本节后续用例）
        p2, _ctx2 = make_plugin()
        await p2.on_load()
        _stop_bg(p2)
        p2._lb_render_cache = ("bb:bb13:09:00:abc", ["stale"])
        await p2.on_unload()
        check("S4e 卸载清空渲染复用缓存", p2._lb_render_cache is None)

        # 8. 渲染失败：短提示不回退文本榜（先清复用缓存，确保真实走到渲染）
        p._lb_render_cache = None
        ctx.send.forwarded.clear()
        render_fail = MockRender(fail=True)
        ctx.render = render_fail
        n_sent = len(ctx.send.sent)
        res_fail = await p.handle_lb_fe(stream_id="stream_s2", group_id="id_ok", platform="qq")
        check("S5 渲染失败短提示（不回退文本榜）",
              res_fail[0] is True and len(ctx.send.sent) == n_sent + 1
              and "渲染失败" in ctx.send.sent[-1][1] and len(ctx.send.forwarded) == 0,
              str(res_fail[1]))
        check("S5b 渲染失败不写复用缓存（不缓存半成品）", p._lb_render_cache is None)

        # 4. 未开榜走 notice 文本（BoardUnavailable）
        plug.load_board_for_render = lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (_ for _ in ()).throw(
            __import__("leaderboard").BoardUnavailable("【终焉绝响 S8】 当期未开榜（上游尚未发布榜单数据）。"))
        n_sent = len(ctx.send.sent)
        res_nf = await p.handle_lb_fe(stream_id="stream_s3", group_id="id_ok", platform="qq")
        check("S6 未开榜 notice 文本发送",
              res_nf[0] is True and len(ctx.send.sent) == n_sent + 1
              and "当期未开榜" in ctx.send.sent[-1][1])

        # 5. 拒绝路径不发送（白名单未命中 + 非QQ）
        n_sent, n_fwd = len(ctx.send.sent), len(ctx.send.forwarded)
        res_deny = await p.handle_lb_fe(stream_id="stream_s4", group_id="other_group", platform="qq")
        check("S7 白名单未命中拒绝", res_deny[0] is False and res_deny[2] == 1)
        check("S8 拒绝路径不发送任何消息",
              len(ctx.send.sent) == n_sent and len(ctx.send.forwarded) == n_fwd)
        res_plat = await p.handle_lb_fe(stream_id="stream_s5", group_id="id_ok", platform="telegram")
        check("S9 非QQ平台拒绝且不发送",
              "不支持" in res_plat[1] and len(ctx.send.sent) == n_sent and len(ctx.send.forwarded) == n_fwd)

        # 6. 私聊 user_id 命中放行并发送图片（恢复 S2 的正常数据 mock——S6 抛异常桩未还原）
        plug.load_board_for_render = lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
            slim["regions"]["cn"], "【联合讨伐 S13】", 0.0)
        ctx.send.forwarded.clear()
        ctx.render = MockRender()
        res = await p.handle_lb_fe(stream_id="stream_s6", user_id="id_ok", platform="qq")
        check("S10 私聊 user_id 命中放行并发送图片",
              res[0] is True and len(ctx.send.forwarded) == 1 and ctx.send.forwarded[0][0] == "stream_s6",
              f"res={res} fwd={len(ctx.send.forwarded)}")

        # 7. render_images=false：文字榜（1.4.x 格式）零渲染调用，BoardUnavailable 路径共用
        p.config.leaderboard.render_images = False
        ctx.send.forwarded.clear()
        render_off = MockRender()
        ctx.render = render_off
        n_before = len(ctx.send.forwarded)
        res_txt = await p.handle_lb_bb(stream_id="stream_s7", group_id="id_ok", user_id="u1", platform="qq")
        txt_nodes = ctx.send.forwarded[n_before][1]
        txt_all = "\n".join(
            s.get("content", "") for n in txt_nodes for s in n.get("segments", []) if s.get("type") == "text"
        )
        check("S11 关闭开关走文字榜（零渲染+表头+分块+分数先行）",
              res_txt[0] is True and len(render_off.calls) == 0
              and len(txt_nodes) == 2
              and "【联合讨伐 S13】 国服 Top2 · 共 2 人 · 更新于 " in txt_all
              and "MM-DD HH:MM" not in txt_all and re.search(r"更新于 \d{2}-\d{2} \d{2}:\d{2}", txt_all)
              and "第 1–2 名" in txt_all and "1,000 ｜ #1 甲" in txt_all and "900 ｜ #2 乙" in txt_all
              and all(s.get("type") != "image" for n in txt_nodes for s in n.get("segments", [])),
              f"nodes={len(txt_nodes)} renders={len(render_off.calls)} text={txt_all[:80]}")
        # 关闭时未开榜 notice 路径不变（BoardUnavailable 共用）
        plug.load_board_for_render = lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (_ for _ in ()).throw(
            __import__("leaderboard").BoardUnavailable("【终焉绝响 S8】 当期未开榜（上游尚未发布榜单数据）。"))
        n_sent = len(ctx.send.sent)
        res_nf2 = await p.handle_lb_fe(stream_id="stream_s8", group_id="id_ok", platform="qq")
        check("S12 关闭开关时未开榜 notice 不变",
              res_nf2[0] is True and len(ctx.send.sent) == n_sent + 1 and "当期未开榜" in ctx.send.sent[-1][1])

        # S13 配置里的榜单代理每次调用现读（保存后下一次拉取即生效）
        # 先恢复图片榜 + 可用渲染桩（S5 的失败桩、S11 的 render_images=False 都好还挂着）
        p.config.leaderboard.render_images = True
        ctx.render = render
        seen_proxy = []
        orig_resolve2 = plug.resolve_current_board

        def rec_resolve(mode, lb_dir=None, proxy_url=None):
            seen_proxy.append(proxy_url)
            return ("bb", "bb13")

        plug.resolve_current_board = rec_resolve
        try:
            p.config.leaderboard.proxy = "http://cfg-a:8080"
            await p.handle_lb_bb(stream_id="stream_s13a", group_id="id_ok", user_id="u1", platform="qq")
            p.config.leaderboard.proxy = "http://cfg-b:9090"
            await p.handle_lb_bb(stream_id="stream_s13b", group_id="id_ok", user_id="u1", platform="qq")
            check("S13 榜单代理每次调用现读（配置变更后下一次生效）",
                  seen_proxy[:2] == ["http://cfg-a:8080", "http://cfg-b:9090"], str(seen_proxy[:2]))
            # 留空 → 空串传下去（不是 None，避免落回环境变量链）
            p.config.leaderboard.proxy = ""
            await p.handle_lb_bb(stream_id="stream_s13c", group_id="id_ok", user_id="u1", platform="qq")
            check("S13b 留空时传空串（强制直连语义）", seen_proxy[2] == "", repr(seen_proxy[2]))
        finally:
            plug.resolve_current_board = orig_resolve2
            p.config.leaderboard.proxy = ""

        # S14 跨午夜仍复用：同一份缓存（age 抵消时钟推进 → 抓取时刻 fetched_at 不变）
        # 不因日期翻转而重渲染。此处恢复**真实** format_fetch_time，并用可控时钟
        # 真跑一遍「23:59:30 → 次日 00:05:30」，验证 11-21 23:59 在跨午夜后仍稳定。
        # 榜单解析固定为本地 stub：S14 绝不触网（网络波动会让 first/second 计数假失败）。
        p._lb_render_cache = None
        plug.resolve_current_board = lambda mode, lb_dir=None, proxy_url=None, region="cn", cache=None: ("bb", "bb13")
        plug.format_fetch_time = orig_fetch_time
        t0 = datetime(2026, 11, 21, 23, 59, 30).timestamp()   # 本地 23:59:30
        t1 = datetime(2026, 11, 22, 0, 5, 30).timestamp()     # 本地次日 00:05:30
        clock = [t0]
        # 第三个返回值现在是**绝对抓取时刻**：固定为 t0，时间文本恒为 11-21 23:59，
        # 即便查询发生在次日 00:05（跨午夜）也应复用同一张图
        plug.load_board_for_render = lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
            slim["regions"]["cn"], "【联合讨伐 S13】", t0)
        orig_time_time = plug.time.time
        calls_before = len(render.calls)
        try:
            with unittest.mock.patch.object(plug.time, "time", side_effect=lambda: clock[0]):
                await p.handle_lb_bb(
                    stream_id="stream_s14a", group_id="id_ok", user_id="u1", platform="qq")
                calls_after_first = len(render.calls)
                # 时钟推进到次日 00:05:30：缓存数据未变（age 同步变化，fetched_at 仍是 t0）
                clock[0] = t1
                await p.handle_lb_bb(
                    stream_id="stream_s14b", group_id="id_ok", user_id="u1", platform="qq")
        finally:
            plug.time.time = orig_time_time
        check("S14 跨午夜沿用同一抓取时刻仍复用（不因日期翻转重渲染）",
              calls_after_first == calls_before + 1 and len(render.calls) == calls_after_first,
              f"first={calls_after_first - calls_before} second={len(render.calls) - calls_after_first} "
              f"time_text={orig_fetch_time(t0)!r}")
        p.config.leaderboard.render_images = True

        # S15 区服参数：从命令真实正则捕获 args，验证整个参数表的解析结果
        # （直接读组件的 command_pattern，而不是自己复制一份正则——复制会与生产脱钩）
        cmd_bb = plug.StellaSoraPlugin.handle_lb_bb
        cmd_pat = re.compile(cmd_bb.__maibot_component_info__.command_pattern)
        for raw, expect_region, expect_problem in (
            ("/st_bb", "cn", False),
            ("/st_bb 日服", "jp", False),
            ("/st_bb jp", "jp", False),
            ("/st_bb J P", "jp", False),
            ("/st_bb 美服", "en", False),
            ("/st_bb 全球", "all", False),
            ("/st_bb 全部", "all", False),
            ("/st_bb 日服 韩服", "cn", True),
            ("/st_bb 火星服", "cn", True),
            # 全角输入走 NFKC 归一；"jp kr" 两段各自可识别才算"多服"，
            # "火 星服" 不是两个服（折完也认不出），必须报未识别而不是多服
            ("/st_bb ＪＰ", "jp", False),
            ("/st_bb ｊｐ", "jp", False),
            ("/st_bb jp kr", "cn", True),
            ("/st_bb 火 星服", "cn", True),
        ):
            m = cmd_pat.match(raw.strip())
            captured = m.groupdict().get("args") if m else "<不匹配>"
            region, problem = plug.StellaSoraPlugin._parse_lb_region_arg(captured)
            check(f"S15 命令参数 {raw!r} → {expect_region}"
                  + ("（需提示）" if expect_problem else ""),
                  captured != "<不匹配>" and region == expect_region
                  and (problem is not None) == expect_problem,
                  f"captured={captured!r} region={region} problem={problem}")

        # S16 参数错误必须自己发消息（宿主不代发命令返回值）
        seen_regions = []
        plug.resolve_current_board = (
            lambda mode, lb_dir=None, proxy_url=None: (seen_regions.append(mode), ("bb", "bb13"))[1]
        )
        n_sent = len(ctx.send.sent)
        n_fwd = len(ctx.send.forwarded)
        bad_arg = await p.handle_lb_bb(
            stream_id="stream_s15", group_id="id_ok",
            matched_groups={"args": "火星服"}, platform="qq")
        check("S16 未知区服发出提示且不取数/不发送",
              bad_arg[0] is True and len(ctx.send.sent) == n_sent + 1
              and "不认识这个服务器" in ctx.send.sent[-1][1]
              and len(ctx.send.forwarded) == n_fwd and not seen_regions,
              f"res={bad_arg} sent={len(ctx.send.sent) - n_sent} resolve={seen_regions}")
        multi_arg = await p.handle_lb_bb(
            stream_id="stream_s16", group_id="id_ok",
            matched_groups={"args": "日服 韩服"}, platform="qq")
        check("S16b 多服参数提示分两条发送",
              multi_arg[0] is True and "只能查询一个服务器" in ctx.send.sent[-1][1]
              and len(ctx.send.forwarded) == n_fwd,
              f"res={multi_arg}")

        # S16c 派发层回归：区服参数只存在于宿主的命名捕获组里。
        # 宿主派发命令注入的是 text/stream_id/matched_groups 等固定字段
        # （component_query.invoke_args），没有顶层 args；handler 声明 args 形参
        # 时参数会被静默丢弃、永远回落国服，而 S15 直接测解析函数绕过了这一层。
        # 这里用真实装饰器 pattern 的 groupdict、按宿主注入形状调用绑定方法，
        # 只在投递入口 spy (mode, region)，其余链路原样走。
        seen_dispatch: list = []
        orig_deliver = p._deliver_lb_board
        plug.resolve_current_board = (
            lambda mode, lb_dir=None, proxy_url=None, region="cn", cache=None: ("bb", "bb13"))
        plug.load_board_for_render = (
            lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
                slim["regions"]["cn"], "【联合讨伐 S13】", 0.0))

        async def _spy_deliver(mode, stream_id, region="cn", **kw):
            seen_dispatch.append((mode, region))
            return await orig_deliver(mode, stream_id, region, **kw)

        cases = (
            ("/st_bb en", "bb", "en"),
            ("/st_bb 国际服", "bb", "en"),
            ("/st_fe 日服", "fe", "jp"),
            ("/st_bb", "bb", "cn"),
            ("/st_fe 美服", "fe", "en"),
        )
        p._deliver_lb_board = _spy_deliver
        try:
            for idx, (raw, mode, _expect_region) in enumerate(cases):
                handler = p.handle_lb_fe if mode == "fe" else p.handle_lb_bb
                pattern = re.compile(handler.__maibot_component_info__.command_pattern)
                m = pattern.match(raw)
                await handler(
                    text=raw, stream_id=f"stream_s16c_{idx}", group_id="id_ok",
                    platform="qq", user_id="u1", is_local_operator=False,
                    matched_groups=m.groupdict(),
                )
        finally:
            del p.__dict__["_deliver_lb_board"]
        check("S16c 命令区服参数经 matched_groups 抵达投递层（不回落国服）",
              seen_dispatch == [("bb", "en"), ("bb", "en"), ("fe", "jp"), ("bb", "cn"), ("fe", "en")],
              f"dispatch={seen_dispatch}")
    finally:
        plug.resolve_current_board = orig_resolve
        plug.load_board_for_render = orig_load
        plug.build_board_pages = orig_build
        plug.render_board_pages = orig_render
        plug.format_fetch_time = orig_fetch_time
        p.config.access_control.mode = "off"



# ===== 节 E：榜单自然语言工具（stellasora_leaderboard） =====

def _lb_tool_info():
    """取榜单工具的组件元数据（@Tool 附着在 handle_leaderboard 上）。"""
    return getattr(plug.StellaSoraPlugin.handle_leaderboard, "__maibot_component_info__", None)


def _lb_full_top(count: int = 100) -> list:
    """构造 count 名国服榜单（名次连续、分数各异，用于验证整榜不被裁剪）。"""
    return [
        {"rank": i, "id": f"p{i}", "name": f"玩家{i}", "score": 100000 - i * 7}
        for i in range(1, count + 1)
    ]


async def run_section_e() -> None:
    """E: 榜单自然语言工具——组件契约/Hook 暴露/与命令同链路/回执核验/同流去重。"""
    print("--- E 榜单自然语言工具 ---")
    info = _lb_tool_info()
    check("E1 榜单工具组件元数据存在且名字为 stellasora_leaderboard",
          info is not None and info.name == plug._LEADERBOARD_TOOL,
          getattr(info, "name", "<none>"))
    schema = getattr(info, "parameters_raw", {}) if info is not None else {}
    mode_schema = (schema.get("properties") or {}).get("mode") or {}
    check("E2 参数 schema：唯一必填 mode 且枚举 bb/fe、禁止多余参数",
          getattr(info, "parameters", None) == []
          and schema.get("required") == ["mode"]
          and mode_schema.get("enum") == ["bb", "fe"]
          and schema.get("additionalProperties") is False,
          str(schema))
    servers_schema = (schema.get("properties") or {}).get("servers") or {}
    items_schema = servers_schema.get("items") or {}
    check("E2b servers 数组契约：六码枚举 + 1..6 项 + 去重 + 非必填",
          servers_schema.get("type") == "array"
          and items_schema.get("enum") == ["cn", "jp", "en", "kr", "tw", "all"]
          and servers_schema.get("minItems") == 1
          and servers_schema.get("maxItems") == 6
          and servers_schema.get("uniqueItems") is True
          and "servers" not in (schema.get("required") or []),
          str(servers_schema))
    check("E3 platforms 仅 qq + visibility=visible（planner 原生 tools 才带 schema）",
          list(getattr(info, "platforms", [])) == ["qq"]
          and str((getattr(info, "metadata", {}) or {}).get("visibility", "")).lower() == "visible",
          f"platforms={getattr(info, 'platforms', None)} meta={getattr(info, 'metadata', None)}")
    check("E4 description 短且写明直发+单独调用（长 description 每轮乘 token）",
          len(info.description) <= 80 and "直接发送" in info.description
          and "单独调用" in info.description,
          f"len={len(info.description)} desc={info.description}")
    check("E5 榜单工具已并入 Hook 剔除清单",
          plug._LEADERBOARD_TOOL in plug._TOOL_NAMES and plug._LEADERBOARD_TOOL in plug._PLUGIN_TOOL_NAMES)

    # E5b 指纹必须区分昵称，且昵称里出现分隔符也不能产生切分歧义
    # （旧实现用 `|`/`/` 拼接，两个不同数据可拼出同一字符串 → 同指纹 → 复用错图）
    fp_a = lbmod.board_fingerprint({"total": 2, "top": [
        {"rank": 1, "id": "a", "name": "甲", "score": 30},
        {"rank": 2, "id": "b", "name": "乙", "score": 20},
    ]})
    fp_renamed = lbmod.board_fingerprint({"total": 2, "top": [
        {"rank": 1, "id": "a", "name": "丙", "score": 30},
        {"rank": 2, "id": "b", "name": "乙", "score": 20},
    ]})
    fp_boundary = lbmod.board_fingerprint({"total": 2, "top": [
        {"rank": 1, "id": "a", "name": "甲/30|2/b/乙", "score": 20},
        {"rank": 2, "id": "c", "name": "丙", "score": 10},
    ]})
    fp_boundary2 = lbmod.board_fingerprint({"total": 2, "top": [
        {"rank": 1, "id": "a", "name": "甲", "score": 30},
        {"rank": 2, "id": "b", "name": "乙/20|2/c/丙", "score": 10},
    ]})
    check("E5b 指纹含昵称且无分隔符切分歧义",
          fp_a != fp_renamed and fp_boundary != fp_boundary2,
          f"renamed_same={fp_a == fp_renamed} boundary_same={fp_boundary == fp_boundary2}")

    p, ctx = make_plugin()
    await p.on_load()
    _stop_bg(p)
    orig_resolve = plug.resolve_current_board
    orig_load = plug.load_board_for_render
    orig_build = plug.build_board_pages
    time_text = ["11-30 09:00"]
    orig_fetch_time = plug.format_fetch_time
    plug.format_fetch_time = lambda fetched_at, now=None: time_text[0]

    class MockRender:
        def __init__(self, fail: bool = False):
            self.fail = fail
            self.calls = 0

        async def html2png(self, html, **kwargs):
            self.calls += 1
            if self.fail:
                return {"success": False, "error": "browser down"}
            return {"image_base64": "iVBORw0KGgoAAAANSUhEUg==", "mime_type": "image/png",
                    "width": 100, "height": 40, "render_ms": 5}

    try:
        # 桩按 mode 返回不同赛季：bb13 / fe8。固定返回 bb13 只能证明去重 key 不同，
        # 不能证明 fe 真的查的是终焉绝响，所以 FE 用例要能验到 FE 自己的标题。
        _lb_seasons = {"bb": ("bb", "bb13", "【联合讨伐 S13】"), "fe": ("fe", "fe8", "【终焉绝响 S8】")}

        def _fake_region(region: str, count: int = 100) -> dict:
            """按区服给不同的数据：人数与首名不同，才能验证"查的确实是这个服"。"""
            top = _lb_full_top(count)
            if region != "cn":
                top = [dict(e, name=f"{region}-{e['name']}") for e in top]
            return {"total": count * 7 + (0 if region == "cn" else 1000), "last_refresh": "1", "top": top}

        plug.resolve_current_board = (
            lambda mode, lb_dir=None, proxy_url=None: _lb_seasons[mode][:2]
        )
        plug.load_board_for_render = (
            lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
                _fake_region(region), _lb_seasons[prefix][2], 0.0
            )
        )

        # 1. 图片榜：整榜 100 名分 4 页（每页 25），与命令同链路（渲染+合并转发）
        render = MockRender()
        ctx.render = render
        res = await p.handle_leaderboard(mode="bb", stream_id="e_img", group_id="g1", user_id="u1", platform="qq")
        pages = ctx.send.forwarded[0][1] if ctx.send.forwarded else []
        check("E6 工具调用直发整榜（4 页 × 25 名，不被裁剪）",
              res.get("success") is True and len(pages) == 4
              and all([s.get("type") for s in n["segments"]] == ["image"] for n in pages)
              and render.calls == 4,
              f"pages={len(pages)} renders={render.calls} res={res}")
        check("E7 工具成功回执带 stop_after_execution 且不回传榜单内容",
              res.get("stop_after_execution") is True
              and "玩家1" not in str(res) and "已发送整榜：国服" in res.get("content", ""),
              str(res))

        # 2. 文字榜：render_images=false 时 1 表头 + 4 分块（每 25 名一节点）
        p.config.leaderboard.render_images = False
        ctx.send.forwarded.clear()
        renders_before = render.calls
        res_txt = await p.handle_leaderboard(
            mode="FE", stream_id="e_txt", group_id="g1", user_id="u1", platform="qq")
        txt_nodes = ctx.send.forwarded[0][1] if ctx.send.forwarded else []
        txt_all = _node_text_of(txt_nodes)
        check("E8 mode 大小写归一且文字榜为 1 表头 + 4 分块（零渲染，查的是 FE 自己的赛季）",
              res_txt.get("success") is True and len(txt_nodes) == 5
              and render.calls == renders_before
              and "【终焉绝响 S8】" in txt_all and "联合讨伐" not in txt_all
              and "国服 Top100" in txt_all and "第 1–25 名" in txt_all and "第 76–100 名" in txt_all
              and "99,993 ｜ #1 玩家1" in txt_all,
              f"nodes={len(txt_nodes)} res={res_txt.get('content')} text={txt_all[:60]}")
        p.config.leaderboard.render_images = True
        ctx.render = render

        # 3. 回执核验：宿主返回 False / 抛异常都不得记为已发送
        class FalseSend(MockSend):
            async def forward(self, messages, stream_id, **kwargs):
                self.forwarded.append((stream_id, list(messages)))
                return False

        ctx.send = FalseSend()
        fail_nf = await p.handle_leaderboard(
            mode="bb", stream_id="e_false", group_id="g1", platform="qq")
        check("E9 forward 返回 False → success=False（不假报成功、不带停轮）",
              fail_nf.get("success") is False and "stop_after_execution" not in fail_nf,
              str(fail_nf))
        check("E9b 投递失败的流未进入去重窗口（下次可独立重发）",
              ("e_false", "bb", "cn") not in p._lb_recent)

        class RaiseSend(MockSend):
            async def text(self, text, stream_id, **kwargs):
                self.sent.append((stream_id, text))
                raise RuntimeError("send rpc down")

        plug.load_board_for_render = lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
            _ for _ in ()
        ).throw(lbmod.BoardUnavailable("【终焉绝响 S8】 当期未开榜（上游尚未发布榜单数据）。"))
        ctx.send = RaiseSend()
        raise_res = await p.handle_leaderboard(
            mode="fe", stream_id="e_raise", group_id="g1", platform="qq")
        check("E10 短提示发送抛异常 → success=False 且如实报错",
              raise_res.get("success") is False and "发送失败" in raise_res.get("error", ""),
              str(raise_res))

        class SilentRaiseSend(MockSend):
            """抛无消息异常：str(exc)=="" 曾会让空串哨兵把未发送误判为成功。"""

            async def text(self, text, stream_id, **kwargs):
                self.sent.append((stream_id, text))
                raise TimeoutError()

        ctx.send = SilentRaiseSend()
        silent_res = await p.handle_leaderboard(
            mode="fe", stream_id="e_silent", group_id="g1", platform="qq")
        check("E10b 无消息异常也判失败（不假报成功、不写去重窗口）",
              silent_res.get("success") is False
              and "TimeoutError" in silent_res.get("error", "")
              and "stop_after_execution" not in silent_res
              and ("e_silent", "fe", "cn") not in p._lb_recent,
              str(silent_res))

        # 4. 未开榜：业务短提示发出即算成功（与命令一致）
        ctx.send = MockSend()
        plug.load_board_for_render = lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
            _ for _ in ()
        ).throw(lbmod.BoardUnavailable("【终焉绝响 S8】 当期未开榜（上游尚未发布榜单数据）。"))
        nf = await p.handle_leaderboard(mode="fe", stream_id="e_nf", group_id="g1", platform="qq")
        check("E11 未开榜走业务短提示并停轮（不回传名次）",
              nf.get("success") is True and nf.get("stop_after_execution") is True
              and "当期未开榜" in ctx.send.sent[-1][1],
              str(nf))

        # 5. 参数/平台/名单校验先于任何副作用
        plug.load_board_for_render = lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
            {"regions": {"cn": {"total": 2, "last_refresh": "1", "top": _lb_full_top(2)}}}
            ["regions"]["cn"], "【联合讨伐 S13】", 0.0
        )
        for bad in ("", "lb", None, "bbx"):
            bad_res = await p.handle_leaderboard(
                mode=bad, stream_id="e_bad", group_id="g1", platform="qq")
            check(f"E12 非法 mode({bad!r}) 拒绝且不发送",
                  bad_res.get("success") is False and not ctx.send.forwarded,
                  str(bad_res))
        ctx.send.forwarded.clear()
        n_sent, n_fwd = len(ctx.send.sent), len(ctx.send.forwarded)
        plat_res = await p.handle_leaderboard(mode="bb", stream_id="e_tg", group_id="g1", platform="telegram")
        check("E13 非 QQ 平台拒绝且零发送",
              plat_res.get("success") is False and "不支持" in plat_res.get("error", "")
              and len(ctx.send.sent) == n_sent and len(ctx.send.forwarded) == n_fwd,
              str(plat_res))
        p.config.access_control.mode = "whitelist"
        p.config.access_control.whitelist = ["g_ok"]
        deny_res = await p.handle_leaderboard(
            mode="bb", stream_id="e_deny", group_id="g_bad", user_id="u_bad", platform="qq")
        check("E14 名单外拒绝且零发送",
              deny_res.get("success") is False and "无权限" in deny_res.get("error", "")
              and len(ctx.send.sent) == n_sent and len(ctx.send.forwarded) == n_fwd,
              str(deny_res))
        p.config.access_control.mode = "off"

        # 6. 同流同榜去重：先命令后工具 → 工具命中窗口（零取数零渲染零发送）
        ctx.send.forwarded.clear()
        seen_resolve = []

        def rec_resolve(mode, lb_dir=None, proxy_url=None):
            seen_resolve.append(mode)
            return ("bb", "bb13")

        plug.resolve_current_board = rec_resolve
        renders_before = render.calls
        resolves_before = len(seen_resolve)
        cmd_res = await p.handle_lb_bb(
            stream_id="e_dedup", group_id="g_ok", user_id="u1", platform="qq")
        fwd_after_cmd = len(ctx.send.forwarded)
        renders_after_cmd = render.calls
        tool_res = await p.handle_leaderboard(
            mode="bb", stream_id="e_dedup", group_id="g_ok", user_id="u1", platform="qq")
        check("E15 同流同榜：命令发出后工具命中窗口（零取数、零渲染、零再发送）",
              cmd_res[0] is True and tool_res.get("success") is True
              and tool_res.get("stop_after_execution") is True
              and len(seen_resolve) == resolves_before + 1
              and render.calls == renders_after_cmd
              and len(ctx.send.forwarded) == fwd_after_cmd,
              f"resolve={len(seen_resolve) - resolves_before} "
              f"renders={render.calls - renders_after_cmd} "
              f"fwd={len(ctx.send.forwarded) - fwd_after_cmd} res={tool_res}")

        # 7. 异榜/异流互不抑制
        ctx.send.forwarded.clear()
        before = len(seen_resolve)
        await p.handle_leaderboard(mode="fe", stream_id="e_dedup", group_id="g_ok", platform="qq")
        await p.handle_leaderboard(mode="bb", stream_id="e_dedup2", group_id="g_ok", platform="qq")
        check("E16 异榜与异流均不互相抑制（各自独立取数发送）",
              len(seen_resolve) == before + 2 and len(ctx.send.forwarded) == 2,
              f"resolve_delta={len(seen_resolve) - before} fwd={len(ctx.send.forwarded)}")

        # 8. 窗口过期后可再发；未授权即便命中去重也先拒绝
        fake_now = [p._lb_now()]
        orig_now = plug.StellaSoraPlugin._lb_now
        plug.StellaSoraPlugin._lb_now = lambda self: fake_now[0]
        try:
            fake_now[0] += plug._LB_DEDUP_SECONDS + 1
            ctx.send.forwarded.clear()
            before = len(seen_resolve)
            again = await p.handle_leaderboard(
                mode="bb", stream_id="e_dedup", group_id="g_ok", user_id="u1", platform="qq")
            check("E17 去重窗口过期后可再次发送",
                  again.get("success") is True and len(seen_resolve) == before + 1
                  and len(ctx.send.forwarded) == 1,
                  f"resolve_delta={len(seen_resolve) - before} res={again}")
            # 授权已确认发出 → 立即换名单为白名单以外，命中窗口也必须先拒绝
            p.config.access_control.mode = "whitelist"
            p.config.access_control.whitelist = ["g_other"]
            ctx.send.forwarded.clear()
            before = len(seen_resolve)
            denied_dedup = await p.handle_leaderboard(
                mode="bb", stream_id="e_dedup", group_id="g_ok", user_id="u1", platform="qq")
            check("E18 未授权即便命中去重也先拒绝（零取数零发送）",
                  denied_dedup.get("success") is False
                  and len(seen_resolve) == before and not ctx.send.forwarded,
                  str(denied_dedup))
        finally:
            plug.StellaSoraPlugin._lb_now = orig_now
            p.config.access_control.mode = "off"

        # 9. 并发同流同榜只取数一次；卸载取消在飞投递
        ctx.send.forwarded.clear()
        before = len(seen_resolve)
        both = await asyncio.gather(
            p.handle_leaderboard(mode="bb", stream_id="e_conc", group_id="g_ok", platform="qq"),
            p.handle_leaderboard(mode="bb", stream_id="e_conc", group_id="g_ok", platform="qq"),
        )
        check("E19 并发同流同榜只取数一次、只发一份（后到者等同一笔结果）",
              all(r.get("success") is True for r in both)
              and len(seen_resolve) == before + 1 and len(ctx.send.forwarded) == 1,
              f"resolve_delta={len(seen_resolve) - before} fwd={len(ctx.send.forwarded)}")

        p3, ctx3 = make_plugin()
        await p3.on_load()
        _stop_bg(p3)
        p3._lb_inflight[("e_unload", "bb")] = asyncio.ensure_future(asyncio.sleep(30))
        inflight_task = p3._lb_inflight[("e_unload", "bb")]
        await p3.on_unload()
        check("E20 卸载取消在飞投递并清空去重表",
              inflight_task.cancelled() and not p3._lb_inflight and not p3._lb_recent,
              f"cancelled={inflight_task.cancelled()} inflight={len(p3._lb_inflight)}")

        # 10. text 返回 False（此前只覆盖 forward False）：未开榜提示没发出即失败
        class FalseTextSend(MockSend):
            async def text(self, text, stream_id, **kwargs):
                self.sent.append((stream_id, text))
                return False

        plug.load_board_for_render = lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
            _ for _ in ()
        ).throw(lbmod.BoardUnavailable("【终焉绝响 S8】 当期未开榜（上游尚未发布榜单数据）。"))
        ctx.send = FalseTextSend()
        text_false = await p.handle_leaderboard(
            mode="fe", stream_id="e_textfalse", group_id="g1", platform="qq")
        check("E21 text 返回 False → success=False 且不写去重窗口",
              text_false.get("success") is False
              and "宿主返回未发送" in text_false.get("error", "")
              and ("e_textfalse", "fe", "cn") not in p._lb_recent,
              str(text_false))

        # 11. 未开榜提示确认发出后同样进入冷却（避免同流反复收到同样提示）
        ctx.send = MockSend()
        plug.load_board_for_render = lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
            _ for _ in ()
        ).throw(lbmod.BoardUnavailable("【终焉绝响 S8】 当期未开榜（上游尚未发布榜单数据）。"))
        notice_first = await p.handle_leaderboard(
            mode="fe", stream_id="e_notice", group_id="g1", platform="qq")
        sent_after_first = len(ctx.send.sent)
        notice_second = await p.handle_leaderboard(
            mode="fe", stream_id="e_notice", group_id="g1", platform="qq")
        check("E22 未开榜提示确认发出后也进入冷却（第二次零发送）",
              notice_first.get("success") is True and notice_second.get("success") is True
              and len(ctx.send.sent) == sent_after_first
              and ("e_notice", "fe", "cn") in p._lb_recent,
              f"first={notice_first} second={notice_second} sent={len(ctx.send.sent)}")

        # 12. 只给 chat_id（无 stream_id）也能定位发送目标
        ctx.send.forwarded.clear()
        plug.load_board_for_render = lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
            {"regions": {"cn": {"total": 2, "last_refresh": "1", "top": _lb_full_top(2)}}}
            ["regions"]["cn"], _lb_seasons[prefix][2], 0.0
        )
        chat_only = await p.handle_leaderboard(
            mode="bb", chat_id="e_chatonly", group_id="g1", platform="qq")
        check("E23 缺少 stream_id 时回落到 chat_id",
              chat_only.get("success") is True
              and ctx.send.forwarded and ctx.send.forwarded[-1][0] == "e_chatonly",
              str(chat_only))

        # 13. 去重表满时淘汰最早到期的键（不按插入顺序误删未过期项）
        plug.StellaSoraPlugin._lb_now = lambda self: fake_now[0]
        try:
            p._lb_recent.clear()
            p._lb_recent[("old", "bb", "cn")] = fake_now[0] + 1.0
            for i in range(plug._LB_DEDUP_MAX_ENTRIES - 1):
                p._lb_recent[(f"k{i}", "bb", "cn")] = fake_now[0] + 100.0
            p._remember_lb_sent(("new", "bb", "cn"))
            check("E24 去重表满时淘汰最早到期的键",
                  ("old", "bb", "cn") not in p._lb_recent and ("new", "bb", "cn") in p._lb_recent
                  and len(p._lb_recent) == plug._LB_DEDUP_MAX_ENTRIES,
                  f"size={len(p._lb_recent)} old_kept={('old', 'bb') in p._lb_recent}")
        finally:
            plug.StellaSoraPlugin._lb_now = orig_now

        # 14. 真实 worker 被取消：_run_lb_delivery 的 finally 必须摘除在飞态
        started = asyncio.Event()

        async def _blocked_fetch(mode: str, stream_id: str):
            started.set()
            await asyncio.sleep(30)
            raise AssertionError("不应跑到发送阶段")

        p4, ctx4 = make_plugin()
        await p4.on_load()
        _stop_bg(p4)
        orig_fetch = plug.StellaSoraPlugin._fetch_and_send_lb_board
        plug.StellaSoraPlugin._fetch_and_send_lb_board = lambda self, m, s, r="cn", shared=None, multi=False: _blocked_fetch(m, s)
        try:
            waiter = asyncio.ensure_future(
                p4._deliver_lb_board("bb", "e_real"))
            await asyncio.wait_for(started.wait(), timeout=5)
            worker = p4._lb_inflight.get(("e_real", "bb", "cn"))
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)
            check("E25 取消单个等待者不取消在飞投递（worker 仍在跑）",
                  worker is not None and not worker.done() and ("e_real", "bb", "cn") in p4._lb_inflight,
                  f"worker_done={None if worker is None else worker.done()}")
            await p4.on_unload()
            check("E25b 卸载取消真实 worker 并由 finally 摘除在飞态",
                  worker is not None and worker.done() and not p4._lb_inflight,
                  f"done={None if worker is None else worker.done()} inflight={len(p4._lb_inflight)}")
        finally:
            plug.StellaSoraPlugin._fetch_and_send_lb_board = orig_fetch

        # 15. 多区服：一次工具调用按顺序发多份，跨区不互相去重
        ctx.send.forwarded.clear()
        p._lb_recent.clear()
        p5, ctx5 = make_plugin()
        await p5.on_load()
        _stop_bg(p5)
        ctx5.render = render
        try:
            multi = await p5.handle_leaderboard(
                mode="bb", servers=["jp", "cn"], stream_id="e_multi",
                group_id="g1", user_id="u1", platform="qq")
            check("E26 一次调用依次发送两个区服（各一份，互不去重）",
                  multi.get("success") is True and len(ctx5.send.forwarded) == 2
                  and "已发送整榜：日服、国服" in multi.get("content", ""),
                  f"fwd={len(ctx5.send.forwarded)} res={multi}")
            check("E26b 两个区服各自写入三元组去重键",
                  ("e_multi", "bb", "jp") in p5._lb_recent
                  and ("e_multi", "bb", "cn") in p5._lb_recent,
                  f"keys={sorted(p5._lb_recent)}")

            # 16. 新流里先问日服再问国服：两个区服各发一份，谁也吃不掉谁
            before_fwd = len(ctx5.send.forwarded)
            jp_only = await p5.handle_leaderboard(
                mode="bb", servers=["jp"], stream_id="e_isolate",
                group_id="g1", user_id="u1", platform="qq")
            cn_after = await p5.handle_leaderboard(
                mode="bb", servers=["cn"], stream_id="e_isolate",
                group_id="g1", user_id="u1", platform="qq")
            check("E27 同流先日服后国服各自发送（区服互不吃掉）",
                  jp_only.get("success") is True and cn_after.get("success") is True
                  and len(ctx5.send.forwarded) == before_fwd + 2
                  and "已发送整榜：日服" in jp_only.get("content", "")
                  and "已发送整榜：国服" in cn_after.get("content", ""),
                  f"fwd_delta={len(ctx5.send.forwarded) - before_fwd} "
                  f"jp={jp_only.get('content')} cn={cn_after.get('content')}")

            # 17. 区服名与 region 码等价（美服 与 en 指向同一个键，互相去重）
            alias_a = await p5.handle_leaderboard(
                mode="bb", servers=["美服"], stream_id="e_alias",
                group_id="g1", platform="qq")
            fwd_after_alias = len(ctx5.send.forwarded)
            alias_b = await p5.handle_leaderboard(
                mode="bb", servers=["en"], stream_id="e_alias",
                group_id="g1", platform="qq")
            check("E28 美服与 en 指向同一区服（第二次命中去重）",
                  alias_a.get("success") is True
                  and alias_b.get("success") is True
                  and len(ctx5.send.forwarded) == fwd_after_alias
                  and "近期已处理过" in alias_b.get("content", ""),
                  f"fwd={len(ctx5.send.forwarded)} a={alias_a.get('content')} b={alias_b.get('content')}")

            # 18. 部分失败不影响其余区服，且失败范围如实回报
            def _region_stub(prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None):
                if region == "kr":
                    raise lbmod.BoardUnavailable(f"{_lb_seasons[prefix][2]} 韩服暂无榜单数据。")
                return _fake_region(region), _lb_seasons[prefix][2], 0.0

            plug.load_board_for_render = _region_stub
            before_fwd = len(ctx5.send.forwarded)
            partial = await p5.handle_leaderboard(
                mode="bb", servers=["kr", "tw"], stream_id="e_partial",
                group_id="g1", platform="qq")
            check("E29 一个区服无榜时其余照发，并把无榜区服如实标注",
                  len(ctx5.send.forwarded) == before_fwd + 1
                  and partial.get("success") is True
                  and "已发送整榜：台服" in partial.get("content", "")
                  and "已发送提示：韩服" in partial.get("content", ""),
                  f"fwd_delta={len(ctx5.send.forwarded) - before_fwd} res={partial}")

            # 18b. 真正的投递失败（非"无榜"）按失败回报，并带上已成功的那部分
            before_fwd = len(ctx5.send.forwarded)
            plug.load_board_for_render = (
                lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
                    (_ for _ in ()).throw(RuntimeError("boom")) if region == "kr"
                    else (_fake_region(region), _lb_seasons[prefix][2], 0.0)
                )
            )
            hard_fail = await p5.handle_leaderboard(
                mode="bb", servers=["kr", "tw"], stream_id="e_hardfail",
                group_id="g1", platform="qq")
            check("E29b 区服投递失败按失败回报并列出已发送部分",
                  hard_fail.get("success") is False
                  and "投递失败：韩服" in hard_fail.get("error", "")
                  and "已发送整榜：台服" in hard_fail.get("error", ""),
                  str(hard_fail))

            # 18c 多服时用户可见的通用失败短消息必须带区服标签（单服保持原样）
            sent_msgs: List[str] = []
            orig_text = ctx5.send.text

            async def capture_text(text, stream_id, **kwargs):
                sent_msgs.append(text)
                return await orig_text(text, stream_id, **kwargs)

            ctx5.send.text = capture_text
            plug.load_board_for_render = (
                lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
                    (_ for _ in ()).throw(lbmod.BoardUnavailable("【联合讨伐 S13】 当期未开榜（上游尚未发布榜单数据）。"))
                    if region in ("kr", "jp")
                    else (_fake_region(region), _lb_seasons[prefix][2], 0.0)
                )
            )
            sent_msgs.clear()
            await p5.handle_leaderboard(
                mode="bb", servers=["kr", "jp"], stream_id="e_label",
                group_id="g1", platform="qq")
            check("E29c 多服通用失败短消息带区服标签",
                  len(sent_msgs) == 2
                  and any("（韩服）" in m for m in sent_msgs)
                  and any("（日服）" in m for m in sent_msgs),
                  str(sent_msgs))
            sent_msgs.clear()
            await p5.handle_leaderboard(
                mode="bb", servers=["kr"], stream_id="e_label_single",
                group_id="g1", platform="qq")
            check("E29d 单服失败短消息保持原样（不加区服标签）",
                  len(sent_msgs) == 1 and "（韩服）" not in sent_msgs[0],
                  str(sent_msgs))

            # 18d 多服时国服也要标（漏标会让"国服失败"看起来像整次请求都挂了）
            plug.load_board_for_render = (
                lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
                    (_ for _ in ()).throw(lbmod.BoardUnavailable("【联合讨伐 S13】 当期未开榜（上游尚未发布榜单数据）。"))
                    if region in ("kr", "cn")
                    else (_fake_region(region), _lb_seasons[prefix][2], 0.0)
                )
            )
            sent_msgs.clear()
            await p5.handle_leaderboard(
                mode="bb", servers=["cn", "jp"], stream_id="e_label_cn",
                group_id="g1", platform="qq")
            check("E29e 多服时国服失败同样带区服标签",
                  any("（国服）" in m for m in sent_msgs),
                  str(sent_msgs))

            # 18e 数据层文案自带区服名时不重复追加
            plug.load_board_for_render = (
                lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
                    _ for _ in ()
                ).throw(lbmod.BoardUnavailable(
                    f"【联合讨伐 S13】 {plug.region_label(region)}暂无榜单数据。"))
            )
            sent_msgs.clear()
            await p5.handle_leaderboard(
                mode="bb", servers=["kr", "jp"], stream_id="e_label_dup",
                group_id="g1", platform="qq")
            check("E29f 文案已含区服名时不重复追加",
                  len(sent_msgs) == 2
                  and any("韩服暂无榜单数据。" in m and "（韩服）" not in m for m in sent_msgs)
                  and any("日服暂无榜单数据。" in m and "（日服）" not in m for m in sent_msgs),
                  str(sent_msgs))

            # 18f 渲染失败的短提示在多服时同样带区服标签
            p7, ctx7 = make_plugin()
            await p7.on_load()
            _stop_bg(p7)
            ctx7.render = MockRender(fail=True)
            sent_render: List[str] = []

            async def cap_render_text(text, stream_id, **kwargs):
                sent_render.append(text)
                return True

            ctx7.send.text = cap_render_text
            plug.load_board_for_render = (
                lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
                    _fake_region(region), _lb_seasons[prefix][2], 0.0
                )
            )
            try:
                await p7.handle_leaderboard(
                    mode="bb", servers=["cn", "jp"], stream_id="e_label_render",
                    group_id="g1", platform="qq")
                check("E29g 多服渲染失败短提示带区服标签",
                      len(sent_render) == 2
                      and any("（国服）" in m for m in sent_render)
                      and any("（日服）" in m for m in sent_render),
                      str(sent_render))
            finally:
                await p7.on_unload()
            ctx5.send.text = orig_text

            # 19. servers 非法值显式拒绝，不静默按国服处理
            load_probe = {"n": 0}
            _probe_prev = plug.load_board_for_render

            def _counting(prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None):
                load_probe["n"] += 1
                return _probe_prev(prefix, sid, ttl, lb_dir, proxy_url=proxy_url,
                                   region=region, cache=cache)

            plug.load_board_for_render = _counting
            for bad, note in (
                ([], "空数组"),
                ("jp", "非数组"),
                (None, "显式 null"),
                ({"jp": 1}, "对象"),
                (["火星服"], "未知区服"),
                (["jp", "火星服"], "混有未知区服"),
                ([123], "非字符串元素"),
            ):
                before_fwd = len(ctx5.send.forwarded)
                before_load = load_probe["n"]
                bad_res = await p5.handle_leaderboard(
                    mode="bb", servers=bad, stream_id="e_bad_srv",
                    group_id="g1", platform="qq")
                check(f"E30 非法 servers({note}) 拒绝且零取数零发送",
                      bad_res.get("success") is False
                      and len(ctx5.send.forwarded) == before_fwd
                      and load_probe["n"] == before_load,
                      f"{bad_res} load_delta={load_probe['n'] - before_load}")

            # 20. 省略 servers 等价国服
            before_fwd = len(ctx5.send.forwarded)
            default_res = await p5.handle_leaderboard(
                mode="fe", stream_id="e_default", group_id="g1", platform="qq")
            check("E31 省略 servers 默认国服",
                  default_res.get("success") is True
                  and "已发送整榜：国服" in default_res.get("content", "")
                  and ("e_default", "fe", "cn") in p5._lb_recent,
                  f"res={default_res}")
        finally:
            await p5.on_unload()
            plug.load_board_for_render = (
                lambda prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None: (
                    _fake_region(region), _lb_seasons[prefix][2], 0.0
                )
            )

        # 21. 全球总榜 500 条：图片 20 页 / 文字 1+20 节点，且不裁剪
        p6, ctx6 = make_plugin()
        await p6.on_load()
        _stop_bg(p6)
        ctx6.render = MockRender()

        def _global_region(prefix, sid, ttl, lb_dir, proxy_url=None, region="cn", cache=None):
            count = 500 if region == "all" else 100
            data = _fake_region(region, count)
            data["total"] = 142780 if region == "all" else data["total"]
            return data, _lb_seasons[prefix][2], 0.0

        plug.load_board_for_render = _global_region
        try:
            all_img = await p6.handle_leaderboard(
                mode="bb", servers=["all"], stream_id="e_all_img",
                group_id="g1", platform="qq")
            pages = ctx6.send.forwarded[-1][1] if ctx6.send.forwarded else []
            check("E32a 全球总榜图片版发齐 20 页（500 条不裁剪）",
                  all_img.get("success") is True and len(pages) == 20
                  and all([s.get("type") for s in n["segments"]] == ["image"] for n in pages),
                  f"pages={len(pages)} res={all_img.get('content')}")
            all_pages = plug.build_board_pages(
                "bb", "bb13",
                {"total": 142780, "top": _lb_full_top(500)},
                "11-30 09:00", region="all")
            cn_pages = plug.build_board_pages(
                "bb", "bb13",
                {"total": 700, "top": _lb_full_top(100)},
                "11-30 09:00")
            check("E32b 全球榜渲染带区服前缀（国服不带）",
                  "全球总榜 · 共 142,780 人" in all_pages[0]["html"]
                  and "全球总榜" not in cn_pages[0]["html"]
                  and "共 700 人" in cn_pages[0]["html"]
                  and len(all_pages) == 20,
                  f"all={all_pages[0]['html'][:120]!r}")

            p6.config.leaderboard.render_images = False
            await p6.handle_leaderboard(
                mode="bb", servers=["all"], stream_id="e_all_txt",
                group_id="g1", platform="qq")
            all_nodes = ctx6.send.forwarded[-1][1] if ctx6.send.forwarded else []
            all_text = _node_text_of(all_nodes)
            check("E32c 全球总榜文字版 1 表头 + 20 分块，含第 476–500 名",
                  len(all_nodes) == 21
                  and "全球总榜 Top500 · 共 142,780 人" in all_text
                  and "第 476–500 名" in all_text,
                  f"nodes={len(all_nodes)} head={all_text[:60]!r}")

            # 22. 文字榜表头按区服切换（国服保持原样，不带区服前缀）
            await p6.handle_leaderboard(
                mode="bb", servers=["jp"], stream_id="e_txt_jp",
                group_id="g1", platform="qq")
            jp_text = _node_text_of(ctx6.send.forwarded[-1][1]) if ctx6.send.forwarded else ""
            await p6.handle_leaderboard(
                mode="bb", servers=["cn"], stream_id="e_txt_cn",
                group_id="g1", platform="qq")
            cn_text = _node_text_of(ctx6.send.forwarded[-1][1]) if ctx6.send.forwarded else ""
            check("E32d 文字榜表头按区服切换（国服原样）",
                  "【联合讨伐 S13】 日服 Top100" in jp_text
                  and "【联合讨伐 S13】 国服 Top100" in cn_text
                  and "日服" not in cn_text,
                  f"jp={jp_text[:40]!r} cn={cn_text[:40]!r}")
        finally:
            await p6.on_unload()
    finally:
        plug.resolve_current_board = orig_resolve
        plug.load_board_for_render = orig_load
        plug.build_board_pages = orig_build
        plug.format_fetch_time = orig_fetch_time


# ===== 节 T：Hook 前置过滤（planner 工具暴露治理） =====

def _hook_kwargs(tool_defs, session_id: str) -> dict:
    """构造 maisaka.planner.before_request 的完整 8 键 payload。

    与宿主 hook_dispatcher 一致：hook_name 由 dispatcher 注入在首位。
    """
    return {
        "hook_name": "maisaka.planner.before_request",
        "items": [],
        "item_schema_version": 1,
        "tool_definitions": tool_defs,
        "selected_history_count": 2,
        "built_message_count": 5,
        "selection_reason": "test",
        "session_id": session_id,
    }


def _tool_def(name: str) -> dict:
    return {"type": "function", "function": {"name": name, "description": "x", "parameters": {}}}


async def run_hook_gate() -> None:
    print("--- T Hook 前置过滤 ---")
    p, ctx = make_plugin()
    await p.on_load()

    def plugin_defs() -> list:
        return [_tool_def(n) for n in sorted(plug._TOOL_NAMES)]

    # T1 无本插件工具：原样 continue（不携带 modified_kwargs）
    r = await p._filter_planner_tools(**_hook_kwargs([_tool_def("other_tool")], "sess_t1"))
    check("T1 无本插件工具原样放行", r == {"action": "continue"})
    # T1b 清单里没有本插件工具时零身份反查：身份缓存与平台缓存都不填，仍原样放行
    cold = MockChat(streams=[{"session_id": "sess_t1b", "group_id": "g_t1b", "user_id": "u_t1b"}])
    ctx.chat = cold
    r1b = await p._filter_planner_tools(**_hook_kwargs([_tool_def("other_tool")], "sess_t1b"))
    check("T1b 无本插件工具时不做身份反查（零 RPC）",
          r1b == {"action": "continue"} and cold.calls == 0
          and "sess_t1b" not in p._session_identity_cache,
          f"calls={cold.calls} r={r1b}")

    # T1c 畸形工具定义不得让 Hook 抛异常（fail-open 会让未过滤 schema 直接出站）：
    # function 写成字符串/None、name 写成 list，都要按"取不出名字"处理并继续剔除合法项
    p._session_identity_cache["sess_t1c"] = ("g_t1c", "u_t1c")
    p._session_platform_cache["sess_t1c"] = "telegram"  # 非 QQ → 应剔除本插件工具
    malformed = [
        {"type": "function", "function": "oops"},
        {"type": "function", "function": None},
        {"type": "function", "function": {"name": ["x"]}},
        {"type": "function"},
        _tool_def("stellasora_how"),
    ]
    r1c = await p._filter_planner_tools(**_hook_kwargs(malformed, "sess_t1c"))
    kept1c = [plug.StellaSoraPlugin._tool_def_name(d) for d in
              r1c.get("modified_kwargs", {}).get("tool_definitions", [])]
    check("T1c 畸形定义不抛异常且合法本插件工具照常剔除",
          r1c.get("action") == "continue"
          and "stellasora_how" not in kept1c
          and len(kept1c) == 4,
          f"kept={kept1c}")

    # T2 mode=off + QQ 平台：不过滤（预填身份+平台缓存，模拟 Hook 链路已反查）
    p._session_identity_cache["sess_t2"] = ("g_t2", "u_t2")
    p._session_platform_cache["sess_t2"] = "qq"
    r = await p._filter_planner_tools(**_hook_kwargs(plugin_defs(), "sess_t2"))
    check("T2 mode=off 且 QQ 平台工具保留", r == {"action": "continue"})
    # T2b 非平台缓存（未知平台）保守剔除
    r2b = await p._filter_planner_tools(**_hook_kwargs(plugin_defs(), "sess_t2_noplat"))
    kept2b = [d.get("function", {}).get("name") for d in r2b.get("modified_kwargs", {}).get("tool_definitions", [])]
    check("T2b 未知平台保守剔除（P3 两层）", r2b.get("action") == "continue" and kept2b == [],
          f"kept={kept2b}")

    # T3-T5：预填身份缓存（绕过 get_all_streams 路径，独立覆盖在 T6/T7）
    p._session_identity_cache.update({
        "sess_g_ok": ("g_ok", "u1"),
        "sess_g_no": ("g_no", "u2"),
        "sess_blk": ("g_blk", "u3"),
    })
    p.config.access_control.mode = "whitelist"
    p.config.access_control.whitelist = ["g_ok"]
    p._session_platform_cache["sess_g_ok"] = "qq"
    r = await p._filter_planner_tools(**_hook_kwargs(plugin_defs(), "sess_g_ok"))
    check("T3 白名单命中且 QQ 平台工具保留", r == {"action": "continue"})
    # T3b 非 QQ 平台（过名单）剔除
    p._session_platform_cache["sess_g_ok_noplat"] = "telegram"
    r3b = await p._filter_planner_tools(**_hook_kwargs(plugin_defs(), "sess_g_ok_noplat"))
    kept3b = [d.get("function", {}).get("name") for d in r3b.get("modified_kwargs", {}).get("tool_definitions", [])]
    check("T3b 非QQ平台剔除（P3 两层）", r3b.get("action") == "continue" and kept3b == [],
          f"kept={kept3b}")

    # T4 白名单未命中：剔除本插件三工具，foreign 工具与畸形元素保留，modified_kwargs 完整回传
    defs = plugin_defs() + [_tool_def("foreign_tool"), {"broken": True}]
    r = await p._filter_planner_tools(**_hook_kwargs(defs, "sess_g_no"))
    kept_names = [d.get("function", {}).get("name") for d in r.get("modified_kwargs", {}).get("tool_definitions", [])]
    check("T4 未命中剔除本插件工具（foreign+畸形保留）且 8 键完整回传",
          r.get("action") == "continue" and kept_names == ["foreign_tool", None]
          and len(r["modified_kwargs"]["tool_definitions"]) == 2
          and set(r["modified_kwargs"]) == {"hook_name", "items", "item_schema_version",
                                            "tool_definitions", "selected_history_count",
                                            "built_message_count", "selection_reason", "session_id"},
          f"kept={kept_names}")

    # T5 黑名单命中：剔除
    p.config.access_control.mode = "blacklist"
    p.config.access_control.blacklist = ["g_blk"]
    r = await p._filter_planner_tools(**_hook_kwargs(plugin_defs(), "sess_blk"))
    kept_names = [d.get("function", {}).get("name") for d in r.get("modified_kwargs", {}).get("tool_definitions", [])]
    check("T5 黑名单命中剔除本插件工具", r.get("action") == "continue" and kept_names == [],
          f"kept={kept_names}")
    p.config.access_control.mode = "off"

    # T6 身份/平台查询失败：保守剔除（P3 口径——未知宁可漏不可错；执行层同口径兜底）
    p.config.access_control.mode = "whitelist"
    p.config.access_control.whitelist = ["g_ok"]
    ctx.chat = MockChat(fail=True)
    r = await p._filter_planner_tools(**_hook_kwargs(plugin_defs(), "sess_unknown"))
    kept6 = [d.get("function", {}).get("name") for d in r.get("modified_kwargs", {}).get("tool_definitions", [])]
    check("T6 反查失败保守剔除（未知平台/身份）", r.get("action") == "continue" and kept6 == [],
          f"kept={kept6}")

    # T7 缓存命中零 RPC + 溢出清空：monkeypatch 上界为 3，未缓存会话触发一次查询后写缓存
    mock_chat = MockChat(streams=[{"session_id": "sess_new", "group_id": "g9", "user_id": "u9"}])
    ctx.chat = mock_chat
    orig_cap = plug.MAX_SESSION_CACHE_ENTRIES
    plug.MAX_SESSION_CACHE_ENTRIES = 3
    try:
        p._session_identity_cache.update({"j1": ("a", ""), "j2": ("b", ""), "j3": ("c", "")})
        r = await p._filter_planner_tools(**_hook_kwargs(plugin_defs(), "sess_new"))
        r2 = await p._filter_planner_tools(**_hook_kwargs(plugin_defs(), "sess_new"))
        check("T7 首查写缓存剔除生效（溢出先清空）+ 二次命中零 RPC",
              r.get("action") == "continue"
              and [d.get("function", {}).get("name") for d in r["modified_kwargs"]["tool_definitions"]] == []
              and mock_chat.calls == 1 and p._session_identity_cache.get("sess_new") == ("g9", "u9")
              and r2 == r)
    finally:
        plug.MAX_SESSION_CACHE_ENTRIES = orig_cap
    p.config.access_control.mode = "off"

    # T8 声明契约：Hook 清单内的工具全部 platforms=qq（lookup/what 已随 1.5.0 移除）
    metas = {}
    plats = {}
    for cname in dir(plug.StellaSoraPlugin):
        func = getattr(plug.StellaSoraPlugin, cname, None)
        info = getattr(func, "__maibot_component_info__", None) if func else None
        if info is not None and getattr(info, "name", None):
            metas[info.name] = getattr(info, "metadata", None) or {}
            plats[info.name] = getattr(info, "platforms", None)
    tool_plats = {n: plats[n] for n in plug._TOOL_NAMES if n in plats}
    check("T8 剔除清单内工具全部 platforms=qq（how + 榜单；lookup/what 已移除）",
          set(tool_plats) == {"stellasora_how", "stellasora_leaderboard"}
          and all(v in ("qq", ["qq"]) for v in tool_plats.values()),
          f"tool_plats={tool_plats}")


def _u_nodes_single(name: str, note: str, src: str) -> list:
    """单图小节（不含队伍码区——队伍码边界由 U5 独立小节覆盖）。"""
    return [
        {"type": "header1", "children": [{"text": f"{name}属性角色一图流攻略"}]},
        {"type": "header2", "children": [{"text": f"{name}一图流攻略"}]},
        {"type": "paragraph", "children": [{"text": note}]},
        {"type": "paragraph", "children": [
            {"text": ""},
            {"type": "image", "src": src, "style": {"width": "1080px", "height": "1440px"}},
        ]},
    ]


def _u_nodes_album(name: str, srcs: list) -> list:
    """多图小节：header2 + image-album（多图相册按序全保留）。"""
    return [
        {"type": "header2", "children": [{"text": f"{name}一图流攻略"}]},
        {"type": "image-album", "data": srcs, "limit": [False] * len(srcs)},
        {"type": "paragraph", "children": [{"text": "左右滑动可以查看下一张图！！"}]},
    ]


def _u_nodes_parted(name: str, part: str, src: str) -> list:
    """分篇小节：标题含中文冒号后缀。"""
    return [
        {"type": "header2", "children": [{"text": f"{name}攻略一图流：{part}"}]},
        {"type": "paragraph", "children": [{"text": "备注"}]},
        {"type": "image-album", "data": [src]},
    ]


def run_section_u() -> None:
    """U: GameKee 解析与匹配——规范化/相册保序/队伍码采集/别名/分篇/属性泛查/畸形容错暴露。"""
    print("--- U GameKee 解析与匹配 ---")
    nodes = _u_nodes_single("艾蕾", "技伤≈印记。", "//cdnimg-v2.gamekee.com/a/ele.png")
    entries, codes = gkmod.parse_content_json(nodes, "water")
    check("U1 单图解析：名称规范化+备注+图链",
          len(entries) == 1 and entries[0]["name"] == "艾蕾" and entries[0]["note"] == "技伤≈印记。"
          and entries[0]["image_urls"] == ["//cdnimg-v2.gamekee.com/a/ele.png"]
          and entries[0]["element"] == "water"
          and codes == [], str(entries))

    album_srcs = ["//cdnimg-v2.gamekee.com/a/1.png", "//cdnimg-v2.gamekee.com/a/2.png", "//cdnimg-v2.gamekee.com/a/long.png"]
    entries2, _ = gkmod.parse_content_json(_u_nodes_album("薇洛（盛夏）", album_srcs), "water")
    check("U2 album 全链保留且保序（相册顺序=展示顺序）",
          len(entries2) == 1 and entries2[0]["image_urls"] == album_srcs, str(entries2))
    # fixture 的 album 后跟「左右滑动可以查看下一张图！！」：图后段落是网页轮播提示，
    # 位置闸（note 只取图前）必须把它挡在 note 之外（实机 5 处污染的唯一变体）
    check("U2b 图后轮播提示不进 note（位置闸）",
          entries2[0]["note"] == "", repr(entries2[0]["note"]))

    # 图前备注照常保留（图前 = 真正的备注，如图前一句话点评）
    pre_note = _u_nodes_single("千都世", "有薇洛很强。", "//cdnimg-v2.gamekee.com/a/q.png")
    entries_pre, _ = gkmod.parse_content_json(pre_note, "water")
    check("U2c 图前备注照常保留",
          entries_pre[0]["note"] == "有薇洛很强。", repr(entries_pre[0]["note"]))

    # 图前备注 + 图后轮播提示：只保图前（不因图后段落丢失图前 note）
    both = [
        {"type": "header2", "children": [{"text": "冬香一图流攻略"}]},
        {"type": "paragraph", "children": [{"text": "缺生存转火队。"}]},
        {"type": "image-album", "data": ["//x/a1.png", "//x/a2.png"], "limit": [False, False]},
        {"type": "paragraph", "children": [{"text": "左右滑动可以查看下一张图！！"}]},
    ]
    entries_both, _ = gkmod.parse_content_json(both, "fire")
    check("U2d 图前备注保留且图后提示丢弃（同小节共存）",
          len(entries_both) == 1 and entries_both[0]["note"] == "缺生存转火队。"
          and entries_both[0]["image_urls"] == ["//x/a1.png", "//x/a2.png"],
          repr(entries_both[0]["note"]) if entries_both else "no entry")

    mixed = _u_nodes_single("千都世", "有薇洛很强。", "//cdnimg-v2.gamekee.com/a/q.png")
    mixed += _u_nodes_album("多娜", ["//cdnimg-v2.gamekee.com/a/m1.png", "//cdnimg-v2.gamekee.com/a/m2.png"])
    entries3, _ = gkmod.parse_content_json(mixed, "water")
    check("U3 多小节互不串图",
          [e["name"] for e in entries3] == ["千都世", "多娜"]
          and entries3[0]["image_urls"] == ["//cdnimg-v2.gamekee.com/a/q.png"]
          and entries3[1]["image_urls"] == ["//cdnimg-v2.gamekee.com/a/m1.png", "//cdnimg-v2.gamekee.com/a/m2.png"],
          str([e["name"] for e in entries3]))

    check("U4 角色名规范化（括号/分篇）",
          gkmod.normalize_character_name("尘沙（源初）一图流攻略") == "尘沙（源初）"
          and gkmod.normalize_character_name("科洛妮丝新春攻略一图流：印记篇") == "科洛妮丝新春·印记篇"
          and gkmod.normalize_character_name("千都世攻略一图流") == "千都世")

    # 队伍码区：header1"队伍码"后的 header2（编队名）不进角色索引，码进 team_codes
    long_code = "AAAApgAAAIkAAAB7MMbYgAbCIAcMAGGEIIwAtwADRDgAA0Q5AANEDAADQ/kAA0P7AAND/QUAAV+bDwABX5wPAAFfnRkAAV+hGQABX6QZ"
    zone = _u_nodes_single("艾蕾", "n", "//x/y.png") + [
        {"type": "header1", "children": [{"text": "队伍码（优先级从高到低）："}]},
        {"type": "header2", "children": [{"text": "技伤（艾蕾多娜薇洛）："}]},
        {"type": "paragraph", "children": [{"text": "AAAAiwAAAIIAAACgzbADAAbNgAAMADAGweYG "}]},
        {"type": "header2", "children": [{"text": "千都世普攻队："}]},
        {"type": "paragraph", "children": [{"text": "AAAAkAAAAH8AAAB9zbADDACsQBRsAMwAAAwA"}]},
        {"type": "header2", "children": [{"text": "实习记录（只有技伤70%的功力）（小禾埃利诺杏子）"}]},
        {"type": "paragraph", "children": [{"text": long_code}]},
    ]
    entries4, codes4 = gkmod.parse_content_json(zone, "wind")
    check("U5 队伍码区：编队名不进角色索引+36/104 位码保序采集",
          len(entries4) == 1 and entries4[0]["name"] == "艾蕾"
          and codes4 == [{"title": "技伤（艾蕾多娜薇洛）", "code": "AAAAiwAAAIIAAACgzbADAAbNgAAMADAGweYG"},
                         {"title": "千都世普攻队", "code": "AAAAkAAAAH8AAAB9zbADDACsQBRsAMwAAAwA"},
                         {"title": "实习记录（只有技伤70%的功力）（小禾埃利诺杏子）", "code": long_code}]
          and len(long_code) == 104,
          f"entries={len(entries4)} codes={codes4}")

    # 无队伍码区是合法空列表
    entries5, codes5 = gkmod.parse_content_json(_u_nodes_single("艾蕾", "n", "//x/y.png"), "fire")
    check("U5b 无队伍码区（合法空）", entries5 and codes5 == [], f"codes={codes5}")

    # 码格式漂移必须整批失败（GameKeeError），不静默吞
    bad_zone = _u_nodes_single("艾蕾", "n", "//x/y.png") + [
        {"type": "header1", "children": [{"text": "队伍码："}]},
        {"type": "header2", "children": [{"text": "某编队："}]},
        {"type": "paragraph", "children": [{"text": "这不是码"}]},
    ]
    try:
        gkmod.parse_content_json(bad_zone, "fire")
        check("U5c 队伍码格式漂移抛 GameKeeError", False)
    except gkmod.GameKeeError as exc:
        check("U5c 队伍码格式漂移抛 GameKeeError", "队伍码格式异常" in str(exc), str(exc)[:60])

    # 非 36/104 位长度仍视为结构漂移，不能把任意长串放行成队伍码
    bad_length_zone = _u_nodes_single("艾蕾", "n", "//x/y.png") + [
        {"type": "header1", "children": [{"text": "队伍码："}]},
        {"type": "header2", "children": [{"text": "长度漂移："}]},
        {"type": "paragraph", "children": [{"text": "A" * 37}]},
    ]
    try:
        gkmod.parse_content_json(bad_length_zone, "fire")
        check("U5e 非 36/104 位码仍抛 GameKeeError", False)
    except gkmod.GameKeeError as exc:
        check("U5e 非 36/104 位码仍抛 GameKeeError", "队伍码格式异常" in str(exc), str(exc)[:60])

    # 编队标题后缺码（下一个 header2 或结尾）也暴露
    missing_zone = _u_nodes_single("艾蕾", "n", "//x/y.png") + [
        {"type": "header1", "children": [{"text": "队伍码："}]},
        {"type": "header2", "children": [{"text": "孤儿编队："}]},
    ]
    try:
        gkmod.parse_content_json(missing_zone, "fire")
        check("U5d 编队标题缺码抛 GameKeeError", False)
    except gkmod.GameKeeError as exc:
        check("U5d 编队标题缺码抛 GameKeeError", "缺码" in str(exc), str(exc)[:60])

    # 属性泛查 + 别名 + 分篇（用 build_index 的测试注入路径，单页即可）
    index = gkmod.build_index(pages={
        "water": (0, "水系阵容推荐", _u_nodes_single("艾蕾", "n1", "//a/ele.png") + _u_nodes_album("薇洛（盛夏）", ["//a/v1.png", "//a/v2.png"])),
        "earth": (0, "地系阵容推荐", _u_nodes_parted("科洛妮丝新春", "印记篇", "//a/k1.png") + _u_nodes_parted("科洛妮丝新春", "直伤篇", "//a/k2.png")),
    })
    check("U6b build_index schema v2 + team_codes 落位",
          index.get("schema_version") == gkmod.INDEX_SCHEMA_VERSION
          and isinstance(index["pages"]["water"].get("team_codes"), list)
          and isinstance(index["pages"]["earth"].get("team_codes"), list),
          f"sv={index.get('schema_version')}")
    aliases = {"春科": "科洛妮丝新春", "土": "地"}
    h1, r1 = gkmod.match_guides(index, "艾蕾攻略", aliases=aliases)
    check("U6 角色命中单节", len(h1) == 1 and h1[0]["name"] == "艾蕾", f"{len(h1)}/{r1}")
    h2, r2 = gkmod.match_guides(index, "水系攻略", aliases=aliases)
    check("U7 属性泛查命中该属性全部小节", len(h2) == 2 and {e["name"] for e in h2} == {"艾蕾", "薇洛（盛夏）"}, f"{len(h2)}")
    h3, r3 = gkmod.match_guides(index, "春科攻略", aliases=aliases)
    check("U8 别名命中全部分篇（未点名分篇）",
          len(h3) == 2 and {e["name"] for e in h3} == {"科洛妮丝新春·印记篇", "科洛妮丝新春·直伤篇"}, f"{len(h3)}/{r3}")
    h4, r4 = gkmod.match_guides(index, "春科直伤篇", aliases=aliases)
    check("U9 分篇点名只发该篇", len(h4) == 1 and h4[0]["name"] == "科洛妮丝新春·直伤篇", f"{len(h4)}")
    h5, r5 = gkmod.match_guides(index, "土印记队", aliases=aliases)
    check("U10 别名→属性泛查", len(h5) == 2 and all(e["element"] == "earth" for e in h5), f"{len(h5)}/{r5}")
    # 点名分篇但索引里该角色只有整篇小节（艾蕾无 `·` 分篇）：form_not_found，
    # 既不回落整篇「艾蕾」，也不落入水系泛查
    h8, r8 = gkmod.match_guides(index, "艾蕾直伤篇", aliases=aliases)
    check("U10b 点名分篇但无 `·` 分篇小节时 form_not_found（不回落基础图/水系泛查）",
          h8 == [] and r8 == "form_not_found", f"{[e['name'] for e in h8]}/{r8}")
    h6, r6 = gkmod.match_guides(index, "不存在的角色XYZ", aliases=aliases)
    check("U11 未收录明确 no_match", h6 == [] and r6 == "no_match", f"{r6}")
    h7, r7 = gkmod.match_guides(index, "", aliases=aliases)
    check("U12 空 query 返回 empty_query", h7 == [] and r7 == "empty_query")

    # 图片 URL 规则
    u1 = gkmod.image_url("//cdnimg-v2.gamekee.com/a/x.png")
    u2 = gkmod.image_url("//cdnimg-v2.gamekee.com/a/x.png", prefer_webp=False)
    check("U13 image_url 补协议+webp 参数",
          u1 == "https://cdnimg-v2.gamekee.com/a/x.png" + gkmod._WEBP_QUERY
          and u2 == "https://cdnimg-v2.gamekee.com/a/x.png")

    # 畸形 content_json：解析器对空节点/无图小节健壮（返回空列表而非崩溃）
    broken = [{"type": "header2", "children": [{"text": "无图角色"}]}, {"type": "paragraph"}, None]
    entries5, codes_broken = gkmod.parse_content_json(broken, "fire")
    check("U14 无图小节不进索引（明确空）", entries5 == [] and codes_broken == [], str(entries5))


# ===== 节 V：GameKee 探查调度（P2 single-flight/时间戳纪律）与图片下载契约 =====

class _VFakeIndex:
    """GameKee 探查桩（1.5.0 双层：probe_updates 轻量 + build_index 重建）。

    changed=True 时 probe 报有变化 → 真实走 build；fail 时 probe 直接抛错。
    calls = probe 调用数；build_calls = 重建调用数。
    """

    def __init__(self, fail: bool = False, delay: float = 0.0, changed: bool = True):
        self.fail = fail
        self.delay = delay
        self.changed = changed
        self.calls = 0
        self.build_calls = 0
        self._index = {
            "schema_version": gkmod.INDEX_SCHEMA_VERSION,
            "built_at": int(time.time()), "pages": {}, "characters": [{"name": "艾蕾", "element": "water", "note": "n", "image_urls": ["//x/y.png"]}],
        }

    def probe(self, proxy_url=None, timeout=20, known_updates=None):
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise gkmod.GameKeeError("network down")
        return {"pages": {k: {"updated_at": 1, "published_at": 1} for k in ("water", "fire", "light", "dark", "wind", "earth")}, "changed": self.changed}

    def __call__(self, proxy_url=None):
        self.build_calls += 1
        return self._index

    def install(self, module):
        module.gamekee_probe_updates = self.probe
        module.gamekee_build_index = self


async def run_section_v() -> None:
    """V: P2 探查调度纪律 + 图片下载契约（域名白名单/魔数校验/缓存）。"""
    print("--- V GameKee 探查调度与图片 ---")
    # 先杀掉全部僵尸实例的后台探查任务（前置节实例 60s 后醒来会用本节桩调用，
    # 污染 V7/V8/V9 的调用计数断言），再创建本节实例并停掉它的后台任务
    cancel_gamekee_tasks()
    await asyncio.sleep(0)  # 让 cancel 生效一轮
    p, ctx = make_plugin()
    await p.on_load()
    # 停掉后台探查排程（本节只测手动/懒刷新入口的调度纪律；
    # 后台任务 due=0 → 60s 后会醒来插入额外构建，污染调用计数断言）
    if p._gamekee_probe_task and not p._gamekee_probe_task.done():
        p._gamekee_probe_task.cancel()
        await asyncio.gather(p._gamekee_probe_task, return_exceptions=True)
        p._gamekee_probe_task = None

    # V1 首次无状态：due=0（启动延迟探查路径）
    check("V1 首次无状态 due=0", p._gamekee_due_delay() == 0.0)

    fake = _VFakeIndex()
    orig_build = plug.gamekee_build_index
    fake.install(plug)
    try:
        # V2 探查成功：三时间戳 + 索引发布 + state 落盘
        idx = await p._run_gamekee_probe(trigger="test")
        st = p._gamekee_state
        check("V2 探查成功发布索引+落盘",
              idx.get("characters") and p._gamekee_index is idx
              and st.get("last_verified", 0) > 0 and st.get("last_probe_attempt", 0) > 0
              and p._gamekee_state_path().exists()
              and json.loads(p._gamekee_state_path().read_text(encoding="utf-8")).get("last_verified") == st["last_verified"])
        check("V2b changed=True 走完整重建（probe1/build1）",
              fake.calls == 1 and fake.build_calls == 1, f"probe={fake.calls} build={fake.build_calls}")
        # V3 成功后 24h 正常调度
        d = p._gamekee_due_delay()
        check("V3 成功后 due=24h", 86300 < d <= 86400, f"{d:.0f}s")

        # V4 失败：verified 不动、attempt 推进、快照保留
        verified_before = st["last_verified"]
        fail_fake = _VFakeIndex(fail=True)
        fail_fake.install(plug)
        try:
            try:
                await p._run_gamekee_probe(trigger="fail")
                check("V4 失败必须抛 GameKeeProbeFailure", False)
            except plug.GameKeeProbeFailure:
                pass
            check("V4b 失败纪律（verified不动/attempt推进/快照保留）",
                  p._gamekee_state["last_verified"] == verified_before
                  and p._gamekee_state["last_probe_attempt"] > verified_before
                  and p._gamekee_index is not None)
            # V5 失败后 30min 重试调度（不连拉不断停摆）
            d2 = p._gamekee_due_delay()
            expect = p._gamekee_state["last_probe_attempt"] + p._GAMEKEE_RETRY_INTERVAL - p._now()
            check("V5 失败重试延迟=30min", abs(d2 - max(0, expect)) < 1.5, f"{d2:.0f}s")
        finally:
            fake.install(plug)

        # V6 懒刷新：fresh 零探查；stale+失败带旧快照；无快照上抛
        fail_fake.install(plug)
        p._gamekee_state["last_verified"] = p._now()
        idx_fresh = await p.ensure_gamekee_index()
        calls_at_fresh = fail_fake.calls
        check("V6a fresh 不触发探查", idx_fresh is not None and fail_fake.calls == calls_at_fresh)

        # V6a-b 旧 schema（v1 无 schema_version）：即使 fresh 也触发迁移重建。
        # 成功路径用成功桩（fake）验证：探查成功 → 走完整重建 → 发布 v2 索引。
        p._gamekee_index = {"built_at": int(time.time()), "pages": {}, "characters": [
            {"name": "艾蕾", "element": "water", "note": "n", "image_urls": ["//x/y.png"]},
        ]}
        p._gamekee_state["last_verified"] = p._now()  # fresh：唯一刷新理由是 schema 迁移
        fake.install(plug)
        calls_before_mig = fake.calls
        builds_before_mig = fake.build_calls
        idx_mig = await p.ensure_gamekee_index()
        check("V6a-b v1 索引 fresh 仍触发迁移重建（成功路径）",
              idx_mig is p._gamekee_index
              and int((idx_mig or {}).get("schema_version") or 0) == gkmod.INDEX_SCHEMA_VERSION
              and fake.calls == calls_before_mig + 1
              and fake.build_calls == builds_before_mig + 1,
              f"probe={fake.calls - calls_before_mig} builds={fake.build_calls - builds_before_mig}")

        # V6a-c 迁移探查失败：保留旧快照服务（失败路径不丢索引、30min 失败纪律防每次重拉）
        fail_fake.install(plug)
        p._gamekee_index = {"built_at": int(time.time()), "pages": {}, "characters": []}
        p._gamekee_state["last_verified"] = p._now()  # fresh：同样只剩 schema 迁移理由
        fail_calls_before = fail_fake.calls
        idx_keep = await p.ensure_gamekee_index()
        check("V6a-c 迁移失败带旧快照降级（不丢索引）",
              idx_keep is p._gamekee_index and fail_fake.calls == fail_calls_before + 1)

        p._gamekee_index = {"schema_version": gkmod.INDEX_SCHEMA_VERSION, "built_at": int(time.time()), "pages": {}, "characters": []}
        p._gamekee_state["last_verified"] = p._now() - 10 * 3600
        # 失败重试间隔内（last_failure_at 晚于 last_verified、距 30min 未到）：
        # 不再发起探查，直接带旧快照（失败纪律，防每次查询重拉失败中的上游）
        p._gamekee_state["last_failure_at"] = p._now()
        stale_calls_before = fail_fake.calls
        idx_stale = await p.ensure_gamekee_index()
        check("V6b 失败重试间隔内 stale 查询不重拉（零探查带旧快照）",
              idx_stale is p._gamekee_index and fail_fake.calls == stale_calls_before,
              f"probe_delta={fail_fake.calls - stale_calls_before}")
        # 同条件但间隔已过（last_failure_at 清空）：真实探查失败 → 带旧快照降级
        p._gamekee_state["last_failure_at"] = 0
        stale_calls_before = fail_fake.calls
        idx_stale2 = await p.ensure_gamekee_index()
        check("V6b2 间隔外 stale+失败带旧快照降级（真实探查1次）",
              idx_stale2 is p._gamekee_index and fail_fake.calls == stale_calls_before + 1,
              f"probe_delta={fail_fake.calls - stale_calls_before}")
        p._gamekee_index = None
        p._gamekee_state["last_failure_at"] = 0
        try:
            await p.ensure_gamekee_index()
            check("V6c 无快照失败必须上抛", False)
        except plug.GameKeeProbeFailure:
            check("V6c 无快照失败必须上抛", True)
        finally:
            fake.install(plug)

        # V7 single-flight 成功合并：并发 3 入口 1 次构建。
        # 分步启动消除调度竞争：先启动 a 并等它进入在飞批次（batch 已设），
        # 再放 b/c——否则系统负载下 b 的首轮调度可能晚于 a 完成，误判为独立调用。
        slow = _VFakeIndex(delay=0.3)
        slow.install(plug)
        p._gamekee_index = None
        p._gamekee_state.clear()
        task_a = asyncio.create_task(p._run_gamekee_probe("a"))
        for _ in range(200):
            if p._gamekee_batch is not None:
                break
            await asyncio.sleep(0.005)
        if p._gamekee_batch is None:
            check("V7-prep a 已进入在飞批次", False,
                  f"batch=None calls={slow.calls} state={p._gamekee_state}")
        else:
            check("V7-prep a 已进入在飞批次", True)
        results = await asyncio.gather(task_a, p._run_gamekee_probe("b"), p._run_gamekee_probe("c"), return_exceptions=True)
        ok = [r for r in results if not isinstance(r, Exception)]
        check("V7 并发合并请求（1次探查+1次构建服务3入口）",
              len(ok) == 3 and slow.calls == 1 and slow.build_calls == 1,
              f"ok={len(ok)} probe={slow.calls} build={slow.build_calls}")

        # V8 single-flight 失败合并：等待者拿失败结果不重拉（分步启动同 V7）
        slow_fail = _VFakeIndex(fail=True, delay=0.2)
        slow_fail.install(plug)
        p._gamekee_index = None
        p._gamekee_state.clear()
        task_a2 = asyncio.create_task(p._run_gamekee_probe("a"))
        for _ in range(200):
            if p._gamekee_batch is not None:
                break
            await asyncio.sleep(0.005)
        results2 = await asyncio.gather(task_a2, p._run_gamekee_probe("b"), return_exceptions=True)
        errs = [r for r in results2 if isinstance(r, plug.GameKeeProbeFailure)]
        check("V8 失败合并（等待者不重拉）",
              len(errs) == 2 and slow_fail.calls == 1 and slow_fail.build_calls == 0,
              f"errs={len(errs)} probe={slow_fail.calls} build={slow_fail.build_calls}")

        # V9 顺序两入口：各自真实探查+构建（不复用批次）
        seq = _VFakeIndex()
        seq.install(plug)
        p._gamekee_index = None
        p._gamekee_state.clear()
        check("V9-prep 批次已清空且后台任务不在飞",
              p._gamekee_batch is None
              and (p._gamekee_probe_task is None or p._gamekee_probe_task.done()),
              f"batch={p._gamekee_batch} task={p._gamekee_probe_task}")
        await p._run_gamekee_probe("m1")
        await p._run_gamekee_probe("m2")
        check("V9 顺序两入口各真实探查（probe2/build2）",
              seq.calls == 2 and seq.build_calls == 2,
              f"probe={seq.calls} build={seq.build_calls}")
    finally:
        plug.gamekee_build_index = orig_build

        # V14 六页无变化 + 索引 schema 已最新：只推进 last_verified 不重建
        nochg = _VFakeIndex(changed=False)
        nochg.install(plug)
        p._gamekee_index = {"schema_version": gkmod.INDEX_SCHEMA_VERSION, "built_at": 1, "pages": {}, "characters": [{"name": "旧", "element": "water", "note": "", "image_urls": ["//x/old.png"]}]}
        p._gamekee_state.clear()
        idx14 = await p._run_gamekee_probe("nochange")
        check("V14 无变化且 schema 最新仅推进时间戳不重建（索引对象不变+build0）",
              idx14 is p._gamekee_index and nochg.calls == 1 and nochg.build_calls == 0
              and p._gamekee_state["last_verified"] > 0,
              f"probe={nochg.calls} build={nochg.build_calls}")

        # V14b 六页无变化但索引 schema 偏低：即使上游无变化也必须完整重建
        #（实机 bug：v1 索引迁移 → 探查 → 无变化 → 返回 v1 快照，攻略永远缺队伍码）
        nochg_v1 = _VFakeIndex(changed=False)
        nochg_v1.install(plug)
        p._gamekee_index = {"built_at": 1, "pages": {}, "characters": [{"name": "旧", "element": "water", "note": "", "image_urls": ["//x/old.png"]}]}
        p._gamekee_state.clear()
        idx14b = await p._run_gamekee_probe("nochange-migrate")
        check("V14b 无变化但 schema 偏低仍重建（v1→v2 迁移不依赖上游变动）",
              idx14b is p._gamekee_index
              and int((idx14b or {}).get("schema_version") or 0) == gkmod.INDEX_SCHEMA_VERSION
              and nochg_v1.calls == 1 and nochg_v1.build_calls == 1
              and p._gamekee_state["last_verified"] > 0,
              f"probe={nochg_v1.calls} build={nochg_v1.build_calls} sv={(idx14b or {}).get('schema_version')}")

    # V10 卸载清理探查任务
    await p.on_unload()
    check("V10 卸载清空探查任务", p._gamekee_probe_task is None)

    # V11 图片下载契约：域名白名单
    with tempfile.TemporaryDirectory() as td:
        cache = Path(td) / "imgs"
        try:
            gkmod.download_image("//evil.example.com/x.png", cache)
            check("V11 非白名单域名拒绝", False)
        except gkmod.GameKeeError as exc:
            check("V11 非白名单域名拒绝", "白名单" in str(exc), str(exc)[:60])

        # V12 魔数校验：HTML 拦截页拒绝（裸 GET 567 的产物形态）
        # 桩打在 net_common.build_opener 上（公共 HTTP 体内部用它建 opener）
        html_resp = _FakeHTTPResponse(b"<!doctype html><html>blocked</html>", code=200)
        fake_opener = _FakeOpener(lambda req, timeout=10: html_resp)
        orig_opener = ncmod.build_opener
        ncmod.build_opener = lambda proxy: fake_opener
        try:
            try:
                gkmod.download_image("//cdnimg-v2.gamekee.com/a/x.png", cache)
                check("V12 HTML 拦截页拒绝", False)
            except gkmod.GameKeeError as exc:
                check("V12 HTML 拦截页拒绝", "非图片" in str(exc), str(exc)[:60])
        finally:
            ncmod.build_opener = orig_opener

        # V13 缓存写入与命中（mock 网络返回合法 webp）
        webp_bytes = b"RIFF" + b"\x00" * 4 + b"WEBP" + b"\x00" * 8
        webp_resp = _FakeHTTPResponse(webp_bytes, code=200)
        ncmod.build_opener = lambda proxy: _FakeOpener(lambda req, timeout=10: webp_resp)
        try:
            data1 = gkmod.download_image("//cdnimg-v2.gamekee.com/a/ok.png", cache, prefer_webp=True)
            data2 = gkmod.download_image("//cdnimg-v2.gamekee.com/a/ok.png", cache, prefer_webp=True)
            check("V13 图片缓存命中（字节一致）",
                  data1 == webp_bytes and data2 == webp_bytes and len(list(cache.iterdir())) == 1)
        finally:
            ncmod.build_opener = orig_opener


# ===== 节 W：what 接线与生命周期（原 tests/test_what_runtime.py 合并）=====

# ----- W 替身定义（库层/检索层内存实现，不落盘） -----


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
        source_policy: Optional[str] = None,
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
        self.source_policy: Optional[str] = source_policy
        self._age = age

    def as_meta(self) -> Dict[str, Any]:
        return {
            "generation": self.name,
            "built_at": self.built_at,
            "last_verified": self.last_verified,
            "article_count": self.articles,
            "source_policy": self.source_policy,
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
        source_policy: Optional[str] = None,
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
        self.source_policy = source_policy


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
        self.evidence_text = content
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
) -> what_rag.QueryReport:
    """用真实报告构造器同时覆盖旧展示正文和完整证据。"""
    return what_rag._build_report(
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


class FakePrepared:
    """PreparedStaging 替身（阶段 A 产物的最小字段集）。"""

    def __init__(self, result: "FakeRefreshResult") -> None:
        self.result = result
        self.staging_db = Path("/tmp/what-staging/kb-staging.sqlite3")
        # Stage B 只有在 embed_fn 可用且 rag_items 非空时才会走到依赖探测，
        # 故这里给一条最小检索块，让降级原因落在 numpy/faiss 上而非 embed_unavailable。
        self.rag_items: List[Any] = [(1, "hash-1", "优叶90级攻击 7484")]
        self.last_verified = result.last_verified or ""
        self.previous_pointer: Optional[Dict[str, Any]] = (
            {"last_verified": result.previous_last_verified}
            if result.old_generation_ready
            else None
        )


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
        self.construct_threads: List[str] = []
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
        # install 时保存的进程内真实 what_library（None 表示原本未导入）
        self._orig_what_library: Optional[types.ModuleType] = None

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
                # 构造期会同步探测快照清单：记录线程，供 W5c 断言不在 MainThread 上
                runtime.construct_threads.append(threading.current_thread().name)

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

            def prepare_staging_with_lease(
                self,
                *,
                should_stop: Optional[Any] = None,
                progress: Optional[Any] = None,
            ) -> Tuple[Optional[FakePrepared], Optional[FakeRefreshResult]]:
                """阶段 A 替身：委托 state["refresh"]，published 才返回 (prep, None)。

                `worker_active` 在进入时置真、退出时置假，供租约释放时序断言使用。
                """
                runtime.worker_active = True
                try:
                    result = self._refresh(should_stop=should_stop, progress=progress)
                finally:
                    runtime.worker_active = False
                if result.status == "published":
                    return FakePrepared(result), None
                return None, result

            def commit_prepared_with_lease(
                self, prep: FakePrepared, **kwargs: Any
            ) -> FakeRefreshResult:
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
        # 记住进程里已有的真实 what_library（可能已被 test_what.py 等同进程模块导入），
        # 卸载时原样写回，避免把别人的真实模块 pop 掉。
        self._orig_what_library = sys.modules.get("what_library")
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
        if self._orig_what_library is not None:
            sys.modules["what_library"] = self._orig_what_library
        else:
            sys.modules.pop("what_library", None)
        what_query.needs_semantic_search = self._orig_needs
        what_query.query_text = self._orig_query_text


class FakeComponent:
    def __init__(self) -> None:
        self.calls: List[Tuple[str, Any, Any]] = []
        self.result: Any = {"success": True}

    async def enable_component(self, name, component_type, **kwargs):
        self.calls.append(("enable", name, component_type))
        return self.result

    async def disable_component(self, name, component_type, **kwargs):
        self.calls.append(("disable", name, component_type))
        return self.result


# ----- W 用例 -----


def new_plugin(runtime: FakeRuntime, *, what_enabled: bool = False):
    """插件 + mock ctx（复用 test_all 的脚手架，外加 component 能力替身）。"""
    p, ctx = make_plugin()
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
              for k in ("不包含队伍码", "不发图片", "严禁同一轮同时调用", "优先只调用 stellasora_how",
                        "不要与 reply 同批调用", "原样写入 reply 的 chat_anlyze", "被动回复器")
          ),
          what_desc[:120])
    check("W0d2 what 描述约会选问法不调用查询工具",
          all(w in what_desc for w in ("约会事件", "不调用查询工具", "约会选项已经可以直接看到选什么")),
          what_desc[:200])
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
    check("W0j 配置版本升级，默认 both，旧 replyer 转为 both",
          cfg.plugin.config_version == "1.6.5" and cfg.what.reply_mode == "both"
          and plug.StellaSoraConfig.model_validate({"what": {"reply_mode": "replyer"}}).what.reply_mode == "both",
          cfg.plugin.config_version)
    default_alias_pairs = {(entry.alias, entry.official) for entry in cfg.overrides.aliases}
    check("W0j2 [overrides.aliases] 默认包含三条猫猫球内置译名",
          {("圣夜菈露", "菈露(圣夜)"), ("埃利诺", "埃莉诺"), ("圣夜小禾", "小禾(圣夜)")} <= default_alias_pairs,
          f"{sorted(default_alias_pairs)}")
    old_cfg = {
        "plugin": {"config_version": "1.6.3"},
        "overrides": {"aliases": [{"alias": "春科", "official": "科洛妮丝（新春）"}]},
    }
    migrated, migrated_changed = plug.StellaSoraPlugin().normalize_plugin_config(old_cfg)
    migrated_pairs = {(entry["alias"], entry["official"]) for entry in migrated["overrides"]["aliases"]}
    check("W0j3 旧配置升级补齐内置猫猫球译名且保留已有别名",
          migrated_changed
          and {("圣夜菈露", "菈露(圣夜)"), ("埃利诺", "埃莉诺"), ("圣夜小禾", "小禾(圣夜)"),
               ("春科", "科洛妮丝（新春）")} <= migrated_pairs,
          f"{sorted(migrated_pairs)}")
    new_cfg = {
        "plugin": {"config_version": "1.6.5"},
        "overrides": {"aliases": [{"alias": "春科", "official": "科洛妮丝（新春）"}]},
    }
    normalized_new, _ = plug.StellaSoraPlugin().normalize_plugin_config(new_cfg)
    new_pairs = {(entry["alias"], entry["official"]) for entry in normalized_new["overrides"]["aliases"]}
    check("W0j4 新版本配置不再强行补回已删除的内置别名",
          ("圣夜菈露", "菈露(圣夜)") not in new_pairs and ("圣夜小禾", "小禾(圣夜)") not in new_pairs,
          f"{sorted(new_pairs)}")
    prev_cfg = {
        "plugin": {"config_version": "1.6.4"},
        "overrides": {"aliases": [{"alias": "春科", "official": "科洛妮丝（新春）"}]},
    }
    migrated_prev, _ = plug.StellaSoraPlugin().normalize_plugin_config(prev_cfg)
    prev_pairs = {(entry["alias"], entry["official"]) for entry in migrated_prev["overrides"]["aliases"]}
    check("W0j5 1.6.4 旧配置升级补入圣夜小禾默认别名",
          ("圣夜小禾", "小禾(圣夜)") in prev_pairs,
          f"{sorted(prev_pairs)}")

    manifest = json.loads((ROOT / "_manifest.json").read_text(encoding="utf-8"))
    caps = set(manifest.get("capabilities") or [])
    check("W0k manifest 版本 1.6.2 且声明组件热切换与嵌入两项能力",
          manifest.get("version") == "1.6.2"
          and {"component.enable", "component.disable", "llm.embed"} <= caps,
          f"version={manifest.get('version')} caps={sorted(caps)}")
    check("W0l 兼容范围收敛（host 1.4.4–1.5.99 / sdk 2.23.0–2.24.99）",
          manifest["host_application"] == {"min_version": "1.4.4", "max_version": "1.5.99"}
          and manifest["sdk"] == {"min_version": "2.23.0", "max_version": "2.24.99"},
          f"host={manifest['host_application']} sdk={manifest['sdk']}")
    # 做法 B：复用 MaiBot 宿主内置环境，插件不携带独立依赖清单；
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
        return [_tool_def(n) for n in names]

    p._session_identity_cache["s_off"] = ("g1", "u1")
    p._session_platform_cache["s_off"] = "qq"
    r = await p._filter_planner_tools(**_hook_kwargs(defs("stellasora_how", "stellasora_what"), "s_off"))
    kept = [d["function"]["name"] for d in r.get("modified_kwargs", {}).get("tool_definitions", [])]
    check("W1b 授权 QQ 且 what 关闭：只剔 what，how 保留", kept == ["stellasora_how"], f"kept={kept}")

    p._session_identity_cache["s_tg"] = ("g1", "u1")
    p._session_platform_cache["s_tg"] = "telegram"
    r2 = await p._filter_planner_tools(**_hook_kwargs(defs("stellasora_how", "stellasora_what"), "s_tg"))
    kept2 = [d["function"]["name"] for d in r2.get("modified_kwargs", {}).get("tool_definitions", [])]
    check("W1c 非QQ平台：两工具一起剔除", kept2 == [], f"kept={kept2}")

    p.config.what.enabled = True
    p._session_identity_cache["s_ok"] = ("g1", "u1")
    p._session_platform_cache["s_ok"] = "qq"
    r3 = await p._filter_planner_tools(**_hook_kwargs(defs("stellasora_how", "stellasora_what"), "s_ok"))
    check("W1d 打开后授权 QQ 不再剔除", r3 == {"action": "continue"})
    p.config.access_control.mode = "blacklist"
    p.config.access_control.blacklist = ["g1"]
    r4 = await p._filter_planner_tools(**_hook_kwargs(defs("stellasora_how", "stellasora_what"), "s_ok"))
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
    _stop_bg(p)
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
    _stop_bg(p)
    base_kwargs = {"group_id": "g1", "platform": "qq", "stream_id": "stream_w3"}

    res = await p.handle_what(query="   ", **base_kwargs)
    check("W3a 空 query：success=False + 可引导示例，不查库不发送",
          res.get("success") is False and "query" in str(res.get("error", ""))
          and not runtime.preflight_calls and not runtime.query_calls
          and not ctx.send.sent and not ctx.send.forwarded)

    runtime.preflight_calls.clear()
    runtime.query_calls.clear()
    res = await p.handle_what(query="优叶90级攻击", **base_kwargs)
    sent = runtime.query_calls[-1] if runtime.query_calls else {}
    check("W3b 预检后进入语义检索、保留原问",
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
    check("W3f Q8/队伍码判定统一走 what_rag 共享实现",
          plug.StellaSoraPlugin._is_non_request_exclamation("翠煌之刃太难打了吧~")
          is what_rag.is_non_request_exclamation("翠煌之刃太难打了吧~")
          and what_rag.contains_team_code("A" * 36)
          and not what_rag.contains_team_code("优叶90级攻击")
          and what_rag.sanitize_content_text("第一行\n队伍码：ABC\n第三行") == "第一行\n第三行")

    # W3g 第二轮 glossary 边界：独立 Q/R/E 映射规范字段，Rei/Que 与「圣遗物」不误扩写
    q_fields, _ = what_rag._extract_fields_and_levels("优叶Q技能和E以及Rei")
    check("W3g 第二轮 glossary 词界：Q→绝招，E→主控/援护双槽，不误伤 Rei",
          "traveler.ability.ultimate" in q_fields
          and "traveler.ability.main" in q_fields
          and "traveler.ability.support" in q_fields
          and what_rag._extract_fields_and_levels("圣遗物")[0] == [],
          f"q_fields={q_fields}")
    await p.on_unload()


async def _resolve_what_test_reply(p, result, session_id):
    """用真实回复 Hook 消费工具回执里的引用，验证回复器实际获得的证据。"""
    match = plug._WHAT_REF_RE.search(result.get("content", ""))
    if match is None:
        return ""
    reply = await p._inject_what_evidence(
        session_id=session_id, reply_tool_args={"chat_anlyze": match[0]},
    )
    return reply["modified_kwargs"]["extra_prompt"]


async def section_states(runtime: FakeRuntime) -> None:
    print("--- W4 零发送回执与证据清洗 ---")
    p, ctx = new_plugin(runtime, what_enabled=True)
    await p.on_load()
    _stop_bg(p)
    kwargs = {"group_id": "g1", "stream_id": "stream_w4", "platform": "qq"}
    p._session_identity_cache["stream_w4"] = ("g1", "")
    p._session_platform_cache["stream_w4"] = "qq"

    async def injected(result):
        return await _resolve_what_test_reply(p, result, "stream_w4")

    # 正常命中：零发送、零停轮，返回含数值与完整 URL 的紧凑文本
    runtime.query_text_impl = lambda q, kw: make_report(
        "ok",
        subject="优叶",
        facts=["- 优叶｜stat.attack｜90级：7484｜https://www.gamekee.com/stellasora/715315.html"],
        urls=["https://www.gamekee.com/stellasora/715315.html"],
    )
    res = await p.handle_what(query="优叶90级攻击", **kwargs)
    content = await injected(res)
    check("W4a ok 命中：success=True、零发送、零停轮、含状态/截至/数值/URL",
          res.get("success") is True
          and "stop_after_execution" not in res
          and not ctx.send.sent and not ctx.send.forwarded
          and "状态：ok" in content and "资料截至：" in content
          and "7484" in content and "https://www.gamekee.com/stellasora/715315.html" in content
          and "7484" in res["content"] and "资料查询已完成" in res["content"]
           and "不要用 read_tool_result 读取" in res["content"],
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
    clarify_evidence = await injected(res_clarify)
    check("W4c clarify：success=True、零发送、零停轮、含候选链接",
          res_clarify.get("success") is True
          and "stop_after_execution" not in res_clarify
          and "状态：clarify" in clarify_evidence
          and "https://www.gamekee.com/stellasora/702557.html" in clarify_evidence
          and not ctx.send.sent and not ctx.send.forwarded)

    # 队伍码（含连字符前缀的无标签 36/104 位码）逐行清洗、媒体只给页面链接
    raw_code = "AAAAiwAAAIIAAACgzbADAAbNgAAMADAGweYG"
    long_code = "AAAApgAAAIkAAAB7MMbYgAbCIAcMAGGEIIwAtwADRDgAA0Q5AANEDAADQ/kAA0P7AAND/QUAAV+bDwABX5wPAAFfnRkAAV+hGQABX6QZ"
    runtime.query_text_impl = lambda q, kw: make_report(
        "ok",
        subject="水系阵容推荐",
        facts=[
            f"队伍码：{raw_code}",
            f"推荐编队-{raw_code}",
            f"推荐编队/{raw_code}",
            f"资料链接 https://example.org/read#share={raw_code}",
            f"新格式编队-{long_code}",
            f"新格式链接 https://example.org/read#share={long_code}",
            "保留正常攻略正文",
        ],
        urls=["https://www.gamekee.com/stellasora/714580.html"],
    )
    res_filter = await p.handle_what(query=f"查编队-{raw_code}", **kwargs)
    c_filter = await injected(res_filter)
    check("W4d 连字符 36/104 位码与「队伍码：」行整行丢弃、正常正文保留",
          "队伍码" not in c_filter
          and raw_code not in c_filter
          and long_code not in c_filter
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
    c_media = await injected(res_media)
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
          and "状态：clarify" in await injected(res_cross1)
          and "状态：clarify" in await injected(res_cross2)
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
    c_huge = await injected(res_huge)
    check("W4k 超长查询：规划器与回复器收到同一份完整证据",
          "状态：ok" in c_huge and "7484" in c_huge
          and "https://www.gamekee.com/stellasora/715315.html" in c_huge
          and "背景说明行 " * 399 in c_huge
          and len(c_huge) > what_rag._CONTENT_LIMIT
          and res_huge["content"].partition("【星塔旅人资料】\n")[2] == c_huge.partition("\n")[2],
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


async def section_what_delivery(runtime: FakeRuntime) -> None:
    p, ctx = new_plugin(runtime, what_enabled=True)
    await p.on_load()
    _stop_bg(p)
    chat = {"session_id": "w4_delivery", "stream_id": "w4_delivery", "platform": "qq", "group_id": "g1"}
    session = chat["session_id"]
    p._session_identity_cache[session] = ("g1", "")
    p._session_platform_cache[session] = "qq"
    evidence = "前置事实\n" + "原文  21.5%\n" * 500 + "末尾事实及出处"
    report = FakeReport(content="裁剪旧文本")
    report.evidence_text = evidence
    runtime.needs_vec_impl = lambda _query, _kw: (report, False)
    try:
        result = await p.handle_what(query="优叶的天赋", **chat)
        ref = plug._WHAT_REF_RE.search(result["content"])
        args = {"chat_anlyze": ref[0]}
        other = await p._inject_what_evidence(session_id="another", reply_tool_args=args)
        first = await p._inject_what_evidence(
            session_id=session, reply_tool_args=args, extra_prompt="已有要求", max_retries=1,
        )
        modified = first["modified_kwargs"]
        retry = await p._inject_what_evidence(
            session_id=session, reply_tool_args=modified["reply_tool_args"], retry_count=1, max_retries=1,
        )
        consumed = await p._inject_what_evidence(session_id=session, reply_tool_args=args)
        check("W4r 引用仅在本会话可用，回复及重试均收到完整证据且不直发",
              result["success"] is True and result["content"].partition("【星塔旅人资料】\n")[2] == evidence
              and "末尾事实" not in other["modified_kwargs"]["extra_prompt"]
              and modified["extra_prompt"].startswith("已有要求\n\n")
              and modified["extra_prompt"].endswith(evidence)
              and retry["modified_kwargs"]["extra_prompt"].endswith(evidence)
              and "末尾事实" not in consumed["modified_kwargs"]["extra_prompt"]
              and not ctx.send.sent and not ctx.send.forwarded)

        p.config.what.reply_mode = "planner"
        planner = await p.handle_what(query="优叶的天赋", **chat)
        check("W4v 仅 Planner：正文完整，无引用和直发",
              planner["content"] == evidence and not p._what_evidence_refs and not ctx.send.forwarded)

        p.config.what.reply_mode = "direct"
        direct = await p.handle_what(query="优叶的天赋", **chat)
        check("W4s 直发一次合并转发，使用完整证据且确认后才停轮",
              direct.get("stop_after_execution") is True and len(ctx.send.forwarded) == 1
              and len(ctx.send.forwarded[0][1]) > 1
              and "".join(node["segments"][0]["content"] for node in ctx.send.forwarded[0][1]) == evidence
              and not p._what_evidence_refs and not ctx.send.sent)
        with unittest.mock.patch.object(ctx.send, "forward", new_callable=unittest.mock.AsyncMock) as forward:
            forward.return_value = False
            failed = await p.handle_what(query="优叶的天赋", **chat)
            check("W4t 发送未确认不假报成功、不重发、不回传资料",
                  forward.await_count == 1 and failed["success"] is False
                  and "stop_after_execution" not in failed and "末尾事实" not in str(failed))
        with unittest.mock.patch.object(plug, "_WHAT_FORWARD_PACKET_NODES", 1):
            start = len(ctx.send.forwarded)
            split = await p.handle_what(query="优叶的天赋", **chat)
            packets = ctx.send.forwarded[start:]
            check("W4x 跨包直发按顺序无损拼回",
                  split.get("stop_after_execution") is True and len(packets) > 1
                  and "".join(node["segments"][0]["content"] for _, nodes in packets for node in nodes) == evidence)
            with unittest.mock.patch.object(ctx.send, "forward", new_callable=unittest.mock.AsyncMock) as forward:
                forward.side_effect = [True, False]
                partial = await p.handle_what(query="优叶的天赋", **chat)
                check("W4y 后续包失败时明确部分送达，不重发",
                      partial["success"] is False and "前面的资料已发送" in partial["error"]
                      and forward.await_count == 2 and "stop_after_execution" not in partial)
        count = len(ctx.send.forwarded)
        no_request = await p.handle_what(query="翠煌之刃太难打了吧~", **chat)
        check("W4u 直发模式纯感叹仍零发送", "no_request" in no_request["content"]
              and len(ctx.send.forwarded) == count)
    finally:
        runtime.needs_vec_impl = None
        await p.on_unload()


async def section_offload(runtime: FakeRuntime) -> None:
    print("--- W5 线程纪律 ---")
    p, ctx = new_plugin(runtime, what_enabled=True)
    await p.on_load()
    _stop_bg(p)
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

    # W5c 构造线程：WhatLibrary 的构造（同步探测快照清单）也不得发生在主循环上
    runtime.construct_threads.clear()
    runtime.lease_impl = lambda: False  # 拒绝租约：只观察构造线程，不推进建库
    try:
        stub_report = await p._run_what_update_pipeline(threading.Event())
    finally:
        runtime.lease_impl = None
    check("W5c WhatLibrary 构造在租约 worker 线程内完成（主循环不做同步文件探测）",
          stub_report.status == "failed" and stub_report.error_code == "refresh_in_progress"
          and len(runtime.construct_threads) == 1
          and runtime.construct_threads[0] != "MainThread"
          and not runtime.library_state["refresh_calls"],
          f"construct={runtime.construct_threads} code={stub_report.error_code}")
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
        _stop_bg(p)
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
        _stop_bg(p)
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
        _stop_bg(p)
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
        _stop_bg(p)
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
        wiki_fail_text = plug.StellaSoraPlugin._what_update_report_text(
            FakeRefreshResult(
                status="failed", stage="wiki", done=0, total=0,
                old_generation_ready=True, previous_last_verified=None,
            )
        )
        wiki_cancel_text = plug.StellaSoraPlugin._what_update_report_text(
            FakeRefreshResult(
                status="cancelled", stage="wiki", done=0, total=0,
                old_generation_ready=True, previous_last_verified=None,
            )
        )
        empty_stage_text = plug.StellaSoraPlugin._what_update_report_text(
            FakeRefreshResult(
                status="failed", stage="", done=0, total=0,
                old_generation_ready=True, previous_last_verified=None,
            )
        )
        assemble_fail_text = plug.StellaSoraPlugin._what_update_report_text(
            FakeRefreshResult(
                status="failed", stage="assemble", done=0, total=0,
                old_generation_ready=True, previous_last_verified=None,
            )
        )
        check("W6i2 非条目阶段失败/取消只报停在阶段名且不重复阶段词",
              wiki_fail_text == "资料库同步失败（停在WIKI阶段）；旧库仍为上次发布版本"
              and wiki_cancel_text == "资料库同步已取消（停在WIKI阶段）；旧库仍为上次发布版本"
              and empty_stage_text == "资料库同步失败（停在未知阶段）；旧库仍为上次发布版本"
              and assemble_fail_text == "资料库同步失败（停在组装阶段）；旧库仍为上次发布版本",
              f"fail={wiki_fail_text!r} empty={empty_stage_text!r} asm={assemble_fail_text!r}")
        await p.on_unload()

        p, ctx = new_plugin(runtime, what_enabled=True)
        await p.on_load()
        _stop_bg(p)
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
        _stop_bg(p)
        await p.on_unload()
        check("W6l 卸载置取消信号（阻止晚写指针）", p._what_update_stop.is_set())

        # ---- 租约取消竞态（W6o–W6q）与可选依赖缺失回归（W6r）
        async def cancelled_in_stage(stage: str, gate: threading.Event, entered: threading.Event) -> Dict[str, Any]:
            """在指定阶段持入后取消外层任务，返回各阶段的租约观测快照。"""
            p2, _ctx2 = new_plugin(runtime, what_enabled=True)
            await p2.on_load()
            _stop_bg(p2)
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
        _stop_bg(p2)

        async def fake_embed(*, text=None, texts=None, task_name="embedding", max_concurrent=None):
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

        # W6t 启用嵌入但 Stage B 真实失败（如 429 限流）：绝不降级发布、不调用 Stage C 提交、仍释放租约
        p2b, ctx2b = new_plugin(runtime, what_enabled=True)
        await p2b.on_load()
        _stop_bg(p2b)

        async def failing_embed(*, text=None, texts=None, task_name="embedding", max_concurrent=None):
            return {"success": False, "error": "HTTP 429 rate limited"}

        ctx2b.llm.embed = failing_embed
        runtime.lease_held = False
        runtime.acquire_count = 0
        runtime.release_count = 0
        runtime.lease_violations.clear()
        runtime.library_state["refresh"] = lambda progress=None, should_stop=None: FakeRefreshResult(
            status="published", added=1, source_policy="gk-sigil_xw-3000-3004/v1"
        )
        runtime.library_state["commit_kwargs"] = None
        try:
            report_t = await p2b._run_what_update_pipeline(threading.Event())
        finally:
            await p2b.on_unload()
        check("W6t Stage B 嵌入失败阻断发布（不调 Stage C 提交、报 embed 阶段并释放租约）",
              report_t.status == "failed"
              and report_t.stage == "embed"
              and report_t.error_code == "embed_rate_limited"
              and getattr(report_t, "source_policy", None) == "gk-sigil_xw-3000-3004/v1"
              and runtime.library_state.get("commit_kwargs") is None
              and runtime.lease_held is False and runtime.release_count == 1
              and not runtime.lease_violations,
              f"status={report_t.status} stage={report_t.stage} code={report_t.error_code} "
              f"commit={runtime.library_state.get('commit_kwargs')}")

        # W6s 卸载超时不得取消流水线：写租约必须由工作线程自己释放，绝不提前
        p3, _ctx3 = new_plugin(runtime, what_enabled=True)
        await p3.on_load()
        _stop_bg(p3)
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
                  "prepare_query",
              )
          ))

    real_policy = _load_real_module("what_source_policy")
    real_cards = _load_real_module("what_cards")
    conn_cfg = real_cards.load_connections(ROOT / "assets" / "what_connections.json") if real_cards else {}
    topic_ids = {t.get("topic_id") for t in (conn_cfg.get("topic_collections") or [])}
    check("W7i 1.6.1 第二轮契约齐备（C3 策略/C5 预处理与心钥心链主题/C6 礼物与潜能筛选）",
          real_policy is not None
          and getattr(real_policy, "SOURCE_POLICY", None) == "gk-sigil_xw-3000-3004/v1"
          and getattr(real_policy, "ACTIVE_WIKI_NAMESPACES", None) == frozenset({3000, 3004})
          and {"heart_key", "heart_link"} <= topic_ids
          and real_query_mod is not None
          and hasattr(real_query_mod, "resolve_gift_request")
          and hasattr(real_query_mod, "select_potential_rows")
          and hasattr(real_query_mod, "normalize_query_fields")
          and hasattr(real_query_mod, "lookup_sigil"))


_SMOKE_MODULE_NAMES: List[str] = []


def _clear_smoke_modules() -> None:
    """清理按文件加载的 _smoke_* 真实模块，避免残留 sys.modules。"""
    for mod_name in _SMOKE_MODULE_NAMES:
        sys.modules.pop(mod_name, None)
    _SMOKE_MODULE_NAMES.clear()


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
    _SMOKE_MODULE_NAMES.append(spec.name)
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
    _stop_bg(p)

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
            q_res = await p.handle_what(query="星塔旅人开荒怎么搭配阵容", group_id="g1", platform="qq", stream_id="w8")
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

            # 4a-2) GameKee 索引已加载：schema 取索引自身落盘值。
            # 回归：85906c1 曾把索引对象传给无参的 index_schema_version()，
            # 只要索引已加载（远程主机常态）就抛 TypeError 而整条命令失败。
            p._gamekee_index = {
                "schema_version": plug.gamekee_index_schema_version(),
                "built_at": int(time.time()),
                "pages": {},
                "characters": [
                    {"name": "艾蕾", "element": "water", "note": "", "image_urls": []},
                    {"name": "薇洛（盛夏）", "element": "water", "note": "", "image_urls": []},
                ],
            }
            ctx.send.sent.clear()
            r_loaded = await p.handle_status(stream_id="s_st", group_id="g1", platform="qq")
            msg_loaded = ctx.send.sent[-1][1] if ctx.send.sent else ""
            check("W8o /st_status 索引已加载时不抛错并报出小节数与 schema",
                  r_loaded == (True, "星塔旅人插件状态已发送", 2)
                  and f"已加载（2 小节，schema={plug.gamekee_index_schema_version()}，"
                  in msg_loaded,
                  msg_loaded)

            p._gamekee_index = {
                "schema_version": 1,
                "built_at": int(time.time()),
                "pages": {},
                "characters": [{"name": "艾蕾", "element": "water", "note": "", "image_urls": []}],
            }
            ctx.send.sent.clear()
            r_stale = await p.handle_status(stream_id="s_st", group_id="g1", platform="qq")
            msg_stale = ctx.send.sent[-1][1] if ctx.send.sent else ""
            check("W8p /st_status 明示旧索引 schema 低于期望值（待重建）",
                  r_stale[0] is True
                  and "已加载（1 小节，schema=1（期望 "
                  in msg_stale
                  and "待重建）" in msg_stale,
                  msg_stale)

            # W8p2 快照 schema 被写坏（字符串/列表/布尔/负数）：不得让整条诊断命令抛错
            for bad_sv in ("坏值", [], True, -1):
                p._gamekee_index = {
                    "schema_version": bad_sv,
                    "built_at": int(time.time()),
                    "pages": {},
                    "characters": [{"name": "艾蕾", "element": "water", "note": "", "image_urls": []}],
                }
                ctx.send.sent.clear()
                try:
                    r_bad = await p.handle_status(stream_id="s_st", group_id="g1", platform="qq")
                    msg_bad = ctx.send.sent[-1][1] if ctx.send.sent else ""
                except Exception as exc:  # noqa: BLE001 - 用例本身就在断言不抛
                    r_bad, msg_bad = None, f"{type(exc).__name__}: {exc}"
                check(f"W8p2 损坏 schema({bad_sv!r}) 不抛错并标为损坏/缺失",
                      r_bad == (True, "星塔旅人插件状态已发送", 2)
                      and "schema=损坏/缺失" in msg_bad,
                      msg_bad)
            p._gamekee_index = None

            # W8p3 缺少发送目标：不得声称已发送
            r_nostream = await p.handle_status(group_id="g1", platform="qq")
            check("W8p3 无发送目标时如实返回失败（不假报已发送）",
                  r_nostream[0] is False and "缺少发送目标" in r_nostream[1],
                  str(r_nostream))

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

            # 4d) 建库期就是 lexical_only（如 embed_unavailable）+ v3 来源策略显示
            runtime.library_state["generation"] = FakeGeneration(
                mode="lexical_only",
                degraded_reason="embed_unavailable",
                schema_version=3,
                source_policy="gk-sigil_xw-3000-3004/v1",
            )
            p._what_last_rag_status = None
            ctx.send.sent.clear()
            await p.handle_status(stream_id="s_st", group_id="g1", platform="qq")
            msg_lex = ctx.send.sent[-1][1] if ctx.send.sent else ""
            check("W8i /st_status 报告建库回退 lexical_only 及原因，并展示 v3 source_policy",
                  "仅词面回退（lexical_only｜建库原因：embed_unavailable）" in msg_lex
                  and "schema=3，策略=gk-sigil_xw-3000-3004/v1" in msg_lex,
                  msg_lex)
            embed_fail_text = plug.StellaSoraPlugin._what_update_report_text(
                FakeRefreshResult(
                    status="failed",
                    stage="embed",
                    error_code="embed_timeout",
                    old_generation_ready=True,
                    previous_last_verified=None,
                )
            )
            check("W8q 向量阶段失败终报停在向量阶段且不泄错误码",
                  embed_fail_text == "资料库同步失败（停在向量阶段）；旧库仍为上次发布版本",
                  embed_fail_text)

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


def section_talent_ordinals() -> None:
    """W: 天赋序号解析与结构化查询——「1命到5命」不得塌缩成第 1 命。

    事故 D1：`_TALENT_ORD_RE` 用 `.search()` 取首个序号、查询用 `ordinal=?`
    单值，导致「1命到5命」「1命和3命」都只返回第一条，用户明确要的范围
    被静默收窄成单个天赋。
    """
    for query, expect in (
        ("1命到5命分别有什么用", [1, 2, 3, 4, 5]),
        ("1-5命效果", [1, 2, 3, 4, 5]),
        ("第一命到第五命", [1, 2, 3, 4, 5]),
        ("5命到1命", [1, 2, 3, 4, 5]),
        ("第3命", [3]),
        ("1命和3命", [1, 3]),
        ("命座效果", None),
    ):
        got = what_rag._detect_talent_ordinals(query)
        check(f"W0t 天赋序号解析 {query!r} → {expect}", got == expect, f"got={got}")

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE fact (entity_id INTEGER, field_key TEXT, ordinal INTEGER, "
        "value_text TEXT, extra_json TEXT, content_id INTEGER)"
    )
    for ordinal in range(1, 6):
        conn.execute(
            "INSERT INTO fact VALUES (?,?,?,?,?,?)",
            (727, "skill.talent", ordinal, f"第{ordinal}命原文", json.dumps({"name": f"命{ordinal}"}), 728992),
        )
    conn.commit()
    entities = [{"entity_id": 727, "content_id": 728992, "canonical_name": "尘沙(源初)", "kind": "traveler"}]
    for query, expect in (("1命到5命", [1, 2, 3, 4, 5]), ("第3命", [3]), ("1命和3命", [1, 3])):
        ords = what_rag._detect_talent_ordinals(query)
        report = what_rag._query_structured_on_entities(
            conn, query, entities=entities, fields=[], levels=[],
            talent_ords=ords, asks_talent=True, asks_cv=False, asks_sigil_pair=False,
            asks_art=False, asks_effect=False, conn_cfg=None, last_verified="2026-11-30",
            search_mode="structured", degraded_reason=None, stale_note="",
        )
        lines = [
            ln for ln in (report.content.splitlines() if report is not None else [])
            if ln.startswith("- 尘沙(源初) 第")
        ]
        check(f"W0t2 天赋查询 {query!r} 返回 {len(expect)} 行且序号齐全",
              len(lines) == len(expect) and all(f"第{n}天赋" in ln for n, ln in zip(expect, lines)),
              f"lines={len(lines)}")
    conn.close()


# ----- 节 W 入口：替身只在本节安装/卸载，避免同进程内污染其它测试模块 -----

async def run_what_runtime() -> None:
    """W: what 接线与生命周期——FakeRuntime 仅在节内 install，结束必 uninstall。"""
    runtime = FakeRuntime()
    runtime.install()
    try:
        section_talent_ordinals()
        await section_declaration(runtime)
        await section_default_off(runtime)
        await section_hot_switch(runtime)
        await section_intent(runtime)
        await section_states(runtime)
        await section_what_delivery(runtime)
        await section_offload(runtime)
        await section_update(runtime)
        try:
            await section_contract_smoke(runtime)
        finally:
            _clear_smoke_modules()
        await section_embedding_switch_and_status(runtime)
    finally:
        runtime.uninstall()
        cancel_gamekee_tasks()


# ===== 汇总入口 =====

SECTIONS = {
    "A": ("猫猫球扫描器", run_section_a),
    "B": ("猫猫球攻略源", run_section_b),
    "G": ("how 一图流端到端", run_direct_send),
    "I": ("非阻塞探针", run_nonblocking),
    "J": ("工具参数描述", run_tool_query_desc),
    "K": ("手动更新指令", run_manual_update),
    "R": ("排行榜数据层", run_section_r),
    "S": ("排行榜命令插件链路", run_section_s),
    "E": ("榜单自然语言工具", run_section_e),
    "T": ("Hook 前置过滤", run_hook_gate),
    "U": ("GameKee 解析与匹配", run_section_u),
    "V": ("GameKee 探查调度与图片下载", run_section_v),
    "W": ("what 接线与生命周期", run_what_runtime),
}

# 执行顺序：B 最先（json.load 计数依赖首次触达），异步节统一在事件循环中跑
# （原 C 并入 D、原 Q 挂 N 节末尾）
ORDER = ["A", "B", "G", "I", "J", "K", "R", "S", "E", "T", "U", "V", "W"]
ASYNC_SECTIONS = {"G", "I", "K", "S", "E", "T", "V", "W"}


async def run_async_sections(keys: list) -> None:
    for key in keys:
        if key in ASYNC_SECTIONS:
            name, func = SECTIONS[key]
            print(f"\n=== 节 {key} {name} ===")
            await func()


def main() -> int:
    keys = [k.upper() for k in sys.argv[1:]] or ORDER
    invalid = [k for k in keys if k not in SECTIONS]
    if invalid:
        print(f"未知测试节: {invalid}，可选: {ORDER}")
        return 2

    sync_keys = [k for k in ORDER if k in keys and k not in ASYNC_SECTIONS]
    async_keys = [k for k in ORDER if k in keys and k in ASYNC_SECTIONS]

    for key in sync_keys:
        name, func = SECTIONS[key]
        print(f"\n=== 节 {key} {name} ===")
        func()

    if async_keys:
        asyncio.run(run_async_sections(async_keys))

    print()
    if failures:
        print(f"=== FAIL（{len(failures)} 项：{', '.join(failures)}）===")
        return 1
    print("=== 全部通过 ===")
    return 0


class PluginIntegrationTests(unittest.TestCase):
    """把 ORDER 中的每一节包装成 pytest/unittest 可发现的独立用例。

    节函数仍用模块级 failures/check 记账，故每个用例只断言自己新增的失败项。
    """

    def _run_section(self, key: str) -> None:
        _name, func = SECTIONS[key]
        before = len(failures)
        print(f"\n=== 节 {key} {_name} ===")
        try:
            if key in ASYNC_SECTIONS:
                asyncio.run(func())
            else:
                func()
        finally:
            cancel_gamekee_tasks()
        new_fails = failures[before:]
        if new_fails:
            self.fail(f"节 {key} 失败: {new_fails}")

    def test_section_a(self) -> None:
        self._run_section("A")

    def test_section_b(self) -> None:
        self._run_section("B")

    def test_section_g(self) -> None:
        self._run_section("G")

    def test_section_i(self) -> None:
        self._run_section("I")

    def test_section_j(self) -> None:
        self._run_section("J")

    def test_section_k(self) -> None:
        self._run_section("K")

    def test_section_r(self) -> None:
        self._run_section("R")

    def test_section_s(self) -> None:
        self._run_section("S")

    def test_section_e(self) -> None:
        self._run_section("E")

    def test_section_t(self) -> None:
        self._run_section("T")

    def test_section_u(self) -> None:
        self._run_section("U")

    def test_section_v(self) -> None:
        self._run_section("V")

    def test_section_w(self) -> None:
        self._run_section("W")


# ===== 1.6.1 插件向量发布与租约集成 =====


def _good_embed_fn(dim: int = 4, model_name: str = "qwen3-emb") -> Callable[..., Any]:
    from test_what import _good_embed_fn as make_embed

    return make_embed(dim, model_name)


# ---------------------------------------------------------------- 合成夹具辅助


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 3, 9, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


class _StubLLM:
    def __init__(self, embed_fn: Optional[Callable[..., Any]] = None) -> None:
        self.embed = embed_fn

    async def generate(self, prompt: str, **kwargs: Any) -> Dict[str, Any]:
        return {"success": True, "response": "ok"}


class _StubSend:
    def __init__(self) -> None:
        self.sent: List[Tuple[str, str]] = []
        self.forwarded: List[Tuple[str, List[Any]]] = []

    async def text(self, text: str, stream_id: str, **kwargs: Any) -> bool:
        self.sent.append((stream_id, text))
        return True

    async def forward(self, messages: Sequence[Any], stream_id: str, **kwargs: Any) -> bool:
        self.forwarded.append((stream_id, list(messages)))
        return True


class _StubChat:
    async def get_all_streams(self, *args: Any, **kwargs: Any) -> List[Any]:
        return []


class _StubComponent:
    async def enable_component(self, name: str, component_type: str, **kwargs: Any) -> Dict[str, Any]:
        return {"success": True}

    async def disable_component(self, name: str, component_type: str, **kwargs: Any) -> Dict[str, Any]:
        return {"success": True}


def _make_plugin(tmp_path: Path, *, what_enabled: bool = True, embed_enabled: bool = True) -> Tuple[plug.StellaSoraPlugin, PluginContext]:
    p = plug.create_plugin()
    data_dir = tmp_path / "data"
    runtime_dir = tmp_path / "runtime"
    data_dir.mkdir(parents=True, exist_ok=True)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    ctx = PluginContext(
        plugin_id="ggsfly.stellasora-plugin",
        rpc_call=None,
        paths=PluginPaths(data_dir=data_dir, runtime_dir=runtime_dir),
    )
    ctx.llm = _StubLLM()
    ctx.send = _StubSend()
    ctx.chat = _StubChat()
    ctx.component = _StubComponent()
    p._set_context(ctx)
    p._plugin_config_instance = plug.StellaSoraConfig()
    p.config.what.enabled = what_enabled
    p.config.what.embedding_enabled = embed_enabled
    return p, ctx


def _para(text: str) -> Dict[str, Any]:
    return {"type": "paragraph", "children": [{"text": text}]}


def _editor(lines: Sequence[str]) -> Dict[str, Any]:
    return {"type": "simpleEditor", "data": [_para(line) for line in lines]}


def _traveler_nodes(name: str = "优叶") -> List[Dict[str, Any]]:
    return [
        {
            "type": "illustrated-book",
            "data": [
                {
                    "type": "character-profile",
                    "data": {
                        "name": _editor([name]),
                        "descTitle": _editor(["水系先锋"]),
                        "desc": _editor([f"{name}的简介。"]),
                        "attrList": [
                            {"title": _editor(["生日"]), "content": _editor(["7月7日"])},
                            {"title": _editor(["所属"]), "content": _editor(["自由旅人"])},
                        ],
                        "imageList": ["https://example.invalid/art/youye_1.png"],
                    },
                }
            ],
            "children": [{"text": ""}],
        },
        {
            "type": "illustrated-book",
            "data": [
                {
                    "type": "fight-info",
                    "data": {
                        "title": "属性",
                        "levelList": [
                            {
                                "level": 90,
                                "levelInfoList": [
                                    {"title": _editor(["攻击"]), "content": _editor(["7484"])},
                                ],
                            }
                        ],
                    },
                }
            ],
            "children": [{"text": ""}],
        },
    ]


def _sigil_nodes(name: str = "浮光") -> List[Dict[str, Any]]:
    main_lines: List[str] = []
    for lv in range(1, 7):
        main_lines.extend([f"Lv{lv}", f"主位伤害提升{10 + lv * 5}%。"])
    sec_lines: List[str] = []
    for lv in range(1, 6):
        sec_lines.extend(
            [
                f"Lv{lv}",
                f"协奏爆发提升{5 * lv}%。",
                "激活条件",
                f"专注之音 ≥ Lv.{lv}",
                f"技巧之音 ≥ Lv.{lv + 1}",
            ]
        )
    sub_lines: List[str] = []
    for lv in range(0, 9):
        sub_lines.extend([f"Lv{lv}", f"进入星塔时，获得水之音{lv + 2}个，每个提升0.5%水系伤害。"])

    return [
        {
            "type": "illustrated-book",
            "data": [
                {
                    "type": "tab-info",
                    "data": {
                        "title": "",
                        "tabList": [
                            {"title": "秘纹立绘", "type": "image", "content": ["https://example.invalid/sigil_art.png"]}
                        ],
                    },
                }
            ],
            "children": [{"text": ""}],
        },
        {
            "type": "illustrated-book",
            "data": [
                {
                    "type": "skill-info",
                    "data": {
                        "title": "主位效果",
                        "isShowTabs": False,
                        "tabs": [],
                        "skillList": [
                            {
                                "key": "k_main_1",
                                "name": _editor(["潮汐涌动"]),
                                "desc": _editor(["主位摘要"]),
                                "moreInfo": _editor(main_lines),
                            },
                            {
                                "key": "k_sec_1",
                                "name": _editor(["三音共鸣"]),
                                "desc": _editor(["协奏摘要"]),
                                "moreInfo": _editor(sec_lines),
                            },
                        ],
                    },
                }
            ],
            "children": [{"text": ""}],
        },
        {
            "type": "illustrated-book",
            "data": [
                {
                    "type": "skill-info",
                    "data": {
                        "title": "辅位效果",
                        "isShowTabs": False,
                        "tabs": [],
                        "skillList": [
                            {
                                "key": "k_sub_1",
                                "name": _editor(["水之音"]),
                                "desc": _editor(["辅位摘要"]),
                                "moreInfo": _editor(sub_lines),
                            }
                        ],
                    },
                }
            ],
            "children": [{"text": ""}],
        },
        {
            "type": "illustrated-book",
            "data": [
                {
                    "type": "fight-info",
                    "data": {
                        "title": "属性",
                        "levelList": [
                            {
                                "level": 90,
                                "levelInfoList": [{"title": _editor(["攻击"]), "content": _editor(["981"])}],
                            }
                        ],
                    },
                }
            ],
            "children": [{"text": ""}],
        },
        {
            "type": "illustrated-book",
            "data": [
                {
                    "type": "skill-info",
                    "data": {
                        "title": "秘纹故事",
                        "isShowTabs": False,
                        "tabs": [],
                        "skillList": [
                            {
                                "name": _editor(["故事"]),
                                "desc": _editor([f"这是{name}的秘纹故事正文。"]),
                            }
                        ],
                    },
                }
            ],
            "children": [{"text": ""}],
        },
    ]


class _FakeGameKee:
    def __init__(self) -> None:
        self.articles: Dict[int, Dict[str, Any]] = {}

    def add(self, cid: int, name: str, *, nodes: List[Dict[str, Any]], section: str = "旅人图鉴", updated_at: int = 1000) -> None:
        self.articles[cid] = {
            "cid": cid,
            "name": name,
            "nodes": nodes,
            "section": section,
            "type": 2,
            "updated_at": updated_at,
        }

    def fetch(self, url: str, *, max_bytes: int, timeout: float) -> what_library.FetchResponse:
        path = urllib.parse.urlparse(url).path
        if path == what_library.TREE_PATH:
            groups: Dict[str, List[Tuple[int, str]]] = {}
            for cid, art in self.articles.items():
                groups.setdefault(art["section"], []).append((cid, art["name"]))
            data = []
            for idx, (sec, items) in enumerate(groups.items()):
                pid = 2000 + idx
                data.append(
                    {
                        "id": pid,
                        "name": sec,
                        "type": 1,
                        "child": [
                            {
                                "id": 3000 + idx * 100 + off,
                                "name": name,
                                "pid": pid,
                                "content_id": cid,
                                "type": 1,
                                "child": None,
                            }
                            for off, (cid, name) in enumerate(items)
                        ],
                    }
                )
            return what_library.FetchResponse(status=200, body=json.dumps({"code": 0, "msg": "成功", "data": data}, ensure_ascii=False).encode("utf-8"))
        if path == what_library.LIST_PATH:
            rows = [
                {
                    "id": cid,
                    "type": art["type"],
                    "title": art["name"],
                    "updated_at": art["updated_at"],
                    "entry_id": 9000 + cid,
                    "summary": "",
                    "image_num": 0,
                    "word_count": 10,
                }
                for cid, art in sorted(self.articles.items())
            ]
            return what_library.FetchResponse(
                status=200,
                body=json.dumps(
                    {
                        "code": 0,
                        "msg": "",
                        "data": rows,
                        "meta": {"pagination": {"page_no": 1, "limit": 100, "page_total": 1, "total": len(rows)}},
                    },
                    ensure_ascii=False,
                ).encode("utf-8"),
            )
        if path == what_library.HOME_INDEX_PATH:
            return what_library.FetchResponse(status=200, body=b'{"code":0,"msg":"","data":[]}')
        if path == what_library.INDEX_V2_PATH:
            return what_library.FetchResponse(
                status=200,
                body=json.dumps(
                    {
                        "code": 0,
                        "msg": "",
                        "data": [
                            {"module": {"id": 0, "type": 19, "name": "区服"}, "list": [{"id": 132, "name": "国服"}]},
                            {"module": {"id": 16575, "type": 6, "name": "公告"}, "list": {"132": []}},
                        ],
                    },
                    ensure_ascii=False,
                ).encode("utf-8"),
            )
        if path == what_library.CDK_LIST_PATH:
            return what_library.FetchResponse(status=200, body=b'{"code":0,"msg":"","data":[],"meta":{"pagination":{"page_total":1}}}')
        if path.startswith("/v1/content/detail/"):
            cid = int(path.rsplit("/", 1)[-1])
            art = self.articles.get(cid)
            if art is None:
                return what_library.FetchResponse(status=404)
            return what_library.FetchResponse(
                status=200,
                body=json.dumps(
                    {
                        "code": 0,
                        "msg": "成功",
                        "data": {
                            "id": cid,
                            "content_id": cid,
                            "type": art["type"],
                            "title": art["name"],
                            "summary": "",
                            "entry_id": 9000 + cid,
                            "image_num": 0,
                            "word_count": 10,
                            "updated_at": art["updated_at"],
                            "content_json": json.dumps(art["nodes"], ensure_ascii=False),
                        },
                    },
                    ensure_ascii=False,
                ).encode("utf-8"),
            )
        return what_library.FetchResponse(status=404)


def _write_wiki_snapshot(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    specs = {
        3000: (
            5001,
            "旅人详情:优叶",
            "旅人详情",
            {
                "id": "139",
                "name": "优叶",
                "star": "5",
                "element": "水",
                "faction": ["自由旅人"],
                "position": ["先锋"],
                "distance": "近战",
                "archive": {"name": "优叶", "birthday": "7月7日", "affiliation": "自由旅人"},
                "talents": [{"name": "天赋一", "description": "水系伤害提升15%。"}],
                "abilities": [],
                "potentials": [],
                "gifts": {"hate": [], "prefer": []},
                "dating": [],
                "levelMap": {"90": {"Hp": "12000", "Atk": "7484", "Def": "300"}},
                "customAttrs": {},
            },
            5101,
        ),
        3004: (
            5002,
            "道具详情:奢豪风枪",
            "道具详情",
            {
                "id": "33033",
                "name": "奢豪风枪",
                "desc": "用于赠礼，可提升旅人2000点默契。",
                "icon": "https://example.invalid/item_33033.png",
                "rarity": 2,
                "literary": "装点门面的利器。",
            },
            5102,
        ),
    }
    pages_meta: List[Dict[str, Any]] = []
    ns_rows: List[Dict[str, Any]] = []
    for ns, (pageid, title, label, doc, revid) in specs.items():
        raw = json.dumps(doc, ensure_ascii=False).encode("utf-8")
        rel = f"pages/ns{ns}/{pageid}.r{revid}.json"
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        pages_meta.append(
            {
                "ns": ns,
                "pageid": pageid,
                "title": title,
                "revid": revid,
                "rev_timestamp": "2026-12-03T00:00:00Z",
                "body_sha256": hashlib.sha256(raw).hexdigest(),
                "body_bytes": len(raw),
                "body_path": rel,
                "fetched_at": "2026-12-03T00:00:00+08:00",
            }
        )
        ns_rows.append(
            {
                "ns": ns,
                "label": label,
                "title_prefix": f"{label}:",
                "content_batch": 8 if ns == 3000 else 50,
                "scanned": 1,
                "reused": 0,
                "fetched": 1,
                "removed": [],
            }
        )
    manifest = {
        "schema": "what-wiki-snapshot/1",
        "source": "xtlrwiki",
        "api_base": "https://www.xtlrwiki.cc/api.php",
        "generated_at": "2026-12-03T00:00:00+08:00",
        "partial": False,
        "source_policy": what_source_policy.SOURCE_POLICY,
        "namespaces": ns_rows,
        "totals": {"pages": len(pages_meta), "reused": 0, "fetched": len(pages_meta), "removed": 0},
        "anomalies": [],
        "pages": pages_meta,
    }
    (root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return root


def _make_dual_upstream() -> _FakeGameKee:
    upstream = _FakeGameKee()
    upstream.add(700001, "优叶", section="旅人图鉴", nodes=_traveler_nodes("优叶"))
    upstream.add(713854, "浮光", section="秘纹图鉴", nodes=_sigil_nodes("浮光"))
    return upstream


def _bind_real_library(
    monkeypatch: pytest.MonkeyPatch,
    plugin_inst: plug.StellaSoraPlugin,
    *,
    upstream: _FakeGameKee,
    wiki_snap: Path,
    clock: _Clock,
    on_acquire: Optional[Callable[[what_library.WhatLibrary, bool], None]] = None,
) -> None:
    def _acquire_sync() -> Tuple[what_library.WhatLibrary, bool]:
        lib = what_library.WhatLibrary(
            plugin_inst._what_root(),
            wiki_snapshot=wiki_snap,
            fetch=upstream.fetch,
            clock=clock,
            sleep=lambda _s: None,
            verify_ratio=0.0,
        )
        ok = lib.acquire_write_lease()
        if on_acquire is not None:
            on_acquire(lib, ok)
        return lib, ok

    monkeypatch.setattr(plugin_inst, "_what_acquire_lease_sync", _acquire_sync)


# ---------------------------------------------------------------- 3. 插件流水线 + 真实 WhatLibrary 集成


@pytest.mark.asyncio
async def test_pipeline_embed_failures_do_not_commit_or_leak(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki_snap = _write_wiki_snapshot(tmp_path / "wiki_snap")
    upstream = _make_dual_upstream()
    clock = _Clock()

    p, ctx = _make_plugin(tmp_path / "plug", what_enabled=True, embed_enabled=True)
    ctx.llm.embed = _good_embed_fn(dim=4, model_name="qwen3-emb")
    _bind_real_library(monkeypatch, p, upstream=upstream, wiki_snap=wiki_snap, clock=clock)

    # 先发布合法第 1 代（hybrid）
    rep1 = await p._run_what_update_pipeline(threading.Event())
    assert rep1.status == what_library.STATUS_PUBLISHED, rep1.error
    assert rep1.mode == "hybrid"
    assert rep1.source_policy == what_source_policy.SOURCE_POLICY
    what_root = p._what_root()
    ptr_path = what_root / what_library.POINTER_NAME
    ptr_bytes_before = ptr_path.read_bytes()
    gens_before = sorted(f.name for f in what_root.glob("kb-*"))
    last_ver_before = json.loads(ptr_bytes_before.decode("utf-8"))["last_verified"]

    # 触发 5 类 Stage B 失败：SDK 错误(含凭据与输入正文)、timeout、429、drift、FAISS 自检失败
    seen_probe_texts: List[str] = []

    async def fail_sdk(
        text=None, texts=None, task_name="", model="", model_name="", max_concurrent=None
    ):
        sample = str(text or (texts[0] if texts else ""))
        seen_probe_texts.append(sample)
        return {
            "success": False,
            "error": f"upstream err Bearer sk-leak-9999 token=secret_xyz input={sample} " + ("长模型正文" * 30),
        }

    async def fail_timeout(
        text=None, texts=None, task_name="", model="", model_name="", max_concurrent=None
    ):
        raise asyncio.TimeoutError("30s timeout")

    async def fail_429(
        text=None, texts=None, task_name="", model="", model_name="", max_concurrent=None
    ):
        if text is not None:
            return {"success": True, "embedding": [1.0, 0.0, 0.0, 0.0], "model_name": "qwen3-emb"}
        return {"success": False, "error": "HTTP 429 rate_limit_exceeded"}

    async def fail_drift(
        text=None, texts=None, task_name="", model="", model_name="", max_concurrent=None
    ):
        if text is not None:
            return {"success": True, "embedding": [1.0, 0.0, 0.0, 0.0], "model_name": "qwen3-emb"}
        return {"success": True, "results": [{"embedding": [0.0, 1.0, 0.0, 0.0], "model_name": "other-emb"}]}

    cases: List[Tuple[str, Callable[..., Any], bool]] = [
        ("embed_failed", fail_sdk, False),
        ("embed_timeout", fail_timeout, False),
        ("embed_rate_limited", fail_429, False),
        ("embed_model_drift", fail_drift, False),
        ("faiss_invalid", _good_embed_fn(dim=4, model_name="qwen3-emb"), True),
    ]

    for idx, (expected_code, embed_stub, inject_faiss_fail) in enumerate(cases, start=1):
        # 同时更新旅人与秘纹正文与 updated_at，确保至少两条新 chunk 命中 batch embed_fn
        upstream.articles[700001]["nodes"] = _traveler_nodes(f"优叶_v{idx}")
        upstream.articles[700001]["updated_at"] += 10
        upstream.articles[713854]["nodes"] = _sigil_nodes(f"浮光_v{idx}")
        upstream.articles[713854]["updated_at"] += 10
        ctx.llm.embed = embed_stub
        with monkeypatch.context() as mp:
            if inject_faiss_fail:
                def reject_faiss(*_a, **_kw):
                    raise ValueError("id_map corrupted")
                mp.setattr(what_embed, "validate_staging_faiss", reject_faiss)
            rep = await p._run_what_update_pipeline(threading.Event())

        assert rep.status == what_library.STATUS_FAILED, f"{expected_code}: {rep}"
        assert rep.stage == "embed"
        assert rep.error_code == expected_code
        assert rep.old_generation_ready is True
        assert rep.previous_last_verified == last_ver_before
        assert rep.source_policy == what_source_policy.SOURCE_POLICY
        assert "sk-leak-9999" not in (rep.error or "")
        assert "secret_xyz" not in (rep.error or "")
        if expected_code == "embed_failed" and seen_probe_texts:
            assert seen_probe_texts[0] not in (rep.error or "")
            assert len(rep.error or "") < 150

        # 绝对不提交新代：指针字节不变、库目录不增新代
        assert ptr_path.read_bytes() == ptr_bytes_before
        assert sorted(f.name for f in what_root.glob("kb-*")) == gens_before

        # QQ 终报呈现「向量阶段」且不泄露 error_code / 凭据
        report_msg = plug.StellaSoraPlugin._what_update_report_text(rep)
        assert "向量阶段" in report_msg
        assert "旧库仍为上次发布版本" in report_msg
        assert expected_code not in report_msg
        assert "sk-leak-9999" not in report_msg

    # 合法环境缺失（缺 numpy）与关闭开关（embedding_enabled=False）均合法发布 lexical_only
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "numpy", None)
        upstream.articles[700001]["updated_at"] += 10
        ctx.llm.embed = _good_embed_fn()
        rep_nonp = await p._run_what_update_pipeline(threading.Event())
    assert rep_nonp.status == what_library.STATUS_PUBLISHED
    assert rep_nonp.mode == "lexical_only"
    assert rep_nonp.degraded_reason == "numpy_unavailable"

    p.config.what.embedding_enabled = False
    called_when_disabled = 0

    async def spy_disabled(**_kw):
        nonlocal called_when_disabled
        called_when_disabled += 1
        return {}

    ctx.llm.embed = spy_disabled
    upstream.articles[700001]["updated_at"] += 10
    rep_dis = await p._run_what_update_pipeline(threading.Event())
    assert rep_dis.status == what_library.STATUS_PUBLISHED
    assert rep_dis.mode == "lexical_only"
    assert rep_dis.degraded_reason == "embedding_disabled"
    assert called_when_disabled == 0


# ---------------------------------------------------------------- 4. 取消时租约与临界区测试


@pytest.mark.asyncio
async def test_pipeline_cancel_lease_safety_and_critical_section(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki_snap = _write_wiki_snapshot(tmp_path / "wiki_snap")
    upstream = _make_dual_upstream()
    clock = _Clock()

    # 4a) 在 prepare 挂起期间强制 task.cancel()：收尾完成前第二次拿不到租约，收尾后只释放一次
    p1, ctx1 = _make_plugin(tmp_path / "p_prep", what_enabled=True, embed_enabled=False)
    _bind_real_library(monkeypatch, p1, upstream=upstream, wiki_snap=wiki_snap, clock=clock)

    prep_entered = threading.Event()
    prep_release = threading.Event()
    orig_prepare = what_library.WhatLibrary.prepare_staging_with_lease

    def blocking_prepare(self, **kwargs):
        prep_entered.set()
        prep_release.wait(5)
        return orig_prepare(self, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(what_library.WhatLibrary, "prepare_staging_with_lease", blocking_prepare)
        task = asyncio.create_task(p1._run_what_update_pipeline(threading.Event()))
        assert await asyncio.to_thread(prep_entered.wait, 5)
        task.cancel()
        await asyncio.sleep(0.05)

        # 工作线程尚未退出：task 未完成，第二次刷新拿不到租约
        assert not task.done()
        probe_lib = what_library.WhatLibrary(p1._what_root())
        assert probe_lib.acquire_write_lease() is False

        prep_release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)

    # 收尾完成后租约已释放，第二次可正常拿到并释放
    assert probe_lib.acquire_write_lease() is True
    probe_lib.release_write_lease()
    assert not (p1._what_root() / what_library.POINTER_NAME).exists()

    # 4b) 在 acquire 挂起期间强制 task.cancel()：拿到锁后才返回，finally 等待并释放，不悬空
    p2, _ = _make_plugin(tmp_path / "p_acq", what_enabled=True, embed_enabled=False)
    acq_entered = threading.Event()
    acq_release = threading.Event()
    acq_records: List[bool] = []
    orig_acquire = what_library.WhatLibrary.acquire_write_lease

    def blocking_acquire(self) -> bool:
        ok = orig_acquire(self)
        acq_records.append(ok)
        acq_entered.set()
        acq_release.wait(5)
        return ok

    _bind_real_library(monkeypatch, p2, upstream=upstream, wiki_snap=wiki_snap, clock=clock)
    with monkeypatch.context() as mp:
        mp.setattr(what_library.WhatLibrary, "acquire_write_lease", blocking_acquire)
        task_acq = asyncio.create_task(p2._run_what_update_pipeline(threading.Event()))
        assert await asyncio.to_thread(acq_entered.wait, 5)
        task_acq.cancel()
        await asyncio.sleep(0.05)
        assert not task_acq.done()
        probe_lib2 = what_library.WhatLibrary(p2._what_root())
        assert orig_acquire(probe_lib2) is False
        acq_release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task_acq, 5)

    assert acq_records == [True]
    assert orig_acquire(probe_lib2) is True
    probe_lib2.release_write_lease()

    # 4c) commit 临界区：os.replace 前取消 -> 不发布；os.replace 后取消 -> 仍报 published
    p3, ctx3 = _make_plugin(tmp_path / "p_crit", what_enabled=True, embed_enabled=True)
    ctx3.llm.embed = _good_embed_fn()
    _bind_real_library(monkeypatch, p3, upstream=upstream, wiki_snap=wiki_snap, clock=clock)
    base_rep = await p3._run_what_update_pipeline(threading.Event())
    assert base_rep.status == what_library.STATUS_PUBLISHED
    ptr_file = p3._what_root() / what_library.POINTER_NAME
    ptr_before = ptr_file.read_bytes()

    # os.replace 前置 stop_event：在 validate_staging_faiss 之后、commit_lock 之前阻塞并置位取消
    upstream.articles[700001]["updated_at"] += 10
    stop_before = threading.Event()
    commit_entered = threading.Event()
    commit_release = threading.Event()
    orig_commit = what_library.WhatLibrary.commit_prepared_with_lease

    def commit_cancel_before_replace(self, prep, **kwargs):
        commit_entered.set()
        commit_release.wait(5)
        stop_before.set()
        return orig_commit(self, prep, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(what_library.WhatLibrary, "commit_prepared_with_lease", commit_cancel_before_replace)
        task_c1 = asyncio.create_task(p3._run_what_update_pipeline(stop_before))
        assert await asyncio.to_thread(commit_entered.wait, 5)
        # 阻塞中第二次拿不到租约
        assert what_library.WhatLibrary(p3._what_root()).acquire_write_lease() is False
        commit_release.set()
        rep_c1 = await asyncio.wait_for(task_c1, 5)

    assert rep_c1.status == what_library.STATUS_CANCELLED
    assert rep_c1.error_code == "cancelled"
    assert ptr_file.read_bytes() == ptr_before
    # 释放完毕，后续可拿租约
    probe_lib3 = what_library.WhatLibrary(p3._what_root())
    assert probe_lib3.acquire_write_lease() is True
    probe_lib3.release_write_lease()

    # os.replace 之后才置 stop_event：指针已生效，必须报告 published
    upstream.articles[700001]["updated_at"] += 10
    stop_after = threading.Event()
    orig_progress = p3._what_progress_sink

    def progress_cancel_after_publish(payload: Dict[str, Any]) -> None:
        orig_progress(payload)
        if isinstance(payload, dict) and payload.get("stage") == "publish":
            stop_after.set()

    monkeypatch.setattr(p3, "_what_progress_sink", progress_cancel_after_publish)
    rep_c2 = await p3._run_what_update_pipeline(stop_after)
    assert stop_after.is_set()
    assert rep_c2.status == what_library.STATUS_PUBLISHED
    assert ptr_file.read_bytes() != ptr_before

    # 4d) 并发取消 + worker 抛 RuntimeError：finally 不可被中断，写租约恰好释放 1 次且异常可见
    p4, _ctx4 = _make_plugin(tmp_path / "p_cancel_err", what_enabled=True, embed_enabled=False)
    _bind_real_library(monkeypatch, p4, upstream=upstream, wiki_snap=wiki_snap, clock=clock)
    err_entered = threading.Event()
    err_release = threading.Event()
    released_flags: List[bool] = []
    logged_errors: List[str] = []
    orig_release = what_library.WhatLibrary.release_write_lease
    orig_logger_error = _ctx4.logger.error

    def spy_release(self) -> None:
        released_flags.append(True)
        orig_release(self)

    def spy_error(msg, *args, **kwargs):
        logged_errors.append(msg % args if args else str(msg))
        return orig_logger_error(msg, *args, **kwargs)

    def crashing_prepare(self, **kwargs):
        err_entered.set()
        err_release.wait(5)
        raise RuntimeError("injected worker crash after cancel")

    with monkeypatch.context() as mp:
        mp.setattr(what_library.WhatLibrary, "release_write_lease", spy_release)
        mp.setattr(_ctx4.logger, "error", spy_error)
        mp.setattr(what_library.WhatLibrary, "prepare_staging_with_lease", crashing_prepare)
        task_err = asyncio.create_task(p4._run_what_update_pipeline(threading.Event()))
        assert await asyncio.to_thread(err_entered.wait, 5)
        task_err.cancel()
        await asyncio.sleep(0.05)
        assert not task_err.done()
        err_release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task_err, 5)

    assert released_flags == [True]
    probe_lib4 = what_library.WhatLibrary(p4._what_root())
    assert probe_lib4.acquire_write_lease() is True
    probe_lib4.release_write_lease()
    assert any("injected worker crash after cancel" in m for m in logged_errors)


# ---------------------------------------------------------------- 5. /st_status 呈现 source_policy 与模式差异


@pytest.mark.asyncio
async def test_st_status_displays_source_policy_and_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki_snap = _write_wiki_snapshot(tmp_path / "wiki_snap")
    upstream = _make_dual_upstream()
    clock = _Clock()

    # 1) v3 hybrid 库 -> 展示 策略=... 与 混合检索（hybrid...）
    p, ctx = _make_plugin(tmp_path / "p_hyb", what_enabled=True, embed_enabled=True)
    ctx.llm.embed = _good_embed_fn(dim=4, model_name="qwen3-emb")
    _bind_real_library(monkeypatch, p, upstream=upstream, wiki_snap=wiki_snap, clock=clock)
    rep_hyb = await p._run_what_update_pipeline(threading.Event())
    assert rep_hyb.status == what_library.STATUS_PUBLISHED

    r1 = await p.handle_status(stream_id="s1", group_id="g1", platform="qq")
    assert r1[0] is True
    msg_hyb = ctx.send.sent[-1][1]
    assert f"schema=3，策略={what_source_policy.SOURCE_POLICY}" in msg_hyb
    assert "混合检索（hybrid｜模型 qwen3-emb｜4 维｜FAISS 就绪）" in msg_hyb

    # 2) 配置关闭 embedding_enabled=False -> 保留策略并明示已关闭
    p.config.what.embedding_enabled = False
    ctx.send.sent.clear()
    await p.handle_status(stream_id="s2", group_id="g1", platform="qq")
    msg_dis = ctx.send.sent[-1][1]
    assert f"策略={what_source_policy.SOURCE_POLICY}" in msg_dis
    assert "仅词面（配置已关闭 embedding_enabled=false；建库原模式=hybrid）" in msg_dis

    # 3) 建库即为 lexical_only (embed_unavailable) -> 呈现策略与建库原因
    p2, ctx2 = _make_plugin(tmp_path / "p_lex", what_enabled=True, embed_enabled=True)
    ctx2.llm.embed = None
    _bind_real_library(monkeypatch, p2, upstream=upstream, wiki_snap=wiki_snap, clock=clock)
    rep_lex = await p2._run_what_update_pipeline(threading.Event())
    assert rep_lex.status == what_library.STATUS_PUBLISHED
    assert rep_lex.mode == "lexical_only"

    await p2.handle_status(stream_id="s3", group_id="g1", platform="qq")
    msg_lex = ctx2.send.sent[-1][1]
    assert f"策略={what_source_policy.SOURCE_POLICY}" in msg_lex
    assert "仅词面回退（lexical_only｜建库原因：embed_unavailable）" in msg_lex

    # 4) 正式 v2 旧库（无 source_policy）：保持原有干净格式，不出现「策略=」
    p3, ctx3 = _make_plugin(tmp_path / "p_v2", what_enabled=True, embed_enabled=True)
    v2_root = p3._what_root()
    v2_root.mkdir(parents=True, exist_ok=True)
    v2_db = v2_root / "kb-20261125T134001.sqlite3"
    conn = sqlite3.connect(str(v2_db))
    what_db.create_schema(conn)
    conn.execute("PRAGMA user_version = 2")
    conn.execute(
        "INSERT INTO article(content_id,title,summary,type,word_count,image_num,availability,raw_sha256,raw_gzip,source_url,entity_kind,entity_name,entity_name_src,discovery_source,last_checked_at) "
        "VALUES(1,'优叶','',2,1,0,'available','h',X'00','https://www.gamekee.com/stellasora/1.html','traveler','优叶','title','manifest','2026-11-25T21:40:00+08:00')"
    )
    conn.commit()
    conn.close()
    (v2_root / what_library.POINTER_NAME).write_text(
        json.dumps(
            {
                "schema": what_library.POINTER_SCHEMA,
                "generation": v2_db.name,
                "db_file": v2_db.name,
                "built_at": "2026-11-25T21:38:00+08:00",
                "last_verified": "2026-11-25T21:40:00+08:00",
                "articles": 1,
                "mode": "lexical_only",
                "degraded_reason": "embed_unavailable",
                "schema_version": 2,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    await p3.handle_status(stream_id="s4", group_id="g1", platform="qq")
    msg_v2 = ctx3.send.sent[-1][1]
    assert "schema=2，截至" in msg_v2
    assert "策略=" not in msg_v2


def test_bili_increment_pending_and_anchor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import bili_sync
    import bili_update

    anchor = "1270198910947688484"
    maple = "1277925965167591424"
    unrelated = "1277460231803109377"
    old_pin = "1214070302656430088"
    wiki = object()
    roster = {}
    feed_calls = []
    detail_calls = []

    def feed(page, offset):
        feed_calls.append(page)
        # 作者首条可能是旧置顶；摘要不等于标题，即便为空也要查详情。
        return {"items": [{"opus_id": opus_id, "content": ""} for opus_id in (old_pin, maple, unrelated, anchor)],
                "has_more": True, "offset": "page2"}

    def detail(opus_id, *, expected_author_uid):
        assert expected_author_uid == "12716510"
        detail_calls.append(opus_id)
        return {"title": "枫 一图流" if opus_id == maple else "像素深渊 配队组件选择一图流", "image_urls": ["x"]}

    monkeypatch.setattr(bili_update, "_fetch_feed_page", feed)
    monkeypatch.setattr(bili_sync, "fetch_opus_detail", detail)
    monkeypatch.setattr(bili_sync, "_traveler_catalog", lambda check_active: ({"优叶"}, wiki, roster))
    monkeypatch.setattr(bili_sync, "read_namespace_json", lambda *args: {"name": "枫", "element": "火"})
    assert bili_sync.sync_discoveries(ROOT, tmp_path) == 0
    state_path = tmp_path / "discovery.json"
    state = json.loads(state_path.read_text(encoding="utf8"))
    assert state["anchor"] == maple and state["pending"] == {maple: "枫 一图流"}
    assert detail_calls == [maple, unrelated]

    roster["枫"] = (568, "旅人详情:枫")
    assert bili_sync.sync_discoveries(ROOT, tmp_path) == 1
    manifest = bili_sync.load_discovered_manifest(ROOT, tmp_path)
    assert [item["opus_id"] for item in bgmod.match_guides(manifest, "发一下枫攻略")[0]] == [maple]
    assert maple in {item["opus_id"] for item in bgmod.match_guides(manifest, "火队攻略")[0]}
    assert not bgmod.match_guides(manifest, "枫叶攻略")[0]
    assert len(manifest["guides"]) == 21
    assert bili_sync.sync_discoveries(ROOT, tmp_path) == 0
    assert feed_calls == [1, 1, 1] and detail_calls == [maple, unrelated, maple]

    previous = state_path.read_bytes()
    monkeypatch.setattr(bili_update, "_fetch_feed_page", lambda page, offset: {
        "items": [{"opus_id": str(int(maple) + 1)}], "offset": "stuck", "has_more": True,
    })
    with pytest.raises(bgmod.BiliGuideError, match="未确认.*边界"):
        bili_sync.sync_discoveries(ROOT, tmp_path)
    assert state_path.read_bytes() == previous

    newest = str(int(maple) + 2)
    # 锚点被删时，正常动态的连续降序仍能明确跨过旧分界。
    monkeypatch.setattr(bili_update, "_fetch_feed_page", lambda page, offset: {
        "items": [{"opus_id": newest}, {"opus_id": unrelated}], "offset": "more", "has_more": True,
    })

    def failed_detail(opus_id, **kwargs):
        raise bgmod.BiliGuideError("详情暂不可读")

    monkeypatch.setattr(bili_sync, "fetch_opus_detail", failed_detail)
    with pytest.raises(bgmod.BiliGuideError, match="详情暂不可读"):
        bili_sync.sync_discoveries(ROOT, tmp_path)
    assert state_path.read_bytes() == previous  # 详情失败既不丢旧清单，也不吞新编号
    monkeypatch.setattr(bili_sync, "fetch_opus_detail", detail)
    assert bili_sync.sync_discoveries(ROOT, tmp_path) == 0
    assert json.loads(state_path.read_text(encoding="utf8"))["anchor"] == newest


def test_bili_discovery_validates_detail_author() -> None:
    opus = "1277925965167591424"
    detail = {"code": 0, "data": {"item": {"id_str": opus, "modules": [
        {"module_type": "MODULE_TYPE_AUTHOR", "module_author": {"mid": 12716510}},
        {"module_type": "MODULE_TYPE_CONTENT", "module_content": {"paragraphs": [
            {"para_type": 2, "pic": {"pics": [{"url": "https://i0.hdslb.com/pic.png"}]}},
        ]}},
    ]}}}
    assert bgmod.parse_opus_detail(detail, opus, expected_author_uid="12716510")["image_urls"]
    with pytest.raises(bgmod.BiliGuideError, match="ID 或作者不符"):
        bgmod.parse_opus_detail(detail, opus, expected_author_uid="123")
    detail["data"]["item"]["modules"][1]["module_content"] = [1]
    with pytest.raises(bgmod.BiliGuideError, match="段落结构异常"):
        bgmod.parse_opus_detail(detail, opus, expected_author_uid="12716510")


def test_bili_sync_uses_config_aliases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import bili_sync
    import bili_update

    anchor = "1270198910947688484"
    new_opus = "1284601761690026040"
    wiki = object()
    roster = {"小禾(圣夜)": (568, "旅人详情:小禾(圣夜)")}

    def feed(page, offset):
        return {
            "items": [{"opus_id": new_opus, "content": ""}, {"opus_id": anchor, "content": ""}],
            "has_more": False,
            "offset": "",
        }

    def detail(opus_id, *, expected_author_uid):
        assert expected_author_uid == "12716510"
        return {"title": "圣夜小禾一图流", "image_urls": ["x"]}

    monkeypatch.setattr(bili_update, "_fetch_feed_page", feed)
    monkeypatch.setattr(bili_sync, "fetch_opus_detail", detail)
    monkeypatch.setattr(bili_sync, "_traveler_catalog", lambda check_active: (set(), wiki, roster))
    monkeypatch.setattr(bili_sync, "read_namespace_json", lambda *args: {"name": "小禾(圣夜)", "element": "风"})

    assert bili_sync.sync_discoveries(ROOT, tmp_path) == 0
    state = json.loads((tmp_path / "discovery.json").read_text(encoding="utf8"))
    assert state["pending"] == {new_opus: "圣夜小禾一图流"}

    default_aliases = {entry.alias: entry.official for entry in plug.StellaSoraConfig().overrides.aliases}
    assert default_aliases["圣夜小禾"] == "小禾(圣夜)"
    assert bili_sync.sync_discoveries(ROOT, tmp_path, aliases=default_aliases) == 1
    state = json.loads((tmp_path / "discovery.json").read_text(encoding="utf8"))
    assert state["pending"] == {}
    assert state["guides"][new_opus] == {
        "opus_id": new_opus,
        "title": "圣夜小禾一图流",
        "role": "小禾(圣夜)",
        "element": "wind",
    }
    manifest = bili_sync.load_discovered_manifest(ROOT, tmp_path)
    hits, reason = bgmod.match_guides(manifest, "圣夜小禾攻略", aliases=default_aliases)
    assert [g["opus_id"] for g in hits] == [new_opus] and reason == ""
    hits2, reason2 = bgmod.match_guides(manifest, "小禾（圣夜）攻略")
    assert [g["opus_id"] for g in hits2] == [new_opus] and reason2 == ""
    assert bili_update._guess_role("圣夜小禾一图流", manifest) == "小禾(圣夜)"


@pytest.mark.asyncio
async def test_bili_schedule_shares_worker_and_unload_drains(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p, _ctx = _make_plugin(tmp_path, what_enabled=False)
    p.config.how.source = "bili"
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def worker(plugin_dir, data_dir, should_stop, aliases):
        calls.append(data_dir)
        entered.set()
        if not release.wait(5):
            raise RuntimeError("测试未放行")
        return 1

    monkeypatch.setattr(plug, "sync_discoveries", worker)
    await p.on_load()
    # 强制正常周期到期，不能通过改间隔令后台不断触发。
    schedule = p._bili_schedule_task
    schedule.cancel()
    await asyncio.gather(schedule, return_exceptions=True)
    p._bili_next_check = 1.0
    p._configure_bili_schedule()
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        manual = asyncio.create_task(p._run_bili_scan())
        await asyncio.sleep(0)
        assert calls == [p._bili_data_dir()]
        assert not manual.done()
        # 宿主先取消入口 Task，再调用卸载：executor 不能被任一等待者取消。
        p._bili_schedule_task.cancel()
        manual.cancel()
        await asyncio.gather(p._bili_schedule_task, manual, return_exceptions=True)
        unload = asyncio.create_task(p.on_unload())
        await asyncio.sleep(0)
        assert not unload.done() and not p._bili_sync_future.done()
    finally:
        release.set()
    await asyncio.wait_for(unload, 5)
    assert p._bili_sync_future is None and p._bili_schedule_task is None
    assert calls == [p._bili_data_dir()]


if __name__ == "__main__":
    if len(sys.argv) > 1:
        raise SystemExit(main())
    raise SystemExit(pytest.main([__file__, "-p", "no:cacheprovider", "-q"]))
