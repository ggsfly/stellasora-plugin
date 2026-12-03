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
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple
import asyncio
import math
import re
import sqlite3
import threading
import time

if TYPE_CHECKING:
    import numpy as np

PREPROCESS_VERSION = 1
DEFAULT_EMBED_TASK = "embedding"
DEFAULT_EMBED_EPOCH = "v1"
DEFAULT_BATCH_SIZE = 32
DEFAULT_MAX_CONCURRENT = 1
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
    failure_code: Optional[str] = None
    reused_unique_hashes: int = 0
    computed_unique_hashes: int = 0
    indexed_chunks: int = 0


_TIMEOUT_ERR_RE = re.compile(r"(?:\btime(?:d)?\s*out\b|\btimeout\b|超时)", re.I)
_RATE_LIMIT_ERR_RE = re.compile(
    r"(?:\bhttp\s*429\b|\bstatus(?:\s*code)?\s*[:=]?\s*429\b|\b429\b|rate[_\s-]?limit(?:ed)?|too\s+many\s+requests)",
    re.I,
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]+")
_SK_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9._\-]{4,}")
_KV_SECRET_RE = re.compile(
    r"(?i)(api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|password|passwd|authorization)"
    r"(\s*[:=]\s*)(?:'[^']*'|\"[^\"]*\"|\S+)"
)
_URL_AUTH_RE = re.compile(r"://[^/\s:@]+:[^/\s@]+@")
_MAX_REASON_LEN = 96


class _CacheWriteError(Exception):
    """内部：向量缓存写入或打开失败（与 FAISS 构建错误区分）。"""


def _sanitize_reason(raw: str, *, sensitive_texts: Sequence[str] = ()) -> str:
    """脱敏并截断底层错误串，绝不泄露凭据、用户问句或大段模型正文。"""
    text = " ".join(str(raw or "").split())
    if not text:
        return ""
    text = _BEARER_RE.sub("Bearer ***", text)
    text = _SK_TOKEN_RE.sub("sk-***", text)
    text = _KV_SECRET_RE.sub(r"\1\2***", text)
    text = _URL_AUTH_RE.sub("://***@", text)
    for snippet in sensitive_texts:
        cleaned = " ".join(str(snippet or "").split())
        if len(cleaned) >= 6 and cleaned in text:
            text = text.replace(cleaned, "***")
    if len(text) > _MAX_REASON_LEN:
        text = text[:_MAX_REASON_LEN].rstrip() + "..."
    return text


def _classify_error_message(raw: str) -> str:
    """按明确特征将 SDK 失败消息归类为超时 / 限流 / 未分类失败（不臆测）。"""
    text = str(raw or "")
    if _TIMEOUT_ERR_RE.search(text):
        return "embed_timeout"
    if _RATE_LIMIT_ERR_RE.search(text):
        return "embed_rate_limited"
    return "embed_failed"


