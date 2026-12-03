# -*- coding: utf-8 -*-
"""stellasora_what 离线资料库：SQLite v3 + FTS5 + 知识卡片投影与隔离 jieba 索引。

约束：
1. **双写检索保持对称**：`chunk_fts` 仍使用 `seg()` 对称逐字索引（兼容既有结构检索与
   回读探针）；`rag_fts` 使用写入与查询共享同一 `jieba_vocab` 词典的隔离 `jieba.Tokenizer`。
2. **备库单写**：`PRAGMA journal_mode=DELETE`，避开 SQLite 3.50.4 的 WAL-reset 缺陷；
   始终建在新 staging 文件，严禁就地 ALTER 已发布旧代。
3. **展示与复核从原文取**：`rag_chunk.body` / `chunk.body` 仅作原文展示，不从 `seg` 逆变换。
4. **三层分离**：查询数据（fact/chunk/media_ref）、来源证据（source_evidence）、内部诊断
   （source_conflict/internal_note/gift_relation）各自独立成表；诊断层不进 FTS、不进召回。
5. **两源同库**：GameKee 与 xtlrwiki 共用 `article`/`entity`/`fact`，靠
   `article(source, source_ns, source_key)` 区分稳定源身份；xtlrwiki 的内部文章 ID 取保留
   区间，绝不与 GameKee 整数 content_id 混用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
import hashlib
import json
import re
import sqlite3
import unicodedata

import what_cards
import what_source_policy

if TYPE_CHECKING:
    from what_parse import ParsedArticle, ParsedWikiPage
    import what_wiki_collect

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
SEP = "\u0001"


def seg(text: str) -> str:
    """写入与查询共用的逐字切分。CJK 逐字包夹 U+0001，非 CJK 原样保留。"""
    return "".join(f"{SEP}{ch}{SEP}" if CJK_RE.match(ch) else ch for ch in text)


def fts_query(text: str) -> str:
    """把用户短语转成 chunk_fts 短语查询串，保证与 `seg()` 对称。"""
    tokens = [t for t in re.split(r"\s+", text.strip()) if t]
    if not tokens:
        return ""
    parts = []
    for token in tokens:
        encoded = seg(token).replace('"', '""')
        parts.append(f'"{encoded}"')
    return " AND ".join(parts)


SCHEMA_VERSION = 3

# 两个来源的稳定身份。GameKee 内部文章 ID 就是它的整数 content_id；xtlrwiki 的 pageid
# 与它不是一个编号空间（实测 pageid 只有四位数），所以 wiki 页面拿保留区间的内部 ID，
# 绝不与 GameKee 的整数混用。
SOURCE_GAMEKEE = "gamekee"
SOURCE_XTLRWIKI = "xtlrwiki"
SOURCES = (SOURCE_GAMEKEE, SOURCE_XTLRWIKI)

# 内部文章 ID 分配：`9_<ns>*SPAN + pageid`，与 GameKee 现网 ID（六位整数）不可能撞号。
WIKI_CONTENT_ID_BASE = what_source_policy.WIKI_CONTENT_ID_BASE
WIKI_CONTENT_ID_NS_SPAN = what_source_policy.WIKI_CONTENT_ID_NS_SPAN

# 跨源同口径相悖时的唯一对外值来源（计划 §6）。数值越大优先级越高。
SOURCE_PRIORITY = {SOURCE_GAMEKEE: 1, SOURCE_XTLRWIKI: 2}

# wiki 页面地址（`source_url` 由页面修订号拼出来，不套 GameKee 模板）
WIKI_INDEX_URL = "https://www.xtlrwiki.cc/index.php"

SCHEMA_SQL = """
PRAGMA journal_mode = DELETE;
PRAGMA user_version = 3;

CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE article(
  content_id       INTEGER PRIMARY KEY,
  source           TEXT NOT NULL DEFAULT 'gamekee',
  source_ns        TEXT NOT NULL DEFAULT '',
  source_key       TEXT NOT NULL DEFAULT '',
  external_id      TEXT NOT NULL DEFAULT '',
  revid            INTEGER,
  rev_timestamp    TEXT,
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
  archive_sha256   TEXT NOT NULL DEFAULT '',
  raw_sha256       TEXT NOT NULL,
  raw_gzip         BLOB,
  doc_role         TEXT NOT NULL DEFAULT 'article',
  discovery_source TEXT NOT NULL DEFAULT 'manifest',
  last_checked_at  TEXT,
  server_id        TEXT
);
CREATE INDEX article_status ON article(availability);
CREATE INDEX article_category ON article(category);
CREATE INDEX article_doc_role ON article(doc_role);
CREATE INDEX article_source ON article(source, source_ns);
-- 只对声明了稳定源身份的行走唯一约束：旧式直接 INSERT（不带 source_key）不算身份，
-- 也不该因此撞号。写入路径一律填 source_key，所以发布库里的身份仍然唯一。
CREATE UNIQUE INDEX article_source_identity ON article(source, source_key)
  WHERE source_key != '';

