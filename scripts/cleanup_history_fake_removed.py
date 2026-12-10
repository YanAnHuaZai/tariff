#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""历史记录一次性回洗：剔除旧规则遗留的「伪下架」条目，并对板块内同名重复去重。

背景：早期 diff 规则在本轮未采到条目时即记为下架，导致一批下线日期仍在未来
（或无下线日期）的存量业务被误记为 removed。后端判定已改为「只认下线日期到期」，
但历史 history.json / hist 分片里的旧错误记录尚未回洗。本脚本按同一口径清理：

  - 伪下架：下线日期为空 / 不可解析 / 晚于该条记录日期(ts) → 从 removed 中剔除；
  - 到期下架：下线日期不晚于记录当天 → 保留；
  - added / modified / restored 名称在板块内保序去重；
  - 重算各 kind 计数；清理剔除后变空的板块与空 entry。

用法：
    python3 scripts/cleanup_history_fake_removed.py --dry-run   # 只统计，不写回
    python3 scripts/cleanup_history_fake_removed.py --apply     # 写回数据文件
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipelines"))
from pipeline_common import _hist_ts_file, split_history  # noqa: E402

DATE_RE = re.compile(r"(\d{4})\D{0,3}(\d{1,2})\D{0,3}(\d{1,2})")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SITES = {
    "主站": {"history": "data/history.json", "hist_dir": "data/hist"},
    # 三家子站实际目录是 lt/dx/gd；旧脚本写的是 unicom/telecom/gb，
    # 其中 telecom/ 下已没有 data/，直接跑会在第二个站 FileNotFoundError。
    "联通": {"history": "lt/data/history.json"},
    "电信": {"history": "dx/data/history.json"},
    "广电": {"history": "gd/data/history.json"},
}


def parse_off(raw):
    """解析下线日期为 YYYY-MM-DD；失败 / 为空返回空串。"""
    m = DATE_RE.search(str(raw or ""))
    if not m:
        return ""
    try:
        return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return ""


def is_fake_off(off, rec_date):
    """伪下架判定：无日期 / 未来日期 → True（不应记为下架）。"""
    if not off:
        return True
    return off > rec_date


def dedupe_keep_order(names):
    seen, out = set(), []
    for n in names:
        if n in seen:
            continue
        seen.add(n)
        out.append(n)
    return out


def _list_names(lst):
    out = []
    for x in lst or []:
        if isinstance(x, dict):
            out.append(x.get("name") or x.get("title") or "")
    return [n for n in out if n]


def clean_block(blk, rec_date, date_lookup):
    """清洗单个板块块，返回 (剔除 removed 数, 去重 removed 名集合)。"""
    if not isinstance(blk, dict):
        return 0, set()

    # 1. removed：候选名取 names ∪ details 键 ∪ list 名，按伪下架判定剔除，保序去重
    removed_names = blk.get("removed_names") or []
    details = blk.get("removed_details") or {}
    list_names = _list_names(blk.get("removed_list"))
    ordered = dedupe_keep_order(removed_names + [n for n in list_names if n not in removed_names])
    extra = [n for n in details.keys() if n not in ordered]
    keep_removed, dropped = [], 0
    for n in ordered + extra:
        off = date_lookup(n, details)
        if is_fake_off(off, rec_date):
            dropped += 1
        else:
            keep_removed.append(n)
    keep_set = set(keep_removed)
    blk["removed"] = len(keep_removed)
    blk["removed_names"] = keep_removed
    blk["removed_details"] = {k: v for k, v in details.items() if k in keep_set}
    if "removed_dates" in blk:
        blk["removed_dates"] = {k: v for k, v in blk["removed_dates"].items() if k in keep_set}
    if "removed_list" in blk:
        blk["removed_list"] = [
            x for x in blk.get("removed_list", [])
            if (x.get("name") or x.get("title") or "") in keep_set
        ]

    # 2. added / modified / restored：板块内保序去重；保留原始全量计数，
    #    不按截断后的 names 重算（计数为历史瘦身前的全量口径），仅对齐 details/list。
    for kind in ("added", "modified", "restored"):
        names = blk.get(kind + "_names") or []
        det = blk.get(kind + "_details") or {}
        extra = [n for n in det.keys() if n not in names]
        uniq = dedupe_keep_order(names + extra)
        blk[kind + "_names"] = uniq
        if det:
            blk[kind + "_details"] = {k: v for k, v in det.items() if k in set(uniq)}
        dates = blk.get(kind + "_dates")
        if dates:
            blk[kind + "_dates"] = {k: v for k, v in dates.items() if k in set(uniq)}
        lst = blk.get(kind + "_list")
        if lst is not None:
            blk[kind + "_list"] = [
                x for x in lst if (x.get("name") or x.get("title") or "") in set(uniq)
            ]
    return dropped, keep_set


