# -*- coding: utf-8 -*-
"""stellasora_what 离线解析：详情原文 → 可入库的结构化事实。

两种顶层形状分派（实测 2026-11-25 快照，722 篇）：

- 节点数组（680 篇）：ProseMirror 风格富文本 + `illustrated-book` 结构化块。
- `__tjMeta` / `pages` 对象（42 篇）：Live2D 立绘设计稿。`pages[i]` 有 `data`（PC）与
  `wapData`（移动）两份**不同**的设计稿（实测 42/42 两份 JSON 长度都不同），必须
  分别保留来源；`content_live_2d` 是 JSON 字符串（立绘资源），`content_bg` /
  `content_wap_bg` 是页面背景。

解析纪律（与计划 §3、§4 对应）：

- `source_path` 一律 JSON Pointer，可回原文复核；不做「见标题就归事实」的猜测。
- 媒体每一处真实出现都保留：同一 URL 出现在正文与立绘分组是两条记录。遍历本身
  只走一次，不用 id() 去重（那会连带删掉真实重复位置）。
- 媒体角色（`role`）只由路径/实际结构/标注证据判定。结构不足以判定时写
  `unknown` + `needs_review`，不按 `image_num`、像素尺寸或「唯一 image 节点」推断。
- 可提取文字为空但结构可枚举 → `media_only`（合法状态，不是失败）；结构缺失或
  解析中断 → `partial_parse`；未知顶层/坏 JSON 各自独立状态，不与「未收录」混用。
- 不从图片内容推数值：图只登记位置与用途，数值一律来自文字叶。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import parse_qs, urlsplit
import hashlib
import json
import re
import sys

if __package__:
    from . import what_sigil_contract
else:
    _HERE = Path(__file__).resolve().parent
    if str(_HERE) not in sys.path:
        sys.path.insert(0, str(_HERE))
    import what_sigil_contract  # noqa: E402

SigilParseError = what_sigil_contract.SigilParseError

# ---------------------------------------------------------------- 状态与角色枚举

STATUS_OK = "ok"
STATUS_MEDIA_ONLY = "media_only"
STATUS_PARTIAL = "partial_parse"
STATUS_EMPTY = "empty_content"
STATUS_NO_TEXT = "no_extractable_text"   # 结构可枚举，但既无文字也无媒体
STATUS_BAD_JSON = "bad_json"
STATUS_UNKNOWN_SCHEMA = "unknown_schema"
STATUS_SIGIL_ERROR = "sigil_parse_error"

SCHEMA_ARRAY = "prosemirror"
SCHEMA_TJMETA = "tjmeta"

ROLE_BODY = "body_image"
ROLE_ICON = "inline_icon"
ROLE_ART = "character_art"
ROLE_BANNER = "card_banner"
ROLE_NAV = "nav_decoration"
ROLE_UNKNOWN = "unknown"

# 非图片媒体的角色：**不进入 body_image 统计**。`role` 的语义是「这张图用来干什么」，
# 音频/视频/模型/页面背景/外站嵌入不是这张图的用途，混进 body_image 会让
# 「正文图有多少」这个数字失真。
ROLE_AUDIO_ASSET = "audio_asset"
ROLE_VIDEO_ASSET = "video_asset"
ROLE_LIVE2D_ASSET = "live2d_asset"
ROLE_PAGE_BACKGROUND = "page_background"
ROLE_EMBED = "external_embed"

JUDGED = "judged"
UNJUDGED = "unjudged"
NEEDS_REVIEW = "needs_review"

# 媒体 kind：只有 image/album 可能是攻略正文图；audio/video 是同位置媒体；
# live2d/background/icon_svg 是资源或装饰，永不当作攻略正文图。
KIND_IMAGE = "image"
KIND_ALBUM = "album"
KIND_AUDIO = "audio"
KIND_VIDEO = "video"
KIND_LIVE2D = "live2d"
KIND_BACKGROUND = "background"
KIND_EMBED = "embed"

# 只有这些 kind 进入「可发送图片」候选池
SENDABLE_KINDS = (KIND_IMAGE, KIND_ALBUM)

# 页签/立绘位的“资产角色”按**真实文件类型**定：mp4 不是图片，不能标成 character_art
_KIND_ASSET_ROLE = {
    KIND_IMAGE: ROLE_ART,
    KIND_ALBUM: ROLE_ART,
    KIND_AUDIO: ROLE_AUDIO_ASSET,
    KIND_VIDEO: ROLE_VIDEO_ASSET,
    KIND_LIVE2D: ROLE_LIVE2D_ASSET,
    KIND_BACKGROUND: ROLE_PAGE_BACKGROUND,
    KIND_EMBED: ROLE_EMBED,
}


def _asset_role_for(kind: str) -> str:
    return _KIND_ASSET_ROLE.get(kind, ROLE_UNKNOWN)

# ---------------------------------------------------------------- illustrated-book

# skill-info 块标题 → field_key。命名不一致的归一在此集中，避免散落在遍历里。
_SKILL_FIELD = {
    "主位效果": "sigil.main_effect",
    "辅位效果": "sigil.sub_effect",
    "天赋": "skill.talent",
    "档案": "skill.file",
    "收录语": "skill.quote",
    "秘纹故事": "sigil.story",
    "逸闻笔记": "skill.anecdote",
    "员工手册": "skill.manual",
}

# character-profile 的 attrList 标题 → field_key（薪资/俸禄 归一到 salary）
_PROFILE_FIELD = {
    "生日": "birthday",
    "所属": "affiliation",
    "武器": "weapon",
    "地址": "address",
    "经验": "experience",
    "薪资": "salary",
    "俸禄": "salary",
    "技能": "profile.skill_note",
}

# audio-info 标题为「基本信息」的是秘纹元信息容器，不是语音（实测 106 篇）
_AUDIO_META_TITLE = "基本信息"
# 上游未填分组名时的占位串，不能当真实分组标签
_AUDIO_PLACEHOLDER_GROUPS = ("分组标题1",)

_HEADER_TYPES = ("header1", "header2", "header3")

# 面板指标的中文标签 → 规范 field_key 后缀。落库用规范名，原文标签另存 extra.label，
# 这样 planner 传 `stat.attack` 与用户看到的「攻击」指向同一条事实。
_STAT_KEYS = {
    "生命": "hp",
    "生命值": "hp",
    "攻击": "attack",
    "攻击力": "attack",
    "防御": "defense",
    "防御力": "defense",
    "暴击率": "crit_rate",
    "暴击伤害": "crit_dmg",
    "韧性": "toughness",
    "绝招伤害": "ult_damage",
    "技能伤害": "skill_damage",
    "普攻伤害": "normal_damage",
}
_ELEMENT_STAT = {"水": "water", "火": "fire", "地": "earth", "风": "wind",
                 "光": "light", "暗": "dark"}


def stat_field_key(label: str) -> str:
    """面板指标 → `stat.<规范名>`；未知标签退化成原文标签，不虚构英文名。"""
    key = _STAT_KEYS.get(label)
    if key:
        return f"stat.{key}"
    m = re.fullmatch(r"([水火地风光暗])系伤害", label)
    if m:
        return f"stat.element_damage.{_ELEMENT_STAT[m.group(1)]}"
    return f"stat.{label}"


# 目录第一段是**真实顶层分区**（实测 9 个）。第二段有的只是页面 UI 提示
# （250 篇怪物页的「建议使用PC端或手机横屏查看」），不能当分类。
# 顶层原名 → 展示用类别名（保留 tree_path 原值作证据）。
_SECTION_CATEGORY = {
    "旅人图鉴": "旅人图鉴",
    "NPC/卫星图鉴": "NPC",
    "秘纹图鉴": "秘纹",
    "怪物图鉴": "怪物",
    "攻略区": "攻略区",
    "剧情区": "剧情区",
    "二创区": "二创区",
    "游戏鉴赏": "游戏鉴赏",
}
# 只做兜底防御：万一顶层本身写着提示语，也不当分类
_HINT_SEG_RE = re.compile(r"建议使用|横屏|PC端|手机端|手机查看|手机浏览")


# 顶层节点名可能自带斜杠（实测 `NPC/卫星图鉴`），按**前缀**匹配而不是按段切分，
# 否则 '/NPC/卫星图鉴/NPC/卫星图鉴/波西亚' 会被切成 ['NPC','卫星图鉴',…] 认错。
_TOP_PREFIXES = sorted(_SECTION_CATEGORY, key=len, reverse=True)


def _category_from_tree(tree_path: Optional[str]) -> Optional[str]:
    """category 取**真实顶层分区**；目录缺失 → None（不猜、不拿标题/提示顶替）。"""
    if not tree_path:
        return None
    for top in _TOP_PREFIXES:
        if _HINT_SEG_RE.search(top):
            continue
        if tree_path == f"/{top}" or tree_path.startswith(f"/{top}/"):
            return _SECTION_CATEGORY[top]
    return None

_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")

# `content_live_2d` 是"装着 JSON 的字符串"，指针必须经过 `:parsed` 才走得通
_EMBEDDED_LIVE2D = "/content_live_2d:parsed"
_EMBEDDED_MARK = ":parsed"


def _esc(key: str) -> str:
    """JSON Pointer 转义（RFC 6901）。"""
    return str(key).replace("~", "~0").replace("/", "~1")


def _ptr(parent: str, key: Any) -> str:
    return f"{parent}/{_esc(str(key))}"


# ---------------------------------------------------------------- 数据类


@dataclass(slots=True)
class Chunk:
    source_path: str
    heading: str
    body: str
    block_kind: str


@dataclass(slots=True)
class Fact:
    field_key: str
    qualifier: str
    ordinal: int
    source_path: str
    value_text: str
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class MediaRef:
    source_path: str
    ordinal: int
    kind: str
    url: str
    role: str
    role_evidence: str
    role_status: str
    group_label: Optional[str] = None
    locale: Optional[str] = None
    label: Optional[str] = None
    node_path: Optional[str] = None
    side: Optional[str] = None
    equivalent_text: Optional[str] = None


@dataclass(slots=True)
class Term:
    lookup_text: str
    lang: str
    display_term: str
    meaning_text: str
    translation_text: Optional[str]
    source_path: str


@dataclass(slots=True)
class Note:
    """结构性观察：区分「未知/坏结构」「缺关键字段」「仅媒体」的显式记录。"""

    code: str
    source_path: str
    detail: str


@dataclass(slots=True)
class BlockLoc:
    """结构块的位置与标题（回答「这个字段出自哪个块」时用，不是事实本身）。"""

    block_type: str
    title: str
    content_id_path: str
    spec_pointer: str


@dataclass(slots=True)
class LinkRef:
    """正文、表格单元格及外站播放器嵌入中的结构化链接。"""

    source_path: str
    link_kind: str              # internal_article | internal_section | bilibili_video | external
    anchor_text: str
    url: str
    raw_url: str = ""
    target_cid: Optional[int] = None
    target_entry_id: Optional[int] = None
    table_row: Optional[int] = None
    table_col: Optional[int] = None
    heading: str = ""


@dataclass(slots=True)
class PoolPairRecord:
    """712509《角色卡池一览》的结构化角色-配套秘纹记录。"""

    character_name: str
    sigil_name: str
    raw_period: str
    start_date: Optional[str]
    end_date: Optional[str]
    is_rerun: bool
    source_path: str
    section_label: str = ""


@dataclass(slots=True)
class CvRecord:
    """727328《各角色配音人员表》的结构化 CV 记录。"""

    role_name: str
    cv_zh: Optional[str]
    cv_ja: Optional[str]
    source_path: str


@dataclass(slots=True)
class ParsedArticle:
    content_id: int
    title: str                      # detail.title 原值（可能为空串）
    title_alt: Optional[str]        # 独立证据得到的题名（如 pages[0].title）
    title_alt_source: Optional[str]
    summary: Optional[str]
    type: Optional[int]
    category: Optional[str]
    tree_path: Optional[str]
    list_entry_id: Optional[int]
    detail_updated_at: Optional[int]
    list_updated_at: Optional[int]
    word_count: Optional[int]
    image_num: Optional[int]
    schema: Optional[str]
    status: str
    source_url: str
    raw_sha256: str
    raw_gzip: bytes
    entity_kind: str
    entity_name: str
    entity_name_source: str
    chunks: List[Chunk] = field(default_factory=list)
    facts: List[Fact] = field(default_factory=list)
    media: List[MediaRef] = field(default_factory=list)
    terms: List[Term] = field(default_factory=list)
    links: List[LinkRef] = field(default_factory=list)
    pool_pairs: List[PoolPairRecord] = field(default_factory=list)
    cv_rows: List[CvRecord] = field(default_factory=list)
    levels: List[int] = field(default_factory=list)
    stat_labels: List[str] = field(default_factory=list)
    blocks: List[BlockLoc] = field(default_factory=list)
    notes: List[Note] = field(default_factory=list)
    links_internal: int = 0
    links_external: int = 0
    icon_svg: int = 0
    dual_side_text_equal: Optional[bool] = None

    @property
    def display_title(self) -> str:
        return self.title or self.title_alt or ""


# ---------------------------------------------------------------- 文本工具


def rich_text(node: Any) -> str:
    """富文本叶 → 纯文本。相邻叶之间不插空格（中文无词边界）。"""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(rich_text(x) for x in node)
    if isinstance(node, dict):
        t = node.get("text")
        if isinstance(t, str):
            return t
        if node.get("type") in ("image", "image-album", "audio", "video"):
            return ""
        for key in ("children", "data"):
            sub = node.get(key)
            if isinstance(sub, (list, dict)):
                return rich_text(sub)
        return ""
    return ""


def editor_text(value: Any) -> str:
    """`simpleEditor` / 富文本容器 → 纯文本。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if value.get("type") in ("simpleEditor", "paragraph") or "data" in value:
            return rich_text(value.get("data") if "data" in value else value)
        return rich_text(value)
    if isinstance(value, list):
        return "".join(editor_text(x) for x in value)
    return ""


def editor_paragraphs(value: Any) -> List[Any]:
    """`simpleEditor` → 其 `data` 段落列表；形状不合规时返回空列表。"""
    if isinstance(value, dict):
        data = value.get("data")
        if isinstance(data, list):
            return data
    elif isinstance(value, list):
        return value
    return []


