"""Generates the menu migrations from the restaurant's printed menu:

- migrations/0002_frosty_menu.sql: the items.
- migrations/0007_fix_menu_sections.sql: each item's section (the menu's
  headings). The `section` column only exists from 0006, so sections are a
  separate migration rather than part of 0002.

The migrations are what run on deploy; this file is the readable source for them.
Edit MENU here and regenerate only for a *new* migration number: migrations
that already ran on a server are never re-run, so later menu changes belong
in the app (Menu Management) or a new migration.

    python scripts/gen_menu_migration.py
"""

import re
from pathlib import Path

# (category, name, price, description, section)
MENU: list[tuple[str, str, int, str | None, str]] = []
SECTION = ""


def section(name: str) -> None:
    """Start a section of the printed menu: every item added after it belongs to it."""
    global SECTION
    SECTION = name


def add(category: str, name: str, price: int, description: str | None = None) -> None:
    assert SECTION, "call section() before adding items"
    MENU.append((category, name, price, description, SECTION))


def sized(category: str, name: str, prices: dict[str, int], description: str | None = None) -> None:
    for label, price in prices.items():
        add(category, f"{name} ({label})", price, description)


F, B = "food", "beverage"

section("Breakfast")
for n, p in [("Cheese Omelette", 595), ("Mushroom Omelette", 550), ("Pakistani Omelette", 499),
             ("Mushroom Toast", 600), ("French Toast", 550), ("Egg Sandwich", 500)]:
    add(F, n, p, "Breakfast")

section("Soups")
add(F, "Chicken Corn Soup", 500, "Minced chicken and corn")
add(F, "Hot & Sour Soup", 500, "Spicy soup with minced chicken and vegetables")
add(F, "Cream of Mushroom Soup", 550, "Mushroom, chicken, celery and onion with cream and herbs")

section("Starters")
add(F, "Chicken Nachos", 1050, "Tortillas topped with jalapeño cheese sauce, black olives, jalapeño salsa and sour cream")
add(F, "Stuffed Chicken Strips", 1050, "Fried chicken tenders stuffed with cheese and mushroom, honey mustard sauce")
add(F, "Chicken Quesadillas", 1050, "Charcoal-grilled tortillas with mozzarella, roast chicken and tomato, jalapeño salsa and sour cream")
add(F, "Buffalo Wings", 990, "Wings tossed in classic hot buffalo or sweet & spicy sauce")
add(F, "Sriracha Honey Wings", 990)
add(F, "Fries", 500)
add(F, "Large Fries", 900)
sized(F, "Loaded Fries", {"Regular": 900, "Large": 1700})
sized(F, "Cheese Fries", {"Regular": 850, "Large": 1600})
add(F, "Baked Cheesy Fries", 1000)
add(F, "Garlic Bread", 700)
add(F, "Cheesy Garlic Bread", 800)
add(F, "Calzone", 900)

section("Fish")
add(F, "Fish & Chips", 2400, "3 pieces fried fish with cocktail and tartar sauce, sautéed vegetables and fries")
add(F, "Grilled Fish Steak", 2800, "Grilled fish with special sauce, fries and sautéed vegetables")

section("Burgers")  # (served with fries & coleslaw)
BURGER = "Served with fries & coleslaw. "
add(F, "Charcoal Burger", 1050, BURGER + "Chicken breast with jalapeños, melted cheese and house dressing")
add(F, "Stuffed Burger", 1200, BURGER + "Boneless chicken breast stuffed with cheese and herbs")
add(F, "Ranch Burger", 1050, BURGER + "Juicy chicken, cheddar and crispy onion in a toasted bun")
add(F, "Frosty Special Burger", 1050, BURGER + "Grilled burger with mushroom, onion, Frosty's original sauce and cheddar")
# Printed as "Double Decker 1250/1350" without saying what the two prices are.
sized(F, "Double Decker Burger", {"Chicken": 1250, "Beef": 1350},
      BURGER + "Cheeseburger with two grilled patties, onion, tomato and lettuce")
