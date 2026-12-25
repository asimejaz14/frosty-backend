-- Deleting a menu item is a soft delete: order lines refer to menu_items.
ALTER TABLE menu_items ADD COLUMN deleted_at timestamptz;

-- How names are compared: trimmed, inner spaces collapsed, ignoring case.
CREATE FUNCTION menu_name_key(name text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$ SELECT lower(btrim(regexp_replace(name, '\s+', ' ', 'g'))) $$;

-- Items added in the app may already share a name, which would stop the unique
-- index. Keep the oldest as it is and number the others: "Fries (2)".
DO $$
DECLARE
    d record;
    n integer;
BEGIN
    FOR d IN
        SELECT id, name, category_id, shisha_tier FROM (
            SELECT *, row_number() OVER (
                PARTITION BY category_id, coalesce(shisha_tier, ''), menu_name_key(name) ORDER BY created_at, id) AS rn
            FROM menu_items) x
        WHERE rn > 1 ORDER BY created_at, id
    LOOP
        n := 2;
        WHILE EXISTS (SELECT 1 FROM menu_items m
                      WHERE m.category_id = d.category_id AND m.shisha_tier IS NOT DISTINCT FROM d.shisha_tier
                        AND menu_name_key(m.name) = menu_name_key(d.name || ' (' || n || ')')) LOOP
            n := n + 1;
        END LOOP;
        UPDATE menu_items SET name = btrim(d.name) || ' (' || n || ')', updated_at = now() WHERE id = d.id;
        RAISE NOTICE 'menu item % renamed to "% (%)": the name was already used', d.id, btrim(d.name), n;
    END LOOP;
END;
$$;

-- One name per category; for shisha flavors, per type.
CREATE UNIQUE INDEX menu_items_unique_name
    ON menu_items (category_id, coalesce(shisha_tier, ''), menu_name_key(name)) WHERE deleted_at IS NULL;
