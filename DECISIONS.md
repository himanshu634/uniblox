# Decisions

This file records the design decisions as they are made. Sections marked *to come* are filled in as the matching code is written. The draft design with diagrams is in [docs/LLD.md](docs/LLD.md).

## Invariants

| Invariant | Database backstop (done) | Service enforcement |
|---|---|---|
| Stock never goes below zero | `ck_products_stock_not_negative` | to come: product rows locked `FOR UPDATE` in id order |
| A cart becomes at most one order, even on retry | `uq_orders_cart_id` | to come: cart row lock, then a status check |
| A coupon is redeemed at most once, even under a race | `uq_orders_coupon_code` | to come: guarded `UPDATE ... WHERE redeemed_at IS NULL` |
| A milestone gets at most one coupon | `uq_coupons_milestone_order_count` | to come: advisory lock around generation |
| Order totals are exact and never negative | `ck_orders_total_matches`, `ck_orders_discount_range` | `app/domain/pricing.py` (done): integer cents, discount rounded down once |
| Past orders ignore later product changes | `order_items` copies name and price; `ck_order_items_line_total_matches` | to come: checkout copies each line |
| A failed checkout changes nothing | One transaction per checkout | to come |
| The report is read-only and reconciles | Totals add up by constraint | to come: one read-only transaction |
| Invalid products or quantities never enter a cart | `ck_cart_items_quantity_positive`, foreign key to `products` | `app/services/carts.py` (done): quantity is a strict int above 0, the product must exist, and quantity is checked against stock |
| A checked-out cart never changes | none | `app/services/carts.py` (done): the cart row is locked, then its status is checked |
| Each failure has its own code | not applicable | `app/domain/errors.py` (done), one JSON shape from `app/main.py` |

`tests/test_schema.py` checks every backstop in the table: it writes a row that breaks the rule and asserts that the named constraint rejects it.

## Decision: Postgres, with constraints as a backstop

**Context:** The brief grades correctness when checkouts are retried or run at the same time. Something has to serialise competing writes to the same stock, cart and coupon.

**Options considered:**
1. An in-memory store with Python locks.
2. SQLite.
3. Postgres with row locks, plus CHECK and UNIQUE constraints.

**Choice:** Postgres 17, run locally in Docker.

**Why:** Row locks (`SELECT ... FOR UPDATE`) and transactions are the same tools a production system would use, so the concurrency story does not change when there are several app instances. Constraints catch a bug in the service code before it becomes bad data. An in-memory store only works in one process, and the brief would then ask how it changes with several instances. SQLite locks the whole database for each write, so it would hide races rather than show how they are handled.

**Consequences:** You need Docker to run the service and the tests. `make setup` handles that. Tests run against a real database, so they are slower than pure unit tests but test the real locking.

## Decision: Money as integer cents

**Context:** Prices, discounts and totals must be exact, and the report must reconcile with the orders to the cent.

**Options considered:** `float`; `Decimal` with `NUMERIC` columns; integers in the minor unit (cents) with `BIGINT` columns.

**Choice:** Integer cents everywhere: in the database, in Python and in the API.

**Why:** Integer addition and multiplication are exact, so only the discount needs a rounding rule. That rule will be written once, in the pricing module. `Decimal` would also be exact, but it is easy to mix with `float` by accident, and `NUMERIC` gives nothing extra for one currency with two decimal places.

**Consequences:** The API returns amounts as integer cents (for example `unit_price_cents: 2500`), and a client formats them for display. More than one currency would need a currency column. That is out of scope.

## Decision: Orders copy each line at checkout

**Context:** An order must explain what was bought and how its total was reached, even after the product's name or price changes.

**Options considered:** Join `order_items` to `products` for the name and price; or copy the name and unit price into `order_items` and store subtotal, coupon, percent, discount and total on `orders`.

**Choice:** Copy them. `order_items` has `product_name`, `unit_price_cents`, `quantity` and `line_total_cents`. `orders` has `subtotal_cents`, `coupon_code`, `discount_percent`, `discount_cents` and `total_cents`.

**Why:** A past order must never change. With a join, a price change would rewrite history. Storing the full calculation also means the report can add up stored numbers instead of recalculating them.

**Consequences:** Some data is duplicated, which is intended. CHECK constraints keep the copies consistent: `line_total = price x quantity` and `total = subtotal - discount`.

## Decision: The cart is the idempotency key for checkout

**Context:** A client can retry a checkout after a timeout. The retry must not create a second order or take stock twice.

