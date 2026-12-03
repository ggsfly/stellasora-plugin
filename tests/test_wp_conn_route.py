# -*- coding: utf-8 -*-
"""WP9 验收测试：C5 统一预处理 `prepare_query`、专题与专武二跳及 Q01–Q27 路由矩阵。"""

from __future__ import annotations

from datetime import datetime, timezone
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

import what_cards  # noqa: E402
import what_db  # noqa: E402
import what_parse  # noqa: E402
import what_query  # noqa: E402
import what_rag  # noqa: E402


# ---------------------------------------------------------------- 合成双源测试夹具


def _para(text: str = "", *, bold: bool = False) -> Dict[str, Any]:
    leaf: Dict[str, Any] = {"text": text}
    if bold:
        leaf["bold"] = True
    return {"type": "paragraph", "children": [leaf]}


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
            for ctext, _ in cond_lines:
                paras.append(_para(ctext))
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


def _fight_block(rows_by_lv: Sequence[Tuple[int, Sequence[Tuple[str, str]]]]) -> Dict[str, Any]:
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
                                {"title": _editor([_para(lbl)]), "content": _editor([_para(val)])}
                                for lbl, val in kvs
                            ],
                        }
                        for lv, kvs in rows_by_lv
                    ],
                },
            }
        ],
        "children": [{"text": ""}],
    }


def _sigil_article(
    cid: int,
    title: str,
    blocks: Sequence[Dict[str, Any]],
) -> what_parse.ParsedArticle:
    payload = {
        "id": cid,
        "content_id": cid,
        "type": 4,
        "title": title,
        "image_num": 0,
        "word_count": 200,
        "updated_at": 1795000000,
        "content_json": json.dumps(list(blocks), ensure_ascii=False),
    }
    return what_parse.parse_detail(payload, tree_path=f"/秘纹图鉴/秘纹图鉴/{title}")


def _gk_char_or_npc_article(
    cid: int,
    title: str,
    *,
    tree_path: str,
    art_groups: Sequence[Tuple[str, Sequence[str]]] = (),
    blocks: Sequence[Dict[str, Any]] = (),
    obj_type: int = 1,
) -> what_parse.ParsedArticle:
    all_blocks = list(blocks)
    if art_groups:
        all_blocks.append(
            {
                "type": "illustrated-book",
                "data": [
                    {
                        "type": "tab-info",
                        "data": {
                            "title": "立绘",
                            "tabList": [
                                {
                                    "title": gname,
                                    "type": "image",
                                    "content": list(urls),
                                }
                                for gname, urls in art_groups
                            ],
                        },
                    }
                ],
                "children": [{"text": ""}],
            }
        )
    payload = {
        "id": cid,
        "content_id": cid,
        "type": obj_type,
        "title": title,
        "image_num": 0,
        "word_count": 100,
        "updated_at": 1795000000,
        "content_json": json.dumps(all_blocks, ensure_ascii=False),
    }
    return what_parse.parse_detail(payload, tree_path=tree_path)


def _gk_plain_article(
    cid: int,
    title: str,
    *,
    tree_path: str = "/游戏攻略/百科",
    entity_kind: str = "article",
    chunks: Sequence[what_parse.Chunk] = (),
    links: Sequence[what_parse.LinkRef] = (),
) -> what_parse.ParsedArticle:
    return what_parse.ParsedArticle(
        content_id=cid,
        title=title,
        title_alt=None,
        title_alt_source=None,
        summary="",
        type=2,
        category="攻略区",
        tree_path=tree_path,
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
        entity_name=title,
        entity_name_source="title",
        chunks=list(chunks),
        links=list(links),
    )


