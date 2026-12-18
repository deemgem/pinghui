#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Attribution checks for the daily asset snapshot. No network."""
import copy
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import asset_snapshot as A

ROOT = Path(__file__).resolve().parent.parent


def _quotes(price=100.0, fx=30.0, cny=5.0):
    return {
        "generated_at": "2026-12-17 06:29",
        "tw": {"quotes": {"2412": {"price": price, "stale": False}}},
        "us": {"quotes": {"AAPL": {"price": 200.0}}},
        "cn": {"quotes": {"600941": {"price": 100.0}}},
        "fx": {
            "USD/TWD": {"rate": fx},
            "CNY/TWD": {"rate": cny},
            "JPY/TWD": {"rate": 0.2},
            "HKD/TWD": {"rate": 4.0},
            "AUD/TWD": {"rate": 20.0},
        },
    }


def _holdings():
    return {
        "lots": [
            {"ticker": "2412", "name": "中華電信", "shares": 4000, "price": 100, "fee": 0},
        ],
        "stock_dividends": [
            {"ticker": "8926", "name": "台汽電", "shares_issued": 23, "eligible_shares": 400},
        ],
        "us": {
            "lots": [{"ticker": "AAPL", "name": "Apple", "shares": 2, "cost": 400}],
            "summary": {
                "cash_estimated": 1000,
                "cash_estimated_note": "估計",
                "cash_statement_date": "2026-10-31",
            },
        },
        "etoro": {"lots": [], "cash": 50, "as_of": "2026-12-01"},
        "cn": {
            "lots": [{"ticker": "600941", "name": "中國移動", "shares": 100, "cost": 1000}],
            "repo": {"open_principal": 1300000, "open_code": "204028"},
        },
        "native_fx": {
            "as_of": "2026-12-03",
            "items": [
                {"id": "demand", "bank": "富邦", "item": "活期", "currency": "CNY", "kind": "demand", "amount": 1000},
                {
                    "id": "cd", "bank": "富邦", "item": "存單", "currency": "CNY", "kind": "deposit",
                    "amount": 500000, "maturity": "2026-12-16", "renew": False, "no": 3,
                },
                {
                    "id": "gone", "bank": "富邦", "item": "已轉回", "currency": "CNY", "kind": "structured",
                    "amount": 200000, "in_total": False, "maturity": "2026-12-01",
                },
                {"id": "plan", "bank": "遠東", "item": "計畫", "currency": "USD", "kind": "plan", "amount": 20, "in_total": False},
                {"id": "hkd", "bank": "待填", "item": "港幣", "currency": "HKD", "kind": "pending", "amount": None},
                {
                    "id": "income", "bank": "待確認", "item": "貨款", "currency": "TWD", "kind": "income",
                    "amount": 1115715, "in_total": False,
                },
                {
                    "id": "repo", "bank": "招商", "item": "逆回購", "currency": "CNY", "kind": "repo",
                    "amount": 1276000, "approx": True, "unconfirmed": True, "maturity": "2027-03-03", "no": 9,
                },
            ],
        },
    }


