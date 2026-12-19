from fastapi import APIRouter

from ..audit import AuditBatch
from ..deps import Conn, CurrentActor
from ..errors import bad_request
from ..responses import RawJSON
from ..schemas import SettingsUpdateIn
from ..sqljson import SETTINGS
from ..text import clean

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("", summary="Business settings")
async def get_settings_(_: CurrentActor, conn: Conn):
    return RawJSON(await conn.fetchval(f"SELECT {SETTINGS} FROM settings st WHERE st.id = 1"))


@router.patch("", summary="Update business name or business-day start hour")
async def update_settings(body: SettingsUpdateIn, actor: CurrentActor, conn: Conn):
    async with conn.transaction():
        cur = await conn.fetchrow("SELECT * FROM settings WHERE id = 1 FOR UPDATE")
        if body.timezone is not None and body.timezone != cur["timezone"]:
            raise bad_request("The timezone cannot be changed in this release")
        if body.currency is not None and body.currency != cur["currency"]:
            raise bad_request("The currency cannot be changed in this release")

        name, hour = cur["business_name"], cur["day_start_hour"]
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

        if prev:
            await conn.execute(
                "UPDATE settings SET business_name = $1, day_start_hour = $2, updated_at = now() WHERE id = 1",
                name,
                hour,
            )
            audit = AuditBatch.of(actor)
            audit.add("settings.updated", "settings", "settings", "Settings", prev=", ".join(prev), next=", ".join(nxt))
            await audit.flush(conn)
        doc = await conn.fetchval(f"SELECT {SETTINGS} FROM settings st WHERE st.id = 1")
    return RawJSON(doc)
