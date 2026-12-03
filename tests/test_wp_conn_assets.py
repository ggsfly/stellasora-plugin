# -*- coding: utf-8 -*-
"""WP7 验收测试：第二轮主题配置（heart_key/heart_link）、C5 glossary 与检索卡片投影。"""

from __future__ import annotations

from pathlib import Path
import json
import sqlite3
import sys

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_TOOLS = _ROOT / "tools"
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import what_cards  # noqa: E402
import what_db  # noqa: E402
import what_parse  # noqa: E402
import what_source_policy  # noqa: E402


# ---------------------------------------------------------------- 1. what_connections.json 结构与兼容校验


def test_connections_asset_preserves_existing_and_adds_c5_topics() -> None:
    cfg = what_cards.load_connections(_ROOT / "assets" / "what_connections.json")

    # 1) 保留 WP4 的 wiki_sources / wiki_entity_links 与既有关系配置
    ws = cfg["wiki_sources"]
    assert ws["traveler_ns"] == 3000
    assert ws["item_ns"] == 3004
    assert "sigil_ns" not in ws
    assert ws["source_policy"] == what_source_policy.SOURCE_POLICY
    assert cfg["wiki_entity_links"] == []
    assert "42 旅人" in cfg["wiki_entity_links_note"]
    assert "189 道具" in cfg["wiki_entity_links_note"]

    assert cfg["sibling_groups"] == [
        {
            "base_name": "尘沙",
            "trigger_content_id": 700279,
            "member_content_ids": [700279, 728992],
            "exclude_if_keywords": ["原版", "普通", "源初", "艾琳娜"],
            "note": "裸称尘沙并列原版尘沙与尘沙(源初)，不擅自二选一",
        }
    ]
    assert cfg["npc_traveler_links"] == [
        {
            "npc_content_id": 715279,
            "traveler_content_id": 713800,
            "note": "薇洛在NPC/卫星图鉴中为「薇洛」，已实装旅人形态为「薇洛(盛夏)」",
        }
    ]
    assert cfg["default_role_targets"]["魔王"]["target_content_id"] == 715262
    assert cfg["default_role_targets"]["男魔王"]["target_content_id"] == 715266
    assert cfg["entity_merges"][0]["canonical_content_id"] == 728992

    # 2) 旧 topic_collections 不回归
    topics_by_id = {t["topic_id"]: t for t in cfg["topic_collections"]}
    assert {"official_comics", "emoji_pack", "char_materials", "sigil_materials"} <= set(topics_by_id)
    assert topics_by_id["official_comics"]["entry_id"] == 211512
    assert topics_by_id["emoji_pack"]["content_id"] == 719780
    assert topics_by_id["char_materials"]["content_id"] == 725257
    assert topics_by_id["sigil_materials"]["content_id"] == 726203

    # 3) 新增 C5 heart_key / heart_link
    hk = topics_by_id["heart_key"]
    assert hk["content_id"] == 726575
    assert hk["mechanism_evidence"] == "product_confirmed"
    assert {"心钥", "心钥文本", "重复抽卡"} <= set(hk["triggers"])
    assert "重复" in hk["mechanism_note"]
    assert "送礼" in hk["mechanism_note"]

    hl = topics_by_id["heart_link"]
    assert hl["archive_content_id"] == 702541
    assert hl["mechanism_evidence"] == "product_confirmed"
    assert {"心链", "桃信"} <= set(hl["triggers"])
    assert {"心链对话", "心链记录", "对话导出", "HeartLibrary", "聊天记录"} <= set(hl["archive_triggers"])
    assert "桃信" in hl["mechanism_note"]
    assert "HeartLibrary" in hl["mechanism_note"]
    assert "不能替代" in hl["mechanism_note"]


# ---------------------------------------------------------------- 2. concept_glossary C5 结构与校验


