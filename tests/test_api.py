"""End-to-end checks of the contract in docs/backend-api.md against a real Postgres."""

import re
from datetime import date, datetime, timedelta
from pathlib import Path

import asyncpg
import pytest

from .conftest import PASSWORD, TEST_DB, bearer, login

pytestmark = pytest.mark.asyncio(loop_scope="session")


# ---------------------------------------------------------------- auth


async def test_login_failures_share_one_message(client):
    bad_user = await client.post("/auth/login", json={"username": "nobody", "password": "whatever1"})
    bad_pw = await client.post("/auth/login", json={"username": "areeba", "password": "wrong-password"})
    assert bad_user.status_code == bad_pw.status_code == 401
    assert bad_user.json()["message"] == bad_pw.json()["message"] == "Username or password is incorrect"


async def test_login_me_and_session_shape(client):
    s = await login(client, "AREEBA", remember=True)  # case-insensitive
    assert {"token", "expiresAt", "refreshToken", "refreshExpiresAt", "user"} <= s.keys()
    assert s["user"]["username"] == "areeba" and s["user"]["lastSignInAt"]
    me = await client.get("/auth/me", headers=bearer(s))
    assert me.status_code == 200 and me.json()["id"] == "stf_a"
    assert (await client.get("/auth/me")).status_code == 401
    assert (await client.get("/auth/me", headers={"Authorization": "Bearer junk"})).status_code == 401


async def test_refresh_rotation_and_reuse_detection(client):
    s1 = await login(client)
    r = await client.post("/auth/refresh", json={"refreshToken": s1["refreshToken"]})
    assert r.status_code == 200
    s2 = r.json()
    assert s2["refreshToken"] != s1["refreshToken"]
    assert s2["refreshExpiresAt"] == s1["refreshExpiresAt"]  # rotation never extends the session
    # A second tab presenting the just-rotated token within the grace window is fine.
    r = await client.post("/auth/refresh", json={"refreshToken": s1["refreshToken"]})
    assert r.status_code == 200
    # Rotate again; now s1's token is two generations old: treated as stolen.
    s3 = (await client.post("/auth/refresh", json={"refreshToken": s2["refreshToken"]})).json()
    r = await client.post("/auth/refresh", json={"refreshToken": s1["refreshToken"]})
    assert r.status_code == 401
    # ...and the whole session is revoked.
    assert (await client.get("/auth/me", headers=bearer(s3))).status_code == 401
    # An access token is not a refresh token.
    s4 = await login(client)
    assert (await client.post("/auth/refresh", json={"refreshToken": s4["token"]})).status_code == 401


async def test_logout_revokes(client):
    s = await login(client)
    assert (await client.post("/auth/logout", headers=bearer(s))).status_code == 204
    assert (await client.get("/auth/me", headers=bearer(s))).status_code == 401


async def test_lockout_after_five_failures(client):
    await client.post("/staff", headers=bearer(await login(client)),
                      json={"name": "Lock Me", "username": "lockme", "password": PASSWORD})
    for _ in range(5):
        r = await client.post("/auth/login", json={"username": "lockme", "password": "nope-nope"})
        assert r.status_code == 401
    r = await client.post("/auth/login", json={"username": "lockme", "password": PASSWORD})
    assert r.status_code == 429 and "Try again in" in r.json()["message"]


async def test_change_password(client):
    await client.post("/staff", headers=bearer(await login(client)),
                      json={"name": "Pw Changer", "username": "pwchanger", "password": PASSWORD})
    s = await login(client, "pwchanger")
    h = bearer(s)
    r = await client.post("/auth/change-password", headers=h, json={"currentPassword": "bad", "newPassword": "x" * 10})
    assert r.status_code == 422 and r.json()["message"] == "Current password is incorrect"
    r = await client.post("/auth/change-password", headers=h, json={"currentPassword": PASSWORD, "newPassword": "short"})
    assert r.status_code == 422
    r = await client.post("/auth/change-password", headers=h, json={"currentPassword": PASSWORD, "newPassword": PASSWORD})
    assert r.status_code == 422
    r = await client.post("/auth/change-password", headers=h, json={"currentPassword": PASSWORD, "newPassword": "brand-new-pw"})
    assert r.status_code == 204
    await login(client, "pwchanger", "brand-new-pw")


# ---------------------------------------------------------------- staff


async def test_staff_rules(client, auth):
    r = await client.post("/staff", headers=auth, json={"name": "  Saad   Qureshi ", "username": "Saad", "password": PASSWORD})
    assert r.status_code == 201, r.text
    saad = r.json()
    assert saad["name"] == "Saad Qureshi" and saad["initials"] == "SQ" and saad["username"] == "saad"
    assert "password" not in r.text and "hash" not in r.text

    dup = await client.post("/staff", headers=auth, json={"name": "X", "username": "saad", "password": PASSWORD})
    assert dup.status_code == 409 and dup.json()["message"] == 'Username "saad" is already taken'
    bad = await client.post("/staff", headers=auth, json={"name": "X", "username": "a!", "password": PASSWORD})
    assert bad.status_code == 422

    me = (await client.get("/auth/me", headers=auth)).json()
    r = await client.patch(f"/staff/{me['id']}", headers=auth, json={"active": False})
    assert r.status_code == 409 and r.json()["message"] == "You cannot deactivate your own account"

    saad_session = await login(client, "saad")
    r = await client.patch(f"/staff/{saad['id']}", headers=auth, json={"name": "Saad Q.", "active": False})
    assert r.status_code == 200 and r.json()["active"] is False and r.json()["initials"] == "SQ"
    assert (await client.get("/auth/me", headers=bearer(saad_session))).status_code == 401
    r = await client.post("/auth/login", json={"username": "saad", "password": PASSWORD})
    assert r.status_code == 403

    await client.patch(f"/staff/{saad['id']}", headers=auth, json={"active": True})
    saad_session = await login(client, "saad")
    r = await client.post(f"/staff/{saad['id']}/reset-password", headers=auth, json={"password": "reset-pass-1"})
    assert r.status_code == 204
    assert (await client.get("/auth/me", headers=bearer(saad_session))).status_code == 401
    await login(client, "saad", "reset-pass-1")

    staff = (await client.get("/staff", headers=auth)).json()
    actives = [s["active"] for s in staff]
    assert actives == sorted(actives, reverse=True)

    events = (await client.get("/audit", headers=auth, params={"types": "staff.updated"})).json()["items"]
    assert any("name: Saad Qureshi to Saad Q.; deactivated" == e.get("details") for e in events)


# ---------------------------------------------------------------- settings & menu


async def test_settings(client, auth):
    s = (await client.get("/settings", headers=auth)).json()
    areas = s.pop("tableAreas")
    assert s == {"businessName": "Frosty Terrace", "timezone": "Asia/Karachi", "dayStartHour": 4, "currency": "PKR"}
    assert [(a["id"], a["name"], a["tables"]) for a in areas] == [
        (id_, name, [str(n) for n in range(1, count + 1)])
        for id_, name, count in [("main", "Main Hall", 14), ("inside", "Inside", 12), ("outside", "Outside", 6)]
    ]
    r = await client.patch("/settings", headers=auth, json={"dayStartHour": 9})
    assert r.status_code == 422 and r.json()["message"] == "Business day must start between 00:00 and 08:00"
    r = await client.patch("/settings", headers=auth, json={"timezone": "UTC"})
    assert r.status_code == 422
    r = await client.patch("/settings", headers=auth, json={"dayStartHour": 5})
    assert r.json()["dayStartHour"] == 5
    ev = (await client.get("/audit", headers=auth, params={"type": "settings.updated"})).json()["items"][0]
    assert ev["prev"] == "day starts 4:00" and ev["next"] == "day starts 5:00"
    await client.patch("/settings", headers=auth, json={"dayStartHour": 4})


async def _menu(client, auth, category, name, price, available=True, tier=None):
    body = {"categoryId": category, "name": name, "basePrice": price, "available": available}
    if tier:
        body["shishaTier"] = tier
    r = await client.post("/menu/items", headers=auth, json=body)
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture(scope="module")
def menu_ids():
    return {}


async def test_menu(client, auth, menu_ids):
    cats = (await client.get("/menu/categories", headers=auth)).json()
    assert [c["id"] for c in cats] == ["food", "beverage", "shisha"]
    assert cats[2]["name"] == "Shisha"
    for key, cat, name, price, tier in [
        ("burger", "food", "Smash Beef Burger", 1250, None),
        ("tea", "beverage", "Peach Iced Tea", 420, None),
        ("mint", "shisha", "Mint", 0, "normal"),
        ("paan", "shisha", "Paan", 0, "normal"),
        ("kiwi", "shisha", "Kiwi", 0, "premium"),
    ]:
        menu_ids[key] = (await _menu(client, auth, cat, name, price, tier=tier))["id"]
    menu_ids["off"] = (await _menu(client, auth, "food", "Sold Out Wrap", 900, available=False))["id"]

    r = await client.post("/menu/items", headers=auth, json={"categoryId": "food", "name": "X", "basePrice": 0, "available": True})
    assert r.status_code == 422
    r = await client.post("/menu/items", headers=auth,
                          json={"categoryId": "food", "name": "X", "basePrice": 5, "available": True, "imageUrl": "ftp://x"})
    assert r.status_code == 422
    r = await client.patch(f"/menu/items/{menu_ids['burger']}", headers=auth, json={"basePrice": 1300})
    assert r.json()["basePrice"] == 1300
    ev = (await client.get("/audit", headers=auth, params={"type": "menu.updated"})).json()["items"][0]
    assert ev["prev"] == "basePrice: 1250" and ev["next"] == "basePrice: 1300"
    items = (await client.get("/menu/items", headers=auth)).json()
    assert any(not i["available"] for i in items)  # unavailable items are listed too


