# Decisions

This file records the design decisions, written as each one was made. Every endpoint, with its request and response models and its error codes, is documented in the OpenAPI page the server serves at `/docs`.

## Invariants

| Invariant | Database backstop (done) | Service enforcement |
|---|---|---|
| No oversell: stock never goes below zero | `ck_products_stock_not_negative`, which also refuses an oversell because the decrement is relative (`stock = stock - quantity`) | `app/services/checkout.py` (done): product rows locked `FOR UPDATE` in id order, stock checked under the lock |
| A cart becomes at most one order, even on retry | `uq_orders_cart_id` | `app/services/checkout.py` (done): cart row lock, then a status check; a retry gets the existing order |
| A coupon is redeemed at most once, even under a race | `uq_orders_coupon_code` | `app/services/checkout.py` (done): guarded `UPDATE ... WHERE redeemed_at IS NULL` |
| A milestone gets at most one coupon | `uq_coupons_milestone_order_count` | `app/services/coupons.py` (done): advisory lock around generation; a request for a milestone that has its coupon returns it |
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

**Choice:** The cart, enforced by `UNIQUE orders.cart_id`. The checkout code locks the cart row first. If the cart is already checked out, it returns the existing order instead of creating a new one.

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

## Decision: The admin names the milestone, which makes generation safe to retry

**Context:** The first version of `POST /admin/coupons` took no body and made the coupon for the oldest milestone without one. That was safe under concurrency but not under retries: if the response was lost after the commit, a retry made the coupon for the *next* open milestone. One request could therefore make two coupons, which is the retry problem the brief asks to prevent.

**Options considered:**
1. Keep the server choosing the milestone, and add an optional `Idempotency-Key` header stored on the coupon (a new unique column).
2. The admin names the milestone in the body, and the milestone is the key: a milestone that has its coupon returns it.

**Choice:** Option 2. `{"milestone_order_count": 10}` is required.

**Why:** It is the same idea as checkout, where the cart is the key: the request carries a natural key that already has a unique constraint, so no new column, table or header is needed. Every request is safe to retry, not only those that remember to send a header. Naming the milestone also makes the admin's intent explicit: "reward the 10th order", not "reward whatever is next".

**Consequences:** The admin must know which milestone to ask for: the multiples of `n` up to the order count in the report, without those already in the coupon list. A wrong number gets a clear error: `422 INVALID_MILESTONE` if it is not a multiple of `n`, `409 MILESTONE_NOT_REACHED` if there are not enough orders yet. Milestones can be claimed in any order. The lookup of an existing coupon comes before those checks, so a retry gets its coupon back even if `n` changed in between. `NO_ELIGIBLE_MILESTONE` no longer exists.

## Decision: An advisory lock serialises coupon generation

**Context:** Two administrators, or a request and its retry, can ask for the same milestone at the same moment. Each one looks for a coupon for that milestone, finds none, and inserts one. If both look before either inserts, both insert.

**Options considered:**
1. Rely on `uq_coupons_milestone_order_count` alone: catch the unique violation, roll back, read the winner's coupon in a new transaction, and return it.
2. Serializable isolation, with a retry when Postgres reports a conflict.
3. Lock a row that every generator must update, such as a settings or counter row.
4. A transaction-level advisory lock (`pg_advisory_xact_lock`) taken first, then the reads, at read committed.

**Choice:** Option 4, with the unique constraint kept as a backstop.

**Why:** Option 1 works, but a failed insert aborts the transaction, so the service needs a catch, a rollback and a second transaction just for this path. Option 2 needs a retry loop in the service. Option 3 needs a table that exists only to be locked. The advisory lock is one line, it is released at commit or rollback, and it blocks nothing else: checkouts never take it. Because the transaction is at read committed, the second request's lookup starts after the first one commits, so it finds the new coupon and returns it. At repeatable read this would break: the snapshot would be taken before the wait.