def test_concept_glossary_c5_schema_and_complete_coverage() -> None:
    cfg = what_cards.load_connections(_ROOT / "assets" / "what_connections.json")
    entries = what_cards.parse_glossary_entries(cfg)
    by_alias = {e.alias: e for e in entries}

    expected_aliases = {
        "大招", "Q", "R", "E", "战技", "平A", "平a",
        "命座", "星魂", "专武", "体力", "理智", "原石",
        "前台角色", "前台", "后台角色", "后台", "圣遗物",
    }
    assert expected_aliases <= set(by_alias)

    for entry in entries:
        assert entry.relation in what_cards.VALID_GLOSSARY_RELATIONS
        assert entry.context in what_cards.VALID_GLOSSARY_CONTEXTS
        assert entry.boundary in what_cards.VALID_GLOSSARY_BOUNDARIES
        assert entry.note

    # 大招 / Q / R -> 绝招
    for alias, boundary in (("大招", "zh_longest"), ("Q", "ascii_word"), ("R", "ascii_word")):
        e = by_alias[alias]
        assert e.canonical == "绝招"
        assert e.relation == "exact"
        assert e.boundary == boundary
        assert e.targets == (what_cards.GlossaryTarget("field", "traveler.ability.ultimate"),)

    # E / 战技 -> 主控技/援护技（双目标槽）
    for alias, boundary in (("E", "ascii_word"), ("战技", "zh_longest")):
        e = by_alias[alias]
        assert e.canonical == "主控技/援护技"
        assert e.relation == "exact"
        assert e.boundary == boundary
        assert e.targets == (
            what_cards.GlossaryTarget("field", "traveler.ability.main"),
            what_cards.GlossaryTarget("field", "traveler.ability.support"),
        )

    # 平A / 平a -> 普攻
    for alias in ("平A", "平a"):
        e = by_alias[alias]
        assert e.canonical == "普攻"
        assert e.relation == "exact"
        assert e.boundary == "zh_longest"
        assert e.targets == (what_cards.GlossaryTarget("field", "traveler.ability.normal"),)

    # 命座 / 星魂 -> 天赋
    for alias in ("命座", "星魂"):
        e = by_alias[alias]
        assert e.canonical == "天赋"
        assert e.relation == "exact"
        assert e.targets == (what_cards.GlossaryTarget("field", "skill.talent"),)

    # 专武
    e_zw = by_alias["专武"]
    assert e_zw.canonical == "卡池配套秘纹"
    assert e_zw.relation == "exact"
    assert e_zw.context == "game"

    # 体力 / 理智 -> 干劲；原石 -> 星之砂
    for alias in ("体力", "理智"):
        e = by_alias[alias]
        assert e.canonical == "干劲"
        assert e.relation == "exact"
        assert e.targets == (what_cards.GlossaryTarget("entity", "干劲"),)
        assert e.kinds == ("item",)
        assert e.context == "game"
        assert e.boundary == "zh_longest"

    e_ys = by_alias["原石"]
    assert e_ys.canonical == "星之砂"
    assert e_ys.relation == "exact"
    assert e_ys.targets == (what_cards.GlossaryTarget("entity", "星之砂"),)
    assert e_ys.kinds == ("item",)
    assert e_ys.context == "game"
    assert e_ys.boundary == "zh_longest"

    # 前台/后台站位
    for alias in ("前台角色", "前台"):
        e = by_alias[alias]
        assert e.canonical == "主控"
        assert e.relation == "exact"
        assert e.context == "position"
    for alias in ("后台角色", "后台"):
        e = by_alias[alias]
        assert e.canonical == "援护"
        assert e.relation == "exact"
        assert e.context == "position"

    # 圣遗物 -> 纹章（仅类比，不映射秘纹）
    e_syw = by_alias["圣遗物"]
    assert e_syw.canonical == "纹章"
    assert e_syw.relation == "analogy_only"
    assert e_syw.targets == ()
    assert "sigil" not in e_syw.kinds