**Options considered:**
1. An `Idempotency-Key` header with a table of stored responses.
2. Use the cart: one cart can become at most one order.

**Choice:** The cart, enforced by `UNIQUE orders.cart_id`. The checkout code (to come) locks the cart row first. If the cart is already checked out, it returns the existing order instead of creating a new one.

**Why:** The brief already says a cart is checked out at most once, so the cart id is a natural key. The client does not need to make or store a separate key. A header-based key would need its own table, an expiry rule and a way to compare request bodies. That is more code for the same guarantee here.

**Consequences:** A retry of a successful checkout gets the same order back. A request to check out the same cart with a different coupon gets `409 CART_ALREADY_CHECKED_OUT`. If carts could be reopened later, this decision would need to change.

## Decision: Coupons are rows with a unique milestone

**Context:** Each nth order makes one coupon available. Generation must not create two coupons for one milestone, and a coupon must be redeemed once at most.

**Options considered:** A counter column on a settings row; a coupons table keyed by code, with a unique `milestone_order_count` (n, 2n, 3n, ...).

**Choice:** A `coupons` table. `milestone_order_count` is unique. `percent_off` is copied from `x` when the coupon is made. `redeemed_at` is NULL while the coupon is available. `orders.coupon_code` is unique, which is the hard guarantee of a single redemption.

**Why:** The unique columns make "one coupon per milestone" and "one order per coupon" true in the database, whatever the code does. Copying the percent means that a later change to `x` does not change coupons that already exist.

**Consequences:** Coupons never expire and are not tied to a customer. There are no customer accounts in the brief. Codes are stored in upper case (`ck_coupons_code_upper_case`), so a lookup can be case-insensitive by upper-casing the input.

## Decision: Seed data is a command, not a migration

**Context:** The brief asks for at least five products, one with limited stock, and for setup that a reviewer can repeat.

**Options considered:** A data migration; seeding when the app starts; a separate `make seed` command.

**Choice:** `make seed` runs `app/seed.py`. It inserts the products only when the `products` table is empty. `make setup` and `make db-reset` call it.

**Why:** Migrations are for the schema. Sample data in a migration would also land in the test database and in any production database. Seeding on startup would write to the database every time the app starts, and tests would start with products they did not create. A separate command that does nothing on a second run is easy to explain and safe to repeat.

**Consequences:** A reviewer runs one more step, which `make setup` already includes. Two seed commands started at the same moment could both see an empty table. That is acceptable for a manual dev command.

## Ambiguities and chosen semantics

The brief leaves these open. Each rule below is the one the service implements. The flows are drawn in [docs/LLD.md](docs/LLD.md).

**Carts and prices**

- **A price changes after an item is added.** The cart stores only product and quantity, never a price. Viewing the cart shows current prices, and checkout charges the price at the moment it commits. A client that wants protection sends `expected_subtotal_cents` with the checkout. If the subtotal is different, checkout fails with `409 PRICE_CHANGED` and shows both amounts. Nothing is charged.
- **Stock changes after an item is added.** Adding an item checks stock, but does not reserve it. The real check is at checkout, under a row lock. If stock is too low then, checkout fails with `409 INSUFFICIENT_STOCK` and lists the requested and available quantity for each product. Reserving stock in carts would let abandoned carts block real buyers, and the brief has no cart expiry.
- **Setting an item.** `PUT /carts/{id}/items/{product_id}` sets the exact quantity, so repeating it gives the same result. A quantity of 0 or less is a validation error; removal is `DELETE`. Removing an item that is not in the cart succeeds, so a retried delete does not fail.
- **A checked-out cart** is read-only. Changes to its items get `409 CART_ALREADY_CHECKED_OUT`. Carts never expire.
- **An empty cart** cannot be checked out (`422 CART_EMPTY`).

**Checkout retries**

- **The same cart is checked out again.** If the request has the same coupon as the order (or no coupon on both), it is a retry, and the response is `200` with the existing order. With a different coupon, it is a new request for a cart that is already used, so the response is `409 CART_ALREADY_CHECKED_OUT` with the existing order id.

**Coupons**

