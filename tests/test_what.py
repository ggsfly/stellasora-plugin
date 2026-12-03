#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stellasora_what 全链路离线验收：分代读写、离线解析/建库/查询、混合检索与 TQ1–TQ12。

合并自 test_what_library.py / test_what_offline.py / test_what_rag.py 以及
test_wiki_collect.py / test_wiki_parse.py / test_wiki_db.py / test_wiki_query.py /
test_wiki_integration.py：统一 fixture、共享合成记录与 v2 DDL，保留各分区原有的断言。
全部测试零联网：分代读写用系统临时目录 + 注入的假 HTTP；离线解析与混合检索只读
`.zcode/what-research/20261125-full` 快照；其余测试用小块内联 JSON、临时 SQLite 与注入的
假 MediaWiki / GameKee 上游。

运行：
    F:/MaiBot/.venv/Scripts/python.exe -X utf8 -B tests/test_what.py
    F:/MaiBot/.venv/Scripts/python.exe -X utf8 -B -m pytest -p no:cacheprovider tests -v

覆盖：
  A. 分代读写 —— 首次建库 / 无库（pending）/ 损坏（corrupt）分流、只读代固定、旧代保留，
     增量分桶（新增 / 重抓 / 复用 / 删除 / 等戳抽验轮换与等戳异文）、清单异常、上游异常、
     发布闸门、刷新重入、出站白名单 / 串行间隔 / 响应体积上限。
  B. 离线闭环 —— 双格式分派、显式状态分流、等级类型混杂、主辅位分块、表格纯图、术语方向、
     媒体三层与角色判定、精确等级、多候选、FTS 跨标点假命中复核、无源字段不吞其它字段；
     并从 722 快照抽样 715315 / 708439 / 728502 / 717070 / 705924 / 704594 断言。
  C. 混合检索 —— 真实快照建库后的 TQ1–TQ12 黄金问句、音近错别字澄清、时区格式化、
     秘纹主辅位、缺失 CV 隔离、可选向量依赖降级；官方漫画与小剧场统一走 gamekee 211512。
  D. Wiki 采集 —— 多字段 continue 续页透传、断点续抓、同修订不拉正文、撤页对账、缺页、
     重复项、429 限流、续页标记失效重扫、离线重放与「不返回可误用的部分成功」。
  E. Wiki 解析 —— 三族 schema 分派、面板 90/91、潜能 9/13 档、倍率单位与次数、秘纹三种效果、
     材料字段不解析、礼物待关联、来源可回指、API 响应入口。
  F. Wiki 合库 —— 源身份、全半角异格、同名不同类、未决主体映射、同值双出处、冲突单值、
     礼物正式名关联、心钥去重、FTS 不泄露类别与 dating、材料字段不进发布库。
  G. Wiki 查询 —— 缺省档 90/90/10、潜能 10/9/6、秘纹主位辅位、鹿鸣协奏门槛、混合等级轴、
     礼物五问句、冲突只答 wiki 值、v2 旧代只读。
  H. Wiki 集成 —— 离线双源 build、仅 wiki 变化建新代、发布闸门、快照单遍读取与哈希校验、
     身份冲突、并发刷新、操作员更新与采集失败保留旧代。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from unittest import mock
import asyncio
import copy
import email.utils
import hashlib
import json
import math
import pytest
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import what_cards  # noqa: E402
import what_db  # noqa: E402
import what_embed  # noqa: E402
import what_library  # noqa: E402
import what_offline  # noqa: E402
import what_parse  # noqa: E402
import what_query  # noqa: E402
import what_rag  # noqa: E402
import what_sigil_contract  # noqa: E402
import what_source_policy  # noqa: E402
import what_wiki_collect as collect  # noqa: E402

HOW_OWNED = 714580  # gamekee.ELEMENT_PAGES['water']，how 正在消费的属性页
BASE_TIME = datetime(2026, 11, 26, 3, 0, 0, tzinfo=timezone.utc)
SNAPSHOT = ROOT / ".zcode" / "what-research" / "20261125-full"

_SNAPSHOT_PARSE_CACHE: Optional[Tuple[List[Any], List[Any], Dict[str, Any]]] = None


# ---------------------------------------------------------------- 内容 fixture


def simple_editor(text: str) -> Dict[str, Any]:
    return {"type": "simpleEditor", "data": [{"type": "paragraph", "children": [{"text": text}]}]}


def rich_paragraph(*kids: Any) -> Dict[str, Any]:
    return {"type": "paragraph", "children": list(kids)}


def image_node(url: str, **extra: Any) -> Dict[str, Any]:
    node: Dict[str, Any] = {"type": "image", "src": url, "children": [{"text": ""}]}
    node.update(extra)
    return node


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
                    "level": level,  # 故意保留 int / str 混杂
                    "levelInfoList": [
                        {"title": simple_editor("攻击"), "content": simple_editor(str(atk))},
                        {"title": simple_editor("生命"), "content": simple_editor(str(hp))},
                    ],
                }
                for level, atk, hp in levels
            ],
        },
    )


def skill_info(title: str, entries: Sequence[Sequence[Any]]) -> Dict[str, Any]:
    return illustrated(
        "skill-info",
        {
            "title": title,
            "isShowTabs": False,
            "tabs": [],
            "skillList": [
                {
                    "name": simple_editor(name) if name else {"type": "simpleEditor", "data": []},
                    "desc": simple_editor(desc),
                }
                for name, desc in entries
            ],
        },
    )


TRAVELER_NODES = [
    profile_block([("生日", "3月5日"), ("所属", "地理协会")]),
    fight_info([(1, 100, 700), ("90", 7484, 51179)]),
]
SIGIL_NODES = [
    skill_info("主位效果", [("梦幻泡影", "全队水系伤害提升6%。")]),
    skill_info("辅位效果", [("", "进入星塔时，获得水之音3个。")]),
]
MEDIA_ONLY_NODES = [rich_paragraph(image_node("//cdnimg-v2.gamekee.com/a.png"))]
AMBAR_NODES = [profile_block([("生日", "7月7日")])]


# ---------------------------------------------------------------- 快照解析（只读缓存）


def _get_snapshot_parsed() -> Tuple[List[Any], List[Any], Dict[str, Any]]:
    """整份真实快照只解析一次并缓存；调用方各自 deepcopy，避免跨用例互相污染。"""
    global _SNAPSHOT_PARSE_CACHE
    if _SNAPSHOT_PARSE_CACHE is None:
        articles, entries, report = what_offline.parse_snapshot(SNAPSHOT)
        _SNAPSHOT_PARSE_CACHE = (articles, entries, report)
    return _SNAPSHOT_PARSE_CACHE



# ---------------------------------------------------------------- 假上游


class Game:
    """一份可控的假 wiki：树 + 清单 + 详情都按真实响应外壳生成。"""

    def __init__(self) -> None:
        self.articles = {}
        self.page_size = 100
        self.duplicate_first_row = False
        self.list_inserted = []

    def add(self, cid, name, *, section="旅人图鉴", type=4, updated_at=1795000000,
            nodes=None, in_tree=None) -> None:
        self.articles[cid] = {
            "cid": cid,
            "name": name,
            "section": section,
            "type": type,
            "updated_at": updated_at,
            "nodes": nodes if nodes is not None else [rich_paragraph({"text": f"{name}正文"})],
            "in_tree": (section is not None) if in_tree is None else in_tree,
        }

    def remove(self, cid) -> None:
        self.articles.pop(cid, None)

    def touch(self, cid, updated_at) -> None:
        self.articles[cid]["updated_at"] = updated_at

    def set_nodes(self, cid, nodes) -> None:
        self.articles[cid]["nodes"] = nodes

    def set_type(self, cid, type_) -> None:
        self.articles[cid]["type"] = type_

    # -- 响应外壳

    def tree_payload(self) -> dict:
        groups = {}
        for cid, article in self.articles.items():
            if not article["in_tree"]:
                continue
            groups.setdefault(article["section"], []).append((cid, article["name"]))
        data = []
        for index, (section, items) in enumerate(groups.items()):
            node_id = 2000 + index
            data.append(
                {
                    "id": node_id,
                    "name": section,
                    "type": 1,
                    "child": [
                        {"id": 3000 + offset, "name": name, "pid": node_id,
                         "content_id": cid, "type": 1, "child": None}
                        for offset, (cid, name) in enumerate(items)
                    ],
                }
            )
        return {"code": 0, "msg": "成功", "data": data}

    def list_rows(self) -> list:
        rows = [
            {
                "id": cid,
                "type": article["type"],
                "title": article["name"],
                "updated_at": article["updated_at"],
                "entry_id": 9000 + cid,
                "summary": "",
                "image_num": 0,
                "word_count": 10,
            }
            for cid, article in self.articles.items()
        ]
        rows.sort(key=lambda row: row["id"])
        if self.duplicate_first_row and rows:
            rows.insert(1, dict(rows[0]))
        return rows

    def page_count(self) -> int:
        return max(1, math.ceil(len(self.list_rows()) / self.page_size))

    def page_payload(self, page_no: int) -> dict:
        rows = self.list_rows()
        start = (page_no - 1) * self.page_size
        return {
            "code": 0,
            "msg": "",
            "data": rows[start:start + self.page_size],
            "meta": {
                "request_id": "request:test",
                "pagination": {
                    "page_no": page_no,
                    "limit": self.page_size,
                    "page_total": self.page_count(),
                    "total": len(rows),
                },
            },
        }

    def detail_payload(self, cid) -> dict | None:
        article = self.articles.get(cid)
        if article is None:
            return None
        return {
            "code": 0,
            "msg": "成功",
            "data": {
                "id": cid,
                "content_id": cid,
                "type": article["type"],
                "title": article["name"],
                "summary": "",
                "entry_id": 9000 + cid,
                "image_num": 0,
                "word_count": 10,
                "updated_at": article["updated_at"],
                "content_json": json.dumps(article["nodes"], ensure_ascii=False),
            },
        }


def http_date(moment: datetime) -> str:
    """把时刻写成上游真实写法（RFC 1123、GMT）。"""
    return email.utils.format_datetime(moment).replace("+0000", "GMT")


def json_response(payload: Dict[str, Any]) -> what_library.FetchResponse:
    return what_library.FetchResponse(
        status=200,
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"content-type": "application/json; charset=utf-8"},
    )


class FakeGameKee:
    """注入式传输层：记录每次请求，可按 key 注入失败/异文/慢动作钩子。"""

    def __init__(self, game: Game) -> None:
        self.game = game
        self.calls = []
        self.after_call = None      # Callable[[str], None]，在返回响应前调用
        self.overrides = {}         # key -> FetchResponse | callable
        self.flaky = {}             # key -> {"response": FetchResponse, "times": n}

    def key_for(self, path: str, query) -> str:
        if path == what_library.TREE_PATH:
            return "tree"
        if path == what_library.LIST_PATH:
            page_no = int((query.get("page_no") or ["1"])[0])
            return f"page:{page_no}"
        if path == what_library.HOME_INDEX_PATH:
            return "home"
        if path == what_library.INDEX_V2_PATH:
            return "index_v2"
        if path == what_library.CDK_LIST_PATH:
            sid = (query.get("server_id") or ["132"])[0]
            page_no = int((query.get("page_no") or ["1"])[0])
            return f"cdk:{sid}:{page_no}"
        if path.startswith("/v1/content/detail/"):
            return f"detail:{path.rsplit('/', 1)[-1]}"
        return f"other:{path}"

    def home_payload(self) -> dict:
        return {"code": 0, "msg": "成功", "data": []}

    def index_v2_payload(self) -> dict:
        return {
            "code": 0,
            "msg": "成功",
            "data": [
                {
                    "module": {"id": 0, "type": 19, "name": "区服"},
                    "list": [{"id": 132, "name": "国服"}, {"id": 133, "name": "国际服"}],
                },
                {
                    "module": {"id": 16575, "type": 6, "name": "公告"},
                    "list": {"132": [], "133": []},
                },
            ],
        }

    def cdk_payload(self, sid: str) -> dict:
        rows = (
            [
                {"id": 835, "code": "LEAFIA", "content": "星之砂*100", "end_at": 1796313600, "created_at": 1794560001, "type": 0},
                {"id": 746, "code": "1stanniv", "content": "星之砂*100", "end_at": 0, "created_at": 1792501399, "type": 0},
            ]
            if sid == "132"
            else []
        )
        return {"code": 0, "msg": "", "data": rows, "meta": {"pagination": {"page_no": 1, "limit": 50, "page_total": 1, "total": len(rows)}}}

    def fetch(self, url, *, max_bytes, timeout):
        parsed = urllib.parse.urlparse(url)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        key = self.key_for(path, query)
        self.calls.append(
            {"url": url, "path": path, "key": key, "max_bytes": max_bytes, "timeout": timeout}
        )
        if self.after_call is not None:
            self.after_call(key)

        flaky = self.flaky.get(key)
        if flaky and flaky["times"] > 0:
            flaky["times"] -= 1
            return flaky["response"]

        override = self.overrides.get(key)
        if override is not None:
            return override() if callable(override) else override

        if key == "tree":
            return json_response(self.game.tree_payload())
        if key == "home":
            return json_response(self.home_payload())
        if key == "index_v2":
            return json_response(self.index_v2_payload())
        if key.startswith("cdk:"):
            parts = key.split(":")
            return json_response(self.cdk_payload(parts[1]))
        if key.startswith("page:"):
            return json_response(self.game.page_payload(int(key.split(":", 1)[1])))
        if key.startswith("detail:"):
            payload = self.game.detail_payload(int(key.split(":", 1)[1]))
            if payload is None:
                return what_library.FetchResponse(status=404)
            return json_response(payload)
        return what_library.FetchResponse(status=404)

    def detail_calls(self):
        return [call for call in self.calls if call["key"].startswith("detail:")]

    def detail_ids(self):
        return [int(call["key"].split(":", 1)[1]) for call in self.detail_calls()]


class Clock:
    """每次读表 +1 秒，便于断言时间戳单调前进。"""

    def __init__(self, start=BASE_TIME) -> None:
        self.now = start

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


class FixedClock:
    """恒定时钟：反复读表都返回同一时刻，冷却秒数可精确断言（不卡壁钟）。"""

    def __init__(self, now=BASE_TIME) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Sleeper:
    def __init__(self) -> None:
        self.calls = []

    def __call__(self, seconds) -> None:
        self.calls.append(round(float(seconds), 3))


# ---------------------------------------------------------------- 基础场景


def build_game(**overrides) -> Game:
    game = Game()
    game.add(1001, "优叶", section="旅人图鉴", nodes=TRAVELER_NODES)
    game.add(1002, "泡沫", section="秘纹图鉴", nodes=SIGIL_NODES)
    game.add(1003, "加载漫画", section="攻略区", nodes=MEDIA_ONLY_NODES)
    game.add(HOW_OWNED, "水系阵容推荐", section=None, in_tree=False)
    game.add(1004, "其它类型条目", section=None, in_tree=False, type=1)
    for key, value in overrides.items():
        setattr(game, key, value)
    return game

# ================================================================ Wiki 测试共享脚手架


_WIKI_V2_CORE_SCHEMA = """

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
  content_id     INTEGER REFERENCES article(content_id),
  entry_id       INTEGER,
  source_path    TEXT NOT NULL
);
CREATE TABLE alias(
  alias_norm TEXT NOT NULL,
  alias_raw  TEXT NOT NULL DEFAULT '',
  entity_id  INTEGER NOT NULL REFERENCES entity(entity_id),
  origin     TEXT NOT NULL,
  scope      TEXT NOT NULL DEFAULT 'global',
  PRIMARY KEY(alias_norm, entity_id, scope)
);
CREATE TABLE fact(
  entity_id   INTEGER NOT NULL REFERENCES entity(entity_id),
  field_key   TEXT NOT NULL,
  qualifier   TEXT NOT NULL DEFAULT '',
  ordinal     INTEGER NOT NULL,
  content_id  INTEGER NOT NULL REFERENCES article(content_id),
  source_path TEXT NOT NULL,
  value_text  TEXT NOT NULL,
  extra_json  TEXT,
  PRIMARY KEY(entity_id, field_key, qualifier, ordinal)
);

"""

_WIKI_V2_QUERY_SCHEMA = """
CREATE TABLE media_ref(
  content_id    INTEGER NOT NULL REFERENCES article(content_id),
  source_path   TEXT NOT NULL,
  ordinal       INTEGER NOT NULL,
  entity_id     INTEGER REFERENCES entity(entity_id),
  kind          TEXT NOT NULL,
  group_label   TEXT,
  locale        TEXT,
  label         TEXT,
  url           TEXT NOT NULL,
  role          TEXT NOT NULL,
  role_evidence TEXT NOT NULL,
  role_status   TEXT NOT NULL,
  node_path     TEXT,
  side          TEXT,
  equivalent_text TEXT,
  PRIMARY KEY(content_id, source_path, ordinal)
);
CREATE TABLE art_catalog(
  entity_id           INTEGER NOT NULL REFERENCES entity(entity_id),
  content_id          INTEGER NOT NULL REFERENCES article(content_id),
  role                TEXT NOT NULL,
  group_label         TEXT NOT NULL,
  group_order         INTEGER NOT NULL,
  image_count         INTEGER NOT NULL,
  total_unique_images INTEGER NOT NULL,
  PRIMARY KEY(entity_id, content_id, role, group_label)
);
CREATE TABLE chunk(
  chunk_id    INTEGER PRIMARY KEY,
  content_id  INTEGER NOT NULL REFERENCES article(content_id),
  source_path TEXT NOT NULL,
  scope       TEXT NOT NULL,
  heading     TEXT NOT NULL,
  block_kind  TEXT NOT NULL,
  body        TEXT NOT NULL,
  seg         TEXT NOT NULL
);
CREATE TABLE rag_doc(
  doc_id       INTEGER PRIMARY KEY,
  doc_key      TEXT NOT NULL UNIQUE,
  doc_kind     TEXT NOT NULL,
  entity_id    INTEGER,
  content_id   INTEGER,
  entry_id     INTEGER,
  title        TEXT NOT NULL,
  aliases_text TEXT NOT NULL DEFAULT '',
  tree_path    TEXT NOT NULL DEFAULT '',
  summary      TEXT NOT NULL DEFAULT '',
  source_url   TEXT NOT NULL,
  visibility   TEXT NOT NULL DEFAULT 'active'
);
CREATE TABLE rag_chunk(
  chunk_id          INTEGER PRIMARY KEY,
  doc_id            INTEGER NOT NULL REFERENCES rag_doc(doc_id),
  content_id        INTEGER,
  source_paths_json TEXT NOT NULL,
  heading_path      TEXT NOT NULL DEFAULT '',
  body              TEXT NOT NULL,
  seg_tokens        TEXT NOT NULL,
  chunk_hash        TEXT NOT NULL,
  embed_text        TEXT NOT NULL
);
CREATE TABLE link_ref(
  link_id      INTEGER PRIMARY KEY,
  content_id   INTEGER NOT NULL REFERENCES article(content_id),
  source_path  TEXT NOT NULL,
  link_kind    TEXT NOT NULL,
  anchor_text  TEXT NOT NULL,
  url          TEXT NOT NULL,
  raw_url      TEXT,
  target_cid   INTEGER,
  target_entry_id INTEGER,
  table_row    INTEGER,
  table_col    INTEGER,
  heading      TEXT
);
CREATE TABLE term(
  lookup_norm      TEXT NOT NULL,
  lang             TEXT NOT NULL,
  display_term     TEXT NOT NULL,
  meaning_text     TEXT NOT NULL,
  translation_text TEXT,
  content_id       INTEGER NOT NULL REFERENCES article(content_id),
  source_path      TEXT NOT NULL,
  PRIMARY KEY(lookup_norm, lang, content_id, source_path)
);
CREATE TABLE jieba_vocab(
  term TEXT PRIMARY KEY,
  freq INTEGER NOT NULL DEFAULT 3000
);

"""



# ---------------------------------------------------------------- Wiki 采集：假上游


# ---------------------------------------------------------------- 假上游


def _body(payload: Dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _page(
    *,
    pageid: int,
    ns: int,
    title: str,
    revid: int,
    timestamp: str,
    content: Optional[str] = None,
) -> Dict[str, Any]:
    page: Dict[str, Any] = {
        "pageid": pageid,
        "ns": ns,
        "title": title,
        "lastrevid": revid,
        "revisions": [{"revid": revid, "parentid": 0, "timestamp": timestamp}],
    }
    if content is not None:
        page["revisions"][0]["slots"] = {
            "main": {"contentmodel": "wikitext", "contentformat": "text/x-wiki", "content": content}
        }
    return page


class FakeWiki:
    """假 MediaWiki：按 (kind, 续页标记, pageids) 生成响应，记录每次真实请求。"""

    def __init__(self, catalog: Dict[int, List[Dict[str, Any]]], *, max_batch: int = 500) -> None:
        self.catalog = catalog
        self.max_batch = max_batch
        self.calls: List[Dict[str, Any]] = []
        self.overrides: Dict[str, Any] = {}
        self.failures: Dict[str, List[Any]] = {}
        self.body_overrides: Dict[int, Tuple[int, str]] = {}
        self.removed: set[int] = set()
        # 正文阶段直接不返回（模拟响应里被漏掉）
        self.drop_pageids: set[int] = set()
        # 正文阶段返回 missing:true（模拟扫描后又被撤页/改重定向）
        self.missing_pageids: set[int] = set()
        # 这些 (kind, ns) 的第一次扫描会忽略续页标记、从头再发一遍（真实 MediaWiki 在
        # 标记失效时的行为），复扫时恢复正常：用来验证「标记失效 → 重扫清单」这条路径。
        self.stale: set[Tuple[str, int]] = set()
        self._tripped: set[Tuple[str, int]] = set()

    # -- 目录维护 --------------------------------------------------

    def pageids(self, ns: int) -> List[int]:
        return [page["pageid"] for page in self.pages(ns)]

    def pages(self, ns: int) -> List[Dict[str, Any]]:
        return [page for page in self.catalog[ns] if page["pageid"] not in self.removed]

    def bump(self, ns: int, pageid: int, *, revid: int, timestamp: str) -> None:
        for page in self.catalog[ns]:
            if page["pageid"] == pageid:
                page["lastrevid"] = revid
                page["revisions"][0]["revid"] = revid
                page["revisions"][0]["timestamp"] = timestamp

    def _ignores_continue(self, kind: str, ns: int, *, param: str, params: Dict[str, str]) -> bool:
        key = (kind, ns)
        if key not in self.stale or key in self._tripped:
            return False
        if param not in params:
            return False
        self._tripped.add(key)
        return True

    # -- 响应构造 --------------------------------------------------

    @staticmethod
    def _params(url: str) -> Dict[str, str]:
        return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}

    def _kind(self, params: Dict[str, str]) -> str:
        if params.get("list") == "allpages":
            return "listing"
        if params.get("generator") == "allpages":
            return "revision" if "content" not in params.get("rvprop", "") else "content-scan"
        return "content"

    def _ns(self, params: Dict[str, str]) -> int:
        for key in ("apnamespace", "gapnamespace"):
            if key in params:
                return int(params[key])
        return 0

    def _listing(self, params: Dict[str, str]) -> Dict[str, Any]:
        ns = self._ns(params)
        limit = min(int(params.get("aplimit", "500")), self.max_batch)
        start = params.get("apcontinue")
        stale = self._ignores_continue("listing", ns, param="apcontinue", params=params)
        rows = [
            {"pageid": page["pageid"], "ns": page["ns"], "title": page["title"]}
            for page in sorted(self.pages(ns), key=lambda item: item["title"])
        ]
        index = 0
        if start and not stale:
            titles = [row["title"] for row in rows]
            index = titles.index(start) if start in titles else 0
        window = rows[index : index + limit]
        payload: Dict[str, Any] = {"batchcomplete": True, "query": {"allpages": window}}
        if index + limit < len(rows):
            payload["continue"] = {"apcontinue": rows[index + limit]["title"], "continue": "-||"}
        return payload

    def _revisions(self, params: Dict[str, str]) -> Dict[str, Any]:
        ns = self._ns(params)
        limit = min(int(params.get("gaplimit", "500")), self.max_batch)
        start = params.get("gapcontinue")
        stale = self._ignores_continue("revision", ns, param="gapcontinue", params=params)
        rows = sorted(self.pages(ns), key=lambda item: item["title"])
        index = 0
        if start and not stale:
            titles = [row["title"] for row in rows]
            index = titles.index(start) if start in titles else 0
        window = rows[index : index + limit]
        payload: Dict[str, Any] = {"batchcomplete": True, "query": {"pages": [dict(row) for row in window]}}
        if index + limit < len(rows):
            payload["continue"] = {"gapcontinue": rows[index + limit]["title"], "continue": "gapcontinue||"}
        return payload

    def _content(self, params: Dict[str, str]) -> Dict[str, Any]:
        wanted = [int(token) for token in params["pageids"].split("|")]
        by_id = {page["pageid"]: page for page in self.catalog[self._ns_from_ids(wanted)]} if wanted else {}
        pages: List[Dict[str, Any]] = []
        for pageid in wanted:
            if pageid in self.drop_pageids:
                continue
            if pageid in self.missing_pageids:
                pages.append({"ns": 0, "title": f"已撤页{pageid}", "missing": True})
                continue
            if pageid in self.body_overrides:
                revid, content = self.body_overrides[pageid]
                source = by_id.get(pageid) or {}
                pages.append(
                    {
                        "pageid": pageid,
                        "ns": source.get("ns", 0),
                        "title": source.get("title", f"页{pageid}"),
                        "lastrevid": revid,
                        "revisions": [
                            {
                                "revid": revid,
                                "timestamp": "2026-01-01T00:00:00Z",
                                "slots": {"main": {"content": content}},
                            }
                        ],
                    }
                )
                continue
            page = by_id.get(pageid)
            if page is None or pageid in self.removed:
                pages.append({"ns": 0, "title": f"已撤页{pageid}", "missing": True})
                continue
            enriched = dict(page)
            enriched["revisions"] = [
                {
                    "revid": page["revisions"][0]["revid"],
                    "parentid": 0,
                    "timestamp": page["revisions"][0]["timestamp"],
                    "slots": {
                        "main": {
                            "contentmodel": "wikitext",
                            "contentformat": "text/x-wiki",
                            "content": _body({"id": pageid, "name": page["title"].split(":", 1)[-1]}),
                        }
                    },
                }
            ]
            pages.append(enriched)
        return {"batchcomplete": True, "query": {"pages": pages}}

    def _ns_from_ids(self, wanted: List[int]) -> int:
        for ns, pages in self.catalog.items():
            ids = {page["pageid"] for page in pages}
            if ids & set(wanted):
                return ns
        return 0

    # -- 传输接口 --------------------------------------------------

    def fetch(self, url: str, *, max_bytes: int, timeout: float) -> collect.WikiResponse:
        params = self._params(url)
        kind = self._kind(params)
        self.calls.append({"kind": kind, "params": params, "url": url})

        queue = self.failures.get(kind)
        if queue:
            head = queue[0]
            if isinstance(head, int):
                queue.pop(0)
                return collect.WikiResponse(status=head, headers={"retry-after": "7"})
            queue.pop(0)
            return head

        override = self.overrides.get(kind)
        if override is not None:
            if isinstance(override, collect.WikiResponse):
                return override
            payload = override(params)
            return collect.WikiResponse(status=200, body=json.dumps(payload, ensure_ascii=False).encode())

        if kind == "listing":
            payload = self._listing(params)
        elif kind in ("revision", "content-scan"):
            payload = self._revisions(params)
        else:
            payload = self._content(params)
        return collect.WikiResponse(
            status=200, body=json.dumps(payload, ensure_ascii=False).encode("utf-8")
        )

    # -- 断言辅助 --------------------------------------------------

    def count(self, kind: str) -> int:
        return sum(1 for call in self.calls if call["kind"] == kind)

    def content_pageids(self) -> List[int]:
        out: List[int] = []
        for call in self.calls:
            if call["kind"] == "content":
                out.extend(int(token) for token in call["params"]["pageids"].split("|"))
        return out


def build_catalog(counts: Dict[int, int] = None) -> Dict[int, List[Dict[str, Any]]]:
    """活动两族（3000/3004）默认小样本；也可按显式映射构造历史诊断样本。"""
    counts = counts or {3000: 3, 3004: 5}
    labels = {3000: "旅人详情", 3002: "秘纹详情", 3004: "道具详情"}
    catalog: Dict[int, List[Dict[str, Any]]] = {}
    pageid = 100
    for ns, total in counts.items():
        rows: List[Dict[str, Any]] = []
        for index in range(total):
            pageid += 1
            rows.append(
                _page(
                    pageid=pageid,
                    ns=ns,
                    title=f"{labels[ns]}:条目{index + 1}",
                    revid=1000 + pageid,
                    timestamp="2026-07-20T09:10:18Z",
                )
            )
        catalog[ns] = rows
    return catalog


def make_collector(
    root: Path, fake: FakeWiki, *, client: Optional[collect.WikiClient] = None
) -> collect.Collector:
    return collect.Collector(
        root,
        client=client
        or collect.WikiClient(fetch=fake.fetch, sleep=lambda seconds: None),
    )


class WikiCollectorTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "snapshot"
        self.fake = FakeWiki(build_catalog())

    def manifest(self) -> Dict[str, Any]:
        return json.loads((self.root / collect.MANIFEST_NAME).read_text(encoding="utf-8"))

    def run_collect(self) -> collect.CollectReport:
        return make_collector(self.root, self.fake).collect()


# ---------------------------------------------------------------- 用例


# ---------------------------------------------------------------- Wiki 解析：样本构造


# ---------------------------------------------------------------- 样本构造


def _wiki_parse_traveler_doc(**overrides: Any) -> Dict[str, Any]:
    """一份最小旅人详情：42 名旅人共有键 + 可覆盖的局部结构。"""
    doc: Dict[str, Any] = {
        "id": 139,
        "name": "艾蕾",
        "star": "5",
        "element": "水",
        "elementId": "1",
        "faction": ["自由旅人"],
        "position": ["先锋"],
        "distance": "近战",
        "archive": {
            "name": "艾蕾",
            "skill": "衣物缝纫、治疗外伤",
            "reason": "孩子们需要我的照顾。",
            "salary": "委托就先不接啦",
            "weapon": "柴刀与晾衣杆",
            "address": "米拉什小镇-雏菊孤儿院",
            "birthday": "3月21日",
            "experience": "██",
            "affiliation": "自由旅人",
        },
        "talents": [
            {
                "icon": "",
                "name": "特殊清扫工具",
                "background": "1",
                "description": "艾蕾技能暴击率提升<color=#0abec5>15%</color>。",
            }
        ],
        "abilities": [
            {
                "name": "家务用重斩",
                "icons": ["a.png", "b.png", "c.png"],
                "effect": "普",
                "levels": [
                    {
                        "level": 1,
                        "description": "三段：攻击力<color=#fb8037>6.8%x2</color>水系普攻伤害",
                    },
                    {
                        "level": 2,
                        "description": "三段：攻击力<color=#fb8037>7.8%x2</color>水系普攻伤害",
                    },
                ],
            }
        ],
        "potentials": [
            {
                "tag": "核心潜能",
                "name": "快速清扫",
                "Build": "艾蕾主控流派1",
                "icons": [],
                "effect": "主控",
                "levels": [{"level": 1, "description": "固定描述，不分级。"}],
                "cornericon": "",
                "image_name": "",
            }
        ],
        "advanceMaterials": [],
        "skillUpgradeMaterials": [],
        "gifts": {"hate": [], "prefer": []},
        "dating": [],
        "levelMap": {},
        "customAttrs": {},
    }
    doc.update(overrides)
    return doc


def _wiki_parse_panel_map(max_level: int, *, extra_equal_to_last: bool = False) -> Dict[str, Any]:
    """生成 1..max_level 的面板；`extra_equal_to_last` 再加一个与末档逐值相同的键。"""
    out: Dict[str, Any] = {}
    for level in range(1, max_level + 1):
        out[str(level)] = {
            "Hp": 1000 + level,
            "Atk": 100 + level,
            "Def": 190,
            "CritRate": "5%",
            "CritPower": "150%",
        }
    if extra_equal_to_last:
        out[str(max_level + 1)] = dict(out[str(max_level)])
    return out


def _wiki_parse_sigil_doc(**overrides: Any) -> Dict[str, Any]:
    doc: Dict[str, Any] = {
        "id": 212008,
        "name": "泡沫",
        "note": ["水之音"],
        "star": "3",
        "tags": ["801"],
        "avatar": "avatar.png",
        "noteId": ["90018"],
        "poster": "poster.png",
        "element": "水",
        "levelMap": {
            "1": {
                "sub_attname": "生命",
                "main_attname": "攻击力",
                "sub_attvalue": "50",
                "main_attvalue": "5",
            }
        },
        "position": ["元素"],
        "elementId": "1",
        "subEffects": [
            {
                "id": "90018",
                "icon": "note.png",
                "name": "水之音",
                "level": "8",
                "description": "每个提升0.3%水系伤害",
            }
        ],
        "mainEffects": [
            {
                "name": "涌水泡沫",
                "icons": [],
                # 实测主位效果是 1..6 连续六档（泡沫 6% → 12%）
                "levels": [
                    {"level": str(level), "description": f"全队水系伤害提升<color=#ec6d21>{step}%</color>。"}
                    for level, step in (
                        (1, "6"), (2, "7.2"), (3, "8.4"), (4, "9.6"), (5, "10.8"), (6, "12")
                    )
                ],
            }
        ],
        "secondaryEffects": [],
        "customAttrs": {},
    }
    doc.update(overrides)
    return doc


def _wiki_parse_item_doc(**overrides: Any) -> Dict[str, Any]:
    doc: Dict[str, Any] = {
        "id": 33033,
        "name": "奢豪风枪",
        "desc": "用于赠礼，可提升旅人2000点默契。",
        "icon": "https://example.invalid/Icon/Item/item_33033.png",
        "rarity": 1,
        "literary": "极其昂贵的日用神器，仅出现在名门贵族或传奇偶像艺人的闺房中。",
    }
    doc.update(overrides)
    return doc


def _parse_wiki_test_page(doc: Dict[str, Any], *, namespace: int, pageid: int = 1, revid: int = 2) -> Any:
    return what_parse.parse_wiki_page(
        doc,
        namespace=namespace,
        pageid=pageid,
        title="测试页",
        revid=revid,
    )


def _wiki_parse_facts_of(page: Any, field_key: str) -> List[Any]:
    return [f for f in page.facts if f.field_key == field_key]


def _wiki_parse_note_codes(page: Any) -> List[str]:
    return [n.code for n in page.notes]


# ---------------------------------------------------------------- 1. schema 分派


# ---------------------------------------------------------------- Wiki 合库：两源样本


# ---------------------------------------------------------------- GameKee 侧桩件


def gk_article(
    content_id: int,
    *,
    title: str,
    entity_kind: str = "traveler",
    entity_name: Optional[str] = None,
    facts: Sequence[what_parse.Fact] = (),
    chunks: Sequence[what_parse.Chunk] = (),
    source_url: Optional[str] = None,
) -> what_parse.ParsedArticle:
    """最小 GameKee 文章：只带本测试关心的事实与块。"""
    return what_parse.ParsedArticle(
        content_id=content_id,
        title=title,
        title_alt=None,
        title_alt_source=None,
        summary=None,
        type=None,
        category="旅人图鉴",
        tree_path=f"/旅人图鉴/旅人图鉴/{title}",
        list_entry_id=None,
        detail_updated_at=None,
        list_updated_at=None,
        word_count=0,
        image_num=0,
        schema=None,
        status=what_parse.STATUS_OK,
        source_url=source_url or f"https://www.gamekee.com/stellasora/{content_id}.html",
        raw_sha256="0" * 64,
        raw_gzip=b"",
        entity_kind=entity_kind,
        entity_name=entity_name or title,
        entity_name_source="title",
        chunks=list(chunks),
        facts=list(facts),
        media=[],
        terms=[],
        links=[],
        pool_pairs=[],
        cv_rows=[],
        levels=[],
        stat_labels=[],
        blocks=[],
        notes=[],
    )


def gk_fact(field_key: str, value: str, qualifier: str = "", ordinal: int = 1, **extra: Any) -> what_parse.Fact:
    return what_parse.Fact(
        field_key=field_key,
        qualifier=qualifier,
        ordinal=ordinal,
        source_path=f"/{field_key}/value",
        value_text=value,
        extra=dict(extra),
    )


# ---------------------------------------------------------------- xtlrwiki 侧样本


def _wiki_db_traveler_doc(
    *,
    game_id: str = "139",
    name: str = "艾蕾",
    hp_level1: str = "100",
    hp_level90: str = "7484",
    gifts: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    dating: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    """42 名旅人共有键 + 1/90 两档面板 + 可选礼物。"""
    return {
        "id": game_id,
        "name": name,
        "star": "5",
        "element": "水",
        "elementId": "1",
        "faction": ["自由旅人"],
        "position": ["先锋"],
        "distance": "近战",
        "archive": {
            "name": name,
            "skill": "衣物缝纫",
            "reason": "孩子们需要我的照顾。",
            "salary": "委托就先不接啦",
            "weapon": "柴刀与晾衣杆",
            "address": "米拉什小镇-雏菊孤儿院",
            "birthday": "3月21日",
            "experience": "██",
            "affiliation": "自由旅人",
        },
        "talents": [
            {
                "icon": "",
                "name": "特殊清扫工具",
                "background": "1",
                "description": "艾蕾技能暴击率提升<color=#0abec5>15%</color>。",
            }
        ],
        "abilities": [
            {
                "name": "家务用重斩",
                "icons": [],
                "effect": "普",
                "levels": [
                    {"level": 1, "description": "三段：攻击力<color=#fb8037>6.8%x2</color>水系普攻伤害"},
                    {"level": 2, "description": "三段：攻击力<color=#fb8037>7.8%x2</color>水系普攻伤害"},
                ],
            }
        ],
        "potentials": [
            {
                "tag": "核心潜能",
                "name": "快速清扫",
                "Build": "艾蕾主控流派1",
                "icons": [],
                "effect": "主控",
                "levels": [{"level": 1, "description": "固定描述，不分级。"}],
                "cornericon": "",
                "image_name": "",
            }
        ],
        "advanceMaterials": [],
        "skillUpgradeMaterials": [],
        "gifts": gifts if gifts is not None else {"hate": [], "prefer": []},
        "dating": dating if dating is not None else [],
        "levelMap": {
            "1": {"Hp": hp_level1, "Atk": "100", "Def": "190", "CritRate": "5%", "CritPower": "150%"},
            "90": {"Hp": hp_level90, "Atk": "999", "Def": "190", "CritRate": "5%", "CritPower": "150%"},
        },
        "customAttrs": {},
    }


def _wiki_db_item_doc(
    *,
    game_id: str,
    name: str,
    desc: str = "用于赠礼，可提升旅人2000点默契。",
    literary: str = "",
    rarity: int = 1,
) -> Dict[str, Any]:
    return {
        "id": game_id,
        "name": name,
        "desc": desc,
        "icon": f"https://example.invalid/Icon/Item/item_{game_id}.png",
        "rarity": rarity,
        "literary": literary,
    }


def _wiki_db_sigil_doc(*, game_id: str = "212008", name: str = "泡沫") -> Dict[str, Any]:
    return {
        "id": game_id,
        "name": name,
        "note": ["水之音"],
        "star": "3",
        "tags": ["801"],
        "avatar": "avatar.png",
        "noteId": ["90018"],
        "poster": "poster.png",
        "element": "水",
        "levelMap": {
            "1": {"sub_attname": "生命", "main_attname": "攻击力", "sub_attvalue": "50", "main_attvalue": "5"}
        },
        "position": ["元素"],
        "elementId": "1",
        "subEffects": [
            {"id": "90018", "icon": "note.png", "name": "水之音", "level": "8", "description": "每个提升0.3%水系伤害"}
        ],
        "mainEffects": [
            {
                "name": "涌水泡沫",
                "icons": [],
                "levels": [
                    {"level": str(level), "description": f"全队水系伤害提升<color=#ec6d21>{step}%</color>。"}
                    for level, step in ((1, "6"), (2, "12"))
                ],
            }
        ],
        "secondaryEffects": [],
        "customAttrs": {},
    }


def _parse_wiki_db_page(doc: Dict[str, Any], *, namespace: int, pageid: int, title: str, revid: int = 7) -> Any:
    return what_parse.parse_wiki_page(
        doc, namespace=namespace, pageid=pageid, title=title, revid=revid
    )


def _wiki_db_build(
    tmp_path: Path,
    articles: Sequence[Any] = (),
    wiki_pages: Sequence[Any] = (),
    *,
    name: str = "t.sqlite3",
) -> Tuple[Path, Any]:
    db_path = tmp_path / name
    what_db.build_from_articles(db_path, list(articles), wiki_pages=list(wiki_pages) or None)
    return db_path, what_db.open_db(str(db_path), readonly=True)


# ---------------------------------------------------------------- 1. 源身份


# ---------------------------------------------------------------- Wiki 查询：小库夹具


# ---------------------------------------------------------------- 样本：三族页面


def _wiki_query_traveler_doc(
    *,
    game_id: str = "139",
    name: str = "艾蕾",
    panel_levels: Sequence[int] = (1, 90),
    ability_levels: Sequence[Tuple[int, str]] = (),
    potentials: Optional[List[Dict[str, Any]]] = None,
    gifts: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    talents: Optional[List[Dict[str, Any]]] = None,
    hp_level90: str = "7484",
    attack_level90: str = "999",
) -> Dict[str, Any]:
    """42 名旅人共有键 + 可指定档位覆盖的面板/能力/潜能。"""
    level_map = {
        str(level): {
            "Hp": hp_level90 if level == 90 else "100",
            "Atk": attack_level90 if level == 90 else "10",
            "Def": "190",
            "CritRate": "5%",
            "CritPower": "150%",
        }
        for level in panel_levels
    }
    return {
        "id": game_id,
        "name": name,
        "star": "5",
        "element": "水",
        "elementId": "1",
        "faction": ["自由旅人"],
        "position": ["先锋"],
        "distance": "近战",
        "archive": {
            "name": name,
            "skill": "衣物缝纫",
            "reason": "孩子们需要我的照顾。",
            "salary": "委托就先不接啦",
            "weapon": "柴刀与晾衣杆",
            "address": "米拉什小镇-雏菊孤儿院",
            "birthday": "3月21日",
            "experience": "██",
            "affiliation": "自由旅人",
        },
        "talents": talents
        if talents is not None
        else [
            {
                "icon": "",
                "name": "特殊清扫工具",
                "background": "1",
                "description": "艾蕾技能暴击率提升15%。",
            }
        ],
        "abilities": [
            {
                "name": "家务用重斩",
                "icons": [],
                "effect": "普",
                "levels": [
                    {"level": level, "description": description}
                    for level, description in (
                        ability_levels
                        or (
                            (1, "三段：攻击力6.8%x2水系普攻伤害"),
                            (10, "三段：攻击力11.9%x2水系普攻伤害"),
                        )
                    )
                ],
            }
        ],
        "potentials": potentials if potentials is not None else [],
        "gifts": gifts if gifts is not None else {"hate": [], "prefer": []},
        "dating": [],
        "levelMap": level_map,
        "customAttrs": {},
    }


def _wiki_query_potential_doc(
    *,
    tag: str,
    name: str,
    level_descriptions: Sequence[Tuple[int, str]],
    effect: str = "主控",
    build: str = "流派1",
) -> Dict[str, Any]:
    return {
        "tag": tag,
        "name": name,
        "Build": build,
        "icons": [],
        "effect": effect,
        "levels": [{"level": level, "description": text} for level, text in level_descriptions],
        "cornericon": "",
        "image_name": "",
    }


def _wiki_query_sigil_doc(
    *,
    game_id: str = "212008",
    name: str = "泡沫",
    main_levels: Sequence[Tuple[int, str]] = ((1, "全队水系伤害提升6%。"), (6, "全队水系伤害提升12%。")),
    secondary: Optional[List[Dict[str, Any]]] = None,
    sub_effects: Optional[List[Dict[str, Any]]] = None,
    panel_levels: Sequence[int] = (1, 90),
) -> Dict[str, Any]:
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
            str(level): {
                "main_attname": "攻击力",
                "main_attvalue": "5" if level == 1 else "500",
                "sub_attname": "生命",
                "sub_attvalue": "50" if level == 1 else "5000",
            }
            for level in panel_levels
        },
        "mainEffects": [
            {
                "name": "涌水泡沫",
                "icons": [],
                "levels": [
                    {"level": level, "description": text} for level, text in main_levels
                ],
            }
        ],
        "secondaryEffects": secondary or [],
        "subEffects": sub_effects
        if sub_effects is not None
        else [
            {
                "id": "90018",
                "icon": "note.png",
                "name": "水之音",
                "level": "8",
                "description": "每个提升0.3%水系伤害",
            }
        ],
        "customAttrs": {},
    }


def _wiki_query_item_doc(*, game_id: str, name: str, desc: str = "用于赠礼，可提升旅人2000点默契。") -> Dict[str, Any]:
    return {
        "id": game_id,
        "name": name,
        "desc": desc,
        "icon": f"https://example.invalid/Icon/Item/item_{game_id}.png",
        "rarity": 1,
        "literary": "",
    }


def _parse_wiki_query_page(doc: Dict[str, Any], *, namespace: int, pageid: int, title: str, revid: int = 700):
    return what_parse.parse_wiki_page(
        doc, namespace=namespace, pageid=pageid, title=title, revid=revid
    )


# ---------------------------------------------------------------- 小库夹具


GIFTS: Dict[str, Dict[str, str]] = {
    "轻巧风枪": "33011",
    "精致风枪": "33012",
    "奢豪风枪": "33013",
    "明日新星": "33021",
    "初露锋芒": "33022",
    "闪耀之巅": "33023",
    "鎏金陶碗": "33031",
    "飞花瓷杯": "33032",
    "玄灵药壶": "33033",
    "欢心爱烛": "33041",
}

YIYE_PREFER = (
    "轻巧风枪", "精致风枪", "奢豪风枪", "明日新星", "初露锋芒",
    "闪耀之巅", "鎏金陶碗", "飞花瓷杯", "玄灵药壶",
)
AILEI_HATE = ("明日新星", "初露锋芒", "闪耀之巅")
HUANXIN_LOVERS = (
    "千都世", "卡西米拉", "卡娜丝", "优叶", "小禾", "密涅瓦",
    "尘沙", "尘沙（源初）", "格芮", "特丽莎", "猫眼", "翡冷翠", "紫槿", "风影",
)


def _wiki_query_gift_items(names: Sequence[str], *, pageid_base: int) -> Tuple[List[Any], List[Dict[str, Any]]]:
    """道具页 + 礼物关系项（`name` 是类别，故意用一个和道具名不同的类别词）。"""
    item_pages = [
        _parse_wiki_query_page(
            _wiki_query_item_doc(game_id=GIFTS[name], name=name),
            namespace=what_parse.WIKI_NS_ITEM,
            pageid=pageid_base + index,
            title=f"道具详情:{name}",
        )
        for index, name in enumerate(names)
    ]
    relations = [
        {"id": GIFTS[name], "name": "赠礼", "rarity": 1, "icon": f"{GIFTS[name]}.png"}
        for name in names
    ]
    return item_pages, relations


def _wiki_query_gamekee_sigil_article(
    *,
    cid: int,
    name: str,
    main_name: str,
    main_levels: Sequence[Tuple[int, str]],
    sec_name: str,
    sec_key: str,
    sec_levels: Sequence[Tuple[int, str, Sequence[Tuple[str, str]]]],
    sub_name: str,
    sub_key: str,
    sub_levels: Sequence[Tuple[int, str]],
    panel_levels: Sequence[Tuple[int, str, str]] = ((1, "5", "50"), (90, "500", "5000")),
) -> Any:
    """构造 GameKee 秘纹 C1 分档测试夹具（秘纹只来自 GameKee，不入 xtlrwiki ns3002）。"""

    def _ed(lines: Sequence[str]) -> Dict[str, Any]:
        return {"type": "simpleEditor", "data": [{"type": "paragraph", "children": [{"text": ln}]} for ln in lines]}

    main_lines: List[str] = []
    for lv, desc in main_levels:
        main_lines.extend([f"Lv{lv}", desc])
    sec_lines: List[str] = []
    for lv, desc, conds in sec_levels:
        sec_lines.extend([f"Lv{lv}", desc, "激活条件："])
        for note_name, cond_expr in conds:
            sec_lines.append(f"{note_name}{cond_expr}")
    sub_lines: List[str] = []
    for lv, desc in sub_levels:
        sub_lines.extend([f"Lv{lv}", desc])

    blocks = [
        {
            "type": "illustrated-book",
            "data": [
                {
                    "type": "fight-info",
                    "data": {
                        "title": "属性",
                        "levelList": [
                            {
                                "level": lv,
                                "levelInfoList": [
                                    {"title": _ed(["攻击"]), "content": _ed([atk])},
                                    {"title": _ed(["生命"]), "content": _ed([hp])},
                                ],
                            }
                            for lv, atk, hp in panel_levels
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
                                "key": f"eff_{cid}_main",
                                "name": _ed([main_name]),
                                "desc": _ed([main_levels[0][1]]),
                                "moreInfo": _ed(main_lines),
                            },
                            {
                                "key": sec_key,
                                "name": _ed([sec_name]),
                                "desc": _ed([sec_levels[0][1]]),
                                "moreInfo": _ed(sec_lines),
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
                                "key": sub_key,
                                "name": _ed([sub_name]),
                                "desc": _ed([sub_levels[0][1]]),
                                "moreInfo": _ed(sub_lines),
                            }
                        ],
                    },
                }
            ],
            "children": [{"text": ""}],
        },
    ]
    payload = {
        "id": cid,
        "content_id": cid,
        "type": 4,
        "title": name,
        "image_num": 0,
        "word_count": 200,
        "updated_at": 1795000000,
        "content_json": json.dumps(blocks, ensure_ascii=False),
    }
    return what_parse.parse_detail(payload, tree_path=f"/秘纹图鉴/{name}")


def _wiki_query_build_library(tmp_path: Path, *, name: str = "p4.sqlite3") -> Tuple[Path, Any]:
    """一条完整的小库：wiki 两族（旅人/道具）+ GameKee C1 秘纹（主位/协奏/辅位）。"""
    item_pages_all: List[Any] = []
    item_relations: List[Dict[str, Any]] = []
    for offset, names in enumerate((YIYE_PREFER, AILEI_HATE, ("欢心爱烛",))):
        pages, relations = _wiki_query_gift_items(names, pageid_base=900 + offset * 40)
        item_pages_all.extend(pages)
        item_relations.extend(relations)
    # 去重：同一道具只留一页
    unique_items: Dict[str, Any] = {}
    for item_page in item_pages_all:
        unique_items[item_page.game_id] = item_page
    item_pages_all = list(unique_items.values())
    relation_by_id = {relation["id"]: relation for relation in item_relations}
    item_relations = list(relation_by_id.values())

    def relations_for(names: Sequence[str]) -> Dict[str, List[Dict[str, Any]]]:
        return {
            "prefer": [relation_by_id[GIFTS[name]] for name in names],
            "hate": [],
        }

    ailei = _parse_wiki_query_page(
        _wiki_query_traveler_doc(
            game_id="139",
            name="艾蕾",
            gifts={
                "prefer": [],
                "hate": [relation_by_id[GIFTS[name]] for name in AILEI_HATE],
            },
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=1001,
        title="旅人详情:艾蕾",
    )
    yiye = _parse_wiki_query_page(
        _wiki_query_traveler_doc(
            game_id="140",
            name="乙叶",
            gifts={**relations_for(YIYE_PREFER), "hate": [relation_by_id[GIFTS["欢心爱烛"]]]},
            attack_level90="888",
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=1002,
        title="旅人详情:乙叶",
    )
    travelers_loving_candle = [
        _parse_wiki_query_page(
            _wiki_query_traveler_doc(
                game_id=str(200 + index),
                name=name,
                gifts={"prefer": [relation_by_id[GIFTS["欢心爱烛"]]], "hate": []},
            ),
            namespace=what_parse.WIKI_NS_TRAVELER,
            pageid=1100 + index,
            title=f"旅人详情:{name}",
        )
        for index, name in enumerate(HUANXIN_LOVERS)
    ]

    # 潜能：核心有 10 / 核心只到 9 / 无分级核心 / 稀有 / 普通
    potential_traveler = _parse_wiki_query_page(
        _wiki_query_traveler_doc(
            game_id="141",
            name="潜能样本",
            potentials=[
                _wiki_query_potential_doc(
                    tag="核心潜能",
                    name="十档核心",
                    level_descriptions=[
                        (level, f"十档核心 Lv.{level} 描述") for level in range(1, 11)
                    ],
                    effect="主控",
                    build="流派A",
                ),
                _wiki_query_potential_doc(
                    tag="核心潜能",
                    name="九档核心",
                    level_descriptions=[
                        (level, f"九档核心 Lv.{level} 描述") for level in range(1, 10)
                    ],
                    effect="援护",
                    build="流派B",
                ),
                _wiki_query_potential_doc(
                    tag="核心潜能",
                    name="固定核心",
                    level_descriptions=[(1, "固定描述，不分级。")],
                    effect="绝招",
                    build="流派C",
                ),
                _wiki_query_potential_doc(
                    tag="高稀有度潜能",
                    name="稀有样本",
                    level_descriptions=[
                        (level, f"稀有样本 Lv.{level} 描述") for level in range(1, 9)
                    ],
                    effect="普攻",
                    build="流派D",
                ),
                _wiki_query_potential_doc(
                    tag="普通潜能",
                    name="普通样本",
                    level_descriptions=[
                        (level, f"普通样本 Lv.{level} 描述") for level in range(1, 9)
                    ],
                    effect="普攻",
                    build="流派E",
                ),
            ],
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=1003,
        title="旅人详情:潜能样本",
    )

    paomo = _wiki_query_gamekee_sigil_article(
        cid=708439,
        name="泡沫",
        main_name="涌水泡沫",
        main_levels=[
            (lv, f"全队水系伤害提升{6 + lv}%。" if lv not in (1, 6) else f"全队水系伤害提升{6 if lv == 1 else 12}%。")
            for lv in range(1, 7)
        ],
        sec_name="涌泉协奏",
        sec_key="eff_pm_sec",
        sec_levels=[
            (lv, f"协奏 Lv.{lv} 描述", [("水之音", f"≥Lv.{lv * 10}")])
            for lv in range(1, 6)
        ],
        sub_name="水之音",
        sub_key="eff_pm_sub",
        sub_levels=[
            (lv, "每个提升0.3%水系伤害" if lv == 0 else f"进入星塔时，获得水之音{3 + lv}个，每个提升0.3%水系伤害。")
            for lv in range(0, 9)
        ],
    )
    luming = _wiki_query_gamekee_sigil_article(
        cid=709300,
        name="鹿鸣",
        main_name="鹿鸣主位",
        main_levels=[(lv, f"鹿鸣主位 Lv.{lv} 描述") for lv in range(1, 7)],
        sec_name="鹿鸣协奏",
        sec_key="eff_lm_sec",
        sec_levels=[
            (1, "鹿鸣协奏 Lv.1 描述", [("技巧之音", "≥Lv.10"), ("地之音", "≥Lv.10")]),
            (2, "鹿鸣协奏 Lv.2 描述", [("技巧之音", "≥Lv.20"), ("地之音", "≥Lv.20")]),
            (3, "鹿鸣协奏 Lv.3 描述", [("技巧之音", "≥Lv.40"), ("地之音", "≥Lv.40")]),
            (4, "鹿鸣协奏 Lv.4 描述", [("技巧之音", "≥Lv.50"), ("地之音", "≥Lv.50")]),
            (5, "鹿鸣协奏 Lv.5 描述", [("技巧之音", "≥Lv.60"), ("地之音", "≥Lv.60")]),
        ],
        sub_name="技巧之音",
        sub_key="eff_lm_sub",
        sub_levels=[(lv, "每个提升0.2%地系伤害") for lv in range(0, 9)],
    )

    wiki_pages = [
        ailei, yiye, *travelers_loving_candle, potential_traveler,
        *item_pages_all,
    ]
    db_path = tmp_path / name
    what_db.build_from_articles(db_path, [paomo, luming], wiki_pages=wiki_pages)
    return db_path, what_db.open_db(str(db_path), readonly=True)


@pytest.fixture(scope="module")
def wiki_v3_library(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("p4")
    db_path, conn = _wiki_query_build_library(tmp_path)
    what_rag.clear_runtime_caches()
    yield conn
    conn.close()
    what_rag.clear_runtime_caches()


# ---------------------------------------------------------------- 两条链的取数口


def _wiki_query_precise(
    conn: Any,
    name: str,
    fields: Sequence[str],
    *,
    levels: Sequence[int] = (),
    kind: str = "traveler",
    query: str = "",
) -> what_query.QueryResult:
    intent: Dict[str, Any] = {
        "mode": "field",
        "subject": {"name": name, "kind": kind},
        "fields": list(fields),
    }
    if levels:
        intent["levels"] = list(levels)
    if query:
        intent["query"] = query
    return what_query.run_query(conn, intent)


def _wiki_query_natural(conn: Any, query: str) -> what_rag.QueryReport:
    return what_rag.query_text(conn, query, search_mode="lexical_only")


# ---------------------------------------------------------------- Wiki 集成：假上游与构造器


_WIKI_INTEGRATION_BASE_TIME = datetime(2026, 12, 3, 3, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------- 假上游（GameKee）



_WIKI_INTEGRATION_TRAVELER_NODES = [
    profile_block([("生日", "3月5日"), ("所属", "地理协会")]),
    fight_info([(1, 100, 700), ("90", 7484, 51179)]),
]
_WIKI_INTEGRATION_SIGIL_NODES = [rich_paragraph({"text": "泡沫正文：全队水系伤害提升6%。"})]

class _WikiIntegrationGameKee:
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
            return _wiki_integration_json_response(self.tree_payload())
        if path == what_library.LIST_PATH:
            return _wiki_integration_json_response(self.list_payload())
        if path == what_library.HOME_INDEX_PATH:
            return _wiki_integration_json_response({"code": 0, "msg": "成功", "data": []})
        if path == what_library.INDEX_V2_PATH:
            return _wiki_integration_json_response(self.index_v2_payload())
        if path == what_library.CDK_LIST_PATH:
            return _wiki_integration_json_response(
                {"code": 0, "msg": "", "data": [], "meta": {"pagination": {"page_total": 1}}}
            )
        if path.startswith("/v1/content/detail/"):
            payload = self.detail_payload(int(path.rsplit("/", 1)[-1]))
            if payload is None:
                return what_library.FetchResponse(status=404)
            return _wiki_integration_json_response(payload)
        return what_library.FetchResponse(status=404)


def _wiki_integration_json_response(payload: Dict[str, Any]) -> Any:
    return what_library.FetchResponse(
        status=200, body=json.dumps(payload, ensure_ascii=False).encode("utf-8")
    )


class _WikiIntegrationClock:
    """每次读表 +1 秒：代名与时间戳单调前进，便于断言「换了一代」。"""

    def __init__(self, start: datetime = _WIKI_INTEGRATION_BASE_TIME) -> None:
        self.now = start

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


# ---------------------------------------------------------------- xtlrwiki 小快照


def _wiki_integration_traveler_doc(*, game_id: str = "139", name: str = "艾蕾") -> Dict[str, Any]:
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


def _wiki_integration_sigil_doc(*, game_id: str = "212008", name: str = "泡沫") -> Dict[str, Any]:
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


def _wiki_integration_item_doc(*, game_id: str = "33033", name: str = "奢豪风枪") -> Dict[str, Any]:
    return {
        "id": game_id,
        "name": name,
        "desc": "用于赠礼，可提升旅人2000点默契。",
        "icon": f"https://example.invalid/Icon/Item/item_{game_id}.png",
        "rarity": 2,
        "literary": "装点门面的利器。",
    }


def _wiki_integration_write_wiki_snapshot(
    root: Path,
    *,
    traveler: Optional[Dict[str, Any]] = None,
    item: Optional[Dict[str, Any]] = None,
    traveler_revid: int = 5101,
    partial: bool = False,
    omit: Sequence[int] = (),
) -> Path:
    """写一份生产两族快照（manifest + `pages/ns*/<pageid>.r<revid>.json`）。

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
                traveler or _wiki_integration_traveler_doc(),
                traveler_revid,
            )
        )
    if what_parse.WIKI_NS_ITEM not in omit:
        cases.append(
            (what_parse.WIKI_NS_ITEM, 5002, "道具详情:奢豪风枪", item or _wiki_integration_item_doc(), 5102)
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
        "source_policy": what_source_policy.SOURCE_POLICY,
        "api_base": "https://www.xtlrwiki.cc/api.php",
        "generated_at": "2026-12-03T00:00:00+08:00",
        "partial": partial,
        "namespaces": [
            {"ns": ns, "label": "", "removed": [], "scanned": n} for ns, n in sorted(ns_totals.items())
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


def _wiki_integration_mediawiki_json(payload: Dict[str, Any]) -> Any:
    return collect.WikiResponse(
        status=200, body=json.dumps(payload, ensure_ascii=False).encode("utf-8")
    )


class _WikiIntegrationFakeWikiUpstream:
    """假 MediaWiki API：生产两族各一页（3000/3004），按查询形态回清单/修订/正文，零联网。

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
                "doc": _wiki_integration_traveler_doc(),
            },
            what_parse.WIKI_NS_ITEM: {
                "ns": what_parse.WIKI_NS_ITEM,
                "pageid": 5103,
                "title": "道具详情:奢豪风枪",
                "revid": 6103,
                "doc": _wiki_integration_item_doc(),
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
            raise collect.WikiTransportError("模拟链路失败")
        if self.fail == "rate_limited":
            return collect.WikiResponse(status=429, headers={"Retry-After": "0"})
        if params.get("list") == "allpages":
            ns = int(params["apnamespace"])
            page = self.pages[ns]
            self.kinds.append("listing")
            return _wiki_integration_mediawiki_json(
                {"query": {"allpages": [{"pageid": page["pageid"], "ns": ns, "title": page["title"]}]}}
            )
        if params.get("generator") == "allpages":
            ns = int(params["gapnamespace"])
            page = self.pages[ns]
            self.kinds.append("revision")
            return _wiki_integration_mediawiki_json(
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
        return _wiki_integration_mediawiki_json({"query": {"pages": rows}})


def _wiki_integration_wiki_client_for(upstream: _WikiIntegrationFakeWikiUpstream, *, max_retries: int = 0) -> Any:
    return collect.WikiClient(
        fetch=upstream.fetch, max_retries=max_retries, sleep=lambda _seconds: None
    )


# ---------------------------------------------------------------- GameKee 离线快照


def _wiki_integration_write_gamekee_snapshot(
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
        nodes = _WIKI_INTEGRATION_TRAVELER_NODES if cid % 2 else _WIKI_INTEGRATION_SIGIL_NODES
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


def _write_wiki_integration_v2_generation(root: Path, *, articles: int = 1) -> Tuple[str, bytes]:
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
            "PRAGMA journal_mode = DELETE;\n"
            "PRAGMA user_version = 2;\n" + _WIKI_V2_CORE_SCHEMA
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


def _wiki_integration_pointer_of(root: Path) -> Dict[str, Any]:
    return json.loads((root / what_library.POINTER_NAME).read_text(encoding="utf-8"))


def _wiki_integration_generations_of(root: Path) -> List[str]:
    return sorted(p.name for p in root.glob("kb-*.sqlite3"))


def _wiki_integration_run_operator_update(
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

class LibraryTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "what"
        self.game = build_game()
        self.server = FakeGameKee(self.game)
        self.clock = Clock()
        self.sleeper = Sleeper()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def make(self, *, verify_ratio=0.0, root=None, sleep=None, clock=None, **kwargs):
        library = what_library.WhatLibrary(
            root or self.root,
            fetch=self.server.fetch,
            clock=clock or self.clock,
            sleep=sleep or self.sleeper,
            verify_ratio=verify_ratio,
            **kwargs,
        )
        return library

    # -- 小工具

    def generations(self):
        return sorted(path.name for path in self.root.glob("kb-*.sqlite3"))

    def pointer(self):
        return json.loads((self.root / what_library.POINTER_NAME).read_text(encoding="utf-8"))

    def article_count(self, db_path) -> int:
        conn = what_db.open_db(str(db_path), readonly=True)
        try:
            return int(conn.execute("SELECT COUNT(*) FROM article").fetchone()[0])
        finally:
            conn.close()

    def query_attack(self, conn) -> what_query.QueryResult:
        return what_query.run_query(
            conn,
            {
                "mode": "field",
                "subject": {"name": "优叶", "kind": "traveler"},
                "fields": ["stat.attack"],
                "levels": [90],
            },
        )


# ---------------------------------------------------------------- 只读侧


class ReadSideTests(LibraryTestCase):
    def test_no_generation_is_pending(self):
        library = self.make()
        self.assertFalse(self.root.exists())  # 构造不落盘
        with self.assertRaises(what_library.WhatLibraryUnavailable) as raised:
            with library.open_current():
                pass
        error = raised.exception
        self.assertEqual(error.kind, "pending")
        self.assertEqual(error.reason, "no_generation")
        self.assertIn("/st_update", error.user_text)
        self.assertEqual(self.server.calls, [])  # 只读路径零网络

    def test_staging_only_is_pending_not_corrupt(self):
        (self.root / "staging").mkdir(parents=True)
        (self.root / "staging" / "build-dead.sqlite3").write_bytes(b"")
        library = self.make()
        with self.assertRaises(what_library.WhatLibraryUnavailable) as raised:
            with library.open_current():
                pass
        self.assertEqual(raised.exception.kind, "pending")
        self.assertEqual(raised.exception.reason, "staging_only")

    def test_corrupt_pointer_is_corrupt(self):
        library = self.make()
        self.root.mkdir(parents=True)
        (self.root / what_library.POINTER_NAME).write_text("{not json", encoding="utf-8")
        with self.assertRaises(what_library.WhatLibraryUnavailable) as raised:
            with library.open_current():
                pass
        self.assertEqual(raised.exception.kind, "corrupt")
        self.assertEqual(raised.exception.user_text, "读取失败")

    def test_pointer_to_missing_db_is_corrupt(self):
        library = self.make()
        self.root.mkdir(parents=True)
        (self.root / what_library.POINTER_NAME).write_text(
            json.dumps(
                {
                    "schema": what_library.POINTER_SCHEMA,
                    "generation": "kb-gone",
                    "db_file": "kb-gone.sqlite3",
                    "built_at": "2026-11-26T03:00:00+00:00",
                    "last_verified": "2026-11-26T03:00:00+00:00",
                    "articles": 3,
                    "listed": 3,
                    "coverage": {},
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(what_library.WhatLibraryUnavailable) as raised:
            with library.open_current():
                pass
        self.assertEqual(raised.exception.kind, "corrupt")

    def test_pointer_path_traversal_rejected(self):
        library = self.make()
        self.root.mkdir(parents=True)
        (self.root / what_library.POINTER_NAME).write_text(
            json.dumps({"generation": "kb-x", "db_file": "../kb-x.sqlite3"}),
            encoding="utf-8",
        )
        with self.assertRaises(what_library.WhatLibraryUnavailable) as raised:
            with library.open_current():
                pass
        self.assertEqual(raised.exception.kind, "corrupt")

    def test_generation_count_mismatch_is_corrupt(self):
        library = self.make()
        library.refresh()
        pointer = self.pointer()
        pointer["articles"] = 1  # 指针声明 1 篇，库里实际 3 篇
        (self.root / what_library.POINTER_NAME).write_text(
            json.dumps(pointer, ensure_ascii=False), encoding="utf-8"
        )
        with self.assertRaises(what_library.WhatLibraryUnavailable) as raised:
            with library.open_current():
                pass
        self.assertEqual(raised.exception.kind, "corrupt")
        self.assertEqual(raised.exception.reason, "article_count")


# ---------------------------------------------------------------- 首次建库


class FirstBuildTests(LibraryTestCase):
    def test_first_build_publishes_readable_generation(self):
        library = self.make()
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_PUBLISHED)
        self.assertTrue(report.first_build)
        self.assertFalse(report.old_generation_ready)
        self.assertEqual(report.listed, 4)
        self.assertEqual(report.articles, 4)
        self.assertEqual(
            (report.added, report.refetched, report.reused, report.removed, report.verified),
            (4, 0, 0, 0, 0),
        )
        self.assertEqual(report.media_only, 1)
        self.assertEqual(report.partial_parse, 0)

        pointer = self.pointer()
        self.assertEqual(pointer["generation"], report.generation)
        self.assertEqual(pointer["articles"], 4)
        self.assertEqual(pointer["coverage"]["list_pages"], 1)
        self.assertEqual(pointer["coverage"]["list_total"], 5)
        self.assertEqual(pointer["coverage"]["excluded_type"], 1)
        self.assertEqual(pointer["coverage"]["target_count"], 4)
        self.assertEqual(pointer["coverage"]["excluded_how_owned"], 0)

        with library.open_current() as (conn, generation):
            self.assertEqual(generation.name, report.generation)
            self.assertEqual(generation.as_meta()["article_count"], 4)
            self.assertEqual(generation.as_meta()["mode"], "lexical_only")
            result = self.query_attack(conn)
            self.assertEqual(result.status, "ok")
            self.assertEqual([candidate.value for candidate in result.candidates], ["7484"])
            self.assertEqual(result.candidates[0].qualifier, "level:90")
        self.assertEqual(self.generations(), [f"{report.generation}.sqlite3"])

    def test_how_owned_text_is_included_without_team_code(self):
        # how_owned 6 页攻略正文现在纳入 what，且投影层剥离队伍码区
        self.game.set_nodes(
            HOW_OWNED,
            [
                rich_paragraph({"text": "水系推荐思路：优先提升主控输出。"}),
                {"type": "header1", "children": [{"text": "队伍码："}]},
                {"type": "header2", "children": [{"text": "水系编队："}]},
                rich_paragraph({"text": "AAAAiwAAAIIAAACgzbADAAbNgAAMADAGweYG"}),
            ],
        )
        library = self.make()
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_PUBLISHED)
        self.assertIn(HOW_OWNED, self.server.detail_ids())
        with library.open_current() as (conn, _gen):
            rows = conn.execute(
                "SELECT body FROM rag_chunk WHERE content_id=?", (HOW_OWNED,)
            ).fetchall()
            joined = "\n".join(r["body"] for r in rows)
            self.assertIn("水系推荐思路", joined)
            self.assertNotIn("队伍码", joined)
            self.assertNotIn("AAAAiwAAAIIAAACgzbADAAbNgAAMADAGweYG", joined)

    def test_refresh_state_records_attempt(self):
        library = self.make()
        report = library.refresh()
        state = json.loads((self.root / what_library.STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(state["last_attempt_at"], report.last_attempt_at)
        self.assertEqual(state["last_verified"], report.last_verified)
        self.assertIsNone(state.get("last_error"))


# ---------------------------------------------------------------- 增量


class IncrementalTests(LibraryTestCase):
    def test_incremental_buckets_new_refetch_reuse_remove(self):
        library = self.make()
        first = library.refresh()
        self.assertEqual(first.status, what_library.STATUS_PUBLISHED)

        # 1002 清单时间戳变了 → 重抓；1001 不变 → 复用；1005 新增；1003 从清单消失
        self.game.touch(1002, 1795100000)
        self.game.add(1005, "琥珀", section="旅人图鉴", nodes=AMBAR_NODES)
        self.game.remove(1003)
        self.server.calls.clear()

        second = library.refresh()
        self.assertEqual(second.status, what_library.STATUS_PUBLISHED)
        self.assertEqual(
            (second.added, second.refetched, second.reused, second.removed, second.verified),
            (1, 1, 2, 1, 0),
        )
        self.assertEqual(second.articles, 4)
        self.assertEqual(sorted(self.server.detail_ids()), [1002, 1005])

        # 新代与旧代并存，旧代仍可读
        self.assertEqual(len(self.generations()), 2)
        self.assertEqual(self.article_count(self.root / f"{first.generation}.sqlite3"), 4)

        with library.open_current() as (conn, generation):
            self.assertEqual(generation.name, second.generation)
            self.assertEqual(
                self.query_attack(conn).candidates[0].value,
                "7484",  # 1001 的正文由旧代 raw_gzip 复用，事实没丢
            )

    def test_unchanged_refresh_republishes_and_advances_last_verified(self):
        library = self.make()
        first = library.refresh()
        self.server.calls.clear()
        second = library.refresh()
        self.assertEqual(second.status, what_library.STATUS_PUBLISHED)
        self.assertEqual(
            (second.added, second.refetched, second.reused),
            (0, 0, 4),
        )
        self.assertEqual(second.removed, 0)
        self.assertEqual(second.previous_generation, first.generation)
        self.assertEqual(second.previous_last_verified, first.last_verified)
        self.assertEqual(second.listed, 4)
        self.assertNotEqual(second.last_verified, first.last_verified)
        self.assertEqual(self.server.detail_ids(), [])  # 0 抽验时零详情请求
        self.assertEqual(len(self.generations()), 2)

    def test_full_refresh_refetches_everything(self):
        library = self.make()
        library.refresh()
        self.server.calls.clear()
        report = library.refresh(full=True)
        self.assertEqual(report.status, what_library.STATUS_PUBLISHED)
        self.assertEqual((report.added, report.refetched, report.reused), (0, 4, 0))
        self.assertEqual(sorted(self.server.detail_ids()), [1001, 1002, 1003, HOW_OWNED])

    def test_sampling_rotates_across_refreshes(self):
        library = self.make(verify_ratio=0.25)  # 4 篇 → 每轮抽 1 篇
        library.refresh()
        self.server.calls.clear()
        self.assertEqual(self.server.detail_ids(), [])  # 首建全是新增，不抽验

        second = library.refresh()
        self.assertEqual(second.verified, 1)
        self.assertEqual(second.reused, 3)
        self.assertEqual(self.server.detail_ids(), [1001])

        self.server.calls.clear()
        third = library.refresh()
        self.assertEqual(third.verified, 1)
        self.assertEqual(self.server.detail_ids(), [1002])  # 游标轮换到下一篇

        state = json.loads((self.root / what_library.STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(state["rotation_cursor"], 2)

    def test_equal_stamp_hash_mismatch_promotes_whole_batch(self):
        """计划 §2.4：抽验发现等戳异文 → 同批把其余等戳条目抓齐再发布。"""
        library = self.make(verify_ratio=0.25)
        library.refresh()
        # 时间戳不变但正文变了（模拟上游静默改稿）
        self.game.set_nodes(1001, [profile_block([("生日", "3月6日")])])
        self.server.calls.clear()
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_PUBLISHED)
        self.assertEqual(report.verified, 0)
        self.assertEqual(report.reused, 0)     # 没有「悄悄复用旧正文」的篇
        self.assertEqual(report.refetched, 4)  # 1 篇异文 + 3 篇被同批抓齐
        self.assertEqual(self.server.detail_ids(), [1001, 1002, 1003, HOW_OWNED])
        reason = next(r for r in report.reasons if r["code"] == "equal_stamp_hash_mismatch")
        self.assertEqual(reason["content_id"], 1001)
        self.assertEqual(reason["promoted"], [1002, 1003, HOW_OWNED])
        with library.open_current() as (conn, _generation):
            birthday = what_query.run_query(
                conn,
                {
                    "mode": "field",
                    "subject": {"name": "优叶", "kind": "traveler"},
                    "fields": ["birthday"],
                },
            )
            self.assertEqual([candidate.value for candidate in birthday.candidates], ["3月6日"])

    def test_equal_stamp_promotion_failure_keeps_published_generation(self):
        """升级抓齐时任一失败 → 整批停：指针不动，已发布代继续可读。"""
        library = self.make(verify_ratio=0.34)
        first = library.refresh()
        self.game.set_nodes(1001, [profile_block([("生日", "3月6日")])])
        self.server.overrides["detail:1003"] = what_library.FetchResponse(status=503, body=b"")
        self.server.calls.clear()
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "http_status")
        self.assertEqual(report.failed, 1)
        self.assertEqual(self.pointer()["generation"], first.generation)
        self.assertEqual(self.generations(), [f"{first.generation}.sqlite3"])
        self.assertEqual(report.last_verified, first.last_verified)
        with library.open_current() as (conn, generation):
            self.assertEqual(generation.name, first.generation)
            self.assertEqual(self.query_attack(conn).candidates[0].value, "7484")

    def test_equal_stamp_promotion_does_not_refetch_sampled_twice(self):
        """不重复已重抓项：抽验篇与升级篇各请求一次。"""
        library = self.make(verify_ratio=0.34)
        library.refresh()
        self.game.set_nodes(1001, [profile_block([("生日", "3月6日")])])
        self.server.calls.clear()
        library.refresh()
        ids = self.server.detail_ids()
        self.assertEqual(len(ids), len(set(ids)))

    def test_reuse_failure_falls_back_to_refetch(self):
        library = self.make()
        first = library.refresh()
        # 破坏旧代的 raw_gzip：复用解析会失败，该篇改走重抓
        db_path = self.root / f"{first.generation}.sqlite3"
        conn = sqlite3.connect(str(db_path))
        conn.execute("UPDATE article SET raw_gzip = ? WHERE content_id = 1001", (b"not gzip",))
        conn.commit()
        conn.close()

        self.server.calls.clear()
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_PUBLISHED)
        self.assertEqual(report.reused, 3)
        self.assertEqual(report.refetched, 1)
        self.assertIn(1001, self.server.detail_ids())
        self.assertIn("reuse_failed", [reason["code"] for reason in report.reasons])


# ---------------------------------------------------------------- 清单异常


class ManifestFailureTests(LibraryTestCase):
    def test_duplicate_list_ids_abort_without_publish(self):
        library = self.make()
        library.refresh()
        before = self.pointer()
        self.game.duplicate_first_row = True
        self.server.calls.clear()

        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "duplicate_list_ids")
        self.assertIsNone(report.generation)
        self.assertTrue(report.old_generation_ready)
        self.assertEqual(self.pointer()["generation"], before["generation"])
        self.assertEqual(self.generations(), [f"{before['generation']}.sqlite3"])

    def test_empty_page_is_page_gap(self):
        self.game.page_size = 2  # 5 行 → 3 页
        library = self.make()
        self.server.overrides["page:2"] = json_response(
            {
                "code": 0,
                "msg": "",
                "data": [],
                "meta": {"pagination": {"page_no": 2, "limit": 2, "page_total": 3, "total": 5}},
            }
        )
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "page_gap")
        self.assertFalse(self.root.joinpath(what_library.POINTER_NAME).exists())

    def test_pagination_meta_drift_aborts(self):
        self.game.page_size = 2
        library = self.make()
        self.server.overrides["page:2"] = json_response(
            {
                "code": 0,
                "msg": "",
                "data": self.game.page_payload(2)["data"],
                "meta": {"pagination": {"page_no": 2, "limit": 2, "page_total": 4, "total": 5}},
            }
        )
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "contract_drift")

    def test_missing_pagination_aborts(self):
        library = self.make()
        self.server.overrides["page:1"] = json_response(
            {"code": 0, "msg": "", "data": self.game.page_payload(1)["data"]}
        )
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "contract_drift")

    def test_list_total_mismatch_aborts(self):
        self.game.page_size = 2  # 5 行 → 3 页
        library = self.make()

        def page(page_no):
            return json_response(
                {
                    "code": 0,
                    "msg": "",
                    "data": self.game.page_payload(page_no)["data"],
                    "meta": {"pagination": {"page_no": page_no, "limit": 2, "page_total": 3, "total": 6}},
                }
            )

        for number in (1, 2, 3):
            self.server.overrides[f"page:{number}"] = page(number)
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "list_total_mismatch")


# ---------------------------------------------------------------- 上游异常


class UpstreamFailureTests(LibraryTestCase):
    def test_429_stops_batch_and_records_retry_after(self):
        library = self.make()
        self.server.overrides["detail:1001"] = what_library.FetchResponse(
            status=429, body=b"", headers={"Retry-After": "120"}
        )
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "rate_limited")
        self.assertEqual(report.retry_after, 120.0)
        allowance = datetime.fromisoformat(report.next_allowed_at)
        self.assertGreaterEqual((allowance - datetime.fromisoformat(report.last_attempt_at)).total_seconds(), 100)
        self.assertEqual(report.failed, 1)
        self.assertEqual(report.done, 0)
        self.assertEqual(report.total, 4)
        self.assertFalse(self.root.joinpath(what_library.POINTER_NAME).exists())
        # 429 不重试、不加压：sleep 里只有前置请求与首篇前的正常间隔
        self.assertEqual(self.sleeper.calls, [0.12] * 6)

    def test_429_without_retry_after_uses_cooldown_baseline(self):
        library = self.make()
        self.server.overrides["detail:1001"] = what_library.FetchResponse(status=429, body=b"")
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "rate_limited")
        self.assertIsNone(report.retry_after)
        state = json.loads((self.root / what_library.STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(state["last_error"], "rate_limited")
        self.assertIsNotNone(state.get("next_allowed_at"))

    def test_verification_page_stops_batch(self):
        library = self.make()
        self.server.overrides["tree"] = what_library.FetchResponse(
            status=200, body=b"<html><body>verify</body></html>", headers={"content-type": "text/html"}
        )
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "verification_page")
        self.assertEqual(report.stage, "tree")
        self.assertFalse(self.root.joinpath(what_library.POINTER_NAME).exists())

    def test_auth_denied_stops_batch(self):
        library = self.make()
        self.server.overrides["detail:1002"] = what_library.FetchResponse(status=403, body=b"")
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "auth_denied")
        self.assertEqual(report.done, 1)  # 第一篇已读，第三篇没发

    def test_5xx_is_retried_with_plan_intervals(self):
        library = self.make()
        self.server.flaky["detail:1001"] = {
            "response": what_library.FetchResponse(status=503, body=b""),
            "times": 2,
        }
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_PUBLISHED)
        self.assertEqual(report.articles, 4)
        # 每次尝试都先走正常间隔，重试再额外 4s、12s（不因为重试跳过节奏）
        self.assertEqual(
            self.sleeper.calls,
            [*([0.12] * 6), 4.0, 0.12, 12.0, 0.12, 0.12, 0.12, 0.12],
        )

    def test_detail_id_mismatch_aborts(self):
        library = self.make()
        wrong = self.game.detail_payload(1002)
        wrong["data"]["content_id"] = 9999
        self.server.overrides["detail:1002"] = json_response(wrong)
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "detail_id_mismatch")
        self.assertEqual(report.failed, 1)
        self.assertEqual(report.done, 1)
        reasons = [reason for reason in report.reasons if reason["code"] == "detail_id_mismatch"]
        self.assertEqual(reasons[0]["content_id"], 1002)
        self.assertFalse(self.root.joinpath(what_library.POINTER_NAME).exists())

    def test_invalid_detail_without_content_json_aborts(self):
        library = self.make()
        broken = self.game.detail_payload(1001)
        broken["data"].pop("content_json")
        self.server.overrides["detail:1001"] = json_response(broken)
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "invalid_detail")

    def test_oversize_body_aborts(self):
        library = self.make()
        self.server.overrides["detail:1001"] = what_library.FetchResponse(
            status=200, body=b"{" + b" " * (what_library.MAX_DETAIL_BYTES + 1) + b"}"
        )
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "oversize")


# ---------------------------------------------------------------- 解析闸门


class ParseGateTests(LibraryTestCase):
    """坏正文 / 未知结构 / 关键缺失一律不推进代与指针；`media_only` 照常保留。"""

    def _break(self, cid: int, content_json: str) -> None:
        payload = self.game.detail_payload(cid)
        payload["data"]["content_json"] = content_json
        self.server.overrides[f"detail:{cid}"] = json_response(payload)

    def test_first_build_bad_json_is_refused(self):
        self._break(1001, "not json")           # 坏正文：json.loads 直接失败
        library = self.make()
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "bad_article")
        self.assertEqual(report.failed, 1)
        self.assertEqual(report.stage, "detail")
        self.assertIsNone(report.generation)
        self.assertIsNone(report.last_verified)
        self.assertFalse(self.root.joinpath(what_library.POINTER_NAME).exists())
        self.assertEqual(self.generations(), [])

    def test_unknown_schema_is_refused(self):
        self._break(1001, json.dumps({"foo": 1}, ensure_ascii=False))
        library = self.make()
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "bad_article")
        self.assertIn("unknown_schema", report.error)
        self.assertFalse(self.root.joinpath(what_library.POINTER_NAME).exists())

    def test_empty_content_json_is_refused(self):
        self._break(1001, "")
        library = self.make()
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "bad_article")
        self.assertIn("empty_content", report.error)
        self.assertFalse(self.root.joinpath(what_library.POINTER_NAME).exists())

    def test_bad_article_patch_keeps_old_generation_and_pointer(self):
        library = self.make()
        first = library.refresh()
        self.assertEqual(first.status, what_library.STATUS_PUBLISHED)
        self._break(1002, "not json")
        self.server.calls.clear()
        report = library.refresh(full=True)
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "bad_article")
        # 旧库/指针原样：代名、last_verified、库文件都没被动过
        self.assertEqual(self.pointer()["generation"], first.generation)
        self.assertEqual(self.pointer()["last_verified"], first.last_verified)
        self.assertEqual(report.last_verified, first.last_verified)
        self.assertTrue(report.old_generation_ready)
        self.assertEqual(self.generations(), [f"{first.generation}.sqlite3"])
        with library.open_current() as (conn, generation):
            self.assertEqual(generation.name, first.generation)
            self.assertEqual(self.query_attack(conn).candidates[0].value, "7484")

    def test_media_only_article_is_still_published(self):
        library = self.make()
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_PUBLISHED)
        self.assertEqual(report.media_only, 1)     # 纯图页合法，不因闸门被拒
        self.assertEqual(report.articles, 4)
        with library.open_current() as (conn, _generation):
            rows = conn.execute(
                "SELECT availability FROM article ORDER BY content_id"
            ).fetchall()
        self.assertEqual(
            [row[0] for row in rows], ["ok", "ok", "media_only", "ok"]
        )


# ---------------------------------------------------------------- 冷却闸门


class CooldownTests(LibraryTestCase):
    """429 落的 `next_allowed_at` 必须挡住下一次 `/st_update` 的每一个请求。

    全部用 `FixedClock`（恒定时钟）：冷却秒数、`next_allowed_at` 与「到点」都按
    绝对 HTTP-date 精确断言，不靠秒差容差去卡壁钟。
    """

    def _state(self) -> dict:
        return json.loads((self.root / what_library.STATE_NAME).read_text(encoding="utf-8"))

    def frozen(self, **kwargs):
        """恒定时钟 + 独立库：返回 (library, fixed_clock)。"""
        fixed = FixedClock(BASE_TIME)
        return self.make(clock=fixed, **kwargs), fixed

    def _throttle(self, library, header: str):
        self.server.overrides["detail:1001"] = what_library.FetchResponse(
            status=429, body=b"", headers={"Retry-After": header}
        )
        return library.refresh()

    def test_second_refresh_within_cooldown_sends_nothing(self):
        library, _fixed = self.frozen()
        first = self._throttle(library, "120")
        self.assertEqual(first.error_code, "rate_limited")
        self.assertEqual(first.retry_after, 120.0)
        # 绝对时刻精确断言（恒定时钟：T0 + 120s）
        self.assertEqual(first.last_attempt_at, BASE_TIME.isoformat())
        self.assertEqual(
            first.next_allowed_at, (BASE_TIME + timedelta(seconds=120)).isoformat()
        )
        self.server.overrides.pop("detail:1001")
        self.server.calls.clear()

        second = library.refresh()   # 冷却期内再点一次 /st_update
        self.assertEqual(second.status, what_library.STATUS_FAILED)
        self.assertEqual(second.error_code, "cooldown")
        self.assertEqual(second.stage, "cooldown")
        self.assertEqual(self.server.calls, [])       # 连树 GET 都没发
        self.assertEqual(second.done, 0)
        self.assertIsNone(second.generation)
        self.assertFalse(self.root.joinpath(what_library.POINTER_NAME).exists())
        # 冷却时刻不清空、不缩短
        self.assertEqual(
            self._state()["next_allowed_at"],
            (BASE_TIME + timedelta(seconds=120)).isoformat(),
        )

    def test_cooldown_blocks_after_published_generation_too(self):
        library, _fixed = self.frozen()
        first = library.refresh()
        self.game.touch(1001, 1795100000)
        throttled = self._throttle(library, "600")
        self.assertEqual(throttled.error_code, "rate_limited")
        self.server.overrides.pop("detail:1001")
        self.server.calls.clear()
        blocked = library.refresh()
        self.assertEqual(blocked.error_code, "cooldown")
        self.assertEqual(blocked.previous_generation, first.generation)
        self.assertEqual(self.pointer()["generation"], first.generation)
        self.assertEqual(self.server.calls, [])

    def test_cooldown_lifts_exactly_at_deadline(self):
        library, fixed = self.frozen()
        first = self._throttle(library, "120")
        self.server.overrides.pop("detail:1001")
        self.server.calls.clear()
        fixed.now = datetime.fromisoformat(first.next_allowed_at)   # 正到点
        again = library.refresh()
        self.assertEqual(again.status, what_library.STATUS_PUBLISHED)
        self.assertEqual(sorted(self.server.detail_ids()), [1001, 1002, 1003, HOW_OWNED])
        self.assertIsNone(self._state().get("next_allowed_at"))   # 发布成功后清冷却

    def test_illegal_retry_after_falls_back_to_default_cooldown(self):
        for header in (
            "NaN",                                      # 数字但非有限
            "Infinity",
            "-5",                                       # 负数
            "not-a-date",                               # 乱串
            "Wed, 99 Zzz 2015 25:99:99 GMT",            # 真正无效的日期
            "1e15",                                     # 超出 datetime 可表示范围
        ):
            with self.subTest(header=header):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp) / "what"
                    server = FakeGameKee(self.game)
                    server.overrides["detail:1001"] = what_library.FetchResponse(
                        status=429, body=b"", headers={"Retry-After": header}
                    )
                    library = what_library.WhatLibrary(
                        root,
                        fetch=server.fetch,
                        clock=FixedClock(BASE_TIME),
                        sleep=Sleeper(),
                        verify_ratio=0.0,
                    )
                    report = library.refresh()
                    self.assertEqual(report.error_code, "rate_limited")
                    self.assertIsNone(report.retry_after)
                    self.assertEqual(report.last_attempt_at, BASE_TIME.isoformat())
                    self.assertEqual(
                        report.next_allowed_at,
                        (BASE_TIME + timedelta(seconds=what_library.NO_RETRY_AFTER_COOLDOWN))
                        .isoformat(),
                    )

    def test_retry_after_parser_rejects_non_finite(self):
        for header in ("NaN", "Infinity", "-Infinity", "-5", "", "soon", "not-a-date",
                       "Wed, 99 Zzz 2015 25:99:99 GMT", "1e15"):
            with self.subTest(header=header):
                self.assertIsNone(what_library._retry_after_seconds({"retry-after": header}))
        # 数字秒照旧：合法值直接采用、0 合法
        self.assertEqual(what_library._retry_after_seconds({"Retry-After": "120"}), 120.0)
        self.assertEqual(what_library._retry_after_seconds({"retry-after": "0"}), 0.0)

    def test_retry_after_parser_honours_http_date(self):
        # 合法 HTTP-date 与数字秒同等尊重：按注入时钟算剩余秒（纯函数，可精确断言）
        two_hours = http_date(BASE_TIME + timedelta(hours=2))
        self.assertEqual(
            what_library._retry_after_seconds({"retry-after": two_hours}, now=BASE_TIME),
            7200.0,
        )
        # 过去的日期 → 0（立即可再试），不是无穷冷却
        past = http_date(BASE_TIME - timedelta(hours=1))
        self.assertEqual(
            what_library._retry_after_seconds({"retry-after": past}, now=BASE_TIME), 0.0
        )
        # 合法长期限不封顶：48h 数字秒与 48h date 都原样保留（代码不替上游缩短）
        self.assertEqual(
            what_library._retry_after_seconds({"retry-after": "172800"}, now=BASE_TIME),
            172800.0,
        )
        two_days = http_date(BASE_TIME + timedelta(hours=48))
        self.assertEqual(
            what_library._retry_after_seconds({"retry-after": two_days}, now=BASE_TIME),
            172800.0,
        )
        # 十年后的 date 也保留（只要 datetime 表示得出来）
        decade = http_date(BASE_TIME + timedelta(days=3650))
        self.assertEqual(
            what_library._retry_after_seconds({"retry-after": decade}, now=BASE_TIME),
            3650 * 86400.0,
        )
        # 只有非有限/超出表示范围才无效
        self.assertIsNone(what_library._retry_after_valid(float("inf"), BASE_TIME))
        self.assertIsNone(what_library._retry_after_valid(1e15, BASE_TIME))
        self.assertEqual(what_library._retry_after_valid(172800.0, BASE_TIME), 172800.0)

    def test_forty_eight_hour_retry_after_is_not_capped(self):
        """上游要求 48h：就等 48h，不得折回 30 分钟（数字秒写法）。"""
        library, _fixed = self.frozen()
        first = self._throttle(library, "172800")
        self.assertEqual(first.error_code, "rate_limited")
        self.assertEqual(first.retry_after, 172800.0)
        self.assertEqual(
            first.next_allowed_at, (BASE_TIME + timedelta(hours=48)).isoformat()
        )
        self.server.overrides.pop("detail:1001")
        self.server.calls.clear()
        blocked = library.refresh()
        self.assertEqual(blocked.error_code, "cooldown")
        self.assertEqual(self.server.calls, [])
        self.assertEqual(
            self._state()["next_allowed_at"], (BASE_TIME + timedelta(hours=48)).isoformat()
        )

    def test_forty_eight_hour_http_date_is_not_capped(self):
        """48h 以 HTTP-date 给出时同样保留（不被任何策略上限折回）。"""
        library, _fixed = self.frozen()
        header = http_date(BASE_TIME + timedelta(hours=48))
        first = self._throttle(library, header)
        self.assertEqual(first.error_code, "rate_limited")
        self.assertEqual(first.retry_after, 172800.0)
        self.assertEqual(
            first.next_allowed_at, (BASE_TIME + timedelta(hours=48)).isoformat()
        )

    def test_http_date_two_hours_blocks_second_refresh_until_deadline(self):
        """合法 date 按服务要求的 2 小时尊重：期间第二次零请求，到点再抓。"""
        library, fixed = self.frozen()
        deadline = BASE_TIME + timedelta(hours=2)
        first = self._throttle(library, http_date(deadline))
        self.assertEqual(first.error_code, "rate_limited")
        self.assertEqual(first.retry_after, 7200.0)
        self.assertEqual(first.last_attempt_at, BASE_TIME.isoformat())
        self.assertEqual(first.next_allowed_at, deadline.isoformat())
        self.assertEqual(
            (datetime.fromisoformat(first.next_allowed_at)
             - datetime.fromisoformat(first.last_attempt_at)).total_seconds(),
            7200.0,
        )

        self.server.overrides.pop("detail:1001")
        self.server.calls.clear()
        blocked = library.refresh()
        self.assertEqual(blocked.error_code, "cooldown")
        self.assertEqual(self.server.calls, [])      # 冷却期内一个请求都不发
        self.assertFalse(self.root.joinpath(what_library.POINTER_NAME).exists())

        # 冷却到点：放行并正常发布
        fixed.now = deadline
        again = library.refresh()
        self.assertEqual(again.status, what_library.STATUS_PUBLISHED)
        self.assertEqual(sorted(self.server.detail_ids()), [1001, 1002, 1003, HOW_OWNED])
        self.assertIsNone(self._state().get("next_allowed_at"))

    def test_past_http_date_allows_immediate_retry(self):
        library, _fixed = self.frozen()
        first = self._throttle(library, http_date(BASE_TIME - timedelta(hours=1)))
        self.assertEqual(first.error_code, "rate_limited")
        self.assertEqual(first.retry_after, 0.0)
        self.assertEqual(first.next_allowed_at, BASE_TIME.isoformat())
        self.server.overrides.pop("detail:1001")
        self.server.calls.clear()
        again = library.refresh()      # 过去的日期不构成冷却
        self.assertEqual(again.status, what_library.STATUS_PUBLISHED)
        self.assertIsNone(again.error_code)
        self.assertNotEqual(self.server.calls, [])


# ---------------------------------------------------------------- 发布与取消


class PublishGateTests(LibraryTestCase):
    def test_reader_keeps_old_generation_during_and_after_refresh(self):
        library = self.make()
        first = library.refresh()
        with library.open_current() as (old_conn, old_generation):
            self.assertEqual(old_generation.name, first.generation)

            seen = {}

            def during(key):
                if key == "detail:1005" and not seen:
                    with library.open_current() as (conn, generation):
                        seen["name"] = generation.name
                        seen["rows"] = int(conn.execute("SELECT COUNT(*) FROM article").fetchone()[0])
                    self.assertEqual(self.pointer()["generation"], first.generation)

            self.server.after_call = during
            self.game.add(1005, "琥珀", section="旅人图鉴", nodes=AMBAR_NODES)
            second = library.refresh()
            self.server.after_call = None

            self.assertEqual(seen["name"], first.generation)
            self.assertEqual(seen["rows"], 4)
            self.assertEqual(second.status, what_library.STATUS_PUBLISHED)
            self.assertEqual(second.previous_generation, first.generation)

            # 刷新后：旧连接仍在读旧代
            self.assertEqual(self.query_attack(old_conn).candidates[0].value, "7484")
        self.assertEqual(self.generations(), sorted([f"{first.generation}.sqlite3", f"{second.generation}.sqlite3"]))

    def test_cancel_during_fetch_does_not_advance_pointer(self):
        library = self.make()
        first = library.refresh()
        token = what_library.RefreshCancel()

        def cancel_on_first_detail(key):
            if key == "detail:1002":
                token.cancel()

        self.server.after_call = cancel_on_first_detail
        self.game.touch(1002, 1795100000)
        self.game.add(1005, "琥珀", section="旅人图鉴", nodes=AMBAR_NODES)
        report = library.refresh(cancel=token)
        self.server.after_call = None
        self.assertEqual(report.status, what_library.STATUS_CANCELLED)
        self.assertEqual(report.error_code, "cancelled")
        self.assertIsNone(report.generation)
        self.assertTrue(report.old_generation_ready)
        self.assertEqual(report.done, 1)      # 1002 已读完，1005 没再发请求
        self.assertEqual(report.total, 2)    # 1002 时间戳变了 → 它 + 1005
        self.assertEqual(self.pointer()["generation"], first.generation)
        self.assertEqual(self.generations(), [f"{first.generation}.sqlite3"])

    def test_cancel_after_build_does_not_publish_pointer(self):
        library = self.make()
        first = library.refresh()
        token = what_library.RefreshCancel()
        real_build = what_db.build_from_articles

        def build_then_cancel(*args, **kwargs):
            result = real_build(*args, **kwargs)
            token.cancel()
            return result

        with mock.patch.object(what_library.what_db, "build_from_articles", side_effect=build_then_cancel):
            self.game.add(1005, "琥珀", section="旅人图鉴", nodes=AMBAR_NODES)
            report = library.refresh(cancel=token)

        self.assertEqual(report.status, what_library.STATUS_CANCELLED)
        self.assertEqual(self.pointer()["generation"], first.generation)
        self.assertEqual(self.generations(), [f"{first.generation}.sqlite3"])
        staging = sorted((self.root / "staging").glob("*.sqlite3"))
        self.assertTrue(staging)  # 未发布的 staging 保留供复查

    def test_build_failure_keeps_old_generation(self):
        library = self.make()
        first = library.refresh()
        with mock.patch.object(
            what_library.what_db,
            "build_from_articles",
            side_effect=sqlite3.OperationalError("disk I/O error"),
        ):
            report = library.refresh(full=True)
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.stage, "build")
        self.assertEqual(report.done, 0)
        self.assertEqual(report.total, 0)
        self.assertEqual(report.error_code, "build_failed")
        self.assertEqual(self.pointer()["generation"], first.generation)
        self.assertEqual(self.generations(), [f"{first.generation}.sqlite3"])

    def test_assemble_failure_resets_detail_progress(self):
        library = self.make()
        library.refresh()
        with mock.patch.object(
            what_library.WhatLibrary,
            "_count_buckets",
            side_effect=lambda *args, **kwargs: None,
        ):
            report = library.refresh(full=True)
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.stage, "assemble")
        self.assertEqual(report.done, 0)
        self.assertEqual(report.total, 0)
        self.assertEqual(report.error_code, "internal")

    def test_verify_failure_keeps_old_generation(self):
        library = self.make()
        first = library.refresh()
        with mock.patch.object(
            what_library.WhatLibrary,
            "verify_staging",
            side_effect=what_library._VerifyFailed("模拟 FTS 回读失败"),
        ):
            report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "verify_failed")
        self.assertIn("FTS", report.error)
        self.assertEqual(self.pointer()["generation"], first.generation)

    def test_in_flight_refresh_is_refused(self):
        library = self.make()
        library.refresh()
        nested = {}

        def reenter(key):
            if key == "detail:1005" and not nested:
                nested["report"] = library.refresh()

        self.server.after_call = reenter
        self.game.add(1005, "琥珀", section="旅人图鉴", nodes=AMBAR_NODES)
        report = library.refresh()
        self.server.after_call = None
        self.assertEqual(report.status, what_library.STATUS_PUBLISHED)
        self.assertEqual(nested["report"].status, what_library.STATUS_FAILED)
        self.assertEqual(nested["report"].error_code, "refresh_in_progress")


# ---------------------------------------------------------------- 出站纪律


class OutboundTests(LibraryTestCase):
    def test_request_limits_and_serial_pacing(self):
        library = self.make()
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_PUBLISHED)
        tree = [call for call in self.server.calls if call["key"] == "tree"]
        pages = [call for call in self.server.calls if call["key"].startswith("page:")]
        details = self.server.detail_calls()
        self.assertEqual(tree[0]["max_bytes"], what_library.MAX_MANIFEST_BYTES)
        self.assertEqual(pages[0]["max_bytes"], what_library.MAX_MANIFEST_BYTES)
        self.assertTrue(all(call["max_bytes"] == what_library.MAX_DETAIL_BYTES for call in details))
        self.assertTrue(all(call["timeout"] == 20.0 for call in self.server.calls))
        self.assertTrue(all(call["url"].startswith("https://www.gamekee.com/") for call in self.server.calls))
        # 串行：每次请求之间一次固定间隔，且没有并发（调用记录按顺序单调）
        self.assertEqual(len(self.sleeper.calls), len(self.server.calls) - 1)
        self.assertTrue(all(sleep == 0.12 for sleep in self.sleeper.calls))
        order = [call["key"] for call in self.server.calls]
        self.assertEqual(order[:4], ["tree", "page:1", "home", "index_v2"])
        self.assertTrue(all(key.startswith(("cdk:", "detail:")) for key in order[4:]))

    def test_dynamic_page_count_not_hardcoded(self):
        self.game.page_size = 2  # 5 行 → 3 页（不硬编码 8 页）
        library = self.make()
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_PUBLISHED)
        pages = [call["key"] for call in self.server.calls if call["key"].startswith("page:")]
        self.assertEqual(pages, ["page:1", "page:2", "page:3"])

    def test_unreachable_detail_404_counts_as_failure(self):
        library = self.make()
        self.server.overrides["detail:1003"] = what_library.FetchResponse(status=404)
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "http_status")
        self.assertEqual(report.failed, 1)
        self.assertEqual(report.done, 2)

    def test_only_documented_endpoints_used(self):
        library = self.make()
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_PUBLISHED)
        paths = {call["path"] for call in self.server.calls}
        self.assertEqual(
            paths,
            {
                what_library.TREE_PATH,
                what_library.LIST_PATH,
                what_library.HOME_INDEX_PATH,
                what_library.INDEX_V2_PATH,
                what_library.CDK_LIST_PATH,
                "/v1/content/detail/1001",
                "/v1/content/detail/1002",
                "/v1/content/detail/1003",
                f"/v1/content/detail/{HOW_OWNED}",
            },
        )
        # 绝不调用 /v1/wiki/entry（与树同源）和 B 站 API
        self.assertNotIn("/v1/wiki/entry", paths)
        self.assertTrue(all("bilibili" not in c["url"] for c in self.server.calls))
        page_call = next(call for call in self.server.calls if call["key"] == "page:1")
        self.assertEqual(page_call["url"], "https://www.gamekee.com/v1/content/pageList?page_no=1&limit=100")
        self.assertEqual(what_library.API_HEADERS["game-alias"], "stellasora")

    def test_home_or_index_v2_failure_aborts_without_publish(self):
        library = self.make()
        self.server.overrides["index_v2"] = what_library.FetchResponse(status=500)
        report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertFalse(self.root.joinpath(what_library.POINTER_NAME).exists())

    def test_url_whitelist_rules(self):
        self.assertTrue(what_library._url_allowed("https://www.gamekee.com/v1/entry/treesByPidV1"))
        self.assertFalse(what_library._url_allowed("http://www.gamekee.com/v1/entry/treesByPidV1"))
        self.assertFalse(what_library._url_allowed("https://evil.example/v1/content/pageList"))
        self.assertFalse(what_library._url_allowed("https://www.gamekee.com:8443/v1/content/pageList"))
        self.assertFalse(what_library._url_allowed("https://cdnimg-v2.gamekee.com/a.png"))


# ---------------------------------------------------------------- 时间信息


class GenerationInfoTests(LibraryTestCase):
    def test_age_and_stale(self):
        library = self.make()
        library.refresh()
        with library.open_current() as (_conn, generation):
            self.assertAlmostEqual(generation.age_hours(now=BASE_TIME), 0, delta=0.02)
            self.assertFalse(generation.is_stale(6, now=BASE_TIME))
            self.assertTrue(generation.is_stale(0, now=BASE_TIME + timedelta(hours=7)))

    def test_cancelled_refresh_leaves_last_verified_untouched(self):
        library = self.make()
        first = library.refresh()
        self.server.calls.clear()
        token = what_library.RefreshCancel()
        token.cancel()
        report = library.refresh(cancel=token)
        self.assertEqual(report.status, what_library.STATUS_CANCELLED)
        self.assertEqual(report.last_verified, first.last_verified)
        self.assertEqual(self.pointer()["last_verified"], first.last_verified)
        # 阶段 A 之后取消：不切库，指针代数与可见代都保持旧的。
        self.assertEqual(self.pointer()["generation"], first.generation)
        self.assertEqual(len(self.generations()), 1)
        self.assertEqual(self.server.detail_ids(), [])


# ---------------------------------------------------------------- v1 升级迁移与回退


class MigrationAndRollbackTests(LibraryTestCase):
    def _write_v1_generation(self, library: what_library.WhatLibrary) -> Tuple[Path, bytes]:
        """构造真实的 user_version=1 旧库（含 raw_gzip，但不含 v2 新列/rag 表）。"""
        import what_parse

        self.root.mkdir(parents=True, exist_ok=True)
        db_name = "kb-20261125T000000Z.sqlite3"
        db_path = self.root / db_name
        conn = sqlite3.connect(str(db_path))
        conn.executescript(
            """
            PRAGMA journal_mode = DELETE;
            PRAGMA user_version = 1;
            CREATE TABLE article(
              content_id INTEGER PRIMARY KEY,
              title TEXT NOT NULL,
              summary TEXT,
              list_entry_id INTEGER,
              type INTEGER,
              tree_path TEXT,
              list_updated_at INTEGER,
              detail_updated_at INTEGER,
              word_count INTEGER,
              image_num INTEGER,
              availability TEXT NOT NULL,
              raw_sha256 TEXT NOT NULL,
              raw_gzip BLOB
            );
            """
        )
        arts = [
            (1001, "优叶", "/旅人图鉴/优叶", TRAVELER_NODES),
            (1002, "泡沫", "/秘纹图鉴/泡沫", SIGIL_NODES),
            (1003, "加载漫画", "/攻略区/加载漫画", MEDIA_ONLY_NODES),
            (HOW_OWNED, "水系阵容推荐", None, [rich_paragraph({"text": "水系推荐思路"})]),
        ]
        for cid, name, tpath, nodes in arts:
            d = self.game.detail_payload(cid)["data"]
            d["content_json"] = json.dumps(nodes, ensure_ascii=False)
            art = what_parse.parse_detail(d, tree_path=tpath)
            conn.execute(
                "INSERT INTO article VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    cid, name, "", d["entry_id"], 4, tpath, d["updated_at"],
                    d["updated_at"], 10, 0, art.status, art.raw_sha256, art.raw_gzip,
                ),
            )
        conn.commit()
        conn.close()

        ptr = {
            "schema": "what-library-1",
            "generation": "kb-20261125T000000Z",
            "db_file": db_name,
            "built_at": "2026-11-25T00:00:00+00:00",
            "last_verified": "2026-11-25T00:00:00+00:00",
            "articles": 4,
            "listed": 4,
            "coverage": {},
        }
        ptr_bytes = json.dumps(ptr, ensure_ascii=False, indent=1).encode("utf-8")
        (self.root / what_library.POINTER_NAME).write_bytes(ptr_bytes)
        return db_path, ptr_bytes

    def test_v1_open_is_schema_upgrade_not_corrupt_and_failure_preserves_v1(self):
        library = self.make()
        v1_db, v1_ptr_bytes = self._write_v1_generation(library)
        v1_db_bytes = v1_db.read_bytes()

        # 1) 在线 open_current 遇到完好 v1：明确报 schema_upgrade（pending），绝不报 corrupt
        with self.assertRaises(what_library.WhatLibraryUnavailable) as raised:
            with library.open_current():
                pass
        self.assertEqual(raised.exception.kind, "pending")
        self.assertEqual(raised.exception.reason, "schema_upgrade")

        # 2) 首次 v2 更新中途失败：v1 指针与 v1 库逐字节保持不变
        self.server.overrides["index_v2"] = what_library.FetchResponse(status=503)
        fail_report = library.refresh()
        self.assertEqual(fail_report.status, what_library.STATUS_FAILED)
        self.assertEqual((self.root / what_library.POINTER_NAME).read_bytes(), v1_ptr_bytes)
        self.assertEqual(v1_db.read_bytes(), v1_db_bytes)

        # 3) 重试成功：复用 v1 的 4 篇 raw_gzip（detail 请求 0 次），备份 v1 指针，发布 v2
        self.server.overrides.pop("index_v2")
        self.server.calls.clear()
        ok_report = library.refresh()
        self.assertEqual(ok_report.status, what_library.STATUS_PUBLISHED)
        self.assertEqual(ok_report.reused, 4)
        self.assertEqual(self.server.detail_ids(), [])
        self.assertTrue((self.root / what_library.V1_BACKUP_POINTER_NAME).exists())
        self.assertEqual((self.root / what_library.V1_BACKUP_POINTER_NAME).read_bytes(), v1_ptr_bytes)

        with library.open_current() as (conn, gen):
            self.assertEqual(gen.schema_version, what_db.SCHEMA_VERSION)
            self.assertEqual(self.query_attack(conn).candidates[0].value, "7484")

        # 4) 回退到 v1：逐字节恢复 v1 指针与 v1 库
        restored = library.restore_v1_backup()
        self.assertEqual(restored.name, "kb-20261125T000000Z")
        self.assertEqual((self.root / what_library.POINTER_NAME).read_bytes(), v1_ptr_bytes)
        self.assertEqual(v1_db.read_bytes(), v1_db_bytes)


# ---------------------------------------------------------------- 取消—提交互斥（Barrier 竞态）


class CommitMutexBarrierTests(LibraryTestCase):
    def test_cancel_wins_inside_commit_lock(self):
        library = self.make()
        first = library.refresh()
        token = what_library.RefreshCancel()
        entered = threading.Event()
        release = threading.Event()

        real_deliver = library._deliver_generation

        def hook_deliver(staging_path):
            res = real_deliver(staging_path)
            entered.set()
            release.wait(5)
            return res

        with mock.patch.object(library, "_deliver_generation", side_effect=hook_deliver):
            out = {}
            self.game.add(1005, "琥珀", section="旅人图鉴", nodes=AMBAR_NODES)

            def run():
                out["report"] = library.refresh(cancel=token)

            t = threading.Thread(target=run)
            t.start()
            self.assertTrue(entered.wait(5))
            # 交付完成后、进 commit_lock 前置取消
            token.cancel()
            release.set()
            t.join(5)

        self.assertEqual(out["report"].status, what_library.STATUS_CANCELLED)
        self.assertEqual(self.pointer()["generation"], first.generation)

    def test_commit_wins_before_cancel_and_post_notify_error_stays_published(self):
        library = self.make()
        first = library.refresh()
        token = what_library.RefreshCancel()
        after_replace = threading.Event()
        real_replace = what_library.os.replace

        def hook_replace(src, dst):
            real_replace(src, dst)
            if Path(dst).name == what_library.POINTER_NAME:
                # 刚完成原子替换后，即使取消或状态回调失败，也必须报告已发布
                token.cancel()
                after_replace.set()

        def failing_emit(ev):
            if ev.get("stage") == "publish":
                raise RuntimeError("emit boom after publish")

        with mock.patch.object(what_library.os, "replace", side_effect=hook_replace):
            self.game.add(1005, "琥珀", section="旅人图鉴", nodes=AMBAR_NODES)
            report = library.refresh(cancel=token, progress=failing_emit)

        self.assertTrue(after_replace.is_set())
        self.assertEqual(report.status, what_library.STATUS_PUBLISHED)
        self.assertNotEqual(self.pointer()["generation"], first.generation)
        self.assertIn("post_publish_emit_warn", [r["code"] for r in report.reasons])

    def test_os_replace_failure_keeps_old_pointer(self):
        library = self.make()
        first = library.refresh()
        with mock.patch.object(what_library.os, "replace", side_effect=OSError("rename locked")):
            self.game.add(1005, "琥珀", section="旅人图鉴", nodes=AMBAR_NODES)
            report = library.refresh()
        self.assertEqual(report.status, what_library.STATUS_FAILED)
        self.assertEqual(report.error_code, "publish_failed")
        self.assertEqual(self.pointer()["generation"], first.generation)


# ---------------------------------------------------------------- 扩采发现与防误删反例


class DiscoveryAndRetentionTests(LibraryTestCase):
    def test_out_of_budget_discovered_article_is_retained_not_deleted(self):
        # 1001 正文引用站内 2001；第一轮 discovery_budget=1 抓到 2001
        self.game.set_nodes(
            1001,
            [
                rich_paragraph({"type": "link", "url": "https://www.gamekee.com/stellasora/2001.html", "children": [{"text": "延伸页面1"}]}),
            ],
        )
        # 把 2001 和 2002 放进 detail override（不在 pageList 清单里！）
        d2001 = {
            "code": 0, "msg": "成功",
            "data": {"id": 2001, "content_id": 2001, "type": 4, "title": "站内发现1", "summary": "", "entry_id": 92001, "image_num": 0, "word_count": 10, "updated_at": 1, "content_json": json.dumps([rich_paragraph({"text": "发现页2001正文"})], ensure_ascii=False)},
        }
        d2002 = {
            "code": 0, "msg": "成功",
            "data": {"id": 2002, "content_id": 2002, "type": 4, "title": "站内发现2", "summary": "", "entry_id": 92002, "image_num": 0, "word_count": 10, "updated_at": 1, "content_json": json.dumps([rich_paragraph({"text": "发现页2002正文"})], ensure_ascii=False)},
        }
        self.server.overrides["detail:2001"] = json_response(d2001)
        self.server.overrides["detail:2002"] = json_response(d2002)

        lib = self.make(discovery_budget=1)
        r1 = lib.refresh()
        self.assertEqual(r1.status, what_library.STATUS_PUBLISHED)
        self.assertEqual(r1.discovered, 1)

        # 第二轮：1001 改成优先引用 2000（排序在 2001 之前），把 2001 挤出 budget=1！
        d2000 = {
            "code": 0, "msg": "成功",
            "data": {"id": 2000, "content_id": 2000, "type": 4, "title": "站内发现0", "summary": "", "entry_id": 92000, "image_num": 0, "word_count": 10, "updated_at": 1, "content_json": json.dumps([rich_paragraph({"text": "发现页2000正文"})], ensure_ascii=False)},
        }
        self.server.overrides["detail:2000"] = json_response(d2000)
        self.game.touch(1001, 1795999999)
        self.game.set_nodes(
            1001,
            [
                rich_paragraph({"type": "link", "url": "https://www.gamekee.com/stellasora/2000.html", "children": [{"text": "新发现0"}]}),
                rich_paragraph({"type": "link", "url": "https://www.gamekee.com/stellasora/2001.html", "children": [{"text": "旧发现1"}]}),
            ],
        )
        r2 = lib.refresh()
        self.assertEqual(r2.status, what_library.STATUS_PUBLISHED)
        self.assertEqual(r2.removed, 0)  # 2001 不得因发现预算为 1 被判定删除
        self.assertEqual(r2.retained_discovered, 1)
        with lib.open_current() as (conn, _gen):
            row = conn.execute("SELECT discovery_source FROM article WHERE content_id=2001").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["discovery_source"], "link_discovered_retained")

    def test_705622_zero_word_count_guide_and_type17_isolation(self):
        # 705622 word_count=0 但有长正文，必须入主检索池；type=17 社区水贴入 article 但隔离出 rag_doc
        self.game.add(
            705622,
            "新手星塔速成班入门到养老手册1.1",
            section=None,
            in_tree=False,
            nodes=[rich_paragraph({"text": "新手入坑开荒优先看这篇速成班指南，" + "长攻略正文" * 120})],
        )
        self.game.add(
            705736,
            "入坑国际服好点还是国服",
            section=None,
            in_tree=False,
            type=17,
            nodes=[rich_paragraph({"text": "萌新问个问题入坑国际服好点还是国服"})],
        )
        # 强制 705622 的 word_count=0
        orig_detail_payload = self.game.detail_payload

        def patched_detail(cid):
            p = orig_detail_payload(cid)
            if p and cid == 705622:
                p["data"]["word_count"] = 0
            return p

        self.game.detail_payload = patched_detail
        lib = self.make()
        report = lib.refresh()
        self.assertEqual(report.status, what_library.STATUS_PUBLISHED)
        with lib.open_current() as (conn, _gen):
            r_guide = conn.execute("SELECT doc_role FROM article WHERE content_id=705622").fetchone()
            self.assertEqual(r_guide["doc_role"], "guide_article")
            rag_guide = conn.execute("SELECT COUNT(*) FROM rag_doc WHERE content_id=705622").fetchone()[0]
            self.assertEqual(rag_guide, 1)

            r_q = conn.execute("SELECT doc_role FROM article WHERE content_id=705736").fetchone()
            self.assertEqual(r_q["doc_role"], "community_post")
            rag_q = conn.execute("SELECT COUNT(*) FROM rag_doc WHERE content_id=705736").fetchone()[0]
            self.assertEqual(rag_q, 0)  # 水贴隔离出 rag_doc


def detail_payload(content_id: int, nodes, *, title="测试角色", image_num=0, word_count=100):
    return {
        "code": 0,
        "msg": "成功",
        "data": {
            "id": content_id,
            "content_id": content_id,
            "type": 4,
            "title": title,
            "summary": "",
            "entry_id": 1,
            "image_num": image_num,
            "word_count": word_count,
            "updated_at": 1795000000,
            "content_json": json.dumps(nodes, ensure_ascii=False),
        },
    }


def tjmeta_payload(content_id: int, *, title="", page_title="琥珀", pc_src="//cdn/pc.png",
                   wap_src="//cdn/wap.png"):
    doc = {
        "__tjMeta": True,
        "pages": [
            {
                "id": "page-1",
                "title": page_title,
                "icon": "<svg xmlns='http://www.w3.org/2000/svg'></svg>",
                "data": {
                    "nodeType": "container",
                    "children": [
                        {
                            "nodeType": "element",
                            "elementType": "image",
                            "name": "图片",
                            "props": {"src": pc_src},
                        },
                        {
                            "nodeType": "element",
                            "elementType": "text",
                            "name": "文本",
                            "props": {
                                "content": [
                                    {"type": "paragraph", "children": [{"text": "所属"}]}
                                ]
                            },
                        },
                    ],
                },
                "wapData": {
                    "nodeType": "container",
                    "children": [
                        {
                            "nodeType": "element",
                            "elementType": "image",
                            "name": "图片",
                            "props": {"src": wap_src},
                        }
                    ],
                },
            }
        ],
        "content_live_2d": json.dumps(
            [{"title": "琥珀", "cover": "//cdn/cover.png", "lh": "//cdn/lh.png", "live2d": []}]
        ),
        "content_bg": "//cdn/bg.png",
        "content_wap_bg": "",
    }
    return {
        "code": 0,
        "msg": "成功",
        "data": {
            "id": content_id,
            "content_id": content_id,
            "type": 4,
            "title": title,
            "image_num": 0,
            "word_count": 0,
            "updated_at": 1795000000,
            "content_json": json.dumps(doc, ensure_ascii=False),
        },
    }


class ParseArrayTests(unittest.TestCase):
    """数组分支：分派、显式状态、等级、主辅位、表格、术语、媒体角色。"""

    def test_two_schemas_dispatch(self):
        arr = what_parse.parse_raw_dir_entry(detail_payload(1, [rich_paragraph({"text": "正文"})]))
        self.assertEqual(arr.schema, what_parse.SCHEMA_ARRAY)
        self.assertEqual(arr.status, what_parse.STATUS_OK)
        self.assertEqual(arr.entity_kind, "article")
        obj = what_parse.parse_raw_dir_entry(tjmeta_payload(2, page_title="琥珀"))
        self.assertEqual(obj.schema, what_parse.SCHEMA_TJMETA)
        self.assertEqual(obj.status, what_parse.STATUS_OK)
        self.assertEqual(what_parse.SCHEMA_TJMETA, "tjmeta")
        # 三族 schema 值不与 GameKee 的两种顶层形状重名
        self.assertNotIn(
            what_parse.SCHEMA_WIKI_TRAVELER,
            (what_parse.SCHEMA_ARRAY, what_parse.SCHEMA_TJMETA),
        )

    def test_bad_json_and_unknown_schema_are_distinct(self):
        bad = detail_payload(3, [])
        bad["data"]["content_json"] = "{not json"
        art = what_parse.parse_raw_dir_entry(bad)
        self.assertEqual(art.status, what_parse.STATUS_BAD_JSON)

        unknown = detail_payload(4, [])
        unknown["data"]["content_json"] = json.dumps(42)
        art2 = what_parse.parse_raw_dir_entry(unknown)
        self.assertEqual(art2.status, what_parse.STATUS_UNKNOWN_SCHEMA)

        empty = detail_payload(5, [])
        empty["data"]["content_json"] = ""
        art3 = what_parse.parse_raw_dir_entry(empty)
        self.assertEqual(art3.status, what_parse.STATUS_EMPTY)

    def test_media_only_vs_no_text(self):
        """只有媒体 → media_only；既无文字也无媒体 → 不复用 media_only。"""
        only_media = what_parse.parse_raw_dir_entry(
            detail_payload(6, [rich_paragraph(image_node("//cdn/a.png"))])
        )
        self.assertEqual(only_media.status, what_parse.STATUS_MEDIA_ONLY)

        nothing = what_parse.parse_raw_dir_entry(
            detail_payload(7, [{"type": "divider", "children": []}])
        )
        self.assertEqual(nothing.status, what_parse.STATUS_NO_TEXT)

    def test_empty_title_uses_page_title(self):
        """空 detail.title 时用 pages[0].title，且来源可追溯，不从空标题猜主体名。"""
        art = what_parse.parse_raw_dir_entry(tjmeta_payload(8, title="", page_title="缇莉娅"))
        self.assertEqual(art.title, "")
        self.assertEqual(art.title_alt, "缇莉娅")
        self.assertEqual(art.title_alt_source, "pages[0].title")
        self.assertEqual(art.display_title, "缇莉娅")

    def test_level_types_mixed_and_exact_match(self):
        art = what_parse.parse_raw_dir_entry(
            detail_payload(9, [fight_info([(1, 100, 700), ("90", 7484, 51179)])]),
            tree_path="/旅人图鉴/旅人图鉴/优叶",
        )
        self.assertEqual(art.levels, [1, 90])
        level90 = [f for f in art.facts if f.qualifier == "level:90" and f.field_key == "stat.attack"]
        self.assertEqual([f.value_text for f in level90], ["7484"])

    def test_main_and_sub_effect_are_separate_blocks(self):
        art = what_parse.parse_raw_dir_entry(
            detail_payload(
                10,
                [
                    skill_info("主位效果", [("", "全队水系伤害提升6%。")]),
                    skill_info("辅位效果", [("", "进入星塔时，获得水之音3个。")]),
                ],
            )
        )
        main = [f for f in art.facts if f.field_key == "sigil.main_effect"]
        sub = [f for f in art.facts if f.field_key == "sigil.sub_effect"]
        self.assertEqual(len(main), 1)
        self.assertEqual(len(sub), 1)
        self.assertIn("水系伤害提升6%", main[0].value_text)
        self.assertIn("水之音3个", sub[0].value_text)

    def test_skill_entries_name_desc_not_block_title(self):
        art = what_parse.parse_raw_dir_entry(
            detail_payload(11, [skill_info("天赋", [("", "第一条效果"), ("", "第二条效果")])])
        )
        keys = [(f.field_key, f.ordinal, f.value_text) for f in art.facts]
        self.assertEqual(
            keys,
            [("skill.talent", 1, "第一条效果"), ("skill.talent", 2, "第二条效果")],
        )

    def test_profile_salary_and_bonus_merge(self):
        art = what_parse.parse_raw_dir_entry(
            detail_payload(12, [profile_block([("生日", "3月5日"), ("薪资", "10"), ("俸禄", "20")])])
        )
        salary = [f for f in art.facts if f.field_key == "salary"]
        self.assertEqual([f.value_text for f in salary], ["10", "20"])
        birthday = [f for f in art.facts if f.field_key == "birthday"]
        self.assertEqual(birthday[0].value_text, "3月5日")

    def test_table_pure_image_is_needs_review(self):
        table = {
            "type": "table",
            "children": [
                {
                    "type": "table-row",
                    "children": [
                        {"type": "table-cell", "children": [rich_paragraph({"text": "弱点"})]},
                        {"type": "table-cell", "children": [rich_paragraph(image_node("//cdn/w.png"))]},
                    ],
                }
            ],
        }
        art = what_parse.parse_raw_dir_entry(detail_payload(13, [table]))
        cell_imgs = [m for m in art.media if m.role_evidence.startswith("表格单元格内纯图")]
        self.assertEqual(len(cell_imgs), 1)
        self.assertEqual(cell_imgs[0].role, what_parse.ROLE_UNKNOWN)
        self.assertEqual(cell_imgs[0].role_status, what_parse.NEEDS_REVIEW)

    def test_popover_term_direction(self):
        node = {
            "type": "popover-comment",
            "children": [{"text": "所属なし"}],
            "data": [{"type": "paragraph", "children": [{"text": "直接翻译为【无所属】"}]}],
        }
        art = what_parse.parse_raw_dir_entry(detail_payload(14, [rich_paragraph(node)]))
        self.assertEqual(len(art.terms), 1)
        term = art.terms[0]
        self.assertEqual(term.display_term, "所属なし")
        self.assertEqual(term.meaning_text, "直接翻译为【无所属】")
        self.assertEqual(term.lang, "ja")

    def test_nav_image_requires_link_evidence(self):
        """728502 的形状：导航图与 link 分处同一 infoList 项的 content / title 两子树。"""
        block = illustrated(
            "character-info",
            {
                "title": "导航",
                "infoList": [
                    {
                        "title": {
                            "type": "simpleEditor",
                            "data": [
                                {
                                    "type": "paragraph",
                                    "children": [
                                        {"type": "link", "url": "https://x/714580.html",
                                         "children": [{"text": "水"}]}
                                    ],
                                }
                            ],
                        },
                        "content": {
                            "type": "simpleEditor",
                            "data": [
                                {
                                    "type": "paragraph",
                                    "children": [
                                        {"text": ""},
                                        image_node("//cdn/nav.png"),
                                        {"text": ""},
                                    ],
                                }
                            ],
                        },
                    }
                ],
            },
        )
        art = what_parse.parse_raw_dir_entry(detail_payload(15, [block]))
        nav = [m for m in art.media if m.role == what_parse.ROLE_NAV]
        self.assertEqual(len(nav), 1)
        self.assertIn("link", nav[0].role_evidence)

    def test_audio_roles_never_body_image(self):
        block = illustrated(
            "audio-info",
            {
                "title": "语音",
                "tabs": [{"key": "k1", "label": "中配"}],
                "list": [
                    {
                        "title": simple_editor("日常语音"),
                        "filterTabKey": "k1",
                        "content": [
                            {
                                "audio": "//cdn/v.ogg",
                                "name": simple_editor("打招呼"),
                                "desc": simple_editor("你来了。"),
                            }
                        ],
                    }
                ],
            },
        )
        art = what_parse.parse_raw_dir_entry(detail_payload(16, [block]))
        audio = [m for m in art.media if m.kind == what_parse.KIND_AUDIO]
        self.assertTrue(audio)
        for media in audio:
            self.assertNotEqual(media.role, what_parse.ROLE_BODY)
            self.assertEqual(media.role, what_parse.ROLE_AUDIO_ASSET)
        self.assertEqual(audio[0].locale, "中配")

    def test_tjmeta_pc_and_mobile_are_separate_positions(self):
        art = what_parse.parse_raw_dir_entry(
            tjmeta_payload(17, pc_src="//cdn/pc.png", wap_src="//cdn/wap.png")
        )
        design = [m for m in art.media if m.side in ("pc", "mobile")]
        self.assertEqual({m.side for m in design}, {"pc", "mobile"})
        self.assertEqual({m.url for m in design}, {"//cdn/pc.png", "//cdn/wap.png"})
        for media in design:
            self.assertIn("/children", media.source_path)

    def test_live2d_and_background_not_sendable(self):
        art = what_parse.parse_raw_dir_entry(tjmeta_payload(18))
        for media in art.media:
            if media.kind in (what_parse.KIND_LIVE2D, what_parse.KIND_BACKGROUND):
                self.assertNotIn(media.role, (what_parse.ROLE_BODY, what_parse.ROLE_ART))

    def test_all_pointers_resolve(self):
        nodes = [
            profile_block([("生日", "3月5日")]),
            fight_info([(90, 7484, 51179)]),
            skill_info("主位效果", [("梦幻泡影", "全队水系伤害提升6%。")]),
            rich_paragraph({"text": "正文"}, image_node("//cdn/b.png")),
        ]
        payload = detail_payload(19, nodes)
        art = what_parse.parse_raw_dir_entry(payload)
        doc = json.loads(payload["data"]["content_json"])
        missing = []
        for item in art.chunks + art.media:
            ok, _ = what_parse.resolve_pointer(doc, item.source_path)
            if not ok:
                missing.append(item.source_path)
        self.assertEqual(missing, [])


class QueryTests(unittest.TestCase):
    """查询：规范字段、精确等级、无源字段不吞项、多候选、跨标点复核、无名称检索。"""

    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmpdir.name) / "t.sqlite3"

        traveler = what_parse.parse_raw_dir_entry(
            detail_payload(
                1001,
                [
                    profile_block([("生日", "3月5日"), ("所属", "地理协会"), ("薪资", "10")]),
                    fight_info([(1, 100, 700), ("90", 7484, 51179)]),
                ],
                title="优叶",
            ),
            tree_path="/旅人图鉴/旅人图鉴/优叶",
        )
        sigil_a = what_parse.parse_raw_dir_entry(
            detail_payload(
                1002,
                [
                    illustrated(
                        "audio-info",
                        {"title": "基本信息", "tabs": [], "list": []},
                    ),
                    skill_info("主位效果", [("梦幻泡影", "全队水系伤害提升6%。")]),
                    skill_info("辅位效果", [("", "进入星塔时，获得水之音3个，每个提升0.3%水系伤害。")]),
                ],
                title="泡沫",
            ),
            tree_path="/秘纹图鉴/秘纹图鉴/泡沫",
        )
        sigil_b = what_parse.parse_raw_dir_entry(
            detail_payload(
                1003,
                [skill_info("辅位效果", [("", "进入星塔时，获得水之音3个，每个提升0.3%水系伤害。")])],
                title="浪花",
            ),
            tree_path="/秘纹图鉴/秘纹图鉴/浪花",
        )
        fake_hit = what_parse.parse_raw_dir_entry(
            detail_payload(
                1004,
                [rich_paragraph({"text": "水、系伤害测试用段落，用来验证跨标点假命中被剔除。"})],
                title="测试文章",
            )
        )
        dup_name = what_parse.parse_raw_dir_entry(
            detail_payload(1005, [rich_paragraph({"text": "同名实体之一"})], title="琥珀"),
            tree_path="/旅人图鉴/旅人图鉴/琥珀",
        )
        # 同名但不同种类的第二个实体（真实语料里「琥珀」既是旅人也是 NPC 对话）
        dup_name_2 = what_parse.parse_raw_dir_entry(
            detail_payload(1006, [rich_paragraph({"text": "同名实体之二"})], title="琥珀"),
            tree_path="/NPC/卫星图鉴/琥珀",
        )
        cls.stats = what_db.build_from_articles(
            cls.db_path,
            [traveler, sigil_a, sigil_b, fake_hit, dup_name, dup_name_2],
            meta={"test": True},
        )
        cls.conn = what_db.open_db(str(cls.db_path))

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls.tmpdir.cleanup()

    def q(self, intent):
        return what_query.run_query(self.conn, intent)

    def test_field_canonical_name_mapping(self):
        r = self.q(
            {
                "mode": "field",
                "subject": {"name": "优叶", "kind": "traveler"},
                "fields": ["stat.attack"],
                "levels": [90],
            }
        )
        self.assertEqual(r.status, "ok")
        self.assertEqual([c.value for c in r.candidates], ["7484"])
        self.assertEqual(r.candidates[0].qualifier, "level:90")

    def test_field_chinese_alias_same_result(self):
        r = self.q(
            {
                "mode": "field",
                "subject": {"name": "优叶", "kind": "traveler"},
                "fields": ["攻击"],
                "levels": [90],
            }
        )
        self.assertEqual([c.value for c in r.candidates], ["7484"])

    def test_exact_level_does_not_leak_other_level(self):
        r = self.q(
            {
                "mode": "field",
                "subject": {"name": "优叶", "kind": "traveler"},
                "fields": ["stat.attack"],
                "levels": [1],
            }
        )
        self.assertEqual([(c.value, c.qualifier) for c in r.candidates], [("100", "level:1")])

    def test_illegal_level_lists_available(self):
        r = self.q(
            {
                "mode": "field",
                "subject": {"name": "优叶", "kind": "traveler"},
                "fields": ["stat.attack"],
                "levels": [95],
            }
        )
        self.assertEqual(r.status, "not_found")
        self.assertIn(90, r.available_levels)
        self.assertEqual(r.candidates, [])

    def test_slot_condition_narrows_field_not_text(self):
        """槽位（主位/辅位）是结构维度：正文里没有「主位」二字也要命中。"""
        r = self.q(
            {
                "mode": "field",
                "subject": {"name": None},
                "fields": ["sigil.main_effect", "sigil.sub_effect"],
                "conditions": {"slot": "主位", "attribute": "水系"},
            }
        )
        self.assertEqual(len(r.candidates), 1)
        self.assertEqual(r.candidates[0].field_key, "sigil.main_effect")
        self.assertIn("全队水系伤害提升6%", r.candidates[0].value)

        conflict = self.q(
            {
                "mode": "field",
                "subject": {"name": None},
                "fields": ["sigil.sub_effect"],
                "conditions": {"slot": "主位"},
            }
        )
        self.assertEqual(conflict.status, "not_found")
        self.assertEqual(conflict.candidates, [])

    def test_age_no_source_but_other_fields_still_returned(self):
        only_age = self.q(
            {
                "mode": "field",
                "subject": {"name": "优叶", "kind": "traveler"},
                "fields": ["age"],
            }
        )
        self.assertEqual(only_age.status, "no_source")
        self.assertIn("未标注年龄", only_age.message)

        mixed = self.q(
            {
                "mode": "field",
                "subject": {"name": "优叶", "kind": "traveler"},
                "fields": ["age", "birthday"],
            }
        )
        self.assertEqual(mixed.status, "ok")
        self.assertEqual([c.value for c in mixed.candidates], ["3月5日"])
        self.assertIn("未标注年龄", mixed.message)

    def test_multi_candidates_are_all_kept(self):
        r = self.q(
            {
                "mode": "article",
                "literal": "进入星塔时",
                "query": "进入星塔时",
            }
        )
        self.assertEqual(r.status, "ok")
        titles = {c.title for c in r.candidates}
        self.assertIn("泡沫", titles)
        self.assertIn("浪花", titles)
        self.assertEqual(r.stats["distinct_articles"], 2)

    def test_article_kind_filter_narrows_scope(self):
        inside = self.q(
            {"mode": "article", "literal": "进入星塔时", "query": "进入星塔时", "kind": "sigil"}
        )
        outside = self.q(
            {"mode": "article", "literal": "进入星塔时", "query": "进入星塔时", "kind": "traveler"}
        )
        self.assertTrue(inside.candidates)
        self.assertEqual(outside.candidates, [])

    def test_cross_punctuation_false_hit_is_rejected(self):
        r = self.q(
            {
                "mode": "article",
                "literal": "水系伤害",
                "query": "水系伤害",
            }
        )
        for cand in r.candidates:
            self.assertIn("水系伤害", cand.value)
        rejected_bodies = [x["body"] for x in r.rejected]
        self.assertTrue(any("水、系伤害" in b for b in rejected_bodies))

    def test_verify_before_truncate(self):
        r = self.q(
            {"mode": "article", "literal": "水系伤害", "query": "水系伤害", "limit": 1}
        )
        self.assertEqual(len(r.candidates), 1)
        self.assertIn("水系伤害", r.candidates[0].value)
        self.assertEqual(r.stats["fts_hits"], r.stats["verified"] + r.stats["rejected"])

    def test_same_name_keeps_all_candidates(self):
        r = self.q(
            {
                "mode": "field",
                "subject": {"name": "琥珀"},
                "fields": ["birthday"],
            }
        )
        # 同名多实体：列出全部候选，不静默挑第一条
        self.assertEqual(len(r.also_named), 2)
        kinds = {x["kind"] for x in r.also_named}
        self.assertEqual(kinds, {"traveler", "npc"})

    def test_media_unknown_not_sendable(self):
        r = self.q({"mode": "media", "subject": {"name": "优叶", "kind": "traveler"}})
        for cand in r.candidates:
            self.assertIn(cand.role, what_query.SENDABLE_ROLES)
            self.assertEqual(cand.role_status, "judged")

    def test_missing_subject_name_rejected(self):
        r = self.q({"mode": "field", "fields": ["birthday"]})
        self.assertEqual(r.status, "invalid_intent")

    def test_unknown_field_reports_clarify(self):
        r = self.q(
            {
                "mode": "field",
                "subject": {"name": "优叶", "kind": "traveler"},
                "fields": ["不存在的字段"],
            }
        )
        self.assertEqual(r.status, "clarify")


class SegmentationTests(unittest.TestCase):
    """分词契约：写入与查询共用同一函数，CJK 逐字。"""

    def test_seg_is_symmetric_and_char_wise(self):
        text = "优叶 3月5日"
        encoded = what_db.seg(text)
        self.assertIn("\u0001优\u0001", encoded)
        self.assertIn("\u0001叶\u0001", encoded)
        # 非 CJK 原样保留
        self.assertIn("3月", encoded.replace("\u0001", ""))

    def test_fts_query_matches_write_side(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            path = Path(tmp.name) / "s.sqlite3"
            art = what_parse.parse_raw_dir_entry(
                detail_payload(2001, [rich_paragraph({"text": "全队水系伤害提升6%"})])
            )
            what_db.build_from_articles(path, [art])
            conn = what_db.open_db(str(path))
            try:
                q = what_db.fts_query("水系伤害")
                rows = conn.execute(
                    "SELECT c.body FROM chunk_fts JOIN chunk c ON c.chunk_id=chunk_fts.rowid"
                    " WHERE chunk_fts MATCH ?",
                    (q,),
                ).fetchall()
                self.assertTrue(rows)
                self.assertIn("水系伤害", rows[0]["body"])
            finally:
                conn.close()
        finally:
            tmp.cleanup()


class TabMediaRoleTests(unittest.TestCase):
    """① 页签媒体按真实文件类型定角色：mp4 不是 character_art，封面仍是图片用途。"""

    def test_tab_video_src_is_video_asset_not_art(self):
        block = illustrated(
            "tab-info",
            {
                "title": "视频",
                "tabList": [
                    {
                        "title": "第一话",
                        "type": "video",
                        "content": [{"src": "//cdn/ep1.mp4", "cover": "//cdn/ep1.png"}],
                    }
                ],
            },
        )
        art = what_parse.parse_raw_dir_entry(detail_payload(21, [block]))
        src = [m for m in art.media if m.url.endswith(".mp4")]
        cover = [m for m in art.media if m.url.endswith(".png")]
        self.assertEqual(src[0].kind, what_parse.KIND_VIDEO)
        self.assertEqual(src[0].role, what_parse.ROLE_VIDEO_ASSET)
        self.assertIn("不作图片候选", src[0].role_evidence)
        self.assertEqual(cover[0].kind, what_parse.KIND_IMAGE)
        self.assertEqual(cover[0].role, what_parse.ROLE_UNKNOWN)
        self.assertEqual(cover[0].role_status, what_parse.NEEDS_REVIEW)
        self.assertIn("视频封面", cover[0].role_evidence)

    def test_tab_string_video_not_art(self):
        block = illustrated(
            "tab-info",
            {"title": "视频", "tabList": [{"title": "第一话", "content": ["//cdn/ep1.mp4"]}]},
        )
        art = what_parse.parse_raw_dir_entry(detail_payload(22, [block]))
        item = [m for m in art.media if m.url.endswith(".mp4")][0]
        self.assertEqual(item.kind, what_parse.KIND_VIDEO)
        self.assertEqual(item.role, what_parse.ROLE_VIDEO_ASSET)


class MediaOrderTests(unittest.TestCase):
    """G13：媒体顺序按真实节点下标（数字比较），不是字符串比较。"""

    def test_natural_key_compares_indexes_numerically(self):
        paths = ["/a/content/0", "/a/content/10", "/a/content/2", "/a/content/17", "/a/content/9"]
        self.assertEqual(
            sorted(paths, key=what_query.natural_key),
            ["/a/content/0", "/a/content/2", "/a/content/9", "/a/content/10", "/a/content/17"],
        )

    def test_real_swimsuit_group_keeps_position_order(self):
        """715315「泳装」18 条必须按 0..17 的顺序出现，不能 0,1,10…17,2…9。"""
        path = SNAPSHOT / "raw" / "detail" / "715315.json"
        if not path.exists():
            self.skipTest("715315 不在快照内")
        art = what_parse.parse_raw_dir_entry(json.loads(path.read_text(encoding="utf-8")))
        tmp = tempfile.TemporaryDirectory()
        try:
            db_path = Path(tmp.name) / "order.sqlite3"
            what_db.build_from_articles(db_path, [art])
            conn = what_db.open_db(str(db_path), readonly=True)
            try:
                result = what_query.run_query(
                    conn,
                    {
                        "mode": "media",
                        "subject": {"name": art.entity_name},
                        "groups": ["泳装"],
                    },
                )
            finally:
                conn.close()
        finally:
            tmp.cleanup()
        self.assertEqual(len(result.candidates), 18)
        indexes = [int(c.source_path.rsplit("/", 1)[1]) for c in result.candidates]
        self.assertEqual(indexes, list(range(18)))
        # 候选带 media_kind，聚合/发送层能判“是不是图片”
        self.assertEqual({c.media_kind for c in result.candidates}, {"image"})


@unittest.skipUnless(SNAPSHOT.exists(), "研究快照不存在，跳过真实语料抽样")
class RealCorpusTests(unittest.TestCase):
    """真实语料的抽样断言（不改库、不联网）。"""

    @classmethod
    def setUpClass(cls):
        cls.articles = {}
        for cid in (715315, 708439, 728502, 717070, 705924, 704594):
            path = SNAPSHOT / "raw" / "detail" / f"{cid}.json"
            if not path.exists():
                continue
            cls.articles[cid] = what_parse.parse_raw_dir_entry(
                json.loads(path.read_text(encoding="utf-8"))
            )

    def test_youye_level90_attack(self):
        art = self.articles.get(715315)
        if art is None:
            self.skipTest("715315 不在快照内")
        facts = [f for f in art.facts if f.field_key == "stat.attack" and f.qualifier == "level:90"]
        self.assertEqual([f.value_text for f in facts], ["7484"])
        self.assertIn(90, art.levels)

    def test_paomo_main_and_sub(self):
        art = self.articles.get(708439)
        if art is None:
            self.skipTest("708439 不在快照内")
        main = [f for f in art.facts if f.field_key == "sigil.main_effect"][0]
        sub = [f for f in art.facts if f.field_key == "sigil.sub_effect"][0]
        self.assertIn("水系伤害提升6%", main.value_text)
        self.assertIn("水之音3个", sub.value_text)
        self.assertNotEqual(main.source_path, sub.source_path)

    def test_728502_nav_images(self):
        art = self.articles.get(728502)
        if art is None:
            self.skipTest("728502 不在快照内")
        nav = [m for m in art.media if m.role == what_parse.ROLE_NAV]
        self.assertEqual(len(nav), 6)
        for media in nav:
            self.assertIn("link", media.role_evidence)
        # 页首署名横幅不当正文图
        opening = [m for m in art.media if "文章开头" in m.role_evidence]
        self.assertTrue(opening)
        for media in opening:
            self.assertEqual(media.role, what_parse.ROLE_UNKNOWN)
            self.assertEqual(media.role_status, what_parse.NEEDS_REVIEW)

    def test_717070_dual_side_and_empty_title(self):
        art = self.articles.get(717070)
        if art is None:
            self.skipTest("717070 不在快照内")
        design = [m for m in art.media if m.side in ("pc", "mobile")]
        self.assertEqual({m.side for m in design}, {"pc", "mobile"})
        self.assertEqual(len({m.url for m in design}), 2, "PC 与移动是两张不同文件")
        for media in design:
            self.assertIn("/children/", media.source_path, "指针必须含 children 层才能回原文")

    def test_705924_weakness_cell_is_image_only(self):
        art = self.articles.get(705924)
        if art is None:
            self.skipTest("705924 不在快照内")
        weak = [m for m in art.media if m.role_evidence.startswith("表格单元格内纯图")]
        self.assertTrue(weak)
        for media in weak:
            self.assertEqual(media.role_status, what_parse.NEEDS_REVIEW)
        # 不能从图里造出弱点文字
        self.assertFalse([f for f in art.facts if f.field_key == "monster.weakness"])

    def test_704594_term_direction(self):
        art = self.articles.get(704594)
        if art is None:
            self.skipTest("704594 不在快照内")
        terms = [t for t in art.terms if t.display_term == "所属なし"]
        self.assertTrue(terms)
        self.assertEqual(terms[0].meaning_text, "直接翻译为【无所属】")

    def test_715315_voice_not_double_counted(self):
        """语音条目 desc 里嵌了整块 audio-info：媒体位置要收，事实不能翻倍。"""
        art = self.articles.get(715315)
        if art is None:
            self.skipTest("715315 不在快照内")
        voice = [f for f in art.facts if f.field_key == "voice.line"]
        self.assertEqual(len(voice), 188, "188 条语音 = 中配/日配 × 59/30/5")
        self.assertEqual(len({f.source_path for f in voice}), 188)
        audio_media = [m for m in art.media if m.kind == what_parse.KIND_AUDIO]
        self.assertEqual(len(audio_media), 188)
        tab_refs = [m for m in art.media if "tabList" in m.source_path]
        self.assertEqual(len(tab_refs), 67, "页签立绘引用 67 条")


class GoldCorpusTests(unittest.TestCase):
    """真实 722 建库后的黄金集 / 等级 / 分区 / scope 回归（临时目录，只读快照）。"""

    @classmethod
    def setUpClass(cls):
        gold_path = ROOT / ".zcode" / "what-research" / "20261125-offline-eval" / "gold.json"
        if not (SNAPSHOT / "manifest.json").exists() or not gold_path.exists():
            raise unittest.SkipTest("研究快照或黄金集不存在，跳过离线黄金集回归")
        cls.tmp = tempfile.TemporaryDirectory()
        articles, entries, report = _get_snapshot_parsed()
        assert report["parsed"] == 722 and not report["blocking"], report
        cls.db = Path(cls.tmp.name) / "corpus.sqlite3"
        cls.stats = what_db.build_from_articles(
            cls.db, copy.deepcopy(articles), entries=copy.deepcopy(entries)
        )
        cls.conn = what_db.open_db(str(cls.db), readonly=True)
        cases = json.loads(gold_path.read_text(encoding="utf-8"))["cases"]
        cls.gold = {c["id"]: c for c in cases}

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()
        cls.tmp.cleanup()

    def q(self, intent):
        return what_query.run_query(self.conn, intent)

    # ---- G07：同条条件（不跨条词袋）

    def test_g07_conditions_single_candidate(self):
        case = self.gold["G07-shield-water-same-entry"]
        # C1 将带激活条件的协奏从主位拆入 sigil.secondary_effect（Lv1–5），旧 1.5.3 主位夹具不应混入协奏
        legacy_r = self.q(case["intent"])
        self.assertEqual(legacy_r.candidates, [])
        intent_c1 = {
            "mode": "field",
            "subject": dict(case["intent"]["subject"]),
            "shape": "single",
            "fields": ["sigil.secondary_effect"],
            "conditions": {
                "attribute": case["intent"]["conditions"]["attribute"],
                "trigger": case["intent"]["conditions"]["trigger"],
            },
        }
        r = self.q(intent_c1)
        self.assertEqual(sorted({c.content_id for c in r.candidates}), [709299])
        self.assertEqual(len(r.candidates), 5)
        self.assertTrue(
            all(c.source_path.startswith("/3/data/0/data/skillList/1/moreInfo/data/") for c in r.candidates)
        )
        self.assertTrue(
            all("水系主控角色获得护盾时，己方水系伤害提升" in c.value for c in r.candidates)
        )
        same_entry = [x for x in r.rejected if x.get("reason") == "condition_not_in_same_entry"]
        self.assertGreaterEqual(len(same_entry), 25, "另 5 条异构属性各 5 档必须因“不同条”被剔除")
        for x in r.rejected:
            self.assertEqual(x["reason"], "condition_not_in_same_entry")

    # ---- G08：24 篇同文本辅位，逐条核对内容，不只核对数量

    def test_g08_each_article_has_same_sub_effect(self):
        case = self.gold["G08-duplicate-effect-all-candidates"]
        text = case["expected"]["text"]
        r = self.q({"mode": "article", "query": text, "limit": 400})
        got = sorted({c.content_id for c in r.candidates})
        self.assertEqual(got, sorted(case["expected_ids"]))
        self.assertEqual(r.stats["truncated"], 0)
        for cid in case["expected_ids"]:
            rows = self.conn.execute(
                "SELECT value_text FROM fact WHERE content_id=? AND field_key='sigil.sub_effect'",
                (cid,),
            ).fetchall()
            self.assertTrue(
                any(text in row["value_text"] for row in rows),
                f"{cid} 的辅位效果里没有目标文本",
            )

    # ---- 等级有效但该等级没有这项指标（708439 level:1 只有攻击/生命）

    def test_level_valid_but_field_absent_at_level(self):
        r = self.q(
            {
                "mode": "field",
                "subject": {"name": "泡沫", "kind": "sigil"},
                "fields": ["stat.element_damage.water"],
                "levels": [1],
            }
        )
        self.assertEqual(r.status, "not_found")
        self.assertEqual(r.candidates, [])
        self.assertIn("有效", r.message)
        self.assertIn("没有", r.message)
        self.assertNotIn("该等级不在本页等级表内", r.message)
        reasons = {x["reason"] for x in r.rejected}
        self.assertEqual(reasons, {"field_absent_at_level"})

    def test_invalid_level_still_reports_level_not_in_page(self):
        r = self.q(
            {
                "mode": "field",
                "subject": {"name": "泡沫", "kind": "sigil"},
                "fields": ["stat.attack"],
                "levels": [95],
            }
        )
        self.assertEqual(r.status, "not_found")
        self.assertEqual({x["reason"] for x in r.rejected}, {"level_not_in_page"})
        self.assertIn("该等级不在本页等级表内", r.message)

    def test_mixed_fields_keep_found_values(self):
        r = self.q(
            {
                "mode": "field",
                "subject": {"name": "泡沫", "kind": "sigil"},
                "fields": ["stat.element_damage.water", "sigil.main_effect"],
                "levels": [1],
            }
        )
        self.assertEqual(r.status, "ok")
        self.assertEqual([c.field_key for c in r.candidates], ["sigil.main_effect"])
        self.assertIn("没有", r.message)
        self.assertIn("其余字段已给出", r.message)

    # ---- 分区：真实顶层，不拿提示/标题当分类

    def test_categories_and_tree_evidence(self):
        expected = {
            705924: "怪物",
            699467: "NPC",
            715315: "旅人图鉴",
            708439: "秘纹",
            712509: "攻略区",
            704456: "剧情区",
            700979: "二创区",
            698918: "游戏鉴赏",
            701507: None,
        }
        for cid, want in expected.items():
            row = self.conn.execute(
                "SELECT category,tree_path FROM article WHERE content_id=?", (cid,)
            ).fetchone()
            self.assertEqual(row["category"], want, f"{cid} category")
        # 提示文字只出现在 tree_path 证据里，不能当 category
        row = self.conn.execute(
            "SELECT category,tree_path FROM article WHERE content_id=705924"
        ).fetchone()
        self.assertIn("建议使用PC端或手机横屏查看", row["tree_path"])
        self.assertEqual(row["category"], "怪物")

    def test_category_distribution_matches_verified_tree(self):
        got = {
            row["category"]: row["n"]
            for row in self.conn.execute(
                "SELECT category, COUNT(*) AS n FROM article GROUP BY category"
            )
        }
        expected = {
            None: 95,
            "游戏鉴赏": 86,
            "旅人图鉴": 42,
            "NPC": 126,
            "二创区": 2,
            "剧情区": 8,
            "怪物": 250,
            "秘纹": 106,
            "攻略区": 7,
        }
        self.assertEqual(got, expected)

    # ---- scope：wiki / article 分开，不虚构 announcement，索引覆盖不缩

    def test_scope_enum_and_chunk_coverage(self):
        scopes = {
            row["scope"]: row["n"]
            for row in self.conn.execute(
                "SELECT scope, COUNT(DISTINCT content_id) AS n FROM chunk GROUP BY scope"
            )
        }
        self.assertEqual(set(scopes), {"wiki", "article"}, "DDL 只有 wiki/article，不虚构公告")
        # 645 篇 ok 有正文；77 篇 media_only 本来就没有文字块，不算“索引缩水”
        self.assertEqual(sum(scopes.values()), 645)
        for cid, want in ((705924, "wiki"), (712509, "article"), (704648, "wiki"), (701507, "wiki")):
            row = self.conn.execute(
                "SELECT scope FROM chunk WHERE content_id=? LIMIT 1", (cid,)
            ).fetchone()
            self.assertIsNotNone(row, f"{cid} 应有 chunk")
            self.assertEqual(row["scope"], want, f"{cid} scope")
        chunks = self.conn.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]
        self.assertEqual(chunks, self.stats.chunks, "建库统计与实际 chunk 数必须一致（覆盖不缩）")
        self.assertGreater(chunks, 0)


class BuildCliTests(unittest.TestCase):
    """CLI：staging → 发布、拒绝覆盖、缺清单非零退出。"""

    def test_build_publishes_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "snap"
            (snapshot / "raw" / "detail").mkdir(parents=True)
            (snapshot / "raw" / "list").mkdir(parents=True)
            (snapshot / "manifest.json").write_text(
                json.dumps({"targets": [3001]}), encoding="utf-8"
            )
            payload = detail_payload(3001, [rich_paragraph({"text": "正文内容"})])
            (snapshot / "raw" / "detail" / "3001.json").write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            build_dir = Path(tmp) / "out"
            rc = what_offline.main(
                ["--snapshot", str(snapshot), "--build-dir", str(build_dir), "build"]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((build_dir / "what.sqlite3").exists())

            before = (build_dir / "what.sqlite3").read_bytes()
            rc2 = what_offline.main(
                ["--snapshot", str(snapshot), "--build-dir", str(build_dir), "build"]
            )
            self.assertEqual(rc2, 2, "已存在正式库时必须拒绝，且不给覆盖开关")
            # 拒绝时旧库必须原样保留，不能被「先删后建」抹掉
            self.assertEqual((build_dir / "what.sqlite3").read_bytes(), before)

    def test_duplicate_targets_block_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "snap"
            (snapshot / "raw" / "detail").mkdir(parents=True)
            (snapshot / "raw" / "list").mkdir(parents=True)
            (snapshot / "manifest.json").write_text(
                json.dumps({"targets": [5001, 5001]}), encoding="utf-8"
            )
            payload = detail_payload(5001, [rich_paragraph({"text": "内容"})])
            (snapshot / "raw" / "detail" / "5001.json").write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            build_dir = Path(tmp) / "out"
            rc = what_offline.main(
                ["--snapshot", str(snapshot), "--build-dir", str(build_dir), "build"]
            )
            self.assertEqual(rc, 3, "重复目标必须显式失败，不能用去重后的部分结果冒充完整")
            self.assertFalse((build_dir / "what.sqlite3").exists())
            report = json.loads((build_dir / "build-report.json").read_text(encoding="utf-8"))
            codes = [e["code"] for e in report["snapshot_report"]["manifest_errors"]]
            self.assertIn("duplicate_target_ids", codes)

    def test_previous_staging_is_not_deleted(self):
        """旧 staging（别的运行留下的）不能被本次构建删掉。"""
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "snap"
            (snapshot / "raw" / "detail").mkdir(parents=True)
            (snapshot / "raw" / "list").mkdir(parents=True)
            (snapshot / "manifest.json").write_text(
                json.dumps({"targets": [6001]}), encoding="utf-8"
            )
            (snapshot / "raw" / "detail" / "6001.json").write_text(
                json.dumps(detail_payload(6001, [rich_paragraph({"text": "内容"})]), ensure_ascii=False),
                encoding="utf-8",
            )
            build_dir = Path(tmp) / "out"
            old_staging = build_dir / "staging"
            old_staging.mkdir(parents=True)
            sentinel = old_staging / "build.sqlite3"
            sentinel.write_bytes(b"old staging")
            rc = what_offline.main(
                ["--snapshot", str(snapshot), "--build-dir", str(build_dir), "build"]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(sentinel.exists(), "旧 staging 应原样保留")
            self.assertEqual(sentinel.read_bytes(), b"old staging")
            self.assertTrue((build_dir / "what.sqlite3").exists())

    def test_publish_failure_keeps_staging(self):
        """切换正式库失败时，不能留下半截正式库，staging 也不能被清掉。"""
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "snap"
            (snapshot / "raw" / "detail").mkdir(parents=True)
            (snapshot / "raw" / "list").mkdir(parents=True)
            (snapshot / "manifest.json").write_text(
                json.dumps({"targets": [7001]}), encoding="utf-8"
            )
            (snapshot / "raw" / "detail" / "7001.json").write_text(
                json.dumps(detail_payload(7001, [rich_paragraph({"text": "内容"})]), ensure_ascii=False),
                encoding="utf-8",
            )
            build_dir = Path(tmp) / "out"
            with mock.patch.object(what_offline.os, "link", side_effect=OSError("disk full")):
                rc = what_offline.main(
                    ["--snapshot", str(snapshot), "--build-dir", str(build_dir), "build"]
                )
            self.assertEqual(rc, 4)
            self.assertFalse((build_dir / "what.sqlite3").exists())
            kept = list(build_dir.glob("staging-*/build.sqlite3"))
            self.assertEqual(len(kept), 1, "staging 结果应保留供复查")

    def test_late_library_is_not_overwritten(self):
        """TOCTOU：staging 建好后、发布前别的人创建了正式库 → 不覆盖，非零退出，staging 保留。"""
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "snap"
            (snapshot / "raw" / "detail").mkdir(parents=True)
            (snapshot / "raw" / "list").mkdir(parents=True)
            (snapshot / "manifest.json").write_text(
                json.dumps({"targets": [8001]}), encoding="utf-8"
            )
            (snapshot / "raw" / "detail" / "8001.json").write_text(
                json.dumps(detail_payload(8001, [rich_paragraph({"text": "内容"})]), ensure_ascii=False),
                encoding="utf-8",
            )
            build_dir = Path(tmp) / "out"
            build_dir.mkdir(parents=True)
            final_path = build_dir / "what.sqlite3"
            sentinel = b"late library bytes"
            real_build = what_offline.what_db.build_from_articles

            def late_hook(*args, **kwargs):
                stats = real_build(*args, **kwargs)
                final_path.write_bytes(sentinel)  # 晚到的同名库，落在发布之前
                return stats

            with mock.patch.object(what_offline.what_db, "build_from_articles", side_effect=late_hook):
                rc = what_offline.main(
                    ["--snapshot", str(snapshot), "--build-dir", str(build_dir), "build"]
                )
            self.assertNotEqual(rc, 0, "晚到库存在时发布必须失败，不能 rc=0")
            self.assertEqual(final_path.read_bytes(), sentinel, "晚到库字节必须原样保留")
            self.assertEqual(
                len(list(build_dir.glob("staging-*/build.sqlite3"))), 1, "本次结果保留在独立 staging"
            )

    def test_missing_detail_file_blocks_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "snap"
            (snapshot / "raw" / "detail").mkdir(parents=True)
            (snapshot / "raw" / "list").mkdir(parents=True)
            (snapshot / "manifest.json").write_text(
                json.dumps({"targets": [4001]}), encoding="utf-8"
            )
            build_dir = Path(tmp) / "out"
            rc = what_offline.main(
                ["--snapshot", str(snapshot), "--build-dir", str(build_dir), "build"]
            )
            self.assertEqual(rc, 3)
            self.assertFalse((build_dir / "what.sqlite3").exists())

    def test_id_mismatch_blocks_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "snap"
            (snapshot / "raw" / "detail").mkdir(parents=True)
            (snapshot / "raw" / "list").mkdir(parents=True)
            (snapshot / "manifest.json").write_text(
                json.dumps({"targets": [4002]}), encoding="utf-8"
            )
            payload = detail_payload(9999, [rich_paragraph({"text": "内容"})])
            (snapshot / "raw" / "detail" / "4002.json").write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            build_dir = Path(tmp) / "out"
            rc = what_offline.main(
                ["--snapshot", str(snapshot), "--build-dir", str(build_dir), "build"]
            )
            self.assertEqual(rc, 3)
            self.assertFalse((build_dir / "what.sqlite3").exists())


class RealSnapshotRagTests(unittest.TestCase):
    """基于 20261125-full 真实 722 篇快照，覆盖 TQ1–TQ12 及关键回归反例。"""

    @classmethod
    def setUpClass(cls) -> None:
        if not (SNAPSHOT / "manifest.json").exists():
            raise unittest.SkipTest(f"真实快照不存在：{SNAPSHOT}")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmp.name) / "what_v2.sqlite3"
        articles, entries, report = _get_snapshot_parsed()
        assert not report["blocking"], report
        cdks = [
            {"server_id": "132", "server_name": "国服", "code": "LEAFIA", "reward_text": "星之砂*100", "end_at": 1796313600, "is_permanent": False, "last_verified": "2026-11-25T21:40:00+08:00"},
            {"server_id": "132", "server_name": "国服", "code": "EXPIRED999", "reward_text": "已过期测试", "end_at": 1700000000, "is_permanent": False, "last_verified": "2026-11-25T21:40:00+08:00"},
            {"server_id": "132", "server_name": "国服", "code": "1stanniv", "reward_text": "星之砂*100", "end_at": 0, "is_permanent": True, "last_verified": "2026-11-25T21:40:00+08:00"},
            {"server_id": "133", "server_name": "国际服", "code": "GLOBALONLY", "reward_text": "星之砂*200", "end_at": 0, "is_permanent": True, "last_verified": "2026-11-25T21:40:00+08:00"},
        ]
        what_db.build_from_articles(
            cls.db_path,
            copy.deepcopy(articles),
            entries=copy.deepcopy(entries),
            cdks=cdks,
            meta={"schema": "what-2", "built_at": "2026-11-25T21:40:00+08:00"},
            last_checked_at="2026-11-25T21:40:00+08:00",
        )
        cls.conn = what_db.open_db(str(cls.db_path), readonly=True)
        cls.now = datetime(2026, 11, 25, 13, 0, 0, tzinfo=timezone.utc)
        cls.src_ver = {
            "wiki": "2026-11-25T21:40:00+08:00",
            "cdk": "2026-11-25T21:40:00+08:00",
            "pool": "2026-11-25T21:40:00+08:00",
        }

    @classmethod
    def tearDownClass(cls) -> None:
        cls.conn.close()
        what_rag.clear_runtime_caches()
        cls.tmp.cleanup()

    def ask(self, q: str, **kwargs) -> what_rag.QueryReport:
        return what_rag.query_text(
            self.conn,
            q,
            now=kwargs.pop("now", self.now),
            source_verified=self.src_ver,
            last_verified="2026-11-25T21:40:00+08:00",
            **kwargs,
        )

    def test_tq1_sigil_effects_and_monster_weakness(self) -> None:
        # 秘纹 晴之花 展开 C1/C2 主位（Lv.1）、协奏（Lv.1 + 门槛概览）与辅位（Lv.0）效果
        r = self.ask("晴之花特效是啥")
        self.assertEqual(r.status, "ok")
        self.assertIn("Lv.1 主位效果《晴之花》", r.content)
        self.assertIn("Lv.1 协奏效果《笑颜与泪光》", r.content)
        self.assertIn("Lv.1 协奏效果《细雨如丝》", r.content)
        self.assertIn("Lv.0 辅位效果《绝招之音》", r.content)
        self.assertIn("Lv.0 辅位效果《水之音》", r.content)
        self.assertIn("714365.html", r.content)
        self.assertIn("绝招之音≥Lv.10、水之音≥Lv.10", r.content)

        # 优叶的专武与秘纹特效（含技能名、协奏分轴与激活条件、无「不是秘纹」矛盾警告）
        r_pair = self.ask("优叶的专武和秘纹特效是什么")
        self.assertEqual(r_pair.status, "ok")
        self.assertIn("《帐幕下的酣梦》", r_pair.content)
        self.assertIn("Lv.1 主位效果《帐幕下的酣梦》", r_pair.content)
        self.assertIn("Lv.1 协奏效果《觅迹之击》", r_pair.content)
        self.assertIn("技巧之音≥Lv.10、地之音≥Lv.10", r_pair.content)
        self.assertIn("Lv.0 辅位效果《幸运之音》", r_pair.content)
        self.assertNotIn("不是秘纹", r_pair.content)

        r_sig = self.ask("优叶的秘纹特效是什么")
        self.assertEqual(r_sig.status, "ok")
        self.assertIn("《帐幕下的酣梦》", r_sig.content)
        self.assertNotIn("不是秘纹", r_sig.content)

        # 优叶一命与生日字段中文化 + 东八区截至时间（星魂/命座不重复输出也不全量泄露）
        for tq in ("优叶一命什么效果", "优叶命座效果", "优叶星魂效果", "优叶天赋效果"):
            r_tal = self.ask(tq)
            self.assertEqual(r_tal.status, "ok", tq)
            self.assertIn("第1天赋", r_tal.content, tq)
            self.assertNotIn("不是秘纹", r_tal.content, tq)
            self.assertNotIn("- 优叶 天赋：", r_tal.content, tq)

        r_tal2 = self.ask("优叶2星魂效果是什么")
        self.assertEqual(r_tal2.status, "ok")
        self.assertIn("第2天赋", r_tal2.content)
        self.assertNotIn("第1天赋", r_tal2.content)
        self.assertNotIn("第3天赋", r_tal2.content)
        self.assertNotIn("- 优叶 天赋：", r_tal2.content)

        # 未命中的结构化查询（越界命座 / 非秘纹实体问主位效果）：直接 not_found，不穿透 RAG
        r_t99 = self.ask("优叶第99命效果")
        self.assertEqual(r_t99.status, "not_found")
        self.assertIn("没有第99天赋", r_t99.content)
        self.assertIn("检索模式：structured", r_t99.content)
        self.assertNotIn("[E1]", r_t99.content)

        r_main = self.ask("优叶主位效果")
        self.assertEqual(r_main.status, "not_found")
        self.assertIn("没有秘纹主位效果", r_main.content)
        self.assertIn("检索模式：structured", r_main.content)
        self.assertNotIn("[E1]", r_main.content)

        r_bday = self.ask("优叶的生日是什么时候")
        self.assertEqual(r_bday.status, "ok")
        self.assertIn("优叶 生日：3月5日", r_bday.content)
        self.assertNotIn("birthday", r_bday.content)
        self.assertIn("检索模式：structured", r_bday.content)

        # 男魔王与不存在角色 CV：明确返回 not_found，不漏出整表 魔王(女) 与 OP/ED
        for cvq in ("男魔王的CV是谁", "完全不存在的角色小鼠鼠的CV是谁"):
            r_mcv = self.ask(cvq)
            self.assertEqual(r_mcv.status, "not_found", cvq)
            self.assertIn("727328.html", r_mcv.content, cvq)
            self.assertNotIn("飯田ヒカル", r_mcv.content, cvq)

        # 怪物 翠煌之刃 弱点栏为纯图，如实告知原页只有图示，不编造属性名
        rm = self.ask("翠煌之刃弱点是什么")
        self.assertEqual(rm.status, "not_found")
        self.assertIn("原页只有图示", rm.content)
        self.assertIn("711586.html", rm.content)

    def test_tq2_maowang_theater_collection_and_bilibili_video(self) -> None:
        comics_url = "https://www.gamekee.com/stellasora/second/211512"
        r = self.ask("魔王酱小剧场在哪看")
        self.assertEqual(r.status, "ok")
        self.assertEqual(r.urls, [comics_url])
        self.assertIn(comics_url, r.content)

        # 具体单篇页面直查（含带自然上下文的显式 URL）仍返回该条目与 B 站视频播放链接
        for ep_q in (
            "https://www.gamekee.com/stellasora/704646.html",
            "加载漫画是什么 https://www.gamekee.com/stellasora/704646.html",
            "小禾小剧场在哪里 https://www.gamekee.com/stellasora/704646.html",
        ):
            r_pre, need_vec = what_rag.needs_semantic_search(
                self.conn,
                ep_q,
                source_verified=self.src_ver,
                last_verified="2026-11-25T21:40:00+08:00",
            )
            self.assertFalse(need_vec, ep_q)
            assert r_pre is not None
            self.assertEqual(r_pre.status, "ok", ep_q)
            self.assertIn("704646.html", r_pre.content, ep_q)
            self.assertIn("https://www.bilibili.com/video/BV1wDRjBREib", r_pre.content, ep_q)
            self.assertNotIn(comics_url, r_pre.urls, ep_q)

            r_ep = self.ask(ep_q)
            self.assertEqual(r_ep.status, "ok", ep_q)
            self.assertIn("704646.html", r_ep.content, ep_q)
            self.assertIn("https://www.bilibili.com/video/BV1wDRjBREib", r_ep.content, ep_q)
            self.assertNotIn(comics_url, r_ep.urls, ep_q)

    def test_tq3_maowang_emoji_links_no_image_attachment(self) -> None:
        r = self.ask("我想看看魔王酱的可爱表情包")
        self.assertEqual(r.status, "ok")
        self.assertIn("719780.html", r.content)
        self.assertIn("https://www.bilibili.com/opus/", r.content)
        self.assertIn("魔魔王", r.content)

    def test_tq4_official_comics_lists_two_main_sections(self) -> None:
        comics_url = "https://www.gamekee.com/stellasora/second/211512"
        comic_queries = (
            "官方漫画",
            "哪能看星塔旅人漫画",
            "星塔旅人官方漫画",
            "加载漫画",
            "加载漫画是什么",
            "星塔巡游",
            "诺瓦涂鸦",
            "小禾小剧场",
            "琥珀小剧场",
            "魔王酱小剧场在哪看",
            "魔王小剧场",
            "夏日魔王小剧场",
            "游戏鉴赏",
            "诺瓦涂鸦！",
            "魔王酱小剧场！",
            "小禾小剧场！",
        )
        for q in comic_queries:
            r_pre, need_vec = what_rag.needs_semantic_search(
                self.conn,
                q,
                source_verified=self.src_ver,
                last_verified="2026-11-25T21:40:00+08:00",
            )
            self.assertFalse(need_vec, q)
            assert r_pre is not None
            self.assertEqual(r_pre.status, "ok", q)
            self.assertEqual(r_pre.urls, [comics_url], q)
            self.assertIn(comics_url, r_pre.content, q)
            r = self.ask(q)
            self.assertEqual(r.status, "ok", q)
            self.assertEqual(r.urls, [comics_url], q)
            self.assertIn(comics_url, r.content, q)

        # 反例：不得误触发 211512（密涅瓦少女漫画 / 秘纹涂鸦彩虹含「诺瓦」及空格混合上下文 / 怪物空间巡游行者 / 魔王酱表情包）
        for neg in (
            "我想看看魔王酱的可爱表情包",
            "密涅瓦喜欢少女漫画",
            "涂鸦彩虹特效",
            "诺瓦的涂鸦彩虹特效",
            "诺瓦涂鸦彩虹的特效",
            "诺瓦的涂鸦 彩虹特效",
            "空间巡游行者",
        ):
            rn = self.ask(neg)
            self.assertNotIn(comics_url, rn.content, neg)
            self.assertNotIn(comics_url, rn.urls, neg)
        for sigil_q in ("诺瓦的涂鸦彩虹特效", "诺瓦涂鸦彩虹的特效", "诺瓦的涂鸦 彩虹特效"):
            r_pre_s, need_vec_s = what_rag.needs_semantic_search(self.conn, sigil_q)
            self.assertFalse(need_vec_s, sigil_q)
            assert r_pre_s is not None
            self.assertEqual(r_pre_s.status, "ok", sigil_q)
            self.assertIn("712181.html", r_pre_s.content, sigil_q)
            self.assertNotIn(comics_url, r_pre_s.urls, sigil_q)
            self.assertNotIn(comics_url, r_pre_s.content, sigil_q)

            r_ask_s = self.ask(sigil_q)
            self.assertEqual(r_ask_s.status, "ok", sigil_q)
            self.assertIn("712181.html", r_ask_s.content, sigil_q)
            self.assertNotIn(comics_url, r_ask_s.urls, sigil_q)
            self.assertNotIn(comics_url, r_ask_s.content, sigil_q)

        # 纯感叹护栏不可因新增栏目词而退化为 211512
        for excl_q in (
            "这个小剧场太离谱了！",
            "星塔巡游真离谱！",
            "诺瓦涂鸦太离谱了！",
        ):
            r_pre_e, need_vec_e = what_rag.needs_semantic_search(self.conn, excl_q)
            self.assertFalse(need_vec_e, excl_q)
            assert r_pre_e is not None
            self.assertEqual(r_pre_e.status, "no_request", excl_q)
            self.assertNotIn(comics_url, r_pre_e.content, excl_q)
            re_res = self.ask(excl_q)
            self.assertEqual(re_res.status, "no_request", excl_q)
            self.assertNotIn(comics_url, re_res.content, excl_q)

        # 新建库的专题卡与六大栏目合集卡 source_url 统一指向 211512
        topic_row = self.conn.execute(
            "SELECT source_url FROM rag_doc WHERE doc_key='card:topic:official_comics'"
        ).fetchone()
        self.assertIsNotNone(topic_row)
        self.assertEqual(topic_row["source_url"], comics_url)
        for eid in (212819, 216894, 226619, 214973, 214966, 211618):
            col_row = self.conn.execute(
                "SELECT source_url FROM rag_doc WHERE doc_key=?",
                (f"card:collection:{eid}",),
            ).fetchone()
            self.assertIsNotNone(col_row, eid)
            self.assertEqual(col_row["source_url"], comics_url, eid)

    def test_tq5_cdks_default_cn_and_filter_expired(self) -> None:
        r = self.ask("星塔旅人有啥兑换码")
        self.assertEqual(r.status, "ok")
        self.assertIn("LEAFIA", r.content)
        self.assertIn("1stanniv", r.content)
        self.assertNotIn("EXPIRED999", r.content)
        self.assertNotIn("GLOBALONLY", r.content)
        self.assertIn("redemptionCode/132", r.content)

        rg = self.ask("国际服兑换码有哪些")
        self.assertIn("GLOBALONLY", rg.content)
        self.assertIn("redemptionCode/133", rg.content)

    def test_tq6_and_tq7_chisha_and_elena_sigil_pair_public(self) -> None:
        r6 = self.ask("尘沙的专武是什么")
        self.assertEqual(r6.status, "ok")
        self.assertIn("指引前路的启明星", r6.content)
        self.assertIn("712509.html", r6.content)

        r7 = self.ask("艾琳娜的专武是什么")
        self.assertEqual(r7.status, "ok")
        self.assertIn("指引前路的启明星", r7.content)
        self.assertIn("728992.html", r7.content)
        # 无剧透隔离：尘沙(源初) 与 艾琳娜 同卡合并且不因重复抓取产生重复天赋
        talents = self.conn.execute(
            "SELECT COUNT(*) FROM fact WHERE entity_id=(SELECT entity_id FROM entity WHERE content_id=728992) AND field_key='skill.talent'"
        ).fetchone()[0]
        self.assertEqual(talents, 5)

    def test_tq8_non_request_exclamation_returns_no_request(self) -> None:
        r = self.ask("翠煌之刃太难打了吧~")
        self.assertEqual(r.status, "no_request")

    def test_tq9_and_tq10_current_and_future_pools(self) -> None:
        r9 = self.ask("现在是什么卡池")
        self.assertEqual(r9.status, "ok")
        self.assertIn("风影", r9.content)
        self.assertIn("优叶", r9.content)
        self.assertIn("712509.html", r9.content)

        r10 = self.ask("下个卡池是谁")
        self.assertEqual(r10.status, "not_available")
        self.assertIn("未收录", r10.content)
        self.assertNotIn("风影", r10.content)
        self.assertNotIn("优叶", r10.content)

    def test_tq11_cat_eye_cv_from_table_727328(self) -> None:
        r = self.ask("猫眼声优是谁")
        self.assertEqual(r.status, "ok")
        self.assertIn("瑞比", r.content)
        self.assertIn("佐倉綾音", r.content)
        self.assertIn("727328.html", r.content)

    def test_tq12_chisha_fifth_talent_slot_exact(self) -> None:
        r = self.ask("尘沙五命什么效果")
        self.assertEqual(r.status, "ok")
        self.assertIn("未解的断章", r.content)
        self.assertIn("与你相逢在黎明", r.content)
        self.assertIn("第5天赋", r.content)

    def test_typo_pinyin_clarify_and_leaderboard_and_zero_word_guide(self) -> None:
        # 音近错别字：不瞎猜数值，明确返回候选澄清
        r_typo = self.ask("有夜90级攻击")
        self.assertEqual(r_typo.status, "clarify")
        self.assertIn("优叶", r_typo.content)
        self.assertNotIn("7484", r_typo.content)

        # 口头查榜引导：同时给出排行榜工具与指令两种入口
        r_lb = self.ask("联合讨伐多少分")
        self.assertEqual(r_lb.status, "ok")
        self.assertIn("/st_bb", r_lb.content)
        self.assertIn("可直接问我（排行榜查询）", r_lb.content)

        # 705622 word_count=0 的长攻略可被新手问题召回
        r_newbie = self.ask("新手怎么玩开荒攻略")
        self.assertEqual(r_newbie.status, "ok")
        self.assertIn("705622.html", r_newbie.content)

        # 默认魔王酱立绘指 715262
        r_art = self.ask("魔王立绘")
        self.assertEqual(r_art.status, "ok")
        self.assertIn("715262.html", r_art.content)
        self.assertIn("391", r_art.content)

        # 心钥平时隔离（含直接查 726575.html URL 而不含“心钥”二字），明确点名「心钥」时才开放
        r_hk_off = self.ask("新手推荐礼物")
        self.assertNotIn("726575.html", r_hk_off.content)
        r_hk_url = self.ask("https://www.gamekee.com/stellasora/726575.html")
        self.assertEqual(r_hk_url.status, "not_found")
        self.assertNotIn("心钥文本", r_hk_url.content)
        r_hk_on = self.ask("心钥文本有哪些")
        self.assertIn("726575.html", r_hk_on.content)

        # 裸问“队伍码”与“下次卡池是谁”均在硬护栏层拦截，不回落当前卡池、也不清空拒发提示
        r_tc = self.ask("队伍码")
        self.assertEqual(r_tc.status, "not_available")
        self.assertIn("stellasora_how", r_tc.content)
        r_next_pool = self.ask("下次卡池是谁")
        self.assertEqual(r_next_pool.status, "not_available")
        self.assertNotIn("风影", r_next_pool.content)
        self.assertNotIn("优叶", r_next_pool.content)

        # 反例：目前下期卡池是谁 / 风影几时会复刻 / 现在查得到上期卡池是谁吗 等各类口语前缀时态互斥
        for fq in (
            "现在知道下期卡池是谁吗",
            "目前知道下期卡池是谁吗",
            "目前下期卡池是谁",
            "风影什么时候复刻",
            "风影啥时候能复刻",
            "风影几时会复刻",
        ):
            rf = self.ask(fq)
            self.assertEqual(rf.status, "not_available", fq)
            self.assertNotIn("帐幕下的酣梦", rf.content, fq)
            self.assertNotIn("国服当前卡池", rf.content, fq)
        for pq in ("上期卡池是谁", "现在能告诉我上期卡池是谁吗", "现在查得到上期卡池是谁吗"):
            rp = self.ask(pq)
            self.assertEqual(rp.status, "ok", pq)
            self.assertIn("历史卡池", rp.content, pq)
            self.assertNotIn("风影", rp.content, pq)
            self.assertNotIn("优叶", rp.content, pq)

        # URL 清洗反例：放行普通多段英文长路径，拦截 query/path 内含真实 36 位码（含裸 + 与 %2B/%2F 编码）
        self.assertFalse(what_rag._url_contains_team_code("https://www.example.com/abcdefghijklmnopqrstuvwx/1234567891234567890"))
        self.assertTrue(what_rag._url_contains_team_code("https://example.com/path?code=" + "A" * 34 + "%2B%2F"))
        self.assertTrue(what_rag._url_contains_team_code("https://example.com/path?code=" + "A" * 34 + "+/"))


class PoolDateAndBiliParserTests(unittest.TestCase):
    def test_pool_date_validation(self) -> None:
        self.assertEqual(what_parse.parse_pool_period("26.11.17-26.12.01"), ("2026-11-17", "2026-12-01"))
        self.assertEqual(what_parse.parse_pool_period("25.12.30-26.1.20"), ("2025-12-30", "2026-01-20"))
        self.assertEqual(what_parse.parse_pool_period("12.30-1.20", default_year=2025), ("2025-12-30", "2026-01-20"))
        self.assertEqual(what_parse.parse_pool_period("26.02.30-26.03.05"), (None, None))
        self.assertEqual(what_parse.parse_pool_period("26.12.01-26.11.17"), (None, None))

    def test_bilibili_iframe_whitelist(self) -> None:
        self.assertEqual(
            what_parse.normalize_bilibili_embed_url("//player.bilibili.com/player.html?bvid=BV1wDRjBREib&p=1"),
            "https://www.bilibili.com/video/BV1wDRjBREib",
        )
        self.assertEqual(
            what_parse.normalize_bilibili_embed_url("https://player.bilibili.com/player.html?bvid=BV1wDRjBREib&p=2"),
            "https://www.bilibili.com/video/BV1wDRjBREib?p=2",
        )
        self.assertIsNone(what_parse.normalize_bilibili_embed_url("https://evil.example/player.html?bvid=BV1wDRjBREib"))
        self.assertIsNone(what_parse.normalize_bilibili_embed_url("javascript:alert(1)"))


class EmbedAndFaissTests(unittest.TestCase):
    """Stage 3：5 元指纹缓存、同维异模型拒收、零向量拒收与 hybrid→lexical_only 显式降级。"""

    def _run(self, coro):
        return asyncio.run(coro)

    def test_build_reuse_model_drift_and_zero_norm_guards(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        try:
            root = Path(tmp.name) / "what"
            staging = root / "staging"
            items = [
                (1, what_cards.chunk_hash_of("文本A"), "文本A"),
                (2, what_cards.chunk_hash_of("文本B"), "文本B"),
            ]

            def fake_vec(idx: int, val: float = 1.0):
                v = [0.0] * 4
                v[idx % 4] = val
                return v

            async def embed_m1(*, text=None, texts=None, task_name="embedding", max_concurrent=None):
                if text is not None:
                    return {"success": True, "embedding": fake_vec(0, 3.0), "model_name": "qwen3.7-text-embedding-flash"}
                return {
                    "success": True,
                    "results": [
                        {"embedding": fake_vec(i + 1, 2.0), "model_name": "qwen3.7-text-embedding-flash"}
                        for i, _ in enumerate(texts)
                    ],
                }

            # 1) 首次构建 hybrid 成功（非零且已归一化）
            out1 = self._run(
                what_embed.build_faiss_for_staging(
                    root=root, staging_dir=staging, rag_items=items, embed_fn=embed_m1
                )
            )
            self.assertEqual(out1.mode, "hybrid")
            self.assertIsNone(out1.degraded_reason)
            self.assertIsNotNone(out1.faiss_staging_path)
            self.assertTrue(out1.faiss_staging_path.is_file())
            self.assertEqual((out1.reused, out1.computed), (0, 2))

            # 2) 第二次同模型同 hash 零成本复用
            called = {"batch": 0}

            async def embed_m1_reuse(*, text=None, texts=None, task_name="embedding", max_concurrent=None):
                if text is not None:
                    return {"success": True, "embedding": fake_vec(0, 3.0), "model_name": "qwen3.7-text-embedding-flash"}
                called["batch"] += 1
                return {"success": True, "results": []}

            out2 = self._run(
                what_embed.build_faiss_for_staging(
                    root=root, staging_dir=staging, rag_items=items, embed_fn=embed_m1_reuse
                )
            )
            self.assertEqual(out2.mode, "hybrid")
            self.assertEqual((out2.reused, out2.computed, called["batch"]), (2, 0, 0))

            # 3) 查询侧「同维异模型」防线：4 维但模型名变成 other-emb-4d → 拒绝返回 hybrid，显式降级 lexical_only
            async def embed_other_model(*, text=None, texts=None, task_name="embedding", max_concurrent=None):
                return {"success": True, "embedding": fake_vec(1, 5.0), "model_name": "other-emb-4d"}

            hits, qmode, qreason = self._run(
                what_embed.search_faiss_for_query(
                    query="找文本B",
                    faiss_path=out1.faiss_staging_path,
                    fingerprint_raw=out1.fingerprint.as_dict(),
                    embed_fn=embed_other_model,
                )
            )
            self.assertEqual(hits, [])
            self.assertEqual(qmode, "lexical_only")
            self.assertIn("query_model_mismatch", qreason or "")

            # 4) 同模型查询正常召回 chunk_id=2（传入查询轴 1 的向量）
            async def embed_m1_q2(*, text=None, texts=None, task_name="embedding", max_concurrent=None):
                return {"success": True, "embedding": fake_vec(1, 3.0), "model_name": "qwen3.7-text-embedding-flash"}

            hits_ok, ok_mode, ok_reason = self._run(
                what_embed.search_faiss_for_query(
                    query="找文本B",
                    faiss_path=out1.faiss_staging_path,
                    fingerprint_raw=out1.fingerprint.as_dict(),
                    embed_fn=embed_m1_q2,
                )
            )
            self.assertEqual(ok_mode, "hybrid")
            self.assertIsNone(ok_reason)
            self.assertEqual(hits_ok[0][0], 2)

            # 5) 零向量拒收：构建与查询均拒收全 0 向量并显式降级
            async def embed_zero(*, text=None, texts=None, task_name="embedding", max_concurrent=None):
                if text is not None:
                    return {"success": True, "embedding": [0.0, 0.0, 0.0, 0.0], "model_name": "qwen3.7-text-embedding-flash"}
                return {"success": True, "results": [{"embedding": [0.0, 0.0, 0.0, 0.0], "model_name": "qwen3.7-text-embedding-flash"}]}

            out_zero = self._run(
                what_embed.build_faiss_for_staging(
                    root=root, staging_dir=staging, rag_items=items, embed_fn=embed_zero
                )
            )
            self.assertEqual(out_zero.mode, "lexical_only")
            self.assertIn("zero_or_nonfinite_norm", out_zero.degraded_reason or "")

            # 6) batch 项缺少 model_name 时拒收，绝不挂探针模型名伪装写缓存
            async def embed_batch_missing_model(*, text=None, texts=None, task_name="embedding", max_concurrent=None):
                if text is not None:
                    return {"success": True, "embedding": fake_vec(0, 1.0), "model_name": "qwen3.7-text-embedding-flash"}
                return {"success": True, "results": [{"embedding": fake_vec(1, 1.0)}]}

            out_nomodel = self._run(
                what_embed.build_faiss_for_staging(
                    root=root,
                    staging_dir=staging,
                    rag_items=[
                        (10, what_cards.chunk_hash_of("新文本0"), "新文本0"),
                        (11, what_cards.chunk_hash_of("新文本1"), "新文本1"),
                    ],
                    embed_fn=embed_batch_missing_model,
                )
            )
            self.assertEqual(out_nomodel.mode, "lexical_only")
            self.assertIn("batch_missing_model_name", out_nomodel.degraded_reason or "")

            # 8) 完全无关查询 + 负相似度向量命中不得返回 ok（what_rag 必须拒收负/低相似度，回归 not_found）
            mem_db = sqlite3.connect(":memory:")
            mem_db.row_factory = sqlite3.Row
            what_db.create_schema(mem_db)
            mem_db.execute(
                "INSERT INTO rag_doc(doc_id,doc_key,doc_kind,title,source_url) VALUES(1,'k1','sigil_card','无关秘纹','https://www.gamekee.com/stellasora/1.html')"
            )
            mem_db.execute(
                "INSERT INTO rag_chunk(chunk_id,doc_id,content_id,source_paths_json,heading_path,body,seg_tokens,chunk_hash,embed_text) "
                "VALUES(1,1,1,'[\"/\"]','秘纹效果','这是一条测试秘纹说明','测试 秘纹 说明','h1','测试')"
            )
            r_unrel = what_rag.query_text(
                mem_db,
                "美国联邦储备利率是多少",
                dense_candidates=[(1, -0.91)],
                search_mode="hybrid",
            )
            self.assertEqual(r_unrel.status, "not_found")
            mem_db.close()

            # 7) 查询返回非法向量元素（如 ["bad", 0] 或溢出 [10**1000]）均不外抛，安全降级 lexical_only
            for bad_vec in (["bad", 0.0, 0.0, 0.0], [10**1000, 0.0, 0.0, 0.0]):
                async def embed_bad_types(*, text=None, texts=None, task_name="embedding", max_concurrent=None, _bv=bad_vec):
                    return {"success": True, "embedding": _bv, "model_name": "qwen3.7-text-embedding-flash"}

                hits_bad, bmode, breason = self._run(
                    what_embed.search_faiss_for_query(
                        query="异常类型向量",
                        faiss_path=out1.faiss_staging_path,
                        fingerprint_raw=out1.fingerprint.as_dict(),
                        embed_fn=embed_bad_types,
                    )
                )
                self.assertEqual(hits_bad, [])
                self.assertEqual(bmode, "lexical_only")
                self.assertIn("query_embed_invalid", breason or "")
        finally:
            tmp.cleanup()


class FuzzyCandidateStabilityTests(unittest.TestCase):
    """模糊候选只取决于「实体 + 别名集合」：交换别名插入顺序不得改变得分与排名。"""

    @staticmethod
    def _build_pool(rows):
        """rows: [(alias_norm, [(entity_id, name), ...]), ...] → 候选池（拼音按真实算法算）。"""
        from pypinyin import lazy_pinyin

        return tuple(
            (alias, "".join(lazy_pinyin(alias)), tuple(
                {"entity_id": eid, "kind": "traveler", "canonical_name": name,
                 "content_id": eid, "entry_id": None, "origin": "canonical", "scope": "global"}
                for eid, name in items
            ))
            for alias, items in rows
        )

    def test_same_entity_multiple_aliases_rank_is_order_independent(self):
        # 实体 1 同时挂高分别名「优叶色香」(95.0) 与低分别名「优夜香」(86.4)，
        # 实体 2 只有中分别名「优夜叶香」(87.1)。
        # 旧实现按「先遇到的别名」记分：低分先声明时实体 1 退到实体 2 之后；
        # 正确实现按实体聚合最高分，顺序无关。
        high = ("优叶色香", [(1, "优叶")])
        low = ("优夜香", [(1, "优叶")])
        other = ("优夜叶香", [(2, "优夜")])

        forward = what_rag._fuzzy_pinyin_candidates(
            "优夜色香", self._build_pool([high, low, other])
        )
        backward = what_rag._fuzzy_pinyin_candidates(
            "优夜色香", self._build_pool([low, high, other])
        )
        forward_ids = [c["entity_id"] for c in forward]
        backward_ids = [c["entity_id"] for c in backward]
        self.assertEqual(forward_ids, backward_ids)
        # 高分别名让实体 1 稳居第一（旧实现在 low 先声明时会退到第二）
        self.assertEqual(forward_ids[0], 1)

        # 实体只出现一次（聚合最高分，不因多别名重复占位）
        self.assertEqual(len(set(forward_ids)), len(forward_ids))
        self.assertEqual(sorted(forward_ids), [1, 2])

    def test_same_entity_score_takes_max_over_its_aliases(self):
        # 实体 1 的最高分来自「优叶色香」；若实现只取先遇到的那条，
        # 低分别名「优夜香」会让它掉到实体 2（「优夜叶香」）之后。
        orders = [
            [("优叶色香", [(1, "优叶")]), ("优夜香", [(1, "优叶")]), ("优夜叶香", [(2, "优夜")])],
            [("优夜香", [(1, "优叶")]), ("优叶色香", [(1, "优叶")]), ("优夜叶香", [(2, "优夜")])],
        ]
        for order in orders:
            pool = self._build_pool(order)
            cands = what_rag._fuzzy_pinyin_candidates("优夜色香", pool)
            self.assertEqual(cands[0]["entity_id"], 1, order)

    def test_query_text_fuzzy_path_is_stable(self):
        """端到端：真实库上同一错别字查询，别名插入顺序不同的两代结果一致。"""
        tmp = tempfile.TemporaryDirectory()
        try:
            def build(order):
                db_path = Path(tmp.name) / f"fuzzy-{''.join(str(x) for x in order)}.sqlite3"
                conn = sqlite3.connect(str(db_path))
                conn.row_factory = sqlite3.Row
                what_db.create_schema(conn)
                rows = [
                    (1, "traveler:1", "traveler", "优叶", 701001),
                    (2, "traveler:2", "traveler", "优夜", 701002),
                ]
                for eid, key, kind, name, cid in rows:
                    conn.execute(
                        "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,entry_id,source_path)"
                        " VALUES(?,?,?,?,?,NULL,'/')",
                        (eid, key, kind, name, cid),
                    )
                # 实体 1 有高分别名「优叶色香」与低分别名「优夜香」；实体 2 只有「优夜叶香」。
                # 旧实现按声明顺序记分，交换 0/1 会让澄清候选顺序翻转。
                aliases = [("优叶色香", 1), ("优夜香", 1), ("优夜叶香", 2)]
                for idx in order:
                    name, eid = aliases[idx]
                    conn.execute(
                        "INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope)"
                        " VALUES(?,?,?,'canonical','global')",
                        (name, name, eid),
                    )
                conn.execute("INSERT INTO jieba_vocab(term,freq) VALUES('优叶',5000)")
                conn.commit()
                conn.close()
                return what_db.open_db(str(db_path), readonly=True)

            what_rag.clear_runtime_caches()
            reports = []
            for order in ([0, 1, 2], [1, 0, 2]):
                conn = build(order)
                try:
                    reports.append(what_rag.query_text(conn, "优夜色香90级攻击", search_mode="lexical_only"))
                finally:
                    conn.close()
            # 错别字查询 → 澄清候选，且两代顺序/内容完全一致
            self.assertEqual(reports[0].status, "clarify", reports[0].content)
            self.assertEqual(reports[0].status, reports[1].status)
            self.assertEqual(reports[0].content, reports[1].content)
            # 高分别名所在的实体 1 必须排在实体 2 之前（旧实现在 low 先声明时会翻转）
            self.assertIn("优叶", reports[0].content)
            self.assertLess(reports[0].content.index("优叶"), reports[0].content.index("优夜"))
        finally:
            what_rag.clear_runtime_caches()
            tmp.cleanup()


class VectorDepsOptionalTests(unittest.TestCase):
    """NumPy / FAISS 为可选依赖：缺失时必须降级 lexical_only，绝不抛 ModuleNotFoundError。"""

    @staticmethod
    def _run(coro):
        return asyncio.run(coro)

    @staticmethod
    def _items():
        return [
            (1, what_cards.chunk_hash_of("文本A"), "文本A"),
            (2, what_cards.chunk_hash_of("文本B"), "文本B"),
        ]

    async def _embed(self, *, text=None, texts=None, task_name="embedding", max_concurrent=None):
        vec = [0.0] * 4
        vec[1] = 1.0
        if text is not None:
            return {"success": True, "embedding": vec, "model_name": "m1"}
        return {"success": True, "results": [{"embedding": vec, "model_name": "m1"} for _ in texts]}

    def test_build_and_search_degrade_when_numpy_missing(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            root = Path(tmp.name) / "what"
            staging = root / "staging"

            # 先在依赖齐全时建好索引与指纹，供查询侧复用
            good = self._run(
                what_embed.build_faiss_for_staging(
                    root=root, staging_dir=staging, rag_items=self._items(), embed_fn=self._embed
                )
            )
            self.assertEqual(good.mode, "hybrid", good.degraded_reason)
            faiss_path = good.faiss_staging_path
            fingerprint = good.fingerprint.as_dict()

            # 屏蔽 NumPy 后重新探测：sys.modules["numpy"] = None 让 import 立即失败
            with mock.patch.dict(sys.modules, {"numpy": None}):
                out = self._run(
                    what_embed.build_faiss_for_staging(
                        root=root, staging_dir=staging, rag_items=self._items(), embed_fn=self._embed
                    )
                )
                self.assertEqual(out.mode, "lexical_only")
                self.assertEqual(out.degraded_reason, "numpy_unavailable")
                self.assertIsNone(out.faiss_staging_path)

                hits, mode, reason = self._run(
                    what_embed.search_faiss_for_query(
                        query="找文本B",
                        faiss_path=faiss_path,
                        fingerprint_raw=fingerprint,
                        embed_fn=self._embed,
                    )
                )
                self.assertEqual(hits, [])
                self.assertEqual(mode, "lexical_only")
                self.assertEqual(reason, "numpy_unavailable")
        finally:
            tmp.cleanup()

    def test_probe_reports_each_missing_dependency(self):
        with mock.patch.dict(sys.modules, {"numpy": None}):
            np_mod, faiss_mod, reason = what_embed._probe_vector_deps()
            self.assertIsNone(np_mod)
            self.assertIsNone(faiss_mod)
            self.assertEqual(reason, "numpy_unavailable")

        with mock.patch.dict(sys.modules, {"faiss": None}):
            np_mod, faiss_mod, reason = what_embed._probe_vector_deps()
            self.assertIsNotNone(np_mod)
            self.assertIsNone(faiss_mod)
            self.assertEqual(reason, "faiss_unavailable")

        np_mod, faiss_mod, reason = what_embed._probe_vector_deps()
        self.assertIsNone(reason)
        self.assertIsNotNone(np_mod)
        self.assertIsNotNone(faiss_mod)


class StructuredFormattingAndGuardTests(unittest.TestCase):
    """不依赖外部快照：验证时区格式化、中文字段标签、秘纹分隔、防误报与缺失 CV 拦截。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "rag_unit.sqlite3"
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            what_db.create_schema(conn)
            conn.executemany(
                "INSERT INTO article(content_id,title,title_alt,availability,source_url,doc_role,entity_kind,entity_name,entity_name_src,raw_sha256) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                [
                    (715315, "优叶", None, "ok", "https://www.gamekee.com/stellasora/715315.html", "entity_doc", "traveler", "优叶", "title", "h1"),
                    (729250, "帐幕下的酣梦", None, "ok", "https://www.gamekee.com/stellasora/729250.html", "entity_doc", "sigil", "帐幕下的酣梦", "title", "h2"),
                    (715266, "魔王(男)", None, "ok", "https://www.gamekee.com/stellasora/715266.html", "entity_doc", "npc", "魔王(男)", "title", "h3"),
                    (727328, "各角色配音人员表", None, "ok", "https://www.gamekee.com/stellasora/727328.html", "table_doc", "article", "各角色配音人员表", "title", "h4"),
                ],
            )
            conn.executemany(
                "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,entry_id,source_path) "
                "VALUES(?,?,?,?,?,?,?)",
                [
                    (1, "traveler:715315", "traveler", "优叶", 715315, None, "/"),
                    (2, "sigil:729250", "sigil", "帐幕下的酣梦", 729250, None, "/"),
                    (3, "npc:715266", "npc", "魔王(男)", 715266, None, "/"),
                ],
            )
            conn.executemany(
                "INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES(?,?,?,?,?)",
                [
                    ("优叶", "优叶", 1, "canonical", "global"),
                    ("帐幕下的酣梦", "帐幕下的酣梦", 2, "canonical", "global"),
                    ("男魔王", "男魔王", 3, "role_default", "role_default"),
                    ("魔王(男)", "魔王(男)", 3, "canonical", "role_default"),
                ],
            )
            conn.executemany(
                "INSERT INTO fact(entity_id,content_id,field_key,qualifier,ordinal,source_path,value_text,extra_json) "
                "VALUES(?,?,?,?,?,?,?,?)",
                [
                    (1, 715315, "birthday", "", 1, "/0", "3月5日", '{"label":"生日"}'),
                    (1, 715315, "affiliation", "", 1, "/0", "地理协会", '{"label":"所属"}'),
                    (1, 715315, "skill.talent", "", 1, "/1", "任意角色触发地系印记后增伤5%。", '{"name":"天才测绘师"}'),
                    (2, 729250, "sigil.main_effect", "", 1, "/3/0", "印记伤害提升30%。", '{"name":"帐幕下的酣梦"}'),
                    (2, 729250, "sigil.main_effect", "", 2, "/3/1", "地系伤害提升4%。激活条件：技巧之音 ≥Lv.10地之音 ≥Lv.10", '{"name":"觅迹之击"}'),
                    (2, 729250, "sigil.sub_effect", "", 1, "/4/0", "获得幸运之音2个。", '{"name":"幸运之音"}'),
                ],
            )
            conn.execute(
                "INSERT INTO pool_pair(character_name,character_cid,sigil_name,sigil_cid,raw_period,start_date,end_date,is_rerun,source_cid,source_path) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("优叶", 715315, "帐幕下的酣梦", 729250, "26.11.13-26.12.04", "2026-11-13", "2026-12-04", 0, 712509, "/0"),
            )
            conn.execute(
                "INSERT INTO chunk(chunk_id,content_id,source_path,scope,heading,block_kind,body,seg) VALUES(1,729250,'/3/0','body','主位效果','skill-more-info','Lv1 30%','lv1 30')"
            )
            conn.execute("INSERT INTO jieba_vocab(term,freq) VALUES('优叶',5000)")
            conn.execute(
                "INSERT INTO rag_doc(doc_id,doc_key,doc_kind,entity_id,content_id,title,aliases_text,tree_path,summary,source_url) "
                "VALUES(1,'art:727328','table_doc',NULL,727328,'各角色配音人员表','','','魔王（女）日配：飯田ヒカル','https://www.gamekee.com/stellasora/727328.html')"
            )
            conn.execute(
                "INSERT INTO rag_chunk(chunk_id,doc_id,content_id,source_paths_json,heading_path,body,seg_tokens,chunk_hash,embed_text) "
                "VALUES(1,1,727328,'[\"/\"]','各角色配音人员表','魔王（女） 日配：飯田ヒカル','魔王 日配 飯田ヒカル','hcv','魔王')"
            )
            conn.execute(
                "INSERT INTO rag_fts(chunk_id,title_seg,aliases_seg,tree_seg,summary_seg,body_seg) "
                "VALUES(1,'配音','','','','魔王 日配 飯田ヒカル')"
            )
            conn.commit()
        finally:
            conn.close()
        what_rag.clear_runtime_caches()
        self.conn = what_db.open_db(str(self.db_path), readonly=True)

    def tearDown(self) -> None:
        self.conn.close()
        what_rag.clear_runtime_caches()
        self.tmp.cleanup()

    def test_profile_labels_utc_conversion_and_single_url_dedup(self) -> None:
        src = {"wiki": "2026-11-28T23:39:00.233762+00:00"}
        r = what_rag.query_text(self.conn, "优叶的生日是什么时候", source_verified=src)
        self.assertEqual(r.status, "ok")
        self.assertIn("检索模式：structured", r.content)
        self.assertIn("资料截至：2026-11-29 07:39", r.content)
        self.assertIn("- 优叶 生日：3月5日", r.content)
        self.assertNotIn("birthday", r.content)
        self.assertEqual(r.content.count("https://www.gamekee.com/stellasora/715315.html"), 1)

        r_aff = what_rag.query_text(self.conn, "优叶所属哪里", source_verified=src)
        self.assertIn("- 优叶 所属：地理协会", r_aff.content)
        self.assertNotIn("affiliation", r_aff.content)

    def test_sigil_pair_with_and_without_zhuanwu_no_false_warning(self) -> None:
        for q in ("优叶的专武和秘纹特效是什么", "优叶的秘纹特效是什么"):
            r, need_vec = what_rag.needs_semantic_search(self.conn, q)
            self.assertFalse(need_vec, q)
            assert r is not None
            self.assertEqual(r.status, "ok", q)
            self.assertIn("主位效果1《帐幕下的酣梦》", r.content, q)
            self.assertIn("主位效果2《觅迹之击》", r.content, q)
            self.assertIn("激活条件：技巧之音 ≥Lv.10、地之音 ≥Lv.10", r.content, q)
            self.assertIn("辅位效果1《幸运之音》", r.content, q)
            self.assertIn("默认初始等级数值", r.content, q)
            self.assertNotIn("不是秘纹", r.content, q)
            self.assertNotIn("traveler", r.content, q)

        for tq in ("优叶一命什么效果", "优叶命座效果", "优叶星魂效果", "优叶天赋效果"):
            r_pre, need_vec = what_rag.needs_semantic_search(self.conn, tq)
            self.assertFalse(need_vec, tq)
            assert r_pre is not None
            self.assertEqual(r_pre.status, "ok", tq)
            self.assertIn("第1天赋「天才测绘师」", r_pre.content, tq)
            self.assertNotIn("不是秘纹", r_pre.content, tq)

        r_99, nv99 = what_rag.needs_semantic_search(self.conn, "优叶第99命效果")
        self.assertFalse(nv99)
        assert r_99 is not None
        self.assertEqual(r_99.status, "not_found")
        self.assertIn("没有第99天赋", r_99.content)
        self.assertIn("检索模式：structured", r_99.content)

        r_main, nv_main = what_rag.needs_semantic_search(self.conn, "优叶主位效果")
        self.assertFalse(nv_main)
        assert r_main is not None
        self.assertEqual(r_main.status, "not_found")
        self.assertIn("没有秘纹主位效果", r_main.content)
        self.assertIn("检索模式：structured", r_main.content)

        # 即便外部直接传 search_mode="structured" 进入 Step 10 RAG，也不得输出 检索模式：structured
        r_rag = what_rag.query_text(self.conn, "星塔旅人测试闲聊未知词", search_mode="structured")
        self.assertNotIn("检索模式：structured", r_rag.content)

    def test_missing_cv_does_not_leak_other_character_table(self) -> None:
        r = what_rag.query_text(self.conn, "男魔王的CV是谁")
        self.assertEqual(r.status, "not_found")
        self.assertIn("暂未收录 魔王(男) 的配音", r.content)
        self.assertNotIn("飯田ヒカル", r.content)

        r_pre, need_vec = what_rag.needs_semantic_search(self.conn, "完全不存在的角色小鼠鼠的CV是谁")
        self.assertFalse(need_vec)
        assert r_pre is not None
        self.assertEqual(r_pre.status, "not_found")
        self.assertIn("未查到该角色的配音", r_pre.content)
        self.assertIn("727328.html", r_pre.content)
        self.assertNotIn("飯田ヒカル", r_pre.content)

        r_tbl, tbl_vec = what_rag.needs_semantic_search(self.conn, "星塔旅人配音表在哪看")
        self.assertFalse(tbl_vec)
        assert r_tbl is not None
        self.assertEqual(r_tbl.status, "ok")
        self.assertIn("727328.html", r_tbl.content)

    def test_official_comics_without_topic_card_and_collection_entity_path(self) -> None:
        comics_url = "https://www.gamekee.com/stellasora/second/211512"
        # 不含 card:topic:official_comics 的极简库上，确定性直达与预检依然直接返回 211512
        for q in (
            "官方漫画",
            "加载漫画",
            "星塔巡游",
            "诺瓦涂鸦",
            "小禾小剧场",
            "琥珀小剧场",
            "魔王酱小剧场",
            "游戏鉴赏",
        ):
            r_pre, need_vec = what_rag.needs_semantic_search(self.conn, q)
            self.assertFalse(need_vec, q)
            assert r_pre is not None
            self.assertEqual(r_pre.status, "ok", q)
            self.assertEqual(r_pre.urls, [comics_url], q)
            self.assertIn(comics_url, r_pre.content, q)

        # 通过合集实体路径直查这 6 个栏目 entry_id 也保持同一入口地址
        conn_cfg = what_cards.load_connections()
        for entry_id, name in (
            (212819, "星塔巡游"),
            (216894, "诺瓦涂鸦"),
            (226619, "小禾小剧场"),
            (214973, "琥珀小剧场"),
            (214966, "魔王酱小剧场"),
            (211618, "加载漫画"),
        ):
            r_col = what_rag._query_collection_entity(
                self.conn,
                {"entity_id": 999, "canonical_name": name, "entry_id": entry_id},
                conn_cfg=conn_cfg,
                last_verified="2026-11-29 09:00",
                search_mode="structured",
                degraded_reason=None,
                stale_note="",
            )
            self.assertEqual(r_col.status, "ok", name)
            self.assertEqual(r_col.urls, [comics_url], name)
            self.assertIn(comics_url, r_col.content, name)

# ================================================================ Wiki 采集用例


class TestWikiCollectContinuePagination(WikiCollectorTestCase):
    def test_multi_field_continue_is_passed_through_until_exhausted(self) -> None:
        """清单/修订的续页对象整份透传（apcontinue/gapcontinue 与 continue 同名键共存）。"""
        fake = FakeWiki(build_catalog({3000: 5, 3004: 6}), max_batch=2)
        report = make_collector(self.root, fake).collect()

        self.assertTrue(report.published)
        self.assertEqual(report.totals["pages"], 11)
        listed = [call for call in fake.calls if call["kind"] == "listing"]
        # 活动两族样本 5/6、每批 2 → 清单与修订都按 3/3 次请求把续页走完。
        for ns, expected in ((3000, 3), (3004, 3)):
            listings = [c for c in listed if c["params"]["apnamespace"] == str(ns)]
            revisions = [
                c
                for c in fake.calls
                if c["kind"] == "revision" and c["params"]["gapnamespace"] == str(ns)
            ]
            self.assertEqual(len(listings), expected, f"ns{ns} 清单续页次数")
            self.assertEqual(len(revisions), expected, f"ns{ns} 修订续页次数")
        # 第二次起必须带上第一页返回的续页标记，而不是自己猜的 offset。
        second = listed[1]
        self.assertIn("apcontinue", second["params"])
        self.assertEqual(second["params"]["continue"], "-||")
        # 续页透传没把 formatversion 弄丢。
        self.assertEqual(second["params"]["formatversion"], "2")

    def test_stale_continue_token_triggers_one_rescan(self) -> None:
        """标记失效时 MediaWiki 从头发：表现为 pageid 重复，必须重扫一次而不是静默截断。"""
        fake = FakeWiki(build_catalog({3000: 5, 3004: 6}), max_batch=2)
        # 活动两族的清单扫描各失效一次（复扫恢复正常），验证重扫把完整清单拿了回来。
        fake.stale = {("listing", 3000), ("listing", 3004)}
        report = make_collector(self.root, fake).collect()

        self.assertTrue(report.published)
        self.assertEqual(report.rescans, 2)
        codes = {item["code"] for item in report.anomalies}
        self.assertIn("continue_token_invalid", codes)
        self.assertEqual(report.totals["pages"], 11)
        # 重扫后仍是一份完整、无重复的清单。
        pageids = [page["pageid"] for page in self.manifest()["pages"]]
        self.assertEqual(len(pageids), len(set(pageids)))
        expected = {page["pageid"] for ns in (3000, 3004) for page in fake.catalog[ns]}
        self.assertEqual(set(pageids), expected)

    def test_persistently_stale_token_fails_the_run(self) -> None:
        """重扫后标记还是失效：整轮失败，不交半份清单。"""
        fake = FakeWiki(build_catalog({3000: 5, 3004: 6}), max_batch=2)
        original = fake._ignores_continue

        def always_stale(kind: str, ns: int, *, param: str, params: Dict[str, str]) -> bool:
            if kind == "listing" and param in params:
                return True
            return original(kind, ns, param=param, params=params)

        fake._ignores_continue = always_stale
        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, fake).collect()
        self.assertEqual(caught.exception.reason, "continue_token_invalid")
        self.assertFalse((self.root / collect.MANIFEST_NAME).exists())


class TestWikiCollectResumeAndReuse(WikiCollectorTestCase):
    def test_reuses_unchanged_revisions_and_refetches_only_changed_page(self) -> None:
        self.run_collect()
        first_content = self.fake.count("content")
        self.assertEqual(first_content, 2)  # 活动两族各一批

        second = make_collector(self.root, self.fake)
        report = second.collect()

        self.assertTrue(report.published)
        self.assertEqual(report.totals["fetched"], 0)
        self.assertEqual(report.totals["reused"], 8)
        # 第二轮没有任何正文请求。
        self.assertEqual(self.fake.count("content"), first_content)
        self.assertEqual(report.requests_by_kind.get("content", 0), 0)

        before = self.fake.count("content")
        self.fake.bump(3004, 104, revid=9999, timestamp="2026-11-01T00:00:00Z")
        third = make_collector(self.root, self.fake).collect()

        # 第三轮只重抓改动的那一页；其余 7 页继续复用。
        self.assertTrue(third.published)
        self.assertEqual(third.totals["fetched"], 1)
        self.assertEqual(self.fake.count("content"), before + 1)
        self.assertEqual(self.fake.content_pageids()[-1], 104)
        changed = [page for page in self.manifest()["pages"] if page["pageid"] == 104][0]
        self.assertEqual(changed["revid"], 9999)
        codes = {item["code"] for item in third.anomalies}
        self.assertIn("revision_changed", codes)

    def test_interrupted_run_keeps_previous_snapshot_and_resumes(self) -> None:
        """抓正文中途失败：上一代清单原封不动，断点留下，重跑只补没抓到的页。"""
        self.run_collect()
        previous = self.manifest()

        # 活动两族各改一页修订号，让本轮必须重抓两批；再让第 2 个正文请求炸掉。
        self.fake.bump(3000, 101, revid=5001, timestamp="2026-11-02T00:00:00Z")
        self.fake.bump(3004, 104, revid=5003, timestamp="2026-11-02T00:00:00Z")
        body_calls = {"n": 0}

        def fail_second(url: str, *, max_bytes: int, timeout: float) -> collect.WikiResponse:
            kind = self.fake._kind(self.fake._params(url))
            if kind == "content":
                body_calls["n"] += 1
                if body_calls["n"] == 2:
                    return collect.WikiResponse(status=503)
            return self.fake.fetch(url, max_bytes=max_bytes, timeout=timeout)

        client = collect.WikiClient(fetch=fail_second, sleep=lambda seconds: None, max_retries=0)
        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, self.fake, client=client).collect()

        failure = caught.exception
        self.assertEqual(failure.reason, "http_status")
        self.assertFalse(failure.published)
        # 上一代清单没被覆盖，仍是完整可读的一份。
        self.assertEqual(self.manifest(), previous)
        collect.load_snapshot(self.root, verify=True)
        # 断点留下了已完成的批（ns3000 的那一批）。
        checkpoint_path = self.root / collect.CHECKPOINT_NAME
        self.assertTrue(checkpoint_path.exists())
        checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        self.assertIn(101, {item["pageid"] for item in checkpoint["records"]})

        # 重跑：中断前已抓到的页不再请求，只补剩下那批。
        already = len(self.fake.content_pageids())
        report = make_collector(self.root, self.fake).collect()
        self.assertTrue(report.published)
        self.assertTrue(report.resumed)
        self.assertEqual(report.totals["fetched"], 1)
        refetched = self.fake.content_pageids()[already:]
        self.assertNotIn(101, refetched)
        self.assertIn(104, refetched)
        # 跑完后断点清掉，清单是新的完整代。
        self.assertFalse(checkpoint_path.exists())
        manifest = self.manifest()
        self.assertEqual(len(manifest["pages"]), 8)
        revids = {page["pageid"]: page["revid"] for page in manifest["pages"]}
        self.assertEqual(revids[101], 5001)
        self.assertEqual(revids[104], 5003)


class TestWikiCollectReconciliation(WikiCollectorTestCase):
    def test_removed_page_dropped_from_manifest(self) -> None:
        self.run_collect()
        removed = self.fake.catalog[3004][-1]
        self.fake.removed.add(removed["pageid"])

        report = make_collector(self.root, self.fake).collect()

        self.assertTrue(report.published)
        self.assertEqual(report.totals["pages"], 7)
        self.assertEqual(report.totals["removed"], 1)
        self.assertEqual(report.namespaces[1]["removed"][0]["pageid"], removed["pageid"])
        pageids = {page["pageid"] for page in self.manifest()["pages"]}
        self.assertNotIn(removed["pageid"], pageids)
        codes = {item["code"] for item in report.anomalies}
        self.assertIn("page_removed", codes)
        # A4：默认不自动删除旧正文文件（manifest 已撤出该页，旧文件留档直到显式 prune_stale=True）
        stale = self.root / collect.PAGES_DIR / "ns3004" / f"{removed['pageid']}.r{removed['revisions'][0]['revid']}.json"
        self.assertTrue(stale.exists())

    def test_missing_page_fails_without_touching_manifest(self) -> None:
        self.run_collect()
        previous = self.manifest()
        # 修订扫描能看到这一页，但正文阶段返回 missing → 阻断。
        self.fake.bump(3000, 101, revid=7777, timestamp="2026-11-03T00:00:00Z")
        self.fake.drop_pageids.add(101)

        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, self.fake).collect()

        self.assertEqual(caught.exception.reason, "page_not_returned")
        self.assertFalse(caught.exception.published)
        self.assertEqual(self.manifest(), previous)

    def test_missing_page_in_content_response_is_blocking(self) -> None:
        """扫描还能看到、正文阶段返回 missing：阻断，一张清单都不写。"""
        self.fake.missing_pageids.add(101)
        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, self.fake).collect()
        self.assertEqual(caught.exception.reason, "page_missing")
        self.assertFalse(caught.exception.published)
        self.assertFalse((self.root / collect.MANIFEST_NAME).exists())

    def test_duplicate_pageid_in_listing_is_blocking(self) -> None:
        """重复项：清单里同一个 pageid 出现两次必须报错，不能去重后当成功。"""
        original = self.fake._listing

        def duplicated(params: Dict[str, str]) -> Dict[str, Any]:
            payload = original(params)
            if int(params["apnamespace"]) == 3004:
                rows = payload["query"]["allpages"]
                if rows:
                    payload["query"]["allpages"] = rows + [rows[0]]
            return payload

        self.fake.overrides["listing"] = duplicated
        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, self.fake).collect()
        self.assertEqual(caught.exception.reason, "continue_token_invalid")
        self.assertFalse((self.root / collect.MANIFEST_NAME).exists())

    def test_duplicate_title_is_blocking(self) -> None:
        self.fake.catalog[3004][1]["title"] = self.fake.catalog[3004][0]["title"]
        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, self.fake).collect()
        self.assertEqual(caught.exception.reason, "duplicate_title")

    def test_bad_body_json_is_blocking(self) -> None:
        self.fake.body_overrides[101] = (1001, "{ not json")
        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, self.fake).collect()
        self.assertEqual(caught.exception.reason, "bad_body_json")
        self.assertFalse((self.root / collect.MANIFEST_NAME).exists())

    def test_unexpected_title_prefix_is_blocking(self) -> None:
        self.fake.catalog[3004][0]["title"] = "攻略:不是道具详情"
        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, self.fake).collect()
        self.assertEqual(caught.exception.reason, "unexpected_title_prefix")

    def test_empty_namespace_is_blocking(self) -> None:
        self.fake.catalog[3004] = []
        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, self.fake).collect()
        self.assertEqual(caught.exception.reason, "empty_namespace")


class TestWikiCollectRateLimiting(WikiCollectorTestCase):
    def test_429_retry_after_is_honored_then_succeeds(self) -> None:
        waits: List[float] = []
        client = collect.WikiClient(
            fetch=self.fake.fetch, sleep=waits.append, max_retries=3
        )
        self.fake.failures["listing"] = [429]
        report = make_collector(self.root, self.fake, client=client).collect()

        self.assertTrue(report.published)
        self.assertEqual(report.retries, 1)
        self.assertEqual(waits, [7.0])  # 用的是响应里的 Retry-After，不是固定退避
        self.assertEqual(report.totals["pages"], 8)

    def test_429_exhausts_retries_and_fails_without_manifest(self) -> None:
        client = collect.WikiClient(fetch=self.fake.fetch, sleep=lambda s: None, max_retries=2)
        self.fake.failures["revision"] = [429, 429, 429, 429, 429]
        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, self.fake, client=client).collect()

        self.assertEqual(caught.exception.reason, "rate_limited")
        self.assertFalse(caught.exception.published)
        self.assertFalse((self.root / collect.MANIFEST_NAME).exists())
        # 有限次数：1 次原始 + 2 次重试，不是死循环。
        self.assertEqual(self.fake.count("revision"), 3)

    def test_retry_after_above_ceiling_fails_fast(self) -> None:
        """Retry-After 过大时不睡到天荒地老：直接按限流失败结束本批。"""
        waits: List[float] = []
        client = collect.WikiClient(
            fetch=self.fake.fetch, sleep=waits.append, max_retries=3, max_retry_wait=5.0
        )
        self.fake.failures["listing"] = [429]
        self.fake.overrides["listing"] = None
        # retry-after=7 > 5：不应重试。
        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, self.fake, client=client).collect()
        self.assertEqual(caught.exception.reason, "rate_limited")
        self.assertEqual(waits, [])

    def test_api_warning_is_treated_as_failure(self) -> None:
        """参数没生效（warning）时不能把「按错误口径」的数据当成功。"""
        self.fake.overrides["listing"] = lambda params: {
            "warnings": {"query": {"warnings": "Unrecognized value for parameter 'apfilterredir'"}}
        }
        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, self.fake).collect()
        self.assertEqual(caught.exception.reason, "contract_drift")

    def test_failure_writes_report_but_no_manifest(self) -> None:
        """失败也留证据：report 里 published=False，manifest 一张都不写。"""
        self.fake.overrides["listing"] = lambda params: {"error": {"code": "badvalue", "info": "无效参数"}}
        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, self.fake).collect()
        self.assertEqual(caught.exception.reason, "contract_drift")

        self.assertFalse((self.root / collect.MANIFEST_NAME).exists())
        report = json.loads((self.root / collect.RUN_REPORT_NAME).read_text(encoding="utf-8"))
        self.assertFalse(report["published"])
        self.assertEqual(report["reason"], "contract_drift")
        self.assertIn("无效参数", report["message"])


class TestWikiCollectSnapshotReplay(WikiCollectorTestCase):
    def test_snapshot_is_offline_replayable(self) -> None:
        report = self.run_collect()
        self.assertTrue(report.published)

        # 断网：把 fetch 换成必然失败的实现，重放不碰网络。
        def refuse(url: str, **kwargs: Any) -> collect.WikiResponse:
            raise AssertionError(f"重放不该联网: {url}")

        original = collect._urllib_fetch
        collect._urllib_fetch = refuse
        try:
            bundle = collect.replay_snapshot(self.root)
        finally:
            collect._urllib_fetch = original

        self.assertEqual(len(bundle["pages"]), 8)
        first = bundle["pages"][0]
        for key in (
            "ns",
            "pageid",
            "title",
            "revid",
            "rev_timestamp",
            "body_sha256",
            "body_bytes",
            "body_path",
            "fetched_at",
            "body",
        ):
            self.assertIn(key, first)
        self.assertEqual(json.loads(first["body"])["id"], first["pageid"])
        self.assertEqual(bundle["source"], "xtlrwiki")

    def test_export_bundle_matches_snapshot(self) -> None:
        self.run_collect()
        out = Path(self._tmp.name) / "bundle.json"
        info = collect.export_bundle(self.root, out)
        self.assertEqual(info["pages"], 8)
        payload = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(len(payload["pages"]), 8)

    def test_tampered_body_is_detected(self) -> None:
        self.run_collect()
        manifest = self.manifest()
        victim = self.root / manifest["pages"][0]["body_path"]
        victim.write_text('{"id": 0}', encoding="utf-8")
        with self.assertRaises(collect.SnapshotError):
            collect.load_snapshot(self.root)

    def test_reused_page_with_lost_body_is_refetched(self) -> None:
        self.run_collect()
        manifest = self.manifest()
        victim = self.root / manifest["pages"][0]["body_path"]
        victim.unlink()

        report = make_collector(self.root, self.fake).collect()

        self.assertTrue(report.published)
        self.assertEqual(report.totals["fetched"], 1)
        self.assertTrue(victim.exists())

    def test_partial_namespace_run_is_refused(self) -> None:
        """只跑部分命名空间会产出缩水清单：拒绝，不是部分成功。"""
        self.run_collect()
        previous = self.manifest()
        with self.assertRaises(collect.CollectFailed) as caught:
            collect.Collector(
                self.root,
                client=collect.WikiClient(fetch=self.fake.fetch, sleep=lambda s: None),
                specs={3000: collect.NAMESPACE_SPECS[3000]},
            ).collect()
        self.assertEqual(caught.exception.reason, "partial_namespace_request")
        self.assertEqual(self.manifest(), previous)

    def test_partial_namespace_refused_on_first_run_too(self) -> None:
        """首轮就只交一族也不行；上一代不存在时同样按缩水清单拒绝。"""
        with self.assertRaises(collect.CollectFailed) as caught:
            collect.Collector(
                self.root,
                client=collect.WikiClient(fetch=self.fake.fetch, sleep=lambda s: None),
                specs={3004: collect.NAMESPACE_SPECS[3004]},
            ).collect()
        self.assertEqual(caught.exception.reason, "partial_namespace_request")
        self.assertFalse((self.root / collect.MANIFEST_NAME).exists())

    def test_allow_partial_marks_manifest_as_not_publishable(self) -> None:
        """显式允许部分采集时，清单必须如实标 `partial: true`，下游据此判不可发布。"""
        hist_fake = FakeWiki(build_catalog({3002: 2}))
        report = collect.Collector(
            self.root,
            client=collect.WikiClient(fetch=hist_fake.fetch, sleep=lambda s: None),
            specs={3002: collect.NAMESPACE_SPECS[3002]},
            allow_partial=True,
        ).collect()
        self.assertTrue(report.published)
        manifest = self.manifest()
        self.assertTrue(manifest["partial"])
        self.assertEqual([item["ns"] for item in manifest["namespaces"]], [3002])


class TestWikiCollectRequestShape(WikiCollectorTestCase):
    def test_content_batches_are_spec_sized(self) -> None:
        fake = FakeWiki(build_catalog({3000: 20, 3004: 60}))
        make_collector(self.root, fake).collect()
        batches = [call for call in fake.calls if call["kind"] == "content"]
        sizes = [len(call["params"]["pageids"].split("|")) for call in batches]
        # 旅人 8 页一批（20 → 8/8/4），道具 50 页一批（60 → 50/10）
        self.assertEqual(sizes[:3], [8, 8, 4])
        self.assertEqual(sizes[3:5], [50, 10])
        # 同一组正文请求也必须带齐 slots / 修订字段，且不退回 generator 扫描。
        for call in batches:
            params = call["params"]
            self.assertEqual(params["prop"], "revisions|info")
            self.assertEqual(params["rvprop"], "ids|timestamp|content")
            self.assertEqual(params["rvslots"], "main")
            self.assertEqual(params["formatversion"], "2")
            self.assertNotIn("generator", params)

    def test_no_network_is_touched_during_tests(self) -> None:
        """确认测试全在注入传输层上跑：默认 urllib 实现一次都没被调用。"""
        original = collect._urllib_fetch
        collect._urllib_fetch = lambda *a, **k: (_ for _ in ()).throw(AssertionError("不该联网"))
        try:
            self.run_collect()
        finally:
            collect._urllib_fetch = original
        self.assertTrue((self.root / collect.MANIFEST_NAME).exists())


# ================================================================ Wiki 解析用例


def test_wiki_parse_three_schemas_dispatch_by_namespace():
    traveler = _parse_wiki_test_page(_wiki_parse_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER)
    sigil = _parse_wiki_test_page(_wiki_parse_sigil_doc(), namespace=what_parse.WIKI_NS_SIGIL)
    item = _parse_wiki_test_page(_wiki_parse_item_doc(), namespace=what_parse.WIKI_NS_ITEM)

    assert traveler.schema == what_parse.SCHEMA_WIKI_TRAVELER
    assert sigil.schema == what_parse.SCHEMA_WIKI_SIGIL
    assert item.schema == what_parse.SCHEMA_WIKI_ITEM
    assert traveler.kind == "traveler"
    assert sigil.kind == "sigil"
    assert item.kind == "item"
    for page in (traveler, sigil, item):
        assert page.status == what_parse.STATUS_OK
        assert page.game_id != ""
        assert page.name != ""


def test_wiki_parse_unknown_namespace_is_not_guessed():
    """命名空间不在三族内：不按内容猜族，独立状态；API 入口同样不猜。"""
    page = _parse_wiki_test_page(_wiki_parse_traveler_doc(), namespace=1234)
    assert page.status == what_parse.STATUS_UNKNOWN_NAMESPACE
    assert page.facts == []
    assert "unknown_namespace" in _wiki_parse_note_codes(page)

    pages = what_parse.parse_wiki_api_response(
        _wiki_parse_api_payload([_wiki_parse_api_page("攻略:某页", 0, 3, 11, {"foo": "bar"})])
    )
    assert pages[0].status == what_parse.STATUS_UNKNOWN_NAMESPACE
    assert pages[0].facts == []


def test_wiki_parse_namespace_with_wrong_shape_is_unknown_schema():
    """命名空间对但正文不是该族形状：不硬解析成空壳。"""
    page = _parse_wiki_test_page({"foo": 1}, namespace=what_parse.WIKI_NS_SIGIL)
    assert page.status == what_parse.STATUS_UNKNOWN_SCHEMA
    assert page.facts == []


def test_wiki_parse_item_missing_literary_is_absent_not_broken():
    """风味文本缺失是「该页没有这项」，不该把整页降级成 partial。"""
    page = _parse_wiki_test_page(_wiki_parse_item_doc(literary=""), namespace=what_parse.WIKI_NS_ITEM)
    assert page.status == what_parse.STATUS_OK
    assert "field_absent" in _wiki_parse_note_codes(page)


# ---------------------------------------------------------------- 2. 旅人面板与 90/91


def test_wiki_parse_panel_1_to_90_and_91_kept_but_not_a_fact():
    """91 与 90 逐值相等、页面滑条止于 90：91 只留档，不产出面板事实。"""
    doc = _wiki_parse_traveler_doc(levelMap=_wiki_parse_panel_map(90, extra_equal_to_last=True))
    page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_TRAVELER)

    assert page.levels == list(range(1, 91))
    assert 91 not in page.levels
    assert doc["levelMap"]["90"] == doc["levelMap"]["91"]

    atk = _wiki_parse_facts_of(page, "stat.attack")
    assert [f.qualifier for f in atk][-1] == "level:90"
    assert all(f.qualifier != "level:91" for f in atk)
    assert "panel_level_above_90" in _wiki_parse_note_codes(page)

    atk90 = [f for f in atk if f.qualifier == "level:90"][0]
    assert atk90.value_text == "190"
    assert atk90.source_path == "/levelMap/90/Atk"
    assert atk90.extra["level"] == 90
    assert atk90.extra["raw_key"] == "Atk"


def test_wiki_parse_panel_maps_all_five_metrics_to_canonical_keys():
    page = _parse_wiki_test_page(
        _wiki_parse_traveler_doc(levelMap=_wiki_parse_panel_map(2)), namespace=what_parse.WIKI_NS_TRAVELER
    )
    for key, label in (
        ("stat.hp", "生命"),
        ("stat.attack", "攻击"),
        ("stat.defense", "防御"),
        ("stat.crit_rate", "暴击率"),
        ("stat.crit_dmg", "暴击伤害"),
    ):
        values = _wiki_parse_facts_of(page, key)
        assert {f.qualifier for f in values} == {"level:1", "level:2"}, key
        assert values[0].extra["label"] == label


def test_wiki_parse_panel_unknown_key_is_recorded_not_dropped():
    level_map = _wiki_parse_panel_map(1)
    level_map["1"]["Magic"] = 7
    page = _parse_wiki_test_page(
        _wiki_parse_traveler_doc(levelMap=level_map), namespace=what_parse.WIKI_NS_TRAVELER
    )
    assert "unknown_panel_key" in _wiki_parse_note_codes(page)


def test_wiki_parse_panel_invalid_level_keys_are_reported_not_stored():
    """非正/不可解析的等级键不生成事实，但必须留下可定位的 note。"""
    doc = _wiki_parse_traveler_doc(
        levelMap={
            "0": {"Hp": 2},
            "-1": {"Hp": 3},
            "x": {"Hp": 4},
            "1": {"Hp": 5},
        }
    )
    page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    assert page.levels == [1]
    assert [f.value_text for f in _wiki_parse_facts_of(page, "stat.hp")] == ["5"]
    assert _wiki_parse_note_codes(page).count("bad_level_value") == 3
    assert page.status == what_parse.STATUS_PARTIAL


# ---------------------------------------------------------------- 3. 潜能三档


def _wiki_parse_potential(tag: str, name: str, build: str, count: int) -> Dict[str, Any]:
    return {
        "tag": tag,
        "name": name,
        "Build": build,
        "icons": [],
        "effect": "主控",
        "levels": [
            {"level": i + 1, "description": f"第{i + 1}档描述。"} for i in range(count)
        ],
        "cornericon": "",
        "image_name": "",
    }


def test_wiki_parse_potential_fixed_9_and_13_are_kept_apart():
    """固定 / 9 档 / 13 档各按实际档位收录，不能统一当 13 档。"""
    doc = _wiki_parse_traveler_doc(
        potentials=[
            _wiki_parse_potential("核心潜能", "固定条目", "艾蕾主控流派1", 1),
            _wiki_parse_potential("普通潜能", "九档条目", "艾蕾主控流派1", 9),
            _wiki_parse_potential("核心潜能", "十三档条目", "艾蕾主控流派2", 13),
        ]
    )
    page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    facts = _wiki_parse_facts_of(page, "traveler.potential")
    assert len(facts) == 1 + 9 + 13

    fixed = [f for f in facts if "固定条目" in f.qualifier]
    assert len(fixed) == 1
    assert fixed[0].qualifier.endswith("level:1")
    assert fixed[0].extra["tier_count"] == 1

    nine = [f for f in facts if "九档条目" in f.qualifier]
    assert len(nine) == 9
    assert {f.extra["level"] for f in nine} == set(range(1, 10))
    assert all(f.extra["tier_count"] == 9 for f in nine)

    thirteen = [f for f in facts if "十三档条目" in f.qualifier]
    assert len(thirteen) == 13
    assert max(f.extra["level"] for f in thirteen) == 13


def test_wiki_parse_potential_qualifier_carries_tag_build_and_name():
    """限定符按「流派＋角色位＋名称」标识子项，原始标签另存。"""
    doc = _wiki_parse_traveler_doc(
        potentials=[_wiki_parse_potential("高稀有度潜能", "柴刃装配", "艾蕾主控流派1", 2)]
    )
    page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    fact = _wiki_parse_facts_of(page, "traveler.potential")[0]
    assert fact.qualifier == "potential:主控/艾蕾主控流派1/柴刃装配;level:1"
    assert fact.extra["tag"] == "高稀有度潜能"
    assert fact.extra["tag_kind"] == "rare"
    assert fact.extra["build"] == "艾蕾主控流派1"


def test_wiki_parse_potential_level_gap_is_reported():
    levels = [
        {"level": 1, "description": "一档。"},
        {"level": 3, "description": "三档。"},
    ]
    doc = _wiki_parse_traveler_doc(
        potentials=[
            {
                "tag": "核心潜能",
                "name": "断档条目",
                "Build": "艾蕾主控流派1",
                "icons": [],
                "effect": "主控",
                "levels": levels,
                "cornericon": "",
                "image_name": "",
            }
        ]
    )
    page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    assert "levels_not_contiguous" in _wiki_parse_note_codes(page)
    assert page.status == what_parse.STATUS_PARTIAL


# ---------------------------------------------------------------- 4. 倍率单位与次数


def test_wiki_parse_multi_hit_ratio_is_not_multiplied_out():
    """`6.8%x2` 记成 6.8% 每次、2 次；不得合成 13.6%。"""
    page = _parse_wiki_test_page(_wiki_parse_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER)
    fact = _wiki_parse_facts_of(page, "traveler.ability.normal")[0]
    assert fact.value_text == "三段：攻击力6.8%x2水系普攻伤害"

    ratios = fact.extra["ratios"]
    assert len(ratios) == 1
    token = ratios[0]
    assert token["value"] == "6.8"
    assert token["count"] == 2
    assert token["per"] == "each"
    assert token["attribute"] == "攻击力"
    assert token["attribute_status"] == "confident"
    assert token["segment"] == "三段"
    # 原文里没有出现合成后的值
    assert "13.6" not in fact.value_text
    assert "13.6" not in json.dumps(fact.extra, ensure_ascii=False)


def test_wiki_parse_parallel_ratios_are_separate_tokens():
    """`攻击力17.1%、19%` 是两个片段；后者继承同一短语的属性，但仍是独立值。"""
    tokens = what_parse.extract_ratio_tokens(
        "一段：攻击力<color=#fb8037>17.1%</color>、<color=#fb8037>19%</color>水系普攻伤害"
    )
    assert [t.value_text for t in tokens] == ["17.1", "19"]
    assert [t.attribute for t in tokens] == ["攻击力", "攻击力"]
    assert [t.attribute_status for t in tokens] == ["confident", "inherited"]
    assert all(t.count is None for t in tokens)


def test_wiki_parse_ratio_keeps_raw_text_and_original_offsets():
    """展示只清色标；片段的原始 token 与位置指回**原文**。"""
    raw = "全队水系伤害提升<color=#ec6d21>6%</color>。"
    token = what_parse.extract_ratio_tokens(raw)[0]
    assert token.raw == "6%"
    assert raw[token.start:token.end] == "6%"
    assert what_parse._clean_color(raw) == "全队水系伤害提升6%。"


def test_wiki_parse_element_attribute_is_not_flattened_to_generic_damage():
    """`风系技能伤害` 不能降级成 `技能伤害`，否则元素归属丢失。"""
    token = what_parse.extract_ratio_tokens(
        "受到风系技能伤害提升<color=#ec6d21>1.5%</color>，持续6秒"
    )[0]
    assert token.attribute == "风系技能伤害"


def test_wiki_parse_ambiguous_attribute_stays_unassigned():
    """门槛里的数字不是倍率属性：分不清就只留原文，不生成伪归属。"""
    tokens = what_parse.extract_ratio_tokens("生命值低于50%时伤害提升30%")
    assert tokens[0].value_text == "50"
    assert tokens[0].attribute is None
    assert tokens[0].attribute_status == "absent"
    assert tokens[1].attribute == "伤害"


def test_wiki_parse_duration_and_stacks_are_separate_from_percent():
    """秒/层与百分比分开存，不冒充同一种倍率。"""
    profile = what_parse.numeric_profile(
        "全队风系伤害提升<color=#ec6d21>2.5%</color>。受到伤害提升1.5%，持续6秒，可叠加10层。"
    )
    assert [r["value"] for r in profile["ratios"]] == ["2.5", "1.5"]
    kinds = {s["kind"]: s["value"] for s in profile["scalars"]}
    assert kinds == {"duration": "6", "stack_limit": "10"}


def test_wiki_parse_numeric_profile_empty_for_plain_text():
    assert what_parse.numeric_profile("全队为水系角色时生效。") == {}


# ---------------------------------------------------------------- 5. 秘纹三种效果


def test_wiki_parse_sigil_panel_keeps_main_and_sub_identity():
    """主/副属性由当档名称映射到 stat.*，主副身份保留，不写死主属性必为攻击。"""
    doc = _wiki_parse_sigil_doc(
        levelMap={
            "1": {
                "sub_attname": "风系伤害",
                "main_attname": "生命",
                "sub_attvalue": "2%",
                "main_attvalue": "15",
            }
        }
    )
    page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_SIGIL)
    roles = {f.extra["role"]: f for f in page.facts if f.extra.get("axis") == "panel"}
    assert roles["main"].field_key == "stat.hp"
    assert roles["main"].value_text == "15"
    assert roles["main"].extra["label"] == "生命"
    assert roles["sub"].field_key == "stat.element_damage.wind"
    assert roles["sub"].value_text == "2%"


def test_wiki_parse_sigil_panel_empty_sub_value_is_field_absent_not_hard_error():
    """上游未填 sub_attvalue（如《浮光掠影》）记 field_absent 并跳过写入，不阻断整页。"""
    doc = _wiki_parse_sigil_doc(
        levelMap={
            "1": {
                "sub_attname": "生命",
                "main_attname": "攻击力",
                "sub_attvalue": "",
                "main_attvalue": "15",
            },
            "90": {
                "sub_attname": "",
                "main_attname": "攻击力",
                "sub_attvalue": "",
                "main_attvalue": "981",
            },
        }
    )
    page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_SIGIL)
    assert page.status == what_parse.STATUS_OK
    codes = _wiki_parse_note_codes(page)
    assert "missing_key" not in codes
    assert codes.count("field_absent") == 2
    panel_facts = [f for f in page.facts if f.extra.get("axis") == "panel"]
    assert [(f.extra["role"], f.field_key, f.qualifier, f.value_text) for f in panel_facts] == [
        ("main", "stat.attack", "level:1", "15"),
        ("main", "stat.attack", "level:90", "981"),
    ]


def test_wiki_parse_sigil_panel_main_or_broken_sub_stays_missing_key():
    """主属性缺失、缺 sub 结构键、或 sub 有值无名仍按硬错误 missing_key 拦截。"""
    cases = [
        {"sub_attname": "生命", "main_attname": "攻击力", "sub_attvalue": "50", "main_attvalue": ""},
        {"main_attname": "攻击力", "main_attvalue": "15"},
        {"sub_attname": "", "main_attname": "攻击力", "sub_attvalue": "50", "main_attvalue": "15"},
    ]
    for entry in cases:
        doc = _wiki_parse_sigil_doc(levelMap={"1": entry})
        page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_SIGIL)
        assert page.status == what_parse.STATUS_PARTIAL
        assert "missing_key" in _wiki_parse_note_codes(page)


def test_wiki_parse_sigil_main_effect_levels_are_per_level():
    page = _parse_wiki_test_page(_wiki_parse_sigil_doc(), namespace=what_parse.WIKI_NS_SIGIL)
    main = _wiki_parse_facts_of(page, "sigil.main_effect")
    assert [f.qualifier for f in main] == [
        f"main_effect:涌水泡沫;level:{level}" for level in range(1, 7)
    ]
    assert main[0].value_text == "全队水系伤害提升6%。"
    assert main[5].value_text == "全队水系伤害提升12%。"
    assert main[0].extra["ratios"][0]["value"] == "6"


def test_wiki_parse_sigil_secondary_effect_keeps_every_condition_per_level():
    """协奏按档保存音符 ID、名称、阈值与原文。"""
    doc = _wiki_parse_sigil_doc(
        secondaryEffects=[
            {
                "id": "40151",
                "icon": "",
                "name": "流淌于梦的清风",
                "levels": [
                    {
                        "level": "1",
                        "conditions": [
                            {"id": "90011", "icon": "a", "name": "强攻之音", "limit": "≥Lv.10"},
                            {"id": "90020", "icon": "b", "name": "风之音", "limit": "≥Lv.10"},
                        ],
                        "description": "全队风系伤害提升<color=#ec6d21>2.5%</color>。",
                    },
                    {
                        "level": "2",
                        "conditions": [
                            {"id": "90011", "icon": "a", "name": "强攻之音", "limit": "≥Lv.25"},
                            {"id": "90020", "icon": "b", "name": "风之音", "limit": "≥Lv.25"},
                        ],
                        "description": "全队风系伤害提升<color=#ec6d21>5%</color>。",
                    },
                ],
            }
        ]
    )
    page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_SIGIL)
    secondary = _wiki_parse_facts_of(page, "sigil.secondary_effect")
    assert [f.qualifier for f in secondary] == [
        "secondary_effect:40151;level:1",
        "secondary_effect:40151;level:2",
    ]
    level1 = secondary[0].extra["conditions"]
    assert [c["note_id"] for c in level1] == ["90011", "90020"]
    assert [c["limit"] for c in level1] == ["≥Lv.10", "≥Lv.10"]
    assert level1[0]["source_path"] == "/secondaryEffects/0/levels/0/conditions/0"
    # 门槛是独立事实，查「哪些协奏要求强攻之音 Lv.25」能直接命中
    conditions = _wiki_parse_facts_of(page, "sigil.secondary_condition")
    assert any("≥Lv.25" in f.value_text for f in conditions)


def test_wiki_parse_sigil_sub_effect_has_no_skill_level_axis():
    """辅位是初始音符 + 单位音符效果，不是另一张技能等级表。"""
    page = _parse_wiki_test_page(_wiki_parse_sigil_doc(), namespace=what_parse.WIKI_NS_SIGIL)
    sub = _wiki_parse_facts_of(page, "sigil.sub_effect")
    assert len(sub) == 1
    fact = sub[0]
    assert fact.qualifier == "note:90018"
    assert fact.extra["initial_level"] == 8
    assert fact.extra["note_name"] == "水之音"
    assert "level:" not in fact.qualifier
    assert fact.extra["ratios"][0]["value"] == "0.3"


def test_wiki_parse_sigil_sub_effect_defines_a_term():
    page = _parse_wiki_test_page(_wiki_parse_sigil_doc(), namespace=what_parse.WIKI_NS_SIGIL)
    terms = {t.display_term: t for t in page.terms}
    assert "水之音" in terms
    assert terms["水之音"].meaning_text == "每个提升0.3%水系伤害"
    assert terms["水之音"].source_path == "/subEffects/0/description"


def test_wiki_parse_sigil_note_and_identity_facts():
    page = _parse_wiki_test_page(_wiki_parse_sigil_doc(), namespace=what_parse.WIKI_NS_SIGIL)
    note_facts = _wiki_parse_facts_of(page, "sigil.note")
    assert [(f.value_text, f.extra["note_id"]) for f in note_facts] == [("水之音", "90018")]
    assert [f.value_text for f in _wiki_parse_facts_of(page, "sigil.element")] == ["水"]
    assert [f.value_text for f in _wiki_parse_facts_of(page, "sigil.position")] == ["元素"]


# ---------------------------------------------------------------- 6. 材料字段不解析


def test_wiki_parse_material_fields_produce_no_facts_or_blocks():
    """原文仍带材料数组与材料指针字段：不产出四类事实，也没有材料文本块。

    来源把 `advanceMaterials` / `skillUpgradeMaterials` 记成突破点（10→11、20→21…），
    不能当游戏里的升级账单，因此只随原始快照留档；`charTid1` / `skillTid1` / `skillTid2`
    本来就没有解析。字段缺失或格式异常不算缺项，不能把整页降级。
    """
    doc = _wiki_parse_traveler_doc(
        advanceMaterials=[
            {
                "advanceLvl": 1,
                "goldQty": 7900,
                "items": [{"tid": 20071, "name": "后台旧帽", "qty": 5, "rarity": 4, "icon": ""}],
            }
        ],
        skillUpgradeMaterials=[
            {
                "advanceNum": 1,
                "goldQty": 13300,
                "items": [{"tid": 32001, "name": "拍击游戏卡带", "qty": 6, "rarity": 4, "icon": ""}],
            }
        ],
        charTid1=20071,
        skillTid1=32001,
        skillTid2=32002,
    )
    page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    material_fields = {
        "traveler.advance_material",
        "traveler.advance_gold",
        "traveler.skill_upgrade_material",
        "traveler.skill_upgrade_gold",
    }
    assert all(f.field_key not in material_fields for f in page.facts)
    facts_blob = json.dumps([f.value_text for f in page.facts], ensure_ascii=False)
    assert "后台旧帽" not in facts_blob and "拍击游戏卡带" not in facts_blob
    assert all(
        "后台旧帽" not in c.body and "拍击游戏卡带" not in c.body for c in page.chunks
    )
    assert all(c.block_kind != "traveler-material" for c in page.chunks)

    # 与完全没有这些字段的同一页逐项相同：材料数组与指针字段不改变任何产出
    plain = _parse_wiki_test_page(_wiki_parse_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER)
    assert [
        (f.field_key, f.qualifier, f.ordinal, f.value_text) for f in page.facts
    ] == [
        (f.field_key, f.qualifier, f.ordinal, f.value_text) for f in plain.facts
    ]
    assert [
        (c.source_path, c.heading, c.block_kind, c.body) for c in page.chunks
    ] == [
        (c.source_path, c.heading, c.block_kind, c.body) for c in plain.chunks
    ]
    assert page.status == what_parse.STATUS_OK

    # 形状不对：不是必见键，不记缺项，更不把整页降级
    weird = _parse_wiki_test_page(
        _wiki_parse_traveler_doc(advanceMaterials="不是数组", skillUpgradeMaterials={"bad": True}),
        namespace=what_parse.WIKI_NS_TRAVELER,
    )
    assert weird.status == what_parse.STATUS_OK
    assert "missing_key" not in _wiki_parse_note_codes(weird)


# ---------------------------------------------------------------- 7. 礼物与 dating


def test_wiki_parse_gifts_are_pending_relations_not_facts():
    """`name` 是类别不是道具名：只产出待关联数据，不生成 gift.* 事实。"""
    doc = _wiki_parse_traveler_doc(
        gifts={
            "prefer": [
                {"id": "33081", "icon": "i.png", "name": "茶具", "rarity": 3},
                {"id": "33082", "icon": "j.png", "name": "茶具", "rarity": 2},
            ],
            "hate": [{"id": "33051", "icon": "k.png", "name": "偶像", "rarity": 3}],
        }
    )
    page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    assert all(not f.field_key.startswith("gift.") for f in page.facts)

    relations = [g.as_dict() for g in page.gifts]
    assert len(relations) == 3
    assert relations[0] == {
        "traveler_id": "139",
        "item_id": "33081",
        "polarity": "prefer",
        "category_name": "茶具",
        "rarity": 3,
        "icon": "i.png",
        "source_path": "/gifts/prefer/0",
    }
    assert relations[2]["polarity"] == "hate"
    assert relations[2]["category_name"] == "偶像"
    # 类别名不进入事实值：正式道具名要跨页关联
    assert all("茶具" not in f.value_text for f in page.facts)


def test_wiki_parse_dating_produces_nothing_but_a_note():
    """dating 不产出任何事实、文本块或词条。"""
    doc = _wiki_parse_traveler_doc(
        dating=[
            {"option": "去图书馆逛逛。", "locationId": "14", "locationIcon": "x.png", "locationName": "学院"}
        ]
    )
    page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    assert "dating_skipped" in _wiki_parse_note_codes(page)
    blob = json.dumps([f.value_text for f in page.facts], ensure_ascii=False)
    assert "图书馆" not in blob
    assert all("图书馆" not in c.body for c in page.chunks)
    assert all("图书馆" not in t.meaning_text for t in page.terms)


def test_wiki_parse_dating_does_not_change_status():
    page = _parse_wiki_test_page(_wiki_parse_traveler_doc(dating=[{"option": "x"}]), namespace=what_parse.WIKI_NS_TRAVELER)
    assert page.status == what_parse.STATUS_OK


# ---------------------------------------------------------------- 8. 档案与身份


def test_wiki_parse_archive_affiliation_is_separate_from_faction_list():
    """档案「所属」是势力文本，与基本信息里的势力列表分开存。"""
    page = _parse_wiki_test_page(_wiki_parse_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER)
    assert [f.value_text for f in _wiki_parse_facts_of(page, "affiliation")] == ["自由旅人"]
    assert [f.value_text for f in _wiki_parse_facts_of(page, "traveler.faction")] == ["自由旅人"]
    assert _wiki_parse_facts_of(page, "affiliation")[0].source_path == "/archive/affiliation"
    assert _wiki_parse_facts_of(page, "traveler.faction")[0].source_path == "/faction/0"


def test_wiki_parse_archive_skill_is_not_an_ability():
    """基础档案里的生活「技能」不等于能力。"""
    page = _parse_wiki_test_page(_wiki_parse_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER)
    assert _wiki_parse_facts_of(page, "profile.skill_note")[0].value_text == "衣物缝纫、治疗外伤"
    assert all(not f.field_key.startswith("profile.") or "ability" not in f.field_key for f in page.facts)


def test_wiki_parse_ability_slots_map_to_four_canonical_keys():
    doc = _wiki_parse_traveler_doc(
        abilities=[
            {"name": name, "icons": [], "effect": eff, "levels": [{"level": 1, "description": "x。"}]}
            for eff, name in (("普", "普攻技"), ("主", "主控技"), ("援", "援护技"), ("绝", "绝招"))
        ]
    )
    page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    keys = {f.field_key for f in page.facts if f.field_key.startswith("traveler.ability.")}
    assert keys == {
        "traveler.ability.normal",
        "traveler.ability.main",
        "traveler.ability.support",
        "traveler.ability.ultimate",
    }
    labels = {f.extra["slot_label"] for f in page.facts if f.field_key.startswith("traveler.ability.")}
    assert labels == {"普攻", "主控技", "援护技", "绝招"}


def test_wiki_parse_talent_has_no_level_axis_and_keeps_order():
    doc = _wiki_parse_traveler_doc(
        talents=[
            {"icon": "", "name": "第一个", "background": "1", "description": "描述一。"},
            {"icon": "", "name": "第二个", "background": "2", "description": "描述二。"},
        ]
    )
    page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    talents = _wiki_parse_facts_of(page, "skill.talent")
    assert [(f.ordinal, f.value_text) for f in talents] == [(1, "描述一。"), (2, "描述二。")]
    assert all("level:" not in f.qualifier for f in talents)
    assert talents[0].extra["axis"] == "talent"


def test_wiki_parse_talent_ratio_tokens_available():
    page = _parse_wiki_test_page(_wiki_parse_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER)
    talent = _wiki_parse_facts_of(page, "skill.talent")[0]
    assert talent.extra["ratios"][0]["attribute"] == "暴击率"
    assert talent.extra["ratios"][0]["value"] == "15"


# ---------------------------------------------------------------- 9. 道具


def test_wiki_parse_item_fields_are_separate_facts():
    page = _parse_wiki_test_page(_wiki_parse_item_doc(), namespace=what_parse.WIKI_NS_ITEM)
    desc = _wiki_parse_facts_of(page, "item.desc")[0]
    assert desc.value_text == "用于赠礼，可提升旅人2000点默契。"
    assert desc.extra["bond_points"] == 2000
    assert _wiki_parse_facts_of(page, "item.rarity")[0].value_text == "彩"
    assert _wiki_parse_facts_of(page, "item.rarity")[0].extra["rarity_raw"] == 1
    assert _wiki_parse_facts_of(page, "item.literary")[0].value_text.startswith("极其昂贵的日用神器")


def test_wiki_parse_item_rarity_mapping_covers_1_to_5():
    for raw, label in ((1, "彩"), (2, "金"), (3, "蓝"), (4, "绿"), (5, "灰")):
        page = _parse_wiki_test_page(_wiki_parse_item_doc(rarity=raw), namespace=what_parse.WIKI_NS_ITEM)
        assert _wiki_parse_facts_of(page, "item.rarity")[0].value_text == label


def test_wiki_parse_item_rarity_outside_mapping_is_reported():
    page = _parse_wiki_test_page(_wiki_parse_item_doc(rarity=9), namespace=what_parse.WIKI_NS_ITEM)
    assert _wiki_parse_facts_of(page, "item.rarity") == []
    assert "unknown_panel_key" in _wiki_parse_note_codes(page)


def test_wiki_parse_item_icon_becomes_media_with_source_path():
    page = _parse_wiki_test_page(_wiki_parse_item_doc(), namespace=what_parse.WIKI_NS_ITEM)
    assert len(page.media) == 1
    media = page.media[0]
    assert media.source_path == "/icon"
    assert media.role == what_parse.ROLE_ICON
    assert media.equivalent_text == "奢豪风枪"
    assert media.role_status == what_parse.JUDGED


# ---------------------------------------------------------------- 10. 来源可回指


def test_wiki_parse_every_fact_source_path_is_resolvable():
    """每条事实的 source_path 都能按 JSON Pointer 回读原文。"""
    docs = [
        (_wiki_parse_traveler_doc(
            levelMap=_wiki_parse_panel_map(2),
            potentials=[_wiki_parse_potential("核心潜能", "可回指潜能", "艾蕾主控流派1", 2)],
        ), what_parse.WIKI_NS_TRAVELER),
        (_wiki_parse_sigil_doc(), what_parse.WIKI_NS_SIGIL),
        (_wiki_parse_item_doc(), what_parse.WIKI_NS_ITEM),
    ]
    for doc, namespace in docs:
        page = _parse_wiki_test_page(doc, namespace=namespace)
        assert page.facts
        for fact in page.facts:
            hit, value = what_parse.resolve_pointer(doc, fact.source_path)
            assert hit, f"{page.kind} 的 source_path 回读失败：{fact.source_path}"
            assert value is not None


def test_wiki_parse_media_and_chunk_source_paths_resolve():
    doc = _wiki_parse_item_doc()
    page = _parse_wiki_test_page(doc, namespace=what_parse.WIKI_NS_ITEM)
    for media in page.media:
        hit, value = what_parse.resolve_pointer(doc, media.source_path)
        assert hit and isinstance(value, str)


def test_wiki_parse_source_url_uses_revision_id():
    page = what_parse.parse_wiki_page(
        _wiki_parse_item_doc(), namespace=what_parse.WIKI_NS_ITEM, pageid=900, title="道具详情:x", revid=897
    )
    assert page.source_url == "https://www.xtlrwiki.cc/index.php?oldid=897"
    assert page.revid == 897
    assert page.raw_sha256 != ""


# ---------------------------------------------------------------- 11. API 响应入口


def _wiki_parse_api_payload(pages: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"batchcomplete": True, "query": {"pages": pages}}


def _wiki_parse_api_page(title: str, ns: int, pageid: int, revid: int, content: Any) -> Dict[str, Any]:
    return {
        "pageid": pageid,
        "ns": ns,
        "title": title,
        "revisions": [
            {
                "revid": revid,
                "timestamp": "2026-12-03T00:00:00Z",
                "slots": {"main": {"content": json.dumps(content, ensure_ascii=False)}},
            }
        ],
    }


def test_wiki_parse_api_response_parses_all_three_families():
    payload = _wiki_parse_api_payload(
        [
            _wiki_parse_api_page("旅人详情:艾蕾", 3000, 5, 1276, _wiki_parse_traveler_doc()),
            _wiki_parse_api_page("秘纹详情:泡沫", 3002, 274, 1255, _wiki_parse_sigil_doc()),
            _wiki_parse_api_page("道具详情:奢豪风枪", 3004, 897, 897, _wiki_parse_item_doc()),
        ]
    )
    pages = what_parse.parse_wiki_api_response(payload)
    assert [p.kind for p in pages] == ["traveler", "sigil", "item"]
    assert [p.status for p in pages] == [what_parse.STATUS_OK] * 3
    assert [p.revid for p in pages] == [1276, 1255, 897]


def test_wiki_parse_api_missing_revision_is_not_a_success():
    payload = _wiki_parse_api_payload(
        [
            {"pageid": 434, "ns": 3004, "title": "道具详情:冒险家的手抄百科"},
            {"pageid": 288, "ns": 3002, "title": "秘纹详情:晚霞", "revisions": []},
        ]
    )
    pages = what_parse.parse_wiki_api_response(payload)
    assert [p.status for p in pages] == [what_parse.STATUS_MISSING_REVISION] * 2
    assert all(p.facts == [] for p in pages)


def test_wiki_parse_api_bad_json_is_distinct_from_missing():
    page = {
        "pageid": 1,
        "ns": 3002,
        "title": "秘纹详情:坏页",
        "revisions": [{"revid": 9, "slots": {"main": {"content": "{not json"}}}],
    }
    pages = what_parse.parse_wiki_api_response(_wiki_parse_api_payload([page]))
    assert pages[0].status == what_parse.STATUS_BAD_JSON
    assert "bad_json" in _wiki_parse_note_codes(pages[0])


def test_wiki_parse_api_empty_content_is_its_own_status():
    page = {
        "pageid": 2,
        "ns": 3002,
        "title": "秘纹详情:空页",
        "revisions": [{"revid": 10, "slots": {"main": {"content": "   "}}}],
    }
    pages = what_parse.parse_wiki_api_response(_wiki_parse_api_payload([page]))
    assert pages[0].status == what_parse.STATUS_EMPTY


def test_wiki_parse_api_payload_without_query_is_rejected():
    with pytest.raises(ValueError):
        what_parse.parse_wiki_api_response({"batchcomplete": True})


def test_wiki_parse_stat_field_key_shared_between_sources():
    """同一套面板标签映射两个源都用，跨源才能对齐同一字段。"""
    assert what_parse.stat_field_key("攻击力") == "stat.attack"
    assert what_parse.stat_field_key("风系伤害") == "stat.element_damage.wind"


# ================================================================ Wiki 合库用例


def test_wiki_db_wiki_content_id_never_collides_with_gamekee_ids():
    """同一个数值的 pageid 与 content_id 各有各的身份，绝不串页。"""
    assert what_db.wiki_content_id(3000, 716432) != 716432
    assert what_db.wiki_content_id(3000, 716432) > 1_000_000_000
    # 三个命名空间同 pageid 也不同号
    ids = {what_db.wiki_content_id(ns, 5) for ns in (3000, 3002, 3004)}
    assert len(ids) == 3
    for cid, ns in zip(sorted(ids), (3000, 3002, 3004)):
        assert what_db.split_wiki_content_id(cid) == (ns, 5)
    # GameKee 整数 ID 不会被误判成 wiki 页
    for gamekee_id in (716432, 728992, 726575):
        assert what_db.is_wiki_content_id(gamekee_id) is False


def test_wiki_db_source_identity_keeps_both_rows_separate(tmp_path):
    """GameKee 的 1001 与 wiki pageid 1001 是两篇不同文章。"""
    gk = gk_article(1001, title="艾蕾")
    wiki = _parse_wiki_db_page(
        _wiki_db_traveler_doc(name="艾蕾副本"),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=1001,
        title="旅人详情:艾蕾副本",
    )
    db_path, conn = _wiki_db_build(tmp_path, [gk], [wiki])
    try:
        rows = conn.execute(
            "SELECT content_id, source, source_ns, source_key, external_id FROM article ORDER BY content_id"
        ).fetchall()
        assert len(rows) == 2
        by_source = {r["source"]: r for r in rows}
        gk_row = by_source[what_db.SOURCE_GAMEKEE]
        wiki_row = by_source[what_db.SOURCE_XTLRWIKI]
        assert gk_row["content_id"] == 1001
        assert wiki_row["content_id"] == what_db.wiki_content_id(3000, 1001)
        assert wiki_row["source_ns"] == "3000"
        assert wiki_row["source_key"] == "3000:1001"
        assert wiki_row["external_id"] == "139"
        # 出处各自指向自己的站点，不拿整数 ID 拼 GameKee 链接
        assert "gamekee.com" in gk_row["source_key"] or gk_row["source_key"] == "1001"
        url = conn.execute(
            "SELECT source_url FROM article WHERE source=?", (what_db.SOURCE_XTLRWIKI,)
        ).fetchone()["source_url"]
        assert url.startswith("https://www.xtlrwiki.cc/index.php")
        assert "oldid=7" in url
    finally:
        conn.close()


def test_wiki_db_unique_source_identity_index_rejects_duplicates(tmp_path):
    """同一来源同一 pageid 写两次必须撞唯一索引，不静默覆盖。"""
    wiki = _parse_wiki_db_page(
        _wiki_db_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER, pageid=42, title="旅人详情:艾蕾"
    )
    db_path, conn = _wiki_db_build(tmp_path, [], [wiki])
    try:
        with pytest.raises(Exception):
            conn.execute(
                "INSERT INTO article(content_id,source,source_ns,source_key,external_id,title,"
                "availability,source_url,entity_kind,entity_name,entity_name_src,archive_sha256,"
                "raw_sha256) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    what_db.wiki_content_id(3000, 43),
                    what_db.SOURCE_XTLRWIKI,
                    "3000",
                    "3000:42",
                    "1",
                    "重复",
                    "ok",
                    "https://example.invalid",
                    "traveler",
                    "重复",
                    "wiki_page",
                    "",
                    "",
                ),
            )
    finally:
        conn.rollback()
        conn.close()


# ---------------------------------------------------------------- 2. 全半角异格


def test_wiki_db_fullwidth_alias_binds_to_gamekee_entity(tmp_path):
    """GameKee 叫「尘沙(源初)」、wiki 写「尘沙（源初）」：归一后绑定到同一实体。

    全半角括号与空白先归一为同一匹配键，而 `尘沙` 与 `尘沙(源初)` 始终不同。
    """
    full = what_db.normalize_match_key("尘沙（源初）")
    half = what_db.normalize_match_key("尘沙(源初)")
    assert full == half == "尘沙(源初)"
    assert what_db.normalize_match_key("尘沙") != full
    assert what_db._alias_norm("尘 沙") == what_db._alias_norm("尘沙")
    gk = gk_article(728992, title="尘沙(源初)", entity_name="尘沙(源初)")
    wiki = _parse_wiki_db_page(
        _wiki_db_traveler_doc(game_id="999", name="尘沙（源初）"),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=11,
        title="旅人详情:尘沙（源初）",
    )
    db_path, conn = _wiki_db_build(tmp_path, [gk], [wiki])
    try:
        # wiki 页没有自建实体：它按归一后的完整规范名绑到了 GameKee 实体上
        entities = conn.execute("SELECT entity_id, canonical_name FROM entity").fetchall()
        assert len(entities) == 1, "全半角异格不该各建一个实体"
        gk_eid = entities[0]["entity_id"]
        # 两条别名（GameKee 的 canonical 与 wiki 的 title）都指向同一个实体
        norms = {
            r["alias_norm"]
            for r in conn.execute("SELECT alias_norm FROM alias WHERE entity_id=?", (gk_eid,))
        }
        assert "尘沙(源初)" in norms
        # 两源事实都写在这个实体上
        sources = {
            r["source"]
            for r in conn.execute("SELECT DISTINCT source FROM fact WHERE entity_id=?", (gk_eid,))
        }
        assert sources == {what_db.SOURCE_GAMEKEE, what_db.SOURCE_XTLRWIKI} or sources == {
            what_db.SOURCE_XTLRWIKI
        }
        wiki_cid = what_db.wiki_content_id(3000, 11)
        wiki_entity = conn.execute(
            "SELECT f.entity_id FROM fact f WHERE f.content_id=? LIMIT 1", (wiki_cid,)
        ).fetchone()
        assert wiki_entity is not None
        assert wiki_entity["entity_id"] == gk_eid
    finally:
        conn.close()


def test_wiki_db_bare_and_parenthesised_travelers_stay_separate(tmp_path):
    """`尘沙` 与 `尘沙（源初）` 同时存在时是两个实体，各自挂自己的面板事实。"""
    gk_bare = gk_article(700279, title="尘沙", entity_name="尘沙")
    wiki_bare = _parse_wiki_db_page(
        _wiki_db_traveler_doc(game_id="1", name="尘沙", hp_level90="1000"),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=21,
        title="旅人详情:尘沙",
    )
    gk_origin = gk_article(728992, title="尘沙(源初)", entity_name="尘沙(源初)")
    wiki_origin = _parse_wiki_db_page(
        _wiki_db_traveler_doc(game_id="2", name="尘沙（源初）", hp_level90="2000"),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=22,
        title="旅人详情:尘沙（源初）",
    )
    db_path, conn = _wiki_db_build(tmp_path, [gk_bare, gk_origin], [wiki_bare, wiki_origin])
    try:
        bare_eid = conn.execute(
            "SELECT entity_id FROM entity WHERE content_id=?", (700279,)
        ).fetchone()["entity_id"]
        origin_eid = conn.execute(
            "SELECT entity_id FROM entity WHERE content_id=?", (728992,)
        ).fetchone()["entity_id"]
        assert bare_eid != origin_eid
        # 同值双出处：wiki 与 GameKee 面板都到 level:90，事实仍分开挂
        bare_hp = conn.execute(
            "SELECT value_text FROM fact WHERE entity_id=? AND field_key='stat.hp' AND qualifier='level:90'",
            (bare_eid,),
        ).fetchall()
        origin_hp = conn.execute(
            "SELECT value_text FROM fact WHERE entity_id=? AND field_key='stat.hp' AND qualifier='level:90'",
            (origin_eid,),
        ).fetchall()
        assert [r["value_text"] for r in bare_hp] == ["1000"]
        assert [r["value_text"] for r in origin_hp] == ["2000"]
    finally:
        conn.close()


# ---------------------------------------------------------------- 3. 同名不同类


def test_wiki_db_same_name_different_kind_does_not_merge(tmp_path):
    """旅人与道具同叫一个名字：实体类型参与匹配，绝不自动合并。"""
    gk = gk_article(1100, title="欢心爱烛", entity_kind="traveler", entity_name="欢心爱烛")
    wiki_item = _parse_wiki_db_page(
        _wiki_db_item_doc(game_id="33011", name="欢心爱烛"),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=31,
        title="道具详情:欢心爱烛",
    )
    db_path, conn = _wiki_db_build(tmp_path, [gk], [wiki_item])
    try:
        gk_eid = conn.execute(
            "SELECT entity_id, kind FROM entity WHERE content_id=?", (1100,)
        ).fetchone()
        item_cid = what_db.wiki_content_id(3004, 31)
        item_eid = conn.execute(
            "SELECT entity_id, kind FROM entity WHERE content_id=?", (item_cid,)
        ).fetchone()
        assert gk_eid["kind"] == "traveler"
        assert item_eid["kind"] == "item"
        assert gk_eid["entity_id"] != item_eid["entity_id"]
    finally:
        conn.close()


def test_wiki_db_same_name_same_kind_multiple_hits_blocks_build(tmp_path):
    """同名同类型在 GameKee 里有两个实体：身份未决，直接拦住建库。"""
    a = gk_article(1201, title="琥珀", entity_kind="traveler", entity_name="琥珀")
    b = gk_article(1202, title="琥珀", entity_kind="traveler", entity_name="琥珀")
    wiki = _parse_wiki_db_page(
        _wiki_db_traveler_doc(game_id="77", name="琥珀"),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=41,
        title="旅人详情:琥珀",
    )
    db_path = tmp_path / "ambiguous.sqlite3"
    with pytest.raises(what_db.IdentityAmbiguityError) as raised:
        what_db.build_from_articles(db_path, [a, b], wiki_pages=[wiki])
    assert raised.value.ambiguities
    assert not db_path.exists(), "未决主体映射不能留下半成品库"


# ---------------------------------------------------------------- 4. 同值双出处


def test_wiki_db_same_value_two_sources_share_one_fact(tmp_path):
    """两源同值：一条事实挂两处出处，投影来源取 xtlrwiki（优先级更高）。"""
    gk = gk_article(
        1001,
        title="艾蕾",
        facts=[gk_fact("birthday", "3月21日", extra={"label": "生日"})],
    )
    wiki = _parse_wiki_db_page(
        _wiki_db_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER, pageid=51, title="旅人详情:艾蕾"
    )
    db_path, conn = _wiki_db_build(tmp_path, [gk], [wiki])
    try:
        rows = conn.execute(
            "SELECT fact_id, entity_id, source, content_id, value_text FROM fact"
            " WHERE field_key='birthday'"
        ).fetchall()
        assert len(rows) == 1, "同值不能产生第二条事实"
        fact = rows[0]
        assert fact["value_text"] == "3月21日"
        wiki_cid = what_db.wiki_content_id(3000, 51)
        assert fact["source"] == what_db.SOURCE_XTLRWIKI
        assert fact["content_id"] == wiki_cid
        evidences = conn.execute(
            "SELECT source, content_id, is_primary FROM source_evidence WHERE fact_id=? ORDER BY evidence_id",
            (fact["fact_id"],),
        ).fetchall()
        assert {e["source"] for e in evidences} == {what_db.SOURCE_GAMEKEE, what_db.SOURCE_XTLRWIKI}
        primaries = [e for e in evidences if e["is_primary"] == 1]
        assert len(primaries) == 1
        assert primaries[0]["source"] == what_db.SOURCE_XTLRWIKI
    finally:
        conn.close()


# ---------------------------------------------------------------- 5. 冲突单值


def test_wiki_db_conflicting_value_keeps_only_wiki_value(tmp_path):
    """同口径相悖：对外只有 xtlrwiki 值，GameKee 原文与原因进 source_conflict。"""
    gk = gk_article(1001, title="艾蕾", facts=[gk_fact("stat.attack", "1111", qualifier="level:90")])
    wiki = _parse_wiki_db_page(
        _wiki_db_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER, pageid=61, title="旅人详情:艾蕾"
    )
    db_path, conn = _wiki_db_build(tmp_path, [gk], [wiki])
    try:
        rows = conn.execute(
            "SELECT fact_id, source, value_text FROM fact"
            " WHERE field_key='stat.attack' AND qualifier='level:90'"
        ).fetchall()
        assert len(rows) == 1, "冲突只能留一条对外值"
        assert rows[0]["source"] == what_db.SOURCE_XTLRWIKI
        assert rows[0]["value_text"] == "999"
        conflicts = conn.execute(
            "SELECT loser_source, loser_content_id, loser_value_text, loser_source_path, reason"
            " FROM source_conflict"
        ).fetchall()
        assert len(conflicts) == 1
        loser = conflicts[0]
        assert loser["loser_source"] == what_db.SOURCE_GAMEKEE
        assert loser["loser_content_id"] == 1001
        assert loser["loser_value_text"] == "1111"
        assert loser["loser_source_path"]
        assert "xtlrwiki" in loser["reason"]
        # 被覆盖的出处标 revoked，普通投影不会把它当主出处
        revoked = conn.execute(
            "SELECT COUNT(*) FROM source_evidence WHERE fact_id=? AND revoked=1",
            (rows[0]["fact_id"],),
        ).fetchone()[0]
        assert revoked == 1
    finally:
        conn.close()


def test_wiki_db_conflict_does_not_leak_gamekee_value_into_fts(tmp_path):
    """被覆盖的 GameKee 事实值不得出现在对外投影里。"""
    gk = gk_article(
        1002,
        title="优叶",
        facts=[gk_fact("stat.attack", "被覆盖的旧值XYZ", qualifier="level:90")],
        chunks=[what_parse.Chunk("/body", "面板", "被覆盖的旧值XYZ", "paragraph")],
    )
    wiki = _parse_wiki_db_page(
        _wiki_db_traveler_doc(name="优叶"), namespace=what_parse.WIKI_NS_TRAVELER, pageid=62, title="旅人详情:优叶"
    )
    db_path, conn = _wiki_db_build(tmp_path, [gk], [wiki])
    try:
        facts = conn.execute(
            "SELECT value_text, source FROM fact WHERE field_key='stat.attack' AND qualifier='level:90'"
        ).fetchall()
        assert [f["value_text"] for f in facts] == ["999"]
        assert {f["source"] for f in facts} == {what_db.SOURCE_XTLRWIKI}
        # 被覆盖的值只出现在诊断表里
        diag = conn.execute(
            "SELECT COUNT(*) FROM source_conflict WHERE loser_value_text LIKE '%旧值XYZ%'"
        ).fetchone()[0]
        assert diag == 1
        # 顶层 wiki 事实表里再没有这个值
        assert conn.execute(
            "SELECT COUNT(*) FROM fact WHERE value_text LIKE '%旧值XYZ%'"
        ).fetchone()[0] == 0
    finally:
        conn.close()


# ---------------------------------------------------------------- 6. 礼物


def _wiki_db_gift_pages(*, item_ids: Sequence[str] = ("33011", "33012", "33013")) -> Tuple[Any, List[Any], List[Any]]:
    """旅人喜欢多个具体道具 + 对应道具页（正式名与 ID 一一对应）。"""
    item_names = {"33011": "轻巧风枪", "33012": "精致风枪", "33013": "奢豪风枪"}
    prefer = [
        {"id": iid, "name": "风枪", "rarity": 1, "icon": f"{iid}.png"}
        for iid in item_ids
    ]
    traveler = _parse_wiki_db_page(
        _wiki_db_traveler_doc(name="乙叶", gifts={"prefer": prefer, "hate": []}),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=71,
        title="旅人详情:乙叶",
    )
    items = [
        _parse_wiki_db_page(
            _wiki_db_item_doc(game_id=iid, name=item_names[iid]),
            namespace=what_parse.WIKI_NS_ITEM,
            pageid=600 + idx,
            title=f"道具详情:{item_names[iid]}",
        )
        for idx, iid in enumerate(item_ids)
    ]
    return traveler, items, [item_names[iid] for iid in item_ids]


def test_wiki_db_gift_relation_becomes_fact_with_official_item_name(tmp_path):
    """礼物按 ID 关联：字段是 gift.prefer，限定符 item:<ID>，值取道具页正式名。"""
    traveler, items, names = _wiki_db_gift_pages()
    db_path, conn = _wiki_db_build(tmp_path, [], [traveler, *items])
    try:
        facts = conn.execute(
            "SELECT qualifier, value_text, source, content_id FROM fact"
            " WHERE field_key='gift.prefer' ORDER BY qualifier"
        ).fetchall()
        assert [f["value_text"] for f in facts] == names
        assert [f["qualifier"] for f in facts] == ["item:33011", "item:33012", "item:33013"]
        # 出处指向旅人详情页，不是道具页
        traveler_cid = what_db.wiki_content_id(3000, 71)
        assert {f["content_id"] for f in facts} == {traveler_cid}
        assert {f["source"] for f in facts} == {what_db.SOURCE_XTLRWIKI}
        # 反向：按道具查同一批事实，不需要反向事实
        for iid, name in zip(("33011", "33012", "33013"), names):
            hit = conn.execute(
                "SELECT traveler_cid, item_id, item_name, status FROM gift_relation WHERE item_id=?",
                (iid,),
            ).fetchall()
            assert len(hit) == 1
            assert hit[0]["status"] == "linked"
            assert hit[0]["item_name"] == name
            assert hit[0]["traveler_cid"] == traveler_cid
    finally:
        conn.close()


def test_wiki_db_gift_hate_and_prefer_are_distinct_fields(tmp_path):
    """喜好与讨厌落在不同字段，不合并成一条。"""
    item = _parse_wiki_db_page(
        _wiki_db_item_doc(game_id="33021", name="明日新星"),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=700,
        title="道具详情:明日新星",
    )
    traveler = _parse_wiki_db_page(
        _wiki_db_traveler_doc(
            name="艾蕾",
            gifts={
                "prefer": [{"id": "33021", "name": "明日", "rarity": 2, "icon": "a.png"}],
                "hate": [{"id": "33021", "name": "明日", "rarity": 2, "icon": "a.png"}],
            },
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=72,
        title="旅人详情:艾蕾",
    )
    db_path, conn = _wiki_db_build(tmp_path, [], [traveler, item])
    try:
        prefer = conn.execute(
            "SELECT value_text FROM fact WHERE field_key='gift.prefer'"
        ).fetchall()
        hate = conn.execute("SELECT value_text FROM fact WHERE field_key='gift.hate'").fetchall()
        assert [r["value_text"] for r in prefer] == ["明日新星"]
        assert [r["value_text"] for r in hate] == ["明日新星"]
    finally:
        conn.close()


def test_wiki_db_missing_item_page_blocks_build(tmp_path):
    """礼物 ID 在道具页里找不到：拦在建库侧，不产出不完整的礼物事实。"""
    traveler = _parse_wiki_db_page(
        _wiki_db_traveler_doc(
            name="乙叶",
            gifts={"prefer": [{"id": "33011", "name": "风枪", "rarity": 1}], "hate": []},
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=73,
        title="旅人详情:乙叶",
    )
    db_path = tmp_path / "nopage.sqlite3"
    with pytest.raises(what_db.GiftLinkError) as raised:
        what_db.build_from_articles(db_path, [], wiki_pages=[traveler])
    unresolved = raised.value.unresolved
    assert len(unresolved) == 1
    assert unresolved[0]["item_id"] == "33011"
    assert unresolved[0]["status"] == "item_missing"
    assert not db_path.exists()


def test_wiki_db_ambiguous_item_id_blocks_build(tmp_path):
    """同一个道具 ID 命中两页：无法唯一关联，同样拦住建库。"""
    traveler = _parse_wiki_db_page(
        _wiki_db_traveler_doc(
            name="乙叶",
            gifts={"prefer": [{"id": "33011", "name": "风枪", "rarity": 1}], "hate": []},
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=74,
        title="旅人详情:乙叶",
    )
    dup_a = _parse_wiki_db_page(
        _wiki_db_item_doc(game_id="33011", name="轻巧风枪"),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=801,
        title="道具详情:轻巧风枪",
    )
    dup_b = _parse_wiki_db_page(
        _wiki_db_item_doc(game_id="33011", name="同图不同物"),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=802,
        title="道具详情:同图不同物",
    )
    db_path = tmp_path / "dupitem.sqlite3"
    with pytest.raises(what_db.GiftLinkError) as raised:
        what_db.build_from_articles(db_path, [], wiki_pages=[traveler, dup_a, dup_b])
    assert raised.value.unresolved[0]["status"] == "item_ambiguous"
    assert not db_path.exists()


def test_wiki_db_gift_category_never_becomes_user_visible_text(tmp_path):
    """礼物类别不进 fact 值、不进 rag_chunk 正文，只在 internal_note。"""
    traveler, items, names = _wiki_db_gift_pages()
    db_path, conn = _wiki_db_build(tmp_path, [], [traveler, *items])
    try:
        # 事实只带道具正式名，类别词不是事实值。
        gift_facts = [
            r["value_text"]
            for r in conn.execute("SELECT value_text FROM fact WHERE field_key LIKE 'gift.%'")
        ]
        # SQL 不承诺返回顺序：按排序后逐项比较，排序保留重复项，不用 set。
        assert sorted(gift_facts) == sorted(names)
        fts_bodies = [r["body"] for r in conn.execute("SELECT body FROM rag_chunk")]
        for body in fts_bodies:
            assert "风枪" not in body or "奢豪风枪" in body, "类别裸词不得单独出现在召回正文"
        chunks = [r["body"] for r in conn.execute("SELECT body FROM chunk")]
        for body in chunks:
            assert "类别" not in body
        # 类别确实被记录在诊断层
        notes = conn.execute(
            "SELECT code, detail_json FROM internal_note WHERE code='gift_category'"
        ).fetchall()
        assert len(notes) == len(names)
        assert any("风枪" in n["detail_json"] for n in notes), "类别只留在内部诊断里"
    finally:
        conn.close()


# ---------------------------------------------------------------- 7. 心钥去重


def test_wiki_db_heart_key_text_enters_general_recall_once(tmp_path):
    """心钥文本与道具风味文本重合：通用检索只有一份，两个入口都还在。"""
    shared_text = "贴耳聆听，似乎能听到猫叫的声音。"
    item = _parse_wiki_db_page(
        _wiki_db_item_doc(game_id="33041", name="猫铃铛", desc="用于赠礼，可提升旅人2000点默契。", literary=shared_text),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=900,
        title="道具详情:猫铃铛",
    )
    heart_key = gk_article(
        726575,
        title="各角色心钥文本整理",
        entity_kind="article",
        entity_name="各角色心钥文本整理",
        chunks=[what_parse.Chunk("/heartkey/0", "琥珀", shared_text, "paragraph")],
    )
    db_path, conn = _wiki_db_build(tmp_path, [heart_key], [item])
    try:
        # 通用检索（不含心钥池）里这段正文只出现一次
        general = conn.execute(
            "SELECT rc.chunk_id, rc.body, rd.doc_kind FROM rag_chunk rc"
            " JOIN rag_doc rd ON rd.doc_id = rc.doc_id"
            " WHERE rd.doc_kind != 'heart_key_doc' AND rc.body LIKE ?",
            (f"%{shared_text}%",),
        ).fetchall()
        assert len(general) == 1, f"通用召回出现 {len(general)} 份重合正文"
        assert general[0]["doc_kind"] == "wiki_item_card"
        # 按道具查：道具文档可检索
        assert conn.execute(
            "SELECT COUNT(*) FROM rag_doc WHERE doc_key=?", (f"wiki:item:{what_db.wiki_content_id(3004, 900)}",)
        ).fetchone()[0] == 1
        # 按旅人查心钥：心钥文档仍在，只在问「心钥」时开放
        heart_doc = conn.execute(
            "SELECT doc_id FROM rag_doc WHERE doc_kind='heart_key_doc'"
        ).fetchall()
        assert len(heart_doc) == 1
        # 心钥池之外的所有召回块 chunk_hash 唯一（跨源同文不重复建块）
        general_hashes = [
            r["chunk_hash"]
            for r in conn.execute(
                "SELECT rc.chunk_hash FROM rag_chunk rc JOIN rag_doc rd ON rd.doc_id=rc.doc_id"
                " WHERE rd.doc_kind != 'heart_key_doc'"
            )
        ]
        assert len(general_hashes) == len(set(general_hashes))
    finally:
        conn.close()


# ---------------------------------------------------------------- 8. FTS 不泄露


def test_wiki_db_dating_text_never_enters_published_library(tmp_path):
    """过期邀约不产事实/块/词条，也不随原始正文进发布库。"""
    dated = _parse_wiki_db_page(
        _wiki_db_traveler_doc(
            dating=[
                {"id": "1", "title": "秘密邀约标题DATINGTOKEN", "content": "邀约正文DATINGTOKEN"},
            ]
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=1000,
        title="旅人详情:艾蕾",
    )
    db_path, conn = _wiki_db_build(tmp_path, [], [dated])
    try:
        # 事实/块/词条都没有 dating 内容
        for table, column in (("fact", "value_text"), ("chunk", "body"), ("term", "meaning_text")):
            hits = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {column} LIKE '%DATINGTOKEN%'"
            ).fetchone()[0]
            assert hits == 0, f"{table}.{column} 夹带了 dating 原文"
        # raw_json 只留哈希，原文不写库
        raw = conn.execute(
            "SELECT raw_sha256, archive_sha256, raw_gzip FROM article WHERE source=?",
            (what_db.SOURCE_XTLRWIKI,),
        ).fetchone()
        assert raw["raw_gzip"] is None
        assert raw["raw_sha256"]
        assert raw["archive_sha256"]
    finally:
        conn.close()


def test_wiki_db_archive_hash_differs_from_clean_body_hash(tmp_path):
    """归档哈希（原文，含色标/dating）≠ 净化后正文哈希。"""
    doc = _wiki_db_traveler_doc(
        dating=[{"id": "1", "title": "邀约", "content": "内容"}],
    )
    page = _parse_wiki_db_page(doc, namespace=what_parse.WIKI_NS_TRAVELER, pageid=1001, title="旅人详情:艾蕾")
    db_path, conn = _wiki_db_build(tmp_path, [], [page])
    try:
        row = conn.execute(
            "SELECT raw_sha256, archive_sha256 FROM article WHERE source=?",
            (what_db.SOURCE_XTLRWIKI,),
        ).fetchone()
        assert row["raw_sha256"] == page.raw_sha256
        assert row["archive_sha256"] == what_db._wiki_archive_sha256(page)
        # 事实与块里没有色标
        for r in conn.execute("SELECT value_text FROM fact"):
            assert "<color" not in r["value_text"]
        for r in conn.execute("SELECT body FROM chunk"):
            assert "<color" not in r["body"]
    finally:
        conn.close()


def test_wiki_db_fts_index_covers_both_sources(tmp_path):
    """chunk_fts 与 rag_fts 都能召回两源文本。"""
    gk = gk_article(
        1001,
        title="艾蕾",
        chunks=[what_parse.Chunk("/body", "档案", "GameKee 独占的长档案段落内容", "paragraph")],
    )
    wiki = _parse_wiki_db_page(
        _wiki_db_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER, pageid=1002, title="旅人详情:艾蕾"
    )
    db_path, conn = _wiki_db_build(tmp_path, [gk], [wiki])
    try:
        gk_hit = conn.execute(
            "SELECT COUNT(*) FROM chunk_fts WHERE chunk_fts MATCH ?",
            (what_db.fts_query("长档案段落"),),
        ).fetchone()[0]
        assert gk_hit >= 1
        wiki_hit = conn.execute(
            "SELECT COUNT(*) FROM chunk WHERE source=? AND block_kind='traveler-ability'",
            (what_db.SOURCE_XTLRWIKI,),
        ).fetchone()[0]
        assert wiki_hit == 1
        rag_sources = {
            r["source"] for r in conn.execute("SELECT DISTINCT source FROM rag_doc")
        }
        assert rag_sources, "两源都要进 rag_doc"
    finally:
        conn.close()


# ---------------------------------------------------------------- 9. 材料字段不进发布库


def test_wiki_db_material_fields_never_enter_published_library(tmp_path):
    """材料数组只随原文留档：四类专用事实与材料文本块都不进发布库。

    旅人突破材料 / 能力升级材料整条线已砍掉；礼物关联与道具用途照旧入库。
    """
    item = _parse_wiki_db_page(
        _wiki_db_item_doc(game_id="33033", name="奢豪风枪"),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=1201,
        title="道具详情:奢豪风枪",
    )
    doc = _wiki_db_traveler_doc(
        name="艾蕾",
        gifts={
            "prefer": [{"id": "33033", "name": "风枪", "rarity": 1, "icon": "i.png"}],
            "hate": [],
        },
    )
    doc["advanceMaterials"] = [
        {
            "advanceLvl": 1,
            "goldQty": 7900,
            "items": [
                {"tid": 20071, "name": "材料标记MATERIALTOKEN", "qty": 5, "rarity": 4, "icon": ""}
            ],
        }
    ]
    doc["skillUpgradeMaterials"] = [
        {
            "advanceNum": 1,
            "goldQty": 13300,
            "items": [
                {"tid": 32001, "name": "材料标记MATERIALTOKEN", "qty": 6, "rarity": 4, "icon": ""}
            ],
        }
    ]
    traveler = _parse_wiki_db_page(
        doc, namespace=what_parse.WIKI_NS_TRAVELER, pageid=1202, title="旅人详情:艾蕾"
    )
    db_path, conn = _wiki_db_build(tmp_path, [], [traveler, item])
    try:
        material_fields = (
            "traveler.advance_material",
            "traveler.advance_gold",
            "traveler.skill_upgrade_material",
            "traveler.skill_upgrade_gold",
        )
        placeholders = ",".join("?" * len(material_fields))
        assert conn.execute(
            f"SELECT COUNT(*) FROM fact WHERE field_key IN ({placeholders})",
            material_fields,
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM chunk WHERE block_kind='traveler-material'"
        ).fetchone()[0] == 0
        for table, column in (
            ("fact", "value_text"),
            ("chunk", "body"),
            ("rag_chunk", "body"),
            ("term", "meaning_text"),
        ):
            assert conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {column} LIKE '%MATERIALTOKEN%'"
            ).fetchone()[0] == 0, f"{table}.{column} 夹带了材料文本"
        # 道具用途与礼物照旧入库
        assert [
            row["value_text"]
            for row in conn.execute("SELECT value_text FROM fact WHERE field_key='item.desc'")
        ] == ["用于赠礼，可提升旅人2000点默契。"]
        assert [
            row["value_text"]
            for row in conn.execute("SELECT value_text FROM fact WHERE field_key='gift.prefer'")
        ] == ["奢豪风枪"]
    finally:
        conn.close()


# ---------------------------------------------------------------- 10. 库整体契约


def test_wiki_db_schema_version_and_published_surface(tmp_path):
    """库版本、三层表与 FTS5 索引都齐备。"""
    traveler, items, _ = _wiki_db_gift_pages()
    db_path = tmp_path / "surface.sqlite3"
    what_db.build_from_articles(db_path, [], wiki_pages=[traveler, *items])
    # FTS5 的 integrity-check 是写操作，必须用可写连接做
    conn = what_db.open_db(str(db_path))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == what_db.SCHEMA_VERSION
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")
        }
        for required in (
            "article",
            "entity",
            "alias",
            "fact",
            "source_evidence",
            "source_conflict",
            "internal_note",
            "gift_relation",
            "identity_ambiguity",
            "chunk",
            "chunk_fts",
            "rag_doc",
            "rag_chunk",
            "rag_fts",
        ):
            assert required in tables, f"缺表 {required}"
        conn.execute("INSERT INTO chunk_fts(chunk_fts) VALUES('integrity-check')")
        conn.execute("INSERT INTO rag_fts(rag_fts) VALUES('integrity-check')")
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # 礼物表只有已关联记录，没有拒绝行
        assert conn.execute(
            "SELECT COUNT(*) FROM gift_relation WHERE status != 'linked'"
        ).fetchone()[0] == 0
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        conn.close()


def test_wiki_db_db_summary_reports_both_sources(tmp_path):
    """统计口径同时给出两源分布，便于发布前核对。"""
    traveler, items, _ = _wiki_db_gift_pages()
    db_path, conn = _wiki_db_build(tmp_path, [], [traveler, *items])
    try:
        summary = what_db.db_summary(conn)
        assert summary["by_source"][what_db.SOURCE_XTLRWIKI] == 1 + len(items)
        assert summary["facts_by_source"][what_db.SOURCE_XTLRWIKI] >= 1
        assert summary["gift_relations"] == 3
        assert summary["identity_ambiguities"] == 0
        assert summary["source_conflicts"] == 0
    finally:
        conn.close()


def test_wiki_db_ragged_input_does_not_leave_partial_db(tmp_path):
    """建库中途失败必须删除半成品文件。"""
    traveler = _parse_wiki_db_page(
        _wiki_db_traveler_doc(
            name="乙叶",
            gifts={"prefer": [{"id": "99999", "name": "缺失", "rarity": 1}], "hate": []},
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=1003,
        title="旅人详情:乙叶",
    )
    db_path = tmp_path / "fail.sqlite3"
    with pytest.raises(what_db.GiftLinkError):
        what_db.build_from_articles(db_path, [], wiki_pages=[traveler])
    assert not db_path.exists()
    assert not (tmp_path / "fail.sqlite3-journal").exists()


# ---------------------------------------------------------------- 11. P1 快照接线


def _wiki_db_write_snapshot(root: Path) -> Path:
    """写一份生产两族快照（manifest + 正文文件），形状与采集器一致。"""
    import hashlib

    pages_dir = root / "pages" / "ns3000"
    pages_dir.mkdir(parents=True, exist_ok=True)
    items: List[Dict[str, Any]] = []
    cases: List[Tuple[int, int, str, Dict[str, Any]]] = [
        (3000, 5001, "旅人详情:艾蕾", _wiki_db_traveler_doc()),
        (3004, 5002, "道具详情:奢豪风枪", _wiki_db_item_doc(game_id="33033", name="奢豪风枪")),
    ]
    ns_totals: Dict[int, int] = {}
    for ns, pageid, title, doc in cases:
        body = json.dumps(doc, ensure_ascii=False)
        path = root / "pages" / f"ns{ns}" / f"{pageid}.r{100 + pageid}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = body.encode("utf-8")
        path.write_bytes(raw)
        ns_totals[ns] = ns_totals.get(ns, 0) + 1
        items.append(
            {
                "ns": ns,
                "pageid": pageid,
                "title": title,
                "revid": 100 + pageid,
                "rev_timestamp": "2026-12-03T00:00:00Z",
                "body_sha256": hashlib.sha256(raw).hexdigest(),
                "body_bytes": len(raw),
                "body_path": str(path.relative_to(root)).replace("\\", "/"),
                "fetched_at": "2026-12-03T00:00:00+08:00",
            }
        )
    manifest = {
        "schema": "what-wiki-snapshot/1",
        "source": "xtlrwiki",
        "source_policy": what_source_policy.SOURCE_POLICY,
        "api_base": "https://www.xtlrwiki.cc/api.php",
        "generated_at": "2026-12-03T00:00:00+08:00",
        "partial": False,
        "namespaces": [
            {"ns": ns, "label": "", "removed": [], "scanned": n} for ns, n in sorted(ns_totals.items())
        ],
        "totals": {"pages": len(items), "reused": 0, "fetched": len(items), "removed": 0},
        "anomalies": [],
        "pages": items,
    }
    (root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return root


def test_wiki_db_curated_anchor_overrides_name_mismatch(tmp_path):
    """命名差异较大的页面靠连接配置里的核验锚定绑定，不靠名字相似。"""
    gk = gk_article(713800, title="薇洛(盛夏)", entity_name="薇洛(盛夏)")
    wiki = _parse_wiki_db_page(
        _wiki_db_traveler_doc(game_id="888", name="薇洛"),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=1276,
        title="旅人详情:薇洛",
    )
    conn_cfg = {
        "special_pages": {},
        "wiki_entity_links": [
            {"kind": "traveler", "wiki": "3000:1276", "gamekee_content_ids": [713800]}
        ],
    }
    db_path = tmp_path / "anchor.sqlite3"
    what_db.build_from_articles(db_path, [gk], wiki_pages=[wiki], connections=conn_cfg)
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        entities = conn.execute("SELECT entity_id, canonical_name FROM entity").fetchall()
        assert len(entities) == 1, "锚定命中就不该再自建一个 wiki 实体"
        assert entities[0]["canonical_name"] == "薇洛(盛夏)"
        wiki_cid = what_db.wiki_content_id(3000, 1276)
        owner = conn.execute(
            "SELECT DISTINCT entity_id FROM fact WHERE content_id=?", (wiki_cid,)
        ).fetchall()
        assert [r["entity_id"] for r in owner] == [entities[0]["entity_id"]]
    finally:
        conn.close()


def test_wiki_db_anchor_is_scoped_by_kind(tmp_path):
    """同名锚定只对声明的那一类生效，不会把旅人页错绑到同名道具上。"""
    gk_traveler = gk_article(1500, title="欢心爱烛", entity_kind="traveler", entity_name="欢心爱烛")
    wiki_item = _parse_wiki_db_page(
        _wiki_db_item_doc(game_id="33011", name="欢心爱烛"),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=1276,
        title="道具详情:欢心爱烛",
    )
    conn_cfg = {
        "special_pages": {},
        # 锚定的是「旅人 ns3000:1276」，不覆盖道具 ns3004:1276
        "wiki_entity_links": [
            {"kind": "traveler", "wiki": "3000:1276", "gamekee_content_ids": [1500]}
        ],
    }
    db_path = tmp_path / "kind.sqlite3"
    what_db.build_from_articles(db_path, [gk_traveler], wiki_pages=[wiki_item], connections=conn_cfg)
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        item_cid = what_db.wiki_content_id(3004, 1276)
        item_eid = conn.execute(
            "SELECT entity_id FROM entity WHERE content_id=?", (item_cid,)
        ).fetchone()["entity_id"]
        traveler_eid = conn.execute(
            "SELECT entity_id FROM entity WHERE content_id=?", (1500,)
        ).fetchone()["entity_id"]
        assert item_eid != traveler_eid
        assert conn.execute(
            "SELECT kind FROM entity WHERE entity_id=?", (item_eid,)
        ).fetchone()["kind"] == "item"
    finally:
        conn.close()


def test_wiki_db_provenance_reports_real_wiki_url(tmp_path):
    """引用要带实际 source_url：wiki 内部 ID 不套 GameKee 模板。"""
    page = _parse_wiki_db_page(
        _wiki_db_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER, pageid=1301, title="旅人详情:艾蕾", revid=999
    )
    db_path, conn = _wiki_db_build(tmp_path, [], [page])
    try:
        fact_id = conn.execute(
            "SELECT fact_id FROM fact WHERE field_key='birthday'"
        ).fetchone()["fact_id"]
        prov = what_db.fact_provenance(conn, fact_id)
        assert len(prov) == 1
        assert prov[0]["source"] == what_db.SOURCE_XTLRWIKI
        assert prov[0]["source_url"] == "https://www.xtlrwiki.cc/index.php?oldid=999"
        assert prov[0]["revid"] == 999
        assert prov[0]["is_primary"] == 1
        assert prov[0]["title"] == "旅人详情:艾蕾"
        # 同一 URL 直接从事实投影来源取也一样
        cid = conn.execute("SELECT content_id FROM fact WHERE fact_id=?", (fact_id,)).fetchone()[0]
        assert what_db.primary_source_url(conn, cid) == prov[0]["source_url"]
        assert "gamekee" not in prov[0]["source_url"]
        # 引用前缀从来源取，不写死 GameKee
        assert what_db.citation_label(conn, cid) == "xtlrwiki"
    finally:
        conn.close()


def test_wiki_db_provenance_lists_both_sources_for_shared_fact(tmp_path):
    """同值双出处的事实，provenance 要能同时给出两边 URL。"""
    gk = gk_article(1001, title="艾蕾", facts=[gk_fact("birthday", "3月21日")])
    wiki = _parse_wiki_db_page(
        _wiki_db_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER, pageid=1302, title="旅人详情:艾蕾", revid=7
    )
    db_path, conn = _wiki_db_build(tmp_path, [gk], [wiki])
    try:
        fact_id = conn.execute(
            "SELECT fact_id FROM fact WHERE field_key='birthday'"
        ).fetchone()["fact_id"]
        prov = what_db.fact_provenance(conn, fact_id)
        assert len(prov) == 2
        urls = {p["source"]: p["source_url"] for p in prov}
        assert urls[what_db.SOURCE_XTLRWIKI].startswith("https://www.xtlrwiki.cc/")
        assert urls[what_db.SOURCE_GAMEKEE].startswith("https://www.gamekee.com/")
        # 主出处是 wiki
        assert [p["source"] for p in prov if p["is_primary"] == 1] == [what_db.SOURCE_XTLRWIKI]
    finally:
        conn.close()


def test_wiki_db_snapshot_to_sqlite_e2e(tmp_path):
    """P1 两族快照 → P2 解析 → P3 建库：一条命令能产出可读 SQLite/FTS5 库。"""
    snap_root = _wiki_db_write_snapshot(tmp_path / "snap")
    pages = what_db.load_wiki_pages_from_snapshot(snap_root)
    assert len(pages) == 2
    assert {p.kind for p in pages} == {"traveler", "item"}
    assert all(p.status == what_parse.STATUS_OK for p in pages)

    db_path = tmp_path / "e2e.sqlite3"
    stats = what_db.build_from_articles(db_path, [], wiki_pages=pages)
    assert stats.source_counts[what_db.SOURCE_XTLRWIKI] == 2

    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        # 活动两族各自的实体与事实都在（不含已弃用的 wiki sigil）
        kinds = {
            r["kind"] for r in conn.execute("SELECT DISTINCT kind FROM entity")
        }
        assert kinds == {"traveler", "item"}
        # 旅人面板事实：1 与 90 两档都在，且带 level 限定符
        hp = conn.execute(
            "SELECT f.qualifier FROM fact f JOIN entity e ON e.entity_id = f.entity_id"
            " WHERE f.field_key='stat.hp' AND e.kind='traveler' ORDER BY f.qualifier"
        ).fetchall()
        assert [r["qualifier"] for r in hp] == ["level:1", "level:90"]
        # 来源 URL 用实际 oldid 链接，不是内部 ID 拼 GameKee
        urls = {
            r["source_url"] for r in conn.execute("SELECT source_url FROM article")
        }
        assert all(u.startswith("https://www.xtlrwiki.cc/index.php?oldid=") for u in urls)
        # 全文检索可用
        hit = conn.execute(
            "SELECT COUNT(*) FROM chunk_fts WHERE chunk_fts MATCH ?",
            (what_db.fts_query("默契"),),
        ).fetchone()[0]
        assert hit >= 1
        # 无未决主体映射、无冲突
        assert conn.execute("SELECT COUNT(*) FROM identity_ambiguity").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM source_conflict").fetchone()[0] == 0
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def test_wiki_db_snapshot_bad_json_records_status_not_crash(tmp_path):
    """快照里坏 JSON 不是成功页：记独立状态，不中断整轮。"""
    snap_root = _wiki_db_write_snapshot(tmp_path / "snap2")
    bad = snap_root / "pages" / "ns3004" / "5002.r5102.json"
    bad.write_bytes(b"{not json")
    manifest = json.loads((snap_root / "manifest.json").read_text(encoding="utf-8"))
    import hashlib

    raw = bad.read_bytes()
    for item in manifest["pages"]:
        if item["pageid"] == 5002:
            item["body_sha256"] = hashlib.sha256(raw).hexdigest()
            item["body_bytes"] = len(raw)
    (snap_root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    pages = what_db.load_wiki_pages_from_snapshot(snap_root)
    assert len(pages) == 2
    bad_pages = [p for p in pages if p.status == what_parse.STATUS_BAD_JSON]
    assert len(bad_pages) == 1
    assert bad_pages[0].pageid == 5002
    assert any(n.code == "bad_json" for n in bad_pages[0].notes)


# ================================================================ Wiki 查询用例


# ---------------------------------------------------------------- 1. 缺省档 90/90/10


@pytest.mark.parametrize(
    "name, kind, expected_attack",
    (("艾蕾", "traveler", "999"), ("泡沫", "sigil", "500")),
    ids=("traveler", "sigil"),
)
def test_wiki_query_default_panel_level_is_90(name, kind, expected_attack, wiki_v3_library):
    rows = _wiki_query_precise(wiki_v3_library, name, ["stat.attack"], kind=kind)
    assert rows.status == "ok"
    assert [(c.value, c.qualifier) for c in rows.candidates] == [(expected_attack, "level:90")]

    report = _wiki_query_natural(wiki_v3_library, f"{name}的攻击")
    assert report.status == "ok"
    assert "Lv.90" in report.content
    assert expected_attack in report.content


def test_wiki_query_default_ability_level_is_10(wiki_v3_library):
    rows = _wiki_query_precise(wiki_v3_library, "艾蕾", ["技能"])
    assert rows.status == "ok"
    assert [(c.field_key, c.qualifier) for c in rows.candidates] == [
        ("traveler.ability.normal", "ability:normal;level:10")
    ]

    report = _wiki_query_natural(wiki_v3_library, "艾蕾的普攻")
    assert report.status == "ok", report.content
    assert "Lv.10" in report.content
    assert "11.9%x2" in report.content


# ---------------------------------------------------------------- 2. 核心潜能


def _wiki_query_potential_candidate(result: what_query.QueryResult, name: str) -> List[what_query.Candidate]:
    return [c for c in result.candidates if name in (c.value or "")]


def test_wiki_query_core_potential_takes_level_10_when_present(wiki_v3_library):
    rows = _wiki_query_precise(wiki_v3_library, "潜能样本", ["潜能"])
    picked = _wiki_query_potential_candidate(rows, "十档核心")
    assert [(c.value, what_query.qualifier_level(c.qualifier)) for c in picked] == [
        ("十档核心 Lv.10 描述", 10)
    ]

    report = _wiki_query_natural(wiki_v3_library, "潜能样本的潜能")
    assert report.status == "ok"
    assert "十档核心 Lv.10 描述" in report.content


def test_wiki_query_core_potential_falls_back_to_9_and_says_so(wiki_v3_library):
    rows = _wiki_query_precise(wiki_v3_library, "潜能样本", ["潜能"])
    picked = _wiki_query_potential_candidate(rows, "九档核心")
    assert [(c.value, what_query.qualifier_level(c.qualifier)) for c in picked] == [
        ("九档核心 Lv.9 描述", 9)
    ]
    notes = "；".join(n["note"] for n in rows.field_notes)
    assert "图鉴最高到9" in notes

    report = _wiki_query_natural(wiki_v3_library, "潜能样本的潜能")
    assert "九档核心 Lv.9 描述" in report.content
    assert "图鉴最高到9" in report.content


def test_wiki_query_explicit_potential_level_10_does_not_switch_tier(wiki_v3_library):
    rows = _wiki_query_precise(wiki_v3_library, "潜能样本", ["潜能"], levels=[10], query="潜能样本 10级潜能")
    picked = _wiki_query_potential_candidate(rows, "九档核心")
    assert picked == [], "显式问 10 档时不能拿 9 档顶替"
    reasons = {item["reason"] for item in rows.rejected}
    assert "level_not_in_page" in reasons


# ---------------------------------------------------------------- 3. 固定核心 / 稀有普通


def test_wiki_query_flat_core_potential_has_no_level_label(wiki_v3_library):
    rows = _wiki_query_precise(wiki_v3_library, "潜能样本", ["潜能"])
    fixed_line = [c for c in rows.candidates if c.value == "固定描述，不分级。"]
    assert len(fixed_line) == 1, [(c.value, c.qualifier) for c in rows.candidates]
    # 固定描述的核心潜能不标等级：等级轴留着来源原值，但不拿它当可升级档
    assert fixed_line[0].level_note == ""

    report = _wiki_query_natural(wiki_v3_library, "潜能样本的潜能")
    assert "固定描述，不分级。" in report.content
    fixed_text = [line for line in report.content.splitlines() if "固定描述，不分级。" in line]
    assert fixed_text, report.content
    assert "Lv." not in fixed_text[0], fixed_text[0]


def test_wiki_query_rare_and_normal_potentials_default_to_6(wiki_v3_library):
    rows = _wiki_query_precise(wiki_v3_library, "潜能样本", ["潜能"])
    for name in ("稀有样本", "普通样本"):
        picked = _wiki_query_potential_candidate(rows, name)
        assert [(c.value, what_query.qualifier_level(c.qualifier)) for c in picked] == [
            (f"{name} Lv.6 描述", 6)
        ]

    report = _wiki_query_natural(wiki_v3_library, "潜能样本的潜能")
    assert "稀有样本 Lv.6 描述" in report.content
    assert "普通样本 Lv.6 描述" in report.content


# ---------------------------------------------------------------- 4. 秘纹三种效果


def test_wiki_query_sigil_main_effect_defaults_to_level_1(wiki_v3_library):
    rows = _wiki_query_precise(wiki_v3_library, "泡沫", ["主位效果"], kind="sigil")
    assert rows.status == "ok"
    assert [(c.value, what_query.qualifier_level(c.qualifier)) for c in rows.candidates] == [
        ("全队水系伤害提升6%。", 1)
    ]

    report = _wiki_query_natural(wiki_v3_library, "泡沫的主位效果")
    assert report.status == "ok"
    assert "6%" in report.content
    assert "12%" not in report.content


def test_wiki_query_sigil_main_effect_explicit_level_6(wiki_v3_library):
    rows = _wiki_query_precise(wiki_v3_library, "泡沫", ["主位效果"], kind="sigil", levels=[6], query="泡沫 6级主位效果")
    assert [(c.value, what_query.qualifier_level(c.qualifier)) for c in rows.candidates] == [
        ("全队水系伤害提升12%。", 6)
    ]


def test_wiki_query_sigil_max_tier_only_when_asked(wiki_v3_library):
    report = _wiki_query_natural(wiki_v3_library, "泡沫的主位效果满叠")
    assert report.status == "ok"
    assert "12%" in report.content


def test_wiki_query_sigil_sub_effect_keeps_initial_note_without_level_axis(wiki_v3_library):
    rows = _wiki_query_precise(wiki_v3_library, "泡沫", ["辅位效果"], kind="sigil")
    assert rows.status == "ok"
    assert [c.value for c in rows.candidates] == ["每个提升0.3%水系伤害"]
    assert rows.candidates[0].qualifier == "effect:eff_pm_sub;level:0"

    report = _wiki_query_natural(wiki_v3_library, "泡沫的辅位效果")
    assert report.status == "ok"
    assert "Lv.0" in report.content
    assert "每个提升0.3%水系伤害" in report.content
    assert "gamekee.com/stellasora/708439.html" in report.content


def test_wiki_query_luming_resonance_keeps_full_note_thresholds(wiki_v3_library):
    rows = _wiki_query_precise(wiki_v3_library, "鹿鸣", ["协奏"], kind="sigil")
    assert rows.status == "ok"
    assert [(what_query.qualifier_level(c.qualifier)) for c in rows.candidates] == [1]

    report = _wiki_query_natural(wiki_v3_library, "鹿鸣的协奏")
    assert report.status == "ok"
    assert "鹿鸣协奏 Lv.1 描述" in report.content
    assert "技巧之音≥Lv.10" in report.content
    assert "地之音≥Lv.10" in report.content


def test_wiki_query_luming_resonance_takes_highest_satisfied_tier(wiki_v3_library):
    """报齐音符等级时取满足全部门槛的最高档。"""
    report = _wiki_query_natural(wiki_v3_library, "鹿鸣的协奏 技巧之音30级 地之音30级")
    assert report.status == "ok", report.content
    assert "鹿鸣协奏 Lv.2 描述" in report.content
    assert "鹿鸣协奏 Lv.1 描述" not in report.content


def test_wiki_query_luming_resonance_reports_inactive_when_gate_not_met(wiki_v3_library):
    """都不满足门槛时答未激活，不拿 Lv.1 顶替。"""
    report = _wiki_query_natural(wiki_v3_library, "鹿鸣的协奏 技巧之音5级 地之音5级")
    assert report.status == "not_found", report.content
    assert "未激活" in report.content
    assert "鹿鸣协奏 Lv." not in report.content


def test_wiki_query_luming_resonance_partial_note_levels_do_not_infer(wiki_v3_library):
    """没报齐音符等级时不能推断实际激活：不得拿 Lv.1 描述冒充已激活，必须明示未知并给出 Lv.1 完整门槛。"""
    report = _wiki_query_natural(wiki_v3_library, "鹿鸣的协奏 技巧之音30级")
    assert report.status == "not_found", report.content
    assert "未知" in report.content
    assert "地之音" in report.content
    assert "Lv.1 门槛" in report.content
    assert "鹿鸣协奏 Lv.1 描述" not in report.content


# ---------------------------------------------------------------- 5. 混问不同等级轴


def test_wiki_query_mixed_axes_take_their_own_levels(wiki_v3_library):
    plan = what_query.plan_levels(
        ["stat.attack", "技能"],
        [90, 10],
        "乙叶90级攻击和10级普攻",
    )
    assert plan.levels_for("stat.attack") == [90]
    assert plan.levels_for("traveler.ability.normal") == [10]

    rows = _wiki_query_precise(
        wiki_v3_library,
        "乙叶",
        ["stat.attack", "技能"],
        levels=[90, 10],
        query="乙叶90级攻击和10级普攻",
    )
    assert rows.status == "ok"
    by_field = {(c.field_key, c.qualifier, c.value) for c in rows.candidates}
    assert ("stat.attack", "level:90", "888") in by_field
    assert ("traveler.ability.normal", "ability:normal;level:10", "三段：攻击力11.9%x2水系普攻伤害") in by_field
    assert ("stat.attack", "level:10", "10") not in by_field
    assert ("traveler.ability.normal", "ability:normal;level:90", by_field and "") not in by_field


def test_wiki_query_single_number_is_not_applied_to_every_field(wiki_v3_library):
    """整句只有一个数字时，它只挂在它自己那个轴上。"""
    plan = what_query.plan_levels(["stat.attack", "技能"], [90], "90级攻击")
    assert plan.levels_for("stat.attack") == [90]

    rows = _wiki_query_precise(wiki_v3_library, "艾蕾", ["stat.attack", "技能"], levels=[90], query="90级攻击")
    ability_levels = {
        what_query.qualifier_level(c.qualifier)
        for c in rows.candidates
        if c.field_key.startswith("traveler.ability")
    }
    assert ability_levels == {10}, "能力仍是缺省 10，没被面板的 90 顶掉"


# ---------------------------------------------------------------- 6. 跨级两端比较


def test_wiki_query_range_comparison_takes_both_ends(wiki_v3_library):
    plan = what_query.plan_levels(["stat.attack"], [1, 90], "艾蕾从1级到90级的攻击")
    assert plan.compare is True
    assert plan.levels_for("stat.attack") == [1, 90]

    rows = _wiki_query_precise(
        wiki_v3_library, "艾蕾", ["stat.attack"], levels=[1, 90], query="艾蕾从1级到90级的攻击"
    )
    assert rows.status == "ok"
    got = {(c.value, c.qualifier) for c in rows.candidates}
    assert got == {("10", "level:1"), ("999", "level:90")}

    report = _wiki_query_natural(wiki_v3_library, "艾蕾从1级到90级的攻击")
    assert report.status == "ok"
    assert "Lv.1" in report.content and "Lv.90" in report.content
    assert "10" in report.content and "999" in report.content


def test_wiki_query_missing_explicit_level_never_borrows_neighbour(wiki_v3_library):
    rows = _wiki_query_precise(wiki_v3_library, "艾蕾", ["stat.attack"], levels=[95], query="艾蕾95级攻击")
    assert rows.candidates == []
    assert rows.rejected[0]["reason"] == "level_not_in_page"
    assert "不换邻档" in rows.message


# ---------------------------------------------------------------- 7. 五个礼物问句逐字


def test_wiki_query_gift_prefer_list_matches_plan_verbatim(wiki_v3_library):
    expected = (
        "乙叶喜欢轻巧风枪、精致风枪、奢豪风枪、明日新星、初露锋芒、闪耀之巅、"
        "鎏金陶碗、飞花瓷杯、玄灵药壶。"
    )
    report = _wiki_query_natural(wiki_v3_library, "乙叶喜欢什么礼物？")
    assert report.status == "ok"
    assert expected in report.content
    body = report.content.split("出处链接：", 1)[0]
    assert "赠礼" not in body and "类别" not in body

    rows = _wiki_query_precise(wiki_v3_library, "乙叶", ["礼物"], query="乙叶喜欢什么礼物？")
    assert rows.status == "ok"
    assert rows.message == expected


def test_wiki_query_gift_hate_list_matches_plan_verbatim(wiki_v3_library):
    expected = "艾蕾不喜欢明日新星、初露锋芒和闪耀之巅。"
    report = _wiki_query_natural(wiki_v3_library, "艾蕾不喜欢什么礼物？")
    assert report.status == "ok"
    assert expected in report.content
    body = report.content.split("出处链接：", 1)[0]
    assert "赠礼" not in body and "类别" not in body

    rows = _wiki_query_precise(wiki_v3_library, "艾蕾", ["不喜欢"], query="艾蕾不喜欢什么礼物？")
    assert rows.message == expected


def test_wiki_query_gift_reverse_lookup_matches_plan_verbatim(wiki_v3_library):
    expected = (
        "千都世、卡西米拉、卡娜丝、优叶、小禾、密涅瓦、尘沙、尘沙（源初）、格芮、"
        "特丽莎、猫眼、翡冷翠、紫槿和风影都喜欢欢心爱烛。"
    )
    report = _wiki_query_natural(wiki_v3_library, "欢心爱烛适合送谁？")
    assert report.status == "ok"
    assert expected in report.content
    body = report.content.split("出处链接：", 1)[0]
    assert "赠礼" not in body and "类别" not in body


def test_wiki_query_gift_reverse_checks_polarity_and_cites_traveler_facts(wiki_v3_library):
    preferred = what_query.answer_gift_question(wiki_v3_library, "谁喜欢欢心爱烛？")
    disliked = what_query.answer_gift_question(wiki_v3_library, "谁不喜欢欢心爱烛？")
    assert preferred is not None and disliked is not None
    assert "乙叶" not in preferred.items
    assert disliked.items == ["乙叶"]
    assert disliked.candidates[0].source_path == "/gifts/hate/0"
    assert disliked.source_urls == ["https://www.xtlrwiki.cc/index.php?oldid=700"]
    assert all(c.field_key == "gift.prefer" for c in preferred.candidates)


def test_wiki_query_gift_yes_no_matches_plan_verbatim(wiki_v3_library):
    report = _wiki_query_natural(wiki_v3_library, "乙叶喜欢奢豪风枪吗？")
    assert report.status == "ok"
    assert "喜欢。" in report.content
    body = report.content.split("出处链接：", 1)[0]
    assert "赠礼" not in body and "类别" not in body


def test_wiki_query_gift_bond_points_report_number_only(wiki_v3_library):
    expected = "奢豪风枪能增加 2000 点默契。"
    report = _wiki_query_natural(wiki_v3_library, "送乙叶奢豪风枪加多少默契？")
    assert report.status == "ok"
    assert expected in report.content
    body = report.content.split("出处链接：", 1)[0]
    assert "赠礼" not in body and "类别" not in body

    rows = _wiki_query_precise(wiki_v3_library, "乙叶", ["礼物", "默契"], query="送乙叶奢豪风枪加多少默契？")
    assert rows.stats["gift_points"] == 2000
    assert expected in rows.message


# ---------------------------------------------------------------- 8. 冲突只答 wiki 值


def test_wiki_query_conflict_answers_wiki_value_only_and_stays_traceable(tmp_path):
    """同口径相悖：两条链都只答 xtlrwiki 值，且出处指向 wiki 修订页。"""
    gk = gk_article(
        1001,
        title="艾蕾",
        facts=[gk_fact("stat.attack", "1111", qualifier="level:90")],
    )
    wiki = _parse_wiki_query_page(
        _wiki_query_traveler_doc(game_id="139", name="艾蕾", attack_level90="999"),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=3001,
        title="旅人详情:艾蕾",
        revid=4242,
    )
    db_path = tmp_path / "conflict.sqlite3"
    what_db.build_from_articles(db_path, [gk], wiki_pages=[wiki])
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        rows = _wiki_query_precise(conn, "艾蕾", ["stat.attack"])
        assert [(c.value, c.source) for c in rows.candidates] == [("999", what_db.SOURCE_XTLRWIKI)]
        candidate = rows.candidates[0]
        assert candidate.source_label == "xtlrwiki"
        assert candidate.source_url == "https://www.xtlrwiki.cc/index.php?oldid=4242"
        assert "gamekee.com" not in candidate.citation()

        report = _wiki_query_natural(conn, "艾蕾的攻击")
        assert "999" in report.content
        assert "1111" not in report.content
        assert any("xtlrwiki.cc" in url for url in report.urls)
        assert not any("3900000" in url for url in report.urls)

        # 被覆盖的旧值只在诊断表里，可追溯
        conflict = conn.execute(
            "SELECT loser_value_text, loser_source FROM source_conflict"
        ).fetchall()
        assert [(row["loser_value_text"], row["loser_source"]) for row in conflict] == [
            ("1111", what_db.SOURCE_GAMEKEE)
        ]
    finally:
        conn.close()


# ---------------------------------------------------------------- 9. 关闭向量仍能精确回答


def test_wiki_query_exact_values_without_vector_search(wiki_v3_library):
    """只给 lexical/structured，不给 dense_candidates：数值仍从事实读到。"""
    report = what_rag.query_text(wiki_v3_library, "乙叶的攻击", search_mode="lexical_only")
    assert report.status == "ok"
    assert "888" in report.content

    need = what_rag.needs_semantic_search(wiki_v3_library, "乙叶90级攻击")[1]
    assert need is False, "确定性事实不该进向量检索"


# ---------------------------------------------------------------- 10. 既有 GameKee 小样本仍可查


def test_wiki_query_existing_gamekee_archive_cv_and_media_still_query(tmp_path):
    cv_table = gk_article(
        727328,
        title="各角色配音人员表",
        entity_kind="article",
        chunks=[what_parse.Chunk("/cv", "魔王（女）", "魔王（女）日配：飯田ヒカル", "paragraph")],
    )
    youye = gk_article(
        715315,
        title="优叶",
        facts=[
            gk_fact("birthday", "3月5日", extra={"label": "生日"}),
            gk_fact("cv.zh", "瑞比", extra={"label": "中配"}),
            gk_fact("cv.ja", "佐倉綾音", extra={"label": "日配"}),
        ],
        chunks=[what_parse.Chunk("/archive", "档案", "优叶的档案长文", "paragraph")],
    )
    from what_parse import MediaRef  # noqa: WPS433 —— 仅测试用

    youye.media = [
        MediaRef(
            url="https://example.invalid/art.png",
            source_path="/media/0",
            ordinal=0,
            kind=what_parse.KIND_IMAGE,
            group_label="立绘",
            locale=None,
            label="优叶立绘",
            role=what_parse.ROLE_ART,
            role_evidence="立绘分组字段",
            role_status=what_parse.JUDGED,
            node_path="/media/0",
            side=None,
            equivalent_text="优叶立绘",
        )
    ]
    db_path = tmp_path / "gk.sqlite3"
    what_db.build_from_articles(db_path, [cv_table, youye])
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        _wiki_query_assert_gamekee_readside(
            conn, source_url="https://www.gamekee.com/stellasora/715315.html"
        )

        rows = _wiki_query_precise(conn, "优叶", ["生日"])
        assert rows.message == ""
        assert [c.value for c in rows.candidates] == ["3月5日"]
        assert rows.candidates[0].source_label == "GameKee"
        assert rows.candidates[0].source_url == "https://www.gamekee.com/stellasora/715315.html"
    finally:
        conn.close()


# ---------------------------------------------------------------- 11. v2 旧代只读
#
# v2 是 1.6.0 实际发布出去的代格式（取 `git show HEAD:tools/what_db.py` 的 schema）：
# `fact` 是复合主键、没有 `fact_id`/`source`，`article` 没有 `source`/`external_id`，
# 礼物关联走的是事实表而不是 v3 的 `gift_relation`。库层已把 v2 列进只读白名单，
# 这里证明查询链按版本分支、不引用 v3 才有的列，旧代仍能答 GameKee 档案 / CV / 媒体。

def _build_wiki_query_v2_library(tmp_path: Path) -> Tuple[Path, Any]:
    """按 v2 原样建表并写入优叶的档案 / CV / 媒体：不补任何 v3 列。
    """
    db_path = tmp_path / "kb-v2.sqlite3"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript("PRAGMA user_version = 2;" + _WIKI_V2_CORE_SCHEMA + _WIKI_V2_QUERY_SCHEMA)
        conn.executemany(
            "INSERT INTO article(content_id,title,availability,source_url,entity_kind,"
            "entity_name,entity_name_src,raw_sha256,raw_gzip,doc_role)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    727328, "各角色配音人员表", "ok",
                    "https://www.gamekee.com/stellasora/727328.html", "article",
                    "各角色配音人员表", "title", "0" * 64, b"", "article",
                ),
                (
                    715315, "优叶", "ok",
                    "https://www.gamekee.com/stellasora/715315.html", "traveler",
                    "优叶", "title", "0" * 64, b"", "traveler",
                ),
            ],
        )
        conn.execute(
            "INSERT INTO entity(source_key,kind,canonical_name,content_id,entry_id,source_path)"
            " VALUES(?,?,?,?,?,?)",
            ("traveler:715315", "traveler", "优叶", 715315, 9001, "/"),
        )
        conn.execute(
            "INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES(?,?,?,?,?)",
            ("优叶", "优叶", 1, "title", "global"),
        )
        conn.executemany(
            "INSERT INTO fact(entity_id,field_key,qualifier,ordinal,content_id,source_path,"
            "value_text,extra_json) VALUES(?,?,?,?,?,?,?,?)",
            [
                (1, "birthday", "", 1, 715315, "/attrList/0/content", "3月5日", None),
                (1, "cv.zh", "", 1, 715315, "/cv/zh", "瑞比", None),
                (1, "cv.ja", "", 1, 715315, "/cv/ja", "佐倉綾音", None),
            ],
        )
        conn.execute(
            "INSERT INTO media_ref(content_id,source_path,ordinal,entity_id,kind,group_label,"
            "locale,label,url,role,role_evidence,role_status,node_path,side,equivalent_text)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                715315, "/media/0", 0, 1, what_parse.KIND_IMAGE, "立绘", None, "优叶立绘",
                "https://example.invalid/art.png", what_parse.ROLE_ART, "立绘分组字段",
                what_parse.JUDGED, "/media/0", None, "优叶立绘",
            ),
        )
        conn.execute(
            "INSERT INTO chunk(content_id,source_path,scope,heading,block_kind,body,seg)"
            " VALUES(?,?,?,?,?,?,?)",
            (727328, "/cv", "wiki", "配音", "paragraph", "优叶 中配：瑞比", "优叶 中配 瑞比"),
        )
        conn.commit()
    finally:
        conn.close()
    return db_path, what_db.open_db(str(db_path), readonly=True)


@pytest.fixture(scope="module")
def wiki_v2_library(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("p4v2")
    db_path, conn = _build_wiki_query_v2_library(tmp_path)
    try:
        # 前提：这真是一代 v2 库（没有 fact_id/fact.source/article.source）。
        assert what_query.schema_version(conn) == 2
        fact_columns = {row["name"] for row in conn.execute("PRAGMA table_info(fact)")}
        article_columns = {row["name"] for row in conn.execute("PRAGMA table_info(article)")}
        assert "fact_id" not in fact_columns and "source" not in fact_columns
        assert "source" not in article_columns and "external_id" not in article_columns
        what_rag.clear_runtime_caches()
        yield conn
    finally:
        # 断言失败也要关连接，否则 Windows 上临时库文件会被占用。
        conn.close()
        what_rag.clear_runtime_caches()


def _wiki_query_assert_gamekee_readside(conn: Any, *, source_url: str) -> None:
    """v2/v3 共同的只读侧：档案 / CV / 媒体照常答，出处仍是原页 URL。"""
    archive = _wiki_query_natural(conn, "优叶的生日")
    assert archive.status == "ok", archive.content
    assert "3月5日" in archive.content

    cv = _wiki_query_natural(conn, "优叶声优是谁")
    assert cv.status == "ok", cv.content
    assert "瑞比" in cv.content and "佐倉綾音" in cv.content
    assert source_url in cv.content

    media = what_query.run_query(
        conn, {"mode": "media", "subject": {"name": "优叶", "kind": "traveler"}}
    )
    assert media.status == "ok"
    assert [c.url for c in media.candidates] == ["https://example.invalid/art.png"]


def test_wiki_query_v2_generation_still_answers_archive_cv_and_media(wiki_v2_library):
    """v2 旧代只读：档案 / CV / 媒体照常答，出处仍是原页 URL，不套模板。"""
    _wiki_query_assert_gamekee_readside(
        wiki_v2_library, source_url="https://www.gamekee.com/stellasora/715315.html"
    )


def test_wiki_query_v2_generation_fact_rows_report_gamekee_source(wiki_v2_library):
    """v2 只有 GameKee 单源：事实投影按版本补上 source，候选前缀与 URL 都不写死 v3 列。"""
    rows = _wiki_query_precise(wiki_v2_library, "优叶", ["生日"])
    assert rows.status == "ok"
    assert rows.message == ""
    assert [c.value for c in rows.candidates] == ["3月5日"]
    assert rows.candidates[0].source == what_db.SOURCE_GAMEKEE
    assert rows.candidates[0].source_label == "GameKee"
    assert rows.candidates[0].source_url == "https://www.gamekee.com/stellasora/715315.html"
    assert "gamekee.com/stellasora/715315.html" in rows.candidates[0].citation()


# ---------------------------------------------------------------- 12. 材料问句回归
#
# 旅人突破材料 / 能力升级材料整条线已砍掉：不再提取、不入查询库、不回答具体消耗。
# 泛问材料总表仍走旧 GameKee 专题入口；带「升级」字样的能力倍率问句照常答倍率。


def test_wiki_query_natural_generic_material_question_keeps_old_entry(wiki_v3_library):
    """泛问材料总表没有具体档位：仍走旧专题入口（GameKee 材料表链接）。"""
    for question in ("养成材料汇总", "升阶材料表", "艾蕾的升阶材料"):
        report = _wiki_query_natural(wiki_v3_library, question)
        assert report.status == "ok", (question, report.content)
        assert "角色养成材料类型表" in report.content
        assert report.matched_cids == [725257]
        assert not any("xtlrwiki" in url for url in report.urls)


def test_wiki_query_ability_multiplier_question_is_not_a_material_question(wiki_v3_library):
    """「普攻升到 10 级倍率是多少」不是材料问句：照常答能力倍率，与精确链同值。"""
    question = "艾蕾普攻升到 10 级倍率是多少？"

    rows = _wiki_query_precise(wiki_v3_library, "艾蕾", ["普攻"], levels=[10], query=question)
    assert rows.status == "ok", rows.message
    assert [(c.field_key, c.value, c.qualifier) for c in rows.candidates] == [
        (
            "traveler.ability.normal",
            "三段：攻击力11.9%x2水系普攻伤害",
            "ability:normal;level:10",
        )
    ]

    report = _wiki_query_natural(wiki_v3_library, question)
    assert report.status == "ok", report.content
    assert rows.candidates[0].value in report.content
    assert "Lv.10" in report.content
    # 不是材料答复，也不是旧专题入口的材料总表
    assert "素材" not in report.content
    assert "stages[" not in report.content
    assert "角色养成材料类型表" not in report.content
    assert report.urls == ["https://www.xtlrwiki.cc/index.php?oldid=700"]


def test_wiki_query_round2_glossary_talent_and_gift_regression(wiki_v3_library):
    """第二轮回归：星魂/命座不泄露未指定天赋、黑话术语词界与礼物复合子问共存。"""
    # 1) 乙叶无天赋数据时问 2 星魂：不出错也不泄 1 命；有天赋时仅出指定序位
    conn_cfg = what_cards.load_connections(ROOT / "assets" / "what_connections.json")
    prep = what_rag.prepare_query(
        wiki_v3_library,
        "艾蕾的Q、E和Rei和圣遗物",
        connections=conn_cfg,
    )
    assert "traveler.ability.ultimate" in prep.fields
    assert "traveler.ability.main" in prep.fields
    assert "traveler.ability.support" in prep.fields
    assert "sigil.main_effect" not in prep.fields

    # 2) 礼物反查与默契点数复合子问共存（欢心爱烛同时给喜欢列表与 2000 点默契）
    r_combo = _wiki_query_natural(wiki_v3_library, "欢心爱烛谁喜欢，送出去加多少默契？")
    assert r_combo.status == "ok", r_combo.content
    assert "2000 点默契" in r_combo.content
    assert "千都世" in r_combo.content
    assert "赠礼" not in r_combo.content.split("出处链接：", 1)[0]

    # 3) 心钥 / 心链主题资源校验
    topics = {t["topic_id"]: t for t in conn_cfg["topic_collections"]}
    assert topics["heart_key"]["mechanism_evidence"] == "product_confirmed"
    assert topics["heart_link"]["mechanism_evidence"] == "product_confirmed"
    assert topics["heart_key"]["content_id"] == 726575
    assert topics["heart_link"]["archive_content_id"] == 702541


# ================================================================ Wiki 集成用例


# ---------------------------------------------------------------- 1. 离线零网络


def test_wiki_integration_offline_build_is_zero_network_and_publishes_both_sources(tmp_path, monkeypatch):
    """双源 `build` 只读本地文件：全程零 HTTP，来源分布与篇数对得上。"""
    gamekee = _wiki_integration_write_gamekee_snapshot(tmp_path / "gk", [3001, 3002])
    wiki = _wiki_integration_write_wiki_snapshot(tmp_path / "wiki")
    build_dir = tmp_path / "out"

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"离线构建发起了网络请求: {args[:1]}")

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
        assert by_source[what_db.SOURCE_XTLRWIKI] == 2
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
    assert report["wiki_report"]["pages"] == 2
    assert report["build_stats"]["source_counts"][what_db.SOURCE_XTLRWIKI] == 2

    # 已有正式库一律不动：同一 build-dir 再调用 → 前置条件失败，字节不变。
    before = db_path.read_bytes()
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
    assert db_path.read_bytes() == before


def test_wiki_integration_offline_build_without_wiki_snapshot_stays_single_source(tmp_path):
    """不给 wiki 快照就是单源代：不猜目录、不悄悄改变来源构成。"""
    gamekee = _wiki_integration_write_gamekee_snapshot(tmp_path / "gk", [3001])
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


def test_wiki_integration_explicit_wiki_snapshot_must_exist(tmp_path):
    """显式给了 wiki 快照却不存在：前置条件失败，不退回单源、不建库。"""
    gamekee = _wiki_integration_write_gamekee_snapshot(tmp_path / "gk", [3001])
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


def test_wiki_integration_wiki_only_change_still_builds_new_generation(tmp_path):
    """GameKee 一个字都没变、只有 wiki 修订号变了，也必须发布新代。"""
    upstream = _WikiIntegrationGameKee()
    upstream.add(3001, "优叶", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    upstream.add(3002, "泡沫", nodes=_WIKI_INTEGRATION_SIGIL_NODES)
    wiki = _wiki_integration_write_wiki_snapshot(tmp_path / "wiki")
    library = what_library.WhatLibrary(
        tmp_path / "data",
        fetch=upstream.fetch,
        clock=_WikiIntegrationClock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
    )

    first = library.refresh()
    assert first.status == what_library.STATUS_PUBLISHED, first.error
    assert first.wiki_pages == 2
    assert first.wiki_changed is True  # 首建：没有上一代可比，按「变过」报告

    # 只改 wiki 的修订号，GameKee 的 updated_at 一律不动
    _wiki_integration_write_wiki_snapshot(wiki, traveler_revid=5201)
    upstream.calls.clear()
    second = library.refresh()
    assert second.status == what_library.STATUS_PUBLISHED, second.error
    assert second.generation != first.generation
    assert second.previous_generation == first.generation
    assert second.wiki_changed is True
    # 判别力：GameKee 侧零新增、零重抓（时间戳没动），这一代完全因为 wiki 才建
    assert (second.added, second.refetched) == (0, 0)
    assert second.reused == 2
    assert len(_wiki_integration_generations_of(tmp_path / "data")) == 2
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


def test_wiki_integration_unchanged_wiki_reports_not_changed_but_still_publishes(tmp_path):
    """两源都没变也照常发布新代（与既有行为一致），只是如实报告 wiki_changed=False。"""
    upstream = _WikiIntegrationGameKee()
    upstream.add(3001, "优叶", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    wiki = _wiki_integration_write_wiki_snapshot(tmp_path / "wiki")
    library = what_library.WhatLibrary(
        tmp_path / "data",
        fetch=upstream.fetch,
        clock=_WikiIntegrationClock(),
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


def test_wiki_integration_first_dual_source_publish_failure_keeps_v2_readable(tmp_path):
    """首次双源发布失败：指针逐字节不变，旧 v2 代仍能回答旧字段。

    本用例断言的是**库层**契约（本工作包负责的部分）：v2 代仍能 `open_current()`
    并读出 GameKee 的原有字段，不会被判成 `schema_upgrade` 或 `corrupt`。
    查询链（`what_query.py`）能否照常取数由 P4 负责——它若引用 v3 才有的列，
    那是查询侧要按版本分支的问题，不该由库层放宽发布校验来抵消。
    """
    root = tmp_path / "data"
    name, pointer_bytes = _write_wiki_integration_v2_generation(root)

    # 1) v2 旧代在 v3 代码下可读：打开成功，且明确不是 schema_upgrade
    library = what_library.WhatLibrary(root, clock=_WikiIntegrationClock(), sleep=lambda _s: None)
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

    # 2) wiki 快照缺一族（缺 ns3000）→ 首次双源发布失败，且旧代原样保留
    wiki = _wiki_integration_write_wiki_snapshot(tmp_path / "wiki", omit=(what_parse.WIKI_NS_TRAVELER,))
    upstream = _WikiIntegrationGameKee()
    upstream.add(3001, "优叶", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    broken = what_library.WhatLibrary(
        root, fetch=upstream.fetch, clock=_WikiIntegrationClock(), sleep=lambda _s: None, wiki_snapshot=wiki
    )
    report = broken.refresh()

    assert report.status == what_library.STATUS_FAILED
    assert report.error_code == "wiki_namespace_missing"
    assert report.old_generation_ready is True
    assert report.first_build is False
    # 指针一个字节都没动，旧代文件还在，没有多出任何代
    assert (root / what_library.POINTER_NAME).read_bytes() == pointer_bytes
    assert _wiki_integration_generations_of(root) == [f"{name}.sqlite3"]

    # 3) 失败之后旧库仍可打开、旧字段仍在（发布校验没放宽，旧代可读也没被收回）
    still = what_library.WhatLibrary(root, clock=_WikiIntegrationClock(), sleep=lambda _s: None)
    with still.open_current() as (conn, generation):
        assert generation.name == name
        assert conn.execute("SELECT COUNT(*) FROM fact").fetchone()[0] >= 2


def test_wiki_integration_v2_generation_is_readable_but_new_publish_must_be_v3(tmp_path):
    """v2 只影响只读白名单，发布校验仍只认当前 schema。"""
    root = tmp_path / "data"
    _write_wiki_integration_v2_generation(root)
    library = what_library.WhatLibrary(root, clock=_WikiIntegrationClock(), sleep=lambda _s: None)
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


def test_wiki_integration_wiki_missing_page_blocks_publish(tmp_path):
    """缺页：清单声明的页没有正文 → 整代失败，不切库。"""
    upstream = _WikiIntegrationGameKee()
    upstream.add(3001, "优叶", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    wiki = _wiki_integration_write_wiki_snapshot(tmp_path / "wiki")
    library = what_library.WhatLibrary(
        tmp_path / "data",
        fetch=upstream.fetch,
        clock=_WikiIntegrationClock(),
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
    assert _wiki_integration_pointer_of(tmp_path / "data")["generation"] == good.generation


def test_wiki_integration_wiki_bad_json_blocks_publish(tmp_path):
    """坏 JSON：页级状态不是 ok → 整代失败，旧指针不动。"""
    upstream = _WikiIntegrationGameKee()
    upstream.add(3001, "优叶", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    wiki = _wiki_integration_write_wiki_snapshot(tmp_path / "wiki")
    library = what_library.WhatLibrary(
        tmp_path / "data",
        fetch=upstream.fetch,
        clock=_WikiIntegrationClock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
    )
    library.refresh()

    victim = next((wiki / "pages" / "ns3000").glob("*.json"))
    bad = b"{not json"
    victim.write_bytes(bad)
    manifest = json.loads((wiki / "manifest.json").read_text(encoding="utf-8"))
    for item in manifest["pages"]:
        if item["ns"] == what_parse.WIKI_NS_TRAVELER:
            item["body_sha256"] = hashlib.sha256(bad).hexdigest()
            item["body_bytes"] = len(bad)
    (wiki / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    report = library.refresh()
    assert report.status == what_library.STATUS_FAILED
    assert report.stage == "wiki"
    assert report.done == 0
    assert report.total == 0
    assert report.error_code == "wiki_page_not_ok"
    assert len(_wiki_integration_generations_of(tmp_path / "data")) == 1


def test_wiki_integration_wiki_snapshot_single_pass_and_hash_mismatch_keeps_code(tmp_path, monkeypatch):
    """A1: 一次刷新每页只读一遍正文（底层 Path 读取也只读一次）；哈希不符仍按缺页拦截。"""
    upstream = _WikiIntegrationGameKee()
    upstream.add(3001, "优叶", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    wiki = _wiki_integration_write_wiki_snapshot(tmp_path / "wiki")
    root = tmp_path / "data"
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=_WikiIntegrationClock(),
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
    # 快照正文的底层读取每页一次：旧实现（预扫 + 解析各读一遍）是 4 次
    assert len(body_reads) == 2
    assert {path.name for path in body_reads} == {
        path.name for path in pages_dir.rglob("*.json")
    }

    # 正文被改动而清单没跟上（字节/哈希不符）：仍是缺页错误码，不降级成坏 JSON
    victim = next((wiki / "pages" / "ns3000").glob("*.json"))
    victim.write_bytes(victim.read_bytes() + b"\n")
    report = library.refresh()
    assert report.status == what_library.STATUS_FAILED
    assert report.error_code == "wiki_page_missing"
    assert _wiki_integration_pointer_of(root)["generation"] == good.generation


def test_wiki_integration_wiki_mixed_missing_page_and_bad_json_keep_priority(tmp_path):
    """缺文件 + 超限整数 JSON 混合：缺页仍是首要错误码，旧指针不动。

    超限整数在 JSON 解码边界抛 ValueError（既不是 JSONDecodeError，也不是正文读取失败）：
    它只能记成该页自己的坏页状态，不能让整轮提前失败成 wiki_snapshot_invalid。
    """
    upstream = _WikiIntegrationGameKee()
    upstream.add(3001, "优叶", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    wiki = _wiki_integration_write_wiki_snapshot(tmp_path / "wiki")
    root = tmp_path / "data"
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=_WikiIntegrationClock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
    )
    good = library.refresh()
    assert good.status == what_library.STATUS_PUBLISHED

    missing = next((wiki / "pages" / "ns3000").glob("*.json"))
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
    assert _wiki_integration_pointer_of(root)["generation"] == good.generation

    # 离线报告同口径：缺页只报一次，坏页（超限整数）单独进 wiki_page_not_ok
    _pages, wiki_report = what_offline.parse_wiki_snapshot(wiki)
    assert wiki_report["blocking"] is True
    codes = [err["code"] for err in wiki_report["manifest_errors"]]
    assert "wiki_page_missing" in codes
    not_ok = [
        err for err in wiki_report["manifest_errors"] if err["code"] == "wiki_page_not_ok"
    ]
    assert len(not_ok) == 1
    assert [item["pageid"] for item in not_ok] == [5002]


def test_wiki_integration_identity_conflict_blocks_publish(tmp_path):
    """同名同类型多命中（身份无法裁决）→ 整代不发布，旧指针不动。"""
    upstream = _WikiIntegrationGameKee()
    # 两个同类型、同规范名的 GameKee 实体：wiki「艾蕾」无法唯一绑定
    upstream.add(4001, "艾蕾", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    upstream.add(4002, "艾蕾", nodes=_WIKI_INTEGRATION_SIGIL_NODES)
    wiki = _wiki_integration_write_wiki_snapshot(tmp_path / "wiki")
    root = tmp_path / "data"
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=_WikiIntegrationClock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
    )
    report = library.refresh()
    assert report.status == what_library.STATUS_FAILED
    assert report.error_code == "identity_ambiguous"
    assert not (root / what_library.POINTER_NAME).exists()
    assert _wiki_integration_generations_of(root) == []
    # 未发布的 staging 留着供复查
    assert list((root / what_library.STAGING_DIRNAME).glob("*.sqlite3")) == []


def test_wiki_integration_index_failure_keeps_old_generation(tmp_path):
    """发布前索引/FTS 校验失败 → 不切库，旧代仍可读。"""
    upstream = _WikiIntegrationGameKee()
    upstream.add(3001, "优叶", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    wiki = _wiki_integration_write_wiki_snapshot(tmp_path / "wiki")
    root = tmp_path / "data"
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=_WikiIntegrationClock(),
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
    assert _wiki_integration_pointer_of(root)["generation"] == first.generation
    assert len(_wiki_integration_generations_of(root)) == 1
    with library.open_current() as (conn, generation):
        assert generation.name == first.generation


def test_wiki_integration_offline_build_refuses_partial_wiki_snapshot(tmp_path):
    """离线路径同样不许发布缩小清单：缺一族 → 非零退出、不建库。"""
    gamekee = _wiki_integration_write_gamekee_snapshot(tmp_path / "gk", [3001])
    wiki = _wiki_integration_write_wiki_snapshot(tmp_path / "wiki", omit=(what_parse.WIKI_NS_ITEM,))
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


def test_wiki_integration_offline_build_merge_rejection_does_not_publish(tmp_path):
    """合库期被拦（身份歧义）：非零退出，不留下半截正式库。"""
    # 两个同类型（目录树同在「旅人图鉴」）同规范名的 GameKee 实体
    gamekee = _wiki_integration_write_gamekee_snapshot(
        tmp_path / "gk", [4001, 4002], names={4001: "艾蕾", 4002: "艾蕾"}
    )
    wiki = _wiki_integration_write_wiki_snapshot(tmp_path / "wiki")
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


def test_wiki_integration_concurrent_refresh_only_one_generation_published(tmp_path):
    """同一根目录并发刷新：第二个直接拒绝（refresh_in_progress），不产生两代。"""
    upstream = _WikiIntegrationGameKee()
    upstream.add(3001, "优叶", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    wiki = _wiki_integration_write_wiki_snapshot(tmp_path / "wiki")
    root = tmp_path / "data"
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=_WikiIntegrationClock(),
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
    assert len(_wiki_integration_generations_of(root)) == 1


def test_wiki_integration_explicit_wiki_snapshot_is_read_only_on_operator_path(tmp_path):
    """显式给的快照目录是调用方自管的：`/st_update` 支路只读它，不联网改写。

    离线复跑与研究的快照目录由调用方负责，运行中的采集只写约定目录
    `data_dir/what/wiki-snapshot`（见下一节）。
    """
    upstream = _WikiIntegrationGameKee()
    upstream.add(3001, "优叶", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    wiki = _wiki_integration_write_wiki_snapshot(tmp_path / "wiki")
    root = tmp_path / "data"
    forbidden = _WikiIntegrationFakeWikiUpstream()
    forbidden.fail = "transport"  # 一旦被调用就会让整次更新失败
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=_WikiIntegrationClock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki,
        wiki_client=_wiki_integration_wiki_client_for(forbidden),
    )
    assert library.wiki_snapshot == wiki
    report = _wiki_integration_run_operator_update(library)
    assert report.status == what_library.STATUS_PUBLISHED, report.error
    assert report.wiki_pages == 2
    assert forbidden.kinds == []  # 显式快照零采集请求
    assert (root / what_library.WIKI_SNAPSHOT_DIRNAME).exists() is False


def test_wiki_integration_default_wiki_snapshot_dir_is_picked_up(tmp_path):
    """`data_dir/what/wiki-snapshot` 有清单就自动按双源建库（插件运行时不加配置项）。"""
    upstream = _WikiIntegrationGameKee()
    upstream.add(3001, "优叶", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    root = tmp_path / "data"
    _wiki_integration_write_wiki_snapshot(root / what_library.WIKI_SNAPSHOT_DIRNAME)
    library = what_library.WhatLibrary(
        root,
        fetch=upstream.fetch,
        clock=_WikiIntegrationClock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
    )
    assert library.wiki_snapshot is not None
    report = library.refresh()
    assert report.status == what_library.STATUS_PUBLISHED
    assert report.wiki_pages == 2


# ---------------------------------------------------------------- 8. /st_update 现场采集


def test_wiki_integration_operator_update_cold_start_collects_wiki_and_publishes_dual_source(tmp_path):
    """冷启动没有快照目录：`/st_update` 支路现场抓两族，再建双源库。

    断言的是库层契约：约定目录被写出一份完整快照、这一代同时含两源文章、
    采集进度经现有 emit 通道上报，且没有退回 GameKee 单源。
    """
    gamekee = _WikiIntegrationGameKee()
    gamekee.add(3001, "优叶", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    root = tmp_path / "data"
    wiki = _WikiIntegrationFakeWikiUpstream()
    snapshot_dir = root / what_library.WIKI_SNAPSHOT_DIRNAME
    assert not (snapshot_dir / "manifest.json").exists()

    library = what_library.WhatLibrary(
        root,
        fetch=gamekee.fetch,
        clock=_WikiIntegrationClock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_client=_wiki_integration_wiki_client_for(wiki),
    )
    assert library.wiki_snapshot is None  # 冷启动：约定的快照目录还没清单

    events: List[Dict[str, Any]] = []
    report = _wiki_integration_run_operator_update(library, events=events)
    assert report.status == what_library.STATUS_PUBLISHED, report.error
    assert report.wiki_pages == 2

    # 采集真的落到了约定目录：清单 + 活动两族正文
    assert (snapshot_dir / "manifest.json").is_file()
    manifest = json.loads((snapshot_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["totals"]["pages"] == 2
    assert manifest["source_policy"] == what_source_policy.SOURCE_POLICY
    bodies = sorted(path.name for path in (snapshot_dir / "pages").rglob("*.json"))
    assert len(bodies) == 2
    assert sorted(set(wiki.content_pageids)) == [5101, 5103]  # 冷启动确实抓了正文

    # 这一代是双源，不是 GameKee 单源
    conn = what_db.open_db(str(root / f"{report.generation}.sqlite3"), readonly=True)
    try:
        by_source = {
            row["source"]: row["n"]
            for row in conn.execute("SELECT source, COUNT(*) AS n FROM article GROUP BY source")
        }
        assert by_source[what_db.SOURCE_XTLRWIKI] == 2
        assert by_source[what_db.SOURCE_GAMEKEE] == 1
    finally:
        conn.close()

    assert any(event.get("stage") == "wiki" for event in events)
    collect_reason = next(reason for reason in report.reasons if reason["code"] == "wiki_collect")
    assert collect_reason["pages"] == 2
    assert collect_reason["fetched"] == 2
    assert collect_reason["reused"] == 0


def test_wiki_integration_operator_update_same_revision_reuses_wiki_bodies(tmp_path):
    """同修订不重抓正文：第二次 `/st_update` 只扫清单/修订，正文全复用。

    再改一页修订号，第三次只重抓那一页——「按修订复用」是采集器负责的，
    库层只需如实把 fetched/reused 报进这一代的结果。
    """
    gamekee = _WikiIntegrationGameKee()
    gamekee.add(3001, "优叶", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    root = tmp_path / "data"
    wiki = _WikiIntegrationFakeWikiUpstream()
    library = what_library.WhatLibrary(
        root,
        fetch=gamekee.fetch,
        clock=_WikiIntegrationClock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_client=_wiki_integration_wiki_client_for(wiki),
    )

    first = _wiki_integration_run_operator_update(library)
    assert first.status == what_library.STATUS_PUBLISHED, first.error
    assert wiki.content_pageids  # 首轮抓了正文

    wiki.content_pageids.clear()
    second = _wiki_integration_run_operator_update(library)
    assert second.status == what_library.STATUS_PUBLISHED, second.error
    assert wiki.content_pageids == []  # 同修订：正文零抓取
    assert second.wiki_pages == 2
    assert second.wiki_changed is False
    assert second.wiki_digest == first.wiki_digest
    collect_reason = next(reason for reason in second.reasons if reason["code"] == "wiki_collect")
    assert collect_reason["fetched"] == 0
    assert collect_reason["reused"] == 2

    # 只改道具页的修订号：只重抓那一页，其余仍复用
    wiki.pages[what_parse.WIKI_NS_ITEM]["revid"] = 6203
    wiki.content_pageids.clear()
    third = _wiki_integration_run_operator_update(library)
    assert third.status == what_library.STATUS_PUBLISHED, third.error
    assert wiki.content_pageids == [5103]
    collect_reason = next(reason for reason in third.reasons if reason["code"] == "wiki_collect")
    assert collect_reason["fetched"] == 1
    assert collect_reason["reused"] == 1
    assert third.wiki_changed is True


@pytest.mark.parametrize(
    ("failure", "expected_reason"),
    [("transport", "network_error"), ("rate_limited", "rate_limited")],
)
def test_wiki_integration_operator_update_wiki_collect_failure_keeps_old_generation(tmp_path, failure, expected_reason):
    """wiki 采集失败：不发布半成品、不静默退回单源，旧指针逐字节保留并如实报告。

    失败码固定 `wiki_collect_failed`，原因（网络错/429 用尽）写进 reasons 与 error，
    由插件现有的进度/失败报告通道送给操作员；旧快照清单也不被改写。
    """
    gamekee = _WikiIntegrationGameKee()
    gamekee.add(3001, "优叶", nodes=_WIKI_INTEGRATION_TRAVELER_NODES)
    root = tmp_path / "data"
    wiki = _WikiIntegrationFakeWikiUpstream()
    snapshot_dir = root / what_library.WIKI_SNAPSHOT_DIRNAME
    library = what_library.WhatLibrary(
        root,
        fetch=gamekee.fetch,
        clock=_WikiIntegrationClock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_client=_wiki_integration_wiki_client_for(wiki),
    )

    good = _wiki_integration_run_operator_update(library)
    assert good.status == what_library.STATUS_PUBLISHED, good.error
    pointer_before = (root / what_library.POINTER_NAME).read_bytes()
    manifest_before = (snapshot_dir / "manifest.json").read_bytes()

    wiki.fail = failure
    failed = _wiki_integration_run_operator_update(library)
    assert failed.status == what_library.STATUS_FAILED
    assert failed.error_code == "wiki_collect_failed"
    assert failed.stage == "wiki"
    assert failed.old_generation_ready is True
    assert failed.previous_generation == good.generation
    assert expected_reason in (failed.error or "")

    # 不发布、不切库、不退回单源：指针与原快照清单一个字节都没动
    assert (root / what_library.POINTER_NAME).read_bytes() == pointer_before
    assert _wiki_integration_pointer_of(root)["generation"] == good.generation
    assert len(_wiki_integration_generations_of(root)) == 1
    assert (snapshot_dir / "manifest.json").read_bytes() == manifest_before
    stopped = next(reason for reason in failed.reasons if reason["code"] == "wiki_collect_failed")
    assert expected_reason in stopped["detail"]

    # 旧代仍可读
    with library.open_current() as (conn, generation):
        assert generation.name == good.generation
        assert conn.execute("SELECT COUNT(*) FROM article").fetchone()[0] >= 1


if __name__ == "__main__":
    import pytest as _pytest

    args = sys.argv[1:] or ["-v"]
    raise SystemExit(_pytest.main([__file__, "-p", "no:cacheprovider", *args]))
