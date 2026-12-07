"""Load test: fire concurrent requests at a running server, then check the invariants.

The race tests in tests/ prove each lock one at a time. This script runs many requests at
once against a real server process (several workers if you like), the way clients would,
and checks the results through the API: orders, stock, coupons and the admin report.

    make run                                   # or: uv run fastapi run --workers 4
    uv run python scripts/load_test.py --carts 200 --stock 20

It writes to the database the server uses: it sets stock with the admin endpoint and
places real orders. Every check compares values before and after a scenario, so earlier
data does not matter. Run `make db-reset` afterwards for a clean dev database.

Each check is one of two kinds:

- correctness: an invariant (no oversell, one order per cart, one redemption per coupon,
  stock and report agree with the orders). These must hold under any load.
- availability: every request got the answer it should (no 500s, no dropped connections).
  These can fail when the server runs out of connections; that is a capacity problem, not
  wrong data.

Exit status: 0 if every check passed, 1 if only availability checks failed, 2 if any
correctness check failed.
"""

import argparse
import asyncio
import random
import statistics
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import httpx

# n is not exposed by the API, so read it the way the server does (env and .env).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.domain.config import get_settings

HOT_PRODUCT = "Limited edition hoodie"
PLENTY = 1_000_000  # stock for products that must never run out during a scenario


@dataclass
class Result:
    """One HTTP call: the status (None if no response arrived) and the error code, if any."""

    status: int | None
    code: str | None
    body: dict | None
    seconds: float
    retried: bool = False


@dataclass
class Scenario:
    """The timed requests of one scenario, and the checks on what they did."""

    name: str
    results: list[Result] = field(default_factory=list)
    wall_seconds: float = 0.0
    broken: list[str] = field(default_factory=list)  # correctness checks that failed
    refused: list[str] = field(default_factory=list)  # availability checks that failed

    def check(self, label: str, ok: bool, detail: str = "") -> None:
        """A correctness check: an invariant that must hold under any load."""
        self._report("PASS" if ok else "FAIL", label, detail)
        if not ok:
            self.broken.append(label)

    def expect(self, label: str, ok: bool, detail: str = "") -> None:
        """An availability check: every request got the answer it should."""
        self._report("ok  " if ok else "MISS", label, detail)
        if not ok:
            self.refused.append(label)

    def _report(self, mark: str, label: str, detail: str) -> None:
        print(f"  {mark}  {label}{f' ({detail})' if detail else ''}")

    def summary(self) -> None:
        times = sorted(r.seconds * 1000 for r in self.results)
        codes = Counter(r.code or str(r.status) for r in self.results)
        rate = len(times) / self.wall_seconds if self.wall_seconds else 0
        print(f"  {len(times)} requests in {self.wall_seconds:.2f}s ({rate:.0f}/s)")
        if times:
            q = statistics.quantiles(times, n=100) if len(times) > 1 else times * 99
            print(
                f"  latency ms: p50 {q[49]:.0f}  p95 {q[94]:.0f}  p99 {q[98]:.0f}"
                f"  max {times[-1]:.0f}"
            )
        print(f"  outcomes: {dict(sorted(codes.items()))}")
        retried = sum(r.retried for r in self.results)
        if retried:
            print(f"  {retried} checkouts retried after a dropped connection")


async def call(client: httpx.AsyncClient, method: str, url: str, **kwargs) -> Result:
    start = time.perf_counter()
    try:
        response = await client.request(method, url, **kwargs)
    except httpx.TimeoutException:
        return Result(None, "CLIENT_TIMEOUT", None, time.perf_counter() - start)
    except httpx.TransportError as exc:
        return Result(None, f"TRANSPORT_{type(exc).__name__}", None, time.perf_counter() - start)
    seconds = time.perf_counter() - start
    body = response.json() if response.content else None
    code = body["error"]["code"] if response.status_code >= 400 and body else None
    return Result(response.status_code, code, body, seconds)


