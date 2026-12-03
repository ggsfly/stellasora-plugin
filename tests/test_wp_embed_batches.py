# -*- coding: utf-8 -*-
"""WP6O 验收测试：按批事务缓存、限并发参数契约、同维异模型/异常拦截与取消 shield 保护。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import asyncio
import inspect
import sqlite3
import statistics
import sys
import threading
import time

import faiss  # type: ignore
import numpy as np
import pytest

_ROOT = Path(__file__).resolve().parents[1]
_TOOLS = _ROOT / "tools"
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import what_cards  # noqa: E402
import what_embed  # noqa: E402


# ---------------------------------------------------------------- 辅助夹具


def _make_items(count: int, *, prefix: str = "chunk") -> List[Tuple[int, str, str]]:
    items: List[Tuple[int, str, str]] = []
    for idx in range(1, count + 1):
        text = f"{prefix}-{idx:03d}"
        items.append((idx, what_cards.chunk_hash_of(text), text))
    return items


def _unit_vec(seed_idx: int, dim: int = 4) -> List[float]:
    vec = [0.0] * dim
    vec[seed_idx % dim] = 1.0
    vec[(seed_idx + 1) % dim] = 0.5
    return vec


def _read_cached_hashes(cache_path: Path) -> set[str]:
    if not cache_path.is_file():
        return set()
    conn = sqlite3.connect(str(cache_path))
    try:
        rows = conn.execute("SELECT chunk_hash FROM chunk_vec").fetchall()
        return {str(r[0]) for r in rows}
    finally:
        conn.close()


def _good_batch_embed_fn(
    *,
    dim: int = 4,
    model_name: str = "qwen3-emb",
    recorded_batches: Optional[List[Tuple[List[str], int]]] = None,
    probe_calls: Optional[List[str]] = None,
) -> Callable[..., Any]:
    async def _embed(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        del task_name
        if text is not None:
            if probe_calls is not None:
                probe_calls.append(text)
            return {"success": True, "embedding": _unit_vec(0, dim), "model_name": model_name}
        batch = list(texts or [])
        if recorded_batches is not None:
            recorded_batches.append((batch, max_concurrent))
        results = [
            {"embedding": _unit_vec(sum(ord(ch) for ch in t), dim), "model_name": model_name}
            for t in batch
        ]
        return {"success": True, "results": results}

    return _embed


# ---------------------------------------------------------------- 1. 参数默认与边界校验


@pytest.mark.asyncio
async def test_batch_size_and_max_concurrent_defaults_and_validation(tmp_path: Path) -> None:
    sig = inspect.signature(what_embed.build_faiss_for_staging)
    assert sig.parameters["batch_size"].default == what_embed.DEFAULT_BATCH_SIZE
    assert sig.parameters["max_concurrent"].default == 1

    items = _make_items(2)
    staging = tmp_path / "staging"
    embed_fn = _good_batch_embed_fn()

    for bad_bs in (0, -1, True, False, "4", 1.5):
        with pytest.raises(ValueError, match="batch_size"):
            await what_embed.build_faiss_for_staging(
                root=tmp_path / "bad_bs",
                staging_dir=staging,
                rag_items=items,
                embed_fn=embed_fn,
                batch_size=bad_bs,  # type: ignore[arg-type]
            )

    for bad_mc in (0, -3, True, False, "2", 2.5):
        with pytest.raises(ValueError, match="max_concurrent"):
            await what_embed.build_faiss_for_staging(
                root=tmp_path / "bad_mc",
                staging_dir=staging,
                rag_items=items,
                embed_fn=embed_fn,
                max_concurrent=bad_mc,  # type: ignore[arg-type]
            )


# ---------------------------------------------------------------- 2. 限并发传参、串行外层与 TypeError 显式暴露


@pytest.mark.asyncio
async def test_max_concurrent_passed_and_no_typeerror_fallback(tmp_path: Path) -> None:
    # 5 条独立文本：第 1 条探针单发并独立落盘，余下 4 条按 batch_size=3 分为 [3, 1]
    items = _make_items(5, prefix="conc")
    recorded_batches: List[Tuple[List[str], int]] = []
    probe_calls: List[str] = []
    outer_inflight = 0
    outer_peak = 0

    base_fn = _good_batch_embed_fn(recorded_batches=recorded_batches, probe_calls=probe_calls)

    async def tracked_fn(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        nonlocal outer_inflight, outer_peak
        if texts is not None:
            outer_inflight += 1
            outer_peak = max(outer_peak, outer_inflight)
            try:
                await asyncio.sleep(0.005)
                return await base_fn(text=text, texts=texts, task_name=task_name, max_concurrent=max_concurrent)
            finally:
                outer_inflight -= 1
        return await base_fn(text=text, texts=texts, task_name=task_name)

    out = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r_ok",
        staging_dir=tmp_path / "s_ok",
        rag_items=items,
        embed_fn=tracked_fn,
        batch_size=3,
        max_concurrent=2,
    )
    assert out.mode == "hybrid"
    assert out.failure_code is None
    assert probe_calls == [items[0][2]]
    # 外层批次严格串行
    assert outer_peak == 1
    # eff_concurrent = min(max_concurrent, len(batch_texts))
    assert [(len(b), mc) for b, mc in recorded_batches] == [(3, 2), (1, 1)]
    assert out.reused == 0
    assert out.computed == 5
    assert out.reused_unique_hashes == 0
    assert out.computed_unique_hashes == 5
    assert out.indexed_chunks == 5

    # SDK 不接收 max_concurrent：必须显式报错 embed_failed，绝不捕获 TypeError 静默降级重试
    legacy_batch_attempts = 0

    async def legacy_embed_no_max_concurrent(
        *, text: Optional[str] = None, texts: Optional[Sequence[str]] = None, task_name: str = "embedding"
    ) -> Dict[str, Any]:
        nonlocal legacy_batch_attempts
        del task_name
        if text is not None:
            return {"success": True, "embedding": _unit_vec(0), "model_name": "qwen3-emb"}
        legacy_batch_attempts += 1
        return {"success": True, "results": [{"embedding": _unit_vec(1), "model_name": "qwen3-emb"} for _ in (texts or [])]}

    out_legacy = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r_legacy",
        staging_dir=tmp_path / "s_legacy",
        rag_items=items,
        embed_fn=legacy_embed_no_max_concurrent,
        batch_size=3,
        max_concurrent=1,
    )
    assert out_legacy.mode == "lexical_only"
    assert out_legacy.failure_code == "embed_failed"
    assert "embed_sdk_contract_mismatch" in (out_legacy.degraded_reason or "")
    assert out_legacy.faiss_staging_path is None
    assert legacy_batch_attempts == 0


# ---------------------------------------------------------------- 3. 两健康批后第 3 批失败 + 断点重跑增量复用


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_kind", ["429", "timeout", "drift", "partial_nan", "write_failed"])
async def test_two_healthy_batches_then_third_fails_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_kind: str
) -> None:
    # 7 条独立文本：探针 1 条 + 3 批（batch_size=2 -> [2, 2, 2]）
    items = _make_items(7, prefix=f"resume-{fail_kind}")
    root = tmp_path / f"root_{fail_kind}"
    staging = tmp_path / f"staging_{fail_kind}"
    cache_path = root / "embed_cache.sqlite3"

    batch_call_idx = 0
    orig_upsert = what_embed._upsert_chunk_vecs

    async def failing_batch3_embed(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        nonlocal batch_call_idx
        del task_name, max_concurrent
        if text is not None:
            return {"success": True, "embedding": _unit_vec(0), "model_name": "qwen3-emb"}
        batch_call_idx += 1
        batch = list(texts or [])
        if batch_call_idx <= 2:
            return {
                "success": True,
                "results": [
                    {"embedding": _unit_vec(batch_call_idx * 10 + i), "model_name": "qwen3-emb"}
                    for i, _t in enumerate(batch)
                ],
            }
        # 第 3 批注入故障
        if fail_kind == "429":
            return {"success": False, "error": "HTTP 429 rate_limit_exceeded"}
        if fail_kind == "timeout":
            raise asyncio.TimeoutError("batch 3 rpc timeout")
        if fail_kind == "drift":
            return {
                "success": True,
                "results": [
                    {"embedding": _unit_vec(1), "model_name": "qwen3-emb"},
                    {"embedding": _unit_vec(2), "model_name": "other-same-dim-emb"},
                ],
            }
        if fail_kind == "partial_nan":
            # 第 0 项合法、第 1 项 NaN：整批拒收，连第 0 项也不得写入缓存
            return {
                "success": True,
                "results": [
                    {"embedding": _unit_vec(1), "model_name": "qwen3-emb"},
                    {"embedding": [float("nan"), 0.0, 0.0, 0.0], "model_name": "qwen3-emb"},
                ],
            }
        return {
            "success": True,
            "results": [{"embedding": _unit_vec(30 + i), "model_name": "qwen3-emb"} for i, _ in enumerate(batch)],
        }

    upsert_calls = 0

    def fail_on_batch3_upsert(path: Path, rows: Sequence[Tuple[Any, ...]]) -> None:
        nonlocal upsert_calls
        upsert_calls += 1
        # 第 1 次=探针，第 2 次=批 1，第 3 次=批 2，第 4 次=批 3
        if fail_kind == "write_failed" and upsert_calls == 4:
            raise sqlite3.OperationalError("disk I/O error on batch 3")
        orig_upsert(path, rows)

    with monkeypatch.context() as mp:
        if fail_kind == "write_failed":
            mp.setattr(what_embed, "_upsert_chunk_vecs", fail_on_batch3_upsert)
        out1 = await what_embed.build_faiss_for_staging(
            root=root,
            staging_dir=staging,
            rag_items=items,
            embed_fn=failing_batch3_embed,
            batch_size=2,
            max_concurrent=1,
        )

    expected_code = {
        "429": "embed_rate_limited",
        "timeout": "embed_timeout",
        "drift": "embed_model_drift",
        "partial_nan": "embed_invalid",
        "write_failed": "embed_cache_write_failed",
    }[fail_kind]
    assert out1.mode == "lexical_only"
    assert out1.failure_code == expected_code
    assert out1.faiss_staging_path is None
    assert list(staging.glob("*.faiss")) == []
    # 探针 + 前两健康批 = 5 条已提交；第 3 批 2 条全部未落盘
    assert out1.reused == 0
    assert out1.computed == 5
    assert out1.reused_unique_hashes == 0
    assert out1.computed_unique_hashes == 5
    assert out1.indexed_chunks == 0
    assert out1.failed > 0

    persisted_hashes = _read_cached_hashes(cache_path)
    expected_persisted = {item[1] for item in items[:5]}
    uncommitted = {item[1] for item in items[5:]}
    assert persisted_hashes == expected_persisted
    assert persisted_hashes.isdisjoint(uncommitted)

    # 二次重跑：允许 1 次探针，batch 只请求第 3 批未提交的 2 个 unique hash
    rerun_probes: List[str] = []
    rerun_batches: List[Tuple[List[str], int]] = []
    out2 = await what_embed.build_faiss_for_staging(
        root=root,
        staging_dir=staging,
        rag_items=items,
        embed_fn=_good_batch_embed_fn(recorded_batches=rerun_batches, probe_calls=rerun_probes),
        batch_size=2,
        max_concurrent=2,
    )
    assert out2.mode == "hybrid"
    assert out2.failure_code is None
    assert out2.faiss_staging_path is not None
    assert out2.faiss_staging_path.is_file()
    assert len(rerun_probes) == 1
    assert rerun_batches == [([items[5][2], items[6][2]], 2)]
    assert out2.reused == 5
    assert out2.computed == 2
    assert out2.reused_unique_hashes == 5
    assert out2.computed_unique_hashes == 2
    assert out2.indexed_chunks == 7
    assert out2.failed == 0
    what_embed.validate_staging_faiss(out2.faiss_staging_path, expected_ids={it[0] for it in items}, expected_dim=4)


# ---------------------------------------------------------------- 4. 同 hash 去重、顺序契约与异常批边界


@pytest.mark.asyncio
async def test_dedup_unique_hashes_and_order_preservation(tmp_path: Path) -> None:
    # 6 个 chunk_id，但只包含 4 个 unique hash（probe h1 被复用两次，batch h2 被复用两次）
    h1 = what_cards.chunk_hash_of("文本1")
    h2 = what_cards.chunk_hash_of("文本2")
    h3 = what_cards.chunk_hash_of("文本3")
    h4 = what_cards.chunk_hash_of("文本4")
    items = [
        (10, h1, "文本1"),
        (11, h1, "文本1"),
        (12, h2, "文本2"),
        (13, h2, "文本2"),
        (14, h3, "文本3"),
        (15, h4, "文本4"),
    ]
    batches: List[Tuple[List[str], int]] = []

    async def ordered_embed(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        del task_name
        basis = {
            "文本1": [1.0, 0.0, 0.0, 0.0],
            "文本2": [0.0, 1.0, 0.0, 0.0],
            "文本3": [0.0, 0.0, 1.0, 0.0],
            "文本4": [0.0, 0.0, 0.0, 1.0],
        }
        if text is not None:
            return {"success": True, "embedding": basis[text], "model_name": "qwen3-emb"}
        batch = list(texts or [])
        batches.append((batch, max_concurrent))
        return {"success": True, "results": [{"embedding": basis[t], "model_name": "qwen3-emb"} for t in batch]}

    out = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r_dedup",
        staging_dir=tmp_path / "s_dedup",
        rag_items=items,
        embed_fn=ordered_embed,
        batch_size=2,
        max_concurrent=2,
    )
    assert out.mode == "hybrid"
    assert batches == [(["文本2", "文本3"], 2), (["文本4"], 1)]
    assert out.reused == 0
    assert out.computed == 6
    assert out.reused_unique_hashes == 0
    assert out.computed_unique_hashes == 4
    assert out.indexed_chunks == 6
    assert out.faiss_staging_path is not None

    idx = faiss.read_index(str(out.faiss_staging_path))
    assert np.allclose(idx.reconstruct(10), [1.0, 0.0, 0.0, 0.0], atol=1e-5)
    assert np.allclose(idx.reconstruct(11), [1.0, 0.0, 0.0, 0.0], atol=1e-5)
    assert np.allclose(idx.reconstruct(12), [0.0, 1.0, 0.0, 0.0], atol=1e-5)
    assert np.allclose(idx.reconstruct(13), [0.0, 1.0, 0.0, 0.0], atol=1e-5)
    assert np.allclose(idx.reconstruct(14), [0.0, 0.0, 1.0, 0.0], atol=1e-5)
    assert np.allclose(idx.reconstruct(15), [0.0, 0.0, 0.0, 1.0], atol=1e-5)


@pytest.mark.asyncio
async def test_batch_validation_order_mismatch_and_missing_model(tmp_path: Path) -> None:
    items = _make_items(3, prefix="bad")

    async def order_mismatch_embed(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        del task_name, max_concurrent, texts
        if text is not None:
            return {"success": True, "embedding": _unit_vec(0), "model_name": "qwen3-emb"}
        return {
            "success": True,
            "results": [
                {"index": 1, "embedding": _unit_vec(1), "model_name": "qwen3-emb"},
                {"index": 0, "embedding": _unit_vec(2), "model_name": "qwen3-emb"},
            ],
        }

    root_ord = tmp_path / "r_ord"
    out_ord = await what_embed.build_faiss_for_staging(
        root=root_ord,
        staging_dir=tmp_path / "s_ord",
        rag_items=items,
        embed_fn=order_mismatch_embed,
        batch_size=2,
        max_concurrent=2,
    )
    assert out_ord.failure_code == "embed_invalid"
    assert "order_mismatch" in (out_ord.degraded_reason or "")
    # 批 1 被拒收：只存了探针，批 1 两条未入缓存
    assert _read_cached_hashes(root_ord / "embed_cache.sqlite3") == {items[0][1]}

    async def count_mismatch_embed(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        del task_name, max_concurrent, texts
        if text is not None:
            return {"success": True, "embedding": _unit_vec(0), "model_name": "qwen3-emb"}
        return {"success": True, "results": [{"embedding": _unit_vec(1), "model_name": "qwen3-emb"}]}

    out_cnt = await what_embed.build_faiss_for_staging(
        root=tmp_path / "r_cnt",
        staging_dir=tmp_path / "s_cnt",
        rag_items=items,
        embed_fn=count_mismatch_embed,
        batch_size=2,
        max_concurrent=1,
    )
    assert out_cnt.failure_code == "embed_invalid"
    assert "batch_size_mismatch" in (out_cnt.degraded_reason or "")

    async def missing_model_embed(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        del task_name, max_concurrent, texts
        if text is not None:
            return {"success": True, "embedding": _unit_vec(0), "model_name": "qwen3-emb"}
        return {
            "success": True,
            "results": [
                {"embedding": _unit_vec(1), "model_name": "qwen3-emb"},
                {"embedding": _unit_vec(2)},
            ],
        }

    root_mm = tmp_path / "r_mm"
    out_mm = await what_embed.build_faiss_for_staging(
        root=root_mm,
        staging_dir=tmp_path / "s_mm",
        rag_items=items,
        embed_fn=missing_model_embed,
        batch_size=2,
        max_concurrent=2,
    )
    assert out_mm.failure_code == "embed_model_drift"
    assert _read_cached_hashes(root_mm / "embed_cache.sqlite3") == {items[0][1]}


# ---------------------------------------------------------------- 5. 并发度 1/2/3 各三轮固定延时 stub 实测与 30s 预算核验


@pytest.mark.asyncio
async def test_fixed_delay_concurrency_benchmark_levels_1_2_3(tmp_path: Path) -> None:
    # 7 条文本：1 条探针 + 1 批 6 条（模拟宿主 EmbeddingServiceClient.embed_texts 按 max_concurrent 信号量并发）
    items = _make_items(7, prefix="bench")
    per_item_delay = 0.04
    summary: Dict[int, Dict[str, Any]] = {}

    for level in (1, 2, 3):
        round_elapsed: List[float] = []
        round_peaks: List[int] = []
        round_requests: List[int] = []

        for round_idx in range(3):
            active = 0
            peak = 0
            requests_count = 0

            async def delayed_stub(
                *,
                text: Optional[str] = None,
                texts: Optional[Sequence[str]] = None,
                task_name: str = "embedding",
                max_concurrent: int = 1,
            ) -> Dict[str, Any]:
                nonlocal active, peak, requests_count
                del task_name
                requests_count += 1
                if text is not None:
                    await asyncio.sleep(per_item_delay)
                    return {"success": True, "embedding": _unit_vec(0), "model_name": "qwen3-emb"}

                batch = list(texts or [])
                sem = asyncio.Semaphore(max(1, max_concurrent))

                async def _one(idx: int, _item_text: str) -> Dict[str, Any]:
                    nonlocal active, peak
                    async with sem:
                        active += 1
                        peak = max(peak, active)
                        try:
                            await asyncio.sleep(per_item_delay)
                            return {"embedding": _unit_vec(idx + 1), "model_name": "qwen3-emb"}
                        finally:
                            active -= 1

                results = await asyncio.gather(*(_one(i, t) for i, t in enumerate(batch)))
                return {"success": True, "results": list(results)}

            t0 = time.perf_counter()
            out = await what_embed.build_faiss_for_staging(
                root=tmp_path / f"bench_r_{level}_{round_idx}",
                staging_dir=tmp_path / f"bench_s_{level}_{round_idx}",
                rag_items=items,
                embed_fn=delayed_stub,
                batch_size=6,
                max_concurrent=level,
            )
            dt = time.perf_counter() - t0
            assert out.mode == "hybrid"
            assert peak <= level
            assert peak == level
            assert dt < 30.0
            round_elapsed.append(dt)
            round_peaks.append(peak)
            round_requests.append(requests_count)

        summary[level] = {
            "peaks": round_peaks,
            "requests": round_requests,
            "median_s": statistics.median(round_elapsed),
        }

    assert summary[1]["peaks"] == [1, 1, 1]
    assert summary[2]["peaks"] == [2, 2, 2]
    assert summary[3]["peaks"] == [3, 3, 3]
    assert summary[1]["requests"] == [2, 2, 2]
    assert summary[2]["requests"] == [2, 2, 2]
    assert summary[3]["requests"] == [2, 2, 2]
    # 并发 2 与 3 均明显快于并发 1，且 3 不慢于 2
    assert summary[2]["median_s"] < summary[1]["median_s"] * 0.8
    assert summary[3]["median_s"] < summary[2]["median_s"] * 0.85


# ---------------------------------------------------------------- 6. 批间取消 & commit 事务期间 cancel shield 保护


@pytest.mark.asyncio
async def test_cancel_between_batches_and_during_commit_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 6a) 批间取消：第 1 批提交后置 stop_event，第 2 批绝不执行、无 FAISS
    items_between = _make_items(5, prefix="cancel_between")
    root_a = tmp_path / "root_a"
    staging_a = tmp_path / "staging_a"
    stop_between = threading.Event()
    batches_seen: List[List[str]] = []
    orig_upsert = what_embed._upsert_chunk_vecs

    async def batch1_embed(
        *,
        text: Optional[str] = None,
        texts: Optional[Sequence[str]] = None,
        task_name: str = "embedding",
        max_concurrent: int = 1,
    ) -> Dict[str, Any]:
        del task_name, max_concurrent
        if text is not None:
            return {"success": True, "embedding": _unit_vec(0), "model_name": "qwen3-emb"}
        batch = list(texts or [])
        batches_seen.append(batch)
        return {"success": True, "results": [{"embedding": _unit_vec(i + 1), "model_name": "qwen3-emb"} for i, _ in enumerate(batch)]}

    upsert_step = 0

    def cancel_after_batch1_commit(path: Path, rows: Sequence[Tuple[Any, ...]]) -> None:
        nonlocal upsert_step
        orig_upsert(path, rows)
        upsert_step += 1
        # 第 1 次=探针，第 2 次=批 1 事务提交完后立刻置取消标记
        if upsert_step == 2:
            stop_between.set()

    with monkeypatch.context() as mp:
        mp.setattr(what_embed, "_upsert_chunk_vecs", cancel_after_batch1_commit)
        out_a = await what_embed.build_faiss_for_staging(
            root=root_a,
            staging_dir=staging_a,
            rag_items=items_between,
            embed_fn=batch1_embed,
            batch_size=2,
            max_concurrent=1,
            stop_event=stop_between,
        )

    assert out_a.mode == "lexical_only"
    assert out_a.failure_code == "cancelled"
    assert out_a.faiss_staging_path is None
    assert list(staging_a.glob("*.faiss")) == []
    # 批 1 已请求并持久入缓存；批 2 从未发起
    assert len(batches_seen) == 1
    assert _read_cached_hashes(root_a / "embed_cache.sqlite3") == {item[1] for item in items_between[:3]}
    assert out_a.computed == 3
    assert out_a.computed_unique_hashes == 3

    # 6b) 正在 commit SQLite 事务期间 task.cancel()：shield 等待事务写完才结束、不提交新代 FAISS
    items_tx = _make_items(3, prefix="cancel_tx")
    root_b = tmp_path / "root_b"
    staging_b = tmp_path / "staging_b"
    stop_tx = threading.Event()
    tx_entered = threading.Event()
    tx_release = threading.Event()
    tx_finished = threading.Event()
    tx_count = 0

    def blocking_upsert(path: Path, rows: Sequence[Tuple[Any, ...]]) -> None:
        nonlocal tx_count
        tx_count += 1
        # 第 1 次=探针，第 2 次=批 1 commit 事务
        if tx_count == 2:
            tx_entered.set()
            tx_release.wait(5)
        orig_upsert(path, rows)
        if tx_count == 2:
            tx_finished.set()

    with monkeypatch.context() as mp:
        mp.setattr(what_embed, "_upsert_chunk_vecs", blocking_upsert)
        task = asyncio.create_task(
            what_embed.build_faiss_for_staging(
                root=root_b,
                staging_dir=staging_b,
                rag_items=items_tx,
                embed_fn=_good_batch_embed_fn(),
                batch_size=2,
                max_concurrent=2,
                stop_event=stop_tx,
            )
        )
        assert await asyncio.to_thread(tx_entered.wait, 5)
        stop_tx.set()
        task.cancel()
        await asyncio.sleep(0.05)

        # 工作线程仍在 commit 事务中：shield 保证 task 尚未结束
        assert not task.done()
        assert not tx_finished.is_set()

        tx_release.set()
        out_b = await asyncio.wait_for(task, 5)

    assert tx_finished.is_set()
    assert out_b.mode == "lexical_only"
    assert out_b.failure_code == "cancelled"
    assert out_b.faiss_staging_path is None
    assert list(staging_b.glob("*.faiss")) == []
    # shield 确保正在 commit 的批 1 事务完整落盘，未出现半截事务
    assert _read_cached_hashes(root_b / "embed_cache.sqlite3") == {item[1] for item in items_tx}

    # 6c) 正在构建 FAISS 期间 task.cancel()：shield 等待收尾，不留半成品 .faiss
    items_faiss = _make_items(2, prefix="cancel_faiss")
    root_c = tmp_path / "root_c"
    staging_c = tmp_path / "staging_c"
    stop_faiss = threading.Event()
    faiss_entered = threading.Event()
    faiss_release = threading.Event()
    orig_build_sync = what_embed._persist_and_build_faiss_sync

    def blocking_faiss_sync(**kwargs: Any) -> Path:
        faiss_entered.set()
        faiss_release.wait(5)
        return orig_build_sync(**kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(what_embed, "_persist_and_build_faiss_sync", blocking_faiss_sync)
        task_f = asyncio.create_task(
            what_embed.build_faiss_for_staging(
                root=root_c,
                staging_dir=staging_c,
                rag_items=items_faiss,
                embed_fn=_good_batch_embed_fn(),
                batch_size=2,
                max_concurrent=1,
                stop_event=stop_faiss,
            )
        )
        assert await asyncio.to_thread(faiss_entered.wait, 5)
        stop_faiss.set()
        task_f.cancel()
        await asyncio.sleep(0.05)
        assert not task_f.done()
        faiss_release.set()
        out_c = await asyncio.wait_for(task_f, 5)

    assert out_c.mode == "lexical_only"
    assert out_c.failure_code == "cancelled"
    assert out_c.faiss_staging_path is None
    assert list(staging_c.glob("*.faiss")) == []