CREATE TABLE entry(
  entry_id          INTEGER PRIMARY KEY,
  parent_id         INTEGER,
  title             TEXT NOT NULL,
  path              TEXT,
  content_id        INTEGER,
  entry_type        INTEGER,
  icon              TEXT,
  icon_small        TEXT,
  link_url          TEXT,
  sort_order        INTEGER NOT NULL DEFAULT 0,
  is_indexed_target INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX entry_article ON entry(content_id);
CREATE INDEX entry_path ON entry(path);

CREATE TABLE entity(
  entity_id      INTEGER PRIMARY KEY,
  source_key     TEXT NOT NULL UNIQUE,
  kind           TEXT NOT NULL,
  canonical_name TEXT NOT NULL,
  content_id     INTEGER REFERENCES article(content_id),
  entry_id       INTEGER,
  source_path    TEXT NOT NULL
);
CREATE INDEX entity_content ON entity(content_id);

CREATE TABLE alias(
  alias_norm TEXT NOT NULL,
  alias_raw  TEXT NOT NULL DEFAULT '',
  entity_id  INTEGER NOT NULL REFERENCES entity(entity_id),
  origin     TEXT NOT NULL,
  scope      TEXT NOT NULL DEFAULT 'global',
  PRIMARY KEY(alias_norm, entity_id, scope)
);
CREATE INDEX alias_lookup ON alias(alias_norm);

-- 身份歧义：同名不同实体（或同一实体被多来源指向不同主体）时登记，建库侧据 non-empty 拦发布。
CREATE TABLE identity_ambiguity(
  ambiguity_id  INTEGER PRIMARY KEY,
  kind          TEXT NOT NULL,
  alias_norm    TEXT NOT NULL,
  entity_ids    TEXT NOT NULL,
  detail        TEXT NOT NULL,
  blocking      INTEGER NOT NULL DEFAULT 1,
  created_at    TEXT
);
CREATE INDEX identity_ambiguity_alias ON identity_ambiguity(alias_norm);

CREATE TABLE fact(
  fact_id     INTEGER PRIMARY KEY,
  entity_id   INTEGER NOT NULL REFERENCES entity(entity_id),
  field_key   TEXT NOT NULL,
  qualifier   TEXT NOT NULL DEFAULT '',
  ordinal     INTEGER NOT NULL,
  content_id  INTEGER NOT NULL REFERENCES article(content_id),
  source      TEXT NOT NULL DEFAULT 'gamekee',
  source_path TEXT NOT NULL,
  value_text  TEXT NOT NULL,
  extra_json  TEXT
);
-- 事实去重键是「规范实体、字段、等级轴/档位、稳定子项」，ordinal 只作展示投影，
-- 因此同一条事实的多个出处落在同一行并由 source_evidence 记录。
CREATE INDEX fact_lookup ON fact(entity_id, field_key, qualifier);
CREATE UNIQUE INDEX fact_dedupe ON fact(entity_id, field_key, qualifier, ordinal);

-- 来源证据：一条事实可有多处出处（同值双出处），查询侧据 source 取实际 source_url。
CREATE TABLE source_evidence(
  evidence_id INTEGER PRIMARY KEY,
  fact_id     INTEGER NOT NULL REFERENCES fact(fact_id),
  source      TEXT NOT NULL,
  content_id  INTEGER NOT NULL REFERENCES article(content_id),
  source_path TEXT NOT NULL,
  ordinal     INTEGER NOT NULL DEFAULT 0,
  is_primary  INTEGER NOT NULL DEFAULT 0,
  revid       INTEGER,
  revoked     INTEGER NOT NULL DEFAULT 0,
  note        TEXT
);
CREATE INDEX source_evidence_fact ON source_evidence(fact_id, is_primary);
CREATE INDEX source_evidence_cid ON source_evidence(content_id);

-- 跨源冲突：xtlrwiki 覆盖 GameKee 时，GameKee 原文/出处/原因只留诊断，不进普通召回。
CREATE TABLE source_conflict(
  conflict_id       INTEGER PRIMARY KEY,
  fact_id           INTEGER REFERENCES fact(fact_id),
  entity_id         INTEGER REFERENCES entity(entity_id),
  field_key         TEXT NOT NULL,
  qualifier         TEXT NOT NULL DEFAULT '',
  winner_source     TEXT NOT NULL,
  winner_content_id INTEGER NOT NULL,
  loser_source      TEXT NOT NULL,
  loser_content_id  INTEGER,
  loser_source_path TEXT NOT NULL DEFAULT '',
  loser_value_text  TEXT NOT NULL,
  loser_extra_json  TEXT,
  reason            TEXT NOT NULL,
  created_at        TEXT
);
CREATE INDEX source_conflict_field ON source_conflict(entity_id, field_key, qualifier);

-- 内部诊断：礼物类别、稀有度、图标这类不进玩家可见结果的元数据都放这里。
CREATE TABLE internal_note(
  note_id    INTEGER PRIMARY KEY,
  subject    TEXT NOT NULL,
  code       TEXT NOT NULL,
  ref_source TEXT NOT NULL DEFAULT '',
  ref_key    TEXT NOT NULL DEFAULT '',
  detail_json TEXT NOT NULL,
  content_id INTEGER,
  source_path TEXT NOT NULL DEFAULT ''
);
CREATE INDEX internal_note_subject ON internal_note(subject, code);

-- 礼物：类别名不是道具名，按道具 ID 关联到正式名称后才产出 gift.prefer/gift.hate。
CREATE TABLE gift_relation(
  relation_id   INTEGER PRIMARY KEY,
  traveler_cid  INTEGER NOT NULL REFERENCES article(content_id),
  traveler_id   TEXT NOT NULL,
  item_id       TEXT NOT NULL,
  item_cid      INTEGER REFERENCES article(content_id),
  item_name     TEXT NOT NULL DEFAULT '',
  polarity      TEXT NOT NULL,
  category_name TEXT NOT NULL DEFAULT '',
  rarity        INTEGER,
  icon          TEXT,
  source_path   TEXT NOT NULL,
  status        TEXT NOT NULL,
  reject_reason TEXT
);
CREATE INDEX gift_relation_item ON gift_relation(item_id, polarity);
CREATE INDEX gift_relation_traveler ON gift_relation(traveler_cid, polarity);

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
CREATE INDEX media_ref_role ON media_ref(content_id, role_status);
CREATE INDEX media_ref_group ON media_ref(content_id, group_label);

CREATE TABLE term(
  lookup_norm   TEXT NOT NULL,
  lang          TEXT NOT NULL,
  display_term  TEXT NOT NULL,
  meaning_text  TEXT NOT NULL,
  translation_text TEXT,
  content_id    INTEGER NOT NULL REFERENCES article(content_id),
  source_path   TEXT NOT NULL,
  PRIMARY KEY(lookup_norm, lang, content_id, source_path)
);

CREATE TABLE chunk(
  chunk_id   INTEGER PRIMARY KEY,
  content_id INTEGER NOT NULL REFERENCES article(content_id),
  source     TEXT NOT NULL DEFAULT 'gamekee',
  source_path TEXT NOT NULL,
  scope      TEXT NOT NULL,
  heading    TEXT NOT NULL,
  block_kind TEXT NOT NULL,
  body       TEXT NOT NULL,
  seg        TEXT NOT NULL
);
CREATE INDEX chunk_scope ON chunk(scope, content_id);
CREATE INDEX chunk_source ON chunk(source, content_id);

CREATE VIRTUAL TABLE chunk_fts USING fts5(
  seg,
  content='chunk',
  content_rowid='chunk_id',
  tokenize='unicode61',
  detail=full
);

CREATE TRIGGER chunk_ai AFTER INSERT ON chunk BEGIN
  INSERT INTO chunk_fts(rowid, seg) VALUES (new.chunk_id, new.seg);
END;

CREATE TABLE link_ref(
  link_id         INTEGER PRIMARY KEY,
  content_id      INTEGER NOT NULL REFERENCES article(content_id),
  source_path     TEXT NOT NULL,
  link_kind       TEXT NOT NULL,
  anchor_text     TEXT NOT NULL,
  url             TEXT NOT NULL,
  raw_url         TEXT,
  target_cid      INTEGER,
  target_entry_id INTEGER,
  table_row       INTEGER,
  table_col       INTEGER,
  heading         TEXT
);
CREATE INDEX link_ref_cid ON link_ref(content_id, link_kind);

CREATE TABLE pool_pair(
  pair_id        INTEGER PRIMARY KEY,
  character_name TEXT NOT NULL,
  sigil_name     TEXT NOT NULL,
  raw_period     TEXT NOT NULL,
  start_date     TEXT,
  end_date       TEXT,
  is_rerun       INTEGER NOT NULL DEFAULT 0,
  source_cid     INTEGER NOT NULL,
  source_path    TEXT NOT NULL,
  section_label  TEXT,
  character_cid  INTEGER,
  sigil_cid      INTEGER
);
CREATE INDEX pool_pair_char ON pool_pair(character_name);
CREATE INDEX pool_pair_dates ON pool_pair(start_date, end_date);

CREATE TABLE cdk_entry(
  cdk_id        INTEGER PRIMARY KEY,
  server_id     TEXT NOT NULL,
  server_name   TEXT,
  code          TEXT NOT NULL,
  reward_text   TEXT NOT NULL,
  start_at      INTEGER,
  end_at        INTEGER,
  is_permanent  INTEGER NOT NULL DEFAULT 0,
  status_flag   INTEGER,
  last_verified TEXT,
  source_url    TEXT NOT NULL
);
CREATE INDEX cdk_server ON cdk_entry(server_id);

CREATE TABLE wiki_home_item(
  item_id     INTEGER PRIMARY KEY,
  module_id   INTEGER,
  module_type INTEGER,
  module_name TEXT NOT NULL,
  server_id   TEXT,
  title       TEXT,
  summary     TEXT,
  url         TEXT,
  icon_url    TEXT,
  start_at    INTEGER,
  end_at      INTEGER,
  sort_order  INTEGER NOT NULL DEFAULT 0,
  raw_json    TEXT
);
CREATE INDEX wiki_home_mod ON wiki_home_item(module_type, server_id);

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

CREATE TABLE jieba_vocab(
  term TEXT PRIMARY KEY,
  freq INTEGER NOT NULL DEFAULT 3000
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
  source       TEXT NOT NULL DEFAULT 'gamekee',
  source_url   TEXT NOT NULL,
  visibility   TEXT NOT NULL DEFAULT 'active'
);
CREATE INDEX rag_doc_kind ON rag_doc(doc_kind);
CREATE INDEX rag_doc_cid ON rag_doc(content_id);

CREATE TABLE rag_chunk(
  chunk_id          INTEGER PRIMARY KEY,
  doc_id            INTEGER NOT NULL REFERENCES rag_doc(doc_id),
  content_id        INTEGER,
  source            TEXT NOT NULL DEFAULT 'gamekee',
  source_paths_json TEXT NOT NULL,
  heading_path      TEXT NOT NULL DEFAULT '',
  body              TEXT NOT NULL,
  seg_tokens        TEXT NOT NULL,
  chunk_hash        TEXT NOT NULL,
  embed_text        TEXT NOT NULL
);
CREATE INDEX rag_chunk_doc ON rag_chunk(doc_id);
CREATE INDEX rag_chunk_hash ON rag_chunk(chunk_hash);
-- 去重：同一段净化正文在两个来源（心钥文本 ↔ 道具风味文本）只保留一条通用召回卡。
CREATE INDEX rag_chunk_hash_source ON rag_chunk(chunk_hash, source);

CREATE VIRTUAL TABLE rag_fts USING fts5(
  chunk_id UNINDEXED,
  title_seg,
  aliases_seg,
  tree_seg,
  summary_seg,
  body_seg,
  tokenize='unicode61'
);
"""


@dataclass(slots=True)
class BuildStats:
    articles: int = 0
    entities: int = 0
    aliases: int = 0
    facts: int = 0
    media: int = 0
    terms: int = 0
    chunks: int = 0
    entries: int = 0
    links: int = 0
    pool_pairs: int = 0
    cv_facts: int = 0
    cdks: int = 0
    home_items: int = 0
    art_catalogs: int = 0
    collections: int = 0
    rag_docs: int = 0
    rag_chunks: int = 0
    # 两源合库：来源分布、同值双出处、跨源覆盖、礼物关联与身份歧义
    source_counts: Dict[str, int] = None
    dual_evidence_facts: int = 0
    cross_source_conflicts: int = 0
    gift_relations: int = 0
    gift_facts: int = 0
    identity_ambiguities: int = 0
    status_counts: Dict[str, int] = None
    schema_counts: Dict[str, int] = None
    media_kind_counts: Dict[str, int] = None
    media_role_counts: Dict[str, int] = None
    levels_seen: List[int] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "articles": self.articles,
            "entities": self.entities,
            "aliases": self.aliases,
            "facts": self.facts,
            "media": self.media,
            "terms": self.terms,
            "chunks": self.chunks,
            "entries": self.entries,
            "links": self.links,
            "pool_pairs": self.pool_pairs,
            "cv_facts": self.cv_facts,
            "cdks": self.cdks,
            "home_items": self.home_items,
            "art_catalogs": self.art_catalogs,
            "collections": self.collections,
            "rag_docs": self.rag_docs,
            "rag_chunks": self.rag_chunks,
            "source_counts": self.source_counts or {},
            "dual_evidence_facts": self.dual_evidence_facts,
            "cross_source_conflicts": self.cross_source_conflicts,
            "gift_relations": self.gift_relations,
            "gift_facts": self.gift_facts,
            "identity_ambiguities": self.identity_ambiguities,
            "status_counts": self.status_counts or {},
            "schema_counts": self.schema_counts or {},
            "media_kind_counts": self.media_kind_counts or {},
            "media_role_counts": self.media_role_counts or {},
            "levels_seen": self.levels_seen or [],
        }


class IdentityAmbiguityError(Exception):
    """未决主体映射：同名不同类或一名多主体。建库侧直接拦，不发布部分数据。"""

    def __init__(self, ambiguities: Sequence[Dict[str, Any]]) -> None:
        self.ambiguities = list(ambiguities)
        detail = "；".join(
            f"{a['kind']}:{a['alias_norm']}→{a['entity_ids']}" for a in self.ambiguities[:5]
        )
        super().__init__(f"未决主体映射 {len(self.ambiguities)} 条，拒绝建库：{detail}")


class GiftLinkError(Exception):
    """礼物 ID 未能唯一关联到道具页。按计划 §4 拦在建库侧，不进玩家答复。"""

    def __init__(self, unresolved: Sequence[Dict[str, Any]]) -> None:
        self.unresolved = list(unresolved)
        detail = "，".join(f"{u['item_id']}（{u['status']}）" for u in self.unresolved[:8])
        super().__init__(f"礼物关联失败 {len(self.unresolved)} 条，拒绝建库：{detail}")


def _alias_norm(text: str) -> str:
    """匹配键归一：NFKC（全角括号/全角字母数字折半角）+ 去空白 + 大小写折叠。

    `尘沙（源初）` 与 `尘沙(源初)` 归一后相同；`尘沙` 归一后仍是 `尘沙`，两者始终不同名。
    """
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or ""))).casefold()


def normalize_match_key(text: str) -> str:
    """对外暴露的匹配键（测试与查询侧共用同一套归一）。"""
    return _alias_norm(text)


# ---------------------------------------------------------------- 稳定源身份


def wiki_content_id(namespace: int, pageid: int) -> int:
    """xtlrwiki 页面的内部文章 ID。

    取保留区间 `WIKI_CONTENT_ID_BASE + ns*SPAN + pageid`：GameKee 现网 ID 是六位整数，
    两者不可能撞号；pageid 与 GameKee content_id 即便数值相同也不会串页。
    """
    if int(pageid) <= 0 or int(pageid) >= WIKI_CONTENT_ID_NS_SPAN:
        raise ValueError(f"pageid 超出内部 ID 区间容量: {pageid}")
    if int(namespace) < 0:
        raise ValueError(f"命名空间非法: {namespace}")
    return WIKI_CONTENT_ID_BASE + int(namespace) * WIKI_CONTENT_ID_NS_SPAN + int(pageid)


def split_wiki_content_id(content_id: int) -> Optional[Tuple[int, int]]:
    """内部 ID → `(namespace, pageid)`；不是 wiki 区间就返回 None。"""
    value = int(content_id)
    if value < WIKI_CONTENT_ID_BASE:
        return None
    rest = value - WIKI_CONTENT_ID_BASE
    namespace, pageid = divmod(rest, WIKI_CONTENT_ID_NS_SPAN)
    return namespace, pageid


def is_wiki_content_id(content_id: int) -> bool:
    return split_wiki_content_id(content_id) is not None


def _wiki_page_links(connections: Dict[str, Any]) -> Dict[Tuple[str, str], List[int]]:
    """连接配置里经人工核验的「wiki 页面 → GameKee content_id」锚定。

    形状：`"wiki_entity_links": [{"kind": "traveler", "wiki": "3000:1276",
    "gamekee_content_ids": [716432], "note": "…"}]`。键是 `ns:pageid`，值按
    `kind` 分开——同名不同类永远不会因为一条锚定而串味。

    配置里没有的页面仍走「同类型 + 完整规范名唯一命中」的自动绑定；两者都失败才
    自建 wiki 实体（计划 §6：新来源可单独入库，名字碰撞不自动绑定）。
    """
    out: Dict[Tuple[str, str], List[int]] = {}
    for item in connections.get("wiki_entity_links") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip()
        wiki = str(item.get("wiki") or "").strip()
        ids = [int(x) for x in (item.get("gamekee_content_ids") or []) if str(x).isdigit()]
        if not kind or not wiki or not ids:
            continue
        out[(kind, wiki)] = ids
    return out


def _wiki_source_url(page: "ParsedWikiPage") -> str:
    """wiki 页的实际来源 URL：有修订号就用 oldid 版本页，没有就用页面地址。"""
    if page.revid is not None:
        return f"{WIKI_INDEX_URL}?oldid={int(page.revid)}"
    return f"{WIKI_INDEX_URL}?curid={int(page.pageid)}"


def fact_provenance(conn: sqlite3.Connection, fact_id: int) -> List[Dict[str, Any]]:
    """一条事实的全部出处（含被覆盖的那条），每条带实际 source_url。

    查询侧拼引用时用这里的 `source_url`，**不要**按内容 ID 套 GameKee 模板：
    wiki 页的内部 ID 与 GameKee 整数不在一个编号空间。
    """
    rows = conn.execute(
        """
        SELECT se.source, se.content_id, se.source_path, se.is_primary, se.revoked,
               se.revid, a.source_url, a.title
        FROM source_evidence se
        JOIN article a ON a.content_id = se.content_id
        WHERE se.fact_id=?
        ORDER BY se.is_primary DESC, se.evidence_id
        """,
        (int(fact_id),),
    ).fetchall()
    return [dict(r) for r in rows]


def primary_source_url(conn: sqlite3.Connection, content_id: int) -> Optional[str]:
    """按事实投影来源取实际 URL。wiki 内部 ID 永远返回 wiki 链接，不套 GameKee 模板。"""
    row = conn.execute(
        "SELECT source_url FROM article WHERE content_id=?", (int(content_id),)
    ).fetchone()
    return row["source_url"] if row else None


# 站点显示名：引用行首用它，不用「GameKee」写死。
SOURCE_LABEL = {SOURCE_GAMEKEE: "GameKee", SOURCE_XTLRWIKI: "xtlrwiki"}


def citation_label(conn: sqlite3.Connection, content_id: int) -> Optional[str]:
    """引用的站点前缀（如 `xtlrwiki`）。查询侧拼 citation 时用它代替写死的 GameKee。"""
    row = conn.execute(
        "SELECT source, source_url FROM article WHERE content_id=?", (int(content_id),)
    ).fetchone()
    if row is None:
        return None
    return SOURCE_LABEL.get(row["source"], row["source"])


def open_db(path: str, *, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    else:
        conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA trusted_schema = OFF")
    return conn


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)


_WIKI_SECTIONS = {"旅人图鉴", "NPC", "秘纹", "怪物", "游戏鉴赏"}
_ARTICLE_SECTIONS = {"攻略区", "剧情区", "二创区"}


def _scope_for_category(category: Optional[str]) -> str:
    if category in _ARTICLE_SECTIONS:
        return "article"
    if category in _WIKI_SECTIONS:
        return "wiki"
    return "wiki"


def _classify_doc_role(
    art: "ParsedArticle",
    *,
    connections: Dict[str, Any],
    trad_notice_cids: Set[int],
    canonical_titles: Set[str],
) -> str:
    noise_cids = set(int(x) for x in (connections.get("community_noise_cids") or []))
    noise_types = set(int(x) for x in (connections.get("community_noise_types") or []))
    if art.content_id in noise_cids or (art.type is not None and int(art.type) in noise_types):
        return "community_post"
    if art.content_id in trad_notice_cids:
        return "notice_trad"
    if art.schema == "tjmeta":
        return "design_art"
    # 反例固化（705622）：绝对不看 word_count == 0，而是看实际提取出的正文/事实/链接是否几乎为空
    non_voice_chars = sum(len((c.body or "").strip()) for c in (art.chunks or []) if c.block_kind != "voice-text")
    title_norm = _alias_norm(art.display_title)
    if (
        art.tree_path is None
        and art.entity_kind == "article"
        and not art.facts
        and not art.links
        and non_voice_chars < 120
        and title_norm in canonical_titles
    ):
        return "stub_note"
    if art.entity_kind in ("traveler", "sigil", "monster", "npc"):
        return art.entity_kind
    if art.category == "攻略区" or non_voice_chars >= 500:
        return "guide_article"
    return "article"


# ---------------------------------------------------------------- 事实写入（三层分离）


@dataclass(slots=True, frozen=True)
class _FactKey:
    entity_id: int
    field_key: str
    qualifier: str
    ordinal: int


class FactWriter:
    """事实去重 + 来源证据 + 跨源冲突的唯一写入口。

    规则（计划 §6）：
    - 去重键是「规范实体、字段、等级轴/档位、稳定子项」，`ordinal` 只作落库投影；
    - 同值多出处 → 一条事实挂多条 `source_evidence`，投影来源取优先级最高的那个；
    - 同口径相悖 → **只有 xtlrwiki 的值进 `fact`**；GameKee 的原文、出处与原因写进
      `source_conflict`，被覆盖的出处标 `revoked=1`，不进普通召回。
    """

    def __init__(self, conn: sqlite3.Connection, stats: BuildStats) -> None:
        self.conn = conn
        self.stats = stats
        self._cache: Dict[_FactKey, Dict[str, Any]] = {}

    def add(
        self,
        *,
        entity_id: int,
        field_key: str,
        qualifier: str,
        ordinal: int,
        content_id: int,
        source: str,
        source_path: str,
        value_text: str,
        extra: Optional[Dict[str, Any]] = None,
        revid: Optional[int] = None,
    ) -> None:
        key = _FactKey(int(entity_id), field_key, qualifier, int(ordinal))
        existing = self._cache.get(key)
        if existing is None:
            existing = self._lookup(key)
            if existing is not None:
                self._cache[key] = existing

        if existing is None:
            cur = self.conn.execute(
                "INSERT INTO fact(entity_id,field_key,qualifier,ordinal,content_id,source,"
                "source_path,value_text,extra_json) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    key.entity_id,
                    field_key,
                    qualifier,
                    key.ordinal,
                    int(content_id),
                    source,
                    source_path,
                    value_text,
                    json.dumps(extra, ensure_ascii=False) if extra else None,
                ),
            )
            fact_id = int(cur.lastrowid)
            self._add_evidence(fact_id, source, content_id, source_path, is_primary=1, revid=revid)
            self._cache[key] = {
                "fact_id": fact_id,
                "value_text": value_text,
                "source": source,
                "content_id": int(content_id),
                "source_path": source_path,
                "extra_json": json.dumps(extra, ensure_ascii=False) if extra else None,
            }
            self.stats.facts += 1
            return

        if existing["value_text"] == value_text:
            # 同值：一条事实挂双出处，投影来源按优先级取（wiki 高于 GameKee）
            self._add_evidence(
                existing["fact_id"], source, content_id, source_path, is_primary=0, revid=revid
            )
            self.stats.dual_evidence_facts += 1
            if SOURCE_PRIORITY.get(source, 0) > SOURCE_PRIORITY.get(existing["source"], 0):
                self.conn.execute(
                    "UPDATE fact SET content_id=?, source=?, source_path=?, extra_json=?"
                    " WHERE fact_id=?",
                    (
                        int(content_id),
                        source,
                        source_path,
                        json.dumps(extra, ensure_ascii=False) if extra else existing["extra_json"],
                        existing["fact_id"],
                    ),
                )
                self.conn.execute(
                    "UPDATE source_evidence SET is_primary=0 WHERE fact_id=?",
                    (existing["fact_id"],),
                )
                self.conn.execute(
                    "UPDATE source_evidence SET is_primary=1 WHERE fact_id=?"
                    " AND source=? AND content_id=? AND source_path=?",
                    (existing["fact_id"], source, int(content_id), source_path),
                )
                existing.update(
                    {
                        "source": source,
                        "content_id": int(content_id),
                        "source_path": source_path,
                        "extra_json": json.dumps(extra, ensure_ascii=False) if extra else existing["extra_json"],
                    }
                )
            return

        # 同口径相悖
        incoming_rank = SOURCE_PRIORITY.get(source, 0)
        existing_rank = SOURCE_PRIORITY.get(existing["source"], 0)
        if incoming_rank > existing_rank:
            winner, loser = (source, content_id, value_text, extra), (
                existing["source"],
                existing["content_id"],
                existing["value_text"],
                existing["extra_json"],
            )
        else:
            winner, loser = (
                existing["source"],
                existing["content_id"],
                existing["value_text"],
                None,
            ), (source, content_id, value_text, extra)
        self._record_conflict(
            fact_id=existing["fact_id"],
            entity_id=entity_id,
            field_key=field_key,
            qualifier=qualifier,
            winner=winner,
            loser=loser,
            loser_path=source_path if incoming_rank > existing_rank else existing["source_path"],
        )
        if incoming_rank > existing_rank:
            self.conn.execute(
                "UPDATE fact SET content_id=?, source=?, source_path=?, value_text=?, extra_json=?"
                " WHERE fact_id=?",
                (
                    int(content_id),
                    source,
                    source_path,
                    value_text,
                    json.dumps(extra, ensure_ascii=False) if extra else None,
                    existing["fact_id"],
                ),
            )
            self.conn.execute(
                "UPDATE source_evidence SET is_primary=0, revoked=1 WHERE fact_id=?",
                (existing["fact_id"],),
            )
            self._add_evidence(
                existing["fact_id"], source, content_id, source_path, is_primary=1, revid=revid
            )
            existing.update(
                {
                    "value_text": value_text,
                    "source": source,
                    "content_id": int(content_id),
                    "source_path": source_path,
                    "extra_json": json.dumps(extra, ensure_ascii=False) if extra else None,
                }
            )
        else:
            # 低优先级来源的相悖值只留证据与诊断，不进普通召回
            self._add_evidence(
                existing["fact_id"], source, content_id, source_path, is_primary=0,
                revid=revid, revoked=1, note="conflict_loser",
            )
        self.stats.cross_source_conflicts += 1

    def _lookup(self, key: _FactKey) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT fact_id,value_text,source,content_id,source_path,extra_json FROM fact"
            " WHERE entity_id=? AND field_key=? AND qualifier=? AND ordinal=?",
            (key.entity_id, key.field_key, key.qualifier, key.ordinal),
        ).fetchone()
        return dict(row) if row else None

    def _add_evidence(
        self,
        fact_id: int,
        source: str,
        content_id: int,
        source_path: str,
        *,
        is_primary: int,
        revid: Optional[int] = None,
        revoked: int = 0,
        note: Optional[str] = None,
    ) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO source_evidence(fact_id,source,content_id,source_path,"
            "ordinal,is_primary,revid,revoked,note) VALUES(?,?,?,?,?,?,?,?,?)",
            (fact_id, source, int(content_id), source_path, 0, is_primary, revid, revoked, note),
        )

    def _record_conflict(
        self,
        *,
        fact_id: int,
        entity_id: int,
        field_key: str,
        qualifier: str,
        winner: Tuple[str, int, str, Any],
        loser: Tuple[str, int, str, Any],
        loser_path: str,
    ) -> None:
        loser_extra = loser[3]
        self.conn.execute(
            "INSERT INTO source_conflict(fact_id,entity_id,field_key,qualifier,winner_source,"
            "winner_content_id,loser_source,loser_content_id,loser_source_path,loser_value_text,"
            "loser_extra_json,reason,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
            (
                fact_id,
                entity_id,
                field_key,
                qualifier,
                winner[0],
                int(winner[1]),
                loser[0],
                int(loser[1]),
                loser_path,
                loser[2],
                loser_extra
                if isinstance(loser_extra, str)
                else (json.dumps(loser_extra, ensure_ascii=False) if loser_extra else None),
                "同口径相悖：按计划 §6 以 xtlrwiki 为唯一对外值，GameKee 原文留诊断",
            ),
        )


def add_internal_note(
    conn: sqlite3.Connection,
    *,
    subject: str,
    code: str,
    detail: Dict[str, Any],
    ref_source: str = "",
    ref_key: str = "",
    content_id: Optional[int] = None,
    source_path: str = "",
) -> None:
    """内部诊断记录：礼物类别/稀有度/图标这类不进玩家可见结果的元数据。"""
    conn.execute(
        "INSERT INTO internal_note(subject,code,ref_source,ref_key,detail_json,content_id,source_path)"
        " VALUES(?,?,?,?,?,?,?)",
        (
            subject,
            code,
            ref_source,
            ref_key,
            json.dumps(detail, ensure_ascii=False),
            content_id,
            source_path,
        ),
    )


def _validate_write_boundary(
    articles: Sequence["ParsedArticle"],
    wiki_pages: Sequence["ParsedWikiPage"],
) -> None:
    """生产写入边界闸门（C3）：严拒任何非活动 wiki 命名空间与 wiki 秘纹入库。"""
    for art in articles:
        cid = int(art.content_id)
        split = split_wiki_content_id(cid)
        if split is not None:
            ns, _pageid = split
            if ns in what_source_policy.DEPRECATED_WIKI_NAMESPACES:
                raise what_source_policy.SourcePolicyError(
                    what_source_policy.ERR_WIKI_SIGIL_CONTAMINATION,
                    f"生产写入拒绝落入弃用 wiki 秘纹区间的 article.content_id={cid} (ns{ns})",
                )
            raise what_source_policy.SourcePolicyError(
                what_source_policy.ERR_WIKI_UNEXPECTED_NAMESPACE,
                f"生产写入拒绝占用 xtlrwiki 保留区间的 article.content_id={cid} (ns{ns})",
            )

    for page in wiki_pages:
        ns = int(page.namespace)
        cid = wiki_content_id(ns, page.pageid)
        if (
            ns in what_source_policy.DEPRECATED_WIKI_NAMESPACES
            or page.kind == "sigil"
            or (
                what_source_policy.DEPRECATED_SIGIL_CID_MIN
                <= cid
                < what_source_policy.DEPRECATED_SIGIL_CID_MAX
            )
        ):
            raise what_source_policy.SourcePolicyError(
                what_source_policy.ERR_WIKI_SIGIL_CONTAMINATION,
                f"生产写入拒绝非活动 wiki 秘纹页面: ns{ns} pageid={page.pageid} kind={page.kind!r}",
            )
        if ns not in what_source_policy.ACTIVE_WIKI_NAMESPACES:
            raise what_source_policy.SourcePolicyError(
                what_source_policy.ERR_WIKI_UNEXPECTED_NAMESPACE,
                f"生产写入拒绝非活动 wiki 命名空间: ns{ns} pageid={page.pageid}"
                f" (仅允许 {sorted(what_source_policy.ACTIVE_WIKI_NAMESPACES)})",
            )


def insert_articles(
    conn: sqlite3.Connection,
    articles: Sequence["ParsedArticle"],
    *,
    entries: Optional[Sequence[Any]] = None,
    cdks: Optional[Sequence[Dict[str, Any]]] = None,
    home_items: Optional[Sequence[Dict[str, Any]]] = None,
    discovery_sources: Optional[Dict[int, str]] = None,
    trad_notice_cids: Optional[Iterable[int]] = None,
    connections: Optional[Dict[str, Any]] = None,
    last_checked_at: Optional[str] = None,
    wiki_pages: Optional[Sequence["ParsedWikiPage"]] = None,
) -> BuildStats:
    """把 GameKee `ParsedArticle` 与现役两族 xtlrwiki `ParsedWikiPage` 写进同一个查询库。

    GameKee 路径保持原行为（含合并页、CV/卡池投影、目录合集）；wiki 页面走
    `_ingest_wiki_pages`，两者共用 `FactWriter` 做「规范实体 + 字段 + 档位」去重、
    双出处与跨源覆盖。非活动 wiki 命名空间、礼物关联与身份歧义在正式写入前先裁决，
    失败即抛异常，不落半份数据。
    """
    wiki_seq = list(wiki_pages or ())
    _validate_write_boundary(articles, wiki_seq)
    conn_cfg = connections if connections is not None else what_cards.load_connections()
    trad_cids_set: Set[int] = {int(x) for x in (trad_notice_cids or ())}
    disc_map: Dict[int, str] = {int(k): str(v) for k, v in (discovery_sources or {}).items()}

    stats = BuildStats(
        source_counts={},
        status_counts={},
        schema_counts={},
        media_kind_counts={},
        media_role_counts={},
        levels_seen=[],
    )
    seen_levels: Set[int] = set()
    indexed_cids: Set[int] = {int(a.content_id) for a in articles}
    for page in wiki_seq:
        indexed_cids.add(wiki_content_id(page.namespace, page.pageid))
    facts = FactWriter(conn, stats)

    # 1. 写入目录树 entry（支持旧 5 元组与新字典）
    normalized_entries: List[Tuple[Any, ...]] = []
    collection_rows: List[Tuple[int, str, str]] = []
    if entries:
        for idx, row in enumerate(entries):
            if isinstance(row, dict):
                eid = int(row.get("entry_id") or row.get("node_id") or 0)
                if not eid:
                    continue
                pid = row.get("parent_id")
                title = str(row.get("title") or row.get("name") or "")
                path = row.get("path")
                cid = row.get("content_id")
                etype = row.get("entry_type") if row.get("entry_type") is not None else row.get("type")
                icon = row.get("icon")
                icon_small = row.get("icon_small")
                link_url = row.get("link_url") or row.get("link") or row.get("jump_url")
                sort_order = int(row.get("sort_order") if row.get("sort_order") is not None else idx)
                is_idx = 1 if (cid is None or int(cid) in indexed_cids) else 0
                normalized_entries.append(
                    (eid, pid, title, path, int(cid) if cid is not None else None, etype, icon, icon_small, link_url, sort_order, is_idx)
                )
                if cid is None and title and path:
                    collection_rows.append((eid, title, path))
            else:
                eid, pid, title, path, cid = row
                is_idx = 1 if (cid is None or int(cid) in indexed_cids) else 0
                normalized_entries.append(
                    (eid, pid, title, path, cid, None, None, None, None, idx, is_idx)
                )
                if cid is None and title and path:
                    collection_rows.append((int(eid), str(title), str(path)))

        conn.executemany(
            "INSERT OR REPLACE INTO entry("
            "entry_id,parent_id,title,path,content_id,entry_type,icon,icon_small,link_url,sort_order,is_indexed_target"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            normalized_entries,
        )
        stats.entries = len(normalized_entries)

    # 2. 实体合并表（例如 R2：724786 艾琳娜 → 728992 尘沙(源初)），并保序让规范主篇先写
    merge_to_canonical: Dict[int, int] = {}
    merge_aliases_by_cid: Dict[int, List[str]] = {}
    for merge in conn_cfg.get("entity_merges") or []:
        if not isinstance(merge, dict) or not merge.get("canonical_content_id"):
            continue
        canon_cid = int(merge["canonical_content_id"])
        for mcid in merge.get("merged_content_ids") or []:
            merge_to_canonical[int(mcid)] = canon_cid
        merge_aliases_by_cid.setdefault(canon_cid, []).extend(merge.get("aliases") or [])

    canonical_titles: Set[str] = {
        _alias_norm(a.entity_name or a.display_title)
        for a in articles
        if a.entity_kind in ("traveler", "sigil", "npc") and (a.entity_name or a.display_title)
    }

    # 主篇先写入，确保合并来源（如 724786）进入时规范实体已存在且规范事实占主导
    ordered_articles = sorted(
        articles,
        key=lambda a: (1 if int(a.content_id) in merge_to_canonical else 0, int(a.content_id)),
    )

    entity_by_cid: Dict[int, int] = {}
    pool_records: List[Tuple[int, Any]] = []
    cv_records: List[Tuple[int, Any]] = []
    pool_cid = int((conn_cfg.get("special_pages") or {}).get("pool_table_cid") or 712509)
    cv_cid = int((conn_cfg.get("special_pages") or {}).get("cv_table_cid") or 727328)
    how_guide_cids = {int(x) for x in ((conn_cfg.get("special_pages") or {}).get("how_guide_cids") or ())}

    for art in ordered_articles:
        cid = int(art.content_id)
        doc_role = _classify_doc_role(
            art,
            connections=conn_cfg,
            trad_notice_cids=trad_cids_set,
            canonical_titles=canonical_titles,
        )
        if cid in how_guide_cids and doc_role == "article":
            doc_role = "guide_article"

        stats.articles += 1
        stats.status_counts[art.status] = stats.status_counts.get(art.status, 0) + 1
        if art.schema:
            stats.schema_counts[art.schema] = stats.schema_counts.get(art.schema, 0) + 1

        conn.execute(
            """
            INSERT INTO article(
              content_id,source,source_ns,source_key,external_id,revid,rev_timestamp,
              title,title_alt,title_alt_source,summary,list_entry_id,type,
              category,tree_path,list_updated_at,detail_updated_at,word_count,image_num,
              availability,schema,source_url,entity_kind,entity_name,entity_name_src,
              stat_labels_json,notes_json,blocks_json,archive_sha256,raw_sha256,raw_gzip,
              doc_role,discovery_source,last_checked_at,server_id
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                cid,
                SOURCE_GAMEKEE,
                "",
                str(cid),
                str(cid),
                None,
                None,
                art.title,
                art.title_alt,
                art.title_alt_source,
                art.summary,
                art.list_entry_id,
                art.type,
                art.category,
                art.tree_path,
                art.list_updated_at,
                art.detail_updated_at,
                art.word_count,
                art.image_num,
                art.status,
                art.schema,
                art.source_url,
                art.entity_kind,
                art.entity_name,
                art.entity_name_source,
                json.dumps(art.stat_labels, ensure_ascii=False),
                json.dumps(
                    [{"code": n.code, "path": n.source_path, "detail": n.detail} for n in art.notes],
                    ensure_ascii=False,
                ),
                json.dumps(
                    [
                        {
                            "block_type": b.block_type,
                            "title": b.title,
                            "content_id_path": b.content_id_path,
                            "spec_pointer": b.spec_pointer,
                        }
                        for b in art.blocks
                    ],
                    ensure_ascii=False,
                ),
                art.raw_sha256,
                art.raw_sha256,
                art.raw_gzip,
                doc_role,
                disc_map.get(cid, "manifest"),
                last_checked_at,
                "133" if cid in trad_cids_set else None,
            ),
        )
        stats.source_counts[SOURCE_GAMEKEE] = stats.source_counts.get(SOURCE_GAMEKEE, 0) + 1

        # 实体解析：合并页直接归到规范主体实体（如 724786 → 728992 尘沙(源初)）
        canon_cid = merge_to_canonical.get(cid, cid)
        is_merged = canon_cid != cid and canon_cid in entity_by_cid
        if is_merged:
            entity_id = entity_by_cid[canon_cid]
        else:
            source_key = f"{art.entity_kind}:{cid}"
            cur = conn.execute(
                "INSERT OR IGNORE INTO entity(source_key,kind,canonical_name,content_id,entry_id,source_path)"
                " VALUES(?,?,?,?,?,?)",
                (source_key, art.entity_kind, art.entity_name, cid, art.list_entry_id, "/"),
            )
            if cur.rowcount:
                entity_id = int(cur.lastrowid)
                stats.entities += 1
            else:
                row = conn.execute(
                    "SELECT entity_id FROM entity WHERE source_key=?", (source_key,)
                ).fetchone()
                entity_id = int(row["entity_id"])
            entity_by_cid[cid] = entity_id

        # 别名写入（含去 #1 前缀及合入页 aliases）
        if doc_role not in ("community_post", "notice_trad", "stub_note"):
            for name, origin, scope in _alias_candidates_v2(art, merge_aliases_by_cid.get(cid, [])):
                norm = _alias_norm(name)
                if not norm:
                    continue
                cur = conn.execute(
                    "INSERT OR IGNORE INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES(?,?,?,?,?)",
                    (norm, name, entity_id, origin, scope),
                )
                stats.aliases += cur.rowcount or 0

        # 事实写入与实体合并去重：规范实体 ID + field_key + qualifier + ordinal
        for fact in art.facts:
            facts.add(
                entity_id=entity_id,
                field_key=fact.field_key,
                qualifier=fact.qualifier,
                ordinal=fact.ordinal,
                content_id=cid,
                source=SOURCE_GAMEKEE,
                source_path=fact.source_path,
                value_text=fact.value_text,
                extra=fact.extra,
            )

        for media in art.media:
            conn.execute(
                "INSERT OR REPLACE INTO media_ref(content_id,source_path,ordinal,entity_id,"
                "kind,group_label,locale,label,url,role,role_evidence,role_status,node_path,"
                "side,equivalent_text)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    cid,
                    media.source_path,
                    media.ordinal,
                    entity_id,
                    media.kind,
                    media.group_label,
                    media.locale,
                    media.label,
                    media.url,
                    media.role,
                    media.role_evidence,
                    media.role_status,
                    media.node_path,
                    media.side,
                    media.equivalent_text,
                ),
            )
            stats.media += 1
            stats.media_kind_counts[media.kind] = stats.media_kind_counts.get(media.kind, 0) + 1
            stats.media_role_counts[media.role] = stats.media_role_counts.get(media.role, 0) + 1

        for term in art.terms:
            conn.execute(
                "INSERT OR REPLACE INTO term(lookup_norm,lang,display_term,meaning_text,"
                "translation_text,content_id,source_path) VALUES(?,?,?,?,?,?,?)",
                (
                    _alias_norm(term.lookup_text),
                    term.lang,
                    term.display_term,
                    term.meaning_text,
                    term.translation_text,
                    cid,
                    term.source_path,
                ),
            )
            stats.terms += 1

        for link in art.links:
            conn.execute(
                "INSERT INTO link_ref(content_id,source_path,link_kind,anchor_text,url,"
                "raw_url,target_cid,target_entry_id,table_row,table_col,heading)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    cid,
                    link.source_path,
                    link.link_kind,
                    link.anchor_text,
                    link.url,
                    link.raw_url,
                    link.target_cid,
                    link.target_entry_id,
                    link.table_row,
                    link.table_col,
                    link.heading,
                ),
            )
            stats.links += 1

        scope = _scope_for_category(art.category)
        for chunk in art.chunks:
            conn.execute(
                "INSERT INTO chunk(content_id,source,source_path,scope,heading,block_kind,body,seg)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (
                    cid,
                    SOURCE_GAMEKEE,
                    chunk.source_path,
                    scope,
                    chunk.heading,
                    chunk.block_kind,
                    chunk.body,
                    seg(chunk.body),
                ),
            )
            stats.chunks += 1

        for level in art.levels:
            seen_levels.add(level)

        if cid == pool_cid or art.pool_pairs:
            for pp in art.pool_pairs:
                pool_records.append((cid, pp))
        if cid == cv_cid or art.cv_rows:
            for cv in art.cv_rows:
                cv_records.append((cid, cv))

    # 3. xtlrwiki 现役两族：先按完整道具页建索引，礼物关联与身份裁决通过后才继续
    if wiki_seq:
        _ingest_wiki_pages(conn, wiki_seq, facts=facts, stats=stats, connections=conn_cfg)

    # 4. 写入默认角色别名规则（例如魔王/魔王酱 → 715262，男魔王/魔王君 → 715266）
    # 连接配置用单值 `scope` 表达默认角色归属（兼容旧 `scopes` 列表并去重），
    # 不再为同一 alias 写 4 条只有 scope 不同的重复行。
    for role_cfg in (conn_cfg.get("default_role_targets") or {}).values():
        if not isinstance(role_cfg, dict) or not role_cfg.get("target_content_id"):
            continue
        tcid = int(role_cfg["target_content_id"])
        teid = entity_by_cid.get(tcid)
        if teid is None:
            continue
        single_scope = role_cfg.get("scope")
        if single_scope:
            scopes = [str(single_scope)]
        else:
            scopes = list(dict.fromkeys(str(sc) for sc in (role_cfg.get("scopes") or ["global"])))
        for alias_name in role_cfg.get("aliases") or []:
            norm = _alias_norm(alias_name)
            if not norm:
                continue
            for sc in scopes:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES(?,?,?,?,?)",
                    (norm, alias_name, teid, "curated_default", sc),
                )
                stats.aliases += cur.rowcount or 0

    # 4. 目录合集实体（魔王酱小剧场、星塔巡游、诺瓦涂鸦等 content_id IS NULL 的导航目录）
    for eid, title, path in collection_rows:
        # 仅当该目录下确有挂靠文章时才建立合集实体（跳过顶级/UI提示占位目录）
        has_child = conn.execute(
            "SELECT 1 FROM entry WHERE path LIKE ? AND content_id IS NOT NULL LIMIT 1",
            (f"{path}/%",),
        ).fetchone()
        if not has_child:
            continue
        skey = f"collection:{eid}"
        cur = conn.execute(
            "INSERT OR IGNORE INTO entity(source_key,kind,canonical_name,content_id,entry_id,source_path)"
            " VALUES(?,?,?,?,?,?)",
            (skey, "collection", title, None, eid, "/"),
        )
        if cur.rowcount:
            col_eid = int(cur.lastrowid)
            stats.entities += 1
            stats.collections += 1
        else:
            col_eid = int(conn.execute("SELECT entity_id FROM entity WHERE source_key=?", (skey,)).fetchone()["entity_id"])
        for aname, origin in ((title, "collection_title"), (what_cards.strip_number_prefix(title), "collection_noprefix")):
            norm = _alias_norm(aname)
            if not norm:
                continue
            acur = conn.execute(
                "INSERT OR IGNORE INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES(?,?,?,?,?)",
                (norm, aname, col_eid, origin, "global"),
            )
            stats.aliases += acur.rowcount or 0

    # 5. 跨文档 CV 投影（727328 → 对应角色 entity_id）
    stats.cv_facts = _project_cv_records(conn, cv_records)
    stats.facts += stats.cv_facts

    # 6. 卡池配套关系投影（712509 → pool_pair）
    stats.pool_pairs = _project_pool_pairs(conn, pool_records)

    # 7. 立绘目录统计聚合（art_catalog）
    stats.art_catalogs = _project_art_catalog(conn)

    # 8. 兑换码 & 首页模块投影
    if cdks:
        for item in cdks:
            conn.execute(
                "INSERT INTO cdk_entry(server_id,server_name,code,reward_text,start_at,end_at,"
                "is_permanent,status_flag,last_verified,source_url) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    str(item.get("server_id") or ""),
                    item.get("server_name"),
                    str(item.get("code") or ""),
                    str(item.get("reward_text") or item.get("content") or ""),
                    item.get("start_at"),
                    item.get("end_at"),
                    1 if item.get("is_permanent") else 0,
                    item.get("status_flag"),
                    item.get("last_verified"),
                    str(item.get("source_url") or f"https://www.gamekee.com/stellasora/redemptionCode/{item.get('server_id') or '132'}"),
                ),
            )
            stats.cdks += 1

    if home_items:
        for idx, item in enumerate(home_items):
            conn.execute(
                "INSERT INTO wiki_home_item(module_id,module_type,module_name,server_id,title,"
                "summary,url,icon_url,start_at,end_at,sort_order,raw_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    item.get("module_id"),
                    item.get("module_type"),
                    str(item.get("module_name") or ""),
                    str(item.get("server_id")) if item.get("server_id") is not None else None,
                    item.get("title"),
                    item.get("summary"),
                    item.get("url"),
                    item.get("icon_url"),
                    item.get("start_at"),
                    item.get("end_at"),
                    int(item.get("sort_order") if item.get("sort_order") is not None else idx),
                    json.dumps(item.get("raw"), ensure_ascii=False) if item.get("raw") is not None else None,
                ),
            )
            stats.home_items += 1

    # 9. 隔离 jieba 词典 + 知识卡片与清洗合并块投影
    vocab = what_cards.build_jieba_vocab(conn, conn_cfg)
    conn.executemany(
        "INSERT OR REPLACE INTO jieba_vocab(term, freq) VALUES(?, ?)",
        vocab,
    )
    tokenizer = what_cards.create_jieba_tokenizer(vocab)
    docs_n, chunks_n = what_cards.project_rag_documents(conn, conn_cfg, tokenizer)
    stats.rag_docs = docs_n
    stats.rag_chunks = chunks_n
    stats.levels_seen = sorted(seen_levels)
    conn.executemany(
        "INSERT OR IGNORE INTO meta(key,value) VALUES(?,?)",
        [
            ("source_policy", json.dumps(what_source_policy.SOURCE_POLICY, ensure_ascii=False)),
            (
                "source_mode",
                json.dumps(
                    what_source_policy.SOURCE_MODE_DUAL
                    if wiki_seq
                    else what_source_policy.SOURCE_MODE_GAMEKEE_ONLY,
                    ensure_ascii=False,
                ),
            ),
        ],
    )
    return stats