**Consequences:** Generation runs one at a time, which is fine for an admin action. `test_concurrent_requests_for_one_milestone_make_one_coupon` sends three requests for one milestone at once: one gets 201, two get 200 with the same coupon. With the lock removed and the three requests held just before their insert, the result was one 201 and two 500s from the unique constraint: still one coupon, but the retries failed instead of getting it. (With the lock removed, the test itself fails earlier, because nothing waits on the lock it holds.) The unique violation is left as a 500 because, with the lock in place, it cannot happen; it would only mean a bug.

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

## Decision: Each worker gets a connection budget that fits under Postgres max_connections

**Context:** The load test (`make load`, `scripts/load_test.py`) ran 1, 4, 8 and 12 server workers against one Postgres with `max_connections = 100`. Every worker has its own SQLAlchemy pool, by default 5 connections plus 10 overflow. With 8 workers that is up to 120 connections, and with 12 up to 180. At 200 or more concurrent checkouts, Postgres refused the extra connections (`too many clients already`). Hundreds of requests got a 500, though no invariant broke.

**Options considered:**
1. Raise `max_connections`. Every Postgres connection is a process with its own memory, so this moves the limit without removing it.
2. Make the pool per worker configurable, and keep `workers × (pool + overflow)` under `max_connections`.
3. Put PgBouncer in front of Postgres, in transaction mode, so many app connections share a few server connections.

**Choice:** Option 2, with option 3 as the production step.

**Why:** Option 2 is two settings (`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`) and one rule an operator can work out. When the pools fit, a request over the budget waits for a pooled connection instead of failing: 8 workers at 8 + 2 (80 connections) and 12 workers at 6 + 0 (72) answered every request at 500 concurrent carts. A checkout holds its connection for milliseconds, so a few connections serve many requests. Option 3 is what a real deployment needs, but it is another service to run, and option 2 is still needed behind it. Option 1 only hides the problem until the next worker is added.

**Consequences:** The defaults stay at 5 + 10, which fits up to 6 workers. The README states the rule. A request that waits longer than SQLAlchemy's 30-second pool timeout still gets a 500. It should get a 503 with its own code, together with lock and statement timeouts (see "The next two hours").

## Decision: A reviewer UI that runs the brief's requirements as checks

**Context:** The service has no UI. A reviewer checks it with curl or `/docs`, which takes about 19 calls and 7 ids copied by hand to see one coupon redeemed, and races need several terminals. The brief says a frontend earns little credit, so a UI is worth building only if it makes the graded part, correctness under retries and concurrency, easy to check.

**Options considered:**
1. A storefront with a live admin ledger beside it.
2. A console like `/docs` that remembers ids.
3. The brief's requirements as a list of checks, each with a Run button and its evidence.
4. A separate app (React or Vite) calling the API.

**Choice:** Option 3, as plain HTML and JavaScript in `frontend/`, served by the API at `/ui/`, plus a read-only `GET /admin/config` for `n` and `x`.

**Why:** A reviewer marks against the brief, so the page is organised by the brief: one check per requirement, and each shows the requests sent, the responses, the numbers before and after, the pytest that proves the rule and the section here that explains it. Options 1 and 2 are organised around shopping or endpoints, so the reviewer still has to set up each case. Serving the files from the API keeps one origin: no CORS middleware, no build step, nothing to install. `n` was not in any response, and the page needs it to find the open milestones; only the server's environment held it, which a browser cannot read.

**Consequences:** Checks write to the server's database (real carts, orders and coupons). Each check compares the numbers before and after its own requests, so earlier data does not matter, and `make db-reset` gives a fresh database. A race from the browser starts its requests together but cannot force them to overlap inside the server, so the page says a rule "held" and names the lock-holding test as the proof. The checks were run against a server with a deliberate bug (a retried checkout answering 201): the retry check failed, so the page can report a failure, not only passes.

## Ambiguities and chosen semantics

