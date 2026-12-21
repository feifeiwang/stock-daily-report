import tempfile
import unittest
from pathlib import Path

import openpyxl

from scripts.direction_audit import AM, PM, Forecast, load, published, score


class DirectionTests(unittest.TestCase):
    def test_hit_does_not_imply_direction_and_vice_versa(self):
        f = Forecast(100, (99.5, 100.5), (99, 100), .55, .45)
        op = score(f, 0, 100, 99.5)
        self.assertTrue(op["hit"])
        self.assertFalse(op["correct"])
        self.assertAlmostEqual(op["brier"], .55**2)
        cl = score(f, 1, 100, 98)
        self.assertFalse(cl["hit"])
        self.assertTrue(cl["correct"])

    def test_original_anchor_is_frozen(self):
        pm = Forecast(100, (100, 101), (99, 100))
        # 相对预估收盘看高开，实际昨收为 102，开 101 是低开。
        result = score(pm, 0, 102, 101)
        self.assertFalse(result["correct"])
        self.assertTrue(result["call"])
        self.assertIsNone(result["brier"])
        self.assertAlmostEqual(result["anchor_err"], 2/102)

    def test_no_call_and_flat_market(self):
        f = Forecast(100, (99, 100), (99, 100), .5, .45)
        for period, actual in [(0, 98), (1, 100)]:
            result = score(f, period, 100, actual)
            self.assertFalse(result["correct"])
            self.assertFalse(result["call"])
        self.assertEqual(score(f, 0, 100, 98)["brier"], .25)

    def test_invalid_input(self):
        line = "| 2027-01-04 | 上证指数 | 100 | 99~100 | 50% | 100~101 | 55% |"
        for src in (line + "\n" + line, line.replace("55%", "105%"),
                    line.replace("99~100", "99~101"), line.replace("01-04", "01-05"),
                    line.replace("上证指数", "创业板指"), line.replace("50%", "待核")):
            with self.subTest(src=src), self.assertRaises(ValueError):
                published(src, "2027-01-04", PM)

    def test_archived_window(self):
        repo = Path(__file__).resolve().parents[1]
        groups, errors = load(repo, "2026-11-23", "2026-12-18", False, paired=True)
        self.assertFalse(errors, errors)
        for (slot, target), expected in {
                ("早报", "开盘"): (32, 38, 19), ("早报", "收盘"): (26, 38, 15),
                ("收盘前", "开盘"): (11, 28, 13), ("收盘前", "收盘"): (17, 33, 13)}.items():
            data = groups["旧中点", slot, target, "合计"]
            self.assertEqual(len(data), 38)
            self.assertEqual(tuple(sum(row[k] for row in data)
                                   for k in ("correct", "call", "hit")), expected)

    def test_future_records_across_month_and_market_holiday(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            root = repo / "股票预测"
            (root / "202701").mkdir(parents=True)
            (root / "202702").mkdir()
            target = "2027-01-29"
            entry = f"| {target} | 上证指数 | 100 | 100~101 | 55% | 99~100 | 45% |"
            # 模拟单边休市，另一个市场照常评分。日期仅用于测试配对。
            md = "### 3.1 开盘预测\n| 上证指数 | 100 | 100~101 | 高开 | 中 |\n"
            md += "".join(f"| {name} | - | - | 休市 | - |\n" for name in AM[1:])
            md += "## 六、今日预测记录\n" + entry
            (root / "202701" / f"{target}.md").write_text(md, encoding="utf-8")
            review = (f"> 总结对象：前一交易日 {target}（周五）\n## 五、复盘\n"
                      "| 上证指数 | 100~101 | 101 | 对 | 99~100 | 99 | 对 |")
            (root / "202702/2027-02-01.md").write_text(review, encoding="utf-8")
            for kind in ("正式版", "占位", "迟报", "错日"):
                header = f"【下一开盘日 {target} 14:20 {kind}】"
                if kind == "错日":
                    header = "【下一开盘日 2027-01-28 14:20 正式版】"
                wb = openpyxl.Workbook()
                ws = wb.active
                ws.title = "每日总览"
                for i, day in enumerate(("2027-01-28", target, "2027-02-01"), 2):
                    ws.cell(i, 2, day)
                ws["N2"] = header + "\n" + entry
                ws["C3"] = "高开 100~101"
                wb.save(root / "股票预测总表.xlsx")
                groups, errors = load(repo, target, target, True)
                self.assertEqual(bool(errors), kind == "错日")
                self.assertEqual(len(groups), 4 if kind == "正式版" else 2)
                for data in groups.values():
                    self.assertEqual(len(data), 1)
                    self.assertTrue(data[0]["correct"])
                    self.assertAlmostEqual(data[0]["brier"], .45**2)
