# -*- coding: utf-8 -*-
"""单省下架围栏：先到官方站点复查，再决定是否生效。

规则（四站共用）：
  - 某省本轮出现「未到期但没采到」的业务时，立刻只复查该省，不跑全国；
  - 单省候选下架 > 50 条：连续复查两次（共两次完整抓取），仍搜不到才确认下架；
  - 单省候选 <= 50 条：复查一次，搜不到即确认；
  - 复查抓取为空 / 报错 / 不完整：不做下架判定，全部保留，下一轮再试。

旧的多轮 MISS_ROUNDS、批量比例护栏不再参与判定。
"""
import os
import time

from pipeline_common import is_off_expired, stable_business_key

# 单省一次候选下架超过该值，进入双击复核
FENCE_BULK = max(1, int(os.getenv("DELIST_FENCE_THRESHOLD") or "50"))


def _key(it):
    if isinstance(it, dict):
        d = it.get("detail") if isinstance(it.get("detail"), dict) else {}
        f = it.get("fields") if isinstance(it.get("fields"), dict) else {}
        # 方案编号/产品编号优先，避免同名业务在复查时互相顶替。
        code = (f.get("方案编号") or d.get("reportNo") or d.get("productCode")
                or it.get("id"))
        if code:
            return "code:" + str(code)
        k = stable_business_key(it)
        if k:
            return k
        return (str(it.get("id") or d.get("reportNo") or "")
                or str(it.get("title") or it.get("name") or ""))
    return str(it)


def _items_of(result):
    """抓取回调统一成 (items, complete)。"""
    if isinstance(result, dict):
        items = result.get("items") or []
        complete = bool(items) and not (result.get("failed_categories") or []) \
            and not result.get("partial") and not result.get("error")
        return list(items), complete
    items = list(result or [])
    return items, bool(items)


def confirm_removed(missing_items, fetch_full, label="", threshold=None, log=print):
    """复查候选下架条目。

    missing_items: 上一版有、本轮没采到、且下线日期未到期的条目
    fetch_full:   无参回调，重新抓取「这一个省份」的完整列表
    返回 (confirmed, kept, stats)
      confirmed —— 两次/一次复查都没搜到，可以生效为下架
      kept      —— 复查又搜到，继续保留
    """
    missing = [x for x in (missing_items or []) if isinstance(x, dict) and not is_off_expired(x)]
    stats = {"candidate": len(missing), "rounds": 0, "aborted": False, "hit": 0}
    if not missing:
        return [], [], stats

    limit = FENCE_BULK if threshold is None else int(threshold)
    rounds = 2 if len(missing) > limit else 1
    seen = set()
    log("  [下架围栏] %s 候选 %d 条%s，只复查该省 %d 次"
        % (label or "本省", len(missing),
           "（超过 %d 条）" % limit if len(missing) > limit else "", rounds))

    for i in range(rounds):
        started = time.time()
        try:
            items, complete = _items_of(fetch_full())
        except Exception as e:  # noqa: BLE001
            stats["aborted"] = True
            log("  [下架围栏] %s 第 %d 次复查失败：%s → 不做下架判定，全部保留"
                % (label or "本省", i + 1, e))
            return [], missing, stats
        stats["rounds"] = i + 1
        if not complete:
            stats["aborted"] = True
            log("  [下架围栏] %s 第 %d 次复查不完整（%d 条）→ 不做下架判定，全部保留"
                % (label or "本省", i + 1, len(items)))
            return [], missing, stats
        seen.update(_key(x) for x in items)
        log("  [下架围栏] %s 第 %d 次复查 %d 条，用时 %.1fs"
            % (label or "本省", i + 1, len(items), time.time() - started))

    confirmed = [x for x in missing if _key(x) not in seen]
    kept = [x for x in missing if _key(x) in seen]
    stats["hit"] = len(kept)
    log("  [下架围栏] %s 复查完成：确认下架 %d 条，恢复保留 %d 条"
        % (label or "本省", len(confirmed), len(kept)))
    return confirmed, kept, stats