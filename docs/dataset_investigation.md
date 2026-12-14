# Dataset investigation

Both supplied CSV files were inspected **before** any schema was written. All numbers below were computed from the files in `data/`
(scripts: the importer's validation and the tests T-SCH-08/09/10 and T-IMP-xx repeat the key ones in the database).

## Provenance

| | |
|---|---|
| Publisher | World Food Programme (WFP) price database, through the Humanitarian Data Exchange (HDX) |
| Catalogue | https://data.humdata.org/dataset/wfp-food-prices-for-ethiopia |
| License | Creative Commons Attribution 3.0 IGO (CC BY 3.0 IGO) |
| Files used | unmodified copies supplied for the course (retrieved November 28, 2026) |
| Integrity | SHA-256 of both files equals the value in `data/Data_Source.txt`; `data/checksums.sha256` is checked by the importer |

## `wfp_food_prices_eth.csv`

* **66,125 data rows, 16 columns**: `date, admin1, admin2, market, market_id, latitude, longitude, category, commodity, commodity_id, unit, priceflag, pricetype, currency, price, usdprice`.
* Period: 2000-01-15 to 2026-09-15. Every date is the 15th of a month (one observation date per month), so a "month" is unambiguous. 9,097 rows are from 2025.
* 129 markets, 96 commodities (`commodity_id` ↔ name is one to one), 8 categories.
* `currency`: ETB in all rows. `pricetype`: Retail 56,971, Wholesale 9,154.
* `unit` is **not** one value: `100 KG` 34,427, `KG` 14,736, `Head` 9,451, `L` 4,558, `Day` 2,230, `Unit` 641, `USD/LCU` 82. Prices of different units must never be compared, so the unit is part of every series definition.
* `priceflag`: `actual` 64,286, `aggregate` 1,539, `actual,aggregate` 300. The last value is one code (it is not split); the reports include flags **exactly as selected** (default `actual`).
* `price` is never blank, zero or negative. `usdprice` is never blank but the reports ignore it (the assignment says to use `price` as recorded).
* **Natural key** `(date, market_id, commodity_id, unit, pricetype, currency, priceflag)`: 0 duplicates; 0 exact duplicate lines.
* 5 rows (all market 3060 Bichena) have blank `admin1`, `admin2`, `latitude`, `longitude`: stored as NULL, not as an empty string or 0.
* Market and commodity attributes repeated on each price line agree with the directory (for markets) and with each other (for commodities); see `docs/normalization.md`.

## `wfp_markets_eth.csv`

* **327 markets**, columns `market_id, market, countryiso3, admin1, admin2, latitude, longitude`.
* Only **129** of the 327 markets have price rows in this snapshot; **198** have none. Markets without prices must still appear in the coverage report (with 0 months).
* Market 3060 (Bichena) has blank administrative area and coordinates.
* Market 7781's name is `"Birqod "` with a trailing space in the file. It is stored as given (source data is preserved, not "cleaned").
* `market_id` is unique and `market` (name) is unique in this snapshot, but the source does not promise name uniqueness, so identification is by id.

## Assigned series: Maize (white), Harar and Shashemene, 2025

| Check | Result |
|---|---|
| `commodity_id` of "Maize (white)" | 67, all 8,920 of its rows have unit `100 KG` |
| `market_id` of Harar / Shashemene | 3075 / 488 |
| Qualifying rows (Retail, ETB, `actual`, unit `100 KG`, Jan to Dec 2025) | **12 for Harar + 12 for Shashemene = 24**; no month is missing at either market and no month has two rows |
| Preliminary expectation | ties in May and July; changes Sep→Oct (Shashemene→Harar) and Nov→Dec (Harar→Shashemene) |
| Independent check (pandas on the CSV, not SQL) | matches the expectation |
| SQL result | identical (see `docs/relational_algebra.md`, tests T-GR-xx) |

Prices (ETB per 100 KG), Jan to Dec: Harar 5400, 5500, 6000, 5000, 5000, 5000, 5000, 5000, 5000, 4500, 4500, 5000; Shashemene 4000, 4100, 4000, 4000, 5000, 4700, 5000, 4800, 4700, 4600, 4700, 4500.

The expectations were used only to **validate** the implementation; nothing in the code or SQL is hard-coded to the dates May, July, October or December.

## Consequences for the design

1. Identify everything by the source ids (`market_id`, `commodity_id`); keep names only as labels.
2. Keep `unit`, `pricetype`, `currency` and `priceflag` in every series filter and in the natural key.
3. Store missing optional values as NULL; never invent prices for missing months.
4. Keep the source row (`source_row`) and the import batch so every number can be traced back to a line of the CSV.
5. A repeatable import must key on the natural key, because the CSV has no row id.
6. Markets without prices exist, so the coverage report needs a LEFT JOIN.
