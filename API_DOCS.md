# Frosty Terrace POS API: Integration Guide

**Version:** v1 · **For:** frontend integration · **Backend:** FastAPI + Postgres

This is the contract the live backend implements. It follows the frontend's `docs/backend-api.md`. Where they differ, this document is the source of truth; the differences are listed in [section 14](#14-changes-from-docsbackend-apimd).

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
13. [Exports (PDF and Excel)](#13-exports-pdf-and-excel)
14. [Changes from docs/backend-api.md](#14-changes-from-docsbackend-apimd)
15. [Endpoint summary](#15-endpoint-summary)

---

## 1. Connecting

| Environment | `NEXT_PUBLIC_API_URL` |
| --- | --- |
| Local | `http://localhost:8000/api/v1` |
| Production (Render) | `https://<service-name>.onrender.com/api/v1` |

Also set `NEXT_PUBLIC_API_MODE=http`.

- All paths below are relative to the base URL, which already ends in `/api/v1`.
- CORS is open to **any origin**. Allowed methods: `GET, POST, PATCH, DELETE`. Allowed headers: `Authorization`, `Content-Type`, `Idempotency-Key`. Exposed response header: `Content-Disposition` (so the browser can read an export's file name).
- Health check (no auth): `GET /health` returns `{"status": "ok"}`; `HEAD /health` returns 200 with no body (for uptime monitors).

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
| `409` | Conflict with current state (order closed, username or menu item name taken, already paid) |
| `429` | Too many sign-in attempts |
| `500` | Server error. `message` is generic and safe to show |

Codes you may want to branch on: `BAD_CREDENTIALS`, `ACCOUNT_DEACTIVATED`, `RATE_LIMITED`, `UNAUTHORIZED`, `REFRESH_REUSED`, `ORDER_CLOSED`, `ALREADY_PAID`, `EMPTY_ORDER`, `PAYMENT_SHORT`, `ITEM_UNAVAILABLE`, `USERNAME_TAKEN`, `MENU_ITEM_EXISTS`, `SELF_DEACTIVATE`, `VALIDATION`, `NOT_FOUND`.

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
type ShishaTierId = "normal" | "premium";
type OrderStatus = "running" | "completed" | "cancelled";
type PaymentStatus = "unpaid" | "paid";
type PaymentMethod = "cash" | "online";

interface Staff {
  id: string;
  name: string;              // "Areeba Khan"
  initials: string;          // "AK"
  username: string;          // lowercase, /^[a-z0-9._@+-]{3,64}$/ (a plain name or an email address)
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
  tableAreas: TableArea[];   // in display order, see 7
}

interface TableArea {
  id: string;                // made by the frontend, stored as is
  name: string;              // "Main Hall"
  tables: string[];          // ["1", "2", "VIP 1"], in display order
}

interface MenuCategory { id: CategoryId; name: string; active: boolean }

interface ShishaTier {
  id: ShishaTierId;
  name: string;              // "Normal", "Premium"
  price: number;             // integer PKR, > 0: the price of one shisha of this type
  updatedAt: string;
}

interface MenuItem {
  id: string;
  categoryId: CategoryId;
  name: string;
  description: string | null;
  basePrice: number;         // shisha flavors: the current price of their type (read-only)
  shishaTier: ShishaTierId | null;  // shisha flavors: "normal" or "premium"; food and drinks: null
  section: string | null;    // food and drinks: "Pizza", "Desi BBQ", ...; shisha flavors: always null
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
  subtotal: number;          // items only
  serviceCharge: number;     // whole rupees, >= 0
  serviceChargeEdited: boolean;  // true once staff set it; false while it follows the subtotal
  total: number;             // subtotal + serviceCharge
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
  basePrice: number;                   // menu price when added (shisha: the type's price when added)
  unitPrice: number;                   // actual selling price
  quantity: number;
  lineTotal: number;                   // unitPrice * quantity
  notes: string | null;
  flavors: { id: string; flavorId: string; flavorName: string }[] | null;  // shisha only
  comboKey: string | null;             // shisha only
  shishaTier: ShishaTierId | null;     // shisha: the type it was sold as (a snapshot); others: null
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
  entity: "order" | "customer" | "menu_item" | "shisha_tier" | "settings" | "staff";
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

Report types (`Totals` (with `serviceCharges`, see 12), `RankedEntry`, `DashboardData` (with `popular.shisha`, see 12), `RangeReport`, `ClosingReport`, `PriceAdjustment`, `CustomerReport`, `HourBucket` (with `paidOrders`, see 12), `DaySeriesPoint`) are exactly as in the frontend's `src/lib/types.ts`.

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
- `username` is lowercased and must match `/^[a-z0-9._@+-]{3,64}$/`: a plain name (`saad`) or an email address (`saad@frosty.com`). Otherwise **422** `Username needs 3 to 64 lowercase letters, numbers, dots, dashes, or an email address`. A duplicate gives **409** `Username "saad" is already taken`.
- Passwords need at least 8 characters.
- Deactivating your own account gives **409** `You cannot deactivate your own account`.
- Deactivating someone, or resetting their password, signs out all of their sessions immediately.
- `password` in a PATCH body is ignored; use reset-password.

---

## 7. Settings

| Method | Path | Body | Returns |
| --- | --- | --- | --- |
| GET | `/settings` | | `Settings` |
| PATCH | `/settings` | `{ businessName?, dayStartHour?, tableAreas? }` | `Settings` |

- `dayStartHour` must be 0–8, otherwise **422** `Business day must start between 00:00 and 08:00`.
- `timezone` and `currency` are read-only. Sending a different value gives 422.
- A new `dayStartHour` only affects orders created afterwards.

### Table areas

`tableAreas` groups the restaurant's tables: `[{ "id": "inside", "name": "Inside", "tables": ["1", "2"] }]`.

- `PATCH` **replaces the whole list** and keeps the order of areas and tables as sent. Left out or `null`: no change.
- Names are trimmed and inner spaces collapsed. `id` is stored as is.
- An area may have no tables. Names are compared ignoring case, and every area can have a table `1`.
- Rules, all **422** with `fields.tableAreas`:
  - `Keep at least one area`
  - `Every area needs a name`
  - `An area name can be up to 40 characters`
  - `There are two areas called "Inside"`
  - `Every area needs its own id, up to 40 characters`
  - `Every table needs a number or name`
  - `Inside 5 is listed twice`
  - `"Rooftop Terrace VIP 12" is too long. The area and table can be up to 20 characters together` (the limit of `tableNumber`)
- Writes `settings.updated` with `"Main Hall: 14 tables, Inside: 12 tables, Outside: 6 tables"` as `prev` and `next`. When only table names or the order changed, those two read the same and `details` is `"Tables renamed or reordered"`.
- Starting value: Main Hall (`main`, tables 1 to 14), Inside (`inside`, 1 to 12), Outside (`outside`, 1 to 6).
- **Orders don't refer to this list.** Send the area with the table as `tableNumber: "Inside 5"`. It stays free text, is not checked against the areas, and doesn't change when an area is renamed or a table removed.

---

## 8. Menu

| Method | Path | Body | Returns |
| --- | --- | --- | --- |
| GET | `/menu/categories` | | `MenuCategory[]` (food, beverage, shisha) |
| GET | `/menu/items` | | `MenuItem[]`: **all** items, including unavailable ones, by category then name |
| POST | `/menu/items` | `{ categoryId, name, description?, basePrice, shishaTier?, section?, available, imageUrl? }` | **201** `MenuItem` |
| PATCH | `/menu/items/:id` | any subset of the create fields | `MenuItem` |
| DELETE | `/menu/items/:id` | | **204** |
| GET | `/menu/shisha-tiers` | | `ShishaTier[]`: Normal first, then Premium |
| PATCH | `/menu/shisha-tiers/:id` | `{ name?, price? }` | `ShishaTier` |

- `basePrice` > 0 for food and drinks. `imageUrl` must be `http(s)://...`; send `null` to clear it.
- Toggle availability with `{ "available": false }`. To take an item off the menu for good, [delete it](#deleting-an-item).
- A price change affects **new** order lines only.

### Deleting an item

`DELETE /menu/items/:id` works for food, drinks and shisha flavors. No body. Returns **204** with no content.

- The item is gone from `GET /menu/items`. `PATCH`, `DELETE` and adding it to an order give **404** `Menu item not found`. A deleted flavor in `flavorIds` gives **422** `Choose at least one valid flavor`.
- Orders that already have it, and reports, don't change (see below).
- Writes `menu.deleted`. There is no undo, but the name can be used again for a new item.

### No duplicate names

`POST` and `PATCH /menu/items` refuse a name that is already used: **409**, code `MENU_ITEM_EXISTS`, with `fields.name`.

- Names are compared trimmed, with inner spaces collapsed, ignoring case.
- Food and drinks: unique within the category. Shisha flavors: unique within the type, so "Mint" can be both Normal and Premium.
- Unavailable items count; deleted ones don't.
- Messages use the existing item's name: `"Club Sandwich" is already on the menu`, `"Mint" is already a Normal flavor`.
- The database enforces this, so two tills adding the same item at once get one **201** and one **409**.
- When this was added (migration `0010_menu_delete_and_unique_names.sql`), items already sharing a name were numbered: the oldest kept its name and the others became `Fries (2)`, `Fries (3)`.

### Menu changes never rewrite orders

Each order line keeps its own copy of the item as it was when the line was added: `name`, `basePrice`, `unitPrice`, `shishaTier` and the shisha `flavors` names. Totals and payments are stored on the order. So when an item is renamed, repriced, marked unavailable or deleted, or a shisha type's price changes:

- **Completed and paid orders don't change at all.** `GET /orders/:id` returns exactly what was billed, with the old names and old prices. Reports for past days keep the same totals.
- **Cancelled orders** don't change either.
- **Running orders** keep the price each line was added at. Staff can still change the quantity or price of those lines, even if the item is now unavailable or deleted.
- **New lines** use the current menu. An unavailable item can't be added (**422** `<name> is marked unavailable`). Adding an item whose price has changed makes a separate line at the new price instead of merging with the old one.

When a bill is reprinted, use the order's own `items` (not the menu) for names and prices.

### Sections

Food and drinks can be grouped into **sections** ("Pizza", "Burgers and sandwiches", "Shakes"). `section` is free text: staff create a section by typing a new name, and there is no endpoint for sections. Build the list from `GET /menu/items`.

- `GET /menu/items` returns `section` on every item. It's `null` when an item has none.
- `POST` and `PATCH /menu/items` accept `section`. It is trimmed and inner whitespace is collapsed (`"  Thin   crust "` → `"Thin crust"`). Empty after trimming, or `null`, means no section.
- At most 40 characters, otherwise **422** `Section can be up to 40 characters` (`fields.section`).
- Stored as sent, with no case normalisation: `"pizza"` and `"Pizza"` are stored as two different values.
- Shisha flavors never have a section: `section` sent for a flavor is ignored, and moving an item into `shisha` clears it.
- A change writes `menu.updated`: `"section: Pizza"` → `"section: Desserts"` (`"section: none"` when cleared).
- **Existing menu:** every seeded food and drink item (189) is in one of the printed menu's 18 sections: Breakfast, Soups, Starters, Fish, Burgers, Sandwiches, Chinese, Pasta, Desi, Desi BBQ, Rice, Sides, Steaks, Pizza, Drinks, Mocktails, Shakes, Hot drinks. Descriptions are unchanged.
  - Migration `0007_fix_menu_sections.sql` sets these by item id. It replaces the first try (0006), which used the text before the first comma of the description and so gave most items their dish description as a section (`"3 pieces fried fish with cocktail and ta"`).
  - 0007 only changes a section that still holds 0006's value, so a section staff edited in the app is kept. Items added in the app are not touched.

### Shisha: priced by type

Shisha is priced by **type**, not by flavor. There are two fixed types, `normal` ("Normal") and `premium` ("Premium"), each with one price. They are created with the database and cannot be added or deleted. Initial prices: Normal Rs 2,000, Premium Rs 2,400.

- **Flavors** (`categoryId: "shisha"`) must have a `shishaTier`. Missing on create, `null` on update, or a value other than `"normal"`/`"premium"` gives **422** `Choose Normal or Premium for this flavor`. Moving a food or drink item into `shisha` needs one too.
- A flavor's `basePrice` is **ignored** on create and update (send `0`). In responses it is the **current price of its type**, so when Premium's price changes, every Premium flavor's `basePrice` changes with it. The flavor's `updatedAt` does not.
- Food and drinks: `shishaTier` is always `null`, and a value sent is ignored. Moving a flavor to food or drinks clears its type and keeps its last price unless you send `basePrice`.
- The `shisha` category is named "Shisha".

`PATCH /menu/shisha-tiers/:id` with `{ "price": 2100 }` and/or `{ "name": "Premium" }` returns **200** `ShishaTier`:

- A new price affects shishas added **from now on**. Existing order lines keep their price.
- Writes a `menu.updated` audit event (`entity: "shisha_tier"`). No change gives 200 and no event.
- Errors: **404** `Shisha type not found`; **422** `Price must be greater than zero` (not a whole number above 0); **422** `Name is required`.
- **Seeded menu:** the production database starts with the restaurant's printed menu (189 items). Items with several prices are separate items: `Chicken Karahi (Half)` / `(Full)`, `Pepper Steak (Chicken)` / `(Beef)`, `Margherita Pizza (7")` / `(10")` / `(12")`. The printed section is in `description` (for example `"Breakfast"`, `"Desi BBQ, 6 pieces"`), which is useful for search. The **shisha** category starts empty: add flavors via `POST /menu/items` with `categoryId: "shisha"` and a `shishaTier`.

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
| `search` | text | order number (`2186` or `#2186`), customer name, or table (`15`, `table 15`, `t15`). A table with its area is found by `inside 5`, `table 5` and `t5` |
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

The frontend can keep a new order local and send `POST /orders` only together with its first item, so an abandoned order never reaches the server.

### `PATCH /orders/:id`

Set or change the customer, table and service charge of a **running** order, at any time.

```json
{ "tableNumber": "7" }
{ "customerId": "cus_..." }
{ "newCustomerName": "Hira Malik" }
{ "customerId": null }
{ "tableNumber": null }
{ "newCustomerName": "Ali", "tableNumber": null }
{ "serviceCharge": 150 }
{ "serviceCharge": null }
```

Every field is optional, and a field left out keeps its current value. Returns **200** `Order`.

| Field | Meaning |
| --- | --- |
| `customerId` | Link an existing customer. `null` removes the customer from the order. |
| `newCustomerName` | Create a new customer (no duplicate check, the same as `POST /orders`) and link it. Takes precedence over `customerId`. Blank is the same as leaving it out. |
| `tableNumber` | Set the table (trimmed). `null` or `""` removes it. |
| `serviceCharge` | Set the [service charge](#service-charge). `0` removes it, `null` goes back to the usual charge. |

- `customerName` is the customer's current name, the same as on create. Order search (`GET /orders?search=`) follows the new customer and table.
- If nothing actually changed, returns **200** with the order and writes no audit event.
- A customer or table change writes one `order.updated` event (and `customer.created` when `newCustomerName` is used). A new service charge amount writes one `order.service_charge_changed`.
- Errors, checked in this order:
  - **404** `Order not found` (also for a discarded order)
  - **409** `Order #2186 is completed and can no longer change` (code `ORDER_CLOSED`)
  - **422** `Service charge must be a whole number, 0 or more` (also for text such as `"150"`), or `Service charge can be up to 1,000,000`
  - **404** `Selected customer no longer exists` (unknown `customerId`)
  - **422** `Enter a customer name or a table number`: the order would be left with neither. Only checked when a customer or table field is sent. Nothing is changed and no customer is created.

### Service charge

Every order gets a service charge based on its `subtotal` (items only), and `total` = `subtotal` + `serviceCharge`.

| Subtotal | Usual charge |
| --- | --- |
| 0, or no items | 0 |
| 1 to 4,999 | Rs 100 |
| 5,000 to 9,999 | Rs 200 |
| 10,000 and above | Rs 300 |

- It is recalculated on every item change while `serviceChargeEdited` is `false`. These changes write no audit event.
- `PATCH /orders/:id` with a number sets it and `serviceChargeEdited: true`. It then stays the same when items change, even if the number equals the usual charge.
- `{ "serviceCharge": null }` goes back to the table above and sets `serviceChargeEdited: false`.
- Checkout uses the `total` with the charge: `amountReceived` must cover it, and `payments[].amount` includes it.
- Orders completed or cancelled before this was added have `serviceCharge: 0` and the total they were billed.

### `DELETE /orders/:id`

Discard a **running** order with **no items**. No body. Returns **204** with no content.

An order with no items was never really started, so it leaves history instead of staying as cancelled. Use this when staff press **Cancel** on an order whose ticket is empty; use `POST /orders/:id/cancel` when it has items.

- Afterwards the order is not returned by `GET /orders`, `GET /orders/:id` (**404**), or any report (totals, order counts, `runningOrders`, customer visits). Every other call on it gives **404** `Order not found`.
- Lines that were added and then removed don't count: such an order can be discarded.
- Its order number is not reused, so a gap in order numbers is expected.
- Writes an `order.discarded` event. The order's earlier events (`order.created`, `item.added`, `item.removed`, `order.updated`) stay in the audit log.

| Case | Status | `message` | `code` |
| --- | --- | --- | --- |
| Unknown or already discarded | 404 | `Order not found` | `NOT_FOUND` |
| Not running | 409 | `Order #2186 is completed and can no longer change` (or `cancelled`) | `ORDER_CLOSED` |
| Has items | 409 | `Only an order with no items can be discarded. Cancel it instead` | `ORDER_NOT_EMPTY` |

### `POST /orders/:id/items`

```json
{ "kind": "menu", "menuItemId": "itm_chicken_karahi_half", "quantity": 1 }
{ "kind": "menu", "menuItemId": "itm_fries", "quantity": 2, "unitPrice": 450 }
{ "kind": "shisha", "flavorIds": ["itm_mint", "itm_paan"], "quantity": 1 }
{ "kind": "shisha", "flavorIds": ["itm_kiwi", "itm_mango_ice", "itm_peach"], "quantity": 2, "unitPrice": 2200 }
```

Returns **200** `Order`.

- `unitPrice` is optional: menu items default to `basePrice`, shisha to its **type's current price**. `0` is allowed (complimentary).
- A shisha has **1 to 3 flavors** (duplicate ids count once), and they must **all be the same type**.
- Shisha line `basePrice` is the type's price when the line is added, and `shishaTier` is the type (both snapshots). The line `name` is the flavor names A–Z, for example `Mint + Paan`.
- **Consolidation:** the same menu item at the same `unitPrice`, or the same flavor combination (in any order) of the same type at the same `unitPrice`, increases the existing line's quantity. A different price creates a new line, plus an `item.price_changed` event.
- Errors, checked in this order:
  - **409** `Order #2186 is completed and can no longer change`
  - **422** `Choose at least one valid flavor` (no ids, or an id that is not a shisha flavor)
  - **422** `Kiwi is marked unavailable`
  - **422** `A shisha can have up to 3 flavors`
  - **422** `All flavors in one shisha must be the same type: all Normal or all Premium`
  - **422** `Price cannot be negative`
  - **404** `Menu item not found` (menu items)

### `PATCH /orders/:id/items/:lineId`

Send **one** field per call:

```json
{ "quantity": 3 }      // 0 or less removes the line
{ "unitPrice": 1900 }  // >= 0; 0 = complimentary. basePrice is kept
```

Returns `Order`.

### `DELETE /orders/:id/items/:lineId`

Optional body `{ "reason": "Customer changed mind" }`. Returns `Order`.

To **undo** a removal, re-add the item with `POST /orders/:id/items` (same `menuItemId`/`flavorIds`, `quantity` and `unitPrice`). The shisha rules above apply to the re-add.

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

Several tills can edit the same running order. Each change (including `PATCH` and `DELETE /orders/:id`) locks the order, so consolidation and totals are always consistent. Refetch, or use the returned `Order`, after each action.

---

## 11. Audit log

### `GET /audit`

Returns `{ "items": AuditEvent[], "total": number }`, newest first.

| Query | Notes |
| --- | --- |
| `search` | case-insensitive match on label, actor, prev, next, details, type |
| `type` | one event type, or `all` |
| `types` | comma-separated types: `order.created,order.cancelled,order.discarded` |
| `from`, `to` | `YYYY-MM-DD` business dates of the event time |
| `orderId` | events for one order (the Activity tab) |
| `offset`, `limit` | default `0` / `60`; `limit` up to 100000 for exports |

Read-only: there are no write endpoints, and the database rejects edits and deletes.

| Type | `prev` / `next` / `details` |
| --- | --- |
| `order.created` | `details`: `"Hira Malik, Table 7"`. "Table " is added only to a table that starts with a digit and has no spaces; `"Inside 5"` stays `"Hira Malik, Inside 5"` |
| `item.added` | `next`: `"2 × Smash Beef Burger"` / `"1 × Premium shisha: Mint + Paan"` |
| `item.quantity_changed` | `prev`/`next`: quantities; `details`: line name (`"Premium shisha: Mint + Paan"` for shisha) |
| `item.price_changed` | `prev`/`next`: unit prices; `details`: line name |
| `item.removed` | `prev`: `"2 × Name"` (`"2 × Premium shisha: Mint + Paan"`); `details`: reason |
| `payment.recorded` | `next`: amount; `details`: `"Cash, received 6000"` or `"Online"` |
| `order.completed` | |
| `order.cancelled` | `details`: reason |
| `order.updated` | `prev`/`next`: customer and table before and after, in the `order.created` format: `"Hira Malik, Table 7"` → `"Table 9"`; `"None"` when there was neither |
| `order.service_charge_changed` | `prev`/`next`: the amounts, `"200"` → `"0"`. Only for changes through `PATCH`, not automatic ones |
| `order.discarded` | none (`entityId` is the order id, `entityLabel` `"#2186"`) |
| `customer.created` | |
| `customer.updated` | `prev`/`next`: `"name: ..."` |
| `menu.created` | `next`: base price; for a flavor, its type: `"Premium flavor"` |
| `menu.updated` | `prev`/`next`: `"basePrice: 1800"` → `"basePrice: 2000"` (`field: value`, comma-separated). For a shisha type: `entity: "shisha_tier"`, `entityId: "premium"`, `entityLabel: "Premium shisha"`, `"price: 2400"` → `"price: 2600"` |
| `menu.deleted` | none (`entity: "menu_item"`, `entityLabel`: the item name) |
| `settings.updated` | `prev`/`next`: `"day starts 4:00"` → `"day starts 5:00"`, `"name: ..."`, [table areas](#table-areas) |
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
  - `hourly` always has 24 entries (slot 0 is the day start). Each entry is a `HourBucket`:

    ```ts
    interface HourBucket {
      slot: number;        // 0..23 from the day start
      hour: number;        // clock hour, 0..23
      revenue: number;     // totals of completed orders paid in this hour (by completedAt)
      orders: number;      // orders started in this hour (by createdAt), any status
      paidOrders: number;  // completed orders paid in this hour: the ones `revenue` comes from
    }
    ```

    - Money is shown by **when it was paid**: a table that opens at 19:10 and pays Rs 2,000 at 21:30 adds `orders: 1` to the 19:00 entry and `revenue: 2000, paidOrders: 1` to the 21:00 entry.
    - An order paid after its business day ended (created 03:50, paid 04:10) counts in slot **23**.
    - So `sum(hourly[].revenue) == totals.revenue`, `sum(hourly[].paidOrders) == totals.completed` and `sum(hourly[].orders) == totals.orders`.
  - `popular` is the top 6 per list, counting running and completed orders.
  - `popular.shisha` ranks **every shisha by the flavors it was ordered with**, single or mixed (`"Mint"` and `"Mint + Paan"` are separate entries). Lines are grouped by `comboKey`, the same as `items.shisha` in the range and closing reports. `label` is the line name, `quantity` the shishas sold, `sales` the line totals, ordered by quantity then sales.
  - `popular.flavors` (each flavor counted separately) and `popular.combos` (mixed shishas only) are still returned, unchanged.
  - `runningOrders` lists every running order from any day, oldest first.
  - Safe to poll every 60 seconds.
- **Range:**
  - `series` has one point per day, zeros included.
  - `items`, `flavors` and `combos` count completed orders only.
  - `adjustments` lists lines where `unitPrice != basePrice` on non-cancelled orders, newest first.
  - `customers.frequent` is the top 12.
  - The range can't be longer than 10 years, and `from` must be on or before `to`.
- **Closing:** `startsAt` and `endsAt` are the business-day bounds in UTC. `runningOrders` lists running orders with that business date.
- **Service charges** are money collected, so `revenue`, `cash`, `online`, `series`, `hourly` and `averageOrderValue` include them. Item, flavor and category sales leave them out. `totals.serviceCharges` (also in `previous`) is their sum over completed, paid orders, so item sales + `serviceCharges` = `revenue`.
- `averageOrderValue` is rounded to whole rupees. Flavor `sales` split a mixed shisha's line total evenly across its flavors.

---

## 13. Exports (PDF and Excel)

Every report and list can be downloaded as a designed file in the app's style: the Frosty Terrace mark, an ember accent, dark table headers, KPI tiles, charts, totals rows, and "Page x of y" footers. **CSV is gone**; build every export from this endpoint.

### `GET /exports/:report`

Returns the file itself (not JSON), with:

- `Content-Type`: `application/pdf` or `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`
- `Content-Disposition: attachment; filename="frosty-terrace_summary_2026-12-14_to_2026-12-20.pdf"; filename*=UTF-8''...`
- `Cache-Control: no-store`

Errors are the usual JSON (`422`, `401`), so check `res.ok` before reading the body as a blob.

| Query | Values | Default | Notes |
| --- | --- | --- | --- |
| `format` | `pdf`, `xlsx` | `pdf` | |
| `from`, `to` | business dates `YYYY-MM-DD` | | Send both or neither (`422 "Send both from and to, or neither"`). Same limits as `/reports/range`. |
| `businessDate` | `YYYY-MM-DD` | | `closing` only. Falls back to `to`. |
| `status`, `method`, `search` | as `GET /orders` | `all`, `all`, none | `orders` only |
| `search`, `type`, `types`, `orderId` | as `GET /audit` | | `audit` only |

| `:report` | Needs | Contents |
| --- | --- | --- |
| `summary` | `from`, `to` | KPIs compared with the previous period, service charges, daily sales chart and table, top food, drinks and shisha, customers, price adjustments (largest first). In the PDF each list shows its top 25; the Excel file has every row. |
| `closing` | `businessDate` | One business day: day bounds, KPIs with service charges, running-orders warning and list, items, price adjustments |
| `daily-sales` | `from`, `to` | Revenue, orders, cash, online and cash share per day, with a chart |
| `monthly-revenue` | `from`, `to` | The same, grouped by month |
| `item-sales` | `from`, `to` | Cards for total sales, items sold, and one per category that sold anything (Food, Drinks and beverages, Shisha); then every item sold, with quantity, sales and share |
| `shisha` | `from`, `to` | Every shisha by its flavors (single or mixed), plus flavor popularity |
| `payments` | `from`, `to` | Cash and online per day |
| `adjustments` | `from`, `to` | Lines sold at a price different from the menu, with the net |
| `customers` | `from`, `to` | Every registered customer: visits in the period and all time, last visit, customer since |
| `orders` | optional | Order history: opened and closed times, customer or table, status, payment method, items, service charge, total, cancellation reason; the title follows `status`. Without dates: every order matching the filters. |
| `audit` | optional | Audit log with readable labels, who and when |

A range report without dates returns `422 "Choose a date range"`; `closing` without a date returns `422 "Choose a business date"`.

Notes:

- **Excel**: one sheet per section, numbers stored as numbers with currency formats, totals rows, native charts, filters and frozen headers on list sheets, set up to print on A4.
- **PDF**: A4, landscape for wide tables. Cards in a row are all the same height (five cards share one row, nine make three rows of three; otherwise rows of four). Every table cell uses the same 8 pt text and line height, so all columns of a row sit on one baseline. The table header repeats on every page. Long lists stop at 2,000 rows with a note; the Excel file always has every row.
- Dates and times use the business time zone and business dates, the same as `/reports`.
- The PDF uses the standard Helvetica font, so characters outside Western European scripts (for example Urdu names) print as `?`. Excel keeps them.
- Files are built in memory on each request; nothing is stored or linked publicly. Example timings on 10,000 orders: summary PDF about 0.5 s, 5-day order history PDF about 3 s.

Frontend usage (as built in the app):

```ts
const res = await fetch(`${BASE}/exports/summary?format=pdf&from=2026-12-14&to=2026-12-20`, {
  headers: { Authorization: `Bearer ${token}` },
});
if (!res.ok) throw await toError(res);
const blob = await res.blob();
const name = /filename\*=UTF-8''([^;]+)/.exec(res.headers.get("Content-Disposition") ?? "")?.[1];
// Share the file itself (WhatsApp is in the share sheet), or download it:
const file = new File([blob], decodeURIComponent(name!), { type: blob.type });
if (navigator.canShare?.({ files: [file] })) await navigator.share({ files: [file], text: "Frosty Terrace: Sales summary" });
```

---

## 14. Changes from docs/backend-api.md

| Topic | Before | Now | Action in the frontend |
| --- | --- | --- | --- |
| Session | one token, 12 h (30 days with remember) | access 3 days + refresh 30 days, rotating | Store `refreshToken`; implement [the refresh flow](#recommended-client-flow). Without it, users sign in again every 3 days. |
| Login response | `token, expiresAt, user` | adds `tokenType, refreshToken, refreshExpiresAt` | Save the new fields |
| New endpoint | none | `POST /auth/refresh` | Treat it like `/auth/login`: never trigger the session-expired handler on a 401 from it |
| Optional fields | omitted or null | always `null` | None if you use `?.` / `??` |
| `/orders` paging | none | optional `limit` / `offset` | Optional |
| Idempotency | proposed | `Idempotency-Key` supported | Recommended for create, add item, checkout |
| Menu | demo data | real menu, multi-price items split | Item names include the variant in brackets |
| Health | none | `GET /health` (also `HEAD`) | Optional (uptime checks) |
| Shisha pricing | per flavor, mixed shisha at the highest flavor price | per type (Normal / Premium); 1 to 3 flavors of one type; `unitPrice` optional | Use `/menu/shisha-tiers`, `MenuItem.shishaTier`, `OrderItem.shishaTier` |
| Usernames | `/^[a-z0-9._-]{3,32}$/` | `/^[a-z0-9._@+-]{3,64}$/` (email addresses allowed) | Relax the staff form's check |
| Order customer and table | set only on create | `PATCH /orders/:id` changes them on a running order | Use it from the order page |
| Empty orders | cancel keeps them in history | `DELETE /orders/:id` discards a running order with no items (204) | Use it for **Cancel** on an empty ticket |
| Audit types | | adds `order.updated`, `order.discarded` | Add labels for them in the activity views |
| Menu sections | printed section inside `description` | `MenuItem.section` (food and drinks; `null` for flavors), accepted on create and update. Seeded items use the printed menu's 18 sections (migration 0007, request 4) | Read `section`; drop the description fallback |
| Dashboard hourly | `revenue` by the hour the order was created | `revenue` by the hour it was **paid**; adds `paidOrders` | Show the "from N paid orders" line and the "by when it was paid" subtitle |
| Dashboard shisha | `popular.flavors` / `popular.combos` | adds `popular.shisha`: every shisha by its flavors, single or mixed | Read `popular.shisha`; drop the `flavors` fallback |
| Service charge | `total` = `subtotal` | `Order.serviceCharge`, `serviceChargeEdited`; `total` includes the charge; `PATCH /orders/:id` accepts `serviceCharge`; `Totals.serviceCharges` | Show it on the bill; take payment for `total` |
| Table areas | none | `Settings.tableAreas`, saved with `PATCH /settings`; orders carry `"Inside 5"` | Read it instead of the built-in list |
| Deleting menu items | mark unavailable only | `DELETE /menu/items/:id` (204) | Use it for **Delete** |
| Duplicate menu items | allowed | **409** `MENU_ITEM_EXISTS` with `fields.name` | Show the message on the name field |
| Audit types | | adds `order.service_charge_changed`, `menu.deleted` | Add labels for them |
| Exports | CSV / XLSX built in the browser | `GET /exports/:report?format=pdf\|xlsx`: designed files from the server; `Content-Disposition` exposed via CORS | Download or share the returned file; remove CSV |

---

## 15. Endpoint summary

| Method | Path | Auth | Returns |
| --- | --- | --- | --- |
| GET, HEAD | `/health` | public | `{status}` |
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
| DELETE | `/menu/items/:id` | yes | 204 |
| GET | `/menu/shisha-tiers` | yes | `ShishaTier[]` |
| PATCH | `/menu/shisha-tiers/:id` | yes | `ShishaTier` |
| GET | `/customers` | yes | `Customer[]` |
| POST | `/customers` | yes | 201 `Customer` |
| PATCH | `/customers/:id` | yes | `Customer` |
| GET | `/orders` | yes | `Order[]` |
| GET | `/orders/:id` | yes | `Order` |
| POST | `/orders` | yes | 201 `Order` |
| PATCH | `/orders/:id` | yes | `Order` |
| DELETE | `/orders/:id` | yes | 204 |
| POST | `/orders/:id/items` | yes | `Order` |
| PATCH | `/orders/:id/items/:lineId` | yes | `Order` |
| DELETE | `/orders/:id/items/:lineId` | yes | `Order` |
| POST | `/orders/:id/checkout` | yes | `Order` |
| POST | `/orders/:id/cancel` | yes | `Order` |
| GET | `/audit` | yes | `{items, total}` |
| GET | `/reports/dashboard` | yes | `DashboardData` |
| GET | `/reports/range` | yes | `RangeReport` |
| GET | `/reports/closing` | yes | `ClosingReport` |
| GET | `/exports/:report` | yes | PDF or Excel file |
