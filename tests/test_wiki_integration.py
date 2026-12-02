#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""双源构建与发布接线的离线集成测试（P5）。

只测本工作包（`what_offline.py` 的 `cmd_build` 双源接线、`what_library.py` 的
`/st_update` 双源 staging 与旧代可读），不依赖解析器/查询链的最终答复文本——断言的是
代际、指针、库状态与失败码。

全部零联网、零真实快照：GameKee 侧用假 HTTP（注入 `fetch`）或最小 `ParsedArticle` 桩件，
xtlrwiki 侧直接写 P1 形状的小快照（manifest + 正文文件）。

运行：
    F:/MaiBot/.venv/Scripts/python.exe -X utf8 -B -m pytest -p no:cacheprovider tests/test_wiki_integration.py -q

覆盖：
  1. 离线零网络：双源 `build` 全程不发起任何 HTTP，快照缺失时不动正式库；
  2. 仅 wiki 修订变化也建新代（不只看 GameKee）；
  3. 首次双源发布失败：不挂新库、旧指针逐字节不变、旧 v2 代仍可读；
  4. 缺页 / 坏 JSON / 身份冲突 / 索引失败各自拦发布且不切库；
  5. 不覆盖已有正式库（no-clobber）；
  6. 并发与取消：只有一个通过校验的完整代可见；
  7. 旧代可读：v2 代在 v3 代码下仍能回答旧字段；
  8. `/st_update` 现场采集：冷启动无快照也抓三族建双源库、同修订不重抓正文、
     采集失败保留旧代并如实报告（不静默退回单源）；显式快照目录只读不改写。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import hashlib
import json
import sqlite3
import sys
import urllib.parse

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import what_db  # noqa: E402
import what_library  # noqa: E402
import what_offline  # noqa: E402
import what_parse  # noqa: E402
import what_query  # noqa: E402
import what_wiki_collect as wiki_collect  # noqa: E402

