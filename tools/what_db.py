# -*- coding: utf-8 -*-
"""stellasora_what 离线资料库：SQLite v2 + FTS5 + 知识卡片投影与隔离 jieba 索引。

约束：
1. **双写检索保持对称**：`chunk_fts` 仍使用 `seg()` 对称逐字索引（兼容既有结构检索与
   回读探针）；`rag_fts` 使用写入与查询共享同一 `jieba_vocab` 词典的隔离 `jieba.Tokenizer`。
2. **备库单写**：`PRAGMA journal_mode=DELETE`，避开 SQLite 3.50.4 的 WAL-reset 缺陷；
   始终建在新 staging 文件，严禁就地 ALTER 已发布旧代。
3. **展示与复核从原文取**：`rag_chunk.body` / `chunk.body` 仅作原文展示，不从 `seg` 逆变换。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
import json
import re
import sqlite3
import unicodedata

import what_cards

if TYPE_CHECKING:
    from what_parse import ParsedArticle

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


SCHEMA_VERSION = 2

SCHEMA_SQL = """
PRAGMA journal_mode = DELETE;
PRAGMA user_version = 2;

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
CREATE INDEX article_status ON article(availability);
CREATE INDEX article_category ON article(category);
CREATE INDEX article_doc_role ON article(doc_role);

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
CREATE INDEX fact_lookup ON fact(entity_id, field_key, qualifier);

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
  source_path TEXT NOT NULL,
  scope      TEXT NOT NULL,
  heading    TEXT NOT NULL,
  block_kind TEXT NOT NULL,
  body       TEXT NOT NULL,
  seg        TEXT NOT NULL
);
CREATE INDEX chunk_scope ON chunk(scope, content_id);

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
  source_url   TEXT NOT NULL,
  visibility   TEXT NOT NULL DEFAULT 'active'
);
CREATE INDEX rag_doc_kind ON rag_doc(doc_kind);
CREATE INDEX rag_doc_cid ON rag_doc(content_id);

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
CREATE INDEX rag_chunk_doc ON rag_chunk(doc_id);
CREATE INDEX rag_chunk_hash ON rag_chunk(chunk_hash);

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
            "status_counts": self.status_counts or {},
            "schema_counts": self.schema_counts or {},
            "media_kind_counts": self.media_kind_counts or {},
            "media_role_counts": self.media_role_counts or {},
            "levels_seen": self.levels_seen or [],
        }


def _alias_norm(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or ""))).casefold()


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
) -> BuildStats:
    """把 `ParsedArticle` 序列及辅助源写入 v2 资料库，并生成高信噪比知识卡。"""
    conn_cfg = connections if connections is not None else what_cards.load_connections()
    trad_cids_set: Set[int] = {int(x) for x in (trad_notice_cids or ())}
    disc_map: Dict[int, str] = {int(k): str(v) for k, v in (discovery_sources or {}).items()}

    stats = BuildStats(
        status_counts={},
        schema_counts={},
        media_kind_counts={},
        media_role_counts={},
        levels_seen=[],
    )
    seen_levels: Set[int] = set()
    indexed_cids: Set[int] = {int(a.content_id) for a in articles}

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
              content_id,title,title_alt,title_alt_source,summary,list_entry_id,type,
              category,tree_path,list_updated_at,detail_updated_at,word_count,image_num,
              availability,schema,source_url,entity_kind,entity_name,entity_name_src,
              stat_labels_json,notes_json,blocks_json,raw_sha256,raw_gzip,
              doc_role,discovery_source,last_checked_at,server_id
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                cid,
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
                art.raw_gzip,
                doc_role,
                disc_map.get(cid, "manifest"),
                last_checked_at,
                "133" if cid in trad_cids_set else None,
            ),
        )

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
            existing_fact = conn.execute(
                "SELECT content_id, value_text, extra_json FROM fact "
                "WHERE entity_id=? AND field_key=? AND qualifier=? AND ordinal=?",
                (entity_id, fact.field_key, fact.qualifier, fact.ordinal),
            ).fetchone()
            if existing_fact is not None:
                if existing_fact["value_text"] == fact.value_text:
                    # 相同值只追加备用出处，不产生重复条
                    try:
                        ex = json.loads(existing_fact["extra_json"]) if existing_fact["extra_json"] else {}
                    except (json.JSONDecodeError, TypeError):
                        ex = {}
                    alts = ex.get("alt_sources") or []
                    alts.append({"content_id": cid, "source_path": fact.source_path})
                    ex["alt_sources"] = alts
                    conn.execute(
                        "UPDATE fact SET extra_json=? WHERE entity_id=? AND field_key=? AND qualifier=? AND ordinal=?",
                        (json.dumps(ex, ensure_ascii=False), entity_id, fact.field_key, fact.qualifier, fact.ordinal),
                    )
                    continue
                # 若同实体不同来源冲突，显式写冲突项而不是悄悄覆盖
                extra_conflict = dict(fact.extra or {})
                extra_conflict["conflict_with_cid"] = existing_fact["content_id"]
                max_ord = conn.execute(
                    "SELECT MAX(ordinal) FROM fact WHERE entity_id=? AND field_key=? AND qualifier=?",
                    (entity_id, fact.field_key, fact.qualifier),
                ).fetchone()[0]
                next_ord = int(max_ord or fact.ordinal) + 1
                conn.execute(
                    "INSERT INTO fact(entity_id,field_key,qualifier,ordinal,content_id,source_path,value_text,extra_json) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (
                        entity_id,
                        fact.field_key,
                        fact.qualifier,
                        next_ord,
                        cid,
                        fact.source_path,
                        fact.value_text,
                        json.dumps(extra_conflict, ensure_ascii=False),
                    ),
                )
                stats.facts += 1
                continue

            conn.execute(
                "INSERT INTO fact(entity_id,field_key,qualifier,ordinal,"
                "content_id,source_path,value_text,extra_json) VALUES(?,?,?,?,?,?,?,?)",
                (
                    entity_id,
                    fact.field_key,
                    fact.qualifier,
                    fact.ordinal,
                    cid,
                    fact.source_path,
                    fact.value_text,
                    json.dumps(fact.extra, ensure_ascii=False) if fact.extra else None,
                ),
            )
            stats.facts += 1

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
                "INSERT INTO chunk(content_id,source_path,scope,heading,block_kind,body,seg)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    cid,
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

    # 3. 写入默认角色别名规则（例如魔王/魔王酱 → 715262，男魔王/魔王君 → 715266）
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
    return stats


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
                "SELECT 1 FROM fact WHERE entity_id=? AND field_key=? AND qualifier='' AND ordinal=1",
                (eid, fkey),
            ).fetchone()
            if existing is not None:
                continue
            conn.execute(
                "INSERT INTO fact(entity_id,field_key,qualifier,ordinal,content_id,source_path,value_text,extra_json)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (
                    eid,
                    fkey,
                    "",
                    1,
                    source_cid,
                    cv.source_path,
                    val,
                    json.dumps({"role_name": cv.role_name, "source_table": source_cid}, ensure_ascii=False),
                ),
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
) -> BuildStats:
    """建库到 `path`（必须是新文件）：目标已存在就报错，**任何情况下都不删既有的库**。"""
    from pathlib import Path as _Path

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
            )
            write_meta(conn, meta or {})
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
