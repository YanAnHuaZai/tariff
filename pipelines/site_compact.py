# -*- coding: utf-8 -*-
"""站点板块数据的紧凑编码（v3）。

资费条目的 23 个字段名在每条记录里重复，且大量字段为空、短值高度重复。
v3 把字段名抽成一份 `f` 列表，把重复值抽成每字段字典 `d`，行数据只留下
`[名称, 值或字典下标, ...]`。页面加载时由 __j() 还原成原来的
`{name, fields:{...}}`，渲染、搜索、筛选逻辑不需要改。

只处理带 `items` 且条目含 `fields` 的板块文件；latest/history/qindex 等不动。
"""
import json
import os

FIELD_ORDER = [
    "资费标准", "方案编号", "资费类型", "归属", "适用范围", "适用地区",
    "销售渠道", "上线日期", "下线日期", "有效期限", "在网要求", "退订方式",
    "违约责任", "国内通话", "国内通用流量", "短信", "定向流量", "宽带",
    "移动高清", "权益", "超出资费说明", "其他服务内容", "其他说明",
]

SKIP = {
    "latest.json", "history.json", "history_recent.json", "announce.json",
    "fetch_status.json", "qindex.json", "_miss.json", "_baseline.json",
}


def pack_obj(obj):
    if not isinstance(obj, dict) or obj.get("v") == 3:
        return obj
    items = obj.get("items")
    if not isinstance(items, list) or not items:
        return obj
    if not all(isinstance(it, dict) for it in items):
        return obj

    field_mode = all(isinstance(it.get("fields"), dict) for it in items)
    if field_mode:
        keys = []
        seen = set()
        for k in FIELD_ORDER:
            seen.add(k)
            keys.append(k)
        for it in items:
            for k in it["fields"].keys():
                if k not in seen:
                    seen.add(k)
                    keys.append(k)
        columns = [[it["fields"].get(k, "") for it in items] for k in keys]
    else:
        # 子站条目是原始对象，detail 里还有一层 23 个字段。把嵌套字典摊平成
        # detail.reportNo 这样的列名，字段名同样只存一份。
        def flatten(src, prefix="", out=None):
            out = {} if out is None else out
            for k, v in src.items():
                name = (prefix + "." + k) if prefix else k
                if isinstance(v, dict):
                    flatten(v, name, out)
                else:
                    out[name] = v
            return out

        flat_items = [flatten(it) for it in items]
        keys = []
        seen = set()
        for it in flat_items:
            for k in it.keys():
                if k not in seen:
                    seen.add(k)
                    keys.append(k)
        columns = [[it.get(k, "") for it in flat_items] for k in keys]

    dicts = {}
    indexes = []
    for k, vals in zip(keys, columns):
        counts = {}
        for v in vals:
            if isinstance(v, str) and v != "":
                counts[v] = counts.get(v, 0) + 1
        # 只给出现两次以上的值建字典；唯一长文本直接内联，避免字典本身膨胀。
        uniq = [v for v, c in counts.items() if c >= 2]
        mapping = {v: i for i, v in enumerate(uniq)}
        if uniq:
            dicts[k] = uniq
        indexes.append([mapping.get(v, v) if isinstance(v, str) else v for v in vals])

    rows = []
    for i, it in enumerate(items):
        row = [it.get("name", "")] if field_mode else []
        for col in indexes:
            row.append(col[i])
        rows.append(row)

    out = {k: v for k, v in obj.items() if k != "items"}
    out["v"] = 3
    out["m"] = "f" if field_mode else "o"
    out["f"] = keys
    if dicts:
        out["d"] = dicts
    out["items"] = rows
    return out


