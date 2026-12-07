// Talking to the API, and recording what each check sent and saw.
//
// Every check gets one Run. Its requests and its findings ("facts") are what the page
// shows as evidence. The UI is served from the API's own origin, so paths are relative.

export class Run {
  constructor() {
    this.requests = [];
    this.facts = [];
    this.failed = false;
    this.setup = false; // requests made while true are shown folded as setup
    this.batch = null; // the label of the requests being sent together, if any
  }

  // Send one request. Returns {status, json}; never throws for an HTTP error status.
  async call(method, path, body) {
    const entry = { method, path, body, setup: this.setup, batch: this.batch };
    this.requests.push(entry);
    const init = { method };
    if (body !== undefined) {
      init.headers = { "content-type": "application/json" };
      init.body = JSON.stringify(body);
    }
    const started = performance.now();
    const response = await fetch(path, init);
    const text = await response.text();
    entry.ms = Math.round(performance.now() - started);
    entry.status = response.status;
    try {
      entry.json = text ? JSON.parse(text) : null;
    } catch {
      entry.json = text;
    }
    return entry;
  }

  // Start every request at the same moment and wait for all of them.
  // The browser sends them in parallel; it cannot force them to overlap inside the
  // server the way the lock-holding tests do, so a pass here means "it held this time".
  async together(label, makeRequests) {
    this.batch = label;
    try {
      return await Promise.all(makeRequests.map((make) => make()));
    } finally {
      this.batch = null;
    }
  }

  // Requests that only prepare the state (carts, stock, coupons) are folded away.
  async quietly(work) {
    const before = this.setup;
    this.setup = true;
    try {
      return await work();
    } finally {
      this.setup = before;
    }
  }

  // Record a finding. ok: true (as required), false (the check fails) or null (a note).
  expect(label, value, ok = true) {
    this.facts.push({ label, value: String(value), ok });
    if (ok === false) this.failed = true;
    return ok;
  }

  // Stop the check: setup did not go as needed, so the rest would prove nothing.
  must(entry, status) {
    if (entry.status !== status) {
      const code = entry.json?.error?.code ?? "";
      throw new Error(`${entry.method} ${entry.path} returned ${entry.status} ${code}, expected ${status}`);
    }
    return entry.json;
  }
}

// Money is integer cents everywhere; it is formatted without floating point too.
export function money(cents) {
  const sign = cents < 0 ? "-" : "";
  const abs = Math.abs(cents);
  return `${sign}$${Math.trunc(abs / 100)}.${String(abs % 100).padStart(2, "0")}`;
}

export function errorCode(entry) {
  return entry.json?.error?.code ?? null;
}

// ---- Small steps the checks share ----

export async function products(run) {
  return run.must(await run.call("GET", "/products"), 200);
}

export async function product(run, id) {
  return (await products(run)).find((p) => p.id === id);
}

// The product the races fight over: the one with the least stock (the seed's hoodie).
export async function limitedProduct(run) {
  const list = await products(run);
  return list.reduce((low, p) => (p.stock < low.stock || (p.stock === low.stock && p.id > low.id) ? p : low));
}

// A cheap product with plenty of stock, for orders that only need to exist.
export async function plainProduct(run) {
  const limited = await limitedProduct(run);
  const list = (await products(run)).filter((p) => p.id !== limited.id);
  const cheapest = list.reduce((low, p) => (p.unit_price_cents < low.unit_price_cents ? p : low));
  if (cheapest.stock < 50) {
    return run.must(await run.call("PATCH", `/admin/products/${cheapest.id}`, { stock_change: 100 }), 200);
  }
  return cheapest;
}

export async function setStock(run, productId, target) {
  const current = (await product(run, productId)).stock;
  if (current !== target) {
    run.must(await run.call("PATCH", `/admin/products/${productId}`, { stock_change: target - current }), 200);
  }
}

// A new cart holding the given [productId, quantity] lines. Returns the cart id.
export async function newCart(run, lines = []) {
  const cart = run.must(await run.call("POST", "/carts"), 201);
  for (const [productId, quantity] of lines) {
    run.must(await run.call("PUT", `/carts/${cart.id}/items/${productId}`, { quantity }), 200);
  }
  return cart.id;
}

export function checkout(run, cartId, body) {
  return run.call("POST", `/carts/${cartId}/checkout`, body);
}

export async function config(run) {
  return run.must(await run.call("GET", "/admin/config"), 200);
}

export async function report(run) {
  return run.must(await run.call("GET", "/admin/report"), 200);
}

export async function coupons(run) {
  return run.must(await run.call("GET", "/admin/coupons"), 200);
}

// Place `count` one-item orders, to move the order count toward a milestone.
export async function placeOrders(run, count) {
  const item = await plainProduct(run);
  for (let i = 0; i < count; i++) {
    run.must(await checkout(run, await newCart(run, [[item.id, 1]])), 201);
  }
}

// The lowest milestone that has been reached and has no coupon yet, or null.
export async function openMilestone(run) {
  const n = (await config(run)).coupon_every_n;
  const placed = (await report(run)).orders_placed;
  const taken = new Set((await coupons(run)).map((c) => c.milestone_order_count));
  for (let m = n; m <= placed; m += n) {
    if (!taken.has(m)) return m;
  }
  return null;
}

// A milestone with no coupon yet that has been reached, placing orders until one is.
export async function reachOpenMilestone(run) {
  const open = await openMilestone(run);
  if (open !== null) return open;
  const n = (await config(run)).coupon_every_n;
  const placed = (await report(run)).orders_placed;
  const next = (Math.floor(placed / n) + 1) * n;
  await placeOrders(run, next - placed);
  return next;
}

// An available coupon: one that exists, else the coupon of a milestone reached for it.
export async function availableCoupon(run) {
  const free = (await coupons(run)).find((c) => c.status === "AVAILABLE");
  if (free) return free;
  const milestone = await reachOpenMilestone(run);
  return run.must(await run.call("POST", "/admin/coupons", { milestone_order_count: milestone }), 201);
}
