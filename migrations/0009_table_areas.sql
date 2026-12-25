-- Tables grouped by area, edited in Settings: [{"id", "name", "tables": [..]}].
-- Orders don't refer to this list; table_number stays free text ("Inside 5").
ALTER TABLE settings ADD COLUMN table_areas jsonb NOT NULL DEFAULT '[
    {"id": "main", "name": "Main Hall", "tables": ["1","2","3","4","5","6","7","8","9","10","11","12","13","14"]},
    {"id": "inside", "name": "Inside", "tables": ["1","2","3","4","5","6","7","8","9","10","11","12"]},
    {"id": "outside", "name": "Outside", "tables": ["1","2","3","4","5","6"]}
]'::jsonb;

-- "2186 hira malik table inside 5 tinside 5 table 5 t5": a table stored with
-- its area is also found by its own number ("table 5", "t5").
-- Dropping the column drops its index too.
ALTER TABLE orders DROP COLUMN search_text;
ALTER TABLE orders ADD COLUMN search_text text GENERATED ALWAYS AS (
    lower(number::text || ' ' || coalesce(customer_name, '') ||
          coalesce(' table ' || table_number || ' t' || table_number, '') ||
          CASE WHEN table_number LIKE '% %'
               THEN ' table ' || substring(table_number from '[^ ]+$') || ' t' || substring(table_number from '[^ ]+$')
               ELSE '' END)
) STORED;
CREATE INDEX orders_search_trgm ON orders USING gin (search_text gin_trgm_ops);
