# Checkout and rewards service: low-level design

> **Status: approved (2026-12-07).** The business rules here are the ones the service implements. `DECISIONS.md` records them, with the reasons, under "Ambiguities and chosen semantics" and the decision entries.

Postgres enforces every rule that matters. Each checkout is one transaction that locks the cart, then its products in id order, then the coupon. Retries, races and failures therefore end in exactly one order or none, and a failed checkout leaves stock and coupons untouched.

| Layer | Choice |
|---|---|
| Web | FastAPI with sync (`def`) endpoints, so requests run on a thread pool and truly overlap |
| Database | Postgres 17: row locks, guarded updates, unique and check constraints |
| DB access | SQLAlchemy 2.0 typed ORM + psycopg3, Alembic for migrations, seed script on start |
| Money | Integer cents; discount rounded down, computed once per order |
| Tests | pytest + httpx against real Postgres; race tests release threads together |

## 1. Modules

Routers only translate HTTP. Each service call owns one transaction and raises coded errors; `main.py` turns them into one JSON shape.

```mermaid
graph LR
  shopper(["Shopper client"])
  admin(["Admin client"])

  subgraph api["HTTP layer - app/api"]
    shop["shop.py<br/>/products /carts /orders"]
    adm["admin.py<br/>/admin/*"]
  end

  subgraph svc["Service layer - app/services - one DB transaction per call"]
    catalog["catalog.py<br/>list products, change price or stock"]
    carts["carts.py<br/>create, view, set item, remove item"]
    checkout["checkout.py<br/>checkout cart with optional coupon"]
    orders["orders.py<br/>get order"]
    coupons["coupons.py<br/>generate next coupon, list"]
    reports["reports.py<br/>summary report"]
  end

  subgraph core["Shared - app/domain"]
    pricing["pricing.py<br/>pure integer-cents math"]
    errors["errors.py<br/>DomainError with stable codes,<br/>main.py maps it to JSON"]
    config["config.py<br/>n, x, DATABASE_URL"]
  end

  pg[("Postgres<br/>products, carts, cart_items,<br/>orders, order_items, coupons")]

  shopper --> shop
  admin --> adm
  shop --> catalog
  shop --> carts
  shop --> checkout
  shop --> orders
  adm --> catalog
  adm --> coupons
  adm --> reports
  carts --> pricing
  checkout --> pricing
  coupons --> config
  carts -. raise .-> errors
  checkout -. raise .-> errors
  coupons -. raise .-> errors
  catalog -- "read, atomic price or stock change" --> pg
  carts -- "lock cart, upsert cart_items" --> pg
  checkout -- "lock cart, products by id, coupon" --> pg
  orders -- "read order + items" --> pg
  coupons -- "advisory lock, count orders, insert" --> pg
  reports -- "read-only snapshot" --> pg
```

## 2. Invariants and where each is enforced

The code enforces each rule; the database constraint catches anything the code misses.

| Invariant | Enforced by | Database backstop | Client sees |
|---|---|---|---|
| Stock never goes below zero | Product rows locked `FOR UPDATE` in id order; stock checked before the decrement | `CHECK stock >= 0` | 409 `INSUFFICIENT_STOCK` |
| A cart becomes at most one order, even on retry | Cart row lock, then a status check | `UNIQUE orders.cart_id` | 200 same order, or 409 `CART_ALREADY_CHECKED_OUT` |
| A coupon is redeemed once, even under a race | `UPDATE coupons ... WHERE redeemed_at IS NULL` | `UNIQUE orders.coupon_code` | 409 `COUPON_ALREADY_REDEEMED` |
| A failed checkout changes nothing | One transaction; any error rolls back | None needed | The error code; stock and coupon unchanged |
| One coupon per milestone, even on retry | Advisory lock, then look up the named milestone | `UNIQUE coupons.milestone_order_count` | 200 the existing coupon |
| Totals are exact and never negative | Integer cents; discount rounded down once | `CHECK 0 <= discount <= subtotal`, `total = subtotal - discount` | Not applicable |
| Past orders ignore product changes | Name and unit price copied into `order_items` | `CHECK line_total = price x quantity` | Not applicable |
| The report is read-only and adds up | One `REPEATABLE READ, READ ONLY` transaction | Nothing to write to | Not applicable |

## 3. Data model

Prices live in `products` and can change. An order copies each line's name and unit price, and stores subtotal, coupon, percent, discount and total, so it can always explain itself.

- All money is `bigint` cents. Discount is `subtotal * percent // 100`, rounded down once on the whole order.
- Check constraints make `total = subtotal - discount` and `0 <= discount <= subtotal`, so the report reconciles by construction.
- A coupon shows as redeemed through `redeemed_at`. The unique `orders.coupon_code` is the hard guarantee that it is used once.
- Carts and orders use random UUIDs. With no accounts, holding the id is ownership.

