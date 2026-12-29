"""Tests with synthetic trades. Run: python -m pytest  or  python test_footprint.py"""
import os
import struct
import tempfile

import footprint as fp
from footprint import Trade

T0 = 1700000100 - (1700000100 % 300)  # a clock-aligned 5 minute boundary


def test_coinbase_side_is_maker_side():
    rows = [
        {"time": "2023-11-14T22:15:00.123456Z", "price": "100.00", "size": "2", "side": "sell"},
        {"time": "2023-11-14T22:15:01Z", "price": "100.00", "size": "3", "side": "buy"},
    ]
    sell_row, buy_row = fp.parse_coinbase(rows)
    # maker sold, so a buyer lifted the ask: taker buy
    assert sell_row.taker == "buy"
    assert buy_row.taker == "sell"


def test_buyer_volume_lands_on_the_ask_side_of_the_cell():
    rows = [{"time": "2023-11-14T22:15:00Z", "price": "100.5", "size": "2", "side": "sell"}]
    bars = fp.build_bars(fp.parse_coinbase(rows), 5, 1.0)
    lv = fp.level_of(100.5, 1.0)
    assert bars[0].bought(lv) == 2.0
    assert bars[0].sold(lv) == 0.0
    assert bars[0].delta == 2.0


def test_levels_use_half_open_buckets():
    assert fp.level_of(109.99, 10) == 10
    assert fp.level_of(110.0, 10) == 11
    assert fp.level_of(100.0, 10) == 10
    assert fp.level_of(0.3, 0.1) == 3  # float noise must not drop it to 2


def test_bars_split_on_the_clock_and_sum_per_level():
    trades = [
        Trade(T0 + 0, 100.0, 1.0, "buy"),
        Trade(T0 + 299.9, 101.0, 2.0, "sell"),
        Trade(T0 + 300, 100.0, 4.0, "sell"),  # next bar
        Trade(T0 + 10, 100.4, 0.5, "buy"),
    ]
    a, b = fp.build_bars(trades, 5, 1.0)
    assert a.start == T0 and b.start == T0 + 300
    assert a.bought(100) == 1.5 and a.sold(101) == 2.0
    assert a.delta == 1.5 - 2.0
    assert b.sold(100) == 4.0 and b.delta == -4.0
    assert a.volume == 3.5


def test_poc_is_the_busiest_level():
    trades = [Trade(T0, 100, 1, "buy"), Trade(T0, 101, 2, "buy"), Trade(T0, 101, 2, "sell")]
    bar = fp.build_bars(trades, 5, 1.0)[0]
    assert bar.poc == 101


def test_imbalance_is_diagonal_and_directional():
    # ask at 101 (6) against bid at 100 (2): 3x -> buy imbalance at 101
    # bid at 100 (2) against ask at 101 (6): not a sell imbalance
    trades = [Trade(T0, 100, 2, "sell"), Trade(T0, 101, 6, "buy")]
    bar = fp.build_bars(trades, 5, 1.0)[0]
    buys, sells = fp.imbalances(bar, ratio=3.0)
    assert 101 in buys and 100 not in buys
    assert 100 not in sells
    # same ask against a bid at the SAME level is not what counts
    trades = [Trade(T0, 100, 5, "sell"), Trade(T0, 101, 2, "sell"), Trade(T0, 101, 6, "buy")]
    buys, sells = fp.imbalances(fp.build_bars(trades, 5, 1.0)[0], ratio=3.0)
    assert 101 not in buys


def test_sell_imbalance_compares_bid_with_ask_one_level_above():
    trades = [Trade(T0, 100, 9, "sell"), Trade(T0, 101, 3, "buy")]
    buys, sells = fp.imbalances(fp.build_bars(trades, 5, 1.0)[0], ratio=3.0)
    assert 100 in sells
    assert 101 not in buys  # ask 3 vs bid 9 below


def test_min_volume_keeps_dust_from_flagging():
    trades = [Trade(T0, 101, 0.001, "buy")]
    bar = fp.build_bars(trades, 5, 1.0)[0]
    assert fp.imbalances(bar, 3.0, 0.0)[0] == {101}
    assert fp.imbalances(bar, 3.0, 0.01)[0] == set()


