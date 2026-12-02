#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""xtlrwiki 三族 JSON 适配器（`what_parse.py`）的离线单测。

全部零联网、零 SQLite：样本是小块内联 JSON，形状取自 2026-12-03 的实测修订正文
（旅人 42 / 秘纹 50 / 道具 50 的键集合与档位分布都已核对），不含任何在线资料库写入。

运行：
    F:/MaiBot/.venv/Scripts/python.exe -X utf8 -B -m pytest -p no:cacheprovider tests/test_wiki_parse.py -q

覆盖：
  1. 三种 schema 各自分派，命名空间不在三族内不猜；
  2. 潜能固定 / 9 档 / 13 档三条路径，档位连续性与「不统一当 13 档」；
  3. levelMap 的 90 与 91：91 不产出面板事实，只留档并记 note；
  4. 倍率单位与次数：`6.8%x2` 记 6.8% 每次 × 2 次，**不合成 13.6%**；
  5. 秘纹三种效果：主位 levels、协奏 conditions 逐档、辅位音符无技能档位轴；
  6. 材料数组与材料指针字段（advanceMaterials/skillUpgradeMaterials/charTid1 等）
     不产出事实或文本块，字段缺失或格式异常也不降级；
  7. 礼物只产出待关联数据（类别名不是道具名），dating 不产出任何事实/文本块/词条。