async def ok(client: httpx.AsyncClient, method: str, url: str, **kwargs) -> dict:
    """A setup or read call that must succeed; stops the run if it does not.

    Tried twice if no response arrives: after an unhandled 500, uvicorn closes that
    keep-alive connection, and the next request sent on it fails with a ReadError."""
    result = await call(client, method, url, **kwargs)
    if result.status is None:
        result = await call(client, method, url, **kwargs)
    if result.status not in (200, 201):
        raise SystemExit(f"call {method} {url} failed: {result.status} {result.code} {result.body}")
    return result.body


async def timed(scenario: Scenario, calls: list) -> list[Result]:
    """Release every call at once and record the results."""
    start = time.perf_counter()
    results = await asyncio.gather(*calls)
    scenario.wall_seconds = time.perf_counter() - start
    scenario.results.extend(results)
    return results


# --- setup helpers ---------------------------------------------------------------------


async def products_by_name(client: httpx.AsyncClient) -> dict[str, dict]:
    return {p["name"]: p for p in await ok(client, "GET", "/products")}


async def set_stock(client: httpx.AsyncClient, product: dict, target: int) -> None:
    """Move a product's stock to an exact number. Setup runs alone, so read-then-change
    is safe here."""
    current = next(p for p in await ok(client, "GET", "/products") if p["id"] == product["id"])
    if current["stock"] != target:
        change = target - current["stock"]
        await ok(client, "PATCH", f"/admin/products/{product['id']}", json={"stock_change": change})


async def stock_of(client: httpx.AsyncClient) -> dict[int, int]:
    return {p["id"]: p["stock"] for p in await ok(client, "GET", "/products")}


async def make_carts(client: httpx.AsyncClient, contents: list[dict[int, int]]) -> list[str]:
    """Create one cart per {product_id: quantity}, 20 at a time (setup, not timed)."""
    gate = asyncio.Semaphore(20)

    async def one(lines: dict[int, int]) -> str:
        async with gate:
            cart_id = (await ok(client, "POST", "/carts"))["id"]
            for product_id, quantity in lines.items():
                await ok(
                    client,
                    "PUT",
                    f"/carts/{cart_id}/items/{product_id}",
                    json={"quantity": quantity},
                )
            return cart_id

    return await asyncio.gather(*(one(lines) for lines in contents))


async def checkout(client: httpx.AsyncClient, cart_id: str, coupon: str | None = None) -> Result:
    """Retried once if no response arrives, as a client should: checkout is safe to retry.
    (A keep-alive connection can close just as a request is sent on it.)"""
    body = {"coupon_code": coupon} if coupon else None
    result = await call(client, "POST", f"/carts/{cart_id}/checkout", json=body)
    if result.status is None:
        result = await call(client, "POST", f"/carts/{cart_id}/checkout", json=body)
        result.retried = True
    return result


def delta(before: dict, after: dict, key: str) -> int:
    return after[key] - before[key]


def check_no_server_errors(scenario: Scenario) -> None:
    bad = Counter(
        r.code or str(r.status)
        for r in scenario.results
        if (r.status is None and r.code != "ABANDONED") or (r.status or 0) >= 500
    )
    scenario.expect("no 5xx or dropped connections", not bad, str(dict(bad)) if bad else "")


def check_report(scenario: Scenario, before: dict, after: dict, created: list[Result]) -> None:
    """The report must move by exactly the orders this scenario created."""
    orders = delta(before, after, "orders_placed")
    scenario.check(
        "report orders_placed moved by the orders created",
        orders == len(created),
        f"{orders} vs {len(created)}",
    )
    net = delta(before, after, "net_revenue_cents")
    totals = sum(r.body["total_cents"] for r in created)
    scenario.check("report net revenue matches the orders' totals", net == totals, f"{net}")


# --- scenarios -------------------------------------------------------------------------


