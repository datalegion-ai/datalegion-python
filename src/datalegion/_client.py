"""Sync and async HTTP clients for the Data Legion API."""

from __future__ import annotations

import asyncio
import os
import time
from datetime import date
from importlib.metadata import PackageNotFoundError, version
from typing import Any

import httpx

from ._exceptions import (
    APIError,
    AuthenticationError,
    BadRequestError,
    DataLegionError,
    InsufficientCreditsError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    RequestTimeoutError,
    ServerError,
    ValidationError,
)
from ._types import (
    BulkCompanyEnrichResponse,
    BulkPersonEnrichResponse,
    CompanyDiscoverResponse,
    CompanyMatchesResponse,
    CompanyResponse,
    CountResponse,
    CreditsResponse,
    DataIssueReportResponse,
    DynamicBulkPersonEnrichResponse,
    EmailHashResponse,
    FieldCleanResponse,
    HealthResponse,
    PersonDiscoverResponse,
    PersonMatchesResponse,
    PersonResponse,
    UsageResponse,
    ValidationResponse,
)

try:
    _SDK_VERSION = version("datalegion")
except PackageNotFoundError:  # running from a source tree without an install
    _SDK_VERSION = "unknown"

# Identifies SDK traffic to the API, apart from generic python-httpx.
USER_AGENT = f"datalegion-python/{_SDK_VERSION}"

DEFAULT_BASE_URL = "https://api.datalegion.ai"
DEFAULT_TIMEOUT = 60.0

# Answers no credits were spent on: a rate limit, and the API not taking requests
_RETRY_STATUSES = frozenset({429, 503})
# Our limits can run by the month: a longer wait is no wait at all
_LONGEST_WAIT = 60.0

# Endpoints the API mirrors under /sandbox/: sample records (Jane Sandbox, Sandbox
# Corp), no credits. Everything else (utilities, reports, health, dynamic bulk)
# has no sandbox; utilities are free anyway.
SANDBOX_PATHS = frozenset(
    f"/{entity}/{op}"
    for entity in ("person", "company")
    for op in ("enrich", "enrich/bulk", "search", "search/count", "discover")
)


def _route(path: str, sandbox: bool) -> str:
    """The path to call: its sandbox mirror when the client is in sandbox mode and one exists."""
    return f"/sandbox{path}" if sandbox and path in SANDBOX_PATHS else path


_STATUS_CODE_TO_EXCEPTION: dict[int, type[DataLegionError]] = {
    400: BadRequestError,
    401: AuthenticationError,
    402: InsufficientCreditsError,
    403: PermissionDeniedError,
    404: NotFoundError,
    408: RequestTimeoutError,
    422: ValidationError,
    429: RateLimitError,
}


def _build_exception(response: httpx.Response) -> DataLegionError:
    """Build the appropriate exception from an error response."""
    status_code = response.status_code

    try:
        body = response.json()
        error = body.get("error", "")
        message = body.get("message", response.text)
        details = body.get("details")
    except Exception:
        error = ""
        message = response.text
        details = None

    exc_cls = _STATUS_CODE_TO_EXCEPTION.get(
        status_code, ServerError if status_code >= 500 else APIError
    )
    return exc_cls(
        message,
        status_code=status_code,
        error=error,
        details=details,
    )


def _retry_wait(
    attempt: int, retries: int, response: httpx.Response | None, deadline: float
) -> float | None:
    """Seconds to wait before trying again, or None when this answer is final.

    ``response`` None is a refused connection: nothing reached the API. A 500, 502, 504 or a
    timeout is never tried again, since the request may have been charged. A wait that would end
    after ``deadline`` (``time.monotonic()``) is none.
    """
    if attempt >= retries:
        return None
    if response is not None and response.status_code not in _RETRY_STATUSES:
        return None
    asked = _safe_int(response.headers.get("Retry-After")) if response is not None else None
    wait = max(0.0, float(asked)) if asked is not None else float(2**attempt)
    if wait > _LONGEST_WAIT or time.monotonic() + wait > deadline:
        return None
    return wait


def _date_params(start_date: date | str | None, end_date: date | str | None) -> dict[str, str]:
    """The dates given, as YYYY-MM-DD; the ones left out are not sent."""
    dates = {"start_date": start_date, "end_date": end_date}
    return {
        k: v.isoformat() if isinstance(v, date) else v for k, v in dates.items() if v is not None
    }


def _strip_none(d: dict[str, Any]) -> dict[str, Any]:
    """Remove keys with None values from a dict."""
    return {k: v for k, v in d.items() if v is not None}


def _first_match(data: dict[str, Any], subject: str) -> dict[str, Any]:
    """Return the first match's ``subject`` record from a single-enrich response.

    Defensive: the API returns 404 (raised as an exception before this point)
    when nothing matches, so a 200 always carries at least one match. If that
    invariant is ever broken, raise a clean 404 instead of an opaque IndexError.
    """
    matches = data.get("matches") or []
    if not matches:
        raise NotFoundError(
            f"No {subject} found matching the provided parameters.",
            status_code=404,
            error="not_found",
        )
    return matches[0][subject]


def _safe_int(value: str | None) -> int | None:
    """Parse an int-valued header; None when missing or non-numeric (``"unlimited"``)."""
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


