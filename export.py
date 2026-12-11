#!/usr/bin/env python3
"""Export OCS trading lanes to the public CSV files this site reads.

Runs on the trading machine after the US close. Standard library only.
It only READS the lanes' own files; it never calls a broker or exchange API.
Everything it writes goes to ./data (or --out), and publish.sh commits that.

    python3 -I export.py [--out DIR] [--only LANE ...]

Source locations come from environment variables (no defaults; see publish.sh):
    OCS_IDX_QUALITY   idx-paper-quality folder (reports/pnl_<D>.json, reports/<D>.json)
    OCS_IDX_PAPER     idx-paper folder (chain.jsonl, sessions/<D>/intents.json)
    OCS_PE1           PE-1 folder (trades/*.jsonl, sessions/<D>/...)
    OCS_FWD_ALT1      fwd_alt1_paper_v1 folder (ledger/forward_rows.csv, derived/real_rows.csv)
    OCS_HSL1          hedged-straddle run folder (decisions/<D>_<COIN>.json)

If one lane's source is missing or fails to parse, that lane's previously
published rows are kept unchanged and the other lanes still update.

Output files (all in --out):
    lanes.csv   lane,name,market,money,venue,started,state,unit,unit_label,description
    daily.csv   lane,day,status,pnl,cum_pnl,fees,note   status: traded | no_trade | no_fill | missed | settlement
                P&L is booked on the day a position closes, not the day it opens.
    trades.csv  lane,trade_id,opened,closed,symbol,position,qty,entry,exit,risk,pnl,return_pct,fees,status,note
                risk = capital at risk (most the position can lose), return_pct = pnl / risk * 100
                group = legs that form one position (an IDX cell: straddles + SPY hedge); the page sums them
    updated.txt UTC time of this export
"""
import argparse
import csv
import datetime as dt
import glob
import json
import os
import re
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))

# Source paths are machine-specific and are kept out of this public repo: publish.sh loads them
# from ~/.config/public-paper-trading.env on the trading machine.
SRC = {
    "idx_quality": os.environ.get("OCS_IDX_QUALITY", ""),
    "idx_paper": os.environ.get("OCS_IDX_PAPER", ""),
    "pe1": os.environ.get("OCS_PE1", ""),
    "fwd_alt1": os.environ.get("OCS_FWD_ALT1", ""),
    "hsl1": os.environ.get("OCS_HSL1", ""),
}

LANE_COLS = ["lane", "name", "market", "money", "venue", "started", "state", "unit", "unit_label", "description"]
DAILY_COLS = ["lane", "day", "status", "pnl", "cum_pnl", "fees", "note"]
TRADE_COLS = ["lane", "trade_id", "group", "opened", "closed", "expiry", "symbol", "position", "qty", "entry", "exit", "risk", "pnl", "return_pct", "fees", "status", "note"]

# plain-English trade states
STATUS_WORDS = {"closed": "closed", "settled": "settled at expiry", "expired unclosed": "expired, shares sold",
                "not filled": "not filled", "open": "open", "expiry pending": "awaiting expiry"}

# ---------- helpers ----------

# Anything that looks like a broker order id, account number, key or wallet address is removed.
_SECRETISH = [
    (re.compile(r"ocsd-[A-Za-z0-9_\-]+"), "order"),
    (re.compile(r"\b0x[0-9a-fA-F]{16,}\b"), "[address]"),
    (re.compile(r"\b[A-Z]{1,4}[0-9A-Z]*[0-9]{6,}\b"), "[id]"),  # account-number shaped tokens (start with capitals)
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"), "[id]"),
]


