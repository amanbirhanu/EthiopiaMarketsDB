-- =====================================================================
-- EthioMarket Insight  |  02_constraints.sql
-- FOREIGN KEY, UNIQUE and CHECK constraints (all named).
--
-- Rule of thumb used here: a constraint may only reject records that are
-- really invalid.  Nothing below rejects a valid WFP record from the
-- supplied snapshot (verified by the full import test).
-- =====================================================================

-- ---------- market ----------
ALTER TABLE market
    ADD CONSTRAINT ck_market_name_not_blank CHECK (btrim(market_name) <> ''),
    ADD CONSTRAINT ck_market_country        CHECK (char_length(countryiso3) = 3),
    ADD CONSTRAINT ck_market_latitude       CHECK (latitude  IS NULL OR latitude  BETWEEN  -90 AND  90),
    ADD CONSTRAINT ck_market_longitude      CHECK (longitude IS NULL OR longitude BETWEEN -180 AND 180);

-- ---------- commodity ----------
ALTER TABLE commodity
    ADD CONSTRAINT ck_commodity_name_not_blank     CHECK (btrim(commodity_name) <> ''),
    ADD CONSTRAINT ck_commodity_category_not_blank CHECK (btrim(category) <> '');

-- ---------- import_batch / import_rejection ----------
ALTER TABLE import_batch
    ADD CONSTRAINT ck_batch_entity CHECK (entity IN ('markets', 'prices')),
    ADD CONSTRAINT ck_batch_counts CHECK (rows_read >= 0 AND rows_inserted >= 0
                                          AND rows_existing >= 0 AND rows_rejected >= 0);

ALTER TABLE import_rejection
    ADD CONSTRAINT fk_rejection_batch FOREIGN KEY (batch_id) REFERENCES import_batch (batch_id);

-- ---------- price_observation ----------
ALTER TABLE price_observation
    ADD CONSTRAINT fk_obs_market    FOREIGN KEY (market_id)    REFERENCES market (market_id),
    ADD CONSTRAINT fk_obs_commodity FOREIGN KEY (commodity_id) REFERENCES commodity (commodity_id),
    ADD CONSTRAINT fk_obs_batch     FOREIGN KEY (batch_id)     REFERENCES import_batch (batch_id),

    -- Natural key: the same series/market/date can be loaded only once per origin.
    -- This is what makes the import repeatable (ON CONFLICT DO NOTHING).
    ADD CONSTRAINT uq_obs_natural_key
        UNIQUE (origin, market_id, commodity_id, unit, pricetype, currency, priceflag, obs_date),

    ADD CONSTRAINT ck_obs_origin      CHECK (origin IN ('WFP', 'TEST')),
    ADD CONSTRAINT ck_obs_price       CHECK (price >= 0),
    ADD CONSTRAINT ck_obs_usdprice    CHECK (usdprice IS NULL OR usdprice >= 0),
    ADD CONSTRAINT ck_obs_text_fields CHECK (btrim(unit) <> '' AND btrim(priceflag) <> ''
                                             AND btrim(pricetype) <> '' AND char_length(currency) = 3),
    -- Source rows must say where they came from; test rows have no import batch.
    ADD CONSTRAINT ck_obs_wfp_provenance
        CHECK (origin <> 'WFP' OR (batch_id IS NOT NULL AND source_row IS NOT NULL));

