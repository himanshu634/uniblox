# Uniblox checkout and rewards service

A backend for an ecommerce store. Customers create carts and check out, and every nth order makes a discount coupon available. The brief is in [assignment.md](assignment.md), and the draft design is in [docs/LLD.md](docs/LLD.md).

**Status:** every endpoint is built: products, carts, checkout, orders, and the admin endpoints (coupons, report, product changes, config). See [docs/API.md](docs/API.md) for the endpoints, [DECISIONS.md](DECISIONS.md) for the design decisions, [docs/SYSTEM_DESIGN.md](docs/SYSTEM_DESIGN.md) for the concepts behind them, [docs/LOAD_TEST.md](docs/LOAD_TEST.md) for the load test results, and http://localhost:8000/ui/ to check the requirements in a browser.

## Stack

- Python 3.13, FastAPI
- Postgres 17, running locally in Docker
- SQLAlchemy 2.0 with psycopg 3, and Alembic for migrations
- pytest for tests, ruff for lint and formatting
- uv for dependencies, make for commands

## Prerequisites

- [uv](https://docs.astral.sh/uv/getting-started/installation/). It installs Python 3.13 if you do not have it.
- [Docker](https://docs.docker.com/get-docker/) with Docker Compose v2. Docker must be running.
- `make`. It comes with macOS (Xcode Command Line Tools) and most Linux distributions.

No private services or credentials are needed.

## Quick start

```bash
make setup   # install dependencies, create .env, start Postgres in Docker, apply migrations, seed products
make dev     # start the API on http://localhost:8000
```

Then open:

- http://localhost:8000/ui/ to check the submission in a browser (below)
- http://localhost:8000/health, which returns `{"status": "ok"}`
- http://localhost:8000/docs for the interactive OpenAPI docs
- [docs/API.md](docs/API.md) for each endpoint's request, response and error codes, with `curl` examples

## Check the submission in a browser

http://localhost:8000/ui/ lists the requirements of [assignment.md](assignment.md) as 19 checks: oversell, checkout retries, coupon generation and redemption, money, order snapshots, error codes and the report. Press **Run** on one, or **Run all**. Each check sends real requests and shows them, with every status, error code and the numbers before and after. It also names the pytest that proves the same rule and the [DECISIONS.md](DECISIONS.md) section that explains it.

- The page is plain HTML and JavaScript in `frontend/`, served by the API itself. There is nothing to install or build.
- Checks place real orders and change stock in the database the server uses. Earlier data does not matter, because every check compares values before and after. Run `make db-reset` for a fresh database.
- A race is sent from the browser as requests started at the same moment. The browser cannot force them to overlap inside the server, so a pass means the rule held on that run. The named test holds a lock to force the overlap.

## Commands

Run `make` (or `make help`) to list them.

| Command | What it does |
|---|---|
| `make setup` | First-time setup: `install`, `env`, `db-up`, `migrate` and `seed` |
| `make install` | Install dependencies into `.venv` (`uv sync`) |
| `make env` | Copy `.env.example` to `.env`. An existing `.env` is kept. |
| `make db-up` | Build the database image, start Postgres and wait until it is ready |
| `make db-down` | Stop Postgres. The data is kept. |
| `make db-reset` | Delete the database volume, start an empty Postgres, apply the migrations and seed it |
| `make db-logs` | Follow the Postgres logs |
| `make db-shell` | Open `psql` in the database container |
| `make migrate` | Apply all migrations to the dev database |
| `make seed` | Add the sample products if the products table is empty |
| `make migration M="<what changed>"` | Generate a migration from changes in `app/models.py` |
| `make downgrade` | Undo the last migration on the dev database |
| `make dev` | Run the API with auto-reload |
| `make run` | Run the API without reload |
| `make test` | Run the full test suite |
| `make test-one T=<path>::<name>` | Run one test, for example `make test-one T=tests/test_health.py::test_health` |
| `make load ARGS="--carts 500"` | Load test a running server (`make run` first). See [Load test](#load-test). |
| `make lint` | Check lint and formatting |
| `make format` | Fix lint issues and format the code |

## Database

[compose.yaml](compose.yaml) builds the local image from [docker/db/Dockerfile](docker/db/Dockerfile), which is based on `postgres:17`. On the first start, with an empty volume, the scripts in [docker/db/init](docker/db/init) run and create two databases:

| Database | Used by | URL |
|---|---|---|
| `uniblox` | the running API | `postgresql+psycopg://uniblox:uniblox@localhost:5432/uniblox` |
| `uniblox_test` | the test suite | `postgresql+psycopg://uniblox:uniblox@localhost:5432/uniblox_test` |

The user and password are both `uniblox`. They are for local development only. Data is stored in the `db-data` Docker volume. If you change an init script, run `make db-reset` so that it runs again.

### Schema and migrations

The tables are defined in [app/models.py](app/models.py) and created by the Alembic migrations in [migrations/versions](migrations/versions). Alembic is configured in `pyproject.toml` and reads `DATABASE_URL`.

| Table | Holds |
|---|---|
| `products` | name, current unit price, stock |
| `carts`, `cart_items` | a cart's status (`OPEN` or `CHECKED_OUT`) and its lines |
| `orders`, `order_items` | totals, the coupon used, and a copy of each line's name and price at checkout |
| `coupons` | code, milestone, percent off, and when it was redeemed |

Money is stored as integer cents. Constraints in the database refuse data that breaks a rule, even if the code has a bug: stock below zero, a second order for one cart, a second use of one coupon, two coupons for one milestone, and totals that do not add up. To change the schema, edit `app/models.py`, run `make migration M="..."`, read the generated file, then run `make migrate`.

### Seed data

`make seed` runs [app/seed.py](app/seed.py). It adds these products only when the `products` table is empty, so running it again never resets prices or stock. To start over, run `make db-reset`.

| Product | Price | Stock |
|---|---|---|
| Classic T-shirt | $19.99 | 100 |
| Denim jeans | $49.99 | 50 |
| Running shoes | $89.99 | 25 |
| Canvas tote bag | $14.99 | 200 |
| Wool beanie | $24.99 | 40 |
| Limited edition hoodie | $79.99 | **2** (limited, for trying out stock conflicts) |

Product ids come from the database, in the order above, starting at 1.

If port 5432 is already in use, stop the other Postgres, or change the host port in `compose.yaml` and in `.env`.

## Configuration

Settings are read from `.env`. [.env.example](.env.example) has the defaults.

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | local `uniblox` database | Database for the API |
| `TEST_DATABASE_URL` | local `uniblox_test` database | Database for the tests |
| `COUPON_EVERY_N` | `5` | A coupon becomes available after every nth placed order (`n`) |
| `COUPON_PERCENT_X` | `10` | Percent off for each generated coupon (`x`) |
| `DB_POOL_SIZE` | `5` | Database connections each server process keeps open |
| `DB_MAX_OVERFLOW` | `10` | Extra connections each process may open under load |

With several workers (`fastapi run --workers N`), keep `N × (DB_POOL_SIZE + DB_MAX_OVERFLOW)` below Postgres `max_connections` (100 here), with room for psql and migrations. Past that, Postgres refuses connections and requests fail with 500.

## Tests

Postgres must be running (`make db-up`). At the start of each run, the suite rebuilds the `uniblox_test` database from the migrations, down to empty and back up, so the downgrade is tested too. Every table is emptied after each test. The dev database is never touched.

## Project layout

```
app/
  main.py      FastAPI app, /health, and the handlers that give every error one shape
  models.py    SQLAlchemy tables and their constraints
  db.py        engine, session factory, per-request session dependency
  schemas.py   request and response bodies
  seed.py      sample products (make seed)
  api/         HTTP routers: shop.py (products, carts, checkout, orders), admin.py
  services/    business logic, one transaction per call: catalog, carts, checkout, orders, coupons, reports
  domain/      config.py (settings), pricing.py (money math), errors.py (error codes)
frontend/      reviewer UI served at /ui/: index.html, app.js (page), checks.js (the 19 checks), api.js
tests/         pytest suite
scripts/       load_test.py (make load)
migrations/    Alembic environment and migration files
docker/db/     local Postgres image and init scripts
docs/          low-level design, API reference, load test results
```

## Load test

The race tests prove each lock on its own. [scripts/load_test.py](scripts/load_test.py) sends hundreds of checkouts, retries, lost responses, coupon redemptions and restocks at once to a running server. Then it checks every invariant through the API.

```bash
make run                        # or: uv run fastapi run --workers 4
make load ARGS="--carts 500"    # in a second terminal
```

It writes orders and stock changes to the dev database, so run `make db-reset` afterwards. [docs/LOAD_TEST.md](docs/LOAD_TEST.md) has the scenarios, the options and the results.
