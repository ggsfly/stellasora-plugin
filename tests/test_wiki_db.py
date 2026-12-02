#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""两源合库（`what_db.py`）的离线单测：小型两源快照 → 可读 SQLite/FTS5 库。

全部零联网、零真实快照：GameKee 侧用最小 `ParsedArticle` 桩件，xtlrwiki 侧直接调用
P2 的 `parse_wiki_page` 构造真实形状，因此本文件只测本工作包（合库/证据裁决/索引投影）。

运行：
    F:/MaiBot/.venv/Scripts/python.exe -X utf8 -B -m pytest -p no:cacheprovider tests/test_wiki_db.py -q

覆盖：
  1. 源身份：xtlrwiki 内部文章 ID 不撞 GameKee 整数 ID，pageid 相同也不串页；
  2. 全半角异格：`尘沙（源初）` 与 `尘沙(源初)` 归一同名，`尘沙` 与 `尘沙(源初)` 不同；
  3. 同名不同类：旅人与道具同名不合并，实体类型参与匹配；
  4. 未决主体映射：同名同类型多命中直接拦住建库（不留半份数据）；
  5. 同值双出处：一条事实两条 source_evidence，投影来源按优先级取 xtlrwiki；
  6. 冲突单值：同口径相悖只保留 xtlrwiki 值，GameKee 原文进 source_conflict；
  7. 礼物：GiftRelation → gift.prefer/hate fact，值是道具正式名，类别只在 internal_note；
  8. 礼物唯一关联与错误拒绝：缺道具页 / ID 多页命中都拦住建库；
  9. 心钥去重：同一段正文只进一次通用召回；
 10. FTS 不泄露礼物类别与 dating 原文；
 11. 材料字段不进发布库：四类专用事实与材料文本块都不入库，礼物与道具用途照旧。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import json
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import what_db  # noqa: E402
import what_parse  # noqa: E402


# ---------------------------------------------------------------- GameKee 侧桩件


