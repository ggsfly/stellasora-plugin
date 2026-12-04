# -*- coding: utf-8 -*-
"""xtlrwiki（星塔旅人 WIKI）采集器：MediaWiki API → 可复跑快照。

只做采集：不建库、不写正式库、不接 `/st_update`，不碰 GameKee。生产模式默认仅采集
活动两族（ns3000 旅人详情、ns3004 道具详情），遵循 `what_source_policy.SOURCE_POLICY`；
历史 ns3002（秘纹详情）仅保留在 `NAMESPACE_SPECS` / `ALL_NAMESPACE_SPECS` 供历史诊断
使用（须显式传 `allow_partial=True` 且产物明示不可供生产建代）。第三方养成计算器
（wiki.biligame.com）是本插件之外的跳转工具，这里既不枚举也不发任何请求。

为什么这样省流量：旅人详情单页正文约 100 KB，整轮无脑重拉既慢又浪费。
流程拆成「先轻量查清单和修订号 → 同修订复用已验正文 → 只拉变更页正文」：

  1. 轻量清单：`list=allpages` 取 pageid/标题/命名空间，不带正文。
  2. 轻量修订：`generator=allpages&gapnamespace=N&prop=revisions|info&rvprop=ids|timestamp`，
     同样不带正文。
  3. 只对「修订号变了 / 本地没有已验正文」的 pageid 分批拉正文
     （`rvprop=ids|timestamp|content&rvslots=main`），正文取
     `revisions[0].slots.main.content` 里的内层 JSON 文本。

续页：完整透传 API 返回的整个 `continue` 对象（可能同时含 `gapcontinue` 与 `continue`
等多个键）直到没有 `continue`。旅人正文大，一批 8 页；道具 50 页。

断点与安全：
  - 预检保护（A4）：在任何写入、剪枝或上游请求之前校验现存 `manifest.json` /
    `checkpoint.json` 的 `source_policy` 与命名空间集合；若检测到旧三族快照或不兼容
    外来目录，立即以 `source_policy_mismatch` 拒绝，绝不改动旧文件、不删 `ns3002`
    正文、不发网络请求。
  - 正文按修订号命名落盘（`pages/ns<N>/<pageid>.r<revid>.json`），中断不会覆盖上一代正文；
    生产路径默认不剪枝旧正文；`manifest.json` 只在整轮全部校验通过后原子替换。
  - `checkpoint.json` 每批原子更新，重跑据此续抓：已抓到的页不再请求正文。
  - 续页标记失效时（MediaWiki 会忽略无效标记、从头发，表现为同一个 pageid 又出现）重扫
    清单一次；重扫后仍不自洽就整轮失败。
  - 429 按 `Retry-After` 有限次重试；重试用尽即整轮失败，不产出半份快照。
  - 缺页、重复项、坏 JSON、标题前缀不符、清单与修订对不上都是阻断项，阻断即整轮失败；
    撤页与修订号漂移是可解释的正常事件，写进报告并落进新一代清单。

退出码（CLI）：0 完整成功；2 前置条件缺失；3 采集失败（manifest 未改）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set
import argparse
import email.utils
import hashlib
import json
import math
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import net_common  # noqa: E402
import what_source_policy  # noqa: E402

SOURCE = "xtlrwiki"
API_BASE = "https://www.xtlrwiki.cc/api.php"
SCHEMA = "what-wiki-snapshot/1"
DEFAULT_SNAPSHOT = _HERE.parent / ".zcode" / "what-research" / "xtlrwiki-snapshot"

MANIFEST_NAME = "manifest.json"
RUN_REPORT_NAME = "run-report.json"
CHECKPOINT_NAME = "checkpoint.json"
PAGES_DIR = "pages"

# list=allpages / generator=allpages 的上限都是 500：轻量清单与修订扫描一次拿完。
SCAN_BATCH = 500
# MediaWiki 对匿名请求的 pageids 批量上限是 50。
MAX_PAGEIDS_PER_REQUEST = 50

MAX_RESPONSE_BYTES = 32 * 1024 * 1024
DEFAULT_TIMEOUT = 60.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_SLEEPS = (2.0, 8.0)
DEFAULT_MAX_RETRY_WAIT = 300.0
MAX_CONTINUE_STEPS = 2000
DEFAULT_RESCANS = 1

USER_AGENT = "stellasora-plugin-what/1.0 (+https://github.com/ggsfly/stellasora-plugin)"


# ---------------------------------------------------------------- 错误


class WikiError(Exception):
    """采集器失败基类。"""


class WikiTransportError(WikiError):
    """网络层失败（连接/超时），没有拿到可用的响应。"""


class WikiHttpError(WikiError):
    """拿到了响应但状态码不可用（401/403/重试耗尽的 5xx）。"""

    def __init__(self, status: int, url: str) -> None:
        super().__init__(f"HTTP {status}: {url[:160]}")
        self.status = status
        self.url = url


class WikiRateLimited(WikiError):
    """429 且重试用尽；`retry_after` 是上游最后给出的等待秒数（可能为 None）。"""

    def __init__(self, url: str, retry_after: Optional[float], attempts: int) -> None:
        super().__init__(f"HTTP 429（Retry-After={retry_after}，已重试 {attempts} 次）: {url[:160]}")
        self.url = url
        self.retry_after = retry_after
        self.attempts = attempts


class WikiContractError(WikiError):
    """响应结构不符合 MediaWiki 契约（API 报错/警告、字段缺失、类型不符）。"""


class ContinueTokenError(WikiError):
    """续页标记失效或响应重复：需要重扫清单。"""


class SnapshotError(WikiError):
    """快照不可信（缺正文、哈希不符、清单结构不对）。"""


class CollectFailed(WikiError):
    """整轮采集失败。`report.published` 恒为 False，manifest 未被改动。"""

    def __init__(self, reason: str, message: str, report: Optional["CollectReport"] = None) -> None:
        super().__init__(f"{reason}: {message}")
        self.reason = reason
        self.message = message
        self.report = report

    @property
    def published(self) -> bool:
        return False


# ---------------------------------------------------------------- 传输层


@dataclass
class WikiResponse:
    """注入式传输层的返回（默认实现见 `_urllib_fetch`）。"""

    status: int
    body: bytes = b""
    headers: Dict[str, str] = field(default_factory=dict)


FetchFn = Callable[..., WikiResponse]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _header(headers: Dict[str, str], name: str) -> Optional[str]:
    for key, value in headers.items():
        if key.lower() == name:
            return value
    return None


def _finite_nonnegative(value: float) -> Optional[float]:
    if not math.isfinite(value) or value < 0:
        return None
    return value


def retry_after_seconds(headers: Dict[str, str], *, now: Optional[datetime] = None) -> Optional[float]:
    """解析 Retry-After（秒数或 HTTP 日期）；无法解析返回 None。"""
    raw = _header(headers, "retry-after")
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        numeric = float(text)
    except (TypeError, ValueError):
        numeric = None
    if numeric is not None:
        return _finite_nonnegative(numeric)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    try:
        moment = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        return None
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return _finite_nonnegative((moment - current).total_seconds())


def _urllib_fetch(url: str, *, max_bytes: int, timeout: float) -> WikiResponse:
    """默认传输：与 what_library 同一套代理语义（net_common.build_opener）。"""
    opener = net_common.build_opener(None)
    opener.add_handler(_NoRedirect())
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            status = int(response.getcode())
            headers = {str(k).lower(): str(v) for k, v in (response.headers or {}).items()}
            body = response.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        headers = {str(k).lower(): str(v) for k, v in (exc.headers or {}).items()}
        return WikiResponse(status=int(exc.code), body=b"", headers=headers)
    except Exception as exc:
        raise WikiTransportError(f"{type(exc).__name__}: {exc}: {url[:160]}") from exc
    return WikiResponse(status=status, body=body, headers=headers)


class WikiClient:
    """MediaWiki `api.php` 客户端：重试、限流、续页透传、结构校验。"""

    def __init__(
        self,
        *,
        api_base: str = API_BASE,
        fetch: Optional[FetchFn] = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        timeout: float = DEFAULT_TIMEOUT,
        max_bytes: int = MAX_RESPONSE_BYTES,
        max_retry_wait: float = DEFAULT_MAX_RETRY_WAIT,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.api_base = api_base
        self.max_retries = max_retries
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.max_retry_wait = max_retry_wait
        self._fetch: FetchFn = fetch or _urllib_fetch
        self._sleep = sleep
        self.requests = 0
        self.retries = 0
        self.waits: List[float] = []
        # 每类请求次数：报告用来说明「真的只拉了变更页」。
        self.requests_by_kind: Dict[str, int] = {}

    def build_url(self, params: Dict[str, Any]) -> str:
        encoded = urllib.parse.urlencode(
            {key: str(value) for key, value in params.items()}, quote_via=urllib.parse.quote
        )
        return f"{self.api_base}?{encoded}"

    def request(self, params: Dict[str, Any], *, kind: str) -> Dict[str, Any]:
        """单次查询；429 按 Retry-After 有限次重试，5xx 按固定退避重试。"""
        url = self.build_url(params)
        attempt = 0
        while True:
            self.requests += 1
            self.requests_by_kind[kind] = self.requests_by_kind.get(kind, 0) + 1
            response = self._fetch(url, max_bytes=self.max_bytes, timeout=self.timeout)
            status = int(response.status)
            if status == 200:
                if len(response.body) > self.max_bytes:
                    raise WikiContractError(
                        f"响应 {len(response.body)} 字节超过上限 {self.max_bytes}: {url[:160]}"
                    )
                payload = _decode_payload(response.body, url)
                _check_api_errors(payload, url)
                return payload
            if status == 429:
                wait = retry_after_seconds(response.headers)
                if attempt >= self.max_retries:
                    raise WikiRateLimited(url, wait, attempt)
                if wait is not None and wait > self.max_retry_wait:
                    raise WikiRateLimited(url, wait, attempt)
                self.retries += 1
                self._sleep(self._bounded(wait, attempt))
                attempt += 1
                continue
            if 500 <= status < 600 and attempt < self.max_retries:
                self.retries += 1
                self._sleep(self._bounded(None, attempt))
                attempt += 1
                continue
            raise WikiHttpError(status, url)

    def _bounded(self, wait: Optional[float], attempt: int) -> float:
        base = DEFAULT_RETRY_SLEEPS[min(attempt, len(DEFAULT_RETRY_SLEEPS) - 1)] if wait is None else wait
        bounded = min(base, self.max_retry_wait)
        self.waits.append(bounded)
        return bounded

    def paginate(self, params: Dict[str, Any], *, kind: str) -> Iterator[Dict[str, Any]]:
        """透传整个 `continue` 对象直到没有续页。

        续页标记失效时 MediaWiki 忽略它并从头发，表现为同一个 pageid 又出现；续页对象
        原样不变也说明没有前进。两种都抛 ContinueTokenError，由上层重扫。
        """
        current = dict(params)
        seen_continue: Set[str] = set()
        for _step in range(MAX_CONTINUE_STEPS):
            payload = self.request(current, kind=kind)
            yield payload
            continuation = payload.get("continue")
            if not continuation:
                return
            if not isinstance(continuation, dict):
                raise WikiContractError(f"continue 不是对象: {continuation!r}")
            token = json.dumps(continuation, ensure_ascii=False, sort_keys=True)
            if token in seen_continue:
                raise ContinueTokenError(f"续页标记没有前进: {token}")
            seen_continue.add(token)
            current.update(continuation)
        raise ContinueTokenError(f"续页超过 {MAX_CONTINUE_STEPS} 步仍未结束")


def _decode_payload(body: bytes, url: str) -> Dict[str, Any]:
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WikiContractError(f"响应不是 UTF-8: {exc}: {url[:160]}") from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise WikiContractError(f"响应不是 JSON: {exc}: {url[:160]}") from exc
    if not isinstance(payload, dict):
        raise WikiContractError(f"响应顶层不是对象: {url[:160]}")
    return payload


def _check_api_errors(payload: Dict[str, Any], url: str) -> None:
    error = payload.get("error")
    if error:
        code = error.get("code") if isinstance(error, dict) else None
        info = error.get("info") if isinstance(error, dict) else error
        raise WikiContractError(f"API 报错 code={code!r}: {info}: {url[:160]}")
    warnings = payload.get("warnings")
    if warnings:
        # 警告通常意味着参数没被识别，那样拿到的数据是「按错误口径」的结果，不能当成功。
        raise WikiContractError(
            f"API 警告（参数未生效）: {json.dumps(warnings, ensure_ascii=False)[:400]}"
        )


# ---------------------------------------------------------------- 命名空间


@dataclass(frozen=True)
class NamespaceSpec:
    """一个详情族的枚举口径。`content_batch` 只影响正文请求，不影响清单扫描。"""

    ns: int
    label: str
    title_prefix: str
    content_batch: int

    @property
    def batch(self) -> int:
        return min(self.content_batch, MAX_PAGEIDS_PER_REQUEST)


NAMESPACE_SPECS: Dict[int, NamespaceSpec] = {
    3000: NamespaceSpec(3000, "旅人详情", "旅人详情:", 8),
    3002: NamespaceSpec(3002, "秘纹详情", "秘纹详情:", 50),
    3004: NamespaceSpec(3004, "道具详情", "道具详情:", 50),
}
ALL_NAMESPACE_SPECS: Dict[int, NamespaceSpec] = NAMESPACE_SPECS
ACTIVE_NAMESPACE_SPECS: Dict[int, NamespaceSpec] = {
    ns: NAMESPACE_SPECS[ns] for ns in sorted(what_source_policy.ACTIVE_WIKI_NAMESPACES)
}


# ---------------------------------------------------------------- 快照数据结构


@dataclass
class PageRecord:
    """快照里的一页：身份 + 修订 + 正文哈希 + 正文文件引用。"""

    ns: int
    pageid: int
    title: str
    revid: int
    rev_timestamp: str
    body_sha256: str
    body_bytes: int
    body_path: str
    fetched_at: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ns": self.ns,
            "pageid": self.pageid,
            "title": self.title,
            "revid": self.revid,
            "rev_timestamp": self.rev_timestamp,
            "body_sha256": self.body_sha256,
            "body_bytes": self.body_bytes,
            "body_path": self.body_path,
            "fetched_at": self.fetched_at,
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "PageRecord":
        return cls(
            ns=int(payload["ns"]),
            pageid=int(payload["pageid"]),
            title=str(payload["title"]),
            revid=int(payload["revid"]),
            rev_timestamp=str(payload["rev_timestamp"]),
            body_sha256=str(payload["body_sha256"]),
            body_bytes=int(payload["body_bytes"]),
            body_path=str(payload["body_path"]),
            fetched_at=str(payload["fetched_at"]),
        )


@dataclass
class Snapshot:
    """一份可离线重放的快照。正文按需读取，`verify` 时逐页校验哈希与 JSON。"""

    root: Path
    source: str
    api_base: str
    generated_at: str
    pages: List[PageRecord]
    namespaces: List[Dict[str, Any]]
    totals: Dict[str, Any]
    anomalies: List[Dict[str, Any]]
    source_policy: Optional[str] = None
    partial: Optional[bool] = None

    def by_namespace(self, ns: int) -> List[PageRecord]:
        return [record for record in self.pages if record.ns == ns]

    def read_bytes(self, record: PageRecord) -> bytes:
        try:
            return (self.root / record.body_path).read_bytes()
        except OSError as exc:
            raise SnapshotError(f"正文缺失: {record.body_path}: {exc}") from exc

    def read_text(self, record: PageRecord) -> str:
        try:
            return self.read_bytes(record).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SnapshotError(f"正文不是 UTF-8: {record.body_path}: {exc}") from exc

    def read_json(self, record: PageRecord) -> Dict[str, Any]:
        try:
            payload = json.loads(self.read_text(record))
        except json.JSONDecodeError as exc:
            raise SnapshotError(f"正文不是 JSON: {record.body_path}: {exc}") from exc
        if not isinstance(payload, dict):
            raise SnapshotError(f"正文顶层不是对象: {record.body_path}")
        return payload


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat()


def load_snapshot(root: Path, *, verify: bool = True) -> Snapshot:
    """读快照清单；`verify=True` 时逐页校验正文长度、哈希和 JSON 结构。"""
    root = Path(root)
    manifest_path = root / MANIFEST_NAME
    if not manifest_path.exists():
        raise SnapshotError(f"快照清单不存在: {manifest_path}")
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SnapshotError(f"快照清单不可读: {manifest_path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise SnapshotError(f"快照清单顶层不是对象: {manifest_path}")
    if payload.get("schema") != SCHEMA:
        raise SnapshotError(f"快照 schema 不符: {payload.get('schema')!r} != {SCHEMA!r}")
    pages_raw = payload.get("pages")
    if not isinstance(pages_raw, list) or not pages_raw:
        raise SnapshotError("快照清单没有任何页")
    pages: List[PageRecord] = []
    seen: Set[int] = set()
    for item in pages_raw:
        if not isinstance(item, dict):
            raise SnapshotError(f"清单条目不是对象: {item!r}")
        record = PageRecord.from_dict(item)
        if record.pageid in seen:
            raise SnapshotError(f"清单 pageid 重复: {record.pageid}")
        seen.add(record.pageid)
        pages.append(record)
    raw_policy = payload.get("source_policy")
    raw_partial = payload.get("partial")
    snapshot = Snapshot(
        root=root,
        source=str(payload.get("source")),
        api_base=str(payload.get("api_base")),
        generated_at=str(payload.get("generated_at")),
        pages=pages,
        namespaces=list(payload.get("namespaces") or []),
        totals=dict(payload.get("totals") or {}),
        anomalies=list(payload.get("anomalies") or []),
        source_policy=raw_policy if isinstance(raw_policy, str) else None,
        partial=raw_partial if isinstance(raw_partial, bool) else None,
    )
    if verify:
        for record in snapshot.pages:
            data = snapshot.read_bytes(record)
            if len(data) != record.body_bytes:
                raise SnapshotError(
                    f"正文长度不符: {record.body_path}: {len(data)} != {record.body_bytes}"
                )
            if _sha256(data) != record.body_sha256:
                raise SnapshotError(f"正文哈希不符: {record.body_path}")
            snapshot.read_json(record)
    return snapshot


def replay_snapshot(root: Path) -> Dict[str, Any]:
    """完全离线的重放：不联网，只按清单把正文读出来。"""
    snapshot = load_snapshot(root, verify=True)
    pages: List[Dict[str, Any]] = []
    for record in snapshot.pages:
        item = record.to_dict()
        item["body"] = snapshot.read_text(record)
        pages.append(item)
    return {
        "schema": SCHEMA,
        "source": snapshot.source,
        "source_policy": snapshot.source_policy,
        "partial": snapshot.partial,
        "api_base": snapshot.api_base,
        "generated_at": snapshot.generated_at,
        "namespaces": snapshot.namespaces,
        "totals": snapshot.totals,
        "anomalies": snapshot.anomalies,
        "pages": pages,
    }


def export_bundle(root: Path, out_path: Path) -> Dict[str, Any]:
    """把快照摊平成单文件交接包并落盘（正文内联，离线可重放）。"""
    bundle = replay_snapshot(root)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    temp = out_path.with_name(f".{out_path.name}.{time.time_ns()}.tmp")
    temp.write_text(json.dumps(bundle, ensure_ascii=False, indent=1), encoding="utf-8")
    temp.replace(out_path)
    return {
        "path": str(out_path),
        "pages": len(bundle["pages"]),
        "bytes": out_path.stat().st_size,
        "sha256": _sha256(out_path.read_bytes()),
    }


# ---------------------------------------------------------------- 采集


@dataclass
class CollectReport:
    """一轮采集的结果。`published=True` 才代表 manifest 已是完整可用的新一代。"""

    snapshot: str
    published: bool
    generated_at: str
    totals: Dict[str, int]
    namespaces: List[Dict[str, Any]]
    anomalies: List[Dict[str, Any]]
    requests_by_kind: Dict[str, int]
    retries: int
    rescans: int
    resumed: bool
    source_policy: Optional[str] = None
    partial: bool = False
    production_usable: bool = True
    non_production_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "snapshot": self.snapshot,
            "published": self.published,
            "source_policy": self.source_policy,
            "partial": self.partial,
            "production_usable": self.production_usable,
            "generated_at": self.generated_at,
            "totals": self.totals,
            "namespaces": self.namespaces,
            "anomalies": self.anomalies,
            "requests_by_kind": self.requests_by_kind,
            "retries": self.retries,
            "rescans": self.rescans,
            "resumed": self.resumed,
        }
        if self.non_production_reason:
            payload["non_production_reason"] = self.non_production_reason
        return payload


@dataclass
class _ManifestEntry:
    ns: int
    pageid: int
    title: str


@dataclass
class _Revision:
    pageid: int
    ns: int
    title: str
    revid: int
    timestamp: str


class Collector:
    """把 xtlrwiki 的指定命名空间采成一份快照（同一目录上原地升级到新一代）。"""

    def __init__(
        self,
        snapshot_dir: Path,
        *,
        client: Optional[WikiClient] = None,
        specs: Optional[Dict[int, NamespaceSpec]] = None,
        rescans: int = DEFAULT_RESCANS,
        allow_partial: bool = False,
        prune_stale: bool = False,
    ) -> None:
        self.root = Path(snapshot_dir)
        self.client = client or WikiClient()
        self.specs = dict(ACTIVE_NAMESPACE_SPECS) if specs is None else dict(specs)
        self.namespace_order = sorted(self.specs)
        self.rescans = rescans
        self.allow_partial = allow_partial
        self.prune_stale = prune_stale
        self.anomalies: List[Dict[str, Any]] = []
        self.rescan_count = 0
        self._preflight_passed = False
        self.production_usable = (
            not self.allow_partial
            and set(self.namespace_order) == set(what_source_policy.ACTIVE_WIKI_NAMESPACES)
        )

    def _effective_source_policy(self) -> Optional[str]:
        if set(self.namespace_order) & set(what_source_policy.DEPRECATED_WIKI_NAMESPACES):
            return None
        return what_source_policy.SOURCE_POLICY

    def _non_production_reason(self) -> Optional[str]:
        if self.production_usable:
            return None
        return "历史诊断或部分采集输出，非生产可用，不可供生产建代"

    # ------------------------------------------------------------ 入口

    def collect(self) -> CollectReport:
        """跑完整一轮。要么返回 `published=True` 的报告，要么抛 CollectFailed。

        传输/契约类失败在这里统一收敛成 CollectFailed（原因码见 `_reason_for`），原始异常
        留在 `__cause__` 上：调用方只需判断「有没有拿到已发布的完整代」，不会误用半份结果。
        预检阶段拒绝（如 `source_policy_mismatch`）绝不覆写既有报告或删改旧文件。
        """
        self._preflight_passed = False
        try:
            return self._collect()
        except CollectFailed as exc:
            if self._preflight_passed:
                self._write_failure_report(exc.reason, exc.message)
            raise
        except WikiError as exc:
            reason = _reason_for(exc)
            if self._preflight_passed:
                self._write_failure_report(reason, str(exc))
            raise CollectFailed(reason, str(exc), self._report()) from exc

    def _write_failure_report(self, reason: str, message: str) -> None:
        """失败也留证据：report 里 published=False，manifest 不动。"""
        payload = self._report().to_dict()
        payload["reason"] = reason
        payload["message"] = message
        payload["failed_at"] = _now_iso()
        try:
            net_common.atomic_write(
                self.root / RUN_REPORT_NAME, json.dumps(payload, ensure_ascii=False, indent=1)
            )
        except OSError:
            # 报告写不下去不能盖住真正的失败原因。
            pass

    def _collect(self) -> CollectReport:
        self._validate_existing_state()
        self._require_full_coverage()
        previous = self._load_previous()
        checkpoint = self._load_checkpoint()
        known = self._known_records(previous, checkpoint)
        self._preflight_passed = True
        self.root.mkdir(parents=True, exist_ok=True)
        records: Dict[int, PageRecord] = {}
        review: List[Dict[str, Any]] = []
        totals = {"pages": 0, "reused": 0, "fetched": 0, "removed": 0}

        for ns in self.namespace_order:
            spec = self.specs[ns]
            entries = self._scan_namespace(spec)
            revisions = self._scan_revisions(spec)
            self._reconcile(spec, entries, revisions)
            removed = self._removed_pages(spec, entries, known)
            for item in removed:
                self.anomalies.append({"code": "page_removed", "detail": item})
            want = self._plan(spec, entries, revisions, known)
            # 可复用的按 known 收，需要重抓的由抓取阶段补上。
            for entry in entries:
                if entry.pageid in want:
                    continue
                record = known[entry.pageid]
                records[entry.pageid] = record
            fetched = self._fetch_bodies(spec, revisions, want, records)
            review.append(
                {
                    "ns": spec.ns,
                    "label": spec.label,
                    "title_prefix": spec.title_prefix,
                    "content_batch": spec.batch,
                    "scanned": len(entries),
                    "reused": len(entries) - len(want),
                    "fetched": fetched,
                    "removed": removed,
                }
            )
            totals["pages"] += len(entries)
            totals["reused"] += len(entries) - len(want)
            totals["fetched"] += fetched
            totals["removed"] += len(removed)

        self._check_coverage(totals, records)
        is_partial = bool(
            self.allow_partial
            or set(self.namespace_order) != set(what_source_policy.ACTIVE_WIKI_NAMESPACES)
        )
        non_prod_reason = self._non_production_reason()
        manifest: Dict[str, Any] = {
            "schema": SCHEMA,
            "source": SOURCE,
            "source_policy": self._effective_source_policy(),
            "api_base": self.client.api_base,
            "generated_at": _now_iso(),
            "partial": is_partial,
            "production_usable": self.production_usable,
            "namespaces": review,
            "totals": totals,
            "anomalies": self.anomalies,
            "pages": [records[pageid].to_dict() for pageid in sorted(records)],
        }
        if non_prod_reason:
            manifest["non_production_reason"] = non_prod_reason
        self._write_manifest(manifest)
        if self.prune_stale:
            self._prune(records)
        report = CollectReport(
            snapshot=str(self.root),
            published=True,
            generated_at=manifest["generated_at"],
            totals=totals,
            namespaces=review,
            anomalies=list(self.anomalies),
            requests_by_kind=dict(self.client.requests_by_kind),
            retries=self.client.retries,
            rescans=self.rescan_count,
            resumed=checkpoint is not None,
            source_policy=manifest["source_policy"],
            partial=is_partial,
            production_usable=self.production_usable,
            non_production_reason=non_prod_reason,
        )
        self._write_run_report(report)
        self._clear_checkpoint()
        return report

    # ------------------------------------------------------------ 清单与修订

    def _scan_namespace(self, spec: NamespaceSpec) -> List[_ManifestEntry]:
        def run() -> List[_ManifestEntry]:
            return [
                _ManifestEntry(ns=spec.ns, pageid=pageid, title=title)
                for pageid, title in list_namespace_titles(self.client, spec.ns).items()
            ]

        return self._with_rescan(spec, "listing", run)

    def _scan_revisions(self, spec: NamespaceSpec) -> List[_Revision]:
        def run() -> List[_Revision]:
            params = {
                "action": "query",
                "format": "json",
                "formatversion": 2,
                "generator": "allpages",
                "gapnamespace": spec.ns,
                "gaplimit": SCAN_BATCH,
                "gapfilterredir": "nonredirects",
                "prop": "revisions|info",
                "rvprop": "ids|timestamp",
            }
            revisions: List[_Revision] = []
            seen: Set[int] = set()
            for payload in self.client.paginate(params, kind="revision"):
                for page in _query_pages(payload):
                    pageid = _require_int(page, "pageid")
                    if page.get("missing"):
                        raise WikiContractError(f"修订扫描里出现缺页: {page.get('title')!r}")
                    if pageid in seen:
                        raise ContinueTokenError(f"修订扫描 pageid 重复（续页标记失效？）: {pageid}")
                    seen.add(pageid)
                    revision = _first_revision(page)
                    lastrevid = page.get("lastrevid")
                    if lastrevid is not None and _require_int(page, "lastrevid") != revision["revid"]:
                        raise WikiContractError(
                            f"lastrevid={lastrevid} 与 revisions[0].revid={revision['revid']} 不一致: "
                            f"{page.get('title')!r}"
                        )
                    revisions.append(
                        _Revision(
                            pageid=pageid,
                            ns=_require_int(page, "ns"),
                            title=_require_str(page, "title"),
                            revid=revision["revid"],
                            timestamp=revision["timestamp"],
                        )
                    )
            return revisions

        return self._with_rescan(spec, "revision", run)

    def _with_rescan(self, spec: NamespaceSpec, stage: str, run: Callable[[], List[Any]]) -> List[Any]:
        """续页标记失效时重扫清单（有限次）；仍失败就整轮失败，不带半份清单往下走。"""
        last: Optional[ContinueTokenError] = None
        for attempt in range(self.rescans + 1):
            try:
                return run()
            except ContinueTokenError as exc:
                last = exc
                if attempt >= self.rescans:
                    break
                self.rescan_count += 1
                self.anomalies.append(
                    {
                        "code": "continue_token_invalid",
                        "detail": {"ns": spec.ns, "stage": stage, "message": str(exc)},
                    }
                )
        raise last

    def _reconcile(
        self, spec: NamespaceSpec, entries: List[_ManifestEntry], revisions: List[_Revision]
    ) -> None:
        """清单与修订必须一一对应；重定向/撤页/非图鉴页在这里暴露。"""
        if not entries:
            raise CollectFailed(
                "empty_namespace",
                f"ns{spec.ns}（{spec.label}）清单为空，不写空代清单",
                self._report(),
            )
        by_pageid: Dict[int, _Revision] = {}
        for revision in revisions:
            if revision.pageid in by_pageid:
                raise CollectFailed(
                    "duplicate_revision",
                    f"ns{spec.ns} 修订扫描重复 pageid {revision.pageid}",
                    self._report(),
                )
            by_pageid[revision.pageid] = revision
        entry_ids = {entry.pageid for entry in entries}
        revision_ids = set(by_pageid)
        only_listing = sorted(entry_ids - revision_ids)
        only_revision = sorted(revision_ids - entry_ids)
        if only_listing or only_revision:
            raise CollectFailed(
                "manifest_revision_mismatch",
                f"ns{spec.ns} 清单与修订不一致：只在清单 {only_listing[:5]}，只在修订 {only_revision[:5]}",
                self._report(),
            )
        titles: Dict[str, int] = {}
        for entry in entries:
            if entry.ns != spec.ns:
                raise CollectFailed(
                    "namespace_mismatch",
                    f"ns{spec.ns} 清单里出现 ns{entry.ns} 的页 {entry.title!r}",
                    self._report(),
                )
            if not entry.title.startswith(spec.title_prefix):
                raise CollectFailed(
                    "unexpected_title_prefix",
                    f"ns{spec.ns} 出现非「{spec.title_prefix}」前缀的页 {entry.title!r}，不当作详情解析",
                    self._report(),
                )
            if entry.title in titles:
                raise CollectFailed(
                    "duplicate_title",
                    f"ns{spec.ns} 标题重复 {entry.title!r}（pageid {titles[entry.title]} 与 {entry.pageid}）",
                    self._report(),
                )
            titles[entry.title] = entry.pageid
            revision = by_pageid[entry.pageid]
            if revision.ns != spec.ns or revision.title != entry.title:
                raise CollectFailed(
                    "revision_identity_mismatch",
                    f"ns{spec.ns} pageid {entry.pageid} 身份在两处响应对不上："
                    f"{entry.title!r} vs {revision.title!r} (ns{revision.ns})",
                    self._report(),
                )

    # ------------------------------------------------------------ 复用与抓取

    def _known_records(
        self, previous: Optional[Snapshot], checkpoint: Optional[Dict[str, Any]]
    ) -> Dict[int, PageRecord]:
        """上一代清单 + 本轮断点：同一 pageid 以断点（更新）为准。"""
        known: Dict[int, PageRecord] = {}
        if previous is not None:
            for record in previous.pages:
                known[record.pageid] = record
        if checkpoint is not None:
            for item in checkpoint.get("records") or []:
                record = PageRecord.from_dict(item)
                known[record.pageid] = record
        return known

    def _removed_pages(
        self, spec: NamespaceSpec, entries: List[_ManifestEntry], known: Dict[int, PageRecord]
    ) -> List[Dict[str, Any]]:
        current = {entry.pageid for entry in entries}
        removed: List[Dict[str, Any]] = []
        for pageid in sorted(known):
            record = known[pageid]
            if record.ns != spec.ns or pageid in current:
                continue
            removed.append(
                {"ns": spec.ns, "pageid": pageid, "title": record.title, "revid": record.revid}
            )
        return removed

    def _plan(
        self,
        spec: NamespaceSpec,
        entries: List[_ManifestEntry],
        revisions: List[_Revision],
        known: Dict[int, PageRecord],
    ) -> List[int]:
        """需要重抓正文的 pageid：修订号变了，或本地没有已验正文。"""
        by_pageid = {revision.pageid: revision for revision in revisions}
        want: List[int] = []
        for entry in entries:
            revision = by_pageid[entry.pageid]
            candidate = known.get(entry.pageid)
            if candidate is None:
                want.append(entry.pageid)
                continue
            if candidate.revid != revision.revid:
                self.anomalies.append(
                    {
                        "code": "revision_changed",
                        "detail": {
                            "ns": spec.ns,
                            "pageid": entry.pageid,
                            "title": entry.title,
                            "from": candidate.revid,
                            "to": revision.revid,
                        },
                    }
                )
                want.append(entry.pageid)
                continue
            if self._reusable(candidate):
                continue
            want.append(entry.pageid)
        return want

    def _reusable(self, record: PageRecord) -> bool:
        """已验正文：文件在、长度与哈希对、能当 JSON 对象读。否则老实重抓。"""
        path = self.root / record.body_path
        try:
            data = path.read_bytes()
        except OSError:
            self.anomalies.append(
                {"code": "cache_body_missing", "detail": {"pageid": record.pageid, "path": record.body_path}}
            )
            return False
        if len(data) != record.body_bytes or _sha256(data) != record.body_sha256:
            self.anomalies.append(
                {"code": "cache_body_mismatch", "detail": {"pageid": record.pageid, "path": record.body_path}}
            )
            return False
        try:
            payload = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.anomalies.append(
                {"code": "cache_body_invalid", "detail": {"pageid": record.pageid, "path": record.body_path}}
            )
            return False
        return isinstance(payload, dict)

    def _fetch_bodies(
        self,
        spec: NamespaceSpec,
        revisions: List[_Revision],
        want: List[int],
        records: Dict[int, PageRecord],
    ) -> int:
        by_pageid = {revision.pageid: revision for revision in revisions}
        fetched = 0
        for start in range(0, len(want), spec.batch):
            chunk = want[start : start + spec.batch]
            for record in self._fetch_batch(spec, by_pageid, chunk):
                records[record.pageid] = record
                fetched += 1
            # 每批落一次断点：中断后重跑不会重抓已完成的批。
            self._save_checkpoint(records)
        return fetched

    def _fetch_batch(
        self, spec: NamespaceSpec, by_pageid: Dict[int, _Revision], chunk: List[int]
    ) -> List[PageRecord]:
        params = {
            "action": "query",
            "format": "json",
            "formatversion": 2,
            "pageids": "|".join(str(pageid) for pageid in chunk),
            "prop": "revisions|info",
            "rvprop": "ids|timestamp|content",
            "rvslots": "main",
        }
        payload = self.client.request(params, kind="content")
        seen: Set[int] = set()
        out: List[PageRecord] = []
        for page in _query_pages(payload):
            if page.get("missing"):
                raise CollectFailed(
                    "page_missing",
                    f"ns{spec.ns} 请求的页在正文阶段缺失（已撤页或改重定向）: {page.get('title')!r}",
                    self._report(),
                )
            pageid = _require_int(page, "pageid")
            if pageid in seen:
                raise CollectFailed(
                    "duplicate_page_in_content",
                    f"ns{spec.ns} 正文响应重复 pageid {pageid}",
                    self._report(),
                )
            seen.add(pageid)
            if pageid not in chunk:
                raise CollectFailed(
                    "unexpected_page_in_content",
                    f"ns{spec.ns} 正文响应出现未请求的 pageid {pageid}",
                    self._report(),
                )
            out.append(self._record_from_page(spec, by_pageid, page))
        missing = sorted(set(chunk) - seen)
        if missing:
            raise CollectFailed(
                "page_not_returned",
                f"ns{spec.ns} 正文阶段没有返回这些 pageid: {missing}",
                self._report(),
            )
        return out

    def _record_from_page(
        self, spec: NamespaceSpec, by_pageid: Dict[int, _Revision], page: Dict[str, Any]
    ) -> PageRecord:
        pageid = _require_int(page, "pageid")
        title = _require_str(page, "title")
        revision = _first_revision(page)
        scanned = by_pageid[pageid]
        if revision["revid"] != scanned.revid:
            # 扫描与拉正文之间页面又被编辑：以真正拿到的正文为准，但必须留痕。
            self.anomalies.append(
                {
                    "code": "revid_drift",
                    "detail": {
                        "ns": spec.ns,
                        "pageid": pageid,
                        "title": title,
                        "scanned": scanned.revid,
                        "fetched": revision["revid"],
                    },
                }
            )
        slots = revision.get("slots")
        if not isinstance(slots, dict) or not isinstance(slots.get("main"), dict):
            raise CollectFailed(
                "content_slot_missing",
                f"ns{spec.ns} pageid {pageid} 响应缺少 revisions[0].slots.main",
                self._report(),
            )
        content = slots["main"].get("content")
        if not isinstance(content, str):
            raise CollectFailed(
                "content_missing",
                f"ns{spec.ns} pageid {pageid} 的 slots.main.content 不是字符串",
                self._report(),
            )
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            raise CollectFailed(
                "bad_body_json",
                f"ns{spec.ns} pageid {pageid} 正文不是 JSON: {exc}",
                self._report(),
            ) from exc
        if not isinstance(parsed, dict):
            raise CollectFailed(
                "bad_body_json",
                f"ns{spec.ns} pageid {pageid} 正文顶层不是对象",
                self._report(),
            )
        data = content.encode("utf-8")
        body_path = f"{PAGES_DIR}/ns{spec.ns}/{pageid}.r{revision['revid']}.json"
        _write_atomic(self.root / body_path, data)
        return PageRecord(
            ns=spec.ns,
            pageid=pageid,
            title=title,
            revid=revision["revid"],
            rev_timestamp=revision["timestamp"],
            body_sha256=_sha256(data),
            body_bytes=len(data),
            body_path=body_path,
            fetched_at=_now_iso(),
        )

    # ------------------------------------------------------------ 落盘与预检

    def _validate_existing_state(self) -> None:
        """A4 预检：在写文件、剪枝或发请求之前校验现存快照与断点策略。"""
        expected_policy = self._effective_source_policy()
        expected_active = set(what_source_policy.ACTIVE_WIKI_NAMESPACES)

        manifest_path = self.root / MANIFEST_NAME
        if manifest_path.exists():
            try:
                manifest_payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise CollectFailed(
                    "previous_snapshot_invalid",
                    f"上一代快照清单不可读，拒绝在其上继续（请人工移至备份目录后再重跑）: {exc}",
                    self._report(),
                ) from exc
            if not isinstance(manifest_payload, dict):
                raise CollectFailed(
                    what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
                    f"现有快照清单结构异常（非对象）：{manifest_path}；请操作员人工移至备份目录后再重跑",
                    self._report(),
                )
            if manifest_payload.get("source") != SOURCE or manifest_payload.get("schema") != SCHEMA:
                raise CollectFailed(
                    what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
                    f"现有快照 {manifest_path} 来源或 schema 不匹配（source={manifest_payload.get('source')!r}, "
                    f"schema={manifest_payload.get('schema')!r}）；请操作员人工移至备份目录后再重跑",
                    self._report(),
                )
            existing_policy = manifest_payload.get("source_policy")
            if existing_policy != expected_policy:
                raise CollectFailed(
                    what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
                    f"现有快照 {manifest_path} 来源策略不匹配（source_policy={existing_policy!r}，"
                    f"当前要求 {expected_policy!r}）；请操作员人工移至备份目录后再重跑",
                    self._report(),
                )
            manifest_ns: Set[int] = set()
            for row in manifest_payload.get("namespaces") or []:
                if isinstance(row, dict) and isinstance(row.get("ns"), int) and not isinstance(row.get("ns"), bool):
                    manifest_ns.add(int(row["ns"]))
            for item in manifest_payload.get("pages") or []:
                if isinstance(item, dict) and isinstance(item.get("ns"), int) and not isinstance(item.get("ns"), bool):
                    manifest_ns.add(int(item["ns"]))
            if not self.allow_partial:
                if manifest_payload.get("partial") is True or manifest_ns != expected_active:
                    raise CollectFailed(
                        what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
                        f"现有快照 {manifest_path} 命名空间集合或 partial 标志不符"
                        f"（namespaces={sorted(manifest_ns)}, partial={manifest_payload.get('partial')!r}，"
                        f"当前要求 {sorted(expected_active)}）；请操作员人工移至备份目录后再重跑",
                        self._report(),
                    )

        checkpoint_path = self.root / CHECKPOINT_NAME
        if checkpoint_path.exists():
            try:
                cp_payload = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise CollectFailed(
                    "checkpoint_invalid",
                    f"断点文件不可读（请人工确认并移走或清理后重跑）: {checkpoint_path}: {exc}",
                    self._report(),
                ) from exc
            if not isinstance(cp_payload, dict):
                raise CollectFailed(
                    what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
                    f"断点文件结构异常（非对象）：{checkpoint_path}；请操作员人工移至备份目录后再重跑",
                    self._report(),
                )
            if cp_payload.get("source") != SOURCE or cp_payload.get("source_policy") != expected_policy:
                raise CollectFailed(
                    what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
                    f"现有断点 {checkpoint_path} 来源策略不匹配（source={cp_payload.get('source')!r}, "
                    f"source_policy={cp_payload.get('source_policy')!r}，当前要求 {expected_policy!r}）；"
                    "请操作员人工移至备份目录后再重跑",
                    self._report(),
                )
            cp_ns: Set[int] = set()
            for ns_item in cp_payload.get("namespaces") or []:
                if isinstance(ns_item, int) and not isinstance(ns_item, bool):
                    cp_ns.add(int(ns_item))
            if not self.allow_partial and cp_ns and cp_ns != expected_active:
                raise CollectFailed(
                    what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
                    f"现有断点 {checkpoint_path} 命名空间集合不匹配（{sorted(cp_ns)} != {sorted(expected_active)}）；"
                    "请操作员人工移至备份目录后再重跑",
                    self._report(),
                )
            record_ns: Set[int] = set()
            for rec_item in cp_payload.get("records") or []:
                if isinstance(rec_item, dict) and isinstance(rec_item.get("ns"), int) and not isinstance(rec_item.get("ns"), bool):
                    record_ns.add(int(rec_item["ns"]))
            allowed_ns = set(self.specs) if self.allow_partial else expected_active
            if record_ns - allowed_ns:
                raise CollectFailed(
                    what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
                    f"现有断点 {checkpoint_path} 含非允许命名空间 {sorted(record_ns - allowed_ns)}；"
                    "请操作员人工移至备份目录后再重跑",
                    self._report(),
                )

        if not self.allow_partial:
            for deprecated_ns in sorted(what_source_policy.DEPRECATED_WIKI_NAMESPACES):
                deprecated_dir = self.root / PAGES_DIR / f"ns{deprecated_ns}"
                if deprecated_dir.exists():
                    raise CollectFailed(
                        what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
                        f"快照目录含历史命名空间目录 {deprecated_dir}；请操作员人工移至备份目录后再重跑",
                        self._report(),
                    )

    def _require_full_coverage(self) -> None:
        """生产模式仅允许活动两族一起采，禁止缩水清单或包含已弃用命名空间。"""
        if self.allow_partial:
            return
        wanted = set(self.namespace_order)
        expected = set(ACTIVE_NAMESPACE_SPECS)
        unexpected = wanted - expected
        if unexpected:
            raise CollectFailed(
                what_source_policy.ERR_SOURCE_POLICY_MISMATCH,
                f"请求包含非活动命名空间 {sorted(unexpected)}（当前策略 {what_source_policy.SOURCE_POLICY} "
                f"仅允许 {sorted(expected)}）；历史诊断请显式传 allow_partial=True 且产物不可供生产建代",
                self._report(),
            )
        if wanted != expected:
            raise CollectFailed(
                "partial_namespace_request",
                f"本次只采 {sorted(wanted)}，缺 {sorted(expected - wanted)}；缩水清单不予提交",
                self._report(),
            )

    def _check_coverage(self, totals: Dict[str, int], records: Dict[int, PageRecord]) -> None:
        if totals["pages"] != len(records):
            raise CollectFailed(
                "coverage_mismatch",
                f"清单 {totals['pages']} 页，正文只有 {len(records)} 页",
                self._report(),
            )

    def _write_manifest(self, manifest: Dict[str, Any]) -> None:
        # 原子替换：只有整轮通过才换清单，中断永远留下上一份完整快照。
        net_common.atomic_write(
            self.root / MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=1)
        )

    def _prune(self, records: Dict[int, PageRecord]) -> None:
        """仅在显式开启 `prune_stale=True` 时清理本次采集命名空间内的未引用旧正文。"""
        if not self.prune_stale:
            return
        keep = {record.body_path for record in records.values()}
        pages_dir = self.root / PAGES_DIR
        if not pages_dir.exists():
            return
        for ns in self.namespace_order:
            if ns not in what_source_policy.ACTIVE_WIKI_NAMESPACES:
                continue
            ns_dir = pages_dir / f"ns{ns}"
            if not ns_dir.exists():
                continue
            for path in sorted(ns_dir.rglob("*.json")):
                if path.relative_to(self.root).as_posix() in keep:
                    continue
                try:
                    path.unlink()
                except OSError as exc:
                    self.anomalies.append(
                        {"code": "prune_failed", "detail": {"path": str(path), "message": str(exc)}}
                    )

    def _write_run_report(self, report: CollectReport) -> None:
        net_common.atomic_write(
            self.root / RUN_REPORT_NAME, json.dumps(report.to_dict(), ensure_ascii=False, indent=1)
        )

    def _load_previous(self) -> Optional[Snapshot]:
        """只做结构校验；正文完整性交给 `_reusable` 逐页判。

        单个正文文件损坏/丢失是缓存问题，重抓即可，不该让整轮拒跑；清单本身坏掉（schema
        不对、pageid 重复、字段缺）才是真的不可信，那种情况拒绝在其上继续。
        """
        if not (self.root / MANIFEST_NAME).exists():
            return None
        try:
            return load_snapshot(self.root, verify=False)
        except SnapshotError as exc:
            raise CollectFailed(
                "previous_snapshot_invalid",
                f"上一代快照清单不可信，拒绝在其上继续（请先把目录移走再重跑）: {exc}",
                self._report(),
            ) from exc

    def _load_checkpoint(self) -> Optional[Dict[str, Any]]:
        path = self.root / CHECKPOINT_NAME
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CollectFailed(
                "checkpoint_invalid",
                f"断点文件不可读（原子写不该出现这种情况，请人工确认后删除）: {path}: {exc}",
                self._report(),
            ) from exc
        if (
            not isinstance(payload, dict)
            or payload.get("source") != SOURCE
            or payload.get("source_policy") != self._effective_source_policy()
        ):
            raise CollectFailed("checkpoint_invalid", f"断点文件结构或策略不对: {path}", self._report())
        return payload

    def _save_checkpoint(self, records: Dict[int, PageRecord]) -> None:
        payload = {
            "source": SOURCE,
            "source_policy": self._effective_source_policy(),
            "namespaces": list(self.namespace_order),
            "api_base": self.client.api_base,
            "updated_at": _now_iso(),
            "records": [records[pageid].to_dict() for pageid in sorted(records)],
        }
        net_common.atomic_write(
            self.root / CHECKPOINT_NAME, json.dumps(payload, ensure_ascii=False, indent=1)
        )

    def _clear_checkpoint(self) -> None:
        path = self.root / CHECKPOINT_NAME
        if path.exists():
            path.unlink()

    def _report(self) -> CollectReport:
        is_partial = bool(
            self.allow_partial
            or set(self.namespace_order) != set(what_source_policy.ACTIVE_WIKI_NAMESPACES)
        )
        return CollectReport(
            snapshot=str(self.root),
            published=False,
            generated_at=_now_iso(),
            totals={"pages": 0, "reused": 0, "fetched": 0, "removed": 0},
            namespaces=[],
            anomalies=list(self.anomalies),
            requests_by_kind=dict(self.client.requests_by_kind),
            retries=self.client.retries,
            rescans=self.rescan_count,
            resumed=False,
            source_policy=self._effective_source_policy(),
            partial=is_partial,
            production_usable=self.production_usable,
            non_production_reason=self._non_production_reason(),
        )


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{time.time_ns()}.tmp")
    try:
        temp.write_bytes(data)
        temp.replace(path)
    except BaseException:
        if temp.exists():
            try:
                temp.unlink()
            except OSError:
                pass
        raise


def _reason_for(exc: WikiError) -> str:
    """把传输/契约异常映射成稳定的原因码，报告和 CLI 都用它。"""
    if isinstance(exc, WikiRateLimited):
        return "rate_limited"
    if isinstance(exc, WikiHttpError):
        return "http_status"
    if isinstance(exc, WikiTransportError):
        return "network_error"
    if isinstance(exc, ContinueTokenError):
        return "continue_token_invalid"
    if isinstance(exc, WikiContractError):
        return "contract_drift"
    return "wiki_error"


def list_namespace_titles(
    client: WikiClient, namespace: int, *, check_active: Optional[Callable[[], None]] = None,
) -> Dict[int, str]:
    """读取非重定向的页面标题，不拉正文。"""
    params = {
        "action": "query", "format": "json", "formatversion": 2,
        "list": "allpages", "apnamespace": namespace, "aplimit": SCAN_BATCH,
        "apfilterredir": "nonredirects",
    }
    titles: Dict[int, str] = {}
    for payload in client.paginate(params, kind="listing"):
        if check_active is not None:
            check_active()
        for page in _query_allpages(payload):
            pageid = _require_int(page, "pageid")
            if pageid in titles:
                raise ContinueTokenError(f"清单 pageid 重复（续页标记失效？）: {pageid}")
            if _require_int(page, "ns") != namespace:
                raise WikiContractError(f"清单 pageid={pageid} 不属于 ns{namespace}")
            titles[pageid] = _require_str(page, "title")
    return titles


def read_namespace_json(client: WikiClient, namespace: int, pageid: int, title: str) -> Dict[str, Any]:
    """针对已匹配的旅人读取当前正文，并校验目录身份未变。"""
    payload = client.request({
        "action": "query", "format": "json", "formatversion": 2,
        "pageids": pageid, "prop": "revisions", "rvprop": "ids|timestamp|content", "rvslots": "main",
    }, kind="content")
    pages = _query_pages(payload)
    if len(pages) != 1 or pages[0].get("missing") or (
        pages[0].get("pageid"), pages[0].get("ns"), pages[0].get("title")
    ) != (pageid, namespace, title):
        raise WikiContractError(f"读取正文时页面身份已变化: {title!r}")
    revision = _first_revision(pages[0])
    slots = revision.get("slots")
    slot = slots.get("main") if isinstance(slots, dict) else None
    raw = slot.get("content") if isinstance(slot, dict) else None
    if not isinstance(raw, str):
        raise WikiContractError(f"页面正文缺失: {title!r}")
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise WikiContractError(f"页面正文不是合法 JSON: {title!r}") from exc
    if not isinstance(doc, dict):
        raise WikiContractError(f"页面正文不是对象: {title!r}")
    return doc


def _query_pages(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """`query.pages`（prop=revisions 形态）。"""
    return _query_list(payload, "pages")


def _query_allpages(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """`query.allpages`（list=allpages 形态）。两者不是同一个字段，不能混用。"""
    return _query_list(payload, "allpages")


def _query_list(payload: Dict[str, Any], key: str) -> List[Dict[str, Any]]:
    query = payload.get("query")
    if not isinstance(query, dict):
        return []
    rows = query.get(key)
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise WikiContractError(f"query.{key} 不是数组: {type(rows).__name__}")
    for row in rows:
        if not isinstance(row, dict):
            raise WikiContractError(f"query.{key} 条目不是对象: {row!r}")
    return rows


def _first_revision(page: Dict[str, Any]) -> Dict[str, Any]:
    revisions = page.get("revisions")
    if not isinstance(revisions, list) or not revisions:
        raise WikiContractError(f"页 {page.get('title')!r} 没有 revisions")
    revision = revisions[0]
    if not isinstance(revision, dict):
        raise WikiContractError(f"页 {page.get('title')!r} 的 revisions[0] 不是对象")
    revid = revision.get("revid")
    timestamp = revision.get("timestamp")
    if not isinstance(revid, int) or isinstance(revid, bool):
        raise WikiContractError(f"页 {page.get('title')!r} 的 revid 不是整数: {revid!r}")
    if not isinstance(timestamp, str) or not timestamp:
        raise WikiContractError(f"页 {page.get('title')!r} 的 timestamp 缺失")
    return {"revid": revid, "timestamp": timestamp, "slots": revision.get("slots")}


def _require_int(payload: Dict[str, Any], key: str) -> int:
    value = payload.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise WikiContractError(f"{key} 不是整数: {value!r}")
    return value


def _require_str(payload: Dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise WikiContractError(f"{key} 不是非空字符串: {value!r}")
    return value


# ---------------------------------------------------------------- 对外入口


def collect_snapshot(
    snapshot_dir: Path,
    *,
    client: Optional[WikiClient] = None,
    specs: Optional[Dict[int, NamespaceSpec]] = None,
    allow_partial: bool = False,
) -> CollectReport:
    """采集一份完整快照；失败抛 CollectFailed 且不改动已有 manifest。"""
    return Collector(snapshot_dir, client=client, specs=specs, allow_partial=allow_partial).collect()


# ---------------------------------------------------------------- CLI

EXIT_OK = 0
EXIT_PRECONDITION = 2
EXIT_COLLECT = 3


def _namespace_specs(namespaces: Sequence[int]) -> Dict[int, NamespaceSpec]:
    unknown = sorted(ns for ns in namespaces if ns not in NAMESPACE_SPECS)
    if unknown:
        raise SystemExit(f"未知命名空间: {unknown}（只支持 {sorted(NAMESPACE_SPECS)}）")
    return {ns: NAMESPACE_SPECS[ns] for ns in namespaces}


def cmd_collect(args: argparse.Namespace) -> int:
    # 生产默认只采活动两族；传非活动族或单族需显式 --allow-partial 且明示非生产可用。
    collector = Collector(
        Path(args.snapshot),
        client=WikiClient(max_retries=args.max_retries),
        specs=_namespace_specs(args.namespaces),
        allow_partial=bool(args.allow_partial),
    )
    try:
        report = collector.collect()
    except CollectFailed as exc:
        print(f"[FAIL] {exc.reason}: {exc.message}", file=sys.stderr)
        print("       本轮未提交清单，上一代快照保持可读。", file=sys.stderr)
        return EXIT_COLLECT
    except WikiError as exc:
        print(f"[FAIL] {type(exc).__name__}: {exc}", file=sys.stderr)
        print("       本轮未提交清单，上一代快照保持可读。", file=sys.stderr)
        return EXIT_COLLECT
    for item in report.namespaces:
        print(
            f"ns{item['ns']} {item['label']}：清单 {item['scanned']}，复用 {item['reused']}，"
            f"重抓 {item['fetched']}，撤页 {len(item['removed'])}"
        )
    print(
        f"合计 {report.totals['pages']} 页；策略 {report.source_policy or '非生产'}；"
        f"请求 {report.requests_by_kind}；重试 {report.retries} 次；重扫 {report.rescans} 次；"
        f"快照 {report.snapshot}"
    )
    if not report.production_usable:
        print(
            f"[WARN] 非生产可用：{report.non_production_reason or '不可供生产建代'}",
            file=sys.stderr,
        )
    return EXIT_OK


def cmd_verify(args: argparse.Namespace) -> int:
    root = Path(args.snapshot)
    if not (root / MANIFEST_NAME).exists():
        print(f"[FAIL] 快照清单不存在：{root / MANIFEST_NAME}", file=sys.stderr)
        return EXIT_PRECONDITION
    try:
        snapshot = load_snapshot(root, verify=True)
    except SnapshotError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return EXIT_COLLECT
    counts: Dict[int, int] = {}
    for record in snapshot.pages:
        counts[record.ns] = counts.get(record.ns, 0) + 1
    policy_label = snapshot.source_policy or "无策略"
    non_prod = (
        snapshot.source_policy != what_source_policy.SOURCE_POLICY
        or snapshot.partial is not False
        or set(counts) != set(what_source_policy.ACTIVE_WIKI_NAMESPACES)
    )
    suffix = " [非生产可用/不可供生产建代]" if non_prod else ""
    print(
        f"快照 {snapshot.generated_at}（{snapshot.source}, 策略={policy_label}）："
        f"共 {len(snapshot.pages)} 页 {dict(sorted(counts.items()))}{suffix}"
    )
    return EXIT_OK


def cmd_replay(args: argparse.Namespace) -> int:
    root = Path(args.snapshot)
    if not (root / MANIFEST_NAME).exists():
        print(f"[FAIL] 快照清单不存在：{root / MANIFEST_NAME}", file=sys.stderr)
        return EXIT_PRECONDITION
    try:
        if args.out:
            info = export_bundle(root, Path(args.out))
            print(
                f"交接包 {info['path']}（{info['pages']} 页，{info['bytes']} 字节，"
                f"sha256 {info['sha256'][:16]}…）"
            )
            return EXIT_OK
        bundle = replay_snapshot(root)
    except SnapshotError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return EXIT_COLLECT
    print(f"离线重放 {len(bundle['pages'])} 页，来源 {bundle['source']}，生成于 {bundle['generated_at']}")
    return EXIT_OK


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="xtlrwiki 活动两族详情采集器（ns3000/3004，只采集，不建库）")
    parser.add_argument("--snapshot", default=str(DEFAULT_SNAPSHOT))
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_collect = sub.add_parser("collect", help="采集/续抓快照")
    p_collect.add_argument(
        "--namespaces",
        type=int,
        nargs="+",
        default=sorted(ACTIVE_NAMESPACE_SPECS),
        choices=sorted(NAMESPACE_SPECS),
    )
    p_collect.add_argument("--max-retries", type=int, default=DEFAULT_MAX_RETRIES)
    p_collect.add_argument(
        "--allow-partial",
        action="store_true",
        help="显式允许部分/历史诊断采集（产物非生产可用，不可供生产建代）",
    )
    p_collect.set_defaults(func=cmd_collect)

    p_verify = sub.add_parser("verify", help="校验快照完整性（离线）")
    p_verify.set_defaults(func=cmd_verify)

    p_replay = sub.add_parser("replay", help="离线重放；--out 导出单文件交接包")
    p_replay.add_argument("--out", help="交接包输出路径")
    p_replay.set_defaults(func=cmd_replay)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
