# Decisions

This file records the design decisions, written as each one was made. Every endpoint, with its request and response models and error codes, is on the OpenAPI page at `/docs`.

## Invariants

| Invariant | Database backstop | Service enforcement |
|---|---|---|
| No oversell: stock never goes below zero | `ck_products_stock_not_negative`; the decrement is relative (`stock = stock - quantity`) | `services/checkout.py`: product rows locked `FOR UPDATE` in id order, stock checked under the lock |
| A cart becomes at most one order, even on retry | `uq_orders_cart_id` | `services/checkout.py`: cart row lock, then status check; a retry gets the existing order |
| A coupon is redeemed at most once, even under a race | `uq_orders_coupon_code` | `services/checkout.py`: guarded `UPDATE ... WHERE redeemed_at IS NULL` |
| A milestone gets at most one coupon | `uq_coupons_milestone_order_count` | `services/coupons.py`: advisory lock; a milestone that has its coupon returns it |
| Order totals are exact and never negative | `ck_orders_total_matches`, `ck_orders_discount_range` | `domain/pricing.py`: integer cents, discount rounded down once |
| Past orders ignore later product changes | `order_items` copies name and price; `ck_order_items_line_total_matches` | `services/checkout.py`: checkout copies each line |
| A failed checkout changes nothing | One transaction per checkout | `services/checkout.py`: every write is in one `session.begin()` |
| The report is read-only and reconciles | Totals add up by constraint | `services/reports.py`: one `REPEATABLE READ, READ ONLY` transaction |
| Restocks and price changes never lose an update | `ck_products_stock_not_negative` | `services/catalog.py`: one guarded `UPDATE ... SET stock = stock + change` |
| Invalid products or quantities never enter a cart | `ck_cart_items_quantity_positive`, foreign key to `products` | `services/carts.py`: strict int above 0, product must exist, quantity checked against stock |
| A checked-out cart never changes | none | `services/carts.py`: cart row locked, then status checked |
| Each failure has its own code | not applicable | `domain/errors.py`, one JSON shape from `app/main.py` |

`tests/test_schema.py` writes a row that breaks each rule above and asserts that the named constraint rejects it.

## Decision: Postgres, with constraints as a backstop

**Context:** The brief grades correctness under retries and concurrent checkouts. Something must serialise competing writes to the same stock, cart and coupon.

**Options considered:** (1) in-memory store with Python locks; (2) SQLite; (3) Postgres with row locks plus CHECK and UNIQUE constraints.

**Choice:** Postgres 17, run locally in Docker.

**Why:** Row locks and transactions are what production uses, so the story does not change with several app instances. Constraints catch a service bug before it becomes bad data. An in-memory store works in one process only; SQLite locks the whole database per write and would hide races.

**Consequences:** Running the service and tests needs Docker (`make setup` handles it). Tests are slower but exercise the real locking.

## Decision: Money as integer cents

**Context:** Prices, discounts and totals must be exact, and the report must reconcile to the cent.

**Options considered:** `float`; `Decimal` with `NUMERIC`; integer cents with `BIGINT`.

**Choice:** Integer cents in the database, Python and the API.

**Why:** Integer math is exact, so only the discount needs a rounding rule, written once in the pricing module. `Decimal` is also exact but easy to mix with `float` by accident, and adds nothing for one currency.

**Consequences:** The API returns integer cents (`unit_price_cents: 2500`); clients format them. More currencies would need a currency column (out of scope).

## Decision: Orders copy each line at checkout

**Context:** An order must explain what was bought and how its total was reached, even after a product changes.

**Options considered:** Join `order_items` to `products`; or copy name and unit price into `order_items` and store subtotal, coupon, percent, discount and total on `orders`.

**Choice:** Copy. `order_items` has `product_name`, `unit_price_cents`, `quantity`, `line_total_cents`. `orders` has `subtotal_cents`, `coupon_code`, `discount_percent`, `discount_cents`, `total_cents`.

**Why:** A join would let a price change rewrite history. Storing the full calculation lets the report add up stored numbers instead of recalculating.

