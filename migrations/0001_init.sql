-- Frosty Terrace POS: initial schema.
-- Money is integer PKR. Timestamps are timestamptz (UTC on the wire).

CREATE EXTENSION IF NOT EXISTS pg_trgm;

/* ------------------------------------------------------------------ */
/* Settings (single row)                                               */
/* ------------------------------------------------------------------ */

CREATE TABLE settings (
    id             smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    business_name  text        NOT NULL DEFAULT 'Frosty Terrace',
    timezone       text        NOT NULL DEFAULT 'Asia/Karachi',
    day_start_hour smallint    NOT NULL DEFAULT 4 CHECK (day_start_hour BETWEEN 0 AND 8),
    currency       text        NOT NULL DEFAULT 'PKR',
    updated_at     timestamptz NOT NULL DEFAULT now()
);
INSERT INTO settings DEFAULT VALUES;

/* ------------------------------------------------------------------ */
/* Helpers                                                             */
/* ------------------------------------------------------------------ */

-- ISO 8601 UTC with milliseconds, the wire format for every timestamp.
CREATE FUNCTION iso(ts timestamptz) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$ SELECT to_char(ts AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') $$;

-- Business date of an instant, using the configured timezone and cutoff.
CREATE FUNCTION bdate(ts timestamptz) RETURNS date
LANGUAGE sql STABLE PARALLEL SAFE
BEGIN ATOMIC
    SELECT ((ts AT TIME ZONE s.timezone) - make_interval(hours => s.day_start_hour))::date
    FROM settings s WHERE s.id = 1;
END;

-- First instant of a business date.
CREATE FUNCTION bday_start(d date) RETURNS timestamptz
LANGUAGE sql STABLE PARALLEL SAFE
BEGIN ATOMIC
    SELECT (d::timestamp + make_interval(hours => s.day_start_hour)) AT TIME ZONE s.timezone
    FROM settings s WHERE s.id = 1;
END;

/* ------------------------------------------------------------------ */
/* Staff and sessions                                                  */
/* ------------------------------------------------------------------ */

CREATE TABLE staff (
    id              text PRIMARY KEY,
    name            text        NOT NULL,
    initials        text        NOT NULL,
    username        text        NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9._-]{3,32}$'),
    password_hash   text        NOT NULL,
    active          boolean     NOT NULL DEFAULT true,
    created_at      timestamptz NOT NULL DEFAULT now(),
    last_sign_in_at timestamptz
);

-- One row per sign-in. The refresh token rotates; refresh_jti holds the
-- only refresh token currently valid for the session. prev_refresh_jti is
-- accepted for a few seconds after a rotation so two tabs refreshing at the
-- same moment do not look like token theft.
CREATE TABLE auth_sessions (
    id               text PRIMARY KEY,
    staff_id         text        NOT NULL REFERENCES staff (id),
    refresh_jti      text        NOT NULL,
    prev_refresh_jti text,
    remember     boolean     NOT NULL DEFAULT false,
    created_at   timestamptz NOT NULL DEFAULT now(),
    refreshed_at timestamptz,
    expires_at   timestamptz NOT NULL,
    revoked_at   timestamptz,
    user_agent   text,
    ip           text
);
CREATE INDEX auth_sessions_staff_live ON auth_sessions (staff_id) WHERE revoked_at IS NULL;

CREATE TABLE login_attempts (
    username     text PRIMARY KEY,
    failures     integer NOT NULL DEFAULT 0,
    locked_until timestamptz,
    updated_at   timestamptz NOT NULL DEFAULT now()
);

/* ------------------------------------------------------------------ */
/* Menu                                                                */
/* ------------------------------------------------------------------ */

CREATE TABLE menu_categories (
    id       text PRIMARY KEY,
    name     text     NOT NULL,
    active   boolean  NOT NULL DEFAULT true,
    position smallint NOT NULL
);
INSERT INTO menu_categories (id, name, position) VALUES
    ('food', 'Food', 1),
    ('beverage', 'Drinks & Beverages', 2),
    ('shisha', 'Shisha Flavors', 3);

