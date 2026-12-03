# -*- coding: utf-8 -*-
"""1.6.1 只读判题重放脚本（WP6）。

按只读模式（SQLite URI `?mode=ro`）打开指定资料库并逐题执行 `what_rag.query_text`
（显式关闭向量检索，走 `lexical_only` / `structured`），校验声明的所有期望字段，
将逐题结果（含完整 `report`）以 JSON 输出到 stdout；任意失败或缺输入均以非零码退出。

用法：
    python -B tools/what_replay_161.py --db <path> --cases <json> --round 1|2
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import argparse
import json
import re
import sqlite3
import sys

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import what_rag  # noqa: E402
import what_source_policy  # noqa: E402

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_INPUT_ERROR = 2


def open_readonly_db(db_path: Path) -> sqlite3.Connection:
    """以 SQLite 只读 URI（`mode=ro`）打开库，并校验 schema 与来源策略。"""
    if not db_path.is_file():
        raise FileNotFoundError(f"资料库文件不存在: {db_path}")
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA trusted_schema = OFF")
        ver_row = conn.execute("PRAGMA user_version").fetchone()
        user_version = int(ver_row[0]) if ver_row else 0
        if user_version == 3:
            meta_rows = conn.execute(
                "SELECT key, value FROM meta WHERE key IN ('source_policy', 'source_mode')"
            ).fetchall()
            meta: Dict[str, Any] = {}
            for row in meta_rows:
                try:
                    meta[str(row["key"])] = json.loads(row["value"])
                except (TypeError, json.JSONDecodeError):
                    meta[str(row["key"])] = None
            if meta.get("source_policy") != what_source_policy.SOURCE_POLICY:
                raise what_source_policy.SourcePolicyError(
                    what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
                    f"db meta.source_policy={meta.get('source_policy')!r}, "
                    f"expected {what_source_policy.SOURCE_POLICY!r}",
                )
        elif user_version != 2:
            raise ValueError(f"不支持的资料库 schema user_version={user_version!r}")
    except Exception:
        conn.close()
        raise
    return conn


def load_cases(cases_path: Path, *, target_round: int) -> List[Dict[str, Any]]:
    """读取并校验题目 JSON，按 `round` 过滤；空集或结构错误一律抛异常。"""
    if not cases_path.is_file():
        raise FileNotFoundError(f"题库文件不存在: {cases_path}")
    raw = json.loads(cases_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw:
        raise ValueError("题库 JSON 必须是非空数组")

    selected: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"第 {idx} 题不是 JSON 对象")
        cid = item.get("id")
        query = item.get("query")
        rnd = item.get("round")
        expect = item.get("expect")
        if not isinstance(cid, str) or not cid.strip():
            raise ValueError(f"第 {idx} 题缺少有效 id")
        if cid in seen_ids:
            raise ValueError(f"题目 id 重复: {cid!r}")
        seen_ids.add(cid)
        if not isinstance(query, str) or not query.strip():
            raise ValueError(f"题目 {cid!r} 缺少有效 query")
        if isinstance(rnd, bool) or not isinstance(rnd, int) or rnd not in (1, 2):
            raise ValueError(f"题目 {cid!r} round 非法: {rnd!r}")
        if not isinstance(expect, dict):
            raise ValueError(f"题目 {cid!r} 缺少 expect 对象")
        status = expect.get("status")
        if not isinstance(status, str) or not status.strip():
            raise ValueError(f"题目 {cid!r} expect.status 必须为非空字符串")
        if rnd == target_round:
            selected.append(item)

    if not selected:
        raise ValueError(f"题库中没有 round={target_round} 的题目")
    return selected


def _number_in_text(num: Any, text: str) -> bool:
    token = str(num).strip()
    if not token:
        return False
    escaped = re.escape(token)
    prefix = r"(?<![0-9.])" if token[0].isdigit() else ""
    if token[-1].isdigit():
        suffix = r"(?![0-9.])" if "." not in token else r"(?!\d)"
    else:
        suffix = ""
    return re.search(prefix + escaped + suffix, text) is not None


def _level_in_text(level: Any, text: str) -> bool:
    if isinstance(level, bool):
        return False
    if isinstance(level, int):
        patterns = (
            rf"(?<![A-Za-z0-9])Lv\.?\s*{level}(?!\d)",
            rf"(?<!\d){level}\s*级(?!\d)",
        )
        return any(re.search(pat, text, re.IGNORECASE) is not None for pat in patterns)
    token = str(level).strip()
    return bool(token) and token in text


def evaluate_expect(expect: Dict[str, Any], report: what_rag.QueryReport) -> List[str]:
    """逐项核对 `expect` 声明的所有约束，返回失败原因列表（空列表代表通过）。"""
    failures: List[str] = []
    evidence = report.evidence_text or report.content or ""
    display = report.content or ""
    urls_list = [str(u) for u in (report.urls or [])]
    all_surfaces = "\n".join([display, evidence, *urls_list])

    expected_status = str(expect["status"])
    if report.status != expected_status:
        failures.append(f"status mismatch: expected {expected_status!r}, got {report.status!r}")

    if "subjects" in expect and expect["subjects"] is not None:
        subjects = expect["subjects"]
        if not isinstance(subjects, list):
            failures.append("expect.subjects must be a list")
        else:
            for subj in subjects:
                s = str(subj)
                if not s or s not in evidence:
                    failures.append(f"missing subject: {s!r}")

    if "matched_cids" in expect and expect["matched_cids"] is not None:
        expected_cids = expect["matched_cids"]
        if not isinstance(expected_cids, list):
            failures.append("expect.matched_cids must be a list")
        else:
            actual_cids = [int(x) for x in (report.matched_cids or [])]
            if not expected_cids:
                if actual_cids:
                    failures.append(f"expected empty matched_cids, got {actual_cids!r}")
            else:
                for raw_cid in expected_cids:
                    cid = int(raw_cid)
                    if cid not in actual_cids:
                        failures.append(
                            f"missing matched_cid: {cid} (actual={actual_cids!r})"
                        )

    if "fields" in expect and expect["fields"] is not None:
        fields = expect["fields"]
        if not isinstance(fields, list):
            failures.append("expect.fields must be a list")
        else:
            for fk in fields:
                token = str(fk)
                if not token or token not in evidence:
                    failures.append(f"missing field token: {token!r}")

    if "levels" in expect and expect["levels"] is not None:
        levels = expect["levels"]
        if not isinstance(levels, list):
            failures.append("expect.levels must be a list")
        else:
            for lv in levels:
                if not _level_in_text(lv, evidence):
                    failures.append(f"missing level: {lv!r}")

    if "numbers" in expect and expect["numbers"] is not None:
        numbers = expect["numbers"]
        if not isinstance(numbers, list):
            failures.append("expect.numbers must be a list")
        else:
            for num in numbers:
                if not _number_in_text(num, evidence):
                    failures.append(f"missing number: {num!r}")

    if "required_urls" in expect and expect["required_urls"] is not None:
        req_urls = expect["required_urls"]
        if not isinstance(req_urls, list):
            failures.append("expect.required_urls must be a list")
        else:
            for raw_url in req_urls:
                u = str(raw_url).strip()
                if not u:
                    failures.append("empty entry in expect.required_urls")
                    continue
                in_urls = any(u == actual or u in actual for actual in urls_list)
                in_evidence = u in evidence
                if not (in_urls or in_evidence):
                    failures.append(f"missing required_url: {u!r}")

    if "forbidden" in expect and expect["forbidden"] is not None:
        forbidden = expect["forbidden"]
        if not isinstance(forbidden, list):
            failures.append("expect.forbidden must be a list")
        else:
            for raw_bad in forbidden:
                bad = str(raw_bad)
                if bad and bad in all_surfaces:
                    failures.append(f"forbidden text present: {bad!r}")

    return failures


def _report_to_dict(report: what_rag.QueryReport) -> Dict[str, Any]:
    return {
        "status": report.status,
        "search_mode": report.search_mode,
        "degraded_reason": report.degraded_reason,
        "matched_cids": list(report.matched_cids or []),
        "urls": list(report.urls or []),
        "content": report.content,
        "evidence_text": report.evidence_text,
    }


def run_replay(
    *,
    db_path: Path,
    cases_path: Path,
    target_round: int,
) -> Tuple[int, Dict[str, Any]]:
    """执行判题重放，返回 `(exit_code, payload_dict)`。"""
    cases = load_cases(cases_path, target_round=target_round)
    what_rag.clear_runtime_caches()
    conn = open_readonly_db(db_path)
    results: List[Dict[str, Any]] = []
    passed_count = 0
    try:
        for case in cases:
            report = what_rag.query_text(
                conn,
                case["query"],
                search_mode="lexical_only",
                degraded_reason="embedding_disabled",
            )
            failures = evaluate_expect(case["expect"], report)
            passed = len(failures) == 0
            if passed:
                passed_count += 1
            results.append(
                {
                    "id": case["id"],
                    "round": case["round"],
                    "query": case["query"],
                    "passed": passed,
                    "failures": failures,
                    "expect": case["expect"],
                    "report": _report_to_dict(report),
                }
            )
    finally:
        conn.close()
        what_rag.clear_runtime_caches()

    failed_count = len(results) - passed_count
    payload = {
        "ok": failed_count == 0,
        "db": str(db_path),
        "cases_file": str(cases_path),
        "round": target_round,
        "total": len(results),
        "passed": passed_count,
        "failed": failed_count,
        "results": results,
    }
    return (EXIT_OK if failed_count == 0 else EXIT_FAILED), payload


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="1.6.1 只读判题重放工具")
    parser.add_argument("--db", required=True, help="SQLite 资料库路径（只读打开）")
    parser.add_argument("--cases", required=True, help="题目 JSON 路径")
    parser.add_argument("--round", required=True, type=int, choices=(1, 2), help="重放轮次（1 或 2）")
    args = parser.parse_args(argv)

    try:
        rc, payload = run_replay(
            db_path=Path(args.db),
            cases_path=Path(args.cases),
            target_round=int(args.round),
        )
    except Exception as exc:
        err_payload = {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "db": str(args.db),
            "cases_file": str(args.cases),
            "round": int(args.round),
        }
        print(json.dumps(err_payload, ensure_ascii=False, indent=2), file=sys.stderr)
        return EXIT_INPUT_ERROR

    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
