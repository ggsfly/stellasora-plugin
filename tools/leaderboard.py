# -*- coding: utf-8 -*-
"""当期排行榜数据层（自 tools/service.py 与 tools/fetcher_stelladb.py 原样迁出）。

1.5.0 重写：榜单的赛季指针、BB meta 降级、FE 未开榜判定、TTL 瘦身缓存、
下载与瘦身落盘全部集中到本模块，语义零变化。渲染层（1.4.x 的文本转发节点）
留在 tools/service.py 直到步骤 5 切换，届时本模块只提供数据。

上游：AutumnVN/ssleaderboard（GitHub raw）。缓存目录由调用方显式传入，
1.5.0 起活动榜单缓存位于 <data_dir>/leaderboard/（旧 offline/ssleaderboard/
不再读写）。渲染层在 tools/leaderboard_render.py（本模块纯数据）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import hashlib
import json
import logging
import re
import time
import unicodedata
import urllib.error
import urllib.request

from net_common import atomic_write as _atomic_write

logger = logging.getLogger("stellasora.leaderboard")

_SS_LB_BASE = "https://raw.githubusercontent.com/AutumnVN/ssleaderboard/refs/heads/main"

# 赛季前缀 → 中文模式名（与 ssleaderboard 仓库 sid 约定一致）
LB_MODE_CN = {"bb": "联合讨伐", "fe": "终焉绝响"}

# 上游 {sid}.json 的 region 只有五个单服分区（各 Top100）；"all" 跨服总榜（Top500）
# 由 build_all_region 从五服合并而来，不是上游字段。键序即用户可见的列举顺序。
LB_REGION_CN: Dict[str, str] = {
    "cn": "国服",
    "jp": "日服",
    "en": "国际服",
    "kr": "韩服",
    "tw": "台服",
    "all": "全球总榜",
}

# 区服输入别名 → region key。中文按社区/官方站点的常见叫法，英文只认区服代码本身
# （en 同时被称作"美服"与"国际服"，两个都收；"全部/全球"指跨服总榜而非五个单服）。
LB_REGION_ALIASES: Dict[str, str] = {
    "国服": "cn", "cn": "cn", "國服": "cn",
    "日服": "jp", "jp": "jp", "日本服": "jp", "日": "jp",
    "国际服": "en", "國際服": "en", "美服": "en", "英语服": "en", "en": "en",
    "韩服": "kr", "韓服": "kr", "kr": "kr", "韩国服": "kr",
    "台服": "tw", "臺服": "tw", "tw": "tw", "港澳台服": "tw",
    "全球总榜": "all", "全球": "all", "全球榜": "all", "全服": "all", "全部": "all",
    "all": "all",
}

DEFAULT_REGION = "cn"


def region_label(region: str) -> str:
    """region key → 中文名；未知 key 原样返回（上游新增分区时不至于显示空白）。"""
    return LB_REGION_CN.get(region, region)


def normalize_region(raw: Any) -> Optional[str]:
    """用户输入 → region key；认不出返回 None（调用方据"未识别"给可选值提示）。

    NFKC 归一吃掉全角/半角差异，casefold 吃掉大小写；只做整值匹配，不做
    子串猜测——"日服韩服"这种粘在一起的输入宁可报未识别，也不自作主张挑一个。
    """
    if not isinstance(raw, str):
        return None
    text = unicodedata.normalize("NFKC", raw).strip().casefold()
    if not text:
        return None
    return LB_REGION_ALIASES.get(text)


def region_hint() -> str:
    """未识别区服时的可选值提示（命令与工具共用同一措辞）。"""
    pairs = "、".join(f"{name}（{key}）" for key, name in LB_REGION_CN.items())
    return f"可选：{pairs}。不填默认国服。"

# 每个转发节点承载的排名条数：Top100 拆成表头 + 4 块共 5 节点，
# 卡片预览有层次且单节点不至于过长



def format_fetch_time(fetched_at: float) -> str:
    """抓取时刻 → 时间文本（图片榜 meta 与文字榜表头共用，`MM-DD HH:MM`，24 小时制）。

    相对时间每分钟都在变：同一份缓存数据在 TTL 内会渲染出逐分钟不同的图，既
    浪费渲染也让"同数据同图"不成立。只显示到分钟则数据不变文本不变，渲染输入
    随之完全一致。始终带日期：跨午夜后仍能看出数据是哪天抓的（当天折叠成
    HH:MM 会让昨天的榜单看起来像刚抓的）。
    """
    return time.strftime("%m-%d %H:%M", time.localtime(fetched_at))


def board_fingerprint(cn_data: Dict[str, Any]) -> str:
    """国服榜单数据指纹（total + 每名 rank/id/name/score）。

    用于判断"这份数据是否与上次渲染时完全相同"：配合精确时间戳（同数据 →
    同 HTML → 同图），指纹相同即可直接复用上次的渲染结果。昵称必须入指纹：
    上游同一分钟内改名时 rank/id/score 全同，缺昵称会复用出旧昵称的图。

    序列化用 JSON 数组而非 `|` 拼接：昵称是自由文本，任何分隔符都可能出现在
    昵称里，拼接会产生"不同数据同指纹"的切分歧义（JSON 会正确转义）。
    """
    top = cn_data.get("top") or []
    payload = [
        int(cn_data.get("total") or 0),
        [
            [e.get("rank"), e.get("id"), e.get("name"), e.get("score")]
            for e in top
        ],
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def load_top(
    leaderboard_dir: Path, sid: str
) -> Tuple[Optional[Dict[str, Any]], Optional[float]]:
    """读取 {sid}_top.json 瘦身缓存，返回 (data, 落盘时的绝对抓取时刻)。

    无文件 / 结构损坏 / 时间戳缺失一律返回 (None, None)——由调用方决定重拉。

    第二项是**时间戳本身**而不是"距今秒数"：调用方若要判断新鲜度，应自己拿当前
    时钟与之比较，并在一次判定内只读一次时钟。返回 age 会让"读盘"与"比较"
    分处两个时刻，陈旧降级路径上更会把后续失败的等待时间算进抓取时刻。
    """
    f = leaderboard_dir / f"{sid}_top.json"
    if not f.is_file():
        return None, None
    try:
        payload = json.loads(f.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        logger.warning("榜单瘦身缓存损坏（按缺失处理，触发重拉）: %s: %s", f.name, exc)
        return None, None
    except OSError as exc:
        logger.warning("榜单瘦身缓存不可读（按缺失处理）: %s: %s", f.name, exc)
        return None, None
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("regions"), dict):
        return None, None
    ts = float(payload.get("timestamp") or 0)
    return (data, ts) if ts > 0 else (None, None)


def extract_board_top(raw: Any) -> Optional[Dict[str, Any]]:
    """从赛季原始 JSON 提取玩家榜瘦身结构。

    只保留渲染所需字段（各服 total / last_refresh / top 的 rank/id/name/score），
    丢弃 Potentials/Notes/队伍明细等大体积字段与 Usage* 预聚合。
    结构不符（缺 region 或全空）返回 None。
    """
    if not isinstance(raw, dict):
        return None
    region = raw.get("region")
    if not isinstance(region, dict):
        return None

    slim_regions: Dict[str, Dict[str, Any]] = {}
    for rk, rd in region.items():
        if not isinstance(rd, dict):
            continue
        top = []
        for entry in rd.get("Rank") or []:
            if not isinstance(entry, dict):
                continue
            top.append(
                {
                    "rank": entry.get("Rank"),
                    "id": str(entry.get("Id") or ""),
                    "name": str(entry.get("NickName") or "").strip(),
                    "score": entry.get("Score") or 0,
                }
            )
        slim_regions[str(rk)] = {
            "total": rd.get("Total") or 0,
            "last_refresh": str(rd.get("LastRefreshTime") or ""),
            "top": top,
        }
    return {"regions": slim_regions} if slim_regions else None


def build_all_region(regions: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """五个单服榜合并为跨服总榜（口径与 stelladb 的 buildAllRegion 一致）。

    上游 {sid}.json 只给单服分区，不再提供 all；这里把所有非 all 分区的
    top 合并后按 score 降序排列。同分并列同一名次，下一名次取排序后的
    序号（1、1、3 口径）；总人数为各区 total 之和，更新时间取各区
    last_refresh 的最大值。没有任何可合并条目时返回 None。
    """
    rows: List[Dict[str, Any]] = []
    total = 0
    last_refresh = 0
    for key, region_data in regions.items():
        if key == "all" or not isinstance(region_data, dict):
            continue
        total += int(region_data.get("total") or 0)
        last_refresh = max(last_refresh, int(region_data.get("last_refresh") or 0))
        for entry in region_data.get("top") or []:
            if not isinstance(entry, dict):
                continue
            rows.append(dict(entry))
    if not rows:
        return None

    rows.sort(key=lambda entry: int(entry.get("score") or 0), reverse=True)
    last_score: Optional[int] = None
    rank = 0
    for index, entry in enumerate(rows):
        score = int(entry.get("score") or 0)
        if index == 0 or score != last_score:
            rank = index + 1
            last_score = score
        entry["rank"] = rank
    return {"total": total, "last_refresh": str(last_refresh), "top": rows}


def fetch_json_from_url(url: str, proxy_url: Optional[str] = None, retries: int = 1) -> Optional[Dict[str, Any]]:
    """抓取 JSON 数据并解析为 dict（带 1 次重试）。

    proxy_url 直接透传给 `build_opener`（唯一解析点）：""=强制直连且不读环境变量，
    非空=用该代理，None=环境变量链。这里**不做预解析**——空串先被 resolve 成 None
    再交给 build_opener 会被解释成"读环境变量"，"留空强制直连"就失效了。
    """
    from net_common import build_opener as _build_opener

    opener = _build_opener(proxy_url)
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with opener.open(req, timeout=30) as response:
                if response.getcode() == 200:
                    text = response.read().decode("utf-8")
                    data = json.loads(text)
                    if isinstance(data, dict):
                        return data
        except Exception:
            if attempt < retries:
                time.sleep(1.5)
    return None


def read_persisted_dataset(file_path: Path, name: str) -> Optional[Dict[str, Any]]:
    """读取 ssleaderboard 离线持久化 JSON 数据集（meta/season），带 mtime 模块级缓存。

    语义同旧 fetcher_stelladb._read_offline_dataset（仅榜单使用；外层包装
    {"url","name","timestamp","data"} 提取 data 字段，容错直接数据集 dict）。
    """
    if not file_path.is_file():
        return None
    try:
        mtime = file_path.stat().st_mtime
    except OSError:
        mtime = -1.0

    cache_key = (file_path.resolve(), name)
    cached = _dataset_cache.get(cache_key)
    if cached is not None:
        cached_mtime, cached_data = cached
        if cached_mtime == mtime:
            return cached_data

    try:
        text = file_path.read_text(encoding="utf-8").strip()
        if not text:
            return None
        payload = json.loads(text)
        if isinstance(payload, dict):
            data = payload.get("data")
            if isinstance(data, dict):
                _dataset_cache[cache_key] = (mtime, data)
                return data
            # 容错：若文件直接为数据集 dict（无外层包装且非包装字段）
            if "data" not in payload and "url" not in payload:
                _dataset_cache[cache_key] = (mtime, payload)
                return payload
        return None
    except Exception:
        return None


# 模块级数据集缓存：(文件绝对路径, 数据集名称) -> (mtime, parsed_dict)
_dataset_cache: Dict[Tuple[Path, str], Tuple[float, Dict[str, Any]]] = {}


def _persist_dataset(file_path: Path, url: str, name: str, data: Dict[str, Any]) -> None:
    """数据集原子落盘（外层包装含 url/name/timestamp），并刷新 mtime 缓存。"""
    payload = {
        "url": url,
        "name": name,
        "timestamp": int(time.time()),
        "data": data,
    }
    try:
        _atomic_write(file_path, json.dumps(payload, ensure_ascii=False, indent=2))
        mtime = file_path.stat().st_mtime
        _dataset_cache[(file_path.resolve(), name)] = (mtime, data)
    except Exception:
        pass


def fetch_leaderboard_meta(
    leaderboard_dir: Path,
    proxy_url: Optional[str] = None,
    force_update: bool = False,
) -> Optional[Dict[str, Any]]:
    """获取 ssleaderboard 元数据，本地优先（语义同旧 fetcher，路径换新目录）。"""
    offline_file = leaderboard_dir / "meta.json"
    if not force_update:
        offline_data = read_persisted_dataset(offline_file, "leaderboard")
        if offline_data is not None:
            return offline_data

    url = f"{_SS_LB_BASE}/meta.json"
    res = fetch_json_from_url(url, proxy_url=proxy_url)
    if res is not None:
        _persist_dataset(offline_file, url, "leaderboard", res)
        return res

    return read_persisted_dataset(offline_file, "leaderboard")


def fetch_leaderboard_season(
    leaderboard_dir: Path,
    proxy_url: Optional[str] = None,
    force_update: bool = False,
) -> Optional[Dict[str, Any]]:
    """获取 ssleaderboard 赛季数据，本地优先（语义同旧 fetcher，路径换新目录）。"""
    offline_file = leaderboard_dir / "season.json"
    if not force_update:
        offline_data = read_persisted_dataset(offline_file, "season")
        if offline_data is not None:
            return offline_data

    url = f"{_SS_LB_BASE}/season.json"
    res = fetch_json_from_url(url, proxy_url=proxy_url)
    if res is not None:
        _persist_dataset(offline_file, url, "season", res)
        return res

    return read_persisted_dataset(offline_file, "season")


def fetch_leaderboard_board(
    leaderboard_dir: Path,
    season_id: str,
    proxy_url: Optional[str] = None,
    force_update: bool = False,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """获取当期赛季玩家榜瘦身数据，返回 (data, status)。

    上游 {sid}.json 为 20MB 级单体文件（95% 体积是 Potentials/Notes 明细），
    这里下载后仅提取各服玩家榜 Top 列表（extract_board_top），raw 不落盘；
    瘦身结果持久化到 {sid}_top.json 供 TTL 内零网络复用。

    status: "ok"=成功（网络拉取或离线读取）；"not_found"=上游无该赛季文件
    （当期未开榜，如 fe 赛季初）；"error"=网络/解析失败。
    """
    sid = str(season_id or "").strip().lower()
    if not sid:
        return None, "error"

    offline_file = leaderboard_dir / f"{sid}_top.json"
    if not force_update:
        offline_data = read_persisted_dataset(offline_file, f"board_{sid}")
        if offline_data is not None:
            return offline_data, "ok"

    url = f"{_SS_LB_BASE}/{sid}.json"
    try:
        from net_common import build_opener as _build_opener

        opener = _build_opener(proxy_url)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with opener.open(req, timeout=60) as response:
            if response.getcode() != 200:
                logger.warning("赛季榜单拉取失败: %s HTTP %s", sid, response.getcode())
                return None, "error"
            raw = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            logger.info("赛季榜单文件不存在（当期可能未开榜）: %s", sid)
            return None, "not_found"
        logger.warning("赛季榜单拉取失败: %s HTTP %s", sid, exc.code)
        return None, "error"
    except Exception:
        logger.warning("赛季榜单拉取异常: %s", sid, exc_info=True)
        return None, "error"

    slim = extract_board_top(raw)
    if slim is None:
        logger.warning("赛季榜单解析失败（结构不符）: %s", sid)
        return None, "error"

    payload = {
        "url": url,
        "name": f"board_{sid}",
        "timestamp": int(time.time()),
        "data": slim,
    }
    try:
        _atomic_write(offline_file, json.dumps(payload, ensure_ascii=False, indent=2))
        _dataset_cache[(offline_file.resolve(), f"board_{sid}")] = (
            offline_file.stat().st_mtime,
            slim,
        )
    except Exception:
        pass
    return slim, "ok"


# ===== 渲染层（1.4.x 文本节点；步骤 5 切换图片渲染后本段被 leaderboard_render 取代）=====


def resolve_current_board(
    mode: str,
    leaderboard_dir: Path | None = None,
    proxy_url: Optional[str] = None,
) -> Tuple[str, str]:
    """定位当期赛季 sid（/st_bb・/st_fe 数据源指针逻辑，语义同旧 query_lb_board）。

    返回 (prefix, sid)。bb 指针缺失时按 meta 键表取最大 bbNN 降级；fe 严格
    跟随指针、缺失即空（"不猜、不兜底"）。mode 非法抛 ValueError。
    """
    prefix = str(mode or "").strip().lower()
    if prefix not in LB_MODE_CN:
        raise ValueError(f"未知排行榜类型: {mode}")
    if leaderboard_dir is None:
        from net_common import host_data_dir

        leaderboard_dir = host_data_dir() / "leaderboard"

    season = fetch_leaderboard_season(leaderboard_dir, proxy_url=proxy_url, force_update=True)
    if prefix == "bb":
        sid = str((season or {}).get("BB_SEASON") or "")
        if not sid:
            meta = fetch_leaderboard_meta(leaderboard_dir, proxy_url=proxy_url)
            candidates = sorted(
                (k for k in (meta or {}) if re.match(r"^bb\d+$", k)),
                key=lambda k: int(k[2:]),
                reverse=True,
            )
            sid = candidates[0] if candidates else ""
    else:
        sid = str((season or {}).get("FE_SEASON") or "")
    return prefix, sid


def _fetch_board_snapshot(
    leaderboard_dir: Path,
    sid: str,
    ttl_minutes: int,
    proxy_url: Optional[str],
    header: str,
) -> Dict[str, Any]:
    """取一次榜单快照，返回可 memo 的结果字典（终态也 memo，避免同请求重复请求上游）。

    返回两种形态：
    - {"error": 用户可见文案}：指针缺失以外的一切终态失败，调用方直接抛出；
    - {"data", "fetched_at", "stale"}：数据 + **绝对抓取时刻** + 本次是否降级。
    fetched_at 是绝对时间而非 age：同一份快照被多个区服消费时，各服渲染出的
    "更新于"必须指向同一个时刻，用 age 会在跨分钟时各自漂移。
    磁盘路径的 fetched_at 直接用落盘时间戳（不再减时钟）：陈旧降级时既不能把
    刷新失败的等待算进抓取时刻，也不能因读盘与比较相隔而偏几秒。
    """
    ttl_seconds = max(0, int(ttl_minutes)) * 60
    data, stamp = load_top(leaderboard_dir, sid)
    # 新鲜度判定只读一次时钟：两次取时钟会让"刚好过期/刚好新鲜"的边界漂移
    now = time.time()
    if data is not None and stamp is not None and now - stamp <= ttl_seconds:
        return {"data": data, "fetched_at": stamp, "stale": False}
    slim, status = fetch_leaderboard_board(
        leaderboard_dir, sid, proxy_url=proxy_url, force_update=True
    )
    if status == "ok" and slim is not None:
        return {"data": slim, "fetched_at": time.time(), "stale": False}
    if status == "not_found":
        return {"error": f"{header} 当期未开榜（上游尚未发布榜单数据）。"}
    if data is None or stamp is None:
        return {"error": f"{header} 榜单拉取失败，请稍后再试。"}
    # 拉取失败但有历史缓存：这份缓存可能本就缺某个分区，
    # 此时不能断言"上游未提供"，只能报本次拉取失败。
    # 抓取时刻仍是落盘时的那个，刷新失败花掉的等待时间不得算进去。
    return {"data": data, "fetched_at": stamp, "stale": True}


def load_board_for_render(
    prefix: str,
    sid: str,
    ttl_minutes: int = 10,
    leaderboard_dir: Path | None = None,
    proxy_url: Optional[str] = None,
    *,
    region: str = DEFAULT_REGION,
    cache: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], str, float]:
    """取当期指定服务器榜单瘦身数据，返回 (region_data, header, fetched_at)。

    notice 语义收敛为异常抛出（BoardUnavailable），正常路径恒返回数据：
    - 指针缺失 / 未开榜 / 拉取失败且无缓存 / 该服无数据 → 抛 BoardUnavailable
      （notice 文案作为异常消息，调用方走短文本）；
    - 拉取失败但有历史缓存 → 降级返回陈旧数据（"更新于"自明）。
    region_data 为 regions[region] dict（total/top），ttl 内直读本地瘦身缓存零网络：
    五单服同存一份 {sid}_top.json，all 由五服汇总；选哪个服只影响取值，不产生额外网络请求。
    header 只含模式与赛季，服务器标识由排版层按 region 决定（国服保持原样）。

    第三项返回的是 **绝对抓取时刻**（`time.time()` 量纲）而不是"距今秒数"：
    调用方要把它带过 `await to_thread` 与渲染，用 age 反推会在交接/渲染期间
    漂移，同一份共享快照会被多个区服显示成不同的"更新于"。

    `cache` 由调用方在一次请求内跨区服复用：命中时直接用其中的快照，
    不再读盘/联网（同一请求里问五服与 all 不该重下五次 20MB）。该 cache 不跨请求。
    """
    mode_cn = LB_MODE_CN.get(prefix, prefix.upper())
    if not sid:
        raise BoardUnavailable(f"【{mode_cn}】当期赛季指针缺失。")
    if region not in LB_REGION_CN:
        raise BoardUnavailable(f"【{mode_cn}】未知服务器：{region}。{region_hint()}")
    if leaderboard_dir is None:
        from net_common import host_data_dir

        leaderboard_dir = host_data_dir() / "leaderboard"

    match = re.fullmatch(r"[a-z]+(\d+)", sid)
    season_num = match.group(1) if match else "?"
    header = f"【{mode_cn} S{season_num}】"

    if cache is not None and cache.get("sid") == sid and "outcome" in cache:
        # 同一请求内复用首次观测结果（含 404/拉取失败的终态），不再重复请求上游：
        # 首服 404 后次服若重试，可能拿到"同一个 SID 突然有数据"的矛盾结果。
        outcome = cache["outcome"]
    else:
        outcome = _fetch_board_snapshot(leaderboard_dir, sid, ttl_minutes, proxy_url, header)
        if cache is not None:
            cache["sid"] = sid
            cache["outcome"] = outcome

    if "error" in outcome:
        raise BoardUnavailable(outcome["error"])
    data, fetched_at, stale_fetch_failed = outcome["data"], outcome["fetched_at"], outcome["stale"]

    regions = (data or {}).get("regions")
    if not isinstance(regions, dict):
        raise BoardUnavailable(f"{header} 榜单数据结构异常，请稍后再试。")
    if region == "all" and "all" not in regions:
        # 上游只给五个单服分区：跨服总榜按单服 Top100 现场合并（不写回缓存）。
        aggregated = build_all_region(regions)
        if aggregated is not None:
            return aggregated, header, fetched_at
    if region not in regions:
        if stale_fetch_failed:
            raise BoardUnavailable(f"{header} 榜单拉取失败，请稍后再试。")
        # 键缺失与"键在但没条目"分开报：前者是上游没给这个分区，后者是分区已空
        raise BoardUnavailable(f"{header} 上游未提供{region_label(region)}数据。")
    selected = regions[region]
    if not isinstance(selected, dict) or not selected.get("top"):
        if stale_fetch_failed:
            raise BoardUnavailable(f"{header} 榜单拉取失败，请稍后再试。")
        raise BoardUnavailable(f"{header} {region_label(region)}暂无榜单数据。")
    return selected, header, fetched_at


class BoardUnavailable(RuntimeError):
    """榜单当期不可用（指针缺失/未开榜/该区服无数据/拉取失败），消息即用户可见文案。"""



# 每个文字转发节点承载的排名条数（1.4.x 文字榜口径原样保留）
_LB_TEXT_CHUNK = 25

_LB_TEXT_NICKNAME = "星塔旅人"


def _lb_text_node(text: str) -> Dict[str, Any]:
    return {"nickname": _LB_TEXT_NICKNAME, "segments": [{"type": "text", "content": text}]}


def render_text_board_nodes(
    region_data: Dict[str, Any],
    header: str,
    fetched_at: float,
    *,
    region: str = DEFAULT_REGION,
) -> List[Dict[str, Any]]:
    """指定区服榜单 → 文字合并转发节点（1.4.x 旧格式原样复刻，供 render_images=false）。

    表头节点 1 条写实际条数（赛季初上游 top 可能不足 100，写死 Top100 会失真）；
    其后每 25 名一节点，首行"第 X–Y 名"，每行 `{score:,} ｜ #{rank} {name}`。
    排名不补零、分数完整千分位（用户红线：禁"万"缩写）。
    数据行"分数先行"：QQ 纯文本非等宽字体下三列无法对齐，分数固定行首让
    长短昵称不影响分数位置，扫读以分数锚点。
    表头"更新于"与图片版同口径（精确到分，format_fetch_time）——相对时间
    会让同一份缓存在不同时刻渲染出不同标题，两版口径统一后互相比对一致。
    fetched_at 是**绝对抓取时刻**（不是距今秒数）：多服共用同一快照时各服表头
    必须指向同一时刻，用 age 会在渲染跨分钟时漂移。
    国服表头保持 1.4.x 原样（既有截图与断言不变），其它区服把"国服"换成区服名。
    """
    top = region_data.get("top") or []
    total = int(region_data.get("total") or 0)
    nodes = [
        _lb_text_node(
            f"{header} {region_label(region)} Top{len(top)} · 共 {total:,} 人 · "
            f"更新于 {format_fetch_time(fetched_at)}"
        )
    ]
    for start in range(0, len(top), _LB_TEXT_CHUNK):
        chunk = top[start:start + _LB_TEXT_CHUNK]
        lines = [f"第 {chunk[0].get('rank')}–{chunk[-1].get('rank')} 名"]
        for entry in chunk:
            rank = entry.get("rank")
            # 昵称里的换行/制表符折成行内空格：一行一人，防止拆成多行破坏"第 X–Y 名"块结构
            name = re.sub(r"[\r\n\t]+", " ", str(entry.get("name") or "?")).strip() or "?"
            score = int(entry.get("score") or 0)
            lines.append(f"{score:,} ｜ #{rank} {name}")
        nodes.append(_lb_text_node("\n".join(lines)))
    return nodes




def refresh_board_for_update(
    leaderboard_dir: Path,
    proxy_url: Optional[str] = None,
) -> Dict[str, Dict[str, str]]:
    """/st_update 强刷两榜（P1 强刷语义：绕过榜单内容 TTL，保留指针语义）。

    用同一份新指针分别处理两榜；各自独立返回状态
    {"bb": {"status": "ok|not_found|error|no_pointer", "detail": ...}, "fe": {...}}。
    一榜失败不吞掉另一榜（K 节断言：三者独立——两榜 + GameKee 探查互不影响）。
    强刷 = 对当期 sid 强制 fetch_leaderboard_board(force_update=True) 重建瘦身缓存。
    """
    results: Dict[str, Dict[str, str]] = {}
    try:
        season = fetch_leaderboard_season(leaderboard_dir, proxy_url=proxy_url, force_update=True)
    except Exception as exc:
        return {
            "bb": {"status": "error", "detail": str(exc)[:120]},
            "fe": {"status": "error", "detail": str(exc)[:120]},
        }

    for prefix in ("bb", "fe"):
        try:
            if prefix == "bb":
                sid = str((season or {}).get("BB_SEASON") or "")
                if not sid:
                    meta = fetch_leaderboard_meta(leaderboard_dir, proxy_url=proxy_url)
                    candidates = sorted(
                        (k for k in (meta or {}) if re.match(r"^bb\d+$", k)),
                        key=lambda k: int(k[2:]),
                        reverse=True,
                    )
                    sid = candidates[0] if candidates else ""
            else:
                sid = str((season or {}).get("FE_SEASON") or "")
            if not sid:
                results[prefix] = {"status": "no_pointer", "detail": "赛季指针缺失"}
                continue
            slim, status = fetch_leaderboard_board(
                leaderboard_dir, sid, proxy_url=proxy_url, force_update=True
            )
            if status == "ok" and slim is not None:
                cn = slim.get("regions", {}).get("cn", {})
                results[prefix] = {
                    "status": "ok",
                    "detail": f"{sid} Top{len(cn.get('top') or [])}",
                }
            elif status == "not_found":
                results[prefix] = {"status": "not_found", "detail": f"{sid} 当期未开榜"}
            else:
                results[prefix] = {"status": "error", "detail": f"{sid} 拉取失败"}
        except Exception as exc:
            results[prefix] = {"status": "error", "detail": str(exc)[:120]}
    return results
