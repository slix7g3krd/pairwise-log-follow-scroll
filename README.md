# pairwise-log-follow-scroll

## 领域

应用开发

## 主题

日志自动跟随滚动

## 说明

跟随按用户意图、滚动按帧合并、定位按像素偏移。

## 目录

- `desktop/__init__.py`
- `desktop/logfollow.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_logfollow.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。

## 实现与验证

`desktop/logfollow.py` 是六项修复的纯 Python 确定性模型（仅标准库），
每个入口 `fn(1)` 都运行内置演示并返回 JSON 可序列化的 `{ok, policy, ...}` 字典：

| 缺陷 | 修复入口 | 核心做法 |
| --- | --- | --- |
| 上翻历史被新日志强行拉回底部 | `lgf_follow_intent` | 滚动位置判定意图：贴底才武装跟随，上翻即解除，回底/点按钮重新武装 |
| 日志过快每行触发滚动、卡顿抖动 | `lgf_frame_merge` | `FrameBatcher` 按帧合并，一帧多次请求只写一次 `scrollTop` |
| 暂停跟随后切标签再回来状态重置、跳末尾 | `lgf_state_keep` | `PanelStateStore` 按 panel-id 保留跟随开关与像素位置，切换不重建 |
| 长行折行后按行号定位偏移 | `lgf_pixel_offset` | CJK 宽度测量 + 贪心折行，行顶按像素累计，`line_at_pixel` 二分定位 |
| 过滤重建列表后回到顶部丢上下文 | `lgf_filter_anchor` | 捕获顶部锚点行 + 视口内像素相位，重建后按新像素偏移还原，锚点缺失取最近幸存行 |
| 整表追加重建 | `lgf_incremental_append` | 缓冲按帧批量增量插入，只测量/挂载新行，旧节点对象与滚动位置不变 |

其余九个入口 `load/build/render/validate/metrics/audit/fallback/determinism/replay`
把六个场景串成端到端流水线；`render_logfollow(1)` 返回带像素定位
`data-line-id` 的 HTML、纯文本与视图模型。

验证命令：

```bash
python -m pytest -q                      # 自带 15 契约用例 + tests/test_logfollow_behavior.py 52 条行为用例
python -m desktop.logfollow              # 六项修复演示，全部通过时退出码 0
python3 /home/zhangfeng/feedback/logfollow_selfcheck/behavior_check.py  # 70 条独立行为自检
```

关键确定性数字（默认 14px 字号、1.5 行高比 = 21px 视觉行、64 半角宽）：
目标行 `L0022` 像素顶距 840px，行号公式仅 441px（偏移 399px）；
600 次逐行滚动请求按 12 帧合并为 12 次写入，同帧 500 次合并为 1 次；
ERROR 过滤 48 -> 6 行后锚点 `L0022` 连同 7px 相位还原到 49px；
增量布局测量 70 行 vs 旧整表重建累计 270 行。

