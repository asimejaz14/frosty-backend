from fastapi import APIRouter

from ..audit import AuditBatch
from ..deps import Conn, CurrentActor
from ..errors import bad_request
from ..responses import RawJSON
from ..schemas import SettingsUpdateIn, TableAreaIn
from ..sqljson import SETTINGS
from ..text import clean

router = APIRouter(prefix="/settings", tags=["settings"])


MAX_TABLE = 20  # orders.tableNumber holds "Inside 5": the area, a space and the table


def _table_areas(areas: list[TableAreaIn]) -> list[dict]:
    """The areas to store: names trimmed, inner spaces collapsed, rules checked."""

    def fail(msg: str):
        return bad_request(msg, fields={"tableAreas": msg})

    if not areas:
        raise fail("Keep at least one area")
    out: list[dict] = []
    ids: set[str] = set()
    names: set[str] = set()
    for a in areas:
        name = clean(a.name)
        if not name:
            raise fail("Every area needs a name")
        if len(name) > 40:
            raise fail("An area name can be up to 40 characters")
        if name.casefold() in names:
            raise fail(f'There are two areas called "{name}"')
        if not 1 <= len(a.id) <= 40 or a.id in ids:
            raise fail("Every area needs its own id, up to 40 characters")
        names.add(name.casefold())
        ids.add(a.id)
        tables = [clean(t) for t in a.tables]
        seen: set[str] = set()
        for t in tables:
            if not t:
                raise fail("Every table needs a number or name")
            full = f"{name} {t}"
            if len(full) > MAX_TABLE:
                raise fail(f'"{full}" is too long. The area and table can be up to {MAX_TABLE} characters together')
            if t.casefold() in seen:
                raise fail(f"{full} is listed twice")
            seen.add(t.casefold())
        out.append({"id": a.id, "name": name, "tables": tables})
    return out


def _describe_areas(areas: list[dict]) -> str:
    return ", ".join(f"{a['name']}: {len(a['tables'])} table{'' if len(a['tables']) == 1 else 's'}" for a in areas)


@router.get("", summary="Business settings")
async def get_settings_(_: CurrentActor, conn: Conn):
    return RawJSON(await conn.fetchval(f"SELECT {SETTINGS} FROM settings st WHERE st.id = 1"))


@router.patch("", summary="Update business name, business-day start hour or table areas")
async def update_settings(body: SettingsUpdateIn, actor: CurrentActor, conn: Conn):
    async with conn.transaction():
        cur = await conn.fetchrow("SELECT * FROM settings WHERE id = 1 FOR UPDATE")
        if body.timezone is not None and body.timezone != cur["timezone"]:
            raise bad_request("The timezone cannot be changed in this release")
        if body.currency is not None and body.currency != cur["currency"]:
            raise bad_request("The currency cannot be changed in this release")

        name, hour, areas = cur["business_name"], cur["day_start_hour"], cur["table_areas"]
        prev: list[str] = []
        nxt: list[str] = []
        if body.businessName is not None:
            new_name = clean(body.businessName)
            if not new_name:
                raise bad_request("Business name is required")
            if new_name != name:
                prev.append(f"name: {name}")
                nxt.append(f"name: {new_name}")
                name = new_name
        if body.dayStartHour is not None and body.dayStartHour != hour:
            if not 0 <= body.dayStartHour <= 8:
                raise bad_request("Business day must start between 00:00 and 08:00")
            prev.append(f"day starts {hour}:00")
            nxt.append(f"day starts {body.dayStartHour}:00")
            hour = body.dayStartHour
        details = None
        if body.tableAreas is not None:
            new_areas = _table_areas(body.tableAreas)
            if new_areas != areas:
                prev.append(_describe_areas(areas))
                nxt.append(_describe_areas(new_areas))
                if prev[-1] == nxt[-1]:  # same names and counts, so the text alone would show no difference
                    details = "Tables renamed or reordered"
                areas = new_areas

        if prev:
            await conn.execute(
                "UPDATE settings SET business_name = $1, day_start_hour = $2, table_areas = $3, updated_at = now() WHERE id = 1",
                name,
                hour,
                areas,
            )
            audit = AuditBatch.of(actor)
            audit.add(
                "settings.updated", "settings", "settings", "Settings",
                prev=", ".join(prev), next=", ".join(nxt), details=details,
            )  # fmt: skip
            await audit.flush(conn)
        doc = await conn.fetchval(f"SELECT {SETTINGS} FROM settings st WHERE st.id = 1")
    return RawJSON(doc)
