# -*- coding: utf-8 -*-
"""WP3 验收测试：C2 统一秘纹查档、音符解析、门槛求值与双链一致性。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import json
import sqlite3
import sys

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_TOOLS = _ROOT / "tools"
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import what_db  # noqa: E402
import what_parse  # noqa: E402
import what_query  # noqa: E402
import what_rag  # noqa: E402
import what_sigil_contract as C  # noqa: E402


# ---------------------------------------------------------------- 合成 C1 夹具构造器


def _para(text: str = "", *, bold: bool = False, inline_image: Optional[str] = None) -> Dict[str, Any]:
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


def _editor(paras: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    return {"type": "simpleEditor", "data": list(paras)}


def _build_leveled_paras(
    tiers: Sequence[Tuple[int, Sequence[str], Sequence[Tuple[str, Optional[str]]]]],
) -> List[Dict[str, Any]]:
    paras: List[Dict[str, Any]] = []
    for idx, (lv, body_lines, cond_lines) in enumerate(tiers):
        if idx > 0:
            paras.append(_para(""))
        paras.append(_para(f"Lv{lv}", bold=True))
        for line in body_lines:
            paras.append(_para(line))
        if cond_lines:
            paras.append(_para("激活条件：", bold=True))
            for ctext, cimg in cond_lines:
                paras.append(_para(ctext, inline_image=cimg))
    return paras


def _skill_entry(
    *,
    name: str,
    desc_paras: Sequence[Dict[str, Any]],
    more_paras: Optional[Sequence[Dict[str, Any]]] = None,
    key: Optional[str] = None,
    include_more_key: bool = True,
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "name": _editor([_para(name)]) if name else {"type": "simpleEditor", "data": []},
        "desc": _editor(desc_paras),
    }
    if key is not None:
        entry["key"] = key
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
                        desc_paras=[_para(sec1_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(sec1_tiers),
                    ),
                    _skill_entry(
                        name="白沙映日",
                        key="0.ca77d61165d8f",
                        desc_paras=[_para(sec2_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(sec2_tiers),
                    ),
                ],
            ),
            _skill_block(
                "辅位效果",
                [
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
                [_skill_entry(name="故事", desc_paras=[_para("这是属于薇洛(盛夏)的特别秘纹故事~")], include_more_key=False)],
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
            _fight_block([(1, 120, 1400), (90, 950, 11000)]),
            _skill_block(
                "主位效果",
                [
                    _skill_entry(
                        name="帐幕下的酣梦",
                        key="k_zm_main",
                        desc_paras=[_para(main_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(main_tiers),
                    ),
                    _skill_entry(
                        name="觅迹之击",
                        key="k_zm_sec1",
                        desc_paras=[_para(sec1_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(sec1_tiers),
                    ),
                    _skill_entry(
                        name="巡途之击",
                        key="k_zm_sec2",
                        desc_paras=[_para(sec2_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(sec2_tiers),
                    ),
                ],
            ),
            _skill_block(
                "辅位效果",
                [
                    _skill_entry(
                        name="地之音",
                        key="k_zm_sub",
                        desc_paras=[_para(sub_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(sub_tiers),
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
                    _skill_entry(
                        name="诅咒爱河",
                        key="k_zz_main",
                        desc_paras=[_para(main_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(main_tiers),
                    )
                ],
            ),
            _skill_block(
                "辅位效果",
                [
                    _skill_entry(
                        name="暗之音",
                        key="k_zz_sub",
                        desc_paras=[_para(sub_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(sub_tiers),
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
            _fight_block([(1, 100, 1200), (90, 880, 10200)]),
            _skill_block(
                "主位效果",
                [
                    _skill_entry(
                        name="翠煌之刃",
                        key="k_ch_main",
                        desc_paras=[_para(main_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(main_tiers),
                    )
                ],
            ),
            _skill_block(
                "辅位效果",
                [
                    _skill_entry(
                        name="风之音",
                        key="k_ch_sub",
                        desc_paras=[_para(sub_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(sub_tiers),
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
                            "name": _editor([_para("翠煌之刃")]),
                            "desc": _editor([_para("盘踞在星塔中的风属性魔物。")]),
                            "attrList": [
                                {"title": _editor([_para("弱点")]), "content": _editor([_para("火系")])}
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
            _fight_block([(1, 100, 1000), (90, 900, 9000)]),
            _skill_block(
                "主位效果",
                [
                    _skill_entry(
                        name="试炼回响",
                        key="k_test_main",
                        desc_paras=[_para(main_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(main_tiers),
                    ),
                    _skill_entry(
                        name="阶梯共鸣",
                        key="k_test_lb",
                        desc_paras=[_para(tiers_sec1[0][1][0])],
                        more_paras=_build_leveled_paras(tiers_sec1),
                    ),
                    _skill_entry(
                        name="严格大于",
                        key="k_test_gt",
                        desc_paras=[_para(tiers_sec2[0][1][0])],
                        more_paras=_build_leveled_paras(tiers_sec2),
                    ),
                ],
            ),
            _skill_block(
                "辅位效果",
                [
                    _skill_entry(
                        name="强攻之音",
                        key="k_test_sub",
                        desc_paras=[_para(sub_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(sub_tiers),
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
        assert len(C.CANONICAL_NOTES) == 13
        parts = [f"{note}{idx}级" for idx, note in enumerate(C.CANONICAL_NOTES, start=1)]
        q = "、".join(parts)
        parsed = what_query.parse_sigil_note_spans(q)
        assert parsed.conflicts == frozenset()
        assert parsed.levels == {note: idx for idx, note in enumerate(C.CANONICAL_NOTES, start=1)}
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
            assert r_only.urls == ["https://www.gamekee.com/stellasora/711586.html"]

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
                                "name": _editor([_para("薇洛(盛夏)")]),
                                "attrList": [
                                    {"title": _editor([_para("武器")]), "content": _editor([_para("微笑警告")])}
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
                            "data": {"name": _editor([_para("优叶")])},
                        }
                    ],
                    "children": [{"text": ""}],
                }
            ],
        )
        traveler_payload["data"]["type"] = 1
        traveler_art = what_parse.parse_detail(traveler_payload["data"], tree_path="/旅人图鉴/优叶")
        legacy_sigil_payload = _sigil_payload(
            729250,
            "帐幕下的酣梦",
            [
                _skill_block(
                    "主位效果",
                    [_skill_entry(name="帐幕下的酣梦", desc_paras=[_para("印记伤害提升30%。")], include_more_key=False)],
                ),
            ],
        )
        legacy_sigil_art = what_parse.parse_detail(legacy_sigil_payload["data"], tree_path="/秘纹图鉴/秘纹图鉴/帐幕下的酣梦")
        pool_payload = _sigil_payload(712509, "角色卡池一览", [])
        pool_art = what_parse.parse_detail(pool_payload["data"], tree_path="/游戏攻略/角色卡池一览")
        what_db.build_from_articles(db_path, [traveler_art, legacy_sigil_art, pool_art])
        conn = what_db.open_db(str(db_path))
        try:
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