def clean(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.6g}" if abs(v) < 1e-3 and v != 0 else f"{round(v, 4)}"
    s = str(v).replace("\n", " ").strip()
    for rx, rep in _SECRETISH:
        s = rx.sub(rep, s)
    return s


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def read_jsonl(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def fnum(v):
    try:
        if v is None or v == "":
            return None
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def next_day(d):
    return (dt.date.fromisoformat(d) + dt.timedelta(days=1)).isoformat()


def is_day(s):
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", s or ""))


# ---------- IDX V1 (Alpaca paper) ----------

def lane_idx():
    q, p = SRC["idx_quality"], SRC["idx_paper"]
    pnl_files = sorted(glob.glob(os.path.join(q, "reports", "pnl_*.json")))
    if not pnl_files:
        raise FileNotFoundError("no reports/pnl_*.json")
    rows = read_json(pnl_files[-1])  # each file is a full cumulative snapshot

    trades, realised = [], defaultdict(float)
    for i, r in enumerate(rows):
        structure = str(r.get("structure", ""))
        kind = r.get("kind", "")
        opened = structure[:10] if is_day(structure[:10]) else ""
        probe = "probe" in kind
        symbol = "SPY" if probe else structure.split()[-1] if " " in structure else ""
        status = r.get("status", "")
        closed = ""
        if status in ("closed", "expired unclosed", "settled"):
            closed = r.get("exit_session") or r.get("expiry") or ""
            # a structure that was assigned and flattened later realises on the flatten day
            for ev in r.get("expiry_events") or []:
                m = re.search(r"FLATTEN .* on (\d{4}-\d{2}-\d{2})", ev)
                if m:
                    closed = max(closed, m.group(1))
        pnl = fnum(r.get("paper_pnl_before_fees"))
        if pnl is not None and closed:
            realised[closed] += pnl
        entry, lots = fnum(r.get("paper_entry")), fnum(r.get("lots")) or 1
        risk = None
        if entry is not None and entry > 0:
            # long straddle: the most it can lose is the premium paid
            risk = entry * 100 * lots
            position = f"Long {symbol} straddle"
        elif entry is not None and entry < 0:
            # short SPY iron fly (credit): max loss is the wider wing less the credit received
            strikes = defaultdict(list)
            for leg in (r.get("legs") or []) + (r.get("expiry_events") or []):
                for cp, k in re.findall(r"SPY\d{6}([CP])(\d{8})", str(leg)):
                    strikes[cp].append(int(k) / 1000)
            puts, calls = sorted(set(strikes["P"])), sorted(set(strikes["C"]))
            if len(puts) >= 2 and len(calls) >= 2:
                width = max(puts[-1] - puts[0], calls[-1] - calls[0])
                risk = (width + entry) * 100 * lots
            position = "Short SPY iron fly" + (" (probe)" if probe else " (hedge)")
        else:
            position = f"Long {symbol} straddle" if "straddle" in kind else kind
        note = []
        if fnum(r.get("model_pnl")) is not None:
            note.append(f"model P&L {r['model_pnl']:+,.0f}")
        if probe:
            note.append("test order outside the signal")
        trades.append({
            "lane": "idx-v1",
            "trade_id": f"idx-{opened}-{symbol or 'x'}-{i}" if probe else clean(structure),
            # one IDX cell = its straddles plus the SPY fly that hedges them; returns are judged per cell
            "group": "" if probe else clean(structure.split()[0]),
            "opened": opened, "closed": closed, "symbol": symbol,
            "expiry": r.get("expiry") or (structure.split("/")[1] if structure.count("/") >= 2 else ""),
            "position": position, "qty": int(lots),
            "entry": abs(entry) if entry is not None else None, "exit": abs(fnum(r.get("paper_exit"))) if fnum(r.get("paper_exit")) is not None else None,
            "risk": risk, "pnl": pnl, "fees": "", "status": STATUS_WORDS.get(status, status), "note": "; ".join(note),
        })

    # sessions from the hash chain; entry vs exit-only from that session's intents
    fees = {}
    for f in glob.glob(os.path.join(q, "reports", "????-??-??.json")):
        try:
            for s in read_json(f):
                if isinstance(s, dict) and s.get("session"):
                    fees[s["session"]] = fees.get(s["session"], 0.0) + (fnum(s.get("fees_usd")) or 0.0)
        except (ValueError, OSError):
            pass

    filled_days = {t["opened"] for t in trades if t["entry"] is not None}
    daily = {}
    chain = os.path.join(p, "chain.jsonl")
    for c in read_jsonl(chain) if os.path.exists(chain) else []:
        d = c.get("session")
        if not is_day(d):
            continue
        status, note = "no_trade", ""
        if c.get("status") == "INTENTS":
            try:
                it = read_json(os.path.join(p, "sessions", d, "intents.json"))
                if it.get("entries") == "CELLS":
                    names = [n.get("underlying") for cell in it.get("cells", []) for n in cell.get("names", [])]
                    names = " ".join(n for n in names if n)
                    if d in filled_days:
                        status, note = "traded", "opened: " + names
                    else:
                        status, note = "no_fill", f"signal for {names}; no orders filled"
                else:
                    note = "exits only"
            except (OSError, ValueError):
                status, note = ("traded" if d in filled_days else "no_trade"), ""
        daily[d] = {"lane": "idx-v1", "day": d, "status": status, "note": note}
    for d, v in realised.items():
        daily.setdefault(d, {"lane": "idx-v1", "day": d, "status": "settlement", "note": "expiry or flatten"})
    for d, row in daily.items():
        row["pnl"] = realised.get(d) if d in realised else (0.0 if row["status"] != "missed" else "")
        row["fees"] = fees.get(d, "")
    return list(daily.values()), trades


# ---------- PE-1 (Alpaca paper) ----------

def lane_pe1():
    base = SRC["pe1"]
    if not os.path.isdir(os.path.join(base, "trades")):
        raise FileNotFoundError("no PE-1 trades folder")
    files = sorted(glob.glob(os.path.join(base, "trades", "*.jsonl")))
    trades, daily = [], {}
    for f in files:
        ev = read_jsonl(f)
        o = next((e for e in ev if e.get("event") == "open_sent"), {})
        meta = o.get("meta") or {}
        sess = o.get("session") or ""
        units = fnum(meta.get("units")) or 1
        open_final = next((e for e in ev if e.get("event") == "open_final"), {})
        close_sent = next((e for e in ev if e.get("event") == "close_sent"), {})
        close_final = next((e for e in ev if e.get("event") == "close_final"), {})
        settled = next((e for e in ev if e.get("event") == "settled"), {})
        filled_open = open_final.get("final") == "filled"
        filled_close = close_final.get("final") == "filled"
        cash, shares, last_limit = 0.0, 0.0, None
        for e in ev:
            if e.get("event") == "hedge_sent":
                last_limit = fnum(e.get("limit"))
            elif e.get("event") == "hedge_final" and e.get("final") == "filled" and last_limit is not None:
                n = fnum(e.get("filled")) or 0.0
                cash -= n * last_limit
                shares += n
        entry, exit_ = fnum(meta.get("combo")), fnum(close_sent.get("combo"))
        pnl, status = None, settled.get("reason") or ("open" if filled_open else open_final.get("final", ""))
        if filled_open and filled_close and entry is not None and exit_ is not None and abs(shares) < 1e-9:
            pnl = (exit_ - entry) * 100 * units + cash
            status = "closed"
        elif not filled_open:
            status = "not filled"
        close_day = settled.get("session") or close_final.get("session") or ""
        if pnl is None and filled_open and settled.get("reason") == "flat":
            status = "closed, P&L not recorded"  # flat at settlement but the log lacks a close price
        trades.append({
            "lane": "pe1", "trade_id": os.path.basename(f)[:-6], "opened": sess, "expiry": meta.get("expiry", ""),
            "closed": close_day if pnl is not None or status.startswith("closed") else "", "symbol": meta.get("underlying", ""),
            "position": f"Long {meta.get('underlying', '')} straddle, share-hedged" + (" (probe)" if meta.get("probe") else ""),
            "qty": int(units), "entry": entry if filled_open else None, "exit": exit_ if filled_close else None,
            "risk": entry * 100 * units if filled_open and entry else None,
            "pnl": pnl, "fees": "", "status": status,
            "note": "approximate: from limit prices" if pnl is not None else "",
        })
        if sess:
            daily[sess] = {"lane": "pe1", "day": sess, "status": "traded" if filled_open else "no_trade",
                           "note": f"{meta.get('underlying', '')} probe" + ("" if filled_open else ", not filled")}
        if pnl is not None and close_day:
            row = daily.setdefault(close_day, {"lane": "pe1", "day": close_day, "status": "settlement", "note": ""})
            row["pnl"] = (fnum(row.get("pnl")) or 0.0) + pnl

    # sessions with no trade, from the bridge's run summaries or journals
    for sd in glob.glob(os.path.join(base, "sessions", "????-??-??")):
        d = os.path.basename(sd)
        if d in daily:
            continue
        note = ""
        for rf in sorted(glob.glob(os.path.join(sd, "runs", "*.json"))):
            try:
                skipped = read_json(rf).get("skipped") or []
                if skipped:
                    note = "signal: no trade" if "NO_TRADE" in json.dumps(skipped) else clean(skipped[0].get("reason", ""))
            except (OSError, ValueError, AttributeError):
                pass
        daily[d] = {"lane": "pe1", "day": d, "status": "no_trade", "note": note}
    for row in daily.values():
        row.setdefault("pnl", 0.0)
        row["fees"] = ""
    return list(daily.values()), trades


# ---------- FWD-ALT-1 (simulated) ----------

TICKET = 150.0  # FWD-ALT-1 judges every trade per $150 ticket; that ticket is its capital basis

def lane_fwd_alt1():
    base = SRC["fwd_alt1"]
    rows = read_csv(os.path.join(base, "ledger", "forward_rows.csv"))
    real = {}
    rp = os.path.join(base, "derived", "real_rows.csv")
    if os.path.exists(rp):
        for r in read_csv(rp):
            real[(r["coin"], r["date"])] = r
    by_day = defaultdict(list)
    trades = []
    for r in rows:
        d, coin = r.get("date", ""), r.get("coin", "")
        if not is_day(d):
            continue
        by_day[d].append(r)
        if r.get("fire") != "1":
            continue
        rr = real.get((coin, d))
        note = []
        if rr and rr.get("status") == "ok" and fnum(rr.get("real_per150")) is not None:
            note.append(f"re-priced on real order book: {float(rr['real_per150']):+.2f}")
        note.append(f"x24 {float(r['x24']):.3f}" if fnum(r.get("x24")) is not None else "")
        trades.append({
            "lane": "fwd-alt1", "trade_id": f"fwd-alt1-{d}-{coin}", "opened": d, "closed": next_day(d), "expiry": next_day(d),
            "symbol": coin, "position": f"Short {coin} 1-day option, hedged", "qty": 1,
            "entry": r.get("proceeds"), "exit": r.get("pay"), "risk": TICKET, "pnl": fnum(r.get("plain")),
            "fees": fnum(r.get("fee")), "status": "closed", "note": "; ".join(n for n in note if n),
        })
    daily = []
    for d, rs in by_day.items():
        fired = [r for r in rs if r.get("fire") == "1"]
        x = ", ".join(f"{r['coin']} {float(r['x24']):.2f}" for r in rs if fnum(r.get("x24")) is not None)
        daily.append({"lane": "fwd-alt1", "day": d, "status": "traded" if fired else "no_trade",
                      "pnl": sum(fnum(r.get("plain")) or 0.0 for r in fired),
                      "fees": sum(fnum(r.get("fee")) or 0.0 for r in fired) if fired else "",
                      "note": f"x24: {x}"})
    return daily, trades


# ---------- HSL1 (real money) ----------

def lane_hsl1():
    base = SRC["hsl1"]
    days = defaultdict(list)
    for f in sorted(glob.glob(os.path.join(base, "decisions", "*_*.json"))):
        d, coin = os.path.basename(f)[:-5].split("_", 1)
        if is_day(d):
            days[d].append((coin, read_json(f)))
    if not days:
        raise FileNotFoundError("no HSL1 decisions")
    daily = []
    for d, recs in days.items():
        notes, entered, excluded = [], False, 0
        for coin, r in sorted(recs):
            dec = r.get("decision") or {}
            inp = dec.get("inputs") or {}
            if dec.get("excluded"):
                excluded += 1
                notes.append(f"{coin} not checked ({dec['excluded'].replace('_', ' ')})")
                continue
            entered = entered or bool(dec.get("enter"))
            x24, thr = fnum(inp.get("x24")), fnum(dec.get("threshold"))
            notes.append(f"{coin} x24 {x24:.2f}" + (f" vs {thr:g} needed" if thr is not None else "") + (", entered" if dec.get("enter") else ""))
        status = "traded" if entered else "missed" if excluded == len(recs) else "no_trade"
        # Fills and P&L are not wired until the lane's first entry: its option journal is empty so far.
        daily.append({"lane": "hsl1", "day": d, "status": status, "pnl": 0.0 if not entered else "",
                      "fees": "", "note": "; ".join(notes)})
    return daily, []


LANES = {"idx-v1": lane_idx, "pe1": lane_pe1, "fwd-alt1": lane_fwd_alt1, "hsl1": lane_hsl1}


# ---------- output ----------

def write_csv(path, cols, rows):
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: clean(r.get(k)) for k in cols})
    os.replace(tmp, path)


