# ER diagram and table descriptions

The diagram is written in Mermaid (it renders on GitHub). A PNG export is in `docs/er_diagram.png`
(made with `mmdc`; the source is `docs/er_diagram.mmd`). `docs/er_diagram_compact.png` (source `er_diagram_compact.mmd`) shows only the keys and is the figure used in the report.

```mermaid
erDiagram
    MARKET ||--o{ PRICE_OBSERVATION : "is_priced_in"
    COMMODITY ||--o{ PRICE_OBSERVATION : "is_priced_as"
    IMPORT_BATCH |o--o{ PRICE_OBSERVATION : "loaded_by"
    IMPORT_BATCH ||--o{ IMPORT_REJECTION : "rejects"
    PRICE_OBSERVATION ||--o{ REVIEW_CASE : "is_reviewed_in"
    REVIEW_CASE ||--o| REVIEW_AUDIT : "is_audited_by"

    MARKET {
        int market_id PK "WFP source id"
        text market_name
        text countryiso3
        text admin1 "optional"
        text admin2 "optional"
        numeric latitude "optional"
        numeric longitude "optional"
    }
    COMMODITY {
        int commodity_id PK "WFP source id"
        text commodity_name
        text category
    }
    IMPORT_BATCH {
        int batch_id PK
        text source_file
        text entity "markets or prices"
        text file_sha256
        timestamptz started_at
        int rows_read
        int rows_inserted
        int rows_existing
        int rows_rejected
    }
    IMPORT_REJECTION {
        bigint rejection_id PK
        int batch_id FK
        int source_row
        text reason
        text raw_record
    }
    PRICE_OBSERVATION {
        bigint observation_id PK
        text origin "WFP or TEST"
        int batch_id FK "required for WFP rows"
        int source_row "CSV row"
        date obs_date
        int market_id FK
        int commodity_id FK
        text unit
        text priceflag
        text pricetype
        text currency
        numeric price
        numeric usdprice "optional, never used"
    }
    REVIEW_CASE {
        int case_id PK
        bigint observation_id FK
        text reason
        text priority "Normal or High"
        text status "Open or Resolved"
        text opened_by
        timestamptz created_at
        text decision "Keep, Follow up, Insufficient evidence"
        text decision_reason
        text resolved_by
        timestamptz resolved_at
    }
    REVIEW_AUDIT {
        bigint audit_id PK
        int case_id FK
        text action "RESOLVED"
        text decision
        text decision_reason
        text reviewer
        text db_user "real PostgreSQL login"
        timestamptz action_at
    }
```

## Relationships, cardinalities and participation

| Relationship (name) | Cardinality | Participation | Enforced by |
|---|---|---|---|
| MARKET *is_priced_in* PRICE_OBSERVATION | one market : many observations | observation: **total** (every observation has a market); market: **partial** (198 of the 327 directory markets have no price record in this snapshot) | `fk_obs_market`, `market_id NOT NULL` |
| COMMODITY *is_priced_as* PRICE_OBSERVATION | one : many | observation: total; commodity: partial in the model (in this snapshot all 96 commodities occur because they are created from the price file) | `fk_obs_commodity` |
| IMPORT_BATCH *loaded_by* PRICE_OBSERVATION | one batch : many observations | observation: **partial** (a `TEST` fixture row has no batch) but **total for `origin = 'WFP'`**; batch: partial (a markets batch loads no observations) | `fk_obs_batch`, `ck_obs_wfp_provenance` |
| IMPORT_BATCH *rejects* IMPORT_REJECTION | one : many | rejection: total; batch: partial (a clean import has no rejections: 0 here) | `fk_rejection_batch` |
| PRICE_OBSERVATION *is_reviewed_in* REVIEW_CASE | one observation : many cases over time, **at most one open at a time** | case: total; observation: partial (2 reviewed in the demo, the rest never) | `fk_case_observation`, partial unique index `uq_one_open_case_per_observation` |
| REVIEW_CASE *is_audited_by* REVIEW_AUDIT | one case : 0 or 1 audit row (one per resolution) | audit: total; case: partial (an open case has no audit row yet) | `fk_audit_case`, `uq_audit_case_action` |

### Why the "review decision" is not a separate table
The task lists *Review decisions* as a logical entity. A case has **at most one** decision, so a decision
table would be a 1:1 relationship with a mandatory join and a chance for the two tables to disagree.
The decision therefore lives in `review_case` (`decision`, `decision_reason`, `resolved_by`, `resolved_at`) and the CHECK
constraint `ck_case_state` ties it to `status`: an *Open* case must have all four empty, a *Resolved* case must have all four filled.
The permanent, tamper-proof record of the decision is the append-only `review_audit` row.

### Why there is a `commodity` table
The price file repeats the commodity name and category on every row. `commodity_id -> commodity, category` is a
functional dependency, so the names were moved into a small table (see `docs/normalization.md`). Reports still
identify the series by the WFP **ids**, never by name.

### Why `price_observation` has a surrogate key
The natural key is eight columns long (`origin, market_id, commodity_id, unit, pricetype, currency, priceflag, obs_date`).
`observation_id` (identity) is short and is what review cases point to. The natural key is still protected by the
constraint `uq_obs_natural_key`, so the same source observation can never be stored twice.

## What one row represents

| Table | One row represents | Primary key | Foreign keys | Other candidate keys |
|---|---|---|---|---|
| `market` | one market of the WFP market directory | `market_id` (WFP id) | - | none declared (see the note on `market_name` in `normalization.md`) |
| `commodity` | one WFP commodity (a price series family) with its category | `commodity_id` | - | none declared |
| `import_batch` | one import run of one CSV file (counts, SHA-256) | `batch_id` | - | - |
| `import_rejection` | one source record that an import did **not** load, with the reason and the raw text | `rejection_id` | `batch_id` | - |
| `price_observation` | one recorded price for (market, commodity, unit, price type, currency, flag, date), i.e. one line of the price CSV | `observation_id` | `market_id`, `commodity_id`, `batch_id` | the natural key above |
| `review_case` | one review case on one observation, plus its decision once resolved | `case_id` | `observation_id` | - |
| `review_audit` | one audited resolution: who, what, which database login, when | `audit_id` | `case_id` | `(case_id, action)` |

## Data rules (all are database constraints, tested in `tests/test_schema.py`)

* **PRIMARY KEY**: one per table (`pk_*`). **FOREIGN KEY**: `fk_*` (listed above).
* **UNIQUE**: `uq_obs_natural_key`, `uq_audit_case_action`, and the partial unique index `uq_one_open_case_per_observation`.
* **NOT NULL**: every attribute except the genuinely optional source fields (`admin1`, `admin2`, `latitude`, `longitude`, `usdprice`)
  and the decision fields of an open case. A missing price is therefore impossible; a missing optional field is stored as NULL, never as `0` or `''`.
* **CHECK**: `price >= 0`; latitude within -90..90 and longitude within -180..180 when present; 3-letter currency and country codes;
  no blank unit, flag, type, name, reason or reviewer; priority in (`Normal`, `High`); status in (`Open`, `Resolved`);
  decision in (`Keep`, `Follow up`, `Insufficient evidence`); the open/resolved state rule `ck_case_state`; `origin` in (`WFP`, `TEST`);
  `ck_obs_wfp_provenance`.
* **DEFAULT**: `origin = 'WFP'`, `priority = 'Normal'`, `status = 'Open'`, `created_at = now()`, `started_at = now()`.
* The constraints do **not** reject valid source records: all 66,125 price rows and 327 markets load with 0 rejections.