async def hot_product(client: httpx.AsyncClient, carts: int, stock: int) -> Scenario:
    """Many carts, one unit each, of a product with less stock than carts."""
    s = Scenario(f"hot product: {carts} checkouts for {stock} units")
    print(f"\n== {s.name}")
    hot = (await products_by_name(client))[HOT_PRODUCT]
    await set_stock(client, hot, stock)
    cart_ids = await make_carts(client, [{hot["id"]: 1}] * carts)
    report = await ok(client, "GET", "/admin/report")

    results = await timed(s, [checkout(client, c) for c in cart_ids])

    after = await ok(client, "GET", "/admin/report")
    created = [r for r in results if r.status == 201]
    expected = min(stock, carts)
    short = sum(r.code == "INSUFFICIENT_STOCK" for r in results)
    left = (await stock_of(client))[hot["id"]]
    s.summary()
    s.check("no more orders than units", len(created) <= stock, f"{len(created)}")
    s.check("stock ends at start - sold, never below 0", left == stock - len(created) >= 0)
    s.expect("every unit sold", len(created) == expected, f"{len(created)} of {expected}")
    s.expect("every other checkout is INSUFFICIENT_STOCK", short == carts - expected, f"{short}")
    check_report(s, report, after, created)
    check_no_server_errors(s)
    return s


async def abandoned_checkout(base_url: str, cart_id: str) -> Result:
    """Send a checkout and hang up without reading the reply: a lost response. The server
    may still place the order. (A short client timeout does not do this reliably: under
    load the reply is often already buffered when the timeout is checked.)"""
    url = httpx.URL(base_url)
    start = time.perf_counter()
    try:
        _, writer = await asyncio.open_connection(url.host, url.port or 80)
    except OSError:  # refused, for example when the listen queue is full
        return Result(None, "TRANSPORT_ABANDONED_CONNECT", None, time.perf_counter() - start)
    writer.write(
        f"POST /carts/{cart_id}/checkout HTTP/1.1\r\nHost: {url.host}\r\n"
        "Content-Length: 0\r\nConnection: close\r\n\r\n".encode()
    )
    await writer.drain()
    writer.close()
    await writer.wait_closed()
    return Result(None, "ABANDONED", None, time.perf_counter() - start)


async def retries(client: httpx.AsyncClient, carts: int) -> Scenario:
    """Each checkout sent three times at once (one of them abandoned, like a lost
    response), then once more after all of them finished."""
    s = Scenario(f"retries: {carts} carts, 3 concurrent copies + 1 later retry each")
    print(f"\n== {s.name}")
    product = (await products_by_name(client))["Classic T-shirt"]
    await set_stock(client, product, PLENTY)
    cart_ids = await make_carts(client, [{product["id"]: 1}] * carts)
    report = await ok(client, "GET", "/admin/report")

    base_url = str(client.base_url)
    calls = []
    for c in cart_ids:
        calls += [abandoned_checkout(base_url, c), checkout(client, c), checkout(client, c)]
    results = await timed(s, calls)
    later = await asyncio.gather(*(checkout(client, c) for c in cart_ids))
    s.results.extend(later)

    after = await ok(client, "GET", "/admin/report")
    seen: dict[str, set[str]] = {c: set() for c in cart_ids}
    for c, r in zip([c for c in cart_ids for _ in range(3)] + cart_ids, results + later):
        if r.status in (200, 201):
            seen[c].add(r.body["id"])
    created = sum(r.status == 201 for r in results + later)
    with_order = sum(len(v) == 1 for v in seen.values())
    left = (await stock_of(client))[product["id"]]
    orders = delta(report, after, "orders_placed")
    s.summary()
    s.check("no cart got two different orders", all(len(v) <= 1 for v in seen.values()))
    s.check("at most one order per cart", orders <= carts, f"{orders} orders")
    s.check("stock taken once per order", PLENTY - left == orders, f"taken {PLENTY - left}")
    s.expect("every cart has its order", with_order == carts, f"{with_order}")
    unexpected = [
        r for r in results + later if r.status not in (200, 201) and r.code != "ABANDONED"
    ]
    s.expect("every answered copy is 200 or 201", not unexpected, f"{len(unexpected)} others")
    print(f"  note: {orders - created} orders were placed by a request the client abandoned")
    check_no_server_errors(s)
    return s


