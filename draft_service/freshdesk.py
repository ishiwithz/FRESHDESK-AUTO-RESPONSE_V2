"""Freshdesk v2 client of the draft service.

Read-only except one write: `add_private_note`, always with `private: true`
(hard rule 1 in CLAUDE.md).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from kb_core.config import Settings

log = logging.getLogger(__name__)

PER_PAGE = 100
MAX_PAGES = 50


class FreshdeskError(RuntimeError):
    """A Freshdesk call failed; `status_code` is the HTTP status when there was one."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class _RetryableError(FreshdeskError):
    pass


@dataclass(frozen=True)
class Company:
    id: int
    name: str


class _Limiter:
    """At most `per_minute` calls a minute, spaced evenly."""

    def __init__(self, per_minute: int) -> None:
        self._gap = 60.0 / per_minute
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            delay = self._next - now
            self._next = max(now, self._next) + self._gap
        if delay > 0:
            time.sleep(delay)


def parse_time(value: str) -> datetime:
    """A Freshdesk timestamp ("2026-10-06T04:12:00Z") as an aware UTC datetime."""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class FreshdeskClient:
    def __init__(
        self,
        settings: Settings,
        transport: httpx.BaseTransport | None = None,
        *,
        pace: bool = True,
    ) -> None:
        domain = settings.require("freshdesk_domain").removeprefix("https://").strip("/")
        self._http = httpx.Client(
            base_url=f"https://{domain}/api/v2",
            auth=(settings.require("freshdesk_api_key"), "X"),
            timeout=httpx.Timeout(30.0, connect=5.0),
            transport=transport,
            headers={"Accept": "application/json"},
        )
        self._limiter = _Limiter(settings.freshdesk_calls_per_minute) if pace else None

    def close(self) -> None:
        self._http.close()

    @retry(
        retry=retry_if_exception_type(_RetryableError),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, max=30),
        reraise=True,
    )
    def _get(self, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
        if self._limiter:
            self._limiter.wait()
        try:
            response = self._http.get(path, params=params)
        except httpx.TransportError as exc:
            raise _RetryableError(f"Freshdesk GET {path} could not connect") from exc
        if response.status_code == 429:
            pause = min(int(response.headers.get("Retry-After", "30") or 30), 60)
            time.sleep(pause)
            raise _RetryableError(f"Freshdesk GET {path} was rate limited", 429)
        if response.status_code >= 500:
            raise _RetryableError(f"Freshdesk GET {path} failed", response.status_code)
        if response.status_code >= 400:
            raise FreshdeskError(
                f"Freshdesk GET {path} failed with status {response.status_code}",
                response.status_code,
            )
        return response

    def _pages(self, path: str, params: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        for page in range(1, MAX_PAGES + 1):
            items = self._get(path, {**(params or {}), "per_page": PER_PAGE, "page": page}).json()
            yield from items
            if len(items) < PER_PAGE:
                return

    def companies_named(self, names: list[str]) -> list[Company]:
        """The companies whose name is one of `names` (case ignored), looked up by name only."""
        found: dict[int, Company] = {}
        for name in names:
            data = self._get("/companies/autocomplete", {"name": name}).json()
            for item in data.get("companies", []):
                if str(item.get("name", "")).strip().casefold() == name.strip().casefold():
                    found[int(item["id"])] = Company(int(item["id"]), str(item["name"]))
        return list(found.values())

    def company_tickets(self, company_id: int, updated_since: datetime) -> list[dict[str, Any]]:
        """Every ticket of the company updated since the given time (the caller filters)."""
        since = updated_since.strftime("%Y-%m-%dT%H:%M:%SZ")
        params = {"company_id": company_id, "updated_since": since}
        return list(self._pages("/tickets", params))

    def tickets_updated_since(self, updated_since: datetime, include: str) -> list[dict[str, Any]]:
        """Every ticket updated since the given time, any status (the caller filters).

        `include` embeds extra objects in each ticket ("stats,requester,company"). The list has
        no description; read one ticket with `ticket` for that.
        """
        since = updated_since.strftime("%Y-%m-%dT%H:%M:%SZ")
        return list(self._pages("/tickets", {"updated_since": since, "include": include}))

    def ticket(self, ticket_id: int, include: str | None = None) -> dict[str, Any]:
        params = {"include": include} if include else None
        result: dict[str, Any] = self._get(f"/tickets/{ticket_id}", params).json()
        return result

    def company(self, company_id: int) -> dict[str, Any]:
        result: dict[str, Any] = self._get(f"/companies/{company_id}").json()
        return result

    def conversations(self, ticket_id: int) -> list[dict[str, Any]]:
        return list(self._pages(f"/tickets/{ticket_id}/conversations"))

    def contact(self, contact_id: int) -> dict[str, Any]:
        result: dict[str, Any] = self._get(f"/contacts/{contact_id}").json()
        return result

    def company_contacts(self, company_id: int) -> list[dict[str, Any]]:
        return list(self._pages("/contacts", {"company_id": company_id}))

    def agents(self) -> list[dict[str, Any]]:
        return list(self._pages("/agents"))

    def add_private_note(self, ticket_id: int, html_body: str) -> int:
        """The one write: an approved draft as a private note. Not retried (no double posts)."""
        if self._limiter:
            self._limiter.wait()
        try:
            response = self._http.post(
                f"/tickets/{ticket_id}/notes", json={"body": html_body, "private": True}
            )
        except httpx.TransportError as exc:
            raise FreshdeskError(f"Freshdesk note on ticket {ticket_id} could not connect") from exc
        if response.status_code not in (200, 201):
            raise FreshdeskError(
                f"Freshdesk note on ticket {ticket_id} failed with status {response.status_code}",
                response.status_code,
            )
        return int(response.json()["id"])
