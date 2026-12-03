# -*- coding: utf-8 -*-
"""stellasora_what 离线可复跑闭环：两源原文 → 解析 → SQLite+FTS5 → 本地查询结果。

零网络、只读本地快照、只写独立构建目录。不导入宿主模块，不触发任何发送。

用法（插件根目录，用宿主 venv 的 python）：

    python -B tools/what_offline.py build
    python -B tools/what_offline.py build --wiki-snapshot .zcode/what-research/xtlrwiki-snapshot
    python -B tools/what_offline.py stats
    python -B tools/what_offline.py query --intent '{"mode":"field","subject":{"name":"优叶","kind":"traveler"},"fields":["stat.attack"],"levels":[90]}'
    python -B tools/what_offline.py demo

`build` 是双源构建：GameKee 快照由 `--snapshot` 给，xtlrwiki 快照由 `--wiki-snapshot`
给（P1 采集器产出的目录）。不给 `--wiki-snapshot` 就只建 GameKee 单源库——双源是显式
选择，不靠目录是否存在去猜，免得同一命令在不同机器上产出不同来源的库。

`build` 先写本次独有的 `staging-<run>/build.sqlite3`，两源清单对账、合库、SQLite/FTS
完整性校验全部通过才发布为 `what.sqlite3`。已有的正式库与旧的 staging **一律不动**：
目标已存在就直接失败（换 `--build-dir` 重建），不做「先删后写」；发布用 `os.link`
原子 no-clobber（并发/晚到的同名库也不会被覆盖），失败保留 staging 供复查。

退出码：0 全部通过；2 前置条件缺失（含正式库已存在、显式给出的快照清单不存在）；
3 校验失败（清单缺页/重复目标/ID 不符/多余详情、xtlrwiki 缺页或坏 JSON 或未知结构、
合库期身份歧义或礼物关联失败、发布前 SQLite/FTS 探针失败），未建库未发布；
4 发布切换失败，原文件与 staging 都保留。

撤页留档策略：xtlrwiki 采集器（`what_wiki_collect._prune`）在清单提交后删除不再被
引用的旧正文，本模块**不改变**这一行为——发布库本来就不夹带原始正文（只留哈希），
历史要靠采集侧自己留档：需要长期回溯时用 `what_wiki_collect export_bundle` 把当轮
快照导出成单文件交接包另存，或保留各轮快照目录。已发布的 `kb-*.sqlite3` 旧代不会被
删除，那是**发布层**的旧代回溯手段，两者不是同一件事。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import what_db  # noqa: E402
import what_parse  # noqa: E402
import what_query  # noqa: E402
import what_source_policy  # noqa: E402

DEFAULT_SNAPSHOT = _HERE.parent / ".zcode" / "what-research" / "20261125-full"
DEFAULT_BUILD_DIR = _HERE.parent / ".zcode" / "what-research" / "20261125-offline-build"

# xtlrwiki 现役只处理两族（ns3000 旅人、ns3004 道具）；任何其它命名空间都算清单异常
WIKI_MANIFEST_NAME = "manifest.json"
WIKI_SOURCE_NAMESPACES = tuple(sorted(what_source_policy.ACTIVE_WIKI_NAMESPACES))

EXIT_OK = 0
EXIT_PRECONDITION = 2
EXIT_MANIFEST = 3
EXIT_PUBLISH = 4


# ---------------------------------------------------------------- 快照读取


def _walk_tree(payload: Any) -> List[Dict[str, Any]]:
    """一次遍历目录树，返回每条的 `content_id / name / path / parent_path`。

    只遍历一次：早期版本在每个条目里重读 tree.json 做反查，722 条目 × 627 节点会退化成
    O(n²) 的文件解析。
    """
    out: List[Dict[str, Any]] = []

    def walk(nodes: Any, path: str) -> None:
        if not isinstance(nodes, list):
            return
        for idx, node in enumerate(nodes):
            if not isinstance(node, dict):
                continue
            name = node.get("name") or ""
            here = f"{path}/{name}"
            cid = node.get("content_id")
            out.append(
                {
                    "node_id": node.get("id"),
                    "parent_id": node.get("pid"),
                    "name": name,
                    "path": here,
                    "parent_path": path,
                    "content_id": int(cid) if cid else None,
                    "entry_type": node.get("type"),
                    "icon": node.get("icon"),
                    "icon_small": node.get("icon_small"),
                    "link_url": node.get("link") or node.get("jump_url"),
                    "sort_order": node.get("sort") if node.get("sort") is not None else idx,
                }
            )
            walk(node.get("child") or [], here)

    if isinstance(payload, dict):
        walk(payload.get("data") or [], "")
    return out


def load_snapshot_meta(snapshot: Path) -> Dict[str, Any]:
    manifest = json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
    tree_file = snapshot / "raw" / "tree.json"
    tree_rows = _walk_tree(json.loads(tree_file.read_text(encoding="utf-8"))) if tree_file.exists() else []
    tree_by_cid: Dict[int, Dict[str, Any]] = {}
    for row in tree_rows:
        if row["content_id"] is not None:
            tree_by_cid.setdefault(row["content_id"], row)
    list_items: Dict[int, Dict[str, Any]] = {}
    for page_file in sorted((snapshot / "raw" / "list").glob("page_*.json")):
        payload = json.loads(page_file.read_text(encoding="utf-8"))
        for item in payload.get("data") or []:
            if isinstance(item, dict) and item.get("id"):
                list_items[int(item["id"])] = item
    return {
        "manifest": manifest,
        "tree_rows": tree_rows,
        "tree_by_cid": tree_by_cid,
        "list": list_items,
    }


def parse_snapshot(
    snapshot: Path,
) -> Tuple[List[Any], List[Tuple[Any, ...]], Dict[str, Any]]:
    """按清单校验 ID，逐条解析。清单异常与解析状态分开记录。"""
    meta = load_snapshot_meta(snapshot)
    targets: List[int] = [int(x) for x in meta["manifest"]["targets"]]
    detail_dir = snapshot / "raw" / "detail"

    manifest_errors: List[Dict[str, Any]] = []
    seen: Set[int] = set()
    duplicates: List[int] = []
    for cid in targets:
        if cid in seen:
            duplicates.append(cid)
        seen.add(cid)
    if duplicates:
        manifest_errors.append({"code": "duplicate_target_ids", "ids": sorted(set(duplicates))})

    articles: List[Any] = []
    missing: List[Dict[str, Any]] = []
    id_mismatch: List[Dict[str, Any]] = []
    bad_articles: List[Dict[str, Any]] = []
    allowed_statuses = what_source_policy.PUBLISHABLE_ARTICLE_AVAILABILITIES
    for cid in dict.fromkeys(targets):
        path = detail_dir / f"{cid}.json"
        if not path.exists():
            missing.append({"content_id": cid, "reason": "detail_file_missing"})
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        tree = meta["tree_by_cid"].get(cid)
        list_item = meta["list"].get(cid)
        art = what_parse.parse_raw_dir_entry(
            payload,
            tree_path=tree["path"] if tree else None,
            list_item=list_item,
            list_updated_at=(list_item or {}).get("updated_at"),
        )
        if art.content_id != cid:
            id_mismatch.append(
                {"expected": cid, "actual": art.content_id, "file": str(path.name)}
            )
            continue
        if art.status not in allowed_statuses:
            bad_articles.append(
                {
                    "content_id": cid,
                    "title": art.title,
                    "status": art.status,
                    "tree_path": art.tree_path,
                    "notes": [
                        {
                            "code": n.code,
                            "path": n.source_path,
                            "detail": n.detail,
                        }
                        for n in (art.notes or ())
                    ],
                }
            )
        articles.append(art)

    if missing:
        manifest_errors.append({"code": "detail_files_missing", "items": missing})
    if id_mismatch:
        manifest_errors.append({"code": "content_id_mismatch", "items": id_mismatch})
    if bad_articles:
        manifest_errors.append({"code": "bad_article_status", "items": bad_articles})

    entries: List[Dict[str, Any]] = []
    for idx, row in enumerate(meta["tree_rows"]):
        if not row["node_id"]:
            continue
        entries.append(
            {
                "entry_id": int(row["node_id"]),
                "parent_id": row.get("parent_id"),
                "title": row["name"],
                "path": row["path"],
                "content_id": row["content_id"],
                "entry_type": row.get("entry_type"),
                "icon": row.get("icon"),
                "icon_small": row.get("icon_small"),
                "link_url": row.get("link_url"),
                "sort_order": row.get("sort_order") if row.get("sort_order") is not None else idx,
            }
        )

    extras = _extra_detail_files(detail_dir, set(targets))
    if extras:
        manifest_errors.append({"code": "extra_detail_files", "ids": extras})

    report = {
        "targets": len(targets),
        "unique_targets": len(dict.fromkeys(targets)),
        "parsed": len(articles),
        "missing_detail_files": missing,
        "duplicate_ids": sorted(set(duplicates)),
        "id_mismatch": id_mismatch,
        "bad_articles": bad_articles,
        "extra_detail_files": extras,
        "manifest_errors": manifest_errors,
        "blocking": bool(missing or id_mismatch or duplicates or bad_articles),
    }
    return articles, entries, report


def _extra_detail_files(detail_dir: Path, targets: Set[int]) -> List[int]:
    if not detail_dir.exists():
        return []
    out = []
    for path in detail_dir.glob("*.json"):
        try:
            cid = int(path.stem)
        except ValueError:
            continue
        if cid not in targets:
            out.append(cid)
    return sorted(out)


# ---------------------------------------------------------------- xtlrwiki 快照


def parse_wiki_snapshot(
    snapshot: Path,
) -> Tuple[List[what_parse.ParsedWikiPage], Dict[str, Any]]:
    """按清单对账后解析 xtlrwiki 现役两族快照（离线，零网络）。

    调用 `what_db.load_wiki_snapshot` 一趟读出正文，再由
    `what_source_policy.validate_wiki_snapshot` 做完整生产校验（策略标识、`partial=False`、
    `{3000, 3004}` 两族齐全、无 `ns3002`、逐族 `scanned` 与 `totals` 一致、哈希与页状态均 `ok`）。
    任何一条问题都会映射进 `manifest_errors` 并置 `blocking=True`。
    """
    manifest_errors: List[Dict[str, Any]] = []
    empty_report: Dict[str, Any] = {
        "snapshot": str(snapshot),
        "source_policy": None,
        "partial": None,
        "pages": 0,
        "namespaces": {},
        "status_counts": {},
        "removed": [],
        "manifest_errors": manifest_errors,
        "blocking": True,
    }
    if not (snapshot / WIKI_MANIFEST_NAME).exists():
        manifest_errors.append(
            {"code": "wiki_manifest_missing", "path": str(snapshot / WIKI_MANIFEST_NAME)}
        )
        return [], empty_report

    try:
        loaded = what_db.load_wiki_snapshot(snapshot)
    except Exception as exc:  # 清单结构坏了：整轮不发布，但要留下可读原因
        manifest_errors.append(
            {"code": "wiki_manifest_invalid", "detail": f"{type(exc).__name__}: {exc}"}
        )
        return [], empty_report

    issues = what_source_policy.validate_wiki_snapshot(loaded)
    facts = what_db.audit_wiki_snapshot(loaded, expected_namespaces=WIKI_SOURCE_NAMESPACES)
    meta = loaded.snapshot
    pages = loaded.pages

    for issue in issues:
        manifest_errors.append(issue.to_dict())

    report = {
        "snapshot": str(snapshot),
        "source_policy": meta.source_policy,
        "partial": meta.partial,
        "generated_at": meta.generated_at,
        "pages": len(pages),
        "namespaces": {str(ns): n for ns, n in sorted(facts.namespace_counts.items())},
        "status_counts": facts.status_counts,
        "removed": facts.removed,
        "anomalies": meta.anomalies,
        "manifest_errors": manifest_errors,
        "blocking": bool(manifest_errors),
    }
    return (pages if not report["blocking"] else []), report


# ---------------------------------------------------------------- 命令


def cmd_build(args: argparse.Namespace) -> int:
    snapshot = Path(args.snapshot)
    build_dir = Path(args.build_dir)
    wiki_snapshot = Path(args.wiki_snapshot) if args.wiki_snapshot else None

    if not (snapshot / "manifest.json").exists():
        print(f"[FAIL] 快照清单不存在：{snapshot / 'manifest.json'}", file=sys.stderr)
        return EXIT_PRECONDITION
    # 显式给了 wiki 快照就必须存在：静默退回单源会悄悄改变这一代的来源构成
    if wiki_snapshot is not None and not (wiki_snapshot / WIKI_MANIFEST_NAME).exists():
        print(
            f"[FAIL] xtlrwiki 快照清单不存在：{wiki_snapshot / WIKI_MANIFEST_NAME}",
            file=sys.stderr,
        )
        return EXIT_PRECONDITION

    final_path = build_dir / "what.sqlite3"
    if final_path.exists():
        # 不删、不覆盖：先毁后建一旦失败就拿不回已验收的库。
        print(
            f"[FAIL] 正式库已存在，未覆盖也未删除：{final_path}\n"
            f"       要重建请换一个 --build-dir（旧库保持可读）。",
            file=sys.stderr,
        )
        return EXIT_PRECONDITION

    source_mode = (
        what_source_policy.SOURCE_MODE_DUAL
        if wiki_snapshot is not None
        else what_source_policy.SOURCE_MODE_GAMEKEE_ONLY
    )

    articles, entries, report = parse_snapshot(snapshot)
    wiki_pages: List[Any] = []
    wiki_report: Optional[Dict[str, Any]] = None
    if wiki_snapshot is not None:
        wiki_pages, wiki_report = parse_wiki_snapshot(wiki_snapshot)

    blocking = report["blocking"] or bool(wiki_report and wiki_report["blocking"])
    if blocking:
        # 清单校验失败：不入库、不发布、非零退出。缺页/重复目标/ID 不符不能用「部分成功」冒充完整。
        print("[FAIL] 清单校验未通过，未建库、未发布：", file=sys.stderr)
        for err in report["manifest_errors"]:
            print(f"       {err['code']}: {json.dumps(err, ensure_ascii=False)[:400]}", file=sys.stderr)
        for err in (wiki_report or {}).get("manifest_errors") or []:
            print(f"       {err['code']}: {json.dumps(err, ensure_ascii=False)[:400]}", file=sys.stderr)
        build_dir.mkdir(parents=True, exist_ok=True)
        (build_dir / "build-report.json").write_text(
            json.dumps(
                {
                    "published": False,
                    "source_policy": what_source_policy.SOURCE_POLICY,
                    "source_mode": source_mode,
                    "snapshot_report": report,
                    "wiki_report": wiki_report,
                },
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )
        return EXIT_MANIFEST

    build_dir.mkdir(parents=True, exist_ok=True)
    # 每次构建独占一个 staging 目录：不删旧 staging，也不与别的运行共用同一文件名。
    staging_dir = tempfile.mkdtemp(prefix="staging-", dir=str(build_dir))
    staging_path = Path(staging_dir) / "build.sqlite3"

    meta = {
        "built_at": _now_iso(),
        "snapshot": str(snapshot),
        "targets": report["targets"],
        "parsed": report["parsed"],
        "schema": f"what-{what_db.SCHEMA_VERSION}",
        "seg_separator": "U+0001",
        "source_policy": what_source_policy.SOURCE_POLICY,
        "source_mode": source_mode,
    }
    if wiki_report is not None:
        meta["wiki_snapshot"] = str(wiki_snapshot)
        meta["wiki_pages"] = wiki_report["pages"]

    # 先把所有解析/写库异常挡在发布之前：策略门禁、身份歧义与礼物关联失败在这里就抛出来
    try:
        stats = what_db.build_from_articles(
            staging_path, articles, entries=entries, meta=meta, wiki_pages=wiki_pages
        )
    except what_source_policy.SourcePolicyError as exc:
        print(f"[FAIL] 来源策略门禁被拦下，未发布：{exc.code}: {exc.detail}", file=sys.stderr)
        _write_failure_report(
            build_dir,
            report=report,
            wiki_report=wiki_report,
            error_code=exc.code,
            error=exc.detail,
            staging=staging_path,
            source_mode=source_mode,
        )
        return EXIT_MANIFEST
    except (what_db.IdentityAmbiguityError, what_db.GiftLinkError) as exc:
        print(f"[FAIL] 两源合库被拦下，未发布：{type(exc).__name__}: {exc}", file=sys.stderr)
        _write_failure_report(
            build_dir,
            report=report,
            wiki_report=wiki_report,
            error_code="merge_rejected",
            error=str(exc),
            staging=staging_path,
            source_mode=source_mode,
        )
        return EXIT_MANIFEST
    except (sqlite3.Error, OSError) as exc:
        print(f"[FAIL] 写 staging 库失败，未发布：{type(exc).__name__}: {exc}", file=sys.stderr)
        _write_failure_report(
            build_dir,
            report=report,
            wiki_report=wiki_report,
            error_code="build_failed",
            error=f"{type(exc).__name__}: {exc}",
            staging=staging_path,
            source_mode=source_mode,
        )
        return EXIT_MANIFEST

    conn = what_db.open_db(str(staging_path), readonly=True)
    try:
        summary = what_db.db_summary(conn)
    finally:
        conn.close()

    expected_articles = report["unique_targets"] + len(wiki_pages)
    if summary["articles"] != expected_articles:
        msg = (
            f"入库篇数 {summary['articles']} 与清单 {expected_articles}"
            f"（GameKee {report['unique_targets']} + xtlrwiki {len(wiki_pages)}）不一致，未发布"
        )
        print(f"[FAIL] {msg}", file=sys.stderr)
        _write_failure_report(
            build_dir,
            report=report,
            wiki_report=wiki_report,
            error_code="verify_failed",
            error=msg,
            staging=staging_path,
            source_mode=source_mode,
        )
        return EXIT_MANIFEST
    # 双源发布不许出现未决主体映射：identity_ambiguity 非空就是该代不该发布
    if summary["identity_ambiguities"]:
        msg = f"本代存在 {summary['identity_ambiguities']} 条未决主体映射，未发布"
        print(f"[FAIL] {msg}", file=sys.stderr)
        _write_failure_report(
            build_dir,
            report=report,
            wiki_report=wiki_report,
            error_code="merge_rejected",
            error=msg,
            staging=staging_path,
            source_mode=source_mode,
        )
        return EXIT_MANIFEST

    # 整批校验：SQLite 完整性、外键、来源策略/无 ns3002 污染、两个 FTS 与原文回读必须同代自洽
    verify_error = _verify_staging_db(staging_path, source_mode=source_mode)
    if verify_error is not None:
        print(f"[FAIL] 发布前校验未通过，未发布：{verify_error}", file=sys.stderr)
        _write_failure_report(
            build_dir,
            report=report,
            wiki_report=wiki_report,
            error_code="verify_failed",
            error=verify_error,
            staging=staging_path,
            source_mode=source_mode,
        )
        return EXIT_MANIFEST

    # 原子 no-clobber：`os.link` 目标已存在就失败。不能先 exists() 再 replace——
    # 中间别的人（或并发 build）创建了正式库时，replace 会把对方的文件覆盖掉。
    try:
        os.link(staging_path, final_path)
    except FileExistsError:
        msg = f"发布前目标正式库被创建（并发或晚到），未覆盖：{final_path}"
        print(
            f"[FAIL] {msg}\n"
            f"       对方文件保持原样；本次结果保留在 {staging_path}",
            file=sys.stderr,
        )
        _write_failure_report(
            build_dir,
            report=report,
            wiki_report=wiki_report,
            error_code="publish_clobber_prevented",
            error=msg,
            staging=staging_path,
            source_mode=source_mode,
        )
        return EXIT_PUBLISH
    except OSError as exc:
        msg = f"发布切换失败：{exc}"
        print(
            f"[FAIL] {msg}\n"
            f"       未留下半截正式库；本次结果保留在 {staging_path}",
            file=sys.stderr,
        )
        _write_failure_report(
            build_dir,
            report=report,
            wiki_report=wiki_report,
            error_code="publish_failed",
            error=msg,
            staging=staging_path,
            source_mode=source_mode,
        )
        return EXIT_PUBLISH
    staging_path.unlink()
    published = True
    shutil.rmtree(staging_dir, ignore_errors=True)

    payload = {
        "published": published,
        "source_policy": what_source_policy.SOURCE_POLICY,
        "source_mode": source_mode,
        "snapshot_report": report,
        "wiki_report": wiki_report,
        "build_stats": stats.as_dict(),
        "db_summary": summary,
        "db_path": str(final_path),
        "db_bytes": final_path.stat().st_size if final_path.exists() else 0,
    }
    (build_dir / "build-report.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(
        f"build: GameKee {report['parsed']}/{report['unique_targets']} 篇"
        f" + xtlrwiki {len(wiki_pages)} 篇 = {summary['articles']} 篇入库；"
        f"schema {summary['by_schema']}；状态 {summary['by_status']}"
    )
    print(f"  策略 {what_source_policy.SOURCE_POLICY}　模式 {source_mode}")
    print(
        f"  facts {summary['facts']}　media {summary['media']}　chunks {summary['chunks']}"
        f"　terms {summary['terms']}　entities {summary['entities']}　aliases {summary['aliases']}"
    )
    print(
        f"  来源 {summary['by_source']}　双出处 {stats.dual_evidence_facts}"
        f"　跨源冲突 {stats.cross_source_conflicts}　礼物关联 {stats.gift_relations}"
    )
    print(f"  媒体 kind {summary['media_by_kind']}")
    print(f"  媒体 role {summary['media_by_role']}")
    print(
        f"  db {final_path} （{payload['db_bytes']} 字节，"
        f"user_version={summary['user_version']}，journal={summary['journal_mode']}）"
    )
    if report["duplicate_ids"]:
        print(f"  [WARN] 清单重复 ID {report['duplicate_ids']}", file=sys.stderr)
    if report["extra_detail_files"]:
        print(
            f"  [WARN] 快照里有不在清单的详情 {report['extra_detail_files'][:5]}",
            file=sys.stderr,
        )
    if wiki_report and wiki_report["removed"]:
        print(
            f"  [INFO] xtlrwiki 本轮撤页 {len(wiki_report['removed'])} 条（旧正文由采集侧清理）",
            file=sys.stderr,
        )
    return EXIT_OK


def _write_failure_report(
    build_dir: Path,
    *,
    report: Dict[str, Any],
    wiki_report: Optional[Dict[str, Any]],
    error_code: str,
    error: str,
    staging: Path,
    source_mode: Optional[str] = None,
) -> None:
    """失败也留证据：报告写明未发布、失败阶段与 staging 位置，正式库一个字节都不动。"""
    build_dir.mkdir(parents=True, exist_ok=True)
    payload: Dict[str, Any] = {
        "published": False,
        "source_policy": what_source_policy.SOURCE_POLICY,
        "source_mode": source_mode,
        "error_code": error_code,
        "error": error,
        "staging": str(staging),
        "snapshot_report": report,
        "wiki_report": wiki_report,
    }
    (build_dir / "build-report.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )


def _verify_staging_db(path: Path, *, source_mode: Optional[str] = None) -> Optional[str]:
    """发布前整批校验；返回 None 表示全部通过，否则返回可读原因。

    与 `what_library.verify_staging` 同一套判据（完整性、外键、来源策略与无 `ns3002`
    污染、两个 FTS 回读、`user_version`），离线路径要独立跑一遍——它是 no-clobber
    发布前的最后一道闸。
    """
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version != what_db.SCHEMA_VERSION:
            return f"user_version {version} != {what_db.SCHEMA_VERSION}"

        effective_mode = source_mode
        if effective_mode is None:
            mode_row = conn.execute("SELECT value FROM meta WHERE key='source_mode'").fetchone()
            if mode_row is None:
                return f"{what_source_policy.ERR_SOURCE_POLICY_MISMATCH}: meta.source_mode 缺失"
            try:
                effective_mode = str(json.loads(mode_row[0]))
            except (TypeError, ValueError) as exc:
                return f"{what_source_policy.ERR_STAGING_INTEGRITY_FAILED}: meta.source_mode 非法 JSON: {exc}"

        try:
            what_source_policy.validate_staging(conn, source_mode=effective_mode)
        except what_source_policy.SourcePolicyError as exc:
            return f"{exc.code}: {exc.detail}"

        return _verify_fts_probe(conn)
    finally:
        conn.close()


_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{3,}")


def _verify_fts_probe(conn: sqlite3.Connection) -> Optional[str]:
    """抽一条正文块做 FTS 回读：命中要包含它，且命中数不得多于原文含该串的条数。"""
    probe = conn.execute(
        "SELECT chunk_id, body FROM chunk WHERE length(body) >= 3 ORDER BY chunk_id LIMIT 1"
    ).fetchone()
    if probe is None:
        return None
    match = _CJK_RUN_RE.search(probe["body"])
    if not match:
        return None
    literal = match.group(0)[:3]
    query = what_db.fts_query(literal)
    if not query:
        return None
    rows = conn.execute(
        "SELECT c.chunk_id FROM chunk_fts JOIN chunk c ON c.chunk_id=chunk_fts.rowid"
        " WHERE chunk_fts MATCH ?",
        (query,),
    ).fetchall()
    hit_ids = [int(row[0]) for row in rows]
    if int(probe["chunk_id"]) not in hit_ids:
        return f"FTS 回读未命中 chunk {probe['chunk_id']}（{literal!r}）"
    instr = int(
        conn.execute("SELECT COUNT(*) FROM chunk WHERE instr(body, ?) > 0", (literal,)).fetchone()[0]
    )
    if len(hit_ids) > instr:
        return f"FTS 命中 {len(hit_ids)} 多于原文含该串的 {instr} 条（分词不对称）"
    return None


def cmd_stats(args: argparse.Namespace) -> int:
    db_path = Path(args.build_dir) / "what.sqlite3"
    if not db_path.exists():
        print(f"[FAIL] 库不存在：{db_path}（先跑 build）", file=sys.stderr)
        return EXIT_PRECONDITION
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        summary = what_db.db_summary(conn)
        levels = [
            int(row[0].split(":", 1)[1])
            for row in conn.execute(
                "SELECT DISTINCT qualifier FROM fact WHERE qualifier LIKE 'level:%'"
            )
        ]
        summary["levels_seen"] = sorted(levels)
        summary["field_keys"] = [
            row[0] for row in conn.execute("SELECT DISTINCT field_key FROM fact ORDER BY field_key")
        ]
    finally:
        conn.close()
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return EXIT_OK


def _read_intent(args: argparse.Namespace) -> Optional[Dict[str, Any]]:
    if args.intent:
        return json.loads(args.intent)
    if args.intent_file:
        return json.loads(Path(args.intent_file).read_text(encoding="utf-8"))
    print("[FAIL] 需要 --intent JSON 或 --intent-file 路径", file=sys.stderr)
    return None


def cmd_query(args: argparse.Namespace) -> int:
    db_path = Path(args.build_dir) / "what.sqlite3"
    if not db_path.exists():
        print(f"[FAIL] 库不存在：{db_path}（先跑 build）", file=sys.stderr)
        return EXIT_PRECONDITION
    intent = _read_intent(args)
    if intent is None:
        return EXIT_PRECONDITION
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        result = what_query.run_query(conn, intent)
    finally:
        conn.close()
    print(json.dumps(result.as_dict(), ensure_ascii=False, indent=1))
    return EXIT_OK


DEMO_INTENTS: List[Dict[str, Any]] = [
    {
        "label": "G01 优叶 90 级面板攻击（规范字段名）",
        "intent": {
            "mode": "field",
            "subject": {"name": "优叶", "kind": "traveler"},
            "fields": ["stat.attack"],
            "levels": [90],
        },
    },
    {
        "label": "G02 优叶生日 + 所属（多字段一次取齐）",
        "intent": {
            "mode": "field",
            "subject": {"name": "优叶", "kind": "traveler"},
            "fields": ["birthday", "affiliation"],
        },
    },
    {
        "label": "G03 泡沫主位/辅位效果（同页两块，不合并）",
        "intent": {
            "mode": "field",
            "subject": {"name": "泡沫", "kind": "sigil"},
            "fields": ["sigil.main_effect", "sigil.sub_effect"],
        },
    },
    {
        "label": "G04 优叶几岁（无数据源，不改查生日）",
        "intent": {
            "mode": "field",
            "subject": {"name": "优叶", "kind": "traveler"},
            "fields": ["age"],
        },
    },
    {
        "label": "G05 优叶几岁 + 生日混问（无源字段不吞掉可查字段）",
        "intent": {
            "mode": "field",
            "subject": {"name": "优叶", "kind": "traveler"},
            "fields": ["age", "birthday"],
        },
    },
    {
        "label": "G06 非法等级 95（列出可用等级，不杜撰）",
        "intent": {
            "mode": "field",
            "subject": {"name": "优叶", "kind": "traveler"},
            "fields": ["stat.attack"],
            "levels": [95],
        },
    },
    {
        "label": "G07 描述题同条约束：水系＋获得护盾时 的主位效果（709299 唯一）",
        "intent": {
            "mode": "field",
            "subject": {"name": None, "kind": "sigil"},
            "fields": ["sigil.main_effect"],
            "conditions": {"attribute": "水系", "trigger": "获得护盾时", "slot": "主位"},
        },
    },
    {
        "label": "G08 同一辅位效果 24 篇（体力之音 3 个 / 生命上限，全部候选保留）",
        "intent": {
            "mode": "article",
            "query": "进入星塔时，获得体力之音3个，每个提升0.3%生命上限。",
            "limit": 200,
        },
    },
    {
        "label": "G09 跨标点假命中（水、系伤害 必须被原文复核剔除）",
        "intent": {
            "mode": "article",
            "subject": {"name": "优叶", "kind": "traveler"},
            "query": "水系伤害",
        },
    },
    {
        "label": "G10 未收录角色",
        "intent": {
            "mode": "field",
            "subject": {"name": "不存在的旅人", "kind": "traveler"},
            "fields": ["birthday"],
        },
    },
    {
        "label": "G11 媒体题：优叶立绘分组（只出已判定 role）",
        "intent": {"mode": "media", "subject": {"name": "优叶", "kind": "traveler"}},
    },
    {
        "label": "G12 目录题：琥珀可用字段/分组/等级",
        "intent": {"mode": "catalog", "subject": {"name": "琥珀", "kind": "traveler"}},
    },
]


def cmd_demo(args: argparse.Namespace) -> int:
    db_path = Path(args.build_dir) / "what.sqlite3"
    if not db_path.exists():
        print(f"[FAIL] 库不存在：{db_path}（先跑 build）", file=sys.stderr)
        return EXIT_PRECONDITION
    conn = what_db.open_db(str(db_path), readonly=True)
    payload = []
    try:
        for case in DEMO_INTENTS:
            result = what_query.run_query(conn, case["intent"])
            payload.append(
                {"label": case["label"], "intent": case["intent"], "result": result.as_dict()}
            )
            print("=" * 78)
            print(f"[{case['label']}] status={result.status} message={result.message or '-'}")
            for cand in result.candidates[:4]:
                print(f"  - {cand.citation()} => {cand.value[:60]!r}")
            if len(result.candidates) > 4:
                print(f"  … 共 {len(result.candidates)} 条合格候选")
            if result.available_levels:
                print(f"  可用等级：{result.available_levels}")
            if result.rejected:
                print(f"  已剔除：{len(result.rejected)} 条（{result.rejected[0].get('reason')}）")
            if result.also_named:
                print(f"  同名候选：{[x['canonical_name'] for x in result.also_named]}")
    finally:
        conn.close()
    out = Path(args.build_dir) / "demo-results.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n结果已写入 {out}")
    return EXIT_OK


def _now_iso() -> str:
    from datetime import datetime, timedelta, timezone

    return datetime.now(timezone(timedelta(hours=8))).isoformat()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="stellasora_what 离线双源解析/建库/查询")
    parser.add_argument("--snapshot", default=str(DEFAULT_SNAPSHOT), help="GameKee 快照目录")
    parser.add_argument(
        "--wiki-snapshot",
        default=None,
        help="xtlrwiki 快照目录（P1 采集器产出）；不给就只建 GameKee 单源库",
    )
    parser.add_argument("--build-dir", default=str(DEFAULT_BUILD_DIR))
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("build", help="解析双源快照并建库（staging → 校验 → 发布）").set_defaults(func=cmd_build)
    sub.add_parser("stats", help="打印库统计").set_defaults(func=cmd_stats)

    p_query = sub.add_parser("query", help="按结构化意图查询")
    p_query.add_argument("--intent", help="JSON 意图")
    p_query.add_argument("--intent-file", help="意图 JSON 文件路径")
    p_query.set_defaults(func=cmd_query)

    sub.add_parser("demo", help="跑一组真实语料演示查询").set_defaults(func=cmd_demo)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
