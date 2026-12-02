# -*- coding: utf-8 -*-
"""stellasora_what 知识连接配置加载、隔离 jieba 分词与知识卡片投影。

职责边界：
- 纯标准库 + jieba（仅在构建/查询隔离词典实例时按需导入，不改全局 jieba.dt）；
- 零网络、零宿主依赖；
- 把分散在目录树、卡池表（712509）、CV 表（727328）、立绘分组（media_ref）、
  链接（link_ref）与清洗后正文合并成高信噪比 `rag_doc` / `rag_chunk` 卡片，
  同时确保队伍码、社区水贴、繁中重复公告、普通语音噪声不污染主检索池。
"""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
import hashlib
import json
import re
import sqlite3
import threading
import unicodedata

_DEFAULT_CONNECTIONS_PATH = (
    Path(__file__).resolve().parent.parent / "assets" / "what_connections.json"
)

_NUMBER_PREFIX_RE = re.compile(r"^[#＃]\s*\d+\s*[\.、:：\-\s]*")
_TOKEN_SPLIT_RE = re.compile(r"[0-9A-Za-z\u4e00-\u9fff\u3040-\u30ff]+")
_MERGED_CHUNK_MIN = 320
_MERGED_CHUNK_MAX = 500

# 连接配置按 (规范化路径, mtime_ns, size) 缓存：同一代内每次检索都不必重读盘 + json.loads。
# 返回值是共享只读对象，调用方一律只读消费，不得原地修改。
_CONNECTIONS_CACHE_MAX = 4
_CONNECTIONS_CACHE_LOCK = threading.Lock()
_CONNECTIONS_CACHE: "OrderedDict[Tuple[str, int, int], Dict[str, Any]]" = OrderedDict()


def norm_key(text: Optional[str]) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", "" if text is None else str(text))).casefold()


def strip_number_prefix(text: Optional[str]) -> str:
    """剥除 `#1 魔王酱的黄金周` 开头编号前缀，用于派生无前缀别名。"""
    s = ("" if text is None else str(text)).strip()
    stripped = _NUMBER_PREFIX_RE.sub("", s).strip()
    return stripped if stripped and stripped != s else ""


def load_connections(path: Optional[Path] = None) -> Dict[str, Any]:
    """读取连接配置（线程安全有界缓存，按路径 + mtime_ns + size 失效）。"""
    target = Path(path) if path is not None else _DEFAULT_CONNECTIONS_PATH
    stat = target.stat()
    key = (str(target.resolve()), int(stat.st_mtime_ns), int(stat.st_size))
    with _CONNECTIONS_CACHE_LOCK:
        cached = _CONNECTIONS_CACHE.get(key)
        if cached is not None:
            _CONNECTIONS_CACHE.move_to_end(key)
            return cached
    raw = target.read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("special_pages"), dict):
        raise ValueError(f"what_connections.json 格式非法: {target}")
    with _CONNECTIONS_CACHE_LOCK:
        _CONNECTIONS_CACHE[key] = data
        _CONNECTIONS_CACHE.move_to_end(key)
        while len(_CONNECTIONS_CACHE) > _CONNECTIONS_CACHE_MAX:
            _CONNECTIONS_CACHE.popitem(last=False)
    return data


def clear_connections_cache() -> None:
    """清空连接配置缓存（配置文件被外部改写但 mtime/size 未变时的显式失效入口）。"""
    with _CONNECTIONS_CACHE_LOCK:
        _CONNECTIONS_CACHE.clear()


def chunk_hash_of(embed_text: str, *, source: str = "gamekee") -> str:
    """召回块身份哈希。

    `source` 参与哈希是为了让「同一段正文在两个来源各出现一次」不互相顶掉：
    心钥合集与道具风味文本重合时，两条候选块的 `embed_text` 完全相同，只有来源不同，
    发布侧按它的值只保留一条通用召回卡（见 `_dedupe_by_hash_source`）。
    """
    return hashlib.sha256(f"{source}\x00{embed_text}".encode("utf-8")).hexdigest()


def body_hash_of(body: str) -> str:
    """正文（不含标题与来源）哈希：跨源同文的判据，与展示用的 embed_text 无关。"""
    return hashlib.sha256(_norm_body_for_dedupe(body).encode("utf-8")).hexdigest()


