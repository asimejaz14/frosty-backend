from contextlib import asynccontextmanager

import asyncpg
from fastapi import APIRouter, Response

from ..audit import AuditBatch
from ..deps import Conn, CurrentActor
from ..errors import bad_request, conflict, not_found
from ..ids import new_id
from ..responses import RawJSON
from ..schemas import MenuItemCreateIn, MenuItemUpdateIn, ShishaTierUpdateIn
from ..sqljson import MENU_ITEM, SHISHA_TIER, array
from ..text import clean

router = APIRouter(prefix="/menu", tags=["menu"])

# API field -> column
_COLUMNS = {
    "categoryId": "category_id",
    "name": "name",
    "description": "description",
    "basePrice": "base_price",
    "shishaTier": "shisha_tier",
    "section": "section",
    "available": "available",
    "imageUrl": "image_url",
}


def _check_price(price: int) -> None:
    if price <= 0:
        raise bad_request("Price must be greater than zero", fields={"basePrice": "Must be greater than zero"})


TIER_RULE = "Choose Normal or Premium for this flavor"
SHISHA_TIERS = ("normal", "premium")


def _check_tier(tier: str | None) -> str:
    if tier not in SHISHA_TIERS:
        raise bad_request(TIER_RULE, fields={"shishaTier": TIER_RULE})
    return tier


SECTION_MAX = 40


def _section(raw: str | None) -> str | None:
    """Trimmed, inner whitespace collapsed; empty means none."""
    section = clean(raw) or None
    if section and len(section) > SECTION_MAX:
        msg = f"Section can be up to {SECTION_MAX} characters"
        raise bad_request(msg, fields={"section": msg})
    return section


@asynccontextmanager
async def _unique_name(conn: asyncpg.Connection):
    """A transaction that turns a clash on the menu_items_unique_name index into
    a 409. The index is the check, so two tills saving at once can't both win.
    The body puts the saved item's (category, type, name) in the yielded dict."""
    item: dict = {}
    try:
        async with conn.transaction():
            yield item
    except asyncpg.UniqueViolationError as exc:
        if exc.constraint_name != "menu_items_unique_name":
            raise
        used = await conn.fetchrow(
            """
            SELECT m.name, t.name AS tier FROM menu_items m LEFT JOIN shisha_tiers t ON t.id = m.shisha_tier
            WHERE m.category_id = $1 AND m.shisha_tier IS NOT DISTINCT FROM $2::text
              AND menu_name_key(m.name) = menu_name_key($3) AND m.deleted_at IS NULL
            """,
            item["category"],
            item["tier"],
            item["name"],
        )
        name, tier = (used["name"], used["tier"]) if used else (item["name"], None)
        msg = f'"{name}" is already a {tier} flavor' if tier else f'"{name}" is already on the menu'
        raise conflict(msg, "MENU_ITEM_EXISTS", fields={"name": msg}) from None


def _text(v) -> str:
    return "none" if v is None or v == "" else str(v).lower() if isinstance(v, bool) else str(v)


@router.get("/categories", summary="Menu categories (fixed: food, beverage, shisha)")
async def categories(_: CurrentActor, conn: Conn):
    return RawJSON(
        await conn.fetchval(
            """
            SELECT coalesce(json_agg(json_build_object('id', id, 'name', name, 'active', active)
                                     ORDER BY position), '[]'::json)
            FROM menu_categories
            """
        )
    )


@router.get("/shisha-tiers", summary="Shisha types (Normal, Premium) and their prices")
async def list_tiers(_: CurrentActor, conn: Conn):
    return RawJSON(await conn.fetchval(f"SELECT {array(SHISHA_TIER + ' ORDER BY t.position')} FROM shisha_tiers t"))


