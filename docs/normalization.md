# Functional dependencies, keys and normalization

## The relation analysed

The price CSV file is one flat relation with 16 attributes:

**R(date, market_id, market, admin1, admin2, latitude, longitude, commodity_id, commodity, category, unit, priceflag, pricetype, currency, price, usdprice)**

(`market` is the market name. Each line of the file is one tuple.)

### Functional dependencies

| | Dependency | Meaning | Checked in the data |
|---|---|---|---|
| F1 | `market_id -> market, admin1, admin2, latitude, longitude` | a market has one name, area and position | holds in all 66,125 rows (test T-SCH-10) |
| F2 | `commodity_id -> commodity, category` | a commodity id has one name and category | holds in all rows (T-SCH-10) |
| F3 | `date, market_id, commodity_id, unit, pricetype, currency, priceflag -> price, usdprice` | one recorded price per observation | holds; 0 duplicates of this key in the file (T-SCH-10, T-SCH-05) |

A functional dependency is a rule about what the real world allows; data can only **fail** to contradict it.
The test T-SCH-10 searches for counter-examples and finds none in this snapshot.

`market -> market_id` (name determines id) is **not** assumed. In this snapshot the 327 market names are all
different, but the source gives no guarantee, and two markets in different regions could share a name. So
`market_name` has no UNIQUE constraint, and all references use `market_id`.

### Attribute closures

* `{market_id}+ = {market_id, market, admin1, admin2, latitude, longitude}` (F1)
* `{commodity_id}+ = {commodity_id, commodity, category}` (F2)
* `K = {date, market_id, commodity_id, unit, pricetype, currency, priceflag}`:
  `K+` starts as K; F1 adds the five market attributes; F2 adds `commodity` and `category`; F3 adds `price` and `usdprice`.
  **`K+` = all 16 attributes, so K is a superkey.**

### Candidate key

K is a candidate key if no proper subset is a superkey. None of the seven attributes appears on the right-hand side of
any dependency, so none can be derived from the others, so removing any one of them loses attributes from the closure.
The test computes the closure of every proper subset of K and finds that **none** equals the 16 attributes (T-SCH-10).
K is therefore the **only** candidate key of R.

## Normal forms of R

| Form | R | Why |
|---|---|---|
| 1NF | satisfied | every value is atomic and there are no repeating groups. (`priceflag = 'actual,aggregate'` is a single code of the source, so it is stored and matched as one value.) |
| 2NF | **violated** | `market`, `admin1`, ... depend on `market_id`, which is only **part** of the key K (a partial dependency); the same for `commodity` and `category` on `commodity_id` |
| 3NF / BCNF | **violated** | F1 and F2 have left sides that are not superkeys |

Consequence in the flat file: the name and coordinates of Harar are repeated on every one of its price lines, and a correction would
have to be made on every line (update anomaly). A market without prices cannot be recorded at all (insertion anomaly): the
directory has 198 such markets.

## Decomposition (implemented)

| Relation | Attributes | Key |
|---|---|---|
| `market` | market_id, market_name, countryiso3, admin1, admin2, latitude, longitude | market_id |
| `commodity` | commodity_id, commodity_name, category | commodity_id |
| `price_observation` | obs_date, market_id, commodity_id, unit, priceflag, pricetype, currency, price, usdprice (+ surrogate `observation_id`, `origin`, `batch_id`, `source_row` for provenance) | K (as `uq_obs_natural_key`, which also contains `origin`) and `observation_id` |

(`countryiso3` comes from the market directory file and is a plain attribute of `market`.)

### Normal form of the result

* `market`: the only dependency is `market_id -> everything`, and `market_id` is the key: **BCNF**.
* `commodity`: same: **BCNF**.
* `price_observation`: the only non-trivial dependencies are those whose left side contains the key (K or `observation_id`): **BCNF**.
* `review_case`: `case_id` determines everything. An observation can have several cases over time, so `observation_id` is not a key
  (the partial unique index `uq_one_open_case_per_observation` only limits *open* cases): **BCNF**.
* `review_audit`: keys are `audit_id` and `(case_id, action)`; each determines everything: **BCNF**.
  It repeats `decision`, `decision_reason` and `reviewer` from `review_case` **on purpose**: an audit record is a historical fact
  that must not change if the case row were ever changed, so this copy is a deliberate denormalisation, not an anomaly.
* `import_batch`, `import_rejection`: surrogate key determines everything: **BCNF**.

### Lossless join

By the standard test, a binary decomposition of R into R1 and R2 is lossless when `R1 ∩ R2 -> R1` or `R1 ∩ R2 -> R2`.

1. Split R into `market` and R' = R without the market attributes except `market_id`. The common attribute is `market_id`, and F1 makes it a key
   of `market`: **lossless**.
2. Split R' into `commodity` and `price_observation`. The common attribute is `commodity_id`, a key of `commodity` by F2: **lossless**.

Empirical confirmation: test **T-SCH-11** joins `market`, `commodity` and `price_observation` and compares the result with every one of the
66,125 CSV lines, field by field (16 columns): 0 differences, no extra rows.

### Dependency preservation

F1 lies entirely inside `market`, F2 inside `commodity`, F3 inside `price_observation`. Every original dependency can be enforced on one table
(by the primary and unique keys), so the decomposition is **dependency preserving**.
The foreign keys keep the join attributes consistent (T-SCH-04).

## Where this is tested

`tests/test_schema.py`: T-SCH-02 (primary keys), T-SCH-03/05 (duplicates), T-SCH-04 (foreign keys), T-SCH-06 (CHECK constraints),
T-SCH-07 (NULL handling), T-SCH-10 (dependencies, closure, key), T-SCH-11 (lossless join). Results: `docs/test_results.md`.