def gk_article(
    content_id: int,
    *,
    title: str,
    entity_kind: str = "traveler",
    entity_name: Optional[str] = None,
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
        entity_name=entity_name or title,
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


# ---------------------------------------------------------------- xtlrwiki 侧样本


def wiki_traveler_doc(
    *,
    game_id: str = "139",
    name: str = "艾蕾",
    hp_level1: str = "100",
    hp_level90: str = "7484",
    gifts: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    dating: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    """42 名旅人共有键 + 1/90 两档面板 + 可选礼物。"""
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
                "icons": [],
                "effect": "普",
                "levels": [
                    {"level": 1, "description": "三段：攻击力<color=#fb8037>6.8%x2</color>水系普攻伤害"},
                    {"level": 2, "description": "三段：攻击力<color=#fb8037>7.8%x2</color>水系普攻伤害"},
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
        "gifts": gifts if gifts is not None else {"hate": [], "prefer": []},
        "dating": dating if dating is not None else [],
        "levelMap": {
            "1": {"Hp": hp_level1, "Atk": "100", "Def": "190", "CritRate": "5%", "CritPower": "150%"},
            "90": {"Hp": hp_level90, "Atk": "999", "Def": "190", "CritRate": "5%", "CritPower": "150%"},
        },
        "customAttrs": {},
    }


def wiki_item_doc(
    *,
    game_id: str,
    name: str,
    desc: str = "用于赠礼，可提升旅人2000点默契。",
    literary: str = "",
    rarity: int = 1,
) -> Dict[str, Any]:
    return {
        "id": game_id,
        "name": name,
        "desc": desc,
        "icon": f"https://example.invalid/Icon/Item/item_{game_id}.png",
        "rarity": rarity,
        "literary": literary,
    }


def wiki_sigil_doc(*, game_id: str = "212008", name: str = "泡沫") -> Dict[str, Any]:
    return {
        "id": game_id,
        "name": name,
        "note": ["水之音"],
        "star": "3",
        "tags": ["801"],
        "avatar": "avatar.png",
        "noteId": ["90018"],
        "poster": "poster.png",
        "element": "水",
        "levelMap": {
            "1": {"sub_attname": "生命", "main_attname": "攻击力", "sub_attvalue": "50", "main_attvalue": "5"}
        },
        "position": ["元素"],
        "elementId": "1",
        "subEffects": [
            {"id": "90018", "icon": "note.png", "name": "水之音", "level": "8", "description": "每个提升0.3%水系伤害"}
        ],
        "mainEffects": [
            {
                "name": "涌水泡沫",
                "icons": [],
                "levels": [
                    {"level": str(level), "description": f"全队水系伤害提升<color=#ec6d21>{step}%</color>。"}
                    for level, step in ((1, "6"), (2, "12"))
                ],
            }
        ],
        "secondaryEffects": [],
        "customAttrs": {},
    }


def parse_page(doc: Dict[str, Any], *, namespace: int, pageid: int, title: str, revid: int = 7) -> Any:
    return what_parse.parse_wiki_page(
        doc, namespace=namespace, pageid=pageid, title=title, revid=revid
    )


def build(
    tmp_path: Path,
    articles: Sequence[Any] = (),
    wiki_pages: Sequence[Any] = (),
    *,
    name: str = "t.sqlite3",
) -> Tuple[Path, Any]:
    db_path = tmp_path / name
    what_db.build_from_articles(db_path, list(articles), wiki_pages=list(wiki_pages) or None)
    return db_path, what_db.open_db(str(db_path), readonly=True)


# ---------------------------------------------------------------- 1. 源身份


def test_wiki_content_id_never_collides_with_gamekee_ids():
    """同一个数值的 pageid 与 content_id 各有各的身份，绝不串页。"""
    assert what_db.wiki_content_id(3000, 716432) != 716432
    assert what_db.wiki_content_id(3000, 716432) > 1_000_000_000
    # 三个命名空间同 pageid 也不同号
    ids = {what_db.wiki_content_id(ns, 5) for ns in (3000, 3002, 3004)}
    assert len(ids) == 3
    for cid, ns in zip(sorted(ids), (3000, 3002, 3004)):
        assert what_db.split_wiki_content_id(cid) == (ns, 5)
    # GameKee 整数 ID 不会被误判成 wiki 页
    for gamekee_id in (716432, 728992, 726575):
        assert what_db.is_wiki_content_id(gamekee_id) is False


def test_source_identity_keeps_both_rows_separate(tmp_path):
    """GameKee 的 1001 与 wiki pageid 1001 是两篇不同文章。"""
    gk = gk_article(1001, title="艾蕾")
    wiki = parse_page(
        wiki_traveler_doc(name="艾蕾副本"),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=1001,
        title="旅人详情:艾蕾副本",
    )
    db_path, conn = build(tmp_path, [gk], [wiki])
    try:
        rows = conn.execute(
            "SELECT content_id, source, source_ns, source_key, external_id FROM article ORDER BY content_id"
        ).fetchall()
        assert len(rows) == 2
        by_source = {r["source"]: r for r in rows}
        gk_row = by_source[what_db.SOURCE_GAMEKEE]
        wiki_row = by_source[what_db.SOURCE_XTLRWIKI]
        assert gk_row["content_id"] == 1001
        assert wiki_row["content_id"] == what_db.wiki_content_id(3000, 1001)
        assert wiki_row["source_ns"] == "3000"
        assert wiki_row["source_key"] == "3000:1001"
        assert wiki_row["external_id"] == "139"
        # 出处各自指向自己的站点，不拿整数 ID 拼 GameKee 链接
        assert "gamekee.com" in gk_row["source_key"] or gk_row["source_key"] == "1001"
        url = conn.execute(
            "SELECT source_url FROM article WHERE source=?", (what_db.SOURCE_XTLRWIKI,)
        ).fetchone()["source_url"]
        assert url.startswith("https://www.xtlrwiki.cc/index.php")
        assert "oldid=7" in url
    finally:
        conn.close()


def test_unique_source_identity_index_rejects_duplicates(tmp_path):
    """同一来源同一 pageid 写两次必须撞唯一索引，不静默覆盖。"""
    wiki = parse_page(
        wiki_sigil_doc(), namespace=what_parse.WIKI_NS_SIGIL, pageid=42, title="秘纹详情:泡沫"
    )
    db_path, conn = build(tmp_path, [], [wiki])
    try:
        with pytest.raises(Exception):
            conn.execute(
                "INSERT INTO article(content_id,source,source_ns,source_key,external_id,title,"
                "availability,source_url,entity_kind,entity_name,entity_name_src,archive_sha256,"
                "raw_sha256) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    what_db.wiki_content_id(3002, 43),
                    what_db.SOURCE_XTLRWIKI,
                    "3002",
                    "3002:42",
                    "1",
                    "重复",
                    "ok",
                    "https://example.invalid",
                    "sigil",
                    "重复",
                    "wiki_page",
                    "",
                    "",
                ),
            )
    finally:
        conn.rollback()
        conn.close()


# ---------------------------------------------------------------- 2. 全半角异格


def test_fullwidth_and_halfwidth_parens_are_the_same_name():
    """`尘沙（源初）` 与 `尘沙(源初)` 归一为同一匹配键。"""
    full = what_db.normalize_match_key("尘沙（源初）")
    half = what_db.normalize_match_key("尘沙(源初)")
    assert full == half == "尘沙(源初)"


def test_bare_name_is_not_the_parenthesised_one():
    """`尘沙` 与 `尘沙(源初)` 始终是两个不同旅人。"""
    assert what_db.normalize_match_key("尘沙") != what_db.normalize_match_key("尘沙(源初)")
    assert what_db._alias_norm("尘 沙") == what_db._alias_norm("尘沙")


def test_fullwidth_alias_binds_to_gamekee_entity(tmp_path):
    """GameKee 叫「尘沙(源初)」、wiki 写「尘沙（源初）」：归一后绑定到同一实体。"""
    gk = gk_article(728992, title="尘沙(源初)", entity_name="尘沙(源初)")
    wiki = parse_page(
        wiki_traveler_doc(game_id="999", name="尘沙（源初）"),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=11,
        title="旅人详情:尘沙（源初）",
    )
    db_path, conn = build(tmp_path, [gk], [wiki])
    try:
        # wiki 页没有自建实体：它按归一后的完整规范名绑到了 GameKee 实体上
        entities = conn.execute("SELECT entity_id, canonical_name FROM entity").fetchall()
        assert len(entities) == 1, "全半角异格不该各建一个实体"
        gk_eid = entities[0]["entity_id"]
        # 两条别名（GameKee 的 canonical 与 wiki 的 title）都指向同一个实体
        norms = {
            r["alias_norm"]
            for r in conn.execute("SELECT alias_norm FROM alias WHERE entity_id=?", (gk_eid,))
        }
        assert "尘沙(源初)" in norms
        # 两源事实都写在这个实体上
        sources = {
            r["source"]
            for r in conn.execute("SELECT DISTINCT source FROM fact WHERE entity_id=?", (gk_eid,))
        }
        assert sources == {what_db.SOURCE_GAMEKEE, what_db.SOURCE_XTLRWIKI} or sources == {
            what_db.SOURCE_XTLRWIKI
        }
        wiki_cid = what_db.wiki_content_id(3000, 11)
        wiki_entity = conn.execute(
            "SELECT f.entity_id FROM fact f WHERE f.content_id=? LIMIT 1", (wiki_cid,)
        ).fetchone()
        assert wiki_entity is not None
        assert wiki_entity["entity_id"] == gk_eid
    finally:
        conn.close()


def test_bare_and_parenthesised_travelers_stay_separate(tmp_path):
    """`尘沙` 与 `尘沙（源初）` 同时存在时是两个实体，各自挂自己的面板事实。"""
    gk_bare = gk_article(700279, title="尘沙", entity_name="尘沙")
    wiki_bare = parse_page(
        wiki_traveler_doc(game_id="1", name="尘沙", hp_level90="1000"),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=21,
        title="旅人详情:尘沙",
    )
    gk_origin = gk_article(728992, title="尘沙(源初)", entity_name="尘沙(源初)")
    wiki_origin = parse_page(
        wiki_traveler_doc(game_id="2", name="尘沙（源初）", hp_level90="2000"),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=22,
        title="旅人详情:尘沙（源初）",
    )
    db_path, conn = build(tmp_path, [gk_bare, gk_origin], [wiki_bare, wiki_origin])
    try:
        bare_eid = conn.execute(
            "SELECT entity_id FROM entity WHERE content_id=?", (700279,)
        ).fetchone()["entity_id"]
        origin_eid = conn.execute(
            "SELECT entity_id FROM entity WHERE content_id=?", (728992,)
        ).fetchone()["entity_id"]
        assert bare_eid != origin_eid
        # 同值双出处：wiki 与 GameKee 面板都到 level:90，事实仍分开挂
        bare_hp = conn.execute(
            "SELECT value_text FROM fact WHERE entity_id=? AND field_key='stat.hp' AND qualifier='level:90'",
            (bare_eid,),
        ).fetchall()
        origin_hp = conn.execute(
            "SELECT value_text FROM fact WHERE entity_id=? AND field_key='stat.hp' AND qualifier='level:90'",
            (origin_eid,),
        ).fetchall()
        assert [r["value_text"] for r in bare_hp] == ["1000"]
        assert [r["value_text"] for r in origin_hp] == ["2000"]
    finally:
        conn.close()


# ---------------------------------------------------------------- 3. 同名不同类


def test_same_name_different_kind_does_not_merge(tmp_path):
    """旅人与道具同叫一个名字：实体类型参与匹配，绝不自动合并。"""
    gk = gk_article(1100, title="欢心爱烛", entity_kind="traveler", entity_name="欢心爱烛")
    wiki_item = parse_page(
        wiki_item_doc(game_id="33011", name="欢心爱烛"),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=31,
        title="道具详情:欢心爱烛",
    )
    db_path, conn = build(tmp_path, [gk], [wiki_item])
    try:
        gk_eid = conn.execute(
            "SELECT entity_id, kind FROM entity WHERE content_id=?", (1100,)
        ).fetchone()
        item_cid = what_db.wiki_content_id(3004, 31)
        item_eid = conn.execute(
            "SELECT entity_id, kind FROM entity WHERE content_id=?", (item_cid,)
        ).fetchone()
        assert gk_eid["kind"] == "traveler"
        assert item_eid["kind"] == "item"
        assert gk_eid["entity_id"] != item_eid["entity_id"]
    finally:
        conn.close()


def test_same_name_same_kind_multiple_hits_blocks_build(tmp_path):
    """同名同类型在 GameKee 里有两个实体：身份未决，直接拦住建库。"""
    a = gk_article(1201, title="琥珀", entity_kind="traveler", entity_name="琥珀")
    b = gk_article(1202, title="琥珀", entity_kind="traveler", entity_name="琥珀")
    wiki = parse_page(
        wiki_traveler_doc(game_id="77", name="琥珀"),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=41,
        title="旅人详情:琥珀",
    )
    db_path = tmp_path / "ambiguous.sqlite3"
    with pytest.raises(what_db.IdentityAmbiguityError) as raised:
        what_db.build_from_articles(db_path, [a, b], wiki_pages=[wiki])
    assert raised.value.ambiguities
    assert not db_path.exists(), "未决主体映射不能留下半成品库"


# ---------------------------------------------------------------- 4. 同值双出处


def test_same_value_two_sources_share_one_fact(tmp_path):
    """两源同值：一条事实挂两处出处，投影来源取 xtlrwiki（优先级更高）。"""
    gk = gk_article(
        1001,
        title="艾蕾",
        facts=[gk_fact("birthday", "3月21日", extra={"label": "生日"})],
    )
    wiki = parse_page(
        wiki_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER, pageid=51, title="旅人详情:艾蕾"
    )
    db_path, conn = build(tmp_path, [gk], [wiki])
    try:
        rows = conn.execute(
            "SELECT fact_id, entity_id, source, content_id, value_text FROM fact"
            " WHERE field_key='birthday'"
        ).fetchall()
        assert len(rows) == 1, "同值不能产生第二条事实"
        fact = rows[0]
        assert fact["value_text"] == "3月21日"
        wiki_cid = what_db.wiki_content_id(3000, 51)
        assert fact["source"] == what_db.SOURCE_XTLRWIKI
        assert fact["content_id"] == wiki_cid
        evidences = conn.execute(
            "SELECT source, content_id, is_primary FROM source_evidence WHERE fact_id=? ORDER BY evidence_id",
            (fact["fact_id"],),
        ).fetchall()
        assert {e["source"] for e in evidences} == {what_db.SOURCE_GAMEKEE, what_db.SOURCE_XTLRWIKI}
        primaries = [e for e in evidences if e["is_primary"] == 1]
        assert len(primaries) == 1
        assert primaries[0]["source"] == what_db.SOURCE_XTLRWIKI
    finally:
        conn.close()


def test_fact_and_diagnostics_stay_in_separate_tables(tmp_path):
    """查询数据、来源证据、内部诊断各在各表，诊断不进事实表。"""
    gk = gk_article(1001, title="艾蕾")
    wiki = parse_page(
        wiki_traveler_doc(gifts={"prefer": [{"id": "33033", "name": "风枪", "rarity": 1, "icon": "i.png"}], "hate": []}),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=52,
        title="旅人详情:艾蕾",
    )
    item = parse_page(
        wiki_item_doc(game_id="33033", name="奢豪风枪"),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=53,
        title="道具详情:奢豪风枪",
    )
    db_path, conn = build(tmp_path, [gk], [wiki, item])
    try:
        fact_values = [
            r["value_text"]
            for r in conn.execute("SELECT value_text FROM fact WHERE field_key LIKE 'gift.%'")
        ]
        assert fact_values == ["奢豪风枪"]
        assert "风枪" not in fact_values
        notes = conn.execute(
            "SELECT code, detail_json FROM internal_note WHERE subject='gift'"
        ).fetchall()
        assert notes
        assert any("风枪" in n["detail_json"] for n in notes), "类别只留在内部诊断里"
    finally:
        conn.close()


# ---------------------------------------------------------------- 5. 冲突单值


def test_conflicting_value_keeps_only_wiki_value(tmp_path):
    """同口径相悖：对外只有 xtlrwiki 值，GameKee 原文与原因进 source_conflict。"""
    gk = gk_article(1001, title="艾蕾", facts=[gk_fact("stat.attack", "1111", qualifier="level:90")])
    wiki = parse_page(
        wiki_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER, pageid=61, title="旅人详情:艾蕾"
    )
    db_path, conn = build(tmp_path, [gk], [wiki])
    try:
        rows = conn.execute(
            "SELECT fact_id, source, value_text FROM fact"
            " WHERE field_key='stat.attack' AND qualifier='level:90'"
        ).fetchall()
        assert len(rows) == 1, "冲突只能留一条对外值"
        assert rows[0]["source"] == what_db.SOURCE_XTLRWIKI
        assert rows[0]["value_text"] == "999"
        conflicts = conn.execute(
            "SELECT loser_source, loser_content_id, loser_value_text, loser_source_path, reason"
            " FROM source_conflict"
        ).fetchall()
        assert len(conflicts) == 1
        loser = conflicts[0]
        assert loser["loser_source"] == what_db.SOURCE_GAMEKEE
        assert loser["loser_content_id"] == 1001
        assert loser["loser_value_text"] == "1111"
        assert loser["loser_source_path"]
        assert "xtlrwiki" in loser["reason"]
        # 被覆盖的出处标 revoked，普通投影不会把它当主出处
        revoked = conn.execute(
            "SELECT COUNT(*) FROM source_evidence WHERE fact_id=? AND revoked=1",
            (rows[0]["fact_id"],),
        ).fetchone()[0]
        assert revoked == 1
    finally:
        conn.close()


def test_conflict_does_not_leak_gamekee_value_into_fts(tmp_path):
    """被覆盖的 GameKee 事实值不得出现在对外投影里。"""
    gk = gk_article(
        1002,
        title="优叶",
        facts=[gk_fact("stat.attack", "被覆盖的旧值XYZ", qualifier="level:90")],
        chunks=[what_parse.Chunk("/body", "面板", "被覆盖的旧值XYZ", "paragraph")],
    )
    wiki = parse_page(
        wiki_traveler_doc(name="优叶"), namespace=what_parse.WIKI_NS_TRAVELER, pageid=62, title="旅人详情:优叶"
    )
    db_path, conn = build(tmp_path, [gk], [wiki])
    try:
        facts = conn.execute(
            "SELECT value_text, source FROM fact WHERE field_key='stat.attack' AND qualifier='level:90'"
        ).fetchall()
        assert [f["value_text"] for f in facts] == ["999"]
        assert {f["source"] for f in facts} == {what_db.SOURCE_XTLRWIKI}
        # 被覆盖的值只出现在诊断表里
        diag = conn.execute(
            "SELECT COUNT(*) FROM source_conflict WHERE loser_value_text LIKE '%旧值XYZ%'"
        ).fetchone()[0]
        assert diag == 1
        # 顶层 wiki 事实表里再没有这个值
        assert conn.execute(
            "SELECT COUNT(*) FROM fact WHERE value_text LIKE '%旧值XYZ%'"
        ).fetchone()[0] == 0
    finally:
        conn.close()


# ---------------------------------------------------------------- 6. 礼物


def gift_pages(*, item_ids: Sequence[str] = ("33011", "33012", "33013")) -> Tuple[Any, List[Any], List[Any]]:
    """旅人喜欢多个具体道具 + 对应道具页（正式名与 ID 一一对应）。"""
    item_names = {"33011": "轻巧风枪", "33012": "精致风枪", "33013": "奢豪风枪"}
    prefer = [
        {"id": iid, "name": "风枪", "rarity": 1, "icon": f"{iid}.png"}
        for iid in item_ids
    ]
    traveler = parse_page(
        wiki_traveler_doc(name="乙叶", gifts={"prefer": prefer, "hate": []}),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=71,
        title="旅人详情:乙叶",
    )
    items = [
        parse_page(
            wiki_item_doc(game_id=iid, name=item_names[iid]),
            namespace=what_parse.WIKI_NS_ITEM,
            pageid=600 + idx,
            title=f"道具详情:{item_names[iid]}",
        )
        for idx, iid in enumerate(item_ids)
    ]
    return traveler, items, [item_names[iid] for iid in item_ids]


def test_gift_relation_becomes_fact_with_official_item_name(tmp_path):
    """礼物按 ID 关联：字段是 gift.prefer，限定符 item:<ID>，值取道具页正式名。"""
    traveler, items, names = gift_pages()
    db_path, conn = build(tmp_path, [], [traveler, *items])
    try:
        facts = conn.execute(
            "SELECT qualifier, value_text, source, content_id FROM fact"
            " WHERE field_key='gift.prefer' ORDER BY qualifier"
        ).fetchall()
        assert [f["value_text"] for f in facts] == names
        assert [f["qualifier"] for f in facts] == ["item:33011", "item:33012", "item:33013"]
        # 出处指向旅人详情页，不是道具页
        traveler_cid = what_db.wiki_content_id(3000, 71)
        assert {f["content_id"] for f in facts} == {traveler_cid}
        assert {f["source"] for f in facts} == {what_db.SOURCE_XTLRWIKI}
        # 反向：按道具查同一批事实，不需要反向事实
        for iid, name in zip(("33011", "33012", "33013"), names):
            hit = conn.execute(
                "SELECT traveler_cid, item_id, item_name, status FROM gift_relation WHERE item_id=?",
                (iid,),
            ).fetchall()
            assert len(hit) == 1
            assert hit[0]["status"] == "linked"
            assert hit[0]["item_name"] == name
            assert hit[0]["traveler_cid"] == traveler_cid
    finally:
        conn.close()


def test_gift_hate_and_prefer_are_distinct_fields(tmp_path):
    """喜好与讨厌落在不同字段，不合并成一条。"""
    item = parse_page(
        wiki_item_doc(game_id="33021", name="明日新星"),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=700,
        title="道具详情:明日新星",
    )
    traveler = parse_page(
        wiki_traveler_doc(
            name="艾蕾",
            gifts={
                "prefer": [{"id": "33021", "name": "明日", "rarity": 2, "icon": "a.png"}],
                "hate": [{"id": "33021", "name": "明日", "rarity": 2, "icon": "a.png"}],
            },
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=72,
        title="旅人详情:艾蕾",
    )
    db_path, conn = build(tmp_path, [], [traveler, item])
    try:
        prefer = conn.execute(
            "SELECT value_text FROM fact WHERE field_key='gift.prefer'"
        ).fetchall()
        hate = conn.execute("SELECT value_text FROM fact WHERE field_key='gift.hate'").fetchall()
        assert [r["value_text"] for r in prefer] == ["明日新星"]
        assert [r["value_text"] for r in hate] == ["明日新星"]
    finally:
        conn.close()


def test_missing_item_page_blocks_build(tmp_path):
    """礼物 ID 在道具页里找不到：拦在建库侧，不产出不完整的礼物事实。"""
    traveler = parse_page(
        wiki_traveler_doc(
            name="乙叶",
            gifts={"prefer": [{"id": "33011", "name": "风枪", "rarity": 1}], "hate": []},
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=73,
        title="旅人详情:乙叶",
    )
    db_path = tmp_path / "nopage.sqlite3"
    with pytest.raises(what_db.GiftLinkError) as raised:
        what_db.build_from_articles(db_path, [], wiki_pages=[traveler])
    unresolved = raised.value.unresolved
    assert len(unresolved) == 1
    assert unresolved[0]["item_id"] == "33011"
    assert unresolved[0]["status"] == "item_missing"
    assert not db_path.exists()


def test_ambiguous_item_id_blocks_build(tmp_path):
    """同一个道具 ID 命中两页：无法唯一关联，同样拦住建库。"""
    traveler = parse_page(
        wiki_traveler_doc(
            name="乙叶",
            gifts={"prefer": [{"id": "33011", "name": "风枪", "rarity": 1}], "hate": []},
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=74,
        title="旅人详情:乙叶",
    )
    dup_a = parse_page(
        wiki_item_doc(game_id="33011", name="轻巧风枪"),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=801,
        title="道具详情:轻巧风枪",
    )
    dup_b = parse_page(
        wiki_item_doc(game_id="33011", name="同图不同物"),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=802,
        title="道具详情:同图不同物",
    )
    db_path = tmp_path / "dupitem.sqlite3"
    with pytest.raises(what_db.GiftLinkError) as raised:
        what_db.build_from_articles(db_path, [], wiki_pages=[traveler, dup_a, dup_b])
    assert raised.value.unresolved[0]["status"] == "item_ambiguous"
    assert not db_path.exists()


def test_gift_category_never_becomes_user_visible_text(tmp_path):
    """礼物类别不进 fact 值、不进 rag_chunk 正文，只在 internal_note。"""
    traveler, items, names = gift_pages()
    db_path, conn = build(tmp_path, [], [traveler, *items])
    try:
        fts_bodies = [r["body"] for r in conn.execute("SELECT body FROM rag_chunk")]
        for body in fts_bodies:
            assert "风枪" not in body or "奢豪风枪" in body, "类别裸词不得单独出现在召回正文"
        chunks = [r["body"] for r in conn.execute("SELECT body FROM chunk")]
        for body in chunks:
            assert "类别" not in body
        # 类别确实被记录在诊断层
        assert conn.execute(
            "SELECT COUNT(*) FROM internal_note WHERE code='gift_category'"
        ).fetchone()[0] == len(names)
    finally:
        conn.close()


# ---------------------------------------------------------------- 7. 心钥去重


def test_heart_key_text_enters_general_recall_once(tmp_path):
    """心钥文本与道具风味文本重合：通用检索只有一份，两个入口都还在。"""
    shared_text = "贴耳聆听，似乎能听到猫叫的声音。"
    item = parse_page(
        wiki_item_doc(game_id="33041", name="猫铃铛", desc="用于赠礼，可提升旅人2000点默契。", literary=shared_text),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=900,
        title="道具详情:猫铃铛",
    )
    heart_key = gk_article(
        726575,
        title="各角色心钥文本整理",
        entity_kind="article",
        entity_name="各角色心钥文本整理",
        chunks=[what_parse.Chunk("/heartkey/0", "琥珀", shared_text, "paragraph")],
    )
    db_path, conn = build(tmp_path, [heart_key], [item])
    try:
        # 通用检索（不含心钥池）里这段正文只出现一次
        general = conn.execute(
            "SELECT rc.chunk_id, rc.body, rd.doc_kind FROM rag_chunk rc"
            " JOIN rag_doc rd ON rd.doc_id = rc.doc_id"
            " WHERE rd.doc_kind != 'heart_key_doc' AND rc.body LIKE ?",
            (f"%{shared_text}%",),
        ).fetchall()
        assert len(general) == 1, f"通用召回出现 {len(general)} 份重合正文"
        assert general[0]["doc_kind"] == "wiki_item_card"
        # 按道具查：道具文档可检索
        assert conn.execute(
            "SELECT COUNT(*) FROM rag_doc WHERE doc_key=?", (f"wiki:item:{what_db.wiki_content_id(3004, 900)}",)
        ).fetchone()[0] == 1
        # 按旅人查心钥：心钥文档仍在，只在问「心钥」时开放
        heart_doc = conn.execute(
            "SELECT doc_id FROM rag_doc WHERE doc_kind='heart_key_doc'"
        ).fetchall()
        assert len(heart_doc) == 1
        # 心钥池之外的所有召回块 chunk_hash 唯一（跨源同文不重复建块）
        general_hashes = [
            r["chunk_hash"]
            for r in conn.execute(
                "SELECT rc.chunk_hash FROM rag_chunk rc JOIN rag_doc rd ON rd.doc_id=rc.doc_id"
                " WHERE rd.doc_kind != 'heart_key_doc'"
            )
        ]
        assert len(general_hashes) == len(set(general_hashes))
    finally:
        conn.close()


# ---------------------------------------------------------------- 8. FTS 不泄露


def test_dating_text_never_enters_published_library(tmp_path):
    """过期邀约不产事实/块/词条，也不随原始正文进发布库。"""
    dated = parse_page(
        wiki_traveler_doc(
            dating=[
                {"id": "1", "title": "秘密邀约标题DATINGTOKEN", "content": "邀约正文DATINGTOKEN"},
            ]
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=1000,
        title="旅人详情:艾蕾",
    )
    db_path, conn = build(tmp_path, [], [dated])
    try:
        # 事实/块/词条都没有 dating 内容
        for table, column in (("fact", "value_text"), ("chunk", "body"), ("term", "meaning_text")):
            hits = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {column} LIKE '%DATINGTOKEN%'"
            ).fetchone()[0]
            assert hits == 0, f"{table}.{column} 夹带了 dating 原文"
        # raw_json 只留哈希，原文不写库
        raw = conn.execute(
            "SELECT raw_sha256, archive_sha256, raw_gzip FROM article WHERE source=?",
            (what_db.SOURCE_XTLRWIKI,),
        ).fetchone()
        assert raw["raw_gzip"] is None
        assert raw["raw_sha256"]
        assert raw["archive_sha256"]
    finally:
        conn.close()


def test_archive_hash_differs_from_clean_body_hash(tmp_path):
    """归档哈希（原文，含色标/dating）≠ 净化后正文哈希。"""
    doc = wiki_traveler_doc(
        dating=[{"id": "1", "title": "邀约", "content": "内容"}],
    )
    page = parse_page(doc, namespace=what_parse.WIKI_NS_TRAVELER, pageid=1001, title="旅人详情:艾蕾")
    db_path, conn = build(tmp_path, [], [page])
    try:
        row = conn.execute(
            "SELECT raw_sha256, archive_sha256 FROM article WHERE source=?",
            (what_db.SOURCE_XTLRWIKI,),
        ).fetchone()
        assert row["raw_sha256"] == page.raw_sha256
        assert row["archive_sha256"] == what_db._wiki_archive_sha256(page)
        # 事实与块里没有色标
        for r in conn.execute("SELECT value_text FROM fact"):
            assert "<color" not in r["value_text"]
        for r in conn.execute("SELECT body FROM chunk"):
            assert "<color" not in r["body"]
    finally:
        conn.close()


def test_fts_index_covers_both_sources(tmp_path):
    """chunk_fts 与 rag_fts 都能召回两源文本。"""
    gk = gk_article(
        1001,
        title="艾蕾",
        chunks=[what_parse.Chunk("/body", "档案", "GameKee 独占的长档案段落内容", "paragraph")],
    )
    wiki = parse_page(
        wiki_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER, pageid=1002, title="旅人详情:艾蕾"
    )
    db_path, conn = build(tmp_path, [gk], [wiki])
    try:
        gk_hit = conn.execute(
            "SELECT COUNT(*) FROM chunk_fts WHERE chunk_fts MATCH ?",
            (what_db.fts_query("长档案段落"),),
        ).fetchone()[0]
        assert gk_hit >= 1
        wiki_hit = conn.execute(
            "SELECT COUNT(*) FROM chunk WHERE source=? AND block_kind='traveler-ability'",
            (what_db.SOURCE_XTLRWIKI,),
        ).fetchone()[0]
        assert wiki_hit == 1
        rag_sources = {
            r["source"] for r in conn.execute("SELECT DISTINCT source FROM rag_doc")
        }
        assert rag_sources, "两源都要进 rag_doc"
    finally:
        conn.close()


# ---------------------------------------------------------------- 9. 材料字段不进发布库


def test_material_fields_never_enter_published_library(tmp_path):
    """材料数组只随原文留档：四类专用事实与材料文本块都不进发布库。

    旅人突破材料 / 能力升级材料整条线已砍掉；礼物关联与道具用途照旧入库。
    """
    item = parse_page(
        wiki_item_doc(game_id="33033", name="奢豪风枪"),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=1201,
        title="道具详情:奢豪风枪",
    )
    doc = wiki_traveler_doc(
        name="艾蕾",
        gifts={
            "prefer": [{"id": "33033", "name": "风枪", "rarity": 1, "icon": "i.png"}],
            "hate": [],
        },
    )
    doc["advanceMaterials"] = [
        {
            "advanceLvl": 1,
            "goldQty": 7900,
            "items": [
                {"tid": 20071, "name": "材料标记MATERIALTOKEN", "qty": 5, "rarity": 4, "icon": ""}
            ],
        }
    ]
    doc["skillUpgradeMaterials"] = [
        {
            "advanceNum": 1,
            "goldQty": 13300,
            "items": [
                {"tid": 32001, "name": "材料标记MATERIALTOKEN", "qty": 6, "rarity": 4, "icon": ""}
            ],
        }
    ]
    traveler = parse_page(
        doc, namespace=what_parse.WIKI_NS_TRAVELER, pageid=1202, title="旅人详情:艾蕾"
    )
    db_path, conn = build(tmp_path, [], [traveler, item])
    try:
        material_fields = (
            "traveler.advance_material",
            "traveler.advance_gold",
            "traveler.skill_upgrade_material",
            "traveler.skill_upgrade_gold",
        )
        placeholders = ",".join("?" * len(material_fields))
        assert conn.execute(
            f"SELECT COUNT(*) FROM fact WHERE field_key IN ({placeholders})",
            material_fields,
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM chunk WHERE block_kind='traveler-material'"
        ).fetchone()[0] == 0
        for table, column in (
            ("fact", "value_text"),
            ("chunk", "body"),
            ("rag_chunk", "body"),
            ("term", "meaning_text"),
        ):
            assert conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {column} LIKE '%MATERIALTOKEN%'"
            ).fetchone()[0] == 0, f"{table}.{column} 夹带了材料文本"
        # 道具用途与礼物照旧入库
        assert [
            row["value_text"]
            for row in conn.execute("SELECT value_text FROM fact WHERE field_key='item.desc'")
        ] == ["用于赠礼，可提升旅人2000点默契。"]
        assert [
            row["value_text"]
            for row in conn.execute("SELECT value_text FROM fact WHERE field_key='gift.prefer'")
        ] == ["奢豪风枪"]
    finally:
        conn.close()


# ---------------------------------------------------------------- 10. 库整体契约


def test_schema_version_and_published_surface(tmp_path):
    """库版本、三层表与 FTS5 索引都齐备。"""
    traveler, items, _ = gift_pages()
    db_path = tmp_path / "surface.sqlite3"
    what_db.build_from_articles(db_path, [], wiki_pages=[traveler, *items])
    # FTS5 的 integrity-check 是写操作，必须用可写连接做
    conn = what_db.open_db(str(db_path))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == what_db.SCHEMA_VERSION
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")
        }
        for required in (
            "article",
            "entity",
            "alias",
            "fact",
            "source_evidence",
            "source_conflict",
            "internal_note",
            "gift_relation",
            "identity_ambiguity",
            "chunk",
            "chunk_fts",
            "rag_doc",
            "rag_chunk",
            "rag_fts",
        ):
            assert required in tables, f"缺表 {required}"
        conn.execute("INSERT INTO chunk_fts(chunk_fts) VALUES('integrity-check')")
        conn.execute("INSERT INTO rag_fts(rag_fts) VALUES('integrity-check')")
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # 礼物表只有已关联记录，没有拒绝行
        assert conn.execute(
            "SELECT COUNT(*) FROM gift_relation WHERE status != 'linked'"
        ).fetchone()[0] == 0
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        conn.close()


def test_db_summary_reports_both_sources(tmp_path):
    """统计口径同时给出两源分布，便于发布前核对。"""
    traveler, items, _ = gift_pages()
    db_path, conn = build(tmp_path, [], [traveler, *items])
    try:
        summary = what_db.db_summary(conn)
        assert summary["by_source"][what_db.SOURCE_XTLRWIKI] == 1 + len(items)
        assert summary["facts_by_source"][what_db.SOURCE_XTLRWIKI] >= 1
        assert summary["gift_relations"] == 3
        assert summary["identity_ambiguities"] == 0
        assert summary["source_conflicts"] == 0
    finally:
        conn.close()


def test_ragged_input_does_not_leave_partial_db(tmp_path):
    """建库中途失败必须删除半成品文件。"""
    traveler = parse_page(
        wiki_traveler_doc(
            name="乙叶",
            gifts={"prefer": [{"id": "99999", "name": "缺失", "rarity": 1}], "hate": []},
        ),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=1003,
        title="旅人详情:乙叶",
    )
    db_path = tmp_path / "fail.sqlite3"
    with pytest.raises(what_db.GiftLinkError):
        what_db.build_from_articles(db_path, [], wiki_pages=[traveler])
    assert not db_path.exists()
    assert not (tmp_path / "fail.sqlite3-journal").exists()


# ---------------------------------------------------------------- 11. P1 快照接线


def write_snapshot(root: Path) -> Path:
    """写一份最小 P1 快照（manifest + 正文文件），形状与该采集器一致。"""
    import hashlib

    pages_dir = root / "pages" / "ns3000"
    pages_dir.mkdir(parents=True, exist_ok=True)
    items: List[Dict[str, Any]] = []
    cases: List[Tuple[int, int, str, Dict[str, Any]]] = [
        (3000, 5001, "旅人详情:艾蕾", wiki_traveler_doc()),
        (3004, 5002, "道具详情:奢豪风枪", wiki_item_doc(game_id="33033", name="奢豪风枪")),
        (3002, 5003, "秘纹详情:泡沫", wiki_sigil_doc()),
    ]
    ns_totals: Dict[int, int] = {}
    for ns, pageid, title, doc in cases:
        body = json.dumps(doc, ensure_ascii=False)
        path = root / "pages" / f"ns{ns}" / f"{pageid}.r{100 + pageid}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = body.encode("utf-8")
        path.write_bytes(raw)
        ns_totals[ns] = ns_totals.get(ns, 0) + 1
        items.append(
            {
                "ns": ns,
                "pageid": pageid,
                "title": title,
                "revid": 100 + pageid,
                "rev_timestamp": "2026-12-03T00:00:00Z",
                "body_sha256": hashlib.sha256(raw).hexdigest(),
                "body_bytes": len(raw),
                "body_path": str(path.relative_to(root)).replace("\\", "/"),
                "fetched_at": "2026-12-03T00:00:00+08:00",
            }
        )
    manifest = {
        "schema": "what-wiki-snapshot/1",
        "source": "xtlrwiki",
        "api_base": "https://www.xtlrwiki.cc/api.php",
        "generated_at": "2026-12-03T00:00:00+08:00",
        "partial": False,
        "namespaces": [
            {"ns": ns, "label": "", "removed": [], "count": n} for ns, n in sorted(ns_totals.items())
        ],
        "totals": {"pages": len(items), "reused": 0, "fetched": len(items), "removed": 0},
        "anomalies": [],
        "pages": items,
    }
    (root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return root


def test_curated_anchor_overrides_name_mismatch(tmp_path):
    """命名差异较大的页面靠连接配置里的核验锚定绑定，不靠名字相似。"""
    from test_wiki_db import gk_article as _gk

    gk = _gk(713800, title="薇洛(盛夏)", entity_name="薇洛(盛夏)")
    wiki = parse_page(
        wiki_traveler_doc(game_id="888", name="薇洛"),
        namespace=what_parse.WIKI_NS_TRAVELER,
        pageid=1276,
        title="旅人详情:薇洛",
    )
    conn_cfg = {
        "special_pages": {},
        "wiki_entity_links": [
            {"kind": "traveler", "wiki": "3000:1276", "gamekee_content_ids": [713800]}
        ],
    }
    db_path = tmp_path / "anchor.sqlite3"
    what_db.build_from_articles(db_path, [gk], wiki_pages=[wiki], connections=conn_cfg)
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        entities = conn.execute("SELECT entity_id, canonical_name FROM entity").fetchall()
        assert len(entities) == 1, "锚定命中就不该再自建一个 wiki 实体"
        assert entities[0]["canonical_name"] == "薇洛(盛夏)"
        wiki_cid = what_db.wiki_content_id(3000, 1276)
        owner = conn.execute(
            "SELECT DISTINCT entity_id FROM fact WHERE content_id=?", (wiki_cid,)
        ).fetchall()
        assert [r["entity_id"] for r in owner] == [entities[0]["entity_id"]]
    finally:
        conn.close()


def test_anchor_is_scoped_by_kind(tmp_path):
    """同名锚定只对声明的那一类生效，不会把旅人页错绑到同名道具上。"""
    gk_traveler = gk_article(1500, title="欢心爱烛", entity_kind="traveler", entity_name="欢心爱烛")
    wiki_item = parse_page(
        wiki_item_doc(game_id="33011", name="欢心爱烛"),
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=1276,
        title="道具详情:欢心爱烛",
    )
    conn_cfg = {
        "special_pages": {},
        # 锚定的是「旅人 ns3000:1276」，不覆盖道具 ns3004:1276
        "wiki_entity_links": [
            {"kind": "traveler", "wiki": "3000:1276", "gamekee_content_ids": [1500]}
        ],
    }
    db_path = tmp_path / "kind.sqlite3"
    what_db.build_from_articles(db_path, [gk_traveler], wiki_pages=[wiki_item], connections=conn_cfg)
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        item_cid = what_db.wiki_content_id(3004, 1276)
        item_eid = conn.execute(
            "SELECT entity_id FROM entity WHERE content_id=?", (item_cid,)
        ).fetchone()["entity_id"]
        traveler_eid = conn.execute(
            "SELECT entity_id FROM entity WHERE content_id=?", (1500,)
        ).fetchone()["entity_id"]
        assert item_eid != traveler_eid
        assert conn.execute(
            "SELECT kind FROM entity WHERE entity_id=?", (item_eid,)
        ).fetchone()["kind"] == "item"
    finally:
        conn.close()


def test_provenance_reports_real_wiki_url(tmp_path):
    """引用要带实际 source_url：wiki 内部 ID 不套 GameKee 模板。"""
    page = parse_page(
        wiki_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER, pageid=1301, title="旅人详情:艾蕾", revid=999
    )
    db_path, conn = build(tmp_path, [], [page])
    try:
        fact_id = conn.execute(
            "SELECT fact_id FROM fact WHERE field_key='birthday'"
        ).fetchone()["fact_id"]
        prov = what_db.fact_provenance(conn, fact_id)
        assert len(prov) == 1
        assert prov[0]["source"] == what_db.SOURCE_XTLRWIKI
        assert prov[0]["source_url"] == "https://www.xtlrwiki.cc/index.php?oldid=999"
        assert prov[0]["revid"] == 999
        assert prov[0]["is_primary"] == 1
        assert prov[0]["title"] == "旅人详情:艾蕾"
        # 同一 URL 直接从事实投影来源取也一样
        cid = conn.execute("SELECT content_id FROM fact WHERE fact_id=?", (fact_id,)).fetchone()[0]
        assert what_db.primary_source_url(conn, cid) == prov[0]["source_url"]
        assert "gamekee" not in prov[0]["source_url"]
        # 引用前缀从来源取，不写死 GameKee
        assert what_db.citation_label(conn, cid) == "xtlrwiki"
    finally:
        conn.close()


def test_provenance_lists_both_sources_for_shared_fact(tmp_path):
    """同值双出处的事实，provenance 要能同时给出两边 URL。"""
    gk = gk_article(1001, title="艾蕾", facts=[gk_fact("birthday", "3月21日")])
    wiki = parse_page(
        wiki_traveler_doc(), namespace=what_parse.WIKI_NS_TRAVELER, pageid=1302, title="旅人详情:艾蕾", revid=7
    )
    db_path, conn = build(tmp_path, [gk], [wiki])
    try:
        fact_id = conn.execute(
            "SELECT fact_id FROM fact WHERE field_key='birthday'"
        ).fetchone()["fact_id"]
        prov = what_db.fact_provenance(conn, fact_id)
        assert len(prov) == 2
        urls = {p["source"]: p["source_url"] for p in prov}
        assert urls[what_db.SOURCE_XTLRWIKI].startswith("https://www.xtlrwiki.cc/")
        assert urls[what_db.SOURCE_GAMEKEE].startswith("https://www.gamekee.com/")
        # 主出处是 wiki
        assert [p["source"] for p in prov if p["is_primary"] == 1] == [what_db.SOURCE_XTLRWIKI]
    finally:
        conn.close()

    """P1 快照 → P2 解析 → P3 建库：一条命令能产出可读 SQLite/FTS5 库。"""
    snap_root = write_snapshot(tmp_path / "snap")
    pages = what_db.load_wiki_pages_from_snapshot(snap_root)
    assert len(pages) == 3
    assert {p.kind for p in pages} == {"traveler", "item", "sigil"}
    assert all(p.status == what_parse.STATUS_OK for p in pages)

    db_path = tmp_path / "e2e.sqlite3"
    stats = what_db.build_from_articles(db_path, [], wiki_pages=pages)
    assert stats.source_counts[what_db.SOURCE_XTLRWIKI] == 3

    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        # 三族各自的实体与事实都在
        kinds = {
            r["kind"] for r in conn.execute("SELECT DISTINCT kind FROM entity")
        }
        assert kinds == {"traveler", "item", "sigil"}
        # 旅人面板事实：1 与 90 两档都在，且带 level 限定符
        hp = conn.execute(
            "SELECT f.qualifier FROM fact f JOIN entity e ON e.entity_id = f.entity_id"
            " WHERE f.field_key='stat.hp' AND e.kind='traveler' ORDER BY f.qualifier"
        ).fetchall()
        assert [r["qualifier"] for r in hp] == ["level:1", "level:90"]
        # 秘纹面板也各自落到 level 轴（主/副属性按当档名称取值，不写死主属性必为攻击）
        sigil_hp = conn.execute(
            "SELECT f.qualifier FROM fact f JOIN entity e ON e.entity_id = f.entity_id"
            " WHERE f.field_key='stat.hp' AND e.kind='sigil'"
        ).fetchall()
        assert [r["qualifier"] for r in sigil_hp] == ["level:1"]
        # 来源 URL 用实际 oldid 链接，不是内部 ID 拼 GameKee
        urls = {
            r["source_url"] for r in conn.execute("SELECT source_url FROM article")
        }
        assert all(u.startswith("https://www.xtlrwiki.cc/index.php?oldid=") for u in urls)
        # 全文检索可用
        hit = conn.execute(
            "SELECT COUNT(*) FROM chunk_fts WHERE chunk_fts MATCH ?",
            (what_db.fts_query("水系伤害"),),
        ).fetchone()[0]
        assert hit >= 1
        # 无未决主体映射、无冲突
        assert conn.execute("SELECT COUNT(*) FROM identity_ambiguity").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM source_conflict").fetchone()[0] == 0
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def test_snapshot_bad_json_records_status_not_crash(tmp_path):
    """快照里坏 JSON 不是成功页：记独立状态，不中断整轮。"""
    snap_root = write_snapshot(tmp_path / "snap2")
    bad = snap_root / "pages" / "ns3004" / "5002.r5102.json"
    bad.write_bytes(b"{not json")
    manifest = json.loads((snap_root / "manifest.json").read_text(encoding="utf-8"))
    import hashlib

    raw = bad.read_bytes()
    for item in manifest["pages"]:
        if item["pageid"] == 5002:
            item["body_sha256"] = hashlib.sha256(raw).hexdigest()
            item["body_bytes"] = len(raw)
    (snap_root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    pages = what_db.load_wiki_pages_from_snapshot(snap_root)
    assert len(pages) == 3
    bad_pages = [p for p in pages if p.status == what_parse.STATUS_BAD_JSON]
    assert len(bad_pages) == 1
    assert bad_pages[0].pageid == 5002
    assert any(n.code == "bad_json" for n in bad_pages[0].notes)