@router.patch("/shisha-tiers/{tier_id}", summary="Rename a shisha type or change its price (new lines only)")
async def update_tier(tier_id: str, body: ShishaTierUpdateIn, actor: CurrentActor, conn: Conn):
    patch = body.model_dump(exclude_unset=True)
    if "price" in patch:
        price = patch["price"]
        if price is None or isinstance(price, bool) or price != int(price) or price <= 0:
            raise bad_request("Price must be greater than zero", fields={"price": "Must be a whole number above zero"})
        patch["price"] = int(price)
    if "name" in patch:
        patch["name"] = clean(patch["name"])
        if not patch["name"]:
            raise bad_request("Name is required", fields={"name": "Required"})

    async with conn.transaction():
        cur = await conn.fetchrow("SELECT * FROM shisha_tiers WHERE id = $1 FOR UPDATE", tier_id)
        if cur is None:
            raise not_found("Shisha type not found")
        changed = {k: v for k, v in patch.items() if cur[k] != v}
        if not changed:
            return RawJSON(await conn.fetchval(f"SELECT {SHISHA_TIER} FROM shisha_tiers t WHERE t.id = $1", tier_id))
        sets = ", ".join(f"{k} = ${i}" for i, k in enumerate(changed, start=2))
        doc = await conn.fetchval(
            f"UPDATE shisha_tiers t SET {sets}, updated_at = now() WHERE id = $1 RETURNING {SHISHA_TIER}",
            tier_id,
            *changed.values(),
        )
        audit = AuditBatch.of(actor)
        audit.add(
            "menu.updated",
            "shisha_tier",
            tier_id,
            f"{changed.get('name', cur['name'])} shisha",
            prev=", ".join(f"{k}: {cur[k]}" for k in changed),
            next=", ".join(f"{k}: {v}" for k, v in changed.items()),
        )
        await audit.flush(conn)
    return RawJSON(doc)


@router.get("/items", summary="All menu items, including unavailable ones")
async def list_items(_: CurrentActor, conn: Conn):
    return RawJSON(
        await conn.fetchval(
            f"""
            SELECT {array(MENU_ITEM + ' ORDER BY c.position, m.name')}
            FROM menu_items m JOIN menu_categories c ON c.id = m.category_id
            WHERE m.deleted_at IS NULL
            """
        )
    )


@router.post("/items", status_code=201, summary="Create a menu item")
async def create_item(body: MenuItemCreateIn, actor: CurrentActor, conn: Conn):
    name = clean(body.name)
    if not name:
        raise bad_request("Name is required", fields={"name": "Required"})
    tier = section = None
    if body.categoryId == "shisha":
        tier = _check_tier(body.shishaTier)  # basePrice and section are ignored for flavors
    else:
        _check_price(body.basePrice if body.basePrice is not None else 0)
        section = _section(body.section)
    item_id = new_id("itm")
    async with _unique_name(conn) as item:
        item.update(category=body.categoryId, tier=tier, name=name)
        row = await conn.fetchrow(
            f"""
            INSERT INTO menu_items AS m (id, category_id, name, description, base_price, available, image_url,
                                         shisha_tier, section)
            VALUES ($1, $2, $3, $4, coalesce((SELECT price FROM shisha_tiers WHERE id = $8), $5), $6, $7, $8, $9)
            RETURNING {MENU_ITEM} AS doc, (SELECT name FROM shisha_tiers WHERE id = $8) AS tier_name
            """,
            item_id,
            body.categoryId,
            name,
            (body.description or "").strip() or None,
            body.basePrice,
            body.available,
            body.imageUrl,
            tier,
            section,
        )
        doc = row["doc"]
        audit = AuditBatch.of(actor)
        audit.add(
            "menu.created",
            "menu_item",
            item_id,
            name,
            next=f"{row['tier_name']} flavor" if tier else str(body.basePrice),
        )
        await audit.flush(conn)
    return RawJSON(doc, status_code=201)


