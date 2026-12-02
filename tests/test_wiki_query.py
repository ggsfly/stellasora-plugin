#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""两条查询链的统一裁定（P4）：精确 `what_query` 与自然语言 `what_rag` 同档同值同出处。

全部零联网、零真实快照：用 P2 的 `parse_wiki_page` 造真实形状的三族页面，再交给 P3 的
`build_from_articles(wiki_pages=...)` 建一个小库，两条链都只读这个库。

运行：
    F:/MaiBot/.venv/Scripts/python.exe -X utf8 -B -m pytest -p no:cacheprovider tests/test_wiki_query.py -q

覆盖（计划 §3、§4、§7 阶段 2/3）：
  1. 缺省档：旅人面板 90、秘纹面板 90、能力 10；
  2. 核心潜能：有 10 取 10、只到 9 时缺省取 9 并标注、显式问 10 不换档；
  3. 无分级核心潜能不标等级；稀有/普通潜能默认 6；
  4. 秘纹主位 6%/12%、辅位初始 8 且不取等级；鹿鸣协奏逐档门槛；
  5. 同一条问句混问不同等级轴时各挂各的；
  6. 跨级两端比较（初始到满级）两端都取；
  7. 五个礼物示例问答逐字对齐计划 §4，且答复里没有类别词；
  8. 冲突场景只答 wiki 值且可追溯；
  9. 关闭向量（无 dense_candidates）也能精确回答；
 10. 既有档案 / CV / 媒体小样本仍可查；
 11. v2 旧代（1.6.0 发布的 schema）只读仍能答同样的 GameKee 档案 / CV / 媒体。
  12. 材料问句回归：泛问材料总表仍走旧 GameKee 专题入口；带「升级」字样的
      能力倍率问句仍按能力倍率回答。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import sqlite3
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import what_db  # noqa: E402
import what_parse  # noqa: E402
import what_query  # noqa: E402
import what_rag  # noqa: E402


# ---------------------------------------------------------------- 样本：三族页面


def traveler_doc(
    *,
    game_id: str = "139",
    name: str = "艾蕾",
    panel_levels: Sequence[int] = (1, 90),
    ability_levels: Sequence[Tuple[int, str]] = (),
    potentials: Optional[List[Dict[str, Any]]] = None,
    gifts: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    talents: Optional[List[Dict[str, Any]]] = None,
    hp_level90: str = "7484",
    attack_level90: str = "999",
) -> Dict[str, Any]:
    """42 名旅人共有键 + 可指定档位覆盖的面板/能力/潜能。"""
    level_map = {
        str(level): {
            "Hp": hp_level90 if level == 90 else "100",
            "Atk": attack_level90 if level == 90 else "10",
            "Def": "190",
            "CritRate": "5%",
            "CritPower": "150%",
        }
        for level in panel_levels
    }
    return {
        "id": game_id,
        "name": name,
        "star": "5",
        "element": "水",
        "elementId": "1",
        "faction": ["自由旅人"],
        "position": ["先锋"],
        "distance": "近战",
        "archive": {
            "name": name,
            "skill": "衣物缝纫",
            "reason": "孩子们需要我的照顾。",
            "salary": "委托就先不接啦",
            "weapon": "柴刀与晾衣杆",
            "address": "米拉什小镇-雏菊孤儿院",
            "birthday": "3月21日",
            "experience": "██",
            "affiliation": "自由旅人",
        },
        "talents": talents
        if talents is not None
        else [
            {
                "icon": "",
                "name": "特殊清扫工具",
                "background": "1",
                "description": "艾蕾技能暴击率提升15%。",
            }
        ],
        "abilities": [
            {
                "name": "家务用重斩",
                "icons": [],
                "effect": "普",
                "levels": [
                    {"level": level, "description": description}
                    for level, description in (
                        ability_levels
                        or (
                            (1, "三段：攻击力6.8%x2水系普攻伤害"),
                            (10, "三段：攻击力11.9%x2水系普攻伤害"),
                        )
                    )
                ],
            }
        ],
        "potentials": potentials if potentials is not None else [],
        "gifts": gifts if gifts is not None else {"hate": [], "prefer": []},
        "dating": [],
        "levelMap": level_map,
        "customAttrs": {},
    }


def potential_doc(
    *,
    tag: str,
    name: str,
    level_descriptions: Sequence[Tuple[int, str]],
    effect: str = "主控",
    build: str = "流派1",
) -> Dict[str, Any]:
    return {
        "tag": tag,
        "name": name,
        "Build": build,
        "icons": [],
        "effect": effect,
        "levels": [{"level": level, "description": text} for level, text in level_descriptions],
        "cornericon": "",
        "image_name": "",
    }


def sigil_doc(
    *,
    game_id: str = "212008",
    name: str = "泡沫",
    main_levels: Sequence[Tuple[int, str]] = ((1, "全队水系伤害提升6%。"), (6, "全队水系伤害提升12%。")),
    secondary: Optional[List[Dict[str, Any]]] = None,
    sub_effects: Optional[List[Dict[str, Any]]] = None,
    panel_levels: Sequence[int] = (1, 90),
) -> Dict[str, Any]:
    return {
        "id": game_id,
        "name": name,
        "note": ["水之音"],
        "noteId": ["90018"],
        "star": "3",
        "tags": ["801"],
        "avatar": "avatar.png",
        "poster": "poster.png",
        "element": "水",
        "elementId": "1",
        "position": ["元素"],
        "levelMap": {
            str(level): {
                "main_attname": "攻击力",
                "main_attvalue": "5" if level == 1 else "500",
                "sub_attname": "生命",
                "sub_attvalue": "50" if level == 1 else "5000",
            }
            for level in panel_levels
        },
        "mainEffects": [
            {
                "name": "涌水泡沫",
                "icons": [],
                "levels": [
                    {"level": level, "description": text} for level, text in main_levels
                ],
            }
        ],
        "secondaryEffects": secondary or [],
        "subEffects": sub_effects
        if sub_effects is not None
        else [
            {
                "id": "90018",
                "icon": "note.png",
                "name": "水之音",
                "level": "8",
                "description": "每个提升0.3%水系伤害",
            }
        ],
        "customAttrs": {},
    }


