#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Append one asset snapshot per Taipei date for the static 股票記錄本 page.

Reads holdings.json and quotes.json. Writes stockbook/asset_history.json.
Each run replaces only the row for the quote snapshot's Taipei date and leaves
older dates alone, so the last successful run of a day becomes that day's record.

Totals are in TWD. Stocks use shares x price x FX. Cash, deposits, structured
deposits, reverse repo, and broker cash already recorded in the files are
included. Amounts marked out of the total, plans, pending blanks, interest-only
rows, and income that was never booked into a balance are left out and listed.
Matured balances whose destination was not rewritten, and amounts flagged as
approximate, stay in the total with status "estimated" so a maturity is not
shown as a withdrawal. Stale balances stay in the total with status "stale".

No prices are invented. A day exists only when a quotes.json snapshot exists.
"""
import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOLDINGS_FILE = ROOT / "holdings.json"
QUOTES_FILE = ROOT / "quotes.json"
HISTORY_FILE = ROOT / "asset_history.json"

NOTE = (
    "每天台灣時間一筆。同一天重跑只更新當天，較早的日期保留為那天最後一筆。"
    "沒有快照的日期不補、不估歷史股價。欄位裡標成估計或沿用舊餘額的現金，"
    "金額仍在合計裡，頁面會分開標出來。"
)

SKIP_KINDS = {"interest", "plan", "pending", "summary", "income"}
FX_PAIR = {
    "USD": "USD/TWD",
    "CNY": "CNY/TWD",
    "JPY": "JPY/TWD",
    "HKD": "HKD/TWD",
    "AUD": "AUD/TWD",
}


def empty_history():
    return {
        "schema": 1,
        "timezone": "Asia/Taipei",
        "currency": "TWD",
        "note": NOTE,
        "updated_at": "",
        "days": [],
        "changes": [],
    }


def _num(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if n != n or n in (float("inf"), float("-inf")):
        return None
    return n


def _round(v, nd=2):
    if v is None:
        return None
    return round(float(v), nd)


def _date_of(as_of):
    text = str(as_of or "").strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return ""


def snapshot_stamp(quotes):
    as_of = str((quotes or {}).get("generated_at") or "").strip()
    date = _date_of(as_of)
    if not date:
        # Caller did not pass a snapshot time. Use Taipei now, not an invented past date.
        now = datetime.utcnow() + timedelta(hours=8)
        as_of = now.strftime("%Y-%m-%d %H:%M")
        date = as_of[:10]
    return date, as_of


def fx_rates(quotes):
    table = {"TWD": 1.0}
    block = (quotes or {}).get("fx") or {}
    for ccy, pair in FX_PAIR.items():
        rate = _num((block.get(pair) or {}).get("rate"))
        table[ccy] = rate if rate and rate > 0 else None
    return table


def _quote_map(quotes, market):
    return ((quotes or {}).get(market) or {}).get("quotes") or {}


def _position(key, market, ticker, name, shares, quote, fx):
    price = _num((quote or {}).get("price"))
    stale = bool((quote or {}).get("stale"))
    status = "included" if price is not None and fx is not None else "unpriced"
    twd = _round(shares * price * fx) if status == "included" else None
    note = ""
    if price is None:
        note = "這筆快照沒有報價，不計入合計"
    elif fx is None:
        note = "匯率讀不到，不計入合計"
    elif stale:
        note = "股價沿用上一筆快照"
    return {
        "k": key,
        "type": "stock",
        "market": market,
        "ticker": ticker,
        "name": name or ticker,
        "qty": _round(shares, 8),
        "price": price,
        "ccy": {"台股": "TWD", "美股": "USD", "eToro": "USD", "陸股": "CNY"}.get(market, ""),
        "fx": fx,
        "status": status,
        "flag": "quote_stale" if stale and status == "included" else "",
        "note": note,
        "twd": twd,
    }


def _add_shares(bucket, ticker, shares, name):
    ticker = str(ticker or "").strip()
    shares = _num(shares)
    if not ticker or shares is None or shares == 0:
        return
    row = bucket.setdefault(ticker, {"shares": 0.0, "name": ""})
    row["shares"] += shares
    if name and not row["name"]:
        row["name"] = str(name)


def stock_lines(holdings, quotes, rates):
    h = holdings or {}
    lines = []
    stale = []

    tw = {}
    for lot in h.get("lots") or []:
        _add_shares(tw, lot.get("ticker"), lot.get("shares"), lot.get("name"))
    for sd in h.get("stock_dividends") or []:
        issued = sd.get("shares_issued")
        if issued is None:
            dps = _num(sd.get("dps")) or 0
            eligible = _num(sd.get("eligible_shares")) or 0
            issued = dps * eligible
        _add_shares(tw, sd.get("ticker"), issued, sd.get("name"))
    tw_quotes = _quote_map(quotes, "tw")
    for ticker in sorted(tw):
        row = tw[ticker]
        if row["shares"] <= 0:
            continue
        q = tw_quotes.get(ticker)
        line = _position("tw:" + ticker, "台股", ticker, row["name"], row["shares"], q, rates.get("TWD"))
        if line["flag"] == "quote_stale":
            stale.append(ticker)
        lines.append(line)

    def usd_book(section, market, prefix):
        bucket = {}
        for lot in ((h.get(section) or {}).get("lots") or []):
            _add_shares(bucket, lot.get("ticker"), lot.get("shares"), lot.get("name"))
        book = _quote_map(quotes, "us")
        fx = rates.get("USD")
        for ticker in sorted(bucket):
            row = bucket[ticker]
            if row["shares"] <= 0:
                continue
            q = book.get(ticker)
            line = _position(prefix + ticker, market, ticker, row["name"], row["shares"], q, fx)
            if line["flag"] == "quote_stale":
                stale.append(market + ":" + ticker)
            lines.append(line)

    usd_book("us", "美股", "us:")
    usd_book("etoro", "eToro", "etoro:")

    cn = {}
    for lot in ((h.get("cn") or {}).get("lots") or []):
        _add_shares(cn, lot.get("ticker"), lot.get("shares"), lot.get("name"))
    cn_quotes = _quote_map(quotes, "cn")
    fx = rates.get("CNY")
    for ticker in sorted(cn):
        row = cn[ticker]
        if row["shares"] <= 0:
            continue
        q = cn_quotes.get(ticker)
        line = _position("cn:" + ticker, "陸股", ticker, row["name"], row["shares"], q, fx)
        if line["flag"] == "quote_stale":
            stale.append(ticker)
        lines.append(line)
    return lines, stale


_CCY_NAME = {"USD": "美元", "CNY": "人民幣", "HKD": "港幣", "JPY": "日圓", "AUD": "澳幣", "TWD": "台幣"}


def _title(it):
    no = it.get("no")
    prefix = ""
    if no is not None and _num(no) is not None:
        prefix = "#" + str(int(no)) + " "
    text = (prefix + str(it.get("bank") or "") + " " + str(it.get("item") or "")).strip()
    ccy = str(it.get("currency") or "").upper()
    # Pending rows share the same bank/item text; keep the currency visible.
    if ccy and (it.get("kind") == "pending" or it.get("amount") is None):
        text += "（" + _CCY_NAME.get(ccy, ccy) + "）"
    return text


def _omit(title, detail, amount=None, ccy="", prominent=False):
    row = {"title": title, "detail": detail, "prominent": bool(prominent)}
    if amount is not None and ccy:
        row["amount"] = amount
        row["ccy"] = ccy
    return row


def _cash_line(key, market, name, amount, ccy, fx, status, flag, note):
    valued = amount is not None and fx is not None and status != "unpriced"
    return {
        "k": key,
        "type": "cash",
        "market": market,
        "ticker": "",
        "name": name,
        "qty": _round(amount, 4) if amount is not None else None,
        "price": 1.0 if valued or (amount is not None and fx is not None) else None,
        "ccy": ccy,
        "fx": fx,
        "status": status if fx is not None else "unpriced",
        "flag": flag if fx is not None else "",
        "note": note if fx is not None else (note + "；匯率讀不到，這筆不計入合計"),
        "twd": _round(amount * fx) if amount is not None and fx is not None else None,
    }


def _native_status(it, snap_date, as_of):
    maturity = str(it.get("maturity") or "")
    matured = bool(maturity) and maturity < snap_date
    approx = bool(it.get("approx") or it.get("unconfirmed") or it.get("pending_verify"))
    if matured:
        if it.get("renew") is True:
            note = "已到期，記錄是計劃續存，但沒有新約。本金仍估在合計裡，避免被看成提款。"
        elif it.get("pending_verify"):
            note = "已到期且待核對，餘額沒有改記。本金仍估在合計裡，避免被看成提款。"
        else:
            note = "已到期且不續存，本金應回到活期，但活期餘額沒有改記。仍估在合計裡，避免被看成提款。"
        if as_of and snap_date > as_of:
            note += " 金額基準日 " + as_of + "。"
        return "estimated", "matured", note
    if approx:
        note = "本金是估計或待確認，契約仍在到期日前，計入合計並標成估計。"
        if as_of and snap_date > as_of:
            note += " 金額基準日 " + as_of + "。"
        return "estimated", "approx", note
    if as_of and snap_date > as_of:
        return "stale", "stale_balance", "金額基準日 " + as_of + "，之後的進出沒有改檔，先沿用這筆餘額。"
    return "included", "", ""


def cash_lines(holdings, snap_date, rates):
    h = holdings or {}
    native = h.get("native_fx") or {}
    as_of = _date_of(native.get("as_of"))
    lines = []
    omitted = []
    for it in native.get("items") or []:
        kind = str(it.get("kind") or "")
        title = _title(it)
        amount = _num(it.get("amount"))
        ccy = str(it.get("currency") or "").upper()
        if kind in SKIP_KINDS or it.get("in_total") is False or amount is None:
            if kind == "pending" or amount is None:
                detail = "金額、利率或到期日待填，沒有可以計入的餘額。"
                prominent = True
            elif kind == "income":
                detail = "這是入帳紀錄，檔案標成不併入餘額，沒有放進合計。"
                prominent = True
            elif kind == "plan":
                detail = "只是計畫，檔案標成不計入。"
                prominent = False
            elif kind == "interest":
                detail = "只記利息，本金已在別列，不重複計入。"
                prominent = False
            elif kind == "summary":
                detail = "累計附註，不重複計入本金。"
                prominent = False
            else:
                detail = "檔案標成不計入，避免和已經轉走或轉回的餘額重複。"
                prominent = False
            omitted.append(_omit(title, detail, amount, ccy, prominent))
            continue
        status, flag, note = _native_status(it, snap_date, as_of)
        fx = rates.get(ccy)
        market = {"demand": "現金", "deposit": "定存", "structured": "結構性存款", "repo": "逆回購"}.get(kind, "現金")
        lines.append(_cash_line("cash:native:" + str(it.get("id") or title), market, title, amount, ccy, fx, status, flag, note))

    us = h.get("us") or {}
    summary = us.get("summary") or {}
    est = _num(summary.get("cash_estimated"))
    if est is not None:
        note = str(summary.get("cash_estimated_note") or "估計現金")
        stamp = str(summary.get("cash_statement_date") or "")
        if stamp:
            note += " 對帳單日 " + stamp + "。"
        lines.append(_cash_line(
            "cash:firstrade", "美股", "Firstrade 帳戶現金", est, "USD", rates.get("USD"),
            "estimated", "approx", note,
        ))
    else:
        omitted.append(_omit("Firstrade 帳戶現金", "沒有現金餘額可計。", prominent=True))

    et = h.get("etoro") or {}
    et_cash = _num(et.get("cash"))
    if et_cash is None:
        et_cash = _num(((et.get("summary") or {}).get("cash")))
    if et_cash is not None:
        et_as_of = _date_of(str(et.get("as_of") or ((et.get("summary") or {}).get("cash_as_of") or "")))
        if et_as_of and snap_date > et_as_of:
            status, flag, note = "stale", "stale_balance", "資料日 " + et_as_of + "，不是今日餘額，先沿用。"
        else:
            status, flag, note = "included", "", ""
        lines.append(_cash_line("cash:etoro", "eToro", "eToro 帳戶現金", et_cash, "USD", rates.get("USD"), status, flag, note))
    else:
        omitted.append(_omit("eToro 帳戶現金", "沒有現金餘額可計。", prominent=True))

    omitted.append(_omit(
        "台股帳戶現金",
        "holdings.json 沒有台股帳戶現金餘額，合計不含這一塊。",
        prominent=True,
    ))
    repo = (h.get("cn") or {}).get("repo") or {}
    old = _num(repo.get("open_principal"))
    if old:
        omitted.append(_omit(
            "招商證券 holdings 裡的國債逆回購",
            "檔內仍寫約 " + format(old, ",.0f") + " 人民幣（"
            + str(repo.get("open_code") or "") + "）。原生外幣已把這筆標成到期轉入 #9，合計改計 #9，不重複計。",
            old, "CNY", True,
        ))
    omitted.append(_omit(
        "外匯頁的換匯資金",
        "日圓換匯與 2020 年美元換匯只記換匯成本。原生外幣說明不列入。2020 年後 3 筆美元共 3.5 萬的去向待確認，沒有餘額可計，這裡不另計，避免和券商資產重複。",
        prominent=True,
    ))
    return lines, omitted


def _sum_twd(lines):
    total = 0.0
    any_value = False
    for line in lines:
        if line.get("twd") is None or line.get("status") == "unpriced":
            continue
        total += line["twd"]
        any_value = True
    if not any_value:
        return None
    return _round(total)


TW_OPEN = "09:00"
TW_CLOSE = "13:30"


def _hm(as_of):
    text = str(as_of or "")
    if len(text) >= 16 and text[10] == " ":
        return text[11:16]
    return ""


def _net_proceeds(sale):
    net = _num(sale.get("net_proceeds"))
    if net is not None:
        return net
    proceeds = _num(sale.get("proceeds"))
    if proceeds is None:
        price = _num(sale.get("sell_price"))
        shares = _num(sale.get("shares"))
        if price is not None and shares is not None:
            proceeds = price * shares
    if proceeds is None:
        return None
    fee = _num(sale.get("sell_fee")) or 0.0
    tax = _num(sale.get("tax")) or 0.0
    return proceeds - fee - tax


def _still_held(sell_date, snap_date, hm):
    """Whether shares sold on sell_date were still in the book at this snapshot.

    Realized sells store a date and no clock time. A snapshot after the Taiwan
    cash close is treated as after the sale; one before the open is treated as
    before it. A snapshot during the session cannot be ordered, so the shares
    stay in the position and the note says why.
    """
    if sell_date > snap_date:
        return True, ""
    if sell_date < snap_date:
        return False, ""
    if hm and hm > TW_CLOSE:
        return False, "賣出日只有日期、沒有成交時間。快照在台股收盤（13:30）之後，依當日已賣出計。"
    if hm and hm < TW_OPEN:
        return True, "賣出日只有日期、沒有成交時間。快照在開盤前，賣出的股數仍算在持股裡。"
    return True, "賣出日只有日期、沒有成交時間，快照又落在盤中，無法確定是否已成交。賣出的股數先仍算在持股裡。"


def _settled(settlement, snap_date, hm):
    if not settlement:
        return False, ""
    if snap_date > settlement:
        return True, ""
    if snap_date < settlement:
        return False, ""
    if hm and hm > TW_CLOSE:
        return True, "交割日只有日期。快照在當日收盤後，依款項已交割計。"
    return False, "交割日只有日期，快照還在當天收盤前，應收付先留在合計。"


def _append_note(row, text):
    text = (text or "").strip()
    if not text:
        return
    prev = (row.get("note") or "").strip()
    row["note"] = (prev + " " + text).strip() if prev else text


def apply_realized_sales(holdings, quotes, lines, omitted, snap_date, as_of, rates):
    """Put recorded sells on the correct side of this snapshot.

    holdings lots are the position after every recorded sale. Snapshots before
    the sell date still held those shares. Removing them is 資金進出: the
    shares leave at that snapshot's price, and net proceeds stay as a
    receivable until settlement. After settlement the file has no Taiwan
    broker-cash balance, so the proceeds are listed as omitted instead of
    being turned into a price loss.
    """
    hm = _hm(as_of)
    by_key = {row["k"]: row for row in lines}
    for sale in (holdings or {}).get("realized") or []:
        if str(sale.get("kind") or "sell") != "sell":
            continue
        if str(sale.get("currency") or "TWD").upper() != "TWD":
            continue
        ticker = str(sale.get("ticker") or "").strip()
        shares = _num(sale.get("shares"))
        sell_date = str(sale.get("sell_date") or "")
        if not ticker or shares is None or shares <= 0 or not sell_date:
            continue
        name = sale.get("name") or ticker
        held, timing = _still_held(sell_date, snap_date, hm)
        key = "tw:" + ticker
        if held:
            row = by_key.get(key)
            if row is None:
                quote = _quote_map(quotes, "tw").get(ticker)
                row = _position(key, "台股", ticker, name, shares, quote, rates.get("TWD"))
                lines.append(row)
                by_key[key] = row
            else:
                row["qty"] = _round(float(row["qty"]) + shares, 8)
                if row.get("price") is not None and row.get("fx") is not None and row.get("status") != "unpriced":
                    row["twd"] = _round(row["qty"] * row["price"] * row["fx"])
            _append_note(row, "這筆快照在賣出日之前，股數含尚未賣出的 " + _qty_text(shares) + " 股。" + timing)
            continue
        row = by_key.get(key)
        if row is not None:
            _append_note(row, timing)
        net = _net_proceeds(sale)
        title = ticker + " " + name + " 賣出應收付"
        if net is None:
            omitted.append(_omit(title, "賣出日已過，但沒有應收付金額，這筆款項不計入。" + timing, prominent=True))
            continue
        settlement = str(sale.get("settlement_date") or "")
        if not settlement:
            omitted.append(_omit(
                title,
                "賣出應收付沒有交割日，不把這筆款項留在合計。" + timing,
                net, "TWD", True,
            ))
            continue
        settled, settle_note = _settled(settlement, snap_date, hm)
        if settled:
            omitted.append(_omit(
                title,
                "交割日 " + settlement + " 已過。應收付 " + format(net, ",.0f")
                + " 台幣沒有對應的台股帳戶現金餘額，不留在合計。從合計移出是資金進出，不是投資虧損。"
                + settle_note,
                net, "TWD", True,
            ))
            continue
        note = (
            "賣出應收付 " + format(net, ",.0f") + " 台幣，交割日 " + settlement
            + "。股數減少換成這筆應收，算資金進出，不是股價虧損。" + timing
        )
        lines.append(_cash_line(
            "cash:recv:" + ticker + ":" + sell_date,
            "台股",
            title,
            net,
            "TWD",
            rates.get("TWD") or 1.0,
            "included",
            "receivable",
            note.strip(),
        ))
    return lines, omitted


def build_snapshot(holdings, quotes, origin="quote_snapshot"):
    date, as_of = snapshot_stamp(quotes)
    rates = fx_rates(quotes)
    stocks, quote_stale = stock_lines(holdings, quotes, rates)
    cash, omitted = cash_lines(holdings, date, rates)
    lines, omitted = apply_realized_sales(holdings, quotes, stocks + cash, omitted, date, as_of, rates)
    lines.sort(key=lambda row: row["k"])
    omitted.sort(key=lambda row: (not row.get("prominent"), row["title"]))
    gaps = [row["market"] + " " + row["name"] for row in lines if row["status"] == "unpriced"]
    fx_out = {}
    for ccy in ("USD", "CNY", "JPY", "HKD", "AUD", "TWD"):
        if rates.get(ccy) is not None:
            fx_out[ccy] = _round(rates[ccy], 6)
    return {
        "date": date,
        "as_of": as_of,
        "timezone": "Asia/Taipei",
        "origin": origin,
        "fx": fx_out,
        "total_twd": _sum_twd(lines),
        "complete": not gaps,
        "gaps": gaps,
        "quote_stale": quote_stale,
        "lines": lines,
        "omitted": omitted,
    }


def _raw(line):
    if not line or line.get("status") == "unpriced":
        return None
    qty = _num(line.get("qty"))
    price = _num(line.get("price"))
    fx = _num(line.get("fx"))
    if qty is None or price is None or fx is None:
        return None
    return qty * price * fx


def _part(value):
    return 0.0 if value is None else float(value)


def diff_days(prev, cur):
    prev_lines = {row["k"]: row for row in (prev.get("lines") or [])}
    cur_lines = {row["k"]: row for row in (cur.get("lines") or [])}
    price = fx_effect = flow = gap = 0.0
    movers = []
    flow_items = []
    for key in sorted(set(prev_lines) | set(cur_lines)):
        a = prev_lines.get(key)
        b = cur_lines.get(key)
        va = _raw(a)
        vb = _raw(b)
        if va is None and vb is None:
            continue
        if va is None or vb is None:
            absent = a if va is None else b
            # A line with no price is a quote gap. A line that is simply not in
            # the other snapshot is a quantity change (a buy, a sale, or cash
            # arriving), so it belongs in 資金進出.
            if absent is not None and (absent.get("status") == "unpriced" or _num(absent.get("price")) is None):
                gap += _part(vb) - _part(va)
                continue
            source = b if vb is not None else a
            if a is None:
                a = dict(source)
                a["qty"] = 0
            if b is None:
                b = dict(source)
                b["qty"] = 0
            va = _raw(a)
            vb = _raw(b)
        q0 = float(a["qty"])
        q1 = float(b["qty"])
        p0 = float(a["price"])
        p1 = float(b["price"])
        x0 = float(a["fx"])
        x1 = float(b["fx"])
        pe = q0 * (p1 - p0) * x0
        fe = q0 * p1 * (x1 - x0)
        fl = (q1 - q0) * p1 * x1
        price += pe
        fx_effect += fe
        flow += fl
        sample = b or a
        if sample.get("type") == "stock" and abs(vb - va) >= 50:
            movers.append({
                "ticker": sample.get("ticker") or "",
                "name": sample.get("name") or "",
                "market": sample.get("market") or "",
                "twd": _round(vb - va),
                "price_twd": _round(pe),
                "fx_twd": _round(fe),
                "flow_twd": _round(fl),
            })
        if abs(q1 - q0) > 1e-6:
            if sample.get("flag") == "receivable":
                detail = "應收付 " + _qty_text(q0) + " → " + _qty_text(q1) + " 台幣，算資金進出，不是股價損益。"
            else:
                detail = "數量 " + _qty_text(q0) + " → " + _qty_text(q1) + "，按較新的價格與匯率計入資金進出，不算投資損益。"
            flow_items.append({
                "name": (sample.get("market") or "") + " " + (sample.get("name") or key),
                "twd": _round(fl),
                "detail": detail,
            })
    prev_total = _num(prev.get("total_twd")) or 0.0
    cur_total = _num(cur.get("total_twd")) or 0.0
    change = _round(cur_total - prev_total)
    price_r = _round(price)
    fx_r = _round(fx_effect)
    flow_r = _round(flow)
    gap_r = _round(gap)
    plug = _round(change - (price_r + fx_r + flow_r + gap_r))
    flow_r = _round(flow_r + (plug or 0))
    movers.sort(key=lambda row: row["twd"] or 0, reverse=True)
    up, down = [], []
    for row in movers:
        twd = row["twd"] or 0
        if twd > 0 and len(up) < 5:
            up.append(_mover(row))
        if twd < 0:
            down.append(row)
    down.sort(key=lambda row: row["twd"])
    down = [_mover(row) for row in down[:5]]
    pct = None
    if prev_total:
        pct = _round(change / prev_total, 6)
    return {
        "date": cur.get("date"),
        "prev_date": prev.get("date"),
        "as_of": cur.get("as_of"),
        "prev_as_of": prev.get("as_of"),
        "total_twd": _round(cur_total),
        "prev_total_twd": _round(prev_total),
        "change_twd": change,
        "change_pct": pct,
        "price_twd": price_r,
        "fx_twd": fx_r,
        "flow_twd": flow_r,
        "gap_twd": gap_r,
        "rounding_twd": plug or 0,
        "movers_up": up,
        "movers_down": down,
        "flow_items": [row for row in flow_items if abs(row.get("twd") or 0) >= 1],
    }


def _qty_text(n):
    text = format(float(n), ",.4f").rstrip("0").rstrip(".")
    return text or "0"


def _mover(row):
    parts = (("股價", row["price_twd"]), ("匯率", row["fx_twd"]), ("股數", row["flow_twd"]))
    driver = max(parts, key=lambda item: abs(item[1] or 0))[0]
    out = dict(row)
    out["driver"] = driver
    return out


def recompute_changes(history):
    days = sorted(history.get("days") or [], key=lambda row: row.get("date") or "")
    history["days"] = days
    changes = []
    for i in range(1, len(days)):
        changes.append(diff_days(days[i - 1], days[i]))
    history["changes"] = changes
    history["updated_at"] = days[-1].get("as_of") if days else ""
    if not history.get("note"):
        history["note"] = NOTE
    return history


def upsert_day(history, snapshot):
    if not history or not isinstance(history, dict):
        history = empty_history()
    history.setdefault("schema", 1)
    history.setdefault("timezone", "Asia/Taipei")
    history.setdefault("currency", "TWD")
    history.setdefault("note", NOTE)
    days = [row for row in (history.get("days") or []) if row.get("date") != snapshot.get("date")]
    days.append(snapshot)
    history["days"] = days
    return recompute_changes(history)


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save_history(history, path):
    path = Path(path)
    text = json.dumps(history, ensure_ascii=False, indent=1) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def summarize(history):
    days = history.get("days") or []
    if not days:
        return "no snapshots"
    day = days[-1]
    lines = [
        "snapshot {date} {as_of} total {total} complete={complete} gaps={gaps}".format(
            date=day.get("date"),
            as_of=day.get("as_of"),
            total=day.get("total_twd"),
            complete=day.get("complete"),
            gaps=len(day.get("gaps") or []),
        )
    ]
    buckets = {"stock": 0.0, "included": 0.0, "stale": 0.0, "estimated": 0.0, "matured": 0.0}
    for row in day.get("lines") or []:
        if row.get("twd") is None:
            continue
        if row.get("type") == "stock":
            buckets["stock"] += row["twd"]
        elif row.get("status") == "estimated":
            buckets["estimated"] += row["twd"]
            if row.get("flag") == "matured":
                buckets["matured"] += row["twd"]
        elif row.get("status") == "stale":
            buckets["stale"] += row["twd"]
        else:
            buckets["included"] += row["twd"]
    lines.append(
        "stocks {stock:.0f} cash_current {included:.0f} stale {stale:.0f} estimated {estimated:.0f} of_which_matured {matured:.0f}".format(
            **buckets
        )
    )
    changes = history.get("changes") or []
    if changes:
        c = changes[-1]
        lines.append(
            "vs {prev}: change {change} price {price} fx {fx} flow {flow} gap {gap} pct {pct}".format(
                prev=c.get("prev_date"),
                change=c.get("change_twd"),
                price=c.get("price_twd"),
                fx=c.get("fx_twd"),
                flow=c.get("flow_twd"),
                gap=c.get("gap_twd"),
                pct=c.get("change_pct"),
            )
        )
        for label, rows in (("up", c.get("movers_up") or []), ("down", c.get("movers_down") or [])):
            for row in rows:
                lines.append(
                    "  {label} {market} {ticker} {name} {twd} ({driver})".format(
                        label=label,
                        market=row.get("market"),
                        ticker=row.get("ticker"),
                        name=row.get("name"),
                        twd=row.get("twd"),
                        driver=row.get("driver"),
                    )
                )
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdings", default=str(HOLDINGS_FILE))
    ap.add_argument("--quotes", default=str(QUOTES_FILE))
    ap.add_argument("--history", default=str(HISTORY_FILE))
    ap.add_argument("--origin", default="quote_snapshot")
    ap.add_argument("--no-write", action="store_true")
    args = ap.parse_args(argv)
    holdings = load_json(args.holdings)
    quotes = load_json(args.quotes)
    snapshot = build_snapshot(holdings, quotes, origin=args.origin)
    history_path = Path(args.history)
    if history_path.exists():
        try:
            history = load_json(history_path)
        except Exception:
            history = empty_history()
    else:
        history = empty_history()
    history = upsert_day(history, snapshot)
    print(summarize(history))
    if args.no_write:
        return 0
    save_history(history, history_path)
    print("history ->", history_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