add(F, "Crispo Burger", 1050, BURGER + "Crispy boneless fried chicken with cheese, onion and cucumber")
add(F, "Mushroom Burger", 1050, BURGER + "Grilled chicken with mushroom sauce, cheese slice and salad")
add(F, "Crispy Fish Burger", 1250, BURGER + "Fried fish fillet with tartar sauce, cheese slice and salad")
add(F, "Grilled Fish Burger", 1250, BURGER + "Marinated grilled fish with chef's special sauce, cheese and salad")
add(F, "Beef Burger", 1250, BURGER + "Beef patty with secret seasoning, lettuce and tomato")

section("Sandwiches")  # (served with fries & coleslaw)
SANDWICH = "Served with fries & coleslaw. "
add(F, "Club Sandwich", 1050, SANDWICH + "Grilled chicken, salami, egg, cheese, lettuce, tomato, onion, spicy garlic sauce and mayo")
add(F, "Mushroom Sandwich", 1050, SANDWICH + "Hot garlic mushroom with mayo or hung curd and veggies")
add(F, "Grilled Chicken Cheese Sandwich", 1050, SANDWICH + "Grilled chicken breast with mayo, onion, tomato and cheese")
add(F, "Salsa Cheese Sandwich", 1050, SANDWICH + "Grilled chicken breast with salsa sauce and cheese slice")
add(F, "BBQ Sandwich", 1050, SANDWICH.strip())
add(F, "Crispo Sandwich", 1050, SANDWICH.strip())

section("Chinese")
WITH_SIDE = "served with your choice of noodles, rice or fries"
add(F, "Chicken Chilli Dry", 1350, f"Boneless chicken with fresh green chilli, {WITH_SIDE}")
add(F, "Chicken Shashlik", 1250, f"Chicken breast marinated in special spices, {WITH_SIDE}")
add(F, "Chicken Szechuan", 1250, "Chicken breast in sweet & spicy sauce, served with noodles")
add(F, "Chicken Stir Fry", 1250, f"Chicken breast, {WITH_SIDE}")
add(F, "Chicken Chowmein", 1250, "Noodles with chicken, cabbage, carrot, capsicum and Chinese sauce")
add(F, "Beef Chilli Dry", 1500, f"Boneless beef with fresh green chilli, {WITH_SIDE}")
add(F, "Kung Pao Chicken", 1250, "Fried chicken, carrots, capsicum and peanuts in Chinese sauce, served with garlic rice")

section("Pasta")
add(F, "Fettuccine Alfredo", 1150, "Chicken breast in fresh cream over pasta with parmesan sauce")
add(F, "Spicy Fettuccine", 1150, "Pasta with marinated chicken strips in a spicy creamy herb sauce")
add(F, "Penne Arrabbiata", 1150, "Penne in olive oil with garlic chicken and creamy cheese spinach sauce")
add(F, "Macaroni Chicken & Cheese", 1150, "Chicken macaroni with capsicum, onion and cheddar sauce")
add(F, "Chicken Supreme Pasta", 1250)

section("Desi")  # (half / full)
sized(F, "Chicken Karahi", {"Half": 1600, "Full": 3200}, "Desi")
for n in ["Chicken Boneless", "White Handi", "Chicken Hara Masala", "Achari Handi"]:
    sized(F, n, {"Half": 1700, "Full": 3300}, "Desi")

section("Desi BBQ")
add(F, "Fish Haryali Tikka", 2600, "Desi BBQ, 8-9 pieces")
add(F, "Fish Tikka", 2600, "Desi BBQ, 8-9 pieces")
add(F, "Chicken Malai Boti", 1350, "Desi BBQ, 9-10 pieces")
add(F, "Green Boti", 1350, "Desi BBQ, 9-10 pieces")
add(F, "Chicken Tikka Boti", 1250, "Desi BBQ, 9-10 pieces")
add(F, "Chicken Kastoori Boti", 1450, "Desi BBQ, 9-10 pieces")
add(F, "Chicken Gola Kabab", 1250, "Desi BBQ")
add(F, "Chicken Seekh Kabab", 1250, "Desi BBQ, 8 pieces")
add(F, "Chicken Reshmi Kabab", 1250, "Desi BBQ, 6 pieces")
add(F, "Chicken Cheese Kabab", 1450, "Desi BBQ, 6 pieces")
add(F, "Chicken Kastoori Kabab", 1500, "Desi BBQ, 6 pieces")
add(F, "BBQ Platter", 6500, "4 each: chicken boti, malai boti, green boti, gola kabab and wings, with fried rice")

