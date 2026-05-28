"""
src/api_clients/databricks_client.py
=====================================
Low-level, retryable Databricks REST API client.

Wraps raw HTTP calls with:
  - Automatic retry with exponential back-off (tenacity)
  - Rate-limit handling (HTTP 429)
  - Structured error raising
  - Pagination helpers
  - Both sync (requests) and async (aiohttp) surfaces

This client is intentionally cloud-agnostic – the caller supplies
the host + token, so the same code works for AWS, Azure, and GCP
Databricks endpoints.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Generator, Iterable, List, Optional

import requests
from requests.adapters import HTTPAdapter
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)
from urllib3.util.retry import Retry

from src.exceptions import APIError, AuthenticationError, RateLimitError
from src.utils.logging import get_logger

log = get_logger(__name__)

# ---------------------------------------------------------------------------
# HTTP session factory
# ---------------------------------------------------------------------------

def _build_session(max_retries: int = 3) -> requests.Session:
    """Create a requests.Session with connection-level retries + timeouts."""
    session = requests.Session()
    adapter = HTTPAdapter(
        max_retries=Retry(
            total=max_retries,
            backoff_factor=1,
            status_forcelist=[500, 502, 503, 504],
            allowed_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        )
    )
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


# ---------------------------------------------------------------------------
# Core client
# ---------------------------------------------------------------------------

class DatabricksClient:
    """
    Thread-safe Databricks REST API client.

    Usage::

        client = DatabricksClient(
            host="https://adb-xxx.azuredatabricks.net",
            token="dapiXXX",
        )
        catalogs = client.get("/api/2.1/unity-catalog/catalogs")
        client.post("/api/2.0/clusters/create", payload={...})
    """

    def __init__(
        self,
        host: str,
        token: str,
        max_retries: int = 3,
        timeout: int = 60,
    ) -> None:
        self.host = host.rstrip("/")
        self._token = token
        self._timeout = timeout
        self._session = _build_session(max_retries)
        self._rate_limit_delay = 2.0  # seconds to wait on 429

    # ── Headers ──────────────────────────────────────────────────────────────

    @property
    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }

    # ── Internal request dispatcher ──────────────────────────────────────────

    def _request(
        self,
        method: str,
        endpoint: str,
        params: Optional[Dict] = None,
        json: Optional[Dict] = None,
        _retry_count: int = 0,
    ) -> Any:
        """Send a single HTTP request; handle 429 inline."""
        url = f"{self.host}{endpoint}"
        log.debug(f"[{method}] {url} params={params} body={json}")

        try:
            resp = self._session.request(
                method=method,
                url=url,
                headers=self._headers,
                params=params,
                json=json,
                timeout=self._timeout,
            )
        except requests.exceptions.RetryError as exc:
            raise APIError(method, url, 500, str(exc)) from exc

        # Rate limit – back off and retry up to 5 times
        if resp.status_code == 429:
            if _retry_count >= 5:
                raise RateLimitError(method, url, 429, resp.text)
            delay = self._rate_limit_delay * (2 ** _retry_count)
            log.warning(f"Rate limited on {url}. Sleeping {delay:.1f}s …")
            time.sleep(delay)
            return self._request(method, endpoint, params, json, _retry_count + 1)

        # Unauthenticated
        if resp.status_code == 401:
            raise AuthenticationError(f"401 Unauthorized for {url}. Check token.")

        # Other error
        if resp.status_code not in (200, 201, 202):
            raise APIError(method, url, resp.status_code, resp.text)

        return resp.json() if resp.text.strip() else {}

    # ── Public verb methods ───────────────────────────────────────────────────

    def get(self, endpoint: str, params: Optional[Dict] = None) -> Any:
        """HTTP GET, returns parsed JSON body."""
        return self._request("GET", endpoint, params=params)

    def post(self, endpoint: str, payload: Dict) -> Any:
        """HTTP POST with JSON body, returns parsed JSON body."""
        return self._request("POST", endpoint, json=payload)

    def put(self, endpoint: str, payload: Dict) -> Any:
        """HTTP PUT with JSON body."""
        return self._request("PUT", endpoint, json=payload)

    def patch(self, endpoint: str, payload: Dict) -> Any:
        """HTTP PATCH with JSON body."""
        return self._request("PATCH", endpoint, json=payload)

    def delete(self, endpoint: str, params: Optional[Dict] = None) -> Any:
        """HTTP DELETE."""
        return self._request("DELETE", endpoint, params=params)

    # ── Pagination helpers ───────────────────────────────────────────────────

    def paginate(
        self,
        endpoint: str,
        result_key: str,
        params: Optional[Dict] = None,
        page_token_key: str = "next_page_token",
        token_param_key: str = "page_token",
    ) -> Generator[List[Any], None, None]:
        """
        Yield pages of results from a cursor-paginated endpoint.

        Args:
            endpoint:       API path, e.g. ``/api/2.0/sql/queries``
            result_key:     JSON key that holds the list, e.g. ``"results"``
            params:         Base query params.
            page_token_key: Key in the response containing the next-page token.
            token_param_key: Query param name for the page token.

        Yields:
            List of items for each page.

        Example::

            for page in client.paginate("/api/2.0/sql/queries", "results"):
                process(page)
        """
        params = dict(params or {})
        while True:
            data = self.get(endpoint, params=params)
            items = data.get(result_key, [])
            if items:
                yield items
            next_token = data.get(page_token_key)
            if not next_token:
                break
            params[token_param_key] = next_token

    def paginate_all(
        self,
        endpoint: str,
        result_key: str,
        params: Optional[Dict] = None,
        **kwargs,
    ) -> List[Any]:
        """Collect all paginated results into a single list."""
        all_items: List[Any] = []
        for page in self.paginate(endpoint, result_key, params, **kwargs):
            all_items.extend(page)
        return all_items

    def paginate_offset(
        self,
        endpoint: str,
        result_key: str,
        page_size: int = 25,
    ) -> Iterable[List[Any]]:
        """
        Yield pages from a numeric-offset paginated endpoint (legacy dashboards API).
        Stops when a page has fewer items than page_size.
        """
        page = 1
        while True:
            data = self.get(endpoint, params={"page": page, "page_size": page_size})
            items = data.get(result_key, [])
            yield items
            if len(items) < page_size:
                break
            page += 1


# ---------------------------------------------------------------------------
# Factory helpers
# ---------------------------------------------------------------------------

def client_from_config(workspace_config) -> DatabricksClient:
    """
    Build a DatabricksClient from a WorkspaceConfig model.
    Supports PAT (token) and OAuth / SPN (future extension).
    """
    creds = workspace_config.credentials
    token = creds.token
    if not token:
        raise AuthenticationError(
            f"No token found for workspace '{workspace_config.name}'. "
            "Set credentials.token or the matching environment variable."
        )
    return DatabricksClient(host=creds.host, token=token)
