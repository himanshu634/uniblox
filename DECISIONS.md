# Decisions

This file records the design decisions as they are made. Sections marked *to come* are filled in as the matching code is written. The draft design with diagrams is in [docs/LLD.md](docs/LLD.md).

## Invariants

| Invariant | Database backstop (done) | Service enforcement |
|---|---|---|
| Stock never goes below zero | `ck_products_stock_not_negative` | `app/services/checkout.py` (done): product rows locked `FOR UPDATE` in id order, stock checked under the lock |
| A cart becomes at most one order, even on retry | `uq_orders_cart_id` | `app/services/checkout.py` (done): cart row lock, then a status check; a retry gets the existing order |
| A coupon is redeemed at most once, even under a race | `uq_orders_coupon_code` | `app/services/checkout.py` (done): guarded `UPDATE ... WHERE redeemed_at IS NULL` |
| A milestone gets at most one coupon | `uq_coupons_milestone_order_count` | `app/services/coupons.py` (done): advisory lock around generation, oldest open milestone first |
| Order totals are exact and never negative | `ck_orders_total_matches`, `ck_orders_discount_range` | `app/domain/pricing.py` (done): integer cents, discount rounded down once |
| Past orders ignore later product changes | `order_items` copies name and price; `ck_order_items_line_total_matches` | `app/services/checkout.py` (done): checkout copies each line |
| A failed checkout changes nothing | One transaction per checkout | `app/services/checkout.py` (done): every write is in one `session.begin()`; any error rolls all of them back |
| The report is read-only and reconciles | Totals add up by constraint | `app/services/reports.py` (done): one `REPEATABLE READ, READ ONLY` transaction |
| Restocks and price changes never lose an update | `ck_products_stock_not_negative` | `app/services/catalog.py` (done): one guarded `UPDATE ... SET stock = stock + change` |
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

## Decision: No payment step; a committed checkout counts as paid

**Context:** The brief needs no real payment integration. It says to treat a successful checkout as a successful payment, or to add a small fake if that helps the design, and to explain the choice.

**Options considered:**
1. No payment step. The checkout transaction commits, and that counts as the payment.
2. A `PaymentGateway` interface with a fake that always succeeds, or fails on demand, called inside the checkout.
3. A two-step flow: reserve stock and the coupon, call the payment provider, then confirm or release.

**Choice:** Option 1.

**Why:** A fake that always succeeds adds code and proves nothing. A fake that can fail would only show what the one transaction already guarantees: an error before commit rolls back the stock, the coupon and the order. `test_a_failure_after_the_coupon_is_redeemed_rolls_everything_back` shows exactly that, by failing after every write. A real provider cannot be called inside a database transaction, because the transaction would hold row locks for the whole network call, and a timeout would leave it unknown whether the customer paid. That calls for option 3. Option 3 needs reservations with an expiry and a recovery job, which is far more than the brief asks for.

**Consequences:** An order means "placed and paid". Orders have no status column and no payment states. Adding real payments would mean option 3: orders start as `PENDING`, stock and the coupon are held until the payment is confirmed or the hold expires, and the provider's own idempotency key is the order id. This is listed under deferred work.

## Decision: `INSUFFICIENT_STOCK` lists every short line

**Context:** Adding an item checks one product. Checkout checks every line of the cart, and several lines can be short at once. The error model promises one `details` shape for each code.

**Options considered:**
1. Keep the flat shape `{product_id, requested, available}` and report only the first short line at checkout.
2. A list on both routes: `details.items: [{product_id, requested, available}, ...]`.
3. A separate code for checkout.

**Choice:** Option 2. A cart change returns a list with one entry.

**Why:** With option 1, a client fixes one line, tries again, and finds the next problem. Option 2 shows every problem in one response. A separate code (option 3) would split one meaning into two, and clients would handle both.

**Consequences:** The cart-change error had a flat shape before checkout was built. It changed before anyone used it. For the same reason, `CART_ALREADY_CHECKED_OUT` carries `order_id` as well as `cart_id` on every route, so a client that finds a cart already used can fetch its order.

## Decision: An advisory lock serialises coupon generation

**Context:** Two administrators, or a retried request, can generate coupons at the same moment. Each generator counts orders, finds the oldest milestone without a coupon, and inserts one. If both read before either inserts, both pick the same milestone.

**Options considered:**
1. Rely on `uq_coupons_milestone_order_count` alone, and turn the unique violation into `409 NO_ELIGIBLE_MILESTONE`.
2. Serializable isolation, with a retry when Postgres reports a conflict.
3. Lock a row that every generator must update, such as a settings or counter row.
4. A transaction-level advisory lock (`pg_advisory_xact_lock`) taken first, then the reads, at read committed.

**Choice:** Option 4, with the unique constraint kept as a backstop.

