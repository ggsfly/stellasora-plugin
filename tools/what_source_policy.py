# -*- coding: utf-8 -*-
"""来源策略与快照 / staging 闸门校验（C3 契约冻结模块）。

生产策略 `gk-sigil_xw-3000-3004/v1`：
- GameKee 独占秘纹，xtlrwiki 仅允许活动两族（ns3000 旅人、ns3004 道具）。
- ns3002（wiki 秘纹）为已弃用历史命名空间，禁止进入生产快照与任何正式/staging 库表。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple
import json
import re
import sqlite3

ACTIVE_WIKI_NAMESPACES: FrozenSet[int] = frozenset({3000, 3004})
DEPRECATED_WIKI_NAMESPACES: FrozenSet[int] = frozenset({3002})
SOURCE_POLICY: str = "gk-sigil_xw-3000-3004/v1"

SOURCE_MODE_DUAL: str = "dual"
SOURCE_MODE_GAMEKEE_ONLY: str = "gamekee_only"
ALLOWED_SOURCE_MODES: FrozenSet[str] = frozenset({SOURCE_MODE_DUAL, SOURCE_MODE_GAMEKEE_ONLY})

SOURCE_GAMEKEE: str = "gamekee"
SOURCE_XTLRWIKI: str = "xtlrwiki"
ALLOWED_SOURCES: FrozenSet[str] = frozenset({SOURCE_GAMEKEE, SOURCE_XTLRWIKI})
PUBLISHABLE_ARTICLE_AVAILABILITIES: FrozenSet[str] = frozenset({"ok", "media_only"})

WIKI_CONTENT_ID_BASE: int = 9_000_000_000
WIKI_CONTENT_ID_NS_SPAN: int = 10_000_000
DEPRECATED_SIGIL_CID_MIN: int = WIKI_CONTENT_ID_BASE + 3002 * WIKI_CONTENT_ID_NS_SPAN
DEPRECATED_SIGIL_CID_MAX: int = WIKI_CONTENT_ID_BASE + 3003 * WIKI_CONTENT_ID_NS_SPAN
EXPECTED_DB_USER_VERSION: int = 3

ERR_SOURCE_POLICY_MISMATCH: str = "source_policy_mismatch"
ERR_WIKI_PARTIAL_SNAPSHOT: str = "wiki_partial_snapshot"
ERR_WIKI_UNEXPECTED_NAMESPACE: str = "wiki_unexpected_namespace"
ERR_WIKI_NAMESPACE_MISSING: str = "wiki_namespace_missing"
ERR_WIKI_NAMESPACE_COUNT_MISMATCH: str = "wiki_namespace_count_mismatch"
ERR_WIKI_PAGE_COUNT_MISMATCH: str = "wiki_page_count_mismatch"
ERR_WIKI_PAGE_MISSING: str = "wiki_page_missing"
ERR_WIKI_PAGE_NOT_OK: str = "wiki_page_not_ok"
ERR_WIKI_SIGIL_CONTAMINATION: str = "wiki_sigil_contamination"
ERR_STAGING_INTEGRITY_FAILED: str = "staging_integrity_failed"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class WikiIssue:
    """快照校验问题条目（结构化、稳定错误码）。"""

    code: str
    path: Optional[str] = None
    ns: Optional[int] = None
    pageid: Optional[int] = None
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "path": self.path,
            "ns": self.ns,
            "pageid": self.pageid,
            "detail": self.detail,
        }


class SourcePolicyError(Exception):
    """来源策略或 staging 完整性闸门失败。"""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_valid_rel_body_path(body_path: str) -> bool:
    if not body_path or body_path.startswith("/") or body_path.startswith("\\"):
        return False
    if ":" in body_path.split("/")[0]:
        return False
    parts = body_path.replace("\\", "/").split("/")
    return all(part not in ("", ".", "..") for part in parts)


def validate_wiki_snapshot(load: Any) -> List[WikiIssue]:
    """对已加载的两族 xtlrwiki 快照做完整生产校验（纯函数，无 IO/副作用）。"""
    issues: List[WikiIssue] = []
    snapshot = load.snapshot
    pages = load.pages
    body_issues = load.body_issues

    if snapshot.source != SOURCE_XTLRWIKI:
        issues.append(
            WikiIssue(
                code=ERR_SOURCE_POLICY_MISMATCH,
                detail=f"snapshot source={snapshot.source!r}, expected {SOURCE_XTLRWIKI!r}",
            )
        )
    if snapshot.source_policy != SOURCE_POLICY:
        issues.append(
            WikiIssue(
                code=ERR_SOURCE_POLICY_MISMATCH,
                detail=f"snapshot source_policy={snapshot.source_policy!r}, expected {SOURCE_POLICY!r}",
            )
        )
    if snapshot.partial is not False:
        issues.append(
            WikiIssue(
                code=ERR_WIKI_PARTIAL_SNAPSHOT,
                detail=f"snapshot partial={snapshot.partial!r}, expected False",
            )
        )

    declared_ns_counts: Dict[int, Optional[int]] = {}
    declared_removed_total = 0
    if not isinstance(snapshot.namespaces, list) or not snapshot.namespaces:
        issues.append(
            WikiIssue(
                code=ERR_WIKI_NAMESPACE_MISSING,
                detail="snapshot.namespaces missing or empty",
            )
        )
    else:
        for row in snapshot.namespaces:
            if not isinstance(row, dict):
                issues.append(
                    WikiIssue(
                        code=ERR_WIKI_UNEXPECTED_NAMESPACE,
                        detail=f"invalid namespace declaration entry: {row!r}",
                    )
                )
                continue
            ns_val = row.get("ns")
            if not _is_int(ns_val):
                issues.append(
                    WikiIssue(
                        code=ERR_WIKI_UNEXPECTED_NAMESPACE,
                        detail=f"invalid namespace id in declaration: {ns_val!r}",
                    )
                )
                continue
            if ns_val in declared_ns_counts:
                issues.append(
                    WikiIssue(
                        code=ERR_WIKI_UNEXPECTED_NAMESPACE,
                        ns=ns_val,
                        detail=f"duplicate namespace declaration ns{ns_val}",
                    )
                )
                continue
            scanned = row.get("scanned")
            if not _is_int(scanned) or scanned < 0:
                declared_ns_counts[ns_val] = None
                issues.append(
                    WikiIssue(
                        code=ERR_WIKI_NAMESPACE_COUNT_MISMATCH,
                        ns=ns_val,
                        detail=f"ns{ns_val} missing or invalid scanned count: {scanned!r}",
                    )
                )
            else:
                declared_ns_counts[ns_val] = scanned
                if scanned == 0:
                    issues.append(
                        WikiIssue(
                            code=ERR_WIKI_NAMESPACE_COUNT_MISMATCH,
                            ns=ns_val,
                            detail=f"ns{ns_val} scanned count must be > 0",
                        )
                    )
            removed_list = row.get("removed")
            if not isinstance(removed_list, list):
                issues.append(
                    WikiIssue(
                        code=ERR_WIKI_NAMESPACE_COUNT_MISMATCH,
                        ns=ns_val,
                        detail=f"ns{ns_val} removed must be a list",
                    )
                )
            else:
                declared_removed_total += len(removed_list)

    declared_ns_set = set(declared_ns_counts)
    for ns in sorted(declared_ns_set - ACTIVE_WIKI_NAMESPACES):
        issues.append(
            WikiIssue(
                code=ERR_WIKI_UNEXPECTED_NAMESPACE,
                ns=ns,
                detail=f"declared non-active namespace ns{ns}",
            )
        )
    missing_declared_ns = ACTIVE_WIKI_NAMESPACES - declared_ns_set
    for ns in sorted(missing_declared_ns):
        issues.append(
            WikiIssue(
                code=ERR_WIKI_NAMESPACE_MISSING,
                ns=ns,
                detail=f"declared namespaces missing active ns{ns}",
            )
        )

    manifest_ns_counts: Dict[int, int] = {}
    records_by_pageid: Dict[int, Any] = {}
    manifest_titles: Dict[str, int] = {}
    unexpected_record_ns_seen: Set[int] = set()
    for record in snapshot.pages:
        manifest_ns_counts[record.ns] = manifest_ns_counts.get(record.ns, 0) + 1
        if record.ns not in ACTIVE_WIKI_NAMESPACES and record.ns not in unexpected_record_ns_seen:
            unexpected_record_ns_seen.add(record.ns)
            if record.ns in declared_ns_set:
                pass
            else:
                issues.append(
                    WikiIssue(
                        code=ERR_WIKI_UNEXPECTED_NAMESPACE,
                        ns=record.ns,
                        pageid=record.pageid,
                        path=record.body_path,
                        detail=f"manifest pages contain non-active namespace ns{record.ns}",
                    )
                )
        if not _is_int(record.pageid) or record.pageid <= 0 or not _is_int(record.revid) or record.revid <= 0:
            issues.append(
                WikiIssue(
                    code=ERR_WIKI_PAGE_NOT_OK,
                    ns=record.ns,
                    pageid=record.pageid,
                    path=record.body_path,
                    detail=f"invalid pageid/revid: pageid={record.pageid!r}, revid={record.revid!r}",
                )
            )
        if not record.title:
            issues.append(
                WikiIssue(
                    code=ERR_WIKI_PAGE_NOT_OK,
                    ns=record.ns,
                    pageid=record.pageid,
                    path=record.body_path,
                    detail="empty page title in manifest",
                )
            )
        elif record.title in manifest_titles:
            issues.append(
                WikiIssue(
                    code=ERR_WIKI_PAGE_COUNT_MISMATCH,
                    ns=record.ns,
                    pageid=record.pageid,
                    path=record.body_path,
                    detail=f"duplicate title in manifest: {record.title!r} (pageid {manifest_titles[record.title]} and {record.pageid})",
                )
            )
        else:
            manifest_titles[record.title] = record.pageid

        if record.pageid in records_by_pageid:
            issues.append(
                WikiIssue(
                    code=ERR_WIKI_PAGE_COUNT_MISMATCH,
                    ns=record.ns,
                    pageid=record.pageid,
                    path=record.body_path,
                    detail=f"duplicate pageid in manifest: {record.pageid}",
                )
            )
        else:
            records_by_pageid[record.pageid] = record

        if not _is_valid_rel_body_path(record.body_path):
            issues.append(
                WikiIssue(
                    code=ERR_WIKI_PAGE_MISSING,
                    ns=record.ns,
                    pageid=record.pageid,
                    path=record.body_path,
                    detail=f"invalid body_path: {record.body_path!r}",
                )
            )
        if not _is_int(record.body_bytes) or record.body_bytes <= 0 or not _SHA256_RE.match(record.body_sha256):
            issues.append(
                WikiIssue(
                    code=ERR_WIKI_PAGE_MISSING,
                    ns=record.ns,
                    pageid=record.pageid,
                    path=record.body_path,
                    detail=f"invalid body_bytes/body_sha256 in manifest for pageid={record.pageid}",
                )
            )

    for ns in sorted(ACTIVE_WIKI_NAMESPACES):
        if manifest_ns_counts.get(ns, 0) == 0 and ns not in missing_declared_ns:
            issues.append(
                WikiIssue(
                    code=ERR_WIKI_NAMESPACE_MISSING,
                    ns=ns,
                    detail=f"manifest pages missing active namespace ns{ns}",
                )
            )

    parsed_ns_counts: Dict[int, int] = {}
    parsed_by_pageid: Dict[int, Any] = {}
    parsed_titles: Dict[str, int] = {}
    for page in pages:
        parsed_ns_counts[page.namespace] = parsed_ns_counts.get(page.namespace, 0) + 1
        if page.namespace not in ACTIVE_WIKI_NAMESPACES and page.namespace not in unexpected_record_ns_seen and page.namespace not in declared_ns_set:
            unexpected_record_ns_seen.add(page.namespace)
            issues.append(
                WikiIssue(
                    code=ERR_WIKI_UNEXPECTED_NAMESPACE,
                    ns=page.namespace,
                    pageid=page.pageid,
                    detail=f"parsed pages contain non-active namespace ns{page.namespace}",
                )
            )
        if page.pageid in parsed_by_pageid:
            issues.append(
                WikiIssue(
                    code=ERR_WIKI_PAGE_COUNT_MISMATCH,
                    ns=page.namespace,
                    pageid=page.pageid,
                    detail=f"duplicate pageid in parsed pages: {page.pageid}",
                )
            )
        else:
            parsed_by_pageid[page.pageid] = page
        if page.title:
            if page.title in parsed_titles:
                issues.append(
                    WikiIssue(
                        code=ERR_WIKI_PAGE_COUNT_MISMATCH,
                        ns=page.namespace,
                        pageid=page.pageid,
                        detail=f"duplicate title in parsed pages: {page.title!r}",
                    )
                )
            else:
                parsed_titles[page.title] = page.pageid

    if len(snapshot.pages) != len(pages) or set(records_by_pageid) != set(parsed_by_pageid):
        only_manifest = sorted(set(records_by_pageid) - set(parsed_by_pageid))
        only_parsed = sorted(set(parsed_by_pageid) - set(records_by_pageid))
        issues.append(
            WikiIssue(
                code=ERR_WIKI_PAGE_COUNT_MISMATCH,
                detail=(
                    f"manifest pages ({len(snapshot.pages)}) and parsed pages ({len(pages)}) mismatch: "
                    f"only_manifest={only_manifest[:5]}, only_parsed={only_parsed[:5]}"
                ),
            )
        )

    body_issue_keys: Set[Tuple[int, int]] = set()
    for issue in body_issues:
        body_issue_keys.add((issue.ns, issue.pageid))
        issues.append(
            WikiIssue(
                code=ERR_WIKI_PAGE_MISSING,
                path=issue.body_path,
                ns=issue.ns,
                pageid=issue.pageid,
                detail=issue.detail,
            )
        )

    for pageid in sorted(set(records_by_pageid) & set(parsed_by_pageid)):
        rec = records_by_pageid[pageid]
        parsed = parsed_by_pageid[pageid]
        if rec.ns != parsed.namespace or rec.title != parsed.title or rec.revid != parsed.revid:
            issues.append(
                WikiIssue(
                    code=ERR_WIKI_PAGE_NOT_OK,
                    path=rec.body_path,
                    ns=rec.ns,
                    pageid=pageid,
                    detail=(
                        f"manifest/parsed identity mismatch for pageid={pageid}: "
                        f"({rec.ns}, {rec.title!r}, r{rec.revid}) != "
                        f"({parsed.namespace}, {parsed.title!r}, r{parsed.revid})"
                    ),
                )
            )
        if (
            (rec.ns, pageid) not in body_issue_keys
            and parsed.raw_sha256
            and parsed.raw_sha256 != rec.body_sha256
        ):
            issues.append(
                WikiIssue(
                    code=ERR_WIKI_PAGE_MISSING,
                    path=rec.body_path,
                    ns=rec.ns,
                    pageid=pageid,
                    detail=f"parsed raw_sha256 mismatch for {rec.body_path}: {parsed.raw_sha256} != {rec.body_sha256}",
                )
            )

    for ns in sorted(declared_ns_set & ACTIVE_WIKI_NAMESPACES):
        declared_n = declared_ns_counts[ns]
        manifest_n = manifest_ns_counts.get(ns, 0)
        parsed_n = parsed_ns_counts.get(ns, 0)
        if declared_n is not None and (declared_n != manifest_n or declared_n != parsed_n):
            issues.append(
                WikiIssue(
                    code=ERR_WIKI_NAMESPACE_COUNT_MISMATCH,
                    ns=ns,
                    detail=f"ns{ns} declared scanned={declared_n}, manifest={manifest_n}, parsed={parsed_n}",
                )
            )

    totals = snapshot.totals if isinstance(snapshot.totals, dict) else {}
    total_pages = totals.get("pages")
    if not _is_int(total_pages) or total_pages != len(snapshot.pages) or total_pages != len(pages):
        issues.append(
            WikiIssue(
                code=ERR_WIKI_PAGE_COUNT_MISMATCH,
                detail=f"totals.pages={total_pages!r}, manifest_pages={len(snapshot.pages)}, parsed_pages={len(pages)}",
            )
        )
    total_removed = totals.get("removed")
    if not _is_int(total_removed) or total_removed < 0 or total_removed != declared_removed_total:
        issues.append(
            WikiIssue(
                code=ERR_WIKI_PAGE_COUNT_MISMATCH,
                detail=f"totals.removed={total_removed!r}, namespace_removed_sum={declared_removed_total}",
            )
        )

    for page in pages:
        if (page.namespace, page.pageid) in body_issue_keys:
            continue
        if page.status != "ok":
            rec = records_by_pageid.get(page.pageid)
            issues.append(
                WikiIssue(
                    code=ERR_WIKI_PAGE_NOT_OK,
                    path=rec.body_path if rec is not None else None,
                    ns=page.namespace,
                    pageid=page.pageid,
                    detail=f"ns{page.namespace} pageid={page.pageid} status={page.status!r}",
                )
            )

    return issues


def _check_sqlite_and_fts(conn: sqlite3.Connection) -> None:
    try:
        integrity_rows = conn.execute("PRAGMA integrity_check").fetchall()
    except sqlite3.Error as exc:
        raise SourcePolicyError(ERR_STAGING_INTEGRITY_FAILED, f"PRAGMA integrity_check failed: {exc}") from exc
    if len(integrity_rows) != 1 or integrity_rows[0][0] != "ok":
        raise SourcePolicyError(
            ERR_STAGING_INTEGRITY_FAILED,
            f"SQLite integrity check failed: {[tuple(r) for r in integrity_rows[:5]]}",
        )

    try:
        fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
    except sqlite3.Error as exc:
        raise SourcePolicyError(ERR_STAGING_INTEGRITY_FAILED, f"PRAGMA foreign_key_check failed: {exc}") from exc
    if fk_rows:
        sample = [tuple(r) for r in fk_rows[:5]]
        raise SourcePolicyError(
            ERR_STAGING_INTEGRITY_FAILED,
            f"foreign_key_check failed with {len(fk_rows)} violation(s): {sample}",
        )

    try:
        missing_rag = conn.execute(
            "SELECT chunk_id FROM rag_chunk EXCEPT SELECT chunk_id FROM rag_fts LIMIT 5"
        ).fetchall()
        extra_rag = conn.execute(
            "SELECT chunk_id FROM rag_fts EXCEPT SELECT chunk_id FROM rag_chunk LIMIT 5"
        ).fetchall()
        if missing_rag or extra_rag:
            raise SourcePolicyError(
                ERR_STAGING_INTEGRITY_FAILED,
                f"rag_fts out of sync with rag_chunk (missing={[r[0] for r in missing_rag]}, extra={[r[0] for r in extra_rag]})",
            )
        dup_rag = conn.execute(
            "SELECT chunk_id FROM rag_fts GROUP BY chunk_id HAVING COUNT(*) > 1 LIMIT 5"
        ).fetchall()
        if dup_rag:
            raise SourcePolicyError(
                ERR_STAGING_INTEGRITY_FAILED,
                f"rag_fts has duplicate chunk_id entries: {[r[0] for r in dup_rag]}",
            )
        mismatch_rag = conn.execute(
            """
            SELECT rc.chunk_id
            FROM rag_chunk rc
            JOIN rag_fts rf ON rf.chunk_id = rc.chunk_id
            WHERE COALESCE(rf.body_seg, '') != COALESCE(rc.seg_tokens, '')
            LIMIT 5
            """
        ).fetchall()
        if mismatch_rag:
            raise SourcePolicyError(
                ERR_STAGING_INTEGRITY_FAILED,
                f"rag_fts body_seg content mismatch with rag_chunk.seg_tokens: chunk_ids={[r[0] for r in mismatch_rag]}",
            )
        # rank=1 checks the external content table as well as the token index.
        for tbl in ("chunk_fts", "rag_fts"):
            try:
                conn.execute(f"INSERT INTO {tbl}({tbl}, rank) VALUES('integrity-check', 1)")
            except sqlite3.Error as exc:
                raise SourcePolicyError(
                    ERR_STAGING_INTEGRITY_FAILED,
                    f"{tbl} full integrity-check failed (a writable staging connection is required): {exc}",
                ) from exc
    except sqlite3.Error as exc:
        raise SourcePolicyError(ERR_STAGING_INTEGRITY_FAILED, f"FTS integrity check failed: {exc}") from exc


def _read_and_check_meta(conn: sqlite3.Connection, *, source_mode: str) -> None:
    try:
        version_row = conn.execute("PRAGMA user_version").fetchone()
    except sqlite3.Error as exc:
        raise SourcePolicyError(ERR_STAGING_INTEGRITY_FAILED, f"cannot read PRAGMA user_version: {exc}") from exc
    user_version = int(version_row[0]) if version_row else 0
    if user_version != EXPECTED_DB_USER_VERSION:
        raise SourcePolicyError(
            ERR_SOURCE_POLICY_MISMATCH if user_version in (1, 2) else ERR_STAGING_INTEGRITY_FAILED,
            f"schema user_version={user_version!r}, expected {EXPECTED_DB_USER_VERSION}",
        )

    try:
        meta_rows = conn.execute("SELECT key, value FROM meta").fetchall()
    except sqlite3.Error as exc:
        raise SourcePolicyError(ERR_STAGING_INTEGRITY_FAILED, f"meta table unreadable: {exc}") from exc

    meta: Dict[str, Any] = {}
    for row in meta_rows:
        key = row[0]
        raw_val = row[1]
        try:
            meta[str(key)] = json.loads(raw_val)
        except (TypeError, json.JSONDecodeError) as exc:
            raise SourcePolicyError(
                ERR_STAGING_INTEGRITY_FAILED,
                f"meta[{key!r}] invalid JSON: {exc}",
            ) from exc

    if meta.get("source_policy") != SOURCE_POLICY:
        raise SourcePolicyError(
            ERR_SOURCE_POLICY_MISMATCH,
            f"meta.source_policy={meta.get('source_policy')!r}, expected {SOURCE_POLICY!r}",
        )
    if meta.get("source_mode") != source_mode:
        raise SourcePolicyError(
            ERR_SOURCE_POLICY_MISMATCH,
            f"meta.source_mode={meta.get('source_mode')!r}, expected {source_mode!r}",
        )


def _check_article_and_entity(conn: sqlite3.Connection, *, source_mode: str) -> None:
    sigil_rows = conn.execute(
        """
        SELECT content_id, source, source_ns, source_key, entity_kind, doc_role
        FROM article
        WHERE (content_id >= ? AND content_id < ?)
           OR source_ns = '3002'
           OR source_key LIKE '3002:%'
           OR (source = ? AND (entity_kind = 'sigil' OR doc_role = 'sigil'
                               OR tree_path LIKE '%/sigil%' OR source_url LIKE '%秘纹详情%'))
        LIMIT 5
        """,
        (DEPRECATED_SIGIL_CID_MIN, DEPRECATED_SIGIL_CID_MAX, SOURCE_XTLRWIKI),
    ).fetchall()
    if sigil_rows:
        first = tuple(sigil_rows[0])
        raise SourcePolicyError(
            ERR_WIKI_SIGIL_CONTAMINATION,
            f"article contains deprecated wiki sigil (ns3002) data: {first}",
        )

    bad_sources = conn.execute(
        "SELECT content_id, source FROM article WHERE source NOT IN (?, ?) LIMIT 5",
        (SOURCE_GAMEKEE, SOURCE_XTLRWIKI),
    ).fetchall()
    if bad_sources:
        raise SourcePolicyError(
            ERR_STAGING_INTEGRITY_FAILED,
            f"article contains unknown source: {tuple(bad_sources[0])}",
        )

    avail_placeholders = ", ".join("?" for _ in PUBLISHABLE_ARTICLE_AVAILABILITIES)
    bad_avail = conn.execute(
        f"""
        SELECT content_id, source, availability, title, notes_json
        FROM article
        WHERE availability NOT IN ({avail_placeholders})
        LIMIT 5
        """,
        tuple(sorted(PUBLISHABLE_ARTICLE_AVAILABILITIES)),
    ).fetchall()
    if bad_avail:
        cid_val, src_val, avail_val, title_val, notes_raw = (
            bad_avail[0][0],
            bad_avail[0][1],
            bad_avail[0][2],
            bad_avail[0][3],
            bad_avail[0][4],
        )
        note_detail = ""
        if notes_raw:
            try:
                parsed_notes = json.loads(notes_raw)
                if isinstance(parsed_notes, list) and parsed_notes and isinstance(parsed_notes[0], dict):
                    first_note = parsed_notes[0]
                    note_detail = (
                        f" note=({first_note.get('code') or ''}"
                        f"@{first_note.get('path') or '/'}: {first_note.get('detail') or ''})"
                    )
            except (TypeError, json.JSONDecodeError):
                pass
        raise SourcePolicyError(
            ERR_STAGING_INTEGRITY_FAILED,
            f"article contains non-publishable availability: cid={cid_val} source={src_val!r} "
            f"availability={avail_val!r} title={title_val!r}{note_detail}",
        )

    if source_mode == SOURCE_MODE_GAMEKEE_ONLY:
        wiki_rows = conn.execute(
            "SELECT content_id, source_ns, source_key FROM article WHERE source = ? LIMIT 5",
            (SOURCE_XTLRWIKI,),
        ).fetchall()
        if wiki_rows:
            raise SourcePolicyError(
                ERR_SOURCE_POLICY_MISMATCH,
                f"gamekee_only staging contains xtlrwiki article: {tuple(wiki_rows[0])}",
            )
    else:
        ns_rows = conn.execute(
            "SELECT DISTINCT source_ns FROM article WHERE source = ?",
            (SOURCE_XTLRWIKI,),
        ).fetchall()
        found_ns = {str(row[0]) for row in ns_rows}
        expected_ns_strs = {str(ns) for ns in ACTIVE_WIKI_NAMESPACES}
        unexpected = sorted(found_ns - expected_ns_strs)
        if unexpected:
            raise SourcePolicyError(
                ERR_WIKI_UNEXPECTED_NAMESPACE,
                f"article contains unexpected xtlrwiki namespaces: {unexpected}",
            )
        missing = sorted(expected_ns_strs - found_ns)
        if missing:
            raise SourcePolicyError(
                ERR_WIKI_NAMESPACE_MISSING,
                f"dual staging missing xtlrwiki namespaces in article: {missing}",
            )

    sigil_entities = conn.execute(
        """
        SELECT entity_id, source_key, content_id
        FROM entity
        WHERE source_key LIKE 'sigil:wiki:%'
           OR (content_id >= ? AND content_id < ?)
        LIMIT 5
        """,
        (DEPRECATED_SIGIL_CID_MIN, DEPRECATED_SIGIL_CID_MAX),
    ).fetchall()
    if sigil_entities:
        raise SourcePolicyError(
            ERR_WIKI_SIGIL_CONTAMINATION,
            f"entity contains wiki sigil entry: {tuple(sigil_entities[0])}",
        )

    if source_mode == SOURCE_MODE_GAMEKEE_ONLY:
        wiki_entities = conn.execute(
            "SELECT entity_id, source_key FROM entity WHERE source_key LIKE '%:wiki:%' LIMIT 5"
        ).fetchall()
        if wiki_entities:
            raise SourcePolicyError(
                ERR_SOURCE_POLICY_MISMATCH,
                f"gamekee_only staging contains wiki entity: {tuple(wiki_entities[0])}",
            )


def _check_facts_and_evidence(conn: sqlite3.Connection, *, source_mode: str) -> None:
    sigil_facts = conn.execute(
        """
        SELECT f.fact_id, f.entity_id, f.field_key, f.source, f.content_id
        FROM fact f
        LEFT JOIN entity e ON e.entity_id = f.entity_id
        WHERE (f.content_id >= ? AND f.content_id < ?)
           OR (f.source = ? AND (f.field_key LIKE 'sigil.%' OR e.kind = 'sigil'))
        LIMIT 5
        """,
        (DEPRECATED_SIGIL_CID_MIN, DEPRECATED_SIGIL_CID_MAX, SOURCE_XTLRWIKI),
    ).fetchall()
    if sigil_facts:
        raise SourcePolicyError(
            ERR_WIKI_SIGIL_CONTAMINATION,
            f"fact contains wiki sigil contamination: {tuple(sigil_facts[0])}",
        )

    bad_fact_sources = conn.execute(
        "SELECT fact_id, source FROM fact WHERE source NOT IN (?, ?) LIMIT 5",
        (SOURCE_GAMEKEE, SOURCE_XTLRWIKI),
    ).fetchall()
    if bad_fact_sources:
        raise SourcePolicyError(
            ERR_STAGING_INTEGRITY_FAILED,
            f"fact contains unknown source: {tuple(bad_fact_sources[0])}",
        )

    if source_mode == SOURCE_MODE_GAMEKEE_ONLY:
        wiki_facts = conn.execute(
            "SELECT fact_id, field_key, content_id FROM fact WHERE source = ? LIMIT 5",
            (SOURCE_XTLRWIKI,),
        ).fetchall()
        if wiki_facts:
            raise SourcePolicyError(
                ERR_SOURCE_POLICY_MISMATCH,
                f"gamekee_only staging contains xtlrwiki fact: {tuple(wiki_facts[0])}",
            )

    missing_evidence = conn.execute(
        """
        SELECT f.fact_id, f.source, f.content_id
        FROM fact f
        WHERE NOT EXISTS (
            SELECT 1 FROM source_evidence se
            WHERE se.fact_id = f.fact_id
              AND se.source = f.source
              AND se.content_id = f.content_id
              AND se.is_primary = 1
              AND se.revoked = 0
        )
        LIMIT 5
        """
    ).fetchall()
    if missing_evidence:
        raise SourcePolicyError(
            ERR_STAGING_INTEGRITY_FAILED,
            f"fact missing primary non-revoked source_evidence: {tuple(missing_evidence[0])}",
        )

    sigil_evidence = conn.execute(
        """
        SELECT se.evidence_id, se.fact_id, se.source, se.content_id
        FROM source_evidence se
        LEFT JOIN fact f ON f.fact_id = se.fact_id
        LEFT JOIN entity e ON e.entity_id = f.entity_id
        WHERE (se.content_id >= ? AND se.content_id < ?)
           OR (se.source = ? AND (f.field_key LIKE 'sigil.%' OR e.kind = 'sigil'))
        LIMIT 5
        """,
        (DEPRECATED_SIGIL_CID_MIN, DEPRECATED_SIGIL_CID_MAX, SOURCE_XTLRWIKI),
    ).fetchall()
    if sigil_evidence:
        raise SourcePolicyError(
            ERR_WIKI_SIGIL_CONTAMINATION,
            f"source_evidence contains wiki sigil contamination: {tuple(sigil_evidence[0])}",
        )

    bad_ev_sources = conn.execute(
        "SELECT evidence_id, source FROM source_evidence WHERE source NOT IN (?, ?) LIMIT 5",
        (SOURCE_GAMEKEE, SOURCE_XTLRWIKI),
    ).fetchall()
    if bad_ev_sources:
        raise SourcePolicyError(
            ERR_STAGING_INTEGRITY_FAILED,
            f"source_evidence contains unknown source: {tuple(bad_ev_sources[0])}",
        )

    if source_mode == SOURCE_MODE_GAMEKEE_ONLY:
        wiki_ev = conn.execute(
            "SELECT evidence_id, fact_id, content_id FROM source_evidence WHERE source = ? LIMIT 5",
            (SOURCE_XTLRWIKI,),
        ).fetchall()
        if wiki_ev:
            raise SourcePolicyError(
                ERR_SOURCE_POLICY_MISMATCH,
                f"gamekee_only staging contains xtlrwiki source_evidence: {tuple(wiki_ev[0])}",
            )


def _check_source_conflicts(conn: sqlite3.Connection, *, source_mode: str) -> None:
    sigil_conflicts = conn.execute(
        """
        SELECT sc.conflict_id, sc.field_key, sc.winner_source, sc.winner_content_id,
               sc.loser_source, sc.loser_content_id
        FROM source_conflict sc
        LEFT JOIN entity e ON e.entity_id = sc.entity_id
        WHERE (sc.winner_content_id >= ? AND sc.winner_content_id < ?)
           OR (sc.loser_content_id IS NOT NULL AND sc.loser_content_id >= ? AND sc.loser_content_id < ?)
           OR ((sc.winner_source = ? OR sc.loser_source = ?)
               AND (sc.field_key LIKE 'sigil.%' OR e.kind = 'sigil'))
        LIMIT 5
        """,
        (
            DEPRECATED_SIGIL_CID_MIN,
            DEPRECATED_SIGIL_CID_MAX,
            DEPRECATED_SIGIL_CID_MIN,
            DEPRECATED_SIGIL_CID_MAX,
            SOURCE_XTLRWIKI,
            SOURCE_XTLRWIKI,
        ),
    ).fetchall()
    if sigil_conflicts:
        raise SourcePolicyError(
            ERR_WIKI_SIGIL_CONTAMINATION,
            f"source_conflict contains wiki sigil contamination: {tuple(sigil_conflicts[0])}",
        )

    bad_conflict_sources = conn.execute(
        """
        SELECT conflict_id, winner_source, loser_source
        FROM source_conflict
        WHERE winner_source NOT IN (?, ?) OR loser_source NOT IN (?, ?)
        LIMIT 5
        """,
        (SOURCE_GAMEKEE, SOURCE_XTLRWIKI, SOURCE_GAMEKEE, SOURCE_XTLRWIKI),
    ).fetchall()
    if bad_conflict_sources:
        raise SourcePolicyError(
            ERR_STAGING_INTEGRITY_FAILED,
            f"source_conflict contains unknown source: {tuple(bad_conflict_sources[0])}",
        )

    if source_mode == SOURCE_MODE_GAMEKEE_ONLY:
        wiki_conflicts = conn.execute(
            """
            SELECT conflict_id, winner_source, loser_source
            FROM source_conflict
            WHERE winner_source = ? OR loser_source = ?
            LIMIT 5
            """,
            (SOURCE_XTLRWIKI, SOURCE_XTLRWIKI),
        ).fetchall()
        if wiki_conflicts:
            raise SourcePolicyError(
                ERR_SOURCE_POLICY_MISMATCH,
                f"gamekee_only staging contains xtlrwiki source_conflict: {tuple(wiki_conflicts[0])}",
            )

    orphan_conflicts = conn.execute(
        """
        SELECT sc.conflict_id
        FROM source_conflict sc
        WHERE (sc.fact_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM fact f WHERE f.fact_id = sc.fact_id))
           OR (sc.entity_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM entity e WHERE e.entity_id = sc.entity_id))
           OR NOT EXISTS (SELECT 1 FROM article a WHERE a.content_id = sc.winner_content_id)
           OR (sc.loser_content_id IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM article a WHERE a.content_id = sc.loser_content_id))
        LIMIT 5
        """
    ).fetchall()
    if orphan_conflicts:
        raise SourcePolicyError(
            ERR_STAGING_INTEGRITY_FAILED,
            f"source_conflict contains dangling reference: conflict_id={orphan_conflicts[0][0]}",
        )


def _check_rag_and_chunks(conn: sqlite3.Connection, *, source_mode: str) -> None:
    sigil_docs = conn.execute(
        """
        SELECT doc_id, doc_key, doc_kind, source, content_id
        FROM rag_doc
        WHERE (content_id IS NOT NULL AND content_id >= ? AND content_id < ?)
           OR (source = ? AND (doc_kind = 'sigil' OR tree_path LIKE '%/sigil%'
                               OR source_url LIKE '%秘纹详情%' OR doc_key LIKE '%:3002:%'
                               OR doc_key LIKE 'sigil:wiki:%'))
        LIMIT 5
        """,
        (DEPRECATED_SIGIL_CID_MIN, DEPRECATED_SIGIL_CID_MAX, SOURCE_XTLRWIKI),
    ).fetchall()
    if sigil_docs:
        raise SourcePolicyError(
            ERR_WIKI_SIGIL_CONTAMINATION,
            f"rag_doc contains wiki sigil contamination: {tuple(sigil_docs[0])}",
        )

    bad_doc_sources = conn.execute(
        "SELECT doc_id, source FROM rag_doc WHERE source NOT IN (?, ?) LIMIT 5",
        (SOURCE_GAMEKEE, SOURCE_XTLRWIKI),
    ).fetchall()
    if bad_doc_sources:
        raise SourcePolicyError(
            ERR_STAGING_INTEGRITY_FAILED,
            f"rag_doc contains unknown source: {tuple(bad_doc_sources[0])}",
        )

    if source_mode == SOURCE_MODE_GAMEKEE_ONLY:
        wiki_docs = conn.execute(
            "SELECT doc_id, doc_key FROM rag_doc WHERE source = ? LIMIT 5",
            (SOURCE_XTLRWIKI,),
        ).fetchall()
        if wiki_docs:
            raise SourcePolicyError(
                ERR_SOURCE_POLICY_MISMATCH,
                f"gamekee_only staging contains xtlrwiki rag_doc: {tuple(wiki_docs[0])}",
            )

    orphan_docs = conn.execute(
        """
        SELECT rd.doc_id
        FROM rag_doc rd
        WHERE (rd.content_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM article a WHERE a.content_id = rd.content_id))
           OR (rd.entity_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM entity e WHERE e.entity_id = rd.entity_id))
        LIMIT 5
        """
    ).fetchall()
    if orphan_docs:
        raise SourcePolicyError(
            ERR_STAGING_INTEGRITY_FAILED,
            f"rag_doc contains dangling content_id/entity_id: doc_id={orphan_docs[0][0]}",
        )

    sigil_chunks = conn.execute(
        """
        SELECT rc.chunk_id, rc.doc_id, rc.source, rc.content_id
        FROM rag_chunk rc
        LEFT JOIN rag_doc rd ON rd.doc_id = rc.doc_id
        WHERE (rc.content_id IS NOT NULL AND rc.content_id >= ? AND rc.content_id < ?)
           OR (rc.source = ? AND (rc.heading_path LIKE '%秘纹详情%'
                                  OR rd.doc_kind = 'sigil'
                                  OR rd.tree_path LIKE '%/sigil%'
                                  OR rd.source_url LIKE '%秘纹详情%'))
        LIMIT 5
        """,
        (DEPRECATED_SIGIL_CID_MIN, DEPRECATED_SIGIL_CID_MAX, SOURCE_XTLRWIKI),
    ).fetchall()
    if sigil_chunks:
        raise SourcePolicyError(
            ERR_WIKI_SIGIL_CONTAMINATION,
            f"rag_chunk contains wiki sigil contamination: {tuple(sigil_chunks[0])}",
        )

    bad_rchunk_sources = conn.execute(
        "SELECT chunk_id, source FROM rag_chunk WHERE source NOT IN (?, ?) LIMIT 5",
        (SOURCE_GAMEKEE, SOURCE_XTLRWIKI),
    ).fetchall()
    if bad_rchunk_sources:
        raise SourcePolicyError(
            ERR_STAGING_INTEGRITY_FAILED,
            f"rag_chunk contains unknown source: {tuple(bad_rchunk_sources[0])}",
        )

    if source_mode == SOURCE_MODE_GAMEKEE_ONLY:
        wiki_rchunks = conn.execute(
            "SELECT chunk_id, doc_id FROM rag_chunk WHERE source = ? LIMIT 5",
            (SOURCE_XTLRWIKI,),
        ).fetchall()
        if wiki_rchunks:
            raise SourcePolicyError(
                ERR_SOURCE_POLICY_MISMATCH,
                f"gamekee_only staging contains xtlrwiki rag_chunk: {tuple(wiki_rchunks[0])}",
            )

    orphan_rchunks = conn.execute(
        """
        SELECT rc.chunk_id
        FROM rag_chunk rc
        WHERE rc.content_id IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM article a WHERE a.content_id = rc.content_id)
        LIMIT 5
        """
    ).fetchall()
    if orphan_rchunks:
        raise SourcePolicyError(
            ERR_STAGING_INTEGRITY_FAILED,
            f"rag_chunk contains dangling content_id: chunk_id={orphan_rchunks[0][0]}",
        )

    sigil_raw_chunks = conn.execute(
        "SELECT chunk_id, content_id, source FROM chunk WHERE content_id >= ? AND content_id < ? LIMIT 5",
        (DEPRECATED_SIGIL_CID_MIN, DEPRECATED_SIGIL_CID_MAX),
    ).fetchall()
    if sigil_raw_chunks:
        raise SourcePolicyError(
            ERR_WIKI_SIGIL_CONTAMINATION,
            f"chunk contains wiki sigil contamination: {tuple(sigil_raw_chunks[0])}",
        )

    bad_raw_chunk_sources = conn.execute(
        "SELECT chunk_id, source FROM chunk WHERE source NOT IN (?, ?) LIMIT 5",
        (SOURCE_GAMEKEE, SOURCE_XTLRWIKI),
    ).fetchall()
    if bad_raw_chunk_sources:
        raise SourcePolicyError(
            ERR_STAGING_INTEGRITY_FAILED,
            f"chunk contains unknown source: {tuple(bad_raw_chunk_sources[0])}",
        )

    if source_mode == SOURCE_MODE_GAMEKEE_ONLY:
        wiki_raw_chunks = conn.execute(
            "SELECT chunk_id, content_id FROM chunk WHERE source = ? LIMIT 5",
            (SOURCE_XTLRWIKI,),
        ).fetchall()
        if wiki_raw_chunks:
            raise SourcePolicyError(
                ERR_SOURCE_POLICY_MISMATCH,
                f"gamekee_only staging contains xtlrwiki chunk: {tuple(wiki_raw_chunks[0])}",
            )


def validate_staging(conn: sqlite3.Connection, *, source_mode: str) -> None:
    """用可写 staging 连接校验策略、完整性、外键、FTS 与无跨源/秘纹污染。"""
    if source_mode not in ALLOWED_SOURCE_MODES:
        raise SourcePolicyError(
            ERR_SOURCE_POLICY_MISMATCH,
            f"invalid source_mode={source_mode!r}, expected one of {sorted(ALLOWED_SOURCE_MODES)}",
        )
    _read_and_check_meta(conn, source_mode=source_mode)
    _check_sqlite_and_fts(conn)
    _check_article_and_entity(conn, source_mode=source_mode)
    _check_facts_and_evidence(conn, source_mode=source_mode)
    _check_source_conflicts(conn, source_mode=source_mode)
    _check_rag_and_chunks(conn, source_mode=source_mode)