CREATE TABLE menu_items (
    id          text PRIMARY KEY,
    category_id text        NOT NULL REFERENCES menu_categories (id),
    name        text        NOT NULL CHECK (btrim(name) <> ''),
    description text,
    base_price  integer     NOT NULL CHECK (base_price > 0),
    available   boolean     NOT NULL DEFAULT true,
    image_url   text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX menu_items_category ON menu_items (category_id, name);

/* ------------------------------------------------------------------ */
/* Customers                                                           */
/* ------------------------------------------------------------------ */

-- visits / last_visit_at are a cache of completed orders, maintained on
-- checkout (orders never reopen, so the count only grows).
CREATE TABLE customers (
    id            text PRIMARY KEY,
    name          text        NOT NULL CHECK (btrim(name) <> ''),
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    visits        integer     NOT NULL DEFAULT 0,
    last_visit_at timestamptz
);
CREATE INDEX customers_name_trgm ON customers USING gin (lower(name) gin_trgm_ops);
CREATE INDEX customers_rank ON customers (visits DESC, name);
CREATE INDEX customers_created ON customers (created_at);

/* ------------------------------------------------------------------ */
/* Orders                                                              */
/* ------------------------------------------------------------------ */

CREATE SEQUENCE order_number_seq START 1001;

CREATE TABLE orders (
    id                  text PRIMARY KEY,
    number              bigint      NOT NULL UNIQUE DEFAULT nextval('order_number_seq'),
    customer_id         text REFERENCES customers (id),
    customer_name       text,
    table_number        text,
    status              text        NOT NULL DEFAULT 'running'
                        CHECK (status IN ('running', 'completed', 'cancelled')),
    payment_status      text        NOT NULL DEFAULT 'unpaid'
                        CHECK (payment_status IN ('unpaid', 'paid')),
    business_date       date        NOT NULL,
    subtotal            integer     NOT NULL DEFAULT 0,
    total               integer     NOT NULL DEFAULT 0,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    completed_at        timestamptz,
    cancelled_at        timestamptz,
    cancellation_reason text,
    created_by          text        NOT NULL REFERENCES staff (id),
    -- "2186 hira malik table 7 t7": what the order search box matches against.
    search_text         text GENERATED ALWAYS AS (
        lower(number::text || ' ' || coalesce(customer_name, '') ||
              coalesce(' table ' || table_number || ' t' || table_number, ''))
    ) STORED,
    CHECK (customer_id IS NOT NULL OR table_number IS NOT NULL),
    CHECK (status <> 'completed' OR payment_status = 'paid')
);
ALTER SEQUENCE order_number_seq OWNED BY orders.number;

CREATE INDEX orders_bdate ON orders (business_date, created_at DESC);
CREATE INDEX orders_created ON orders (created_at DESC);
CREATE INDEX orders_running ON orders (created_at) WHERE status = 'running';
CREATE INDEX orders_customer ON orders (customer_id) WHERE customer_id IS NOT NULL;
CREATE INDEX orders_search_trgm ON orders USING gin (search_text gin_trgm_ops);

-- Removed lines are soft-deleted so history survives; every read filters
-- on removed_at IS NULL.
CREATE TABLE order_items (
    id           text PRIMARY KEY,
    order_id     text        NOT NULL REFERENCES orders (id),
    kind         text        NOT NULL CHECK (kind IN ('menu', 'shisha')),
    category     text        NOT NULL CHECK (category IN ('food', 'beverage', 'shisha')),
    menu_item_id text REFERENCES menu_items (id),
    name         text        NOT NULL,
    base_price   integer     NOT NULL CHECK (base_price >= 0),
    unit_price   integer     NOT NULL CHECK (unit_price >= 0),
    quantity     integer     NOT NULL CHECK (quantity >= 1),
    line_total   integer GENERATED ALWAYS AS (unit_price * quantity) STORED,
    notes        text,
    combo_key    text,
    flavors      jsonb,
    added_at     timestamptz NOT NULL DEFAULT now(),
    removed_at   timestamptz,
    CHECK (kind <> 'menu' OR menu_item_id IS NOT NULL),
    CHECK (kind <> 'shisha' OR (combo_key IS NOT NULL AND flavors IS NOT NULL))
);
CREATE INDEX order_items_live ON order_items (order_id, added_at) WHERE removed_at IS NULL;

-- One payment per order in this release (UNIQUE order_id).
CREATE TABLE payments (
    id              text PRIMARY KEY,
    order_id        text        NOT NULL UNIQUE REFERENCES orders (id),
    amount          integer     NOT NULL CHECK (amount >= 0),
    amount_received integer     NOT NULL CHECK (amount_received >= amount),
    method          text        NOT NULL CHECK (method IN ('cash', 'online')),
    status          text        NOT NULL DEFAULT 'received' CHECK (status = 'received'),
    paid_at         timestamptz NOT NULL DEFAULT now(),
    actor_id        text        NOT NULL REFERENCES staff (id)
);

/* ------------------------------------------------------------------ */
/* Audit log (append-only)                                             */
/* ------------------------------------------------------------------ */

CREATE TABLE audit_events (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    type         text        NOT NULL,
    entity       text        NOT NULL CHECK (entity IN ('order', 'customer', 'menu_item', 'settings', 'staff')),
    entity_id    text        NOT NULL,
    entity_label text        NOT NULL,
    actor_id     text        NOT NULL REFERENCES staff (id),
    actor_name   text        NOT NULL,
    at           timestamptz NOT NULL DEFAULT now(),
    prev         text,
    next         text,
    details      text,
    search_text  text GENERATED ALWAYS AS (
        lower(entity_label || ' ' || actor_name || ' ' || coalesce(prev, '') || ' ' ||
              coalesce(next, '') || ' ' || coalesce(details, '') || ' ' || type)
    ) STORED
);
CREATE INDEX audit_at ON audit_events (at DESC);
CREATE INDEX audit_entity ON audit_events (entity_id, id DESC);
CREATE INDEX audit_type ON audit_events (type, id DESC);
CREATE INDEX audit_search_trgm ON audit_events USING gin (search_text gin_trgm_ops);

CREATE FUNCTION audit_events_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is append-only';
END;
$$;
CREATE TRIGGER audit_events_no_update
    BEFORE UPDATE OR DELETE ON audit_events
    FOR EACH ROW EXECUTE FUNCTION audit_events_immutable();
CREATE TRIGGER audit_events_no_truncate
    BEFORE TRUNCATE ON audit_events
    FOR EACH STATEMENT EXECUTE FUNCTION audit_events_immutable();

/* ------------------------------------------------------------------ */
/* Idempotency keys (POST /orders, /orders/:id/items, /checkout)       */
/* ------------------------------------------------------------------ */

CREATE TABLE idempotency_keys (
    staff_id   text        NOT NULL,
    key        text        NOT NULL,
    endpoint   text        NOT NULL,
    status     integer,
    response   text,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (staff_id, key)
);
CREATE INDEX idempotency_keys_created ON idempotency_keys (created_at);
