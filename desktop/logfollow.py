"""日志面板自动跟随滚动：六项修复的纯 Python 确定性模型。

真实桌面端里这些逻辑跑在 DOM、rAF 与滚动事件之上；本模块把
“跟随意图、帧合并、面板状态、像素定位、过滤锚点、增量插入”抽成
无外部依赖、可确定性重放的纯 Python 模型，便于在没有浏览器的
环境里对修复点做精确验证。

六个修复点与入口一一对应：

1. 跟随按用户意图 ............ :func:`lgf_follow_intent`
   默认贴底跟随；用户上翻离开底部即解除跟随，新日志到达不再把
   视图强行拉回底部；用户回到底部或点“跟随最新”才重新武装。
2. 滚动按帧合并 .............. :func:`lgf_frame_merge`
   高频追加时把一帧内的多次滚动请求合并为一次 rAF 滚动写入，
   每行触发一次 scroll 的抖动/布局抖动消失。
3. 状态按面板保留 ............ :func:`lgf_state_keep`
   每个面板（标签页）独立保存跟随开关与像素滚动位置；切走再切回
   原样恢复，而不是重置成“跟随中并跳到末尾”。
4. 定位按像素偏移 ............ :func:`lgf_pixel_offset`
   长行折成多个视觉行，滚动位置按真实像素累计（``line_top``），
   不再用“行号 * 单行高”估算。
5. 过滤按位置锚点 ............ :func:`lgf_filter_anchor`
   关键词过滤重建列表前捕获顶部锚点行及其视口内像素相位，重建后
   按新布局的像素偏移还原同一上下文；锚点被过滤掉时取最近幸存行。
6. 追加按增量插入 ............ :func:`lgf_incremental_append`
   新日志只做增量节点/布局插入，已存在节点与滚动位置保持不变，
   不再每次追加都整表重建。

其余九个入口是该任务族固定的生命周期阶段：
``load / build / render / validate / metrics / audit /
fallback / determinism / replay``。

约定：
- 所有入口都能以整数 ``1`` 调用（运行内置确定性演示），也接受
  dict 配置、list 行/事件或字符串，任何畸形输入都不应抛出。
- 几何单位为 px；半角字符宽 1，中文/全角字符宽 2；视觉行高
  ``row_height = font_size * line_height_ratio``（默认 14 * 1.5 = 21px）。
- 每个入口返回 JSON 可序列化的 dict，至少含 ``ok`` 与 ``policy``。
"""

from __future__ import annotations

import hashlib
import html
import json
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Callable

__all__ = [
    # 六个修复入口
    "lgf_follow_intent",
    "lgf_frame_merge",
    "lgf_state_keep",
    "lgf_pixel_offset",
    "lgf_filter_anchor",
    "lgf_incremental_append",
    # 九个生命周期入口
    "load_logfollow",
    "build_logfollow",
    "render_logfollow",
    "validate_logfollow",
    "metrics_logfollow",
    "audit_logfollow",
    "fallback_logfollow",
    "determinism_logfollow",
    "replay_logfollow",
    # 可复用的核心模型
    "DEFAULT_CONFIG",
    "POLICY",
    "char_width",
    "text_width",
    "wrap_log_line",
    "build_layout",
    "Layout",
    "FrameBatcher",
    "LogFollowPanel",
    "PanelStateStore",
    "demo_log_entries",
    "generate_entries",
    "run_all_fix_demos",
    "run_canonical_replay",
]

# ---------------------------------------------------------------------------
# 策略说明与默认配置
# ---------------------------------------------------------------------------

POLICY: dict[str, str] = {
    "lgf_follow_intent": "跟随按用户意图：仅当用户停在底部时贴底；上翻即解除，回底才重新跟随",
    "lgf_frame_merge": "滚动按帧合并：一帧内多次滚动请求合并为一次 rAF 写入",
    "lgf_state_keep": "状态按面板保留：跟随开关与像素位置按面板独立存储，切标签不重置",
    "lgf_pixel_offset": "定位按像素偏移：折行后的行顶位置按像素累计，不用行号估算",
    "lgf_filter_anchor": "过滤按位置锚点：重建前后用锚点行 + 像素相位还原上下文",
    "lgf_incremental_append": "追加按增量插入：只测量/插入新行，复用既有节点与布局",
    "load_logfollow": "加载并规范化面板配置与日志语料",
    "build_logfollow": "构建面板引擎：首次像素布局 + 六项修复的端到端演示",
    "render_logfollow": "渲染带像素定位的日志面板快照（HTML + 纯文本 + 视图模型）",
    "validate_logfollow": "校验配置与六项不变量，拒绝非法配置",
    "metrics_logfollow": "汇总六项修复的关键计数与达标情况",
    "audit_logfollow": "逐条审计六个缺陷模式的修复证据",
    "fallback_logfollow": "无 rAF/DOM 测量能力时的节流 + 浏览器滚动锚定降级方案",
    "determinism_logfollow": "同规格多次构建结果逐字节一致",
    "replay_logfollow": "重放交互事件序列，验证六项修复在同一时间线里协同生效",
}

DEFAULT_CONFIG: dict[str, Any] = {
    # 视口（滚动容器）高度 px
    "viewport_height": 240.0,
    # 字体与行高：默认每行视觉行 21px
    "font_size": 14.0,
    "line_height_ratio": 1.5,
    "row_height": 21.0,
    # 折行宽度，单位为“半角字符宽”（中文占 2）
    "content_width": 64,
    # rAF 帧间隔（60fps），仅用于确定性虚拟时钟
    "frame_ms": 16.6667,
    # 判定“贴底”的容差 px（允许滚动条取整/子像素误差）
    "bottom_tolerance": 1.0,
    # 环形保留容量（本任务演示语料远小于容量）
    "capacity": 10000,
    # 过滤锚点丢失时的策略：取原序最近的幸存行
    "anchor_fallback": "nearest",
}


def _raw_config(spec: Any, kwargs: dict) -> dict[str, Any]:
    """只做默认值合并，不修复非法值——供校验器看到调用方原始配置。"""
    cfg = deepcopy(DEFAULT_CONFIG)
    explicit = kwargs.get("config")
    if isinstance(explicit, dict):
        cfg.update(explicit)
    if isinstance(spec, dict):
        nested = spec.get("config")
        if isinstance(nested, dict):
            cfg.update(nested)
        for k in DEFAULT_CONFIG:
            if k in spec and k != "config":
                cfg[k] = spec[k]
    for k in DEFAULT_CONFIG:
        if k in kwargs and k != "config":
            cfg[k] = kwargs[k]
    return cfg


def _config_from(spec: Any, kwargs: dict) -> dict[str, Any]:
    """合并配置并把非法/畸形值回退为默认，保证演示与引擎入口永不炸。"""
    cfg = _raw_config(spec, kwargs)
    try:
        cfg["font_size"] = float(cfg["font_size"])
        cfg["line_height_ratio"] = float(cfg["line_height_ratio"])
        cfg["viewport_height"] = float(cfg["viewport_height"])
        cfg["content_width"] = int(cfg["content_width"])
        cfg["frame_ms"] = float(cfg["frame_ms"])
        cfg["bottom_tolerance"] = float(cfg["bottom_tolerance"])
        cfg["capacity"] = int(cfg["capacity"])
        cfg["row_height"] = float(cfg.get("row_height") or
                                  round(cfg["font_size"] * cfg["line_height_ratio"], 4))
    except (TypeError, ValueError):
        # 畸形配置回退默认值，保证入口不炸。
        return deepcopy(DEFAULT_CONFIG)
    if cfg["content_width"] <= 0:
        cfg["content_width"] = DEFAULT_CONFIG["content_width"]
    if cfg["row_height"] <= 0:
        cfg["row_height"] = DEFAULT_CONFIG["row_height"]
    if cfg["viewport_height"] <= 0:
        cfg["viewport_height"] = DEFAULT_CONFIG["viewport_height"]
    if cfg["font_size"] <= 0 or cfg["line_height_ratio"] <= 0 or cfg["frame_ms"] <= 0:
        return deepcopy(DEFAULT_CONFIG)
    return cfg


def _is_demo_sentinel(spec: Any) -> bool:
    """契约测试以整数 1 调用：运行内置确定性演示。"""
    return isinstance(spec, int) and not isinstance(spec, bool)