def test_stacked_needs_three_in_a_row():
    assert fp.stacked({10, 11, 12}, 3) == {10, 11, 12}
    assert fp.stacked({10, 11, 13}, 3) == set()
    assert fp.stacked({1, 2, 3, 4, 8, 9}, 3) == {1, 2, 3, 4}


def test_stacked_buy_imbalance_end_to_end():
    # asks 6 at 101..103 each against 1 on the bid one level below
    trades = []
    for lv in (100, 101, 102):
        trades.append(Trade(T0, lv, 1, "sell"))
    for lv in (101, 102, 103):
        trades.append(Trade(T0, lv, 6, "buy"))
    bar = fp.build_bars(trades, 5, 1.0)[0]
    buys, _ = fp.imbalances(bar, 3.0)
    assert fp.stacked(buys, 3) == {101, 102, 103}


def test_csv_side_is_taker_unless_flagged_maker():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "t.csv")
        with open(p, "w") as fh:
            fh.write("time,price,size,side\n2023-11-14T22:15:00Z,100,1,buy\n1700000101,101,2,sell\n")
        taker = fp.read_csv(p)
        assert [t.taker for t in taker] == ["buy", "sell"]
        maker = fp.read_csv(p, maker_side=True)
        assert [t.taker for t in maker] == ["sell", "buy"]


def test_csv_round_trip():
    trades = [Trade(T0 + 1.5, 100.25, 0.125, "buy"), Trade(T0 + 2.5, 100.0, 3.0, "sell")]
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "t.csv")
        fp.write_csv(p, trades)
        assert fp.read_csv(p) == trades


class FakeResponse(object):
    def __init__(self, rows):
        self.status_code = 200
        self._rows = rows

    def raise_for_status(self):
        pass

    def json(self):
        return self._rows


class FakeSession(object):
    """Serves newest-first pages the way the trades endpoint does."""

    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(dict(params))
        below = params.get("after")
        rows = [r for r in self.rows if below is None or r["trade_id"] < below]
        return FakeResponse(rows[:3])


def test_fetch_pages_back_until_the_window_is_covered():
    rows = []
    for i in range(10, 0, -1):  # ids 10..1, one trade a second, newest first
        rows.append({"trade_id": i, "time": "1970-01-01T00:00:%02dZ" % i, "price": "5", "size": "1",
                     "side": "sell"})
    s = FakeSession(rows)
    got = fp.fetch_trades("X-USD", since=4.0, session=s, pause=0)
    assert [t.t for t in got] == [4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
    assert [c.get("after") for c in s.calls] == [None, 8, 5]
    assert all(t.taker == "buy" for t in got)


def test_render_writes_a_1600x900_png():
    trades = []
    for i in range(60):
        trades.append(Trade(T0 + i * 20, 100 + (i % 7), 0.5 + (i % 3), "buy" if i % 2 else "sell"))
    bars = fp.build_bars(trades, 5, 1.0)
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "x.png")
        fp.render(bars, 1.0, out, "Test footprint", "synthetic")
        with open(out, "rb") as fh:
            head = fh.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", head[16:24]) == (1600, 900)


def test_render_mobile_is_1200_wide_and_refuses_cells_too_small_for_40px_text():
    trades = []
    for i in range(60):
        trades.append(Trade(T0 + i * 20, 100 + (i % 7), 0.5 + (i % 3), "buy" if i % 2 else "sell"))
    bars = fp.build_bars(trades, 5, 1.0)
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "m.png")
        fp.render_mobile(bars, 1.0, out, "Test footprint", ["synthetic"])
        with open(out, "rb") as fh:
            head = fh.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">I", head[16:20])[0] == 1200
    wide = fp.build_bars([Trade(T0 + i * 300, 100, 1234.5, "buy") for i in range(6)], 5, 1.0)
    try:
        fp.render_mobile(wide, 1.0, os.devnull, "t", ["s"])
    except SystemExit:
        return
    raise AssertionError("six bars of five digits cannot hold 40 px text")


if __name__ == "__main__":
    names = sorted(n for n in dir() if n.startswith("test_"))
    for n in names:
        globals()[n]()
        print("ok", n)
    print("%d passed" % len(names))
