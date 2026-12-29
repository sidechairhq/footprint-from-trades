#!/usr/bin/env python3
"""Build a footprint chart from raw trades.

Downloads recent public trades from Coinbase Exchange (no API key), buckets
them into time bars and price levels, and draws bid x ask volume per level,
delta, point of control and stacked imbalances as a PNG.

    python footprint.py --product BTC-USD --minutes 5 --bars 6 --tick 10 --out footprint.png
    python footprint.py --csv trades.csv --minutes 5 --bars 6 --tick 10

Side semantics: the Coinbase `side` field is the MAKER side. A trade with
side "sell" means a resting sell order was hit by a buyer, so the taker bought.
Everything below works with the taker (aggressor) side:

    taker buy  = "bought" = ask volume  (right number in a cell)
    taker sell = "sold"   = bid volume  (left number in a cell)
"""
import argparse
import csv
import math
import os
import sys
import time
from collections import namedtuple
from datetime import datetime, timezone

API = "https://api.exchange.coinbase.com"
USER_AGENT = "footprint-from-trades/1.0"

Trade = namedtuple("Trade", "t price size taker")  # taker is "buy" or "sell"

BG = "#000000"
TEXT = "#f7f7f7"
BOUGHT = "#7fcaff"
SOLD = "#ff9cbc"
MINT = "#7cf2c4"
DIM = "#9a9a9a"


# ---------------------------------------------------------------- side logic

def taker_from_maker(maker_side):
    """Coinbase reports the maker side; the taker is the other one."""
    s = maker_side.strip().lower()
    if s == "sell":
        return "buy"
    if s == "buy":
        return "sell"
    raise ValueError("unknown side %r" % maker_side)


def parse_time(value):
    """ISO 8601 string or epoch seconds to epoch seconds (UTC)."""
    try:
        return float(value)
    except ValueError:
        pass
    v = value.strip().rstrip("Z")
    if "." in v:
        head, frac = v.split(".", 1)
        frac = frac.split("+")[0][:6]
        dt = datetime.strptime(head + "." + frac, "%Y-%m-%dT%H:%M:%S.%f")
    else:
        dt = datetime.strptime(v.replace(" ", "T"), "%Y-%m-%dT%H:%M:%S")
    return dt.replace(tzinfo=timezone.utc).timestamp()


def parse_coinbase(rows):
    return [Trade(parse_time(r["time"]), float(r["price"]), float(r["size"]),
                  taker_from_maker(r["side"])) for r in rows]


# ------------------------------------------------------------------- loading

def fetch_trades(product, since, session=None, max_pages=400, pause=0.15):
    """Newest-first pages of public trades back to `since` (epoch seconds).

    The endpoint pages backwards with `after=<trade id>`. It only serves the
    most recent trades, so the oldest page is whatever the API still holds.
    """
    if session is None:
        import requests
        session = requests.Session()
    url = "%s/products/%s/trades" % (API, product)
    out = []
    after = None
    for _ in range(max_pages):
        params = {"limit": 1000}
        if after is not None:
            params["after"] = after
        for attempt in range(6):
            r = session.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=20)
            if r.status_code == 429:
                time.sleep(1.0 + attempt)
                continue
            r.raise_for_status()
            break
        else:
            raise RuntimeError("rate limited by %s" % API)
        rows = r.json()
        if not rows:
            break
        out.extend(parse_coinbase(rows))
        after = min(int(x["trade_id"]) for x in rows)
        if min(parse_time(x["time"]) for x in rows) < since:
            break
        time.sleep(pause)
    out = [t for t in out if t.t >= since]
    out.sort(key=lambda t: t.t)
    return out


def read_csv(path, maker_side=False):
    """CSV with columns time, price, size, side.

    `side` is the taker (aggressor) side unless maker_side is set, in which
    case it is flipped the way Coinbase reports it.
    """
    out = []
    with open(path, newline="") as fh:
        for row in csv.DictReader(fh):
            side = row["side"].strip().lower()
            taker = taker_from_maker(side) if maker_side else side
            if taker not in ("buy", "sell"):
                raise ValueError("unknown side %r" % row["side"])
            out.append(Trade(parse_time(row["time"]), float(row["price"]),
                             float(row["size"]), taker))
    out.sort(key=lambda t: t.t)
    return out


def write_csv(path, trades):
    """Trades as CSV in the taker-side layout read_csv expects."""
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time", "price", "size", "side"])
        for t in trades:
            w.writerow(["%.6f" % t.t, repr(t.price), repr(t.size), t.taker])


