# -*- coding: utf-8 -*-
"""WP8 验收测试：结构字段归一化、潜能筛选、道具直查与礼物多意图/多形态合并。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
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


# ---------------------------------------------------------------- 合成 C5 glossary（不依赖 WP7 未合入资产）


def _synthetic_c5_glossary() -> List[Dict[str, Any]]:
    return [
        {
            "alias": "Q",
            "canonical": "绝招",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "traveler.ability.ultimate"}],
            "kinds": ["traveler"],
            "context": "ability",
            "boundary": "ascii_word",
        },
        {
            "alias": "R",
            "canonical": "绝招",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "traveler.ability.ultimate"}],
            "kinds": ["traveler"],
            "context": "ability",
            "boundary": "ascii_word",
        },
        {
            "alias": "大招",
            "canonical": "绝招",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "traveler.ability.ultimate"}],
            "kinds": ["traveler"],
            "context": "ability",
            "boundary": "zh_longest",
        },
        {
            "alias": "E",
            "canonical": "主控技/援护技",
            "relation": "exact",
            "targets": [
                {"kind": "field", "value": "traveler.ability.main"},
                {"kind": "field", "value": "traveler.ability.support"},
            ],
            "kinds": ["traveler"],
            "context": "ability",
            "boundary": "ascii_word",
        },
        {
            "alias": "战技",
            "canonical": "主控技/援护技",
            "relation": "exact",
            "targets": [
                {"kind": "field", "value": "traveler.ability.main"},
                {"kind": "field", "value": "traveler.ability.support"},
            ],
            "kinds": ["traveler"],
            "context": "ability",
            "boundary": "zh_longest",
        },
        {
            "alias": "普攻伤害加成",
            "canonical": "普攻伤害",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "stat.normal_damage"}],
            "kinds": ["sigil", "traveler"],
            "context": "panel",
            "boundary": "zh_longest",
        },
        {
            "alias": "普攻伤害",
            "canonical": "普攻伤害",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "stat.normal_damage"}],
            "kinds": ["sigil"],
            "context": "panel",
            "boundary": "zh_longest",
        },
        {
            "alias": "普攻",
            "canonical": "普攻",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "traveler.ability.normal"}],
            "kinds": ["traveler"],
            "context": "ability",
            "boundary": "zh_longest",
        },
        {
            "alias": "平A",
            "canonical": "普攻",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "traveler.ability.normal"}],
            "kinds": ["traveler"],
            "context": "ability",
            "boundary": "zh_longest",
        },
        {
            "alias": "后台",
            "canonical": "援护",
            "relation": "exact",
            "targets": [{"kind": "field", "value": "traveler.ability.support"}],
            "kinds": ["traveler"],
            "context": "position",
            "boundary": "zh_longest",
        },
        {
            "alias": "体力",
            "canonical": "干劲",
            "relation": "exact",
            "targets": [{"kind": "entity", "value": "干劲"}],
            "kinds": [],
            "context": "game",
            "boundary": "zh_longest",
        },
        {
            "alias": "圣遗物",
            "canonical": "纹章",
            "relation": "analogy_only",
            "targets": [{"kind": "field", "value": "sigil.main_effect"}],
            "kinds": ["sigil"],
            "context": "any",
            "boundary": "zh_longest",
        },
    ]


# ---------------------------------------------------------------- 合成库夹具构造器


def _para(text: str = "", *, bold: bool = False) -> Dict[str, Any]:
    leaf: Dict[str, Any] = {"text": text}
    if bold:
        leaf["bold"] = True
    return {"type": "paragraph", "children": [leaf]}


def _editor(paras: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    return {"type": "simpleEditor", "data": list(paras)}


def _gk_sigil_article() -> what_parse.ParsedArticle:
    tiers_main = [(lv, [f"主位增伤{10 + lv * 5}%。"], []) for lv in range(1, 7)]
    tiers_sec = [
        (lv, [f"协奏暴伤提升{6 + lv * 4}%。"], [(f"强攻之音 ≥Lv.{10 * lv}", None)])
        for lv in range(1, 6)
    ]
    tiers_sub = [(lv, [f"获得强攻之音{lv + 2}个。"], []) for lv in range(9)]

    def _build_paras(
        tiers: Sequence[Tuple[int, Sequence[str], Sequence[Tuple[str, Optional[str]]]]],
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for idx, (lv, lines, conds) in enumerate(tiers):
            if idx > 0:
                out.append(_para(""))
            out.append(_para(f"Lv{lv}", bold=True))
            for line in lines:
                out.append(_para(line))
            if conds:
                out.append(_para("激活条件：", bold=True))
                for ctext, _ in conds:
                    out.append(_para(ctext))
        return out

    def _entry(name: str, key: str, tiers: Sequence[Any]) -> Dict[str, Any]:
        return {
            "name": _editor([_para(name)]),
            "key": key,
            "desc": _editor([_para(tiers[0][1][0])]),
            "moreInfo": _editor(_build_paras(tiers)),
        }

    blocks = [
        {
            "type": "illustrated-book",
            "data": [
                {
                    "type": "fight-info",
                    "data": {
                        "title": "属性",
                        "levelList": [
                            {
                                "level": 90,
                                "levelInfoList": [
                                    {"title": _editor([_para("攻击")]), "content": _editor([_para("981")])},
                                    {"title": _editor([_para("生命")]), "content": _editor([_para("11730")])},
                                    {"title": _editor([_para("普攻伤害")]), "content": _editor([_para("35%")])},
                                    {"title": _editor([_para("技能伤害")]), "content": _editor([_para("24%")])},
                                    {"title": _editor([_para("绝招伤害")]), "content": _editor([_para("30%")])},
                                ],
                            }
                        ],
                    },
                }
            ],
            "children": [{"text": ""}],
        },
        {
            "type": "illustrated-book",
            "data": [
                {
                    "type": "skill-info",
                    "data": {
                        "title": "主位效果",
                        "isShowTabs": False,
                        "tabs": [],
                        "skillList": [
                            _entry("浮光掠影", "k_main", tiers_main),
                            _entry("碧海回音", "k_sec", tiers_sec),
                        ],
                    },
                }
            ],
            "children": [{"text": ""}],
        },
        {
            "type": "illustrated-book",
            "data": [
                {
                    "type": "skill-info",
                    "data": {
                        "title": "辅位效果",
                        "isShowTabs": False,
                        "tabs": [],
                        "skillList": [_entry("强攻之音", "k_sub", tiers_sub)],
                    },
                }
            ],
            "children": [{"text": ""}],
        },
    ]
    payload = {
        "id": 713854,
        "content_id": 713854,
        "type": 4,
        "title": "浮光掠影",
        "image_num": 0,
        "word_count": 200,
        "updated_at": 1795000000,
        "content_json": json.dumps(blocks, ensure_ascii=False),
    }
    return what_parse.parse_detail(payload, tree_path="/秘纹图鉴/秘纹图鉴/浮光掠影")


def _wiki_item_page(
    *,
    pageid: int,
    revid: int,
    game_id: str,
    name: str,
    desc: str,
    literary: str,
    rarity: int = 2,
) -> what_parse.ParsedWikiPage:
    doc = {
        "id": game_id,
        "name": name,
        "desc": desc,
        "icon": f"https://example.invalid/item_{game_id}.png",
        "rarity": rarity,
        "literary": literary,
    }
    return what_parse.parse_wiki_page(
        doc,
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=pageid,
        title=f"道具详情:{name}",
        revid=revid,
        rev_timestamp="2026-11-25T00:00:00Z",
    )


def _wiki_traveler_page(
    *,
    pageid: int,
    revid: int,
    game_id: str,
    name: str,
    prefer: Sequence[Dict[str, Any]] = (),
    hate: Sequence[Dict[str, Any]] = (),
    potentials: Sequence[Dict[str, Any]] = (),
) -> what_parse.ParsedWikiPage:
    doc = {
        "id": game_id,
        "name": name,
        "icon": f"https://example.invalid/char_{game_id}.png",
        "birthday": "3月5日",
        "affiliation": "星塔旅团",
        "weapon": "风枪",
        "salary": "未知",
        "address": "星塔",
        "experience": "丰富",
        "skill": "钓鱼",
        "tags": [],
        "abilities": [],
        "potentials": list(potentials),
        "talents": [
            {"name": "一阶天赋", "description": "暴击提升10%。", "background": ""},
        ],
        "advanceMaterials": [],
        "skillUpgradeMaterials": [],
        "gifts": {
            "prefer": list(prefer),
            "hate": list(hate),
        },
        "dating": [],
        "levelMap": {
            "90": {"Hp": 12000, "Atk": 1000, "Def": 300, "CritRate": "5%", "CritPower": "150%"},
        },
        "customAttrs": {},
    }
    return what_parse.parse_wiki_page(
        doc,
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=pageid,
        title=f"旅人详情:{name}",
        revid=revid,
        rev_timestamp="2026-11-25T00:00:00Z",
    )


def _gift_entry(item_id: str, category_name: str, rarity: int = 2) -> Dict[str, Any]:
    return {
        "id": item_id,
        "name": category_name,
        "rarity": rarity,
        "icon": f"https://example.invalid/gift_{item_id}.png",
    }


@pytest.fixture()
def wp8_db(tmp_path: Path) -> sqlite3.Connection:
    db_path = tmp_path / "wp8_conn.sqlite3"
    items = [
        _wiki_item_page(
            pageid=4001,
            revid=14001,
            game_id="34001",
            name="燃情蜜罐",
            desc="送给旅人后，可提升旅人2000点默契。",
            literary="炽热甘甜的蜜罐。",
            rarity=1,
        ),
        _wiki_item_page(
            pageid=4002,
            revid=14002,
            game_id="34002",
            name="纳凉风轮",
            desc="夏日清凉小物，可提升旅人500点默契。",
            literary="迎风转动的小纸轮。",
            rarity=3,
        ),
        _wiki_item_page(
            pageid=4003,
            revid=14003,
            game_id="34003",
            name="罐装干劲汽水",
            desc="饮用后可回复30点干劲。",
            literary="嘶嘶作响的气泡仿佛把倦意一并带走。",
            rarity=4,
        ),
        _wiki_item_page(
            pageid=4004,
            revid=14004,
            game_id="34004",
            name="后台旧帽",
            desc="舞台剧幕后人员留下的旧帽子，可用于角色突破。",
            literary="帽檐上还留着排练场的灰尘。",
            rarity=3,
        ),
        _wiki_item_page(
            pageid=4005,
            revid=14005,
            game_id="34005",
            name="清雅茶盏",
            desc="古朴典雅的茶盏，可提升旅人500点默契。",
            literary="盏底印着浅浅的竹叶纹。",
            rarity=3,
        ),
    ]
    travelers = [
        _wiki_traveler_page(
            pageid=3001,
            revid=13001,
            game_id="101",
            name="尘沙",
            prefer=[_gift_entry("34001", "火机", rarity=1)],
            hate=[_gift_entry("34005", "茶具", rarity=3)],
            potentials=[
                {
                    "tag": "核心潜能",
                    "name": "砂浪翻涌",
                    "Build": "流派A",
                    "effect": "主控",
                    "levels": [
                        {
                            "level": 1,
                            "description": "初段造成120%地系伤害，后续每段造成80%伤害，印记触发额外150%伤害。",
                        },
                        {
                            "level": 10,
                            "description": "初段造成200%地系伤害，后续每段造成130%伤害，印记触发额外250%伤害。",
                        },
                    ],
                },
                {
                    "tag": "高稀有度潜能",
                    "name": "尘幕护佑",
                    "Build": "流派B",
                    "effect": "援护",
                    "levels": [
                        {"level": 1, "description": "援护护盾提升20%。"},
                        {"level": 6, "description": "援护护盾提升45%。"},
                    ],
                },
                {
                    "tag": "普通潜能",
                    "name": "轻沙步履",
                    "Build": "流派A",
                    "effect": "主控",
                    "levels": [
                        {"level": 1, "description": "移速提升10%。"},
                        {"level": 6, "description": "移速提升25%。"},
                    ],
                },
            ],
        ),
        _wiki_traveler_page(
            pageid=3002,
            revid=13002,
            game_id="102",
            name="尘沙(源初)",
            prefer=[
                _gift_entry("34001", "火机", rarity=1),
                _gift_entry("34005", "茶具", rarity=3),
            ],
            hate=[],
        ),
        _wiki_traveler_page(
            pageid=3003,
            revid=13003,
            game_id="103",
            name="乙叶",
            prefer=[_gift_entry("34005", "茶具", rarity=3)],
            hate=[_gift_entry("34001", "火机", rarity=1)],
        ),
    ]
    what_db.build_from_articles(db_path, [_gk_sigil_article()], wiki_pages=[*items, *travelers])
    conn = what_db.open_db(str(db_path))
    try:
        # 为「尘沙」形态补齐别名（模拟同族并列与显式「艾琳娜」别名）
        cs_row = conn.execute(
            "SELECT entity_id FROM entity WHERE canonical_name='尘沙' AND kind='traveler'"
        ).fetchone()
        cs_origin_row = conn.execute(
            "SELECT entity_id FROM entity WHERE canonical_name='尘沙(源初)' AND kind='traveler'"
        ).fetchone()
        assert cs_row is not None and cs_origin_row is not None
        conn.execute(
            "INSERT OR IGNORE INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES(?,?,?,?,?)",
            (what_query.norm_key("艾琳娜"), "艾琳娜", int(cs_origin_row["entity_id"]), "manual", "global"),
        )
        conn.commit()
        yield conn
    finally:
        conn.close()


def _eid(conn: sqlite3.Connection, canonical_name: str, kind: str) -> int:
    row = conn.execute(
        "SELECT entity_id FROM entity WHERE canonical_name=? AND kind=?",
        (canonical_name, kind),
    ).fetchone()
    assert row is not None, f"missing entity {(canonical_name, kind)}"
    return int(row["entity_id"])


# ---------------------------------------------------------------- 1. 槽位修复与结构字段词表


class TestSlotAndFieldNormalization:
    def test_slot_secondary_effect_condition_no_longer_degrades(self, wp8_db: sqlite3.Connection) -> None:
        assert what_query._SLOT_FIELDS["协奏"] == "sigil.secondary_effect"
        assert what_query._SLOT_FIELDS["协奏效果"] == "sigil.secondary_effect"

        hit = what_query.run_query(
            wp8_db,
            {
                "mode": "field",
                "subject": {"name": None},
                "fields": ["sigil.main_effect", "sigil.secondary_effect", "sigil.sub_effect"],
                "conditions": {"slot": "协奏", "keyword": "协奏暴伤"},
            },
        )
        assert hit.status == "ok"
        assert hit.candidates
        assert all(c.field_key == "sigil.secondary_effect" for c in hit.candidates)
        assert any("协奏暴伤提升" in c.value for c in hit.candidates)

        conflict = what_query.run_query(
            wp8_db,
            {
                "mode": "field",
                "subject": {"name": None},
                "fields": ["sigil.main_effect"],
                "conditions": {"slot": "协奏效果"},
            },
        )
        assert conflict.status == "not_found"
        assert conflict.candidates == []

    def test_field_synonyms_damage_stats_and_item_fields(self) -> None:
        assert what_query.resolve_field("普攻伤害") == "stat.normal_damage"
        assert what_query.resolve_field("普攻伤害加成") == "stat.normal_damage"
        assert what_query.resolve_field("stat.normal_damage") == "stat.normal_damage"
        assert what_query.resolve_field("技能伤害") == "stat.skill_damage"
        assert what_query.resolve_field("技能伤害加成") == "stat.skill_damage"
        assert what_query.resolve_field("stat.skill_damage") == "stat.skill_damage"
        assert what_query.resolve_field("绝招伤害") == "stat.ult_damage"
        assert what_query.resolve_field("绝招伤害加成") == "stat.ult_damage"
        assert what_query.resolve_field("stat.ult_damage") == "stat.ult_damage"

        for alias in ("item.desc", "说明", "用途", "效果", "干什么用"):
            assert what_query.resolve_field(alias) == "item.desc"
        for alias in ("item.literary", "风味", "风味文案", "风味文本", "原文描述"):
            assert what_query.resolve_field(alias) == "item.literary"

    def test_normalize_protected_spans_item_note_and_book_title(self) -> None:
        glossary = _synthetic_c5_glossary()
        q1 = "《后台旧帽》干什么用？风味文本是什么？"
        # 保护《后台旧帽》跨度，不得被其中的「后台」误映射为 traveler.ability.support
        fields1 = what_query.normalize_query_fields(
            q1,
            entity_kind="item",
            protected_spans=[(0, 6)],
            glossary=glossary,
        )
        assert fields1 == ["item.desc", "item.literary"]
        assert "traveler.ability.support" not in fields1

        q2 = "《浮光掠影》体力之音30级主位效果"
        # 保护《浮光掠影》与「体力之音30级」跨度
        fields2 = what_query.normalize_query_fields(
            q2,
            entity_kind="sigil",
            protected_spans=[(0, 6), (6, 13)],
            glossary=glossary,
        )
        assert fields2 == ["sigil.main_effect"]

    def test_normalize_ascii_word_boundary_no_latin_false_positives(self) -> None:
        glossary = _synthetic_c5_glossary()
        # Rei / Que / Elena / Q08 / R2 均不得触发 Q/R/E
        assert what_query.normalize_query_fields(
            "Rei、Que、Elena、Q08和R2的攻击力是多少？",
            entity_kind="traveler",
            glossary=glossary,
        ) == ["stat.attack"]

        # 独立 Q/R/大招 -> ultimate；独立 E/战技 -> [main, support] 分开双槽
        assert what_query.normalize_query_fields(
            "优叶的Q和r技能",
            entity_kind="traveler",
            glossary=glossary,
        ) == ["traveler.ability.ultimate"]
        assert what_query.normalize_query_fields(
            "优叶的大招",
            entity_kind="traveler",
            glossary=glossary,
        ) == ["traveler.ability.ultimate"]
        assert what_query.normalize_query_fields(
            "优叶的E和战技",
            entity_kind="traveler",
            glossary=glossary,
        ) == ["traveler.ability.main", "traveler.ability.support"]

    def test_normalize_normal_damage_vs_normal_ability_and_analogy_only(self) -> None:
        glossary = _synthetic_c5_glossary()
        # 秘纹语境：普攻伤害/普攻伤害加成 -> stat.normal_damage，绝不被「普攻」截胡
        assert what_query.normalize_query_fields(
            "《浮光掠影》90级普攻伤害加成和技能伤害、绝招伤害",
            entity_kind="sigil",
            protected_spans=[(0, 6)],
            glossary=glossary,
        ) == ["stat.normal_damage", "stat.skill_damage", "stat.ult_damage"]

        # 旅人语境：普攻 / 平A -> traveler.ability.normal；秘纹语境不触发 traveler.ability.normal
        assert what_query.normalize_query_fields(
            "优叶的普攻和平A倍率",
            entity_kind="traveler",
            glossary=glossary,
        ) == ["traveler.ability.normal"]
        assert what_query.normalize_query_fields(
            "《浮光掠影》的普攻和平A",
            entity_kind="sigil",
            protected_spans=[(0, 6)],
            glossary=glossary,
        ) == []

        # analogy_only 绝不映射为结构字段（即使测试 glossary 中携带了 targets）
        assert what_query.normalize_query_fields(
            "圣遗物是什么？",
            entity_kind="sigil",
            glossary=glossary,
        ) == []

    def test_panel_fields_for_entity_and_exact_item_lookup(self, wp8_db: sqlite3.Connection) -> None:
        sigil_eid = _eid(wp8_db, "浮光掠影", "sigil")
        traveler_eid = _eid(wp8_db, "尘沙", "traveler")
        item_eid = _eid(wp8_db, "罐装干劲汽水", "item")

        sigil_panel = what_query.panel_fields_for_entity(wp8_db, sigil_eid, "sigil")
        assert sigil_panel == [
            "stat.hp",
            "stat.attack",
            "stat.normal_damage",
            "stat.skill_damage",
            "stat.ult_damage",
        ]
        # 验证秘纹 90 级面板精确数值，绝不跨单位合并
        sigil_res = what_query.run_query(
            wp8_db,
            {
                "mode": "field",
                "subject": {"name": "浮光掠影", "kind": "sigil"},
                "fields": sigil_panel,
                "levels": [90],
            },
        )
        assert sigil_res.status == "ok"
        by_fk = {c.field_key: c.value for c in sigil_res.candidates}
        assert by_fk["stat.attack"] == "981"
        assert by_fk["stat.normal_damage"] == "35%"

        traveler_panel = what_query.panel_fields_for_entity(wp8_db, traveler_eid, "traveler")
        assert "stat.attack" in traveler_panel and "stat.hp" in traveler_panel
        assert what_query.panel_fields_for_entity(wp8_db, item_eid, "item") == []

        # 道具 item.desc / item.literary 精确直查（罐装干劲汽水 30 点 + 风味）
        item_res = what_query.run_query(
            wp8_db,
            {
                "mode": "field",
                "subject": {"name": "罐装干劲汽水", "kind": "item"},
                "fields": ["用途", "风味文案"],
            },
        )
        assert item_res.status == "ok"
        item_by_fk = {c.field_key: c for c in item_res.candidates}
        assert "30点干劲" in item_by_fk["item.desc"].value
        assert "气泡" in item_by_fk["item.literary"].value
        assert item_by_fk["item.desc"].source_url == "https://www.xtlrwiki.cc/index.php?oldid=14003"


# ---------------------------------------------------------------- 2. 潜能筛选（A8）


class TestSelectPotentialRows:
    def test_filter_by_kind_slot_build_name_and_keep_ratios_separate(self, wp8_db: sqlite3.Connection) -> None:
        cs_eid = _eid(wp8_db, "尘沙", "traveler")
        rows = what_db_rows = what_query._fact_rows(wp8_db, cs_eid, "traveler.potential")
        assert len(rows) == 6

        core = what_query.select_potential_rows(rows, kinds=["核心"])
        assert len(core) == 2
        assert all(r["extra"]["name"] == "砂浪翻涌" for r in core)
        # 初段、后续、印记百分比绝不合并计算
        lv10 = [r for r in core if what_query.qualifier_level(r["qualifier"]) == 10][0]
        assert "200%" in lv10["value_text"]
        assert "130%" in lv10["value_text"]
        assert "250%" in lv10["value_text"]
        assert "580%" not in lv10["value_text"]

        rare_support = what_query.select_potential_rows(rows, kinds=["稀有"], slots=["援护"])
        assert len(rare_support) == 2
        assert all(r["extra"]["name"] == "尘幕护佑" for r in rare_support)

        build_a = what_query.select_potential_rows(rows, builds=["流派A"], slots=["主控"])
        assert {r["extra"]["name"] for r in build_a} == {"砂浪翻涌", "轻沙步履"}

        named = what_query.select_potential_rows(rows, names=["轻沙步履"])
        assert len(named) == 2
        assert all(r["extra"]["name"] == "轻沙步履" for r in named)

    def test_ordinal_requires_reliable_wiki_source_order(self, wp8_db: sqlite3.Connection) -> None:
        cs_eid = _eid(wp8_db, "尘沙", "traveler")
        rows = what_query._fact_rows(wp8_db, cs_eid, "traveler.potential")

        first = what_query.select_potential_rows(rows, ordinal=1)
        assert len(first) == 2
        assert all(r["extra"]["name"] == "砂浪翻涌" for r in first)
        assert all(r["order_basis"] == "wiki_source_order" for r in first)
        assert all("按图鉴收录顺序" in r["order_note"] for r in first)

        second_main = what_query.select_potential_rows(rows, slots=["主控"], ordinal=2)
        assert len(second_main) == 2
        assert all(r["extra"]["name"] == "轻沙步履" for r in second_main)
        assert all(r["order_basis"] == "wiki_source_order" for r in second_main)

        # 缺少可靠顺序信息的合成行，传入 ordinal 时绝不瞎猜
        unreliable_rows = [
            {"name": "未知潜能甲", "tag_kind": "core", "value_text": "甲"},
            {"name": "未知潜能乙", "tag_kind": "rare", "value_text": "乙"},
        ]
        assert what_query.select_potential_rows(unreliable_rows, ordinal=1) == []
        # 即使有相同占位 ordinal，也拒绝猜测
        same_ord_rows = [
            {"name": "潜能甲", "tag_kind": "core", "ordinal": 1, "value_text": "甲"},
            {"name": "潜能乙", "tag_kind": "rare", "ordinal": 1, "value_text": "乙"},
        ]
        assert what_query.select_potential_rows(same_ord_rows, ordinal=1) == []


# ---------------------------------------------------------------- 3. 礼物合并与多形态（C6）


class TestGiftCompositeAndMorphs:
    def test_bare_chensha_keeps_both_morphs_while_explicit_selects_one(self, wp8_db: sqlite3.Connection) -> None:
        eid_base = _eid(wp8_db, "尘沙", "traveler")
        eid_origin = _eid(wp8_db, "尘沙(源初)", "traveler")

        req = what_query.resolve_gift_request(
            wp8_db,
            "尘沙喜欢什么礼物？",
            [
                {"entity_id": eid_base, "kind": "traveler"},
                {"entity_id": eid_origin, "kind": "traveler"},
            ],
        )
        assert req == what_query.GiftRequest(
            traveler_entity_ids=(eid_base, eid_origin),
            item_entity_ids=(),
            intents=("list",),
            polarity="prefer",
        )

        ans = what_query.answer_gift_question(wp8_db, "尘沙喜欢什么礼物？", request=req)
        assert ans is not None and ans.status == "ok"
        assert len(ans.parts) == 2
        assert "尘沙喜欢燃情蜜罐" in ans.parts[0].text
        assert "尘沙(源初)喜欢燃情蜜罐、清雅茶盏" in ans.parts[1].text
        assert ans.parts[0].source_urls == ("https://www.xtlrwiki.cc/index.php?oldid=13001",)
        assert ans.parts[1].source_urls == ("https://www.xtlrwiki.cc/index.php?oldid=13002",)
        assert "火机" not in ans.text and "茶具" not in ans.text

        # 显式指明「艾琳娜」（尘沙(源初)）只答源初形态
        explicit_ans = what_query.answer_gift_question(wp8_db, "艾琳娜喜欢什么礼物？")
        assert explicit_ans is not None and explicit_ans.status == "ok"
        assert len(explicit_ans.parts) == 1
        assert explicit_ans.travel == "尘沙(源初)"
        assert "清雅茶盏" in explicit_ans.text

    def test_honey_pot_reverse_plus_bond_points_composite(self, wp8_db: sqlite3.Connection) -> None:
        eid_pot = _eid(wp8_db, "燃情蜜罐", "item")
        q = "燃情蜜罐谁喜欢，送了能加多少默契？"
        req = what_query.resolve_gift_request(
            wp8_db,
            q,
            {"item": [{"entity_id": eid_pot, "kind": "item"}]},
        )
        assert req == what_query.GiftRequest(
            traveler_entity_ids=(),
            item_entity_ids=(eid_pot,),
            intents=("reverse", "bond"),
            polarity="prefer",
        )

        ans = what_query.answer_gift_question(wp8_db, q, request=req)
        assert ans is not None and ans.status == "ok"
        assert ans.kind == "composite"
        assert ans.points == 2000
        assert len(ans.parts) == 2

        p_rev, p_bond = ans.parts
        assert p_rev.intent == "reverse" and p_rev.status == "ok"
        assert "尘沙和尘沙(源初)都喜欢燃情蜜罐" in p_rev.text
        assert set(p_rev.source_urls) == {
            "https://www.xtlrwiki.cc/index.php?oldid=13001",
            "https://www.xtlrwiki.cc/index.php?oldid=13002",
        }

        assert p_bond.intent == "bond" and p_bond.status == "ok"
        assert p_bond.points == 2000
        assert "2000 点默契" in p_bond.text
        assert p_bond.source_urls == ("https://www.xtlrwiki.cc/index.php?oldid=14001",)
        assert "火机" not in ans.text

        # 直接字符串入口也能打出同一组合结果
        direct = what_query.answer_gift_question(wp8_db, q)
        assert direct is not None
        assert direct.points == 2000
        assert len(direct.parts) == 2
        assert "尘沙和尘沙(源初)" in direct.text

    def test_yiye_pinwheel_bond_plus_preference_unlabeled_not_forbidden(self, wp8_db: sqlite3.Connection) -> None:
        eid_yiye = _eid(wp8_db, "乙叶", "traveler")
        eid_pinwheel = _eid(wp8_db, "纳凉风轮", "item")
        q = "送乙叶纳凉风轮能加多少默契？乙叶喜欢吗？"

        req = what_query.resolve_gift_request(
            wp8_db,
            q,
            [
                {"entity_id": eid_yiye, "kind": "traveler"},
                {"entity_id": eid_pinwheel, "kind": "item"},
            ],
        )
        assert req == what_query.GiftRequest(
            traveler_entity_ids=(eid_yiye,),
            item_entity_ids=(eid_pinwheel,),
            intents=("bond", "preference"),
            polarity="prefer",
        )

        ans = what_query.answer_gift_question(wp8_db, q, request=req)
        assert ans is not None and ans.status == "ok"
        assert ans.kind == "composite"
        assert ans.points == 500
        assert len(ans.parts) == 2

        p_bond, p_pref = ans.parts
        assert p_bond.intent == "bond" and p_bond.status == "ok"
        assert "500 点默契" in p_bond.text
        assert p_bond.source_urls == ("https://www.xtlrwiki.cc/index.php?oldid=14002",)

        assert p_pref.intent == "preference" and p_pref.status == "not_found"
        assert "未标注" in p_pref.text
        assert "不能送" not in p_pref.text
        assert p_pref.source_urls == ("https://www.xtlrwiki.cc/index.php?oldid=13003",)

    def test_polarity_hate_and_ambiguous_like_or_dislike_phrase(self, wp8_db: sqlite3.Connection) -> None:
        # 「喜不喜欢」不得被子串「不喜欢」误判为 hate
        eid_yiye = _eid(wp8_db, "乙叶", "traveler")
        eid_tea = _eid(wp8_db, "清雅茶盏", "item")
        req_like_q = what_query.resolve_gift_request(
            wp8_db,
            "乙叶喜不喜欢清雅茶盏？",
            [
                {"entity_id": eid_yiye, "kind": "traveler"},
                {"entity_id": eid_tea, "kind": "item"},
            ],
        )
        assert req_like_q.polarity == "prefer"
        ans_like = what_query.answer_gift_question(wp8_db, "乙叶喜不喜欢清雅茶盏？", request=req_like_q)
        assert ans_like is not None and ans_like.status == "ok"
        assert ans_like.text == "喜欢。"

        # 明确 hate 极性反查
        ans_hate = what_query.answer_gift_question(wp8_db, "谁不喜欢燃情蜜罐？")
        assert ans_hate is not None and ans_hate.status == "ok"
        assert ans_hate.items == ["乙叶"]
        assert "乙叶都不喜欢燃情蜜罐" in ans_hate.text
        assert "火机" not in ans_hate.text

    def test_reverse_lookup_strictly_uses_game_item_id_not_content_id(self, tmp_path: Path) -> None:
        """即使 gift_relation.item_cid 指向另一篇道具页，只要 item_id 对齐游戏道具 ID 仍能查出。"""
        db_path = tmp_path / "item_id_strict.sqlite3"
        item_a = _wiki_item_page(
            pageid=4101,
            revid=14101,
            game_id="99001",
            name="星辰徽章",
            desc="可提升旅人500点默契。",
            literary="微光闪烁。",
        )
        item_b = _wiki_item_page(
            pageid=4102,
            revid=14102,
            game_id="99002",
            name="干扰道具",
            desc="无点数。",
            literary="占位。",
        )
        trav = _wiki_traveler_page(
            pageid=3101,
            revid=13101,
            game_id="201",
            name="优叶",
            prefer=[_gift_entry("99001", "徽章类")],
        )
        what_db.build_from_articles(db_path, [], wiki_pages=[item_a, item_b, trav])
        conn = what_db.open_db(str(db_path))
        try:
            # 故意把 gift_relation.item_cid 改指 item_b 的 content_id，验证查档只认 gr.item_id='99001'
            b_cid = what_db.wiki_content_id(what_parse.WIKI_NS_ITEM, 4102)
            conn.execute("UPDATE gift_relation SET item_cid=? WHERE item_id='99001'", (b_cid,))
            conn.commit()
            ans = what_query.answer_gift_question(conn, "谁喜欢星辰徽章？")
            assert ans is not None and ans.status == "ok"
            assert ans.items == ["优叶"]
            assert "徽章类" not in ans.text
            # 反查干扰道具（item_id='99002'）绝不能误中优叶
            ans_b = what_query.answer_gift_question(conn, "谁喜欢干扰道具？")
            assert ans_b is None
        finally:
            conn.close()
