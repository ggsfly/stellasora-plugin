#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/what_wiki_collect.py 的单元测试：假 HTTP、小样本、临时目录，零联网。

覆盖：多字段 continue 续页透传、断点续抓、同修订不拉正文、撤页对账、缺页、重复项、
429 限流（Retry-After 重试与用尽）、续页标记失效重扫、中断不损坏已完成快照、
同一快照离线重放、以及「不返回可误用的部分成功」。

运行：
    F:/MaiBot/.venv/Scripts/python.exe -X utf8 -B -m pytest -p no:cacheprovider tests/test_wiki_collect.py -q
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import json
import sys
import tempfile
import unittest
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import what_wiki_collect as collect  # noqa: E402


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
    """三族小样本：数量刻意与线上观察基线无关，只求形状一致。"""
    counts = counts or {3000: 3, 3002: 4, 3004: 5}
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


class CollectorTestCase(unittest.TestCase):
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


class TestContinuePagination(CollectorTestCase):
    def test_multi_field_continue_is_passed_through_until_exhausted(self) -> None:
        """清单/修订的续页对象整份透传（apcontinue/gapcontinue 与 continue 同名键共存）。"""
        fake = FakeWiki(build_catalog({3000: 5, 3002: 4, 3004: 6}), max_batch=2)
        report = make_collector(self.root, fake).collect()

        self.assertTrue(report.published)
        self.assertEqual(report.totals["pages"], 15)
        listed = [call for call in fake.calls if call["kind"] == "listing"]
        # 5 页按 2 页一批：3 次请求（2+2+1）。
        self.assertEqual(len([c for c in listed if c["params"]["apnamespace"] == "3000"]), 3)
        # 第二次起必须带上第一页返回的续页标记，而不是自己猜的 offset。
        second = listed[1]
        self.assertIn("apcontinue", second["params"])
        self.assertEqual(second["params"]["continue"], "-||")
        # 续页透传没把 formatversion 弄丢。
        self.assertEqual(second["params"]["formatversion"], "2")

    def test_continue_exhaustion_stops_requests(self) -> None:
        report = self.run_collect()
        self.assertTrue(report.published)
        # 三族各 1 次清单 + 1 次修订，样本量小于 500 时不该有第二次续页。
        self.assertEqual(self.fake.count("listing"), 3)
        self.assertEqual(self.fake.count("revision"), 3)

    def test_stale_continue_token_triggers_one_rescan(self) -> None:
        """标记失效时 MediaWiki 从头发：表现为 pageid 重复，必须重扫一次而不是静默截断。"""
        fake = FakeWiki(build_catalog({3000: 5, 3002: 4, 3004: 6}), max_batch=2)
        # 三族的清单扫描各失效一次（复扫恢复正常），验证重扫把完整清单拿了回来。
        fake.stale = {("listing", 3000), ("listing", 3002), ("listing", 3004)}
        report = make_collector(self.root, fake).collect()

        self.assertTrue(report.published)
        self.assertEqual(report.rescans, 3)
        codes = {item["code"] for item in report.anomalies}
        self.assertIn("continue_token_invalid", codes)
        self.assertEqual(report.totals["pages"], 15)
        # 重扫后仍是一份完整、无重复的清单。
        pageids = [page["pageid"] for page in self.manifest()["pages"]]
        self.assertEqual(len(pageids), len(set(pageids)))
        expected = {page["pageid"] for ns in (3000, 3002, 3004) for page in fake.catalog[ns]}
        self.assertEqual(set(pageids), expected)

    def test_persistently_stale_token_fails_the_run(self) -> None:
        """重扫后标记还是失效：整轮失败，不交半份清单。"""
        fake = FakeWiki(build_catalog({3000: 5, 3002: 4, 3004: 6}), max_batch=2)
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


class TestResumeAndReuse(CollectorTestCase):
    def test_same_revision_does_not_refetch_body(self) -> None:
        self.run_collect()
        first_content = self.fake.count("content")
        self.assertEqual(first_content, 3)  # 三族各一批

        second = make_collector(self.root, self.fake)
        report = second.collect()

        self.assertTrue(report.published)
        self.assertEqual(report.totals["fetched"], 0)
        self.assertEqual(report.totals["reused"], 12)
        # 关键：第二轮没有任何正文请求。
        self.assertEqual(self.fake.count("content"), first_content)
        self.assertEqual(report.requests_by_kind.get("content", 0), 0)

    def test_changed_revision_refetches_only_that_page(self) -> None:
        self.run_collect()
        before = self.fake.count("content")
        self.fake.bump(3002, 104, revid=9999, timestamp="2026-11-01T00:00:00Z")

        report = make_collector(self.root, self.fake).collect()

        self.assertTrue(report.published)
        self.assertEqual(report.totals["fetched"], 1)
        self.assertEqual(self.fake.count("content"), before + 1)
        self.assertEqual(self.fake.content_pageids()[-1], 104)
        changed = [page for page in self.manifest()["pages"] if page["pageid"] == 104][0]
        self.assertEqual(changed["revid"], 9999)
        codes = {item["code"] for item in report.anomalies}
        self.assertIn("revision_changed", codes)

    def test_interrupted_run_keeps_previous_snapshot_and_resumes(self) -> None:
        """抓正文中途失败：上一代清单原封不动，断点留下，重跑只补没抓到的页。"""
        self.run_collect()
        previous = self.manifest()

        # 三族各改一页修订号，让本轮必须重抓三批；再让第 2 个正文请求炸掉。
        self.fake.bump(3000, 101, revid=5001, timestamp="2026-11-02T00:00:00Z")
        self.fake.bump(3002, 104, revid=5002, timestamp="2026-11-02T00:00:00Z")
        self.fake.bump(3004, 108, revid=5003, timestamp="2026-11-02T00:00:00Z")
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

        # 重跑：中断前已抓到的页不再请求，只补剩下两批。
        already = len(self.fake.content_pageids())
        report = make_collector(self.root, self.fake).collect()
        self.assertTrue(report.published)
        self.assertTrue(report.resumed)
        self.assertEqual(report.totals["fetched"], 2)
        refetched = self.fake.content_pageids()[already:]
        self.assertNotIn(101, refetched)
        self.assertIn(104, refetched)
        self.assertIn(108, refetched)
        # 跑完后断点清掉，清单是新的完整代。
        self.assertFalse(checkpoint_path.exists())
        manifest = self.manifest()
        self.assertEqual(len(manifest["pages"]), 12)
        revids = {page["pageid"]: page["revid"] for page in manifest["pages"]}
        self.assertEqual(revids[101], 5001)
        self.assertEqual(revids[104], 5002)
        self.assertEqual(revids[108], 5003)


