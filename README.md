# Uniblox checkout and rewards service

A backend for an ecommerce store. Customers add products to a cart and check out. Every nth order makes a discount coupon available, and an admin hands it out. The service keeps stock, coupons and money correct when requests are retried or arrive at the same time.

## Tech stack

- Python 3.13, FastAPI
- Postgres 17 (Docker), SQLAlchemy 2.0 with psycopg 3, Alembic migrations
- pytest, ruff
- uv for dependencies, make for commands
- Reviewer UI: plain HTML and JavaScript, served by the API (no build step)

## Start the project

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), [Docker](https://docs.docker.com/get-docker/) (running) with Compose v2, and `make`. No credentials are needed.

```bash
make setup   # install dependencies, create .env, start Postgres, migrate, seed 6 products
make dev     # start the API on http://localhost:8000
```

## Open the UI

- **Reviewer UI: http://localhost:8000/ui/** runs each requirement of [assignment.md](assignment.md) as a live check (oversell, retries, coupons, money, snapshots, error codes, report). Press **Run all**. Each check shows its requests, responses and the matching test.
- API docs: http://localhost:8000/docs
- Health: http://localhost:8000/health

The checks place real orders in the dev database. Run `make db-reset` for a fresh one.

## Test

```bash
make test    # needs Postgres up (make setup starts it)
make lint
```

## More

- [docs/API.md](docs/API.md): every endpoint, status codes and error codes
- [DECISIONS.md](DECISIONS.md): design decisions, concurrency and idempotency, deferred work
- [docs/SYSTEM_DESIGN.md](docs/SYSTEM_DESIGN.md), [docs/LOAD_TEST.md](docs/LOAD_TEST.md): concepts and load test results
- `make help` lists all commands. Settings (`COUPON_EVERY_N`, `COUPON_PERCENT_X`, database pool) are in `.env`. With `--workers N`, keep `N × (DB_POOL_SIZE + DB_MAX_OVERFLOW)` below Postgres `max_connections` (100).