# ---------------------------------------------------------------- xtlrwiki 现役两族入同一库


# 跨源实体候选：wiki 实体按「实体类型 + 完整规范名」匹配 GameKee 同类型实体。类型必参与，
# 同名不自动合并；命中恰一个才绑定，命中多个登记身份歧义。
_WIKI_ENTITY_KIND = {"traveler": "traveler", "item": "item"}

# wiki 页面文档角色：道具页单独一类，避免与 GameKee 的 article 混。
_WIKI_DOC_ROLE = {"traveler": "traveler", "item": "item"}

# 礼物 fact 只产这两类；类别名只进 internal_note。
_GIFT_FACT_FIELD = {"prefer": "gift.prefer", "hate": "gift.hate"}


def _wiki_entity_source_key(kind: str, content_id: int) -> str:
    return f"{kind}:wiki:{content_id}"


def _lookup_entity_id(conn: sqlite3.Connection, source_key: str) -> Optional[int]:
    row = conn.execute("SELECT entity_id FROM entity WHERE source_key=?", (source_key,)).fetchone()
    return int(row["entity_id"]) if row else None


def _wiki_partners(
    conn: sqlite3.Connection,
    kind: str,
    name: str,
    *,
    own_cid: int,
    anchored: Optional[Sequence[int]] = None,
) -> List[int]:
    """同一实体类型下与该 wiki 页对应的 GameKee 实体。

    有经核验的锚定就只认锚定（哪怕名字归一后对不上，例如「薇洛(盛夏)」↔「薇洛」）；
    没有锚定才按完整规范名（NFKC + 去空白 + 折叠）在**同类型**里找。
    """
    if anchored:
        placeholders = ",".join("?" for _ in anchored)
        return [
            int(r["entity_id"])
            for r in conn.execute(
                f"SELECT entity_id FROM entity WHERE content_id IN ({placeholders})"
                " AND content_id != ? ORDER BY entity_id",
                (*[int(x) for x in anchored], own_cid),
            )
        ]
    if not name:
        return []
    want = _alias_norm(name)
    out: List[int] = []
    for row in conn.execute(
        "SELECT entity_id, canonical_name, content_id FROM entity WHERE kind=? ORDER BY entity_id",
        (kind,),
    ):
        if row["content_id"] is not None and int(row["content_id"]) == own_cid:
            continue
        if _alias_norm(row["canonical_name"]) == want:
            out.append(int(row["entity_id"]))
    return out