The brief leaves these open. Each rule below is the one the service implements.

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
- **Which milestone a request rewards.** The admin names it (`milestone_order_count`). A milestone the admin missed can still be claimed later, in any order. Asking again for a milestone that has its coupon returns that coupon with 200, so retries are safe (see "The admin names the milestone").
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
| `FOR UPDATE` on products | Five checkouts all read stock 1 and pass the stock check. The relative decrement takes the stock to -1 for four of them, `CHECK stock >= 0` refuses those with a 500, and one order is placed: no oversell | `test_concurrent_checkouts_never_oversell` |
| `FOR UPDATE` on the cart | Retries all try to insert an order; `uq_orders_cart_id` refuses four of them with a 500 | `test_concurrent_retries_of_one_cart_make_one_order` |
| `AND redeemed_at IS NULL` | Both checkouts redeem the coupon; `uq_orders_coupon_code` refuses the second with a 500 | `test_concurrent_checkouts_redeem_a_coupon_once` |

The decrement is relative (`UPDATE products SET stock = stock - quantity`), as the design specified, never a number worked out from the stock read earlier. The first version of checkout wrote the worked-out number. With the lock that is correct, but without it the five writes overwrote each other, `CHECK stock >= 0` never fired, and all five orders were placed for one unit. With the relative write, every row in this table ends in refused requests instead of bad data. `test_stock_write_is_relative_so_a_stale_read_cannot_oversell` fails if the write goes back to a worked-out number. The race tests were run against each of these broken versions and failed, so they test the locks and not the timing.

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

The full list of codes and their HTTP statuses is `ErrorCode` and `HTTP_STATUS` in `app/domain/errors.py`. The OpenAPI page at `/docs` lists the codes each endpoint can return.

- **One shape for every error:** `{"error": {"code", "message", "details"}}`. That includes validation errors, unknown routes (404) and wrong methods (405), which FastAPI would otherwise return as `{"detail": ...}`, and unexpected failures (500 `INTERNAL_ERROR`), which would otherwise be plain text. A client needs one parser.
- **A 500 says nothing about the cause.** Its message is fixed and its `details` are empty, so no internal information (SQL, file paths, secrets) leaks to a client. The traceback still goes to the server log.
- **`code` is the contract.** Codes are stable upper-case names in `ErrorCode` (`app/domain/errors.py`). `message` is for people and can change. `details` carries what a client needs to act, such as `requested` and `available` for `INSUFFICIENT_STOCK`.
- **The status says what kind of failure it is.** 404: the id in the path does not exist. 422: the input can never be valid as sent. 409: the input is valid, but conflicts with the current state (out of stock, cart already checked out), so it may succeed later. The mapping from code to status is one table, `HTTP_STATUS`, next to the codes.
- **Services raise, `main.py` translates.** A service raises `DomainError(code, message, details)`, and one exception handler turns it into the response. Services know nothing about HTTP, and routes have no error handling of their own.
- **Errors are checked in a fixed order**, so a request with two problems always gets the same code. For a cart change: validation, then cart exists, then cart is open, then product exists, then stock.
- **Validation is strict where it matters.** `quantity` must be a JSON integer: `true`, `"2"` and `1.5` are refused instead of being read as 1 or 2. Product ids are limited to the `BIGINT` range, so a huge id is a 422 instead of a database error.
- **OpenAPI shows the real shape.** Each route declares its codes through `error_responses()`, which also replaces FastAPI's default 422 schema.

Rejected: plain FastAPI `HTTPException(detail=...)`. Its 422 shape is different from the 4xx shape. Its codes would be free text spread across routes, with no single list for clients or tests.

## Implemented and deferred

**Implemented.** Every endpoint the brief asks for, plus a coupon list and an admin product change:

- Products, carts (create, view, set an item, remove an item), checkout with an optional coupon and an optional expected subtotal, and order lookup.
- Admin: coupon generation by milestone, coupon list, the summary report, price and stock changes, and the coupon settings (`GET /admin/config`).
- A reviewer UI at `/ui/` that runs each requirement of the brief as a check and shows the evidence (see "A reviewer UI").
- One error shape with a stable code for every failure, listed in `app/domain/errors.py` and on the OpenAPI page at `/docs`.
- Tests against a real Postgres, including race tests for oversell, checkout retries, coupon redemption, coupon generation and restocks, a rollback test, a report snapshot test and order snapshot tests. Each race test was run once against a version with its lock removed, and failed.
- A load test (`make load`, `scripts/load_test.py`) that fires hundreds of checkouts, retries, lost responses, coupon redemptions and restocks at once at a running server with one or more workers, then checks every invariant through the API. Every invariant held in every run, up to 12 workers and 500 concurrent carts.

