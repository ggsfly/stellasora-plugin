# -*- coding: utf-8 -*-
"""stellasora_what 离线检索：意图 → 结构化事实 / 原文片段 / 媒体，全部可回指原文。

纪律（计划 §4.5、§4.6、§5）：

- **结论性字段先于描述性匹配**：生日、所属、武器、等级面板、主位/辅位效果先按
  `(entity, field_key, qualifier, ordinal)` 精确取，不靠词袋命中凑答案。
- **FTS 只是候选池**：`seg()` 保证 token 相邻，但**原字符不一定相邻**（「水、系伤害」会
  命中「水系伤害」的短语）。因此每个 FTS 候选都要用 `instr(body, ?) > 0` 回原文复核，
  复核不过的剔除；**先复核再截断**，否则假命中会挤掉真候选。
- **不替用户选第一条**：同名多候选、多篇命中、多合格片段全部保留，附各自来源。
- **缺证据就说缺**：`age` 无数据源时明确说没有，但**同一次请求里其它可查字段照常给**。
- **支持无名称的描述题**：`mode=article` 允许不带 `subject`，用 `literal` 原文子串 +
  可选 `kind`/`field_key` 直接在全库做同条检索（六属性效果那种题必须能答）。

输出一律是结构化 `QueryResult`，不发送任何 QQ 消息。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple
import json
import re
import sqlite3
import unicodedata

from what_db import (
    SOURCE_GAMEKEE,
    SOURCE_LABEL,
    citation_label,
    fts_query,
    is_wiki_content_id,
    primary_source_url,
)
import what_parse
import what_sigil_contract

if TYPE_CHECKING:
    import what_rag

SENDABLE_KINDS = what_parse.SENDABLE_KINDS


# ---------------------------------------------------------------- schema 兼容
#
# v2 是 1.6.0 已经发布出去的代格式，库层把它列进只读白名单（`READABLE_SCHEMA_VERSIONS`），
# 首次双源发布失败时旧代仍要能回答 GameKee 的档案、媒体、CV 与既有专题。v3 只新增表与
# 列，查询侧碰到的差异是：`fact` 多了 `fact_id`、`source`，`article` 多了 `source`、
# `external_id`，礼物关联多了 `gift_relation` 表。v2 由单源 GameKee 建库，这些列/表都
# 不存在，按版本显式分支，不做列探测。


def schema_version(conn: sqlite3.Connection) -> int:
    """本代 schema 版本；库层的只读白名单用的也是同一个信号 `PRAGMA user_version`。"""
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


# 字段词表：planner 传入的字段名（含常见同义写法）→ 真实 field_key。
# 面板指标落库时已规范成 `stat.attack` 这类英文键（原文标签存在 extra.label），
# 所以这里两种写法都要能映射到同一 field_key。
FIELD_SYNONYMS: Dict[str, str] = {
    "birthday": "birthday",
    "生日": "birthday",
    "诞生日": "birthday",
    "affiliation": "affiliation",
    "所属": "affiliation",
    "阵营": "affiliation",
    "weapon": "weapon",
    "武器": "weapon",
    "salary": "salary",
    "薪资": "salary",
    "俸禄": "salary",
    "工资": "salary",
    "address": "address",
    "地址": "address",
    "experience": "experience",
    "经验": "experience",
    "age": "age",
    "年龄": "age",
    "几岁": "age",
    "skill.talent": "skill.talent",
    "天赋": "skill.talent",
    # 能力（普攻/主控技/援护技/绝招）：玩家说「技能」也指同一组，`traveler.ability`
    # 是展开四槽的伪字段，真实 field_key 是 `traveler.ability.<slot>`。
    "traveler.ability": "traveler.ability",
    "能力": "traveler.ability",
    "技能": "traveler.ability",
    "普攻": "traveler.ability.normal",
    "主控技": "traveler.ability.main",
    "援护技": "traveler.ability.support",
    "绝招": "traveler.ability.ultimate",
    "旅人潜能": "traveler.potential",
    "潜能": "traveler.potential",
    "核心潜能": "traveler.potential",
    "稀有潜能": "traveler.potential",
    "普通潜能": "traveler.potential",
    "sigil.secondary_effect": "sigil.secondary_effect",
    "协奏": "sigil.secondary_effect",
    "协奏效果": "sigil.secondary_effect",
    "礼物": "gift.prefer",
    "喜欢": "gift.prefer",
    "喜好": "gift.prefer",
    "讨厌": "gift.hate",
    "不喜欢": "gift.hate",
    "sigil.main_effect": "sigil.main_effect",
    "主位": "sigil.main_effect",
    "主位效果": "sigil.main_effect",
    "sigil.sub_effect": "sigil.sub_effect",
    "辅位": "sigil.sub_effect",
    "辅位效果": "sigil.sub_effect",
    "monster.weakness": "monster.weakness",
    "弱点": "monster.weakness",
    # 面板：规范名与中文标签互为同义
    "stat.attack": "stat.attack",
    "stat.攻击": "stat.attack",
    "攻击": "stat.attack",
    "攻击力": "stat.attack",
    "stat.hp": "stat.hp",
    "stat.生命": "stat.hp",
    "生命": "stat.hp",
    "生命值": "stat.hp",
    "stat.defense": "stat.defense",
    "stat.防御": "stat.defense",
    "防御": "stat.defense",
    "防御力": "stat.defense",
    "stat.crit_rate": "stat.crit_rate",
    "stat.暴击率": "stat.crit_rate",
    "暴击率": "stat.crit_rate",
    "stat.crit_dmg": "stat.crit_dmg",
    "stat.暴击伤害": "stat.crit_dmg",
    "暴击伤害": "stat.crit_dmg",
    "stat.toughness": "stat.toughness",
    "韧性": "stat.toughness",
    "stat.normal_damage": "stat.normal_damage",
    "普攻伤害": "stat.normal_damage",
    "普攻伤害加成": "stat.normal_damage",
    "stat.skill_damage": "stat.skill_damage",
    "技能伤害": "stat.skill_damage",
    "技能伤害加成": "stat.skill_damage",
    "stat.ult_damage": "stat.ult_damage",
    "绝招伤害": "stat.ult_damage",
    "绝招伤害加成": "stat.ult_damage",
    # 道具字段：说明/用途与风味文案
    "item.desc": "item.desc",
    "说明": "item.desc",
    "用途": "item.desc",
    "效果": "item.desc",
    "干什么用": "item.desc",
    "item.literary": "item.literary",
    "风味": "item.literary",
    "风味文案": "item.literary",
    "风味文本": "item.literary",
    "原文描述": "item.literary",
    "item.rarity": "item.rarity",
    "稀有度": "item.rarity",
}

# 元素伤害：`stat.element_damage.<elem>`，水/火/地/风/光/暗 各自一个键，
# 绝不能把某个元素的效果当成另一个元素（跨条词袋的典型错误）。
ELEMENT_NAMES = {"水": "water", "火": "fire", "地": "earth", "风": "wind", "光": "light", "暗": "dark"}
for _zh, _en in ELEMENT_NAMES.items():
    FIELD_SYNONYMS[f"{_zh}系伤害"] = f"stat.element_damage.{_en}"
    FIELD_SYNONYMS[f"stat.{_zh}系伤害"] = f"stat.element_damage.{_en}"
    FIELD_SYNONYMS[f"stat.element_damage.{_en}"] = f"stat.element_damage.{_en}"

# 该板块「识别得出但无数据源」的字段：明确回答没有，绝不改查相邻字段，
# 但也**不影响同一次请求里其它字段的返回**。
NO_SOURCE_FIELDS = {
    "age": "该板块未标注年龄字段；生日是生日，不能当年龄用。",
}

# 只有这些 role 允许进入「可发送图片」建议（role 来自解析期证据，不是推断）
SENDABLE_ROLES = ("body_image", "character_art", "card_banner")

DEFAULT_FTS_LIMIT = 400


@dataclass(slots=True)
class Candidate:
    """一个合格候选：字段值或原文片段，都带可复核来源。"""

    kind: str                    # fact / chunk / media
    content_id: int
    title: str
    entity_id: Optional[int]
    entity_name: Optional[str]
    entity_kind: Optional[str]
    field_key: Optional[str] = None
    qualifier: str = ""
    ordinal: int = 0
    value: str = ""
    source_path: str = ""
    group_label: Optional[str] = None
    role: Optional[str] = None
    role_status: Optional[str] = None
    role_evidence: Optional[str] = None
    media_kind: Optional[str] = None
    url: Optional[str] = None
    side: Optional[str] = None
    equivalent_text: Optional[str] = None
    heading: str = ""
    source: Optional[str] = None
    source_label: Optional[str] = None
    source_url: Optional[str] = None
    level_note: str = ""

    def citation(self) -> str:
        """引用行：站点前缀与 URL 都按该候选的实际来源取，不写死 GameKee。

        wiki 页的内部 ID 与 GameKee 整数不在一个编号空间，按 ID 套模板会拼出假链接；
        `source_url` 由构造方从 `what_db.primary_source_url()` 取，这里只做兜底拼接。
        """
        label = self.source_label or SOURCE_LABEL.get(self.source or "", "") or "GameKee"
        parts = [f"{label} · {self.title}"]
        if self.field_key:
            parts.append(self.field_key)
        if self.qualifier:
            parts.append(self.qualifier)
        parts.append(self.source_path)
        if self.source_url:
            parts.append(self.source_url)
        return " · ".join(p for p in parts if p)


@dataclass(slots=True)
class QueryResult:
    mode: str
    status: str                 # ok / not_found / clarify / no_source / invalid_intent
    message: str
    subject_name: Optional[str] = None
    candidates: List[Candidate] = field(default_factory=list)
    also_named: List[Dict[str, Any]] = field(default_factory=list)
    available_levels: List[int] = field(default_factory=list)
    available_groups: List[str] = field(default_factory=list)
    available_fields: List[str] = field(default_factory=list)
    field_notes: List[Dict[str, str]] = field(default_factory=list)
    block_evidence: List[Dict[str, Any]] = field(default_factory=list)
    rejected: List[Dict[str, Any]] = field(default_factory=list)
    media_policy: Dict[str, Any] = field(default_factory=dict)
    stats: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "status": self.status,
            "message": self.message,
            "subject_name": self.subject_name,
            "candidates": [
                {
                    "kind": c.kind,
                    "content_id": c.content_id,
                    "title": c.title,
                    "entity_id": c.entity_id,
                    "entity_name": c.entity_name,
                    "entity_kind": c.entity_kind,
                    "field_key": c.field_key,
                    "qualifier": c.qualifier,
                    "ordinal": c.ordinal,
                    "value": c.value,
                    "source_path": c.source_path,
                    "group_label": c.group_label,
                    "role": c.role,
                    "role_status": c.role_status,
                    "role_evidence": c.role_evidence,
                    "media_kind": c.media_kind,
                    "url": c.url,
                    "side": c.side,
                    "equivalent_text": c.equivalent_text,
                    "heading": c.heading,
                    "source": c.source,
                    "source_label": c.source_label,
                    "source_url": c.source_url,
                    "level_note": c.level_note,
                    "citation": c.citation(),
                }
                for c in self.candidates
            ],
            "also_named": self.also_named,
            "available_levels": self.available_levels,
            "available_groups": self.available_groups,
            "available_fields": self.available_fields,
            "field_notes": self.field_notes,
            "block_evidence": self.block_evidence,
            "rejected": self.rejected,
            "media_policy": self.media_policy,
            "stats": self.stats,
        }


def norm_key(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()


_POINTER_TOKEN_RE = re.compile(r"(\d+)")


def natural_key(pointer: str) -> tuple:
    """指针按段自然排序：`…/content/10` 排在 `…/content/2` 之后。

    纯字符串排序会把 0,1,10…17,2…9 打乱；这里只解析数字段，用于同一篇文章内的
    位置顺序，不改变跨文章的分组。
    """
    parts = []
    for token in _POINTER_TOKEN_RE.split(pointer or ""):
        if not token:
            continue
        parts.append((0, int(token), "") if token.isdigit() else (1, 0, token))
    return tuple(parts)


def resolve_field(raw: str) -> Optional[str]:
    if raw is None:
        return None
    text = str(raw).strip()
    return FIELD_SYNONYMS.get(text) or FIELD_SYNONYMS.get(norm_key(text))


@dataclass(slots=True, frozen=True)
class _FieldRule:
    alias: str
    targets: Tuple[str, ...]
    kinds: FrozenSet[str]
    context: str
    boundary: str
    priority: int
    is_specific_ability: bool = False


_BUILTIN_FIELD_RULES: Tuple[_FieldRule, ...] = (
    # 面板伤害加成 / 秘纹伤害词条（必须长词优先，不被「普攻」截胡）
    _FieldRule("普攻伤害加成", ("stat.normal_damage",), frozenset({"sigil", "traveler"}), "panel", "zh_longest", 1),
    _FieldRule("普攻伤害", ("stat.normal_damage",), frozenset({"sigil", "traveler"}), "panel", "zh_longest", 1),
    _FieldRule("技能伤害加成", ("stat.skill_damage",), frozenset({"sigil", "traveler"}), "panel", "zh_longest", 1),
    _FieldRule("技能伤害", ("stat.skill_damage",), frozenset({"sigil", "traveler"}), "panel", "zh_longest", 1),
    _FieldRule("绝招伤害加成", ("stat.ult_damage",), frozenset({"sigil", "traveler"}), "panel", "zh_longest", 1),
    _FieldRule("绝招伤害", ("stat.ult_damage",), frozenset({"sigil", "traveler"}), "panel", "zh_longest", 1),
    # 显式 stat.* 字段名
    _FieldRule("stat.normal_damage", ("stat.normal_damage",), frozenset({"sigil", "traveler"}), "panel", "ascii_word", 1),
    _FieldRule("stat.skill_damage", ("stat.skill_damage",), frozenset({"sigil", "traveler"}), "panel", "ascii_word", 1),
    _FieldRule("stat.ult_damage", ("stat.ult_damage",), frozenset({"sigil", "traveler"}), "panel", "ascii_word", 1),
    _FieldRule("stat.crit_rate", ("stat.crit_rate",), frozenset({"sigil", "traveler", "monster"}), "panel", "ascii_word", 1),
    _FieldRule("stat.crit_dmg", ("stat.crit_dmg",), frozenset({"sigil", "traveler", "monster"}), "panel", "ascii_word", 1),
    _FieldRule("stat.attack", ("stat.attack",), frozenset({"sigil", "traveler", "monster"}), "panel", "ascii_word", 1),
    _FieldRule("stat.hp", ("stat.hp",), frozenset({"sigil", "traveler", "monster"}), "panel", "ascii_word", 1),
    _FieldRule("stat.defense", ("stat.defense",), frozenset({"sigil", "traveler", "monster"}), "panel", "ascii_word", 1),
    _FieldRule("stat.toughness", ("stat.toughness",), frozenset({"sigil", "traveler", "monster"}), "panel", "ascii_word", 1),
    # 元素伤害
    *(
        _FieldRule(f"{zh}系伤害", (f"stat.element_damage.{en}",), frozenset(), "panel", "zh_longest", 1)
        for zh, en in ELEMENT_NAMES.items()
    ),
    # 通用面板属性
    _FieldRule("暴击伤害", ("stat.crit_dmg",), frozenset({"traveler", "sigil", "monster"}), "panel", "zh_longest", 1),
    _FieldRule("暴伤", ("stat.crit_dmg",), frozenset({"traveler", "sigil", "monster"}), "panel", "zh_longest", 1),
    _FieldRule("暴击率", ("stat.crit_rate",), frozenset({"traveler", "sigil", "monster"}), "panel", "zh_longest", 1),
    _FieldRule("攻击力", ("stat.attack",), frozenset({"traveler", "sigil", "monster"}), "panel", "zh_longest", 1),
    _FieldRule("攻击", ("stat.attack",), frozenset({"traveler", "sigil", "monster"}), "panel", "zh_longest", 1),
    _FieldRule("生命值", ("stat.hp",), frozenset({"traveler", "sigil", "monster"}), "panel", "zh_longest", 1),
    _FieldRule("生命", ("stat.hp",), frozenset({"traveler", "sigil", "monster"}), "panel", "zh_longest", 1),
    _FieldRule("防御力", ("stat.defense",), frozenset({"traveler", "sigil", "monster"}), "panel", "zh_longest", 1),
    _FieldRule("防御", ("stat.defense",), frozenset({"traveler", "sigil", "monster"}), "panel", "zh_longest", 1),
    _FieldRule("韧性", ("stat.toughness",), frozenset({"traveler", "sigil", "monster"}), "panel", "zh_longest", 1),
    # 秘纹效果槽位
    _FieldRule("主位效果", ("sigil.main_effect",), frozenset({"sigil"}), "position", "zh_longest", 1),
    _FieldRule("主位", ("sigil.main_effect",), frozenset({"sigil"}), "position", "zh_longest", 1),
    _FieldRule("协奏效果", ("sigil.secondary_effect",), frozenset({"sigil"}), "position", "zh_longest", 1),
    _FieldRule("协奏", ("sigil.secondary_effect",), frozenset({"sigil"}), "position", "zh_longest", 1),
    _FieldRule("辅位效果", ("sigil.sub_effect",), frozenset({"sigil"}), "position", "zh_longest", 1),
    _FieldRule("辅位", ("sigil.sub_effect",), frozenset({"sigil"}), "position", "zh_longest", 1),
    # 旅人能力槽位（ASCII 按词界；E/战技拆成双槽不合并）
    _FieldRule("Q", ("traveler.ability.ultimate",), frozenset({"traveler"}), "ability", "ascii_word", 1, True),
    _FieldRule("R", ("traveler.ability.ultimate",), frozenset({"traveler"}), "ability", "ascii_word", 1, True),
    _FieldRule("大招", ("traveler.ability.ultimate",), frozenset({"traveler"}), "ability", "zh_longest", 1, True),
    _FieldRule("绝招", ("traveler.ability.ultimate",), frozenset({"traveler"}), "ability", "zh_longest", 1, True),
    _FieldRule(
        "E",
        ("traveler.ability.main", "traveler.ability.support"),
        frozenset({"traveler"}),
        "ability",
        "ascii_word",
        1,
        True,
    ),
    _FieldRule(
        "战技",
        ("traveler.ability.main", "traveler.ability.support"),
        frozenset({"traveler"}),
        "ability",
        "zh_longest",
        1,
        True,
    ),
    _FieldRule("主控技", ("traveler.ability.main",), frozenset({"traveler"}), "ability", "zh_longest", 1, True),
    _FieldRule("援护技", ("traveler.ability.support",), frozenset({"traveler"}), "ability", "zh_longest", 1, True),
    _FieldRule("普攻", ("traveler.ability.normal",), frozenset({"traveler"}), "ability", "zh_longest", 1, True),
    _FieldRule("平A", ("traveler.ability.normal",), frozenset({"traveler"}), "ability", "zh_longest", 1, True),
    _FieldRule("能力", ("traveler.ability",), frozenset({"traveler"}), "ability", "zh_longest", 1, False),
    _FieldRule("技能", ("traveler.ability",), frozenset({"traveler"}), "ability", "zh_longest", 1, False),
    # 旅人潜能、天赋与基础档案
    _FieldRule("核心潜能", ("traveler.potential",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("稀有潜能", ("traveler.potential",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("普通潜能", ("traveler.potential",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("旅人潜能", ("traveler.potential",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("潜能", ("traveler.potential",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("天赋", ("skill.talent",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("命座", ("skill.talent",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("星魂", ("skill.talent",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("诞生日", ("birthday",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("生日", ("birthday",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("所属", ("affiliation",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("阵营", ("affiliation",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("武器", ("weapon",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("薪资", ("salary",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("俸禄", ("salary",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("工资", ("salary",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("地址", ("address",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("经验", ("experience",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("年龄", ("age",), frozenset({"traveler"}), "game", "zh_longest", 1),
    _FieldRule("几岁", ("age",), frozenset({"traveler"}), "game", "zh_longest", 1),
    # 魔物
    _FieldRule("弱点", ("monster.weakness",), frozenset({"monster"}), "game", "zh_longest", 1),
    # 道具说明与风味
    _FieldRule("风味文案", ("item.literary",), frozenset({"item"}), "item", "zh_longest", 1),
    _FieldRule("风味文本", ("item.literary",), frozenset({"item"}), "item", "zh_longest", 1),
    _FieldRule("原文描述", ("item.literary",), frozenset({"item"}), "item", "zh_longest", 1),
    _FieldRule("风味", ("item.literary",), frozenset({"item"}), "item", "zh_longest", 1),
    _FieldRule("道具说明", ("item.desc",), frozenset({"item"}), "item", "zh_longest", 1),
    _FieldRule("干什么用", ("item.desc",), frozenset({"item"}), "item", "zh_longest", 1),
    _FieldRule("用途", ("item.desc",), frozenset({"item"}), "item", "zh_longest", 1),
    _FieldRule("说明", ("item.desc",), frozenset({"item"}), "item", "zh_longest", 1),
    _FieldRule("效果", ("item.desc",), frozenset({"item"}), "item", "zh_longest", 1),
    _FieldRule("稀有度", ("item.rarity",), frozenset({"item"}), "item", "zh_longest", 1),
)

_PANEL_CONTEXT_HINTS: Tuple[str, ...] = ("面板", "属性", "加成", "数值", "词条")
_ITEM_CONTEXT_HINTS: Tuple[str, ...] = ("道具", "礼物", "物品", "材料")
_DAMAGE_PANEL_FIELDS: FrozenSet[str] = frozenset(
    {"stat.normal_damage", "stat.skill_damage", "stat.ult_damage"}
)
_CANONICAL_PANEL_ORDER: Tuple[str, ...] = (
    "stat.hp",
    "stat.attack",
    "stat.defense",
    "stat.crit_rate",
    "stat.crit_dmg",
    "stat.toughness",
    "stat.normal_damage",
    "stat.skill_damage",
    "stat.ult_damage",
)


def _mask_protected_spans(text: str, protected_spans: Sequence[Tuple[int, int]]) -> str:
    if not protected_spans:
        return text
    chars = list(text)
    length = len(chars)
    for raw_start, raw_end in protected_spans:
        start = max(0, int(raw_start))
        end = min(length, int(raw_end))
        for idx in range(start, end):
            chars[idx] = "\x00"
    return "".join(chars)


def _rule_matches_context(
    rule: _FieldRule,
    *,
    entity_kind: Optional[str],
    has_panel_hint: bool,
    has_item_hint: bool,
) -> bool:
    if rule.kinds and entity_kind is not None and entity_kind not in rule.kinds:
        return False
    ctx = rule.context
    if ctx == "ability":
        if entity_kind is not None and entity_kind != "traveler":
            return False
    elif ctx == "panel":
        if entity_kind == "item":
            return False
        if (
            entity_kind == "traveler"
            and set(rule.targets).issubset(_DAMAGE_PANEL_FIELDS)
            and "加成" not in rule.alias
            and not rule.alias.startswith("stat.")
            and not has_panel_hint
        ):
            return False
    elif ctx == "item":
        if entity_kind is not None and entity_kind != "item":
            return False
        if rule.alias == "效果" and entity_kind != "item" and not has_item_hint:
            return False
    elif ctx == "position":
        if any(t.startswith("sigil.") for t in rule.targets) and entity_kind not in (None, "sigil"):
            return False
    return True


def _compile_rule_pattern(alias: str, boundary: str) -> re.Pattern[str]:
    escaped = re.escape(alias)
    if boundary == "ascii_word":
        return re.compile(rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])", re.IGNORECASE)
    prefix = r"(?<![A-Za-z0-9_])" if alias and alias[0].isascii() and (alias[0].isalnum() or alias[0] == "_") else ""
    suffix = r"(?![A-Za-z0-9_])" if alias and alias[-1].isascii() and (alias[-1].isalnum() or alias[-1] == "_") else ""
    return re.compile(f"{prefix}{escaped}{suffix}", re.IGNORECASE)


def normalize_query_fields(
    text: str,
    *,
    entity_kind: Optional[str] = None,
    protected_spans: Sequence[Tuple[int, int]] = (),
    glossary: Sequence[Mapping[str, Any]] = (),
) -> List[str]:
    """统一抽取问句中的结构化字段（尊重保护跨度、C5 glossary 词界与实体类型）。"""
    raw = str(text or "")
    if not raw:
        return []

    masked = _mask_protected_spans(raw, protected_spans)
    has_panel_hint = any(hint in masked for hint in _PANEL_CONTEXT_HINTS)
    has_item_hint = any(hint in masked for hint in _ITEM_CONTEXT_HINTS)

    analogy_aliases: Set[str] = set()
    glossary_rules: List[_FieldRule] = []
    glossary_alias_norms: Set[str] = set()

    for entry in glossary:
        if not isinstance(entry, Mapping):
            continue
        alias = str(entry.get("alias") or "").strip()
        if not alias:
            continue
        alias_norm = norm_key(alias)
        relation = str(entry.get("relation") or "").strip()
        if relation == "analogy_only":
            analogy_aliases.add(alias_norm)
            continue
        if relation != "exact":
            continue
        raw_targets = entry.get("targets") or ()
        field_targets = tuple(
            str(t.get("value")).strip()
            for t in raw_targets
            if isinstance(t, Mapping) and t.get("kind") == "field" and str(t.get("value") or "").strip()
        )
        if not field_targets:
            continue
        kinds = frozenset(
            str(k).strip() for k in (entry.get("kinds") or ()) if str(k).strip()
        )
        context = str(entry.get("context") or "any").strip() or "any"
        boundary = str(entry.get("boundary") or "").strip()
        if boundary not in ("ascii_word", "zh_longest"):
            boundary = "ascii_word" if alias.isascii() and any(c.isalnum() for c in alias) else "zh_longest"
        is_specific = any(
            t.startswith("traveler.ability.") for t in field_targets
        )
        glossary_alias_norms.add(alias_norm)
        glossary_rules.append(
            _FieldRule(
                alias=alias,
                targets=field_targets,
                kinds=kinds,
                context=context,
                boundary=boundary,
                priority=2,
                is_specific_ability=is_specific,
            )
        )

    rules: List[_FieldRule] = list(glossary_rules)
    for builtin in _BUILTIN_FIELD_RULES:
        bnorm = norm_key(builtin.alias)
        if bnorm in analogy_aliases or bnorm in glossary_alias_norms:
            continue
        rules.append(builtin)

    candidates: List[Tuple[int, int, _FieldRule]] = []
    for rule in rules:
        if not _rule_matches_context(
            rule,
            entity_kind=entity_kind,
            has_panel_hint=has_panel_hint,
            has_item_hint=has_item_hint,
        ):
            continue
        pattern = _compile_rule_pattern(rule.alias, rule.boundary)
        for match in pattern.finditer(masked):
            candidates.append((match.start(), match.end(), rule))

    if not candidates:
        return []

    candidates.sort(key=lambda item: (-(item[1] - item[0]), -item[2].priority, item[0]))
    covered = [False] * len(masked)
    accepted: List[Tuple[int, int, _FieldRule]] = []
    for start, end, rule in candidates:
        if any(covered[start:end]):
            continue
        for pos in range(start, end):
            covered[pos] = True
        accepted.append((start, end, rule))

    accepted.sort(key=lambda item: (item[0], item[1]))

    out: List[str] = []
    for idx, (start, _end, rule) in enumerate(accepted):
        if rule.targets == ("traveler.ability",) and rule.alias == "技能" and idx > 0:
            prev_start, prev_end, prev_rule = accepted[idx - 1]
            if prev_rule.is_specific_ability and masked[prev_end:start].strip() in ("", "的"):
                continue
        for fk in rule.targets:
            if fk not in out:
                out.append(fk)
    return out


def panel_fields_for_entity(
    conn: sqlite3.Connection,
    entity_id: int,
    entity_kind: str,
) -> List[str]:
    """仅在明确为旅人或秘纹时，展开该实体在库中实际拥有的 `stat.*` 字段组。"""
    if entity_kind not in ("traveler", "sigil"):
        return []
    if entity_kind == "sigil" and schema_version(conn) >= 3:
        rows = conn.execute(
            "SELECT DISTINCT fact.field_key, fact.content_id "
            "FROM fact JOIN article ON article.content_id = fact.content_id "
            "WHERE fact.entity_id=? AND fact.field_key LIKE 'stat.%' "
            "AND fact.source=? AND article.source=?",
            (int(entity_id), SOURCE_GAMEKEE, SOURCE_GAMEKEE),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT DISTINCT field_key, content_id FROM fact "
            "WHERE entity_id=? AND field_key LIKE 'stat.%'",
            (int(entity_id),),
        ).fetchall()
    found: List[str] = []
    for row in rows:
        if entity_kind == "sigil" and is_wiki_content_id(int(row["content_id"])):
            continue
        fk = str(row["field_key"])
        if fk not in found:
            found.append(fk)
    rank = {fk: idx for idx, fk in enumerate(_CANONICAL_PANEL_ORDER)}
    return sorted(found, key=lambda fk: (rank.get(fk, len(_CANONICAL_PANEL_ORDER)), fk))


_POTENTIAL_KIND_ALIASES: Dict[str, str] = {
    "core": "core",
    "核心": "core",
    "核心潜能": "core",
    "rare": "rare",
    "稀有": "rare",
    "稀有潜能": "rare",
    "高稀有度": "rare",
    "高稀有度潜能": "rare",
    "normal": "normal",
    "普通": "normal",
    "普通潜能": "normal",
}
_POTENTIAL_SLOT_ALIASES: Dict[str, str] = {
    "主控": "主控",
    "主控位": "主控",
    "主控潜能": "主控",
    "main": "主控",
    "前台": "主控",
    "援护": "援护",
    "援护位": "援护",
    "援护潜能": "援护",
    "support": "援护",
    "后台": "援护",
    "通用": "通用",
    "universal": "通用",
}
_POTENTIAL_PTR_RE = re.compile(r"^/potentials/(\d+)(?:/|$)")
_POTENTIAL_ORDER_NOTE = "按图鉴收录顺序，不承诺游戏内 UI 顺序"


def _normalize_potential_kind(raw: Any) -> Optional[str]:
    text = str(raw or "").strip()
    if not text:
        return None
    return _POTENTIAL_KIND_ALIASES.get(text) or _POTENTIAL_KIND_ALIASES.get(norm_key(text))


def _normalize_potential_slot(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    mapped = _POTENTIAL_SLOT_ALIASES.get(text) or _POTENTIAL_SLOT_ALIASES.get(norm_key(text))
    if mapped:
        return mapped
    if "主控" in text:
        return "主控"
    if "援护" in text:
        return "援护"
    return text


def select_potential_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    names: Sequence[str] = (),
    kinds: Sequence[str] = (),
    builds: Sequence[str] = (),
    slots: Sequence[str] = (),
    ordinal: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """按潜能名称、类别、流派、槽位与可选图鉴来源序过滤潜能行（不合并倍率）。"""
    if not rows:
        return []

    wanted_names = [norm_key(str(n)) for n in names if str(n).strip()]
    wanted_kinds = {
        k
        for k in (_normalize_potential_kind(raw) for raw in kinds)
        if k is not None
    }
    wanted_builds = [norm_key(str(b)) for b in builds if str(b).strip()]
    wanted_slots = [
        _normalize_potential_slot(s) for s in slots if str(s).strip()
    ]

    prepared: List[Dict[str, Any]] = []
    for raw_row in rows:
        item = dict(raw_row)
        raw_extra = item.get("extra")
        if isinstance(raw_extra, Mapping):
            extra: Dict[str, Any] = dict(raw_extra)
        elif isinstance(item.get("extra_json"), str) and item["extra_json"]:
            try:
                parsed_extra = json.loads(item["extra_json"])
                extra = parsed_extra if isinstance(parsed_extra, dict) else {}
            except (json.JSONDecodeError, TypeError):
                extra = {}
        else:
            extra = {}

        qual = str(item.get("qualifier") or "")
        qual_pot = parse_qualifier(qual).get("potential", "")
        qual_parts = qual_pot.split("/") if qual_pot else []

        pot_name = str(extra.get("name") or item.get("name") or "").strip()
        if not pot_name and len(qual_parts) >= 3:
            pot_name = qual_parts[2].strip()
        pot_kind = (
            potential_kind_of(extra)
            or _normalize_potential_kind(item.get("tag_kind"))
            or _normalize_potential_kind(item.get("tag"))
        )
        pot_build = str(extra.get("build") or item.get("build") or "").strip()
        if not pot_build and len(qual_parts) >= 2:
            pot_build = qual_parts[1].strip()
        pot_slot_raw = str(
            extra.get("slot")
            or item.get("slot")
            or extra.get("effect")
            or item.get("effect")
            or (qual_parts[0] if qual_parts else "")
        ).strip()
        pot_slot = _normalize_potential_slot(pot_slot_raw)

        src_path = str(item.get("source_path") or "")
        ptr_match = _POTENTIAL_PTR_RE.match(src_path)
        ptr_idx: Optional[int] = int(ptr_match.group(1)) if ptr_match else None
        raw_wiki_order = extra.get("wiki_order")
        if raw_wiki_order is None:
            raw_wiki_order = extra.get("order")
        if raw_wiki_order is None:
            raw_wiki_order = item.get("wiki_order")
        if raw_wiki_order is None:
            raw_wiki_order = item.get("order")
        explicit_order = (
            int(raw_wiki_order)
            if isinstance(raw_wiki_order, int) and not isinstance(raw_wiki_order, bool)
            else None
        )
        raw_ord = item.get("ordinal") if item.get("ordinal") is not None else extra.get("ordinal")
        row_ord = (
            int(raw_ord)
            if isinstance(raw_ord, int) and not isinstance(raw_ord, bool) and raw_ord >= 0
            else None
        )

        group_key: str
        if qual_pot:
            group_key = qual_pot
        elif ptr_idx is not None:
            group_key = f"ptr:{ptr_idx}"
        elif pot_name:
            group_key = f"name:{pot_slot}:{pot_build}:{pot_name}"
        else:
            group_key = f"row:{len(prepared)}"

        item["extra"] = extra
        prepared.append(
            {
                "row": item,
                "name": pot_name,
                "name_norm": norm_key(pot_name),
                "kind": pot_kind,
                "build_norm": norm_key(pot_build),
                "slot_raw": pot_slot_raw,
                "slot": pot_slot,
                "group_key": group_key,
                "ptr_idx": ptr_idx,
                "explicit_order": explicit_order,
                "row_ord": row_ord,
                "order_unreliable": item.get("order_reliable") is False or extra.get("order_reliable") is False,
            }
        )

    filtered: List[Dict[str, Any]] = []
    for rec in prepared:
        if wanted_kinds and rec["kind"] not in wanted_kinds:
            continue
        if wanted_builds and not any(
            wb == rec["build_norm"] or wb in rec["build_norm"] for wb in wanted_builds
        ):
            continue
        if wanted_slots and not any(
            ws == rec["slot"] or ws in rec["slot_raw"] for ws in wanted_slots
        ):
            continue
        filtered.append(rec)

    if wanted_names:
        exact_hits = [rec for rec in filtered if rec["name_norm"] in wanted_names]
        if exact_hits:
            filtered = exact_hits
        else:
            filtered = [
                rec for rec in filtered if any(wn in rec["name_norm"] for wn in wanted_names)
            ]

    if not filtered:
        return []

    if ordinal is None:
        return [rec["row"] for rec in filtered]

    if ordinal < 1:
        return []

    # 仅在全部候选都能确认源自图鉴列表且保留来源序时才按 1-based 序号挑选
    has_unreliable = any(rec["order_unreliable"] for rec in filtered)
    all_have_source_ptr = all(rec["ptr_idx"] is not None for rec in filtered)
    all_have_explicit_order = all(rec["explicit_order"] is not None for rec in filtered)
    all_have_positive_ord = all(
        rec["row_ord"] is not None and rec["row_ord"] > 0 for rec in filtered
    )
    if has_unreliable or not (all_have_source_ptr or all_have_explicit_order or all_have_positive_ord):
        return []

    grouped: Dict[str, List[Dict[str, Any]]] = {}
    group_order_key: Dict[str, Tuple[int, int]] = {}
    for idx, rec in enumerate(filtered):
        gk = rec["group_key"]
        grouped.setdefault(gk, []).append(rec)
        primary_pos = (
            rec["ptr_idx"]
            if rec["ptr_idx"] is not None
            else (rec["explicit_order"] if rec["explicit_order"] is not None else rec["row_ord"])
        )
        key_pair = (int(primary_pos), idx)
        if gk not in group_order_key or key_pair < group_order_key[gk]:
            group_order_key[gk] = key_pair

    if not all_have_source_ptr and not all_have_explicit_order:
        # 若所有不同潜能分组共享相同的 ordinal（如全为 1），说明只是占位序，不瞎猜
        distinct_primaries = {group_order_key[gk][0] for gk in grouped}
        if len(grouped) > 1 and len(distinct_primaries) <= 1:
            return []

    ordered_groups = sorted(grouped.keys(), key=lambda gk: group_order_key[gk])
    if ordinal > len(ordered_groups):
        return []

    chosen_group = grouped[ordered_groups[ordinal - 1]]
    out: List[Dict[str, Any]] = []
    for rec in chosen_group:
        row_copy = dict(rec["row"])
        extra_copy = dict(row_copy["extra"])
        extra_copy["order_basis"] = "wiki_source_order"
        extra_copy["order_note"] = _POTENTIAL_ORDER_NOTE
        extra_copy["wiki_ordinal"] = ordinal
        row_copy["extra"] = extra_copy
        row_copy["order_basis"] = "wiki_source_order"
        row_copy["order_note"] = _POTENTIAL_ORDER_NOTE
        row_copy["wiki_ordinal"] = ordinal
        out.append(row_copy)
    return out


# ---------------------------------------------------------------- 等级裁定（两条链共用）
#
# 先识别问的是哪个字段，再把等级挂到那个字段：整句最后一个数字从不套给所有问题。
# 缺省档只按「字段所属等级轴」取，显式档位缺失一律不换邻档。

AXIS_PANEL = "panel"
AXIS_ABILITY = "ability"
AXIS_POTENTIAL = "potential"
AXIS_TALENT = "talent"
AXIS_MAIN_EFFECT = "main_effect"
AXIS_SECONDARY_EFFECT = "secondary_effect"
AXIS_SUB_EFFECT = "sub_effect"
AXIS_NONE = "none"

# 各轴的缺省档（计划 §3 / C2）：面板 90、能力 10、主位效果 1、协奏 1、辅位 0、核心潜能 10、稀有/普通 6。
DEFAULT_LEVELS: Dict[str, Optional[int]] = {
    AXIS_PANEL: 90,
    AXIS_ABILITY: 10,
    AXIS_POTENTIAL: 10,          # 仅核心潜能；稀有/普通另有 6
    AXIS_MAIN_EFFECT: 1,
    AXIS_SECONDARY_EFFECT: 1,
    AXIS_TALENT: None,           # 天赋无等级轴
    AXIS_SUB_EFFECT: 0,          # 辅位默认 0 级（C2 冻结默认档）
    AXIS_NONE: None,
}
# 只有潜能允许「未报等级时向下取最近已有档」；其余有等级轴一律严格不降档。
_STRICT_DEFAULT_AXES = (
    AXIS_PANEL,
    AXIS_ABILITY,
    AXIS_MAIN_EFFECT,
    AXIS_SECONDARY_EFFECT,
    AXIS_SUB_EFFECT,
)

_POTENTIAL_CORE = "core"
_POTENTIAL_RARE = "rare"
_POTENTIAL_NORMAL = "normal"

_ABILITY_SLOTS = ("normal", "main", "support", "ultimate")
_ABILITY_SLOT_LABELS = {"normal": "普攻", "main": "主控技", "support": "援护技", "ultimate": "绝招"}


def axis_for_field(field_key: str) -> str:
    """字段 → 等级轴。梯度不属于同一轴的对象不会被错误地互相借档。"""
    if field_key.startswith("stat."):
        return AXIS_PANEL
    if field_key.startswith("traveler.ability"):
        return AXIS_ABILITY
    if field_key == "traveler.potential":
        return AXIS_POTENTIAL
    if field_key == "skill.talent":
        return AXIS_TALENT
    if field_key == "sigil.main_effect":
        return AXIS_MAIN_EFFECT
    if field_key in ("sigil.secondary_effect", "sigil.secondary_condition"):
        return AXIS_SECONDARY_EFFECT
    if field_key == "sigil.sub_effect":
        return AXIS_SUB_EFFECT
    return AXIS_NONE


@dataclass(slots=True)
class LevelDecision:
    """某组事实应取的档位。

    `levels == (None,)` 表示这一轴不取等级（天赋/辅位/固定描述的核心潜能）；
    `levels == ()` 表示显式档位缺失且不换邻档，本次不取任何档。
    """

    axis: str
    levels: Tuple[Optional[int], ...]
    explicit: bool
    note: str = ""
    missing: Tuple[int, ...] = ()


def levels_text(levels: Sequence[int]) -> str:
    return "、".join(f"Lv.{level}" for level in levels) if levels else "无"


def decide_levels(
    axis: str,
    available: Sequence[int],
    *,
    explicit: Sequence[int] = (),
    potential_kind: Optional[str] = None,
    tier_count: Optional[int] = None,
    want_max: bool = False,
    note_levels: Optional[Dict[str, int]] = None,
    gates: Optional[Dict[int, str]] = None,
) -> LevelDecision:
    """按字段等级轴裁定应取的档位。

    - 显式档位缺失：不换邻档，返回可查档位；
    - 未报等级：面板/能力/秘纹效果按固定缺省（严格，不降档）；
      潜能才允许向下取最近已有档并注明「图鉴最高到 N」；
    - 无分级核心潜能与辅位不标等级。
    """
    avail = sorted({int(level) for level in available if isinstance(level, int)})
    if axis in (AXIS_NONE, AXIS_TALENT):
        return LevelDecision(axis, (None,), False, "")
    if not avail:
        # 该条来源本来就没有等级轴（旧代 GameKee 的秘纹效果、能力都是整条描述）：
        # 按固定描述给值，不把「没有等级轴」报成「该档缺失」。
        return LevelDecision(axis, (None,), bool(explicit), "该条来源没有等级轴，按固定描述给值")

    if want_max:
        return LevelDecision(axis, (avail[-1],), True, "")

    if explicit:
        missing = tuple(level for level in explicit if level not in avail)
        kept = tuple(level for level in explicit if level in avail)
        note = ""
        if missing:
            note = (
                f"该等级不在本页等级表内：请求的 {levels_text(missing)} 没有该档，"
                f"不换邻档；可查档位：{levels_text(avail)}"
            )
        return LevelDecision(axis, kept, True, note, missing)

    if axis == AXIS_POTENTIAL and (potential_kind == _POTENTIAL_CORE and tier_count == 1):
        return LevelDecision(axis, (None,), False, "该条核心潜能不分级，按固定描述给值")

    if axis == AXIS_POTENTIAL:
        default = 6 if potential_kind in (_POTENTIAL_RARE, _POTENTIAL_NORMAL) else 10
        if default in avail:
            return LevelDecision(axis, (default,), False, "")
        if avail and avail[-1] < default:
            top = avail[-1]
            return LevelDecision(axis, (top,), False, f"图鉴最高到{top}")
        return LevelDecision(
            axis, (), False,
            f"该条没有 Lv.{default} 档，也不向上借档；可查档位：{levels_text(avail)}",
        )

    default = DEFAULT_LEVELS[axis]
    if axis == AXIS_SECONDARY_EFFECT and note_levels and gates:
        # 音符等级报齐时，取满足全部门槛的最高档；都不满足答未激活（不推断实际激活）
        satisfied = [
            level
            for level, gate in gates.items()
            if level in avail and resonance_active(gate, note_levels) is True
        ]
        if satisfied:
            return LevelDecision(axis, (max(satisfied),), False, "")
        if all(resonance_active(gate, note_levels) is not None for gate in gates.values()):
            return LevelDecision(axis, (), False, "所报音符等级不满足任何一档门槛，未激活")
    if default in avail:
        return LevelDecision(axis, (default,), False, "")
    if axis in _STRICT_DEFAULT_AXES:
        return LevelDecision(
            axis, (), False,
            f"该条没有 Lv.{default} 档，不套用潜能的降档规则；可查档位：{levels_text(avail)}",
        )
    return LevelDecision(axis, (), False, f"可查档位：{levels_text(avail)}")


@dataclass(slots=True)
class NoteInput:
    """问句中解析出的音符等级输入（原串半开跨度 + 规范映射 + 冲突音符集合）。"""

    spans: Tuple[Tuple[int, int, str, int], ...] = ()
    levels: Dict[str, int] = field(default_factory=dict)
    conflicts: FrozenSet[str] = frozenset()


_CANONICAL_NOTE_ALT = "|".join(
    re.escape(note)
    for note in sorted(what_sigil_contract.CANONICAL_NOTES, key=len, reverse=True)
)
_SIGIL_NOTE_SPAN_RE = re.compile(
    rf"(?P<note>{_CANONICAL_NOTE_ALT})"
    r"(?:"
    r"(?:\s*(?:≥|>=|>|=|:|：|为))?\s*(?:lv\.?\s*(?P<lv_a>[0-9０-９]+)(?:\s*级)?|(?P<lv_b>[0-9０-９]+)\s*级)"
    r"|"
    r"\s*(?:≥|>=|>|=|:|：)\s*(?P<lv_c>[0-9０-９]+)(?![0-9０-９个枚层段%％点秒次名位档])"
    r"|"
    r"\s*(?P<lv_d>[0-9０-９]+)(?=$|[\s、,，;；。?？!！)）\]】和与及])"
    r")",
    re.IGNORECASE,
)
_NOTE_LEVEL_RE = re.compile(
    r"(?P<name>[^\s≥>:：、,，;；]*之音)\s*(?P<op>≥|>=|>)\s*(?:lv\.?\s*)?(?P<level>\d{1,3})", re.I
)


def parse_sigil_note_spans(text: str) -> NoteInput:
    """在原串上基于 13 种规范音符做最长精确匹配，返回半开跨度、映射与重复冲突集合。"""
    raw = str(text or "")
    if not raw:
        return NoteInput()

    spans: List[Tuple[int, int, str, int]] = []
    levels: Dict[str, int] = {}
    conflicts: Set[str] = set()

    for match in _SIGIL_NOTE_SPAN_RE.finditer(raw):
        note_name = match.group("note")
        raw_num = (
            match.group("lv_a")
            or match.group("lv_b")
            or match.group("lv_c")
            or match.group("lv_d")
        )
        if not raw_num:
            continue
        level = int(unicodedata.normalize("NFKC", raw_num))
        spans.append((match.start(), match.end(), note_name, level))
        if note_name in conflicts:
            continue
        if note_name in levels:
            if levels[note_name] != level:
                conflicts.add(note_name)
                levels.pop(note_name, None)
        else:
            levels[note_name] = level

    return NoteInput(
        spans=tuple(spans),
        levels=levels,
        conflicts=frozenset(conflicts),
    )


def parse_note_levels(query: str) -> Dict[str, int]:
    """问句里给出的音符等级：`水之音30级` / `水之音≥Lv.30` → `{'水之音': 30}`。"""
    return dict(parse_sigil_note_spans(query).levels)


def strip_note_levels(query: str, *, note_input: Optional[NoteInput] = None) -> str:
    """按精确半开跨度去掉音符等级，仅剥除音符跨度，不误吞书名号、主体名或效果叠层数字。"""
    raw = str(query or "")
    if not raw:
        return ""
    if note_input is None:
        note_input = parse_sigil_note_spans(raw)
    if not note_input.spans:
        return re.sub(r"\s+", " ", raw).strip()
    parts: List[str] = []
    cursor = 0
    for start, end, _note_name, _level in note_input.spans:
        if start > cursor:
            parts.append(raw[cursor:start])
        parts.append(" ")
        cursor = max(cursor, end)
    if cursor < len(raw):
        parts.append(raw[cursor:])
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _gate_requirements(gate: str) -> List[Tuple[str, str, int]]:
    """`技巧之音≥Lv.10、地之音>Lv.10` → `[('技巧之音', '>=', 10), ('地之音', '>', 10)]`。"""
    out: List[Tuple[str, str, int]] = []
    for match in _NOTE_LEVEL_RE.finditer(gate or ""):
        name = match.group("name").strip()
        if not name:
            continue
        raw_op = match.group("op")
        op = ">=" if raw_op in ("≥", ">=") else ">"
        out.append((name, op, int(match.group("level"))))
    return out


def resonance_active(gate: str, note_levels: Dict[str, int]) -> Optional[bool]:
    """协奏是否激活（旧字符串接口）：门槛全部报齐才判，严格区分 `>` 与 `>=`。"""
    required = _gate_requirements(gate)
    if not required:
        return None
    if any(name not in note_levels for name, _op, _lv in required):
        return None
    return all(
        (note_levels[name] > level if op == ">" else note_levels[name] >= level)
        for name, op, level in required
    )


def parse_qualifier(qualifier: str) -> Dict[str, str]:
    """`potential:主控/流派/名;level:10` → `{'potential': ..., 'level': '10'}`。"""
    parts: Dict[str, str] = {}
    for chunk in (qualifier or "").split(";"):
        key, _, value = chunk.partition(":")
        if key:
            parts[key.strip()] = value.strip()
    return parts


def qualifier_level(qualifier: str) -> Optional[int]:
    raw = parse_qualifier(qualifier).get("level")
    if raw is None or not raw.isdigit():
        return None
    return int(raw)


def qualifier_group(qualifier: str) -> str:
    """去掉 level 轴后的子项标识：同一子项的档位集合才是可裁定范围。"""
    parts = parse_qualifier(qualifier)
    parts.pop("level", None)
    return ";".join(f"{key}:{value}" for key, value in parts.items())


def potential_kind_of(extra: Dict[str, Any]) -> Optional[str]:
    """潜能类别：核心 / 稀有（`高稀有度潜能` 归稀有）/ 普通；保留原始标签。"""
    kind = str(extra.get("tag_kind") or "").strip()
    if kind in (_POTENTIAL_CORE, _POTENTIAL_RARE, _POTENTIAL_NORMAL):
        return kind
    tag = str(extra.get("tag") or "").strip()
    if tag == "核心潜能":
        return _POTENTIAL_CORE
    if tag in ("高稀有度潜能", "稀有潜能"):
        return _POTENTIAL_RARE
    if tag == "普通潜能":
        return _POTENTIAL_NORMAL
    return None


# ---- 问句 → 字段/等级挂载（自然语言链与精确链共用同一解析）

_LEVEL_TOKEN_RE = re.compile(
    r"(?:(?<![A-Za-z])(?:lv\.?|level)\s*(\d{1,3})(?:\s*(?:级|档))?|"
    r"(\d{1,3})\s*(?:级|lv\b|档))",
    re.I,
)
_RANGE_CONNECTOR_RE = re.compile(r"^(?:到|至|-|~|～|—|－|至满)$")

_AXIS_HINT_TABLE: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    ("普攻", AXIS_ABILITY),
    ("主控技", AXIS_ABILITY),
    ("援护技", AXIS_ABILITY),
    ("绝招", AXIS_ABILITY),
    ("能力", AXIS_ABILITY),
    ("技能", AXIS_ABILITY),
    ("协奏", AXIS_SECONDARY_EFFECT),
    ("主位效果", AXIS_MAIN_EFFECT),
    ("主位", AXIS_MAIN_EFFECT),
    ("辅位", AXIS_SUB_EFFECT),
    ("潜能", AXIS_POTENTIAL),
    ("天赋", AXIS_TALENT),
    ("面板", AXIS_PANEL),
    ("属性", AXIS_PANEL),
    ("攻击", AXIS_PANEL),
    ("生命", AXIS_PANEL),
    ("防御", AXIS_PANEL),
    ("暴击", AXIS_PANEL),
    ("韧性", AXIS_PANEL),
)


@dataclass(slots=True)
class LevelPlan:
    """一条问句的等级挂载结果：每个字段各自的显式档位（未涉及则为空）。"""

    by_field: Dict[str, List[int]] = field(default_factory=dict)
    by_axis: Dict[str, List[int]] = field(default_factory=dict)
    compare: bool = False

    def levels_for(self, field_key: str) -> List[int]:
        if field_key in self.by_field:
            return list(self.by_field[field_key])
        return list(self.by_axis.get(axis_for_field(field_key), []))

    def axis_levels(self, axis: str) -> List[int]:
        return list(self.by_axis.get(axis, []))


def _axis_at(query: str, start: int, end: int) -> Optional[str]:
    """数字附近最近的等级轴词；窗口外不猜。"""
    window = query[max(0, start - 14): min(len(query), end + 14)]
    best: Optional[Tuple[int, str]] = None
    for word, axis in _AXIS_HINT_TABLE:
        pos = window.find(word)
        while pos >= 0:
            distance = abs(pos - (start - max(0, start - 14)))
            if best is None or distance < best[0]:
                best = (distance, axis)
            pos = window.find(word, pos + 1)
    return best[1] if best else None


def plan_levels(
    fields: Sequence[str],
    raw_levels: Sequence[int] = (),
    query: str = "",
) -> LevelPlan:
    """把问句里的等级挂到具体字段上。

    - 先按「数字附近出现的轴词」分派；同一问句混问不同等级轴时各挂各的；
    - `从 X 到 Y`/`X–Y`/`X级升到Y级` 视为同一轴上的两端比较；
    - 整句只剩一个轴（或请求字段只落在一个轴）时才把剩余数字挂到那个轴，
      否则**不把数字套给不相关的字段**。
    """
    plan = LevelPlan()
    text = (query or "").strip()
    explicit_levels = [int(level) for level in raw_levels]

    if text:
        matches = list(_LEVEL_TOKEN_RE.finditer(text))
        assigned: List[Tuple[int, str]] = []
        for match in matches:
            level = int(match.group(1) or match.group(2))
            axis = _axis_at(text, match.start(), match.end())
            if axis is None:
                continue
            assigned.append((level, axis))
        for level, axis in assigned:
            plan.by_axis.setdefault(axis, [])
            if level not in plan.by_axis[axis]:
                plan.by_axis[axis].append(level)
        if len(assigned) >= 2:
            for index in range(len(matches) - 1):
                left = text[matches[index].end(): matches[index + 1].start()].strip()
                if _RANGE_CONNECTOR_RE.match(left):
                    plan.compare = True
                    break
        # 数字都没挂上轴：只有请求字段同属一个轴时才挂（避免整句末位数字通吃）
        if not plan.by_axis and explicit_levels:
            axes = {axis_for_field(field) for field in fields} - {AXIS_NONE, AXIS_TALENT}
            if len(axes) == 1:
                plan.by_axis[axes.pop()] = list(explicit_levels)
        elif not plan.by_axis and matches:
            axes = {axis_for_field(field) for field in fields} - {AXIS_NONE, AXIS_TALENT}
            if len(axes) == 1:
                axis = axes.pop()
                plan.by_axis[axis] = [int(m.group(1) or m.group(2)) for m in matches]
                plan.compare = plan.compare or len(matches) >= 2

    if explicit_levels and not plan.by_axis:
        axes = {axis_for_field(field) for field in fields} - {AXIS_NONE, AXIS_TALENT}
        if len(axes) == 1:
            plan.by_axis[axes.pop()] = list(explicit_levels)
        elif AXIS_PANEL in axes:
            # 精确链的 intent.levels 历史上始终指面板档位：多轴混问时只挂面板
            plan.by_axis[AXIS_PANEL] = list(explicit_levels)
    plan.compare = plan.compare or any(len(levels) >= 2 for levels in plan.by_axis.values())
    return plan


def expand_fields(fields: Sequence[str]) -> List[str]:
    """`traveler.ability` 这类伞名展开成真实 field_key；其余原样。"""
    out: List[str] = []
    for raw in fields:
        key = resolve_field(raw) or raw
        if key == "traveler.ability":
            expanded = [f"traveler.ability.{slot}" for slot in _ABILITY_SLOTS]
        elif key == "traveler.potential":
            expanded = ["traveler.potential"]
        else:
            expanded = [key]
        for item in expanded:
            if item not in out:
                out.append(item)
    return out


# ---------------------------------------------------------------- 实体识别


def load_alias_index(conn: sqlite3.Connection) -> Dict[str, List[Dict[str, Any]]]:
    """`alias_norm → [实体信息]`。同名多实体全部保留，不按板块顺序挑第一条。"""
    index: Dict[str, List[Dict[str, Any]]] = {}
    rows = conn.execute(
        """
        SELECT a.alias_norm, a.origin, e.entity_id, e.kind, e.canonical_name, e.content_id
        FROM alias a JOIN entity e ON e.entity_id = a.entity_id
        ORDER BY length(a.alias_norm) DESC, e.entity_id
        """
    )
    for row in rows:
        index.setdefault(row["alias_norm"], []).append(
            {
                "entity_id": row["entity_id"],
                "kind": row["kind"],
                "canonical_name": row["canonical_name"],
                "content_id": row["content_id"],
                "origin": row["origin"],
            }
        )
    return index


def find_entities(
    index: Dict[str, List[Dict[str, Any]]], text: str, *, kind: Optional[str] = None
) -> List[Dict[str, Any]]:
    """最长匹配扫描：先试整串，再逐步截短；命中即停（长名优先）。

    同一名称指向多个实体时**返回全部候选**，`kind` 只作过滤，不作排序偏好。
    整串与所有子串都没命中时，再做一次「别名以查询串开头」的匹配——这样「魔王」
    能落到「魔王(女)」「魔王(男)」两条候选上，而不是报「未收录」再猜一个。
    """
    query = norm_key(text)
    if not query:
        return []
    for length in range(len(query), 0, -1):
        candidates: List[Dict[str, Any]] = []
        for start in range(0, len(query) - length + 1):
            probe = query[start:start + length]
            for hit in index.get(probe, []):
                if kind and hit["kind"] != kind:
                    continue
                if hit not in candidates:
                    candidates.append(hit)
        if candidates:
            return candidates
    if len(query) >= 2:
        candidates = []
        for alias_norm, hits in index.items():
            if not alias_norm.startswith(query) or alias_norm == query:
                continue
            for hit in hits:
                if kind and hit["kind"] != kind:
                    continue
                if hit not in candidates:
                    candidates.append(hit)
        if candidates:
            return candidates
    return []


# ---------------------------------------------------------------- 查询入口


def run_query(conn: sqlite3.Connection, intent: Dict[str, Any]) -> QueryResult:
    if not isinstance(intent, dict):
        return QueryResult("unknown", "invalid_intent", "intent 必须是对象")
    mode = (intent.get("mode") or "").strip()
    if mode not in ("field", "article", "media", "catalog"):
        return QueryResult(
            mode or "unknown",
            "invalid_intent",
            f"mode 必须是 field/article/media/catalog，收到 {mode!r}",
        )

    subject = intent.get("subject") or {}
    name = ""
    kind = None
    if isinstance(subject, dict):
        name = (subject.get("name") or "").strip()
        kind = (subject.get("kind") or "").strip() or None
    if not name:
        kind = (intent.get("kind") or "").strip() or kind

    if kind == "term" and name:
        # 术语表：`popover-comment` 的 children 是原文、data 是注释，方向不能反
        return _query_term(conn, name)

    if not name:
        # 无名称：article 用原文字面条件；field 用同条条件（对象/属性/槽位/条件）检索；
        # 两者都不允许「猜一个主体」再答。
        if mode == "article":
            return _query_article_by_text(conn, intent, kind)
        conditions = intent.get("conditions") or {}
        if mode == "field" and isinstance(conditions, dict) and conditions:
            return _query_field_by_conditions(conn, intent, kind)
        return QueryResult(
            mode,
            "invalid_intent",
            "intent.subject.name 为空；article 需要原文/条件检索，field 需要 conditions",
        )

    index = load_alias_index(conn)
    hits = find_entities(index, name, kind=kind)
    if not hits and kind:
        # 名称本身有命中、只是种类不同：不能静默返回"未收录"，要把真实种类列出来，
        # 让上层决定是否澄清（例如「琥珀」既有旅人图鉴页也有设计稿页）。
        loose = find_entities(index, name)
        if loose:
            result = QueryResult(
                mode,
                "clarify",
                f"「{name}」有 {len(loose)} 个同名条目，但没有 kind={kind} 的；"
                "请按下列真实种类收窄，或直接指定要到哪一条",
                subject_name=name,
            )
            result.also_named = _multi_entity_note(loose, conn)
            return result
    if not hits:
        result = QueryResult(
            mode,
            "not_found",
            f"资料库未收录「{name}」" + (f"（限定 kind={kind}）" if kind else ""),
            subject_name=name,
        )
        titles = _title_candidates(conn, name, kind, 10)
        if titles:
            result.also_named = [
                {
                    "entity_id": None,
                    "kind": t.entity_kind,
                    "canonical_name": t.title,
                    "content_id": t.content_id,
                    "title": t.title,
                    "category": None,
                    "availability": None,
                }
                for t in titles
            ]
            result.message += f"；标题里出现过 {len(titles)} 次，见 also_named"
        return result

    if mode == "field":
        return _query_field(conn, intent, hits, name)
    if mode == "article":
        # 只给了主体、没给正文/标题线索：按「列出该主体的资料条目」处理（多候选全保留）
        if not (intent.get("query") or intent.get("query_text") or intent.get("text")):
            return _query_subject_catalog(conn, intent, hits, name)
        return _query_article(conn, intent, hits, name)
    if mode == "media":
        return _query_media(conn, intent, hits, name)
    return _query_catalog(conn, intent, hits, name)


def _article_row(conn: sqlite3.Connection, content_id: int) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT content_id,title,title_alt,availability,entity_kind,entity_name,category"
        " FROM article WHERE content_id=?",
        (content_id,),
    ).fetchone()


def _multi_entity_note(
    hits: Sequence[Dict[str, Any]], conn: sqlite3.Connection
) -> List[Dict[str, Any]]:
    """同名多实体时列出全部候选（含可用性与来源），供上层决定是否澄清。

    只列**不同实体**；同一实体的多个别名命中不算多候选。
    """
    out = []
    seen_entities: Set[int] = set()
    for hit in hits:
        if hit["entity_id"] in seen_entities:
            continue
        seen_entities.add(hit["entity_id"])
        row = _article_row(conn, hit["content_id"])
        out.append(
            {
                "entity_id": hit["entity_id"],
                "kind": hit["kind"],
                "canonical_name": hit["canonical_name"],
                "content_id": hit["content_id"],
                "title": (row["title"] or row["title_alt"]) if row else None,
                "title_alt_source": None,
                "availability": row["availability"] if row else None,
                "category": row["category"] if row else None,
            }
        )
    return out


# ---------------------------------------------------------------- mode=field


def _parse_levels(raw_levels: Any) -> Tuple[List[int], Optional[str]]:
    if raw_levels in (None, "", []):
        return [], None
    if isinstance(raw_levels, (int, str)):
        raw_levels = [raw_levels]
    out: List[int] = []
    for raw in raw_levels:
        text = str(raw).strip().lower()
        if text.startswith("lv"):
            text = text[2:]
        try:
            out.append(int(text))
        except ValueError:
            return [], f"levels 含不可解析值 {raw!r}"
    return out, None


def _page_levels(conn: sqlite3.Connection, entity_id: int) -> List[int]:
    rows = conn.execute(
        "SELECT DISTINCT qualifier FROM fact WHERE entity_id=? AND qualifier LIKE 'level:%'",
        (entity_id,),
    )
    out = []
    for row in rows:
        try:
            out.append(int(row["qualifier"].split(":", 1)[1]))
        except (ValueError, IndexError):
            continue
    return sorted(out)


_MAX_TIER_RE = re.compile(r"(?:满叠|满级|最高档|最高级|顶档)")


def plan_max_axes(
    fields: Sequence[str],
    levels_by_axis: Mapping[str, Sequence[int]],
    query: str = "",
    *,
    force_all: bool = False,
) -> Tuple[str, ...]:
    """判定哪些轴请求了「满叠/最高档」（仅在未显式指定该轴等级时生效）。"""
    text = (query or "").strip()
    matches = list(_MAX_TIER_RE.finditer(text)) if text else []
    if not matches and not force_all:
        return ()
    target_axes = [
        ax
        for ax in dict.fromkeys(axis_for_field(f) for f in fields)
        if ax not in (AXIS_NONE, AXIS_TALENT)
    ]
    chosen: List[str] = []
    if matches:
        for match in matches:
            axis = _axis_at(text, match.start(), match.end())
            if axis and axis not in (AXIS_NONE, AXIS_TALENT):
                if not levels_by_axis.get(axis) and axis not in chosen:
                    chosen.append(axis)
    if not chosen and (matches or force_all):
        for ax in target_axes:
            if not levels_by_axis.get(ax) and ax not in chosen:
                chosen.append(ax)
    return tuple(chosen)


def _query_field(
    conn: sqlite3.Connection,
    intent: Dict[str, Any],
    hits: Sequence[Dict[str, Any]],
    name: str,
) -> QueryResult:
    raw_fields = intent.get("fields") or []
    if isinstance(raw_fields, str):
        raw_fields = [raw_fields]
    fields: List[str] = []
    unknown: List[str] = []
    for raw in raw_fields:
        for key in expand_fields([raw]):
            if resolve_field(raw) is None:
                unknown.append(str(raw))
                break
            if key not in fields:
                fields.append(key)
    if not fields:
        return QueryResult(
            "field",
            "clarify",
            "没有可识别的字段" + (f"：{unknown}" if unknown else "；intent.fields 为空"),
            subject_name=name,
            available_fields=sorted(set(FIELD_SYNONYMS.values())),
        )

    wanted_levels, level_error = _parse_levels(intent.get("levels"))
    if level_error:
        return QueryResult("field", "invalid_intent", level_error, subject_name=name)

    # 礼物问题走正向/反向礼物查询：只答具体道具名，不答类别
    if any(field_key in GIFT_FIELDS for field_key in fields):
        return _query_gift(conn, intent, hits, name, fields, wanted_levels)

    raw_query = str(intent.get("query") or intent.get("query_text") or intent.get("text") or "")
    note_input = parse_sigil_note_spans(raw_query)
    stripped_query = strip_note_levels(raw_query)
    plan = plan_levels(fields, wanted_levels, stripped_query)
    want_max = bool(intent.get("max")) or _asks_max_tier(intent)
    max_axes = plan_max_axes(fields, plan.by_axis, stripped_query, force_all=bool(intent.get("max")))
    note_levels = dict(note_input.levels)

    raw_effect_names = intent.get("effect_names") or ()
    if isinstance(raw_effect_names, str):
        explicit_effect_names: Tuple[str, ...] = (raw_effect_names.strip(),) if raw_effect_names.strip() else ()
    else:
        explicit_effect_names = tuple(str(x).strip() for x in raw_effect_names if str(x).strip())

    result = QueryResult("field", "ok", "", subject_name=name)
    result.also_named = _multi_entity_note(hits, conn) if len(hits) > 1 else []

    # 无数据源字段：只标记这一项，其它字段照常返回（不吞掉可查项）
    actionable: List[str] = []
    for f in fields:
        if f in NO_SOURCE_FIELDS:
            result.field_notes.append({"field_key": f, "status": "no_source", "note": NO_SOURCE_FIELDS[f]})
        else:
            actionable.append(f)

    for hit in hits:
        hit_effect_names = explicit_effect_names
        if not hit_effect_names and hit.get("kind") == "sigil" and stripped_query:
            hit_effect_names, _ = match_sigil_effect_names(
                conn,
                int(hit["entity_id"]),
                stripped_query,
                entity_name=str(hit.get("canonical_name") or ""),
            )
        for field_key in actionable:
            axis = axis_for_field(field_key)
            _collect_facts(
                conn,
                result,
                hit,
                field_key,
                plan.levels_for(field_key),
                want_max=want_max or (axis in max_axes),
                note_levels=note_levels,
                note_input=note_input,
                effect_names=hit_effect_names,
            )

    if not result.candidates:
        absent = [n["note"] for n in result.field_notes if n["status"] == "field_absent_at_level"]
        conflict_notes = [n["note"] for n in result.field_notes if n["status"] == "note_conflict"]
        level_notes = [n["note"] for n in result.field_notes if n["status"] == "level_note"]
        invalid_levels: List[int] = []
        for rejected in result.rejected:
            if rejected.get("reason") != "level_not_in_page":
                continue
            raw = rejected.get("level")
            if isinstance(raw, (list, tuple)):
                invalid_levels.extend(int(x) for x in raw)
            elif raw is not None:
                invalid_levels.append(int(raw))
        if result.field_notes and all(n["status"] == "no_source" for n in result.field_notes):
            result.status = "no_source"
            result.message = "；".join(n["note"] for n in result.field_notes)
        elif conflict_notes:
            result.status = "clarify"
            result.message = "；".join(conflict_notes)
        elif result.status == "ok":
            result.status = "not_found"
            if absent:
                result.message = "；".join(absent)
                if invalid_levels:
                    result.message += (
                        f"；另有等级 {sorted(set(invalid_levels))} 不在本页等级表内"
                        f"（可用 {result.available_levels}）"
                    )
            elif level_notes:
                result.message = "；".join(level_notes)
            elif invalid_levels:
                result.message = (
                    f"该等级不在本页等级表内；可用等级：{result.available_levels}（不换邻档）"
                )
            else:
                result.message = f"「{name}」在库中没有这些字段的已核实值：{actionable}"
    else:
        notes = [
            n["note"]
            for n in result.field_notes
            if n["status"] in ("no_source", "field_absent_at_level", "level_note", "note_conflict")
        ]
        if notes:
            result.message = "；".join(notes) + "（其余字段已给出）"

    # 无论查到没查到，都把「这页有哪些结构块、各自指针」带上：缺字段时这是
    # 「原页有什么/没有什么」的证据，而不是一句「没有」。
    _attach_block_evidence(conn, result, hits)
    return result


def _attach_block_evidence(
    conn: sqlite3.Connection, result: QueryResult, hits: Sequence[Dict[str, Any]]
) -> None:
    """把候选文章的块位置写进 `field_notes`，供「原页只有图示/只有所属」这类答复取证。"""
    for hit in hits:
        row = conn.execute(
            "SELECT blocks_json,content_id FROM article WHERE content_id=?",
            (hit["content_id"],),
        ).fetchone()
        if row is None or not row["blocks_json"]:
            continue
        try:
            blocks = json.loads(row["blocks_json"])
        except (json.JSONDecodeError, TypeError):
            # 坏 JSON / 非字符串文本块列：只跳过这条证据；未知编码异常不得被吞成
            # 「没有块证据」（block_evidence 恒空会让「原页只有图示」的答复取证失效）
            continue
        result.field_notes.append(
            {
                "field_key": "blocks",
                "status": "info",
                "note": json.dumps(blocks, ensure_ascii=False),
            }
        )
        result.block_evidence.append({"content_id": row["content_id"], "blocks": blocks})


_FACT_COLUMNS = (
    "fact.field_key,fact.qualifier,fact.ordinal,fact.value_text,"
    "fact.source_path,fact.extra_json,fact.content_id,"
    "article.title,article.title_alt,article.source_url"
)
_FACT_JOIN = " FROM fact JOIN article ON article.content_id=fact.content_id"


def _fact_select(conn: sqlite3.Connection) -> str:
    """事实行投影：v3 起事实自带 `source`；v2 旧代是 GameKee 单源，没有这一列。"""
    if schema_version(conn) >= 3:
        return "SELECT fact.source," + _FACT_COLUMNS + _FACT_JOIN
    return f"SELECT '{SOURCE_GAMEKEE}' AS source," + _FACT_COLUMNS + _FACT_JOIN


def _fact_rows(
    conn: sqlite3.Connection, entity_id: int, field_key: str
) -> List[sqlite3.Row]:
    return conn.execute(
        _fact_select(conn) + " WHERE fact.entity_id=? AND fact.field_key=? ORDER BY fact.ordinal",
        (entity_id, field_key),
    ).fetchall()


def _citation_label(
    conn: sqlite3.Connection, content_id: int, source: str
) -> Optional[str]:
    """引用行首的站点名：v3 按事实所在文章来源取；v2 旧代只有 GameKee 单源。"""
    if schema_version(conn) >= 3:
        return citation_label(conn, content_id)
    return SOURCE_LABEL.get(source)


def _fact_candidate(
    conn: sqlite3.Connection,
    hit: Dict[str, Any],
    row: sqlite3.Row,
    *,
    level_note: str = "",
) -> Candidate:
    """事实候选：站点前缀与 URL 都按这条事实的实际来源取。"""
    content_id = int(row["content_id"])
    source = row["source"]
    gate = _condition_gate(_row_extra(row))
    return Candidate(
        kind="fact",
        content_id=content_id,
        title=row["title"] or row["title_alt"] or "",
        entity_id=hit["entity_id"],
        entity_name=hit["canonical_name"],
        entity_kind=hit["kind"],
        field_key=row["field_key"],
        qualifier=row["qualifier"],
        ordinal=row["ordinal"],
        value=row["value_text"],
        source_path=row["source_path"],
        source=source,
        source_label=_citation_label(conn, content_id, source),
        source_url=row["source_url"] or primary_source_url(conn, content_id),
        level_note=level_note,
        heading=gate,
    )


def format_sigil_conditions(conditions: Sequence[Mapping[str, Any]]) -> str:
    """将结构化音符门槛列表格式化为可读文本，严格保留 `>` 与 `>=`。"""
    parts: List[str] = []
    for condition in conditions:
        if not isinstance(condition, Mapping):
            continue
        note_name = str(condition.get("note_name") or "").strip()
        if note_name:
            op_raw = str(condition.get("op") or ">=").strip()
            op_disp = "≥" if op_raw in (">=", "≥") else ">"
            min_level = condition.get("min_level")
            if min_level is not None:
                parts.append(f"{note_name}{op_disp}Lv.{int(min_level)}")
                continue
        name = str(condition.get("name") or "").strip()
        limit = str(condition.get("limit") or "").strip()
        text = f"{name}{limit}"
        if text:
            parts.append(text)
    return "、".join(parts)


def _condition_gate(extra: Dict[str, Any]) -> str:
    """协奏档位的完整音符门槛：`技巧之音≥Lv.10、地之音≥Lv.10`。"""
    conditions = extra.get("conditions")
    if not isinstance(conditions, list):
        return ""
    return format_sigil_conditions(conditions)


# 展示层用的同一份门槛文本（自然语言链复用，不另写一份拼法）
gate_text = _condition_gate


def _group_levels(rows: Sequence[sqlite3.Row]) -> Dict[str, List[int]]:
    """同一子项（去掉 level 轴后的限定符）→ 该子项真实拥有的档位集合。"""
    groups: Dict[str, List[int]] = {}
    for row in rows:
        level = qualifier_level(row["qualifier"])
        if level is None:
            groups.setdefault(qualifier_group(row["qualifier"]), [])
            continue
        bucket = groups.setdefault(qualifier_group(row["qualifier"]), [])
        if level not in bucket:
            bucket.append(level)
    for bucket in groups.values():
        bucket.sort()
    return groups


def _row_extra(row: sqlite3.Row) -> Dict[str, Any]:
    raw = row["extra_json"]
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _axis_available_levels(
    conn: sqlite3.Connection, entity_id: int, axis: str
) -> List[int]:
    """该实体在该等级轴上真实存在的档位（用于「这一档没有这项指标」的判据）。"""
    out: List[int] = []
    for row in conn.execute(
        "SELECT DISTINCT field_key, qualifier FROM fact"
        " WHERE entity_id=? AND qualifier LIKE '%level:%'",
        (entity_id,),
    ):
        if axis_for_field(row["field_key"]) != axis:
            continue
        level = qualifier_level(row["qualifier"])
        if level is not None and level not in out:
            out.append(level)
    return sorted(out)


_SIGIL_EFFECT_FIELDS: Tuple[str, ...] = (
    what_sigil_contract.FIELD_MAIN_EFFECT,
    what_sigil_contract.FIELD_SECONDARY_EFFECT,
    what_sigil_contract.FIELD_SUB_EFFECT,
)
_SIGIL_FIELD_LABELS: Dict[str, str] = {
    what_sigil_contract.FIELD_MAIN_EFFECT: "主位效果",
    what_sigil_contract.FIELD_SECONDARY_EFFECT: "协奏效果",
    what_sigil_contract.FIELD_SUB_EFFECT: "辅位效果",
    "stat.attack": "攻击",
    "stat.hp": "生命",
    "stat.defense": "防御",
    "stat.crit_rate": "暴击率",
    "stat.crit_dmg": "暴击伤害",
    "stat.toughness": "韧性",
    "stat.normal_damage": "普攻伤害",
    "stat.skill_damage": "技能伤害",
    "stat.ult_damage": "绝招伤害",
}


@dataclass(slots=True)
class SigilLookupItem:
    """C2 秘纹查档单个子项：各轴分档结果与协奏条件诊断。"""

    field_key: str
    axis: str
    effect_key: Optional[str] = None
    effect_name: Optional[str] = None
    level: Optional[int] = None
    text: Optional[str] = None
    content_id: Optional[int] = None
    source_path: Optional[str] = None
    source_url: Optional[str] = None
    available_levels: Tuple[int, ...] = ()
    missing_notes: Tuple[str, ...] = ()
    conditions: Tuple[Dict[str, Any], ...] = ()
    status: str = "ok"                 # "ok" | "not_found"
    diagnosis: Optional[str] = None    # overview/active/confirmed_lower_bound/unknown/inactive/conflict | level_not_in_page/field_absent_at_level/no_data
    reason: str = ""
    confirmed_level: Optional[int] = None
    next_level: Optional[int] = None
    next_conditions: Tuple[Dict[str, Any], ...] = ()
    conflicts: Tuple[str, ...] = ()
    unmet_conditions: Tuple[Dict[str, Any], ...] = ()
    ordinal: int = 0
    qualifier: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class SigilLookup:
    """C2 统一秘纹查档结果（精确链、自然链、二跳共用）。"""

    entity_id: int
    entity_name: str
    entity_kind: str
    content_id: Optional[int]
    source_url: Optional[str]
    status: str                        # "ok" | "not_found"
    items: Tuple[SigilLookupItem, ...] = ()
    notes: Tuple[str, ...] = ()
    reason: str = ""


@dataclass(slots=True)
class _SigilEffectGroup:
    effect_key: str
    effect_name: Optional[str]
    min_ordinal: int
    rows_by_level: Dict[int, sqlite3.Row] = field(default_factory=dict)
    unleveled_rows: List[sqlite3.Row] = field(default_factory=list)


def _extract_structured_conditions_checked(
    extra: Dict[str, Any],
) -> Tuple[Tuple[Dict[str, Any], ...], Tuple[str, ...]]:
    """严格读取 `extra["conditions"]` 结构化门槛，禁止从展示文本重新解析。

    遇到损坏/非法的条件项时不再静默跳过，而是返回 `(valid_conds, invalid_reasons)`，
    由上层拒绝将该档当作完整门槛放行。
    """
    if "conditions" not in extra:
        return (), ()
    raw_conds = extra.get("conditions")
    if not isinstance(raw_conds, list):
        return (), (f"conditions 结构非法（期望列表，实际为 {type(raw_conds).__name__}）",)
    out: List[Dict[str, Any]] = []
    invalid_reasons: List[str] = []
    for idx, cond in enumerate(raw_conds):
        if not isinstance(cond, dict):
            invalid_reasons.append(f"conditions[{idx}] 不是对象（{type(cond).__name__}）")
            continue
        note_name = str(cond.get("note_name") or "").strip()
        op = str(cond.get("op") or "").strip()
        min_level = cond.get("min_level")
        if (
            not note_name
            or op not in what_sigil_contract.CONDITION_OPS
            or isinstance(min_level, bool)
            or not isinstance(min_level, int)
        ):
            invalid_reasons.append(
                f"conditions[{idx}] 字段无效（note_name={note_name!r}, op={op!r}, min_level={min_level!r}）"
            )
            continue
        item: Dict[str, Any] = {
            "note_name": note_name,
            "op": op,
            "min_level": int(min_level),
        }
        if cond.get("source_pointer") is not None:
            item["source_pointer"] = str(cond["source_pointer"])
        out.append(item)
    return tuple(out), tuple(invalid_reasons)


def _extract_structured_conditions(extra: Dict[str, Any]) -> Tuple[Dict[str, Any], ...]:
    conds, _invalid = _extract_structured_conditions_checked(extra)
    return conds


def _eval_tier_conditions(
    conditions: Tuple[Dict[str, Any], ...],
    note_input: NoteInput,
    *,
    invalid_reasons: Tuple[str, ...] = (),
) -> Tuple[str, Tuple[str, ...], Tuple[Dict[str, Any], ...], Tuple[str, ...]]:
    """对单档协奏门槛求值，返回 `(state, missing_notes, unmet_conditions, conflicts)`。

    state in ("met", "unmet", "unknown", "conflict"):
    - 任一门槛音符在 `note_input.conflicts` 中 -> conflict
    - 任一门槛结构无效（`invalid_reasons` 非空） -> unknown（绝不允许残缺条件冒充完整门槛放行）
    - 任一门槛已知不满足（严格区分 `>` 与 `>=`） -> unmet（未知门槛不得当 0）
    - 全部门槛已知且满足 -> met
    - 否则至少缺一个音符 -> unknown
    """
    if invalid_reasons:
        return "unknown", (), (), ()
    if not conditions:
        return "unknown", (), (), ()
    conflict_notes: List[str] = []
    missing_notes: List[str] = []
    unmet_conds: List[Dict[str, Any]] = []

    for cond in conditions:
        note_name = cond["note_name"]
        if note_name in note_input.conflicts:
            if note_name not in conflict_notes:
                conflict_notes.append(note_name)
            continue
        if note_name not in note_input.levels:
            if note_name not in missing_notes:
                missing_notes.append(note_name)
            continue
        actual = note_input.levels[note_name]
        threshold = cond["min_level"]
        satisfied = actual > threshold if cond["op"] == ">" else actual >= threshold
        if not satisfied:
            unmet_conds.append(cond)

    if conflict_notes:
        return "conflict", tuple(missing_notes), tuple(unmet_conds), tuple(conflict_notes)
    if unmet_conds:
        return "unmet", tuple(missing_notes), tuple(unmet_conds), ()
    if missing_notes:
        return "unknown", tuple(missing_notes), (), ()
    return "met", (), (), ()


def _sigil_gamekee_fact_rows(
    conn: sqlite3.Connection, entity_id: int, field_key: str
) -> List[sqlite3.Row]:
    if schema_version(conn) >= 3:
        rows = conn.execute(
            "SELECT fact.source," + _FACT_COLUMNS + _FACT_JOIN
            + " WHERE fact.entity_id=? AND fact.field_key=? AND fact.source=? AND article.source=?"
            " ORDER BY fact.ordinal, fact.fact_id",
            (int(entity_id), field_key, SOURCE_GAMEKEE, SOURCE_GAMEKEE),
        ).fetchall()
    else:
        rows = conn.execute(
            f"SELECT '{SOURCE_GAMEKEE}' AS source," + _FACT_COLUMNS + _FACT_JOIN
            + " WHERE fact.entity_id=? AND fact.field_key=?"
            " ORDER BY fact.ordinal, fact.rowid",
            (int(entity_id), field_key),
        ).fetchall()
    return [row for row in rows if not is_wiki_content_id(int(row["content_id"]))]


def _sigil_gamekee_panel_levels(conn: sqlite3.Connection, entity_id: int) -> List[int]:
    if schema_version(conn) >= 3:
        rows = conn.execute(
            "SELECT DISTINCT fact.field_key, fact.qualifier, fact.content_id"
            " FROM fact JOIN article ON article.content_id=fact.content_id"
            " WHERE fact.entity_id=? AND fact.qualifier LIKE '%level:%'"
            " AND fact.source=? AND article.source=?",
            (int(entity_id), SOURCE_GAMEKEE, SOURCE_GAMEKEE),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT DISTINCT field_key, qualifier, content_id FROM fact"
            " WHERE entity_id=? AND qualifier LIKE '%level:%'",
            (int(entity_id),),
        ).fetchall()
    out: List[int] = []
    for row in rows:
        if is_wiki_content_id(int(row["content_id"])):
            continue
        if axis_for_field(row["field_key"]) != AXIS_PANEL:
            continue
        lv = qualifier_level(row["qualifier"])
        if lv is not None and lv not in out:
            out.append(lv)
    return sorted(out)


def match_sigil_effect_names(
    conn: sqlite3.Connection,
    entity_id: int,
    stripped_query: str,
    *,
    entity_name: str = "",
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """从剥离音符后的问句中识别被点名的秘纹效果条目名及所属字段。

    避免把秘纹自身名称（同时作为主位第一条技能名）误判成过滤词。
    """
    if not stripped_query:
        return (), ()
    q_norm = norm_key(stripped_query)
    if not q_norm:
        return (), ()

    alias_norms: Set[str] = set()
    if entity_name:
        alias_norms.add(norm_key(entity_name))
    for row in conn.execute("SELECT alias_norm FROM alias WHERE entity_id=?", (int(entity_id),)):
        if row["alias_norm"]:
            alias_norms.add(str(row["alias_norm"]))

    placeholders = ",".join("?" for _ in _SIGIL_EFFECT_FIELDS)
    if schema_version(conn) >= 3:
        rows = conn.execute(
            f"SELECT DISTINCT field_key, extra_json FROM fact "
            f"WHERE entity_id=? AND field_key IN ({placeholders}) AND source=?",
            (int(entity_id), *_SIGIL_EFFECT_FIELDS, SOURCE_GAMEKEE),
        ).fetchall()
    else:
        rows = conn.execute(
            f"SELECT DISTINCT field_key, extra_json FROM fact "
            f"WHERE entity_id=? AND field_key IN ({placeholders})",
            (int(entity_id), *_SIGIL_EFFECT_FIELDS),
        ).fetchall()

    candidates: List[Tuple[str, str, str]] = []
    seen_pairs: Set[Tuple[str, str]] = set()
    for row in rows:
        extra = _row_extra(row)
        eff_name = str(extra.get("effect_name") or extra.get("name") or "").strip()
        if not eff_name:
            continue
        enorm = norm_key(eff_name)
        if not enorm or enorm in alias_norms:
            continue
        pair = (str(row["field_key"]), eff_name)
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            candidates.append((str(row["field_key"]), eff_name, enorm))

    candidates.sort(key=lambda item: len(item[2]), reverse=True)
    matched_names: List[str] = []
    matched_fields: List[str] = []
    for fk, eff_name, enorm in candidates:
        if enorm in q_norm:
            if eff_name not in matched_names:
                matched_names.append(eff_name)
            if fk not in matched_fields:
                matched_fields.append(fk)
    return tuple(matched_names), tuple(matched_fields)


def _group_sigil_effect_rows(rows: Sequence[sqlite3.Row]) -> List[_SigilEffectGroup]:
    groups: Dict[str, _SigilEffectGroup] = {}
    order: List[str] = []
    for row in rows:
        extra = _row_extra(row)
        qual = str(row["qualifier"] or "")
        effect_key: str
        level: Optional[int]
        try:
            effect_key, level = what_sigil_contract.parse_sigil_qualifier(qual)
        except ValueError:
            level = qualifier_level(qual)
            if level is None and isinstance(extra.get("level"), int):
                level = int(extra["level"])
            effect_key = str(
                extra.get("effect_key")
                or qualifier_group(qual)
                or f"__ord_{row['ordinal']}"
            )
        eff_name = str(extra.get("effect_name") or extra.get("name") or "").strip() or None
        grp = groups.get(effect_key)
        if grp is None:
            grp = _SigilEffectGroup(
                effect_key=effect_key,
                effect_name=eff_name,
                min_ordinal=int(row["ordinal"]),
            )
            groups[effect_key] = grp
            order.append(effect_key)
        else:
            if eff_name and not grp.effect_name:
                grp.effect_name = eff_name
            if int(row["ordinal"]) < grp.min_ordinal:
                grp.min_ordinal = int(row["ordinal"])
        if level is not None:
            grp.rows_by_level[level] = row
        else:
            grp.unleveled_rows.append(row)
    return [groups[k] for k in sorted(order, key=lambda key: (groups[key].min_ordinal, order.index(key)))]


def _sigil_row_url(conn: sqlite3.Connection, row: sqlite3.Row, fallback_url: Optional[str]) -> Optional[str]:
    cid = int(row["content_id"])
    url = str(row["source_url"] or "").strip()
    if url:
        return url
    resolved = primary_source_url(conn, cid)
    return resolved or fallback_url


def lookup_sigil(
    conn: sqlite3.Connection,
    *,
    entity_id: int,
    fields: Sequence[str] = (),
    levels_by_axis: Optional[Mapping[str, Sequence[int]]] = None,
    max_axes: Sequence[str] = (),
    effect_names: Sequence[str] = (),
    notes: Optional[NoteInput] = None,
) -> SigilLookup:
    """C2 统一秘纹分轴查档：只读 GameKee 秘纹事实与结构化协奏门槛。"""
    ent_row = conn.execute(
        "SELECT entity_id, kind, canonical_name, content_id FROM entity WHERE entity_id=?",
        (int(entity_id),),
    ).fetchone()
    if ent_row is None:
        return SigilLookup(
            entity_id=int(entity_id),
            entity_name="",
            entity_kind="",
            content_id=None,
            source_url=None,
            status="not_found",
            reason="entity_not_found",
        )

    entity_name = str(ent_row["canonical_name"] or "")
    entity_kind = str(ent_row["kind"] or "")
    entity_cid = int(ent_row["content_id"]) if ent_row["content_id"] is not None else None
    entity_url = primary_source_url(conn, entity_cid) if entity_cid is not None else None

    if entity_kind != "sigil":
        return SigilLookup(
            entity_id=int(entity_id),
            entity_name=entity_name,
            entity_kind=entity_kind,
            content_id=entity_cid,
            source_url=entity_url,
            status="not_found",
            reason=f"「{entity_name}」属于{entity_kind}，不是秘纹",
        )

    if entity_cid is not None:
        if is_wiki_content_id(entity_cid):
            return SigilLookup(
                entity_id=int(entity_id),
                entity_name=entity_name,
                entity_kind=entity_kind,
                content_id=entity_cid,
                source_url=None,
                status="not_found",
                reason="non_gamekee_source",
            )
        if schema_version(conn) >= 3:
            art_row = conn.execute(
                "SELECT source, source_url FROM article WHERE content_id=?",
                (entity_cid,),
            ).fetchone()
            if art_row is not None and art_row["source"] != SOURCE_GAMEKEE:
                return SigilLookup(
                    entity_id=int(entity_id),
                    entity_name=entity_name,
                    entity_kind=entity_kind,
                    content_id=entity_cid,
                    source_url=None,
                    status="not_found",
                    reason="non_gamekee_source",
                )
            if art_row is not None and art_row["source_url"]:
                entity_url = str(art_row["source_url"])

    note_input = notes if notes is not None else NoteInput()

    norm_fields: List[str] = []
    for raw_field in fields:
        fk = resolve_field(raw_field) or str(raw_field).strip()
        if fk and fk not in norm_fields:
            norm_fields.append(fk)
    if not norm_fields:
        norm_fields = list(_SIGIL_EFFECT_FIELDS)

    axis_levels: Dict[str, List[int]] = {}
    if levels_by_axis:
        for raw_key, raw_vals in levels_by_axis.items():
            ax = axis_for_field(raw_key) if raw_key not in (
                AXIS_PANEL,
                AXIS_MAIN_EFFECT,
                AXIS_SECONDARY_EFFECT,
                AXIS_SUB_EFFECT,
            ) else raw_key
            bucket = axis_levels.setdefault(ax, [])
            for val in raw_vals:
                iv = int(val)
                if iv not in bucket:
                    bucket.append(iv)

    max_axis_set: Set[str] = set()
    for raw_ax in max_axes:
        ax = axis_for_field(raw_ax) if raw_ax not in (
            AXIS_PANEL,
            AXIS_MAIN_EFFECT,
            AXIS_SECONDARY_EFFECT,
            AXIS_SUB_EFFECT,
        ) else raw_ax
        if ax != AXIS_NONE:
            max_axis_set.add(ax)

    wanted_effects = [str(n).strip() for n in effect_names if str(n).strip()]
    wanted_effect_norms = [norm_key(n) for n in wanted_effects]

    items: List[SigilLookupItem] = []
    agg_notes: List[str] = []
    if note_input.conflicts:
        agg_notes.append(f"音符输入存在矛盾（{'、'.join(sorted(note_input.conflicts))} 重复且等级不一致）")

    requested_effect_fields = [fk for fk in norm_fields if fk in _SIGIL_EFFECT_FIELDS]
    effect_groups_by_field: Dict[str, List[_SigilEffectGroup]] = {
        fk: _group_sigil_effect_rows(_sigil_gamekee_fact_rows(conn, int(entity_id), fk))
        for fk in requested_effect_fields
    }

    # 若点名效果名，按效果名过滤各轴条目；跨效果轴仅对命中的条目作答
    filtered_groups_by_field: Dict[str, List[_SigilEffectGroup]] = {}
    if wanted_effect_norms:
        for fk, grp_list in effect_groups_by_field.items():
            exact_hits = [
                g
                for g in grp_list
                if (g.effect_name and norm_key(g.effect_name) in wanted_effect_norms)
                or norm_key(g.effect_key) in wanted_effect_norms
            ]
            if exact_hits:
                filtered_groups_by_field[fk] = exact_hits
            else:
                sub_hits = [
                    g
                    for g in grp_list
                    if g.effect_name and any(wn in norm_key(g.effect_name) for wn in wanted_effect_norms)
                ]
                filtered_groups_by_field[fk] = sub_hits
    else:
        filtered_groups_by_field = effect_groups_by_field

    panel_avail_cache: Optional[List[int]] = None

    for fk in norm_fields:
        axis = axis_for_field(fk)
        flabel = _SIGIL_FIELD_LABELS.get(fk, fk)

        if fk in _SIGIL_EFFECT_FIELDS:
            raw_groups = effect_groups_by_field[fk]
            groups = filtered_groups_by_field[fk]
            if not raw_groups:
                if not wanted_effect_norms:
                    items.append(
                        SigilLookupItem(
                            field_key=fk,
                            axis=axis,
                            content_id=entity_cid,
                            source_url=entity_url,
                            available_levels=(),
                            status="not_found",
                            diagnosis="no_data",
                            reason=f"{entity_name} 暂未收录{flabel}信息",
                        )
                    )
                continue
            if not groups:
                # 若在其他请求的效果字段上已命中了该效果名，这里不误报 missing
                continue

            explicit = axis_levels.get(axis, [])
            want_max = (axis in max_axis_set) and not explicit

            for grp in groups:
                avail = sorted(grp.rows_by_level.keys())
                avail_tuple = tuple(avail)

                if not avail:
                    if explicit:
                        for req_lv in explicit:
                            items.append(
                                SigilLookupItem(
                                    field_key=fk,
                                    axis=axis,
                                    effect_key=grp.effect_key,
                                    effect_name=grp.effect_name,
                                    level=req_lv,
                                    content_id=entity_cid,
                                    source_url=entity_url,
                                    available_levels=(),
                                    status="not_found",
                                    diagnosis="level_not_in_page",
                                    reason=(
                                        f"{entity_name} 的「{grp.effect_name or flabel}」没有分档数据，"
                                        f"无法提供 Lv.{req_lv}（不以无档描述冒充显式档）"
                                    ),
                                )
                            )
                    elif want_max:
                        items.append(
                            SigilLookupItem(
                                field_key=fk,
                                axis=axis,
                                effect_key=grp.effect_key,
                                effect_name=grp.effect_name,
                                content_id=entity_cid,
                                source_url=entity_url,
                                available_levels=(),
                                status="not_found",
                                diagnosis="no_data",
                                reason=f"{entity_name} 的「{grp.effect_name or flabel}」没有分档数据，无法取最高档",
                            )
                        )
                    elif grp.unleveled_rows:
                        row0 = grp.unleveled_rows[0]
                        extra0 = _row_extra(row0)
                        conds0 = _extract_structured_conditions(extra0)
                        items.append(
                            SigilLookupItem(
                                field_key=fk,
                                axis=axis,
                                effect_key=grp.effect_key,
                                effect_name=grp.effect_name,
                                level=None,
                                text=row0["value_text"],
                                content_id=int(row0["content_id"]),
                                source_path=row0["source_path"],
                                source_url=_sigil_row_url(conn, row0, entity_url),
                                available_levels=(),
                                conditions=conds0,
                                status="ok",
                                diagnosis="overview",
                                ordinal=int(row0["ordinal"]),
                                qualifier=str(row0["qualifier"] or ""),
                                extra=extra0,
                            )
                        )
                    continue

                if axis in (AXIS_MAIN_EFFECT, AXIS_SUB_EFFECT):
                    if explicit:
                        target_levels = explicit
                    elif want_max:
                        target_levels = [avail[-1]]
                    else:
                        default_lv = DEFAULT_LEVELS[axis]
                        target_levels = [int(default_lv)] if default_lv is not None else [avail[0]]

                    for target_lv in target_levels:
                        if target_lv not in grp.rows_by_level:
                            items.append(
                                SigilLookupItem(
                                    field_key=fk,
                                    axis=axis,
                                    effect_key=grp.effect_key,
                                    effect_name=grp.effect_name,
                                    level=target_lv,
                                    content_id=entity_cid,
                                    source_url=entity_url,
                                    available_levels=avail_tuple,
                                    status="not_found",
                                    diagnosis="level_not_in_page",
                                    reason=(
                                        f"该等级不在本页等级表内：请求的 Lv.{target_lv} 没有该档，"
                                        f"不换邻档；可查档位：{levels_text(avail)}"
                                    ),
                                )
                            )
                            continue
                        row = grp.rows_by_level[target_lv]
                        extra = _row_extra(row)
                        items.append(
                            SigilLookupItem(
                                field_key=fk,
                                axis=axis,
                                effect_key=grp.effect_key,
                                effect_name=grp.effect_name,
                                level=target_lv,
                                text=row["value_text"],
                                content_id=int(row["content_id"]),
                                source_path=row["source_path"],
                                source_url=_sigil_row_url(conn, row, entity_url),
                                available_levels=avail_tuple,
                                conditions=(),
                                status="ok",
                                diagnosis="ok",
                                ordinal=int(row["ordinal"]),
                                qualifier=str(row["qualifier"] or ""),
                                extra=extra,
                            )
                        )
                    continue

                # axis == AXIS_SECONDARY_EFFECT（协奏）
                if explicit or want_max:
                    target_levels = explicit if explicit else [avail[-1]]
                    for target_lv in target_levels:
                        if target_lv not in grp.rows_by_level:
                            items.append(
                                SigilLookupItem(
                                    field_key=fk,
                                    axis=axis,
                                    effect_key=grp.effect_key,
                                    effect_name=grp.effect_name,
                                    level=target_lv,
                                    content_id=entity_cid,
                                    source_url=entity_url,
                                    available_levels=avail_tuple,
                                    status="not_found",
                                    diagnosis="level_not_in_page",
                                    reason=(
                                        f"该等级不在本页等级表内：请求的 Lv.{target_lv} 没有该档，"
                                        f"不换邻档；可查档位：{levels_text(avail)}"
                                    ),
                                )
                            )
                            continue
                        row = grp.rows_by_level[target_lv]
                        extra = _row_extra(row)
                        conds, invalid_reasons = _extract_structured_conditions_checked(extra)
                        row_url = _sigil_row_url(conn, row, entity_url)
                        if invalid_reasons:
                            for ir in invalid_reasons:
                                msg = f"「{grp.effect_name or flabel}」Lv.{target_lv} 门槛结构无效：{ir}"
                                if msg not in agg_notes:
                                    agg_notes.append(msg)
                            diag = "unknown"
                            missing_n = ()
                            unmet_c = ()
                            conflicts_n = ()
                            diag_reason = (
                                f"Lv.{target_lv} 激活条件结构无效（{'；'.join(invalid_reasons)}），"
                                "拒绝将该档当作完整门槛确认激活"
                            )
                        elif not note_input.levels and not note_input.conflicts:
                            diag = "overview"
                            missing_n = ()
                            unmet_c = ()
                            conflicts_n = ()
                            diag_reason = "未提供音符等级，仅展示该档效果与门槛（未作激活判定）"
                        else:
                            state, missing_n, unmet_c, conflicts_n = _eval_tier_conditions(
                                conds, note_input, invalid_reasons=invalid_reasons
                            )
                            if state == "conflict":
                                diag = "conflict"
                                diag_reason = (
                                    f"音符输入存在矛盾（{'、'.join(conflicts_n)} 重复且等级不一致），"
                                    "无法判定该档是否激活"
                                )
                            elif state == "met":
                                diag = "active"
                                diag_reason = f"所报音符已满足 Lv.{target_lv} 全部激活条件"
                            elif state == "unmet":
                                diag = "inactive"
                                diag_reason = (
                                    f"所报音符未满足 Lv.{target_lv} 门槛（未达标：{format_sigil_conditions(unmet_c)}）"
                                )
                            else:
                                diag = "unknown"
                                diag_reason = (
                                    f"缺少音符 {'、'.join(missing_n)}，无法判定 Lv.{target_lv} 是否可激活"
                                    if missing_n
                                    else f"Lv.{target_lv} 门槛条件缺失或为空，无法判定是否可激活"
                                )
                        items.append(
                            SigilLookupItem(
                                field_key=fk,
                                axis=axis,
                                effect_key=grp.effect_key,
                                effect_name=grp.effect_name,
                                level=target_lv,
                                text=row["value_text"],
                                content_id=int(row["content_id"]),
                                source_path=row["source_path"],
                                source_url=row_url,
                                available_levels=avail_tuple,
                                missing_notes=missing_n,
                                conditions=conds,
                                status="ok",
                                diagnosis=diag,
                                reason=diag_reason,
                                conflicts=conflicts_n,
                                unmet_conditions=unmet_c,
                                ordinal=int(row["ordinal"]),
                                qualifier=str(row["qualifier"] or ""),
                                extra=extra,
                            )
                        )
                    continue

                # 无显式档位也无满叠：若无音符则概览 Lv.1；若有音符则按结构化条件逐档求值
                lv1 = avail[0]
                row_lv1 = grp.rows_by_level[lv1]
                extra_lv1 = _row_extra(row_lv1)
                conds_lv1, _lv1_invalid = _extract_structured_conditions_checked(extra_lv1)
                url_lv1 = _sigil_row_url(conn, row_lv1, entity_url)

                all_group_notes: Set[str] = set()
                tier_evals: Dict[
                    int,
                    Tuple[
                        str,
                        Tuple[Dict[str, Any], ...],
                        Tuple[str, ...],
                        Tuple[Dict[str, Any], ...],
                        Tuple[str, ...],
                        Tuple[str, ...],
                    ],
                ] = {}
                for lv in avail:
                    lv_row = grp.rows_by_level[lv]
                    lv_conds, lv_invalid = _extract_structured_conditions_checked(_row_extra(lv_row))
                    if lv_invalid:
                        for ir in lv_invalid:
                            msg = f"「{grp.effect_name or flabel}」Lv.{lv} 门槛结构无效：{ir}"
                            if msg not in agg_notes:
                                agg_notes.append(msg)
                    for c in lv_conds:
                        all_group_notes.add(c["note_name"])
                    st, miss, unmet, conf = _eval_tier_conditions(
                        lv_conds, note_input, invalid_reasons=lv_invalid
                    )
                    tier_evals[lv] = (st, lv_conds, miss, unmet, conf, lv_invalid)

                relevant_conflicts = tuple(sorted(all_group_notes & note_input.conflicts))
                if relevant_conflicts:
                    items.append(
                        SigilLookupItem(
                            field_key=fk,
                            axis=axis,
                            effect_key=grp.effect_key,
                            effect_name=grp.effect_name,
                            level=None,
                            text=None,
                            content_id=int(row_lv1["content_id"]),
                            source_path=row_lv1["source_path"],
                            source_url=url_lv1,
                            available_levels=avail_tuple,
                            conditions=conds_lv1,
                            status="not_found",
                            diagnosis="conflict",
                            reason=(
                                f"「{grp.effect_name or flabel}」音符输入存在矛盾"
                                f"（{'、'.join(relevant_conflicts)} 重复且等级不一致），请确认后再查"
                            ),
                            conflicts=relevant_conflicts,
                            ordinal=int(row_lv1["ordinal"]),
                            extra=extra_lv1,
                        )
                    )
                    continue

                if not note_input.levels:
                    default_lv = int(DEFAULT_LEVELS[AXIS_SECONDARY_EFFECT] or lv1)
                    if default_lv not in grp.rows_by_level:
                        items.append(
                            SigilLookupItem(
                                field_key=fk,
                                axis=axis,
                                effect_key=grp.effect_key,
                                effect_name=grp.effect_name,
                                level=default_lv,
                                content_id=entity_cid,
                                source_url=entity_url,
                                available_levels=avail_tuple,
                                status="not_found",
                                diagnosis="level_not_in_page",
                                reason=(
                                    f"该条没有 Lv.{default_lv} 档；可查档位：{levels_text(avail)}"
                                ),
                            )
                        )
                        continue
                    row_def = grp.rows_by_level[default_lv]
                    extra_def = _row_extra(row_def)
                    conds_def, conds_def_invalid = _extract_structured_conditions_checked(extra_def)
                    def_diag = "unknown" if conds_def_invalid else "overview"
                    def_reason = (
                        f"Lv.{default_lv} 激活条件结构无效（{'；'.join(conds_def_invalid)}），不可用于激活确认"
                        if conds_def_invalid
                        else "未提供音符等级，仅展示 Lv.1 效果与完整门槛（未作激活判定）"
                    )
                    items.append(
                        SigilLookupItem(
                            field_key=fk,
                            axis=axis,
                            effect_key=grp.effect_key,
                            effect_name=grp.effect_name,
                            level=default_lv,
                            text=row_def["value_text"],
                            content_id=int(row_def["content_id"]),
                            source_path=row_def["source_path"],
                            source_url=_sigil_row_url(conn, row_def, entity_url),
                            available_levels=avail_tuple,
                            conditions=conds_def,
                            status="ok",
                            diagnosis=def_diag,
                            reason=def_reason,
                            ordinal=int(row_def["ordinal"]),
                            qualifier=str(row_def["qualifier"] or ""),
                            extra=extra_def,
                        )
                    )
                    continue

                met_levels = [lv for lv in avail if tier_evals[lv][0] == "met"]
                unknown_levels = [lv for lv in avail if tier_evals[lv][0] == "unknown"]

                if met_levels:
                    best_met = max(met_levels)
                    higher_unknown = [lv for lv in unknown_levels if lv > best_met]
                    row_best = grp.rows_by_level[best_met]
                    extra_best = _row_extra(row_best)
                    conds_best = tier_evals[best_met][1]
                    url_best = _sigil_row_url(conn, row_best, entity_url)
                    if higher_unknown:
                        next_lv = min(higher_unknown)
                        missing_higher = tuple(
                            sorted({n for lv in higher_unknown for n in tier_evals[lv][2]})
                        )
                        invalid_higher = tuple(
                            ir for lv in higher_unknown for ir in tier_evals[lv][5]
                        )
                        next_conds = tier_evals[next_lv][1]
                        if invalid_higher:
                            higher_reason = (
                                f"「{grp.effect_name or flabel}」已确认至少可开 Lv.{best_met}；"
                                f"更高档 Lv.{next_lv} 门槛结构无效（{'；'.join(invalid_higher)}），"
                                f"暂无法判定更高档 Lv.{next_lv} 是否可激活"
                            )
                        else:
                            higher_reason = (
                                f"「{grp.effect_name or flabel}」已确认至少可开 Lv.{best_met}；"
                                f"因缺少音符 {'、'.join(missing_higher)}，"
                                f"暂无法判定更高档 Lv.{next_lv} 是否可激活"
                            )
                        items.append(
                            SigilLookupItem(
                                field_key=fk,
                                axis=axis,
                                effect_key=grp.effect_key,
                                effect_name=grp.effect_name,
                                level=best_met,
                                text=row_best["value_text"],
                                content_id=int(row_best["content_id"]),
                                source_path=row_best["source_path"],
                                source_url=url_best,
                                available_levels=avail_tuple,
                                missing_notes=missing_higher,
                                conditions=conds_best,
                                status="ok",
                                diagnosis="confirmed_lower_bound",
                                reason=higher_reason,
                                confirmed_level=best_met,
                                next_level=next_lv,
                                next_conditions=next_conds,
                                ordinal=int(row_best["ordinal"]),
                                qualifier=str(row_best["qualifier"] or ""),
                                extra=extra_best,
                            )
                        )
                    else:
                        items.append(
                            SigilLookupItem(
                                field_key=fk,
                                axis=axis,
                                effect_key=grp.effect_key,
                                effect_name=grp.effect_name,
                                level=best_met,
                                text=row_best["value_text"],
                                content_id=int(row_best["content_id"]),
                                source_path=row_best["source_path"],
                                source_url=url_best,
                                available_levels=avail_tuple,
                                conditions=conds_best,
                                status="ok",
                                diagnosis="active",
                                reason=f"所报音符满足最高档 Lv.{best_met}",
                                ordinal=int(row_best["ordinal"]),
                                qualifier=str(row_best["qualifier"] or ""),
                                extra=extra_best,
                            )
                        )
                    continue

                if unknown_levels:
                    missing_any = tuple(
                        sorted({n for lv in unknown_levels for n in tier_evals[lv][2]})
                    )
                    invalid_any = tuple(
                        ir for lv in unknown_levels for ir in tier_evals[lv][5]
                    )
                    if invalid_any and not missing_any:
                        unknown_reason = (
                            f"「{grp.effect_name or flabel}」激活条件结构无效"
                            f"（{'；'.join(invalid_any)}），拒绝确认激活"
                        )
                    elif invalid_any:
                        unknown_reason = (
                            f"「{grp.effect_name or flabel}」激活状态未知：缺少音符 "
                            f"{'、'.join(missing_any)} 且门槛结构无效（{'；'.join(invalid_any)}），"
                            f"无法判定能否开启 Lv.{lv1}"
                        )
                    elif missing_any:
                        unknown_reason = (
                            f"「{grp.effect_name or flabel}」激活状态未知：缺少音符 "
                            f"{'、'.join(missing_any)}，无法判定能否开启 Lv.{lv1}"
                            f"（Lv.{lv1} 门槛：{format_sigil_conditions(conds_lv1)}）"
                        )
                    else:
                        unknown_reason = (
                            f"「{grp.effect_name or flabel}」Lv.{lv1} 门槛条件缺失或为空，无法判定能否开启"
                        )
                    items.append(
                        SigilLookupItem(
                            field_key=fk,
                            axis=axis,
                            effect_key=grp.effect_key,
                            effect_name=grp.effect_name,
                            level=None,
                            text=None,
                            content_id=int(row_lv1["content_id"]),
                            source_path=row_lv1["source_path"],
                            source_url=url_lv1,
                            available_levels=avail_tuple,
                            missing_notes=missing_any,
                            conditions=conds_lv1,
                            status="not_found",
                            diagnosis="unknown",
                            reason=unknown_reason,
                            ordinal=int(row_lv1["ordinal"]),
                            extra=extra_lv1,
                        )
                    )
                else:
                    unmet_lv1 = tier_evals[lv1][3]
                    items.append(
                        SigilLookupItem(
                            field_key=fk,
                            axis=axis,
                            effect_key=grp.effect_key,
                            effect_name=grp.effect_name,
                            level=None,
                            text=None,
                            content_id=int(row_lv1["content_id"]),
                            source_path=row_lv1["source_path"],
                            source_url=url_lv1,
                            available_levels=avail_tuple,
                            conditions=conds_lv1,
                            status="not_found",
                            diagnosis="inactive",
                            reason=(
                                f"「{grp.effect_name or flabel}」未激活：所报音符不满足 Lv.{lv1} 门槛"
                                f"（未达标：{format_sigil_conditions(unmet_lv1)}；"
                                f"Lv.{lv1} 完整门槛：{format_sigil_conditions(conds_lv1)}）"
                            ),
                            unmet_conditions=unmet_lv1,
                            ordinal=int(row_lv1["ordinal"]),
                            extra=extra_lv1,
                        )
                    )
            continue

        # 面板轴 stat.*
        if axis == AXIS_PANEL:
            if panel_avail_cache is None:
                panel_avail_cache = _sigil_gamekee_panel_levels(conn, int(entity_id))
            panel_rows = _sigil_gamekee_fact_rows(conn, int(entity_id), fk)
            if not panel_avail_cache and not panel_rows:
                items.append(
                    SigilLookupItem(
                        field_key=fk,
                        axis=AXIS_PANEL,
                        effect_name=flabel,
                        level=None,
                        content_id=entity_cid,
                        source_url=entity_url,
                        available_levels=(),
                        status="not_found",
                        diagnosis="no_data",
                        reason=f"{entity_name} 暂未收录面板（{flabel}）信息",
                    )
                )
                continue

            avail_set = sorted(
                {
                    lv
                    for lv in (
                        *panel_avail_cache,
                        *(
                            lv
                            for r in panel_rows
                            for lv in (qualifier_level(r["qualifier"]),)
                            if lv is not None
                        ),
                    )
                }
            )
            avail_tuple = tuple(avail_set)
            explicit = axis_levels.get(AXIS_PANEL, [])
            want_max = (AXIS_PANEL in max_axis_set) and not explicit

            if not avail_set:
                if explicit or want_max:
                    items.append(
                        SigilLookupItem(
                            field_key=fk,
                            axis=AXIS_PANEL,
                            effect_name=flabel,
                            level=explicit[0] if explicit else None,
                            content_id=entity_cid,
                            source_url=entity_url,
                            available_levels=(),
                            status="not_found",
                            diagnosis="no_data",
                            reason=f"{entity_name} 暂未收录分档面板（{flabel}）信息",
                        )
                    )
                continue

            if explicit:
                target_levels = explicit
            elif want_max:
                target_levels = [avail_set[-1]]
            else:
                target_levels = [int(DEFAULT_LEVELS[AXIS_PANEL] or 90)]

            rows_by_lv: Dict[int, List[sqlite3.Row]] = {}
            for r in panel_rows:
                rlv = qualifier_level(r["qualifier"])
                if rlv is not None:
                    rows_by_lv.setdefault(rlv, []).append(r)

            for target_lv in target_levels:
                if target_lv not in avail_set:
                    items.append(
                        SigilLookupItem(
                            field_key=fk,
                            axis=AXIS_PANEL,
                            effect_name=flabel,
                            level=target_lv,
                            content_id=entity_cid,
                            source_url=entity_url,
                            available_levels=avail_tuple,
                            status="not_found",
                            diagnosis="level_not_in_page",
                            reason=(
                                f"该等级不在本页等级表内：请求的 Lv.{target_lv} 没有该档，"
                                f"不换邻档；可查档位：{levels_text(avail_set)}"
                            ),
                        )
                    )
                    continue
                matched_rows = rows_by_lv.get(target_lv, [])
                if not matched_rows:
                    items.append(
                        SigilLookupItem(
                            field_key=fk,
                            axis=AXIS_PANEL,
                            effect_name=flabel,
                            level=target_lv,
                            content_id=entity_cid,
                            source_url=entity_url,
                            available_levels=avail_tuple,
                            status="not_found",
                            diagnosis="field_absent_at_level",
                            reason=(
                                f"等级 {target_lv} 在等级表中有效，但该等级没有 {fk} 这一项数据"
                                "（不是等级无效）"
                            ),
                        )
                    )
                    continue
                for r in matched_rows:
                    extra = _row_extra(r)
                    lbl = str(extra.get("label") or flabel)
                    items.append(
                        SigilLookupItem(
                            field_key=fk,
                            axis=AXIS_PANEL,
                            effect_name=lbl,
                            level=target_lv,
                            text=r["value_text"],
                            content_id=int(r["content_id"]),
                            source_path=r["source_path"],
                            source_url=_sigil_row_url(conn, r, entity_url),
                            available_levels=avail_tuple,
                            status="ok",
                            diagnosis="ok",
                            ordinal=int(r["ordinal"]),
                            qualifier=str(r["qualifier"] or ""),
                            extra=extra,
                        )
                    )
            continue

        # 其它非效果/非面板字段若传入 lookup_sigil
        other_rows = _sigil_gamekee_fact_rows(conn, int(entity_id), fk)
        if not other_rows:
            items.append(
                SigilLookupItem(
                    field_key=fk,
                    axis=axis,
                    content_id=entity_cid,
                    source_url=entity_url,
                    status="not_found",
                    diagnosis="no_data",
                    reason=f"{entity_name} 暂未收录{flabel}信息",
                )
            )
        else:
            for r in other_rows:
                extra = _row_extra(r)
                items.append(
                    SigilLookupItem(
                        field_key=fk,
                        axis=axis,
                        level=qualifier_level(r["qualifier"]),
                        text=r["value_text"],
                        content_id=int(r["content_id"]),
                        source_path=r["source_path"],
                        source_url=_sigil_row_url(conn, r, entity_url),
                        status="ok",
                        diagnosis="ok",
                        ordinal=int(r["ordinal"]),
                        qualifier=str(r["qualifier"] or ""),
                        extra=extra,
                    )
                )

    if wanted_effect_norms and requested_effect_fields and not any(
        it.field_key in _SIGIL_EFFECT_FIELDS for it in items
    ):
        items.append(
            SigilLookupItem(
                field_key=requested_effect_fields[0],
                axis=axis_for_field(requested_effect_fields[0]),
                effect_name=wanted_effects[0],
                content_id=entity_cid,
                source_url=entity_url,
                status="not_found",
                diagnosis="no_data",
                reason=f"{entity_name} 未收录名为「{'、'.join(wanted_effects)}」的秘纹效果",
            )
        )

    overall_status = "ok" if any(it.status == "ok" for it in items) else "not_found"
    overall_reason = ""
    if overall_status == "not_found":
        overall_reason = "；".join(it.reason for it in items if it.reason)
    return SigilLookup(
        entity_id=int(entity_id),
        entity_name=entity_name,
        entity_kind=entity_kind,
        content_id=entity_cid,
        source_url=entity_url,
        status=overall_status,
        items=tuple(items),
        notes=tuple(agg_notes),
        reason=overall_reason,
    )


def _sigil_item_note(item: SigilLookupItem) -> str:
    if item.axis == AXIS_SECONDARY_EFFECT:
        if item.diagnosis == "overview":
            return "未提供音符，仅展示该档效果与完整门槛（未作激活判定）"
        if item.diagnosis == "confirmed_lower_bound":
            return item.reason
        if item.level is not None and item.diagnosis in ("inactive", "unknown", "conflict"):
            return item.reason
    return ""


def _collect_facts(
    conn: sqlite3.Connection,
    result: QueryResult,
    hit: Dict[str, Any],
    field_key: str,
    wanted_levels: Sequence[int],
    *,
    want_max: bool = False,
    note_levels: Optional[Dict[str, int]] = None,
    note_input: Optional[NoteInput] = None,
    effect_names: Sequence[str] = (),
) -> None:
    """按字段等级轴取事实：秘纹走统一 `lookup_sigil`，其余先认字段再挂等级。"""
    if hit.get("kind") != "sigil" and field_key.startswith("sigil."):
        result.rejected.append(
            {
                "reason": "not_a_sigil",
                "field_key": field_key,
                "entity_id": hit["entity_id"],
            }
        )
        result.field_notes.append(
            {
                "field_key": field_key,
                "status": "level_note",
                "note": f"{field_key}：「{hit['canonical_name']}」属于{hit['kind']}，不是秘纹",
            }
        )
        return

    axis = axis_for_field(field_key)
    if hit.get("kind") == "sigil" and (
        field_key.startswith("sigil.") or field_key.startswith("stat.")
    ):
        notes_obj = (
            note_input
            if note_input is not None
            else NoteInput(levels=dict(note_levels or {}), conflicts=frozenset())
        )
        levels_map: Dict[str, Sequence[int]] = {}
        if wanted_levels:
            levels_map[axis] = list(wanted_levels)
        max_axes: Tuple[str, ...] = (axis,) if (want_max and not wanted_levels) else ()
        lookup = lookup_sigil(
            conn,
            entity_id=int(hit["entity_id"]),
            fields=[field_key],
            levels_by_axis=levels_map,
            max_axes=max_axes,
            effect_names=effect_names,
            notes=notes_obj,
        )
        for lv_set in (it.available_levels for it in lookup.items):
            for lv in lv_set:
                if lv not in result.available_levels:
                    result.available_levels.append(lv)
        result.available_levels.sort()

        for item in lookup.items:
            if item.status == "ok" and item.content_id is not None:
                art = _article_row(conn, item.content_id)
                title = (art["title"] or art["title_alt"]) if art else lookup.entity_name
                note = _sigil_item_note(item)
                result.candidates.append(
                    Candidate(
                        kind="fact",
                        content_id=int(item.content_id),
                        title=title or "",
                        entity_id=int(hit["entity_id"]),
                        entity_name=hit["canonical_name"],
                        entity_kind=hit["kind"],
                        field_key=item.field_key,
                        qualifier=item.qualifier,
                        ordinal=item.ordinal,
                        value=item.text or "",
                        source_path=item.source_path or "",
                        source=SOURCE_GAMEKEE,
                        source_label=_citation_label(conn, int(item.content_id), SOURCE_GAMEKEE),
                        source_url=item.source_url or primary_source_url(conn, int(item.content_id)),
                        level_note=note,
                        heading=format_sigil_conditions(item.conditions),
                    )
                )
                if item.diagnosis == "confirmed_lower_bound":
                    result.field_notes.append(
                        {
                            "field_key": item.field_key,
                            "status": "level_note",
                            "note": f"{item.field_key}：{item.reason}",
                        }
                    )
                elif item.level is not None and item.diagnosis in ("inactive", "unknown", "conflict"):
                    result.field_notes.append(
                        {
                            "field_key": item.field_key,
                            "status": "level_note",
                            "note": f"{item.field_key}：{item.reason}",
                        }
                    )
            else:
                if item.diagnosis == "level_not_in_page":
                    result.rejected.append(
                        {
                            "reason": "level_not_in_page",
                            "field_key": item.field_key,
                            "level": item.level,
                            "available_levels": list(item.available_levels),
                            "entity_id": hit["entity_id"],
                        }
                    )
                    result.field_notes.append(
                        {
                            "field_key": item.field_key,
                            "status": "level_note",
                            "note": f"{item.field_key}：{item.reason}",
                        }
                    )
                elif item.diagnosis == "field_absent_at_level" and item.level is not None:
                    _record_field_absent(
                        result,
                        item.field_key,
                        int(hit["entity_id"]),
                        item.available_levels,
                        int(item.level),
                    )
                elif item.diagnosis == "conflict":
                    result.rejected.append(
                        {
                            "reason": "note_conflict",
                            "field_key": item.field_key,
                            "conflicts": list(item.conflicts),
                            "entity_id": hit["entity_id"],
                        }
                    )
                    result.field_notes.append(
                        {
                            "field_key": item.field_key,
                            "status": "note_conflict",
                            "note": f"{item.field_key}：{item.reason}",
                        }
                    )
                elif item.diagnosis == "inactive":
                    result.rejected.append(
                        {
                            "reason": "resonance_inactive",
                            "field_key": item.field_key,
                            "effect_name": item.effect_name,
                            "unmet_conditions": list(item.unmet_conditions),
                            "entity_id": hit["entity_id"],
                        }
                    )
                    result.field_notes.append(
                        {
                            "field_key": item.field_key,
                            "status": "level_note",
                            "note": f"{item.field_key}：{item.reason}",
                        }
                    )
                elif item.diagnosis == "unknown":
                    result.rejected.append(
                        {
                            "reason": "resonance_unknown",
                            "field_key": item.field_key,
                            "effect_name": item.effect_name,
                            "missing_notes": list(item.missing_notes),
                            "entity_id": hit["entity_id"],
                        }
                    )
                    result.field_notes.append(
                        {
                            "field_key": item.field_key,
                            "status": "level_note",
                            "note": f"{item.field_key}：{item.reason}",
                        }
                    )
                else:
                    result.rejected.append(
                        {
                            "reason": item.diagnosis or "no_data",
                            "field_key": item.field_key,
                            "entity_id": hit["entity_id"],
                        }
                    )
                    if item.reason:
                        result.field_notes.append(
                            {
                                "field_key": item.field_key,
                                "status": "level_note",
                                "note": f"{item.field_key}：{item.reason}",
                            }
                        )
        return

    rows = _fact_rows(conn, hit["entity_id"], field_key)
    if not rows:
        # 该字段在这条实体上一条都没有：等级轴上别的档位仍要如实列出可查范围，
        # 但绝不改查相邻字段来「凑」一个值。
        if axis in (AXIS_NONE, AXIS_TALENT):
            return
        axis_levels = _axis_available_levels(conn, hit["entity_id"], axis)
        if not axis_levels:
            return
        for level in axis_levels:
            if level not in result.available_levels:
                result.available_levels.append(level)
        result.available_levels.sort()
        decision = decide_levels(
            axis, axis_levels, explicit=wanted_levels, want_max=want_max and not wanted_levels
        )
        _record_decision(result, field_key, hit["entity_id"], axis_levels, decision)
        for level in decision.levels:
            if level is not None:
                _record_field_absent(result, field_key, hit["entity_id"], axis_levels, level)
        return

    groups = _group_levels(rows)
    for bucket in groups.values():
        for level in bucket:
            if level not in result.available_levels:
                result.available_levels.append(level)
    result.available_levels.sort()

    if axis in (AXIS_NONE, AXIS_TALENT):
        for row in rows:
            result.candidates.append(_fact_candidate(conn, hit, row))
        return

    for group, bucket in groups.items():
        representative = next(
            (row for row in rows if qualifier_group(row["qualifier"]) == group), None
        )
        extra = _row_extra(representative) if representative is not None else {}
        tier_count = extra.get("tier_count")
        gates = {
            level: gate_text(_row_extra(row))
            for row in rows
            if qualifier_group(row["qualifier"]) == group
            for level in (qualifier_level(row["qualifier"]),)
            if level is not None
        }
        decision = decide_levels(
            axis,
            bucket,
            explicit=wanted_levels,
            potential_kind=potential_kind_of(extra),
            tier_count=int(tier_count) if isinstance(tier_count, int) else None,
            want_max=want_max and not wanted_levels,
            note_levels=note_levels,
            gates=gates,
        )
        _record_decision(result, field_key, hit["entity_id"], bucket, decision)
        if decision.levels == (None,):
            # 不取等级的固定事实（无分级核心潜能等）：同子项只给一条固定描述
            picked = [row for row in rows if qualifier_group(row["qualifier"]) == group]
            if axis == AXIS_POTENTIAL:
                picked = picked[:1]
            for row in picked:
                result.candidates.append(_fact_candidate(conn, hit, row))
            continue
        for level in decision.levels:
            if level is None:
                continue
            matched = [
                row
                for row in rows
                if qualifier_group(row["qualifier"]) == group
                and qualifier_level(row["qualifier"]) == level
            ]
            if not matched:
                _record_field_absent(result, field_key, hit["entity_id"], bucket, level)
                continue
            for row in matched:
                result.candidates.append(
                    _fact_candidate(conn, hit, row, level_note=decision.note)
                )


def _record_decision(
    result: QueryResult,
    field_key: str,
    entity_id: int,
    available: Sequence[int],
    decision: LevelDecision,
) -> None:
    """把裁定结果写进证据：缺档说明与「不换邻档」理由都要可追溯。"""
    if decision.note:
        result.field_notes.append(
            {
                "field_key": field_key,
                "status": "level_note",
                "note": f"{field_key}：{decision.note}",
            }
        )
    if decision.missing:
        result.rejected.append(
            {
                "reason": "level_not_in_page",
                "field_key": field_key,
                "level": list(decision.missing),
                "available_levels": list(available),
                "entity_id": entity_id,
            }
        )


def _record_field_absent(
    result: QueryResult,
    field_key: str,
    entity_id: int,
    available: Sequence[int],
    level: int,
) -> None:
    """等级有效但该档没有这项指标：与「等级不在表内」分开记，不把有效等级说成无效。"""
    note = (
        f"等级 {level} 在等级表中有效，但该等级没有 {field_key} 这一项数据"
        "（不是等级无效）"
    )
    result.rejected.append(
        {
            "reason": "field_absent_at_level",
            "field_key": field_key,
            "level": level,
            "entity_id": entity_id,
            "available_levels": list(available),
        }
    )
    if not any(
        n["status"] == "field_absent_at_level" and n.get("field_key") == field_key
        for n in result.field_notes
    ):
        result.field_notes.append(
            {"field_key": field_key, "status": "field_absent_at_level", "note": note}
        )


# ---------------------------------------------------------------- mode=article


def _article_candidate(
    row: sqlite3.Row, entity_name: Optional[str], entity_kind: Optional[str]
) -> Candidate:
    return Candidate(
        kind="chunk",
        content_id=row["content_id"],
        title=row["title"] or row["title_alt"] or "",
        entity_id=row["entity_id"] if "entity_id" in row.keys() else None,
        entity_name=entity_name,
        entity_kind=entity_kind,
        field_key=row["field_key"] if "field_key" in row.keys() else None,
        value=row["body"] if "body" in row.keys() else "",
        source_path=row["source_path"],
        heading=row["heading"] if "heading" in row.keys() else "",
    )


def _query_term(conn: sqlite3.Connection, name: str) -> QueryResult:
    """术语查询：返回原文 + 注释 + 翻译，方向固定（显示=原文，含义=注释）。"""
    key = norm_key(name)
    rows = conn.execute(
        "SELECT t.lookup_norm,t.lang,t.display_term,t.meaning_text,t.translation_text,"
        "t.content_id,t.source_path,article.title,article.title_alt"
        " FROM term t JOIN article ON article.content_id=t.content_id"
        " WHERE t.lookup_norm=? OR instr(t.lookup_norm, ?) > 0"
        " ORDER BY t.content_id LIMIT 50",
        (key, key),
    ).fetchall()
    result = QueryResult("article", "ok" if rows else "not_found", "")
    if not rows:
        result.message = f"术语表未收录「{name}」"
        return result
    for row in rows:
        result.candidates.append(
            Candidate(
                kind="chunk",
                content_id=row["content_id"],
                title=row["title"] or row["title_alt"] or "",
                entity_id=None,
                entity_name=row["display_term"],
                entity_kind="term",
                field_key=f"term.{row['lang']}",
                value=row["display_term"],
                source_path=row["source_path"],
                heading=row["meaning_text"],
            )
        )
    result.stats = {"terms": len(rows)}
    return result


# ---------------------------------------------------------------- 礼物（只答具体道具）

# 礼物只这两类事实；类别名只进 internal_note，玩家可见文本里从不出现。
GIFT_FIELDS = ("gift.prefer", "gift.hate")
_GIFT_POLARITY_LABEL = {"prefer": "喜欢", "hate": "不喜欢"}
# 道具说明里的赠礼点数（原文实见「提升旅人2000点默契」），不另算偏好系数。
_BOND_POINTS_RE = re.compile(r"提升旅人\s*(\d+)\s*点默契")


def _asks_max_tier(intent: Dict[str, Any]) -> bool:
    text = str(intent.get("query") or intent.get("query_text") or intent.get("text") or "")
    return any(word in text for word in ("满叠", "满级", "最高档", "最高级", "顶档"))


def bond_points_of(conn: sqlite3.Connection, item_content_id: int) -> Optional[int]:
    """道具说明写明的默契点数；说明里没写就返回 None（不另算系数）。"""
    row = conn.execute(
        "SELECT extra_json FROM fact WHERE content_id=? AND field_key='item.desc'",
        (int(item_content_id),),
    ).fetchone()
    if row is None:
        return None
    raw = row["extra_json"]
    if raw:
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            data = {}
        if isinstance(data, dict) and isinstance(data.get("bond_points"), int):
            return int(data["bond_points"])
    desc_row = conn.execute(
        "SELECT value_text FROM fact WHERE content_id=? AND field_key='item.desc'",
        (int(item_content_id),),
    ).fetchone()
    if desc_row is None:
        return None
    match = _BOND_POINTS_RE.search(desc_row["value_text"])
    return int(match.group(1)) if match else None


def _join_items(items: Sequence[str], *, use_and: bool) -> str:
    """道具名串接。

    验收样例（计划 §4）对「喜欢」句用顿号通列，对「不喜欢」和按道具反查句在末项前
    用「和」；答复逐字对齐该样例，因此两种串接都保留，由调用方按问法选择。
    """
    names = [str(item) for item in items if str(item)]
    if not names:
        return ""
    if use_and and len(names) >= 2:
        return "、".join(names[:-1]) + "和" + names[-1]
    return "、".join(names)


@dataclass(slots=True)
class GiftRequest:
    """礼物复合问句的统一结构化请求（C6）。"""

    traveler_entity_ids: Tuple[int, ...] = ()
    item_entity_ids: Tuple[int, ...] = ()
    intents: Tuple[str, ...] = ()               # bond / preference / reverse / list
    polarity: Optional[str] = None              # "prefer" | "hate" | None


@dataclass(slots=True)
class GiftAnswerPart:
    """礼物问答的单个独立子项（偏好 / 反查 / 默契点数 / 喜好列表各自独立）。"""

    intent: str                                 # bond / preference / reverse / list
    status: str                                 # ok / not_found / clarify
    traveler_entity_ids: Tuple[int, ...] = ()
    item_entity_ids: Tuple[int, ...] = ()
    text: str = ""
    points: Optional[int] = None
    source_urls: Tuple[str, ...] = ()
    candidates: Tuple[Candidate, ...] = ()


@dataclass(slots=True)
class GiftAnswer:
    """礼物问答的统一结果：答复句 + 结构化候选 + 出处 + 独立子项 `parts`。"""

    status: str
    text: str
    kind: str                                   # list_prefer / list_hate / reverse / yes_no / bond / composite
    travel: str = ""
    polarity: str = ""
    item: str = ""
    items: List[str] = field(default_factory=list)
    points: Optional[int] = None
    candidates: List[Candidate] = field(default_factory=list)
    source_urls: List[str] = field(default_factory=list)
    parts: Tuple[GiftAnswerPart, ...] = ()


def _gift_field_candidates(
    conn: sqlite3.Connection,
    *,
    entity_id: int,
    field_key: str,
) -> List[Candidate]:
    rows = conn.execute(
        _fact_select(conn) + " WHERE fact.entity_id=? AND fact.field_key=? ORDER BY fact.ordinal",
        (entity_id, field_key),
    ).fetchall()
    hit = {"entity_id": entity_id, "canonical_name": "", "kind": "traveler"}
    return [_fact_candidate(conn, hit, row) for row in rows]


def _item_display_name(
    conn: sqlite3.Connection, item_cid: Optional[int], item_hit: Mapping[str, Any]
) -> str:
    """道具的正式名：优先实体规范名（去掉了「道具详情:」这类页面前缀）。"""
    name = str(item_hit.get("canonical_name") or "").strip()
    if name:
        return name
    if item_cid is None:
        return ""
    row = conn.execute("SELECT title FROM article WHERE content_id=?", (int(item_cid),)).fetchone()
    return str(row["title"]) if row else ""


def _entity_hit_by_id(conn: sqlite3.Connection, entity_id: int) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT entity_id, kind, canonical_name, content_id FROM entity WHERE entity_id=?",
        (int(entity_id),),
    ).fetchone()
    if row is None:
        return None
    return {
        "entity_id": int(row["entity_id"]),
        "kind": str(row["kind"]),
        "canonical_name": str(row["canonical_name"]),
        "content_id": int(row["content_id"]) if row["content_id"] is not None else None,
        "origin": "entity_id",
    }


def _traveler_gift_candidates(conn: sqlite3.Connection, item_cid: int, polarity: str) -> List[Candidate]:
    """按道具游戏 ID（`item_id`）与喜恶反查旅人，严格不按 `content_id` 充当游戏 ID。"""
    if schema_version(conn) < 3:
        return []
    item_id = _item_game_id(conn, int(item_cid))
    if not item_id:
        return []
    rows = conn.execute(
        "SELECT fact.source,e.entity_id,e.canonical_name," + _FACT_COLUMNS + _FACT_JOIN
        + " JOIN gift_relation gr ON fact.content_id=gr.traveler_cid"
        "     AND fact.qualifier='item:' || gr.item_id"
        " JOIN entity e ON e.entity_id=fact.entity_id"
        " WHERE gr.item_id=? AND gr.polarity=? AND gr.status='linked' AND fact.field_key=?"
        " ORDER BY fact.rowid",
        (item_id, polarity, f"gift.{polarity}"),
    ).fetchall()
    return [
        _fact_candidate(
            conn,
            {"entity_id": row["entity_id"], "canonical_name": row["canonical_name"], "kind": "traveler"},
            row,
        )
        for row in rows
    ]


def _resolve_items_in_query(
    conn: sqlite3.Connection, query: str, alias_index: Optional[Dict[str, List[Dict[str, Any]]]] = None
) -> List[Dict[str, Any]]:
    """问句里点名的全部道具实体（去重保序）；没点名返回空列表。"""
    if not query:
        return []
    index = alias_index if alias_index is not None else load_alias_index(conn)
    hits = find_entities(index, query, kind="item")
    out: List[Dict[str, Any]] = []
    seen: Set[int] = set()
    for hit in hits:
        eid = int(hit["entity_id"])
        if eid not in seen:
            seen.add(eid)
            out.append(hit)
    return out


def _dedup_entity_ids(raw_ids: Sequence[int]) -> Tuple[int, ...]:
    out: List[int] = []
    seen: Set[int] = set()
    for raw in raw_ids:
        eid = int(raw)
        if eid not in seen:
            seen.add(eid)
            out.append(eid)
    return tuple(out)


def _extract_typed_gift_ids(
    conn: sqlite3.Connection,
    candidates: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> Tuple[Tuple[int, ...], Tuple[int, ...]]:
    """从已解析的 typed span 候选提取 `(traveler_entity_ids, item_entity_ids)`。"""
    traveler_ids: List[int] = []
    item_ids: List[int] = []

    def _consume_item(entry: Any) -> None:
        if isinstance(entry, int) and not isinstance(entry, bool):
            row = conn.execute("SELECT kind FROM entity WHERE entity_id=?", (entry,)).fetchone()
            if row is not None:
                if row["kind"] == "traveler":
                    traveler_ids.append(entry)
                elif row["kind"] == "item":
                    item_ids.append(entry)
            return
        if not isinstance(entry, Mapping):
            return
        raw_eid = entry.get("entity_id")
        if raw_eid is None or isinstance(raw_eid, bool):
            return
        eid = int(raw_eid)
        kind = str(entry.get("kind") or entry.get("entity_kind") or "").strip()
        if not kind:
            row = conn.execute("SELECT kind FROM entity WHERE entity_id=?", (eid,)).fetchone()
            kind = str(row["kind"]) if row is not None else ""
        if kind == "traveler":
            traveler_ids.append(eid)
        elif kind == "item":
            item_ids.append(eid)

    if isinstance(candidates, Mapping):
        if "traveler_entity_ids" in candidates:
            for eid in candidates.get("traveler_entity_ids") or ():
                if isinstance(eid, int) and not isinstance(eid, bool):
                    traveler_ids.append(eid)
        if "item_entity_ids" in candidates:
            for eid in candidates.get("item_entity_ids") or ():
                if isinstance(eid, int) and not isinstance(eid, bool):
                    item_ids.append(eid)
        for key in ("traveler", "travelers"):
            for entry in candidates.get(key) or ():
                if isinstance(entry, int) and not isinstance(entry, bool):
                    traveler_ids.append(entry)
                else:
                    _consume_item(entry)
        for key in ("item", "items"):
            for entry in candidates.get(key) or ():
                if isinstance(entry, int) and not isinstance(entry, bool):
                    item_ids.append(entry)
                else:
                    _consume_item(entry)
        for key in ("entities", "spans"):
            for entry in candidates.get(key) or ():
                _consume_item(entry)
        if "entity_id" in candidates:
            _consume_item(candidates)
    else:
        for entry in candidates:
            _consume_item(entry)

    return _dedup_entity_ids(traveler_ids), _dedup_entity_ids(item_ids)


_GIFT_BOND_KEYWORDS: Tuple[str, ...] = ("默契", "多少点", "加多少", "加几点", "好感", "羁绊点数")
_GIFT_WHO_KEYWORDS: Tuple[str, ...] = (
    "谁", "适合送", "送谁", "谁喜欢", "谁不喜欢", "谁讨厌", "谁能送", "哪些人", "哪个角色", "哪位旅人",
)
_GIFT_PREF_KEYWORDS: Tuple[str, ...] = (
    "喜不喜欢", "喜欢还是不喜欢", "喜欢或不喜欢", "喜欢与否", "爱不爱",
    "喜欢", "喜好", "喜爱", "讨厌", "不喜欢", "厌恶", "反感", "合适", "适合", "偏好", "爱吃",
)
_GIFT_NEUTRAL_PAIR_PHRASES: Tuple[str, ...] = (
    "喜不喜欢", "喜欢还是不喜欢", "喜欢或不喜欢", "喜欢与否", "爱不爱",
)
_GIFT_HATE_KEYWORDS: Tuple[str, ...] = ("不喜欢", "讨厌", "厌恶", "不想要", "反感", "雷区", "忌口")
_GIFT_PREFER_KEYWORDS: Tuple[str, ...] = ("喜欢", "喜好", "喜爱", "想要", "爱用", "偏好", "适合送", "送给谁", "爱吃", "最爱")


def _first_keyword_pos(text: str, keywords: Sequence[str]) -> int:
    positions = [text.find(kw) for kw in keywords if kw in text]
    return min(positions) if positions else len(text) + 1


def _detect_gift_polarity(text: str) -> Optional[str]:
    if not text:
        return None
    cleaned = text
    for phrase in _GIFT_NEUTRAL_PAIR_PHRASES:
        cleaned = cleaned.replace(phrase, " ")
    if any(word in cleaned for word in _GIFT_HATE_KEYWORDS):
        return "hate"
    if any(word in text for word in _GIFT_PREFER_KEYWORDS):
        return "prefer"
    return None


def resolve_gift_request(
    conn: sqlite3.Connection,
    query: str,
    candidates: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> GiftRequest:
    """将问句与已解析实体候选归一为 `GiftRequest`（识别多形态与组合意图）。"""
    text = (query or "").strip()
    traveler_ids, item_ids = _extract_typed_gift_ids(conn, candidates)

    asks_bond = any(word in text for word in _GIFT_BOND_KEYWORDS)
    asks_who = any(word in text for word in _GIFT_WHO_KEYWORDS)
    asks_pref = any(word in text for word in _GIFT_PREF_KEYWORDS)

    intents: List[str] = []
    if traveler_ids and item_ids:
        if asks_bond and asks_pref:
            bond_pos = _first_keyword_pos(text, _GIFT_BOND_KEYWORDS)
            pref_pos = _first_keyword_pos(text, _GIFT_PREF_KEYWORDS)
            intents = ["bond", "preference"] if bond_pos <= pref_pos else ["preference", "bond"]
        elif asks_bond:
            intents = ["bond"]
        else:
            intents = ["preference"]
    elif item_ids:
        if asks_bond and (asks_who or asks_pref):
            bond_pos = _first_keyword_pos(text, _GIFT_BOND_KEYWORDS)
            who_pos = _first_keyword_pos(text, (*_GIFT_WHO_KEYWORDS, *_GIFT_PREF_KEYWORDS))
            intents = ["bond", "reverse"] if bond_pos <= who_pos else ["reverse", "bond"]
        elif asks_bond:
            intents = ["bond"]
        else:
            intents = ["reverse"]
    elif traveler_ids:
        intents = ["list"]

    polarity = _detect_gift_polarity(text)
    if polarity is None and any(intent in ("preference", "reverse", "list") for intent in intents):
        polarity = "prefer"

    return GiftRequest(
        traveler_entity_ids=traveler_ids,
        item_entity_ids=item_ids,
        intents=tuple(intents),
        polarity=polarity,
    )


def _item_bond_info(
    conn: sqlite3.Connection,
    item_hit: Mapping[str, Any],
) -> Tuple[Optional[int], Optional[str]]:
    item_cid = item_hit.get("content_id")
    if item_cid is not None:
        pts = bond_points_of(conn, int(item_cid))
        url = primary_source_url(conn, int(item_cid))
        if pts is not None:
            return pts, url
    item_eid = item_hit.get("entity_id")
    if item_eid is not None:
        row = conn.execute(
            "SELECT content_id, value_text, extra_json FROM fact WHERE entity_id=? AND field_key='item.desc' LIMIT 1",
            (int(item_eid),),
        ).fetchone()
        if row is not None:
            cid = int(row["content_id"])
            pts = bond_points_of(conn, cid)
            return pts, primary_source_url(conn, cid)
    url = primary_source_url(conn, int(item_cid)) if item_cid is not None else None
    return None, url


def answer_gift_question(
    conn: sqlite3.Connection,
    query: str = "",
    *,
    request: Optional[GiftRequest] = None,
    subject: str = "",
    item: str = "",
    polarity: str = "",
) -> Optional[GiftAnswer]:
    """礼物问答（两条链共用）：支持多形态并列与多意图独立 `GiftAnswerPart` 组合。

    只答具体道具名：类别名只在 internal_note，玩家可见文本里永不出现；缺偏好证据
    只说「未标注」不说「不能送」；不凭喜恶猜实际结算乘数。
    """
    text = (query or "").strip()

    if request is not None:
        req = request
        eff_polarity = req.polarity or (polarity if polarity in ("prefer", "hate") else "prefer")
    else:
        index = load_alias_index(conn)
        item_hits: List[Dict[str, Any]] = []
        if item:
            seen_i: Set[int] = set()
            for h in find_entities(index, item, kind="item"):
                eid = int(h["entity_id"])
                if eid not in seen_i:
                    seen_i.add(eid)
                    item_hits.append(h)
        if not item_hits:
            item_hits = _resolve_items_in_query(conn, text, index)

        traveler_hits: List[Dict[str, Any]] = []
        if subject:
            seen_t: Set[int] = set()
            for h in find_entities(index, subject, kind="traveler"):
                eid = int(h["entity_id"])
                if eid not in seen_t:
                    seen_t.add(eid)
                    traveler_hits.append(h)
        if not traveler_hits:
            seen_t = set()
            for h in find_entities(index, text, kind="traveler"):
                eid = int(h["entity_id"])
                if eid not in seen_t:
                    seen_t.add(eid)
                    traveler_hits.append(h)

        req = resolve_gift_request(
            conn,
            text,
            {"traveler": traveler_hits, "item": item_hits},
        )
        if polarity in ("prefer", "hate"):
            eff_polarity = polarity
        else:
            eff_polarity = req.polarity or "prefer"

    if not req.intents:
        return None

    multi_intent = len(req.intents) > 1
    parts: List[GiftAnswerPart] = []

    traveler_map: Dict[int, Dict[str, Any]] = {}
    for teid in req.traveler_entity_ids:
        hit = _entity_hit_by_id(conn, teid)
        if hit is not None:
            traveler_map[teid] = hit

    item_map: Dict[int, Dict[str, Any]] = {}
    for ieid in req.item_entity_ids:
        hit = _entity_hit_by_id(conn, ieid)
        if hit is not None:
            item_map[ieid] = hit

    for intent_kind in req.intents:
        if intent_kind == "bond":
            for ieid in req.item_entity_ids:
                item_hit = item_map.get(ieid)
                if item_hit is None:
                    continue
                item_cid = item_hit.get("content_id")
                item_name = _item_display_name(conn, item_cid, item_hit)
                points, item_url = _item_bond_info(conn, item_hit)
                urls = (item_url,) if item_url else ()
                if points is None:
                    if request is None and not multi_intent and len(req.item_entity_ids) == 1:
                        return None
                    parts.append(
                        GiftAnswerPart(
                            intent="bond",
                            status="not_found",
                            traveler_entity_ids=(),
                            item_entity_ids=(ieid,),
                            text=f"{item_name}未标注默契点数。",
                            points=None,
                            source_urls=urls,
                            candidates=(),
                        )
                    )
                else:
                    parts.append(
                        GiftAnswerPart(
                            intent="bond",
                            status="ok",
                            traveler_entity_ids=(),
                            item_entity_ids=(ieid,),
                            text=f"{item_name}能增加 {points} 点默契。",
                            points=points,
                            source_urls=urls,
                            candidates=(),
                        )
                    )

        elif intent_kind == "preference":
            single_pair = (
                not multi_intent
                and len(req.traveler_entity_ids) == 1
                and len(req.item_entity_ids) == 1
            )
            for teid in req.traveler_entity_ids:
                traveler_hit = traveler_map.get(teid)
                if traveler_hit is None:
                    continue
                t_name = str(traveler_hit["canonical_name"])
                t_cid = traveler_hit.get("content_id")
                t_url = primary_source_url(conn, int(t_cid)) if t_cid is not None else None
                for ieid in req.item_entity_ids:
                    item_hit = item_map.get(ieid)
                    if item_hit is None:
                        continue
                    item_cid = item_hit.get("content_id")
                    item_name = _item_display_name(conn, item_cid, item_hit)
                    item_id = _item_game_id(conn, int(item_cid)) if item_cid is not None else ""
                    row = None
                    if item_id:
                        qualifier = f"item:{item_id}"
                        row = conn.execute(
                            _fact_select(conn)
                            + " WHERE fact.entity_id=? AND fact.qualifier=?"
                            " AND fact.field_key IN ('gift.prefer','gift.hate')"
                            " ORDER BY fact.field_key=? DESC LIMIT 1",
                            (teid, qualifier, f"gift.{eff_polarity}"),
                        ).fetchone()
                    candidate = _fact_candidate(conn, traveler_hit, row) if row is not None else None
                    if candidate is not None and candidate.field_key:
                        actual = candidate.field_key.split(".", 1)[1]
                        part_text = (
                            f"{_GIFT_POLARITY_LABEL[actual]}。"
                            if single_pair
                            else f"{t_name}{_GIFT_POLARITY_LABEL[actual]}{item_name}。"
                        )
                        c_url = candidate.source_url or t_url
                        parts.append(
                            GiftAnswerPart(
                                intent="preference",
                                status="ok",
                                traveler_entity_ids=(teid,),
                                item_entity_ids=(ieid,),
                                text=part_text,
                                source_urls=(c_url,) if c_url else (),
                                candidates=(candidate,),
                            )
                        )
                    else:
                        part_text = (
                            "未标注。"
                            if single_pair
                            else f"{t_name}对{item_name}的礼物偏好未标注。"
                        )
                        parts.append(
                            GiftAnswerPart(
                                intent="preference",
                                status="not_found",
                                traveler_entity_ids=(teid,),
                                item_entity_ids=(ieid,),
                                text=part_text,
                                source_urls=(t_url,) if t_url else (),
                                candidates=(),
                            )
                        )

        elif intent_kind == "reverse":
            asks_who = any(word in text for word in _GIFT_WHO_KEYWORDS)
            for ieid in req.item_entity_ids:
                item_hit = item_map.get(ieid)
                if item_hit is None:
                    continue
                item_cid = item_hit.get("content_id")
                item_name = _item_display_name(conn, item_cid, item_hit)
                cands = (
                    _traveler_gift_candidates(conn, int(item_cid), eff_polarity)
                    if item_cid is not None
                    else []
                )
                names = list(dict.fromkeys(c.entity_name for c in cands if c.entity_name))
                if names:
                    matched_teids = tuple(
                        dict.fromkeys(int(c.entity_id) for c in cands if c.entity_id is not None)
                    )
                    urls = tuple(dict.fromkeys(c.source_url for c in cands if c.source_url))
                    parts.append(
                        GiftAnswerPart(
                            intent="reverse",
                            status="ok",
                            traveler_entity_ids=matched_teids,
                            item_entity_ids=(ieid,),
                            text=f"{_join_items(names, use_and=True)}都{_GIFT_POLARITY_LABEL[eff_polarity]}{item_name}。",
                            source_urls=urls,
                            candidates=tuple(cands),
                        )
                    )
                else:
                    if request is None and not multi_intent and asks_who:
                        return None
                    item_url = primary_source_url(conn, int(item_cid)) if item_cid is not None else None
                    parts.append(
                        GiftAnswerPart(
                            intent="reverse",
                            status="not_found",
                            traveler_entity_ids=(),
                            item_entity_ids=(ieid,),
                            text=f"暂未标注{_GIFT_POLARITY_LABEL[eff_polarity]}{item_name}的旅人。",
                            source_urls=(item_url,) if item_url else (),
                            candidates=(),
                        )
                    )

        elif intent_kind == "list":
            field_key = f"gift.{eff_polarity}"
            for teid in req.traveler_entity_ids:
                traveler_hit = traveler_map.get(teid)
                if traveler_hit is None:
                    continue
                t_name = str(traveler_hit["canonical_name"])
                t_cid = traveler_hit.get("content_id")
                t_url = primary_source_url(conn, int(t_cid)) if t_cid is not None else None
                cands = _gift_field_candidates(conn, entity_id=teid, field_key=field_key)
                names = [c.value for c in cands if c.value]
                if names:
                    urls = tuple(dict.fromkeys(c.source_url for c in cands if c.source_url))
                    parts.append(
                        GiftAnswerPart(
                            intent="list",
                            status="ok",
                            traveler_entity_ids=(teid,),
                            item_entity_ids=(),
                            text=f"{t_name}{_GIFT_POLARITY_LABEL[eff_polarity]}{_join_items(names, use_and=eff_polarity != 'prefer')}。",
                            source_urls=urls,
                            candidates=tuple(cands),
                        )
                    )
                else:
                    if request is None and not multi_intent and len(req.traveler_entity_ids) == 1:
                        return None
                    parts.append(
                        GiftAnswerPart(
                            intent="list",
                            status="not_found",
                            traveler_entity_ids=(teid,),
                            item_entity_ids=(),
                            text=f"{t_name}暂未标注{_GIFT_POLARITY_LABEL[eff_polarity]}的礼物。",
                            source_urls=(t_url,) if t_url else (),
                            candidates=(),
                        )
                    )

    if not parts:
        return None

    overall_status = "ok" if any(p.status == "ok" for p in parts) else (
        "clarify" if any(p.status == "clarify" for p in parts) else "not_found"
    )
    combined_text = " ".join(p.text for p in parts if p.text)
    combined_candidates: List[Candidate] = []
    combined_urls: List[str] = []
    seen_urls: Set[str] = set()
    for part in parts:
        combined_candidates.extend(part.candidates)
        for u in part.source_urls:
            if u and u not in seen_urls:
                seen_urls.add(u)
                combined_urls.append(u)

    if len(req.intents) > 1:
        kind = "composite"
    else:
        only_intent = req.intents[0]
        if only_intent == "bond":
            kind = "bond"
        elif only_intent == "preference":
            kind = "yes_no"
        elif only_intent == "reverse":
            kind = "reverse"
        else:
            kind = "list_hate" if eff_polarity == "hate" else "list_prefer"

    travel_names = [
        str(traveler_map[teid]["canonical_name"])
        for teid in req.traveler_entity_ids
        if teid in traveler_map
    ]
    item_names = [
        _item_display_name(conn, item_map[ieid].get("content_id"), item_map[ieid])
        for ieid in req.item_entity_ids
        if ieid in item_map
    ]
    primary_item = item_names[0] if item_names else ""

    agg_items: List[str] = []
    for part in parts:
        if part.intent == "list":
            for c in part.candidates:
                if c.value and c.value not in agg_items:
                    agg_items.append(c.value)
        elif part.intent == "reverse":
            for c in part.candidates:
                if c.entity_name and c.entity_name not in agg_items:
                    agg_items.append(c.entity_name)
        elif part.intent == "preference" and part.status == "ok":
            for ieid in part.item_entity_ids:
                if ieid in item_map:
                    iname = _item_display_name(conn, item_map[ieid].get("content_id"), item_map[ieid])
                    if iname and iname not in agg_items:
                        agg_items.append(iname)

    points_val = next((p.points for p in parts if p.points is not None), None)

    if kind == "yes_no" and len(parts) == 1:
        part0 = parts[0]
        actual_pol = (
            part0.candidates[0].field_key.split(".", 1)[1]
            if part0.candidates and part0.candidates[0].field_key
            else ""
        )
        out_polarity = actual_pol
    else:
        out_polarity = eff_polarity

    travel_label = "、".join(travel_names)
    if not travel_label and kind == "bond" and primary_item:
        travel_label = primary_item

    return GiftAnswer(
        status=overall_status,
        text=combined_text,
        kind=kind,
        travel=travel_label,
        polarity=out_polarity,
        item=primary_item,
        items=agg_items,
        points=points_val,
        candidates=combined_candidates,
        source_urls=combined_urls,
        parts=tuple(parts),
    )


def _item_game_id(conn: sqlite3.Connection, content_id: int) -> str:
    """道具页 → 来源里的道具 ID（礼物限定符 `item:<ID>` 用的是这个值）。

    这个 ID 由 P3 在建库时从礼物关系带进 `extra.item_id`，因此优先读事实自身的
    `extra`，不按内容 ID 反推。v2 旧代没有道具层，也没有 `article.external_id` 列。
    """
    row = conn.execute(
        "SELECT extra_json FROM fact WHERE content_id=? AND field_key LIKE 'item.%' LIMIT 1",
        (int(content_id),),
    ).fetchone()
    raw = row["extra_json"] if row else None
    if raw:
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            data = {}
        if isinstance(data, dict) and data.get("item_id"):
            return str(data["item_id"])
    if schema_version(conn) < 3:
        return ""
    ar = conn.execute("SELECT external_id FROM article WHERE content_id=?", (int(content_id),)).fetchone()
    return str(ar["external_id"]) if ar and ar["external_id"] else ""


# 槽位是**结构维度**（走 field_key），不是效果正文里的字；当成字去匹配必然全不中。
_SLOT_KEYS = {"slot", "position", "栏位", "槽位", "位"}
_SLOT_FIELDS = {
    "主位": "sigil.main_effect",
    "主位效果": "sigil.main_effect",
    "主": "sigil.main_effect",
    "辅位": "sigil.sub_effect",
    "辅位效果": "sigil.sub_effect",
    "辅": "sigil.sub_effect",
    "协奏": "sigil.secondary_effect",
    "协奏效果": "sigil.secondary_effect",
}


def _split_slot_condition(
    conditions: Dict[str, str], fields: List[str]
) -> Tuple[Dict[str, str], Optional[str], Optional[str]]:
    """拆出「槽位」条件：返回（其余文字条件, 槽位原文, 命中不到字段的说明）。"""
    slot_value = None
    textual: Dict[str, str] = {}
    for key, value in conditions.items():
        if norm_key(key) in _SLOT_KEYS:
            slot_value = value
        else:
            textual[key] = value
    if not slot_value:
        return textual, None, None
    mapped = _SLOT_FIELDS.get(slot_value.strip()) or _SLOT_FIELDS.get(norm_key(slot_value).strip())
    if mapped is None:
        # 词表外槽位：退回当普通文字条件，宁可零命中也不猜
        textual["slot"] = slot_value
        return textual, None, None
    if fields and mapped not in fields:
        return textual, mapped, f"槽位「{slot_value}」对应 {mapped}，但请求的字段是 {fields}"
    return textual, mapped, None


def _query_gift(
    conn: sqlite3.Connection,
    intent: Dict[str, Any],
    hits: Sequence[Dict[str, Any]],
    name: str,
    fields: Sequence[str],
    wanted_levels: Sequence[int],
) -> QueryResult:
    """精确链的礼物问句：与自然语言链共用 `answer_gift_question` 的裁定与串接。"""
    text = str(intent.get("query") or intent.get("query_text") or intent.get("text") or "")
    polarity = "prefer"
    if "gift.hate" in fields:
        polarity = "hate"
    if "gift.prefer" in fields and "gift.hate" not in fields:
        polarity = "prefer"

    traveler_hits = [h for h in hits if h.get("kind") == "traveler"]
    if traveler_hits:
        index = load_alias_index(conn)
        item_raw = str(intent.get("item") or "").strip()
        item_hits = find_entities(index, item_raw, kind="item") if item_raw else _resolve_items_in_query(conn, text, index)
        req = resolve_gift_request(conn, text, {"traveler": traveler_hits, "item": item_hits})
        if req.polarity is None or ("gift.hate" in fields and "gift.prefer" not in fields and not text):
            req = GiftRequest(
                traveler_entity_ids=req.traveler_entity_ids,
                item_entity_ids=req.item_entity_ids,
                intents=req.intents,
                polarity=polarity,
            )
        answer = answer_gift_question(conn, text, request=req, polarity=polarity)
        if answer is not None and answer.status == "not_found" and len(answer.parts) == 1 and answer.parts[0].intent == "list":
            answer = None
    else:
        somebody = hits[0] if hits else None
        subject = str(somebody["canonical_name"]) if somebody else name
        answer = answer_gift_question(
            conn,
            text,
            subject=subject,
            item=str(intent.get("item") or ""),
            polarity=polarity,
        )
    if answer is None:
        subject_label = str(hits[0]["canonical_name"]) if hits else name
        return QueryResult(
            "field",
            "not_found",
            f"「{subject_label}」的礼物喜好没有可答的具体道具",
            subject_name=name,
        )
    result = QueryResult("field", answer.status, answer.text, subject_name=name)
    result.candidates.extend(answer.candidates)
    result.stats = {
        "gift_kind": answer.kind,
        "gift_items": list(answer.items),
        "gift_points": answer.points,
        "gift_source_urls": [url for url in answer.source_urls if url],
        "levels": list(wanted_levels),
    }
    return result


def _query_field_by_conditions(
    conn: sqlite3.Connection, intent: Dict[str, Any], kind: Optional[str]
) -> QueryResult:
    """描述题（无主体名）：「那个加水系伤害、获得护盾时触发的主位效果」。

    判定要求**同一条效果内**同时满足所有条件：候选先取该 kind 下该 field_key 的
    `fact`，再逐条检查条件词是否都出现在**这一条** `value_text` 里。不做跨条词袋。
    槽位（主位/辅位）是结构维度，用来收窄 field_key，不当正文字串匹配。
    """
    raw_fields = intent.get("fields") or []
    if isinstance(raw_fields, str):
        raw_fields = [raw_fields]
    fields = [f for f in (resolve_field(x) for x in raw_fields) if f]
    if not fields:
        return QueryResult("field", "clarify", "描述题需要 intent.fields（要查哪类字段）")
    conditions = {k: str(v) for k, v in (intent.get("conditions") or {}).items() if v}
    conditions, slot_field, slot_conflict = _split_slot_condition(conditions, fields)
    if slot_conflict:
        result = QueryResult("field", "not_found", slot_conflict)
        result.stats = {"scanned_facts": 0, "matched": 0, "conditions": conditions}
        return result
    if slot_field:
        fields = [slot_field]

    where = ["fact.field_key IN (%s)" % ",".join("?" for _ in fields)]
    args: List[Any] = list(fields)
    if kind:
        where.append("article.entity_kind = ?")
        args.append(kind)
    rows = conn.execute(
        "SELECT fact.entity_id,fact.field_key,fact.qualifier,fact.ordinal,fact.value_text,"
        "fact.source_path,fact.content_id,article.title,article.title_alt,article.entity_kind,"
        "article.entity_name FROM fact JOIN article ON article.content_id=fact.content_id"
        " WHERE " + " AND ".join(where) + " ORDER BY fact.content_id,fact.field_key,fact.ordinal",
        args,
    ).fetchall()

    result = QueryResult("field", "ok", "")
    matched = 0
    for row in rows:
        text = row["value_text"]
        missing = [k for k, v in conditions.items() if v not in text]
        if missing:
            result.rejected.append(
                {
                    "reason": "condition_not_in_same_entry",
                    "missing": missing,
                    "content_id": row["content_id"],
                    "field_key": row["field_key"],
                    "source_path": row["source_path"],
                    "value": text[:80],
                }
            )
            continue
        matched += 1
        result.candidates.append(
            Candidate(
                kind="fact",
                content_id=row["content_id"],
                title=row["title"] or row["title_alt"] or "",
                entity_id=row["entity_id"],
                entity_name=row["entity_name"],
                entity_kind=row["entity_kind"],
                field_key=row["field_key"],
                qualifier=row["qualifier"],
                ordinal=row["ordinal"],
                value=text,
                source_path=row["source_path"],
            )
        )
    result.stats = {"scanned_facts": len(rows), "matched": matched, "conditions": conditions}
    if not matched:
        result.status = "not_found"
        result.message = (
            f"没有单条效果能同时满足这些条件：{conditions}（初筛 {len(rows)} 条，"
            "均因条件不同条被剔除）"
        )
    return result


def _query_subject_catalog(
    conn: sqlite3.Connection,
    intent: Dict[str, Any],
    hits: Sequence[Dict[str, Any]],
    name: str,
) -> QueryResult:
    """`mode=article` 但只有主体名：列出该名字下的全部条目（每个候选一条，附来源）。

    同名多条目（旅人档案 / 对话小节 / 立绘设计稿）必须**全部保留**，不按板块顺序挑一条。
    """
    result = QueryResult("article", "ok", "", subject_name=name)
    result.also_named = _multi_entity_note(hits, conn) if len(hits) > 1 else []
    seen: Set[int] = set()
    for hit in hits:
        if hit["content_id"] in seen:
            continue
        seen.add(hit["content_id"])
        row = conn.execute(
            "SELECT a.content_id,a.title,a.title_alt,a.entity_kind,a.entity_name,a.category,"
            "a.availability,a.word_count,a.schema,"
            "(SELECT COUNT(*) FROM media_ref m WHERE m.content_id=a.content_id) AS media_total,"
            "(SELECT COUNT(*) FROM chunk c WHERE c.content_id=a.content_id) AS chunk_total"
            " FROM article a WHERE a.content_id=?",
            (hit["content_id"],),
        ).fetchone()
        if row is None:
            continue
        result.candidates.append(
            Candidate(
                kind="chunk",
                content_id=row["content_id"],
                title=row["title"] or row["title_alt"] or "",
                entity_id=hit["entity_id"],
                entity_name=row["entity_name"],
                entity_kind=row["entity_kind"],
                field_key="article.catalog",
                value=(
                    f"kind={row['entity_kind']} category={row['category']} "
                    f"schema={row['schema']} word_count={row['word_count']} "
                    f"media={row['media_total']} chunks={row['chunk_total']} "
                    f"availability={row['availability']}"
                ),
                source_path="/",
                heading="(条目概览，不是正文)",
            )
        )
    if not result.candidates:
        result.status = "not_found"
        result.message = f"「{name}」没有可列出的条目"
    return result


def _query_article(
    conn: sqlite3.Connection,
    intent: Dict[str, Any],
    hits: Sequence[Dict[str, Any]],
    name: str,
) -> QueryResult:
    needle = (
        intent.get("query") or intent.get("query_text") or intent.get("text") or ""
    ).strip()
    result = QueryResult("article", "ok", "", subject_name=name)
    result.also_named = _multi_entity_note(hits, conn) if len(hits) > 1 else []
    if not needle:
        result.status = "clarify"
        result.message = "mode=article 需要 intent.query 文本"
        return result

    literal = (intent.get("literal") or "").strip() or None
    tokens = [t for t in needle.split() if t]
    limit = int(intent.get("limit") or DEFAULT_FTS_LIMIT)
    content_ids = [h["content_id"] for h in hits]
    placeholders = ",".join("?" for _ in content_ids)
    sql = (
        "SELECT c.chunk_id,c.content_id,c.source_path,c.heading,c.body,c.block_kind,"
        "article.title,article.title_alt"
        " FROM chunk_fts JOIN chunk c ON c.chunk_id=chunk_fts.rowid"
        " JOIN article ON article.content_id=c.content_id"
        f" WHERE c.content_id IN ({placeholders}) AND chunk_fts MATCH ?"
        " ORDER BY c.chunk_id"
    )
    fts_rows = conn.execute(sql, list(content_ids) + [fts_query(needle)]).fetchall()
    _finalize_article_result(result, fts_rows, literal, limit, tokens=tokens)
    if result.status == "not_found" and not result.rejected:
        # FTS 短语在「同实体、零命中」时补一次原文字面子串兜底：
        # 若库里确实存在该字面串而 FTS 没给出，说明是 token 化差异，不能报成「没有」。
        probe = literal or needle
        rows = conn.execute(
            "SELECT c.chunk_id,c.content_id,c.source_path,c.heading,c.body,c.block_kind,"
            "article.title,article.title_alt"
            " FROM chunk c JOIN article ON article.content_id=c.content_id"
            f" WHERE c.content_id IN ({placeholders}) AND instr(c.body, ?) > 0"
            " ORDER BY c.chunk_id",
            list(content_ids) + [probe],
        ).fetchall()
        if rows:
            _finalize_article_result(result, rows, literal, limit, tokens=tokens)
            result.stats["fts_fallback"] = "instr_substring"
            result.message = (
                "FTS 短语未命中，改用原文子串复核命中"
                f"（{len(rows)} 条）；来源仍是库内原文"
            )
    if result.status == "not_found":
        titles = _title_candidates(conn, needle, None, limit)
        if titles:
            result.candidates = titles
            result.status = "ok"
            result.stats["title_hits"] = len(titles)
            result.message = (
                f"正文没有命中，命中 {len(titles)} 个标题；"
                "标题命中不等于正文回答，需要正文请给更具体的原文片段"
            )
    return result


def _query_article_by_text(
    conn: sqlite3.Connection, intent: Dict[str, Any], kind: Optional[str]
) -> QueryResult:
    """无名称的描述题：用原文子串在全库同条检索。

    `literal` 必填——它是**原文里真实出现的子串**，用于 `instr(body, ?)` 复核；
    `query` 只是 FTS 短语。可选 `kind`（sigil/traveler/monster/...）与
    `field_key` 收窄范围，不收窄就全库找，并把每个候选的来源与归属一并给出。
    """
    literal = (intent.get("literal") or intent.get("query_text") or "").strip() or None
    needle = (intent.get("query") or intent.get("query_text") or literal or "").strip()
    result = QueryResult("article", "ok", "")
    if not needle:
        result.status = "clarify"
        result.message = "无名称的描述检索需要 literal（原文子串）或 query"
        return result

    tokens = [t for t in needle.split() if t]
    limit = int(intent.get("limit") or DEFAULT_FTS_LIMIT)
    where = ["chunk_fts MATCH ?"]
    args: List[Any] = [fts_query(needle)]
    if kind and kind not in ("term",):
        where.append("article.entity_kind = ?")
        args.append(kind)
    if intent.get("field_key"):
        where.append("c.block_kind = ?")
        args.append(str(intent["field_key"]))
    sql = (
        "SELECT c.chunk_id,c.content_id,c.source_path,c.heading,c.body,c.block_kind,"
        "article.title,article.title_alt,article.entity_kind,article.entity_name"
        " FROM chunk_fts JOIN chunk c ON c.chunk_id=chunk_fts.rowid"
        " JOIN article ON article.content_id=c.content_id"
        " WHERE " + " AND ".join(where) +
        " ORDER BY c.content_id,c.chunk_id"
    )
    fts_rows = conn.execute(sql, args).fetchall()
    _finalize_article_result(
        result, fts_rows, literal, limit, keep_entity=True, tokens=tokens,
    )
    if result.status == "not_found":
        titles = _title_candidates(conn, needle, kind, limit)
        if titles:
            result.candidates = titles
            result.status = "ok"
            result.stats["title_hits"] = len(titles)
            result.message = (
                f"正文没有命中，命中 {len(titles)} 个标题；"
                "标题命中不等于正文回答，需要正文请给更具体的原文片段"
            )
    return result


def _verify_body(body: str, literal: Optional[str], tokens: Sequence[str]) -> bool:
    """原文复核。

    - 给了 `literal`：要求它是 `body` 的真实子串（跨标点假命中在这里被剔除）；
    - 没给：要求**每个**查询 token 都出现在 `body` 里（多词查询是"都要有"，不是"连成一串"）。
    """
    if literal:
        return literal in body
    return all(token in body for token in tokens)


def _finalize_article_result(
    result: QueryResult,
    fts_rows: Sequence[sqlite3.Row],
    literal: Optional[str],
    limit: int,
    *,
    keep_entity: bool = False,
    tokens: Sequence[str] = (),
) -> None:
    """**先复核再截断**：假命中先被剔除，截断只作用在已复核通过的候选上。"""
    verified: List[Candidate] = []
    for row in fts_rows:
        body = row["body"]
        if not _verify_body(body, literal, tokens):
            result.rejected.append(
                {
                    "reason": "body_substring_mismatch",
                    "content_id": row["content_id"],
                    "source_path": row["source_path"],
                    "body": body[:80],
                }
            )
            continue
        entity_name = row["entity_name"] if keep_entity else None
        entity_kind = row["entity_kind"] if keep_entity else None
        verified.append(_article_candidate(row, entity_name, entity_kind))
    result.stats = {
        "fts_hits": len(fts_rows),
        "verified": len(verified),
        "rejected": len(result.rejected),
        "limit": limit,
        "truncated": max(0, len(verified) - limit),
        "distinct_articles": len({c.content_id for c in verified}),
    }
    result.candidates = verified[:limit]
    if not verified:
        result.status = "not_found"
        probe = literal or " ".join(tokens)
        result.message = f"FTS 初筛 {len(fts_rows)} 条，经原文复核（{probe!r}）后无合格候选"
    elif len(verified) > limit:
        result.message = f"合格候选 {len(verified)} 条，按 limit={limit} 截断，剩余见 stats.truncated"


def _title_candidates(
    conn: sqlite3.Connection, needle: str, kind: Optional[str], limit: int
) -> List[Candidate]:
    """标题命中：`mode=article` 要能"找到这篇文章"。

    标题命中**不冒充正文回答**——候选的 `field_key` 写 `article.title`，调用方据此区分
    「这是标题匹配」与「正文里真提到了」。
    """
    if not needle:
        return []
    where = ["(instr(article.title, ?) > 0 OR instr(IFNULL(article.title_alt,''), ?) > 0)"]
    args: List[Any] = [needle, needle]
    if kind and kind != "term":
        where.append("article.entity_kind = ?")
        args.append(kind)
    sql = (
        "SELECT article.content_id,article.title,article.title_alt,article.entity_kind,"
        "article.entity_name,article.availability FROM article WHERE "
        + " AND ".join(where)
        + " ORDER BY article.content_id LIMIT ?"
    )
    args.append(limit)
    out: List[Candidate] = []
    for row in conn.execute(sql, args):
        title = row["title"] or row["title_alt"] or ""
        out.append(
            Candidate(
                kind="chunk",
                content_id=row["content_id"],
                title=title,
                entity_id=None,
                entity_name=row["entity_name"],
                entity_kind=row["entity_kind"],
                field_key="article.title",
                value=title,
                source_path="/",
                heading="(标题命中，不是正文)",
            )
        )
    return out


# ---------------------------------------------------------------- mode=media


def _query_media(
    conn: sqlite3.Connection,
    intent: Dict[str, Any],
    hits: Sequence[Dict[str, Any]],
    name: str,
) -> QueryResult:
    result = QueryResult("media", "ok", "", subject_name=name)
    result.also_named = _multi_entity_note(hits, conn) if len(hits) > 1 else []
    groups = intent.get("groups") or []
    if isinstance(groups, str):
        groups = [groups]
    wanted_groups = [str(g) for g in groups]

    content_ids = [h["content_id"] for h in hits]
    placeholders = ",".join("?" for _ in content_ids)
    if wanted_groups:
        gph = ",".join("?" for _ in wanted_groups)
        rows = conn.execute(
            "SELECT m.*,article.title,article.title_alt FROM media_ref m"
            " JOIN article ON article.content_id=m.content_id"
            f" WHERE m.content_id IN ({placeholders}) AND m.group_label IN ({gph})",
            list(content_ids) + wanted_groups,
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT m.*,article.title,article.title_alt FROM media_ref m"
            " JOIN article ON article.content_id=m.content_id"
            f" WHERE m.content_id IN ({placeholders})",
            list(content_ids),
        ).fetchall()

    # 真实节点顺序：指针里的下标按数字比较（10 排在 2 之后），不能按字符串排。
    rows = sorted(
        rows,
        key=lambda r: (r["content_id"], natural_key(r["source_path"]), r["ordinal"]),
    )

    result.available_groups = sorted(
        {
            r["group_label"]
            for r in conn.execute(
                "SELECT DISTINCT group_label FROM media_ref"
                f" WHERE content_id IN ({placeholders}) AND group_label IS NOT NULL",
                list(content_ids),
            )
        }
    )
    if wanted_groups and not rows:
        result.status = "invalid_intent"
        result.message = f"这些分组在该实体下不存在：{wanted_groups}"
        return result

    for row in rows:
        kind_ok = row["kind"] in SENDABLE_KINDS
        role_ok = row["role"] in SENDABLE_ROLES
        judged = row["role_status"] == "judged"
        if not (kind_ok and role_ok and judged):
            result.rejected.append(
                {
                    "reason": "kind_not_sendable" if not kind_ok else "role_not_sendable",
                    "content_id": row["content_id"],
                    "source_path": row["source_path"],
                    "media_kind": row["kind"],
                    "role": row["role"],
                    "role_status": row["role_status"],
                    "role_evidence": row["role_evidence"],
                }
            )
            continue
        result.candidates.append(
            Candidate(
                kind="media",
                content_id=row["content_id"],
                title=row["title"] or row["title_alt"] or "",
                entity_id=row["entity_id"],
                entity_name=name,
                entity_kind=None,
                source_path=row["source_path"],
                group_label=row["group_label"],
                role=row["role"],
                role_status=row["role_status"],
                role_evidence=row["role_evidence"],
                media_kind=row["kind"],
                url=row["url"],
                side=row["side"],
                equivalent_text=row["equivalent_text"],
            )
        )
    result.media_policy = {
        "sendable_kinds": list(SENDABLE_KINDS),
        "sendable_roles": list(SENDABLE_ROLES),
        "note": "kind 不是图片/图集，或 role 不在 sendable_roles、role_status!=judged 的媒体不进入"
        "发送候选（计划 4.4）；本模块只返回结构化结果，不发送任何消息。",
    }
    if not result.candidates:
        result.status = "not_found"
        result.message = "没有已判定用途的媒体（未判定条目需人工复核，不发送）"
    return result


# ---------------------------------------------------------------- mode=catalog


def query_text(
    conn: sqlite3.Connection,
    query: str,
    **kwargs: Any,
) -> "what_rag.QueryReport":
    """Stage 2/3 自然语言混合检索入口（转发至 what_rag.query_text）。"""
    import what_rag

    return what_rag.query_text(conn, query, **kwargs)


def needs_semantic_search(
    conn: sqlite3.Connection,
    query: str,
    **kwargs: Any,
) -> Tuple[Optional["what_rag.QueryReport"], bool]:
    """先跑硬护栏与确定性事实；需要进入开放语义检索时才返回 `(None, True)`。"""
    import what_rag

    return what_rag.needs_semantic_search(conn, query, **kwargs)


def _query_catalog(
    conn: sqlite3.Connection,
    intent: Dict[str, Any],
    hits: Sequence[Dict[str, Any]],
    name: str,
) -> QueryResult:
    """只列事实，不下载、不发送：字段清单、分组、等级、各类媒体数量。"""
    result = QueryResult("catalog", "ok", "", subject_name=name)
    result.also_named = _multi_entity_note(hits, conn) if len(hits) > 1 else []
    for hit in hits:
        entity_id = hit["entity_id"]
        for row in conn.execute(
            "SELECT DISTINCT field_key FROM fact WHERE entity_id=? ORDER BY field_key",
            (entity_id,),
        ):
            result.available_fields.append(row["field_key"])
        for row in conn.execute(
            "SELECT DISTINCT group_label FROM media_ref WHERE entity_id=? AND group_label IS NOT NULL",
            (entity_id,),
        ):
            result.available_groups.append(row["group_label"])
        for level in _page_levels(conn, entity_id):
            result.available_levels.append(level)
        for row in conn.execute(
            "SELECT COUNT(*) AS n,kind FROM media_ref WHERE entity_id=? GROUP BY kind", (entity_id,)
        ):
            result.candidates.append(
                Candidate(
                    kind="fact",
                    content_id=hit["content_id"],
                    title=hit["canonical_name"],
                    entity_id=entity_id,
                    entity_name=hit["canonical_name"],
                    entity_kind=hit["kind"],
                    field_key=f"media_count.{row['kind']}",
                    value=str(row["n"]),
                    source_path="/",
                )
            )
    result.available_fields = sorted(set(result.available_fields))
    result.available_groups = sorted(set(result.available_groups))
    result.available_levels = sorted(set(result.available_levels))
    if not result.candidates:
        result.status = "not_found"
        result.message = "该实体没有可列出的目录事实"
    return result
