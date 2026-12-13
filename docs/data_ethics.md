# Data ethics and technology assessment

## 1. What the data can and cannot say

**Coverage is partial.** The market directory lists 327 markets, but the price file has records for only **129** of them; the other **198 have no prices at all**.
For the assigned series (Maize (white), 100 KG, Retail, ETB, `actual`, 2025) only 73 markets report at least one price in 2025, and the coverage report shows that 254 of the 327 directory
markets have no qualifying month in 2025. Harar and Shashemene are two markets out of this thin set. A statement such as "Shashemene is cheaper than Harar in 8 of 12 months of 2025" is a statement about **those two
reported prices**, not about the cities, regions or the national maize market. Reasons it must not be generalised:

* The file holds **one observation per market and month**, dated the 15th. It does not show the price on other days, so a "cheaper market" is a comparison of two snapshots, not of averages.
* A price is one reported figure for one grade, quantity and trader sample. Differences in quality, transport, season of harvest, enumerator practice or the day of collection can create or hide a difference of a few hundred birr.
  A 100 ETB difference (October: Harar 4500, Shashemene 4600) is within the range of ordinary reporting noise, and the rule still reports it as a change, because the rule is defined on the order of the two prices only.
* Prices are nominal (ETB per 100 KG), with no inflation adjustment, and only the `price` column is used, not the USD value.
* Markets that report are not a random sample: accessible, safe and regularly monitored markets are more likely to be present. An absent market is not an average market.

**A missing observation is not zero.** A month without a price means "not collected, not reported, or not available", which is a different state from "the price was zero". If a missing value were treated as 0 then
(a) the market would appear to be the cheapest in that month, (b) the next month would show a huge "increase", and (c) averages and changes would be wrong in both directions. The project therefore
stores NULL (never 0), shows `MISSING` in the price history, keeps *missing* and *equal prices* as separate statuses, never compares across a missing month,
and shows the number of missing months in each report. T-RPT-01, T-GR-04 and T-APP-06 test this.

## 2. Who is affected by a wrong price comparison

| Group | How a wrong or over-generalised comparison can hurt |
|---|---|
| **Food-security analysts** | Wrong market prioritisation: a region may seem to have "cheap" food because a high-price month is missing, and may be left out of an alert or assessment. |
| **Market participants** (traders, market associations) | A published "cheaper market" label can move customers and suppliers, or damage a trader's reputation, on the basis of one noisy figure. |
| **Consumers** | Decisions on where to buy, or where aid or vouchers are directed, based on prices that do not apply to their market, quality or day. |
| **Farmers and traders** | Choosing where to sell or transport maize on the basis of an apparent price gap that is a coverage or timing artefact can cost them transport money and income. |
| **Decision-makers** | Policies, subsidies and publications that quote a comparison as national or regional evidence. A wrong figure in a public report is hard to withdraw. |

The harm is greatest when a result looks precise (a table with two detected changes) and the caveats (two markets, 12 snapshots, tie months, no data elsewhere) are not displayed with it.

## 3. How the system reduces these risks

