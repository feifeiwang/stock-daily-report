#!/usr/bin/env python3
"""只读核算两次发布的涨跌方向。旧区间中点与发布时明示的概率分组统计。"""
import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path
import re
from statistics import mean
import sys

import openpyxl

AM = ("上证指数", "创业板指", "恒生指数", "恒生科技")
PM = (AM[0], AM[3])
START = "2026-11-23"  # 此日起早报第 3.1、3.2、五节结构一致
LAST_OLD = "2026-12-21"  # 发布日，含这天下午对次日的预判
NUMBER = r"\d+(?:\.\d+)?"
RANGE = rf"({NUMBER})\s*[~～]\s*({NUMBER})"


@dataclass(frozen=True)
class Forecast:
    anchor: float
    opening: tuple
    closing: tuple
    p_open: float = None
    p_close: float = None


def point(value):
    if not re.fullmatch(NUMBER, value) or not 0 < float(value) < float("inf"):
        raise ValueError(f"需要准确点位，得到 {value!r}")
    return float(value)


def bounds(text):
    pairs = re.findall(RANGE, text)
    if len(pairs) != 1:
        raise ValueError(f"区间不唯一或缺失 {text[:45]}")
    lo, hi = map(point, pairs[0])
    if lo >= hi:
        raise ValueError("上下沿倒置或重合")
    return lo, hi


def probability(text):
    if not re.fullmatch(r"(?:100|[0-9]{1,2})%", text):
        raise ValueError(f"概率须为 0% 至 100% 的整数百分比，得到 {text!r}")
    return int(text[:-1]) / 100


def lines(text):
    for line in text.replace("*", "").splitlines():
        if line.strip().startswith("|"):
            yield [cell.strip() for cell in line.strip().strip("|").split("|")]


def published(text, target, allowed):
    """解析早报第六节或 N 列中内嵌的七列明细。绝不为新记录补推概率。"""
    records = {}
    for cells in lines(text):
        if not re.match(r"^\d{4}-", cells[0]):
            continue
        day, name, anchor, op, po, cl, pc = cells
        name = name.replace("恒生科技指数", "恒生科技")
        if day != target or name not in allowed or name in records:
            raise ValueError(f"目标日、指数或唯一性错误 {day} {name}")
        item = Forecast(point(anchor), bounds(op), bounds(cl), probability(po), probability(pc))
        if any(hi - lo > item.anchor * 0.01 + 1e-8 for lo, hi in (item.opening, item.closing)):
            raise ValueError(f"{name} 区间过宽")
        records[name] = item
    if not records:
        raise ValueError("缺少七列预测记录")
    return records


def index_rows(text, section):
    piece = text.split(section, 1)[1].split("\n#", 1)[0]
    result = {}
    for row in lines(piece):
        name = row[0].replace("恒生科技指数", "恒生科技")
        if name in AM:
            if name in result:
                raise ValueError(f"{section} 重复 {name}")
            result[name] = row
    return result


def old_am(text, name):
    row = index_rows(text, "### 3.1")[name]
    body = text.split("### 3.2", 1)[1].split("\n#", 1)[0].replace("*", "")
    line, = [s for s in body.splitlines() if s.startswith(name)]
    close, = re.findall(rf"收盘(?:预计)?\s*({NUMBER}~{NUMBER})", line)
    return Forecast(point(row[1]), bounds(row[2]), bounds(close))


def old_pm(text, name):
    anchors, = re.findall(r"上证 (\d+) / 恒科 (\d+)", text.splitlines()[1])
    # 旧版同一行列三段区间，新版另起一行。排除叙述里的盘中高低点。
    body = text.split("\n" + name, 1)[1].split("\n首要变量", 1)[0].split("\n  首要变量", 1)[0]
    row = body.split("\n")[1] if "\n" in body else body
    ranges = re.findall(r"\d{4}~\d{4}", row)
    op, cl, _ = ranges
    return Forecast(point(anchors[PM.index(name)]), bounds(op), bounds(cl))


def score(item, period, previous, actual):
    """方向按发布时的判断锁定。真实涨跌始终相对目标日的实际昨收。"""
    (lo, hi), prob = ((item.opening, item.p_open), (item.closing, item.p_close))[period]
    midpoint = (lo + hi) / 2
    diff = midpoint - item.anchor if prob is None else prob - 0.5
    move = actual - previous
    return dict(call=diff != 0 and move != 0, correct=diff * move > 0,
                up=move > 0, down=move < 0, hit=lo <= actual <= hi,
                error=abs(midpoint - actual) / previous,
                naive=abs(item.anchor - actual) / previous,
                anchor_err=abs(item.anchor - previous) / previous,
                brier=None if prob is None else (prob - (move > 0)) ** 2)