def _norm_body_for_dedupe(body: str) -> str:
    """去重前的正文归一：NFKC + 折叠空白 + 去首尾。换行与全半角差异不算不同文本。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(body or "")))


# ---------------------------------------------------------------- 隔离 jieba 分词


def build_jieba_vocab(
    conn: sqlite3.Connection, connections: Dict[str, Any]
) -> List[Tuple[str, int]]:
    """从本代已写入的实体、别名、技能、术语与连接表抽取游戏专有名词词典。"""
    words: Dict[str, int] = {}

    def add_word(term: Optional[str], freq: int = 3000) -> None:
        if not term:
            return
        t = re.sub(r"\s+", "", str(term)).strip()
        if len(t) < 2 or len(t) > 24:
            return
        if not re.search(r"[\u4e00-\u9fffA-Za-z]", t):
            return
        if freq > words.get(t, 0):
            words[t] = freq

    for row in conn.execute("SELECT canonical_name, kind FROM entity"):
        add_word(row["canonical_name"], 5000)
        bare = strip_number_prefix(row["canonical_name"])
        if bare:
            add_word(bare, 4500)
        # 去掉括号形态后缀如「尘沙(源初)」→「尘沙」
        base = re.split(r"[（(·]", row["canonical_name"], maxsplit=1)[0].strip()
        add_word(base, 4500)

    for row in conn.execute("SELECT title FROM article WHERE title != ''"):
        title = row["title"]
        if len(title) <= 18:
            add_word(title, 3500)
        bare = strip_number_prefix(title)
        if bare and len(bare) <= 18:
            add_word(bare, 3500)

    for row in conn.execute("SELECT display_term FROM term"):
        add_word(row["display_term"], 3000)

    for row in conn.execute("SELECT extra_json FROM fact WHERE extra_json IS NOT NULL"):
        try:
            extra = json.loads(row["extra_json"])
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(extra, dict) and extra.get("name"):
            add_word(str(extra["name"]), 3500)

    for row in conn.execute("SELECT character_name, sigil_name FROM pool_pair"):
        add_word(row["character_name"], 4500)
        add_word(row["sigil_name"], 4500)

    for item in connections.get("concept_glossary") or []:
        if isinstance(item, dict):
            add_word(item.get("alias"), 4000)
            add_word(item.get("canonical"), 4000)
    for topic in connections.get("topic_collections") or []:
        if isinstance(topic, dict):
            for trig in topic.get("triggers") or []:
                add_word(trig, 4000)
    for merge in connections.get("entity_merges") or []:
        if isinstance(merge, dict):
            for a in merge.get("aliases") or []:
                add_word(a, 5000)
    for role_cfg in (connections.get("default_role_targets") or {}).values():
        if isinstance(role_cfg, dict):
            for a in role_cfg.get("aliases") or []:
                add_word(a, 5000)

    return sorted(words.items(), key=lambda item: (-item[1], item[0]))


_BASE_JIEBA_LOCK = threading.Lock()
_BASE_JIEBA_STATE: Optional[Tuple[Dict[str, int], int]] = None


def create_jieba_tokenizer(vocab: Sequence[Tuple[str, int]]) -> Any:
    """构造隔离的 jieba.Tokenizer 实例，绝不修改全局 `jieba.dt`。"""
    global _BASE_JIEBA_STATE
    import jieba  # 延迟导入：缺失时显式暴露 ImportError

    with _BASE_JIEBA_LOCK:
        if _BASE_JIEBA_STATE is None:
            base = jieba.Tokenizer()
            base.initialize()
            _BASE_JIEBA_STATE = (base.FREQ, base.total)
        base_freq, base_total = _BASE_JIEBA_STATE

    tok = jieba.Tokenizer()
    tok.FREQ = base_freq.copy()
    tok.total = base_total
    tok.initialized = True
    for word, freq in vocab:
        tok.add_word(word, freq=int(freq))
    return tok


def tokenize_for_fts(tokenizer: Any, text: str, *, search_mode: bool = True) -> str:
    """用隔离 Tokenizer 切分用于 FTS5 写入与查询的空格分隔 token 串。"""
    normed = unicodedata.normalize("NFKC", str(text or "")).strip()
    if not normed:
        return ""
    raw_tokens = tokenizer.lcut_for_search(normed) if search_mode else tokenizer.lcut(normed)
    tokens: List[str] = []
    seen_pos_tokens: Set[str] = set()
    for tok in raw_tokens:
        for piece in _TOKEN_SPLIT_RE.findall(tok.casefold()):
            if not piece:
                continue
            tokens.append(piece)
            seen_pos_tokens.add(piece)
    # 补充整串紧凑英文/数字词（如 BVID、704646、LEAFIA）防止被切碎丢失
    for piece in _TOKEN_SPLIT_RE.findall(normed.casefold()):
        if len(piece) >= 2 and re.fullmatch(r"[0-9a-z]+", piece) and piece not in seen_pos_tokens:
            tokens.append(piece)
    return " ".join(tokens)


# ---------------------------------------------------------------- 知识卡片投影


def _build_embed_text(title: str, heading: str, body: str) -> str:
    head = f"{title} > {heading}" if heading and heading != title else title
    return f"[{head}]\n{body}" if head else body


def _merge_article_chunks(
    rows: Sequence[sqlite3.Row],
) -> List[Tuple[str, str, str]]:
    """按 heading_path 合并相邻短段落至 320–500 字，消除相邻重复，保留 JSON Pointer 列表。"""
    merged: List[Tuple[str, str, str]] = []
    cur_heading: Optional[str] = None
    cur_parts: List[str] = []
    cur_paths: List[str] = []
    last_norm: str = ""

    def flush() -> None:
        nonlocal cur_parts, cur_paths
        if cur_parts:
            body = "\n".join(cur_parts).strip()
            if body:
                merged.append(
                    (
                        cur_heading or "",
                        body,
                        json.dumps(cur_paths, ensure_ascii=False),
                    )
                )
        cur_parts = []
        cur_paths = []

    for row in rows:
        block_kind = row["block_kind"]
        if block_kind in ("voice-text", "audio-group-title", "audio-meta", "nav-title"):
            continue
        body = (row["body"] or "").strip()
        if not body or body == "暂无":
            continue
        heading = (row["heading"] or "").strip()
        # 跳过纯标题复读（如 heading="主位效果" 时单独一行 "主位效果"）
        if block_kind in ("header1", "header2", "header3") and body == heading:
            continue
        n = norm_key(body)
        if n and n == last_norm:
            continue
        last_norm = n

        if cur_heading is None:
            cur_heading = heading
        elif heading != cur_heading:
            flush()
            cur_heading = heading

        cur_len = sum(len(p) + 1 for p in cur_parts)
        if cur_parts and cur_len + len(body) > _MERGED_CHUNK_MAX:
            flush()
            cur_heading = heading

        cur_parts.append(body)
        cur_paths.append(row["source_path"])
        if sum(len(p) + 1 for p in cur_parts) >= _MERGED_CHUNK_MIN and block_kind == "skill-more-info":
            flush()

    flush()
    return merged


def project_rag_documents(
    conn: sqlite3.Connection,
    connections: Dict[str, Any],
    tokenizer: Any,
) -> Tuple[int, int]:
    """从已写入的 SQLite 结构表生成 `rag_doc`、`rag_chunk` 与 `rag_fts`。返回 `(docs, chunks)`。

    数值题走 `fact`，这里只做文本定位：块按有意义的单位聚合，绝不把每个等级单独做成向量。
    跨源同文（心钥文本 ↔ 道具风味文本）只保留一条**通用**召回卡，但两个入口的实体/文档
    都保留，因此「按旅人查」与「按道具查」仍各自可用。
    """
    docs_count = 0
    chunks_count = 0
    # body_hash → 已写入的 (doc_kind, chunk_id)：用于跨源同文只召回一次
    body_owner: Dict[str, Tuple[str, int]] = {}

    def insert_doc(
        *,
        doc_key: str,
        doc_kind: str,
        title: str,
        aliases_list: Sequence[str],
        tree_path: str,
        summary: str,
        source_url: str,
        chunks: Sequence[Tuple[str, str, str]],
        entity_id: Optional[int] = None,
        content_id: Optional[int] = None,
        entry_id: Optional[int] = None,
        source: str = "gamekee",
        dedupe_scope: str = "general",
    ) -> None:
        nonlocal docs_count, chunks_count
        if not chunks:
            return
        aliases_text = " | ".join(dict.fromkeys(a.strip() for a in aliases_list if a and a.strip()))
        cur = conn.execute(
            """
            INSERT INTO rag_doc(
              doc_key,doc_kind,entity_id,content_id,entry_id,
              title,aliases_text,tree_path,summary,source,source_url,visibility
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                doc_key,
                doc_kind,
                entity_id,
                content_id,
                entry_id,
                title,
                aliases_text,
                tree_path,
                summary,
                source,
                source_url,
                "active",
            ),
        )
        doc_id = cur.lastrowid
        docs_count += 1

        title_seg = tokenize_for_fts(tokenizer, title)
        aliases_seg = tokenize_for_fts(tokenizer, aliases_text)
        tree_seg = tokenize_for_fts(tokenizer, tree_path)
        summary_seg = tokenize_for_fts(tokenizer, summary)

        for heading_path, body, paths_json in chunks:
            embed_text = _build_embed_text(title, heading_path, body)
            chash = chunk_hash_of(embed_text, source=source)
            # 同一段正文只留一份召回卡（心钥文本 ↔ 道具风味文本重合时按此裁决）：
            # 先投影的池占据所有权，后到的池遇到同一段正文就跳过该块。
            # 心钥池由查询侧 `allow_heart_key` 单独开闸，只服务「按旅人查心钥」入口；
            # 它不登记所有权，因此不会反过来把通用池里的道具条目挤掉。
            body_hash = body_hash_of(body)
            if body_hash in body_owner:
                continue
            seg_toks = tokenize_for_fts(tokenizer, f"{heading_path} {body}")
            ccur = conn.execute(
                """
                INSERT INTO rag_chunk(
                  doc_id,content_id,source,source_paths_json,heading_path,body,seg_tokens,chunk_hash,embed_text
                ) VALUES(?,?,?,?,?,?,?,?,?)
                """,
                (
                    doc_id,
                    content_id,
                    source,
                    paths_json,
                    heading_path,
                    body,
                    seg_toks,
                    chash,
                    embed_text,
                ),
            )
            cid_row = ccur.lastrowid
            if dedupe_scope == "general":
                body_owner[body_hash] = (doc_kind, int(cid_row))
            conn.execute(
                """
                INSERT INTO rag_fts(chunk_id,title_seg,aliases_seg,tree_seg,summary_seg,body_seg)
                VALUES(?,?,?,?,?,?)
                """,
                (cid_row, title_seg, aliases_seg, tree_seg, summary_seg, seg_toks),
            )
            chunks_count += 1

    # 预处理关联索引：aliases by entity_id、links by content_id、pool_pairs、art_catalog
    aliases_by_eid: Dict[int, List[str]] = {}
    for r in conn.execute("SELECT entity_id, alias_raw, alias_norm FROM alias"):
        aliases_by_eid.setdefault(int(r["entity_id"]), []).append(r["alias_raw"] or r["alias_norm"])

    links_by_cid: Dict[int, List[sqlite3.Row]] = {}
    for r in conn.execute("SELECT * FROM link_ref ORDER BY link_id"):
        links_by_cid.setdefault(int(r["content_id"]), []).append(r)

    pool_by_char_cid: Dict[int, List[sqlite3.Row]] = {}
    pool_by_sigil_cid: Dict[int, List[sqlite3.Row]] = {}
    for r in conn.execute("SELECT * FROM pool_pair ORDER BY pair_id"):
        if r["character_cid"] is not None:
            pool_by_char_cid.setdefault(int(r["character_cid"]), []).append(r)
        if r["sigil_cid"] is not None:
            pool_by_sigil_cid.setdefault(int(r["sigil_cid"]), []).append(r)

    npc_to_traveler: Dict[int, int] = {}
    traveler_to_npc: Dict[int, int] = {}
    for rel in connections.get("npc_traveler_links") or []:
        if isinstance(rel, dict) and rel.get("npc_content_id") and rel.get("traveler_content_id"):
            npc_cid = int(rel["npc_content_id"])
            tr_cid = int(rel["traveler_content_id"])
            npc_to_traveler[npc_cid] = tr_cid
            traveler_to_npc[tr_cid] = npc_cid

    # 1. 旅人 & NPC 结构化档案卡（串联生日/所属/武器/CV/配套秘纹专武/1~5天赋）
    for ent in conn.execute(
        """
        SELECT e.entity_id, e.kind, e.canonical_name, e.content_id,
               a.tree_path, a.source_url, a.title
        FROM entity e
        JOIN article a ON a.content_id = e.content_id
        WHERE e.kind IN ('traveler', 'npc') AND e.content_id IS NOT NULL
        ORDER BY e.entity_id
        """
    ):
        eid = int(ent["entity_id"])
        cid = int(ent["content_id"])
        name = ent["canonical_name"]
        ent_aliases = list(aliases_by_eid.get(eid, []))

        facts = conn.execute(
            "SELECT field_key, qualifier, ordinal, value_text, extra_json, content_id, source_path"
            " FROM fact WHERE entity_id=? ORDER BY field_key, ordinal",
            (eid,),
        ).fetchall()

        profile_lines: List[str] = []
        cv_lines: List[str] = []
        talent_lines: List[str] = []
        stat_90_lines: List[str] = []
        for f in facts:
            fk = f["field_key"]
            val = f["value_text"]
            extra = json.loads(f["extra_json"]) if f["extra_json"] else {}
            if fk in ("birthday", "affiliation", "weapon", "address", "experience", "salary", "profile.tagline", "profile.desc"):
                label_map = {
                    "birthday": "生日", "affiliation": "所属", "weapon": "武器",
                    "address": "地址", "experience": "经历", "salary": "薪资",
                    "profile.tagline": "简介", "profile.desc": "详情",
                }
                if val and val != "暂无":
                    profile_lines.append(f"{label_map.get(fk, fk)}：{val}")
            elif fk == "cv.zh":
                cv_lines.append(f"中配：{val}（出处：727328《各角色配音人员表》）")
            elif fk == "cv.ja":
                cv_lines.append(f"日配：{val}（出处：727328《各角色配音人员表》）")
            elif fk == "skill.talent":
                tname = extra.get("name") or ""
                prefix = f"第{f['ordinal']}天赋（{f['ordinal']}命）"
                talent_lines.append(f"{prefix} {tname}：{val}".strip())
            elif fk.startswith("stat.") and f["qualifier"] == "level:90":
                label = extra.get("label") or fk.removeprefix("stat.")
                stat_90_lines.append(f"{label}={val}")

        paired_lines: List[str] = []
        seen_sigils: Set[str] = set()
        for pr in pool_by_char_cid.get(cid, []):
            sig_name = pr["sigil_name"]
            if sig_name in seen_sigils:
                continue
            seen_sigils.add(sig_name)
            sig_url = f"https://www.gamekee.com/stellasora/{pr['sigil_cid']}.html" if pr["sigil_cid"] else ""
            paired_lines.append(
                f"卡池配套秘纹（专武）：《{sig_name}》（{pr['raw_period']}，出自 712509《角色卡池一览》"
                + (f"，{sig_url}" if sig_url else "")
                + "）"
            )

        rel_lines: List[str] = []
        if cid in npc_to_traveler:
            rel_lines.append(
                f"关联已实装旅人形态：https://www.gamekee.com/stellasora/{npc_to_traveler[cid]}.html（注：NPC图鉴页与实装旅人形态身份需区分）"
            )
        if cid in traveler_to_npc:
            rel_lines.append(
                f"关联NPC/卫星图鉴：https://www.gamekee.com/stellasora/{traveler_to_npc[cid]}.html"
            )

        card_chunks: List[Tuple[str, str, str]] = []
        base_parts = [f"角色名称：{name}（类型：{'已实装旅人' if ent['kind'] == 'traveler' else 'NPC/卫星'}）"]
        if profile_lines:
            base_parts.extend(profile_lines)
        if cv_lines:
            base_parts.extend(cv_lines)
        if paired_lines:
            base_parts.extend(paired_lines)
        if rel_lines:
            base_parts.extend(rel_lines)
        if stat_90_lines:
            base_parts.append("90级面板：" + "、".join(stat_90_lines))
        base_parts.append(f"图鉴原页：{ent['source_url']}")
        card_chunks.append(("角色档案", "\n".join(base_parts), json.dumps(["/"], ensure_ascii=False)))

        if talent_lines:
            t_body = f"{name} 天赋（玩家常称命座/星魂）：\n" + "\n".join(talent_lines) + f"\n出处：{ent['source_url']}"
            card_chunks.append(("天赋/命座", t_body, json.dumps(["/"], ensure_ascii=False)))

        insert_doc(
            doc_key=f"card:character:{eid}",
            doc_kind="character_card",
            entity_id=eid,
            content_id=cid,
            title=name,
            aliases_list=ent_aliases,
            tree_path=ent["tree_path"] or "",
            summary="；".join([*cv_lines[:2], *paired_lines[:1], *profile_lines[:2]]),
            source_url=ent["source_url"],
            chunks=card_chunks,
        )

    # 2. 秘纹效果卡（主位/辅位效果 + 配套角色，与长秘纹故事分块）
    for ent in conn.execute(
        """
        SELECT e.entity_id, e.canonical_name, e.content_id,
               a.tree_path, a.source_url
        FROM entity e
        JOIN article a ON a.content_id = e.content_id
        WHERE e.kind = 'sigil' AND e.content_id IS NOT NULL
        ORDER BY e.entity_id
        """
    ):
        eid = int(ent["entity_id"])
        cid = int(ent["content_id"])
        name = ent["canonical_name"]
        ent_aliases = list(aliases_by_eid.get(eid, []))

        facts = conn.execute(
            "SELECT field_key, qualifier, ordinal, value_text, extra_json"
            " FROM fact WHERE entity_id=? ORDER BY field_key, ordinal",
            (eid,),
        ).fetchall()
        main_effects = [f["value_text"] for f in facts if f["field_key"] == "sigil.main_effect"]
        sub_effects = [f["value_text"] for f in facts if f["field_key"] == "sigil.sub_effect"]
        stories = [f["value_text"] for f in facts if f["field_key"] == "sigil.story"]
        meta_chunks = conn.execute(
            "SELECT body FROM chunk WHERE content_id=? AND block_kind='audio-meta'", (cid,)
        ).fetchall()
        meta_text = "；".join(r["body"] for r in meta_chunks if r["body"])

        paired_chars: List[str] = []
        seen_chars: Set[str] = set()
        for pr in pool_by_sigil_cid.get(cid, []):
            cn = pr["character_name"]
            if cn not in seen_chars:
                seen_chars.add(cn)
                paired_chars.append(cn)

        eff_parts = [f"秘纹名称：{name}"]
        if meta_text:
            eff_parts.append(meta_text)
        if paired_chars:
            eff_parts.append(f"卡池配套角色（玩家常称专武归属）：{'、'.join(paired_chars)}（出自 712509《角色卡池一览》）")
        if main_effects:
            eff_parts.append("【主位效果（含激活条件）】\n" + "\n".join(f"- {x}" for x in main_effects))
        if sub_effects:
            eff_parts.append("【辅位效果】\n" + "\n".join(f"- {x}" for x in sub_effects))
        eff_parts.append(f"原页：{ent['source_url']}")

        sig_chunks: List[Tuple[str, str, str]] = [
            ("秘纹效果/特效", "\n".join(eff_parts), json.dumps(["/"], ensure_ascii=False))
        ]
        if stories:
            story_body = "\n".join(stories)
            if len(story_body) > 550:
                story_body = story_body[:540] + "…"
            sig_chunks.append(("秘纹故事", story_body, json.dumps(["/"], ensure_ascii=False)))

        insert_doc(
            doc_key=f"card:sigil:{eid}",
            doc_kind="sigil_card",
            entity_id=eid,
            content_id=cid,
            title=name,
            aliases_list=[*ent_aliases, f"{name}特效", f"{name}效果"],
            tree_path=ent["tree_path"] or "",
            summary=meta_text or f"秘纹《{name}》主位与辅位效果",
            source_url=ent["source_url"],
            chunks=sig_chunks,
        )

    # 3. 立绘目录卡（基于 art_catalog 聚合，绝不把几百条 CDN URL 塞进检索池）
    art_rows = conn.execute(
        """
        SELECT ac.entity_id, ac.content_id, e.canonical_name, a.source_url, a.tree_path,
               ac.group_label, ac.group_order, ac.image_count, ac.total_unique_images
        FROM art_catalog ac
        JOIN entity e ON e.entity_id = ac.entity_id
        JOIN article a ON a.content_id = ac.content_id
        WHERE ac.role = 'character_art'
        ORDER BY ac.entity_id, ac.content_id, ac.group_order
        """
    ).fetchall()
    by_art_key: Dict[Tuple[int, int], List[sqlite3.Row]] = {}
    for r in art_rows:
        by_art_key.setdefault((int(r["entity_id"]), int(r["content_id"])), []).append(r)

    for (eid, cid), grp_rows in by_art_key.items():
        first = grp_rows[0]
        name = first["canonical_name"]
        total_imgs = int(first["total_unique_images"])
        grp_strs = [f"{r['group_label']}({r['image_count']})" for r in grp_rows]
        body = (
            f"立绘图鉴入口：{name}\n"
            f"立绘统计：共 {len(grp_rows)} 组 / {total_imgs} 张\n"
            f"包含分组：{'、'.join(grp_strs)}\n"
            f"原页链接：{first['source_url']}"
        )
        insert_doc(
            doc_key=f"card:art:{eid}:{cid}",
            doc_kind="art_catalog_card",
            entity_id=eid,
            content_id=cid,
            title=f"{name}立绘图鉴",
            aliases_list=[*aliases_by_eid.get(eid, []), f"{name}立绘", f"{name}差分", f"{name}皮肤"],
            tree_path=first["tree_path"] or "",
            summary=f"{name} 立绘 {len(grp_rows)} 组 {total_imgs} 张",
            source_url=first["source_url"],
            chunks=[("立绘目录", body, json.dumps(["/"], ensure_ascii=False))],
        )

    # 4. 目录合集卡（content_id IS NULL 的目录父节点，如魔王酱小剧场、星塔巡游、诺瓦涂鸦）
    topic_by_entry: Dict[int, Dict[str, Any]] = {}
    for topic in connections.get("topic_collections") or []:
        if isinstance(topic, dict):
            for pe in topic.get("primary_entries") or []:
                if isinstance(pe, dict) and pe.get("entry_id"):
                    topic_by_entry[int(pe["entry_id"])] = topic

    for col in conn.execute(
        "SELECT e.entity_id, e.canonical_name, e.entry_id, en.path "
        "FROM entity e JOIN entry en ON en.entry_id = e.entry_id "
        "WHERE e.kind = 'collection' AND e.entry_id IS NOT NULL ORDER BY e.entry_id"
    ):
        eid = int(col["entity_id"])
        entry_id = int(col["entry_id"])
        col_path = col["path"] or ""
        children = conn.execute(
            """
            SELECT en.title, en.content_id, a.title AS art_title, a.source_url
            FROM entry en
            LEFT JOIN article a ON a.content_id = en.content_id
            WHERE en.path LIKE ? AND en.content_id IS NOT NULL
            ORDER BY en.sort_order, en.entry_id
            """,
            (f"{col_path}/%",),
        ).fetchall()
        if not children:
            continue
        child_lines: List[str] = []
        first_url = ""
        for ch in children[:25]:
            url = ch["source_url"] or f"https://www.gamekee.com/stellasora/{ch['content_id']}.html"
            if not first_url:
                first_url = url
            t = ch["title"]
            if ch["art_title"] and ch["art_title"] != t:
                t = f"{t}（{ch['art_title']}）"
            child_lines.append(f"- {t}：{url}")
        topic_extra = topic_by_entry.get(entry_id)
        topic_aliases: List[str] = list(aliases_by_eid.get(eid, []))
        extra_note = ""
        source_url = first_url or f"https://www.gamekee.com/stellasora/second/{entry_id}"
        if topic_extra:
            topic_aliases.extend(topic_extra.get("triggers") or [])
            topic_url = str(topic_extra.get("url") or "").strip()
            if not topic_url and topic_extra.get("topic_id") == "official_comics":
                topic_url = "https://www.gamekee.com/stellasora/second/211512"
            extra_note = f"\n所属主题：{topic_extra.get('title', '')}（{topic_extra.get('note', '')}）"
            if topic_url:
                extra_note += f"\n总入口地址：{topic_url}"
                source_url = topic_url
        body = (
            f"目录合集：{col['canonical_name']}（共 {len(children)} 篇）{extra_note}\n"
            + "\n".join(child_lines)
        )
        insert_doc(
            doc_key=f"card:collection:{entry_id}",
            doc_kind="collection_card",
            entity_id=eid,
            entry_id=entry_id,
            title=col["canonical_name"],
            aliases_list=topic_aliases,
            tree_path=col_path,
            summary=f"合集《{col['canonical_name']}》共 {len(children)} 篇",
            source_url=source_url,
            chunks=[("合集目录", body, json.dumps(["/"], ensure_ascii=False))],
        )

    # 5. 专题主题卡与外部工具卡（官方漫画双栏目聚合、外站分工）
    for topic in connections.get("topic_collections") or []:
        if not isinstance(topic, dict):
            continue
        tid = topic.get("topic_id")
        if tid == "official_comics":
            comics_url = str(topic.get("url") or "https://www.gamekee.com/stellasora/second/211512")
            lines: List[str] = [
                f"星塔旅人官方漫画与小剧场总入口（GameKee 游戏鉴赏）：{comics_url}",
                f"官方漫画、加载漫画、星塔巡游、诺瓦涂鸦、小禾小剧场、琥珀小剧场、魔王酱小剧场等均可直接在该网页查看：{comics_url}",
                "各栏目（游戏鉴赏下的独立板块）：",
            ]
            for pe in topic.get("primary_entries") or []:
                en_id = int(pe["entry_id"])
                en_row = conn.execute("SELECT path FROM entry WHERE entry_id=?", (en_id,)).fetchone()
                en_path = en_row["path"] if en_row else f"/游戏鉴赏/{pe['name']}"
                sub = conn.execute(
                    "SELECT en.title, en.content_id, a.source_url FROM entry en "
                    "LEFT JOIN article a ON a.content_id = en.content_id "
                    "WHERE en.path LIKE ? AND en.content_id IS NOT NULL "
                    "ORDER BY en.sort_order, en.entry_id",
                    (f"{en_path}/%",),
                ).fetchall()
                sample_str = ""
                if sub:
                    s0 = sub[0]
                    s_url = s0["source_url"] or f"https://www.gamekee.com/stellasora/{s0['content_id']}.html"
                    sample_str = f"（共 {len(sub)} 篇，代表：{s0['title']} {s_url}）"
                lines.append(f"- {pe['name']}板块{sample_str}")
            for scid in topic.get("secondary_content_ids") or []:
                srow = conn.execute("SELECT title, source_url FROM article WHERE content_id=?", (int(scid),)).fetchone()
                if srow:
                    lines.append(f"- 补充：{srow['title']}（{srow['source_url']}）")
            insert_doc(
                doc_key="card:topic:official_comics",
                doc_kind="topic_card",
                title=topic["title"],
                aliases_list=topic.get("triggers") or [],
                tree_path="/游戏鉴赏/官方漫画",
                summary=topic.get("note") or "",
                source_url=comics_url,
                chunks=[("官方漫画板块", "\n".join(lines), json.dumps(["/"], ensure_ascii=False))],
            )

    for ext in connections.get("external_tools") or []:
        if not isinstance(ext, dict) or not ext.get("content_id"):
            continue
        ecid = int(ext["content_id"])
        arow = conn.execute("SELECT title, source_url, tree_path FROM article WHERE content_id=?", (ecid,)).fetchone()
        if not arow:
            continue
        ext_links = [
            f"- {lk['anchor_text'] or '入口'}：{lk['url']}"
            for lk in links_by_cid.get(ecid, [])
            if lk["link_kind"] == "external"
        ]
        body = (
            f"外部工具/参考入口：{ext['name']}\n"
            f"适用用途：{ext['purpose']}\n"
            f"GameKee 介绍页：{arow['source_url']}\n"
            + ("\n".join(ext_links) if ext_links else "")
        ).strip()
        insert_doc(
            doc_key=f"card:external:{ecid}",
            doc_kind="external_tool_card",
            content_id=ecid,
            title=ext["name"],
            aliases_list=ext.get("keywords") or [],
            tree_path=arow["tree_path"] or "",
            summary=ext["purpose"],
            source_url=arow["source_url"],
            chunks=[("外部参考入口", body, json.dumps(["/"], ensure_ascii=False))],
        )

    # 6. xtlrwiki 三族卡：按有意义单位聚合（能力/潜能/天赋/秘纹效果/道具），
    #    绝不把每个等级单独做成一个召回块；数值题由查询侧读 fact，这里只帮助定位文本。
    #    先于 GameKee 的通用文章循环执行：两者正文重合时（道具风味文本 ↔ 心钥文本），
    #    由道具条目占用通用召回位，GameKee 侧只保留它独有的内容。
    _project_wiki_cards(conn, connections, tokenizer, text_source="xtlrwiki", insert_doc=insert_doc)

    # 7. 清洗并合并一般文章 / 攻略 / 怪物 / 视频 / 公告正文块（排除水贴、繁中公告、短存根、设计稿碎屑、心钥隔离保持独立字段标记）
    special_pages = connections.get("special_pages") or {}
    newbie_cid = int(special_pages.get("newbie_guide_cid") or 705622)
    emoji_cid = int(special_pages.get("emoji_collection_cid") or 719780)
    heart_key_cid = int(special_pages.get("heart_key_cid") or 726575)

    for art_row in conn.execute(
        """
        SELECT a.content_id, a.title, a.title_alt, a.category, a.tree_path, a.source_url,
               a.entity_kind, a.entity_name, a.doc_role, a.source, e.entity_id
        FROM article a
        LEFT JOIN entity e ON e.content_id = a.content_id
        WHERE a.doc_role NOT IN ('community_post', 'notice_trad', 'stub_note', 'design_art')
          AND a.source = 'gamekee'
        ORDER BY a.content_id
        """
    ):
        cid = int(art_row["content_id"])
        # 心钥合集单列 doc_kind='heart_key'，查询侧仅在明确问及「心钥」时开放
        if cid == heart_key_cid:
            raw_chunks = conn.execute(
                "SELECT source_path, heading, block_kind, body FROM chunk WHERE content_id=? ORDER BY chunk_id",
                (cid,),
            ).fetchall()
            merged = _merge_article_chunks(raw_chunks)
            insert_doc(
                doc_key=f"card:heart_key:{cid}",
                doc_kind="heart_key_doc",
                entity_id=art_row["entity_id"],
                content_id=cid,
                title=art_row["title"] or "各角色心钥文本整理",
                aliases_list=["心钥", "角色心钥"],
                tree_path=art_row["tree_path"] or "",
                summary="各已实装角色心钥文本整理（仅查询心钥时使用）",
                source_url=art_row["source_url"],
                chunks=merged,
                # 心钥池由查询侧单独开闸，只服务「按旅人查心钥」这个入口；
                # 与道具风味文本重合的段落已在通用池里由道具条目占用一份，
                # 这里不再登记通用所有权，避免把通用召回挤成心钥副本。
                dedupe_scope="heart_key",
            )
            continue

        # 已经生成独立结构化主卡且无额外非语音/非表格正文的需求时，对 traveler/sigil 只额外保留独立攻略或视频链接
        raw_chunks = conn.execute(
            "SELECT source_path, heading, block_kind, body FROM chunk WHERE content_id=? ORDER BY chunk_id",
            (cid,),
        ).fetchall()
        merged = _merge_article_chunks(raw_chunks)

        art_links = links_by_cid.get(cid, [])
        bili_links = [lk for lk in art_links if lk["link_kind"] == "bilibili_video"]
        ext_links = [lk for lk in art_links if lk["link_kind"] == "external"]

        if art_row["entity_kind"] in ("traveler", "sigil", "npc") and not bili_links:
            # 旅人、NPC 与秘纹已有高信噪比结构卡；若只有立绘/技能数值/语音则不重复造碎块
            continue

        if bili_links:
            vlines = [f"视频播放链接：{lk['url']}" for lk in bili_links]
            merged.insert(
                0,
                (
                    "B站播放链接",
                    f"{art_row['title'] or art_row['entity_name']}\n" + "\n".join(vlines) + f"\nGameKee 原页：{art_row['source_url']}",
                    json.dumps(["/"], ensure_ascii=False),
                ),
            )

        if cid == emoji_cid and ext_links:
            # 719780 众筹表情包：把表格内链接打包进清晰条目块，并附上主题级「魔王酱/魔魔王」关联
            elines = [
                f"- {lk['anchor_text']}：{lk['url']}"
                for lk in ext_links
                if lk["anchor_text"]
            ]
            if elines:
                merged.append(
                    (
                        "表情包原图专栏链接",
                        "二创众筹表情包原图链接（注：本页「魔魔王」常被玩家称作魔王酱）：\n" + "\n".join(elines[:30]),
                        json.dumps(["/"], ensure_ascii=False),
                    )
                )

        if not merged:
            continue

        title = art_row["title"] or art_row["title_alt"] or art_row["entity_name"] or f"条目{cid}"
        eid = int(art_row["entity_id"]) if art_row["entity_id"] is not None else None
        doc_aliases = list(aliases_by_eid.get(eid, [])) if eid is not None else []
        if cid == newbie_cid:
            doc_aliases.extend(["新手攻略", "萌新入门", "新手怎么玩", "开荒指南"])
        if cid == emoji_cid:
            doc_aliases.extend(["魔王酱表情包", "魔魔王表情包", "可爱表情包"])

        insert_doc(
            doc_key=f"article:{cid}",
            doc_kind=art_row["doc_role"] or "article_doc",
            entity_id=eid,
            content_id=cid,
            title=title,
            aliases_list=doc_aliases,
            tree_path=art_row["tree_path"] or "",
            summary=(merged[0][1][:120] if merged else ""),
            source_url=art_row["source_url"],
            chunks=merged,
        )

    # 7. xtlrwiki 三族卡已在第 6 步投影完毕（先占通用召回位，避免与心钥文本重复）。

    return docs_count, chunks_count


