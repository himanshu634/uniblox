# System design: the concepts this service uses, and why

[LLD.md](LLD.md) shows how the service is built. [DECISIONS.md](../DECISIONS.md) records each choice and the options it beat. This file is the layer under both: the general system-design concepts the service relies on, where each one is in the code, and what would go wrong without it. The last sections list the concepts left out on purpose and the limits of the ones used.

## The one problem behind most of it

Almost every rule in the brief is a **check followed by a write**: stock is enough, so take it; the coupon is unused, so redeem it; the cart is open, so place the order; the milestone has no coupon, so make one. Two requests can both pass the check before either one writes.

```
A: read stock = 1            B: read stock = 1
A: 1 >= 1, continue          B: 1 >= 1, continue
A: write the order           B: write the order      -> two orders, one unit
```

Most concepts below close that gap. The rest limit the damage if a gap is ever left open, or make a retry harmless.

## Concept map

| Concept | Where | What it is for |
|---|---|---|
| Stateless app, one database as the source of truth | whole app | Several instances work without any shared memory |
| Layers: router, service, domain | `app/api`, `app/services`, `app/domain` | HTTP, transactions and money math change for different reasons |
| One transaction per request (atomicity) | every service, `with session.begin()` | A failed checkout changes nothing |
| Read committed + explicit locks | `checkout.py`, `carts.py` | Losers wait and get a clear answer, not a serialization error |
| Pessimistic row lock (`SELECT ... FOR UPDATE`) | cart row, product rows | Close the gap when the decision needs several reads |
| Guarded update (compare-and-set in one statement) | coupon redemption, admin stock change | Close the gap when check and write fit one statement |
| Relative update | `stock = stock - quantity` | No lost update; lets `CHECK stock >= 0` work as a backstop |
| Advisory lock | coupon generation | Close the gap when the check is "no row exists", so there is no row to lock |
| Fixed lock order | cart, products by id, coupon | No deadlocks |
| Constraints as a second line | `app/models.py` | A missed lock becomes a failed request, not bad data |
| Idempotency by natural key | cart id, milestone number | A retry never does the work twice |
| Forward-only states | cart, coupon | Fewer transitions to reason about |
| Snapshots (copying on purpose) | `order_items`, `coupons.percent_off` | History does not change when the catalog or config does |
| Repeatable read, read only | `reports.py` | Several queries see one moment; the report cannot write |
| Integer money, one rounding rule | `app/domain/pricing.py` | Exact, deterministic, never negative |
| Error contract | `app/domain/errors.py`, `app/main.py` | A client branches on a stable code |
| Connection budget | `app/db.py`, `app/domain/config.py` | Overload becomes waiting, not refused connections |
| Forced races, checked by removing the lock | `tests/conftest.py` | A race test that can fail |

## 1. Shape of the system

**Stateless app, state in one place.** The app keeps nothing between requests: no cache, no in-process lock, no counter. Every rule is enforced where all instances meet, in Postgres. A retry that reaches a different worker waits on the same row lock and gets the same answer. An in-memory lock would be correct with one process and silently wrong with two.

**Three layers.** A router turns HTTP into one service call. A service owns one transaction and raises coded errors. The domain layer is pure: money math, error codes, settings. The test for the split is what each layer does not know. Services do not know HTTP status codes. `pricing.py` does not know the database. Routers have no `try` blocks.

**Sync routes on a thread pool.** Routes are plain `def`, so FastAPI runs each on a worker thread and requests really overlap. psycopg calls block, and a blocking call inside an `async def` route would stop the event loop for everyone. Sync code also reads top to bottom, which matters for a transaction someone has to audit. The cost is one thread per request in flight (40 per process by default), which is fine while requests take milliseconds.

**The session is injected.** Services take a `Session` argument and never import the session factory. The tests override `get_session` to point every request at `uniblox_test` without touching service code.

## 2. Transactions