# ---------------------------------------------------------------- customers


async def test_customers(client, auth):
    a = (await client.post("/customers", headers=auth, json={"name": "Ali  Raza"})).json()
    b = (await client.post("/customers", headers=auth, json={"name": "Ali Raza"})).json()
    assert a["id"] != b["id"] and a["name"] == b["name"] == "Ali Raza"  # never merged
    found = (await client.get("/customers", headers=auth, params={"search": "ali r"})).json()
    assert {c["id"] for c in found} >= {a["id"], b["id"]}
    assert all(c["visits"] == 0 for c in found)
    assert (await client.get("/customers", headers=auth, params={"search": "100%_"})).json() == []


# ---------------------------------------------------------------- orders


async def test_order_lifecycle(client, auth, menu_ids):
    r = await client.post("/orders", headers=auth, json={})
    assert r.status_code == 422 and r.json()["message"] == "Enter a customer name or a table number"
    r = await client.post("/orders", headers=auth, json={"customerId": "cus_missing"})
    assert r.status_code == 404 and r.json()["message"] == "Selected customer no longer exists"

    r = await client.post("/orders", headers=auth, json={"newCustomerName": "Hira Malik", "tableNumber": " 7 "})
    assert r.status_code == 201, r.text
    o = r.json()
    oid = o["id"]
    assert o["status"] == "running" and o["paymentStatus"] == "unpaid" and o["items"] == [] and o["total"] == 0
    assert o["tableNumber"] == "7" and o["customerName"] == "Hira Malik"
    assert o["businessDate"] and o["createdBy"] == "stf_a"

    add = lambda body: client.post(f"/orders/{oid}/items", headers=auth, json=body)  # noqa: E731

    # Same item, same price -> one line with qty 3.
    await add({"kind": "menu", "menuItemId": menu_ids["burger"], "quantity": 1})
    o = (await add({"kind": "menu", "menuItemId": menu_ids["burger"], "quantity": 2})).json()
    assert len(o["items"]) == 1 and o["items"][0]["quantity"] == 3 and o["items"][0]["basePrice"] == 1300
    # Same item, different price -> separate line.
    o = (await add({"kind": "menu", "menuItemId": menu_ids["burger"], "quantity": 1, "unitPrice": 1100})).json()
    assert len(o["items"]) == 2
    # Unavailable.
    r = await add({"kind": "menu", "menuItemId": menu_ids["off"], "quantity": 1})
    assert r.status_code == 422 and r.json()["message"] == "Sold Out Wrap is marked unavailable"

    # Shisha: order-independent, priced by type (Normal = 2000), consolidates at same price.
    o = (await add({"kind": "shisha", "flavorIds": [menu_ids["paan"], menu_ids["mint"]], "quantity": 1, "unitPrice": 2000})).json()
    o = (await add({"kind": "shisha", "flavorIds": [menu_ids["mint"], menu_ids["paan"], menu_ids["mint"]], "quantity": 1, "unitPrice": 2000})).json()
    sh = [i for i in o["items"] if i["kind"] == "shisha"]
    assert len(sh) == 1 and sh[0]["quantity"] == 2 and sh[0]["name"] == "Mint + Paan" and sh[0]["basePrice"] == 2000
    assert sh[0]["comboKey"] == "+".join(sorted([menu_ids["mint"], menu_ids["paan"]]))
    assert [f["flavorName"] for f in sh[0]["flavors"]] == ["Mint", "Paan"]
    o = (await add({"kind": "shisha", "flavorIds": [menu_ids["mint"], menu_ids["paan"]], "quantity": 1, "unitPrice": 1900})).json()
    assert len([i for i in o["items"] if i["kind"] == "shisha"]) == 2
    r = await add({"kind": "shisha", "flavorIds": [menu_ids["burger"]], "quantity": 1, "unitPrice": 1000})
    assert r.status_code == 422

    # Quantity, price, remove.
    line = next(i for i in o["items"] if i["kind"] == "menu" and i["unitPrice"] == 1300)
    o = (await client.patch(f"/orders/{oid}/items/{line['id']}", headers=auth, json={"quantity": 2})).json()
    o = (await client.patch(f"/orders/{oid}/items/{line['id']}", headers=auth, json={"unitPrice": 0})).json()
    line = next(i for i in o["items"] if i["id"] == line["id"])
    assert line["unitPrice"] == 0 and line["basePrice"] == 1300 and line["lineTotal"] == 0
    tea = (await add({"kind": "menu", "menuItemId": menu_ids["tea"], "quantity": 1})).json()
    tea_line = next(i for i in tea["items"] if i.get("menuItemId") == menu_ids["tea"])
    o = (await client.request("DELETE", f"/orders/{oid}/items/{tea_line['id']}", headers=auth,
                              json={"reason": "Changed mind"})).json()
    assert all(i["id"] != tea_line["id"] for i in o["items"])
    # 0*2 + 1100*1 + 2000*2 + 1900*1, plus the usual service charge
    assert o["subtotal"] == sum(i["lineTotal"] for i in o["items"]) == 7000
    assert o["serviceCharge"] == 200 and o["serviceChargeEdited"] is False and o["total"] == 7200

    # Checkout.
    r = await client.post(f"/orders/{oid}/checkout", headers=auth, json={"method": "cash", "amountReceived": 7199})
    assert r.status_code == 422
    r = await client.post(f"/orders/{oid}/checkout", headers=auth, json={"method": "cash", "amountReceived": 8000})
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["status"] == "completed" and o["paymentStatus"] == "paid" and o["completedAt"]
    assert o["payments"][0]["amount"] == 7200 and o["payments"][0]["amountReceived"] == 8000

    # Closed orders do not change.
    r = await add({"kind": "menu", "menuItemId": menu_ids["tea"], "quantity": 1})
    assert r.status_code == 409 and r.json()["message"] == f"Order #{o['number']} is completed and can no longer change"
    r = await client.post(f"/orders/{oid}/cancel", headers=auth, json={})
    assert r.status_code == 409 and r.json()["message"] == "Paid orders cannot be cancelled"
    r = await client.post(f"/orders/{oid}/checkout", headers=auth, json={"method": "cash", "amountReceived": 8000})
    assert r.status_code == 409

    # Visit counted.
    cust = (await client.get("/customers", headers=auth, params={"search": "hira malik"})).json()
    assert cust[0]["visits"] == 1 and cust[0]["lastVisitAt"]

    # Audit trail for the order, in order.
    trail = (await client.get("/audit", headers=auth, params={"orderId": oid, "limit": 100})).json()
    types = [e["type"] for e in reversed(trail["items"])]
    assert types[0] == "order.created" and types[-2:] == ["payment.recorded", "order.completed"]
    assert "item.quantity_changed" in types and "item.price_changed" in types and "item.removed" in types
    removed = next(e for e in trail["items"] if e["type"] == "item.removed")
    assert removed["prev"] == "1 × Peach Iced Tea" and removed["details"] == "Changed mind"
    paid = next(e for e in trail["items"] if e["type"] == "payment.recorded")
    assert paid["next"] == "7200" and paid["details"] == "Cash, received 8000"
    first_shisha = next(e for e in reversed(trail["items"]) if e["type"] == "item.added" and "shisha" in e["next"])
    assert first_shisha["next"] == "1 × Normal shisha: Mint + Paan"


