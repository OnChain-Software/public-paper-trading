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
    OCS_VT1           vt1_paper.jsonl
    OCS_VT1_BOOK      which VT-1 book to publish (default inv_sigma)
    OCS_HSL1          hedged-straddle run folder (decisions/<D>_<COIN>.json)
    OCS_RFW30         RFW30 journal folder (structure-rfw30-<COIN>-<YYYYMMDD>.jsonl)
    OCS_RFW30_HISTORY read-only venue snapshots (rfw30-venue-history.jsonl); only cum_realised_pnl is used

If one lane's source is missing or fails to parse, that lane's previously
published rows are kept unchanged and the other lanes still update.

Output files (all in --out):
    lanes.csv   lane,name,market,money,venue,started,state,unit,unit_label,description
    daily.csv   lane,day,status,pnl,cum_pnl,fees,note          status: traded | no_trade | missed | settlement
    trades.csv  lane,trade_id,opened,closed,symbol,structure,qty,entry,exit,pnl,fees,status,note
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
    "vt1": os.environ.get("OCS_VT1", ""),
    "vt1_book": os.environ.get("OCS_VT1_BOOK", "inv_sigma"),
    "vt1_phases": os.environ.get("OCS_VT1_PHASES", "live_paper"),
    "hsl1": os.environ.get("OCS_HSL1", ""),
    "rfw30": os.environ.get("OCS_RFW30", ""),
    "rfw30_history": os.environ.get("OCS_RFW30_HISTORY", ""),
}

