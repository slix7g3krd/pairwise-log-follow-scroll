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
