#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""子站（联通/电信/广电）history.json 拆分：摘要 + 详情分片。

管线在每次落盘后已自动调用 split_history；本脚本用于手工补跑或核对：
  python3 scripts/split_subsite_history.py lt/data dx/data gd/data
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipelines"))
from pipeline_common import split_history  # noqa: E402


def main(argv):
    for d in (argv[1:] or ["lt/data", "dx/data", "gd/data"]):
        split_history(d)
        hp = os.path.join(d, "history.json")
        if os.path.exists(hp):
            print("  %s：history 摘要 %.0f KB" % (d, os.path.getsize(hp) / 1024.0))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))