-- =============================================================================
-- Marion Plumbing Services â€” PostgreSQL schema (Phase 1)
-- Target: PostgreSQL 14+ (tested on 18)
-- Run:    psql -U postgres -d marion -f database/schema.sql
-- The script is idempotent: it drops and recreates the `marion` schema.
-- =============================================================================

BEGIN;

CREATE EXTENSION IF NOT EXISTS pgcrypto;   -- gen_random_uuid()
CREATE EXTENSION IF NOT EXISTS pg_trgm;    -- typo-tolerant search
CREATE EXTENSION IF NOT EXISTS citext;     -- case-insensitive email
CREATE EXTENSION IF NOT EXISTS unaccent;   -- search normalisation

DROP SCHEMA IF EXISTS marion CASCADE;
CREATE SCHEMA marion;
SET search_path TO marion, public;

-- -----------------------------------------------------------------------------
-- Enumerations
-- -----------------------------------------------------------------------------
CREATE TYPE customer_type   AS ENUM ('retail', 'fundi', 'contractor', 'corporate');
CREATE TYPE order_status    AS ENUM ('pending', 'awaiting_payment', 'paid', 'processing',
                                     'dispatched', 'delivered', 'cancelled', 'refunded', 'held_for_review');
CREATE TYPE order_channel   AS ENUM ('web', 'whatsapp', 'pos', 'phone');
CREATE TYPE payment_method  AS ENUM ('mpesa_stk', 'mpesa_c2b', 'cash', 'bank_transfer', 'card');
CREATE TYPE payment_status  AS ENUM ('initiated', 'pending', 'success', 'failed', 'cancelled', 'timeout', 'reversed');
CREATE TYPE event_type      AS ENUM ('page_view', 'product_view', 'search', 'add_to_cart', 'remove_from_cart',
                                     'checkout_start', 'purchase', 'whatsapp_export', 'stock_alert_view');
CREATE TYPE alias_kind      AS ENUM ('misspelling', 'slang', 'size_variant', 'synonym', 'brand_shorthand');
CREATE TYPE movement_reason AS ENUM ('purchase_receipt', 'sale', 'return', 'transfer_in', 'transfer_out',
                                     'adjustment', 'reservation', 'reservation_release');
CREATE TYPE lead_priority   AS ENUM ('low', 'medium', 'high');
CREATE TYPE lead_status     AS ENUM ('new', 'contacted', 'quoted', 'won', 'lost');
CREATE TYPE ml_task         AS ENUM ('regression', 'classification', 'association', 'clustering');
CREATE TYPE price_source    AS ENUM ('manual', 'model', 'promotion');

-- -----------------------------------------------------------------------------
-- Shared helpers
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION touch_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

-- Great-circle distance in kilometres between two WGS84 points.
CREATE OR REPLACE FUNCTION haversine_km(lat1 double precision, lng1 double precision,
                                        lat2 double precision, lng2 double precision)
RETURNS double precision
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN lat1 IS NULL OR lng1 IS NULL OR lat2 IS NULL OR lng2 IS NULL THEN NULL
        ELSE 2 * 6371.0088 * asin(sqrt(
               power(sin(radians(lat2 - lat1) / 2), 2) +
               cos(radians(lat1)) * cos(radians(lat2)) *
               power(sin(radians(lng2 - lng1) / 2), 2)))
    END;
$$;