```mermaid
erDiagram
  PRODUCTS ||--o{ CART_ITEMS : "added as"
  CARTS ||--o{ CART_ITEMS : "holds"
  CARTS ||--o| ORDERS : "checked out once"
  ORDERS ||--|{ ORDER_ITEMS : "snapshots"
  PRODUCTS ||--o{ ORDER_ITEMS : "sold as"
  COUPONS |o--o| ORDERS : "redeemed once"

  PRODUCTS {
    bigint id PK
    text name
    bigint unit_price_cents "CHECK > 0"
    int stock "CHECK >= 0"
    timestamptz updated_at
  }
  CARTS {
    uuid id PK "random, unguessable"
    text status "OPEN or CHECKED_OUT"
    timestamptz created_at
  }
  CART_ITEMS {
    uuid cart_id PK, FK
    bigint product_id PK, FK
    int quantity "CHECK > 0"
  }
  ORDERS {
    uuid id PK
    uuid cart_id FK, UK "one order per cart = retry guard"
    bigint subtotal_cents "CHECK >= 0"
    text coupon_code FK, UK "NULL, or each coupon used once"
    int discount_percent "NULL when no coupon"
    bigint discount_cents "CHECK 0 to subtotal"
    bigint total_cents "CHECK = subtotal - discount"
    timestamptz placed_at
  }
  ORDER_ITEMS {
    uuid order_id PK, FK
    bigint product_id PK, FK
    text product_name "copied at checkout"
    bigint unit_price_cents "copied at checkout"
    int quantity "CHECK > 0"
    bigint line_total_cents "CHECK = price x quantity"
  }
  COUPONS {
    text code PK "random, stored upper-case"
    int milestone_order_count UK "n, 2n, 3n ..."
    int percent_off "CHECK 1 to 100, copied from x"
    timestamptz created_at
    timestamptz redeemed_at "NULL = available"
  }
```

## 4. Checkout transaction

Checkout takes three locks, always in the same order:

1. **Cart row.** A retry or a second tab waits here, then sees `CHECKED_OUT`. It gets the same order back (200), or a 409 if it asked for a different coupon.
2. **Product rows, by id.** Two carts that share products lock them in the same order, so they queue instead of deadlocking. The last unit goes to whoever locks first.
3. **Coupon row.** The guarded update matches only an unredeemed coupon. A racing checkout waits, then matches nothing and gets a 409.

Postgres runs at its default isolation level, read committed, with these explicit locks. Any error before commit rolls everything back, so a failed checkout never consumes stock or a coupon. Edits to cart items take the same cart lock, so an order always matches the cart at commit.

```mermaid
sequenceDiagram
  autonumber
  participant C as Client
  participant R as POST /carts/{id}/checkout
  participant S as checkout.py
  participant P as pricing.py
  participant DB as Postgres (one transaction)

  C->>R: coupon_code?, expected_subtotal_cents?
  R->>S: checkout(cart_id, coupon_code, expected)
  S->>DB: BEGIN
  S->>DB: SELECT cart FOR UPDATE
  Note over S,DB: Other checkouts and item edits on this cart wait here
  alt cart is CHECKED_OUT
    S->>DB: load the order for this cart
    alt same coupon (or none) as that order
      S-->>C: 200 existing order (retry replay)
    else different coupon
      S-->>C: 409 CART_ALREADY_CHECKED_OUT + order_id
    end
  end
  S->>DB: SELECT cart_items
  opt cart has no items
    S-->>C: 422 CART_EMPTY
  end
  S->>DB: SELECT products WHERE id IN cart ORDER BY id FOR UPDATE
  Note over S,DB: Same lock order for every cart, so two checkouts cannot deadlock
  S->>P: price lines at current prices, subtotal
  opt any line quantity > stock
    S-->>C: 409 INSUFFICIENT_STOCK + requested and available per product
  end
  opt expected_subtotal_cents sent and differs
    S-->>C: 409 PRICE_CHANGED + expected and actual
  end
  opt coupon_code sent
    S->>DB: UPDATE coupons SET redeemed_at = now() WHERE code = ? AND redeemed_at IS NULL RETURNING percent_off
    Note over S,DB: A racing checkout waits on this row, then matches 0 rows
    alt 0 rows updated
      S-->>C: 422 COUPON_NOT_FOUND or 409 COUPON_ALREADY_REDEEMED
    end
    S->>P: discount = subtotal * percent // 100
  end
  S->>DB: INSERT order + order_items (name and price copied)
  S->>DB: UPDATE products SET stock = stock - quantity
  S->>DB: UPDATE cart SET status = CHECKED_OUT
  S->>DB: COMMIT
  S-->>C: 201 order
  Note over C,DB: Any error before COMMIT rolls back: stock, coupon and cart stay unchanged
```