async def open_milestone(client: httpx.AsyncClient, every_n: int, product: dict) -> int:
    """A milestone that is reached and has no coupon yet; places orders to reach one."""
    taken = {c["milestone_order_count"] for c in await ok(client, "GET", "/admin/coupons")}
    placed = (await ok(client, "GET", "/admin/report"))["orders_placed"]
    for milestone in range(every_n, placed + 1, every_n):
        if milestone not in taken:
            return milestone
    milestone = (placed // every_n + 1) * every_n
    for cart_id in await make_carts(client, [{product["id"]: 1}] * (milestone - placed)):
        await ok(client, "POST", f"/carts/{cart_id}/checkout")
    return milestone


async def coupon_race(client: httpx.AsyncClient, carts: int, every_n: int) -> Scenario:
    """Several admins generate the same milestone's coupon at once, then every cart tries
    to use that one coupon at once."""
    s = Scenario(f"coupon race: 10 generators, then {carts} checkouts with one coupon")
    print(f"\n== {s.name}")
    product = (await products_by_name(client))["Canvas tote bag"]
    await set_stock(client, product, PLENTY)
    milestone = await open_milestone(client, every_n, product)
    cart_ids = await make_carts(client, [{product["id"]: 1}] * carts)
    report = await ok(client, "GET", "/admin/report")

    body = {"milestone_order_count": milestone}
    gens = await timed(s, [call(client, "POST", "/admin/coupons", json=body) for _ in range(10)])
    codes = {r.body["code"] for r in gens if r.status in (200, 201)}
    s.check("at most one generator made a coupon", sum(r.status == 201 for r in gens) <= 1)
    s.check("every generator that answered returned the same code", len(codes) <= 1)
    statuses = Counter(r.status for r in gens)
    s.expect("one 201 and nine 200s", statuses == {201: 1, 200: 9}, str(dict(statuses)))
    if not codes:
        return s
    code = codes.pop()

    start = time.perf_counter()
    results = await asyncio.gather(*(checkout(client, c, code) for c in cart_ids))
    s.wall_seconds += time.perf_counter() - start
    s.results.extend(results)

    after = await ok(client, "GET", "/admin/report")
    created = [r for r in results if r.status == 201]
    used = sum(r.code == "COUPON_ALREADY_REDEEMED" for r in results)
    left = (await stock_of(client))[product["id"]]
    losers = [c for c, r in zip(cart_ids, results) if r.status != 201]
    still_open = [(await ok(client, "GET", f"/carts/{c}"))["status"] == "OPEN" for c in losers[:50]]
    s.summary()
    s.check("at most one checkout redeemed it", len(created) <= 1, f"{len(created)}")
    s.check("the redeeming order has the discount", all(r.body["discount_cents"] for r in created))
    s.check("only the winner took stock", PLENTY - left == len(created), f"{PLENTY - left}")
    s.check("losing carts are still OPEN (first 50 checked)", all(still_open))
    coupons = after["coupons"]
    s.check(
        "report: one coupon generated, redeemed once at most",
        coupons["generated"] - report["coupons"]["generated"] == 1
        and coupons["redeemed"] - report["coupons"]["redeemed"] == len(created),
    )
    s.expect("exactly one checkout redeemed it", len(created) == 1)
    s.expect("every other checkout is COUPON_ALREADY_REDEEMED", used == carts - 1, f"{used}")
    check_report(s, report, after, created)
    check_no_server_errors(s)
    return s


async def mixed_carts(client: httpx.AsyncClient, carts: int) -> Scenario:
    """Carts of 2 to 4 random products, checked out at once while admins restock the same
    products. Overlapping carts lock shared rows; locking in id order means no deadlocks."""
    s = Scenario(f"mixed carts: {carts} multi-line checkouts + {carts // 4} restocks")
    print(f"\n== {s.name}")
    names = ["Classic T-shirt", "Denim jeans", "Running shoes", "Canvas tote bag", "Wool beanie"]
    catalogue = await products_by_name(client)
    products = [catalogue[n] for n in names]
    for p in products:
        await set_stock(client, p, PLENTY)
    rng = random.Random(7)
    contents = [
        {p["id"]: rng.randint(1, 3) for p in rng.sample(products, rng.randint(2, 4))}
        for _ in range(carts)
    ]
    cart_ids = await make_carts(client, contents)
    restocks = [(rng.choice(products)["id"], 5) for _ in range(carts // 4)]
    report = await ok(client, "GET", "/admin/report")

    calls = [checkout(client, c) for c in cart_ids] + [
        call(client, "PATCH", f"/admin/products/{pid}", json={"stock_change": n})
        for pid, n in restocks
    ]
    results = await timed(s, calls)

    after = await ok(client, "GET", "/admin/report")
    placed = [lines for lines, r in zip(contents, results) if r.status == 201]
    created = [r for r in results[:carts] if r.status == 201]
    restock_results = list(zip(restocks, results[carts:]))
    stock = await stock_of(client)
    s.summary()
    for p in products:
        sold = sum(lines.get(p["id"], 0) for lines in placed)
        added = sum(n for (pid, n), r in restock_results if pid == p["id"] and r.status == 200)
        # A restock with no response may or may not have been applied.
        unknown = sum(n for (pid, n), r in restock_results if pid == p["id"] and r.status is None)
        low, got = PLENTY - sold + added, stock[p["id"]]
        s.check(f"{p['name']}: stock == start - sold + restocked", low <= got <= low + unknown)
    s.expect("every checkout placed an order", len(created) == carts, f"{len(created)}")
    s.expect("every restock succeeded", all(r.status == 200 for _, r in restock_results))
    check_report(s, report, after, created)
    check_no_server_errors(s)
    return s


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--carts", type=int, default=200, help="concurrent checkouts per run")
    parser.add_argument("--stock", type=int, default=20, help="units of the hot product")
    parser.add_argument(
        "--scenario", choices=["all", "hot", "retry", "coupon", "mixed"], default="all"
    )
    parser.add_argument("--timeout", type=float, default=60.0, help="seconds per request")
    args = parser.parse_args()

    # No client-side connection cap: every request in a batch is really in flight at once.
    limits = httpx.Limits(max_connections=None, max_keepalive_connections=None)
    async with httpx.AsyncClient(
        base_url=args.base_url, timeout=args.timeout, limits=limits
    ) as client:
        health = await call(client, "GET", "/health")
        if health.status != 200:
            print(f"No server at {args.base_url}. Start it with `make run`.")
            return 1
        print(f"against {args.base_url}, {args.carts} carts per scenario")
        runs = {
            "hot": lambda: hot_product(client, args.carts, args.stock),
            "retry": lambda: retries(client, args.carts),
            "coupon": lambda: coupon_race(client, args.carts, get_settings().coupon_every_n),
            "mixed": lambda: mixed_carts(client, args.carts),
        }
        chosen = runs if args.scenario == "all" else {args.scenario: runs[args.scenario]}
        scenarios = [await run() for run in chosen.values()]

    broken = [f"{s.name}: {f}" for s in scenarios for f in s.broken]
    refused = [f"{s.name}: {f}" for s in scenarios for f in s.refused]
    print(f"\nCORRECTNESS: {'BROKEN' if broken else 'every invariant held'}")
    for line in broken:
        print(f"  {line}")
    print(f"AVAILABILITY: {'requests failed' if refused else 'every request answered'}")
    for line in refused:
        print(f"  {line}")
    return 2 if broken else 1 if refused else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
