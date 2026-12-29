# Free footprint chart
Open a live BTC footprint chart free at [sidechair.trading/footprint](https://sidechair.trading/footprint?ref=gh-footprint-from-trades): sold and bought volume at every price, no account, nothing to install. Want it in code? This repo builds the same footprint from raw public trades in Python, with no API key.

![BTC-USD footprint chart, phone layout: three 5-minute bars, sold and bought volume per price level, delta under each bar](docs/footprint-mobile.png)

Checked 2026-12-29: the sample command below and the live Coinbase command both ran on Python 3.12 and wrote a chart. The sample is 1,701 BTC-USD trades from 11:05 to 11:07 UTC on 2026-12-29.

## Quick start

Get the code with `git clone https://github.com/sidechairhq/footprint-from-trades`, or download the ZIP from the green Code button on GitHub. Then run it offline on the sample trades in [`sample/btc-usd-trades.csv`](sample/btc-usd-trades.csv):

```
cd footprint-from-trades
pip install -r requirements.txt
python footprint.py --minutes 1 \
  --csv sample/btc-usd-trades.csv \
  --bars 2 --tick 10
```

The `\` continues the line on macOS and Linux. On Windows, type it as one line.

That writes `footprint.png` with two 1-minute bars: sold x bought volume at every price, delta, point of control and stacked imbalances.

Or pull live BTC-USD trades from Coinbase Exchange, no key or account:

```
python footprint.py --tick 20
```

Written for Python 3.9 and up, tested on 3.9. The picture at the top is `--bars 3 --mobile` on live trades: 7,701 prints, 08:25 to 08:40 UTC on 2026-12-29. `--mobile` draws a 1200 px wide chart with 40 px text, for phones.

## Full view

![BTC-USD footprint chart: six 5-minute bars, sold and bought volume per price level, delta under each bar](docs/footprint.png)

The wide chart from the live command (BTC-USD, 5-minute bars, 6 bars, tick 20): 28,648 prints, 07:40 to 08:10 UTC on 2026-12-29.

Already have ticks? `python footprint.py --csv trades.csv --minutes 5 --bars 6 --tick 20` reads a CSV with the columns `time,price,size,side`. `time` is ISO 8601 or epoch seconds, `side` is the taker side (`buy` or `sell`). Add `--csv-maker-side` if your side column is the maker side. `--save-csv trades.csv` writes the trades behind a chart so you can replay it.

Other flags: `--mobile` phone layout, keep to 3 bars; `--ratio 3` imbalance ratio, `--stack 3` rows in a stack, `--min-vol 0.01` smallest volume that can flag, `--include-forming` to draw the unfinished bar. Leave `--tick` out and it picks one that gives about 36 rows. Run `python test_footprint.py` or `pytest` for the tests.

## Reading it

- Each column is one time bar. Each row is one price level, `tick` wide. The label is the bottom of the level.
- Pink left number: volume sold into the bid. Blue right number: volume bought from the ask.
- Mint box: point of control, the level with the most volume in that bar.
- Bold number: a diagonal imbalance. The ask is at least 3x the bid one level below, or the bid is at least 3x the ask one level above.
- Shaded cells: three or more imbalances in a row on the same side, a stacked imbalance.
- Delta under each bar is bought minus sold. Blue means buyers led, pink means sellers led.

## Which side is which

Coinbase reports the side of the resting (maker) order. A trade marked `sell` means a resting sell was hit by a buyer, so the aggressor bought. The script flips it: maker `sell` is a taker buy, counted as bought (ask) volume. If it counted the maker side directly, every cell would be mirrored. The tests pin this down.

## Limits

- One venue. This is Coinbase Exchange spot volume, not the whole market. Pass another Coinbase product with `--product`, for example `ETH-USD`; set `--tick` and `--min-vol` in that product's units.
- The trades endpoint serves newest first, 1,000 per request. A busy 30 minutes of BTC-USD is about 30 requests. The script stops after 400 requests.
- Each trade carries its aggressor side from the exchange. There is no order book, so no resting liquidity, icebergs or cancels.
- Prices are bucketed into `[level, level + tick)`. Change the tick and the imbalances change with it.
- Bars start on the clock (07:40, 07:45, ...). The bar still forming is left out.
- A single chart is a description of what traded, not a signal.

Want it live with no code? Free BTC footprint, no account: https://sidechair.trading/footprint?ref=gh-footprint-from-trades
