# -*- coding: utf-8 -*-
"""stellasora_what 资料库：分代只读访问 + 手动扩采增量刷新（双源）。

核心纪律：
1. **在线可查 vs 迁移可读分离**：`open_current()` 对结构完好的 v1 旧库返回
   `WhatLibraryUnavailable("pending", ..., reason="schema_upgrade")`，不报损坏也不开放
   未做知识连接/隔离的旧全文；`load_previous()` 用显式 v1 只读适配器提取 `raw_gzip`
   离线重编为 v3，但线上刷新仍正常核对清单、抓取新增源与抽验。
   v2 代走另一条通道：`READABLE_SCHEMA_VERSIONS` 明确允许在线查询，见第 5 条。
2. **首次切代备份 v1 指针**：原子备份 `current.v1.bak.json`（保留旧代 `.sqlite3`），
   失败或回退不丢旧快照。
3. **取消与提交单锁互斥**：`commit_lock` 把「最终取消检查」和 `os.replace(current.json)`
   包进同一临界区，`pointer_written` 只在 `os.replace` 成功后置位；已切代后状态写入或
   通知异常绝不倒改发布状态。
4. **防预算外误删**：仅权威 `pageList` 中确认移除的条目计为删除；站内发现队列超出本轮
   预算的旧发现文章保留其已核验原文与旧核验时刻，不按集合差删掉。
5. **两源同代发布**：`/st_update` 的后台阶段 A 先在约定快照目录
   `data_dir/what/wiki-snapshot` 上按修订采一轮三族 xtlrwiki 快照（同修订复用已验
   正文，采集工作由 `what_wiki_collect` 负责），建库本身只读本地文件。wiki 侧的采集
   失败或任何不完整（缺清单/缺族/坏 JSON/页级状态非 ok/未决主体映射）都是整代失败：
   不发布部分数据、不退回 GameKee 单源库、旧指针不动。即使 GameKee 一个字都没变，
   只要 wiki 修订号变了也一定重建新代：本库从不跳过构建，`RefreshResult.wiki_changed`
   只用来如实报告「这一代 wiki 内容动过没有」，不参与是否发布的判断。
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple
import email.utils
import gzip
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import net_common  # noqa: E402
import what_cards  # noqa: E402
import what_db  # noqa: E402
import what_parse  # noqa: E402
import what_source_policy  # noqa: E402

# ---------------------------------------------------------------- 上游契约

API_BASE = "https://www.gamekee.com"
API_HOSTS = ("www.gamekee.com",)

API_HEADERS = {
    "game-alias": "stellasora",
    "Lang": "zh-cn",
    "X-Requested-With": "XMLHttpRequest",
    "User-Agent": "Mozilla/5.0",
}

TREE_PATH = "/v1/entry/treesByPidV1"
LIST_PATH = "/v1/content/pageList"
DETAIL_PATH = "/v1/content/detail/{cid}"
HOME_INDEX_PATH = "/v1/wiki/index"
INDEX_V2_PATH = "/v1/wiki/indexV2"
CDK_LIST_PATH = "/v1/game/cdk/queryByServerIdPageList"
GAME_ID = 50580

MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_DETAIL_BYTES = 1 * 1024 * 1024

# 抓取口径：2/4 为正文文章，17 为社区提问（解析为 community_post 留痕且隔离出主检索池）
TYPE_ALLOWED = (2, 4, 17)

DEFAULT_REQUEST_INTERVAL = 0.12
DEFAULT_HTTP_TIMEOUT = 20.0
DEFAULT_RETRY_SLEEPS = (4.0, 12.0)
NO_RETRY_AFTER_COOLDOWN = 1800.0
DEFAULT_VERIFY_RATIO = 0.05
DEFAULT_PAGE_LIMIT = 100
DEFAULT_DISCOVERY_MAX_HOPS = 2
DEFAULT_DISCOVERY_BUDGET = 50
MAX_PAGES = 50
MAX_REDIRECTS = 3

POINTER_NAME = "current.json"
V1_BACKUP_POINTER_NAME = "current.v1.bak.json"
STATE_NAME = "refresh-state.json"
STAGING_DIRNAME = "staging"
# xtlrwiki 快照的默认落点：`data_dir/what/wiki-snapshot`，与 `kb-*.sqlite3` 同一个
# 目录家族。插件运行时不接受额外配置项：操作员执行 `/st_update` 时，本库就在这个固定
# 位置按修订采一轮三族快照再建双源库（冷启动没有快照也能从零抓齐）。构造函数显式给了
# `wiki_snapshot` 时，那是调用方自管的目录（离线复跑/测试），只读、不改写。
WIKI_SNAPSHOT_DIRNAME = "wiki-snapshot"
GENERATION_PREFIX = "kb-"
POINTER_SCHEMA = "what-library-2"
SUPPORTED_POINTER_SCHEMAS = ("what-library-1", POINTER_SCHEMA)

# 在线查询可读的 schema 版本。
#
# v2 是 1.6.0 已发布的 GameKee 单源格式。查询按 schema 版本选择读法：v2 不读 v3 才有的
# `fact.fact_id`、`fact.source`、`article.source` 或 `gift_relation`，仍可查询原有档案、
# 媒体、CV 和专题。首次双源构建失败时，原 v2 代仍可读。
#
# 这不是放宽**发布**校验：`verify_staging` 仍然只认 `what_db.SCHEMA_VERSION`，
# 新代一律得是 v3。`READABLE_SCHEMA_VERSIONS` 只影响只读侧，且必须显式列出——
# 不在表里的版本（例如实验库、更旧的 v1）照旧拒绝，不静默放行。
READABLE_SCHEMA_VERSIONS = (2, what_db.SCHEMA_VERSION)

STATUS_PUBLISHED = "published"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"

PARSE_RETAINED_STATUSES = (
    what_parse.STATUS_OK,
    what_parse.STATUS_MEDIA_ONLY,
    what_parse.STATUS_PARTIAL,
)

_GENERATION_FILE_RE = re.compile(r"^kb-[0-9A-Za-z._\-]+\.sqlite3$")
_FAISS_FILE_RE = re.compile(r"^kb-[0-9A-Za-z._\-]+\.faiss$")
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{3,}")
_GAMEKEE_ART_RE = re.compile(r"gamekee\.com/stellasora/(\d+)\.html", re.I)

_USER_TEXT = {
    "pending": "资料库还没建好，请让有权限的操作员执行 /st_update",
    "corrupt": "读取失败",
    "schema_upgrade": "资料库来源策略已更新，请让有权限的操作员执行 /st_update 重建",
}


# ---------------------------------------------------------------- 异常


class WhatLibraryError(Exception):
    """库侧错误基类。"""


class WhatLibraryUnavailable(WhatLibraryError):
    """没有可读的已发布代。"""

    def __init__(self, kind: str, detail: str = "", *, reason: str = "") -> None:
        self.kind = kind
        self.reason = reason
        self.detail = detail
        super().__init__(f"{kind}/{reason or '-'}: {detail}" if detail else f"{kind}/{reason or '-'}")

    @property
    def user_text(self) -> str:
        return _USER_TEXT[self.kind]


class FetchError(WhatLibraryError):
    """默认传输层的网络失败。"""


class _Cancelled(Exception):
    """内部：观察到取消信号。"""


class _Stop(Exception):
    """内部：本批必须停止（不发布）。"""

    def __init__(
        self,
        code: str,
        detail: str = "",
        *,
        stage: str = "",
        content_id: Optional[int] = None,
        retry_after: Optional[float] = None,
    ) -> None:
        self.code = code
        self.detail = detail
        self.stage = stage
        self.content_id = content_id
        self.retry_after = retry_after
        super().__init__(f"{code}: {detail}" if detail else code)


class _VerifyFailed(Exception):
    """内部：新库未通过发布前校验。"""


# ---------------------------------------------------------------- 取消


class RefreshCancel:
    """刷新取消令牌：包一层 `threading.Event`。"""

    __slots__ = ("event",)

    def __init__(self, event: Optional[threading.Event] = None) -> None:
        self.event = event if event is not None else threading.Event()

    def cancel(self) -> None:
        self.event.set()

    def is_cancelled(self) -> bool:
        return self.event.is_set()


def _as_cancel(obj: Any) -> RefreshCancel:
    if obj is None:
        return RefreshCancel()
    if isinstance(obj, RefreshCancel):
        return obj
    if isinstance(obj, threading.Event):
        return RefreshCancel(obj)
    if isinstance(obj, (bool, int)):
        token = RefreshCancel()
        if bool(obj):
            token.cancel()
        return token
    raise TypeError(f"cancel 只接受 RefreshCancel / threading.Event / None，收到 {type(obj).__name__}")


# ---------------------------------------------------------------- 代信息


@dataclass(frozen=True)
class Generation:
    """一个已发布代（指针里的一份快照）。"""

    name: str
    db_path: Path
    built_at: Optional[str] = None
    last_verified: Optional[str] = None
    articles: Optional[int] = None
    listed: Optional[int] = None
    coverage: Dict[str, Any] = field(default_factory=dict)
    mode: str = "lexical_only"
    degraded_reason: Optional[str] = None
    faiss_path: Optional[Path] = None
    embed_fingerprint: Dict[str, Any] = field(default_factory=dict)
    source_verified: Dict[str, str] = field(default_factory=dict)
    schema_version: int = what_db.SCHEMA_VERSION
    source_policy: Optional[str] = None
    source_mode: Optional[str] = None

    def as_meta(self) -> Dict[str, Any]:
        return {
            "generation": self.name,
            "built_at": self.built_at,
            "last_verified": self.last_verified,
            "article_count": self.articles,
            "mode": self.mode,
            "degraded_reason": self.degraded_reason,
            "schema_version": self.schema_version,
            "source_policy": self.source_policy,
            "source_mode": self.source_mode,
        }

    def age_hours(self, now: Optional[datetime] = None) -> Optional[float]:
        stamp = self.last_verified or self.built_at
        if not stamp:
            return None
        try:
            moment = datetime.fromisoformat(stamp)
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        return (current - moment).total_seconds() / 3600.0

    def is_stale(self, hours: float, now: Optional[datetime] = None) -> bool:
        age = self.age_hours(now)
        return age is not None and age > float(hours)


@dataclass
class RefreshResult:
    """一次刷新的结果。"""

    status: str = STATUS_FAILED
    stage: str = ""
    generation: Optional[str] = None
    previous_generation: Optional[str] = None
    listed: int = 0
    articles: int = 0
    added: int = 0
    refetched: int = 0
    reused: int = 0
    removed: int = 0
    failed: int = 0
    verified: int = 0
    discovered: int = 0
    retained_discovered: int = 0
    done: int = 0
    total: int = 0
    last_verified: Optional[str] = None
    previous_last_verified: Optional[str] = None
    last_attempt_at: Optional[str] = None
    last_failure_at: Optional[str] = None
    elapsed_s: float = 0.0
    error: Optional[str] = None
    error_code: Optional[str] = None
    retry_after: Optional[float] = None
    next_allowed_at: Optional[str] = None
    old_generation_ready: bool = False
    previous_unreadable: bool = False
    first_build: bool = False
    media_only: int = 0
    partial_parse: int = 0
    mode: str = "lexical_only"
    degraded_reason: Optional[str] = None
    embed_reused: int = 0
    embed_computed: int = 0
    embed_failed: int = 0
    # 两源：这一代实际入库的 xtlrwiki 页数与内容摘要；`wiki_changed` 只作如实报告
    # （GameKee 没变而 wiki 修订变了也必须建新代，本库从不跳过构建）
    wiki_pages: int = 0
    wiki_digest: Optional[str] = None
    wiki_changed: bool = False
    source_policy: Optional[str] = None
    source_mode: Optional[str] = None
    reasons: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def published_generation(self) -> Optional[str]:
        return self.generation

    def as_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "stage": self.stage,
            "generation": self.generation,
            "previous_generation": self.previous_generation,
            "listed": self.listed,
            "articles": self.articles,
            "added": self.added,
            "refetched": self.refetched,
            "reused": self.reused,
            "removed": self.removed,
            "failed": self.failed,
            "verified": self.verified,
            "discovered": self.discovered,
            "retained_discovered": self.retained_discovered,
            "done": self.done,
            "total": self.total,
            "last_verified": self.last_verified,
            "previous_last_verified": self.previous_last_verified,
            "last_attempt_at": self.last_attempt_at,
            "last_failure_at": self.last_failure_at,
            "elapsed_s": round(self.elapsed_s, 2),
            "error": self.error,
            "error_code": self.error_code,
            "retry_after": self.retry_after,
            "next_allowed_at": self.next_allowed_at,
            "old_generation_ready": self.old_generation_ready,
            "previous_unreadable": self.previous_unreadable,
            "first_build": self.first_build,
            "media_only": self.media_only,
            "partial_parse": self.partial_parse,
            "mode": self.mode,
            "degraded_reason": self.degraded_reason,
            "embed_reused": self.embed_reused,
            "embed_computed": self.embed_computed,
            "embed_failed": self.embed_failed,
            "wiki_pages": self.wiki_pages,
            "wiki_digest": self.wiki_digest,
            "wiki_changed": self.wiki_changed,
            "source_policy": self.source_policy,
            "source_mode": self.source_mode,
            "reasons": list(self.reasons),
        }


@dataclass
class PreparedStaging:
    """阶段 A 产出的未发布 staging 描述（不含 sqlite 连接，供阶段 B/C 使用）。"""

    staging_db: Path
    built_at: str
    last_verified: str
    listed: int
    expected_articles: int
    expected_chunks: int
    coverage: Dict[str, Any]
    source_verified: Dict[str, str]
    result: RefreshResult
    state: Dict[str, Any]
    previous_pointer: Optional[Dict[str, Any]]
    previous_schema_version: Optional[int]
    rag_items: List[Tuple[int, str, str]] = field(default_factory=list)  # (chunk_id, chunk_hash, embed_text)
    source_mode: str = what_source_policy.SOURCE_MODE_GAMEKEE_ONLY


# ---------------------------------------------------------------- 传输与锁


@dataclass
class FetchResponse:
    status: int
    body: bytes = b""
    headers: Dict[str, str] = field(default_factory=dict)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _url_allowed(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        return False
    if (parsed.hostname or "").lower() not in API_HOSTS:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    return port in (None, 443)


def _header(name: str, headers: Dict[str, str]) -> Optional[str]:
    for key, value in headers.items():
        if key.lower() == name:
            return value
    return None


def _retry_after_valid(seconds: Optional[float], now: datetime) -> Optional[float]:
    if seconds is None:
        return None
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    try:
        now + timedelta(seconds=value)
    except (OverflowError, ValueError):
        return None
    return value


def _retry_after_seconds(
    headers: Dict[str, str], *, now: Optional[datetime] = None
) -> Optional[float]:
    raw = _header("retry-after", headers)
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    try:
        numeric = float(text)
    except (TypeError, ValueError):
        numeric = None
    if numeric is not None:
        return _retry_after_valid(numeric, current)
    try:
        moment = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        return None
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    remaining = (moment - current).total_seconds()
    if not math.isfinite(remaining):
        return None
    if remaining <= 0:
        return 0.0
    return _retry_after_valid(remaining, current)


_LOCKS_GUARD = threading.Lock()
_ROOT_LOCKS: Dict[str, threading.Lock] = {}
_COMMIT_LOCKS: Dict[str, threading.Lock] = {}


def _root_lock(root: Path) -> threading.Lock:
    key = os.path.normcase(str(root.absolute()))
    with _LOCKS_GUARD:
        lock = _ROOT_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _ROOT_LOCKS[key] = lock
        return lock


def _commit_lock_for(root: Path) -> threading.Lock:
    key = os.path.normcase(str(root.absolute()))
    with _LOCKS_GUARD:
        lock = _COMMIT_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _COMMIT_LOCKS[key] = lock
        return lock


# ---------------------------------------------------------------- 主类


class WhatLibrary:
    """插件私有 `data_dir/what` 的代际资料库（双源，schema v3）。"""

    def __init__(
        self,
        root: Any,
        *,
        fetch: Optional[Callable[..., FetchResponse]] = None,
        clock: Optional[Callable[[], datetime]] = None,
        sleep: Optional[Callable[[float], None]] = None,
        request_interval: float = DEFAULT_REQUEST_INTERVAL,
        http_timeout: float = DEFAULT_HTTP_TIMEOUT,
        retry_sleeps: Tuple[float, ...] = DEFAULT_RETRY_SLEEPS,
        verify_ratio: float = DEFAULT_VERIFY_RATIO,
        page_limit: int = DEFAULT_PAGE_LIMIT,
        discovery_max_hops: int = DEFAULT_DISCOVERY_MAX_HOPS,
        discovery_budget: int = DEFAULT_DISCOVERY_BUDGET,
        connections_path: Optional[Path] = None,
        wiki_snapshot: Optional[Any] = None,
        wiki_client: Optional[Any] = None,
    ) -> None:
        self.root = Path(root)
        self._fetch = fetch
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._sleep = sleep or time.sleep
        self.request_interval = float(request_interval)
        self.http_timeout = float(http_timeout)
        self.retry_sleeps = tuple(float(x) for x in retry_sleeps)
        self.verify_ratio = float(verify_ratio)
        self.page_limit = int(page_limit)
        self.discovery_max_hops = int(discovery_max_hops)
        self.discovery_budget = int(discovery_budget)
        self._connections_path = connections_path
        # xtlrwiki 快照目录：显式给了就是调用方自管的目录（离线复跑/测试，只读不改写）；
        # 不给就用约定落点 `data_dir/what/wiki-snapshot`，`/st_update` 的后台阶段 A 会在
        # 这个目录上按修订采一轮三族快照（冷启动没有清单时从零抓齐）。采集用的客户端
        # 可以注入（测试用，`what_wiki_collect.WikiClient`），不给就按默认传输层现场建。
        self.wiki_snapshot_dir: Path = (
            Path(wiki_snapshot) if wiki_snapshot is not None else self.root / WIKI_SNAPSHOT_DIRNAME
        )
        self._wiki_snapshot_managed = wiki_snapshot is None
        self._wiki_client = wiki_client
        if self._wiki_snapshot_managed:
            manifest = self.wiki_snapshot_dir / "manifest.json"
            self.wiki_snapshot: Optional[Path] = self.wiki_snapshot_dir if manifest.is_file() else None
        else:
            self.wiki_snapshot = self.wiki_snapshot_dir

        self._lock = _root_lock(self.root)
        self._commit_lock = _commit_lock_for(self.root)
        self._opener: Optional[urllib.request.OpenerDirector] = None
        self._requests = 0

    # ------------------------------------------------------------ 只读

    def _open_validated_current(self) -> Tuple[sqlite3.Connection, Generation]:
        """读指针 → 开库 → 校验 schema 与篇数，返回未关闭的只读连接与其代。

        调用方负责 `conn.close()`；本函数只在返回前失败时自行关闭，绝不泄漏句柄。
        """
        pointer, pointer_state = self._read_pointer()
        if pointer_state == "missing":
            reason = "staging_only" if self._staging_present() else "no_generation"
            raise WhatLibraryUnavailable("pending", "还没有已发布的资料代", reason=reason)
        if pointer is None:
            raise WhatLibraryUnavailable("corrupt", "current.json 不可读", reason="pointer_invalid")

        generation = self._generation_from_pointer(pointer)
        try:
            conn = what_db.open_db(str(generation.db_path), readonly=True)
        except (sqlite3.Error, OSError) as exc:
            raise WhatLibraryUnavailable(
                "corrupt", f"库打不开: {generation.db_path.name}: {exc}", reason="open_failed"
            ) from exc

        try:
            schema_ver = self._check_generation(
                conn,
                expected_articles=generation.articles,
                allow_v1_upgrade=True,
                readable_versions=READABLE_SCHEMA_VERSIONS,
                pointer=pointer,
            )
            if schema_ver == 1:
                # 在线查询不开放未隔离/未建立连接的 v1 全文，也不报库损坏
                raise WhatLibraryUnavailable(
                    "pending",
                    "资料库结构已升级（v1→v2），请执行 /st_update 重建",
                    reason="schema_upgrade",
                )
        except BaseException:
            conn.close()
            raise
        return conn, generation

    def current_generation_info(self) -> Generation:
        """读取并校验当前指针及文件完整性，返回 Generation（不长期持连接）。"""
        conn, generation = self._open_validated_current()
        conn.close()
        return generation

    @contextmanager
    def open_current(self) -> Iterator[Tuple[sqlite3.Connection, Generation]]:
        """固定一个已发布代的只读连接（整次查询同代）。"""
        conn, generation = self._open_validated_current()
        try:
            yield conn, generation
        finally:
            conn.close()

    def _check_v3_source_policy(
        self,
        conn: sqlite3.Connection,
        *,
        pointer: Optional[Dict[str, Any]],
    ) -> None:
        """A5 开库策略校验：schema >= 3 时指针与 DB meta 必须同时匹配现役 SOURCE_POLICY。"""
        if pointer is not None and pointer.get("source_policy") != what_source_policy.SOURCE_POLICY:
            raise WhatLibraryUnavailable(
                "schema_upgrade",
                f"资料库指针来源策略不匹配（pointer={pointer.get('source_policy')!r}, "
                f"期望={what_source_policy.SOURCE_POLICY!r}），请执行 /st_update 重建",
                reason=what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
            )
        try:
            rows = conn.execute(
                "SELECT key, value FROM meta WHERE key IN ('source_policy', 'source_mode')"
            ).fetchall()
        except sqlite3.Error as exc:
            raise WhatLibraryUnavailable(
                "schema_upgrade",
                f"资料库缺少可用的来源策略元数据（{exc}），请执行 /st_update 重建",
                reason=what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
            ) from exc
        meta_vals: Dict[str, Any] = {}
        for row in rows:
            try:
                meta_vals[str(row[0])] = json.loads(row[1])
            except (TypeError, ValueError) as exc:
                raise WhatLibraryUnavailable(
                    "corrupt",
                    f"资料库 meta[{row[0]!r}] JSON 损坏: {exc}",
                    reason="meta_invalid",
                ) from exc
        db_policy = meta_vals.get("source_policy")
        if db_policy != what_source_policy.SOURCE_POLICY:
            raise WhatLibraryUnavailable(
                "schema_upgrade",
                f"资料库来源策略不匹配（db={db_policy!r}, "
                f"期望={what_source_policy.SOURCE_POLICY!r}），请执行 /st_update 重建",
                reason=what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
            )
        db_mode = meta_vals.get("source_mode")
        if db_mode is not None and db_mode not in what_source_policy.ALLOWED_SOURCE_MODES:
            raise WhatLibraryUnavailable(
                "schema_upgrade",
                f"资料库 source_mode 非法（{db_mode!r}），请执行 /st_update 重建",
                reason=what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
            )
        if pointer is not None:
            ptr_mode = pointer.get("source_mode")
            if ptr_mode is not None and db_mode is not None and ptr_mode != db_mode:
                raise WhatLibraryUnavailable(
                    "schema_upgrade",
                    f"指针与资料库 source_mode 不一致（pointer={ptr_mode!r}, db={db_mode!r}），"
                    "请执行 /st_update 重建",
                    reason=what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
                )

    def _check_generation(
        self,
        conn: sqlite3.Connection,
        *,
        expected_articles: Optional[int] = None,
        allow_v1_upgrade: bool = False,
        readable_versions: Optional[Tuple[int, ...]] = None,
        pointer: Optional[Dict[str, Any]] = None,
    ) -> int:
        """校验库的 schema 版本、篇数及（v3+）来源策略，返回实际版本。

        `readable_versions` 是只读侧的显式白名单；不给就只认当前
        `what_db.SCHEMA_VERSION`（发布校验走这条路，绝不放宽）。
        `allow_v1_upgrade` 是历史口径，等价于把 v1 号也加进白名单。
        """
        try:
            row = conn.execute("PRAGMA user_version").fetchone()
        except sqlite3.Error as exc:
            raise WhatLibraryUnavailable("corrupt", f"PRAGMA 读取失败: {exc}", reason="pragma_failed") from exc
        try:
            version = int(row[0]) if row else -1
        except (TypeError, ValueError):
            version = -1
        if readable_versions is None:
            allowed = (1, what_db.SCHEMA_VERSION) if allow_v1_upgrade else (what_db.SCHEMA_VERSION,)
        else:
            allowed = tuple(readable_versions)
            if allow_v1_upgrade and 1 not in allowed:
                allowed = (1, *allowed)
        if version not in allowed:
            raise WhatLibraryUnavailable(
                "corrupt",
                f"库 schema 版本 {version} != 期望 {what_db.SCHEMA_VERSION}",
                reason="schema_version",
            )
        if expected_articles is not None:
            try:
                count = int(conn.execute("SELECT COUNT(*) FROM article").fetchone()[0])
            except sqlite3.Error as exc:
                raise WhatLibraryUnavailable("corrupt", f"库读取失败: {exc}", reason="read_failed") from exc
            if count != int(expected_articles):
                raise WhatLibraryUnavailable(
                    "corrupt",
                    f"库内篇数 {count} != 指针声明 {expected_articles}",
                    reason="article_count",
                )
        ptr_ver = _as_int(pointer.get("schema_version")) if pointer is not None else None
        if (
            version >= what_source_policy.EXPECTED_DB_USER_VERSION
            or (ptr_ver is not None and ptr_ver >= what_source_policy.EXPECTED_DB_USER_VERSION)
        ):
            self._check_v3_source_policy(conn, pointer=pointer)
        return version

    def restore_v1_backup(self) -> Generation:
        """回退工具：校验 `current.v1.bak.json` 及其指向的 v1 库后原子还原 `current.json`。"""
        if not self._lock.acquire(blocking=False):
            raise WhatLibraryError("有刷新正在运行，禁止并发回退指针")
        try:
            bak_path = self.root / V1_BACKUP_POINTER_NAME
            if not bak_path.is_file():
                raise WhatLibraryError(f"未找到 v1 指针备份：{bak_path}")
            try:
                bak_payload = json.loads(bak_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise WhatLibraryError(f"v1 指针备份损坏: {exc}") from exc
            if not isinstance(bak_payload, dict) or not bak_payload.get("db_file"):
                raise WhatLibraryError("v1 指针备份缺少 db_file")
            db_name = str(bak_payload["db_file"])
            if not _GENERATION_FILE_RE.match(db_name) or Path(db_name).name != db_name:
                raise WhatLibraryError(f"v1 指针备份 db_file 非法: {db_name!r}")
            db_path = self.root / db_name
            if not db_path.is_file():
                raise WhatLibraryError(f"v1 备份指向的库文件已缺失: {db_name}")
            conn = what_db.open_db(str(db_path), readonly=True)
            try:
                ver = self._check_generation(
                    conn,
                    expected_articles=_as_int(bak_payload.get("articles")),
                    allow_v1_upgrade=True,
                )
                if ver != 1:
                    raise WhatLibraryError(f"备份目标库版本不是 v1: {ver}")
            finally:
                conn.close()
            with self._commit_lock:
                raw_bak_bytes = bak_path.read_bytes()
                tmp_restore = self.root / f".{POINTER_NAME}.{os.getpid()}.restore.tmp"
                with open(tmp_restore, "wb") as rf:
                    rf.write(raw_bak_bytes)
                    rf.flush()
                    os.fsync(rf.fileno())
                os.replace(tmp_restore, self.root / POINTER_NAME)
            return self._generation_from_pointer(bak_payload)
        finally:
            self._lock.release()

    # ------------------------------------------------------------ 同步刷新（或分段租约）

    def acquire_write_lease(self) -> bool:
        return self._lock.acquire(blocking=False)

    def release_write_lease(self) -> None:
        self._lock.release()

    def refresh(
        self,
        *,
        cancel: Any = None,
        should_stop: Optional[Callable[[], bool]] = None,
        progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        full: bool = False,
    ) -> RefreshResult:
        """同步全流程（抓取 → 建库 → 校验 → 提交指针），兼容阶段 2 词面与测试调用。

        本入口只读本地 xtlrwiki 快照，**不联网采集**：需要采集的是 `/st_update`
        后台支路的 `prepare_staging_with_lease`（它自己会先刷新约定快照目录）。
        离线复核与既有测试因此不会因为一次刷新就去抓整站 wiki。
        """
        started = time.monotonic()
        attempt_at = self._now_iso()
        token = _as_cancel(cancel)
        emit = progress or (lambda _event: None)

        if not self._lock.acquire(blocking=False):
            pointer, pointer_state = self._read_pointer()
            return RefreshResult(
                status=STATUS_FAILED,
                stage="lock",
                previous_generation=self._pointer_generation(pointer) if pointer else None,
                old_generation_ready=pointer_state == "ok",
                first_build=pointer_state == "missing",
                last_attempt_at=attempt_at,
                error="已有刷新在进行",
                error_code="refresh_in_progress",
                elapsed_s=time.monotonic() - started,
            )
        try:
            prep, early_result = self._prepare_staging_locked(
                token=token,
                should_stop=should_stop,
                emit=emit,
                full=full,
                attempt_at=attempt_at,
                started=started,
                collect_wiki=False,
            )
            if prep is None:
                return early_result
            return self._commit_staging_locked(
                prep,
                token=token,
                should_stop=should_stop,
                emit=emit,
                started=started,
            )
        finally:
            self._lock.release()

    def prepare_staging_with_lease(
        self,
        *,
        cancel: Any = None,
        should_stop: Optional[Callable[[], bool]] = None,
        progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        full: bool = False,
    ) -> Tuple[Optional[PreparedStaging], RefreshResult]:
        """在调用方已持 `acquire_write_lease()` 的前提下运行阶段 A，**不提交指针**。

        这是 `/st_update` 的后台支路：先在约定快照目录按修订采一轮 xtlrwiki（同修订
        复用已验正文、只拉变更页），再拉 GameKee 并建双源 staging。采集失败或清单
        不完整都整代失败——不发布 GameKee 单源库，也不动旧代。
        """
        started = time.monotonic()
        attempt_at = self._now_iso()
        token = _as_cancel(cancel)
        emit = progress or (lambda _event: None)
        return self._prepare_staging_locked(
            token=token,
            should_stop=should_stop,
            emit=emit,
            full=full,
            attempt_at=attempt_at,
            started=started,
            collect_wiki=True,
        )

    def commit_prepared_with_lease(
        self,
        prep: PreparedStaging,
        *,
        cancel: Any = None,
        should_stop: Optional[Callable[[], bool]] = None,
        progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        faiss_staging_path: Optional[Path] = None,
        mode: str = "lexical_only",
        degraded_reason: Optional[str] = None,
        embed_fingerprint: Optional[Dict[str, Any]] = None,
        embed_reused: int = 0,
        embed_computed: int = 0,
        embed_failed: int = 0,
    ) -> RefreshResult:
        """在调用方已持 `acquire_write_lease()` 的前提下运行阶段 C，进入 `commit_lock` 一次切代。"""
        token = _as_cancel(cancel)
        emit = progress or (lambda _event: None)
        prep.result.mode = mode
        prep.result.degraded_reason = degraded_reason
        prep.result.embed_reused = embed_reused
        prep.result.embed_computed = embed_computed
        prep.result.embed_failed = embed_failed
        return self._commit_staging_locked(
            prep,
            token=token,
            should_stop=should_stop,
            emit=emit,
            started=time.monotonic(),
            faiss_staging_path=faiss_staging_path,
            mode=mode,
            degraded_reason=degraded_reason,
            embed_fingerprint=embed_fingerprint or {},
        )

    # ------------------------------------------------------------ 阶段 A（抓库与备库）

    def _prepare_staging_locked(
        self,
        *,
        token: RefreshCancel,
        should_stop: Optional[Callable[[], bool]],
        emit: Callable[[Dict[str, Any]], None],
        full: bool,
        attempt_at: str,
        started: float,
        collect_wiki: bool,
    ) -> Tuple[Optional[PreparedStaging], RefreshResult]:
        result = RefreshResult(
            status=STATUS_FAILED,
            last_attempt_at=attempt_at,
            first_build=True,
        )
        self._requests = 0
        state = self._read_state()
        reasons: List[Dict[str, Any]] = []
        previous: Optional[Generation] = None
        existing: Dict[int, Dict[str, Any]] = {}
        prev_pointer: Optional[Dict[str, Any]] = None
        prev_schema_ver: Optional[int] = None
        self._parts = _RefreshParts(token=token, should_stop=should_stop, emit=emit, reasons=reasons)

        try:
            previous, existing, result.old_generation_ready, prev_pointer, prev_schema_ver = self.load_previous_with_meta()
            result.previous_generation = previous.name if previous else None
            result.previous_last_verified = previous.last_verified if previous else None
            result.previous_unreadable = previous is not None and not result.old_generation_ready
            result.first_build = previous is None

            self._touch_state(state, last_attempt_at=attempt_at)

            until, remaining = self._cooldown_until(state)
            if until is not None and remaining > 0:
                raise _Stop(
                    "cooldown",
                    f"上次限流冷却未到点（最早 {until.isoformat()}，还差 {remaining:.0f}s）",
                    stage="cooldown",
                    retry_after=remaining,
                )

            # 0) 运营更新支路先刷 xtlrwiki 快照：约定目录按修订采一轮三族（同修订不重抓
            #    正文），冷启动没有清单时从零抓齐。放在 GameKee 拉取之前——wiki 采不到就
            #    整代失败，不值得先消耗 GameKee 的请求预算。
            if collect_wiki:
                self._collect_wiki_snapshot()

            # 1) 目录树 + 清单 + 首页/indexV2/CDK（仅在 /st_update 期间拉取）
            result.stage = "tree"
            tree_rows, tree_by_cid, tree_paths_by_cid = self._fetch_tree()
            result.stage = "list"
            listing = self._fetch_list()

            result.stage = "home"
            home_items, home_cids = self._fetch_home_index()
            result.stage = "index_v2"
            v2_data = self._fetch_index_v2()
            home_items.extend(v2_data["home_items"])
            home_cids.update(v2_data["cids"])

            result.stage = "cdk"
            cdk_verified_at = self._now_iso()
            cdks = self._fetch_cdks(v2_data["servers"], verified_at=cdk_verified_at)

            # 取消 how_owned 6 页排除：全部 type ∈ {2, 4, 17} 进入目标集
            targets = sorted(
                cid for cid, row in listing["rows"].items() if int(row["type"]) in TYPE_ALLOWED
            )
            excluded_type = len(listing["rows"]) - len(targets)
            if not targets:
                raise _Stop("no_targets", "清单里没有可入库条目（type∈{2,4,17} 全被排除）", stage="list")

            result.listed = len(targets)
            target_set = set(targets)

            # 2) 增量计划（仅对权威清单 targets）
            plan: Dict[int, str] = {}
            for cid in targets:
                stored = existing.get(cid)
                observed = listing["rows"][cid].get("updated_at")
                if stored is None or full:
                    plan[cid] = "added" if stored is None else "refetched"
                    continue
                if observed is None:
                    plan[cid] = "refetched"
                    continue
                if _as_int(stored.get("list_updated_at")) != _as_int(observed):
                    plan[cid] = "refetched"
                    continue
                plan[cid] = "reuse"

            # 3) 复用旧代原文（含 v1→v2 迁移重编：只解包清单依然在列的条目，不计入等戳抽验外的网络省略）
            reused_articles: Dict[int, Any] = {}
            for cid in [c for c, kind in plan.items() if kind == "reuse"]:
                try:
                    article = self.reuse_article(
                        existing[cid],
                        tree_by_cid,
                        listing["rows"][cid],
                        tree_paths=tree_paths_by_cid.get(cid),
                    )
                    self._guard_article(article, cid=cid, stage="reuse")
                except Exception as exc:
                    plan[cid] = "refetched"
                    reasons.append(
                        {"code": "reuse_failed", "content_id": cid, "detail": f"{type(exc).__name__}: {exc}"}
                    )
                    continue
                reused_articles[cid] = article

            # 4) 等戳轮换抽验
            candidates = sorted(cid for cid, kind in plan.items() if kind == "reuse")
            sample_ids, next_cursor = self.sample_slice(candidates, _as_int(state.get("rotation_cursor")))
            state["rotation_cursor"] = next_cursor

            to_fetch = sorted(set(cid for cid, kind in plan.items() if kind != "reuse") | set(sample_ids))
            self._parts.plan = plan
            self._parts.sample_ids = set(sample_ids)
            self._parts.to_fetch = to_fetch
            self._parts.reused_articles = reused_articles

            result.total = len(to_fetch)
            fetched: Dict[int, Any] = {}

            # 5) 抓取清单新增/变更/抽验详情
            result.stage = "detail"
            emit({"stage": "detail", "done": 0, "total": result.total, "label": "detail"})

            def fetch_into(ids: List[int]) -> None:
                for cid in ids:
                    if cid in fetched:
                        continue
                    self._check_cancel()
                    try:
                        data = self._fetch_detail(cid)
                    except _Stop as stop:
                        if stop.content_id is None:
                            stop.content_id = cid
                        raise
                    article = what_parse.parse_raw_dir_entry(
                        {"code": 0, "msg": "", "data": data},
                        tree_path=(tree_by_cid.get(cid) or {}).get("path"),
                        list_item=listing["rows"].get(cid),
                        list_updated_at=(listing["rows"].get(cid) or {}).get("updated_at"),
                    )
                    if int(article.content_id) != int(cid):
                        raise _Stop(
                            "detail_id_mismatch",
                            f"清单 {cid} 返回的 content_id={article.content_id}",
                            stage="detail",
                            content_id=cid,
                        )
                    self._guard_article(article, cid=cid, stage="detail")
                    fetched[cid] = article
                    result.done = len(fetched)
                    emit(
                        {
                            "stage": "detail",
                            "done": len(fetched),
                            "total": max(result.total, len(fetched)),
                            "label": str(cid),
                        }
                    )

            fetch_into(to_fetch)

            # 等戳异文升级：把其余未抓复用篇一并抓齐
            escalated = False
            for cid in sample_ids:
                old_hash = (existing.get(cid) or {}).get("raw_sha256")
                if old_hash and fetched[cid].raw_sha256 != old_hash:
                    escalated = True
                    reasons.append(
                        {
                            "code": "equal_stamp_hash_mismatch",
                            "content_id": cid,
                            "detail": "updated_at 未变但原文 hash 已变化，本轮补抓全部其余等戳条目",
                        }
                    )
                    break
            if escalated:
                remaining_reuse = [c for c in candidates if c not in fetched]
                if remaining_reuse:
                    reasons[-1]["promoted"] = list(remaining_reuse)
                    result.total = len(set(to_fetch) | set(remaining_reuse))
                    fetch_into(remaining_reuse)
                reused_articles.clear()

            # 6) 站内受限链接发现（2 跳、每代上限 discovery_budget）＋ 预算外旧发现保留（不误删！）
            result.stage = "assemble"
            result.done = 0
            result.total = 0
            discovery_sources: Dict[int, str] = {cid: "manifest" for cid in target_set}
            primary_articles_map: Dict[int, Any] = {}
            for cid in targets:
                art = fetched.get(cid) or reused_articles.get(cid)
                if art is None:
                    raise _Stop("internal", f"目标 {cid} 既未抓取也无可复用行", stage="assemble", content_id=cid)
                primary_articles_map[cid] = art

            seed_cids: Set[int] = set(home_cids) | set(tree_by_cid.keys())
            for art in primary_articles_map.values():
                for lk in art.links:
                    if lk.link_kind == "internal_article" and lk.target_cid:
                        seed_cids.add(int(lk.target_cid))
            discovered_queue = sorted(seed_cids - target_set)
            visited_discovered: Set[int] = set(target_set)
            discovered_articles: Dict[int, Any] = {}
            frontier = list(discovered_queue)
            hops = 0
            pending_over_budget = 0

            while frontier and hops < self.discovery_max_hops:
                next_frontier: List[int] = []
                for dcid in frontier:
                    if dcid in visited_discovered:
                        continue
                    visited_discovered.add(dcid)
                    if len(discovered_articles) >= self.discovery_budget:
                        pending_over_budget += 1
                        continue
                    self._check_cancel()
                    stored_disc = existing.get(dcid)
                    if stored_disc is not None and not full:
                        try:
                            dart = self.reuse_article(
                                stored_disc, tree_by_cid, {}, tree_paths=tree_paths_by_cid.get(dcid)
                            )
                            self._guard_article(dart, cid=dcid, stage="discovery_reuse")
                            discovered_articles[dcid] = dart
                            discovery_sources[dcid] = "link_discovered"
                        except Exception:
                            stored_disc = None
                    if dcid not in discovered_articles:
                        try:
                            ddata = self._fetch_detail(dcid)
                        except _Stop as stop:
                            if stop.code in ("http_status",) and "404" in stop.detail:
                                continue
                            raise
                        dart = what_parse.parse_raw_dir_entry(
                            {"code": 0, "msg": "", "data": ddata},
                            tree_path=(tree_by_cid.get(dcid) or {}).get("path"),
                        )
                        if dart.status in PARSE_RETAINED_STATUSES and dart.entity_name_source != "missing":
                            discovered_articles[dcid] = dart
                            discovery_sources[dcid] = "link_discovered"
                            for lk in dart.links:
                                if lk.link_kind == "internal_article" and lk.target_cid and int(lk.target_cid) not in visited_discovered:
                                    next_frontier.append(int(lk.target_cid))
                frontier = next_frontier
                hops += 1

            # 预算外未复核的「上代 link_discovered」文章：保留原文、来源与旧核验时间，不算已删除！
            retained_extra: Dict[int, Any] = {}
            for old_cid, old_row in existing.items():
                if old_cid in target_set or old_cid in discovered_articles:
                    continue
                if old_row.get("discovery_source") in ("link_discovered", "link_discovered_retained"):
                    try:
                        rart = self.reuse_article(old_row, tree_by_cid, {}, tree_paths=tree_paths_by_cid.get(old_cid))
                        self._guard_article(rart, cid=old_cid, stage="retained_discovered")
                        retained_extra[old_cid] = rart
                        discovery_sources[old_cid] = "link_discovered_retained"
                    except Exception:
                        pass

            # 仅权威清单中消失（非 link_discovered）才计为 removed
            old_manifest_ids = {
                cid for cid, r in existing.items() if r.get("discovery_source", "manifest") == "manifest"
            }
            result.removed = len(old_manifest_ids - target_set)
            result.discovered = len(discovered_articles)
            result.retained_discovered = len(retained_extra)

            all_articles: List[Any] = [
                *[primary_articles_map[cid] for cid in targets],
                *[discovered_articles[cid] for cid in sorted(discovered_articles)],
                *[retained_extra[cid] for cid in sorted(retained_extra)],
            ]

            self._count_buckets(result, plan, sample_ids, fetched, existing, escalated)
            if result.added + result.refetched + result.reused + result.verified != len(targets):
                raise _Stop(
                    "internal",
                    "入库分桶与清单数不一致",
                    stage="assemble",
                )

            result.media_only = sum(1 for a in all_articles if a.status == what_parse.STATUS_MEDIA_ONLY)
            result.partial_parse = sum(1 for a in all_articles if a.status == what_parse.STATUS_PARTIAL)

            # 6.5) xtlrwiki 本地快照（只读、零网络）。约定目录在阶段 A 开头已经按修订
            #      采过（`_collect_wiki_snapshot`）；显式给了快照目录就只读它。两者都没有
            #      时（低层 `refresh()`）这一代仍是 GameKee 单源，不猜、不联网采集。
            wiki_pages: List[Any] = []
            wiki_info: Dict[str, Any] = {}
            if self.wiki_snapshot is not None:
                result.stage = "wiki"
                result.done = 0
                result.total = 0
                emit({"stage": "wiki", "done": 0, "total": 1, "label": "wiki"})
                wiki_pages, wiki_info = self.load_wiki_pages()
                result.wiki_pages = len(wiki_pages)
                result.wiki_digest = wiki_info["digest"]
                result.wiki_changed = self._wiki_digest_changed(wiki_info["digest"])
                reasons.append({"code": "wiki_snapshot", **wiki_info["summary"]})

            coverage = {
                "list_pages": listing["pages"],
                "list_total": listing["total"],
                "target_count": len(targets),
                "excluded_type": excluded_type,
                "excluded_how_owned": 0,
                "discovered": len(discovered_articles),
                "retained_discovered": len(retained_extra),
                "discovery_pending_budget": pending_over_budget,
                "only_in_tree": sorted(set(tree_by_cid) - set(listing["rows"])),
                "list_page_meta": listing["page_meta"],
                "servers": v2_data["servers"],
                "cdks": len(cdks),
                "wiki_pages": len(wiki_pages),
                "wiki_digest": wiki_info.get("digest"),
                "wiki_namespaces": wiki_info.get("summary", {}).get("namespaces", {}),
            }
            self._parts.listing = coverage
            reasons.append(
                {
                    "code": "manifest",
                    "list_pages": listing["pages"],
                    "list_total": listing["total"],
                    "targets": len(targets),
                    "excluded_type": excluded_type,
                    "discovered": len(discovered_articles),
                    "retained_discovered": len(retained_extra),
                    "wiki_pages": len(wiki_pages),
                }
            )

            # 7) 写 staging 并做完备校验
            source_mode = (
                what_source_policy.SOURCE_MODE_DUAL
                if wiki_pages
                else what_source_policy.SOURCE_MODE_GAMEKEE_ONLY
            )
            result.source_policy = what_source_policy.SOURCE_POLICY
            result.source_mode = source_mode
            result.stage = "build"
            result.done = 0
            result.total = 0
            emit({"stage": "build", "done": 0, "total": len(all_articles), "label": "build"})
            built_at = self._now_iso()
            self._parts.built_at = built_at
            try:
                staging_path, expected_chunks, expected_rag_chunks, rag_items = self.build_staging(
                    all_articles,
                    tree_rows,
                    listing,
                    len(targets),
                    built_at,
                    full,
                    result.first_build,
                    cdks=cdks,
                    home_items=home_items,
                    discovery_sources=discovery_sources,
                    trad_notice_cids=v2_data["trad_notice_cids"],
                    wiki_pages=wiki_pages,
                    wiki_digest=wiki_info.get("digest"),
                )
            except what_source_policy.SourcePolicyError as exc:
                raise _Stop(exc.code, exc.detail, stage="build") from exc
            except what_db.IdentityAmbiguityError as exc:
                # 未决主体映射：整代不发布，旧指针不动（计划 §7 阶段 4）
                raise _Stop(
                    "identity_ambiguous",
                    f"两源合库出现 {len(exc.ambiguities)} 条未决主体映射，本代不发布",
                    stage="build",
                ) from exc
            except what_db.GiftLinkError as exc:
                raise _Stop(
                    "gift_link_failed",
                    f"{len(exc.unresolved)} 条礼物关系无法按道具 ID 唯一关联，本代不发布",
                    stage="build",
                ) from exc
            except (sqlite3.Error, OSError) as exc:
                raise _Stop(
                    "build_failed",
                    f"写 staging 库失败: {type(exc).__name__}: {exc}",
                    stage="build",
                ) from exc

            result.stage = "verify"
            result.done = 0
            result.total = 0
            emit({"stage": "verify", "done": 0, "total": 1, "label": "verify"})
            # 发布校验只认当前 schema：v3 是唯一可发布的版本，这里不放宽
            self.verify_staging(
                staging_path,
                expected_articles=len(all_articles) + len(wiki_pages),
                expected_chunks=expected_chunks,
                expected_rag_chunks=expected_rag_chunks,
                source_mode=source_mode,
            )

            last_verified = self._now_iso()
            source_verified = {
                "wiki": last_verified,
                "cdk": cdk_verified_at,
                "pool": last_verified,
            }
            prep = PreparedStaging(
                staging_db=staging_path,
                built_at=built_at,
                last_verified=last_verified,
                listed=len(targets),
                expected_articles=len(all_articles) + len(wiki_pages),
                expected_chunks=expected_chunks,
                coverage=coverage,
                source_verified=source_verified,
                result=result,
                state=state,
                previous_pointer=prev_pointer,
                previous_schema_version=prev_schema_ver,
                rag_items=rag_items,
                source_mode=source_mode,
            )
            return prep, result

        except _Cancelled:
            result.status = STATUS_CANCELLED
            result.error = "已取消，未发布新代"
            result.error_code = "cancelled"
            result.last_verified = previous.last_verified if previous else None
            result.stage = result.stage or "cancel"
            self._touch_state(state, last_failure_at=None)
            self._finish(result, reasons, started)
            return None, result

        except _Stop as stop:
            result.status = STATUS_FAILED
            result.stage = stop.stage or (result.stage or "unknown")
            result.error_code = stop.code
            result.error = stop.detail
            result.failed = 1 if stop.content_id is not None else 0
            reasons.append(
                {"code": stop.code, "detail": stop.detail, "stage": stop.stage, "content_id": stop.content_id}
            )
            retry_after = _retry_after_valid(stop.retry_after, self._now())
            if retry_after is not None:
                result.retry_after = retry_after
                result.next_allowed_at = (self._now() + timedelta(seconds=retry_after)).isoformat()
            elif stop.code == "rate_limited":
                # 上游未给合法 Retry-After 时保留 result.retry_after=None，但仍写 30 分钟冷却截止时间
                result.next_allowed_at = (self._now() + timedelta(seconds=NO_RETRY_AFTER_COOLDOWN)).isoformat()
            result.last_failure_at = self._now_iso()
            result.last_verified = previous.last_verified if previous else None
            self._touch_state(
                state,
                last_failure_at=result.last_failure_at,
                last_error=stop.code,
                next_allowed_at=result.next_allowed_at,
            )
            self._finish(result, reasons, started)
            return None, result

        except _VerifyFailed as vfail:
            result.status = STATUS_FAILED
            result.stage = "verify"
            result.error_code = "verify_failed"
            result.error = str(vfail)
            result.last_failure_at = self._now_iso()
            result.last_verified = previous.last_verified if previous else None
            reasons.append({"code": "verify_failed", "detail": str(vfail)})
            self._touch_state(state, last_failure_at=result.last_failure_at, last_error=str(vfail))
            self._finish(result, reasons, started)
            return None, result

        except Exception as exc:
            result.status = STATUS_FAILED
            result.error_code = "internal"
            result.error = f"{type(exc).__name__}: {exc}"
            result.last_failure_at = self._now_iso()
            result.last_verified = previous.last_verified if previous else None
            reasons.append({"code": "internal", "detail": result.error})
            self._finish(result, reasons, started)
            return None, result

    # ------------------------------------------------------------ 阶段 C（单锁互斥提交）

    def _commit_staging_locked(
        self,
        prep: PreparedStaging,
        *,
        token: RefreshCancel,
        should_stop: Optional[Callable[[], bool]],
        emit: Callable[[Dict[str, Any]], None],
        started: float,
        faiss_staging_path: Optional[Path] = None,
        mode: str = "lexical_only",
        degraded_reason: Optional[str] = None,
        embed_fingerprint: Optional[Dict[str, Any]] = None,
    ) -> RefreshResult:
        result = prep.result
        state = prep.state
        reasons = self._parts.reasons

        try:
            self._check_cancel()
            fp_dict = embed_fingerprint or {}
            if mode == "hybrid":
                if faiss_staging_path is None or not faiss_staging_path.is_file():
                    raise _Stop(
                        "faiss_invalid",
                        "hybrid 模式缺少有效的 staging FAISS 索引文件",
                        stage="publish",
                    )
                dim = _as_int(fp_dict.get("dim"))
                if dim is None or dim <= 0:
                    raise _Stop(
                        "faiss_invalid",
                        f"hybrid 模式缺少有效的向量维度: {fp_dict.get('dim')!r}",
                        stage="publish",
                    )
                import what_embed

                try:
                    what_embed.validate_staging_faiss(
                        faiss_staging_path,
                        expected_ids={int(item[0]) for item in prep.rag_items},
                        expected_dim=dim,
                    )
                except Exception as exc:
                    raise _Stop(
                        "faiss_invalid",
                        f"staging FAISS 索引校验失败: {type(exc).__name__}: {exc}",
                        stage="publish",
                    ) from exc

            generation, published_db = self._deliver_generation(prep.staging_db)
            faiss_name: Optional[str] = None
            if faiss_staging_path is not None and faiss_staging_path.is_file():
                faiss_target = self.root / f"{generation}.faiss"
                try:
                    os.link(faiss_staging_path, faiss_target)
                    faiss_name = faiss_target.name
                finally:
                    try:
                        faiss_staging_path.unlink()
                    except OSError:
                        pass

            # 预写临时指针，然后在 commit_lock 内做最终取消检查与原子 os.replace
            pointer_payload: Dict[str, Any] = {
                "schema": POINTER_SCHEMA,
                "generation": generation,
                "db_file": published_db.name,
                "built_at": prep.built_at,
                "last_verified": prep.last_verified,
                "articles": prep.expected_articles,
                "listed": prep.listed,
                "coverage": prep.coverage,
                "mode": mode,
                "degraded_reason": degraded_reason,
                "faiss_file": faiss_name,
                "embed_fingerprint": fp_dict,
                "source_verified": prep.source_verified,
                "schema_version": what_db.SCHEMA_VERSION,
                "source_policy": what_source_policy.SOURCE_POLICY,
                "source_mode": prep.source_mode,
            }

            tmp_ptr = self.root / f".{POINTER_NAME}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp_ptr, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(pointer_payload, ensure_ascii=False, indent=1))
                fh.flush()
                os.fsync(fh.fileno())

            # 临界区：先检查取消，再备份 v1 指针，再 os.replace，最后才置 pointer_written=True
            with self._commit_lock:
                if token.is_cancelled() or (should_stop is not None and should_stop()):
                    try:
                        tmp_ptr.unlink()
                    except OSError:
                        pass
                    raise _Cancelled()
                if (
                    prep.previous_schema_version == 1
                    and (self.root / POINTER_NAME).is_file()
                    and not (self.root / V1_BACKUP_POINTER_NAME).exists()
                ):
                    raw_v1_bytes = (self.root / POINTER_NAME).read_bytes()
                    tmp_bak = self.root / f".{V1_BACKUP_POINTER_NAME}.{os.getpid()}.tmp"
                    with open(tmp_bak, "wb") as bf:
                        bf.write(raw_v1_bytes)
                        bf.flush()
                        os.fsync(bf.fileno())
                    os.replace(tmp_bak, self.root / V1_BACKUP_POINTER_NAME)
                os.replace(tmp_ptr, self.root / POINTER_NAME)
                self._parts.pointer_written = True

            # 到此为止指针已原子生效！后续通知/状态写入报错只记 warning，绝不倒改发布结果
            result.status = STATUS_PUBLISHED
            result.stage = "publish"
            result.generation = generation
            result.articles = prep.expected_articles
            result.last_verified = prep.last_verified
            result.mode = mode
            result.degraded_reason = degraded_reason
            result.source_policy = what_source_policy.SOURCE_POLICY
            result.source_mode = prep.source_mode
            result.done = result.total

            try:
                emit({"stage": "publish", "done": 1, "total": 1, "label": generation})
            except Exception as exc:
                reasons.append({"code": "post_publish_emit_warn", "detail": str(exc)})
            try:
                self._touch_state(
                    state,
                    last_verified=prep.last_verified,
                    last_failure_at=None,
                    last_error=None,
                    next_allowed_at=None,
                )
            except Exception as exc:
                reasons.append({"code": "post_publish_state_warn", "detail": str(exc)})
            self._finish(result, reasons, started)
            return result

        except _Cancelled:
            result.status = STATUS_CANCELLED
            result.error = "已取消，未发布新代"
            result.error_code = "cancelled"
            result.last_verified = result.previous_last_verified
            if self._parts.delivered_db is not None:
                reasons.append(
                    {
                        "code": "unpublished_db",
                        "db": str(self._parts.delivered_db),
                        "detail": "代文件已交付但指针未推进，可人工清理",
                    }
                )
            result.stage = result.stage or "cancel"
            self._touch_state(state, last_failure_at=None)
            self._finish(result, reasons, started)
            return result

        except _Stop as stop:
            result.status = STATUS_FAILED
            result.stage = stop.stage or "publish"
            result.error_code = stop.code
            result.error = stop.detail
            result.last_failure_at = self._now_iso()
            result.last_verified = result.previous_last_verified
            reasons.append({"code": stop.code, "detail": stop.detail, "stage": result.stage})
            self._finish(result, reasons, started)
            return result

        except Exception as exc:
            if self._parts.pointer_written:
                result.status = STATUS_PUBLISHED
                reasons.append({"code": "post_publish_warn", "detail": f"{type(exc).__name__}: {exc}"})
                self._finish(result, reasons, started)
                return result
            result.status = STATUS_FAILED
            result.stage = "publish"
            result.error_code = "publish_failed"
            result.error = f"{type(exc).__name__}: {exc}"
            result.last_failure_at = self._now_iso()
            result.last_verified = result.previous_last_verified
            reasons.append({"code": "publish_failed", "detail": result.error})
            self._finish(result, reasons, started)
            return result

    # ------------------------------------------------------------ 拉取细节

    def _fetch_tree(self) -> Tuple[List[Dict[str, Any]], Dict[int, Dict[str, Any]], Dict[int, List[str]]]:
        payload = self._get_json(TREE_PATH, max_bytes=MAX_MANIFEST_BYTES, stage="tree")
        data = payload.get("data")
        if not isinstance(data, list) or not data:
            raise _Stop("contract_drift", "treesByPidV1 的 data 不是非空数组", stage="tree")

        rows: List[Dict[str, Any]] = []
        by_cid: Dict[int, Dict[str, Any]] = {}
        paths_by_cid: Dict[int, List[str]] = {}

        def walk(nodes: Any, path: str) -> None:
            if not isinstance(nodes, list):
                raise _Stop("contract_drift", f"目录树 child 不是数组（{path or '/'}）", stage="tree")
            for idx, node in enumerate(nodes):
                if not isinstance(node, dict):
                    raise _Stop("contract_drift", f"目录树节点不是对象（{path or '/'}）", stage="tree")
                name = node.get("name")
                if not isinstance(name, str) or not name:
                    raise _Stop("contract_drift", f"目录树节点缺少 name（{path or '/'}）", stage="tree")
                here = f"{path}/{name}"
                node_id = _as_int(node.get("id"))
                if node_id is None:
                    raise _Stop("contract_drift", f"目录树节点缺少 id（{here}）", stage="tree")
                cid = _as_int(node.get("content_id"))
                parent = _as_int(node.get("pid"))
                rows.append(
                    {
                        "entry_id": node_id,
                        "parent_id": parent,
                        "title": name,
                        "path": here,
                        "content_id": cid,
                        "entry_type": _as_int(node.get("type")),
                        "icon": node.get("icon"),
                        "icon_small": node.get("icon_small"),
                        "link_url": node.get("link") or node.get("jump_url"),
                        "sort_order": _as_int(node.get("sort")) if node.get("sort") is not None else idx,
                    }
                )
                if cid is not None:
                    by_cid.setdefault(cid, {"node_id": node_id, "name": name, "path": here})
                    paths_by_cid.setdefault(cid, [])
                    if here not in paths_by_cid[cid]:
                        paths_by_cid[cid].append(here)
                walk(node.get("child") or [], here)

        walk(data, "")
        self._parts.emit({"stage": "tree", "done": 1, "total": 1, "label": f"{len(by_cid)} 篇"})
        return rows, by_cid, paths_by_cid

    def _fetch_list(self) -> Dict[str, Any]:
        page_no = 1
        meta_expected: Optional[Tuple[int, int]] = None
        rows: Dict[int, Dict[str, Any]] = {}
        duplicates: List[int] = []
        pages = 0
        total: Optional[int] = None
        while True:
            payload = self._get_json(
                f"{LIST_PATH}?page_no={page_no}&limit={self.page_limit}",
                max_bytes=MAX_MANIFEST_BYTES,
                stage="list",
            )
            pagination = (payload.get("meta") or {}).get("pagination")
            if not isinstance(pagination, dict):
                raise _Stop("contract_drift", f"第 {page_no} 页缺少 meta.pagination", stage="list")
            page_meta = {
                "page_no": _as_int(pagination.get("page_no")),
                "page_total": _as_int(pagination.get("page_total")),
                "total": _as_int(pagination.get("total")),
                "limit": _as_int(pagination.get("limit")),
            }
            if page_meta["page_no"] != page_no:
                raise _Stop("contract_drift", f"请求第 {page_no} 页但 pagination.page_no={page_meta['page_no']}", stage="list")
            if page_meta["page_total"] is None or page_meta["total"] is None:
                raise _Stop("contract_drift", f"第 {page_no} 页 pagination 缺字段", stage="list")
            if meta_expected is None:
                meta_expected = (page_meta["page_total"], page_meta["total"])
                total = page_meta["total"]
            elif meta_expected != (page_meta["page_total"], page_meta["total"]):
                raise _Stop("contract_drift", f"分页元信息中途漂移：{meta_expected}", stage="list")

            data = payload.get("data")
            if not isinstance(data, list):
                raise _Stop("contract_drift", f"第 {page_no} 页 data 不是数组", stage="list")
            if not data:
                raise _Stop("page_gap", f"第 {page_no}/{page_meta['page_total']} 页为空（缺页）", stage="list")
            for item in data:
                row = self._validate_list_row(item, page_no)
                cid = int(row["id"])
                if cid in rows:
                    duplicates.append(cid)
                    continue
                rows[cid] = row
            pages += 1
            self._parts.emit({"stage": "list", "done": page_no, "total": page_meta["page_total"], "label": f"page {page_no}"})
            if page_no >= page_meta["page_total"]:
                break
            page_no += 1
            if page_no > MAX_PAGES:
                raise _Stop("contract_drift", f"分页超过 {MAX_PAGES} 页上限", stage="list")

        if duplicates:
            raise _Stop("duplicate_list_ids", f"清单出现重复 id: {sorted(set(duplicates))[:10]}", stage="list")
        if total is not None and len(rows) != total:
            raise _Stop("list_total_mismatch", f"去重后唯一 id {len(rows)} != 声明 total {total}", stage="list")
        return {"rows": rows, "pages": pages, "total": total, "page_meta": meta_expected}

    def _fetch_home_index(self) -> Tuple[List[Dict[str, Any]], Set[int]]:
        payload = self._get_json(HOME_INDEX_PATH, max_bytes=MAX_MANIFEST_BYTES, stage="home")
        data = payload.get("data")
        if not isinstance(data, list):
            raise _Stop("contract_drift", "wiki/index 的 data 不是数组", stage="home")
        items: List[Dict[str, Any]] = []
        cids: Set[int] = set()
        for mod_wrap in data:
            if not isinstance(mod_wrap, dict):
                continue
            mod = mod_wrap.get("module") or {}
            lst = mod_wrap.get("list")
            if not isinstance(lst, list):
                continue
            for idx, entry in enumerate(lst):
                if not isinstance(entry, dict):
                    continue
                cid = _as_int(entry.get("content_id") or entry.get("id"))
                link = entry.get("jump_url") or entry.get("link") or entry.get("link_url") or ""
                if isinstance(link, str):
                    m = _GAMEKEE_ART_RE.search(link)
                    if m:
                        cids.add(int(m.group(1)))
                if _as_int(mod.get("type")) in (6, 7, 8) and _as_int(entry.get("id")):
                    cids.add(int(entry["id"]))
                items.append(
                    {
                        "module_id": _as_int(mod.get("id")),
                        "module_type": _as_int(mod.get("type")),
                        "module_name": str(mod.get("name") or ""),
                        "server_id": None,
                        "title": entry.get("title") or entry.get("name") or entry.get("desc"),
                        "summary": entry.get("summary") or entry.get("desc"),
                        "url": link or (f"https://www.gamekee.com/stellasora/{cid}.html" if cid else None),
                        "icon_url": entry.get("thumb") or entry.get("icon") or entry.get("picture"),
                        "start_at": _as_int(entry.get("begin_at") or entry.get("start_at")),
                        "end_at": _as_int(entry.get("end_at")),
                        "sort_order": _as_int(entry.get("sort")) if entry.get("sort") is not None else idx,
                        "raw": entry,
                    }
                )
        return items, cids

    def _fetch_index_v2(self) -> Dict[str, Any]:
        payload = self._get_json(INDEX_V2_PATH, max_bytes=MAX_MANIFEST_BYTES, stage="index_v2")
        data = payload.get("data")
        if not isinstance(data, list):
            raise _Stop("contract_drift", "wiki/indexV2 的 data 不是数组", stage="index_v2")
        servers: Dict[str, str] = {}
        items: List[Dict[str, Any]] = []
        cids: Set[int] = set()
        notices_by_server: Dict[str, Set[int]] = {}
        for mod_wrap in data:
            if not isinstance(mod_wrap, dict):
                continue
            mod = mod_wrap.get("module") or {}
            mtype = _as_int(mod.get("type"))
            mname = str(mod.get("name") or "")
            lst = mod_wrap.get("list")
            if mtype == 19 and isinstance(lst, list):
                for s in lst:
                    if isinstance(s, dict) and _as_int(s.get("id")) is not None:
                        servers[str(int(s["id"]))] = str(s.get("name") or s["id"])
                continue
            if isinstance(lst, dict):
                for sid, entries in lst.items():
                    if not isinstance(entries, list):
                        continue
                    for idx, entry in enumerate(entries):
                        if not isinstance(entry, dict):
                            continue
                        cid = _as_int(entry.get("content_id") or (entry.get("id") if mtype in (6, 25) else None))
                        link = entry.get("link_url") or entry.get("jump_url") or ""
                        if isinstance(link, str):
                            m = _GAMEKEE_ART_RE.search(link)
                            if m:
                                cids.add(int(m.group(1)))
                        if cid is not None and mtype in (6, 25):
                            cids.add(cid)
                        if mtype == 6 and _as_int(entry.get("id")) is not None:
                            notices_by_server.setdefault(str(sid), set()).add(int(entry["id"]))
                        items.append(
                            {
                                "module_id": _as_int(mod.get("id")),
                                "module_type": mtype,
                                "module_name": mname,
                                "server_id": str(sid),
                                "title": entry.get("title") or entry.get("name"),
                                "summary": entry.get("desc") or entry.get("content"),
                                "url": link or (f"https://www.gamekee.com/stellasora/{cid}.html" if cid else None),
                                "icon_url": entry.get("icon") or entry.get("cover") or entry.get("picture"),
                                "start_at": _as_int(entry.get("start_at") or entry.get("begin_at")),
                                "end_at": _as_int(entry.get("end_at")),
                                "sort_order": idx,
                                "raw": entry,
                            }
                        )
        cn_notices = notices_by_server.get("132", set())
        trad_notice_cids: Set[int] = set()
        for sid, s_cids in notices_by_server.items():
            if sid != "132":
                trad_notice_cids.update(s_cids - cn_notices)
        return {
            "servers": servers,
            "home_items": items,
            "cids": cids,
            "trad_notice_cids": trad_notice_cids,
        }

    def _fetch_cdks(
        self, servers: Dict[str, str], *, verified_at: str
    ) -> List[Dict[str, Any]]:
        if not servers:
            return []
        out: List[Dict[str, Any]] = []
        for sid, sname in sorted(servers.items()):
            page_no = 1
            while True:
                payload = self._get_json(
                    f"{CDK_LIST_PATH}?game_id={GAME_ID}&server_id={sid}&page_no={page_no}&limit=50",
                    max_bytes=MAX_MANIFEST_BYTES,
                    stage="cdk",
                )
                rows = payload.get("data")
                if rows is None:
                    rows = []
                if not isinstance(rows, list):
                    raise _Stop("contract_drift", f"CDK server={sid} data 不是数组", stage="cdk")
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    end_at = _as_int(row.get("end_at"))
                    is_perm = end_at is None or end_at == 0
                    out.append(
                        {
                            "server_id": str(sid),
                            "server_name": sname,
                            "code": str(row.get("code") or "").strip(),
                            "reward_text": str(row.get("content") or "").strip(),
                            "start_at": _as_int(row.get("created_at")),
                            "end_at": end_at,
                            "is_permanent": is_perm,
                            "status_flag": _as_int(row.get("type")),
                            "last_verified": verified_at,
                            "source_url": f"https://www.gamekee.com/stellasora/redemptionCode/{sid}",
                        }
                    )
                pagination = (payload.get("meta") or {}).get("pagination") or {}
                ptotal = _as_int(pagination.get("page_total")) or 1
                if page_no >= ptotal or not rows:
                    break
                page_no += 1
                if page_no > MAX_PAGES:
                    raise _Stop("contract_drift", f"CDK 分页超过 {MAX_PAGES}", stage="cdk")
        return out

    def _validate_list_row(self, item: Any, page_no: int) -> Dict[str, Any]:
        if not isinstance(item, dict):
            raise _Stop("invalid_list_row", f"第 {page_no} 页存在非对象行", stage="list")
        cid = _as_int(item.get("id"))
        if cid is None or cid <= 0:
            raise _Stop("invalid_list_row", f"第 {page_no} 页行 id 非法: {item.get('id')!r}", stage="list")
        row_type = _as_int(item.get("type"))
        if row_type is None:
            raise _Stop("invalid_list_row", f"条目 {cid} 缺少 type", stage="list", content_id=cid)
        title = item.get("title")
        if not isinstance(title, str):
            raise _Stop("invalid_list_row", f"条目 {cid} 的 title 不是字符串", stage="list", content_id=cid)
        updated_at = item.get("updated_at")
        if updated_at is not None and _as_int(updated_at) is None:
            raise _Stop("invalid_list_row", f"条目 {cid} 的 updated_at 非法: {updated_at!r}", stage="list", content_id=cid)
        return {
            "id": cid,
            "type": row_type,
            "title": title,
            "updated_at": _as_int(updated_at),
            "entry_id": _as_int(item.get("entry_id")),
            "summary": item.get("summary") or "",
            "image_num": _as_int(item.get("image_num")),
            "word_count": _as_int(item.get("word_count")),
        }

    def _fetch_detail(self, content_id: int) -> Dict[str, Any]:
        payload = self._get_json(
            DETAIL_PATH.format(cid=content_id),
            max_bytes=MAX_DETAIL_BYTES,
            stage="detail",
        )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise _Stop("invalid_detail", f"detail {content_id} 缺少 data 对象", stage="detail", content_id=content_id)
        if _as_int(data.get("content_id") or data.get("id")) != int(content_id):
            raise _Stop(
                "detail_id_mismatch",
                f"请求 {content_id} 返回 id={data.get('id')!r}/content_id={data.get('content_id')!r}",
                stage="detail",
                content_id=content_id,
            )
        if not isinstance(data.get("content_json"), str):
            raise _Stop("invalid_detail", f"detail {content_id} 缺少或非字符串 content_json", stage="detail", content_id=content_id)
        return data

    def _guard_article(self, article: "what_parse.ParsedArticle", *, cid: int, stage: str) -> None:
        status = article.status
        if status not in PARSE_RETAINED_STATUSES:
            kind = (
                "正文关键缺失"
                if status in (what_parse.STATUS_EMPTY, what_parse.STATUS_NO_TEXT)
                else "不可入库结构"
            )
            raise _Stop("bad_article", f"detail {cid} 解析状态 {status!r}（{kind}），本批不发布", stage=stage, content_id=cid)
        if article.entity_name_source == "missing":
            raise _Stop("missing_identity", f"detail {cid} 既无目录归属也无题名，无法在库里定位", stage=stage, content_id=cid)

    def _cooldown_until(self, state: Dict[str, Any]) -> Tuple[Optional[datetime], float]:
        raw = state.get("next_allowed_at")
        if not isinstance(raw, str) or not raw.strip():
            return None, 0.0
        try:
            until = datetime.fromisoformat(raw.strip())
        except ValueError:
            return None, 0.0
        if until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        return until, (until - self._now()).total_seconds()

    def _get_json(self, path: str, *, max_bytes: int, stage: str) -> Dict[str, Any]:
        url = API_BASE + path
        body = self._request_bytes(url, max_bytes=max_bytes, stage=stage)
        try:
            payload = json.loads(body.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise _Stop("verification_page", f"{path} 非 UTF-8 文本（疑似验证页）: {exc}", stage=stage) from exc
        except json.JSONDecodeError as exc:
            head = body[:96].decode("utf-8", "replace")
            if not head.lstrip().startswith(("{", "[")):
                raise _Stop("verification_page", f"{path} 非 JSON 响应（疑似验证页）: {head!r}", stage=stage) from exc
            raise _Stop("contract_drift", f"{path} JSON 解析失败: {exc}", stage=stage) from exc
        if not isinstance(payload, dict):
            raise _Stop("contract_drift", f"{path} 顶层不是对象", stage=stage)
        if _as_int(payload.get("code")) != 0:
            raise _Stop("contract_drift", f"{path} 返回 code={payload.get('code')!r}", stage=stage)
        return payload

    def _request_bytes(self, url: str, *, max_bytes: int, stage: str) -> bytes:
        attempts = 0
        while True:
            self._check_cancel()
            if self._requests:
                self._sleep(self.request_interval)
            self._requests += 1
            try:
                response = self._call_fetch(url, max_bytes)
            except FetchError as exc:
                if attempts < len(self.retry_sleeps):
                    self._sleep(self.retry_sleeps[attempts])
                    attempts += 1
                    continue
                raise _Stop("network_error", f"{url}: {exc}", stage=stage) from exc

            status = _as_int(response.status)
            if status is None:
                raise _Stop("internal", f"传输层返回非法状态码: {response.status!r}", stage=stage)
            if status == 200:
                if len(response.body) > max_bytes:
                    raise _Stop("oversize", f"{url} 响应 {len(response.body)} 字节 > 上限 {max_bytes}", stage=stage)
                return response.body
            if status == 429:
                retry_after = _retry_after_seconds(response.headers or {}, now=self._now())
                raise _Stop("rate_limited", f"{url} HTTP 429（Retry-After={retry_after}）", stage=stage, retry_after=retry_after)
            if status in (401, 403):
                raise _Stop("auth_denied", f"{url} HTTP {status}（立即停批）", stage=stage)
            if 500 <= status < 600 and attempts < len(self.retry_sleeps):
                self._sleep(self.retry_sleeps[attempts])
                attempts += 1
                continue
            raise _Stop("http_status", f"{url} HTTP {status}", stage=stage)

    def _call_fetch(self, url: str, max_bytes: int) -> FetchResponse:
        if self._fetch is None:
            return self._default_fetch(url, max_bytes=max_bytes, timeout=self.http_timeout)
        response = self._fetch(url, max_bytes=max_bytes, timeout=self.http_timeout)
        if not isinstance(response, FetchResponse):
            raise _Stop("internal", "注入的 fetch 必须返回 FetchResponse", stage="fetch")
        return response

    def _default_fetch(self, url: str, *, max_bytes: int, timeout: float) -> FetchResponse:
        if self._opener is None:
            opener = net_common.build_opener(None)
            opener.add_handler(_NoRedirect())
            self._opener = opener
        current = url
        for _hop in range(MAX_REDIRECTS + 1):
            if not _url_allowed(current):
                raise FetchError(f"请求主机不在白名单: {urllib.parse.urlparse(current).hostname or current[:80]}")
            request = urllib.request.Request(current, headers=dict(API_HEADERS))
            try:
                with self._opener.open(request, timeout=timeout) as response:
                    status = int(response.getcode())
                    headers = {str(k).lower(): str(v) for k, v in (response.headers or {}).items()}
                    body = response.read(max_bytes + 1)
            except urllib.error.HTTPError as exc:
                headers = {str(k).lower(): str(v) for k, v in (exc.headers or {}).items()}
                return FetchResponse(status=int(exc.code), body=b"", headers=headers)
            except Exception as exc:
                raise FetchError(f"{type(exc).__name__}: {exc}") from exc
            if status in (301, 302, 303, 307, 308):
                location = _header("location", headers)
                if not location:
                    raise FetchError(f"HTTP {status} 缺少 Location 头")
                current = urllib.parse.urljoin(current, location)
                continue
            return FetchResponse(status=status, body=body, headers=headers)
        raise FetchError(f"跳转超过 {MAX_REDIRECTS} 次上限")

    # ------------------------------------------------------------ 复用与旧代迁移

    def load_previous(self) -> Tuple[Optional[Generation], Dict[int, Dict[str, Any]], bool]:
        gen, rows, ok, _ptr, _ver = self.load_previous_with_meta()
        return gen, rows, ok

    def load_previous_with_meta(
        self,
    ) -> Tuple[Optional[Generation], Dict[int, Dict[str, Any]], bool, Optional[Dict[str, Any]], Optional[int]]:
        """读上一代旧库用于增量/v1迁移复用。显式区分 v1（缺 discovery_source 列）与 v2。"""
        pointer, pointer_state = self._read_pointer()
        if pointer is None or pointer_state != "ok":
            return None, {}, False, None, None
        generation = self._generation_from_pointer(pointer)
        try:
            conn = what_db.open_db(str(generation.db_path), readonly=True)
        except (sqlite3.Error, OSError) as exc:
            self._parts.reasons.append({"code": "previous_unreadable", "detail": f"{type(exc).__name__}: {exc}"})
            return generation, {}, False, pointer, None
        try:
            ver = self._check_generation(
                conn,
                expected_articles=generation.articles,
                allow_v1_upgrade=True,
                readable_versions=READABLE_SCHEMA_VERSIONS,
                pointer=pointer,
            )
            base_cols = (
                "content_id,title,summary,type,word_count,image_num,list_entry_id,"
                "list_updated_at,detail_updated_at,availability,raw_sha256,raw_gzip,tree_path"
            )
            sql = (
                f"SELECT {base_cols},discovery_source,last_checked_at FROM article"
                if ver >= 2
                else f"SELECT {base_cols} FROM article"
            )
            rows: Dict[int, Dict[str, Any]] = {}
            for row in conn.execute(sql):
                values = {key: row[key] for key in row.keys()}
                if ver == 1:
                    values["discovery_source"] = "manifest"
                    values["last_checked_at"] = generation.last_verified
                rows[int(values["content_id"])] = values
        except (sqlite3.Error, WhatLibraryUnavailable) as exc:
            self._parts.reasons.append({"code": "previous_unreadable", "detail": f"{type(exc).__name__}: {exc}"})
            return generation, {}, False, pointer, None
        finally:
            conn.close()
        return generation, rows, True, pointer, ver

    def reuse_article(
        self,
        stored: Dict[str, Any],
        tree_by_cid: Dict[int, Dict[str, Any]],
        list_row: Dict[str, Any],
        *,
        tree_paths: Optional[List[str]] = None,
    ) -> Any:
        content_id = int(stored["content_id"])
        raw = stored.get("raw_gzip")
        if not raw:
            raise ValueError("旧代缺少 raw_gzip")
        content_json = gzip.decompress(raw).decode("utf-8")
        payload = {
            "code": 0,
            "msg": "",
            "data": {
                "id": content_id,
                "content_id": content_id,
                "title": stored.get("title") or "",
                "summary": stored.get("summary") or "",
                "type": stored.get("type"),
                "entry_id": stored.get("list_entry_id"),
                "image_num": stored.get("image_num"),
                "word_count": stored.get("word_count"),
                "updated_at": stored.get("detail_updated_at"),
                "content_json": content_json,
            },
        }
        tpath = (tree_by_cid.get(content_id) or {}).get("path") or stored.get("tree_path")
        article = what_parse.parse_raw_dir_entry(
            payload,
            tree_path=tpath,
            list_item=list_row or None,
            list_updated_at=(list_row or {}).get("updated_at") or stored.get("list_updated_at"),
        )
        if int(article.content_id) != content_id:
            raise ValueError(f"复用解析出的 content_id 不一致: {article.content_id} != {content_id}")
        if stored.get("raw_sha256") and article.raw_sha256 != stored["raw_sha256"]:
            raise ValueError("复用解析出的原文 hash 与旧代不一致")
        return article

    def sample_slice(self, candidates: List[int], cursor: Optional[int]) -> Tuple[List[int], int]:
        size = len(candidates)
        if not size or self.verify_ratio <= 0:
            return [], 0
        take = int(size * self.verify_ratio)
        if take <= 0:
            take = 1
        take = min(take, size)
        start = (cursor or 0) % size
        picked = [candidates[(start + i) % size] for i in range(take)]
        return picked, (start + take) % size

    def build_staging(
        self,
        articles: List[Any],
        tree_rows: List[Any],
        listing: Dict[str, Any],
        listed: int,
        built_at: str,
        full: bool,
        first_build: bool,
        *,
        cdks: Optional[List[Dict[str, Any]]] = None,
        home_items: Optional[List[Dict[str, Any]]] = None,
        discovery_sources: Optional[Dict[int, str]] = None,
        trad_notice_cids: Optional[Set[int]] = None,
        wiki_pages: Optional[List[Any]] = None,
        wiki_digest: Optional[str] = None,
    ) -> Tuple[Path, int, int, List[Tuple[int, str, str]]]:
        staging_dir = self.root / STAGING_DIRNAME
        staging_dir.mkdir(parents=True, exist_ok=True)
        stamp = self._stamp()
        staging_path = staging_dir / f"build-{stamp}.sqlite3"
        attempt = 1
        while staging_path.exists():
            attempt += 1
            staging_path = staging_dir / f"build-{stamp}-{attempt}.sqlite3"

        connections = what_cards.load_connections(self._connections_path)
        meta = {
            "library_schema": POINTER_SCHEMA,
            "built_at": built_at,
            "listed": listed,
            "build_reason": "full" if full else ("first_build" if first_build else "incremental"),
            "list_pages": listing["pages"],
            "list_total": listing["total"],
            "schema": f"what-{what_db.SCHEMA_VERSION}",
            "seg_separator": "U+0001",
            "wiki_pages": len(wiki_pages or ()),
            "wiki_digest": wiki_digest,
            "source_policy": what_source_policy.SOURCE_POLICY,
            "source_mode": (
                what_source_policy.SOURCE_MODE_DUAL
                if wiki_pages
                else what_source_policy.SOURCE_MODE_GAMEKEE_ONLY
            ),
        }
        stats = what_db.build_from_articles(
            staging_path,
            articles,
            entries=tree_rows,
            meta=meta,
            cdks=cdks,
            home_items=home_items,
            discovery_sources=discovery_sources,
            trad_notice_cids=trad_notice_cids,
            connections=connections,
            last_checked_at=built_at,
            wiki_pages=wiki_pages,
        )
        rag_items: List[Tuple[int, str, str]] = []
        conn = what_db.open_db(str(staging_path), readonly=True)
        try:
            # 心钥隔离块（heart_key_doc）不进入通用主 FAISS 索引，防高分心钥段落挤占普通查询 top-k
            for r in conn.execute(
                "SELECT rc.chunk_id, rc.chunk_hash, rc.embed_text "
                "FROM rag_chunk rc JOIN rag_doc rd ON rd.doc_id = rc.doc_id "
                "WHERE rd.doc_kind != 'heart_key_doc' "
                "ORDER BY rc.chunk_id"
            ):
                rag_items.append((int(r["chunk_id"]), str(r["chunk_hash"]), str(r["embed_text"])))
        finally:
            conn.close()
        self._parts.staging_path = staging_path
        return staging_path, int(stats.chunks), int(stats.rag_chunks), rag_items

    # ------------------------------------------------------------ xtlrwiki 本地快照

    def _collect_wiki_snapshot(self) -> None:
        """`/st_update` 后台阶段 A：在约定快照目录上按修订采一轮三族快照。

        只由 `prepare_staging_with_lease`（`/st_update` 的 worker）调用，运行在
        `asyncio.to_thread` 的工作线程里，不占事件循环；查询路径永远不走这里。
        采集器负责「同修订复用已验正文、只拉变更页」，冷启动没有清单时抓齐三族。
        显式给了 `wiki_snapshot` 的目录由调用方自管，本库不改写。

        失败一律抛 `_Stop("wiki_collect_failed")`：整代不发布、旧指针不动，也不退回
        GameKee 单源库；原因（网络错/429 用尽/缺页/坏 JSON/清单不可信）原样写进
        `reasons` 与 `result.error`，由插件的进度/失败报告如实告诉操作员。
        """
        if not self._wiki_snapshot_managed:
            return
        import what_wiki_collect

        emit = self._parts.emit
        emit({"stage": "wiki", "done": 0, "total": 1, "label": "采集 xtlrwiki 快照"})
        self._check_cancel()
        client = self._wiki_client or what_wiki_collect.WikiClient()
        try:
            report = what_wiki_collect.collect_snapshot(self.wiki_snapshot_dir, client=client)
        except what_wiki_collect.CollectFailed as exc:
            if exc.reason == what_source_policy.ERR_SOURCE_POLICY_MISMATCH:
                raise _Stop(
                    what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
                    exc.message,
                    stage="wiki",
                ) from exc
            raise _Stop(
                "wiki_collect_failed",
                f"xtlrwiki 采集失败（{exc.reason}）：{exc.message}",
                stage="wiki",
            ) from exc
        except what_wiki_collect.WikiError as exc:
            raise _Stop(
                "wiki_collect_failed",
                f"xtlrwiki 采集失败（{type(exc).__name__}）：{exc}",
                stage="wiki",
            ) from exc
        except OSError as exc:
            raise _Stop(
                "wiki_collect_failed",
                f"xtlrwiki 快照目录写入失败：{type(exc).__name__}: {exc}",
                stage="wiki",
            ) from exc
        if not report.published:
            raise _Stop(
                "wiki_collect_failed",
                "xtlrwiki 采集未拿到完整快照（published=False）",
                stage="wiki",
            )
        self._check_cancel()
        self.wiki_snapshot = self.wiki_snapshot_dir
        self._parts.reasons.append(
            {
                "code": "wiki_collect",
                "pages": report.totals["pages"],
                "reused": report.totals["reused"],
                "fetched": report.totals["fetched"],
                "removed": report.totals["removed"],
                "requests": dict(report.requests_by_kind),
            }
        )
        emit(
            {
                "stage": "wiki",
                "done": 1,
                "total": 1,
                "label": f"采集 {report.totals['pages']} 页",
            }
        )

    def load_wiki_pages(self) -> Tuple[List[what_parse.ParsedWikiPage], Dict[str, Any]]:
        """读本地 xtlrwiki 快照并把整批状态裁决到可发布/不可发布。

        返回 `(pages, info)`。`pages` 只有在**整批**都干净时才是完整的；任何一项不合格
        都抛 `_Stop`，调用方因此不会拿半份 wiki 数据去建代。这里只读本地文件，零网络：
        采集已在阶段 A 开头由 `_collect_wiki_snapshot` 完成（`what_wiki_collect`）。

        正文只读一遍：缺文件/字节不符由 `what_db.load_wiki_snapshot` 的 `body_issues`
        报成 `wiki_page_missing`；字节合法但 JSON 坏或结构不合格由页级状态报成
        `wiki_page_not_ok`——两条失败原因不再各读一遍全量正文去判定。
        """
        snapshot = self.wiki_snapshot
        if snapshot is None:
            return [], {"digest": None, "summary": {"pages": 0}}
        manifest_path = snapshot / "manifest.json"
        if not manifest_path.is_file():
            raise _Stop(
                "wiki_snapshot_missing",
                f"xtlrwiki 快照清单不存在: {manifest_path}",
                stage="wiki",
            )

        try:
            loaded = what_db.load_wiki_snapshot(snapshot)
        except Exception as exc:
            raise _Stop(
                "wiki_snapshot_invalid",
                f"xtlrwiki 快照正文不可读: {type(exc).__name__}: {exc}",
                stage="wiki",
            ) from exc

        issues = what_source_policy.validate_wiki_snapshot(loaded)
        if issues:
            primary = issues[0]
            detail = primary.detail or primary.code
            if len(issues) > 1:
                detail = f"{detail}（另有 {len(issues) - 1} 项问题）"
            raise _Stop(primary.code, detail, stage="wiki")

        facts = what_db.audit_wiki_snapshot(loaded)
        digest = _wiki_digest(loaded.pages)
        summary = {
            "pages": len(loaded.pages),
            "source_policy": loaded.snapshot.source_policy,
            "namespaces": {str(ns): n for ns, n in sorted(facts.namespace_counts.items())},
            "generated_at": loaded.snapshot.generated_at,
            "removed": len(facts.removed),
            "digest": digest,
        }
        self._parts.emit(
            {"stage": "wiki", "done": 1, "total": 1, "label": f"{len(loaded.pages)} 页"}
        )
        return loaded.pages, {"digest": digest, "source_policy": loaded.snapshot.source_policy, "summary": summary}

    def _wiki_digest_changed(self, digest: Optional[str]) -> bool:
        """这一代的 wiki 内容与当前已发布代相比有没有变（只报告，不决定建不建）。

        已发布代里读 `meta.wiki_digest`。读不到（旧代/单源代/库打不开）一律当「变过」：
        没有证据说明它没变时，不能说它没变。
        """
        if digest is None:
            return False
        pointer, pointer_state = self._read_pointer()
        if pointer_state != "ok" or pointer is None:
            return True
        generation = self._generation_from_pointer(pointer)
        try:
            conn = what_db.open_db(str(generation.db_path), readonly=True)
        except (sqlite3.Error, OSError):
            return True
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='wiki_digest'").fetchone()
        except sqlite3.Error:
            return True
        finally:
            conn.close()
        if row is None:
            return True
        raw = row[0]
        try:
            previous = json.loads(raw)
        except (TypeError, ValueError):
            return True
        # 上一代是单源代时 meta.wiki_digest 是 JSON null：这不是「wiki 变了」，
        # 而是「上一次根本没有 wiki」，按首次接入处理。
        if previous is None:
            return True
        return previous != digest

    def verify_staging(
        self,
        path: Path,
        *,
        expected_articles: int,
        expected_chunks: int,
        expected_rag_chunks: Optional[int] = None,
        source_mode: Optional[str] = None,
    ) -> None:
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
        try:
            for tbl in ("chunk_fts", "rag_fts"):
                try:
                    conn.execute(f"INSERT INTO {tbl}({tbl}) VALUES('integrity-check')")
                except sqlite3.Error as exc:
                    raise _VerifyFailed(f"{tbl} integrity-check 失败: {exc}") from exc

            integrity = [str(row[0]) for row in conn.execute("PRAGMA integrity_check").fetchall()]
            if integrity != ["ok"]:
                raise _VerifyFailed(f"integrity_check: {integrity[:3]}")

            foreign = conn.execute("PRAGMA foreign_key_check").fetchall()
            if foreign:
                raise _VerifyFailed(f"外键问题 {len(foreign)} 行")

            articles = int(conn.execute("SELECT COUNT(*) FROM article").fetchone()[0])
            if articles != expected_articles:
                raise _VerifyFailed(f"入库篇数 {articles} != 清单 {expected_articles}")

            chunks = int(conn.execute("SELECT COUNT(*) FROM chunk").fetchone()[0])
            if chunks != expected_chunks:
                raise _VerifyFailed(f"chunk 数 {chunks} != 解析结果 {expected_chunks}")

            if expected_rag_chunks is not None:
                rchunks = int(conn.execute("SELECT COUNT(*) FROM rag_chunk").fetchone()[0])
                if rchunks != expected_rag_chunks:
                    raise _VerifyFailed(f"rag_chunk 数 {rchunks} != 解析结果 {expected_rag_chunks}")

            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version != what_db.SCHEMA_VERSION:
                raise _VerifyFailed(f"user_version {version} != {what_db.SCHEMA_VERSION}")

            effective_mode = source_mode
            if effective_mode is None:
                mode_row = conn.execute("SELECT value FROM meta WHERE key='source_mode'").fetchone()
                if mode_row is None:
                    raise _VerifyFailed(
                        f"{what_source_policy.ERR_SOURCE_POLICY_MISMATCH}: meta.source_mode 缺失"
                    )
                try:
                    effective_mode = json.loads(mode_row[0])
                except (TypeError, ValueError) as exc:
                    raise _VerifyFailed(
                        f"{what_source_policy.ERR_STAGING_INTEGRITY_FAILED}: meta.source_mode 非法 JSON: {exc}"
                    ) from exc

            try:
                what_source_policy.validate_staging(conn, source_mode=str(effective_mode))
            except what_source_policy.SourcePolicyError as exc:
                raise _VerifyFailed(f"{exc.code}: {exc.detail}") from exc

            self._verify_fts_probe(conn)
        finally:
            conn.close()

    def _verify_fts_probe(self, conn: sqlite3.Connection) -> None:
        probe = conn.execute(
            "SELECT chunk_id, body FROM chunk WHERE length(body) >= 3 ORDER BY chunk_id LIMIT 1"
        ).fetchone()
        if probe is None:
            return
        match = _CJK_RUN_RE.search(probe["body"])
        if not match:
            return
        literal = match.group(0)[:3]
        query = what_db.fts_query(literal)
        if not query:
            return
        rows = conn.execute(
            "SELECT c.chunk_id FROM chunk_fts JOIN chunk c ON c.chunk_id=chunk_fts.rowid"
            " WHERE chunk_fts MATCH ?",
            (query,),
        ).fetchall()
        hit_ids = [int(row[0]) for row in rows]
        if int(probe["chunk_id"]) not in hit_ids:
            raise _VerifyFailed(f"FTS 回读未命中 chunk {probe['chunk_id']}（{literal!r}）")
        instr = int(
            conn.execute("SELECT COUNT(*) FROM chunk WHERE instr(body, ?) > 0", (literal,)).fetchone()[0]
        )
        if len(hit_ids) > instr:
            raise _VerifyFailed(f"FTS 命中 {len(hit_ids)} 多于原文含该串的 {instr} 条（分词不对称）")

    # ------------------------------------------------------------ 发布

    def _deliver_generation(self, staging_path: Path) -> Tuple[str, Path]:
        base = f"{GENERATION_PREFIX}{self._stamp()}"
        attempt = 0
        while True:
            name = base if attempt == 0 else f"{base}-{attempt + 1}"
            target = self.root / f"{name}.sqlite3"
            attempt += 1
            try:
                os.link(staging_path, target)
            except FileExistsError:
                if attempt > 8:
                    raise _Stop("publish_failed", f"代文件名连续冲突: {base}", stage="publish") from None
                continue
            except OSError as exc:
                raise _Stop("publish_failed", f"代文件交付失败: {type(exc).__name__}: {exc}", stage="publish") from exc
            break
        try:
            staging_path.unlink()
        except OSError:
            pass
        self._parts.delivered_db = target
        return name, target

    def _read_pointer(self) -> Tuple[Optional[Dict[str, Any]], str]:
        path = self.root / POINTER_NAME
        if not path.is_file():
            return None, "missing"
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None, "corrupt"
        if not isinstance(payload, dict):
            return None, "corrupt"
        name = payload.get("generation")
        db_name = payload.get("db_file")
        if not isinstance(name, str) or not name or not isinstance(db_name, str):
            return None, "corrupt"
        if not _GENERATION_FILE_RE.match(db_name) or Path(db_name).name != db_name:
            return None, "corrupt"
        if not (self.root / db_name).is_file():
            return None, "corrupt"
        faiss_name = payload.get("faiss_file")
        if faiss_name is not None:
            if not isinstance(faiss_name, str) or not _FAISS_FILE_RE.match(faiss_name) or Path(faiss_name).name != faiss_name:
                return None, "corrupt"
        return payload, "ok"

    def _generation_from_pointer(self, pointer: Dict[str, Any]) -> Generation:
        faiss_name = pointer.get("faiss_file")
        faiss_path = (self.root / str(faiss_name)) if isinstance(faiss_name, str) and faiss_name else None
        return Generation(
            name=str(pointer.get("generation") or ""),
            db_path=self.root / str(pointer.get("db_file")),
            built_at=_as_text(pointer.get("built_at")),
            last_verified=_as_text(pointer.get("last_verified")),
            articles=_as_int(pointer.get("articles")),
            listed=_as_int(pointer.get("listed")),
            coverage=pointer.get("coverage") if isinstance(pointer.get("coverage"), dict) else {},
            mode=str(pointer.get("mode") or "lexical_only"),
            degraded_reason=_as_text(pointer.get("degraded_reason")),
            faiss_path=faiss_path,
            embed_fingerprint=pointer.get("embed_fingerprint") if isinstance(pointer.get("embed_fingerprint"), dict) else {},
            source_verified=pointer.get("source_verified") if isinstance(pointer.get("source_verified"), dict) else {},
            schema_version=_as_int(pointer.get("schema_version")) or 1,
            source_policy=_as_text(pointer.get("source_policy")),
            source_mode=_as_text(pointer.get("source_mode")),
        )

    def _pointer_generation(self, pointer: Optional[Dict[str, Any]]) -> Optional[str]:
        return str(pointer.get("generation")) if pointer else None

    def _staging_present(self) -> bool:
        try:
            return any((self.root / STAGING_DIRNAME).glob("*.sqlite3"))
        except OSError:
            return False

    # ------------------------------------------------------------ 诊断状态

    def _read_state(self) -> Dict[str, Any]:
        path = self.root / STATE_NAME
        if not path.is_file():
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def _touch_state(self, state: Dict[str, Any], **updates: Any) -> None:
        state.update(updates)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            net_common.atomic_write(
                self.root / STATE_NAME, json.dumps(state, ensure_ascii=False, indent=1)
            )
        except OSError as exc:
            self._parts.reasons.append({"code": "state_write_failed", "detail": f"{type(exc).__name__}: {exc}"})

    # ------------------------------------------------------------ 小工具

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return now

    def _now_iso(self) -> str:
        return self._now().isoformat()

    def _stamp(self) -> str:
        return self._now().astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    def _check_cancel(self) -> None:
        if self._parts.token.is_cancelled():
            raise _Cancelled()
        if self._parts.should_stop is not None and self._parts.should_stop():
            raise _Cancelled()

    def _count_buckets(
        self,
        result: RefreshResult,
        plan: Dict[int, str],
        sample_ids: List[int],
        fetched: Dict[int, Any],
        existing: Dict[int, Dict[str, Any]],
        escalated: bool,
    ) -> None:
        result.added = sum(1 for k in plan.values() if k == "added")
        if escalated:
            result.refetched = len(fetched) - result.added
            result.reused = 0
            result.verified = 0
        else:
            sampled = set(sample_ids)
            result.refetched = sum(1 for k in plan.values() if k == "refetched")
            result.verified = len(sampled)
            result.reused = sum(1 for c, k in plan.items() if k == "reuse" and c not in sampled)

    def _finish(self, result: RefreshResult, reasons: List[Dict[str, Any]], started: float) -> None:
        result.reasons = list(reasons)
        result.elapsed_s = time.monotonic() - started


@dataclass
class _RefreshParts:
    token: RefreshCancel
    should_stop: Optional[Callable[[], bool]]
    emit: Callable[[Dict[str, Any]], None]
    reasons: List[Dict[str, Any]]
    listing: Dict[str, Any] = field(default_factory=dict)
    plan: Dict[int, str] = field(default_factory=dict)
    sample_ids: Set[int] = field(default_factory=set)
    to_fetch: List[int] = field(default_factory=list)
    reused_articles: Dict[int, Any] = field(default_factory=dict)
    built_at: str = ""
    staging_path: Optional[Path] = None
    delivered_db: Optional[Path] = None
    pointer_written: bool = False


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_text(value: Any) -> Optional[str]:
    return str(value) if isinstance(value, str) and value else None


def _wiki_digest(pages: Sequence[what_parse.ParsedWikiPage]) -> str:
    """这一批 wiki 页的内容摘要：按「身份 + 修订号 + 正文哈希」排序后取 SHA-256。

    只用稳定身份与修订号，不用抓取时间：同一批快照算出来永远一样，才算得出「有没有变」。
    """
    items = sorted(
        f"{page.namespace}:{page.pageid}:{page.revid}:{page.raw_sha256}" for page in pages
    )
    return hashlib.sha256("\n".join(items).encode("utf-8")).hexdigest()