**Consequences:** Duplicated data, on purpose. CHECK constraints keep it consistent (`line_total = price x quantity`, `total = subtotal - discount`).

## Decision: The cart is the idempotency key for checkout

**Context:** A client may retry a checkout after a timeout. The retry must not create a second order or take stock twice.

**Options considered:** (1) an `Idempotency-Key` header with a table of stored responses; (2) the cart: one cart becomes at most one order.

**Choice:** The cart, enforced by `UNIQUE orders.cart_id`. Checkout locks the cart row first; if the cart is already checked out, it returns the existing order.

**Why:** The brief already says a cart is checked out at most once, so its id is a natural key and the client needs no separate one. A header key needs its own table, expiry and body comparison for the same guarantee.

**Consequences:** A retry gets the same order back. The same cart with a different coupon gets `409 CART_ALREADY_CHECKED_OUT`. Reopenable carts would break this.

## Decision: Coupons are rows with a unique milestone

**Context:** Each nth order makes one coupon available. Generation must not create two coupons for one milestone, and a coupon is redeemed at most once.

**Options considered:** A counter on a settings row; a `coupons` table with a unique `milestone_order_count` (n, 2n, 3n, ...).

**Choice:** A `coupons` table. `percent_off` is copied from `x` at creation; `redeemed_at` is NULL while available; `orders.coupon_code` is unique, the hard guarantee of one redemption.

**Why:** Unique columns make "one coupon per milestone" and "one order per coupon" true whatever the code does. Copying the percent keeps existing coupons unchanged when `x` changes.

**Consequences:** Coupons never expire and are not tied to a customer (no accounts in the brief). Codes are stored upper case (`ck_coupons_code_upper_case`); lookups upper-case the input.

## Decision: Seed data is a command, not a migration

**Context:** The brief asks for at least five products, one with limited stock, and repeatable setup.

**Options considered:** A data migration; seeding at app start; a `make seed` command.

**Choice:** `make seed` runs `app/seed.py`, inserting products only when `products` is empty. `make setup` and `make db-reset` call it.

**Why:** Sample data in a migration would reach the test database and any production database. Seeding at startup writes on every start and gives tests products they did not create. A command that does nothing on a second run is safe to repeat.

**Consequences:** One extra step, which `make setup` includes. Two simultaneous seed runs could both see an empty table; acceptable for a manual dev command.

## Decision: No payment step; a committed checkout counts as paid

**Context:** The brief needs no real payments; it says to treat a successful checkout as paid, or add a small fake, and explain.

**Options considered:** (1) no payment step: the commit is the payment; (2) a `PaymentGateway` fake called inside checkout; (3) reserve stock and coupon, call the provider, then confirm or release.

**Choice:** Option 1.

**Why:** A fake that always succeeds proves nothing. One that can fail only shows what the transaction already guarantees: an error before commit rolls back stock, coupon and order (`test_a_failure_after_the_coupon_is_redeemed_rolls_everything_back`). A real provider cannot be called inside a transaction: it would hold row locks across a network call, and a timeout would leave the payment unknown. That needs option 3, with reservations, expiry and a recovery job, far beyond the brief.

**Consequences:** An order means "placed and paid"; no status column. Real payments would use option 3: orders start `PENDING`, stock and coupon are held until confirmed or expired, and the order id is the provider's idempotency key.

## Decision: `INSUFFICIENT_STOCK` lists every short line

**Context:** Adding an item checks one product; checkout checks every line, and several can be short. The error model promises one `details` shape per code.

**Options considered:** (1) flat `{product_id, requested, available}`, first short line only; (2) a list on both routes, `details.items: [{product_id, requested, available}, ...]`; (3) a separate checkout code.

**Choice:** Option 2. A cart change returns a one-entry list.

**Why:** Option 1 makes a client fix one line at a time. Option 3 splits one meaning into two codes.

**Consequences:** The cart-change shape changed before anyone used it. For the same reason `CART_ALREADY_CHECKED_OUT` carries `order_id` and `cart_id` on every route.

## Decision: The admin names the milestone, which makes generation safe to retry