class AttributionTests(unittest.TestCase):
    def test_price_fx_and_flow_sum_to_the_change(self):
        h = _holdings()
        prev = A.build_snapshot(h, _quotes(price=100, fx=30, cny=5))
        cur_q = _quotes(price=110, fx=31, cny=5.1)
        cur_q["generated_at"] = "2026-12-18 21:00"
        cur = A.build_snapshot(h, cur_q)
        # A cash deposit that is not a price move.
        for line in cur["lines"]:
            if line["k"] == "cash:etoro":
                line["qty"] = 150
                line["twd"] = A._round(150 * line["fx"])
        cur["total_twd"] = A._sum_twd(cur["lines"])
        change = A.diff_days(prev, cur)
        parts = change["price_twd"] + change["fx_twd"] + change["flow_twd"] + change["gap_twd"]
        self.assertEqual(parts, change["change_twd"])
        self.assertLess(abs(change["rounding_twd"]), 1)
        self.assertGreater(change["price_twd"], 0)
        self.assertGreater(change["fx_twd"], 0)
        self.assertTrue(any(item["name"].endswith("eToro 帳戶現金") for item in change["flow_items"]))

    def test_buy_funded_by_cash_is_flow_not_profit(self):
        prev = {
            "date": "2026-12-16",
            "total_twd": 1000,
            "lines": [
                {"k": "tw:2412", "type": "stock", "market": "台股", "ticker": "2412", "name": "中華電信",
                 "qty": 0, "price": 100, "fx": 1, "status": "included", "twd": 0},
                {"k": "cash:tw", "type": "cash", "market": "台股", "ticker": "", "name": "現金",
                 "qty": 1000, "price": 1, "fx": 1, "status": "included", "twd": 1000},
            ],
        }
        cur = {
            "date": "2026-12-17",
            "total_twd": 1000,
            "lines": [
                {"k": "tw:2412", "type": "stock", "market": "台股", "ticker": "2412", "name": "中華電信",
                 "qty": 10, "price": 100, "fx": 1, "status": "included", "twd": 1000},
                {"k": "cash:tw", "type": "cash", "market": "台股", "ticker": "", "name": "現金",
                 "qty": 0, "price": 1, "fx": 1, "status": "included", "twd": 0},
            ],
        }
        change = A.diff_days(prev, cur)
        self.assertEqual(change["change_twd"], 0)
        self.assertEqual(change["price_twd"], 0)
        self.assertEqual(change["fx_twd"], 0)
        self.assertEqual(change["flow_twd"], 0)

    def test_matured_carry_is_estimated_and_not_a_withdrawal(self):
        snap = A.build_snapshot(_holdings(), _quotes())
        by_key = {row["k"]: row for row in snap["lines"]}
        self.assertEqual(by_key["tw:2412"]["qty"], 4000)
        self.assertEqual(by_key["cash:native:cd"]["status"], "estimated")
        self.assertEqual(by_key["cash:native:cd"]["flag"], "matured")
        self.assertEqual(by_key["cash:native:cd"]["qty"], 500000)
        self.assertEqual(by_key["cash:native:repo"]["status"], "estimated")
        self.assertEqual(by_key["cash:native:repo"]["flag"], "approx")
        titles = [row["title"] for row in snap["omitted"]]
        self.assertTrue(any("已轉回" in title for title in titles))
        self.assertTrue(any("貨款" in title for title in titles))
        self.assertTrue(any("港幣" in title for title in titles))
        self.assertNotIn("cash:native:gone", by_key)
        later_q = _quotes(cny=5.2)
        later_q["generated_at"] = "2026-12-18 21:00"
        later = A.build_snapshot(_holdings(), later_q)
        change = A.diff_days(snap, later)
        self.assertFalse(any("存單" in item["name"] and abs(item["twd"]) > 1 for item in change["flow_items"]))
        self.assertGreater(change["fx_twd"], 0)
        parts = change["price_twd"] + change["fx_twd"] + change["flow_twd"] + change["gap_twd"]
        self.assertEqual(parts, change["change_twd"])

    def test_missing_quote_is_a_gap_not_a_loss_from_price(self):
        prev = A.build_snapshot(_holdings(), _quotes())
        cur = A.build_snapshot(_holdings(), _quotes())
        cur["date"] = "2026-12-18"
        for line in cur["lines"]:
            if line["k"] == "tw:2412":
                line["status"] = "unpriced"
                line["price"] = None
                line["twd"] = None
        cur["total_twd"] = A._sum_twd(cur["lines"])
        change = A.diff_days(prev, cur)
        self.assertEqual(change["price_twd"], 0)
        self.assertLess(change["gap_twd"], 0)
        parts = change["price_twd"] + change["fx_twd"] + change["flow_twd"] + change["gap_twd"]
        self.assertEqual(parts, change["change_twd"])

    def test_upsert_keeps_older_dates(self):
        h = _holdings()
        first_q = _quotes()
        first_q["generated_at"] = "2026-12-16 22:58"
        second_q = _quotes(price=120)
        history = A.upsert_day(A.empty_history(), A.build_snapshot(h, first_q, origin="rebuilt_from_saved_quotes"))
        history = A.upsert_day(history, A.build_snapshot(h, second_q))
        # Same day again replaces, it does not append a second row.
        history = A.upsert_day(history, A.build_snapshot(h, second_q))
        dates = [row["date"] for row in history["days"]]
        self.assertEqual(dates, ["2026-12-16", "2026-12-17"])
        self.assertEqual(len(history["changes"]), 1)
        self.assertEqual(history["days"][0]["origin"], "rebuilt_from_saved_quotes")
        self.assertGreater(history["changes"][0]["price_twd"], 0)


class SaleTests(unittest.TestCase):
    def _book(self):
        h = _holdings()
        for lot in h["lots"]:
            if lot["ticker"] == "2412":
                lot["shares"] = 3000
        h["realized"] = [{
            "ticker": "2412",
            "name": "中華電信",
            "kind": "sell",
            "sell_date": "2026-12-15",
            "sell_price": 171.5,
            "shares": 1000,
            "net_proceeds": 170742,
            "settlement_date": "2026-12-17",
            "currency": "TWD",
        }]
        return h

    def _at(self, when, price):
        q = _quotes(price=price)
        q["generated_at"] = when
        q["tw"]["quotes"]["2412"]["price"] = price
        return q

    def _qty(self, snap):
        return [row["qty"] for row in snap["lines"] if row["k"] == "tw:2412"][0]

    def _recv(self, snap):
        rows = [row for row in snap["lines"] if row["k"] == "cash:recv:2412:2026-12-15"]
        return rows[0]["qty"] if rows else None

    def test_sale_is_cash_flow_and_proceeds_stay_until_settlement(self):
        h = self._book()
        before = A.build_snapshot(h, self._at("2026-12-13 07:17", 170))
        same_morning = A.build_snapshot(h, self._at("2026-12-15 08:00", 171))
        after_close = A.build_snapshot(h, self._at("2026-12-15 16:37", 172))
        settled = A.build_snapshot(h, self._at("2026-12-17 23:28", 173))
        self.assertEqual(self._qty(before), 4000)
        self.assertIsNone(self._recv(before))
        self.assertEqual(self._qty(same_morning), 4000)
        self.assertIsNone(self._recv(same_morning))
        morning_note = [row["note"] for row in same_morning["lines"] if row["k"] == "tw:2412"][0]
        self.assertIn("開盤前", morning_note)
        self.assertEqual(self._qty(after_close), 3000)
        self.assertEqual(self._recv(after_close), 170742)
        self.assertIn("收盤", [row["note"] for row in after_close["lines"] if row["k"] == "tw:2412"][0])
        self.assertEqual(self._qty(settled), 3000)
        self.assertIsNone(self._recv(settled))
        self.assertTrue(any("2412" in row["title"] and "資金進出" in row["detail"] for row in settled["omitted"]))
        change = A.diff_days(before, after_close)
        self.assertAlmostEqual(change["price_twd"], 4000 * (172 - 170), delta=1)
        self.assertAlmostEqual(change["flow_twd"], 170742 - 1000 * 172, delta=2)
        parts = change["price_twd"] + change["fx_twd"] + change["flow_twd"] + change["gap_twd"]
        self.assertEqual(parts, change["change_twd"])
        # The 1,000 shares are not marked as a price loss of their whole value.
        self.assertGreater(change["change_twd"], -5000)