@router.patch("/items/{item_id}", summary="Update a menu item (price changes affect new order lines only)")
async def update_item(item_id: str, body: MenuItemUpdateIn, actor: CurrentActor, conn: Conn):
    patch = body.model_dump(exclude_unset=True)
    if "name" in patch:
        patch["name"] = clean(patch["name"])
        if not patch["name"]:
            raise bad_request("Name is required", fields={"name": "Required"})
    if "description" in patch:
        patch["description"] = (patch["description"] or "").strip() or None
    if "section" in patch:
        patch["section"] = _section(patch["section"])
    for required in ("categoryId", "available"):
        if required in patch and patch[required] is None:
            raise bad_request(f"{required} cannot be empty")

    async with _unique_name(conn) as item:
        cur = await conn.fetchrow(
            """SELECT m.*, t.price AS tier_price FROM menu_items m
               LEFT JOIN shisha_tiers t ON t.id = m.shisha_tier
               WHERE m.id = $1 AND m.deleted_at IS NULL FOR UPDATE OF m""",
            item_id,
        )
        if cur is None:
            raise not_found("Menu item not found")
        if (patch.get("categoryId") or cur["category_id"]) == "shisha":
            # Flavors: the type sets the price, so basePrice is ignored; they have no section.
            patch.pop("basePrice", None)
            patch.pop("section", None)
            if cur["section"] is not None:  # food or a drink becoming a flavor
                patch["section"] = None
            if "shishaTier" in patch:
                _check_tier(patch["shishaTier"])
            elif cur["shisha_tier"] is None:  # becoming a flavor
                raise bad_request(TIER_RULE, fields={"shishaTier": TIER_RULE})
        else:
            patch.pop("shishaTier", None)
            if cur["shisha_tier"] is not None:  # a flavor becoming food or a drink
                patch["shishaTier"] = None
                if patch.get("basePrice") is None:
                    patch["basePrice"] = cur["tier_price"]
            if "basePrice" in patch:
                if patch["basePrice"] is None:
                    raise bad_request("basePrice cannot be empty")
                _check_price(patch["basePrice"])
        changed = {k: v for k, v in patch.items() if cur[_COLUMNS[k]] != v}
        if changed:
            item.update(
                category=patch.get("categoryId", cur["category_id"]),
                tier=patch.get("shishaTier", cur["shisha_tier"]),
                name=patch.get("name", cur["name"]),
            )
            sets = ", ".join(f"{_COLUMNS[k]} = ${i}" for i, k in enumerate(changed, start=2))
            doc = await conn.fetchval(
                f"UPDATE menu_items m SET {sets}, updated_at = now() WHERE id = $1 RETURNING {MENU_ITEM}",
                item_id,
                *changed.values(),
            )
            audit = AuditBatch.of(actor)
            audit.add(
                "menu.updated",
                "menu_item",
                item_id,
                cur["name"],
                prev=", ".join(f"{k}: {_text(cur[_COLUMNS[k]])}" for k in changed),
                next=", ".join(f"{k}: {_text(v)}" for k, v in changed.items()),
            )
            await audit.flush(conn)
        else:
            doc = await conn.fetchval(f"SELECT {MENU_ITEM} FROM menu_items m WHERE m.id = $1", item_id)
    return RawJSON(doc)


@router.delete("/items/{item_id}", status_code=204, summary="Delete a menu item (orders that have it don't change)")
async def delete_item(item_id: str, actor: CurrentActor, conn: Conn):
    async with conn.transaction():
        # Soft delete: past order lines still refer to the row.
        name = await conn.fetchval(
            """UPDATE menu_items SET deleted_at = now(), updated_at = now()
               WHERE id = $1 AND deleted_at IS NULL RETURNING name""",
            item_id,
        )
        if name is None:
            raise not_found("Menu item not found")
        audit = AuditBatch.of(actor)
        audit.add("menu.deleted", "menu_item", item_id, name)
        await audit.flush(conn)
    return Response(status_code=204)