**Atomicity: one transaction per request.** Checkout redeems the coupon, inserts the order and its lines, takes the stock and closes the cart inside one `session.begin()`. An error at any point rolls all of it back. This is what makes "a failed checkout must not consume the coupon" true without any compensation code. `test_a_failure_after_the_coupon_is_redeemed_rolls_everything_back` fails after every write and checks that nothing remained.

**Isolation: read committed, with explicit locks.** Postgres uses MVCC: each statement reads a snapshot, and plain reads never wait for writers. At the default level, read committed, each statement sees everything committed before it started. That alone does not close the check-then-write gap, so the code locks each row it decides on.

Why not serializable, which would close every gap with no lock code? Because the loser of a conflict gets a serialization failure and must be retried by the app. With explicit locks the loser waits a few milliseconds and then gets a domain answer: `INSUFFICIENT_STOCK`, or the existing order. The locks are also visible in the code, so a reader can see what is protected.

**One place needs a different level.** The report runs three queries. At read committed, an order that commits between two of them is counted by one and not the other, so the totals disagree. `REPEATABLE READ` gives all three the snapshot of the first. `READ ONLY` makes Postgres refuse a write, so "the report never changes state" is enforced by the database and not by code review. It takes no locks, so it does not slow checkouts.

## 3. Four ways to close the gap

Each fits a different shape of problem. Picking the smallest one that works is most of the design.

| Tool | Fits when | Used for |
|---|---|---|
| Row lock, then read | The decision needs several rows or several steps | Cart status; stock of every product in the cart |
| Guarded update | Check and write fit one statement on one row | Redeeming a coupon; an admin stock change |
| Relative update | The write depends on the current value | Stock decrement and restock |
| Advisory lock | The check is that a row does **not** exist | One coupon per milestone |

**Row lock (pessimistic locking).** `SELECT ... FOR UPDATE` makes other transactions that want the row wait until this one ends. A waiter then reads the row as the winner left it. Checkout locks the cart first: a retry or a second tab waits there, then sees `CHECKED_OUT`. It then locks every product in the cart, so the stock it checks cannot change before it writes. Pessimistic fits here because conflicts are expected (the last unit of a popular product) and the transaction is short.

The optimistic alternative is a `version` column: read, compute, then `UPDATE ... WHERE version = :seen`, and retry on zero rows. It never waits, but a checkout touches a cart, several products and a coupon, so a retry would redo all of it, and under contention most attempts would be thrown away.

**Guarded update.** `UPDATE coupons SET redeemed_at = now() WHERE code = ? AND redeemed_at IS NULL RETURNING percent_off`. The check is the `WHERE` clause, so check and write are one atomic statement. A second checkout with the same code waits on the row. When the first commits, Postgres evaluates the `WHERE` again on the new row version and matches nothing. If the first rolls back, the second gets the coupon. The admin stock change uses the same shape: `WHERE stock + :change >= 0`.

**Relative update.** `SET stock = stock - :quantity`, never a number worked out in Python. Two restocks of 5 at once give +10, not +5 (the lost update problem). It also decides whether the backstop works: with an absolute write, five racing checkouts each write `0` and `CHECK stock >= 0` never fires. With a relative write the second one tries to store `-1` and is refused.

**Advisory lock.** Coupon generation checks that no coupon exists for a milestone, then inserts one. There is no row to lock, because the thing being checked is an absence. `pg_advisory_xact_lock` is a named lock in the database that is not tied to any row. It is released at commit or rollback, it works across app instances, and checkouts never take it. It depends on read committed: the lookup after the wait is a new statement, so it sees the coupon the first request committed. At repeatable read the snapshot would be older than the wait and the lookup would miss it.

## 4. Lock order

A deadlock needs two transactions that each hold a lock the other wants. If every transaction takes locks in one global order, that cycle cannot form. The order here is cart, then products by ascending id, then the coupon. Two carts that share products A and B both lock A first, so one queues behind the other. Without `ORDER BY id`, one could hold A and want B while the other holds B and wants A. Postgres would detect that and abort one of them, which would reach the client as a 500.

## 5. Constraints as the second line