def item_doc(*, game_id: str, name: str, desc: str = "用于赠礼，可提升旅人2000点默契。") -> Dict[str, Any]:
    return {
        "id": game_id,
        "name": name,
        "desc": desc,
        "icon": f"https://example.invalid/Icon/Item/item_{game_id}.png",
        "rarity": 1,
        "literary": "",
    }


def gk_article(
    content_id: int,
    *,
    title: str,
    entity_kind: str = "traveler",
    facts: Sequence[what_parse.Fact] = (),
    chunks: Sequence[what_parse.Chunk] = (),
    source_url: Optional[str] = None,
) -> what_parse.ParsedArticle:
    """最小 GameKee 文章：只带本测试关心的事实与块。"""
    return what_parse.ParsedArticle(
        content_id=content_id,
        title=title,
        title_alt=None,
        title_alt_source=None,
        summary=None,
        type=None,
        category="旅人图鉴",
        tree_path=f"/旅人图鉴/旅人图鉴/{title}",
        list_entry_id=None,
        detail_updated_at=None,
        list_updated_at=None,
        word_count=0,
        image_num=0,
        schema=None,
        status=what_parse.STATUS_OK,
        source_url=source_url or f"https://www.gamekee.com/stellasora/{content_id}.html",
        raw_sha256="0" * 64,
        raw_gzip=b"",
        entity_kind=entity_kind,
        entity_name=title,
        entity_name_source="title",
        chunks=list(chunks),
        facts=list(facts),
        media=[],
        terms=[],
        links=[],
        pool_pairs=[],
        cv_rows=[],
        levels=[],
        stat_labels=[],
        blocks=[],
        notes=[],
    )


def gk_fact(field_key: str, value: str, qualifier: str = "", ordinal: int = 1, **extra: Any) -> what_parse.Fact:
    return what_parse.Fact(
        field_key=field_key,
        qualifier=qualifier,
        ordinal=ordinal,
        source_path=f"/{field_key}/value",
        value_text=value,
        extra=dict(extra),
    )


def page(doc: Dict[str, Any], *, namespace: int, pageid: int, title: str, revid: int = 700):
    return what_parse.parse_wiki_page(
        doc, namespace=namespace, pageid=pageid, title=title, revid=revid
    )


# ---------------------------------------------------------------- 小库夹具


GIFTS: Dict[str, Dict[str, str]] = {
    "轻巧风枪": "33011",
    "精致风枪": "33012",
    "奢豪风枪": "33013",
    "明日新星": "33021",
    "初露锋芒": "33022",
    "闪耀之巅": "33023",
    "鎏金陶碗": "33031",
    "飞花瓷杯": "33032",
    "玄灵药壶": "33033",
    "欢心爱烛": "33041",
}

YIYE_PREFER = (
    "轻巧风枪", "精致风枪", "奢豪风枪", "明日新星", "初露锋芒",
    "闪耀之巅", "鎏金陶碗", "飞花瓷杯", "玄灵药壶",
)
AILEI_HATE = ("明日新星", "初露锋芒", "闪耀之巅")
HUANXIN_LOVERS = (
    "千都世", "卡西米拉", "卡娜丝", "优叶", "小禾", "密涅瓦",
    "尘沙", "尘沙（源初）", "格芮", "特丽莎", "猫眼", "翡冷翠", "紫槿", "风影",
)


def _gift_items(names: Sequence[str], *, pageid_base: int) -> Tuple[List[Any], List[Dict[str, Any]]]:
    """道具页 + 礼物关系项（`name` 是类别，故意用一个和道具名不同的类别词）。"""
    item_pages = [
        page(
            item_doc(game_id=GIFTS[name], name=name),
            namespace=what_parse.WIKI_NS_ITEM,
            pageid=pageid_base + index,
            title=f"道具详情:{name}",
        )
        for index, name in enumerate(names)
    ]
    relations = [
        {"id": GIFTS[name], "name": "赠礼", "rarity": 1, "icon": f"{GIFTS[name]}.png"}
        for name in names
    ]
    return item_pages, relations