## 5. Coupon generation

- Every placed order counts toward the milestone, including orders that used a coupon. With no cancellations, the count only rises.
- The admin names the milestone to reward (`milestone_order_count`). It is the request's key: a milestone that already has its coupon returns that coupon with 200, so a retry never makes a second one. Missed milestones stay claimable, in any order.
- An advisory lock lets one generator run at a time, at read committed, so a second request for the same milestone sees the first one's coupon and returns it. The unique milestone column is a backstop: if the lock were missing, a duplicate would fail with a 500 instead of creating a second coupon.
- Coupons never expire. Anyone with the code can use it once. The percent is copied from `x` when the coupon is made.

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 400}}}%%
graph TD
  start(["POST /admin/coupons<br/>milestone_order_count = m"]) --> lock["BEGIN, take advisory lock<br/>one generator at a time"]
  lock --> exists{"coupon for m<br/>already?"}
  exists -- "yes" --> replay(["200 that coupon<br/>(a retry, or a second admin)"])
  exists -- "no" --> multiple{"m a multiple of n?"}
  multiple -- "no" --> invalid["422 INVALID_MILESTONE"]
  multiple -- "yes" --> reached{"orders placed >= m?"}
  reached -- "no" --> notyet["409 MILESTONE_NOT_REACHED<br/>with orders placed"]
  reached -- "yes" --> insert["INSERT coupon<br/>code = random, milestone = m,<br/>percent_off = x"]
  insert --> commit["COMMIT"]
  commit --> created(["201 coupon"])
  insert -. "unique violation on milestone:<br/>only if the lock were missing, 500" .-> backstop["500, nothing written"]
```

## 6. Cart and coupon states

Neither moves backwards.

```mermaid
graph LR
  subgraph cart["Cart"]
    newcart(["POST /carts"]) --> open["OPEN<br/>items can be set or removed"]
    open -- "checkout commits" --> done["CHECKED_OUT<br/>read-only, item edits get 409"]
  end
  subgraph coupon["Coupon"]
    gen(["admin generates at milestone k x n"]) --> avail["AVAILABLE<br/>a failed checkout leaves it here"]
    avail -- "checkout with this code commits" --> used["REDEEMED<br/>any later use gets 409"]
  end
```

## 7. API

There is no authentication. Everything under `/admin` is treated as an administrator operation.

| Endpoint | Who | Success | Main errors |
|---|---|---|---|
| `GET /products` | Shopper | 200 product list | None |
| `POST /carts` | Shopper | 201 empty cart | None |
| `GET /carts/{id}` | Shopper | 200 lines at current prices, subtotal | 404 `CART_NOT_FOUND` |
| `PUT /carts/{id}/items/{product_id}` | Shopper | 200 cart (sets the exact quantity) | 404 `CART_NOT_FOUND`, 404 `PRODUCT_NOT_FOUND`, 422 `VALIDATION_ERROR`, 409 `INSUFFICIENT_STOCK`, 409 `CART_ALREADY_CHECKED_OUT` |
| `DELETE /carts/{id}/items/{product_id}` | Shopper | 200 cart (safe to repeat) | 404 `CART_NOT_FOUND`, 409 `CART_ALREADY_CHECKED_OUT` |
| `POST /carts/{id}/checkout` | Shopper | 201 order, or 200 for a repeat | 422 `CART_EMPTY`, 422 `COUPON_NOT_FOUND`, 409 `INSUFFICIENT_STOCK`, 409 `PRICE_CHANGED`, 409 `COUPON_ALREADY_REDEEMED`, 409 `CART_ALREADY_CHECKED_OUT` |
| `GET /orders/{id}` | Shopper | 200 order with copied lines and totals | 404 `ORDER_NOT_FOUND` |
| `POST /admin/coupons` | Admin | 201 coupon for the named milestone, or 200 if it already has one | 422 `INVALID_MILESTONE`, 409 `MILESTONE_NOT_REACHED` |
| `GET /admin/coupons` | Admin | 200 coupons with status | None |
| `GET /admin/report` | Admin | 200 summary; never writes | None |
| `PATCH /admin/products/{id}` | Admin | 200 product (new price, or stock change by an amount) | 404 `PRODUCT_NOT_FOUND`, 422 `VALIDATION_ERROR`, 409 `STOCK_WOULD_GO_NEGATIVE` |

Every error has the shape `{"error": {"code", "message", "details"}}`, including validation errors. Clients branch on `code`: 404 for an unknown id, 422 for invalid input, 409 for a conflict with current state.
