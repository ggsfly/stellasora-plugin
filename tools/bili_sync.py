"""猫猫球增量收录：作者动态 + 旅人图鉴 → 持久清单，不下载图片。

标题中的旅人叫法按插件配置 [overrides.aliases] 归一后再用图鉴确认。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, Optional, Set, Tuple
import json
import re

from bili_guides import (
    BiliGuideError,
    BiliNoImages,
    _normalize_role,
    fetch_opus_detail,
    load_manifest,
    normalize_role_aliases,
)
from bili_update import AUTHOR_UID, scan_new_ids
from gamekee import ELEMENT_CN, GameKeeError, fetch_traveler_names
from net_common import atomic_write
from what_wiki_collect import WikiClient, WikiError, list_namespace_titles, read_namespace_json

_STATE_FILE = "discovery.json"
_MAX_FEED_PAGES = 5
_TRAVELER_NS = 3000
_TRAVELER_PREFIX = "旅人详情:"
_ELEMENT_KEY = {label: key for key, label in ELEMENT_CN.items()}
# 只认「完整名 + 一图流」。不从混合标题中猜角色，尤其不能用单字做子串匹配。
_GUIDE_TITLE = re.compile(
    r"([\w·]{1,24}?(?:\([\w·]{1,12}\))?)\s*一图流"
    r"(?:\s*(?:双版本|\((?:仅流派[0-9]+|小作文版\+省流版)\)))?"
)
_OPUS_ID = re.compile(r"[0-9]{1,20}")


def _role_from_title(title: str) -> str:
    match = _GUIDE_TITLE.fullmatch(_normalize_role(title))
    return match[1] if match else ""


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) and _OPUS_ID.fullmatch(value) is not None


def _read_state(data_dir: Path) -> Dict[str, Any]:
    path = data_dir / _STATE_FILE
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"schema": 1, "uid": AUTHOR_UID, "anchor": "", "guides": {}, "pending": {}}
    except (OSError, UnicodeError) as exc:
        raise BiliGuideError(f"猫猫球增量清单读取失败: {exc}") from exc
    try:
        state = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise BiliGuideError(f"猫猫球增量清单不是有效 JSON: {exc}") from exc
    if not isinstance(state, dict) or state.get("schema") != 1 or state.get("uid") != AUTHOR_UID:
        raise BiliGuideError("猫猫球增量清单版本或作者不符")
    guides, pending = state.get("guides"), state.get("pending")
    if not _valid_id(state.get("anchor")) or not isinstance(guides, dict) or not isinstance(pending, dict):
        raise BiliGuideError("猫猫球增量清单结构不符")
    for opus_id, guide in guides.items():
        if (not _valid_id(opus_id) or not isinstance(guide, dict) or guide.get("opus_id") != opus_id
            or not isinstance(guide.get("title"), str) or not _role_from_title(guide["title"])
            or not isinstance(guide.get("role"), str) or not guide["role"]
            or guide.get("element") not in (*ELEMENT_CN, None)):
            raise BiliGuideError(f"猫猫球增量攻略条目损坏: {opus_id}")
    if guides.keys() & pending.keys() or any(
        not _valid_id(opus_id) or not isinstance(title, str) or not _role_from_title(title)
        for opus_id, title in pending.items()
    ):
        raise BiliGuideError("猫猫球待确认条目损坏")
    return state


def load_discovered_manifest(plugin_dir: Path, data_dir: Path) -> Dict[str, Any]:
    manifest = load_manifest(plugin_dir)
    known = {row["opus_id"] for row in manifest["guides"]}
    added = [row for key, row in _read_state(data_dir)["guides"].items() if key not in known]
    manifest["guides"].extend(added)
    return manifest


def _traveler_catalog(check_active: Callable[[], None]) -> Tuple[Set[str], WikiClient, Dict[str, Tuple[int, str]]]:
    gamekee = {_normalize_role(name) for name in fetch_traveler_names()}
    check_active()
    wiki = WikiClient(max_retries=0, timeout=20)
    index: Dict[str, Tuple[int, str]] = {}
    for pageid, title in list_namespace_titles(wiki, _TRAVELER_NS, check_active=check_active).items():
        name = _normalize_role(title.removeprefix(_TRAVELER_PREFIX))
        if not title.startswith(_TRAVELER_PREFIX) or not name or name in index:
            raise BiliGuideError(f"xtlrwiki 旅人目录名称缺失或有歧义: {title!r}")
        index[name] = (pageid, title)
    if not index:
        raise BiliGuideError("xtlrwiki 旅人目录为空")
    return gamekee, wiki, index


def _confirm_traveler(
    name: str, aliases: Dict[str, str], gamekee: Set[str], wiki: WikiClient,
    wiki_index: Dict[str, Tuple[int, str]],
) -> Optional[Tuple[str, Optional[str]]]:
    canonical = aliases.get(name, name)
    wiki_matches = [entry for label, entry in wiki_index.items() if aliases.get(label, label) == canonical]
    if len(wiki_matches) > 1:
        return None
    if wiki_matches:
        pageid, title = wiki_matches[0]
        doc = read_namespace_json(wiki, _TRAVELER_NS, pageid, title)
        official = doc.get("name")
        if not isinstance(official, str) or aliases.get(_normalize_role(official), _normalize_role(official)) != canonical:
            return None
        element = doc.get("element")
        if not isinstance(element, str) or element not in _ELEMENT_KEY:
            return None
        return canonical, _ELEMENT_KEY[element]
    if any(aliases.get(label, label) == canonical for label in gamekee):
        # GameKee 目录可确认旅人身份，但没有结构化属性；未知不参与属性队查询。
        return canonical, None
    return None


def _fetch_guide_title(opus_id: str) -> str:
    try:
        detail = fetch_opus_detail(opus_id, expected_author_uid=AUTHOR_UID)
    except BiliNoImages:
        return ""
    title = detail["title"]
    return title if _role_from_title(title) else ""


def sync_discoveries(
    plugin_dir: Path, data_dir: Path, should_stop: Optional[Callable[[], bool]] = None,
    aliases: Optional[Dict[str, str]] = None, *, max_pages: int = _MAX_FEED_PAGES,
) -> int:
    """一次同步：锚点、待确认项与已收录项在同一个原子提交内推进。

    ``aliases`` 来自插件配置 [overrides.aliases]，用于确认标题中的 B 站叫法。
    """
    def check_active() -> None:
        if should_stop is not None and should_stop():
            raise BiliGuideError("猫猫球扫描已停止，未提交清单")

    check_active()
    manifest = load_manifest(plugin_dir)
    state = _read_state(data_dir)
    guides, pending = state["guides"], state["pending"]
    bundled = {row["opus_id"] for row in manifest["guides"]}
    # 首次以已收录的最新动态为分界，不回扫作者的全量历史。
    anchor = state["anchor"] or max(bundled, key=int, default="")
    old_ids = bundled | guides.keys()
    previous_pending = pending.copy()
    candidates, latest = scan_new_ids(old_ids, anchor, max_pages, check_active)
    checked_titles: Dict[str, str] = {}
    for opus_id in candidates:
        check_active()
        # feed.content 是正文摘要，哪怕为空也不能据此否定攻略；标题只能从详情读。
        title = _fetch_guide_title(opus_id)
        if title:
            checked_titles[opus_id] = pending[opus_id] = title
    for opus_id in old_ids & pending.keys():
        del pending[opus_id]

    added = 0
    if pending:
        role_aliases = normalize_role_aliases(aliases)
        try:
            check_active()
            gamekee, wiki, wiki_index = _traveler_catalog(check_active)
            for opus_id, previous_title in list(pending.items()):
                check_active()
                if opus_id in checked_titles:
                    title = checked_titles[opus_id]
                else:
                    name = _role_from_title(previous_title)
                    canonical = role_aliases.get(name, name)
                    if not any(role_aliases.get(label, label) == canonical for label in gamekee | wiki_index.keys()):
                        continue
                    title = _fetch_guide_title(opus_id)
                    if not title:
                        del pending[opus_id]
                        continue
                    pending[opus_id] = title
                name = _role_from_title(title)
                identity = _confirm_traveler(name, role_aliases, gamekee, wiki, wiki_index)
                if identity is None:
                    continue
                del pending[opus_id]
                guides[opus_id] = {"opus_id": opus_id, "title": title, "role": identity[0], "element": identity[1]}
                added += 1
        except (GameKeeError, WikiError) as exc:
            raise BiliGuideError(f"猫猫球旅人名录读取失败: {exc}") from exc

    check_active()
    if latest and (latest != state["anchor"] or pending != previous_pending or added):
        state["anchor"] = latest
        try:
            atomic_write(data_dir / _STATE_FILE, json.dumps(state, ensure_ascii=False, indent=2))
        except OSError as exc:
            raise BiliGuideError(f"猫猫球增量清单写入失败: {exc}") from exc
    return added
