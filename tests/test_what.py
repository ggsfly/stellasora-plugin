#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stellasora_what 全链路离线验收：分代读写、离线解析/建库/查询、混合检索与 TQ1–TQ12。

合并自 test_what_library.py / test_what_offline.py / test_what_rag.py，统一 fixture 与
真实快照解析缓存。全部测试零联网：分代读写用系统临时目录 + 注入的假 HTTP；离线解析与
混合检索只读 `.zcode/what-research/20261125-full` 快照，并各自建独立临时 SQLite。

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
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from unittest import mock
import asyncio
import copy
import email.utils
import json
import math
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
        self.assertEqual(report.error_code, "build_failed")
        self.assertEqual(self.pointer()["generation"], first.generation)
        self.assertEqual(self.generations(), [f"{first.generation}.sqlite3"])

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
        obj = what_parse.parse_raw_dir_entry(tjmeta_payload(2, page_title="琥珀"))
        self.assertEqual(obj.schema, what_parse.SCHEMA_TJMETA)
        self.assertEqual(obj.status, what_parse.STATUS_OK)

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
        r = self.q(case["intent"])
        self.assertEqual([c.content_id for c in r.candidates], [709299])
        self.assertEqual([c.source_path for c in r.candidates], ["/3/data/0/data/skillList/1/desc"])
        self.assertIn(case["expected"]["text"], r.candidates[0].value)
        same_entry = [x for x in r.rejected if x.get("reason") == "condition_not_in_same_entry"]
        self.assertGreaterEqual(len(same_entry), 5, "另 5 条异构属性必须因“不同条”被剔除")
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
        # 秘纹 晴之花 展开全部主位与辅位效果及激活条件
        r = self.ask("晴之花特效是啥")
        self.assertEqual(r.status, "ok")
        self.assertIn("主位效果1", r.content)
        self.assertIn("辅位效果1", r.content)
        self.assertIn("714365.html", r.content)
        # 晴之花特效（含技能名与激活条件分隔、初始等级说明）
        self.assertIn("主位效果1《晴之花》", r.content)
        self.assertIn("绝招之音 ≥Lv.10、水之音 ≥Lv.10", r.content)

        # 优叶的专武与秘纹特效（含技能名、无「不是秘纹」矛盾警告、无英文 birthday）
        r_pair = self.ask("优叶的专武和秘纹特效是什么")
        self.assertEqual(r_pair.status, "ok")
        self.assertIn("《帐幕下的酣梦》", r_pair.content)
        self.assertIn("主位效果2《觅迹之击》", r_pair.content)
        self.assertIn("技巧之音 ≥Lv.10、地之音 ≥Lv.10", r_pair.content)
        self.assertNotIn("不是秘纹", r_pair.content)

        r_sig = self.ask("优叶的秘纹特效是什么")
        self.assertEqual(r_sig.status, "ok")
        self.assertIn("《帐幕下的酣梦》", r_sig.content)
        self.assertNotIn("不是秘纹", r_sig.content)

        # 优叶一命与生日字段中文化 + 东八区截至时间
        for tq in ("优叶一命什么效果", "优叶命座效果", "优叶星魂效果", "优叶天赋效果"):
            r_tal = self.ask(tq)
            self.assertEqual(r_tal.status, "ok", tq)
            self.assertIn("第1天赋", r_tal.content, tq)
            self.assertNotIn("不是秘纹", r_tal.content, tq)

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

            async def embed_m1(*, text=None, texts=None, task_name="embedding"):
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

            async def embed_m1_reuse(*, text=None, texts=None, task_name="embedding"):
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
            async def embed_other_model(*, text=None, texts=None, task_name="embedding"):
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
            async def embed_m1_q2(*, text=None, texts=None, task_name="embedding"):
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
            async def embed_zero(*, text=None, texts=None, task_name="embedding"):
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
            async def embed_batch_missing_model(*, text=None, texts=None, task_name="embedding"):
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
                async def embed_bad_types(*, text=None, texts=None, task_name="embedding", _bv=bad_vec):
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

    async def _embed(self, *, text=None, texts=None, task_name="embedding"):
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
