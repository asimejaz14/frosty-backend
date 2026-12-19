from fastapi import APIRouter

from ..audit import AuditBatch
from ..deps import Conn, CurrentActor
from ..errors import bad_request, not_found
from ..ids import new_id
from ..responses import RawJSON
from ..schemas import MenuItemCreateIn, MenuItemUpdateIn
from ..sqljson import MENU_ITEM, array
from ..text import clean

router = APIRouter(prefix="/menu", tags=["menu"])

# API field -> column
_COLUMNS = {
    "categoryId": "category_id",
    "name": "name",
    "description": "description",
    "basePrice": "base_price",
    "available": "available",
    "imageUrl": "image_url",
}


def _check_price(price: int) -> None:
    if price <= 0:
        raise bad_request("Price must be greater than zero", fields={"basePrice": "Must be greater than zero"})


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


@router.get("/items", summary="All menu items, including unavailable ones")
async def list_items(_: CurrentActor, conn: Conn):
    return RawJSON(
        await conn.fetchval(
            f"""
            SELECT {array(MENU_ITEM + ' ORDER BY c.position, m.name')}
            FROM menu_items m JOIN menu_categories c ON c.id = m.category_id
            """
        )
    )


@router.post("/items", status_code=201, summary="Create a menu item")
async def create_item(body: MenuItemCreateIn, actor: CurrentActor, conn: Conn):
    name = clean(body.name)
    if not name:
        raise bad_request("Name is required", fields={"name": "Required"})
    _check_price(body.basePrice)
    item_id = new_id("itm")
    async with conn.transaction():
        doc = await conn.fetchval(
            f"""
            INSERT INTO menu_items AS m (id, category_id, name, description, base_price, available, image_url)
            VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING {MENU_ITEM}
            """,
            item_id,
            body.categoryId,
            name,
            (body.description or "").strip() or None,
            body.basePrice,
            body.available,
            body.imageUrl,
        )
        audit = AuditBatch.of(actor)
        audit.add("menu.created", "menu_item", item_id, name, next=str(body.basePrice))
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
    if patch.get("basePrice") is not None:
        _check_price(patch["basePrice"])
    for required in ("categoryId", "basePrice", "available"):
        if required in patch and patch[required] is None:
            raise bad_request(f"{required} cannot be empty")

    async with conn.transaction():
        cur = await conn.fetchrow("SELECT * FROM menu_items WHERE id = $1 FOR UPDATE", item_id)
        if cur is None:
            raise not_found("Menu item not found")
        changed = {k: v for k, v in patch.items() if cur[_COLUMNS[k]] != v}
        if changed:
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
