# -*- coding: utf-8 -*-
"""WP2 验收测试：来源政策 C3、两族快照采集、A4 防删保护与 staging 闸门。"""

from __future__ import annotations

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

import what_db  # noqa: E402
import what_parse  # noqa: E402
import what_source_policy  # noqa: E402
import what_wiki_collect as collect  # noqa: E402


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
