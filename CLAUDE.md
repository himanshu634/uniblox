# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Status

This repository is a take-home assignment: a checkout and rewards backend for an ecommerce store. The full brief is in `assignment.md`. Read it before you make design decisions. The stack is FastAPI + Postgres 17 + SQLAlchemy 2.0 (psycopg3) + Alembic, managed with `uv`; the approved design is in `docs/LLD.md`, the endpoints in `docs/API.md`. All endpoints are built: products, carts, checkout, orders and admin (coupons, report, product changes, config). `frontend/` is a plain HTML reviewer UI served at `/ui/` that runs each requirement as a check (`frontend/checks.js`); add a check there when a new rule is added. `DECISIONS.md` has every section the brief asks for; keep it current with each change.

## Commands

All commands go through the `Makefile` (`make help` lists them). README.md documents setup for reviewers.

```bash
make setup                                        # uv sync, create .env, build + start Postgres, migrate, seed
make dev                                          # dev server on :8000 (entrypoint app.main:app)
make test                                         # full test suite (needs Postgres up)
make test-one T=tests/test_health.py::test_health # one test
make lint                                         # ruff check + format check
make load ARGS="--carts 500"                      # load test a running server (make run); see docs/LOAD_TEST.md
make migrate                                      # alembic upgrade head on the dev DB
make seed                                         # sample products (app/seed.py), only if products is empty
make migration M="what changed"                   # autogenerate from app/models.py; read the file before committing
make db-reset                                     # drop the volume, fresh Postgres (re-runs docker/db/init), migrate, seed
```

Postgres runs from `docker/db/Dockerfile` (postgres:17) via `compose.yaml`. The init script creates `uniblox` (app) and `uniblox_test` (tests); URLs are in `.env.example` and default in `app/domain/config.py`.

## Architecture

- `app/api/*.py` routers only translate HTTP: one service call per request, sync `def` routes (they run on the thread pool, so requests really overlap). Declare each route's error codes with `responses=error_responses(...)` from `app/schemas.py`.
- `app/services/*.py` take a `Session` argument and wrap their work in one `with session.begin():`. Build the response model inside that block. Never import `SessionLocal` in a service: the tests route traffic to `uniblox_test` by overriding `get_session`.
- Failures: raise `DomainError(ErrorCode.X, message, details)`. Add new codes to `ErrorCode` and `HTTP_STATUS` in `app/domain/errors.py` (404 unknown id, 422 invalid input, 409 conflict with current state), and to the error table in `docs/API.md`. `app/main.py` turns every error into `{"error": {"code", "message", "details"}}`.
- Locks, always in this order: cart row (`FOR UPDATE`), then product rows by id, then the coupon. Cart item edits take the cart lock.
- Money: only through `app/domain/pricing.py` (integer cents).
- Stock changes are relative SQL (`SET stock = stock - :quantity`, `stock + :change`), never a number worked out in Python, so `CHECK stock >= 0` still refuses an oversell if a lock is ever missed.
- Race tests: hold the contested lock on the `db` session, start the requests in threads (one `TestClient(app, raise_server_exceptions=False)` each), call `wait_until_blocked(n)`, then `db.commit()` to release. Check that the test fails with the lock removed; a race test that passes either way proves nothing.

## Schema rules

- Tables are in `app/models.py`. Every schema change goes through a new Alembic migration; never edit an applied one. Run `uv run alembic check` to confirm the models and migrations agree.
- A naming convention names every constraint (`ck_<table>_<name>`, `uq_<table>_<column>`). Tests match on these names, and services can map an `IntegrityError` to an error code by name.
- `tests/conftest.py` rebuilds `uniblox_test` from the migrations once per run and truncates all tables after each test, so tests can commit for real (needed for concurrency tests).

## What the grader looks for

The assignment says the CRUD endpoints are the easy part. Most of the grade goes to correctness under retries and concurrency, and to `DECISIONS.md`. Every change should keep these invariants, and a test should exercise each one:

- **No oversell.** Concurrent checkouts must never take inventory below zero.
- **Idempotent checkout.** A retried checkout request must not create a second order or take inventory twice. Also, a cart is checked out at most once.
- **Coupons.** A coupon is redeemed at most once, even when two checkouts use it at the same time. A checkout that fails must not consume or lose the coupon. Coupon generation needs the nth-order milestone, and makes at most one coupon per milestone. `n` and `x` are configuration values.
- **Money.** Do not use floating point. Discounts are deterministic, and an order total is never negative. Write the rounding rule down.
- **Order snapshots.** An order stores the line prices and the calculation of its total. Later product changes must not change a past order.
- **Reports are read-only.** The admin report never changes state, and it reconciles exactly with the orders and coupons that the API returns.
- **Distinguishable errors.** Each failure (invalid product, invalid quantity, out of stock, cart already checked out, invalid or used coupon, and so on) gets its own code that a client can read.

## Required deliverables

Make sure these exist before you call the work done:

- Repeatable setup and run instructions, with seed data: at least 5 products, and at least one with limited inventory. Do not depend on private services or credentials.
- API documentation for every endpoint: request, response, status codes and the important error cases. Mark the admin endpoints (coupon generation and the report). Auth is not needed.
- Focused tests. At least one test must run competing or repeated operations, not only happy paths in sequence.
- `DECISIONS.md`, which carries a lot of weight. It must cover all the sections that `assignment.md` lists: invariants, ambiguities and the semantics chosen, at least 5 decisions in the Context / Options / Choice / Why / Consequences format, the concurrency and idempotency strategy, money rules, the error model, what was implemented and what was deferred, multi-instance and scale evolution, AI use (with an example of AI output that was corrected or rejected), and the next two hours. Add to it as each decision is made. Do not leave it until the end.
- Meaningful, incremental commits. The history is reviewed.

## Constraints on how to work

- Timebox is 4–6 hours. Choose correctness over features, and record the deferred items in `DECISIONS.md` instead of building them.
- A frontend is optional and gives little credit. Do not build one unless asked.
- An in-memory store is allowed only if it still shows how overlapping requests keep the invariants. It must also explain how the design changes with several instances and a production database.
- The candidate must be able to explain every line in a follow-up interview. Keep the code small and easy to read, and do not add abstractions that the brief does not need.
