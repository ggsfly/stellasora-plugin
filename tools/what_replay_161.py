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
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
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


def load_cases(
    cases_path: Path,
    *,
    target_round: int,
    only_round: bool = False,
) -> List[Dict[str, Any]]:
    """读取并校验题目 JSON；默认 `--round 2` 全重跑 Round 1 + Round 2（`only_round=True` 仅跑当轮）。"""
    if not cases_path.is_file():
        raise FileNotFoundError(f"题库文件不存在: {cases_path}")
    raw = json.loads(cases_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw:
        raise ValueError("题库 JSON 必须是非空数组")

    selected: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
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
        if (rnd == target_round) if only_round else (rnd <= target_round):
            selected.append(item)

    if not selected or not any(c["round"] == target_round for c in selected):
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


def _split_evidence_sections(evidence: str) -> Tuple[str, List[str], List[str]]:
    """从 `evidence_text` 拆出 `(subject_line, fact_blocks, note_lines)`，避免跨段/跨行拼凑。"""
    subject_line = ""
    fact_blocks: List[str] = []
    note_lines: List[str] = []
    for raw_line in evidence.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("状态：") or line.startswith("出处链接："):
            continue
        if line.startswith("对象："):
            subject_line = line
            continue
        if line.startswith("注意："):
            note_lines.append(line)
            continue
        if raw_line.startswith("  · ") and fact_blocks:
            fact_blocks[-1] = f"{fact_blocks[-1]}\n{line}"
        else:
            fact_blocks.append(line)
    return subject_line, fact_blocks, note_lines


def _block_matches_rule(rule: Any, block: str) -> bool:
    if isinstance(rule, list):
        return all(bool(str(tok)) and str(tok) in block for tok in rule)
    if not isinstance(rule, dict):
        return False
    subjs: List[str] = []
    if rule.get("subject"):
        subjs.append(str(rule["subject"]))
    if isinstance(rule.get("subjects"), list):
        subjs.extend(str(x) for x in rule["subjects"])
    for s in subjs:
        if not s or s not in block:
            return False
    for fk in rule.get("fields") or ():
        token = str(fk)
        if not token or token not in block:
            return False
    for lv in rule.get("levels") or ():
        if not _level_in_text(lv, block):
            return False
    for num in rule.get("numbers") or ():
        if not _number_in_text(num, block):
            return False
    for tok in rule.get("tokens") or ():
        token = str(tok)
        if not token or token not in block:
            return False
    return True


def evaluate_expect(expect: Dict[str, Any], report: what_rag.QueryReport) -> List[str]:
    """逐项核对 `expect` 声明的所有约束，支持行级/段级共现与 `matched_cids` 精准约束。"""
    failures: List[str] = []
    evidence = report.evidence_text or report.content or ""
    display = report.content or ""
    urls_list = [str(u) for u in (report.urls or [])]
    all_surfaces = "\n".join([display, evidence, *urls_list])
    subject_line, fact_blocks, note_lines = _split_evidence_sections(evidence)
    fact_surface = "\n".join(fact_blocks) if fact_blocks else evidence

    expected_status = str(expect["status"])
    if report.status != expected_status:
        failures.append(f"status mismatch: expected {expected_status!r}, got {report.status!r}")

    expected_subjects: List[str] = []
    if "subjects" in expect and expect["subjects"] is not None:
        subjects = expect["subjects"]
        if not isinstance(subjects, list):
            failures.append("expect.subjects must be a list")
        else:
            expected_subjects = [str(s) for s in subjects]
            subject_surface = "\n".join([subject_line, *fact_blocks]) if (expected_status == "ok" and fact_blocks) else evidence
            for s in expected_subjects:
                if not s or s not in subject_surface:
                    failures.append(f"missing subject: {s!r}")

    actual_cids = [int(x) for x in (report.matched_cids or [])]
    if "matched_cids" in expect and expect["matched_cids"] is not None:
        expected_cids = expect["matched_cids"]
        if not isinstance(expected_cids, list):
            failures.append("expect.matched_cids must be a list")
        else:
            exp_cid_ints = [int(x) for x in expected_cids]
            if not exp_cid_ints:
                if actual_cids:
                    failures.append(f"expected empty matched_cids, got {actual_cids!r}")
            else:
                for cid in exp_cid_ints:
                    if cid not in actual_cids:
                        failures.append(
                            f"missing matched_cid: {cid} (actual={actual_cids!r})"
                        )
                if expect.get("exact_matched_cids") is True and set(actual_cids) != set(exp_cid_ints):
                    failures.append(
                        f"matched_cids exact mismatch: expected={sorted(set(exp_cid_ints))}, actual={sorted(set(actual_cids))}"
                    )

    if "exact_matched_cids" in expect and isinstance(expect["exact_matched_cids"], list):
        exact_set = {int(x) for x in expect["exact_matched_cids"]}
        if set(actual_cids) != exact_set:
            failures.append(
                f"matched_cids exact mismatch: expected={sorted(exact_set)}, actual={sorted(set(actual_cids))}"
            )

    if "forbidden_cids" in expect and expect["forbidden_cids"] is not None:
        forb_cids = expect["forbidden_cids"]
        if not isinstance(forb_cids, list):
            failures.append("expect.forbidden_cids must be a list")
        else:
            for raw_cid in forb_cids:
                if int(raw_cid) in actual_cids:
                    failures.append(f"forbidden matched_cid present: {int(raw_cid)}")

    if "fields" in expect and expect["fields"] is not None:
        fields = expect["fields"]
        if not isinstance(fields, list):
            failures.append("expect.fields must be a list")
        else:
            for fk in fields:
                token = str(fk)
                if not token or token not in evidence:
                    failures.append(f"missing field token: {token!r}")

    expected_levels: List[Any] = []
    if "levels" in expect and expect["levels"] is not None:
        levels = expect["levels"]
        if not isinstance(levels, list):
            failures.append("expect.levels must be a list")
        else:
            expected_levels = list(levels)
            level_surface = fact_surface if (expected_status == "ok" and fact_blocks) else evidence
            for lv in expected_levels:
                if not _level_in_text(lv, level_surface):
                    failures.append(f"missing level: {lv!r}")

    expected_numbers: List[Any] = []
    if "numbers" in expect and expect["numbers"] is not None:
        numbers = expect["numbers"]
        if not isinstance(numbers, list):
            failures.append("expect.numbers must be a list")
        else:
            expected_numbers = list(numbers)
            num_surface = fact_surface if (expected_status == "ok" and fact_blocks) else evidence
            for num in expected_numbers:
                if not _number_in_text(num, num_surface):
                    failures.append(f"missing number: {num!r}")

    # 单主体且单档位时，校验目标数值确实落在对应档位的同一条事实块内，防止档位与数字跨行拼凑
    if (
        expected_status == "ok"
        and fact_blocks
        and len(expected_levels) == 1
        and len(expected_subjects) <= 1
        and expected_numbers
    ):
        lv0 = expected_levels[0]
        matching_blocks = [blk for blk in fact_blocks if _level_in_text(lv0, blk)]
        for num in expected_numbers:
            if not any(_number_in_text(num, blk) for blk in matching_blocks):
                failures.append(
                    f"level/number cooccur failed: number {num!r} not in same fact line as level {lv0!r}"
                )

    if "cooccur" in expect and expect["cooccur"] is not None:
        rules = expect["cooccur"]
        if not isinstance(rules, list):
            failures.append("expect.cooccur must be a list")
        else:
            for rule in rules:
                if isinstance(rule, dict) and rule.get("in_notes"):
                    candidates = note_lines
                elif isinstance(rule, dict) and rule.get("any_line"):
                    candidates = [*fact_blocks, *note_lines]
                else:
                    candidates = fact_blocks if fact_blocks else note_lines
                if not any(_block_matches_rule(rule, blk) for blk in candidates):
                    failures.append(f"cooccur failed: {rule!r}")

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
    only_round: bool = False,
) -> Tuple[int, Dict[str, Any]]:
    """执行判题重放，返回 `(exit_code, payload_dict)`。"""
    cases = load_cases(cases_path, target_round=target_round, only_round=only_round)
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
    parser.add_argument("--round", required=True, type=int, choices=(1, 2), help="重放轮次（1 或 2；--round 2 默认含第1轮）")
    parser.add_argument("--only-round", action="store_true", help="仅运行指定轮次题目（默认第2轮会重跑第1轮）")
    args = parser.parse_args(argv)

    try:
        rc, payload = run_replay(
            db_path=Path(args.db),
            cases_path=Path(args.cases),
            target_round=int(args.round),
            only_round=bool(args.only_round),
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