def unpack_obj(obj):
    """把 v3 紧凑板块还原成普通 {items:[...]}，供 Python 管线读取。

    前端有 __dec 做同样的事；抓取管线下一轮要把本站上一版数据当基线，
    若不解码就会把 row 列表当成业务对象（广电构建已因此报 list.get）。
    """
    if not isinstance(obj, dict) or obj.get("v") != 3:
        return obj
    keys = obj.get("f")
    rows = obj.get("items")
    if not isinstance(keys, list) or not isinstance(rows, list):
        return obj
    dicts = obj.get("d") or {}
    obj_mode = obj.get("m") == "o"

    def val_of(v, k):
        if isinstance(v, int) and not isinstance(v, bool):
            table = dicts.get(k)
            if isinstance(table, list) and 0 <= v < len(table):
                return table[v]
        return v

    items = []
    for row in rows:
        if not isinstance(row, list):
            items.append(row)
            continue
        if obj_mode:
            out = {}
            for i, k in enumerate(keys):
                if i >= len(row):
                    continue
                v = val_of(row[i], k)
                if v in (None, ""):
                    continue
                parts = str(k).split(".")
                cur = out
                for part in parts[:-1]:
                    if not isinstance(cur.get(part), dict):
                        cur[part] = {}
                    cur = cur[part]
                cur[parts[-1]] = v
            items.append(out)
        else:
            out = {"name": row[0] if row else "", "fields": {}}
            for i, k in enumerate(keys):
                if i + 1 >= len(row):
                    continue
                v = val_of(row[i + 1], k)
                if v in (None, ""):
                    continue
                out["fields"][k] = v
            items.append(out)

    out = {k: v for k, v in obj.items() if k not in ("v", "m", "f", "d")}
    out["items"] = items
    return out


def unpack_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            return unpack_obj(json.load(f))
    except Exception:
        return None


def compact_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            obj = json.load(f)
    except Exception:
        return False
    packed = pack_obj(obj)
    if packed is obj:
        return False
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(packed, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)
    return True


def compact_dir(data_dir):
    if not os.path.isdir(data_dir):
        return 0
    n = 0
    for name in sorted(os.listdir(data_dir)):
        if not name.endswith(".json") or name in SKIP:
            continue
        if compact_file(os.path.join(data_dir, name)):
            n += 1
    return n

# ── 历史分片：added/removed/restored/modified_before/after 都是
#    「业务名 -> 23 字段」或「业务名 -> {name,fields}」，字段名重复最严重。
#    这里把字段名和重复值抽成一份，行只留值。
SHARD_MAPS = ("added_details", "removed_details", "restored_details",
              "modified_before", "modified_after")


def pack_shard(obj):
    if not isinstance(obj, dict) or obj.get("v") == 4:
        return obj
    maps = {}
    field_keys = []
    seen = set(FIELD_ORDER)
    field_keys.extend(FIELD_ORDER)
    for prov, block in obj.items():
        if not isinstance(block, dict):
            continue
        for cat in SHARD_MAPS:
            val = block.get(cat)
            if not isinstance(val, dict) or not val:
                continue
            vals = list(val.values())
            if not all(isinstance(v, dict) for v in vals):
                continue
            if all(isinstance(v.get("fields"), dict) for v in vals):
                mode = "i"
                cols = [v["fields"] for v in vals]
            elif all(len(v) >= 5 for v in vals) and len(set.intersection(
                    *[set(v.keys()) for v in vals])) >= 5:
                # 主站是中文 23 字段，子站是 feesStandard 等原始字段，统一按
                # 「所有记录共有的键」识别，不写死字段名。
                mode = "f"
                cols = vals
            else:
                continue
            for c in cols:
                for k in c.keys():
                    if k not in seen:
                        seen.add(k)
                        field_keys.append(k)
            maps.setdefault(prov, {})[cat] = {"m": mode, "src": val}

    if not maps:
        return obj

    dicts = {}
    indexes = {}
    for k in field_keys:
        vals = []
        for prov, cats in maps.items():
            for cat, spec in cats.items():
                for v in spec["src"].values():
                    src = v.get("fields", {}) if spec["m"] == "i" else v
                    vals.append(src.get(k, ""))
        counts = {}
        for v in vals:
            if isinstance(v, str) and v != "":
                counts[v] = counts.get(v, 0) + 1
        uniq = [v for v, c in counts.items() if c >= 2]
        mapping = {v: i for i, v in enumerate(uniq)}
        if uniq:
            dicts[k] = uniq
        indexes[k] = mapping

    out_maps = {}
    for prov, cats in maps.items():
        out_maps[prov] = {}
        for cat, spec in cats.items():
            rows = {}
            for biz, v in spec["src"].items():
                src = v.get("fields", {}) if spec["m"] == "i" else v
                rows[biz] = [indexes[k].get(src.get(k, ""), src.get(k, ""))
                             if isinstance(src.get(k, ""), str) else src.get(k, "")
                             for k in field_keys]
            out_maps[prov][cat] = {"m": spec["m"], "rows": rows}

    out = {k: v for k, v in obj.items() if k not in out_maps}
    out["v"] = 4
    out["sf"] = field_keys
    if dicts:
        out["sd"] = dicts
    out["maps"] = out_maps
    return out


