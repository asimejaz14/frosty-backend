-- Shisha is priced by type (Normal / Premium), not by flavor.
-- Each flavor belongs to one type; a flavor's price is its type's price.

CREATE TABLE shisha_tiers (
    id         text PRIMARY KEY CHECK (id IN ('normal', 'premium')),
    name       text        NOT NULL CHECK (btrim(name) <> ''),
    price      integer     NOT NULL CHECK (price > 0),
    position   smallint    NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO shisha_tiers (id, name, price, position) VALUES
    ('normal', 'Normal', 2000, 1),
    ('premium', 'Premium', 2400, 2);

UPDATE menu_categories SET name = 'Shisha' WHERE id = 'shisha';

-- Flavors carry a type; food and drinks never do. menu_items.base_price is
-- still stored for flavors (NOT NULL) but responses show the type's price.
ALTER TABLE menu_items ADD COLUMN shisha_tier text REFERENCES shisha_tiers (id);
UPDATE menu_items SET shisha_tier = 'normal' WHERE category_id = 'shisha';
ALTER TABLE menu_items ADD CONSTRAINT menu_items_shisha_tier_check
    CHECK ((category_id = 'shisha') = (shisha_tier IS NOT NULL));

-- Order lines keep the type they were sold as (a snapshot, like name and base_price).
ALTER TABLE order_items ADD COLUMN shisha_tier text;
UPDATE order_items SET shisha_tier = 'normal' WHERE kind = 'shisha';
ALTER TABLE order_items ADD CONSTRAINT order_items_shisha_tier_check
    CHECK ((kind = 'shisha') = (shisha_tier IS NOT NULL));

ALTER TABLE audit_events DROP CONSTRAINT audit_events_entity_check;
ALTER TABLE audit_events ADD CONSTRAINT audit_events_entity_check
    CHECK (entity IN ('order', 'customer', 'menu_item', 'shisha_tier', 'settings', 'staff'));
