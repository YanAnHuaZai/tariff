#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全网并入 + 新增/补录分流的回归测试（纯离线，不联网）。"""
import importlib.util
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("bs", os.path.join(ROOT, "scripts", "build_site.py"))
bs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bs)

FAIL = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ((" :: " + str(extra)) if not cond else ""))
    if not cond:
        FAIL.append(name)


def item(name, pid, area, launch="2025年3月1日"):
    return {"name": name, "fields": {"方案编号": pid, "适用地区": area,
                                      "上线日期": launch, "下线日期": ""}}


def test_merge():
    bj = [item("北京专属", "1001", "北京")]
    q = [item("北京专属", "1001", "北京"),          # 同名同号：不重复并入
         item("全网适用北京", "2001", "安徽、北京"),   # 适用含北京：并入
         item("全网通用", "2002", "000"),           # 适用地区空值：并入（官网全网资费可见）
         item("仅湖南", "2003", "湖南")]            # 只限他省：不并入
    out = bs.merge_qw_into_section("beijing", bj, q)
    names = [x["name"] for x in out]
    check("同名去重", names.count("北京专属") == 1, names)
    check("含北京并入", "全网适用北京" in names, names)
    check("空适用地区并入", "全网通用" in names, names)
    check("他省专属不并入", "仅湖南" not in names, names)
    check("总数", len(out) == 3, len(out))
    check("非目标板块不改动", bs.merge_qw_into_section("hunan", bj, q) == bj)


def test_split():
    now = "2026-11-30 10:00:00"
    fresh = item("刚上线", "3001", "北京", launch="2026年11月29日")
    back = item("老业务", "3002", "北京", launch="2025年3月1日")
    nod = item("无日期", "3003", "北京", launch="")
    f, b = bs.split_added_by_launch([fresh, back, nod], now)
    check("近期上线算新增", [x["name"] for x in f] == ["刚上线", "无日期"], [x["name"] for x in f])
    check("老业务算补录", [x["name"] for x in b] == ["老业务"], [x["name"] for x in b])


if __name__ == "__main__":
    test_merge()
    test_split()
    print("\n%s" % ("全部通过" if not FAIL else "失败 %d 项" % len(FAIL)))
    raise SystemExit(1 if FAIL else 0)
