# -*- coding: utf-8 -*-
"""WP1 验收测试：C1 秘纹契约与 GameKee 秘纹分档解析。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import json
import sys

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_TOOLS = _ROOT / "tools"
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import what_parse  # noqa: E402
import what_sigil_contract as C  # noqa: E402

_SNAPSHOT_DIR = _ROOT / ".zcode" / "what-research" / "20261125-full"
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
        assert C.SIGIL_AXES == (
            C.AXIS_MAIN_EFFECT,
            C.AXIS_SECONDARY_EFFECT,
            C.AXIS_SUB_EFFECT,
        )
        assert C.AXIS_TO_FIELD_KEY == {
            "main_effect": "sigil.main_effect",
            "secondary_effect": "sigil.secondary_effect",
            "sub_effect": "sigil.sub_effect",
        }
        assert C.FIELD_KEY_TO_AXIS["sigil.main_effect"] == "main_effect"
        assert C.FIELD_KEY_TO_AXIS["sigil.secondary_effect"] == "secondary_effect"
        assert C.FIELD_KEY_TO_AXIS["sigil.sub_effect"] == "sub_effect"
        assert C.EXPECTED_LEVELS_BY_AXIS == {
            "main_effect": (1, 2, 3, 4, 5, 6),
            "secondary_effect": (1, 2, 3, 4, 5),
            "sub_effect": (0, 1, 2, 3, 4, 5, 6, 7, 8),
        }
        assert len(C.CANONICAL_NOTE_SET) == 13

    def test_qualifier_roundtrip_and_escaping(self) -> None:
        for key, lv in [
            ("0.834439955ea7", 1),
            ("slot_1", 0),
            ("a:b;c/d%e 空白", 6),
            ("主位:协奏;中文键", 5),
        ]:
            q = C.make_sigil_qualifier(key, lv)
            assert q.count(";") == 1
            assert q.count(":") == 2
            eff_part, lvl_part = q.split(";")
            assert ";" not in eff_part[len("effect:") :]
            assert ":" not in eff_part[len("effect:") :]
            assert lvl_part == f"level:{lv}"
            assert C.parse_sigil_qualifier(q) == (key, lv)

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
            C.parse_sigil_qualifier(bad_q)

    def test_sigil_parse_error_contract(self) -> None:
        err = C.SigilParseError(
            C.SIGIL_ERR_CONDITION_INVALID,
            713854,
            C.AXIS_SECONDARY_EFFECT,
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
            C.SigilParseError("unknown_code", 1, None, None, None, "/", "bad")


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

        mains = [f for f in art.facts if f.field_key == C.FIELD_MAIN_EFFECT]
        secs = [f for f in art.facts if f.field_key == C.FIELD_SECONDARY_EFFECT]
        subs = [f for f in art.facts if f.field_key == C.FIELD_SUB_EFFECT]

        assert len(mains) == 6
        assert len(secs) == 10
        assert len(subs) == 18

        # 已成功解析分档的条目不写重复无档 desc fact
        for f in mains + secs + subs:
            assert C.parse_sigil_qualifier(f.qualifier) == (f.extra["effect_key"], f.extra["level"])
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
                assert cond["note_name"] in C.CANONICAL_NOTE_SET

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
        assert len([f for f in art.facts if f.field_key == C.FIELD_MAIN_EFFECT]) == 6
        assert len([f for f in art.facts if f.field_key == C.FIELD_SECONDARY_EFFECT]) == 10
        assert len([f for f in art.facts if f.field_key == C.FIELD_SUB_EFFECT]) == 18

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
        assert len([f for f in art.facts if f.field_key == C.FIELD_MAIN_EFFECT]) == 6
        assert len([f for f in art.facts if f.field_key == C.FIELD_SECONDARY_EFFECT]) == 5
        assert len([f for f in art.facts if f.field_key == C.FIELD_SUB_EFFECT]) == 18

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
        mains = [f for f in art.facts if f.field_key == C.FIELD_MAIN_EFFECT]
        secs = [f for f in art.facts if f.field_key == C.FIELD_SECONDARY_EFFECT]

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
        assert [f for f in art.facts if f.field_key == C.FIELD_SECONDARY_EFFECT] == []
        assert len([f for f in art.facts if f.field_key == C.FIELD_MAIN_EFFECT]) == 6
        assert len([f for f in art.facts if f.field_key == C.FIELD_SUB_EFFECT]) == 9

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
        secs = [f for f in art.facts if f.field_key == C.FIELD_SECONDARY_EFFECT]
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
        mains = [f for f in art.facts if f.field_key == C.FIELD_MAIN_EFFECT]
        subs = [f for f in art.facts if f.field_key == C.FIELD_SUB_EFFECT]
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
        secs = [f for f in art.facts if f.field_key == C.FIELD_SECONDARY_EFFECT]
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
            C.SIGIL_ERR_MISSING_LEVEL,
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
            C.SIGIL_ERR_MISSING_LEVEL,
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
            C.SIGIL_ERR_MISSING_LEVEL,
        )
        assert err_sub.level == 0

        # 显式存在空 moreInfo
        e_empty = _skill_entry(name="空", key="k_empty", desc_paras=[_para("全队水系伤害提升6%。")], more_paras=[])
        self._expect_error(
            _sigil_detail(910004, "空moreInfo", [_skill_block("主位效果", [e_empty])]),
            C.SIGIL_ERR_MISSING_LEVEL,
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
            C.SIGIL_ERR_DUPLICATE_KEY,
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
            C.SIGIL_ERR_SHAPE_INVALID,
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
            C.SIGIL_ERR_SHAPE_INVALID,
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
            C.SIGIL_ERR_SHAPE_INVALID,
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
            C.SIGIL_ERR_SHAPE_INVALID,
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
            C.SIGIL_ERR_CONDITION_INVALID,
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
            C.SIGIL_ERR_CONDITION_INVALID,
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
            C.SIGIL_ERR_CONDITION_INVALID,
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
            C.SIGIL_ERR_CONDITION_INVALID,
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
            C.SIGIL_ERR_CONDITION_INVALID,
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
            C.SIGIL_ERR_DUPLICATE_KEY,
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
            C.SIGIL_ERR_DUPLICATE_KEY,
        )

    def test_upstream_nonzero_code_does_not_mask_sigil_error(self) -> None:
        e_main = _std_main_entry("k_main")
        e_main["moreInfo"]["data"] = e_main["moreInfo"]["data"][:-3]
        payload = _sigil_detail(910017, "坏秘纹且非零code", [_skill_block("主位效果", [e_main])], code=500)
        wrapped = what_parse.parse_raw_dir_entry(payload, tree_path="/秘纹图鉴/秘纹图鉴/坏秘纹")
        assert wrapped.status == what_parse.STATUS_SIGIL_ERROR
        assert any(n.code == C.SIGIL_ERR_MISSING_LEVEL for n in wrapped.notes)
        assert any(n.code == "upstream_code" for n in wrapped.notes)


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

        mains = [f for f in art.facts if f.field_key == C.FIELD_MAIN_EFFECT]
        secs = [f for f in art.facts if f.field_key == C.FIELD_SECONDARY_EFFECT]
        subs = [f for f in art.facts if f.field_key == C.FIELD_SUB_EFFECT]

        main_count += len(mains)
        sec_count += len(secs)
        sub_count += len(subs)
        sec_entry_count = len({f.extra["effect_key"] for f in secs})
        sec_entry_hist[sec_entry_count] += 1

        for fact in mains + secs + subs:
            assert C.parse_sigil_qualifier(fact.qualifier) == (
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
                assert cond["note_name"] in C.CANONICAL_NOTE_SET
                assert cond["op"] in (">=", ">")
                assert isinstance(cond["min_level"], int)
            if fact.field_key == C.FIELD_MAIN_EFFECT and len(fact.extra["effect_pointers"]) > 1:
                multi_para_main += 1
            if fact.field_key == C.FIELD_SECONDARY_EFFECT and len(fact.extra["effect_pointers"]) > 1:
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