class _PersonResource:
    """Access person endpoints: Enrichment, Search, Discover."""

    def __init__(self, client: DataLegion) -> None:
        self._client = client

    def enrich(
        self,
        *,
        email: str | None = None,
        email_hash: str | None = None,
        phone: str | None = None,
        linkedin_id: str | None = None,
        social_url: str | None = None,
        legion_id: str | None = None,
        npi: str | None = None,
        full_name: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        address: str | None = None,
        city: str | None = None,
        state: str | None = None,
        country: str | None = None,
        postal_code: str | None = None,
        job_title: str | None = None,
        company: str | None = None,
        school: str | None = None,
        birth_date: str | None = None,
        min_confidence: str | None = None,
        titlecase: bool | None = None,
        required_fields: str | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> PersonResponse:
        """Enrich a person by email, phone, social URL, name, etc.

        Returns the best match as a :class:`PersonResponse`.

        ``required_fields`` drops matches missing those fields. Use response field
        names (``"work_email,phones"``), a list subfield (``"emails.type"``), or a
        subfield value (``"emails.type:personal"``, ``"phones.type:mobile"``).
        Unknown field names or out-of-range enum values raise a 400.
        """
        body = _strip_none(
            {
                "email": email,
                "email_hash": email_hash,
                "phone": phone,
                "linkedin_id": linkedin_id,
                "social_url": social_url,
                "legion_id": legion_id,
                "npi": npi,
                "full_name": full_name,
                "first_name": first_name,
                "last_name": last_name,
                "address": address,
                "city": city,
                "state": state,
                "country": country,
                "postal_code": postal_code,
                "job_title": job_title,
                "company": company,
                "school": school,
                "birth_date": birth_date,
                "min_confidence": min_confidence,
                "titlecase": titlecase,
                "required_fields": required_fields,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        data = self._client._post("/person/enrich", body)
        return PersonResponse.model_validate(_first_match(data, "person"))

    def bulk_enrich(
        self,
        items: list[dict[str, Any]],
        *,
        min_confidence: str | None = None,
        titlecase: bool | None = None,
        required_fields: str | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> BulkPersonEnrichResponse:
        """Enrich multiple people in a single request.

        Each item in *items* is a dict of identifier fields (same as
        ``enrich()`` keyword arguments) plus an optional ``metadata`` dict
        that is echoed back in the response.

        Top-level keyword arguments act as defaults; per-item values
        override them.
        """
        body = _strip_none(
            {
                "items": items,
                "min_confidence": min_confidence,
                "titlecase": titlecase,
                "required_fields": required_fields,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        return BulkPersonEnrichResponse.model_validate(
            self._client._post("/person/enrich/bulk", body)
        )

    def dynamic_bulk_enrich(self, items: list[dict[str, Any]]) -> DynamicBulkPersonEnrichResponse:
        """Bulk-enrich people by LinkedIn URL, returning only phones/emails.

        A focused, high-throughput contact-enrichment endpoint. Each item is a
        dict ``{"social_url": <linkedin url>, "fields": [...], "metadata": {...}}``
        where ``fields`` accepts ONLY the contact groups ``"phones"`` and/or
        ``"emails"`` (e.g. ``["phones"]``, ``["emails"]``, or
        ``["phones", "emails"]``); ``metadata`` is optional and echoed back. Up to
        50 items per request. Each item is billed to the credit pool entitling its
        requested group(s).
        """
        return DynamicBulkPersonEnrichResponse.model_validate(
            self._client._post("/dynamic/person/enrich/bulk", {"items": items})
        )

    def search(
        self,
        *,
        filters: dict[str, Any] | None = None,
        sql: str | None = None,
        es_query: dict[str, Any] | None = None,
        query: str | dict[str, Any] | None = None,
        limit: int | None = None,
        offset: int | None = None,
        cursor: str | None = None,
        titlecase: bool | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> PersonMatchesResponse:
        """Search for people: send exactly one of ``filters``, ``sql`` or ``es_query``.

        ``filters`` uses the record's own field names (``job_title``, ``state_code``): a value or a
        list (any of them), ``{"gte": .., "lte": ..}`` for a range, ``{"exists": True}``; every
        field given must hold, ``{"and" | "or" | "not": ...}`` groups combine sets, and ``keywords``
        takes a Boolean search string. ``sql`` is a ``SELECT * FROM people WHERE ...`` statement and
        ``es_query`` an Elasticsearch-style query object. ``query``, the older form of ``sql`` /
        ``es_query``, still works. For deep paging send the previous page's ``next_cursor`` as
        ``cursor`` (without ``offset``); the last page has no ``next_cursor``.
        """
        body = _strip_none(
            {
                "filters": filters,
                "sql": sql,
                "es_query": es_query,
                "query": query,
                "limit": limit,
                "offset": offset,
                "cursor": cursor,
                "titlecase": titlecase,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        data = self._client._post("/person/search", body)
        return PersonMatchesResponse.model_validate(data)

    def count(
        self,
        *,
        filters: dict[str, Any] | None = None,
        sql: str | None = None,
        es_query: dict[str, Any] | None = None,
    ) -> CountResponse:
        """Count the people a search would match, without returning records. Free.

        Takes what ``search`` takes (exactly one of ``filters``, ``sql`` or ``es_query``).
        ``total`` is rounded (to the nearest 10 under 100, else to two significant figures);
        ``total_status`` is ``"about"``, ``"at_least"`` (counting ran out of time or some shards
        refused: a lower bound) or ``"under"`` (fewer than 10, possibly none).
        """
        body = _strip_none({"filters": filters, "sql": sql, "es_query": es_query})
        return CountResponse.model_validate(self._client._post("/person/search/count", body))

    def discover(
        self,
        *,
        query: str,
        limit: int | None = None,
        offset: int | None = None,
        cursor: str | None = None,
        titlecase: bool | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> PersonDiscoverResponse:
        """Discover people using a natural language query.

        For the next page, send the previous page's ``next_cursor`` as ``cursor`` (without
        ``offset``) with the same ``query``: it reruns the same search, past 10,000 results too.
        The last page has no ``next_cursor``.
        """
        body = _strip_none(
            {
                "query": query,
                "limit": limit,
                "offset": offset,
                "cursor": cursor,
                "titlecase": titlecase,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        data = self._client._post("/person/discover", body)
        return PersonDiscoverResponse.model_validate(data)


class _CompanyResource:
    """Access company endpoints: Enrichment, Search, Discover."""

    def __init__(self, client: DataLegion) -> None:
        self._client = client

    def enrich(
        self,
        *,
        legion_id: str | None = None,
        domain: str | None = None,
        name: str | None = None,
        linkedin_id: str | None = None,
        social_url: str | None = None,
        ticker_symbol: str | None = None,
        industry: str | None = None,
        min_confidence: str | None = None,
        titlecase: bool | None = None,
        required_fields: str | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> CompanyResponse:
        """Enrich a company by domain, name, LinkedIn ID, etc.

        Returns the best match as a :class:`CompanyResponse`.

        ``required_fields`` drops matches missing those fields. Use response field
        names (``"domain,socials"``), a list subfield (``"socials.network"``), or a
        subfield value (``"type:public"``, ``"socials.network:linkedin"``).
        Unknown field names or out-of-range enum values raise a 400.
        """
        body = _strip_none(
            {
                "legion_id": legion_id,
                "domain": domain,
                "name": name,
                "linkedin_id": linkedin_id,
                "social_url": social_url,
                "ticker_symbol": ticker_symbol,
                "industry": industry,
                "min_confidence": min_confidence,
                "titlecase": titlecase,
                "required_fields": required_fields,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        data = self._client._post("/company/enrich", body)
        return CompanyResponse.model_validate(_first_match(data, "company"))

    def bulk_enrich(
        self,
        items: list[dict[str, Any]],
        *,
        min_confidence: str | None = None,
        titlecase: bool | None = None,
        required_fields: str | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> BulkCompanyEnrichResponse:
        """Enrich multiple companies in a single request.

        Each item in *items* is a dict of identifier fields (same as
        ``enrich()`` keyword arguments) plus an optional ``metadata`` dict
        that is echoed back in the response.

        Top-level keyword arguments act as defaults; per-item values
        override them.
        """
        body = _strip_none(
            {
                "items": items,
                "min_confidence": min_confidence,
                "titlecase": titlecase,
                "required_fields": required_fields,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        return BulkCompanyEnrichResponse.model_validate(
            self._client._post("/company/enrich/bulk", body)
        )

    def search(
        self,
        *,
        filters: dict[str, Any] | None = None,
        sql: str | None = None,
        es_query: dict[str, Any] | None = None,
        query: str | dict[str, Any] | None = None,
        limit: int | None = None,
        offset: int | None = None,
        cursor: str | None = None,
        titlecase: bool | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> CompanyMatchesResponse:
        """Search for companies: send exactly one of ``filters``, ``sql`` or ``es_query``.

        ``filters`` uses the record's own field names (``industry``, ``locations.city``): a value or
        a list (any of them), ``{"gte": .., "lte": ..}`` for a range, ``{"exists": True}``; every
        field given must hold, ``{"and" | "or" | "not": ...}`` groups combine sets, and ``keywords``
        takes a Boolean search string. ``sql`` is a ``SELECT * FROM companies WHERE ...`` statement
        and ``es_query`` an Elasticsearch-style query object. ``query``, the older form of ``sql`` /
        ``es_query``, still works. For deep paging send the previous page's ``next_cursor`` as
        ``cursor`` (without ``offset``); the last page has no ``next_cursor``.
        """
        body = _strip_none(
            {
                "filters": filters,
                "sql": sql,
                "es_query": es_query,
                "query": query,
                "limit": limit,
                "offset": offset,
                "cursor": cursor,
                "titlecase": titlecase,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        data = self._client._post("/company/search", body)
        return CompanyMatchesResponse.model_validate(data)

    def count(
        self,
        *,
        filters: dict[str, Any] | None = None,
        sql: str | None = None,
        es_query: dict[str, Any] | None = None,
    ) -> CountResponse:
        """Count the companies a search would match, without returning records. Free.

        Takes what ``search`` takes (exactly one of ``filters``, ``sql`` or ``es_query``).
        ``total`` is rounded (to the nearest 10 under 100, else to two significant figures);
        ``total_status`` is ``"about"``, ``"at_least"`` (counting ran out of time or some shards
        refused: a lower bound) or ``"under"`` (fewer than 10, possibly none).
        """
        body = _strip_none({"filters": filters, "sql": sql, "es_query": es_query})
        return CountResponse.model_validate(self._client._post("/company/search/count", body))

    def discover(
        self,
        *,
        query: str,
        limit: int | None = None,
        offset: int | None = None,
        cursor: str | None = None,
        titlecase: bool | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> CompanyDiscoverResponse:
        """Discover companies using a natural language query.

        For the next page, send the previous page's ``next_cursor`` as ``cursor`` (without
        ``offset``) with the same ``query``: it reruns the same search, past 10,000 results too.
        The last page has no ``next_cursor``.
        """
        body = _strip_none(
            {
                "query": query,
                "limit": limit,
                "offset": offset,
                "cursor": cursor,
                "titlecase": titlecase,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        data = self._client._post("/company/discover", body)
        return CompanyDiscoverResponse.model_validate(data)


class _UtilityResource:
    """Access utility endpoints: clean, hash_email, validate, report."""

    def __init__(self, client: DataLegion) -> None:
        self._client = client

    def clean(
        self,
        *,
        fields: dict[str, str],
        default_region: str | None = None,
    ) -> FieldCleanResponse:
        """Clean and normalize fields."""
        body: dict[str, Any] = {"fields": fields}
        if default_region is not None:
            body["default_region"] = default_region
        return FieldCleanResponse.model_validate(self._client._post("/utility/clean", body))

    def hash_email(self, *, email: str) -> EmailHashResponse:
        """Hash an email address (SHA-256, SHA-1, MD5)."""
        return EmailHashResponse.model_validate(
            self._client._post("/utility/hash/email", {"email": email})
        )

    def validate(
        self,
        *,
        email: str | None = None,
        phone: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        full_name: str | None = None,
        social_url: str | None = None,
        address: str | None = None,
        state: str | None = None,
        country: str | None = None,
        company: str | None = None,
        school: str | None = None,
        birth_date: str | None = None,
        domain: str | None = None,
        ticker_symbol: str | None = None,
        linkedin_company_url: str | None = None,
    ) -> ValidationResponse:
        """Validate input data fields."""
        body = _strip_none(
            {
                "email": email,
                "phone": phone,
                "first_name": first_name,
                "last_name": last_name,
                "full_name": full_name,
                "social_url": social_url,
                "address": address,
                "state": state,
                "country": country,
                "company": company,
                "school": school,
                "birth_date": birth_date,
                "domain": domain,
                "ticker_symbol": ticker_symbol,
                "linkedin_company_url": linkedin_company_url,
            }
        )
        return ValidationResponse.model_validate(self._client._post("/utility/validate", body))

    def report_person(
        self,
        *,
        legion_id: str,
        issue_type: str,
        issue_level: str,
        field: str | None = None,
        observed_value: str | None = None,
        correct_value: str | None = None,
        comment: str | None = None,
    ) -> DataIssueReportResponse:
        """Report a data-quality issue with a person record.

        ``issue_type``: incorrect, outdated, misattributed, frankenstein,
        not_a_real_person, or duplicate. ``issue_level``: record, group, or
        field (``field`` names the group or field for the latter two).
        Include at least one of ``correct_value`` or ``comment``.
        """
        body = _strip_none(
            {
                "legion_id": legion_id,
                "issue_type": issue_type,
                "issue_level": issue_level,
                "field": field,
                "observed_value": observed_value,
                "correct_value": correct_value,
                "comment": comment,
            }
        )
        return DataIssueReportResponse.model_validate(
            self._client._post("/utility/report/person", body)
        )

    def report_company(
        self,
        *,
        legion_id: str,
        issue_type: str,
        issue_level: str,
        field: str | None = None,
        observed_value: str | None = None,
        correct_value: str | None = None,
        comment: str | None = None,
    ) -> DataIssueReportResponse:
        """Report a data-quality issue with a company record.

        Same rules as :meth:`report_person`; ``not_a_real_person`` is not
        valid for company reports.
        """
        body = _strip_none(
            {
                "legion_id": legion_id,
                "issue_type": issue_type,
                "issue_level": issue_level,
                "field": field,
                "observed_value": observed_value,
                "correct_value": correct_value,
                "comment": comment,
            }
        )
        return DataIssueReportResponse.model_validate(
            self._client._post("/utility/report/company", body)
        )

    def report_status(self, report_id: int) -> DataIssueReportResponse:
        """A report your team submitted, with its status. Another team's report is not found."""
        return DataIssueReportResponse.model_validate(
            self._client._get(f"/utility/report/{int(report_id)}")
        )


# Async resource namespaces


class _AsyncPersonResource:
    """Access person endpoints (async): Enrichment, Search, Discover."""

    def __init__(self, client: AsyncDataLegion) -> None:
        self._client = client

    async def enrich(
        self,
        *,
        email: str | None = None,
        email_hash: str | None = None,
        phone: str | None = None,
        linkedin_id: str | None = None,
        social_url: str | None = None,
        legion_id: str | None = None,
        npi: str | None = None,
        full_name: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        address: str | None = None,
        city: str | None = None,
        state: str | None = None,
        country: str | None = None,
        postal_code: str | None = None,
        job_title: str | None = None,
        company: str | None = None,
        school: str | None = None,
        birth_date: str | None = None,
        min_confidence: str | None = None,
        titlecase: bool | None = None,
        required_fields: str | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> PersonResponse:
        """Enrich a person by email, phone, social URL, name, etc.

        Returns the best match as a :class:`PersonResponse`.

        ``required_fields`` drops matches missing those fields. Use response field
        names (``"work_email,phones"``), a list subfield (``"emails.type"``), or a
        subfield value (``"emails.type:personal"``, ``"phones.type:mobile"``).
        Unknown field names or out-of-range enum values raise a 400.
        """
        body = _strip_none(
            {
                "email": email,
                "email_hash": email_hash,
                "phone": phone,
                "linkedin_id": linkedin_id,
                "social_url": social_url,
                "legion_id": legion_id,
                "npi": npi,
                "full_name": full_name,
                "first_name": first_name,
                "last_name": last_name,
                "address": address,
                "city": city,
                "state": state,
                "country": country,
                "postal_code": postal_code,
                "job_title": job_title,
                "company": company,
                "school": school,
                "birth_date": birth_date,
                "min_confidence": min_confidence,
                "titlecase": titlecase,
                "required_fields": required_fields,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        data = await self._client._post("/person/enrich", body)
        return PersonResponse.model_validate(_first_match(data, "person"))

    async def bulk_enrich(
        self,
        items: list[dict[str, Any]],
        *,
        min_confidence: str | None = None,
        titlecase: bool | None = None,
        required_fields: str | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> BulkPersonEnrichResponse:
        """Enrich multiple people in a single request.

        Each item in *items* is a dict of identifier fields (same as
        ``enrich()`` keyword arguments) plus an optional ``metadata`` dict
        that is echoed back in the response.

        Top-level keyword arguments act as defaults; per-item values
        override them.
        """
        body = _strip_none(
            {
                "items": items,
                "min_confidence": min_confidence,
                "titlecase": titlecase,
                "required_fields": required_fields,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        return BulkPersonEnrichResponse.model_validate(
            await self._client._post("/person/enrich/bulk", body)
        )

    async def dynamic_bulk_enrich(
        self, items: list[dict[str, Any]]
    ) -> DynamicBulkPersonEnrichResponse:
        """Bulk-enrich people by LinkedIn URL, returning only phones/emails.

        A focused, high-throughput contact-enrichment endpoint. Each item is a
        dict ``{"social_url": <linkedin url>, "fields": [...], "metadata": {...}}``
        where ``fields`` accepts ONLY the contact groups ``"phones"`` and/or
        ``"emails"`` (e.g. ``["phones"]``, ``["emails"]``, or
        ``["phones", "emails"]``); ``metadata`` is optional and echoed back. Up to
        50 items per request. Each item is billed to the credit pool entitling its
        requested group(s).
        """
        return DynamicBulkPersonEnrichResponse.model_validate(
            await self._client._post("/dynamic/person/enrich/bulk", {"items": items})
        )

    async def search(
        self,
        *,
        filters: dict[str, Any] | None = None,
        sql: str | None = None,
        es_query: dict[str, Any] | None = None,
        query: str | dict[str, Any] | None = None,
        limit: int | None = None,
        offset: int | None = None,
        cursor: str | None = None,
        titlecase: bool | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> PersonMatchesResponse:
        """Search for people: send exactly one of ``filters``, ``sql`` or ``es_query``.

        ``filters`` uses the record's own field names (``job_title``, ``state_code``): a value or a
        list (any of them), ``{"gte": .., "lte": ..}`` for a range, ``{"exists": True}``; every
        field given must hold, ``{"and" | "or" | "not": ...}`` groups combine sets, and ``keywords``
        takes a Boolean search string. ``sql`` is a ``SELECT * FROM people WHERE ...`` statement and
        ``es_query`` an Elasticsearch-style query object. ``query``, the older form of ``sql`` /
        ``es_query``, still works. For deep paging send the previous page's ``next_cursor`` as
        ``cursor`` (without ``offset``); the last page has no ``next_cursor``.
        """
        body = _strip_none(
            {
                "filters": filters,
                "sql": sql,
                "es_query": es_query,
                "query": query,
                "limit": limit,
                "offset": offset,
                "cursor": cursor,
                "titlecase": titlecase,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        data = await self._client._post("/person/search", body)
        return PersonMatchesResponse.model_validate(data)

    async def count(
        self,
        *,
        filters: dict[str, Any] | None = None,
        sql: str | None = None,
        es_query: dict[str, Any] | None = None,
    ) -> CountResponse:
        """Count the people a search would match, without returning records. Free.

        Takes what ``search`` takes (exactly one of ``filters``, ``sql`` or ``es_query``).
        ``total`` is rounded (to the nearest 10 under 100, else to two significant figures);
        ``total_status`` is ``"about"``, ``"at_least"`` (counting ran out of time or some shards
        refused: a lower bound) or ``"under"`` (fewer than 10, possibly none).
        """
        body = _strip_none({"filters": filters, "sql": sql, "es_query": es_query})
        return CountResponse.model_validate(await self._client._post("/person/search/count", body))

    async def discover(
        self,
        *,
        query: str,
        limit: int | None = None,
        offset: int | None = None,
        cursor: str | None = None,
        titlecase: bool | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> PersonDiscoverResponse:
        """Discover people using a natural language query.

        For the next page, send the previous page's ``next_cursor`` as ``cursor`` (without
        ``offset``) with the same ``query``: it reruns the same search, past 10,000 results too.
        The last page has no ``next_cursor``.
        """
        body = _strip_none(
            {
                "query": query,
                "limit": limit,
                "offset": offset,
                "cursor": cursor,
                "titlecase": titlecase,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        data = await self._client._post("/person/discover", body)
        return PersonDiscoverResponse.model_validate(data)


class _AsyncCompanyResource:
    """Access company endpoints (async): Enrichment, Search, Discover."""

    def __init__(self, client: AsyncDataLegion) -> None:
        self._client = client

    async def enrich(
        self,
        *,
        legion_id: str | None = None,
        domain: str | None = None,
        name: str | None = None,
        linkedin_id: str | None = None,
        social_url: str | None = None,
        ticker_symbol: str | None = None,
        industry: str | None = None,
        min_confidence: str | None = None,
        titlecase: bool | None = None,
        required_fields: str | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> CompanyResponse:
        """Enrich a company by domain, name, LinkedIn ID, etc.

        Returns the best match as a :class:`CompanyResponse`.

        ``required_fields`` drops matches missing those fields. Use response field
        names (``"domain,socials"``), a list subfield (``"socials.network"``), or a
        subfield value (``"type:public"``, ``"socials.network:linkedin"``).
        Unknown field names or out-of-range enum values raise a 400.
        """
        body = _strip_none(
            {
                "legion_id": legion_id,
                "domain": domain,
                "name": name,
                "linkedin_id": linkedin_id,
                "social_url": social_url,
                "ticker_symbol": ticker_symbol,
                "industry": industry,
                "min_confidence": min_confidence,
                "titlecase": titlecase,
                "required_fields": required_fields,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        data = await self._client._post("/company/enrich", body)
        return CompanyResponse.model_validate(_first_match(data, "company"))

    async def bulk_enrich(
        self,
        items: list[dict[str, Any]],
        *,
        min_confidence: str | None = None,
        titlecase: bool | None = None,
        required_fields: str | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> BulkCompanyEnrichResponse:
        """Enrich multiple companies in a single request.

        Each item in *items* is a dict of identifier fields (same as
        ``enrich()`` keyword arguments) plus an optional ``metadata`` dict
        that is echoed back in the response.

        Top-level keyword arguments act as defaults; per-item values
        override them.
        """
        body = _strip_none(
            {
                "items": items,
                "min_confidence": min_confidence,
                "titlecase": titlecase,
                "required_fields": required_fields,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        return BulkCompanyEnrichResponse.model_validate(
            await self._client._post("/company/enrich/bulk", body)
        )

    async def search(
        self,
        *,
        filters: dict[str, Any] | None = None,
        sql: str | None = None,
        es_query: dict[str, Any] | None = None,
        query: str | dict[str, Any] | None = None,
        limit: int | None = None,
        offset: int | None = None,
        cursor: str | None = None,
        titlecase: bool | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> CompanyMatchesResponse:
        """Search for companies: send exactly one of ``filters``, ``sql`` or ``es_query``.

        ``filters`` uses the record's own field names (``industry``, ``locations.city``): a value or
        a list (any of them), ``{"gte": .., "lte": ..}`` for a range, ``{"exists": True}``; every
        field given must hold, ``{"and" | "or" | "not": ...}`` groups combine sets, and ``keywords``
        takes a Boolean search string. ``sql`` is a ``SELECT * FROM companies WHERE ...`` statement
        and ``es_query`` an Elasticsearch-style query object. ``query``, the older form of ``sql`` /
        ``es_query``, still works. For deep paging send the previous page's ``next_cursor`` as
        ``cursor`` (without ``offset``); the last page has no ``next_cursor``.
        """
        body = _strip_none(
            {
                "filters": filters,
                "sql": sql,
                "es_query": es_query,
                "query": query,
                "limit": limit,
                "offset": offset,
                "cursor": cursor,
                "titlecase": titlecase,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        data = await self._client._post("/company/search", body)
        return CompanyMatchesResponse.model_validate(data)

    async def count(
        self,
        *,
        filters: dict[str, Any] | None = None,
        sql: str | None = None,
        es_query: dict[str, Any] | None = None,
    ) -> CountResponse:
        """Count the companies a search would match, without returning records. Free.

        Takes what ``search`` takes (exactly one of ``filters``, ``sql`` or ``es_query``).
        ``total`` is rounded (to the nearest 10 under 100, else to two significant figures);
        ``total_status`` is ``"about"``, ``"at_least"`` (counting ran out of time or some shards
        refused: a lower bound) or ``"under"`` (fewer than 10, possibly none).
        """
        body = _strip_none({"filters": filters, "sql": sql, "es_query": es_query})
        return CountResponse.model_validate(await self._client._post("/company/search/count", body))

    async def discover(
        self,
        *,
        query: str,
        limit: int | None = None,
        offset: int | None = None,
        cursor: str | None = None,
        titlecase: bool | None = None,
        include_fields: str | None = None,
        exclude_fields: str | None = None,
        pretty_print: bool | None = None,
    ) -> CompanyDiscoverResponse:
        """Discover companies using a natural language query.

        For the next page, send the previous page's ``next_cursor`` as ``cursor`` (without
        ``offset``) with the same ``query``: it reruns the same search, past 10,000 results too.
        The last page has no ``next_cursor``.
        """
        body = _strip_none(
            {
                "query": query,
                "limit": limit,
                "offset": offset,
                "cursor": cursor,
                "titlecase": titlecase,
                "include_fields": include_fields,
                "exclude_fields": exclude_fields,
                "pretty_print": pretty_print,
            }
        )
        data = await self._client._post("/company/discover", body)
        return CompanyDiscoverResponse.model_validate(data)


class _AsyncUtilityResource:
    """Access utility endpoints (async): clean, hash_email, validate, report."""

    def __init__(self, client: AsyncDataLegion) -> None:
        self._client = client

    async def clean(
        self,
        *,
        fields: dict[str, str],
        default_region: str | None = None,
    ) -> FieldCleanResponse:
        """Clean and normalize fields."""
        body: dict[str, Any] = {"fields": fields}
        if default_region is not None:
            body["default_region"] = default_region
        return FieldCleanResponse.model_validate(await self._client._post("/utility/clean", body))

    async def hash_email(self, *, email: str) -> EmailHashResponse:
        """Hash an email address (SHA-256, SHA-1, MD5)."""
        return EmailHashResponse.model_validate(
            await self._client._post("/utility/hash/email", {"email": email})
        )

    async def validate(
        self,
        *,
        email: str | None = None,
        phone: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        full_name: str | None = None,
        social_url: str | None = None,
        address: str | None = None,
        state: str | None = None,
        country: str | None = None,
        company: str | None = None,
        school: str | None = None,
        birth_date: str | None = None,
        domain: str | None = None,
        ticker_symbol: str | None = None,
        linkedin_company_url: str | None = None,
    ) -> ValidationResponse:
        """Validate input data fields."""
        body = _strip_none(
            {
                "email": email,
                "phone": phone,
                "first_name": first_name,
                "last_name": last_name,
                "full_name": full_name,
                "social_url": social_url,
                "address": address,
                "state": state,
                "country": country,
                "company": company,
                "school": school,
                "birth_date": birth_date,
                "domain": domain,
                "ticker_symbol": ticker_symbol,
                "linkedin_company_url": linkedin_company_url,
            }
        )
        return ValidationResponse.model_validate(
            await self._client._post("/utility/validate", body)
        )

    async def report_person(
        self,
        *,
        legion_id: str,
        issue_type: str,
        issue_level: str,
        field: str | None = None,
        observed_value: str | None = None,
        correct_value: str | None = None,
        comment: str | None = None,
    ) -> DataIssueReportResponse:
        """Report a data-quality issue with a person record.

        ``issue_type``: incorrect, outdated, misattributed, frankenstein,
        not_a_real_person, or duplicate. ``issue_level``: record, group, or
        field (``field`` names the group or field for the latter two).
        Include at least one of ``correct_value`` or ``comment``.
        """
        body = _strip_none(
            {
                "legion_id": legion_id,
                "issue_type": issue_type,
                "issue_level": issue_level,
                "field": field,
                "observed_value": observed_value,
                "correct_value": correct_value,
                "comment": comment,
            }
        )
        return DataIssueReportResponse.model_validate(
            await self._client._post("/utility/report/person", body)
        )

    async def report_company(
        self,
        *,
        legion_id: str,
        issue_type: str,
        issue_level: str,
        field: str | None = None,
        observed_value: str | None = None,
        correct_value: str | None = None,
        comment: str | None = None,
    ) -> DataIssueReportResponse:
        """Report a data-quality issue with a company record.

        Same rules as :meth:`report_person`; ``not_a_real_person`` is not
        valid for company reports.
        """
        body = _strip_none(
            {
                "legion_id": legion_id,
                "issue_type": issue_type,
                "issue_level": issue_level,
                "field": field,
                "observed_value": observed_value,
                "correct_value": correct_value,
                "comment": comment,
            }
        )
        return DataIssueReportResponse.model_validate(
            await self._client._post("/utility/report/company", body)
        )

    async def report_status(self, report_id: int) -> DataIssueReportResponse:
        """A report your team submitted, with its status. Another team's report is not found."""
        return DataIssueReportResponse.model_validate(
            await self._client._get(f"/utility/report/{int(report_id)}")
        )


# Sync client


class _CreditsResource:
    """The team's credits."""

    def __init__(self, client: DataLegion) -> None:
        self._client = client

    def balance(self) -> CreditsResponse:
        """The team's remaining credits, per contract. Free."""
        return CreditsResponse.model_validate(self._client._get("/credits"))

    def usage(
        self, *, start_date: date | str | None = None, end_date: date | str | None = None
    ) -> UsageResponse:
        """Items and credits used from ``start_date`` to ``end_date``. Free.

        A date or a YYYY-MM-DD string; the API takes the last 30 days to today when they are left
        out. The counts are items, under the API's older name ``total_requests`` (see
        :class:`UsageSummary`).
        """
        params = _date_params(start_date, end_date)
        return UsageResponse.model_validate(self._client._get("/credits/usage", params))


class _AsyncCreditsResource:
    """The team's credits."""

    def __init__(self, client: AsyncDataLegion) -> None:
        self._client = client

    async def balance(self) -> CreditsResponse:
        """The team's remaining credits, per contract. Free."""
        return CreditsResponse.model_validate(await self._client._get("/credits"))

    async def usage(
        self, *, start_date: date | str | None = None, end_date: date | str | None = None
    ) -> UsageResponse:
        """Items and credits used from ``start_date`` to ``end_date``. Free.

        A date or a YYYY-MM-DD string; the API takes the last 30 days to today when they are left
        out. The counts are items, under the API's older name ``total_requests`` (see
        :class:`UsageSummary`).
        """
        params = _date_params(start_date, end_date)
        return UsageResponse.model_validate(await self._client._get("/credits/usage", params))


class DataLegion:
    """Synchronous client for the Data Legion API.

    Usage::

        from datalegion import DataLegion

        client = DataLegion(api_key="legion_...")
        person = client.person.enrich(email="jane.legion@datalegion.ai")
        print(person.full_name)

    Args:
        api_key: Your API key. Defaults to the ``DATALEGION_API_KEY`` environment variable.
        base_url: The API base URL. Defaults to ``https://api.datalegion.ai``.
        timeout: Seconds before a request times out. Defaults to 60. With ``max_retries``, no
            wait ends more than ``timeout`` after the call began.
        sandbox: Send Enrichment, Bulk Enrichment, Search and Discover to the sandbox: sample
            records, no credits.
        httpx_client: A client to send requests with, instead of one the SDK creates and closes.
            The SDK still sends to ``base_url`` with its key; the client's own timeout applies
            instead of ``timeout``.
        max_retries: Times to try again after a 429 or a 503, or a connection the API refused,
            none of which spends credits. Off (0) unless you set it; 2 is a good start. Each wait
            is the ``Retry-After`` the API asks for, else 1 then 2 seconds; one over 60 seconds,
            or one that would pass ``timeout``, raises the error at once. A 500, 502, 504 or a
            timeout is never tried again, since it may have been charged.

    Raises:
        AuthenticationError: No API key was given or set.

    Every API call raises a :class:`DataLegionError` subclass for an error response:
    ``BadRequestError`` (400), ``AuthenticationError`` (401), ``InsufficientCreditsError`` (402),
    ``PermissionDeniedError`` (403), ``NotFoundError`` (404, no match), ``RequestTimeoutError``
    (408), ``ValidationError`` (422), ``RateLimitError`` (429), ``ServerError`` (5xx) and
    ``APIError`` (any other status). A request that times out or cannot connect raises httpx's
    own exception (``httpx.TimeoutException``, ``httpx.TransportError``) unchanged.
    """

    person: _PersonResource
    company: _CompanyResource
    utility: _UtilityResource

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        sandbox: bool = False,
        httpx_client: httpx.Client | None = None,
        max_retries: int = 0,
    ) -> None:
        # Trimmed: a key read from a file or pasted with a newline is otherwise rejected by httpx.
        self._api_key = (api_key or os.environ.get("DATALEGION_API_KEY", "")).strip()
        if not self._api_key:
            raise AuthenticationError(
                "No API key provided. Pass api_key= or set the DATALEGION_API_KEY environment variable.",
                status_code=401,
                error="missing_api_key",
            )
        self._base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self._timeout = timeout or DEFAULT_TIMEOUT
        self._max_retries = max(0, max_retries)
        # Sandbox mode: Enrichment, Bulk Enrichment, Search and
        # Discover return sample records, free.
        self._sandbox = sandbox

        if httpx_client is not None:
            self._client = httpx_client
            self._owns_client = False
        else:
            self._client = httpx.Client(
                base_url=self._base_url,
                timeout=self._timeout,
                headers=self._default_headers(),
            )
            self._owns_client = True

        # Response header values from the most recent request
        self.request_id: str | None = None
        self.credits_used: int | None = None
        self.credits_remaining: int | None = None
        self.contract_id: str | None = None
        self.rate_limit_limit: int | None = None
        self.rate_limit_remaining: int | None = None
        self.rate_limit_reset: int | None = None
        self.rate_limit_policy: str | None = None
        self.retry_after: int | None = None
        self.correlation_id: str | None = None
        self.total_count_status: str | None = None
        self.search_warning: str | None = None

        self.person = _PersonResource(self)
        self.company = _CompanyResource(self)
        self.utility = _UtilityResource(self)
        self.credits = _CreditsResource(self)

    def _default_headers(self) -> dict[str, str]:
        return {
            "API-Key": self._api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }

    def _update_response_headers(self, response: httpx.Response) -> None:
        self.request_id = response.headers.get("Request-ID")
        self.credits_used = _safe_int(response.headers.get("Credits-Used"))
        self.credits_remaining = _safe_int(response.headers.get("Credits-Remaining"))
        self.contract_id = response.headers.get("Contract-ID")
        self.rate_limit_limit = _safe_int(response.headers.get("RateLimit-Limit"))
        self.rate_limit_remaining = _safe_int(response.headers.get("RateLimit-Remaining"))
        self.rate_limit_reset = _safe_int(response.headers.get("RateLimit-Reset"))
        self.rate_limit_policy = response.headers.get("RateLimit-Policy")
        self.retry_after = _safe_int(response.headers.get("Retry-After"))
        self.correlation_id = response.headers.get("Correlation-ID")
        # search/discover only: "exact" | "estimate" | "page" — how `total` was derived. `estimate`
        # means the count ran out of time or failed: a lower bound.
        self.total_count_status = response.headers.get("Total-Count-Status")
        # search/discover only: why a filter was flagged (for example an industry name no stored
        # value matches) and what to change. None when absent.
        self.search_warning = response.headers.get("Search-Warning")

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """Send a POST request and return the parsed JSON response."""
        return self._request("POST", path, body)

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send a GET request and return the parsed JSON response."""
        return self._request("GET", path, None, params)

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        path = _route(path, self._sandbox)
        url, headers = (
            (path, None)
            if self._owns_client
            else (f"{self._base_url}{path}", self._default_headers())
        )
        deadline = time.monotonic() + self._timeout
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.request(
                    method, url, json=body, params=params, headers=headers
                )
            except httpx.ConnectError:
                wait = _retry_wait(attempt, self._max_retries, None, deadline)
                if wait is None:
                    raise
                time.sleep(wait)
                continue
            self._update_response_headers(response)
            if response.status_code < 400:
                return response.json()
            wait = _retry_wait(attempt, self._max_retries, response, deadline)
            if wait is None:
                raise _build_exception(response)
            time.sleep(wait)
        raise AssertionError("unreachable")

    def health(self) -> HealthResponse:
        """Check API health status."""
        return HealthResponse.model_validate(self._get("/health"))

    def close(self) -> None:
        """Close the underlying HTTP client."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> DataLegion:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


# Async client


class AsyncDataLegion:
    """Asynchronous client for the Data Legion API.

    Usage::

        from datalegion import AsyncDataLegion

        client = AsyncDataLegion(api_key="legion_...")
        person = await client.person.enrich(email="jane.legion@datalegion.ai")
        print(person.full_name)

    Args:
        api_key: Your API key. Defaults to the ``DATALEGION_API_KEY`` environment variable.
        base_url: The API base URL. Defaults to ``https://api.datalegion.ai``.
        timeout: Seconds before a request times out. Defaults to 60. With ``max_retries``, no
            wait ends more than ``timeout`` after the call began.
        sandbox: Send Enrichment, Bulk Enrichment, Search and Discover to the sandbox: sample
            records, no credits.
        httpx_client: A client to send requests with, instead of one the SDK creates and closes.
            The SDK still sends to ``base_url`` with its key; the client's own timeout applies
            instead of ``timeout``.
        max_retries: Times to try again after a 429 or a 503, or a connection the API refused,
            none of which spends credits. Off (0) unless you set it; 2 is a good start. Each wait
            is the ``Retry-After`` the API asks for, else 1 then 2 seconds; one over 60 seconds,
            or one that would pass ``timeout``, raises the error at once. A 500, 502, 504 or a
            timeout is never tried again, since it may have been charged.

    Raises:
        AuthenticationError: No API key was given or set.

    Every API call raises a :class:`DataLegionError` subclass for an error response:
    ``BadRequestError`` (400), ``AuthenticationError`` (401), ``InsufficientCreditsError`` (402),
    ``PermissionDeniedError`` (403), ``NotFoundError`` (404, no match), ``RequestTimeoutError``
    (408), ``ValidationError`` (422), ``RateLimitError`` (429), ``ServerError`` (5xx) and
    ``APIError`` (any other status). A request that times out or cannot connect raises httpx's
    own exception (``httpx.TimeoutException``, ``httpx.TransportError``) unchanged.
    """

    person: _AsyncPersonResource
    company: _AsyncCompanyResource
    utility: _AsyncUtilityResource

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        sandbox: bool = False,
        httpx_client: httpx.AsyncClient | None = None,
        max_retries: int = 0,
    ) -> None:
        # Trimmed: a key read from a file or pasted with a newline is otherwise rejected by httpx.
        self._api_key = (api_key or os.environ.get("DATALEGION_API_KEY", "")).strip()
        if not self._api_key:
            raise AuthenticationError(
                "No API key provided. Pass api_key= or set the DATALEGION_API_KEY environment variable.",
                status_code=401,
                error="missing_api_key",
            )
        self._base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self._timeout = timeout or DEFAULT_TIMEOUT
        self._max_retries = max(0, max_retries)
        # Sandbox mode: Enrichment, Bulk Enrichment, Search and
        # Discover return sample records, free.
        self._sandbox = sandbox

        if httpx_client is not None:
            self._client = httpx_client
            self._owns_client = False
        else:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                headers=self._default_headers(),
            )
            self._owns_client = True

        # Response header values from the most recent request
        self.request_id: str | None = None
        self.credits_used: int | None = None
        self.credits_remaining: int | None = None
        self.contract_id: str | None = None
        self.rate_limit_limit: int | None = None
        self.rate_limit_remaining: int | None = None
        self.rate_limit_reset: int | None = None
        self.rate_limit_policy: str | None = None
        self.retry_after: int | None = None
        self.correlation_id: str | None = None
        self.total_count_status: str | None = None
        self.search_warning: str | None = None

        self.person = _AsyncPersonResource(self)
        self.company = _AsyncCompanyResource(self)
        self.utility = _AsyncUtilityResource(self)
        self.credits = _AsyncCreditsResource(self)

    def _default_headers(self) -> dict[str, str]:
        return {
            "API-Key": self._api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }

    def _update_response_headers(self, response: httpx.Response) -> None:
        self.request_id = response.headers.get("Request-ID")
        self.credits_used = _safe_int(response.headers.get("Credits-Used"))
        self.credits_remaining = _safe_int(response.headers.get("Credits-Remaining"))
        self.contract_id = response.headers.get("Contract-ID")
        self.rate_limit_limit = _safe_int(response.headers.get("RateLimit-Limit"))
        self.rate_limit_remaining = _safe_int(response.headers.get("RateLimit-Remaining"))
        self.rate_limit_reset = _safe_int(response.headers.get("RateLimit-Reset"))
        self.rate_limit_policy = response.headers.get("RateLimit-Policy")
        self.retry_after = _safe_int(response.headers.get("Retry-After"))
        self.correlation_id = response.headers.get("Correlation-ID")
        # search/discover only: "exact" | "estimate" | "page" — how `total` was derived. `estimate`
        # means the count ran out of time or failed: a lower bound.
        self.total_count_status = response.headers.get("Total-Count-Status")
        # search/discover only: why a filter was flagged (for example an industry name no stored
        # value matches) and what to change. None when absent.
        self.search_warning = response.headers.get("Search-Warning")

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """Send a POST request and return the parsed JSON response."""
        return await self._request("POST", path, body)

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send a GET request and return the parsed JSON response."""
        return await self._request("GET", path, None, params)

    async def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        path = _route(path, self._sandbox)
        url, headers = (
            (path, None)
            if self._owns_client
            else (f"{self._base_url}{path}", self._default_headers())
        )
        deadline = time.monotonic() + self._timeout
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._client.request(
                    method, url, json=body, params=params, headers=headers
                )
            except httpx.ConnectError:
                wait = _retry_wait(attempt, self._max_retries, None, deadline)
                if wait is None:
                    raise
                await asyncio.sleep(wait)
                continue
            self._update_response_headers(response)
            if response.status_code < 400:
                return response.json()
            wait = _retry_wait(attempt, self._max_retries, response, deadline)
            if wait is None:
                raise _build_exception(response)
            await asyncio.sleep(wait)
        raise AssertionError("unreachable")

    async def health(self) -> HealthResponse:
        """Check API health status."""
        return HealthResponse.model_validate(await self._get("/health"))

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> AsyncDataLegion:
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()