def load(repo, since, until, by_index, paired=False):
    root = repo / "股票预测"
    wb = openpyxl.load_workbook(root / "股票预测总表.xlsx", read_only=True, data_only=True)
    try:
        rows = {}
        for row in wb["每日总览"].iter_rows(min_row=2, values_only=True):
            if row[1] is None:
                continue
            day = date.fromisoformat(str(row[1])[:10]).isoformat()
            if day in rows:
                raise ValueError(f"总表 B 列重复日期 {day}")
            rows[day] = row
    finally:
        wb.close()
    groups = defaultdict(list)
    errors = []
    dates = sorted(rows)
    for i, day in enumerate(dates):
        if not since <= day <= until or not i:
            continue
        if i == len(dates) - 1:
            print(f"{day} 未见后一期复盘，暂不计分", file=sys.stderr)
            continue
        prev, following = dates[i-1], dates[i+1]
        try:
            text, review = [(root / d[:7].replace("-", "") / f"{d}.md").read_text(encoding="utf-8")
                            for d in (day, following)]
            if not re.search(rf"总结对象：前一交易日\s*{day}\b", review):
                raise ValueError(f"{following} 复盘日期不匹配")
            opens = index_rows(text, "### 3.1")
            results = index_rows(review, "## 五")
        except (OSError, IndexError, ValueError) as exc:
            errors.append(f"{day} 缺复盘或格式异常 {exc}")
            continue
        matched = defaultdict(list)
        for slot, issued, names in (("早报", day, AM), ("收盘前", prev, PM)):
            src = str(rows[prev][13] or "") if slot == "收盘前" else text
            old = issued <= LAST_OLD
            try:
                if "迟报" in (src.partition("\n")[0] if slot == "收盘前" else src.split("## 一", 1)[0]):
                    print(f"{day} {slot} 迟报，跳过", file=sys.stderr)
                    continue
                if slot == "收盘前":
                    header = src.partition("\n")[0]
                    if "占位" in header or not header:
                        print(f"{day} 收盘前无正式版（{prev}），跳过", file=sys.stderr)
                        continue
                    if day not in header or "正式版" not in header:
                        raise ValueError("N 列首行目标日或版本不匹配")
                elif not old:
                    src = text.split("## 六", 1)[1].split("\n#", 1)[0]
                records = {} if old else published(src, day, names)
            except (IndexError, ValueError) as exc:
                errors.append(f"{day} {slot} {exc}")
                continue
            for name in names:
                try:
                    row = opens[name]
                    if any("休市" in cell for cell in row):
                        continue
                    previous = point(row[1])
                    actual = results[name]
                    prices = (point(actual[2]), point(actual[5]))
                    if old:
                        item = old_am(text, name) if slot == "早报" else old_pm(src, name)
                    else:
                        item = records[name]
                    if slot == "早报":
                        if (item.anchor != previous or item.opening != bounds(row[2])
                                or item.opening != bounds(actual[1]) or item.closing != bounds(actual[4])
                                or item.opening != bounds(str(rows[day][2 + AM.index(name)]))):
                            raise ValueError("原报、总表或次期复盘区间不符")
                    for period, price in enumerate(prices):
                        key = ("旧中点" if old else "明示概率", slot, ("开盘", "收盘")[period],
                               name if by_index else "合计")
                        matched[name, period].append((key, score(item, period, previous, price)))
                except (KeyError, IndexError, ValueError) as exc:
                    errors.append(f"{day} {slot} {name} 缺失或不一致 {exc}")
        for pair in matched.values():
            if not paired or len(pair) == 2:
                for key, result in pair:
                    groups[key].append(result)
    return groups, errors


def report(groups):
    print("口径 时点 目标 指数 | 正确/有方向 | 正确/非平盘 | 覆盖(有方向/非平盘) | 实涨/跌/平 | 落区间 | 中点/原锚/锚偏差 MAE | Brier")
    for key, rows in sorted(groups.items()):
        n = len(rows)
        calls, correct, up, down, hits = [sum(r[k] for r in rows)
                                          for k in ("call", "correct", "up", "down", "hit")]
        mae = "/".join(f"{mean(r[k] for r in rows):.3%}" for k in ("error", "naive", "anchor_err"))
        bs = "—" if rows[0]["brier"] is None else f"{mean(r['brier'] for r in rows):.4f}"
        print(*key, f"| {correct}/{calls} | {correct}/{up+down} | {calls}/{up+down} | {up}/{down}/{n-up-down} | {hits}/{n} | {mae} | {bs}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--since", default=START, help="起始目标日，含当天")
    ap.add_argument("--until", default="9999-12-31", help="截至目标日，含当天")
    ap.add_argument("--by-index", action="store_true")
    ap.add_argument("--paired", action="store_true", help="只保留两版均可复盘的相同目标日、指数和时段")
    a = ap.parse_args()
    if not date.fromisoformat(START) <= date.fromisoformat(a.since) <= date.fromisoformat(a.until):
        ap.error(f"日期范围须从 {START} 或之后开始")
    groups, errors = load(a.repo, a.since, a.until, a.by_index, a.paired)
    report(groups)
    for message in errors:
        print(message, file=sys.stderr)
    if errors or not groups:
        sys.exit("存在待核对记录或无有效样本，不能当作完整统计。")


if __name__ == "__main__":
    main()