def build_wiki_item_index(pages: Sequence["ParsedWikiPage"]) -> Dict[str, List["ParsedWikiPage"]]:
    """道具 ID → 道具页。同一个 ID 命中多页本身就是必须拦下的歧义。"""
    index: Dict[str, List["ParsedWikiPage"]] = {}
    for page in pages:
        if page.kind != "item" or not page.game_id:
            continue
        index.setdefault(page.game_id, []).append(page)
    return index


def resolve_gift_relations(
    pages: Sequence["ParsedWikiPage"],
    *,
    item_index: Dict[str, List["ParsedWikiPage"]],
) -> List[Dict[str, Any]]:
    """把每个 `GiftRelation` 解析成「旅人喜欢/不喜欢某具体道具」。

    返回解析结果列表；每条形如
    `{traveler_pageid, traveler_cid, item_id, item_cid, item_name, polarity,
    category_name, rarity, icon, source_path, status, reject_reason}`，
    `status` 只有 `linked` 表示可以产出 gift fact。

    按计划 §4：类别名不是道具名，只在 internal_note；正式名称从道具页取。
    """
    out: List[Dict[str, Any]] = []
    for page in pages:
        if page.kind != "traveler":
            continue
        traveler_cid = wiki_content_id(page.namespace, page.pageid)
        for relation in page.gifts:
            candidates = item_index.get(relation.item_id) or []
            row: Dict[str, Any] = {
                "traveler_pageid": page.pageid,
                "traveler_cid": traveler_cid,
                "traveler_id": relation.traveler_id,
                "item_id": relation.item_id,
                "item_cid": None,
                "item_name": "",
                "polarity": relation.polarity,
                "category_name": relation.category_name,
                "rarity": relation.rarity,
                "icon": relation.icon,
                "source_path": relation.source_path,
                "status": "linked",
                "reject_reason": None,
            }
            if not candidates:
                row["status"] = "item_missing"
                row["reject_reason"] = "道具详情页里没有该 ID"
            elif len(candidates) > 1:
                row["status"] = "item_ambiguous"
                row["reject_reason"] = f"该 ID 命中 {len(candidates)} 个道具页"
            else:
                item_page = candidates[0]
                item_name = item_page.name.strip()
                if not item_name:
                    row["status"] = "item_unnamed"
                    row["reject_reason"] = "道具页没有正式名称"
                else:
                    row["item_cid"] = wiki_content_id(item_page.namespace, item_page.pageid)
                    row["item_name"] = item_name
            out.append(row)
    return out