**Context:** The first `POST /admin/coupons` took no body and made the coupon for the oldest open milestone. If the response was lost after commit, a retry made the coupon for the *next* milestone: one request, two coupons.

**Options considered:** (1) the server chooses, plus an `Idempotency-Key` stored on the coupon (new unique column); (2) the admin names the milestone, which is the key.

**Choice:** Option 2. `{"milestone_order_count": 10}` is required.

**Why:** Same idea as checkout: the request carries a natural key that already has a unique constraint, so no new column or header. Every request is safe to retry, and intent is explicit.

**Consequences:** The admin must know which milestones are open: multiples of `n` up to the report's order count, minus those in the coupon list. Errors: `422 INVALID_MILESTONE` (not a multiple of `n`), `409 MILESTONE_NOT_REACHED` (too few orders). Milestones can be claimed in any order. The existing-coupon lookup comes first, so a retry gets its coupon even if `n` changed. `NO_ELIGIBLE_MILESTONE` no longer exists.

## Decision: An advisory lock serialises coupon generation

**Context:** Two admins, or a request and its retry, can ask for the same milestone at once; both find no coupon and both insert.

**Options considered:** (1) rely on the unique constraint: catch the violation, roll back, read the winner's coupon in a new transaction; (2) serializable isolation with a retry loop; (3) lock a counter row; (4) a transaction-level advisory lock (`pg_advisory_xact_lock`) taken first, then the reads, at read committed.

**Choice:** Option 4, with the unique constraint as backstop.

**Why:** Option 1 needs a catch, rollback and second transaction; option 2 a retry loop; option 3 a table that exists only to be locked. The advisory lock is one line, released at commit or rollback, and blocks nothing else (checkouts never take it). At read committed the second request's lookup starts after the first commits, so it finds the coupon. At repeatable read the snapshot would predate the wait and this would break.

**Consequences:** Generation runs one at a time, fine for an admin action. `test_concurrent_requests_for_one_milestone_make_one_coupon` sends three requests: one 201, two 200 with the same coupon. With the lock removed and the requests held before their insert: one 201 and two 500s from the unique constraint. One coupon, but retries failed instead of getting it. The violation stays a 500 because with the lock it can only mean a bug.

## Decision: The report reads one REPEATABLE READ, READ ONLY snapshot

**Context:** The report runs several queries (order totals, sales per product, coupon counts). It must reconcile and never change anything, while orders commit around it.

**Options considered:** (1) read committed; (2) one query computing everything; (3) a `REPEATABLE READ, READ ONLY` transaction; (4) running totals updated by each checkout.

**Choice:** Option 3.

**Why:** At read committed an order committing between two queries is counted by one and not the other, so gross and per-product revenue disagree. Option 2 is one hard-to-check query over four tables. Option 4 adds a write to every checkout and a second copy of the numbers. At repeatable read every query sees the first query's snapshot. `READ ONLY` makes Postgres refuse any write and takes no locks, so checkouts are not slowed.

**Consequences:** Exact as of the first query; an order committing during the report shows up in the next. `test_report_reads_one_snapshot_while_an_order_commits` commits a checkout between the first and second query (it fails at read committed). `test_report_transaction_refuses_writes` slips a write into the report and gets a 500 with nothing changed. The report reads every order each time; at scale, use a replica or per-day totals.

## Decision: Each worker gets a connection budget that fits under Postgres max_connections

**Context:** The load test (`make load`, `scripts/load_test.py`) ran 1 to 12 workers against one Postgres with `max_connections = 100`. Each worker's pool is 5 + 10 overflow by default: up to 120 connections at 8 workers, 180 at 12. At 200+ concurrent checkouts Postgres refused connections and hundreds of requests got a 500, though no invariant broke.

**Options considered:** (1) raise `max_connections` (only moves the limit); (2) a configurable pool per worker, keeping `workers x (pool + overflow)` under `max_connections`; (3) PgBouncer in transaction mode.

**Choice:** Option 2, with option 3 as the production step.