def previous(path, lane):
    if not os.path.exists(path):
        return []
    return [r for r in read_csv(path) if r.get("lane") == lane]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(HERE, "data"))
    ap.add_argument("--only", nargs="*", help="only re-export these lanes; keep the others as published")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    cfg = read_json(os.path.join(HERE, "config", "lanes.json"))["lanes"]

    all_daily, all_trades, failed = [], [], []
    for lane in cfg:
        lid = lane["lane"]
        fn = LANES.get(lid)
        if fn is None or (args.only and lid not in args.only):
            daily, trades = previous(os.path.join(args.out, "daily.csv"), lid), previous(os.path.join(args.out, "trades.csv"), lid)
        else:
            try:
                daily, trades = fn()
            except Exception as e:  # keep what was published, report, carry on
                failed.append(f"{lid}: {type(e).__name__}: {e}")
                daily, trades = previous(os.path.join(args.out, "daily.csv"), lid), previous(os.path.join(args.out, "trades.csv"), lid)
            else:
                for t in trades:
                    rk, pn = fnum(t.get("risk")), fnum(t.get("pnl"))
                    t["return_pct"] = pn / rk * 100 if rk and pn is not None else None
                daily.sort(key=lambda r: r["day"])
                cum = 0.0
                for r in daily:
                    cum += fnum(r.get("pnl")) or 0.0
                    r["cum_pnl"] = round(cum, 6)
        if not lane.get("started") and daily:
            lane["started"] = min(r["day"] for r in daily)
        all_daily += daily
        all_trades += trades

    write_csv(os.path.join(args.out, "lanes.csv"), LANE_COLS, cfg)
    write_csv(os.path.join(args.out, "daily.csv"), DAILY_COLS, sorted(all_daily, key=lambda r: (r["lane"], r["day"])))
    write_csv(os.path.join(args.out, "trades.csv"), TRADE_COLS,
              sorted(all_trades, key=lambda r: (r["lane"], r.get("opened") or "", r.get("trade_id") or "")))
    with open(os.path.join(args.out, "updated.txt"), "w") as f:
        f.write(dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC") + "\n")
    for m in failed:
        print("lane not updated:", m, file=sys.stderr)
    print(f"exported {len(all_daily)} daily rows, {len(all_trades)} trades; {len(failed)} lane(s) kept as before")


if __name__ == "__main__":
    main()
