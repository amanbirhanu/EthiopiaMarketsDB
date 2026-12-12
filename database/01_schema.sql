-- =====================================================================
-- EthioMarket Insight  |  01_schema.sql
-- CS2030 Database Systems, Shaggar Institute of Technology, Fall 2026
--
-- Tables, columns, NOT NULL, DEFAULTs and PRIMARY KEYS.
-- Foreign keys, UNIQUE and CHECK constraints are added in 02_constraints.sql
-- so that every data rule has a name that appears in error messages.
--
-- Run order: 01 -> 02 -> 03 -> 04 -> 05 -> 06 -> 07 -> 08
-- (scripts/setup_database.py runs all of them on an empty database.)
-- =====================================================================

-- ---------------------------------------------------------------------
-- market: one row = one WFP market from the market directory
-- (wfp_markets_eth.csv). market_id is the WFP source identifier.
-- ---------------------------------------------------------------------
CREATE TABLE market (
    market_id     integer NOT NULL,
    market_name   text    NOT NULL,      -- kept exactly as in the source file
    countryiso3   text    NOT NULL,
    admin1        text,                  -- optional: blank in the source -> NULL
    admin2        text,                  -- optional
    latitude      numeric,               -- optional
    longitude     numeric,               -- optional
    CONSTRAINT pk_market PRIMARY KEY (market_id)
);
COMMENT ON TABLE market IS
  'One row = one market of the WFP market directory (source ID, name, administrative area, coordinates).';

-- ---------------------------------------------------------------------
-- commodity: one row = one commodity (WFP commodity_id) and its category.
-- Split out of the price file because commodity_id -> name, category
-- (see docs/normalization.md).
-- ---------------------------------------------------------------------
CREATE TABLE commodity (
    commodity_id    integer NOT NULL,
    commodity_name  text    NOT NULL,
    category        text    NOT NULL,
    CONSTRAINT pk_commodity PRIMARY KEY (commodity_id)
);
COMMENT ON TABLE commodity IS
  'One row = one WFP commodity or price series family (source commodity_id, name, category). Wages are also listed here.';

-- ---------------------------------------------------------------------
-- import_batch: one row = one import of one CSV file (provenance).
-- ---------------------------------------------------------------------
CREATE TABLE import_batch (
    batch_id       integer GENERATED ALWAYS AS IDENTITY,
    source_file    text        NOT NULL,           -- file name only, no path
    entity         text        NOT NULL,           -- 'markets' or 'prices'
    file_sha256    text        NOT NULL,           -- checksum of the file that was read
    started_at     timestamptz NOT NULL DEFAULT now(),
    finished_at    timestamptz,
    rows_read      integer     NOT NULL DEFAULT 0,
    rows_inserted  integer     NOT NULL DEFAULT 0,
    rows_existing  integer     NOT NULL DEFAULT 0, -- already loaded, identical
    rows_rejected  integer     NOT NULL DEFAULT 0, -- invalid, duplicate or conflicting
    CONSTRAINT pk_import_batch PRIMARY KEY (batch_id)
);
COMMENT ON TABLE import_batch IS
  'One row = one import run of one source CSV file, with the row counts of that run.';

-- ---------------------------------------------------------------------
-- import_rejection: one row = one source record that was NOT loaded.
-- ---------------------------------------------------------------------
CREATE TABLE import_rejection (
    rejection_id  bigint  GENERATED ALWAYS AS IDENTITY,
    batch_id      integer NOT NULL,
    source_row    integer NOT NULL,        -- data row number in the CSV (header = row 0)
    reason        text    NOT NULL,
    raw_record    text    NOT NULL,        -- the record exactly as read
    CONSTRAINT pk_import_rejection PRIMARY KEY (rejection_id)
);
COMMENT ON TABLE import_rejection IS
  'One row = one source record that an import rejected, with the reason. Nothing is dropped silently.';

-- ---------------------------------------------------------------------
-- price_observation: one row = one price reported by WFP for one market,
-- commodity, unit, price type, currency and price flag in one month
-- (one line of wfp_food_prices_eth.csv).
-- Source values are never changed after loading (see 06_triggers.sql).
-- ---------------------------------------------------------------------
CREATE TABLE price_observation (
    observation_id  bigint  GENERATED ALWAYS AS IDENTITY,
    origin          text    NOT NULL DEFAULT 'WFP',  -- 'WFP' = source data, 'TEST' = test fixture
    batch_id        integer,                          -- import that loaded the row (WFP rows)
    source_row      integer,                          -- row number in the CSV (WFP rows)
    obs_date        date    NOT NULL,
    market_id       integer NOT NULL,
    commodity_id    integer NOT NULL,
    unit            text    NOT NULL,                 -- e.g. '100 KG', 'KG', 'L'
    priceflag       text    NOT NULL,                 -- 'actual', 'aggregate', 'actual,aggregate'
    pricetype       text    NOT NULL,                 -- 'Retail' or 'Wholesale'
    currency        text    NOT NULL,                 -- 'ETB'
    price           numeric NOT NULL,                 -- as recorded, in 'currency' per 'unit'
    usdprice        numeric,                          -- optional source value, never used by reports
    CONSTRAINT pk_price_observation PRIMARY KEY (observation_id)
);
COMMENT ON TABLE price_observation IS
  'One row = one recorded price for (market, commodity, unit, price type, currency, flag, date). origin=WFP rows are unmodified source data; origin=TEST rows are test fixtures.';

-- ---------------------------------------------------------------------
-- review_case: one row = one review case opened on one source observation,
-- together with its decision once it is resolved.
-- (The "review decision" is part of the case row: a case has at most one
--  decision, so a separate table would only add a 1:1 join and a way for
--  the two tables to disagree. See docs/er_diagram.md.)
-- ---------------------------------------------------------------------
CREATE TABLE review_case (
    case_id          integer GENERATED ALWAYS AS IDENTITY,
    observation_id   bigint      NOT NULL,
    reason           text        NOT NULL,
    priority         text        NOT NULL DEFAULT 'Normal',
    status           text        NOT NULL DEFAULT 'Open',
    opened_by        text        NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    decision         text,                -- NULL while the case is open
    decision_reason  text,
    resolved_by      text,
    resolved_at      timestamptz,         -- set by the database (trigger), not by the caller
    CONSTRAINT pk_review_case PRIMARY KEY (case_id)
);
COMMENT ON TABLE review_case IS
  'One row = one review case on one price observation, with its decision, reason, reviewer and resolution time once resolved. Cases are never deleted.';

-- ---------------------------------------------------------------------
-- review_audit: one row = one audited review action (a resolution).
-- Written only by a database trigger, never by application code.
-- ---------------------------------------------------------------------
CREATE TABLE review_audit (
    audit_id         bigint GENERATED ALWAYS AS IDENTITY,
    case_id          integer     NOT NULL,
    action           text        NOT NULL,   -- 'RESOLVED'
    decision         text        NOT NULL,   -- the decision taken
    decision_reason  text        NOT NULL,
    reviewer         text        NOT NULL,   -- reviewer name recorded on the case
    db_user          text        NOT NULL,   -- PostgreSQL login that really performed it
    action_at        timestamptz NOT NULL,
    CONSTRAINT pk_review_audit PRIMARY KEY (audit_id)
);
COMMENT ON TABLE review_audit IS
  'One row = one audited resolution of a review case: case, reviewer, decision, database login and time. Append-only.';
