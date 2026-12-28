"""Resilient HTTP client wrapper for fetching flight API payloads.

Provides configurable timeout, retry logic with exponential backoff, support
for GET and POST methods with query parameters and JSON payloads, cookie
control, per-host throttling and robust exception handling. Never raises on
network problems - callers get ``None`` and decide what to do.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

logger = logging.getLogger(__name__)


class HTTPFetcher:
    """Robust HTTP client with built-in retry mechanism and error handling."""

    DEFAULT_USER_AGENT = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )

    def __init__(
        self,
        timeout: int = 15,
        max_retries: int = 3,
        retry_backoff_factor: float = 1.0,
        user_agent: Optional[str] = None,
        min_interval_per_host: float = 0.0,
    ) -> None:
        """Initializes the HTTP fetcher with custom timeout and retry parameters.

        Args:
            timeout: Request timeout in seconds.
            max_retries: Total number of retry attempts on network/server errors.
            retry_backoff_factor: Factor for exponential backoff between retries.
            user_agent: Custom User-Agent string for HTTP headers.
            min_interval_per_host: Minimum pause (seconds) between two requests
                to the same host - keeps the scanner polite towards sources.
        """
        self.timeout: int = timeout
        self.max_retries: int = max_retries
        self.retry_backoff_factor: float = retry_backoff_factor
        self.user_agent: str = user_agent or self.DEFAULT_USER_AGENT
        self.min_interval_per_host: float = max(0.0, min_interval_per_host)
        self._last_request_at: Dict[str, float] = {}
        self.request_count: int = 0

        self.session: requests.Session = self._create_configured_session()

    def clone(self) -> "HTTPFetcher":
        """Nowy fetcher z tymi samymi ustawieniami i własną sesją (dla osobnego wątku)."""
        return HTTPFetcher(
            timeout=self.timeout,
            max_retries=self.max_retries,
            retry_backoff_factor=self.retry_backoff_factor,
            user_agent=self.user_agent,
            min_interval_per_host=self.min_interval_per_host,
        )

    def _create_configured_session(self) -> requests.Session:
        """Configures a requests.Session with connection pooling and retry adapters."""
        session = requests.Session()

        retries = Retry(
            total=self.max_retries,
            backoff_factor=self.retry_backoff_factor,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET", "POST"],
            raise_on_status=False,
            respect_retry_after_header=True,
        )

        adapter = HTTPAdapter(max_retries=retries)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        session.headers.update({"User-Agent": self.user_agent})

        return session

    def _throttle(self, url: str) -> None:
        """Sleeps if the previous request to the same host was too recent."""
        if self.min_interval_per_host <= 0:
            return
        host = urlsplit(url).netloc
        last = self._last_request_at.get(host)
        if last is not None:
            wait = self.min_interval_per_host - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
        self._last_request_at[host] = time.monotonic()

    def request(
        self,
        url: str,
        method: str = "GET",
        params: Optional[Dict[str, Any]] = None,
        json_data: Optional[Any] = None,
        data: Optional[Any] = None,
        headers: Optional[Dict[str, str]] = None,
        send_cookies: bool = True,
        timeout: Optional[int] = None,
    ) -> Optional[requests.Response]:
        """Executes a request and returns the response, or None on any failure.

        HTTP status >= 400 counts as a failure (logged, returns None).
        """
        http_method = method.strip().upper()
        effective_timeout = timeout or self.timeout

        if not send_cookies:
            self.session.cookies.clear()

        self._throttle(url)
        self.request_count += 1

        logger.debug(
            "Executing %s request to %s with params: %s, has_json: %s, send_cookies: %s",
            http_method,
            url,
            params,
            bool(json_data),
            send_cookies,
        )

        try:
            if http_method == "POST":
                response = self.session.post(
                    url=url,
                    params=params,
                    json=json_data,
                    data=data,
                    headers=headers,
                    timeout=effective_timeout,
                )
            else:
                response = self.session.get(
                    url=url,
                    params=params,
                    headers=headers,
                    timeout=effective_timeout,
                )

            if not send_cookies:
                self.session.cookies.clear()

            if response.status_code >= 400:
                logger.error(
                    "HTTP %d error when fetching %s via %s. Response preview: %s",
                    response.status_code,
                    url,
                    http_method,
                    str(response.text)[:300],
                )
                return None

            return response

        except requests.exceptions.Timeout as timeout_err:
            logger.error(
                "Request timeout (%ds) exceeded for %s %s: %s",
                effective_timeout,
                http_method,
                url,
                timeout_err,
            )
            return None

        except requests.exceptions.ConnectionError as conn_err:
            logger.error(
                "Connection failed when reaching %s %s: %s",
                http_method,
                url,
                conn_err,
            )
            return None

        except requests.exceptions.RequestException as req_err:
            logger.error(
                "Generic requests failure when requesting %s %s: %s",
                http_method,
                url,
                req_err,
            )
            return None

    def fetch_json(
        self,
        url: str,
        method: str = "GET",
        params: Optional[Dict[str, Any]] = None,
        json_data: Optional[Any] = None,
        data: Optional[Any] = None,
        headers: Optional[Dict[str, str]] = None,
        send_cookies: bool = True,
        timeout: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """Executes an HTTP request (GET or POST) and parses the JSON response body.

        Catches RequestException and JSONDecodeError cleanly without crashing,
        logging failure context to assist operational observability.

        Args:
            url: The HTTP/HTTPS endpoint to query.
            method: HTTP method ('GET' or 'POST'). Defaults to 'GET'.
            params: Optional query parameters passed to the request URL.
            json_data: Optional JSON serializable payload for POST request body.
            data: Optional raw payload for POST request body.
            headers: Optional additional request headers (e.g. x-source, custom user-agent).
            send_cookies: If False, strips and clears cookies before/after request.
            timeout: Optional per-call timeout override in seconds.

        Returns:
            Decoded JSON dictionary if successful, or None if the request failed.
            A JSON list root is wrapped as ``{"results": [...]}``.
        """
        req_headers = {"Accept": "application/json"}
        if headers:
            req_headers.update(headers)

        response = self.request(
            url=url,
            method=method,
            params=params,
            json_data=json_data,
            data=data,
            headers=req_headers,
            send_cookies=send_cookies,
            timeout=timeout,
        )
        if response is None:
            return None

        try:
            body = response.json()
        except (json.JSONDecodeError, ValueError) as json_err:
            logger.error(
                "Failed to decode JSON from %s: %s. Raw response content: %s",
                url,
                json_err,
                str(response.text)[:300],
            )
            return None

        if not isinstance(body, dict):
            if isinstance(body, list):
                return {"results": body}
            logger.warning(
                "Unexpected JSON root type from %s: expected dict, received %s",
                url,
                type(body).__name__,
            )
            return None

        logger.debug("Successfully fetched and decoded JSON from %s", url)
        return body

    def fetch_text(
        self,
        url: str,
        method: str = "GET",
        params: Optional[Dict[str, Any]] = None,
        json_data: Optional[Any] = None,
        data: Optional[Any] = None,
        headers: Optional[Dict[str, str]] = None,
        send_cookies: bool = True,
        timeout: Optional[int] = None,
        encoding: Optional[str] = None,
    ) -> Optional[str]:
        """Executes a request and returns the decoded body text (HTML, XML, SSE...).

        Pass ``encoding`` when the server is known not to declare one.
        """
        response = self.request(
            url=url,
            method=method,
            params=params,
            json_data=json_data,
            data=data,
            headers=headers,
            send_cookies=send_cookies,
            timeout=timeout,
        )
        if response is None:
            return None
        if encoding:
            response.encoding = encoding
        elif not response.encoding or response.encoding.lower() == "iso-8859-1":
            # brak deklaracji kodowania (czeste w RSS) - zgadujemy po tresci
            response.encoding = response.apparent_encoding or "utf-8"
        return response.text

    def get_json(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        send_cookies: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """Convenience wrapper for GET requests with query parameters."""
        return self.fetch_json(
            url=url,
            method="GET",
            params=params,
            headers=headers,
            send_cookies=send_cookies,
        )

    def post_json(
        self,
        url: str,
        json_data: Optional[Any] = None,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        send_cookies: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """Convenience wrapper for POST requests with JSON payload."""
        return self.fetch_json(
            url=url,
            method="POST",
            params=params,
            json_data=json_data,
            headers=headers,
            send_cookies=send_cookies,
        )

    def close(self) -> None:
        """Closes the underlying requests session."""
        self.session.close()

    def __enter__(self) -> HTTPFetcher:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
