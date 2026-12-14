# -*- coding: utf-8 -*-
"""Offline tests for task-state storage and quiz-bank matching."""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from study_guard.common import quiz
from study_guard.common.store import Store


def test_store_persist_and_stats():
    path = os.path.join(tempfile.mkdtemp(), "state.json")
    st = Store(path)

    key = Store.key("111", "222", "333")
    assert not st.is_done(key)

    st.mark_done(key, "1.2 示例小节", "学习视频", 994.0)
    st.add_seconds(994.0)
    st.save()

    st2 = Store(path)
    assert st2.is_done(key)

    for _ in range(3):
        st2.mark_fail("111:222:444", "timeout", "title", "video")
    assert st2.fail_count("111:222:444") == 3

    st2.mark_skip("111:222:555", "测验", "章节测验", "quiz")
    stats = st2.stats()
    assert stats["done"] == 1
    assert stats["fail"] == 1
    assert stats["skip"] == 1


def test_quiz_match_single_multi_text():
    bank = [
        {"q": quiz._norm("冯诺依曼体系结构由哪五部分组成"), "a": "A"},
        {"q": quiz._norm("C++的main函数返回值类型"), "a": "int"},
        {"q": quiz._norm("以下哪些属于基本数据类型"), "a": "AB"},
    ]

    assert quiz.match(bank, "冯诺依曼体系结构由哪五部分组成？", ["运算器", "控制器"]) == 0
    assert quiz.match(bank, "C++的main函数返回值类型是", ["void", "int", "float"]) == 1
    assert quiz.match(bank, "以下哪些属于基本数据类型", ["int", "char", "数组"]) == [0, 1]
    assert quiz.match(bank, "完全无关的题干", ["a", "b"]) is None


if __name__ == "__main__":
    test_store_persist_and_stats()
    test_quiz_match_single_multi_text()
    print("ALL TESTS PASS")