**Deferred on purpose.** Each of these is real work that the brief does not need, and each would add code that has to be explained:

| Deferred | Why it can wait | What it would take |
|---|---|---|
| Payments | The brief allows treating a committed checkout as paid | Orders start `PENDING`; stock and coupon are held until the provider confirms or the hold expires (see "No payment step") |
| Stock reservation in carts, and cart expiry | Stock is checked at checkout under a lock, so it cannot oversell without it | A `reserved` column or table, an expiry time, and a job that releases expired holds |
| Authentication, and admin authorisation | The brief says it is not needed | An auth layer in front of `/admin`; carts tied to a customer instead of "holding the id" |
| Coupon expiry, per-customer coupons, minimum order value | Not in the brief | Columns on `coupons` and checks in `_redeem_coupon` |
| Order cancellation and refunds | No such operation in the brief, so the order count only rises | A rule for what a cancellation does to milestones, stock and a used coupon |
| A list of open milestones | The admin can work them out from the report and the coupon list | An `open_milestones` field in the report, or `GET /admin/milestones` |
| Listing orders, and paging the coupon list | Not required; the lists are small here | `GET /orders` with a cursor, and a cursor on `GET /admin/coupons` |
| Timeouts on lock waits and pool waits in the app | Requests wait on locks held for milliseconds; the tests set `lock_timeout`; the load test answered every request once the pools fit | `lock_timeout` and `statement_timeout` on the app engine, and a 503 code for a lock, statement or pool timeout |
| CI | Runs locally with `make test` | A GitHub Actions job with a Postgres service |

## Multiple instances and production scale

**Several app instances work as they are.** The app keeps no state between requests. Every rule is enforced by Postgres: row locks, the guarded updates, the advisory lock, and the unique and check constraints. These work the same whichever instance a request reaches, because they all meet in one database. A retry that lands on a different instance waits on the same cart lock and gets the same order. The advisory lock is per database, not per process, so coupon generation stays one at a time across instances. An in-memory store would not have this property; that is why it was not used.

**What changes with production load:**

- **Connections.** Each instance holds a pool, and every waiting request holds a connection. The load test hit this first: 8 workers with default pools opened more connections than Postgres allows, and requests failed with 500s (see "Each worker gets a connection budget"). Size the pools so that all instances together stay under `max_connections`, and put a pooler (PgBouncer, transaction mode) in front of Postgres. Transaction mode is safe here because the code uses only transaction-scoped locks (`FOR UPDATE`, `pg_advisory_xact_lock`), never session-level ones.
- **Timeouts.** Set `lock_timeout` and `statement_timeout` on the app engine, so a stuck transaction makes a request fail fast with a clear code instead of tying up workers.
- **Hot products.** Every checkout of one product waits on that product's row. That is what makes the last unit safe, and because the transaction is short, one row can serve many checkouts a second. A flash sale on one item would need more: shorter transactions, a reservation step that takes stock with one guarded `UPDATE` and fails fast, or stock split across several rows.
- **The report.** It reads every order. At scale it would run on a read replica (a repeatable read snapshot works there too) or read totals kept per day and per product, written by checkout or by a job.
- **Counting orders for milestones.** Generation counts all orders. With many orders, keep a counter row, updated in the checkout transaction, and read it under the advisory lock.
- **Many regions or shards.** The milestone rule depends on one global order count, and the stock rule on one row per product. Both need a single primary. Sharding carts and orders by customer would work only with a separate global counter and inventory service, which is a different design.
- **Retries from clients and load balancers.** Checkout is already safe to retry because the cart is the key. A client that loses the cart id cannot recover it; with accounts, a customer's open carts could be listed.

## AI use

