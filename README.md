<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://www.datalegion.ai/logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="https://www.datalegion.ai/logo-light.svg">
    <img alt="Data Legion" src="https://www.datalegion.ai/logo-light.svg" width="260">
  </picture>
</p>

<h1 align="center">Data Legion Python SDK</h1>

<p align="center">
  <a href="https://github.com/datalegion-ai/datalegion-python/actions/workflows/test.yml"><img src="https://github.com/datalegion-ai/datalegion-python/actions/workflows/test.yml/badge.svg" alt="Tests"></a>&nbsp;&nbsp;
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"></a>&nbsp;&nbsp;
  <a href="https://www.python.org"><img src="https://img.shields.io/badge/python-%3E%3D3.11-brightgreen.svg" alt="Python"></a>
</p>

The official Python client for the [Data Legion API](https://www.datalegion.ai/docs).

## Installation

```bash
pip install datalegion
```

## Quick Start

```python
from datalegion import DataLegion

client = DataLegion(api_key="legion_...")
```

Or set the `DATALEGION_API_KEY` environment variable and omit the `api_key` argument:

```python
client = DataLegion()
```

## Person Enrichment

Look up a person by email, phone, social URL, name, or other identifiers. Returns a `PersonResponse` with full type hints and dot access.

The people in these examples are made up, so a live lookup will usually find nobody, and a miss costs nothing. Start in the [sandbox](#sandbox), which answers any address with a sample record and uses no credits:

```python
sandbox = DataLegion(api_key="legion_...", sandbox=True)
person = sandbox.person.enrich(email="john@example.com")
print(person.full_name)  # a sample record
```

Then look up someone you know:

```python
person = client.person.enrich(email="john@example.com")
print(person.full_name)
print(person.job_title)
print(person.company_name)

# Enrich by name + company
person = client.person.enrich(
    first_name="John",
    last_name="Doe",
    company="Google",
)

# Enrich by LinkedIn URL
person = client.person.enrich(social_url="https://linkedin.com/in/johndoe")

# Enrich a US healthcare provider by NPI (your plan must include NPI)
person = client.person.enrich(npi="1234567893")
print(person.npi, person.npi_primary_taxonomy_code, person.npi_credentials)
print(person.npi_taxonomies[0].classification if person.npi_taxonomies else None)
```

## Person Search

Search with exactly one of `filters`, `sql` or `es_query`. `limit` is optional: without it the API returns one result (max 100).

`filters` uses the record's own field names, the ones every response carries. A value or a list (any of them), `{"gte": ..., "lte": ...}` for a range, `{"exists": True}` for a filled field; every field given must hold.

```python
results = client.person.search(
    filters={"job_title": ["vp of sales", "head of sales"], "state_code": "TX"},
    limit=10,
)
for match in results.matches:
    print(match.person.full_name)
```

Location fields (`city`, `state`, `state_code`) come with contact data; on a plan without it, a filter on them is refused with a 400.

Combine sets of fields with `{"and": [...]}`, `{"or": [...]}` or `{"not": {...}}`, and search the profile text with a Boolean `keywords` string (`AND`, `OR`, `NOT` in capitals, "quoted phrases", parentheses):

```python
results = client.person.search(
    filters={
        "and": [
            {"keywords": '("data engineer" OR "analytics engineer") AND python NOT intern'},
            {"or": [{"state_code": "TX"}, {"city": "boston"}]},
        ]
    },
    limit=10,
)
```

### SQL, query objects and cursors

`sql` takes a `SELECT * FROM people WHERE ...` statement (no `LIMIT` or `OFFSET`: use `limit` and `offset`). `es_query` takes an Elasticsearch-style query object: `bool` (`must`, `should`, `filter`, `must_not`), `term`, `terms`, `match`, `match_phrase`, `range`, `exists`, `prefix`, `wildcard` and `nested`, on the response's own field names. The older `query` argument still works.

```python
results = client.person.search(
    sql="SELECT * FROM people WHERE company_name ILIKE '%google%' AND job_title ILIKE '%engineer%'",
    limit=10,
)
results = client.person.search(
    es_query={"bool": {"filter": [{"term": {"company_name": "google"}}, {"match": {"job_title": "engineer"}}]}},
    limit=100,
)
```

For deep paging and exports, send each page's `next_cursor` back as `cursor` (instead of `offset`). The last page has no `next_cursor`. Each record returned costs a credit, so cap how many you collect. A cursor belongs to one search on one dataset build, so after a new build, start again from the first page.

```python
filters = {"state_code": "OH"}
page = client.person.search(filters=filters, limit=100)
people = list(page.matches)
while page.next_cursor and len(people) < 1000:
    page = client.person.search(filters=filters, limit=100, cursor=page.next_cursor)
    people.extend(page.matches)
```

Company search takes the same inputs and `cursor`.

## Person Discover

Search for people using natural language.

```python
results = client.person.discover(
    query="engineers in San Francisco who worked at Google",
    limit=10,
)
for match in results.matches:
    print(match.person.full_name)
```

A page with records says how the query was read: each condition the search applied, the record fields it reads, its values and the query's own words. Check it before paging on.

```python
if results.interpretation:
    for condition in results.interpretation.conditions:
        print(condition.fields, condition.value, condition.excluded, condition.asked)
```

For the next page, send `next_cursor` back as `cursor` with the same `query`: it reruns the same search, past 10,000 results too. Company discover pages the same way.

```python
query = "engineers in San Francisco who worked at Google"
page = client.person.discover(query=query, limit=100)
people = list(page.matches)
while page.next_cursor and len(people) < 1000:  # each record costs a credit
    page = client.person.discover(query=query, limit=100, cursor=page.next_cursor)
    people.extend(page.matches)
```

## Company Enrichment

Look up a company by domain, name, LinkedIn ID, or ticker symbol. Returns a `CompanyResponse` with dot access.

```python
# By domain
company = client.company.enrich(domain="google.com")
print(company.name.cleaned)
print(company.industry, company.size)
print(company.legion_employee_count)  # a Premium field: None on a plan without it

# By name
company = client.company.enrich(name="Google")
```

## Company Search

Search for companies with `filters`, `sql` or `es_query`, as person search does.

```python
results = client.company.search(
    filters={"industry": "software development", "locations.city": "austin", "locations.primary": True},
    limit=10,
)
for match in results.matches:
    print(match.company.name.cleaned)

```

## Company Discover

Search for companies using natural language.

```python
results = client.company.discover(
    query="AI companies with more than 100 employees",
    limit=10,
)
for match in results.matches:
    print(match.company.name.cleaned)
```

## Utilities

### Clean & Normalize Fields

```python
cleaned = client.utility.clean(
    fields={
        "email": "John.Doe+tag@gmail.com",
        "phone": "(555) 123-4567",
        "domain": "https://www.Google.com/about",
    }
)
for field, result in cleaned.results.items():
    print(f"{field}: {result.original} -> {result.cleaned}")
```

### Hash Email

```python
hashed = client.utility.hash_email(email="John.Doe+tag@gmail.com")
print(hashed.hashes["sha256"])
print(hashed.hashes["md5"])
```

### Validate Data

```python
validated = client.utility.validate(
    email="john@example.com",
    phone="+15551234567",
    first_name="John",
)
print(validated.valid)
for error in validated.errors:
    print(f"{error.field}: {error.error}")
```

### Report a Data Issue

Report an inaccuracy in a person or company record against its `legion_id`. Free; see the [docs](https://www.datalegion.ai/docs/api-reference/utility-report) for the `issue_type`/`issue_level` rules.

```python
report = client.utility.report_person(
    legion_id="abc123",
    issue_type="incorrect",
    issue_level="field",
    field="job_title",
    observed_value="CEO",
    correct_value="CTO",
)
print(report.report_id, report.status)
```

Company records use `client.utility.report_company()` with the same parameters.

A report's status, by the `report_id` its answer gave (only your team's reports):

```python
report = client.utility.report_status(7)
print(report.status)
```

## Credits

```python
balance = client.credits.balance()
for contract in balance.contracts:
    print(contract.endpoint, contract.credits_remaining)  # "/person" 380.0 (None when unlimited)
```

Usage over a period, the last 30 days unless you give dates (`date` objects or `"YYYY-MM-DD"`). Its counts are items, under the API's older name `total_requests`: one per record returned, and one per call that returned none (a no-match or an error); a search or Discover page that found nothing counts none:

```python
usage = client.credits.usage(start_date="2026-11-01", end_date="2026-11-30")
print(usage.summary.total_credits_used, usage.summary.by_endpoint)
```

## Health Check

```python
health = client.health()
print(health.status)
```

## Async Usage

```python
import asyncio
from datalegion import AsyncDataLegion

async def main():
    client = AsyncDataLegion(api_key="legion_...")

    person = await client.person.enrich(email="john@example.com")
    print(person.full_name)

    company = await client.company.enrich(domain="google.com")
    print(company.name.cleaned)

    await client.close()

asyncio.run(main())
```

Or use as a context manager:

```python
async with AsyncDataLegion(api_key="legion_...") as client:
    person = await client.person.enrich(email="john@example.com")
```

## Response Types

All responses are [Pydantic](https://docs.pydantic.dev/) models with full type hints and autocomplete support. Import them directly:

```python
from datalegion import PersonResponse, CompanyResponse, PersonMatchesResponse
```

## Response Headers

After each request, these attributes are updated on the client:

```python
person = client.person.enrich(email="john@example.com")
print(client.request_id)             # unique request ID
print(client.credits_used)           # credits consumed
print(client.credits_remaining)      # credits remaining
print(client.contract_id)            # contract ID
print(client.rate_limit_limit)       # requests quota in current window
print(client.rate_limit_remaining)   # remaining requests in current window
print(client.rate_limit_reset)       # unix timestamp when window resets
print(client.rate_limit_policy)      # rate limit policy (e.g. "100/min")
print(client.retry_after)            # seconds to wait (on 429 responses)
print(client.correlation_id)         # echoed Correlation-ID
print(client.total_count_status)     # search/discover: "exact" | "estimate" | "page"
print(client.search_warning)         # search/discover: why a filter was flagged, or None
```

On `search`/`discover`, `total_count_status` tells you how the response `total` was derived: `exact` (true count), `estimate` (on broad queries where the exact count runs out of time or fails: a lower bound, so read it as "at least"), or `page` (nothing counted reaches this page, as on a deep page of a broad query; `total` is the offset plus the rows returned).

`search_warning` is set when a search flags one of its filters: for example an industry name that no stored value matches (the page comes back empty without being charged). It says what to change.

## Error Handling

```python
from datalegion import (
    DataLegion,
    AuthenticationError,
    InsufficientCreditsError,
    NotFoundError,
    RateLimitError,
    BadRequestError,
    ValidationError,
    APIError,
)

client = DataLegion(api_key="legion_...")

try:
    person = client.person.enrich(email="john@example.com")
except NotFoundError:
    print("No match (no credits used)")
except AuthenticationError as e:
    print(f"Invalid API key: {e.message}")
except InsufficientCreditsError as e:
    print(f"Out of credits: {e.message}")
except RateLimitError as e:
    print(f"Rate limited, retry after {client.retry_after}s: {e.message}")
except (BadRequestError, ValidationError) as e:
    print(f"Invalid request: {e.message}, details: {e.details}")
except APIError as e:
    print(f"API error ({e.status_code}): {e.message}")
```

| Status | Exception                                   |
| ------ | ------------------------------------------- |
| 400    | `BadRequestError`                           |
| 401    | `AuthenticationError`                       |
| 402    | `InsufficientCreditsError`                  |
| 403    | `PermissionDeniedError`                     |
| 404    | `NotFoundError` (no match; no credits used) |
| 408    | `RequestTimeoutError`                       |
| 422    | `ValidationError`                           |
| 429    | `RateLimitError`                            |
| 5xx    | `ServerError`                               |
| other  | `APIError`                                  |

`BadRequestError`, `PermissionDeniedError`, `NotFoundError`, `RequestTimeoutError` and `ServerError` subclass `APIError`. The client doesn't retry unless you pass `max_retries` (2 is a good start): it then tries again after a 429 or a 503, or a connection that never reached the API, none of which spends credits, waiting as `Retry-After` asks (else 1, then 2 seconds). A wait over 60 seconds, or one that would end more than `timeout` after the call began, raises at once; httpx applies `timeout` to each step of a request, so a slow last attempt can still run past it. The response fields (`client.retry_after` and the rest) describe the last answer received. A 500, 502, 504 or a timeout is never tried again, since it may have been charged. Without it, on a 429 `client.retry_after` holds the seconds to wait.

All exceptions inherit from `DataLegionError` and include these attributes:

- `message` - Human-readable error message
- `status_code` - HTTP status code
- `error` - Error type/code from the API
- `details` - Additional error details (if any)

## Sandbox

Pass `sandbox=True` to try the SDK without spending credits. Enrichment, Bulk Enrichment, Search and Discover then return sample records (Jane Sandbox, Sandbox Corp) with every field a real record has; the utilities, which are free anyway, call the real API.

```python
client = DataLegion(api_key="legion_...", sandbox=True)
person = client.person.enrich(email="anyone@example.com")
print(person.legion_id)  # "sandbox_person_001"
```

Sandbox Discover answers only a few fixed example queries; the error lists them.

## Configuration

| Parameter      | Default                      | Description                                            |
| -------------- | ---------------------------- | ------------------------------------------------------ |
| `api_key`      | `DATALEGION_API_KEY` env var | Your API key                                           |
| `base_url`     | `https://api.datalegion.ai`  | API base URL                                           |
| `timeout`      | `60.0`                       | Request timeout in seconds                             |
| `sandbox`      | `False`                      | Return sample records, use no credits                  |
| `httpx_client` | None                         | Custom httpx.Client / httpx.AsyncClient                |
| `max_retries`  | 0                            | Tries again after a 429, a 503 or a refused connection |

## Documentation

For full API documentation, visit [https://www.datalegion.ai/docs](https://www.datalegion.ai/docs).