def gift_fact_entries(relations: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把已关联的礼物关系转成 gift fact 输入；未关联的在调用前就被拦下。"""
    entries: List[Dict[str, Any]] = []
    for row in relations:
        if row["status"] != "linked":
            continue
        field_key = _GIFT_FACT_FIELD.get(row["polarity"])
        if field_key is None:
            continue
        entries.append(
            {
                "traveler_cid": int(row["traveler_cid"]),
                "field_key": field_key,
                "qualifier": f"item:{row['item_id']}",
                "value_text": row["item_name"],
                "source_path": row["source_path"],
                "extra": {
                    "item_id": row["item_id"],
                    "item_content_id": row["item_cid"],
                    "polarity": row["polarity"],
                },
            }
        )
    return entries


def _ingest_wiki_pages(
    conn: sqlite3.Connection,
    pages: Sequence["ParsedWikiPage"],
    *,
    facts: FactWriter,
    stats: BuildStats,
    connections: Optional[Dict[str, Any]] = None,
) -> None:
    """现役两族 wiki 页面入查询库：策略门禁 → 稳定身份 → 实体 → 事实 → 礼物 → 块与文本。

    非活动命名空间、礼物关联或身份歧义不通过就抛异常，调用方因此不会提交半份数据。
    """
    _validate_write_boundary((), pages)
    wiki_links = _wiki_page_links(connections or {})
    item_index = build_wiki_item_index(pages)
    gift_rows = resolve_gift_relations(pages, item_index=item_index)
    unresolved = [r for r in gift_rows if r["status"] != "linked"]
    if unresolved:
        raise GiftLinkError(unresolved)
    stats.gift_relations = len(gift_rows)

    gift_by_traveler_cid: Dict[int, List[Dict[str, Any]]] = {}
    for entry in gift_fact_entries(gift_rows):
        gift_by_traveler_cid.setdefault(int(entry["traveler_cid"]), []).append(entry)

    entity_by_cid: Dict[int, int] = {}
    ambiguities: List[Dict[str, Any]] = []

    for page in pages:
        cid = wiki_content_id(page.namespace, page.pageid)
        kind = page.kind or "wiki"
        canonical = page.name or page.title or f"{page.namespace}:{page.pageid}"
        doc_role = _WIKI_DOC_ROLE.get(kind, "wiki_page")
        conn.execute(
            """
            INSERT INTO article(
              content_id,source,source_ns,source_key,external_id,revid,rev_timestamp,
              title,title_alt,title_alt_source,summary,list_entry_id,type,
              category,tree_path,list_updated_at,detail_updated_at,word_count,image_num,
              availability,schema,source_url,entity_kind,entity_name,entity_name_src,
              stat_labels_json,notes_json,blocks_json,archive_sha256,raw_sha256,raw_gzip,
              doc_role,discovery_source,last_checked_at,server_id
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                cid,
                SOURCE_XTLRWIKI,
                str(page.namespace),
                f"{page.namespace}:{page.pageid}",
                page.game_id,
                page.revid,
                page.rev_timestamp,
                page.title or canonical,
                page.title or None,
                "page_title",
                _wiki_summary(page),
                None,
                None,
                None,
                f"/xtlrwiki/{kind}",
                None,
                None,
                None,
                None,
                page.status,
                page.schema,
                page.source_url or _wiki_source_url(page),
                kind,
                canonical,
                "wiki_page",
                json.dumps(sorted({f.extra.get("label") for f in page.facts if f.extra.get("label")}), ensure_ascii=False),
                # 发布库不夹带 dating 原文：raw_json 只留哈希，正文永不写进库。
                json.dumps(
                    [{"code": n.code, "path": n.source_path, "detail": n.detail} for n in page.notes],
                    ensure_ascii=False,
                ),
                json.dumps([], ensure_ascii=False),
                _wiki_archive_sha256(page),
                page.raw_sha256,
                None,
                doc_role,
                "xtlrwiki",
                None,
                None,
            ),
        )
        stats.articles += 1
        stats.status_counts[page.status] = stats.status_counts.get(page.status, 0) + 1
        if page.schema:
            stats.schema_counts[page.schema] = stats.schema_counts.get(page.schema, 0) + 1
        stats.source_counts[SOURCE_XTLRWIKI] = stats.source_counts.get(SOURCE_XTLRWIKI, 0) + 1

        # 实体：先看经核验的锚定，再按同类型同规范名唯一命中绑定；都不行才自建。
        partners = _wiki_partners(
            conn,
            kind,
            canonical,
            own_cid=cid,
            anchored=wiki_links.get((kind, f"{page.namespace}:{page.pageid}")),
        )
        if len(partners) == 1:
            entity_id = partners[0]
        elif len(partners) > 1:
            ambiguities.append(
                {
                    "kind": kind,
                    "alias_norm": _alias_norm(canonical),
                    "entity_ids": sorted(partners),
                    "detail": f"xtlrwiki {kind}「{canonical}」在 GameKee 同类型下命中 {len(partners)} 个实体",
                }
            )
            entity_id = _ensure_wiki_entity(conn, kind, canonical, cid, stats)
        else:
            entity_id = _ensure_wiki_entity(conn, kind, canonical, cid, stats)
        entity_by_cid[cid] = entity_id

        for name, origin, scope in (
            (canonical, "wiki_canonical", "global"),
            (page.title, "wiki_title", "global"),
        ):
            norm = _alias_norm(name)
            if not norm:
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO alias(alias_norm,alias_raw,entity_id,origin,scope) VALUES(?,?,?,?,?)",
                (norm, name, entity_id, origin, scope),
            )
            stats.aliases += cur.rowcount or 0

        for fact in page.facts:
            facts.add(
                entity_id=entity_id,
                field_key=fact.field_key,
                qualifier=fact.qualifier,
                ordinal=fact.ordinal,
                content_id=cid,
                source=SOURCE_XTLRWIKI,
                source_path=fact.source_path,
                value_text=fact.value_text,
                extra=fact.extra,
                revid=page.revid,
            )

        for entry in gift_by_traveler_cid.get(cid, []):
            facts.add(
                entity_id=entity_id,
                field_key=entry["field_key"],
                qualifier=entry["qualifier"],
                ordinal=1,
                content_id=cid,
                source=SOURCE_XTLRWIKI,
                source_path=entry["source_path"],
                value_text=entry["value_text"],
                extra=entry["extra"],
                revid=page.revid,
            )
            stats.gift_facts += 1

        for relation in gift_rows:
            if int(relation["traveler_cid"]) != cid:
                continue
            conn.execute(
                "INSERT INTO gift_relation(traveler_cid,traveler_id,item_id,item_cid,item_name,"
                "polarity,category_name,rarity,icon,source_path,status,reject_reason)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    cid,
                    relation["traveler_id"],
                    relation["item_id"],
                    relation["item_cid"],
                    relation["item_name"],
                    relation["polarity"],
                    relation["category_name"],
                    relation["rarity"],
                    relation["icon"],
                    relation["source_path"],
                    relation["status"],
                    None,
                ),
            )
            add_internal_note(
                conn,
                subject="gift",
                code="gift_category",
                ref_source=SOURCE_XTLRWIKI,
                ref_key=relation["item_id"],
                detail={
                    "category_name": relation["category_name"],
                    "polarity": relation["polarity"],
                    "rarity": relation["rarity"],
                    "icon": relation["icon"],
                },
                content_id=cid,
                source_path=relation["source_path"],
            )

        for media in page.media:
            conn.execute(
                "INSERT OR REPLACE INTO media_ref(content_id,source_path,ordinal,entity_id,"
                "kind,group_label,locale,label,url,role,role_evidence,role_status,node_path,"
                "side,equivalent_text)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    cid,
                    media.source_path,
                    media.ordinal,
                    entity_id,
                    media.kind,
                    media.group_label,
                    media.locale,
                    media.label,
                    media.url,
                    media.role,
                    media.role_evidence,
                    media.role_status,
                    media.node_path,
                    media.side,
                    media.equivalent_text,
                ),
            )
            stats.media += 1
            stats.media_kind_counts[media.kind] = stats.media_kind_counts.get(media.kind, 0) + 1
            stats.media_role_counts[media.role] = stats.media_role_counts.get(media.role, 0) + 1

        for term in page.terms:
            conn.execute(
                "INSERT OR REPLACE INTO term(lookup_norm,lang,display_term,meaning_text,"
                "translation_text,content_id,source_path) VALUES(?,?,?,?,?,?,?)",
                (
                    _alias_norm(term.lookup_text),
                    term.lang,
                    term.display_term,
                    term.meaning_text,
                    term.translation_text,
                    cid,
                    term.source_path,
                ),
            )
            stats.terms += 1

        for chunk in page.chunks:
            conn.execute(
                "INSERT INTO chunk(content_id,source,source_path,scope,heading,block_kind,body,seg)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (
                    cid,
                    SOURCE_XTLRWIKI,
                    chunk.source_path,
                    "wiki",
                    chunk.heading,
                    chunk.block_kind,
                    chunk.body,
                    seg(chunk.body),
                ),
            )
            stats.chunks += 1

        for level in page.levels:
            stats.levels_seen = sorted(set(stats.levels_seen or []) | {level})

    if ambiguities:
        for item in ambiguities:
            conn.execute(
                "INSERT INTO identity_ambiguity(kind,alias_norm,entity_ids,detail,blocking,created_at)"
                " VALUES(?,?,?,?,1,NULL)",
                (item["kind"], item["alias_norm"], json.dumps(item["entity_ids"]), item["detail"]),
            )
        stats.identity_ambiguities = len(ambiguities)
        raise IdentityAmbiguityError(ambiguities)


