# -*- coding: utf-8 -*-
"""stellasora_what 向量索引与语义缓存层（Stage 3）。

职责边界：
- 完全依赖宿主注入的异步 `embed_fn`（`ctx.llm.embed`），插件自身绝不直连外部模型 API；
- 强制 5 元模型指纹：`task_name / model_name / dim / embed_epoch / preprocess_version`；
  仅当 5 元全部匹配且 `norm > 0` 时才跨代复用既有向量，否则自动刷新或整批重算；
- L2 归一化 + 零向量拒收：单条或查询向量零模（`norm <= 1e-12`）或维数/模型不符时绝不写入
  `IndexIDMap2(IndexFlatIP)`，也不会将污染向量落缓存；
- 独立持久化向量缓存库 `embed_cache.sqlite3` 存于 `data_dir/what`；
- 任意异常或模型不可用时显式降级为 `lexical_only`，并给出具体 `degraded_reason`，
  绝不假装 `hybrid` 或拿旧向量充数。
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple
import asyncio
import math
import sqlite3
import threading
import time

if TYPE_CHECKING:
    import numpy as np

PREPROCESS_VERSION = 1
DEFAULT_EMBED_TASK = "embedding"
DEFAULT_EMBED_EPOCH = "v1"
DEFAULT_BATCH_SIZE = 32
_NORM_EPS = 1e-12
_CACHE_FETCH_BATCH = 500
_FAISS_CACHE_MAX = 2

EMBED_CACHE_SCHEMA = """
PRAGMA journal_mode = DELETE;
CREATE TABLE IF NOT EXISTS embed_meta(
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunk_vec(
  chunk_hash         TEXT NOT NULL,
  task_name          TEXT NOT NULL,
  model_name         TEXT NOT NULL,
  dim                INTEGER NOT NULL,
  embed_epoch        TEXT NOT NULL,
  preprocess_version INTEGER NOT NULL,
  vec_blob           BLOB NOT NULL,
  created_at         TEXT NOT NULL,
  PRIMARY KEY(chunk_hash, task_name, model_name, dim, embed_epoch, preprocess_version)
);
"""


@dataclass(frozen=True)
class EmbedFingerprint:
    task_name: str
    model_name: str
    dim: int
    embed_epoch: str = DEFAULT_EMBED_EPOCH
    preprocess_version: int = PREPROCESS_VERSION

    def as_dict(self) -> Dict[str, Any]:
        return {
            "task_name": self.task_name,
            "model_name": self.model_name,
            "dim": self.dim,
            "embed_epoch": self.embed_epoch,
            "preprocess_version": self.preprocess_version,
        }

    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]]) -> Optional["EmbedFingerprint"]:
        if not isinstance(raw, dict):
            return None
        model = str(raw.get("model_name") or "").strip()
        task = str(raw.get("task_name") or "").strip()
        dim = raw.get("dim")
        epoch = str(raw.get("embed_epoch") or "").strip()
        pver = raw.get("preprocess_version")
        if not model or not task or not epoch or not isinstance(dim, int) or dim <= 0:
            return None
        if not isinstance(pver, int) or pver <= 0:
            return None
        return cls(
            task_name=task,
            model_name=model,
            dim=dim,
            embed_epoch=epoch,
            preprocess_version=pver,
        )


@dataclass
class BuildVectorOutcome:
    mode: str                                   # hybrid | lexical_only
    degraded_reason: Optional[str] = None
    faiss_staging_path: Optional[Path] = None
    fingerprint: Optional[EmbedFingerprint] = None
    reused: int = 0
    computed: int = 0
    failed: int = 0


def normalize_l2(vec: Sequence[float]) -> Optional[np.ndarray]:
    """L2 归一化并校验有限性与非零模，类型错误、溢出或非有限向量一律安全返回 None。"""
    import numpy as np

    try:
        arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    except (TypeError, ValueError, OverflowError):
        return None
    if arr.size == 0 or not np.all(np.isfinite(arr)):
        return None
    norm = float(np.linalg.norm(arr))
    if not math.isfinite(norm) or norm <= _NORM_EPS:
        return None
    return (arr / norm).astype(np.float32, copy=False)


def _open_cache(cache_path: Path) -> sqlite3.Connection:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(cache_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(EMBED_CACHE_SCHEMA)
    return conn


# ---------------------------------------------------------------- FAISS 索引缓存
#
# 反序列化一个几万向量的 FAISS 索引比一次余弦检索贵几个数量级，但同一代的索引
# 在文件不变时是只读的。按 (路径, mtime_ns, size) 缓存最多 `_FAISS_CACHE_MAX` 个索引，
# 每项配一把锁串行化 `index.search`（FAISS 的 search 不是可重入线程安全的），
# 命中后仍在 `asyncio.to_thread` 里检索，不阻塞事件循环。


def _probe_vector_deps() -> Tuple[Optional[Any], Optional[Any], Optional[str]]:
    """探测向量层依赖，返回 `(numpy, faiss, 缺失原因)`。

    NumPy 与 FAISS 都是可选依赖：缺任一模块时返回对应原因串，由调用方显式降级
    `lexical_only` 并如实报告，绝不抛 `ModuleNotFoundError`。
    """
    try:
        import numpy as np
    except ImportError:
        return None, None, "numpy_unavailable"
    try:
        import faiss  # type: ignore  # noqa: F401
    except ImportError:
        return np, None, "faiss_unavailable"
    return np, faiss, None


def faiss_available() -> bool:
    """FAISS 与 NumPy 是否都可用（不可用时上层显式降级 lexical_only，而不是假装 hybrid）。"""
    _np, _faiss, reason = _probe_vector_deps()
    return reason is None


@dataclass
class _FaissIndexEntry:
    index: Any
    dim: int
    lock: threading.Lock


_FAISS_CACHE_LOCK = threading.Lock()
_FAISS_CACHE: "OrderedDict[Tuple[str, int, int], _FaissIndexEntry]" = OrderedDict()


def clear_faiss_cache() -> None:
    """清空 FAISS 索引缓存（索引文件被替换但 mtime/size 未变时的显式失效入口）。"""
    with _FAISS_CACHE_LOCK:
        _FAISS_CACHE.clear()


def _faiss_index_entry(
    faiss_path: Path,
    expected_dim: int,
) -> Tuple[Optional[_FaissIndexEntry], Optional[str]]:
    """取（必要时反序列化）该索引文件的缓存项；文件缺失或维度不符时返回原因。"""
    import faiss  # type: ignore

    try:
        stat = faiss_path.stat()
    except OSError:
        return None, "no_vector_index"
    key = (str(faiss_path.resolve()), int(stat.st_mtime_ns), int(stat.st_size))
    with _FAISS_CACHE_LOCK:
        cached = _FAISS_CACHE.get(key)
        if cached is not None:
            _FAISS_CACHE.move_to_end(key)
            entry = cached
        else:
            entry = None
    if entry is None:
        index = faiss.read_index(str(faiss_path))
        entry = _FaissIndexEntry(index=index, dim=int(index.d), lock=threading.Lock())
        with _FAISS_CACHE_LOCK:
            _FAISS_CACHE[key] = entry
            _FAISS_CACHE.move_to_end(key)
            while len(_FAISS_CACHE) > _FAISS_CACHE_MAX:
                _FAISS_CACHE.popitem(last=False)
    if entry.dim != expected_dim:
        return None, f"index_dim_mismatch:{expected_dim}!={entry.dim}"
    return entry, None


def _upsert_chunk_vecs(
    cache_path: Path,
    to_cache: Sequence[Tuple[str, str, str, int, str, int, bytes, str]],
) -> None:
    """把本代新算出的向量写进 `embed_cache.sqlite3`（幂等 INSERT OR REPLACE）。"""
    if not to_cache:
        return
    conn = _open_cache(cache_path)
    try:
        with conn:
            conn.executemany(
                "INSERT OR REPLACE INTO chunk_vec("
                "chunk_hash,task_name,model_name,dim,embed_epoch,preprocess_version,vec_blob,created_at"
                ") VALUES(?,?,?,?,?,?,?,?)",
                to_cache,
            )
    finally:
        conn.close()


def _load_cached_vecs(
    cache_path: Path,
    fp: EmbedFingerprint,
    needed_hashes: Sequence[str],
) -> Dict[str, np.ndarray]:
    """只取本代 `needed_hashes` 命中的缓存向量（分批 IN 查询，不加载同指纹下的历史冗余代）。"""
    import numpy as np

    conn = _open_cache(cache_path)
    try:
        cached_vecs: Dict[str, np.ndarray] = {}
        unique_hashes = list(dict.fromkeys(needed_hashes))
        for start in range(0, len(unique_hashes), _CACHE_FETCH_BATCH):
            batch = unique_hashes[start:start + _CACHE_FETCH_BATCH]
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"""
                SELECT chunk_hash, vec_blob
                FROM chunk_vec
                WHERE task_name=? AND model_name=? AND dim=? AND embed_epoch=? AND preprocess_version=?
                  AND chunk_hash IN ({placeholders})
                """,
                (
                    fp.task_name,
                    fp.model_name,
                    fp.dim,
                    fp.embed_epoch,
                    fp.preprocess_version,
                    *batch,
                ),
            ).fetchall()
            for r in rows:
                arr = np.frombuffer(r["vec_blob"], dtype=np.float32)
                if arr.size == fp.dim:
                    normed = normalize_l2(arr)
                    if normed is not None:
                        cached_vecs[str(r["chunk_hash"])] = normed
        return cached_vecs
    finally:
        conn.close()


def _persist_and_build_faiss_sync(
    *,
    cache_path: Path,
    to_cache: Sequence[Tuple[str, str, str, int, str, int, bytes, str]],
    vectors_by_cid: Dict[int, np.ndarray],
    dim: int,
    staging_dir: Path,
) -> Path:
    import faiss  # type: ignore
    import numpy as np

    _upsert_chunk_vecs(cache_path, to_cache)

    ordered_cids = sorted(vectors_by_cid.keys())
    mat = np.vstack([vectors_by_cid[cid] for cid in ordered_cids]).astype(np.float32, copy=False)
    ids = np.asarray(ordered_cids, dtype=np.int64)
    base_index = faiss.IndexFlatIP(dim)
    id_index = faiss.IndexIDMap2(base_index)
    id_index.add_with_ids(mat, ids)

    staging_dir.mkdir(parents=True, exist_ok=True)
    faiss_staging = staging_dir / f"build-{time.time_ns()}.faiss"
    faiss.write_index(id_index, str(faiss_staging))
    return faiss_staging


def _search_faiss_sync(
    *,
    faiss_path: Path,
    qvec: np.ndarray,
    expected_dim: int,
    top_k: int,
    min_score: float,
) -> Tuple[List[Tuple[int, float]], Optional[str]]:
    entry, err = _faiss_index_entry(faiss_path, expected_dim)
    if entry is None:
        return [], err

    with entry.lock:
        index = entry.index
        ntotal = int(index.ntotal)
        if ntotal <= 0:
            return [], None
        scores, id_rows = index.search(qvec.reshape(1, -1), min(max(1, top_k), ntotal))
    hits: List[Tuple[int, float]] = []
    for cid, score in zip(id_rows[0], scores[0], strict=True):
        s_val = float(score)
        if int(cid) >= 0 and math.isfinite(s_val) and s_val >= min_score:
            hits.append((int(cid), s_val))
    return hits, None


def _parse_single_embed_response(resp: Any) -> Tuple[Optional[np.ndarray], str, str]:
    """解析宿主 `ctx.llm.embed(text=...)` 的返回，提取 `(vec, model_name, error)`。"""
    if not isinstance(resp, dict):
        return None, "", "embed 返回非对象"
    if resp.get("success") is False:
        return None, "", str(resp.get("error") or "embed_failed")
    raw_vec = resp.get("embedding")
    model = str(resp.get("model_name") or "").strip()
    if not isinstance(raw_vec, list) or not raw_vec:
        return None, model, "empty_embedding"
    normed = normalize_l2(raw_vec)
    if normed is None:
        return None, model, "zero_or_nonfinite_norm"
    return normed, model, ""


def _parse_batch_embed_response(resp: Any, expected_count: int) -> Tuple[List[Optional[np.ndarray]], List[str], str]:
    """解析宿主 `ctx.llm.embed(texts=...)` 的批量返回。"""
    if not isinstance(resp, dict):
        return [], [], "embed 返回非对象"
    if resp.get("success") is False:
        return [], [], str(resp.get("error") or "embed_failed")
    items = resp.get("results")
    if not isinstance(items, list) or len(items) != expected_count:
        return [], [], f"batch_size_mismatch({len(items) if isinstance(items, list) else -1}!={expected_count})"
    vecs: List[Optional[np.ndarray]] = []
    models: List[str] = []
    for item in items:
        if not isinstance(item, dict):
            vecs.append(None)
            models.append("")
            continue
        vec, model, _err = _parse_single_embed_response({"success": True, **item})
        vecs.append(vec)
        models.append(model)
    return vecs, models, ""


async def build_faiss_for_staging(
    *,
    root: Path,
    staging_dir: Path,
    rag_items: Sequence[Tuple[int, str, str]],
    embed_fn: Optional[Callable[..., Awaitable[Any]]],
    task_name: str = DEFAULT_EMBED_TASK,
    embed_epoch: str = DEFAULT_EMBED_EPOCH,
    stop_event: Optional[threading.Event] = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> BuildVectorOutcome:
    """阶段 B：为 staging 库中的 `rag_items` 计算/复用向量并构建 `IndexIDMap2(IndexFlatIP)`。"""
    if embed_fn is None:
        return BuildVectorOutcome(mode="lexical_only", degraded_reason="embed_unavailable")
    if not rag_items:
        return BuildVectorOutcome(mode="lexical_only", degraded_reason="empty_rag_chunks")

    _np, _faiss, dep_reason = _probe_vector_deps()
    if dep_reason is not None:
        return BuildVectorOutcome(mode="lexical_only", degraded_reason=dep_reason)

    # 1. 探测一次真实向量以确定运行时的 (model_name, dim) 指纹
    if stop_event is not None and stop_event.is_set():
        return BuildVectorOutcome(mode="lexical_only", degraded_reason="cancelled")

    probe_text = rag_items[0][2]
    try:
        probe_resp = await embed_fn(text=probe_text, task_name=task_name)
    except Exception as exc:
        return BuildVectorOutcome(mode="lexical_only", degraded_reason=f"embed_probe_error:{type(exc).__name__}")

    probe_vec, probe_model, probe_err = _parse_single_embed_response(probe_resp)
    if probe_vec is None or not probe_model:
        reason = probe_err or "missing_model_name"
        return BuildVectorOutcome(mode="lexical_only", degraded_reason=f"embed_probe_invalid:{reason}")

    fp = EmbedFingerprint(
        task_name=task_name,
        model_name=probe_model,
        dim=int(probe_vec.size),
        embed_epoch=embed_epoch,
        preprocess_version=PREPROCESS_VERSION,
    )

    cache_path = Path(root) / "embed_cache.sqlite3"
    probe_hash = rag_items[0][1]
    cached_vecs = await asyncio.to_thread(
        _load_cached_vecs, cache_path, fp, [item[1] for item in rag_items]
    )

    vectors_by_cid: Dict[int, np.ndarray] = {}
    missing: List[Tuple[int, str, str]] = []
    reused_count = 0
    for cid, chash, text in rag_items:
        hit = cached_vecs.get(chash)
        if hit is not None:
            vectors_by_cid[cid] = hit
            reused_count += 1
        else:
            missing.append((cid, chash, text))

    # 3. 批量请求缺失 chunk 的向量；若发现模型路由 drift 或异常，立即整批停算并降级 lexical_only
    computed_count = 0
    failed_count = 0
    to_cache: List[Tuple[str, str, str, int, str, int, bytes, str]] = []
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    # 探针向量就是首个 chunk 的真实向量，直接复用，不再重算也不用来回删 missing
    remaining_missing: List[Tuple[int, str, str]] = []
    for cid, chash, text in missing:
        if chash == probe_hash:
            vectors_by_cid[cid] = probe_vec
            computed_count += 1
            to_cache.append(
                (chash, fp.task_name, fp.model_name, fp.dim, fp.embed_epoch, fp.preprocess_version, probe_vec.tobytes(), now_iso)
            )
        else:
            remaining_missing.append((cid, chash, text))

    # 去重同 hash 只调用一次 embed
    by_hash_missing: Dict[str, List[int]] = {}
    hash_to_text: Dict[str, str] = {}
    for cid, chash, text in remaining_missing:
        by_hash_missing.setdefault(chash, []).append(cid)
        hash_to_text.setdefault(chash, text)

    unique_hashes = list(by_hash_missing.keys())
    for start in range(0, len(unique_hashes), max(1, batch_size)):
        if stop_event is not None and stop_event.is_set():
            return BuildVectorOutcome(mode="lexical_only", degraded_reason="cancelled")
        batch_hashes = unique_hashes[start:start + max(1, batch_size)]
        batch_texts = [hash_to_text[h] for h in batch_hashes]
        try:
            resp = await embed_fn(texts=batch_texts, task_name=task_name)
        except Exception as exc:
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason=f"embed_batch_error:{type(exc).__name__}",
                reused=reused_count,
                computed=computed_count,
            )
        vecs, models, berr = _parse_batch_embed_response(resp, len(batch_texts))
        if berr:
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason=f"embed_batch_invalid:{berr}",
                reused=reused_count,
                computed=computed_count,
            )
        for h, vec, mname in zip(batch_hashes, vecs, models, strict=True):
            # 同维异模型防线：batch 每项必须显式携带模型身份且与探针模型一致，缺省或漂移均整批退回 lexical_only
            if not mname or mname != fp.model_name:
                reason = (
                    f"model_drift:{fp.model_name}->{mname}"
                    if mname
                    else f"batch_missing_model_name:{fp.model_name}"
                )
                return BuildVectorOutcome(
                    mode="lexical_only",
                    degraded_reason=reason,
                    reused=reused_count,
                    computed=computed_count,
                )
            if vec is None or vec.size != fp.dim:
                failed_count += len(by_hash_missing[h])
                continue
            for cid in by_hash_missing[h]:
                vectors_by_cid[cid] = vec
                computed_count += 1
            to_cache.append(
                (h, fp.task_name, fp.model_name, fp.dim, fp.embed_epoch, fp.preprocess_version, vec.tobytes(), now_iso)
            )

    # 只有全部 chunk 均为合法非零向量（无单条失败）时才持久化并发布 FAISS
    if not vectors_by_cid or failed_count > 0:
        await asyncio.to_thread(_upsert_chunk_vecs, cache_path, to_cache)
        return BuildVectorOutcome(
            mode="lexical_only",
            degraded_reason=f"incomplete_vectors:failed={failed_count}",
            fingerprint=fp,
            reused=reused_count,
            computed=computed_count,
            failed=failed_count,
        )

    faiss_staging = await asyncio.to_thread(
        _persist_and_build_faiss_sync,
        cache_path=cache_path,
        to_cache=to_cache,
        vectors_by_cid=vectors_by_cid,
        dim=fp.dim,
        staging_dir=staging_dir,
    )

    return BuildVectorOutcome(
        mode="hybrid",
        degraded_reason=None,
        faiss_staging_path=faiss_staging,
        fingerprint=fp,
        reused=reused_count,
        computed=computed_count,
        failed=0,
    )


DEFAULT_MIN_COSINE = 0.25


async def search_faiss_for_query(
    *,
    query: str,
    faiss_path: Optional[Path],
    fingerprint_raw: Optional[Dict[str, Any]],
    embed_fn: Optional[Callable[..., Awaitable[Any]]],
    top_k: int = 30,
    min_score: float = DEFAULT_MIN_COSINE,
) -> Tuple[List[Tuple[int, float]], str, Optional[str]]:
    """查询时对当前代 FAISS 索引做同模型指纹校验、查询向量化与余弦召回。

    所有文件存在性检查、FAISS 反序列化与向量检索均放进 `asyncio.to_thread`，不阻塞事件循环；
    且过滤掉低于 `min_score`（含负相似度）的无关向量命中，防止 `not_found` 退化。
    """
    fp = EmbedFingerprint.from_dict(fingerprint_raw)
    if fp is None or faiss_path is None:
        return [], "lexical_only", "no_vector_index"
    if embed_fn is None:
        return [], "lexical_only", "embed_unavailable"

    _np, _faiss, dep_reason = _probe_vector_deps()
    if dep_reason is not None:
        return [], "lexical_only", dep_reason

    try:
        resp = await embed_fn(text=query, task_name=fp.task_name)
        qvec, qmodel, qerr = _parse_single_embed_response(resp)
    except Exception as exc:
        return [], "lexical_only", f"query_embed_error:{type(exc).__name__}"
    if qvec is None:
        return [], "lexical_only", f"query_embed_invalid:{qerr}"
    # 同维异模型硬守卫：查询模型名或维度与建库指纹任一不等，立即拒绝向量召回
    if qmodel != fp.model_name:
        return [], "lexical_only", f"query_model_mismatch:{fp.model_name}!={qmodel or '?'}"
    if int(qvec.size) != fp.dim:
        return [], "lexical_only", f"query_dim_mismatch:{fp.dim}!={int(qvec.size)}"

    try:
        hits, err = await asyncio.to_thread(
            _search_faiss_sync,
            faiss_path=Path(faiss_path),
            qvec=qvec,
            expected_dim=fp.dim,
            top_k=top_k,
            min_score=min_score,
        )
    except Exception as exc:
        return [], "lexical_only", f"faiss_search_error:{type(exc).__name__}"

    if err is not None:
        return [], "lexical_only", err
    return hits, "hybrid", None
