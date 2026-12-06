# Uniblox checkout and rewards service

A backend for an ecommerce store. Customers create carts and check out, and every nth order makes a discount coupon available. The brief is in [assignment.md](assignment.md), and the draft design is in [docs/LLD.md](docs/LLD.md).

**Status:** project scaffold only. The API has a single `GET /health` endpoint so far.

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
make setup   # install dependencies, create .env, start Postgres in Docker
make dev     # start the API on http://localhost:8000
```

Then open:

- http://localhost:8000/health, which returns `{"status": "ok"}`
- http://localhost:8000/docs for the interactive OpenAPI docs

## Commands

Run `make` (or `make help`) to list them.

| Command | What it does |
|---|---|
| `make setup` | First-time setup: `install`, `env` and `db-up` |
| `make install` | Install dependencies into `.venv` (`uv sync`) |
| `make env` | Copy `.env.example` to `.env`. An existing `.env` is kept. |
| `make db-up` | Build the database image, start Postgres and wait until it is ready |
| `make db-down` | Stop Postgres. The data is kept. |
| `make db-reset` | Delete the database volume and start an empty Postgres |
| `make db-logs` | Follow the Postgres logs |
| `make db-shell` | Open `psql` in the database container |
| `make dev` | Run the API with auto-reload |
| `make run` | Run the API without reload |
| `make test` | Run the full test suite |
| `make test-one T=<path>::<name>` | Run one test, for example `make test-one T=tests/test_health.py::test_health` |
| `make lint` | Check lint and formatting |
| `make format` | Fix lint issues and format the code |

## Database

[compose.yaml](compose.yaml) builds the local image from [docker/db/Dockerfile](docker/db/Dockerfile), which is based on `postgres:17`. On the first start, with an empty volume, the scripts in [docker/db/init](docker/db/init) run and create two databases:

| Database | Used by | URL |
|---|---|---|
| `uniblox` | the running API | `postgresql+psycopg://uniblox:uniblox@localhost:5432/uniblox` |
| `uniblox_test` | the test suite | `postgresql+psycopg://uniblox:uniblox@localhost:5432/uniblox_test` |

The user and password are both `uniblox`. They are for local development only. Data is stored in the `db-data` Docker volume. If you change an init script, run `make db-reset` so that it runs again.

If port 5432 is already in use, stop the other Postgres, or change the host port in `compose.yaml` and in `.env`.

## Configuration

Settings are read from `.env`. [.env.example](.env.example) has the defaults.

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | local `uniblox` database | Database for the API |
| `TEST_DATABASE_URL` | local `uniblox_test` database | Database for the tests |
| `COUPON_EVERY_N` | `5` | A coupon becomes available after every nth placed order (`n`) |
| `COUPON_PERCENT_X` | `10` | Percent off for each generated coupon (`x`) |

## Project layout

```
app/
  main.py      FastAPI app and the /health endpoint
  api/         HTTP routers (to come)
  services/    business logic, one transaction per call (to come)
  domain/      pricing, errors and config (to come)
tests/         pytest suite
docker/db/     local Postgres image and init scripts
docs/          low-level design and diagrams
```

## Still to come

API documentation for each endpoint, seed data, and `DECISIONS.md` will be added as the service is built.