-- Immutable wrapper so unaccent can be used in generated columns / indexes.
CREATE OR REPLACE FUNCTION immutable_unaccent(txt text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT AS $$
    SELECT public.unaccent('public.unaccent'::regdictionary, txt);
$$;

-- -----------------------------------------------------------------------------
-- Geography
-- -----------------------------------------------------------------------------
CREATE TABLE counties (
    id          smallint PRIMARY KEY,                 -- official county code 1..47
    name        text NOT NULL UNIQUE,
    region      text NOT NULL
);

CREATE TABLE sub_counties (
    id              serial PRIMARY KEY,
    county_id       smallint NOT NULL REFERENCES counties(id),
    name            text NOT NULL,
    centroid_lat    double precision NOT NULL CHECK (centroid_lat BETWEEN -5.0 AND 5.5),
    centroid_lng    double precision NOT NULL CHECK (centroid_lng BETWEEN 33.5 AND 42.5),
    is_urban        boolean NOT NULL DEFAULT true,
    road_access_idx numeric(3,2) NOT NULL DEFAULT 1.00 CHECK (road_access_idx BETWEEN 0.5 AND 2.0),
    UNIQUE (county_id, name)
);

CREATE TABLE branches (
    id              serial PRIMARY KEY,
    code            text NOT NULL UNIQUE,
    name            text NOT NULL,
    sub_county_id   integer NOT NULL REFERENCES sub_counties(id),
    street_address  text NOT NULL,
    lat             double precision NOT NULL,
    lng             double precision NOT NULL,
    whatsapp_e164   text NOT NULL CHECK (whatsapp_e164 ~ '^\+2547[0-9]{8}$|^\+2541[0-9]{8}$'),
    is_active       boolean NOT NULL DEFAULT true,
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- -----------------------------------------------------------------------------
-- Catalogue
-- -----------------------------------------------------------------------------
CREATE TABLE brands (
    id      serial PRIMARY KEY,
    name    text NOT NULL UNIQUE
);

CREATE TABLE categories (
    id          serial PRIMARY KEY,
    parent_id   integer REFERENCES categories(id),
    slug        text NOT NULL UNIQUE,
    name        text NOT NULL
);

CREATE TABLE products (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    sku                text NOT NULL UNIQUE,
    name               text NOT NULL,
    slug               text NOT NULL UNIQUE,
    brand_id           integer REFERENCES brands(id),
    category_id        integer NOT NULL REFERENCES categories(id),
    description        text NOT NULL DEFAULT '',
    unit_of_measure    text NOT NULL DEFAULT 'pc',
    size_spec          text,                                   -- e.g. '1/2"', '20mm', '600mm'
    weight_kg          numeric(8,3) NOT NULL CHECK (weight_kg > 0),
    volume_cm3         numeric(12,2) NOT NULL CHECK (volume_cm3 > 0),
    base_price_kes     numeric(12,2) NOT NULL CHECK (base_price_kes > 0),
    cost_price_kes     numeric(12,2) NOT NULL CHECK (cost_price_kes > 0),
    min_price_kes      numeric(12,2) GENERATED ALWAYS AS (round(cost_price_kes * 1.05, 2)) STORED,
    specs              jsonb NOT NULL DEFAULT '{}'::jsonb,
    is_active          boolean NOT NULL DEFAULT true,
    search_document    tsvector GENERATED ALWAYS AS (
                           setweight(to_tsvector('simple', immutable_unaccent(coalesce(name, ''))), 'A') ||
                           setweight(to_tsvector('simple', coalesce(sku, '')), 'A') ||
                           setweight(to_tsvector('simple', coalesce(size_spec, '')), 'B') ||
                           setweight(to_tsvector('english', immutable_unaccent(coalesce(description, ''))), 'C')
                       ) STORED,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    CHECK (base_price_kes >= cost_price_kes)
);
CREATE INDEX products_category_idx   ON products (category_id) WHERE is_active;
CREATE INDEX products_brand_idx      ON products (brand_id);
CREATE INDEX products_search_idx     ON products USING gin (search_document);
CREATE INDEX products_name_trgm_idx  ON products USING gin (lower(immutable_unaccent(name)) gin_trgm_ops);
CREATE INDEX products_specs_idx      ON products USING gin (specs jsonb_path_ops);
CREATE TRIGGER products_touch BEFORE UPDATE ON products
    FOR EACH ROW EXECUTE FUNCTION touch_updated_at();

-- Vocabulary map for broken technical terms ("stop cork" -> Stop Cock, "flextube" -> Flexible Connector)
CREATE TABLE product_aliases (
    id          serial PRIMARY KEY,
    product_id  uuid REFERENCES products(id) ON DELETE CASCADE,
    category_id integer REFERENCES categories(id) ON DELETE CASCADE,
    alias       text NOT NULL,
    canonical   text NOT NULL,
    kind        alias_kind NOT NULL,
    CHECK (product_id IS NOT NULL OR category_id IS NOT NULL),
    UNIQUE (alias, canonical)
);
CREATE INDEX product_aliases_trgm_idx ON product_aliases USING gin (lower(alias) gin_trgm_ops);

CREATE TABLE price_history (
    id              bigserial PRIMARY KEY,
    product_id      uuid NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    price_kes       numeric(12,2) NOT NULL CHECK (price_kes > 0),
    source          price_source NOT NULL,
    model_id        integer,                                   -- FK added after ml_models exists
    effective_from  timestamptz NOT NULL DEFAULT now(),
    effective_to    timestamptz,
    CHECK (effective_to IS NULL OR effective_to > effective_from)
);
CREATE INDEX price_history_product_idx ON price_history (product_id, effective_from DESC);

-- -----------------------------------------------------------------------------
-- Inventory (per branch) â€” powers "Only 3 left at Nyamakima" countdowns
-- -----------------------------------------------------------------------------
CREATE TABLE inventory (
    branch_id           integer NOT NULL REFERENCES branches(id),
    product_id          uuid NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    quantity_on_hand    integer NOT NULL DEFAULT 0 CHECK (quantity_on_hand >= 0),
    quantity_reserved   integer NOT NULL DEFAULT 0 CHECK (quantity_reserved >= 0),
    reorder_level       integer NOT NULL DEFAULT 5 CHECK (reorder_level >= 0),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (branch_id, product_id),
    CHECK (quantity_reserved <= quantity_on_hand)
);
CREATE INDEX inventory_product_idx ON inventory (product_id);
CREATE TRIGGER inventory_touch BEFORE UPDATE ON inventory
    FOR EACH ROW EXECUTE FUNCTION touch_updated_at();

CREATE TABLE inventory_movements (
    id              bigserial PRIMARY KEY,
    branch_id       integer NOT NULL,
    product_id      uuid NOT NULL,
    delta_on_hand   integer NOT NULL DEFAULT 0,
    delta_reserved  integer NOT NULL DEFAULT 0,
    reason          movement_reason NOT NULL,
    reference       text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (branch_id, product_id) REFERENCES inventory(branch_id, product_id)
);
CREATE INDEX inventory_movements_lookup_idx ON inventory_movements (product_id, created_at DESC);

-- Movements are the single write path for stock; the trigger keeps `inventory` consistent
-- and emits a NOTIFY so the API can push live countdown updates over SSE/WebSocket.
CREATE OR REPLACE FUNCTION apply_inventory_movement() RETURNS trigger
LANGUAGE plpgsql SET search_path = marion, public AS $$
DECLARE
    remaining integer;
    reorder   integer;
BEGIN
    UPDATE inventory
       SET quantity_on_hand  = quantity_on_hand  + NEW.delta_on_hand,
           quantity_reserved = quantity_reserved + NEW.delta_reserved
     WHERE branch_id = NEW.branch_id AND product_id = NEW.product_id
     RETURNING quantity_on_hand - quantity_reserved, reorder_level INTO remaining, reorder;

    PERFORM pg_notify('inventory_changed', json_build_object(
        'branch_id', NEW.branch_id,
        'product_id', NEW.product_id,
        'available', remaining,
        'reorder_level', reorder,
        'reason', NEW.reason)::text);
    RETURN NEW;
END;
$$;
CREATE TRIGGER inventory_movements_apply AFTER INSERT ON inventory_movements
    FOR EACH ROW EXECUTE FUNCTION apply_inventory_movement();

-- Point-in-time stock levels (nightly/weekly job). Lets the pricing model compute
-- historical scarcity without leaking today's stock into past training rows.
CREATE TABLE inventory_snapshots (
    snapshot_date       date NOT NULL,
    branch_id           integer NOT NULL REFERENCES branches(id),
    product_id          uuid NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    quantity_on_hand    integer NOT NULL CHECK (quantity_on_hand >= 0),
    PRIMARY KEY (product_id, branch_id, snapshot_date)
);

CREATE OR REPLACE FUNCTION take_inventory_snapshot(as_of date DEFAULT current_date) RETURNS integer
LANGUAGE sql SET search_path = marion, public AS $$
    WITH ins AS (
        INSERT INTO inventory_snapshots (snapshot_date, branch_id, product_id, quantity_on_hand)
        SELECT as_of, branch_id, product_id, quantity_on_hand FROM inventory
        ON CONFLICT (product_id, branch_id, snapshot_date)
        DO UPDATE SET quantity_on_hand = EXCLUDED.quantity_on_hand
        RETURNING 1
