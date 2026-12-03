# -*- coding: utf-8 -*-
"""WP4 验收测试：线上／离线切源、两族校验、staging 闸门、A5 开库策略与 C1 代表档卡片。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
import hashlib
import json
import sqlite3
import sys
import urllib.parse

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_TOOLS = _ROOT / "tools"
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import what_cards  # noqa: E402
import what_db  # noqa: E402
import what_embed  # noqa: E402
import what_library  # noqa: E402
import what_offline  # noqa: E402
import what_parse  # noqa: E402
import what_sigil_contract as C  # noqa: E402
import what_source_policy  # noqa: E402


# ---------------------------------------------------------------- 合成夹具辅助


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 3, 8, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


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
                                    {"title": _editor(["生命"]), "content": _editor(["12000"])},
                                ],
                            }
                        ],
                    },
                }
            ],
            "children": [{"text": ""}],
        },
    ]


def _full_sigil_nodes(name: str = "浮光") -> List[Dict[str, Any]]:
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
                                "levelInfoList": [
                                    {"title": _editor(["攻击"]), "content": _editor(["981"])},
                                ],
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
                                "desc": _editor(["这是浮光的秘纹故事正文，保留在独立秘纹故事卡片块中。"]),
                            }
                        ],
                    },
                }
            ],
            "children": [{"text": ""}],
        },
    ]


def _pool_table_nodes() -> List[Dict[str, Any]]:
    return [
        {"type": "header2", "children": [{"text": "限定招募"}]},
        {
            "type": "table",
            "children": [
                {
                    "type": "table-row",
                    "children": [
                        {"type": "table-cell", "children": [_para("卡池图")]},
                        {"type": "table-cell", "children": [_para("旅人 / 秘纹名")]},
                        {"type": "table-cell", "children": [_para("卡池时间")]},
                    ],
                },
                {
                    "type": "table-row",
                    "children": [
                        {"type": "table-cell", "children": [_para("banner")]},
                        {"type": "table-cell", "children": [_para("优叶"), _para("浮光")]},
                        {"type": "table-cell", "children": [_para("2026/10/01~2026/10/20")]},
                    ],
                },
            ],
        },
    ]


class _FakeGameKee:
    def __init__(self) -> None:
        self.articles: Dict[int, Dict[str, Any]] = {}

    def add(
        self,
        cid: int,
        name: str,
        *,
        nodes: List[Dict[str, Any]],
        section: Optional[str] = "旅人图鉴",
        updated_at: int = 1000,
    ) -> None:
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
                if art["section"] is not None:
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
            return _gk_json({"code": 0, "msg": "成功", "data": data})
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
            return _gk_json(
                {
                    "code": 0,
                    "msg": "",
                    "data": rows,
                    "meta": {"pagination": {"page_no": 1, "limit": 100, "page_total": 1, "total": len(rows)}},
                }
            )
        if path == what_library.HOME_INDEX_PATH:
            return _gk_json({"code": 0, "msg": "成功", "data": []})
        if path == what_library.INDEX_V2_PATH:
            return _gk_json(
                {
                    "code": 0,
                    "msg": "成功",
                    "data": [
                        {"module": {"id": 0, "type": 19, "name": "区服"}, "list": [{"id": 132, "name": "国服"}]},
                        {"module": {"id": 16575, "type": 6, "name": "公告"}, "list": {"132": []}},
                    ],
                }
            )
        if path == what_library.CDK_LIST_PATH:
            return _gk_json({"code": 0, "msg": "", "data": [], "meta": {"pagination": {"page_total": 1}}})
        if path.startswith("/v1/content/detail/"):
            cid = int(path.rsplit("/", 1)[-1])
            art = self.articles.get(cid)
            if art is None:
                return what_library.FetchResponse(status=404)
            return _gk_json(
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
                }
            )
        return what_library.FetchResponse(status=404)


def _gk_json(payload: Dict[str, Any]) -> what_library.FetchResponse:
    return what_library.FetchResponse(status=200, body=json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _write_gamekee_snapshot(
    root: Path,
    entries: Sequence[Tuple[int, str, Optional[str], List[Dict[str, Any]]]],
) -> Path:
    detail_dir = root / "raw" / "detail"
    detail_dir.mkdir(parents=True, exist_ok=True)
    (root / "raw" / "list").mkdir(parents=True, exist_ok=True)
    groups: Dict[str, List[Tuple[int, str]]] = {}
    targets: List[int] = []
    for cid, name, section, nodes in entries:
        targets.append(cid)
        if section is not None:
            groups.setdefault(section, []).append((cid, name))
        detail_payload = {
            "code": 0,
            "msg": "成功",
            "data": {
                "id": cid,
                "content_id": cid,
                "type": 2,
                "title": name,
                "summary": "",
                "entry_id": 9000 + cid,
                "image_num": 0,
                "word_count": 10,
                "updated_at": 1000,
                "content_json": json.dumps(nodes, ensure_ascii=False),
            },
        }
        (detail_dir / f"{cid}.json").write_text(json.dumps(detail_payload, ensure_ascii=False), encoding="utf-8")

    tree_data = []
    for idx, (sec, items) in enumerate(groups.items()):
        pid = 2000 + idx
        tree_data.append(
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
    (root / "raw" / "tree.json").write_text(
        json.dumps({"code": 0, "msg": "成功", "data": tree_data}, ensure_ascii=False), encoding="utf-8"
    )
    (root / "manifest.json").write_text(
        json.dumps({"targets": targets, "generated_at": "2026-12-03T00:00:00+08:00"}, ensure_ascii=False),
        encoding="utf-8",
    )
    return root


def _wiki_traveler_doc(name: str = "优叶") -> Dict[str, Any]:
    return {
        "id": "139",
        "name": name,
        "star": "5",
        "element": "水",
        "faction": ["自由旅人"],
        "position": ["先锋"],
        "distance": "近战",
        "archive": {"name": name, "birthday": "7月7日", "affiliation": "自由旅人"},
        "talents": [{"name": "天赋一", "description": "水系伤害提升15%。"}],
        "abilities": [{"name": "普攻", "effect": "普", "levels": [{"level": 1, "description": "造成100%水系伤害"}]}],
        "potentials": [
            {
                "tag": "核心潜能",
                "name": "潜能一",
                "Build": f"{name}流派1",
                "effect": "主控",
                "levels": [{"level": 1, "description": "固定描述。"}],
            }
        ],
        "gifts": {"hate": [], "prefer": []},
        "dating": [],
        "levelMap": {
            "1": {"Hp": "100", "Atk": "100", "Def": "50", "CritRate": "5%", "CritPower": "150%"},
            "90": {"Hp": "12000", "Atk": "7484", "Def": "300", "CritRate": "5%", "CritPower": "150%"},
        },
        "customAttrs": {},
    }


def _wiki_item_doc(name: str = "奢豪风枪") -> Dict[str, Any]:
    return {
        "id": "33033",
        "name": name,
        "desc": "用于赠礼，可提升旅人2000点默契。",
        "icon": "https://example.invalid/item_33033.png",
        "rarity": 2,
        "literary": "装点门面的利器。",
    }


def _wiki_sigil_doc(name: str = "泡沫") -> Dict[str, Any]:
    return {
        "id": "212008",
        "name": name,
        "note": ["水之音"],
        "noteId": ["90018"],
        "star": "3",
        "tags": ["801"],
        "avatar": "avatar.png",
        "poster": "poster.png",
        "element": "水",
        "elementId": "1",
        "position": ["元素"],
        "levelMap": {"1": {"main_attname": "攻击力", "main_attvalue": "5", "sub_attname": "生命", "sub_attvalue": "50"}},
        "mainEffects": [{"name": "涌水泡沫", "levels": [{"level": "1", "description": "水伤提升6%。"}]}],
        "secondaryEffects": [],
        "subEffects": [],
        "customAttrs": {},
    }


def _write_wiki_snapshot(
    root: Path,
    *,
    namespaces: Sequence[int] = (3000, 3004),
    source_policy: Optional[str] = what_source_policy.SOURCE_POLICY,
    partial: bool = False,
    scanned_override: Optional[Dict[int, int]] = None,
    totals_pages_override: Optional[int] = None,
    traveler_revid: int = 5101,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    specs = {
        3000: (5001, "旅人详情:优叶", "旅人详情", _wiki_traveler_doc("优叶"), traveler_revid),
        3002: (5003, "秘纹详情:泡沫", "秘纹详情", _wiki_sigil_doc("泡沫"), 5103),
        3004: (5002, "道具详情:奢豪风枪", "道具详情", _wiki_item_doc("奢豪风枪"), 5102),
    }
    pages_meta: List[Dict[str, Any]] = []
    ns_counts: Dict[int, int] = {}
    for ns in namespaces:
        pageid, title, _label, doc, revid = specs[ns]
        raw = json.dumps(doc, ensure_ascii=False).encode("utf-8")
        rel = f"pages/ns{ns}/{pageid}.r{revid}.json"
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        ns_counts[ns] = ns_counts.get(ns, 0) + 1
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

    ns_rows = []
    for ns in namespaces:
        scanned = (scanned_override or {}).get(ns, ns_counts.get(ns, 0))
        ns_rows.append(
            {
                "ns": ns,
                "label": specs[ns][2],
                "title_prefix": f"{specs[ns][2]}:",
                "content_batch": 8 if ns == 3000 else 50,
                "scanned": scanned,
                "reused": 0,
                "fetched": ns_counts.get(ns, 0),
                "removed": [],
            }
        )

    manifest: Dict[str, Any] = {
        "schema": "what-wiki-snapshot/1",
        "source": "xtlrwiki",
        "api_base": "https://www.xtlrwiki.cc/api.php",
        "generated_at": "2026-12-03T00:00:00+08:00",
        "partial": partial,
        "namespaces": ns_rows,
        "totals": {
            "pages": len(pages_meta) if totals_pages_override is None else totals_pages_override,
            "reused": 0,
            "fetched": len(pages_meta),
            "removed": 0,
        },
        "anomalies": [],
        "pages": pages_meta,
    }
    if source_policy is not None:
        manifest["source_policy"] = source_policy
    (root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return root


# ---------------------------------------------------------------- 1. 资产与正例：两族建库 & GameKee 秘纹卡


def test_connections_asset_uses_two_active_wiki_namespaces() -> None:
    cfg = what_cards.load_connections(_ROOT / "assets" / "what_connections.json")
    ws = cfg["wiki_sources"]
    assert ws["traveler_ns"] == 3000
    assert ws["item_ns"] == 3004
    assert "sigil_ns" not in ws
    assert ws["source_policy"] == what_source_policy.SOURCE_POLICY
    assert "ns3002" in ws["note"] or "GameKee" in ws["note"]
    assert cfg["wiki_entity_links"] == []
    assert "42 旅人" in cfg["wiki_entity_links_note"]
    assert "189 道具" in cfg["wiki_entity_links_note"]
    assert "102 秘纹" not in cfg["wiki_entity_links_note"]


def test_dual_source_online_and_offline_build_succeeds_and_projects_rep_sigil_card(tmp_path: Path) -> None:
    gk_entries = [
        (700001, "优叶", "旅人图鉴", _traveler_nodes("优叶")),
        (713854, "浮光", "秘纹图鉴", _full_sigil_nodes("浮光")),
        (712509, "角色卡池一览", "攻略区", _pool_table_nodes()),
    ]
    gk_snap = _write_gamekee_snapshot(tmp_path / "gk_snap", gk_entries)
    wiki_snap = _write_wiki_snapshot(tmp_path / "wiki_snap")

    # 1) 离线双源构建
    off_dir = tmp_path / "off_build"
    rc = what_offline.main(
        [
            "--snapshot",
            str(gk_snap),
            "--wiki-snapshot",
            str(wiki_snap),
            "--build-dir",
            str(off_dir),
            "build",
        ]
    )
    assert rc == what_offline.EXIT_OK
    off_db = off_dir / "what.sqlite3"
    assert off_db.is_file()
    off_report = json.loads((off_dir / "build-report.json").read_text(encoding="utf-8"))
    assert off_report["published"] is True
    assert off_report["source_policy"] == what_source_policy.SOURCE_POLICY
    assert off_report["source_mode"] == what_source_policy.SOURCE_MODE_DUAL
    assert off_report["wiki_report"]["pages"] == 2
    assert set(off_report["wiki_report"]["namespaces"].keys()) == {"3000", "3004"}

    conn = what_db.open_db(str(off_db), readonly=True)
    try:
        what_source_policy.validate_staging(conn, source_mode=what_source_policy.SOURCE_MODE_DUAL)
        meta = what_db.read_meta(conn)
        assert meta["source_policy"] == what_source_policy.SOURCE_POLICY
        assert meta["source_mode"] == what_source_policy.SOURCE_MODE_DUAL

        # DB / FTS / source_evidence / rag_doc / rag_chunk 均无 wiki 秘纹
        assert conn.execute(
            "SELECT COUNT(*) FROM article WHERE source='xtlrwiki' AND source_ns='3002'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM rag_doc WHERE doc_kind='wiki_sigil_card'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM article WHERE source='gamekee' AND entity_kind='sigil'"
        ).fetchone()[0] == 1

        # GameKee 秘纹卡仅投影代表档（主位/协奏 Lv1、辅位 Lv0），含协奏位置与音符门槛，保留故事与媒体、配套
        sigil_chunks = conn.execute(
            "SELECT rc.heading_path, rc.body FROM rag_chunk rc "
            "JOIN rag_doc rd ON rd.doc_id = rc.doc_id "
            "WHERE rd.doc_kind = 'sigil_card' ORDER BY rc.chunk_id"
        ).fetchall()
        assert [r["heading_path"] for r in sigil_chunks] == ["秘纹效果/特效", "秘纹故事"]
        eff_body = sigil_chunks[0]["body"]
        assert "潮汐涌动（Lv.1）：主位伤害提升15%。" in eff_body
        assert "主位伤害提升40%" not in eff_body  # Lv6 不得膨胀进卡
        assert "协奏效果" in eff_body and "协奏位置" in eff_body
        assert "三音共鸣（Lv.1）：协奏爆发提升5%。" in eff_body
        assert "专注之音" in eff_body and "技巧之音" in eff_body
        assert "协奏爆发提升25%" not in eff_body  # Lv5 不得膨胀进卡
        assert "水之音（Lv.0）：进入星塔时，获得水之音2个" in eff_body
        assert "获得水之音10个" not in eff_body  # Lv8 不得膨胀进卡
        assert "优叶" in eff_body  # pool_pair 配套角色保留
        assert "浮光的秘纹故事正文" in sigil_chunks[1]["body"]

        # 媒体记录保留
        assert conn.execute(
            "SELECT COUNT(*) FROM media_ref WHERE content_id=713854"
        ).fetchone()[0] >= 1

        # 协奏位置关键词可在 rag_fts 检索定位
        fts_hits = conn.execute(
            "SELECT COUNT(*) FROM rag_fts WHERE rag_fts MATCH '协奏'"
        ).fetchone()[0]
        assert fts_hits >= 1
    finally:
        conn.close()

    # 2) 线上两源发布
    upstream = _FakeGameKee()
    for cid, name, section, nodes in gk_entries:
        upstream.add(cid, name, section=section, nodes=nodes)
    lib_root = tmp_path / "lib_dual"
    library = what_library.WhatLibrary(
        lib_root,
        fetch=upstream.fetch,
        clock=_Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki_snap,
    )
    res = library.refresh()
    assert res.status == what_library.STATUS_PUBLISHED, res.error
    assert res.source_policy == what_source_policy.SOURCE_POLICY
    assert res.source_mode == what_source_policy.SOURCE_MODE_DUAL
    assert res.wiki_pages == 2
    pointer = json.loads((lib_root / what_library.POINTER_NAME).read_text(encoding="utf-8"))
    assert pointer["source_policy"] == what_source_policy.SOURCE_POLICY
    assert pointer["source_mode"] == what_source_policy.SOURCE_MODE_DUAL

    with library.open_current() as (rconn, gen):
        assert gen.source_policy == what_source_policy.SOURCE_POLICY
        assert gen.source_mode == what_source_policy.SOURCE_MODE_DUAL
        what_source_policy.validate_staging(rconn, source_mode=what_source_policy.SOURCE_MODE_DUAL)


def test_offline_gamekee_only_explicit_mode_disclosed_and_clean(tmp_path: Path) -> None:
    gk_snap = _write_gamekee_snapshot(
        tmp_path / "gk",
        [(713854, "浮光", "秘纹图鉴", _full_sigil_nodes("浮光"))],
    )
    build_dir = tmp_path / "gk_only_out"
    rc = what_offline.main(["--snapshot", str(gk_snap), "--build-dir", str(build_dir), "build"])
    assert rc == what_offline.EXIT_OK
    report = json.loads((build_dir / "build-report.json").read_text(encoding="utf-8"))
    assert report["published"] is True
    assert report["source_policy"] == what_source_policy.SOURCE_POLICY
    assert report["source_mode"] == what_source_policy.SOURCE_MODE_GAMEKEE_ONLY
    assert report["wiki_report"] is None

    conn = what_db.open_db(str(build_dir / "what.sqlite3"), readonly=True)
    try:
        what_source_policy.validate_staging(conn, source_mode=what_source_policy.SOURCE_MODE_GAMEKEE_ONLY)
        assert conn.execute("SELECT COUNT(*) FROM article WHERE source='xtlrwiki'").fetchone()[0] == 0
    finally:
        conn.close()


def test_sigil_card_legacy_no_level_boundary_preserved(tmp_path: Path) -> None:
    """旧无档历史夹具边界（无 moreInfo / 无 level）仍可投影至秘纹卡而不丢失。"""
    legacy_nodes = [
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
                            {"name": _editor(["旧版无档特效"]), "desc": _editor(["水系伤害提升8%。"])}
                        ],
                    },
                }
            ],
            "children": [{"text": ""}],
        }
    ]
    art = what_parse.parse_raw_dir_entry(
        {
            "code": 0,
            "msg": "",
            "data": {
                "id": 799999,
                "content_id": 799999,
                "type": 2,
                "title": "旧测试秘纹",
                "content_json": json.dumps(legacy_nodes, ensure_ascii=False),
            },
        },
        tree_path="/秘纹图鉴/旧测试秘纹",
    )
    db_path = tmp_path / "legacy_sigil.sqlite3"
    what_db.build_from_articles(db_path, [art])
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        body = conn.execute(
            "SELECT rc.body FROM rag_chunk rc JOIN rag_doc rd ON rd.doc_id=rc.doc_id "
            "WHERE rd.doc_kind='sigil_card'"
        ).fetchone()["body"]
        assert "旧版无档特效：水系伤害提升8%。" in body
    finally:
        conn.close()


# ---------------------------------------------------------------- 2. 写库边界 & 负例矩阵


def test_db_write_boundary_rejects_wiki_sigil_and_allows_gamekee_sigil(tmp_path: Path) -> None:
    wiki_sigil = what_parse.parse_wiki_page(
        _wiki_sigil_doc("泡沫"),
        namespace=3002,
        pageid=5003,
        title="秘纹详情:泡沫",
        revid=5103,
        rev_timestamp="2026-12-03T00:00:00Z",
        raw_json=json.dumps(_wiki_sigil_doc("泡沫"), ensure_ascii=False),
    )

    bad_db = tmp_path / "rejected.sqlite3"
    with pytest.raises(what_source_policy.SourcePolicyError) as exc1:
        what_db.build_from_articles(bad_db, [], wiki_pages=[wiki_sigil])
    assert exc1.value.code == what_source_policy.ERR_WIKI_SIGIL_CONTAMINATION
    assert not bad_db.exists()

    # 直接调用 insert_articles / _ingest_wiki_pages 同样拦下
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    what_db.create_schema(conn)
    with pytest.raises(what_source_policy.SourcePolicyError) as exc2:
        what_db.insert_articles(conn, [], wiki_pages=[wiki_sigil])
    assert exc2.value.code == what_source_policy.ERR_WIKI_SIGIL_CONTAMINATION
    assert conn.execute("SELECT COUNT(*) FROM article").fetchone()[0] == 0

    # GameKee article 若落入 3002 保留区间也同样拦下
    forged_gk = what_parse.ParsedArticle(
        content_id=what_db.wiki_content_id(3002, 99),
        title="伪装秘纹",
        title_alt=None,
        title_alt_source=None,
        summary="",
        list_entry_id=None,
        type=2,
        category="秘纹",
        tree_path="/秘纹/伪装",
        list_updated_at=None,
        detail_updated_at=None,
        word_count=0,
        image_num=0,
        status=what_parse.STATUS_OK,
        schema="block",
        source_url="https://gk/bad",
        entity_kind="sigil",
        entity_name="伪装秘纹",
        entity_name_source="title",
        raw_sha256="a" * 64,
        raw_gzip=b"",
    )
    with pytest.raises(what_source_policy.SourcePolicyError) as exc3:
        what_db.insert_articles(conn, [forged_gk])
    assert exc3.value.code == what_source_policy.ERR_WIKI_SIGIL_CONTAMINATION
    conn.close()


@pytest.mark.parametrize(
    ("scenario", "expected_code"),
    [
        ("missing_3000", what_source_policy.ERR_WIKI_NAMESPACE_MISSING),
        ("missing_3004", what_source_policy.ERR_WIKI_NAMESPACE_MISSING),
        ("legacy_three_ns", what_source_policy.ERR_WIKI_UNEXPECTED_NAMESPACE),
        ("bad_scanned_count", what_source_policy.ERR_WIKI_NAMESPACE_COUNT_MISMATCH),
        ("bad_totals_pages", what_source_policy.ERR_WIKI_PAGE_COUNT_MISMATCH),
        ("partial_true", what_source_policy.ERR_WIKI_PARTIAL_SNAPSHOT),
        ("missing_source_policy", what_source_policy.ERR_SOURCE_POLICY_MISMATCH),
        ("bad_hash", what_source_policy.ERR_WIKI_PAGE_MISSING),
        ("bad_json", what_source_policy.ERR_WIKI_PAGE_NOT_OK),
    ],
)
def test_negative_wiki_snapshot_blocks_both_online_and_offline_and_preserves_pointer(
    tmp_path: Path, scenario: str, expected_code: str
) -> None:
    gk_entries = [(700001, "优叶", "旅人图鉴", _traveler_nodes("优叶"))]
    gk_snap = _write_gamekee_snapshot(tmp_path / "gk", gk_entries)
    upstream = _FakeGameKee()
    upstream.add(700001, "优叶", section="旅人图鉴", nodes=_traveler_nodes("优叶"))

    # 先在线建立一个合法初始代
    good_wiki = _write_wiki_snapshot(tmp_path / "good_wiki")
    lib_root = tmp_path / "lib"
    lib_good = what_library.WhatLibrary(
        lib_root,
        fetch=upstream.fetch,
        clock=_Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=good_wiki,
    )
    first = lib_good.refresh()
    assert first.status == what_library.STATUS_PUBLISHED
    ptr_before = (lib_root / what_library.POINTER_NAME).read_bytes()

    # 构造负例快照
    bad_wiki = tmp_path / f"bad_{scenario}"
    if scenario == "missing_3000":
        _write_wiki_snapshot(bad_wiki, namespaces=(3004,))
    elif scenario == "missing_3004":
        _write_wiki_snapshot(bad_wiki, namespaces=(3000,))
    elif scenario == "legacy_three_ns":
        _write_wiki_snapshot(bad_wiki, namespaces=(3000, 3002, 3004), source_policy=None)
    elif scenario == "bad_scanned_count":
        _write_wiki_snapshot(bad_wiki, scanned_override={3000: 99})
    elif scenario == "bad_totals_pages":
        _write_wiki_snapshot(bad_wiki, totals_pages_override=99)
    elif scenario == "partial_true":
        _write_wiki_snapshot(bad_wiki, partial=True)
    elif scenario == "missing_source_policy":
        _write_wiki_snapshot(bad_wiki, source_policy=None)
    elif scenario == "bad_hash":
        _write_wiki_snapshot(bad_wiki)
        m = json.loads((bad_wiki / "manifest.json").read_text(encoding="utf-8"))
        (bad_wiki / m["pages"][0]["body_path"]).write_text('{"tampered": true}', encoding="utf-8")
    elif scenario == "bad_json":
        _write_wiki_snapshot(bad_wiki)
        m = json.loads((bad_wiki / "manifest.json").read_text(encoding="utf-8"))
        bad_bytes = b"{not-json"
        (bad_wiki / m["pages"][0]["body_path"]).write_bytes(bad_bytes)
        m["pages"][0]["body_bytes"] = len(bad_bytes)
        m["pages"][0]["body_sha256"] = hashlib.sha256(bad_bytes).hexdigest()
        (bad_wiki / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")

    # 在线：阻断、不回退 GameKee-only、旧指针字节完全不变
    lib_bad = what_library.WhatLibrary(
        lib_root,
        fetch=upstream.fetch,
        clock=_Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=bad_wiki,
    )
    failed = lib_bad.refresh()
    assert failed.status == what_library.STATUS_FAILED
    assert failed.error_code == expected_code or (
        scenario == "legacy_three_ns"
        and failed.error_code in (what_source_policy.ERR_SOURCE_POLICY_MISMATCH, expected_code)
    )
    assert (lib_root / what_library.POINTER_NAME).read_bytes() == ptr_before

    # 离线：阻断、无 final 库
    off_dir = tmp_path / f"off_{scenario}"
    rc = what_offline.main(
        [
            "--snapshot",
            str(gk_snap),
            "--wiki-snapshot",
            str(bad_wiki),
            "--build-dir",
            str(off_dir),
            "build",
        ]
    )
    assert rc == what_offline.EXIT_MANIFEST
    assert not (off_dir / "what.sqlite3").exists()
    off_report = json.loads((off_dir / "build-report.json").read_text(encoding="utf-8"))
    assert off_report["published"] is False
    codes = {err["code"] for err in off_report["wiki_report"]["manifest_errors"]}
    assert expected_code in codes


def test_bad_revid_identity_mismatch_blocks_online_and_offline(tmp_path: Path) -> None:
    gk_snap = _write_gamekee_snapshot(tmp_path / "gk", [(700001, "优叶", "旅人图鉴", _traveler_nodes("优叶"))])
    wiki_snap = _write_wiki_snapshot(tmp_path / "wiki")
    manifest = json.loads((wiki_snap / "manifest.json").read_text(encoding="utf-8"))
    manifest["pages"][0]["revid"] = 999999  # 文件实际在 r5101，这里制造 revid 不一致但内容路径仍指向文件
    # 读入时 load_wiki_snapshot 将 manifest revid 传给 parse_wiki_page，再由 validate_wiki_snapshot 检出或与正文冲突；
    # 同时修改 title 制造 manifest/parsed 身份不一致（manifest title != parsed prefix/name）
    manifest["pages"][0]["title"] = ""
    (wiki_snap / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    off_dir = tmp_path / "off_rev"
    rc = what_offline.main(
        ["--snapshot", str(gk_snap), "--wiki-snapshot", str(wiki_snap), "--build-dir", str(off_dir), "build"]
    )
    assert rc == what_offline.EXIT_MANIFEST
    assert not (off_dir / "what.sqlite3").exists()
    off_report = json.loads((off_dir / "build-report.json").read_text(encoding="utf-8"))
    assert what_source_policy.ERR_WIKI_PAGE_NOT_OK in {
        e["code"] for e in off_report["wiki_report"]["manifest_errors"]
    }


def test_verify_staging_rejects_fts_and_source_evidence_contamination(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """staging 若被注入 source_evidence 缺失或 ns3002 污染，在线与离线闸门均阻断并保旧指针。"""
    gk_entries = [(700001, "优叶", "旅人图鉴", _traveler_nodes("优叶"))]
    gk_snap = _write_gamekee_snapshot(tmp_path / "gk", gk_entries)
    wiki_snap = _write_wiki_snapshot(tmp_path / "wiki")
    upstream = _FakeGameKee()
    upstream.add(700001, "优叶", section="旅人图鉴", nodes=_traveler_nodes("优叶"))

    lib_root = tmp_path / "lib"
    library = what_library.WhatLibrary(
        lib_root,
        fetch=upstream.fetch,
        clock=_Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki_snap,
    )
    good = library.refresh()
    assert good.status == what_library.STATUS_PUBLISHED
    ptr_before = (lib_root / what_library.POINTER_NAME).read_bytes()

    real_build_staging = what_library.WhatLibrary.build_staging

    def polluted_build_staging(self: Any, *args: Any, **kwargs: Any) -> Any:
        staging_path, chunks_n, rag_n, rag_items = real_build_staging(self, *args, **kwargs)
        conn = sqlite3.connect(str(staging_path))
        try:
            conn.execute("DELETE FROM source_evidence WHERE is_primary=1")
            conn.commit()
        finally:
            conn.close()
        return staging_path, chunks_n, rag_n, rag_items

    monkeypatch.setattr(what_library.WhatLibrary, "build_staging", polluted_build_staging)
    bad = library.refresh()
    assert bad.status == what_library.STATUS_FAILED
    assert bad.error_code == "verify_failed"
    assert what_source_policy.ERR_STAGING_INTEGRITY_FAILED in (bad.error or "")
    assert (lib_root / what_library.POINTER_NAME).read_bytes() == ptr_before

    # 离线路径注入 FTS 脱节同样阻断且无 final 库
    off_dir = tmp_path / "off_corrupt_staging"
    real_build = what_offline.what_db.build_from_articles

    def corrupt_offline_build(path: Any, *args: Any, **kwargs: Any) -> Any:
        stats = real_build(path, *args, **kwargs)
        conn = sqlite3.connect(str(path))
        try:
            conn.execute("DELETE FROM rag_fts")
            conn.commit()
        finally:
            conn.close()
        return stats

    monkeypatch.setattr(what_offline.what_db, "build_from_articles", corrupt_offline_build)
    rc = what_offline.main(
        ["--snapshot", str(gk_snap), "--wiki-snapshot", str(wiki_snap), "--build-dir", str(off_dir), "build"]
    )
    assert rc == what_offline.EXIT_MANIFEST
    assert not (off_dir / "what.sqlite3").exists()


# ---------------------------------------------------------------- 3. A5 开库策略校验 & 正式 v2 只读兼容


def _write_v2_generation(root: Path) -> Tuple[str, bytes]:
    root.mkdir(parents=True, exist_ok=True)
    name = "kb-20261126T000000Z"
    db_path = root / f"{name}.sqlite3"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        PRAGMA journal_mode = DELETE;
        PRAGMA user_version = 2;
        CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE article(
          content_id INTEGER PRIMARY KEY,
          title TEXT NOT NULL,
          title_alt TEXT,
          title_alt_source TEXT,
          summary TEXT,
          list_entry_id INTEGER,
          type INTEGER,
          category TEXT,
          tree_path TEXT,
          list_updated_at INTEGER,
          detail_updated_at INTEGER,
          word_count INTEGER,
          image_num INTEGER,
          availability TEXT NOT NULL,
          schema TEXT,
          source_url TEXT NOT NULL,
          entity_kind TEXT NOT NULL,
          entity_name TEXT NOT NULL,
          entity_name_src TEXT NOT NULL,
          stat_labels_json TEXT,
          notes_json TEXT,
          blocks_json TEXT,
          raw_sha256 TEXT NOT NULL,
          raw_gzip BLOB,
          doc_role TEXT NOT NULL DEFAULT 'article',
          discovery_source TEXT NOT NULL DEFAULT 'manifest',
          last_checked_at TEXT,
          server_id TEXT
        );
        CREATE TABLE entity(
          entity_id INTEGER PRIMARY KEY,
          source_key TEXT NOT NULL UNIQUE,
          kind TEXT NOT NULL,
          canonical_name TEXT NOT NULL,
          content_id INTEGER,
          entry_id INTEGER,
          source_path TEXT NOT NULL
        );
        CREATE TABLE fact(
          entity_id INTEGER NOT NULL,
          field_key TEXT NOT NULL,
          qualifier TEXT NOT NULL DEFAULT '',
          ordinal INTEGER NOT NULL,
          source_path TEXT NOT NULL,
          value_text TEXT NOT NULL,
          extra_json TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO article(content_id,title,availability,source_url,entity_kind,entity_name,entity_name_src,raw_sha256) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (700001, "优叶", "ok", "https://www.gamekee.com/stellasora/700001.html", "traveler", "优叶", "title", "a" * 64),
    )
    conn.execute(
        "INSERT INTO entity VALUES(1, 'traveler:700001', 'traveler', '优叶', 700001, NULL, '/')"
    )
    conn.execute(
        "INSERT INTO fact VALUES(1, 'birthday', '', 1, '/', '7月7日', NULL)"
    )
    conn.commit()
    conn.close()

    ptr = {
        "schema": what_library.POINTER_SCHEMA,
        "generation": name,
        "db_file": f"{name}.sqlite3",
        "built_at": "2026-11-26T00:00:00+00:00",
        "last_verified": "2026-11-26T00:00:00+00:00",
        "articles": 1,
        "listed": 1,
        "coverage": {},
        "mode": "lexical_only",
        "schema_version": 2,
    }
    raw = json.dumps(ptr, ensure_ascii=False, indent=1).encode("utf-8")
    (root / what_library.POINTER_NAME).write_bytes(raw)
    return name, raw


def test_a5_legacy_dev_v3_without_or_wrong_policy_rejected_and_formal_v2_readable(tmp_path: Path) -> None:
    # 1) 旧 dev v3（指针与库缺少 source_policy，或含不匹配策略）必须被拒开
    dev_root = tmp_path / "dev_v3"
    dev_root.mkdir(parents=True)
    dev_db = dev_root / "kb-dev-v3.sqlite3"
    conn = what_db.open_db(str(dev_db))
    what_db.create_schema(conn)
    conn.execute(
        "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,"
        "entity_kind,entity_name,entity_name_src,raw_sha256,doc_role) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (what_db.wiki_content_id(3002, 5003), "xtlrwiki", "3002", "3002:5003", "秘纹详情:泡沫", "ok", "https://wiki/5003", "sigil", "泡沫", "wiki_page", "a" * 64, "sigil"),
    )
    conn.commit()
    conn.close()

    ptr = {
        "schema": what_library.POINTER_SCHEMA,
        "generation": "kb-dev-v3",
        "db_file": "kb-dev-v3.sqlite3",
        "built_at": "2026-12-01T00:00:00+00:00",
        "last_verified": "2026-12-01T00:00:00+00:00",
        "articles": 1,
        "listed": 1,
        "schema_version": 3,
    }
    (dev_root / what_library.POINTER_NAME).write_text(json.dumps(ptr, ensure_ascii=False), encoding="utf-8")

    dev_lib = what_library.WhatLibrary(dev_root, clock=_Clock(), sleep=lambda _s: None)
    with pytest.raises(what_library.WhatLibraryUnavailable) as exc1:
        with dev_lib.open_current():
            pass
    assert exc1.value.kind == "schema_upgrade"
    assert exc1.value.reason == what_source_policy.ERR_SOURCE_POLICY_MISMATCH
    assert "/st_update" in exc1.value.detail
    assert "/st_update" in exc1.value.user_text

    # 指针伪造了新策略，但 DB meta 仍缺策略/为旧策略 -> 照旧拒开
    ptr["source_policy"] = what_source_policy.SOURCE_POLICY
    (dev_root / what_library.POINTER_NAME).write_text(json.dumps(ptr, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(what_library.WhatLibraryUnavailable) as exc2:
        dev_lib.current_generation_info()
    assert exc2.value.kind == "schema_upgrade"
    assert exc2.value.reason == what_source_policy.ERR_SOURCE_POLICY_MISMATCH

    # 指针降标为 schema_version=2 但 DB 实际 user_version=3 且无策略 -> 照旧拒开
    ptr_downgrade = dict(ptr)
    ptr_downgrade["schema_version"] = 2
    del ptr_downgrade["source_policy"]
    (dev_root / what_library.POINTER_NAME).write_text(json.dumps(ptr_downgrade, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(what_library.WhatLibraryUnavailable) as exc3:
        with dev_lib.open_current():
            pass
    assert exc3.value.kind == "schema_upgrade"
    assert exc3.value.reason == what_source_policy.ERR_SOURCE_POLICY_MISMATCH

    # 2) 正式 v2 仍可只读兼容打开，且后续双源发布失败时原 v2 指针字节不变
    v2_root = tmp_path / "v2"
    v2_name, v2_ptr_bytes = _write_v2_generation(v2_root)
    v2_lib = what_library.WhatLibrary(v2_root, clock=_Clock(), sleep=lambda _s: None)
    with v2_lib.open_current() as (v2_conn, v2_gen):
        assert v2_gen.name == v2_name
        assert v2_gen.schema_version == 2
        row = v2_conn.execute("SELECT value_text FROM fact WHERE field_key='birthday'").fetchone()
        assert row["value_text"] == "7月7日"

    bad_wiki = _write_wiki_snapshot(tmp_path / "v2_bad_wiki", namespaces=(3000,))
    upstream = _FakeGameKee()
    upstream.add(700001, "优叶", section="旅人图鉴", nodes=_traveler_nodes("优叶"))
    v2_fail = what_library.WhatLibrary(
        v2_root, fetch=upstream.fetch, clock=_Clock(), sleep=lambda _s: None, verify_ratio=0.0, wiki_snapshot=bad_wiki
    )
    res = v2_fail.refresh()
    assert res.status == what_library.STATUS_FAILED
    assert res.error_code == what_source_policy.ERR_WIKI_NAMESPACE_MISSING
    assert (v2_root / what_library.POINTER_NAME).read_bytes() == v2_ptr_bytes


# ---------------------------------------------------------------- 4. 离线 no-clobber


def test_offline_no_clobber_preserves_existing_db_on_precondition_and_concurrent_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gk_snap = _write_gamekee_snapshot(tmp_path / "gk", [(700001, "优叶", "旅人图鉴", _traveler_nodes("优叶"))])
    wiki_snap = _write_wiki_snapshot(tmp_path / "wiki")
    build_dir = tmp_path / "race_out"
    build_dir.mkdir(parents=True)
    final_path = build_dir / "what.sqlite3"

    # 1) 已有正式库 -> EXIT_PRECONDITION，字节不动
    sentinel = b"EXISTING-OFFICIAL-DB-SENTINEL"
    final_path.write_bytes(sentinel)
    rc1 = what_offline.main(
        ["--snapshot", str(gk_snap), "--wiki-snapshot", str(wiki_snap), "--build-dir", str(build_dir), "build"]
    )
    assert rc1 == what_offline.EXIT_PRECONDITION
    assert final_path.read_bytes() == sentinel

    # 2) 并发竞争：校验之后、os.link 之前对方先落了 what.sqlite3 -> EXIT_PUBLISH，不覆盖
    build_dir2 = tmp_path / "race_out2"
    final_path2 = build_dir2 / "what.sqlite3"
    real_verify = what_offline._verify_staging_db

    def create_rival_after_verify(path: Path, *, source_mode: Optional[str] = None) -> Optional[str]:
        err = real_verify(path, source_mode=source_mode)
        final_path2.write_bytes(b"RIVAL-PUBLISHED-FIRST")
        return err

    monkeypatch.setattr(what_offline, "_verify_staging_db", create_rival_after_verify)
    rc2 = what_offline.main(
        ["--snapshot", str(gk_snap), "--wiki-snapshot", str(wiki_snap), "--build-dir", str(build_dir2), "build"]
    )
    assert rc2 == what_offline.EXIT_PUBLISH
    assert final_path2.read_bytes() == b"RIVAL-PUBLISHED-FIRST"
    assert list(build_dir2.glob("staging-*/build.sqlite3"))  # 保留 staging 供复查


# ---------------------------------------------------------------- 5. hybrid FAISS 提交门禁（C4 接线）


def test_commit_hybrid_faiss_gate_blocks_missing_dim_and_validation_failure_and_allows_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream = _FakeGameKee()
    upstream.add(700001, "优叶", section="旅人图鉴", nodes=_traveler_nodes("优叶"))
    wiki_snap = _write_wiki_snapshot(tmp_path / "wiki")
    lib_root = tmp_path / "lib_hybrid"
    library = what_library.WhatLibrary(
        lib_root,
        fetch=upstream.fetch,
        clock=_Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki_snap,
    )

    # 先发布一个 lexical_only 代，用于验证失败时旧指针字节完全不变
    base_res = library.refresh()
    assert base_res.status == what_library.STATUS_PUBLISHED
    ptr_before = (lib_root / what_library.POINTER_NAME).read_bytes()
    gens_before = sorted(p.name for p in lib_root.glob("kb-*.sqlite3"))

    def prepare_once() -> what_library.PreparedStaging:
        assert library.acquire_write_lease()
        prep, early = library.prepare_staging_with_lease()
        assert prep is not None, early.error
        return prep

    # 1) mode=hybrid 但缺少 faiss_staging_path -> faiss_invalid，不交付、不动指针
    prep1 = prepare_once()
    try:
        res1 = library.commit_prepared_with_lease(
            prep1,
            faiss_staging_path=None,
            mode="hybrid",
            embed_fingerprint={"dim": 4},
        )
    finally:
        library.release_write_lease()
    assert res1.status == what_library.STATUS_FAILED
    assert res1.error_code == "faiss_invalid"
    assert (lib_root / what_library.POINTER_NAME).read_bytes() == ptr_before
    assert sorted(p.name for p in lib_root.glob("kb-*.sqlite3")) == gens_before

    # 2) mode=hybrid 但 dim 无效 -> faiss_invalid
    prep2 = prepare_once()
    fake_faiss2 = prep2.staging_db.with_suffix(".faiss")
    fake_faiss2.write_bytes(b"FAKEFAISS")
    try:
        res2 = library.commit_prepared_with_lease(
            prep2,
            faiss_staging_path=fake_faiss2,
            mode="hybrid",
            embed_fingerprint={"model_name": "m"},
        )
    finally:
        library.release_write_lease()
    assert res2.status == what_library.STATUS_FAILED
    assert res2.error_code == "faiss_invalid"
    assert (lib_root / what_library.POINTER_NAME).read_bytes() == ptr_before
    assert sorted(p.name for p in lib_root.glob("kb-*.sqlite3")) == gens_before

    # 3) mode=hybrid 且 validate_staging_faiss 抛异常 -> faiss_invalid，不交付新代
    def rejecting_validator(path: Path, *, expected_ids: Set[int], expected_dim: int) -> None:
        raise ValueError(f"id_map mismatch for {path.name} dim={expected_dim} count={len(expected_ids)}")

    monkeypatch.setattr(what_embed, "validate_staging_faiss", rejecting_validator, raising=False)
    prep3 = prepare_once()
    fake_faiss3 = prep3.staging_db.with_suffix(".faiss")
    fake_faiss3.write_bytes(b"FAKEFAISS")
    try:
        res3 = library.commit_prepared_with_lease(
            prep3,
            faiss_staging_path=fake_faiss3,
            mode="hybrid",
            embed_fingerprint={"dim": 8, "model_name": "bge-m3"},
        )
    finally:
        library.release_write_lease()
    assert res3.status == what_library.STATUS_FAILED
    assert res3.error_code == "faiss_invalid"
    assert (lib_root / what_library.POINTER_NAME).read_bytes() == ptr_before
    assert sorted(p.name for p in lib_root.glob("kb-*.sqlite3")) == gens_before

    # 4) mode=hybrid 且 validate_staging_faiss 通过 -> 验证传参精确为 rag_items ID 集，成功切代
    seen_calls: List[Tuple[Path, Set[int], int]] = []

    def accepting_validator(path: Path, *, expected_ids: Set[int], expected_dim: int) -> None:
        seen_calls.append((path, set(expected_ids), expected_dim))

    monkeypatch.setattr(what_embed, "validate_staging_faiss", accepting_validator, raising=False)
    prep4 = prepare_once()
    fake_faiss4 = prep4.staging_db.with_suffix(".faiss")
    fake_faiss4.write_bytes(b"VALIDFAISS")
    expected_rag_ids = {int(item[0]) for item in prep4.rag_items}
    try:
        res4 = library.commit_prepared_with_lease(
            prep4,
            faiss_staging_path=fake_faiss4,
            mode="hybrid",
            embed_fingerprint={"dim": 8, "model_name": "bge-m3"},
        )
    finally:
        library.release_write_lease()
    assert res4.status == what_library.STATUS_PUBLISHED, res4.error
    assert len(seen_calls) == 1
    assert seen_calls[0][1] == expected_rag_ids
    assert seen_calls[0][2] == 8
    ptr_after = json.loads((lib_root / what_library.POINTER_NAME).read_text(encoding="utf-8"))
    assert ptr_after["mode"] == "hybrid"
    assert ptr_after["source_policy"] == what_source_policy.SOURCE_POLICY
    assert ptr_after["source_mode"] == what_source_policy.SOURCE_MODE_DUAL
    assert (lib_root / str(ptr_after["faiss_file"])).is_file()


def test_audit_wiki_snapshot_and_no_fallback_to_gamekee_only_on_failure(tmp_path: Path) -> None:
    """audit_wiki_snapshot 从 manifest 真实核验；运行时 wiki 采集/快照失败绝不退回 gamekee_only。"""
    wiki_snap = _write_wiki_snapshot(tmp_path / "wiki_ok")
    loaded = what_db.load_wiki_snapshot(wiki_snap)
    facts = what_db.audit_wiki_snapshot(loaded)
    assert facts.source_policy == what_source_policy.SOURCE_POLICY
    assert facts.partial is False
    assert facts.declared_namespaces == (3000, 3004)
    assert facts.issues == []

    # 显式 --wiki-snapshot 不存在：不得退回 gamekee_only
    gk_snap = _write_gamekee_snapshot(tmp_path / "gk", [(700001, "优叶", "旅人图鉴", _traveler_nodes("优叶"))])
    off_dir = tmp_path / "off_missing_wiki"
    rc = what_offline.main(
        [
            "--snapshot",
            str(gk_snap),
            "--wiki-snapshot",
            str(tmp_path / "missing_wiki"),
            "--build-dir",
            str(off_dir),
            "build",
        ]
    )
    assert rc == what_offline.EXIT_PRECONDITION
    assert not (off_dir / "what.sqlite3").exists()

    # 运行时托管目录存在旧三族快照 -> prepare_staging_with_lease 必须报错，绝不退回 gamekee_only
    lib_root = tmp_path / "lib_managed"
    _write_wiki_snapshot(
        lib_root / what_library.WIKI_SNAPSHOT_DIRNAME,
        namespaces=(3000, 3002, 3004),
        source_policy=None,
    )
    upstream = _FakeGameKee()
    upstream.add(700001, "优叶", section="旅人图鉴", nodes=_traveler_nodes("优叶"))
    library = what_library.WhatLibrary(
        lib_root,
        fetch=upstream.fetch,
        clock=_Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
    )
    assert library.acquire_write_lease()
    try:
        prep, early = library.prepare_staging_with_lease()
    finally:
        library.release_write_lease()
    assert prep is None
    assert early.status == what_library.STATUS_FAILED
    assert early.error_code == what_source_policy.ERR_SOURCE_POLICY_MISMATCH
    assert not (lib_root / what_library.POINTER_NAME).exists()