class RepoDataTests(unittest.TestCase):
    def test_recorded_holdings_are_not_rewritten(self):
        path = ROOT / "holdings.json"
        if not path.exists():
            self.skipTest("holdings missing")
        before = path.read_bytes()
        holdings = json.loads(before.decode("utf-8"))
        quotes = json.loads((ROOT / "quotes.json").read_text(encoding="utf-8"))
        snap = A.build_snapshot(holdings, quotes)
        self.assertEqual(path.read_bytes(), before)
        by_key = {row["k"]: row for row in snap["lines"]}
        self.assertEqual(by_key["tw:2412"]["qty"], 3000)
        self.assertNotIn("cash:recv:2412:2026-12-15", by_key)
        tw_shares = {}
        for lot in holdings["lots"]:
            tw_shares[lot["ticker"]] = tw_shares.get(lot["ticker"], 0) + lot["shares"]
        self.assertEqual(tw_shares["2412"], 3000)
        self.assertTrue(any("2412" in row["title"] and row.get("prominent") for row in snap["omitted"]))
        self.assertEqual(by_key["tw:8926"]["qty"], 423)
        self.assertEqual(by_key["cash:native:cmb-cny-repo-204091"]["status"], "estimated")
        self.assertTrue(any(row["title"].startswith("#4") or "20265101" in row["title"] for row in snap["omitted"]))
        self.assertIsNotNone(snap["total_twd"])
        self.assertGreater(snap["total_twd"], 0)
        # A one-percent price bump still balances.
        bumped = copy.deepcopy(snap)
        bumped["date"] = "2099-01-01"
        for line in bumped["lines"]:
            if line["type"] == "stock" and line.get("price") is not None and line["status"] != "unpriced":
                line["price"] = line["price"] * 1.01
                line["twd"] = A._round(line["qty"] * line["price"] * line["fx"])
        bumped["total_twd"] = A._sum_twd(bumped["lines"])
        change = A.diff_days(snap, bumped)
        parts = round(change["price_twd"] + change["fx_twd"] + change["flow_twd"] + change["gap_twd"], 2)
        self.assertEqual(parts, change["change_twd"])
        self.assertLess(abs(change["rounding_twd"]), 1)
        self.assertGreater(change["price_twd"], 0)
        # No share or cash quantity changed, so flow is only the cent plug.
        self.assertLess(abs(change["flow_twd"]), 1)
        self.assertEqual(change["flow_items"], [])

    def test_saved_history_changes_add_up(self):
        path = ROOT / "asset_history.json"
        if not path.exists():
            self.skipTest("history not built")
        hist = json.loads(path.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(hist["days"]), 2)
        for change in hist["changes"]:
            parts = round(change["price_twd"] + change["fx_twd"] + change["flow_twd"] + change["gap_twd"], 2)
            self.assertAlmostEqual(parts, change["change_twd"], places=2)
        latest = hist["days"][-1]
        row = [line for line in latest["lines"] if line["k"] == "tw:2412"][0]
        self.assertEqual(row["qty"], 3000)
        by_date = {day["date"]: day for day in hist["days"]}

        def qty(day):
            return [line["qty"] for line in day["lines"] if line["k"] == "tw:2412"][0]

        def receivable(day):
            rows = [line for line in day["lines"] if line["k"] == "cash:recv:2412:2026-12-15"]
            return rows[0]["qty"] if rows else None

        self.assertEqual(qty(by_date["2026-12-13"]), 4000)
        self.assertEqual(qty(by_date["2026-12-15"]), 3000)
        self.assertEqual(receivable(by_date["2026-12-15"]), 170742)
        self.assertEqual(receivable(by_date["2026-12-16"]), 170742)
        self.assertIsNone(receivable(by_date["2026-12-17"]))
        self.assertEqual(qty(by_date["2026-12-18"]), 3000)


if __name__ == "__main__":
    unittest.main()
