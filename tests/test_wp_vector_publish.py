# -*- coding: utf-8 -*-
"""WP5 验收测试：向量发布安全／回执、FAISS staging 校验、取消租约生命周期与 /st_status 策略呈现。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple
import asyncio
import hashlib
import json
import sqlite3
import sys
import threading
import urllib.parse

from maibot_sdk.context import PluginContext, PluginPaths
import faiss  # type: ignore
import numpy as np
import pytest

_ROOT = Path(__file__).resolve().parents[1]
_TOOLS = _ROOT / "tools"
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import plugin as plug  # noqa: E402
import what_cards  # noqa: E402
import what_db  # noqa: E402
import what_embed  # noqa: E402
import what_library  # noqa: E402
import what_source_policy  # noqa: E402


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


def _good_embed_fn(dim: int = 4, model_name: str = "qwen3-emb") -> Callable[..., Any]:
    resolved_model = model_name

    async def _embed(
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "",
        model: str = "",
        model_name: str = "",
        max_concurrent: Optional[int] = None,
    ) -> Dict[str, Any]:
        del task_name, model, model_name, max_concurrent
        if text is not None:
            vec = [0.0] * dim
            vec[0] = 1.0
            return {"success": True, "embedding": vec, "model_name": resolved_model}
        res = []
        for idx, _t in enumerate(texts or []):
            vec = [0.0] * dim
            vec[idx % dim] = 1.0
            vec[(idx + 1) % dim] = 0.5
            res.append({"embedding": vec, "model_name": resolved_model})
        return {"success": True, "results": res}

    return _embed


# ---------------------------------------------------------------- 1. validate_staging_faiss 边界


def test_validate_staging_faiss_all_boundaries(tmp_path: Path) -> None:
    dim = 4
    # 1) 不存在文件
    with pytest.raises(ValueError, match="不存在"):
        what_embed.validate_staging_faiss(tmp_path / "missing.faiss", expected_ids={1, 2}, expected_dim=dim)

    # 2) 空文件
    empty_file = tmp_path / "empty.faiss"
    empty_file.write_bytes(b"")
    with pytest.raises(ValueError, match="空文件"):
        what_embed.validate_staging_faiss(empty_file, expected_ids={1, 2}, expected_dim=dim)

    # 3) 非 FAISS 文件
    bad_file = tmp_path / "corrupt.faiss"
    bad_file.write_bytes(b"not a valid faiss index at all")
    with pytest.raises(ValueError, match="读取失败"):
        what_embed.validate_staging_faiss(bad_file, expected_ids={1, 2}, expected_dim=dim)

    # 4) 无 id_map 的裸 IndexFlatIP
    bare_path = tmp_path / "bare.faiss"
    bare = faiss.IndexFlatIP(dim)
    bare.add(np.eye(2, dim, dtype=np.float32))
    faiss.write_index(bare, str(bare_path))
    with pytest.raises(ValueError, match="id_map"):
        what_embed.validate_staging_faiss(bare_path, expected_ids={0, 1}, expected_dim=dim)

    # 5) 重复 ID
    dup_path = tmp_path / "dup.faiss"
    dup_idx = faiss.IndexIDMap2(faiss.IndexFlatIP(dim))
    dup_idx.add_with_ids(np.eye(2, dim, dtype=np.float32), np.asarray([10, 10], dtype=np.int64))
    faiss.write_index(dup_idx, str(dup_path))
    with pytest.raises(ValueError, match="重复 ID"):
        what_embed.validate_staging_faiss(dup_path, expected_ids={10}, expected_dim=dim)

    # 6) 合法 IndexIDMap2，测试：同数异集合、缺 ID、多 ID、维度不符、合法通过
    good_path = tmp_path / "good.faiss"
    good_idx = faiss.IndexIDMap2(faiss.IndexFlatIP(dim))
    good_idx.add_with_ids(np.eye(2, dim, dtype=np.float32), np.asarray([101, 102], dtype=np.int64))
    faiss.write_index(good_idx, str(good_path))

    # 同数异集合 {101, 103} vs {101, 102}
    with pytest.raises(ValueError, match="ID 集合"):
        what_embed.validate_staging_faiss(good_path, expected_ids={101, 103}, expected_dim=dim)

    # 缺 ID（索引只有 {101, 102}，期望 {101, 102, 103}）
    with pytest.raises(ValueError, match="ID 集合"):
        what_embed.validate_staging_faiss(good_path, expected_ids={101, 102, 103}, expected_dim=dim)

    # 多 ID（索引有 {101, 102}，期望 {101}）
    with pytest.raises(ValueError, match="ID 集合"):
        what_embed.validate_staging_faiss(good_path, expected_ids={101}, expected_dim=dim)

    # 维度不符
    with pytest.raises(ValueError, match="维度不匹配"):
        what_embed.validate_staging_faiss(good_path, expected_ids={101, 102}, expected_dim=8)

    # 非法 expected_dim
    with pytest.raises(ValueError, match="正整数"):
        what_embed.validate_staging_faiss(good_path, expected_ids={101, 102}, expected_dim=0)

    # 合法通过
    what_embed.validate_staging_faiss(good_path, expected_ids=[102, 101], expected_dim=dim)


# ---------------------------------------------------------------- 2. build_faiss_for_staging failure_code & 脱敏


@pytest.mark.asyncio
async def test_build_faiss_failure_codes_and_sanitization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    items = [
        (1, what_cards.chunk_hash_of("文本A-唯一标识问句"), "文本A-唯一标识问句"),
        (2, what_cards.chunk_hash_of("文本B-唯一标识内容"), "文本B-唯一标识内容"),
    ]
    staging = tmp_path / "staging"

    # 1) 合法环境缺失：failure_code=None
    out_no_fn = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r1", staging_dir=staging, rag_items=items, embed_fn=None
    )
    assert out_no_fn.mode == "lexical_only"
    assert out_no_fn.degraded_reason == "embed_unavailable"
    assert out_no_fn.failure_code is None

    out_empty = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r2", staging_dir=staging, rag_items=[], embed_fn=_good_embed_fn()
    )
    assert out_empty.mode == "lexical_only"
    assert out_empty.degraded_reason == "empty_rag_chunks"
    assert out_empty.failure_code is None

    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "numpy", None)
        out_nonp = await what_embed.build_faiss_for_staging(
            root=tmp_path / "r3", staging_dir=staging, rag_items=items, embed_fn=_good_embed_fn()
        )
    assert out_nonp.mode == "lexical_only"
    assert out_nonp.degraded_reason == "numpy_unavailable"
    assert out_nonp.failure_code is None

    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "faiss", None)
        out_nofaiss = await what_embed.build_faiss_for_staging(
            root=tmp_path / "r4", staging_dir=staging, rag_items=items, embed_fn=_good_embed_fn()
        )
    assert out_nofaiss.mode == "lexical_only"
    assert out_nofaiss.degraded_reason == "faiss_unavailable"
    assert out_nofaiss.failure_code is None

    # 2) SDK 信封 {success: False, error: ...}（普通错误 & 凭据/长正文脱敏 & 不可靠 4290 不误判为 429）
    long_body = "模型正文内容" * 40

    async def embed_sdk_fail(
        text=None, texts=None, task_name="", model="", model_name="", max_concurrent=None
    ):
        return {
            "success": False,
            "error": f"port 4290 Bearer sk-secret-abc123 api_key=MYKEY token=TOK999 {items[0][2]} {long_body}",
        }

    out_sdk = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r5", staging_dir=staging, rag_items=items, embed_fn=embed_sdk_fail
    )
    assert out_sdk.mode == "lexical_only"
    assert out_sdk.failure_code == "embed_failed"
    assert out_sdk.faiss_staging_path is None
    reason_sdk = out_sdk.degraded_reason or ""
    assert "sk-secret-abc123" not in reason_sdk
    assert "MYKEY" not in reason_sdk
    assert "TOK999" not in reason_sdk
    assert "唯一标识问句" not in reason_sdk
    assert len(reason_sdk) < 150

    # 3) 超时：异常 TimeoutError & 信封包含 timeout
    async def embed_timeout_exc(
        text=None, texts=None, task_name="", model="", model_name="", max_concurrent=None
    ):
        raise asyncio.TimeoutError("rpc timed out")

    out_to1 = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r6", staging_dir=staging, rag_items=items, embed_fn=embed_timeout_exc
    )
    assert out_to1.failure_code == "embed_timeout"
    assert out_to1.faiss_staging_path is None

    async def embed_batch_timeout_env(
        text=None, texts=None, task_name="", model="", model_name="", max_concurrent=None
    ):
        if text is not None:
            return {"success": True, "embedding": [1.0, 0.0, 0.0, 0.0], "model_name": "m1"}
        return {"success": False, "error": "upstream request timeout after 30s"}

    out_to2 = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r7", staging_dir=staging, rag_items=items, embed_fn=embed_batch_timeout_env
    )
    assert out_to2.failure_code == "embed_timeout"
    assert out_to2.faiss_staging_path is None

    # 4) 429 / rate_limit
    async def embed_429(
        text=None, texts=None, task_name="", model="", model_name="", max_concurrent=None
    ):
        if text is not None:
            return {"success": True, "embedding": [1.0, 0.0, 0.0, 0.0], "model_name": "m1"}
        return {"success": False, "error": "HTTP 429 rate_limit_exceeded token=secret429"}

    out_429 = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r8", staging_dir=staging, rag_items=items, embed_fn=embed_429
    )
    assert out_429.failure_code == "embed_rate_limited"
    assert "secret429" not in (out_429.degraded_reason or "")
    assert out_429.faiss_staging_path is None

    # 5) 模型漂移 / 缺模型名
    async def embed_probe_no_model(
        text=None, texts=None, task_name="", model="", model_name="", max_concurrent=None
    ):
        return {"success": True, "embedding": [1.0, 0.0, 0.0, 0.0]}

    out_pnom = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r9", staging_dir=staging, rag_items=items, embed_fn=embed_probe_no_model
    )
    assert out_pnom.failure_code == "embed_model_drift"

    async def embed_drift(
        text=None, texts=None, task_name="", model="", model_name="", max_concurrent=None
    ):
        if text is not None:
            return {"success": True, "embedding": [1.0, 0.0, 0.0, 0.0], "model_name": "m1"}
        return {"success": True, "results": [{"embedding": [0.0, 1.0, 0.0, 0.0], "model_name": "m2"}]}

    out_drift = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r10", staging_dir=staging, rag_items=items, embed_fn=embed_drift
    )
    assert out_drift.failure_code == "embed_model_drift"

    # 6) 非法向量 / 零模 / NaN / 错维 / 条数不符
    async def embed_nan(
        text=None, texts=None, task_name="", model="", model_name="", max_concurrent=None
    ):
        if text is not None:
            return {"success": True, "embedding": [1.0, 0.0, 0.0, 0.0], "model_name": "m1"}
        return {"success": True, "results": [{"embedding": [float("nan"), 0.0, 0.0, 0.0], "model_name": "m1"}]}

    out_nan = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r11", staging_dir=staging, rag_items=items, embed_fn=embed_nan
    )
    assert out_nan.failure_code == "embed_invalid"
    assert out_nan.faiss_staging_path is None

    async def embed_wrong_dim(
        text=None, texts=None, task_name="", model="", model_name="", max_concurrent=None
    ):
        if text is not None:
            return {"success": True, "embedding": [1.0, 0.0, 0.0, 0.0], "model_name": "m1"}
        return {"success": True, "results": [{"embedding": [1.0, 0.0], "model_name": "m1"}]}

    out_wdim = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r12", staging_dir=staging, rag_items=items, embed_fn=embed_wrong_dim
    )
    assert out_wdim.failure_code == "embed_invalid"

    async def embed_bad_count(
        text=None, texts=None, task_name="", model="", model_name="", max_concurrent=None
    ):
        if text is not None:
            return {"success": True, "embedding": [1.0, 0.0, 0.0, 0.0], "model_name": "m1"}
        return {"success": True, "results": []}

    out_bcount = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r13", staging_dir=staging, rag_items=items, embed_fn=embed_bad_count
    )
    assert out_bcount.failure_code == "embed_invalid"

    # 7) 缓存 SQLite 写失败 -> embed_cache_write_failed
    with monkeypatch.context() as mp:
        def boom_upsert(*_a, **_kw):
            raise sqlite3.OperationalError("database is locked")

        mp.setattr(what_embed, "_upsert_chunk_vecs", boom_upsert)
        out_cache_err = await what_embed.build_faiss_for_staging(
            root=tmp_path / "r14", staging_dir=staging, rag_items=items, embed_fn=_good_embed_fn()
        )
    assert out_cache_err.failure_code == "embed_cache_write_failed"
    assert out_cache_err.faiss_staging_path is None

    # 8) 自检失败 -> faiss_invalid 且清理临时 .faiss 文件
    staging_fail = tmp_path / "staging_faiss_fail"
    with monkeypatch.context() as mp:
        def bad_validate(*_a, **_kw):
            raise ValueError("injected faiss mismatch")

        mp.setattr(what_embed, "validate_staging_faiss", bad_validate)
        out_fval = await what_embed.build_faiss_for_staging(
            root=tmp_path / "r15", staging_dir=staging_fail, rag_items=items, embed_fn=_good_embed_fn()
        )
    assert out_fval.failure_code == "faiss_invalid"
    assert out_fval.faiss_staging_path is None
    assert list(staging_fail.glob("*.faiss")) == []

    # 9) 取消 -> cancelled
    ev = threading.Event()
    ev.set()
    out_cancel = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r16", staging_dir=staging, rag_items=items, embed_fn=_good_embed_fn(), stop_event=ev
    )
    assert out_cancel.failure_code == "cancelled"
    assert out_cancel.faiss_staging_path is None

    # 10) 正常 hybrid 成功并通过真实 validate_staging_faiss
    staging_ok = tmp_path / "staging_ok"
    out_ok = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r17", staging_dir=staging_ok, rag_items=items, embed_fn=_good_embed_fn()
    )
    assert out_ok.mode == "hybrid"
    assert out_ok.failure_code is None
    assert out_ok.faiss_staging_path is not None
    assert out_ok.faiss_staging_path.is_file()
    what_embed.validate_staging_faiss(out_ok.faiss_staging_path, expected_ids={1, 2}, expected_dim=4)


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
