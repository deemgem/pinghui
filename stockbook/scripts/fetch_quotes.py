#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build quotes.json (a quote/FX snapshot) for the static GitHub Pages copy of 股票記錄本.

Uses the same public sources and parsing rules as server.py:
  TW : TWSE MIS  https://mis.twse.com.tw/stock/api/getStockInfo.jsp  (tse_ + otc_ channels),
       fallback Yahoo chart <ticker>.TW / <ticker>.TWO
  US : Yahoo chart query1/query2 (BRK.B -> BRK-B), fallback stooq CSV
  CN : Yahoo chart query1/query2 (<code>.SS for 6/5/9..., else <code>.SZ)
  FX : Yahoo chart  USD/TWD TWD=X|USDTWD=X ; CNY/TWD CNYTWD=X (cross USDTWD/USDCNY) ;
       JPY/TWD JPYTWD=X (cross USDTWD/USDJPY) ; HKD/TWD HKDTWD=X (cross USDTWD/USDHKD) ;
       AUD/TWD AUDTWD=X (cross USDTWD*AUDUSD)
Symbols come from holdings.json (lots + us/etoro/cn lots), like the page requests them.

No prices are invented. If a symbol or FX pair cannot be fetched this run, the value from the
previous quotes.json is kept and marked "stale": true (with its previous fetched_at). If there is
no previous value, it is simply left out.