# ------------------------------------------------------------------ analysis

class Bar(object):
    """One time bucket. levels maps level index -> [sold, bought]."""

    def __init__(self, start):
        self.start = start
        self.levels = {}

    def add(self, level, size, taker):
        cell = self.levels.setdefault(level, [0.0, 0.0])
        cell[1 if taker == "buy" else 0] += size

    def sold(self, level):
        return self.levels.get(level, (0.0, 0.0))[0]

    def bought(self, level):
        return self.levels.get(level, (0.0, 0.0))[1]

    @property
    def total_sold(self):
        return sum(c[0] for c in self.levels.values())

    @property
    def total_bought(self):
        return sum(c[1] for c in self.levels.values())

    @property
    def delta(self):
        return self.total_bought - self.total_sold

    @property
    def volume(self):
        return self.total_bought + self.total_sold

    @property
    def poc(self):
        """Level with the most total volume (lowest level on a tie)."""
        if not self.levels:
            return None
        return min(self.levels, key=lambda lv: (-sum(self.levels[lv]), lv))


def level_of(price, tick):
    """Index of the price bucket [i*tick, (i+1)*tick)."""
    return int(math.floor(price / tick + 1e-9))


def build_bars(trades, minutes, tick):
    """Bucket trades into `minutes` bars aligned to the clock, and into price levels."""
    width = minutes * 60
    bars = {}
    for t in trades:
        start = int(t.t // width) * width
        bar = bars.get(start)
        if bar is None:
            bar = bars[start] = Bar(start)
        bar.add(level_of(t.price, tick), t.size, t.taker)
    return [bars[k] for k in sorted(bars)]


def imbalances(bar, ratio=3.0, min_vol=0.0):
    """Diagonal imbalances, the usual footprint convention.

    A buy imbalance at level i: the ask at i is at least `ratio` times the bid
    one level below (i-1). A sell imbalance at level i: the bid at i is at
    least `ratio` times the ask one level above (i+1). The dominant side must
    be at least `min_vol`, which keeps dust prints from flagging.
    Returns (buy_levels, sell_levels) as sets of level indexes.
    """
    buys, sells = set(), set()
    for lv in bar.levels:
        ask, bid = bar.bought(lv), bar.sold(lv)
        if ask > 0 and ask >= min_vol and ask >= ratio * bar.sold(lv - 1):
            buys.add(lv)
        if bid > 0 and bid >= min_vol and bid >= ratio * bar.bought(lv + 1):
            sells.add(lv)
    return buys, sells


def stacked(levels, n=3):
    """Levels that sit in a run of at least n consecutive level indexes."""
    out = set()
    run = []
    for lv in sorted(levels):
        if run and lv == run[-1] + 1:
            run.append(lv)
        else:
            if len(run) >= n:
                out.update(run)
            run = [lv]
    if len(run) >= n:
        out.update(run)
    return out


def pick_window(trades, count, minutes, drop_forming=True, now=None):
    """Trades inside the last `count` clock-aligned bars, as (trades, first_start, end).

    The bar still forming is dropped unless asked for.
    """
    width = minutes * 60
    starts = sorted({int(t.t // width) * width for t in trades})
    now = time.time() if now is None else now
    if drop_forming and starts and starts[-1] + width > now:
        starts = starts[:-1]
    starts = starts[-count:]
    if not starts:
        return [], None, None
    first, end = starts[0], starts[-1] + width
    return [t for t in trades if first <= t.t < end], first, end


def auto_tick(bars_prices, rows=36):
    """Smallest 1/2/5 x 10^k tick that keeps the chart within `rows` rows."""
    span = max(bars_prices) - min(bars_prices)
    raw = max(span / float(rows), 1e-9)
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


# ------------------------------------------------------------------ drawing

def fmt_pair(max_cell):
    decimals = 0 if max_cell >= 100 else 1 if max_cell >= 10 else 2 if max_cell >= 1 else 3
    return lambda v: "%.*f" % (decimals, v)


def fmt_price(value):
    return ("%.2f" % value).rstrip("0").rstrip(".") if value % 1 else "%d" % value


def render(bars, tick, out, title, subtitle, ratio=3.0, stack=3, min_vol=0.0):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    dpi = 100
    fig = plt.figure(figsize=(16, 9), dpi=dpi, facecolor=BG)
    n = len(bars)
    lo = min(min(b.levels) for b in bars)
    hi = max(max(b.levels) for b in bars)
    rows = hi - lo + 1
    top = fig.add_axes([0.075, 0.215, 0.905, 0.665], facecolor=BG)
    bot = fig.add_axes([0.075, 0.075, 0.905, 0.115], facecolor=BG)
    for ax in (top, bot):
        ax.set_xlim(-0.5, n - 0.5)
        for s in ax.spines.values():
            s.set_visible(False)
        ax.set_xticks([])
    top.set_ylim(lo - 0.5, hi + 0.5)
    top.set_yticks(range(lo, hi + 1, max(1, rows // 24)))
    top.set_yticklabels([fmt_price(i * tick) for i in range(lo, hi + 1, max(1, rows // 24))])
    top.tick_params(axis="y", colors=TEXT, length=0, labelsize=10)
    bot.set_ylim(0, 2)
    bot.set_yticks([])

    max_cell = max(max(c) for b in bars for c in b.levels.values())
    f = fmt_pair(max_cell)
    longest = max(len(f(v)) for b in bars for c in b.levels.values() for v in c)
    row_px = 0.665 * 900 / rows
    col_px = 0.905 * 1600 / n
    size = min(11.0, row_px * 0.60 * 72 / dpi, col_px * 0.92 / ((2 * longest + 3) * 0.62) * 72 / dpi)
    size = max(size, 4.0)

    for i, bar in enumerate(bars):
        buys, sells = imbalances(bar, ratio, min_vol)
        sbuy, ssell = stacked(buys, stack), stacked(sells, stack)
        if i:
            top.axvline(i - 0.5, color="#242424", lw=1)
            bot.axvline(i - 0.5, color="#242424", lw=1)
        stamp = datetime.fromtimestamp(bar.start, timezone.utc).strftime("%H:%M")
        top.text(i, hi + 0.5 + 0.2, stamp, ha="center", va="bottom", color=TEXT, fontsize=12)
        for lv, (sold, bought) in bar.levels.items():
            if lv in ssell:
                top.add_patch(Rectangle((i - 0.46, lv - 0.45), 0.44, 0.9, fc=SOLD, ec="none", alpha=0.28))
            if lv in sbuy:
                top.add_patch(Rectangle((i + 0.02, lv - 0.45), 0.44, 0.9, fc=BOUGHT, ec="none", alpha=0.28))
            top.text(i - 0.06, lv, f(sold), ha="right", va="center", color=SOLD, fontsize=size,
                     family="monospace", fontweight="bold" if lv in sells else "normal")
            top.text(i, lv, "x", ha="center", va="center", color=DIM, fontsize=size * 0.8, family="monospace")
            top.text(i + 0.06, lv, f(bought), ha="left", va="center", color=BOUGHT, fontsize=size,
                     family="monospace", fontweight="bold" if lv in buys else "normal")
        poc = bar.poc
        top.add_patch(Rectangle((i - 0.47, poc - 0.47), 0.94, 0.94, fc="none", ec=MINT, lw=1.5))

        d = bar.delta
        bot.text(i, 1.45, "%+.*f" % (2 if max_cell < 100 else 0, d), ha="center", va="center",
                 color=BOUGHT if d >= 0 else SOLD, fontsize=15, family="monospace", fontweight="bold")
        bot.text(i, 0.55, "vol %s" % f(bar.volume), ha="center", va="center", color=TEXT,
                 fontsize=11, family="monospace")
    fig.text(0.066, 0.075 + 0.115 * 0.725, "Delta", ha="right", va="center", color=DIM, fontsize=11)
    fig.text(0.066, 0.075 + 0.115 * 0.275, "Volume", ha="right", va="center", color=DIM, fontsize=11)

    fig.text(0.075, 0.965, title, ha="left", va="center", color=TEXT, fontsize=20, fontweight="bold")
    fig.text(0.075, 0.928, subtitle, ha="left", va="center", color=DIM, fontsize=11)

    x = 0.075
    for color, label in ((SOLD, "sold: sellers hit the bid"), (BOUGHT, "bought: buyers lifted the ask"),
                         (MINT, "box: point of control"),
                         (TEXT, "bold: %gx diagonal imbalance, shaded when stacked %d+" % (ratio, stack))):
        t = fig.text(x, 0.022, label, ha="left", va="center", color=color, fontsize=11)
        fig.canvas.draw()
        x = t.get_window_extent().x1 / (16.0 * dpi) + 0.025
    fig.savefig(out, dpi=dpi, facecolor=BG)
    plt.close(fig)


def render_mobile(bars, tick, out, title, sub_lines, ratio=3.0, stack=3, min_vol=0.0):
    """Phone layout: 1200 px wide, few bars, every text at 40 px or more.

    Shown at 390 px wide the smallest text is about 13 px. The height follows
    the number of price rows.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    dpi, W = 100, 1200
    n = len(bars)
    lo = min(min(b.levels) for b in bars)
    hi = max(max(b.levels) for b in bars)
    rows = hi - lo + 1
    left, right, row_h, line = 170, 20, 62, 56
    col_px = (W - left - right) / float(n)
    max_cell = max(max(c) for b in bars for c in b.levels.values())
    f = fmt_pair(max_cell)
    longest = max(len(f(v)) for b in bars for c in b.levels.values() for v in c)
    num_px = min(46.0, (col_px / 2 - 14) / (longest * 0.602))   # monospace glyph = 0.602 em
    if num_px < 40:
        sys.exit("--mobile fits fewer bars or fewer digits; lower --bars or raise --tick")
    pt = lambda px: px * 72.0 / dpi

    head_h = 20 + 62 + line * len(sub_lines) + 70          # title, subtitle lines, time row
    grid_h = rows * row_h
    foot_h = 150 + 2 * line + 20                            # delta, volume, legend
    H = int(head_h + grid_h + foot_h)
    fig = plt.figure(figsize=(W / float(dpi), H / float(dpi)), dpi=dpi, facecolor=BG)

    def rect(x, y, w, h):
        return [x / float(W), 1 - (y + h) / float(H), w / float(W), h / float(H)]

    top = fig.add_axes(rect(left, head_h, W - left - right, grid_h), facecolor=BG)
    top.set_xlim(-0.5, n - 0.5)
    top.set_ylim(lo - 0.5, hi + 0.5)
    for s in top.spines.values():
        s.set_visible(False)
    top.set_xticks([])
    top.set_yticks(range(lo, hi + 1))
    top.set_yticklabels([fmt_price(i * tick) for i in range(lo, hi + 1)])
    top.tick_params(axis="y", colors=TEXT, length=0, labelsize=pt(40), pad=10)

    def px_text(x, y, s, **kw):
        return fig.text(x / float(W), 1 - y / float(H), s, **kw)

    px_text(left - 150, 20 + 31, title, ha="left", va="center", color=TEXT, fontsize=pt(48), fontweight="bold")
    for k, s in enumerate(sub_lines):
        px_text(left - 150, 20 + 62 + line * k + 28, s, ha="left", va="center", color=DIM, fontsize=pt(40))

    foot_y = head_h + grid_h
    for i, bar in enumerate(bars):
        buys, sells = imbalances(bar, ratio, min_vol)
        sbuy, ssell = stacked(buys, stack), stacked(sells, stack)
        cx = left + col_px * (i + 0.5)
        if i:
            fig.add_artist(plt.Line2D([(left + col_px * i) / float(W)] * 2, [1 - (head_h - 60) / float(H), 1 - (foot_y + 130) / float(H)],
                                      color="#242424", lw=1.5))
        stamp = datetime.fromtimestamp(bar.start, timezone.utc).strftime("%H:%M")
        px_text(cx, head_h - 35, stamp, ha="center", va="center", color=TEXT, fontsize=pt(40))
        for lv, (sold, bought) in bar.levels.items():
            if lv in ssell:
                top.add_patch(Rectangle((i - 0.47, lv - 0.46), 0.46, 0.92, fc=SOLD, ec="none", alpha=0.28))
            if lv in sbuy:
                top.add_patch(Rectangle((i + 0.01, lv - 0.46), 0.46, 0.92, fc=BOUGHT, ec="none", alpha=0.28))
            top.text(i - 0.03, lv, f(sold), ha="right", va="center", color=SOLD, fontsize=pt(num_px),
                     family="monospace", fontweight="bold" if lv in sells else "normal")
            top.text(i + 0.03, lv, f(bought), ha="left", va="center", color=BOUGHT, fontsize=pt(num_px),
                     family="monospace", fontweight="bold" if lv in buys else "normal")
        poc = bar.poc
        top.add_patch(Rectangle((i - 0.48, poc - 0.47), 0.96, 0.94, fc="none", ec=MINT, lw=3))
        d = bar.delta
        px_text(cx, foot_y + 45, "%+.*f" % (1 if max_cell < 100 else 0, d), ha="center", va="center",
                color=BOUGHT if d >= 0 else SOLD, fontsize=pt(46), family="monospace", fontweight="bold")
        px_text(cx, foot_y + 45 + line + 4, f(bar.volume), ha="center", va="center", color=TEXT,
                fontsize=pt(40), family="monospace")
    px_text(left - 14, foot_y + 45, "Delta", ha="right", va="center", color=DIM, fontsize=pt(40))
    px_text(left - 14, foot_y + 45 + line + 4, "Vol", ha="right", va="center", color=DIM, fontsize=pt(40))

    ly = foot_y + 150 + 2 * line - 60
    x = float(left - 150)
    for color, label in ((SOLD, "sold"), (BOUGHT, "bought"), (MINT, "box = POC, most volume")):
        t = px_text(x, ly, label, ha="left", va="center", color=color, fontsize=pt(40))
        fig.canvas.draw()
        x = t.get_window_extent().x1 + 36
    px_text(left - 150, ly + line, "bold = %gx imbalance, shaded = %d+ in a row" % (ratio, stack),
            ha="left", va="center", color=TEXT, fontsize=pt(40))
    fig.savefig(out, dpi=dpi, facecolor=BG)
    plt.close(fig)


# ----------------------------------------------------------------------- cli

def main(argv=None):
    ap = argparse.ArgumentParser(description="Footprint chart from raw trades.")
    ap.add_argument("--product", default="BTC-USD", help="Coinbase Exchange product id (the chart label when --csv is used)")
    ap.add_argument("--csv", help="read trades from a CSV (time,price,size,side) instead of the API")
    ap.add_argument("--csv-maker-side", action="store_true",
                    help="CSV side is the maker side (Coinbase style); default is the taker side")
    ap.add_argument("--minutes", type=int, default=5, help="minutes per bar")
    ap.add_argument("--bars", type=int, default=6, help="number of bars to draw")
    ap.add_argument("--tick", type=float, help="price level size; default picks one for about 36 rows")
    ap.add_argument("--ratio", type=float, default=3.0, help="imbalance ratio (default 3)")
    ap.add_argument("--stack", type=int, default=3, help="consecutive imbalances that count as stacked")
    ap.add_argument("--min-vol", type=float, default=0.01,
                    help="smallest volume that can flag an imbalance, in base units")
    ap.add_argument("--mobile", action="store_true",
                    help="phone layout: 1200 px wide, 40 px minimum text; use 3 bars (default tick gives about 12 rows)")
    ap.add_argument("--include-forming", action="store_true", help="draw the bar still in progress")
    ap.add_argument("--save-csv", help="also write the drawn trades to this CSV (taker side)")
    ap.add_argument("--out", default="footprint.png")
    a = ap.parse_args(argv)

    if a.csv:
        trades = read_csv(a.csv, a.csv_maker_side)
        source = os.path.basename(a.csv)
        now = max(t.t for t in trades) if trades else 0
        a.include_forming = True
    else:
        need = (a.bars + 1) * a.minutes * 60 + a.minutes * 60
        now = time.time()
        trades = fetch_trades(a.product, now - need)
        source = "Coinbase Exchange"
    if not trades:
        sys.exit("no trades loaded")

    trades, first, last = pick_window(trades, a.bars, a.minutes,
                                      drop_forming=not a.include_forming, now=now)
    if not trades:
        sys.exit("no complete bars; raise --bars or lower --minutes")
    if a.save_csv:
        write_csv(a.save_csv, trades)
    tick = a.tick or auto_tick([t.price for t in trades], 12 if a.mobile else 36)
    bars = build_bars(trades, a.minutes, tick)
    fmt = "%Y-%m-%d %H:%M"
    sub = "%d min bars, tick %s, %s, %s to %s UTC, %s trades" % (
        a.minutes, fmt_price(tick), source,
        datetime.fromtimestamp(first, timezone.utc).strftime(fmt),
        datetime.fromtimestamp(last, timezone.utc).strftime("%H:%M"), format(len(trades), ","))
    title = "%s footprint" % a.product
    if a.mobile:
        lines = ["%s to %s UTC" % (datetime.fromtimestamp(first, timezone.utc).strftime("%b %d, %H:%M"),
                                  datetime.fromtimestamp(last, timezone.utc).strftime("%H:%M")),
                 "%d min bars, tick %s, %s trades" % (a.minutes, fmt_price(tick), format(len(trades), ","))]
        render_mobile(bars, tick, a.out, title, lines, a.ratio, a.stack, a.min_vol)
    else:
        render(bars, tick, a.out, title, sub, a.ratio, a.stack, a.min_vol)
    print("wrote %s: %d bars, %d trades, tick %s" % (a.out, len(bars), len(trades), fmt_price(tick)))


if __name__ == "__main__":
    main()
