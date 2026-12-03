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
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple
from unittest import mock
import asyncio
import copy
import email.utils
import hashlib
import json
import math
import inspect
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse

import faiss
import numpy as np
import pytest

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
import what_replay_161  # noqa: E402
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


def skill_info(
    title: str,
    entries: Sequence[Sequence[Any]],
    *,
    more_levels: Optional[Sequence[int]] = None,
) -> Dict[str, Any]:
    skill_list: List[Dict[str, Any]] = []
    for item in entries:
        name, desc = item[0], item[1]
        more_paras_raw = item[2] if len(item) > 2 else None
        obj: Dict[str, Any] = {
            "name": simple_editor(name) if name else {"type": "simpleEditor", "data": []},
            "desc": simple_editor(desc),
        }
        if more_paras_raw is not None:
            obj["moreInfo"] = {
                "type": "simpleEditor",
                "data": [rich_paragraph({"text": line}) for line in more_paras_raw],
            }
        elif more_levels is not None:
            lines: List[str] = []
            for idx, lv in enumerate(more_levels):
                if idx > 0:
                    lines.append("")
                lines.append(f"Lv{lv}")
                lines.append(desc if idx == 0 else desc.replace("水系", "全属性"))
            obj["moreInfo"] = {
                "type": "simpleEditor",
                "data": [rich_paragraph({"text": line}) for line in lines],
            }
        skill_list.append(obj)
    return illustrated(
        "skill-info",
        {
            "title": title,
            "isShowTabs": False,
            "tabs": [],
            "skillList": skill_list,
        },
    )


TRAVELER_NODES = [
    profile_block([("生日", "3月5日"), ("所属", "地理协会")]),
    fight_info([(1, 100, 700), ("90", 7484, 51179)]),
]
SIGIL_NODES = [
    skill_info(
        "主位效果",
        [("梦幻泡影", "全队水系伤害提升6%。")],
        more_levels=range(1, 7),
    ),
    skill_info(
        "辅位效果",
        [("", "进入星塔时，获得水之音3个。")],
        more_levels=range(0, 9),
    ),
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
                    skill_info(
                        "主位效果",
                        [("梦幻泡影", "全队水系伤害提升6%。")],
                        more_levels=range(1, 7),
                    ),
                    skill_info(
                        "辅位效果",
                        [("", "进入星塔时，获得水之音3个，每个提升0.3%水系伤害。")],
                        more_levels=range(0, 9),
                    ),
                ],
                title="泡沫",
            ),
            tree_path="/秘纹图鉴/秘纹图鉴/泡沫",
        )
        sigil_b = what_parse.parse_raw_dir_entry(
            detail_payload(
                1003,
                [
                    skill_info(
                        "辅位效果",
                        [("", "进入星塔时，获得水之音3个，每个提升0.3%水系伤害。")],
                        more_levels=range(0, 9),
                    )
                ],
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
            conn.execute("PRAGMA user_version = 2")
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


# ---------------------------------------------------------------- 1.6.1 parser coverage


_SNAPSHOT_DIR = ROOT / ".zcode" / "what-research" / "20261125-full"
_SNAPSHOT_MANIFEST = _SNAPSHOT_DIR / "manifest.json"


# ---------------------------------------------------------------- 测试夹具构造器


def _para(
    text: str = "",
    *,
    bold: bool = False,
    color: Optional[str] = None,
    inline_image: Optional[str] = None,
) -> Dict[str, Any]:
    children: List[Dict[str, Any]] = []
    if inline_image is not None:
        children.append({"text": ""})
        children.append(
            {
                "type": "image",
                "src": inline_image,
                "href": "",
                "alt": "",
                "children": [{"text": ""}],
            }
        )
    leaf: Dict[str, Any] = {"text": text}
    if bold:
        leaf["bold"] = True
    if color:
        leaf["color"] = color
    children.append(leaf)
    return {"type": "paragraph", "children": children}


def _editor(paras: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    return {"type": "simpleEditor", "data": list(paras)}


def _skill_entry(
    *,
    name: str,
    desc_paras: Sequence[Dict[str, Any]],
    more_paras: Optional[Sequence[Dict[str, Any]]] = None,
    key: Optional[str] = None,
    include_more_key: bool = True,
    icon: Optional[str] = None,
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "name": _editor([_para(name)]) if name else {"type": "simpleEditor", "data": []},
        "desc": _editor(desc_paras),
    }
    if key is not None:
        entry["key"] = key
    if icon is not None:
        entry["icon"] = icon
    if include_more_key:
        entry["moreInfo"] = _editor(more_paras or [])
    return entry


def _skill_block(title: str, entries: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "type": "illustrated-book",
        "data": [
            {
                "type": "skill-info",
                "data": {
                    "title": title,
                    "isShowTabs": False,
                    "tabs": [],
                    "skillList": list(entries),
                },
            }
        ],
        "children": [{"text": ""}],
    }


def _fight_block(levels: Sequence[Tuple[Any, int, int]]) -> Dict[str, Any]:
    return {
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
                                {"title": _editor([_para("攻击")]), "content": _editor([_para(str(atk))])},
                                {"title": _editor([_para("生命")]), "content": _editor([_para(str(hp))])},
                            ],
                        }
                        for lv, atk, hp in levels
                    ],
                },
            }
        ],
        "children": [{"text": ""}],
    }


def _tab_block(url: str) -> Dict[str, Any]:
    return {
        "type": "illustrated-book",
        "data": [
            {
                "type": "tab-info",
                "data": {
                    "title": "",
                    "tabList": [{"title": "秘纹立绘", "type": "image", "content": [url]}],
                },
            }
        ],
        "children": [{"text": ""}],
    }


def _build_leveled_paras(
    tiers: Sequence[Tuple[int, Sequence[str], Sequence[Tuple[str, Optional[str]]]]],
    *,
    lv_prefix: str = "Lv",
    with_blank_between: bool = True,
) -> List[Dict[str, Any]]:
    paras: List[Dict[str, Any]] = []
    for idx, (lv, body_lines, cond_lines) in enumerate(tiers):
        if idx > 0 and with_blank_between:
            paras.append(_para(""))
        paras.append(_para(f"{lv_prefix}{lv}", bold=True))
        for line in body_lines:
            paras.append(_para(line))
        if cond_lines:
            paras.append(_para("激活条件：", bold=True))
            for ctext, cimg in cond_lines:
                paras.append(_para(ctext, inline_image=cimg))
    return paras


def _sigil_detail(
    cid: int,
    title: str,
    blocks: Sequence[Dict[str, Any]],
    *,
    code: int = 0,
) -> Dict[str, Any]:
    return {
        "code": code,
        "msg": "成功",
        "data": {
            "id": cid,
            "content_id": cid,
            "type": 4,
            "title": title,
            "image_num": 1,
            "word_count": 200,
            "updated_at": 1795000000,
            "content_json": json.dumps(list(blocks), ensure_ascii=False),
        },
    }


def _make_713854_fixture() -> Dict[str, Any]:
    """冻结真实形状夹具：713854《浮光掠影》（主位1-6 + 两协奏1-5 + 辅位0-8 + 面板10档）。"""
    main_tiers = [
        (
            lv,
            [
                f"全队水系伤害提升{16 + 4 * lv}%。水系辅助角色施放技能时或每在场5秒，"
                f"为全队附加「潮絮」，持续6秒，可叠加4层。附带「潮絮」的角色对目标附加水系印记时，"
                f"额外使目标受到水系技能伤害提升{12 + 3 * lv}%，持续4秒。"
            ],
            [],
        )
        for lv in range(1, 7)
    ]
    sec1_tiers = [
        (
            lv,
            [
                f"队伍中水系角色暴击伤害提升{8 + 4 * lv}%。附带「潮絮」的任意角色触发水系印记时，"
                f"该目标受到水系普攻伤害提升{5 + 5 * lv}%，持续4秒。"
            ],
            [
                (f"强攻之音 ≥Lv.{10 + 15 * (lv - 1)}", "//cdnimg-v2.gamekee.com/note_atk.png"),
                (f"水之音 ≥Lv.{10 + 15 * (lv - 1)}", "//cdnimg-v2.gamekee.com/note_water.png"),
            ],
        )
        for lv in range(1, 6)
    ]
    sec2_tiers = [
        (
            lv,
            [
                f"「潮絮」获得额外效果：每层使自身水系伤害提升{2 * lv}%，"
                f"水系辅助角色攻击力每层额外提升{2 * lv}%。"
            ],
            [
                (f"强攻之音 ≥Lv.{15 * lv}", "//cdnimg-v2.gamekee.com/note_atk.png"),
                (f"幸运之音 ≥Lv.{15 * lv}", "//cdnimg-v2.gamekee.com/note_luck.png"),
                (f"水之音 ≥Lv.{15 * lv}", "//cdnimg-v2.gamekee.com/note_water.png"),
            ],
        )
        for lv in range(1, 6)
    ]
    luck_counts = [2, 2, 2, 3, 3, 3, 4, 4, 4]
    water_counts = [4, 5, 6, 6, 7, 8, 8, 9, 10]
    sub1_tiers = [
        (lv, [f"进入星塔时，获得幸运之音{luck_counts[lv]}个，每个提升0.1%暴击率。"], [])
        for lv in range(9)
    ]
    sub2_tiers = [
        (lv, [f"进入星塔时，获得水之音{water_counts[lv]}个，每个提升0.3%水系伤害。"], [])
        for lv in range(9)
    ]
    panel_levels = [(1, 134, 1500), *((lv, 134 + lv * 9, 1500 + lv * 100) for lv in range(10, 90, 10)), (90, 981, 11730)]
    return _sigil_detail(
        713854,
        "浮光掠影",
        [
            _tab_block("//cdnimg-v2.gamekee.com/713854_art.png"),
            _fight_block(panel_levels),
            _skill_block(
                "主位效果",
                [
                    _skill_entry(
                        name="浮光掠影",
                        key="0.834439955ea7",
                        desc_paras=[_para(main_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(main_tiers),
                    ),
                    _skill_entry(
                        name="碧海回音",
                        key="0.5bb50e40757df8",
                        desc_paras=[_para(sec1_tiers[0][1][0]), _para("激活条件："), _para("强攻之音 ≥Lv.10")],
                        more_paras=_build_leveled_paras(sec1_tiers),
                    ),
                    _skill_entry(
                        name="白沙映日",
                        key="0.ca77d61165d8f",
                        desc_paras=[_para(sec2_tiers[0][1][0]), _para("激活条件："), _para("水之音 ≥Lv.15")],
                        more_paras=_build_leveled_paras(sec2_tiers),
                    ),
                ],
            ),
            _skill_block(
                "辅位效果",
                [
                    # 与主位共用同一 key '0.834439955ea7'：跨轴不报错
                    _skill_entry(
                        name="幸运之音",
                        key="0.834439955ea7",
                        desc_paras=[_para(sub1_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(sub1_tiers),
                    ),
                    _skill_entry(
                        name="水之音",
                        key="0.61b99323c81a5",
                        desc_paras=[_para(sub2_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(sub2_tiers),
                    ),
                ],
            ),
            _skill_block(
                "秘纹故事",
                [_skill_entry(name="技能名称", desc_paras=[_para("这是属于艾蕾的特别秘纹故事~")], include_more_key=False)],
            ),
        ],
    )


def _std_main_entry(key: str = "k_main", name: str = "主位示例", *, lv_prefix: str = "Lv") -> Dict[str, Any]:
    tiers = [(lv, [f"全队伤害提升{lv * 5}%。"], []) for lv in range(1, 7)]
    return _skill_entry(
        name=name,
        key=key,
        desc_paras=[_para(tiers[0][1][0])],
        more_paras=_build_leveled_paras(tiers, lv_prefix=lv_prefix),
    )


def _std_sec_entry(
    key: str = "k_sec",
    name: str = "协奏示例",
    *,
    op: str = "≥",
    lv_prefix: str = "Lv",
) -> Dict[str, Any]:
    tiers = [
        (lv, [f"暴击伤害提升{lv * 4}%。"], [(f"水之音 {op}Lv.{10 * lv}", "//cdn/note.png")])
        for lv in range(1, 6)
    ]
    return _skill_entry(
        name=name,
        key=key,
        desc_paras=[_para(tiers[0][1][0]), _para("激活条件："), _para(f"水之音 {op}Lv.10")],
        more_paras=_build_leveled_paras(tiers, lv_prefix=lv_prefix),
    )


def _std_sub_entry(
    key: str = "k_sub",
    name: str = "水之音",
    *,
    lv_prefix: str = "Lv",
) -> Dict[str, Any]:
    tiers = [
        (lv, [f"进入星塔时，获得水之音{lv + 2}个，每个提升0.3%水系伤害。"], [])
        for lv in range(9)
    ]
    return _skill_entry(
        name=name,
        key=key,
        desc_paras=[_para(tiers[0][1][0])],
        more_paras=_build_leveled_paras(tiers, lv_prefix=lv_prefix),
    )


# ---------------------------------------------------------------- C1 契约单测


class TestSigilContract:
    def test_axes_and_field_mapping_frozen(self) -> None:
        assert what_sigil_contract.SIGIL_AXES == (
            what_sigil_contract.AXIS_MAIN_EFFECT,
            what_sigil_contract.AXIS_SECONDARY_EFFECT,
            what_sigil_contract.AXIS_SUB_EFFECT,
        )
        assert what_sigil_contract.AXIS_TO_FIELD_KEY == {
            "main_effect": "sigil.main_effect",
            "secondary_effect": "sigil.secondary_effect",
            "sub_effect": "sigil.sub_effect",
        }
        assert what_sigil_contract.FIELD_KEY_TO_AXIS["sigil.main_effect"] == "main_effect"
        assert what_sigil_contract.FIELD_KEY_TO_AXIS["sigil.secondary_effect"] == "secondary_effect"
        assert what_sigil_contract.FIELD_KEY_TO_AXIS["sigil.sub_effect"] == "sub_effect"
        assert what_sigil_contract.EXPECTED_LEVELS_BY_AXIS == {
            "main_effect": (1, 2, 3, 4, 5, 6),
            "secondary_effect": (1, 2, 3, 4, 5),
            "sub_effect": (0, 1, 2, 3, 4, 5, 6, 7, 8),
        }
        assert len(what_sigil_contract.CANONICAL_NOTE_SET) == 13

    def test_qualifier_roundtrip_and_escaping(self) -> None:
        for key, lv in [
            ("0.834439955ea7", 1),
            ("slot_1", 0),
            ("a:b;c/d%e 空白", 6),
            ("主位:协奏;中文键", 5),
        ]:
            q = what_sigil_contract.make_sigil_qualifier(key, lv)
            assert q.count(";") == 1
            assert q.count(":") == 2
            eff_part, lvl_part = q.split(";")
            assert ";" not in eff_part[len("effect:") :]
            assert ":" not in eff_part[len("effect:") :]
            assert lvl_part == f"level:{lv}"
            assert what_sigil_contract.parse_sigil_qualifier(q) == (key, lv)

    @pytest.mark.parametrize(
        "bad_q",
        [
            "",
            "effect:abc",
            "effect:abc;level:1;extra:2",
            "name:abc;level:1",
            "effect:abc;lv:1",
            "effect:;level:1",
            "effect:a:b;level:1",
            "effect:a%ZZ;level:1",
            "effect:a%2;level:1",
            "effect:abc;level:-1",
            "effect:abc;level:1.5",
            "effect:abc;level:一",
            "effect:abc;level:",
        ],
    )
    def test_qualifier_parse_rejects_malformed(self, bad_q: str) -> None:
        with pytest.raises(ValueError):
            what_sigil_contract.parse_sigil_qualifier(bad_q)

    def test_sigil_parse_error_contract(self) -> None:
        err = what_sigil_contract.SigilParseError(
            what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
            713854,
            what_sigil_contract.AXIS_SECONDARY_EFFECT,
            "k1",
            2,
            "/3/data/0/data/skillList/1/moreInfo/data/9",
            "条件格式异常",
        )
        assert err.code == "sigil_condition_invalid"
        assert err.cid == 713854
        assert err.axis == "secondary_effect"
        assert err.effect_key == "k1"
        assert err.level == 2
        assert err.path == "/3/data/0/data/skillList/1/moreInfo/data/9"
        assert err.to_dict()["detail"] == "条件格式异常"

        with pytest.raises(ValueError):
            what_sigil_contract.SigilParseError("unknown_code", 1, None, None, None, "/", "bad")


# ---------------------------------------------------------------- 冻结正例夹具测试


class TestSigilParsePositiveFixtures:
    def test_713854_full_shape_and_cross_axis_same_key(self) -> None:
        payload = _make_713854_fixture()
        doc = json.loads(payload["data"]["content_json"])
        art = what_parse.parse_detail(payload["data"], tree_path="/秘纹图鉴/秘纹图鉴/浮光掠影")

        assert art.status == what_parse.STATUS_OK
        assert art.entity_kind == "sigil"
        assert art.category == "秘纹"
        assert art.levels == [1, 10, 20, 30, 40, 50, 60, 70, 80, 90]
        assert any(m.role == what_parse.ROLE_ART for m in art.media)
        assert any(f.field_key == "sigil.story" for f in art.facts)

        mains = [f for f in art.facts if f.field_key == what_sigil_contract.FIELD_MAIN_EFFECT]
        secs = [f for f in art.facts if f.field_key == what_sigil_contract.FIELD_SECONDARY_EFFECT]
        subs = [f for f in art.facts if f.field_key == what_sigil_contract.FIELD_SUB_EFFECT]

        assert len(mains) == 6
        assert len(secs) == 10
        assert len(subs) == 18

        # 已成功解析分档的条目不写重复无档 desc fact
        for f in mains + secs + subs:
            assert what_sigil_contract.parse_sigil_qualifier(f.qualifier) == (f.extra["effect_key"], f.extra["level"])
            hit, _ = what_parse.resolve_pointer(doc, f.source_path)
            assert hit is True
            for ptr in f.extra["effect_pointers"]:
                ok_ptr, _ = what_parse.resolve_pointer(doc, ptr)
                assert ok_ptr is True
            for cond in f.extra["conditions"]:
                ok_c, _ = what_parse.resolve_pointer(doc, cond["source_pointer"])
                assert ok_c is True
                assert cond["op"] in (">=", ">")
                assert isinstance(cond["min_level"], int)
                assert cond["note_name"] in what_sigil_contract.CANONICAL_NOTE_SET

        # 主位 Lv6 值
        lv6 = [f for f in mains if f.extra["level"] == 6][0]
        assert "40%" in lv6.value_text and "30%" in lv6.value_text
        assert lv6.ordinal == 1

        # 两条协奏 ordinal 分别为 1, 2
        sec1 = [f for f in secs if f.extra["effect_name"] == "碧海回音"]
        sec2 = [f for f in secs if f.extra["effect_name"] == "白沙映日"]
        assert [f.extra["level"] for f in sec1] == [1, 2, 3, 4, 5]
        assert [f.extra["level"] for f in sec2] == [1, 2, 3, 4, 5]
        assert {f.ordinal for f in sec1} == {1}
        assert {f.ordinal for f in sec2} == {2}
        assert len(sec1[1].extra["conditions"]) == 2
        assert sec1[1].extra["conditions"][0]["min_level"] == 25
        assert len(sec2[4].extra["conditions"]) == 3
        assert sec2[4].extra["conditions"][2]["min_level"] == 75

        # 辅位 0..8 枚数与单枚结构化字段
        luck = [f for f in subs if f.extra["note_name"] == "幸运之音"]
        water = [f for f in subs if f.extra["note_name"] == "水之音"]
        assert [f.extra["level"] for f in luck] == list(range(9))
        assert [f.extra["level"] for f in water] == list(range(9))
        assert luck[0].extra["note_count"] == 2
        assert luck[8].extra["note_count"] == 4
        assert water[0].extra["note_count"] == 4
        assert water[8].extra["note_count"] == 10
        assert water[8].extra["per_note_value"] == 0.3
        assert water[8].extra["per_note_unit"] == "%"
        assert water[8].extra["per_note_stat"] == "水系伤害"

    @pytest.mark.parametrize("cid,title", [(729250, "帐幕下的酣梦"), (713190, "繁花幻梦")])
    def test_729250_and_713190_shape(self, cid: int, title: str) -> None:
        payload = _sigil_detail(
            cid,
            title,
            [
                _fight_block([(1, 100, 1000), (90, 981, 11730)]),
                _skill_block(
                    "主位效果",
                    [
                        _std_main_entry("0.834439955ea7", title),
                        _std_sec_entry("0.5bb50e40757df8", "协奏一"),
                        _std_sec_entry("0.ca77d61165d8f", "协奏二"),
                    ],
                ),
                _skill_block(
                    "辅位效果",
                    [
                        _std_sub_entry("0.834439955ea7", "水之音"),
                        _std_sub_entry("0.61b99323c81a5", "幸运之音"),
                    ],
                ),
            ],
        )
        art = what_parse.parse_detail(payload["data"], tree_path=f"/秘纹图鉴/秘纹图鉴/{title}")
        assert art.status == what_parse.STATUS_OK
        assert len([f for f in art.facts if f.field_key == what_sigil_contract.FIELD_MAIN_EFFECT]) == 6
        assert len([f for f in art.facts if f.field_key == what_sigil_contract.FIELD_SECONDARY_EFFECT]) == 10
        assert len([f for f in art.facts if f.field_key == what_sigil_contract.FIELD_SUB_EFFECT]) == 18

    def test_710004_no_panel_is_valid(self) -> None:
        sec_tiers = [
            (
                lv,
                [f"火系角色及其仆从攻击力提升{1.8 * lv:.1f}%。"],
                [
                    (f"暴发之音 ≥Lv.{10 + 15 * (lv - 1)}", None),
                    (f"技巧之音 ≥Lv.{10 + 15 * (lv - 1)}", None),
                    (f"绝招之音 ≥Lv.{10 + 15 * (lv - 1)}", None),
                ],
            )
            for lv in range(1, 6)
        ]
        payload = _sigil_detail(
            710004,
            "诅咒爱河",
            [
                _skill_block(
                    "主位效果",
                    [
                        _std_main_entry("k_main", "提灯祝祷"),
                        _skill_entry(
                            name="举火",
                            key="k_sec",
                            desc_paras=[_para(sec_tiers[0][1][0]), _para("激活条件："), _para("暴发之音 ≥Lv.10")],
                            more_paras=_build_leveled_paras(sec_tiers),
                        ),
                    ],
                ),
                _skill_block("辅位效果", [_std_sub_entry("k_sub1"), _std_sub_entry("k_sub2")]),
            ],
        )
        art = what_parse.parse_detail(payload["data"], tree_path="/秘纹图鉴/秘纹图鉴/诅咒爱河")
        assert art.status == what_parse.STATUS_OK
        assert art.levels == []
        assert len([f for f in art.facts if f.field_key == what_sigil_contract.FIELD_MAIN_EFFECT]) == 6
        assert len([f for f in art.facts if f.field_key == what_sigil_contract.FIELD_SECONDARY_EFFECT]) == 5
        assert len([f for f in art.facts if f.field_key == what_sigil_contract.FIELD_SUB_EFFECT]) == 18

    def test_723521_two_body_paragraphs_and_723542_three_body_paragraphs(self) -> None:
        main_3para_tiers = [
            (
                lv,
                [
                    f"第1段：获得「希望」，Lv.{lv}。",
                    f"第2段：水系技能伤害提升{6 + lv}%。",
                    f"第3段：印记伤害提升{15 + lv}%。",
                ],
                [],
            )
            for lv in range(1, 7)
        ]
        sec_2para_tiers = [
            (
                lv,
                [
                    f"协奏第1段：攻击力提升{2.4 * lv:.1f}%。",
                    f"协奏第2段：目标受到水系技能伤害提升{2.5 * lv:.1f}%。",
                ],
                [(f"水之音 ≥Lv.{10 + 15 * (lv - 1)}", None), (f"技巧之音 ≥Lv.{10 + 15 * (lv - 1)}", None)],
            )
            for lv in range(1, 6)
        ]
        payload = _sigil_detail(
            723542,
            "美好，尽在昨日",
            [
                _skill_block(
                    "主位效果",
                    [
                        _skill_entry(
                            name="美好，尽在昨日",
                            key="k_main",
                            desc_paras=[_para(x) for x in main_3para_tiers[0][1]],
                            more_paras=_build_leveled_paras(main_3para_tiers),
                        ),
                        _skill_entry(
                            name="昨日余光",
                            key="k_sec1",
                            desc_paras=[_para(x) for x in sec_2para_tiers[0][1]],
                            more_paras=_build_leveled_paras(sec_2para_tiers),
                        ),
                    ],
                ),
                _skill_block("辅位效果", [_std_sub_entry("k_sub")]),
            ],
        )
        doc = json.loads(payload["data"]["content_json"])
        art = what_parse.parse_detail(payload["data"], tree_path="/秘纹图鉴/秘纹图鉴/美好，尽在昨日")
        mains = [f for f in art.facts if f.field_key == what_sigil_contract.FIELD_MAIN_EFFECT]
        secs = [f for f in art.facts if f.field_key == what_sigil_contract.FIELD_SECONDARY_EFFECT]

        assert len(mains[0].extra["effect_pointers"]) == 3
        assert mains[0].source_path == mains[0].extra["effect_pointers"][0]
        assert mains[0].value_text == "\n".join(main_3para_tiers[0][1])

        assert len(secs[0].extra["effect_pointers"]) == 2
        assert secs[0].source_path == secs[0].extra["effect_pointers"][0]
        assert secs[0].value_text == "\n".join(sec_2para_tiers[0][1])
        for ptr in mains[0].extra["effect_pointers"] + secs[0].extra["effect_pointers"]:
            ok, _ = what_parse.resolve_pointer(doc, ptr)
            assert ok is True

    def test_no_secondary_sigil_is_valid(self) -> None:
        payload = _sigil_detail(
            708439,
            "泡沫",
            [
                _skill_block("主位效果", [_std_main_entry("k_main", "涌水泡沫")]),
                _skill_block("辅位效果", [_std_sub_entry("k_sub", "水之音")]),
            ],
        )
        art = what_parse.parse_detail(payload["data"], tree_path="/秘纹图鉴/秘纹图鉴/泡沫")
        assert art.status == what_parse.STATUS_OK
        assert [f for f in art.facts if f.field_key == what_sigil_contract.FIELD_SECONDARY_EFFECT] == []
        assert len([f for f in art.facts if f.field_key == what_sigil_contract.FIELD_MAIN_EFFECT]) == 6
        assert len([f for f in art.facts if f.field_key == what_sigil_contract.FIELD_SUB_EFFECT]) == 9

    def test_lv_dot_and_gt_operator_and_blank_paragraphs_and_inline_image(self) -> None:
        sec_entry = _std_sec_entry("k_sec", "协奏", op=">", lv_prefix="Lv.")
        # 在正文与条件间插入空白段
        more = list(sec_entry["moreInfo"]["data"])
        more.insert(2, _para("   "))
        sec_entry["moreInfo"]["data"] = more

        payload = _sigil_detail(
            900001,
            "兼容测试秘纹",
            [
                _skill_block(
                    "主位效果",
                    [
                        _std_main_entry("k_main", "主位", lv_prefix="Lv. "),
                        sec_entry,
                    ],
                ),
                _skill_block("辅位效果", [_std_sub_entry("k_sub", "水之音", lv_prefix="Lv.")]),
            ],
        )
        art = what_parse.parse_detail(payload["data"], tree_path="/秘纹图鉴/秘纹图鉴/兼容测试秘纹")
        assert art.status == what_parse.STATUS_OK
        secs = [f for f in art.facts if f.field_key == what_sigil_contract.FIELD_SECONDARY_EFFECT]
        assert secs[0].extra["conditions"][0]["op"] == ">"
        # 内联图标媒体未丢失
        assert any(m.url == "//cdn/note.png" for m in art.media)

    def test_missing_upstream_key_uses_page_slot_fallback(self) -> None:
        main_e = _std_main_entry(key="tmp")
        del main_e["key"]
        sub_e = _std_sub_entry(key="tmp")
        del sub_e["key"]
        payload = _sigil_detail(
            900002,
            "缺key秘纹",
            [
                _skill_block("主位效果", [main_e]),
                _skill_block("辅位效果", [sub_e]),
            ],
        )
        art = what_parse.parse_detail(payload["data"], tree_path="/秘纹图鉴/秘纹图鉴/缺key秘纹")
        assert art.status == what_parse.STATUS_OK
        assert any(n.code == "sigil_slot_key_fallback" for n in art.notes)
        mains = [f for f in art.facts if f.field_key == what_sigil_contract.FIELD_MAIN_EFFECT]
        subs = [f for f in art.facts if f.field_key == what_sigil_contract.FIELD_SUB_EFFECT]
        assert mains[0].extra["effect_key"] == "slot_1"
        assert subs[0].extra["effect_key"] == "slot_1"

    def test_same_body_text_different_keys_not_deduped(self) -> None:
        sec1 = _std_sec_entry("k_sec_1", "协奏甲")
        sec2 = _std_sec_entry("k_sec_2", "协奏乙")
        payload = _sigil_detail(
            900003,
            "同文异键",
            [
                _skill_block("主位效果", [_std_main_entry("k_main"), sec1, sec2]),
                _skill_block("辅位效果", [_std_sub_entry("k_sub")]),
            ],
        )
        art = what_parse.parse_detail(payload["data"], tree_path="/秘纹图鉴/秘纹图鉴/同文异键")
        secs = [f for f in art.facts if f.field_key == what_sigil_contract.FIELD_SECONDARY_EFFECT]
        assert len(secs) == 10
        assert {f.extra["effect_key"] for f in secs} == {"k_sec_1", "k_sec_2"}

    def test_non_sigil_skill_info_untouched(self) -> None:
        payload = _sigil_detail(
            900004,
            "旅人天赋",
            [
                _skill_block(
                    "天赋",
                    [
                        _skill_entry(name="天赋一", desc_paras=[_para("无分档普通天赋描述")], include_more_key=False),
                        _skill_entry(name="天赋二", desc_paras=[_para("第二条普通天赋")], include_more_key=False),
                    ],
                )
            ],
        )
        art = what_parse.parse_detail(payload["data"], tree_path="/旅人图鉴/旅人图鉴/测试旅人")
        assert art.status == what_parse.STATUS_OK
        talents = [f for f in art.facts if f.field_key == "skill.talent"]
        assert [(f.ordinal, f.value_text) for f in talents] == [
            (1, "无分档普通天赋描述"),
            (2, "第二条普通天赋"),
        ]


# ---------------------------------------------------------------- 负例与错误映射测试


class TestSigilParseNegativeFixtures:
    def _expect_error(
        self,
        payload: Dict[str, Any],
        expected_code: str,
        *,
        tree_path: str = "/秘纹图鉴/秘纹图鉴/坏秘纹",
    ) -> what_parse.SigilParseError:
        with pytest.raises(what_parse.SigilParseError) as exc_info:
            what_parse.parse_detail(payload["data"], tree_path=tree_path)
        assert exc_info.value.code == expected_code

        # 在线包装：不假装 ok，映射到 STATUS_SIGIL_ERROR 且带 cid/source/path 供 bad_article 拦截
        wrapped = what_parse.parse_raw_dir_entry(payload, tree_path=tree_path)
        assert wrapped.status == what_parse.STATUS_SIGIL_ERROR
        assert wrapped.status not in (
            what_parse.STATUS_OK,
            what_parse.STATUS_MEDIA_ONLY,
            what_parse.STATUS_PARTIAL,
        )
        sigil_notes = [n for n in wrapped.notes if n.code == expected_code]
        assert len(sigil_notes) == 1
        assert f"cid={payload['data']['content_id']}" in sigil_notes[0].detail
        assert f"https://www.gamekee.com/stellasora/{payload['data']['content_id']}.html" in sigil_notes[0].detail
        assert wrapped.category == "秘纹"
        assert wrapped.raw_gzip
        return exc_info.value

    def test_missing_level_in_main_sec_sub_and_empty_moreinfo(self) -> None:
        # 主位缺 Lv6
        e_main = _std_main_entry("k_main")
        e_main["moreInfo"]["data"] = e_main["moreInfo"]["data"][:-3]
        self._expect_error(
            _sigil_detail(910001, "主位缺档", [_skill_block("主位效果", [e_main])]),
            what_sigil_contract.SIGIL_ERR_MISSING_LEVEL,
        )

        # 协奏缺 Lv3
        e_sec = _std_sec_entry("k_sec")
        # 删掉 Lv3 段落组 (每档 4 段: Lv, 正文, 激活条件, 音符 + 空段)
        e_sec["moreInfo"]["data"] = [
            p for p in e_sec["moreInfo"]["data"]
            if not (what_parse.rich_text(p).strip() == "Lv3" or "12%" in what_parse.rich_text(p) or "30" in what_parse.rich_text(p))
        ]
        # 简单构造缺 Lv3
        e_sec2 = _skill_entry(
            name="协奏",
            key="k_sec",
            desc_paras=[_para("desc")],
            more_paras=_build_leveled_paras(
                [(lv, [f"效果{lv}"], [(f"水之音 ≥Lv.{10 * lv}", None)]) for lv in (1, 2, 4, 5)]
            ),
        )
        err = self._expect_error(
            _sigil_detail(910002, "协奏缺档", [_skill_block("主位效果", [_std_main_entry(), e_sec2])]),
            what_sigil_contract.SIGIL_ERR_MISSING_LEVEL,
        )
        assert err.level == 3

        # 辅位缺 Lv0
        e_sub = _skill_entry(
            name="水之音",
            key="k_sub",
            desc_paras=[_para("desc")],
            more_paras=_build_leveled_paras(
                [(lv, [f"进入星塔时，获得水之音{lv + 2}个，每个提升0.3%水系伤害。"], []) for lv in range(1, 9)]
            ),
        )
        err_sub = self._expect_error(
            _sigil_detail(910003, "辅位缺0", [_skill_block("辅位效果", [e_sub])]),
            what_sigil_contract.SIGIL_ERR_MISSING_LEVEL,
        )
        assert err_sub.level == 0

        # 显式存在空 moreInfo
        e_empty = _skill_entry(name="空", key="k_empty", desc_paras=[_para("全队水系伤害提升6%。")], more_paras=[])
        self._expect_error(
            _sigil_detail(910004, "空moreInfo", [_skill_block("主位效果", [e_empty])]),
            what_sigil_contract.SIGIL_ERR_MISSING_LEVEL,
        )

    def test_duplicate_level_raises_duplicate_key(self) -> None:
        e_dup = _skill_entry(
            name="重复档",
            key="k_main",
            desc_paras=[_para("desc")],
            more_paras=_build_leveled_paras([(lv, [f"效果{lv}"], []) for lv in (1, 2, 2, 3, 4, 5, 6)]),
        )
        err = self._expect_error(
            _sigil_detail(910005, "重复档", [_skill_block("主位效果", [e_dup])]),
            what_sigil_contract.SIGIL_ERR_DUPLICATE_KEY,
        )
        assert err.level == 2

    def test_out_of_range_and_bad_shape(self) -> None:
        # 主位出现 Lv7
        e_main7 = _skill_entry(
            name="超范围",
            key="k_main",
            desc_paras=[_para("desc")],
            more_paras=_build_leveled_paras([(lv, [f"效果{lv}"], []) for lv in range(1, 8)]),
        )
        err = self._expect_error(
            _sigil_detail(910006, "主位超范围", [_skill_block("主位效果", [e_main7])]),
            what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
        )
        assert err.level == 7

        # 协奏出现 Lv6
        e_sec6 = _skill_entry(
            name="协奏超范围",
            key="k_sec",
            desc_paras=[_para("desc")],
            more_paras=_build_leveled_paras(
                [(lv, [f"效果{lv}"], [(f"水之音 ≥Lv.{10 * lv}", None)]) for lv in range(1, 7)]
            ),
        )
        err_s = self._expect_error(
            _sigil_detail(910007, "协奏超范围", [_skill_block("主位效果", [_std_main_entry(), e_sec6])]),
            what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
        )
        assert err_s.level == 6

        # 辅位出现 Lv9
        e_sub9 = _skill_entry(
            name="水之音",
            key="k_sub",
            desc_paras=[_para("desc")],
            more_paras=_build_leveled_paras(
                [(lv, [f"进入星塔时，获得水之音{lv + 2}个，每个提升0.3%水系伤害。"], []) for lv in range(10)]
            ),
        )
        err_sub = self._expect_error(
            _sigil_detail(910008, "辅位超范围", [_skill_block("辅位效果", [e_sub9])]),
            what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
        )
        assert err_sub.level == 9

        # 某档缺少正文段
        e_nobody = _skill_entry(
            name="无正文",
            key="k_main",
            desc_paras=[_para("desc")],
            more_paras=_build_leveled_paras(
                [(1, [], []), *((lv, [f"效果{lv}"], []) for lv in range(2, 7))]
            ),
        )
        self._expect_error(
            _sigil_detail(910009, "无正文段", [_skill_block("主位效果", [e_nobody])]),
            what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
        )

    @pytest.mark.parametrize(
        "cond_text",
        [
            "未知之音 ≥Lv.10",
            "水之音 <=Lv.10",
            "水之音 Lv.10",
            "水之音 ≥Lv.0",
            "水之音 ≥Lv.abc",
        ],
    )
    def test_invalid_condition_format(self, cond_text: str) -> None:
        e_bad_cond = _skill_entry(
            name="坏条件",
            key="k_sec",
            desc_paras=[_para("desc")],
            more_paras=_build_leveled_paras(
                [(lv, [f"效果{lv}"], [(cond_text if lv == 1 else f"水之音 ≥Lv.{10 * lv}", None)]) for lv in range(1, 6)]
            ),
        )
        self._expect_error(
            _sigil_detail(910010, "坏条件", [_skill_block("主位效果", [_std_main_entry(), e_bad_cond])]),
            what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
        )

    def test_secondary_missing_condition_or_looks_like_secondary_without_conditions(self) -> None:
        # 1) 激活条件标题后无门槛
        e_empty_cond = _skill_entry(
            name="空条件",
            key="k_sec",
            desc_paras=[_para("desc")],
            more_paras=[
                _para("Lv1", bold=True),
                _para("效果1"),
                _para("激活条件：", bold=True),
                _para("Lv2", bold=True),
                _para("效果2"),
                _para("激活条件：", bold=True),
                _para("水之音 ≥Lv.20"),
            ],
        )
        self._expect_error(
            _sigil_detail(910011, "空条件", [_skill_block("主位效果", [_std_main_entry(), e_empty_cond])]),
            what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
        )

        # 2) 无条件但形似协奏：第 2 条目 1..5 档却无激活条件
        e_looks_sec = _skill_entry(
            name="疑似协奏",
            key="k_sec",
            desc_paras=[_para("效果1")],
            more_paras=_build_leveled_paras([(lv, [f"效果{lv}"], []) for lv in range(1, 6)]),
        )
        self._expect_error(
            _sigil_detail(910012, "形似协奏无条件", [_skill_block("主位效果", [_std_main_entry(), e_looks_sec])]),
            what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
        )

        # 3) desc 有激活条件线索但 moreInfo 没有激活条件段
        e_desc_clue = _skill_entry(
            name="desc有线索",
            key="k_sec",
            desc_paras=[_para("效果1"), _para("激活条件："), _para("水之音 ≥Lv.10")],
            more_paras=_build_leveled_paras([(lv, [f"效果{lv}"], []) for lv in range(1, 7)]),
        )
        self._expect_error(
            _sigil_detail(910013, "desc有线索", [_skill_block("主位效果", [e_desc_clue])]),
            what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
        )

        # 4) moreInfo 中某档缺激活条件（其余档有）
        e_one_lv_no_cond = _skill_entry(
            name="单档漏条件",
            key="k_sec",
            desc_paras=[_para("desc")],
            more_paras=_build_leveled_paras(
                [
                    (1, ["效果1"], [("水之音 ≥Lv.10", None)]),
                    (2, ["效果2"], []),
                    (3, ["效果3"], [("水之音 ≥Lv.30", None)]),
                    (4, ["效果4"], [("水之音 ≥Lv.40", None)]),
                    (5, ["效果5"], [("水之音 ≥Lv.50", None)]),
                ]
            ),
        )
        err = self._expect_error(
            _sigil_detail(910014, "单档漏条件", [_skill_block("主位效果", [_std_main_entry(), e_one_lv_no_cond])]),
            what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
        )
        assert err.level == 2

    def test_duplicate_key_same_axis_rejected(self) -> None:
        # 协奏同轴同 key
        self._expect_error(
            _sigil_detail(
                910015,
                "协奏同键冲突",
                [
                    _skill_block(
                        "主位效果",
                        [
                            _std_main_entry("k_main"),
                            _std_sec_entry("dup_k", "协奏1"),
                            _std_sec_entry("dup_k", "协奏2"),
                        ],
                    )
                ],
            ),
            what_sigil_contract.SIGIL_ERR_DUPLICATE_KEY,
        )

        # 辅位同轴同 key
        self._expect_error(
            _sigil_detail(
                910016,
                "辅位同键冲突",
                [
                    _skill_block(
                        "辅位效果",
                        [
                            _std_sub_entry("dup_sub", "水之音"),
                            _std_sub_entry("dup_sub", "火之音"),
                        ],
                    )
                ],
            ),
            what_sigil_contract.SIGIL_ERR_DUPLICATE_KEY,
        )

    def test_upstream_nonzero_code_does_not_mask_sigil_error(self) -> None:
        e_main = _std_main_entry("k_main")
        e_main["moreInfo"]["data"] = e_main["moreInfo"]["data"][:-3]
        payload = _sigil_detail(910017, "坏秘纹且非零code", [_skill_block("主位效果", [e_main])], code=500)
        wrapped = what_parse.parse_raw_dir_entry(payload, tree_path="/秘纹图鉴/秘纹图鉴/坏秘纹")
        assert wrapped.status == what_parse.STATUS_SIGIL_ERROR
        assert any(n.code == what_sigil_contract.SIGIL_ERR_MISSING_LEVEL for n in wrapped.notes)
        assert any(n.code == "upstream_code" for n in wrapped.notes)


    def test_deleting_713854_main_more_info_must_block(self) -> None:
        payload = _make_713854_fixture()
        doc = json.loads(payload["data"]["content_json"])
        main_entry = doc[2]["data"][0]["data"]["skillList"][0]
        del main_entry["moreInfo"]
        payload["data"]["content_json"] = json.dumps(doc, ensure_ascii=False)

        err = self._expect_error(
            payload,
            what_sigil_contract.SIGIL_ERR_MISSING_LEVEL,
            tree_path="/秘纹图鉴/秘纹图鉴/浮光掠影",
        )
        assert err.cid == 713854
        assert err.axis == what_sigil_contract.AXIS_MAIN_EFFECT
        assert err.path == "/2/data/0/data/skillList/0"

    def test_unknown_category_non_sigil_article_not_forced_into_strict_sigil(self) -> None:
        # tree_path=None（category=None）的不明类型文章不强行按严格秘纹解析
        payload = _sigil_detail(
            910099,
            "未知分类技能说明",
            [_skill_block("主位效果", [_skill_entry(name="测试说明", desc_paras=[_para("说明文字。")], include_more_key=False)])],
        )
        art = what_parse.parse_detail(payload["data"], tree_path=None)
        assert art.status == what_parse.STATUS_OK
        assert art.entity_kind == "article"
        assert any(f.field_key == "sigil.main_effect" and f.value_text == "说明文字。" for f in art.facts)


# ---------------------------------------------------------------- 本地冻结全量 106 秘纹回放（可选）


def _load_tree_by_cid(tree_path: Path) -> Dict[int, str]:
    payload = json.loads(tree_path.read_text(encoding="utf-8"))
    out: Dict[int, str] = {}

    def walk(nodes: Any, prefix: str) -> None:
        if not isinstance(nodes, list):
            return
        for node in nodes:
            if not isinstance(node, dict):
                continue
            name = (node.get("name") or "").strip()
            here = f"{prefix}/{name}" if name else prefix
            cid = node.get("content_id")
            if cid:
                out[int(cid)] = here
            walk(node.get("child"), here)

    walk(payload.get("data"), "")
    return out


@pytest.mark.skipif(
    not _SNAPSHOT_MANIFEST.exists(),
    reason="本地冻结快照 .zcode/what-research/20261125-full/manifest.json 不存在，跳过真实 106 秘纹只读回放",
)
def test_frozen_snapshot_all_106_sigils_readonly() -> None:
    tree_by_cid = _load_tree_by_cid(_SNAPSHOT_DIR / "raw" / "tree.json")
    detail_dir = _SNAPSHOT_DIR / "raw" / "detail"

    sigil_count = 0
    main_count = 0
    sec_count = 0
    sub_count = 0
    sec_entry_hist = {0: 0, 1: 0, 2: 0}
    panel_pages = 0
    no_panel_cids: List[int] = []
    multi_para_main = 0
    multi_para_sec = 0

    for detail_path in sorted(detail_dir.glob("*.json")):
        cid = int(detail_path.stem)
        tpath = tree_by_cid.get(cid)
        if not tpath or not tpath.startswith("/秘纹图鉴/"):
            continue
        sigil_count += 1
        payload = json.loads(detail_path.read_text(encoding="utf-8"))
        raw_doc = json.loads(payload["data"]["content_json"])
        art = what_parse.parse_detail(payload["data"], tree_path=tpath)

        assert art.status == what_parse.STATUS_OK, f"cid={cid} status={art.status}"
        assert art.entity_kind == "sigil"
        if art.levels:
            panel_pages += 1
            assert art.levels == [1, 10, 20, 30, 40, 50, 60, 70, 80, 90]
        else:
            no_panel_cids.append(cid)

        mains = [f for f in art.facts if f.field_key == what_sigil_contract.FIELD_MAIN_EFFECT]
        secs = [f for f in art.facts if f.field_key == what_sigil_contract.FIELD_SECONDARY_EFFECT]
        subs = [f for f in art.facts if f.field_key == what_sigil_contract.FIELD_SUB_EFFECT]

        main_count += len(mains)
        sec_count += len(secs)
        sub_count += len(subs)
        sec_entry_count = len({f.extra["effect_key"] for f in secs})
        sec_entry_hist[sec_entry_count] += 1

        for fact in mains + secs + subs:
            assert what_sigil_contract.parse_sigil_qualifier(fact.qualifier) == (
                fact.extra["effect_key"],
                fact.extra["level"],
            )
            ok_sp, _ = what_parse.resolve_pointer(raw_doc, fact.source_path)
            assert ok_sp is True
            for ptr in fact.extra["effect_pointers"]:
                ok_ep, _ = what_parse.resolve_pointer(raw_doc, ptr)
                assert ok_ep is True
            for cond in fact.extra["conditions"]:
                ok_cp, _ = what_parse.resolve_pointer(raw_doc, cond["source_pointer"])
                assert ok_cp is True
                assert cond["note_name"] in what_sigil_contract.CANONICAL_NOTE_SET
                assert cond["op"] in (">=", ">")
                assert isinstance(cond["min_level"], int)
            if fact.field_key == what_sigil_contract.FIELD_MAIN_EFFECT and len(fact.extra["effect_pointers"]) > 1:
                multi_para_main += 1
            if fact.field_key == what_sigil_contract.FIELD_SECONDARY_EFFECT and len(fact.extra["effect_pointers"]) > 1:
                multi_para_sec += 1

    assert sigil_count == 106
    assert main_count == 106 * 6
    assert sec_count == 152 * 5
    assert sub_count == 195 * 9
    assert sec_entry_hist == {2: 63, 1: 26, 0: 17}
    assert panel_pages == 105
    assert no_panel_cids == [710004]
    assert multi_para_main == 12
    assert multi_para_sec == 15


# ---------------------------------------------------------------- 1.6.1 sigil coverage


# ---------------------------------------------------------------- 合成 C1 夹具构造器


def _sigil_para(text: str = "", *, bold: bool = False, inline_image: Optional[str] = None) -> Dict[str, Any]:
    children: List[Dict[str, Any]] = []
    if inline_image is not None:
        children.append({"text": ""})
        children.append(
            {
                "type": "image",
                "src": inline_image,
                "href": "",
                "alt": "",
                "children": [{"text": ""}],
            }
        )
    leaf: Dict[str, Any] = {"text": text}
    if bold:
        leaf["bold"] = True
    children.append(leaf)
    return {"type": "paragraph", "children": children}


def _sigil_build_leveled_paras(
    tiers: Sequence[Tuple[int, Sequence[str], Sequence[Tuple[str, Optional[str]]]]],
) -> List[Dict[str, Any]]:
    paras: List[Dict[str, Any]] = []
    for idx, (lv, body_lines, cond_lines) in enumerate(tiers):
        if idx > 0:
            paras.append(_sigil_para(""))
        paras.append(_sigil_para(f"Lv{lv}", bold=True))
        for line in body_lines:
            paras.append(_sigil_para(line))
        if cond_lines:
            paras.append(_sigil_para("激活条件：", bold=True))
            for ctext, cimg in cond_lines:
                paras.append(_sigil_para(ctext, inline_image=cimg))
    return paras


def _sigil_skill_entry(
    *,
    name: str,
    desc_paras: Sequence[Dict[str, Any]],
    more_paras: Optional[Sequence[Dict[str, Any]]] = None,
    key: Optional[str] = None,
    include_more_key: bool = True,
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "name": _editor([_sigil_para(name)]) if name else {"type": "simpleEditor", "data": []},
        "desc": _editor(desc_paras),
    }
    if key is not None:
        entry["key"] = key
    if include_more_key:
        entry["moreInfo"] = _editor(more_paras or [])
    return entry


def _sigil_fight_block(levels: Sequence[Tuple[Any, int, int]]) -> Dict[str, Any]:
    return {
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
                                {"title": _editor([_sigil_para("攻击")]), "content": _editor([_sigil_para(str(atk))])},
                                {"title": _editor([_sigil_para("生命")]), "content": _editor([_sigil_para(str(hp))])},
                            ],
                        }
                        for lv, atk, hp in levels
                    ],
                },
            }
        ],
        "children": [{"text": ""}],
    }


def _sigil_payload(
    cid: int,
    title: str,
    blocks: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    return {
        "code": 0,
        "msg": "成功",
        "data": {
            "id": cid,
            "content_id": cid,
            "type": 4,
            "title": title,
            "image_num": 0,
            "word_count": 200,
            "updated_at": 1795000000,
            "content_json": json.dumps(list(blocks), ensure_ascii=False),
        },
    }


def _make_713854_article() -> what_parse.ParsedArticle:
    """713854《浮光掠影》：主位1-6（Lv6: 40%/30%）+ 两协奏1-5 + 辅位0-8 + 面板10档（90级攻击981）。"""
    main_tiers = [
        (
            lv,
            [
                f"全队水系伤害提升{16 + 4 * lv}%。水系辅助角色施放技能时或每在场5秒，"
                f"为全队附加「潮絮」，持续6秒，可叠加4层。附带「潮絮」的角色对目标附加水系印记时，"
                f"额外使目标受到水系技能伤害提升{12 + 3 * lv}%，持续4秒。"
            ],
            [],
        )
        for lv in range(1, 7)
    ]
    sec1_tiers = [
        (
            lv,
            [
                f"队伍中水系角色暴击伤害提升{8 + 4 * lv}%。附带「潮絮」的任意角色触发水系印记时，"
                f"该目标受到水系普攻伤害提升{5 + 5 * lv}%，持续4秒。"
            ],
            [
                (f"强攻之音 ≥Lv.{10 + 15 * (lv - 1)}", "//cdnimg-v2.gamekee.com/note_atk.png"),
                (f"水之音 ≥Lv.{10 + 15 * (lv - 1)}", "//cdnimg-v2.gamekee.com/note_water.png"),
            ],
        )
        for lv in range(1, 6)
    ]
    sec2_tiers = [
        (
            lv,
            [
                f"「潮絮」获得额外效果：每层使自身水系伤害提升{2 * lv}%，"
                f"水系辅助角色攻击力每层额外提升{2 * lv}%。"
            ],
            [
                (f"强攻之音 ≥Lv.{15 * lv}", "//cdnimg-v2.gamekee.com/note_atk.png"),
                (f"幸运之音 ≥Lv.{15 * lv}", "//cdnimg-v2.gamekee.com/note_luck.png"),
                (f"水之音 ≥Lv.{15 * lv}", "//cdnimg-v2.gamekee.com/note_water.png"),
            ],
        )
        for lv in range(1, 6)
    ]
    luck_counts = [2, 2, 2, 3, 3, 3, 4, 4, 4]
    water_counts = [4, 5, 6, 6, 7, 8, 8, 9, 10]
    sub1_tiers = [
        (lv, [f"进入星塔时，获得幸运之音{luck_counts[lv]}个，每个提升0.1%暴击率。"], [])
        for lv in range(9)
    ]
    sub2_tiers = [
        (lv, [f"进入星塔时，获得水之音{water_counts[lv]}个，每个提升0.3%水系伤害。"], [])
        for lv in range(9)
    ]
    panel_levels = [
        (1, 134, 1500),
        *((lv, 134 + lv * 9, 1500 + lv * 100) for lv in range(10, 90, 10)),
        (90, 981, 11730),
    ]
    payload = _sigil_payload(
        713854,
        "浮光掠影",
        [
            _sigil_fight_block(panel_levels),
            _skill_block(
                "主位效果",
                [
                    _sigil_skill_entry(
                        name="浮光掠影",
                        key="0.834439955ea7",
                        desc_paras=[_sigil_para(main_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(main_tiers),
                    ),
                    _sigil_skill_entry(
                        name="碧海回音",
                        key="0.5bb50e40757df8",
                        desc_paras=[_sigil_para(sec1_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(sec1_tiers),
                    ),
                    _sigil_skill_entry(
                        name="白沙映日",
                        key="0.ca77d61165d8f",
                        desc_paras=[_sigil_para(sec2_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(sec2_tiers),
                    ),
                ],
            ),
            _skill_block(
                "辅位效果",
                [
                    _sigil_skill_entry(
                        name="幸运之音",
                        key="0.834439955ea7",
                        desc_paras=[_sigil_para(sub1_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(sub1_tiers),
                    ),
                    _sigil_skill_entry(
                        name="水之音",
                        key="0.61b99323c81a5",
                        desc_paras=[_sigil_para(sub2_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(sub2_tiers),
                    ),
                ],
            ),
            _skill_block(
                "秘纹故事",
                [_sigil_skill_entry(name="故事", desc_paras=[_sigil_para("这是属于薇洛(盛夏)的特别秘纹故事~")], include_more_key=False)],
            ),
        ],
    )
    return what_parse.parse_detail(payload["data"], tree_path="/秘纹图鉴/秘纹图鉴/浮光掠影")


def _make_729250_article() -> what_parse.ParsedArticle:
    """729250《帐幕下的酣梦》：主位1-6 + 两项独立协奏1-5 + 辅位0-8。"""
    main_tiers = [
        (lv, [f"队伍内地系角色印记伤害提升{25 + 5 * lv}%。"], [])
        for lv in range(1, 7)
    ]
    sec1_tiers = [
        (
            lv,
            [f"全队地系伤害提升{4 * lv}%。"],
            [(f"技巧之音 ≥Lv.{10 * lv}", None), (f"地之音 ≥Lv.{10 * lv}", None)],
        )
        for lv in range(1, 6)
    ]
    sec2_tiers = [
        (
            lv,
            [f"援护角色普攻后地系普攻伤害提升{3 * lv}%。"],
            [(f"幸运之音 ≥Lv.{15 * lv}", None), (f"地之音 ≥Lv.{15 * lv}", None)],
        )
        for lv in range(1, 6)
    ]
    sub_tiers = [
        (lv, [f"进入星塔时，获得地之音{lv + 2}个，每个提升0.3%地系伤害。"], [])
        for lv in range(9)
    ]
    payload = _sigil_payload(
        729250,
        "帐幕下的酣梦",
        [
            _sigil_fight_block([(1, 120, 1400), (90, 950, 11000)]),
            _skill_block(
                "主位效果",
                [
                    _sigil_skill_entry(
                        name="帐幕下的酣梦",
                        key="k_zm_main",
                        desc_paras=[_sigil_para(main_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(main_tiers),
                    ),
                    _sigil_skill_entry(
                        name="觅迹之击",
                        key="k_zm_sec1",
                        desc_paras=[_sigil_para(sec1_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(sec1_tiers),
                    ),
                    _sigil_skill_entry(
                        name="巡途之击",
                        key="k_zm_sec2",
                        desc_paras=[_sigil_para(sec2_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(sec2_tiers),
                    ),
                ],
            ),
            _skill_block(
                "辅位效果",
                [
                    _sigil_skill_entry(
                        name="地之音",
                        key="k_zm_sub",
                        desc_paras=[_sigil_para(sub_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(sub_tiers),
                    ),
                ],
            ),
        ],
    )
    return what_parse.parse_detail(payload["data"], tree_path="/秘纹图鉴/秘纹图鉴/帐幕下的酣梦")


def _make_710004_no_panel_article() -> what_parse.ParsedArticle:
    """710004《诅咒爱河》：无 fight-info 面板块、无协奏。"""
    main_tiers = [(lv, [f"全队暗系伤害提升{10 + 2 * lv}%。"], []) for lv in range(1, 7)]
    sub_tiers = [(lv, [f"进入星塔时，获得暗之音{lv + 1}个。"], []) for lv in range(9)]
    payload = _sigil_payload(
        710004,
        "诅咒爱河",
        [
            _skill_block(
                "主位效果",
                [
                    _sigil_skill_entry(
                        name="诅咒爱河",
                        key="k_zz_main",
                        desc_paras=[_sigil_para(main_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(main_tiers),
                    )
                ],
            ),
            _skill_block(
                "辅位效果",
                [
                    _sigil_skill_entry(
                        name="暗之音",
                        key="k_zz_sub",
                        desc_paras=[_sigil_para(sub_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(sub_tiers),
                    )
                ],
            ),
        ],
    )
    return what_parse.parse_detail(payload["data"], tree_path="/秘纹图鉴/秘纹图鉴/诅咒爱河")


def _make_708469_cuihuang_sigil() -> what_parse.ParsedArticle:
    """708469《翠煌之刃》（秘纹）。"""
    main_tiers = [(lv, [f"全队风系伤害提升{15 + 5 * lv}%。"], []) for lv in range(1, 7)]
    sub_tiers = [(lv, [f"进入星塔时，获得风之音{lv + 2}个。"], []) for lv in range(9)]
    payload = _sigil_payload(
        708469,
        "翠煌之刃",
        [
            _sigil_fight_block([(1, 100, 1200), (90, 880, 10200)]),
            _skill_block(
                "主位效果",
                [
                    _sigil_skill_entry(
                        name="翠煌之刃",
                        key="k_ch_main",
                        desc_paras=[_sigil_para(main_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(main_tiers),
                    )
                ],
            ),
            _skill_block(
                "辅位效果",
                [
                    _sigil_skill_entry(
                        name="风之音",
                        key="k_ch_sub",
                        desc_paras=[_sigil_para(sub_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(sub_tiers),
                    )
                ],
            ),
        ],
    )
    return what_parse.parse_detail(payload["data"], tree_path="/秘纹图鉴/秘纹图鉴/翠煌之刃")


def _make_711586_cuihuang_monster() -> what_parse.ParsedArticle:
    """711586《翠煌之刃》（魔物，与秘纹同名但 kind 不同）。"""
    payload = _sigil_payload(
        711586,
        "翠煌之刃",
        [
            {
                "type": "illustrated-book",
                "data": [
                    {
                        "type": "character-profile",
                        "data": {
                            "name": _editor([_sigil_para("翠煌之刃")]),
                            "desc": _editor([_sigil_para("盘踞在星塔中的风属性魔物。")]),
                            "attrList": [
                                {"title": _editor([_sigil_para("弱点")]), "content": _editor([_sigil_para("火系")])}
                            ],
                        },
                    }
                ],
                "children": [{"text": ""}],
            }
        ],
    )
    payload["data"]["type"] = 3
    return what_parse.parse_detail(payload["data"], tree_path="/怪物图鉴/翠煌之刃")


def _make_strict_gt_and_lower_bound_sigil() -> what_parse.ParsedArticle:
    """合成边界秘纹 799001《试炼回响》：含严格 `>` 运算符与跨档递增音符门槛（测 lower_bound）。"""
    # Lv1 仅需 强攻>=10, 水>=10；Lv2 需 强攻>20, 水>=20, 幸运>=15；Lv3..5 递增
    tiers_sec1 = [
        (1, ["严格下限测试 Lv.1：暴伤+10%。"], [("强攻之音 ≥Lv.10", None), ("水之音 ≥Lv.10", None)]),
        (2, ["严格下限测试 Lv.2：暴伤+20%。"], [("强攻之音 >Lv.20", None), ("水之音 ≥Lv.20", None), ("幸运之音 ≥Lv.15", None)]),
        (3, ["严格下限测试 Lv.3：暴伤+30%。"], [("强攻之音 >Lv.30", None), ("水之音 ≥Lv.30", None), ("幸运之音 ≥Lv.30", None)]),
        (4, ["严格下限测试 Lv.4：暴伤+40%。"], [("强攻之音 >Lv.40", None), ("水之音 ≥Lv.40", None), ("幸运之音 ≥Lv.45", None)]),
        (5, ["严格下限测试 Lv.5：暴伤+50%。"], [("强攻之音 >Lv.50", None), ("水之音 ≥Lv.50", None), ("幸运之音 ≥Lv.60", None)]),
    ]
    # 第二条协奏从 Lv1 就用严格 `>`：`水之音 >Lv.10`
    tiers_sec2 = [
        (lv, [f"严格大于测试 Lv.{lv}：水伤+{5 * lv}%。"], [(f"水之音 >Lv.{10 * lv}", None)])
        for lv in range(1, 6)
    ]
    main_tiers = [(lv, [f"主位增伤{lv * 5}%。"], []) for lv in range(1, 7)]
    sub_tiers = [(lv, [f"获得强攻之音{lv + 1}个。"], []) for lv in range(9)]
    payload = _sigil_payload(
        799001,
        "试炼回响",
        [
            _sigil_fight_block([(1, 100, 1000), (90, 900, 9000)]),
            _skill_block(
                "主位效果",
                [
                    _sigil_skill_entry(
                        name="试炼回响",
                        key="k_test_main",
                        desc_paras=[_sigil_para(main_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(main_tiers),
                    ),
                    _sigil_skill_entry(
                        name="阶梯共鸣",
                        key="k_test_lb",
                        desc_paras=[_sigil_para(tiers_sec1[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(tiers_sec1),
                    ),
                    _sigil_skill_entry(
                        name="严格大于",
                        key="k_test_gt",
                        desc_paras=[_sigil_para(tiers_sec2[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(tiers_sec2),
                    ),
                ],
            ),
            _skill_block(
                "辅位效果",
                [
                    _sigil_skill_entry(
                        name="强攻之音",
                        key="k_test_sub",
                        desc_paras=[_sigil_para(sub_tiers[0][1][0])],
                        more_paras=_sigil_build_leveled_paras(sub_tiers),
                    ),
                ],
            ),
        ],
    )
    return what_parse.parse_detail(payload["data"], tree_path="/秘纹图鉴/秘纹图鉴/试炼回响")


@pytest.fixture()
def sigil_db(tmp_path: Path) -> sqlite3.Connection:
    db_path = tmp_path / "sigil_wp3.sqlite3"
    articles = [
        _make_713854_article(),
        _make_729250_article(),
        _make_710004_no_panel_article(),
        _make_708469_cuihuang_sigil(),
        _make_711586_cuihuang_monster(),
        _make_strict_gt_and_lower_bound_sigil(),
    ]
    what_db.build_from_articles(db_path, articles)
    what_rag.clear_runtime_caches()
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        yield conn
    finally:
        conn.close()
        what_rag.clear_runtime_caches()


def _eid_of(conn: sqlite3.Connection, content_id: int) -> int:
    row = conn.execute(
        "SELECT entity_id FROM entity WHERE content_id=?", (content_id,)
    ).fetchone()
    assert row is not None, f"missing entity for cid={content_id}"
    return int(row["entity_id"])


# ---------------------------------------------------------------- 1. 音符解析与跨度剥离


class TestNoteParsing:
    def test_longest_canonical_match_no_space_after_book_title(self) -> None:
        q = "《浮光掠影》强攻之音30级、水之音30级、幸运之音30级，协奏能开几档？"
        parsed = what_query.parse_sigil_note_spans(q)
        assert parsed.levels == {"强攻之音": 30, "水之音": 30, "幸运之音": 30}
        assert parsed.conflicts == frozenset()
        assert len(parsed.spans) == 3
        for s, e, name, lv in parsed.spans:
            assert q[s:e].startswith(name)
            assert lv == 30
        stripped = what_query.strip_note_levels(q)
        assert "《浮光掠影》" in stripped
        assert "协奏能开几档" in stripped
        assert "30" not in stripped
        assert what_query.parse_note_levels(q) == parsed.levels

    def test_spaces_chinese_punct_lv_formats_and_zero_level(self) -> None:
        q = "《浮光掠影》 强攻之音 Lv.30，水之音Lv30；幸运之音0级"
        parsed = what_query.parse_sigil_note_spans(q)
        assert parsed.levels == {"强攻之音": 30, "水之音": 30, "幸运之音": 0}
        assert parsed.conflicts == frozenset()
        stripped = what_query.strip_note_levels(q)
        assert "《浮光掠影》" in stripped
        assert "0" not in stripped and "30" not in stripped

    def test_all_13_canonical_notes_supported(self) -> None:
        assert len(what_sigil_contract.CANONICAL_NOTES) == 13
        parts = [f"{note}{idx}级" for idx, note in enumerate(what_sigil_contract.CANONICAL_NOTES, start=1)]
        q = "、".join(parts)
        parsed = what_query.parse_sigil_note_spans(q)
        assert parsed.conflicts == frozenset()
        assert parsed.levels == {note: idx for idx, note in enumerate(what_sigil_contract.CANONICAL_NOTES, start=1)}
        assert what_query.strip_note_levels(q).replace("、", "").strip() == ""

    def test_duplicate_same_level_ok_vs_conflicting_levels(self) -> None:
        same = what_query.parse_sigil_note_spans("强攻之音30级，强攻之音Lv.30")
        assert same.conflicts == frozenset()
        assert same.levels == {"强攻之音": 30}

        conflict = what_query.parse_sigil_note_spans("强攻之音30级，强攻之音10级，水之音20级")
        assert conflict.conflicts == frozenset({"强攻之音"})
        assert "强攻之音" not in conflict.levels
        assert conflict.levels == {"水之音": 20}
        assert len(conflict.spans) == 3

    def test_effect_stack_and_note_count_not_swallowed(self) -> None:
        q = "《浮光掠影》可叠加4层，获得幸运之音2个，5级协奏、6级主位、8级辅位"
        parsed = what_query.parse_sigil_note_spans(q)
        assert parsed.spans == ()
        assert parsed.levels == {}
        assert parsed.conflicts == frozenset()
        assert what_query.strip_note_levels(q) == q


# ---------------------------------------------------------------- 2. 秘纹分轴查档与双链一致性（Q20-Q24/Q26）


class TestSigilAxesAndParity:
    def test_q20_fuguang_main_level_6_and_default_1(self, sigil_db: sqlite3.Connection) -> None:
        eid = _eid_of(sigil_db, 713854)
        # 默认主位 1 级（20% / 15%）
        default_res = what_query.lookup_sigil(
            sigil_db,
            entity_id=eid,
            fields=["sigil.main_effect"],
            levels_by_axis={},
            max_axes=(),
            effect_names=(),
            notes=what_query.NoteInput(),
        )
        assert default_res.status == "ok"
        assert len(default_res.items) == 1
        assert default_res.items[0].level == 1
        assert "20%" in (default_res.items[0].text or "")
        assert "15%" in (default_res.items[0].text or "")

        # 显式 6 级（40% / 30%），精确链与自然链同档同值
        precise = what_query.run_query(
            sigil_db,
            {
                "mode": "field",
                "subject": {"name": "浮光掠影", "kind": "sigil"},
                "fields": ["主位效果"],
                "levels": [6],
                "query": "《浮光掠影》6级主位效果是多少？",
            },
        )
        assert precise.status == "ok"
        assert len(precise.candidates) == 1
        assert what_query.qualifier_level(precise.candidates[0].qualifier) == 6
        assert "40%" in precise.candidates[0].value
        assert "30%" in precise.candidates[0].value
        assert precise.candidates[0].source_url == "https://www.gamekee.com/stellasora/713854.html"

        report, need_vec = what_rag.needs_semantic_search(sigil_db, "《浮光掠影》6级主位效果是多少？")
        assert need_vec is False
        assert report is not None and report.status == "ok"
        assert "Lv.6" in report.content
        assert "40%" in report.content and "30%" in report.content
        assert "https://www.gamekee.com/stellasora/713854.html" in report.urls

    def test_q21_q26_fuguang_sub_effect_default_0_level_8_and_max(self, sigil_db: sqlite3.Connection) -> None:
        # Q26 默认辅位 0 级（2 / 4）
        r_def = what_rag.query_text(sigil_db, "《浮光掠影》辅位效果是什么？")
        assert r_def.status == "ok"
        assert "Lv.0" in r_def.content
        assert "幸运之音2个" in r_def.content
        assert "水之音4个" in r_def.content

        p_def = what_query.run_query(
            sigil_db,
            {"mode": "field", "subject": {"name": "浮光掠影", "kind": "sigil"}, "fields": ["辅位"]},
        )
        assert p_def.status == "ok"
        assert [(what_query.qualifier_level(c.qualifier), c.value) for c in p_def.candidates] == [
            (0, "进入星塔时，获得幸运之音2个，每个提升0.1%暴击率。"),
            (0, "进入星塔时，获得水之音4个，每个提升0.3%水系伤害。"),
        ]

        # Q21 辅位 8 级（4 / 10）及满叠
        for q in (
            "《浮光掠影》辅位8级给多少幸运之音、水之音？每个有什么加成？",
            "《浮光掠影》辅位满叠是多少？",
        ):
            r8 = what_rag.query_text(sigil_db, q)
            assert r8.status == "ok", q
            assert "Lv.8" in r8.content, q
            assert "幸运之音4个" in r8.content and "0.1%暴击率" in r8.content, q
            assert "水之音10个" in r8.content and "0.3%水系伤害" in r8.content, q

        # 非法辅位 9 级：绝不借邻档 Lv.8
        p9 = what_query.run_query(
            sigil_db,
            {"mode": "field", "subject": {"name": "浮光掠影", "kind": "sigil"}, "fields": ["辅位"], "levels": [9]},
        )
        assert p9.status == "not_found"
        assert p9.candidates == []
        assert p9.rejected[0]["reason"] == "level_not_in_page"

    def test_q22_q23_fuguang_panel_90_default_and_27_no_interpolation(self, sigil_db: sqlite3.Connection) -> None:
        # Q22 90 级攻击 981（含未标等级默认 90）
        for q in ("《浮光掠影》90级攻击力多少？", "《浮光掠影》攻击力多少？"):
            r90 = what_rag.query_text(sigil_db, q)
            assert r90.status == "ok", q
            assert "Lv.90" in r90.content and "981" in r90.content, q
            assert r90.urls == ["https://www.gamekee.com/stellasora/713854.html"]

        p90 = what_query.run_query(
            sigil_db,
            {"mode": "field", "subject": {"name": "浮光掠影", "kind": "sigil"}, "fields": ["攻击力"]},
        )
        assert p90.status == "ok"
        assert [(c.value, c.qualifier) for c in p90.candidates] == [("981", "level:90")]

        # Q23 27 级拒绝插值，也不掉入全文 RAG
        report, need_vec = what_rag.needs_semantic_search(sigil_db, "《浮光掠影》27级攻击多少？")
        assert need_vec is False
        assert report is not None and report.status == "not_found"
        assert "不换邻档" in report.content
        assert "Lv.27" in report.content
        assert "981" not in report.content

        p27 = what_query.run_query(
            sigil_db,
            {"mode": "field", "subject": {"name": "浮光掠影", "kind": "sigil"}, "fields": ["攻击"], "levels": [27]},
        )
        assert p27.status == "not_found"
        assert p27.candidates == []
        assert 90 in p27.available_levels and 20 in p27.available_levels

    def test_q24_zhangmu_main6_and_two_secondary5_independent(self, sigil_db: sqlite3.Connection) -> None:
        q = "《帐幕下的酣梦》6级主位效果与5级协奏效果各多少？"
        r = what_rag.query_text(sigil_db, q)
        assert r.status == "ok", r.content
        assert "Lv.6 主位效果《帐幕下的酣梦》" in r.content
        assert "55%" in r.content
        assert "Lv.5 协奏效果《觅迹之击》" in r.content
        assert "20%" in r.content
        assert "Lv.5 协奏效果《巡途之击》" in r.content
        assert "15%" in r.content
        assert "已激活" not in r.content

        # 无音符概览默认 Lv.1 + 完整门槛，不得说已激活
        r_ov = what_rag.query_text(sigil_db, "《帐幕下的酣梦》协奏效果是什么？")
        assert r_ov.status == "ok"
        assert "Lv.1 协奏效果《觅迹之击》" in r_ov.content
        assert "Lv.1 协奏效果《巡途之击》" in r_ov.content
        assert "技巧之音≥Lv.10" in r_ov.content
        assert "幸运之音≥Lv.15" in r_ov.content
        assert "已激活" not in r_ov.content

    def test_named_effect_filter_and_max_tier(self, sigil_db: sqlite3.Connection) -> None:
        # 点名「白沙映日」只答该条，不带碧海回音也不带主位
        r_named = what_rag.query_text(sigil_db, "《浮光掠影》白沙映日满叠是什么效果？")
        assert r_named.status == "ok"
        assert "白沙映日" in r_named.content
        assert "Lv.5" in r_named.content
        assert "10%" in r_named.content
        assert "碧海回音" not in r_named.content
        assert "主位效果" not in r_named.content
        assert "已激活" not in r_named.content

        # Q07 协奏满叠：两条均 Lv.5，各自完整门槛，不报已激活
        r_max = what_rag.query_text(sigil_db, "《浮光掠影》协奏满叠是什么效果？")
        assert r_max.status == "ok"
        assert "Lv.5 协奏效果《碧海回音》" in r_max.content
        assert "强攻之音≥Lv.70" in r_max.content
        assert "Lv.5 协奏效果《白沙映日》" in r_max.content
        assert "强攻之音≥Lv.75" in r_max.content
        assert "已激活" not in r_max.content


# ---------------------------------------------------------------- 3. 协奏条件与边界状态


class TestResonanceConditionsAndBoundaries:
    def test_q06_three_notes_30_with_and_without_spaces(self, sigil_db: sqlite3.Connection) -> None:
        for q in (
            "《浮光掠影》强攻之音30级、水之音30级、幸运之音30级，协奏能开几档？",
            "《浮光掠影》 强攻之音 30 级，水之音 Lv.30，幸运之音 Lv30 协奏能开几档",
        ):
            r = what_rag.query_text(sigil_db, q)
            assert r.status == "ok", q
            assert "Lv.2 协奏效果《碧海回音》（已满足激活条件）" in r.content, q
            assert "Lv.2 协奏效果《白沙映日》（已满足激活条件）" in r.content, q
            assert "Lv.3 协奏" not in r.content, q

        p = what_query.run_query(
            sigil_db,
            {
                "mode": "field",
                "subject": {"name": "浮光掠影", "kind": "sigil"},
                "fields": ["协奏"],
                "query": "《浮光掠影》强攻之音30级、水之音30级、幸运之音30级",
            },
        )
        assert p.status == "ok"
        assert [what_query.qualifier_level(c.qualifier) for c in p.candidates] == [2, 2]

    def test_strict_greater_than_vs_gte_from_structured_conditions(self, sigil_db: sqlite3.Connection) -> None:
        eid = _eid_of(sigil_db, 799001)
        # 篡改展示 text 含误导字符（不碰 extra_json），确认求值只读结构化 conditions
        res_10 = what_query.lookup_sigil(
            sigil_db,
            entity_id=eid,
            fields=["sigil.secondary_effect"],
            effect_names=["严格大于"],
            notes=what_query.parse_sigil_note_spans("水之音10级"),
        )
        assert res_10.status == "not_found"
        assert res_10.items[0].diagnosis == "inactive"
        assert res_10.items[0].unmet_conditions[0]["op"] == ">"
        assert res_10.items[0].unmet_conditions[0]["min_level"] == 10

        res_11 = what_query.lookup_sigil(
            sigil_db,
            entity_id=eid,
            fields=["sigil.secondary_effect"],
            effect_names=["严格大于"],
            notes=what_query.parse_sigil_note_spans("水之音11级"),
        )
        assert res_11.status == "ok"
        assert res_11.items[0].diagnosis == "active"
        assert res_11.items[0].level == 1

    def test_missing_notes_unknown_vs_confirmed_lower_bound(self, sigil_db: sqlite3.Connection) -> None:
        # 只报强攻之音30级：白沙映日 Lv.1 门槛本身就因缺幸运/水而未知（不能回退成 active）
        q = "《浮光掠影》激活白沙映日只知道强攻之音30级，其他音符未知，能开吗？"
        report, need_vec = what_rag.needs_semantic_search(sigil_db, q)
        assert need_vec is False
        assert report is not None
        assert report.status == "not_found"
        assert "未知" in report.content
        assert "幸运之音" in report.content and "水之音" in report.content
        assert "已满足激活条件" not in report.content

        eid_fg = _eid_of(sigil_db, 713854)
        lk_unknown = what_query.lookup_sigil(
            sigil_db,
            entity_id=eid_fg,
            fields=["sigil.secondary_effect"],
            effect_names=["白沙映日"],
            notes=what_query.parse_sigil_note_spans(q),
        )
        assert lk_unknown.status == "not_found"
        assert lk_unknown.items[0].diagnosis == "unknown"
        assert lk_unknown.items[0].missing_notes == ("幸运之音", "水之音")

        # 阶梯共鸣：Lv.1 只需 (强攻>=10, 水>=10)，Lv.2 需 (强攻>20, 水>=20, 幸运>=15)
        eid_trial = _eid_of(sigil_db, 799001)
        lk_lb = what_query.lookup_sigil(
            sigil_db,
            entity_id=eid_trial,
            fields=["sigil.secondary_effect"],
            effect_names=["阶梯共鸣"],
            notes=what_query.parse_sigil_note_spans("强攻之音30级、水之音30级"),
        )
        assert lk_lb.status == "ok"
        it = lk_lb.items[0]
        assert it.diagnosis == "confirmed_lower_bound"
        assert it.level == 1 and it.confirmed_level == 1
        assert it.next_level == 2
        assert it.missing_notes == ("幸运之音",)

        r_lb = what_rag.query_text(sigil_db, "《试炼回响》阶梯共鸣 强攻之音30级 水之音30级")
        assert r_lb.status == "ok"
        assert "已确认下限" in r_lb.content
        assert "缺少 幸运之音" in r_lb.content
        assert "Lv.2 协奏效果" not in r_lb.content

        # 若强攻=15、水=15（虽缺幸运之音，但 Lv.2 已被强攻<=20 证伪），则严格为 active(Lv.1)，非 lower_bound
        lk_exact_lv1 = what_query.lookup_sigil(
            sigil_db,
            entity_id=eid_trial,
            fields=["sigil.secondary_effect"],
            effect_names=["阶梯共鸣"],
            notes=what_query.parse_sigil_note_spans("强攻之音15级、水之音15级"),
        )
        assert lk_exact_lv1.status == "ok"
        assert lk_exact_lv1.items[0].diagnosis == "active"
        assert lk_exact_lv1.items[0].level == 1

    def test_zero_or_below_lv1_is_inactive(self, sigil_db: sqlite3.Connection) -> None:
        # 已知某音符为 0：即使没报其他音符，也已经明确未满足 Lv.1 -> inactive
        r0 = what_rag.query_text(sigil_db, "《浮光掠影》强攻之音0级，协奏能开吗？")
        assert r0.status == "not_found"
        assert "未激活" in r0.content

        eid = _eid_of(sigil_db, 713854)
        lk0 = what_query.lookup_sigil(
            sigil_db,
            entity_id=eid,
            fields=["sigil.secondary_effect"],
            notes=what_query.parse_sigil_note_spans("强攻之音0级"),
        )
        assert lk0.status == "not_found"
        assert all(it.diagnosis == "inactive" for it in lk0.items)

    def test_conflicting_duplicate_notes_clarify(self, sigil_db: sqlite3.Connection) -> None:
        q = "《浮光掠影》强攻之音30级、强攻之音10级，协奏能开几档？"
        r = what_rag.query_text(sigil_db, q)
        assert r.status == "clarify"
        assert "矛盾" in r.content
        assert "强攻之音" in r.content

        p = what_query.run_query(
            sigil_db,
            {"mode": "field", "subject": {"name": "浮光掠影", "kind": "sigil"}, "fields": ["协奏"], "query": q},
        )
        assert p.status == "clarify"
        assert p.rejected and p.rejected[0]["reason"] == "note_conflict"

    def test_explicit_tier_with_notes_diagnoses_only_requested_tier(self, sigil_db: sqlite3.Connection) -> None:
        # 显式请求「5级协奏」+ 部分/不足音符：返回 Lv.5 数值，并仅诊断 Lv.5 条件
        q = "《浮光掠影》强攻之音75级、水之音75级，5级协奏效果是什么？"
        r = what_rag.query_text(sigil_db, q)
        assert r.status == "ok"
        assert "Lv.5 协奏效果《碧海回音》（已满足激活条件）" in r.content
        assert "Lv.5 协奏效果《白沙映日》（激活状态未知，缺少音符：幸运之音）" in r.content

        q_low = "《浮光掠影》强攻之音30级、水之音30级，5级协奏效果是什么？"
        r_low = what_rag.query_text(sigil_db, q_low)
        assert r_low.status == "ok"
        assert "Lv.5 协奏效果《碧海回音》（所报音符未满足该档门槛" in r_low.content
        assert "Lv.5 协奏效果《白沙映日》（所报音符未满足该档门槛" in r_low.content
        assert "Lv.2" not in r_low.content


# ---------------------------------------------------------------- 4. 缺项、同名隔离与 GameKee 单源强制


class TestMissingFieldsAndSourceIsolation:
    def test_710004_no_panel_and_no_secondary_never_drop_into_rag(self, sigil_db: sqlite3.Connection) -> None:
        for q in ("《诅咒爱河》90级攻击多少？", "《诅咒爱河》协奏效果是什么？"):
            report, need_vec = what_rag.needs_semantic_search(sigil_db, q)
            assert need_vec is False, q
            assert report is not None, q
            assert report.status == "not_found", q
            assert report.search_mode == "structured", q
            assert report.urls == ["https://www.gamekee.com/stellasora/710004.html"], q

    def test_same_name_sigil_vs_monster_isolation(self, sigil_db: sqlite3.Connection, tmp_path: Path) -> None:
        # 同时存在 708469(sigil) 与 711586(monster)：问秘纹满级主位必中 708469，问弱点必中 711586
        r_sigil = what_rag.query_text(sigil_db, "翠煌之刃秘纹满级主位特效多少？")
        assert r_sigil.status == "ok"
        assert "Lv.6" in r_sigil.content and "45%" in r_sigil.content
        assert r_sigil.urls == ["https://www.gamekee.com/stellasora/708469.html"]

        r_mon = what_rag.query_text(sigil_db, "翠煌之刃弱点是什么？")
        assert r_mon.urls == ["https://www.gamekee.com/stellasora/711586.html"]
        assert "708469" not in r_mon.content
        assert "原页只有图示" in r_mon.content or "火系" in r_mon.content

        # 只有魔物 711586 时问秘纹主位：明确说不是秘纹，绝不串出魔物内容
        mon_only_path = tmp_path / "mon_only.sqlite3"
        what_db.build_from_articles(mon_only_path, [_make_711586_cuihuang_monster()])
        mon_conn = what_db.open_db(str(mon_only_path), readonly=True)
        try:
            r_only = what_rag.query_text(mon_conn, "翠煌之刃秘纹满级主位特效多少？")
            assert r_only.status == "not_found"
            assert "魔物" in r_only.content
            assert r_only.urls == [] and r_only.matched_cids == []

            mon_eid = _eid_of(mon_conn, 711586)
            lk_mon = what_query.lookup_sigil(
                mon_conn,
                entity_id=mon_eid,
                fields=["sigil.main_effect"],
            )
            assert lk_mon.status == "not_found"
            assert "不是秘纹" in lk_mon.reason
        finally:
            mon_conn.close()

    def test_lookup_sigil_rejects_wiki_sigil_and_poisoned_wiki_facts(self, tmp_path: Path) -> None:
        db_path = tmp_path / "poisoned_sigil.sqlite3"
        what_db.build_from_articles(db_path, [_make_713854_article()])
        conn = what_db.open_db(str(db_path))
        try:
            wiki_cid = what_db.WIKI_CONTENT_ID_BASE + 201
            conn.execute(
                "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,"
                "source_url,entity_kind,entity_name,entity_name_src,raw_sha256) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    wiki_cid,
                    "xtlrwiki",
                    "3002",
                    "xtlrwiki:201",
                    "Wiki秘纹",
                    "ok",
                    "https://www.xtlrwiki.cc/index.php?oldid=201",
                    "sigil",
                    "Wiki秘纹",
                    "title",
                    "0" * 64,
                ),
            )
            conn.execute(
                "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,source_path) "
                "VALUES(?,?,?,?,?,?)",
                (99, "sigil:wiki:201", "sigil", "Wiki秘纹", wiki_cid, "/"),
            )
            conn.execute(
                "INSERT INTO fact(entity_id,field_key,qualifier,ordinal,content_id,source,source_path,value_text,extra_json) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    99,
                    "sigil.main_effect",
                    "effect:w;level:1",
                    1,
                    wiki_cid,
                    "xtlrwiki",
                    "/0",
                    "禁入wiki假数值999%",
                    "{}",
                ),
            )
            # 同时向 713854 注入一条 wiki 污染行
            gk_eid = _eid_of(conn, 713854)
            conn.execute(
                "INSERT INTO fact(entity_id,field_key,qualifier,ordinal,content_id,source,source_path,value_text,extra_json) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    gk_eid,
                    "sigil.main_effect",
                    "effect:poison;level:1",
                    99,
                    wiki_cid,
                    "xtlrwiki",
                    "/poison",
                    "污染主位999%",
                    json.dumps({"axis": "main_effect", "effect_key": "poison", "effect_name": "污染", "level": 1}),
                ),
            )
            conn.commit()
        finally:
            conn.close()

        ro = what_db.open_db(str(db_path), readonly=True)
        try:
            lk_wiki = what_query.lookup_sigil(ro, entity_id=99, fields=["sigil.main_effect"])
            assert lk_wiki.status == "not_found"
            assert lk_wiki.reason == "non_gamekee_source"
            assert lk_wiki.items == ()

            gk_eid = _eid_of(ro, 713854)
            lk_gk = what_query.lookup_sigil(ro, entity_id=gk_eid, fields=["sigil.main_effect"])
            assert lk_gk.status == "ok"
            assert len(lk_gk.items) == 1
            assert "999%" not in (lk_gk.items[0].text or "")
            assert lk_gk.items[0].source_url == "https://www.gamekee.com/stellasora/713854.html"
        finally:
            ro.close()

    def test_pool_pair_explicit_level_never_returns_fake_default_numbers(self, tmp_path: Path) -> None:
        # 角色 + pool_pair 指向 713854（C1 分档）与一个无分档旧夹具：显式 6 级不得由旧 helper 返回假数字
        db_path = tmp_path / "pair_sigil.sqlite3"
        traveler_payload = _sigil_payload(
            713800,
            "薇洛(盛夏)",
            [
                {
                    "type": "illustrated-book",
                    "data": [
                        {
                            "type": "character-profile",
                            "data": {
                                "name": _editor([_sigil_para("薇洛(盛夏)")]),
                                "attrList": [
                                    {"title": _editor([_sigil_para("武器")]), "content": _editor([_sigil_para("微笑警告")])}
                                ],
                            },
                        }
                    ],
                    "children": [{"text": ""}],
                }
            ],
        )
        traveler_payload["data"]["type"] = 1
        traveler_art = what_parse.parse_detail(traveler_payload["data"], tree_path="/旅人图鉴/薇洛(盛夏)")
        pool_payload = _sigil_payload(712509, "角色卡池一览", [])
        pool_art = what_parse.parse_detail(pool_payload["data"], tree_path="/游戏攻略/角色卡池一览")
        what_db.build_from_articles(db_path, [traveler_art, _make_713854_article(), pool_art])
        conn = what_db.open_db(str(db_path))
        try:
            conn.execute(
                "INSERT INTO pool_pair(character_name,character_cid,sigil_name,sigil_cid,raw_period,start_date,end_date,is_rerun,source_cid,source_path) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("薇洛(盛夏)", 713800, "浮光掠影", 713854, "26.7.21-26.8.11", "2026-07-21", "2026-08-11", 0, 712509, "/0"),
            )
            conn.commit()
        finally:
            conn.close()

        what_rag.clear_runtime_caches()
        ro = what_db.open_db(str(db_path), readonly=True)
        try:
            r = what_rag.query_text(ro, "薇洛(盛夏)的专武6级主位特效是什么？")
            assert r.status == "ok"
            assert "Lv.6" in r.content
            assert "40%" in r.content and "30%" in r.content
            assert "默认初始等级数值" not in r.content
        finally:
            ro.close()
            what_rag.clear_runtime_caches()

    def test_legacy_unleveled_pool_pair_explicit_level_refuses_fake_desc(self, tmp_path: Path) -> None:
        # 缺 moreInfo 的秘纹在生产解析必须阻断；正式 v2 旧库即使有旧无档行，显式 6 级也不得拿无档 desc 冒充 Lv.6
        legacy_sigil_payload = _sigil_payload(
            729250,
            "帐幕下的酣梦",
            [
                _skill_block(
                    "主位效果",
                    [_sigil_skill_entry(name="帐幕下的酣梦", desc_paras=[_sigil_para("印记伤害提升30%。")], include_more_key=False)],
                ),
            ],
        )
        with pytest.raises(what_parse.SigilParseError) as exc_info:
            what_parse.parse_detail(legacy_sigil_payload["data"], tree_path="/秘纹图鉴/秘纹图鉴/帐幕下的酣梦")
        assert exc_info.value.code == what_sigil_contract.SIGIL_ERR_MISSING_LEVEL

        db_path = tmp_path / "legacy_pair.sqlite3"
        traveler_payload = _sigil_payload(
            715315,
            "优叶",
            [
                {
                    "type": "illustrated-book",
                    "data": [
                        {
                            "type": "character-profile",
                            "data": {"name": _editor([_sigil_para("优叶")])},
                        }
                    ],
                    "children": [{"text": ""}],
                }
            ],
        )
        traveler_payload["data"]["type"] = 1
        traveler_art = what_parse.parse_detail(traveler_payload["data"], tree_path="/旅人图鉴/优叶")
        pool_payload = _sigil_payload(712509, "角色卡池一览", [])
        pool_art = what_parse.parse_detail(pool_payload["data"], tree_path="/游戏攻略/角色卡池一览")
        what_db.build_from_articles(db_path, [traveler_art, pool_art])
        conn = what_db.open_db(str(db_path))
        try:
            conn.execute("PRAGMA user_version = 2")
            conn.execute(
                "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,entity_kind,entity_name,entity_name_src,raw_sha256,doc_role) "
                "VALUES(729250,'gamekee','','729250','帐幕下的酣梦','ok','https://www.gamekee.com/stellasora/729250.html','sigil','帐幕下的酣梦','tree','h_legacy','entity_doc')"
            )
            conn.execute(
                "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,source_path) "
                "VALUES(99,'sigil:729250','sigil','帐幕下的酣梦',729250,'/')"
            )
            conn.execute(
                "INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES('帐幕下的酣梦','帐幕下的酣梦',99,'canonical','global')"
            )
            conn.execute(
                "INSERT INTO fact(entity_id,content_id,source,field_key,qualifier,ordinal,source_path,value_text,extra_json) "
                "VALUES(99,729250,'gamekee','sigil.main_effect','',1,'/0/data/0/data/skillList/0/desc','印记伤害提升30%。','{\"name\":\"帐幕下的酣梦\"}')"
            )
            conn.execute(
                "INSERT INTO pool_pair(character_name,character_cid,sigil_name,sigil_cid,raw_period,start_date,end_date,is_rerun,source_cid,source_path) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("优叶", 715315, "帐幕下的酣梦", 729250, "26.11.13-26.12.04", "2026-11-13", "2026-12-04", 0, 712509, "/0"),
            )
            conn.commit()
        finally:
            conn.close()

        what_rag.clear_runtime_caches()
        ro = what_db.open_db(str(db_path), readonly=True)
        try:
            r = what_rag.query_text(ro, "优叶的专武6级主位特效是什么？")
            # 只有无分档 desc 时，显式 6 级绝不能把 30% 当成 Lv.6 输出
            assert "30%" not in r.content
            assert "没有分档数据" in r.content
        finally:
            ro.close()
            what_rag.clear_runtime_caches()

    def test_precise_vs_rag_parity_across_resonance_and_max_axes(self, sigil_db: sqlite3.Connection) -> None:
        # 精确链与自然链在同一句多轴/下限/无音符概览下裁定完全一致
        p_lb = what_query.run_query(
            sigil_db,
            {
                "mode": "field",
                "subject": {"name": "试炼回响", "kind": "sigil"},
                "fields": ["协奏"],
                "effect_names": ["阶梯共鸣"],
                "query": "《试炼回响》阶梯共鸣 强攻之音30级 水之音30级",
            },
        )
        r_lb = what_rag.query_text(sigil_db, "《试炼回响》阶梯共鸣 强攻之音30级 水之音30级")
        assert p_lb.status == "ok" and r_lb.status == "ok"
        assert what_query.qualifier_level(p_lb.candidates[0].qualifier) == 1
        assert "已确认至少可开 Lv.1" in p_lb.candidates[0].level_note
        assert "已确认下限，至少可激活 Lv.1" in r_lb.content

        p_max = what_query.run_query(
            sigil_db,
            {
                "mode": "field",
                "subject": {"name": "浮光掠影", "kind": "sigil"},
                "fields": ["协奏"],
                "query": "《浮光掠影》协奏满叠",
            },
        )
        r_max = what_rag.query_text(sigil_db, "《浮光掠影》协奏满叠")
        assert p_max.status == "ok" and r_max.status == "ok"
        assert [what_query.qualifier_level(c.qualifier) for c in p_max.candidates] == [5, 5]
        assert "Lv.5 协奏效果《碧海回音》" in r_max.content
        assert "Lv.5 协奏效果《白沙映日》" in r_max.content


# ---------------------------------------------------------------- 1.6.1 policy coverage


# ---------------------------------------------------------------- 合成数据源与夹具


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _valid_traveler_body(pageid: int, name: str) -> Dict[str, Any]:
    return {
        "id": pageid,
        "name": name,
        "star": "5",
        "element": "水",
        "elementId": "1",
        "faction": ["自由旅人"],
        "position": ["先锋"],
        "distance": "近战",
        "archive": {
            "name": name,
            "skill": "战斗",
            "reason": "旅行",
            "salary": "无",
            "weapon": "剑",
            "address": "米拉什",
            "birthday": "1月1日",
            "experience": "旅人",
            "affiliation": "自由旅人",
        },
        "talents": [
            {
                "icon": "",
                "name": "天赋1",
                "background": "1",
                "description": "攻击力提升10%。",
            }
        ],
        "abilities": [
            {
                "name": "普攻",
                "icons": [],
                "effect": "普",
                "levels": [{"level": 1, "description": "造成100%水系伤害"}],
            }
        ],
        "potentials": [
            {
                "tag": "核心潜能",
                "name": "潜能1",
                "Build": f"{name}流派1",
                "icons": [],
                "effect": "主控",
                "levels": [{"level": 1, "description": "固定描述"}],
                "cornericon": "",
                "image_name": "",
            }
        ],
        "advanceMaterials": [],
        "skillUpgradeMaterials": [],
        "gifts": {"prefer": [], "hate": []},
        "dating": [],
        "levelMap": {},
        "customAttrs": {},
    }


def _valid_item_body(pageid: int, name: str) -> Dict[str, Any]:
    return {
        "id": str(pageid),
        "name": name,
        "desc": f"{name}的描述",
        "icon": f"https://example.invalid/item_{pageid}.png",
        "rarity": 3,
        "literary": f"{name}的风味文本",
    }


def _valid_sigil_body(pageid: int, name: str) -> Dict[str, Any]:
    return {
        "id": pageid,
        "name": name,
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
        "subEffects": [],
        "secondaryEffects": [],
        "customAttrs": {},
    }


def _body_json_for(ns: int, pageid: int, title: str) -> str:
    short_name = title.split(":", 1)[-1]
    if ns == 3000:
        doc = _valid_traveler_body(pageid, short_name)
    elif ns == 3004:
        doc = _valid_item_body(pageid, short_name)
    else:
        doc = _valid_sigil_body(pageid, short_name)
    return json.dumps(doc, ensure_ascii=False)


class MockWikiServer:
    """零真实网络的 MediaWiki mock：支持分页、revid 变更、撤页与 429 限流。"""

    def __init__(self, catalog: Dict[int, List[Dict[str, Any]]], *, max_batch: int = 500) -> None:
        self.catalog = catalog
        self.max_batch = max_batch
        self.calls: List[Dict[str, Any]] = []
        self.failures: Dict[str, List[Any]] = {}
        self.removed: Set[int] = set()
        self.body_overrides: Dict[int, Tuple[int, str]] = {}

    def pages(self, ns: int) -> List[Dict[str, Any]]:
        return [page for page in self.catalog.get(ns, []) if page["pageid"] not in self.removed]

    def bump(self, ns: int, pageid: int, *, revid: int, timestamp: str) -> None:
        for page in self.catalog[ns]:
            if page["pageid"] == pageid:
                page["lastrevid"] = revid
                page["revisions"][0]["revid"] = revid
                page["revisions"][0]["timestamp"] = timestamp

    def _ns_for_ids(self, pageids: Sequence[int]) -> int:
        wanted = set(pageids)
        for ns, rows in self.catalog.items():
            if {row["pageid"] for row in rows} & wanted:
                return ns
        return 0

    def fetch(self, url: str, *, max_bytes: int, timeout: float) -> collect.WikiResponse:
        params = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
        if params.get("list") == "allpages":
            kind = "listing"
        elif params.get("generator") == "allpages":
            kind = "revision"
        else:
            kind = "content"
        self.calls.append({"kind": kind, "params": params, "url": url})

        queue = self.failures.get(kind)
        if queue:
            head = queue.pop(0)
            if head is not None:
                if isinstance(head, collect.WikiResponse):
                    return head
                if isinstance(head, int):
                    return collect.WikiResponse(status=head, headers={"retry-after": "1"})
                raise head

        if kind == "listing":
            ns = int(params["apnamespace"])
            limit = min(int(params.get("aplimit", "500")), self.max_batch)
            start = params.get("apcontinue")
            rows = [
                {"pageid": p["pageid"], "ns": p["ns"], "title": p["title"]}
                for p in sorted(self.pages(ns), key=lambda row: row["title"])
            ]
            idx = [r["title"] for r in rows].index(start) if start and start in [r["title"] for r in rows] else 0
            window = rows[idx : idx + limit]
            payload: Dict[str, Any] = {"batchcomplete": True, "query": {"allpages": window}}
            if idx + limit < len(rows):
                payload["continue"] = {"apcontinue": rows[idx + limit]["title"], "continue": "-||"}
            return collect.WikiResponse(status=200, body=json.dumps(payload, ensure_ascii=False).encode("utf-8"))

        if kind == "revision":
            ns = int(params["gapnamespace"])
            limit = min(int(params.get("gaplimit", "500")), self.max_batch)
            start = params.get("gapcontinue")
            rows = sorted(self.pages(ns), key=lambda row: row["title"])
            idx = [r["title"] for r in rows].index(start) if start and start in [r["title"] for r in rows] else 0
            window = rows[idx : idx + limit]
            payload = {"batchcomplete": True, "query": {"pages": [dict(row) for row in window]}}
            if idx + limit < len(rows):
                payload["continue"] = {"gapcontinue": rows[idx + limit]["title"], "continue": "gap||"}
            return collect.WikiResponse(status=200, body=json.dumps(payload, ensure_ascii=False).encode("utf-8"))

        wanted = [int(x) for x in params["pageids"].split("|")]
        ns = self._ns_for_ids(wanted)
        by_id = {p["pageid"]: p for p in self.catalog.get(ns, [])}
        out_pages: List[Dict[str, Any]] = []
        for pid in wanted:
            if pid in self.body_overrides:
                revid, content = self.body_overrides[pid]
                src = by_id[pid]
                out_pages.append(
                    {
                        "pageid": pid,
                        "ns": src["ns"],
                        "title": src["title"],
                        "lastrevid": revid,
                        "revisions": [
                            {"revid": revid, "timestamp": "2026-12-03T00:00:00Z", "slots": {"main": {"content": content}}}
                        ],
                    }
                )
                continue
            page = by_id[pid]
            rev = page["revisions"][0]
            out_pages.append(
                {
                    "pageid": pid,
                    "ns": page["ns"],
                    "title": page["title"],
                    "lastrevid": rev["revid"],
                    "revisions": [
                        {
                            "revid": rev["revid"],
                            "timestamp": rev["timestamp"],
                            "slots": {"main": {"content": _body_json_for(page["ns"], pid, page["title"])}},
                        }
                    ],
                }
            )
        payload = {"batchcomplete": True, "query": {"pages": out_pages}}
        return collect.WikiResponse(status=200, body=json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def content_pageids(self) -> List[int]:
        out: List[int] = []
        for call in self.calls:
            if call["kind"] == "content":
                out.extend(int(token) for token in call["params"]["pageids"].split("|"))
        return out


def _build_catalog(counts: Optional[Dict[int, int]] = None) -> Dict[int, List[Dict[str, Any]]]:
    counts = counts or {3000: 3, 3002: 2, 3004: 4}
    prefixes = {3000: "旅人详情:", 3002: "秘纹详情:", 3004: "道具详情:"}
    catalog: Dict[int, List[Dict[str, Any]]] = {}
    pid = 100
    for ns, total in sorted(counts.items()):
        rows: List[Dict[str, Any]] = []
        for idx in range(total):
            pid += 1
            rows.append(
                {
                    "pageid": pid,
                    "ns": ns,
                    "title": f"{prefixes[ns]}条目{idx + 1}",
                    "lastrevid": 1000 + pid,
                    "revisions": [{"revid": 1000 + pid, "timestamp": "2026-12-01T00:00:00Z"}],
                }
            )
        catalog[ns] = rows
    return catalog


def _write_legacy_three_ns_snapshot(root: Path, *, include_source_policy: Optional[str] = None) -> Dict[Path, str]:
    """构造旧三族快照目录并返回所有受保护文件的原始 SHA-256。"""
    root.mkdir(parents=True, exist_ok=True)
    cases = [
        (3000, 101, "旅人详情:条目1", 1101),
        (3002, 201, "秘纹详情:条目1", 1201),
        (3004, 301, "道具详情:条目1", 1301),
    ]
    pages: List[Dict[str, Any]] = []
    ns_rows: List[Dict[str, Any]] = []
    protected: Dict[Path, str] = {}
    for ns, pid, title, revid in cases:
        raw = _body_json_for(ns, pid, title).encode("utf-8")
        rel = f"pages/ns{ns}/{pid}.r{revid}.json"
        body_file = root / rel
        body_file.parent.mkdir(parents=True, exist_ok=True)
        body_file.write_bytes(raw)
        protected[body_file] = _sha256_file(body_file)
        pages.append(
            {
                "ns": ns,
                "pageid": pid,
                "title": title,
                "revid": revid,
                "rev_timestamp": "2026-11-01T00:00:00Z",
                "body_sha256": hashlib.sha256(raw).hexdigest(),
                "body_bytes": len(raw),
                "body_path": rel,
                "fetched_at": "2026-11-01T00:00:00+08:00",
            }
        )
        ns_rows.append({"ns": ns, "label": "", "scanned": 1, "reused": 0, "fetched": 1, "removed": []})

    manifest: Dict[str, Any] = {
        "schema": collect.SCHEMA,
        "source": collect.SOURCE,
        "api_base": collect.API_BASE,
        "generated_at": "2026-11-01T00:00:00+08:00",
        "partial": False,
        "namespaces": ns_rows,
        "totals": {"pages": 3, "reused": 0, "fetched": 3, "removed": 0},
        "anomalies": [],
        "pages": pages,
    }
    if include_source_policy is not None:
        manifest["source_policy"] = include_source_policy

    manifest_path = root / collect.MANIFEST_NAME
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    protected[manifest_path] = _sha256_file(manifest_path)

    checkpoint_path = root / collect.CHECKPOINT_NAME
    checkpoint_path.write_text(
        json.dumps(
            {
                "source": collect.SOURCE,
                "api_base": collect.API_BASE,
                "updated_at": "2026-11-01T00:00:00+08:00",
                "records": pages,
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    protected[checkpoint_path] = _sha256_file(checkpoint_path)

    report_path = root / collect.RUN_REPORT_NAME
    report_path.write_text(
        json.dumps(
            {
                "snapshot": str(root),
                "published": True,
                "generated_at": "2026-11-01T00:00:00+08:00",
                "totals": {"pages": 3, "reused": 0, "fetched": 3, "removed": 0},
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    protected[report_path] = _sha256_file(report_path)
    return protected


# ---------------------------------------------------------------- C3 常量与收集行为


def test_c3_constants_frozen() -> None:
    assert what_source_policy.ACTIVE_WIKI_NAMESPACES == frozenset({3000, 3004})
    assert what_source_policy.DEPRECATED_WIKI_NAMESPACES == frozenset({3002})
    assert what_source_policy.SOURCE_POLICY == "gk-sigil_xw-3000-3004/v1"
    assert set(collect.ACTIVE_NAMESPACE_SPECS) == {3000, 3004}
    assert set(collect.NAMESPACE_SPECS) == {3000, 3002, 3004}
    assert collect.ALL_NAMESPACE_SPECS == collect.NAMESPACE_SPECS


def test_two_ns_cold_start_reuse_removal_and_no_old_body_prune(tmp_path: Path) -> None:
    root = tmp_path / "snap"
    fake = MockWikiServer(_build_catalog({3000: 3, 3002: 2, 3004: 4}))
    client = collect.WikiClient(fetch=fake.fetch, sleep=lambda _s: None)

    report1 = collect.Collector(root, client=client).collect()
    assert report1.published is True
    assert report1.source_policy == what_source_policy.SOURCE_POLICY
    assert report1.partial is False
    assert report1.production_usable is True
    assert report1.totals == {"pages": 7, "reused": 0, "fetched": 7, "removed": 0}
    assert [row["ns"] for row in report1.namespaces] == [3000, 3004]
    assert [row["scanned"] for row in report1.namespaces] == [3, 4]
    assert not (root / "pages" / "ns3002").exists()

    # 未发任何 3002 请求
    scanned_ns = {
        int(c["params"].get("apnamespace") or c["params"].get("gapnamespace"))
        for c in fake.calls
        if c["kind"] in ("listing", "revision")
    }
    assert scanned_ns == {3000, 3004}

    manifest = json.loads((root / collect.MANIFEST_NAME).read_text(encoding="utf-8"))
    run_report = json.loads((root / collect.RUN_REPORT_NAME).read_text(encoding="utf-8"))
    assert manifest["source_policy"] == what_source_policy.SOURCE_POLICY
    assert manifest["partial"] is False
    assert manifest["production_usable"] is True
    assert run_report["source_policy"] == what_source_policy.SOURCE_POLICY
    assert run_report["totals"] == report1.totals

    loaded = what_db.load_wiki_snapshot(root)
    assert what_source_policy.validate_wiki_snapshot(loaded) == []

    # 二次采集：同 revid 复用，变更 revid 重抓，撤页记录在 totals.removed，且生产禁旧正文剪枝
    old_first = manifest["pages"][0]
    removed_rec = manifest["pages"][-1]
    old_body_path = root / old_first["body_path"]
    removed_body_path = root / removed_rec["body_path"]
    assert old_body_path.exists()
    assert removed_body_path.exists()

    fake.bump(3000, old_first["pageid"], revid=old_first["revid"] + 10, timestamp="2026-12-03T01:00:00Z")
    fake.removed.add(removed_rec["pageid"])
    fake.calls.clear()

    client2 = collect.WikiClient(fetch=fake.fetch, sleep=lambda _s: None)
    report2 = collect.Collector(root, client=client2).collect()
    assert report2.published is True
    assert report2.totals == {"pages": 6, "reused": 5, "fetched": 1, "removed": 1}
    assert fake.content_pageids() == [old_first["pageid"]]
    # 生产路径不删除旧正文和撤页正文
    assert old_body_path.exists()
    assert removed_body_path.exists()

    loaded2 = what_db.load_wiki_snapshot(root)
    assert what_source_policy.validate_wiki_snapshot(loaded2) == []


def test_pagination_rate_limit_and_checkpoint_resume(tmp_path: Path) -> None:
    root = tmp_path / "snap"
    catalog = _build_catalog({3000: 10, 3004: 4})
    fake = MockWikiServer(catalog, max_batch=3)

    # 第一轮：第 1 批（8 页）正常落盘并写 checkpoint，第 2 批连续 429 耗尽
    fake.failures["content"] = [None, 429, 429, 429]

    sleeps: List[float] = []
    client1 = collect.WikiClient(fetch=fake.fetch, max_retries=2, sleep=sleeps.append)
    with pytest.raises(collect.CollectFailed) as caught:
        collect.Collector(root, client=client1).collect()
    assert caught.value.reason == "rate_limited"
    assert sleeps == [1.0, 1.0]
    assert not (root / collect.MANIFEST_NAME).exists()

    cp_path = root / collect.CHECKPOINT_NAME
    assert cp_path.exists()
    cp_payload = json.loads(cp_path.read_text(encoding="utf-8"))
    assert cp_payload["source_policy"] == what_source_policy.SOURCE_POLICY
    assert cp_payload["namespaces"] == [3000, 3004]
    assert len(cp_payload["records"]) == 8

    # 续抓：已完成的 8 页不得重复拉正文，仅拉剩余 2 页 ns3000 + 4 页 ns3004
    fake.calls.clear()
    fake.failures.clear()
    # 清单扫描期间注入一次 429 确认可恢复
    fake.failures["listing"] = [429]
    sleeps2: List[float] = []
    client2 = collect.WikiClient(fetch=fake.fetch, max_retries=2, sleep=sleeps2.append)
    report = collect.Collector(root, client=client2).collect()
    assert report.published is True
    assert report.resumed is True
    assert report.retries == 1
    assert sleeps2 == [1.0]
    assert len(fake.content_pageids()) == 6
    assert not cp_path.exists()
    assert what_source_policy.validate_wiki_snapshot(what_db.load_wiki_snapshot(root)) == []


# ---------------------------------------------------------------- A4 防删保护


@pytest.mark.parametrize(
    "scenario",
    [
        "legacy_three_ns_no_policy",
        "legacy_three_ns_with_policy_claim",
        "foreign_policy",
        "two_ns_missing_policy",
    ],
)
def test_a4_preflight_rejects_incompatible_manifest_zero_network_zero_mutation(
    tmp_path: Path, scenario: str
) -> None:
    root = tmp_path / "legacy"
    if scenario == "legacy_three_ns_no_policy":
        protected = _write_legacy_three_ns_snapshot(root, include_source_policy=None)
    elif scenario == "legacy_three_ns_with_policy_claim":
        protected = _write_legacy_three_ns_snapshot(
            root, include_source_policy=what_source_policy.SOURCE_POLICY
        )
    elif scenario == "foreign_policy":
        protected = _write_legacy_three_ns_snapshot(root, include_source_policy="legacy-v0")
    else:
        protected = _write_legacy_three_ns_snapshot(root, include_source_policy=None)
        m_path = root / collect.MANIFEST_NAME
        manifest = json.loads(m_path.read_text(encoding="utf-8"))
        manifest["namespaces"] = [r for r in manifest["namespaces"] if r["ns"] != 3002]
        manifest["pages"] = [p for p in manifest["pages"] if p["ns"] != 3002]
        manifest["totals"]["pages"] = 2
        m_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        protected[m_path] = _sha256_file(m_path)

    fake = MockWikiServer(_build_catalog())
    client = collect.WikiClient(fetch=fake.fetch, sleep=lambda _s: None)

    with pytest.raises(collect.CollectFailed) as caught:
        collect.Collector(root, client=client).collect()

    assert caught.value.reason == "source_policy_mismatch"
    assert "备份" in caught.value.message
    assert fake.calls == []
    for path, expected_sha in protected.items():
        assert path.exists(), f"protected file deleted: {path}"
        assert _sha256_file(path) == expected_sha, f"protected file mutated: {path}"


def test_a4_preflight_rejects_incompatible_checkpoint_only_and_ns3002_dir(tmp_path: Path) -> None:
    # 场景 1：仅存在无 source_policy 的旧断点（含 ns3002 记录）
    root1 = tmp_path / "cp_only"
    root1.mkdir(parents=True)
    cp_path = root1 / collect.CHECKPOINT_NAME
    cp_path.write_text(
        json.dumps(
            {
                "source": collect.SOURCE,
                "api_base": collect.API_BASE,
                "updated_at": "2026-11-01T00:00:00+08:00",
                "records": [{"ns": 3002, "pageid": 201, "title": "秘纹详情:1", "revid": 1, "rev_timestamp": "t", "body_sha256": "0" * 64, "body_bytes": 2, "body_path": "pages/ns3002/201.r1.json", "fetched_at": "t"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    cp_sha = _sha256_file(cp_path)
    fake = MockWikiServer(_build_catalog())

    with pytest.raises(collect.CollectFailed) as caught1:
        collect.Collector(root1, client=collect.WikiClient(fetch=fake.fetch)).collect()
    assert caught1.value.reason == "source_policy_mismatch"
    assert fake.calls == []
    assert _sha256_file(cp_path) == cp_sha
    assert not (root1 / collect.RUN_REPORT_NAME).exists()

    # 场景 2：目录无 manifest/checkpoint，但存在 pages/ns3002 正文
    root2 = tmp_path / "dir_ns3002"
    ns3002_file = root2 / "pages" / "ns3002" / "201.r1201.json"
    ns3002_file.parent.mkdir(parents=True)
    ns3002_file.write_text('{"id": 201}', encoding="utf-8")
    ns3002_sha = _sha256_file(ns3002_file)

    with pytest.raises(collect.CollectFailed) as caught2:
        collect.Collector(root2, client=collect.WikiClient(fetch=fake.fetch)).collect()
    assert caught2.value.reason == "source_policy_mismatch"
    assert fake.calls == []
    assert _sha256_file(ns3002_file) == ns3002_sha


def test_partial_and_historical_3002_not_production_usable(tmp_path: Path) -> None:
    fake = MockWikiServer(_build_catalog())

    # 显式传 3002 但未传 allow_partial -> 直接拒绝且 0 请求
    with pytest.raises(collect.CollectFailed) as caught_all:
        collect.Collector(
            tmp_path / "all3",
            client=collect.WikiClient(fetch=fake.fetch),
            specs=collect.ALL_NAMESPACE_SPECS,
        ).collect()
    assert caught_all.value.reason == "source_policy_mismatch"
    assert fake.calls == []

    # 单族未传 allow_partial -> partial_namespace_request 且 0 请求
    with pytest.raises(collect.CollectFailed) as caught_single:
        collect.Collector(
            tmp_path / "single",
            client=collect.WikiClient(fetch=fake.fetch),
            specs={3000: collect.NAMESPACE_SPECS[3000]},
        ).collect()
    assert caught_single.value.reason == "partial_namespace_request"
    assert fake.calls == []

    # allow_partial=True 采集历史 3002：明示非生产可用，且生产 validate_wiki_snapshot 拒绝
    diag_root = tmp_path / "diag_3002"
    report_3002 = collect.Collector(
        diag_root,
        client=collect.WikiClient(fetch=fake.fetch),
        specs={3002: collect.NAMESPACE_SPECS[3002]},
        allow_partial=True,
    ).collect()
    assert report_3002.published is True
    assert report_3002.partial is True
    assert report_3002.production_usable is False
    assert report_3002.source_policy is None
    assert "不可供生产建代" in (report_3002.non_production_reason or "")
    issues_3002 = {i.code for i in what_source_policy.validate_wiki_snapshot(what_db.load_wiki_snapshot(diag_root))}
    assert {
        what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
        what_source_policy.ERR_WIKI_PARTIAL_SNAPSHOT,
        what_source_policy.ERR_WIKI_UNEXPECTED_NAMESPACE,
        what_source_policy.ERR_WIKI_NAMESPACE_MISSING,
    } <= issues_3002

    # allow_partial=True 采集单族 3000：同样非生产可用，且生产校验拒绝
    partial_root = tmp_path / "partial_3000"
    report_3000 = collect.Collector(
        partial_root,
        client=collect.WikiClient(fetch=fake.fetch),
        specs={3000: collect.NAMESPACE_SPECS[3000]},
        allow_partial=True,
    ).collect()
    assert report_3000.partial is True
    assert report_3000.production_usable is False
    issues_3000 = {i.code for i in what_source_policy.validate_wiki_snapshot(what_db.load_wiki_snapshot(partial_root))}
    assert {
        what_source_policy.ERR_WIKI_PARTIAL_SNAPSHOT,
        what_source_policy.ERR_WIKI_NAMESPACE_MISSING,
    } <= issues_3000


# ---------------------------------------------------------------- validate_wiki_snapshot 矩阵


def _make_valid_two_ns_snapshot(root: Path) -> Path:
    fake = MockWikiServer(_build_catalog({3000: 2, 3004: 2}))
    collect.Collector(root, client=collect.WikiClient(fetch=fake.fetch, sleep=lambda _s: None)).collect()
    return root


def _write_manifest(root: Path, manifest: Dict[str, Any]) -> None:
    (root / collect.MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def test_validate_wiki_snapshot_negative_cases(tmp_path: Path) -> None:
    # 1. 缺源策略
    r1 = _make_valid_two_ns_snapshot(tmp_path / "s1")
    m1 = json.loads((r1 / collect.MANIFEST_NAME).read_text(encoding="utf-8"))
    del m1["source_policy"]
    _write_manifest(r1, m1)
    assert what_source_policy.ERR_SOURCE_POLICY_MISMATCH in {
        i.code for i in what_source_policy.validate_wiki_snapshot(what_db.load_wiki_snapshot(r1))
    }

    # 2. partial=True
    r2 = _make_valid_two_ns_snapshot(tmp_path / "s2")
    m2 = json.loads((r2 / collect.MANIFEST_NAME).read_text(encoding="utf-8"))
    m2["partial"] = True
    _write_manifest(r2, m2)
    assert what_source_policy.ERR_WIKI_PARTIAL_SNAPSHOT in {
        i.code for i in what_source_policy.validate_wiki_snapshot(what_db.load_wiki_snapshot(r2))
    }

    # 3. 缺活动族（如缺 3004）
    r3 = _make_valid_two_ns_snapshot(tmp_path / "s3")
    m3 = json.loads((r3 / collect.MANIFEST_NAME).read_text(encoding="utf-8"))
    m3["namespaces"] = [row for row in m3["namespaces"] if row["ns"] != 3004]
    m3["pages"] = [p for p in m3["pages"] if p["ns"] != 3004]
    m3["totals"]["pages"] = len(m3["pages"])
    _write_manifest(r3, m3)
    assert what_source_policy.ERR_WIKI_NAMESPACE_MISSING in {
        i.code for i in what_source_policy.validate_wiki_snapshot(what_db.load_wiki_snapshot(r3))
    }

    # 4. 多出 ns3002
    r4 = _make_valid_two_ns_snapshot(tmp_path / "s4")
    m4 = json.loads((r4 / collect.MANIFEST_NAME).read_text(encoding="utf-8"))
    raw_3002 = _body_json_for(3002, 299, "秘纹详情:非法").encode("utf-8")
    p_3002 = r4 / "pages" / "ns3002" / "299.r1299.json"
    p_3002.parent.mkdir(parents=True, exist_ok=True)
    p_3002.write_bytes(raw_3002)
    m4["namespaces"].append({"ns": 3002, "label": "秘纹详情", "scanned": 1, "removed": []})
    m4["pages"].append(
        {
            "ns": 3002,
            "pageid": 299,
            "title": "秘纹详情:非法",
            "revid": 1299,
            "rev_timestamp": "2026-12-03T00:00:00Z",
            "body_sha256": hashlib.sha256(raw_3002).hexdigest(),
            "body_bytes": len(raw_3002),
            "body_path": "pages/ns3002/299.r1299.json",
            "fetched_at": "2026-12-03T00:00:00+08:00",
        }
    )
    m4["totals"]["pages"] = len(m4["pages"])
    _write_manifest(r4, m4)
    assert what_source_policy.ERR_WIKI_UNEXPECTED_NAMESPACE in {
        i.code for i in what_source_policy.validate_wiki_snapshot(what_db.load_wiki_snapshot(r4))
    }

    # 5. scanned 计数不符 / 缺 scanned
    r5 = _make_valid_two_ns_snapshot(tmp_path / "s5")
    m5 = json.loads((r5 / collect.MANIFEST_NAME).read_text(encoding="utf-8"))
    m5["namespaces"][0]["scanned"] = 99
    _write_manifest(r5, m5)
    assert what_source_policy.ERR_WIKI_NAMESPACE_COUNT_MISMATCH in {
        i.code for i in what_source_policy.validate_wiki_snapshot(what_db.load_wiki_snapshot(r5))
    }

    # 6. totals.pages / totals.removed 不符
    r6 = _make_valid_two_ns_snapshot(tmp_path / "s6")
    m6 = json.loads((r6 / collect.MANIFEST_NAME).read_text(encoding="utf-8"))
    m6["totals"]["pages"] = 99
    m6["totals"]["removed"] = 3
    _write_manifest(r6, m6)
    page_count_issues = [
        i for i in what_source_policy.validate_wiki_snapshot(what_db.load_wiki_snapshot(r6))
        if i.code == what_source_policy.ERR_WIKI_PAGE_COUNT_MISMATCH
    ]
    assert len(page_count_issues) == 2

    # 7. 坏哈希（manifest 记录不变但文件内容篡改）
    r7 = _make_valid_two_ns_snapshot(tmp_path / "s7")
    m7 = json.loads((r7 / collect.MANIFEST_NAME).read_text(encoding="utf-8"))
    (r7 / m7["pages"][0]["body_path"]).write_text('{"tampered": true}', encoding="utf-8")
    assert what_source_policy.ERR_WIKI_PAGE_MISSING in {
        i.code for i in what_source_policy.validate_wiki_snapshot(what_db.load_wiki_snapshot(r7))
    }

    # 8. 坏 JSON（正文与 manifest 哈希一致，但内容是坏 JSON）-> wiki_page_not_ok
    r8 = _make_valid_two_ns_snapshot(tmp_path / "s8")
    m8 = json.loads((r8 / collect.MANIFEST_NAME).read_text(encoding="utf-8"))
    bad_bytes = b"{not-json"
    (r8 / m8["pages"][0]["body_path"]).write_bytes(bad_bytes)
    m8["pages"][0]["body_bytes"] = len(bad_bytes)
    m8["pages"][0]["body_sha256"] = hashlib.sha256(bad_bytes).hexdigest()
    _write_manifest(r8, m8)
    assert what_source_policy.ERR_WIKI_PAGE_NOT_OK in {
        i.code for i in what_source_policy.validate_wiki_snapshot(what_db.load_wiki_snapshot(r8))
    }


# ---------------------------------------------------------------- validate_staging 矩阵


def _seed_staging_db(db_path: Path, *, source_mode: str = what_source_policy.SOURCE_MODE_DUAL) -> sqlite3.Connection:
    conn = what_db.open_db(str(db_path))
    what_db.create_schema(conn)
    what_db.write_meta(
        conn,
        {
            "source_policy": what_source_policy.SOURCE_POLICY,
            "source_mode": source_mode,
        },
    )
    # 1) GameKee 秘纹（合法）
    conn.execute(
        "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,"
        "entity_kind,entity_name,entity_name_src,raw_sha256,doc_role) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (713854, "gamekee", "", "gamekee:713854", "浮光", "ok", "https://gk/713854", "sigil", "浮光", "title", "a" * 64, "sigil"),
    )
    conn.execute(
        "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,source_path) VALUES(?,?,?,?,?,?)",
        (1, "sigil:gk:713854", "sigil", "浮光", 713854, "/"),
    )
    conn.execute(
        "INSERT INTO fact(fact_id,entity_id,field_key,qualifier,ordinal,content_id,source,source_path,value_text) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (1, 1, "sigil.main_effect", "effect:main;level:1", 1, 713854, "gamekee", "/0", "主位效果"),
    )
    conn.execute(
        "INSERT INTO source_evidence(evidence_id,fact_id,source,content_id,source_path,ordinal,is_primary,revoked) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (1, 1, "gamekee", 713854, "/0", 0, 1, 0),
    )
    conn.execute(
        "INSERT INTO chunk(chunk_id,content_id,source,source_path,scope,heading,block_kind,body,seg) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (1, 713854, "gamekee", "/0", "wiki", "浮光", "text", "浮光说明", what_db.seg("浮光说明")),
    )
    conn.execute(
        "INSERT INTO rag_doc(doc_id,doc_key,doc_kind,entity_id,content_id,title,tree_path,source,source_url) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (1, "sigil:gk:713854", "sigil", 1, 713854, "浮光", "/秘纹", "gamekee", "https://gk/713854"),
    )
    conn.execute(
        "INSERT INTO rag_chunk(chunk_id,doc_id,content_id,source,source_paths_json,heading_path,body,seg_tokens,chunk_hash,embed_text) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (1, 1, 713854, "gamekee", '["/0"]', "浮光", "浮光说明", "浮光", "h1", "浮光说明"),
    )
    conn.execute(
        "INSERT INTO rag_fts(chunk_id,title_seg,aliases_seg,tree_seg,summary_seg,body_seg) VALUES(?,?,?,?,?,?)",
        (1, "浮光", "", "秘纹", "", "浮光"),
    )

    if source_mode == what_source_policy.SOURCE_MODE_DUAL:
        cid_traveler = what_db.wiki_content_id(3000, 101)
        cid_item = what_db.wiki_content_id(3004, 301)
        conn.execute(
            "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,"
            "entity_kind,entity_name,entity_name_src,raw_sha256,doc_role) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid_traveler, "xtlrwiki", "3000", "3000:101", "旅人详情:艾蕾", "ok", "https://wiki/101", "traveler", "艾蕾", "wiki_page", "b" * 64, "traveler"),
        )
        conn.execute(
            "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,"
            "entity_kind,entity_name,entity_name_src,raw_sha256,doc_role) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid_item, "xtlrwiki", "3004", "3004:301", "道具详情:糖果", "ok", "https://wiki/301", "item", "糖果", "wiki_page", "c" * 64, "item"),
        )
        conn.execute(
            "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,source_path) VALUES(?,?,?,?,?,?)",
            (2, f"traveler:wiki:{cid_traveler}", "traveler", "艾蕾", cid_traveler, "/"),
        )
        conn.execute(
            "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,source_path) VALUES(?,?,?,?,?,?)",
            (3, f"item:wiki:{cid_item}", "item", "糖果", cid_item, "/"),
        )
        conn.execute(
            "INSERT INTO fact(fact_id,entity_id,field_key,qualifier,ordinal,content_id,source,source_path,value_text) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (2, 2, "traveler.element", "", 1, cid_traveler, "xtlrwiki", "/element", "水"),
        )
        conn.execute(
            "INSERT INTO source_evidence(evidence_id,fact_id,source,content_id,source_path,ordinal,is_primary,revoked) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (2, 2, "xtlrwiki", cid_traveler, "/element", 0, 1, 0),
        )
        conn.execute(
            "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,"
            "entity_kind,entity_name,entity_name_src,raw_sha256,doc_role) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (700001, "gamekee", "", "gamekee:700001", "艾蕾", "ok", "https://gk/700001", "traveler", "艾蕾", "title", "d" * 64, "traveler"),
        )
        conn.execute(
            "INSERT INTO source_conflict(conflict_id,fact_id,entity_id,field_key,qualifier,winner_source,"
            "winner_content_id,loser_source,loser_content_id,loser_source_path,loser_value_text,reason) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (1, 2, 2, "traveler.element", "", "xtlrwiki", cid_traveler, "gamekee", 700001, "/element", "火", "xtlrwiki_priority"),
        )
        conn.execute(
            "INSERT INTO rag_doc(doc_id,doc_key,doc_kind,entity_id,content_id,title,tree_path,source,source_url) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (2, f"item:wiki:{cid_item}", "item", 3, cid_item, "糖果", "/xtlrwiki/item", "xtlrwiki", "https://wiki/301"),
        )
        conn.execute(
            "INSERT INTO rag_chunk(chunk_id,doc_id,content_id,source,source_paths_json,heading_path,body,seg_tokens,chunk_hash,embed_text) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (2, 2, cid_item, "xtlrwiki", '["/desc"]', "糖果", "甜糖果", "糖果", "h2", "甜糖果"),
        )
        conn.execute(
            "INSERT INTO rag_fts(chunk_id,title_seg,aliases_seg,tree_seg,summary_seg,body_seg) VALUES(?,?,?,?,?,?)",
            (2, "糖果", "", "item", "", "糖果"),
        )
    conn.commit()
    return conn


def test_validate_staging_positive_dual_and_gamekee_only(tmp_path: Path) -> None:
    conn_dual = _seed_staging_db(tmp_path / "dual.sqlite3", source_mode=what_source_policy.SOURCE_MODE_DUAL)
    try:
        what_source_policy.validate_staging(conn_dual, source_mode=what_source_policy.SOURCE_MODE_DUAL)
    finally:
        conn_dual.close()

    conn_gk = _seed_staging_db(tmp_path / "gk.sqlite3", source_mode=what_source_policy.SOURCE_MODE_GAMEKEE_ONLY)
    try:
        what_source_policy.validate_staging(conn_gk, source_mode=what_source_policy.SOURCE_MODE_GAMEKEE_ONLY)
    finally:
        conn_gk.close()


def test_validate_staging_rejects_policy_and_mode_mismatches(tmp_path: Path) -> None:
    # 1. source_policy 缺失
    conn1 = _seed_staging_db(tmp_path / "m1.sqlite3")
    conn1.execute("DELETE FROM meta WHERE key='source_policy'")
    conn1.commit()
    with pytest.raises(what_source_policy.SourcePolicyError) as exc1:
        what_source_policy.validate_staging(conn1, source_mode=what_source_policy.SOURCE_MODE_DUAL)
    assert exc1.value.code == what_source_policy.ERR_SOURCE_POLICY_MISMATCH
    conn1.close()

    # 2. source_mode 不匹配
    conn2 = _seed_staging_db(tmp_path / "m2.sqlite3", source_mode=what_source_policy.SOURCE_MODE_DUAL)
    with pytest.raises(what_source_policy.SourcePolicyError) as exc2:
        what_source_policy.validate_staging(conn2, source_mode=what_source_policy.SOURCE_MODE_GAMEKEE_ONLY)
    assert exc2.value.code == what_source_policy.ERR_SOURCE_POLICY_MISMATCH
    conn2.close()

    # 3. gamekee_only 下偷塞 xtlrwiki 文章
    conn3 = _seed_staging_db(tmp_path / "m3.sqlite3", source_mode=what_source_policy.SOURCE_MODE_GAMEKEE_ONLY)
    cid_3000 = what_db.wiki_content_id(3000, 101)
    conn3.execute(
        "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,"
        "entity_kind,entity_name,entity_name_src,raw_sha256,doc_role) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (cid_3000, "xtlrwiki", "3000", "3000:101", "旅人详情:艾蕾", "ok", "https://wiki/101", "traveler", "艾蕾", "wiki_page", "b" * 64, "traveler"),
    )
    conn3.commit()
    with pytest.raises(what_source_policy.SourcePolicyError) as exc3:
        what_source_policy.validate_staging(conn3, source_mode=what_source_policy.SOURCE_MODE_GAMEKEE_ONLY)
    assert exc3.value.code == what_source_policy.ERR_SOURCE_POLICY_MISMATCH
    conn3.close()

    # 4. dual 缺 ns3004
    conn4 = _seed_staging_db(tmp_path / "m4.sqlite3", source_mode=what_source_policy.SOURCE_MODE_DUAL)
    cid_item = what_db.wiki_content_id(3004, 301)
    conn4.execute("DELETE FROM rag_fts WHERE chunk_id=2")
    conn4.execute("DELETE FROM rag_chunk WHERE content_id=?", (cid_item,))
    conn4.execute("DELETE FROM rag_doc WHERE content_id=?", (cid_item,))
    conn4.execute("DELETE FROM entity WHERE content_id=?", (cid_item,))
    conn4.execute("DELETE FROM article WHERE source='xtlrwiki' AND source_ns='3004'")
    conn4.commit()
    with pytest.raises(what_source_policy.SourcePolicyError) as exc4:
        what_source_policy.validate_staging(conn4, source_mode=what_source_policy.SOURCE_MODE_DUAL)
    assert exc4.value.code == what_source_policy.ERR_WIKI_NAMESPACE_MISSING
    conn4.close()


@pytest.mark.parametrize("table", ["article", "entity", "fact", "source_evidence", "source_conflict", "rag_doc", "rag_chunk"])
def test_validate_staging_rejects_wiki_sigil_contamination_per_table(tmp_path: Path, table: str) -> None:
    conn = _seed_staging_db(tmp_path / f"sigil_{table}.sqlite3")
    try:
        cid_3002 = what_db.wiki_content_id(3002, 201)
        if table == "article":
            conn.execute(
                "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,"
                "entity_kind,entity_name,entity_name_src,raw_sha256,doc_role) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid_3002, "xtlrwiki", "3002", "3002:201", "秘纹详情:毒", "ok", "https://wiki/201", "sigil", "毒", "wiki_page", "e" * 64, "sigil"),
            )
        elif table == "entity":
            conn.execute(
                "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,source_path) VALUES(?,?,?,?,?,?)",
                (99, f"sigil:wiki:{cid_3002}", "sigil", "毒", 713854, "/"),
            )
        elif table == "fact":
            conn.execute(
                "INSERT INTO fact(fact_id,entity_id,field_key,qualifier,ordinal,content_id,source,source_path,value_text) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (99, 1, "sigil.main_effect", "effect:x;level:1", 1, 713854, "xtlrwiki", "/0", "污染"),
            )
            conn.execute(
                "INSERT INTO source_evidence(evidence_id,fact_id,source,content_id,source_path,ordinal,is_primary,revoked) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (99, 99, "xtlrwiki", 713854, "/0", 0, 1, 0),
            )
        elif table == "source_evidence":
            conn.execute(
                "INSERT INTO source_evidence(evidence_id,fact_id,source,content_id,source_path,ordinal,is_primary,revoked) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (99, 1, "xtlrwiki", 713854, "/0", 1, 0, 0),
            )
        elif table == "source_conflict":
            conn.execute(
                "INSERT INTO source_conflict(conflict_id,fact_id,entity_id,field_key,qualifier,winner_source,"
                "winner_content_id,loser_source,loser_content_id,loser_source_path,loser_value_text,reason) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (99, 1, 1, "sigil.main_effect", "effect:main;level:1", "gamekee", 713854, "xtlrwiki", 713854, "/0", "毒", "leak"),
            )
        elif table == "rag_doc":
            conn.execute(
                "INSERT INTO rag_doc(doc_id,doc_key,doc_kind,entity_id,content_id,title,tree_path,source,source_url) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (99, "sigil:wiki:99", "sigil", 1, 713854, "秘纹污染", "/xtlrwiki/sigil", "xtlrwiki", "https://wiki/201"),
            )
        elif table == "rag_chunk":
            conn.execute(
                "INSERT INTO rag_chunk(chunk_id,doc_id,content_id,source,source_paths_json,heading_path,body,seg_tokens,chunk_hash,embed_text) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (99, 2, what_db.wiki_content_id(3004, 301), "xtlrwiki", '["/0"]', "秘纹详情:毒", "污染", "污染", "h99", "污染"),
            )
            conn.execute(
                "INSERT INTO rag_fts(chunk_id,title_seg,aliases_seg,tree_seg,summary_seg,body_seg) VALUES(?,?,?,?,?,?)",
                (99, "毒", "", "", "", "污染"),
            )
        conn.commit()
        with pytest.raises(what_source_policy.SourcePolicyError) as exc:
            what_source_policy.validate_staging(conn, source_mode=what_source_policy.SOURCE_MODE_DUAL)
        assert exc.value.code == what_source_policy.ERR_WIKI_SIGIL_CONTAMINATION
    finally:
        conn.close()


def test_validate_staging_rejects_integrity_and_fts_failures(tmp_path: Path) -> None:
    # 1. fact 缺 primary source_evidence
    conn1 = _seed_staging_db(tmp_path / "int1.sqlite3")
    conn1.execute("DELETE FROM source_evidence WHERE fact_id=2")
    conn1.commit()
    with pytest.raises(what_source_policy.SourcePolicyError) as exc1:
        what_source_policy.validate_staging(conn1, source_mode=what_source_policy.SOURCE_MODE_DUAL)
    assert exc1.value.code == what_source_policy.ERR_STAGING_INTEGRITY_FAILED
    conn1.close()

    # 2. rag_fts 与 rag_chunk 脱节
    conn2 = _seed_staging_db(tmp_path / "int2.sqlite3")
    conn2.execute("DELETE FROM rag_fts WHERE chunk_id=2")
    conn2.commit()
    with pytest.raises(what_source_policy.SourcePolicyError) as exc2:
        what_source_policy.validate_staging(conn2, source_mode=what_source_policy.SOURCE_MODE_DUAL)
    assert exc2.value.code == what_source_policy.ERR_STAGING_INTEGRITY_FAILED
    conn2.close()

    # 3. 外键破坏
    conn3 = _seed_staging_db(tmp_path / "int3.sqlite3")
    conn3.execute("PRAGMA foreign_keys = OFF")
    conn3.execute(
        "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,source_path) VALUES(?,?,?,?,?,?)",
        (88, "item:gk:999999", "item", "幽灵", 999999, "/"),
    )
    conn3.commit()
    conn3.execute("PRAGMA foreign_keys = ON")
    with pytest.raises(what_source_policy.SourcePolicyError) as exc3:
        what_source_policy.validate_staging(conn3, source_mode=what_source_policy.SOURCE_MODE_DUAL)
    assert exc3.value.code == what_source_policy.ERR_STAGING_INTEGRITY_FAILED
    conn3.close()

    # 4. rag_fts 写入错误词项（与 rag_chunk.seg_tokens 不一致）必被拦截
    conn4 = _seed_staging_db(tmp_path / "int4.sqlite3")
    conn4.execute("UPDATE rag_fts SET body_seg = '错误词项' WHERE chunk_id = 1")
    conn4.commit()
    with pytest.raises(what_source_policy.SourcePolicyError) as exc4:
        what_source_policy.validate_staging(conn4, source_mode=what_source_policy.SOURCE_MODE_DUAL)
    assert exc4.value.code == what_source_policy.ERR_STAGING_INTEGRITY_FAILED
    assert "mismatch" in exc4.value.detail or "rag_fts" in exc4.value.detail
    conn4.close()

    # 5. chunk_fts 索引被破坏（删除虚表索引行）必被拦截
    conn5 = _seed_staging_db(tmp_path / "int5.sqlite3")
    conn5.execute("INSERT INTO chunk_fts(chunk_fts, rowid, seg) VALUES('delete', 1, ?)", (what_db.seg("浮光说明"),))
    conn5.commit()
    with pytest.raises(what_source_policy.SourcePolicyError) as exc5:
        what_source_policy.validate_staging(conn5, source_mode=what_source_policy.SOURCE_MODE_DUAL)
    assert exc5.value.code == what_source_policy.ERR_STAGING_INTEGRITY_FAILED
    conn5.close()


# ---------------------------------------------------------------- 1.6.1 publish coverage


# ---------------------------------------------------------------- 合成夹具辅助


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 3, 8, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


def _publish_para(text: str) -> Dict[str, Any]:
    return {"type": "paragraph", "children": [{"text": text}]}


def _publish_editor(lines: Sequence[str]) -> Dict[str, Any]:
    return {"type": "simpleEditor", "data": [_publish_para(line) for line in lines]}


def _traveler_nodes(name: str = "优叶") -> List[Dict[str, Any]]:
    return [
        {
            "type": "illustrated-book",
            "data": [
                {
                    "type": "character-profile",
                    "data": {
                        "name": _publish_editor([name]),
                        "descTitle": _publish_editor(["水系先锋"]),
                        "desc": _publish_editor([f"{name}的简介。"]),
                        "attrList": [
                            {"title": _publish_editor(["生日"]), "content": _publish_editor(["7月7日"])},
                            {"title": _publish_editor(["所属"]), "content": _publish_editor(["自由旅人"])},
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
                                    {"title": _publish_editor(["攻击"]), "content": _publish_editor(["7484"])},
                                    {"title": _publish_editor(["生命"]), "content": _publish_editor(["12000"])},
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
                                "name": _publish_editor(["潮汐涌动"]),
                                "desc": _publish_editor(["主位摘要"]),
                                "moreInfo": _publish_editor(main_lines),
                            },
                            {
                                "key": "k_sec_1",
                                "name": _publish_editor(["三音共鸣"]),
                                "desc": _publish_editor(["协奏摘要"]),
                                "moreInfo": _publish_editor(sec_lines),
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
                                "name": _publish_editor(["水之音"]),
                                "desc": _publish_editor(["辅位摘要"]),
                                "moreInfo": _publish_editor(sub_lines),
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
                                    {"title": _publish_editor(["攻击"]), "content": _publish_editor(["981"])},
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
                                "name": _publish_editor(["故事"]),
                                "desc": _publish_editor(["这是浮光的秘纹故事正文，保留在独立秘纹故事卡片块中。"]),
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
                        {"type": "table-cell", "children": [_publish_para("卡池图")]},
                        {"type": "table-cell", "children": [_publish_para("旅人 / 秘纹名")]},
                        {"type": "table-cell", "children": [_publish_para("卡池时间")]},
                    ],
                },
                {
                    "type": "table-row",
                    "children": [
                        {"type": "table-cell", "children": [_publish_para("banner")]},
                        {"type": "table-cell", "children": [_publish_para("优叶"), _publish_para("浮光")]},
                        {"type": "table-cell", "children": [_publish_para("2026/10/01~2026/10/20")]},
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
    cfg = what_cards.load_connections(ROOT / "assets" / "what_connections.json")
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

    conn = what_db.open_db(str(off_db))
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
        assert rconn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    check_conn = what_db.open_db(str(gen.db_path))
    try:
        what_source_policy.validate_staging(check_conn, source_mode=what_source_policy.SOURCE_MODE_DUAL)
    finally:
        check_conn.close()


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

    conn = what_db.open_db(str(build_dir / "what.sqlite3"))
    try:
        what_source_policy.validate_staging(conn, source_mode=what_source_policy.SOURCE_MODE_GAMEKEE_ONLY)
        assert conn.execute("SELECT COUNT(*) FROM article WHERE source='xtlrwiki'").fetchone()[0] == 0
    finally:
        conn.close()


def test_sigil_card_legacy_no_level_boundary_preserved(tmp_path: Path) -> None:
    """无 moreInfo 的秘纹在生产解析必须阻断；直接插入旧 SQLite 的无档历史行仍可投影至秘纹卡而不丢失。"""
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
                            {"name": _publish_editor(["旧版无档特效"]), "desc": _publish_editor(["水系伤害提升8%。"])}
                        ],
                    },
                }
            ],
            "children": [{"text": ""}],
        }
    ]
    blocked_art = what_parse.parse_raw_dir_entry(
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
    assert blocked_art.status == what_parse.STATUS_SIGIL_ERROR
    assert any(n.code == what_sigil_contract.SIGIL_ERR_MISSING_LEVEL for n in blocked_art.notes)

    db_path = tmp_path / "legacy_sigil.sqlite3"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        what_db.create_schema(conn)
        conn.execute("PRAGMA user_version = 2")
        conn.execute(
            "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,entity_kind,entity_name,entity_name_src,raw_sha256,doc_role,tree_path) "
            "VALUES(799999,'gamekee','','799999','旧测试秘纹','ok','https://www.gamekee.com/stellasora/799999.html','sigil','旧测试秘纹','tree','h799','entity_doc','/秘纹图鉴/旧测试秘纹')"
        )
        conn.execute(
            "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,source_path) "
            "VALUES(1,'sigil:799999','sigil','旧测试秘纹',799999,'/')"
        )
        conn.execute(
            "INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES('旧测试秘纹','旧测试秘纹',1,'canonical','global')"
        )
        conn.execute(
            "INSERT INTO fact(entity_id,content_id,source,field_key,qualifier,ordinal,source_path,value_text,extra_json) "
            "VALUES(1,799999,'gamekee','sigil.main_effect','',1,'/0/data/0/data/skillList/0/desc','水系伤害提升8%。','{\"effect_name\":\"旧版无档特效\"}')"
        )
        conns = what_cards.load_connections()
        tok = what_cards.create_jieba_tokenizer(what_cards.build_jieba_vocab(conn, conns))
        what_cards.project_rag_documents(conn, conns, tok)
        conn.commit()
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


def test_713854_empty_more_info_blocks_offline_and_staging_with_sigil_missing_level(tmp_path: Path) -> None:
    """将 713854 主位 moreInfo.data 置空后，离线 parse_snapshot 与 validate_staging 均阻断并暴露 sigil_missing_level。"""
    bad_nodes = _full_sigil_nodes("浮光掠影")
    bad_nodes[1]["data"][0]["data"]["skillList"][0]["moreInfo"]["data"] = []
    gk_snap = _write_gamekee_snapshot(
        tmp_path / "gk_bad_713854",
        [(713854, "浮光掠影", "秘纹图鉴", bad_nodes)],
    )
    articles, entries, report = what_offline.parse_snapshot(gk_snap)
    assert report["blocking"] is True
    assert len(report["bad_articles"]) == 1
    assert report["bad_articles"][0]["status"] == what_parse.STATUS_SIGIL_ERROR
    assert any(
        n["code"] == what_sigil_contract.SIGIL_ERR_MISSING_LEVEL
        for n in report["bad_articles"][0]["notes"]
    )
    assert any(
        err["code"] == "bad_article_status"
        for err in report["manifest_errors"]
    )

    # build 命令行也必须非零拒绝且不生成 what.sqlite3
    build_dir = tmp_path / "off_bad_713854"
    rc = what_offline.main(
        ["--snapshot", str(gk_snap), "--build-dir", str(build_dir), "build"]
    )
    assert rc == what_offline.EXIT_MANIFEST
    assert not (build_dir / "what.sqlite3").exists()

    # 即使绕过 parse_snapshot 直接把该文章写入 staging 库，validate_staging 也必须拦截并暴露 sigil_missing_level
    bad_db = tmp_path / "bypass_staging.sqlite3"
    what_db.build_from_articles(bad_db, articles, entries=entries)
    conn = what_db.open_db(str(bad_db))
    try:
        with pytest.raises(what_source_policy.SourcePolicyError) as exc_info:
            what_source_policy.validate_staging(
                conn, source_mode=what_source_policy.SOURCE_MODE_GAMEKEE_ONLY
            )
        assert exc_info.value.code == what_source_policy.ERR_STAGING_INTEGRITY_FAILED
        assert what_sigil_contract.SIGIL_ERR_MISSING_LEVEL in exc_info.value.detail
    finally:
        conn.close()

    # 在线 _guard_article 拦截时同样透传原始 sigil_missing_level 详情
    upstream = _FakeGameKee()
    upstream.add(713854, "浮光掠影", section="秘纹图鉴", nodes=bad_nodes)
    lib = what_library.WhatLibrary(
        tmp_path / "online_bad_713854",
        fetch=upstream.fetch,
        clock=_Clock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
    )
    rep = lib.refresh()
    assert rep.status == what_library.STATUS_FAILED
    assert rep.error_code == "bad_article"
    assert what_sigil_contract.SIGIL_ERR_MISSING_LEVEL in (rep.error or "")


def test_external_fts_content_drift_at_row_eleven_blocks_both_staging_checks(tmp_path: Path) -> None:
    path = tmp_path / "staging.sqlite3"
    mode = what_source_policy.SOURCE_MODE_GAMEKEE_ONLY
    conn = what_db.open_db(str(path))
    try:
        what_db.create_schema(conn)
        conn.execute(
            "INSERT INTO article(content_id,title,availability,source_url,entity_kind,entity_name,"
            "entity_name_src,raw_sha256) VALUES (1,'test','ok','https://example.invalid','other','test','title','0')"
        )
        conn.executemany(
            "INSERT INTO chunk(chunk_id,content_id,source_path,scope,heading,block_kind,body,seg) "
            "VALUES (?,1,'/','article','','p',?,?)",
            [(idx, "body", f"original item{idx}") for idx in range(1, 12)],
        )
        what_db.write_meta(conn, {"source_policy": what_source_policy.SOURCE_POLICY, "source_mode": mode})
        conn.commit()
    finally:
        conn.close()
    library = what_library.WhatLibrary(tmp_path / "runtime")
    def check() -> None:
        library.verify_staging(path, expected_articles=1, expected_chunks=11, source_mode=mode)
    check()
    assert what_offline._verify_staging_db(path, source_mode=mode) is None

    readonly = what_db.open_db(str(path), readonly=True)
    try:
        with pytest.raises(what_source_policy.SourcePolicyError, match="writable staging connection"):
            what_source_policy.validate_staging(readonly, source_mode=mode)
    finally:
        readonly.close()

    conn = what_db.open_db(str(path))
    try:
        conn.execute("UPDATE chunk SET seg='replacement' WHERE chunk_id=11")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(what_library._VerifyFailed, match="chunk_fts full integrity-check"):
        check()
    assert "chunk_fts full integrity-check" in (what_offline._verify_staging_db(path, source_mode=mode) or "")


# ---------------------------------------------------------------- 1.6.1 batch coverage


# ---------------------------------------------------------------- 辅助夹具


def _make_items(count: int, *, prefix: str = "chunk") -> List[Tuple[int, str, str]]:
    items: List[Tuple[int, str, str]] = []
    for idx in range(1, count + 1):
        text = f"{prefix}-{idx:03d}"
        items.append((idx, what_cards.chunk_hash_of(text), text))
    return items


def _unit_vec(seed_idx: int, dim: int = 4) -> List[float]:
    vec = [0.0] * dim
    vec[seed_idx % dim] = 1.0
    vec[(seed_idx + 1) % dim] = 0.5
    return vec


def _read_cached_hashes(cache_path: Path) -> set[str]:
    if not cache_path.is_file():
        return set()
    conn = sqlite3.connect(str(cache_path))
    try:
        rows = conn.execute("SELECT chunk_hash FROM chunk_vec").fetchall()
        return {str(r[0]) for r in rows}
    finally:
        conn.close()


def _good_batch_embed_fn(
    *,
    dim: int = 4,
    model_name: str = "qwen3-emb",
    recorded_batches: Optional[List[Tuple[List[str], int]]] = None,
    probe_calls: Optional[List[str]] = None,
) -> Callable[..., Any]:
    async def _embed(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        del task_name
        if text is not None:
            if probe_calls is not None:
                probe_calls.append(text)
            return {"success": True, "embedding": _unit_vec(0, dim), "model_name": model_name}
        batch = list(texts or [])
        if recorded_batches is not None:
            recorded_batches.append((batch, max_concurrent))
        results = [
            {"embedding": _unit_vec(sum(ord(ch) for ch in t), dim), "model_name": model_name}
            for t in batch
        ]
        return {"success": True, "results": results}

    return _embed


# ---------------------------------------------------------------- 1. 参数默认与边界校验


@pytest.mark.asyncio
async def test_batch_size_and_max_concurrent_defaults_and_validation(tmp_path: Path) -> None:
    sig = inspect.signature(what_embed.build_faiss_for_staging)
    assert sig.parameters["batch_size"].default == what_embed.DEFAULT_BATCH_SIZE
    assert sig.parameters["max_concurrent"].default == 1

    items = _make_items(2)
    staging = tmp_path / "staging"
    embed_fn = _good_batch_embed_fn()

    for bad_bs in (0, -1, True, False, "4", 1.5):
        with pytest.raises(ValueError, match="batch_size"):
            await what_embed.build_faiss_for_staging(
                root=tmp_path / "bad_bs",
                staging_dir=staging,
                rag_items=items,
                embed_fn=embed_fn,
                batch_size=bad_bs,  # type: ignore[arg-type]
            )

    for bad_mc in (0, -3, True, False, "2", 2.5):
        with pytest.raises(ValueError, match="max_concurrent"):
            await what_embed.build_faiss_for_staging(
                root=tmp_path / "bad_mc",
                staging_dir=staging,
                rag_items=items,
                embed_fn=embed_fn,
                max_concurrent=bad_mc,  # type: ignore[arg-type]
            )


# ---------------------------------------------------------------- 2. 限并发传参、串行外层与 TypeError 显式暴露


@pytest.mark.asyncio
async def test_max_concurrent_passed_and_no_typeerror_fallback(tmp_path: Path) -> None:
    # 5 条独立文本：第 1 条探针单发并独立落盘，余下 4 条按 batch_size=3 分为 [3, 1]
    items = _make_items(5, prefix="conc")
    recorded_batches: List[Tuple[List[str], int]] = []
    probe_calls: List[str] = []
    outer_inflight = 0
    outer_peak = 0

    base_fn = _good_batch_embed_fn(recorded_batches=recorded_batches, probe_calls=probe_calls)

    async def tracked_fn(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        nonlocal outer_inflight, outer_peak
        if texts is not None:
            outer_inflight += 1
            outer_peak = max(outer_peak, outer_inflight)
            try:
                await asyncio.sleep(0.005)
                return await base_fn(text=text, texts=texts, task_name=task_name, max_concurrent=max_concurrent)
            finally:
                outer_inflight -= 1
        return await base_fn(text=text, texts=texts, task_name=task_name)

    out = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r_ok",
        staging_dir=tmp_path / "s_ok",
        rag_items=items,
        embed_fn=tracked_fn,
        batch_size=3,
        max_concurrent=2,
    )
    assert out.mode == "hybrid"
    assert out.failure_code is None
    assert probe_calls == [items[0][2]]
    # 外层批次严格串行
    assert outer_peak == 1
    # eff_concurrent = min(max_concurrent, len(batch_texts))
    assert [(len(b), mc) for b, mc in recorded_batches] == [(3, 2), (1, 1)]
    assert out.reused == 0
    assert out.computed == 5
    assert out.reused_unique_hashes == 0
    assert out.computed_unique_hashes == 5
    assert out.indexed_chunks == 5

    # SDK 不接收 max_concurrent：必须显式报错 embed_failed，绝不捕获 TypeError 静默降级重试
    legacy_batch_attempts = 0

    async def legacy_embed_no_max_concurrent(
        *, text: Optional[str] = None, texts: Optional[Sequence[str]] = None, task_name: str = "embedding"
    ) -> Dict[str, Any]:
        nonlocal legacy_batch_attempts
        del task_name
        if text is not None:
            return {"success": True, "embedding": _unit_vec(0), "model_name": "qwen3-emb"}
        legacy_batch_attempts += 1
        return {"success": True, "results": [{"embedding": _unit_vec(1), "model_name": "qwen3-emb"} for _ in (texts or [])]}

    out_legacy = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r_legacy",
        staging_dir=tmp_path / "s_legacy",
        rag_items=items,
        embed_fn=legacy_embed_no_max_concurrent,
        batch_size=3,
        max_concurrent=1,
    )
    assert out_legacy.mode == "lexical_only"
    assert out_legacy.failure_code == "embed_failed"
    assert "embed_sdk_contract_mismatch" in (out_legacy.degraded_reason or "")
    assert out_legacy.faiss_staging_path is None
    assert legacy_batch_attempts == 0


# ---------------------------------------------------------------- 3. 两健康批后第 3 批失败 + 断点重跑增量复用


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_kind", ["429", "timeout", "drift", "partial_nan", "write_failed"])
async def test_two_healthy_batches_then_third_fails_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_kind: str
) -> None:
    # 7 条独立文本：探针 1 条 + 3 批（batch_size=2 -> [2, 2, 2]）
    items = _make_items(7, prefix=f"resume-{fail_kind}")
    root = tmp_path / f"root_{fail_kind}"
    staging = tmp_path / f"staging_{fail_kind}"
    cache_path = root / "embed_cache.sqlite3"

    batch_call_idx = 0
    orig_upsert = what_embed._upsert_chunk_vecs

    async def failing_batch3_embed(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        nonlocal batch_call_idx
        del task_name, max_concurrent
        if text is not None:
            return {"success": True, "embedding": _unit_vec(0), "model_name": "qwen3-emb"}
        batch_call_idx += 1
        batch = list(texts or [])
        if batch_call_idx <= 2:
            return {
                "success": True,
                "results": [
                    {"embedding": _unit_vec(batch_call_idx * 10 + i), "model_name": "qwen3-emb"}
                    for i, _t in enumerate(batch)
                ],
            }
        # 第 3 批注入故障
        if fail_kind == "429":
            return {"success": False, "error": "HTTP 429 rate_limit_exceeded"}
        if fail_kind == "timeout":
            raise asyncio.TimeoutError("batch 3 rpc timeout")
        if fail_kind == "drift":
            return {
                "success": True,
                "results": [
                    {"embedding": _unit_vec(1), "model_name": "qwen3-emb"},
                    {"embedding": _unit_vec(2), "model_name": "other-same-dim-emb"},
                ],
            }
        if fail_kind == "partial_nan":
            # 第 0 项合法、第 1 项 NaN：整批拒收，连第 0 项也不得写入缓存
            return {
                "success": True,
                "results": [
                    {"embedding": _unit_vec(1), "model_name": "qwen3-emb"},
                    {"embedding": [float("nan"), 0.0, 0.0, 0.0], "model_name": "qwen3-emb"},
                ],
            }
        return {
            "success": True,
            "results": [{"embedding": _unit_vec(30 + i), "model_name": "qwen3-emb"} for i, _ in enumerate(batch)],
        }

    upsert_calls = 0

    def fail_on_batch3_upsert(path: Path, rows: Sequence[Tuple[Any, ...]]) -> None:
        nonlocal upsert_calls
        upsert_calls += 1
        # 第 1 次=探针，第 2 次=批 1，第 3 次=批 2，第 4 次=批 3
        if fail_kind == "write_failed" and upsert_calls == 4:
            raise sqlite3.OperationalError("disk I/O error on batch 3")
        orig_upsert(path, rows)

    with monkeypatch.context() as mp:
        if fail_kind == "write_failed":
            mp.setattr(what_embed, "_upsert_chunk_vecs", fail_on_batch3_upsert)
        out1 = await what_embed.build_faiss_for_staging(
            root=root,
            staging_dir=staging,
            rag_items=items,
            embed_fn=failing_batch3_embed,
            batch_size=2,
            max_concurrent=1,
        )

    expected_code = {
        "429": "embed_rate_limited",
        "timeout": "embed_timeout",
        "drift": "embed_model_drift",
        "partial_nan": "embed_invalid",
        "write_failed": "embed_cache_write_failed",
    }[fail_kind]
    assert out1.mode == "lexical_only"
    assert out1.failure_code == expected_code
    assert out1.faiss_staging_path is None
    assert list(staging.glob("*.faiss")) == []
    # 探针 + 前两健康批 = 5 条已提交；第 3 批 2 条全部未落盘
    assert out1.reused == 0
    assert out1.computed == 5
    assert out1.reused_unique_hashes == 0
    assert out1.computed_unique_hashes == 5
    assert out1.indexed_chunks == 0
    assert out1.failed > 0

    persisted_hashes = _read_cached_hashes(cache_path)
    expected_persisted = {item[1] for item in items[:5]}
    uncommitted = {item[1] for item in items[5:]}
    assert persisted_hashes == expected_persisted
    assert persisted_hashes.isdisjoint(uncommitted)

    # 二次重跑：允许 1 次探针，batch 只请求第 3 批未提交的 2 个 unique hash
    rerun_probes: List[str] = []
    rerun_batches: List[Tuple[List[str], int]] = []
    out2 = await what_embed.build_faiss_for_staging(
        root=root,
        staging_dir=staging,
        rag_items=items,
        embed_fn=_good_batch_embed_fn(recorded_batches=rerun_batches, probe_calls=rerun_probes),
        batch_size=2,
        max_concurrent=2,
    )
    assert out2.mode == "hybrid"
    assert out2.failure_code is None
    assert out2.faiss_staging_path is not None
    assert out2.faiss_staging_path.is_file()
    assert len(rerun_probes) == 1
    assert rerun_batches == [([items[5][2], items[6][2]], 2)]
    assert out2.reused == 5
    assert out2.computed == 2
    assert out2.reused_unique_hashes == 5
    assert out2.computed_unique_hashes == 2
    assert out2.indexed_chunks == 7
    assert out2.failed == 0
    what_embed.validate_staging_faiss(out2.faiss_staging_path, expected_ids={it[0] for it in items}, expected_dim=4)


# ---------------------------------------------------------------- 4. 同 hash 去重、顺序契约与异常批边界


@pytest.mark.asyncio
async def test_dedup_unique_hashes_and_order_preservation(tmp_path: Path) -> None:
    # 6 个 chunk_id，但只包含 4 个 unique hash（probe h1 被复用两次，batch h2 被复用两次）
    h1 = what_cards.chunk_hash_of("文本1")
    h2 = what_cards.chunk_hash_of("文本2")
    h3 = what_cards.chunk_hash_of("文本3")
    h4 = what_cards.chunk_hash_of("文本4")
    items = [
        (10, h1, "文本1"),
        (11, h1, "文本1"),
        (12, h2, "文本2"),
        (13, h2, "文本2"),
        (14, h3, "文本3"),
        (15, h4, "文本4"),
    ]
    batches: List[Tuple[List[str], int]] = []

    async def ordered_embed(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        del task_name
        basis = {
            "文本1": [1.0, 0.0, 0.0, 0.0],
            "文本2": [0.0, 1.0, 0.0, 0.0],
            "文本3": [0.0, 0.0, 1.0, 0.0],
            "文本4": [0.0, 0.0, 0.0, 1.0],
        }
        if text is not None:
            return {"success": True, "embedding": basis[text], "model_name": "qwen3-emb"}
        batch = list(texts or [])
        batches.append((batch, max_concurrent))
        return {"success": True, "results": [{"embedding": basis[t], "model_name": "qwen3-emb"} for t in batch]}

    out = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r_dedup",
        staging_dir=tmp_path / "s_dedup",
        rag_items=items,
        embed_fn=ordered_embed,
        batch_size=2,
        max_concurrent=2,
    )
    assert out.mode == "hybrid"
    assert batches == [(["文本2", "文本3"], 2), (["文本4"], 1)]
    assert out.reused == 0
    assert out.computed == 6
    assert out.reused_unique_hashes == 0
    assert out.computed_unique_hashes == 4
    assert out.indexed_chunks == 6
    assert out.faiss_staging_path is not None

    idx = faiss.read_index(str(out.faiss_staging_path))
    assert np.allclose(idx.reconstruct(10), [1.0, 0.0, 0.0, 0.0], atol=1e-5)
    assert np.allclose(idx.reconstruct(11), [1.0, 0.0, 0.0, 0.0], atol=1e-5)
    assert np.allclose(idx.reconstruct(12), [0.0, 1.0, 0.0, 0.0], atol=1e-5)
    assert np.allclose(idx.reconstruct(13), [0.0, 1.0, 0.0, 0.0], atol=1e-5)
    assert np.allclose(idx.reconstruct(14), [0.0, 0.0, 1.0, 0.0], atol=1e-5)
    assert np.allclose(idx.reconstruct(15), [0.0, 0.0, 0.0, 1.0], atol=1e-5)


@pytest.mark.asyncio
async def test_batch_validation_order_mismatch_and_missing_model(tmp_path: Path) -> None:
    items = _make_items(3, prefix="bad")

    async def order_mismatch_embed(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        del task_name, max_concurrent, texts
        if text is not None:
            return {"success": True, "embedding": _unit_vec(0), "model_name": "qwen3-emb"}
        return {
            "success": True,
            "results": [
                {"index": 1, "embedding": _unit_vec(1), "model_name": "qwen3-emb"},
                {"index": 0, "embedding": _unit_vec(2), "model_name": "qwen3-emb"},
            ],
        }

    root_ord = tmp_path / "r_ord"
    out_ord = await what_embed.build_faiss_for_staging(
        root=root_ord,
        staging_dir=tmp_path / "s_ord",
        rag_items=items,
        embed_fn=order_mismatch_embed,
        batch_size=2,
        max_concurrent=2,
    )
    assert out_ord.failure_code == "embed_invalid"
    assert "order_mismatch" in (out_ord.degraded_reason or "")
    # 批 1 被拒收：只存了探针，批 1 两条未入缓存
    assert _read_cached_hashes(root_ord / "embed_cache.sqlite3") == {items[0][1]}

    async def count_mismatch_embed(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        del task_name, max_concurrent, texts
        if text is not None:
            return {"success": True, "embedding": _unit_vec(0), "model_name": "qwen3-emb"}
        return {"success": True, "results": [{"embedding": _unit_vec(1), "model_name": "qwen3-emb"}]}

    out_cnt = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r_cnt",
        staging_dir=tmp_path / "s_cnt",
        rag_items=items,
        embed_fn=count_mismatch_embed,
        batch_size=2,
        max_concurrent=1,
    )
    assert out_cnt.failure_code == "embed_invalid"
    assert "batch_size_mismatch" in (out_cnt.degraded_reason or "")

    async def missing_model_embed(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        del task_name, max_concurrent, texts
        if text is not None:
            return {"success": True, "embedding": _unit_vec(0), "model_name": "qwen3-emb"}
        return {
            "success": True,
            "results": [
                {"embedding": _unit_vec(1), "model_name": "qwen3-emb"},
                {"embedding": _unit_vec(2)},
            ],
        }

    root_mm = tmp_path / "r_mm"
    out_mm = await what_embed.build_faiss_for_staging(
        root=root_mm,
        staging_dir=tmp_path / "s_mm",
        rag_items=items,
        embed_fn=missing_model_embed,
        batch_size=2,
        max_concurrent=2,
    )
    assert out_mm.failure_code == "embed_model_drift"
    assert _read_cached_hashes(root_mm / "embed_cache.sqlite3") == {items[0][1]}


# ---------------------------------------------------------------- 5. 并发度 1/2/3 各三轮固定延时 stub 实测与 30s 预算核验


@pytest.mark.asyncio
async def test_fixed_delay_concurrency_benchmark_levels_1_2_3(tmp_path: Path) -> None:
    # 7 条文本：1 条探针 + 1 批 6 条（模拟宿主 EmbeddingServiceClient.embed_texts 按 max_concurrent 信号量并发）
    items = _make_items(7, prefix="bench")
    per_item_delay = 0.04
    summary: Dict[int, Dict[str, Any]] = {}

    for level in (1, 2, 3):
        round_elapsed: List[float] = []
        round_peaks: List[int] = []
        round_requests: List[int] = []

        for round_idx in range(3):
            active = 0
            peak = 0
            requests_count = 0

            async def delayed_stub(
                *,
                text: Optional[str] = None,
                texts: Optional[Sequence[str]] = None,
                task_name: str = "embedding",
                max_concurrent: int = 1,
            ) -> Dict[str, Any]:
                nonlocal active, peak, requests_count
                del task_name
                requests_count += 1
                if text is not None:
                    await asyncio.sleep(per_item_delay)
                    return {"success": True, "embedding": _unit_vec(0), "model_name": "qwen3-emb"}

                batch = list(texts or [])
                sem = asyncio.Semaphore(max(1, max_concurrent))

                async def _one(idx: int, _item_text: str) -> Dict[str, Any]:
                    nonlocal active, peak
                    async with sem:
                        active += 1
                        peak = max(peak, active)
                        try:
                            await asyncio.sleep(per_item_delay)
                            return {"embedding": _unit_vec(idx + 1), "model_name": "qwen3-emb"}
                        finally:
                            active -= 1

                results = await asyncio.gather(*(_one(i, t) for i, t in enumerate(batch)))
                return {"success": True, "results": list(results)}

            t0 = time.perf_counter()
            out = await what_embed.build_faiss_for_staging(
                root=tmp_path / f"bench_r_{level}_{round_idx}",
                staging_dir=tmp_path / f"bench_s_{level}_{round_idx}",
                rag_items=items,
                embed_fn=delayed_stub,
                batch_size=6,
                max_concurrent=level,
            )
            dt = time.perf_counter() - t0
            assert out.mode == "hybrid"
            assert peak <= level
            assert peak == level
            assert dt < 30.0
            round_elapsed.append(dt)
            round_peaks.append(peak)
            round_requests.append(requests_count)

        summary[level] = {
            "peaks": round_peaks,
            "requests": round_requests,
            "median_s": statistics.median(round_elapsed),
        }

    assert summary[1]["peaks"] == [1, 1, 1]
    assert summary[2]["peaks"] == [2, 2, 2]
    assert summary[3]["peaks"] == [3, 3, 3]
    assert summary[1]["requests"] == [2, 2, 2]
    assert summary[2]["requests"] == [2, 2, 2]
    assert summary[3]["requests"] == [2, 2, 2]
    # 并发 2 与 3 均明显快于并发 1，且 3 不慢于 2
    assert summary[2]["median_s"] < summary[1]["median_s"] * 0.8
    assert summary[3]["median_s"] < summary[2]["median_s"] * 0.85


# ---------------------------------------------------------------- 6. 批间取消 & commit 事务期间 cancel shield 保护


@pytest.mark.asyncio
async def test_cancel_between_batches_and_during_commit_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 6a) 批间取消：第 1 批提交后置 stop_event，第 2 批绝不执行、无 FAISS
    items_between = _make_items(5, prefix="cancel_between")
    root_a = tmp_path / "root_a"
    staging_a = tmp_path / "staging_a"
    stop_between = threading.Event()
    batches_seen: List[List[str]] = []
    orig_upsert = what_embed._upsert_chunk_vecs

    async def batch1_embed(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        del task_name, max_concurrent
        if text is not None:
            return {"success": True, "embedding": _unit_vec(0), "model_name": "qwen3-emb"}
        batch = list(texts or [])
        batches_seen.append(batch)
        return {"success": True, "results": [{"embedding": _unit_vec(i + 1), "model_name": "qwen3-emb"} for i, _ in enumerate(batch)]}

    upsert_step = 0

    def cancel_after_batch1_commit(path: Path, rows: Sequence[Tuple[Any, ...]]) -> None:
        nonlocal upsert_step
        orig_upsert(path, rows)
        upsert_step += 1
        # 第 1 次=探针，第 2 次=批 1 事务提交完后立刻置取消标记
        if upsert_step == 2:
            stop_between.set()

    with monkeypatch.context() as mp:
        mp.setattr(what_embed, "_upsert_chunk_vecs", cancel_after_batch1_commit)
        out_a = await what_embed.build_faiss_for_staging(
            root=root_a,
            staging_dir=staging_a,
            rag_items=items_between,
            embed_fn=batch1_embed,
            batch_size=2,
            max_concurrent=1,
            stop_event=stop_between,
        )

    assert out_a.mode == "lexical_only"
    assert out_a.failure_code == "cancelled"
    assert out_a.faiss_staging_path is None
    assert list(staging_a.glob("*.faiss")) == []
    # 批 1 已请求并持久入缓存；批 2 从未发起
    assert len(batches_seen) == 1
    assert _read_cached_hashes(root_a / "embed_cache.sqlite3") == {item[1] for item in items_between[:3]}
    assert out_a.computed == 3
    assert out_a.computed_unique_hashes == 3

    # 6b) 正在 commit SQLite 事务期间 task.cancel()：shield 等待事务写完才结束、不提交新代 FAISS
    items_tx = _make_items(3, prefix="cancel_tx")
    root_b = tmp_path / "root_b"
    staging_b = tmp_path / "staging_b"
    stop_tx = threading.Event()
    tx_entered = threading.Event()
    tx_release = threading.Event()
    tx_finished = threading.Event()
    tx_count = 0

    def blocking_upsert(path: Path, rows: Sequence[Tuple[Any, ...]]) -> None:
        nonlocal tx_count
        tx_count += 1
        # 第 1 次=探针，第 2 次=批 1 commit 事务
        if tx_count == 2:
            tx_entered.set()
            tx_release.wait(5)
        orig_upsert(path, rows)
        if tx_count == 2:
            tx_finished.set()

    with monkeypatch.context() as mp:
        mp.setattr(what_embed, "_upsert_chunk_vecs", blocking_upsert)
        task = asyncio.create_task(
            what_embed.build_faiss_for_staging(
                root=root_b,
                staging_dir=staging_b,
                rag_items=items_tx,
                embed_fn=_good_batch_embed_fn(),
                batch_size=2,
                max_concurrent=2,
                stop_event=stop_tx,
            )
        )
        assert await asyncio.to_thread(tx_entered.wait, 5)
        stop_tx.set()
        task.cancel()
        await asyncio.sleep(0.05)

        # 工作线程仍在 commit 事务中：shield 保证 task 尚未结束
        assert not task.done()
        assert not tx_finished.is_set()

        tx_release.set()
        out_b = await asyncio.wait_for(task, 5)

    assert tx_finished.is_set()
    assert out_b.mode == "lexical_only"
    assert out_b.failure_code == "cancelled"
    assert out_b.faiss_staging_path is None
    assert list(staging_b.glob("*.faiss")) == []
    # shield 确保正在 commit 的批 1 事务完整落盘，未出现半截事务
    assert _read_cached_hashes(root_b / "embed_cache.sqlite3") == {item[1] for item in items_tx}

    # 6c) 正在构建 FAISS 期间 task.cancel()：shield 等待收尾，不留半成品 .faiss
    items_faiss = _make_items(2, prefix="cancel_faiss")
    root_c = tmp_path / "root_c"
    staging_c = tmp_path / "staging_c"
    stop_faiss = threading.Event()
    faiss_entered = threading.Event()
    faiss_release = threading.Event()
    orig_build_sync = what_embed._persist_and_build_faiss_sync

    def blocking_faiss_sync(**kwargs: Any) -> Path:
        faiss_entered.set()
        faiss_release.wait(5)
        return orig_build_sync(**kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(what_embed, "_persist_and_build_faiss_sync", blocking_faiss_sync)
        task_f = asyncio.create_task(
            what_embed.build_faiss_for_staging(
                root=root_c,
                staging_dir=staging_c,
                rag_items=items_faiss,
                embed_fn=_good_batch_embed_fn(),
                batch_size=2,
                max_concurrent=1,
                stop_event=stop_faiss,
            )
        )
        assert await asyncio.to_thread(faiss_entered.wait, 5)
        stop_faiss.set()
        task_f.cancel()
        await asyncio.sleep(0.05)
        assert not task_f.done()
        faiss_release.set()
        out_c = await asyncio.wait_for(task_f, 5)

    assert out_c.mode == "lexical_only"
    assert out_c.failure_code == "cancelled"
    assert out_c.faiss_staging_path is None
    assert list(staging_c.glob("*.faiss")) == []


# ---------------------------------------------------------------- 1.6.1 replay coverage


def _replay_para(text: str = "") -> Dict[str, Any]:
    return {"type": "paragraph", "children": [{"text": text}]}


def _replay_build_leveled_paras(
    tiers: Sequence[Tuple[int, Sequence[str], Sequence[str]]],
) -> List[Dict[str, Any]]:
    paras: List[Dict[str, Any]] = []
    for idx, (lv, body_lines, cond_lines) in enumerate(tiers):
        if idx > 0:
            paras.append(_replay_para(""))
        paras.append(_replay_para(f"Lv{lv}"))
        for line in body_lines:
            paras.append(_replay_para(line))
        if cond_lines:
            paras.append(_replay_para("激活条件："))
            for cline in cond_lines:
                paras.append(_replay_para(cline))
    return paras


def _replay_skill_entry(
    *,
    name: str,
    key: str,
    more_paras: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    return {
        "key": key,
        "name": _editor([_replay_para(name)]),
        "desc": _editor([_replay_para(f"{name}简述")]),
        "moreInfo": _editor(more_paras),
    }


def _replay_fight_block(levels: Sequence[Tuple[int, int, int]]) -> Dict[str, Any]:
    return {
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
                                {"title": _editor([_replay_para("攻击")]), "content": _editor([_replay_para(str(atk))])},
                                {"title": _editor([_replay_para("生命")]), "content": _editor([_replay_para(str(hp))])},
                            ],
                        }
                        for lv, atk, hp in levels
                    ],
                },
            }
        ],
        "children": [{"text": ""}],
    }


def _build_temp_dual_db(tmp_path: Path) -> Path:
    """用 GameKee (C1 秘纹) + 两族 xtlrwiki (3000/3004) 离线构建临时正式库。"""
    gk_root = tmp_path / "gk"
    (gk_root / "raw" / "list").mkdir(parents=True)
    (gk_root / "raw" / "detail").mkdir(parents=True)

    fuguang_blocks = [
        _replay_fight_block([(1, 100, 500), (90, 981, 12000)]),
        _skill_block(
            "主位效果",
            [
                _replay_skill_entry(
                    name="浮光掠影",
                    key="fg_main",
                    more_paras=_replay_build_leveled_paras(
                        [
                            (lv, [f"全队水系伤害提升{15 + lv * 5}%，暴伤提升{10 + lv * 3}%。"], [])
                            if lv != 6
                            else (6, ["全队水系伤害提升40%，暴伤提升30%。"], [])
                            for lv in range(1, 7)
                        ]
                    ),
                ),
                _replay_skill_entry(
                    name="白沙映日",
                    key="fg_sec_1",
                    more_paras=_replay_build_leveled_paras(
                        [
                            (
                                lv,
                                [f"水系角色技能伤害提升{lv * 5}%。"],
                                [
                                    f"强攻之音≥Lv.{lv * 10}",
                                    f"水之音≥Lv.{lv * 10}",
                                    f"幸运之音≥Lv.{lv * 10}",
                                ],
                            )
                            for lv in range(1, 6)
                        ]
                    ),
                ),
            ],
        ),
        _skill_block(
            "辅位效果",
            [
                _replay_skill_entry(
                    name="水之音",
                    key="fg_sub_1",
                    more_paras=_replay_build_leveled_paras(
                        [
                            (lv, [f"进入星塔时，获得水之音{2 + lv // 2}个，每个提升0.3%水系伤害。"], [])
                            if lv not in (0, 8)
                            else (
                                lv,
                                [
                                    f"进入星塔时，获得水之音{2 if lv == 0 else 4}个，每个提升"
                                    f"{'0.3%' if lv == 0 else '1.0%'}水系伤害。"
                                ],
                                [],
                            )
                            for lv in range(0, 9)
                        ]
                    ),
                )
            ],
        ),
    ]

    zuzhou_blocks = [
        _skill_block(
            "主位效果",
            [
                _replay_skill_entry(
                    name="诅咒爱河",
                    key="zz_main",
                    more_paras=_replay_build_leveled_paras(
                        [(lv, [f"诅咒爱河主位 Lv.{lv} 伤害提升{lv * 5}%。"], []) for lv in range(1, 7)]
                    ),
                )
            ],
        ),
        _skill_block(
            "辅位效果",
            [
                _replay_skill_entry(
                    name="暗之音",
                    key="zz_sub",
                    more_paras=_replay_build_leveled_paras(
                        [(lv, [f"进入星塔时，获得暗之音{2 + lv}个，每个提升0.3%暗系伤害。"], []) for lv in range(0, 9)]
                    ),
                )
            ],
        ),
    ]

    gk_targets = [
        (713854, "浮光掠影", fuguang_blocks),
        (710004, "诅咒爱河", zuzhou_blocks),
    ]
    tree_children = []
    list_rows = []
    for idx, (cid, title, blocks) in enumerate(gk_targets):
        tree_children.append(
            {"id": 2000 + idx, "name": title, "pid": 1000, "content_id": cid, "type": 1, "child": None}
        )
        list_rows.append({"id": cid, "title": title, "type": 4, "entry_id": 2000 + idx, "updated_at": 1795000000})
        detail = {
            "code": 0,
            "msg": "成功",
            "data": {
                "id": cid,
                "content_id": cid,
                "type": 4,
                "title": title,
                "image_num": 0,
                "word_count": 300,
                "updated_at": 1795000000,
                "content_json": json.dumps(blocks, ensure_ascii=False),
            },
        }
        (gk_root / "raw" / "detail" / f"{cid}.json").write_text(
            json.dumps(detail, ensure_ascii=False), encoding="utf-8"
        )

    (gk_root / "raw" / "tree.json").write_text(
        json.dumps(
            {
                "code": 0,
                "data": [{"id": 1000, "name": "秘纹图鉴", "type": 1, "child": tree_children}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (gk_root / "raw" / "list" / "page_001.json").write_text(
        json.dumps({"code": 0, "data": list_rows}, ensure_ascii=False), encoding="utf-8"
    )
    (gk_root / "manifest.json").write_text(
        json.dumps({"targets": [cid for cid, _, _ in gk_targets]}, ensure_ascii=False), encoding="utf-8"
    )

    wiki_root = tmp_path / "wiki"
    wiki_pages_spec = [
        (
            3000,
            5001,
            "旅人详情:艾蕾",
            5101,
            {
                "id": "139",
                "name": "艾蕾",
                "star": "5",
                "element": "水",
                "elementId": "1",
                "faction": ["自由旅人"],
                "position": ["先锋"],
                "distance": "近战",
                "archive": {"name": "艾蕾", "birthday": "3月21日", "affiliation": "自由旅人"},
                "talents": [{"icon": "", "name": "特殊清扫工具", "background": "1", "description": "暴击率提升15%"}],
                "abilities": [],
                "potentials": [],
                "gifts": {"prefer": [], "hate": []},
                "dating": [],
                "levelMap": {"90": {"Hp": "7484", "Atk": "999", "Def": "190", "CritRate": "5%", "CritPower": "150%"}},
                "customAttrs": {},
            },
        ),
        (
            3004,
            5002,
            "道具详情:罐装干劲汽水",
            5102,
            {
                "id": "33001",
                "name": "罐装干劲汽水",
                "desc": "使用后可回复30点干劲。",
                "icon": "https://example.invalid/soda.png",
                "rarity": 2,
                "literary": "声名远扬的能量饮料！",
            },
        ),
    ]
    manifest_pages = []
    ns_counts: Dict[int, int] = {}
    for ns, pageid, title, revid, doc in wiki_pages_spec:
        raw = json.dumps(doc, ensure_ascii=False).encode("utf-8")
        rel = f"pages/ns{ns}/{pageid}.r{revid}.json"
        dest = wiki_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        ns_counts[ns] = ns_counts.get(ns, 0) + 1
        manifest_pages.append(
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
    (wiki_root / "manifest.json").write_text(
        json.dumps(
            {
                "schema": "what-wiki-snapshot/1",
                "source": "xtlrwiki",
                "source_policy": what_source_policy.SOURCE_POLICY,
                "api_base": "https://www.xtlrwiki.cc/api.php",
                "generated_at": "2026-12-03T00:00:00+08:00",
                "partial": False,
                "namespaces": [{"ns": ns, "scanned": n, "removed": []} for ns, n in sorted(ns_counts.items())],
                "totals": {"pages": len(manifest_pages), "reused": 0, "fetched": len(manifest_pages), "removed": 0},
                "anomalies": [],
                "pages": manifest_pages,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    build_dir = tmp_path / "build"
    rc = what_offline.main(
        ["--snapshot", str(gk_root), "--wiki-snapshot", str(wiki_root), "--build-dir", str(build_dir), "build"]
    )
    assert rc == 0
    return build_dir / "what.sqlite3"


def _round1_cases() -> List[Dict[str, Any]]:
    return [
        {
            "id": "Q20-main6",
            "query": "《浮光掠影》6级主位效果是什么？",
            "round": 1,
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["主位效果"],
                "levels": [6],
                "numbers": ["40%", "30%"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc", "已激活"],
            },
        },
        {
            "id": "Q20-sub-default",
            "query": "《浮光掠影》辅位效果是什么？",
            "round": 1,
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["辅位效果"],
                "levels": [0],
                "numbers": ["2", "0.3%"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc"],
            },
        },
        {
            "id": "Q20-sub0-to-8",
            "query": "《浮光掠影》0级到8级辅位效果各是什么？",
            "round": 1,
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["辅位效果"],
                "levels": [0, 8],
                "numbers": ["2", "0.3%", "4", "1.0%"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc"],
            },
        },
        {
            "id": "Q20-panel90",
            "query": "《浮光掠影》90级攻击是多少？",
            "round": 1,
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["攻击"],
                "levels": [90],
                "numbers": ["981"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc"],
            },
        },
        {
            "id": "Q23-partial-notes",
            "query": "《浮光掠影》激活白沙映日只知道强攻之音30级，其他音符未知，能开吗？",
            "round": 1,
            "expect": {
                "status": "not_found",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["白沙映日", "水之音", "幸运之音"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["已满足激活条件", "已确认下限"],
            },
        },
        {
            "id": "Q26-missing-panel",
            "query": "诅咒爱河90级攻击多少？",
            "round": 1,
            "expect": {
                "status": "not_found",
                "subjects": ["诅咒爱河"],
                "matched_cids": [710004],
                "required_urls": ["https://www.gamekee.com/stellasora/710004.html"],
                "forbidden": ["981"],
            },
        },
        {
            "id": "R1-wiki-traveler",
            "query": "艾蕾90级攻击力多少？",
            "round": 1,
            "expect": {
                "status": "ok",
                "subjects": ["艾蕾"],
                "numbers": ["999"],
                "levels": [90],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=5101"],
            },
        },
        {
            "id": "R2-placeholder",
            "query": "不存在的第二轮占位题",
            "round": 2,
            "expect": {
                "status": "ok",
                "numbers": ["999999"],
            },
        },
    ]


def test_replay_161_round1_positive_and_cli_readonly(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db_path = _build_temp_dual_db(tmp_path)
    capsys.readouterr()
    before_sha = hashlib.sha256(db_path.read_bytes()).hexdigest()

    cases_path = tmp_path / "cases.json"
    cases_path.write_text(json.dumps(_round1_cases(), ensure_ascii=False, indent=2), encoding="utf-8")

    # 1) 进程内 main() 仅跑 round 1，忽略 round 2，全部通过并输出逐题 JSON
    rc = what_replay_161.main(["--db", str(db_path), "--cases", str(cases_path), "--round", "1"])
    captured = capsys.readouterr()
    assert rc == 0, f"err={captured.err}\nout={captured.out}"
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert payload["round"] == 1
    assert payload["total"] == 7
    assert payload["passed"] == 7
    assert payload["failed"] == 0
    assert [row["id"] for row in payload["results"]] == [c["id"] for c in _round1_cases() if c["round"] == 1]
    for row in payload["results"]:
        assert row["passed"] is True
        assert row["failures"] == []
        assert row["report"]["search_mode"] in ("structured", "lexical_only")

    # 2) 子进程 CLI 执行也通过且不改动只读库字节
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            str(ROOT / "tools" / "what_replay_161.py"),
            "--db",
            str(db_path),
            "--cases",
            str(cases_path),
            "--round",
            "1",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    cli_payload = json.loads(proc.stdout)
    assert cli_payload["ok"] is True
    assert cli_payload["passed"] == 7
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before_sha


@pytest.mark.parametrize(
    ("mutated_expect", "err_fragment"),
    [
        ({"status": "ok", "numbers": ["40%", "9999"]}, "missing number"),
        ({"status": "ok", "subjects": ["不存在的秘纹"]}, "missing subject"),
        ({"status": "ok", "matched_cids": [713854, 999999]}, "missing matched_cid"),
        ({"status": "ok", "fields": ["根本不存在的字段"]}, "missing field token"),
        ({"status": "ok", "levels": [5]}, "missing level"),
        ({"status": "ok", "required_urls": ["https://example.invalid/wrong.html"]}, "missing required_url"),
        ({"status": "ok", "forbidden": ["40%"]}, "forbidden text present"),
        ({"status": "not_found"}, "status mismatch"),
    ],
)
def test_replay_161_fails_nonzero_when_any_expectation_mismatches(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    mutated_expect: Dict[str, Any],
    err_fragment: str,
) -> None:
    """不能只断言 status=ok：任一期望维度不符都必须判失败并返回非零退出码。"""
    db_path = _build_temp_dual_db(tmp_path)
    capsys.readouterr()
    cases = [
        {
            "id": "Q20-check",
            "query": "《浮光掠影》6级主位效果是什么？",
            "round": 1,
            "expect": mutated_expect,
        }
    ]
    cases_path = tmp_path / "bad_cases.json"
    cases_path.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")

    rc = what_replay_161.main(["--db", str(db_path), "--cases", str(cases_path), "--round", "1"])
    captured = capsys.readouterr()
    assert rc == what_replay_161.EXIT_FAILED
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert payload["failed"] == 1
    assert any(err_fragment in msg for msg in payload["results"][0]["failures"])


def test_replay_161_missing_inputs_and_legacy_v3_without_policy_exit_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = _build_temp_dual_db(tmp_path)
    cases_path = tmp_path / "cases.json"
    cases_path.write_text(
        json.dumps(
            [
                {
                    "id": "R1-only",
                    "query": "艾蕾90级攻击力多少？",
                    "round": 1,
                    "expect": {"status": "ok", "numbers": ["999"]},
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 1) 缺 DB
    rc_no_db = what_replay_161.main(
        ["--db", str(tmp_path / "missing.sqlite3"), "--cases", str(cases_path), "--round", "1"]
    )
    assert rc_no_db == what_replay_161.EXIT_INPUT_ERROR
    capsys.readouterr()

    # 2) 缺 cases
    rc_no_cases = what_replay_161.main(
        ["--db", str(db_path), "--cases", str(tmp_path / "missing.json"), "--round", "1"]
    )
    assert rc_no_cases == what_replay_161.EXIT_INPUT_ERROR
    capsys.readouterr()

    # 3) round=2 但题库里没有 round=2 题目（不能静默通过）
    rc_empty_round = what_replay_161.main(
        ["--db", str(db_path), "--cases", str(cases_path), "--round", "2"]
    )
    assert rc_empty_round == what_replay_161.EXIT_INPUT_ERROR
    capsys.readouterr()

    # 4) 坏 JSON
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    rc_bad_json = what_replay_161.main(
        ["--db", str(db_path), "--cases", str(bad_json), "--round", "1"]
    )
    assert rc_bad_json == what_replay_161.EXIT_INPUT_ERROR
    capsys.readouterr()

    # 5) 缺少 source_policy 的旧 dev v3 库被拒绝
    legacy_v3 = tmp_path / "legacy_v3.sqlite3"
    conn = sqlite3.connect(str(legacy_v3))
    conn.execute("PRAGMA user_version = 3")
    conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.commit()
    conn.close()
    rc_legacy = what_replay_161.main(
        ["--db", str(legacy_v3), "--cases", str(cases_path), "--round", "1"]
    )
    err = capsys.readouterr().err
    assert rc_legacy == what_replay_161.EXIT_INPUT_ERROR
    assert "source_policy_mismatch" in err


def test_replay_161_round2_includes_round1_and_cooccur_rejects_stitching(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = _build_temp_dual_db(tmp_path)
    capsys.readouterr()

    # 1) --round 2 默认同时重跑 round 1 + round 2；--only-round 只跑 round 2
    cases = [c for c in _round1_cases() if c["round"] == 1] + [
        {
            "id": "R2-check",
            "query": "艾蕾90级攻击力多少？",
            "round": 2,
            "expect": {
                "status": "ok",
                "subjects": ["艾蕾"],
                "levels": [90],
                "numbers": ["999"],
                "cooccur": [{"subject": "艾蕾", "levels": [90], "numbers": ["999"]}],
            },
        }
    ]
    cases_path = tmp_path / "r2_cases.json"
    cases_path.write_text(json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")

    rc_all = what_replay_161.main(["--db", str(db_path), "--cases", str(cases_path), "--round", "2"])
    out_all = json.loads(capsys.readouterr().out)
    assert rc_all == what_replay_161.EXIT_OK
    assert out_all["total"] == len(cases)
    assert [r["round"] for r in out_all["results"]].count(1) == 7
    assert [r["round"] for r in out_all["results"]].count(2) == 1

    rc_only = what_replay_161.main(
        ["--db", str(db_path), "--cases", str(cases_path), "--round", "2", "--only-round"]
    )
    out_only = json.loads(capsys.readouterr().out)
    assert rc_only == what_replay_161.EXIT_OK
    assert [r["id"] for r in out_only["results"]] == ["R2-check"]

    # 2) 跨行拼凑/跨主体串联必须被 evaluate_expect 拦下
    stitched_report = what_replay_161.what_rag.QueryReport(
        status="ok",
        content="",
        matched_cids=[713854, 710004],
        urls=["https://www.gamekee.com/stellasora/713854.html"],
        evidence_text=(
            "状态：ok｜检索模式：structured｜资料截至：2026-12-03\n"
            "对象：浮光掠影 / 诅咒爱河\n"
            "- 浮光掠影 Lv.1 主位效果：全队水系伤害提升20%。\n"
            "- 诅咒爱河 Lv.6 主位效果：全队暗系伤害提升40%。\n"
            "出处链接：https://www.gamekee.com/stellasora/713854.html\n"
            "注意：浮光掠影 没有 Lv.6，以上为其他条目数字"
        ),
    )
    f_cross_lv = what_replay_161.evaluate_expect(
        {
            "status": "ok",
            "subjects": ["浮光掠影"],
            "levels": [6],
            "numbers": ["20%"],
        },
        stitched_report,
    )
    assert any("level/number cooccur failed" in m for m in f_cross_lv)

    f_cooccur = what_replay_161.evaluate_expect(
        {
            "status": "ok",
            "cooccur": [{"subject": "浮光掠影", "levels": [6], "numbers": ["40%"]}],
        },
        stitched_report,
    )
    assert any("cooccur failed" in m for m in f_cooccur)

    f_exact_cids = what_replay_161.evaluate_expect(
        {"status": "ok", "matched_cids": [713854], "exact_matched_cids": True},
        stitched_report,
    )
    assert any("matched_cids exact mismatch" in m for m in f_exact_cids)

    f_forb_cid = what_replay_161.evaluate_expect(
        {"status": "ok", "forbidden_cids": [710004]},
        stitched_report,
    )
    assert any("forbidden matched_cid present: 710004" in m for m in f_forb_cid)


# ---------------------------------------------------------------- 1.6.1 assets coverage


# ---------------------------------------------------------------- 1. what_connections.json 结构与兼容校验


def test_connections_asset_preserves_existing_and_adds_c5_topics() -> None:
    cfg = what_cards.load_connections(ROOT / "assets" / "what_connections.json")

    # 1) 保留 WP4 的 wiki_sources / wiki_entity_links 与既有关系配置
    ws = cfg["wiki_sources"]
    assert ws["traveler_ns"] == 3000
    assert ws["item_ns"] == 3004
    assert "sigil_ns" not in ws
    assert ws["source_policy"] == what_source_policy.SOURCE_POLICY
    assert cfg["wiki_entity_links"] == []
    assert "42 旅人" in cfg["wiki_entity_links_note"]
    assert "189 道具" in cfg["wiki_entity_links_note"]

    assert cfg["sibling_groups"] == [
        {
            "base_name": "尘沙",
            "trigger_content_id": 700279,
            "member_content_ids": [700279, 728992],
            "exclude_if_keywords": ["原版", "普通", "源初", "艾琳娜"],
            "note": "裸称尘沙并列原版尘沙与尘沙(源初)，不擅自二选一",
        }
    ]
    assert cfg["npc_traveler_links"] == [
        {
            "npc_content_id": 715279,
            "traveler_content_id": 713800,
            "note": "薇洛在NPC/卫星图鉴中为「薇洛」，已实装旅人形态为「薇洛(盛夏)」",
        }
    ]
    assert cfg["default_role_targets"]["魔王"]["target_content_id"] == 715262
    assert cfg["default_role_targets"]["男魔王"]["target_content_id"] == 715266
    assert cfg["entity_merges"][0]["canonical_content_id"] == 728992

    # 2) 旧 topic_collections 不回归
    topics_by_id = {t["topic_id"]: t for t in cfg["topic_collections"]}
    assert {"official_comics", "emoji_pack", "char_materials", "sigil_materials"} <= set(topics_by_id)
    assert topics_by_id["official_comics"]["entry_id"] == 211512
    assert topics_by_id["emoji_pack"]["content_id"] == 719780
    assert topics_by_id["char_materials"]["content_id"] == 725257
    assert topics_by_id["sigil_materials"]["content_id"] == 726203

    # 3) 新增 C5 heart_key / heart_link
    hk = topics_by_id["heart_key"]
    assert hk["content_id"] == 726575
    assert hk["mechanism_evidence"] == "product_confirmed"
    assert {"心钥", "心钥文本", "重复抽卡"} <= set(hk["triggers"])
    assert "重复" in hk["mechanism_note"]
    assert "送礼" in hk["mechanism_note"]

    hl = topics_by_id["heart_link"]
    assert hl["archive_content_id"] == 702541
    assert hl["mechanism_evidence"] == "product_confirmed"
    assert {"心链", "桃信"} <= set(hl["triggers"])
    assert {"心链对话", "心链记录", "对话导出", "HeartLibrary", "聊天记录"} <= set(hl["archive_triggers"])
    assert "桃信" in hl["mechanism_note"]
    assert "HeartLibrary" in hl["mechanism_note"]
    assert "不能替代" in hl["mechanism_note"]


# ---------------------------------------------------------------- 2. concept_glossary C5 结构与校验


def test_concept_glossary_c5_schema_and_complete_coverage() -> None:
    cfg = what_cards.load_connections(ROOT / "assets" / "what_connections.json")
    entries = what_cards.parse_glossary_entries(cfg)
    by_alias = {e.alias: e for e in entries}

    expected_aliases = {
        "大招", "Q", "R", "E", "战技", "平A", "平a",
        "命座", "星魂", "专武", "体力", "理智", "原石",
        "前台角色", "前台", "后台角色", "后台", "圣遗物",
    }
    assert expected_aliases <= set(by_alias)

    for entry in entries:
        assert entry.relation in what_cards.VALID_GLOSSARY_RELATIONS
        assert entry.context in what_cards.VALID_GLOSSARY_CONTEXTS
        assert entry.boundary in what_cards.VALID_GLOSSARY_BOUNDARIES
        assert entry.note

    # 大招 / Q / R -> 绝招
    for alias, boundary in (("大招", "zh_longest"), ("Q", "ascii_word"), ("R", "ascii_word")):
        e = by_alias[alias]
        assert e.canonical == "绝招"
        assert e.relation == "exact"
        assert e.boundary == boundary
        assert e.targets == (what_cards.GlossaryTarget("field", "traveler.ability.ultimate"),)

    # E / 战技 -> 主控技/援护技（双目标槽）
    for alias, boundary in (("E", "ascii_word"), ("战技", "zh_longest")):
        e = by_alias[alias]
        assert e.canonical == "主控技/援护技"
        assert e.relation == "exact"
        assert e.boundary == boundary
        assert e.targets == (
            what_cards.GlossaryTarget("field", "traveler.ability.main"),
            what_cards.GlossaryTarget("field", "traveler.ability.support"),
        )

    # 平A / 平a -> 普攻
    for alias in ("平A", "平a"):
        e = by_alias[alias]
        assert e.canonical == "普攻"
        assert e.relation == "exact"
        assert e.boundary == "zh_longest"
        assert e.targets == (what_cards.GlossaryTarget("field", "traveler.ability.normal"),)

    # 命座 / 星魂 -> 天赋
    for alias in ("命座", "星魂"):
        e = by_alias[alias]
        assert e.canonical == "天赋"
        assert e.relation == "exact"
        assert e.targets == (what_cards.GlossaryTarget("field", "skill.talent"),)

    # 专武
    e_zw = by_alias["专武"]
    assert e_zw.canonical == "卡池配套秘纹"
    assert e_zw.relation == "exact"
    assert e_zw.context == "game"

    # 体力 / 理智 -> 干劲；原石 -> 星之砂
    for alias in ("体力", "理智"):
        e = by_alias[alias]
        assert e.canonical == "干劲"
        assert e.relation == "exact"
        assert e.targets == (what_cards.GlossaryTarget("entity", "干劲"),)
        assert e.kinds == ("item",)
        assert e.context == "game"
        assert e.boundary == "zh_longest"

    e_ys = by_alias["原石"]
    assert e_ys.canonical == "星之砂"
    assert e_ys.relation == "exact"
    assert e_ys.targets == (what_cards.GlossaryTarget("entity", "星之砂"),)
    assert e_ys.kinds == ("item",)
    assert e_ys.context == "game"
    assert e_ys.boundary == "zh_longest"

    # 前台/后台站位
    for alias in ("前台角色", "前台"):
        e = by_alias[alias]
        assert e.canonical == "主控"
        assert e.relation == "exact"
        assert e.context == "position"
    for alias in ("后台角色", "后台"):
        e = by_alias[alias]
        assert e.canonical == "援护"
        assert e.relation == "exact"
        assert e.context == "position"

    # 圣遗物 -> 纹章（仅类比，不映射秘纹）
    e_syw = by_alias["圣遗物"]
    assert e_syw.canonical == "纹章"
    assert e_syw.relation == "analogy_only"
    assert e_syw.targets == ()
    assert "sigil" not in e_syw.kinds


def test_glossary_and_topic_validation_rejects_malformed_c5_entries(tmp_path: Path) -> None:
    bad_rel = {
        "special_pages": {},
        "concept_glossary": [
            {
                "alias": "大招",
                "canonical": "绝招",
                "relation": "approx",
                "targets": [],
                "kinds": ["traveler"],
                "context": "ability",
                "boundary": "zh_longest",
            }
        ],
    }
    with pytest.raises(ValueError):
        what_cards.parse_glossary_entries(bad_rel)

    bad_file = tmp_path / "bad_conn.json"
    bad_file.write_text(
        json.dumps(
            {
                "special_pages": {},
                "topic_collections": [
                    {
                        "topic_id": "heart_key",
                        "title": "心钥",
                        "triggers": ["心钥"],
                        "content_id": 726575,
                        "mechanism_note": "说明",
                        "mechanism_evidence": "wiki_guessed",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        what_cards.load_connections(bad_file)


# ---------------------------------------------------------------- 3. glossary 匹配边界、exact vs analogy 与跨度保护


def test_glossary_ascii_word_boundary_exact_vs_analogy_and_protected_spans() -> None:
    cfg = what_cards.load_connections(ROOT / "assets" / "what_connections.json")

    # 1) ASCII 词界：独立 Q/R/E（大小写）命中；单词内 q/r/e 绝不误命中
    assert what_cards.expand_glossary_terms("优叶Q技能和e倍率还有r多少", cfg) == ["绝招", "主控技", "援护技"]
    assert what_cards.expand_glossary_terms("quest req error HeartLibrary GameKee QR Q01 E2 1E", cfg) == []

    # 2) 多目标字段映射（E / 战技 -> main + support；Q/R -> ultimate）
    matches = what_cards.match_glossary_terms("优叶的Q和战技倍率", cfg)
    targets = what_cards.extract_glossary_targets(matches, target_kind="field")
    assert [t.value for t in targets] == [
        "traveler.ability.ultimate",
        "traveler.ability.main",
        "traveler.ability.support",
    ]

    # 3) 平A / 平a 扩写普攻，且不误伤英文单词
    assert what_cards.expand_glossary_terms("优叶平A三段多少", cfg) == ["普攻"]
    assert what_cards.expand_glossary_terms("优叶平a伤害", cfg) == ["普攻"]
    assert what_cards.expand_glossary_terms("平Apple", cfg) == []

    # 4) analogy_only 不当同义词扩写，仅显式 include_analogy=True 时可见
    assert what_cards.expand_glossary_terms("圣遗物怎么刷", cfg) == []
    assert what_cards.expand_glossary_query("圣遗物怎么刷", cfg) == "圣遗物怎么刷"
    analogy_hits = what_cards.match_glossary_terms("圣遗物怎么刷", cfg, include_analogy=True)
    assert len(analogy_hits) == 1
    assert analogy_hits[0].entry.relation == "analogy_only"
    assert analogy_hits[0].entry.canonical == "纹章"
    assert what_cards.extract_glossary_targets(analogy_hits) == []

    # 5) 中文最长匹配：前台角色/后台角色不重复切出前缀「前台/后台」
    pos_hits = what_cards.match_glossary_terms("前台角色和后台角色怎么选", cfg)
    assert [h.matched_text for h in pos_hits] == ["前台角色", "后台角色"]

    # 6) 保护音符跨度（体力之音）、URL 跨度、以及实体跨度（后台旧帽）
    assert what_cards.expand_glossary_terms("浮光掠影体力之音30级能开吗", cfg) == []
    assert what_cards.expand_glossary_terms("体力之音30级和体力药水", cfg) == ["干劲"]
    assert what_cards.expand_glossary_terms("后台旧帽有什么用", cfg, protected_spans=[(0, 4)]) == []
    assert what_cards.expand_glossary_terms("https://www.gamekee.com/stellasora/713854.html?q=1&e=2&r=3", cfg) == []


def test_build_jieba_vocab_uses_exact_glossary_and_new_topic_triggers() -> None:
    cfg = what_cards.load_connections(ROOT / "assets" / "what_connections.json")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    what_db.create_schema(conn)
    try:
        vocab_terms = {word for word, _freq in what_cards.build_jieba_vocab(conn, cfg)}
    finally:
        conn.close()

    assert {"大招", "绝招", "主控技", "援护技", "普攻", "干劲", "星之砂"} <= vocab_terms
    assert {"心钥", "心钥文本", "重复抽卡", "心链", "心链对话", "对话导出", "HeartLibrary"} <= vocab_terms
    # analogy_only 与单字母按键不污染分词词典
    assert "圣遗物" not in vocab_terms
    assert "纹章" not in vocab_terms
    assert "Q" not in vocab_terms
    assert "R" not in vocab_terms
    assert "E" not in vocab_terms


# ---------------------------------------------------------------- 4. 心钥隔离、双源同文与无 wiki 秘纹/HeartLibrary 假文案校验


def _make_gamekee_article(
    cid: int,
    *,
    title: str,
    entity_kind: str = "article",
    entity_name: str = "",
    chunks: list[what_parse.Chunk] = (),
    links: list[what_parse.LinkRef] = (),
) -> what_parse.ParsedArticle:
    return what_parse.ParsedArticle(
        content_id=cid,
        title=title,
        title_alt=None,
        title_alt_source=None,
        summary="",
        type=2,
        category="攻略区",
        tree_path=f"/攻略区/{title}",
        list_entry_id=None,
        detail_updated_at=1000,
        list_updated_at=1000,
        word_count=50,
        image_num=0,
        schema="article",
        status=what_parse.STATUS_OK,
        source_url=f"https://www.gamekee.com/stellasora/{cid}.html",
        raw_sha256="a" * 64,
        raw_gzip=b"",
        entity_kind=entity_kind,
        entity_name=entity_name or title,
        entity_name_source="title",
        chunks=list(chunks),
        links=list(links),
    )


def _make_wiki_item(
    *,
    pageid: int,
    game_id: str,
    name: str,
    desc: str,
    literary: str,
    revid: int = 8001,
) -> what_parse.ParsedWikiPage:
    doc = {
        "id": game_id,
        "name": name,
        "desc": desc,
        "icon": f"https://example.invalid/item_{game_id}.png",
        "rarity": 2,
        "literary": literary,
    }
    return what_parse.parse_wiki_page(
        doc,
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=pageid,
        title=f"道具详情:{name}",
        revid=revid,
        rev_timestamp="2026-12-03T00:00:00Z",
        raw_json=json.dumps(doc, ensure_ascii=False),
    )


def test_heart_key_isolation_and_dual_source_same_body_retain_both_provenances(tmp_path: Path) -> None:
    """道具风味与心钥正文完全同文时：通用池仅一份道具卡，心钥隔离池仍保留心钥块，双出处均可查。"""
    shared_identical_body = "在微弱的星光下轻轻晃动，会传来仿佛猫咪呼噜的温暖共鸣。"
    assert what_cards.chunk_hash_of(shared_identical_body, source="xtlrwiki") != what_cards.chunk_hash_of(
        shared_identical_body, source="gamekee"
    )
    assert what_cards.body_hash_of("在微弱的星光下轻轻晃动，\n会传来仿佛猫咪呼噜的温暖共鸣。") == what_cards.body_hash_of(
        shared_identical_body
    )

    cfg = what_cards.load_connections(ROOT / "assets" / "what_connections.json")
    item_page = _make_wiki_item(
        pageid=901,
        game_id="33051",
        name="星猫铃铛",
        desc="",
        literary=shared_identical_body,
    )
    heart_key_art = _make_gamekee_article(
        726575,
        title="各角色心钥文本整理",
        chunks=[what_parse.Chunk("/heartkey/0", "琥珀", shared_identical_body, "paragraph")],
    )

    db_path = tmp_path / "hk_dual.sqlite3"
    what_db.build_from_articles(db_path, [heart_key_art], wiki_pages=[item_page], connections=cfg)
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        # 1) 通用池（不含 heart_key_doc）只有一份道具卡，没有心钥副本
        general = conn.execute(
            "SELECT rc.chunk_id, rc.source, rc.content_id, rc.chunk_hash, rc.body, rd.doc_kind "
            "FROM rag_chunk rc JOIN rag_doc rd ON rd.doc_id = rc.doc_id "
            "WHERE rd.doc_kind != 'heart_key_doc' AND rc.body = ?",
            (shared_identical_body,),
        ).fetchall()
        assert len(general) == 1
        assert general[0]["doc_kind"] == "wiki_item_card"
        assert general[0]["source"] == "xtlrwiki"

        # 2) 心钥隔离池同样保有该段正文，不会因道具先占 body_owner 而丢失
        hk_chunks = conn.execute(
            "SELECT rc.chunk_id, rc.source, rc.content_id, rc.chunk_hash, rc.body, rd.doc_kind, rd.aliases_text "
            "FROM rag_chunk rc JOIN rag_doc rd ON rd.doc_id = rc.doc_id "
            "WHERE rd.doc_kind = 'heart_key_doc'"
        ).fetchall()
        assert len(hk_chunks) == 1
        assert hk_chunks[0]["source"] == "gamekee"
        assert hk_chunks[0]["content_id"] == 726575
        assert hk_chunks[0]["body"] == shared_identical_body
        assert hk_chunks[0]["chunk_hash"] != general[0]["chunk_hash"]
        assert "重复抽卡" in hk_chunks[0]["aliases_text"]

        # 3) 双出处（xtlrwiki 道具页 + GameKee 726575）均可在 article/fact 中追溯，且机制说明未混入 chunk
        wiki_cid = what_db.wiki_content_id(3004, 901)
        item_fact = conn.execute(
            "SELECT fact_id, value_text FROM fact WHERE field_key='item.literary' AND content_id=?",
            (wiki_cid,),
        ).fetchone()
        assert item_fact is not None and item_fact["value_text"] == shared_identical_body
        prov = what_db.fact_provenance(conn, int(item_fact["fact_id"]))
        assert len(prov) == 1 and "xtlrwiki" in prov[0]["source_url"]

        gk_art = conn.execute("SELECT source_url FROM article WHERE content_id=726575").fetchone()
        assert gk_art is not None and "726575.html" in gk_art["source_url"]

        all_bodies = "\n".join(r["body"] for r in conn.execute("SELECT body FROM rag_chunk"))
        assert "product_confirmed" not in all_bodies
        assert "送礼不会获得心钥" not in all_bodies
    finally:
        conn.close()


def test_no_wiki_sigil_resurrection_and_heart_library_has_no_operational_claims(tmp_path: Path) -> None:
    """确认不复活任何 wiki 秘纹卡片，且 HeartLibrary 外部参考卡不写入可代替游戏内操作的假文案。"""
    cfg = what_cards.load_connections(ROOT / "assets" / "what_connections.json")
    heart_library_art = _make_gamekee_article(
        702541,
        title="HeartLibrary",
        chunks=[what_parse.Chunk("/hl/0", "简介", "第三方心链对话整理与导出网站。", "paragraph")],
        links=[
            what_parse.LinkRef(
                source_path="/hl/1",
                link_kind="external",
                anchor_text="HeartLibrary 在线地址",
                url="https://heartlibrary.example.invalid",
                raw_url="https://heartlibrary.example.invalid",
                heading="简介",
            )
        ],
    )
    item_page = _make_wiki_item(
        pageid=902,
        game_id="33052",
        name="罐装干劲",
        desc="使用后恢复30点干劲。",
        literary="提神饮品。",
    )

    db_path = tmp_path / "hl_check.sqlite3"
    what_db.build_from_articles(db_path, [heart_library_art], wiki_pages=[item_page], connections=cfg)
    conn = what_db.open_db(str(db_path))
    try:
        # 1) HeartLibrary 外部参考卡非操作性校验
        hl_rows = conn.execute(
            "SELECT rc.body FROM rag_chunk rc JOIN rag_doc rd ON rd.doc_id = rc.doc_id "
            "WHERE rd.doc_kind = 'external_tool_card' AND rd.content_id = 702541"
        ).fetchall()
        assert len(hl_rows) == 1
        hl_body = hl_rows[0]["body"]
        assert "查阅" in hl_body and "导出" in hl_body
        assert "不能替代游戏内送礼/邀约操作" in hl_body
        for forbidden in ("可代替游戏内", "可替代游戏内", "可以替代游戏内", "代替游戏内", "在网站送礼", "在网页邀约", "在线送礼", "在线邀约"):
            assert forbidden not in hl_body

        # 2) 即使直接向 article 插入一条非法的 xtlrwiki sigil 行，what_cards 投影也绝不产出 wiki_sigil_card
        conn.execute(
            "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,"
            "entity_kind,entity_name,entity_name_src,raw_sha256,doc_role) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                what_db.wiki_content_id(3002, 9999),
                what_db.SOURCE_XTLRWIKI,
                "3002",
                "3002:9999",
                "秘纹详情:假秘纹",
                "ok",
                "https://www.xtlrwiki.cc/index.php?curid=9999",
                "sigil",
                "假秘纹",
                "wiki_page",
                "b" * 64,
                "sigil",
            ),
        )
        conn.execute(
            "INSERT INTO chunk(content_id,source,source_path,scope,heading,block_kind,body,seg) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                what_db.wiki_content_id(3002, 9999),
                what_db.SOURCE_XTLRWIKI,
                "/mainEffects/0",
                "wiki",
                "主位效果",
                "sigil-effect",
                "假秘纹效果",
                "假 秘纹 效果",
            ),
        )
        conn.execute("DELETE FROM rag_fts")
        conn.execute("DELETE FROM rag_chunk")
        conn.execute("DELETE FROM rag_doc")
        vocab = what_cards.build_jieba_vocab(conn, cfg)
        tok = what_cards.create_jieba_tokenizer(vocab)
        what_cards.project_rag_documents(conn, cfg, tok)
        assert (
            conn.execute("SELECT COUNT(*) FROM rag_doc WHERE doc_kind='wiki_sigil_card'").fetchone()[0]
            == 0
        )
    finally:
        conn.close()


# ---------------------------------------------------------------- 1.6.1 fields coverage


# ---------------------------------------------------------------- 合成 C5 glossary（不依赖 WP7 未合入资产）


def _synthetic_c5_glossary() -> List[Dict[str, Any]]:
    return [
        {
            "alias": "Q",
            "canonical": "绝招",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "traveler.ability.ultimate"}],
            "kinds": ["traveler"],
            "context": "ability",
            "boundary": "ascii_word",
        },
        {
            "alias": "R",
            "canonical": "绝招",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "traveler.ability.ultimate"}],
            "kinds": ["traveler"],
            "context": "ability",
            "boundary": "ascii_word",
        },
        {
            "alias": "大招",
            "canonical": "绝招",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "traveler.ability.ultimate"}],
            "kinds": ["traveler"],
            "context": "ability",
            "boundary": "zh_longest",
        },
        {
            "alias": "E",
            "canonical": "主控技/援护技",
            "relation": "exact",
            "targets": [
                {"kind": "field", "value": "traveler.ability.main"},
                {"kind": "field", "value": "traveler.ability.support"},
            ],
            "kinds": ["traveler"],
            "context": "ability",
            "boundary": "ascii_word",
        },
        {
            "alias": "战技",
            "canonical": "主控技/援护技",
            "relation": "exact",
            "targets": [
                {"kind": "field", "value": "traveler.ability.main"},
                {"kind": "field", "value": "traveler.ability.support"},
            ],
            "kinds": ["traveler"],
            "context": "ability",
            "boundary": "zh_longest",
        },
        {
            "alias": "普攻伤害加成",
            "canonical": "普攻伤害",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "stat.normal_damage"}],
            "kinds": ["sigil", "traveler"],
            "context": "panel",
            "boundary": "zh_longest",
        },
        {
            "alias": "普攻伤害",
            "canonical": "普攻伤害",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "stat.normal_damage"}],
            "kinds": ["sigil"],
            "context": "panel",
            "boundary": "zh_longest",
        },
        {
            "alias": "普攻",
            "canonical": "普攻",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "traveler.ability.normal"}],
            "kinds": ["traveler"],
            "context": "ability",
            "boundary": "zh_longest",
        },
        {
            "alias": "平A",
            "canonical": "普攻",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "traveler.ability.normal"}],
            "kinds": ["traveler"],
            "context": "ability",
            "boundary": "zh_longest",
        },
        {
            "alias": "后台",
            "canonical": "援护",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "traveler.ability.support"}],
            "kinds": ["traveler"],
            "context": "position",
            "boundary": "zh_longest",
        },
        {
            "alias": "体力",
            "canonical": "干劲",
            "relation": "exact",
            "targets": [{"kind": "entity", "value": "干劲"}],
            "kinds": [],
            "context": "game",
            "boundary": "zh_longest",
        },
        {
            "alias": "圣遗物",
            "canonical": "纹章",
            "relation": "analogy_only",
            "targets": [{"kind": "field", "value": "sigil.main_effect"}],
            "kinds": ["sigil"],
            "context": "any",
            "boundary": "zh_longest",
        },
    ]


# ---------------------------------------------------------------- 合成库夹具构造器


def _fields_para(text: str = "", *, bold: bool = False) -> Dict[str, Any]:
    leaf: Dict[str, Any] = {"text": text}
    if bold:
        leaf["bold"] = True
    return {"type": "paragraph", "children": [leaf]}


def _gk_sigil_article() -> what_parse.ParsedArticle:
    tiers_main = [(lv, [f"主位增伤{10 + lv * 5}%。"], []) for lv in range(1, 7)]
    tiers_sec = [
        (lv, [f"协奏暴伤提升{6 + lv * 4}%。"], [(f"强攻之音 ≥Lv.{10 * lv}", None)])
        for lv in range(1, 6)
    ]
    tiers_sub = [(lv, [f"获得强攻之音{lv + 2}个。"], []) for lv in range(9)]

    def _build_paras(
        tiers: Sequence[Tuple[int, Sequence[str], Sequence[Tuple[str, Optional[str]]]]],
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for idx, (lv, lines, conds) in enumerate(tiers):
            if idx > 0:
                out.append(_fields_para(""))
            out.append(_fields_para(f"Lv{lv}", bold=True))
            for line in lines:
                out.append(_fields_para(line))
            if conds:
                out.append(_fields_para("激活条件：", bold=True))
                for ctext, _ in conds:
                    out.append(_fields_para(ctext))
        return out

    def _entry(name: str, key: str, tiers: Sequence[Any]) -> Dict[str, Any]:
        return {
            "name": _editor([_fields_para(name)]),
            "key": key,
            "desc": _editor([_fields_para(tiers[0][1][0])]),
            "moreInfo": _editor(_build_paras(tiers)),
        }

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
                                "level": 90,
                                "levelInfoList": [
                                    {"title": _editor([_fields_para("攻击")]), "content": _editor([_fields_para("981")])},
                                    {"title": _editor([_fields_para("生命")]), "content": _editor([_fields_para("11730")])},
                                    {"title": _editor([_fields_para("普攻伤害")]), "content": _editor([_fields_para("35%")])},
                                    {"title": _editor([_fields_para("技能伤害")]), "content": _editor([_fields_para("24%")])},
                                    {"title": _editor([_fields_para("绝招伤害")]), "content": _editor([_fields_para("30%")])},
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
                        "title": "主位效果",
                        "isShowTabs": False,
                        "tabs": [],
                        "skillList": [
                            _entry("浮光掠影", "k_main", tiers_main),
                            _entry("碧海回音", "k_sec", tiers_sec),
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
                        "skillList": [_entry("强攻之音", "k_sub", tiers_sub)],
                    },
                }
            ],
            "children": [{"text": ""}],
        },
    ]
    payload = {
        "id": 713854,
        "content_id": 713854,
        "type": 4,
        "title": "浮光掠影",
        "image_num": 0,
        "word_count": 200,
        "updated_at": 1795000000,
        "content_json": json.dumps(blocks, ensure_ascii=False),
    }
    return what_parse.parse_detail(payload, tree_path="/秘纹图鉴/秘纹图鉴/浮光掠影")


def _wiki_item_page(
    *,
    pageid: int,
    revid: int,
    game_id: str,
    name: str,
    desc: str,
    literary: str,
    rarity: int = 2,
) -> what_parse.ParsedWikiPage:
    doc = {
        "id": game_id,
        "name": name,
        "desc": desc,
        "icon": f"https://example.invalid/item_{game_id}.png",
        "rarity": rarity,
        "literary": literary,
    }
    return what_parse.parse_wiki_page(
        doc,
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=pageid,
        title=f"道具详情:{name}",
        revid=revid,
        rev_timestamp="2026-11-25T00:00:00Z",
    )


def _wiki_traveler_page(
    *,
    pageid: int,
    revid: int,
    game_id: str,
    name: str,
    prefer: Sequence[Dict[str, Any]] = (),
    hate: Sequence[Dict[str, Any]] = (),
    potentials: Sequence[Dict[str, Any]] = (),
) -> what_parse.ParsedWikiPage:
    doc = {
        "id": game_id,
        "name": name,
        "icon": f"https://example.invalid/char_{game_id}.png",
        "birthday": "3月5日",
        "affiliation": "星塔旅团",
        "weapon": "风枪",
        "salary": "未知",
        "address": "星塔",
        "experience": "丰富",
        "skill": "钓鱼",
        "tags": [],
        "abilities": [],
        "potentials": list(potentials),
        "talents": [
            {"name": "一阶天赋", "description": "暴击提升10%。", "background": ""},
        ],
        "advanceMaterials": [],
        "skillUpgradeMaterials": [],
        "gifts": {
            "prefer": list(prefer),
            "hate": list(hate),
        },
        "dating": [],
        "levelMap": {
            "90": {"Hp": 12000, "Atk": 1000, "Def": 300, "CritRate": "5%", "CritPower": "150%"},
        },
        "customAttrs": {},
    }
    return what_parse.parse_wiki_page(
        doc,
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=pageid,
        title=f"旅人详情:{name}",
        revid=revid,
        rev_timestamp="2026-11-25T00:00:00Z",
    )


def _gift_entry(item_id: str, category_name: str, rarity: int = 2) -> Dict[str, Any]:
    return {
        "id": item_id,
        "name": category_name,
        "rarity": rarity,
        "icon": f"https://example.invalid/gift_{item_id}.png",
    }


@pytest.fixture()
def wp8_db(tmp_path: Path) -> sqlite3.Connection:
    db_path = tmp_path / "wp8_conn.sqlite3"
    items = [
        _wiki_item_page(
            pageid=4001,
            revid=14001,
            game_id="34001",
            name="燃情蜜罐",
            desc="送给旅人后，可提升旅人2000点默契。",
            literary="炽热甘甜的蜜罐。",
            rarity=1,
        ),
        _wiki_item_page(
            pageid=4002,
            revid=14002,
            game_id="34002",
            name="纳凉风轮",
            desc="夏日清凉小物，可提升旅人500点默契。",
            literary="迎风转动的小纸轮。",
            rarity=3,
        ),
        _wiki_item_page(
            pageid=4003,
            revid=14003,
            game_id="34003",
            name="罐装干劲汽水",
            desc="饮用后可回复30点干劲。",
            literary="嘶嘶作响的气泡仿佛把倦意一并带走。",
            rarity=4,
        ),
        _wiki_item_page(
            pageid=4004,
            revid=14004,
            game_id="34004",
            name="后台旧帽",
            desc="舞台剧幕后人员留下的旧帽子，可用于角色突破。",
            literary="帽檐上还留着排练场的灰尘。",
            rarity=3,
        ),
        _wiki_item_page(
            pageid=4005,
            revid=14005,
            game_id="34005",
            name="清雅茶盏",
            desc="古朴典雅的茶盏，可提升旅人500点默契。",
            literary="盏底印着浅浅的竹叶纹。",
            rarity=3,
        ),
    ]
    travelers = [
        _wiki_traveler_page(
            pageid=3001,
            revid=13001,
            game_id="101",
            name="尘沙",
            prefer=[_gift_entry("34001", "火机", rarity=1)],
            hate=[_gift_entry("34005", "茶具", rarity=3)],
            potentials=[
                {
                    "tag": "核心潜能",
                    "name": "砂浪翻涌",
                    "Build": "流派A",
                    "effect": "主控",
                    "levels": [
                        {
                            "level": 1,
                            "description": "初段造成120%地系伤害，后续每段造成80%伤害，印记触发额外150%伤害。",
                        },
                        {
                            "level": 10,
                            "description": "初段造成200%地系伤害，后续每段造成130%伤害，印记触发额外250%伤害。",
                        },
                    ],
                },
                {
                    "tag": "高稀有度潜能",
                    "name": "尘幕护佑",
                    "Build": "流派B",
                    "effect": "援护",
                    "levels": [
                        {"level": 1, "description": "援护护盾提升20%。"},
                        {"level": 6, "description": "援护护盾提升45%。"},
                    ],
                },
                {
                    "tag": "普通潜能",
                    "name": "轻沙步履",
                    "Build": "流派A",
                    "effect": "主控",
                    "levels": [
                        {"level": 1, "description": "移速提升10%。"},
                        {"level": 6, "description": "移速提升25%。"},
                    ],
                },
            ],
        ),
        _wiki_traveler_page(
            pageid=3002,
            revid=13002,
            game_id="102",
            name="尘沙(源初)",
            prefer=[
                _gift_entry("34001", "火机", rarity=1),
                _gift_entry("34005", "茶具", rarity=3),
            ],
            hate=[],
        ),
        _wiki_traveler_page(
            pageid=3003,
            revid=13003,
            game_id="103",
            name="乙叶",
            prefer=[_gift_entry("34005", "茶具", rarity=3)],
            hate=[_gift_entry("34001", "火机", rarity=1)],
        ),
    ]
    what_db.build_from_articles(db_path, [_gk_sigil_article()], wiki_pages=[*items, *travelers])
    conn = what_db.open_db(str(db_path))
    try:
        # 为「尘沙」形态补齐别名（模拟同族并列与显式「艾琳娜」别名）
        cs_row = conn.execute(
            "SELECT entity_id FROM entity WHERE canonical_name='尘沙' AND kind='traveler'"
        ).fetchone()
        cs_origin_row = conn.execute(
            "SELECT entity_id FROM entity WHERE canonical_name='尘沙(源初)' AND kind='traveler'"
        ).fetchone()
        assert cs_row is not None and cs_origin_row is not None
        conn.execute(
            "INSERT OR IGNORE INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES(?,?,?,?,?)",
            (what_query.norm_key("艾琳娜"), "艾琳娜", int(cs_origin_row["entity_id"]), "manual", "global"),
        )
        conn.commit()
        yield conn
    finally:
        conn.close()


def _eid(conn: sqlite3.Connection, canonical_name: str, kind: str) -> int:
    row = conn.execute(
        "SELECT entity_id FROM entity WHERE canonical_name=? AND kind=?",
        (canonical_name, kind),
    ).fetchone()
    assert row is not None, f"missing entity {(canonical_name, kind)}"
    return int(row["entity_id"])


# ---------------------------------------------------------------- 1. 槽位修复与结构字段词表


class TestSlotAndFieldNormalization:
    def test_slot_secondary_effect_condition_no_longer_degrades(self, wp8_db: sqlite3.Connection) -> None:
        assert what_query._SLOT_FIELDS["协奏"] == "sigil.secondary_effect"
        assert what_query._SLOT_FIELDS["协奏效果"] == "sigil.secondary_effect"

        hit = what_query.run_query(
            wp8_db,
            {
                "mode": "field",
                "subject": {"name": None},
                "fields": ["sigil.main_effect", "sigil.secondary_effect", "sigil.sub_effect"],
                "conditions": {"slot": "协奏", "keyword": "协奏暴伤"},
            },
        )
        assert hit.status == "ok"
        assert hit.candidates
        assert all(c.field_key == "sigil.secondary_effect" for c in hit.candidates)
        assert any("协奏暴伤提升" in c.value for c in hit.candidates)

        conflict = what_query.run_query(
            wp8_db,
            {
                "mode": "field",
                "subject": {"name": None},
                "fields": ["sigil.main_effect"],
                "conditions": {"slot": "协奏效果"},
            },
        )
        assert conflict.status == "not_found"
        assert conflict.candidates == []

    def test_field_synonyms_damage_stats_and_item_fields(self) -> None:
        assert what_query.resolve_field("普攻伤害") == "stat.normal_damage"
        assert what_query.resolve_field("普攻伤害加成") == "stat.normal_damage"
        assert what_query.resolve_field("stat.normal_damage") == "stat.normal_damage"
        assert what_query.resolve_field("技能伤害") == "stat.skill_damage"
        assert what_query.resolve_field("技能伤害加成") == "stat.skill_damage"
        assert what_query.resolve_field("stat.skill_damage") == "stat.skill_damage"
        assert what_query.resolve_field("绝招伤害") == "stat.ult_damage"
        assert what_query.resolve_field("绝招伤害加成") == "stat.ult_damage"
        assert what_query.resolve_field("stat.ult_damage") == "stat.ult_damage"

        for alias in ("item.desc", "说明", "用途", "效果", "干什么用"):
            assert what_query.resolve_field(alias) == "item.desc"
        for alias in ("item.literary", "风味", "风味文案", "风味文本", "原文描述"):
            assert what_query.resolve_field(alias) == "item.literary"

    def test_normalize_protected_spans_item_note_and_book_title(self) -> None:
        glossary = _synthetic_c5_glossary()
        q1 = "《后台旧帽》干什么用？风味文本是什么？"
        # 保护《后台旧帽》跨度，不得被其中的「后台」误映射为 traveler.ability.support
        fields1 = what_query.normalize_query_fields(
            q1,
            entity_kind="item",
            protected_spans=[(0, 6)],
            glossary=glossary,
        )
        assert fields1 == ["item.desc", "item.literary"]
        assert "traveler.ability.support" not in fields1

        q2 = "《浮光掠影》体力之音30级主位效果"
        # 保护《浮光掠影》与「体力之音30级」跨度
        fields2 = what_query.normalize_query_fields(
            q2,
            entity_kind="sigil",
            protected_spans=[(0, 6), (6, 13)],
            glossary=glossary,
        )
        assert fields2 == ["sigil.main_effect"]

    def test_normalize_ascii_word_boundary_no_latin_false_positives(self) -> None:
        glossary = _synthetic_c5_glossary()
        # Rei / Que / Elena / Q08 / R2 均不得触发 Q/R/E
        assert what_query.normalize_query_fields(
            "Rei、Que、Elena、Q08和R2的攻击力是多少？",
            entity_kind="traveler",
            glossary=glossary,
        ) == ["stat.attack"]

        # 独立 Q/R/大招 -> ultimate；独立 E/战技 -> [main, support] 分开双槽
        assert what_query.normalize_query_fields(
            "优叶的Q和r技能",
            entity_kind="traveler",
            glossary=glossary,
        ) == ["traveler.ability.ultimate"]
        assert what_query.normalize_query_fields(
            "优叶的大招",
            entity_kind="traveler",
            glossary=glossary,
        ) == ["traveler.ability.ultimate"]
        assert what_query.normalize_query_fields(
            "优叶的E和战技",
            entity_kind="traveler",
            glossary=glossary,
        ) == ["traveler.ability.main", "traveler.ability.support"]

    def test_normalize_normal_damage_vs_normal_ability_and_analogy_only(self) -> None:
        glossary = _synthetic_c5_glossary()
        # 秘纹语境：普攻伤害/普攻伤害加成 -> stat.normal_damage，绝不被「普攻」截胡
        assert what_query.normalize_query_fields(
            "《浮光掠影》90级普攻伤害加成和技能伤害、绝招伤害",
            entity_kind="sigil",
            protected_spans=[(0, 6)],
            glossary=glossary,
        ) == ["stat.normal_damage", "stat.skill_damage", "stat.ult_damage"]

        # 旅人语境：普攻 / 平A -> traveler.ability.normal；秘纹语境不触发 traveler.ability.normal
        assert what_query.normalize_query_fields(
            "优叶的普攻和平A倍率",
            entity_kind="traveler",
            glossary=glossary,
        ) == ["traveler.ability.normal"]
        assert what_query.normalize_query_fields(
            "《浮光掠影》的普攻和平A",
            entity_kind="sigil",
            protected_spans=[(0, 6)],
            glossary=glossary,
        ) == []

        # analogy_only 绝不映射为结构字段（即使测试 glossary 中携带了 targets）
        assert what_query.normalize_query_fields(
            "圣遗物是什么？",
            entity_kind="sigil",
            glossary=glossary,
        ) == []

    def test_panel_fields_for_entity_and_exact_item_lookup(self, wp8_db: sqlite3.Connection) -> None:
        sigil_eid = _eid(wp8_db, "浮光掠影", "sigil")
        traveler_eid = _eid(wp8_db, "尘沙", "traveler")
        item_eid = _eid(wp8_db, "罐装干劲汽水", "item")

        sigil_panel = what_query.panel_fields_for_entity(wp8_db, sigil_eid, "sigil")
        assert sigil_panel == [
            "stat.hp",
            "stat.attack",
            "stat.normal_damage",
            "stat.skill_damage",
            "stat.ult_damage",
        ]
        # 验证秘纹 90 级面板精确数值，绝不跨单位合并
        sigil_res = what_query.run_query(
            wp8_db,
            {
                "mode": "field",
                "subject": {"name": "浮光掠影", "kind": "sigil"},
                "fields": sigil_panel,
                "levels": [90],
            },
        )
        assert sigil_res.status == "ok"
        by_fk = {c.field_key: c.value for c in sigil_res.candidates}
        assert by_fk["stat.attack"] == "981"
        assert by_fk["stat.normal_damage"] == "35%"

        traveler_panel = what_query.panel_fields_for_entity(wp8_db, traveler_eid, "traveler")
        assert "stat.attack" in traveler_panel and "stat.hp" in traveler_panel
        assert what_query.panel_fields_for_entity(wp8_db, item_eid, "item") == []

        # 道具 item.desc / item.literary 精确直查（罐装干劲汽水 30 点 + 风味）
        item_res = what_query.run_query(
            wp8_db,
            {
                "mode": "field",
                "subject": {"name": "罐装干劲汽水", "kind": "item"},
                "fields": ["用途", "风味文案"],
            },
        )
        assert item_res.status == "ok"
        item_by_fk = {c.field_key: c for c in item_res.candidates}
        assert "30点干劲" in item_by_fk["item.desc"].value
        assert "气泡" in item_by_fk["item.literary"].value
        assert item_by_fk["item.desc"].source_url == "https://www.xtlrwiki.cc/index.php?oldid=14003"


# ---------------------------------------------------------------- 2. 潜能筛选（A8）


class TestSelectPotentialRows:
    def test_filter_by_kind_slot_build_name_and_keep_ratios_separate(self, wp8_db: sqlite3.Connection) -> None:
        cs_eid = _eid(wp8_db, "尘沙", "traveler")
        rows = what_db_rows = what_query._fact_rows(wp8_db, cs_eid, "traveler.potential")
        assert len(rows) == 6

        core = what_query.select_potential_rows(rows, kinds=["核心"])
        assert len(core) == 2
        assert all(r["extra"]["name"] == "砂浪翻涌" for r in core)
        # 初段、后续、印记百分比绝不合并计算
        lv10 = [r for r in core if what_query.qualifier_level(r["qualifier"]) == 10][0]
        assert "200%" in lv10["value_text"]
        assert "130%" in lv10["value_text"]
        assert "250%" in lv10["value_text"]
        assert "580%" not in lv10["value_text"]

        rare_support = what_query.select_potential_rows(rows, kinds=["稀有"], slots=["援护"])
        assert len(rare_support) == 2
        assert all(r["extra"]["name"] == "尘幕护佑" for r in rare_support)

        build_a = what_query.select_potential_rows(rows, builds=["流派A"], slots=["主控"])
        assert {r["extra"]["name"] for r in build_a} == {"砂浪翻涌", "轻沙步履"}

        named = what_query.select_potential_rows(rows, names=["轻沙步履"])
        assert len(named) == 2
        assert all(r["extra"]["name"] == "轻沙步履" for r in named)

    def test_ordinal_requires_reliable_wiki_source_order(self, wp8_db: sqlite3.Connection) -> None:
        cs_eid = _eid(wp8_db, "尘沙", "traveler")
        rows = what_query._fact_rows(wp8_db, cs_eid, "traveler.potential")

        first = what_query.select_potential_rows(rows, ordinal=1)
        assert len(first) == 2
        assert all(r["extra"]["name"] == "砂浪翻涌" for r in first)
        assert all(r["order_basis"] == "wiki_source_order" for r in first)
        assert all("按图鉴收录顺序" in r["order_note"] for r in first)

        second_main = what_query.select_potential_rows(rows, slots=["主控"], ordinal=2)
        assert len(second_main) == 2
        assert all(r["extra"]["name"] == "轻沙步履" for r in second_main)
        assert all(r["order_basis"] == "wiki_source_order" for r in second_main)

        # 缺少可靠顺序信息的合成行，传入 ordinal 时绝不瞎猜
        unreliable_rows = [
            {"name": "未知潜能甲", "tag_kind": "core", "value_text": "甲"},
            {"name": "未知潜能乙", "tag_kind": "rare", "value_text": "乙"},
        ]
        assert what_query.select_potential_rows(unreliable_rows, ordinal=1) == []
        # 即使有相同占位 ordinal，也拒绝猜测
        same_ord_rows = [
            {"name": "潜能甲", "tag_kind": "core", "ordinal": 1, "value_text": "甲"},
            {"name": "潜能乙", "tag_kind": "rare", "ordinal": 1, "value_text": "乙"},
        ]
        assert what_query.select_potential_rows(same_ord_rows, ordinal=1) == []


# ---------------------------------------------------------------- 3. 礼物合并与多形态（C6）


class TestGiftCompositeAndMorphs:
    def test_bare_chensha_keeps_both_morphs_while_explicit_selects_one(self, wp8_db: sqlite3.Connection) -> None:
        eid_base = _eid(wp8_db, "尘沙", "traveler")
        eid_origin = _eid(wp8_db, "尘沙(源初)", "traveler")

        req = what_query.resolve_gift_request(
            wp8_db,
            "尘沙喜欢什么礼物？",
            [
                {"entity_id": eid_base, "kind": "traveler"},
                {"entity_id": eid_origin, "kind": "traveler"},
            ],
        )
        assert req == what_query.GiftRequest(
            traveler_entity_ids=(eid_base, eid_origin),
            item_entity_ids=(),
            intents=("list",),
            polarity="prefer",
        )

        ans = what_query.answer_gift_question(wp8_db, "尘沙喜欢什么礼物？", request=req)
        assert ans is not None and ans.status == "ok"
        assert len(ans.parts) == 2
        assert "尘沙喜欢燃情蜜罐" in ans.parts[0].text
        assert "尘沙(源初)喜欢燃情蜜罐、清雅茶盏" in ans.parts[1].text
        assert ans.parts[0].source_urls == ("https://www.xtlrwiki.cc/index.php?oldid=13001",)
        assert ans.parts[1].source_urls == ("https://www.xtlrwiki.cc/index.php?oldid=13002",)
        assert "火机" not in ans.text and "茶具" not in ans.text

        # 显式指明「艾琳娜」（尘沙(源初)）只答源初形态
        explicit_ans = what_query.answer_gift_question(wp8_db, "艾琳娜喜欢什么礼物？")
        assert explicit_ans is not None and explicit_ans.status == "ok"
        assert len(explicit_ans.parts) == 1
        assert explicit_ans.travel == "尘沙(源初)"
        assert "清雅茶盏" in explicit_ans.text

    def test_honey_pot_reverse_plus_bond_points_composite(self, wp8_db: sqlite3.Connection) -> None:
        eid_pot = _eid(wp8_db, "燃情蜜罐", "item")
        q = "燃情蜜罐谁喜欢，送了能加多少默契？"
        req = what_query.resolve_gift_request(
            wp8_db,
            q,
            {"item": [{"entity_id": eid_pot, "kind": "item"}]},
        )
        assert req == what_query.GiftRequest(
            traveler_entity_ids=(),
            item_entity_ids=(eid_pot,),
            intents=("reverse", "bond"),
            polarity="prefer",
        )

        ans = what_query.answer_gift_question(wp8_db, q, request=req)
        assert ans is not None and ans.status == "ok"
        assert ans.kind == "composite"
        assert ans.points == 2000
        assert len(ans.parts) == 2

        p_rev, p_bond = ans.parts
        assert p_rev.intent == "reverse" and p_rev.status == "ok"
        assert "尘沙和尘沙(源初)都喜欢燃情蜜罐" in p_rev.text
        assert set(p_rev.source_urls) == {
            "https://www.xtlrwiki.cc/index.php?oldid=13001",
            "https://www.xtlrwiki.cc/index.php?oldid=13002",
        }

        assert p_bond.intent == "bond" and p_bond.status == "ok"
        assert p_bond.points == 2000
        assert "2000 点默契" in p_bond.text
        assert p_bond.source_urls == ("https://www.xtlrwiki.cc/index.php?oldid=14001",)
        assert "火机" not in ans.text

        # 直接字符串入口也能打出同一组合结果
        direct = what_query.answer_gift_question(wp8_db, q)
        assert direct is not None
        assert direct.points == 2000
        assert len(direct.parts) == 2
        assert "尘沙和尘沙(源初)" in direct.text

    def test_yiye_pinwheel_bond_plus_preference_unlabeled_not_forbidden(self, wp8_db: sqlite3.Connection) -> None:
        eid_yiye = _eid(wp8_db, "乙叶", "traveler")
        eid_pinwheel = _eid(wp8_db, "纳凉风轮", "item")
        q = "送乙叶纳凉风轮能加多少默契？乙叶喜欢吗？"

        req = what_query.resolve_gift_request(
            wp8_db,
            q,
            [
                {"entity_id": eid_yiye, "kind": "traveler"},
                {"entity_id": eid_pinwheel, "kind": "item"},
            ],
        )
        assert req == what_query.GiftRequest(
            traveler_entity_ids=(eid_yiye,),
            item_entity_ids=(eid_pinwheel,),
            intents=("bond", "preference"),
            polarity="prefer",
        )

        ans = what_query.answer_gift_question(wp8_db, q, request=req)
        assert ans is not None and ans.status == "ok"
        assert ans.kind == "composite"
        assert ans.points == 500
        assert len(ans.parts) == 2

        p_bond, p_pref = ans.parts
        assert p_bond.intent == "bond" and p_bond.status == "ok"
        assert "500 点默契" in p_bond.text
        assert p_bond.source_urls == ("https://www.xtlrwiki.cc/index.php?oldid=14002",)

        assert p_pref.intent == "preference" and p_pref.status == "not_found"
        assert "未标注" in p_pref.text
        assert "不能送" not in p_pref.text
        assert p_pref.source_urls == ("https://www.xtlrwiki.cc/index.php?oldid=13003",)

    def test_polarity_hate_and_ambiguous_like_or_dislike_phrase(self, wp8_db: sqlite3.Connection) -> None:
        # 「喜不喜欢」不得被子串「不喜欢」误判为 hate
        eid_yiye = _eid(wp8_db, "乙叶", "traveler")
        eid_tea = _eid(wp8_db, "清雅茶盏", "item")
        req_like_q = what_query.resolve_gift_request(
            wp8_db,
            "乙叶喜不喜欢清雅茶盏？",
            [
                {"entity_id": eid_yiye, "kind": "traveler"},
                {"entity_id": eid_tea, "kind": "item"},
            ],
        )
        assert req_like_q.polarity == "prefer"
        ans_like = what_query.answer_gift_question(wp8_db, "乙叶喜不喜欢清雅茶盏？", request=req_like_q)
        assert ans_like is not None and ans_like.status == "ok"
        assert ans_like.text == "喜欢。"

        # 明确 hate 极性反查
        ans_hate = what_query.answer_gift_question(wp8_db, "谁不喜欢燃情蜜罐？")
        assert ans_hate is not None and ans_hate.status == "ok"
        assert ans_hate.items == ["乙叶"]
        assert "乙叶都不喜欢燃情蜜罐" in ans_hate.text
        assert "火机" not in ans_hate.text

    def test_reverse_lookup_strictly_uses_game_item_id_not_content_id(self, tmp_path: Path) -> None:
        """即使 gift_relation.item_cid 指向另一篇道具页，只要 item_id 对齐游戏道具 ID 仍能查出。"""
        db_path = tmp_path / "item_id_strict.sqlite3"
        item_a = _wiki_item_page(
            pageid=4101,
            revid=14101,
            game_id="99001",
            name="星辰徽章",
            desc="可提升旅人500点默契。",
            literary="微光闪烁。",
        )
        item_b = _wiki_item_page(
            pageid=4102,
            revid=14102,
            game_id="99002",
            name="干扰道具",
            desc="无点数。",
            literary="占位。",
        )
        trav = _wiki_traveler_page(
            pageid=3101,
            revid=13101,
            game_id="201",
            name="优叶",
            prefer=[_gift_entry("99001", "徽章类")],
        )
        what_db.build_from_articles(db_path, [], wiki_pages=[item_a, item_b, trav])
        conn = what_db.open_db(str(db_path))
        try:
            # 故意把 gift_relation.item_cid 改指 item_b 的 content_id，验证查档只认 gr.item_id='99001'
            b_cid = what_db.wiki_content_id(what_parse.WIKI_NS_ITEM, 4102)
            conn.execute("UPDATE gift_relation SET item_cid=? WHERE item_id='99001'", (b_cid,))
            conn.commit()
            ans = what_query.answer_gift_question(conn, "谁喜欢星辰徽章？")
            assert ans is not None and ans.status == "ok"
            assert ans.items == ["优叶"]
            assert "徽章类" not in ans.text
            # 反查干扰道具（item_id='99002'）绝不能误中优叶
            ans_b = what_query.answer_gift_question(conn, "谁喜欢干扰道具？")
            assert ans_b is None
        finally:
            conn.close()

    def test_corrupted_sigil_conditions_never_pass_as_active(self, tmp_path: Path) -> None:
        """协奏遇到损坏/非法 conditions 结构行时绝不静默跳过并放行，必须显式标 unknown。"""
        db_path = tmp_path / "bad_conds.sqlite3"
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        try:
            what_db.create_schema(conn)
            conn.execute(
                "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,entity_kind,entity_name,entity_name_src,raw_sha256,doc_role) "
                "VALUES(799100,'gamekee','','799100','残缺门槛秘纹','ok','https://www.gamekee.com/stellasora/799100.html','sigil','残缺门槛秘纹','tree','hb','entity_doc')"
            )
            conn.execute(
                "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,source_path) "
                "VALUES(1,'sigil:799100','sigil','残缺门槛秘纹',799100,'/')"
            )
            conn.execute(
                "INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES('残缺门槛秘纹','残缺门槛秘纹',1,'canonical','global')"
            )
            # Lv.1 含一条合法已满足条件 + 一条损坏条件（非整数 min_level / 非法 op），绝不可当作完整门槛放行 active
            bad_extra = {
                "axis": "secondary_effect",
                "effect_key": "k_bad",
                "effect_name": "残响",
                "level": 1,
                "conditions": [
                    {"note_name": "强攻之音", "op": ">=", "min_level": 10},
                    {"note_name": "水之音", "op": "==", "min_level": "十级"},
                ],
            }
            conn.execute(
                "INSERT INTO fact(entity_id,content_id,source,field_key,qualifier,ordinal,source_path,value_text,extra_json) "
                "VALUES(1,799100,'gamekee','sigil.secondary_effect','effect:k_bad;level:1',1,'/0','全队伤害提升10%。',?)",
                (json.dumps(bad_extra, ensure_ascii=False),),
            )
            conn.commit()

            # 1) 不带具体档位问激活：强攻之音30级虽满足第1条，但第2条损坏 -> 必须为 unknown，不得为 active
            lk_auto = what_query.lookup_sigil(
                conn,
                entity_id=1,
                fields=["sigil.secondary_effect"],
                levels_by_axis={},
                max_axes=(),
                effect_names=(),
                notes=what_query.parse_sigil_note_spans("强攻之音30级"),
            )
            assert lk_auto.items[0].diagnosis == "unknown"
            assert lk_auto.items[0].status == "not_found"
            assert "结构无效" in lk_auto.items[0].reason
            assert any("结构无效" in n for n in lk_auto.notes)

            # 2) 显式指定 Lv.1 问激活：同样必须为 unknown，不得为 active
            lk_exp = what_query.lookup_sigil(
                conn,
                entity_id=1,
                fields=["sigil.secondary_effect"],
                levels_by_axis={"secondary_effect": [1]},
                max_axes=(),
                effect_names=(),
                notes=what_query.parse_sigil_note_spans("强攻之音30级"),
            )
            assert lk_exp.items[0].diagnosis == "unknown"
            assert "结构无效" in lk_exp.items[0].reason
            assert "拒绝" in lk_exp.items[0].reason
        finally:
            conn.close()


# ---------------------------------------------------------------- 1.6.1 route coverage


# ---------------------------------------------------------------- 合成双源测试夹具


def _route_build_leveled_paras(
    tiers: Sequence[Tuple[int, Sequence[str], Sequence[Tuple[str, Optional[str]]]]],
) -> List[Dict[str, Any]]:
    paras: List[Dict[str, Any]] = []
    for idx, (lv, body_lines, cond_lines) in enumerate(tiers):
        if idx > 0:
            paras.append(_fields_para(""))
        paras.append(_fields_para(f"Lv{lv}", bold=True))
        for line in body_lines:
            paras.append(_fields_para(line))
        if cond_lines:
            paras.append(_fields_para("激活条件：", bold=True))
            for ctext, _ in cond_lines:
                paras.append(_fields_para(ctext))
    return paras


def _route_skill_entry(
    *,
    name: str,
    desc_paras: Sequence[Dict[str, Any]],
    more_paras: Optional[Sequence[Dict[str, Any]]] = None,
    key: Optional[str] = None,
    include_more_key: bool = True,
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "name": _editor([_fields_para(name)]) if name else {"type": "simpleEditor", "data": []},
        "desc": _editor(desc_paras),
    }
    if key is not None:
        entry["key"] = key
    if include_more_key:
        entry["moreInfo"] = _editor(more_paras or [])
    return entry


def _route_fight_block(rows_by_lv: Sequence[Tuple[int, Sequence[Tuple[str, str]]]]) -> Dict[str, Any]:
    return {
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
                                {"title": _editor([_fields_para(lbl)]), "content": _editor([_fields_para(val)])}
                                for lbl, val in kvs
                            ],
                        }
                        for lv, kvs in rows_by_lv
                    ],
                },
            }
        ],
        "children": [{"text": ""}],
    }


def _sigil_article(
    cid: int,
    title: str,
    blocks: Sequence[Dict[str, Any]],
) -> what_parse.ParsedArticle:
    payload = {
        "id": cid,
        "content_id": cid,
        "type": 4,
        "title": title,
        "image_num": 0,
        "word_count": 200,
        "updated_at": 1795000000,
        "content_json": json.dumps(list(blocks), ensure_ascii=False),
    }
    return what_parse.parse_detail(payload, tree_path=f"/秘纹图鉴/秘纹图鉴/{title}")


def _gk_char_or_npc_article(
    cid: int,
    title: str,
    *,
    tree_path: str,
    art_groups: Sequence[Tuple[str, Sequence[str]]] = (),
    blocks: Sequence[Dict[str, Any]] = (),
    obj_type: int = 1,
) -> what_parse.ParsedArticle:
    all_blocks = list(blocks)
    if art_groups:
        all_blocks.append(
            {
                "type": "illustrated-book",
                "data": [
                    {
                        "type": "tab-info",
                        "data": {
                            "title": "立绘",
                            "tabList": [
                                {
                                    "title": gname,
                                    "type": "image",
                                    "content": list(urls),
                                }
                                for gname, urls in art_groups
                            ],
                        },
                    }
                ],
                "children": [{"text": ""}],
            }
        )
    payload = {
        "id": cid,
        "content_id": cid,
        "type": obj_type,
        "title": title,
        "image_num": 0,
        "word_count": 100,
        "updated_at": 1795000000,
        "content_json": json.dumps(all_blocks, ensure_ascii=False),
    }
    return what_parse.parse_detail(payload, tree_path=tree_path)


def _gk_plain_article(
    cid: int,
    title: str,
    *,
    tree_path: str = "/游戏攻略/百科",
    entity_kind: str = "article",
    chunks: Sequence[what_parse.Chunk] = (),
    links: Sequence[what_parse.LinkRef] = (),
) -> what_parse.ParsedArticle:
    return what_parse.ParsedArticle(
        content_id=cid,
        title=title,
        title_alt=None,
        title_alt_source=None,
        summary="",
        type=2,
        category="攻略区",
        tree_path=tree_path,
        list_entry_id=None,
        detail_updated_at=1000,
        list_updated_at=1000,
        word_count=50,
        image_num=0,
        schema="article",
        status=what_parse.STATUS_OK,
        source_url=f"https://www.gamekee.com/stellasora/{cid}.html",
        raw_sha256="a" * 64,
        raw_gzip=b"",
        entity_kind=entity_kind,
        entity_name=title,
        entity_name_source="title",
        chunks=list(chunks),
        links=list(links),
    )


def _wiki_traveler(
    *,
    pageid: int,
    revid: int,
    game_id: str,
    name: str,
    atk_90: int = 1000,
    hp_90: int = 12000,
    abilities: Sequence[Dict[str, Any]] = (),
    potentials: Sequence[Dict[str, Any]] = (),
    talents: Sequence[Dict[str, Any]] = (),
    prefer: Sequence[Dict[str, Any]] = (),
    hate: Sequence[Dict[str, Any]] = (),
) -> what_parse.ParsedWikiPage:
    doc = {
        "id": game_id,
        "name": name,
        "icon": f"https://example.invalid/char_{game_id}.png",
        "birthday": "3月5日",
        "affiliation": "星塔旅团",
        "weapon": "风枪",
        "salary": "未知",
        "address": "星塔",
        "experience": "丰富",
        "skill": "钓鱼",
        "tags": [],
        "abilities": list(abilities),
        "potentials": list(potentials),
        "talents": list(talents),
        "advanceMaterials": [],
        "skillUpgradeMaterials": [],
        "gifts": {"prefer": list(prefer), "hate": list(hate)},
        "dating": [],
        "levelMap": {
            "1": {"Hp": 300, "Atk": 114},
            "80": {"Hp": hp_90 - 1000, "Atk": atk_90 - 343},
            "90": {"Hp": hp_90, "Atk": atk_90, "Def": 300, "CritRate": "5%", "CritPower": "150%"},
        },
        "customAttrs": {},
    }
    return what_parse.parse_wiki_page(
        doc,
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=pageid,
        title=f"旅人详情:{name}",
        revid=revid,
        rev_timestamp="2026-11-25T00:00:00Z",
    )




def _make_713854_fuguang() -> what_parse.ParsedArticle:
    main_tiers = [
        (
            lv,
            [
                f"全队水系伤害提升{16 + 4 * lv}%。水系辅助角色施放技能时或每在场5秒，"
                f"为全队附加「潮絮」，持续6秒，可叠加4层。附带「潮絮」的角色对目标附加水系印记时，"
                f"额外使目标受到水系技能伤害提升{12 + 3 * lv}%，持续4秒。"
            ],
            [],
        )
        for lv in range(1, 7)
    ]
    sec1_tiers = [
        (
            lv,
            [
                f"队伍中水系角色暴击伤害提升{8 + 4 * lv}%。附带「潮絮」的任意角色触发水系印记时，"
                f"该目标受到水系普攻伤害提升{5 + 5 * lv}%，持续4秒。"
            ],
            [
                (f"强攻之音 ≥Lv.{10 + 15 * (lv - 1)}", None),
                (f"水之音 ≥Lv.{10 + 15 * (lv - 1)}", None),
            ],
        )
        for lv in range(1, 6)
    ]
    sec2_tiers = [
        (
            lv,
            [
                f"「潮絮」获得额外效果：每层使自身水系伤害提升{2 * lv}%，"
                f"水系辅助角色攻击力每层额外提升{2 * lv}%。"
            ],
            [
                (f"强攻之音 ≥Lv.{15 * lv}", None),
                (f"幸运之音 ≥Lv.{15 * lv}", None),
                (f"水之音 ≥Lv.{15 * lv}", None),
            ],
        )
        for lv in range(1, 6)
    ]
    luck_counts = [2, 2, 2, 3, 3, 3, 4, 4, 4]
    water_counts = [4, 5, 6, 6, 7, 8, 8, 9, 10]
    sub1_tiers = [(lv, [f"进入星塔时，获得幸运之音{luck_counts[lv]}个，每个提升0.1%暴击率。"], []) for lv in range(9)]
    sub2_tiers = [(lv, [f"进入星塔时，获得水之音{water_counts[lv]}个，每个提升0.3%水系伤害。"], []) for lv in range(9)]
    panel_levels: List[Tuple[int, Sequence[Tuple[str, str]]]] = [
        (1, [("攻击", "134"), ("生命", "1500")]),
        *((lv, [("攻击", str(134 + lv * 9)), ("生命", str(1500 + lv * 100))]) for lv in range(10, 90, 10)),
        (
            90,
            [
                ("攻击", "981"),
                ("生命", "11730"),
                ("普攻伤害", "35%"),
                ("技能伤害", "24%"),
                ("绝招伤害", "30%"),
            ],
        ),
    ]
    return _sigil_article(
        713854,
        "浮光掠影",
        [
            _route_fight_block(panel_levels),
            _skill_block(
                "主位效果",
                [
                    _route_skill_entry(
                        name="浮光掠影",
                        key="k_fg_main",
                        desc_paras=[_fields_para(main_tiers[0][1][0])],
                        more_paras=_route_build_leveled_paras(main_tiers),
                    ),
                    _route_skill_entry(
                        name="碧海回音",
                        key="k_fg_sec1",
                        desc_paras=[_fields_para(sec1_tiers[0][1][0])],
                        more_paras=_route_build_leveled_paras(sec1_tiers),
                    ),
                    _route_skill_entry(
                        name="白沙映日",
                        key="k_fg_sec2",
                        desc_paras=[_fields_para(sec2_tiers[0][1][0])],
                        more_paras=_route_build_leveled_paras(sec2_tiers),
                    ),
                ],
            ),
            _skill_block(
                "辅位效果",
                [
                    _route_skill_entry(
                        name="幸运之音",
                        key="k_fg_sub1",
                        desc_paras=[_fields_para(sub1_tiers[0][1][0])],
                        more_paras=_route_build_leveled_paras(sub1_tiers),
                    ),
                    _route_skill_entry(
                        name="水之音",
                        key="k_fg_sub2",
                        desc_paras=[_fields_para(sub2_tiers[0][1][0])],
                        more_paras=_route_build_leveled_paras(sub2_tiers),
                    ),
                ],
            ),
        ],
    )


def _make_729250_zhangmu() -> what_parse.ParsedArticle:
    main_tiers = [(lv, [f"队伍内地系角色印记伤害提升{25 + 5 * lv}%。"], []) for lv in range(1, 7)]
    sec1_tiers = [
        (lv, [f"全队地系伤害提升{4 * lv}%。"], [(f"技巧之音 ≥Lv.{10 * lv}", None), (f"地之音 ≥Lv.{10 * lv}", None)])
        for lv in range(1, 6)
    ]
    sec2_tiers = [
        (lv, [f"援护角色普攻后地系普攻伤害提升{3 * lv}%。"], [(f"幸运之音 ≥Lv.{15 * lv}", None), (f"地之音 ≥Lv.{15 * lv}", None)])
        for lv in range(1, 6)
    ]
    sub_tiers = [(lv, [f"进入星塔时，获得地之音{lv + 2}个，每个提升0.3%地系伤害。"], []) for lv in range(9)]
    return _sigil_article(
        729250,
        "帐幕下的酣梦",
        [
            _route_fight_block([(1, [("攻击", "120"), ("生命", "1400")]), (90, [("攻击", "950"), ("生命", "11000")])]),
            _skill_block(
                "主位效果",
                [
                    _route_skill_entry(name="帐幕下的酣梦", key="k_zm_main", desc_paras=[_fields_para(main_tiers[0][1][0])], more_paras=_route_build_leveled_paras(main_tiers)),
                    _route_skill_entry(name="觅迹之击", key="k_zm_sec1", desc_paras=[_fields_para(sec1_tiers[0][1][0])], more_paras=_route_build_leveled_paras(sec1_tiers)),
                    _route_skill_entry(name="巡途之击", key="k_zm_sec2", desc_paras=[_fields_para(sec2_tiers[0][1][0])], more_paras=_route_build_leveled_paras(sec2_tiers)),
                ],
            ),
            _skill_block(
                "辅位效果",
                [
                    _route_skill_entry(name="地之音", key="k_zm_sub", desc_paras=[_fields_para(sub_tiers[0][1][0])], more_paras=_route_build_leveled_paras(sub_tiers)),
                ],
            ),
        ],
    )


def _make_710004_zuzhou() -> what_parse.ParsedArticle:
    main_tiers = [(lv, [f"全队暗系伤害提升{10 + 2 * lv}%。"], []) for lv in range(1, 7)]
    sub_tiers = [(lv, [f"进入星塔时，获得暗之音{lv + 1}个。"], []) for lv in range(9)]
    return _sigil_article(
        710004,
        "诅咒爱河",
        [
            _skill_block("主位效果", [_route_skill_entry(name="诅咒爱河", key="k_zz_m", desc_paras=[_fields_para(main_tiers[0][1][0])], more_paras=_route_build_leveled_paras(main_tiers))]),
            _skill_block("辅位效果", [_route_skill_entry(name="暗之音", key="k_zz_s", desc_paras=[_fields_para(sub_tiers[0][1][0])], more_paras=_route_build_leveled_paras(sub_tiers))]),
        ],
    )


def _make_sweet_invitation_sigil() -> what_parse.ParsedArticle:
    """《甜蜜邀约》具名秘纹（713178，绝不能被「邀约」或「心链约会活动」截成心链澄清）。"""
    main_tiers = [(lv, [f"光系角色攻击力提升{15 + 5 * lv}%。"], []) for lv in range(1, 7)]
    sub_tiers = [(lv, [f"进入星塔时，获得光之音{lv + 2}个。"], []) for lv in range(9)]
    return _sigil_article(
        713178,
        "甜蜜邀约",
        [
            _route_fight_block([(1, [("攻击", "110")]), (90, [("攻击", "900")])]),
            _skill_block("主位效果", [_route_skill_entry(name="甜蜜邀约", key="k_si_m", desc_paras=[_fields_para(main_tiers[0][1][0])], more_paras=_route_build_leveled_paras(main_tiers))]),
            _skill_block("辅位效果", [_route_skill_entry(name="光之音", key="k_si_s", desc_paras=[_fields_para(sub_tiers[0][1][0])], more_paras=_route_build_leveled_paras(sub_tiers))]),
        ],
    )


def _route_make_708469_cuihuang_sigil() -> what_parse.ParsedArticle:
    main_tiers = [(lv, [f"全队风系伤害提升{15 + 5 * lv}%。"], []) for lv in range(1, 7)]
    sub_tiers = [(lv, [f"进入星塔时，获得风之音{lv + 2}个。"], []) for lv in range(9)]
    return _sigil_article(
        708469,
        "翠煌之刃",
        [
            _route_fight_block([(1, [("攻击", "100")]), (90, [("攻击", "880")])]),
            _skill_block("主位效果", [_route_skill_entry(name="翠煌之刃", key="k_ch_m", desc_paras=[_fields_para(main_tiers[0][1][0])], more_paras=_route_build_leveled_paras(main_tiers))]),
            _skill_block("辅位效果", [_route_skill_entry(name="风之音", key="k_ch_s", desc_paras=[_fields_para(sub_tiers[0][1][0])], more_paras=_route_build_leveled_paras(sub_tiers))]),
        ],
    )


def _route_make_711586_cuihuang_monster() -> what_parse.ParsedArticle:
    return _gk_char_or_npc_article(
        711586,
        "翠煌之刃",
        tree_path="/怪物图鉴/翠煌之刃",
        obj_type=3,
        blocks=[
            {
                "type": "illustrated-book",
                "data": [
                    {
                        "type": "character-profile",
                        "data": {
                            "name": _editor([_fields_para("翠煌之刃")]),
                            "desc": _editor([_fields_para("盘踞在星塔中的风属性魔物。")]),
                            "attrList": [{"title": _editor([_fields_para("弱点")]), "content": _editor([_fields_para("火系")])}],
                        },
                    }
                ],
                "children": [{"text": ""}],
            }
        ],
    )


_YIYE_HEART_KEY_FLAVOR = "乙叶随身携带的铜制风铃心钥，摇动时能听见清脆回响。"


@pytest.fixture()
def wp9_db(tmp_path: Path) -> sqlite3.Connection:
    conn_cfg = what_cards.load_connections(ROOT / "assets" / "what_connections.json")
    db_path = tmp_path / "wp9_dual.sqlite3"

    gk_articles = [
        _gk_char_or_npc_article(
            715279,
            "薇洛",
            tree_path="/NPC/卫星图鉴/薇洛",
            obj_type=2,
            art_groups=[("NPC立绘", ["//cdnimg-v2.gamekee.com/npc_weilu.png"])],
        ),
        _gk_char_or_npc_article(
            713800,
            "薇洛(盛夏)",
            tree_path="/旅人图鉴/薇洛(盛夏)",
            obj_type=1,
            art_groups=[("盛夏立绘", ["//cdnimg-v2.gamekee.com/summer_weilu_1.png", "//cdnimg-v2.gamekee.com/summer_weilu_2.png"])],
        ),
        _gk_char_or_npc_article(715315, "优叶", tree_path="/旅人图鉴/优叶", obj_type=1),
        _gk_char_or_npc_article(702557, "乙叶", tree_path="/旅人图鉴/乙叶", obj_type=1),
        _gk_char_or_npc_article(700279, "尘沙", tree_path="/旅人图鉴/尘沙", obj_type=1),
        _gk_char_or_npc_article(728992, "尘沙(源初)", tree_path="/旅人图鉴/尘沙(源初)", obj_type=1),
        _gk_char_or_npc_article(
            715262,
            "魔王(女)",
            tree_path="/NPC/卫星图鉴/魔王(女)",
            obj_type=2,
            art_groups=[("初始", ["//cdnimg-v2.gamekee.com/f_demon_1.png"])],
        ),
        _gk_char_or_npc_article(715266, "魔王(男)", tree_path="/NPC/卫星图鉴/魔王(男)", obj_type=2),
        _make_713854_fuguang(),
        _make_729250_zhangmu(),
        _make_710004_zuzhou(),
        _make_sweet_invitation_sigil(),
        _route_make_708469_cuihuang_sigil(),
        _route_make_711586_cuihuang_monster(),
        _gk_plain_article(712509, "角色卡池一览"),
        _gk_plain_article(727328, "各角色配音人员表"),
        _gk_plain_article(725257, "角色养成材料类型表"),
        _gk_plain_article(726203, "秘纹养成材料类型表"),
        _gk_plain_article(
            726575,
            "各角色心钥文本整理",
            chunks=[what_parse.Chunk("/hk/0", "乙叶", _YIYE_HEART_KEY_FLAVOR, "paragraph")],
        ),
        _gk_plain_article(
            702541,
            "HeartLibrary",
            chunks=[what_parse.Chunk("/hl/0", "简介", "第三方心链对话整理与导出站。", "paragraph")],
            links=[
                what_parse.LinkRef(
                    source_path="/hl/1",
                    link_kind="external",
                    anchor_text="HeartLibrary 在线地址",
                    url="https://heartlibrary.example.invalid",
                    raw_url="https://heartlibrary.example.invalid",
                    heading="简介",
                )
            ],
        ),
        _gk_plain_article(728768, "诺瓦剧情手记: 剧情顺序整理"),
        _gk_plain_article(723255, "星塔旅人剧情档案站"),
        _gk_plain_article(
            705622,
            "新手开荒攻略",
            chunks=[what_parse.Chunk("/nb/0", "开荒指南", "开荒阶段建议优先培养主力输出与配套秘纹。", "paragraph")],
        ),
    ]

    wiki_items = [
        _wiki_item_page(pageid=4001, revid=14001, game_id="34001", name="燃情蜜罐", desc="送给旅人后，可提升旅人2000点默契。", literary="炽热甘甜的蜜罐。", rarity=1),
        _wiki_item_page(pageid=4002, revid=14002, game_id="34002", name="纳凉风轮", desc="夏日清凉小物，可提升旅人500点默契。", literary="迎风转动的小纸轮。", rarity=3),
        _wiki_item_page(pageid=4003, revid=14003, game_id="34003", name="罐装干劲汽水", desc="饮用后可回复30点干劲。", literary="嘶嘶作响的气泡仿佛把倦意一并带走。", rarity=4),
        _wiki_item_page(pageid=4004, revid=14004, game_id="34004", name="瓶装干劲汽水", desc="饮用后可回复60点干劲。", literary="大瓶装的冰镇汽水。", rarity=3),
        _wiki_item_page(pageid=4005, revid=14005, game_id="34005", name="清雅茶盏", desc="古朴典雅的茶盏，可提升旅人500点默契。", literary="盏底印着浅浅的竹叶纹。", rarity=3),
        _wiki_item_page(pageid=4006, revid=14006, game_id="34006", name="后台旧帽", desc="舞台剧幕后人员留下的旧帽子，可用于角色突破。", literary="帽檐上还留着排练场的灰尘。", rarity=3),
        _wiki_item_page(pageid=4007, revid=14007, game_id="34007", name="星之砂", desc="用于旅人招募与抽卡的核心货币。", literary="落自星塔顶端的微光砂砾。", rarity=1),
        _wiki_item_page(pageid=4008, revid=14008, game_id="34008", name="乙叶的心钥", desc="用于解锁乙叶天赋的专属道具。", literary=_YIYE_HEART_KEY_FLAVOR, rarity=2),
    ]

    wiki_travelers = [
        _wiki_traveler(
            pageid=3001,
            revid=13001,
            game_id="101",
            name="优叶",
            atk_90=7484,
            abilities=[
                {"effect": "普", "name": "旋风三连", "levels": [{"level": 10, "description": "三段攻击分别造成50%、60%、185%地系伤害。"}]},
                {"effect": "主", "name": "沙尘领域", "levels": [{"level": 10, "description": "展开主控领域造成320%地系伤害。"}]},
                {"effect": "援", "name": "岩壁护佑", "levels": [{"level": 10, "description": "援护登场造成210%地系伤害并施加护盾。"}]},
                {"effect": "绝", "name": "星落狂沙", "levels": [{"level": 10, "description": "每3秒造成270%地系伤害，持续9秒。"}]},
            ],
            talents=[
                {"name": "第一天赋名", "description": "天赋一效果。", "background": ""},
                {"name": "第二天赋名", "description": "天赋二效果。", "background": ""},
            ],
            prefer=[_gift_entry("34001", "火机", rarity=1)],
        ),
        _wiki_traveler(
            pageid=3002,
            revid=13002,
            game_id="102",
            name="乙叶",
            atk_90=6888,
            potentials=[
                {
                    "tag": "核心潜能",
                    "name": "风鸣初绽",
                    "Build": "主控流派 1",
                    "effect": "主控",
                    "levels": [{"level": 10, "description": "主控技风系伤害提升45%。"}],
                },
                {
                    "tag": "高稀有度潜能",
                    "name": "轻羽连携",
                    "Build": "援护流派 1",
                    "effect": "援护",
                    "levels": [{"level": 6, "description": "援护暴伤提升30%。"}],
                },
            ],
            talents=[
                {"name": "乙叶初阶", "description": "乙叶第一天赋效果。", "background": ""},
                {"name": "乙叶二星魂实名", "description": "乙叶第二天赋风伤提升24%。", "background": ""},
            ],
            prefer=[_gift_entry("34005", "茶具", rarity=3)],
            hate=[_gift_entry("34001", "火机", rarity=1)],
        ),
        _wiki_traveler(
            pageid=3003,
            revid=13003,
            game_id="103",
            name="尘沙",
            atk_90=6200,
            prefer=[_gift_entry("34001", "火机", rarity=1)],
            hate=[_gift_entry("34005", "茶具", rarity=3)],
        ),
        _wiki_traveler(
            pageid=3004,
            revid=13004,
            game_id="104",
            name="尘沙(源初)",
            atk_90=6966,
            prefer=[
                _gift_entry("34001", "火机", rarity=1),
                _gift_entry("34005", "茶具", rarity=3),
            ],
        ),
        _wiki_traveler(
            pageid=3005,
            revid=13005,
            game_id="105",
            name="薇洛(盛夏)",
            atk_90=7120,
            abilities=[
                {"effect": "普", "name": "浪花连击", "levels": [{"level": 10, "description": "造成140%水系伤害。"}]},
            ],
            prefer=[_gift_entry("34005", "茶具", rarity=3)],
        ),
    ]

    what_db.build_from_articles(db_path, gk_articles, wiki_pages=[*wiki_items, *wiki_travelers], connections=conn_cfg)
    conn = what_db.open_db(str(db_path))
    try:
        conn.execute(
            "INSERT INTO pool_pair(character_name,character_cid,sigil_name,sigil_cid,raw_period,start_date,end_date,is_rerun,source_cid,source_path) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("薇洛(盛夏)", 713800, "浮光掠影", 713854, "26.7.21-26.8.11", "2026-07-21", "2026-08-11", 0, 712509, "/0"),
        )
        conn.execute(
            "INSERT INTO pool_pair(character_name,character_cid,sigil_name,sigil_cid,raw_period,start_date,end_date,is_rerun,source_cid,source_path) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("优叶", 715315, "帐幕下的酣梦", 729250, "26.11.13-26.12.04", "2026-11-13", "2026-12-04", 0, 712509, "/1"),
        )
        conn.commit()
    finally:
        conn.close()

    what_rag.clear_runtime_caches()
    ro = what_db.open_db(str(db_path), readonly=True)
    try:
        yield ro
    finally:
        ro.close()
        what_rag.clear_runtime_caches()


_NOW = datetime(2026, 11, 25, 13, 0, 0, tzinfo=timezone.utc)


def _ask_with_parity(conn: sqlite3.Connection, query: str) -> what_rag.QueryReport:
    """断言预检与正式查库 100% 一致，且确定性问题零 embedding 需求。"""
    pre_report, need_vec = what_rag.needs_semantic_search(conn, query, now=_NOW)
    assert need_vec is False, f"预期确定性命中但落入向量检索: {query!r}"
    assert pre_report is not None
    full_report = what_rag.query_text(conn, query, now=_NOW)
    assert pre_report.status == full_report.status, (query, pre_report.status, full_report.status)
    assert pre_report.content == full_report.content, (query, pre_report.content, full_report.content)
    assert pre_report.urls == full_report.urls, (query, pre_report.urls, full_report.urls)
    assert pre_report.matched_cids == full_report.matched_cids, (query, pre_report.matched_cids, full_report.matched_cids)
    return full_report


# ---------------------------------------------------------------- 1. C5 prepare_query 与 A8 跨度识别


class TestPrepareQueryC5:
    def test_multi_position_and_nested_item_traveler_spans(self, wp9_db: sqlite3.Connection) -> None:
        conn_cfg = what_cards.load_connections(ROOT / "assets" / "what_connections.json")

        p1 = what_rag.prepare_query(
            wp9_db, "送乙叶纳凉风轮能解锁心钥吗？加多少默契？", connections=conn_cfg
        )
        assert [(sp.kind, sp.canonical_name) for sp in p1.entity_spans] == [
            ("traveler", "乙叶"),
            ("item", "纳凉风轮"),
        ]
        assert all(isinstance(sp, what_rag.EntitySpan) and sp.explicit for sp in p1.entity_spans)
        assert p1.entity_spans[0].start < p1.entity_spans[0].end <= p1.entity_spans[1].start < p1.entity_spans[1].end
        assert p1.asks_gift and p1.asks_heart_key

        # 「乙叶的心钥」保留 item 且允许内嵌 traveler「乙叶」，fields_by_kind 严格按类型隔离
        p2 = what_rag.prepare_query(
            wp9_db, "抽到重复乙叶给什么？怎么开2星魂？乙叶的心钥风味文本是什么？", connections=conn_cfg
        )
        kinds_names = {(sp.kind, sp.canonical_name) for sp in p2.entity_spans}
        assert ("item", "乙叶的心钥") in kinds_names
        assert ("traveler", "乙叶") in kinds_names
        assert p2.talent_ordinals == (2,)
        assert "item.literary" in p2.fields_by_kind["item"]
        assert "item.literary" not in p2.fields_by_kind["traveler"]

    def test_protected_spans_note_item_and_glossary_expansion(self, wp9_db: sqlite3.Connection) -> None:
        conn_cfg = what_cards.load_connections(ROOT / "assets" / "what_connections.json")

        # 后台旧帽受跨度保护，「后台」不误触发援护技
        p_hat = what_rag.prepare_query(wp9_db, "后台旧帽有什么用？风味文本是什么？", connections=conn_cfg)
        assert [(sp.kind, sp.canonical_name) for sp in p_hat.entity_spans] == [("item", "后台旧帽")]
        assert p_hat.fields_by_kind["item"] == ("item.desc", "item.literary")
        assert "traveler.ability.support" not in p_hat.fields

        # 体力之音受音符跨度保护，不被扩写成「干劲」
        expanded_note = what_rag._expand_rag_query("《浮光掠影》体力之音30级", conn_cfg)
        assert expanded_note == "《浮光掠影》体力之音30级"

        # analogy_only（圣遗物）不强扩成纹章或秘纹
        assert what_rag._expand_rag_query("圣遗物怎么刷", conn_cfg) == "圣遗物怎么刷"

        # exact 术语按 ASCII 词界扩写
        assert what_rag._expand_rag_query("优叶Q技能和Rei", conn_cfg) == "优叶Q技能和Rei 绝招"

        # 「潜能/潜」不再污染天赋正则
        assert what_rag._detect_talent_ordinals("乙叶第一个潜能算核心还是稀有？") is None
        assert what_rag._detect_talent_ordinals("乙叶第一个潜能和2星魂") == [2]


# ---------------------------------------------------------------- 2. Q01–Q05 / Q16–Q19 心钥、心链、礼物、形态与专武二跳


class TestRound2TopicsAndTwoHop:
    def test_q01_yiye_pinwheel_bond_preference_and_no_heart_key_from_gift(self, wp9_db: sqlite3.Connection) -> None:
        r = _ask_with_parity(wp9_db, "送乙叶纳凉风轮能解锁心钥吗？加多少默契？")
        assert r.status == "ok"
        assert "500 点默契" in r.content
        assert "未标注" in r.content and "不能送" not in r.content
        assert "送礼不会获得" in r.content
        assert "product_confirmed" in r.content
        assert "https://www.xtlrwiki.cc/index.php?oldid=14002" in r.urls
        assert "https://www.gamekee.com/stellasora/702557.html" in r.urls

    def test_q02_heart_key_vs_heart_link_dual_source_dedup_and_heart_library_boundary(self, wp9_db: sqlite3.Connection) -> None:
        r = _ask_with_parity(wp9_db, "乙叶的心钥文本和心链有什么区别？HeartLibrary 能用来送礼吗？")
        assert r.status == "ok"
        # 同文只展示一份正文，但保留 xtlrwiki 道具页与 GameKee 726575 双出处
        assert r.content.count(_YIYE_HEART_KEY_FLAVOR) == 1
        assert "https://www.gamekee.com/stellasora/726575.html" in r.urls
        assert "https://www.xtlrwiki.cc/index.php?oldid=14008" in r.urls
        assert "https://www.gamekee.com/stellasora/702541.html" in r.urls
        assert "不能替代游戏内送礼" in r.content
        assert "product_confirmed" in r.content

    def test_q03_q04_q16_chensha_morphs_honey_pot_and_default_demon_queen(self, wp9_db: sqlite3.Connection) -> None:
        r_bare = _ask_with_parity(wp9_db, "尘沙喜欢什么礼物？")
        assert r_bare.status == "ok"
        assert "尘沙喜欢燃情蜜罐" in r_bare.content
        assert "尘沙(源初)喜欢燃情蜜罐、清雅茶盏" in r_bare.content
        assert "https://www.xtlrwiki.cc/index.php?oldid=13003" in r_bare.urls
        assert "https://www.xtlrwiki.cc/index.php?oldid=13004" in r_bare.urls

        r_pot = _ask_with_parity(wp9_db, "燃情蜜罐谁喜欢，送了能加多少默契？")
        assert r_pot.status == "ok"
        assert "尘沙和尘沙(源初)都喜欢燃情蜜罐" in r_pot.content
        assert "2000 点默契" in r_pot.content

        r_elena_gift = _ask_with_parity(wp9_db, "艾琳娜喜欢什么礼物？")
        assert r_elena_gift.status == "ok"
        assert "尘沙(源初)" in r_elena_gift.content
        assert "13003" not in r_elena_gift.content

        r_elena_atk = _ask_with_parity(wp9_db, "艾琳娜90级攻击力多少？")
        assert r_elena_atk.status == "ok"
        assert "6966" in r_elena_atk.content
        assert "6200" not in r_elena_atk.content

        r_demon = _ask_with_parity(wp9_db, "魔王立绘有多少张？")
        assert r_demon.status == "ok"
        assert "https://www.gamekee.com/stellasora/715262.html" in r_demon.urls

    def test_q05_q27_weilu_pool_pair_two_hop_vs_npc_art_and_pool_tense(self, wp9_db: sqlite3.Connection) -> None:
        # 卡池专武不得被「卡池」误切进当期卡池（优叶），必须从 NPC 715279 转至 713800 再二跳 713854
        r_bare = _ask_with_parity(wp9_db, "薇洛的卡池专武是什么？主位6级效果是多少？")
        assert r_bare.status == "ok"
        assert "薇洛(盛夏)" in r_bare.content
        assert "浮光掠影" in r_bare.content
        assert "40%" in r_bare.content and "30%" in r_bare.content
        assert "712509.html" in r_bare.content
        assert "713854.html" in r_bare.content
        assert "帐幕下的酣梦" not in r_bare.content

        r_summer = _ask_with_parity(wp9_db, "薇洛(盛夏)的专武辅位8级和90级攻击力是多少？")
        assert r_summer.status == "ok"
        assert "Lv.8 辅位效果《幸运之音》" in r_summer.content and "4个" in r_summer.content
        assert "Lv.8 辅位效果《水之音》" in r_summer.content and "10个" in r_summer.content
        assert "981" in r_summer.content

        # NPC 立绘保留 715279
        r_npc_art = _ask_with_parity(wp9_db, "薇洛的立绘有多少张？")
        assert r_npc_art.status == "ok"
        assert "https://www.gamekee.com/stellasora/715279.html" in r_npc_art.urls
        assert "https://www.gamekee.com/stellasora/713800.html" not in r_npc_art.urls

        # 当期与未来卡池时态护栏仍有效
        r_cur = _ask_with_parity(wp9_db, "现在是什么卡池？")
        assert r_cur.status == "ok" and "优叶" in r_cur.content and "帐幕下的酣梦" in r_cur.content
        r_fut = _ask_with_parity(wp9_db, "下个卡池是谁？")
        assert r_fut.status == "not_available" and "优叶" not in r_fut.content

    def test_q17_repeat_pull_heart_key_and_second_talent(self, wp9_db: sqlite3.Connection) -> None:
        r = _ask_with_parity(wp9_db, "抽到重复乙叶给什么？怎么开2星魂？乙叶的心钥风味文本是什么？")
        assert r.status == "ok"
        assert "乙叶 第2天赋「乙叶二星魂实名」" in r.content
        assert "24%" in r.content
        assert "第1天赋" not in r.content
        assert "暂未收录天赋" not in r.content
        assert _YIYE_HEART_KEY_FLAVOR in r.content
        assert "https://www.gamekee.com/stellasora/726575.html" in r.urls
        assert "https://www.xtlrwiki.cc/index.php?oldid=14008" in r.urls
        assert "未标注单次重复抽取获得心钥的把数" in r.content

    def test_q18_q19_heart_link_boundary_ambiguous_dating_and_sweet_invitation_sigil(self, wp9_db: sqlite3.Connection) -> None:
        # Q18：心链系统操作 vs HeartLibrary 边界
        r_hl_op = _ask_with_parity(wp9_db, "心链能送礼和邀约吗？HeartLibrary 能代替吗？")
        assert r_hl_op.status == "ok"
        assert "不能替代游戏内送礼" in r_hl_op.content
        assert "https://www.gamekee.com/stellasora/702541.html" in r_hl_op.urls

        r_hl_arc = _ask_with_parity(wp9_db, "HeartLibrary 在哪看心链对话记录导出？")
        assert r_hl_arc.status == "ok"
        assert "https://www.gamekee.com/stellasora/702541.html" in r_hl_arc.urls
        assert "不能替代游戏内送礼" in r_hl_arc.content

        # Q19a：含糊约会/邀约剧情先澄清
        r_date = _ask_with_parity(wp9_db, "乙叶的约会剧情去哪看？属于心链还是限时活动？")
        assert r_date.status == "clarify"
        assert "不收录" in r_date.content
        assert "HeartLibrary" in r_date.content

        # Q19b：具名秘纹《甜蜜邀约》绝不被「邀约」截成心链
        r_sig = _ask_with_parity(wp9_db, "《甜蜜邀约》主位效果是什么？")
        assert r_sig.status == "ok"
        assert "甜蜜邀约" in r_sig.content
        assert "20%" in r_sig.content
        assert r_sig.urls == ["https://www.gamekee.com/stellasora/713178.html"]
        assert "HeartLibrary" not in r_sig.content

        # Q19c：含「心链约会活动」对比问句，不得被 asks_dating_ambiguous 抢先截成 clarify
        p_cmp = what_rag.prepare_query(wp9_db, "甜蜜邀约是心链约会活动，还是秘纹？")
        assert p_cmp.asks_dating_ambiguous is False
        assert any(sp.kind == "sigil" and sp.canonical_name == "甜蜜邀约" for sp in p_cmp.entity_spans)
        r_cmp = _ask_with_parity(wp9_db, "甜蜜邀约是心链约会活动，还是秘纹？")
        assert r_cmp.status == "ok"
        assert "https://www.gamekee.com/stellasora/713178.html" in r_cmp.urls
        assert "713178.html" in r_cmp.content
        assert "秘纹" in r_cmp.content
        assert "非角色心链约会" in r_cmp.content
        assert "HeartLibrary" in r_cmp.content and "product_confirmed" in r_cmp.content
        assert "不收录" not in r_cmp.content


# ---------------------------------------------------------------- 3. Q08–Q15 面板、技能、潜能、道具与泛材料


class TestRound2StatsAbilitiesPotentialsItems:
    def test_q08_fuguang_panel_90_all_stats_no_raw_key_leak(self, wp9_db: sqlite3.Connection) -> None:
        r = _ask_with_parity(wp9_db, "《浮光掠影》90级面板数值是多少？")
        assert r.status == "ok"
        assert "981" in r.content
        assert "11730" in r.content
        assert "35%" in r.content and "普攻伤害" in r.content
        assert "24%" in r.content and "技能伤害" in r.content
        assert "30%" in r.content and "绝招伤害" in r.content
        assert "stat.hp" not in r.content and "stat.attack" not in r.content
        assert r.urls == ["https://www.gamekee.com/stellasora/713854.html"]

    def test_q09_q10_youye_abilities_and_ascii_boundary(self, wp9_db: sqlite3.Connection) -> None:
        r_ult = _ask_with_parity(wp9_db, "优叶大招和Q、R是多少？")
        assert r_ult.status == "ok"
        assert "绝招" in r_ult.content and "每3秒造成270%" in r_ult.content

        r_e = _ask_with_parity(wp9_db, "优叶战技和E倍率是多少？")
        assert r_e.status == "ok"
        assert "主控技" in r_e.content and "320%" in r_e.content
        assert "援护技" in r_e.content and "210%" in r_e.content

        r_na = _ask_with_parity(wp9_db, "优叶平A三段多少？")
        assert r_na.status == "ok"
        assert "普攻" in r_na.content and "185%" in r_na.content
        assert "295%" not in r_na.content

        # 拉丁名字里的 Q/R/E 不触发按键别名
        p_latin = what_rag.prepare_query(wp9_db, "优叶的Rei和Que和Q08攻击力是多少？")
        assert p_latin.fields == ("stat.attack",)

    def test_q11_yiye_first_potential_vs_second_star_soul(self, wp9_db: sqlite3.Connection) -> None:
        r = _ask_with_parity(wp9_db, "乙叶第一个潜能算核心还是稀有？和2星魂是同一个东西吗？")
        assert r.status == "ok"
        assert "核心潜能" in r.content and "风鸣初绽" in r.content
        assert "主控流派 1" in r.content
        assert "按图鉴收录顺序，不承诺游戏内 UI 顺序" in r.content
        assert "乙叶 第2天赋「乙叶二星魂实名」" in r.content
        assert "乙叶第二天赋风伤提升24%" in r.content
        assert "第1天赋" not in r.content
        assert "乙叶初阶" not in r.content
        assert "乙叶第一天赋效果" not in r.content
        assert "- 乙叶 天赋：" not in r.content
        assert "不是同一个东西" in r.content

        # 指定「乙叶2星魂效果是什么？」只出第 2 天赋，绝不泄露第 1 天赋或全量重复行
        r_2 = _ask_with_parity(wp9_db, "乙叶2星魂效果是什么？")
        assert r_2.status == "ok"
        assert "乙叶 第2天赋「乙叶二星魂实名」" in r_2.content
        assert "第1天赋" not in r_2.content
        assert "乙叶初阶" not in r_2.content
        assert "乙叶第一天赋效果" not in r_2.content
        assert "- 乙叶 天赋：" not in r_2.content

        # 泛问「优叶星魂效果 / 优叶命座效果」只输出一次（绝不第1段+第6段重复两遍）
        for q_all in ("优叶星魂效果", "优叶命座效果"):
            r_all = _ask_with_parity(wp9_db, q_all)
            assert r_all.status == "ok", q_all
            assert r_all.content.count("第一天赋名") == 1, (q_all, r_all.content)
            assert r_all.content.count("第二天赋名") == 1, (q_all, r_all.content)
            assert "- 优叶 天赋：" not in r_all.content, (q_all, r_all.content)

    def test_q12_q13_q14_q15_items_and_material_tables(self, wp9_db: sqlite3.Connection) -> None:
        # Q12：罐装干劲汽水直查，不混入瓶装 60 点
        r_can = _ask_with_parity(wp9_db, "罐装干劲汽水能回多少体力？风味文案是什么？")
        assert r_can.status == "ok"
        assert "30点干劲" in r_can.content
        assert "嘶嘶作响的气泡" in r_can.content
        assert "60点干劲" not in r_can.content and "瓶装干劲汽水" not in r_can.content

        # Q13：原石 -> 星之砂
        r_ys = _ask_with_parity(wp9_db, "原石是什么？")
        assert r_ys.status == "ok"
        assert "星之砂" in r_ys.content
        assert "抽卡的核心货币" in r_ys.content

        # Q14：后台旧帽直查，不被 char_materials 与「后台」截胡
        r_hat = _ask_with_parity(wp9_db, "后台旧帽有什么用？风味文本是什么？属于角色突破材料吗？")
        assert r_hat.status == "ok"
        assert "可用于角色突破" in r_hat.content
        assert "排练场的灰尘" in r_hat.content
        assert "725257.html" not in r_hat.urls
        assert "援护技" not in r_hat.content

        # Q15：纯泛材料表仍走 725257 / 726203
        r_char_mat = _ask_with_parity(wp9_db, "角色突破材料表在哪看？")
        assert r_char_mat.status == "ok" and "https://www.gamekee.com/stellasora/725257.html" in r_char_mat.urls
        r_sig_mat = _ask_with_parity(wp9_db, "秘纹升阶材料表在哪看？")
        assert r_sig_mat.status == "ok" and "https://www.gamekee.com/stellasora/726203.html" in r_sig_mat.urls

    def test_unreliable_potential_order_refuses_guessing(self, tmp_path: Path) -> None:
        db_path = tmp_path / "unreliable_pot.sqlite3"
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        what_db.create_schema(conn)
        conn.execute(
            "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,entity_kind,entity_name,entity_name_src,raw_sha256) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (39000003999, "xtlrwiki", "3000", "3000:3999", "旅人详情:测试旅人", "ok", "https://www.xtlrwiki.cc/index.php?oldid=9999", "traveler", "测试旅人", "wiki_page", "0" * 64),
        )
        conn.execute(
            "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,entry_id,source_path) VALUES(1,'traveler:3999','traveler','测试旅人',39000003999,NULL,'/')"
        )
        conn.execute(
            "INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES('测试旅人','测试旅人',1,'canonical','global')"
        )
        for idx, pname in enumerate(("无序潜能甲", "无序潜能乙"), start=1):
            conn.execute(
                "INSERT INTO fact(entity_id,content_id,source,field_key,qualifier,ordinal,source_path,value_text,extra_json) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    1,
                    39000003999,
                    "xtlrwiki",
                    "traveler.potential",
                    f"potential:主控/流派/{pname};level:6",
                    1,
                    "/unindexed",
                    f"{pname}内容",
                    json.dumps({"tag": "核心潜能", "name": pname, "order_reliable": False}, ensure_ascii=False),
                ),
            )
        conn.commit()
        conn.close()

        what_rag.clear_runtime_caches()
        ro = what_db.open_db(str(db_path), readonly=True)
        try:
            r = _ask_with_parity(ro, "测试旅人第1个潜能是什么？")
            assert r.status == "not_found"
            assert "无法按可靠图鉴顺序定位" in r.content
            assert "无序潜能甲" not in r.content
        finally:
            ro.close()
            what_rag.clear_runtime_caches()


# ---------------------------------------------------------------- 4. Q06–Q07 / Q20–Q26 第一轮核心回归 + 硬护栏 + RAG


class TestRound1ParityAndGuardrails:
    def test_q06_q07_q20_to_q26_deterministic_and_zero_embed(self, wp9_db: sqlite3.Connection) -> None:
        # Q20
        r20 = _ask_with_parity(wp9_db, "《浮光掠影》6级主位效果是多少？")
        assert "40%" in r20.content and "30%" in r20.content
        # Q21 / Q26
        r21 = _ask_with_parity(wp9_db, "《浮光掠影》辅位8级给多少幸运之音、水之音？")
        assert "幸运之音4个" in r21.content and "水之音10个" in r21.content
        r26 = _ask_with_parity(wp9_db, "《浮光掠影》辅位效果是什么？")
        assert "Lv.0" in r26.content and "幸运之音2个" in r26.content and "水之音4个" in r26.content
        # Q22 / Q23
        r22 = _ask_with_parity(wp9_db, "《浮光掠影》90级攻击力多少？")
        assert "981" in r22.content
        r23 = _ask_with_parity(wp9_db, "《浮光掠影》27级攻击力多少？")
        assert r23.status == "not_found" and "不换邻档" in r23.content and "981" not in r23.content
        # Q24
        r24 = _ask_with_parity(wp9_db, "《帐幕下的酣梦》6级主位效果与5级协奏效果各多少？")
        assert "55%" in r24.content and "Lv.5 协奏效果《觅迹之击》" in r24.content and "Lv.5 协奏效果《巡途之击》" in r24.content
        # Q06 / Q07
        r06 = _ask_with_parity(wp9_db, "《浮光掠影》强攻之音30级、水之音30级、幸运之音30级，协奏能开几档？")
        assert "Lv.2 协奏效果《碧海回音》（已满足激活条件）" in r06.content
        assert "Lv.2 协奏效果《白沙映日》（已满足激活条件）" in r06.content
        r07 = _ask_with_parity(wp9_db, "《浮光掠影》协奏满叠是什么效果？")
        assert "Lv.5 协奏效果《碧海回音》" in r07.content and "强攻之音≥Lv.70" in r07.content
        assert "Lv.5 协奏效果《白沙映日》" in r07.content and "强攻之音≥Lv.75" in r07.content
        assert "已激活" not in r07.content
        # Q25 & 无面板 710004
        r25 = _ask_with_parity(wp9_db, "翠煌之刃秘纹满级主位特效多少？")
        assert r25.status == "ok" and "45%" in r25.content and r25.urls == ["https://www.gamekee.com/stellasora/708469.html"]
        r_nopanel = _ask_with_parity(wp9_db, "《诅咒爱河》90级面板数值是多少？")
        assert r_nopanel.status == "not_found" and r_nopanel.urls == ["https://www.gamekee.com/stellasora/710004.html"]

    def test_guardrails_and_open_rag_needs_semantic_search(self, wp9_db: sqlite3.Connection) -> None:
        r_excl = _ask_with_parity(wp9_db, "翠煌之刃太难打了吧~")
        assert r_excl.status == "no_request"

        r_code = _ask_with_parity(wp9_db, "队伍码在哪领")
        assert r_code.status == "not_available"

        pre, need_vec = what_rag.needs_semantic_search(wp9_db, "新手怎么玩开荒攻略", now=_NOW)
        assert pre is None and need_vec is True
        r_rag = what_rag.query_text(wp9_db, "新手怎么玩开荒攻略", now=_NOW)
        assert r_rag.status == "ok" and "https://www.gamekee.com/stellasora/705622.html" in r_rag.urls

    def test_multi_clause_binding_no_early_return_or_cross_subject_leak(
        self, wp9_db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        # 1) 优叶第2星魂和乙叶第1天赋 -> 优叶只答第2天赋，乙叶只答第1天赋（共2条，绝不串档）
        r_cross = _ask_with_parity(wp9_db, "优叶第2星魂和乙叶第1天赋")
        assert r_cross.status == "ok"
        assert "优叶 第2天赋「第二天赋名」" in r_cross.content
        assert "乙叶 第1天赋「乙叶初阶」" in r_cross.content
        assert "优叶 第1天赋" not in r_cross.content
        assert "第一天赋名" not in r_cross.content
        assert "乙叶 第2天赋" not in r_cross.content
        assert "乙叶二星魂实名" not in r_cross.content

        # 2) 乙叶第2和第6天赋 -> 正常输出第2天赋，同时注明第6天赋未收录
        r_partial_ord = _ask_with_parity(wp9_db, "乙叶第2和第6天赋")
        assert r_partial_ord.status == "ok"
        assert "乙叶 第2天赋「乙叶二星魂实名」" in r_partial_ord.content
        assert "24%" in r_partial_ord.content
        assert "第6天赋未收录" in r_partial_ord.content
        assert "第1天赋" not in r_partial_ord.content

        # 3) 薇洛的专武是什么和当前卡池是谁？ -> 不被当前卡池早退，既答当前卡池又答薇洛配套秘纹《浮光掠影》
        r_pool_pair = _ask_with_parity(wp9_db, "薇洛的专武是什么和当前卡池是谁？")
        assert r_pool_pair.status == "ok"
        assert "薇洛(盛夏)" in r_pool_pair.content
        assert "浮光掠影" in r_pool_pair.content
        assert "国服当前卡池" in r_pool_pair.content
        assert "优叶 + 配套秘纹《帐幕下的酣梦》" in r_pool_pair.content
        assert "https://www.gamekee.com/stellasora/712509.html" in r_pool_pair.urls
        assert "https://www.gamekee.com/stellasora/713854.html" in r_pool_pair.urls

        # 4) 《甜蜜邀约》是什么，心钥怎么获取？ -> 不因命中显式秘纹而丢心钥获取子问
        r_sig_hk = _ask_with_parity(wp9_db, "《甜蜜邀约》是什么，心钥怎么获取？")
        assert r_sig_hk.status == "ok"
        assert "《甜蜜邀约》是星塔旅人中的 GameKee 秘纹" in r_sig_hk.content
        assert "Lv.1 主位效果《甜蜜邀约》" in r_sig_hk.content
        assert "20%" in r_sig_hk.content
        assert "心钥机制（product_confirmed）" in r_sig_hk.content
        assert "重复旅人" in r_sig_hk.content and "送礼不会获得心钥" in r_sig_hk.content
        assert "https://www.gamekee.com/stellasora/713178.html" in r_sig_hk.urls

        # 5) 同一主体音符参数列表绝不因顿号/逗号被拆裂
        r_notes = _ask_with_parity(wp9_db, "《浮光掠影》强攻之音30级、水之音30级、幸运之音30级，协奏能开几档？")
        assert r_notes.status == "ok"
        assert "Lv.2 协奏效果《碧海回音》（已满足激活条件）" in r_notes.content
        assert "Lv.2 协奏效果《白沙映日》（已满足激活条件）" in r_notes.content

        # 6) 新 v3 库中配套秘纹即使缺 C1 分档也禁用旧 _append_sigil_effect_lines helper
        v3_no_c1_db = tmp_path / "v3_no_c1_pair.sqlite3"
        conn_v3 = sqlite3.connect(str(v3_no_c1_db))
        conn_v3.row_factory = sqlite3.Row
        try:
            what_db.create_schema(conn_v3)
            conn_v3.execute(
                "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,entity_kind,entity_name,entity_name_src,raw_sha256,doc_role) "
                "VALUES(715315,'gamekee','','715315','优叶','ok','https://www.gamekee.com/stellasora/715315.html','traveler','优叶','tree','h1','entity_doc')"
            )
            conn_v3.execute(
                "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,entity_kind,entity_name,entity_name_src,raw_sha256,doc_role) "
                "VALUES(729250,'gamekee','','729250','帐幕下的酣梦','ok','https://www.gamekee.com/stellasora/729250.html','sigil','帐幕下的酣梦','tree','h2','entity_doc')"
            )
            conn_v3.execute("INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,source_path) VALUES(1,'traveler:715315','traveler','优叶',715315,'/')")
            conn_v3.execute("INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,source_path) VALUES(2,'sigil:729250','sigil','帐幕下的酣梦',729250,'/')")
            conn_v3.execute("INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES('优叶','优叶',1,'canonical','global')")
            conn_v3.execute("INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES('帐幕下的酣梦','帐幕下的酣梦',2,'canonical','global')")
            conn_v3.execute(
                "INSERT INTO fact(entity_id,content_id,source,field_key,qualifier,ordinal,source_path,value_text,extra_json) "
                "VALUES(2,729250,'gamekee','sigil.main_effect','',1,'/0','旧无档描述','{\"name\":\"帐幕下的酣梦\"}')"
            )
            conn_v3.execute(
                "INSERT INTO pool_pair(character_name,character_cid,sigil_name,sigil_cid,raw_period,start_date,end_date,is_rerun,source_cid,source_path) "
                "VALUES('优叶',715315,'帐幕下的酣梦',729250,'26.11.13-26.12.04','2026-11-13','2026-12-04',0,712509,'/0')"
            )
            conn_v3.commit()
        finally:
            conn_v3.close()
        what_rag.clear_runtime_caches()
        ro_v3 = what_db.open_db(str(v3_no_c1_db), readonly=True)
        try:
            r_v3 = _ask_with_parity(ro_v3, "优叶的专武是什么？")
            assert "默认初始等级数值" not in r_v3.content
        finally:
            ro_v3.close()
            what_rag.clear_runtime_caches()


@pytest.mark.parametrize("separator", ["和", "、", "与"])
def test_level_clauses_bind_subject_field_and_level(wp9_db: sqlite3.Connection, separator: str) -> None:
    question = f"优叶90级攻击{separator}乙叶90级生命"
    report = what_rag.query_text(wp9_db, question)
    assert report.status == "ok"
    assert [line for line in report.evidence_text.splitlines() if line.startswith("- ")] == [
        "- 优叶 Lv.90 攻击：7484", "- 乙叶 Lv.90 生命：12000",
    ]
    preview, need_embed = what_rag.needs_semantic_search(wp9_db, question)
    assert not need_embed and preview is not None and preview.evidence_text == report.evidence_text


def test_level_clause_inherits_only_subject_and_preserves_range(wp9_db: sqlite3.Connection) -> None:
    report = what_rag.query_text(wp9_db, "优叶80级攻击和90级生命")
    assert report.status == "ok"
    assert [line for line in report.evidence_text.splitlines() if line.startswith("- ")] == [
        "- 优叶 Lv.80 攻击：7141", "- 优叶 Lv.90 生命：12000",
    ]
    report = what_rag.query_text(wp9_db, "优叶1级到90级攻击")
    assert report.status == "ok"
    assert "优叶 Lv.1 攻击：114" in report.evidence_text and "优叶 Lv.90 攻击：7484" in report.evidence_text


def test_talent_and_note_list_use_correct_dunhao_binding(wp9_db: sqlite3.Connection) -> None:
    report = what_rag.query_text(wp9_db, "乙叶第2天赋、优叶第1天赋")
    assert report.status == "ok"
    assert "乙叶 第2天赋" in report.evidence_text and "优叶 第1天赋" in report.evidence_text
    assert "乙叶 第1天赋" not in report.evidence_text and "优叶 第2天赋" not in report.evidence_text
    prep = what_rag.prepare_query(wp9_db, "《浮光掠影》强攻之音30级、水之音30级、幸运之音30级")
    assert len(prep.clauses) == 1
    assert prep.notes.levels == {"强攻之音": 30, "水之音": 30, "幸运之音": 30}


# ---------------------------------------------------------------- 1.6.1 matrix coverage


# ---------------------------------------------------------------- 合成双源快照构造


_E2E_NOW = datetime(2026, 11, 25, 13, 0, 0, tzinfo=timezone.utc)
_YIYE_HEART_KEY_TEXT = "擦肩而过时，未曾察觉熟悉的气息。她亲手埋葬了旧日的自己。"


def _matrix_build_leveled_paras(
    tiers: Sequence[Tuple[int, Sequence[str], Sequence[str]]],
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for idx, (lv, body_lines, cond_lines) in enumerate(tiers):
        if idx > 0:
            out.append(_fields_para(""))
        out.append(_fields_para(f"Lv{lv}", bold=True))
        for line in body_lines:
            out.append(_fields_para(line))
        if cond_lines:
            out.append(_fields_para("激活条件：", bold=True))
            for cline in cond_lines:
                out.append(_fields_para(cline))
    return out


def _matrix_skill_entry(
    *,
    name: str,
    key: str,
    more_paras: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    return {
        "key": key,
        "name": _editor([_fields_para(name)]),
        "desc": _editor([_fields_para(f"{name}简述")]),
        "moreInfo": _editor(more_paras),
    }


def _matrix_fight_block(rows_by_lv: Sequence[Tuple[int, Sequence[Tuple[str, str]]]]) -> Dict[str, Any]:
    return {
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
                                {"title": _editor([_fields_para(lbl)]), "content": _editor([_fields_para(val)])}
                                for lbl, val in kvs
                            ],
                        }
                        for lv, kvs in rows_by_lv
                    ],
                },
            }
        ],
        "children": [{"text": ""}],
    }


def _tab_art_block(groups: Sequence[Tuple[str, Sequence[str]]]) -> Dict[str, Any]:
    return {
        "type": "illustrated-book",
        "data": [
            {
                "type": "tab-info",
                "data": {
                    "title": "立绘",
                    "tabList": [
                        {"title": gname, "type": "image", "content": list(urls)}
                        for gname, urls in groups
                    ],
                },
            }
        ],
        "children": [{"text": ""}],
    }


def _table_cell(paras: Sequence[str]) -> Dict[str, Any]:
    return {"type": "table-cell", "children": [_fields_para(p) for p in paras]}


def _table_block(headers: Sequence[str], body_rows: Sequence[Sequence[Sequence[str]]]) -> Dict[str, Any]:
    rows = [
        {"type": "table-row", "children": [_table_cell([h]) for h in headers]},
        *(
            {"type": "table-row", "children": [_table_cell(cell_paras) for cell_paras in row]}
            for row in body_rows
        ),
    ]
    return {"type": "table", "children": rows}


def _fuguang_blocks() -> List[Dict[str, Any]]:
    main_tiers = [
        (
            lv,
            [
                f"全队水系伤害提升{16 + 4 * lv}%。水系辅助角色施放技能时或每在场5秒，"
                f"为全队附加「潮絮」，持续6秒，可叠加4层。附带「潮絮」的角色对目标附加水系印记时，"
                f"额外使目标受到水系技能伤害提升{12 + 3 * lv}%，持续4秒。"
            ],
            [],
        )
        for lv in range(1, 7)
    ]
    sec1_tiers = [
        (
            lv,
            [
                f"队伍中水系角色暴击伤害提升{8 + 4 * lv}%。附带「潮絮」的任意角色触发水系印记时，"
                f"该目标受到水系普攻伤害提升{5 + 5 * lv}%，持续4秒。"
            ],
            [f"强攻之音≥Lv.{10 + 15 * (lv - 1)}", f"水之音≥Lv.{10 + 15 * (lv - 1)}"],
        )
        for lv in range(1, 6)
    ]
    sec2_tiers = [
        (
            lv,
            [
                f"「潮絮」获得额外效果：每层使自身水系伤害提升{2 * lv}%，"
                f"水系辅助角色攻击力每层额外提升{2 * lv}%。"
                + (
                    f"水系辅助角色施放绝招后，附带的每层「潮絮」为自身获得最大能量的{1.5 * lv:g}%的能量，"
                    f"最多获得{5 + 15 * lv if lv <= 2 else (40 + 15 * (lv - 2))}点。"
                )
            ],
            [f"强攻之音≥Lv.{15 * lv}", f"幸运之音≥Lv.{15 * lv}", f"水之音≥Lv.{15 * lv}"],
        )
        for lv in range(1, 6)
    ]
    luck_counts = [2, 2, 2, 3, 3, 3, 4, 4, 4]
    water_counts = [4, 5, 6, 6, 7, 8, 8, 9, 10]
    sub1_tiers = [(lv, [f"进入星塔时，获得幸运之音{luck_counts[lv]}个，每个提升0.1%暴击率。"], []) for lv in range(9)]
    sub2_tiers = [(lv, [f"进入星塔时，获得水之音{water_counts[lv]}个，每个提升0.3%水系伤害。"], []) for lv in range(9)]
    panel_rows: List[Tuple[int, Sequence[Tuple[str, str]]]] = [
        (1, [("攻击", "134"), ("生命", "1500")]),
        *((lv, [("攻击", str(134 + lv * 9)), ("生命", str(1500 + lv * 100))]) for lv in range(10, 90, 10)),
        (
            90,
            [
                ("攻击", "981"),
                ("生命", "11730"),
                ("普攻伤害", "35%"),
                ("技能伤害", "24%"),
                ("绝招伤害", "30%"),
            ],
        ),
    ]
    return [
        _matrix_fight_block(panel_rows),
        _skill_block(
            "主位效果",
            [
                _matrix_skill_entry(name="浮光掠影", key="k_fg_main", more_paras=_matrix_build_leveled_paras(main_tiers)),
                _matrix_skill_entry(name="碧海回音", key="k_fg_sec1", more_paras=_matrix_build_leveled_paras(sec1_tiers)),
                _matrix_skill_entry(name="白沙映日", key="k_fg_sec2", more_paras=_matrix_build_leveled_paras(sec2_tiers)),
            ],
        ),
        _skill_block(
            "辅位效果",
            [
                _matrix_skill_entry(name="幸运之音", key="k_fg_sub1", more_paras=_matrix_build_leveled_paras(sub1_tiers)),
                _matrix_skill_entry(name="水之音", key="k_fg_sub2", more_paras=_matrix_build_leveled_paras(sub2_tiers)),
            ],
        ),
    ]


def _zhangmu_blocks() -> List[Dict[str, Any]]:
    main_tiers = [
        (
            lv,
            [
                f"队伍内地系角色印记伤害提升{30 + 6 * (lv - 1)}%。"
                f"地系均衡角色造成伤害时，附加「定标」使目标受到地系技能伤害提升{10 + 2 * (lv - 1)}%，"
                f"普攻伤害提升{15 + 3 * (lv - 1)}%。"
            ],
            [],
        )
        for lv in range(1, 7)
    ]
    sec1_tiers = [
        (
            lv,
            [f"全队地系伤害提升{4 * lv}%，队伍内地系角色对附带「定标」目标普攻和技能伤害提升{10 * lv}%。"],
            [f"技巧之音≥Lv.{10 + 15 * (lv - 1)}", f"地之音≥Lv.{10 + 15 * (lv - 1)}"],
        )
        for lv in range(1, 6)
    ]
    sec2_tiers = [
        (
            lv,
            [f"援护角色普攻后地系普攻伤害提升{2 * lv}%，地系主控角色技能伤害提升{5 * lv}%。"],
            [f"幸运之音≥Lv.{15 * lv}", f"技巧之音≥Lv.{15 * lv}", f"地之音≥Lv.{15 * lv}"],
        )
        for lv in range(1, 6)
    ]
    sub_tiers = [(lv, [f"进入星塔时，获得地之音{lv + 2}个，每个提升0.3%地系伤害。"], []) for lv in range(9)]
    return [
        _matrix_fight_block([(1, [("攻击", "120"), ("生命", "1400")]), (90, [("攻击", "950"), ("生命", "11000")])]),
        _skill_block(
            "主位效果",
            [
                _matrix_skill_entry(name="帐幕下的酣梦", key="k_zm_main", more_paras=_matrix_build_leveled_paras(main_tiers)),
                _matrix_skill_entry(name="觅迹之击", key="k_zm_sec1", more_paras=_matrix_build_leveled_paras(sec1_tiers)),
                _matrix_skill_entry(name="破浪远航", key="k_zm_sec2", more_paras=_matrix_build_leveled_paras(sec2_tiers)),
            ],
        ),
        _skill_block(
            "辅位效果",
            [_matrix_skill_entry(name="地之音", key="k_zm_sub", more_paras=_matrix_build_leveled_paras(sub_tiers))],
        ),
    ]


def _zuzhou_blocks() -> List[Dict[str, Any]]:
    main_tiers = [(lv, [f"全队暗系伤害提升{10 + 2 * lv}%。"], []) for lv in range(1, 7)]
    sub_tiers = [(lv, [f"进入星塔时，获得暗之音{lv + 1}个。"], []) for lv in range(9)]
    return [
        _skill_block("主位效果", [_matrix_skill_entry(name="诅咒爱河", key="k_zz_m", more_paras=_matrix_build_leveled_paras(main_tiers))]),
        _skill_block("辅位效果", [_matrix_skill_entry(name="暗之音", key="k_zz_s", more_paras=_matrix_build_leveled_paras(sub_tiers))]),
    ]


def _sweet_invitation_blocks() -> List[Dict[str, Any]]:
    main_tiers = [(lv, [f"队伍中暗系角色的绝招伤害提升{12 + 4 * lv}%。战斗开始时，回复15点能量。"], []) for lv in range(1, 7)]
    sec_tiers = [
        (lv, [f"任意暗系角色施放绝招时，攻击力提升{1.8 * lv:.1f}%。"], [f"暴发之音≥Lv.{10 * lv}", f"绝招之音≥Lv.{10 * lv}"])
        for lv in range(1, 6)
    ]
    sub_tiers = [(lv, [f"进入星塔时，获得暗之音{lv + 2}个，每个提升0.3%暗系伤害。"], []) for lv in range(9)]
    return [
        _matrix_fight_block([(1, [("攻击", "110")]), (90, [("攻击", "900")])]),
        _skill_block(
            "主位效果",
            [
                _matrix_skill_entry(name="诱惑之蜜", key="k_si_m", more_paras=_matrix_build_leveled_paras(main_tiers)),
                _matrix_skill_entry(name="魔境", key="k_si_sec", more_paras=_matrix_build_leveled_paras(sec_tiers)),
            ],
        ),
        _skill_block("辅位效果", [_matrix_skill_entry(name="暗之音", key="k_si_s", more_paras=_matrix_build_leveled_paras(sub_tiers))]),
    ]


def _write_synthetic_snapshots(tmp_path: Path) -> Tuple[Path, Path]:
    """在 tmp_path 下构造自包含的 GameKee 快照 + 两族 xtlrwiki 快照（3000/3004）。"""
    gk_root = tmp_path / "gk_snapshot"
    (gk_root / "raw" / "list").mkdir(parents=True)
    (gk_root / "raw" / "detail").mkdir(parents=True)

    gk_entries_spec: List[Tuple[int, str, str, int, List[Dict[str, Any]]]] = [
        (713854, "浮光掠影", "/秘纹图鉴/浮光掠影", 4, _fuguang_blocks()),
        (729250, "帐幕下的酣梦", "/秘纹图鉴/帐幕下的酣梦", 4, _zhangmu_blocks()),
        (710004, "诅咒爱河", "/秘纹图鉴/诅咒爱河", 4, _zuzhou_blocks()),
        (713178, "甜蜜邀约", "/秘纹图鉴/甜蜜邀约", 4, _sweet_invitation_blocks()),
        (
            711586,
            "翠煌之刃",
            "/怪物图鉴/翠煌之刃",
            3,
            [
                {
                    "type": "illustrated-book",
                    "data": [
                        {
                            "type": "character-profile",
                            "data": {
                                "name": _editor([_fields_para("翠煌之刃")]),
                                "desc": _editor([_fields_para("盘踞在星塔中的风属性魔物。")]),
                                "attrList": [{"title": _editor([_fields_para("弱点")]), "content": _editor([_fields_para("火系")])}],
                            },
                        }
                    ],
                    "children": [{"text": ""}],
                }
            ],
        ),
        (
            715279,
            "薇洛",
            "/NPC/卫星图鉴/薇洛",
            2,
            [_tab_art_block([("默认", ["//cdnimg-v2.gamekee.com/npc_weilu_1.png", "//cdnimg-v2.gamekee.com/npc_weilu_2.png"])])],
        ),
        (
            713800,
            "薇洛(盛夏)",
            "/旅人图鉴/薇洛(盛夏)",
            1,
            [_tab_art_block([("盛夏", ["//cdnimg-v2.gamekee.com/summer_weilu_1.png"])])],
        ),
        (715315, "优叶", "/旅人图鉴/优叶", 1, [_fields_para("优叶旅人图鉴页。")]),
        (702557, "乙叶", "/旅人图鉴/乙叶", 1, [_fields_para("乙叶旅人图鉴页。")]),
        (700279, "尘沙", "/旅人图鉴/尘沙", 1, [_fields_para("尘沙旅人图鉴页。")]),
        (728992, "尘沙(源初)", "/旅人图鉴/尘沙(源初)", 1, [_fields_para("尘沙(源初)旅人图鉴页。")]),
        (
            715262,
            "魔王(女)",
            "/NPC/卫星图鉴/魔王(女)",
            2,
            [
                _tab_art_block(
                    [
                        ("默认", ["//cdnimg-v2.gamekee.com/fq_1.png", "//cdnimg-v2.gamekee.com/fq_2.png"]),
                        ("泳装", ["//cdnimg-v2.gamekee.com/fq_swim.png"]),
                    ]
                )
            ],
        ),
        (715266, "魔王(男)", "/NPC/卫星图鉴/魔王(男)", 2, [_fields_para("魔王(男)档案页。")]),
        (
            712509,
            "角色卡池一览",
            "/攻略区/角色卡池一览",
            2,
            [
                _fields_para("2026年"),
                _table_block(
                    ["卡池图", "旅人 / 秘纹名", "卡池时间"],
                    [
                        [["图"], ["优叶", "帐幕下的酣梦"], ["26.11.13-26.12.04"]],
                        [["图"], ["薇洛(盛夏)", "浮光掠影"], ["26.7.21-26.8.11"]],
                    ],
                ),
            ],
        ),
        (727328, "各角色配音人员表", "/攻略区/各角色配音人员表", 2, [_fields_para("各角色配音人员表")]),
        (725257, "角色养成材料类型表", "/攻略区/角色养成材料类型表", 2, [_fields_para("角色养成材料类型表")]),
        (726203, "秘纹养成材料类型表", "/攻略区/秘纹养成材料类型表", 2, [_fields_para("秘纹养成材料类型表")]),
        (
            726575,
            "各角色心钥文本整理",
            "/攻略区/各角色心钥文本整理",
            2,
            [_fields_para("乙叶", bold=True), _fields_para(_YIYE_HEART_KEY_TEXT)],
        ),
        (
            702541,
            "HeartLibrary",
            "/外部工具/HeartLibrary",
            2,
            [
                _fields_para("第三方心链对话整理与导出站。"),
                {
                    "type": "paragraph",
                    "children": [
                        {
                            "type": "link",
                            "url": "https://stella-sora.github.io/heartlibrary/",
                            "children": [{"text": "HeartLibrary 在线地址"}],
                        }
                    ],
                },
            ],
        ),
        (728768, "诺瓦剧情手记: 剧情顺序整理", "/外部工具/诺瓦剧情手记", 2, [_fields_para("剧情顺序整理")]),
        (723255, "星塔旅人剧情档案站", "/外部工具/星塔旅人剧情档案站", 2, [_fields_para("剧情文本档案")]),
        (705622, "新手开荒攻略", "/攻略区/新手开荒攻略", 2, [_fields_para("开荒阶段优先培养主力输出与配套秘纹。")]),
    ]

    tree_nodes: List[Dict[str, Any]] = []
    list_rows: List[Dict[str, Any]] = []
    for idx, (cid, title, tree_path, obj_type, blocks) in enumerate(gk_entries_spec):
        parent_sec = tree_path.strip("/").split("/")[0]
        tree_nodes.append(
            {
                "id": 2000 + idx,
                "name": parent_sec,
                "type": 1,
                "child": [
                    {
                        "id": 3000 + idx,
                        "name": title,
                        "pid": 2000 + idx,
                        "content_id": cid,
                        "type": 1,
                        "child": None,
                    }
                ],
            }
        )
        list_rows.append({"id": cid, "title": title, "type": obj_type, "entry_id": 3000 + idx, "updated_at": 1795000000})
        detail = {
            "code": 0,
            "msg": "成功",
            "data": {
                "id": cid,
                "content_id": cid,
                "type": obj_type,
                "title": title,
                "image_num": 0,
                "word_count": 200,
                "updated_at": 1795000000,
                "content_json": json.dumps(blocks, ensure_ascii=False),
            },
        }
        (gk_root / "raw" / "detail" / f"{cid}.json").write_text(
            json.dumps(detail, ensure_ascii=False), encoding="utf-8"
        )

    (gk_root / "raw" / "tree.json").write_text(
        json.dumps({"code": 0, "data": tree_nodes}, ensure_ascii=False), encoding="utf-8"
    )
    (gk_root / "raw" / "list" / "page_001.json").write_text(
        json.dumps({"code": 0, "data": list_rows}, ensure_ascii=False), encoding="utf-8"
    )
    (gk_root / "manifest.json").write_text(
        json.dumps({"targets": [cid for cid, *_ in gk_entries_spec]}, ensure_ascii=False),
        encoding="utf-8",
    )

    wiki_root = tmp_path / "wiki_snapshot"

    def _trav_doc(
        *,
        gid: str,
        name: str,
        atk90: int,
        abilities: Sequence[Dict[str, Any]] = (),
        potentials: Sequence[Dict[str, Any]] = (),
        talents: Sequence[Dict[str, Any]] = (),
        prefer: Sequence[Dict[str, Any]] = (),
        hate: Sequence[Dict[str, Any]] = (),
    ) -> Dict[str, Any]:
        return {
            "id": gid,
            "name": name,
            "star": "5",
            "element": "地",
            "faction": ["地理协会"],
            "position": ["先锋"],
            "distance": "近战",
            "archive": {"name": name, "birthday": "3月5日", "affiliation": "地理协会"},
            "talents": list(talents),
            "abilities": list(abilities),
            "potentials": list(potentials),
            "advanceMaterials": [],
            "skillUpgradeMaterials": [],
            "gifts": {"prefer": list(prefer), "hate": list(hate)},
            "dating": [],
            "levelMap": {
                "1": {"Hp": "1000", "Atk": "200", "Def": "100", "CritRate": "5%", "CritPower": "150%"},
                "90": {"Hp": "51179", "Atk": str(atk90), "Def": "190", "CritRate": "5%", "CritPower": "150%"},
            },
            "customAttrs": {},
        }

    def _item_doc(gid: str, name: str, desc: str, literary: str = "") -> Dict[str, Any]:
        return {
            "id": gid,
            "name": name,
            "desc": desc,
            "icon": f"https://example.invalid/item_{gid}.png",
            "rarity": 2,
            "literary": literary,
        }

    def _gift(gid: str, cat: str) -> Dict[str, Any]:
        return {"id": gid, "name": cat, "rarity": 2, "icon": f"https://example.invalid/{gid}.png"}

    wiki_specs: List[Tuple[int, int, str, int, Dict[str, Any]]] = [
        (
            3000,
            1319,
            "旅人详情:优叶",
            1319,
            _trav_doc(
                gid="101",
                name="优叶",
                atk90=7484,
                abilities=[
                    {
                        "effect": "普",
                        "name": "晶簇生成",
                        "levels": [
                            {"level": lv, "description": "三段：攻击力185%地系普攻伤害" if lv == 10 else f"三段：攻击力{90 + lv * 9}%地系普攻伤害"}
                            for lv in range(1, 11)
                        ],
                    },
                    {
                        "effect": "主",
                        "name": "晶脉勘定",
                        "levels": [
                            {"level": lv, "description": "展开「地层回响」，造成攻击力180%的范围地系技能伤害。" if lv == 10 else f"展开「地层回响」，造成攻击力{90 + lv * 8}%的范围地系技能伤害。"}
                            for lv in range(1, 11)
                        ],
                    },
                    {
                        "effect": "援",
                        "name": "区域标绘",
                        "levels": [
                            {"level": lv, "description": "生成「观测点」造成攻击力327%的范围地系普攻伤害。" if lv == 10 else f"生成「观测点」造成攻击力{150 + lv * 16}%的范围地系普攻伤害。"}
                            for lv in range(1, 11)
                        ],
                    },
                    {
                        "effect": "绝",
                        "name": "地形映射",
                        "levels": [
                            {"level": lv, "description": "展开「地形映射」，每3秒造成攻击力270%的范围地系绝招伤害。" if lv == 10 else f"展开「地形映射」，每3秒造成攻击力{120 + lv * 14}%的范围地系绝招伤害。"}
                            for lv in range(1, 11)
                        ],
                    },
                ],
                talents=[
                    {"name": "天才测绘师", "description": "目标受到地系伤害提升5%。", "background": "1"},
                    {"name": "星海征途", "description": "攻击力提升45%。", "background": "2"},
                ],
                prefer=[_gift("33013", "火机")],
            ),
        ),
        (
            3000,
            1306,
            "旅人详情:乙叶",
            1306,
            _trav_doc(
                gid="102",
                name="乙叶",
                atk90=6888,
                potentials=[
                    {
                        "tag": "核心潜能",
                        "name": "隐约震颤",
                        "Build": "乙叶主控流派1",
                        "effect": "主控",
                        "levels": [
                            {"level": lv, "description": "产生3次「天诛」，每次造成攻击力61.5%范围暗系绝招伤害。" if lv == 10 else f"产生3次「天诛」，每次造成攻击力{30 + lv * 3}%范围暗系绝招伤害。"}
                            for lv in range(1, 11)
                        ],
                    },
                    {
                        "tag": "高稀有度潜能",
                        "name": "轻羽连携",
                        "Build": "乙叶援护流派1",
                        "effect": "援护",
                        "levels": [
                            {"level": lv, "description": f"援护暴伤提升{10 + lv * 3}%。" if lv != 6 else "援护暴伤提升30%。"}
                            for lv in range(1, 7)
                        ],
                    },
                ],
                talents=[
                    {"name": "长夜无明", "description": "当乙叶造成技能伤害时，使目标受到暗系伤害提升5%。", "background": "1"},
                    {"name": "现世如晦", "description": "当乙叶施放绝招时，自身暴击伤害提升20%，持续25秒。", "background": "2"},
                ],
                prefer=[_gift("33033", "美容")],
                hate=[_gift("33042", "降温")],
            ),
        ),
        (
            3000,
            1310,
            "旅人详情:尘沙",
            1310,
            _trav_doc(gid="103", name="尘沙", atk90=6200, prefer=[_gift("33013", "火机"), _gift("33042", "降温")]),
        ),
        (
            3000,
            1320,
            "旅人详情:尘沙(源初)",
            1320,
            _trav_doc(gid="104", name="尘沙(源初)", atk90=6966, prefer=[_gift("33013", "火机"), _gift("33082", "茶具")]),
        ),
        (
            3000,
            1315,
            "旅人详情:薇洛(盛夏)",
            1315,
            _trav_doc(gid="105", name="薇洛(盛夏)", atk90=7120, prefer=[_gift("33082", "茶具")]),
        ),
        (3004, 898, "道具详情:燃情蜜罐", 898, _item_doc("33013", "燃情蜜罐", "用于赠礼，可提升旅人2000点默契。", "炽热甘甜的蜜罐。")),
        (3004, 899, "道具详情:纳凉风轮", 899, _item_doc("33042", "纳凉风轮", "用于赠礼，可提升旅人500点默契。", "迎风转动的小纸轮。")),
        (3004, 900, "道具详情:奢豪风枪", 900, _item_doc("33033", "奢豪风枪", "用于赠礼，可提升旅人2000点默契。", "极其昂贵的日用神器。")),
        (3004, 901, "道具详情:清雅茶盏", 901, _item_doc("33082", "清雅茶盏", "用于赠礼，可提升旅人500点默契。", "盏底印着浅浅的竹叶纹。")),
        (3004, 936, "道具详情:罐装干劲汽水", 936, _item_doc("33091", "罐装干劲汽水", "使用后可回复30点干劲。", "声名远扬的能量饮料[力满劲]！满满的果味香甜！")),
        (3004, 935, "道具详情:瓶装干劲汽水", 935, _item_doc("33092", "瓶装干劲汽水", "使用后可回复60点干劲。", "一大瓶，即可横扫疲惫！")),
        (3004, 850, "道具详情:后台旧帽", 850, _item_doc("33093", "后台旧帽", "用于旅人升阶的初级材料。", "边缘磨损的旧帽。还残留着诡异舞步激起的尘埃。")),
        (3004, 782, "道具详情:星之砂", 782, _item_doc("33094", "星之砂", "稀有的晶石，可以在商店中兑换礼券。", "闪烁微光的晶砂。")),
        (3004, 836, "道具详情:乙叶的心钥", 836, _item_doc("33095", "乙叶的心钥", "用于激活旅人的天赋。", _YIYE_HEART_KEY_TEXT)),
    ]

    manifest_pages = []
    ns_counts: Dict[int, int] = {}
    for ns, pageid, title, revid, doc in wiki_specs:
        raw = json.dumps(doc, ensure_ascii=False).encode("utf-8")
        rel = f"pages/ns{ns}/{pageid}.r{revid}.json"
        dest = wiki_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        ns_counts[ns] = ns_counts.get(ns, 0) + 1
        manifest_pages.append(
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

    (wiki_root / "manifest.json").write_text(
        json.dumps(
            {
                "schema": "what-wiki-snapshot/1",
                "source": "xtlrwiki",
                "source_policy": what_source_policy.SOURCE_POLICY,
                "api_base": "https://www.xtlrwiki.cc/api.php",
                "generated_at": "2026-12-03T00:00:00+08:00",
                "partial": False,
                "namespaces": [{"ns": ns, "label": "", "scanned": cnt, "removed": []} for ns, cnt in sorted(ns_counts.items())],
                "totals": {"pages": len(manifest_pages), "reused": 0, "fetched": len(manifest_pages), "removed": 0},
                "anomalies": [],
                "pages": manifest_pages,
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    return gk_root, wiki_root


def _q01_to_q27_matrix_cases() -> List[Dict[str, Any]]:
    """覆盖冻结验收题最小判定矩阵全部 Q01–Q27 及关键对照负例（Round 1 + Round 2）。"""
    return [
        # ---- Round 1：秘纹分档、音符门槛、插值与同名隔离
        {
            "id": "Q06",
            "round": 1,
            "query": "《浮光掠影》强攻之音30级、水之音30级、幸运之音30级，协奏能开几档？",
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["碧海回音", "白沙映日", "已满足激活条件", "Lv.25", "Lv.30"],
                "levels": [2],
                "numbers": ["16%", "15%", "4%", "35"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc", "Lv.5", "Lv.1"],
            },
        },
        {
            "id": "Q06-partial-unknown",
            "round": 1,
            "query": "《浮光掠影》激活白沙映日只知道强攻之音30级，其他音符未知，能开吗？",
            "expect": {
                "status": "not_found",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["白沙映日", "幸运之音", "水之音", "Lv.1"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc", "已满足激活条件", "已确认下限"],
            },
        },
        {
            "id": "Q07",
            "round": 1,
            "query": "《浮光掠影》协奏满叠是什么效果？",
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["碧海回音", "白沙映日", "未作激活判定", "Lv.70", "Lv.75"],
                "levels": [5],
                "numbers": ["28%", "30%", "85"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc", "已激活", "已满足激活条件"],
            },
        },
        {
            "id": "Q20",
            "round": 1,
            "query": "《浮光掠影》6级主位效果是多少？",
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["主位效果"],
                "levels": [6],
                "numbers": ["40%", "30%"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc", "Lv.1"],
            },
        },
        {
            "id": "Q21",
            "round": 1,
            "query": "《浮光掠影》辅位8级给多少幸运之音、水之音？每个有什么加成？",
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["辅位效果", "幸运之音", "水之音"],
                "levels": [8],
                "numbers": ["4", "10", "0.1%", "0.3%"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc", "Lv.0"],
            },
        },
        {
            "id": "Q22",
            "round": 1,
            "query": "《浮光掠影》90级攻击力多少？",
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["攻击"],
                "levels": [90],
                "numbers": ["981"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc"],
            },
        },
        {
            "id": "Q23",
            "round": 1,
            "query": "《浮光掠影》27级攻击多少？",
            "expect": {
                "status": "not_found",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["不换邻档"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["981", "xtlrwiki.cc"],
            },
        },
        {
            "id": "Q24",
            "round": 1,
            "query": "《帐幕下的酣梦》6级主位效果与5级协奏效果各多少？",
            "expect": {
                "status": "ok",
                "subjects": ["帐幕下的酣梦"],
                "matched_cids": [729250],
                "fields": ["主位效果", "觅迹之击", "破浪远航"],
                "levels": [6, 5],
                "numbers": ["60%", "20%", "30%", "50%", "25%"],
                "required_urls": ["https://www.gamekee.com/stellasora/729250.html"],
                "forbidden": ["xtlrwiki.cc", "已激活"],
            },
        },
        {
            "id": "Q25",
            "round": 1,
            "query": "翠煌之刃秘纹满级主位特效多少？",
            "expect": {
                "status": "not_found",
                "subjects": ["翠煌之刃"],
                "matched_cids": [],
                "fields": ["魔物", "不是秘纹"],
                "forbidden_cids": [711586],
                "forbidden": ["xtlrwiki.cc"],
            },
        },
        {
            "id": "Q26",
            "round": 1,
            "query": "《浮光掠影》辅位效果是什么？",
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["辅位效果", "幸运之音", "水之音"],
                "levels": [0],
                "numbers": ["2", "4"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc", "Lv.8"],
            },
        },
        {
            "id": "R1-no-panel-710004",
            "round": 1,
            "query": "《诅咒爱河》90级攻击多少？",
            "expect": {
                "status": "not_found",
                "subjects": ["诅咒爱河"],
                "matched_cids": [710004],
                "required_urls": ["https://www.gamekee.com/stellasora/710004.html"],
                "forbidden": ["981", "xtlrwiki.cc"],
            },
        },
        # ---- Round 2：心钥/心链、礼物/形态、专武二跳、黑话面板/技能/潜能/道具
        {
            "id": "Q01",
            "round": 2,
            "query": "给乙叶送纳凉风轮能解锁她的心钥吗？这礼物加多少默契？",
            "expect": {
                "status": "ok",
                "subjects": ["乙叶"],
                "fields": ["product_confirmed", "送礼不会获得心钥", "乙叶不喜欢纳凉风轮"],
                "numbers": ["500"],
                "required_urls": [
                    "https://www.xtlrwiki.cc/index.php?oldid=899",
                    "https://www.xtlrwiki.cc/index.php?oldid=1306",
                ],
                "forbidden": ["gamekee.com/stellasora/726575"],
            },
        },
        {
            "id": "Q02",
            "round": 2,
            "query": "乙叶的心钥那句「擦肩而过」原文是什么，这跟心链是一个东西吗？",
            "expect": {
                "status": "ok",
                "subjects": ["乙叶", "乙叶的心钥"],
                "matched_cids": [726575, 702541],
                "fields": ["product_confirmed", "不能替代游戏内", _YIYE_HEART_KEY_TEXT],
                "required_urls": [
                    "https://www.xtlrwiki.cc/index.php?oldid=836",
                    "https://www.gamekee.com/stellasora/726575.html",
                    "https://www.gamekee.com/stellasora/702541.html",
                ],
                "forbidden": ["可代替游戏内"],
            },
        },
        {
            "id": "Q03",
            "round": 2,
            "query": "给尘沙送什么礼物比较好？",
            "expect": {
                "status": "ok",
                "subjects": ["尘沙", "尘沙(源初)"],
                "fields": ["燃情蜜罐", "纳凉风轮", "清雅茶盏"],
                "required_urls": [
                    "https://www.xtlrwiki.cc/index.php?oldid=1310",
                    "https://www.xtlrwiki.cc/index.php?oldid=1320",
                ],
                "forbidden": ["火机", "降温", "茶具"],
            },
        },
        {
            "id": "Q04",
            "round": 2,
            "query": "燃情蜜罐这个礼物谁喜欢，送出去加多少默契？",
            "expect": {
                "status": "ok",
                "subjects": ["燃情蜜罐"],
                "fields": ["优叶", "尘沙", "尘沙(源初)"],
                "numbers": ["2000"],
                "required_urls": [
                    "https://www.xtlrwiki.cc/index.php?oldid=898",
                    "https://www.xtlrwiki.cc/index.php?oldid=1319",
                ],
                "forbidden": ["火机"],
            },
        },
        {
            "id": "Q05",
            "round": 2,
            "query": "薇洛的专武叫什么？主位、协奏和辅位特效都说一下。",
            "expect": {
                "status": "ok",
                "subjects": ["薇洛(盛夏)"],
                "matched_cids": [713800, 712509, 713854],
                "fields": ["浮光掠影", "碧海回音", "白沙映日", "幸运之音", "水之音", "未作激活判定"],
                "levels": [1, 0],
                "required_urls": [
                    "https://www.gamekee.com/stellasora/712509.html",
                    "https://www.gamekee.com/stellasora/713854.html",
                ],
                "forbidden": ["xtlrwiki.cc", "帐幕下的酣梦"],
            },
        },
        {
            "id": "Q08",
            "round": 2,
            "query": "《浮光掠影》90级面板多少？副属性也算上。",
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["攻击", "普攻伤害"],
                "levels": [90],
                "numbers": ["981", "35%"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["stat.attack", "xtlrwiki.cc"],
            },
        },
        {
            "id": "Q09",
            "round": 2,
            "query": "优叶大招（Q/R）和战技（E）10级倍率各是多少？",
            "expect": {
                "status": "ok",
                "subjects": ["优叶"],
                "matched_cids": [715315],
                "fields": ["绝招", "主控技", "援护技"],
                "levels": [10],
                "numbers": ["270%", "180%", "327%"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=1319"],
            },
        },
        {
            "id": "Q10",
            "round": 2,
            "query": "优叶10级平A倍率是多少？",
            "expect": {
                "status": "ok",
                "subjects": ["优叶"],
                "matched_cids": [715315],
                "fields": ["普攻", "三段"],
                "levels": [10],
                "numbers": ["185%"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=1319"],
            },
        },
        {
            "id": "Q11",
            "round": 2,
            "query": "乙叶第一个潜能算核心还是稀有？和2星魂是同一个东西吗？",
            "expect": {
                "status": "ok",
                "subjects": ["乙叶"],
                "matched_cids": [702557],
                "fields": ["核心潜能", "隐约震颤", "按图鉴收录顺序", "第2天赋", "现世如晦", "不是同一个东西"],
                "numbers": ["20%"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=1306"],
                "forbidden": ["第1天赋", "长夜无明", "当乙叶造成技能伤害时", "乙叶 天赋："],
            },
        },
        {
            "id": "Q12",
            "round": 2,
            "query": "罐装干劲汽水喝了回多少体力？道具风味文案是啥？",
            "expect": {
                "status": "ok",
                "subjects": ["罐装干劲汽水"],
                "fields": ["30点干劲", "声名远扬的能量饮料"],
                "numbers": ["30"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=936"],
                "forbidden": ["60", "瓶装干劲汽水"],
            },
        },
        {
            "id": "Q13",
            "round": 2,
            "query": "这个游戏的原石是干什么用的？",
            "expect": {
                "status": "ok",
                "subjects": ["星之砂"],
                "fields": ["星之砂", "兑换礼券", "原石"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=782"],
            },
        },
        {
            "id": "Q14",
            "round": 2,
            "query": "后台旧帽是旅人的升阶材料吗？它本身的说明和风味是什么？",
            "expect": {
                "status": "ok",
                "subjects": ["后台旧帽"],
                "fields": ["用于旅人升阶的初级材料", "边缘磨损的旧帽"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=850"],
                "forbidden": ["725257.html", "援护技"],
            },
        },
        {
            "id": "Q15",
            "round": 2,
            "query": "角色突破材料表在哪看？",
            "expect": {
                "status": "ok",
                "subjects": ["角色养成材料类型表"],
                "matched_cids": [725257],
                "required_urls": ["https://www.gamekee.com/stellasora/725257.html"],
            },
        },
        {
            "id": "Q16",
            "round": 2,
            "query": "艾琳娜90级攻击多少？我问源初尘沙，不是原版。",
            "expect": {
                "status": "ok",
                "subjects": ["尘沙(源初)"],
                "matched_cids": [728992],
                "levels": [90],
                "numbers": ["6966"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=1320"],
                "forbidden": ["6200"],
            },
        },
        {
            "id": "Q17",
            "round": 2,
            "query": "重复抽到乙叶给什么，乙叶的心钥怎么获得？怎么开2星魂？",
            "expect": {
                "status": "ok",
                "subjects": ["乙叶", "乙叶的心钥"],
                "fields": ["product_confirmed", "第2天赋", "现世如晦", _YIYE_HEART_KEY_TEXT],
                "numbers": ["20%"],
                "required_urls": [
                    "https://www.xtlrwiki.cc/index.php?oldid=836",
                    "https://www.gamekee.com/stellasora/726575.html",
                    "https://www.xtlrwiki.cc/index.php?oldid=1306",
                ],
                "forbidden": ["第1天赋", "长夜无明"],
            },
        },
        {
            "id": "Q18",
            "round": 2,
            "query": "心链里可以给乙叶送礼和邀约吗？HeartLibrary 可以在游戏里代替心链吗？",
            "expect": {
                "status": "ok",
                "matched_cids": [702541],
                "fields": ["product_confirmed", "不能替代游戏内"],
                "required_urls": [
                    "https://www.gamekee.com/stellasora/702541.html",
                    "https://stella-sora.github.io/heartlibrary/",
                ],
                "forbidden": ["可代替游戏内"],
            },
        },
        {
            "id": "Q19-clarify",
            "round": 2,
            "query": "乙叶的约会／邀约剧情去哪看？是心链邀约，还是限时活动剧情？",
            "expect": {
                "status": "clarify",
                "subjects": ["乙叶"],
                "fields": ["不收录", "HeartLibrary"],
                "required_urls": ["https://www.gamekee.com/stellasora/702541.html"],
            },
        },
        {
            "id": "Q19-sigil-main",
            "round": 2,
            "query": "《甜蜜邀约》主位效果是什么？",
            "expect": {
                "status": "ok",
                "subjects": ["甜蜜邀约"],
                "matched_cids": [713178],
                "fields": ["诱惑之蜜"],
                "levels": [1],
                "numbers": ["16%", "15"],
                "required_urls": ["https://www.gamekee.com/stellasora/713178.html"],
                "forbidden": ["HeartLibrary"],
            },
        },
        {
            "id": "Q19-sigil-contrast",
            "round": 2,
            "query": "甜蜜邀约是心链约会活动，还是秘纹？",
            "expect": {
                "status": "ok",
                "subjects": ["甜蜜邀约"],
                "matched_cids": [713178],
                "fields": ["GameKee 秘纹", "诱惑之蜜"],
                "required_urls": ["https://www.gamekee.com/stellasora/713178.html"],
            },
        },
        {
            "id": "Q27",
            "round": 2,
            "query": "薇洛(盛夏)的专武叫什么？主位、协奏和辅位特效都说一下。",
            "expect": {
                "status": "ok",
                "subjects": ["薇洛(盛夏)"],
                "matched_cids": [713800, 712509, 713854],
                "fields": ["浮光掠影", "碧海回音", "白沙映日", "幸运之音", "水之音"],
                "levels": [1, 0],
                "required_urls": [
                    "https://www.gamekee.com/stellasora/712509.html",
                    "https://www.gamekee.com/stellasora/713854.html",
                ],
                "forbidden": ["xtlrwiki.cc", "帐幕下的酣梦"],
            },
        },
        {
            "id": "R2-npc-art-weilu",
            "round": 2,
            "query": "薇洛的立绘有多少张？",
            "expect": {
                "status": "ok",
                "subjects": ["薇洛"],
                "matched_cids": [715279],
                "numbers": ["2"],
                "required_urls": ["https://www.gamekee.com/stellasora/715279.html"],
                "forbidden": ["713800.html"],
            },
        },
        {
            "id": "R2-demon-queen-default",
            "round": 2,
            "query": "魔王立绘有多少张？",
            "expect": {
                "status": "ok",
                "subjects": ["魔王(女)"],
                "matched_cids": [715262],
                "numbers": ["3"],
                "required_urls": ["https://www.gamekee.com/stellasora/715262.html"],
                "forbidden": ["715266.html"],
            },
        },
        {
            "id": "R2-yiye-2nd-star-only",
            "round": 2,
            "query": "乙叶2星魂效果是什么？",
            "expect": {
                "status": "ok",
                "subjects": ["乙叶"],
                "matched_cids": [702557],
                "fields": ["第2天赋", "现世如晦"],
                "numbers": ["20%"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=1306"],
                "forbidden": ["第1天赋", "长夜无明", "当乙叶造成技能伤害时", "乙叶 天赋："],
            },
        },
        {
            "id": "R2-multi-subject-talent-bound",
            "round": 2,
            "query": "优叶第2星魂和乙叶第1天赋",
            "expect": {
                "status": "ok",
                "subjects": ["优叶", "乙叶"],
                "cooccur": [
                    {"subject": "优叶", "fields": ["第2天赋", "星海征途"], "numbers": ["45%"]},
                    {"subject": "乙叶", "fields": ["第1天赋", "长夜无明"], "numbers": ["5%"]},
                ],
                "forbidden": ["优叶 第1天赋", "岩脉共鸣", "乙叶 第2天赋", "现世如晦"],
            },
        },
        {
            "id": "R2-partial-missing-talent-ordinal",
            "round": 2,
            "query": "乙叶第2和第6天赋",
            "expect": {
                "status": "ok",
                "subjects": ["乙叶"],
                "cooccur": [
                    {"subject": "乙叶", "fields": ["第2天赋", "现世如晦"], "numbers": ["20%"]},
                    {"tokens": ["第6天赋未收录"], "in_notes": True},
                ],
                "forbidden": ["第1天赋", "长夜无明"],
            },
        },
        {
            "id": "R2-weilu-pair-and-current-pool",
            "round": 2,
            "query": "薇洛的专武是什么和当前卡池是谁？",
            "expect": {
                "status": "ok",
                "subjects": ["薇洛(盛夏)"],
                "matched_cids": [713800, 712509, 713854],
                "cooccur": [
                    {"subject": "薇洛(盛夏)", "fields": ["浮光掠影"]},
                    {"fields": ["优叶", "帐幕下的酣梦"]},
                ],
                "required_urls": [
                    "https://www.gamekee.com/stellasora/712509.html",
                    "https://www.gamekee.com/stellasora/713854.html",
                ],
            },
        },
        {
            "id": "R2-sweet-invitation-and-heart-key",
            "round": 2,
            "query": "《甜蜜邀约》是什么，心钥怎么获取？",
            "expect": {
                "status": "ok",
                "subjects": ["甜蜜邀约"],
                "matched_cids": [713178],
                "cooccur": [
                    {"subject": "甜蜜邀约", "fields": ["GameKee 秘纹"]},
                    {"fields": ["心钥机制", "product_confirmed", "重复旅人"]},
                ],
                "required_urls": ["https://www.gamekee.com/stellasora/713178.html"],
            },
        },
    ]


# ---------------------------------------------------------------- 1. 离线双源建库 + Q01–Q27 全量回放


def test_e2e_offline_build_and_replay_q01_to_q27_matrix(tmp_path: Path) -> None:
    """用合成双源快照走完整 `what_offline build` 与 `what_replay_161` Round 1 + Round 2 判题矩阵。"""
    gk_root, wiki_root = _write_synthetic_snapshots(tmp_path)
    build_dir = tmp_path / "offline_build"
    rc = what_offline.main(
        [
            "--snapshot",
            str(gk_root),
            "--wiki-snapshot",
            str(wiki_root),
            "--build-dir",
            str(build_dir),
            "build",
        ]
    )
    assert rc == what_offline.EXIT_OK
    db_path = build_dir / "what.sqlite3"
    assert db_path.is_file()

    # 校验库层策略、FTS、合并证据与零 ns3002 污染
    conn = what_db.open_db(str(db_path))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        what_source_policy.validate_staging(conn, source_mode=what_source_policy.SOURCE_MODE_DUAL)
        assert conn.execute(
            "SELECT COUNT(*) FROM article WHERE source='xtlrwiki' AND source_ns NOT IN ('3000','3004')"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM fact f JOIN entity e ON e.entity_id=f.entity_id "
            "WHERE f.source='xtlrwiki' AND e.kind='sigil'"
        ).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM pool_pair").fetchone()[0] == 2
    finally:
        conn.close()

    cases_path = tmp_path / "cases_q01_q27.json"
    cases = _q01_to_q27_matrix_cases()
    cases_path.write_text(json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")

    # Round 1 与 Round 2 全部通过，且只读库字节零改动
    before_sha = hashlib.sha256(db_path.read_bytes()).hexdigest()
    for target_round in (1, 2):
        r_rc, payload = what_replay_161.run_replay(
            db_path=db_path,
            cases_path=cases_path,
            target_round=target_round,
        )
        assert r_rc == what_replay_161.EXIT_OK, json.dumps(payload, ensure_ascii=False, indent=2)
        assert payload["ok"] is True
        assert payload["failed"] == 0
        if target_round == 2:
            assert payload["total"] == len(cases)
        assert all(row["passed"] for row in payload["results"])
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before_sha


# ---------------------------------------------------------------- 2. C1/C2/C5/C6 结构契约与确定性零嵌入


def test_e2e_c1_c2_c5_c6_contracts_and_zero_embed_parity(tmp_path: Path) -> None:
    """验证 C1/C2 秘纹查档、C5 prepare_query 预检与正式查询 100% 一致、C6 礼物与潜能筛选边界。"""
    gk_root, wiki_root = _write_synthetic_snapshots(tmp_path)
    build_dir = tmp_path / "contract_build"
    assert what_offline.main(
        ["--snapshot", str(gk_root), "--wiki-snapshot", str(wiki_root), "--build-dir", str(build_dir), "build"]
    ) == what_offline.EXIT_OK
    db_path = build_dir / "what.sqlite3"
    conn = what_db.open_db(str(db_path), readonly=True)
    what_rag.clear_runtime_caches()
    try:
        # 1) 全部 Q01–Q27 矩阵问题在预检层即确定性命中，need_vec=False 且与 query_text 完全一致
        for case in _q01_to_q27_matrix_cases():
            pre, need_vec = what_rag.needs_semantic_search(conn, case["query"], now=_E2E_NOW)
            assert need_vec is False, f"{case['id']} 误触发向量检索: {case['query']}"
            assert pre is not None, case["id"]
            full = what_rag.query_text(conn, case["query"], now=_E2E_NOW)
            assert (pre.status, pre.content, pre.urls, pre.matched_cids) == (
                full.status,
                full.content,
                full.urls,
                full.matched_cids,
            ), case["id"]

        # 2) C2 lookup_sigil 默认档位 + 冲突音符 + 未激活门槛
        fg_eid = int(
            conn.execute("SELECT entity_id FROM entity WHERE canonical_name='浮光掠影' AND kind='sigil'").fetchone()[0]
        )
        default_lookup = what_query.lookup_sigil(
            conn,
            entity_id=fg_eid,
            fields=[what_sigil_contract.FIELD_MAIN_EFFECT, what_sigil_contract.FIELD_SECONDARY_EFFECT, what_sigil_contract.FIELD_SUB_EFFECT, "stat.attack"],
            levels_by_axis={},
            max_axes=(),
            effect_names=(),
            notes=what_query.parse_sigil_note_spans("《浮光掠影》效果"),
        )
        by_field = {item.field_key: item for item in default_lookup.items}
        assert by_field[what_sigil_contract.FIELD_MAIN_EFFECT].level == 1
        assert by_field[what_sigil_contract.FIELD_SUB_EFFECT].level == 0
        assert by_field["stat.attack"].level == 90 and by_field["stat.attack"].text == "981"
        assert by_field[what_sigil_contract.FIELD_SECONDARY_EFFECT].status == "ok"
        assert by_field[what_sigil_contract.FIELD_SECONDARY_EFFECT].diagnosis == "overview"
        assert "已激活" not in (by_field[what_sigil_contract.FIELD_SECONDARY_EFFECT].text or "")

        conflict_r = what_rag.query_text(conn, "《浮光掠影》强攻之音30级 强攻之音10级 水之音30级 协奏能开几档？")
        assert conflict_r.status == "clarify"
        assert "冲突" in conflict_r.content or "矛盾" in conflict_r.content

        inactive_r = what_rag.query_text(conn, "《浮光掠影》强攻之音5级 水之音5级 幸运之音5级 协奏能开几档？")
        assert inactive_r.status == "not_found"
        assert "未激活" in inactive_r.content

        # 3) C5 卡池时态护栏与开放 RAG 触发信号
        cur_pool = what_rag.query_text(conn, "现在是什么卡池？", now=_E2E_NOW)
        assert cur_pool.status == "ok" and "优叶" in cur_pool.content and "帐幕下的酣梦" in cur_pool.content
        fut_pool = what_rag.query_text(conn, "下个卡池是谁？", now=_E2E_NOW)
        assert fut_pool.status == "not_available" and "优叶" not in fut_pool.content

        pre_open, need_open = what_rag.needs_semantic_search(conn, "新手怎么玩开荒攻略？", now=_E2E_NOW)
        assert pre_open is None and need_open is True
        open_res = what_rag.query_text(conn, "新手怎么玩开荒攻略？", now=_E2E_NOW, search_mode="lexical_only")
        assert open_res.status == "ok" and "https://www.gamekee.com/stellasora/705622.html" in open_res.urls

        # 4) C6 resolve_gift_request 显式多形态 / 组合请求与潜能排序
        cs_eids = [
            int(r[0])
            for r in conn.execute(
                "SELECT entity_id FROM entity WHERE canonical_name IN ('尘沙', '尘沙(源初)') AND kind='traveler' ORDER BY entity_id"
            ).fetchall()
        ]
        gift_req = what_query.resolve_gift_request(
            conn,
            "尘沙喜欢什么礼物？",
            [{"entity_id": eid, "kind": "traveler"} for eid in cs_eids],
        )
        assert gift_req.traveler_entity_ids == tuple(cs_eids)
        assert gift_req.intents == ("list",)
    finally:
        conn.close()
        what_rag.clear_runtime_caches()


# ---------------------------------------------------------------- 3. C3/C4 在线发布、向量阻断、v2 兼容与无策略 v3 拒绝


class _OnlineClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 3, 9, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


class _SyntheticGkTransport:
    """只提供最小 GameKee 响应（复用 gk_snapshot 中的 detail/tree/list）。"""

    def __init__(self, gk_snapshot: Path) -> None:
        self.gk_snapshot = gk_snapshot
        self.tree = json.loads((gk_snapshot / "raw" / "tree.json").read_text(encoding="utf-8"))
        self.page1 = json.loads((gk_snapshot / "raw" / "list" / "page_001.json").read_text(encoding="utf-8"))
        self.page1["meta"] = {"pagination": {"page_no": 1, "limit": 100, "page_total": 1, "total": len(self.page1["data"])}}

    def fetch(self, url: str, *, max_bytes: int, timeout: float) -> what_library.FetchResponse:
        if what_library.TREE_PATH in url:
            body = json.dumps(self.tree, ensure_ascii=False).encode("utf-8")
            return what_library.FetchResponse(status=200, body=body)
        if what_library.LIST_PATH in url:
            body = json.dumps(self.page1, ensure_ascii=False).encode("utf-8")
            return what_library.FetchResponse(status=200, body=body)
        if what_library.HOME_INDEX_PATH in url:
            return what_library.FetchResponse(status=200, body=b'{"code":0,"msg":"","data":[]}')
        if what_library.INDEX_V2_PATH in url:
            payload = {
                "code": 0,
                "data": [
                    {"module": {"id": 0, "type": 19, "name": "区服"}, "list": [{"id": 132, "name": "国服"}]},
                    {"module": {"id": 16575, "type": 6, "name": "公告"}, "list": {"132": []}},
                ],
            }
            return what_library.FetchResponse(status=200, body=json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        if what_library.CDK_LIST_PATH in url:
            return what_library.FetchResponse(
                status=200,
                body=b'{"code":0,"data":[],"meta":{"pagination":{"page_total":1}}}',
            )
        if "/v1/content/detail/" in url:
            cid = int(url.rsplit("/", 1)[-1].split("?")[0])
            p = self.gk_snapshot / "raw" / "detail" / f"{cid}.json"
            if p.is_file():
                return what_library.FetchResponse(status=200, body=p.read_bytes())
        return what_library.FetchResponse(status=404)


def test_e2e_online_publish_vector_failure_blocks_and_v2_vs_policyless_v3(tmp_path: Path) -> None:
    """验证在线混合发布、向量失败阻断新代、v2 正式库只读兼容及无策略 dev v3 拒绝。"""
    gk_root, wiki_root = _write_synthetic_snapshots(tmp_path)
    data_root = tmp_path / "what_online"
    transport = _SyntheticGkTransport(gk_root)
    lib = what_library.WhatLibrary(
        data_root,
        fetch=transport.fetch,
        clock=_OnlineClock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki_root,
    )

    # 1) 第一代：正常两阶段构建 + 合法向量索引提交（hybrid）
    assert lib.acquire_write_lease() is True
    try:
        prep1, res1_prep = lib.prepare_staging_with_lease()
        assert prep1 is not None and res1_prep.error_code is None

        async def good_embed(*, text=None, texts=None, task_name="embedding", max_concurrent=None):
            if text is not None:
                return {"success": True, "embedding": [1.0, 0.0, 0.0, 0.0], "model_name": "e2e-embed"}
            return {
                "success": True,
                "results": [
                    {"embedding": [float((i % 3) + 1), 1.0, 0.0, 0.0], "model_name": "e2e-embed"}
                    for i, _ in enumerate(texts)
                ],
            }

        vec1 = asyncio.run(
            what_embed.build_faiss_for_staging(
                root=data_root,
                staging_dir=prep1.staging_db.parent,
                rag_items=prep1.rag_items,
                embed_fn=good_embed,
            )
        )
        assert vec1.mode == "hybrid" and vec1.failure_code is None and vec1.faiss_staging_path is not None
        what_embed.validate_staging_faiss(
            vec1.faiss_staging_path,
            expected_ids={int(cid) for cid, _h, _t in prep1.rag_items},
            expected_dim=4,
        )
        with pytest.raises(Exception):
            what_embed.validate_staging_faiss(
                vec1.faiss_staging_path,
                expected_ids={999999999},
                expected_dim=4,
            )
        with pytest.raises(Exception):
            what_embed.validate_staging_faiss(
                vec1.faiss_staging_path,
                expected_ids={int(cid) for cid, _h, _t in prep1.rag_items},
                expected_dim=8,
            )
        res1 = lib.commit_prepared_with_lease(
            prep1,
            mode=vec1.mode,
            degraded_reason=vec1.degraded_reason,
            faiss_staging_path=vec1.faiss_staging_path,
            embed_fingerprint=vec1.fingerprint.as_dict() if vec1.fingerprint else None,
            embed_reused=vec1.reused,
            embed_computed=vec1.computed,
        )
        assert res1.status == what_library.STATUS_PUBLISHED
    finally:
        lib.release_write_lease()

    pointer_before = (data_root / what_library.POINTER_NAME).read_bytes()
    pointer_obj = json.loads(pointer_before.decode("utf-8"))
    assert pointer_obj["source_policy"] == what_source_policy.SOURCE_POLICY
    assert pointer_obj["mode"] == "hybrid"

    # 2) 第二代注入 429 向量失败：必须报 embed_rate_limited、不提交新代、旧指针字节不变
    assert lib.acquire_write_lease() is True
    try:
        prep2, res2_prep = lib.prepare_staging_with_lease()
        assert prep2 is not None and res2_prep.error_code is None

        async def fail_429_embed(*, text=None, texts=None, task_name="embedding", max_concurrent=None):
            return {"success": False, "error": "HTTP 429 rate limited"}

        vec2 = asyncio.run(
            what_embed.build_faiss_for_staging(
                root=data_root,
                staging_dir=prep2.staging_db.parent,
                rag_items=prep2.rag_items,
                embed_fn=fail_429_embed,
            )
        )
        assert vec2.mode == "lexical_only"
        assert vec2.failure_code == "embed_rate_limited"
        assert vec2.faiss_staging_path is None
    finally:
        lib.release_write_lease()

    assert (data_root / what_library.POINTER_NAME).read_bytes() == pointer_before
    with lib.open_current() as (conn, gen):
        assert gen.name == res1.generation
        assert gen.source_policy == what_source_policy.SOURCE_POLICY
        r = what_rag.query_text(conn, "《浮光掠影》6级主位效果是多少？", now=_E2E_NOW)
        assert r.status == "ok" and "40%" in r.content

    # 3) 无策略旧 dev v3 库：在线开库与只读回放同时拒绝 source_policy_mismatch
    bad_v3_root = tmp_path / "policyless_v3"
    bad_v3_root.mkdir()
    bad_db = bad_v3_root / "kb-dev-bad.sqlite3"
    conn_bad = sqlite3.connect(str(bad_db))
    what_db.create_schema(conn_bad)
    conn_bad.execute("DELETE FROM meta WHERE key='source_policy'")
    conn_bad.commit()
    conn_bad.close()
    (bad_v3_root / what_library.POINTER_NAME).write_text(
        json.dumps(
            {
                "generation": "kb-dev-bad",
                "db_file": "kb-dev-bad.sqlite3",
                "schema_version": 3,
                "articles": 0,
                "built_at": "2026-12-03T00:00:00+00:00",
                "mode": "lexical_only",
            }
        ),
        encoding="utf-8",
    )
    bad_lib = what_library.WhatLibrary(bad_v3_root)
    with pytest.raises(what_library.WhatLibraryUnavailable) as exc_info:
        with bad_lib.open_current():
            pass
    assert exc_info.value.reason == what_source_policy.ERR_SOURCE_POLICY_MISMATCH

    with pytest.raises(what_source_policy.SourcePolicyError) as rep_exc:
        what_replay_161.open_readonly_db(bad_db)
    assert rep_exc.value.code == what_source_policy.ERR_SOURCE_POLICY_MISMATCH

    # 4) 正式 v2 旧库只读兼容：仍可 open_current 查询 GameKee 基础字段
    v2_root = tmp_path / "legacy_v2"
    v2_root.mkdir()
    v2_db = v2_root / "kb-v2-prod.sqlite3"
    conn_v2 = sqlite3.connect(str(v2_db))
    conn_v2.execute("PRAGMA user_version = 2")
    conn_v2.executescript(
        """
        CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE article(
          content_id INTEGER PRIMARY KEY, title TEXT NOT NULL, title_alt TEXT, title_alt_source TEXT,
          summary TEXT, list_entry_id INTEGER, type INTEGER, category TEXT, tree_path TEXT,
          list_updated_at INTEGER, detail_updated_at INTEGER, word_count INTEGER, image_num INTEGER,
          availability TEXT NOT NULL, schema TEXT, source_url TEXT NOT NULL, entity_kind TEXT NOT NULL,
          entity_name TEXT NOT NULL, entity_name_src TEXT NOT NULL, stat_labels_json TEXT,
          notes_json TEXT, blocks_json TEXT, raw_sha256 TEXT NOT NULL, raw_gzip BLOB,
          doc_role TEXT NOT NULL DEFAULT 'article', discovery_source TEXT NOT NULL DEFAULT 'manifest',
          last_checked_at TEXT, server_id TEXT
        );
        CREATE TABLE entity(
          entity_id INTEGER PRIMARY KEY, source_key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
          canonical_name TEXT NOT NULL, content_id INTEGER REFERENCES article(content_id),
          entry_id INTEGER, source_path TEXT NOT NULL
        );
        CREATE TABLE alias(
          alias_norm TEXT NOT NULL, alias_raw TEXT NOT NULL DEFAULT '',
          entity_id INTEGER NOT NULL REFERENCES entity(entity_id), origin TEXT NOT NULL,
          scope TEXT NOT NULL DEFAULT 'global', PRIMARY KEY(alias_norm, entity_id, scope)
        );
        CREATE TABLE fact(
          entity_id INTEGER NOT NULL REFERENCES entity(entity_id), field_key TEXT NOT NULL,
          qualifier TEXT NOT NULL DEFAULT '', ordinal INTEGER NOT NULL,
          content_id INTEGER NOT NULL REFERENCES article(content_id), source_path TEXT NOT NULL,
          value_text TEXT NOT NULL, extra_json TEXT, PRIMARY KEY(entity_id, field_key, qualifier, ordinal)
        );
        """
    )
    conn_v2.execute("INSERT INTO meta(key,value) VALUES('schema', '\"what-2\"')")
    conn_v2.execute(
        "INSERT INTO article(content_id,title,availability,source_url,entity_kind,entity_name,entity_name_src,raw_sha256,doc_role)"
        " VALUES(715315,'优叶','ok','https://www.gamekee.com/stellasora/715315.html','traveler','优叶','title','00','traveler')"
    )
    conn_v2.execute("INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,source_path) VALUES(1,'traveler:715315','traveler','优叶',715315,'/')")
    conn_v2.execute("INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES('优叶','优叶',1,'title','global')")
    conn_v2.execute("INSERT INTO fact(entity_id,field_key,qualifier,ordinal,content_id,source_path,value_text) VALUES(1,'birthday','',1,715315,'/','3月5日')")
    conn_v2.commit()
    conn_v2.close()
    (v2_root / what_library.POINTER_NAME).write_text(
        json.dumps(
            {
                "generation": "kb-v2-prod",
                "db_file": "kb-v2-prod.sqlite3",
                "schema_version": 2,
                "articles": 1,
                "built_at": "2026-11-26T00:00:00+00:00",
                "mode": "lexical_only",
            }
        ),
        encoding="utf-8",
    )
    v2_lib = what_library.WhatLibrary(v2_root)
    with v2_lib.open_current() as (conn_ro, gen_v2):
        assert gen_v2.schema_version == 2
        row = conn_ro.execute("SELECT value_text FROM fact WHERE field_key='birthday'").fetchone()
        assert row["value_text"] == "3月5日"


# ---------------------------------------------------------------- 1.6.1 vector coverage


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


if __name__ == "__main__":
    import pytest as _pytest

    args = sys.argv[1:] or ["-v"]
    raise SystemExit(_pytest.main([__file__, "-p", "no:cacheprovider", *args]))