Usage: python3 scripts/fetch_quotes.py [--out quotes.json]
"""
import argparse
import json
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOLDINGS_FILE = ROOT / "holdings.json"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)
TZ = timezone(timedelta(hours=8), name="Asia/Taipei")


def now_tw():
    return datetime.now(TZ)


def _num(v):
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if s in ("", "-", "--", "null", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _http_get(url, timeout=10):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "application/json,text/plain,*/*",
            "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _parse_mis(body):
    data = json.loads(body.decode("utf-8", "replace").lstrip())
    out = {}
    for row in data.get("msgArray") or []:
        ticker = str(row.get("c") or "").strip()
        if not ticker:
            continue
        price = _num(row.get("z"))
        trade = row.get("trade") or {}
        if price is None:
            price = _num(trade.get("z"))
        if price is None:
            bid = str(row.get("b") or "").split("_")[0]
            ask = str(row.get("a") or "").split("_")[0]
            b, a = _num(bid), _num(ask)
            if b and a:
                price = (b + a) / 2
            else:
                price = b or a
        prev = _num(row.get("y"))
        chg = None if price is None or prev is None else price - prev
        pct = None if chg is None or not prev else chg / prev * 100
        t = str(row.get("t") or (trade.get("t") if isinstance(trade, dict) else "") or "").strip()
        q = {
            "ticker": ticker,
            "name": row.get("n") or "",
            "price": price,
            "prev_close": prev,
            "change": None if chg is None else round(chg, 4),
            "change_pct": None if pct is None else round(pct, 4),
            "time": t,
            "source": "mis",
        }
        d = str(row.get("d") or "").strip()
        if len(d) == 8 and d.isdigit():
            q["date"] = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        out[ticker] = q
    return out


def _parse_yahoo(body, ticker):
    data = json.loads(body.decode("utf-8", "replace"))
    result = ((data.get("chart") or {}).get("result") or [None])[0]
    if not result:
        return None
    meta = result.get("meta") or {}
    price = _num(meta.get("regularMarketPrice"))
    prev = _num(meta.get("chartPreviousClose") or meta.get("previousClose"))
    if price is None:
        return None
    chg = None if prev is None else price - prev
    pct = None if chg is None or not prev else chg / prev * 100
    ts = meta.get("regularMarketTime")
    t = ""
    q_date = None
    if ts:
        dt = datetime.fromtimestamp(int(ts), TZ)
        t = dt.strftime("%H:%M:%S")
        q_date = dt.strftime("%Y-%m-%d")
    q = {
        "ticker": ticker,
        "name": meta.get("shortName") or "",
        "price": price,
        "prev_close": prev,
        "change": None if chg is None else round(chg, 4),
        "change_pct": None if pct is None else round(pct, 4),
        "time": t,
        "source": "yahoo",
    }
    if q_date:
        q["date"] = q_date
    return q


def fetch_mis(symbols):
    chs = []
    for s in symbols:
        chs.append(f"tse_{s}.tw")
        chs.append(f"otc_{s}.tw")
    url = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=" + "|".join(chs) + "&json=1&delay=0"
    return _parse_mis(_http_get(url))


def fetch_yahoo_tw(ticker):
    for suf in (".TW", ".TWO"):
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}{suf}?range=1d&interval=1d"
        try:
            q = _parse_yahoo(_http_get(url), ticker)
            if q and q.get("price") is not None:
                return q
        except Exception:
            continue
    return None


def get_tw(wanted):
    quotes, errors = {}, []
    try:
        quotes.update(fetch_mis(wanted))
    except Exception as e:
        errors.append("mis " + type(e).__name__)
    for s in wanted:
        if s not in quotes or quotes[s].get("price") is None:
            yq = fetch_yahoo_tw(s)
            if yq:
                quotes[s] = yq
    return {s: quotes[s] for s in wanted if s in quotes and quotes[s].get("price") is not None}, errors


def fetch_us_yahoo(sym):
    ysym = sym.replace(".", "-")
    for host in ("query1", "query2"):
        url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{ysym}?range=1d&interval=1d"
        try:
            q = _parse_yahoo(_http_get(url), sym)
            if q and q.get("price") is not None:
                q["currency"] = "USD"
                return q
        except Exception:
            continue
    return None


def fetch_us_stooq(syms):
    out = {}
    if not syms:
        return out
    q = ",".join(s.lower().replace(".", "-") + ".us" for s in syms)
    url = "https://stooq.com/q/l/?s=" + q + "&f=sd2t2ohlc&h&e=csv"
    body = _http_get(url).decode("utf-8", "replace").strip().splitlines()
    for line in body[1:]:
        parts = line.split(",")
        if len(parts) < 8:
            continue
        sym = parts[0].upper().replace(".US", "").replace("-", ".")
        price = _num(parts[7])
        if price is None:
            continue
        out[sym] = {"ticker": sym, "name": "", "price": price, "prev_close": None, "change": None,
                    "change_pct": None, "time": parts[2], "source": "stooq", "currency": "USD"}
    return out


def get_us(wanted):
    quotes, errors = {}, []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for s, q in zip(wanted, ex.map(fetch_us_yahoo, wanted)):
            if q:
                quotes[s] = q
    miss = [s for s in wanted if s not in quotes]
    if miss:
        try:
            quotes.update(fetch_us_stooq(miss))
        except Exception as e:
            errors.append("stooq " + type(e).__name__)
    return {s: quotes[s] for s in wanted if s in quotes}, errors


def _cn_yahoo_symbol(code):
    return code + (".SS" if code.startswith(("6", "5", "9")) else ".SZ")


def fetch_cn_yahoo(code):
    ysym = _cn_yahoo_symbol(code)
    for host in ("query1", "query2"):
        url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{ysym}?range=1d&interval=1d"
        try:
            q = _parse_yahoo(_http_get(url), code)
            if q and q.get("price") is not None:
                q["currency"] = "CNY"
                q["yahoo"] = ysym
                return q
        except Exception:
            continue
    return None


def get_cn(wanted):
    quotes = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for s, q in zip(wanted, ex.map(fetch_cn_yahoo, wanted)):
            if q:
                quotes[s] = q
    return quotes, []


def _yahoo_fx_price(sym):
    for host in ("query1", "query2"):
        url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}?range=1d&interval=1d"
        try:
            q = _parse_yahoo(_http_get(url), sym)
            if q and q.get("price"):
                return float(q["price"])
        except Exception:
            continue
    return None


FX_RULES = {
    "USD/TWD": (20, 50, ("TWD=X", "USDTWD=X"), None, None),
    "CNY/TWD": (3, 8, ("CNYTWD=X",), "USDCNY=X", "div"),
    "JPY/TWD": (0.05, 0.5, ("JPYTWD=X",), "USDJPY=X", "div"),
    "HKD/TWD": (2, 8, ("HKDTWD=X",), "USDHKD=X", "div"),
    "AUD/TWD": (10, 40, ("AUDTWD=X",), "AUDUSD=X", "mul"),
}


def fetch_fx_pair(pair, stamp):
    lo, hi, direct, cross_sym, op = FX_RULES[pair]
    for sym in direct:
        price = _yahoo_fx_price(sym)
        if price and lo <= price <= hi:
            return {"rate": round(price, 4), "source": "yahoo"}
    if cross_sym:
        usd_twd = _yahoo_fx_price("USDTWD=X") or _yahoo_fx_price("TWD=X")
        other = _yahoo_fx_price(cross_sym)
        if usd_twd and other and other > 0:
            cross = usd_twd / other if op == "div" else usd_twd * other
            if lo <= cross <= hi:
                return {"rate": round(cross, 4), "source": "yahoo-cross"}
    return None


def _uniq(seq, norm):
    out, seen = [], set()
    for s in seq:
        s = norm(s)
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _tw_norm(s):
    s = str(s).strip().upper()
    s = re.sub(r"^(TSE_|OTC_)", "", s)
    s = re.sub(r"\.(TW|TWO)$", "", s)
    return re.sub(r"[^A-Z0-9]", "", s)


def symbols_from_holdings():
    h = json.loads(HOLDINGS_FILE.read_text(encoding="utf-8"))
    tw = _uniq([x.get("ticker", "") for x in h.get("lots") or []], _tw_norm)
    us_raw = [x.get("ticker", "") for x in ((h.get("us") or {}).get("lots") or [])]
    us_raw += [x.get("ticker", "") for x in ((h.get("etoro") or {}).get("lots") or [])]
    us = _uniq(us_raw, lambda s: re.sub(r"[^A-Z0-9.\-]", "", str(s).strip().upper()))
    cn = _uniq([x.get("ticker", "") for x in ((h.get("cn") or {}).get("lots") or [])],
               lambda s: re.sub(r"[^0-9]", "", str(s).strip()))
    return tw, us, cn


def merge_block(prev_block, wanted, fresh, stamp_full, stamp_hm):
    prev_q = (prev_block or {}).get("quotes") or {}
    out, stale_syms, missing = {}, [], []
    for s in wanted:
        if s in fresh:
            q = dict(fresh[s])
            q["fetched_at"] = stamp_full
            q.pop("stale", None)
            out[s] = q
        elif s in prev_q and prev_q[s].get("price") is not None:
            q = dict(prev_q[s])
            q.setdefault("fetched_at", (prev_block or {}).get("fetched_at", ""))
            q["stale"] = True
            out[s] = q
            stale_syms.append(s)
        else:
            missing.append(s)
    status = {
        "requested": len(wanted),
        "ok": len(out),
        "fresh": len(wanted) - len(stale_syms) - len(missing),
        "stale": stale_syms,
        "missing": missing,
    }
    # updated_at shown by the page: snapshot time if everything fresh, else say it is older data
    upd = stamp_hm
    if stale_syms or missing:
        upd = stamp_hm + ("（部分為上次資料）" if stale_syms else "（部分讀不到）")
    block = {"updated_at": upd, "fetched_at": stamp_full, "timezone": "Asia/Taipei",
             "stale": bool(stale_syms), "quotes": out}
    return block, status


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "quotes.json"))
    args = ap.parse_args()
    out_path = Path(args.out)
    prev = {}
    if out_path.exists():
        try:
            prev = json.loads(out_path.read_text(encoding="utf-8"))
        except Exception:
            prev = {}

    t0 = now_tw()
    stamp_full = t0.strftime("%Y-%m-%d %H:%M")
    stamp_hm = t0.strftime("%m-%d %H:%M")
    tw, us, cn = symbols_from_holdings()

    tw_q, tw_err = get_tw(tw) if tw else ({}, [])
    us_q, us_err = get_us(us) if us else ({}, [])
    cn_q, cn_err = get_cn(cn) if cn else ({}, [])

    snap = {"generated_at": stamp_full, "generated_at_iso": t0.isoformat(timespec="seconds"),
            "timezone": "Asia/Taipei"}
    status = {}
    for key, wanted, fresh, errs in (("tw", tw, tw_q, tw_err), ("us", us, us_q, us_err), ("cn", cn, cn_q, cn_err)):
        snap[key], status[key] = merge_block(prev.get(key), wanted, fresh, stamp_full, stamp_hm)
        if errs:
            status[key]["errors"] = errs

    fx_out, fx_stale, fx_missing = {}, [], []
    prev_fx = prev.get("fx") or {}
    for pair in FX_RULES:
        live = None
        try:
            live = fetch_fx_pair(pair, stamp_full)
        except Exception:
            live = None
        if live:
            fx_out[pair] = {"ok": True, "pair": pair, "rate": live["rate"], "updated_at": stamp_hm,
                            "timezone": "Asia/Taipei", "source": live["source"], "stale": False,
                            "fetched_at": stamp_full}
        elif (prev_fx.get(pair) or {}).get("rate"):
            rec = dict(prev_fx[pair])
            rec["stale"] = True
            fx_out[pair] = rec
            fx_stale.append(pair)
        else:
            fx_missing.append(pair)
    snap["fx"] = fx_out
    status["fx"] = {"requested": len(FX_RULES), "ok": len(fx_out),
                    "fresh": len(fx_out) - len(fx_stale), "stale": fx_stale, "missing": fx_missing}
    snap["status"] = status

    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(out_path)

    for k in ("tw", "us", "cn", "fx"):
        st = status[k]
        print(f"{k}: {st['fresh']}/{st['requested']} fresh, stale={st['stale']}, missing={st['missing']}"
              + (f", errors={st['errors']}" if st.get("errors") else ""))
    print("snapshot", stamp_full, "->", out_path)
    # Fail the run only if nothing at all could be fetched and there was no earlier snapshot.
    if all(status[k]["ok"] == 0 for k in ("tw", "us", "cn", "fx")):
        print("no quotes available", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