**Why:** Two settings (`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`) and one rule. When pools fit, excess requests wait for a connection instead of failing: 8 workers at 8 + 2 and 12 workers at 6 + 0 answered every request at 500 concurrent carts. Option 3 is another service, and option 2 is still needed behind it.

**Consequences:** Defaults stay 5 + 10, which fits up to 6 workers; the README states the rule. A wait past SQLAlchemy's 30 s pool timeout still gets a 500; it should be a 503 with its own code (see "The next two hours").

## Decision: A reviewer UI that runs the brief's requirements as checks

**Context:** Checking the service by curl or `/docs` takes about 19 calls and 7 hand-copied ids to see one coupon redeemed, and races need several terminals. A frontend earns little credit, so it is worth building only if it makes the graded part easy to check.

**Options considered:** (1) a storefront with a live admin ledger; (2) a console like `/docs` that remembers ids; (3) the brief's requirements as checks, each with a Run button and evidence; (4) a separate React/Vite app.

**Choice:** Option 3: plain HTML and JavaScript in `frontend/`, served at `/ui/`, plus a read-only `GET /admin/config` for `n` and `x`.

**Why:** A reviewer marks against the brief, so there is one check per requirement, showing requests, responses, numbers before and after, the proving pytest and the section here. Options 1 and 2 are organised around shopping or endpoints. Serving from the API means one origin: no CORS, no build step. The page needs `n`, which a browser cannot read from the server's environment.

**Consequences:** Checks write to the server's database but compare numbers before and after their own requests; `make db-reset` gives a fresh start. A browser race cannot force overlap inside the server, so the page says a rule "held" and names the lock-holding test as proof. The checks were run against a server with a deliberate bug (a retried checkout answering 201) and the retry check failed.

## Ambiguities and chosen semantics

The brief leaves these open. Each rule is what the service implements.

**Carts and prices**

- **Price changes after an item is added.** The cart stores only product and quantity; viewing shows current prices and checkout charges the price at commit. A client can send `expected_subtotal_cents`; on a mismatch, `409 PRICE_CHANGED` shows both amounts and nothing is charged.
- **Stock changes after an item is added.** Adding checks stock but reserves nothing; the real check is at checkout under a lock (`409 INSUFFICIENT_STOCK`, per-product detail). Reserving would let abandoned carts block buyers, and there is no cart expiry.
- **Setting an item.** `PUT /carts/{id}/items/{product_id}` sets the exact quantity, so repeating it is harmless. Quantity 0 or less is a validation error; removal is `DELETE`, and removing an absent item succeeds so a retried delete does not fail.
- **A checked-out cart** is read-only (`409 CART_ALREADY_CHECKED_OUT`). Carts never expire. An **empty cart** cannot be checked out (`422 CART_EMPTY`).

**Checkout retries**

- **Same cart again.** Same coupon (or none on both): a retry, `200` with the existing order. Different coupon: `409 CART_ALREADY_CHECKED_OUT` with the order id. A retry ignores `expected_subtotal_cents`; the order records what was charged.

**Coupons**

- **Which orders count.** Every placed order, including those using a coupon; failed checkouts do not. No cancellations exist, so the count only rises.
- **Which milestone a request rewards.** The admin names it; missed milestones can be claimed later, in any order. Asking again returns the existing coupon with 200.
- **Changing x.** Each coupon keeps its percent; a new `x` applies to later coupons only.
- **Changing n.** Milestones use the current `n`; existing coupons keep theirs. If `n` goes from 5 to 3 after coupons 5 and 10 exist, milestones 3, 6 and 9 become claimable. This is a config change and restart, the brief is silent, and the rule never takes back a coupon.
- **Who can use a coupon.** Anyone with the code, once; no expiry. Codes are random, stored upper case, matched case-insensitively.
- **Unknown versus used.** Unknown: `422 COUPON_NOT_FOUND`. Redeemed: `409 COUPON_ALREADY_REDEEMED`. A failed checkout leaves its coupon available, because redemption rolls back with it.

**Admin**

