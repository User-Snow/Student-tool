# -*- coding: utf-8 -*-
"""Offline tests for chapter-quiz answer matching."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from study_guard.chaoxing import homework
from study_guard.common import quiz

BANK = []


def add(q, a):
    BANK.append({"q": quiz._norm(q), "a": a})


add("以下哪些属于基本数据类型", "AB")
add("冯诺依曼体系结构的五个部件不包括", "C")
add("C++ 中 main 函数的返回值类型是", "int")
add("进程和线程的区别说法正确的是", "C")
add("栈是先进后出的数据结构", "正确")
add("链表必须占用连续内存", "错误")


def test_single_choice():
    r = homework.quiz_match(
        BANK,
        "冯诺依曼体系结构的五个部件不包括？",
        ["A运算器", "B控制器", "C显示器", "D存储器"],
        "single",
    )
    assert r == 2


def test_multi_choice():
    r = homework.quiz_match(
        BANK,
        "以下哪些属于基本数据类型",
        ["A.int", "B.char", "C.数组"],
        "multi",
    )
    assert r == [0, 1]


def test_text_answer():
    r = homework.quiz_match(
        BANK,
        "C++ 中 main 函数的返回值类型是",
        ["A.void", "B.int", "C.float"],
        "single",
    )
    assert r == 1


def test_judge():
    assert homework.quiz_match(
        BANK, "栈是先进后出的数据结构", ["A.正确", "B.错误"], "judge") == 0
    assert homework.quiz_match(
        BANK, "链表必须占用连续内存", ["A.正确", "B.错误"], "judge") == 1


def test_unmatched():
    assert homework.quiz_match(BANK, "完全无关的题干 xyz", ["A.x", "B.y"], "single") is None


def test_qtype_detect():
    assert homework._qtype("1 [多选题]", "以下哪些") == "multi"
    assert homework._qtype("2 [判断题]", "对错") == "judge"
    assert homework._qtype("3", "填空题：请填写") == "fill"
    assert homework._qtype("4", "普通题干") == "single"


if __name__ == "__main__":
    test_single_choice()
    test_multi_choice()
    test_text_answer()
    test_judge()
    test_unmatched()
    test_qtype_detect()
    print("ALL HOMEWORK TESTS PASS")