- **Which orders count toward a milestone.** Every placed order counts, including orders that used a coupon. Failed checkouts do not count. There are no cancellations, so the count only goes up.
- **Missed milestones.** One admin request makes one coupon, for the oldest milestone (n, 2n, 3n, ...) that the order count has reached and that has no coupon yet. If the admin is late, the earlier milestones can still be claimed, one call each. If no milestone is open, the response is `409 NO_ELIGIBLE_MILESTONE` with the order count and the next milestone.
- **Changing x.** Each coupon keeps the percent it was made with. Changing `n` later does not move milestones that already have coupons.
- **Who can use a coupon.** Anyone with the code, once. Coupons never expire. There are no customer accounts in the brief.
- **Coupon codes** are random, stored in upper case, and matched case-insensitively.
- **Unknown versus used coupon.** An unknown code is `422 COUPON_NOT_FOUND`. A code that was already redeemed is `409 COUPON_ALREADY_REDEEMED`. A failed checkout leaves its coupon available, because the redemption is part of the same transaction and is rolled back.

**Admin**

- No authentication. Every endpoint under `/admin` is treated as an administrator operation.
- The report counts only placed orders and reads everything in one read-only transaction, so its numbers agree with each other.

## Transaction, concurrency and idempotency strategy

*To come with the checkout service.*

## Money and rounding rules

All money math is in [app/domain/pricing.py](app/domain/pricing.py): pure functions on integer cents, with no database and no floats.

- **Amounts** are integer cents everywhere: database (`BIGINT`), Python (`int`) and API (`*_cents` fields).
- **Line total** = `unit_price_cents * quantity`. This is exact, so no rounding.
- **Subtotal** = the sum of the line totals. This is exact.
- **Discount** = `subtotal_cents * percent // 100`. This is the only rounding in the system. It rounds down to a whole cent, once, on the whole order, not per line.
- **Total** = `subtotal_cents - discount_cents`.
- **Floats are refused.** Each function raises `TypeError` for a float (or a bool), so a float cannot get into a calculation unnoticed.

Why round down: the customer never pays more than the exact discounted price, and the error is less than one cent. With `percent <= 100`, rounding down also keeps `discount <= subtotal`, so the total can never be negative. Discounting the whole order once, instead of each line, gives one rounding step and one number to explain on the order.

Example: a $19.99 order with a 10% coupon. The exact discount is $1.999, so the customer gets $1.99 off and pays $18.00.

`tests/test_pricing.py` compares the discount with exact rational math for every percent from 1 to 100, for subtotals from 0 to 1000 cents and some large values. It fails for rounding half-up, for rounding up, and for float math.

## Error model

The full list of codes, with the details each one carries, is in [docs/API.md](docs/API.md#errors).

- **One shape for every error:** `{"error": {"code", "message", "details"}}`. That includes validation errors, unknown routes (404) and wrong methods (405), which FastAPI would otherwise return as `{"detail": ...}`, and unexpected failures (500 `INTERNAL_ERROR`), which would otherwise be plain text. A client needs one parser.
- **A 500 says nothing about the cause.** Its message is fixed and its `details` are empty, so no internal information (SQL, file paths, secrets) leaks to a client. The traceback still goes to the server log.
- **`code` is the contract.** Codes are stable upper-case names in `ErrorCode` (`app/domain/errors.py`). `message` is for people and can change. `details` carries what a client needs to act, such as `requested` and `available` for `INSUFFICIENT_STOCK`.
- **The status says what kind of failure it is.** 404: the id in the path does not exist. 422: the input can never be valid as sent. 409: the input is valid, but conflicts with the current state (out of stock, cart already checked out), so it may succeed later. The mapping from code to status is one table, `HTTP_STATUS`, next to the codes.
- **Services raise, `main.py` translates.** A service raises `DomainError(code, message, details)`, and one exception handler turns it into the response. Services know nothing about HTTP, and routes have no error handling of their own.
- **Errors are checked in a fixed order**, so a request with two problems always gets the same code. For a cart change: validation, then cart exists, then cart is open, then product exists, then stock. `docs/API.md` lists the order for each endpoint.
- **Validation is strict where it matters.** `quantity` must be a JSON integer: `true`, `"2"` and `1.5` are refused instead of being read as 1 or 2. Product ids are limited to the `BIGINT` range, so a huge id is a 422 instead of a database error.
- **OpenAPI shows the real shape.** Each route declares its codes through `error_responses()`, which also replaces FastAPI's default 422 schema.

Rejected: plain FastAPI `HTTPException(detail=...)`. Its 422 shape is different from the 4xx shape. Its codes would be free text spread across routes, with no single list for clients or tests.

## Implemented and deferred

*To come.*

## Multiple instances and production scale

*To come.*

## AI use

*To come.*

## The next two hours

*To come.*