async def _run_to_thread_shielded(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """执行 `to_thread` 并在外层被取消时等待该工作线程收尾后再传播 CancelledError。"""
    fut = asyncio.ensure_future(asyncio.to_thread(fn, *args, **kwargs))
    try:
        return await asyncio.shield(fut)
    except asyncio.CancelledError:
        while not fut.done():
            try:
                await asyncio.shield(fut)
            except asyncio.CancelledError:
                pass
        if not fut.cancelled():
            _ = fut.exception()
        raise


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


def validate_staging_faiss(
    path: Path,
    *,
    expected_ids: Iterable[int],
    expected_dim: int,
) -> None:
    """校验 staging FAISS 索引文件：非空、可读、维度匹配、具合法 id_map、无重复 ID 且 ID 集完全一致。"""
    if isinstance(expected_dim, bool) or not isinstance(expected_dim, int) or expected_dim <= 0:
        raise ValueError(f"expected_dim 必须为正整数，收到 {expected_dim!r}")
    expected_set: Set[int] = {int(cid) for cid in expected_ids}

    faiss_path = Path(path)
    if not faiss_path.is_file():
        raise ValueError(f"FAISS staging 索引不存在: {faiss_path}")
    try:
        file_size = faiss_path.stat().st_size
    except OSError as exc:
        raise ValueError(f"无法读取 FAISS 索引文件信息: {exc}") from exc
    if file_size <= 0:
        raise ValueError(f"FAISS staging 索引为空文件: {faiss_path.name}")

    _np, faiss_mod, dep_reason = _probe_vector_deps()
    if faiss_mod is None:
        raise RuntimeError(f"FAISS 依赖不可用: {dep_reason}")

    try:
        index = faiss_mod.read_index(str(faiss_path))
    except Exception as exc:
        raise ValueError(f"FAISS 索引读取失败: {type(exc).__name__}: {exc}") from exc

    actual_dim = int(index.d)
    if actual_dim != expected_dim:
        raise ValueError(f"FAISS 索引维度不匹配: expected={expected_dim}, actual={actual_dim}")

    if not hasattr(index, "id_map"):
        raise ValueError("FAISS 索引缺少 id_map（必须为 IndexIDMap/IndexIDMap2）")

    try:
        raw_ids = [int(v) for v in faiss_mod.vector_to_array(index.id_map).tolist()]
    except Exception as exc:
        raise ValueError(f"FAISS id_map 读取失败: {type(exc).__name__}: {exc}") from exc

    ntotal = int(index.ntotal)
    if len(raw_ids) != ntotal:
        raise ValueError(f"FAISS id_map 长度({len(raw_ids)})与 ntotal({ntotal})不一致")

    actual_set: Set[int] = set(raw_ids)
    if len(actual_set) != len(raw_ids):
        raise ValueError(f"FAISS 索引存在重复 ID（总数 {len(raw_ids)}，唯一 {len(actual_set)}）")

    if actual_set != expected_set:
        missing_ids = sorted(expected_set - actual_set)[:5]
        extra_ids = sorted(actual_set - expected_set)[:5]
        raise ValueError(
            f"FAISS 索引 ID 集合与预期不一致: expected={len(expected_set)}, "
            f"actual={len(actual_set)}, missing={missing_ids}, extra={extra_ids}"
        )


def _persist_and_build_faiss_sync(
    *,
    cache_path: Path,
    to_cache: Sequence[Tuple[str, str, str, int, str, int, bytes, str]],
    vectors_by_cid: Dict[int, np.ndarray],
    dim: int,
    staging_dir: Path,
    expected_ids: Optional[Set[int]] = None,
    stop_event: Optional[threading.Event] = None,
) -> Path:
    import faiss  # type: ignore
    import numpy as np

    try:
        _upsert_chunk_vecs(cache_path, to_cache)
    except (sqlite3.Error, OSError) as exc:
        raise _CacheWriteError(f"{type(exc).__name__}: {exc}") from exc

    ordered_cids = sorted(vectors_by_cid.keys())
    mat = np.vstack([vectors_by_cid[cid] for cid in ordered_cids]).astype(np.float32, copy=False)
    ids = np.asarray(ordered_cids, dtype=np.int64)
    base_index = faiss.IndexFlatIP(dim)
    id_index = faiss.IndexIDMap2(base_index)
    id_index.add_with_ids(mat, ids)

    staging_dir.mkdir(parents=True, exist_ok=True)
    faiss_staging = staging_dir / f"build-{time.time_ns()}.faiss"
    try:
        faiss.write_index(id_index, str(faiss_staging))
        validate_staging_faiss(
            faiss_staging,
            expected_ids=expected_ids if expected_ids is not None else ordered_cids,
            expected_dim=dim,
        )
        if stop_event is not None and stop_event.is_set():
            faiss_staging.unlink(missing_ok=True)
    except Exception:
        try:
            faiss_staging.unlink(missing_ok=True)
        except OSError:
            pass
        raise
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
        return None, "", _sanitize_reason(str(resp.get("error") or "embed_failed")) or "embed_failed"
    raw_vec = resp.get("embedding")
    model = str(resp.get("model_name") or "").strip()
    if not isinstance(raw_vec, list) or not raw_vec:
        return None, model, "empty_embedding"
    normed = normalize_l2(raw_vec)
    if normed is None:
        return None, model, "zero_or_nonfinite_norm"
    return normed, model, ""


def _parse_batch_embed_response(
    resp: Any, expected_count: int
) -> Tuple[List[Optional[np.ndarray]], List[str], List[Tuple[bool, str]], str]:
    """解析宿主 `ctx.llm.embed(texts=...)` 的批量返回（依赖 SDK 输入顺序契约）。"""
    if not isinstance(resp, dict):
        return [], [], [], "embed 返回非对象"
    if resp.get("success") is False:
        return [], [], [], str(resp.get("error") or "embed_failed")
    items = resp.get("results")
    if not isinstance(items, list) or len(items) != expected_count:
        return (
            [],
            [],
            [],
            f"batch_size_mismatch({len(items) if isinstance(items, list) else -1}!={expected_count})",
        )
    vecs: List[Optional[np.ndarray]] = []
    models: List[str] = []
    item_errors: List[Tuple[bool, str]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            vecs.append(None)
            models.append("")
            item_errors.append((False, "item_not_dict"))
            continue
        if "index" in item and item["index"] is not None:
            raw_idx = item["index"]
            if isinstance(raw_idx, bool) or not isinstance(raw_idx, int) or raw_idx != idx:
                vecs.append(None)
                models.append("")
                item_errors.append((False, f"order_mismatch({raw_idx}!={idx})"))
                continue
        if item.get("success") is False:
            vecs.append(None)
            models.append("")
            item_errors.append((True, str(item.get("error") or "embed_failed")))
            continue
        vec, model, err = _parse_single_embed_response({"success": True, **item})
        vecs.append(vec)
        models.append(model)
        item_errors.append((False, err))
    return vecs, models, item_errors, ""


def _validate_positive_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} 必须为正整数，收到 {value!r}")
    return value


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
    max_concurrent: int = DEFAULT_MAX_CONCURRENT,
) -> BuildVectorOutcome:
    """阶段 B：为 staging 库中的 `rag_items` 计算/复用向量并构建 `IndexIDMap2(IndexFlatIP)`。"""
    batch_size = _validate_positive_int("batch_size", batch_size)
    max_concurrent = _validate_positive_int("max_concurrent", max_concurrent)

    if embed_fn is None:
        return BuildVectorOutcome(mode="lexical_only", degraded_reason="embed_unavailable", failure_code=None)
    if not rag_items:
        return BuildVectorOutcome(mode="lexical_only", degraded_reason="empty_rag_chunks", failure_code=None)

    _np, _faiss, dep_reason = _probe_vector_deps()
    if dep_reason is not None:
        return BuildVectorOutcome(mode="lexical_only", degraded_reason=dep_reason, failure_code=None)

    # 1. 探测一次真实向量以确定运行时的 (model_name, dim) 指纹（探针保持单请求）
    if stop_event is not None and stop_event.is_set():
        return BuildVectorOutcome(mode="lexical_only", degraded_reason="cancelled", failure_code="cancelled")

    probe_text = rag_items[0][2]
    try:
        probe_resp = await embed_fn(text=probe_text, task_name=task_name)
    except asyncio.CancelledError:
        if stop_event is not None and stop_event.is_set():
            return BuildVectorOutcome(mode="lexical_only", degraded_reason="cancelled", failure_code="cancelled")
        raise
    except (TimeoutError, asyncio.TimeoutError) as exc:
        return BuildVectorOutcome(
            mode="lexical_only",
            degraded_reason=f"embed_probe_timeout:{type(exc).__name__}",
            failure_code="embed_timeout",
            failed=1,
        )
    except Exception as exc:
        code = _classify_error_message(str(exc))
        safe = _sanitize_reason(str(exc), sensitive_texts=(probe_text,))
        if code == "embed_timeout":
            reason = f"embed_probe_timeout:{safe or type(exc).__name__}"
        elif code == "embed_rate_limited":
            reason = f"embed_probe_rate_limited:{safe or type(exc).__name__}"
        else:
            reason = f"embed_probe_error:{type(exc).__name__}" + (f":{safe}" if safe else "")
        return BuildVectorOutcome(mode="lexical_only", degraded_reason=reason, failure_code=code, failed=1)

    if stop_event is not None and stop_event.is_set():
        return BuildVectorOutcome(mode="lexical_only", degraded_reason="cancelled", failure_code="cancelled")

    if isinstance(probe_resp, dict) and probe_resp.get("success") is False:
        raw_err = str(probe_resp.get("error") or "")
        code = _classify_error_message(raw_err)
        safe = _sanitize_reason(raw_err, sensitive_texts=(probe_text,))
        reason = f"{code}:{safe}" if safe else code
        return BuildVectorOutcome(mode="lexical_only", degraded_reason=reason, failure_code=code, failed=1)

    probe_vec, probe_model, probe_err = _parse_single_embed_response(probe_resp)
    if probe_vec is None:
        safe = _sanitize_reason(probe_err, sensitive_texts=(probe_text,)) or "invalid_embedding"
        return BuildVectorOutcome(
            mode="lexical_only",
            degraded_reason=f"embed_probe_invalid:{safe}",
            failure_code="embed_invalid",
            failed=1,
        )
    if not probe_model:
        return BuildVectorOutcome(
            mode="lexical_only",
            degraded_reason="embed_probe_missing_model_name",
            failure_code="embed_model_drift",
            failed=1,
        )

    fp = EmbedFingerprint(
        task_name=task_name,
        model_name=probe_model,
        dim=int(probe_vec.size),
        embed_epoch=embed_epoch,
        preprocess_version=PREPROCESS_VERSION,
    )

    cache_path = Path(root) / "embed_cache.sqlite3"
    probe_hash = rag_items[0][1]
    try:
        cached_vecs = await _run_to_thread_shielded(
            _load_cached_vecs, cache_path, fp, [item[1] for item in rag_items]
        )
    except asyncio.CancelledError:
        if stop_event is not None and stop_event.is_set():
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason="cancelled",
                failure_code="cancelled",
                fingerprint=fp,
            )
        raise
    except (sqlite3.Error, OSError) as exc:
        safe = _sanitize_reason(str(exc))
        return BuildVectorOutcome(
            mode="lexical_only",
            degraded_reason=f"embed_cache_write_failed:{type(exc).__name__}" + (f":{safe}" if safe else ""),
            failure_code="embed_cache_write_failed",
            fingerprint=fp,
        )

    vectors_by_cid: Dict[int, np.ndarray] = {}
    missing: List[Tuple[int, str, str]] = []
    reused_count = 0
    reused_hashes: Set[str] = set()
    for cid, chash, text in rag_items:
        hit = cached_vecs.get(chash)
        if hit is not None:
            vectors_by_cid[cid] = hit
            reused_count += 1
            reused_hashes.add(chash)
        else:
            missing.append((cid, chash, text))
    reused_unique_hashes = len(reused_hashes)

    computed_count = 0
    computed_unique_hashes = 0
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    # 2. 探针向量若未命中缓存，单事务实时持久化到 embed_cache.sqlite3 后再纳入候选
    probe_cids: List[int] = []
    remaining_missing: List[Tuple[int, str, str]] = []
    for cid, chash, text in missing:
        if chash == probe_hash:
            probe_cids.append(cid)
        else:
            remaining_missing.append((cid, chash, text))

    if probe_cids:
        if stop_event is not None and stop_event.is_set():
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason="cancelled",
                failure_code="cancelled",
                fingerprint=fp,
                reused=reused_count,
                computed=computed_count,
                reused_unique_hashes=reused_unique_hashes,
                computed_unique_hashes=computed_unique_hashes,
            )
        probe_row = (
            probe_hash,
            fp.task_name,
            fp.model_name,
            fp.dim,
            fp.embed_epoch,
            fp.preprocess_version,
            probe_vec.tobytes(),
            now_iso,
        )
        try:
            await _run_to_thread_shielded(_upsert_chunk_vecs, cache_path, [probe_row])
        except asyncio.CancelledError:
            if stop_event is not None and stop_event.is_set():
                return BuildVectorOutcome(
                    mode="lexical_only",
                    degraded_reason="cancelled",
                    failure_code="cancelled",
                    fingerprint=fp,
                    reused=reused_count,
                    computed=computed_count,
                    reused_unique_hashes=reused_unique_hashes,
                    computed_unique_hashes=computed_unique_hashes,
                )
            raise
        except (sqlite3.Error, OSError) as exc:
            safe = _sanitize_reason(str(exc))
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason=f"embed_cache_write_failed:{type(exc).__name__}" + (f":{safe}" if safe else ""),
                failure_code="embed_cache_write_failed",
                fingerprint=fp,
                reused=reused_count,
                computed=computed_count,
                failed=len(probe_cids),
                reused_unique_hashes=reused_unique_hashes,
                computed_unique_hashes=computed_unique_hashes,
            )
        for cid in probe_cids:
            vectors_by_cid[cid] = probe_vec
            computed_count += 1
        computed_unique_hashes += 1

    # 3. 串行批处理未命中 chunk（同 hash 去重）：每批先全批校验，再单事务落缓存
    by_hash_missing: Dict[str, List[int]] = {}
    hash_to_text: Dict[str, str] = {}
    for cid, chash, text in remaining_missing:
        by_hash_missing.setdefault(chash, []).append(cid)
        hash_to_text.setdefault(chash, text)

    unique_hashes = list(by_hash_missing.keys())
    for start in range(0, len(unique_hashes), batch_size):
        if stop_event is not None and stop_event.is_set():
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason="cancelled",
                failure_code="cancelled",
                fingerprint=fp,
                reused=reused_count,
                computed=computed_count,
                reused_unique_hashes=reused_unique_hashes,
                computed_unique_hashes=computed_unique_hashes,
            )
        batch_hashes = unique_hashes[start:start + batch_size]
        batch_texts = [hash_to_text[h] for h in batch_hashes]
        batch_chunk_count = sum(len(by_hash_missing[h]) for h in batch_hashes)
        eff_concurrent = min(max_concurrent, len(batch_texts))

        try:
            resp = await embed_fn(
                texts=batch_texts,
                task_name=task_name,
                max_concurrent=eff_concurrent,
            )
        except asyncio.CancelledError:
            if stop_event is not None and stop_event.is_set():
                return BuildVectorOutcome(
                    mode="lexical_only",
                    degraded_reason="cancelled",
                    failure_code="cancelled",
                    fingerprint=fp,
                    reused=reused_count,
                    computed=computed_count,
                    reused_unique_hashes=reused_unique_hashes,
                    computed_unique_hashes=computed_unique_hashes,
                )
            raise
        except TypeError as exc:
            safe = _sanitize_reason(str(exc), sensitive_texts=batch_texts)
            reason = "embed_sdk_contract_mismatch:TypeError" + (f":{safe}" if safe else "")
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason=reason,
                failure_code="embed_failed",
                fingerprint=fp,
                reused=reused_count,
                computed=computed_count,
                failed=batch_chunk_count,
                reused_unique_hashes=reused_unique_hashes,
                computed_unique_hashes=computed_unique_hashes,
            )
        except (TimeoutError, asyncio.TimeoutError) as exc:
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason=f"embed_batch_timeout:{type(exc).__name__}",
                failure_code="embed_timeout",
                fingerprint=fp,
                reused=reused_count,
                computed=computed_count,
                failed=batch_chunk_count,
                reused_unique_hashes=reused_unique_hashes,
                computed_unique_hashes=computed_unique_hashes,
            )
        except Exception as exc:
            code = _classify_error_message(str(exc))
            safe = _sanitize_reason(str(exc), sensitive_texts=batch_texts)
            if code == "embed_timeout":
                reason = f"embed_batch_timeout:{safe or type(exc).__name__}"
            elif code == "embed_rate_limited":
                reason = f"embed_batch_rate_limited:{safe or type(exc).__name__}"
            else:
                reason = f"embed_batch_error:{type(exc).__name__}" + (f":{safe}" if safe else "")
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason=reason,
                failure_code=code,
                fingerprint=fp,
                reused=reused_count,
                computed=computed_count,
                failed=batch_chunk_count,
                reused_unique_hashes=reused_unique_hashes,
                computed_unique_hashes=computed_unique_hashes,
            )

        if stop_event is not None and stop_event.is_set():
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason="cancelled",
                failure_code="cancelled",
                fingerprint=fp,
                reused=reused_count,
                computed=computed_count,
                reused_unique_hashes=reused_unique_hashes,
                computed_unique_hashes=computed_unique_hashes,
            )

        if isinstance(resp, dict) and resp.get("success") is False:
            raw_err = str(resp.get("error") or "")
            code = _classify_error_message(raw_err)
            safe = _sanitize_reason(raw_err, sensitive_texts=batch_texts)
            reason = f"{code}:{safe}" if safe else code
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason=reason,
                failure_code=code,
                fingerprint=fp,
                reused=reused_count,
                computed=computed_count,
                failed=batch_chunk_count,
                reused_unique_hashes=reused_unique_hashes,
                computed_unique_hashes=computed_unique_hashes,
            )

        vecs, models, item_errors, berr = _parse_batch_embed_response(resp, len(batch_texts))
        if berr:
            safe = _sanitize_reason(berr, sensitive_texts=batch_texts)
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason=f"embed_batch_invalid:{safe}",
                failure_code="embed_invalid",
                fingerprint=fp,
                reused=reused_count,
                computed=computed_count,
                failed=batch_chunk_count,
                reused_unique_hashes=reused_unique_hashes,
                computed_unique_hashes=computed_unique_hashes,
            )

        # 全批严格校验：先检查所有项；任何一项不合格则整批拒收、绝不写入缓存
        invalid_chunk_count = 0
        first_invalid_reason = ""
        validated_batch: List[Tuple[str, np.ndarray]] = []
        for h, vec, mname, (is_env_err, ierr) in zip(batch_hashes, vecs, models, item_errors, strict=True):
            if is_env_err:
                code = _classify_error_message(ierr)
                safe = _sanitize_reason(ierr, sensitive_texts=batch_texts)
                return BuildVectorOutcome(
                    mode="lexical_only",
                    degraded_reason=f"{code}:{safe}" if safe else code,
                    failure_code=code,
                    fingerprint=fp,
                    reused=reused_count,
                    computed=computed_count,
                    failed=batch_chunk_count,
                    reused_unique_hashes=reused_unique_hashes,
                    computed_unique_hashes=computed_unique_hashes,
                )
            if ierr == "item_not_dict" or ierr.startswith("order_mismatch"):
                return BuildVectorOutcome(
                    mode="lexical_only",
                    degraded_reason=f"embed_batch_invalid:{ierr}",
                    failure_code="embed_invalid",
                    fingerprint=fp,
                    reused=reused_count,
                    computed=computed_count,
                    failed=batch_chunk_count,
                    reused_unique_hashes=reused_unique_hashes,
                    computed_unique_hashes=computed_unique_hashes,
                )
            if mname and mname != fp.model_name:
                return BuildVectorOutcome(
                    mode="lexical_only",
                    degraded_reason=f"model_drift:{fp.model_name}->{mname}",
                    failure_code="embed_model_drift",
                    fingerprint=fp,
                    reused=reused_count,
                    computed=computed_count,
                    failed=batch_chunk_count,
                    reused_unique_hashes=reused_unique_hashes,
                    computed_unique_hashes=computed_unique_hashes,
                )
            if vec is None or vec.size != fp.dim:
                invalid_chunk_count += len(by_hash_missing[h])
                if not first_invalid_reason:
                    first_invalid_reason = ierr or ("dim_mismatch" if vec is not None else "invalid_embedding")
                continue
            # 同维异模型防线：batch 每项必须显式携带模型身份且与探针模型一致
            if not mname:
                return BuildVectorOutcome(
                    mode="lexical_only",
                    degraded_reason=f"batch_missing_model_name:{fp.model_name}",
                    failure_code="embed_model_drift",
                    fingerprint=fp,
                    reused=reused_count,
                    computed=computed_count,
                    failed=batch_chunk_count,
                    reused_unique_hashes=reused_unique_hashes,
                    computed_unique_hashes=computed_unique_hashes,
                )
            validated_batch.append((h, vec))

        if invalid_chunk_count > 0:
            detail_suffix = f":{first_invalid_reason}" if first_invalid_reason else ""
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason=f"incomplete_vectors:failed={invalid_chunk_count}{detail_suffix}",
                failure_code="embed_invalid",
                fingerprint=fp,
                reused=reused_count,
                computed=computed_count,
                failed=invalid_chunk_count,
                reused_unique_hashes=reused_unique_hashes,
                computed_unique_hashes=computed_unique_hashes,
            )

        if stop_event is not None and stop_event.is_set():
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason="cancelled",
                failure_code="cancelled",
                fingerprint=fp,
                reused=reused_count,
                computed=computed_count,
                reused_unique_hashes=reused_unique_hashes,
                computed_unique_hashes=computed_unique_hashes,
            )

        # 整批全部合法通过：一次 SQLite 事务实时持久化本批，再纳入本代候选
        batch_cache_rows = [
            (
                h,
                fp.task_name,
                fp.model_name,
                fp.dim,
                fp.embed_epoch,
                fp.preprocess_version,
                vec.tobytes(),
                now_iso,
            )
            for h, vec in validated_batch
        ]
        try:
            await _run_to_thread_shielded(_upsert_chunk_vecs, cache_path, batch_cache_rows)
        except asyncio.CancelledError:
            if stop_event is not None and stop_event.is_set():
                return BuildVectorOutcome(
                    mode="lexical_only",
                    degraded_reason="cancelled",
                    failure_code="cancelled",
                    fingerprint=fp,
                    reused=reused_count,
                    computed=computed_count,
                    reused_unique_hashes=reused_unique_hashes,
                    computed_unique_hashes=computed_unique_hashes,
                )
            raise
        except (sqlite3.Error, OSError) as exc:
            safe = _sanitize_reason(str(exc))
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason=f"embed_cache_write_failed:{type(exc).__name__}" + (f":{safe}" if safe else ""),
                failure_code="embed_cache_write_failed",
                fingerprint=fp,
                reused=reused_count,
                computed=computed_count,
                failed=batch_chunk_count,
                reused_unique_hashes=reused_unique_hashes,
                computed_unique_hashes=computed_unique_hashes,
            )

        for h, vec in validated_batch:
            for cid in by_hash_missing[h]:
                vectors_by_cid[cid] = vec
                computed_count += 1
            computed_unique_hashes += 1

    if stop_event is not None and stop_event.is_set():
        return BuildVectorOutcome(
            mode="lexical_only",
            degraded_reason="cancelled",
            failure_code="cancelled",
            fingerprint=fp,
            reused=reused_count,
            computed=computed_count,
            reused_unique_hashes=reused_unique_hashes,
            computed_unique_hashes=computed_unique_hashes,
        )

    expected_ids = {int(item[0]) for item in rag_items}
    if not vectors_by_cid or set(vectors_by_cid.keys()) != expected_ids:
        missing_chunks = len(expected_ids - set(vectors_by_cid.keys()))
        return BuildVectorOutcome(
            mode="lexical_only",
            degraded_reason=f"incomplete_vectors:failed={missing_chunks}",
            failure_code="embed_invalid",
            fingerprint=fp,
            reused=reused_count,
            computed=computed_count,
            failed=missing_chunks,
            reused_unique_hashes=reused_unique_hashes,
            computed_unique_hashes=computed_unique_hashes,
        )

    try:
        faiss_staging = await _run_to_thread_shielded(
            _persist_and_build_faiss_sync,
            cache_path=cache_path,
            to_cache=(),
            vectors_by_cid=vectors_by_cid,
            dim=fp.dim,
            staging_dir=staging_dir,
            expected_ids=expected_ids,
            stop_event=stop_event,
        )
    except asyncio.CancelledError:
        if stop_event is not None and stop_event.is_set():
            return BuildVectorOutcome(
                mode="lexical_only",
                degraded_reason="cancelled",
                failure_code="cancelled",
                faiss_staging_path=None,
                fingerprint=fp,
                reused=reused_count,
                computed=computed_count,
                reused_unique_hashes=reused_unique_hashes,
                computed_unique_hashes=computed_unique_hashes,
            )
        raise
    except _CacheWriteError as exc:
        safe = _sanitize_reason(str(exc))
        return BuildVectorOutcome(
            mode="lexical_only",
            degraded_reason=f"embed_cache_write_failed:{safe}" if safe else "embed_cache_write_failed",
            failure_code="embed_cache_write_failed",
            fingerprint=fp,
            reused=reused_count,
            computed=computed_count,
            failed=0,
            reused_unique_hashes=reused_unique_hashes,
            computed_unique_hashes=computed_unique_hashes,
        )
    except Exception as exc:
        safe = _sanitize_reason(str(exc))
        return BuildVectorOutcome(
            mode="lexical_only",
            degraded_reason=f"faiss_invalid:{type(exc).__name__}" + (f":{safe}" if safe else ""),
            failure_code="faiss_invalid",
            faiss_staging_path=None,
            fingerprint=fp,
            reused=reused_count,
            computed=computed_count,
            failed=0,
            reused_unique_hashes=reused_unique_hashes,
            computed_unique_hashes=computed_unique_hashes,
        )

    if stop_event is not None and stop_event.is_set():
        try:
            faiss_staging.unlink(missing_ok=True)
        except OSError:
            pass
        return BuildVectorOutcome(
            mode="lexical_only",
            degraded_reason="cancelled",
            failure_code="cancelled",
            faiss_staging_path=None,
            fingerprint=fp,
            reused=reused_count,
            computed=computed_count,
            reused_unique_hashes=reused_unique_hashes,
            computed_unique_hashes=computed_unique_hashes,
        )

    return BuildVectorOutcome(
        mode="hybrid",
        degraded_reason=None,
        faiss_staging_path=faiss_staging,
        fingerprint=fp,
        reused=reused_count,
        computed=computed_count,
        failed=0,
        failure_code=None,
        reused_unique_hashes=reused_unique_hashes,
        computed_unique_hashes=computed_unique_hashes,
        indexed_chunks=len(vectors_by_cid),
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
        safe_qerr = _sanitize_reason(qerr, sensitive_texts=(query,))
        return [], "lexical_only", f"query_embed_invalid:{safe_qerr}"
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
