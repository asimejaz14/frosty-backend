# Frosty Terrace POS API: Integration Guide

**Version:** v1 · **For:** frontend integration · **Backend:** FastAPI + Postgres

This is the contract the live backend implements. It follows the frontend's `docs/backend-api.md`. Where they differ, this document is the source of truth; the differences are listed in [section 13](#13-changes-from-docsbackend-apimd).

Interactive reference (try requests in the browser): `{BASE_URL}/docs`

---

## Contents

1. [Connecting](#1-connecting)
2. [Conventions](#2-conventions)
3. [Authentication and tokens](#3-authentication-and-tokens)
4. [Data types](#4-data-types)
5. [Auth endpoints](#5-auth-endpoints)
6. [Staff](#6-staff)
7. [Settings](#7-settings)
8. [Menu](#8-menu)
9. [Customers](#9-customers)
10. [Orders](#10-orders)
11. [Audit log](#11-audit-log)
12. [Reports](#12-reports)
13. [Changes from docs/backend-api.md](#13-changes-from-docsbackend-apimd)
14. [Endpoint summary](#14-endpoint-summary)

---

## 1. Connecting

| Environment | `NEXT_PUBLIC_API_URL` |
| --- | --- |
| Local | `http://localhost:8000/api/v1` |
| Production (Render) | `https://<service-name>.onrender.com/api/v1` |

Also set `NEXT_PUBLIC_API_MODE=http`.

- All paths below are relative to the base URL, which already ends in `/api/v1`.
- CORS is open to **any origin**. Allowed methods: `GET, POST, PATCH, DELETE`. Allowed headers: `Authorization`, `Content-Type`, `Idempotency-Key`.
- Health check (no auth): `GET /health` returns `{"status": "ok"}`.

> **Render free plan:** the service sleeps after about 15 minutes idle, and the first request after that can take 30–60 seconds. Paid plans stay awake.

---

## 2. Conventions

| Kind | Format | Example |
| --- | --- | --- |
| Body | JSON, `Content-Type: application/json` | |
| Field names | camelCase | `paymentStatus` |
| IDs | opaque strings with a prefix; never parse them | `"ord_01ma7nm3fyrne4240www38b5qv"` |
| Money | integer PKR, no decimals | `2400` |
| Timestamps | ISO 8601 UTC | `"2026-12-19T16:43:10.000Z"` |
| Business date | `YYYY-MM-DD` | `"2026-12-19"` |

**Optional fields are returned as `null`** (never omitted). Treat `null` as "not set".

### Errors

Every non-2xx response has this body:

```json
{ "message": "Amount received is less than the order total. Split payments are not supported", "code": "PAYMENT_SHORT" }
```

- `message` is written for staff: show it as-is in a toast or inline.
- `code` is a stable machine code, for logging or special handling.
- `fields` appears on validation errors: `{ "fields": { "username": "Username needs 3 to 32 ..." } }`.

| Status | Meaning |
| --- | --- |
| `400` / `422` | Validation failed |
| `401` | Missing, expired or revoked token (see [3](#3-authentication-and-tokens)) |
| `403` | Account deactivated (sign-in only) |
| `404` | Record not found |
| `409` | Conflict with current state (order closed, username taken, already paid) |
| `429` | Too many sign-in attempts |
| `500` | Server error. `message` is generic and safe to show |

Codes you may want to branch on: `BAD_CREDENTIALS`, `ACCOUNT_DEACTIVATED`, `RATE_LIMITED`, `UNAUTHORIZED`, `REFRESH_REUSED`, `ORDER_CLOSED`, `ALREADY_PAID`, `EMPTY_ORDER`, `PAYMENT_SHORT`, `ITEM_UNAVAILABLE`, `USERNAME_TAKEN`, `SELF_DEACTIVATE`, `VALIDATION`, `NOT_FOUND`.

### Audit attribution

Every write is attributed to the signed-in user, taken from the token. **Never send an actor or staff ID** in a body.

---

## 3. Authentication and tokens

There are two JWTs:

| Token | Lifetime | Use |
| --- | --- | --- |
| Access token (`token`) | **3 days** | `Authorization: Bearer <token>` on every request |
| Refresh token (`refreshToken`) | **30 days** from sign-in | Only for `POST /auth/refresh` |

The frontend does not need to decode either token. Use `expiresAt` and `refreshExpiresAt` from the response.

### Recommended client flow

1. **Sign in** with `POST /auth/login`. Store `token`, `expiresAt`, `refreshToken` and `refreshExpiresAt`: in `localStorage` when "remember" is on, otherwise in `sessionStorage`.
2. **Send** `Authorization: Bearer <token>` on every call.
3. **On a 401** from any endpoint other than `/auth/login` and `/auth/refresh`:
   - call `POST /auth/refresh` with the stored `refreshToken`;
   - on success, store the new pair and **retry the original request once**;
   - on failure (401), clear the tokens and show the sign-in screen.
4. **Single-flight:** if several requests get a 401 at the same time, run **one** refresh and let the others wait for it.
5. **Always store the new refresh token.** Each refresh *rotates* it, and the old one stops working.

```ts
// Sketch for http-adapter.ts
let refreshing: Promise<boolean> | null = null;

async function refreshTokens(): Promise<boolean> {
  refreshing ??= (async () => {
    const rt = getRefreshToken();
    if (!rt) return false;
    const res = await fetch(BASE + "/auth/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refreshToken: rt }),
    });
    if (!res.ok) return false;
    saveSession(await res.json()); // token, expiresAt, refreshToken, refreshExpiresAt
    return true;
  })().finally(() => (refreshing = null));
  return refreshing;
}
// In request(): if (res.status === 401 && !isAuthPath && (await refreshTokens())) retry once.
```

### Security behaviour you'll observe

- **Logout, password reset and deactivation end sessions immediately.** The next request with that session's tokens gets a 401, even though the JWT has not expired.
- **Refresh token reuse:** sending a refresh token that was already rotated more than 30 seconds earlier is treated as theft. The whole session is revoked (`401`, `code: "REFRESH_REUSED"`) and the user must sign in again. Two tabs refreshing within 30 seconds of each other is fine.
- **Lockout:** 5 failed sign-ins for one username lock it for 5 minutes (`429`). There is also a per-IP limit.
- Refreshing never extends a session past 30 days from sign-in.

---

## 4. Data types

```ts
type CategoryId = "food" | "beverage" | "shisha";
type OrderStatus = "running" | "completed" | "cancelled";
type PaymentStatus = "unpaid" | "paid";
type PaymentMethod = "cash" | "online";

interface Staff {
  id: string;
  name: string;              // "Areeba Khan"
  initials: string;          // "AK"
  username: string;          // lowercase, /^[a-z0-9._-]{3,32}$/
  active: boolean;
  createdAt: string;
  lastSignInAt: string | null;
}

interface AuthSession {
  token: string;             // access token
  expiresAt: string;         // access token expiry (3 days)
  tokenType: "Bearer";
  refreshToken: string;
  refreshExpiresAt: string;  // end of the session (30 days after sign-in)
  user: Staff;
}

interface Settings {
  businessName: string;
  timezone: string;          // "Asia/Karachi" (read-only)
  dayStartHour: number;      // 0..8
  currency: "PKR";           // read-only
}

interface MenuCategory { id: CategoryId; name: string; active: boolean }

interface MenuItem {
  id: string;
  categoryId: CategoryId;
  name: string;
  description: string | null;
  basePrice: number;
  available: boolean;
  imageUrl: string | null;
  createdAt: string;
  updatedAt: string;
}

interface Customer {
  id: string;
  name: string;
  createdAt: string;
  updatedAt: string;
  visits: number;            // completed orders, all time
  lastVisitAt: string | null;
}

interface Order {
  id: string;
  number: number;            // human order number, starts at 1001
  customerId: string | null;
  customerName: string | null;
  tableNumber: string | null;
  status: OrderStatus;
  paymentStatus: PaymentStatus;
  businessDate: string;      // YYYY-MM-DD, set at creation, never changes
  items: OrderItem[];        // oldest first
  payments: Payment[];       // 0 or 1
  subtotal: number;
  total: number;             // = subtotal
  createdAt: string;
  updatedAt: string;
  completedAt: string | null;
  cancelledAt: string | null;
  cancellationReason: string | null;
  createdBy: string;         // staff id
}

interface OrderItem {
  id: string;
  orderId: string;
  kind: "menu" | "shisha";
  category: CategoryId;
  menuItemId: string | null;           // kind "menu"
  name: string;                        // snapshot; shisha: "Mint + Paan"
  basePrice: number;                   // menu price when added (shisha: highest flavor price)
  unitPrice: number;                   // actual selling price
  quantity: number;
  lineTotal: number;                   // unitPrice * quantity
  notes: string | null;
  flavors: { id: string; flavorId: string; flavorName: string }[] | null;  // shisha only
  comboKey: string | null;             // shisha only
  addedAt: string;
}

interface Payment {
  id: string;
  orderId: string;
  amount: number;            // = order total
  amountReceived: number;    // change = amountReceived - amount
  method: PaymentMethod;
  status: "received";
  paidAt: string;
  actorId: string;
}

interface AuditEvent {
  id: string;                // "evt_123"
  type: AuditEventType;      // see 11
  entity: "order" | "customer" | "menu_item" | "settings" | "staff";
  entityId: string;
  entityLabel: string;       // "#1042", a customer or staff name
  actorId: string;
  actorName: string;         // snapshot at the time
  at: string;
  prev: string | null;
  next: string | null;
  details: string | null;
}
```

Report types (`Totals`, `RankedEntry`, `DashboardData`, `RangeReport`, `ClosingReport`, `PriceAdjustment`, `CustomerReport`, `HourBucket`, `DaySeriesPoint`) are exactly as in the frontend's `src/lib/types.ts`.

---

## 5. Auth endpoints

### `POST /auth/login` (public)

```json
{ "username": "areeba", "password": "••••••••", "remember": false }
```

**200** returns an `AuthSession`:

```json
{
  "token": "eyJhbGciOi...",
  "expiresAt": "2026-12-22T17:00:00.000Z",
  "tokenType": "Bearer",
  "refreshToken": "eyJhbGciOi...",
  "refreshExpiresAt": "2027-01-18T17:00:00.000Z",
  "user": { "id": "stf_...", "name": "Areeba Khan", "initials": "AK", "username": "areeba", "active": true, "createdAt": "...", "lastSignInAt": "..." }
}
```

| Case | Status | `message` |
| --- | --- | --- |
| Wrong username **or** password | 401 | `Username or password is incorrect` |
| Deactivated | 403 | `This account is deactivated. Ask a colleague to reactivate it.` |
| Locked out | 429 | `Too many attempts. Try again in 5 minutes.` |

`username` is case-insensitive. `remember` only affects where the frontend stores tokens; it is recorded in the audit log.

### `POST /auth/refresh` (public)

```json
{ "refreshToken": "eyJhbGciOi..." }
```

**200** returns a new `AuthSession` (new `token` **and** new `refreshToken`). **401** means the user must sign in again.

### `POST /auth/logout`

No body. Returns **204** and revokes this session. Clear tokens client-side even if the call fails.

### `GET /auth/me`

**200** returns `Staff`. Call it on app load to restore the session.

### `POST /auth/change-password`

```json
{ "currentPassword": "••••••••", "newPassword": "••••••••" }
```

Returns **204**. Errors (422):
- `Current password is incorrect`
- `Password must be at least 8 characters`
- `Choose a password different from the current one`

Other sessions of this user stay signed in.

---

## 6. Staff

Single role: any signed-in user can manage accounts.

| Method | Path | Body | Returns |
| --- | --- | --- | --- |
| GET | `/staff` | | `Staff[]`: active first, then by name |
| POST | `/staff` | `{ name, username, password }` | **201** `Staff` |
| PATCH | `/staff/:id` | any of `{ name, username, active }` | `Staff` |
| POST | `/staff/:id/reset-password` | `{ password }` | **204** |

- Names are trimmed and their whitespace collapsed. `initials` come from the first two words.
- `username` is lowercased and must match `/^[a-z0-9._-]{3,32}$/`. A duplicate gives **409** `Username "saad" is already taken`.
- Passwords need at least 8 characters.
- Deactivating your own account gives **409** `You cannot deactivate your own account`.
- Deactivating someone, or resetting their password, signs out all of their sessions immediately.
- `password` in a PATCH body is ignored; use reset-password.

---

## 7. Settings

| Method | Path | Body | Returns |
| --- | --- | --- | --- |
| GET | `/settings` | | `Settings` |
| PATCH | `/settings` | `{ businessName?, dayStartHour? }` | `Settings` |

- `dayStartHour` must be 0–8, otherwise **422** `Business day must start between 00:00 and 08:00`.
- `timezone` and `currency` are read-only. Sending a different value gives 422.
- A new `dayStartHour` only affects orders created afterwards.

---

## 8. Menu

| Method | Path | Body | Returns |
| --- | --- | --- | --- |
| GET | `/menu/categories` | | `MenuCategory[]` (food, beverage, shisha) |
| GET | `/menu/items` | | `MenuItem[]`: **all** items, including unavailable ones, by category then name |
| POST | `/menu/items` | `{ categoryId, name, description?, basePrice, available, imageUrl? }` | **201** `MenuItem` |
| PATCH | `/menu/items/:id` | any subset of the create fields | `MenuItem` |

- `basePrice` > 0. `imageUrl` must be `http(s)://...`; send `null` to clear it.
- Toggle availability with `{ "available": false }`. Items are never deleted.
- A price change affects **new** order lines only.
- **Seeded menu:** the production database starts with the restaurant's printed menu (189 items). Items with several prices are separate items: `Chicken Karahi (Half)` / `(Full)`, `Pepper Steak (Chicken)` / `(Beef)`, `Margherita Pizza (7")` / `(10")` / `(12")`. The printed section is in `description` (for example `"Breakfast"`, `"Desi BBQ, 6 pieces"`), which is useful for search. The **shisha** category starts empty: add flavors via `POST /menu/items` with `categoryId: "shisha"`.

---

## 9. Customers

| Method | Path | Body | Returns |
| --- | --- | --- | --- |
| GET | `/customers?search=ali` | | `Customer[]`, most visits first, then name |
| POST | `/customers` | `{ name }` | **201** `Customer` |
| PATCH | `/customers/:id` | `{ name }` | `Customer` |

- `search` is a case-insensitive substring match on name; empty returns all. It is fast enough to call on every keystroke (debounce about 200 ms).
- **Names are not unique and are never merged.** "Ali Raza" twice means two customers.
- Renaming updates `customerName` on that customer's **running** orders only.

---

## 10. Orders

Every order mutation returns the **full updated `Order`**, so replace your cached copy with it.

### `GET /orders`

| Query | Values | Notes |
| --- | --- | --- |
| `status` | `running`, `completed`, `cancelled`, `all` | default `all` |
| `from`, `to` | `YYYY-MM-DD` | inclusive, by `businessDate` |
| `method` | `cash`, `online`, `all` | payment method |
| `search` | text | order number (`2186` or `#2186`), customer name, or table (`15`, `table 15`, `t15`) |
| `limit`, `offset` | integers | optional paging; omit for all |

Returns `Order[]`, newest first.

### `GET /orders/:id`

Returns `Order`, or **404** `Order not found`.

### `POST /orders`

```json
{ "customerId": "cus_..." }
{ "newCustomerName": "Hira Malik", "tableNumber": "7" }
{ "tableNumber": "15" }
```

Returns **201** `Order` (`running`, `unpaid`, no items).

- Needs a customer (`customerId` or `newCustomerName`) or a `tableNumber`, otherwise **422** `Enter a customer name or a table number`.
- `newCustomerName` always creates a new customer (no duplicate check, by design).
- An unknown `customerId` gives **404** `Selected customer no longer exists`.

### `POST /orders/:id/items`

```json
{ "kind": "menu", "menuItemId": "itm_chicken_karahi_half", "quantity": 1 }
{ "kind": "menu", "menuItemId": "itm_fries", "quantity": 2, "unitPrice": 450 }
{ "kind": "shisha", "flavorIds": ["itm_mint", "itm_paan"], "quantity": 1, "unitPrice": 2000 }
```

Returns **200** `Order`.

- `unitPrice` is optional for menu items (defaults to `basePrice`) and **required** for shisha.
- **Consolidation:** the same menu item at the same `unitPrice`, or the same flavor combination (in any order) at the same `unitPrice`, increases the existing line's quantity. A different price creates a new line.
- Shisha `basePrice` is the **highest** flavor price (not the sum). The line `name` is the flavor names A–Z, for example `Mint + Paan`.
- Errors:
  - **409** `Order #2186 is completed and can no longer change`
  - **422** `Kiwi is marked unavailable`
  - **422** `Choose at least one valid flavor`
  - **404** `Menu item not found`

### `PATCH /orders/:id/items/:lineId`

Send **one** field per call:

```json
{ "quantity": 3 }      // 0 or less removes the line
{ "unitPrice": 1900 }  // >= 0; 0 = complimentary. basePrice is kept
```

Returns `Order`.

### `DELETE /orders/:id/items/:lineId`

Optional body `{ "reason": "Customer changed mind" }`. Returns `Order`.

To **undo** a removal, re-add the item with `POST /orders/:id/items` (same `menuItemId`/`flavorIds`, `quantity` and `unitPrice`).

### `POST /orders/:id/checkout`

```json
{ "method": "cash", "amountReceived": 6000 }
{ "method": "online", "amountReceived": 5180 }
```

Returns `Order` with `status: "completed"`, `paymentStatus: "paid"`, `completedAt` set and one `payments` entry. For online payments, send `amountReceived` equal to `total`.

| Case | Status | `message` |
| --- | --- | --- |
| No items | 422 | `Add at least one item before completing the order` |
| Short | 422 | `Amount received is less than the order total. Split payments are not supported` |
| Already paid | 409 | `Payment already recorded` |
| Not running | 409 | `Order #N is cancelled and can no longer change` |

### `POST /orders/:id/cancel`

Body `{ "reason": "Customer left" }` (the reason is optional). Returns `Order` with `status: "cancelled"`.

Paid orders give **409** `Paid orders cannot be cancelled`.

### Preventing double submits (recommended)

`POST /orders`, `POST /orders/:id/items` and `POST /orders/:id/checkout` accept an `Idempotency-Key` header.

- Generate a key once per user action, for example with `crypto.randomUUID()`, and reuse it if you retry that action.
- A repeat with the same key returns the original response instead of creating a second order or line.
- Keys are kept for 24 hours.

```http
POST /orders/ord_.../checkout
Idempotency-Key: 6f1c2a9e-...
```

### Concurrency

Several tills can edit the same running order. Each change locks the order, so consolidation and totals are always consistent. Refetch, or use the returned `Order`, after each action.

---

## 11. Audit log

### `GET /audit`

Returns `{ "items": AuditEvent[], "total": number }`, newest first.

| Query | Notes |
| --- | --- |
| `search` | case-insensitive match on label, actor, prev, next, details, type |
| `type` | one event type, or `all` |
| `types` | comma-separated types: `order.created,order.cancelled` |
| `from`, `to` | `YYYY-MM-DD` business dates of the event time |
| `orderId` | events for one order (the Activity tab) |
| `offset`, `limit` | default `0` / `60`; `limit` up to 100000 for exports |

Read-only: there are no write endpoints, and the database rejects edits and deletes.

| Type | `prev` / `next` / `details` |
| --- | --- |
| `order.created` | `details`: `"Hira Malik, Table 7"` |
| `item.added` | `next`: `"2 × Smash Beef Burger"` / `"1 × Shisha: Mint + Paan"` |
| `item.quantity_changed` | `prev`/`next`: quantities; `details`: line name |
| `item.price_changed` | `prev`/`next`: unit prices; `details`: line name |
| `item.removed` | `prev`: `"2 × Name"`; `details`: reason |
| `payment.recorded` | `next`: amount; `details`: `"Cash, received 6000"` or `"Online"` |
| `order.completed` | |
| `order.cancelled` | `details`: reason |
| `customer.created` | |
| `customer.updated` | `prev`/`next`: `"name: ..."` |
| `menu.created` | `next`: base price |
| `menu.updated` | `prev`/`next`: `"basePrice: 1800"` → `"basePrice: 2000"` (`field: value`, comma-separated) |
| `settings.updated` | `prev`/`next`: `"day starts 4:00"` → `"day starts 5:00"`, `"name: ..."` |
| `auth.signed_in` | `details`: `"Remembered device"` when applicable |
| `auth.signed_out`, `auth.password_changed`, `staff.password_reset` | |
| `staff.created` | `next`: username |
| `staff.updated` | `details`: `"name: Saad Qureshi to Saad Q.; deactivated"` |

---

## 12. Reports

All reports use **business dates** (the day starts at 04:00 Asia/Karachi by default). Revenue counts **completed and paid** orders only.

| Method | Path | Returns |
| --- | --- | --- |
| GET | `/reports/dashboard?businessDate=2026-12-19` | `DashboardData` |
| GET | `/reports/range?from=2026-12-14&to=2026-12-19` | `RangeReport` |
| GET | `/reports/closing?businessDate=2026-12-19` | `ClosingReport` |

- **Dashboard:**
  - `previous` is yesterday *up to the same time of day* when `businessDate` is today, otherwise the full previous day.
  - `hourly` always has 24 entries (slot 0 is the day start).
  - `popular` is the top 6 per list, counting running and completed orders.
  - `runningOrders` lists every running order from any day, oldest first.
  - Safe to poll every 60 seconds.
- **Range:**
  - `series` has one point per day, zeros included.
  - `items`, `flavors` and `combos` count completed orders only.
  - `adjustments` lists lines where `unitPrice != basePrice` on non-cancelled orders, newest first.
  - `customers.frequent` is the top 12.
  - The range can't be longer than 10 years, and `from` must be on or before `to`.
- **Closing:** `startsAt` and `endsAt` are the business-day bounds in UTC. `runningOrders` lists running orders with that business date.
- `averageOrderValue` is rounded to whole rupees. Flavor `sales` split a mixed shisha's line total evenly across its flavors.

---

## 13. Changes from docs/backend-api.md

| Topic | Before | Now | Action in the frontend |
| --- | --- | --- | --- |
| Session | one token, 12 h (30 days with remember) | access 3 days + refresh 30 days, rotating | Store `refreshToken`; implement [the refresh flow](#recommended-client-flow). Without it, users sign in again every 3 days. |
| Login response | `token, expiresAt, user` | adds `tokenType, refreshToken, refreshExpiresAt` | Save the new fields |
| New endpoint | none | `POST /auth/refresh` | Treat it like `/auth/login`: never trigger the session-expired handler on a 401 from it |
| Optional fields | omitted or null | always `null` | None if you use `?.` / `??` |
| `/orders` paging | none | optional `limit` / `offset` | Optional |
| Idempotency | proposed | `Idempotency-Key` supported | Recommended for create, add item, checkout |
| Menu | demo data | real menu, multi-price items split | Item names include the variant in brackets |
| Health | none | `GET /health` | Optional (uptime checks) |

---

## 14. Endpoint summary

| Method | Path | Auth | Returns |
| --- | --- | --- | --- |
| GET | `/health` | public | `{status}` |
| POST | `/auth/login` | public | `AuthSession` |
| POST | `/auth/refresh` | public | `AuthSession` |
| POST | `/auth/logout` | yes | 204 |
| GET | `/auth/me` | yes | `Staff` |
| POST | `/auth/change-password` | yes | 204 |
| GET | `/staff` | yes | `Staff[]` |
| POST | `/staff` | yes | 201 `Staff` |
| PATCH | `/staff/:id` | yes | `Staff` |
| POST | `/staff/:id/reset-password` | yes | 204 |
| GET | `/settings` | yes | `Settings` |
| PATCH | `/settings` | yes | `Settings` |
| GET | `/menu/categories` | yes | `MenuCategory[]` |
| GET | `/menu/items` | yes | `MenuItem[]` |
| POST | `/menu/items` | yes | 201 `MenuItem` |
| PATCH | `/menu/items/:id` | yes | `MenuItem` |
| GET | `/customers` | yes | `Customer[]` |
| POST | `/customers` | yes | 201 `Customer` |
| PATCH | `/customers/:id` | yes | `Customer` |
| GET | `/orders` | yes | `Order[]` |
| GET | `/orders/:id` | yes | `Order` |
| POST | `/orders` | yes | 201 `Order` |
| POST | `/orders/:id/items` | yes | `Order` |
| PATCH | `/orders/:id/items/:lineId` | yes | `Order` |
| DELETE | `/orders/:id/items/:lineId` | yes | `Order` |
| POST | `/orders/:id/checkout` | yes | `Order` |
| POST | `/orders/:id/cancel` | yes | `Order` |
| GET | `/audit` | yes | `{items, total}` |
| GET | `/reports/dashboard` | yes | `DashboardData` |
| GET | `/reports/range` | yes | `RangeReport` |
| GET | `/reports/closing` | yes | `ClosingReport` |