Service code enforces each rule first. A `UNIQUE` or `CHECK` constraint enforces it again in the database:

- `uq_orders_cart_id`: one order per cart.
- `uq_orders_coupon_code`: one order per coupon.
- `uq_coupons_milestone_order_count`: one coupon per milestone.
- `ck_products_stock_not_negative`: no oversell.
- `ck_orders_total_matches`, `ck_orders_discount_range`, `ck_order_items_line_total_matches`: the stored numbers add up.

The two lines fail differently, and that is the point. A lock gives the loser a clean domain error. A constraint gives a 500, but the data stays right. So a missing lock shows up as a loud failure and not as a quiet oversell. Constraints carry stable names from a naming convention, so tests and error mapping can refer to them. `tests/test_schema.py` writes a bad row for each one and expects that name back.

## 6. Idempotency

A client that gets no response cannot know whether the request ran. It must be able to send it again. Where a request already carries a natural key, that key is the idempotency key, backed by a unique constraint.

| Request | Key | A repeat |
|---|---|---|
| `POST /carts/{id}/checkout` | cart id | Waits on the cart lock, returns the same order with 200 instead of 201 |
| `POST /admin/coupons` | milestone number | Returns the existing coupon with 200 |
| `PUT /carts/{id}/items/{pid}` | none needed | Sets an absolute quantity, so the result is the same |
| `DELETE /carts/{id}/items/{pid}` | none needed | Removing an absent item succeeds |
| `PATCH /admin/products/{id}` with a price | none needed | Absolute value |
| `PATCH /admin/products/{id}` with `stock_change` | **none** | **Applies twice.** See section 13 |
| `POST /carts` | **none** | Makes a second empty cart, which is harmless |

The usual alternative is an `Idempotency-Key` header with a table of stored responses. It works for any request, but needs a new table, an expiry rule and a rule for a key reused with a different body. The natural key gives the same guarantee for checkout and generation with no new storage, and it protects every client, not only those that send the header.

A replay must also be told apart from a conflict. The same cart with the same coupon is a retry (200). The same cart with a different coupon is a different request for a used cart (409).

## 7. States that only move forward

A cart goes `OPEN` to `CHECKED_OUT`. A coupon goes available to redeemed. Nothing moves back, and the order count only rises. That is why the cart can be the idempotency key (it can never be checked out a second time legitimately) and why a milestone, once reached, stays reached. Cancellation is deferred partly because it would break all three.

## 8. Snapshots: copying on purpose

Normalising says to store a fact once and join to it. An order is a record of a past event, so it must not follow the catalog. `order_items` copies the name and unit price; `orders` stores subtotal, percent, discount and total. `coupons.percent_off` copies `x` in the same way. The copies cannot drift, because `CHECK` constraints tie them together. The report then sums stored numbers, so it reconciles with the orders by construction.

The cart does the opposite, also on purpose: it stores no price, so it always shows the current one.

## 9. Money

Binary floats cannot represent most decimal fractions (`0.1 + 0.2 != 0.3`), so money is integer cents in `BIGINT` columns, Python `int` and `*_cents` API fields. Addition and multiplication of integers are exact. Only the percentage discount can produce a fraction, so there is exactly one rounding rule: `subtotal * percent // 100`, rounded down, once per order. Rounding once on the whole order gives one number to explain; rounding per line would give a sum that depends on how the cart is split. Rounding down with `percent <= 100` keeps `discount <= subtotal`, so a total cannot be negative. The functions refuse a `float` outright.

## 10. The error contract

- **A stable `code`** is the contract. The message is for people and may change.
- **The status says what kind of failure it is.** 404: the id in the path does not exist. 422: the input can never be valid. 409: the input is valid but conflicts with current state, so it may work later. An unknown coupon is 422 and not 404, because the coupon is in the body, not the path.
- **One shape** for every error, including validation errors, unknown routes and 500s.
- **A fixed order of checks**, so a request with two problems always gets the same code.
- **A precondition the client can send.** `expected_subtotal_cents` is optimistic concurrency offered to the client, the same idea as `If-Match`: "place this order only if the price is still what I showed the customer". Without it, checkout charges the price at commit.