def _wiki_item(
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


def _wiki_traveler(
    *,
    pageid: int,
    revid: int,
    game_id: str,
    name: str,
    atk_90: int = 1000,
    hp_90: int = 12000,
    abilities: Sequence[Dict[str, Any]] = (),
    potentials: Sequence[Dict[str, Any]] = (),
    talents: Sequence[Dict[str, Any]] = (),
    prefer: Sequence[Dict[str, Any]] = (),
    hate: Sequence[Dict[str, Any]] = (),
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
        "abilities": list(abilities),
        "potentials": list(potentials),
        "talents": list(talents),
        "advanceMaterials": [],
        "skillUpgradeMaterials": [],
        "gifts": {"prefer": list(prefer), "hate": list(hate)},
        "dating": [],
        "levelMap": {
            "90": {"Hp": hp_90, "Atk": atk_90, "Def": 300, "CritRate": "5%", "CritPower": "150%"},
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


def _make_713854_fuguang() -> what_parse.ParsedArticle:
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
                (f"强攻之音 ≥Lv.{10 + 15 * (lv - 1)}", None),
                (f"水之音 ≥Lv.{10 + 15 * (lv - 1)}", None),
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
                (f"强攻之音 ≥Lv.{15 * lv}", None),
                (f"幸运之音 ≥Lv.{15 * lv}", None),
                (f"水之音 ≥Lv.{15 * lv}", None),
            ],
        )
        for lv in range(1, 6)
    ]
    luck_counts = [2, 2, 2, 3, 3, 3, 4, 4, 4]
    water_counts = [4, 5, 6, 6, 7, 8, 8, 9, 10]
    sub1_tiers = [(lv, [f"进入星塔时，获得幸运之音{luck_counts[lv]}个，每个提升0.1%暴击率。"], []) for lv in range(9)]
    sub2_tiers = [(lv, [f"进入星塔时，获得水之音{water_counts[lv]}个，每个提升0.3%水系伤害。"], []) for lv in range(9)]
    panel_levels: List[Tuple[int, Sequence[Tuple[str, str]]]] = [
        (1, [("攻击", "134"), ("生命", "1500")]),
        *((lv, [("攻击", str(134 + lv * 9)), ("生命", str(1500 + lv * 100))]) for lv in range(10, 90, 10)),
        (
            90,
            [
                ("攻击", "981"),
                ("生命", "11730"),
                ("普攻伤害", "35%"),
                ("技能伤害", "24%"),
                ("绝招伤害", "30%"),
            ],
        ),
    ]
    return _sigil_article(
        713854,
        "浮光掠影",
        [
            _fight_block(panel_levels),
            _skill_block(
                "主位效果",
                [
                    _skill_entry(
                        name="浮光掠影",
                        key="k_fg_main",
                        desc_paras=[_para(main_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(main_tiers),
                    ),
                    _skill_entry(
                        name="碧海回音",
                        key="k_fg_sec1",
                        desc_paras=[_para(sec1_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(sec1_tiers),
                    ),
                    _skill_entry(
                        name="白沙映日",
                        key="k_fg_sec2",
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
                        key="k_fg_sub1",
                        desc_paras=[_para(sub1_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(sub1_tiers),
                    ),
                    _skill_entry(
                        name="水之音",
                        key="k_fg_sub2",
                        desc_paras=[_para(sub2_tiers[0][1][0])],
                        more_paras=_build_leveled_paras(sub2_tiers),
                    ),
                ],
            ),
        ],
    )


def _make_729250_zhangmu() -> what_parse.ParsedArticle:
    main_tiers = [(lv, [f"队伍内地系角色印记伤害提升{25 + 5 * lv}%。"], []) for lv in range(1, 7)]
    sec1_tiers = [
        (lv, [f"全队地系伤害提升{4 * lv}%。"], [(f"技巧之音 ≥Lv.{10 * lv}", None), (f"地之音 ≥Lv.{10 * lv}", None)])
        for lv in range(1, 6)
    ]
    sec2_tiers = [
        (lv, [f"援护角色普攻后地系普攻伤害提升{3 * lv}%。"], [(f"幸运之音 ≥Lv.{15 * lv}", None), (f"地之音 ≥Lv.{15 * lv}", None)])
        for lv in range(1, 6)
    ]
    sub_tiers = [(lv, [f"进入星塔时，获得地之音{lv + 2}个，每个提升0.3%地系伤害。"], []) for lv in range(9)]
    return _sigil_article(
        729250,
        "帐幕下的酣梦",
        [
            _fight_block([(1, [("攻击", "120"), ("生命", "1400")]), (90, [("攻击", "950"), ("生命", "11000")])]),
            _skill_block(
                "主位效果",
                [
                    _skill_entry(name="帐幕下的酣梦", key="k_zm_main", desc_paras=[_para(main_tiers[0][1][0])], more_paras=_build_leveled_paras(main_tiers)),
                    _skill_entry(name="觅迹之击", key="k_zm_sec1", desc_paras=[_para(sec1_tiers[0][1][0])], more_paras=_build_leveled_paras(sec1_tiers)),
                    _skill_entry(name="巡途之击", key="k_zm_sec2", desc_paras=[_para(sec2_tiers[0][1][0])], more_paras=_build_leveled_paras(sec2_tiers)),
                ],
            ),
            _skill_block(
                "辅位效果",
                [
                    _skill_entry(name="地之音", key="k_zm_sub", desc_paras=[_para(sub_tiers[0][1][0])], more_paras=_build_leveled_paras(sub_tiers)),
                ],
            ),
        ],
    )


def _make_710004_zuzhou() -> what_parse.ParsedArticle:
    main_tiers = [(lv, [f"全队暗系伤害提升{10 + 2 * lv}%。"], []) for lv in range(1, 7)]
    sub_tiers = [(lv, [f"进入星塔时，获得暗之音{lv + 1}个。"], []) for lv in range(9)]
    return _sigil_article(
        710004,
        "诅咒爱河",
        [
            _skill_block("主位效果", [_skill_entry(name="诅咒爱河", key="k_zz_m", desc_paras=[_para(main_tiers[0][1][0])], more_paras=_build_leveled_paras(main_tiers))]),
            _skill_block("辅位效果", [_skill_entry(name="暗之音", key="k_zz_s", desc_paras=[_para(sub_tiers[0][1][0])], more_paras=_build_leveled_paras(sub_tiers))]),
        ],
    )


def _make_sweet_invitation_sigil() -> what_parse.ParsedArticle:
    """《甜蜜邀约》具名秘纹（713178，绝不能被「邀约」或「心链约会活动」截成心链澄清）。"""
    main_tiers = [(lv, [f"光系角色攻击力提升{15 + 5 * lv}%。"], []) for lv in range(1, 7)]
    sub_tiers = [(lv, [f"进入星塔时，获得光之音{lv + 2}个。"], []) for lv in range(9)]
    return _sigil_article(
        713178,
        "甜蜜邀约",
        [
            _fight_block([(1, [("攻击", "110")]), (90, [("攻击", "900")])]),
            _skill_block("主位效果", [_skill_entry(name="甜蜜邀约", key="k_si_m", desc_paras=[_para(main_tiers[0][1][0])], more_paras=_build_leveled_paras(main_tiers))]),
            _skill_block("辅位效果", [_skill_entry(name="光之音", key="k_si_s", desc_paras=[_para(sub_tiers[0][1][0])], more_paras=_build_leveled_paras(sub_tiers))]),
        ],
    )


def _make_708469_cuihuang_sigil() -> what_parse.ParsedArticle:
    main_tiers = [(lv, [f"全队风系伤害提升{15 + 5 * lv}%。"], []) for lv in range(1, 7)]
    sub_tiers = [(lv, [f"进入星塔时，获得风之音{lv + 2}个。"], []) for lv in range(9)]
    return _sigil_article(
        708469,
        "翠煌之刃",
        [
            _fight_block([(1, [("攻击", "100")]), (90, [("攻击", "880")])]),
            _skill_block("主位效果", [_skill_entry(name="翠煌之刃", key="k_ch_m", desc_paras=[_para(main_tiers[0][1][0])], more_paras=_build_leveled_paras(main_tiers))]),
            _skill_block("辅位效果", [_skill_entry(name="风之音", key="k_ch_s", desc_paras=[_para(sub_tiers[0][1][0])], more_paras=_build_leveled_paras(sub_tiers))]),
        ],
    )


def _make_711586_cuihuang_monster() -> what_parse.ParsedArticle:
    return _gk_char_or_npc_article(
        711586,
        "翠煌之刃",
        tree_path="/怪物图鉴/翠煌之刃",
        obj_type=3,
        blocks=[
            {
                "type": "illustrated-book",
                "data": [
                    {
                        "type": "character-profile",
                        "data": {
                            "name": _editor([_para("翠煌之刃")]),
                            "desc": _editor([_para("盘踞在星塔中的风属性魔物。")]),
                            "attrList": [{"title": _editor([_para("弱点")]), "content": _editor([_para("火系")])}],
                        },
                    }
                ],
                "children": [{"text": ""}],
            }
        ],
    )


_YIYE_HEART_KEY_FLAVOR = "乙叶随身携带的铜制风铃心钥，摇动时能听见清脆回响。"


@pytest.fixture()
def wp9_db(tmp_path: Path) -> sqlite3.Connection:
    conn_cfg = what_cards.load_connections(_ROOT / "assets" / "what_connections.json")
    db_path = tmp_path / "wp9_dual.sqlite3"

    gk_articles = [
        _gk_char_or_npc_article(
            715279,
            "薇洛",
            tree_path="/NPC/卫星图鉴/薇洛",
            obj_type=2,
            art_groups=[("NPC立绘", ["//cdnimg-v2.gamekee.com/npc_weilu.png"])],
        ),
        _gk_char_or_npc_article(
            713800,
            "薇洛(盛夏)",
            tree_path="/旅人图鉴/薇洛(盛夏)",
            obj_type=1,
            art_groups=[("盛夏立绘", ["//cdnimg-v2.gamekee.com/summer_weilu_1.png", "//cdnimg-v2.gamekee.com/summer_weilu_2.png"])],
        ),
        _gk_char_or_npc_article(715315, "优叶", tree_path="/旅人图鉴/优叶", obj_type=1),
        _gk_char_or_npc_article(702557, "乙叶", tree_path="/旅人图鉴/乙叶", obj_type=1),
        _gk_char_or_npc_article(700279, "尘沙", tree_path="/旅人图鉴/尘沙", obj_type=1),
        _gk_char_or_npc_article(728992, "尘沙(源初)", tree_path="/旅人图鉴/尘沙(源初)", obj_type=1),
        _gk_char_or_npc_article(
            715262,
            "魔王(女)",
            tree_path="/NPC/卫星图鉴/魔王(女)",
            obj_type=2,
            art_groups=[("初始", ["//cdnimg-v2.gamekee.com/f_demon_1.png"])],
        ),
        _gk_char_or_npc_article(715266, "魔王(男)", tree_path="/NPC/卫星图鉴/魔王(男)", obj_type=2),
        _make_713854_fuguang(),
        _make_729250_zhangmu(),
        _make_710004_zuzhou(),
        _make_sweet_invitation_sigil(),
        _make_708469_cuihuang_sigil(),
        _make_711586_cuihuang_monster(),
        _gk_plain_article(712509, "角色卡池一览"),
        _gk_plain_article(727328, "各角色配音人员表"),
        _gk_plain_article(725257, "角色养成材料类型表"),
        _gk_plain_article(726203, "秘纹养成材料类型表"),
        _gk_plain_article(
            726575,
            "各角色心钥文本整理",
            chunks=[what_parse.Chunk("/hk/0", "乙叶", _YIYE_HEART_KEY_FLAVOR, "paragraph")],
        ),
        _gk_plain_article(
            702541,
            "HeartLibrary",
            chunks=[what_parse.Chunk("/hl/0", "简介", "第三方心链对话整理与导出站。", "paragraph")],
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
        ),
        _gk_plain_article(728768, "诺瓦剧情手记: 剧情顺序整理"),
        _gk_plain_article(723255, "星塔旅人剧情档案站"),
        _gk_plain_article(
            705622,
            "新手开荒攻略",
            chunks=[what_parse.Chunk("/nb/0", "开荒指南", "开荒阶段建议优先培养主力输出与配套秘纹。", "paragraph")],
        ),
    ]

    wiki_items = [
        _wiki_item(pageid=4001, revid=14001, game_id="34001", name="燃情蜜罐", desc="送给旅人后，可提升旅人2000点默契。", literary="炽热甘甜的蜜罐。", rarity=1),
        _wiki_item(pageid=4002, revid=14002, game_id="34002", name="纳凉风轮", desc="夏日清凉小物，可提升旅人500点默契。", literary="迎风转动的小纸轮。", rarity=3),
        _wiki_item(pageid=4003, revid=14003, game_id="34003", name="罐装干劲汽水", desc="饮用后可回复30点干劲。", literary="嘶嘶作响的气泡仿佛把倦意一并带走。", rarity=4),
        _wiki_item(pageid=4004, revid=14004, game_id="34004", name="瓶装干劲汽水", desc="饮用后可回复60点干劲。", literary="大瓶装的冰镇汽水。", rarity=3),
        _wiki_item(pageid=4005, revid=14005, game_id="34005", name="清雅茶盏", desc="古朴典雅的茶盏，可提升旅人500点默契。", literary="盏底印着浅浅的竹叶纹。", rarity=3),
        _wiki_item(pageid=4006, revid=14006, game_id="34006", name="后台旧帽", desc="舞台剧幕后人员留下的旧帽子，可用于角色突破。", literary="帽檐上还留着排练场的灰尘。", rarity=3),
        _wiki_item(pageid=4007, revid=14007, game_id="34007", name="星之砂", desc="用于旅人招募与抽卡的核心货币。", literary="落自星塔顶端的微光砂砾。", rarity=1),
        _wiki_item(pageid=4008, revid=14008, game_id="34008", name="乙叶的心钥", desc="用于解锁乙叶天赋的专属道具。", literary=_YIYE_HEART_KEY_FLAVOR, rarity=2),
    ]

    wiki_travelers = [
        _wiki_traveler(
            pageid=3001,
            revid=13001,
            game_id="101",
            name="优叶",
            atk_90=7484,
            abilities=[
                {"effect": "普", "name": "旋风三连", "levels": [{"level": 10, "description": "三段攻击分别造成50%、60%、185%地系伤害。"}]},
                {"effect": "主", "name": "沙尘领域", "levels": [{"level": 10, "description": "展开主控领域造成320%地系伤害。"}]},
                {"effect": "援", "name": "岩壁护佑", "levels": [{"level": 10, "description": "援护登场造成210%地系伤害并施加护盾。"}]},
                {"effect": "绝", "name": "星落狂沙", "levels": [{"level": 10, "description": "每3秒造成270%地系伤害，持续9秒。"}]},
            ],
            talents=[
                {"name": "第一天赋名", "description": "天赋一效果。", "background": ""},
                {"name": "第二天赋名", "description": "天赋二效果。", "background": ""},
            ],
            prefer=[_gift_entry("34001", "火机", rarity=1)],
        ),
        _wiki_traveler(
            pageid=3002,
            revid=13002,
            game_id="102",
            name="乙叶",
            atk_90=6888,
            potentials=[
                {
                    "tag": "核心潜能",
                    "name": "风鸣初绽",
                    "Build": "主控流派 1",
                    "effect": "主控",
                    "levels": [{"level": 10, "description": "主控技风系伤害提升45%。"}],
                },
                {
                    "tag": "高稀有度潜能",
                    "name": "轻羽连携",
                    "Build": "援护流派 1",
                    "effect": "援护",
                    "levels": [{"level": 6, "description": "援护暴伤提升30%。"}],
                },
            ],
            talents=[
                {"name": "乙叶初阶", "description": "乙叶第一天赋效果。", "background": ""},
                {"name": "乙叶二星魂实名", "description": "乙叶第二天赋风伤提升24%。", "background": ""},
            ],
            prefer=[_gift_entry("34005", "茶具", rarity=3)],
            hate=[_gift_entry("34001", "火机", rarity=1)],
        ),
        _wiki_traveler(
            pageid=3003,
            revid=13003,
            game_id="103",
            name="尘沙",
            atk_90=6200,
            prefer=[_gift_entry("34001", "火机", rarity=1)],
            hate=[_gift_entry("34005", "茶具", rarity=3)],
        ),
        _wiki_traveler(
            pageid=3004,
            revid=13004,
            game_id="104",
            name="尘沙(源初)",
            atk_90=6966,
            prefer=[
                _gift_entry("34001", "火机", rarity=1),
                _gift_entry("34005", "茶具", rarity=3),
            ],
        ),
        _wiki_traveler(
            pageid=3005,
            revid=13005,
            game_id="105",
            name="薇洛(盛夏)",
            atk_90=7120,
            abilities=[
                {"effect": "普", "name": "浪花连击", "levels": [{"level": 10, "description": "造成140%水系伤害。"}]},
            ],
            prefer=[_gift_entry("34005", "茶具", rarity=3)],
        ),
    ]

    what_db.build_from_articles(db_path, gk_articles, wiki_pages=[*wiki_items, *wiki_travelers], connections=conn_cfg)
    conn = what_db.open_db(str(db_path))
    try:
        conn.execute(
            "INSERT INTO pool_pair(character_name,character_cid,sigil_name,sigil_cid,raw_period,start_date,end_date,is_rerun,source_cid,source_path) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("薇洛(盛夏)", 713800, "浮光掠影", 713854, "26.7.21-26.8.11", "2026-07-21", "2026-08-11", 0, 712509, "/0"),
        )
        conn.execute(
            "INSERT INTO pool_pair(character_name,character_cid,sigil_name,sigil_cid,raw_period,start_date,end_date,is_rerun,source_cid,source_path) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("优叶", 715315, "帐幕下的酣梦", 729250, "26.11.13-26.12.04", "2026-11-13", "2026-12-04", 0, 712509, "/1"),
        )
        conn.commit()
    finally:
        conn.close()

    what_rag.clear_runtime_caches()
    ro = what_db.open_db(str(db_path), readonly=True)
    try:
        yield ro
    finally:
        ro.close()
        what_rag.clear_runtime_caches()


_NOW = datetime(2026, 11, 25, 13, 0, 0, tzinfo=timezone.utc)


def _ask_with_parity(conn: sqlite3.Connection, query: str) -> what_rag.QueryReport:
    """断言预检与正式查库 100% 一致，且确定性问题零 embedding 需求。"""
    pre_report, need_vec = what_rag.needs_semantic_search(conn, query, now=_NOW)
    assert need_vec is False, f"预期确定性命中但落入向量检索: {query!r}"
    assert pre_report is not None
    full_report = what_rag.query_text(conn, query, now=_NOW)
    assert pre_report.status == full_report.status, (query, pre_report.status, full_report.status)
    assert pre_report.content == full_report.content, (query, pre_report.content, full_report.content)
    assert pre_report.urls == full_report.urls, (query, pre_report.urls, full_report.urls)
    assert pre_report.matched_cids == full_report.matched_cids, (query, pre_report.matched_cids, full_report.matched_cids)
    return full_report


# ---------------------------------------------------------------- 1. C5 prepare_query 与 A8 跨度识别


class TestPrepareQueryC5:
    def test_multi_position_and_nested_item_traveler_spans(self, wp9_db: sqlite3.Connection) -> None:
        conn_cfg = what_cards.load_connections(_ROOT / "assets" / "what_connections.json")

        p1 = what_rag.prepare_query(
            wp9_db, "送乙叶纳凉风轮能解锁心钥吗？加多少默契？", connections=conn_cfg
        )
        assert [(sp.kind, sp.canonical_name) for sp in p1.entity_spans] == [
            ("traveler", "乙叶"),
            ("item", "纳凉风轮"),
        ]
        assert all(isinstance(sp, what_rag.EntitySpan) and sp.explicit for sp in p1.entity_spans)
        assert p1.entity_spans[0].start < p1.entity_spans[0].end <= p1.entity_spans[1].start < p1.entity_spans[1].end
        assert p1.asks_gift and p1.asks_heart_key

        # 「乙叶的心钥」保留 item 且允许内嵌 traveler「乙叶」，fields_by_kind 严格按类型隔离
        p2 = what_rag.prepare_query(
            wp9_db, "抽到重复乙叶给什么？怎么开2星魂？乙叶的心钥风味文本是什么？", connections=conn_cfg
        )
        kinds_names = {(sp.kind, sp.canonical_name) for sp in p2.entity_spans}
        assert ("item", "乙叶的心钥") in kinds_names
        assert ("traveler", "乙叶") in kinds_names
        assert p2.talent_ordinals == (2,)
        assert "item.literary" in p2.fields_by_kind["item"]
        assert "item.literary" not in p2.fields_by_kind["traveler"]

    def test_protected_spans_note_item_and_glossary_expansion(self, wp9_db: sqlite3.Connection) -> None:
        conn_cfg = what_cards.load_connections(_ROOT / "assets" / "what_connections.json")

        # 后台旧帽受跨度保护，「后台」不误触发援护技
        p_hat = what_rag.prepare_query(wp9_db, "后台旧帽有什么用？风味文本是什么？", connections=conn_cfg)
        assert [(sp.kind, sp.canonical_name) for sp in p_hat.entity_spans] == [("item", "后台旧帽")]
        assert p_hat.fields_by_kind["item"] == ("item.desc", "item.literary")
        assert "traveler.ability.support" not in p_hat.fields

        # 体力之音受音符跨度保护，不被扩写成「干劲」
        expanded_note = what_rag._expand_rag_query("《浮光掠影》体力之音30级", conn_cfg)
        assert expanded_note == "《浮光掠影》体力之音30级"

        # analogy_only（圣遗物）不强扩成纹章或秘纹
        assert what_rag._expand_rag_query("圣遗物怎么刷", conn_cfg) == "圣遗物怎么刷"

        # exact 术语按 ASCII 词界扩写
        assert what_rag._expand_rag_query("优叶Q技能和Rei", conn_cfg) == "优叶Q技能和Rei 绝招"

        # 「潜能/潜」不再污染天赋正则
        assert what_rag._detect_talent_ordinals("乙叶第一个潜能算核心还是稀有？") is None
        assert what_rag._detect_talent_ordinals("乙叶第一个潜能和2星魂") == [2]


# ---------------------------------------------------------------- 2. Q01–Q05 / Q16–Q19 心钥、心链、礼物、形态与专武二跳


class TestRound2TopicsAndTwoHop:
    def test_q01_yiye_pinwheel_bond_preference_and_no_heart_key_from_gift(self, wp9_db: sqlite3.Connection) -> None:
        r = _ask_with_parity(wp9_db, "送乙叶纳凉风轮能解锁心钥吗？加多少默契？")
        assert r.status == "ok"
        assert "500 点默契" in r.content
        assert "未标注" in r.content and "不能送" not in r.content
        assert "送礼不会获得" in r.content
        assert "product_confirmed" in r.content
        assert "https://www.xtlrwiki.cc/index.php?oldid=14002" in r.urls
        assert "https://www.gamekee.com/stellasora/702557.html" in r.urls

    def test_q02_heart_key_vs_heart_link_dual_source_dedup_and_heart_library_boundary(self, wp9_db: sqlite3.Connection) -> None:
        r = _ask_with_parity(wp9_db, "乙叶的心钥文本和心链有什么区别？HeartLibrary 能用来送礼吗？")
        assert r.status == "ok"
        # 同文只展示一份正文，但保留 xtlrwiki 道具页与 GameKee 726575 双出处
        assert r.content.count(_YIYE_HEART_KEY_FLAVOR) == 1
        assert "https://www.gamekee.com/stellasora/726575.html" in r.urls
        assert "https://www.xtlrwiki.cc/index.php?oldid=14008" in r.urls
        assert "https://www.gamekee.com/stellasora/702541.html" in r.urls
        assert "不能替代游戏内送礼" in r.content
        assert "product_confirmed" in r.content

    def test_q03_q04_q16_chensha_morphs_honey_pot_and_default_demon_queen(self, wp9_db: sqlite3.Connection) -> None:
        r_bare = _ask_with_parity(wp9_db, "尘沙喜欢什么礼物？")
        assert r_bare.status == "ok"
        assert "尘沙喜欢燃情蜜罐" in r_bare.content
        assert "尘沙(源初)喜欢燃情蜜罐、清雅茶盏" in r_bare.content
        assert "https://www.xtlrwiki.cc/index.php?oldid=13003" in r_bare.urls
        assert "https://www.xtlrwiki.cc/index.php?oldid=13004" in r_bare.urls

        r_pot = _ask_with_parity(wp9_db, "燃情蜜罐谁喜欢，送了能加多少默契？")
        assert r_pot.status == "ok"
        assert "尘沙和尘沙(源初)都喜欢燃情蜜罐" in r_pot.content
        assert "2000 点默契" in r_pot.content

        r_elena_gift = _ask_with_parity(wp9_db, "艾琳娜喜欢什么礼物？")
        assert r_elena_gift.status == "ok"
        assert "尘沙(源初)" in r_elena_gift.content
        assert "13003" not in r_elena_gift.content

        r_elena_atk = _ask_with_parity(wp9_db, "艾琳娜90级攻击力多少？")
        assert r_elena_atk.status == "ok"
        assert "6966" in r_elena_atk.content
        assert "6200" not in r_elena_atk.content

        r_demon = _ask_with_parity(wp9_db, "魔王立绘有多少张？")
        assert r_demon.status == "ok"
        assert "https://www.gamekee.com/stellasora/715262.html" in r_demon.urls

    def test_q05_q27_weilu_pool_pair_two_hop_vs_npc_art_and_pool_tense(self, wp9_db: sqlite3.Connection) -> None:
        # 卡池专武不得被「卡池」误切进当期卡池（优叶），必须从 NPC 715279 转至 713800 再二跳 713854
        r_bare = _ask_with_parity(wp9_db, "薇洛的卡池专武是什么？主位6级效果是多少？")
        assert r_bare.status == "ok"
        assert "薇洛(盛夏)" in r_bare.content
        assert "浮光掠影" in r_bare.content
        assert "40%" in r_bare.content and "30%" in r_bare.content
        assert "712509.html" in r_bare.content
        assert "713854.html" in r_bare.content
        assert "帐幕下的酣梦" not in r_bare.content

        r_summer = _ask_with_parity(wp9_db, "薇洛(盛夏)的专武辅位8级和90级攻击力是多少？")
        assert r_summer.status == "ok"
        assert "Lv.8 辅位效果《幸运之音》" in r_summer.content and "4个" in r_summer.content
        assert "Lv.8 辅位效果《水之音》" in r_summer.content and "10个" in r_summer.content
        assert "981" in r_summer.content

        # NPC 立绘保留 715279
        r_npc_art = _ask_with_parity(wp9_db, "薇洛的立绘有多少张？")
        assert r_npc_art.status == "ok"
        assert "https://www.gamekee.com/stellasora/715279.html" in r_npc_art.urls
        assert "https://www.gamekee.com/stellasora/713800.html" not in r_npc_art.urls

        # 当期与未来卡池时态护栏仍有效
        r_cur = _ask_with_parity(wp9_db, "现在是什么卡池？")
        assert r_cur.status == "ok" and "优叶" in r_cur.content and "帐幕下的酣梦" in r_cur.content
        r_fut = _ask_with_parity(wp9_db, "下个卡池是谁？")
        assert r_fut.status == "not_available" and "优叶" not in r_fut.content

    def test_q17_repeat_pull_heart_key_and_second_talent(self, wp9_db: sqlite3.Connection) -> None:
        r = _ask_with_parity(wp9_db, "抽到重复乙叶给什么？怎么开2星魂？乙叶的心钥风味文本是什么？")
        assert r.status == "ok"
        assert "乙叶 第2天赋「乙叶二星魂实名」" in r.content
        assert "24%" in r.content
        assert "第1天赋" not in r.content
        assert "暂未收录天赋" not in r.content
        assert _YIYE_HEART_KEY_FLAVOR in r.content
        assert "https://www.gamekee.com/stellasora/726575.html" in r.urls
        assert "https://www.xtlrwiki.cc/index.php?oldid=14008" in r.urls
        assert "未标注单次重复抽取获得心钥的把数" in r.content

    def test_q18_q19_heart_link_boundary_ambiguous_dating_and_sweet_invitation_sigil(self, wp9_db: sqlite3.Connection) -> None:
        # Q18：心链系统操作 vs HeartLibrary 边界
        r_hl_op = _ask_with_parity(wp9_db, "心链能送礼和邀约吗？HeartLibrary 能代替吗？")
        assert r_hl_op.status == "ok"
        assert "不能替代游戏内送礼" in r_hl_op.content
        assert "https://www.gamekee.com/stellasora/702541.html" in r_hl_op.urls

        r_hl_arc = _ask_with_parity(wp9_db, "HeartLibrary 在哪看心链对话记录导出？")
        assert r_hl_arc.status == "ok"
        assert "https://www.gamekee.com/stellasora/702541.html" in r_hl_arc.urls
        assert "不能替代游戏内送礼" in r_hl_arc.content

        # Q19a：含糊约会/邀约剧情先澄清
        r_date = _ask_with_parity(wp9_db, "乙叶的约会剧情去哪看？属于心链还是限时活动？")
        assert r_date.status == "clarify"
        assert "不收录" in r_date.content
        assert "HeartLibrary" in r_date.content

        # Q19b：具名秘纹《甜蜜邀约》绝不被「邀约」截成心链
        r_sig = _ask_with_parity(wp9_db, "《甜蜜邀约》主位效果是什么？")
        assert r_sig.status == "ok"
        assert "甜蜜邀约" in r_sig.content
        assert "20%" in r_sig.content
        assert r_sig.urls == ["https://www.gamekee.com/stellasora/713178.html"]
        assert "HeartLibrary" not in r_sig.content

        # Q19c：含「心链约会活动」对比问句，不得被 asks_dating_ambiguous 抢先截成 clarify
        p_cmp = what_rag.prepare_query(wp9_db, "甜蜜邀约是心链约会活动，还是秘纹？")
        assert p_cmp.asks_dating_ambiguous is False
        assert any(sp.kind == "sigil" and sp.canonical_name == "甜蜜邀约" for sp in p_cmp.entity_spans)
        r_cmp = _ask_with_parity(wp9_db, "甜蜜邀约是心链约会活动，还是秘纹？")
        assert r_cmp.status == "ok"
        assert "https://www.gamekee.com/stellasora/713178.html" in r_cmp.urls
        assert "713178.html" in r_cmp.content
        assert "秘纹" in r_cmp.content
        assert "非角色心链约会" in r_cmp.content
        assert "HeartLibrary" in r_cmp.content and "product_confirmed" in r_cmp.content
        assert "不收录" not in r_cmp.content


# ---------------------------------------------------------------- 3. Q08–Q15 面板、技能、潜能、道具与泛材料


class TestRound2StatsAbilitiesPotentialsItems:
    def test_q08_fuguang_panel_90_all_stats_no_raw_key_leak(self, wp9_db: sqlite3.Connection) -> None:
        r = _ask_with_parity(wp9_db, "《浮光掠影》90级面板数值是多少？")
        assert r.status == "ok"
        assert "981" in r.content
        assert "11730" in r.content
        assert "35%" in r.content and "普攻伤害" in r.content
        assert "24%" in r.content and "技能伤害" in r.content
        assert "30%" in r.content and "绝招伤害" in r.content
        assert "stat.hp" not in r.content and "stat.attack" not in r.content
        assert r.urls == ["https://www.gamekee.com/stellasora/713854.html"]

    def test_q09_q10_youye_abilities_and_ascii_boundary(self, wp9_db: sqlite3.Connection) -> None:
        r_ult = _ask_with_parity(wp9_db, "优叶大招和Q、R是多少？")
        assert r_ult.status == "ok"
        assert "绝招" in r_ult.content and "每3秒造成270%" in r_ult.content

        r_e = _ask_with_parity(wp9_db, "优叶战技和E倍率是多少？")
        assert r_e.status == "ok"
        assert "主控技" in r_e.content and "320%" in r_e.content
        assert "援护技" in r_e.content and "210%" in r_e.content

        r_na = _ask_with_parity(wp9_db, "优叶平A三段多少？")
        assert r_na.status == "ok"
        assert "普攻" in r_na.content and "185%" in r_na.content
        assert "295%" not in r_na.content

        # 拉丁名字里的 Q/R/E 不触发按键别名
        p_latin = what_rag.prepare_query(wp9_db, "优叶的Rei和Que和Q08攻击力是多少？")
        assert p_latin.fields == ("stat.attack",)

    def test_q11_yiye_first_potential_vs_second_star_soul(self, wp9_db: sqlite3.Connection) -> None:
        r = _ask_with_parity(wp9_db, "乙叶第一个潜能算核心还是稀有？和2星魂是同一个东西吗？")
        assert r.status == "ok"
        assert "核心潜能" in r.content and "风鸣初绽" in r.content
        assert "主控流派 1" in r.content
        assert "按图鉴收录顺序，不承诺游戏内 UI 顺序" in r.content
        assert "乙叶 第2天赋「乙叶二星魂实名」" in r.content
        assert "乙叶第二天赋风伤提升24%" in r.content
        assert "第1天赋" not in r.content
        assert "乙叶初阶" not in r.content
        assert "乙叶第一天赋效果" not in r.content
        assert "- 乙叶 天赋：" not in r.content
        assert "不是同一个东西" in r.content

        # 指定「乙叶2星魂效果是什么？」只出第 2 天赋，绝不泄露第 1 天赋或全量重复行
        r_2 = _ask_with_parity(wp9_db, "乙叶2星魂效果是什么？")
        assert r_2.status == "ok"
        assert "乙叶 第2天赋「乙叶二星魂实名」" in r_2.content
        assert "第1天赋" not in r_2.content
        assert "乙叶初阶" not in r_2.content
        assert "乙叶第一天赋效果" not in r_2.content
        assert "- 乙叶 天赋：" not in r_2.content

        # 泛问「优叶星魂效果 / 优叶命座效果」只输出一次（绝不第1段+第6段重复两遍）
        for q_all in ("优叶星魂效果", "优叶命座效果"):
            r_all = _ask_with_parity(wp9_db, q_all)
            assert r_all.status == "ok", q_all
            assert r_all.content.count("第一天赋名") == 1, (q_all, r_all.content)
            assert r_all.content.count("第二天赋名") == 1, (q_all, r_all.content)
            assert "- 优叶 天赋：" not in r_all.content, (q_all, r_all.content)

    def test_q12_q13_q14_q15_items_and_material_tables(self, wp9_db: sqlite3.Connection) -> None:
        # Q12：罐装干劲汽水直查，不混入瓶装 60 点
        r_can = _ask_with_parity(wp9_db, "罐装干劲汽水能回多少体力？风味文案是什么？")
        assert r_can.status == "ok"
        assert "30点干劲" in r_can.content
        assert "嘶嘶作响的气泡" in r_can.content
        assert "60点干劲" not in r_can.content and "瓶装干劲汽水" not in r_can.content

        # Q13：原石 -> 星之砂
        r_ys = _ask_with_parity(wp9_db, "原石是什么？")
        assert r_ys.status == "ok"
        assert "星之砂" in r_ys.content
        assert "抽卡的核心货币" in r_ys.content

        # Q14：后台旧帽直查，不被 char_materials 与「后台」截胡
        r_hat = _ask_with_parity(wp9_db, "后台旧帽有什么用？风味文本是什么？属于角色突破材料吗？")
        assert r_hat.status == "ok"
        assert "可用于角色突破" in r_hat.content
        assert "排练场的灰尘" in r_hat.content
        assert "725257.html" not in r_hat.urls
        assert "援护技" not in r_hat.content

        # Q15：纯泛材料表仍走 725257 / 726203
        r_char_mat = _ask_with_parity(wp9_db, "角色突破材料表在哪看？")
        assert r_char_mat.status == "ok" and "https://www.gamekee.com/stellasora/725257.html" in r_char_mat.urls
        r_sig_mat = _ask_with_parity(wp9_db, "秘纹升阶材料表在哪看？")
        assert r_sig_mat.status == "ok" and "https://www.gamekee.com/stellasora/726203.html" in r_sig_mat.urls

    def test_unreliable_potential_order_refuses_guessing(self, tmp_path: Path) -> None:
        db_path = tmp_path / "unreliable_pot.sqlite3"
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        what_db.create_schema(conn)
        conn.execute(
            "INSERT INTO article(content_id,source,source_ns,source_key,title,availability,source_url,entity_kind,entity_name,entity_name_src,raw_sha256) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (39000003999, "xtlrwiki", "3000", "3000:3999", "旅人详情:测试旅人", "ok", "https://www.xtlrwiki.cc/index.php?oldid=9999", "traveler", "测试旅人", "wiki_page", "0" * 64),
        )
        conn.execute(
            "INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,entry_id,source_path) VALUES(1,'traveler:3999','traveler','测试旅人',39000003999,NULL,'/')"
        )
        conn.execute(
            "INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES('测试旅人','测试旅人',1,'canonical','global')"
        )
        for idx, pname in enumerate(("无序潜能甲", "无序潜能乙"), start=1):
            conn.execute(
                "INSERT INTO fact(entity_id,content_id,source,field_key,qualifier,ordinal,source_path,value_text,extra_json) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    1,
                    39000003999,
                    "xtlrwiki",
                    "traveler.potential",
                    f"potential:主控/流派/{pname};level:6",
                    1,
                    "/unindexed",
                    f"{pname}内容",
                    json.dumps({"tag": "核心潜能", "name": pname, "order_reliable": False}, ensure_ascii=False),
                ),
            )
        conn.commit()
        conn.close()

        what_rag.clear_runtime_caches()
        ro = what_db.open_db(str(db_path), readonly=True)
        try:
            r = _ask_with_parity(ro, "测试旅人第1个潜能是什么？")
            assert r.status == "not_found"
            assert "无法按可靠图鉴顺序定位" in r.content
            assert "无序潜能甲" not in r.content
        finally:
            ro.close()
            what_rag.clear_runtime_caches()


# ---------------------------------------------------------------- 4. Q06–Q07 / Q20–Q26 第一轮核心回归 + 硬护栏 + RAG


class TestRound1ParityAndGuardrails:
    def test_q06_q07_q20_to_q26_deterministic_and_zero_embed(self, wp9_db: sqlite3.Connection) -> None:
        # Q20
        r20 = _ask_with_parity(wp9_db, "《浮光掠影》6级主位效果是多少？")
        assert "40%" in r20.content and "30%" in r20.content
        # Q21 / Q26
        r21 = _ask_with_parity(wp9_db, "《浮光掠影》辅位8级给多少幸运之音、水之音？")
        assert "幸运之音4个" in r21.content and "水之音10个" in r21.content
        r26 = _ask_with_parity(wp9_db, "《浮光掠影》辅位效果是什么？")
        assert "Lv.0" in r26.content and "幸运之音2个" in r26.content and "水之音4个" in r26.content
        # Q22 / Q23
        r22 = _ask_with_parity(wp9_db, "《浮光掠影》90级攻击力多少？")
        assert "981" in r22.content
        r23 = _ask_with_parity(wp9_db, "《浮光掠影》27级攻击力多少？")
        assert r23.status == "not_found" and "不换邻档" in r23.content and "981" not in r23.content
        # Q24
        r24 = _ask_with_parity(wp9_db, "《帐幕下的酣梦》6级主位效果与5级协奏效果各多少？")
        assert "55%" in r24.content and "Lv.5 协奏效果《觅迹之击》" in r24.content and "Lv.5 协奏效果《巡途之击》" in r24.content
        # Q06 / Q07
        r06 = _ask_with_parity(wp9_db, "《浮光掠影》强攻之音30级、水之音30级、幸运之音30级，协奏能开几档？")
        assert "Lv.2 协奏效果《碧海回音》（已满足激活条件）" in r06.content
        assert "Lv.2 协奏效果《白沙映日》（已满足激活条件）" in r06.content
        r07 = _ask_with_parity(wp9_db, "《浮光掠影》协奏满叠是什么效果？")
        assert "Lv.5 协奏效果《碧海回音》" in r07.content and "强攻之音≥Lv.70" in r07.content
        assert "Lv.5 协奏效果《白沙映日》" in r07.content and "强攻之音≥Lv.75" in r07.content
        assert "已激活" not in r07.content
        # Q25 & 无面板 710004
        r25 = _ask_with_parity(wp9_db, "翠煌之刃秘纹满级主位特效多少？")
        assert r25.status == "ok" and "45%" in r25.content and r25.urls == ["https://www.gamekee.com/stellasora/708469.html"]
        r_nopanel = _ask_with_parity(wp9_db, "《诅咒爱河》90级面板数值是多少？")
        assert r_nopanel.status == "not_found" and r_nopanel.urls == ["https://www.gamekee.com/stellasora/710004.html"]

    def test_guardrails_and_open_rag_needs_semantic_search(self, wp9_db: sqlite3.Connection) -> None:
        r_excl = _ask_with_parity(wp9_db, "翠煌之刃太难打了吧~")
        assert r_excl.status == "no_request"

        r_code = _ask_with_parity(wp9_db, "队伍码在哪领")
        assert r_code.status == "not_available"

        pre, need_vec = what_rag.needs_semantic_search(wp9_db, "新手怎么玩开荒攻略", now=_NOW)
        assert pre is None and need_vec is True
        r_rag = what_rag.query_text(wp9_db, "新手怎么玩开荒攻略", now=_NOW)
        assert r_rag.status == "ok" and "https://www.gamekee.com/stellasora/705622.html" in r_rag.urls