def unpack_shard(obj):
    """还原 v4 历史分片，供 Python 构建脚本读取 modified_before/after。"""
    if not isinstance(obj, dict) or obj.get("v") != 4:
        return obj
    keys = obj.get("sf")
    maps = obj.get("maps")
    if not isinstance(keys, list) or not isinstance(maps, dict):
        return obj
    dicts = obj.get("sd") or {}

    def val_of(v, k):
        if isinstance(v, int) and not isinstance(v, bool):
            table = dicts.get(k)
            if isinstance(table, list) and 0 <= v < len(table):
                return table[v]
        return v

    out = {k: v for k, v in obj.items() if k not in ("v", "sf", "sd", "maps")}
    for prov, cats in maps.items():
        block = out.setdefault(prov, {})
        for cat, spec in (cats or {}).items():
            rows = spec.get("rows") or {}
            rebuilt = {}
            for biz, row in rows.items():
                if not isinstance(row, list):
                    continue
                if spec.get("m") == "i":
                    fields = {}
                    for i, k in enumerate(keys):
                        if i >= len(row):
                            continue
                        v = val_of(row[i], k)
                        if v in (None, ""):
                            continue
                        fields[k] = v
                    rebuilt[biz] = {"name": biz, "fields": fields}
                else:
                    flat = {}
                    for i, k in enumerate(keys):
                        if i >= len(row):
                            continue
                        v = val_of(row[i], k)
                        if v in (None, ""):
                            continue
                        parts = str(k).split(".")
                        cur = flat
                        for part in parts[:-1]:
                            if not isinstance(cur.get(part), dict):
                                cur[part] = {}
                            cur = cur[part]
                        cur[parts[-1]] = v
                    rebuilt[biz] = flat
            block[cat] = rebuilt
    return out


def compact_hist_dir(hist_dir):
    if not os.path.isdir(hist_dir):
        return 0
    n = 0
    for name in os.listdir(hist_dir):
        if not name.endswith(".json"):
            continue
        path = os.path.join(hist_dir, name)
        try:
            with open(path, encoding="utf-8") as f:
                obj = json.load(f)
        except Exception:
            continue
        packed = pack_shard(obj)
        if packed is obj:
            continue
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(packed, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)
        n += 1
    return n

def pack_flat_item(obj):
    """qd/<方案编号>.json 单条详情：{name, fields:{23}}。"""
    if not isinstance(obj, dict) or obj.get("v") == 5:
        return obj
    fields = obj.get("fields")
    if not isinstance(fields, dict) or not fields:
        return obj
    keys = [k for k in FIELD_ORDER if k in fields] + [k for k in fields if k not in FIELD_ORDER]
    dicts, row = {}, []
    for k in keys:
        v = fields.get(k, "")
        # 单条内部没有重复值，字典无意义，只抽字段名。
        row.append(v)
    out = {k: v for k, v in obj.items() if k != "fields"}
    out["v"] = 5
    out["f"] = keys
    out["row"] = row
    return out


def compact_qd_dir(qd_dir):
    if not os.path.isdir(qd_dir):
        return 0
    n = 0
    for name in os.listdir(qd_dir):
        if not name.endswith(".json"):
            continue
        path = os.path.join(qd_dir, name)
        try:
            with open(path, encoding="utf-8") as f:
                obj = json.load(f)
        except Exception:
            continue
        packed = pack_flat_item(obj)
        if packed is obj:
            continue
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(packed, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)
        n += 1
    return n