**Why:** Option 1 keeps the data correct but gives a wrong answer. When milestones 5 and 10 are both open, the losing generator would hear "no eligible milestone" although 10 is open. Option 2 needs a retry loop in the service. Option 3 needs a table that exists only to be locked. The advisory lock is one line, it is released at commit or rollback, and it blocks nothing else: checkouts never take it. Because the transaction is at read committed, the second generator's queries start after the first one commits, so it sees the new coupon and picks the next milestone. At repeatable read this would break: the snapshot would be taken before the wait.

**Consequences:** Generation runs one at a time, which is fine for an admin action. `test_concurrent_generation_gives_each_milestone_one_coupon` opens two milestones and runs two generators at once; both get a coupon, for different milestones. With the lock removed, a run with both generators held at the insert gave one 201 for milestone 2 and one 500 from the unique constraint, and milestone 4 got no coupon. The unique violation is left as a 500 because, with the lock in place, it cannot happen; it would only mean a bug.

## Decision: The report reads one REPEATABLE READ, READ ONLY snapshot

**Context:** The report runs several queries: order totals, sales per product, coupon counts. It must reconcile with the orders and coupons, and calling it must never change anything. Orders can commit while it runs.

**Options considered:**
1. The default read committed level. Each query sees the data as of its own start.
2. One query that computes everything.
3. A `REPEATABLE READ, READ ONLY` transaction.
4. Stored running totals, updated by each checkout.

**Choice:** Option 3.

**Why:** With option 1, an order that commits between two queries is counted by one and not the other, so gross revenue and the per-product revenue disagree. Option 2 would avoid that, but one query that joins orders, lines, products and coupons is hard to read and to check. Option 4 adds a write to every checkout and a second copy of the numbers that could drift. At repeatable read, every query in the transaction sees the snapshot taken by the first one, so the numbers always agree. `READ ONLY` makes Postgres refuse any write, so the report cannot change state even through a bug. It does not take locks, so it does not slow checkouts.

**Consequences:** The report is exact as of the moment its first query ran. An order that commits during the report shows up in the next one. `test_report_reads_one_snapshot_while_an_order_commits` commits a checkout between the report's first and second query. The report still adds up and does not count the new order; at read committed the same test fails. `test_report_transaction_refuses_writes` slips a write into the report and gets a 500 with nothing changed. The report reads every order each time, which is fine at this size; at scale it would read from a replica or from totals kept per day.

## Ambiguities and chosen semantics

The brief leaves these open. Each rule below is the one the service implements. The flows are drawn in [docs/LLD.md](docs/LLD.md).

**Carts and prices**

- **A price changes after an item is added.** The cart stores only product and quantity, never a price. Viewing the cart shows current prices, and checkout charges the price at the moment it commits. A client that wants protection sends `expected_subtotal_cents` with the checkout. If the subtotal is different, checkout fails with `409 PRICE_CHANGED` and shows both amounts. Nothing is charged.
- **Stock changes after an item is added.** Adding an item checks stock, but does not reserve it. The real check is at checkout, under a row lock. If stock is too low then, checkout fails with `409 INSUFFICIENT_STOCK` and lists the requested and available quantity for each product. Reserving stock in carts would let abandoned carts block real buyers, and the brief has no cart expiry.
- **Setting an item.** `PUT /carts/{id}/items/{product_id}` sets the exact quantity, so repeating it gives the same result. A quantity of 0 or less is a validation error; removal is `DELETE`. Removing an item that is not in the cart succeeds, so a retried delete does not fail.
- **A checked-out cart** is read-only. Changes to its items get `409 CART_ALREADY_CHECKED_OUT`. Carts never expire.
- **An empty cart** cannot be checked out (`422 CART_EMPTY`).

**Checkout retries**

- **The same cart is checked out again.** If the request has the same coupon as the order (or no coupon on both), it is a retry, and the response is `200` with the existing order. With a different coupon, it is a new request for a cart that is already used, so the response is `409 CART_ALREADY_CHECKED_OUT` with the existing order id. A retry ignores `expected_subtotal_cents`, because the order already records what was charged and prices may have changed since.

**Coupons**

- **Which orders count toward a milestone.** Every placed order counts, including orders that used a coupon. Failed checkouts do not count. There are no cancellations, so the count only goes up.
- **Missed milestones.** One admin request makes one coupon, for the oldest milestone (n, 2n, 3n, ...) that the order count has reached and that has no coupon yet. If the admin is late, the earlier milestones can still be claimed, one call each. If no milestone is open, the response is `409 NO_ELIGIBLE_MILESTONE` with the order count and the next milestone.
- **Changing x.** Each coupon keeps the percent it was made with. A new `x` applies only to coupons made after the change.
- **Changing n.** Milestones are worked out with the current `n`. Coupons that already exist keep their milestone. So if `n` moves from 5 to 3 after the coupons for 5 and 10 were made, the milestones 3, 6 and 9 become claimable too. Changing `n` is a configuration change and a restart, not an API call, and the brief does not say what should happen to earlier milestones. Counting from the current `n` is the simplest rule to explain, and it never takes back a coupon.
- **Who can use a coupon.** Anyone with the code, once. Coupons never expire. There are no customer accounts in the brief.
- **Coupon codes** are random, stored in upper case, and matched case-insensitively.
- **Unknown versus used coupon.** An unknown code is `422 COUPON_NOT_FOUND`. A code that was already redeemed is `409 COUPON_ALREADY_REDEEMED`. A failed checkout leaves its coupon available, because the redemption is part of the same transaction and is rolled back.

