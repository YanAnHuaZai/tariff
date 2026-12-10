#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一次性修复：把被「空壳 modified」清理误清零的字段修改计数恢复回来。

背景：build_site 的 clean_shell_modified_records 只看 history 摘要，
但摘要里的 modified_details 早已拆到 data/hist/<ts>.json；上一轮刚产生的
真实修改在下一轮构建时会被判成空壳、modified 归零，列表里就此消失。
本脚本以分片里的 modified_details 为准，恢复 modified 计数与名称列表。

幂等：只处理 modified==0 且分片确有 modified_details 的板块。
用法：python3 scripts/restore_modified_counts.py [--apply]
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HP = os.path.join(ROOT, "data", "history.json")
HD = os.path.join(ROOT, "data", "hist")


def main():
    apply = "--apply" in sys.argv
    hist = json.load(open(HP, encoding="utf-8"))
    recs = secs = names = 0
    for rec in hist:
        fn = str(rec.get("ts") or "").replace(" ", "-").replace(":", "-") + ".json"
        fp = os.path.join(HD, fn)
        if not os.path.exists(fp):
            continue
        det = json.load(open(fp, encoding="utf-8")) or {}
        touched = False
        for sec, blk in det.items():
            md = (blk or {}).get("modified_details") or {}
            sb = rec.get(sec)
            if not md or not isinstance(sb, dict) or (sb.get("modified") or 0) > 0:
                continue
            ns = list(md.keys())
            sb["modified"] = len(ns)
            if not sb.get("modified_names"):
                sb["modified_names"] = ns
            secs += 1
            names += len(ns)
            touched = True
        if touched:
            recs += 1
    print("待恢复：%d 条记录 / %d 个板块 / %d 个业务名" % (recs, secs, names))
    if apply and recs:
        tmp = HP + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(hist, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, HP)
        print("已写回", HP)


if __name__ == "__main__":
    main()
