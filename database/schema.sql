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
    )
    SELECT count(*)::integer FROM ins;
$$;

-- -----------------------------------------------------------------------------
-- Customers
-- -----------------------------------------------------------------------------
CREATE TABLE customers (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    phone_e164              text NOT NULL UNIQUE CHECK (phone_e164 ~ '^\+254[17][0-9]{8}$'),
    email                   citext UNIQUE,
    full_name               text NOT NULL,
    kind                    customer_type NOT NULL DEFAULT 'retail',
    kra_pin                 text CHECK (kra_pin IS NULL OR kra_pin ~ '^[AP][0-9]{9}[A-Z]$'),
    default_sub_county_id   integer REFERENCES sub_counties(id),
    marketing_opt_in        boolean NOT NULL DEFAULT false,
    created_at              timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER customers_touch BEFORE UPDATE ON customers
    FOR EACH ROW EXECUTE FUNCTION touch_updated_at();

CREATE TABLE customer_addresses (
    id              bigserial PRIMARY KEY,
    customer_id     uuid NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    sub_county_id   integer NOT NULL REFERENCES sub_counties(id),
    label           text NOT NULL DEFAULT 'Site',
    address_line    text NOT NULL,
    landmark        text,
    lat             double precision,
    lng             double precision,
    is_default      boolean NOT NULL DEFAULT false,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX customer_addresses_customer_idx ON customer_addresses (customer_id);
CREATE UNIQUE INDEX customer_addresses_one_default ON customer_addresses (customer_id) WHERE is_default;

-- Online accounts. A customer row exists for every buyer (guest checkout upserts by phone);
-- a credentials row turns it into an account. Kept in sync with api/services/accounts.py ENSURE_SQL.
CREATE TABLE IF NOT EXISTS customer_credentials (
    customer_id         uuid PRIMARY KEY REFERENCES customers(id) ON DELETE CASCADE,
    password_hash       text NOT NULL,
    failed_attempts     integer NOT NULL DEFAULT 0,
    locked_until        timestamptz,
    last_login_at       timestamptz,
    password_changed_at timestamptz NOT NULL DEFAULT now(),
    created_at          timestamptz NOT NULL DEFAULT now()
);

-- Flash sales, verified-buyer reviews and back-in-stock alerts. Kept in sync with
-- api/services/engagement.py ENSURE_SQL (which also adds order_items.flash_sale_id to older databases).
CREATE TABLE IF NOT EXISTS flash_sales (
        id              bigserial PRIMARY KEY,
        product_id      uuid NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        branch_id       integer REFERENCES branches(id),            -- NULL = every branch
        sale_price_kes  numeric(12,2) NOT NULL CHECK (sale_price_kes > 0),
        starts_at       timestamptz NOT NULL,
        ends_at         timestamptz NOT NULL,
        units_cap       integer CHECK (units_cap > 0),             -- NULL = no limit
        is_active       boolean NOT NULL DEFAULT true,
        created_at      timestamptz NOT NULL DEFAULT now(),
        CHECK (ends_at > starts_at)
    );
CREATE INDEX IF NOT EXISTS flash_sales_live_idx ON flash_sales (product_id, ends_at) WHERE is_active;
CREATE TABLE IF NOT EXISTS product_reviews (
        id              bigserial PRIMARY KEY,
        product_id      uuid NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        customer_id     uuid NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
        rating          smallint NOT NULL CHECK (rating BETWEEN 1 AND 5),
        title           text CHECK (char_length(title) <= 80),
        body            text CHECK (char_length(body) <= 1500),
        display_name    text NOT NULL,
        is_published    boolean NOT NULL DEFAULT true,
        staff_reply     text CHECK (char_length(staff_reply) <= 1000),
        created_at      timestamptz NOT NULL DEFAULT now(),
        updated_at      timestamptz NOT NULL DEFAULT now(),
        UNIQUE (product_id, customer_id)
    );
CREATE INDEX IF NOT EXISTS product_reviews_product_idx ON product_reviews (product_id) WHERE is_published;
CREATE TABLE IF NOT EXISTS stock_alerts (
        id              bigserial PRIMARY KEY,
        product_id      uuid NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        branch_id       integer NOT NULL REFERENCES branches(id),
        phone_e164      text NOT NULL,
        customer_id     uuid REFERENCES customers(id) ON DELETE SET NULL,
        created_at      timestamptz NOT NULL DEFAULT now(),
        notified_at     timestamptz
    );
CREATE UNIQUE INDEX IF NOT EXISTS stock_alerts_open_uq
        ON stock_alerts (product_id, branch_id, phone_e164) WHERE notified_at IS NULL;

-- -----------------------------------------------------------------------------
-- Telemetry: user events (clickstream + spatial)
-- -----------------------------------------------------------------------------
CREATE TABLE user_events (
    id              bigserial PRIMARY KEY,
    session_id      uuid NOT NULL,
    customer_id     uuid REFERENCES customers(id) ON DELETE SET NULL,
    product_id      uuid REFERENCES products(id) ON DELETE SET NULL,
    kind            event_type NOT NULL,
    search_query    text,
    ip_address      inet,
    geo_lat         double precision,
    geo_lng         double precision,
    user_agent      text,
    properties      jsonb NOT NULL DEFAULT '{}'::jsonb,
    occurred_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX user_events_time_brin    ON user_events USING brin (occurred_at);
CREATE INDEX user_events_product_idx  ON user_events (product_id, kind) WHERE product_id IS NOT NULL;
CREATE INDEX user_events_views_idx    ON user_events (product_id, occurred_at) WHERE kind = 'product_view';
CREATE INDEX user_events_customer_idx ON user_events (customer_id, occurred_at DESC) WHERE customer_id IS NOT NULL;
CREATE INDEX user_events_search_trgm  ON user_events USING gin (lower(search_query) gin_trgm_ops) WHERE kind = 'search';

-- -----------------------------------------------------------------------------
-- Market signals
-- -----------------------------------------------------------------------------
-- Monthly EPRA-style pump prices (KES/litre), per pricing region.
CREATE TABLE fuel_price_index (
    id                  serial PRIMARY KEY,
    region              text NOT NULL DEFAULT 'Nairobi',
    effective_from      date NOT NULL,
    diesel_kes_per_l    numeric(7,2) NOT NULL CHECK (diesel_kes_per_l > 0),
    petrol_kes_per_l    numeric(7,2) NOT NULL CHECK (petrol_kes_per_l > 0),
    UNIQUE (region, effective_from)
);

-- -----------------------------------------------------------------------------
-- Orders, payments, deliveries, returns
-- -----------------------------------------------------------------------------
CREATE SEQUENCE order_number_seq START 100001;

CREATE TABLE orders (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_number            text NOT NULL UNIQUE DEFAULT ('MPS-' || nextval('order_number_seq')),
    customer_id             uuid NOT NULL REFERENCES customers(id),
    fulfillment_branch_id   integer NOT NULL REFERENCES branches(id),
    delivery_address_id     bigint REFERENCES customer_addresses(id),
    delivery_sub_county_id  integer REFERENCES sub_counties(id),   -- NULL => branch pickup
    channel                 order_channel NOT NULL DEFAULT 'web',
    status                  order_status NOT NULL DEFAULT 'pending',
    subtotal_kes            numeric(12,2) NOT NULL DEFAULT 0 CHECK (subtotal_kes >= 0),
    delivery_fee_kes        numeric(12,2) NOT NULL DEFAULT 0 CHECK (delivery_fee_kes >= 0),
    discount_kes            numeric(12,2) NOT NULL DEFAULT 0 CHECK (discount_kes >= 0),
    total_kes               numeric(12,2) GENERATED ALWAYS AS (subtotal_kes + delivery_fee_kes - discount_kes) STORED,
    total_weight_kg         numeric(10,3) NOT NULL DEFAULT 0,
    client_ip               inet,
    ip_geo_lat              double precision,
    ip_geo_lng              double precision,
    device_fingerprint      text,
    fraud_score             numeric(5,4) CHECK (fraud_score BETWEEN 0 AND 1),
    fraud_model_id          integer,
    whatsapp_payload        jsonb,
    reservation_expires_at  timestamptz,          -- unpaid orders release reserved stock after this
    status_reason           text,                 -- e.g. why an order is held_for_review
    placed_at               timestamptz NOT NULL DEFAULT now(),
    paid_at                 timestamptz,
    updated_at              timestamptz NOT NULL DEFAULT now(),
    CHECK (discount_kes <= subtotal_kes + delivery_fee_kes)
);
CREATE INDEX orders_customer_idx ON orders (customer_id, placed_at DESC);
CREATE INDEX orders_status_idx   ON orders (status, placed_at DESC);
CREATE INDEX orders_placed_brin  ON orders USING brin (placed_at);
CREATE INDEX orders_device_idx   ON orders (device_fingerprint) WHERE device_fingerprint IS NOT NULL;
CREATE INDEX orders_reservation_idx ON orders (reservation_expires_at) WHERE status = 'awaiting_payment';
CREATE TRIGGER orders_touch BEFORE UPDATE ON orders
    FOR EACH ROW EXECUTE FUNCTION touch_updated_at();

CREATE TABLE order_items (
    order_id            uuid NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    line_no             smallint NOT NULL,
    product_id          uuid NOT NULL REFERENCES products(id),
    quantity            integer NOT NULL CHECK (quantity > 0),
    base_price_kes      numeric(12,2) NOT NULL CHECK (base_price_kes > 0),  -- catalogue price at order time
    unit_price_kes      numeric(12,2) NOT NULL CHECK (unit_price_kes > 0),  -- realised price charged
    line_total_kes      numeric(14,2) GENERATED ALWAYS AS (quantity * unit_price_kes) STORED,
    pricing_model_id    integer,
    flash_sale_id       bigint REFERENCES flash_sales(id),                  -- set when a flash sale priced the line
    PRIMARY KEY (order_id, line_no)
);
CREATE INDEX order_items_product_idx ON order_items (product_id);
CREATE INDEX order_items_flash_idx ON order_items (flash_sale_id) WHERE flash_sale_id IS NOT NULL;

CREATE TABLE payments (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id                uuid NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    method                  payment_method NOT NULL,
    status                  payment_status NOT NULL DEFAULT 'initiated',
    amount_kes              numeric(12,2) NOT NULL CHECK (amount_kes > 0),
    payer_phone_e164        text CHECK (payer_phone_e164 ~ '^\+254[17][0-9]{8}$'),
    merchant_request_id     text,
    checkout_request_id     text UNIQUE,
    mpesa_receipt_number    text UNIQUE,
    result_code             integer,
    result_desc             text,
    initiated_at            timestamptz NOT NULL DEFAULT now(),
    completed_at            timestamptz
);
CREATE INDEX payments_order_idx ON payments (order_id);
CREATE INDEX payments_phone_time_idx ON payments (payer_phone_e164, initiated_at DESC);

-- Raw, append-only Daraja callback log (idempotent processing keyed on checkout_request_id)
CREATE TABLE mpesa_callbacks (
    id                  bigserial PRIMARY KEY,
    checkout_request_id text NOT NULL,
    payload             jsonb NOT NULL,
    source_ip           inet,
    received_at         timestamptz NOT NULL DEFAULT now(),
    processed_at        timestamptz,
    processing_error    text
);
CREATE INDEX mpesa_callbacks_checkout_idx ON mpesa_callbacks (checkout_request_id);
CREATE INDEX mpesa_callbacks_unprocessed_idx ON mpesa_callbacks (received_at) WHERE processed_at IS NULL;

CREATE TABLE deliveries (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id                uuid NOT NULL UNIQUE REFERENCES orders(id) ON DELETE CASCADE,
    origin_branch_id        integer NOT NULL REFERENCES branches(id),
    destination_sub_county_id integer NOT NULL REFERENCES sub_counties(id),
    distance_km             numeric(8,2) NOT NULL CHECK (distance_km >= 0),
    package_weight_kg       numeric(10,3) NOT NULL CHECK (package_weight_kg > 0),
    package_volume_cm3      numeric(14,2) NOT NULL CHECK (package_volume_cm3 > 0),
    fuel_index_id           integer REFERENCES fuel_price_index(id),
    vehicle_class           text NOT NULL CHECK (vehicle_class IN ('motorbike', 'tuktuk', 'pickup', 'lorry')),
    quoted_fee_kes          numeric(10,2) NOT NULL CHECK (quoted_fee_kes >= 0),
    actual_cost_kes         numeric(10,2) CHECK (actual_cost_kes >= 0),
    dispatched_at           timestamptz,
    delivered_at            timestamptz,
    CHECK (delivered_at IS NULL OR dispatched_at IS NOT NULL AND delivered_at >= dispatched_at)
);
CREATE INDEX deliveries_destination_idx ON deliveries (destination_sub_county_id, dispatched_at);

CREATE TABLE returns (
    id              bigserial PRIMARY KEY,
    order_id        uuid NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_id      uuid NOT NULL REFERENCES products(id),
    quantity        integer NOT NULL CHECK (quantity > 0),
    reason          text NOT NULL CHECK (reason IN ('defective', 'wrong_size', 'wrong_item', 'not_needed', 'damaged_in_transit')),
    refund_kes      numeric(12,2) NOT NULL DEFAULT 0,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX returns_product_idx ON returns (product_id);

-- Ground-truth fraud labels from chargebacks / manual review (classification target)
CREATE TABLE fraud_labels (
    order_id    uuid PRIMARY KEY REFERENCES orders(id) ON DELETE CASCADE,
    is_fraud    boolean NOT NULL,
    source      text NOT NULL CHECK (source IN ('chargeback', 'manual_review', 'mpesa_reversal', 'confirmed_legit')),
    notes       text,
    labeled_at  timestamptz NOT NULL DEFAULT now()
);

-- -----------------------------------------------------------------------------
-- Leads / quote requests (lead-scoring classification)
-- -----------------------------------------------------------------------------
CREATE TABLE quote_requests (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id         uuid REFERENCES customers(id) ON DELETE SET NULL,
    contact_name        text NOT NULL,
    contact_phone_e164  text NOT NULL CHECK (contact_phone_e164 ~ '^\+254[17][0-9]{8}$'),
    sub_county_id       integer NOT NULL REFERENCES sub_counties(id),
    service_type        text NOT NULL CHECK (service_type IN ('emergency_leak', 'new_installation', 'bathroom_renovation',
                                                               'borehole_pump', 'water_tank', 'drainage_unblock',
                                                               'bulk_supply', 'maintenance_contract')),
    description         text NOT NULL,
    estimated_budget_kes numeric(12,2),
    channel             order_channel NOT NULL DEFAULT 'web',
    attachments_count   smallint NOT NULL DEFAULT 0,
    priority            lead_priority,               -- dispatcher-assigned ground truth
    predicted_priority  lead_priority,
    priority_score      numeric(5,4),
    scoring_model_id    integer,
    status              lead_status NOT NULL DEFAULT 'new',
    converted_order_id  uuid REFERENCES orders(id),
    created_at          timestamptz NOT NULL DEFAULT now(),
    first_response_at   timestamptz
);
CREATE INDEX quote_requests_status_idx ON quote_requests (status, created_at DESC);

-- -----------------------------------------------------------------------------
-- ML registry & outputs
-- -----------------------------------------------------------------------------
CREATE TABLE ml_models (
    id              serial PRIMARY KEY,
    name            text NOT NULL,          -- delivery_cost, dynamic_pricing, fraud, lead_scoring, fundi_bundler, product_segments
    task            ml_task NOT NULL,
    version         text NOT NULL,
    algorithm       text NOT NULL,
    artifact_path   text,
    feature_names   jsonb NOT NULL DEFAULT '[]'::jsonb,
    hyperparameters jsonb NOT NULL DEFAULT '{}'::jsonb,
    metrics         jsonb NOT NULL DEFAULT '{}'::jsonb,
    training_rows   integer NOT NULL DEFAULT 0,
    is_active       boolean NOT NULL DEFAULT false,
    trained_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (name, version)
);
CREATE UNIQUE INDEX ml_models_one_active ON ml_models (name) WHERE is_active;

ALTER TABLE price_history  ADD FOREIGN KEY (model_id)         REFERENCES ml_models(id);
ALTER TABLE orders         ADD FOREIGN KEY (fraud_model_id)   REFERENCES ml_models(id);
ALTER TABLE order_items    ADD FOREIGN KEY (pricing_model_id) REFERENCES ml_models(id);
ALTER TABLE quote_requests ADD FOREIGN KEY (scoring_model_id) REFERENCES ml_models(id);

CREATE TABLE ml_pipeline_runs (
    id              bigserial PRIMARY KEY,
    stage           text NOT NULL,
    status          text NOT NULL CHECK (status IN ('running', 'success', 'failed')),
    rows_processed  integer,
    details         jsonb NOT NULL DEFAULT '{}'::jsonb,
    started_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz
);

CREATE TABLE ml_predictions (
    id          bigserial PRIMARY KEY,
    model_id    integer NOT NULL REFERENCES ml_models(id),
    entity_type text NOT NULL,
    entity_id   text NOT NULL,
    score       double precision,
    output      jsonb NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ml_predictions_entity_idx ON ml_predictions (entity_type, entity_id, created_at DESC);

-- "Fundi Bundler" rules
CREATE TABLE association_rules (
    id              bigserial PRIMARY KEY,
    model_id        integer NOT NULL REFERENCES ml_models(id) ON DELETE CASCADE,
    antecedents     uuid[] NOT NULL,
    consequents     uuid[] NOT NULL,
    support         double precision NOT NULL CHECK (support BETWEEN 0 AND 1),
    confidence      double precision NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    lift            double precision NOT NULL,
    leverage        double precision,
    conviction      double precision,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX association_rules_antecedents_idx ON association_rules USING gin (antecedents);

-- K-Means product segments driving the storefront layout
CREATE TABLE product_segments (
    product_id      uuid NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    model_id        integer NOT NULL REFERENCES ml_models(id) ON DELETE CASCADE,
    cluster_id      smallint NOT NULL,
    segment_label   text NOT NULL,
    centroid_distance double precision NOT NULL,
    features        jsonb NOT NULL,
    assigned_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (product_id, model_id)
);
CREATE INDEX product_segments_label_idx ON product_segments (model_id, segment_label);

-- -----------------------------------------------------------------------------
-- Read models used by the API layer
-- -----------------------------------------------------------------------------
CREATE VIEW v_stock_status AS
SELECT i.branch_id,
       b.name                                         AS branch_name,
       i.product_id,
       p.sku,
       p.name                                         AS product_name,
       i.quantity_on_hand - i.quantity_reserved       AS available,
       CASE
           WHEN i.quantity_on_hand - i.quantity_reserved <= 0             THEN 'out_of_stock'
           WHEN i.quantity_on_hand - i.quantity_reserved <= i.reorder_level THEN 'low_stock'
           ELSE 'in_stock'
       END                                            AS stock_state,
       i.updated_at
FROM inventory i
JOIN branches b ON b.id = i.branch_id
JOIN products p ON p.id = i.product_id
WHERE p.is_active AND b.is_active;

CREATE VIEW v_active_bundles AS
SELECT r.id, r.antecedents, r.consequents, r.support, r.confidence, r.lift
FROM association_rules r
JOIN ml_models m ON m.id = r.model_id AND m.is_active;

CREATE VIEW v_active_segments AS
SELECT s.product_id, s.cluster_id, s.segment_label, s.centroid_distance
FROM product_segments s
JOIN ml_models m ON m.id = s.model_id AND m.is_active;

-- Typo-tolerant search: alias resolution + trigram similarity + full-text rank.
CREATE OR REPLACE FUNCTION search_products(q text, max_results integer DEFAULT 20)
RETURNS TABLE (product_id uuid, sku text, name text, score double precision, matched_via text)
LANGUAGE sql STABLE SET search_path = marion, public AS $$
    WITH input AS (
        SELECT lower(immutable_unaccent(trim(q))) AS term
    ),
    alias_hits AS (
        SELECT coalesce(a.product_id, p.id) AS product_id,
               similarity(lower(a.alias), i.term)::double precision AS sim,
               'alias:' || a.canonical AS via
        FROM product_aliases a
        CROSS JOIN input i
        LEFT JOIN products p ON a.product_id IS NULL AND p.category_id = a.category_id
        WHERE lower(a.alias) % i.term OR i.term LIKE '%' || lower(a.alias) || '%'
    ),
    name_hits AS (
        SELECT p.id AS product_id,
               greatest(word_similarity(i.term, lower(immutable_unaccent(p.name))),
                        ts_rank(p.search_document, websearch_to_tsquery('simple', i.term)))::double precision AS sim,
               'name' AS via
        FROM products p CROSS JOIN input i
        WHERE p.is_active
          AND (i.term <% lower(immutable_unaccent(p.name))
               OR p.search_document @@ websearch_to_tsquery('simple', i.term))
    ),
    ranked AS (
        SELECT product_id, max(sim) AS score,
               (array_agg(via ORDER BY sim DESC))[1] AS matched_via
        FROM (SELECT * FROM alias_hits UNION ALL SELECT * FROM name_hits) u
        WHERE product_id IS NOT NULL
        GROUP BY product_id
    )
    SELECT r.product_id, p.sku, p.name, r.score, r.matched_via
    FROM ranked r JOIN products p ON p.id = r.product_id AND p.is_active
    ORDER BY r.score DESC, p.name
    LIMIT max_results;
$$;

-- -----------------------------------------------------------------------------
-- Reference data: the 47 counties of Kenya (codes per the Constitution, First Schedule)
-- -----------------------------------------------------------------------------
INSERT INTO counties (id, name, region) VALUES
 (1,'Mombasa','Coast'),(2,'Kwale','Coast'),(3,'Kilifi','Coast'),(4,'Tana River','Coast'),
 (5,'Lamu','Coast'),(6,'Taita-Taveta','Coast'),(7,'Garissa','North Eastern'),(8,'Wajir','North Eastern'),
 (9,'Mandera','North Eastern'),(10,'Marsabit','Eastern'),(11,'Isiolo','Eastern'),(12,'Meru','Eastern'),
 (13,'Tharaka-Nithi','Eastern'),(14,'Embu','Eastern'),(15,'Kitui','Eastern'),(16,'Machakos','Eastern'),
 (17,'Makueni','Eastern'),(18,'Nyandarua','Central'),(19,'Nyeri','Central'),(20,'Kirinyaga','Central'),
 (21,'Murang''a','Central'),(22,'Kiambu','Central'),(23,'Turkana','Rift Valley'),(24,'West Pokot','Rift Valley'),
 (25,'Samburu','Rift Valley'),(26,'Trans Nzoia','Rift Valley'),(27,'Uasin Gishu','Rift Valley'),
 (28,'Elgeyo-Marakwet','Rift Valley'),(29,'Nandi','Rift Valley'),(30,'Baringo','Rift Valley'),
 (31,'Laikipia','Rift Valley'),(32,'Nakuru','Rift Valley'),(33,'Narok','Rift Valley'),(34,'Kajiado','Rift Valley'),
 (35,'Kericho','Rift Valley'),(36,'Bomet','Rift Valley'),(37,'Kakamega','Western'),(38,'Vihiga','Western'),
 (39,'Bungoma','Western'),(40,'Busia','Western'),(41,'Siaya','Nyanza'),(42,'Kisumu','Nyanza'),
 (43,'Homa Bay','Nyanza'),(44,'Migori','Nyanza'),(45,'Kisii','Nyanza'),(46,'Nyamira','Nyanza'),
 (47,'Nairobi','Nairobi');

COMMIT;