**Admin**

- No authentication. Every endpoint under `/admin` is treated as an administrator operation.
- The report counts only placed orders and reads everything in one read-only transaction, so its numbers agree with each other.
- **The report lists every product,** including products that have not sold, so the admin sees what is not selling. It shows each product's current name; each order keeps the name it was sold under.
- **Gross revenue** is the sum of the orders' subtotals, before discounts. **Net revenue** is the sum of their totals. Both come from the stored order numbers, not from current prices.
- **A stock change is an amount** (`stock_change: 5` or `-2`), not a new value. Two administrators who each restock 5 at the same moment get +10, not +5. A change that would take the stock below 0 is refused (`409 STOCK_WOULD_GO_NEGATIVE`), and nothing changes, not even a price sent in the same request.
- **A price change** affects open carts at once (they always show current prices) and never affects placed orders.

## Transaction, concurrency and idempotency strategy

**One transaction per request.** Each service function wraps its work in one `with session.begin():`. A checkout reads the cart, checks stock, redeems the coupon, writes the order and its lines, takes the stock and closes the cart, all in that one transaction. Any error before commit rolls back every write, so a failed checkout cannot leave half an order, take stock, or use up a coupon.

**Read committed, plus explicit row locks.** Postgres runs at its default isolation level. Every row that checkout decides on is locked first, so other transactions cannot change it between the check and the write. Serializable isolation would also be correct, but losers would fail with a serialization error and need a retry loop. With explicit locks, a loser waits and then gets a clear answer, such as `INSUFFICIENT_STOCK`.

**Lock order: cart, then products by id, then the coupon.** Every transaction that takes more than one of these locks takes them in this order, so two transactions can never each hold a lock the other is waiting for.

1. **Cart row** (`SELECT ... FOR UPDATE`). Item edits take it too. A retry or a second tab waits here, then sees `CHECKED_OUT`. An edit cannot change the items while checkout reads them.
2. **Product rows**, `ORDER BY id FOR UPDATE`. Two carts that share products queue on the lowest id instead of deadlocking. The stock check and the decrement happen under the lock, so whoever locks first gets the last unit, and the next checkout reads the new stock.
3. **Coupon row**, through `UPDATE coupons SET redeemed_at = now() WHERE code = ? AND redeemed_at IS NULL`. A second checkout with the same code waits on the row. When the first commits, Postgres checks the `WHERE` again on the new row, matches nothing, and the second gets `COUPON_ALREADY_REDEEMED`. If the first rolls back, the second gets the coupon.

**Idempotency comes from the cart.** One cart becomes at most one order (`uq_orders_cart_id`). A retried checkout waits on the cart lock, sees the cart is already checked out, and gets the existing order with `200` instead of `201`. No stock is taken. A client therefore retries by sending the same request again, with no separate idempotency key (see "The cart is the idempotency key for checkout").

**Constraints are the backstop.** If a lock were missing, the unique and check constraints would turn the bug into a failed request instead of bad data. Removing each lock from the code shows this:

| Removed | What happens | Test that fails |
|---|---|---|
| `FOR UPDATE` on products | Five checkouts all read stock 1, and all five orders are placed: oversell | `test_concurrent_checkouts_never_oversell` |
| `FOR UPDATE` on the cart | Retries all try to insert an order; `uq_orders_cart_id` refuses four of them with a 500 | `test_concurrent_retries_of_one_cart_make_one_order` |
| `AND redeemed_at IS NULL` | Both checkouts redeem the coupon; `uq_orders_coupon_code` refuses the second with a 500 | `test_concurrent_checkouts_redeem_a_coupon_once` |

The first row shows why the lock matters most for stock. The decrement is written as a read-then-write on a locked row, so without the lock the updates overwrite each other and `CHECK stock >= 0` never fires. The race tests were run against each of these broken versions and failed, so they test the locks and not the timing.

**How the race tests force the overlap.** The test holds the contested lock on its own session, starts the requests in threads, and waits until Postgres reports that all of them are blocked on a lock. Then it commits to release them together. The requests really run at the same time on the server's thread pool, because the routes are sync `def` functions.

**What a stale identity map would break.** SQLAlchemy keeps one object per row in a session. If checkout loaded `Product` objects before the locking `SELECT`, that `SELECT` would hand back the cached objects with the stock they had before the lock. Checkout therefore reads only product ids and quantities from `cart_items`, and the locking `SELECT` also uses `populate_existing` to refresh any row it finds.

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
