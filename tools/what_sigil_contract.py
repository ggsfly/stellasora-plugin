# -*- coding: utf-8 -*-
"""1.6.1 C1 秘纹事实契约：共享轴常量、qualifier 编解码与解析异常。"""

from __future__ import annotations

from typing import Any, Dict, FrozenSet, Optional, Tuple
from urllib.parse import quote, unquote

# ---------------------------------------------------------------- 轴与字段常量

AXIS_MAIN_EFFECT = "main_effect"
AXIS_SECONDARY_EFFECT = "secondary_effect"
AXIS_SUB_EFFECT = "sub_effect"

SIGIL_AXES: Tuple[str, ...] = (
    AXIS_MAIN_EFFECT,
    AXIS_SECONDARY_EFFECT,
    AXIS_SUB_EFFECT,
)

FIELD_MAIN_EFFECT = "sigil.main_effect"
FIELD_SECONDARY_EFFECT = "sigil.secondary_effect"
FIELD_SUB_EFFECT = "sigil.sub_effect"

AXIS_TO_FIELD_KEY: Dict[str, str] = {
    AXIS_MAIN_EFFECT: FIELD_MAIN_EFFECT,
    AXIS_SECONDARY_EFFECT: FIELD_SECONDARY_EFFECT,
    AXIS_SUB_EFFECT: FIELD_SUB_EFFECT,
}

FIELD_KEY_TO_AXIS: Dict[str, str] = {
    FIELD_MAIN_EFFECT: AXIS_MAIN_EFFECT,
    FIELD_SECONDARY_EFFECT: AXIS_SECONDARY_EFFECT,
    FIELD_SUB_EFFECT: AXIS_SUB_EFFECT,
}

EXPECTED_LEVELS_BY_AXIS: Dict[str, Tuple[int, ...]] = {
    AXIS_MAIN_EFFECT: (1, 2, 3, 4, 5, 6),
    AXIS_SECONDARY_EFFECT: (1, 2, 3, 4, 5),
    AXIS_SUB_EFFECT: (0, 1, 2, 3, 4, 5, 6, 7, 8),
}

# 实见 13 种规范音符名（同时作规范 ID）
CANONICAL_NOTES: Tuple[str, ...] = (
    "专注之音",
    "体力之音",
    "光之音",
    "地之音",
    "幸运之音",
    "强攻之音",
    "技巧之音",
    "暗之音",
    "暴发之音",
    "水之音",
    "火之音",
    "绝招之音",
    "风之音",
)
CANONICAL_NOTE_SET: FrozenSet[str] = frozenset(CANONICAL_NOTES)

CONDITION_OPS: FrozenSet[str] = frozenset({">=", ">"})

# ---------------------------------------------------------------- 稳定错误码与异常

SIGIL_ERR_SHAPE_INVALID = "sigil_shape_invalid"
SIGIL_ERR_DUPLICATE_KEY = "sigil_duplicate_key"
SIGIL_ERR_MISSING_LEVEL = "sigil_missing_level"
SIGIL_ERR_CONDITION_INVALID = "sigil_condition_invalid"

SIGIL_ERROR_CODES: FrozenSet[str] = frozenset({
    SIGIL_ERR_SHAPE_INVALID,
    SIGIL_ERR_DUPLICATE_KEY,
    SIGIL_ERR_MISSING_LEVEL,
    SIGIL_ERR_CONDITION_INVALID,
})


class SigilParseError(Exception):
    """GameKee 秘纹效果块结构解析异常（C1 契约）。"""

    def __init__(
        self,
        code: str,
        cid: int,
        axis: Optional[str],
        effect_key: Optional[str],
        level: Optional[int],
        path: str,
        detail: str,
    ) -> None:
        if code not in SIGIL_ERROR_CODES:
            raise ValueError(f"未知秘纹解析错误码: {code!r}")
        self.code = code
        self.cid = cid
        self.axis = axis
        self.effect_key = effect_key
        self.level = level
        self.path = path
        self.detail = detail
        super().__init__(
            f"[{code}] cid={cid} axis={axis or '-'} effect_key={effect_key or '-'} "
            f"level={level if level is not None else '-'} path={path or '/'}: {detail}"
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "cid": self.cid,
            "axis": self.axis,
            "effect_key": self.effect_key,
            "level": self.level,
            "path": self.path,
            "detail": self.detail,
        }


# ---------------------------------------------------------------- qualifier 辅助函数

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def escape_effect_key(effect_key: str) -> str:
    """将 effect_key 按 UTF-8 百分号编码转义，保证不含 `;` 与 `:`。"""
    if not isinstance(effect_key, str) or not effect_key:
        raise ValueError("effect_key 必须为非空字符串")
    return quote(effect_key, safe="", encoding="utf-8")


def unescape_effect_key(escaped: str) -> str:
    """还原 UTF-8 百分号编码的 effect_key；拒绝未转义的 `;` 与 `:` 或非法百分号序列。"""
    if not isinstance(escaped, str) or not escaped:
        raise ValueError("转义后的 effect_key 必须为非空字符串")
    if ";" in escaped or ":" in escaped:
        raise ValueError(f"转义后的 effect_key 不允许包含 ';' 或 ':': {escaped!r}")
    idx = 0
    length = len(escaped)
    while idx < length:
        if escaped[idx] == "%":
            if idx + 2 >= length:
                raise ValueError(f"非法百分号编码: {escaped!r}")
            if escaped[idx + 1] not in _HEX_DIGITS or escaped[idx + 2] not in _HEX_DIGITS:
                raise ValueError(f"非法百分号编码: {escaped!r}")
            idx += 3
        else:
            idx += 1
    return unquote(escaped, encoding="utf-8", errors="strict")


def make_sigil_qualifier(effect_key: str, level: int) -> str:
    """构造 C1 规范 qualifier：`effect:<转义键>;level:<十进制整数>`。"""
    if isinstance(level, bool) or not isinstance(level, int) or level < 0:
        raise ValueError(f"level 必须为非负整数: {level!r}")
    return f"effect:{escape_effect_key(effect_key)};level:{level}"


def parse_sigil_qualifier(qualifier: str) -> Tuple[str, int]:
    """解析 C1 规范 qualifier，返回 `(effect_key, level)`。"""
    if not isinstance(qualifier, str) or not qualifier:
        raise ValueError(f"qualifier 必须为非空字符串: {qualifier!r}")
    parts = qualifier.split(";")
    if len(parts) != 2:
        raise ValueError(f"qualifier 格式非法（须恰好两段）: {qualifier!r}")
    eff_part, lvl_part = parts
    if not eff_part.startswith("effect:") or not lvl_part.startswith("level:"):
        raise ValueError(f"qualifier 格式非法: {qualifier!r}")
    escaped_key = eff_part[len("effect:") :]
    raw_level = lvl_part[len("level:") :]
    if not raw_level or not raw_level.isascii() or not raw_level.isdigit():
        raise ValueError(f"qualifier 等级必须为十进制非负整数: {qualifier!r}")
    effect_key = unescape_effect_key(escaped_key)
    return effect_key, int(raw_level)