# 单条聚合块的目标长度：超过就按该单元自己的分块折行，而不是拼进相邻单元。
_WIKI_GROUP_MAX = 900


def _project_wiki_cards(
    conn: sqlite3.Connection,
    connections: Dict[str, Any],
    tokenizer: Any,
    *,
    text_source: str,
    insert_doc: Any,
) -> None:
    """把 xtlrwiki 三族的块聚合成卡片文档。

    `block_kind` 已由解析侧按能力/潜能/天赋/秘纹三种效果/道具分开，这里只按
    （文档，标题）分组，同组的多档描述合成一个块——降等级噪声，不丢原文。
    """
    rows = conn.execute(
        """
        SELECT a.content_id, a.title, a.entity_kind, a.entity_name, a.tree_path,
               a.source_url, e.entity_id, e.kind AS ent_kind, e.canonical_name
        FROM article a
        LEFT JOIN entity e ON e.content_id = a.content_id
        WHERE a.source = ? AND a.doc_role IN ('traveler', 'sigil', 'item')
        ORDER BY a.content_id
        """,
        (text_source,),
    ).fetchall()
    for art_row in rows:
        cid = int(art_row["content_id"])
        eid = int(art_row["entity_id"]) if art_row["entity_id"] is not None else None
        chunks = conn.execute(
            "SELECT source_path, heading, block_kind, body FROM chunk"
            " WHERE content_id=? AND source=? ORDER BY chunk_id",
            (cid, text_source),
        ).fetchall()
        if not chunks:
            continue
        grouped = _group_wiki_chunks(chunks)
        if not grouped:
            continue
        name = art_row["canonical_name"] or art_row["entity_name"] or art_row["title"]
        ent_aliases = [
            r["alias_raw"] or r["alias_norm"]
            for r in conn.execute(
                "SELECT alias_raw, alias_norm FROM alias WHERE entity_id=?", (eid,)
            )
        ] if eid is not None else []
        ent_kind = art_row["ent_kind"] or art_row["entity_kind"] or "wiki"
        insert_doc(
            doc_key=f"wiki:{ent_kind}:{cid}",
            doc_kind=f"wiki_{ent_kind}_card",
            entity_id=eid,
            content_id=cid,
            title=name,
            aliases_list=ent_aliases,
            tree_path=art_row["tree_path"] or "",
            summary=f"{name}（xtlrwiki {ent_kind} 详情）",
            source_url=art_row["source_url"],
            chunks=grouped,
            source=text_source,
        )


def _group_wiki_chunks(
    rows: Sequence[sqlite3.Row],
) -> List[Tuple[str, str, str]]:
    """按（标题）把同一单元的逐档描述聚合成一个块，超长再折。"""
    units: List[Tuple[str, List[str], List[str]]] = []
    for row in rows:
        heading = (row["heading"] or "").strip()
        body = (row["body"] or "").strip()
        if not body:
            continue
        if units and units[-1][0] == heading:
            units[-1][1].append(body)
            units[-1][2].append(row["source_path"])
        else:
            units.append((heading, [body], [row["source_path"]]))

    out: List[Tuple[str, str, str]] = []
    for heading, parts, paths in units:
        lines: List[str] = []
        cur_paths: List[str] = []
        size = 0
        for part, path in zip(parts, paths):
            if lines and size + len(part) > _WIKI_GROUP_MAX:
                out.append((heading, "\n".join(lines), json.dumps(cur_paths, ensure_ascii=False)))
                lines, cur_paths, size = [], [], 0
            lines.append(part)
            cur_paths.append(path)
            size += len(part) + 1
        if lines:
            out.append((heading, "\n".join(lines), json.dumps(cur_paths, ensure_ascii=False)))
    return out