section("Rice")
add(F, "Chicken Fried Rice", 750)
add(F, "Egg Fried Rice", 650)
add(F, "Vegetable Fried Rice", 650)

section("Sides")
for n, p in [("Naan", 160), ("Roti", 160), ("Salad", 300), ("Buffalo Sauce", 260),
             ("Honey Mustard Sauce", 260), ("Garlic Sauce", 250), ("Raita", 250), ("Coleslaw", 250)]:
    add(F, n, p, "Side order")

section("Steaks")  # (chicken / beef)
STEAK = "served with your choice of side order and mixed vegetables"
steaks = [
    ("Tarragon Steak", "Tender chicken in double tarragon sauce with fries or mashed potatoes"),
    ("Moroccan Steak", "Two grilled breasts cooked in Moroccan sauce, with vegetables and fries"),
    ("Mexican Steak", f"Zesty Mexican-seasoned grilled steak with cheddar, grilled onions and jalapeño, {STEAK}"),
    ("Pepper Steak", f"Grilled fillet with creamy black peppercorn sauce, {STEAK}"),
    ("Mushroom Steak", f"Grilled with sautéed onion and mushroom, {STEAK}"),
    ("BBQ Steak", f"Grilled and topped with smoked BBQ sauce, {STEAK}"),
    ("Jalapeño Steak", f"Grilled fillet, {STEAK}"),
    ("American Steak", f"Spicy marinated, topped with fried egg and cheese, {STEAK}"),
    ("Frosty Special Steak", f"Marinated steak with our house special Frosty sauce, {STEAK}"),
    ("Twin Steak", f"Half with mushroom cream sauce, half with black pepper sauce, {STEAK}"),
]
for n, d in steaks:
    sized(F, n, {"Chicken": 2400, "Beef": 2700}, d)
add(F, "Chicken Supreme Steak", 2400, "Pan-fried chicken breast with black olives, capsicum and mushroom cream cheese")
add(F, "Stuffed Chicken Steak", 2400, f"Crumbed chicken breast stuffed with mushroom cream cheese, {STEAK}")

section("Pizza")  # (7" / 10" / 12")
def pizza(name: str, prices: tuple[int | None, int, int], description: str | None = None) -> None:
    sized(F, name, {s: p for s, p in zip(('7"', '10"', '12"'), prices) if p}, description)


pizza("Crown Crust Pizza", (None, 2000, 2700))
pizza("Stuffed Crust Pizza", (None, 2100, 2800))
regular = (890, 1800, 2500)
premium = (990, 2000, 2800)
pizza("Margherita Pizza", regular, "Pizza sauce, mozzarella")
pizza("Vegetarian Pizza", regular, "Mozzarella, onion, green pepper, mushroom, tomato and sweet corn")
pizza("Frosty Special Pizza", regular, "Cheese, green onion, mushroom, black olives, sweet corn and chicken")
pizza("Pepperoni Pizza", regular, "Cheese and beef pepperoni")
pizza("Sausage Pizza", regular, "Cheese with chicken or beef sausage")
pizza("Chicken Tikka Pizza", regular, "Cheese, chicken tikka, green pepper and tomato")
pizza("BBQ Pizza", regular, "Cheese, BBQ chicken, green pepper, onion and tomato with BBQ sauce")
pizza("Fajita Pizza", regular, "Cheese, chicken fajita, onion and pepperoni")
pizza("Chicken Supreme Pizza", regular, "Spicy chicken, sausage, chicken tikka, mushroom, green pepper and black olives")
pizza("Super Supreme Pizza", premium, "Beef sausage, chicken tikka, green pepper, onion, black olives, mushroom and sweet corn")
pizza("Ranch Pizza", premium, "Ranch sauce, cheese, spicy chicken, onion and olives")
pizza("Malai Boti Pizza", premium, "Cheese, malai boti, mushroom, sweet corn and tomato")
pizza("Chef Special Pizza", (None, 2300, 3000), "Beef and chicken, green pepper, tomato, sweet corn, mushroom, black olives and jalapeño")
pizza("Own Choice Pizza", premium)
pizza("Sweet Pizza", regular)
for extra in ["Extra Cheese", "Extra Meat", "Extra Veggies"]:
    pizza(extra, (120, 200, 260), "Pizza topping")

