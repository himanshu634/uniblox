# API

Base URL: `http://localhost:8000` (`make dev`). Interactive OpenAPI docs: http://localhost:8000/docs. Each route there lists its error codes. To check the requirements against these endpoints in a browser, open http://localhost:8000/ui/ (see the README).

All bodies are JSON. All money is integer cents (`1999` means $19.99). There is no authentication. Holding a cart id is what gives access to the cart. Endpoints under `/admin` are the administrator operations.

| Endpoint | Who | Status |
|---|---|---|
| [`GET /products`](#get-products) | Shopper | done |
| [`POST /carts`](#post-carts) | Shopper | done |
| [`GET /carts/{cart_id}`](#get-cartscart_id) | Shopper | done |
| [`PUT /carts/{cart_id}/items/{product_id}`](#put-cartscart_iditemsproduct_id) | Shopper | done |
| [`DELETE /carts/{cart_id}/items/{product_id}`](#delete-cartscart_iditemsproduct_id) | Shopper | done |
| [`POST /carts/{cart_id}/checkout`](#post-cartscart_idcheckout) | Shopper | done |
| [`GET /orders/{order_id}`](#get-ordersorder_id) | Shopper | done |
| [`POST /admin/coupons`](#post-admincoupons) | **Admin** | done |
| [`GET /admin/coupons`](#get-admincoupons) | **Admin** | done |
| [`GET /admin/report`](#get-adminreport) | **Admin** | done |
| [`GET /admin/config`](#get-adminconfig) | **Admin** | done |
| [`PATCH /admin/products/{product_id}`](#patch-adminproductsproduct_id) | **Admin** | done |

## Errors

Every error has the same shape, whatever caused it:

```json
{
  "error": {
    "code": "INSUFFICIENT_STOCK",
    "message": "Not enough stock for product 6.",
    "details": {"items": [{"product_id": 6, "requested": 3, "available": 2}]}
  }
}
```

Clients branch on `code`. `message` is for people and can change. `details` holds the values a client needs to act, and its keys are stable for each code.

| HTTP status | Meaning | Codes |
|---|---|---|
| 404 | The id in the path does not exist | `CART_NOT_FOUND`, `PRODUCT_NOT_FOUND`, `ORDER_NOT_FOUND` |
| 409 | The request is valid, but conflicts with the current state. It may succeed later or after a change. | `INSUFFICIENT_STOCK`, `CART_ALREADY_CHECKED_OUT`, `PRICE_CHANGED`, `COUPON_ALREADY_REDEEMED`, `MILESTONE_NOT_REACHED`, `STOCK_WOULD_GO_NEGATIVE` |
| 422 | The request can never be valid as sent | `VALIDATION_ERROR`, `CART_EMPTY`, `COUPON_NOT_FOUND`, `INVALID_MILESTONE` |

The `details` of each code:

| Code | `details` |
|---|---|
| `CART_NOT_FOUND` | `cart_id` |
| `PRODUCT_NOT_FOUND` | `product_id` |
| `ORDER_NOT_FOUND` | `order_id` |
| `INSUFFICIENT_STOCK` | `items`: one `{product_id, requested, available}` per line that is short. A cart change has one entry; checkout lists every short line. |
| `CART_ALREADY_CHECKED_OUT` | `cart_id`, `order_id` (the order the cart became) |
| `CART_EMPTY` | `cart_id` |
| `PRICE_CHANGED` | `expected_subtotal_cents`, `actual_subtotal_cents` |
| `COUPON_NOT_FOUND`, `COUPON_ALREADY_REDEEMED` | `coupon_code` (upper case, as matched) |
| `INVALID_MILESTONE` | `milestone_order_count` (as sent), `every_n` |
| `MILESTONE_NOT_REACHED` | `milestone_order_count` (as sent), `orders_placed` |
| `STOCK_WOULD_GO_NEGATIVE` | `product_id`, `stock` (now), `stock_change` (as sent) |
| `VALIDATION_ERROR` | `errors`, see below |
| 500 | An unexpected server failure. The message is fixed and `details` is empty; the cause is in the server log. | `INTERNAL_ERROR` |

`VALIDATION_ERROR` lists each bad field in `details.errors`, as `{"field": "body.quantity", "message": "..."}`. The field is `path.<name>` or `body.<name>`. An unknown route returns `404 NOT_FOUND`, and a wrong method returns `405 METHOD_NOT_ALLOWED`, in the same shape.

When a request has more than one problem, each endpoint below lists its errors in the order they are checked. The first one found is returned.

## Products

### `GET /products`

All products with their current price and stock, ordered by id.

**200**

```json
[
  {"id": 1, "name": "Classic T-shirt", "unit_price_cents": 1999, "stock": 100},
  {"id": 6, "name": "Limited edition hoodie", "unit_price_cents": 7999, "stock": 2}
]
```

No error cases.

## Carts

A cart holds products and quantities only, never prices. Every cart response is the **cart view**: each line at the product's current price, and the subtotal.

```json
{
  "id": "19ac5b93-9219-43d7-bab5-4ed542fa83fc",
  "status": "OPEN",
  "items": [
    {
      "product_id": 1,
      "name": "Classic T-shirt",
      "unit_price_cents": 1999,
      "quantity": 2,
      "line_total_cents": 3998,
      "available_stock": 100
    }
  ],
  "subtotal_cents": 3998
}
```

| Field | Meaning |
|---|---|
| `status` | `OPEN`, or `CHECKED_OUT` once it has become an order. A checked-out cart is read-only. |
| `items` | Ordered by `product_id` |
| `unit_price_cents` | The product's price now. It can change until checkout commits. |
| `available_stock` | The product's stock now. Stock is not reserved for the cart; checkout checks it again. |
| `subtotal_cents` | The sum of `line_total_cents` |

### `POST /carts`

Creates an empty cart. No request body.

**201** with the cart view: `{"id": "...", "status": "OPEN", "items": [], "subtotal_cents": 0}`.

No error cases.

### `GET /carts/{cart_id}`

The cart view. This works for a checked-out cart too. It shows current prices, and the order holds what was charged.

**200** with the cart view.

| Status | Code | When |
|---|---|---|
| 422 | `VALIDATION_ERROR` | `cart_id` is not a UUID |
| 404 | `CART_NOT_FOUND` | No cart has this id. `details.cart_id` |

### `PUT /carts/{cart_id}/items/{product_id}`

Sets the exact quantity of a product in the cart. It adds the line if the product is not there, and replaces the quantity if it is. Sending the same request again gives the same cart, so it is safe to retry.

**Request**

```json
{"quantity": 2}
```

`quantity` must be a JSON integer of 1 or more. `0`, negative numbers, `1.5`, `"2"`, `true` and `null` are refused. To remove a line, use `DELETE`.

**200** with the cart view.

| Status | Code | When |
|---|---|---|
| 422 | `VALIDATION_ERROR` | `cart_id` is not a UUID, `product_id` is not an integer from 1 to 2^63-1, or `quantity` is not valid |
| 404 | `CART_NOT_FOUND` | No cart has this id |
| 409 | `CART_ALREADY_CHECKED_OUT` | The cart is already an order. `details`: `cart_id`, `order_id` |
| 404 | `PRODUCT_NOT_FOUND` | No product has this id. `details.product_id` |
| 409 | `INSUFFICIENT_STOCK` | `quantity` is more than the product's stock now. `details.items` has one entry: `product_id`, `requested`, `available` |

### `DELETE /carts/{cart_id}/items/{product_id}`

Removes a product from the cart. If the product is not in the cart, nothing changes and the response is still 200, so a retried delete does not fail. No request body.

**200** with the cart view.

| Status | Code | When |
|---|---|---|
| 422 | `VALIDATION_ERROR` | `cart_id` is not a UUID, or `product_id` is not an integer from 1 to 2^63-1 |
| 404 | `CART_NOT_FOUND` | No cart has this id |
| 409 | `CART_ALREADY_CHECKED_OUT` | The cart is already an order. `details`: `cart_id`, `order_id` |

## Checkout and orders

### `POST /carts/{cart_id}/checkout`

Turns the cart into an order, at the prices and stock at that moment. The stock is taken, the cart becomes `CHECKED_OUT`, and a coupon, if one was sent, is redeemed. All of it happens in one transaction: a checkout that fails changes nothing, so the stock stays and the coupon stays available.

There is no payment step. A checkout that commits counts as paid (see `DECISIONS.md`).

**Request.** The body is optional, and so is each field:

```json
{"coupon_code": "SAVE10", "expected_subtotal_cents": 3998}
```

| Field | Meaning |
|---|---|
| `coupon_code` | A coupon to apply. It is matched case-insensitively, and surrounding spaces are ignored. 1 to 64 characters. |
| `expected_subtotal_cents` | The subtotal that the client showed the shopper, as a JSON integer of 0 or more. If the subtotal at checkout is different because a price changed, checkout fails with `PRICE_CHANGED` and charges nothing. Leave it out to accept the current prices. |

**201** with the new order:

```json
{
  "id": "5b7e1f0c-8a52-4c5e-9d0e-2f6a1c3b4d5e",
  "cart_id": "19ac5b93-9219-43d7-bab5-4ed542fa83fc",
  "items": [
    {
      "product_id": 1,
      "product_name": "Classic T-shirt",
      "unit_price_cents": 1999,
      "quantity": 1,
      "line_total_cents": 1999
    }
  ],
  "subtotal_cents": 1999,
  "coupon_code": "SAVE10",
  "discount_percent": 10,
  "discount_cents": 199,
  "total_cents": 1800,
  "placed_at": "2026-12-07T10:15:00.123456Z"
}
```

`total_cents = subtotal_cents - discount_cents`. The discount is `subtotal_cents * discount_percent // 100`: it is rounded down to a whole cent, once, on the whole order. Without a coupon, `coupon_code` and `discount_percent` are `null` and `discount_cents` is `0`. Each line is a copy of the product's name and price at checkout, so later product changes do not change the order.

**200 for a retry.** If the cart is already checked out and the request has the same coupon as its order (or neither has one), the response is `200` with the existing order. Nothing changes and no stock is taken. A client that timed out can therefore send the same request again. `expected_subtotal_cents` is ignored on a retry.

Errors, in the order they are checked:

| Status | Code | When |
|---|---|---|
| 422 | `VALIDATION_ERROR` | `cart_id` is not a UUID, or a body field is not valid (`"100"`, `1.5`, `-1` or `true` for the subtotal; an empty or too-long coupon code) |
| 404 | `CART_NOT_FOUND` | No cart has this id |
| 409 | `CART_ALREADY_CHECKED_OUT` | The cart is already an order, and this request has a different coupon from that order. `details`: `cart_id`, `order_id` |
| 422 | `CART_EMPTY` | The cart has no items. `details.cart_id` |
| 409 | `INSUFFICIENT_STOCK` | At least one line wants more than the stock now. `details.items` lists every short line: `product_id`, `requested`, `available` |
| 409 | `PRICE_CHANGED` | `expected_subtotal_cents` was sent, and the subtotal now is different. `details`: `expected_subtotal_cents`, `actual_subtotal_cents` |
| 422 | `COUPON_NOT_FOUND` | No coupon has this code. `details.coupon_code` |
| 409 | `COUPON_ALREADY_REDEEMED` | The coupon was used by another order. `details.coupon_code` |

### `GET /orders/{order_id}`

The order, exactly as checkout returned it.

**200** with the order.

| Status | Code | When |
|---|---|---|
| 422 | `VALIDATION_ERROR` | `order_id` is not a UUID |
| 404 | `ORDER_NOT_FOUND` | No order has this id. `details.order_id` |

## Admin

There is no authentication. Every endpoint under `/admin` is an administrator operation, and a real deployment would put it behind admin authentication.

The coupon rule has two settings, read from the environment (see `.env.example`):

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `n` | `COUPON_EVERY_N` | 5 | Every nth placed order earns one coupon: at 5, 10, 15 ... orders |
| `x` | `COUPON_PERCENT_X` | 10 | The percent off of each new coupon (1 to 100). A coupon keeps the percent it was made with. |

### `POST /admin/coupons`

Makes the coupon for one milestone (n, 2n, 3n ...). Every placed order counts toward the milestones, including orders that used a coupon. A milestone the administrator missed can still be claimed later, in any order.

**Request**

```json
{"milestone_order_count": 5}
```

`milestone_order_count` is required: a JSON integer of 1 or more. To find the open milestones, take the multiples of `n` up to `orders_placed` (from `GET /admin/report`) and leave out those in `GET /admin/coupons`.

**Safe to retry.** The milestone is the key of the request. If it already has its coupon, the response is **200** with that coupon, whether it is still available or already used, and nothing new is made. A retry after a lost response therefore gets the same coupon.

**201** with the new coupon:

```json
{
  "code": "K7QM2XWRAP",
  "milestone_order_count": 5,
  "percent_off": 10,
  "status": "AVAILABLE",
  "created_at": "2026-12-07T10:20:00.000000Z",
  "redeemed_at": null,
  "order_id": null
}
```

The code is 10 random characters, upper case, without the look-alikes 0, O, 1, I and L. Anyone with the code can use it once, at checkout. It never expires.

| Status | Code | When |
|---|---|---|
Errors, in the order they are checked:

| Status | Code | When |
|---|---|---|
| 422 | `VALIDATION_ERROR` | No body, or `milestone_order_count` is missing or not a JSON integer from 1 to 2^31-1 |
| 422 | `INVALID_MILESTONE` | The number is not a multiple of `n`. `details`: `milestone_order_count`, `every_n` |
| 409 | `MILESTONE_NOT_REACHED` | Fewer orders than the milestone have been placed. `details`: `milestone_order_count`, `orders_placed` |

A milestone that already has its coupon is checked first, before these errors, so a retry gets its coupon back even if `n` has changed since. Several calls for the same milestone at the same time make one coupon: one call gets 201, the others 200 with the same coupon.

### `GET /admin/coupons`

Every coupon, lowest milestone first, in the shape above. `status` is `AVAILABLE` or `REDEEMED`. A redeemed coupon has `redeemed_at` and the `order_id` of the order that used it.

**200** with a list of coupons. No error cases.

### `GET /admin/report`

A summary of every placed order and every coupon. It never changes anything, so it is safe to call again. All its numbers come from one snapshot of the database, so they agree with each other even while orders are being placed.

**200**. In this example, six orders of one T-shirt each were placed; the coupon for the 5th order was used on the 6th (10% of 1999 is 199).

```json
{
  "orders_placed": 6,
  "gross_revenue_cents": 11994,
  "discounts_cents": 199,
  "net_revenue_cents": 11795,
  "products": [
    {"product_id": 1, "name": "Classic T-shirt", "quantity_sold": 6, "revenue_cents": 11994},
    {"product_id": 2, "name": "Denim jeans", "quantity_sold": 0, "revenue_cents": 0}
  ],
  "coupons": {"generated": 1, "available": 0, "redeemed": 1}
}
```

| Field | Meaning | Reconciles with |
|---|---|---|
| `orders_placed` | The number of orders | The orders that `GET /orders/{id}` returns |
| `gross_revenue_cents` | Revenue before discounts | The sum of the orders' `subtotal_cents`, and the sum of `products[].revenue_cents` |
| `discounts_cents` | Discounts given by coupons | The sum of the orders' `discount_cents` |
| `net_revenue_cents` | Revenue after discounts | The sum of the orders' `total_cents`, and `gross - discounts` |
| `products` | Every product by id, including products that have not sold. `name` is the name now; each order keeps the name it was sold under. | The orders' lines, by `product_id` |
| `coupons` | Coupons made, still available, and used | `GET /admin/coupons`. `redeemed` is also the number of orders with a `coupon_code`. |

No error cases.

### `GET /admin/config`

The coupon rule's two settings, as the server read them from the environment. A client needs `n` to work out the milestones: the multiples of `n` up to `orders_placed`.

**200**

```json
{"coupon_every_n": 5, "coupon_percent_x": 10}
```

No error cases.

### `PATCH /admin/products/{product_id}`

Changes a product's price, its stock, or both.

**Request.** Send at least one field:

```json
{"unit_price_cents": 2199, "stock_change": 10}
```

| Field | Meaning |
|---|---|
| `unit_price_cents` | The new price, a JSON integer of 1 or more. Open carts show it at once; placed orders keep the price they were charged. |
| `stock_change` | An amount to add to the stock (a restock), or a negative amount to take from it. A JSON integer, not 0. It is an amount, not a new value, so two changes at once both count. |

**200** with the product, as in `GET /products`.

| Status | Code | When |
|---|---|---|
| 422 | `VALIDATION_ERROR` | `product_id` is not valid, no field is sent, `stock_change` is 0, or a field is not a JSON integer in range |
| 404 | `PRODUCT_NOT_FOUND` | No product has this id |
| 409 | `STOCK_WOULD_GO_NEGATIVE` | `stock_change` would take the stock below 0. Nothing changes, not even the price. `details`: `product_id`, `stock`, `stock_change` |

## Concurrency

Every change to a cart locks the cart's row first, and so does checkout. Changes to one cart therefore run one at a time, and an item edit cannot slip in while the cart is turning into an order. `tests/test_carts.py::test_concurrent_puts_of_one_new_item_all_succeed` sends ten PUTs of the same new product to one cart at once. All ten succeed and the cart has one line.

Checkout then locks the cart's products in id order, then the coupon. The race tests in `tests/test_checkout.py` hold one of those locks, queue several checkouts behind it, and then let it go:

| Test | Requests | Result |
|---|---|---|
| `test_concurrent_checkouts_never_oversell` | 5 carts want the last unit of a product | One 201, four 409 `INSUFFICIENT_STOCK`, stock 0 |
| `test_concurrent_retries_of_one_cart_make_one_order` | 5 checkouts of one cart | One 201, four 200 with the same order, stock taken once |
| `test_concurrent_checkouts_redeem_a_coupon_once` | 2 carts with one coupon | One 201, one 409 `COUPON_ALREADY_REDEEMED`. The other cart is still open and keeps its stock. |

The admin endpoints have their own:

| Test | Requests | Result |
|---|---|---|
| `tests/test_coupons.py::test_concurrent_requests_for_one_milestone_make_one_coupon` | 3 requests for milestone 2 at once | One 201, two 200 with the same coupon |
| `tests/test_report.py::test_report_reads_one_snapshot_while_an_order_commits` | An order commits in the middle of a report | The report does not count it, and its numbers still add up |
| `tests/test_admin_products.py::test_concurrent_restocks_all_count` | 5 restocks of +1 | Stock rises by exactly 5 |

## Try it

```bash
curl -s localhost:8000/products
CART=$(curl -s -X POST localhost:8000/carts | python3 -c "import sys, json; print(json.load(sys.stdin)['id'])")
curl -s -X PUT localhost:8000/carts/$CART/items/1 -H 'content-type: application/json' -d '{"quantity": 2}'
curl -s -X PUT localhost:8000/carts/$CART/items/6 -H 'content-type: application/json' -d '{"quantity": 3}'   # 409 INSUFFICIENT_STOCK
curl -s -X PUT localhost:8000/carts/$CART/items/6 -H 'content-type: application/json' -d '{"quantity": 2}'
curl -s localhost:8000/carts/$CART
curl -s -i -X POST localhost:8000/carts/$CART/checkout   # 201 with the order
curl -s -i -X POST localhost:8000/carts/$CART/checkout   # 200, the same order: a retry is safe

CART2=$(curl -s -X POST localhost:8000/carts | python3 -c "import sys, json; print(json.load(sys.stdin)['id'])")
curl -s -X PUT localhost:8000/carts/$CART2/items/6 -H 'content-type: application/json' -d '{"quantity": 1}'   # 409: the hoodie is sold out

# Admin
curl -s -X PATCH localhost:8000/admin/products/6 -H 'content-type: application/json' -d '{"stock_change": 5}'   # restock
curl -s -X POST localhost:8000/admin/coupons -H 'content-type: application/json' -d '{"milestone_order_count": 5}'   # 409 until 5 orders are placed (n = 5)
curl -s localhost:8000/admin/coupons
curl -s localhost:8000/admin/report
curl -s localhost:8000/admin/config
```
