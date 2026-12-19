"""End-to-end checks of the contract in docs/backend-api.md against a real Postgres."""

from datetime import date, timedelta

import pytest

from .conftest import PASSWORD, bearer, login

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
    assert s == {"businessName": "Frosty Terrace", "timezone": "Asia/Karachi", "dayStartHour": 4, "currency": "PKR"}
    r = await client.patch("/settings", headers=auth, json={"dayStartHour": 9})
    assert r.status_code == 422 and r.json()["message"] == "Business day must start between 00:00 and 08:00"
    r = await client.patch("/settings", headers=auth, json={"timezone": "UTC"})
    assert r.status_code == 422
    r = await client.patch("/settings", headers=auth, json={"dayStartHour": 5})
    assert r.json()["dayStartHour"] == 5
    ev = (await client.get("/audit", headers=auth, params={"type": "settings.updated"})).json()["items"][0]
    assert ev["prev"] == "day starts 4:00" and ev["next"] == "day starts 5:00"
    await client.patch("/settings", headers=auth, json={"dayStartHour": 4})


async def _menu(client, auth, category, name, price, available=True):
    r = await client.post("/menu/items", headers=auth,
                          json={"categoryId": category, "name": name, "basePrice": price, "available": available})
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture(scope="module")
def menu_ids():
    return {}


async def test_menu(client, auth, menu_ids):
    cats = (await client.get("/menu/categories", headers=auth)).json()
    assert [c["id"] for c in cats] == ["food", "beverage", "shisha"]
    for key, cat, name, price in [
        ("burger", "food", "Smash Beef Burger", 1250),
        ("tea", "beverage", "Peach Iced Tea", 420),
        ("mint", "shisha", "Mint", 1800),
        ("paan", "shisha", "Paan", 2000),
        ("kiwi", "shisha", "Kiwi", 2200),
    ]:
        menu_ids[key] = (await _menu(client, auth, cat, name, price))["id"]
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

    # Shisha: order-independent, highest flavor price, consolidates at same price.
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
    assert o["total"] == sum(i["lineTotal"] for i in o["items"]) == o["subtotal"]
    # 0*2 + 1100*1 + 2000*2 + 1900*1
    assert o["total"] == 7000

    # Checkout.
    r = await client.post(f"/orders/{oid}/checkout", headers=auth, json={"method": "cash", "amountReceived": 6999})
    assert r.status_code == 422
    r = await client.post(f"/orders/{oid}/checkout", headers=auth, json={"method": "cash", "amountReceived": 8000})
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["status"] == "completed" and o["paymentStatus"] == "paid" and o["completedAt"]
    assert o["payments"][0]["amount"] == 7000 and o["payments"][0]["amountReceived"] == 8000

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
    assert paid["next"] == "7000" and paid["details"] == "Cash, received 8000"
    first_shisha = next(e for e in reversed(trail["items"]) if e["type"] == "item.added" and "Shisha" in e["next"])
    assert first_shisha["next"] == "1 × Shisha: Mint + Paan"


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
    await client.post(f"/orders/{done['id']}/checkout", headers=auth, json={"method": "online", "amountReceived": 420})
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