def _norm_space(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _editor_para_path(base: str, field: str, index: int) -> str:
    """富文本容器里第 index 段的完整 JSON Pointer：`<base>/<field>/data/<index>`。"""
    return _ptr(_ptr(_ptr(base, field), "data"), index)


def _url_class(url: str) -> str:
    low = url.lower()
    if "/live2d/" in low or re.search(
        r"\.(moc3|model3\.json|physics3\.json|motion3\.json|cdi3\.json|exp3\.json"
        r"|pose3\.json|userdata3\.json)$",
        low,
    ):
        return KIND_LIVE2D
    if re.search(r"\.(ogg|mp3|wav|m4a|aac|flac|opus)(\?|$)", low):
        return KIND_AUDIO
    if re.search(r"\.(mp4|webm|mov|mkv|m3u8|flv)(\?|$)", low):
        return KIND_VIDEO
    return KIND_IMAGE


# ---------------------------------------------------------------- 解析主体


_URL_STRIP_RE = re.compile(r"https?://\S+")
_TEAM_CODE_RE = re.compile(r"[A-Za-z0-9+/]{36}={0,2}")
_BVID_RE = re.compile(r"^BV[0-9A-Za-z]{10}$")
_GAMEKEE_ARTICLE_URL_RE = re.compile(r"gamekee\.com/stellasora/(\d+)\.html", re.I)
_GAMEKEE_SECOND_URL_RE = re.compile(r"gamekee\.com/stellasora/second/(\d+)", re.I)


def _contains_team_code(text: str) -> bool:
    if not text:
        return False
    if "队伍码" in text:
        return True
    no_urls = _URL_STRIP_RE.sub(" ", text)
    return bool(_TEAM_CODE_RE.search(no_urls))


class _IframeSrcParser(HTMLParser):
    """只解析 iframe 标签的 src 属性，绝不执行 HTML。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.iframe_src: str = ""

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag.lower() == "iframe" and not self.iframe_src:
            for k, v in attrs:
                if k.lower() == "src" and isinstance(v, str):
                    self.iframe_src = v.strip()
                    break


def _extract_iframe_src(html_text: str) -> str:
    """从 HTML 片段里取第一个 iframe 的 src。

    Python 3 的 `HTMLParser` 对畸形 HTML 容错（只做词法扫描，不校验嵌套），因此这里
    不吞异常：入参不是字符串或为空才返回空串，真正的解析异常照常上抛。
    """
    if not isinstance(html_text, str) or not html_text:
        return ""
    parser = _IframeSrcParser()
    parser.feed(html_text)
    parser.close()
    return parser.iframe_src


def normalize_bilibili_embed_url(raw_src: str) -> Optional[str]:
    """白名单解析 player.bilibili.com URL → 标准 HTTPS 播放页链接；非白名单或参数非法返回 None。"""
    src = (raw_src or "").strip()
    if not src:
        return None
    if src.startswith("//"):
        src = "https:" + src
    try:
        parsed = urlsplit(src)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    host = (parsed.hostname or "").lower()
    if host != "player.bilibili.com":
        return None
    if not (parsed.path or "").startswith("/player.html"):
        return None
    qs = parse_qs(parsed.query)
    bvid_list = qs.get("bvid") or []
    aid_list = qs.get("aid") or []
    p_list = qs.get("p") or []

    page_suffix = ""
    if p_list:
        p_raw = p_list[0].strip()
        if not p_raw.isdigit() or int(p_raw) < 1:
            return None
        if int(p_raw) > 1:
            page_suffix = f"?p={int(p_raw)}"

    if bvid_list:
        bvid = bvid_list[0].strip()
        if _BVID_RE.match(bvid):
            return f"https://www.bilibili.com/video/{bvid}{page_suffix}"
        return None
    if aid_list:
        aid = aid_list[0].strip()
        if aid.isdigit() and int(aid) > 0:
            return f"https://www.bilibili.com/video/av{int(aid)}{page_suffix}"
    return None


def _normalize_http_url(raw_url: Any) -> Optional[str]:
    if not isinstance(raw_url, str):
        return None
    url = raw_url.strip()
    if not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    return url


class _Ctx:
    """一次解析的累积状态（标题栈、序号计数、队伍码隔离与表格坐标）。"""

    def __init__(self, art: ParsedArticle) -> None:
        self.art = art
        self.headings: List[str] = []
        self.fact_seq: Dict[Tuple[str, str], int] = {}
        self.used_ordinals: Dict[Tuple[str, str], Set[int]] = {}
        self.struct_errors = 0
        # 文章头图/署名区：首个章节标题、分隔线或结构化块之前的区域。
        # 这个区域里的独立图片实测是署名横幅（728502 的 710×189），结构不足以判成正文图。
        self.preamble_open = True
        # 正在解析「嵌套在其它字段里的块」的层数：此时只收文本与媒体，不登记事实
        self.nested_depth = 0
        # how 攻略页尾部的「队伍码」区域：只归 how，what 投影层不收取其正文、事实或链接
        self.in_team_code_zone = False
        self.table_row: Optional[int] = None
        self.table_col: Optional[int] = None
        # GameKee 秘纹效果块：按 (cid, axis) 验重与计顺序，绝不跨轴判重
        self.sigil_keys_by_axis: Dict[str, Set[str]] = {}
        self.sigil_axis_ordinals: Dict[str, int] = {}
        self.sigil_block_seq: Dict[str, int] = {}

    def heading(self) -> str:
        return " / ".join(h for h in self.headings if h)

    def note(self, code: str, path: str, detail: str) -> None:
        self.art.notes.append(Note(code, path, detail))

    def add_chunk(self, path: str, body: str, block_kind: str) -> None:
        if self.in_team_code_zone:
            return
        body = body.strip()
        if not body or _contains_team_code(body):
            return
        self.art.chunks.append(Chunk(path, self.heading(), body, block_kind))

    def add_fact(
        self,
        field_key: str,
        value_text: str,
        path: str,
        *,
        qualifier: str = "",
        extra: Optional[Dict[str, Any]] = None,
        ordinal_override: Optional[int] = None,
    ) -> None:
        if self.in_team_code_zone:
            return
        value_text = value_text.strip()
        if not value_text:
            return
        if self.nested_depth:
            # 嵌套块里的事实已在原块登记过；再登记一次会让「语音条数」这类计数翻倍
            return
        key = (field_key, qualifier)
        used = self.used_ordinals.setdefault(key, set())
        if ordinal_override is not None and ordinal_override > 0 and ordinal_override not in used:
            ordinal = ordinal_override
            self.fact_seq[key] = max(self.fact_seq.get(key, 0), ordinal)
        else:
            seq = self.fact_seq.get(key, 0) + 1
            while seq in used:
                seq += 1
            self.fact_seq[key] = seq
            ordinal = seq
        used.add(ordinal)
        self.art.facts.append(
            Fact(
                field_key=field_key,
                qualifier=qualifier,
                ordinal=ordinal,
                source_path=path,
                value_text=value_text,
                extra=extra or {},
            )
        )

    def add_link(
        self,
        raw_url: Any,
        path: str,
        anchor_text: str = "",
        *,
        link_kind: Optional[str] = None,
        canonical_url: Optional[str] = None,
    ) -> None:
        if self.in_team_code_zone:
            return
        norm = canonical_url or _normalize_http_url(raw_url)
        if not norm:
            return
        target_cid: Optional[int] = None
        target_entry_id: Optional[int] = None
        kind = link_kind
        if kind is None:
            m_art = _GAMEKEE_ARTICLE_URL_RE.search(norm)
            m_sec = _GAMEKEE_SECOND_URL_RE.search(norm)
            if m_art:
                kind = "internal_article"
                target_cid = int(m_art.group(1))
            elif m_sec:
                kind = "internal_section"
                target_entry_id = int(m_sec.group(1))
            else:
                kind = "external"
        anchor = " ".join(str(anchor_text or "").split())
        if _contains_team_code(anchor):
            return
        self.art.links.append(
            LinkRef(
                source_path=path,
                link_kind=kind,
                anchor_text=anchor,
                url=norm,
                raw_url=str(raw_url or "").strip(),
                target_cid=target_cid,
                target_entry_id=target_entry_id,
                table_row=self.table_row,
                table_col=self.table_col,
                heading=self.heading(),
            )
        )

    def add_media(
        self,
        url: str,
        path: str,
        ordinal: int,
        *,
        kind: str,
        role: str,
        evidence: str,
        status: str,
        group_label: Optional[str] = None,
        locale: Optional[str] = None,
        label: Optional[str] = None,
        node_path: Optional[str] = None,
        side: Optional[str] = None,
        equivalent_text: Optional[str] = None,
    ) -> None:
        url = (url or "").strip()
        if not url:
            return
        self.art.media.append(
            MediaRef(
                source_path=path,
                ordinal=ordinal,
                kind=kind,
                url=url,
                role=role,
                role_evidence=evidence,
                role_status=status,
                group_label=group_label,
                locale=locale,
                label=label,
                node_path=node_path,
                side=side,
                equivalent_text=equivalent_text,
            )
        )


def _entity_from_tree(
    content_id: int, tree_path: Optional[str], title: str
) -> Tuple[str, str, str]:
    """实体种类与名称：优先目录树（真实归属证据），否则用文章题名。"""
    if tree_path:
        segs = [s for s in tree_path.split("/") if s]
        top = segs[0] if segs else ""
        name = segs[-1] if segs else title
        kind = {
            "旅人图鉴": "traveler",
            "秘纹图鉴": "sigil",
            "怪物图鉴": "monster",
            "NPC": "npc",
        }.get(top, "article")
        return kind, name, f"tree:{tree_path}"
    if title:
        return "article", title, "detail.title"
    return "article", "", "missing"


def _parse_detail_core(
    detail: Dict[str, Any],
    *,
    tree_path: Optional[str] = None,
    list_item: Optional[Dict[str, Any]] = None,
    list_updated_at: Optional[int] = None,
    catch_sigil_error: bool = False,
) -> ParsedArticle:
    """解析一份 `/v1/content/detail/{id}` 响应体（`data` 段）。"""
    data = detail
    content_id = int(data.get("content_id") or data.get("id") or 0)
    title = (data.get("title") or "").strip()
    raw = data.get("content_json") or ""
    raw_bytes = raw.encode("utf-8") if isinstance(raw, str) else b""

    kind, name, name_src = _entity_from_tree(content_id, tree_path, title)
    category = _category_from_tree(tree_path)

    art = ParsedArticle(
        content_id=content_id,
        title=title,
        title_alt=None,
        title_alt_source=None,
        summary=(data.get("summary") or None),
        type=data.get("type"),
        category=category,
        tree_path=tree_path,
        list_entry_id=(list_item or {}).get("entry_id") or data.get("entry_id"),
        detail_updated_at=data.get("updated_at"),
        list_updated_at=list_updated_at or (list_item or {}).get("updated_at"),
        word_count=data.get("word_count"),
        image_num=data.get("image_num"),
        schema=None,
        status=STATUS_OK,
        source_url=f"https://www.gamekee.com/stellasora/{content_id}.html",
        raw_sha256=hashlib.sha256(raw_bytes).hexdigest(),
        raw_gzip=_gzip(raw_bytes),
        entity_kind=kind,
        entity_name=name,
        entity_name_source=name_src,
    )

    ctx = _Ctx(art)
    if data.get("type") is None:
        ctx.note("missing_key", "", "detail.type 缺失")
    if not isinstance(raw, str) or not raw.strip():
        art.status = STATUS_EMPTY
        ctx.note("empty_content_json", "", "content_json 为空")
        _finalize(art)
        return art

    try:
        doc = json.loads(raw)
    except Exception as exc:  # 坏 JSON 与「未收录」严格分开
        art.status = STATUS_BAD_JSON
        ctx.note("bad_json", "", f"{type(exc).__name__}: {exc}")
        _finalize(art)
        return art

    if isinstance(doc, list):
        art.schema = SCHEMA_ARRAY
        try:
            _parse_array(doc, ctx)
        except SigilParseError as exc:
            if not catch_sigil_error:
                raise
            art.status = STATUS_SIGIL_ERROR
            art.notes.append(
                Note(
                    exc.code,
                    exc.path,
                    (
                        f"cid={exc.cid} source={art.source_url} "
                        f"axis={exc.axis or '-'} effect_key={exc.effect_key or '-'} "
                        f"level={exc.level if exc.level is not None else '-'} "
                        f"path={exc.path or '/'}: {exc.detail}"
                    ),
                )
            )
            return art
        _extract_special_tables(doc, art)
    elif isinstance(doc, dict) and doc.get("__tjMeta"):
        art.schema = SCHEMA_TJMETA
        _parse_tjmeta(doc, ctx)
    elif isinstance(doc, dict) and isinstance(doc.get("pages"), list):
        art.schema = SCHEMA_TJMETA
        ctx.note("missing_key", "", "顶层对象缺 __tjMeta 但有 pages，按立绘设计稿解析")
        _parse_tjmeta(doc, ctx)
    else:
        art.status = STATUS_UNKNOWN_SCHEMA
        ctx.note(
            "unknown_schema",
            "",
            f"顶层类型 {type(doc).__name__}，键 {sorted(doc)[:8] if isinstance(doc, dict) else '-'}",
        )
        _finalize(art)
        return art

    # 42 篇对象格式的 detail.title 实测 39 篇为空，题名要从 pages[0].title 独立取
    if not art.title and art.schema == SCHEMA_TJMETA:
        alt = _first_page_title(doc)
        if alt:
            art.title_alt = alt
            art.title_alt_source = "pages[0].title"
            if art.entity_name_source in ("missing", "detail.title"):
                art.entity_name = alt
                art.entity_name_source = "pages[0].title"

    _finalize(art)
    return art


def parse_detail(
    detail: Dict[str, Any],
    *,
    tree_path: Optional[str] = None,
    list_item: Optional[Dict[str, Any]] = None,
    list_updated_at: Optional[int] = None,
) -> ParsedArticle:
    """解析一份 `/v1/content/detail/{id}` 响应体（`data` 段）；秘纹结构错误直接抛 `SigilParseError`。"""
    return _parse_detail_core(
        detail,
        tree_path=tree_path,
        list_item=list_item,
        list_updated_at=list_updated_at,
        catch_sigil_error=False,
    )


def _first_page_title(doc: Dict[str, Any]) -> Optional[str]:
    for page in doc.get("pages") or []:
        if isinstance(page, dict):
            t = (page.get("title") or "").strip()
            if t:
                return t
    return None


def _gzip(raw: bytes) -> bytes:
    import gzip as _gz

    return _gz.compress(raw, 6) if raw else b""


def _finalize(art: ParsedArticle) -> None:
    """收尾定状态：文字、事实、媒体三类证据分开判定（不按 word_count 猜纯图）。

    「既无文字也无媒体」不是 `media_only`——那个状态的含义是「有结构、有媒体、
    只是没有可提取文字」。两者混用会让「纯图页有多少」这个数字虚高。
    """
    has_text = bool(art.chunks) or bool(art.facts) or bool(art.terms)
    has_media = bool(art.media)
    hard = [n for n in art.notes if n.code in (
        "missing_block_data", "bad_level_list", "unknown_block", "bad_embedded_json",
        "pages_missing_side", "bad_page_shape",
    )]
    if art.status in (STATUS_EMPTY, STATUS_BAD_JSON, STATUS_UNKNOWN_SCHEMA, STATUS_SIGIL_ERROR):
        return
    if hard:
        art.status = STATUS_PARTIAL
    elif has_text:
        art.status = STATUS_OK
    elif has_media:
        art.status = STATUS_MEDIA_ONLY
    else:
        art.status = STATUS_NO_TEXT
        art.notes.append(Note("no_text_no_media", "", "结构可枚举但既无文字叶也无媒体"))


# ---------------------------------------------------------------- 数组分支


def _parse_array(nodes: List[Any], ctx: _Ctx) -> None:
    _walk_nodes(nodes, "", ctx, field_key=None, side=None)


def _walk_nodes(
    node: Any,
    path: str,
    ctx: _Ctx,
    *,
    field_key: Optional[str],
    side: Optional[str],
    entry_name: Optional[str] = None,
) -> None:
    """递归遍历节点数组分支。

    `field_key` 非空表示当前位于结构化字段内部（此时媒体不是正文图）；
    `side` 只对 tjmeta 分支有意义。
    """
    if isinstance(node, list):
        for i, child in enumerate(node):
            _walk_nodes(
                child, _ptr(path, i), ctx,
                field_key=field_key, side=side, entry_name=entry_name,
            )
        return
    if not isinstance(node, dict):
        if isinstance(node, str) and node.strip():
            ctx.add_chunk(path, node, "text")
        return

    ntype = node.get("type")

    if ntype in _HEADER_TYPES:
        text = rich_text(node.get("children")).strip()
        if ntype == "header1":
            if "队伍码" in text:
                ctx.in_team_code_zone = True
                return
            ctx.in_team_code_zone = False
        if ctx.in_team_code_zone:
            return
        if text:
            ctx.preamble_open = False
            ctx.headings.append(text)
            ctx.add_chunk(path, text, ntype)
        # 标题节点 inline 也可能挂图（实测 724713 的 header2 就带一张整图）
        for i, child in enumerate(node.get("children") or []):
            if isinstance(child, dict) and child.get("type") in (
                "image", "image-album", "audio", "video", "link", "popover-comment",
            ):
                _walk_nodes(child, _ptr(_ptr(path, "children"), i), ctx,
                            field_key=field_key, side=side, entry_name=entry_name)
        return

    if ctx.in_team_code_zone:
        return

    if ntype == "illustrated-book":
        _walk_illustrated_book(node, path, ctx, media_only=field_key is not None)
        return

    if ntype in _BLOCK_TYPES:
        # 块容器出现在非 illustrated-book 位置（实测：语音条目的 desc 里又嵌了 audio-info）。
        # 媒体位置是真的要收；事实已在原块登记过，nested_depth 会把它挡掉。
        bdata = node.get("data")
        if isinstance(bdata, dict):
            dpath = _ptr(path, "data")
            ctx.note(
                "nested_illustrated_book",
                path,
                f"嵌套在其它字段里的 {ntype} 块：只取文本与媒体，不重复登记事实",
            )
            ctx.nested_depth += 1
            try:
                _BLOCK_HANDLERS[ntype](bdata, dpath, ctx)
            finally:
                ctx.nested_depth -= 1
            return
        ctx.note("missing_block_data", path, f"{ntype}.data 不是对象")
        return

    if ntype == "flod":
        title = (node.get("title") or "").strip()
        if title:
            ctx.headings.append(title)
        for i, child in enumerate(node.get("children") or []):
            _walk_nodes(
                child, _ptr(_ptr(path, "children"), i), ctx,
                field_key=field_key, side=side, entry_name=entry_name,
            )
        if title:
            ctx.headings.pop()
        return

    if ntype == "popover-comment":
        _walk_popover(node, path, ctx, field_key=field_key)
        return

    if ntype == "table":
        _walk_table(node, path, ctx)
        return

    if ntype in ("bulleted-list", "numbered-list"):
        for i, child in enumerate(node.get("children") or []):
            _walk_nodes(
                child, _ptr(_ptr(path, "children"), i), ctx,
                field_key=field_key, side=side, entry_name=entry_name,
            )
        return

    if ntype == "list-item":
        text = rich_text(node.get("children")).strip()
        if text:
            ctx.add_chunk(path, text, "list-item")
        # 继续递归以收取其中的媒体
        for i, child in enumerate(node.get("children") or []):
            if isinstance(child, dict) and child.get("type") in (
                "image", "image-album", "audio", "video", "link",
            ):
                _walk_nodes(
                    child, _ptr(_ptr(path, "children"), i), ctx,
                    field_key=field_key, side=side, entry_name=entry_name,
                )
        return

    if ntype == "image":
        _add_rich_image(node, path, ctx, field_key=field_key, entry_name=entry_name)
        return

    if ntype == "image-album":
        urls = node.get("data")
        if isinstance(urls, list):
            for i, url in enumerate(urls):
                if isinstance(url, str):
                    ctx.add_media(
                        url,
                        _ptr(_ptr(path, "data"), i),
                        i,
                        kind=KIND_ALBUM,
                        role=ROLE_BODY,
                        evidence=f"富文本图集节点 {path}",
                        status=JUDGED,
                        label=f"图集第 {i + 1} 张",
                        node_path=path,
                    )
        else:
            ctx.note("missing_block_data", path, "image-album 的 data 不是数组")
        for i, child in enumerate(node.get("children") or []):
            _walk_nodes(child, _ptr(_ptr(path, "children"), i), ctx,
                        field_key=field_key, side=side, entry_name=entry_name)
        return

    if ntype == "audio":
        url = node.get("src")
        if isinstance(url, str):
            ctx.add_media(
                url, _ptr(path, "src"), 0,
                kind=KIND_AUDIO,
                role=ROLE_AUDIO_ASSET,
                evidence=f"富文本音频节点 {path}",
                status=NEEDS_REVIEW,
                node_path=path,
            )
        return

    if ntype == "video":
        url = node.get("src")
        if isinstance(url, str) and url.strip():
            # 实测存在 `<iframe src="//player.bilibili.com/...">` 这种外站嵌入：
            # 它是嵌入引用，不是 CDN 媒体，登记成 embed 且不当作可发送文件；
            # 若命中白名单 player.bilibili.com，同时规范化成可点播的 B 站链接入 link_ref。
            stripped = url.strip()
            if stripped.lstrip().startswith("<"):
                target = _extract_iframe_src(stripped)
                if not target:
                    m_src = re.search(r'src=["\']([^"\']+)["\']', stripped)
                    target = m_src.group(1).strip() if m_src else ""
                ctx.add_media(
                    target or stripped, _ptr(path, "src"), 0,
                    kind=KIND_EMBED,
                    role=ROLE_EMBED,
                    evidence=(
                        f"外站播放器嵌入：原文 {path}/src 是 iframe 串，"
                        f"此处 url 为从该串提取的 src（派生值，非 GameKee 媒体）"
                    ),
                    status=NEEDS_REVIEW,
                    node_path=path,
                )
                bili_url = normalize_bilibili_embed_url(target)
                if bili_url:
                    ctx.add_link(
                        target,
                        _ptr(path, "src"),
                        anchor_text=ctx.heading() or ctx.art.display_title or "B站视频",
                        link_kind="bilibili_video",
                        canonical_url=bili_url,
                    )
            else:
                ctx.add_media(
                    stripped, _ptr(path, "src"), 0,
                    kind=KIND_VIDEO,
                    role=ROLE_VIDEO_ASSET,
                    evidence=f"富文本视频节点 {path}",
                    status=JUDGED,
                    node_path=path,
                )
        poster = node.get("poster")
        if isinstance(poster, str) and poster.strip():
            ctx.add_media(
                poster.strip(), _ptr(path, "poster"), 1,
                kind=KIND_IMAGE,
                role=ROLE_UNKNOWN,
                evidence=f"视频封面（poster）{path}；封面用途未判定",
                status=NEEDS_REVIEW,
                node_path=path,
            )
        return

    if ntype == "link":
        url = node.get("url")
        _count_link(ctx, url)
        text = rich_text(node.get("children")).strip()
        if text:
            ctx.add_chunk(path, text, "link")
        ctx.add_link(url, path, text)
        return

    if ntype == "mention-doc":
        content = node.get("content")
        if isinstance(content, str) and content.strip():
            ctx.add_chunk(path, content, "mention-doc")
        url = node.get("url")
        _count_link(ctx, url)
        ctx.add_link(url, path, content if isinstance(content, str) else "")
        return

    if ntype == "divider":
        return

    if ntype in ("paragraph",):
        text = rich_text(node.get("children")).strip()
        if text:
            ctx.add_chunk(path, text, "paragraph")
        for i, child in enumerate(node.get("children") or []):
            if isinstance(child, dict) and child.get("type") in (
                "image", "image-album", "audio", "video", "link", "popover-comment",
            ):
                _walk_nodes(child, _ptr(_ptr(path, "children"), i), ctx,
                            field_key=field_key, side=side, entry_name=entry_name)
        return

    # 无 type 的节点按文本叶判断，不当未知正文块
    if ntype is None:
        text = rich_text(node).strip()
        if text:
            ctx.add_chunk(path, text, "text-leaf")
        for key, value in node.items():
            if isinstance(value, (list, dict)):
                _walk_nodes(value, _ptr(path, key), ctx,
                            field_key=field_key, side=side, entry_name=entry_name)
        return

    # 未知 type：显式记录，不静默丢
    ctx.note("unknown_block", path, f"未知节点类型 {ntype!r}")
    text = rich_text(node.get("children")).strip()
    if text:
        ctx.add_chunk(path, text, f"unknown:{ntype}")
    for key, value in node.items():
        if key == "children":
            continue
        if isinstance(value, (list, dict)):
            _walk_nodes(value, _ptr(path, key), ctx,
                        field_key=field_key, side=side, entry_name=entry_name)


def _count_link(ctx: _Ctx, url: Any) -> None:
    if not isinstance(url, str) or not url:
        return
    if "gamekee.com" in url:
        ctx.art.links_internal += 1
    elif url.startswith(("http://", "https://", "//")):
        ctx.art.links_external += 1


def _walk_table(node: Dict[str, Any], path: str, ctx: _Ctx) -> None:
    """表格：按行列输出，图片不变成伪文本。

    表格是「字段 → 值」的天然结构，因此单元格里的**纯图**（没有同格文字）不按正文图
    处理：实测怪物图鉴的弱点列就是只有图示（705924），此时只能答「原页只有图示」，
    不能从图里读属性名。这类图登记为 `unknown` + `needs_review`，并把单元格坐标写进
    evidence 供人工标注。
    """
    rows = node.get("children") or []
    prev_row, prev_col = ctx.table_row, ctx.table_col
    try:
        for ri, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            rpath = _ptr(_ptr(path, "children"), ri)
            cells = row.get("children") or []
            row_texts: List[str] = []
            for ci, cell in enumerate(cells):
                if not isinstance(cell, dict):
                    continue
                children = cell.get("children")
                text = rich_text(children).strip()
                cpath = _ptr(_ptr(rpath, "children"), ci)
                if text:
                    row_texts.append(text)
                ctx.table_row = ri
                ctx.table_col = ci
                # 单元格文字由 paragraph 分支自己登记，这里不重复 add_chunk；
                # 纯图单元格交给 _add_rich_image 的 table-cell 分支标 needs_review
                _walk_nodes(
                    children, _ptr(cpath, "children"), ctx,
                    field_key="table-cell" if not text else None,
                    side=None,
                    entry_name=text or None,
                )
            if row_texts:
                ctx.add_chunk(rpath, "\t".join(row_texts), "table-row")
    finally:
        ctx.table_row = prev_row
        ctx.table_col = prev_col


def _walk_popover(node: Dict[str, Any], path: str, ctx: _Ctx, *, field_key: Optional[str]) -> None:
    """`children` 是被注释原文，`data` 是注释（术语金矿，日中对照）。"""
    original = rich_text(node.get("children")).strip()
    comment = editor_text(node.get("data")).strip()
    if original and comment:
        lang = "ja" if _KANA_RE.search(original) else "zh"
        trans = None
        if lang == "ja" and not _KANA_RE.search(comment):
            trans = comment
        ctx.art.terms.append(
            Term(
                lookup_text=original,
                lang=lang,
                display_term=original,
                meaning_text=comment,
                translation_text=trans,
                source_path=path,
            )
        )
    if comment:
        ctx.add_chunk(path, f"{original}：{comment}" if original else comment, "popover-comment")
    for i, child in enumerate(editor_paragraphs(node)):
        _walk_nodes(child, _ptr(_ptr(path, "data"), i), ctx,
                    field_key=field_key, side=None)


def _add_rich_image(
    node: Dict[str, Any],
    path: str,
    ctx: _Ctx,
    *,
    field_key: Optional[str],
    entry_name: Optional[str],
) -> None:
    url = node.get("src")
    if not isinstance(url, str):
        return
    kind = _url_class(url)
    caption = node.get("title") if isinstance(node.get("title"), str) else None
    alt = node.get("alt")
    alt_url = alt if isinstance(alt, str) and alt.startswith(("//", "http://", "https://")) else None
    # alt 与 src 相同时是同一引用的镜像字段（实测 708010/711425/712485），不是新位置；
    # 只有 alt 指向另一个 URL 时才另记一条
    alt_note = ""
    if alt_url:
        alt_note = "；alt 与 src 同 URL，未重复登记" if alt_url == url else "；alt 指向另一 URL，另记一条"
        if alt_url == url:
            ctx.note(
                "alt_mirror_same_url",
                _ptr(path, "alt"),
                "图节点 alt 与 src 同 URL；同一真实位置不登记两条",
            )

    if field_key is None:
        # 富文本正文图：位置证据要够才能判 body_image。
        # - 文章开头区（首个章节标题/分隔线/结构化块之前）里、且此前已有文字的图，
        #   实测是署名横幅/封面（728502 的 710×189 横幅），结构判不出用途 → 人工复核；
        # - 动图常用于引导/装饰（705622 段末的跳转 GIF），也不自动当正文图；
        # - 其余正文位置的图按正文图登记，仍保留 source_path 供逐图复核。
        if ctx.preamble_open and ctx.art.chunks:
            ctx.add_media(
                url, _ptr(path, "src"), 0,
                kind=kind,
                role=ROLE_UNKNOWN,
                evidence=(
                    f"文章开头、章节标题之前的图片 {path}，且此前已有文字；"
                    "可能为署名横幅/封面，结构不足以判定"
                ),
                status=NEEDS_REVIEW,
                label=caption,
                node_path=path,
            )
            return
        if kind == KIND_IMAGE and url.lower().split("?")[0].endswith(".gif"):
            ctx.add_media(
                url, _ptr(path, "src"), 0,
                kind=kind,
                role=ROLE_UNKNOWN,
                evidence=f"动图（gif）富文本节点 {path}；动图常用于引导/装饰，用途未判定",
                status=NEEDS_REVIEW,
                label=caption,
                node_path=path,
            )
            return
        ctx.add_media(
            url, _ptr(path, "src"), 0,
            kind=kind,
            role=ROLE_BODY,
            evidence=f"富文本图节点 {path}（不在结构化字段内，位于正文文本之后）{alt_note}",
            status=JUDGED,
            label=caption,
            node_path=path,
        )
        if alt_url and alt_url != url:
            ctx.add_media(
                alt_url, _ptr(path, "alt"), 1,
                kind=_url_class(alt_url),
                role=ROLE_UNKNOWN,
                evidence=f"富文本图节点 {path} 的 alt 字段指向另一 URL",
                status=NEEDS_REVIEW,
                label=caption,
                node_path=path,
            )
        return
    if field_key == "name":
        ctx.add_media(
            url, _ptr(path, "src"), 0,
            kind=kind,
            role=ROLE_ICON,
            evidence=f"结构化条目 name 字段内嵌图 {path}{alt_note}",
            status=JUDGED,
            label=caption,
            node_path=path,
            equivalent_text=entry_name,
        )
    elif field_key == "table-cell":
        # 单元格里只有图没有文字：图可能承载语义（如怪物弱点属性），但结构不足以判定，
        # 只能标 needs_review；答复时必须说「原页只有图示」，不从图里读属性名。
        ctx.add_media(
            url, _ptr(path, "src"), 0,
            kind=kind,
            role=ROLE_UNKNOWN,
            evidence=f"表格单元格内纯图、同格无可提取文字 {path}；图内语义未核实{alt_note}",
            status=NEEDS_REVIEW,
            label=caption,
            node_path=path,
        )
    else:
        ctx.add_media(
            url, _ptr(path, "src"), 0,
            kind=kind,
            role=ROLE_UNKNOWN,
            evidence=f"结构化字段 {field_key} 的文本容器内嵌图 {path}；图标与配图未判定{alt_note}",
            status=NEEDS_REVIEW,
            label=caption,
            node_path=path,
        )
    if alt_url and alt_url != url:
        ctx.add_media(
            alt_url, _ptr(path, "alt"), 1,
            kind=_url_class(alt_url),
            role=ROLE_UNKNOWN,
            evidence=f"结构化字段 {field_key} 的图节点 alt 指向另一 URL（{path}）",
            status=NEEDS_REVIEW,
            label=caption,
            node_path=path,
        )


# ---------------------------------------------------------------- illustrated-book 分支


def _walk_illustrated_book(
    node: Dict[str, Any], path: str, ctx: _Ctx, *, media_only: bool = False
) -> None:
    """`media_only=True` 表示这个块容器挂在别的块字段里（实测：语音条目的 desc 里又嵌了
    一整块 audio-info 语音表），此时只收取媒体与文本，不再重复登记事实——否则同一份
    语音会在库里出现两遍。
    """
    blocks = node.get("data")
    if not isinstance(blocks, list):
        ctx.note("missing_block_data", path, "illustrated-book.data 不是数组")
        return
    for bi, block in enumerate(blocks):
        bpath = _ptr(_ptr(path, "data"), bi)
        if not isinstance(block, dict):
            ctx.note("bad_page_shape", bpath, "块不是对象")
            continue
        btype = block.get("type")
        bdata = block.get("data")
        if not isinstance(bdata, dict):
            ctx.note("missing_block_data", bpath, f"{btype}.data 不是对象")
            continue
        # 字段指针以块内 data 为基准，source_path 才能直接回指原文
        dpath = _ptr(bpath, "data")
        ctx.art.blocks.append(
            BlockLoc(
                block_type=str(btype),
                title=str(bdata.get("title") or ""),
                content_id_path=bpath,
                spec_pointer=dpath,
            )
        )
        if media_only:
            # 嵌套在别的字段里的块：媒体位置是真的、要收；事实已在原块登记过。
            ctx.note(
                "nested_illustrated_book",
                bpath,
                f"嵌套在其它字段里的 {btype} 块：只取文本与媒体，不重复登记事实",
            )
            ctx.nested_depth += 1
            try:
                handler = _BLOCK_HANDLERS.get(btype)
                if handler is not None:
                    handler(bdata, dpath, ctx)
                else:
                    _walk_nodes(block, bpath, ctx, field_key="__nested__", side=None)
            finally:
                ctx.nested_depth -= 1
            continue
        handler = _BLOCK_HANDLERS.get(btype)
        if handler is not None:
            handler(bdata, dpath, ctx)
        elif btype == "character-info":
            _block_character_info(bdata, dpath, ctx)
        else:
            ctx.note("unknown_block", bpath, f"未知 illustrated-book 块类型 {btype!r}")
            _walk_nodes(bdata, dpath, ctx, field_key=None, side=None)
    # 块容器自身的 children（实测多为空）
    for i, child in enumerate(node.get("children") or []):
        _walk_nodes(child, _ptr(_ptr(path, "children"), i), ctx, field_key=None, side=None)


def _block_profile(bdata: Dict[str, Any], bpath: str, ctx: _Ctx) -> None:
    """character-profile：`基础信息` 与 `基本信息` 是同一类型（实测 68 + 43）。"""
    ctx.headings.append("")
    name = editor_text(bdata.get("name")).strip()
    if name:
        ctx.add_fact("profile.name", name, _ptr(bpath, "name"))
    desc_title = editor_text(bdata.get("descTitle")).strip()
    if desc_title:
        ctx.add_fact("profile.tagline", desc_title, _ptr(bpath, "descTitle"))
    desc = editor_text(bdata.get("desc")).strip()
    if desc:
        ctx.add_fact("profile.desc", desc, _ptr(bpath, "desc"))
        for i, para in enumerate(editor_paragraphs(bdata.get("desc"))):
            ctx.add_chunk(
                _editor_para_path(bpath, "desc", i), rich_text(para), "profile-desc"
            )
    for sub in ("name", "descTitle", "desc"):
        holder = bdata.get(sub)
        if not isinstance(holder, dict):
            continue
        for pi, para in enumerate(editor_paragraphs(holder)):
            _walk_nodes(
                para, _ptr(_ptr(_ptr(bpath, sub), "data"), pi), ctx,
                field_key=sub, side=None, entry_name=name or None,
            )
    for ai, attr in enumerate(bdata.get("attrList") or []):
        if not isinstance(attr, dict):
            continue
        apath = _ptr(_ptr(bpath, "attrList"), ai)
        label = editor_text(attr.get("title")).strip()
        value = editor_text(attr.get("content")).strip()
        if not label:
            ctx.note("missing_key", apath, "attrList 项缺标题")
            continue
        key = _PROFILE_FIELD.get(label, f"profile.{label}")
        ctx.add_fact(key, value, apath, extra={"label": label})
    for key in ("imageList", "imagesList"):
        urls = bdata.get(key)
        if not isinstance(urls, list):
            continue
        for i, url in enumerate(urls):
            if not isinstance(url, str):
                continue
            ctx.add_media(
                url, _ptr(_ptr(bpath, key), i), i,
                kind=KIND_IMAGE,
                role=ROLE_ART,
                evidence=f"character-profile.{key}[{i}]（立绘/形象图字段）",
                status=JUDGED,
                group_label="立绘",
                node_path=f"{bpath}/{key}",
            )
    ctx.headings.pop()


def _block_fight(bdata: Dict[str, Any], bpath: str, ctx: _Ctx) -> None:
    """fight-info：等级面板。等级一律按该页实际 levelList 读，不硬编码十级。"""
    block_title = (bdata.get("title") or "").strip()
    if block_title:
        ctx.headings.append(block_title)
    levels = bdata.get("levelList")
    if not isinstance(levels, list):
        ctx.note("bad_level_list", bpath, "levelList 不是数组")
        if block_title:
            ctx.headings.pop()
        return
    for li, entry in enumerate(levels):
        if not isinstance(entry, dict):
            ctx.note("bad_level_list", _ptr(_ptr(bpath, "levelList"), li), "等级项不是对象")
            continue
        raw_level = entry.get("level")
        try:
            level = int(str(raw_level).strip())
        except (TypeError, ValueError):
            ctx.note(
                "bad_level_list",
                _ptr(_ptr(bpath, "levelList"), li),
                f"等级值不可解析 {raw_level!r}",
            )
            continue
        if level not in ctx.art.levels:
            ctx.art.levels.append(level)
        epath = _ptr(_ptr(bpath, "levelList"), li)
        for ii, item in enumerate(entry.get("levelInfoList") or []):
            if not isinstance(item, dict):
                continue
            ipath = _ptr(_ptr(epath, "levelInfoList"), ii)
            label = editor_text(item.get("title")).strip()
            value = editor_text(item.get("content")).strip()
            if not label:
                ctx.note("missing_key", ipath, "面板项缺指标名")
                continue
            if label not in ctx.art.stat_labels:
                ctx.art.stat_labels.append(label)
            ctx.add_fact(
                stat_field_key(label),
                value,
                ipath,
                qualifier=f"level:{level}",
                extra={"label": label, "level": level},
            )
    ctx.art.levels.sort()
    if block_title:
        ctx.headings.pop()


@dataclass(slots=True)
class _SigilLevelSection:
    """GameKee 秘纹 `moreInfo.data` 中单个 `LvN` / `Lv.N` 分档切片。"""

    level: int
    header_path: str
    body_paras: List[Tuple[str, str]] = field(default_factory=list)
    conditions: List[Dict[str, Any]] = field(default_factory=list)
    has_cond_header: bool = False
    cond_header_path: str = ""


_SIGIL_LV_HEADER_RE = re.compile(r"^Lv\.?\s*(\d+)$", re.IGNORECASE)
_SIGIL_BAD_LV_HEADER_RE = re.compile(r"^Lv\s*\.?\s*(?:-\d+|[a-zA-Z]+)$", re.IGNORECASE)
_SIGIL_COND_HEADER_RE = re.compile(r"^激活条件\s*[:：]?\s*(.*)$")
_SIGIL_COND_LINE_RE = re.compile(
    r"^(?P<note>\S+?)\s*(?P<op>≥|>=|>)\s*(?:Lv\.?\s*)?(?P<lv>\d+)$",
    re.IGNORECASE,
)
_SIGIL_COND_TEXT_HINT_RE = re.compile(
    r"激活条件\s*[:：]?|[^\s，。]+之音\s*(?:≥|>=|>|<=|<|=|==)?\s*Lv\.?\s*\d+",
    re.IGNORECASE,
)
_SIGIL_SUB_EFFECT_RE = re.compile(
    r"获得\s*(?P<note>[^\d\s，,。]+?之音)\s*(?P<count>\d+)\s*个\s*[，,]\s*(?P<per>每个.+?)[。.]?\s*$"
)
_SIGIL_PER_NOTE_DETAIL_RE = re.compile(
    r"^每个(?:提升|增加|提高)\s*(?P<val>\d+(?:\.\d+)?)\s*(?P<unit>[%％]?)\s*(?P<stat>.+?)\s*$"
)


def _parse_sigil_condition_line(
    text: str,
    *,
    cid: int,
    effect_key: Optional[str],
    level: int,
    path: str,
) -> Dict[str, Any]:
    """解析协奏单条音符门槛，严格校验规范音符名、运算符与整数阈值。"""
    cleaned = text.replace("\xa0", " ").strip()
    match = _SIGIL_COND_LINE_RE.fullmatch(cleaned)
    if match is None:
        raise SigilParseError(
            what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
            cid,
            what_sigil_contract.AXIS_SECONDARY_EFFECT,
            effect_key,
            level,
            path,
            f"激活条件格式非法: {cleaned!r}",
        )
    note_name = match.group("note").strip()
    if note_name not in what_sigil_contract.CANONICAL_NOTE_SET:
        raise SigilParseError(
            what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
            cid,
            what_sigil_contract.AXIS_SECONDARY_EFFECT,
            effect_key,
            level,
            path,
            f"未知规范音符名: {note_name!r}",
        )
    raw_op = match.group("op")
    op = ">=" if raw_op in ("≥", ">=") else ">"
    min_level = int(match.group("lv"))
    if min_level < 1:
        raise SigilParseError(
            what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
            cid,
            what_sigil_contract.AXIS_SECONDARY_EFFECT,
            effect_key,
            level,
            path,
            f"音符最低等级必须为正整数: {min_level}",
        )
    return {
        "note_name": note_name,
        "op": op,
        "min_level": min_level,
        "source_pointer": path,
    }


def _extract_sub_note_extra(value_text: str, *, effect_name: str) -> Dict[str, Any]:
    """从辅位效果文本抽取枚数与单枚效果（不强猜不可识别文本）。"""
    out: Dict[str, Any] = {}
    match = _SIGIL_SUB_EFFECT_RE.search(value_text)
    if match is None:
        if effect_name in what_sigil_contract.CANONICAL_NOTE_SET:
            out["note_name"] = effect_name
        return out
    note_name = match.group("note").strip()
    out["note_name"] = note_name
    out["note_count"] = int(match.group("count"))
    per_effect = match.group("per").strip()
    out["per_note_effect"] = per_effect
    m_per = _SIGIL_PER_NOTE_DETAIL_RE.match(per_effect)
    if m_per:
        raw_val = m_per.group("val")
        raw_unit = m_per.group("unit")
        raw_stat = m_per.group("stat").strip()
        if raw_val and raw_stat:
            out["per_note_value"] = float(raw_val)
            out["per_note_unit"] = "%" if raw_unit == "％" else raw_unit
            out["per_note_stat"] = raw_stat
    return out


def _parse_sigil_more_info_paras(
    more_paras: List[Any],
    *,
    epath: str,
    cid: int,
    default_axis: str,
    effect_key: Optional[str],
    is_sub_block: bool,
) -> Tuple[List[_SigilLevelSection], bool]:
    """按 `moreInfo.data` 原始段落切分 `LvN` / `Lv.N` 档位与明确条件段。"""
    sections: List[_SigilLevelSection] = []
    seen_levels: Dict[int, str] = {}
    current: Optional[_SigilLevelSection] = None
    in_conditions = False
    saw_cond_header = False

    for pi, para in enumerate(more_paras):
        ppath = _ptr(_ptr(_ptr(epath, "moreInfo"), "data"), pi)
        if not isinstance(para, dict):
            raise SigilParseError(
                what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
                cid,
                default_axis,
                effect_key,
                current.level if current is not None else None,
                ppath,
                f"moreInfo.data[{pi}] 不是段落对象",
            )
        ptext = rich_text(para).replace("\xa0", " ").strip()
        if not ptext:
            continue

        m_lv = _SIGIL_LV_HEADER_RE.fullmatch(ptext)
        if m_lv is not None:
            if current is not None and in_conditions and not current.conditions:
                raise SigilParseError(
                    what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
                    cid,
                    what_sigil_contract.AXIS_SECONDARY_EFFECT,
                    effect_key,
                    current.level,
                    current.cond_header_path or ppath,
                    f"Lv.{current.level} 存在激活条件标题但无任何音符门槛",
                )
            lv = int(m_lv.group(1))
            if lv in seen_levels:
                raise SigilParseError(
                    what_sigil_contract.SIGIL_ERR_DUPLICATE_KEY,
                    cid,
                    default_axis,
                    effect_key,
                    lv,
                    ppath,
                    f"重复的等级标题 Lv.{lv}（首次出现于 {seen_levels[lv]}）",
                )
            seen_levels[lv] = ppath
            current = _SigilLevelSection(level=lv, header_path=ppath)
            sections.append(current)
            in_conditions = False
            continue

        if _SIGIL_BAD_LV_HEADER_RE.fullmatch(ptext):
            raise SigilParseError(
                what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
                cid,
                default_axis,
                effect_key,
                None,
                ppath,
                f"非法等级标题 {ptext!r}",
            )

        if current is None:
            raise SigilParseError(
                what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
                cid,
                default_axis,
                effect_key,
                None,
                ppath,
                f"首个等级标题前出现非空段落 {ptext!r}",
            )

        m_ch = _SIGIL_COND_HEADER_RE.match(ptext)
        if m_ch is not None:
            if is_sub_block:
                raise SigilParseError(
                    what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
                    cid,
                    what_sigil_contract.AXIS_SUB_EFFECT,
                    effect_key,
                    current.level,
                    ppath,
                    "辅位效果不应包含激活条件段",
                )
            if in_conditions:
                raise SigilParseError(
                    what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
                    cid,
                    what_sigil_contract.AXIS_SECONDARY_EFFECT,
                    effect_key,
                    current.level,
                    ppath,
                    f"Lv.{current.level} 重复出现激活条件标题",
                )
            in_conditions = True
            saw_cond_header = True
            current.has_cond_header = True
            current.cond_header_path = ppath
            rest = m_ch.group(1).strip()
            if rest:
                cond = _parse_sigil_condition_line(
                    rest, cid=cid, effect_key=effect_key, level=current.level, path=ppath
                )
                current.conditions.append(cond)
            continue

        if in_conditions:
            cond = _parse_sigil_condition_line(
                ptext, cid=cid, effect_key=effect_key, level=current.level, path=ppath
            )
            if any(c["note_name"] == cond["note_name"] for c in current.conditions):
                raise SigilParseError(
                    what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
                    cid,
                    what_sigil_contract.AXIS_SECONDARY_EFFECT,
                    effect_key,
                    current.level,
                    ppath,
                    f"Lv.{current.level} 存在重复音符条件 {cond['note_name']!r}",
                )
            current.conditions.append(cond)
            continue

        if not is_sub_block and _SIGIL_COND_TEXT_HINT_RE.fullmatch(ptext):
            raise SigilParseError(
                what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
                cid,
                what_sigil_contract.AXIS_SECONDARY_EFFECT,
                effect_key,
                current.level,
                ppath,
                f"Lv.{current.level} 出现疑似音符条件但缺少激活条件标题: {ptext!r}",
            )

        current.body_paras.append((ppath, ptext))

    if current is not None and in_conditions and not current.conditions:
        raise SigilParseError(
            what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
            cid,
            what_sigil_contract.AXIS_SECONDARY_EFFECT,
            effect_key,
            current.level,
            current.cond_header_path or epath,
            f"Lv.{current.level} 存在激活条件标题但无任何音符门槛",
        )

    return sections, saw_cond_header


def _parse_sigil_effect_block(
    bdata: Dict[str, Any], bpath: str, ctx: _Ctx, *, block_title: str
) -> None:
    """专用于 GameKee 秘纹 `主位效果` / `辅位效果` 块的 C1 严格分档解析。"""
    cid = ctx.art.content_id
    is_sub_block = block_title == "辅位效果"
    default_axis = (
        what_sigil_contract.AXIS_SUB_EFFECT
        if is_sub_block
        else what_sigil_contract.AXIS_MAIN_EFFECT
    )
    block_num = ctx.sigil_block_seq.get(block_title, 0) + 1
    ctx.sigil_block_seq[block_title] = block_num

    ctx.headings.append(block_title)
    try:
        tabs = bdata.get("tabs") or []
        tab_label: Dict[Any, str] = {}
        for tab in tabs:
            if isinstance(tab, dict):
                tab_label[tab.get("key")] = (tab.get("label") or "").strip()

        entries = bdata.get("skillList")
        if not isinstance(entries, list):
            raise SigilParseError(
                what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
                cid,
                default_axis,
                None,
                None,
                _ptr(bpath, "skillList"),
                "skillList 不是数组",
            )

        for si, entry in enumerate(entries):
            epath = _ptr(_ptr(bpath, "skillList"), si)
            if not isinstance(entry, dict):
                raise SigilParseError(
                    what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
                    cid,
                    default_axis,
                    None,
                    None,
                    epath,
                    "skillList 条目不是对象",
                )

            name = editor_text(entry.get("name")).strip()
            desc = editor_text(entry.get("desc")).strip()
            more = editor_text(entry.get("moreInfo")).strip()
            group = tab_label.get(entry.get("filterTabKey"), None)

            icon = entry.get("icon")
            if isinstance(icon, str) and icon.strip().startswith(("//", "http://", "https://")):
                ctx.add_media(
                    icon.strip(), _ptr(epath, "icon"), 0,
                    kind=KIND_IMAGE,
                    role=ROLE_ICON,
                    evidence=f"skill-info 条目图标字段 {epath}/icon",
                    status=JUDGED,
                    label=name or None,
                    node_path=epath,
                    equivalent_text=name or None,
                )

            raw_key_val = entry.get("key")
            if raw_key_val is not None and not isinstance(raw_key_val, (str, int, float)):
                raise SigilParseError(
                    what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
                    cid,
                    default_axis,
                    None,
                    None,
                    _ptr(epath, "key"),
                    f"skillList[].key 类型非法: {type(raw_key_val).__name__}",
                )
            raw_key = str(raw_key_val).strip() if raw_key_val is not None else ""
            slot_key = f"slot_{si + 1}" if block_num == 1 else f"slot_{block_num}_{si + 1}"

            has_more_info = "moreInfo" in entry and entry.get("moreInfo") is not None
            if not has_more_info:
                # 仅对「未带 moreInfo 且为纯 desc 文本」的历史/最小夹具做受控边界处理；
                # 若 desc 含有分档/激活条件特征或两者全空，则必须报错，不静默降级。
                if not desc:
                    raise SigilParseError(
                        what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
                        cid,
                        default_axis,
                        raw_key or None,
                        None,
                        epath,
                        "skillList 条目既无 moreInfo 也无 desc",
                    )
                if _SIGIL_COND_TEXT_HINT_RE.search(desc) or any(
                    _SIGIL_LV_HEADER_RE.fullmatch(line.strip()) for line in desc.splitlines()
                ):
                    raise SigilParseError(
                        what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
                        cid,
                        default_axis,
                        raw_key or None,
                        None,
                        epath,
                        "条目缺少 moreInfo 但 desc 含分档或激活条件特征",
                    )
                effect_key = raw_key or slot_key
                if not raw_key:
                    ctx.note(
                        "sigil_slot_key_fallback",
                        epath,
                        f"skillList[{si}] 缺上游 key，使用仅对当前版本稳定的页内槽位键 {effect_key!r}",
                    )
                seen_keys = ctx.sigil_keys_by_axis.setdefault(default_axis, set())
                if effect_key in seen_keys:
                    raise SigilParseError(
                        what_sigil_contract.SIGIL_ERR_DUPLICATE_KEY,
                        cid,
                        default_axis,
                        effect_key,
                        None,
                        epath,
                        f"同页同轴 ({default_axis}) 下存在重复 effect_key={effect_key!r}",
                    )
                seen_keys.add(effect_key)
                axis_ordinal = ctx.sigil_axis_ordinals.get(default_axis, 0) + 1
                ctx.sigil_axis_ordinals[default_axis] = axis_ordinal
                ctx.note(
                    "sigil_more_info_absent",
                    epath,
                    f"{block_title} 条目缺 moreInfo，按受控边界保留 desc",
                )
                ctx.add_fact(
                    what_sigil_contract.AXIS_TO_FIELD_KEY[default_axis],
                    desc,
                    _ptr(epath, "desc"),
                    extra={
                        "axis": default_axis,
                        "effect_key": effect_key,
                        "effect_name": name,
                        "block_title": block_title,
                        "tab": group,
                        "slot_index": si + 1,
                    },
                    ordinal_override=axis_ordinal,
                )
                for sub in ("name", "desc"):
                    holder = entry.get(sub)
                    if isinstance(holder, dict):
                        for pi, para in enumerate(editor_paragraphs(holder)):
                            _walk_nodes(
                                para, _ptr(_ptr(_ptr(epath, sub), "data"), pi), ctx,
                                field_key=sub, side=None, entry_name=name or None,
                            )
                continue

            more_holder = entry.get("moreInfo")
            if not isinstance(more_holder, dict) or not isinstance(more_holder.get("data"), list):
                raise SigilParseError(
                    what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
                    cid,
                    default_axis,
                    raw_key or None,
                    None,
                    _ptr(epath, "moreInfo"),
                    "moreInfo 必须是含 data 数组的富文本对象",
                )

            sections, saw_cond_header = _parse_sigil_more_info_paras(
                more_holder["data"],
                epath=epath,
                cid=cid,
                default_axis=default_axis,
                effect_key=raw_key or None,
                is_sub_block=is_sub_block,
            )
            if not sections:
                raise SigilParseError(
                    what_sigil_contract.SIGIL_ERR_MISSING_LEVEL,
                    cid,
                    default_axis,
                    raw_key or None,
                    None,
                    _ptr(epath, "moreInfo"),
                    f"{block_title} 条目 moreInfo 无任何 Lv 档位",
                )

            if is_sub_block:
                axis = what_sigil_contract.AXIS_SUB_EFFECT
            elif saw_cond_header:
                axis = what_sigil_contract.AXIS_SECONDARY_EFFECT
            else:
                actual_levels = [sec.level for sec in sections]
                if "激活条件" in desc or _SIGIL_COND_TEXT_HINT_RE.search(desc):
                    raise SigilParseError(
                        what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
                        cid,
                        what_sigil_contract.AXIS_SECONDARY_EFFECT,
                        raw_key or None,
                        None,
                        epath,
                        "desc 含激活条件/音符门槛线索但 moreInfo 缺少激活条件段",
                    )
                if si > 0 and actual_levels == list(
                    what_sigil_contract.EXPECTED_LEVELS_BY_AXIS[
                        what_sigil_contract.AXIS_SECONDARY_EFFECT
                    ]
                ):
                    raise SigilParseError(
                        what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
                        cid,
                        what_sigil_contract.AXIS_SECONDARY_EFFECT,
                        raw_key or None,
                        None,
                        epath,
                        "位于协奏槽位且为 Lv1–5 但缺少激活条件段（无条件但形似协奏）",
                    )
                axis = what_sigil_contract.AXIS_MAIN_EFFECT

            effect_key = raw_key or slot_key
            if not raw_key:
                ctx.note(
                    "sigil_slot_key_fallback",
                    epath,
                    f"skillList[{si}] 缺上游 key，使用仅对当前版本稳定的页内槽位键 {effect_key!r}",
                )
            seen_keys = ctx.sigil_keys_by_axis.setdefault(axis, set())
            if effect_key in seen_keys:
                raise SigilParseError(
                    what_sigil_contract.SIGIL_ERR_DUPLICATE_KEY,
                    cid,
                    axis,
                    effect_key,
                    None,
                    epath,
                    f"同页同轴 ({axis}) 下存在重复 effect_key={effect_key!r}",
                )
            seen_keys.add(effect_key)

            axis_ordinal = ctx.sigil_axis_ordinals.get(axis, 0) + 1
            ctx.sigil_axis_ordinals[axis] = axis_ordinal

            expected_levels = what_sigil_contract.EXPECTED_LEVELS_BY_AXIS[axis]
            expected_set = set(expected_levels)
            actual_map: Dict[int, _SigilLevelSection] = {}
            for sec in sections:
                if sec.level not in expected_set:
                    raise SigilParseError(
                        what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
                        cid,
                        axis,
                        effect_key,
                        sec.level,
                        sec.header_path,
                        f"{axis} 档位 Lv.{sec.level} 超出合法范围 {expected_levels[0]}..{expected_levels[-1]}",
                    )
                actual_map[sec.level] = sec

            missing_lvs = [lv for lv in expected_levels if lv not in actual_map]
            if missing_lvs:
                raise SigilParseError(
                    what_sigil_contract.SIGIL_ERR_MISSING_LEVEL,
                    cid,
                    axis,
                    effect_key,
                    missing_lvs[0],
                    _ptr(epath, "moreInfo"),
                    f"{axis} 缺少档位 {missing_lvs}（期望 {expected_levels[0]}..{expected_levels[-1]}）",
                )

            field_key = what_sigil_contract.AXIS_TO_FIELD_KEY[axis]
            for lv in expected_levels:
                sec = actual_map[lv]
                if not sec.body_paras:
                    raise SigilParseError(
                        what_sigil_contract.SIGIL_ERR_SHAPE_INVALID,
                        cid,
                        axis,
                        effect_key,
                        lv,
                        sec.header_path,
                        f"Lv.{lv} 缺少有效效果正文段",
                    )
                if axis == what_sigil_contract.AXIS_SECONDARY_EFFECT and not sec.conditions:
                    raise SigilParseError(
                        what_sigil_contract.SIGIL_ERR_CONDITION_INVALID,
                        cid,
                        axis,
                        effect_key,
                        lv,
                        sec.header_path,
                        f"协奏 Lv.{lv} 缺少激活条件",
                    )

                effect_pointers = [ptr for ptr, _ in sec.body_paras]
                value_text = "\n".join(text for _, text in sec.body_paras)
                extra: Dict[str, Any] = {
                    "axis": axis,
                    "effect_key": effect_key,
                    "effect_name": name,
                    "level": lv,
                    "effect_pointers": effect_pointers,
                    "conditions": [dict(c) for c in sec.conditions],
                }
                if axis == what_sigil_contract.AXIS_SUB_EFFECT:
                    extra.update(_extract_sub_note_extra(value_text, effect_name=name))
                ctx.add_fact(
                    field_key,
                    value_text,
                    effect_pointers[0],
                    qualifier=what_sigil_contract.make_sigil_qualifier(effect_key, lv),
                    extra=extra,
                    ordinal_override=axis_ordinal,
                )

            if more:
                ctx.add_chunk(_ptr(epath, "moreInfo"), more, "skill-more-info")
            if isinstance(entry.get("desc"), str) and desc:
                ctx.add_chunk(_ptr(epath, "desc"), desc, "skill-desc")
            for sub in ("name", "desc", "moreInfo"):
                holder = entry.get(sub)
                if isinstance(holder, dict):
                    for pi, para in enumerate(editor_paragraphs(holder)):
                        _walk_nodes(
                            para, _ptr(_ptr(_ptr(epath, sub), "data"), pi), ctx,
                            field_key=sub, side=None, entry_name=name or None,
                        )
    finally:
        ctx.headings.pop()


def _block_skill(bdata: Dict[str, Any], bpath: str, ctx: _Ctx) -> None:
    """skill-info：标题决定 field_key；同字段多条必须带 ordinal。"""
    block_title = (bdata.get("title") or "").strip()
    if (
        not ctx.nested_depth
        and block_title in ("主位效果", "辅位效果")
        and (ctx.art.entity_kind == "sigil" or ctx.art.category is None)
    ):
        _parse_sigil_effect_block(bdata, bpath, ctx, block_title=block_title)
        return
    field_key = _SKILL_FIELD.get(block_title, f"skill.{block_title or 'unnamed'}")
    if block_title:
        ctx.headings.append(block_title)
    tabs = bdata.get("tabs") or []
    tab_label = {}
    for tab in tabs:
        if isinstance(tab, dict):
            tab_label[tab.get("key")] = (tab.get("label") or "").strip()
    entries = bdata.get("skillList")
    if not isinstance(entries, list):
        ctx.note("missing_block_data", bpath, "skillList 不是数组")
        if block_title:
            ctx.headings.pop()
        return
    for si, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        epath = _ptr(_ptr(bpath, "skillList"), si)
        name = editor_text(entry.get("name")).strip()
        desc = editor_text(entry.get("desc")).strip()
        more = editor_text(entry.get("moreInfo")).strip()
        group = tab_label.get(entry.get("filterTabKey"), None)
        icon = entry.get("icon")
        if isinstance(icon, str) and icon.strip().startswith(("//", "http://", "https://")):
            ctx.add_media(
                icon.strip(), _ptr(epath, "icon"), 0,
                kind=KIND_IMAGE,
                role=ROLE_ICON,
                evidence=f"skill-info 条目图标字段 {epath}/icon",
                status=JUDGED,
                label=name or None,
                node_path=epath,
                equivalent_text=name or None,
            )
        if desc:
            ctx.add_fact(
                field_key,
                desc,
                _ptr(epath, "desc"),
                extra={
                    "name": name or None,
                    "block_title": block_title or None,
                    "tab": group,
                    "slot_index": si + 1,
                },
                ordinal_override=si + 1,
            )
        elif name:
            ctx.add_fact(
                field_key, name, _ptr(epath, "name"),
                extra={"name": name, "block_title": block_title or None, "tab": group, "slot_index": si + 1},
                ordinal_override=si + 1,
            )
        else:
            ctx.note("missing_key", epath, "skill-info 条目既无 desc 也无 name")
        if more:
            ctx.add_chunk(_ptr(epath, "moreInfo"), more, "skill-more-info")
        for sub in ("name", "desc", "moreInfo"):
            holder = entry.get(sub)
            if isinstance(holder, dict):
                for pi, para in enumerate(editor_paragraphs(holder)):
                    _walk_nodes(
                        para, _ptr(_ptr(_ptr(epath, sub), "data"), pi), ctx,
                        field_key=sub, side=None, entry_name=name or None,
                    )
    if block_title:
        ctx.headings.pop()


def _block_tab(bdata: Dict[str, Any], bpath: str, ctx: _Ctx) -> None:
    """tab-info：页签媒体分组（立绘/CG/壁纸/视频）。

    `tabList[i].content` 实测两种形状：**纯 URL 字符串数组**（715315 的 67 条立绘引用
    全在这里，不在富文本 image 节点内），以及**带 cover/src 的对象数组**（视频页签）。
    页签自身的 `type` 说明该组是 image 还是 video。
    """
    block_title = (bdata.get("title") or "").strip()
    if block_title:
        ctx.headings.append(block_title)
    tabs = bdata.get("tabList")
    if not isinstance(tabs, list):
        ctx.note("missing_block_data", bpath, "tabList 不是数组")
        if block_title:
            ctx.headings.pop()
        return
    for ti, tab in enumerate(tabs):
        if not isinstance(tab, dict):
            continue
        tpath = _ptr(_ptr(bpath, "tabList"), ti)
        group = (tab.get("title") or "").strip() or f"页签{ti + 1}"
        tab_type = (tab.get("type") or "").strip() or KIND_IMAGE
        items = tab.get("content")
        if not isinstance(items, list):
            ctx.note("missing_block_data", tpath, "页签 content 不是数组")
            continue
        for ui, item in enumerate(items):
            ipath = _ptr(_ptr(tpath, "content"), ui)
            if isinstance(item, str):
                item_kind = _url_class(item)
                item_role = _asset_role_for(item_kind)
                ctx.add_media(
                    item, ipath, ui,
                    kind=item_kind,
                    role=item_role,
                    evidence=(
                        f"tab-info 页签「{group}」的 content[{ui}] 直链"
                        + ("" if item_role == ROLE_ART else f"（{item_kind} 资产，不作图片候选）")
                    ),
                    status=JUDGED,
                    group_label=group,
                    node_path=f"{tpath}/content",
                )
                continue
            if not isinstance(item, dict):
                ctx.note("bad_page_shape", ipath, "页签媒体项既不是字符串也不是对象")
                continue
            for key, _kind_hint in (("src", _url_class(tab_type)), ("cover", KIND_IMAGE)):
                url = item.get(key)
                if not isinstance(url, str) or not url.strip():
                    continue
                if key == "src":
                    item_kind = _url_class(url)
                    item_role = _asset_role_for(item_kind)
                    item_status = JUDGED
                    extra_evidence = (
                        "" if item_role == ROLE_ART else f"（{item_kind} 资产，不作图片候选）"
                    )
                else:
                    # 封面是视频缩略图：按真实类型登记为图片，但**不当立绘**，进待复核
                    item_kind = KIND_IMAGE
                    item_role = ROLE_UNKNOWN
                    item_status = NEEDS_REVIEW
                    extra_evidence = "（视频封面，按图片登记但用途待复核，不作立绘候选）"
                ctx.add_media(
                    url, _ptr(ipath, key), ui,
                    kind=item_kind,
                    role=item_role,
                    evidence=f"tab-info 页签「{group}」的 content[{ui}].{key}" + extra_evidence,
                    status=item_status,
                    group_label=group,
                    node_path=ipath,
                )
    if block_title:
        ctx.headings.pop()


def _block_audio(bdata: Dict[str, Any], bpath: str, ctx: _Ctx) -> None:
    """audio-info：标题「基本信息」是秘纹元信息容器（实测 106 篇），不是语音。"""
    block_title = (bdata.get("title") or "").strip()
    if block_title:
        ctx.headings.append(block_title)
    is_voice = block_title != _AUDIO_META_TITLE
    tabs = bdata.get("tabs") or []
    locale_by_key = {}
    for tab in tabs:
        if isinstance(tab, dict):
            locale_by_key[tab.get("key")] = (tab.get("label") or "").strip() or None
    entries = bdata.get("list")
    if not isinstance(entries, list):
        ctx.note("missing_block_data", bpath, "audio-info.list 不是数组")
        if block_title:
            ctx.headings.pop()
        return
    for gi, group in enumerate(entries):
        if not isinstance(group, dict):
            continue
        gpath = _ptr(_ptr(bpath, "list"), gi)
        raw_gtitle = editor_text(group.get("title")).strip()
        # `分组标题1` 是上游未填分组名的占位串，不是真实分组名
        gtitle = "" if raw_gtitle in _AUDIO_PLACEHOLDER_GROUPS else raw_gtitle
        if gtitle:
            ctx.add_chunk(_ptr(gpath, "title"), gtitle, "audio-group-title")
        locale = locale_by_key.get(group.get("filterTabKey"))
        for ci, item in enumerate(group.get("content") or []):
            if not isinstance(item, dict):
                continue
            ipath = _ptr(_ptr(gpath, "content"), ci)
            name = editor_text(item.get("name")).strip()
            desc = editor_text(item.get("desc")).strip()
            if is_voice:
                if name:
                    ctx.add_fact(
                        "voice.line", name, _ptr(ipath, "name"),
                        extra={"locale": locale, "group": gtitle or None, "text": desc or None},
                    )
                if desc:
                    ctx.add_chunk(_ptr(ipath, "desc"), desc, "voice-text")
            else:
                if desc:
                    ctx.add_chunk(_ptr(ipath, "desc"), desc, "audio-meta")
            audio_url = item.get("audio")
            if isinstance(audio_url, str) and audio_url:
                ctx.add_media(
                    audio_url, _ptr(ipath, "audio"), ci,
                    kind=KIND_AUDIO,
                    role=ROLE_AUDIO_ASSET,
                    evidence=(
                        f"audio-info 语音条目 {ipath}"
                        if is_voice
                        else f"audio-info 元信息容器内的音频 {ipath}（非语音列表）"
                    ),
                    status=JUDGED if is_voice else NEEDS_REVIEW,
                    group_label=gtitle or None,
                    locale=locale,
                    label=name or None,
                    node_path=f"{ipath}/audio",
                )
            for sub in ("name", "desc"):
                holder = item.get(sub)
                if isinstance(holder, dict):
                    for pi, para in enumerate(editor_paragraphs(holder)):
                        _walk_nodes(
                            para, _ptr(_ptr(_ptr(ipath, sub), "data"), pi), ctx,
                            field_key=sub, side=None, entry_name=name or None,
                        )
    if block_title:
        ctx.headings.pop()


# illustrated-book 块类型 → 处理函数。集中映射避免同一类型在两处各写一遍分派
# （嵌套块与非嵌套块都用它，nested_depth 负责不重复登记事实）。
_BLOCK_TYPES = (
    "character-profile", "fight-info", "skill-info", "tab-info", "audio-info",
)

def _block_character_info(bdata: Dict[str, Any], bpath: str, ctx: _Ctx) -> None:
    """character-info：导航条目。图片与其 link 分处同一条目的 content / title 子树。

    这正是 728502 的反例：6 张导航图不是正文图，判定证据是「同一 infoList 项的
    title 子树带 link.url」，而不是图片尺寸。
    """
    ctx.headings.append((bdata.get("title") or "").strip() or "导航")
    entries = bdata.get("infoList")
    if not isinstance(entries, list):
        ctx.note("missing_block_data", bpath, "infoList 不是数组")
        ctx.headings.pop()
        return
    for ii, item in enumerate(entries):
        if not isinstance(item, dict):
            continue
        ipath = _ptr(_ptr(bpath, "infoList"), ii)
        title_text = editor_text(item.get("title")).strip()
        link_url = _first_link_url(item.get("title"))
        if title_text:
            ctx.add_chunk(_ptr(ipath, "title"), title_text, "nav-title")
        for sub in ("content", "title"):
            holder = item.get(sub)
            if not isinstance(holder, dict):
                continue
            for pi, para in enumerate(editor_paragraphs(holder)):
                ppath = _ptr(_ptr(_ptr(ipath, sub), "data"), pi)
                _walk_nav_para(para, ppath, ctx, link_url=link_url, title_text=title_text)
    ctx.headings.pop()


_BLOCK_HANDLERS = {
    "character-profile": _block_profile,
    "fight-info": _block_fight,
    "skill-info": _block_skill,
    "tab-info": _block_tab,
    "audio-info": _block_audio,
}

def _walk_nav_para(
    para: Any, path: str, ctx: _Ctx, *, link_url: Optional[str], title_text: str
) -> None:
    if not isinstance(para, dict):
        return
    for ci, child in enumerate(para.get("children") or []):
        cpath = _ptr(_ptr(path, "children"), ci)
        if not isinstance(child, dict):
            continue
        if child.get("type") == "link":
            _count_link(ctx, child.get("url"))
            continue
        if child.get("type") == "image" and isinstance(child.get("src"), str):
            if link_url:
                ctx.add_media(
                    child["src"], _ptr(cpath, "src"), ci,
                    kind=_url_class(child["src"]),
                    role=ROLE_NAV,
                    evidence=(
                        f"同一 infoList 项 {path.rsplit('/data/', 1)[0]} 的 title 子树带 link "
                        f"{link_url}，图片位于 content 子树 → 导航图"
                    ),
                    status=JUDGED,
                    label=title_text or None,
                    node_path=cpath,
                )
            else:
                ctx.add_media(
                    child["src"], _ptr(cpath, "src"), ci,
                    kind=_url_class(child["src"]),
                    role=ROLE_UNKNOWN,
                    evidence=f"导航条目内图片但未找到对应 link：{cpath}",
                    status=NEEDS_REVIEW,
                    label=title_text or None,
                    node_path=cpath,
                )


def _first_link_url(node: Any) -> Optional[str]:
    if isinstance(node, dict):
        if node.get("type") == "link" and isinstance(node.get("url"), str) and node["url"]:
            return node["url"]
        for value in node.values():
            found = _first_link_url(value)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _first_link_url(value)
            if found:
                return found
    return None


# ---------------------------------------------------------------- tjmeta 分支


def _parse_tjmeta(doc: Dict[str, Any], ctx: _Ctx) -> None:
    art = ctx.art
    for key, kind in (("content_bg", KIND_BACKGROUND), ("content_wap_bg", KIND_BACKGROUND)):
        url = doc.get(key)
        if isinstance(url, str) and url.strip():
            ctx.add_media(
                url.strip(), f"/{key}", 0,
                kind=kind,
                role=ROLE_PAGE_BACKGROUND,
                evidence=f"页面背景字段 {key}（不是攻略正文图）",
                status=JUDGED,
                group_label="页面背景",
                node_path=f"/{key}",
            )

    live2d_raw = doc.get("content_live_2d")
    if isinstance(live2d_raw, str) and live2d_raw.strip():
        try:
            live2d = json.loads(live2d_raw)
        except Exception as exc:
            ctx.note("bad_embedded_json", "/content_live_2d", f"{type(exc).__name__}: {exc}")
            live2d = None
        if live2d is not None:
            # `:parsed` 段表示「先对该字段的 JSON 字符串做 json.loads，再继续按指针走」，
            # 回读时由 resolve_pointer() 处理，不是原文里真有的键名
            _register_live2d(live2d, _EMBEDDED_LIVE2D, ctx)
    elif isinstance(live2d_raw, list):
        _register_live2d(live2d_raw, _EMBEDDED_LIVE2D, ctx)

    pages = doc.get("pages")
    if not isinstance(pages, list):
        ctx.note("bad_page_shape", "/pages", "pages 不是数组")
        return
    side_texts: Dict[str, List[str]] = {}
    for pi, page in enumerate(pages):
        if not isinstance(page, dict):
            ctx.note("bad_page_shape", _ptr("/pages", pi), "页不是对象")
            continue
        ppath = _ptr("/pages", pi)
        page_title = (page.get("title") or "").strip()
        ctx.headings.append(page_title or f"第{pi + 1}页")
        if isinstance(page.get("icon"), str) and page["icon"].lstrip().startswith("<svg"):
            art.icon_svg += 1
        for side_key, side_name in (("data", "pc"), ("wapData", "mobile")):
            side_doc = page.get(side_key)
            spath = _ptr(ppath, side_key)
            if not isinstance(side_doc, dict):
                ctx.note("pages_missing_side", spath, f"缺 {side_key} 设计稿")
                continue
            texts = _walk_design(side_doc, spath, ctx, side=side_name, page_title=page_title)
            side_texts[side_name] = texts
        ctx.headings.pop()

    if "pc" in side_texts or "mobile" in side_texts:
        pc = _norm_space("".join(side_texts.get("pc") or []))
        mb = _norm_space("".join(side_texts.get("mobile") or []))
        art.dual_side_text_equal = bool(pc) and pc == mb
        if pc and mb and pc != mb:
            ctx.note(
                "dual_side_text_differs",
                "/pages/0",
                "PC 与移动设计稿归一化文本不一致（保留两端原位置）",
            )


def _register_live2d(entries: Any, path: str, ctx: _Ctx) -> None:
    """立绘资源：cover/lh 是图片；model3/moc3/纹理是模型资源，不是 QQ 图片。"""
    if not isinstance(entries, list):
        return
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        epath = _ptr(path, i)
        title = (entry.get("title") or "").strip()
        for key in ("cover", "lh"):
            url = entry.get(key)
            if isinstance(url, str) and url.strip():
                ctx.add_media(
                    url.strip(), _ptr(epath, key), 0,
                    kind=KIND_IMAGE,
                    role=ROLE_ART,
                    evidence=f"立绘资源 {epath}.{key}（封面/立绘整图）",
                    status=JUDGED,
                    group_label=f"立绘/{title}" if title else "立绘",
                    label=title or None,
                    node_path=epath,
                )
        _walk_model_assets(entry.get("live2d"), _ptr(epath, "live2d"), ctx, title=title)


def _walk_model_assets(node: Any, path: str, ctx: _Ctx, *, title: str) -> None:
    if isinstance(node, list):
        for i, item in enumerate(node):
            _walk_model_assets(item, _ptr(path, i), ctx, title=title)
        return
    if isinstance(node, str):
        _register_asset_url(node, path, ctx, title=title)
        return
    if not isinstance(node, dict):
        return
    for key, value in node.items():
        if isinstance(value, (str, list, dict)):
            _walk_model_assets(value, _ptr(path, key), ctx, title=title)


def _register_asset_url(url: str, path: str, ctx: _Ctx, *, title: str) -> None:
    url = url.strip()
    if not url.startswith(("//", "http://", "https://")):
        return
    kind = _url_class(url)
    ctx.add_media(
        url, path, 0,
        kind=kind,
        role=ROLE_LIVE2D_ASSET,
        evidence=(
            f"Live2D 模型资源 {path}；资源不是可直接发送的图片"
            if kind == KIND_LIVE2D
            else f"Live2D 附属纹理/资源 {path}"
        ),
        status=NEEDS_REVIEW,
        group_label=f"Live2D/{title}" if title else "Live2D",
        node_path=path,
    )


def _walk_design(
    doc: Dict[str, Any], path: str, ctx: _Ctx, *, side: str, page_title: str
) -> List[str]:
    """设计稿：container/element 树，element 的 props.content 是富文本、props.src 是图。"""
    texts: List[str] = []
    state = {"ord": 0}

    def rec(node: Any, npath: str) -> None:
        if isinstance(node, list):
            for i, child in enumerate(node):
                rec(child, _ptr(npath, i))
            return
        if not isinstance(node, dict):
            return
        ntype = node.get("nodeType")
        et = node.get("elementType")
        props = node.get("props") if isinstance(node.get("props"), dict) else {}
        if ntype == "element":
            label = (node.get("name") or "").strip()
            if et == "text":
                content = props.get("content")
                text = "".join(rich_text(p) for p in content or []) if isinstance(content, list) else rich_text(content)
                text = text.replace("\ufeff", "").strip()
                if text:
                    texts.append(text)
                    ctx.add_chunk(
                        _ptr(npath, "props"),
                        text,
                        f"design-text:{side}",
                    )
            elif et == "image":
                src = props.get("src")
                if isinstance(src, str) and src.strip():
                    state["ord"] += 1
                    ctx.add_media(
                        src.strip(), _ptr(_ptr(npath, "props"), "src"), state["ord"],
                        kind=KIND_IMAGE,
                        role=ROLE_ART,
                        evidence=f"立绘设计稿 {side} 端 {npath} 的图片元素（页名「{page_title}」）",
                        status=JUDGED,
                        group_label=f"设计稿/{page_title}/{side}" if page_title else f"设计稿/{side}",
                        label=label or None,
                        node_path=npath,
                        side=side,
                    )
            elif et not in (None, "shape"):
                ctx.note("unknown_block", npath, f"未知设计稿元素类型 {et!r}")
        for key, value in node.items():
            if key in ("props", "style"):
                continue
            if isinstance(value, (list, dict)):
                rec(value, _ptr(npath, key))

    # `children` 这一层不能省：source_path 必须能按 JSON Pointer 回原文取到节点
    rec(doc.get("children"), _ptr(path, "children"))
    return texts


# ---------------------------------------------------------------- 专题表格结构化抽取（712509 卡池 / 727328 CV）

_YEAR_HINT_RE = re.compile(r"(20\d{2})\s*年?")
_DATE_PART_RE = re.compile(r"^(?:(\d{2,4})\.)?(\d{1,2})\.(\d{1,2})$")
_CV_ZH_RE = re.compile(r"^(?:中配|中文配音)\s*[:：]\s*(.+)$")
_CV_JA_RE = re.compile(r"^(?:日配|日文配音)\s*[:：]\s*(.+)$")


def _cell_paragraphs(cell: Dict[str, Any]) -> List[str]:
    """抽取表格单元格内每个非空段落文本（避免人物名与秘纹名粘连）。"""
    out: List[str] = []
    for child in cell.get("children") or []:
        if isinstance(child, dict):
            text = rich_text(child.get("children") if "children" in child else child).strip()
        else:
            text = rich_text(child).strip()
        if text:
            out.append(text)
    return out


def parse_pool_period(
    raw_period: str, *, default_year: Optional[int] = None
) -> Tuple[Optional[str], Optional[str]]:
    """解析卡池时间区间字符串，校验合法日期、闰年、跨年与起止先后。

    支持：
    - `26.11.17-26.12.01` -> ('2026-11-17', '2026-12-01')
    - `25.12.30-26.1.20`  -> ('2025-12-30', '2026-01-20')
    - `26.10.6-26.10.27`  -> ('2026-10-06', '2026-10-27')
    - 缺省年仅在 default_year 已由栏目/表头确认时补齐；非法日期或逆序返回 (None, None)。
    """
    raw = (raw_period or "").strip().replace("—", "-").replace("–", "-").replace("~", "-").replace("～", "-")
    parts = [p.strip() for p in raw.split("-") if p.strip()]
    if len(parts) != 2:
        return None, None
    m1 = _DATE_PART_RE.match(parts[0])
    m2 = _DATE_PART_RE.match(parts[1])
    if not m1 or not m2:
        return None, None

    def _full_year(y_raw: Optional[str], fallback: Optional[int]) -> Optional[int]:
        if y_raw is None:
            return fallback
        y = int(y_raw)
        if len(y_raw) == 2:
            return 2000 + y
        return y if 2000 <= y <= 2100 else None

    y1 = _full_year(m1.group(1), default_year)
    if y1 is None:
        return None, None
    m_start, d_start = int(m1.group(2)), int(m1.group(3))

    y2 = _full_year(m2.group(1), y1 if m2.group(1) is None else None)
    if y2 is None:
        return None, None
    m_end, d_end = int(m2.group(2)), int(m2.group(3))
    if m2.group(1) is None and (m_end, d_end) < (m_start, d_start):
        # 显式跨年如 12.30-1.20（同表年份内顺延一年）
        y2 = y1 + 1

    try:
        dt_start = date(y1, m_start, d_start)
        dt_end = date(y2, m_end, d_end)
    except ValueError:
        return None, None
    if dt_end < dt_start:
        return None, None
    return dt_start.isoformat(), dt_end.isoformat()


def _extract_special_tables(doc: List[Any], art: ParsedArticle) -> None:
    """从已知结构化表提取精确关系：712509 卡池配套、727328 角色 CV。"""
    def walk_tables(nodes: Any, path: str, section_label: str, year_hint: Optional[int]) -> None:
        if not isinstance(nodes, list):
            return
        for i, node in enumerate(nodes):
            if not isinstance(node, dict):
                continue
            npath = _ptr(path, i)
            ntype = node.get("type")
            if ntype == "flod":
                ftitle = (node.get("title") or "").strip()
                m_yr = _YEAR_HINT_RE.search(ftitle)
                next_year = int(m_yr.group(1)) if m_yr else year_hint
                walk_tables(node.get("children") or [], _ptr(npath, "children"), ftitle or section_label, next_year)
            elif ntype == "table":
                _inspect_table_for_specials(node, npath, art, section_label, year_hint)

    walk_tables(doc, "", "", None)


def _inspect_table_for_specials(
    table_node: Dict[str, Any],
    tpath: str,
    art: ParsedArticle,
    section_label: str,
    year_hint: Optional[int],
) -> None:
    rows = table_node.get("children") or []
    if len(rows) < 2 or not isinstance(rows[0], dict):
        return
    header_cells = [rich_text(c.get("children")).strip() for c in (rows[0].get("children") or []) if isinstance(c, dict)]
    header_joined = "|".join(header_cells)

    # 1. 712509 卡池表：必须匹配三列表头「卡池图 | 旅人 / 秘纹名 | 卡池时间」，排除两列更新记录表
    if (
        len(header_cells) >= 3
        and "卡池图" in header_cells[0]
        and ("旅人" in header_cells[1] or "秘纹" in header_cells[1])
        and "卡池时间" in header_cells[2]
    ):
        for ri, row in enumerate(rows[1:], start=1):
            if not isinstance(row, dict):
                continue
            cells = row.get("children") or []
            if len(cells) < 3:
                continue
            rpath = _ptr(_ptr(tpath, "children"), ri)
            paras = _cell_paragraphs(cells[1]) if isinstance(cells[1], dict) else []
            period_raw = " ".join(_cell_paragraphs(cells[2])) if isinstance(cells[2], dict) else ""
            is_rerun = False
            cleaned: List[str] = []
            for token in paras:
                t = token.strip()
                if t in ("（复刻）", "(复刻)", "复刻"):
                    is_rerun = True
                    continue
                if t.startswith(("（复刻）", "(复刻)")):
                    is_rerun = True
                    t = re.sub(r"^[（(]复刻[)）]\s*", "", t).strip()
                if t:
                    cleaned.append(t)
            if len(cleaned) != 2:
                art.notes.append(
                    Note("pool_row_unparsed", rpath, f"卡池行旅人/秘纹段落数非 2: {paras!r}")
                )
                continue
            start_d, end_d = parse_pool_period(period_raw, default_year=year_hint)
            if period_raw and (start_d is None or end_d is None):
                art.notes.append(
                    Note("pool_date_unparsed", rpath, f"卡池日期无法精确解析: {period_raw!r}")
                )
            art.pool_pairs.append(
                PoolPairRecord(
                    character_name=cleaned[0],
                    sigil_name=cleaned[1],
                    raw_period=period_raw,
                    start_date=start_d,
                    end_date=end_d,
                    is_rerun=is_rerun,
                    source_path=rpath,
                    section_label=section_label,
                )
            )
        return

    # 2. 727328 配音人员表：头图 | 角色名 | 角色cv
    if (
        len(header_cells) >= 3
        and "角色名" in header_cells[1]
        and "cv" in header_joined.lower()
    ):
        for ri, row in enumerate(rows[1:], start=1):
            if not isinstance(row, dict):
                continue
            cells = row.get("children") or []
            if len(cells) < 3:
                continue
            rpath = _ptr(_ptr(tpath, "children"), ri)
            role_name = "".join(_cell_paragraphs(cells[1])).strip() if isinstance(cells[1], dict) else ""
            cv_raw = "\n".join(_cell_paragraphs(cells[2])) if isinstance(cells[2], dict) else ""
            if not role_name or not cv_raw:
                continue
            cv_zh: Optional[str] = None
            cv_ja: Optional[str] = None
            for line in re.split(r"[\r\n]+", cv_raw):
                item = line.strip()
                if not item:
                    continue
                m_zh = _CV_ZH_RE.match(item)
                m_ja = _CV_JA_RE.match(item)
                if m_zh:
                    cv_zh = m_zh.group(1).strip()
                elif m_ja:
                    cv_ja = m_ja.group(1).strip()
            if cv_zh or cv_ja:
                art.cv_rows.append(
                    CvRecord(
                        role_name=role_name,
                        cv_zh=cv_zh,
                        cv_ja=cv_ja,
                        source_path=rpath,
                    )
                )


# ---------------------------------------------------------------- 便捷入口


def parse_raw_dir_entry(
    detail_payload: Dict[str, Any],
    *,
    tree_path: Optional[str] = None,
    list_item: Optional[Dict[str, Any]] = None,
    list_updated_at: Optional[int] = None,
    raise_sigil_error: bool = False,
) -> ParsedArticle:
    """响应体可能是 `{code,msg,data}` 包一层，也可能直接是 data 段。

    在线调用方默认将 `SigilParseError` 映射为 `STATUS_SIGIL_ERROR` + `notes`
    （带 cid / source_url / JSON Pointer 供上游 `bad_article` 拦截）；传
    `raise_sigil_error=True` 则直接透传异常。
    """
    data = detail_payload.get("data") if isinstance(detail_payload, dict) and "data" in detail_payload else detail_payload
    if not isinstance(data, dict):
        raise ValueError("detail 响应缺少 data 段")
    code = detail_payload.get("code") if isinstance(detail_payload, dict) else None
    art = _parse_detail_core(
        data,
        tree_path=tree_path,
        list_item=list_item,
        list_updated_at=list_updated_at,
        catch_sigil_error=not raise_sigil_error,
    )
    if code not in (None, 0):
        if art.status != STATUS_SIGIL_ERROR:
            art.status = STATUS_PARTIAL
        art.notes.append(Note("upstream_code", "", f"上游 code={code}"))
    return art


def iter_media_by_kind(media: Iterable[MediaRef], kinds: Tuple[str, ...]) -> List[MediaRef]:
    return [m for m in media if m.kind in kinds]


def resolve_pointer(doc: Any, pointer: str) -> Tuple[bool, Any]:
    """按 `source_path` 回读原文，返回 `(是否命中, 值)`。

    处理两种非纯 RFC 6901 的情况（都是"字符串里装着 JSON"造成的）：

    - `.../content_live_2d:parsed/...`：先把该字段的 JSON 字符串 `json.loads`，再继续下钻；
    - `.../src` 指向 iframe 串时，命中值就是**原串**（派生 URL 在 `media_ref.url` 里，
      证据在 `role_evidence` 里写明）。

    复核工具与测试都走这个函数，避免「解析器能写、回读走不通」的路径。
    """
    cur = doc
    for raw in [s for s in pointer.split("/") if s]:
        key = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, list):
            try:
                index = int(key)
            except ValueError:
                return False, None
            if index < 0 or index >= len(cur):
                return False, None
            cur = cur[index]
            continue
        if isinstance(cur, dict):
            if key not in cur:
                if key.endswith(_EMBEDDED_MARK):
                    base = key[: -len(_EMBEDDED_MARK)]
                    if base in cur and isinstance(cur[base], str):
                        try:
                            cur = json.loads(cur[base])
                            continue
                        except Exception:
                            return False, None
                return False, None
            cur = cur[key]
            continue
        return False, None
    return True, cur


def _walk_and_collect_paths(doc: Any) -> Iterable[str]:
    """调试辅助：把原文里所有可达指针列出来（不做索引，只在诊断时用）。"""
    def rec(node: Any, path: str) -> Iterable[str]:
        yield path
        if isinstance(node, dict):
            for key, value in node.items():
                yield from rec(value, _ptr(path, key))
        elif isinstance(node, list):
            for index, value in enumerate(node):
                yield from rec(value, _ptr(path, index))

    return rec(doc, "")


# ---------------------------------------------------------------- xtlrwiki 三族适配器
#
# 三族详情页的修订正文是纯 JSON（MediaWiki 报告的内容模型仍是 wikitext，取数口径是
# 修订正文而不是页面渲染）。它们与 GameKee 分支共用 `Fact` / `Chunk` / `Term` /
# `MediaRef`，但身份来自「命名空间 + pageid + revid」，不套用 GameKee 的整数
# content_id 和 URL 模板；解析不联网、不读 SQLite。
#
# 解析纪律（对齐计划 §3、§4、§6 与 P0 实测）：
#
# - 面板 90 是可查上限：旅人原始 `levelMap` 有 1..91 键且 90 与 91 逐值相等（42/42），
#   页面滑条止于 90，因此 91 只随原文留档，不生成事实；秘纹 `levelMap` 实测就是 1..90。
# - 礼物只产出待关联记录（道具 ID + 喜恶 + 类别 + 来源路径）。类别不是道具名，正式
#   道具名要跨页关联，由 P3 完成，所以这里不生成 `gift.*` 事实。
# - `dating` 不产出任何事实、文本块或词条，只留一条「已按计划排除」的结构观察。
# - 倍率双存：`value_text` 只清色标，数字与分段一个字不改；可确认的片段（属性、单位、
#   基数、次数、分段）进 `extra`，多个值**不合成为一个总值**。语义（伤害/概率/增益/
#   时长/层数）不猜；只有原文写出「持续 N 秒」「可叠加 N 层」这类明确单位时，才另记
#   一条标量，且不与百分比混为同一种倍率。

WIKI_BASE_URL = "https://www.xtlrwiki.cc/index.php"

WIKI_NS_TRAVELER = 3000
WIKI_NS_SIGIL = 3002
WIKI_NS_ITEM = 3004

WIKI_KIND_TRAVELER = "traveler"
WIKI_KIND_SIGIL = "sigil"
WIKI_KIND_ITEM = "item"

SCHEMA_WIKI_TRAVELER = "xtlrwiki.traveler"
SCHEMA_WIKI_SIGIL = "xtlrwiki.sigil"
SCHEMA_WIKI_ITEM = "xtlrwiki.item"

# 命名空间不在三族范围内；撤页/无修订与坏 JSON 各自独立状态，都不当成功解析
STATUS_UNKNOWN_NAMESPACE = "unknown_namespace"
STATUS_MISSING_REVISION = "missing_revision"

_WIKI_KIND_BY_NS = {
    WIKI_NS_TRAVELER: WIKI_KIND_TRAVELER,
    WIKI_NS_SIGIL: WIKI_KIND_SIGIL,
    WIKI_NS_ITEM: WIKI_KIND_ITEM,
}

_SCHEMA_BY_KIND = {
    WIKI_KIND_TRAVELER: SCHEMA_WIKI_TRAVELER,
    WIKI_KIND_SIGIL: SCHEMA_WIKI_SIGIL,
    WIKI_KIND_ITEM: SCHEMA_WIKI_ITEM,
}

# 三族必见字段：缺项记 note，不静默当空值；一个都不在才算未知 schema
_WIKI_REQUIRED_KEYS = {
    WIKI_KIND_TRAVELER: (
        "levelMap", "abilities", "potentials", "talents", "gifts", "archive",
    ),
    WIKI_KIND_SIGIL: ("levelMap", "mainEffects", "subEffects", "secondaryEffects"),
    WIKI_KIND_ITEM: ("name", "desc", "icon", "rarity", "literary"),
}

# 面板等级上限：页面滑条止于 90
PANEL_MAX_LEVEL = 90

# 旅人 levelMap 的英文键 → 规范字段（信用 GameKee 同一套 `stat.*` 才能跨源对齐）
_TRAVELER_PANEL_STAT = {
    "Hp": ("stat.hp", "生命"),
    "Atk": ("stat.attack", "攻击"),
    "Def": ("stat.defense", "防御"),
    "CritRate": ("stat.crit_rate", "暴击率"),
    "CritPower": ("stat.crit_dmg", "暴击伤害"),
}
_TRAVELER_PANEL_ORDER = ("Hp", "Atk", "Def", "CritRate", "CritPower")

# 能力槽：原文只有「普/主/援/绝」，对外语义在 slot_label 里给中文全称
_ABILITY_SLOTS = {
    "普": ("normal", "普攻"),
    "主": ("main", "主控技"),
    "援": ("support", "援护技"),
    "绝": ("ultimate", "绝招"),
}

# 潜能标签：高稀有度潜能归为稀有，但保留原始标签文本
_POTENTIAL_TAG_KIND = {
    "核心潜能": "core",
    "高稀有度潜能": "rare",
    "普通潜能": "normal",
}

# 旅人 archive 子项 → 字段键。生日/所属/武器/地址/经验/薪资/技能 沿用 GameKee 同名键，
# 这样两源同口径时能合并成一条事实；`所属` 是势力，不能和 `faction`（势力列表）混。
_ARCHIVE_FIELDS = {
    "name": "profile.name",
    "skill": "profile.skill_note",
    "reason": "profile.reason",
    "salary": "salary",
    "weapon": "weapon",
    "address": "address",
    "birthday": "birthday",
    "experience": "experience",
    "affiliation": "affiliation",
}

# 道具稀有度（计划 §2 本批映射）：不按数值大小猜颜色，也不从图标倒推 ID
_ITEM_RARITY_LABEL = {1: "彩", 2: "金", 3: "蓝", 4: "绿", 5: "灰"}

# 会让 pending 状态转成 partial 的 note：结构缺项或缺关键值，不是「未收录」
_WIKI_HARD_NOTES = (
    "missing_key",
    "bad_effect_shape",
    "bad_level_value",
    "unknown_panel_key",
    "unknown_ability_slot",
    "levels_not_contiguous",
    "unknown_schema",
)


@dataclass(slots=True)
class RatioToken:
    """描述文本里一个可确认的百分比片段（倍率双存用）。

    `count` 只在原文自带 `xN` / `×N` / `*N` 时才有值。**不做乘法**：`6.8%x2` 记成
    6.8% 每次、2 次，不记成 13.6%；更不会把不同片段相加成「总倍率」。
    """

    index: int
    raw: str
    value_text: str
    value: float
    unit: str
    count: Optional[int]
    attribute: Optional[str]
    attribute_status: str
    segment: Optional[str]
    start: int
    end: int
    after: str = ""

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "index": self.index,
            "raw": self.raw,
            "value": self.value_text,
            "unit": self.unit,
            "attribute": self.attribute,
            "attribute_status": self.attribute_status,
            "position": {"start": self.start, "end": self.end},
        }
        if self.count is not None:
            out["count"] = self.count
            out["per"] = "each"
        if self.segment:
            out["segment"] = self.segment
        if self.after:
            # 紧跟其后的原文片段：门槛（「低于50%时」）、概率（「30%概率」）这类差异
            # 只能从这里看出来，所以照录，不替它归类
            out["after"] = self.after
        return out


@dataclass(slots=True)
class ScalarToken:
    """带明确单位的数值（秒 / 层），与百分比分开存，避免混成同一种倍率。"""

    index: int
    raw: str
    value_text: str
    value: float
    unit: str
    kind: str
    start: int
    end: int

    def as_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "raw": self.raw,
            "value": self.value_text,
            "unit": self.unit,
            "kind": self.kind,
            "position": {"start": self.start, "end": self.end},
        }


@dataclass(slots=True)
class GiftRelation:
    """礼物**待关联**记录：类别名不是道具名，正式名要跨页按道具 ID 关联。"""

    traveler_id: str
    item_id: str
    polarity: str
    category_name: str
    source_path: str
    rarity: Optional[int] = None
    icon: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "traveler_id": self.traveler_id,
            "item_id": self.item_id,
            "polarity": self.polarity,
            "category_name": self.category_name,
            "rarity": self.rarity,
            "icon": self.icon,
            "source_path": self.source_path,
        }


@dataclass(slots=True)
class ParsedWikiPage:
    """一篇 xtlrwiki 详情修订的解析结果（与 `ParsedArticle` 平行，字段不共用）。"""

    namespace: int
    pageid: int
    title: str
    game_id: str
    name: str
    kind: str
    schema: str
    status: str
    source_url: str
    raw_sha256: str
    raw_json: str
    revid: Optional[int] = None
    rev_timestamp: Optional[str] = None
    levels: List[int] = field(default_factory=list)
    facts: List[Fact] = field(default_factory=list)
    chunks: List[Chunk] = field(default_factory=list)
    terms: List[Term] = field(default_factory=list)
    media: List[MediaRef] = field(default_factory=list)
    gifts: List[GiftRelation] = field(default_factory=list)
    notes: List[Note] = field(default_factory=list)

    @property
    def display_name(self) -> str:
        return self.name or self.title


# ---------------------------------------------------------------- 倍率片段抽取

_COLOR_TAG_RE = re.compile(r"<color(?:=[^>]*)?>|</color>", re.I)
_RATIO_RE = re.compile(r"(?P<num>\d+(?:\.\d+)?)\s*[%％]\s*(?:[xX×*]\s*(?P<count>\d+))?")
_SEGMENT_RE = re.compile(r"第?[一二三四五六七八九十]段")
_SENTENCE_BREAKS = "。；;！!？?"

# 属性词表：只用于**判定紧邻的前缀是不是属性名**，不用于猜语义
_RATIO_ATTR_LEXICON = (
    "攻击力", "攻击", "生命值", "生命", "防御力", "防御", "暴击伤害", "暴击率", "暴击",
    "韧性", "治疗量", "护盾值", "护盾", "充能效率", "速度",
    "水系伤害", "火系伤害", "地系伤害", "风系伤害", "光系伤害", "暗系伤害",
    "技能伤害", "普攻伤害", "绝招伤害", "造成伤害", "受到伤害", "伤害",
) + tuple(
    # 元素 + 伤害类型的复合写法（原文实见「受到风系技能伤害提升」）：单独写「技能伤害」
    # 会把元素归属丢掉，所以复合形式必须先在词表里出现，长匹配才有东西可比。
    f"{elem}系{kind}伤害"
    for elem in ("水", "火", "地", "风", "光", "暗")
    for kind in ("普攻", "技能", "绝招")
)
_BRIDGE_FILLER_RE = re.compile(r"(?:提升|增加|提高|降低|减少|额外|使得|使|为|至|了|的|：|:|\s)+")
_CHAIN_SEPARATORS = ("、", "，", ",", " ")

_SCALAR_RULES = (
    (re.compile(r"持续\s*(?P<num>\d+(?:\.\d+)?)\s*秒"), "duration", "秒"),
    (re.compile(r"可?叠加\s*(?P<num>\d+)\s*层"), "stack_limit", "层"),
)


def _detag(text: str) -> Tuple[str, List[int]]:
    """去掉 `<color>` 色标，并保留「净化串下标 → 原串下标」映射。

    映射是必需的：`extra` 里的位置要指回**原文**，而清色标只影响展示。
    """
    plain: List[str] = []
    index: List[int] = []
    pos = 0
    for match in _COLOR_TAG_RE.finditer(text):
        while pos < match.start():
            plain.append(text[pos])
            index.append(pos)
            pos += 1
        pos = match.end()
    while pos < len(text):
        plain.append(text[pos])
        index.append(pos)
        pos += 1
    return "".join(plain), index


def _clean_color(text: str) -> str:
    """展示用文本：只清色标，数字与分段原样保留。"""
    return _COLOR_TAG_RE.sub("", text)


def _attribute_before(plain: str, start: int, window: int = 16) -> Tuple[Optional[str], str]:
    """判定紧邻的百分比片段属于哪个属性。

    只在「属性名与数值之间只隔着 提升/至/：这类连接词」时才认；中间夹着别的数字、
    百分号或别的成分就返回 `ambiguous` —— 宁可只留原文，也不给一个像样的伪归属。
    """
    prefix = plain[max(0, start - window):start]
    cut = max((prefix.rfind(ch) for ch in _SENTENCE_BREAKS), default=-1)
    if cut >= 0:
        prefix = prefix[cut + 1:]
    cut = max(prefix.rfind("%"), prefix.rfind("％"))
    if cut >= 0:
        prefix = prefix[cut + 1:]
    best: Optional[Tuple[int, int, str]] = None
    for attr in _RATIO_ATTR_LEXICON:
        idx = prefix.rfind(attr)
        if idx < 0:
            continue
        # 只用「属性名 + 连接词」贴着数值的那一段：`提升`/`至`/`：` 之外的内容说明
        # 中间还夹着别的成分，此时不认这个属性。紧贴（无连接词）是最强的证据。
        bridge = prefix[idx + len(attr):]
        if bridge.strip() and not _BRIDGE_FILLER_RE.fullmatch(bridge):
            continue
        cand = (len(attr), idx, attr)
        # 重叠词优先取更长、更具体的那个：`水系技能伤害` 不能被降级成 `技能伤害`，
        # 否则元素归属就丢了——这正是跨元素混淆的来源。
        if best is None or cand[:2] > best[:2]:
            best = cand
    if best is None:
        return None, "absent"
    return best[2], "confident"


def _segment_before(plain: str, start: int) -> Optional[str]:
    """取同一分句里最近的「X段」标记，用于保留分段（不重排、不合并）。"""
    prefix = plain[max(0, start - 40):start]
    cut = max((prefix.rfind(ch) for ch in _SENTENCE_BREAKS), default=-1)
    if cut >= 0:
        prefix = prefix[cut + 1:]
    last: Optional[re.Match[str]] = None
    for match in _SEGMENT_RE.finditer(prefix):
        last = match
    return last.group(0) if last else None


def _after_snippet(plain: str, end: int, window: int = 12) -> str:
    """取片段之后的一小段原文，供区分门槛/概率/时长这类修饰；只照录，不归类。"""
    tail = plain[end:end + window]
    cut = max((tail.find(ch) for ch in _SENTENCE_BREAKS), default=-1)
    if cut >= 0:
        tail = tail[:cut]
    return tail.strip()


def extract_ratio_tokens(text: str) -> List[RatioToken]:
    """抽取可确认的百分比片段；`count` 来自原文 `xN`，绝不合成总值。"""
    if not isinstance(text, str) or not text:
        return []
    plain, index_map = _detag(text)
    if not index_map:
        return []
    tokens: List[RatioToken] = []
    prev_attr: Optional[str] = None
    prev_plain_end = 0
    for match in _RATIO_RE.finditer(plain):
        start, end = match.span()
        attribute, status = _attribute_before(plain, start)
        if attribute is None:
            # 并列写法 `攻击力17.1%、19%`：后一个值沿用同一分句里前一个属性的归属，
            # 仅当两者之间只隔分隔符时才继承；这是「同一短语的并列值」，不是跨句套用。
            tail = plain[prev_plain_end:start]
            if prev_attr and tail and all(ch in _CHAIN_SEPARATORS for ch in tail):
                attribute, status = prev_attr, "inherited"
        if attribute is not None:
            prev_attr = attribute
        prev_plain_end = end
        orig_start = index_map[start]
        orig_end = index_map[end - 1] + 1
        count_raw = match.group("count")
        tokens.append(
            RatioToken(
                index=len(tokens),
                raw=text[orig_start:orig_end],
                value_text=match.group("num"),
                value=float(match.group("num")),
                unit="%",
                count=int(count_raw) if count_raw else None,
                attribute=attribute,
                attribute_status=status,
                segment=_segment_before(plain, start),
                start=orig_start,
                end=orig_end,
                after=_after_snippet(plain, end),
            )
        )
    return tokens


def extract_scalar_tokens(text: str) -> List[ScalarToken]:
    """抽取带明确单位的数值（持续时间 / 堆叠上限），不与百分比混为一类。"""
    if not isinstance(text, str) or not text:
        return []
    plain, index_map = _detag(text)
    if not index_map:
        return []
    tokens: List[ScalarToken] = []
    for pattern, kind, unit in _SCALAR_RULES:
        for match in pattern.finditer(plain):
            start, end = match.span()
            tokens.append(
                ScalarToken(
                    index=0,
                    raw=text[index_map[start]:index_map[end - 1] + 1],
                    value_text=match.group("num"),
                    value=float(match.group("num")),
                    unit=unit,
                    kind=kind,
                    start=index_map[start],
                    end=index_map[end - 1] + 1,
                )
            )
    tokens.sort(key=lambda t: t.start)
    for i, token in enumerate(tokens):
        token.index = i
    return tokens


def numeric_profile(text: str) -> Dict[str, Any]:
    """描述文本的可确认数值片段；空则返回空 dict（不给空壳键）。"""
    out: Dict[str, Any] = {}
    ratios = extract_ratio_tokens(text)
    scalars = extract_scalar_tokens(text)
    if ratios:
        out["ratios"] = [t.as_dict() for t in ratios]
    if scalars:
        out["scalars"] = [t.as_dict() for t in scalars]
    return out


# ---------------------------------------------------------------- 解析上下文


def _int_token(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return int(text)
    return None


def _level_sort_key(raw: Any) -> Tuple[int, Any]:
    level = _int_token(raw)
    return (0, level) if level is not None else (1, str(raw))


def _wiki_source_url(pageid: int, revid: Optional[int]) -> str:
    if revid is not None:
        return f"{WIKI_BASE_URL}?oldid={revid}"
    return f"{WIKI_BASE_URL}?curid={pageid}"


class _WikiCtx:
    """一次 xtlrwiki 解析的累积状态（事实序号、去重集合、note 记录）。"""

    def __init__(self, page: ParsedWikiPage) -> None:
        self.page = page
        self.fact_seq: Dict[Tuple[str, str], int] = {}
        self.used_ordinals: Dict[Tuple[str, str], Set[int]] = {}

    def note(self, code: str, path: str, detail: str) -> None:
        self.page.notes.append(Note(code, path, detail))

    def add_fact(
        self,
        field_key: str,
        value_text: str,
        path: str,
        *,
        qualifier: str = "",
        extra: Optional[Dict[str, Any]] = None,
        ordinal_override: Optional[int] = None,
    ) -> None:
        value_text = value_text.strip()
        if not value_text:
            return
        key = (field_key, qualifier)
        used = self.used_ordinals.setdefault(key, set())
        if ordinal_override is not None and ordinal_override > 0 and ordinal_override not in used:
            ordinal = ordinal_override
            self.fact_seq[key] = max(self.fact_seq.get(key, 0), ordinal)
        else:
            seq = self.fact_seq.get(key, 0) + 1
            while seq in used:
                seq += 1
            self.fact_seq[key] = seq
            ordinal = seq
        used.add(ordinal)
        self.page.facts.append(
            Fact(
                field_key=field_key,
                qualifier=qualifier,
                ordinal=ordinal,
                source_path=path,
                value_text=value_text,
                extra=extra or {},
            )
        )

    def add_chunk(self, path: str, heading: str, body: str, block_kind: str) -> None:
        body = body.strip()
        if not body:
            return
        self.page.chunks.append(Chunk(path, heading, body, block_kind))

    def add_term(self, path: str, term: str, meaning: str, *, lang: str = "zh") -> None:
        term = term.strip()
        meaning = meaning.strip()
        if not term or not meaning:
            return
        self.page.terms.append(
            Term(
                lookup_text=term,
                lang=lang,
                display_term=term,
                meaning_text=meaning,
                translation_text=None,
                source_path=path,
            )
        )

    def add_media(
        self,
        url: str,
        path: str,
        ordinal: int,
        *,
        kind: str,
        role: str,
        evidence: str,
        status: str,
        label: Optional[str] = None,
        equivalent_text: Optional[str] = None,
    ) -> None:
        url = (url or "").strip()
        if not url:
            return
        self.page.media.append(
            MediaRef(
                source_path=path,
                ordinal=ordinal,
                kind=kind,
                url=url,
                role=role,
                role_evidence=evidence,
                role_status=status,
                label=label,
                node_path=path.rsplit("/", 1)[0] if "/" in path else path,
                equivalent_text=equivalent_text,
            )
        )


def _require_keys(doc: Dict[str, Any], kind: str, ctx: _WikiCtx) -> None:
    missing = [key for key in _WIKI_REQUIRED_KEYS[kind] if key not in doc]
    if missing:
        ctx.note("missing_key", "", f"该类页面缺字段 {missing}")


def _panel_level(
    ctx: _WikiCtx, raw_level: Any, path: str
) -> Optional[int]:
    """面板等级键 → 可入库等级；0 与超过 90 的键都不生成事实，各自记 note。"""
    level = _int_token(raw_level)
    if level is None:
        ctx.note("bad_level_value", path, f"等级键不可解析 {raw_level!r}")
        return None
    if level < 1:
        ctx.note("bad_level_value", path, f"面板等级从 1 起，{raw_level!r} 不是有效等级")
        return None
    if level > PANEL_MAX_LEVEL:
        ctx.note(
            "panel_level_above_90",
            path,
            f"原始面板含 {level} 键；页面滑条止于 90，不生成面板事实，仅随原文留档",
        )
        return None
    return level


def _check_contiguous(
    ctx: _WikiCtx, levels: Sequence[int], path: str, label: str
) -> None:
    """档位必须从 1 连续到最高档；断档是结构异常，不能静默通过。"""
    if not levels:
        return
    expect = list(range(1, len(levels) + 1))
    if list(levels) != expect:
        ctx.note("levels_not_contiguous", path, f"{label} 档位不连续：{levels}")


# ---------------------------------------------------------------- 三族入口


def parse_wiki_page(
    doc: Any,
    *,
    namespace: int,
    pageid: int,
    title: str = "",
    revid: Optional[int] = None,
    rev_timestamp: Optional[str] = None,
    raw_json: Optional[str] = None,
) -> ParsedWikiPage:
    """解析一篇 xtlrwiki 详情修订正文（已 `json.loads` 的对象）。

    分派只按命名空间，再由该族必见字段做形态校验：三族形状不通用，按内容猜会串页。
    """
    raw = raw_json if isinstance(raw_json, str) else json.dumps(doc, ensure_ascii=False)
    kind = _WIKI_KIND_BY_NS.get(namespace, "")
    page = ParsedWikiPage(
        namespace=namespace,
        pageid=pageid,
        title=title,
        game_id="",
        name="",
        kind=kind,
        schema=_SCHEMA_BY_KIND.get(kind, ""),
        status=STATUS_OK,
        source_url=_wiki_source_url(pageid, revid),
        raw_sha256=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        raw_json=raw,
        revid=revid,
        rev_timestamp=rev_timestamp,
    )
    ctx = _WikiCtx(page)
    if not kind:
        page.status = STATUS_UNKNOWN_NAMESPACE
        ctx.note("unknown_namespace", "", f"命名空间 {namespace} 不在三族范围内")
        return page
    if not isinstance(doc, dict):
        page.status = STATUS_UNKNOWN_SCHEMA
        ctx.note("unknown_schema", "", f"顶层类型 {type(doc).__name__}")
        return page

    present = [key for key in _WIKI_REQUIRED_KEYS[kind] if key in doc]
    if not present:
        page.status = STATUS_UNKNOWN_SCHEMA
        ctx.note(
            "unknown_schema",
            "",
            f"ns{namespace} 正文没有该族字段，实见键 {sorted(doc)[:8]}",
        )
        return page

    page.game_id = str(doc.get("id") or "").strip()
    page.name = str(doc.get("name") or "").strip()
    if not page.game_id:
        ctx.note("missing_key", "/id", "缺游戏 ID")
    if not page.name:
        ctx.note("missing_key", "/name", "缺正式名称")

    if kind == WIKI_KIND_TRAVELER:
        _wiki_parse_traveler(doc, ctx)
    elif kind == WIKI_KIND_SIGIL:
        _wiki_parse_sigil(doc, ctx)
    else:
        _wiki_parse_item(doc, ctx)

    page.levels.sort()
    _finalize_wiki(page)
    return page


def parse_wiki_api_response(payload: Any) -> List[ParsedWikiPage]:
    """`action=query&prop=revisions&rvslots=main&formatversion=2` 返回体 → 三族页面。

    撤页、无修订、坏 JSON 各自独立状态：它们都不是「成功解析的详情」，调用方据
    `status` 决定重扫或停止，不能把空壳当已收录。
    """
    if not isinstance(payload, dict):
        raise ValueError("wiki API 返回体不是对象")
    query = payload.get("query")
    if not isinstance(query, dict):
        raise ValueError("wiki API 返回体缺 query 段")
    out: List[ParsedWikiPage] = []
    for raw_page in query.get("pages") or []:
        if not isinstance(raw_page, dict):
            continue
        namespace = int(raw_page.get("ns") or 0)
        pageid = int(raw_page.get("pageid") or 0)
        title = str(raw_page.get("title") or "")
        revisions = raw_page.get("revisions") or []
        if not revisions or not isinstance(revisions[0], dict):
            reason = "撤页/缺页" if raw_page.get("missing") else "无修订"
            kind = _WIKI_KIND_BY_NS.get(namespace, "")
            page = ParsedWikiPage(
                namespace=namespace,
                pageid=pageid,
                title=title,
                game_id="",
                name="",
                kind=kind,
                schema=_SCHEMA_BY_KIND.get(kind, ""),
                status=STATUS_MISSING_REVISION,
                source_url=_wiki_source_url(pageid, None),
                raw_sha256=hashlib.sha256(b"").hexdigest(),
                raw_json="",
            )
            page.notes.append(Note("missing_revision", "", reason))
            out.append(page)
            continue
        revision = revisions[0]
        revid = _int_token(revision.get("revid"))
        rev_timestamp = revision.get("timestamp")
        slots = revision.get("slots") or {}
        main_slot = slots.get("main") if isinstance(slots, dict) else None
        content = main_slot.get("content") if isinstance(main_slot, dict) else None
        if not isinstance(content, str) or not content.strip():
            kind = _WIKI_KIND_BY_NS.get(namespace, "")
            page = ParsedWikiPage(
                namespace=namespace,
                pageid=pageid,
                title=title,
                game_id="",
                name="",
                kind=kind,
                schema=_SCHEMA_BY_KIND.get(kind, ""),
                status=STATUS_EMPTY,
                source_url=_wiki_source_url(pageid, revid),
                raw_sha256=hashlib.sha256(b"").hexdigest(),
                raw_json="",
                revid=revid,
                rev_timestamp=rev_timestamp if isinstance(rev_timestamp, str) else None,
            )
            page.notes.append(Note("empty_content", "", "revisions[0].slots.main.content 为空"))
            out.append(page)
            continue
        try:
            doc = json.loads(content)
        except Exception as exc:
            kind = _WIKI_KIND_BY_NS.get(namespace, "")
            page = ParsedWikiPage(
                namespace=namespace,
                pageid=pageid,
                title=title,
                game_id="",
                name="",
                kind=kind,
                schema=_SCHEMA_BY_KIND.get(kind, ""),
                status=STATUS_BAD_JSON,
                source_url=_wiki_source_url(pageid, revid),
                raw_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
                raw_json=content,
                revid=revid,
                rev_timestamp=rev_timestamp if isinstance(rev_timestamp, str) else None,
            )
            page.notes.append(Note("bad_json", "", f"{type(exc).__name__}: {exc}"))
            out.append(page)
            continue
        out.append(
            parse_wiki_page(
                doc,
                namespace=namespace,
                pageid=pageid,
                title=title,
                revid=revid,
                rev_timestamp=rev_timestamp if isinstance(rev_timestamp, str) else None,
                raw_json=content,
            )
        )
    return out


def _finalize_wiki(page: ParsedWikiPage) -> None:
    if page.status != STATUS_OK:
        return
    if any(note.code in _WIKI_HARD_NOTES for note in page.notes):
        page.status = STATUS_PARTIAL
        return
    if page.facts or page.chunks or page.terms:
        page.status = STATUS_OK
        return
    page.status = STATUS_NO_TEXT
    page.notes.append(Note("no_text_no_media", "", "结构可枚举但既无事实也无文本"))


# ---------------------------------------------------------------- 旅人


def _wiki_parse_traveler(doc: Dict[str, Any], ctx: _WikiCtx) -> None:
    page = ctx.page
    page.schema = SCHEMA_WIKI_TRAVELER
    _require_keys(doc, WIKI_KIND_TRAVELER, ctx)

    _identity_facts(doc, ctx, prefix="traveler")
    _archive_facts(doc, ctx)
    _traveler_panel(doc, ctx)
    _traveler_abilities(doc, ctx)
    _traveler_potentials(doc, ctx)
    _traveler_talents(doc, ctx)
    _traveler_gifts(doc, ctx)

    # 过期邀约：按计划不入库，也不随附原始正文；留一条观察证明是「主动排除」
    dating = doc.get("dating")
    if dating is not None:
        count = len(dating) if isinstance(dating, list) else 0
        ctx.note(
            "dating_skipped",
            "/dating",
            f"过期邀约 {count} 条：不产出事实/文本块/词条（计划 §1、§6）",
        )
    if doc.get("customAttrs"):
        ctx.note("custom_attrs_archived", "/customAttrs", "customAttrs 只随原文留档，不生成用户可见字段")


def _identity_facts(doc: Dict[str, Any], ctx: _WikiCtx, *, prefix: str) -> None:
    """星级/元素/势力/定位/距离：分类信息各自一条，列表项按原顺序保留。"""
    star = doc.get("star")
    if star not in (None, ""):
        ctx.add_fact(f"{prefix}.star", str(star), "/star", extra={"star": str(star)})
    element = doc.get("element")
    if element not in (None, ""):
        extra: Dict[str, Any] = {"element": str(element)}
        if doc.get("elementId") is not None:
            extra["element_id"] = str(doc.get("elementId"))
        ctx.add_fact(f"{prefix}.element", str(element), "/element", extra=extra)
    for field, path in (("faction", "/faction"), ("position", "/position")):
        values = doc.get(field)
        if values is None:
            continue
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list):
            ctx.note("missing_key", path, f"{field} 不是数组")
            continue
        for i, value in enumerate(values):
            text = str(value).strip()
            if text:
                ctx.add_fact(
                    f"{prefix}.{field}",
                    text,
                    _ptr(path, i),
                    extra={"index": i},
                    ordinal_override=i + 1,
                )
    distance = doc.get("distance")
    if distance not in (None, ""):
        ctx.add_fact(f"{prefix}.distance", str(distance), "/distance")


def _archive_facts(doc: Dict[str, Any], ctx: _WikiCtx) -> None:
    """档案子项：所属（势力）与基本信息的势力列表分开存，不合成一个字段。"""
    archive = doc.get("archive")
    if not isinstance(archive, dict):
        ctx.note("missing_key", "/archive", "archive 不是对象")
        return
    for key, field_key in _ARCHIVE_FIELDS.items():
        value = archive.get(key)
        if value in (None, ""):
            continue
        ctx.add_fact(field_key, str(value), _ptr("/archive", key), extra={"label": key})
    for key in archive:
        if key not in _ARCHIVE_FIELDS:
            ctx.note("custom_attrs_archived", _ptr("/archive", key), f"未映射的档案字段 {key!r} 只留档")


def _traveler_panel(doc: Dict[str, Any], ctx: _WikiCtx) -> None:
    level_map = doc.get("levelMap")
    if not isinstance(level_map, dict):
        ctx.note("missing_key", "/levelMap", "levelMap 不是对象")
        return
    for raw_level in sorted(level_map, key=_level_sort_key):
        path = _ptr("/levelMap", raw_level)
        level = _panel_level(ctx, raw_level, path)
        if level is None:
            continue
        entry = level_map[raw_level]
        if not isinstance(entry, dict):
            ctx.note("bad_level_value", path, "面板项不是对象")
            continue
        if level not in ctx.page.levels:
            ctx.page.levels.append(level)
        for raw_key in _TRAVELER_PANEL_ORDER:
            if raw_key not in entry:
                continue
            field_key, label = _TRAVELER_PANEL_STAT[raw_key]
            value = entry.get(raw_key)
            if value in (None, ""):
                continue
            ctx.add_fact(
                field_key,
                str(value),
                _ptr(path, raw_key),
                qualifier=f"level:{level}",
                extra={"label": label, "level": level, "axis": "panel", "raw_key": raw_key},
            )
        for raw_key in entry:
            if raw_key not in _TRAVELER_PANEL_STAT:
                ctx.note("unknown_panel_key", _ptr(path, raw_key), f"未映射的面板键 {raw_key!r}")


def _traveler_abilities(doc: Dict[str, Any], ctx: _WikiCtx) -> None:
    abilities = doc.get("abilities")
    if not isinstance(abilities, list):
        ctx.note("missing_key", "/abilities", "abilities 不是数组")
        return
    for i, ability in enumerate(abilities):
        apath = _ptr("/abilities", i)
        if not isinstance(ability, dict):
            ctx.note("bad_effect_shape", apath, "能力项不是对象")
            continue
        effect = str(ability.get("effect") or "").strip()
        slot = _ABILITY_SLOTS.get(effect)
        if slot is None:
            ctx.note("unknown_ability_slot", apath, f"未知能力槽 {effect!r}")
            slot_id, slot_label = f"unknown{i + 1}", effect
        else:
            slot_id, slot_label = slot
        name = str(ability.get("name") or "").strip()
        field_key = f"traveler.ability.{slot_id}"
        levels = ability.get("levels")
        level_values: List[int] = []
        lines: List[str] = []
        if not isinstance(levels, list):
            ctx.note("bad_effect_shape", _ptr(apath, "levels"), "levels 不是数组")
            continue
        for j, entry in enumerate(levels):
            lpath = _ptr(_ptr(apath, "levels"), j)
            if not isinstance(entry, dict):
                ctx.note("bad_effect_shape", lpath, "档位项不是对象")
                continue
            level = _int_token(entry.get("level"))
            raw_desc = str(entry.get("description") or "")
            if level is None:
                ctx.note("bad_level_value", lpath, f"等级不可解析 {entry.get('level')!r}")
                continue
            level_values.append(level)
            text = _clean_color(raw_desc).strip()
            if not text:
                ctx.note("field_absent", _ptr(lpath, "description"), "该档没有描述")
                continue
            extra: Dict[str, Any] = {
                "axis": "ability",
                "slot": slot_id,
                "slot_label": slot_label,
                "ability_name": name,
                "level": level,
            }
            extra.update(numeric_profile(raw_desc))
            ctx.add_fact(
                field_key,
                text,
                _ptr(lpath, "description"),
                qualifier=f"ability:{slot_id};level:{level}",
                extra=extra,
            )
            lines.append(f"Lv.{level}：{text}")
        level_values.sort()
        _check_contiguous(ctx, level_values, _ptr(apath, "levels"), f"能力「{name}」")
        heading = f"能力·{slot_label}·{name}" if name else f"能力·{slot_label}"
        ctx.add_chunk(apath, heading, "\n".join([name, *lines]) if name else "\n".join(lines), "traveler-ability")


def _traveler_potentials(doc: Dict[str, Any], ctx: _WikiCtx) -> None:
    potentials = doc.get("potentials")
    if not isinstance(potentials, list):
        ctx.note("missing_key", "/potentials", "potentials 不是数组")
        return
    for i, potential in enumerate(potentials):
        ppath = _ptr("/potentials", i)
        if not isinstance(potential, dict):
            ctx.note("bad_effect_shape", ppath, "潜能项不是对象")
            continue
        tag = str(potential.get("tag") or "").strip()
        build = str(potential.get("Build") or "").strip()
        effect = str(potential.get("effect") or "").strip()
        name = str(potential.get("name") or "").strip()
        slug = "/".join(part for part in (effect or "未知位", build or "未分流派", name or f"第{i + 1}条") if part)
        levels = potential.get("levels")
        if not isinstance(levels, list):
            ctx.note("bad_effect_shape", _ptr(ppath, "levels"), "levels 不是数组")
            continue
        level_values: List[int] = []
        lines: List[str] = []
        for j, entry in enumerate(levels):
            lpath = _ptr(_ptr(ppath, "levels"), j)
            if not isinstance(entry, dict):
                ctx.note("bad_effect_shape", lpath, "档位项不是对象")
                continue
            level = _int_token(entry.get("level"))
            raw_desc = str(entry.get("description") or "")
            if level is None:
                ctx.note("bad_level_value", lpath, f"等级不可解析 {entry.get('level')!r}")
                continue
            level_values.append(level)
            text = _clean_color(raw_desc).strip()
            if not text:
                ctx.note("field_absent", _ptr(lpath, "description"), "该档没有描述")
                continue
            extra: Dict[str, Any] = {
                "axis": "potential",
                "tag": tag,
                "tag_kind": _POTENTIAL_TAG_KIND.get(tag, "unknown"),
                "build": build,
                "effect": effect,
                "name": name,
                "level": level,
                "tier_count": len(levels),
            }
            extra.update(numeric_profile(raw_desc))
            ctx.add_fact(
                "traveler.potential",
                text,
                _ptr(lpath, "description"),
                qualifier=f"potential:{slug};level:{level}",
                extra=extra,
            )
            lines.append(f"Lv.{level}：{text}")
        level_values.sort()
        _check_contiguous(ctx, level_values, _ptr(ppath, "levels"), f"潜能「{name}」")
        heading = f"潜能·{tag}·{name}" if tag else f"潜能·{name}"
        if build:
            heading = f"{heading}·{build}"
        ctx.add_chunk(ppath, heading, "\n".join(lines), "traveler-potential")


def _traveler_talents(doc: Dict[str, Any], ctx: _WikiCtx) -> None:
    talents = doc.get("talents")
    if not isinstance(talents, list):
        ctx.note("missing_key", "/talents", "talents 不是数组")
        return
    for i, talent in enumerate(talents):
        tpath = _ptr("/talents", i)
        if not isinstance(talent, dict):
            ctx.note("bad_effect_shape", tpath, "天赋项不是对象")
            continue
        name = str(talent.get("name") or "").strip()
        raw_desc = str(talent.get("description") or "")
        text = _clean_color(raw_desc).strip()
        extra: Dict[str, Any] = {
            "axis": "talent",
            "name": name,
            "order": i + 1,
            "background": str(talent.get("background") or ""),
        }
        extra.update(numeric_profile(raw_desc))
        # 天赋是固定事实：无等级轴，ordinal 只表示原文顺序
        ctx.add_fact(
            "skill.talent",
            text or name,
            _ptr(tpath, "description") if text else _ptr(tpath, "name"),
            extra=extra,
            ordinal_override=i + 1,
        )
        heading = f"天赋·{name}" if name else f"天赋·第{i + 1}条"
        ctx.add_chunk(tpath, heading, text or name, "traveler-talent")


def _traveler_gifts(doc: Dict[str, Any], ctx: _WikiCtx) -> None:
    """礼物只登记待关联数据：`name` 是类别，`id` 才是道具 ID。"""
    gifts = doc.get("gifts")
    if not isinstance(gifts, dict):
        ctx.note("missing_key", "/gifts", "gifts 不是对象")
        return
    for polarity in ("prefer", "hate"):
        entries = gifts.get(polarity)
        if entries is None:
            continue
        if not isinstance(entries, list):
            ctx.note("bad_effect_shape", _ptr("/gifts", polarity), f"gifts.{polarity} 不是数组")
            continue
        for i, gift in enumerate(entries):
            gpath = _ptr(_ptr("/gifts", polarity), i)
            if not isinstance(gift, dict):
                ctx.note("bad_effect_shape", gpath, "礼物项不是对象")
                continue
            item_id = str(gift.get("id") or "").strip()
            if not item_id:
                ctx.note("missing_key", gpath, "礼物项缺道具 ID")
                continue
            ctx.page.gifts.append(
                GiftRelation(
                    traveler_id=ctx.page.game_id,
                    item_id=item_id,
                    polarity=polarity,
                    category_name=str(gift.get("name") or "").strip(),
                    source_path=gpath,
                    rarity=_int_token(gift.get("rarity")),
                    icon=str(gift.get("icon") or "").strip() or None,
                )
            )
    for polarity in gifts:
        if polarity not in ("prefer", "hate"):
            ctx.note("custom_attrs_archived", _ptr("/gifts", polarity), f"未知礼物维度 {polarity!r} 只留档")


# ---------------------------------------------------------------- 秘纹


def _wiki_parse_sigil(doc: Dict[str, Any], ctx: _WikiCtx) -> None:
    page = ctx.page
    page.schema = SCHEMA_WIKI_SIGIL
    _require_keys(doc, WIKI_KIND_SIGIL, ctx)

    _identity_facts(doc, ctx, prefix="sigil")
    _sigil_notes(doc, ctx)
    _sigil_panel(doc, ctx)
    _sigil_main_effects(doc, ctx)
    _sigil_secondary_effects(doc, ctx)
    _sigil_sub_effects(doc, ctx)

    if doc.get("customAttrs"):
        ctx.note("custom_attrs_archived", "/customAttrs", "customAttrs 只随原文留档，不生成用户可见字段")


def _sigil_notes(doc: Dict[str, Any], ctx: _WikiCtx) -> None:
    notes = doc.get("note")
    note_ids = doc.get("noteId")
    if not isinstance(notes, list):
        return
    if not isinstance(note_ids, list) or len(note_ids) != len(notes):
        ctx.note("bad_effect_shape", "/note", "note 与 noteId 不成对")
        note_ids = []
    for i, note_name in enumerate(notes):
        text = str(note_name).strip()
        if not text:
            continue
        note_id = str(note_ids[i]) if note_ids else ""
        extra = {"note_id": note_id} if note_id else {}
        ctx.add_fact(
            "sigil.note",
            text,
            _ptr("/note", i),
            qualifier=f"note:{note_id}" if note_id else "",
            extra=extra,
            ordinal_override=i + 1,
        )


def _sigil_panel(doc: Dict[str, Any], ctx: _WikiCtx) -> None:
    """秘纹面板：主/副属性由当档的名称和值决定，不写死主属性必为攻击。"""
    level_map = doc.get("levelMap")
    if not isinstance(level_map, dict):
        ctx.note("missing_key", "/levelMap", "levelMap 不是对象")
        return
    for raw_level in sorted(level_map, key=_level_sort_key):
        path = _ptr("/levelMap", raw_level)
        level = _panel_level(ctx, raw_level, path)
        if level is None:
            continue
        entry = level_map[raw_level]
        if not isinstance(entry, dict):
            ctx.note("bad_level_value", path, "面板项不是对象")
            continue
        if level not in ctx.page.levels:
            ctx.page.levels.append(level)
        for role, name_key, value_key in (
            ("main", "main_attname", "main_attvalue"),
            ("sub", "sub_attname", "sub_attvalue"),
        ):
            if role == "sub" and (name_key not in entry or value_key not in entry):
                missing_key = name_key if name_key not in entry else value_key
                ctx.note("missing_key", _ptr(path, missing_key), f"面板缺 sub 键 {missing_key}")
                continue
            label = str(entry.get(name_key) or "").strip()
            value = entry.get(value_key)
            if role == "main":
                if not label or value in (None, ""):
                    ctx.note("missing_key", _ptr(path, name_key if not label else value_key), "面板缺 main 属性名或值")
                    continue
            else:
                if not label and value not in (None, ""):
                    ctx.note("missing_key", _ptr(path, name_key), "面板 sub 有值但缺属性名")
                    continue
                if value in (None, ""):
                    # 上游偶发填了属性名占位但未填副属性数值（如《浮光掠影》全等级 sub_attvalue=""），
                    # 记为非硬错误 field_absent 并跳过写入，不阻断整批合库
                    ctx.note(
                        "field_absent",
                        _ptr(path, value_key),
                        f"面板未填 sub {'属性值' if label else '属性名与值'}",
                    )
                    continue
            ctx.add_fact(
                stat_field_key(label),
                str(value),
                _ptr(path, value_key),
                qualifier=f"level:{level}",
                extra={"label": label, "level": level, "axis": "panel", "role": role},
                ordinal_override=1 if role == "main" else 2,
            )
        for raw_key in entry:
            if raw_key not in ("main_attname", "main_attvalue", "sub_attname", "sub_attvalue"):
                ctx.note("unknown_panel_key", _ptr(path, raw_key), f"未映射的面板键 {raw_key!r}")


def _sigil_main_effects(doc: Dict[str, Any], ctx: _WikiCtx) -> None:
    effects = doc.get("mainEffects")
    if not isinstance(effects, list):
        ctx.note("missing_key", "/mainEffects", "mainEffects 不是数组")
        return
    for i, effect in enumerate(effects):
        epath = _ptr("/mainEffects", i)
        if not isinstance(effect, dict):
            ctx.note("bad_effect_shape", epath, "主位效果不是对象")
            continue
        name = str(effect.get("name") or "").strip()
        slug = name or f"第{i + 1}条"
        levels = effect.get("levels")
        if not isinstance(levels, list):
            ctx.note("bad_effect_shape", _ptr(epath, "levels"), "levels 不是数组")
            continue
        level_values: List[int] = []
        lines: List[str] = []
        for j, entry in enumerate(levels):
            lpath = _ptr(_ptr(epath, "levels"), j)
            if not isinstance(entry, dict):
                ctx.note("bad_effect_shape", lpath, "档位项不是对象")
                continue
            level = _int_token(entry.get("level"))
            raw_desc = str(entry.get("description") or "")
            if level is None:
                ctx.note("bad_level_value", lpath, f"等级不可解析 {entry.get('level')!r}")
                continue
            level_values.append(level)
            text = _clean_color(raw_desc).strip()
            if not text:
                ctx.note("field_absent", _ptr(lpath, "description"), "该档没有描述")
                continue
            extra: Dict[str, Any] = {"axis": "main_effect", "effect_name": name, "level": level}
            extra.update(numeric_profile(raw_desc))
            ctx.add_fact(
                "sigil.main_effect",
                text,
                _ptr(lpath, "description"),
                qualifier=f"main_effect:{slug};level:{level}",
                extra=extra,
            )
            lines.append(f"Lv.{level}：{text}")
        level_values.sort()
        _check_contiguous(ctx, level_values, _ptr(epath, "levels"), f"主位效果「{name}」")
        ctx.add_chunk(epath, f"秘纹主位·{name}" if name else "秘纹主位", "\n".join(lines), "sigil-main-effect")


def _sigil_secondary_effects(doc: Dict[str, Any], ctx: _WikiCtx) -> None:
    """协奏：每档带自己的音符门槛，门槛的音符 ID、名称、阈值都要留。"""
    effects = doc.get("secondaryEffects")
    if not isinstance(effects, list):
        ctx.note("missing_key", "/secondaryEffects", "secondaryEffects 不是数组")
        return
    for i, effect in enumerate(effects):
        epath = _ptr("/secondaryEffects", i)
        if not isinstance(effect, dict):
            ctx.note("bad_effect_shape", epath, "协奏效果不是对象")
            continue
        effect_id = str(effect.get("id") or "").strip()
        name = str(effect.get("name") or "").strip()
        key_id = effect_id or f"index{i}"
        levels = effect.get("levels")
        if not isinstance(levels, list):
            ctx.note("bad_effect_shape", _ptr(epath, "levels"), "levels 不是数组")
            continue
        level_values: List[int] = []
        lines: List[str] = []
        for j, entry in enumerate(levels):
            lpath = _ptr(_ptr(epath, "levels"), j)
            if not isinstance(entry, dict):
                ctx.note("bad_effect_shape", lpath, "档位项不是对象")
                continue
            level = _int_token(entry.get("level"))
            raw_desc = str(entry.get("description") or "")
            if level is None:
                ctx.note("bad_level_value", lpath, f"等级不可解析 {entry.get('level')!r}")
                continue
            level_values.append(level)
            text = _clean_color(raw_desc).strip()
            conditions: List[Dict[str, Any]] = []
            for k, condition in enumerate(entry.get("conditions") or []):
                cpath = _ptr(_ptr(lpath, "conditions"), k)
                if not isinstance(condition, dict):
                    ctx.note("bad_effect_shape", cpath, "音符条件不是对象")
                    continue
                cond_id = str(condition.get("id") or "").strip()
                cond_name = str(condition.get("name") or "").strip()
                limit = str(condition.get("limit") or "").strip()
                if not cond_name and not limit:
                    ctx.note("missing_key", cpath, "音符条件既无名称也无阈值")
                    continue
                conditions.append(
                    {
                        "note_id": cond_id,
                        "name": cond_name,
                        "limit": limit,
                        "icon": condition.get("icon"),
                        "source_path": cpath,
                    }
                )
                ctx.add_fact(
                    "sigil.secondary_condition",
                    f"{cond_name}{limit}",
                    cpath,
                    qualifier=f"secondary_effect:{key_id};level:{level};note:{cond_id}",
                    extra={
                        "axis": "secondary_effect",
                        "effect_id": effect_id,
                        "effect_name": name,
                        "level": level,
                        "note_id": cond_id,
                        "note_name": cond_name,
                        "limit": limit,
                    },
                )
            if not text:
                ctx.note("field_absent", _ptr(lpath, "description"), "该档没有描述")
                continue
            extra: Dict[str, Any] = {
                "axis": "secondary_effect",
                "effect_id": effect_id,
                "effect_name": name,
                "level": level,
                "conditions": conditions,
            }
            extra.update(numeric_profile(raw_desc))
            ctx.add_fact(
                "sigil.secondary_effect",
                text,
                _ptr(lpath, "description"),
                qualifier=f"secondary_effect:{key_id};level:{level}",
                extra=extra,
            )
            gate = "；".join(f"{c['name']}{c['limit']}" for c in conditions)
            lines.append(f"Lv.{level}：{text}" + (f"（音符门槛：{gate}）" if gate else ""))
        level_values.sort()
        _check_contiguous(ctx, level_values, _ptr(epath, "levels"), f"协奏「{name}」")
        heading = f"协奏·{name}" if name else f"协奏·{key_id}"
        ctx.add_chunk(epath, heading, "\n".join(lines), "sigil-secondary-effect")


def _sigil_sub_effects(doc: Dict[str, Any], ctx: _WikiCtx) -> None:
    """辅位音符：来源只给初始音符和每个音符的说明，**没有技能档位轴**。"""
    effects = doc.get("subEffects")
    if not isinstance(effects, list):
        ctx.note("missing_key", "/subEffects", "subEffects 不是数组")
        return
    for i, effect in enumerate(effects):
        epath = _ptr("/subEffects", i)
        if not isinstance(effect, dict):
            ctx.note("bad_effect_shape", epath, "辅位音符不是对象")
            continue
        note_id = str(effect.get("id") or "").strip()
        name = str(effect.get("name") or "").strip()
        initial_level = _int_token(effect.get("level"))
        raw_desc = str(effect.get("description") or "")
        text = _clean_color(raw_desc).strip()
        if initial_level is None:
            ctx.note("bad_level_value", _ptr(epath, "level"), f"初始音符等级不可解析 {effect.get('level')!r}")
        if not text:
            ctx.note("missing_key", _ptr(epath, "description"), "辅位音符缺说明")
            continue
        extra: Dict[str, Any] = {
            "axis": "sub_effect",
            "note_id": note_id,
            "note_name": name,
            "initial_level": initial_level,
            "icon": effect.get("icon"),
        }
        extra.update(numeric_profile(raw_desc))
        ctx.add_fact(
            "sigil.sub_effect",
            text,
            _ptr(epath, "description"),
            qualifier=f"note:{note_id}" if note_id else "",
            extra=extra,
        )
        # 音符本身在这里有名称 + 定义，够格做词条；协奏里只被引用、本页无定义的音符不做
        ctx.add_term(_ptr(epath, "description"), name, text)
        heading = f"辅位音符·{name}" if name else f"辅位音符·{note_id}"
        level_line = f"初始 Lv.{initial_level}" if initial_level is not None else ""
        ctx.add_chunk(
            epath,
            heading,
            "\n".join(part for part in (level_line, text) if part),
            "sigil-sub-effect",
        )


# ---------------------------------------------------------------- 道具


def _wiki_parse_item(doc: Dict[str, Any], ctx: _WikiCtx) -> None:
    page = ctx.page
    page.schema = SCHEMA_WIKI_ITEM
    _require_keys(doc, WIKI_KIND_ITEM, ctx)

    name = page.name
    desc = str(doc.get("desc") or "").strip()
    literary = str(doc.get("literary") or "").strip()
    rarity = _int_token(doc.get("rarity"))
    icon = str(doc.get("icon") or "").strip()

    if desc:
        extra: Dict[str, Any] = {"axis": "item", "field": "desc"}
        # 说明里写明的赠礼点数直接是个数，不另算偏好系数
        bond = re.search(r"提升旅人\s*(\d+)\s*点默契", desc)
        if bond:
            extra["bond_points"] = int(bond.group(1))
        ctx.add_fact("item.desc", desc, "/desc", extra=extra)
    else:
        ctx.note("field_absent", "/desc", "该页没有用途说明")

    if rarity is None:
        ctx.note("bad_level_value", "/rarity", f"稀有度不可解析 {doc.get('rarity')!r}")
    else:
        label = _ITEM_RARITY_LABEL.get(rarity)
        if label is None:
            ctx.note("unknown_panel_key", "/rarity", f"稀有度 {rarity} 不在本批映射 1–5 内")
        else:
            ctx.add_fact(
                "item.rarity",
                label,
                "/rarity",
                extra={
                    "axis": "item",
                    "rarity_raw": rarity,
                    "mapping": "1 彩 / 2 金 / 3 蓝 / 4 绿 / 5 灰",
                },
            )

    if literary:
        ctx.add_fact("item.literary", literary, "/literary", extra={"axis": "item"})
    else:
        # 风味文本缺失是「该页没有这项」，不是结构损坏：不把整页降级成 partial
        ctx.note("field_absent", "/literary", "该页没有风味文本")

    if icon:
        ctx.add_media(
            icon,
            "/icon",
            0,
            kind=KIND_IMAGE,
            role=ROLE_ICON,
            evidence="道具详情 icon 字段（道具图标引用）",
            status=JUDGED,
            label=name or None,
            equivalent_text=name or None,
        )
    else:
        ctx.note("field_absent", "/icon", "该页没有图标引用")

    body = [part for part in (desc, literary) if part]
    heading = f"道具·{name}" if name else "道具"
    ctx.add_chunk("", heading, "\n".join(body), "item-entry")