class TestReconciliation(CollectorTestCase):
    def test_removed_page_dropped_from_manifest(self) -> None:
        self.run_collect()
        removed = self.fake.catalog[3004][-1]
        self.fake.removed.add(removed["pageid"])

        report = make_collector(self.root, self.fake).collect()

        self.assertTrue(report.published)
        self.assertEqual(report.totals["pages"], 11)
        self.assertEqual(report.totals["removed"], 1)
        self.assertEqual(report.namespaces[2]["removed"][0]["pageid"], removed["pageid"])
        pageids = {page["pageid"] for page in self.manifest()["pages"]}
        self.assertNotIn(removed["pageid"], pageids)
        codes = {item["code"] for item in report.anomalies}
        self.assertIn("page_removed", codes)
        # 撤页的正文文件被清掉，不会留在快照里误导。
        stale = self.root / collect.PAGES_DIR / "ns3004" / f"{removed['pageid']}.r{removed['revisions'][0]['revid']}.json"
        self.assertFalse(stale.exists())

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
        self.fake.catalog[3002] = []
        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, self.fake).collect()
        self.assertEqual(caught.exception.reason, "empty_namespace")


class TestRateLimiting(CollectorTestCase):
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
        self.assertEqual(report.totals["pages"], 12)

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

    def test_api_error_is_treated_as_failure(self) -> None:
        self.fake.overrides["listing"] = lambda params: {"error": {"code": "badvalue", "info": "无效参数"}}
        with self.assertRaises(collect.CollectFailed) as caught:
            make_collector(self.root, self.fake).collect()
        self.assertEqual(caught.exception.reason, "contract_drift")

    def test_failure_writes_report_but_no_manifest(self) -> None:
        """失败也留证据：report 里 published=False，manifest 一张都不写。"""
        self.fake.overrides["listing"] = lambda params: {"error": {"code": "badvalue", "info": "无效参数"}}
        with self.assertRaises(collect.CollectFailed):
            make_collector(self.root, self.fake).collect()

        self.assertFalse((self.root / collect.MANIFEST_NAME).exists())
        report = json.loads((self.root / collect.RUN_REPORT_NAME).read_text(encoding="utf-8"))
        self.assertFalse(report["published"])
        self.assertEqual(report["reason"], "contract_drift")
        self.assertIn("无效参数", report["message"])


class TestSnapshotReplay(CollectorTestCase):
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

        self.assertEqual(len(bundle["pages"]), 12)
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
        self.assertEqual(info["pages"], 12)
        payload = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(len(payload["pages"]), 12)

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
        report = collect.Collector(
            self.root,
            client=collect.WikiClient(fetch=self.fake.fetch, sleep=lambda s: None),
            specs={3002: collect.NAMESPACE_SPECS[3002]},
            allow_partial=True,
        ).collect()
        self.assertTrue(report.published)
        manifest = self.manifest()
        self.assertTrue(manifest["partial"])
        self.assertEqual([item["ns"] for item in manifest["namespaces"]], [3002])


class TestRequestShape(CollectorTestCase):
    def test_content_requests_use_slots_and_pageid_batches(self) -> None:
        self.run_collect()
        content_calls = [call for call in self.fake.calls if call["kind"] == "content"]
        self.assertEqual(len(content_calls), 3)
        for call in content_calls:
            params = call["params"]
            self.assertEqual(params["prop"], "revisions|info")
            self.assertEqual(params["rvprop"], "ids|timestamp|content")
            self.assertEqual(params["rvslots"], "main")
            self.assertEqual(params["formatversion"], "2")
            self.assertNotIn("generator", params)

    def test_content_batches_are_spec_sized(self) -> None:
        fake = FakeWiki(build_catalog({3000: 20, 3002: 60, 3004: 60}))
        make_collector(self.root, fake).collect()
        batches = [call for call in fake.calls if call["kind"] == "content"]
        sizes = [len(call["params"]["pageids"].split("|")) for call in batches]
        # 旅人 8 页一批（20 → 8/8/4），秘纹与道具 50 页一批（60 → 50/10 各一轮）
        self.assertEqual(sizes[:3], [8, 8, 4])
        self.assertEqual(sizes[3:5], [50, 10])
        self.assertEqual(sizes[5:7], [50, 10])

    def test_no_network_is_touched_during_tests(self) -> None:
        """确认测试全在注入传输层上跑：默认 urllib 实现一次都没被调用。"""
        original = collect._urllib_fetch
        collect._urllib_fetch = lambda *a, **k: (_ for _ in ()).throw(AssertionError("不该联网"))
        try:
            self.run_collect()
        finally:
            collect._urllib_fetch = original
        self.assertTrue((self.root / collect.MANIFEST_NAME).exists())


if __name__ == "__main__":
    unittest.main()
