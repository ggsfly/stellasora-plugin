# -*- coding: utf-8 -*-
"""WP10 端到端合成全量验收：合并 C1–C6 契约与冻结验收矩阵（Q01–Q27 及负例）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import asyncio
import hashlib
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
import what_embed  # noqa: E402
import what_library  # noqa: E402
import what_offline  # noqa: E402
import what_parse  # noqa: E402
import what_query  # noqa: E402
import what_rag  # noqa: E402
import what_replay_161  # noqa: E402
import what_sigil_contract as C  # noqa: E402
import what_source_policy  # noqa: E402


# ---------------------------------------------------------------- 合成双源快照构造


_E2E_NOW = datetime(2026, 11, 25, 13, 0, 0, tzinfo=timezone.utc)
_YIYE_HEART_KEY_TEXT = "擦肩而过时，未曾察觉熟悉的气息。她亲手埋葬了旧日的自己。"


def _para(text: str = "", *, bold: bool = False) -> Dict[str, Any]:
    leaf: Dict[str, Any] = {"text": text}
    if bold:
        leaf["bold"] = True
    return {"type": "paragraph", "children": [leaf]}


def _editor(paras: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    return {"type": "simpleEditor", "data": list(paras)}


def _build_leveled_paras(
    tiers: Sequence[Tuple[int, Sequence[str], Sequence[str]]],
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for idx, (lv, body_lines, cond_lines) in enumerate(tiers):
        if idx > 0:
            out.append(_para(""))
        out.append(_para(f"Lv{lv}", bold=True))
        for line in body_lines:
            out.append(_para(line))
        if cond_lines:
            out.append(_para("激活条件：", bold=True))
            for cline in cond_lines:
                out.append(_para(cline))
    return out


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


def _tab_art_block(groups: Sequence[Tuple[str, Sequence[str]]]) -> Dict[str, Any]:
    return {
        "type": "illustrated-book",
        "data": [
            {
                "type": "tab-info",
                "data": {
                    "title": "立绘",
                    "tabList": [
                        {"title": gname, "type": "image", "content": list(urls)}
                        for gname, urls in groups
                    ],
                },
            }
        ],
        "children": [{"text": ""}],
    }


def _table_cell(paras: Sequence[str]) -> Dict[str, Any]:
    return {"type": "table-cell", "children": [_para(p) for p in paras]}


def _table_block(headers: Sequence[str], body_rows: Sequence[Sequence[Sequence[str]]]) -> Dict[str, Any]:
    rows = [
        {"type": "table-row", "children": [_table_cell([h]) for h in headers]},
        *(
            {"type": "table-row", "children": [_table_cell(cell_paras) for cell_paras in row]}
            for row in body_rows
        ),
    ]
    return {"type": "table", "children": rows}


def _fuguang_blocks() -> List[Dict[str, Any]]:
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
            [f"强攻之音≥Lv.{10 + 15 * (lv - 1)}", f"水之音≥Lv.{10 + 15 * (lv - 1)}"],
        )
        for lv in range(1, 6)
    ]
    sec2_tiers = [
        (
            lv,
            [
                f"「潮絮」获得额外效果：每层使自身水系伤害提升{2 * lv}%，"
                f"水系辅助角色攻击力每层额外提升{2 * lv}%。"
                + (
                    f"水系辅助角色施放绝招后，附带的每层「潮絮」为自身获得最大能量的{1.5 * lv:g}%的能量，"
                    f"最多获得{5 + 15 * lv if lv <= 2 else (40 + 15 * (lv - 2))}点。"
                )
            ],
            [f"强攻之音≥Lv.{15 * lv}", f"幸运之音≥Lv.{15 * lv}", f"水之音≥Lv.{15 * lv}"],
        )
        for lv in range(1, 6)
    ]
    luck_counts = [2, 2, 2, 3, 3, 3, 4, 4, 4]
    water_counts = [4, 5, 6, 6, 7, 8, 8, 9, 10]
    sub1_tiers = [(lv, [f"进入星塔时，获得幸运之音{luck_counts[lv]}个，每个提升0.1%暴击率。"], []) for lv in range(9)]
    sub2_tiers = [(lv, [f"进入星塔时，获得水之音{water_counts[lv]}个，每个提升0.3%水系伤害。"], []) for lv in range(9)]
    panel_rows: List[Tuple[int, Sequence[Tuple[str, str]]]] = [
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
    return [
        _fight_block(panel_rows),
        _skill_block(
            "主位效果",
            [
                _skill_entry(name="浮光掠影", key="k_fg_main", more_paras=_build_leveled_paras(main_tiers)),
                _skill_entry(name="碧海回音", key="k_fg_sec1", more_paras=_build_leveled_paras(sec1_tiers)),
                _skill_entry(name="白沙映日", key="k_fg_sec2", more_paras=_build_leveled_paras(sec2_tiers)),
            ],
        ),
        _skill_block(
            "辅位效果",
            [
                _skill_entry(name="幸运之音", key="k_fg_sub1", more_paras=_build_leveled_paras(sub1_tiers)),
                _skill_entry(name="水之音", key="k_fg_sub2", more_paras=_build_leveled_paras(sub2_tiers)),
            ],
        ),
    ]


def _zhangmu_blocks() -> List[Dict[str, Any]]:
    main_tiers = [
        (
            lv,
            [
                f"队伍内地系角色印记伤害提升{30 + 6 * (lv - 1)}%。"
                f"地系均衡角色造成伤害时，附加「定标」使目标受到地系技能伤害提升{10 + 2 * (lv - 1)}%，"
                f"普攻伤害提升{15 + 3 * (lv - 1)}%。"
            ],
            [],
        )
        for lv in range(1, 7)
    ]
    sec1_tiers = [
        (
            lv,
            [f"全队地系伤害提升{4 * lv}%，队伍内地系角色对附带「定标」目标普攻和技能伤害提升{10 * lv}%。"],
            [f"技巧之音≥Lv.{10 + 15 * (lv - 1)}", f"地之音≥Lv.{10 + 15 * (lv - 1)}"],
        )
        for lv in range(1, 6)
    ]
    sec2_tiers = [
        (
            lv,
            [f"援护角色普攻后地系普攻伤害提升{2 * lv}%，地系主控角色技能伤害提升{5 * lv}%。"],
            [f"幸运之音≥Lv.{15 * lv}", f"技巧之音≥Lv.{15 * lv}", f"地之音≥Lv.{15 * lv}"],
        )
        for lv in range(1, 6)
    ]
    sub_tiers = [(lv, [f"进入星塔时，获得地之音{lv + 2}个，每个提升0.3%地系伤害。"], []) for lv in range(9)]
    return [
        _fight_block([(1, [("攻击", "120"), ("生命", "1400")]), (90, [("攻击", "950"), ("生命", "11000")])]),
        _skill_block(
            "主位效果",
            [
                _skill_entry(name="帐幕下的酣梦", key="k_zm_main", more_paras=_build_leveled_paras(main_tiers)),
                _skill_entry(name="觅迹之击", key="k_zm_sec1", more_paras=_build_leveled_paras(sec1_tiers)),
                _skill_entry(name="破浪远航", key="k_zm_sec2", more_paras=_build_leveled_paras(sec2_tiers)),
            ],
        ),
        _skill_block(
            "辅位效果",
            [_skill_entry(name="地之音", key="k_zm_sub", more_paras=_build_leveled_paras(sub_tiers))],
        ),
    ]


def _zuzhou_blocks() -> List[Dict[str, Any]]:
    main_tiers = [(lv, [f"全队暗系伤害提升{10 + 2 * lv}%。"], []) for lv in range(1, 7)]
    sub_tiers = [(lv, [f"进入星塔时，获得暗之音{lv + 1}个。"], []) for lv in range(9)]
    return [
        _skill_block("主位效果", [_skill_entry(name="诅咒爱河", key="k_zz_m", more_paras=_build_leveled_paras(main_tiers))]),
        _skill_block("辅位效果", [_skill_entry(name="暗之音", key="k_zz_s", more_paras=_build_leveled_paras(sub_tiers))]),
    ]


def _sweet_invitation_blocks() -> List[Dict[str, Any]]:
    main_tiers = [(lv, [f"队伍中暗系角色的绝招伤害提升{12 + 4 * lv}%。战斗开始时，回复15点能量。"], []) for lv in range(1, 7)]
    sec_tiers = [
        (lv, [f"任意暗系角色施放绝招时，攻击力提升{1.8 * lv:.1f}%。"], [f"暴发之音≥Lv.{10 * lv}", f"绝招之音≥Lv.{10 * lv}"])
        for lv in range(1, 6)
    ]
    sub_tiers = [(lv, [f"进入星塔时，获得暗之音{lv + 2}个，每个提升0.3%暗系伤害。"], []) for lv in range(9)]
    return [
        _fight_block([(1, [("攻击", "110")]), (90, [("攻击", "900")])]),
        _skill_block(
            "主位效果",
            [
                _skill_entry(name="诱惑之蜜", key="k_si_m", more_paras=_build_leveled_paras(main_tiers)),
                _skill_entry(name="魔境", key="k_si_sec", more_paras=_build_leveled_paras(sec_tiers)),
            ],
        ),
        _skill_block("辅位效果", [_skill_entry(name="暗之音", key="k_si_s", more_paras=_build_leveled_paras(sub_tiers))]),
    ]


def _write_synthetic_snapshots(tmp_path: Path) -> Tuple[Path, Path]:
    """在 tmp_path 下构造自包含的 GameKee 快照 + 两族 xtlrwiki 快照（3000/3004）。"""
    gk_root = tmp_path / "gk_snapshot"
    (gk_root / "raw" / "list").mkdir(parents=True)
    (gk_root / "raw" / "detail").mkdir(parents=True)

    gk_entries_spec: List[Tuple[int, str, str, int, List[Dict[str, Any]]]] = [
        (713854, "浮光掠影", "/秘纹图鉴/浮光掠影", 4, _fuguang_blocks()),
        (729250, "帐幕下的酣梦", "/秘纹图鉴/帐幕下的酣梦", 4, _zhangmu_blocks()),
        (710004, "诅咒爱河", "/秘纹图鉴/诅咒爱河", 4, _zuzhou_blocks()),
        (713178, "甜蜜邀约", "/秘纹图鉴/甜蜜邀约", 4, _sweet_invitation_blocks()),
        (
            711586,
            "翠煌之刃",
            "/怪物图鉴/翠煌之刃",
            3,
            [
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
        ),
        (
            715279,
            "薇洛",
            "/NPC/卫星图鉴/薇洛",
            2,
            [_tab_art_block([("默认", ["//cdnimg-v2.gamekee.com/npc_weilu_1.png", "//cdnimg-v2.gamekee.com/npc_weilu_2.png"])])],
        ),
        (
            713800,
            "薇洛(盛夏)",
            "/旅人图鉴/薇洛(盛夏)",
            1,
            [_tab_art_block([("盛夏", ["//cdnimg-v2.gamekee.com/summer_weilu_1.png"])])],
        ),
        (715315, "优叶", "/旅人图鉴/优叶", 1, [_para("优叶旅人图鉴页。")]),
        (702557, "乙叶", "/旅人图鉴/乙叶", 1, [_para("乙叶旅人图鉴页。")]),
        (700279, "尘沙", "/旅人图鉴/尘沙", 1, [_para("尘沙旅人图鉴页。")]),
        (728992, "尘沙(源初)", "/旅人图鉴/尘沙(源初)", 1, [_para("尘沙(源初)旅人图鉴页。")]),
        (
            715262,
            "魔王(女)",
            "/NPC/卫星图鉴/魔王(女)",
            2,
            [
                _tab_art_block(
                    [
                        ("默认", ["//cdnimg-v2.gamekee.com/fq_1.png", "//cdnimg-v2.gamekee.com/fq_2.png"]),
                        ("泳装", ["//cdnimg-v2.gamekee.com/fq_swim.png"]),
                    ]
                )
            ],
        ),
        (715266, "魔王(男)", "/NPC/卫星图鉴/魔王(男)", 2, [_para("魔王(男)档案页。")]),
        (
            712509,
            "角色卡池一览",
            "/攻略区/角色卡池一览",
            2,
            [
                _para("2026年"),
                _table_block(
                    ["卡池图", "旅人 / 秘纹名", "卡池时间"],
                    [
                        [["图"], ["优叶", "帐幕下的酣梦"], ["26.11.13-26.12.04"]],
                        [["图"], ["薇洛(盛夏)", "浮光掠影"], ["26.7.21-26.8.11"]],
                    ],
                ),
            ],
        ),
        (727328, "各角色配音人员表", "/攻略区/各角色配音人员表", 2, [_para("各角色配音人员表")]),
        (725257, "角色养成材料类型表", "/攻略区/角色养成材料类型表", 2, [_para("角色养成材料类型表")]),
        (726203, "秘纹养成材料类型表", "/攻略区/秘纹养成材料类型表", 2, [_para("秘纹养成材料类型表")]),
        (
            726575,
            "各角色心钥文本整理",
            "/攻略区/各角色心钥文本整理",
            2,
            [_para("乙叶", bold=True), _para(_YIYE_HEART_KEY_TEXT)],
        ),
        (
            702541,
            "HeartLibrary",
            "/外部工具/HeartLibrary",
            2,
            [
                _para("第三方心链对话整理与导出站。"),
                {
                    "type": "paragraph",
                    "children": [
                        {
                            "type": "link",
                            "url": "https://stella-sora.github.io/heartlibrary/",
                            "children": [{"text": "HeartLibrary 在线地址"}],
                        }
                    ],
                },
            ],
        ),
        (728768, "诺瓦剧情手记: 剧情顺序整理", "/外部工具/诺瓦剧情手记", 2, [_para("剧情顺序整理")]),
        (723255, "星塔旅人剧情档案站", "/外部工具/星塔旅人剧情档案站", 2, [_para("剧情文本档案")]),
        (705622, "新手开荒攻略", "/攻略区/新手开荒攻略", 2, [_para("开荒阶段优先培养主力输出与配套秘纹。")]),
    ]

    tree_nodes: List[Dict[str, Any]] = []
    list_rows: List[Dict[str, Any]] = []
    for idx, (cid, title, tree_path, obj_type, blocks) in enumerate(gk_entries_spec):
        parent_sec = tree_path.strip("/").split("/")[0]
        tree_nodes.append(
            {
                "id": 2000 + idx,
                "name": parent_sec,
                "type": 1,
                "child": [
                    {
                        "id": 3000 + idx,
                        "name": title,
                        "pid": 2000 + idx,
                        "content_id": cid,
                        "type": 1,
                        "child": None,
                    }
                ],
            }
        )
        list_rows.append({"id": cid, "title": title, "type": obj_type, "entry_id": 3000 + idx, "updated_at": 1795000000})
        detail = {
            "code": 0,
            "msg": "成功",
            "data": {
                "id": cid,
                "content_id": cid,
                "type": obj_type,
                "title": title,
                "image_num": 0,
                "word_count": 200,
                "updated_at": 1795000000,
                "content_json": json.dumps(blocks, ensure_ascii=False),
            },
        }
        (gk_root / "raw" / "detail" / f"{cid}.json").write_text(
            json.dumps(detail, ensure_ascii=False), encoding="utf-8"
        )

    (gk_root / "raw" / "tree.json").write_text(
        json.dumps({"code": 0, "data": tree_nodes}, ensure_ascii=False), encoding="utf-8"
    )
    (gk_root / "raw" / "list" / "page_001.json").write_text(
        json.dumps({"code": 0, "data": list_rows}, ensure_ascii=False), encoding="utf-8"
    )
    (gk_root / "manifest.json").write_text(
        json.dumps({"targets": [cid for cid, *_ in gk_entries_spec]}, ensure_ascii=False),
        encoding="utf-8",
    )

    wiki_root = tmp_path / "wiki_snapshot"

    def _trav_doc(
        *,
        gid: str,
        name: str,
        atk90: int,
        abilities: Sequence[Dict[str, Any]] = (),
        potentials: Sequence[Dict[str, Any]] = (),
        talents: Sequence[Dict[str, Any]] = (),
        prefer: Sequence[Dict[str, Any]] = (),
        hate: Sequence[Dict[str, Any]] = (),
    ) -> Dict[str, Any]:
        return {
            "id": gid,
            "name": name,
            "star": "5",
            "element": "地",
            "faction": ["地理协会"],
            "position": ["先锋"],
            "distance": "近战",
            "archive": {"name": name, "birthday": "3月5日", "affiliation": "地理协会"},
            "talents": list(talents),
            "abilities": list(abilities),
            "potentials": list(potentials),
            "advanceMaterials": [],
            "skillUpgradeMaterials": [],
            "gifts": {"prefer": list(prefer), "hate": list(hate)},
            "dating": [],
            "levelMap": {
                "1": {"Hp": "1000", "Atk": "200", "Def": "100", "CritRate": "5%", "CritPower": "150%"},
                "90": {"Hp": "51179", "Atk": str(atk90), "Def": "190", "CritRate": "5%", "CritPower": "150%"},
            },
            "customAttrs": {},
        }

    def _item_doc(gid: str, name: str, desc: str, literary: str = "") -> Dict[str, Any]:
        return {
            "id": gid,
            "name": name,
            "desc": desc,
            "icon": f"https://example.invalid/item_{gid}.png",
            "rarity": 2,
            "literary": literary,
        }

    def _gift(gid: str, cat: str) -> Dict[str, Any]:
        return {"id": gid, "name": cat, "rarity": 2, "icon": f"https://example.invalid/{gid}.png"}

    wiki_specs: List[Tuple[int, int, str, int, Dict[str, Any]]] = [
        (
            3000,
            1319,
            "旅人详情:优叶",
            1319,
            _trav_doc(
                gid="101",
                name="优叶",
                atk90=7484,
                abilities=[
                    {
                        "effect": "普",
                        "name": "晶簇生成",
                        "levels": [
                            {"level": lv, "description": "三段：攻击力185%地系普攻伤害" if lv == 10 else f"三段：攻击力{90 + lv * 9}%地系普攻伤害"}
                            for lv in range(1, 11)
                        ],
                    },
                    {
                        "effect": "主",
                        "name": "晶脉勘定",
                        "levels": [
                            {"level": lv, "description": "展开「地层回响」，造成攻击力180%的范围地系技能伤害。" if lv == 10 else f"展开「地层回响」，造成攻击力{90 + lv * 8}%的范围地系技能伤害。"}
                            for lv in range(1, 11)
                        ],
                    },
                    {
                        "effect": "援",
                        "name": "区域标绘",
                        "levels": [
                            {"level": lv, "description": "生成「观测点」造成攻击力327%的范围地系普攻伤害。" if lv == 10 else f"生成「观测点」造成攻击力{150 + lv * 16}%的范围地系普攻伤害。"}
                            for lv in range(1, 11)
                        ],
                    },
                    {
                        "effect": "绝",
                        "name": "地形映射",
                        "levels": [
                            {"level": lv, "description": "展开「地形映射」，每3秒造成攻击力270%的范围地系绝招伤害。" if lv == 10 else f"展开「地形映射」，每3秒造成攻击力{120 + lv * 14}%的范围地系绝招伤害。"}
                            for lv in range(1, 11)
                        ],
                    },
                ],
                talents=[
                    {"name": "天才测绘师", "description": "目标受到地系伤害提升5%。", "background": "1"},
                    {"name": "星海征途", "description": "攻击力提升45%。", "background": "2"},
                ],
                prefer=[_gift("33013", "火机")],
            ),
        ),
        (
            3000,
            1306,
            "旅人详情:乙叶",
            1306,
            _trav_doc(
                gid="102",
                name="乙叶",
                atk90=6888,
                potentials=[
                    {
                        "tag": "核心潜能",
                        "name": "隐约震颤",
                        "Build": "乙叶主控流派1",
                        "effect": "主控",
                        "levels": [
                            {"level": lv, "description": "产生3次「天诛」，每次造成攻击力61.5%范围暗系绝招伤害。" if lv == 10 else f"产生3次「天诛」，每次造成攻击力{30 + lv * 3}%范围暗系绝招伤害。"}
                            for lv in range(1, 11)
                        ],
                    },
                    {
                        "tag": "高稀有度潜能",
                        "name": "轻羽连携",
                        "Build": "乙叶援护流派1",
                        "effect": "援护",
                        "levels": [
                            {"level": lv, "description": f"援护暴伤提升{10 + lv * 3}%。" if lv != 6 else "援护暴伤提升30%。"}
                            for lv in range(1, 7)
                        ],
                    },
                ],
                talents=[
                    {"name": "长夜无明", "description": "当乙叶造成技能伤害时，使目标受到暗系伤害提升5%。", "background": "1"},
                    {"name": "现世如晦", "description": "当乙叶施放绝招时，自身暴击伤害提升20%，持续25秒。", "background": "2"},
                ],
                prefer=[_gift("33033", "美容")],
                hate=[_gift("33042", "降温")],
            ),
        ),
        (
            3000,
            1310,
            "旅人详情:尘沙",
            1310,
            _trav_doc(gid="103", name="尘沙", atk90=6200, prefer=[_gift("33013", "火机"), _gift("33042", "降温")]),
        ),
        (
            3000,
            1320,
            "旅人详情:尘沙(源初)",
            1320,
            _trav_doc(gid="104", name="尘沙(源初)", atk90=6966, prefer=[_gift("33013", "火机"), _gift("33082", "茶具")]),
        ),
        (
            3000,
            1315,
            "旅人详情:薇洛(盛夏)",
            1315,
            _trav_doc(gid="105", name="薇洛(盛夏)", atk90=7120, prefer=[_gift("33082", "茶具")]),
        ),
        (3004, 898, "道具详情:燃情蜜罐", 898, _item_doc("33013", "燃情蜜罐", "用于赠礼，可提升旅人2000点默契。", "炽热甘甜的蜜罐。")),
        (3004, 899, "道具详情:纳凉风轮", 899, _item_doc("33042", "纳凉风轮", "用于赠礼，可提升旅人500点默契。", "迎风转动的小纸轮。")),
        (3004, 900, "道具详情:奢豪风枪", 900, _item_doc("33033", "奢豪风枪", "用于赠礼，可提升旅人2000点默契。", "极其昂贵的日用神器。")),
        (3004, 901, "道具详情:清雅茶盏", 901, _item_doc("33082", "清雅茶盏", "用于赠礼，可提升旅人500点默契。", "盏底印着浅浅的竹叶纹。")),
        (3004, 936, "道具详情:罐装干劲汽水", 936, _item_doc("33091", "罐装干劲汽水", "使用后可回复30点干劲。", "声名远扬的能量饮料[力满劲]！满满的果味香甜！")),
        (3004, 935, "道具详情:瓶装干劲汽水", 935, _item_doc("33092", "瓶装干劲汽水", "使用后可回复60点干劲。", "一大瓶，即可横扫疲惫！")),
        (3004, 850, "道具详情:后台旧帽", 850, _item_doc("33093", "后台旧帽", "用于旅人升阶的初级材料。", "边缘磨损的旧帽。还残留着诡异舞步激起的尘埃。")),
        (3004, 782, "道具详情:星之砂", 782, _item_doc("33094", "星之砂", "稀有的晶石，可以在商店中兑换礼券。", "闪烁微光的晶砂。")),
        (3004, 836, "道具详情:乙叶的心钥", 836, _item_doc("33095", "乙叶的心钥", "用于激活旅人的天赋。", _YIYE_HEART_KEY_TEXT)),
    ]

    manifest_pages = []
    ns_counts: Dict[int, int] = {}
    for ns, pageid, title, revid, doc in wiki_specs:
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
                "namespaces": [{"ns": ns, "label": "", "scanned": cnt, "removed": []} for ns, cnt in sorted(ns_counts.items())],
                "totals": {"pages": len(manifest_pages), "reused": 0, "fetched": len(manifest_pages), "removed": 0},
                "anomalies": [],
                "pages": manifest_pages,
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    return gk_root, wiki_root


def _q01_to_q27_matrix_cases() -> List[Dict[str, Any]]:
    """覆盖冻结验收题最小判定矩阵全部 Q01–Q27 及关键对照负例（Round 1 + Round 2）。"""
    return [
        # ---- Round 1：秘纹分档、音符门槛、插值与同名隔离
        {
            "id": "Q06",
            "round": 1,
            "query": "《浮光掠影》强攻之音30级、水之音30级、幸运之音30级，协奏能开几档？",
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["碧海回音", "白沙映日", "已满足激活条件", "Lv.25", "Lv.30"],
                "levels": [2],
                "numbers": ["16%", "15%", "4%", "35"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc", "Lv.5", "Lv.1"],
            },
        },
        {
            "id": "Q06-partial-unknown",
            "round": 1,
            "query": "《浮光掠影》激活白沙映日只知道强攻之音30级，其他音符未知，能开吗？",
            "expect": {
                "status": "not_found",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["白沙映日", "幸运之音", "水之音", "Lv.1"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc", "已满足激活条件", "已确认下限"],
            },
        },
        {
            "id": "Q07",
            "round": 1,
            "query": "《浮光掠影》协奏满叠是什么效果？",
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["碧海回音", "白沙映日", "未作激活判定", "Lv.70", "Lv.75"],
                "levels": [5],
                "numbers": ["28%", "30%", "85"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc", "已激活", "已满足激活条件"],
            },
        },
        {
            "id": "Q20",
            "round": 1,
            "query": "《浮光掠影》6级主位效果是多少？",
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["主位效果"],
                "levels": [6],
                "numbers": ["40%", "30%"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc", "Lv.1"],
            },
        },
        {
            "id": "Q21",
            "round": 1,
            "query": "《浮光掠影》辅位8级给多少幸运之音、水之音？每个有什么加成？",
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["辅位效果", "幸运之音", "水之音"],
                "levels": [8],
                "numbers": ["4", "10", "0.1%", "0.3%"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc", "Lv.0"],
            },
        },
        {
            "id": "Q22",
            "round": 1,
            "query": "《浮光掠影》90级攻击力多少？",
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
            "id": "Q23",
            "round": 1,
            "query": "《浮光掠影》27级攻击多少？",
            "expect": {
                "status": "not_found",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["不换邻档"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["981", "xtlrwiki.cc"],
            },
        },
        {
            "id": "Q24",
            "round": 1,
            "query": "《帐幕下的酣梦》6级主位效果与5级协奏效果各多少？",
            "expect": {
                "status": "ok",
                "subjects": ["帐幕下的酣梦"],
                "matched_cids": [729250],
                "fields": ["主位效果", "觅迹之击", "破浪远航"],
                "levels": [6, 5],
                "numbers": ["60%", "20%", "30%", "50%", "25%"],
                "required_urls": ["https://www.gamekee.com/stellasora/729250.html"],
                "forbidden": ["xtlrwiki.cc", "已激活"],
            },
        },
        {
            "id": "Q25",
            "round": 1,
            "query": "翠煌之刃秘纹满级主位特效多少？",
            "expect": {
                "status": "not_found",
                "subjects": ["翠煌之刃"],
                "matched_cids": [711586],
                "fields": ["魔物", "不是秘纹"],
                "required_urls": ["https://www.gamekee.com/stellasora/711586.html"],
                "forbidden": ["xtlrwiki.cc"],
            },
        },
        {
            "id": "Q26",
            "round": 1,
            "query": "《浮光掠影》辅位效果是什么？",
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["辅位效果", "幸运之音", "水之音"],
                "levels": [0],
                "numbers": ["2", "4"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["xtlrwiki.cc", "Lv.8"],
            },
        },
        {
            "id": "R1-no-panel-710004",
            "round": 1,
            "query": "《诅咒爱河》90级攻击多少？",
            "expect": {
                "status": "not_found",
                "subjects": ["诅咒爱河"],
                "matched_cids": [710004],
                "required_urls": ["https://www.gamekee.com/stellasora/710004.html"],
                "forbidden": ["981", "xtlrwiki.cc"],
            },
        },
        # ---- Round 2：心钥/心链、礼物/形态、专武二跳、黑话面板/技能/潜能/道具
        {
            "id": "Q01",
            "round": 2,
            "query": "给乙叶送纳凉风轮能解锁她的心钥吗？这礼物加多少默契？",
            "expect": {
                "status": "ok",
                "subjects": ["乙叶"],
                "fields": ["product_confirmed", "送礼不会获得心钥", "乙叶不喜欢纳凉风轮"],
                "numbers": ["500"],
                "required_urls": [
                    "https://www.xtlrwiki.cc/index.php?oldid=899",
                    "https://www.xtlrwiki.cc/index.php?oldid=1306",
                ],
                "forbidden": ["gamekee.com/stellasora/726575"],
            },
        },
        {
            "id": "Q02",
            "round": 2,
            "query": "乙叶的心钥那句「擦肩而过」原文是什么，这跟心链是一个东西吗？",
            "expect": {
                "status": "ok",
                "subjects": ["乙叶", "乙叶的心钥"],
                "matched_cids": [726575, 702541],
                "fields": ["product_confirmed", "不能替代游戏内", _YIYE_HEART_KEY_TEXT],
                "required_urls": [
                    "https://www.xtlrwiki.cc/index.php?oldid=836",
                    "https://www.gamekee.com/stellasora/726575.html",
                    "https://www.gamekee.com/stellasora/702541.html",
                ],
                "forbidden": ["可代替游戏内"],
            },
        },
        {
            "id": "Q03",
            "round": 2,
            "query": "给尘沙送什么礼物比较好？",
            "expect": {
                "status": "ok",
                "subjects": ["尘沙", "尘沙(源初)"],
                "fields": ["燃情蜜罐", "纳凉风轮", "清雅茶盏"],
                "required_urls": [
                    "https://www.xtlrwiki.cc/index.php?oldid=1310",
                    "https://www.xtlrwiki.cc/index.php?oldid=1320",
                ],
                "forbidden": ["火机", "降温", "茶具"],
            },
        },
        {
            "id": "Q04",
            "round": 2,
            "query": "燃情蜜罐这个礼物谁喜欢，送出去加多少默契？",
            "expect": {
                "status": "ok",
                "subjects": ["燃情蜜罐"],
                "fields": ["优叶", "尘沙", "尘沙(源初)"],
                "numbers": ["2000"],
                "required_urls": [
                    "https://www.xtlrwiki.cc/index.php?oldid=898",
                    "https://www.xtlrwiki.cc/index.php?oldid=1319",
                ],
                "forbidden": ["火机"],
            },
        },
        {
            "id": "Q05",
            "round": 2,
            "query": "薇洛的专武叫什么？主位、协奏和辅位特效都说一下。",
            "expect": {
                "status": "ok",
                "subjects": ["薇洛(盛夏)"],
                "matched_cids": [713800, 712509, 713854],
                "fields": ["浮光掠影", "碧海回音", "白沙映日", "幸运之音", "水之音", "未作激活判定"],
                "levels": [1, 0],
                "required_urls": [
                    "https://www.gamekee.com/stellasora/712509.html",
                    "https://www.gamekee.com/stellasora/713854.html",
                ],
                "forbidden": ["xtlrwiki.cc", "帐幕下的酣梦"],
            },
        },
        {
            "id": "Q08",
            "round": 2,
            "query": "《浮光掠影》90级面板多少？副属性也算上。",
            "expect": {
                "status": "ok",
                "subjects": ["浮光掠影"],
                "matched_cids": [713854],
                "fields": ["攻击", "普攻伤害"],
                "levels": [90],
                "numbers": ["981", "35%"],
                "required_urls": ["https://www.gamekee.com/stellasora/713854.html"],
                "forbidden": ["stat.attack", "xtlrwiki.cc"],
            },
        },
        {
            "id": "Q09",
            "round": 2,
            "query": "优叶大招（Q/R）和战技（E）10级倍率各是多少？",
            "expect": {
                "status": "ok",
                "subjects": ["优叶"],
                "matched_cids": [715315],
                "fields": ["绝招", "主控技", "援护技"],
                "levels": [10],
                "numbers": ["270%", "180%", "327%"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=1319"],
            },
        },
        {
            "id": "Q10",
            "round": 2,
            "query": "优叶10级平A倍率是多少？",
            "expect": {
                "status": "ok",
                "subjects": ["优叶"],
                "matched_cids": [715315],
                "fields": ["普攻", "三段"],
                "levels": [10],
                "numbers": ["185%"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=1319"],
            },
        },
        {
            "id": "Q11",
            "round": 2,
            "query": "乙叶第一个潜能算核心还是稀有？和2星魂是同一个东西吗？",
            "expect": {
                "status": "ok",
                "subjects": ["乙叶"],
                "matched_cids": [702557],
                "fields": ["核心潜能", "隐约震颤", "按图鉴收录顺序", "第2天赋", "现世如晦", "不是同一个东西"],
                "numbers": ["20%"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=1306"],
                "forbidden": ["第1天赋", "长夜无明", "当乙叶造成技能伤害时", "乙叶 天赋："],
            },
        },
        {
            "id": "Q12",
            "round": 2,
            "query": "罐装干劲汽水喝了回多少体力？道具风味文案是啥？",
            "expect": {
                "status": "ok",
                "subjects": ["罐装干劲汽水"],
                "fields": ["30点干劲", "声名远扬的能量饮料"],
                "numbers": ["30"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=936"],
                "forbidden": ["60", "瓶装干劲汽水"],
            },
        },
        {
            "id": "Q13",
            "round": 2,
            "query": "这个游戏的原石是干什么用的？",
            "expect": {
                "status": "ok",
                "subjects": ["星之砂"],
                "fields": ["星之砂", "兑换礼券", "原石"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=782"],
            },
        },
        {
            "id": "Q14",
            "round": 2,
            "query": "后台旧帽是旅人的升阶材料吗？它本身的说明和风味是什么？",
            "expect": {
                "status": "ok",
                "subjects": ["后台旧帽"],
                "fields": ["用于旅人升阶的初级材料", "边缘磨损的旧帽"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=850"],
                "forbidden": ["725257.html", "援护技"],
            },
        },
        {
            "id": "Q15",
            "round": 2,
            "query": "角色突破材料表在哪看？",
            "expect": {
                "status": "ok",
                "subjects": ["角色养成材料类型表"],
                "matched_cids": [725257],
                "required_urls": ["https://www.gamekee.com/stellasora/725257.html"],
            },
        },
        {
            "id": "Q16",
            "round": 2,
            "query": "艾琳娜90级攻击多少？我问源初尘沙，不是原版。",
            "expect": {
                "status": "ok",
                "subjects": ["尘沙(源初)"],
                "matched_cids": [728992],
                "levels": [90],
                "numbers": ["6966"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=1320"],
                "forbidden": ["6200"],
            },
        },
        {
            "id": "Q17",
            "round": 2,
            "query": "重复抽到乙叶给什么，乙叶的心钥怎么获得？怎么开2星魂？",
            "expect": {
                "status": "ok",
                "subjects": ["乙叶", "乙叶的心钥"],
                "fields": ["product_confirmed", "第2天赋", "现世如晦", _YIYE_HEART_KEY_TEXT],
                "numbers": ["20%"],
                "required_urls": [
                    "https://www.xtlrwiki.cc/index.php?oldid=836",
                    "https://www.gamekee.com/stellasora/726575.html",
                    "https://www.xtlrwiki.cc/index.php?oldid=1306",
                ],
                "forbidden": ["第1天赋", "长夜无明"],
            },
        },
        {
            "id": "Q18",
            "round": 2,
            "query": "心链里可以给乙叶送礼和邀约吗？HeartLibrary 可以在游戏里代替心链吗？",
            "expect": {
                "status": "ok",
                "matched_cids": [702541],
                "fields": ["product_confirmed", "不能替代游戏内"],
                "required_urls": [
                    "https://www.gamekee.com/stellasora/702541.html",
                    "https://stella-sora.github.io/heartlibrary/",
                ],
                "forbidden": ["可代替游戏内"],
            },
        },
        {
            "id": "Q19-clarify",
            "round": 2,
            "query": "乙叶的约会／邀约剧情去哪看？是心链邀约，还是限时活动剧情？",
            "expect": {
                "status": "clarify",
                "subjects": ["乙叶"],
                "fields": ["不收录", "HeartLibrary"],
                "required_urls": ["https://www.gamekee.com/stellasora/702541.html"],
            },
        },
        {
            "id": "Q19-sigil-main",
            "round": 2,
            "query": "《甜蜜邀约》主位效果是什么？",
            "expect": {
                "status": "ok",
                "subjects": ["甜蜜邀约"],
                "matched_cids": [713178],
                "fields": ["诱惑之蜜"],
                "levels": [1],
                "numbers": ["16%", "15"],
                "required_urls": ["https://www.gamekee.com/stellasora/713178.html"],
                "forbidden": ["HeartLibrary"],
            },
        },
        {
            "id": "Q19-sigil-contrast",
            "round": 2,
            "query": "甜蜜邀约是心链约会活动，还是秘纹？",
            "expect": {
                "status": "ok",
                "subjects": ["甜蜜邀约"],
                "matched_cids": [713178],
                "fields": ["GameKee 秘纹", "诱惑之蜜"],
                "required_urls": ["https://www.gamekee.com/stellasora/713178.html"],
            },
        },
        {
            "id": "Q27",
            "round": 2,
            "query": "薇洛(盛夏)的专武叫什么？主位、协奏和辅位特效都说一下。",
            "expect": {
                "status": "ok",
                "subjects": ["薇洛(盛夏)"],
                "matched_cids": [713800, 712509, 713854],
                "fields": ["浮光掠影", "碧海回音", "白沙映日", "幸运之音", "水之音"],
                "levels": [1, 0],
                "required_urls": [
                    "https://www.gamekee.com/stellasora/712509.html",
                    "https://www.gamekee.com/stellasora/713854.html",
                ],
                "forbidden": ["xtlrwiki.cc", "帐幕下的酣梦"],
            },
        },
        {
            "id": "R2-npc-art-weilu",
            "round": 2,
            "query": "薇洛的立绘有多少张？",
            "expect": {
                "status": "ok",
                "subjects": ["薇洛"],
                "matched_cids": [715279],
                "numbers": ["2"],
                "required_urls": ["https://www.gamekee.com/stellasora/715279.html"],
                "forbidden": ["713800.html"],
            },
        },
        {
            "id": "R2-demon-queen-default",
            "round": 2,
            "query": "魔王立绘有多少张？",
            "expect": {
                "status": "ok",
                "subjects": ["魔王(女)"],
                "matched_cids": [715262],
                "numbers": ["3"],
                "required_urls": ["https://www.gamekee.com/stellasora/715262.html"],
                "forbidden": ["715266.html"],
            },
        },
        {
            "id": "R2-yiye-2nd-star-only",
            "round": 2,
            "query": "乙叶2星魂效果是什么？",
            "expect": {
                "status": "ok",
                "subjects": ["乙叶"],
                "matched_cids": [702557],
                "fields": ["第2天赋", "现世如晦"],
                "numbers": ["20%"],
                "required_urls": ["https://www.xtlrwiki.cc/index.php?oldid=1306"],
                "forbidden": ["第1天赋", "长夜无明", "当乙叶造成技能伤害时", "乙叶 天赋："],
            },
        },
    ]


# ---------------------------------------------------------------- 1. 离线双源建库 + Q01–Q27 全量回放


def test_e2e_offline_build_and_replay_q01_to_q27_matrix(tmp_path: Path) -> None:
    """用合成双源快照走完整 `what_offline build` 与 `what_replay_161` Round 1 + Round 2 判题矩阵。"""
    gk_root, wiki_root = _write_synthetic_snapshots(tmp_path)
    build_dir = tmp_path / "offline_build"
    rc = what_offline.main(
        [
            "--snapshot",
            str(gk_root),
            "--wiki-snapshot",
            str(wiki_root),
            "--build-dir",
            str(build_dir),
            "build",
        ]
    )
    assert rc == what_offline.EXIT_OK
    db_path = build_dir / "what.sqlite3"
    assert db_path.is_file()

    # 校验库层策略、FTS、合并证据与零 ns3002 污染
    conn = what_db.open_db(str(db_path), readonly=True)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        what_source_policy.validate_staging(conn, source_mode=what_source_policy.SOURCE_MODE_DUAL)
        assert conn.execute(
            "SELECT COUNT(*) FROM article WHERE source='xtlrwiki' AND source_ns NOT IN ('3000','3004')"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM fact f JOIN entity e ON e.entity_id=f.entity_id "
            "WHERE f.source='xtlrwiki' AND e.kind='sigil'"
        ).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM pool_pair").fetchone()[0] == 2
    finally:
        conn.close()

    cases_path = tmp_path / "cases_q01_q27.json"
    cases = _q01_to_q27_matrix_cases()
    cases_path.write_text(json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")

    # Round 1 与 Round 2 全部通过，且只读库字节零改动
    before_sha = hashlib.sha256(db_path.read_bytes()).hexdigest()
    for target_round in (1, 2):
        r_rc, payload = what_replay_161.run_replay(
            db_path=db_path,
            cases_path=cases_path,
            target_round=target_round,
        )
        assert r_rc == what_replay_161.EXIT_OK, json.dumps(payload, ensure_ascii=False, indent=2)
        assert payload["ok"] is True
        assert payload["failed"] == 0
        assert all(row["passed"] for row in payload["results"])
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before_sha


# ---------------------------------------------------------------- 2. C1/C2/C5/C6 结构契约与确定性零嵌入


def test_e2e_c1_c2_c5_c6_contracts_and_zero_embed_parity(tmp_path: Path) -> None:
    """验证 C1/C2 秘纹查档、C5 prepare_query 预检与正式查询 100% 一致、C6 礼物与潜能筛选边界。"""
    gk_root, wiki_root = _write_synthetic_snapshots(tmp_path)
    build_dir = tmp_path / "contract_build"
    assert what_offline.main(
        ["--snapshot", str(gk_root), "--wiki-snapshot", str(wiki_root), "--build-dir", str(build_dir), "build"]
    ) == what_offline.EXIT_OK
    db_path = build_dir / "what.sqlite3"
    conn = what_db.open_db(str(db_path), readonly=True)
    what_rag.clear_runtime_caches()
    try:
        # 1) 全部 Q01–Q27 矩阵问题在预检层即确定性命中，need_vec=False 且与 query_text 完全一致
        for case in _q01_to_q27_matrix_cases():
            pre, need_vec = what_rag.needs_semantic_search(conn, case["query"], now=_E2E_NOW)
            assert need_vec is False, f"{case['id']} 误触发向量检索: {case['query']}"
            assert pre is not None, case["id"]
            full = what_rag.query_text(conn, case["query"], now=_E2E_NOW)
            assert (pre.status, pre.content, pre.urls, pre.matched_cids) == (
                full.status,
                full.content,
                full.urls,
                full.matched_cids,
            ), case["id"]

        # 2) C2 lookup_sigil 默认档位 + 冲突音符 + 未激活门槛
        fg_eid = int(
            conn.execute("SELECT entity_id FROM entity WHERE canonical_name='浮光掠影' AND kind='sigil'").fetchone()[0]
        )
        default_lookup = what_query.lookup_sigil(
            conn,
            entity_id=fg_eid,
            fields=[C.FIELD_MAIN_EFFECT, C.FIELD_SECONDARY_EFFECT, C.FIELD_SUB_EFFECT, "stat.attack"],
            levels_by_axis={},
            max_axes=(),
            effect_names=(),
            notes=what_query.parse_sigil_note_spans("《浮光掠影》效果"),
        )
        by_field = {item.field_key: item for item in default_lookup.items}
        assert by_field[C.FIELD_MAIN_EFFECT].level == 1
        assert by_field[C.FIELD_SUB_EFFECT].level == 0
        assert by_field["stat.attack"].level == 90 and by_field["stat.attack"].text == "981"
        assert by_field[C.FIELD_SECONDARY_EFFECT].status == "ok"
        assert by_field[C.FIELD_SECONDARY_EFFECT].diagnosis == "overview"
        assert "已激活" not in (by_field[C.FIELD_SECONDARY_EFFECT].text or "")

        conflict_r = what_rag.query_text(conn, "《浮光掠影》强攻之音30级 强攻之音10级 水之音30级 协奏能开几档？")
        assert conflict_r.status == "clarify"
        assert "冲突" in conflict_r.content or "矛盾" in conflict_r.content

        inactive_r = what_rag.query_text(conn, "《浮光掠影》强攻之音5级 水之音5级 幸运之音5级 协奏能开几档？")
        assert inactive_r.status == "not_found"
        assert "未激活" in inactive_r.content

        # 3) C5 卡池时态护栏与开放 RAG 触发信号
        cur_pool = what_rag.query_text(conn, "现在是什么卡池？", now=_E2E_NOW)
        assert cur_pool.status == "ok" and "优叶" in cur_pool.content and "帐幕下的酣梦" in cur_pool.content
        fut_pool = what_rag.query_text(conn, "下个卡池是谁？", now=_E2E_NOW)
        assert fut_pool.status == "not_available" and "优叶" not in fut_pool.content

        pre_open, need_open = what_rag.needs_semantic_search(conn, "新手怎么玩开荒攻略？", now=_E2E_NOW)
        assert pre_open is None and need_open is True
        open_res = what_rag.query_text(conn, "新手怎么玩开荒攻略？", now=_E2E_NOW, search_mode="lexical_only")
        assert open_res.status == "ok" and "https://www.gamekee.com/stellasora/705622.html" in open_res.urls

        # 4) C6 resolve_gift_request 显式多形态 / 组合请求与潜能排序
        cs_eids = [
            int(r[0])
            for r in conn.execute(
                "SELECT entity_id FROM entity WHERE canonical_name IN ('尘沙', '尘沙(源初)') AND kind='traveler' ORDER BY entity_id"
            ).fetchall()
        ]
        gift_req = what_query.resolve_gift_request(
            conn,
            "尘沙喜欢什么礼物？",
            [{"entity_id": eid, "kind": "traveler"} for eid in cs_eids],
        )
        assert gift_req.traveler_entity_ids == tuple(cs_eids)
        assert gift_req.intents == ("list",)
    finally:
        conn.close()
        what_rag.clear_runtime_caches()


# ---------------------------------------------------------------- 3. C3/C4 在线发布、向量阻断、v2 兼容与无策略 v3 拒绝


class _OnlineClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 3, 9, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


class _SyntheticGkTransport:
    """只提供最小 GameKee 响应（复用 gk_snapshot 中的 detail/tree/list）。"""

    def __init__(self, gk_snapshot: Path) -> None:
        self.gk_snapshot = gk_snapshot
        self.tree = json.loads((gk_snapshot / "raw" / "tree.json").read_text(encoding="utf-8"))
        self.page1 = json.loads((gk_snapshot / "raw" / "list" / "page_001.json").read_text(encoding="utf-8"))
        self.page1["meta"] = {"pagination": {"page_no": 1, "limit": 100, "page_total": 1, "total": len(self.page1["data"])}}

    def fetch(self, url: str, *, max_bytes: int, timeout: float) -> what_library.FetchResponse:
        if what_library.TREE_PATH in url:
            body = json.dumps(self.tree, ensure_ascii=False).encode("utf-8")
            return what_library.FetchResponse(status=200, body=body)
        if what_library.LIST_PATH in url:
            body = json.dumps(self.page1, ensure_ascii=False).encode("utf-8")
            return what_library.FetchResponse(status=200, body=body)
        if what_library.HOME_INDEX_PATH in url:
            return what_library.FetchResponse(status=200, body=b'{"code":0,"msg":"","data":[]}')
        if what_library.INDEX_V2_PATH in url:
            payload = {
                "code": 0,
                "data": [
                    {"module": {"id": 0, "type": 19, "name": "区服"}, "list": [{"id": 132, "name": "国服"}]},
                    {"module": {"id": 16575, "type": 6, "name": "公告"}, "list": {"132": []}},
                ],
            }
            return what_library.FetchResponse(status=200, body=json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        if what_library.CDK_LIST_PATH in url:
            return what_library.FetchResponse(
                status=200,
                body=b'{"code":0,"data":[],"meta":{"pagination":{"page_total":1}}}',
            )
        if "/v1/content/detail/" in url:
            cid = int(url.rsplit("/", 1)[-1].split("?")[0])
            p = self.gk_snapshot / "raw" / "detail" / f"{cid}.json"
            if p.is_file():
                return what_library.FetchResponse(status=200, body=p.read_bytes())
        return what_library.FetchResponse(status=404)


def test_e2e_online_publish_vector_failure_blocks_and_v2_vs_policyless_v3(tmp_path: Path) -> None:
    """验证在线混合发布、向量失败阻断新代、v2 正式库只读兼容及无策略 dev v3 拒绝。"""
    gk_root, wiki_root = _write_synthetic_snapshots(tmp_path)
    data_root = tmp_path / "what_online"
    transport = _SyntheticGkTransport(gk_root)
    lib = what_library.WhatLibrary(
        data_root,
        fetch=transport.fetch,
        clock=_OnlineClock(),
        sleep=lambda _s: None,
        verify_ratio=0.0,
        wiki_snapshot=wiki_root,
    )

    # 1) 第一代：正常两阶段构建 + 合法向量索引提交（hybrid）
    assert lib.acquire_write_lease() is True
    try:
        prep1, res1_prep = lib.prepare_staging_with_lease()
        assert prep1 is not None and res1_prep.error_code is None

        async def good_embed(*, text=None, texts=None, task_name="embedding", max_concurrent=None):
            if text is not None:
                return {"success": True, "embedding": [1.0, 0.0, 0.0, 0.0], "model_name": "e2e-embed"}
            return {
                "success": True,
                "results": [
                    {"embedding": [float((i % 3) + 1), 1.0, 0.0, 0.0], "model_name": "e2e-embed"}
                    for i, _ in enumerate(texts)
                ],
            }

        vec1 = asyncio.run(
            what_embed.build_faiss_for_staging(
                root=data_root,
                staging_dir=prep1.staging_db.parent,
                rag_items=prep1.rag_items,
                embed_fn=good_embed,
            )
        )
        assert vec1.mode == "hybrid" and vec1.failure_code is None and vec1.faiss_staging_path is not None
        what_embed.validate_staging_faiss(
            vec1.faiss_staging_path,
            expected_ids={int(cid) for cid, _h, _t in prep1.rag_items},
            expected_dim=4,
        )
        with pytest.raises(Exception):
            what_embed.validate_staging_faiss(
                vec1.faiss_staging_path,
                expected_ids={999999999},
                expected_dim=4,
            )
        with pytest.raises(Exception):
            what_embed.validate_staging_faiss(
                vec1.faiss_staging_path,
                expected_ids={int(cid) for cid, _h, _t in prep1.rag_items},
                expected_dim=8,
            )
        res1 = lib.commit_prepared_with_lease(
            prep1,
            mode=vec1.mode,
            degraded_reason=vec1.degraded_reason,
            faiss_staging_path=vec1.faiss_staging_path,
            embed_fingerprint=vec1.fingerprint.as_dict() if vec1.fingerprint else None,
            embed_reused=vec1.reused,
            embed_computed=vec1.computed,
        )
        assert res1.status == what_library.STATUS_PUBLISHED
    finally:
        lib.release_write_lease()

    pointer_before = (data_root / what_library.POINTER_NAME).read_bytes()
    pointer_obj = json.loads(pointer_before.decode("utf-8"))
    assert pointer_obj["source_policy"] == what_source_policy.SOURCE_POLICY
    assert pointer_obj["mode"] == "hybrid"

    # 2) 第二代注入 429 向量失败：必须报 embed_rate_limited、不提交新代、旧指针字节不变
    assert lib.acquire_write_lease() is True
    try:
        prep2, res2_prep = lib.prepare_staging_with_lease()
        assert prep2 is not None and res2_prep.error_code is None

        async def fail_429_embed(*, text=None, texts=None, task_name="embedding", max_concurrent=None):
            return {"success": False, "error": "HTTP 429 rate limited"}

        vec2 = asyncio.run(
            what_embed.build_faiss_for_staging(
                root=data_root,
                staging_dir=prep2.staging_db.parent,
                rag_items=prep2.rag_items,
                embed_fn=fail_429_embed,
            )
        )
        assert vec2.mode == "lexical_only"
        assert vec2.failure_code == "embed_rate_limited"
        assert vec2.faiss_staging_path is None
    finally:
        lib.release_write_lease()

    assert (data_root / what_library.POINTER_NAME).read_bytes() == pointer_before
    with lib.open_current() as (conn, gen):
        assert gen.name == res1.generation
        assert gen.source_policy == what_source_policy.SOURCE_POLICY
        r = what_rag.query_text(conn, "《浮光掠影》6级主位效果是多少？", now=_E2E_NOW)
        assert r.status == "ok" and "40%" in r.content

    # 3) 无策略旧 dev v3 库：在线开库与只读回放同时拒绝 source_policy_mismatch
    bad_v3_root = tmp_path / "policyless_v3"
    bad_v3_root.mkdir()
    bad_db = bad_v3_root / "kb-dev-bad.sqlite3"
    conn_bad = sqlite3.connect(str(bad_db))
    what_db.create_schema(conn_bad)
    conn_bad.execute("DELETE FROM meta WHERE key='source_policy'")
    conn_bad.commit()
    conn_bad.close()
    (bad_v3_root / what_library.POINTER_NAME).write_text(
        json.dumps(
            {
                "generation": "kb-dev-bad",
                "db_file": "kb-dev-bad.sqlite3",
                "schema_version": 3,
                "articles": 0,
                "built_at": "2026-12-03T00:00:00+00:00",
                "mode": "lexical_only",
            }
        ),
        encoding="utf-8",
    )
    bad_lib = what_library.WhatLibrary(bad_v3_root)
    with pytest.raises(what_library.WhatLibraryUnavailable) as exc_info:
        with bad_lib.open_current():
            pass
    assert exc_info.value.reason == what_source_policy.ERR_SOURCE_POLICY_MISMATCH

    with pytest.raises(what_source_policy.SourcePolicyError) as rep_exc:
        what_replay_161.open_readonly_db(bad_db)
    assert rep_exc.value.code == what_source_policy.ERR_SOURCE_POLICY_MISMATCH

    # 4) 正式 v2 旧库只读兼容：仍可 open_current 查询 GameKee 基础字段
    v2_root = tmp_path / "legacy_v2"
    v2_root.mkdir()
    v2_db = v2_root / "kb-v2-prod.sqlite3"
    conn_v2 = sqlite3.connect(str(v2_db))
    conn_v2.execute("PRAGMA user_version = 2")
    conn_v2.executescript(
        """
        CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE article(
          content_id INTEGER PRIMARY KEY, title TEXT NOT NULL, title_alt TEXT, title_alt_source TEXT,
          summary TEXT, list_entry_id INTEGER, type INTEGER, category TEXT, tree_path TEXT,
          list_updated_at INTEGER, detail_updated_at INTEGER, word_count INTEGER, image_num INTEGER,
          availability TEXT NOT NULL, schema TEXT, source_url TEXT NOT NULL, entity_kind TEXT NOT NULL,
          entity_name TEXT NOT NULL, entity_name_src TEXT NOT NULL, stat_labels_json TEXT,
          notes_json TEXT, blocks_json TEXT, raw_sha256 TEXT NOT NULL, raw_gzip BLOB,
          doc_role TEXT NOT NULL DEFAULT 'article', discovery_source TEXT NOT NULL DEFAULT 'manifest',
          last_checked_at TEXT, server_id TEXT
        );
        CREATE TABLE entity(
          entity_id INTEGER PRIMARY KEY, source_key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
          canonical_name TEXT NOT NULL, content_id INTEGER REFERENCES article(content_id),
          entry_id INTEGER, source_path TEXT NOT NULL
        );
        CREATE TABLE alias(
          alias_norm TEXT NOT NULL, alias_raw TEXT NOT NULL DEFAULT '',
          entity_id INTEGER NOT NULL REFERENCES entity(entity_id), origin TEXT NOT NULL,
          scope TEXT NOT NULL DEFAULT 'global', PRIMARY KEY(alias_norm, entity_id, scope)
        );
        CREATE TABLE fact(
          entity_id INTEGER NOT NULL REFERENCES entity(entity_id), field_key TEXT NOT NULL,
          qualifier TEXT NOT NULL DEFAULT '', ordinal INTEGER NOT NULL,
          content_id INTEGER NOT NULL REFERENCES article(content_id), source_path TEXT NOT NULL,
          value_text TEXT NOT NULL, extra_json TEXT, PRIMARY KEY(entity_id, field_key, qualifier, ordinal)
        );
        """
    )
    conn_v2.execute("INSERT INTO meta(key,value) VALUES('schema', '\"what-2\"')")
    conn_v2.execute(
        "INSERT INTO article(content_id,title,availability,source_url,entity_kind,entity_name,entity_name_src,raw_sha256,doc_role)"
        " VALUES(715315,'优叶','ok','https://www.gamekee.com/stellasora/715315.html','traveler','优叶','title','00','traveler')"
    )
    conn_v2.execute("INSERT INTO entity(entity_id,source_key,kind,canonical_name,content_id,source_path) VALUES(1,'traveler:715315','traveler','优叶',715315,'/')")
    conn_v2.execute("INSERT INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES('优叶','优叶',1,'title','global')")
    conn_v2.execute("INSERT INTO fact(entity_id,field_key,qualifier,ordinal,content_id,source_path,value_text) VALUES(1,'birthday','',1,715315,'/','3月5日')")
    conn_v2.commit()
    conn_v2.close()
    (v2_root / what_library.POINTER_NAME).write_text(
        json.dumps(
            {
                "generation": "kb-v2-prod",
                "db_file": "kb-v2-prod.sqlite3",
                "schema_version": 2,
                "articles": 1,
                "built_at": "2026-11-26T00:00:00+00:00",
                "mode": "lexical_only",
            }
        ),
        encoding="utf-8",
    )
    v2_lib = what_library.WhatLibrary(v2_root)
    with v2_lib.open_current() as (conn_ro, gen_v2):
        assert gen_v2.schema_version == 2
        row = conn_ro.execute("SELECT value_text FROM fact WHERE field_key='birthday'").fetchone()
        assert row["value_text"] == "3月5日"