- No authentication; every `/admin` endpoint is an administrator operation.
- **The report** counts placed orders only and lists every product, including unsold ones, by current name (orders keep the name they sold under). **Gross revenue** is the sum of order subtotals; **net revenue** the sum of totals; both come from stored order numbers.
- **A stock change is an amount** (`stock_change: 5` or `-2`), so two admins each restocking 5 get +10. A change taking stock below 0 is refused (`409 STOCK_WOULD_GO_NEGATIVE`) and nothing changes, not even a price sent in the same request.
- **A price change** affects open carts at once, never placed orders.

## Transaction, concurrency and idempotency strategy

**One transaction per request.** Each service function wraps its work in one `with session.begin():`. Checkout reads the cart, checks stock, redeems the coupon, writes the order and lines, takes stock and closes the cart in it. Any error before commit rolls everything back.

**Read committed, plus explicit row locks.** Every row checkout decides on is locked first. Serializable would also be correct, but losers would fail and need a retry loop; with locks a loser waits and then gets a clear answer such as `INSUFFICIENT_STOCK`.

**Lock order: cart, then products by id, then the coupon.** Every transaction takes locks in this order, so two can never wait on each other.

1. **Cart row** (`FOR UPDATE`). Item edits take it too. A retry or second tab waits, then sees `CHECKED_OUT`; an edit cannot change items while checkout reads them.
2. **Product rows**, `ORDER BY id FOR UPDATE`. Carts sharing products queue on the lowest id instead of deadlocking; the check and decrement happen under the lock, so whoever locks first gets the last unit.
3. **Coupon row**, via `UPDATE coupons SET redeemed_at = now() WHERE code = ? AND redeemed_at IS NULL`. A second checkout waits on the row; when the first commits, Postgres re-checks the `WHERE`, matches nothing, and the second gets `COUPON_ALREADY_REDEEMED`. If the first rolls back, the second gets the coupon.

**Idempotency comes from the cart.** A retry waits on the cart lock, sees it checked out, and gets the existing order with `200` instead of `201`; no stock is taken. The client simply resends the request.

**Constraints are the backstop.** If a lock were missing, constraints turn the bug into a failed request instead of bad data:

| Removed | What happens | Test that fails |
|---|---|---|
| `FOR UPDATE` on products | Five checkouts read stock 1 and pass the check; the relative decrement takes stock to -1 for four, `CHECK stock >= 0` refuses them with a 500; one order is placed | `test_concurrent_checkouts_never_oversell` |
| `FOR UPDATE` on the cart | Retries all insert an order; `uq_orders_cart_id` refuses four with a 500 | `test_concurrent_retries_of_one_cart_make_one_order` |
| `AND redeemed_at IS NULL` | Both checkouts redeem; `uq_orders_coupon_code` refuses the second with a 500 | `test_concurrent_checkouts_redeem_a_coupon_once` |

The decrement is relative, never a number worked out from an earlier read. The first version wrote the worked-out number: correct with the lock, but without it five writes overwrote each other, `CHECK stock >= 0` never fired, and five orders were placed for one unit. `test_stock_write_is_relative_so_a_stale_read_cannot_oversell` fails if that returns. Each race test was run against its broken version and failed.

**How the race tests force overlap.** The test holds the contested lock on its own session, starts the requests in threads, waits until Postgres reports all of them blocked, then commits to release them together. They run concurrently on the server's thread pool because routes are sync `def`.

**A stale identity map would break this.** If checkout loaded `Product` objects before the locking `SELECT`, that query would return cached objects with pre-lock stock. Checkout therefore reads only ids and quantities from `cart_items`, and the locking `SELECT` uses `populate_existing`.

## Money and rounding rules

All money math is in [app/domain/pricing.py](app/domain/pricing.py): pure functions on integer cents, no database, no floats.

- **Amounts** are integer cents everywhere (`BIGINT`, `int`, `*_cents` fields).
- **Line total** = `unit_price_cents * quantity`; **subtotal** = sum of line totals. Both exact.
- **Discount** = `subtotal_cents * percent // 100`. The only rounding in the system: down to a whole cent, once, on the whole order, not per line.
- **Total** = `subtotal_cents - discount_cents`.
- **Floats are refused.** Each function raises `TypeError` for a float or bool.

