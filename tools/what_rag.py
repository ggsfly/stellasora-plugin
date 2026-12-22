# -*- coding: utf-8 -*-
"""stellasora_what 词面 + 混合 RAG 检索引擎与确定性护栏（Stage 2/3）。

设计纪律：
- 硬护栏优先于检索：纯感叹（TQ8）、未来卡池（TQ10）、口头查榜（R15）、心钥隔离（R7）
  在 FTS/向量检索之前先判，绝不把高相似历史/当前数据交给模型猜。
- 确定性事实优先于语义召回：卡池配套专武（712509）、跨表 CV（727328）、第 N 天赋槽位、
  等级数值面板、立绘分组统计、国服并行卡池与未过期 CDK 均直查结构化表。
- 错别字/音近只澄清不盲猜：利用 rapidfuzz + pypinyin 召回候选并明确请用户确认。
- 全通道禁止泄码：剥离任何队伍码/编成码（36 位旧格式与 104 位新格式），不回显含任意输入调试串的底层消息。
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple
from urllib.parse import unquote, urlsplit
import json
import math
import re
import sqlite3
import threading
import unicodedata

import what_cards
import what_db
import what_query
import what_sigil_contract

_CN_TZ = timezone(timedelta(hours=8))
_URL_TEMPLATE = "https://www.gamekee.com/stellasora/{content_id}.html"
_COMICS_PAGE_URL = "https://www.gamekee.com/stellasora/second/211512"
_DEFAULT_COMICS_TRIGGERS = (
    "官方漫画", "星塔旅人官方漫画", "星塔旅人漫画", "星塔漫画", "看漫画", "漫画板块",
    "四格漫画", "官方四格", "加载漫画", "星塔巡游", "诺瓦涂鸦", "小禾小剧场",
    "琥珀小剧场", "魔王酱小剧场", "魔王小剧场", "夏日魔王小剧场", "小剧场", "游戏鉴赏",
)
_URL_STRIP_RE = re.compile(r"https?://[^\s｜|]+")
# 旧 36 位 / 新 104 位 Base64 编成码
_TEAM_CODE_RE = re.compile(r"[A-Za-z0-9+/]{104}={0,2}|[A-Za-z0-9+/]{36}={0,2}")
_NUM_TOKEN_RE = re.compile(r"\d+(?:,\d+)*(?:\.\d+)?(?:\s*[%％])?")
_GAMEKEE_URL_CID_RE = re.compile(r"gamekee\.com/stellasora/(\d+)\.html", re.I)

_CONTENT_LIMIT = 2000
_CHUNK_EXCERPT_LIMIT = 380

_EXCLAMATION_HINTS = (
    "太难打", "好难打", "好难", "真难", "受不了", "破防", "太离谱", "真离谱",
    "坐牢", "太坑", "好烦", "好累",
)
_EXCLAMATION_TAILS = ("了吧", "了吧~", "啊~", "呀~", "呜~", "了~")
_REQUEST_WORDS = (
    "查", "问", "看", "发", "找", "给", "求", "告诉", "说说", "介绍", "解释",
    "怎么", "如何", "多少", "几", "谁", "哪", "什么", "啥", "吗", "呢", "么",
    "有没有", "还有", "是不是", "能否", "可以", "推荐", "效果", "特效", "天赋",
    "命", "星魂", "专武", "生日", "声优", "cv", "立绘", "漫画", "表情包", "卡池",
    "兑换码", "礼包码", "cdk", "视频", "攻略", "材料", "心钥", "心链", "在哪",
    "哪里", "配队", "技能", "潜能", "绝招", "大招", "战技", "属性", "面板",
    "伤害", "暴击", "攻击", "生命", "防御", "弱点", "所属", "武器", "薪资",
    "地址", "经验", "干嘛", "啥用", "用途", "风味", "默契", "约会", "邀约",
)

_FUTURE_POOL_HINTS = (
    "下个", "下期", "下一期", "下次", "下一次", "下轮", "下一轮", "未来", "预告",
    "之后复刻", "以后复刻", "接下来", "再复刻", "什么时候up", "什么时候出",
    "什么时候复刻", "啥时候复刻", "啥时候能复刻", "几时复刻", "几时能复刻",
    "还会复刻", "复刻排期", "下一个", "下一位", "下个版本", "下版本",
)
_FUTURE_POOL_RE = re.compile(
    r"(?:什么|啥|几)时[候]?.*?(?:复刻|up|出|开)|"
    r"(?:以后|之后|下次|下期|下轮|下个|下一|未来|还会|再).*?(?:复刻|up|池)|"
    r"(?:预告|排期)"
)
_CURRENT_POOL_STRICT_RE = re.compile(r"(?:这期|当期|本期|正在\s*up|当前卡池|目前卡池|现在卡池|目前是什么池|现在是什么池|当前是什么池|现在是啥池|目前是啥池)")
_CURRENT_POOL_HINTS = ("现在", "当前", "目前", "这期", "当期", "本期", "正在up", "正在")
_PAST_POOL_HINTS = ("上期", "上一期", "上次", "以前", "之前", "历史", "过往", "开过")
_POOL_KEYWORDS = ("卡池", "up池", "池子", "什么池", "复刻")
_PAIR_KEYWORDS = ("专武", "配套秘纹", "专属秘纹")

_CN_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
# A8：彻底移除「潜能/潜」，避免把「第一个潜能」误算成「第1天赋」。
_TALENT_ORD_RE = re.compile(
    r"(?:第\s*([0-9一二三四五六七八九十]+)\s*(?:个|条)?\s*(?:天赋|命|星魂)|"
    r"([0-9一二三四五六七八九十]+)\s*(?:命|星魂|天赋))"
)
# 并列写法（「第2和第6天赋」「1、3命」「第1、第2和第3星魂」）：不跨实体/潜能词，保护同主体多序号不分裂。
_TALENT_COORD_RE = re.compile(
    r"(?:(?:第\s*[0-9一二三四五六七八九十]+\s*(?:个|条)?|[0-9一二三四五六七八九十]+)"
    r"\s*(?:[、,，]|和|与|及|以及)\s*)+"
    r"(?:第\s*)?[0-9一二三四五六七八九十]+\s*(?:个|条)?\s*(?:天赋|命|星魂)"
)
_CN_OR_INT_TOKEN_RE = re.compile(r"[0-9一二三四五六七八九十]+")
# 区间写法（「1命到5命」「1-5命」「1～5命」）：单点正则只能抓到两端，
# 不展开的话用户明确要的范围会被首点覆盖，只返回第一条。
_TALENT_ORD_RANGE_RE = re.compile(
    r"([0-9一二三四五六七八九十]+)\s*(?:命|星魂|天赋)?\s*[到至\-~～—－]\s*(?:第\s*)?"
    r"([0-9一二三四五六七八九十]+)\s*(?:命|星魂|天赋)"
)
_POTENTIAL_ORD_RE = re.compile(
    r"(?:第\s*([0-9一二三四五六七八九十]+)\s*(?:个|条|项)?\s*"
    r"(?:(?:核心|稀有|高稀有度|普通|主控|援护|通用)\s*)*潜能|"
    r"(?:核心|稀有|高稀有度|普通|主控|援护|通用)潜能\s*第\s*([0-9一二三四五六七八九十]+)\s*(?:个|条|项)?)"
)
_LEVEL_RE = re.compile(r"(?:(?<![A-Za-z])lv\.?\s*(\d{1,3})|(\d{1,3})\s*(?:级|档))", re.I)


def _extract_level_ints(text: str) -> List[int]:
    return [int(m.group(1) or m.group(2)) for m in _LEVEL_RE.finditer(text)]

_STRIP_FOR_PROBE_RE = re.compile(
    r"(?:攻击力|攻击|生命值|生命|防御力|防御|暴击伤害|暴击率|暴伤|暴击|韧性|"
    r"生日|诞生日|所属|阵营|武器|薪资|俸禄|工资|地址|经验|弱点|年龄|几岁|"
    r"主位效果|辅位效果|主位|辅位|协奏|潜能|能力|普攻|主控技|援护技|绝招|大招|战技|"
    r"特效|效果|天赋|命座|星魂|专武|声优|配音|cv|"
    r"立绘|差分|皮肤|图鉴|攻略|材料|心钥|心链|是什么|是多少|有多少|是谁|在哪|哪里|"
    r"什么时候|怎么|如何|吗|呢|呀|吧|的|了|\d+\s*级|[0-9]+命|[一二三四五]命|[?？!！~～\s])+"
)


_FIELD_DISPLAY_LABELS: Dict[str, str] = {
    "birthday": "生日",
    "affiliation": "所属",
    "weapon": "武器",
    "salary": "薪资",
    "address": "地址",
    "experience": "经验",
    "age": "年龄",
    "profile.skill_note": "技能",
    "sigil.main_effect": "主位效果",
    "sigil.sub_effect": "辅位效果",
    "sigil.secondary_effect": "协奏",
    "skill.talent": "天赋",
    "monster.weakness": "弱点",
    "traveler.potential": "潜能",
    "traveler.ability": "能力",
    "traveler.ability.normal": "普攻",
    "traveler.ability.main": "主控技",
    "traveler.ability.support": "援护技",
    "traveler.ability.ultimate": "绝招",
    "stat.hp": "生命",
    "stat.attack": "攻击",
    "stat.defense": "防御",
    "stat.crit_rate": "暴击率",
    "stat.crit_dmg": "暴击伤害",
    "stat.toughness": "韧性",
    "stat.normal_damage": "普攻伤害",
    "stat.skill_damage": "技能伤害",
    "stat.ult_damage": "绝招伤害",
    "stat.element_damage.water": "水系伤害",
    "stat.element_damage.fire": "火系伤害",
    "stat.element_damage.earth": "地系伤害",
    "stat.element_damage.wind": "风系伤害",
    "stat.element_damage.light": "光系伤害",
    "stat.element_damage.dark": "暗系伤害",
    "item.desc": "道具说明",
    "item.literary": "风味文案",
    "item.rarity": "稀有度",
    "gift.prefer": "偏好礼物",
    "gift.hate": "讨厌礼物",
}

_KIND_CN: Dict[str, str] = {
    "traveler": "旅人",
    "sigil": "秘纹",
    "npc": "NPC",
    "monster": "魔物",
    "item": "道具",
    "collection": "合集",
    "article": "条目",
}


def _format_verified_time(stamp: Optional[str]) -> str:
    """ISO 时间戳统一转为东八区 `YYYY-MM-DD HH:MM`（非 ISO 文本原样保留）。"""
    raw = str(stamp or "").strip()
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return raw
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_CN_TZ)
    return dt.astimezone(_CN_TZ).strftime("%Y-%m-%d %H:%M")


def _article_source(
    conn: sqlite3.Connection, content_id: int
) -> Tuple[Optional[str], Optional[str]]:
    """(站点来源, 实际 URL)：v3 读 `article.source`；v2 旧代没有该列，只有 GameKee。"""
    if what_query.schema_version(conn) >= 3:
        row = conn.execute(
            "SELECT source, source_url FROM article WHERE content_id=?", (content_id,)
        ).fetchone()
        return (row["source"], row["source_url"]) if row is not None else (None, None)
    row = conn.execute(
        "SELECT source_url FROM article WHERE content_id=?", (content_id,)
    ).fetchone()
    return (what_db.SOURCE_GAMEKEE, row["source_url"]) if row is not None else (None, None)


def _source_url_of(
    conn: sqlite3.Connection, content_id: Optional[int], source: str = ""
) -> str:
    """按来源取实际 URL。

    wiki 页的内部 ID 与 GameKee 整数不在同一编号空间，按 ID 套 GameKee 模板会拼出
    `gamekee.com/stellasora/39000005001.html` 这种假链接，因此一律先读 `article.source_url`。
    没有 `article` 表的库（只有事实表的测试替身）沿用 GameKee 模板，且 wiki 号段一律不拼。
    """
    if content_id is None:
        return ""
    cid = int(content_id)
    if _has_article_table(conn):
        site, url = _article_source(conn, cid)
        if site is not None:
            if url:
                return str(url)
            if site != what_db.SOURCE_GAMEKEE:
                return ""
        elif what_db.is_wiki_content_id(cid):
            return ""
    if source and source != what_db.SOURCE_GAMEKEE:
        return ""
    if what_db.is_wiki_content_id(cid):
        return ""
    return _URL_TEMPLATE.format(content_id=cid)


def _has_article_table(conn: sqlite3.Connection) -> bool:
    """本代是否有 `article` 表（只有事实表的测试替身没有）。"""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='article'"
    ).fetchone()
    return row is not None


def _url_for_cid(conn: sqlite3.Connection, content_id: Optional[int]) -> str:
    """内容 ID → 该条文章的实际来源 URL（wiki 页不套 GameKee 模板）。"""
    return _source_url_of(conn, content_id)


def _detect_sigil_pair_intent(query: str, asks_effect: bool) -> bool:
    """判断问句是否在查询旅人的卡池配套秘纹（玩家常称专武或直接问「某角色的秘纹特效」）。"""
    if any(w in query for w in _PAIR_KEYWORDS):
        return True
    return "秘纹" in query and (
        asks_effect or any(w in query for w in ("叫什么", "是什么", "是啥", "叫啥", "哪张", "哪个"))
    )


_GIFT_HINT_WORDS = ("礼物", "喜好", "喜欢", "不喜欢", "讨厌", "适合送", "送谁", "默契", "赠礼")


def _asks_gift(query: str) -> bool:
    """礼物问句：只答具体道具名（计划 §4），不走泛化召回。"""
    return any(word in query for word in _GIFT_HINT_WORDS)


def _build_gift_answer(
    conn: sqlite3.Connection,
    query: str,
    *,
    entities: Sequence[Dict[str, Any]],
    force_preference_with_bond: bool = False,
) -> Optional[what_query.GiftAnswer]:
    """基于 C6 `resolve_gift_request` + `answer_gift_question` 统一执行礼物查询（保留全部旅人与道具候选）。"""
    typed_candidates = [
        e for e in entities if e.get("kind") in ("traveler", "item") and e.get("entity_id") is not None
    ]
    if typed_candidates:
        req = what_query.resolve_gift_request(conn, query, typed_candidates)
        if (
            force_preference_with_bond
            and req.traveler_entity_ids
            and req.item_entity_ids
            and "bond" in req.intents
            and "preference" not in req.intents
        ):
            req = what_query.GiftRequest(
                traveler_entity_ids=req.traveler_entity_ids,
                item_entity_ids=req.item_entity_ids,
                intents=(*req.intents, "preference"),
                polarity=req.polarity or "prefer",
            )
        if req.intents:
            answer = what_query.answer_gift_question(conn, query, request=req)
            if answer is not None:
                return answer
    return what_query.answer_gift_question(conn, query)


def _query_gift_question(
    conn: sqlite3.Connection,
    query: str,
    *,
    entities: Sequence[Dict[str, Any]],
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
    extra_facts: Sequence[str] = (),
    extra_notes: Sequence[str] = (),
    extra_urls: Sequence[str] = (),
    extra_cids: Sequence[int] = (),
    force_preference_with_bond: bool = False,
) -> Optional[QueryReport]:
    """自然语言链的礼物问答：裁定与串接全部来自 `what_query.resolve_gift_request` + `answer_gift_question`。"""
    answer = _build_gift_answer(
        conn,
        query,
        entities=entities,
        force_preference_with_bond=force_preference_with_bond,
    )
    if answer is None:
        return None
    facts_lines: List[str] = []
    if len(answer.parts) > 1:
        for part in answer.parts:
            if part.text:
                facts_lines.append(f"- {part.text}")
    else:
        facts_lines.append(f"- {answer.text}")
    facts_lines.extend(extra_facts)
    urls = [url for url in (*answer.source_urls, *extra_urls) if url]
    matched_cids = sorted(
        {*(c.content_id for c in answer.candidates), *(int(c) for c in extra_cids)}
    )
    evidence_facts = list(facts_lines) + [
        f"  · 「{c.value}」{c.source_path}（{c.source_url or ''}）" for c in answer.candidates
    ]
    return _build_report(
        status="ok" if (answer.status == "ok" or extra_facts) else answer.status,
        subject=answer.travel or answer.item or "礼物",
        facts_lines=facts_lines,
        urls=urls,
        excerpts=[],
        notes=list(extra_notes),
        last_verified=last_verified,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
        matched_cids=matched_cids,
        evidence_facts=evidence_facts,
    )


def _extract_structured_intents(
    query: str, fields: Sequence[str], levels: Sequence[int]
) -> Dict[str, Any]:
    """统一抽取预检与查询共用的结构化意图标记（天赋/命座、CV、立绘、特效、专武）。"""
    low = query.lower()
    talent_ords = _detect_talent_ordinals(query)
    asks_talent = talent_ords is not None or any(w in query for w in ("天赋", "命座", "星魂"))
    asks_cv = any(w in low for w in ("声优", "配音", "cv", "中配", "日配"))
    asks_cv_table = asks_cv and any(
        w in low for w in ("配音表", "声优表", "cv表", "配音人员表", "全部cv", "所有声优", "有哪些声优")
    )
    asks_art = any(w in query for w in ("立绘", "皮肤", "差分", "外观", "图鉴"))
    asks_effect = any(w in query for w in ("特效", "效果"))
    asks_sigil_pair = _detect_sigil_pair_intent(query, asks_effect)
    asks_gift = _asks_gift(query)
    wants_structured = bool(
        fields or levels or asks_talent or asks_cv or asks_sigil_pair or asks_art
        or asks_effect or asks_gift
    )
    return {
        "talent_ords": talent_ords,
        "asks_talent": asks_talent,
        "asks_cv": asks_cv,
        "asks_cv_table": asks_cv_table,
        "asks_art": asks_art,
        "asks_effect": asks_effect,
        "asks_sigil_pair": asks_sigil_pair,
        "asks_gift": asks_gift,
        "wants_structured": wants_structured,
    }


@dataclass(frozen=True, slots=True)
class EntitySpan:
    """C5 有序实体跨度：记录原串偏移、实体 ID/CID/类型与是否显式提及。"""

    start: int
    end: int
    entity_id: int
    content_id: Optional[int]
    kind: str
    explicit: bool = True
    canonical_name: str = ""
    entry_id: Optional[int] = None
    origin: str = "alias"
    scope: str = "global"
    matched_text: str = ""

    def as_entity_dict(self) -> Dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "kind": self.kind,
            "canonical_name": self.canonical_name,
            "content_id": self.content_id,
            "entry_id": self.entry_id,
            "origin": self.origin,
            "scope": self.scope,
            "start": self.start,
            "end": self.end,
            "explicit": self.explicit,
        }


@dataclass(frozen=True, slots=True)
class QueryClause:
    """子句级主体—意图/序号/字段绑定结果，用于隔离多子问与异构组合查询。"""

    start: int
    end: int
    text: str
    entity_spans: Tuple[EntitySpan, ...] = ()
    fields_by_kind: Dict[str, Tuple[str, ...]] = field(default_factory=dict)
    fields: Tuple[str, ...] = ()
    levels: Tuple[int, ...] = ()
    levels_by_axis: Dict[str, Tuple[int, ...]] = field(default_factory=dict)
    max_axes: Tuple[str, ...] = ()
    talent_ordinals: Optional[Tuple[int, ...]] = None
    potential_ordinal: Optional[int] = None
    potential_kinds: Tuple[str, ...] = ()
    potential_slots: Tuple[str, ...] = ()
    asks_potential_class: bool = False
    notes: what_query.NoteInput = field(default_factory=what_query.NoteInput)
    stripped_text: str = ""
    asks_panel: bool = False
    asks_talent: bool = False
    asks_potential: bool = False
    asks_cv: bool = False
    asks_cv_table: bool = False
    asks_art: bool = False
    asks_effect: bool = False
    asks_sigil_pair: bool = False
    asks_gift: bool = False
    asks_heart_key: bool = False
    asks_heart_link: bool = False
    asks_heart_library: bool = False
    asks_dating_ambiguous: bool = False
    asks_voice: bool = False
    wants_structured: bool = False
    topic_id: Optional[str] = None
    pool_tense: Optional[str] = None


@dataclass(slots=True)
class PreparedQuery:
    """C5 统一预处理上下文：`needs_semantic_search` 与 `query_text` 共用同一分类与查档参数。"""

    raw_text: str
    normalized_text: str
    entity_spans: Tuple[EntitySpan, ...] = ()
    entities: Tuple[Dict[str, Any], ...] = ()
    fuzzy_cands: Tuple[Dict[str, Any], ...] = ()
    primary_intent: str = "rag"
    subintents: Tuple[str, ...] = ()
    fields_by_kind: Dict[str, Tuple[str, ...]] = field(default_factory=dict)
    fields: Tuple[str, ...] = ()
    levels: Tuple[int, ...] = ()
    levels_by_axis: Dict[str, Tuple[int, ...]] = field(default_factory=dict)
    max_axes: Tuple[str, ...] = ()
    talent_ordinals: Optional[Tuple[int, ...]] = None
    potential_ordinal: Optional[int] = None
    potential_kinds: Tuple[str, ...] = ()
    potential_slots: Tuple[str, ...] = ()
    asks_potential_class: bool = False
    notes: what_query.NoteInput = field(default_factory=what_query.NoteInput)
    stripped_text: str = ""
    protected_spans: Tuple[Tuple[int, int], ...] = ()
    glossary_matches: Tuple[what_cards.GlossaryMatch, ...] = ()
    glossary_entity_notes: Tuple[str, ...] = ()
    asks_panel: bool = False
    asks_talent: bool = False
    asks_potential: bool = False
    asks_cv: bool = False
    asks_cv_table: bool = False
    asks_art: bool = False
    asks_effect: bool = False
    asks_sigil_pair: bool = False
    asks_gift: bool = False
    asks_heart_key: bool = False
    asks_heart_link: bool = False
    asks_heart_library: bool = False
    asks_dating_ambiguous: bool = False
    asks_voice: bool = False
    wants_structured: bool = False
    guardrail_kind: Optional[str] = None
    explicit_article_cid: Optional[int] = None
    topic_id: Optional[str] = None
    pool_tense: Optional[str] = None
    range_conflict: bool = False
    clauses: Tuple[QueryClause, ...] = ()


@dataclass
class QueryReport:
    status: str                 # ok / not_found / clarify / not_available / no_request
    content: str
    search_mode: str = "lexical_only"
    degraded_reason: Optional[str] = None
    matched_cids: List[int] = field(default_factory=list)
    urls: List[str] = field(default_factory=list)
    evidence_text: str = ""     # sanitized selected evidence, without display caps


def norm_key(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or ""))).casefold()


_TEAM_CODE_EXACT_RE = re.compile(
    r"(?<![A-Za-z0-9+/=])(?:[A-Za-z0-9+/]{104}|[A-Za-z0-9+/]{36})={0,2}(?![A-Za-z0-9+/=])"
)


def url_contains_team_code(url: str) -> bool:
    """检查 URL query 参数（保留原始 `+` 不被 parse_qs 变空格，并做 unquote）与 path 段是否携带 36/104 位 Base64 编成码。"""
    try:
        sp = urlsplit(url)
    except ValueError:
        return False
    if sp.query:
        for pair in sp.query.split("&"):
            val = pair.split("=", 1)[1] if "=" in pair else pair
            dv = unquote(val).strip()
            if _TEAM_CODE_EXACT_RE.fullmatch(dv):
                return True
    for seg in (sp.path or "").split("/"):
        dseg = unquote(seg).strip()
        if _TEAM_CODE_EXACT_RE.fullmatch(dseg):
            return True
    # 正文扫描会先移除整个 URL，直发前也必须检查保留的外部链接锚点。
    fragment = unquote(sp.fragment)
    return bool(_TEAM_CODE_EXACT_RE.search(fragment)) or any(
        _TEAM_CODE_EXACT_RE.fullmatch(part.partition("=")[2].strip())
        for part in fragment.split("&")
    )


def contains_team_code(text: Any) -> bool:
    """检查正文文本（剥离 URL 后）与各 URL query/段（含 %2B/%2F 解码）是否含 36/104 位编成码。"""
    raw = str(text or "")
    if not raw:
        return False
    for um in _URL_STRIP_RE.finditer(raw):
        if url_contains_team_code(um.group(0)):
            return True
    no_urls = _URL_STRIP_RE.sub(" ", raw)
    return bool(_TEAM_CODE_RE.search(no_urls))


def sanitize_content_text(text: Any) -> str:
    """整段逐行清洗：任一 URL 参数/段带编成码、剥 URL 后正文含 36/104 位码、或行内含「队伍码：」即丢弃整行。"""
    out: List[str] = []
    for line in str(text or "").splitlines():
        has_url_code = any(url_contains_team_code(m.group(0)) for m in _URL_STRIP_RE.finditer(line))
        no_urls = _URL_STRIP_RE.sub(" ", line)
        if has_url_code or _TEAM_CODE_RE.search(no_urls) or re.search(r"队伍码\s*[:：]", line):
            continue
        out.append(line)
    return "\n".join(out).strip()


# 兼容既有测试与内部调用（公开名是唯一实现）
_url_contains_team_code = url_contains_team_code
_contains_team_code = contains_team_code


def _sanitize_url(url: Any) -> str:
    raw = str(url or "").strip()
    if not raw or url_contains_team_code(raw):
        return ""
    return raw


def _sanitize_line(text: Any) -> str:
    raw = str(text or "")
    if contains_team_code(raw) or re.search(r"队伍码\s*[:：]", raw):
        return ""
    return raw.strip()


def clip_safe(text: str, limit: int = _CHUNK_EXCERPT_LIMIT) -> str:
    flat = " ".join(str(text).split())
    if len(flat) <= limit:
        return flat
    cut_pos = limit
    for match in _NUM_TOKEN_RE.finditer(flat):
        if match.start() < cut_pos < match.end():
            cut_pos = match.start()
            break
    cut = flat[:cut_pos].rstrip(" ，,、;；:：")
    if not cut:
        return "…"
    return cut + "…"


def is_non_request_exclamation(query: str) -> bool:
    if "?" in query or "？" in query:
        return False
    low = query.strip().lower()
    if any(w in low for w in _REQUEST_WORDS):
        return False
    if any(h in low for h in _EXCLAMATION_HINTS):
        return True
    if low.endswith(_EXCLAMATION_TAILS):
        return True
    return ("!" in low or "！" in low) and any(t in low for t in _EXCLAMATION_TAILS)


def _format_report(
    *,
    status: str,
    subject: str,
    facts_lines: Sequence[str],
    urls: Sequence[str],
    excerpts: Sequence[str],
    notes: Sequence[str],
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str] = None,
    stale_note: str = "",
    full_evidence: bool = False,
) -> str:
    mode_tag = search_mode if not degraded_reason else f"{search_mode}({degraded_reason})"
    ver_text = _format_verified_time(last_verified) or "未知"
    header = f"状态：{status}｜检索模式：{mode_tag}｜资料截至：{ver_text}"
    if stale_note:
        header += f"｜提示：{stale_note}"

    uniq_urls = [u for u in dict.fromkeys(_sanitize_url(u) for u in urls) if u]
    only_url = uniq_urls[0] if len(uniq_urls) == 1 else ""
    inline_url_suffix = f"（{only_url}）" if only_url else ""

    lines: List[str] = [header]
    if subject:
        lines.append(f"对象：{subject}")
    for line in facts_lines:
        clean = _sanitize_line(line)
        if clean:
            if inline_url_suffix and clean.endswith(inline_url_suffix):
                clean = clean[: -len(inline_url_suffix)].rstrip()
            lines.append(clean)
    if uniq_urls:
        lines.append("出处链接：" + " ｜ ".join(uniq_urls if full_evidence else uniq_urls[:6]))
    for ex in excerpts:
        clean = sanitize_content_text(ex) if full_evidence else _sanitize_line(ex)
        if clean:
            lines.append(clean)
    for note in notes:
        clean = _sanitize_line(note)
        if clean:
            lines.append(f"注意：{clean}")

    if full_evidence:
        # Also screen the header and subject, which legacy presentation leaves untouched.
        return sanitize_content_text("\n".join(lines))

    # 整行裁剪：始终保住状态头、前几行事实与完整出处链接
    kept: List[str] = []
    used = 0
    for ln in lines:
        cost = len(ln) + (1 if kept else 0)
        if used + cost > _CONTENT_LIMIT:
            continue
        kept.append(ln)
        used += cost
    return "\n".join(kept)


def _build_report(
    *,
    status: str,
    subject: str,
    facts_lines: Sequence[str],
    urls: List[str],
    excerpts: Sequence[str],
    notes: Sequence[str],
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str] = None,
    stale_note: str = "",
    matched_cids: Optional[List[int]] = None,
    evidence_facts: Optional[Sequence[str]] = None,
    evidence_urls: Optional[Sequence[str]] = None,
    evidence_excerpts: Optional[Sequence[str]] = None,
) -> QueryReport:
    clean_urls = [u for u in dict.fromkeys(_sanitize_url(u) for u in urls) if u]
    shared = dict(
        status=status, subject=subject, notes=notes, last_verified=last_verified,
        search_mode=search_mode, degraded_reason=degraded_reason, stale_note=stale_note,
    )
    return QueryReport(
        status=status,
        content=_format_report(facts_lines=facts_lines, urls=clean_urls, excerpts=excerpts, **shared),
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        matched_cids=matched_cids if matched_cids is not None else [],
        urls=clean_urls,
        evidence_text=_format_report(
            facts_lines=facts_lines if evidence_facts is None else evidence_facts,
            urls=clean_urls if evidence_urls is None else evidence_urls,
            excerpts=excerpts if evidence_excerpts is None else evidence_excerpts,
            full_evidence=True,
            **shared,
        ),
    )


def _parse_cn_or_int(raw: str) -> Optional[int]:
    if not raw:
        return None
    s = unicodedata.normalize("NFKC", raw).strip()
    if s.isdigit():
        val = int(s)
        return val if val > 0 else None
    if s in _CN_DIGITS:
        return _CN_DIGITS[s]
    return None


def _extract_fields_and_levels(
    query: str,
    *,
    entity_kind: Optional[str] = None,
    protected_spans: Sequence[Tuple[int, int]] = (),
    glossary: Sequence[Mapping[str, Any]] = (),
) -> Tuple[List[str], List[int]]:
    """统一字段词表 → 规范字段；等级只取显式写出的效果/面板档位（不猜语义）。

    「技巧之音30级」这类**音符**等级是协奏的激活条件，不是协奏效果档；先由
    `what_query.strip_note_levels` 剥掉，否则两个音符等级会被当成两个效果档去澄清。
    """
    fields = what_query.normalize_query_fields(
        query,
        entity_kind=entity_kind,
        protected_spans=protected_spans,
        glossary=glossary,
    )
    levels = _extract_level_ints(what_query.strip_note_levels(query))
    return fields, levels


def _is_range_comparison(query: str, fields: Sequence[str] = ()) -> bool:
    """多等级问句是否可以正当回答（计划 §3）。

    - `从1级到90级` / `1–90级`：同一对象的跨级比较，两端都要取；
    - 不同等级轴各自带数字（`90级攻击和10级普攻`）：各挂各的字段。
    只有「同一轴上的两个数字又没有区间连接」才是跨对象混问，需要澄清。
    """
    stripped = what_query.strip_note_levels(query)
    levels = _extract_level_ints(stripped)
    if len(levels) < 2:
        return True
    plan = what_query.plan_levels(fields, levels, stripped)
    if plan.compare:
        return True
    axes = [axis for axis, values in plan.by_axis.items() if values]
    return all(len(plan.by_axis[axis]) == 1 for axis in axes) and len(axes) == len(levels)


def _detect_server(query: str, default_server: str = "132") -> Tuple[str, str]:
    low = query.lower()
    if any(k in low for k in ("国际服", "外服", "台服", "日服", "亚服")):
        return "133", "国际服"
    return default_server, ("国服" if default_server == "132" else "国际服")


# ---------------------------------------------------------------- 按代只读运行时缓存
#
# 同一代库内反复查询只需构建一次的重对象：隔离 jieba.Tokenizer、实体别名索引与
# rapidfuzz/pypinyin 候选池。缓存键由「库文件真实路径 + (mtime_ns, size) + data_version」
# 构成：库被替换或被他连接写入即天然失效。`:memory:`（无文件）与本次连接已写过
# （total_changes != 0）的库一律跳过共享缓存，绝不返回脏数据。

_RUNTIME_CACHE_MAX = 3
_RUNTIME_CACHE_LOCK = threading.Lock()

# 实体探针扫描窗口：正常长度的问句完整扫描；超长文本截断探针，保证最坏情况线性有界
_ENTITY_PROBE_MAX_CHARS = 4000
# 模糊纠错只在长度接近的候选别名上比较，这是原有的粗筛窗口
_FUZZY_LEN_DELTA = 3
# 默认角色规则只比对 2..6 字的短别名（魔王/魔王酱/男魔王…）
_ROLE_ALIAS_MAX_LEN = 6

_FORMAL_ENTITY_KINDS = ("traveler", "sigil", "npc", "collection", "monster", "item")
_FUZZY_ENTITY_KINDS = ("traveler", "sigil", "npc", "collection", "item")


@dataclass(frozen=True)
class _RuntimeGeneration:
    """一代只读库内可复用的不可变索引集合（值一律为 tuple，绝不原地修改）。"""

    tokenizer: Any
    by_alias_global: Dict[str, Tuple[Dict[str, Any], ...]]
    by_alias_role_default: Dict[str, Tuple[Dict[str, Any], ...]]
    global_lengths: Tuple[int, ...]
    role_lengths: Tuple[int, ...]
    fuzzy_pool: Tuple[Tuple[str, str, Tuple[Dict[str, Any], ...]], ...]


_RUNTIME_CACHE: "OrderedDict[Tuple[str, int, int, int], _RuntimeGeneration]" = OrderedDict()


def _runtime_cache_key(conn: sqlite3.Connection) -> Optional[Tuple[str, int, int, int]]:
    """当前连接的缓存键；`:memory:` 或本连接已有写入时返回 None（不参与共享缓存）。"""
    if conn.total_changes:
        return None
    file_path = ""
    for row in conn.execute("PRAGMA database_list"):
        if str(row[1]) == "main":
            file_path = str(row[2] or "")
            break
    if not file_path:
        return None
    try:
        stat = Path(file_path).stat()
        data_version = int(conn.execute("PRAGMA data_version").fetchone()[0])
    except (OSError, TypeError, ValueError, sqlite3.Error):
        return None
    return (file_path, int(stat.st_mtime_ns), int(stat.st_size), data_version)


def _load_tokenizer(conn: sqlite3.Connection) -> Any:
    vocab = [(r["term"], int(r["freq"])) for r in conn.execute("SELECT term, freq FROM jieba_vocab")]
    return what_cards.create_jieba_tokenizer(vocab)


def _build_runtime_generation(conn: sqlite3.Connection) -> _RuntimeGeneration:
    """读取本代 `alias`/`entity` 与 `jieba_vocab`，一次性构建不可变索引与模糊候选池。"""
    by_alias_global: Dict[str, List[Dict[str, Any]]] = {}
    by_alias_role_default: Dict[str, List[Dict[str, Any]]] = {}
    for r in conn.execute(
        """
        SELECT a.alias_norm, a.origin, a.scope, e.entity_id, e.kind, e.canonical_name, e.content_id, e.entry_id
        FROM alias a
        JOIN entity e ON e.entity_id = a.entity_id
        ORDER BY length(a.alias_norm) DESC, e.entity_id
        """
    ):
        item = {
            "entity_id": int(r["entity_id"]),
            "kind": r["kind"],
            "canonical_name": r["canonical_name"],
            "content_id": int(r["content_id"]) if r["content_id"] is not None else None,
            "entry_id": int(r["entry_id"]) if r["entry_id"] is not None else None,
            "origin": r["origin"],
            "scope": r["scope"],
        }
        bucket = by_alias_global if r["scope"] == "global" else by_alias_role_default
        bucket.setdefault(r["alias_norm"], []).append(item)

    frozen_global = {k: tuple(v) for k, v in by_alias_global.items()}
    frozen_role = {k: tuple(v) for k, v in by_alias_role_default.items()}

    # 模糊纠错候选池：一次算好 (alias_norm, alias_pinyin, 正式实体 op)，查询侧不再重算拼音、
    # 也不再浅拷贝合并两个映射（旧实现 extend 会污染 by_alias_global 的列表）。
    # 遍历顺序固定（sorted）且 merged 按 entity_id 排序：池内容与构建顺序无关，排序可复现。
    from pypinyin import lazy_pinyin

    fuzzy_pool: List[Tuple[str, str, Tuple[Dict[str, Any], ...]]] = []
    for alias_norm in sorted({*frozen_global, *frozen_role}):
        if len(alias_norm) < 2:
            continue
        merged: List[Dict[str, Any]] = []
        seen_eids: Set[int] = set()
        for item in (*frozen_global.get(alias_norm, ()), *frozen_role.get(alias_norm, ())):
            if item["kind"] not in _FUZZY_ENTITY_KINDS or item["entity_id"] in seen_eids:
                continue
            seen_eids.add(item["entity_id"])
            merged.append(item)
        if merged:
            merged.sort(key=lambda it: it["entity_id"])
            fuzzy_pool.append((alias_norm, "".join(lazy_pinyin(alias_norm)), tuple(merged)))

    return _RuntimeGeneration(
        tokenizer=_load_tokenizer(conn),
        by_alias_global=frozen_global,
        by_alias_role_default=frozen_role,
        global_lengths=tuple(sorted({len(k) for k in frozen_global}, reverse=True)),
        role_lengths=tuple(
            sorted({len(k) for k in frozen_role if 2 <= len(k) <= _ROLE_ALIAS_MAX_LEN}, reverse=True)
        ),
        fuzzy_pool=tuple(fuzzy_pool),
    )


def _runtime_generation(conn: sqlite3.Connection) -> _RuntimeGeneration:
    """取本代只读索引（有界 LRU + 线程安全）；不可缓存场景按需现建，仅本次调用有效。"""
    key = _runtime_cache_key(conn)
    if key is None:
        return _build_runtime_generation(conn)
    with _RUNTIME_CACHE_LOCK:
        cached = _RUNTIME_CACHE.get(key)
        if cached is not None:
            _RUNTIME_CACHE.move_to_end(key)
            return cached
    built = _build_runtime_generation(conn)
    with _RUNTIME_CACHE_LOCK:
        _RUNTIME_CACHE[key] = built
        _RUNTIME_CACHE.move_to_end(key)
        while len(_RUNTIME_CACHE) > _RUNTIME_CACHE_MAX:
            _RUNTIME_CACHE.popitem(last=False)
    return built


def clear_runtime_caches() -> None:
    """清空按代运行时缓存（tokenizer / 实体索引 / 模糊池）与连接配置缓存。"""
    with _RUNTIME_CACHE_LOCK:
        _RUNTIME_CACHE.clear()
    what_cards.clear_connections_cache()


# ---------------------------------------------------------------- 主查询入口与统一预处理（C5）


def _disambiguate_sigil_or_monster_entities(
    conn: sqlite3.Connection,
    entities: Sequence[Dict[str, Any]],
    *,
    fields: Sequence[str],
    asks_effect: bool,
    prefer_sigil: bool = False,
) -> List[Dict[str, Any]]:
    """同名「秘纹 vs 怪物」消歧（例如「翠煌之刃特效是啥」：708469 秘纹 vs 711586 怪物）。"""
    out = list(entities)
    wants_sigil = prefer_sigil or asks_effect or any(fk.startswith("sigil.") for fk in fields)
    if len(out) > 1 and wants_sigil:
        sigil_ents = [e for e in out if e["kind"] == "sigil"]
        if sigil_ents:
            return sigil_ents
    if out and wants_sigil and all(e["kind"] != "sigil" for e in out):
        names = [norm_key(e["canonical_name"]) for e in out if e.get("canonical_name")]
        if names:
            ph = ",".join("?" for _ in names)
            sig_hits = conn.execute(
                f"SELECT DISTINCT e.entity_id, e.kind, e.canonical_name, e.content_id, e.entry_id "
                f"FROM alias a JOIN entity e ON e.entity_id = a.entity_id "
                f"WHERE a.alias_norm IN ({ph}) AND e.kind = 'sigil'",
                names,
            ).fetchall()
            if sig_hits:
                return [
                    {
                        "entity_id": int(r["entity_id"]),
                        "kind": r["kind"],
                        "canonical_name": r["canonical_name"],
                        "content_id": int(r["content_id"]) if r["content_id"] is not None else None,
                        "entry_id": int(r["entry_id"]) if r["entry_id"] is not None else None,
                        "origin": "sigil_disambig",
                        "scope": "global",
                    }
                    for r in sig_hits
                ]
    if len(out) > 1 and not wants_sigil and fields and all(fk.startswith("monster.") for fk in fields):
        monster_ents = [e for e in out if e["kind"] == "monster"]
        if monster_ents:
            return monster_ents
    return out


def _sigil_wants_structured(
    conn: sqlite3.Connection,
    query: str,
    entities: Sequence[Dict[str, Any]],
    fields: Sequence[str],
    intents: Mapping[str, Any],
) -> bool:
    """判断对已解析实体是否应走确定性结构化秘纹查档（预检与正式查询共用）。"""
    if intents["wants_structured"]:
        return True
    sigil_ents = [e for e in entities if e["kind"] == "sigil"]
    if not sigil_ents:
        return False
    note_input = what_query.parse_sigil_note_spans(query)
    if note_input.spans or note_input.conflicts:
        return True
    stripped_q = what_query.strip_note_levels(query)
    if any(w in stripped_q for w in ("激活", "能开", "几档", "满叠", "满级", "最高档", "最高级", "顶档")):
        return True
    for ent in sigil_ents:
        matched_names, _ = what_query.match_sigil_effect_names(
            conn,
            int(ent["entity_id"]),
            stripped_q,
            entity_name=str(ent.get("canonical_name") or ""),
        )
        if matched_names:
            return True
    return False


_PANEL_HINT_WORDS = ("面板", "属性面板", "基础属性", "面板数值", "数值")
_ITEM_QUERY_WORDS = ("干嘛", "干什么", "啥用", "用途", "作用", "说明", "风味", "效果", "回多少", "恢复多少", "加多少", "是什么", "是啥", "稀有度")
_POOL_BANNER_SPECIFIC_WORDS = ("什么卡池", "什么池", "啥池", "卡池是谁", "卡池一览", "谁up", "up池是谁")


def _detect_pool_tense(q: str) -> Optional[str]:
    """区分卡池时态（future / past / current）与角色的卡池配套秘纹（返回 None）。"""
    if not any(pk in q for pk in _POOL_KEYWORDS):
        return None
    q_low = q.lower()
    asks_future = any(fk in q_low for fk in _FUTURE_POOL_HINTS) or bool(_FUTURE_POOL_RE.search(q_low))
    asks_past = any(pk2 in q_low for pk2 in _PAST_POOL_HINTS)
    if asks_future or asks_past:
        asks_current = bool(_CURRENT_POOL_STRICT_RE.search(q_low))
    else:
        asks_current = any(ck in q_low for ck in _CURRENT_POOL_HINTS)

    has_pair_kw = any(w in q for w in _PAIR_KEYWORDS)
    if (
        has_pair_kw
        and not asks_future
        and not asks_past
        and not bool(_CURRENT_POOL_STRICT_RE.search(q_low))
        and not any(w in q_low for w in _POOL_BANNER_SPECIFIC_WORDS)
    ):
        return None

    if asks_future and not asks_current:
        return "future"
    if asks_past and not asks_current:
        return "past"
    if asks_future and asks_current:
        return "current_and_future"
    return "current"


def _detect_potential_ordinal(query: str) -> Optional[int]:
    """抽取问句明确请求的潜能图鉴序（如「第一个潜能」-> 1），与天赋序号严格解耦。"""
    m = _POTENTIAL_ORD_RE.search(query)
    if not m:
        return None
    return _parse_cn_or_int(m.group(1) or m.group(2))


def _detect_potential_filters(query: str) -> Tuple[Tuple[str, ...], Tuple[str, ...], bool]:
    """抽取潜能的类别/槽位筛选条件；遇「核心还是稀有」等选择问句时不作过滤。"""
    asks_class = bool(
        re.search(r"(?:核心|稀有|高稀有度|普通).{0,3}(?:还是|或).{0,3}(?:核心|稀有|高稀有度|普通)", query)
    )
    kinds: List[str] = []
    if not asks_class:
        if "核心" in query:
            kinds.append("核心")
        if "高稀有度" in query or "稀有" in query:
            kinds.append("稀有")
        if "普通" in query and "普通攻击" not in query:
            kinds.append("普通")

    asks_slot_choice = bool(
        re.search(r"(?:主控|援护|通用|前台|后台).{0,3}(?:还是|或).{0,3}(?:主控|援护|通用|前台|后台)", query)
    )
    slots: List[str] = []
    if not asks_slot_choice:
        if "主控" in query or "前台" in query:
            slots.append("主控")
        if "援护" in query or "后台" in query:
            slots.append("援护")
        if "通用" in query:
            slots.append("通用")
    return tuple(kinds), tuple(slots), asks_class


def _mask_spans_for_topics(text: str, spans: Sequence[EntitySpan]) -> str:
    """专题触发前掩蔽具名秘纹/魔物/合集/非心钥道具跨度，防止《甜蜜邀约》等被「邀约」截胡。"""
    if not spans:
        return text
    chars = list(text)
    length = len(chars)
    for sp in spans:
        if sp.kind in ("sigil", "monster", "collection") or (
            sp.kind == "item" and "心钥" not in sp.canonical_name
        ):
            s = max(0, sp.start)
            e = min(length, sp.end)
            for idx in range(s, e):
                chars[idx] = "\x00"
    return "".join(chars)


def _match_topic_triggers(masked_text: str, triggers: Sequence[Any]) -> bool:
    low = masked_text.lower()
    normed = norm_key(masked_text)
    for raw in triggers:
        t = str(raw or "").strip()
        if not t:
            continue
        if t.lower() in low or norm_key(t) in normed:
            return True
    return False


def _detect_heart_and_dating_intents(
    raw_text: str,
    masked_text: str,
    conn_cfg: Mapping[str, Any],
) -> Tuple[bool, bool, bool, bool]:
    """精确识别心钥、心链、HeartLibrary 与含糊约会/邀约剧情。"""
    hk_topic = what_cards.find_topic(conn_cfg, "heart_key") or {}
    hl_topic = what_cards.find_topic(conn_cfg, "heart_link") or {}

    hk_triggers = hk_topic.get("triggers") or ["心钥", "心钥文本", "重复抽卡"]
    hl_triggers = hl_topic.get("triggers") or ["心链", "桃信"]
    archive_triggers = hl_topic.get("archive_triggers") or ["HeartLibrary", "心链对话", "心链记录", "对话导出"]

    asks_heart_key = _match_topic_triggers(raw_text, hk_triggers) or (
        "重复" in raw_text and any(w in raw_text for w in ("抽", "旅人", "角色", "给什么", "得什么"))
    )
    asks_heart_library = _match_topic_triggers(masked_text, archive_triggers)
    asks_heart_link = _match_topic_triggers(masked_text, hl_triggers) or asks_heart_library

    # 含糊问「约会剧情 / 邀约剧情 / 属于心链还是限时活动」时先澄清范围，不假装收录某段剧情
    asks_dating_ambiguous = (
        ("约会" in masked_text or "邀约剧情" in masked_text or ("邀约" in masked_text and "剧情" in masked_text))
        or ("邀约" in masked_text and any(w in masked_text for w in ("去哪看", "在哪看", "哪里看", "属于", "限时活动")))
    ) and not ("心链" in masked_text and not any(w in masked_text for w in ("约会", "限时活动", "属于")))
    if "约会" in masked_text and ("心链" in masked_text or "限时活动" in masked_text):
        asks_dating_ambiguous = True

    return asks_heart_key, asks_heart_link, asks_heart_library, asks_dating_ambiguous


def _detect_topic_id(
    raw_text: str,
    conn_cfg: Mapping[str, Any],
    *,
    entities: Sequence[EntitySpan],
    asks_dating_ambiguous: bool,
) -> Optional[str]:
    """在具名实体已解析后判断专题泛问（不抢占具名道具、具名秘纹或已含显式 URL）。"""
    q_low = raw_text.lower()
    if any(w in q_low for w in ("表情包", "哈基米表情包", "圆圆捏捏")):
        return "emoji_pack"

    comics_topic = _official_comics_topic(dict(conn_cfg))
    raw_triggers = comics_topic.get("triggers")
    comics_triggers = [
        nt
        for nt in (
            what_cards.norm_key(str(t))
            for t in (raw_triggers if isinstance(raw_triggers, list) and raw_triggers else _DEFAULT_COMICS_TRIGGERS)
        )
        if nt
    ]
    comics_probe = what_cards.norm_key(raw_text).replace("涂鸦彩虹", "")
    if (
        any(t in comics_probe for t in comics_triggers)
        or ("诺瓦" in comics_probe and "涂鸦" in comics_probe)
        or ("漫画" in comics_probe and not any(k in comics_probe for k in ("密涅瓦", "少女漫画")))
    ):
        return "official_comics"

    has_named_item = any(sp.kind == "item" for sp in entities)
    if not has_named_item and any(
        w in raw_text for w in ("养成材料", "突破材料", "升阶材料", "升级材料", "材料表")
    ):
        return "sigil_materials" if any(w in raw_text for w in ("秘纹", "专武")) else "char_materials"

    if any(w in q_low for w in ("立绘下载", "压缩包", "解包", "资源下载", "立绘资源", "cg下载", "备用网站")):
        return "backup_site"
    if not asks_dating_ambiguous and any(
        w in q_low for w in ("剧情顺序", "剧情档案", "看剧情", "剧情文本")
    ):
        return "story_archive"
    return None


_CLAUSE_SPLIT_RE = re.compile(
    r"[。！？?!；;，,、]+|\s*(?:以及|顺便|还有|并且|另外|同时)\s*|(?<=\S)\s*(?:和|与)\s*(?=\S)"
)
_BOOK_OR_QUOTE_RE = re.compile(r"《[^》]+》|「[^」]+」")
_LEVEL_RANGE_SPAN_RE = re.compile(
    r"\d{1,3}\s*(?:级|档)?\s*(?:到|至|-|~|～|—|－)\s*\d{1,3}\s*(?:级|档)"
)
_PURE_POOL_MODIFIER_RE = re.compile(
    r"^(?:现在|当前|目前|这期|当期|本期|下期|下一期|下个|下次|未来|以后|之后|往期|上期|上一期|上次|历史|过往|"
    r"国服|国际服|外服|台服|日服|亚服|韩服|的)+$"
)
_CLAUSE_CONTINUATION_HEAD_RE = re.compile(
    r"^(?:还是|抑或|或者|是不是|是否|属于|算不算|算|能替代|可以代替|能否|可否|能用)"
)
_NOTE_LIST_SEP_RE = re.compile(r"^[\s、，,和与及的]{0,6}$")
_NOTE_TAIL_RE = re.compile(r"^(?:[\s、，,]*(?:协奏|能开|激活|几档|怎么开))")


def _spans_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and b_start < a_end


def _collect_split_protected_spans(
    raw: str,
    *,
    url_spans: Sequence[Tuple[int, int]],
    note_spans: Sequence[Tuple[int, int]],
    entity_spans: Sequence[EntitySpan],
) -> List[Tuple[int, int]]:
    protected: List[Tuple[int, int]] = [*url_spans]
    for sp in entity_spans:
        if sp.end > sp.start:
            protected.append((sp.start, sp.end))
    for rx in (_BOOK_OR_QUOTE_RE, _TALENT_COORD_RE, _TALENT_ORD_RANGE_RE, _LEVEL_RANGE_SPAN_RE):
        for m in rx.finditer(raw):
            protected.append((m.start(), m.end()))

    sorted_notes = sorted((s, e) for s, e in note_spans if e > s)
    if sorted_notes:
        grp_s, grp_e = sorted_notes[0]
        for ns, ne in sorted_notes[1:]:
            if ns <= grp_e or _NOTE_LIST_SEP_RE.fullmatch(raw[grp_e:ns]):
                grp_e = max(grp_e, ne)
            else:
                protected.append((grp_s, grp_e))
                grp_s, grp_e = ns, ne
        tail_m = _NOTE_TAIL_RE.match(raw[grp_e:])
        if tail_m:
            grp_e += tail_m.end()
        protected.append((grp_s, grp_e))
    return protected


def _split_raw_clauses(
    raw: str,
    *,
    url_spans: Sequence[Tuple[int, int]],
    note_spans: Sequence[Tuple[int, int]],
    entity_spans: Sequence[EntitySpan],
) -> List[Tuple[int, int, str]]:
    if not raw:
        return []
    protected = _collect_split_protected_spans(
        raw, url_spans=url_spans, note_spans=note_spans, entity_spans=entity_spans
    )
    cuts: List[Tuple[int, int]] = []
    for m in _CLAUSE_SPLIT_RE.finditer(raw):
        ms, me = m.start(), m.end()
        if any(_spans_overlap(ms, me, ps, pe) for ps, pe in protected):
            continue
        cuts.append((ms, me))

    out: List[Tuple[int, int, str]] = []
    pos = 0
    for cs, ce in (*cuts, (len(raw), len(raw))):
        seg = raw[pos:cs]
        lstripped = len(seg) - len(seg.lstrip())
        rstripped = len(seg) - len(seg.rstrip())
        ss = pos + lstripped
        ee = cs - rstripped
        if ss < ee:
            out.append((ss, ee, raw[ss:ee]))
        pos = ce
    return out


def _shift_spans_to_clause(
    spans: Sequence[Tuple[int, int]],
    clause_start: int,
    clause_end: int,
) -> List[Tuple[int, int]]:
    out: List[Tuple[int, int]] = []
    for s, e in spans:
        if clause_start <= s and e <= clause_end and s < e:
            out.append((s - clause_start, e - clause_start))
    return out


def _compute_fields_by_kind_for_text(
    text: str,
    *,
    entity_spans: Sequence[EntitySpan],
    protected_spans: Sequence[Tuple[int, int]],
    conn_cfg: Mapping[str, Any],
    asks_sigil_pair: bool,
    asks_gift: bool,
) -> Tuple[Dict[str, Tuple[str, ...]], List[str]]:
    glossary_raw = conn_cfg.get("concept_glossary") or ()
    fields_by_kind: Dict[str, Tuple[str, ...]] = {}
    kinds_present = list(dict.fromkeys(sp.kind for sp in entity_spans))
    for ekind in kinds_present:
        k_fields = what_query.normalize_query_fields(
            text,
            entity_kind=ekind,
            protected_spans=protected_spans,
            glossary=glossary_raw,
        )
        if ekind == "traveler":
            if not asks_sigil_pair and not any(sp.kind == "sigil" for sp in entity_spans):
                for fk in what_query.normalize_query_fields(
                    text,
                    entity_kind=None,
                    protected_spans=protected_spans,
                    glossary=glossary_raw,
                ):
                    if fk.startswith("sigil.") and fk not in k_fields:
                        k_fields.append(fk)
            if asks_sigil_pair:
                k_fields = [fk for fk in k_fields if not fk.startswith("sigil.")]
                if any(w in text for w in _PAIR_KEYWORDS) and not any(
                    w in text for w in ("攻击和", "和专武", "自带", "自身", "角色面板", "旅人面板")
                ):
                    k_fields = [fk for fk in k_fields if not fk.startswith("stat.")]
        elif ekind == "item":
            if asks_gift and not any(
                w in text for w in ("风味", "用途", "说明", "干什么用", "稀有度")
            ):
                k_fields = [fk for fk in k_fields if fk.startswith("item.") and fk != "item.desc"]
            else:
                if any(
                    w in text
                    for w in ("有什么用", "有啥用", "干什么用", "干嘛", "作用", "用途", "回多少", "恢复多少", "加多少")
                ) and "item.desc" not in k_fields:
                    k_fields = ["item.desc", *k_fields]
                if not k_fields and any(w in text for w in _ITEM_QUERY_WORDS):
                    k_fields = ["item.desc", "item.literary"]
        fields_by_kind[ekind] = tuple(k_fields)

    if asks_sigil_pair and "sigil" not in fields_by_kind:
        pair_sig_fields = what_query.normalize_query_fields(
            text,
            entity_kind="sigil",
            protected_spans=protected_spans,
            glossary=glossary_raw,
        )
        fields_by_kind["sigil"] = tuple(pair_sig_fields)

    general_fields = what_query.normalize_query_fields(
        text,
        entity_kind=None,
        protected_spans=protected_spans,
        glossary=glossary_raw,
    )
    merged_fields: List[str] = []
    for k_fields in fields_by_kind.values():
        for fk in k_fields:
            if fk not in merged_fields:
                merged_fields.append(fk)
    if not merged_fields:
        merged_fields = list(general_fields)
    return fields_by_kind, merged_fields


def _analyze_clause(
    conn: sqlite3.Connection,
    raw: str,
    c_start: int,
    c_end: int,
    *,
    all_entity_spans: Sequence[EntitySpan],
    url_spans: Sequence[Tuple[int, int]],
    conn_cfg: Mapping[str, Any],
    inherited_entities: Sequence[EntitySpan] = (),
) -> QueryClause:
    ctext = raw[c_start:c_end].strip()
    clow = ctext.lower()
    note_input = what_query.parse_sigil_note_spans(ctext)
    c_stripped = what_query.strip_note_levels(ctext, note_input=note_input)
    c_url_spans = _shift_spans_to_clause(url_spans, c_start, c_end)
    c_note_spans = [(s, e) for s, e, _n, _lv in note_input.spans]

    c_entities = tuple(
        sp for sp in all_entity_spans if c_start <= sp.start and sp.end <= c_end
    ) or tuple(
        replace(sp, start=c_start, end=c_start, explicit=False, matched_text="")
        for sp in inherited_entities
    )
    shifted_entities = tuple(
        EntitySpan(
            start=max(0, sp.start - c_start),
            end=max(0, sp.end - c_start),
            entity_id=sp.entity_id,
            content_id=sp.content_id,
            kind=sp.kind,
            explicit=sp.explicit,
            canonical_name=sp.canonical_name,
            entry_id=sp.entry_id,
            origin=sp.origin,
            scope=sp.scope,
            matched_text=sp.matched_text,
        )
        for sp in c_entities
    )

    c_pool_tense = _detect_pool_tense(ctext)
    t_ords_list = _detect_talent_ordinals(ctext)
    t_ords = tuple(t_ords_list) if t_ords_list is not None else None
    p_ord = _detect_potential_ordinal(ctext)
    p_kinds, p_slots, asks_p_cls = _detect_potential_filters(ctext)
    asks_talent = t_ords is not None or any(w in ctext for w in ("天赋", "命座", "星魂"))
    asks_potential = p_ord is not None or "潜能" in ctext
    asks_cv = any(w in clow for w in ("声优", "配音", "cv", "中配", "日配"))
    asks_cv_table = asks_cv and any(
        w in clow for w in ("配音表", "声优表", "cv表", "配音人员表", "全部cv", "所有声优", "有哪些声优")
    )
    asks_art = any(w in ctext for w in ("立绘", "皮肤", "差分", "外观", "图鉴"))
    asks_effect = any(w in ctext for w in ("特效", "效果"))
    asks_sigil_pair = _detect_sigil_pair_intent(ctext, asks_effect)
    asks_gift = _asks_gift(ctext)
    asks_panel = any(w in c_stripped for w in _PANEL_HINT_WORDS)
    asks_voice = any(w in ctext for w in ("语音", "台词"))

    c_prot_list: List[Tuple[int, int]] = [*c_url_spans, *c_note_spans]
    for sp in shifted_entities:
        if sp.explicit and sp.origin != "glossary_entity" and sp.end > sp.start:
            c_prot_list.append((sp.start, sp.end))
    c_prot = tuple(dict.fromkeys(c_prot_list))

    fields_by_kind, merged_fields = _compute_fields_by_kind_for_text(
        ctext,
        entity_spans=c_entities,
        protected_spans=c_prot,
        conn_cfg=conn_cfg,
        asks_sigil_pair=asks_sigil_pair,
        asks_gift=asks_gift,
    )
    if "skill.talent" in merged_fields:
        asks_talent = True

    c_levels = _extract_level_ints(c_stripped)
    level_plan = what_query.plan_levels(merged_fields, c_levels, c_stripped)
    levels_by_axis = {ax: tuple(vals) for ax, vals in level_plan.by_axis.items() if vals}
    max_axes = what_query.plan_max_axes(merged_fields, level_plan.by_axis, c_stripped)

    masked_topics = _mask_spans_for_topics(ctext, shifted_entities)
    asks_hk, asks_hl, asks_hlib, asks_date = _detect_heart_and_dating_intents(
        ctext, masked_topics, conn_cfg
    )
    has_sigil = any(sp.explicit and sp.kind == "sigil" for sp in c_entities)
    if has_sigil:
        asks_date = False
    topic_id = _detect_topic_id(
        ctext,
        conn_cfg,
        entities=c_entities,
        asks_dating_ambiguous=asks_date,
    )
    sigil_cmp = has_sigil and (
        asks_hl or any(w in ctext for w in ("是什么", "是啥", "还是秘纹", "是不是秘纹", "算秘纹"))
    )
    intents_map = {
        "talent_ords": t_ords_list,
        "asks_talent": asks_talent,
        "asks_cv": asks_cv,
        "asks_cv_table": asks_cv_table,
        "asks_art": asks_art,
        "asks_effect": asks_effect,
        "asks_sigil_pair": asks_sigil_pair,
        "asks_gift": asks_gift,
        "wants_structured": bool(
            merged_fields
            or c_levels
            or asks_talent
            or asks_potential
            or asks_panel
            or asks_cv
            or asks_sigil_pair
            or asks_art
            or asks_effect
            or asks_gift
            or sigil_cmp
        ),
    }
    wants_structured = _sigil_wants_structured(
        conn,
        ctext,
        [sp.as_entity_dict() for sp in c_entities],
        merged_fields,
        intents_map,
    )

    return QueryClause(
        start=c_start,
        end=c_end,
        text=ctext,
        entity_spans=c_entities,
        fields_by_kind=fields_by_kind,
        fields=tuple(merged_fields),
        levels=tuple(c_levels),
        levels_by_axis=levels_by_axis,
        max_axes=max_axes,
        talent_ordinals=t_ords,
        potential_ordinal=p_ord,
        potential_kinds=p_kinds,
        potential_slots=p_slots,
        asks_potential_class=asks_p_cls,
        notes=note_input,
        stripped_text=c_stripped,
        asks_panel=asks_panel,
        asks_talent=asks_talent,
        asks_potential=asks_potential,
        asks_cv=asks_cv,
        asks_cv_table=asks_cv_table,
        asks_art=asks_art,
        asks_effect=asks_effect,
        asks_sigil_pair=asks_sigil_pair,
        asks_gift=asks_gift,
        asks_heart_key=asks_hk,
        asks_heart_link=asks_hl,
        asks_heart_library=asks_hlib,
        asks_dating_ambiguous=asks_date,
        asks_voice=asks_voice,
        wants_structured=wants_structured,
        topic_id=topic_id,
        pool_tense=c_pool_tense,
    )


def _clause_has_own_intent(cl: QueryClause) -> bool:
    return bool(
        cl.pool_tense is not None
        or cl.asks_heart_key
        or cl.asks_heart_link
        or cl.asks_heart_library
        or cl.asks_dating_ambiguous
        or cl.topic_id is not None
        or cl.wants_structured
        or cl.fields
        or cl.levels
        or cl.asks_talent
        or cl.asks_potential
        or cl.asks_cv
        or cl.asks_art
        or cl.asks_effect
        or cl.asks_sigil_pair
        or cl.asks_gift
        or cl.asks_panel
    )


def _build_query_clauses(
    conn: sqlite3.Connection,
    raw: str,
    *,
    entity_spans: Sequence[EntitySpan],
    url_spans: Sequence[Tuple[int, int]],
    note_spans: Sequence[Tuple[int, int]],
    conn_cfg: Mapping[str, Any],
) -> Tuple[QueryClause, ...]:
    raw_segs = _split_raw_clauses(
        raw,
        url_spans=url_spans,
        note_spans=note_spans,
        entity_spans=entity_spans,
    )
    if not raw_segs:
        return ()
    analyzed: List[QueryClause] = [
        _analyze_clause(
            conn,
            raw,
            s,
            e,
            all_entity_spans=entity_spans,
            url_spans=url_spans,
            conn_cfg=conn_cfg,
        )
        for s, e, _t in raw_segs
    ]
    merged: List[QueryClause] = []
    for cur in analyzed:
        if not merged:
            merged.append(cur)
            continue
        prev = merged[-1]
        cur_has_heart_or_topic = bool(
            cur.asks_heart_key
            or cur.asks_heart_link
            or cur.asks_heart_library
            or cur.asks_dating_ambiguous
            or cur.topic_id is not None
        )
        prev_has_heart = bool(prev.asks_heart_key or prev.asks_heart_link or prev.asks_heart_library)
        # 带自身字段与等级的省略主语分句只继承主体，不把两个字段和等级做笛卡尔积。
        if (
            not cur.entity_spans and cur.levels and cur.fields
            and prev.entity_spans and prev.fields and not cur_has_heart_or_topic
            and cur.pool_tense is None and not cur.asks_gift and not prev.asks_gift
            and not prev.asks_sigil_pair
        ):
            merged.append(_analyze_clause(
                conn, raw, cur.start, cur.end, all_entity_spans=entity_spans,
                url_spans=url_spans, conn_cfg=conn_cfg, inherited_entities=prev.entity_spans,
            ))
            continue
        should_merge = False
        if _CLAUSE_CONTINUATION_HEAD_RE.match(cur.text):
            should_merge = True
        elif cur.text.startswith("这") and not cur.entity_spans and prev_has_heart:
            should_merge = True
        elif (
            not cur.entity_spans
            and cur.pool_tense is None
            and not cur_has_heart_or_topic
        ):
            should_merge = True
        elif (
            prev.entity_spans
            and not _clause_has_own_intent(prev)
            and cur.entity_spans
            and _clause_has_own_intent(cur)
        ):
            should_merge = True
        elif (
            prev.pool_tense is not None
            and cur.pool_tense is not None
            and not prev.entity_spans
            and not cur.entity_spans
        ):
            should_merge = True
        elif (
            prev.pool_tense is not None
            and _PURE_POOL_MODIFIER_RE.fullmatch(cur.text)
            and not cur.entity_spans
        ):
            should_merge = True
        elif (
            cur.pool_tense is not None
            and _PURE_POOL_MODIFIER_RE.fullmatch(prev.text)
            and not prev.entity_spans
        ):
            should_merge = True

        if should_merge:
            merged[-1] = _analyze_clause(
                conn,
                raw,
                prev.start,
                cur.end,
                all_entity_spans=entity_spans,
                url_spans=url_spans,
                conn_cfg=conn_cfg,
            )
        else:
            merged.append(cur)
    return tuple(merged)


def _has_independent_level_clauses(clauses: Sequence[QueryClause]) -> bool:
    return len(clauses) > 1 and all(
        cl.entity_spans and cl.fields and cl.levels and not cl.asks_gift for cl in clauses
    )


def _clause_to_prepared_query(cl: QueryClause, parent: PreparedQuery) -> PreparedQuery:
    c_entities = tuple(sp.as_entity_dict() for sp in cl.entity_spans)
    has_sigil = any(sp.explicit and sp.kind == "sigil" for sp in cl.entity_spans)
    if cl.pool_tense is not None:
        primary_intent = f"pool_{cl.pool_tense}"
    elif cl.topic_id in ("emoji_pack", "official_comics"):
        primary_intent = cl.topic_id
    elif cl.asks_dating_ambiguous:
        primary_intent = "dating_clarify"
    elif cl.asks_gift and (cl.asks_heart_key or not cl.wants_structured):
        primary_intent = "gift"
    elif (cl.asks_heart_key or cl.asks_heart_link or cl.asks_heart_library) and not has_sigil:
        primary_intent = "heart_key_link"
    elif cl.topic_id is not None:
        primary_intent = cl.topic_id
    elif cl.asks_gift:
        primary_intent = "gift"
    elif (c_entities and cl.wants_structured) or (not c_entities and cl.asks_cv):
        primary_intent = "structured"
    elif c_entities and len(c_entities) == 1 and c_entities[0]["kind"] == "collection":
        primary_intent = "collection"
    else:
        primary_intent = "rag"

    return PreparedQuery(
        raw_text=cl.text,
        normalized_text=norm_key(cl.text),
        entity_spans=cl.entity_spans,
        entities=c_entities,
        fuzzy_cands=(),
        primary_intent=primary_intent,
        subintents=parent.subintents,
        fields_by_kind=cl.fields_by_kind,
        fields=cl.fields,
        levels=cl.levels,
        levels_by_axis=cl.levels_by_axis,
        max_axes=cl.max_axes,
        talent_ordinals=cl.talent_ordinals,
        potential_ordinal=cl.potential_ordinal,
        potential_kinds=cl.potential_kinds,
        potential_slots=cl.potential_slots,
        asks_potential_class=cl.asks_potential_class,
        notes=cl.notes,
        stripped_text=cl.stripped_text,
        protected_spans=(),
        glossary_matches=(),
        glossary_entity_notes=(),
        asks_panel=cl.asks_panel,
        asks_talent=cl.asks_talent,
        asks_potential=cl.asks_potential,
        asks_cv=cl.asks_cv,
        asks_cv_table=cl.asks_cv_table,
        asks_art=cl.asks_art,
        asks_effect=cl.asks_effect,
        asks_sigil_pair=cl.asks_sigil_pair,
        asks_gift=cl.asks_gift,
        asks_heart_key=cl.asks_heart_key,
        asks_heart_link=cl.asks_heart_link,
        asks_heart_library=cl.asks_heart_library,
        asks_dating_ambiguous=cl.asks_dating_ambiguous,
        asks_voice=cl.asks_voice,
        wants_structured=cl.wants_structured,
        guardrail_kind=f"pool_{cl.pool_tense}" if cl.pool_tense else None,
        explicit_article_cid=None,
        topic_id=cl.topic_id,
        pool_tense=cl.pool_tense,
        range_conflict=len(cl.levels) >= 2 and not _is_range_comparison(cl.text, cl.fields),
        clauses=(cl,),
    )


def _merge_query_reports(
    reports: Sequence[QueryReport],
    *,
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
) -> QueryReport:
    subjects: List[str] = []
    facts_lines: List[str] = []
    notes: List[str] = []
    urls: List[str] = []
    matched_cids: List[int] = []
    statuses: List[str] = []

    for rep in reports:
        statuses.append(rep.status)
        for u in rep.urls or ():
            if u and u not in urls:
                urls.append(u)
        for cid in rep.matched_cids or ():
            if cid not in matched_cids:
                matched_cids.append(cid)
        text = rep.evidence_text or rep.content or ""
        for line in text.splitlines():
            if line.startswith("状态：") or line.startswith("出处链接："):
                continue
            if line.startswith("对象："):
                subj = line[3:].strip()
                if subj and subj not in subjects:
                    subjects.append(subj)
                continue
            if line.startswith("注意："):
                note_txt = line[3:].strip()
                if note_txt and note_txt not in notes:
                    notes.append(note_txt)
                continue
            if line.strip() and line not in facts_lines:
                facts_lines.append(line)

    if "ok" in statuses:
        status = "ok"
    elif "clarify" in statuses:
        status = "clarify"
    else:
        status = statuses[0] if statuses else "not_found"

    return _build_report(
        status=status,
        subject=" / ".join(subjects),
        facts_lines=facts_lines,
        urls=urls,
        excerpts=[],
        notes=notes,
        last_verified=last_verified,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
        matched_cids=matched_cids,
    )


def prepare_query(
    conn: sqlite3.Connection,
    text: str,
    *,
    connections: Optional[Mapping[str, Any]] = None,
    user_aliases: Optional[Mapping[str, str]] = None,
) -> PreparedQuery:
    """C5 统一预处理：`needs_semantic_search` 与 `query_text` 共用的分类、实体跨度与字段计划。"""
    raw = (text or "").strip()
    conn_cfg: Dict[str, Any] = (
        dict(connections) if connections is not None else what_cards.load_connections()
    )
    q_norm = norm_key(raw)
    note_input = what_query.parse_sigil_note_spans(raw)
    stripped_text = what_query.strip_note_levels(raw, note_input=note_input)

    if not raw:
        return PreparedQuery(
            raw_text="",
            normalized_text="",
            primary_intent="empty",
            guardrail_kind="empty",
            notes=note_input,
            stripped_text="",
        )

    if re.match(r"^[A-Za-z]:[/\\]|^/(?:etc|usr|var|home|root|tmp)/", raw):
        return PreparedQuery(
            raw_text=raw,
            normalized_text=q_norm,
            primary_intent="invalid_path",
            guardrail_kind="local_path",
            notes=note_input,
            stripped_text=stripped_text,
        )

    if is_non_request_exclamation(raw):
        return PreparedQuery(
            raw_text=raw,
            normalized_text=q_norm,
            primary_intent="no_request",
            guardrail_kind="no_request",
            notes=note_input,
            stripped_text=stripped_text,
        )

    # 显式文章 URL 优先，不被外围关键词截胡
    url_match = _GAMEKEE_URL_CID_RE.search(raw)
    explicit_cid = int(url_match.group(1)) if url_match else None

    if any(w in raw for w in ("多少分", "分数", "排名", "前百", "top100", "榜单", "排行榜", "第几名")) and not any(
        w in raw for w in ("怎么打", "机制", "规则", "攻略", "弱点")
    ):
        for kw in (conn_cfg.get("leaderboard_commands") or {}):
            if kw in raw:
                return PreparedQuery(
                    raw_text=raw,
                    normalized_text=q_norm,
                    primary_intent="leaderboard",
                    guardrail_kind="leaderboard",
                    notes=note_input,
                    stripped_text=stripped_text,
                    explicit_article_cid=explicit_cid,
                )

    # 先识别 URL / 音符跨度，再判断卡池时态是否属于纯卡池单问还是多子问组合（A8/C5）
    url_spans = [(m.start(), m.end()) for m in _URL_STRIP_RE.finditer(raw)]
    note_spans = [(s, e) for s, e, _n, _lv in note_input.spans]

    pool_tense = _detect_pool_tense(raw)
    pool_only_spans: List[Tuple[int, int]] = []
    non_pool_text = raw
    if pool_tense is not None and explicit_cid is None:
        coarse_segs = _split_raw_clauses(
            raw,
            url_spans=url_spans,
            note_spans=note_spans,
            entity_spans=(),
        )
        pool_segs: List[Tuple[int, int, str]] = []
        non_pool_segs: List[Tuple[int, int, str]] = []
        for s, e, seg_text in coarse_segs:
            if _detect_pool_tense(seg_text) is not None or _PURE_POOL_MODIFIER_RE.fullmatch(seg_text):
                pool_segs.append((s, e, seg_text))
            else:
                non_pool_segs.append((s, e, seg_text))
        if not non_pool_segs:
            return PreparedQuery(
                raw_text=raw,
                normalized_text=q_norm,
                primary_intent=f"pool_{pool_tense}",
                guardrail_kind=f"pool_{pool_tense}",
                pool_tense=pool_tense,
                notes=note_input,
                stripped_text=stripped_text,
            )
        pool_only_spans = [(s, e) for s, e, _t in pool_segs]
        non_pool_text = " ".join(t for _s, _e, t in non_pool_segs)

    if any(w in raw.lower() for w in ("兑换码", "礼包码", "cdk", "福利码", "激活码")) and explicit_cid is None:
        return PreparedQuery(
            raw_text=raw,
            normalized_text=q_norm,
            primary_intent="cdk",
            guardrail_kind="cdk",
            notes=note_input,
            stripped_text=stripped_text,
        )

    if "队伍码" in raw and not any(k in raw for k in ("水系", "火系", "地系", "风系", "光系", "暗系")) and explicit_cid is None:
        return PreparedQuery(
            raw_text=raw,
            normalized_text=q_norm,
            primary_intent="team_code",
            guardrail_kind="team_code",
            notes=note_input,
            stripped_text=stripped_text,
        )

    # 基础结构意图信号（不依赖实体；若含卡池子句，先在非卡池文本上探测以决定 playable_or_pool）
    intent_probe_text = non_pool_text if pool_only_spans else raw
    low = intent_probe_text.lower()
    talent_ords_list = _detect_talent_ordinals(intent_probe_text)
    talent_ords = tuple(talent_ords_list) if talent_ords_list is not None else None
    potential_ordinal = _detect_potential_ordinal(intent_probe_text)
    pot_kinds, pot_slots, asks_pot_class = _detect_potential_filters(intent_probe_text)
    asks_talent = talent_ords is not None or any(w in intent_probe_text for w in ("天赋", "命座", "星魂"))
    asks_potential = potential_ordinal is not None or "潜能" in intent_probe_text
    asks_cv = any(w in low for w in ("声优", "配音", "cv", "中配", "日配"))
    asks_cv_table = asks_cv and any(
        w in low for w in ("配音表", "声优表", "cv表", "配音人员表", "全部cv", "所有声优", "有哪些声优")
    )
    asks_art = any(w in intent_probe_text for w in ("立绘", "皮肤", "差分", "外观", "图鉴"))
    asks_effect = any(w in intent_probe_text for w in ("特效", "效果"))
    asks_sigil_pair = _detect_sigil_pair_intent(intent_probe_text, asks_effect)
    asks_gift = _asks_gift(intent_probe_text)
    probe_stripped = what_query.strip_note_levels(intent_probe_text)
    asks_panel = any(w in probe_stripped for w in _PANEL_HINT_WORDS)
    asks_voice = any(w in intent_probe_text for w in ("语音", "台词"))

    if pool_only_spans:
        probe_url_spans = [(m.start(), m.end()) for m in _URL_STRIP_RE.finditer(intent_probe_text)]
        probe_note_spans = [
            (s, e) for s, e, _n, _lv in what_query.parse_sigil_note_spans(intent_probe_text).spans
        ]
        probe_prot_spans: Sequence[Tuple[int, int]] = [*probe_url_spans, *probe_note_spans]
    else:
        probe_prot_spans = [*url_spans, *note_spans]

    prelim_fields = what_query.normalize_query_fields(
        intent_probe_text,
        entity_kind=None,
        protected_spans=probe_prot_spans,
        glossary=conn_cfg.get("concept_glossary") or (),
    )
    playable_or_pool = bool(
        asks_sigil_pair
        or asks_talent
        or asks_potential
        or asks_gift
        or asks_panel
        or any(
            fk.startswith(("stat.", "traveler.ability", "traveler.potential", "skill.talent", "gift."))
            for fk in prelim_fields
        )
    )

    entity_spans, fuzzy_cands, glossary_entity_notes = _resolve_entity_spans(
        conn,
        raw,
        conn_cfg=conn_cfg,
        user_aliases=user_aliases,
        note_spans=note_spans,
        url_spans=url_spans,
        extra_blocked_spans=pool_only_spans,
        playable_or_pool=playable_or_pool,
        asks_effect=asks_effect,
        prelim_fields=prelim_fields,
    )

    # 若混入卡池问句的另一半没有任何可识别实体/字段/主题（如无意义寒暄），退回纯卡池护栏
    if pool_tense is not None and not entity_spans:
        probe_hk, probe_hl, probe_hlib, probe_date = _detect_heart_and_dating_intents(
            non_pool_text, non_pool_text, conn_cfg
        )
        probe_topic = _detect_topic_id(
            non_pool_text, conn_cfg, entities=(), asks_dating_ambiguous=probe_date
        )
        if not (probe_hk or probe_hl or probe_hlib or probe_date or probe_topic or asks_cv_table):
            return PreparedQuery(
                raw_text=raw,
                normalized_text=q_norm,
                primary_intent=f"pool_{pool_tense}",
                guardrail_kind=f"pool_{pool_tense}",
                pool_tense=pool_tense,
                notes=note_input,
                stripped_text=stripped_text,
            )

    # 组装保护跨度（URL + 音符 + 卡池子句 + 显式识别的实体跨度，避免「后台旧帽」被误拆出「后台」）
    protected_list: List[Tuple[int, int]] = [*url_spans, *note_spans, *pool_only_spans]
    for sp in entity_spans:
        if sp.explicit and sp.origin != "glossary_entity" and sp.end > sp.start:
            protected_list.append((sp.start, sp.end))
    protected_spans = tuple(dict.fromkeys(protected_list))

    clauses = _build_query_clauses(
        conn,
        raw,
        entity_spans=entity_spans,
        url_spans=url_spans,
        note_spans=note_spans,
        conn_cfg=conn_cfg,
    )

    glossary_raw = conn_cfg.get("concept_glossary") or ()
    glossary_matches = tuple(
        what_cards.match_glossary_terms(
            raw,
            conn_cfg,
            protected_spans=protected_spans,
            include_analogy=False,
        )
    )

    fields_by_kind, merged_fields = _compute_fields_by_kind_for_text(
        raw, entity_spans=entity_spans, protected_spans=protected_spans, conn_cfg=conn_cfg,
        asks_sigil_pair=asks_sigil_pair, asks_gift=asks_gift,
    )
    if "skill.talent" in merged_fields:
        asks_talent = True

    levels_list = _extract_level_ints(stripped_text)
    range_conflict = (
        not _has_independent_level_clauses(clauses) and len(levels_list) >= 2
        and not _is_range_comparison(raw, merged_fields)
    )
    level_plan = what_query.plan_levels(merged_fields, levels_list, stripped_text)
    levels_by_axis = {ax: tuple(vals) for ax, vals in level_plan.by_axis.items() if vals}
    max_axes = what_query.plan_max_axes(merged_fields, level_plan.by_axis, stripped_text)

    masked_for_topics = _mask_spans_for_topics(raw, entity_spans)
    asks_heart_key, asks_heart_link, asks_heart_library, asks_dating_ambiguous = (
        _detect_heart_and_dating_intents(raw, masked_for_topics, conn_cfg)
    )
    has_explicit_sigil = any(sp.explicit and sp.kind == "sigil" for sp in entity_spans)
    if has_explicit_sigil:
        asks_dating_ambiguous = False
    topic_id = _detect_topic_id(
        raw,
        conn_cfg,
        entities=entity_spans,
        asks_dating_ambiguous=asks_dating_ambiguous,
    )

    entities_dicts = tuple(sp.as_entity_dict() for sp in entity_spans)
    sigil_class_or_compare = has_explicit_sigil and (
        asks_heart_link or any(w in raw for w in ("是什么", "是啥", "还是秘纹", "是不是秘纹", "算秘纹"))
    )
    intents_map = {
        "talent_ords": talent_ords_list,
        "asks_talent": asks_talent,
        "asks_cv": asks_cv,
        "asks_cv_table": asks_cv_table,
        "asks_art": asks_art,
        "asks_effect": asks_effect,
        "asks_sigil_pair": asks_sigil_pair,
        "asks_gift": asks_gift,
        "wants_structured": bool(
            merged_fields
            or levels_list
            or asks_talent
            or asks_potential
            or asks_panel
            or asks_cv
            or asks_sigil_pair
            or asks_art
            or asks_effect
            or asks_gift
            or sigil_class_or_compare
        ),
    }
    wants_structured = _sigil_wants_structured(
        conn, raw, entities_dicts, merged_fields, intents_map
    )

    subintents: List[str] = []
    if explicit_cid is not None:
        subintents.append("explicit_url")
    if topic_id is not None:
        subintents.append(f"topic:{topic_id}")
    if asks_gift:
        subintents.append("gift")
    if asks_heart_key:
        subintents.append("heart_key")
    if asks_heart_link:
        subintents.append("heart_link")
    if asks_heart_library:
        subintents.append("heart_library")
    if asks_dating_ambiguous:
        subintents.append("dating_ambiguous")
    if asks_sigil_pair:
        subintents.append("sigil_pair")
    if asks_talent:
        subintents.append("talent")
    if asks_potential:
        subintents.append("potential")
    if asks_cv:
        subintents.append("cv")
    if asks_art:
        subintents.append("art")
    if asks_panel or any(fk.startswith("stat.") for fk in merged_fields):
        subintents.append("panel")
    if any(fk.startswith("traveler.ability") for fk in merged_fields):
        subintents.append("ability")
    if any(fk.startswith("item.") for fk in merged_fields):
        subintents.append("item")
    if any(fk.startswith("sigil.") for fk in merged_fields):
        subintents.append("sigil")
    if not subintents and entities_dicts and len(entities_dicts) == 1 and entities_dicts[0]["kind"] == "collection":
        subintents.append("collection")

    if explicit_cid is not None:
        primary_intent = "explicit_url"
    elif range_conflict:
        primary_intent = "range_conflict"
    elif topic_id in ("emoji_pack", "official_comics"):
        primary_intent = topic_id
    elif asks_dating_ambiguous:
        primary_intent = "dating_clarify"
    elif asks_gift and (asks_heart_key or not wants_structured):
        primary_intent = "gift"
    elif (asks_heart_key or asks_heart_link or asks_heart_library) and not has_explicit_sigil:
        primary_intent = "heart_key_link"
    elif topic_id is not None:
        primary_intent = topic_id
    elif asks_gift:
        primary_intent = "gift"
    elif (entities_dicts and wants_structured) or (not entities_dicts and fuzzy_cands and wants_structured) or (not entities_dicts and asks_cv):
        primary_intent = "structured"
    elif entities_dicts and len(entities_dicts) == 1 and entities_dicts[0]["kind"] == "collection":
        primary_intent = "collection"
    else:
        primary_intent = "rag"

    return PreparedQuery(
        raw_text=raw,
        normalized_text=q_norm,
        entity_spans=tuple(entity_spans),
        entities=entities_dicts,
        fuzzy_cands=tuple(fuzzy_cands),
        primary_intent=primary_intent,
        subintents=tuple(dict.fromkeys(subintents)),
        fields_by_kind=fields_by_kind,
        fields=tuple(merged_fields),
        levels=tuple(levels_list),
        levels_by_axis=levels_by_axis,
        max_axes=max_axes,
        talent_ordinals=talent_ords,
        potential_ordinal=potential_ordinal,
        potential_kinds=pot_kinds,
        potential_slots=pot_slots,
        asks_potential_class=asks_pot_class,
        notes=note_input,
        stripped_text=stripped_text,
        protected_spans=protected_spans,
        glossary_matches=glossary_matches,
        glossary_entity_notes=tuple(glossary_entity_notes),
        asks_panel=asks_panel,
        asks_talent=asks_talent,
        asks_potential=asks_potential,
        asks_cv=asks_cv,
        asks_cv_table=asks_cv_table,
        asks_art=asks_art,
        asks_effect=asks_effect,
        asks_sigil_pair=asks_sigil_pair,
        asks_gift=asks_gift,
        asks_heart_key=asks_heart_key,
        asks_heart_link=asks_heart_link,
        asks_heart_library=asks_heart_library,
        asks_dating_ambiguous=asks_dating_ambiguous,
        asks_voice=asks_voice,
        wants_structured=wants_structured,
        explicit_article_cid=explicit_cid,
        topic_id=topic_id,
        pool_tense=pool_tense,
        range_conflict=range_conflict,
        clauses=clauses,
    )


def _execute_deterministic(
    conn: sqlite3.Connection,
    prep: PreparedQuery,
    *,
    now: Optional[datetime],
    server_id: str,
    source_verified: Optional[Dict[str, str]],
    conn_cfg: Dict[str, Any],
    search_mode: str,
    degraded_reason: Optional[str],
    last_verified: str,
    stale_note: str,
) -> Optional[QueryReport]:
    """统一确定性执行核心：预检与正式查库 100% 走同一路由与答复构造。"""
    q = prep.raw_text
    if prep.guardrail_kind == "empty":
        return _build_report(
            status="not_found",
            subject="",
            facts_lines=["查询词为空"],
            urls=[],
            excerpts=[],
            notes=[],
            last_verified=last_verified,
            search_mode=search_mode,
            degraded_reason=degraded_reason,
        )
    if prep.guardrail_kind == "local_path":
        return _build_report(
            status="not_found",
            subject="",
            facts_lines=["仅支持星塔旅人游戏百科查询，不支持访问本地文件路径。"],
            urls=[],
            excerpts=[],
            notes=[],
            last_verified=last_verified,
            search_mode=search_mode,
            degraded_reason=degraded_reason,
        )
    if prep.guardrail_kind == "no_request":
        content = "状态：no_request｜说明：用户只是在感叹或抱怨，没有提出资料查询请求。请勿输出任何星塔旅人资料，也无需回复。"
        return QueryReport(
            status="no_request",
            content=content,
            search_mode=search_mode,
            degraded_reason=degraded_reason,
            evidence_text=content,
        )

    current_dt = now or datetime.now(timezone.utc)
    if current_dt.tzinfo is None:
        current_dt = current_dt.replace(tzinfo=timezone.utc)
    cn_dt = current_dt.astimezone(_CN_TZ)
    src_ver = dict(source_verified or {})
    wiki_ver = src_ver.get("wiki") or last_verified or ""
    det_mode = "structured" if (search_mode == "lexical_only" and not degraded_reason) else search_mode

    if prep.guardrail_kind == "leaderboard":
        lb_cmds = conn_cfg.get("leaderboard_commands") or {}
        for kw, cmd in lb_cmds.items():
            if kw in q:
                return _build_report(
                    status="ok",
                    subject=f"{kw}榜单",
                    facts_lines=[f"当期名次与分数可直接问我（排行榜查询），也可发送指令：{cmd}（可加区服，如“{cmd} 日服”）"],
                    urls=[],
                    excerpts=[],
                    notes=["不要猜测榜单分数，请提示用户使用排行榜工具或对应指令"],
                    last_verified=wiki_ver,
                    search_mode=det_mode,
                    degraded_reason=degraded_reason,
                    stale_note=stale_note,
                )

    if len(prep.clauses) >= 2 and prep.explicit_article_cid is None:
        has_pool_clause = any(cl.pool_tense is not None for cl in prep.clauses)
        has_heart_or_topic = any(
            cl.asks_heart_key
            or cl.asks_heart_link
            or cl.asks_heart_library
            or cl.asks_dating_ambiguous
            or cl.topic_id is not None
            for cl in prep.clauses
        )
        has_non_heart_entity = any(
            cl.entity_spans
            and not (cl.asks_heart_key or cl.asks_heart_link or cl.asks_heart_library)
            for cl in prep.clauses
        )
        if (
            has_pool_clause or (has_heart_or_topic and has_non_heart_entity)
            or _has_independent_level_clauses(prep.clauses)
        ):
            sub_reports: List[QueryReport] = []
            for cl in prep.clauses:
                sub_prep = _clause_to_prepared_query(cl, prep)
                sub_rep = _execute_deterministic(
                    conn,
                    sub_prep,
                    now=now,
                    server_id=server_id,
                    source_verified=source_verified,
                    conn_cfg=conn_cfg,
                    search_mode=search_mode,
                    degraded_reason=degraded_reason,
                    last_verified=last_verified,
                    stale_note=stale_note,
                )
                if sub_rep is not None:
                    sub_reports.append(sub_rep)
            if len(sub_reports) >= 2:
                return _merge_query_reports(
                    sub_reports,
                    last_verified=wiki_ver,
                    search_mode=det_mode,
                    degraded_reason=degraded_reason,
                    stale_note=stale_note,
                )
            if len(sub_reports) == 1:
                return sub_reports[0]

    if prep.pool_tense is not None and prep.explicit_article_cid is None:
        if prep.pool_tense == "future":
            return _build_report(
                status="not_available",
                subject="下期/未来卡池",
                facts_lines=["当前知识库未收录可确认的下一期或未来复刻卡池排期，资料库没有未来卡池预告。"],
                urls=[],
                excerpts=[],
                notes=["严格告知用户不知道/资料库未提供未来卡池排期，禁止把当前或历史卡池当成下期猜测"],
                last_verified=src_ver.get("pool") or wiki_ver,
                search_mode=det_mode,
                degraded_reason=degraded_reason,
            )
        if prep.pool_tense == "past":
            return _query_past_pools(
                conn,
                q,
                cn_dt=cn_dt,
                pool_verified=src_ver.get("pool") or wiki_ver,
                search_mode=det_mode,
                degraded_reason=degraded_reason,
                stale_note=stale_note,
            )
        return _query_current_pools(
            conn,
            q,
            cn_dt=cn_dt,
            current_ts=int(current_dt.timestamp()),
            server_id=server_id,
            pool_verified=src_ver.get("pool") or wiki_ver,
            include_future_missing=(prep.pool_tense == "current_and_future"),
            search_mode=det_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )

    if prep.guardrail_kind == "cdk":
        return _query_cdks(
            conn,
            q,
            current_ts=int(current_dt.timestamp()),
            default_server=server_id,
            cdk_verified=src_ver.get("cdk") or wiki_ver,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )

    if prep.explicit_article_cid is not None:
        url_res = _query_explicit_article_url(
            conn,
            q,
            conn_cfg=conn_cfg,
            last_verified=wiki_ver,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )
        if url_res is not None:
            return url_res

    if prep.guardrail_kind == "team_code":
        return _build_report(
            status="not_available",
            subject="游戏内编成码/配队码",
            facts_lines=["本资料问答工具不提供游戏内编成码（需要一图流配队或编成码请改用 stellasora_how 工具）。"],
            urls=[],
            excerpts=[],
            notes=["严格告知用户使用配队攻略功能获取，严禁编造任何编成码"],
            last_verified=wiki_ver,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
        )

    if prep.range_conflict:
        return _build_report(
            status="clarify",
            subject="",
            facts_lines=["同一问句包含多个等级条件，请拆分为单条问题分别查询（如先查「优叶90级攻击」，再查「乙叶80级攻击」）。"],
            urls=[],
            excerpts=[],
            notes=[],
            last_verified=wiki_ver,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
        )

    # 漫画/表情包专题（在模糊纠错之前，且「涂鸦彩虹」已从 comics_probe 剥离）
    if prep.topic_id in ("emoji_pack", "official_comics"):
        topic_res = _query_topic_by_id(
            conn,
            q,
            topic_id=prep.topic_id,
            conn_cfg=conn_cfg,
            last_verified=wiki_ver,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )
        if topic_res is not None:
            return topic_res

    entities = list(prep.entities)
    fuzzy_cands = list(prep.fuzzy_cands)

    # 错字/音近仅作澄清（不瞎报数值/字段）
    if not entities and fuzzy_cands and prep.wants_structured:
        cand_lines: List[str] = []
        cand_urls: List[str] = []
        for fc in fuzzy_cands[:4]:
            url = _url_for_cid(conn, fc["content_id"]) if fc.get("content_id") else ""
            kind_lbl = _KIND_CN.get(fc["kind"], fc["kind"])
            cand_lines.append(f"- {fc['canonical_name']}（{kind_lbl}）" + (f" {url}" if url else ""))
            if url:
                cand_urls.append(url)
        return _build_report(
            status="clarify",
            subject="未精确命中对象（以下为拼写或读音相近候选）",
            facts_lines=cand_lines,
            urls=cand_urls,
            excerpts=[],
            notes=["请先向用户确认具体是指哪位角色/条目，严禁代替用户猜测数值"],
            last_verified=wiki_ver,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )

    # 明确问某角色 CV 但未解析到实体或相似候选
    if not entities and prep.asks_cv:
        cv_table_cid = int((conn_cfg.get("special_pages") or {}).get("cv_table_cid") or 727328)
        if prep.asks_cv_table:
            cv_row = conn.execute("SELECT 1 FROM article WHERE content_id=?", (cv_table_cid,)).fetchone()
            if cv_row:
                return _summarize_article_by_cid(
                    conn,
                    cv_table_cid,
                    last_verified=wiki_ver,
                    search_mode=det_mode,
                    degraded_reason=degraded_reason,
                    stale_note=stale_note,
                )
        cv_url = _url_for_cid(conn, cv_table_cid)
        return _build_report(
            status="not_found",
            subject="配音（CV）查询",
            facts_lines=[],
            urls=[cv_url],
            excerpts=[],
            notes=["《各角色配音人员表》中未查到该角色的配音（CV）记录，请确认角色名是否准确"],
            last_verified=wiki_ver,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )

    # 含糊约会/邀约剧情范围澄清（Q19）
    if prep.asks_dating_ambiguous:
        return _build_dating_clarify_report(
            conn,
            prep=prep,
            conn_cfg=conn_cfg,
            last_verified=wiki_ver,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )

    # 心钥 / 心链 / HeartLibrary（含与礼物/天赋/道具并列的多子问组合 Q01/Q02/Q17/Q18）；
    # 若问句中已显式命中具名秘纹（如「甜蜜邀约是心链约会活动，还是秘纹？」），不抢占实体查档。
    has_explicit_sigil = any(sp.explicit and sp.kind == "sigil" for sp in prep.entity_spans)
    if (prep.asks_heart_key or prep.asks_heart_link or prep.asks_heart_library) and not has_explicit_sigil:
        return _query_heart_key_link_composite(
            conn,
            prep=prep,
            conn_cfg=conn_cfg,
            last_verified=wiki_ver,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )

    # 泛专题（材料表 / 备用网站 / 剧情档案，具名实体优先已被 topic_id 约束）
    if prep.topic_id is not None:
        topic_res = _query_topic_by_id(
            conn,
            q,
            topic_id=prep.topic_id,
            conn_cfg=conn_cfg,
            last_verified=wiki_ver,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )
        if topic_res is not None:
            return topic_res

    # 纯礼物问句（或无其他非礼物结构字段时走统一礼物问答；含其他字段则由下面结构化直查合并作答）
    other_structured = bool(
        prep.asks_talent
        or prep.asks_potential
        or prep.asks_cv
        or prep.asks_sigil_pair
        or prep.asks_art
        or prep.asks_panel
        or any(not fk.startswith("gift.") for fk in prep.fields)
    )
    if prep.asks_gift and not other_structured:
        gift_report = _query_gift_question(
            conn,
            q,
            entities=entities,
            last_verified=wiki_ver,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )
        if gift_report is not None:
            return gift_report

    # 具名实体结构化直查
    if entities and (prep.wants_structured or prep.asks_gift):
        structured = _query_structured_on_entities(
            conn,
            q,
            entities=entities,
            fields=list(prep.fields),
            levels=list(prep.levels),
            talent_ords=list(prep.talent_ordinals) if prep.talent_ordinals is not None else None,
            asks_talent=prep.asks_talent,
            asks_cv=prep.asks_cv,
            asks_sigil_pair=prep.asks_sigil_pair,
            asks_art=prep.asks_art,
            asks_effect=prep.asks_effect,
            conn_cfg=conn_cfg,
            last_verified=wiki_ver,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
            prepared=prep,
        )
        if structured is not None:
            return structured

    if entities and len(entities) == 1 and entities[0]["kind"] == "collection":
        return _query_collection_entity(
            conn,
            entities[0],
            conn_cfg=conn_cfg,
            last_verified=wiki_ver,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )

    return None


def needs_semantic_search(
    conn: sqlite3.Connection,
    query: str,
    *,
    now: Optional[datetime] = None,
    server_id: str = "132",
    user_aliases: Optional[Dict[str, str]] = None,
    source_verified: Optional[Dict[str, str]] = None,
    connections: Optional[Dict[str, Any]] = None,
    last_verified: str = "",
    stale_note: str = "",
) -> Tuple[Optional[QueryReport], bool]:
    """先执行全部硬护栏与确定性结构查询；仅在确实需要进入 RAG 检索时返回 `(None, True)`。

    与 `query_text` 共用 `prepare_query` + `_execute_deterministic`，保证预检与正式查库 100% 一致，
    确定性问题零 embedding 调用。
    """
    conn_cfg = connections if connections is not None else what_cards.load_connections()
    prep = prepare_query(conn, query, connections=conn_cfg, user_aliases=user_aliases)
    det_report = _execute_deterministic(
        conn,
        prep,
        now=now,
        server_id=server_id,
        source_verified=source_verified,
        conn_cfg=conn_cfg,
        search_mode="lexical_only",
        degraded_reason=None,
        last_verified=last_verified,
        stale_note=stale_note,
    )
    if det_report is not None:
        return det_report, False
    return None, True


def query_text(
    conn: sqlite3.Connection,
    query: str,
    *,
    now: Optional[datetime] = None,
    server_id: str = "132",
    user_aliases: Optional[Dict[str, str]] = None,
    source_verified: Optional[Dict[str, str]] = None,
    connections: Optional[Dict[str, Any]] = None,
    dense_candidates: Optional[Sequence[Tuple[int, float]]] = None,
    search_mode: str = "lexical_only",
    degraded_reason: Optional[str] = None,
    last_verified: str = "",
    stale_note: str = "",
) -> QueryReport:
    """stage-2/3 统一只读文本检索入口。"""
    conn_cfg = connections if connections is not None else what_cards.load_connections()
    prep = prepare_query(conn, query, connections=conn_cfg, user_aliases=user_aliases)
    det_report = _execute_deterministic(
        conn,
        prep,
        now=now,
        server_id=server_id,
        source_verified=source_verified,
        conn_cfg=conn_cfg,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        last_verified=last_verified,
        stale_note=stale_note,
    )
    if det_report is not None:
        return det_report

    # 10. 混合 RAG 召回（隔离 jieba + FTS5 BM25 + 可选向量 dense_candidates RRF）
    src_ver = dict(source_verified or {})
    wiki_ver = src_ver.get("wiki") or last_verified or ""
    rag_mode = "lexical_only" if search_mode == "structured" else search_mode
    return _query_rag_hybrid(
        conn,
        prep.raw_text,
        entities=list(prep.entities),
        fuzzy_cands=list(prep.fuzzy_cands),
        conn_cfg=conn_cfg,
        allow_heart_key=prep.asks_heart_key,
        asks_voice=prep.asks_voice,
        dense_candidates=dense_candidates,
        last_verified=wiki_ver,
        search_mode=rag_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
        protected_spans=prep.protected_spans,
    )


# ---------------------------------------------------------------- 专题与时效实现


def _query_current_pools(
    conn: sqlite3.Connection,
    query: str,
    *,
    cn_dt: datetime,
    current_ts: int,
    server_id: str,
    pool_verified: str,
    include_future_missing: bool,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
) -> QueryReport:
    sid, sname = _detect_server(query, server_id)
    today_iso = cn_dt.date().isoformat()
    pool_url = "https://www.gamekee.com/stellasora/712509.html"

    # 若显式问国际服且 712509 仅标注国服/未分服，先查 indexV2 卡池模块(18)
    v2_rows = conn.execute(
        "SELECT title, url, start_at, end_at FROM wiki_home_item "
        "WHERE module_type=18 AND server_id=? AND start_at IS NOT NULL AND end_at IS NOT NULL "
        "AND start_at <= ? AND end_at >= ? ORDER BY sort_order",
        (sid, current_ts, current_ts),
    ).fetchall()

    rows = []
    if sid == "132":
        rows = conn.execute(
            "SELECT * FROM pool_pair "
            "WHERE start_date IS NOT NULL AND end_date IS NOT NULL "
            "AND start_date <= ? AND end_date >= ? "
            "ORDER BY pair_id",
            (today_iso, today_iso),
        ).fetchall()

    facts_lines: List[str] = []
    seen_pools: Set[Tuple[str, str, str]] = set()
    for r in rows:
        key = (r["character_name"], r["sigil_name"], r["raw_period"])
        if key in seen_pools:
            continue
        seen_pools.add(key)
        prefix = "（复刻）" if r["is_rerun"] else ""
        prec_note = "（表格为日期区间精度，未标具体时刻）" if (today_iso in (r["start_date"], r["end_date"])) else ""
        facts_lines.append(
            f"- {prefix}{r['character_name']} + 配套秘纹《{r['sigil_name']}》｜区间：{r['raw_period']}{prec_note}"
        )

    if not facts_lines and v2_rows:
        for vr in v2_rows:
            st = datetime.fromtimestamp(int(vr["start_at"]), _CN_TZ).strftime("%Y-%m-%d %H:%M")
            et = datetime.fromtimestamp(int(vr["end_at"]), _CN_TZ).strftime("%Y-%m-%d %H:%M")
            facts_lines.append(f"- {vr['title']}｜时刻：{st} ~ {et}（+08:00）")

    notes = []
    if include_future_missing:
        notes.append("下期/未来卡池：当前知识库未收录可确认的下一期卡池排期，请勿猜测")
    if not facts_lines:
        notes.append(f"当前区服（{sname}）在 {today_iso} 未找到明确有效的当期卡池记录（请确认资料是否过期）")
        status = "not_found"
    else:
        status = "ok"

    return _build_report(
        status=status,
        subject=f"{sname}当前卡池（判定日期 {today_iso}）",
        facts_lines=facts_lines,
        urls=[pool_url],
        excerpts=[],
        notes=notes,
        last_verified=pool_verified,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
    )


def _query_past_pools(
    conn: sqlite3.Connection,
    query: str,
    *,
    cn_dt: datetime,
    pool_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
) -> QueryReport:
    """查询 712509《角色卡池一览》中已结束的历史/上期卡池（不把当前卡池当成上期）。"""
    today_iso = cn_dt.date().isoformat()
    pool_url = "https://www.gamekee.com/stellasora/712509.html"
    rows = conn.execute(
        "SELECT * FROM pool_pair "
        "WHERE end_date IS NOT NULL AND end_date < ? "
        "ORDER BY end_date DESC, pair_id ASC LIMIT 12",
        (today_iso,),
    ).fetchall()
    facts_lines: List[str] = []
    seen: Set[Tuple[str, str, str]] = set()
    for r in rows:
        key = (r["character_name"], r["sigil_name"], r["raw_period"])
        if key in seen:
            continue
        seen.add(key)
        prefix = "（复刻）" if r["is_rerun"] else ""
        facts_lines.append(f"- {prefix}{r['character_name']} + 配套秘纹《{r['sigil_name']}》｜区间：{r['raw_period']}")
        if len(facts_lines) >= 6:
            break
    status = "ok" if facts_lines else "not_found"
    if not facts_lines:
        facts_lines.append(f"在 {today_iso} 之前未查到已结束的历史卡池记录。")
    return _build_report(
        status=status,
        subject=f"近期往期/历史卡池（截至 {today_iso} 已结束）",
        facts_lines=facts_lines,
        urls=[pool_url],
        excerpts=[],
        notes=[],
        last_verified=pool_verified,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
    )


def _query_cdks(
    conn: sqlite3.Connection,
    query: str,
    *,
    current_ts: int,
    default_server: str,
    cdk_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
) -> QueryReport:
    sid, sname = _detect_server(query, default_server)
    rows = conn.execute(
        "SELECT * FROM cdk_entry WHERE server_id=? ORDER BY cdk_id",
        (sid,),
    ).fetchall()
    page_url = f"https://www.gamekee.com/stellasora/redemptionCode/{sid}"
    if not rows:
        return _build_report(
            status="not_found",
            subject=f"{sname}兑换码",
            facts_lines=[f"当前快照中未记录 {sname} 的兑换码数据（仅随 /st_update 同步）。"],
            urls=[page_url],
            excerpts=[],
            notes=[],
            last_verified=cdk_verified,
            search_mode=search_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )

    valid_lines: List[str] = []
    seen_codes: Set[str] = set()
    ver_ts = cdk_verified
    for r in rows:
        if r["last_verified"]:
            ver_ts = r["last_verified"]
        end_at = r["end_at"]
        is_perm = bool(r["is_permanent"]) or end_at is None or int(end_at) == 0
        if not is_perm and int(end_at) < current_ts:
            continue
        code = (r["code"] or "").strip()
        if not code or code in seen_codes:
            continue
        seen_codes.add(code)
        ddl = "长期有效" if is_perm else f"有效期至 {datetime.fromtimestamp(int(end_at), _CN_TZ).strftime('%Y-%m-%d %H:%M')}"
        reward = (r["reward_text"] or "").strip()
        valid_lines.append(f"- {code}（{reward or '奖励见原页'}，{ddl}）")

    if not valid_lines:
        ver_display = _format_verified_time(ver_ts) or "最近更新"
        valid_lines.append(f"截至 {ver_display}，{sname}暂无未过期的可用兑换码。")
    return _build_report(
        status="ok",
        subject=f"{sname}兑换码（仅随 /st_update 同步，未实时校验单账号可兑状态）",
        facts_lines=valid_lines,
        urls=[page_url],
        excerpts=[],
        notes=[],
        last_verified=ver_ts,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
    )


def _query_explicit_article_url(
    conn: sqlite3.Connection,
    query: str,
    *,
    conn_cfg: Dict[str, Any],
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
) -> Optional[QueryReport]:
    """直查问题里显式附带的 `gamekee.com/stellasora/<cid>.html` 单篇文章。"""
    m_url = _GAMEKEE_URL_CID_RE.search(query)
    if not m_url:
        return None
    cid = int(m_url.group(1))
    heart_key_cid = int((conn_cfg.get("special_pages") or {}).get("heart_key_cid") or 726575)
    if cid == heart_key_cid and "心钥" not in query:
        return _build_report(
            status="not_found",
            subject="",
            facts_lines=["该条心钥整理页面仅在明确查询「心钥」内容时开放检索。"],
            urls=[],
            excerpts=[],
            notes=[],
            last_verified=last_verified,
            search_mode=search_mode,
            degraded_reason=degraded_reason,
        )
    row = conn.execute("SELECT doc_role FROM article WHERE content_id=?", (cid,)).fetchone()
    if row and row["doc_role"] != "community_post":
        return _summarize_article_by_cid(
            conn,
            cid,
            last_verified=last_verified,
            search_mode=search_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )
    return None


def _official_comics_topic(conn_cfg: Dict[str, Any]) -> Dict[str, Any]:
    """取 `topic_collections` 中的 `official_comics` 条目，未配置时返回空映射。"""
    for topic in conn_cfg.get("topic_collections") or []:
        if isinstance(topic, dict) and topic.get("topic_id") == "official_comics":
            return topic
    return {}


def _official_comics_url(topic: Dict[str, Any]) -> str:
    """`official_comics` 的 GameKee 游戏鉴赏总入口地址。"""
    return str(topic.get("url") or _COMICS_PAGE_URL)


def _official_comics_entry_ids(topic: Dict[str, Any]) -> Set[int]:
    """`official_comics` 六个栏目的 entry_id（星塔巡游/诺瓦涂鸦/小禾小剧场/琥珀小剧场/魔王酱小剧场/加载漫画）。"""
    entry_ids: Set[int] = set()
    for pe in topic.get("primary_entries") or []:
        if isinstance(pe, dict) and pe.get("entry_id") is not None:
            entry_ids.add(int(pe["entry_id"]))
    return entry_ids


def _query_topic_by_id(
    conn: sqlite3.Connection,
    query: str,
    *,
    topic_id: str,
    conn_cfg: Dict[str, Any],
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
) -> Optional[QueryReport]:
    """按预检确定的 `topic_id` 执行专题路由。"""
    if topic_id == "emoji_pack":
        emoji_cid = int((conn_cfg.get("special_pages") or {}).get("emoji_collection_cid") or 719780)
        arow = conn.execute("SELECT title, source_url FROM article WHERE content_id=?", (emoji_cid,)).fetchone()
        if arow:
            links = conn.execute(
                "SELECT anchor_text, url FROM link_ref WHERE content_id=? AND link_kind='external' ORDER BY link_id",
                (emoji_cid,),
            ).fetchall()
            target_words: List[str] = []
            if any(k in query for k in ("魔王酱", "魔魔王", "魔王")):
                target_words.append("魔魔王")
            matched_links = [
                lk for lk in links
                if any(tw in (lk["anchor_text"] or "") for tw in target_words)
            ] if target_words else list(links)
            if not matched_links:
                matched_links = list(links)
            fact_lines = [f"- {lk['anchor_text']}：{lk['url']}" for lk in matched_links[:5] if lk["anchor_text"]]
            urls = [arow["source_url"], *(lk["url"] for lk in matched_links[:3])]
            return _build_report(
                status="ok",
                subject="众筹表情包（二创）",
                facts_lines=fact_lines,
                urls=urls,
                excerpts=[],
                notes=["仅提供 GameKee 合集页与 B 站原图专栏链接，不直接发送表情包图片或动图文件"],
                last_verified=last_verified,
                search_mode=search_mode,
                degraded_reason=degraded_reason,
                stale_note=stale_note,
                matched_cids=[emoji_cid],
            )
        return None

    if topic_id == "official_comics":
        comics_topic = _official_comics_topic(conn_cfg)
        comics_url = _official_comics_url(comics_topic)
        return _build_report(
            status="ok",
            subject="星塔旅人官方漫画与小剧场（GameKee 游戏鉴赏）",
            facts_lines=[
                f"官方漫画、加载漫画、星塔巡游、诺瓦涂鸦、小禾小剧场、琥珀小剧场、魔王酱小剧场等均可直接在该网页查看：{comics_url}"
            ],
            urls=[comics_url],
            excerpts=[],
            notes=[f"请直接向用户发送该网页地址：{comics_url}"],
            last_verified=last_verified,
            search_mode=search_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )

    if topic_id in ("sigil_materials", "char_materials"):
        sp = conn_cfg.get("special_pages") or {}
        if topic_id == "sigil_materials":
            mcid = int(sp.get("sigil_material_cid") or 726203)
            label = "秘纹养成材料类型表"
        else:
            mcid = int(sp.get("char_material_cid") or 725257)
            label = "角色养成材料类型表"
        url = _url_for_cid(conn, mcid)
        return _build_report(
            status="ok",
            subject=label,
            facts_lines=[f"可查看 GameKee 的《{label}》：{url}"],
            urls=[url],
            excerpts=[],
            notes=[],
            last_verified=last_verified,
            search_mode=search_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
            matched_cids=[mcid],
        )

    if topic_id == "backup_site":
        return _external_tool_report(
            conn, 698913, "备用网站（立绘/图片/OP/ED 资源下载）",
            last_verified, search_mode, degraded_reason, stale_note,
        )

    if topic_id == "story_archive":
        urls: List[str] = []
        lines: List[str] = []
        for ecid in (728768, 723255):
            ar = conn.execute("SELECT title, source_url FROM article WHERE content_id=?", (ecid,)).fetchone()
            if ar:
                lines.append(f"- {ar['title']}：{ar['source_url']}")
                urls.append(ar["source_url"])
        if lines:
            return _build_report(
                status="ok",
                subject="星塔旅人剧情工具入口",
                facts_lines=lines,
                urls=urls,
                excerpts=[],
                notes=["仅提供外部参考链接，不保证第三方站点稳定性"],
                last_verified=last_verified,
                search_mode=search_mode,
                degraded_reason=degraded_reason,
                stale_note=stale_note,
                matched_cids=[728768, 723255],
            )
    return None


def _query_curated_topics(
    conn: sqlite3.Connection,
    query: str,
    *,
    conn_cfg: Dict[str, Any],
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
) -> Optional[QueryReport]:
    q_low = query.lower()

    # 1) TQ3 表情包
    if any(w in q_low for w in ("表情包", "哈基米表情包", "圆圆捏捏")):
        return _query_topic_by_id(
            conn, query, topic_id="emoji_pack", conn_cfg=conn_cfg,
            last_verified=last_verified, search_mode=search_mode,
            degraded_reason=degraded_reason, stale_note=stale_note,
        )

    # 2) TQ4 官方漫画与小剧场
    comics_topic = _official_comics_topic(conn_cfg)
    raw_triggers = comics_topic.get("triggers")
    comics_triggers = [
        nt
        for nt in (
            what_cards.norm_key(str(t))
            for t in (raw_triggers if isinstance(raw_triggers, list) and raw_triggers else _DEFAULT_COMICS_TRIGGERS)
        )
        if nt
    ]
    comics_probe = what_cards.norm_key(query).replace("涂鸦彩虹", "")
    comics_hit = (
        any(t in comics_probe for t in comics_triggers)
        or ("诺瓦" in comics_probe and "涂鸦" in comics_probe)
        or ("漫画" in comics_probe and not any(k in comics_probe for k in ("密涅瓦", "少女漫画")))
    )
    if comics_hit:
        return _query_topic_by_id(
            conn, query, topic_id="official_comics", conn_cfg=conn_cfg,
            last_verified=last_verified, search_mode=search_mode,
            degraded_reason=degraded_reason, stale_note=stale_note,
        )

    # 3) R8 养成材料表（泛问）
    if any(w in query for w in ("养成材料", "突破材料", "升阶材料", "升级材料", "材料表")):
        tid = "sigil_materials" if any(w in query for w in ("秘纹", "专武")) else "char_materials"
        return _query_topic_by_id(
            conn, query, topic_id=tid, conn_cfg=conn_cfg,
            last_verified=last_verified, search_mode=search_mode,
            degraded_reason=degraded_reason, stale_note=stale_note,
        )

    # 4) R11 外部工具站点
    if any(w in q_low for w in ("心链", "heartlibrary")):
        return _external_tool_report(conn, 702541, "HeartLibrary（心链对话整理）", last_verified, search_mode, degraded_reason, stale_note)
    if any(w in q_low for w in ("立绘下载", "压缩包", "解包", "资源下载", "立绘资源", "cg下载", "备用网站")):
        return _query_topic_by_id(
            conn, query, topic_id="backup_site", conn_cfg=conn_cfg,
            last_verified=last_verified, search_mode=search_mode,
            degraded_reason=degraded_reason, stale_note=stale_note,
        )
    if any(w in q_low for w in ("剧情顺序", "剧情档案", "看剧情", "剧情文本")):
        return _query_topic_by_id(
            conn, query, topic_id="story_archive", conn_cfg=conn_cfg,
            last_verified=last_verified, search_mode=search_mode,
            degraded_reason=degraded_reason, stale_note=stale_note,
        )

    return None


def _build_dating_clarify_report(
    conn: sqlite3.Connection,
    *,
    prep: PreparedQuery,
    conn_cfg: Dict[str, Any],
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
) -> QueryReport:
    """Q19 含糊约会/邀约剧情澄清：区分心链系统、过期/限时邀约与外部剧情站，不假装收录正文。"""
    hl_topic = what_cards.find_topic(conn_cfg, "heart_link") or {}
    hl_cid = int(hl_topic.get("archive_content_id") or 702541)
    hl_note = str(hl_topic.get("mechanism_note") or "").strip()
    subjects = [str(e["canonical_name"]) for e in prep.entities if e.get("canonical_name")]
    subj_label = " / ".join(dict.fromkeys(subjects)) if subjects else "约会/邀约剧情范围确认"

    facts_lines: List[str] = [
        f"- 心链与第三方档案边界（product_confirmed）：{hl_note or '心链是游戏内桃信式互动与邀约系统；HeartLibrary 仅用于查阅/导出过往心链对话，不能替代游戏内操作。'}",
        "- 限时/过期邀约剧情：按资料库收录边界，旅人页内的过期或限时邀约剧情正文不收录入库，因此无法提供具体约会/邀约剧情正文。",
        "- 请确认您想查询的范围：① 心链对话档案（HeartLibrary 第三方查阅/导出）；② 游戏内主线/活动剧情顺序或文本档案。",
    ]
    urls: List[str] = []
    matched_cids: List[int] = []
    hl_art = conn.execute("SELECT title, source_url FROM article WHERE content_id=?", (hl_cid,)).fetchone()
    if hl_art and hl_art["source_url"]:
        urls.append(str(hl_art["source_url"]))
        matched_cids.append(hl_cid)
        facts_lines.append(f"- HeartLibrary（仅查阅/导出心链对话档案，非游戏内操作）：{hl_art['source_url']}")
        for lk in conn.execute(
            "SELECT anchor_text, url FROM link_ref WHERE content_id=? AND link_kind='external' ORDER BY link_id LIMIT 2",
            (hl_cid,),
        ):
            if lk["url"]:
                urls.append(str(lk["url"]))
    for ecid in (728768, 723255):
        ar = conn.execute("SELECT title, source_url FROM article WHERE content_id=?", (ecid,)).fetchone()
        if ar and ar["source_url"]:
            urls.append(str(ar["source_url"]))
            matched_cids.append(ecid)
            facts_lines.append(f"- 外部剧情参考（{ar['title']}）：{ar['source_url']}")
    return _build_report(
        status="clarify",
        subject=subj_label,
        facts_lines=facts_lines,
        urls=urls,
        excerpts=[],
        notes=["资料库未收录具体约会/邀约剧情正文，请向用户澄清查询目标，不要猜测或编造剧情"],
        last_verified=last_verified,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
        matched_cids=matched_cids,
    )


def _collect_heart_key_item_evidence(
    conn: sqlite3.Connection,
    *,
    travelers: Sequence[Dict[str, Any]],
    item_entities: Sequence[Dict[str, Any]],
    hk_cid: int,
    facts_lines: List[str],
    urls: List[str],
    matched_cids: List[int],
) -> None:
    """检索心钥道具与 GameKee 726575 正文：双源同文只展一份正文并保留双出处 URL。"""
    hk_art = conn.execute("SELECT title, source_url FROM article WHERE content_id=?", (hk_cid,)).fetchone()
    hk_url = str(hk_art["source_url"]) if hk_art and hk_art["source_url"] else ""

    target_items: List[Dict[str, Any]] = [
        e for e in item_entities if "心钥" in str(e.get("canonical_name") or "")
    ]
    seen_item_eids: Set[int] = {int(e["entity_id"]) for e in target_items}
    for tr in travelers:
        tname = str(tr.get("canonical_name") or "").strip()
        if not tname:
            continue
        row = conn.execute(
            "SELECT entity_id, kind, canonical_name, content_id, entry_id FROM entity "
            "WHERE kind='item' AND canonical_name=?",
            (f"{tname}的心钥",),
        ).fetchone()
        if row is not None and int(row["entity_id"]) not in seen_item_eids:
            seen_item_eids.add(int(row["entity_id"]))
            target_items.append(
                {
                    "entity_id": int(row["entity_id"]),
                    "kind": row["kind"],
                    "canonical_name": row["canonical_name"],
                    "content_id": int(row["content_id"]) if row["content_id"] is not None else None,
                    "entry_id": row["entry_id"],
                }
            )

    # 读取 726575 分块文本，便于与 xtlrwiki item.literary / item.desc 同文比对
    hk_chunks_all = conn.execute(
        "SELECT heading, body FROM chunk WHERE content_id=? ORDER BY chunk_id",
        (hk_cid,),
    ).fetchall()
    if not hk_chunks_all:
        hk_chunks_all = conn.execute(
            "SELECT heading_path AS heading, body FROM rag_chunk WHERE content_id=? ORDER BY chunk_id",
            (hk_cid,),
        ).fetchall()

    hk_by_hash: Dict[str, str] = {}
    for cr in hk_chunks_all:
        body = str(cr["body"] or "").strip()
        if body:
            hk_by_hash[what_cards.body_hash_of(body)] = body

    traveler_norms = [norm_key(str(tr.get("canonical_name") or "")) for tr in travelers if tr.get("canonical_name")]
    emitted_hashes: Set[str] = set()

    for it in target_items:
        it_eid = int(it["entity_id"])
        it_cid = it.get("content_id")
        it_name = str(it["canonical_name"])
        if it_cid is not None and int(it_cid) not in matched_cids:
            matched_cids.append(int(it_cid))
        it_rows = conn.execute(
            "SELECT field_key, value_text, content_id FROM fact "
            "WHERE entity_id=? AND field_key IN ('item.desc', 'item.literary') ORDER BY field_key, ordinal",
            (it_eid,),
        ).fetchall()
        for r in it_rows:
            body = str(r["value_text"] or "").strip()
            if not body:
                continue
            bhash = what_cards.body_hash_of(body)
            if bhash in emitted_hashes:
                continue
            emitted_hashes.add(bhash)
            u_item = _url_for_cid(conn, r["content_id"])
            cites: List[str] = []
            if u_item:
                urls.append(u_item)
                cites.append(u_item)
            if bhash in hk_by_hash and hk_url:
                if hk_cid not in matched_cids:
                    matched_cids.append(hk_cid)
                urls.append(hk_url)
                cites.append(hk_url)
            flbl = _FIELD_DISPLAY_LABELS.get(r["field_key"], r["field_key"])
            cite_suffix = f"（{' ｜ '.join(dict.fromkeys(cites))}）" if cites else ""
            facts_lines.append(f"- {it_name} {flbl}：{body}{cite_suffix}")

    # 若 726575 中有对应角色段落但未被道具页同文覆盖，单独列出
    if hk_art and hk_chunks_all:
        for cr in hk_chunks_all:
            heading = str(cr["heading"] or "").strip()
            body = str(cr["body"] or "").strip()
            if not body:
                continue
            bhash = what_cards.body_hash_of(body)
            if bhash in emitted_hashes:
                continue
            hn = norm_key(heading)
            bn = norm_key(body)
            matched_tr = (
                not traveler_norms
                or any(tn in hn or tn in bn for tn in traveler_norms)
            )
            if not matched_tr:
                continue
            emitted_hashes.add(bhash)
            if hk_cid not in matched_cids:
                matched_cids.append(hk_cid)
            if hk_url:
                urls.append(hk_url)
            head_lbl = f"{heading} 心钥文本" if heading else "心钥文本"
            facts_lines.append(f"- {head_lbl}：{clip_safe(body, 280)}" + (f"（{hk_url}）" if hk_url else ""))
            if not traveler_norms and len(emitted_hashes) >= 5:
                break


def _query_heart_key_link_composite(
    conn: sqlite3.Connection,
    *,
    prep: PreparedQuery,
    conn_cfg: Dict[str, Any],
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
) -> QueryReport:
    """Q01/Q02/Q17/Q18 统一处理心钥、心链、HeartLibrary 与并列礼物/天赋/道具子问。"""
    q = prep.raw_text
    hk_topic = what_cards.find_topic(conn_cfg, "heart_key") or {}
    hl_topic = what_cards.find_topic(conn_cfg, "heart_link") or {}
    hk_cid = int(hk_topic.get("content_id") or (conn_cfg.get("special_pages") or {}).get("heart_key_cid") or 726575)
    hl_cid = int(hl_topic.get("archive_content_id") or 702541)
    hk_note = str(hk_topic.get("mechanism_note") or "心钥是抽卡抽到重复旅人时获得的道具，用于解锁该旅人的天赋；送礼不会获得心钥。").strip()
    hk_ev = str(hk_topic.get("mechanism_evidence") or "product_confirmed")
    hl_note = str(hl_topic.get("mechanism_note") or "心链是游戏内的桃信式对话互动、送礼与邀约系统；HeartLibrary 是第三方对话整理档案，不能替代游戏内操作。").strip()
    hl_ev = str(hl_topic.get("mechanism_evidence") or "product_confirmed")

    facts_lines: List[str] = []
    urls: List[str] = []
    notes: List[str] = []
    matched_cids: List[int] = []

    travelers = [e for e in prep.entities if e["kind"] == "traveler"]
    items = [e for e in prep.entities if e["kind"] == "item"]

    # 1) Q01 礼物 + 心钥组合：独立回答默契点数、偏好标注状态，并明确送礼不解锁心钥
    if prep.asks_gift and not prep.asks_heart_link and not prep.asks_heart_library:
        extra_facts = [f"- 心钥获取规则（{hk_ev}）：{hk_note}"]
        extra_notes = [
            "以上默契点数来自道具说明原文，不据此猜测礼物偏好倍率；未标注偏好不代表不能赠送。",
            "机制规则依据产品确认，不伪造网页出处。",
        ]
        gift_rep = _query_gift_question(
            conn,
            q,
            entities=prep.entities,
            last_verified=last_verified,
            search_mode=search_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
            extra_facts=extra_facts,
            extra_notes=extra_notes,
            force_preference_with_bond=True,
        )
        if gift_rep is not None:
            return gift_rep

    subjects: List[str] = [str(e["canonical_name"]) for e in prep.entities if e.get("canonical_name")]

    # 2) 心钥机制、心钥文本/道具与天赋解锁（Q02 / Q17）
    if prep.asks_heart_key:
        facts_lines.append(f"- 心钥机制（{hk_ev}）：{hk_note}")
        if any(w in q for w in ("把数", "多少把", "几把", "消耗", "几个", "重复", "怎么开")):
            notes.append("资料库未标注单次重复抽取获得心钥的把数，也未标注解锁特定天赋所需消耗数量，不予猜测。")
        if travelers or any("心钥" in str(it.get("canonical_name") or "") for it in items) or any(
            w in q for w in ("心钥文本", "风味", "有哪些")
        ):
            before_count = len(facts_lines)
            _collect_heart_key_item_evidence(
                conn,
                travelers=travelers,
                item_entities=items,
                hk_cid=hk_cid,
                facts_lines=facts_lines,
                urls=urls,
                matched_cids=matched_cids,
            )
            if travelers and len(facts_lines) == before_count and any(w in q for w in ("文本", "风味", "描述")):
                tnames = "、".join(str(t["canonical_name"]) for t in travelers)
                notes.append(f"资料库暂未收录 {tnames} 的心钥道具风味正文。")
        if prep.asks_talent and travelers:
            for tr in travelers:
                teid = int(tr["entity_id"])
                tcname = str(tr["canonical_name"])
                if prep.talent_ordinals is not None:
                    ph = ", ".join("?" * len(prep.talent_ordinals))
                    trows = conn.execute(
                        "SELECT ordinal, value_text, extra_json, content_id FROM fact "
                        f"WHERE entity_id=? AND field_key='skill.talent' AND ordinal IN ({ph}) ORDER BY ordinal",
                        (teid, *prep.talent_ordinals),
                    ).fetchall()
                else:
                    trows = conn.execute(
                        "SELECT ordinal, value_text, extra_json, content_id FROM fact "
                        "WHERE entity_id=? AND field_key='skill.talent' ORDER BY ordinal",
                        (teid,),
                    ).fetchall()
                for tr_row in trows:
                    ex = json.loads(tr_row["extra_json"]) if tr_row["extra_json"] else {}
                    tname = ex.get("name") or ""
                    u = _url_for_cid(conn, tr_row["content_id"])
                    if u:
                        urls.append(u)
                    if tr_row["content_id"] is not None and int(tr_row["content_id"]) not in matched_cids:
                        matched_cids.append(int(tr_row["content_id"]))
                    facts_lines.append(
                        f"- {tcname} 第{tr_row['ordinal']}天赋"
                        + (f"「{tname}」" if tname else "")
                        + f"：{tr_row['value_text']}"
                        + (f"（{u}）" if u else "")
                    )
                if not trows:
                    notes.append(f"{tcname} 暂未收录对应天赋/星魂数据")

    # 3) 心链系统与 HeartLibrary 边界（Q02 / Q18）
    if prep.asks_heart_link or prep.asks_heart_library:
        facts_lines.append(f"- 心链系统与 HeartLibrary 边界（{hl_ev}）：{hl_note}")
        hl_art = conn.execute("SELECT title, source_url FROM article WHERE content_id=?", (hl_cid,)).fetchone()
        if hl_art:
            if hl_cid not in matched_cids:
                matched_cids.append(hl_cid)
            if hl_art["source_url"]:
                urls.append(str(hl_art["source_url"]))
            ext_links = conn.execute(
                "SELECT anchor_text, url FROM link_ref WHERE content_id=? AND link_kind='external' ORDER BY link_id LIMIT 4",
                (hl_cid,),
            ).fetchall()
            link_parts = [str(hl_art["source_url"])] if hl_art["source_url"] else []
            for lk in ext_links:
                if lk["url"]:
                    urls.append(str(lk["url"]))
                    link_parts.append(f"{lk['anchor_text'] or '直达链接'}：{lk['url']}")
            facts_lines.append(
                "- 第三方心链对话档案 HeartLibrary（仅用于查阅/导出过往对话记录，不能替代游戏内送礼、邀约或好感互动操作）："
                + " ｜ ".join(link_parts)
            )

    if not subjects:
        if prep.asks_heart_key and (prep.asks_heart_link or prep.asks_heart_library):
            subj_label = "心钥与心链（HeartLibrary）"
        elif prep.asks_heart_key:
            subj_label = str(hk_topic.get("title") or "心钥机制与文本")
        else:
            subj_label = str(hl_topic.get("title") or "心链系统与 HeartLibrary")
    else:
        subj_label = " / ".join(dict.fromkeys(subjects))

    return _build_report(
        status="ok" if facts_lines else "not_found",
        subject=subj_label,
        facts_lines=facts_lines,
        urls=urls,
        excerpts=[],
        notes=notes,
        last_verified=last_verified,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
        matched_cids=matched_cids,
    )


def _external_tool_report(
    conn: sqlite3.Connection,
    cid: int,
    label: str,
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
) -> Optional[QueryReport]:
    ar = conn.execute("SELECT title, source_url FROM article WHERE content_id=?", (cid,)).fetchone()
    if not ar:
        return None
    links = conn.execute(
        "SELECT anchor_text, url FROM link_ref WHERE content_id=? AND link_kind='external' ORDER BY link_id",
        (cid,),
    ).fetchall()
    lines = [f"- GameKee 页面（{ar['title']}）：{ar['source_url']}"]
    urls = [ar["source_url"]]
    for lk in links[:6]:
        lines.append(f"- {lk['anchor_text'] or '直达链接'}：{lk['url']}")
        urls.append(lk["url"])
    return _build_report(
        status="ok",
        subject=label,
        facts_lines=lines,
        urls=urls,
        excerpts=[],
        notes=["仅提供外部公开参考链接"],
        last_verified=last_verified,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
        matched_cids=[cid],
    )


# ---------------------------------------------------------------- 实体解析与容错（A8 多跨度与嵌套保留）


def _norm_with_char_map(text: str) -> Tuple[str, List[Tuple[int, int]]]:
    """将原串做 NFKC + 去空白 + casefold，同时保留每个归一化字符在原串的 `[start, end)`。"""
    norm_chars: List[str] = []
    char_ranges: List[Tuple[int, int]] = []
    for idx, ch in enumerate(text):
        nk = unicodedata.normalize("NFKC", ch)
        for sub in nk:
            if sub.isspace():
                continue
            norm_chars.append(sub.casefold())
            char_ranges.append((idx, idx + 1))
    return "".join(norm_chars), char_ranges


def _overlaps_span(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and b_start < a_end


def _filter_span_items(
    items: Sequence[Dict[str, Any]],
    q_norm: str,
    *,
    playable_or_pool: bool,
    asks_effect: bool,
    prelim_fields: Sequence[str],
    npc_to_traveler: Mapping[int, int],
) -> List[Dict[str, Any]]:
    """在同一跨度内做正式图鉴筛选与同类型默认消歧，保留不同类型合法多候选。"""
    hits = list(items)
    if len(hits) > 1:
        formal = [h for h in hits if h["kind"] in _FORMAL_ENTITY_KINDS]
        if formal:
            hits = formal

    if len(hits) > 1 and not any(h["content_id"] in (700279, 728992) for h in hits):
        bases = [h for h in hits if "(" not in h["canonical_name"] and "（" not in h["canonical_name"]]
        if len(bases) == 1 and not any(k in q_norm for k in ("新春", "盛夏", "圣夜", "源初", "男", "女")):
            same_kind_bases = [b for b in bases if any(h["kind"] == b["kind"] and h is not b for h in hits)]
            if same_kind_bases:
                hits = same_kind_bases

    # 同跨度「秘纹 vs 怪物」消歧
    if len(hits) > 1:
        wants_sigil = asks_effect or any(fk.startswith("sigil.") for fk in prelim_fields)
        if wants_sigil:
            sigils = [h for h in hits if h["kind"] == "sigil"]
            if sigils:
                hits = sigils
        elif prelim_fields and all(fk.startswith("monster.") for fk in prelim_fields):
            monsters = [h for h in hits if h["kind"] == "monster"]
            if monsters:
                hits = monsters

    # 同跨度兼有 NPC 与已实装旅人形态时按意图取舍
    if len(hits) > 1 and npc_to_traveler:
        npc_cids = {h["content_id"] for h in hits if h["kind"] == "npc" and h.get("content_id") in npc_to_traveler}
        if npc_cids:
            linked_tr_cids = {npc_to_traveler[nc] for nc in npc_cids}
            if playable_or_pool:
                kept = [h for h in hits if h.get("content_id") not in npc_cids]
                if kept:
                    hits = kept
            elif not any(k in q_norm for k in ("盛夏", "新春", "圣夜", "源初")):
                kept = [h for h in hits if h.get("content_id") not in linked_tr_cids]
                if kept:
                    hits = kept

    return hits


def _resolve_entity_spans(
    conn: sqlite3.Connection,
    query: str,
    *,
    conn_cfg: Dict[str, Any],
    user_aliases: Optional[Mapping[str, str]] = None,
    note_spans: Sequence[Tuple[int, int]] = (),
    url_spans: Sequence[Tuple[int, int]] = (),
    extra_blocked_spans: Sequence[Tuple[int, int]] = (),
    playable_or_pool: bool = False,
    asks_effect: bool = False,
    prelim_fields: Sequence[str] = (),
) -> Tuple[List[EntitySpan], List[Dict[str, Any]], List[str]]:
    """A8 多位置实体 + 嵌套实体 + glossary 实体别名统一解析。"""
    window = query[:_ENTITY_PROBE_MAX_CHARS]
    q_norm, char_map = _norm_with_char_map(window)
    if not q_norm:
        return [], [], []

    gen = _runtime_generation(conn)
    by_alias_global = gen.by_alias_global
    by_alias_role_default = gen.by_alias_role_default

    npc_to_traveler: Dict[int, int] = {}
    for rel in conn_cfg.get("npc_traveler_links") or []:
        if isinstance(rel, dict) and rel.get("npc_content_id") and rel.get("traveler_content_id"):
            npc_to_traveler[int(rel["npc_content_id"])] = int(rel["traveler_content_id"])

    # 收集全句所有位置的候选命中：(length, is_role_default, ns, ne, orig_s, orig_e, items)
    raw_matches: List[Tuple[int, int, int, int, int, int, Tuple[Dict[str, Any], ...], str]] = []

    for is_role, index, lengths in (
        (0, by_alias_global, gen.global_lengths),
        (1, by_alias_role_default, gen.role_lengths),
    ):
        for length in lengths:
            if length > len(q_norm):
                continue
            for ns in range(0, len(q_norm) - length + 1):
                ne = ns + length
                items = index.get(q_norm[ns:ne])
                if not items:
                    continue
                orig_s = char_map[ns][0]
                orig_e = char_map[ne - 1][1]
                raw_matches.append((length, is_role, ns, ne, orig_s, orig_e, items, "alias"))

    # 用户定制别名映射到原串对应区间
    aliases = user_aliases if user_aliases is not None else {}
    for alias, official in aliases.items():
        an = norm_key(alias)
        on = norm_key(official)
        if not an or not on or len(an) > len(q_norm):
            continue
        target_items = by_alias_global.get(on) or by_alias_role_default.get(on)
        if not target_items:
            continue
        start_pos = 0
        while True:
            ns = q_norm.find(an, start_pos)
            if ns < 0:
                break
            ne = ns + len(an)
            orig_s = char_map[ns][0]
            orig_e = char_map[ne - 1][1]
            raw_matches.append((len(an), 0, ns, ne, orig_s, orig_e, target_items, "user_alias"))
            start_pos = ns + 1

    # 最长优先；同长度按意图优先（如询问秘纹/特效时 `sigil` 优先于同长 `collection`，避免「诺瓦涂鸦彩虹的特效」被「诺瓦涂鸦」截断），
    # 再按 global 优先于 role_default、左到右排序。
    wants_sigil_priority = bool(
        asks_effect
        or note_spans
        or any(fk.startswith(("sigil.", "stat.")) for fk in prelim_fields)
    )

    def _match_sort_key(m: Tuple[int, int, int, int, int, int, Tuple[Dict[str, Any], ...], str]) -> Tuple[int, int, int, int, int]:
        length, is_role, ns, ne, _os, _oe, items, _orig = m
        has_sigil = any(it["kind"] == "sigil" for it in items)
        sigil_rank = 0 if (wants_sigil_priority and has_sigil) else 1
        return (-length, sigil_rank, is_role, ns, ne)

    raw_matches.sort(key=_match_sort_key)

    # 不可被实体跨度吞并的保护跨度（URL / 卡池子句）；音符跨度如「水之音」与同名实体分离
    url_blocked = [*url_spans, *extra_blocked_spans]
    note_blocked = list(note_spans)

    accepted_regions: List[Tuple[int, int, int, int, List[Dict[str, Any]], str, bool]] = []
    # 每一项: (ns, ne, orig_s, orig_e, filtered_items, origin, explicit)

    for length, _is_role, ns, ne, orig_s, orig_e, items, origin in raw_matches:
        if any(_overlaps_span(orig_s, orig_e, us, ue) for us, ue in url_blocked):
            continue
        if any(_overlaps_span(orig_s, orig_e, nts, nte) for nts, nte in note_blocked):
            continue
        filtered = _filter_span_items(
            items,
            q_norm,
            playable_or_pool=playable_or_pool,
            asks_effect=asks_effect,
            prelim_fields=prelim_fields,
            npc_to_traveler=npc_to_traveler,
        )
        if not filtered:
            continue

        overlapping = [
            reg for reg in accepted_regions if _overlaps_span(ns, ne, reg[0], reg[1])
        ]
        if not overlapping:
            accepted_regions.append((ns, ne, orig_s, orig_e, filtered, origin, True))
            continue

        # 同 span 完全相等（例如不同 origin / user_alias）：合并不同实体
        if len(overlapping) == 1 and overlapping[0][0] == ns and overlapping[0][1] == ne:
            existing = overlapping[0][4]
            existing_eids = {e["entity_id"] for e in existing}
            for it in filtered:
                if it["entity_id"] not in existing_eids:
                    existing.append(it)
                    existing_eids.add(it["entity_id"])
            continue

        # 嵌套规则（C5）：允许外层为 `item` 跨度时保留内嵌 `traveler` 实体（如「乙叶的心钥」→「乙叶」），
        # 但绝不保留同类型或非道具内部的误截短词（如「魔王酱小剧场」不保留「魔王酱」、「薇洛(盛夏)」不保留「薇洛」）。
        if len(overlapping) == 1 and overlapping[0][0] <= ns and ne <= overlapping[0][1]:
            outer_items = overlapping[0][4]
            if any(it["kind"] == "item" for it in outer_items):
                nested_travelers = [it for it in filtered if it["kind"] == "traveler"]
                if nested_travelers:
                    accepted_regions.append((ns, ne, orig_s, orig_e, nested_travelers, "nested_in_item", True))

    # 构造有序 EntitySpan 列表
    spans: List[EntitySpan] = []
    for _ns, _ne, orig_s, orig_e, items, origin, explicit in sorted(
        accepted_regions, key=lambda r: (r[2], r[3])
    ):
        matched_txt = window[orig_s:orig_e]
        for it in items:
            spans.append(
                EntitySpan(
                    start=orig_s,
                    end=orig_e,
                    entity_id=int(it["entity_id"]),
                    content_id=int(it["content_id"]) if it.get("content_id") is not None else None,
                    kind=str(it["kind"]),
                    explicit=explicit,
                    canonical_name=str(it["canonical_name"]),
                    entry_id=int(it["entry_id"]) if it.get("entry_id") is not None else None,
                    origin=str(it.get("origin") or origin),
                    scope=str(it.get("scope") or "global"),
                    matched_text=matched_txt,
                )
            )

    # 同族并列特例（R4：裸称「尘沙」并列原版尘沙与尘沙(源初)）
    for group in conn_cfg.get("sibling_groups") or []:
        if not isinstance(group, dict):
            continue
        trigger_cid = group.get("trigger_content_id")
        member_cids = [int(c) for c in (group.get("member_content_ids") or [])]
        if trigger_cid is None or not member_cids:
            continue
        trigger_span = next((sp for sp in spans if sp.content_id == int(trigger_cid)), None)
        if trigger_span is None:
            continue
        excludes = [str(k) for k in (group.get("exclude_if_keywords") or [])]
        if any(k in q_norm for k in excludes):
            continue
        for member_cid in member_cids:
            if member_cid == int(trigger_cid) or any(sp.content_id == member_cid for sp in spans):
                continue
            member_row = conn.execute(
                "SELECT entity_id, kind, canonical_name, content_id, entry_id FROM entity WHERE content_id=?",
                (member_cid,),
            ).fetchone()
            if not member_row:
                continue
            spans.append(
                EntitySpan(
                    start=trigger_span.start,
                    end=trigger_span.end,
                    entity_id=int(member_row["entity_id"]),
                    content_id=int(member_row["content_id"]),
                    kind=str(member_row["kind"]),
                    explicit=trigger_span.explicit,
                    canonical_name=str(member_row["canonical_name"]),
                    entry_id=int(member_row["entry_id"]) if member_row["entry_id"] is not None else None,
                    origin="sibling_expand",
                    scope="global",
                    matched_text=trigger_span.matched_text,
                )
            )

    # 心钥道具名 -> 旅人实体回指（若库中仅收录「X的心钥」或旅人未重复在文本出现时补齐）
    for sp in list(spans):
        if sp.kind == "item" and sp.canonical_name.endswith("的心钥"):
            owner_name = sp.canonical_name[:-3].strip()
            if owner_name and not any(
                s.kind == "traveler" and norm_key(s.canonical_name) == norm_key(owner_name)
                for s in spans
            ):
                tr_row = conn.execute(
                    "SELECT entity_id, kind, canonical_name, content_id, entry_id FROM entity "
                    "WHERE kind='traveler' AND canonical_name=?",
                    (owner_name,),
                ).fetchone()
                if tr_row is not None:
                    spans.append(
                        EntitySpan(
                            start=sp.start,
                            end=sp.end,
                            entity_id=int(tr_row["entity_id"]),
                            content_id=int(tr_row["content_id"]) if tr_row["content_id"] is not None else None,
                            kind=str(tr_row["kind"]),
                            explicit=False,
                            canonical_name=str(tr_row["canonical_name"]),
                            entry_id=int(tr_row["entry_id"]) if tr_row["entry_id"] is not None else None,
                            origin="heart_key_owner",
                            scope="global",
                            matched_text=sp.matched_text,
                        )
                    )

    # npc_traveler_links（薇洛 NPC 715279 -> 薇洛(盛夏) 713800）：
    # 仅在可玩角色/卡池意图下切换至实装旅人形态；仅问 NPC 剧情/立绘时保留原 NPC 身份。
    explicit_npc = "npc" in q_norm or "卫星图鉴" in q_norm
    if playable_or_pool and npc_to_traveler and not explicit_npc:
        updated_spans: List[EntitySpan] = []
        for sp in spans:
            if sp.kind == "npc" and sp.content_id in npc_to_traveler:
                target_cid = npc_to_traveler[sp.content_id]
                tr_row = conn.execute(
                    "SELECT entity_id, kind, canonical_name, content_id, entry_id FROM entity "
                    "WHERE content_id=? AND kind='traveler'",
                    (target_cid,),
                ).fetchone()
                if tr_row is not None:
                    updated_spans.append(
                        EntitySpan(
                            start=sp.start,
                            end=sp.end,
                            entity_id=int(tr_row["entity_id"]),
                            content_id=int(tr_row["content_id"]),
                            kind=str(tr_row["kind"]),
                            explicit=sp.explicit,
                            canonical_name=str(tr_row["canonical_name"]),
                            entry_id=int(tr_row["entry_id"]) if tr_row["entry_id"] is not None else None,
                            origin="npc_traveler_link",
                            scope="global",
                            matched_text=sp.matched_text,
                        )
                    )
                    continue
            updated_spans.append(sp)
        spans = updated_spans

    # C5 glossary 实体别名解析（如游戏语境「原石」→「星之砂」、「体力/理智」→「干劲」），
    # 严守保护跨度（「体力之音」「后台旧帽」不被破坏），也不在「回多少体力」类用量问句里污染已有道具主体。
    glossary_notes: List[str] = []
    entity_protected: List[Tuple[int, int]] = [
        *url_blocked,
        *note_blocked,
        *((sp.start, sp.end) for sp in spans if sp.end > sp.start),
    ]
    g_matches = what_cards.match_glossary_terms(
        window,
        conn_cfg,
        protected_spans=entity_protected,
        include_analogy=False,
    )
    has_existing_item = any(sp.kind == "item" for sp in spans)
    for gm in g_matches:
        entity_targets = [t for t in gm.entry.targets if t.kind == "entity"]
        if not entity_targets:
            continue
        left_ctx = window[max(0, gm.start - 6):gm.start]
        if has_existing_item and any(w in left_ctx for w in ("多少", "一点", "回复", "恢复", "回", "加", "消耗", "点")):
            continue
        for tgt in entity_targets:
            kinds_filter = list(gm.entry.kinds) if gm.entry.kinds else []
            if kinds_filter:
                ph = ",".join("?" for _ in kinds_filter)
                erow = conn.execute(
                    f"SELECT entity_id, kind, canonical_name, content_id, entry_id FROM entity "
                    f"WHERE canonical_name=? AND kind IN ({ph}) ORDER BY entity_id LIMIT 1",
                    (tgt.value, *kinds_filter),
                ).fetchone()
            else:
                erow = conn.execute(
                    "SELECT entity_id, kind, canonical_name, content_id, entry_id FROM entity "
                    "WHERE canonical_name=? ORDER BY entity_id LIMIT 1",
                    (tgt.value,),
                ).fetchone()
            if erow is None:
                continue
            eid_int = int(erow["entity_id"])
            if any(s.entity_id == eid_int for s in spans):
                continue
            spans.append(
                EntitySpan(
                    start=gm.start,
                    end=gm.end,
                    entity_id=eid_int,
                    content_id=int(erow["content_id"]) if erow["content_id"] is not None else None,
                    kind=str(erow["kind"]),
                    explicit=True,
                    canonical_name=str(erow["canonical_name"]),
                    entry_id=int(erow["entry_id"]) if erow["entry_id"] is not None else None,
                    origin="glossary_entity",
                    scope="global",
                    matched_text=gm.matched_text,
                )
            )
            glossary_notes.append(f"「{gm.matched_text}」在本游戏语境下对应「{erow['canonical_name']}」")

    # 同实体跨位置去重并保持有序
    dedup_spans: List[EntitySpan] = []
    seen_eids: Set[int] = set()
    for sp in sorted(spans, key=lambda s: (s.start, s.end, not s.explicit, s.entity_id)):
        if sp.entity_id in seen_eids:
            continue
        seen_eids.add(sp.entity_id)
        dedup_spans.append(sp)

    if dedup_spans:
        return dedup_spans, [], list(dict.fromkeys(glossary_notes))

    # 容错纠错（rapidfuzz + pypinyin）
    probe_text = norm_key(_STRIP_FOR_PROBE_RE.sub("", query))
    if not probe_text or len(probe_text) < 2:
        return [], [], []
    fuzzy = _fuzzy_pinyin_candidates(probe_text, gen.fuzzy_pool)
    return [], fuzzy, []


def _resolve_entities(
    conn: sqlite3.Connection,
    query: str,
    *,
    conn_cfg: Dict[str, Any],
    user_aliases: Optional[Dict[str, str]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """兼容旧调用面：委托 `_resolve_entity_spans` 返回 `(entities, fuzzy_cands)`。"""
    note_spans = [(s, e) for s, e, _n, _lv in what_query.parse_sigil_note_spans(query).spans]
    url_spans = [(m.start(), m.end()) for m in _URL_STRIP_RE.finditer(query)]
    spans, fuzzy, _notes = _resolve_entity_spans(
        conn,
        query,
        conn_cfg=conn_cfg,
        user_aliases=user_aliases,
        note_spans=note_spans,
        url_spans=url_spans,
    )
    return [sp.as_entity_dict() for sp in spans], fuzzy


def _fuzzy_pinyin_candidates(
    probe: str,
    fuzzy_pool: Sequence[Tuple[str, str, Tuple[Dict[str, Any], ...]]],
) -> List[Dict[str, Any]]:
    """在预计算候选池里按字面/拼音相似度挑最多 5 个正式实体（只读扫描，绝不改池）。

    同一实体可能挂在多个别名上（如「科洛妮丝」与「春科」）：先按 `entity_id` 聚合其
    在全部命中别名中的最高分，再按 `(-score, entity_id)` 排序。这样结果只取决于
    「实体 + 别名集合」，与别名的插入/遍历顺序无关。
    """
    from pypinyin import lazy_pinyin
    from rapidfuzz import fuzz

    probe_py = "".join(lazy_pinyin(probe))
    best_by_eid: Dict[int, float] = {}
    item_by_eid: Dict[int, Dict[str, Any]] = {}

    for alias_norm, cand_py, items in fuzzy_pool:
        if abs(len(alias_norm) - len(probe)) > _FUZZY_LEN_DELTA:
            continue
        char_score = fuzz.ratio(probe, alias_norm)
        py_score = fuzz.ratio(probe_py, cand_py) if (probe_py and cand_py) else 0.0
        best = max(char_score, py_score * 0.95)
        if py_score < 82 and char_score < 60:
            continue
        for item in items:
            eid = int(item["entity_id"])
            if eid not in best_by_eid or best > best_by_eid[eid]:
                best_by_eid[eid] = best
                item_by_eid[eid] = item

    ranked = sorted(best_by_eid.items(), key=lambda kv: (-kv[1], kv[0]))
    return [item_by_eid[eid] for eid, _score in ranked[:5]]


# ---------------------------------------------------------------- 实体结构化查询


def _detect_talent_ordinals(query: str) -> Optional[List[int]]:
    """查询里点名的天赋序号集合；未点名返回 None（调用方按"全部"处理）。

    必须返回集合而不是单个序号：`1命到5命` / `1-5命` 这类区间要展开成
    完整范围，`1命和3命` / `第2和第6天赋` 这类并列也要两段都给。
    """
    ords: Set[int] = set()
    for match in _TALENT_ORD_RANGE_RE.finditer(query):
        start = _parse_cn_or_int(match.group(1))
        end = _parse_cn_or_int(match.group(2))
        if start is None or end is None:
            continue
        if start > end:
            start, end = end, start
        ords.update(range(start, end + 1))
    for match in _TALENT_COORD_RE.finditer(query):
        for tok_match in _CN_OR_INT_TOKEN_RE.finditer(match.group(0)):
            value = _parse_cn_or_int(tok_match.group(0))
            if value is not None:
                ords.add(value)
    for match in _TALENT_ORD_RE.finditer(query):
        value = _parse_cn_or_int(match.group(1) or match.group(2))
        if value is not None:
            ords.add(value)
    return sorted(ords) if ords else None


def _format_sigil_effect_text(text: str) -> str:
    """在展示层为无分隔拼接的「激活条件」与各音符等级之间补全可读分隔符。"""
    cleaned = re.sub(r"(?<=\S)(激活条件\s*[:：])", r" \1", str(text or ""))
    return re.sub(r"(≥\s*Lv\.\s*\d+)(?=[\u4e00-\u9fffA-Za-z])", r"\1、", cleaned)


def _append_sigil_effect_lines(
    conn: sqlite3.Connection,
    *,
    sigil_entity_id: int,
    sigil_cid: int,
    prefix: str,
    facts_lines: List[str],
    notes: List[str],
) -> None:
    """展开秘纹的主位/辅位效果（带技能名），并在存在升级页签时注明初始等级口径。"""
    seff = conn.execute(
        "SELECT field_key, ordinal, value_text, extra_json FROM fact "
        "WHERE entity_id=? AND field_key IN ('sigil.main_effect','sigil.sub_effect') "
        "ORDER BY field_key, ordinal",
        (sigil_entity_id,),
    ).fetchall()
    for ef in seff:
        ex = json.loads(ef["extra_json"]) if ef["extra_json"] else {}
        sname = str(ex.get("name") or "").strip()
        elbl = "主位效果" if ef["field_key"] == "sigil.main_effect" else "辅位效果"
        title_part = f"《{sname}》" if sname else ""
        facts_lines.append(
            f"{prefix}{elbl}{ef['ordinal']}{title_part}：{_format_sigil_effect_text(ef['value_text'])}"
        )
    if seff:
        has_more = conn.execute(
            "SELECT 1 FROM chunk WHERE content_id=? AND block_kind='skill-more-info' LIMIT 1",
            (sigil_cid,),
        ).fetchone()
        if has_more:
            more_note = "以上秘纹效果为Wiki默认初始等级数值；各升级等级数值见出处链接原页"
            if more_note not in notes:
                notes.append(more_note)


def _potential_meta_tag(extra: Mapping[str, Any]) -> str:
    parts: List[str] = []
    tag = str(extra.get("tag") or "").strip()
    slot = str(extra.get("effect") or extra.get("slot") or "").strip()
    build = str(extra.get("build") or "").strip()
    if tag:
        parts.append(tag)
    if slot:
        parts.append(slot)
    if build:
        parts.append(build)
    return f"（{' / '.join(parts)}）" if parts else ""


def _append_fact_rows_by_axis(
    conn: sqlite3.Connection,
    *,
    rows: Sequence[sqlite3.Row],
    field_key: str,
    cname: str,
    entity_id: int,
    wanted_levels: Sequence[int],
    want_max: bool,
    note_levels: Dict[str, int],
    facts_lines: List[str],
    urls: List[str],
    notes: List[str],
    potential_order_note: str = "",
) -> None:
    """按字段的等级轴投影事实行：与 `what_query.decide_levels` 同一套裁定。

    两条链因此同档同值：显式档位缺失不换邻档，缺省档按字段轴取，潜能才允许向下取档。
    """
    axis = what_query.axis_for_field(field_key)
    groups: Dict[str, List[sqlite3.Row]] = {}
    for row in rows:
        groups.setdefault(what_query.qualifier_group(row["qualifier"]), []).append(row)

    for group, group_rows in groups.items():
        extra: Dict[str, Any] = {}
        raw_extra = group_rows[0]["extra_json"]
        if raw_extra:
            try:
                extra = json.loads(raw_extra)
            except (json.JSONDecodeError, TypeError):
                extra = {}
        bucket = sorted(
            {
                level
                for level in (what_query.qualifier_level(row["qualifier"]) for row in group_rows)
                if level is not None
            }
        )
        gates = {}
        for row in group_rows:
            row_level = what_query.qualifier_level(row["qualifier"])
            if row_level is None:
                continue
            row_extra_raw = row["extra_json"]
            row_extra = json.loads(row_extra_raw) if row_extra_raw else {}
            gates[row_level] = what_query.gate_text(row_extra if isinstance(row_extra, dict) else {})
        decision = what_query.decide_levels(
            axis,
            bucket,
            explicit=wanted_levels,
            potential_kind=what_query.potential_kind_of(extra),
            tier_count=extra.get("tier_count") if isinstance(extra.get("tier_count"), int) else None,
            want_max=want_max and not wanted_levels,
            note_levels=note_levels,
            gates=gates,
        )
        if decision.note:
            notes.append(f"{cname} {_FIELD_DISPLAY_LABELS.get(field_key, field_key)}：{decision.note}")
        if decision.missing:
            notes.append(
                f"{cname} 没有 {what_query.levels_text(decision.missing)} 档（不换邻档；"
                f"可查 {what_query.levels_text(bucket)}）"
            )
        if decision.levels == (None,):
            picked = group_rows[:1] if axis == what_query.AXIS_POTENTIAL else group_rows
        else:
            picked = [
                row
                for row in group_rows
                if what_query.qualifier_level(row["qualifier"]) in decision.levels
            ]
            if not picked:
                # 裁定已给出理由（未激活/该档不在本页）时不再补一句「这些档位没有数据」：
                # 那是把有解释的空结果说成取数失败。
                if not decision.note:
                    notes.append(
                        f"{cname} 的 {field_key} 在这些档位没有数据（可用 "
                        f"{what_query.levels_text(bucket)}）"
                    )
                continue
        for row in picked:
            row_extra = extra if row is group_rows[0] else {}
            if not row_extra and row["extra_json"]:
                try:
                    row_extra = json.loads(row["extra_json"])
                except (json.JSONDecodeError, TypeError):
                    row_extra = {}
            label = row_extra.get("label") or _FIELD_DISPLAY_LABELS.get(field_key) or field_key
            level = what_query.qualifier_level(row["qualifier"])
            prefix = f"{cname} Lv.{level} {label}" if level is not None else f"{cname} {label}"
            if field_key.startswith("traveler.ability."):
                ability_name = str(row_extra.get("ability_name") or "").strip()
                if ability_name:
                    prefix = f"{prefix}「{ability_name}」"
            elif field_key == "traveler.potential":
                potential_name = str(row_extra.get("name") or "").strip()
                meta_tag = _potential_meta_tag(row_extra)
                if potential_name:
                    prefix = f"{cname} {label}「{potential_name}」{meta_tag}"
                elif meta_tag:
                    prefix = f"{prefix}{meta_tag}"
                if potential_order_note:
                    prefix = f"{prefix}（{potential_order_note}）"
            gate = what_query.gate_text(row_extra)
            line = f"- {prefix}：{row['value_text']}"
            if gate:
                line += f"（音符门槛：{gate}）"
            u = _url_for_cid(conn, row["content_id"])
            urls.append(u)
            facts_lines.append(f"{line}（{u}）")


def _append_sigil_lookup_lines(
    conn: sqlite3.Connection,
    lookup: what_query.SigilLookup,
    *,
    prefix: str,
    facts_lines: List[str],
    urls: List[str],
    notes: List[str],
    cids: Optional[List[int]] = None,
) -> bool:
    """将 C2 `SigilLookup` 格式化为自然链输出行，返回是否出现音符输入矛盾。"""
    has_conflict = False
    for item in lookup.items:
        if item.content_id is not None and cids is not None and item.content_id not in cids:
            cids.append(item.content_id)
        item_url = item.source_url or (_url_for_cid(conn, item.content_id) if item.content_id is not None else "")
        if item_url:
            urls.append(item_url)
        url_suffix = f"（{item_url}）" if item_url else ""

        if item.status != "ok":
            if item.diagnosis == "conflict":
                has_conflict = True
            if item.reason:
                notes.append(item.reason)
            continue

        title_part = f"《{item.effect_name}》" if item.effect_name else ""
        lv_part = f"Lv.{item.level} " if item.level is not None else ""

        if item.field_key == what_sigil_contract.FIELD_MAIN_EFFECT:
            facts_lines.append(f"- {prefix}{lv_part}主位效果{title_part}：{item.text}{url_suffix}")
        elif item.field_key == what_sigil_contract.FIELD_SUB_EFFECT:
            facts_lines.append(f"- {prefix}{lv_part}辅位效果{title_part}：{item.text}{url_suffix}")
        elif item.field_key == what_sigil_contract.FIELD_SECONDARY_EFFECT:
            cond_text = what_query.format_sigil_conditions(item.conditions)
            if item.diagnosis == "overview":
                cond_part = (
                    f"（激活条件：{cond_text}；仅展示该档效果与门槛，未提供音符，未作激活判定）"
                    if cond_text
                    else ""
                )
                facts_lines.append(
                    f"- {prefix}{lv_part}协奏效果{title_part}：{item.text}{cond_part}{url_suffix}"
                )
            elif item.diagnosis == "active":
                cond_part = f"（激活条件：{cond_text}）" if cond_text else ""
                facts_lines.append(
                    f"- {prefix}{lv_part}协奏效果{title_part}（已满足激活条件）：{item.text}{cond_part}{url_suffix}"
                )
            elif item.diagnosis == "confirmed_lower_bound":
                miss_str = "、".join(item.missing_notes)
                next_cond = what_query.format_sigil_conditions(item.next_conditions)
                facts_lines.append(
                    f"- {prefix}{lv_part}协奏效果{title_part}（已确认下限，至少可激活 Lv.{item.level}）："
                    f"{item.text}（Lv.{item.level} 条件：{cond_text}；因缺少 {miss_str}，"
                    f"暂无法判定能否开启更高档 Lv.{item.next_level}，Lv.{item.next_level} 门槛：{next_cond}）"
                    f"{url_suffix}"
                )
            elif item.diagnosis == "inactive":
                unmet_str = what_query.format_sigil_conditions(item.unmet_conditions)
                facts_lines.append(
                    f"- {prefix}{lv_part}协奏效果{title_part}（所报音符未满足该档门槛，未达标：{unmet_str}）："
                    f"{item.text}（该档完整门槛：{cond_text}）{url_suffix}"
                )
            elif item.diagnosis == "unknown":
                if item.missing_notes:
                    miss_str = "、".join(item.missing_notes)
                    facts_lines.append(
                        f"- {prefix}{lv_part}协奏效果{title_part}（激活状态未知，缺少音符：{miss_str}）："
                        f"{item.text}（该档完整门槛：{cond_text}）{url_suffix}"
                    )
                else:
                    reason_str = item.reason or "激活条件缺失或结构无效，拒绝确认"
                    cond_part = f"（已解析门槛：{cond_text}）" if cond_text else ""
                    facts_lines.append(
                        f"- {prefix}{lv_part}协奏效果{title_part}（激活状态未知，{reason_str}）："
                        f"{item.text}{cond_part}{url_suffix}"
                    )
            else:
                has_conflict = True
                conf_str = "、".join(item.conflicts)
                facts_lines.append(
                    f"- {prefix}{lv_part}协奏效果{title_part}（音符 {conf_str} 输入矛盾，未作激活判定）："
                    f"{item.text}（该档完整门槛：{cond_text}）{url_suffix}"
                )
        else:
            lbl = item.effect_name or _FIELD_DISPLAY_LABELS.get(item.field_key, item.field_key)
            facts_lines.append(f"- {prefix}{lv_part}{lbl}：{item.text}{url_suffix}")
    for lnote in lookup.notes:
        if lnote and lnote not in notes:
            notes.append(lnote)
    return has_conflict


def _select_entity_potentials(
    rows: Sequence[sqlite3.Row],
    *,
    query: str,
    prep: Optional[PreparedQuery],
) -> Tuple[List[sqlite3.Row], str, bool]:
    """根据潜能筛选条件（名称/类别/流派/槽位/图鉴序）调用 WP8 `select_potential_rows` 过滤行。

    返回 `(selected_rows, order_note, ordinal_failed)`。
    """
    pot_ord = prep.potential_ordinal if prep is not None else _detect_potential_ordinal(query)
    if prep is not None:
        pot_kinds = list(prep.potential_kinds)
        pot_slots = list(prep.potential_slots)
    else:
        k_t, s_t, _ = _detect_potential_filters(query)
        pot_kinds = list(k_t)
        pot_slots = list(s_t)

    q_norm = norm_key(query)
    candidate_names: List[str] = []
    candidate_builds: List[str] = []
    row_dicts: List[Dict[str, Any]] = []
    for idx, row in enumerate(rows):
        ex: Dict[str, Any] = {}
        if row["extra_json"]:
            try:
                parsed = json.loads(row["extra_json"])
                if isinstance(parsed, dict):
                    ex = parsed
            except (json.JSONDecodeError, TypeError):
                ex = {}
        pname = str(ex.get("name") or "").strip()
        pbuild = str(ex.get("build") or "").strip()
        if pname and norm_key(pname) in q_norm and pname not in candidate_names:
            candidate_names.append(pname)
        if pbuild and norm_key(pbuild) in q_norm and pbuild not in candidate_builds:
            candidate_builds.append(pbuild)
        d: Dict[str, Any] = {
            "_orig_idx": idx,
            "field_key": row["field_key"],
            "qualifier": row["qualifier"],
            "value_text": row["value_text"],
            "extra_json": row["extra_json"],
            "extra": ex,
            "content_id": row["content_id"],
            "ordinal": row["ordinal"],
        }
        if "source_path" in row.keys():
            d["source_path"] = row["source_path"]
        row_dicts.append(d)

    has_filter = bool(
        pot_ord is not None or pot_kinds or pot_slots or candidate_names or candidate_builds
    )
    if not has_filter:
        return list(rows), "", False

    selected_dicts = what_query.select_potential_rows(
        row_dicts,
        names=candidate_names,
        kinds=pot_kinds,
        builds=candidate_builds,
        slots=pot_slots,
        ordinal=pot_ord,
    )
    if not selected_dicts:
        if pot_ord is not None:
            return [], "", True
        return [], "", False

    picked_rows = [rows[int(sd["_orig_idx"])] for sd in selected_dicts]
    order_note = str(selected_dicts[0].get("order_note") or "")
    return picked_rows, order_note, False


def _query_structured_on_entities(
    conn: sqlite3.Connection,
    query: str,
    *,
    entities: Sequence[Dict[str, Any]],
    fields: Sequence[str],
    levels: Sequence[int],
    talent_ords: Optional[Sequence[int]],
    asks_talent: Optional[bool] = None,
    asks_cv: bool,
    asks_sigil_pair: bool,
    asks_art: bool,
    asks_effect: bool,
    conn_cfg: Optional[Dict[str, Any]] = None,
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
    prepared: Optional[PreparedQuery] = None,
) -> Optional[QueryReport]:
    facts_lines: List[str] = []
    urls: List[str] = []
    notes: List[str] = []
    cids: List[int] = []
    subjects: List[str] = []
    any_paired_sigil = False
    has_conflict = False
    has_sigil_entity = any(e["kind"] == "sigil" for e in entities)
    talent_requested = (
        asks_talent
        if asks_talent is not None
        else (
            talent_ords is not None
            or "skill.talent" in fields
            or any(w in query for w in ("天赋", "命座", "星魂"))
        )
    )
    cv_table_cid = int(((conn_cfg or {}).get("special_pages") or {}).get("cv_table_cid") or 727328)
    hk_cid = int(((conn_cfg or {}).get("special_pages") or {}).get("heart_key_cid") or 726575)
    note_input = prepared.notes if prepared is not None else what_query.parse_sigil_note_spans(query)
    stripped_query = prepared.stripped_text if prepared is not None else what_query.strip_note_levels(query)
    asks_panel = prepared.asks_panel if prepared is not None else any(w in stripped_query for w in _PANEL_HINT_WORDS)
    asks_potential = prepared.asks_potential if prepared is not None else ("潜能" in query)

    if prepared is not None and prepared.glossary_entity_notes:
        notes.extend(prepared.glossary_entity_notes)

    # 若同时命中礼物子问 + 其他结构字段（如「乙叶喜欢什么礼物，她2星魂是什么」），一并执行礼物回答
    gift_handled_here = False
    if prepared is not None and prepared.asks_gift:
        if len(prepared.clauses) >= 2:
            gift_clauses = [cl for cl in prepared.clauses if cl.asks_gift]
            gift_entities = [
                sp.as_entity_dict()
                for cl in gift_clauses
                for sp in cl.entity_spans
            ]
            gift_query_text = " ".join(cl.text for cl in gift_clauses) if gift_clauses else query
        else:
            gift_entities = list(entities)
            gift_query_text = query
        gift_ans = _build_gift_answer(conn, gift_query_text, entities=gift_entities or entities)
        if gift_ans is not None:
            gift_handled_here = True
            if len(gift_ans.parts) > 1:
                for gp in gift_ans.parts:
                    if gp.text:
                        facts_lines.append(f"- {gp.text}")
            else:
                facts_lines.append(f"- {gift_ans.text}")
            urls.extend(u for u in gift_ans.source_urls if u)
            for gc in gift_ans.candidates:
                if gc.content_id not in cids:
                    cids.append(gc.content_id)

    for ent in entities:
        eid = ent["entity_id"]
        cid = ent.get("content_id")
        cname = ent["canonical_name"]
        ekind = ent["kind"]

        ent_clauses: List[QueryClause] = []
        if prepared is not None and len(prepared.clauses) >= 2:
            ent_clauses = [
                cl for cl in prepared.clauses if any(sp.entity_id == eid for sp in cl.entity_spans)
            ]
        use_clause_scope = bool(ent_clauses) and len(ent_clauses) < len(prepared.clauses) if prepared is not None else False

        if use_clause_scope:
            ent_query = " ".join(cl.text for cl in ent_clauses)
            ent_stripped = " ".join(cl.stripped_text for cl in ent_clauses)
            ent_asks_panel = any(cl.asks_panel for cl in ent_clauses)
            ent_asks_potential = any(cl.asks_potential for cl in ent_clauses)
            ent_asks_cv = any(cl.asks_cv for cl in ent_clauses)
            ent_asks_sigil_pair = any(cl.asks_sigil_pair for cl in ent_clauses)
            ent_asks_art = any(cl.asks_art for cl in ent_clauses)
            ent_asks_effect = any(cl.asks_effect for cl in ent_clauses)
            ent_talent_requested = any(cl.asks_talent for cl in ent_clauses)
            ent_ord_list: List[int] = []
            for cl in ent_clauses:
                if cl.talent_ordinals is not None:
                    for o in cl.talent_ordinals:
                        if o not in ent_ord_list:
                            ent_ord_list.append(o)
            ent_talent_ords: Optional[List[int]] = sorted(ent_ord_list) if ent_ord_list else None
            ent_levels_list: List[int] = []
            for cl in ent_clauses:
                for lv in cl.levels:
                    if lv not in ent_levels_list:
                        ent_levels_list.append(lv)
            ent_levels: Sequence[int] = ent_levels_list
            ent_fields = []
            for cl in ent_clauses:
                for fk in cl.fields_by_kind.get(ekind, ()):
                    if fk not in ent_fields:
                        ent_fields.append(fk)
            ent_sigil_ctx_fields: List[str] = []
            for cl in ent_clauses:
                for fk in cl.fields_by_kind.get("sigil", ()):
                    if fk not in ent_sigil_ctx_fields:
                        ent_sigil_ctx_fields.append(fk)
            ent_note_input = what_query.parse_sigil_note_spans(ent_query)
            ent_item_fields_present = bool(ent_fields)
        else:
            ent_query = query
            ent_stripped = stripped_query
            ent_asks_panel = asks_panel
            ent_asks_potential = asks_potential
            ent_asks_cv = asks_cv
            ent_asks_sigil_pair = asks_sigil_pair
            ent_asks_art = asks_art
            ent_asks_effect = asks_effect
            ent_talent_requested = talent_requested
            ent_talent_ords = list(talent_ords) if talent_ords is not None else None
            ent_levels = levels
            ent_fields = (
                list(prepared.fields_by_kind.get(ekind, ()))
                if prepared is not None
                else list(fields)
            )
            ent_sigil_ctx_fields = (
                list(prepared.fields_by_kind.get("sigil", ()))
                if prepared is not None
                else list(fields)
            )
            ent_note_input = note_input
            ent_item_fields_present = bool(prepared.fields_by_kind.get("item")) if prepared is not None else False

        if (
            prepared is not None
            and ekind == "item"
            and gift_handled_here
            and not ent_item_fields_present
        ):
            # 已由礼物 bond/preference 消费该道具，不再重复当空白主体挂入
            continue

        subjects.append(cname)
        if (
            ekind == "monster" and "秘纹" in ent_query and "monster.weakness" not in ent_fields
            and (ent_asks_effect or any(fk.startswith("sigil.") for fk in ent_fields))
        ):
            notes.append(f"同名《{cname}》属于魔物，不是秘纹；暂未收录该名称的秘纹资料")
            continue
        if cid and cid not in cids:
            cids.append(cid)

        # 展开能力伞名 traveler.ability → 四槽（普攻/主控技/援护技/绝招）
        if ekind == "traveler" and "traveler.ability" in ent_fields:
            ent_fields = what_query.expand_fields(ent_fields)

        # 0) 秘纹实体：面板展开与主/协/辅三轴全部走统一 C2 `lookup_sigil`
        if ekind == "sigil":
            matched_eff_names, matched_owning_fields = what_query.match_sigil_effect_names(
                conn,
                int(eid),
                ent_stripped,
                entity_name=cname,
            )
            sigil_fields: List[str] = []
            for fk in ent_fields:
                if fk == "age":
                    notes.append("该板块未标注年龄字段；生日不能当年龄使用")
                    continue
                if fk not in what_query.GIFT_FIELDS and fk not in sigil_fields:
                    sigil_fields.append(fk)
            if ent_asks_panel and not any(fk.startswith("stat.") for fk in sigil_fields):
                panel_fks = what_query.panel_fields_for_entity(conn, int(eid), "sigil")
                if panel_fks:
                    for pfk in panel_fks:
                        if pfk not in sigil_fields:
                            sigil_fields.append(pfk)
                else:
                    sigil_fields.append("stat.attack")
            if not any(fk.startswith("sigil.") for fk in sigil_fields):
                if matched_owning_fields:
                    for ofk in matched_owning_fields:
                        if ofk not in sigil_fields:
                            sigil_fields.append(ofk)
                elif ent_asks_effect or not sigil_fields:
                    if ent_asks_effect:
                        for efk in (
                            what_sigil_contract.FIELD_MAIN_EFFECT,
                            what_sigil_contract.FIELD_SECONDARY_EFFECT,
                            what_sigil_contract.FIELD_SUB_EFFECT,
                        ):
                            if efk not in sigil_fields:
                                sigil_fields.append(efk)
                    elif ent_note_input.spans or ent_note_input.conflicts or any(
                        w in ent_stripped for w in ("激活", "能开", "几档")
                    ):
                        sigil_fields.append(what_sigil_contract.FIELD_SECONDARY_EFFECT)
                    elif any(w in ent_stripped for w in ("满叠", "满级", "最高档", "最高级", "顶档")):
                        sigil_fields.extend(
                            (
                                what_sigil_contract.FIELD_MAIN_EFFECT,
                                what_sigil_contract.FIELD_SECONDARY_EFFECT,
                                what_sigil_contract.FIELD_SUB_EFFECT,
                            )
                        )
            sigil_compare_or_identity = (
                not sigil_fields
                and (
                    (prepared is not None and (prepared.asks_heart_link or prepared.asks_heart_library) and not use_clause_scope)
                    or (use_clause_scope and any(cl.asks_heart_link or cl.asks_heart_library for cl in ent_clauses))
                    or any(w in ent_query for w in ("是什么", "是啥", "还是秘纹", "是不是秘纹", "算秘纹"))
                )
            )
            if sigil_compare_or_identity:
                u_sig = _url_for_cid(conn, cid)
                if u_sig:
                    urls.append(u_sig)
                facts_lines.append(
                    f"- 《{cname}》是星塔旅人中的 GameKee 秘纹（非角色心链约会/邀约活动）"
                    + (f"（{u_sig}）" if u_sig else "")
                )
                if not sigil_fields:
                    sigil_fields.extend(
                        (
                            what_sigil_contract.FIELD_MAIN_EFFECT,
                            what_sigil_contract.FIELD_SECONDARY_EFFECT,
                            what_sigil_contract.FIELD_SUB_EFFECT,
                        )
                    )
                if (
                    (prepared is not None and (prepared.asks_heart_link or prepared.asks_heart_library) and not use_clause_scope)
                    or (use_clause_scope and any(cl.asks_heart_link or cl.asks_heart_library for cl in ent_clauses))
                ):
                    hl_topic = what_cards.find_topic(conn_cfg or {}, "heart_link") or {}
                    hl_note = str(
                        hl_topic.get("mechanism_note")
                        or "心链是游戏内的桃信式角色对话互动、送礼与邀约系统；HeartLibrary 是第三方心链对话整理档案，不能替代游戏内操作。"
                    ).strip()
                    hl_ev = str(hl_topic.get("mechanism_evidence") or "product_confirmed")
                    facts_lines.append(f"- 心链系统区别（{hl_ev}）：{hl_note}")
            if sigil_fields:
                level_plan = what_query.plan_levels(sigil_fields, ent_levels, ent_stripped)
                max_axes = what_query.plan_max_axes(sigil_fields, level_plan.by_axis, ent_stripped)
                lookup = what_query.lookup_sigil(
                    conn,
                    entity_id=int(eid),
                    fields=sigil_fields,
                    levels_by_axis=level_plan.by_axis,
                    max_axes=max_axes,
                    effect_names=matched_eff_names,
                    notes=ent_note_input,
                )
                if _append_sigil_lookup_lines(
                    conn,
                    lookup,
                    prefix=f"{cname} ",
                    facts_lines=facts_lines,
                    urls=urls,
                    notes=notes,
                    cids=cids,
                ):
                    has_conflict = True
            if ent_asks_art and cid is not None:
                ac_rows = conn.execute(
                    "SELECT group_label, image_count, total_unique_images FROM art_catalog "
                    "WHERE entity_id=? AND content_id=? AND role='character_art' ORDER BY group_order",
                    (eid, cid),
                ).fetchall()
                if ac_rows:
                    total = int(ac_rows[0]["total_unique_images"])
                    grp_str = "、".join(f"{r['group_label']}({r['image_count']})" for r in ac_rows)
                    u = _url_for_cid(conn, cid)
                    urls.append(u)
                    facts_lines.append(
                        f"- {cname} 立绘图鉴：共 {len(ac_rows)} 组 / {total} 张（{grp_str}）｜原页：{u}"
                    )
                    notes.append("只交付原页链接与分组统计，不直接发图")
            continue

        # 1) TQ12 第 N 天赋（N 命 / 天赋 / 命座 / 星魂）
        if ent_talent_requested and ekind in ("traveler", "npc"):
            if ent_talent_ords is not None:
                placeholders = ", ".join("?" * len(ent_talent_ords))
                rows = conn.execute(
                    "SELECT ordinal, value_text, extra_json, content_id FROM fact "
                    f"WHERE entity_id=? AND field_key='skill.talent' AND ordinal IN ({placeholders}) "
                    "ORDER BY ordinal",
                    (eid, *ent_talent_ords),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT ordinal, value_text, extra_json, content_id FROM fact "
                    "WHERE entity_id=? AND field_key='skill.talent' ORDER BY ordinal",
                    (eid,),
                ).fetchall()
            found_ords: Set[int] = set()
            for r in rows:
                found_ords.add(int(r["ordinal"]))
                ex = json.loads(r["extra_json"]) if r["extra_json"] else {}
                tname = ex.get("name") or ""
                u = _url_for_cid(conn, r["content_id"])
                urls.append(u)
                facts_lines.append(
                    f"- {cname} 第{r['ordinal']}天赋" + (f"「{tname}」" if tname else "") + f"：{r['value_text']}（{u}）"
                )
            missing_ords = (
                [int(o) for o in ent_talent_ords if int(o) not in found_ords]
                if ent_talent_ords is not None
                else []
            )
            if not rows or missing_ords:
                if cid:
                    urls.append(_url_for_cid(conn, cid))
                if ent_talent_ords is not None:
                    avail_rows = conn.execute(
                        "SELECT DISTINCT ordinal FROM fact "
                        "WHERE entity_id=? AND field_key='skill.talent' ORDER BY ordinal",
                        (eid,),
                    ).fetchall()
                    avail_ords = [str(ar["ordinal"]) for ar in avail_rows]
                    if avail_ords:
                        missing_list = missing_ords if missing_ords else [int(o) for o in ent_talent_ords]
                        asked = "、".join(str(n) for n in missing_list)
                        missing_labels = "、".join(f"第{n}天赋" for n in missing_list)
                        notes.append(
                            f"{cname} 没有第{asked}天赋（{missing_labels}未收录；共收录 {len(avail_ords)} 个天赋：{', '.join(avail_ords)}）"
                        )
                    else:
                        notes.append(f"{cname} 暂未收录天赋/命座数据")
                else:
                    notes.append(f"{cname} 暂未收录天赋/命座数据")

        # 2) TQ11 声优（CV）
        if ent_asks_cv and ekind in ("traveler", "npc"):
            cv_rows = conn.execute(
                "SELECT field_key, value_text, content_id FROM fact "
                "WHERE entity_id=? AND field_key IN ('cv.zh','cv.ja') ORDER BY field_key DESC",
                (eid,),
            ).fetchall()
            if cv_rows:
                parts = []
                for cr in cv_rows:
                    lbl = "中配" if cr["field_key"] == "cv.zh" else "日配"
                    parts.append(f"{lbl}：{cr['value_text']}")
                    urls.append(_url_for_cid(conn, cr["content_id"]))
                facts_lines.append(f"- {cname} 配音｜" + " / ".join(parts))
            else:
                urls.append(_url_for_cid(conn, cv_table_cid))
                if cid:
                    urls.append(_url_for_cid(conn, cid))
                notes.append(f"《各角色配音人员表》暂未收录 {cname} 的配音（CV）信息")

        # 3) TQ6/TQ7 & Q05/Q27 专武 / 卡池配套秘纹二跳：
        #    712509 pool_pair 只找配套关系，再按 sigil_cid 严格查 kind='sigil' 的 GameKee 秘纹，
        #    直接调用 C2 lookup_sigil；绝不在角色行查 sigil.*，绝不以同名魔物替代秘纹。
        if ent_asks_sigil_pair and cid is not None and ekind in ("traveler", "npc"):
            pairs = conn.execute(
                "SELECT DISTINCT sigil_name, sigil_cid, raw_period, source_cid FROM pool_pair "
                "WHERE character_cid=? ORDER BY pair_id",
                (cid,),
            ).fetchall()
            if pairs:
                any_paired_sigil = True
                if cid:
                    urls.append(_url_for_cid(conn, cid))
                sigil_ctx_fields = ent_sigil_ctx_fields
                pair_sigil_fields = [
                    fk for fk in sigil_ctx_fields if fk.startswith("sigil.") or fk.startswith("stat.")
                ]
                if not pair_sigil_fields and not ent_asks_panel:
                    pair_sigil_fields = [
                        what_sigil_contract.FIELD_MAIN_EFFECT,
                        what_sigil_contract.FIELD_SECONDARY_EFFECT,
                        what_sigil_contract.FIELD_SUB_EFFECT,
                    ]
                schema_ver = what_query.schema_version(conn)
                for pr in pairs:
                    p_url = _url_for_cid(conn, pr["source_cid"])
                    urls.append(p_url)
                    if pr["source_cid"] is not None and int(pr["source_cid"]) not in cids:
                        cids.append(int(pr["source_cid"]))
                    s_url = _url_for_cid(conn, pr["sigil_cid"]) if pr["sigil_cid"] else ""
                    if s_url:
                        urls.append(s_url)
                    facts_lines.append(
                        f"- {cname}的卡池配套秘纹（玩家常称专武）：《{pr['sigil_name']}》（卡池 {pr['raw_period']}，出自《角色卡池一览》{p_url}）"
                    )
                    if pr["sigil_cid"]:
                        sig_eid_row = conn.execute(
                            "SELECT entity_id, canonical_name FROM entity WHERE content_id=? AND kind='sigil'",
                            (pr["sigil_cid"],),
                        ).fetchone()
                        if sig_eid_row is None:
                            notes.append(
                                f"配套秘纹《{pr['sigil_name']}》暂未收录 GameKee 秘纹条目（不以同名非秘纹条目替代）"
                            )
                            continue
                        sig_eid = int(sig_eid_row["entity_id"])
                        if int(pr["sigil_cid"]) not in cids:
                            cids.append(int(pr["sigil_cid"]))
                        target_sigil_fields = list(pair_sigil_fields)
                        if ent_asks_panel and not any(fk.startswith("stat.") for fk in target_sigil_fields):
                            pfks = what_query.panel_fields_for_entity(conn, sig_eid, "sigil")
                            target_sigil_fields.extend(pfks or ["stat.attack"])
                        pair_level_plan = what_query.plan_levels(target_sigil_fields, ent_levels, ent_stripped)
                        pair_max_axes = what_query.plan_max_axes(
                            target_sigil_fields, pair_level_plan.by_axis, ent_stripped
                        )
                        explicit_pair_request = bool(
                            ent_levels
                            or pair_level_plan.by_axis
                            or pair_max_axes
                            or ent_note_input.spans
                            or ent_note_input.conflicts
                            or ent_asks_panel
                            or any(fk.startswith(("sigil.", "stat.")) for fk in sigil_ctx_fields)
                        )
                        has_c1_leveled = conn.execute(
                            "SELECT 1 FROM fact WHERE entity_id=? AND qualifier LIKE 'effect:%' LIMIT 1",
                            (sig_eid,),
                        ).fetchone()
                        # 新 v3 库禁用旧无档 helper，一律走 C2 lookup_sigil；仅正式 v2 旧库在无 C1 分档且未指定级别时兼容旧只读格式
                        if schema_ver >= 3 or has_c1_leveled is not None or explicit_pair_request:
                            paired_eff_names, _ = what_query.match_sigil_effect_names(
                                conn,
                                sig_eid,
                                ent_stripped,
                                entity_name=str(sig_eid_row["canonical_name"] or pr["sigil_name"]),
                            )
                            sig_lookup = what_query.lookup_sigil(
                                conn,
                                entity_id=sig_eid,
                                fields=target_sigil_fields,
                                levels_by_axis=pair_level_plan.by_axis,
                                max_axes=pair_max_axes,
                                effect_names=paired_eff_names,
                                notes=ent_note_input,
                            )
                            if _append_sigil_lookup_lines(
                                conn,
                                sig_lookup,
                                prefix=f"{pr['sigil_name']} ",
                                facts_lines=facts_lines,
                                urls=urls,
                                notes=notes,
                                cids=cids,
                            ):
                                has_conflict = True
                        else:
                            _append_sigil_effect_lines(
                                conn,
                                sigil_entity_id=sig_eid,
                                sigil_cid=int(pr["sigil_cid"]),
                                prefix="  · ",
                                facts_lines=facts_lines,
                                notes=notes,
                            )
            elif ekind == "traveler" or any(w in ent_query for w in _PAIR_KEYWORDS):
                notes.append(f"{cname} 在《角色卡池一览》（712509）中暂无配套UP秘纹记录")

        # 4) 立绘 / 图鉴入口（715262 等）
        if ent_asks_art and cid is not None and ekind in ("traveler", "npc", "monster"):
            ac_rows = conn.execute(
                "SELECT group_label, image_count, total_unique_images FROM art_catalog "
                "WHERE entity_id=? AND content_id=? AND role='character_art' ORDER BY group_order",
                (eid, cid),
            ).fetchall()
            if ac_rows:
                total = int(ac_rows[0]["total_unique_images"])
                grp_str = "、".join(f"{r['group_label']}({r['image_count']})" for r in ac_rows)
                u = _url_for_cid(conn, cid)
                urls.append(u)
                facts_lines.append(
                    f"- {cname} 立绘图鉴：共 {len(ac_rows)} 组 / {total} 张（{grp_str}）｜原页：{u}"
                )
                notes.append("只交付原页链接与分组统计，不直接发图")
            else:
                urls.append(_url_for_cid(conn, cid))
                notes.append(f"{cname} 暂未收录立绘图鉴分组信息")

        # 5) 非秘纹实体被询问特效/效果（道具/共存配套秘纹/天赋除外）
        if ent_asks_effect and not ent_fields and ekind != "item":
            if (
                not any_paired_sigil
                and not has_sigil_entity
                and not ent_talent_requested
            ):
                kind_lbl = _KIND_CN.get(ekind, ekind)
                notes.append(f"{cname} 属于{kind_lbl}，不是秘纹；若询问的是秘纹或魔物信息请核对名称")

        # 若询问旅人面板但未点名具体属性，展开其拥有的 stat.*
        if (
            ekind == "traveler"
            and ent_asks_panel
            and not any(fk.startswith("stat.") for fk in ent_fields)
            and not (ent_asks_sigil_pair and any(w in ent_query for w in _PAIR_KEYWORDS))
        ):
            t_panel_fks = what_query.panel_fields_for_entity(conn, int(eid), "traveler")
            if t_panel_fks:
                for pfk in t_panel_fks:
                    if pfk not in ent_fields:
                        ent_fields.append(pfk)
            else:
                notes.append(f"{cname} 暂未收录面板属性信息")

        # 若问了潜能并带潜能筛选/顺序词，确保 traveler.potential 在字段列表
        if ekind == "traveler" and ent_asks_potential and "traveler.potential" not in ent_fields:
            ent_fields.append("traveler.potential")

        # 6) 明确字段 / 面板 / 潜能 / 道具字段查询
        level_plan = what_query.plan_levels(
            ent_fields, ent_levels, ent_stripped
        )
        max_tier = any(word in ent_query for word in ("满叠", "满级", "最高档", "最高级"))
        note_levels = dict(ent_note_input.levels)
        ent_prep_for_pot = (
            _clause_to_prepared_query(ent_clauses[0], prepared)
            if (use_clause_scope and len(ent_clauses) == 1 and prepared is not None)
            else prepared
        )
        for fk in ent_fields:
            if fk == "age":
                notes.append("该板块未标注年龄字段；生日不能当年龄使用")
                continue
            if fk == "skill.talent" and ekind in ("traveler", "npc"):
                # 第 1 段已按 talent_ords 精确处理（或明确返回没有第N天赋），此处绝不重复全量捞出。
                continue
            if fk in what_query.GIFT_FIELDS:
                if gift_handled_here:
                    continue
                gift = what_query.answer_gift_question(
                    conn, ent_query, subject=cname, polarity="hate" if fk.endswith("hate") else "prefer"
                )
                if gift is None:
                    notes.append(f"{cname} 的礼物喜好没有可答的具体道具")
                    continue
                facts_lines.append(f"- {gift.text}")
                urls.extend(url for url in gift.source_urls if url)
                if gift.candidates:
                    facts_lines.extend(
                        f"  · 出处：「{c.value}」{'／'.join(p for p in (c.source_path,) if p)}（{c.source_url or ''}）"
                        for c in gift.candidates[:1]
                    )
                continue
            if fk == "monster.weakness" and ekind == "monster" and cid is not None:
                frows = conn.execute(
                    "SELECT ordinal, value_text, content_id FROM fact "
                    "WHERE entity_id=? AND field_key=? ORDER BY ordinal",
                    (eid, fk),
                ).fetchall()
                if frows:
                    for fr in frows:
                        u = _url_for_cid(conn, fr["content_id"])
                        urls.append(u)
                        facts_lines.append(f"- {cname} 弱点：{fr['value_text']}（{u}）")
                else:
                    u = _url_for_cid(conn, cid)
                    urls.append(u)
                    notes.append(f"{cname} 的弱点在原页只有图示（未提取到文字标签），无法从图标读出属性名，请直接查看原页：{u}")
                continue
            if fk == "traveler.potential":
                pot_rows = conn.execute(
                    "SELECT field_key, qualifier, value_text, extra_json, content_id, ordinal, source_path"
                    " FROM fact WHERE entity_id=? AND field_key=? ORDER BY ordinal",
                    (eid, fk),
                ).fetchall()
                if not pot_rows:
                    notes.append(f"{cname} 暂未收录潜能信息")
                    if cid:
                        urls.append(_url_for_cid(conn, cid))
                    continue
                selected_pot, order_note, ord_failed = _select_entity_potentials(
                    pot_rows, query=ent_query, prep=ent_prep_for_pot
                )
                if ord_failed:
                    pot_ord_val = (
                        ent_prep_for_pot.potential_ordinal
                        if ent_prep_for_pot is not None
                        else _detect_potential_ordinal(ent_query)
                    )
                    notes.append(
                        f"{cname} 第{pot_ord_val}个潜能无法按可靠图鉴顺序定位（来源未提供可靠排序或超出收录数量），"
                        "请提供具体的潜能名称（不按无序列表猜测）。"
                    )
                    if cid:
                        urls.append(_url_for_cid(conn, cid))
                    continue
                if not selected_pot:
                    notes.append(f"{cname} 未找到符合筛选条件的潜能条目")
                    if cid:
                        urls.append(_url_for_cid(conn, cid))
                    continue
                _append_fact_rows_by_axis(
                    conn,
                    rows=selected_pot,
                    field_key=fk,
                    cname=cname,
                    entity_id=eid,
                    wanted_levels=level_plan.levels_for(fk),
                    want_max=max_tier,
                    note_levels=note_levels,
                    facts_lines=facts_lines,
                    urls=urls,
                    notes=notes,
                    potential_order_note=order_note,
                )
                if ent_talent_requested:
                    notes.append(
                        "潜能（流派/构筑强化词条）与天赋（玩家常称星魂/命座，通过重复抽取旅人获得心钥解锁）"
                        "属于两套独立系统，不是同一个东西。"
                    )
                continue

            rows = conn.execute(
                "SELECT field_key, qualifier, value_text, extra_json, content_id, ordinal"
                " FROM fact WHERE entity_id=? AND field_key=? ORDER BY ordinal",
                (eid, fk),
            ).fetchall()
            if rows:
                if ekind == "item" and "心钥" in cname and fk in ("item.desc", "item.literary"):
                    hk_art = conn.execute("SELECT source_url FROM article WHERE content_id=?", (hk_cid,)).fetchone()
                    hk_url = str(hk_art["source_url"]) if hk_art and hk_art["source_url"] else ""
                    hk_bodies = {
                        what_cards.body_hash_of(str(cr["body"]))
                        for cr in conn.execute("SELECT body FROM chunk WHERE content_id=?", (hk_cid,))
                        if cr["body"]
                    }
                    flbl = _FIELD_DISPLAY_LABELS.get(fk, fk)
                    for r in rows:
                        val = str(r["value_text"] or "").strip()
                        u = _url_for_cid(conn, r["content_id"])
                        cites = [u] if u else []
                        if u:
                            urls.append(u)
                        if hk_url and what_cards.body_hash_of(val) in hk_bodies:
                            if hk_cid not in cids:
                                cids.append(hk_cid)
                            urls.append(hk_url)
                            cites.append(hk_url)
                        cite_str = f"（{' ｜ '.join(dict.fromkeys(cites))}）" if cites else ""
                        facts_lines.append(f"- {cname} {flbl}：{val}{cite_str}")
                    continue

                _append_fact_rows_by_axis(
                    conn,
                    rows=rows,
                    field_key=fk,
                    cname=cname,
                    entity_id=eid,
                    wanted_levels=level_plan.levels_for(fk),
                    want_max=max_tier,
                    note_levels=note_levels,
                    facts_lines=facts_lines,
                    urls=urls,
                    notes=notes,
                )
                continue
            flabel = _FIELD_DISPLAY_LABELS.get(fk, fk)
            if fk in ("sigil.main_effect", "sigil.secondary_effect", "sigil.sub_effect") and ekind != "sigil":
                if not any_paired_sigil and not has_sigil_entity:
                    kind_lbl = _KIND_CN.get(ekind, ekind)
                    notes.append(
                        f"{cname} 属于{kind_lbl}，没有秘纹{flabel}；若查询专武/配套秘纹请说明「专武」或提供秘纹名称"
                    )
            else:
                notes.append(f"{cname} 暂未收录{flabel}信息")
            if cid:
                urls.append(_url_for_cid(conn, cid))

    if not facts_lines and not notes:
        return None
    if facts_lines:
        status = "ok"
    elif has_conflict:
        status = "clarify"
    else:
        status = "not_found"
    evidence_urls = None
    if not urls and cids:
        evidence_urls = [_url_for_cid(conn, c) for c in cids]
        urls = evidence_urls[:3]
    return _build_report(
        status=status,
        subject=" / ".join(dict.fromkeys(subjects)),
        facts_lines=facts_lines,
        urls=urls,
        excerpts=[],
        notes=notes,
        last_verified=last_verified,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
        matched_cids=cids,
        evidence_urls=evidence_urls,
    )


def _query_collection_entity(
    conn: sqlite3.Connection,
    ent: Dict[str, Any],
    *,
    conn_cfg: Dict[str, Any],
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
) -> QueryReport:
    eid = ent["entity_id"]
    comics_topic = _official_comics_topic(conn_cfg)
    comics_url = _official_comics_url(comics_topic)
    entry_id = ent.get("entry_id")
    # 官方漫画/小剧场栏目合集：与专题路由一致，统一直达 GameKee 游戏鉴赏总入口
    if entry_id is not None and int(entry_id) in _official_comics_entry_ids(comics_topic):
        return _build_report(
            status="ok",
            subject=f"目录合集：{ent['canonical_name']}（官方漫画与小剧场）",
            facts_lines=[
                f"{ent['canonical_name']} 是 GameKee「游戏鉴赏」下的官方漫画/小剧场栏目，"
                f"官方漫画、加载漫画、星塔巡游、诺瓦涂鸦、小禾小剧场、琥珀小剧场、魔王酱小剧场等均可直接在该网页查看：{comics_url}"
            ],
            urls=[comics_url],
            excerpts=[],
            notes=[f"请直接向用户发送该网页地址：{comics_url}"],
            last_verified=last_verified,
            search_mode=search_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )
    doc = conn.execute("SELECT * FROM rag_doc WHERE entity_id=? AND doc_kind='collection_card'", (eid,)).fetchone()
    if not doc:
        content = f"状态：not_found｜对象：{ent['canonical_name']}"
        return QueryReport(
            status="not_found", content=content, search_mode=search_mode,
            evidence_text=sanitize_content_text(content),
        )
    chunk = conn.execute("SELECT body FROM rag_chunk WHERE doc_id=? LIMIT 1", (doc["doc_id"],)).fetchone()
    body = chunk["body"] if chunk else ""
    urls = [doc["source_url"]]
    # 附带子页上的 B 站视频播放链接（如 704646 -> BV1wDRjBREib）
    child_cids = [int(m) for m in re.findall(r"/stellasora/(\d+)\.html", body)]
    vlines: List[str] = []
    if child_cids:
        ph = ",".join("?" for _ in child_cids)
        for lr in conn.execute(
            f"SELECT content_id, url FROM link_ref WHERE content_id IN ({ph}) AND link_kind='bilibili_video'",
            child_cids,
        ):
            vlines.append(f"相关视频（{lr['content_id']}.html）：{lr['url']}")
            urls.append(lr["url"])
    return _build_report(
        status="ok",
        subject=f"目录合集：{ent['canonical_name']}",
        facts_lines=[*body.splitlines()[:12], *vlines[:6]],
        urls=urls,
        excerpts=[],
        notes=[],
        last_verified=last_verified,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
        matched_cids=child_cids,
        evidence_facts=[*body.splitlines(), *vlines],
    )


def _rag_evidence_body(conn: sqlite3.Connection, row: sqlite3.Row) -> str:
    if row["doc_kind"] != "sigil_card" or row["heading_path"] != "秘纹故事":
        return str(row["body"])

    # 卡片正文为召回预览；只回读本次选中的实体及文章，不从其它来源补故事。
    stories = [
        clean
        for fact in conn.execute(
            "SELECT value_text FROM fact WHERE entity_id=? AND content_id=? "
            "AND field_key='sigil.story' ORDER BY ordinal, fact_id",
            (row["entity_id"], row["content_id"]),
        )
        if (clean := sanitize_content_text(fact["value_text"]))
    ]
    return "\n".join(stories) or "本地资料未收录可引用的秘纹故事全文；检索卡预览不作为证据。"


def _summarize_article_by_cid(
    conn: sqlite3.Connection,
    cid: int,
    *,
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
) -> QueryReport:
    ar = conn.execute("SELECT title, title_alt, source_url, tree_path FROM article WHERE content_id=?", (cid,)).fetchone()
    if not ar:
        content = "状态：not_found｜说明：未收录该条目"
        return QueryReport(status="not_found", content=content, search_mode=search_mode, evidence_text=content)
    title = ar["title"] or ar["title_alt"] or f"条目{cid}"
    links = conn.execute(
        "SELECT link_kind, anchor_text, url FROM link_ref WHERE content_id=? AND link_kind IN ('bilibili_video','external') ORDER BY link_id",
        (cid,),
    ).fetchall()
    urls = [ar["source_url"]]
    fact_lines = []
    for lk in links[:6]:
        if lk["link_kind"] == "bilibili_video":
            fact_lines.append(f"- B站播放链接：{lk['url']}")
            urls.append(lk["url"])
        elif lk["anchor_text"]:
            fact_lines.append(f"- 链接：{lk['anchor_text']} {lk['url']}")
            urls.append(lk["url"])
    rchunks = conn.execute(
        "SELECT rc.content_id, rc.heading_path, rc.body, rd.doc_kind, rd.entity_id "
        "FROM rag_chunk rc LEFT JOIN rag_doc rd ON rd.doc_id=rc.doc_id "
        "WHERE rc.content_id=? ORDER BY rc.chunk_id LIMIT 3",
        (cid,),
    ).fetchall()
    excerpts = [f"[{rc['heading_path'] or title}] {clip_safe(rc['body'], 280)}" for rc in rchunks]
    return _build_report(
        status="ok",
        subject=f"{title}（ID:{cid}）",
        facts_lines=fact_lines,
        urls=urls,
        excerpts=excerpts,
        notes=[],
        last_verified=last_verified,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
        matched_cids=[cid],
        evidence_excerpts=[f"[{rc['heading_path'] or title}] {_rag_evidence_body(conn, rc)}" for rc in rchunks],
    )


# ---------------------------------------------------------------- 混合 RAG 召回


def _expand_rag_query(
    query: str,
    conn_cfg: Mapping[str, Any],
    *,
    protected_spans: Sequence[Tuple[int, int]] = (),
) -> str:
    """共用 WP7 `what_cards.expand_glossary_query`：保护音符/实体跨度、`analogy_only` 不强扩、ASCII 用词界。"""
    return what_cards.expand_glossary_query(
        query,
        conn_cfg,
        protected_spans=protected_spans,
    )


def _query_rag_hybrid(
    conn: sqlite3.Connection,
    query: str,
    *,
    entities: Sequence[Dict[str, Any]],
    fuzzy_cands: Sequence[Dict[str, Any]],
    conn_cfg: Dict[str, Any],
    allow_heart_key: bool,
    asks_voice: bool,
    dense_candidates: Optional[Sequence[Tuple[int, float]]],
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
    protected_spans: Sequence[Tuple[int, int]] = (),
) -> QueryReport:
    # 1) 稀疏 BM25 召回（使用本代隔离 jieba 词典；tokenizer 走按代缓存，不每次读全表重建）
    tokenizer = _runtime_generation(conn).tokenizer
    expanded_q = _expand_rag_query(query, conn_cfg, protected_spans=protected_spans)
    toks_str = what_cards.tokenize_for_fts(tokenizer, expanded_q, search_mode=True)
    toks = [t for t in toks_str.split() if len(t) >= 1][:16]

    lexical_ranks: List[Tuple[int, float]] = []
    if toks:
        quoted = [f'"{t.replace(chr(34), "")}"' for t in toks if t.replace('"', "")]
        if quoted:
            fts_match = " OR ".join(quoted)
            rows = conn.execute(
                """
                SELECT rc.chunk_id, bm25(rag_fts, 10.0, 8.0, 4.0, 5.0, 1.0) AS score
                FROM rag_fts
                JOIN rag_chunk rc ON rc.chunk_id = rag_fts.chunk_id
                JOIN rag_doc rd ON rd.doc_id = rc.doc_id
                WHERE rag_fts MATCH ?
                  AND (? = 1 OR rd.doc_kind != 'heart_key_doc')
                ORDER BY score
                LIMIT 40
                """,
                (fts_match, 1 if allow_heart_key else 0),
            ).fetchall()
            lexical_ranks = [(int(r["chunk_id"]), float(-r["score"])) for r in rows]

    # 2) RRF 融合（BM25 + 可选向量 dense_candidates；带余弦最低门槛防完全无关查询变 ok）
    rrf: Dict[int, float] = {}
    k = 60.0
    for rank, (cid, _score) in enumerate(lexical_ranks, start=1):
        rrf[cid] = rrf.get(cid, 0.0) + 1.0 / (k + rank)
    if dense_candidates:
        filtered_dense = [
            (int(cid), float(sc))
            for cid, sc in dense_candidates
            if math.isfinite(float(sc)) and float(sc) >= 0.25
        ]
        for rank, (cid, _score) in enumerate(filtered_dense, start=1):
            rrf[cid] = rrf.get(cid, 0.0) + 1.15 / (k + rank)

    # 已精确匹配实体的文档提权
    matched_eids = {e["entity_id"] for e in entities}
    if matched_eids:
        ph = ",".join("?" for _ in matched_eids)
        for r in conn.execute(
            f"SELECT rc.chunk_id FROM rag_chunk rc JOIN rag_doc rd ON rd.doc_id=rc.doc_id "
            f"WHERE rd.entity_id IN ({ph}) AND (? = 1 OR rd.doc_kind != 'heart_key_doc')",
            (*matched_eids, 1 if allow_heart_key else 0),
        ):
            cid_int = int(r["chunk_id"])
            rrf[cid_int] = rrf.get(cid_int, 0.0) + 0.05

    if not rrf and not asks_voice:
        # 仅在没有硬命中时才附带语音/模糊候选提示，否则报 not_found
        notes = []
        urls: List[str] = []
        facts_lines: List[str] = []
        if fuzzy_cands:
            for fc in fuzzy_cands[:3]:
                if fc.get("content_id"):
                    u = _url_for_cid(conn, fc["content_id"])
                    urls.append(u)
                    facts_lines.append(f"- 相近条目：{fc['canonical_name']}（{u}）")
            notes.append("未找到完全匹配条目，以上为相近候选")
        return _build_report(
            status="not_found",
            subject="",
            facts_lines=facts_lines,
            urls=urls,
            excerpts=[],
            notes=notes,
            last_verified=last_verified,
            search_mode=search_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )

    ranked_chunk_ids = [cid for cid, _ in sorted(rrf.items(), key=lambda x: -x[1])]
    selected_excerpts: List[str] = []
    evidence_excerpts: List[str] = []
    urls: List[str] = []
    matched_cids: List[int] = []
    doc_chunk_counts: Dict[int, int] = {}

    for chunk_id in ranked_chunk_ids:
        row = conn.execute(
            """
            SELECT rc.chunk_id, rc.doc_id, rc.content_id, rc.heading_path, rc.body,
                   rd.title, rd.doc_kind, rd.entity_id, rd.source_url
            FROM rag_chunk rc
            JOIN rag_doc rd ON rd.doc_id = rc.doc_id
            WHERE rc.chunk_id = ?
              AND (? = 1 OR rd.doc_kind != 'heart_key_doc')
            """,
            (chunk_id, 1 if allow_heart_key else 0),
        ).fetchone()
        if not row:
            continue
        did = int(row["doc_id"])
        if doc_chunk_counts.get(did, 0) >= 2:
            continue
        doc_chunk_counts[did] = doc_chunk_counts.get(did, 0) + 1
        if row["content_id"] is not None:
            mcid = int(row["content_id"])
            if mcid not in matched_cids:
                matched_cids.append(mcid)
            for lr in conn.execute(
                "SELECT url FROM link_ref WHERE content_id=? AND link_kind='bilibili_video'",
                (mcid,),
            ):
                urls.append(lr["url"])
        urls.append(row["source_url"])
        head = row["heading_path"] or row["title"]
        prefix = f"[E{len(selected_excerpts)+1}] {row['title']}｜{head}："
        selected_excerpts.append(prefix + clip_safe(row['body']))
        evidence_excerpts.append(prefix + _rag_evidence_body(conn, row))
        if len(selected_excerpts) >= 5:
            break

    # 若显式查语音台词，从独立的 voice 层补充
    if asks_voice and entities:
        e_cids = [e["content_id"] for e in entities if e.get("content_id")]
        if e_cids:
            ph = ",".join("?" for _ in e_cids)
            for vr in conn.execute(
                f"SELECT content_id, heading, body FROM chunk WHERE content_id IN ({ph}) AND block_kind='voice-text' LIMIT 4",
                e_cids,
            ):
                prefix = f"[语音] {vr['heading']}："
                selected_excerpts.append(prefix + clip_safe(vr['body'], 200))
                evidence_excerpts.append(prefix + str(vr['body']))
                urls.append(_url_for_cid(conn, vr["content_id"]))

    status = "ok" if selected_excerpts else "not_found"
    return _build_report(
        status=status,
        subject=" / ".join(e["canonical_name"] for e in entities[:3]) if entities else "",
        facts_lines=[],
        urls=urls,
        excerpts=selected_excerpts,
        notes=[],
        last_verified=last_verified,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
        matched_cids=matched_cids,
        evidence_excerpts=evidence_excerpts,
    )
