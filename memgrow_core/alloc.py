# -*- coding: utf-8 -*-
"""注入预算分配器（纯函数，不依赖 AstrBot）。

只在 `inject_alloc=percent` 时启用；legacy 模式不经过这里。

设计目标
--------
1. 每个开启的模块都能分到空间，不被完全饿死；
2. 分到的是上限，不是必用额度，用不完的自动回流；
3. 截断按块定制：默认丢尾部，keep=tail 时丢头部；
4. 纯函数、无随机、可单测。
"""

DEFAULT_CAPS = {
    "memory": 600,
    "mood": 200,
    "self": 300,
}

PRIORITY = {"memory": 5, "self": 4, "mood": 2}

DEFAULT_FLOORS = {
    "memory": 80,
    "mood": 40,
    "self": 60,
}


def fit_plain(text: str, limit: int) -> str:
    """按字符截断：优先在换行/句号/分号/逗号处收尾，末尾加省略号。"""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    cut = text[: max(0, limit - 1)]
    for sep in ("\n", "。", "；", "，", ".", ";", ","):
        i = cut.rfind(sep)
        if i >= limit * 0.5:
            cut = cut[: i + 1]
            break
    return cut.rstrip() + "…"


def fit_block(text: str, limit: int, keep: str = "head",
              head_lines: int = 0, tail_lines: int = 0) -> str:
    """按行截断一个带标签的块，保留头/尾行。

    keep="head" 丢尾部（低分内容排在后）；
    keep="tail" 丢头部（按时间正序、老内容在前）。
    """
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    lines = text.split("\n")
    head = lines[:head_lines] if head_lines > 0 else []
    tail = lines[-tail_lines:] if tail_lines > 0 else []
    body = lines[head_lines: len(lines) - tail_lines] if tail_lines else lines[head_lines:]
    if keep == "tail":
        body = list(reversed(body))

    chosen = []
    for ln in body:
        if keep == "tail":
            trial_lines = head + [ln] + list(reversed(chosen)) + tail
        else:
            trial_lines = head + chosen + [ln] + tail
        if len("\n".join(trial_lines)) > limit:
            break
        chosen.append(ln)

    if not chosen:
        return fit_plain(text, limit)
    if keep == "tail":
        body_lines = list(reversed(chosen))
    else:
        body_lines = chosen
    out = "\n".join(head + body_lines + tail)
    return out if len(out) <= limit else fit_plain(text, limit)


def plan_budget(budget: int, elastic):
    """把 pool 分给弹性块。

    elastic: list[dict]，字段：
      key / text / weight / cap? / floor? / keep? / head_lines? / tail_lines?
    return: (finals: dict[key, text], info: dict[key, dict(alloc, used, cut, skip)])
    """
    budget = max(0, int(budget or 0))
    finals, info = {}, {}
    for e in elastic:
        info[e["key"]] = {"alloc": 0, "used": 0, "cut": False, "skip": False}

    items = [e for e in elastic if e.get("text")]
    if not items or budget <= 0:
        for e in elastic:
            info[e["key"]]["skip"] = True
        return finals, info
    item_keys = {e["key"] for e in items}
    for e in elastic:
        if e["key"] not in item_keys:
            info[e["key"]]["skip"] = True

    caps = {}
    for e in items:
        cap = min(int(e.get("cap") or DEFAULT_CAPS.get(e["key"], 600)),
                  len(e["text"]), budget)
        caps[e["key"]] = max(0, cap)

    # 预算连下限总和都不够时，按优先级从低到高逐个放弃，别撒胡椒面
    active = list(items)
    floors = {}
    for e in active:
        f = int(e.get("floor") or DEFAULT_FLOORS.get(e["key"], 0) or 0)
        floors[e["key"]] = min(f, caps[e["key"]])
    while len(active) > 1 and budget < sum(floors[e["key"]] for e in active):
        drop = min(active, key=lambda e: (PRIORITY.get(e["key"], 0),
                                          float(e.get("weight") or 0), e["key"]))
        active.remove(drop)
        info[drop["key"]]["skip"] = True
    active_keys = {e["key"] for e in active}
    dropped = [e for e in items if e["key"] not in active_keys]

    if sum(caps[k] for k in active_keys) <= budget:
        shares = {k: float(caps[k]) for k in active_keys}
    else:
        shares = _water_fill(budget, active, {k: caps[k] for k in active_keys})
        _apply_floors(active, {k: caps[k] for k in active_keys}, shares)
    for e in dropped:
        info[e["key"]]["skip"] = True

    for e in active:
        key = e["key"]
        share = int(shares.get(key, 0))
        if share <= 0:
            info[key]["skip"] = True
            continue
        text = fit_block(e["text"], share, e.get("keep", "head"),
                         int(e.get("head_lines") or 0), int(e.get("tail_lines") or 0))
        if not text:
            info[key]["skip"] = True
            continue
        finals[key] = text
        info[key].update(alloc=share, used=len(text), cut=len(text) < len(e["text"]))
    return finals, info


def _water_fill(pool: int, items, caps):
    weights = {}
    for e in items:
        try:
            w = float(e.get("weight") or 0)
        except Exception:
            w = 0.0
        weights[e["key"]] = max(0.0, w)
    if sum(weights.values()) <= 0:
        weights = {k: 1.0 for k in weights}

    share = {k: 0.0 for k in caps}
    remaining = float(pool)
    for _ in range(8):
        # weight=0 = 明确不要这一块：既不参与分配，也不该占 floor
        open_keys = [k for k in caps
                     if share[k] < caps[k] - 0.5 and weights[k] > 0]
        if not open_keys or remaining <= 0.5:
            break
        total_w = sum(weights[k] for k in open_keys)
        if total_w <= 0:
            break
        moved = 0.0
        for k in open_keys:
            add = remaining * weights[k] / total_w
            take = min(add, caps[k] - share[k])
            share[k] += take
            moved += take
        remaining -= moved
        if moved < 0.5:
            break
    return share


def _apply_floors(items, caps, shares):
    floors = {}
    for e in items:
        f = int(e.get("floor") or DEFAULT_FLOORS.get(e["key"], 0) or 0)
        floors[e["key"]] = min(f, caps[e["key"]])
    for key in list(shares):
        f = floors.get(key, 0)
        if f <= 0 or shares[key] >= f - 0.5:
            continue
        need = f - shares[key]
        donors = [d for d in shares if shares[d] > floors.get(d, 0) + 0.5]
        total_surplus = sum(shares[d] - floors.get(d, 0) for d in donors)
        if total_surplus < need:
            continue
        for d in donors:
            take = (shares[d] - floors.get(d, 0)) * need / total_surplus
            shares[d] -= take
        shares[key] += need