@dataclass
class WikiBodyIssue:
    """清单登记了、但正文读不出来的页（缺文件 / 字节数与哈希不符）：阻断项。"""

    ns: int
    pageid: int
    body_path: str
    detail: str


@dataclass
class WikiSnapshotLoad:
    """一趟读出的 wiki 快照：已加载清单、按清单顺序解析的页与正文问题。"""

    snapshot: "what_wiki_collect.Snapshot"
    pages: List["ParsedWikiPage"]
    body_issues: List[WikiBodyIssue]


@dataclass
class WikiSnapshotFacts:
    """快照的共用对账事实：基于 manifest.json 声明与两族校验的全部结果。

    在线（`what_library`）与离线（`what_offline`）都从这同一份事实出发，各自映射成
    `_Stop` 或结构化报告；`issues` 来自 `what_source_policy.validate_wiki_snapshot`。
    """

    expected_namespaces: Tuple[int, ...]
    namespace_counts: Dict[int, int]
    unexpected_namespaces: List[int]
    missing_namespaces: List[int]
    declared_pages: Optional[int]
    page_count_mismatch: bool
    status_counts: Dict[str, int]
    not_ok: List["ParsedWikiPage"]
    removed: List[Dict[str, Any]]
    issues: List[what_source_policy.WikiIssue] = field(default_factory=list)
    source_policy: Optional[str] = None
    partial: Optional[bool] = None
    declared_namespaces: Tuple[int, ...] = ()


