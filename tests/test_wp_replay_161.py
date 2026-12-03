# -*- coding: utf-8 -*-
"""WP6 验收测试：`what_replay_161.py` 只读判题脚本、正反断言与非零退出边界。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import hashlib
import json
import sqlite3
import subprocess
import sys

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_TOOLS = _ROOT / "tools"
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import what_db  # noqa: E402
import what_offline  # noqa: E402
import what_parse  # noqa: E402
import what_replay_161  # noqa: E402
import what_source_policy  # noqa: E402


def _para(text: str = "") -> Dict[str, Any]:
    return {"type": "paragraph", "children": [{"text": text}]}


def _editor(paras: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    return {"type": "simpleEditor", "data": list(paras)}


def _build_leveled_paras(
    tiers: Sequence[Tuple[int, Sequence[str], Sequence[str]]],
) -> List[Dict[str, Any]]:
    paras: List[Dict[str, Any]] = []
    for idx, (lv, body_lines, cond_lines) in enumerate(tiers):
        if idx > 0:
            paras.append(_para(""))
        paras.append(_para(f"Lv{lv}"))
        for line in body_lines:
            paras.append(_para(line))
        if cond_lines:
            paras.append(_para("激活条件："))
            for cline in cond_lines:
                paras.append(_para(cline))
    return paras


def _skill_entry(
    *,
    name: str,
    key: str,
    more_paras: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    return {
        "key": key,
        "name": _editor([_para(name)]),
        "desc": _editor([_para(f"{name}简述")]),
        "moreInfo": _editor(more_paras),
    }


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


def _fight_block(levels: Sequence[Tuple[int, int, int]]) -> Dict[str, Any]:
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


def _build_temp_dual_db(tmp_path: Path) -> Path:
    """用 GameKee (C1 秘纹) + 两族 xtlrwiki (3000/3004) 离线构建临时正式库。"""
    gk_root = tmp_path / "gk"
    (gk_root / "raw" / "list").mkdir(parents=True)
    (gk_root / "raw" / "detail").mkdir(parents=True)

    fuguang_blocks = [
        _fight_block([(1, 100, 500), (90, 981, 12000)]),
        _skill_block(
            "主位效果",
            [
                _skill_entry(
                    name="浮光掠影",
                    key="fg_main",
                    more_paras=_build_leveled_paras(
                        [
                            (lv, [f"全队水系伤害提升{15 + lv * 5}%，暴伤提升{10 + lv * 3}%。"], [])
                            if lv != 6
                            else (6, ["全队水系伤害提升40%，暴伤提升30%。"], [])
                            for lv in range(1, 7)
                        ]
                    ),
                ),
                _skill_entry(
                    name="白沙映日",
                    key="fg_sec_1",
                    more_paras=_build_leveled_paras(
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
                _skill_entry(
                    name="水之音",
                    key="fg_sub_1",
                    more_paras=_build_leveled_paras(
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
                _skill_entry(
                    name="诅咒爱河",
                    key="zz_main",
                    more_paras=_build_leveled_paras(
                        [(lv, [f"诅咒爱河主位 Lv.{lv} 伤害提升{lv * 5}%。"], []) for lv in range(1, 7)]
                    ),
                )
            ],
        ),
        _skill_block(
            "辅位效果",
            [
                _skill_entry(
                    name="暗之音",
                    key="zz_sub",
                    more_paras=_build_leveled_paras(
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
            str(_TOOLS / "what_replay_161.py"),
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
