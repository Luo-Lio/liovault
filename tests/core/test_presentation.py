"""面向用户的错误与任务快照不暴露版本编号或内部路径。"""

import pytest

from core.library.presentation import summarize_failures, user_safe_text


def test_user_safe_text_hides_version_tokens_and_internal_generation_paths():
    """相对或绝对内部版本路径统一替换，普通提示保留。"""
    assert user_safe_text("当前版本 g0052 校验失败") == "当前版本 当前版本 校验失败"
    assert user_safe_text("读取 generations/tskx/g0052/index.json 失败") == "读取 当前游戏资料 失败"
    assert user_safe_text(r"E:\library\derived\dotabyss\g0007\catalog.json 无法读取") == "当前游戏资料 无法读取"
    assert user_safe_text("已有任务在跑") == "已有任务在跑"
    assert user_safe_text("") == ""


def test_summarize_failures_caps_count_and_item_length():
    """缺文件清单再长，异常与 stderr 也只拿到有上限的摘要。"""
    failures = [f"缺文件:条目 {index} -> assets/{index}.png" for index in range(500)]
    text = summarize_failures(failures, limit=3, item_chars=12)
    assert "缺文件:条目 0" in text
    assert "另有 497 条" in text
    assert "共 500 条" in text
    assert "\n" not in text
    assert len(text) <= 3 * 13 + 40


def test_summarize_failures_keeps_short_lists_and_empty_fallback():
    """短清单原样拼接；空清单给出可读兜底。"""
    assert summarize_failures(["缺文件: a", "字节数不符: b"]) == "缺文件: a; 字节数不符: b"
    assert summarize_failures([]) == "未知错误"


def test_summarize_failures_clips_one_long_item():
    """单条超长时也要截断，避免一个条目撑爆输出。"""
    assert summarize_failures(["x" * 100], item_chars=10) == "x" * 10 + "…"


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_summarize_failures_rejects_bad_limit(limit):
    """条数上限必须是正整数。"""
    with pytest.raises(ValueError):
        summarize_failures(["x"], limit=limit)


@pytest.mark.parametrize("item_chars", [0, -1, False, 2.5])
def test_summarize_failures_rejects_bad_item_chars(item_chars):
    """单条长度上限必须是正整数。"""
    with pytest.raises(ValueError):
        summarize_failures(["x"], item_chars=item_chars)
