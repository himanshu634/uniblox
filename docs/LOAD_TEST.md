# Load test

The race tests in `tests/` hold one lock and prove that it works. The load test does something different. It sends hundreds of requests at once to a real server process, with one or more workers, and then checks the results through the API.

## How to run it

```bash
make run                                   # or: uv run fastapi run --workers 4
make load ARGS="--carts 500"               # in a second terminal
```

| Option | Default | Meaning |
|---|---|---|
| `--base-url` | `http://localhost:8000` | The server to test |
| `--carts` | `200` | Carts per scenario. All of their checkouts start at the same time. |
| `--stock` | `20` | Units of the hot product |
| `--scenario` | `all` | `hot`, `retry`, `coupon` or `mixed` |

The test writes to the server's database. It sets stock through `PATCH /admin/products/{id}` and places real orders. Every check compares the state before and after its scenario, so data that is already there does no harm. Run `make db-reset` afterwards to get a clean dev database.

## Scenarios

| Scenario | What runs at once | Correctness checks |
|---|---|---|
| hot product | `--carts` checkouts of 1 unit each, for a product with `--stock` units | No more orders than units. Stock ends at the start value minus units sold, and is never below 0. The report moves by exactly those orders and their totals. |
| retries | 3 copies of each cart's checkout. One copy is sent on a raw socket that closes without reading the reply, like a lost response. One more retry follows after the batch. | No cart gets two different order ids. There is at most one order per cart. Stock is taken once per order. |
| coupon race | 10 admins generate the coupon for the same milestone, then every cart checks out with that one coupon | At most one coupon is made and every generator gets the same code. At most one redemption, and only that order takes stock. Losing carts stay `OPEN`. The report's coupon counts match. |
| mixed carts | Carts of 2 to 4 random products (quantity 1 to 3), with restocks of the same products running alongside | For every product, stock = start − units in placed orders + successful restocks. The report matches the placed orders. |

Each scenario also has **availability** checks: every unit sells, every other request gets the right error code (`INSUFFICIENT_STOCK`, `COUPON_ALREADY_REDEEMED`), and no request gets a 500 or a dropped connection. The two kinds are reported apart:

```
CORRECTNESS: every invariant held
AVAILABILITY: every request answered
```

The exit status is 0 when every check passes, 1 when only availability checks fail, and 2 when an invariant breaks. A 500 under overload is a capacity problem. Wrong stock is a bug.

The client retries a checkout once when no response arrives, as a real client should, because checkout is safe to retry. Restocks are never retried, because a stock change is a relative amount.

## The checks can fail

Guards in `app/services/checkout.py` were removed and the load test was run against each broken version (one product with 20 units, 100 to 200 carts, 1 and 4 workers). Each change was reverted afterwards.

| Broken version | What the load test reported | Exit |
|---|---|---|
| No product lock, and the stock written as a number worked out in Python (the first version of checkout, see "AI use" in DECISIONS.md) | 32 to 33 orders for 20 units. **Correctness broken:** "no more orders than units" and "stock never below 0" failed | 2 |
| No coupon guard (`redeemed_at IS NULL` removed) | 99 to 199 `INTERNAL_ERROR`s. `uq_orders_coupon_code` refused every second redemption, so correctness held and availability failed | 1 |
| No product lock, relative stock write kept | Caught in 2 of 7 runs, each with one `INTERNAL_ERROR` from `CHECK stock >= 0`. The other 5 runs passed. | 1 or 0 |

The first row shows that the correctness checks catch an oversell when nothing in the database stops it. The second row shows the split between the two kinds of check: the constraint kept the data right, and the 500s still showed that the code was broken.

The third row shows the limit of a load test. Without the lock, a stale read matters only at the last unit, when two checkouts read stock 1 at the same moment, and that window is narrow. Random timing hits it only sometimes. `test_concurrent_checkouts_never_oversell` forces that overlap every time, by holding the lock until every request is waiting. The load test adds to the race tests and does not replace them.

## Results

All runs were on one laptop (10 cores, macOS), with Postgres 17 in Docker (`max_connections = 100`), the server from `fastapi run --workers N`, and every scenario at 10, 50, 200 and 500 carts. Timings vary a lot from run to run on a laptop, so read them as orders of magnitude.

**Correctness held in every run.** No oversell, no second order for any cart, no second redemption of any coupon. Stock and the report always agreed with the orders that succeeded.

**Availability:**

| Workers | Pool per worker (size + overflow) | Most connections | 10 / 50 carts | 200 carts | 500 carts |
|---|---|---|---|---|---|
| 1 | 5 + 10 (default) | 15 | all answered | all answered | all answered |
| 4 | 5 + 10 | 60 | all answered | all answered | all answered |
| 8 | 5 + 10 | 120 | all answered | 38 × 500 | 357 × 500 |
| 12 | 5 + 10 | 180 | all answered | 146 × 500 | 654 × 500 |
| 8 | 8 + 2 | 80 | — | all answered | all answered |
| 12 | 6 + 0 | 72 | — | all answered | all answered |

Each 500 was `FATAL: sorry, too many clients already`. Together the workers could open more connections than Postgres allows. Once the pools fit under `max_connections`, extra requests waited for a pooled connection and every one was answered. `DB_POOL_SIZE` and `DB_MAX_OVERFLOW` now set the pool, so that budget is configuration. The rule: `workers × (DB_POOL_SIZE + DB_MAX_OVERFLOW)` stays below `max_connections`, with room left for psql, migrations and other clients.

**Timing at 500 carts** (12 workers, pool 6 + 0):

| Scenario | Requests | Wall time | p50 | p95 |
|---|---|---|---|---|
| hot product (20 units) | 500 | 1.0 s | 0.5 s | 0.9 s |
| retries | 2,000 | 7.9 s | 1.3 s | 7.3 s |
| coupon race | 510 | 1.2 s | 0.5 s | 1.0 s |
| mixed carts + 125 restocks | 625 | 4.9 s | 1.5 s | 4.3 s |

Checkouts of one product peaked at roughly 450 to 500 a second with 1, 8 and 12 workers alike (some runs were slower; the laptop was not idle), because they all queue on one product row. More workers do not help there. That queue is the lock that prevents oversell (see "Hot products" in [DECISIONS.md](../DECISIONS.md#multiple-instances-and-production-scale)). Mixed carts are slower because each one locks 2 to 4 rows that other carts also want.

## What the runs showed besides the app

- **Lost responses happen, and retries absorb them.** In the retries scenario, almost every order was placed by the abandoned copy: the server finished the checkout after the client had hung up. The other copies and the later retry got `200` with that same order.
- **The listen queue on macOS is 128** (`kern.ipc.somaxconn`). With 1,500 connections opening at once against one worker, one early run got 126 `ConnectError`s. The later runs with the same settings got none. The errors depend on timing and come from the operating system's accept queue, not from the app. A deployment would raise the backlog or put a load balancer in front.
- **A short client timeout does not simulate a lost response.** The first version gave one copy a 5 ms httpx timeout. Under load it never fired, because the reply was already in the buffer when the timeout was checked. The raw socket that hangs up is deterministic.
- **uvicorn closes a keep-alive connection after an unhandled 500.** The next request on that connection fails with a `ReadError`, so the script's setup calls retry once.
