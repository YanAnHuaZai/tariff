#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一次性迁移：把历史上被误判为「新增」的存量业务改判为「补录(restored)」。

背景：源站资费公示每次只返回一部分子集，本地基线不全时会把早就上线的老业务
（上线日期 2020/2025 年）当成「本轮新增」写进变化历史，用户看到的就是
「2025 年的业务今天还在显示新增」。

判定：业务真实上线日期早于该条历史记录时间（超过 CLASSIFY_GRACE_DAYS 天）
→ 属于「以前上线过、本地当时没有」的补录，不是新增。

口径：
- 明细优先取该条记录的分片 data/hist/<ts>.json（added_details / removed_details）；
- 分片没有时退回当前快照 data/<板块>.json 中的同名字段（业务仍在线时可用）；
- 两者都拿不到上线日期的条目保持原判（无法判断，不强行改）。
同时补齐 added_dates / restored_dates / removed_dates，供前端直接展示真实日期。

用法：
    python3 scripts/migrate_restored.py            # 就地迁移 data/
    python3 scripts/migrate_restored.py --dry-run  # 只统计，不写文件
"""
import argparse
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "data")

_spec = importlib.util.spec_from_file_location("build_site", os.path.join(HERE, "build_site.py"))
_bs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_bs)


def load(p, default=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def shard_path(ts):
    return os.path.join(DATA, "hist", re.sub(r"[^0-9A-Za-z]", "-", str(ts)) + ".json")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--data-dir", default=DATA)
    args = ap.parse_args()
    data_dir = args.data_dir

    history = load(os.path.join(data_dir, "history.json")) or []
    # 当前快照（业务仍在线时用来补日期）
    snaps = {}
    for fn in os.listdir(data_dir):
        if not fn.endswith(".json") or fn in ("history.json", "history_recent.json", "latest.json", "qindex.json"):
            continue
        d = load(os.path.join(data_dir, fn))
        if isinstance(d, dict) and isinstance(d.get("items"), list):
            snaps[fn[:-5]] = {str((i.get("fields") or {}).get("方案编号") or i.get("name") or "").strip(): (i.get("fields") or {})
                              for i in d["items"]}

    stat = {"records": 0, "moved": 0, "kept": 0, "no_date": 0, "restored_existing": 0}
    out = []
    for rec in history:
        if not isinstance(rec, dict) or not rec.get("ts"):
            continue
        stat["records"] += 1
        ts = str(rec["ts"])
        det = load(shard_path(ts), {}) or {}
        new_rec = {"ts": ts}
        if rec.get("recovered"):
            new_rec["recovered"] = True
        for sec, blk in rec.items():
            if sec == "ts" or not isinstance(blk, dict):
                continue
            b = dict(blk)
            if b.get("note") == "baseline":
                new_rec[sec] = b
                continue
            shard_sec = det.get(sec) or {}
            added_details = dict(shard_sec.get("added_details") or b.get("added_details") or {})
            restored_details = dict(shard_sec.get("restored_details") or b.get("restored_details") or {})
            removed_details = dict(shard_sec.get("removed_details") or b.get("removed_details") or {})
            added_names = list(b.get("added_names") or [])
            restored_names = list(b.get("restored_names") or [])
            _seen = set(restored_names)
            removed_names = list(b.get("removed_names") or [])
            added_dates = dict(b.get("added_dates") or {})
            restored_dates = dict(b.get("restored_dates") or {})
            removed_dates = dict(b.get("removed_dates") or {})

            keep_names = []
            for n in added_names:
                fields = added_details.get(n)
                if not fields:
                    fields = (snaps.get(sec) or {}).get(str(n))
                ld = _bs._parse_ymd((fields or {}).get("上线日期")) if fields else ""
                if not ld:
                    stat["no_date"] += 1
                    keep_names.append(n)
                    stat["kept"] += 1
                    continue
                try:
                    import datetime as _dt
                    lag = (_dt.date.fromisoformat(ts[:10]) - _dt.date.fromisoformat(ld)).days
                except Exception:
                    stat["no_date"] += 1
                    keep_names.append(n)
                    continue
                if lag > _bs.CLASSIFY_GRACE_DAYS:
                    if n not in _seen:
                        restored_names.append(n)
                        _seen.add(n)
                    restored_dates[n] = ld
                    if n in added_details:
                        restored_details[n] = added_details.pop(n)
                    stat["moved"] += 1
                else:
                    keep_names.append(n)
                    added_dates[n] = ld
                    stat["kept"] += 1
            # 已有补录条目补日期
            for n in restored_names:
                if n in restored_dates:
                    continue
                f2 = restored_details.get(n) or (snaps.get(sec) or {}).get(str(n)) or {}
                ld = _bs._parse_ymd(f2.get("上线日期"))
                if ld:
                    restored_dates[n] = ld
                    stat["restored_existing"] += 1
            for n in removed_names:
                if n in removed_dates:
                    continue
                f2 = removed_details.get(n) or {}
                ld = _bs._parse_ymd(f2.get("下线日期"))
                if ld:
                    removed_dates[n] = ld

            b["added"] = len(keep_names)
            b["added_names"] = keep_names
            b["restored"] = len(restored_names)
            b["restored_names"] = restored_names
            if added_dates:
                b["added_dates"] = added_dates
            else:
                b.pop("added_dates", None)
            if restored_dates:
                b["restored_dates"] = restored_dates
            else:
                b.pop("restored_dates", None)
            if removed_dates:
                b["removed_dates"] = removed_dates
            else:
                b.pop("removed_dates", None)
            if added_details:
                b["added_details"] = added_details
            else:
                b.pop("added_details", None)
            if restored_details:
                b["restored_details"] = restored_details
            else:
                b.pop("restored_details", None)
            if removed_details:
                b["removed_details"] = removed_details
            else:
                b.pop("removed_details", None)
            new_rec[sec] = b
        out.append(new_rec)

    print("记录 %d 条；新增→补录 %d 条；保留新增 %d 条（其中无日期 %d）；补录补日期 %d 条"
          % (stat["records"], stat["moved"], stat["kept"], stat["no_date"], stat["restored_existing"]))
    if args.dry_run:
        return 0

    # 复用构建逻辑重写摘要 + 分片（详情自动落 data/hist/）
    _bs._write_history_split(data_dir, out)
    _bs._write_history_recent(data_dir, json.load(open(os.path.join(data_dir, "history.json"), encoding="utf-8")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
