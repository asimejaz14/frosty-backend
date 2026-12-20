-- Food and drinks are grouped into free-text sections ("Pizza", "Shakes").
-- Shisha flavors never have one.
ALTER TABLE menu_items ADD COLUMN section text;

-- The printed menu already starts each description with its section
-- ("Desi BBQ, 6 pieces"): copy the text before the first comma.
UPDATE menu_items
SET section = nullif(left(btrim(regexp_replace(split_part(description, ',', 1), '\s+', ' ', 'g')), 40), '')
WHERE category_id <> 'shisha' AND description IS NOT NULL;

ALTER TABLE menu_items ADD CONSTRAINT menu_items_section_check
    CHECK (section IS NULL OR (category_id <> 'shisha' AND btrim(section) <> '' AND length(section) <= 40));