## 11. Capacity

**Connections are the first limit.** Each worker process has its own pool, and Postgres has one `max_connections`. The rule is `workers × (pool_size + max_overflow) < max_connections`. The load test broke it with 8 workers (120 possible connections against 100) and got 500s with every invariant intact. With pools that fit, extra requests wait for a connection instead of being refused: this is backpressure.

**A hot row caps throughput.** Every checkout of one product queues on that product's row. One row served roughly 450 to 500 checkouts a second on a laptop, and more workers did not raise it. That queue is the same lock that makes the last unit safe, so it cannot be scaled away by adding instances; it needs a different design (section 14).

**Stock is checked at commit, not reserved.** Adding to a cart checks stock without a lock, as an early hint. The real check is at checkout. Reserving stock in carts would let abandoned carts block buyers, and would need expiry and a job to release holds.

## 12. Testing concurrency

A race test that depends on timing passes most of the time whether or not the code is right. The tests here force the overlap instead:

1. The test takes the contested lock on its own session.
2. It starts the competing requests in threads.
3. It polls `pg_stat_activity` until that many sessions are waiting on a lock.
4. It commits, which releases all of them at once.

Each race test was then run with its lock removed and had to fail. The load test is a different tool: it shows behaviour under volume and across processes, but it hits a narrow race only sometimes (2 of 7 runs for the missing product lock). It reports correctness and availability apart, because a 500 under overload is a capacity problem and wrong stock is a bug.

## 13. Concepts left out on purpose

| Not used | Why |
|---|---|
| Cache (Redis, in-process) | Every read here must be current to be correct, and a cache adds a second copy that can be stale. Nothing is slow enough to need it. |
| Distributed lock (Redis, ZooKeeper) | All the state is in one Postgres, and its locks are released when the transaction ends, even if the app dies. A separate lock service can expire while the holder is still working. |
| Queue, async workers | Checkout has no slow step. A queue would turn a synchronous answer into a status to poll. |
| Serializable isolation | Needs a retry loop; losers get a generic failure (section 2). |
| Optimistic `version` columns | Retries waste work under contention (section 3). |
| `Idempotency-Key` header | Natural keys cover the two requests that need it (section 6). |
| Stock reservation, payment states, saga | No payment provider in the brief. A real one cannot be called inside a database transaction, and that is when these become necessary. |
| Event sourcing, microservices | One small domain with one consistency boundary. Splitting stock, orders and coupons would replace a local transaction with distributed coordination. |

## 14. Known limits

- **A retried stock change applies twice.** The relative amount is what prevents a lost update between two admins, and it is also what makes the request unsafe to retry. Fixing both needs a key per change: an `Idempotency-Key`, or a table of stock movements with a unique id.
- **`FOR UPDATE` on products is stronger than needed.** It also blocks the foreign-key check of another cart that is adding the same product, for the few milliseconds a checkout lasts. `FOR NO KEY UPDATE` would not, and it is the lock a plain `UPDATE` takes.
- **No lock, statement or pool timeouts in the app.** A stuck transaction makes others wait up to the pool's 30 seconds and then fail with a 500.
- **Generation counts every order** with `count(*)` under one global lock. That is fine for an admin action at this size; at scale it would read a counter row kept by checkout.
- **One primary.** The global order count and one row per product both need a single writer. Sharding would need a separate inventory and counter service.

## 15. How it grows

In the order the limits would be hit: fit the pools and add PgBouncer in transaction mode (safe here, because every lock is transaction-scoped); add timeouts with a 503 code; move the report to a read replica or to totals kept per day; replace `count(*)` with a counter row; for a flash sale on one product, take stock with a single guarded `UPDATE` in a short reservation step, or split stock across rows. Real payments change the model: orders start `PENDING`, stock and the coupon are held, and a job releases holds that expire. Details are in [DECISIONS.md](../DECISIONS.md#multiple-instances-and-production-scale).