def build_library(tmp_path: Path, *, name: str = "p4.sqlite3") -> Tuple[Path, Any]:
    """一条完整的小库：旅人（面板/能力/潜能/礼物）、秘纹（主位/协奏/辅位）、道具。"""
    item_pages_all: List[Any] = []
    item_relations: List[Dict[str, Any]] = []
    for offset, names in enumerate((YIYE_PREFER, AILEI_HATE, ("欢心爱烛",))):
        pages, relations = _gift_items(names, pageid_base=900 + offset * 40)
        item_pages_all.extend(pages)
        item_relations.extend(relations)
    # 去重：同一道具只留一页
    unique_items: Dict[str, Any] = {}
    for item_page in item_pages_all:
        unique_items[item_page.game_id] = item_page
    item_pages_all = list(unique_items.values())
    relation_by_id = {relation["id"]: relation for relation in item_relations}
    item_relations = list(relation_by_id.values())

    def relations_for(names: Sequence[str]) -> Dict[str, List[Dict[str, Any]]]:
        return {
            "prefer": [relation_by_id[GIFTS[name]] for name in names],
            "hate": [],
        }

    ailei = page(
        traveler_doc(
            game_id="139",
            name="艾蕾",
            gifts={
                "prefer": [],
                "hate": [relation_by_id[GIFTS[name]] for name in AILEI_HATE],
            },
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=1001,
        title="旅人详情:艾蕾",
    )
    yiye = page(
        traveler_doc(
            game_id="140",
            name="乙叶",
            gifts={**relations_for(YIYE_PREFER), "hate": [relation_by_id[GIFTS["欢心爱烛"]]]},
            attack_level90="888",
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=1002,
        title="旅人详情:乙叶",
    )
    travelers_loving_candle = [
        page(
            traveler_doc(
                game_id=str(200 + index),
                name=name,
                gifts={"prefer": [relation_by_id[GIFTS["欢心爱烛"]]], "hate": []},
            ),
            namespace=what_parse.WIKI_NS_TRAVELER,
            pageid=1100 + index,
            title=f"旅人详情:{name}",
        )
        for index, name in enumerate(HUANXIN_LOVERS)
    ]

    # 潜能：核心有 10 / 核心只到 9 / 无分级核心 / 稀有 / 普通
    potential_traveler = page(
        traveler_doc(
            game_id="141",
            name="潜能样本",
            potentials=[
                potential_doc(
                    tag="核心潜能",
                    name="十档核心",
                    level_descriptions=[
                        (level, f"十档核心 Lv.{level} 描述") for level in range(1, 11)
                    ],
                    effect="主控",
                    build="流派A",
                ),
                potential_doc(
                    tag="核心潜能",
                    name="九档核心",
                    level_descriptions=[
                        (level, f"九档核心 Lv.{level} 描述") for level in range(1, 10)
                    ],
                    effect="援护",
                    build="流派B",
                ),
                potential_doc(
                    tag="核心潜能",
                    name="固定核心",
                    level_descriptions=[(1, "固定描述，不分级。")],
                    effect="绝招",
                    build="流派C",
                ),
                potential_doc(
                    tag="高稀有度潜能",
                    name="稀有样本",
                    level_descriptions=[
                        (level, f"稀有样本 Lv.{level} 描述") for level in range(1, 9)
                    ],
                    effect="普攻",
                    build="流派D",
                ),
                potential_doc(
                    tag="普通潜能",
                    name="普通样本",
                    level_descriptions=[
                        (level, f"普通样本 Lv.{level} 描述") for level in range(1, 9)
                    ],
                    effect="普攻",
                    build="流派E",
                ),
            ],
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=1003,
        title="旅人详情:潜能样本",
    )

    paomo = page(
        sigil_doc(
            game_id="212008",
            name="泡沫",
            secondary=[
                {
                    "id": "5001",
                    "name": "涌泉协奏",
                    "levels": [
                        {
                            "level": 1,
                            "description": "协奏 Lv.1 描述",
                            "conditions": [
                                {"id": "90018", "name": "水之音", "limit": "≥Lv.10"}
                            ],
                        },
                        {
                            "level": 2,
                            "description": "协奏 Lv.2 描述",
                            "conditions": [
                                {"id": "90018", "name": "水之音", "limit": "≥Lv.20"}
                            ],
                        },
                    ],
                }
            ],
        ),
        namespace=what_parse.WIKI_NS_SIGIL,
        pageid=2001,
        title="秘纹详情:泡沫",
    )
    luming = page(
        sigil_doc(
            game_id="212009",
            name="鹿鸣",
            main_levels=((1, "鹿鸣主位 Lv.1 描述"), (6, "鹿鸣主位 Lv.6 描述")),
            secondary=[
                {
                    "id": "5002",
                    "name": "鹿鸣协奏",
                    "levels": [
                        {
                            "level": 1,
                            "description": "鹿鸣协奏 Lv.1 描述",
                            "conditions": [
                                {"id": "90019", "name": "技巧之音", "limit": "≥Lv.10"},
                                {"id": "90020", "name": "地之音", "limit": "≥Lv.10"},
                            ],
                        },
                        {
                            "level": 2,
                            "description": "鹿鸣协奏 Lv.2 描述",
                            "conditions": [
                                {"id": "90019", "name": "技巧之音", "limit": "≥Lv.20"},
                                {"id": "90020", "name": "地之音", "limit": "≥Lv.20"},
                            ],
                        },
                    ],
                }
            ],
            sub_effects=[
                {
                    "id": "90019",
                    "icon": "note.png",
                    "name": "技巧之音",
                    "level": "8",
                    "description": "每个提升0.2%地系伤害",
                }
            ],
        ),
        namespace=what_parse.WIKI_NS_SIGIL,
        pageid=2002,
        title="秘纹详情:鹿鸣",
    )

    wiki_pages = [
        ailei, yiye, *travelers_loving_candle, potential_traveler,
        paomo, luming, *item_pages_all,
    ]
    db_path = tmp_path / name
    what_db.build_from_articles(db_path, [], wiki_pages=wiki_pages)
    return db_path, what_db.open_db(str(db_path), readonly=True)


@pytest.fixture(scope="module")
def library(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("p4")
    db_path, conn = build_library(tmp_path)
    what_rag.clear_runtime_caches()
    yield conn
    conn.close()
    what_rag.clear_runtime_caches()


# ---------------------------------------------------------------- 两条链的取数口


def precise(
    conn: Any,
    name: str,
    fields: Sequence[str],
    *,
    levels: Sequence[int] = (),
    kind: str = "traveler",
    query: str = "",
) -> what_query.QueryResult:
    intent: Dict[str, Any] = {
        "mode": "field",
        "subject": {"name": name, "kind": kind},
        "fields": list(fields),
    }
    if levels:
        intent["levels"] = list(levels)
    if query:
        intent["query"] = query
    return what_query.run_query(conn, intent)


def natural(conn: Any, query: str) -> what_rag.QueryReport:
    return what_rag.query_text(conn, query, search_mode="lexical_only")


# ---------------------------------------------------------------- 1. 缺省档 90/90/10


def test_default_panel_level_is_90_for_traveler(library):
    both = precise(library, "艾蕾", ["stat.attack"])
    assert both.status == "ok"
    assert [(c.value, c.qualifier) for c in both.candidates] == [("999", "level:90")]

    report = natural(library, "艾蕾的攻击")
    assert report.status == "ok"
    assert "Lv.90" in report.content
    assert "999" in report.content


def test_default_panel_level_is_90_for_sigil(library):
    rows = precise(library, "泡沫", ["stat.attack"], kind="sigil")
    assert rows.status == "ok"
    assert [(c.value, c.qualifier) for c in rows.candidates] == [("500", "level:90")]

    report = natural(library, "泡沫的攻击")
    assert report.status == "ok"
    assert "Lv.90" in report.content
    assert "500" in report.content


def test_default_ability_level_is_10(library):
    rows = precise(library, "艾蕾", ["技能"])
    assert rows.status == "ok"
    assert [(c.field_key, c.qualifier) for c in rows.candidates] == [
        ("traveler.ability.normal", "ability:normal;level:10")
    ]

    report = natural(library, "艾蕾的普攻")
    assert report.status == "ok", report.content
    assert "Lv.10" in report.content
    assert "11.9%x2" in report.content


# ---------------------------------------------------------------- 2. 核心潜能


def _potential_candidate(result: what_query.QueryResult, name: str) -> List[what_query.Candidate]:
    return [c for c in result.candidates if name in (c.value or "")]


def test_core_potential_takes_level_10_when_present(library):
    rows = precise(library, "潜能样本", ["潜能"])
    picked = _potential_candidate(rows, "十档核心")
    assert [(c.value, what_query.qualifier_level(c.qualifier)) for c in picked] == [
        ("十档核心 Lv.10 描述", 10)
    ]

    report = natural(library, "潜能样本的潜能")
    assert report.status == "ok"
    assert "十档核心 Lv.10 描述" in report.content


def test_core_potential_falls_back_to_9_and_says_so(library):
    rows = precise(library, "潜能样本", ["潜能"])
    picked = _potential_candidate(rows, "九档核心")
    assert [(c.value, what_query.qualifier_level(c.qualifier)) for c in picked] == [
        ("九档核心 Lv.9 描述", 9)
    ]
    notes = "；".join(n["note"] for n in rows.field_notes)
    assert "图鉴最高到9" in notes

    report = natural(library, "潜能样本的潜能")
    assert "九档核心 Lv.9 描述" in report.content
    assert "图鉴最高到9" in report.content


def test_explicit_potential_level_10_does_not_switch_tier(library):
    rows = precise(library, "潜能样本", ["潜能"], levels=[10], query="潜能样本 10级潜能")
    picked = _potential_candidate(rows, "九档核心")
    assert picked == [], "显式问 10 档时不能拿 9 档顶替"
    reasons = {item["reason"] for item in rows.rejected}
    assert "level_not_in_page" in reasons


# ---------------------------------------------------------------- 3. 固定核心 / 稀有普通


def test_flat_core_potential_has_no_level_label(library):
    rows = precise(library, "潜能样本", ["潜能"])
    fixed_line = [c for c in rows.candidates if c.value == "固定描述，不分级。"]
    assert len(fixed_line) == 1, [(c.value, c.qualifier) for c in rows.candidates]
    # 固定描述的核心潜能不标等级：等级轴留着来源原值，但不拿它当可升级档
    assert fixed_line[0].level_note == ""

    report = natural(library, "潜能样本的潜能")
    assert "固定描述，不分级。" in report.content
    fixed_text = [line for line in report.content.splitlines() if "固定描述，不分级。" in line]
    assert fixed_text, report.content
    assert "Lv." not in fixed_text[0], fixed_text[0]


def test_rare_and_normal_potentials_default_to_6(library):
    rows = precise(library, "潜能样本", ["潜能"])
    for name in ("稀有样本", "普通样本"):
        picked = _potential_candidate(rows, name)
        assert [(c.value, what_query.qualifier_level(c.qualifier)) for c in picked] == [
            (f"{name} Lv.6 描述", 6)
        ]

    report = natural(library, "潜能样本的潜能")
    assert "稀有样本 Lv.6 描述" in report.content
    assert "普通样本 Lv.6 描述" in report.content


# ---------------------------------------------------------------- 4. 秘纹三种效果


def test_sigil_main_effect_defaults_to_level_1(library):
    rows = precise(library, "泡沫", ["主位效果"], kind="sigil")
    assert rows.status == "ok"
    assert [(c.value, what_query.qualifier_level(c.qualifier)) for c in rows.candidates] == [
        ("全队水系伤害提升6%。", 1)
    ]

    report = natural(library, "泡沫的主位效果")
    assert report.status == "ok"
    assert "6%" in report.content
    assert "12%" not in report.content


def test_sigil_main_effect_explicit_level_6(library):
    rows = precise(library, "泡沫", ["主位效果"], kind="sigil", levels=[6], query="泡沫 6级主位效果")
    assert [(c.value, what_query.qualifier_level(c.qualifier)) for c in rows.candidates] == [
        ("全队水系伤害提升12%。", 6)
    ]


def test_sigil_max_tier_only_when_asked(library):
    report = natural(library, "泡沫的主位效果满叠")
    assert report.status == "ok"
    assert "12%" in report.content


def test_sigil_sub_effect_keeps_initial_note_without_level_axis(library):
    rows = precise(library, "泡沫", ["辅位效果"], kind="sigil")
    assert rows.status == "ok"
    assert [c.value for c in rows.candidates] == ["每个提升0.3%水系伤害"]
    assert rows.candidates[0].qualifier == "note:90018"

    report = natural(library, "泡沫的辅位效果")
    assert report.status == "ok"
    assert "每个提升0.3%水系伤害" in report.content


def test_luming_resonance_keeps_full_note_thresholds(library):
    rows = precise(library, "鹿鸣", ["协奏"], kind="sigil")
    assert rows.status == "ok"
    assert [(what_query.qualifier_level(c.qualifier)) for c in rows.candidates] == [1]

    report = natural(library, "鹿鸣的协奏")
    assert report.status == "ok"
    assert "鹿鸣协奏 Lv.1 描述" in report.content
    assert "技巧之音≥Lv.10" in report.content
    assert "地之音≥Lv.10" in report.content


def test_luming_resonance_takes_highest_satisfied_tier(library):
    """报齐音符等级时取满足全部门槛的最高档。"""
    report = natural(library, "鹿鸣的协奏 技巧之音30级 地之音30级")
    assert report.status == "ok", report.content
    assert "鹿鸣协奏 Lv.2 描述" in report.content
    assert "鹿鸣协奏 Lv.1 描述" not in report.content


def test_luming_resonance_reports_inactive_when_gate_not_met(library):
    """都不满足门槛时答未激活，不拿 Lv.1 顶替。"""
    report = natural(library, "鹿鸣的协奏 技巧之音5级 地之音5级")
    assert report.status == "not_found", report.content
    assert "未激活" in report.content
    assert "鹿鸣协奏 Lv." not in report.content


def test_luming_resonance_partial_note_levels_do_not_infer(library):
    """没报齐音符等级时不能推断实际激活：退回效果 Lv.1 并给出该档完整门槛。"""
    report = natural(library, "鹿鸣的协奏 技巧之音30级")
    assert report.status == "ok", report.content
    assert "鹿鸣协奏 Lv.1 描述" in report.content
    assert "地之音" in report.content


# ---------------------------------------------------------------- 5. 混问不同等级轴


def test_mixed_axes_take_their_own_levels(library):
    plan = what_query.plan_levels(
        ["stat.attack", "技能"],
        [90, 10],
        "乙叶90级攻击和10级普攻",
    )
    assert plan.levels_for("stat.attack") == [90]
    assert plan.levels_for("traveler.ability.normal") == [10]

    rows = precise(
        library,
        "乙叶",
        ["stat.attack", "技能"],
        levels=[90, 10],
        query="乙叶90级攻击和10级普攻",
    )
    assert rows.status == "ok"
    by_field = {(c.field_key, c.qualifier, c.value) for c in rows.candidates}
    assert ("stat.attack", "level:90", "888") in by_field
    assert ("traveler.ability.normal", "ability:normal;level:10", "三段：攻击力11.9%x2水系普攻伤害") in by_field
    assert ("stat.attack", "level:10", "10") not in by_field
    assert ("traveler.ability.normal", "ability:normal;level:90", by_field and "") not in by_field


def test_single_number_is_not_applied_to_every_field(library):
    """整句只有一个数字时，它只挂在它自己那个轴上。"""
    plan = what_query.plan_levels(["stat.attack", "技能"], [90], "90级攻击")
    assert plan.levels_for("stat.attack") == [90]

    rows = precise(library, "艾蕾", ["stat.attack", "技能"], levels=[90], query="90级攻击")
    ability_levels = {
        what_query.qualifier_level(c.qualifier)
        for c in rows.candidates
        if c.field_key.startswith("traveler.ability")
    }
    assert ability_levels == {10}, "能力仍是缺省 10，没被面板的 90 顶掉"


# ---------------------------------------------------------------- 6. 跨级两端比较


def test_range_comparison_takes_both_ends(library):
    plan = what_query.plan_levels(["stat.attack"], [1, 90], "艾蕾从1级到90级的攻击")
    assert plan.compare is True
    assert plan.levels_for("stat.attack") == [1, 90]

    rows = precise(
        library, "艾蕾", ["stat.attack"], levels=[1, 90], query="艾蕾从1级到90级的攻击"
    )
    assert rows.status == "ok"
    got = {(c.value, c.qualifier) for c in rows.candidates}
    assert got == {("10", "level:1"), ("999", "level:90")}

    report = natural(library, "艾蕾从1级到90级的攻击")
    assert report.status == "ok"
    assert "Lv.1" in report.content and "Lv.90" in report.content
    assert "10" in report.content and "999" in report.content


def test_missing_explicit_level_never_borrows_neighbour(library):
    rows = precise(library, "艾蕾", ["stat.attack"], levels=[95], query="艾蕾95级攻击")
    assert rows.candidates == []
    assert rows.rejected[0]["reason"] == "level_not_in_page"
    assert "不换邻档" in rows.message


# ---------------------------------------------------------------- 7. 五个礼物问句逐字


def test_gift_prefer_list_matches_plan_verbatim(library):
    expected = (
        "乙叶喜欢轻巧风枪、精致风枪、奢豪风枪、明日新星、初露锋芒、闪耀之巅、"
        "鎏金陶碗、飞花瓷杯、玄灵药壶。"
    )
    report = natural(library, "乙叶喜欢什么礼物？")
    assert report.status == "ok"
    assert expected in report.content

    rows = precise(library, "乙叶", ["礼物"], query="乙叶喜欢什么礼物？")
    assert rows.status == "ok"
    assert rows.message == expected


def test_gift_hate_list_matches_plan_verbatim(library):
    expected = "艾蕾不喜欢明日新星、初露锋芒和闪耀之巅。"
    report = natural(library, "艾蕾不喜欢什么礼物？")
    assert report.status == "ok"
    assert expected in report.content

    rows = precise(library, "艾蕾", ["不喜欢"], query="艾蕾不喜欢什么礼物？")
    assert rows.message == expected


def test_gift_reverse_lookup_matches_plan_verbatim(library):
    expected = (
        "千都世、卡西米拉、卡娜丝、优叶、小禾、密涅瓦、尘沙、尘沙（源初）、格芮、"
        "特丽莎、猫眼、翡冷翠、紫槿和风影都喜欢欢心爱烛。"
    )
    report = natural(library, "欢心爱烛适合送谁？")
    assert report.status == "ok"
    assert expected in report.content


def test_gift_reverse_checks_polarity_and_cites_traveler_facts(library):
    preferred = what_query.answer_gift_question(library, "谁喜欢欢心爱烛？")
    disliked = what_query.answer_gift_question(library, "谁不喜欢欢心爱烛？")
    assert preferred is not None and disliked is not None
    assert "乙叶" not in preferred.items
    assert disliked.items == ["乙叶"]
    assert disliked.candidates[0].source_path == "/gifts/hate/0"
    assert disliked.source_urls == ["https://www.xtlrwiki.cc/index.php?oldid=700"]
    assert all(c.field_key == "gift.prefer" for c in preferred.candidates)


def test_gift_yes_no_matches_plan_verbatim(library):
    report = natural(library, "乙叶喜欢奢豪风枪吗？")
    assert report.status == "ok"
    assert "喜欢。" in report.content


def test_gift_bond_points_report_number_only(library):
    expected = "奢豪风枪能增加 2000 点默契。"
    report = natural(library, "送乙叶奢豪风枪加多少默契？")
    assert report.status == "ok"
    assert expected in report.content

    rows = precise(library, "乙叶", ["礼物", "默契"], query="送乙叶奢豪风枪加多少默契？")
    assert rows.stats["gift_points"] == 2000
    assert expected in rows.message


def test_gift_answers_never_contain_category_words(library):
    """答复里不能出现类别词（类别只进 internal_note）。"""
    for question in (
        "乙叶喜欢什么礼物？",
        "艾蕾不喜欢什么礼物？",
        "欢心爱烛适合送谁？",
        "乙叶喜欢奢豪风枪吗？",
        "送乙叶奢豪风枪加多少默契？",
    ):
        report = natural(library, question)
        assert report.status == "ok", (question, report.content)
        body = report.content.split("出处链接：", 1)[0]
        assert "赠礼" not in body, (question, body)
        assert "类别" not in body, (question, body)


# ---------------------------------------------------------------- 8. 冲突只答 wiki 值


def test_conflict_answers_wiki_value_only_and_stays_traceable(tmp_path):
    """同口径相悖：两条链都只答 xtlrwiki 值，且出处指向 wiki 修订页。"""
    gk = gk_article(
        1001,
        title="艾蕾",
        facts=[gk_fact("stat.attack", "1111", qualifier="level:90")],
    )
    wiki = page(
        traveler_doc(game_id="139", name="艾蕾", attack_level90="999"),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=3001,
        title="旅人详情:艾蕾",
        revid=4242,
    )
    db_path = tmp_path / "conflict.sqlite3"
    what_db.build_from_articles(db_path, [gk], wiki_pages=[wiki])
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        rows = precise(conn, "艾蕾", ["stat.attack"])
        assert [(c.value, c.source) for c in rows.candidates] == [("999", what_db.SOURCE_XTLRWIKI)]
        candidate = rows.candidates[0]
        assert candidate.source_label == "xtlrwiki"
        assert candidate.source_url == "https://www.xtlrwiki.cc/index.php?oldid=4242"
        assert "gamekee.com" not in candidate.citation()

        report = natural(conn, "艾蕾的攻击")
        assert "999" in report.content
        assert "1111" not in report.content
        assert any("xtlrwiki.cc" in url for url in report.urls)
        assert not any("3900000" in url for url in report.urls)

        # 被覆盖的旧值只在诊断表里，可追溯
        conflict = conn.execute(
            "SELECT loser_value_text, loser_source FROM source_conflict"
        ).fetchall()
        assert [(row["loser_value_text"], row["loser_source"]) for row in conflict] == [
            ("1111", what_db.SOURCE_GAMEKEE)
        ]
    finally:
        conn.close()


# ---------------------------------------------------------------- 9. 关闭向量仍能精确回答


def test_exact_values_without_vector_search(library):
    """只给 lexical/structured，不给 dense_candidates：数值仍从事实读到。"""
    report = what_rag.query_text(library, "乙叶的攻击", search_mode="lexical_only")
    assert report.status == "ok"
    assert "888" in report.content

    need = what_rag.needs_semantic_search(library, "乙叶90级攻击")[1]
    assert need is False, "确定性事实不该进向量检索"


# ---------------------------------------------------------------- 10. 既有 GameKee 小样本仍可查


def test_existing_gamekee_archive_cv_and_media_still_query(tmp_path):
    cv_table = gk_article(
        727328,
        title="各角色配音人员表",
        entity_kind="article",
        chunks=[what_parse.Chunk("/cv", "魔王（女）", "魔王（女）日配：飯田ヒカル", "paragraph")],
    )
    youye = gk_article(
        715315,
        title="优叶",
        facts=[
            gk_fact("birthday", "3月5日", extra={"label": "生日"}),
            gk_fact("cv.zh", "瑞比", extra={"label": "中配"}),
            gk_fact("cv.ja", "佐倉綾音", extra={"label": "日配"}),
        ],
        chunks=[what_parse.Chunk("/archive", "档案", "优叶的档案长文", "paragraph")],
    )
    from what_parse import MediaRef  # noqa: WPS433 —— 仅测试用

    youye.media = [
        MediaRef(
            url="https://example.invalid/art.png",
            source_path="/media/0",
            ordinal=0,
            kind=what_parse.KIND_IMAGE,
            group_label="立绘",
            locale=None,
            label="优叶立绘",
            role=what_parse.ROLE_ART,
            role_evidence="立绘分组字段",
            role_status=what_parse.JUDGED,
            node_path="/media/0",
            side=None,
            equivalent_text="优叶立绘",
        )
    ]
    db_path = tmp_path / "gk.sqlite3"
    what_db.build_from_articles(db_path, [cv_table, youye])
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        archive = natural(conn, "优叶的生日")
        assert archive.status == "ok"
        assert "3月5日" in archive.content

        cv = natural(conn, "优叶声优是谁")
        assert cv.status == "ok"
        assert "瑞比" in cv.content and "佐倉綾音" in cv.content

        media = what_query.run_query(
            conn, {"mode": "media", "subject": {"name": "优叶", "kind": "traveler"}}
        )
        assert media.status == "ok"
        assert [c.url for c in media.candidates] == ["https://example.invalid/art.png"]

        rows = precise(conn, "优叶", ["生日"])
        assert rows.message == ""
        assert [c.value for c in rows.candidates] == ["3月5日"]
        assert rows.candidates[0].source_label == "GameKee"
        assert rows.candidates[0].source_url == "https://www.gamekee.com/stellasora/715315.html"
    finally:
        conn.close()


# ---------------------------------------------------------------- 11. v2 旧代只读
#
# v2 是 1.6.0 实际发布出去的代格式（取 `git show HEAD:tools/what_db.py` 的 schema）：
# `fact` 是复合主键、没有 `fact_id`/`source`，`article` 没有 `source`/`external_id`，
# 礼物关联走的是事实表而不是 v3 的 `gift_relation`。库层已把 v2 列进只读白名单，
# 这里证明查询链按版本分支、不引用 v3 才有的列，旧代仍能答 GameKee 档案 / CV / 媒体。

_V2_SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE article(
  content_id       INTEGER PRIMARY KEY,
  title            TEXT NOT NULL,
  title_alt        TEXT,
  title_alt_source TEXT,
  summary          TEXT,
  list_entry_id    INTEGER,
  type             INTEGER,
  category         TEXT,
  tree_path        TEXT,
  list_updated_at   INTEGER,
  detail_updated_at INTEGER,
  word_count       INTEGER,
  image_num        INTEGER,
  availability     TEXT NOT NULL,
  schema           TEXT,
  source_url       TEXT NOT NULL,
  entity_kind      TEXT NOT NULL,
  entity_name      TEXT NOT NULL,
  entity_name_src  TEXT NOT NULL,
  stat_labels_json TEXT,
  notes_json       TEXT,
  blocks_json      TEXT,
  raw_sha256       TEXT NOT NULL,
  raw_gzip         BLOB,
  doc_role         TEXT NOT NULL DEFAULT 'article',
  discovery_source TEXT NOT NULL DEFAULT 'manifest',
  last_checked_at  TEXT,
  server_id        TEXT
);
CREATE TABLE entity(
  entity_id      INTEGER PRIMARY KEY,
  source_key     TEXT NOT NULL UNIQUE,
  kind           TEXT NOT NULL,
  canonical_name TEXT NOT NULL,
  content_id     INTEGER REFERENCES article(content_id),
  entry_id       INTEGER,
  source_path    TEXT NOT NULL
);
CREATE TABLE alias(
  alias_norm TEXT NOT NULL,
  alias_raw  TEXT NOT NULL DEFAULT '',
  entity_id  INTEGER NOT NULL REFERENCES entity(entity_id),
  origin     TEXT NOT NULL,
  scope      TEXT NOT NULL DEFAULT 'global',
  PRIMARY KEY(alias_norm, entity_id, scope)
);
CREATE TABLE fact(
  entity_id   INTEGER NOT NULL REFERENCES entity(entity_id),
  field_key   TEXT NOT NULL,
  qualifier   TEXT NOT NULL DEFAULT '',
  ordinal     INTEGER NOT NULL,
  content_id  INTEGER NOT NULL REFERENCES article(content_id),
  source_path TEXT NOT NULL,
  value_text  TEXT NOT NULL,
  extra_json  TEXT,
  PRIMARY KEY(entity_id, field_key, qualifier, ordinal)
);
CREATE TABLE media_ref(
  content_id    INTEGER NOT NULL REFERENCES article(content_id),
  source_path   TEXT NOT NULL,
  ordinal       INTEGER NOT NULL,
  entity_id     INTEGER REFERENCES entity(entity_id),
  kind          TEXT NOT NULL,
  group_label   TEXT,
  locale        TEXT,
  label         TEXT,
  url           TEXT NOT NULL,
  role          TEXT NOT NULL,
  role_evidence TEXT NOT NULL,
  role_status   TEXT NOT NULL,
  node_path     TEXT,
  side          TEXT,
  equivalent_text TEXT,
  PRIMARY KEY(content_id, source_path, ordinal)
);
CREATE TABLE art_catalog(
  entity_id           INTEGER NOT NULL REFERENCES entity(entity_id),
  content_id          INTEGER NOT NULL REFERENCES article(content_id),
  role                TEXT NOT NULL,
  group_label         TEXT NOT NULL,
  group_order         INTEGER NOT NULL,
  image_count         INTEGER NOT NULL,
  total_unique_images INTEGER NOT NULL,
  PRIMARY KEY(entity_id, content_id, role, group_label)
);
CREATE TABLE chunk(
  chunk_id    INTEGER PRIMARY KEY,
  content_id  INTEGER NOT NULL REFERENCES article(content_id),
  source_path TEXT NOT NULL,
  scope       TEXT NOT NULL,
  heading     TEXT NOT NULL,
  block_kind  TEXT NOT NULL,
  body        TEXT NOT NULL,
  seg         TEXT NOT NULL
);
CREATE TABLE rag_doc(
  doc_id       INTEGER PRIMARY KEY,
  doc_key      TEXT NOT NULL UNIQUE,
  doc_kind     TEXT NOT NULL,
  entity_id    INTEGER,
  content_id   INTEGER,
  entry_id     INTEGER,
  title        TEXT NOT NULL,
  aliases_text TEXT NOT NULL DEFAULT '',
  tree_path    TEXT NOT NULL DEFAULT '',
  summary      TEXT NOT NULL DEFAULT '',
  source_url   TEXT NOT NULL,
  visibility   TEXT NOT NULL DEFAULT 'active'
);
CREATE TABLE rag_chunk(
  chunk_id          INTEGER PRIMARY KEY,
  doc_id            INTEGER NOT NULL REFERENCES rag_doc(doc_id),
  content_id        INTEGER,
  source_paths_json TEXT NOT NULL,
  heading_path      TEXT NOT NULL DEFAULT '',
  body              TEXT NOT NULL,
  seg_tokens        TEXT NOT NULL,
  chunk_hash        TEXT NOT NULL,
  embed_text        TEXT NOT NULL
);
CREATE TABLE link_ref(
  link_id      INTEGER PRIMARY KEY,
  content_id   INTEGER NOT NULL REFERENCES article(content_id),
  source_path  TEXT NOT NULL,
  link_kind    TEXT NOT NULL,
  anchor_text  TEXT NOT NULL,
  url          TEXT NOT NULL,
  raw_url      TEXT,
  target_cid   INTEGER,
  target_entry_id INTEGER,
  table_row    INTEGER,
  table_col    INTEGER,
  heading      TEXT
);
CREATE TABLE term(
  lookup_norm      TEXT NOT NULL,
  lang             TEXT NOT NULL,
  display_term     TEXT NOT NULL,
  meaning_text     TEXT NOT NULL,
  translation_text TEXT,
  content_id       INTEGER NOT NULL REFERENCES article(content_id),
  source_path      TEXT NOT NULL,
  PRIMARY KEY(lookup_norm, lang, content_id, source_path)
);
CREATE TABLE jieba_vocab(
  term TEXT PRIMARY KEY,
  freq INTEGER NOT NULL DEFAULT 3000
);
"""


def build_v2_library(tmp_path: Path) -> Tuple[Path, Any]:
    """按 v2 原样建表并写入优叶的档案 / CV / 媒体：不补任何 v3 列。
    """
    db_path = tmp_path / "kb-v2.sqlite3"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript("PRAGMA user_version = 2;" + _V2_SCHEMA)
        conn.executemany(
            "INSERT INTO article(content_id,title,availability,source_url,entity_kind,"
            "entity_name,entity_name_src,raw_sha256,raw_gzip,doc_role)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    727328, "各角色配音人员表", "ok",
                    "https://www.gamekee.com/stellasora/727328.html", "article",
                    "各角色配音人员表", "title", "0" * 64, b"", "article",
                ),
                (
                    715315, "优叶", "ok",
                    "https://www.gamekee.com/stellasora/715315.html", "traveler",
                    "优叶", "title", "0" * 64, b"", "traveler",
                ),
            ],
        )
        conn.execute(
            "INSERT INTO entity(source_key,kind,canonical_name,content_id,entry_id,source_path)"
            " VALUES(?,?,?,?,?,?)",
            ("traveler:715315", "traveler", "优叶", 715315, 9001, "/"),
        )
        conn.execute(
            "INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES(?,?,?,?,?)",
            ("优叶", "优叶", 1, "title", "global"),
        )
        conn.executemany(
            "INSERT INTO fact(entity_id,field_key,qualifier,ordinal,content_id,source_path,"
            "value_text,extra_json) VALUES(?,?,?,?,?,?,?,?)",
            [
                (1, "birthday", "", 1, 715315, "/attrList/0/content", "3月5日", None),
                (1, "cv.zh", "", 1, 715315, "/cv/zh", "瑞比", None),
                (1, "cv.ja", "", 1, 715315, "/cv/ja", "佐倉綾音", None),
            ],
        )
        conn.execute(
            "INSERT INTO media_ref(content_id,source_path,ordinal,entity_id,kind,group_label,"
            "locale,label,url,role,role_evidence,role_status,node_path,side,equivalent_text)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                715315, "/media/0", 0, 1, what_parse.KIND_IMAGE, "立绘", None, "优叶立绘",
                "https://example.invalid/art.png", what_parse.ROLE_ART, "立绘分组字段",
                what_parse.JUDGED, "/media/0", None, "优叶立绘",
            ),
        )
        conn.execute(
            "INSERT INTO chunk(content_id,source_path,scope,heading,block_kind,body,seg)"
            " VALUES(?,?,?,?,?,?,?)",
            (727328, "/cv", "wiki", "配音", "paragraph", "优叶 中配：瑞比", "优叶 中配 瑞比"),
        )
        conn.commit()
    finally:
        conn.close()
    return db_path, what_db.open_db(str(db_path), readonly=True)


@pytest.fixture(scope="module")
def v2_library(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("p4v2")
    db_path, conn = build_v2_library(tmp_path)
    what_rag.clear_runtime_caches()
    yield conn
    conn.close()
    what_rag.clear_runtime_caches()


def test_v2_generation_has_no_v3_only_columns(v2_library):
    """本用例的前提：这真是一代 v2 库（没有 fact_id/fact.source/article.source）。"""
    assert what_query.schema_version(v2_library) == 2
    fact_columns = {row["name"] for row in v2_library.execute("PRAGMA table_info(fact)")}
    article_columns = {
        row["name"] for row in v2_library.execute("PRAGMA table_info(article)")
    }
    assert "fact_id" not in fact_columns and "source" not in fact_columns
    assert "source" not in article_columns and "external_id" not in article_columns


def test_v2_generation_still_answers_archive_cv_and_media(v2_library):
    """v2 旧代只读：档案 / CV / 媒体照常答，出处仍是原页 URL，不套模板。"""
    archive = natural(v2_library, "优叶的生日")
    assert archive.status == "ok", archive.content
    assert "3月5日" in archive.content

    cv = natural(v2_library, "优叶声优是谁")
    assert cv.status == "ok", cv.content
    assert "瑞比" in cv.content and "佐倉綾音" in cv.content
    assert "https://www.gamekee.com/stellasora/715315.html" in cv.content

    media = what_query.run_query(
        v2_library, {"mode": "media", "subject": {"name": "优叶", "kind": "traveler"}}
    )
    assert media.status == "ok"
    assert [c.url for c in media.candidates] == ["https://example.invalid/art.png"]


def test_v2_generation_fact_rows_report_gamekee_source(v2_library):
    """v2 只有 GameKee 单源：事实投影按版本补上 source，候选前缀与 URL 都不写死 v3 列。"""
    rows = precise(v2_library, "优叶", ["生日"])
    assert rows.status == "ok"
    assert rows.message == ""
    assert [c.value for c in rows.candidates] == ["3月5日"]
    assert rows.candidates[0].source == what_db.SOURCE_GAMEKEE
    assert rows.candidates[0].source_label == "GameKee"
    assert rows.candidates[0].source_url == "https://www.gamekee.com/stellasora/715315.html"
    assert "gamekee.com/stellasora/715315.html" in rows.candidates[0].citation()


# ---------------------------------------------------------------- 12. 材料问句回归
#
# 旅人突破材料 / 能力升级材料整条线已砍掉：不再提取、不入查询库、不回答具体消耗。
# 泛问材料总表仍走旧 GameKee 专题入口；带「升级」字样的能力倍率问句照常答倍率。


def test_natural_generic_material_question_keeps_old_entry(library):
    """泛问材料总表没有具体档位：仍走旧专题入口（GameKee 材料表链接）。"""
    for question in ("养成材料汇总", "升阶材料表", "艾蕾的升阶材料"):
        report = natural(library, question)
        assert report.status == "ok", (question, report.content)
        assert "角色养成材料类型表" in report.content
        assert report.matched_cids == [725257]
        assert not any("xtlrwiki" in url for url in report.urls)


def test_ability_multiplier_question_is_not_a_material_question(library):
    """「普攻升到 10 级倍率是多少」不是材料问句：照常答能力倍率，与精确链同值。"""
    question = "艾蕾普攻升到 10 级倍率是多少？"

    rows = precise(library, "艾蕾", ["普攻"], levels=[10], query=question)
    assert rows.status == "ok", rows.message
    assert [(c.field_key, c.value, c.qualifier) for c in rows.candidates] == [
        (
            "traveler.ability.normal",
            "三段：攻击力11.9%x2水系普攻伤害",
            "ability:normal;level:10",
        )
    ]

    report = natural(library, question)
    assert report.status == "ok", report.content
    assert rows.candidates[0].value in report.content
    assert "Lv.10" in report.content
    # 不是材料答复，也不是旧专题入口的材料总表
    assert "素材" not in report.content
    assert "stages[" not in report.content
    assert "角色养成材料类型表" not in report.content
    assert report.urls == ["https://www.xtlrwiki.cc/index.php?oldid=700"]