def _wiki_unreadable_page(record: "what_wiki_collect.PageRecord", detail: str) -> "ParsedWikiPage":
    """正文读不出来（缺文件 / 字节不符 / 坏 JSON）的占位页：状态记 `bad_json`，详情进 notes。"""
    import what_parse

    page = what_parse.ParsedWikiPage(
        namespace=record.ns,
        pageid=record.pageid,
        title=record.title,
        game_id="",
        name="",
        kind="",
        schema="",
        status=what_parse.STATUS_BAD_JSON,
        source_url="",
        raw_sha256=record.body_sha256,
        raw_json="",
        revid=record.revid,
        rev_timestamp=record.rev_timestamp,
    )
    page.notes.append(what_parse.Note("bad_json", "", detail))
    return page


def _is_safe_rel_body_path(body_path: str) -> bool:
    if not body_path or body_path.startswith("/") or body_path.startswith("\\"):
        return False
    normed = body_path.replace("\\", "/")
    if ":" in normed.split("/")[0]:
        return False
    return all(part not in ("", ".", "..") for part in normed.split("/"))


def load_wiki_snapshot(root: Path) -> WikiSnapshotLoad:
    """一趟读出 xtlrwiki 快照：清单（含 source/source_policy/partial/namespaces/totals）、逐页正文与解析状态。

    正文只读一遍：长度/哈希核对与 JSON 解析在同一次读取里完成（不再先做全量预扫）。
    缺文件、非法相对路径或与清单对不上的页进 `body_issues`（阻断项，不在读页阶段抛出）；
    字节合法而 JSON 坏（或结构不合格）的页留在 `pages` 里、各自带页级状态。
    """
    import what_parse
    import what_wiki_collect

    snapshot = what_wiki_collect.load_snapshot(root, verify=False)
    pages: List["ParsedWikiPage"] = []
    body_issues: List[WikiBodyIssue] = []
    for record in snapshot.pages:
        if not _is_safe_rel_body_path(record.body_path):
            body_issues.append(
                WikiBodyIssue(record.ns, record.pageid, record.body_path, f"非法正文路径: {record.body_path!r}")
            )
            pages.append(_wiki_unreadable_page(record, f"非法正文路径: {record.body_path}"))
            continue
        try:
            data = snapshot.read_bytes(record)
        except what_wiki_collect.SnapshotError as exc:
            body_issues.append(
                WikiBodyIssue(record.ns, record.pageid, record.body_path, str(exc))
            )
            pages.append(_wiki_unreadable_page(record, f"快照正文缺失: {record.body_path}"))
            continue
        if len(data) != record.body_bytes or hashlib.sha256(data).hexdigest() != record.body_sha256:
            body_issues.append(
                WikiBodyIssue(record.ns, record.pageid, record.body_path, "字节数与哈希不符")
            )
            pages.append(_wiki_unreadable_page(record, f"快照正文与清单不符: {record.body_path}"))
            continue
        try:
            text = data.decode("utf-8")
            doc = json.loads(text)
        except ValueError as exc:
            # 只收解码/解析边界的数据异常（坏 UTF-8、坏 JSON、超 Python 整数位数上限等）；
            # 解析器（`parse_wiki_page`）内部抛的异常照旧上抛，不在这里吞掉。
            pages.append(_wiki_unreadable_page(record, f"{type(exc).__name__}: {record.body_path}"))
            continue
        pages.append(
            what_parse.parse_wiki_page(
                doc,
                namespace=record.ns,
                pageid=record.pageid,
                title=record.title,
                revid=record.revid,
                rev_timestamp=record.rev_timestamp,
                raw_json=text,
            )
        )
    return WikiSnapshotLoad(snapshot=snapshot, pages=pages, body_issues=body_issues)


def load_wiki_pages_from_snapshot(root: Path) -> List["ParsedWikiPage"]:
    """从 P1 快照目录读出页面并解析（离线，零网络；生产建库前须再过 `validate_wiki_snapshot`）。"""
    return load_wiki_snapshot(root).pages


def audit_wiki_snapshot(
    load: WikiSnapshotLoad,
    *,
    expected_namespaces: Optional[Sequence[int]] = None,
) -> WikiSnapshotFacts:
    """从 `manifest.json` 与已解析页核对两族快照并运行 `what_source_policy.validate_wiki_snapshot`。

    不再仅从解析页反推命名空间集合：同时核对 `manifest.namespaces` 声明、`manifest.pages`
    记录与解析页集、`partial is False`、`source_policy`、`totals` 及逐页状态。
    """
    import what_parse

    expected = (
        tuple(sorted(expected_namespaces))
        if expected_namespaces is not None
        else tuple(sorted(what_source_policy.ACTIVE_WIKI_NAMESPACES))
    )
    issues = what_source_policy.validate_wiki_snapshot(load)

    namespace_counts: Dict[int, int] = {}
    status_counts: Dict[str, int] = {}
    not_ok: List["ParsedWikiPage"] = []
    for page in load.pages:
        namespace_counts[page.namespace] = namespace_counts.get(page.namespace, 0) + 1
        status_counts[page.status] = status_counts.get(page.status, 0) + 1
        if page.status != what_parse.STATUS_OK:
            not_ok.append(page)

    declared_ns_set: Set[int] = set()
    for row in load.snapshot.namespaces:
        if isinstance(row, dict):
            ns_val = row.get("ns")
            if isinstance(ns_val, int) and not isinstance(ns_val, bool):
                declared_ns_set.add(ns_val)
    manifest_ns_set: Set[int] = {rec.ns for rec in load.snapshot.pages}
    observed_ns = set(namespace_counts) | manifest_ns_set | declared_ns_set
    covered_ns = set(namespace_counts) & manifest_ns_set & declared_ns_set

    totals = load.snapshot.totals if isinstance(load.snapshot.totals, dict) else {}
    declared_pages = totals.get("pages")
    declared_pages_int = (
        declared_pages
        if isinstance(declared_pages, int) and not isinstance(declared_pages, bool)
        else None
    )
    page_count_mismatch = (
        declared_pages_int is None
        or declared_pages_int != len(load.pages)
        or declared_pages_int != len(load.snapshot.pages)
        or any(issue.code == what_source_policy.ERR_WIKI_PAGE_COUNT_MISMATCH for issue in issues)
    )
    removed = [
        item
        for row in load.snapshot.namespaces
        if isinstance(row, dict)
        for item in (row.get("removed") or [])
    ]
    return WikiSnapshotFacts(
        expected_namespaces=expected,
        namespace_counts=namespace_counts,
        unexpected_namespaces=sorted(observed_ns - set(expected)),
        missing_namespaces=sorted(set(expected) - covered_ns),
        declared_pages=declared_pages_int,
        page_count_mismatch=page_count_mismatch,
        status_counts=status_counts,
        not_ok=not_ok,
        removed=removed,
        issues=issues,
        source_policy=load.snapshot.source_policy,
        partial=load.snapshot.partial,
        declared_namespaces=tuple(sorted(declared_ns_set)),
    )


def _ensure_wiki_entity(
    conn: sqlite3.Connection,
    kind: str,
    canonical_name: str,
    content_id: int,
    stats: BuildStats,
) -> int:
    """wiki 自建实体（新来源也可单独入库，但不与 GameKee 同名实体自动绑定）。"""
    source_key = _wiki_entity_source_key(kind, content_id)
    cur = conn.execute(
        "INSERT OR IGNORE INTO entity(source_key,kind,canonical_name,content_id,entry_id,source_path)"
        " VALUES(?,?,?,?,?,?)",
        (source_key, kind, canonical_name, content_id, None, "/"),
    )
    if cur.rowcount:
        stats.entities += 1
        return int(cur.lastrowid)
    found = _lookup_entity_id(conn, source_key)
    if found is None:
        raise IdentityAmbiguityError(
            [
                {
                    "kind": kind,
                    "alias_norm": _alias_norm(canonical_name),
                    "entity_ids": [],
                    "detail": f"实体写入后不可读：{source_key}",
                }
            ]
        )
    return found


def _wiki_summary(page: "ParsedWikiPage") -> str:
    """摘要只取该页前若干条可展示事实的文本，不拼接内部类别/诊断字段。"""
    parts: List[str] = []
    for fact in page.facts[:3]:
        value = (fact.value_text or "").strip()
        if value:
            parts.append(value[:60])
    return "；".join(parts)


def _wiki_archive_sha256(page: "ParsedWikiPage") -> str:
    """归档原文哈希：与净化正文哈希不是同一个东西（计划 §5 的发布纪律）。"""
    return hashlib.sha256(page.raw_json.encode("utf-8")).hexdigest() if page.raw_json else ""


def _resolve_entity_for_table_name(
    conn: sqlite3.Connection,
    name: str,
    *,
    preferred_kinds: Tuple[str, ...],
) -> Optional[Tuple[int, Optional[int]]]:
    norm = _alias_norm(name)
    if not norm:
        return None
    placeholders = ",".join("?" for _ in preferred_kinds)
    rows = conn.execute(
        f"""
        SELECT DISTINCT e.entity_id, e.content_id, e.kind
        FROM alias a
        JOIN entity e ON e.entity_id = a.entity_id
        WHERE a.alias_norm = ? AND e.kind IN ({placeholders})
        ORDER BY CASE e.kind WHEN 'traveler' THEN 0 WHEN 'npc' THEN 1 WHEN 'sigil' THEN 2 ELSE 3 END,
                 e.entity_id
        """,
        (norm, *preferred_kinds),
    ).fetchall()
    if len(rows) == 1:
        return int(rows[0]["entity_id"]), (int(rows[0]["content_id"]) if rows[0]["content_id"] is not None else None)
    # 存在多候选时若仅有一个与 canonical_name 精确归一化匹配且为首选 kind，才选之
    exact = [r for r in rows if _alias_norm(r["canonical_name"] if "canonical_name" in r.keys() else "") == norm]
    if len(exact) == 1:
        return int(exact[0]["entity_id"]), (int(exact[0]["content_id"]) if exact[0]["content_id"] is not None else None)
    if rows:
        return int(rows[0]["entity_id"]), (int(rows[0]["content_id"]) if rows[0]["content_id"] is not None else None)
    return None


