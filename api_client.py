"""
Kobo API client — handles authentication, pagination, and rate-limiting
for the KoboToolbox v2 API.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Generator
from urllib.parse import urljoin

import requests
from requests.auth import HTTPBasicAuth


class KoboAPIError(Exception):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}: {message}")


class KoboClient:
    PAGE_SIZE = 1000  # results per paginated request (Kobo max)

    def __init__(self, base_url: str, auth_type: str, credential: str | tuple[str, str]):
        """
        base_url    — e.g. "https://kobo.drc.ngo"
        auth_type   — "token" | "basic"
        credential  — token string (str) or (username, password) tuple
        """
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json"})

        if auth_type == "token":
            self.session.headers["Authorization"] = f"Token {credential}"
        else:
            user, pwd = credential
            self.session.auth = HTTPBasicAuth(user, pwd)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _url(self, path: str) -> str:
        if not path.startswith("/"):
            path = "/" + path
        return urljoin(self.base_url, path)

    def _get(self, path: str, params: dict | None = None, timeout: int = 30) -> dict:
        url = self._url(path)
        resp = self.session.get(url, params=params, timeout=timeout)
        if resp.status_code == 403:
            raise KoboAPIError(403, "Access denied — superuser account required for this endpoint.")
        if resp.status_code == 401:
            raise KoboAPIError(401, "Authentication failed — check credentials.")
        if not resp.ok:
            raise KoboAPIError(resp.status_code, resp.text[:300])
        return resp.json()

    def _paginate(
        self,
        path: str,
        params: dict | None = None,
        max_pages: int = 200,
    ) -> Generator[dict, None, None]:
        """
        Yield every result item across all pages.

        The first request uses path + params. Every subsequent request follows
        the absolute 'next' URL returned by the API directly — no manual
        offset arithmetic needed.
        """
        params = dict(params or {})
        params.setdefault("limit", self.PAGE_SIZE)

        url: str = self._url(path)
        current_params: dict | None = params

        for _ in range(max_pages):
            resp = self.session.get(url, params=current_params, timeout=120)
            if resp.status_code == 403:
                raise KoboAPIError(403, "Access denied — superuser account required for this endpoint.")
            if resp.status_code == 401:
                raise KoboAPIError(401, "Authentication failed — check credentials.")
            if not resp.ok:
                raise KoboAPIError(resp.status_code, resp.text[:300])

            data = resp.json()
            results = data.get("results", data if isinstance(data, list) else [])
            for item in results:
                yield item

            next_url: str | None = data.get("next") if isinstance(data, dict) else None
            if not next_url:
                break

            # Follow the absolute 'next' URL — params are already embedded in it
            url = next_url
            current_params = None
            time.sleep(0.1)  # be polite to the server

    # ------------------------------------------------------------------
    # Public API methods
    # ------------------------------------------------------------------

    def verify_connection(self) -> dict:
        """Fetch /me/ to test credentials and return user profile."""
        return self._get("/me/")

    def check_superuser(self, username: str) -> bool:
        """
        Confirm superuser status by querying /api/v2/users/?q=username:<username>.
        /me/ does not reliably expose is_superuser on all Kobo deployments,
        so we resolve it here using the users endpoint (superuser-only itself).
        Returns False if the call fails or the user is not found.
        """
        try:
            data = self._get("/api/v2/users/", params={"q": f"username:{username}", "limit": 1})
            results = data.get("results", [])
            if results:
                return bool(results[0].get("is_superuser", False))
        except KoboAPIError:
            pass
        return False

    # --- Users ---------------------------------------------------------

    def get_users(self, q: str | None = None) -> list[dict]:
        params = {}
        if q:
            params["q"] = q
        return list(self._paginate("/api/v2/users/", params=params))

    # --- Project views & assets ----------------------------------------

    def get_project_views(self) -> list[dict]:
        """Return all project views available to this user."""
        return list(self._paginate("/api/v2/project-views/"))

    def stream_project_view_assets(
        self, view_uid: str
    ) -> Generator[tuple[list[dict], int, int], None, None]:
        """
        Stream all assets from a project view, yielding
        (page_records, fetched_so_far, total_count) per page.
        total_count is read from the first response's `count` field.
        """
        path = f"/api/v2/project-views/{view_uid}/assets/"
        params: dict | None = {"limit": self.PAGE_SIZE}
        url: str = self._url(path)
        fetched = 0
        total = 0

        while True:
            resp = self.session.get(url, params=params, timeout=120)
            if resp.status_code == 403:
                raise KoboAPIError(403, "Access denied.")
            if resp.status_code == 401:
                raise KoboAPIError(401, "Authentication failed.")
            if not resp.ok:
                raise KoboAPIError(resp.status_code, resp.text[:300])

            data = resp.json()
            if fetched == 0:
                total = data.get("count", 0)

            batch: list[dict] = data.get("results", [])
            fetched += len(batch)
            yield batch, fetched, total

            next_url: str | None = data.get("next")
            if not next_url:
                break
            url = next_url
            params = None
            time.sleep(0.05)

    # --- Audit logs (covers both access events and action history) ----

    MAX_ACCESS_LOGS = 100_000  # hard cap to avoid memory/timeout issues

    def stream_access_logs(
        self, since_date: str
    ) -> Generator[tuple[list[dict], int, int], None, None]:
        """
        Stream log_type:access entries, yielding (batch, fetched, total) per page.
        Stops automatically after MAX_ACCESS_LOGS records.
        total comes from the first response's `count` field (0 if absent).
        """
        q = f'log_type:access AND date_created__date__gte:"{since_date}"'
        params: dict | None = {"q": q, "limit": self.PAGE_SIZE}
        url: str = self._url("/api/v2/audit-logs/")
        fetched = 0
        total = 0

        while True:
            resp = self.session.get(url, params=params, timeout=120)
            if resp.status_code == 403:
                raise KoboAPIError(403, "Access denied — superuser account required.")
            if resp.status_code == 401:
                raise KoboAPIError(401, "Authentication failed — check credentials.")
            if not resp.ok:
                raise KoboAPIError(resp.status_code, resp.text[:300])

            data = resp.json()
            if fetched == 0:
                total = data.get("count", 0)

            batch: list[dict] = data.get("results", [])
            fetched += len(batch)
            yield batch, fetched, total

            if fetched >= self.MAX_ACCESS_LOGS:
                break  # cap reached — stop paging

            next_url: str | None = data.get("next")
            if not next_url:
                break
            url = next_url
            params = None
            time.sleep(0.1)

    def get_audit_logs(self, q: str | None = None) -> list[dict]:
        """Fetch all audit log types (used for the Audit Logs tab)."""
        params = {}
        if q:
            params["q"] = q
        return list(self._paginate("/api/v2/audit-logs/", params=params))

    # --- Project history logs ------------------------------------------

    def get_project_history_logs(self, q: str | None = None, max_pages: int = 30) -> list[dict]:
        params = {}
        if q:
            params["q"] = q
        return list(self._paginate("/api/v2/project-history-logs/", params=params, max_pages=max_pages))

    # --- Organizations -------------------------------------------------

    def get_organizations(self) -> list[dict]:
        return list(self._paginate("/api/v2/organizations/"))


# ------------------------------------------------------------------
# IP geolocation helpers (uses ip-api.com — free, no key required)
# ------------------------------------------------------------------

def geolocate_ips(ips: list[str], batch_size: int = 100) -> dict[str, dict]:
    """
    Returns {ip: {country, country_code, city, isp, lat, lon}} for each IP.
    Falls back gracefully on network errors.
    Private/reserved IPs are returned as "Private/Internal".
    """
    results: dict[str, dict] = {}
    private_prefixes = ("10.", "192.168.", "172.16.", "172.17.", "172.18.",
                        "172.19.", "172.20.", "172.21.", "172.22.", "172.23.",
                        "172.24.", "172.25.", "172.26.", "172.27.", "172.28.",
                        "172.29.", "172.30.", "172.31.", "127.", "::1", "fc",
                        "fd", "fe80")

    public_ips = []
    for ip in set(ips):
        if any(ip.startswith(p) for p in private_prefixes):
            results[ip] = {"country": "Private/Internal", "country_code": "XX",
                           "city": "—", "isp": "—", "lat": None, "lon": None}
        else:
            public_ips.append(ip)

    # Batch requests (max 100 per call for ip-api.com)
    for i in range(0, len(public_ips), batch_size):
        batch = public_ips[i : i + batch_size]
        try:
            payload = [{"query": ip} for ip in batch]
            resp = requests.post(
                "http://ip-api.com/batch",
                json=payload,
                timeout=15,
                params={"fields": "status,country,countryCode,city,isp,lat,lon,query"},
            )
            if resp.ok:
                for entry in resp.json():
                    ip = entry.get("query", "")
                    if entry.get("status") == "success":
                        results[ip] = {
                            "country": entry.get("country", "Unknown"),
                            "country_code": entry.get("countryCode", "??"),
                            "city": entry.get("city", ""),
                            "isp": entry.get("isp", ""),
                            "lat": entry.get("lat"),
                            "lon": entry.get("lon"),
                        }
                    else:
                        results[ip] = {"country": "Unknown", "country_code": "??",
                                       "city": "", "isp": "", "lat": None, "lon": None}
        except Exception:
            for ip in batch:
                results[ip] = {"country": "Lookup failed", "country_code": "??",
                               "city": "", "isp": "", "lat": None, "lon": None}
        time.sleep(0.5)  # ip-api rate limit: 45 req/min on free tier

    return results


def parse_dt(value: str | None) -> datetime | None:
    """Parse ISO datetime string to UTC-aware datetime, or None."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def days_since(dt: datetime | None) -> int | None:
    if dt is None:
        return None
    now = datetime.now(timezone.utc)
    return (now - dt).days