Why round down: the customer never pays more than the exact discounted price, the error is under one cent, and with `percent <= 100` the total can never be negative. One rounding step per order is one number to explain.

Example: a $19.99 order with a 10% coupon. The exact discount is $1.999, so the customer gets $1.99 off and pays $18.00.

`tests/test_pricing.py` compares the discount with exact rational math for every percent 1 to 100 and many subtotals. It fails for half-up rounding, rounding up, and float math.

## Error model

Codes and statuses are `ErrorCode` and `HTTP_STATUS` in `app/domain/errors.py`; `/docs` lists the codes per endpoint.

- **One shape for every error:** `{"error": {"code", "message", "details"}}`, including validation errors, unknown routes (404), wrong methods (405) and unexpected failures (500 `INTERNAL_ERROR`). A client needs one parser.
- **A 500 says nothing about the cause.** Fixed message, empty `details`; the traceback goes to the server log.
- **`code` is the contract.** Stable upper-case names; `message` is for people; `details` carries what a client needs to act (such as `requested` and `available`).
- **Status tells the kind of failure.** 404: the path id does not exist. 422: the input can never be valid. 409: valid input that conflicts with current state, so it may succeed later.
- **Services raise, `main.py` translates.** A service raises `DomainError(code, message, details)` and one handler builds the response; routes have no error handling.
- **A fixed check order**, so two problems always give the same code. For a cart change: validation, cart exists, cart open, product exists, stock.
- **Strict validation.** `quantity` must be a JSON integer (`true`, `"2"`, `1.5` are refused). Product ids are limited to `BIGINT` range, so a huge id is a 422, not a database error.
- **OpenAPI shows the real shape.** Routes declare their codes through `error_responses()`, which also replaces FastAPI's default 422 schema.

Rejected: plain `HTTPException(detail=...)`. Its 422 shape differs from other 4xx shapes and its codes would be free text with no single list.

## Implemented and deferred

**Implemented.** Every endpoint the brief asks for, plus a coupon list and an admin product change: products, carts, checkout (optional coupon and expected subtotal), order lookup; admin coupon generation, coupon list, report, price and stock changes, `GET /admin/config`; the reviewer UI at `/ui/`; one error shape. Tests run against real Postgres, including race tests for oversell, checkout retries, coupon redemption, coupon generation and restocks, plus rollback, report snapshot and order snapshot tests; each race test was run once with its lock removed and failed. A load test (`make load`) fires hundreds of concurrent checkouts, retries, lost responses, redemptions and restocks at a running server and checks every invariant through the API: all held, up to 12 workers and 500 concurrent carts.

**Deferred on purpose.** Each is real work the brief does not need:

| Deferred | Why it can wait | What it would take |
|---|---|---|
| Payments | Brief allows a committed checkout to count as paid | `PENDING` orders; stock and coupon held until confirmed or expired |
| Stock reservation in carts, cart expiry | Stock is checked at checkout under a lock | A reserved column or table, an expiry time, a release job |
| Authentication, admin authorisation | Not needed per the brief | Auth in front of `/admin`; carts tied to a customer |
| Coupon expiry, per-customer coupons, minimum order | Not in the brief | Columns on `coupons`, checks in `_redeem_coupon` |
| Cancellation and refunds | No such operation in the brief | Rules for milestones, stock and a used coupon |
| Open-milestone list | Derivable from report and coupon list | `open_milestones` in the report |
| Order listing, coupon paging | Lists are small | `GET /orders` with a cursor; a cursor on `GET /admin/coupons` |
| Lock and pool timeouts | Locks last milliseconds; load test passed once pools fit | `lock_timeout`, `statement_timeout`, a 503 code |
| CI | Runs locally with `make test` | GitHub Actions with a Postgres service |

## Multiple instances and production scale

**Several app instances work as they are.** The app keeps no state between requests; every rule is enforced by Postgres (row locks, guarded updates, the advisory lock, constraints), which behave the same whichever instance a request reaches. A retry on another instance waits on the same cart lock and gets the same order, and the advisory lock is per database. An in-memory store would not have this property.