def _project_cv_records(
    conn: sqlite3.Connection, cv_records: Sequence[Tuple[int, Any]]
) -> int:
    inserted = 0
    for source_cid, cv in cv_records:
        hit = _resolve_entity_for_table_name(conn, cv.role_name, preferred_kinds=("traveler", "npc"))
        if hit is None:
            continue
        eid, _ = hit
        for fkey, val in (("cv.zh", cv.cv_zh), ("cv.ja", cv.cv_ja)):
            if not val:
                continue
            existing = conn.execute(
                "SELECT fact_id FROM fact WHERE entity_id=? AND field_key=? AND qualifier='' AND ordinal=1",
                (eid, fkey),
            ).fetchone()
            if existing is not None:
                continue
            cur = conn.execute(
                "INSERT INTO fact(entity_id,field_key,qualifier,ordinal,content_id,source,source_path,"
                "value_text,extra_json) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    eid,
                    fkey,
                    "",
                    1,
                    source_cid,
                    SOURCE_GAMEKEE,
                    cv.source_path,
                    val,
                    json.dumps({"role_name": cv.role_name, "source_table": source_cid}, ensure_ascii=False),
                ),
            )
            conn.execute(
                "INSERT INTO source_evidence(fact_id,source,content_id,source_path,ordinal,"
                "is_primary,revid,revoked,note) VALUES(?,?,?,?,?,?,?,?,?)",
                (int(cur.lastrowid), SOURCE_GAMEKEE, source_cid, cv.source_path, 0, 1, None, 0, None),
            )
            inserted += 1
    return inserted


def _project_pool_pairs(
    conn: sqlite3.Connection, pool_records: Sequence[Tuple[int, Any]]
) -> int:
    inserted = 0
    for source_cid, pp in pool_records:
        ch = _resolve_entity_for_table_name(conn, pp.character_name, preferred_kinds=("traveler", "npc"))
        sg = _resolve_entity_for_table_name(conn, pp.sigil_name, preferred_kinds=("sigil",))
        conn.execute(
            "INSERT INTO pool_pair(character_name,sigil_name,raw_period,start_date,end_date,"
            "is_rerun,source_cid,source_path,section_label,character_cid,sigil_cid)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                pp.character_name,
                pp.sigil_name,
                pp.raw_period,
                pp.start_date,
                pp.end_date,
                1 if pp.is_rerun else 0,
                source_cid,
                pp.source_path,
                pp.section_label,
                ch[1] if ch else None,
                sg[1] if sg else None,
            ),
        )
        inserted += 1
    return inserted


def _project_art_catalog(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        """
        SELECT entity_id, content_id, role, COALESCE(group_label, '默认') AS grp, url
        FROM media_ref
        WHERE entity_id IS NOT NULL AND role = 'character_art'
        ORDER BY entity_id, content_id, rowid
        """
    ).fetchall()
    grouped: Dict[Tuple[int, int], Dict[str, Set[str]]] = {}
    all_urls: Dict[Tuple[int, int], Set[str]] = {}
    for r in rows:
        key = (int(r["entity_id"]), int(r["content_id"]))
        gdict = grouped.setdefault(key, {})
        gdict.setdefault(r["grp"], set()).add(r["url"])
        all_urls.setdefault(key, set()).add(r["url"])

    inserted = 0
    for (eid, cid), gdict in grouped.items():
        total = len(all_urls[(eid, cid)])
        for order_idx, (grp, urls) in enumerate(gdict.items()):
            conn.execute(
                "INSERT OR REPLACE INTO art_catalog("
                "entity_id,content_id,role,group_label,group_order,image_count,total_unique_images"
                ") VALUES(?,?,?,?,?,?,?)",
                (eid, cid, "character_art", grp, order_idx, len(urls), total),
            )
            inserted += 1
    return inserted


def _alias_candidates_v2(art: "ParsedArticle", extra_aliases: Sequence[str] = ()) -> Iterable[Tuple[str, str, str]]:
    """别名候选：保留原名、标题、去 `#N ` 前缀与额外合入别名。"""
    seen: Set[Tuple[str, str]] = set()

    def emit(name: Optional[str], origin: str, scope: str = "global") -> Optional[Tuple[str, str, str]]:
        if not name or not str(name).strip():
            return None
        s = str(name).strip()
        key = (_alias_norm(s), scope)
        if not key[0] or key in seen:
            return None
        seen.add(key)
        return (s, origin, scope)

    for candidate in (
        (art.entity_name, "canonical"),
        (art.title, "title"),
        (art.title_alt, "page_title"),
    ):
        item = emit(candidate[0], candidate[1])
        if item:
            yield item
        bare = what_cards.strip_number_prefix(candidate[0] or "")
        item_bare = emit(bare, f"{candidate[1]}_noprefix")
        if item_bare:
            yield item_bare

    for extra in extra_aliases:
        item = emit(extra, "merged_alias")
        if item:
            yield item


def write_meta(conn: sqlite3.Connection, meta: Dict[str, Any]) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
        [(str(k), json.dumps(v, ensure_ascii=False)) for k, v in meta.items()],
    )


def read_meta(conn: sqlite3.Connection) -> Dict[str, Any]:
    return {row["key"]: json.loads(row["value"]) for row in conn.execute("SELECT key,value FROM meta")}


def build_from_articles(
    path: Any,
    articles: Sequence["ParsedArticle"],
    *,
    entries: Optional[Sequence[Any]] = None,
    meta: Optional[Dict[str, Any]] = None,
    cdks: Optional[Sequence[Dict[str, Any]]] = None,
    home_items: Optional[Sequence[Dict[str, Any]]] = None,
    discovery_sources: Optional[Dict[int, str]] = None,
    trad_notice_cids: Optional[Iterable[int]] = None,
    connections: Optional[Dict[str, Any]] = None,
    last_checked_at: Optional[str] = None,
    wiki_pages: Optional[Sequence["ParsedWikiPage"]] = None,
) -> BuildStats:
    """建库到 `path`（必须是新文件）：目标已存在就报错，**任何情况下都不删既有的库**。

    `wiki_pages` 传入 xtlrwiki 三族解析结果时启用两源合库；不传就只有 GameKee。
    身份歧义（`IdentityAmbiguityError`）与礼物关联失败（`GiftLinkError`）会让整个
    建库失败并删除本次半成品，绝不留下部分数据。
    """
    from pathlib import Path as _Path

    wiki_seq = list(wiki_pages or ())
    _validate_write_boundary(articles, wiki_seq)

    target = _Path(path)
    if target.exists():
        raise FileExistsError(f"目标库已存在，未覆盖：{target}")
    target.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(target))
    conn.row_factory = sqlite3.Row
    try:
        create_schema(conn)
        with conn:
            stats = insert_articles(
                conn,
                articles,
                entries=entries,
                cdks=cdks,
                home_items=home_items,
                discovery_sources=discovery_sources,
                trad_notice_cids=trad_notice_cids,
                connections=connections,
                last_checked_at=last_checked_at,
                wiki_pages=wiki_seq,
            )
            effective_meta = dict(meta or {})
            effective_meta.setdefault("source_policy", what_source_policy.SOURCE_POLICY)
            effective_meta.setdefault(
                "source_mode",
                what_source_policy.SOURCE_MODE_DUAL
                if wiki_seq
                else what_source_policy.SOURCE_MODE_GAMEKEE_ONLY,
            )
            write_meta(conn, effective_meta)
        conn.execute("INSERT INTO chunk_fts(chunk_fts) VALUES('optimize')")
        conn.execute("INSERT INTO rag_fts(rag_fts) VALUES('optimize')")
        conn.commit()
        return stats
    except Exception:
        conn.close()
        for suffix in ("", "-journal", "-wal", "-shm"):
            leftover = _Path(str(target) + suffix)
            if leftover.exists():
                leftover.unlink()
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass


def db_summary(conn: sqlite3.Connection) -> Dict[str, Any]:
    def scalar(sql: str, args: Sequence[Any] = ()) -> Any:
        row = conn.execute(sql, args).fetchone()
        return row[0] if row else None

    return {
        "articles": scalar("SELECT COUNT(*) FROM article"),
        "entities": scalar("SELECT COUNT(*) FROM entity"),
        "aliases": scalar("SELECT COUNT(*) FROM alias"),
        "facts": scalar("SELECT COUNT(*) FROM fact"),
        "media": scalar("SELECT COUNT(*) FROM media_ref"),
        "terms": scalar("SELECT COUNT(*) FROM term"),
        "chunks": scalar("SELECT COUNT(*) FROM chunk"),
        "entries": scalar("SELECT COUNT(*) FROM entry"),
        "links": scalar("SELECT COUNT(*) FROM link_ref"),
        "pool_pairs": scalar("SELECT COUNT(*) FROM pool_pair"),
        "cdks": scalar("SELECT COUNT(*) FROM cdk_entry"),
        "home_items": scalar("SELECT COUNT(*) FROM wiki_home_item"),
        "art_catalogs": scalar("SELECT COUNT(*) FROM art_catalog"),
        "rag_docs": scalar("SELECT COUNT(*) FROM rag_doc"),
        "rag_chunks": scalar("SELECT COUNT(*) FROM rag_chunk"),
        "source_evidence": scalar("SELECT COUNT(*) FROM source_evidence"),
        "source_conflicts": scalar("SELECT COUNT(*) FROM source_conflict"),
        "internal_notes": scalar("SELECT COUNT(*) FROM internal_note"),
        "gift_relations": scalar("SELECT COUNT(*) FROM gift_relation"),
        "identity_ambiguities": scalar("SELECT COUNT(*) FROM identity_ambiguity"),
        "by_source": {
            row["source"]: row["n"]
            for row in conn.execute("SELECT source, COUNT(*) AS n FROM article GROUP BY source")
        },
        "facts_by_source": {
            row["source"]: row["n"]
            for row in conn.execute("SELECT source, COUNT(*) AS n FROM fact GROUP BY source")
        },
        "by_status": {
            row["availability"]: row["n"]
            for row in conn.execute(
                "SELECT availability, COUNT(*) AS n FROM article GROUP BY availability"
            )
        },
        "by_doc_role": {
            row["doc_role"]: row["n"]
            for row in conn.execute(
                "SELECT doc_role, COUNT(*) AS n FROM article GROUP BY doc_role"
            )
        },
        "by_schema": {
            row["schema"]: row["n"]
            for row in conn.execute(
                "SELECT schema, COUNT(*) AS n FROM article GROUP BY schema"
            )
        },
        "media_by_kind": {
            row["kind"]: row["n"]
            for row in conn.execute("SELECT kind, COUNT(*) AS n FROM media_ref GROUP BY kind")
        },
        "media_by_role": {
            row["role"]: row["n"]
            for row in conn.execute("SELECT role, COUNT(*) AS n FROM media_ref GROUP BY role")
        },
        "user_version": scalar("PRAGMA user_version"),
        "journal_mode": scalar("PRAGMA journal_mode"),
    }