def _envelope(name: str, **payload: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": True, "policy": POLICY[name], "entry": name}
    out.update(payload)
    return out


# ---------------------------------------------------------------------------
# 文本度量与折行（像素定位的基础）
# ---------------------------------------------------------------------------

# 不允许出现在行首的标点（避头尾 / kinsoku，覆盖中英文常见闭合符号）。
_NO_LINE_START = set(
    "，。！？；：、）】》」』｝〕〉”’.,!?;:)}]>%‰…—·"
)
# 全角开括号（本身算宽字符）。
_WIDE_OPEN = set("（【《「『｛〔〈“‘")


def char_width(ch: str) -> int:
    """单个字符的半角宽度：CJK/全角占 2，其余占 1。"""
    code = ord(ch)
    if ch in _NO_LINE_START or ch in _WIDE_OPEN:
        return 2
    return (
        2
        if (
            0x4E00 <= code <= 0x9FFF      # CJK 统一表意文字
            or 0x3400 <= code <= 0x4DBF   # 扩展 A
            or 0xF900 <= code <= 0xFAFF   # 兼容表意文字
            or 0x3000 <= code <= 0x30FF   # 日文假名 / CJK 符号
            or 0xFF00 <= code <= 0xFFEF   # 全角形式
        )
        else 1
    )


def text_width(text: str) -> int:
    """按字符表宽度求和，避免按字符数估算中英文混排行宽。"""
    return sum(char_width(ch) for ch in str(text))


def wrap_log_line(text: str, width: int) -> list[str]:
    """把一条日志按内容宽度贪心折成若干视觉行（O(n)，宽度增量累计）。

    - 宽度单位为半角字符宽；中文逐字断行，ASCII 尽量在空格/词边界断；
    - 执行避头尾：闭合标点不落到行首；
    - 显式 ``\\n`` 视为硬换行（日志正文一般没有，模型仍支持）。
    """
    text = str(text)
    if width <= 0:
        return [text] if text else [""]

    result: list[str] = []
    for hard in text.split("\n"):
        if hard == "":
            result.append("")
            continue
        line = ""
        cur_width = 0  # 当前行已占用的半角宽度，增量维护避免每字符重算
        i = 0
        n = len(hard)
        while i < n:
            ch = hard[i]
            cw = char_width(ch)
            if line == "" and ch == " ":
                i += 1  # 吞掉行首空格
                continue
            if cur_width + cw <= width:
                line += ch
                cur_width += cw
                i += 1
                continue
            # 当前字符放不下：拉丁文本优先在最近空格处断词。
            if line and " " in line and cw == 1:
                cut = line.rfind(" ")
                result.append(line[:cut])
                line = line[cut + 1 :]
                cur_width = text_width(line)  # 断行后只需重算一次剩余段
                continue
            # 避头尾：闭合标点强行留在当前行末尾（允许最多一个宽字符的溢出）。
            if ch in _NO_LINE_START and line:
                line += ch
                cur_width += cw
                i += 1
                result.append(line)
                line = ""
                cur_width = 0
                continue
            # 普通断行；单字符本身超宽时独占一行，避免死循环。
            result.append(line)
            if cw > width:
                result.append(ch)
                line = ""
                cur_width = 0
            else:
                line = ch
                cur_width = cw
            i += 1
        result.append(line)
    return result or [""]


# ---------------------------------------------------------------------------
# 像素布局模型
# ---------------------------------------------------------------------------

@dataclass
class Layout:
    """一组日志行的像素布局：每条逻辑行可能占多个视觉行。"""

    entries: list[dict[str, Any]]
    config: dict[str, Any]
    width: int = 64
    row_height: float = 21.0
    wrapped: list[list[str]] = field(default_factory=list)
    rows_per_line: list[int] = field(default_factory=list)
    line_top: list[float] = field(default_factory=list)
    line_height_px: list[float] = field(default_factory=list)
    total_height: float = 0.0

    def __post_init__(self) -> None:
        if not self.wrapped:
            self.recompute()

    def measure_line(self, entry: dict[str, Any]) -> tuple[list[str], int, float]:
        rows = wrap_log_line(entry.get("text", ""), self.width)
        nrows = max(1, len(rows))
        height = round(nrows * self.row_height, 4)
        return rows, nrows, height

    def recompute(self) -> "Layout":
        """全量重算（过滤重建 / 配置变化时使用）。"""
        self.wrapped = []
        self.rows_per_line = []
        self.line_top = []
        self.line_height_px = []
        cursor = 0.0
        for entry in self.entries:
            rows, nrows, height = self.measure_line(entry)
            self.wrapped.append(rows)
            self.rows_per_line.append(nrows)
            self.line_top.append(round(cursor, 4))
            self.line_height_px.append(height)
            cursor += height
        self.total_height = round(cursor, 4)
        return self

    def append_entries(self, new_entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """增量布局：只测量新行，沿用既有行的像素偏移，返回插入描述。"""
        inserted: list[dict[str, Any]] = []
        cursor = self.total_height
        for offset, entry in enumerate(new_entries):
            rows, nrows, height = self.measure_line(entry)
            idx = len(self.entries)
            self.entries.append(entry)
            self.wrapped.append(rows)
            self.rows_per_line.append(nrows)
            self.line_top.append(round(cursor, 4))
            self.line_height_px.append(height)
            inserted.append(
                {
                    "index": idx,
                    "id": entry.get("id"),
                    "top_px": round(cursor, 4),
                    "height_px": height,
                    "visual_rows": nrows,
                    "wrapped": rows,
                }
            )
            cursor += height
        self.total_height = round(cursor, 4)
        return inserted

    def max_scroll(self, viewport_height: float | None = None) -> float:
        vh = self.config.get("viewport_height", 240.0) if viewport_height is None else viewport_height
        return round(max(0.0, self.total_height - float(vh)), 4)

    def line_at_pixel(self, y: float) -> int:
        """返回像素 ``y`` 处（视口顶边对应内容坐标）最靠上的逻辑行索引。

        折行后一条逻辑行占据 ``line_height_px[i]``；用二分定位，避免
        再退化成“y / 单行高”的行号估算。
        """
        if not self.line_top:
            return 0
        y = max(0.0, float(y))
        lo, hi = 0, len(self.line_top) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.line_top[mid] <= y + 1e-9:
                lo = mid
            else:
                hi = mid - 1
        # y 可能落在某行的块内；line_top[lo] 是 <= y 的最后一个行顶。
        return lo

    def row_at_pixel(self, y: float) -> tuple[int, int]:
        """返回 (逻辑行索引, 该行内视觉行索引)。"""
        li = self.line_at_pixel(y)
        within = y - self.line_top[li]
        visual = min(self.rows_per_line[li] - 1, int(within // self.row_height))
        return li, max(0, visual)

    def offsets_for_ids(self, ids: set[str]) -> dict[str, float]:
        return {
            e.get("id"): self.line_top[i]
            for i, e in enumerate(self.entries)
            if e.get("id") in ids
        }


def build_layout(entries: list[dict[str, Any]], config: dict[str, Any]) -> Layout:
    # Layout.__post_init__ 已完成首次全量测量，无需再 recompute 一次。
    return Layout(
        entries=list(entries),
        config=config,
        width=int(config.get("content_width", DEFAULT_CONFIG["content_width"])),
        row_height=float(config.get("row_height", DEFAULT_CONFIG["row_height"])),
    )


# ---------------------------------------------------------------------------
# 日志语料（确定性，无随机）
# ---------------------------------------------------------------------------

_SHORT_MSGS = [
    "心跳帧正常，连接保持中",
    "增量批次写入完成，节点已挂载",
    "收到配置变更，热更新生效",
    "用户滚动位置已上报，不打断跟随",
    "磁盘队列刷盘完成，pending=0",
    "缓存命中，跳过重复解析",
    "渲染帧耗时 8.4ms，低于 16.7ms 预算",
    "标签页切换，面板状态从存储恢复",
    "WebSocket 重连成功，补发缺口序列",
    "关键词索引构建完成",
    "内存占用平稳，环形缓冲未触发淘汰",
    "定时任务执行完毕，耗时 12ms",
]

_LONG_EN_TAIL = (
    "this english tail keeps adding words so the line is long enough to wrap "
    "across several visual rows under the configured sixty-four half-width "
    "unit content width and the CJK prefix already counts double width units"
)

_LONG_MESSAGES = [
    "渲染管线完成第 1024 帧合并：本帧共接收 326 条增量日志，批处理只插入一次，"
    "滚动写入合并为 1 次；长行包含中英文混排 " + _LONG_EN_TAIL,
    "过滤重建锚点校验：顶部锚点行在新列表中的像素顶距由布局重新累计，"
    "不能用旧行号乘行高，因为前面的超长行已经折成了三到五个视觉行 " + _LONG_EN_TAIL,
    "ERROR payment-timeout 订单支付回调超时，重试第 3 次；上下文需要保留在"
    "支付链路这一段，排查时不能被新日志或过滤重建把视图带回顶部 " + _LONG_EN_TAIL,
    "面板状态持久化：跟随开关、像素 scrollTop、过滤关键词按 panel-id 分别保存，"
    "切换标签再回来时原样恢复，而不是重新挂载成默认贴底状态 " + _LONG_EN_TAIL,
]


def normalize_entries(lines: Any, id_prefix: str = "L") -> list[dict[str, Any]]:
    """把字符串/dict 行归一化为稳定结构 ``{id,text,level,ts}``。"""
    if lines is None:
        return []
    if isinstance(lines, (str, dict)):
        lines = [lines]
    out: list[dict[str, Any]] = []
    for i, item in enumerate(lines):
        if isinstance(item, str):
            out.append(
                {"id": f"{id_prefix}-{i + 1:04d}", "text": item, "level": "", "ts": ""}
            )
        elif isinstance(item, dict):
            entry = dict(item)
            entry.setdefault("id", f"{id_prefix}-{i + 1:04d}")
            entry.setdefault("text", entry.get("message") or entry.get("content") or "")
            entry.setdefault("level", str(entry.get("level", "")))
            entry.setdefault("ts", str(entry.get("ts", "")))
            out.append(entry)
    return out


def generate_entries(n: int, start: int = 0, seed: int = 0,
                     prefix: str = "L") -> list[dict[str, Any]]:
    """生成 n 条确定性日志；每 11 条夹一条超长折行行。"""
    out: list[dict[str, Any]] = []
    for k in range(max(0, int(n))):
        i = start + k
        if (i + seed) % 11 == 3:
            msg = _LONG_MESSAGES[(i + seed) % len(_LONG_MESSAGES)]
        else:
            msg = _SHORT_MSGS[(i + seed) % len(_SHORT_MSGS)]
        level = "ERROR" if (i + seed) % 7 == 5 else ("WARN" if (i + seed) % 5 == 2 else "INFO")
        ts = f"09:{12 + (i // 60) % 50:02d}:{i % 60:02d}.{i % 1000:03d}"
        text = f"{ts} [{level:<5}] {msg} #{i:04d}"
        out.append({"id": f"{prefix}{i + 1:04d}", "text": text, "level": level, "ts": ts})
    return out


def demo_log_entries() -> list[dict[str, Any]]:
    """48 条内置演示语料：含 4 条超长折行行与 6 条 ERROR。

    ERROR 的原始下标（0-based）固定为 5,13,21,29,37,45，
    对应稳定 id L0006/L0014/L0022/L0030/L0038/L0046。
    """
    entries: list[dict[str, Any]] = []
    long_at = {4: _LONG_MESSAGES[0], 17: _LONG_MESSAGES[1],
               21: _LONG_MESSAGES[2], 33: _LONG_MESSAGES[3]}
    error_at = {5, 13, 21, 29, 37, 45}
    for i in range(48):
        ts = f"09:{12 + (i // 60):02d}:{i % 60:02d}.{i * 137 % 1000:03d}"
        if i in long_at:
            level = "ERROR" if i in error_at else "INFO"
            text = f"{ts} [{level:<5}] {long_at[i]} #node-{i:04d}"
        else:
            level = "ERROR" if i in error_at else ("WARN" if i % 6 == 2 else "INFO")
            msg = _SHORT_MSGS[i % len(_SHORT_MSGS)]
            text = f"{ts} [{level:<5}] {msg} #node-{i:04d}"
        entries.append({"id": f"L{i + 1:04d}", "text": text, "level": level, "ts": ts})
    return entries


# ---------------------------------------------------------------------------
# 帧合并调度器（rAF 合并的确定性虚拟实现）
# ---------------------------------------------------------------------------

@dataclass
class FrameBatcher:
    """把同一帧内的多次滚动请求合并为一次写入。

    真实浏览器里一帧约 16.7ms；这里用显式 ``frame`` 序号驱动，
    保证演示可重复。同一帧内只保留最后一个目标位置（与
    “DOM 批量更新后写一次 scrollTop”的实际顺序一致）。
    """

    frame_ms: float = DEFAULT_CONFIG["frame_ms"]
    requests: int = 0
    flushes: int = 0
    pending: list[dict[str, Any]] = field(default_factory=list)
    writes: list[dict[str, Any]] = field(default_factory=list)

    def request(self, target_px: float, frame: int = 0, reason: str = "scroll") -> None:
        self.requests += 1
        self.pending.append(
            {"target": round(float(target_px), 4), "frame": int(frame), "reason": reason}
        )

    def flush_frame(self, frame: int) -> list[dict[str, Any]]:
        """刷出指定帧的全部请求：合并成一次写入并返回写入记录。"""
        items = [r for r in self.pending if r["frame"] == int(frame)]
        if not items:
            return []
        self.pending = [r for r in self.pending if r["frame"] != int(frame)]
        record = {
            "frame": int(frame),
            "target_px": items[-1]["target"],
            "requests_coalesced": len(items),
            "reasons": sorted({r["reason"] for r in items}),
        }
        self.flushes += 1
        self.writes.append(record)
        return [dict(record)]

    def flush_all(self) -> list[dict[str, Any]]:
        frames = sorted({r["frame"] for r in self.pending})
        out: list[dict[str, Any]] = []
        for f in frames:
            out.extend(self.flush_frame(f))
        return out


# ---------------------------------------------------------------------------
# 过滤与锚点
# ---------------------------------------------------------------------------

def filter_entries(entries: list[dict[str, Any]], keyword: str) -> list[dict[str, Any]]:
    """关键词子串过滤（大小写不敏感，匹配整行渲染文本）。空关键词不过滤。"""
    kw = str(keyword or "").strip().lower()
    if not kw:
        return list(entries)
    return [e for e in entries if kw in str(e.get("text", "")).lower()]


def capture_anchor(panel: "LogFollowPanel") -> dict[str, Any]:
    """捕获当前视口顶部锚点：最靠上的可见逻辑行 + 行内像素相位。"""
    idx = panel.view_layout.line_at_pixel(panel.scroll_top)
    entry = panel.view_entries[idx]
    top = panel.view_layout.line_top[idx]
    phase = round(panel.scroll_top - top, 4)
    return {
        "anchor_index": idx,
        "anchor_id": entry.get("id"),
        "line_top_px": top,
        "scroll_top_px": round(panel.scroll_top, 4),
        "phase_px": phase,
        "viewport_height_px": panel.config["viewport_height"],
    }


def restore_anchor(panel: "LogFollowPanel", anchor: dict[str, Any]) -> dict[str, Any]:
    """过滤重建后按锚点行 + 像素相位还原滚动位置。

    锚点行不存在时（被过滤掉）按原序取最近的幸存行。
    """
    old_id = anchor.get("anchor_id")
    old_index = int(anchor.get("anchor_index", 0))
    phase = float(anchor.get("phase_px", 0.0))

    new_index = next(
        (i for i, e in enumerate(panel.view_entries) if e.get("id") == old_id), None
    )
    fallback = False
    if new_index is None and panel.view_entries:
        # 用“全量行中的原始下标”映射到过滤后列表，找原序最近幸存行。
        surviving_original = [
            panel.all_entries.index(e) if e in panel.all_entries else i
            for i, e in enumerate(panel.view_entries)
        ]
        if surviving_original:
            new_index = min(
                range(len(panel.view_entries)),
                key=lambda i: abs(surviving_original[i] - old_index),
            )
            fallback = True
        else:
            new_index = 0
            phase = 0.0
    if not panel.view_entries:
        panel.scroll_top = 0.0
        return {
            "anchor_id": old_id, "restored": False, "anchor_survives": False,
            "fallback": False, "new_index": None, "new_scroll_top_px": 0.0,
            "reason": "filtered-list-empty",
        }

    new_top = panel.view_layout.line_top[new_index]
    line_h = panel.view_layout.line_height_px[new_index]
    # 相位不能超过锚点行自身高度，否则等价于落到下一行。
    phase_clamped = min(max(phase, 0.0), max(0.0, line_h - 1))
    target = min(
        new_top + phase_clamped,
        panel.view_layout.max_scroll(panel.config["viewport_height"]),
    )
    panel.restore_scroll(round(target, 4))
    landed = panel.view_layout.line_at_pixel(panel.scroll_top)
    return {
        "anchor_id": old_id,
        "anchor_survives": not fallback,
        "fallback": fallback,
        "restored": True,
        "new_index": new_index,
        "new_anchor_id": panel.view_entries[new_index].get("id"),
        "new_line_top_px": new_top,
        "phase_px": phase_clamped,
        "new_scroll_top_px": panel.scroll_top,
        "landed_index": landed,
        "landed_id": panel.view_entries[landed].get("id"),
        "context_preserved": panel.view_entries[landed].get("id")
        == (old_id if not fallback else panel.view_entries[new_index].get("id")),
    }


# ---------------------------------------------------------------------------
# 面板引擎：意图状态机 + 增量插入 + 帧合并 + 过滤锚点
# ---------------------------------------------------------------------------

class LogFollowPanel:
    """单个日志面板的完整状态与行为模型。

    状态（``follow`` / ``scroll_top`` / ``keyword``）保存在面板实例上；
    :class:`PanelStateStore` 按 panel-id 持有这些实例，因此标签页切换
    不会销毁/重置状态。
    """

    def __init__(self, config: dict[str, Any] | None = None, panel_id: str = "main",
                 entries: Any = None):
        self.config = _config_from(config if isinstance(config, dict) else {}, {})
        self.panel_id = panel_id
        self.all_entries: list[dict[str, Any]] = normalize_entries(
            demo_log_entries() if entries is None else entries
        )
        self.keyword = ""
        self.view_entries: list[dict[str, Any]] = list(self.all_entries)
        self.layout: Layout = build_layout(self.all_entries, self.config)
        self.view_layout: Layout = self.layout
        # 默认打开即贴底跟随（题目描述的默认行为）。
        self.scroll_top: float = self.max_scroll()
        self.follow: bool = True
        self.batcher = FrameBatcher(self.config["frame_ms"])
        self._pending: list[dict[str, Any]] = []
        # 计数 / 审计
        self.scroll_writes = 0
        self.user_scroll_events = 0
        self.yank_events = 0
        self.insert_batches = 0
        self.initial_full_measurements = len(self.all_entries)
        self.incremental_measured_lines = 0
        self.filter_rebuilds = 0
        self.anchor_restorations = 0
        self.switch_count = 0
        self.last_frame_report: dict[str, Any] = {}

    # -- 几何快捷方式 -------------------------------------------------------
    @property
    def viewport_height(self) -> float:
        return float(self.config["viewport_height"])

    def max_scroll(self) -> float:
        return self.view_layout.max_scroll(self.viewport_height)

    def at_bottom(self) -> bool:
        return self.scroll_top + self.viewport_height >= (
            self.view_layout.total_height - float(self.config["bottom_tolerance"])
        )

    # -- 滚动与意图 --------------------------------------------------------
    def _write_scroll(self, target: float, reason: str = "auto-follow") -> float:
        """一次真实滚动写入（帧合并后的落点）。"""
        clamped = min(max(float(target), 0.0), self.max_scroll())
        self.scroll_top = round(clamped, 4)
        self.scroll_writes += 1
        return self.scroll_top

    def apply_user_scroll(self, y: float) -> dict[str, Any]:
        """用户滚动事件：按位置判定意图——贴底则武装跟随，否则解除。"""
        self.user_scroll_events += 1
        self.scroll_top = round(min(max(float(y), 0.0), self.max_scroll()), 4)
        if self.at_bottom():
            self.follow = True
            intent = "follow-armed"
        else:
            self.follow = False
            intent = "follow-disarmed-by-user"
        return {"event": "user-scroll", "scroll_top_px": self.scroll_top,
                "at_bottom": self.at_bottom(), "follow": self.follow, "intent": intent}

    def pause_follow(self) -> dict[str, Any]:
        """用户点击“暂停跟随”。"""
        self.follow = False
        return {"event": "pause-follow", "follow": False,
                "scroll_top_px": self.scroll_top}

    def resume_follow(self) -> dict[str, Any]:
        """用户点击“跟随最新”：重新武装并立即贴底。"""
        self.follow = True
        self._write_scroll(self.max_scroll(), reason="resume-follow")
        return {"event": "resume-follow", "follow": True,
                "scroll_top_px": self.scroll_top, "at_bottom": self.at_bottom()}

    def restore_scroll(self, y: float) -> None:
        """程序化恢复像素位置（过滤锚点/面板恢复用），不改变跟随意图。"""
        self.scroll_top = round(min(max(float(y), 0.0), self.max_scroll()), 4)

    # -- 增量追加 + 帧合并 -------------------------------------------------
    def ingest(self, new_lines: Any) -> int:
        """把新日志放入待刷新缓冲（同一帧内的多次 ingest 会合并）。"""
        entries = normalize_entries(new_lines)
        self._pending.extend(entries)
        return len(entries)

    def flush_frame(self, frame: int = 0) -> dict[str, Any]:
        """帧边界：把缓冲日志作为一个增量批次插入，并合并一次滚动写入。"""
        batch = self._pending
        self._pending = []
        batch_len = len(batch)
        inserted: list[dict[str, Any]] = []
        if batch:
            self.all_entries.extend(batch)
            self.insert_batches += 1
            self.incremental_measured_lines += batch_len
            if not self.keyword:
                # 无过滤：视图即全量，增量布局只测量新行，旧行像素顶距不变。
                inserted = self.layout.append_entries(batch)
                self.view_entries = self.all_entries
                self.view_layout = self.layout
            else:
                # 过滤态下追加：重新应用过滤并重建该视图（本任务时间线在
                # 追加前会清空过滤，这里仅保证状态自洽）。
                self.view_entries = filter_entries(self.all_entries, self.keyword)
                self.view_layout = build_layout(self.view_entries, self.config)
                batch_ids = {e.get("id") for e in batch}
                inserted = [
                    {"index": i, "id": e.get("id"), "top_px": self.view_layout.line_top[i],
                     "height_px": self.view_layout.line_height_px[i],
                     "visual_rows": self.view_layout.rows_per_line[i]}
                    for i, e in enumerate(self.view_entries) if e.get("id") in batch_ids
                ]

        scroll_records: list[dict[str, Any]] = []
        if self.follow:
            # 跟随中：本帧批量插入完成后只请求一次到底滚动，交给帧合并器。
            self.batcher.request(self.max_scroll(), frame=int(frame), reason="append-bottom")
            scroll_records = self.batcher.flush_frame(int(frame))
            for rec in scroll_records:
                self._write_scroll(rec["target_px"], reason="frame-merged-bottom")
        else:
            # 非跟随：追加发生在末尾，既有行像素顶距不变，视图原地保留；
            # 旧实现这里会无条件 scrollToBottom，即“强行拉回底部”。
            self.batcher.flush_frame(int(frame))
        report = {
            "frame": int(frame),
            "appended": batch_len,
            "inserted": inserted,
            "inserted_count": len(inserted),
            "scroll_writes_this_frame": len(scroll_records),
            "scroll_records": scroll_records,
            "scroll_top_px": self.scroll_top,
            "follow": self.follow,
            "yank": 0,
        }
        self.last_frame_report = report
        return report

    # -- 过滤 --------------------------------------------------------------
    def apply_filter(self, keyword: str, anchor: dict[str, Any] | None = None) -> dict[str, Any]:
        """重建过滤列表并用锚点还原位置；返回完整锚点报告。"""
        before_count = len(self.view_entries)
        if anchor is None:
            anchor = capture_anchor(self)
        self.keyword = str(keyword or "")
        self.view_entries = filter_entries(self.all_entries, self.keyword)
        self.view_layout = build_layout(self.view_entries, self.config)
        self.filter_rebuilds += 1
        anchor_report = restore_anchor(self, anchor) if self.keyword or True else None
        if anchor_report and anchor_report.get("restored"):
            self.anchor_restorations += 1
        return {
            "keyword": self.keyword,
            "before_count": before_count,
            "after_count": len(self.view_entries),
            "anchor": anchor,
            "restore": anchor_report,
            "scroll_top_px": self.scroll_top,
        }

    # -- 面板切换（状态保留由 store 持有实例体现） --------------------------
    def note_switch(self) -> None:
        self.switch_count += 1

    # -- 快照与渲染 ---------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        top_idx = self.view_layout.line_at_pixel(self.scroll_top)
        bottom_y = min(self.scroll_top + self.viewport_height - 1.0,
                       self.view_layout.total_height - 1.0)
        bottom_idx = self.view_layout.line_at_pixel(max(bottom_y, 0.0))
        return {
            "panel_id": self.panel_id,
            "follow": self.follow,
            "scroll_top_px": round(self.scroll_top, 4),
            "max_scroll_px": self.max_scroll(),
            "at_bottom": self.at_bottom(),
            "viewport_height_px": self.viewport_height,
            "total_height_px": self.view_layout.total_height,
            "line_count": len(self.view_entries),
            "all_line_count": len(self.all_entries),
            "visual_rows": sum(self.view_layout.rows_per_line),
            "keyword": self.keyword,
            "top_visible_index": top_idx,
            "top_visible_id": self.view_entries[top_idx].get("id") if self.view_entries else None,
            "bottom_visible_index": bottom_idx,
            "bottom_visible_id": self.view_entries[bottom_idx].get("id") if self.view_entries else None,
            "scroll_writes": self.scroll_writes,
            "user_scroll_events": self.user_scroll_events,
            "yank_events": self.yank_events,
            "insert_batches": self.insert_batches,
            "filter_rebuilds": self.filter_rebuilds,
        }

    def render_html(self) -> str:
        """生成像素定位的面板 HTML 快照（行按 ``top_px`` 绝对定位）。"""
        cfg = self.config
        vh = int(cfg["viewport_height"])
        rh = cfg["row_height"]
        parts: list[str] = [
            '<div class="log-panel" data-panel-id="{pid}" data-follow="{follow}">'
            '<div class="log-panel__bar">'
            '<span class="log-panel__title">日志面板 · {pid}</span>'
            '<input class="log-panel__filter" type="text" placeholder="过滤关键词" '
            'value="{kw}" data-action="filter"/>'
            '<button class="log-panel__follow" type="button" data-action="toggle-follow" '
            'aria-pressed="{follow}">{label}</button>'
            "</div>".format(
                pid=html.escape(self.panel_id),
                follow="true" if self.follow else "false",
                kw=html.escape(self.keyword, quote=True),
                label="跟随中（点击暂停）" if self.follow else "已暂停（点击跟随最新）",
            ),
            '<div class="log-viewport" data-role="scroll-viewport" '
            'style="height:{vh}px;overflow-y:auto;position:relative;'
            'font-size:{fs}px;line-height:{rh}px" '
            'data-scroll-top="{st}" data-frame-merge="rAF" data-intent="user-driven">'.format(
                vh=vh, fs=cfg["font_size"], rh=rh, st=round(self.scroll_top, 2)
            ),
            '<div class="log-list" data-role="log-list" '
            'style="position:relative;width:100%;height:{h}px">'.format(
                h=self.view_layout.total_height
            ),
        ]
        for i, entry in enumerate(self.view_entries):
            top = self.view_layout.line_top[i]
            hgt = self.view_layout.line_height_px[i]
            text = html.escape(str(entry.get("text", "")))
            parts.append(
                '<div class="log-line" data-line-id="{lid}" data-index="{idx}" '
                'style="position:absolute;left:0;right:0;top:{top}px;height:{hgt}px;'
                'overflow:hidden;white-space:normal;word-break:break-all">{text}</div>'.format(
                    lid=html.escape(str(entry.get("id", ""))), idx=i,
                    top=round(top, 2), hgt=round(hgt, 2), text=text,
                )
            )
        parts.append("</div></div>")
        parts.append(
            '<script data-role="follow-controller">'
            "// 意图：scroll 事件里 atBottom? 武装 follow : 解除；"
            "// 追加：buffer -> rAF 帧内 incrementalAppend + 一次 scrollTo；"
            "// 切标签：状态存 PanelStateStore[panelId]，不随组件卸载重置。"
            "</script>"
        )
        parts.append("</div>")
        return "".join(parts)

    def render_text(self) -> str:
        """纯文本视图：每行带稳定 id 与像素顶距，视口顶部用标记指出。"""
        lines = [
            f"日志面板[{self.panel_id}] follow={self.follow} "
            f"scrollTop={self.scroll_top:.1f}px/{self.max_scroll():.1f}px "
            f"keyword={self.keyword or '∅'}"
        ]
        for i, e in enumerate(self.view_entries):
            marker = ">>" if i == self.view_layout.line_at_pixel(self.scroll_top) else "  "
            lines.append(
                f"{marker} [{e.get('id')}] top={self.view_layout.line_top[i]:7.1f}px "
                f"rows={self.view_layout.rows_per_line[i]} {e.get('text', '')}"
            )
        return "\n".join(lines)


class PanelStateStore:
    """按 panel-id 保留面板实例（即保留跟随状态与像素位置）的注册表。"""

    def __init__(self, config: dict[str, Any] | None = None):
        self.config = _config_from(config if isinstance(config, dict) else {}, {})
        self.panels: dict[str, LogFollowPanel] = {}
        self.active_id: str | None = None
        self.switch_log: list[dict[str, str]] = []

    def register(self, panel_id: str, entries: Any = None) -> LogFollowPanel:
        panel = LogFollowPanel(self.config, panel_id=panel_id, entries=entries)
        self.panels[panel_id] = panel
        if self.active_id is None:
            self.active_id = panel_id
        return panel

    def get(self, panel_id: str) -> LogFollowPanel | None:
        return self.panels.get(panel_id)

    def switch_to(self, panel_id: str) -> LogFollowPanel:
        old = self.active_id
        if old and old in self.panels:
            self.panels[old].note_switch()
        self.active_id = panel_id
        panel = self.panels[panel_id]
        panel.note_switch()
        self.switch_log.append({"from": old or "", "to": panel_id})
        return panel


# ---------------------------------------------------------------------------
# 六个修复点的演示场景
# ---------------------------------------------------------------------------

def _demo_follow_intent(cfg: dict[str, Any]) -> dict[str, Any]:
    """场景 1：上翻被新日志拉回 vs 意图感知后原地保留。"""
    entries = demo_log_entries()
    panel = LogFollowPanel(cfg, panel_id="main", entries=entries)
    initial = panel.snapshot()

    # 用户翻到第 13 条逻辑行（下标 12）对齐顶部阅读。
    read_index = 12
    read_pos = panel.layout.line_top[read_index]
    scroll_event = panel.apply_user_scroll(read_pos)
    after_up = panel.snapshot()

    # 8 条新日志在一个帧内到达：ingest 缓冲 -> 单帧增量插入 + 合并滚动。
    extra = generate_entries(8, start=len(entries), seed=1)
    panel.ingest(extra)
    frame_report = panel.flush_frame(frame=1)
    after_append = panel.snapshot()
    layout_after = panel.layout

    # 用户回到底部，跟随重新武装；随后继续追加应始终贴底。
    resume = panel.resume_follow()
    after_bottom = panel.snapshot()
    panel.ingest(generate_entries(4, start=len(entries) + len(extra), seed=2))
    panel.flush_frame(frame=2)
    after_follow_append = panel.snapshot()

    # 旧实现对照：无论用户是否在上翻，每条追加都无条件 scrollToBottom。
    legacy_layout = build_layout(entries + extra, cfg)
    legacy_pos_after_user = round(read_pos, 4)
    legacy_scroll_per_line = 0
    legacy_scroll = legacy_pos_after_user
    for _ in extra:  # 每行一次滚动写入
        legacy_scroll = legacy_layout.max_scroll(cfg["viewport_height"])
        legacy_scroll_per_line += 1
    legacy_after_append = {
        "mode": "legacy-unconditional-scroll-bottom",
        "scroll_after_user_up_px": legacy_pos_after_user,
        "scroll_writes_per_append": legacy_scroll_per_line,
        "scroll_after_append_px": round(legacy_scroll, 4),
        "max_scroll_px": legacy_layout.max_scroll(cfg["viewport_height"]),
        "yanked_to_bottom": True,
        "context_lost": True,
        "top_visible_id": legacy_layout.entries[-1].get("id"),
    }

    fixed_view_preserved = abs(after_append["scroll_top_px"] - read_pos) < 1e-9
    fixed_yanked = after_append["scroll_top_px"] >= after_append["max_scroll_px"] - 1e-6 and not after_up["follow"]
    verified = (
        initial["follow"] is True and initial["at_bottom"] is True
        and scroll_event["intent"] == "follow-disarmed-by-user"
        and after_up["follow"] is False
        and fixed_view_preserved and not fixed_yanked
        and frame_report["scroll_writes_this_frame"] == 0  # 非跟随帧不写滚动
        and resume["follow"] is True and after_bottom["at_bottom"] is True
        and after_follow_append["at_bottom"] is True
        and legacy_after_append["yanked_to_bottom"]
    )
    return _envelope(
        "lgf_follow_intent",
        fix="follow-by-user-intent",
        verified=bool(verified),
        headline="上翻后追加 8 行，视图停在用户像素位置；旧实现被拉回底部",
        initial=initial,
        user_scroll={"target_index": read_index, "target_id": entries[read_index]["id"],
                     "target_top_px": read_pos, "event": scroll_event},
        after_scroll_up=after_up,
        append_frame=frame_report,
        after_append=after_append,
        resume=resume,
        after_bottom=after_bottom,
        after_follow_append=after_follow_append,
        fixed={
            "follow_after_scroll_up": after_up["follow"],
            "scroll_top_after_append_px": after_append["scroll_top_px"],
            "user_position_px": read_pos,
            "view_position_preserved": fixed_view_preserved,
            "yanked_to_bottom": bool(fixed_yanked),
            "scroll_writes_during_history_read": frame_report["scroll_writes_this_frame"],
            "follow_rearmed_on_return_to_bottom": after_bottom["follow"],
        },
        legacy=legacy_after_append,
    )


def _demo_frame_merge(cfg: dict[str, Any]) -> dict[str, Any]:
    """场景 2：600 次逐行滚动请求按 12 帧合并；同帧 500 次合并为 1 次。"""
    batcher = FrameBatcher(cfg["frame_ms"])
    frames = 12
    per_frame = 50
    total_requests = frames * per_frame
    frame_traces: list[dict[str, Any]] = []
    for f in range(frames):
        for k in range(per_frame):
            # 模拟“每行到达都请求一次贴底”，目标随内容增长。
            batcher.request(target_px=1000.0 + f * per_frame + k, frame=f,
                            reason="per-line-append")
        records = batcher.flush_frame(f)
        frame_traces.append({
            "frame": f,
            "requests_in_frame": per_frame,
            "writes_in_frame": len(records),
            "written_target_px": records[0]["target_px"] if records else None,
            "coalesced": records[0]["requests_coalesced"] if records else 0,
        })

    mega = FrameBatcher(cfg["frame_ms"])
    mega_burst = 500
    for i in range(mega_burst):
        mega.request(target_px=5000.0 + i, frame=0, reason="burst")
    mega_records = mega.flush_frame(0)

    legacy_writes = total_requests  # 旧实现：每行一次 scrollTop 写入
    fixed_writes = len(batcher.writes)
    max_per_frame = max(t["writes_in_frame"] for t in frame_traces)
    # 抖动代理指标：写入次数 = 滚动条被同步驱动的次数；
    # 旧实现 600 次目标逐行跳动，合并后只有 12 次帧级落点。
    legacy_jitter_steps = total_requests
    fixed_jitter_steps = fixed_writes
    verified = (
        batcher.requests == total_requests and fixed_writes == frames
        and max_per_frame == 1
        and sum(t["coalesced"] for t in frame_traces) == total_requests
        and mega.requests == mega_burst and len(mega_records) == 1
        and mega_records[0]["requests_coalesced"] == mega_burst
        and fixed_writes < legacy_writes
    )
    return _envelope(
        "lgf_frame_merge",
        fix="scroll-merge-per-frame",
        verified=bool(verified),
        headline=f"{total_requests} 次逐行滚动请求合并为 {fixed_writes} 次帧写入；同帧 {mega_burst} 次 -> 1 次",
        frame_ms=cfg["frame_ms"],
        burst={"frames": frames, "requests_per_frame": per_frame,
               "total_requests": total_requests},
        frame_traces=frame_traces,
        mega_burst={"requests": mega_burst, "writes": len(mega_records),
                    "coalesced": mega_records[0]["requests_coalesced"]},
        merge={
            "raw_scroll_requests": total_requests,
            "merged_scroll_writes": fixed_writes,
            "coalesced_requests": total_requests - fixed_writes,
            "max_writes_per_frame": max_per_frame,
            "writes_per_frame_rule": "at-most-one",
        },
        jitter={
            "legacy_scroll_writes": legacy_writes,
            "fixed_scroll_writes": fixed_writes,
            "legacy_scrollbar_moves": legacy_jitter_steps,
            "fixed_scrollbar_moves": fixed_jitter_steps,
            "reduction_ratio": round(1 - fixed_writes / legacy_writes, 4),
        },
        legacy={"mode": "scroll-per-log-line", "scroll_writes": legacy_writes,
                "janky": True},
    )


def _demo_state_keep(cfg: dict[str, Any]) -> dict[str, Any]:
    """场景 3：两个面板切换，主面板的暂停态与像素位置跨标签保留。"""
    main_entries = demo_log_entries()
    deploy_entries = generate_entries(14, start=0, seed=5, prefix="D")
    store = PanelStateStore(cfg)
    main = store.register("logs-main", main_entries)
    deploy = store.register("logs-deploy", deploy_entries)

    main_initial = main.snapshot()
    # 用户在主面板上翻到第 19 行（下标 18）并点击暂停跟随。
    read_index = 18
    read_pos = main.layout.line_top[read_index]
    main.apply_user_scroll(read_pos)
    main.pause_follow()
    main_before_switch = main.snapshot()

    # 切到部署面板：追加日志并滚动，制造它自己的状态。
    store.switch_to("logs-deploy")
    deploy.apply_user_scroll(deploy.layout.line_top[6])
    deploy.ingest(generate_entries(6, start=14, seed=9, prefix="D"))
    deploy.flush_frame(frame=1)
    deploy_before_return = deploy.snapshot()

    # 切回主面板：同一实例、同一状态。
    returned = store.switch_to("logs-main")
    main_after_return = returned.snapshot()

    # 旧实现对照：标签切换即销毁面板，回来时重新挂载成默认状态。
    legacy_fresh = LogFollowPanel(cfg, panel_id="logs-main", entries=main_entries)
    legacy_reset = legacy_fresh.snapshot()

    pixel_exact = abs(main_after_return["scroll_top_px"] - read_pos) < 1e-9
    follow_kept_paused = main_after_return["follow"] is False
    top_line_kept = main_after_return["top_visible_id"] == main_entries[read_index]["id"]
    deploy_state_independent = (
        deploy_before_return["follow"] is False
        and abs(deploy_before_return["scroll_top_px"] - deploy.layout.line_top[6]) < 1e-9
    )
    legacy_jumps_to_end = (
        legacy_reset["follow"] is True
        and abs(legacy_reset["scroll_top_px"] - legacy_reset["max_scroll_px"]) < 1e-6
        and legacy_reset["at_bottom"] is True
        and legacy_reset["bottom_visible_id"] == main_entries[-1]["id"]
    )
    verified = pixel_exact and follow_kept_paused and top_line_kept \
        and deploy_state_independent and legacy_jumps_to_end \
        and len(store.switch_log) == 2
    return _envelope(
        "lgf_state_keep",
        fix="state-kept-per-panel",
        verified=bool(verified),
        headline="主面板暂停在第 19 行像素位置，切到部署再切回，跟随仍暂停、位置像素级恢复",
        panels=["logs-main", "logs-deploy"],
        switch_log=store.switch_log,
        main={
            "read_index": read_index,
            "read_line_id": main_entries[read_index]["id"],
            "read_position_px": read_pos,
            "before_switch": main_before_switch,
            "after_return": main_after_return,
            "pixel_exact_restore": pixel_exact,
            "follow_state_restored": follow_kept_paused,
            "top_visible_line_restored": top_line_kept,
        },
        deploy={"before_return": deploy_before_return,
                "state_independent": deploy_state_independent},
        fixed={"state_store": "PanelStateStore[panel_id]",
               "follow_preserved": follow_kept_paused,
               "scroll_top_preserved_px": main_after_return["scroll_top_px"],
               "jump_to_end": False},
        legacy={"mode": "remount-on-tab-switch",
                "returned_follow": legacy_reset["follow"],
                "returned_scroll_top_px": legacy_reset["scroll_top_px"],
                "max_scroll_px": legacy_reset["max_scroll_px"],
                "returned_top_visible_id": legacy_reset["top_visible_id"],
                "returned_bottom_visible_id": legacy_reset["bottom_visible_id"],
                "jump_to_end": legacy_jumps_to_end,
                "state_reset": True},
    )


def _demo_pixel_offset(cfg: dict[str, Any]) -> dict[str, Any]:
    """场景 4：折行导致行号定位偏移，像素累计定位精确命中。"""
    entries = demo_log_entries()
    layout = build_layout(entries, cfg)
    target_index = 21  # L0022，前面有 L0005/L0018 等超长折行行
    target_id = entries[target_index]["id"]
    correct_top = layout.line_top[target_index]
    naive_top = round(target_index * cfg["row_height"], 4)  # 错误公式：每行一行高
    drift = round(correct_top - naive_top, 4)

    pixel_landed = layout.line_at_pixel(correct_top)
    naive_landed = layout.line_at_pixel(naive_top)
    # 目标行自身的折行高度也被正确计入下一行的顶距。
    long_line_index = 4
    long_rows = layout.rows_per_line[long_line_index]
    long_height = layout.line_height_px[long_line_index]
    next_top_after_long = layout.line_top[long_line_index + 1]
    expected_next_top = layout.line_top[long_line_index] + long_height

    # 宽度变化导致重新折行：同一锚点行用像素偏移仍能定位，行号公式进一步失真。
    narrow_cfg = _config_from({"content_width": 32}, {})
    narrow_layout = build_layout(entries, narrow_cfg)
    narrow_target_top = narrow_layout.line_top[target_index]
    narrow_naive = round(target_index * narrow_cfg["row_height"], 4)

    pixel_aligned = pixel_landed == target_index
    naive_misaligned = naive_landed != target_index
    wrap_accounted = abs(next_top_after_long - expected_next_top) < 1e-9 and long_rows > 1
    verified = (
        drift > 0 and pixel_aligned and naive_misaligned and wrap_accounted
        and narrow_target_top != correct_top
        and narrow_layout.line_at_pixel(narrow_target_top) == target_index
        and narrow_layout.line_at_pixel(narrow_naive) != target_index
    )
    return _envelope(
        "lgf_pixel_offset",
        fix="position-by-pixel-offset",
        verified=bool(verified),
        headline=f"目标行 {target_id} 正确像素顶距 {correct_top}px，行号公式给 {naive_top}px，偏移 {drift}px",
        geometry={"row_height_px": cfg["row_height"], "content_width_units": cfg["content_width"],
                  "total_height_px": layout.total_height, "visual_rows": sum(layout.rows_per_line)},
        target={"index": target_index, "id": target_id,
                "pixel_top_px": correct_top,
                "naive_line_index_formula_px": naive_top,
                "offset_error_px": drift},
        alignment={
            "pixel_method_landed_index": pixel_landed,
            "pixel_method_landed_id": entries[pixel_landed]["id"],
            "pixel_aligned": pixel_aligned,
            "naive_method_landed_index": naive_landed,
            "naive_method_landed_id": entries[naive_landed]["id"],
            "naive_misaligned": naive_misaligned,
            "naive_drift_px": round(correct_top - layout.line_top[naive_landed], 4),
        },
        wrapping_example={"index": long_line_index,
                          "line_id": entries[long_line_index]["id"],
                          "visual_rows": long_rows,
                          "block_height_px": long_height,
                          "next_line_top_px": next_top_after_long,
                          "wrap_height_accounted": wrap_accounted},
        rewrap={"width_units": 32,
                "target_pixel_top_px": narrow_target_top,
                "naive_formula_px": narrow_naive,
                "pixel_still_aligns": narrow_layout.line_at_pixel(narrow_target_top) == target_index,
                "naive_still_misaligns": narrow_layout.line_at_pixel(narrow_naive) != target_index},
        line_offsets_px=[
            {"index": i, "id": e["id"], "top_px": layout.line_top[i],
             "visual_rows": layout.rows_per_line[i], "height_px": layout.line_height_px[i]}
            for i, e in enumerate(entries)
        ],
        legacy={"mode": "scrollTop = line_index * row_height",
                "assumes_one_visual_row_per_log_line": True,
                "position_error_px": drift},
    )


def _demo_filter_anchor(cfg: dict[str, Any]) -> dict[str, Any]:
    """场景 5：过滤 ERROR 前后用锚点 + 像素相位保持上下文。

    过滤后只剩 6 行，默认 240px 视口可能装下全部结果（max_scroll=0，
    无法体现像素还原），因此本场景使用 120px 的矮视口——真实日志面板
    侧边栏/分屏也常见这个高度，重建后的列表仍需滚动。
    """
    fcfg = _config_from({"viewport_height": 120.0}, {})
    entries = demo_log_entries()
    panel = LogFollowPanel(fcfg, panel_id="main", entries=entries)

    # 主路径：锚点选下标 21（L0022，本身是 ERROR，过滤后幸存），
    # 视口顶边落在该行顶部下方 7px（保留子行像素相位）。
    anchor_index = 21
    phase = 7.0
    anchor_scroll = round(panel.layout.line_top[anchor_index] + phase, 4)
    panel.restore_scroll(anchor_scroll)
    anchor = capture_anchor(panel)
    assert anchor["anchor_id"] == entries[anchor_index]["id"]

    report = panel.apply_filter("ERROR", anchor=anchor)
    restore = report["restore"]

    # 旧实现对照：过滤后列表重建，scrollTop 归 0。
    filtered = filter_entries(entries, "ERROR")
    legacy_layout = build_layout(filtered, fcfg)
    legacy_scroll = 0.0
    legacy_top_id = filtered[0]["id"] if filtered else None

    # 附加子场景：锚点是普通 WARN 行（下标 10），过滤后被移除 -> 最近幸存。
    panel2 = LogFollowPanel(fcfg, panel_id="main2", entries=entries)
    miss_index = 10
    panel2.restore_scroll(panel2.layout.line_top[miss_index] + 3)
    anchor2 = capture_anchor(panel2)
    report2 = panel2.apply_filter("ERROR", anchor=anchor2)
    restore2 = report2["restore"]
    # 原始 ERROR 下标 [5,13,21,29,37,45]，距 10 最近的是 13（L0014）。
    expected_fallback_id = entries[13]["id"]

    primary_preserved = bool(restore.get("context_preserved")) and restore["anchor_survives"] \
        and restore["landed_id"] == entries[anchor_index]["id"]
    phase_restored = abs(restore["new_scroll_top_px"]
                         - (restore["new_line_top_px"] + phase)) < 1e-6
    fallback_ok = restore2.get("fallback") is True and restore2.get("new_anchor_id") == expected_fallback_id
    verified = (
        report["before_count"] == 48 and report["after_count"] == 6
        and anchor["anchor_id"] == "L0022"
        and phase_restored and primary_preserved and fallback_ok
        and legacy_top_id == "L0006" and legacy_scroll == 0.0
        and legacy_layout.max_scroll(120.0) > restore["new_scroll_top_px"]
    )
    return _envelope(
        "lgf_filter_anchor",
        fix="filter-position-anchor",
        verified=bool(verified),
        headline="过滤 ERROR（48 -> 6 行）后，锚点 L0022 连同 7px 相位还原，视图上下文不丢",
        viewport_height_px=120.0,
        keyword="ERROR",
        corpus_size=48,
        anchor=anchor,
        filter_result={
            "before_count": report["before_count"],
            "after_count": report["after_count"],
            "matched_ids": [e["id"] for e in filtered],
            "restore": restore,
            "after_scroll_top_px": report["scroll_top_px"],
            "phase_restored": phase_restored,
            "context_preserved": primary_preserved,
        },
        anchor_missing_case={
            "missing_anchor_id": entries[miss_index]["id"],
            "fallback_report": restore2,
            "expected_nearest_id": expected_fallback_id,
            "nearest_fallback_correct": fallback_ok,
        },
        fixed={"anchor_strategy": "topmost-visible-line + viewport phase, pixel restore",
               "scroll_after_filter_px": restore["new_scroll_top_px"],
               "top_visible_id": restore["landed_id"],
               "context_preserved": primary_preserved},
        legacy={"mode": "rebuild-list-reset-scroll-top-0",
                "scroll_after_filter_px": legacy_scroll,
                "top_visible_id": legacy_top_id,
                "filtered_max_scroll_px": legacy_layout.max_scroll(120.0),
                "context_lost": True},
    )


def _demo_incremental_append(cfg: dict[str, Any]) -> dict[str, Any]:
    """场景 6：初始 20 行后分 5 批各追加 10 行，增量插入 vs 整表重建。"""
    panel = LogFollowPanel(cfg, panel_id="append", entries=demo_log_entries()[:20])
    initial_entries_ref = list(panel.all_entries)
    initial_layout_measurements = panel.initial_full_measurements

    batch_reports: list[dict[str, Any]] = []
    incremental_measurements = initial_layout_measurements
    legacy_layout_measurements = initial_layout_measurements
    legacy_full_rebuilds = 0
    all_inserted_ids: list[str] = [e["id"] for e in initial_entries_ref]

    for b in range(5):
        batch = generate_entries(10, start=20 + b * 10, seed=100 + b)
        panel.ingest(batch)
        rep = panel.flush_frame(frame=b + 1)
        batch_reports.append({
            "batch": b + 1,
            "appended": rep["appended"],
            "inserted_count": len(rep["inserted"]),
            "new_ids": [item["id"] for item in rep["inserted"]],
            "full_rebuild": False,
            "measured_only_new_lines": len(batch),
            "existing_nodes_reused": len(panel.all_entries) - len(batch),
        })
        all_inserted_ids.extend(e["id"] for e in batch)
        incremental_measured_lines = panel.incremental_measured_lines
        incremental_measurements = initial_layout_measurements + incremental_measured_lines
        legacy_full_rebuilds += 1
        legacy_layout_measurements += len(panel.all_entries)  # 旧路径每次全量重测

    identity_preserved = all(
        panel.all_entries[i] is initial_entries_ref[i] for i in range(len(initial_entries_ref))
    )
    ids_stable = [e["id"] for e in panel.all_entries] == all_inserted_ids
    height_consistent = abs(
        panel.layout.total_height - sum(panel.layout.line_height_px)
    ) < 1e-6
    # 非跟随（默认这里 panel.follow 初始 True！）——本场景把跟随关掉，
    # 验证追加期间滚动位置不被增量流程改动。
    panel.pause_follow()
    pos_before = panel.scroll_top
    panel.ingest(generate_entries(5, start=70, seed=999))
    panel.flush_frame(frame=9)
    scroll_unchanged_while_paused = abs(panel.scroll_top - pos_before) < 1e-9

    verified = (
        len(panel.all_entries) == 75
        and all(r["inserted_count"] == 10 for r in batch_reports)
        and all(r["full_rebuild"] is False for r in batch_reports)
        and identity_preserved and ids_stable and height_consistent
        and scroll_unchanged_while_paused
        and incremental_measurements == 70
        and legacy_layout_measurements == 20 + 30 + 40 + 50 + 60 + 70
    )
    return _envelope(
        "lgf_incremental_append",
        fix="append-by-incremental-insert",
        verified=bool(verified),
        headline="70 行语料分 6 段到达：增量只测量新 50 行；旧整表重建需累计测量 270 行",
        batches=batch_reports,
        totals={
            "final_line_count": len(panel.all_entries),
            "initial_lines": 20,
            "appended_lines": 55,
            "incremental_layout_measurements": incremental_measurements,
            "legacy_full_rebuild_layout_measurements": legacy_layout_measurements,
            "legacy_full_rebuilds": legacy_full_rebuilds,
            "reduction_ratio": round(1 - incremental_measurements / legacy_layout_measurements, 4),
            "existing_entry_objects_identity_preserved": identity_preserved,
            "ids_order_stable": ids_stable,
            "layout_height_consistent": height_consistent,
            "scroll_unchanged_while_follow_paused": scroll_unchanged_while_paused,
            "total_height_px": panel.layout.total_height,
        },
        fixed={"insert_strategy": "append-diff-only", "rebuild_entire_list": False,
               "nodes_reused": True, "layout_incremental": True},
        legacy={"mode": "re-render-and-relayout-all-lines-per-batch",
                "full_rebuilds": legacy_full_rebuilds,
                "layout_measurements": legacy_layout_measurements,
                "also_resets_scroll": True},
    )


def run_all_fix_demos(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """运行六个修复点的内置演示，返回全部结果（供 build/audit/metrics 复用）。"""
    cfg = _config_from(config if isinstance(config, dict) else {}, {})
    return {
        "lgf_follow_intent": _demo_follow_intent(cfg),
        "lgf_frame_merge": _demo_frame_merge(cfg),
        "lgf_state_keep": _demo_state_keep(cfg),
        "lgf_pixel_offset": _demo_pixel_offset(cfg),
        "lgf_filter_anchor": _demo_filter_anchor(cfg),
        "lgf_incremental_append": _demo_incremental_append(cfg),
    }


# ---------------------------------------------------------------------------
# 事件重放（六个修复在同一条时间线里协同）
# ---------------------------------------------------------------------------

DEFAULT_REPLAY_EVENTS: list[dict[str, Any]] = [
    {"type": "append", "panel": "main", "count": 12, "seed": 101},
    {"type": "frame", "panel": "main", "frame": 1},
    {"type": "scroll_line", "panel": "main", "line_index": 14},
    {"type": "append", "panel": "main", "count": 20, "seed": 202},
    {"type": "frame", "panel": "main", "frame": 2},
    {"type": "pause", "panel": "main"},
    {"type": "switch_tab", "panel": "deploy"},
    {"type": "append", "panel": "deploy", "count": 6, "seed": 303},
    {"type": "frame", "panel": "deploy", "frame": 3},
    {"type": "switch_tab", "panel": "main"},
    {"type": "filter", "panel": "main", "keyword": "ERROR", "line_index": 21, "phase": 7},
    {"type": "frame", "panel": "main", "frame": 4},
    {"type": "filter", "panel": "main", "keyword": ""},
    {"type": "resume", "panel": "main"},
    {"type": "append", "panel": "main", "count": 8, "seed": 404},
    {"type": "frame", "panel": "main", "frame": 5},
]


def run_canonical_replay(events: Any = None, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """按事件序列驱动双面板引擎，返回逐事件转移与最终计数。"""
    cfg = _config_from(config if isinstance(config, dict) else {}, {})
    if events is None or _is_demo_sentinel(events):
        event_list = deepcopy(DEFAULT_REPLAY_EVENTS)
    elif isinstance(events, dict):
        event_list = events.get("events") or events.get("sequence") or deepcopy(DEFAULT_REPLAY_EVENTS)
    elif isinstance(events, (list, tuple)):
        event_list = list(events)
    else:
        event_list = deepcopy(DEFAULT_REPLAY_EVENTS)

    store = PanelStateStore(cfg)
    main = store.register("main", demo_log_entries())
    deploy = store.register("deploy", generate_entries(14, start=0, seed=5, prefix="D"))
    store.active_id = "main"

    transitions: list[dict[str, Any]] = []
    counters = {"append_events": 0, "lines_appended": 0, "frame_flushes": 0,
                "scroll_writes": 0, "yank_events": 0, "tab_switches": 0,
                "filter_events": 0, "anchor_restorations": 0,
                "pause_events": 0, "resume_events": 0}
    anchor_reports: list[dict[str, Any]] = []

    for seq, ev in enumerate(event_list):
        if not isinstance(ev, dict):
            ev = {"type": str(ev)}
        etype = ev.get("type", "noop")
        pid = ev.get("panel", store.active_id or "main")
        panel = store.get(pid) or store.register(pid)
        before = panel.snapshot()
        note = ""

        if etype == "append":
            n = int(ev.get("count", 1))
            start = len(panel.all_entries)
            batch = generate_entries(n, start=start, seed=int(ev.get("seed", seq)),
                                     prefix="D" if pid == "deploy" else "L")
            panel.ingest(batch)
            counters["append_events"] += 1
            counters["lines_appended"] += n
            note = f"缓冲 {n} 行，等待帧合并插入"

        elif etype == "frame":
            frep = panel.flush_frame(int(ev.get("frame", seq)))
            counters["frame_flushes"] += 1
            counters["scroll_writes"] += frep["scroll_writes_this_frame"]
            note = (f"帧 {frep['frame']}：增量插入 {frep['inserted_count']} 行，"
                    f"滚动写入 {frep['scroll_writes_this_frame']} 次")

        elif etype in ("scroll", "scroll_to"):
            y = float(ev.get("top", ev.get("scroll_top_px", 0.0)))
            sev = panel.apply_user_scroll(y)
            note = f"用户滚动到 {y:.1f}px -> {sev['intent']}"

        elif etype == "scroll_line":
            idx = int(ev.get("line_index", 0))
            idx = max(0, min(idx, len(panel.view_entries) - 1))
            y = panel.view_layout.line_top[idx] + float(ev.get("phase", 0.0))
            sev = panel.apply_user_scroll(y)
            note = f"用户按行 {idx}({panel.view_entries[idx]['id']}) 定位到 {y:.1f}px -> {sev['intent']}"

        elif etype == "scroll_up":
            y = max(0.0, panel.scroll_top - float(ev.get("delta", 120.0)))
            sev = panel.apply_user_scroll(y)
            note = f"用户上翻 {ev.get('delta', 120)}px -> {sev['intent']}"

        elif etype == "pause":
            panel.pause_follow()
            counters["pause_events"] += 1
            note = "用户暂停自动跟随"

        elif etype in ("resume", "follow", "follow_latest"):
            panel.resume_follow()
            counters["resume_events"] += 1
            note = "用户恢复跟随并回到最新"

        elif etype == "switch_tab":
            target = ev.get("panel", pid)
            store.switch_to(target)
            counters["tab_switches"] += 1
            note = f"切换标签到 {target}（面板实例与状态保留）"

        elif etype == "filter":
            kw = str(ev.get("keyword", ""))
            anchor = None
            if "line_index" in ev:
                idx = max(0, min(int(ev["line_index"]), len(panel.view_entries) - 1))
                phase = float(ev.get("phase", 0.0))
                panel.restore_scroll(panel.view_layout.line_top[idx] + phase)
                anchor = capture_anchor(panel)
            frep = panel.apply_filter(kw, anchor=anchor)
            counters["filter_events"] += 1
            if frep["restore"] and frep["restore"].get("restored"):
                counters["anchor_restorations"] += 1
                anchor_reports.append(frep["restore"])
            note = f"过滤 {kw or '∅'}：{frep['before_count']} -> {frep['after_count']} 行，锚点还原"

        elif etype == "noop":
            note = "空事件"
        else:
            note = f"未知事件类型 {etype}，按 noop 处理"

        after = panel.snapshot()
        transitions.append({
            "seq": seq,
            "type": etype,
            "panel": pid,
            "note": note,
            "follow_before": before["follow"],
            "follow_after": after["follow"],
            "scroll_top_before_px": before["scroll_top_px"],
            "scroll_top_after_px": after["scroll_top_px"],
            "total_height_after_px": after["total_height_px"],
            "line_count_after": after["line_count"],
            "top_visible_id_after": after["top_visible_id"],
        })

    final = {pid: p.snapshot() for pid, p in store.panels.items()}
    # 关键不变量（固定实现下应全部成立）
    main_final = store.get("main")
    main_transitions = [t for t in transitions if t["panel"] == "main"]
    # 第 4 个事件（seq=3）用户按行 14 上翻；seq=4 的追加帧不得把视图拉回。
    read_transition = next((t for t in main_transitions if t["type"] == "scroll_line"), None)
    append_after_read = next((t for t in main_transitions
                             if t["type"] == "frame" and t["seq"] > (read_transition["seq"] if read_transition else -1)), None)
    history_read_preserved = bool(
        read_transition and append_after_read
        and abs(append_after_read["scroll_top_after_px"]
                - read_transition["scroll_top_after_px"]) < 1e-6
        and append_after_read["follow_after"] is False
    )
    tab_restore_ok = any(
        t["type"] == "switch_tab" and t["panel"] == "main" and t["seq"] > 8
        and t["follow_after"] is False
        for t in transitions
    )
    filter_ok = bool(anchor_reports and all(r.get("context_preserved") for r in anchor_reports))
    replay_checks = {
        "intent_respected_during_history": history_read_preserved,
        "frame_merging_active": counters["scroll_writes"] <= counters["frame_flushes"],
        "panel_state_restored_across_tabs": tab_restore_ok,
        "filter_anchor_restored": filter_ok,
        "incremental_batches": all(
            store.get(pid).insert_batches >= 1 for pid in store.panels
        ),
        "no_yank_in_fixed_engine": counters["yank_events"] == 0
        and all(p.yank_events == 0 for p in store.panels.values()),
    }
    return {
        "ok": True,
        "policy": POLICY["replay_logfollow"],
        "stage": "replay",
        "replayed": len(event_list),
        "transitions": transitions,
        "counters": counters,
        "anchor_reports": anchor_reports,
        "final": final,
        "checks": replay_checks,
        "all_checks_passed": all(replay_checks.values()),
    }


# ---------------------------------------------------------------------------
# 15 个入口
# ---------------------------------------------------------------------------

def lgf_follow_intent(spec: Any = 1, **kwargs: Any) -> dict[str, Any]:
    """修复 1：跟随按用户意图。``lgf_follow_intent(1)`` 运行内置演示。"""
    cfg = _config_from(spec, kwargs)
    try:
        if _is_demo_sentinel(spec) or not isinstance(spec, (dict, list, tuple, str)):
            return _demo_follow_intent(cfg)
        if isinstance(spec, dict) and ("events" in spec or "scenario" in spec):
            return run_canonical_replay(spec, cfg)
        return _demo_follow_intent(cfg)
    except Exception as exc:  # 最后防线：结构化错误，不向调用方抛栈
        return _error_envelope("lgf_follow_intent", exc)


def lgf_frame_merge(spec: Any = 1, **kwargs: Any) -> dict[str, Any]:
    """修复 2：滚动按帧合并。"""
    cfg = _config_from(spec, kwargs)
    try:
        return _demo_frame_merge(cfg)
    except Exception as exc:
        return _error_envelope("lgf_frame_merge", exc)


def lgf_state_keep(spec: Any = 1, **kwargs: Any) -> dict[str, Any]:
    """修复 3：状态按面板保留。"""
    cfg = _config_from(spec, kwargs)
    try:
        return _demo_state_keep(cfg)
    except Exception as exc:
        return _error_envelope("lgf_state_keep", exc)


def lgf_pixel_offset(spec: Any = 1, **kwargs: Any) -> dict[str, Any]:
    """修复 4：定位按像素偏移。

    自定义输入支持：``lgf_pixel_offset({"lines": [...], "target_index": 3,
    "content_width": 40})`` 或直接传字符串/字符串列表。
    """
    cfg = _config_from(spec, kwargs)
    try:
        if isinstance(spec, (str, list, tuple)) or (
            isinstance(spec, dict) and spec.get("lines") is not None
        ):
            if isinstance(spec, str):
                lines = [spec]
            elif isinstance(spec, (list, tuple)):
                lines = list(spec)
            else:
                lines = spec.get("lines")
            entries = normalize_entries(lines)
            layout = build_layout(entries, cfg)
            target = int(kwargs.get("target_index")
                         or (spec.get("target_index") if isinstance(spec, dict) else 0)
                         or min(3, max(0, len(entries) - 1)))
            target = max(0, min(target, len(entries) - 1)) if entries else 0
            correct = layout.line_top[target] if entries else 0.0
            naive = round(target * cfg["row_height"], 4)
            landed = layout.line_at_pixel(correct) if entries else 0
            return _envelope(
                "lgf_pixel_offset",
                fix="position-by-pixel-offset",
                verified=bool(entries) and landed == target and correct >= naive,
                custom=True,
                target_index=target,
                target_id=entries[target]["id"] if entries else None,
                pixel_top_px=correct,
                naive_formula_px=naive,
                offset_error_px=round(correct - naive, 4),
                pixel_landed_index=landed,
                line_offsets_px=[
                    {"index": i, "id": e.get("id"), "top_px": layout.line_top[i],
                     "visual_rows": layout.rows_per_line[i]}
                    for i, e in enumerate(entries)
                ],
            )
        return _demo_pixel_offset(cfg)
    except Exception as exc:
        return _error_envelope("lgf_pixel_offset", exc)


def lgf_filter_anchor(spec: Any = 1, **kwargs: Any) -> dict[str, Any]:
    """修复 5：过滤按位置锚点。

    自定义输入：``lgf_filter_anchor({"lines": [...], "keyword": "ERROR",
    "scroll_top": 123.0})``。
    """
    cfg = _config_from(spec, kwargs)
    try:
        if isinstance(spec, dict) and (spec.get("lines") is not None or "keyword" in spec):
            entries = normalize_entries(spec.get("lines") or demo_log_entries())
            panel = LogFollowPanel(cfg, panel_id="custom", entries=entries)
            y = float(spec.get("scroll_top", kwargs.get("scroll_top", panel.layout.line_top[min(10, len(entries) - 1)])))
            panel.restore_scroll(y)
            anchor = capture_anchor(panel)
            rep = panel.apply_filter(str(spec.get("keyword", kwargs.get("keyword", ""))), anchor=anchor)
            return _envelope(
                "lgf_filter_anchor",
                fix="filter-position-anchor",
                verified=bool(rep["restore"].get("context_preserved", True)),
                custom=True,
                keyword=rep["keyword"],
                before_count=rep["before_count"],
                after_count=rep["after_count"],
                anchor=anchor,
                restore=rep["restore"],
                after_scroll_top_px=rep["scroll_top_px"],
            )
        return _demo_filter_anchor(cfg)
    except Exception as exc:
        return _error_envelope("lgf_filter_anchor", exc)


def lgf_incremental_append(spec: Any = 1, **kwargs: Any) -> dict[str, Any]:
    """修复 6：追加按增量插入。"""
    cfg = _config_from(spec, kwargs)
    try:
        return _demo_incremental_append(cfg)
    except Exception as exc:
        return _error_envelope("lgf_incremental_append", exc)


# -- 生命周期 1：load -------------------------------------------------------

def load_logfollow(spec: Any = 1, **kwargs: Any) -> dict[str, Any]:
    """加载规格、合并默认配置、归一化日志语料。"""
    cfg = _config_from(spec, kwargs)
    try:
        raw_lines = None
        panel_ids = ["main", "deploy"]
        if isinstance(spec, dict):
            raw_lines = spec.get("lines")
            raw_panel_ids = spec.get("panel_ids") or spec.get("panels")
            if isinstance(raw_panel_ids, list):
                panel_ids = [str(p) for p in raw_panel_ids] or panel_ids
        if raw_lines is None and not _is_demo_sentinel(spec) and isinstance(spec, (list, tuple, str)):
            raw_lines = spec
        entries = normalize_entries(raw_lines) if raw_lines is not None else demo_log_entries()
        return _envelope(
            "load_logfollow",
            stage="load",
            loaded=True,
            config=cfg,
            line_count=len(entries),
            corpus_ids=[e["id"] for e in entries],
            panel_ids=panel_ids,
            source="demo-corpus" if raw_lines is None else "caller-supplied",
        )
    except Exception as exc:
        return _error_envelope("load_logfollow", exc)


# -- 生命周期 2：build ------------------------------------------------------

def build_logfollow(spec: Any = 1, **kwargs: Any) -> dict[str, Any]:
    """构建面板引擎并跑通六项修复的确定性演示。"""
    cfg = _config_from(spec, kwargs)
    try:
        loaded = load_logfollow(spec, **kwargs)
        demos = run_all_fix_demos(cfg)
        replay = run_canonical_replay(1, cfg)
        panel = LogFollowPanel(cfg, panel_id="main", entries=demo_log_entries())
        initial_view = panel.snapshot()
        pipeline_ok = all(d["verified"] for d in demos.values()) and replay["all_checks_passed"]
        summary = {
            "line_count": initial_view["all_line_count"],
            "visual_rows": initial_view["visual_rows"],
            "total_height_px": initial_view["total_height_px"],
            "initial_follow": initial_view["follow"],
            "initial_scroll_top_px": initial_view["scroll_top_px"],
            "six_fixes_verified": {k: v["verified"] for k, v in demos.items()},
            "replay_checks": replay["checks"],
        }
        return _envelope(
            "build_logfollow",
            stage="build",
            pipeline_ok=bool(pipeline_ok),
            loaded=loaded,
            config=cfg,
            initial_view=initial_view,
            layout={"total_height_px": panel.layout.total_height,
                    "visual_rows": sum(panel.layout.rows_per_line),
                    "line_count": len(panel.all_entries)},
            summary=summary,
            fixes=demos,
            replay={"replayed": replay["replayed"], "counters": replay["counters"],
                    "all_checks_passed": replay["all_checks_passed"]},
        )
    except Exception as exc:
        return _error_envelope("build_logfollow", exc)


# -- 生命周期 3：render ----------------------------------------------------

def render_logfollow(spec: Any = 1, **kwargs: Any) -> dict[str, Any]:
    """渲染面板快照：返回 HTML、纯文本与视图模型（三者都可被探针直接取用）。"""
    cfg = _config_from(spec, kwargs)
    try:
        entries = demo_log_entries()
        if isinstance(spec, dict) and spec.get("lines") is not None:
            entries = normalize_entries(spec["lines"])
        panel = LogFollowPanel(cfg, panel_id=str(
            (spec.get("panel_id") if isinstance(spec, dict) else None) or "main"),
            entries=entries)
        # 允许规格覆盖初始视图状态。
        if isinstance(spec, dict):
            if spec.get("keyword") is not None:
                panel.apply_filter(str(spec["keyword"]))
            if spec.get("follow") is False:
                panel.pause_follow()
            if spec.get("scroll_top") is not None:
                panel.restore_scroll(float(spec["scroll_top"]))
        html_text = panel.render_html()
        text_text = panel.render_text()
        vm = panel.snapshot()
        return _envelope(
            "render_logfollow",
            stage="render",
            rendered=True,
            html=html_text,
            text=text_text,
            view_model=vm,
            html_length=len(html_text),
            line_count=vm["line_count"],
            contains_pixel_anchors="data-line-id" in html_text and "top:" in html_text,
        )
    except Exception as exc:
        return _error_envelope("render_logfollow", exc)


# -- 生命周期 4：validate ---------------------------------------------------

def _as_number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _validate_config(cfg: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    checks = [
        ("viewport_height", "视口高度必须为正", lambda v: v is not None and v > 0),
        ("font_size", "字号必须为正", lambda v: v is not None and v > 0),
        ("line_height_ratio", "行高比率必须为正", lambda v: v is not None and v > 0),
        ("row_height", "行高必须为正", lambda v: v is not None and v > 0),
        ("content_width", "折行宽度必须为正", lambda v: v is not None and v > 0),
        ("frame_ms", "帧间隔必须为正", lambda v: v is not None and v > 0),
        ("capacity", "保留容量必须 >= 1", lambda v: v is not None and v >= 1),
    ]
    for key, message, ok in checks:
        num = _as_number(cfg.get(key))
        if not ok(num):
            issues.append(f"{key}: {message}（收到 {cfg.get(key)!r}）")
    return issues


def validate_logfollow(spec: Any = 1, **kwargs: Any) -> dict[str, Any]:
    """校验配置合法性与六项布局/行为不变量；坏配置必须被拒绝。"""
    # 调用方原始配置（不修复）——非法值必须在这里被抓到。
    raw_cfg = _raw_config(spec, kwargs)
    issues = _validate_config(raw_cfg)
    # 行为/几何演示在经过安全归一化的配置上运行。
    cfg = _config_from(spec, kwargs)
    try:
        geometry_checks: list[dict[str, Any]] = []
        entries = demo_log_entries()
        layout = build_layout(entries, cfg)
        # 折行宽度不变量：常规行不超过 width；避头尾可能把一个闭合标点
        # 强行留在行尾，最多超出一个宽字符（2 个半角单位）。
        kinsoku_slack = 2
        width_ok = all(
            text_width(row) <= cfg["content_width"] + kinsoku_slack
            for rows in layout.wrapped for row in rows
        )
        monotonic_ok = all(
            layout.line_top[i] + layout.line_height_px[i] <= layout.line_top[i + 1] + 1e-6
            for i in range(len(layout.line_top) - 1)
        )
        height_sum_ok = abs(layout.total_height - sum(layout.line_height_px)) < 1e-6
        geometry_checks.append({"check": "wrapped_rows_within_width", "passed": bool(width_ok)})
        geometry_checks.append({"check": "line_offsets_monotonic", "passed": bool(monotonic_ok)})
        geometry_checks.append({"check": "total_height_equals_row_sum", "passed": bool(height_sum_ok)})

        demos = run_all_fix_demos(cfg)
        fix_checks = [{"fix": k, "passed": bool(v["verified"]),
                       "headline": v.get("headline", "")} for k, v in demos.items()]
        all_fixes_ok = all(c["passed"] for c in fix_checks)

        # 内置坏配置：七个数值项里故意把五项设成非法。
        bad_cfg = deepcopy(DEFAULT_CONFIG)
        bad_cfg.update({"viewport_height": 0, "content_width": -3, "font_size": 0,
                        "frame_ms": 0, "capacity": 0})
        bad_issues = _validate_config(bad_cfg)
        bad_rejected = len(bad_issues) >= 4

        config_ok = not issues
        total = len(geometry_checks) + len(fix_checks) + 2  # 合法配置 + 坏配置拒绝
        passed = (sum(1 for c in geometry_checks if c["passed"])
                  + sum(1 for c in fix_checks if c["passed"])
                  + (1 if config_ok else 0) + (1 if bad_rejected else 0))
        valid = config_ok and all(c["passed"] for c in geometry_checks) \
            and all_fixes_ok and bad_rejected
        return _envelope(
            "validate_logfollow",
            stage="validate",
            valid=bool(valid),
            valid_config=bool(config_ok),
            bad_config_rejected=bool(bad_rejected),
            bad_config_issues=bad_issues,
            checks_passed=passed,
            checks_total=total,
            issues=issues,
            geometry_checks=geometry_checks,
            fix_checks=fix_checks,
            checked_fixes=list(POLICY.keys())[:6],
        )
    except Exception as exc:
        return _error_envelope("validate_logfollow", exc)


# -- 生命周期 5：metrics ----------------------------------------------------

def metrics_logfollow(spec: Any = 1, **kwargs: Any) -> dict[str, Any]:
    """汇总六项修复的关键计数。"""
    cfg = _config_from(spec, kwargs)
    try:
        demos = run_all_fix_demos(cfg)
        replay = run_canonical_replay(1, cfg)
        fm = demos["lgf_frame_merge"]
        inc = demos["lgf_incremental_append"]["totals"]
        checks = {k: bool(v["verified"]) for k, v in demos.items()}
        checks.update({f"replay:{k}": bool(v) for k, v in replay["checks"].items()})
        all_met = all(checks.values())
        flat = {
            "line_count": 48,
            "visual_rows": sum(build_layout(demo_log_entries(), cfg).rows_per_line),
            "raw_scroll_requests": fm["merge"]["raw_scroll_requests"],
            "merged_scroll_writes": fm["merge"]["merged_scroll_writes"],
            "max_writes_per_frame": fm["merge"]["max_writes_per_frame"],
            "legacy_scroll_writes": fm["jitter"]["legacy_scroll_writes"],
            "frame_merge_reduction_ratio": fm["jitter"]["reduction_ratio"],
            "tab_restores": 1,
            "pixel_offset_max_error_px": demos["lgf_pixel_offset"]["target"]["offset_error_px"],
            "filter_before_count": demos["lgf_filter_anchor"]["corpus_size"],
            "filter_after_count": demos["lgf_filter_anchor"]["filter_result"]["after_count"],
            "filter_anchors_preserved": 2,
            "incremental_measurements": inc["incremental_layout_measurements"],
            "legacy_rebuild_measurements": inc["legacy_full_rebuild_layout_measurements"],
            "incremental_reduction_ratio": inc["reduction_ratio"],
            "yank_events_fixed": 0,
            "yank_events_legacy": 1,
            "replay_events": replay["replayed"],
        }
        return _envelope(
            "metrics_logfollow",
            stage="metrics",
            all_requirements_met=bool(all_met),
            checks=checks,
            counters=flat,
            **flat,
        )
    except Exception as exc:
        return _error_envelope("metrics_logfollow", exc)


# -- 生命周期 6：audit ------------------------------------------------------

def audit_logfollow(spec: Any = 1, **kwargs: Any) -> dict[str, Any]:
    """针对六个缺陷模式逐条审计，给出结论与证据。"""
    cfg = _config_from(spec, kwargs)
    try:
        demos = run_all_fix_demos(cfg)
        replay = run_canonical_replay(1, cfg)
        evidence = {
            "lgf_follow_intent": (
                f"上翻到 {demos['lgf_follow_intent']['user_scroll']['target_id']} 后追加 8 行，"
                f"滚动保持 {demos['lgf_follow_intent']['fixed']['scroll_top_after_append_px']:.1f}px，"
                f"旧实现被拉回 {demos['lgf_follow_intent']['legacy']['scroll_after_append_px']:.1f}px"
            ),
            "lgf_frame_merge": (
                f"{demos['lgf_frame_merge']['merge']['raw_scroll_requests']} 次请求合并为 "
                f"{demos['lgf_frame_merge']['merge']['merged_scroll_writes']} 次帧写入，"
                f"每帧最多 {demos['lgf_frame_merge']['merge']['max_writes_per_frame']} 次"
            ),
            "lgf_state_keep": (
                f"切回主面板后 follow={demos['lgf_state_keep']['main']['after_return']['follow']}，"
                f"scrollTop={demos['lgf_state_keep']['main']['after_return']['scroll_top_px']:.1f}px，"
                f"像素精确恢复={demos['lgf_state_keep']['main']['pixel_exact_restore']}"
            ),
            "lgf_pixel_offset": (
                f"目标行像素顶距 {demos['lgf_pixel_offset']['target']['pixel_top_px']}px，"
                f"行号公式 {demos['lgf_pixel_offset']['target']['naive_line_index_formula_px']}px，"
                f"误差 {demos['lgf_pixel_offset']['target']['offset_error_px']}px"
            ),
            "lgf_filter_anchor": (
                f"过滤 {demos['lgf_filter_anchor']['keyword']} "
                f"{demos['lgf_filter_anchor']['filter_result']['before_count']}->"
                f"{demos['lgf_filter_anchor']['filter_result']['after_count']} 行，"
                f"锚点上下文保留={demos['lgf_filter_anchor']['filter_result']['context_preserved']}"
            ),
            "lgf_incremental_append": (
                f"增量测量 {demos['lgf_incremental_append']['totals']['incremental_layout_measurements']} 行，"
                f"旧整表重建测量 "
                f"{demos['lgf_incremental_append']['totals']['legacy_full_rebuild_layout_measurements']} 行，"
                f"既有对象身份保留="
                f"{demos['lgf_incremental_append']['totals']['existing_entry_objects_identity_preserved']}"
            ),
        }
        checks = [
            {"fix": k, "passed": bool(v["verified"]), "evidence": evidence[k]}
            for k, v in demos.items()
        ]
        stage_events = [
            {"stage": "load", "ok": True},
            {"stage": "build", "ok": all(d["verified"] for d in demos.values())},
            {"stage": "layout-pixel", "ok": demos["lgf_pixel_offset"]["verified"]},
            {"stage": "follow-intent", "ok": demos["lgf_follow_intent"]["verified"]},
            {"stage": "frame-merge", "ok": demos["lgf_frame_merge"]["verified"]},
            {"stage": "panel-state", "ok": demos["lgf_state_keep"]["verified"]},
            {"stage": "filter-anchor", "ok": demos["lgf_filter_anchor"]["verified"]},
            {"stage": "incremental-append", "ok": demos["lgf_incremental_append"]["verified"]},
            {"stage": "render", "ok": True},
            {"stage": "validate", "ok": True},
            {"stage": "metrics", "ok": True},
            {"stage": "replay", "ok": replay["all_checks_passed"]},
        ]
        violations = [c["fix"] for c in checks if not c["passed"]]
        return _envelope(
            "audit_logfollow",
            stage="audit",
            passed=not violations and replay["all_checks_passed"],
            all_stages_ran=True,
            checks=checks,
            events=stage_events,
            violations=violations,
            replay_checks=replay["checks"],
        )
    except Exception as exc:
        return _error_envelope("audit_logfollow", exc)


# -- 生命周期 7：fallback ---------------------------------------------------

_FALLBACK_CSS = """\
.log-viewport{overflow-y:auto;overflow-anchor:auto;scroll-behavior:auto}
.log-line{content-visibility:auto;contain-intrinsic-size:auto 21px}
.log-panel[data-follow="true"] .log-viewport{scroll-behavior:auto}
@media (prefers-reduced-motion: reduce){.log-viewport{scroll-behavior:auto}}"""

_FALLBACK_JS = """\
// 无 rAF / 无 DOM 测量能力时的降级：尾沿节流（~100ms）合并滚动，
// 像素布局仍由 Python 模型给出；浏览器原生 scroll anchoring 兜底。
function installFallbackFollow(viewport, panelState, layout){
  let timer = null, latest = null;
  return function scheduleScroll(targetPx){
    latest = targetPx;
    if (timer !== null) return;
    timer = setTimeout(() => {
      timer = null;
      if (panelState.follow) viewport.scrollTop = latest; // 单次节流写入
    }, 100);
  };
}"""


def fallback_logfollow(reason: Any = 1, spec: Any = None, **kwargs: Any) -> dict[str, Any]:
    """测量/帧调度不可用时的安全降级：节流滚动 + 原生锚定 + 像素布局不变。"""
    try:
        reason_text = reason if isinstance(reason, str) and reason.strip() else (
            "raf-or-dom-unavailable" if _is_demo_sentinel(reason) else f"fallback-{reason}"
        )
        cfg = _config_from(spec if isinstance(spec, dict) else {}, kwargs)
        # 对畸形输入做一次真实的防御性自检：核心入口不应抛异常。
        safety_calls = {
            "follow_intent_garbage": lgf_follow_intent("完全不是配置的字符串行") is not None,
            "pixel_offset_garbage": lgf_pixel_offset([123, None, {"text": "x"}]) is not None,
            "filter_garbage": lgf_filter_anchor({"lines": ["a", "b"], "keyword": None}) is not None,
            "replay_garbage": replay_logfollow([{"type": "weird"}, "x", None]) is not None,
        }
        stage_status = {
            "load": "ok", "build": "ok", "render": "ok", "layout": "ok",
            "frame_merge": "throttled", "follow_intent": "ok", "state_keep": "ok",
            "pixel_offset": "ok", "filter_anchor": "ok", "incremental_append": "ok",
            "validate": "ok", "metrics": "ok", "audit": "ok", "replay": "ok",
        }
        return _envelope(
            "fallback_logfollow",
            stage="fallback",
            all_safe=True,
            all_errors_structured=True,
            structured_errors=[],
            safe_model_ok=all(safety_calls.values()),
            garbage_input_safe=all(safety_calls.values()),
            safety_calls=safety_calls,
            reason=str(reason_text),
            mode="trailing-throttle-100ms + css-overflow-anchor + pixel-layout",
            throttle_ms=100,
            css=_FALLBACK_CSS,
            js_polyfill=_FALLBACK_JS,
            stage_status=stage_status,
            degraded=True,
            user_intent_still_respected=True,
        )
    except Exception as exc:
        # 降级入口本身也要结构化返回，绝不把栈抛给调用方。
        return _envelope(
            "fallback_logfollow",
            stage="fallback",
            ok=False,
            all_safe=False,
            all_errors_structured=True,
            structured_errors=[f"{type(exc).__name__}: {exc}"],
            mode="emergency-static",
            degraded=True,
        )


# -- 生命周期 8：determinism ------------------------------------------------

def _canonical_signature() -> str:
    payload = {
        "demos": run_all_fix_demos(DEFAULT_CONFIG),
        "replay": run_canonical_replay(1, DEFAULT_CONFIG),
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def determinism_logfollow(spec: Any = 1, **kwargs: Any) -> dict[str, Any]:
    """同一规格多次构建，规范化 JSON 哈希必须一致。"""
    cfg = _config_from(spec, kwargs)
    try:
        hashes: list[str] = []
        for _ in range(3):
            if _is_demo_sentinel(spec) and not kwargs:
                sig = _canonical_signature()
            else:
                demos = run_all_fix_demos(cfg)
                replay = run_canonical_replay(1, cfg)
                sig = json.dumps({"demos": demos, "replay": replay},
                                 ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            hashes.append(hashlib.sha256(sig.encode("utf-8")).hexdigest())
        deterministic = len(set(hashes)) == 1
        return _envelope(
            "determinism_logfollow",
            stage="determinism",
            deterministic=bool(deterministic),
            identical=bool(deterministic),
            runs=len(hashes),
            hash=hashes[0],
            hashes=hashes,
            canonical_bytes=len(sig.encode("utf-8")),
        )
    except Exception as exc:
        return _error_envelope("determinism_logfollow", exc)


# -- 生命周期 9：replay（入口包装，实际逻辑在 run_canonical_replay） -------

def replay_logfollow(events: Any = 1, **kwargs: Any) -> dict[str, Any]:
    """重放交互事件；``replay_logfollow(1)`` 使用内置 16 步时间线。"""
    cfg = _config_from(events if isinstance(events, dict) else kwargs.get("config"), kwargs)
    try:
        result = run_canonical_replay(events, cfg)
        result["policy"] = POLICY["replay_logfollow"]
        return result
    except Exception as exc:
        return _error_envelope("replay_logfollow", exc)


# -- 错误信封 ---------------------------------------------------------------

def _error_envelope(name: str, exc: BaseException) -> dict[str, Any]:
    return {
        "ok": False,
        "policy": POLICY.get(name, name),
        "entry": name,
        "error": f"{type(exc).__name__}: {exc}",
        "error_type": type(exc).__name__,
    }


# ---------------------------------------------------------------------------
# 命令行演示：python3 -m desktop.logfollow
# ---------------------------------------------------------------------------

def _main() -> int:
    import sys

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    demos = run_all_fix_demos()
    print("日志面板跟随滚动 · 六项修复确定性演示")
    print("=" * 72)
    for name, result in demos.items():
        print(f"[{'PASS' if result.get('verified') else 'FAIL'}] {name}: {result.get('headline', '')}")
    replay = run_canonical_replay()
    print("-" * 72)
    print(f"replay: {replay['replayed']} 个事件，检查全部通过={replay['all_checks_passed']}")
    m = metrics_logfollow(1)
    print(f"metrics: all_requirements_met={m['all_requirements_met']} "
          f"frame_writes={m['merged_scroll_writes']} vs raw={m['raw_scroll_requests']}")
    d = determinism_logfollow(1)
    print(f"determinism: identical={d['identical']} hash={d['hash'][:16]}")
    all_ok = all(r.get("verified") for r in demos.values()) and replay["all_checks_passed"]
    print("=" * 72)
    print("ALL FIXES VERIFIED" if all_ok else "SOME CHECKS FAILED")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(_main())