async def test_cancel_and_empty_checkout(client, auth):
    o = (await client.post("/orders", headers=auth, json={"tableNumber": "15"})).json()
    r = await client.post(f"/orders/{o['id']}/checkout", headers=auth, json={"method": "online", "amountReceived": 0})
    assert r.status_code == 422 and r.json()["message"] == "Add at least one item before completing the order"
    r = await client.post(f"/orders/{o['id']}/cancel", headers=auth, json={"reason": "Customer left"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled" and r.json()["cancellationReason"] == "Customer left"
    assert r.json()["cancelledAt"]
    found = (await client.get("/orders", headers=auth, params={"status": "cancelled", "search": "table 15"})).json()
    assert [x["id"] for x in found] == [o["id"]]
    assert (await client.get("/orders", headers=auth, params={"search": f"#{o['number']}"})).json()[0]["id"] == o["id"]
    assert (await client.get("/orders", headers=auth, params={"search": "t15"})).json()[0]["id"] == o["id"]


async def test_rename_updates_running_orders_only(client, auth, menu_ids):
    c = (await client.post("/customers", headers=auth, json={"name": "Zain Abbas"})).json()
    done = (await client.post("/orders", headers=auth, json={"customerId": c["id"]})).json()
    await client.post(f"/orders/{done['id']}/items", headers=auth, json={"kind": "menu", "menuItemId": menu_ids["tea"], "quantity": 1})
    await client.post(f"/orders/{done['id']}/checkout", headers=auth, json={"method": "online", "amountReceived": 520})
    running = (await client.post("/orders", headers=auth, json={"customerId": c["id"]})).json()
    await client.patch(f"/customers/{c['id']}", headers=auth, json={"name": "Zain Abbas Khan"})
    assert (await client.get(f"/orders/{running['id']}", headers=auth)).json()["customerName"] == "Zain Abbas Khan"
    assert (await client.get(f"/orders/{done['id']}", headers=auth)).json()["customerName"] == "Zain Abbas"


async def test_idempotency_key(client, auth, menu_ids):
    h = {**auth, "Idempotency-Key": "tap-123"}
    a = await client.post("/orders", headers=h, json={"tableNumber": "3"})
    b = await client.post("/orders", headers=h, json={"tableNumber": "3"})
    assert a.status_code == b.status_code == 201 and a.json()["id"] == b.json()["id"]
    oid = a.json()["id"]
    h2 = {**auth, "Idempotency-Key": "add-1"}
    body = {"kind": "menu", "menuItemId": menu_ids["tea"], "quantity": 1}
    await client.post(f"/orders/{oid}/items", headers=h2, json=body)
    o = (await client.post(f"/orders/{oid}/items", headers=h2, json=body)).json()
    assert o["items"][0]["quantity"] == 1
    r = await client.post(f"/orders/{oid}/checkout", headers=h2, json={"method": "cash", "amountReceived": 500})
    assert r.status_code == 422  # same key, different request


# ---------------------------------------------------------------- reports & audit


async def test_reports(client, auth):
    orders = (await client.get("/orders", headers=auth)).json()
    today = orders[0]["businessDate"]
    completed = [o for o in orders if o["status"] == "completed" and o["businessDate"] == today]
    revenue = sum(o["total"] for o in completed)
    cash = sum(o["total"] for o in completed if o["payments"][0]["method"] == "cash")

    d = (await client.get("/reports/dashboard", headers=auth, params={"businessDate": today})).json()
    t = d["totals"]
    assert t["revenue"] == revenue and t["cash"] == cash and t["online"] == revenue - cash
    assert t["serviceCharges"] == sum(o["serviceCharge"] for o in completed) > 0
    assert t["orders"] == len([o for o in orders if o["businessDate"] == today])
    assert t["completed"] == len(completed) and t["averageOrderValue"] == round(revenue / len(completed))
    assert len(d["hourly"]) == 24 and sum(h["orders"] for h in d["hourly"]) == t["orders"]
    assert sum(h["revenue"] for h in d["hourly"]) == revenue
    assert d["popular"]["combos"][0]["label"] == "Mint + Paan" and d["popular"]["combos"][0]["quantity"] == 3
    flavors = {f["label"]: f for f in d["popular"]["flavors"]}
    assert flavors["Mint"]["quantity"] == 3 and flavors["Mint"]["sales"] == (4000 + 1900) / 2
    running = d["runningOrders"]
    assert all(o["status"] == "running" for o in running)
    assert [o["createdAt"] for o in running] == sorted(o["createdAt"] for o in running)
    assert d["previous"]["orders"] == 0

    start = (date.fromisoformat(today) - timedelta(days=6)).isoformat()
    rr = (await client.get("/reports/range", headers=auth, params={"from": start, "to": today})).json()
    assert len(rr["series"]) == 7 and rr["series"][-1]["revenue"] == revenue
    assert rr["totals"]["revenue"] == revenue
    # Item sales and service charges add up to revenue.
    assert sum(e["sales"] for rows in rr["items"].values() for e in rows) + rr["totals"]["serviceCharges"] == revenue
    adj = rr["adjustments"]
    assert {a["unitPrice"] for a in adj} >= {0, 1100, 1900}
    zero = next(a for a in adj if a["unitPrice"] == 0)
    assert zero["difference"] == -2600 and zero["itemName"] == "Smash Beef Burger"
    assert rr["customers"]["visitsInPeriod"] == 2 and rr["customers"]["frequent"][0]["periodVisits"] == 1
    assert rr["customers"]["repeatInPeriod"] == 0
    r = await client.get("/reports/range", headers=auth, params={"from": today, "to": start})
    assert r.status_code == 422

    c = (await client.get("/reports/closing", headers=auth, params={"businessDate": today})).json()
    assert c["startsAt"].endswith("T23:00:00.000Z") and c["endsAt"].endswith("T22:59:59.000Z")
    assert c["quantities"]["shisha"] == 3 and c["totals"]["revenue"] == revenue
    assert all(o["businessDate"] == today for o in c["runningOrders"])


async def test_audit_filters_and_immutability(client, auth, database):
    page = (await client.get("/audit", headers=auth, params={"limit": 5})).json()
    assert len(page["items"]) == 5 and page["total"] > 5
    ids = [int(e["id"].split("_")[1]) for e in page["items"]]
    assert ids == sorted(ids, reverse=True)
    grouped = (await client.get("/audit", headers=auth, params={"types": "order.created,order.cancelled"})).json()
    assert {e["type"] for e in grouped["items"]} == {"order.created", "order.cancelled"}
    found = (await client.get("/audit", headers=auth, params={"search": "CUSTOMER LEFT"})).json()
    assert found["total"] == 1
    today = (await client.get("/orders", headers=auth)).json()[0]["businessDate"]
    day = (await client.get("/audit", headers=auth, params={"from": today, "to": today})).json()
    assert day["total"] == page["total"]
    old = (await client.get("/audit", headers=auth, params={"from": "2020-01-01", "to": "2020-01-02"})).json()
    assert old == {"items": [], "total": 0}

    import asyncpg

    from app.db import pool

    async with pool().acquire() as conn:
        with pytest.raises(asyncpg.RaiseError):
            await conn.execute("UPDATE audit_events SET details = 'x'")
        with pytest.raises(asyncpg.RaiseError):
            await conn.execute("DELETE FROM audit_events")


async def test_errors_are_human(client, auth):
    r = await client.post("/orders/nope/items", headers=auth, json={"kind": "menu", "menuItemId": "x"})
    assert r.status_code == 422 and r.json()["message"] and "fields" in r.json()
    r = await client.get("/orders/does-not-exist", headers=auth)
    assert r.status_code == 404 and r.json() == {"message": "Order not found", "code": "NOT_FOUND"}


# ---------------------------------------------------------------- shisha types


async def test_shisha_types(client, auth, menu_ids):
    # 1. Normal then Premium, with prices.
    tiers = (await client.get("/menu/shisha-tiers", headers=auth)).json()
    assert [(t["id"], t["name"], t["price"]) for t in tiers] == [("normal", "Normal", 2000), ("premium", "Premium", 2400)]

    # 3. A flavor needs a type; a bad type is rejected; basePrice is ignored.
    for tier in (None, "gold"):
        body = {"categoryId": "shisha", "name": "Grape", "basePrice": 0, "available": True}
        if tier:
            body["shishaTier"] = tier
        r = await client.post("/menu/items", headers=auth, json=body)
        assert r.status_code == 422 and r.json()["message"] == "Choose Normal or Premium for this flavor"
    r = await client.patch(f"/menu/items/{menu_ids['kiwi']}", headers=auth, json={"shishaTier": None})
    assert r.status_code == 422
    peach = await _menu(client, auth, "shisha", "Peach", 5, tier="premium")
    assert peach["shishaTier"] == "premium" and peach["basePrice"] == 2400
    mango = await _menu(client, auth, "shisha", "Mango Ice", 0, tier="premium")
    grape = await _menu(client, auth, "shisha", "Grape", 0, tier="premium", available=False)
    burger = next(i for i in (await client.get("/menu/items", headers=auth)).json() if i["id"] == menu_ids["burger"])
    assert burger["shishaTier"] is None
    ev = (await client.get("/audit", headers=auth, params={"type": "menu.created", "search": "peach"})).json()["items"][0]
    assert ev["next"] == "Premium flavor"
    r = await client.patch(f"/menu/items/{peach['id']}", headers=auth, json={"basePrice": 99})
    assert r.status_code == 200 and r.json()["basePrice"] == 2400

    o = (await client.post("/orders", headers=auth, json={"tableNumber": "S1"})).json()
    oid = o["id"]
    add = lambda body: client.post(f"/orders/{oid}/items", headers=auth, json=body)  # noqa: E731
    shishas = lambda o: [i for i in o["items"] if i["kind"] == "shisha"]  # noqa: E731

    # 4. Two Normal flavors, no unitPrice: priced from the type.
    o = (await add({"kind": "shisha", "flavorIds": [menu_ids["mint"], menu_ids["paan"]], "quantity": 1})).json()
    [line] = shishas(o)
    assert line["basePrice"] == line["unitPrice"] == 2000 and line["shishaTier"] == "normal"
    assert line["name"] == "Mint + Paan"
    # 5. Same flavors, reverse order: same line.
    o = (await add({"kind": "shisha", "flavorIds": [menu_ids["paan"], menu_ids["mint"]], "quantity": 1})).json()
    assert len(shishas(o)) == 1 and shishas(o)[0]["quantity"] == 2
    # 6. Different price: new line plus a price_changed event.
    o = (await add({"kind": "shisha", "flavorIds": [menu_ids["mint"], menu_ids["paan"]], "quantity": 1, "unitPrice": 1800})).json()
    assert len(shishas(o)) == 2
    trail = (await client.get("/audit", headers=auth, params={"orderId": oid, "limit": 100})).json()["items"]
    changed = next(e for e in trail if e["type"] == "item.price_changed")
    assert changed["prev"] == "2000" and changed["next"] == "1800" and changed["details"] == "Normal shisha: Mint + Paan"
    # unitPrice 0 is allowed (complimentary).
    o = (await add({"kind": "shisha", "flavorIds": [menu_ids["mint"]], "quantity": 1, "unitPrice": 0})).json()
    assert any(i["unitPrice"] == 0 for i in shishas(o))

    async def rejected(ids, message, **extra):
        r = await add({"kind": "shisha", "flavorIds": ids, "quantity": 1, **extra})
        assert r.status_code == 422 and r.json()["message"] == message, r.text

    # 7. Mixed types.
    await rejected([menu_ids["mint"], menu_ids["kiwi"]], "All flavors in one shisha must be the same type: all Normal or all Premium")
    # 8. Four flavors.
    many = [menu_ids["kiwi"], peach["id"], mango["id"], menu_ids["mint"]]
    await rejected(many, "A shisha can have up to 3 flavors")
    # 9. Unavailable.
    await rejected([grape["id"]], "Grape is marked unavailable")
    await rejected([], "Choose at least one valid flavor")
    await rejected([menu_ids["burger"]], "Choose at least one valid flavor")
    await rejected([menu_ids["kiwi"]], "Price cannot be negative", unitPrice=-5)
    # 10. Duplicate ids count once.
    o = (await add({"kind": "shisha", "flavorIds": [menu_ids["kiwi"], menu_ids["kiwi"]], "quantity": 1})).json()
    kiwi = next(i for i in shishas(o) if i["name"] == "Kiwi")
    assert len(kiwi["flavors"]) == 1 and kiwi["shishaTier"] == "premium" and kiwi["unitPrice"] == 2400
    # Three Premium flavors are fine.
    o = (await add({"kind": "shisha", "flavorIds": many[:3], "quantity": 2})).json()
    assert any(i["name"] == "Kiwi + Mango Ice + Peach" and i["quantity"] == 2 for i in shishas(o))

    # 2 + 11. Change Premium's price: flavors follow, existing lines keep theirs, audit written.
    r = await client.patch("/menu/shisha-tiers/premium", headers=auth, json={"price": 2600})
    assert r.status_code == 200 and r.json()["price"] == 2600
    items = {i["id"]: i for i in (await client.get("/menu/items", headers=auth)).json()}
    assert items[menu_ids["kiwi"]]["basePrice"] == items[peach["id"]]["basePrice"] == 2600
    assert items[menu_ids["mint"]]["basePrice"] == 2000
    o = (await client.get(f"/orders/{oid}", headers=auth)).json()
    assert next(i for i in shishas(o) if i["name"] == "Kiwi")["unitPrice"] == 2400
    ev = (await client.get("/audit", headers=auth, params={"type": "menu.updated", "limit": 1})).json()["items"][0]
    assert (ev["entity"], ev["entityId"], ev["entityLabel"]) == ("shisha_tier", "premium", "Premium shisha")
    assert ev["prev"] == "price: 2400" and ev["next"] == "price: 2600"
    # No change: no event.
    await client.patch("/menu/shisha-tiers/premium", headers=auth, json={"price": 2600})
    again = (await client.get("/audit", headers=auth, params={"type": "menu.updated", "limit": 1})).json()["items"][0]
    assert again["id"] == ev["id"]

    for body, message in [({"price": 0}, "Price must be greater than zero"), ({"price": 10.5}, "Price must be greater than zero"),
                          ({"name": "  "}, "Name is required")]:
        r = await client.patch("/menu/shisha-tiers/premium", headers=auth, json=body)
        assert r.status_code == 422 and r.json()["message"] == message
    r = await client.patch("/menu/shisha-tiers/gold", headers=auth, json={"price": 10})
    assert r.status_code == 404 and r.json()["message"] == "Shisha type not found"

    # Removal names the type.
    o = (await client.request("DELETE", f"/orders/{oid}/items/{kiwi['id']}", headers=auth, json={})).json()
    trail = (await client.get("/audit", headers=auth, params={"orderId": oid, "type": "item.removed"})).json()["items"]
    assert trail[0]["prev"] == "1 × Premium shisha: Kiwi"

    # A flavor turned into food needs a price of its own and loses its type.
    r = await client.patch(f"/menu/items/{grape['id']}", headers=auth, json={"categoryId": "food", "basePrice": 700})
    assert r.json()["shishaTier"] is None and r.json()["basePrice"] == 700
    r = await client.patch(f"/menu/items/{menu_ids['tea']}", headers=auth, json={"categoryId": "shisha"})
    assert r.status_code == 422 and r.json()["message"] == "Choose Normal or Premium for this flavor"

    await client.post(f"/orders/{oid}/cancel", headers=auth, json={})


# ---------------------------------------------------------------- order details: PATCH / DELETE /orders/:id


async def _trail(client, auth, oid, type_):
    trail = (await client.get("/audit", headers=auth, params={"orderId": oid, "type": type_})).json()
    return trail["items"]


async def test_update_order_customer_and_table(client, auth):
    o = (await client.post("/orders", headers=auth, json={"tableNumber": "7"})).json()
    oid = o["id"]
    patch = lambda body: client.patch(f"/orders/{oid}", headers=auth, json=body)  # noqa: E731

    # 1. New customer on a table-only order.
    r = await patch({"newCustomerName": "  Ali  "})
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["customerName"] == "Ali" and o["customerId"] and o["tableNumber"] == "7"
    ev = await _trail(client, auth, oid, "order.updated")
    assert len(ev) == 1 and ev[0]["prev"] == "Table 7" and ev[0]["next"] == "Ali, Table 7"
    assert ev[0]["entity"] == "order" and ev[0]["entityLabel"] == f"#{o['number']}"
    ali = o["customerId"]

    # 2. Remove the table.
    o = (await patch({"tableNumber": None})).json()
    assert o["tableNumber"] is None and o["customerId"] == ali

    # 3. Removing the customer too would leave neither: 422, nothing changes.
    r = await patch({"customerId": None})
    assert r.status_code == 422 and r.json()["message"] == "Enter a customer name or a table number"
    assert (await client.get(f"/orders/{oid}", headers=auth)).json()["customerId"] == ali
    r = await patch({"customerId": None, "tableNumber": "   "})
    assert r.status_code == 422  # "" after trimming removes the table

    # Existing customer, unknown customer, back to a table only.
    c = (await client.post("/customers", headers=auth, json={"name": "Sana Tariq"})).json()
    o = (await patch({"customerId": c["id"], "tableNumber": "9"})).json()
    assert o["customerName"] == "Sana Tariq" and o["tableNumber"] == "9"
    r = await patch({"customerId": "cus_missing"})
    assert r.status_code == 404 and r.json()["message"] == "Selected customer no longer exists"
    o = (await patch({"customerId": None})).json()
    assert o["customerId"] is None and o["customerName"] is None and o["tableNumber"] == "9"
    ev = await _trail(client, auth, oid, "order.updated")
    assert [(e["prev"], e["next"]) for e in reversed(ev)] == [
        ("Table 7", "Ali, Table 7"),
        ("Ali, Table 7", "Ali"),
        ("Ali", "Sana Tariq, Table 9"),
        ("Sana Tariq, Table 9", "Table 9"),
    ]

    # 6. No change: 200, no event.
    r = await patch({"tableNumber": "9"})
    assert r.status_code == 200 and r.json()["tableNumber"] == "9"
    r = await patch({})
    assert r.status_code == 200
    assert len(await _trail(client, auth, oid, "order.updated")) == 4

    # Search text follows the change.
    found = (await client.get("/orders", headers=auth, params={"search": "t9", "status": "running"})).json()
    assert oid in [x["id"] for x in found]


async def test_update_order_rules(client, auth, menu_ids):
    # 4. A new customer in the same call makes removing the table fine.
    o = (await client.post("/orders", headers=auth, json={"tableNumber": "4"})).json()
    r = await client.patch(f"/orders/{o['id']}", headers=auth, json={"newCustomerName": "X", "tableNumber": None})
    assert r.status_code == 200 and r.json()["customerName"] == "X" and r.json()["tableNumber"] is None
    # newCustomerName wins over customerId.
    c = (await client.post("/customers", headers=auth, json={"name": "Ignored Person"})).json()
    r = await client.patch(f"/orders/{o['id']}", headers=auth, json={"customerId": c["id"], "newCustomerName": "Y"})
    assert r.json()["customerName"] == "Y" and r.json()["customerId"] != c["id"]

    # A rejected call creates no customer.
    o2 = (await client.post("/orders", headers=auth, json={"tableNumber": "5"})).json()
    before = len((await client.get("/customers", headers=auth, params={"search": "Ghost Guest"})).json())
    await client.post(f"/orders/{o2['id']}/items", headers=auth,
                      json={"kind": "menu", "menuItemId": menu_ids["tea"], "quantity": 1})
    await client.post(f"/orders/{o2['id']}/checkout", headers=auth, json={"method": "online", "amountReceived": 520})
    # 5. Completed order: 409.
    r = await client.patch(f"/orders/{o2['id']}", headers=auth, json={"newCustomerName": "Ghost Guest"})
    assert r.status_code == 409
    assert r.json()["message"] == f"Order #{o2['number']} is completed and can no longer change"
    assert len((await client.get("/customers", headers=auth, params={"search": "Ghost Guest"})).json()) == before
    r = await client.patch("/orders/ord_missing", headers=auth, json={"tableNumber": "1"})
    assert r.status_code == 404 and r.json()["message"] == "Order not found"


async def test_discard_empty_order(client, auth, menu_ids):
    today = (await client.post("/orders", headers=auth, json={"tableNumber": "30"})).json()["businessDate"]
    dash = lambda: client.get("/reports/dashboard", headers=auth, params={"businessDate": today})  # noqa: E731
    running_before = (await dash()).json()["totals"]["running"]
    orders_before = (await dash()).json()["totals"]["orders"]

    # 7. Empty running order: 204 and gone everywhere.
    o = (await client.post("/orders", headers=auth, json={"tableNumber": "31"})).json()
    oid = o["id"]
    assert (await dash()).json()["totals"]["running"] == running_before + 1
    r = await client.delete(f"/orders/{oid}", headers=auth)
    assert r.status_code == 204 and r.content == b""
    assert (await client.get(f"/orders/{oid}", headers=auth)).status_code == 404
    assert oid not in [x["id"] for x in (await client.get("/orders", headers=auth)).json()]
    d = (await dash()).json()
    assert d["totals"]["running"] == running_before and d["totals"]["orders"] == orders_before
    assert oid not in [x["id"] for x in d["runningOrders"]]
    closing = (await client.get("/reports/closing", headers=auth, params={"businessDate": today})).json()
    assert oid not in [x["id"] for x in closing["runningOrders"]]
    ev = await _trail(client, auth, oid, "order.discarded")
    assert len(ev) == 1 and ev[0]["entityId"] == oid and ev[0]["entityLabel"] == f"#{o['number']}"
    assert ev[0]["prev"] is None and ev[0]["next"] is None and ev[0]["details"] is None
    assert len(await _trail(client, auth, oid, "order.created")) == 1  # earlier events stay
    # A discarded order is gone for every other call too.
    assert (await client.delete(f"/orders/{oid}", headers=auth)).status_code == 404
    assert (await client.patch(f"/orders/{oid}", headers=auth, json={"tableNumber": "1"})).status_code == 404
    r = await client.post(f"/orders/{oid}/items", headers=auth,
                          json={"kind": "menu", "menuItemId": menu_ids["tea"], "quantity": 1})
    assert r.status_code == 404
    assert (await client.post(f"/orders/{oid}/cancel", headers=auth, json={})).status_code == 404
    # Its number is not reused.
    nxt = (await client.post("/orders", headers=auth, json={"tableNumber": "32"})).json()
    assert nxt["number"] > o["number"]

    # 8. With an item: 409.
    add = {"kind": "menu", "menuItemId": menu_ids["tea"], "quantity": 1}
    o = (await client.post(f"/orders/{nxt['id']}/items", headers=auth, json=add)).json()
    r = await client.delete(f"/orders/{nxt['id']}", headers=auth)
    assert r.status_code == 409
    assert r.json()["message"] == "Only an order with no items can be discarded. Cancel it instead"

    # 9. Add, remove, then discard: 204.
    line = o["items"][0]["id"]
    await client.delete(f"/orders/{nxt['id']}/items/{line}", headers=auth)
    assert (await client.delete(f"/orders/{nxt['id']}", headers=auth)).status_code == 204

    # 10. Cancelled or completed: 409.
    c = (await client.post("/orders", headers=auth, json={"tableNumber": "33"})).json()
    await client.post(f"/orders/{c['id']}/cancel", headers=auth, json={})
    r = await client.delete(f"/orders/{c['id']}", headers=auth)
    assert r.status_code == 409 and r.json()["message"] == f"Order #{c['number']} is cancelled and can no longer change"
    done = (await client.post("/orders", headers=auth, json={"tableNumber": "34"})).json()
    await client.post(f"/orders/{done['id']}/items", headers=auth, json=add)
    await client.post(f"/orders/{done['id']}/checkout", headers=auth, json={"method": "online", "amountReceived": 520})
    assert (await client.delete(f"/orders/{done['id']}", headers=auth)).status_code == 409
    assert (await client.delete("/orders/ord_missing", headers=auth)).status_code == 404

    # Both new types are accepted by the audit filters.
    r = await client.get("/audit", headers=auth, params={"types": "order.updated,order.discarded"})
    assert r.status_code == 200 and {e["type"] for e in r.json()["items"]} == {"order.updated", "order.discarded"}


# ---------------------------------------------------------------- menu sections, dashboard shisha ranking


async def test_menu_sections(client, auth):
    # 1. Every item has a section key; flavors have null.
    items = (await client.get("/menu/items", headers=auth)).json()
    assert all("section" in i for i in items)
    assert all(i["section"] is None for i in items if i["categoryId"] == "shisha")
    # 6. Seeded items carry the printed menu's section (0006, corrected by 0007).
    tikka = next(i for i in items if i["id"] == "itm_fish_tikka")
    assert tikka["section"] == "Desi BBQ" and tikka["description"] == "Desi BBQ, 8-9 pieces"
    assert next(i for i in items if i["id"] == "itm_cheese_omelette")["section"] == "Breakfast"

    # 2. Trimmed and collapsed on create.
    r = await client.post("/menu/items", headers=auth, json={
        "categoryId": "food", "name": "Margherita", "basePrice": 1500, "section": "  Thin   crust  pizza ",
    })
    assert r.status_code == 201 and r.json()["section"] == "Thin crust pizza"
    pid = r.json()["id"]
    r = await client.post("/menu/items", headers=auth, json={"categoryId": "food", "name": "Plain", "basePrice": 100})
    assert r.json()["section"] is None

    # Change, then 3. clear with "" -> null and menu.updated.
    r = await client.patch(f"/menu/items/{pid}", headers=auth, json={"section": "Pizza"})
    assert r.json()["section"] == "Pizza"
    ev = (await client.get("/audit", headers=auth, params={"type": "menu.updated"})).json()["items"][0]
    assert ev["prev"] == "section: Thin crust pizza" and ev["next"] == "section: Pizza"
    r = await client.patch(f"/menu/items/{pid}", headers=auth, json={"section": ""})
    assert r.status_code == 200 and r.json()["section"] is None
    ev = (await client.get("/audit", headers=auth, params={"type": "menu.updated"})).json()["items"][0]
    assert ev["entityId"] == pid and ev["prev"] == "section: Pizza" and ev["next"] == "section: none"

    # 5. 41 characters: 422 (create and update); 40 is fine.
    for call in (
        lambda s: client.post("/menu/items", headers=auth, json={"categoryId": "food", "name": "Y", "basePrice": 1, "section": s}),
        lambda s: client.patch(f"/menu/items/{pid}", headers=auth, json={"section": s}),
    ):
        r = await call("x" * 41)
        assert r.status_code == 422 and r.json()["message"] == "Section can be up to 40 characters"
    assert (await client.patch(f"/menu/items/{pid}", headers=auth, json={"section": "x" * 40})).status_code == 200

    # 4. A flavor ignores section.
    r = await client.post("/menu/items", headers=auth, json={
        "categoryId": "shisha", "name": "Blueberry", "shishaTier": "normal", "section": "Pizza",
    })
    assert r.status_code == 201 and r.json()["section"] is None
    r = await client.patch(f"/menu/items/{r.json()['id']}", headers=auth, json={"section": "Pizza"})
    assert r.status_code == 200 and r.json()["section"] is None
    # Moving an item into shisha clears its section.
    r = await client.patch(f"/menu/items/{pid}", headers=auth, json={"categoryId": "shisha", "shishaTier": "normal"})
    assert r.status_code == 200 and r.json()["section"] is None


async def test_seeded_menu_sections(client, auth):
    """0007: every seeded item has one of the printed menu's 18 sections, and
    re-running it fixes only sections still holding 0006's guess."""
    sql = (Path(__file__).resolve().parent.parent / "migrations" / "0007_fix_menu_sections.sql").read_text(encoding="utf-8")
    seeded = dict(re.findall(r"\('(itm_[a-z0-9_]+)', '([^']+)'\)", sql))
    assert len(seeded) == 189

    items = {i["id"]: i for i in (await client.get("/menu/items", headers=auth)).json()}
    assert {i: items[i]["section"] for i in seeded} == seeded
    assert len(set(seeded.values())) == 18
    assert items["itm_fish_and_chips"]["section"] == "Fish"
    assert items["itm_bbq_platter"]["section"] == "Desi BBQ"
    assert items["itm_naan"]["section"] == "Sides"

    # A staff edit survives a re-run; a section still holding 0006's guess is fixed.
    r = await client.patch("/menu/items/itm_coke", headers=auth, json={"section": "Soft drinks"})
    assert r.json()["section"] == "Soft drinks"
    conn = await asyncpg.connect(TEST_DB)
    try:
        await conn.execute(
            "UPDATE menu_items SET section = left(split_part(description, ',', 1), 40) WHERE id = 'itm_fish_and_chips'"
        )
        await conn.execute(sql)
    finally:
        await conn.close()
    items = {i["id"]: i for i in (await client.get("/menu/items", headers=auth)).json()}
    assert items["itm_coke"]["section"] == "Soft drinks"
    assert items["itm_fish_and_chips"]["section"] == "Fish"
    await client.patch("/menu/items/itm_coke", headers=auth, json={"section": "Drinks"})


async def test_dashboard_shisha_ranking(client, auth):
    ids = {}
    for name in ("Grapefruit", "Lychee"):
        r = await client.post("/menu/items", headers=auth, json={"categoryId": "shisha", "name": name, "shishaTier": "normal"})
        ids[name] = r.json()["id"]
    o = (await client.post("/orders", headers=auth, json={"tableNumber": "40"})).json()
    add = lambda flavors, qty: client.post(f"/orders/{o['id']}/items", headers=auth,  # noqa: E731
                                           json={"kind": "shisha", "flavorIds": flavors, "quantity": qty})
    await add([ids["Grapefruit"]], 10)
    await add([ids["Lychee"], ids["Grapefruit"]], 20)

    d = (await client.get("/reports/dashboard", headers=auth, params={"businessDate": o["businessDate"]})).json()
    top = d["popular"]["shisha"]
    assert [(e["label"], e["quantity"], e["sales"]) for e in top[:2]] == [
        ("Grapefruit + Lychee", 20, 40000),
        ("Grapefruit", 10, 20000),
    ]
    assert len(top) <= 6 and {"flavors", "combos"} <= d["popular"].keys()


# ---------------------------------------------------------------- dashboard hourly: by the hour paid


async def test_dashboard_hourly_by_payment_time(client, auth, menu_ids):
    from app.db import pool

    day = "2021-06-01"
    line = {"kind": "menu", "menuItemId": menu_ids["burger"], "quantity": 1, "unitPrice": 2000}

    async def order(table, pay=True):
        o = (await client.post("/orders", headers=auth, json={"tableNumber": table})).json()
        await client.post(f"/orders/{o['id']}/items", headers=auth, json=line)
        if pay:
            await client.post(f"/orders/{o['id']}/checkout", headers=auth, json={"method": "cash", "amountReceived": 2100})
        return o["id"]

    late, after_day, running = await order("50"), await order("51"), await order("52", pay=False)
    local = "(($2::date + $3::text::interval)::timestamp AT TIME ZONE (SELECT timezone FROM settings))"
    async with pool().acquire() as conn:
        # Created 19:10, paid 21:30 local.
        await conn.execute(
            f"""UPDATE orders SET business_date = $2::date, created_at = {local},
                       completed_at = (($2::date + '21:30'::interval)::timestamp AT TIME ZONE (SELECT timezone FROM settings))
                WHERE id = $1""",
            late, date.fromisoformat(day), "19:10",
        )
        # Created 10 minutes before the business day ended, paid 10 minutes after.
        await conn.execute(
            """UPDATE orders SET business_date = $2::date, created_at = bday_start($2::date + 1) - interval '10 minutes',
                       completed_at = bday_start($2::date + 1) + interval '10 minutes' WHERE id = $1""",
            after_day, date.fromisoformat(day),
        )
        await conn.execute(f"UPDATE orders SET business_date = $2::date, created_at = {local} WHERE id = $1",
                           running, date.fromisoformat(day), "20:05")

    d = (await client.get("/reports/dashboard", headers=auth, params={"businessDate": day})).json()
    by_hour = {h["hour"]: h for h in d["hourly"]}
    assert (by_hour[19]["orders"], by_hour[19]["revenue"], by_hour[19]["paidOrders"]) == (1, 0, 0)
    assert (by_hour[20]["orders"], by_hour[20]["revenue"], by_hour[20]["paidOrders"]) == (1, 0, 0)
    assert (by_hour[21]["orders"], by_hour[21]["revenue"], by_hour[21]["paidOrders"]) == (0, 2100, 1)
    last = d["hourly"][23]
    assert last["slot"] == 23 and last["revenue"] == 2100 and last["paidOrders"] == 1 and last["orders"] == 1
    t = d["totals"]
    assert sum(h["revenue"] for h in d["hourly"]) == t["revenue"] == 4200 and t["serviceCharges"] == 200
    assert sum(h["paidOrders"] for h in d["hourly"]) == t["completed"] == 2
    assert sum(h["orders"] for h in d["hourly"]) == t["orders"] == 3


# ---------------------------------------------------------------- menu changes never rewrite orders


async def test_menu_changes_do_not_touch_existing_orders(client, auth):
    item = await _menu(client, auth, "food", "Tuna Sandwich", 1000)
    flavor = await _menu(client, auth, "shisha", "Watermelon", 0, tier="premium")
    tier_price = next(t["price"] for t in (await client.get("/menu/shisha-tiers", headers=auth)).json() if t["id"] == "premium")

    async def add(oid, body):
        r = await client.post(f"/orders/{oid}/items", headers=auth, json=body)
        assert r.status_code == 200, r.text
        return r.json()

    sandwich = {"kind": "menu", "menuItemId": item["id"], "quantity": 2}
    shisha = {"kind": "shisha", "flavorIds": [flavor["id"]], "quantity": 1}

    # A paid order and a running order, both with the item and the flavor at today's prices.
    paid = (await client.post("/orders", headers=auth, json={"tableNumber": "60"})).json()
    await add(paid["id"], sandwich)
    o = await add(paid["id"], shisha)
    r = await client.post(f"/orders/{paid['id']}/checkout", headers=auth,
                          json={"method": "cash", "amountReceived": o["total"]})
    paid_before = r.json()
    assert paid_before["total"] == 2 * 1000 + tier_price + 100  # and the service charge
    running = (await client.post("/orders", headers=auth, json={"tableNumber": "61"})).json()
    await add(running["id"], sandwich)
    running_before = await add(running["id"], shisha)
    report_before = (await client.get("/reports/closing", headers=auth,
                                      params={"businessDate": paid_before["businessDate"]})).json()

    # The menu changes: new prices, new names, taken off the menu.
    await client.patch(f"/menu/items/{item['id']}", headers=auth,
                       json={"basePrice": 1500, "name": "Tuna Sandwich Deluxe", "available": False})
    await client.patch(f"/menu/items/{flavor['id']}", headers=auth, json={"name": "Watermelon Ice"})
    await client.patch("/menu/shisha-tiers/premium", headers=auth, json={"price": tier_price + 500})

    # The paid order is exactly as it was billed: names, prices, totals and payment.
    assert (await client.get(f"/orders/{paid['id']}", headers=auth)).json() == paid_before
    # Reports built from it don't move either.
    report_after = (await client.get("/reports/closing", headers=auth,
                                     params={"businessDate": paid_before["businessDate"]})).json()
    assert report_after["totals"] == report_before["totals"]

    # A running order keeps the price its lines were added at...
    now = (await client.get(f"/orders/{running['id']}", headers=auth)).json()
    assert now["items"] == running_before["items"] and now["total"] == running_before["total"]
    # ...and lines can still be changed after the item left the menu.
    line = next(i for i in now["items"] if i["kind"] == "menu")
    r = await client.patch(f"/orders/{running['id']}/items/{line['id']}", headers=auth, json={"quantity": 3})
    assert r.status_code == 200
    line = next(i for i in r.json()["items"] if i["id"] == line["id"])
    assert (line["name"], line["unitPrice"], line["lineTotal"]) == ("Tuna Sandwich", 1000, 3000)
    # New lines use the new menu: the unavailable item can't be added, the flavor comes at the new price.
    r = await client.post(f"/orders/{running['id']}/items", headers=auth, json=sandwich)
    assert r.status_code == 422 and r.json()["message"] == "Tuna Sandwich Deluxe is marked unavailable"
    o = await add(running["id"], shisha)
    shishas = sorted((i["unitPrice"], i["name"]) for i in o["items"] if i["kind"] == "shisha")
    assert shishas == [(tier_price, "Watermelon"), (tier_price + 500, "Watermelon Ice")]

    await client.patch("/menu/shisha-tiers/premium", headers=auth, json={"price": tier_price})


# ---------------------------------------------------------------- service charge


async def test_service_charge(client, auth, menu_ids):
    o = (await client.post("/orders", headers=auth, json={"tableNumber": "70"})).json()
    oid = o["id"]
    state = lambda o: (o["subtotal"], o["serviceCharge"], o["serviceChargeEdited"], o["total"])  # noqa: E731
    patch = lambda body: client.patch(f"/orders/{oid}", headers=auth, json=body)  # noqa: E731
    assert state(o) == (0, 0, False, 0)

    # It follows the subtotal, on both sides of every step.
    o = (await client.post(f"/orders/{oid}/items", headers=auth,
                           json={"kind": "menu", "menuItemId": menu_ids["tea"], "quantity": 1, "unitPrice": 1})).json()
    line = f"/orders/{oid}/items/{o['items'][0]['id']}"
    assert state(o) == (1, 100, False, 101)
    for price, charge in [(4999, 100), (5000, 200), (9999, 200), (10000, 300), (0, 0), (4999, 100)]:
        o = (await client.patch(line, headers=auth, json={"unitPrice": price})).json()
        assert state(o) == (price, charge, False, price + charge)
    changed = "order.service_charge_changed"
    assert await _trail(client, auth, oid, changed) == []  # automatic changes write no event

    # Staff set it: it stays when items change.
    r = await patch({"serviceCharge": 150})
    assert r.status_code == 200 and state(r.json()) == (4999, 150, True, 5149)
    o = (await client.patch(line, headers=auth, json={"unitPrice": 12000})).json()
    assert state(o) == (12000, 150, True, 12150)
    assert state((await patch({"serviceCharge": 0})).json()) == (12000, 0, True, 12000)
    assert state((await patch({"tableNumber": "71"})).json()) == (12000, 0, True, 12000)  # left out: no change
    # null: back to the usual charge. Setting the usual amount by hand keeps it, without an event.
    assert state((await patch({"serviceCharge": None})).json()) == (12000, 300, False, 12300)
    assert state((await patch({"serviceCharge": 300})).json()) == (12000, 300, True, 12300)
    assert state((await patch({"serviceCharge": 300})).json()) == (12000, 300, True, 12300)
    ev = await _trail(client, auth, oid, changed)
    assert [(e["prev"], e["next"]) for e in reversed(ev)] == [("100", "150"), ("150", "0"), ("0", "300")]
    assert len(await _trail(client, auth, oid, "order.updated")) == 1  # only the table change

    for bad in (-1, 10.5, "abc", "100", True, [1]):
        r = await patch({"serviceCharge": bad})
        assert r.status_code == 422 and r.json()["message"] == "Service charge must be a whole number, 0 or more", bad
        assert "serviceCharge" in r.json()["fields"]
    assert (await patch({"serviceCharge": 10**12})).status_code == 422

    # Table and charge in one call: one event each.
    o = (await patch({"tableNumber": "72", "serviceCharge": 250})).json()
    assert o["tableNumber"] == "72" and state(o) == (12000, 250, True, 12250)
    assert len(await _trail(client, auth, oid, "order.updated")) == 2

    # Checkout asks for the new total.
    pay = lambda amount: client.post(f"/orders/{oid}/checkout", headers=auth,  # noqa: E731
                                     json={"method": "online", "amountReceived": amount})
    assert (await pay(12249)).json()["code"] == "PAYMENT_SHORT"
    o = (await pay(12250)).json()
    assert o["payments"][0]["amount"] == 12250 and state(o) == (12000, 250, True, 12250)
    assert (await _trail(client, auth, oid, "payment.recorded"))[0]["next"] == "12250"
    r = await patch({"serviceCharge": 0})
    assert r.status_code == 409 and r.json()["code"] == "ORDER_CLOSED"


# ---------------------------------------------------------------- table areas


async def test_table_areas(client, auth):
    before = (await client.get("/settings", headers=auth)).json()["tableAreas"]
    save = lambda areas: client.patch("/settings", headers=auth, json={"tableAreas": areas})  # noqa: E731
    latest = lambda: client.get("/audit", headers=auth, params={"type": "settings.updated", "limit": 1})  # noqa: E731

    # Saved in the order sent, names cleaned; the same table name is fine in two areas, and an area can be empty.
    r = await save([
        {"id": "roof", "name": "  Roof   Top ", "tables": ["2", " 1 ", "VIP  1"]},
        {"id": "inside", "name": "Inside", "tables": ["1"]},
        {"id": "new", "name": "An area with a long name and no tables", "tables": []},
    ])  # fmt: skip
    assert r.status_code == 200, r.text
    saved = r.json()["tableAreas"]
    assert saved == [
        {"id": "roof", "name": "Roof Top", "tables": ["2", "1", "VIP 1"]},
        {"id": "inside", "name": "Inside", "tables": ["1"]},
        {"id": "new", "name": "An area with a long name and no tables", "tables": []},
    ]
    ev = (await latest()).json()["items"][0]
    assert ev["prev"] == "Main Hall: 14 tables, Inside: 12 tables, Outside: 6 tables"
    assert ev["next"] == "Roof Top: 3 tables, Inside: 1 table, An area with a long name and no tables: 0 tables"
    # No change, no event; other settings leave the areas alone.
    await save(saved)
    assert (await client.patch("/settings", headers=auth, json={"dayStartHour": 4})).json()["tableAreas"] == saved
    assert (await latest()).json()["items"][0]["id"] == ev["id"]

    area = lambda name="A", tables=(), id_="a": {"id": id_, "name": name, "tables": list(tables)}  # noqa: E731
    for bad, message in [
        ([], "Keep at least one area"),
        ([area("  ")], "Every area needs a name"),
        ([area("x" * 41)], "An area name can be up to 40 characters"),
        ([area("Hall"), area("hALL ", id_="b")], 'There are two areas called "hALL"'),
        ([area("Hall"), area("Roof")], "Every area needs its own id, up to 40 characters"),
        ([area("Hall", id_="x" * 41)], "Every area needs its own id, up to 40 characters"),
        ([area("Hall", ["Vip", "vIP "])], "Hall vIP is listed twice"),
        ([area("Hall", [" "])], "Every table needs a number or name"),
        ([area("x" * 18, ["10"])],
         f'"{"x" * 18} 10" is too long. The area and table can be up to 20 characters together'),
    ]:
        r = await save(bad)
        assert r.status_code == 422 and r.json()["message"] == message, r.text
    assert (await save([area("x" * 18, ["1"])])).status_code == 200  # exactly 20
    await save(before)

    # Orders: free text, the area is part of the table, and "Table " is only added to a number.
    o = (await client.post("/orders", headers=auth, json={"tableNumber": "Patio 83"})).json()
    oid = o["id"]
    assert o["tableNumber"] == "Patio 83"
    assert (await _trail(client, auth, oid, "order.created"))[0]["details"] == "Patio 83"
    for term in ("patio 83", "table 83", "T83", "table patio 83"):
        found = (await client.get("/orders", headers=auth, params={"search": term})).json()
        assert [x["id"] for x in found] == [oid], term
    await client.patch(f"/orders/{oid}", headers=auth, json={"tableNumber": "84"})
    ev = (await _trail(client, auth, oid, "order.updated"))[0]
    assert (ev["prev"], ev["next"]) == ("Patio 83", "Table 84")
    assert (await client.get("/orders", headers=auth, params={"search": "t83"})).json() == []
    await client.delete(f"/orders/{oid}", headers=auth)


# ---------------------------------------------------------------- deleting menu items, duplicate names


async def test_delete_menu_item(client, auth):
    wrap = await _menu(client, auth, "food", "Falafel Wrap", 600)
    berry = await _menu(client, auth, "shisha", "Cranberry", 0, tier="normal")
    o = (await client.post("/orders", headers=auth, json={"tableNumber": "90"})).json()
    items = f"/orders/{o['id']}/items"
    add_wrap = {"kind": "menu", "menuItemId": wrap["id"], "quantity": 1}
    add_berry = {"kind": "shisha", "flavorIds": [berry["id"]], "quantity": 1}
    await client.post(items, headers=auth, json=add_wrap)
    before = (await client.post(items, headers=auth, json=add_berry)).json()

    for item in (wrap, berry):
        r = await client.delete(f"/menu/items/{item['id']}", headers=auth)
        assert r.status_code == 204 and r.content == b""
        ev = (await client.get("/audit", headers=auth, params={"type": "menu.deleted", "limit": 1})).json()["items"][0]
        assert (ev["entity"], ev["entityId"], ev["entityLabel"]) == ("menu_item", item["id"], item["name"])
    listed = {i["id"] for i in (await client.get("/menu/items", headers=auth)).json()}
    assert not listed & {wrap["id"], berry["id"]}

    for r in (
        await client.delete(f"/menu/items/{wrap['id']}", headers=auth),
        await client.patch(f"/menu/items/{wrap['id']}", headers=auth, json={"available": False}),
        await client.post(items, headers=auth, json=add_wrap),
        await client.delete("/menu/items/itm_missing", headers=auth),
    ):
        assert r.status_code == 404 and r.json()["message"] == "Menu item not found"
    r = await client.post(items, headers=auth, json=add_berry)
    assert r.status_code == 422 and r.json()["message"] == "Choose at least one valid flavor"

    # The running order keeps its lines, and they can still be edited and paid.
    assert (await client.get(f"/orders/{o['id']}", headers=auth)).json() == before
    line = before["items"][0]
    r = await client.patch(f"{items}/{line['id']}", headers=auth, json={"quantity": 3, "unitPrice": 500})
    assert r.status_code == 200 and r.json()["subtotal"] == 1500 + before["items"][1]["lineTotal"]

    # The name can be used again.
    again = await _menu(client, auth, "food", "falafel wrap", 650)
    assert again["id"] != wrap["id"]


async def test_no_duplicate_menu_items(client, auth):
    async def create(category, name, tier=None):
        return await client.post("/menu/items", headers=auth, json={
            "categoryId": category, "name": name, "basePrice": 100, "shishaTier": tier, "available": False,
        })  # fmt: skip

    def taken(r, message):
        assert r.status_code == 409, r.text
        assert r.json() == {"message": message, "code": "MENU_ITEM_EXISTS", "fields": {"name": message}}

    taken(await create("food", "  club   SANDWICH "), '"Club Sandwich" is already on the menu')
    assert (await create("beverage", "Club Sandwich")).status_code == 201  # another category
    first = (await create("shisha", "Guava", "normal")).json()
    premium = (await create("shisha", "Guava", "premium")).json()  # another type
    taken(await create("shisha", "guava", "normal"), '"Guava" is already a Normal flavor')  # unavailable ones count

    patch = lambda id_, body: client.patch(f"/menu/items/{id_}", headers=auth, json=body)  # noqa: E731
    taken(await patch(premium["id"], {"shishaTier": "normal"}), '"Guava" is already a Normal flavor')
    other = (await create("food", "Guava Tart")).json()
    taken(await patch(other["id"], {"name": "club sandwich"}), '"Club Sandwich" is already on the menu')
    taken(await patch(other["id"], {"name": "Club Sandwich", "categoryId": "beverage"}),
          '"Club Sandwich" is already on the menu')
    # An item doesn't clash with itself.
    assert (await patch(first["id"], {"name": "GUAVA", "available": True})).json()["name"] == "GUAVA"

    # Two tills at once: one wins.
    import asyncio

    codes = [r.status_code for r in await asyncio.gather(*(create("food", "Race Cake") for _ in range(4)))]
    assert sorted(codes) == [201, 409, 409, 409]


async def test_upgrade_from_0007(database):
    """Migrations 0008 to 0010 on a database that already has orders and duplicate names."""
    from app.migrate import MIGRATIONS_DIR

    conn = await asyncpg.connect(TEST_DB)
    try:
        tx = conn.transaction()
        await tx.start()
        try:
            await conn.execute("CREATE SCHEMA upgrade; SET LOCAL search_path = upgrade, public")
            files = sorted(MIGRATIONS_DIR.glob("*.sql"))
            for path in files[:7]:
                await conn.execute(path.read_text(encoding="utf-8"))
            await conn.execute("""
                INSERT INTO staff (id, name, initials, username, password_hash) VALUES ('s', 'S', 'S', 'sss', 'x');
                INSERT INTO orders (id, table_number, status, payment_status, business_date, subtotal, total, created_by) VALUES
                    ('run', '1', 'running', 'unpaid', '2026-01-01', 5000, 5000, 's'),
                    ('empty', '2', 'running', 'unpaid', '2026-01-01', 0, 0, 's'),
                    ('done', '3', 'completed', 'paid', '2026-01-01', 7000, 7000, 's'),
                    ('gone', '4', 'cancelled', 'unpaid', '2026-01-01', 900, 900, 's');
                INSERT INTO menu_items (id, category_id, name, base_price, shisha_tier, created_at) VALUES
                    ('a', 'food', 'Fries (2)', 1, NULL, now() + interval '1 s'),
                    ('b', 'food', ' fries ', 1, NULL, now() + interval '2 s'),
                    ('c', 'shisha', 'Mint', 1, 'normal', now()),
                    ('d', 'shisha', 'Mint', 1, 'premium', now()),
                    ('e', 'shisha', 'MINT', 1, 'normal', now() + interval '1 s');
            """)
            for path in files[7:]:
                await conn.execute(path.read_text(encoding="utf-8"))
            rows = await conn.fetch("SELECT id, service_charge, total, service_charge_edited FROM orders")
            assert {r["id"]: tuple(r)[1:] for r in rows} == {
                "run": (200, 5200, False), "empty": (0, 0, False), "done": (0, 7000, False), "gone": (0, 900, False),
            }  # fmt: skip
            names = {r["id"]: r["name"] for r in await conn.fetch("SELECT id, name FROM menu_items WHERE length(id) = 1")}
            assert names == {"a": "Fries (2)", "b": "fries (3)", "c": "Mint", "d": "Mint", "e": "MINT (2)"}
            assert await conn.fetchval("SELECT name FROM menu_items WHERE id = 'itm_fries'") == "Fries"
        finally:
            await tx.rollback()
    finally:
        await conn.close()


# ---------------------------------------------------------------- exports (designed Excel and PDF)


async def test_exports(client, auth):
    import io
    import os
    from pathlib import Path

    from openpyxl import load_workbook

    today = (await client.get("/orders", headers=auth)).json()[0]["businessDate"]
    week = {"from": (date.fromisoformat(today) - timedelta(days=6)).isoformat(), "to": today}
    samples = os.environ.get("EXPORT_SAMPLES_DIR")
    cases = [
        ("summary", week), ("closing", {"businessDate": today}), ("daily-sales", week), ("monthly-revenue", week),
        ("item-sales", week), ("shisha", week), ("payments", week), ("adjustments", week), ("customers", week),
        ("orders", week), ("orders", {"status": "cancelled"}), ("audit", week), ("audit", {"types": "order.created,order.cancelled"}),
    ]  # fmt: skip
    for report, params in cases:
        for fmt in ("pdf", "xlsx"):
            r = await client.get(f"/exports/{report}", headers=auth, params={**params, "format": fmt})
            assert r.status_code == 200, (report, fmt, r.text)
            disposition = r.headers["content-disposition"]
            assert disposition.startswith("attachment;") and f".{fmt}" in disposition and "frosty-terrace_" in disposition
            if fmt == "pdf":
                assert r.headers["content-type"] == "application/pdf" and r.content.startswith(b"%PDF")
            else:
                assert r.headers["content-type"].startswith("application/vnd.openxmlformats")
                wb = load_workbook(io.BytesIO(r.content))
                assert wb.sheetnames and wb.worksheets[0]["B3"].value  # report title
            if samples:
                name = disposition.split('filename="')[1].split('"')[0]
                Path(samples, name).write_bytes(r.content)

    # Excel holds real numbers that match the report endpoint.
    rng = (await client.get("/reports/range", headers=auth, params=week)).json()
    wb = load_workbook(io.BytesIO((await client.get("/exports/daily-sales", headers=auth, params={**week, "format": "xlsx"})).content))
    ws = wb["Daily sales"]
    totals = next(row for row in ws.iter_rows(values_only=True) if row[1] == "Total")
    assert totals[2] == rng["totals"]["orders"] and totals[3] == rng["totals"]["revenue"]
    assert sum(1 for row in ws.iter_rows(values_only=True) if isinstance(row[1], datetime)) == 7

    # Service charges: a card in summary and closing, a column in orders.
    async def cells(report, params):
        r = await client.get(f"/exports/{report}", headers=auth, params={**params, "format": "xlsx"})
        return list(load_workbook(io.BytesIO(r.content)).worksheets[0].iter_rows(values_only=True))

    for report, params in (("summary", week), ("closing", {"businessDate": today})):
        assert any("Service charges" in row for row in await cells(report, params))
    rows = await cells("orders", week)
    header = next(row for row in rows if "Service charge (PKR)" in row)
    listed = (await client.get("/orders", headers=auth, params=week)).json()
    total = next(row for row in rows if row[1] == "Total")
    assert total[header.index("Service charge (PKR)")] == sum(o["serviceCharge"] for o in listed) > 0
    assert total[header.index("Total (PKR)")] == sum(o["total"] for o in listed)

    # Errors.
    r = await client.get("/exports/summary", headers=auth, params={"format": "pdf"})
    assert r.status_code == 422 and r.json()["message"] == "Choose a date range"
    r = await client.get("/exports/closing", headers=auth)
    assert r.status_code == 422 and r.json()["message"] == "Choose a business date"
    assert (await client.get("/exports/nope", headers=auth)).status_code == 422
    assert (await client.get("/exports/summary", params={**week, "format": "pdf"})).status_code == 401
    r = await client.get("/exports/audit", headers=auth, params={"type": "nope"})
    assert r.status_code == 422