**What changes with production load:**

- **Connections.** Size pools so all instances stay under `max_connections`, and put PgBouncer (transaction mode) in front. That is safe here because the code uses only transaction-scoped locks.
- **Timeouts.** Set `lock_timeout` and `statement_timeout` so a stuck transaction fails fast with a clear code.
- **Hot products.** Checkouts of one product queue on its row, which makes the last unit safe; short transactions let one row serve many a second. A flash sale would need a reservation step with one guarded `UPDATE`, or stock split across rows.
- **The report.** Run it on a read replica (repeatable read works there) or read per-day and per-product totals.
- **Milestone counting.** Keep a counter row updated in the checkout transaction and read it under the advisory lock.
- **Regions or shards.** The milestone rule needs one global order count and stock one row per product, so both need a single primary; sharding by customer would need a global counter and inventory service, a different design.
- **Lost cart ids.** Checkout is safe to retry, but a client that loses the cart id cannot recover it; with accounts, open carts could be listed.

## AI use

Claude Code did most of the typing: scaffolding, drafting the low-level design, code, tests and these documents. Business rules were reviewed before any endpoint code, each feature's plan was approved before code, and every commit was reviewed. `CLAUDE.md` holds the AI's rules; the key one is that a race test must be run once with its lock removed and must fail, since a race test that passes either way proves nothing.

That rule caught or prevented real mistakes:

- **A coupon race test that could not fail.** The first idea used one open milestone and expected one 201 and one 409, which the unique constraint also produces without the lock. It was replaced by a test with two open milestones (correct result: two coupons), checked to fail without the lock.
- **A generation endpoint that was not safe to retry.** The approved design let the server pick the oldest open milestone; a retry after a lost response would make a second coupon. The admin now names the milestone, which is the key.
- **An approved rule that was wrong.** The LLD mapped a unique violation on a milestone to `409 NO_ELIGIBLE_MILESTONE`, which gives a false answer when another milestone is open. It became a 500 backstop and the LLD was updated.
- **A test that tested itself.** The first "report cannot write" test set the read-only option itself and checked it was set. It was rewritten to slip a write into the real report; a run with the setting removed confirmed it catches that.
- **A backstop that backed nothing up.** The first checkout wrote stock as a Python-computed number, not `stock - 1` as the LLD says. With the lock all tests passed, yet the docs named `CHECK stock >= 0` as the oversell backstop. A review that removed the lock found five orders for one unit with stock 0. The write is now relative, and a test fails if it reverts.
- **A load test that could not see what it tested.** It simulated a lost response with a 5 ms client timeout that never fired under load; a raw socket that sends the checkout and hangs up replaced it. It also counted every refused request as broken stock; splitting checks into correctness and availability showed the 8-worker failures were a connection limit, not a bug.
- **An error contract that would have broken.** The LLD had checkout list every short line while the cart endpoint used a flat shape. It was settled before the checkout code: one list shape for both routes.
- **A UI for the wrong user.** The first mockups were built around shopping or endpoints. The redirect was that the user is the reviewer, so the second round was organised by the brief's requirements, and that one was built.

Generated code was also run, not only tested: checkout and admin flows with curl against the dev server, and the report checked by hand against the orders.

## The next two hours

In order:

1. **Open milestones.** The admin must work out which milestone to request. If that is awkward, add `open_milestones` to the report.
2. **Timeouts.** Set `lock_timeout` and `statement_timeout` on the app engine, and make a timeout (including a long pool wait) a `503` with its own code. Test that a request blocked on a held lock fails cleanly.
3. **PgBouncer in the load test.** Add it in transaction mode to `compose.yaml` and rerun with more workers than direct connections allow, to confirm the locks work through the pooler.
4. **CI.** GitHub Actions with Postgres, running `make lint` and `make test`, so race tests run on every change.
5. **Cancellation semantics.** Not built, but the rule a reviewer is likeliest to change. Write down what a cancellation does to stock, a redeemed coupon, and milestones already rewarded.