BASE_TIME = datetime(2026, 12, 3, 3, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------- 假上游（GameKee）


def simple_editor(text: str) -> Dict[str, Any]:
    return {"type": "simpleEditor", "data": [{"type": "paragraph", "children": [{"text": text}]}]}


def rich_paragraph(*kids: Any) -> Dict[str, Any]:
    return {"type": "paragraph", "children": list(kids)}


def illustrated(block_type: str, data: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "illustrated-book", "data": [{"type": block_type, "data": data}]}


def profile_block(attrs: Sequence[Sequence[str]], *, title: str = "基础信息") -> Dict[str, Any]:
    return illustrated(
        "character-profile",
        {
            "title": title,
            "name": simple_editor(""),
            "descTitle": simple_editor(""),
            "desc": simple_editor(""),
            "attrList": [
                {"title": simple_editor(label), "content": simple_editor(value)}
                for label, value in attrs
            ],
            "imageList": [],
            "imagesList": [],
        },
    )


def fight_info(levels: Sequence[Sequence[Any]]) -> Dict[str, Any]:
    return illustrated(
        "fight-info",
        {
            "title": "属性",
            "label": "Lv",
            "levelList": [
                {
                    "level": level,
                    "levelInfoList": [
                        {"title": simple_editor("攻击"), "content": simple_editor(str(atk))},
                        {"title": simple_editor("生命"), "content": simple_editor(str(hp))},
                    ],
                }
                for level, atk, hp in levels
            ],
        },
    )


TRAVELER_NODES = [
    profile_block([("生日", "3月5日"), ("所属", "地理协会")]),
    fight_info([(1, 100, 700), ("90", 7484, 51179)]),
]
SIGIL_NODES = [rich_paragraph({"text": "泡沫正文：全队水系伤害提升6%。"})]


class FakeGameKee:
    """注入式传输层：只回四类必需响应，并记录每次调用（用于断言零网络/请求次数）。"""

    def __init__(self) -> None:
        self.articles: Dict[int, Dict[str, Any]] = {}
        self.calls: List[str] = []
        self.page_size = 100

    def add(
        self,
        cid: int,
        name: str,
        *,
        section: Optional[str] = "旅人图鉴",
        type_: int = 4,
        updated_at: int = 1795000000,
        nodes: Optional[List[Any]] = None,
    ) -> None:
        self.articles[cid] = {
            "cid": cid,
            "name": name,
            "section": section,
            "type": type_,
            "updated_at": updated_at,
            "nodes": nodes if nodes is not None else [rich_paragraph({"text": f"{name}正文"})],
        }

    def tree_payload(self) -> Dict[str, Any]:
        groups: Dict[str, List[Tuple[int, str]]] = {}
        for cid, art in self.articles.items():
            if art["section"] is None:
                continue
            groups.setdefault(art["section"], []).append((cid, art["name"]))
        data = []
        for index, (section, items) in enumerate(groups.items()):
            node_id = 2000 + index
            data.append(
                {
                    "id": node_id,
                    "name": section,
                    "type": 1,
                    "child": [
                        {
                            "id": 3000 + offset,
                            "name": name,
                            "pid": node_id,
                            "content_id": cid,
                            "type": 1,
                            "child": None,
                        }
                        for offset, (cid, name) in enumerate(items)
                    ],
                }
            )
        return {"code": 0, "msg": "成功", "data": data}

    def list_payload(self) -> Dict[str, Any]:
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
            for cid, art in self.articles.items()
        ]
        rows.sort(key=lambda row: row["id"])
        return {
            "code": 0,
            "msg": "",
            "data": rows,
            "meta": {
                "pagination": {
                    "page_no": 1,
                    "limit": self.page_size,
                    "page_total": 1,
                    "total": len(rows),
                }
            },
        }

    def index_v2_payload(self) -> Dict[str, Any]:
        return {
            "code": 0,
            "msg": "成功",
            "data": [
                {
                    "module": {"id": 0, "type": 19, "name": "区服"},
                    "list": [{"id": 132, "name": "国服"}],
                },
                {"module": {"id": 16575, "type": 6, "name": "公告"}, "list": {"132": []}},
            ],
        }

    def detail_payload(self, cid: int) -> Optional[Dict[str, Any]]:
        art = self.articles.get(cid)
        if art is None:
            return None
        return {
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

    def fetch(self, url: str, *, max_bytes: int, timeout: float) -> Any:
        parsed = urllib.parse.urlparse(url)
        path = parsed.path
        self.calls.append(path)
        if path == what_library.TREE_PATH:
            return _json_response(self.tree_payload())
        if path == what_library.LIST_PATH:
            return _json_response(self.list_payload())
        if path == what_library.HOME_INDEX_PATH:
            return _json_response({"code": 0, "msg": "成功", "data": []})
        if path == what_library.INDEX_V2_PATH:
            return _json_response(self.index_v2_payload())
        if path == what_library.CDK_LIST_PATH:
            return _json_response(
                {"code": 0, "msg": "", "data": [], "meta": {"pagination": {"page_total": 1}}}
            )
        if path.startswith("/v1/content/detail/"):
            payload = self.detail_payload(int(path.rsplit("/", 1)[-1]))
            if payload is None:
                return what_library.FetchResponse(status=404)
            return _json_response(payload)
        return what_library.FetchResponse(status=404)


def _json_response(payload: Dict[str, Any]) -> Any:
    return what_library.FetchResponse(
        status=200, body=json.dumps(payload, ensure_ascii=False).encode("utf-8")
    )


class Clock:
    """每次读表 +1 秒：代名与时间戳单调前进，便于断言「换了一代」。"""

    def __init__(self, start: datetime = BASE_TIME) -> None:
        self.now = start

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


# ---------------------------------------------------------------- xtlrwiki 小快照


def wiki_traveler_doc(*, game_id: str = "139", name: str = "艾蕾") -> Dict[str, Any]:
    return {
        "id": game_id,
        "name": name,
        "star": "5",
        "element": "水",
        "faction": ["自由旅人"],
        "position": ["先锋"],
        "distance": "近战",
        "archive": {
            "name": name,
            "skill": "衣物缝纫",
            "birthday": "3月21日",
            "affiliation": "自由旅人",
        },
        "talents": [{"name": "特殊清扫工具", "description": "暴击率提升15%。"}],
        "abilities": [
            {
                "name": "家务用重斩",
                "effect": "普",
                "levels": [{"level": 1, "description": "三段：攻击力6.8%x2水系普攻伤害"}],
            }
        ],
        "potentials": [
            {
                "tag": "核心潜能",
                "name": "快速清扫",
                "Build": "艾蕾主控流派1",
                "effect": "主控",
                "levels": [{"level": 1, "description": "固定描述，不分级。"}],
            }
        ],
        "gifts": {"hate": [], "prefer": []},
        "dating": [],
        "levelMap": {
            "1": {"Hp": "100", "Atk": "100", "Def": "190", "CritRate": "5%", "CritPower": "150%"},
            "90": {"Hp": "7484", "Atk": "999", "Def": "190", "CritRate": "5%", "CritPower": "150%"},
        },
        "customAttrs": {},
    }


def wiki_sigil_doc(*, game_id: str = "212008", name: str = "泡沫") -> Dict[str, Any]:
    return {
        "id": game_id,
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
        "levelMap": {
            "1": {"main_attname": "攻击力", "main_attvalue": "5", "sub_attname": "生命", "sub_attvalue": "50"}
        },
        "mainEffects": [
            {
                "name": "涌水泡沫",
                "levels": [{"level": "1", "description": "全队水系伤害提升6%。"}],
            }
        ],
        "secondaryEffects": [],
        "subEffects": [
            {
                "id": "90018",
                "name": "水之音",
                "level": "8",
                "description": "每个提升0.3%水系伤害",
            }
        ],
        "customAttrs": {},
    }


def wiki_item_doc(*, game_id: str = "33033", name: str = "奢豪风枪") -> Dict[str, Any]:
    return {
        "id": game_id,
        "name": name,
        "desc": "用于赠礼，可提升旅人2000点默契。",
        "icon": f"https://example.invalid/Icon/Item/item_{game_id}.png",
        "rarity": 2,
        "literary": "装点门面的利器。",
    }


def write_wiki_snapshot(
    root: Path,
    *,
    traveler: Optional[Dict[str, Any]] = None,
    sigil: Optional[Dict[str, Any]] = None,
    item: Optional[Dict[str, Any]] = None,
    traveler_revid: int = 5101,
    partial: bool = False,
    omit: Sequence[int] = (),
) -> Path:
    """写一份 P1 形状的三族快照（manifest + `pages/ns*/<pageid>.r<revid>.json`）。

    `omit` 用来模拟「清单少一族」；`partial` 标记成缩水快照。
    """
    root.mkdir(parents=True, exist_ok=True)
    cases: List[Tuple[int, int, str, Dict[str, Any], int]] = []
    if what_parse.WIKI_NS_TRAVELER not in omit:
        cases.append(
            (
                what_parse.WIKI_NS_TRAVELER,
                5001,
                "旅人详情:艾蕾",
                traveler or wiki_traveler_doc(),
                traveler_revid,
            )
        )
    if what_parse.WIKI_NS_ITEM not in omit:
        cases.append(
            (what_parse.WIKI_NS_ITEM, 5002, "道具详情:奢豪风枪", item or wiki_item_doc(), 5102)
        )
    if what_parse.WIKI_NS_SIGIL not in omit:
        cases.append(
            (what_parse.WIKI_NS_SIGIL, 5003, "秘纹详情:泡沫", sigil or wiki_sigil_doc(), 5103)
        )

    items: List[Dict[str, Any]] = []
    ns_totals: Dict[int, int] = {}
    for ns, pageid, title, doc, revid in cases:
        raw = json.dumps(doc, ensure_ascii=False).encode("utf-8")
        rel = f"pages/ns{ns}/{pageid}.r{revid}.json"
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        ns_totals[ns] = ns_totals.get(ns, 0) + 1
        items.append(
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

    manifest = {
        "schema": "what-wiki-snapshot/1",
        "source": "xtlrwiki",
        "api_base": "https://www.xtlrwiki.cc/api.php",
        "generated_at": "2026-12-03T00:00:00+08:00",
        "partial": partial,
        "namespaces": [
            {"ns": ns, "label": "", "removed": [], "count": n} for ns, n in sorted(ns_totals.items())
        ],
        "totals": {
            "pages": len(items),
            "reused": 0,
            "fetched": len(items),
            "removed": 0,
        },
        "anomalies": [],
        "pages": items,
    }
    (root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return root


# ---------------------------------------------------------------- 假 MediaWiki 上游


def _mediawiki_json(payload: Dict[str, Any]) -> Any:
    return wiki_collect.WikiResponse(
        status=200, body=json.dumps(payload, ensure_ascii=False).encode("utf-8")
    )


class FakeWikiUpstream:
    """假 MediaWiki API：三族各一页，按查询形态回清单/修订/正文，零联网。

    只实现采集器真正用到的三类查询（`list=allpages`、`generator=allpages`、
    `pageids=`），并记录每类请求与每次正文抓取，用来断言「同修订不重抓正文、
    改过修订只重抓那一页」。`fail` 可模拟传输层失败与 429 用尽。
    """

    def __init__(self) -> None:
        self.pages: Dict[int, Dict[str, Any]] = {
            what_parse.WIKI_NS_TRAVELER: {
                "ns": what_parse.WIKI_NS_TRAVELER,
                "pageid": 5101,
                "title": "旅人详情:艾蕾",
                "revid": 6101,
                "doc": wiki_traveler_doc(),
            },
            what_parse.WIKI_NS_SIGIL: {
                "ns": what_parse.WIKI_NS_SIGIL,
                "pageid": 5102,
                "title": "秘纹详情:泡沫",
                "revid": 6102,
                "doc": wiki_sigil_doc(),
            },
            what_parse.WIKI_NS_ITEM: {
                "ns": what_parse.WIKI_NS_ITEM,
                "pageid": 5103,
                "title": "道具详情:奢豪风枪",
                "revid": 6103,
                "doc": wiki_item_doc(),
            },
        }
        self.by_pageid = {page["pageid"]: page for page in self.pages.values()}
        self.kinds: List[str] = []
        self.content_pageids: List[int] = []
        self.fail: Optional[str] = None  # 'transport' | 'rate_limited'

    def fetch(self, url: str, *, max_bytes: int, timeout: float) -> Any:
        params = {
            key: values[0]
            for key, values in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()
        }
        if self.fail == "transport":
            raise wiki_collect.WikiTransportError("模拟链路失败")
        if self.fail == "rate_limited":
            return wiki_collect.WikiResponse(status=429, headers={"Retry-After": "0"})
        if params.get("list") == "allpages":
            ns = int(params["apnamespace"])
            page = self.pages[ns]
            self.kinds.append("listing")
            return _mediawiki_json(
                {"query": {"allpages": [{"pageid": page["pageid"], "ns": ns, "title": page["title"]}]}}
            )
        if params.get("generator") == "allpages":
            ns = int(params["gapnamespace"])
            page = self.pages[ns]
            self.kinds.append("revision")
            return _mediawiki_json(
                {
                    "query": {
                        "pages": [
                            {
                                "pageid": page["pageid"],
                                "ns": ns,
                                "title": page["title"],
                                "lastrevid": page["revid"],
                                "revisions": [
                                    {
                                        "revid": page["revid"],
                                        "parentid": 0,
                                        "timestamp": "2026-12-03T00:00:00Z",
                                    }
                                ],
                            }
                        ]
                    }
                }
            )
        wanted = [int(token) for token in params["pageids"].split("|")]
        self.kinds.append("content")
        self.content_pageids.extend(wanted)
        rows: List[Dict[str, Any]] = []
        for pageid in wanted:
            page = self.by_pageid[pageid]
            rows.append(
                {
                    "pageid": pageid,
                    "ns": page["ns"],
                    "title": page["title"],
                    "revisions": [
                        {
                            "revid": page["revid"],
                            "parentid": 0,
                            "timestamp": "2026-12-03T00:00:00Z",
                            "slots": {
                                "main": {
                                    "content": json.dumps(page["doc"], ensure_ascii=False)
                                }
                            },
                        }
                    ],
                }
            )
        return _mediawiki_json({"query": {"pages": rows}})


def wiki_client_for(upstream: FakeWikiUpstream, *, max_retries: int = 0) -> Any:
    return wiki_collect.WikiClient(
        fetch=upstream.fetch, max_retries=max_retries, sleep=lambda _seconds: None
    )


# ---------------------------------------------------------------- GameKee 离线快照


def write_gamekee_snapshot(
    root: Path,
    cids: Sequence[int],
    *,
    names: Optional[Dict[int, str]] = None,
    section: Optional[str] = "旅人图鉴",
) -> Path:
    """写一份最小 GameKee 快照（manifest + raw/tree.json + raw/detail/<cid>.json）。

    树的形状与 20261125-full 一致（`{data:[{id,name,type,child:[...]}]}`）：解析器按目录树
    判定实体类型，没有树就只有 `article` 一种，跨源同类型匹配也就无从发生。
    """
    detail_dir = root / "raw" / "detail"
    detail_dir.mkdir(parents=True, exist_ok=True)
    (root / "raw" / "list").mkdir(parents=True, exist_ok=True)
    names = names or {}
    children = []
    for offset, cid in enumerate(cids):
        nodes = TRAVELER_NODES if cid % 2 else SIGIL_NODES
        payload = {
            "code": 0,
            "msg": "成功",
            "data": {
                "id": cid,
                "content_id": cid,
                "type": 4,
                "title": names.get(cid, f"条目{cid}"),
                "summary": "",
                "entry_id": 9000 + cid,
                "image_num": 0,
                "word_count": 10,
                "updated_at": 1795000000,
                "content_json": json.dumps(nodes, ensure_ascii=False),
            },
        }
        (detail_dir / f"{cid}.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
        children.append(
            {
                "id": 3000 + offset,
                "pid": 2000,
                "name": names.get(cid, f"条目{cid}"),
                "content_id": cid,
                "type": 1,
                "child": None,
            }
        )
    tree = (
        {"code": 0, "msg": "成功", "data": [{"id": 2000, "name": section, "type": 1, "child": children}]}
        if section is not None
        else {"code": 0, "msg": "成功", "data": []}
    )
    (root / "raw" / "tree.json").write_text(
        json.dumps(tree, ensure_ascii=False), encoding="utf-8"
    )
    (root / "manifest.json").write_text(
        json.dumps({"targets": list(cids)}, ensure_ascii=False), encoding="utf-8"
    )
    return root


# ---------------------------------------------------------------- 旧 v2 代构造


def write_v2_generation(root: Path, *, articles: int = 1) -> Tuple[str, bytes]:
    """构造一个真实的 user_version=2 旧代（v2 的 article/fact/chunk 表 + 指针）。

    形状取自 1.6.0 实际发布的 schema（`git show HEAD:tools/what_db.py`）：v2 的 `fact`
    是复合主键、没有 `fact_id`，`article` 没有 `source/source_key` 等列。v3 的只读侧
    要能照常读它，靠的是「v3 只新增表与列」，所以这里按 v2 原样建表，不补 v3 的列。
    """
    root.mkdir(parents=True, exist_ok=True)
    name = "kb-20261125T000000Z"
    db_name = f"{name}.sqlite3"
    db_path = root / db_name
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(
            """
            PRAGMA journal_mode = DELETE;
            PRAGMA user_version = 2;
            CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE article(
              content_id       INTEGER PRIMARY KEY,
              title            TEXT NOT NULL,
              title_alt        TEXT,
              title_alt_source TEXT,
              summary          TEXT,
              list_entry_id    INTEGER,
              type             INTEGER,
              category         TEXT,
              tree_path        TEXT,
              list_updated_at   INTEGER,
              detail_updated_at INTEGER,
              word_count       INTEGER,
              image_num        INTEGER,
              availability     TEXT NOT NULL,
              schema           TEXT,
              source_url       TEXT NOT NULL,
              entity_kind      TEXT NOT NULL,
              entity_name      TEXT NOT NULL,
              entity_name_src  TEXT NOT NULL,
              stat_labels_json TEXT,
              notes_json       TEXT,
              blocks_json      TEXT,
              raw_sha256       TEXT NOT NULL,
              raw_gzip         BLOB,
              doc_role         TEXT NOT NULL DEFAULT 'article',
              discovery_source TEXT NOT NULL DEFAULT 'manifest',
              last_checked_at  TEXT,
              server_id        TEXT
            );
            CREATE TABLE entity(
              entity_id      INTEGER PRIMARY KEY,
              source_key     TEXT NOT NULL UNIQUE,
              kind           TEXT NOT NULL,
              canonical_name TEXT NOT NULL,
              content_id     INTEGER,
              entry_id       INTEGER,
              source_path    TEXT NOT NULL
            );
            CREATE TABLE alias(
              alias_norm TEXT NOT NULL,
              alias_raw  TEXT NOT NULL DEFAULT '',
              entity_id  INTEGER NOT NULL,
              origin     TEXT NOT NULL,
              scope      TEXT NOT NULL DEFAULT 'global',
              PRIMARY KEY(alias_norm, entity_id, scope)
            );
            CREATE TABLE fact(
              entity_id   INTEGER NOT NULL,
              field_key   TEXT NOT NULL,
              qualifier   TEXT NOT NULL DEFAULT '',
              ordinal     INTEGER NOT NULL,
              content_id  INTEGER NOT NULL,
              source_path TEXT NOT NULL,
              value_text  TEXT NOT NULL,
              extra_json  TEXT,
              PRIMARY KEY(entity_id, field_key, qualifier, ordinal)
            );
            CREATE TABLE chunk(
              chunk_id   INTEGER PRIMARY KEY,
              content_id INTEGER NOT NULL,
              source_path TEXT NOT NULL,
              scope      TEXT NOT NULL,
              heading    TEXT NOT NULL,
              block_kind TEXT NOT NULL,
              body       TEXT NOT NULL,
              seg        TEXT NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT INTO article(content_id,title,availability,source_url,entity_kind,"
            "entity_name,entity_name_src,raw_sha256,raw_gzip,doc_role)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                713800,
                "薇洛(盛夏)",
                "ok",
                "https://www.gamekee.com/stellasora/713800.html",
                "traveler",
                "薇洛(盛夏)",
                "title",
                "0" * 64,
                b"",
                "traveler",
            ),
        )
        conn.execute(
            "INSERT INTO entity(source_key,kind,canonical_name,content_id,entry_id,source_path)"
            " VALUES(?,?,?,?,?,?)",
            ("traveler:713800", "traveler", "薇洛(盛夏)", 713800, 9000, "/"),
        )
        conn.execute(
            "INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES(?,?,?,?,?)",
            ("薇洛(盛夏)", "薇洛(盛夏)", 1, "title", "global"),
        )
        # v2 形态的面板事实：复合主键、没有 fact_id/source 列
        conn.executemany(
            "INSERT INTO fact(entity_id,field_key,qualifier,ordinal,content_id,source_path,"
            "value_text,extra_json) VALUES(?,?,?,?,?,?,?,?)",
            [
                (1, "stat.attack", "level:90", 1, 713800, "/levelList/1/attack", "8888", None),
                (1, "birthday", "", 1, 713800, "/attrList/0/content", "7月7日", None),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    pointer = {
        "schema": what_library.POINTER_SCHEMA,
        "generation": name,
        "db_file": db_name,
        "built_at": "2026-11-25T00:00:00+00:00",
        "last_verified": "2026-11-25T00:00:00+00:00",
        "articles": articles,
        "listed": articles,
        "coverage": {},
        "schema_version": 2,
    }
    (root / what_library.POINTER_NAME).write_text(
        json.dumps(pointer, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return name, (root / what_library.POINTER_NAME).read_bytes()


def pointer_of(root: Path) -> Dict[str, Any]:
    return json.loads((root / what_library.POINTER_NAME).read_text(encoding="utf-8"))


def generations_of(root: Path) -> List[str]:
    return sorted(p.name for p in root.glob("kb-*.sqlite3"))


def run_operator_update(
    library: "what_library.WhatLibrary",
    *,
    cancel: Any = None,
    events: Optional[List[Dict[str, Any]]] = None,
) -> Any:
    """走 `/st_update` 的后台阶段 A→C：租约 → 阶段 A（含 wiki 采集/建 staging）→ 提交指针。

    与插件 worker 同一条路径（`prepare_staging_with_lease` + `commit_prepared_with_lease`），
    只是不经过宿主事件循环，便于在测试里断言采集器的请求与失败码。
    """
    assert library.acquire_write_lease() is True
    try:
        prep, early = library.prepare_staging_with_lease(
            cancel=cancel,
            progress=(events.append if events is not None else None),
        )
        if prep is None:
            return early
        return library.commit_prepared_with_lease(prep)
    finally:
        library.release_write_lease()


# ---------------------------------------------------------------- 1. 离线零网络


def test_offline_build_is_zero_network_and_publishes_both_sources(tmp_path, monkeypatch):
    """双源 `build` 只读本地文件：全程零 HTTP，来源分布与篇数对得上。"""
    gamekee = write_gamekee_snapshot(tmp_path / "gk", [3001, 3002])
    wiki = write_wiki_snapshot(tmp_path / "wiki")
    build_dir = tmp_path / "out"

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"离线构建发起了网络请求: {args[:1]}")

    monkeypatch.setattr(what_offline.what_db, "open_db", what_offline.what_db.open_db)
    monkeypatch.setattr(
        what_library.WhatLibrary, "_default_fetch", forbidden, raising=True
    )

    rc = what_offline.main(
        [
            "--snapshot",
            str(gamekee),
            "--wiki-snapshot",
            str(wiki),
            "--build-dir",
            str(build_dir),
            "build",
        ]
    )
    assert rc == 0
    db_path = build_dir / "what.sqlite3"
    assert db_path.is_file()

    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        by_source = {
            row["source"]: row["n"]
            for row in conn.execute("SELECT source, COUNT(*) AS n FROM article GROUP BY source")
        }
        assert by_source[what_db.SOURCE_GAMEKEE] == 2
        assert by_source[what_db.SOURCE_XTLRWIKI] == 3
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == what_db.SCHEMA_VERSION
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM identity_ambiguity").fetchone()[0] == 0
        # wiki 事实真的入库了：面板 1/90 两档都在
        hp = [
            row["qualifier"]
            for row in conn.execute(
                "SELECT f.qualifier FROM fact f JOIN entity e ON e.entity_id=f.entity_id"
                " WHERE f.field_key='stat.hp' AND e.kind='traveler' ORDER BY f.qualifier"
            )
        ]
        assert "level:90" in hp
    finally:
        conn.close()

    report = json.loads((build_dir / "build-report.json").read_text(encoding="utf-8"))
    assert report["published"] is True
    assert report["wiki_report"]["pages"] == 3
    assert report["build_stats"]["source_counts"][what_db.SOURCE_XTLRWIKI] == 3


def test_offline_build_without_wiki_snapshot_stays_single_source(tmp_path):
    """不给 wiki 快照就是单源代：不猜目录、不悄悄改变来源构成。"""
    gamekee = write_gamekee_snapshot(tmp_path / "gk", [3001])
    build_dir = tmp_path / "out"
    rc = what_offline.main(
        ["--snapshot", str(gamekee), "--build-dir", str(build_dir), "build"]
    )
    assert rc == 0
    conn = what_db.open_db(str(build_dir / "what.sqlite3"), readonly=True)
    try:
        sources = {
            row["source"] for row in conn.execute("SELECT DISTINCT source FROM article")
        }
        assert sources == {what_db.SOURCE_GAMEKEE}
    finally:
        conn.close()


def test_explicit_wiki_snapshot_must_exist(tmp_path):
    """显式给了 wiki 快照却不存在：前置条件失败，不退回单源、不建库。"""
    gamekee = write_gamekee_snapshot(tmp_path / "gk", [3001])
    build_dir = tmp_path / "out"
    rc = what_offline.main(
        [
            "--snapshot",
            str(gamekee),
            "--wiki-snapshot",
            str(tmp_path / "nope"),
            "--build-dir",
            str(build_dir),
            "build",
        ]
    )
    assert rc == what_offline.EXIT_PRECONDITION
    assert not (build_dir / "what.sqlite3").exists()


# ---------------------------------------------------------------- 2. 仅 wiki 变化也建新代


def test_wiki_only_change_still_builds_new_generation(tmp_path):
    """GameKee 一个字都没变、只有 wiki 修订号变了，也必须发布新代。"""
    upstream = FakeGameKee()
    upstream.add(3001, "优叶", nodes=TRAVELER_NODES)
    upstream.add(3002, "泡沫", nodes=SIGIL_NODES)
    wiki = write_wiki_snapshot(tmp_path / "wiki")
    library = what_library.WhatLibrary(
        tmp_path / "data",
        fetch=upstream.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
    )

    first = library.refresh()
    assert first.status == what_library.STATUS_PUBLISHED, first.error
    assert first.wiki_pages == 3
    assert first.wiki_changed is True  # 首建：没有上一代可比，按「变过」报告

    # 只改 wiki 的修订号，GameKee 的 updated_at 一律不动
    write_wiki_snapshot(wiki, traveler_revid=5201)
    upstream.calls.clear()
    second = library.refresh()
    assert second.status == what_library.STATUS_PUBLISHED, second.error
    assert second.generation != first.generation
    assert second.previous_generation == first.generation
    assert second.wiki_changed is True
    # 判别力：GameKee 侧零新增、零重抓（时间戳没动），这一代完全因为 wiki 才建
    assert (second.added, second.refetched) == (0, 0)
    assert second.reused == 2
    assert len(generations_of(tmp_path / "data")) == 2
    # 新代带着新修订号
    conn = what_db.open_db(str((tmp_path / "data" / f"{second.generation}.sqlite3")), readonly=True)
    try:
        revids = {
            row["revid"]
            for row in conn.execute("SELECT revid FROM article WHERE source=?", (what_db.SOURCE_XTLRWIKI,))
        }
        assert 5201 in revids
    finally:
        conn.close()


def test_unchanged_wiki_reports_not_changed_but_still_publishes(tmp_path):
    """两源都没变也照常发布新代（与既有行为一致），只是如实报告 wiki_changed=False。"""
    upstream = FakeGameKee()
    upstream.add(3001, "优叶", nodes=TRAVELER_NODES)
    wiki = write_wiki_snapshot(tmp_path / "wiki")
    library = what_library.WhatLibrary(
        tmp_path / "data",
        fetch=upstream.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
    )
    first = library.refresh()
    assert first.status == what_library.STATUS_PUBLISHED, first.error
    second = library.refresh()
    assert second.status == what_library.STATUS_PUBLISHED
    assert second.generation != first.generation
    assert second.wiki_changed is False
    assert second.wiki_digest == first.wiki_digest


# ---------------------------------------------------------------- 3/5. 旧代可读与不切库


def test_first_dual_source_publish_failure_keeps_v2_readable(tmp_path):
    """首次双源发布失败：指针逐字节不变，旧 v2 代仍能回答旧字段。

    本用例断言的是**库层**契约（本工作包负责的部分）：v2 代仍能 `open_current()`
    并读出 GameKee 的原有字段，不会被判成 `schema_upgrade` 或 `corrupt`。
    查询链（`what_query.py`）能否照常取数由 P4 负责——它若引用 v3 才有的列，
    那是查询侧要按版本分支的问题，不该由库层放宽发布校验来抵消。
    """
    root = tmp_path / "data"
    name, pointer_bytes = write_v2_generation(root)

    # 1) v2 旧代在 v3 代码下可读：打开成功，且明确不是 schema_upgrade
    library = what_library.WhatLibrary(root, clock=Clock(), sleep=lambda _s: None)
    with library.open_current() as (conn, generation):
        assert generation.schema_version == 2
        attack = conn.execute(
            "SELECT value_text FROM fact WHERE field_key='stat.attack' ORDER BY ordinal"
        ).fetchone()
        assert attack["value_text"] == "8888"
        birthday = conn.execute(
            "SELECT value_text FROM fact WHERE field_key='birthday'"
        ).fetchone()
        assert birthday["value_text"] == "7月7日"

    # 2) wiki 快照缺一族 → 首次双源发布失败，且旧代原样保留
    wiki = write_wiki_snapshot(tmp_path / "wiki", omit=(what_parse.WIKI_NS_SIGIL,))
    upstream = FakeGameKee()
    upstream.add(3001, "优叶", nodes=TRAVELER_NODES)
    broken = what_library.WhatLibrary(
        root, fetch=upstream.fetch, clock=Clock(), sleep=lambda _s: None, wiki_snapshot=wiki
    )
    report = broken.refresh()

    assert report.status == what_library.STATUS_FAILED
    assert report.error_code == "wiki_namespace_missing"
    assert report.old_generation_ready is True
    assert report.first_build is False
    # 指针一个字节都没动，旧代文件还在，没有多出任何代
    assert (root / what_library.POINTER_NAME).read_bytes() == pointer_bytes
    assert generations_of(root) == [f"{name}.sqlite3"]

    # 3) 失败之后旧库仍可打开、旧字段仍在（发布校验没放宽，旧代可读也没被收回）
    still = what_library.WhatLibrary(root, clock=Clock(), sleep=lambda _s: None)
    with still.open_current() as (conn, generation):
        assert generation.name == name
        assert conn.execute("SELECT COUNT(*) FROM fact").fetchone()[0] >= 2


def test_v2_generation_is_readable_but_new_publish_must_be_v3(tmp_path):
    """v2 只影响只读白名单，发布校验仍只认当前 schema。"""
    root = tmp_path / "data"
    write_v2_generation(root)
    library = what_library.WhatLibrary(root, clock=Clock(), sleep=lambda _s: None)
    conn, generation = library._open_validated_current()
    try:
        assert generation.schema_version == 2
        assert library._check_generation(conn, readable_versions=what_library.READABLE_SCHEMA_VERSIONS) == 2
    finally:
        conn.close()

    # 未列进白名单的版本照旧拒绝（不是「什么都能读」）
    with pytest.raises(what_library.WhatLibraryUnavailable) as raised:
        conn = what_db.open_db(str(root / f"{generation.name}.sqlite3"), readonly=True)
        try:
            library._check_generation(conn, readable_versions=(what_db.SCHEMA_VERSION,))
        finally:
            conn.close()
    assert raised.value.reason == "schema_version"


# ---------------------------------------------------------------- 4. 整批校验拦截


def test_wiki_missing_page_blocks_publish(tmp_path):
    """缺页：清单声明的页没有正文 → 整代失败，不切库。"""
    upstream = FakeGameKee()
    upstream.add(3001, "优叶", nodes=TRAVELER_NODES)
    wiki = write_wiki_snapshot(tmp_path / "wiki")
    library = what_library.WhatLibrary(
        tmp_path / "data",
        fetch=upstream.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
    )
    good = library.refresh()
    assert good.status == what_library.STATUS_PUBLISHED

    # 页面正文被删，清单还指着它 → 整批拦下，不发布
    victim = next((wiki / "pages" / "ns3004").glob("*.json"))
    victim.unlink()
    report = library.refresh()
    assert report.status == what_library.STATUS_FAILED
    assert report.error_code == "wiki_page_missing"
    assert pointer_of(tmp_path / "data")["generation"] == good.generation


def test_wiki_bad_json_blocks_publish(tmp_path):
    """坏 JSON：页级状态不是 ok → 整代失败，旧指针不动。"""
    upstream = FakeGameKee()
    upstream.add(3001, "优叶", nodes=TRAVELER_NODES)
    wiki = write_wiki_snapshot(tmp_path / "wiki")
    library = what_library.WhatLibrary(
        tmp_path / "data",
        fetch=upstream.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
    )
    library.refresh()

    victim = next((wiki / "pages" / "ns3002").glob("*.json"))
    bad = b"{not json"
    victim.write_bytes(bad)
    manifest = json.loads((wiki / "manifest.json").read_text(encoding="utf-8"))
    for item in manifest["pages"]:
        if item["ns"] == what_parse.WIKI_NS_SIGIL:
            item["body_sha256"] = hashlib.sha256(bad).hexdigest()
            item["body_bytes"] = len(bad)
    (wiki / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    report = library.refresh()
    assert report.status == what_library.STATUS_FAILED
    assert report.error_code == "wiki_page_not_ok"
    assert len(generations_of(tmp_path / "data")) == 1


def test_wiki_snapshot_single_pass_and_hash_mismatch_keeps_code(tmp_path, monkeypatch):
    """A1: 一次刷新每页只读一遍正文（底层 Path 读取也只读一次）；哈希不符仍按缺页拦截。"""
    upstream = FakeGameKee()
    upstream.add(3001, "优叶", nodes=TRAVELER_NODES)
    wiki = write_wiki_snapshot(tmp_path / "wiki")
    root = tmp_path / "data"
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
    )

    pages_dir = wiki / "pages"
    body_reads: List[Path] = []
    original_read_bytes = Path.read_bytes

    def counting_read_bytes(path: Path) -> bytes:
        if path.is_relative_to(pages_dir):
            body_reads.append(path)
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)
    good = library.refresh()
    assert good.status == what_library.STATUS_PUBLISHED
    # 快照正文的底层读取每页一次：旧实现（预扫 + 解析各读一遍）是 6 次
    assert len(body_reads) == 3
    assert {path.name for path in body_reads} == {
        path.name for path in pages_dir.rglob("*.json")
    }

    # 正文被改动而清单没跟上（字节/哈希不符）：仍是缺页错误码，不降级成坏 JSON
    victim = next((wiki / "pages" / "ns3002").glob("*.json"))
    victim.write_bytes(victim.read_bytes() + b"\n")
    report = library.refresh()
    assert report.status == what_library.STATUS_FAILED
    assert report.error_code == "wiki_page_missing"
    assert pointer_of(root)["generation"] == good.generation


def test_wiki_mixed_missing_page_and_bad_json_keep_priority(tmp_path):
    """缺文件 + 超限整数 JSON 混合：缺页仍是首要错误码，旧指针不动。

    超限整数在 JSON 解码边界抛 ValueError（既不是 JSONDecodeError，也不是正文读取失败）：
    它只能记成该页自己的坏页状态，不能让整轮提前失败成 wiki_snapshot_invalid。
    """
    upstream = FakeGameKee()
    upstream.add(3001, "优叶", nodes=TRAVELER_NODES)
    wiki = write_wiki_snapshot(tmp_path / "wiki")
    root = tmp_path / "data"
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
    )
    good = library.refresh()
    assert good.status == what_library.STATUS_PUBLISHED

    missing = next((wiki / "pages" / "ns3002").glob("*.json"))
    missing.unlink()
    huge = next((wiki / "pages" / "ns3004").glob("*.json"))
    raw = ('{"huge": ' + "9" * 5000 + "}").encode("utf-8")
    huge.write_bytes(raw)
    manifest = json.loads((wiki / "manifest.json").read_text(encoding="utf-8"))
    for item in manifest["pages"]:
        if item["ns"] == what_parse.WIKI_NS_ITEM:
            item["body_sha256"] = hashlib.sha256(raw).hexdigest()
            item["body_bytes"] = len(raw)
    (wiki / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    report = library.refresh()
    assert report.status == what_library.STATUS_FAILED
    assert report.error_code == "wiki_page_missing"
    assert pointer_of(root)["generation"] == good.generation

    # 离线报告同口径：缺页只报一次，坏页（超限整数）单独进 wiki_page_not_ok
    _pages, wiki_report = what_offline.parse_wiki_snapshot(wiki)
    assert wiki_report["blocking"] is True
    codes = [err["code"] for err in wiki_report["manifest_errors"]]
    assert "wiki_page_missing" in codes
    not_ok = next(
        err for err in wiki_report["manifest_errors"] if err["code"] == "wiki_page_not_ok"
    )
    assert not_ok["count"] == 1
    assert [item["pageid"] for item in not_ok["items"]] == [5002]


def test_identity_conflict_blocks_publish(tmp_path):
    """同名同类型多命中（身份无法裁决）→ 整代不发布，旧指针不动。"""
    upstream = FakeGameKee()
    # 两个同类型、同规范名的 GameKee 实体：wiki「艾蕾」无法唯一绑定
    upstream.add(4001, "艾蕾", nodes=TRAVELER_NODES)
    upstream.add(4002, "艾蕾", nodes=SIGIL_NODES)
    wiki = write_wiki_snapshot(tmp_path / "wiki")
    root = tmp_path / "data"
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
    )
    report = library.refresh()
    assert report.status == what_library.STATUS_FAILED
    assert report.error_code == "identity_ambiguous"
    assert not (root / what_library.POINTER_NAME).exists()
    assert generations_of(root) == []
    # 未发布的 staging 留着供复查
    assert list((root / what_library.STAGING_DIRNAME).glob("*.sqlite3")) == []


def test_index_failure_keeps_old_generation(tmp_path):
    """发布前索引/FTS 校验失败 → 不切库，旧代仍可读。"""
    upstream = FakeGameKee()
    upstream.add(3001, "优叶", nodes=TRAVELER_NODES)
    wiki = write_wiki_snapshot(tmp_path / "wiki")
    root = tmp_path / "data"
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
    )
    first = library.refresh()
    assert first.status == what_library.STATUS_PUBLISHED

    def boom(*args: Any, **kwargs: Any) -> None:
        raise what_library._VerifyFailed("模拟 FTS 回读失败")

    original = what_library.WhatLibrary.verify_staging
    what_library.WhatLibrary.verify_staging = boom
    try:
        second = library.refresh()
    finally:
        what_library.WhatLibrary.verify_staging = original

    assert second.status == what_library.STATUS_FAILED
    assert second.error_code == "verify_failed"
    assert pointer_of(root)["generation"] == first.generation
    assert len(generations_of(root)) == 1
    with library.open_current() as (conn, generation):
        assert generation.name == first.generation


def test_offline_build_refuses_partial_wiki_snapshot(tmp_path):
    """离线路径同样不许发布缩小清单：缺一族 → 非零退出、不建库。"""
    gamekee = write_gamekee_snapshot(tmp_path / "gk", [3001])
    wiki = write_wiki_snapshot(tmp_path / "wiki", omit=(what_parse.WIKI_NS_ITEM,))
    build_dir = tmp_path / "out"
    rc = what_offline.main(
        [
            "--snapshot",
            str(gamekee),
            "--wiki-snapshot",
            str(wiki),
            "--build-dir",
            str(build_dir),
            "build",
        ]
    )
    assert rc == what_offline.EXIT_MANIFEST
    assert not (build_dir / "what.sqlite3").exists()
    report = json.loads((build_dir / "build-report.json").read_text(encoding="utf-8"))
    assert report["published"] is False
    codes = [e["code"] for e in report["wiki_report"]["manifest_errors"]]
    assert "wiki_namespace_missing" in codes


# ---------------------------------------------------------------- 5. no-clobber


def test_offline_build_never_overwrites_existing_library(tmp_path):
    """已有正式库一律不动：换 --build-dir 才重建。"""
    gamekee = write_gamekee_snapshot(tmp_path / "gk", [3001])
    wiki = write_wiki_snapshot(tmp_path / "wiki")
    build_dir = tmp_path / "out"
    assert (
        what_offline.main(
            [
                "--snapshot",
                str(gamekee),
                "--wiki-snapshot",
                str(wiki),
                "--build-dir",
                str(build_dir),
                "build",
            ]
        )
        == 0
    )
    before = (build_dir / "what.sqlite3").read_bytes()
    rc = what_offline.main(
        [
            "--snapshot",
            str(gamekee),
            "--wiki-snapshot",
            str(wiki),
            "--build-dir",
            str(build_dir),
            "build",
        ]
    )
    assert rc == what_offline.EXIT_PRECONDITION
    assert (build_dir / "what.sqlite3").read_bytes() == before


def test_offline_build_merge_rejection_does_not_publish(tmp_path):
    """合库期被拦（身份歧义）：非零退出，不留下半截正式库。"""
    # 两个同类型（目录树同在「旅人图鉴」）同规范名的 GameKee 实体
    gamekee = write_gamekee_snapshot(
        tmp_path / "gk", [4001, 4002], names={4001: "艾蕾", 4002: "艾蕾"}
    )
    wiki = write_wiki_snapshot(tmp_path / "wiki")
    build_dir = tmp_path / "out"
    rc = what_offline.main(
        [
            "--snapshot",
            str(gamekee),
            "--wiki-snapshot",
            str(wiki),
            "--build-dir",
            str(build_dir),
            "build",
        ]
    )
    assert rc == what_offline.EXIT_MANIFEST
    assert not (build_dir / "what.sqlite3").exists()
    report = json.loads((build_dir / "build-report.json").read_text(encoding="utf-8"))
    assert report["error_code"] == "merge_rejected"
    # 半成品已删，staging 只剩空目录
    assert list(build_dir.glob("staging-*/build.sqlite3")) == []


# ---------------------------------------------------------------- 6. 并发与取消


def test_cancel_before_commit_does_not_publish(tmp_path):
    """阶段 A 之后取消：不切库，只有旧的完整代可见。"""
    upstream = FakeGameKee()
    upstream.add(3001, "优叶", nodes=TRAVELER_NODES)
    wiki = write_wiki_snapshot(tmp_path / "wiki")
    root = tmp_path / "data"
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
    )
    first = library.refresh()
    assert first.status == what_library.STATUS_PUBLISHED

    token = what_library.RefreshCancel()
    token.cancel()
    report = library.refresh(cancel=token)
    assert report.status == what_library.STATUS_CANCELLED
    assert pointer_of(root)["generation"] == first.generation
    assert len(generations_of(root)) == 1


def test_concurrent_refresh_only_one_generation_published(tmp_path):
    """同一根目录并发刷新：第二个直接拒绝（refresh_in_progress），不产生两代。"""
    upstream = FakeGameKee()
    upstream.add(3001, "优叶", nodes=TRAVELER_NODES)
    wiki = write_wiki_snapshot(tmp_path / "wiki")
    root = tmp_path / "data"
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
    )
    assert library.acquire_write_lease() is True
    try:
        blocked = library.refresh()
    finally:
        library.release_write_lease()
    assert blocked.status == what_library.STATUS_FAILED
    assert blocked.error_code == "refresh_in_progress"
    assert not (root / what_library.POINTER_NAME).exists()

    ok = library.refresh()
    assert ok.status == what_library.STATUS_PUBLISHED
    assert len(generations_of(root)) == 1


def test_explicit_wiki_snapshot_is_read_only_on_operator_path(tmp_path):
    """显式给的快照目录是调用方自管的：`/st_update` 支路只读它，不联网改写。

    离线复跑与研究的快照目录由调用方负责，运行中的采集只写约定目录
    `data_dir/what/wiki-snapshot`（见下一节）。
    """
    upstream = FakeGameKee()
    upstream.add(3001, "优叶", nodes=TRAVELER_NODES)
    wiki = write_wiki_snapshot(tmp_path / "wiki")
    root = tmp_path / "data"
    forbidden = FakeWikiUpstream()
    forbidden.fail = "transport"  # 一旦被调用就会让整次更新失败
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
        wiki_client=wiki_client_for(forbidden),
    )
    assert library.wiki_snapshot == wiki
    report = run_operator_update(library)
    assert report.status == what_library.STATUS_PUBLISHED, report.error
    assert report.wiki_pages == 3
    assert forbidden.kinds == []  # 显式快照零采集请求
    assert (root / what_library.WIKI_SNAPSHOT_DIRNAME).exists() is False


def test_default_wiki_snapshot_dir_is_picked_up(tmp_path):
    """`data_dir/what/wiki-snapshot` 有清单就自动按双源建库（插件运行时不加配置项）。"""
    upstream = FakeGameKee()
    upstream.add(3001, "优叶", nodes=TRAVELER_NODES)
    root = tmp_path / "data"
    write_wiki_snapshot(root / what_library.WIKI_SNAPSHOT_DIRNAME)
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
    )
    assert library.wiki_snapshot is not None
    report = library.refresh()
    assert report.status == what_library.STATUS_PUBLISHED
    assert report.wiki_pages == 3


# ---------------------------------------------------------------- 8. /st_update 现场采集


def test_operator_update_cold_start_collects_wiki_and_publishes_dual_source(tmp_path):
    """冷启动没有快照目录：`/st_update` 支路现场抓三族，再建双源库。

    断言的是库层契约：约定目录被写出一份完整快照、这一代同时含两源文章、
    采集进度经现有 emit 通道上报，且没有退回 GameKee 单源。
    """
    gamekee = FakeGameKee()
    gamekee.add(3001, "优叶", nodes=TRAVELER_NODES)
    root = tmp_path / "data"
    wiki = FakeWikiUpstream()
    snapshot_dir = root / what_library.WIKI_SNAPSHOT_DIRNAME
    assert not (snapshot_dir / "manifest.json").exists()

    library = what_library.WhatLibrary(
        root,
        fetch=gamekee.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_client=wiki_client_for(wiki),
    )
    assert library.wiki_snapshot is None  # 冷启动：约定的快照目录还没清单

    events: List[Dict[str, Any]] = []
    report = run_operator_update(library, events=events)
    assert report.status == what_library.STATUS_PUBLISHED, report.error
    assert report.wiki_pages == 3

    # 采集真的落到了约定目录：清单 + 三族正文
    assert (snapshot_dir / "manifest.json").is_file()
    manifest = json.loads((snapshot_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["totals"]["pages"] == 3
    bodies = sorted(path.name for path in (snapshot_dir / "pages").rglob("*.json"))
    assert len(bodies) == 3
    assert sorted(set(wiki.content_pageids)) == [5101, 5102, 5103]  # 冷启动确实抓了正文

    # 这一代是双源，不是 GameKee 单源
    conn = what_db.open_db(str(root / f"{report.generation}.sqlite3"), readonly=True)
    try:
        by_source = {
            row["source"]: row["n"]
            for row in conn.execute("SELECT source, COUNT(*) AS n FROM article GROUP BY source")
        }
        assert by_source[what_db.SOURCE_XTLRWIKI] == 3
        assert by_source[what_db.SOURCE_GAMEKEE] == 1
    finally:
        conn.close()

    assert any(event.get("stage") == "wiki" for event in events)
    collect_reason = next(reason for reason in report.reasons if reason["code"] == "wiki_collect")
    assert collect_reason["pages"] == 3
    assert collect_reason["fetched"] == 3
    assert collect_reason["reused"] == 0


def test_operator_update_same_revision_reuses_wiki_bodies(tmp_path):
    """同修订不重抓正文：第二次 `/st_update` 只扫清单/修订，正文全复用。

    再改一页修订号，第三次只重抓那一页——「按修订复用」是采集器负责的，
    库层只需如实把 fetched/reused 报进这一代的结果。
    """
    gamekee = FakeGameKee()
    gamekee.add(3001, "优叶", nodes=TRAVELER_NODES)
    root = tmp_path / "data"
    wiki = FakeWikiUpstream()
    library = what_library.WhatLibrary(
        root,
        fetch=gamekee.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_client=wiki_client_for(wiki),
    )

    first = run_operator_update(library)
    assert first.status == what_library.STATUS_PUBLISHED, first.error
    assert wiki.content_pageids  # 首轮抓了正文

    wiki.content_pageids.clear()
    second = run_operator_update(library)
    assert second.status == what_library.STATUS_PUBLISHED, second.error
    assert wiki.content_pageids == []  # 同修订：正文零抓取
    assert second.wiki_pages == 3
    assert second.wiki_changed is False
    assert second.wiki_digest == first.wiki_digest
    collect_reason = next(reason for reason in second.reasons if reason["code"] == "wiki_collect")
    assert collect_reason["fetched"] == 0
    assert collect_reason["reused"] == 3

    # 只改秘纹页的修订号：只重抓那一页，其余仍复用
    wiki.pages[what_parse.WIKI_NS_SIGIL]["revid"] = 6202
    wiki.content_pageids.clear()
    third = run_operator_update(library)
    assert third.status == what_library.STATUS_PUBLISHED, third.error
    assert wiki.content_pageids == [5102]
    collect_reason = next(reason for reason in third.reasons if reason["code"] == "wiki_collect")
    assert collect_reason["fetched"] == 1
    assert collect_reason["reused"] == 2
    assert third.wiki_changed is True


@pytest.mark.parametrize(
    ("failure", "expected_reason"),
    [("transport", "network_error"), ("rate_limited", "rate_limited")],
)
def test_operator_update_wiki_collect_failure_keeps_old_generation(tmp_path, failure, expected_reason):
    """wiki 采集失败：不发布半成品、不静默退回单源，旧指针逐字节保留并如实报告。

    失败码固定 `wiki_collect_failed`，原因（网络错/429 用尽）写进 reasons 与 error，
    由插件现有的进度/失败报告通道送给操作员；旧快照清单也不被改写。
    """
    gamekee = FakeGameKee()
    gamekee.add(3001, "优叶", nodes=TRAVELER_NODES)
    root = tmp_path / "data"
    wiki = FakeWikiUpstream()
    snapshot_dir = root / what_library.WIKI_SNAPSHOT_DIRNAME
    library = what_library.WhatLibrary(
        root,
        fetch=gamekee.fetch,
        clock=Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_client=wiki_client_for(wiki),
    )

    good = run_operator_update(library)
    assert good.status == what_library.STATUS_PUBLISHED, good.error
    pointer_before = (root / what_library.POINTER_NAME).read_bytes()
    manifest_before = (snapshot_dir / "manifest.json").read_bytes()

    wiki.fail = failure
    failed = run_operator_update(library)
    assert failed.status == what_library.STATUS_FAILED
    assert failed.error_code == "wiki_collect_failed"
    assert failed.stage == "wiki"
    assert failed.old_generation_ready is True
    assert failed.previous_generation == good.generation
    assert expected_reason in (failed.error or "")

    # 不发布、不切库、不退回单源：指针与原快照清单一个字节都没动
    assert (root / what_library.POINTER_NAME).read_bytes() == pointer_before
    assert pointer_of(root)["generation"] == good.generation
    assert len(generations_of(root)) == 1
    assert (snapshot_dir / "manifest.json").read_bytes() == manifest_before
    stopped = next(reason for reason in failed.reasons if reason["code"] == "wiki_collect_failed")
    assert expected_reason in stopped["detail"]

    # 旧代仍可读
    with library.open_current() as (conn, generation):
        assert generation.name == good.generation
        assert conn.execute("SELECT COUNT(*) FROM article").fetchone()[0] >= 1

