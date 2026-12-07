// The requirements of assignment.md, each as a check a reviewer can run.
//
// A check sends real requests, records what came back, and calls run.expect() for each
// thing the brief requires. It holds when every expectation holds. `test` names the
// pytest that proves the same rule with forced overlap; `why` names the DECISIONS.md
// section that explains it.

import {
  availableCoupon,
  checkout,
  config,
  coupons,
  errorCode,
  limitedProduct,
  money,
  newCart,
  plainProduct,
  product,
  products,
  reachOpenMilestone,
  report,
  setStock,
} from "./api.js";

const count = (entries, status) => entries.filter((e) => e.status === status).length;
const statuses = (entries) => entries.map((e) => e.status).join(", ");

export const CHECKS = [
  // ---------------- Products and inventory ----------------
  {
    id: "seed",
    group: "Products and inventory",
    title: "At least 5 products, one with limited stock",
    what: "Lists the products. The seed has six, and gives the hoodie a stock of 2.",
    test: "tests/test_seed.py::test_seed_meets_the_brief",
    why: "Decision: Seed data is a command, not a migration",
    async run(r) {
      const list = await products(r);
      r.expect("Products", list.length, list.length >= 5);
      const low = list.reduce((a, p) => (p.stock < a.stock ? p : a));
      r.expect("Least stock", `${low.name}: ${low.stock}`, null);
      const whole = list.every((p) => Number.isInteger(p.unit_price_cents) && p.unit_price_cents > 0);
      r.expect("Prices are whole cents above 0", whole ? "yes" : "no", whole);
    },
  },
  {
    id: "bad-product",
    group: "Products and inventory",
    title: "An invalid product does not enter a cart",
    what: "Adds product 999999999 (it does not exist) and product 0 (not a valid id) to a new cart, then reads the cart.",
    test: "tests/test_carts.py::test_unknown_product_is_404_and_cart_unchanged",
    why: "Error model",
    async run(r) {
      const cart = await newCart(r);
      const unknown = await r.call("PUT", `/carts/${cart}/items/999999999`, { quantity: 1 });
      r.expect("Unknown product", `${unknown.status} ${errorCode(unknown)}`, unknown.status === 404 && errorCode(unknown) === "PRODUCT_NOT_FOUND");
      const zero = await r.call("PUT", `/carts/${cart}/items/0`, { quantity: 1 });
      r.expect("Product id 0", `${zero.status} ${errorCode(zero)}`, zero.status === 422 && errorCode(zero) === "VALIDATION_ERROR");
      const view = r.must(await r.call("GET", `/carts/${cart}`), 200);
      r.expect("Cart lines after", view.items.length, view.items.length === 0);
    },
  },
  {
    id: "bad-quantity",
    group: "Products and inventory",
    title: "An invalid quantity does not enter a cart",
    what: "Sends quantities 0, -1, 1.5, \"2\", true and null, then one more than the stock, and reads the cart.",
    test: "tests/test_carts.py::test_invalid_quantity_is_refused_and_cart_unchanged",
    why: "Error model",
    async run(r) {
      const item = await r.quietly(() => plainProduct(r));
      const cart = await newCart(r);
      for (const quantity of [0, -1, 1.5, "2", true, null]) {
        const res = await r.call("PUT", `/carts/${cart}/items/${item.id}`, { quantity });
        r.expect(`quantity ${JSON.stringify(quantity)}`, `${res.status} ${errorCode(res)}`, res.status === 422 && errorCode(res) === "VALIDATION_ERROR");
      }
      const over = await r.call("PUT", `/carts/${cart}/items/${item.id}`, { quantity: item.stock + 1 });
      const detail = over.json?.error?.details?.items?.[0];
      r.expect(
        `quantity ${item.stock + 1} (stock ${item.stock})`,
        `${over.status} ${errorCode(over)}, available ${detail?.available}`,
        over.status === 409 && errorCode(over) === "INSUFFICIENT_STOCK" && detail?.available === item.stock,
      );
      const view = r.must(await r.call("GET", `/carts/${cart}`), 200);
      r.expect("Cart lines after", view.items.length, view.items.length === 0);
    },
  },
  {
    id: "oversell",
    group: "Products and inventory",
    title: "Concurrent checkouts never oversell",
    what: "Sets the limited product's stock to 2, puts 1 in each of 3 carts, and sends the 3 checkouts at the same moment. Two can win; the third must get 409 and the stock must stop at 0.",
    test: "tests/test_checkout.py::test_concurrent_checkouts_never_oversell",
    why: "Transaction, concurrency and idempotency strategy",
    async run(r) {
      const { limited, carts } = await r.quietly(async () => {
        const limited = await limitedProduct(r);
        await setStock(r, limited.id, 2);
        const carts = [];
        for (let i = 0; i < 3; i++) carts.push(await newCart(r, [[limited.id, 1]]));
        return { limited, carts };
      });
      const results = await r.together("3 checkouts", carts.map((c) => () => checkout(r, c)));
      r.expect("Statuses", statuses(results), count(results, 201) === 2 && count(results, 409) === 1);
      const loser = results.find((e) => e.status === 409);
      r.expect("The 409", `${errorCode(loser)} ${JSON.stringify(loser?.json?.error?.details?.items)}`, errorCode(loser) === "INSUFFICIENT_STOCK");
      const after = (await product(r, limited.id)).stock;
      r.expect(`${limited.name} stock`, `2 → ${after}`, after === 0);
    },
  },

  // ---------------- Carts ----------------
  {
    id: "cart-crud",
    group: "Carts",
    title: "Add, change, remove and view items",
    what: "Sets a quantity, changes it, adds a second product, removes the first (twice: a repeated delete is safe), and reads the cart.",
    test: "tests/test_carts.py::test_set_item_sets_the_quantity_and_is_safe_to_repeat",
    why: "Ambiguities and chosen semantics",
    async run(r) {
      const [a, b] = await r.quietly(async () => {
        await plainProduct(r);
        const list = (await products(r)).filter((p) => p.stock >= 3);
        return [list[0], list[1]];
      });
      const cart = await newCart(r);
      let view = (await r.call("PUT", `/carts/${cart}/items/${a.id}`, { quantity: 2 })).json;
      const line = view.items[0];
      r.expect("Add 2", `${line.quantity} × ${money(line.unit_price_cents)} = ${money(line.line_total_cents)}`, line.quantity === 2 && line.line_total_cents === 2 * line.unit_price_cents);
      view = (await r.call("PUT", `/carts/${cart}/items/${a.id}`, { quantity: 3 })).json;
      r.expect("Change to 3 (sets, does not add)", view.items[0].quantity, view.items[0].quantity === 3);
      await r.call("PUT", `/carts/${cart}/items/${b.id}`, { quantity: 1 });
      view = (await r.call("DELETE", `/carts/${cart}/items/${a.id}`)).json;
      r.expect("Remove the first", view.items.map((i) => i.name).join(", "), view.items.length === 1 && view.items[0].product_id === b.id);
      const again = await r.call("DELETE", `/carts/${cart}/items/${a.id}`);
      r.expect("Remove it again", `${again.status}, ${again.json.items.length} line`, again.status === 200 && again.json.items.length === 1);
      view = r.must(await r.call("GET", `/carts/${cart}`), 200);
      const sum = view.items.reduce((s, i) => s + i.line_total_cents, 0);
      r.expect("Subtotal = sum of lines", `${money(view.subtotal_cents)} = ${money(sum)}`, view.subtotal_cents === sum && view.status === "OPEN");
    },
  },
  {
    id: "checkout-once",
    group: "Carts",
    title: "A cart is checked out at most once",
    what: "Checks out a cart, then tries again with a different coupon and tries to change its items.",
    test: "tests/test_checkout.py::test_checkout_of_a_used_cart_with_a_different_coupon_is_409",
    why: "Decision: The cart is the idempotency key for checkout",
    async run(r) {
      const { item, cart } = await r.quietly(async () => {
        const item = await plainProduct(r);
        return { item, cart: await newCart(r, [[item.id, 1]]) };
      });
      const order = r.must(await checkout(r, cart), 201);
      const other = await checkout(r, cart, { coupon_code: "NOTACOUPON" });
      r.expect("Check out again, other coupon", `${other.status} ${errorCode(other)}`, other.status === 409 && errorCode(other) === "CART_ALREADY_CHECKED_OUT");
      const named = other.json?.error?.details?.order_id;
      r.expect("It names the order", named, named === order.id);
      const edit = await r.call("PUT", `/carts/${cart}/items/${item.id}`, { quantity: 2 });
      r.expect("Change an item", `${edit.status} ${errorCode(edit)}`, edit.status === 409 && errorCode(edit) === "CART_ALREADY_CHECKED_OUT");
      const after = (await product(r, item.id)).stock;
      r.expect(`${item.name} stock`, `${item.stock} → ${after}`, after === item.stock - 1);
    },
  },
  {
    id: "price-change",
    group: "Carts",
    title: "A price change before checkout is caught",
    what: "Puts 2 of a product in a cart and reads the subtotal. An admin then raises the price by $1.00. The checkout sends the subtotal the shopper saw. Afterwards the price is put back.",
    test: "tests/test_checkout.py::test_changed_price_is_409_when_the_client_sends_its_subtotal",
    why: "Ambiguities and chosen semantics",
    async run(r) {
      const { item, cart } = await r.quietly(async () => {
        const item = await plainProduct(r);
        return { item, cart: await newCart(r, [[item.id, 2]]) };
      });
      const seen = r.must(await r.call("GET", `/carts/${cart}`), 200).subtotal_cents;
      try {
        r.must(await r.call("PATCH", `/admin/products/${item.id}`, { unit_price_cents: item.unit_price_cents + 100 }), 200);
        const res = await checkout(r, cart, { expected_subtotal_cents: seen });
        const d = res.json?.error?.details ?? {};
        r.expect("Checkout", `${res.status} ${errorCode(res)}`, res.status === 409 && errorCode(res) === "PRICE_CHANGED");
        r.expect("Seen → now", `${money(d.expected_subtotal_cents)} → ${money(d.actual_subtotal_cents)}`, d.expected_subtotal_cents === seen && d.actual_subtotal_cents === seen + 200);
        const view = r.must(await r.call("GET", `/carts/${cart}`), 200);
        r.expect("Cart after", view.status, view.status === "OPEN");
        const stock = (await product(r, item.id)).stock;
        r.expect("Stock taken", item.stock - stock, stock === item.stock);
      } finally {
        await r.call("PATCH", `/admin/products/${item.id}`, { unit_price_cents: item.unit_price_cents });
      }
    },
  },

  // ---------------- Checkout and orders ----------------
  {
    id: "retry",
    group: "Checkout and orders",
    title: "A retried checkout makes no second order",
    what: "Sends the checkout of one cart 5 times at the same moment, as a client that keeps retrying would.",
    test: "tests/test_checkout.py::test_concurrent_retries_of_one_cart_make_one_order",
    why: "Decision: The cart is the idempotency key for checkout",
    async run(r) {
      const { item, cart, placed } = await r.quietly(async () => {
        const item = await plainProduct(r);
        return { item, cart: await newCart(r, [[item.id, 1]]), placed: (await report(r)).orders_placed };
      });
      const results = await r.together("5 checkouts of one cart", Array.from({ length: 5 }, () => () => checkout(r, cart)));
      r.expect("Statuses", statuses(results), count(results, 201) === 1 && count(results, 200) === 4);
      const ids = new Set(results.map((e) => e.json?.id));
      r.expect("Distinct order ids", ids.size, ids.size === 1);
      const after = (await product(r, item.id)).stock;
      r.expect(`${item.name} stock`, `${item.stock} → ${after}`, after === item.stock - 1);
      const now = (await report(r)).orders_placed;
      r.expect("Orders placed", `${placed} → ${now}`, now === placed + 1);
    },
  },
  {
    id: "snapshot",
    group: "Checkout and orders",
    title: "An order keeps its prices after a product change",
    what: "Places an order, raises the product's price by $5.00, and reads the order again. Afterwards the price is put back.",
    test: "tests/test_checkout.py::test_order_keeps_its_prices_after_the_product_changes",
    why: "Decision: Orders copy each line at checkout",
    async run(r) {
      const { item, cart } = await r.quietly(async () => {
        const item = await plainProduct(r);
        return { item, cart: await newCart(r, [[item.id, 1]]) };
      });
      const order = r.must(await checkout(r, cart), 201);
      try {
        r.must(await r.call("PATCH", `/admin/products/${item.id}`, { unit_price_cents: item.unit_price_cents + 500 }), 200);
        const again = r.must(await r.call("GET", `/orders/${order.id}`), 200);
        r.expect("Line price", `${money(again.items[0].unit_price_cents)} (product now ${money(item.unit_price_cents + 500)})`, again.items[0].unit_price_cents === item.unit_price_cents);
        r.expect("Order unchanged", JSON.stringify(again) === JSON.stringify(order) ? "identical" : "different", JSON.stringify(again) === JSON.stringify(order));
      } finally {
        await r.call("PATCH", `/admin/products/${item.id}`, { unit_price_cents: item.unit_price_cents });
      }
    },
  },
  {
    id: "money",
    group: "Checkout and orders",
    title: "Money adds up in whole cents",
    what: "Checks out a few products with a coupon and redoes the arithmetic: line totals, subtotal, and a discount rounded down once on the whole order.",
    test: "tests/test_checkout.py::test_coupon_discount_rounds_down_and_redeems_the_coupon",
    why: "Money and rounding rules",
    async run(r) {
      const { coupon, cart } = await r.quietly(async () => {
        const coupon = await availableCoupon(r);
        const item = await plainProduct(r);
        const others = (await products(r)).filter((p) => p.id !== item.id && p.stock >= 1).slice(0, 1);
        const lines = [[item.id, 3], ...others.map((p) => [p.id, 1])];
        return { coupon, cart: await newCart(r, lines) };
      });
      const order = r.must(await checkout(r, cart, { coupon_code: coupon.code }), 201);
      const fields = [order.subtotal_cents, order.discount_cents, order.total_cents, ...order.items.flatMap((i) => [i.unit_price_cents, i.line_total_cents])];
      r.expect("Every amount is an integer", fields.every(Number.isInteger) ? "yes" : "no", fields.every(Number.isInteger));
      const linesOk = order.items.every((i) => i.line_total_cents === i.unit_price_cents * i.quantity);
      r.expect("Line total = price × quantity", linesOk ? "every line" : "no", linesOk);
      const sum = order.items.reduce((s, i) => s + i.line_total_cents, 0);
      r.expect("Subtotal = sum of lines", `${money(order.subtotal_cents)} = ${money(sum)}`, order.subtotal_cents === sum);
      const exact = (order.subtotal_cents * coupon.percent_off) / 100; // shown only, never used as money
      const rounded = Math.floor((order.subtotal_cents * coupon.percent_off) / 100);
      r.expect(`Discount ${coupon.percent_off}%`, `${exact} cents → ${order.discount_cents} (rounded down)`, order.discount_cents === rounded);
      r.expect("Total = subtotal − discount", money(order.total_cents), order.total_cents === order.subtotal_cents - order.discount_cents);
    },
  },
  {
    id: "errors",
    group: "Checkout and orders",
    title: "Each failure has its own error code",
    what: "Makes one request for each failure the API names and checks its status, its code, and the error shape {code, message, details}.",
    test: "tests/test_errors.py",
    why: "Error model",
    async run(r) {
      const setup = await r.quietly(async () => {
        const item = await plainProduct(r);
        const n = (await config(r)).coupon_every_n;
        const placed = (await report(r)).orders_placed;
        const used = (await coupons(r)).find((c) => c.status === "REDEEMED");
        const done = await newCart(r, [[item.id, 1]]);
        r.must(await checkout(r, done), 201);
        return { item, n, placed, used, done, empty: await newCart(r), full: await newCart(r, [[item.id, 1]]) };
      });
      const { item, n, placed, used, done, empty, full } = setup;
      const nobody = crypto.randomUUID();
      const cases = [
        ["VALIDATION_ERROR", 422, "GET", "/carts/not-a-uuid"],
        ["CART_NOT_FOUND", 404, "GET", `/carts/${nobody}`],
        ["ORDER_NOT_FOUND", 404, "GET", `/orders/${nobody}`],
        ["PRODUCT_NOT_FOUND", 404, "PUT", `/carts/${full}/items/999999999`, { quantity: 1 }],
        ["INSUFFICIENT_STOCK", 409, "PUT", `/carts/${full}/items/${item.id}`, { quantity: item.stock + 1 }],
        ["CART_ALREADY_CHECKED_OUT", 409, "PUT", `/carts/${done}/items/${item.id}`, { quantity: 2 }],
        ["CART_EMPTY", 422, "POST", `/carts/${empty}/checkout`],
        ["PRICE_CHANGED", 409, "POST", `/carts/${full}/checkout`, { expected_subtotal_cents: 1 }],
        ["COUPON_NOT_FOUND", 422, "POST", `/carts/${full}/checkout`, { coupon_code: "NO-SUCH-CODE" }],
        ["MILESTONE_NOT_REACHED", 409, "POST", "/admin/coupons", { milestone_order_count: (Math.floor(placed / n) + 1000) * n }],
        ["STOCK_WOULD_GO_NEGATIVE", 409, "PATCH", `/admin/products/${item.id}`, { stock_change: -(item.stock + 1) }],
        ["NOT_FOUND", 404, "GET", "/no-such-route"],
        ["METHOD_NOT_ALLOWED", 405, "DELETE", "/products"],
      ];
      if (n > 1) cases.push(["INVALID_MILESTONE", 422, "POST", "/admin/coupons", { milestone_order_count: n + 1 }]);
      if (used) cases.push(["COUPON_ALREADY_REDEEMED", 409, "POST", `/carts/${full}/checkout`, { coupon_code: used.code }]);
      for (const [code, status, method, path, body] of cases) {
        const res = await r.call(method, path, body);
        const e = res.json?.error;
        const shaped = e && typeof e.message === "string" && typeof e.details === "object";
        r.expect(code, `${res.status} ${e?.code}`, res.status === status && e?.code === code && shaped);
      }
      if (n === 1) r.expect("INVALID_MILESTONE", "not shown: with n = 1 every number is a milestone", null);
      if (!used) r.expect("COUPON_ALREADY_REDEEMED", "not shown yet: run a coupon check first", null);
    },
  },

  // ---------------- Coupons ----------------
  {
    id: "no-early-coupon",
    group: "Coupons",
    title: "No coupon before the nth order",
    what: "Asks for the coupon of the next milestone, which has not been reached, and for a number that is not a milestone.",
    test: "tests/test_coupons.py::test_a_milestone_not_reached_is_409",
    why: "Ambiguities and chosen semantics",
    async run(r) {
      const n = (await config(r)).coupon_every_n;
      const placed = (await report(r)).orders_placed;
      const before = (await coupons(r)).length;
      const next = (Math.floor(placed / n) + 1) * n;
      const res = await r.call("POST", "/admin/coupons", { milestone_order_count: next });
      r.expect(`Milestone ${next} with ${placed} orders`, `${res.status} ${errorCode(res)}`, res.status === 409 && errorCode(res) === "MILESTONE_NOT_REACHED");
      if (n > 1) {
        const odd = await r.call("POST", "/admin/coupons", { milestone_order_count: n + 1 });
        r.expect(`${n + 1} is not a multiple of ${n}`, `${odd.status} ${errorCode(odd)}`, odd.status === 422 && errorCode(odd) === "INVALID_MILESTONE");
      }
      const after = (await coupons(r)).length;
      r.expect("Coupons", `${before} → ${after}`, after === before);
    },
  },
  {
    id: "one-per-milestone",
    group: "Coupons",
    title: "One coupon per milestone, even when retried",
    what: "Finds a milestone that has been reached and has no coupon (placing orders until one is), then asks for its coupon 3 times at the same moment, and once more after.",
    test: "tests/test_coupons.py::test_concurrent_requests_for_one_milestone_make_one_coupon",
    why: "Decision: The admin names the milestone, which makes generation safe to retry",
    async run(r) {
      const milestone = await r.quietly(() => reachOpenMilestone(r));
      const body = { milestone_order_count: milestone };
      const results = await r.together(`3 requests for milestone ${milestone}`, [1, 2, 3].map(() => () => r.call("POST", "/admin/coupons", body)));
      r.expect("Statuses", statuses(results), count(results, 201) === 1 && count(results, 200) === 2);
      const codes = new Set(results.map((e) => e.json?.code));
      r.expect("Codes handed out", [...codes].join(", "), codes.size === 1);
      const retry = await r.call("POST", "/admin/coupons", body);
      r.expect("A later retry", `${retry.status} ${retry.json?.code}`, retry.status === 200 && codes.has(retry.json?.code));
      const made = (await coupons(r)).filter((c) => c.milestone_order_count === milestone).length;
      r.expect(`Coupons for milestone ${milestone}`, made, made === 1);
    },
  },
  {
    id: "redeem-once",
    group: "Coupons",
    title: "A coupon is redeemed only once",
    what: "Checks out one cart with a coupon, then a second cart with the same code.",
    test: "tests/test_checkout.py::test_used_coupon_is_409_and_nothing_changes",
    why: "Decision: Coupons are rows with a unique milestone",
    async run(r) {
      const { coupon, first, second } = await r.quietly(async () => {
        const item = await plainProduct(r);
        return { coupon: await availableCoupon(r), first: await newCart(r, [[item.id, 1]]), second: await newCart(r, [[item.id, 1]]) };
      });
      const a = await checkout(r, first, { coupon_code: coupon.code });
      r.expect("First cart", `${a.status}, discount ${money(a.json?.discount_cents ?? 0)}`, a.status === 201 && a.json.discount_cents > 0);
      const b = await checkout(r, second, { coupon_code: coupon.code });
      r.expect("Second cart", `${b.status} ${errorCode(b)}`, b.status === 409 && errorCode(b) === "COUPON_ALREADY_REDEEMED");
      const view = r.must(await r.call("GET", `/carts/${second}`), 200);
      r.expect("Second cart after", view.status, view.status === "OPEN");
      const c = (await coupons(r)).find((x) => x.code === coupon.code);
      r.expect(`Coupon ${coupon.code}`, `${c.status}, order ${c.order_id}`, c.status === "REDEEMED" && c.order_id === a.json.id);
    },
  },
  {
    id: "failed-keeps-coupon",
    group: "Coupons",
    title: "A failed checkout does not use up the coupon",
    what: "Puts the last unit of the limited product in a cart. An admin then takes that unit away, so the checkout with a coupon fails. The coupon must still be available, and work once the stock is back.",
    test: "tests/test_checkout.py::test_a_failure_after_the_coupon_is_redeemed_rolls_everything_back",
    why: "Transaction, concurrency and idempotency strategy",
    async run(r) {
      const { coupon, limited, cart } = await r.quietly(async () => {
        const coupon = await availableCoupon(r);
        const limited = await limitedProduct(r);
        await setStock(r, limited.id, 1);
        return { coupon, limited, cart: await newCart(r, [[limited.id, 1]]) };
      });
      r.must(await r.call("PATCH", `/admin/products/${limited.id}`, { stock_change: -1 }), 200);
      const fail = await checkout(r, cart, { coupon_code: coupon.code });
      r.expect("Checkout with no stock", `${fail.status} ${errorCode(fail)}`, fail.status === 409 && errorCode(fail) === "INSUFFICIENT_STOCK");
      const kept = (await coupons(r)).find((c) => c.code === coupon.code);
      r.expect(`Coupon ${coupon.code} after the failure`, kept.status, kept.status === "AVAILABLE");
      r.must(await r.call("PATCH", `/admin/products/${limited.id}`, { stock_change: 1 }), 200);
      const ok = await checkout(r, cart, { coupon_code: coupon.code });
      r.expect("Same cart, stock back", `${ok.status}, coupon ${ok.json?.coupon_code}`, ok.status === 201 && ok.json.coupon_code === coupon.code);
    },
  },
  {
    id: "coupon-race",
    group: "Coupons",
    title: "Two checkouts at once cannot both use a coupon",
    what: "Fills two carts with one item each and sends both checkouts with the same coupon at the same moment.",
    test: "tests/test_checkout.py::test_concurrent_checkouts_redeem_a_coupon_once",
    why: "Decision: Coupons are rows with a unique milestone",
    async run(r) {
      const { coupon, item, carts } = await r.quietly(async () => {
        const item = await plainProduct(r);
        const coupon = await availableCoupon(r);
        const carts = [await newCart(r, [[item.id, 1]]), await newCart(r, [[item.id, 1]])];
        return { coupon, item: await product(r, item.id), carts };
      });
      const results = await r.together("2 checkouts, one coupon", carts.map((c) => () => checkout(r, c, { coupon_code: coupon.code })));
      r.expect("Statuses", statuses(results), count(results, 201) === 1 && count(results, 409) === 1);
      const winner = results.find((e) => e.status === 201);
      const loser = results.find((e) => e.status === 409);
      r.expect("The 409", errorCode(loser), errorCode(loser) === "COUPON_ALREADY_REDEEMED");
      const loserCart = carts[results.indexOf(loser)];
      const view = loser && r.must(await r.call("GET", `/carts/${loserCart}`), 200);
      r.expect("Losing cart", view?.status, view?.status === "OPEN");
      const c = (await coupons(r)).find((x) => x.code === coupon.code);
      r.expect(`Coupon ${coupon.code}`, `${c.status}, used by the winner: ${c.order_id === winner?.json?.id}`, c.status === "REDEEMED" && c.order_id === winner?.json?.id);
      const after = (await product(r, item.id)).stock;
      r.expect(`${item.name} stock`, `${item.stock} → ${after} (one sale)`, after === item.stock - 1);
    },
  },
  {
    id: "never-negative",
    group: "Coupons",
    title: "A discount never makes a total negative",
    what: "Uses a coupon on the cheapest product. The server refuses an x above 100 at start, so a coupon takes at most the whole subtotal; the 100% case is proven in the unit test.",
    test: "tests/test_pricing.py::test_full_discount_makes_total_zero_never_negative",
    why: "Money and rounding rules",
    async run(r) {
      const x = (await config(r)).coupon_percent_x;
      r.expect("x (percent off)", x, x >= 1 && x <= 100);
      const { coupon, cart } = await r.quietly(async () => {
        const item = await plainProduct(r);
        return { coupon: await availableCoupon(r), cart: await newCart(r, [[item.id, 1]]) };
      });
      const order = r.must(await checkout(r, cart, { coupon_code: coupon.code }), 201);
      r.expect("Discount ≤ subtotal", `${money(order.discount_cents)} ≤ ${money(order.subtotal_cents)}`, order.discount_cents <= order.subtotal_cents);
      r.expect("Total", money(order.total_cents), order.total_cents >= 0 && order.total_cents === order.subtotal_cents - order.discount_cents);
    },
  },

  // ---------------- Administration ----------------
  {
    id: "report-reconciles",
    group: "Administration",
    title: "The report reconciles with orders and coupons",
    what: "Reads the report and the coupons, places one order with a coupon, reads them again, and checks that every number moved by exactly that order. Then checks the report's own totals against each other.",
    test: "tests/test_report.py::test_report_reconciles_with_the_orders_and_coupons_the_api_returns",
    why: "Decision: The report reads one REPEATABLE READ, READ ONLY snapshot",
    async run(r) {
      const { coupon, item, cart } = await r.quietly(async () => {
        const item = await plainProduct(r);
        return { coupon: await availableCoupon(r), item, cart: await newCart(r, [[item.id, 2]]) };
      });
      const before = await report(r);
      const order = r.must(await checkout(r, cart, { coupon_code: coupon.code }), 201);
      const after = await report(r);
      const list = await coupons(r);
      const fetched = r.must(await r.call("GET", `/orders/${order.id}`), 200);
      const moved = (key, by) => r.expect(key, `${before[key]} → ${after[key]} (+${by})`, after[key] === before[key] + by);
      moved("orders_placed", 1);
      moved("gross_revenue_cents", fetched.subtotal_cents);
      moved("discounts_cents", fetched.discount_cents);
      moved("net_revenue_cents", fetched.total_cents);
      const sold = (rep) => rep.products.find((p) => p.product_id === item.id);
      r.expect(`${item.name} sold`, `${sold(before).quantity_sold} → ${sold(after).quantity_sold}`, sold(after).quantity_sold === sold(before).quantity_sold + 2);
      r.expect("Net = gross − discounts", money(after.net_revenue_cents), after.net_revenue_cents === after.gross_revenue_cents - after.discounts_cents);
      const byProduct = after.products.reduce((s, p) => s + p.revenue_cents, 0);
      r.expect("Gross = sum of product revenue", money(byProduct), byProduct === after.gross_revenue_cents);
      const counted = { generated: list.length, available: list.filter((c) => c.status === "AVAILABLE").length, redeemed: list.filter((c) => c.status === "REDEEMED").length };
      r.expect("Coupons: report = list", JSON.stringify(after.coupons), JSON.stringify(after.coupons) === JSON.stringify(counted));
    },
  },
  {
    id: "report-read-only",
    group: "Administration",
    title: "Reading the report changes nothing",
    what: "Reads the report, the coupons and the products, then reads all three again. Nothing else runs in between, so they must be identical.",
    test: "tests/test_report.py::test_report_changes_nothing",
    why: "Decision: The report reads one REPEATABLE READ, READ ONLY snapshot",
    async run(r) {
      const first = [await report(r), await coupons(r), await products(r)];
      const second = [await report(r), await coupons(r), await products(r)];
      ["Report", "Coupons", "Products"].forEach((name, i) => {
        const same = JSON.stringify(first[i]) === JSON.stringify(second[i]);
        r.expect(name, same ? "identical" : "changed", same);
      });
    },
  },
];
