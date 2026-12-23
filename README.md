# api-watchtower

A small, self-hosted dashboard that watches your APIs. It checks each endpoint on a schedule, records uptime and response time, and tells you when something breaks, slows down or recovers.

It runs on your own computer with Python and SQLite. There is no account and no outside service.

![Endpoint list with status, a 24 hour history strip, uptime and latency](docs/screenshots/overview.png)

*Screenshots show the built-in demo, which uses invented history.*

## Features

- **Endpoint management:** add, edit, pause and delete endpoints in the browser
- **Flexible checks:** GET or HEAD, expected status codes, text the answer must contain, and an optional bearer token
- **Uptime and downtime:** history for 1 hour, 24 hours, 7 days or 30 days, with each outage and its length
- **Latency:** average, median and 95th percentile, plus a chart with your own "slow" limit
- **Error tracking:** failures grouped into timeout, DNS, connection, certificate, status and content
- **Alerts** for down, recovered, slow and normal again, in the dashboard and optionally through a webhook that suits Discord
- **Export** as CSV or JSON

![Latency chart, downtime and errors of one endpoint](docs/screenshots/endpoint.png)

## Responsible use

Only monitor endpoints that you own or have permission to test. The dashboard asks you to confirm this for every new address, and these limits are built in:

- At least 30 seconds between checks of an endpoint, and at least 1 second between requests to the same host
- At most 5 checks at once and 50 endpoints
- Only GET and HEAD, which are meant to change nothing
- Redirects are not followed, so a check never reaches an address you did not enter
- `Retry-After` is respected when a server answers 429 or 503

## Installation

Requires Python 3.11 or newer.

```bash
git clone https://github.com/xencode-0/api-watchtower.git
cd api-watchtower
python -m venv .venv
```

Activate the environment with `.venv\Scripts\activate` on Windows, or `source .venv/bin/activate` on macOS and Linux. Then:

```bash
pip install -r requirements.txt
```

## Usage

Try it with a local test API and invented history. Nothing is saved and nothing leaves your computer:

```bash
python -m api_watchtower demo
```

Start it for your own endpoints:

```bash
python -m api_watchtower
```

The dashboard opens at `http://127.0.0.1:5070`. Choose **Add endpoint**, enter an address and save. The first check runs within a few seconds. Monitoring goes on for as long as the program is running.

### Configuration

Everything is optional. Copy `.env.example` to `.env` to change it.

| Variable | Default | Purpose |
|---|---|---|
| `WATCHTOWER_DB` | `watchtower.db` | Location of the database |
| `WATCHTOWER_PORT` | `5070` | Port of the dashboard |
| `WATCHTOWER_RETENTION_DAYS` | `30` | How long history is kept |
| `WATCHTOWER_MAX_ENDPOINTS` | `50` | Highest number of endpoints |
| `WATCHTOWER_WEBHOOK_URL` | | Address that receives alerts, for example a Discord webhook |
| `WATCHTOWER_TOKEN_...` | | Bearer tokens for endpoints that need them |

Tokens are never stored in the database. Put the token in a variable such as `WATCHTOWER_TOKEN_ORDERS`, then enter that *name* in the endpoint's settings. Tokens are only sent over HTTPS, or to your own computer.

### Export

Use the CSV and JSON buttons, or fetch the data yourself:

```bash
curl "http://127.0.0.1:5070/api/export.json?window=7d"
curl "http://127.0.0.1:5070/api/export.csv?window=24h&endpoint=1"
```

## When alerts are sent

| Alert | Condition |
|---|---|
| Down | The set number of checks in a row failed, 3 by default |
| Recovered | The first successful check after an outage |
| Slow | 3 checks in a row were above the slow limit |
| Normal speed | 3 checks in a row were below it again |

An outage is counted from its first failed check, not from the moment of the alert.

## Project structure

```
api_watchtower/
  models.py     endpoint settings and validation
  checker.py    sends one request and judges the answer
  monitor.py    schedule and request limits
  alerts.py     state changes, outages and webhook delivery
  stats.py      uptime, percentiles and chart data
  storage.py    SQLite database
  app.py        dashboard and JSON API
  demo.py       local test API and invented history
tests/
```

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

Checks are tested against a real HTTP server on your computer. Webhook delivery is tested with simulated answers and **has not been tried with a real Discord webhook**.

## Limitations

- The dashboard has no login. It only listens on your own computer, so do not expose it to a network.
- Checks come from one place, so a problem with your own connection looks like an outage.
- Uptime is the share of successful checks, not an exact measurement of time.

## License

[MIT](LICENSE)