def block_empty(blk):
    if not isinstance(blk, dict):
        return True
    for kind in ("added", "removed", "modified", "restored"):
        if blk.get(kind, 0):
            return False
    if blk.get("cleared") or blk.get("note"):
        return False
    return True


def clean_main_history(apply):
    hp = os.path.join(ROOT, SITES["主站"]["history"])
    hist_dir = os.path.join(ROOT, SITES["主站"]["hist_dir"])
    history = json.load(open(hp, encoding="utf-8"))
    total_dropped = 0
    kept_by_ts = {}

    for rec in history:
        ts = str(rec.get("ts", ""))
        rec_date = ts[:10]
        for sec in list(rec.keys()):
            if sec == "ts" or not isinstance(rec[sec], dict):
                continue
            blk = rec[sec]

            def main_date(n, _details):
                return parse_off((blk.get("removed_dates") or {}).get(n))

            dropped, keep = clean_block(blk, rec_date, main_date)
            total_dropped += dropped
            kept_by_ts.setdefault(ts, set()).update(keep)
            if block_empty(blk):
                del rec[sec]

    history = [r for r in history if any(k != "ts" for k in r)]

    # 同步清洗主站 hist 详情分片的 removed_details
    shard_cleaned = 0
    if os.path.isdir(hist_dir):
        for fn in os.listdir(hist_dir):
            if not fn.endswith(".json"):
                continue
            fp = os.path.join(hist_dir, fn)
            det = json.load(open(fp, encoding="utf-8"))
            changed = False
            for sec, blk in det.items():
                if not isinstance(blk, dict) or "removed_details" not in blk:
                    continue
                rd = blk["removed_details"]
                keep = kept_by_ts.get(_ts_from_filename(fn), set())
                new_rd = {k: v for k, v in rd.items() if k in keep}
                if len(new_rd) != len(rd):
                    blk["removed_details"] = new_rd
                    changed = True
            if changed and apply:
                tmp = fp + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(det, f, ensure_ascii=False, separators=(",", ":"))
                os.replace(tmp, fp)
            shard_cleaned += 1

    if apply:
        tmp = hp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(history, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, hp)
    print(f"主站: 剔除伪下架 {total_dropped} 条，剩余 entry {len(history)}，清洗分片 {shard_cleaned} 个")
    return total_dropped


def _ts_from_filename(fn):
    # 2026-10-21-17-11-16.json -> 2026-10-21 17:11:16
    base = fn[:-5]
    parts = base.split("-")
    if len(parts) >= 6:
        return "%s-%s-%s %s:%s:%s" % tuple(parts[:6])
    return base


def clean_subsite(name, apply):
    sp = SITES[name]
    hp = os.path.join(ROOT, sp["history"])
    if not os.path.exists(hp):
        print(f"{name}: 缺少 {sp['history']}，跳过")
        return 0
    history = json.load(open(hp, encoding="utf-8"))
    total_dropped = 0

    # 子站 history 是「摘要 + hist 分片」，下线日期只存在分片的 removed_details 里。
    # 不先合回来就会把每条 removed 都当成「无下线日期」的伪下架全部删掉。
    hist_dir = os.path.join(os.path.dirname(hp), "hist")
    if os.path.isdir(hist_dir):
        for rec in history:
            if not isinstance(rec, dict) or not rec.get("ts"):
                continue
            sp = os.path.join(hist_dir, _hist_ts_file(rec.get("ts")))
            if not os.path.exists(sp):
                continue
            try:
                det = json.load(open(sp, encoding="utf-8")) or {}
            except Exception:
                continue
            for sec, blk in det.items():
                if isinstance(blk, dict):
                    rec.setdefault(sec, {}).update(blk)

    for rec in history:
        rec_date = str(rec.get("ts", ""))[:10]
        for sec in list(rec.keys()):
            if sec == "ts" or not isinstance(rec[sec], dict):
                continue
            blk = rec[sec]

            # 三家子站的「下线日期」是合约到期日，普遍晚于记录当天；
            # 用移动那套「未来日期=伪下架」的规则会把真实的整批下线全删掉，
            # 所以这里只做同名去重，不按日期剔除任何 removed。
            def sub_date(n, details):
                return "1970-01-01"

            dropped, _ = clean_block(blk, rec_date, sub_date)
            total_dropped += dropped
            if block_empty(blk):
                del rec[sec]

    history = [r for r in history if any(k != "ts" for k in r)]

    if apply:
        tmp = hp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(history, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, hp)
        # 重新压回摘要，并把清洗后的 removed_details 写回分片
        split_history(os.path.dirname(hp))
    print(f"{name}: 剔除伪下架 {total_dropped} 条，剩余 entry {len(history)}")
    return total_dropped


def main():
    apply = "--apply" in sys.argv
    print("模式：%s" % ("写回" if apply else "dry-run（不写回）"))
    clean_main_history(apply)
    for name in ("联通", "电信", "广电"):
        clean_subsite(name, apply)


if __name__ == "__main__":
    main()
