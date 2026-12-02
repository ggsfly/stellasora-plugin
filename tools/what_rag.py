# -*- coding: utf-8 -*-
"""stellasora_what 词面 + 混合 RAG 检索引擎与确定性护栏（Stage 2/3）。

设计纪律：
- 硬护栏优先于检索：纯感叹（TQ8）、未来卡池（TQ10）、口头查榜（R15）、心钥隔离（R7）
  在 FTS/向量检索之前先判，绝不把高相似历史/当前数据交给模型猜。
- 确定性事实优先于语义召回：卡池配套专武（712509）、跨表 CV（727328）、第 N 天赋槽位、
  等级数值面板、立绘分组统计、国服并行卡池与未过期 CDK 均直查结构化表。
- 错别字/音近只澄清不盲猜：利用 rapidfuzz + pypinyin 召回候选并明确请用户确认。
- 全通道禁止泄码：剥离任何队伍码/36 位编成码，不回显含任意输入调试串的底层消息。
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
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

_CN_TZ = timezone(timedelta(hours=8))
_URL_TEMPLATE = "https://www.gamekee.com/stellasora/{content_id}.html"
_COMICS_PAGE_URL = "https://www.gamekee.com/stellasora/second/211512"
_DEFAULT_COMICS_TRIGGERS = (
    "官方漫画", "星塔旅人官方漫画", "星塔旅人漫画", "星塔漫画", "看漫画", "漫画板块",
    "四格漫画", "官方四格", "加载漫画", "星塔巡游", "诺瓦涂鸦", "小禾小剧场",
    "琥珀小剧场", "魔王酱小剧场", "魔王小剧场", "夏日魔王小剧场", "小剧场", "游戏鉴赏",
)
_URL_STRIP_RE = re.compile(r"https?://[^\s｜|]+")
_TEAM_CODE_RE = re.compile(r"[A-Za-z0-9+/]{36}={0,2}")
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
    "命", "专武", "生日", "声优", "cv", "立绘", "漫画", "表情包", "卡池",
    "兑换码", "礼包码", "cdk", "视频", "攻略", "材料", "心钥", "心链", "在哪",
    "哪里", "配队", "技能", "潜能", "绝招", "属性", "面板", "伤害", "暴击",
    "攻击", "生命", "防御", "弱点", "所属", "武器", "薪资", "地址", "经验",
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

_CN_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_TALENT_ORD_RE = re.compile(
    r"(?:第\s*([0-9一二三四五六七八九十]+)\s*(?:个|条)?\s*(?:天赋|命|潜能|星魂)|"
    r"([0-9一二三四五六七八九十]+)\s*(?:命|潜|星魂|天赋))"
)
# 区间写法（「1命到5命」「1-5命」「1～5命」）：单点正则只能抓到两端，
# 不展开的话用户明确要的范围会被首点覆盖，只返回第一条。
_TALENT_ORD_RANGE_RE = re.compile(
    r"([0-9一二三四五六七八九十]+)\s*(?:命|潜|星魂|天赋)?\s*[到至\-~～—－]\s*(?:第\s*)?"
    r"([0-9一二三四五六七八九十]+)\s*(?:命|潜|星魂|天赋)"
)
_LEVEL_RE = re.compile(r"(\d+)\s*级")

# 长词优先（防「暴击伤害」误中「暴击率」）
_FIELD_HINTS: Tuple[Tuple[str, str], ...] = (
    ("水系伤害", "stat.element_damage.water"),
    ("火系伤害", "stat.element_damage.fire"),
    ("地系伤害", "stat.element_damage.earth"),
    ("风系伤害", "stat.element_damage.wind"),
    ("光系伤害", "stat.element_damage.light"),
    ("暗系伤害", "stat.element_damage.dark"),
    ("暴击伤害", "stat.crit_dmg"),
    ("暴击率", "stat.crit_rate"),
    ("主位效果", "sigil.main_effect"),
    ("辅位效果", "sigil.sub_effect"),
    ("主控技", "traveler.ability.main"),
    ("援护技", "traveler.ability.support"),
    ("普攻", "traveler.ability.normal"),
    ("绝招", "traveler.ability.ultimate"),
    ("能力", "traveler.ability"),
    ("技能", "traveler.ability"),
    ("协奏", "sigil.secondary_effect"),
    ("潜能", "traveler.potential"),
    ("诞生日", "birthday"),
    ("攻击力", "stat.attack"),
    ("生命值", "stat.hp"),
    ("防御力", "stat.defense"),
    ("暴伤", "stat.crit_dmg"),
    ("攻击", "stat.attack"),
    ("生命", "stat.hp"),
    ("防御", "stat.defense"),
    ("韧性", "stat.toughness"),
    ("生日", "birthday"),
    ("所属", "affiliation"),
    ("阵营", "affiliation"),
    ("武器", "weapon"),
    ("薪资", "salary"),
    ("俸禄", "salary"),
    ("工资", "salary"),
    ("地址", "address"),
    ("经验", "experience"),
    ("主位", "sigil.main_effect"),
    ("辅位", "sigil.sub_effect"),
    ("弱点", "monster.weakness"),
    ("年龄", "age"),
    ("几岁", "age"),
)

_STRIP_FOR_PROBE_RE = re.compile(
    r"(?:攻击力|攻击|生命值|生命|防御力|防御|暴击伤害|暴击率|暴伤|暴击|韧性|"
    r"生日|诞生日|所属|阵营|武器|薪资|俸禄|工资|地址|经验|弱点|年龄|几岁|"
    r"主位效果|辅位效果|主位|辅位|协奏|潜能|能力|普攻|主控技|援护技|绝招|"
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
}

_KIND_CN: Dict[str, str] = {
    "traveler": "旅人",
    "sigil": "秘纹",
    "npc": "NPC",
    "monster": "魔物",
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
    if any(w in query for w in ("专武", "配套秘纹", "专属秘纹")):
        return True
    return "秘纹" in query and (
        asks_effect or any(w in query for w in ("叫什么", "是什么", "是啥", "叫啥", "哪张", "哪个"))
    )


_GIFT_HINT_WORDS = ("礼物", "喜好", "喜欢", "不喜欢", "讨厌", "适合送", "送谁", "默契", "赠礼")


def _asks_gift(query: str) -> bool:
    """礼物问句：只答具体道具名（计划 §4），不走泛化召回。"""
    return any(word in query for word in _GIFT_HINT_WORDS)


def _query_gift_question(
    conn: sqlite3.Connection,
    query: str,
    *,
    entities: Sequence[Dict[str, Any]],
    last_verified: str,
    search_mode: str,
    degraded_reason: Optional[str],
    stale_note: str,
) -> Optional[QueryReport]:
    """自然语言链的礼物问答：裁定与串接全部来自 `what_query.answer_gift_question`。"""
    subject = ""
    for ent in entities:
        if ent["kind"] == "traveler":
            subject = str(ent["canonical_name"])
            break
    answer = what_query.answer_gift_question(conn, query, subject=subject)
    if answer is None:
        return None
    return _build_report(
        status=answer.status,
        subject=answer.travel or subject or "礼物",
        facts_lines=[f"- {answer.text}"],
        urls=[url for url in answer.source_urls if url],
        excerpts=[],
        notes=[],
        last_verified=last_verified,
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
        matched_cids=sorted({c.content_id for c in answer.candidates}),
        evidence_facts=[f"- {answer.text}"] + [
            f"  · 「{c.value}」{c.source_path}（{c.source_url or ''}）" for c in answer.candidates
        ],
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


_TEAM_CODE_EXACT_RE = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{36}={0,2}(?![A-Za-z0-9+/=])")


def url_contains_team_code(url: str) -> bool:
    """检查 URL query 参数（保留原始 `+` 不被 parse_qs 变空格，并做 unquote）与 path 段是否携带 36 位 Base64 编成码。"""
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
    """检查正文文本（剥离 URL 后）与各 URL query/段（含 %2B/%2F 解码）是否含 36 位编成码。"""
    raw = str(text or "")
    if not raw:
        return False
    for um in _URL_STRIP_RE.finditer(raw):
        if url_contains_team_code(um.group(0)):
            return True
    no_urls = _URL_STRIP_RE.sub(" ", raw)
    return bool(_TEAM_CODE_RE.search(no_urls))


def sanitize_content_text(text: Any) -> str:
    """整段逐行清洗：任一 URL 参数/段带编成码、剥 URL 后正文含 36 位码、或行内含「队伍码：」即丢弃整行。"""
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
    if contains_team_code(raw) or re.search(r"(?:队伍码\s*[:：]|^[A-Za-z0-9+/]{36}={0,2}$)", raw):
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
    shared = dict(
        status=status, subject=subject, notes=notes, last_verified=last_verified,
        search_mode=search_mode, degraded_reason=degraded_reason, stale_note=stale_note,
    )
    return QueryReport(
        status=status,
        content=_format_report(facts_lines=facts_lines, urls=urls, excerpts=excerpts, **shared),
        search_mode=search_mode,
        degraded_reason=degraded_reason,
        matched_cids=matched_cids if matched_cids is not None else [],
        urls=urls,
        evidence_text=_format_report(
            facts_lines=facts_lines if evidence_facts is None else evidence_facts,
            urls=urls if evidence_urls is None else evidence_urls,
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


def _extract_fields_and_levels(query: str) -> Tuple[List[str], List[int]]:
    """字段词表 → 规范字段；等级只取显式写出的效果/面板档位（不猜语义）。

    「技巧之音30级」这类**音符**等级是协奏的激活条件，不是协奏效果档；先由
    `what_query.strip_note_levels` 剥掉，否则两个音符等级会被当成两个效果档去澄清。
    """
    ordered = sorted(_FIELD_HINTS, key=lambda item: len(item[0]), reverse=True)
    covered = [False] * len(query)
    matched: List[Tuple[int, str]] = []
    for hint, fkey in ordered:
        start = 0
        while True:
            idx = query.find(hint, start)
            if idx < 0:
                break
            end = idx + len(hint)
            if not any(covered[idx:end]):
                for pos in range(idx, end):
                    covered[pos] = True
                matched.append((idx, fkey))
            start = idx + 1
    fields: List[str] = []
    for _, fk in sorted(matched, key=lambda x: x[0]):
        if fk not in fields:
            fields.append(fk)
    levels = [int(m) for m in _LEVEL_RE.findall(what_query.strip_note_levels(query))]
    return fields, levels


def _is_range_comparison(query: str) -> bool:
    """多等级问句是否可以正当回答（计划 §3）。

    - `从1级到90级` / `1–90级`：同一对象的跨级比较，两端都要取；
    - 不同等级轴各自带数字（`90级攻击和10级普攻`）：各挂各的字段。
    只有「同一轴上的两个数字又没有区间连接」才是跨对象混问，需要澄清。
    """
    levels = [int(m) for m in _LEVEL_RE.findall(query)]
    if len(levels) < 2:
        return True
    plan = what_query.plan_levels([], levels, query)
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

_FORMAL_ENTITY_KINDS = ("traveler", "sigil", "npc", "collection", "monster")
_FUZZY_ENTITY_KINDS = ("traveler", "sigil", "npc", "collection")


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


# ---------------------------------------------------------------- 主查询入口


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

    这样硬护栏（纯感叹/未来卡池/查榜/兑换码/专题/明确实体结构字段）绝不触发远程
    `llm.embed`，也避免把旧代 FAISS 结果带入无关查询或被 embed 异常吞掉硬闸。
    """
    q = (query or "").strip()

    def run_lexical(overrides: Optional[Dict[str, Any]] = None) -> Tuple[QueryReport, bool]:
        """按预检上下文原样转发 query_text；overrides 仅用于注入已加载的连接配置。"""
        kwargs: Dict[str, Any] = {
            "now": now,
            "server_id": server_id,
            "user_aliases": user_aliases,
            "source_verified": source_verified,
            "connections": connections,
            "search_mode": "lexical_only",
            "last_verified": last_verified,
            "stale_note": stale_note,
        }
        if overrides:
            kwargs.update(overrides)
        return query_text(conn, query, **kwargs), False

    if not q or re.match(r"^[A-Za-z]:[/\\]|^/(?:etc|usr|var|home|root|tmp)/", q):
        return run_lexical()
    if is_non_request_exclamation(q):
        return run_lexical()
    conn_cfg = connections if connections is not None else what_cards.load_connections()
    if any(w in q for w in ("多少分", "分数", "排名", "前百", "top100", "榜单", "排行榜", "第几名")) and not any(
        w in q for w in ("怎么打", "机制", "规则", "攻略", "弱点")
    ):
        for kw in (conn_cfg.get("leaderboard_commands") or {}):
            if kw in q:
                return run_lexical({"connections": conn_cfg})
    if any(pk in q for pk in _POOL_KEYWORDS):
        return run_lexical({"connections": conn_cfg})
    if any(w in q.lower() for w in ("兑换码", "礼包码", "cdk", "福利码", "激活码")):
        return run_lexical({"connections": conn_cfg})
    if "队伍码" in q and not any(k in q for k in ("水系", "火系", "地系", "风系", "光系", "暗系")):
        return run_lexical({"connections": conn_cfg})
    fields, levels = _extract_fields_and_levels(q)
    if len(levels) >= 2 and not _is_range_comparison(q):
        return run_lexical({"connections": conn_cfg})

    # 专题、直链与结构化事实若可确定回答，同样直接返回，无需向量召回
    # 明确带了单篇 GameKee 文章 URL 时优先直查该条目，不让周围自然语言被专题抢走
    url_res = _query_explicit_article_url(
        conn,
        q,
        conn_cfg=conn_cfg,
        last_verified=(source_verified or {}).get("wiki") or last_verified,
        search_mode="structured",
        degraded_reason=None,
        stale_note=stale_note,
    )
    if url_res is not None:
        return url_res, False

    topic_res = _query_curated_topics(
        conn, q, conn_cfg=conn_cfg, last_verified=(source_verified or {}).get("wiki") or last_verified,
        search_mode="structured", degraded_reason=None, stale_note=stale_note,
    )
    if topic_res is not None:
        return topic_res, False

    intents = _extract_structured_intents(q, fields, levels)
    wants_structured = bool(intents["wants_structured"])
    entities, fuzzy_cands = _resolve_entities(conn, q, conn_cfg=conn_cfg, user_aliases=user_aliases)
    if not entities and fuzzy_cands and wants_structured:
        return run_lexical({"connections": conn_cfg})
    if not entities and intents["asks_cv"]:
        return run_lexical({"connections": conn_cfg})
    if entities and wants_structured:
        return run_lexical({"connections": conn_cfg})
    if entities and len(entities) == 1 and entities[0]["kind"] == "collection":
        return run_lexical({"connections": conn_cfg})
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
    q = (query or "").strip()
    if not q:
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

    # 安全过滤：仅当输入不是本地磁盘路径/可疑任意抓取指令时正常检索；
    # 允许识别合法 gamekee.com/stellasora/<cid>.html
    if re.match(r"^[A-Za-z]:[/\\]|^/(?:etc|usr|var|home|root|tmp)/", q):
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

    # 1. TQ8 纯感叹护栏
    if is_non_request_exclamation(q):
        content = "状态：no_request｜说明：用户只是在感叹或抱怨，没有提出资料查询请求。请勿输出任何星塔旅人资料，也无需回复。"
        return QueryReport(
            status="no_request", content=content, search_mode=search_mode,
            degraded_reason=degraded_reason, evidence_text=content,
        )

    conn_cfg = connections if connections is not None else what_cards.load_connections()
    current_dt = now or datetime.now(timezone.utc)
    if current_dt.tzinfo is None:
        current_dt = current_dt.replace(tzinfo=timezone.utc)
    cn_dt = current_dt.astimezone(_CN_TZ)
    src_ver = dict(source_verified or {})
    wiki_ver = src_ver.get("wiki") or last_verified or ""

    # 确定性规则/结构直查分支在未发生显式降级时标为 structured，避免误导成「混合检索回退」
    det_mode = "structured" if (search_mode == "lexical_only" and not degraded_reason) else search_mode

    # 2. R15 口头查榜引导
    lb_cmds = conn_cfg.get("leaderboard_commands") or {}
    if any(w in q for w in ("多少分", "分数", "排名", "前百", "top100", "榜单", "排行榜", "第几名")) and not any(
        w in q for w in ("怎么打", "机制", "规则", "攻略", "弱点")
    ):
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

    # 3. TQ10 未来卡池硬闸 & 历史卡池（712509）& TQ9 当前卡池
    if any(pk in q for pk in _POOL_KEYWORDS):
        q_low = q.lower()
        asks_future = any(fk in q_low for fk in _FUTURE_POOL_HINTS) or bool(_FUTURE_POOL_RE.search(q_low))
        asks_past = any(pk2 in q_low for pk2 in _PAST_POOL_HINTS)
        # 只要问句中明确出现未来/复刻或历史/上期指向词，除非同时显式点名这期/当期/本期（如「这期和下期卡池」），
        # 否则句首「现在/目前/当前」（意为“截至目前”）一律不得覆盖未来或历史时态。
        if asks_future or asks_past:
            asks_current = bool(_CURRENT_POOL_STRICT_RE.search(q_low))
        else:
            asks_current = any(ck in q_low for ck in _CURRENT_POOL_HINTS)
        if asks_future and not asks_current:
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
        if asks_past and not asks_current:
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
            include_future_missing=asks_future,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
        )

    # 4. TQ5 兑换码（CDK）
    if any(w in q.lower() for w in ("兑换码", "礼包码", "cdk", "福利码", "激活码")):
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

    # 5. 精确 URL 直查（stellasora/<cid>.html）：显式附带具体文章链接时优先直查该篇，不被主题词截走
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

    # 6. TQ4 官方漫画与小剧场 / TQ3 表情包 / R8 材料 / R11 外部工具专题快捷路由
    topic_res = _query_curated_topics(
        conn,
        q,
        conn_cfg=conn_cfg,
        last_verified=wiki_ver,
        search_mode=det_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
    )
    if topic_res is not None:
        return topic_res

    # 6.5 裸问「队伍码」时明确拒发码并引导使用 stellasora_how，不被自身词面过滤误吞
    if "队伍码" in q and not any(k in q for k in ("水系", "火系", "地系", "风系", "光系", "暗系")):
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

    # 7. 多等级防交叉配对检查（区间比较与多轴混问不在此列，见 _is_range_comparison）
    fields, levels = _extract_fields_and_levels(q)
    if len(levels) >= 2 and not _is_range_comparison(q):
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

    # 8. 实体解析与容错澄清（长标题/合集优先 → 显式/默认形态 → 定制别名 → rapidfuzz/pypinyin）
    intents = _extract_structured_intents(q, fields, levels)
    talent_ords: Optional[List[int]] = intents["talent_ords"]
    asks_talent = bool(intents["asks_talent"])
    asks_cv = bool(intents["asks_cv"])
    asks_cv_table = bool(intents["asks_cv_table"])
    asks_art = bool(intents["asks_art"])
    asks_effect = bool(intents["asks_effect"])
    asks_sigil_pair = bool(intents["asks_sigil_pair"])
    asks_voice = any(w in q for w in ("语音", "台词"))
    wants_structured = bool(intents["wants_structured"])

    entities, fuzzy_cands = _resolve_entities(
        conn,
        q,
        conn_cfg=conn_cfg,
        user_aliases=user_aliases,
    )

    # 8.5 同名「秘纹 vs 怪物」消歧（例如 TQ1「翠煌之刃特效是啥」：708469 秘纹 vs 711586 怪物）
    if len(entities) > 1 and (asks_effect or any(fk.startswith("sigil.") for fk in fields)):
        sigil_ents = [e for e in entities if e["kind"] == "sigil"]
        if sigil_ents:
            entities = sigil_ents

    # 仅在确实是 1 个实体且同词有秘纹与非秘纹（如「翠煌之刃」别名可能只挂在了某一个实体上）时补查 alias 表找同名 sigil
    if entities and (asks_effect or any(fk.startswith("sigil.") for fk in fields)):
        if all(e["kind"] != "sigil" for e in entities):
            names = [norm_key(e["canonical_name"]) for e in entities if e.get("canonical_name")]
            if names:
                ph = ",".join("?" for _ in names)
                sig_hits = conn.execute(
                    f"SELECT DISTINCT e.entity_id, e.kind, e.canonical_name, e.content_id, e.entry_id "
                    f"FROM alias a JOIN entity e ON e.entity_id = a.entity_id "
                    f"WHERE a.alias_norm IN ({ph}) AND e.kind = 'sigil'",
                    names,
                ).fetchall()
                if sig_hits:
                    entities = [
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

    # 错字/音近仅作澄清（不瞎报数值/字段）
    if not entities and fuzzy_cands and wants_structured:
        cand_lines = []
        cand_urls = []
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

    # 8.8 明确问某角色 CV 但未解析到实体或相似候选：不穿透到全表 RAG，直接显式返回未收录（显式索要总表时返回配音表页）
    if not entities and asks_cv:
        cv_table_cid = int((conn_cfg.get("special_pages") or {}).get("cv_table_cid") or 727328)
        if asks_cv_table:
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

    # 8.6 礼物问句：只答具体道具名（正向/反向/默契点数），不进入泛化召回
    if intents.get("asks_gift"):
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

    # 9. 实体命中的确定性结构查询（TQ1 / TQ2 / TQ6 / TQ7 / TQ11 / TQ12 / 立绘 / 面板 / 合集）
    if entities and wants_structured:
        structured = _query_structured_on_entities(
            conn,
            q,
            entities=entities,
            fields=fields,
            levels=levels,
            talent_ords=talent_ords,
            asks_talent=asks_talent,
            asks_cv=asks_cv,
            asks_sigil_pair=asks_sigil_pair,
            asks_art=asks_art,
            asks_effect=asks_effect,
            conn_cfg=conn_cfg,
            last_verified=wiki_ver,
            search_mode=det_mode,
            degraded_reason=degraded_reason,
            stale_note=stale_note,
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

    # 10. 混合 RAG 召回（隔离 jieba + FTS5 BM25 + 可选向量 dense_candidates RRF）
    rag_mode = "lexical_only" if search_mode == "structured" else search_mode
    return _query_rag_hybrid(
        conn,
        q,
        entities=entities,
        fuzzy_cands=fuzzy_cands,
        conn_cfg=conn_cfg,
        allow_heart_key=("心钥" in q),
        asks_voice=asks_voice,
        dense_candidates=dense_candidates,
        last_verified=wiki_ver,
        search_mode=rag_mode,
        degraded_reason=degraded_reason,
        stale_note=stale_note,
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
        emoji_cid = int((conn_cfg.get("special_pages") or {}).get("emoji_collection_cid") or 719780)
        arow = conn.execute("SELECT title, source_url FROM article WHERE content_id=?", (emoji_cid,)).fetchone()
        if arow:
            links = conn.execute(
                "SELECT anchor_text, url FROM link_ref WHERE content_id=? AND link_kind='external' ORDER BY link_id",
                (emoji_cid,),
            ).fetchall()
            # 主题级扩展：「魔王酱/魔王」→「魔魔王」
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

    # 2) TQ4 官方漫画与小剧场（GameKee 游戏鉴赏页；复用实体规范化以剥离带空格/全半角的「涂鸦彩虹」，并排除人物特指）
    comics_topic = _official_comics_topic(conn_cfg)
    comics_url = _official_comics_url(comics_topic)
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

    # 3) R8 养成材料表（泛问）：只返回对应原页链接，不加啰嗦尾句
    if any(w in query for w in ("养成材料", "突破材料", "升阶材料", "升级材料", "材料表")):
        sp = conn_cfg.get("special_pages") or {}
        if any(w in query for w in ("秘纹", "专武")):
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

    # 4) R11 外部工具站点（心链 HeartLibrary / 剧情两站 / 立绘压缩包备用网站）
    if any(w in q_low for w in ("心链", "heartlibrary")):
        ecid = 702541
        return _external_tool_report(conn, ecid, "HeartLibrary（心链对话整理）", last_verified, search_mode, degraded_reason, stale_note)
    if any(w in q_low for w in ("立绘下载", "压缩包", "解包", "资源下载", "立绘资源", "cg下载", "备用网站")):
        ecid = 698913
        return _external_tool_report(conn, ecid, "备用网站（立绘/图片/OP/ED 资源下载）", last_verified, search_mode, degraded_reason, stale_note)
    if any(w in q_low for w in ("剧情顺序", "剧情档案", "看剧情", "剧情文本")):
        urls = []
        lines = []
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


# ---------------------------------------------------------------- 实体解析与容错


def _match_aliases_at_lengths(
    probe: str,
    index: Dict[str, Tuple[Dict[str, Any], ...]],
    lengths: Sequence[int],
    min_length: int,
) -> Tuple[List[Dict[str, Any]], int]:
    """按给定（降序、去重、仅含真实存在的别名长度）扫描 probe，返回 `(命中项, 命中长度)`。

    只切真实存在的别名长度，彻底消除 `range(len(probe), 0, -1)` 的 Θ(n²) 空切片；
    命中后立即返回最长那一层，与原「最长优先」语义一致。
    """
    for length in lengths:
        if length < min_length or length > len(probe):
            continue
        found: List[Dict[str, Any]] = []
        for start in range(0, len(probe) - length + 1):
            for item in index.get(probe[start:start + length], ()):
                if all(x["entity_id"] != item["entity_id"] for x in found):
                    found.append(item)
        if found:
            return found, length
    return [], 0


def _resolve_entities(
    conn: sqlite3.Connection,
    query: str,
    *,
    conn_cfg: Dict[str, Any],
    user_aliases: Optional[Dict[str, str]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    q_norm = norm_key(query)
    if not q_norm:
        return [], []

    # 应用用户定制别名（只读消费 overrides.aliases）
    aliases = user_aliases if user_aliases is not None else {}
    expanded_probes = [q_norm]
    for alias, official in aliases.items():
        an = norm_key(alias)
        on = norm_key(official)
        if an and on and an in q_norm:
            expanded_probes.append(q_norm.replace(an, on))

    gen = _runtime_generation(conn)
    by_alias_global = gen.by_alias_global
    by_alias_role_default = gen.by_alias_role_default

    # 探针窗口：正常问句完整扫描；超长文本截断到实体可能的跨度，保证最坏情况线性有界
    probes = [p[:_ENTITY_PROBE_MAX_CHARS] for p in expanded_probes if p]
    if not probes:
        return [], []

    # 1. 最长全局匹配（优先合集、完整长标题、完整角色/秘纹名，防止「魔王酱小剧场」被截成「魔王酱」）
    hits: List[Dict[str, Any]] = []
    matched_len = 0
    for probe in probes:
        found_at_len, found_len = _match_aliases_at_lengths(
            probe, by_alias_global, gen.global_lengths, matched_len
        )
        if found_at_len:
            matched_len = found_len
            for item in found_at_len:
                if all(x["entity_id"] != item["entity_id"] for x in hits):
                    hits.append(item)

    # 2. 若未命中长合集/长标题（matched_len <= 3 或空），核对角色默认规则（魔王/魔王酱→女，男魔王/魔王君→男）
    if matched_len <= 3:
        for probe in probes:
            role_hits, role_len = _match_aliases_at_lengths(
                probe, by_alias_role_default, gen.role_lengths, max(2, matched_len)
            )
            if role_hits:
                # 默认角色规则只在没有更长合集/标题时生效
                hits = role_hits
                matched_len = role_len
                break

    # 3. 同族并列特例（R4，由 connections.sibling_groups 驱动）：裸称「尘沙」未显式指明
    #    原版/源初/艾琳娜时并列原版尘沙与尘沙(源初)，不擅自二选一。
    for group in conn_cfg.get("sibling_groups") or []:
        if not isinstance(group, dict):
            continue
        trigger_cid = group.get("trigger_content_id")
        member_cids = [int(c) for c in (group.get("member_content_ids") or [])]
        if trigger_cid is None or not member_cids:
            continue
        if not any(h["content_id"] == int(trigger_cid) for h in hits):
            continue
        excludes = [str(k) for k in (group.get("exclude_if_keywords") or [])]
        if any(k in q_norm for k in excludes):
            continue
        for member_cid in member_cids:
            if member_cid == int(trigger_cid) or any(h["content_id"] == member_cid for h in hits):
                continue
            member_row = conn.execute(
                "SELECT entity_id, kind, canonical_name, content_id, entry_id FROM entity WHERE content_id=?",
                (member_cid,),
            ).fetchone()
            if not member_row:
                continue
            hits.append(
                {
                    "entity_id": int(member_row["entity_id"]),
                    "kind": member_row["kind"],
                    "canonical_name": member_row["canonical_name"],
                    "content_id": int(member_row["content_id"]),
                    "entry_id": member_row["entry_id"],
                    "origin": "sibling_expand",
                    "scope": "global",
                }
            )

    # 4. 同名多实体消歧：优先保留正式图鉴（旅人/秘纹/NPC/合集/怪物），不把同名攻略短文混入；
    #    但若同名里既有正式非怪物实体又有怪物，按原逻辑并存留待下游 asks_effect 再精细筛选。
    if len(hits) > 1:
        formal = [h for h in hits if h["kind"] in ("traveler", "sigil", "npc", "collection", "monster")]
        if formal:
            hits = formal

    # 5. 非特例多形态默认原版（如裸称科洛妮丝/薇洛等，仅在同时有原版与带括号形态且问句未写括号形态词时生效）
    if len(hits) > 1 and not any(h["content_id"] in (700279, 728992) for h in hits):
        bases = [h for h in hits if "(" not in h["canonical_name"] and "（" not in h["canonical_name"]]
        if len(bases) == 1 and not any(k in q_norm for k in ("新春", "盛夏", "圣夜", "源初", "男", "女")):
            # 注意薇洛(715279 NPC vs 713800 薇洛(盛夏) 旅人)：若 ask_art 或问是谁，两者各有身份保留；否则仅在同 kind 多形态默认原版
            same_kind_bases = [b for b in bases if any(h["kind"] == b["kind"] and h is not b for h in hits)]
            if same_kind_bases:
                hits = same_kind_bases

    if hits:
        return hits, []

    # 6. rapidfuzz + pypinyin 容错纠错（不静默猜测，返回候选供澄清）
    probe_text = norm_key(_STRIP_FOR_PROBE_RE.sub("", query))
    if not probe_text or len(probe_text) < 2:
        return [], []
    fuzzy = _fuzzy_pinyin_candidates(probe_text, gen.fuzzy_pool)
    return [], fuzzy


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
    完整范围，`1命和3命` 这类并列也要两段都给。旧实现只 `.search()` 取
    第一个命中，把范围问题塌缩成"第 1 命"，是事实丢失的独立成因之一。
    """
    ords: set = set()
    for match in _TALENT_ORD_RANGE_RE.finditer(query):
        start = _parse_cn_or_int(match.group(1))
        end = _parse_cn_or_int(match.group(2))
        if start is None or end is None:
            continue
        if start > end:
            start, end = end, start
        ords.update(range(start, end + 1))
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
            if field_key == "traveler.potential":
                potential_name = row_extra.get("name") or ""
                if potential_name:
                    prefix = f"{cname} {label}「{potential_name}」"
            gate = what_query.gate_text(row_extra)
            line = f"- {prefix}：{row['value_text']}"
            if gate:
                line += f"（音符门槛：{gate}）"
            u = _url_for_cid(conn, row["content_id"])
            urls.append(u)
            facts_lines.append(f"{line}（{u}）")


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
) -> Optional[QueryReport]:
    facts_lines: List[str] = []
    urls: List[str] = []
    notes: List[str] = []
    cids: List[int] = []
    subjects: List[str] = []
    any_paired_sigil = False
    has_sigil_entity = any(e["kind"] == "sigil" for e in entities)
    talent_requested = (
        asks_talent
        if asks_talent is not None
        else (talent_ords is not None or any(w in query for w in ("天赋", "命座", "星魂")))
    )
    cv_table_cid = int(((conn_cfg or {}).get("special_pages") or {}).get("cv_table_cid") or 727328)

    for ent in entities:
        eid = ent["entity_id"]
        cid = ent.get("content_id")
        cname = ent["canonical_name"]
        subjects.append(cname)
        if cid:
            cids.append(cid)

        # 1) TQ12 第 N 天赋（N 命 / 天赋 / 命座 / 星魂）
        if talent_requested:
            if talent_ords is not None:
                placeholders = ", ".join("?" * len(talent_ords))
                rows = conn.execute(
                    "SELECT ordinal, value_text, extra_json, content_id FROM fact "
                    f"WHERE entity_id=? AND field_key='skill.talent' AND ordinal IN ({placeholders}) "
                    "ORDER BY ordinal",
                    (eid, *talent_ords),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT ordinal, value_text, extra_json, content_id FROM fact "
                    "WHERE entity_id=? AND field_key='skill.talent' ORDER BY ordinal",
                    (eid,),
                ).fetchall()
            for r in rows:
                ex = json.loads(r["extra_json"]) if r["extra_json"] else {}
                tname = ex.get("name") or ""
                u = _url_for_cid(conn, r["content_id"])
                urls.append(u)
                facts_lines.append(
                    f"- {cname} 第{r['ordinal']}天赋" + (f"「{tname}」" if tname else "") + f"：{r['value_text']}（{u}）"
                )
            if not rows:
                if cid:
                    urls.append(_url_for_cid(conn, cid))
                if talent_ords is not None:
                    avail_rows = conn.execute(
                        "SELECT DISTINCT ordinal FROM fact "
                        "WHERE entity_id=? AND field_key='skill.talent' ORDER BY ordinal",
                        (eid,),
                    ).fetchall()
                    avail_ords = [str(ar["ordinal"]) for ar in avail_rows]
                    if avail_ords:
                        asked = "、".join(str(n) for n in talent_ords)
                        notes.append(
                            f"{cname} 没有第{asked}天赋（共收录 {len(avail_ords)} 个天赋：{', '.join(avail_ords)}）"
                        )
                    else:
                        notes.append(f"{cname} 暂未收录天赋/命座数据")
                else:
                    notes.append(f"{cname} 暂未收录天赋/命座数据")

        # 2) TQ11 声优（CV）
        if asks_cv:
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

        # 3) TQ6/TQ7 专武 / 卡池配套秘纹（仅角色实体查询；秘纹自身交由下游 asks_effect 展开）
        if asks_sigil_pair and cid is not None and ent["kind"] in ("traveler", "npc"):
            pairs = conn.execute(
                "SELECT DISTINCT sigil_name, sigil_cid, raw_period, source_cid FROM pool_pair "
                "WHERE character_cid=? ORDER BY pair_id",
                (cid,),
            ).fetchall()
            if pairs:
                any_paired_sigil = True
                if cid:
                    urls.append(_url_for_cid(conn, cid))
                for pr in pairs:
                    p_url = _url_for_cid(conn, pr["source_cid"])
                    urls.append(p_url)
                    s_url = _url_for_cid(conn, pr["sigil_cid"]) if pr["sigil_cid"] else ""
                    if s_url:
                        urls.append(s_url)
                    facts_lines.append(
                        f"- {cname}的卡池配套秘纹（玩家常称专武）：《{pr['sigil_name']}》（卡池 {pr['raw_period']}，出自《角色卡池一览》{p_url}）"
                    )
                    if pr["sigil_cid"]:
                        sig_eid_row = conn.execute("SELECT entity_id FROM entity WHERE content_id=?", (pr["sigil_cid"],)).fetchone()
                        if sig_eid_row:
                            _append_sigil_effect_lines(
                                conn,
                                sigil_entity_id=sig_eid_row["entity_id"],
                                sigil_cid=int(pr["sigil_cid"]),
                                prefix="  · ",
                                facts_lines=facts_lines,
                                notes=notes,
                            )
            elif ent["kind"] == "traveler" or any(w in query for w in ("专武", "配套秘纹", "专属秘纹")):
                notes.append(f"{cname} 在《角色卡池一览》（712509）中暂无配套UP秘纹记录")

        # 4) 立绘 / 图鉴入口（715262 等）
        if asks_art and cid is not None:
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

        # 5) TQ1 秘纹特效 / 效果（展开主位 + 辅位）；仅当未查到配套秘纹且非查询天赋时才提示非秘纹
        if asks_effect and not fields:
            if ent["kind"] == "sigil" and cid is not None:
                u = _url_for_cid(conn, cid)
                urls.append(u)
                _append_sigil_effect_lines(
                    conn,
                    sigil_entity_id=eid,
                    sigil_cid=int(cid),
                    prefix=f"- {cname} ",
                    facts_lines=facts_lines,
                    notes=notes,
                )
            elif (
                not any_paired_sigil
                and not has_sigil_entity
                and not talent_requested
            ):
                kind_lbl = _KIND_CN.get(ent["kind"], ent["kind"])
                notes.append(f"{cname} 属于{kind_lbl}，不是秘纹；若询问的是秘纹或魔物信息请核对名称")

        # 6) 明确字段 / 面板等级：等级按字段的等级轴裁定（与精确链同一套规则）
        level_plan = what_query.plan_levels(
            fields, levels, what_query.strip_note_levels(query)
        )
        max_tier = any(word in query for word in ("满叠", "满级", "最高档", "最高级"))
        note_levels = what_query.parse_note_levels(query)
        for fk in fields:
            if fk == "age":
                notes.append("该板块未标注年龄字段；生日不能当年龄使用")
                continue
            if fk in what_query.GIFT_FIELDS:
                gift = what_query.answer_gift_question(
                    conn, query, subject=cname, polarity="hate" if fk.endswith("hate") else "prefer"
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
            if fk == "monster.weakness" and ent["kind"] == "monster" and cid is not None:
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
            rows = conn.execute(
                "SELECT field_key, qualifier, value_text, extra_json, content_id, ordinal"
                " FROM fact WHERE entity_id=? AND field_key=? ORDER BY ordinal",
                (eid, fk),
            ).fetchall()
            if rows:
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
            if fk in ("sigil.main_effect", "sigil.sub_effect") and ent["kind"] != "sigil":
                if not any_paired_sigil and not has_sigil_entity:
                    kind_lbl = _KIND_CN.get(ent["kind"], ent["kind"])
                    notes.append(
                        f"{cname} 属于{kind_lbl}，没有秘纹{flabel}；若查询专武/配套秘纹请说明「专武」或提供秘纹名称"
                    )
            else:
                notes.append(f"{cname} 暂未收录{flabel}信息")
            if cid:
                urls.append(_url_for_cid(conn, cid))

    if not facts_lines and not notes:
        return None
    status = "ok" if facts_lines else "not_found"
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


def _available_levels(conn: sqlite3.Connection, entity_id: int) -> List[int]:
    out = set()
    for r in conn.execute("SELECT DISTINCT qualifier FROM fact WHERE entity_id=? AND qualifier LIKE 'level:%'", (entity_id,)):
        s = r["qualifier"].split(":", 1)[1]
        if s.isdigit():
            out.add(int(s))
    return sorted(out)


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
        "SELECT heading_path, body FROM rag_chunk WHERE content_id=? ORDER BY chunk_id LIMIT 3",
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
        evidence_excerpts=[f"[{rc['heading_path'] or title}] {rc['body']}" for rc in rchunks],
    )


# ---------------------------------------------------------------- 混合 RAG 召回


def _expand_rag_query(query: str, conn_cfg: Dict[str, Any]) -> str:
    parts = [query]
    for item in conn_cfg.get("concept_glossary") or []:
        if isinstance(item, dict) and item.get("relation") == "exact":
            al = str(item.get("alias") or "")
            ca = str(item.get("canonical") or "")
            if al and al in query and ca:
                parts.append(ca)
    return " ".join(parts)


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
) -> QueryReport:
    # 1) 稀疏 BM25 召回（使用本代隔离 jieba 词典；tokenizer 走按代缓存，不每次读全表重建）
    tokenizer = _runtime_generation(conn).tokenizer
    expanded_q = _expand_rag_query(query, conn_cfg)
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
                   rd.title, rd.doc_kind, rd.source_url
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
        evidence_excerpts.append(prefix + str(row['body']))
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