LANE_COLS = ["lane", "name", "market", "money", "venue", "started", "state", "unit", "unit_label", "description"]
DAILY_COLS = ["lane", "day", "status", "pnl", "cum_pnl", "fees", "note"]
TRADE_COLS = ["lane", "trade_id", "opened", "closed", "symbol", "structure", "qty", "entry", "exit", "pnl", "fees", "status", "note"]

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
        note = []
        if fnum(r.get("model_pnl")) is not None:
            note.append(f"model {r['model_pnl']:+.0f}")
        if probe:
            note.append("probe order, no signal")
        trades.append({
            "lane": "idx-v1",
            "trade_id": f"idx-{opened}-{symbol or 'x'}-{i}" if probe else clean(structure),
            "opened": opened, "closed": closed, "symbol": symbol,
            "structure": kind, "qty": r.get("lots", ""),
            "entry": r.get("paper_entry"), "exit": r.get("paper_exit"),
            "pnl": pnl, "fees": "", "status": status, "note": "; ".join(note),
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
                    status = "traded"
                    names = [n.get("underlying") for cell in it.get("cells", []) for n in cell.get("names", [])]
                    note = "entries: " + " ".join(n for n in names if n)
                else:
                    note = "exits only"
            except (OSError, ValueError):
                status, note = "traded", ""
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
        trades.append({
            "lane": "pe1", "trade_id": os.path.basename(f)[:-6], "opened": sess,
            "closed": close_day if pnl is not None else "", "symbol": meta.get("underlying", ""),
            "structure": "straddle + share hedge" + (" (probe)" if meta.get("probe") else ""),
            "qty": int(units), "entry": entry if filled_open else None, "exit": exit_ if filled_close else None,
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
            "lane": "fwd-alt1", "trade_id": f"fwd-alt1-{d}-{coin}", "opened": d, "closed": next_day(d),
            "symbol": coin, "structure": "1-day option, hedged", "qty": "$150",
            "entry": r.get("proceeds"), "exit": r.get("pay"), "pnl": fnum(r.get("plain")),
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


# ---------- VT-1 (simulated) ----------

def lane_vt1():
    book, phases = SRC["vt1_book"], set(SRC["vt1_phases"].split(","))
    acc = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0, 0]))  # day -> symbol -> [book, unmanaged, hours]
    for r in read_jsonl(SRC["vt1"]):
        if r.get("phase") not in phases:
            continue
        ts, sym, sizes = r.get("ts", ""), r.get("symbol", ""), r.get("sizes") or {}
        ret, fund = fnum(r.get("ret")), fnum(r.get("funding")) or 0.0
        size = fnum(sizes.get(book))
        if ret is None or size is None or not is_day(ts[:10]):
            continue
        a = acc[ts[:10]][sym]
        a[0] += size * (ret - fund)  # long book: price return minus funding paid, per unit of size
        a[1] += (fnum(sizes.get("unmanaged")) or 1.0) * (ret - fund)
        a[2] += 1
    daily = []
    for d, syms in acc.items():
        n = len(syms)
        b = sum(v[0] for v in syms.values()) / n * 100
        u = sum(v[1] for v in syms.values()) / n * 100
        hours = min(v[2] for v in syms.values())
        daily.append({"lane": "vt1", "day": d, "status": "traded", "pnl": b, "fees": "",
                      "note": f"unmanaged {u:+.2f}%" + (f"; {hours} of 24 hours" if hours < 24 else "")})
    return daily, []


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


# ---------- RFW30 (real money, retired) ----------

def _find(obj, key):
    """All values stored under `key` anywhere inside obj."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                yield v
            yield from _find(v, key)
    elif isinstance(obj, list):
        for v in obj:
            yield from _find(v, key)


def _ms_day(ms):
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).date().isoformat()


def lane_rfw30():
    jdir, hist = SRC["rfw30"], SRC["rfw30_history"]
    files = sorted(glob.glob(os.path.join(jdir, "structure-rfw30-*.jsonl")))
    if not files:
        raise FileNotFoundError("no RFW30 structure journals")
    trades, decided = [], {}
    for f in files:
        m = re.search(r"structure-rfw30-([A-Z]+)-(\d{8})\.jsonl$", f)
        if not m:
            continue
        coin, d = m.group(1), f"{m.group(2)[:4]}-{m.group(2)[4:6]}-{m.group(2)[6:]}"
        steps = [s for rec in read_jsonl(f) for s in _find(rec, "step") if isinstance(s, dict)]
        if not steps:
            continue
        final = steps[-1].get("to_state", "")
        if final == "intent_no_action":
            decided.setdefault(d, set())
            continue
        decided.setdefault(d, set()).add(coin)
        execs = [e for s in steps for lst in _find(s, "executions") if isinstance(lst, list) for e in lst if isinstance(e, dict)]
        execs = list({(e.get("symbol"), e.get("side"), e.get("quantity"), e.get("price"), e.get("executed_at_unix_ms")): e for e in execs}.values())
        opens = [e for e in execs if e.get("purpose") == "open"]
        closes = [e for e in execs if e.get("purpose") != "open"]
        roles = {e.get("role", "") for e in opens}
        structure = ("short iron fly" if {"short_put", "short_call"} <= roles and roles & {"wing_put", "wing_call"}
                     else "short straddle" if {"short_put", "short_call"} <= roles
                     else "long straddle" if {"long_put", "long_call"} <= roles else "options")
        settled = [s for s in steps if s.get("to_state") == "settled"]
        deliveries = [x for s in settled for lst in _find(s, "deliveries") if isinstance(lst, list) for x in lst if isinstance(x, dict)]
        deliveries = list({(x.get("symbol"), x.get("delivery_time_unix_ms")): x for x in deliveries}.values())
        fees_open = sum(fnum(e.get("fee")) or 0.0 for e in opens)
        pnl, note = None, ""
        if final == "settled" and deliveries and not closes:
            pnl = sum(fnum(x.get("delivery_pnl")) or 0.0 for x in deliveries)  # Bybit's realised P&L, entry and fees included
            note = "held to expiry; option legs only, hedge not included"
        elif closes:
            note = "closed early; see daily account P&L"
        closed_day = _ms_day(settled[-1]["at_unix_ms"]) if settled and settled[-1].get("at_unix_ms") else ""
        qty = max((fnum(e.get("quantity")) or 0.0 for e in opens), default=None)
        trades.append({
            "lane": "rfw30", "trade_id": f"rfw30-{coin}-{d}", "opened": d, "closed": closed_day,
            "symbol": coin, "structure": structure, "qty": qty, "entry": "", "exit": "",
            "pnl": pnl, "fees": fees_open or "", "status": final.replace("_", " "), "note": note,
        })

    # Daily realised P&L for the whole sub-account (options, perp hedge and fees) from the read-only
    # venue snapshots: change in summed cum_realised_pnl between each day's first snapshot after 08:05 UTC.
    # Balances and equity in the same rows are not published.
    snap = {}
    if hist and os.path.exists(hist):
        with open(hist, encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                    ms = r["generated_at_unix_ms"]
                except (ValueError, KeyError, TypeError):
                    continue
                t = dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc)
                d = t.date().isoformat()
                if d in snap or (t.hour, t.minute) < (8, 5):
                    continue
                coins = ((r.get("wallet") or {}).get("coins")) or []
                vals = [fnum(c.get("cum_realised_pnl")) for c in coins]
                if coins and all(v is not None for v in vals):
                    snap[d] = sum(vals)
    last_activity = max([t["closed"] or t["opened"] for t in trades] + list(decided), default="")
    days = sorted(set(decided) | {d for d in snap if d <= next_day(next_day(last_activity))})
    daily, prev = [], None
    for d in days:
        pnl = ""
        if d in snap:
            if prev is not None:
                pnl = snap[d] - prev
            prev = snap[d]
        coins = decided.get(d)
        status = "traded" if coins else "no_trade" if coins is not None else "settlement"
        daily.append({"lane": "rfw30", "day": d, "status": status, "pnl": pnl, "fees": "",
                      "note": ("entered " + " ".join(sorted(coins))) if coins else ("abstained" if coins is not None else "")})
    return daily, trades


LANES = {"idx-v1": lane_idx, "pe1": lane_pe1, "fwd-alt1": lane_fwd_alt1, "vt1": lane_vt1,
         "hsl1": lane_hsl1, "rfw30": lane_rfw30}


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