Claude Code was used for most of the typing: scaffolding the project, drafting the low-level design, writing the code and tests, and drafting these documents. The work went in a fixed order: the business rules in the design were reviewed and approved before any endpoint code, each feature was planned and the plan approved before code, and every commit was reviewed. `CLAUDE.md` records the rules the AI had to follow. The most important of them is that a race test must be run once with its lock removed and must fail, because a race test that passes either way proves nothing.

That rule caught or prevented real mistakes:

- **A coupon race test that could not fail.** The first idea for testing concurrent coupon generation used one open milestone and expected one 201 and one 409. Without the advisory lock, the unique constraint would produce the same result, so the test would pass with the lock removed. It was rejected for a test with two open milestones, where the correct result is two coupons, and a run without the lock was checked to fail.
- **A generation endpoint that was not safe to retry.** The first coupon generation design, drafted with AI and approved, let the server pick the oldest open milestone. While listing the deferred work, it turned out that a retry after a lost response would make a second coupon, for the next milestone. The design was changed so the admin names the milestone, which works as the request's key (see "The admin names the milestone").
- **An approved rule that was wrong.** The approved LLD mapped a unique violation on a milestone to `409 NO_ELIGIBLE_MILESTONE` (a code since removed). When the generation code was planned, this turned out to give a false answer when another milestone is open. It was changed to a 500 backstop, and the LLD diagram was updated.
- **A test that tested itself.** A first draft of the "report cannot write" test set the read-only option itself and then checked that it was set, which never touched the report code. It was rewritten to slip a write into the real report and expect it to fail, and a run with the setting removed confirmed that the test catches it.
- **A backstop that backed nothing up.** The first checkout wrote the new stock as a number worked out in Python (`1 - 1 = 0`), not as `stock - 1` as the LLD says. With the product lock that is correct, so every test passed, and the docs listed `CHECK stock >= 0` as the database backstop for oversell. A review that removed the lock found five orders for one unit with the stock at 0: the check could never fire. The write was made relative, a run without the lock now ends with one order and four refused requests, and a test fails if the write goes back.
- **A load test that could not see what it was meant to test.** The first draft simulated a lost response with a 5 ms client timeout. Under load the timeout never fired, because the reply was already buffered when httpx checked the deadline, and the run reported "0 orders placed by an abandoned request". It was replaced with a raw socket that sends the checkout and hangs up. The same draft counted every refused request as a broken stock invariant. When 8 workers ran out of database connections, it reported wrong stock, though the stock was exactly right for the orders that succeeded. The checks were split into correctness (computed from what succeeded) and availability. That split is what showed the failures were a capacity limit and not a bug.
- **An error contract that would have broken.** The LLD had checkout list every short line in `INSUFFICIENT_STOCK`, but the cart endpoint already used a flat shape, and the error model promises one shape per code. The conflict was raised and decided before the checkout code: one list shape for both routes.

- **A UI for the wrong user.** The first round of UI designs, drawn as mockups before any code, was organised around shopping or endpoints: a storefront, a request console, and a page of race scenarios. The redirect was that the user is the reviewer, who wants to check the submission against the brief. The second round was organised by the brief's requirements, and that one was built.

Generated code was also checked by running it, not only by tests: the checkout and admin flows were run with curl against the dev server, and the report was checked by hand against the orders.

## The next two hours

What to examine first, in order:

1. **Finding the open milestones.** The admin now has to work out which milestone to ask for. Check how awkward that is in practice, and add `open_milestones` to the report if it is.
2. **Lock, statement and pool timeouts.** Set `lock_timeout` and `statement_timeout` on the app engine, and give a timeout (including a request that waits too long for a pooled connection) a `503` with its own code instead of a `500`. Test that a request waiting on a held lock fails cleanly instead of hanging.
3. **PgBouncer in the load test.** Add PgBouncer in transaction mode to `compose.yaml`, then rerun the load test with more workers than direct connections allow. This confirms that the transaction-scoped locks work through the pooler.
4. **CI.** A GitHub Actions job that starts Postgres and runs `make lint` and `make test`, so the race tests run on every change.
5. **Order cancellation semantics.** Not built, but it is the first business rule a reviewer is likely to ask to change. Write down what a cancellation does to stock, to a redeemed coupon, and to milestones that were already rewarded.