def test_glossary_and_topic_validation_rejects_malformed_c5_entries(tmp_path: Path) -> None:
    bad_rel = {
        "special_pages": {},
        "concept_glossary": [
            {
                "alias": "大招",
                "canonical": "绝招",
                "relation": "approx",
                "targets": [],
                "kinds": ["traveler"],
                "context": "ability",
                "boundary": "zh_longest",
            }
        ],
    }
    with pytest.raises(ValueError):
        what_cards.parse_glossary_entries(bad_rel)

    bad_file = tmp_path / "bad_conn.json"
    bad_file.write_text(
        json.dumps(
            {
                "special_pages": {},
                "topic_collections": [
                    {
                        "topic_id": "heart_key",
                        "title": "心钥",
                        "triggers": ["心钥"],
                        "content_id": 726575,
                        "mechanism_note": "说明",
                        "mechanism_evidence": "wiki_guessed",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        what_cards.load_connections(bad_file)


# ---------------------------------------------------------------- 3. glossary 匹配边界、exact vs analogy 与跨度保护


def test_glossary_ascii_word_boundary_exact_vs_analogy_and_protected_spans() -> None:
    cfg = what_cards.load_connections(_ROOT / "assets" / "what_connections.json")

    # 1) ASCII 词界：独立 Q/R/E（大小写）命中；单词内 q/r/e 绝不误命中
    assert what_cards.expand_glossary_terms("优叶Q技能和e倍率还有r多少", cfg) == ["绝招", "主控技", "援护技"]
    assert what_cards.expand_glossary_terms("quest req error HeartLibrary GameKee QR Q01 E2 1E", cfg) == []

    # 2) 多目标字段映射（E / 战技 -> main + support；Q/R -> ultimate）
    matches = what_cards.match_glossary_terms("优叶的Q和战技倍率", cfg)
    targets = what_cards.extract_glossary_targets(matches, target_kind="field")
    assert [t.value for t in targets] == [
        "traveler.ability.ultimate",
        "traveler.ability.main",
        "traveler.ability.support",
    ]

    # 3) 平A / 平a 扩写普攻，且不误伤英文单词
    assert what_cards.expand_glossary_terms("优叶平A三段多少", cfg) == ["普攻"]
    assert what_cards.expand_glossary_terms("优叶平a伤害", cfg) == ["普攻"]
    assert what_cards.expand_glossary_terms("平Apple", cfg) == []

    # 4) analogy_only 不当同义词扩写，仅显式 include_analogy=True 时可见
    assert what_cards.expand_glossary_terms("圣遗物怎么刷", cfg) == []
    assert what_cards.expand_glossary_query("圣遗物怎么刷", cfg) == "圣遗物怎么刷"
    analogy_hits = what_cards.match_glossary_terms("圣遗物怎么刷", cfg, include_analogy=True)
    assert len(analogy_hits) == 1
    assert analogy_hits[0].entry.relation == "analogy_only"
    assert analogy_hits[0].entry.canonical == "纹章"
    assert what_cards.extract_glossary_targets(analogy_hits) == []

    # 5) 中文最长匹配：前台角色/后台角色不重复切出前缀「前台/后台」
    pos_hits = what_cards.match_glossary_terms("前台角色和后台角色怎么选", cfg)
    assert [h.matched_text for h in pos_hits] == ["前台角色", "后台角色"]

    # 6) 保护音符跨度（体力之音）、URL 跨度、以及实体跨度（后台旧帽）
    assert what_cards.expand_glossary_terms("浮光掠影体力之音30级能开吗", cfg) == []
    assert what_cards.expand_glossary_terms("体力之音30级和体力药水", cfg) == ["干劲"]
    assert what_cards.expand_glossary_terms("后台旧帽有什么用", cfg, protected_spans=[(0, 4)]) == []
    assert what_cards.expand_glossary_terms("https://www.gamekee.com/stellasora/713854.html?q=1&e=2&r=3", cfg) == []


def test_build_jieba_vocab_uses_exact_glossary_and_new_topic_triggers() -> None:
    cfg = what_cards.load_connections(_ROOT / "assets" / "what_connections.json")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    what_db.create_schema(conn)
    try:
        vocab_terms = {word for word, _freq in what_cards.build_jieba_vocab(conn, cfg)}
    finally:
        conn.close()

    assert {"大招", "绝招", "主控技", "援护技", "普攻", "干劲", "星之砂"} <= vocab_terms
    assert {"心钥", "心钥文本", "重复抽卡", "心链", "心链对话", "对话导出", "HeartLibrary"} <= vocab_terms
    # analogy_only 与单字母按键不污染分词词典
    assert "圣遗物" not in vocab_terms
    assert "纹章" not in vocab_terms
    assert "Q" not in vocab_terms
    assert "R" not in vocab_terms
    assert "E" not in vocab_terms


# ---------------------------------------------------------------- 4. 心钥隔离、双源同文与无 wiki 秘纹/HeartLibrary 假文案校验


def _make_gamekee_article(
    cid: int,
    *,
    title: str,
    entity_kind: str = "article",
    entity_name: str = "",
    chunks: list[what_parse.Chunk] = (),
    links: list[what_parse.LinkRef] = (),
) -> what_parse.ParsedArticle:
    return what_parse.ParsedArticle(
        content_id=cid,
        title=title,
        title_alt=None,
        title_alt_source=None,
        summary="",
        type=2,
        category="攻略区",
        tree_path=f"/攻略区/{title}",
        list_entry_id=None,
        detail_updated_at=1000,
        list_updated_at=1000,
        word_count=50,
        image_num=0,
        schema="article",
        status=what_parse.STATUS_OK,
        source_url=f"https://www.gamekee.com/stellasora/{cid}.html",
        raw_sha256="a" * 64,
        raw_gzip=b"",
        entity_kind=entity_kind,
        entity_name=entity_name or title,
        entity_name_source="title",
        chunks=list(chunks),
        links=list(links),
    )


def _make_wiki_item(
    *,
    pageid: int,
    game_id: str,
    name: str,
    desc: str,
    literary: str,
    revid: int = 8001,
) -> what_parse.ParsedWikiPage:
    doc = {
        "id": game_id,
        "name": name,
        "desc": desc,
        "icon": f"https://example.invalid/item_{game_id}.png",
        "rarity": 2,
        "literary": literary,
    }
    return what_parse.parse_wiki_page(
        doc,
        namespace=what_parse.WIKI_NS_ITEM,
        pageid=pageid,
        title=f"道具详情:{name}",
        revid=revid,
        rev_timestamp="2026-12-03T00:00:00Z",
        raw_json=json.dumps(doc, ensure_ascii=False),
    )


def test_heart_key_isolation_and_dual_source_same_body_retain_both_provenances(tmp_path: Path) -> None:
    """道具风味与心钥正文完全同文时：通用池仅一份道具卡，心钥隔离池仍保留心钥块，双出处均可查。"""
    shared_identical_body = "在微弱的星光下轻轻晃动，会传来仿佛猫咪呼噜的温暖共鸣。"
    assert what_cards.chunk_hash_of(shared_identical_body, source="xtlrwiki") != what_cards.chunk_hash_of(
        shared_identical_body, source="gamekee"
    )
    assert what_cards.body_hash_of("在微弱的星光下轻轻晃动，\n会传来仿佛猫咪呼噜的温暖共鸣。") == what_cards.body_hash_of(
        shared_identical_body
    )

    cfg = what_cards.load_connections(_ROOT / "assets" / "what_connections.json")
    item_page = _make_wiki_item(
        pageid=901,
        game_id="33051",
        name="星猫铃铛",
        desc="",
        literary=shared_identical_body,
    )
    heart_key_art = _make_gamekee_article(
        726575,
        title="各角色心钥文本整理",
        chunks=[what_parse.Chunk("/heartkey/0", "琥珀", shared_identical_body, "paragraph")],
    )

    db_path = tmp_path / "hk_dual.sqlite3"
    what_db.build_from_articles(db_path, [heart_key_art], wiki_pages=[item_page], connections=cfg)
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        # 1) 通用池（不含 heart_key_doc）只有一份道具卡，没有心钥副本
        general = conn.execute(
            "SELECT rc.chunk_id, rc.source, rc.content_id, rc.chunk_hash, rc.body, rd.doc_kind "
            "FROM rag_chunk rc JOIN rag_doc rd ON rd.doc_id = rc.doc_id "
            "WHERE rd.doc_kind != 'heart_key_doc' AND rc.body = ?",
            (shared_identical_body,),
        ).fetchall()
        assert len(general) == 1
        assert general[0]["doc_kind"] == "wiki_item_card"
        assert general[0]["source"] == "xtlrwiki"

        # 2) 心钥隔离池同样保有该段正文，不会因道具先占 body_owner 而丢失
        hk_chunks = conn.execute(
            "SELECT rc.chunk_id, rc.source, rc.content_id, rc.chunk_hash, rc.body, rd.doc_kind, rd.aliases_text "
            "FROM rag_chunk rc JOIN rag_doc rd ON rd.doc_id = rc.doc_id "
            "WHERE rd.doc_kind = 'heart_key_doc'"
        ).fetchall()
        assert len(hk_chunks) == 1
        assert hk_chunks[0]["source"] == "gamekee"
        assert hk_chunks[0]["content_id"] == 726575
        assert hk_chunks[0]["body"] == shared_identical_body
        assert hk_chunks[0]["chunk_hash"] != general[0]["chunk_hash"]
        assert "重复抽卡" in hk_chunks[0]["aliases_text"]

        # 3) 双出处（xtlrwiki 道具页 + GameKee 726575）均可在 article/fact 中追溯，且机制说明未混入 chunk
        wiki_cid = what_db.wiki_content_id(3004, 901)
        item_fact = conn.execute(
            "SELECT fact_id, value_text FROM fact WHERE field_key='item.literary' AND content_id=?",
            (wiki_cid,),
        ).fetchone()
        assert item_fact is not None and item_fact["value_text"] == shared_identical_body
        prov = what_db.fact_provenance(conn, int(item_fact["fact_id"]))
        assert len(prov) == 1 and "xtlrwiki" in prov[0]["source_url"]

        gk_art = conn.execute("SELECT source_url FROM article WHERE content_id=726575").fetchone()
        assert gk_art is not None and "726575.html" in gk_art["source_url"]

        all_bodies = "\n".join(r["body"] for r in conn.execute("SELECT body FROM rag_chunk"))
        assert "product_confirmed" not in all_bodies
        assert "送礼不会获得心钥" not in all_bodies
    finally:
        conn.close()


def test_no_wiki_sigil_resurrection_and_heart_library_has_no_operational_claims(tmp_path: Path) -> None:
    """确认不复活任何 wiki 秘纹卡片，且 HeartLibrary 外部参考卡不写入可代替游戏内操作的假文案。"""
    cfg = what_cards.load_connections(_ROOT / "assets" / "what_connections.json")
    heart_library_art = _make_gamekee_article(
        702541,
        title="HeartLibrary",
        chunks=[what_parse.Chunk("/hl/0", "简介", "第三方心链对话整理与导出网站。", "paragraph")],
        links=[
            what_parse.LinkRef(
                source_path="/hl/1",
                link_kind="external",
                anchor_text="HeartLibrary 在线地址",
                url="https://heartlibrary.example.invalid",
                raw_url="https://heartlibrary.example.invalid",
                heading="简介",
            )
        ],
    )
    item_page = _make_wiki_item(
        pageid=902,
        game_id="33052",
        name="罐装干劲",
        desc="使用后恢复30点干劲。",
        literary="提神饮品。",
    )

    db_path = tmp_path / "hl_check.sqlite3"
    what_db.build_from_articles(db_path, [heart_library_art], wiki_pages=[item_page], connections=cfg)
    conn = what_db.open_db(str(db_path))
    try:
        # 1) HeartLibrary 外部参考卡非操作性校验
        hl_rows = conn.execute(
            "SELECT rc.body FROM rag_chunk rc JOIN rag_doc rd ON rd.doc_id = rc.doc_id "
            "WHERE rd.doc_kind = 'external_tool_card' AND rd.content_id = 702541"
        ).fetchall()
        assert len(hl_rows) == 1
        hl_body = hl_rows[0]["body"]
        assert "查阅" in hl_body and "导出" in hl_body
        assert "不能替代游戏内送礼/邀约操作" in hl_body
        for forbidden in ("可代替游戏内", "可替代游戏内", "可以替代游戏内", "代替游戏内", "在网站送礼", "在网页邀约", "在线送礼", "在线邀约"):
            assert forbidden not in hl_body

        # 2) 即使直接向 article 插入一条非法的 xtlrwiki sigil 行，what_cards 投影也绝不产出 wiki_sigil_card
        conn.execute(
            "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,"
            "entity_kind,entity_name,entity_name_src,raw_sha256,doc_role) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                what_db.wiki_content_id(3002, 9999),
                what_db.SOURCE_XTLRWIKI,
                "3002",
                "3002:9999",
                "秘纹详情:假秘纹",
                "ok",
                "https://www.xtlrwiki.cc/index.php?curid=9999",
                "sigil",
                "假秘纹",
                "wiki_page",
                "b" * 64,
                "sigil",
            ),
        )
        conn.execute(
            "INSERT INTO chunk(content_id,source,source_path,scope,heading,block_kind,body,seg) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                what_db.wiki_content_id(3002, 9999),
                what_db.SOURCE_XTLRWIKI,
                "/mainEffects/0",
                "wiki",
                "主位效果",
                "sigil-effect",
                "假秘纹效果",
                "假 秘纹 效果",
            ),
        )
        conn.execute("DELETE FROM rag_fts")
        conn.execute("DELETE FROM rag_chunk")
        conn.execute("DELETE FROM rag_doc")
        vocab = what_cards.build_jieba_vocab(conn, cfg)
        tok = what_cards.create_jieba_tokenizer(vocab)
        what_cards.project_rag_documents(conn, cfg, tok)
        assert (
            conn.execute("SELECT COUNT(*) FROM rag_doc WHERE doc_kind='wiki_sigil_card'").fetchone()[0]
            == 0
        )
    finally:
        conn.close()