"""

from __future__ import annotations

from typing import Any, Dict, List
from pathlib import Path
import json
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import what_parse  # noqa: E402


# ---------------------------------------------------------------- 样本构造


def traveler_doc(**overrides: Any) -> Dict[str, Any]:
    """一份最小旅人详情：42 名旅人共有键 + 可覆盖的局部结构。"""
    doc: Dict[str, Any] = {
        "id": 139,
        "name": "艾蕾",
        "star": "5",
        "element": "水",
        "elementId": "1",
        "faction": ["自由旅人"],
        "position": ["先锋"],
        "distance": "近战",
        "archive": {
            "name": "艾蕾",
            "skill": "衣物缝纫、治疗外伤",
            "reason": "孩子们需要我的照顾。",
            "salary": "委托就先不接啦",
            "weapon": "柴刀与晾衣杆",
            "address": "米拉什小镇-雏菊孤儿院",
            "birthday": "3月21日",
            "experience": "██",
            "affiliation": "自由旅人",
        },
        "talents": [
            {
                "icon": "",
                "name": "特殊清扫工具",
                "background": "1",
                "description": "艾蕾技能暴击率提升<color=#0abec5>15%</color>。",
            }
        ],
        "abilities": [
            {
                "name": "家务用重斩",
                "icons": ["a.png", "b.png", "c.png"],
                "effect": "普",
                "levels": [
                    {
                        "level": 1,
                        "description": "三段：攻击力<color=#fb8037>6.8%x2</color>水系普攻伤害",
                    },
                    {
                        "level": 2,
                        "description": "三段：攻击力<color=#fb8037>7.8%x2</color>水系普攻伤害",
                    },
                ],
            }
        ],
        "potentials": [
            {
                "tag": "核心潜能",
                "name": "快速清扫",
                "Build": "艾蕾主控流派1",
                "icons": [],
                "effect": "主控",
                "levels": [{"level": 1, "description": "固定描述，不分级。"}],
                "cornericon": "",
                "image_name": "",
            }
        ],
        "advanceMaterials": [],
        "skillUpgradeMaterials": [],
        "gifts": {"hate": [], "prefer": []},
        "dating": [],
        "levelMap": {},
        "customAttrs": {},
    }
    doc.update(overrides)
    return doc


def panel_map(max_level: int, *, extra_equal_to_last: bool = False) -> Dict[str, Any]:
    """生成 1..max_level 的面板；`extra_equal_to_last` 再加一个与末档逐值相同的键。"""
    out: Dict[str, Any] = {}
    for level in range(1, max_level + 1):
        out[str(level)] = {
            "Hp": 1000 + level,
            "Atk": 100 + level,
            "Def": 190,
            "CritRate": "5%",
            "CritPower": "150%",
        }
    if extra_equal_to_last:
        out[str(max_level + 1)] = dict(out[str(max_level)])
    return out


def sigil_doc(**overrides: Any) -> Dict[str, Any]:
    doc: Dict[str, Any] = {
        "id": 212008,
        "name": "泡沫",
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
        "subEffects": [
            {
                "id": "90018",
                "icon": "note.png",
                "name": "水之音",
                "level": "8",
                "description": "每个提升0.3%水系伤害",
            }
        ],
        "mainEffects": [
            {
                "name": "涌水泡沫",
                "icons": [],
                # 实测主位效果是 1..6 连续六档（泡沫 6% → 12%）
                "levels": [
                    {"level": str(level), "description": f"全队水系伤害提升<color=#ec6d21>{step}%</color>。"}
                    for level, step in (
                        (1, "6"), (2, "7.2"), (3, "8.4"), (4, "9.6"), (5, "10.8"), (6, "12")
                    )
                ],
            }
        ],
        "secondaryEffects": [],
        "customAttrs": {},
    }
    doc.update(overrides)
    return doc


def item_doc(**overrides: Any) -> Dict[str, Any]:
    doc: Dict[str, Any] = {
        "id": 33033,
        "name": "奢豪风枪",
        "desc": "用于赠礼，可提升旅人2000点默契。",
        "icon": "https://example.invalid/Icon/Item/item_33033.png",
        "rarity": 1,
        "literary": "极其昂贵的日用神器，仅出现在名门贵族或传奇偶像艺人的闺房中。",
    }
    doc.update(overrides)
    return doc


def parse(doc: Dict[str, Any], *, namespace: int, pageid: int = 1, revid: int = 2) -> Any:
    return what_parse.parse_wiki_page(
        doc,
        namespace=namespace,
        pageid=pageid,
        title="测试页",
        revid=revid,
    )


def facts_of(page: Any, field_key: str) -> List[Any]:
    return [f for f in page.facts if f.field_key == field_key]


def note_codes(page: Any) -> List[str]:
    return [n.code for n in page.notes]


# ---------------------------------------------------------------- 1. schema 分派


def test_three_schemas_dispatch_by_namespace():
    traveler = parse(traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER)
    sigil = parse(sigil_doc(), namespace=what_parse.WIKI_NS_SIGIL)
    item = parse(item_doc(), namespace=what_parse.WIKI_NS_ITEM)

    assert traveler.schema == what_parse.SCHEMA_WIKI_TRAVELER
    assert sigil.schema == what_parse.SCHEMA_WIKI_SIGIL
    assert item.schema == what_parse.SCHEMA_WIKI_ITEM
    assert traveler.kind == "traveler"
    assert sigil.kind == "sigil"
    assert item.kind == "item"
    for page in (traveler, sigil, item):
        assert page.status == what_parse.STATUS_OK
        assert page.game_id != ""
        assert page.name != ""


def test_unknown_namespace_is_not_guessed():
    """命名空间不在三族内：不按内容猜族，独立状态。"""
    page = parse(traveler_doc(), namespace=1234)
    assert page.status == what_parse.STATUS_UNKNOWN_NAMESPACE
    assert page.facts == []
    assert "unknown_namespace" in note_codes(page)


def test_namespace_with_wrong_shape_is_unknown_schema():
    """命名空间对但正文不是该族形状：不硬解析成空壳。"""
    page = parse({"foo": 1}, namespace=what_parse.WIKI_NS_SIGIL)
    assert page.status == what_parse.STATUS_UNKNOWN_SCHEMA
    assert page.facts == []


def test_item_missing_literary_is_absent_not_broken():
    """风味文本缺失是「该页没有这项」，不该把整页降级成 partial。"""
    page = parse(item_doc(literary=""), namespace=what_parse.WIKI_NS_ITEM)
    assert page.status == what_parse.STATUS_OK
    assert "field_absent" in note_codes(page)


# ---------------------------------------------------------------- 2. 旅人面板与 90/91


def test_panel_1_to_90_and_91_kept_but_not_a_fact():
    """91 与 90 逐值相等、页面滑条止于 90：91 只留档，不产出面板事实。"""
    doc = traveler_doc(levelMap=panel_map(90, extra_equal_to_last=True))
    page = parse(doc, namespace=what_parse.WIKI_NS_TRAVELER)

    assert page.levels == list(range(1, 91))
    assert 91 not in page.levels
    assert doc["levelMap"]["90"] == doc["levelMap"]["91"]

    atk = facts_of(page, "stat.attack")
    assert [f.qualifier for f in atk][-1] == "level:90"
    assert all(f.qualifier != "level:91" for f in atk)
    assert "panel_level_above_90" in note_codes(page)

    atk90 = [f for f in atk if f.qualifier == "level:90"][0]
    assert atk90.value_text == "190"
    assert atk90.source_path == "/levelMap/90/Atk"
    assert atk90.extra["level"] == 90
    assert atk90.extra["raw_key"] == "Atk"


def test_panel_maps_all_five_metrics_to_canonical_keys():
    page = parse(
        traveler_doc(levelMap=panel_map(2)), namespace=what_parse.WIKI_NS_TRAVELER
    )
    for key, label in (
        ("stat.hp", "生命"),
        ("stat.attack", "攻击"),
        ("stat.defense", "防御"),
        ("stat.crit_rate", "暴击率"),
        ("stat.crit_dmg", "暴击伤害"),
    ):
        values = facts_of(page, key)
        assert {f.qualifier for f in values} == {"level:1", "level:2"}, key
        assert values[0].extra["label"] == label


def test_panel_unknown_key_is_recorded_not_dropped():
    level_map = panel_map(1)
    level_map["1"]["Magic"] = 7
    page = parse(
        traveler_doc(levelMap=level_map), namespace=what_parse.WIKI_NS_TRAVELER
    )
    assert "unknown_panel_key" in note_codes(page)


def test_panel_invalid_level_keys_are_reported_not_stored():
    """非正/不可解析的等级键不生成事实，但必须留下可定位的 note。"""
    doc = traveler_doc(
        levelMap={
            "0": {"Hp": 2},
            "-1": {"Hp": 3},
            "x": {"Hp": 4},
            "1": {"Hp": 5},
        }
    )
    page = parse(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    assert page.levels == [1]
    assert [f.value_text for f in facts_of(page, "stat.hp")] == ["5"]
    assert note_codes(page).count("bad_level_value") == 3
    assert page.status == what_parse.STATUS_PARTIAL


# ---------------------------------------------------------------- 3. 潜能三档


def potential(tag: str, name: str, build: str, count: int) -> Dict[str, Any]:
    return {
        "tag": tag,
        "name": name,
        "Build": build,
        "icons": [],
        "effect": "主控",
        "levels": [
            {"level": i + 1, "description": f"第{i + 1}档描述。"} for i in range(count)
        ],
        "cornericon": "",
        "image_name": "",
    }


def test_potential_fixed_9_and_13_are_kept_apart():
    """固定 / 9 档 / 13 档各按实际档位收录，不能统一当 13 档。"""
    doc = traveler_doc(
        potentials=[
            potential("核心潜能", "固定条目", "艾蕾主控流派1", 1),
            potential("普通潜能", "九档条目", "艾蕾主控流派1", 9),
            potential("核心潜能", "十三档条目", "艾蕾主控流派2", 13),
        ]
    )
    page = parse(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    facts = facts_of(page, "traveler.potential")
    assert len(facts) == 1 + 9 + 13

    fixed = [f for f in facts if "固定条目" in f.qualifier]
    assert len(fixed) == 1
    assert fixed[0].qualifier.endswith("level:1")
    assert fixed[0].extra["tier_count"] == 1

    nine = [f for f in facts if "九档条目" in f.qualifier]
    assert len(nine) == 9
    assert {f.extra["level"] for f in nine} == set(range(1, 10))
    assert all(f.extra["tier_count"] == 9 for f in nine)

    thirteen = [f for f in facts if "十三档条目" in f.qualifier]
    assert len(thirteen) == 13
    assert max(f.extra["level"] for f in thirteen) == 13


def test_potential_qualifier_carries_tag_build_and_name():
    """限定符按「流派＋角色位＋名称」标识子项，原始标签另存。"""
    doc = traveler_doc(
        potentials=[potential("高稀有度潜能", "柴刃装配", "艾蕾主控流派1", 2)]
    )
    page = parse(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    fact = facts_of(page, "traveler.potential")[0]
    assert fact.qualifier == "potential:主控/艾蕾主控流派1/柴刃装配;level:1"
    assert fact.extra["tag"] == "高稀有度潜能"
    assert fact.extra["tag_kind"] == "rare"
    assert fact.extra["build"] == "艾蕾主控流派1"


def test_potential_level_gap_is_reported():
    levels = [
        {"level": 1, "description": "一档。"},
        {"level": 3, "description": "三档。"},
    ]
    doc = traveler_doc(
        potentials=[
            {
                "tag": "核心潜能",
                "name": "断档条目",
                "Build": "艾蕾主控流派1",
                "icons": [],
                "effect": "主控",
                "levels": levels,
                "cornericon": "",
                "image_name": "",
            }
        ]
    )
    page = parse(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    assert "levels_not_contiguous" in note_codes(page)
    assert page.status == what_parse.STATUS_PARTIAL


# ---------------------------------------------------------------- 4. 倍率单位与次数


def test_multi_hit_ratio_is_not_multiplied_out():
    """`6.8%x2` 记成 6.8% 每次、2 次；不得合成 13.6%。"""
    page = parse(traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER)
    fact = facts_of(page, "traveler.ability.normal")[0]
    assert fact.value_text == "三段：攻击力6.8%x2水系普攻伤害"

    ratios = fact.extra["ratios"]
    assert len(ratios) == 1
    token = ratios[0]
    assert token["value"] == "6.8"
    assert token["count"] == 2
    assert token["per"] == "each"
    assert token["attribute"] == "攻击力"
    assert token["attribute_status"] == "confident"
    assert token["segment"] == "三段"
    # 原文里没有出现合成后的值
    assert "13.6" not in fact.value_text
    assert "13.6" not in json.dumps(fact.extra, ensure_ascii=False)


def test_parallel_ratios_are_separate_tokens():
    """`攻击力17.1%、19%` 是两个片段；后者继承同一短语的属性，但仍是独立值。"""
    tokens = what_parse.extract_ratio_tokens(
        "一段：攻击力<color=#fb8037>17.1%</color>、<color=#fb8037>19%</color>水系普攻伤害"
    )
    assert [t.value_text for t in tokens] == ["17.1", "19"]
    assert [t.attribute for t in tokens] == ["攻击力", "攻击力"]
    assert [t.attribute_status for t in tokens] == ["confident", "inherited"]
    assert all(t.count is None for t in tokens)


def test_ratio_keeps_raw_text_and_original_offsets():
    """展示只清色标；片段的原始 token 与位置指回**原文**。"""
    raw = "全队水系伤害提升<color=#ec6d21>6%</color>。"
    token = what_parse.extract_ratio_tokens(raw)[0]
    assert token.raw == "6%"
    assert raw[token.start:token.end] == "6%"
    assert what_parse._clean_color(raw) == "全队水系伤害提升6%。"


def test_element_attribute_is_not_flattened_to_generic_damage():
    """`风系技能伤害` 不能降级成 `技能伤害`，否则元素归属丢失。"""
    token = what_parse.extract_ratio_tokens(
        "受到风系技能伤害提升<color=#ec6d21>1.5%</color>，持续6秒"
    )[0]
    assert token.attribute == "风系技能伤害"


def test_ambiguous_attribute_stays_unassigned():
    """门槛里的数字不是倍率属性：分不清就只留原文，不生成伪归属。"""
    tokens = what_parse.extract_ratio_tokens("生命值低于50%时伤害提升30%")
    assert tokens[0].value_text == "50"
    assert tokens[0].attribute is None
    assert tokens[0].attribute_status == "absent"
    assert tokens[1].attribute == "伤害"


def test_duration_and_stacks_are_separate_from_percent():
    """秒/层与百分比分开存，不冒充同一种倍率。"""
    profile = what_parse.numeric_profile(
        "全队风系伤害提升<color=#ec6d21>2.5%</color>。受到伤害提升1.5%，持续6秒，可叠加10层。"
    )
    assert [r["value"] for r in profile["ratios"]] == ["2.5", "1.5"]
    kinds = {s["kind"]: s["value"] for s in profile["scalars"]}
    assert kinds == {"duration": "6", "stack_limit": "10"}


def test_numeric_profile_empty_for_plain_text():
    assert what_parse.numeric_profile("全队为水系角色时生效。") == {}


# ---------------------------------------------------------------- 5. 秘纹三种效果


def test_sigil_panel_keeps_main_and_sub_identity():
    """主/副属性由当档名称映射到 stat.*，主副身份保留，不写死主属性必为攻击。"""
    doc = sigil_doc(
        levelMap={
            "1": {
                "sub_attname": "风系伤害",
                "main_attname": "生命",
                "sub_attvalue": "2%",
                "main_attvalue": "15",
            }
        }
    )
    page = parse(doc, namespace=what_parse.WIKI_NS_SIGIL)
    roles = {f.extra["role"]: f for f in page.facts if f.extra.get("axis") == "panel"}
    assert roles["main"].field_key == "stat.hp"
    assert roles["main"].value_text == "15"
    assert roles["main"].extra["label"] == "生命"
    assert roles["sub"].field_key == "stat.element_damage.wind"
    assert roles["sub"].value_text == "2%"


def test_sigil_main_effect_levels_are_per_level():
    page = parse(sigil_doc(), namespace=what_parse.WIKI_NS_SIGIL)
    main = facts_of(page, "sigil.main_effect")
    assert [f.qualifier for f in main] == [
        f"main_effect:涌水泡沫;level:{level}" for level in range(1, 7)
    ]
    assert main[0].value_text == "全队水系伤害提升6%。"
    assert main[5].value_text == "全队水系伤害提升12%。"
    assert main[0].extra["ratios"][0]["value"] == "6"


def test_sigil_secondary_effect_keeps_every_condition_per_level():
    """协奏按档保存音符 ID、名称、阈值与原文。"""
    doc = sigil_doc(
        secondaryEffects=[
            {
                "id": "40151",
                "icon": "",
                "name": "流淌于梦的清风",
                "levels": [
                    {
                        "level": "1",
                        "conditions": [
                            {"id": "90011", "icon": "a", "name": "强攻之音", "limit": "≥Lv.10"},
                            {"id": "90020", "icon": "b", "name": "风之音", "limit": "≥Lv.10"},
                        ],
                        "description": "全队风系伤害提升<color=#ec6d21>2.5%</color>。",
                    },
                    {
                        "level": "2",
                        "conditions": [
                            {"id": "90011", "icon": "a", "name": "强攻之音", "limit": "≥Lv.25"},
                            {"id": "90020", "icon": "b", "name": "风之音", "limit": "≥Lv.25"},
                        ],
                        "description": "全队风系伤害提升<color=#ec6d21>5%</color>。",
                    },
                ],
            }
        ]
    )
    page = parse(doc, namespace=what_parse.WIKI_NS_SIGIL)
    secondary = facts_of(page, "sigil.secondary_effect")
    assert [f.qualifier for f in secondary] == [
        "secondary_effect:40151;level:1",
        "secondary_effect:40151;level:2",
    ]
    level1 = secondary[0].extra["conditions"]
    assert [c["note_id"] for c in level1] == ["90011", "90020"]
    assert [c["limit"] for c in level1] == ["≥Lv.10", "≥Lv.10"]
    assert level1[0]["source_path"] == "/secondaryEffects/0/levels/0/conditions/0"
    # 门槛是独立事实，查「哪些协奏要求强攻之音 Lv.25」能直接命中
    conditions = facts_of(page, "sigil.secondary_condition")
    assert any("≥Lv.25" in f.value_text for f in conditions)


def test_sigil_sub_effect_has_no_skill_level_axis():
    """辅位是初始音符 + 单位音符效果，不是另一张技能等级表。"""
    page = parse(sigil_doc(), namespace=what_parse.WIKI_NS_SIGIL)
    sub = facts_of(page, "sigil.sub_effect")
    assert len(sub) == 1
    fact = sub[0]
    assert fact.qualifier == "note:90018"
    assert fact.extra["initial_level"] == 8
    assert fact.extra["note_name"] == "水之音"
    assert "level:" not in fact.qualifier
    assert fact.extra["ratios"][0]["value"] == "0.3"


def test_sigil_sub_effect_defines_a_term():
    page = parse(sigil_doc(), namespace=what_parse.WIKI_NS_SIGIL)
    terms = {t.display_term: t for t in page.terms}
    assert "水之音" in terms
    assert terms["水之音"].meaning_text == "每个提升0.3%水系伤害"
    assert terms["水之音"].source_path == "/subEffects/0/description"


def test_sigil_note_and_identity_facts():
    page = parse(sigil_doc(), namespace=what_parse.WIKI_NS_SIGIL)
    note_facts = facts_of(page, "sigil.note")
    assert [(f.value_text, f.extra["note_id"]) for f in note_facts] == [("水之音", "90018")]
    assert [f.value_text for f in facts_of(page, "sigil.element")] == ["水"]
    assert [f.value_text for f in facts_of(page, "sigil.position")] == ["元素"]


# ---------------------------------------------------------------- 6. 材料字段不解析


def test_material_fields_produce_no_facts_or_blocks():
    """原文仍带材料数组与材料指针字段：不产出四类事实，也没有材料文本块。

    来源把 `advanceMaterials` / `skillUpgradeMaterials` 记成突破点（10→11、20→21…），
    不能当游戏里的升级账单，因此只随原始快照留档；`charTid1` / `skillTid1` / `skillTid2`
    本来就没有解析。字段缺失或格式异常不算缺项，不能把整页降级。
    """
    doc = traveler_doc(
        advanceMaterials=[
            {
                "advanceLvl": 1,
                "goldQty": 7900,
                "items": [{"tid": 20071, "name": "后台旧帽", "qty": 5, "rarity": 4, "icon": ""}],
            }
        ],
        skillUpgradeMaterials=[
            {
                "advanceNum": 1,
                "goldQty": 13300,
                "items": [{"tid": 32001, "name": "拍击游戏卡带", "qty": 6, "rarity": 4, "icon": ""}],
            }
        ],
        charTid1=20071,
        skillTid1=32001,
        skillTid2=32002,
    )
    page = parse(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    material_fields = {
        "traveler.advance_material",
        "traveler.advance_gold",
        "traveler.skill_upgrade_material",
        "traveler.skill_upgrade_gold",
    }
    assert all(f.field_key not in material_fields for f in page.facts)
    facts_blob = json.dumps([f.value_text for f in page.facts], ensure_ascii=False)
    assert "后台旧帽" not in facts_blob and "拍击游戏卡带" not in facts_blob
    assert all(
        "后台旧帽" not in c.body and "拍击游戏卡带" not in c.body for c in page.chunks
    )
    assert all(c.block_kind != "traveler-material" for c in page.chunks)

    # 与完全没有这些字段的同一页逐项相同：材料数组与指针字段不改变任何产出
    plain = parse(traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER)
    assert [
        (f.field_key, f.qualifier, f.ordinal, f.value_text) for f in page.facts
    ] == [
        (f.field_key, f.qualifier, f.ordinal, f.value_text) for f in plain.facts
    ]
    assert [
        (c.source_path, c.heading, c.block_kind, c.body) for c in page.chunks
    ] == [
        (c.source_path, c.heading, c.block_kind, c.body) for c in plain.chunks
    ]
    assert page.status == what_parse.STATUS_OK

    # 形状不对：不是必见键，不记缺项，更不把整页降级
    weird = parse(
        traveler_doc(advanceMaterials="不是数组", skillUpgradeMaterials={"bad": True}),
        namespace=what_parse.WIKI_NS_TRAVELER,
    )
    assert weird.status == what_parse.STATUS_OK
    assert "missing_key" not in note_codes(weird)


# ---------------------------------------------------------------- 7. 礼物与 dating


def test_gifts_are_pending_relations_not_facts():
    """`name` 是类别不是道具名：只产出待关联数据，不生成 gift.* 事实。"""
    doc = traveler_doc(
        gifts={
            "prefer": [
                {"id": "33081", "icon": "i.png", "name": "茶具", "rarity": 3},
                {"id": "33082", "icon": "j.png", "name": "茶具", "rarity": 2},
            ],
            "hate": [{"id": "33051", "icon": "k.png", "name": "偶像", "rarity": 3}],
        }
    )
    page = parse(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    assert all(not f.field_key.startswith("gift.") for f in page.facts)

    relations = [g.as_dict() for g in page.gifts]
    assert len(relations) == 3
    assert relations[0] == {
        "traveler_id": "139",
        "item_id": "33081",
        "polarity": "prefer",
        "category_name": "茶具",
        "rarity": 3,
        "icon": "i.png",
        "source_path": "/gifts/prefer/0",
    }
    assert relations[2]["polarity"] == "hate"
    assert relations[2]["category_name"] == "偶像"
    # 类别名不进入事实值：正式道具名要跨页关联
    assert all("茶具" not in f.value_text for f in page.facts)


def test_dating_produces_nothing_but_a_note():
    """dating 不产出任何事实、文本块或词条。"""
    doc = traveler_doc(
        dating=[
            {"option": "去图书馆逛逛。", "locationId": "14", "locationIcon": "x.png", "locationName": "学院"}
        ]
    )
    page = parse(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    assert "dating_skipped" in note_codes(page)
    blob = json.dumps([f.value_text for f in page.facts], ensure_ascii=False)
    assert "图书馆" not in blob
    assert all("图书馆" not in c.body for c in page.chunks)
    assert all("图书馆" not in t.meaning_text for t in page.terms)


def test_dating_does_not_change_status():
    page = parse(traveler_doc(dating=[{"option": "x"}]), namespace=what_parse.WIKI_NS_TRAVELER)
    assert page.status == what_parse.STATUS_OK


# ---------------------------------------------------------------- 8. 档案与身份


def test_archive_affiliation_is_separate_from_faction_list():
    """档案「所属」是势力文本，与基本信息里的势力列表分开存。"""
    page = parse(traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER)
    assert [f.value_text for f in facts_of(page, "affiliation")] == ["自由旅人"]
    assert [f.value_text for f in facts_of(page, "traveler.faction")] == ["自由旅人"]
    assert facts_of(page, "affiliation")[0].source_path == "/archive/affiliation"
    assert facts_of(page, "traveler.faction")[0].source_path == "/faction/0"


def test_archive_skill_is_not_an_ability():
    """基础档案里的生活「技能」不等于能力。"""
    page = parse(traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER)
    assert facts_of(page, "profile.skill_note")[0].value_text == "衣物缝纫、治疗外伤"
    assert all(not f.field_key.startswith("profile.") or "ability" not in f.field_key for f in page.facts)


def test_ability_slots_map_to_four_canonical_keys():
    doc = traveler_doc(
        abilities=[
            {"name": name, "icons": [], "effect": eff, "levels": [{"level": 1, "description": "x。"}]}
            for eff, name in (("普", "普攻技"), ("主", "主控技"), ("援", "援护技"), ("绝", "绝招"))
        ]
    )
    page = parse(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    keys = {f.field_key for f in page.facts if f.field_key.startswith("traveler.ability.")}
    assert keys == {
        "traveler.ability.normal",
        "traveler.ability.main",
        "traveler.ability.support",
        "traveler.ability.ultimate",
    }
    labels = {f.extra["slot_label"] for f in page.facts if f.field_key.startswith("traveler.ability.")}
    assert labels == {"普攻", "主控技", "援护技", "绝招"}


def test_talent_has_no_level_axis_and_keeps_order():
    doc = traveler_doc(
        talents=[
            {"icon": "", "name": "第一个", "background": "1", "description": "描述一。"},
            {"icon": "", "name": "第二个", "background": "2", "description": "描述二。"},
        ]
    )
    page = parse(doc, namespace=what_parse.WIKI_NS_TRAVELER)
    talents = facts_of(page, "skill.talent")
    assert [(f.ordinal, f.value_text) for f in talents] == [(1, "描述一。"), (2, "描述二。")]
    assert all("level:" not in f.qualifier for f in talents)
    assert talents[0].extra["axis"] == "talent"


def test_talent_ratio_tokens_available():
    page = parse(traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER)
    talent = facts_of(page, "skill.talent")[0]
    assert talent.extra["ratios"][0]["attribute"] == "暴击率"
    assert talent.extra["ratios"][0]["value"] == "15"


# ---------------------------------------------------------------- 9. 道具


def test_item_fields_are_separate_facts():
    page = parse(item_doc(), namespace=what_parse.WIKI_NS_ITEM)
    desc = facts_of(page, "item.desc")[0]
    assert desc.value_text == "用于赠礼，可提升旅人2000点默契。"
    assert desc.extra["bond_points"] == 2000
    assert facts_of(page, "item.rarity")[0].value_text == "彩"
    assert facts_of(page, "item.rarity")[0].extra["rarity_raw"] == 1
    assert facts_of(page, "item.literary")[0].value_text.startswith("极其昂贵的日用神器")


def test_item_rarity_mapping_covers_1_to_5():
    for raw, label in ((1, "彩"), (2, "金"), (3, "蓝"), (4, "绿"), (5, "灰")):
        page = parse(item_doc(rarity=raw), namespace=what_parse.WIKI_NS_ITEM)
        assert facts_of(page, "item.rarity")[0].value_text == label


def test_item_rarity_outside_mapping_is_reported():
    page = parse(item_doc(rarity=9), namespace=what_parse.WIKI_NS_ITEM)
    assert facts_of(page, "item.rarity") == []
    assert "unknown_panel_key" in note_codes(page)


def test_item_icon_becomes_media_with_source_path():
    page = parse(item_doc(), namespace=what_parse.WIKI_NS_ITEM)
    assert len(page.media) == 1
    media = page.media[0]
    assert media.source_path == "/icon"
    assert media.role == what_parse.ROLE_ICON
    assert media.equivalent_text == "奢豪风枪"
    assert media.role_status == what_parse.JUDGED


# ---------------------------------------------------------------- 10. 来源可回指


def test_every_fact_source_path_is_resolvable():
    """每条事实的 source_path 都能按 JSON Pointer 回读原文。"""
    docs = [
        (traveler_doc(
            levelMap=panel_map(2),
            potentials=[potential("核心潜能", "可回指潜能", "艾蕾主控流派1", 2)],
        ), what_parse.WIKI_NS_TRAVELER),
        (sigil_doc(), what_parse.WIKI_NS_SIGIL),
        (item_doc(), what_parse.WIKI_NS_ITEM),
    ]
    for doc, namespace in docs:
        page = parse(doc, namespace=namespace)
        assert page.facts
        for fact in page.facts:
            hit, value = what_parse.resolve_pointer(doc, fact.source_path)
            assert hit, f"{page.kind} 的 source_path 回读失败：{fact.source_path}"
            assert value is not None


def test_media_and_chunk_source_paths_resolve():
    doc = item_doc()
    page = parse(doc, namespace=what_parse.WIKI_NS_ITEM)
    for media in page.media:
        hit, value = what_parse.resolve_pointer(doc, media.source_path)
        assert hit and isinstance(value, str)


def test_source_url_uses_revision_id():
    page = what_parse.parse_wiki_page(
        item_doc(), namespace=what_parse.WIKI_NS_ITEM, pageid=900, title="道具详情:x", revid=897
    )
    assert page.source_url == "https://www.xtlrwiki.cc/index.php?oldid=897"
    assert page.revid == 897
    assert page.raw_sha256 != ""


# ---------------------------------------------------------------- 11. API 响应入口


def api_payload(pages: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"batchcomplete": True, "query": {"pages": pages}}


def api_page(title: str, ns: int, pageid: int, revid: int, content: Any) -> Dict[str, Any]:
    return {
        "pageid": pageid,
        "ns": ns,
        "title": title,
        "revisions": [
            {
                "revid": revid,
                "timestamp": "2026-12-03T00:00:00Z",
                "slots": {"main": {"content": json.dumps(content, ensure_ascii=False)}},
            }
        ],
    }


def test_api_response_parses_all_three_families():
    payload = api_payload(
        [
            api_page("旅人详情:艾蕾", 3000, 5, 1276, traveler_doc()),
            api_page("秘纹详情:泡沫", 3002, 274, 1255, sigil_doc()),
            api_page("道具详情:奢豪风枪", 3004, 897, 897, item_doc()),
        ]
    )
    pages = what_parse.parse_wiki_api_response(payload)
    assert [p.kind for p in pages] == ["traveler", "sigil", "item"]
    assert [p.status for p in pages] == [what_parse.STATUS_OK] * 3
    assert [p.revid for p in pages] == [1276, 1255, 897]


def test_api_missing_revision_is_not_a_success():
    payload = api_payload(
        [
            {"pageid": 434, "ns": 3004, "title": "道具详情:冒险家的手抄百科"},
            {"pageid": 288, "ns": 3002, "title": "秘纹详情:晚霞", "revisions": []},
        ]
    )
    pages = what_parse.parse_wiki_api_response(payload)
    assert [p.status for p in pages] == [what_parse.STATUS_MISSING_REVISION] * 2
    assert all(p.facts == [] for p in pages)


def test_api_bad_json_is_distinct_from_missing():
    page = {
        "pageid": 1,
        "ns": 3002,
        "title": "秘纹详情:坏页",
        "revisions": [{"revid": 9, "slots": {"main": {"content": "{not json"}}}],
    }
    pages = what_parse.parse_wiki_api_response(api_payload([page]))
    assert pages[0].status == what_parse.STATUS_BAD_JSON
    assert "bad_json" in note_codes(pages[0])


def test_api_empty_content_is_its_own_status():
    page = {
        "pageid": 2,
        "ns": 3002,
        "title": "秘纹详情:空页",
        "revisions": [{"revid": 10, "slots": {"main": {"content": "   "}}}],
    }
    pages = what_parse.parse_wiki_api_response(api_payload([page]))
    assert pages[0].status == what_parse.STATUS_EMPTY


def test_api_payload_without_query_is_rejected():
    with pytest.raises(ValueError):
        what_parse.parse_wiki_api_response({"batchcomplete": True})


def test_unknown_namespace_in_api_response_does_not_guess():
    pages = what_parse.parse_wiki_api_response(
        api_payload([api_page("攻略:某页", 0, 3, 11, {"foo": "bar"})])
    )
    assert pages[0].status == what_parse.STATUS_UNKNOWN_NAMESPACE
    assert pages[0].facts == []


# ---------------------------------------------------------------- 12. 不改动 GameKee 入口


def test_gamekee_parse_entry_is_unchanged():
    """保留 GameKee 原解析入口：原 schema 分派与状态值不受三族适配器影响。"""
    art = what_parse.parse_detail(
        {"content_id": 715315, "title": "关于莉莉", "type": 1, "content_json": "[]"}
    )
    assert art.schema == what_parse.SCHEMA_ARRAY
    assert art.entity_kind == "article"
    assert what_parse.SCHEMA_TJMETA == "tjmeta"
    # 三族 schema 值不与 GameKee 的两种顶层形状重名
    assert what_parse.SCHEMA_WIKI_TRAVELER not in (
        what_parse.SCHEMA_ARRAY,
        what_parse.SCHEMA_TJMETA,
    )


def test_stat_field_key_shared_between_sources():
    """同一套面板标签映射两个源都用，跨源才能对齐同一字段。"""
    assert what_parse.stat_field_key("攻击力") == "stat.attack"
    assert what_parse.stat_field_key("风系伤害") == "stat.element_damage.wind"