| Risk | Control in the project | Evidence |
|---|---|---|
| Source data silently altered | Source observations are protected by a trigger: **nobody**, not even the owner, can update or delete an `origin = 'WFP'` row. The analyst and reviewer roles have `SELECT` only on the data. | T-SEC-06, T-SEC-01/02 |
| A user changes data or history | Least-privilege roles: analyst reads; reviewer may only insert the columns of a new case and update the decision columns; importer only loads. Review cases cannot be deleted; audit rows cannot be changed or deleted by anybody. | T-SEC-01..05, T-REV-10/11 |
| A doubtful number is used without checking | **Review cases** let a person mark an observation, say why, set a priority, and later record a decision (`Keep`, `Follow up`, `Insufficient evidence`) and reason. The decision never changes the price; it is recorded next to it. | T-REV-01..14 |
| "Who decided this and when?" | **Audit history**: one row per resolution, written by a database trigger in the same transaction, including the real database login (`session_user`) and not only the name typed in. | T-TXN-01..09 |
| Numbers that cannot be traced | **Provenance**: every observation keeps its import batch, CSV file name and CSV row number; every report can show the observation ids behind each figure (menu option "show the source observations"). The importer checks the SHA-256 of the files. | T-IMP-13, T-RPT-11, T-GR-02 |
| Results that depend on hidden choices | The series is always stated with its source ids, unit, price type, currency, flag and month range; reports print it. The group rule's treatment of ties and gaps is documented and tested (E01 to E10). | T-GR-01..08 |
| Bad input data | Invalid rows are rejected with a stored reason and never dropped silently; a modified file is refused. | T-IMP-05..11 |
| Loss of the review history | Re-import never touches review cases or audit rows; backups restore the history identically; WAL protects committed resolutions after a crash. | T-IMP-03, T-REC-01..06 |

Limits of these controls: they protect the database, not the interpretation. A reviewer's `Keep` is a human judgement; the
reviewer name typed in the application is not authenticated (the real database login is recorded next to it, which is why one shared login per role is a weakness, see *Limitations* in the README).
Importing real, current WFP data would also need a decision about who may publish results.

## 4. Attribution and licence

The data is © WFP, used under **CC BY 3.0 IGO**. The project credits WFP and HDX, links the catalogue and the licence (`data/README.md`, `README.md`),
and does not modify the data files. Derived results (reports, tests) are labelled as computed from the course snapshot retrieved on 28 November 2026.

## 5. Later-course technology assessment: a star schema for monthly price analysis

**Project need.** Analysts would want to explore *monthly* prices by commodity, market, administrative area and period (for example "average maize price per region and month").

**What a star schema would look like.**

```
fact_monthly_price (month_key, market_key, commodity_key, unit, pricetype, currency, priceflag,
                    price, n_observations, source_observation_id)       grain: one row per series per market per month
dim_month     (month_key, year, quarter, month, month_start)             a real calendar table
dim_market    (market_key, market_id, market_name, admin1, admin2, latitude, longitude)
dim_commodity (commodity_key, commodity_id, commodity_name, category)
```

**Assessment.**

| Aspect | Star schema | What the project does now |
|---|---|---|
| Roll-ups by region, category, quarter | simple `GROUP BY` over small dimensions | the same query over `market` and `commodity` joins; works, slightly longer SQL |
| Missing months | a `dim_month` table gives every month, so a `LEFT JOIN` shows gaps | the recursive CTE generates the calendar on the fly (T-RPT-02) |
| Speed on large history | pre-aggregated, scans fewer rows | `mv_series_monthly_summary` (7,741 rows) already pre-aggregates the monthly series and is refreshed after every import (T-IMP-12, T-RPT-12/13) |
| Consistency | extra copy of the data; must be rebuilt or it goes stale; "ambiguous" market-months (two observations in one month) have to be resolved when the fact table is built | one source of truth plus a materialised summary |
| Review workflow | does not fit: cases must reference the *source observation*, and need transactions, locks, triggers | stays in the normalised (OLTP) tables |

**Decision.** Not implemented, and not needed now. With 66,125 rows the normalised tables, one index and one materialised view answer every required report in about a millisecond
(`docs/performance.md`), and a second copy of the data would add a refresh job and a place for inconsistency without a visible gain. A star schema becomes
reasonable when (a) analysis is done across *many* commodities and all regions, (b) the history grows by orders of magnitude, or (c) a BI tool is connected. It would then be built *from* the
normalised tables as a read-only analytical layer, which keeps the review history and source observations where they are. The existing materialised view is a first step in that direction.
(Other options from the course list, such as JSON for import metadata, were considered; JSON would not improve this design, because import metadata has a fixed set of fields and is already stored with types and constraints in `import_batch`.)