section("Drinks")
for n, p in [("Coke", 300), ("Sprite", 300), ("Fanta", 300), ("Mountain Dew", 300),
             ("Sting", 350), ("Red Bull", 900), ("Water", 100)]:
    add(B, n, p)
section("Mocktails")
for n, p in [("Margarita Mocktail", 550), ("Lemonade", 500), ("Fuzzy Lemonade", 600),
             ("Pink Lady", 650), ("Wake Up Call", 1050)]:
    add(B, n, p, "Mocktail")
section("Shakes")
for n in ["Strawberry", "Snickers", "Bounty", "Mars", "Oreo", "KitKat"]:
    add(B, f"{n} Shake", 900)
section("Hot drinks")
for n, p in [("Desi Tea", 350), ("Cardamom Tea", 350), ("Karak Tea", 350), ("Green Tea", 180)]:
    add(B, n, p, "Hot drink")


def slug(text: str) -> str:
    text = text.replace('"', "in").replace("&", "and").replace("ñ", "n")
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def q(v: str | None) -> str:
    return "NULL" if v is None else "'" + v.replace("'", "''") + "'"


def main() -> None:
    ids = [f"itm_{slug(n)}" for _, n, *_ in MENU]
    dupes = {i for i in ids if ids.count(i) > 1}
    assert not dupes, dupes
    rows = ",\n".join(
        f"    ({q(i)}, {q(c)}, {q(n)}, {q(d)}, {p})" for i, (c, n, p, d, _) in zip(ids, MENU)
    )
    sql = f"""-- Frosty Terrace menu as printed (December 2026). Generated by
-- scripts/gen_menu_migration.py; edit that file, not this one.
--
-- Runs once per database, like every migration. Fixed ids and
-- ON CONFLICT DO NOTHING make it safe on a database that already has some of
-- these items; prices or names changed later in the app are never overwritten.
-- Items with several prices (half/full, chicken/beef, pizza sizes) are one
-- menu item per price.

INSERT INTO menu_items (id, category_id, name, description, base_price) VALUES
{rows}
ON CONFLICT (id) DO NOTHING;
"""
    migrations = Path(__file__).resolve().parent.parent / "migrations"
    out = migrations / "0002_frosty_menu.sql"
    out.write_text(sql, encoding="utf-8")
    food = sum(1 for c, *_ in MENU if c == F)
    print(f"wrote {out.name}: {len(MENU)} items ({food} food, {len(MENU) - food} beverage)")

    values = ",\n".join(f"    ({q(i)}, {q(sec)})" for i, (*_, sec) in zip(ids, MENU))
    fix = f"""-- Menu sections as printed (the menu's headings). Generated by
-- scripts/gen_menu_migration.py; edit that file, not this one.
--
-- 0006 filled `section` with the text before the first comma of each
-- description. That is a section only for Breakfast; for the rest it is the
-- dish description ("3 pieces fried fish with cocktail and ta"). This sets
-- every seeded item's section by id instead.
--
-- Only rewrites a section that still holds what 0006 derived, so a section
-- staff changed in the app is kept. Items added in the app are not touched.

UPDATE menu_items AS m
SET section = v.section, updated_at = now()
FROM (VALUES
{values}
) AS v(id, section)
WHERE m.id = v.id
  AND m.category_id <> 'shisha'
  AND m.section IS NOT DISTINCT FROM
      nullif(left(btrim(regexp_replace(split_part(m.description, ',', 1), '\\s+', ' ', 'g')), 40), '');
"""
    out = migrations / "0007_fix_menu_sections.sql"
    out.write_text(fix, encoding="utf-8")
    print(f"wrote {out.name}: {len({sec for *_, sec in MENU})} sections")


if __name__ == "__main__":
    main()
