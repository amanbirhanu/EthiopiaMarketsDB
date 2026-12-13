# Relational algebra for Report 2 (market comparison) and the group rule

Notation: σ selection, π projection, ⋈ natural/equi join, ρ rename, − set difference (SQL `EXCEPT`), ∪ union, γ grouping/aggregation, **month(d)** = first day of the month of d.

Parameters (our assignment): `c = 67`, `u = '100 KG'`, `t = 'Retail'`, `cur = 'ETB'`, flag set `F = {actual}`, `M1 = 3075` (Harar), `M2 = 488` (Shashemene), range `Jan 2025 ... Dec 2025`.
Relations: `O = price_observation`, `Mk = market`, `Cal(m)` = the calendar of months of the range (the recursive CTE).

## 1. One comparable price per market and month

```
Q  = σ commodity_id=c ∧ unit=u ∧ pricetype=t ∧ currency=cur ∧ priceflag∈F ∧ origin='WFP'
       ∧ obs_date ≥ 2025-01-01 ∧ obs_date < 2026-01-01  (O)

P  = γ market_id, month(obs_date) ; n = count(*), price = min(price), obs = min(observation_id)  (Q)
P1 = π month, price, obs ( σ market_id = M1 ∧ n = 1 (P) )          -- Harar
P2 = π month, price, obs ( σ market_id = M2 ∧ n = 1 (P) )          -- Shashemene
```
(`n = 1` is the "unique comparable result" rule: a market-month with two qualifying observations would be ambiguous and is not compared. In the snapshot every market-month has exactly one.)

## 2. Matched and excluded months (Report 2)

```
Matched   = P1 ⋈ P2   on month            -- months where both prices exist
            result columns: month, price1, price2, obs1, obs2
Excluded  = Cal − π month (Matched)       -- all months EXCEPT matched months  (SQL: EXCEPT)
```
The report adds `price1 − price2` and a cheaper-market label to every tuple of `Matched` (a computed attribute; a tie gives no cheaper market),
and `|Matched|` as the number of matched months.

**Actual result** (`rpt_market_comparison`, ran in test T-RPT-15 and in menu 3): `|Matched| = 12`, `Excluded = ∅` for the group series.
T-RPT-15 evaluates the algebra expression (two selections joined on the month, with no recursion, EXCEPT or window function) and
checks that it returns the same 12 matched months and prices as the report function. The group-rule result is separately compared with a calculation done in plain Python on the CSV file (T-GR-01).

The SQL is a direct translation: `m1`, `m2` = P1, P2; `matched` = `m1 JOIN m2 ON obs_month`; `excluded` = `months EXCEPT matched`.

## 3. The group rule (Section A, Group 1)

Rule: *find consecutive months in which the cheaper market changes; require both prices in each month; a month with equal prices has no cheaper market.*

```
Cmp = π month, price1, price2, cheaper ( σ price1 ≠ price2 (Matched) )
        where cheaper = M1 if price1 < price2, M2 otherwise              -- ties are removed here
```
Tuples with `price1 = price2` are not in `Cmp`, because a tie has no cheaper market. A month with a missing price is not in `Matched`, so it is not in `Cmp` either.
Missing values are therefore never replaced by 0 and never bridged.

Self-join on consecutive months (`Cmp` renamed twice):

```
A = ρ(prev_month, p_price1, p_price2, p_cheaper) (Cmp)
B = ρ(curr_month, c_price1, c_price2, c_cheaper) (Cmp)

Changes = σ  curr_month = prev_month + 1 month  ∧  p_cheaper ≠ c_cheaper  (A × B)
```
`curr_month = prev_month + 1 month` is the "consecutive calendar months" condition, so Jan 2025 is never paired with Dec 2024 (Dec 2024 is outside the range)
and no pair spans a tie or a missing month.

SQL uses `LAG` on the monthly table instead of a self-join. They are equivalent here, because the monthly table has exactly one row per calendar month and the
`prev_month = curr_month − 1 month` test removes the rows whose previous row is not the previous month. `LAG` is the chosen implementation (`rpt_cheaper_market_changes`), the algebra
is the specification.

### Worked result on the actual data

| Month | Harar | Shashemene | in Matched | in Cmp (no tie) | cheaper |
|---|---|---|---|---|---|
| 2025-01 | 5400 | 4000 | yes | yes | Shashemene |
| 2025-02 | 5500 | 4100 | yes | yes | Shashemene |
| 2025-03 | 6000 | 4000 | yes | yes | Shashemene |
| 2025-04 | 5000 | 4000 | yes | yes | Shashemene |
| 2025-05 | 5000 | 5000 | yes | **no (tie)** | none |
| 2025-06 | 5000 | 4700 | yes | yes | Shashemene |
| 2025-07 | 5000 | 5000 | yes | **no (tie)** | none |
| 2025-08 | 5000 | 4800 | yes | yes | Shashemene |
| 2025-09 | 5000 | 4700 | yes | yes | Shashemene |
| 2025-10 | 4500 | 4600 | yes | yes | Harar |
| 2025-11 | 4500 | 4700 | yes | yes | Harar |
| 2025-12 | 5000 | 4500 | yes | yes | Shashemene |

`Changes` contains exactly two pairs:

* (2025-09, 2025-10): Shashemene → Harar
* (2025-11, 2025-12): Harar → Shashemene

The pairs (2025-04, 2025-06) and (2025-06, 2025-08) are **not** reported even though the cheaper market is the same on both sides: they are not consecutive months
(the tie months between them are excluded). Equally, there is no change between 2025-04 and 2025-05 because May has no cheaper market.
