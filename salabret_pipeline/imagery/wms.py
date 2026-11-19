"""WMS-backed imagery source."""

from __future__ import annotations

import fcntl
import hashlib
import math
import random
import threading
import time
from copy import deepcopy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import numpy as np
import rasterio
import requests
from requests.adapters import HTTPAdapter

from .base import ImageryRead, ImagerySource
from .grid import RasterGrid


_SENSITIVE_QUERY_KEYS = {
    "access_token",
    "api_key",
    "apikey",
    "key",
    "password",
    "sig",
    "signature",
    "token",
}
_ENDPOINT_LOCK_GUARD = threading.Lock()
_ENDPOINT_LOCKS: dict[str, threading.Lock] = {}
_ENDPOINT_LAST_REQUEST: dict[str, float] = {}


def _is_sensitive_query_key(value: str) -> bool:
    normalized = value.lower().replace("-", "_").replace(".", "_")
    return (
        normalized in _SENSITIVE_QUERY_KEYS
        or normalized.endswith("_key")
        or any(
            marker in normalized
            for marker in (
                "auth",
                "credential",
                "password",
                "secret",
                "signature",
                "token",
            )
        )
    )


def redact_url(value: str) -> str:
    """Remove URL userinfo and redact common secret query parameters."""
    parsed = urlsplit(value.strip())
    public_netloc = parsed.netloc.rsplit("@", 1)[-1]
    query = urlencode(
        sorted(
            [
                (
                    key,
                    "REDACTED"
                    if _is_sensitive_query_key(key)
                    else item,
                )
                for key, item in parse_qsl(
                    parsed.query, keep_blank_values=True
                )
            ]
        )
    )
    return urlunsplit(
        (parsed.scheme.lower(), public_netloc.lower(), parsed.path, query, "")
    )


def redact_url_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    """Deep-copy configuration while removing secrets from persisted URLs."""
    result = deepcopy(dict(value))

    def visit(item: Any) -> None:
        if isinstance(item, dict):
            for key, child in item.items():
                if (
                    key in {"request_url", "service_url", "url"}
                    and isinstance(child, str)
                    and "://" in child
                ):
                    item[key] = redact_url(child)
                else:
                    visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)

    visit(result)
    return result


def wms_endpoint_identity(value: str) -> str:
    """Return a secret-free identity shared by requests to one endpoint."""
    parsed = urlsplit(value.strip())
    public_netloc = parsed.netloc.rsplit("@", 1)[-1]
    endpoint = urlunsplit(
        (parsed.scheme.lower(), public_netloc.lower(), parsed.path, "", "")
    )
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()[:20]


def _http_session(
    *,
    retry_total: int,
    backoff_factor_s: float,
    backoff_jitter_s: float,
    user_agent: str,
) -> requests.Session:
    session = requests.Session()
    # Retries are explicit in ``read`` so every attempt is globally paced.
    adapter = HTTPAdapter(max_retries=0)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers["User-Agent"] = user_agent
    return session


class WmsImagerySource(ImagerySource):
    """Read exact-grid RGB GeoTIFF responses from an OGC WMS service."""

    def __init__(
        self,
        name: str,
        service_url: str,
        layer: str,
        crs: str,
        *,
        version: str = "1.3.0",
        timeout_s: float = 120,
        connect_timeout_s: float = 10,
        read_timeout_s: float | None = None,
        request_interval_s: float = 1.0,
        retry_total: int = 3,
        retry_backoff_factor_s: float = 1.0,
        retry_jitter_s: float = 0.5,
        max_width_px: int = 4096,
        max_height_px: int = 4096,
        offline: bool = False,
        user_agent: str = "salabret/0.1",
        cache_revision: str = "",
        styles: str = "",
        image_format: str = "image/tiff",
        transparent: bool = True,
        rate_limit_path: Path | None = None,
        session: requests.Session | None = None,
    ) -> None:
        """Initialize a WMS source without making a network request."""
        super().__init__(name)
        if not service_url.strip() or not layer.strip():
            raise ValueError("WMS service_url and layer must be non-empty")
        self.service_url = service_url.strip()
        self.service_identity = hashlib.sha256(
            self.service_url.encode("utf-8")
        ).hexdigest()
        self.endpoint_identity = wms_endpoint_identity(self.service_url)
        self.layer = layer.strip()
        self.crs = rasterio.crs.CRS.from_user_input(crs)
        self.version = version
        self.connect_timeout_s = float(connect_timeout_s)
        self.read_timeout_s = float(
            timeout_s if read_timeout_s is None else read_timeout_s
        )
        self.request_interval_s = float(request_interval_s)
        self.retry_total = int(retry_total)
        self.retry_backoff_factor_s = float(retry_backoff_factor_s)
        self.retry_jitter_s = float(retry_jitter_s)
        self.max_width_px = int(max_width_px)
        self.max_height_px = int(max_height_px)
        self.offline = bool(offline)
        self.user_agent = user_agent.strip()
        self.cache_revision = cache_revision.strip()
        self.styles = styles.strip()
        self.image_format = image_format.strip()
        self.transparent = transparent
        self.rate_limit_path = (
            rate_limit_path.resolve() if rate_limit_path is not None else None
        )
        numeric_values = {
            "connect_timeout_s": self.connect_timeout_s,
            "read_timeout_s": self.read_timeout_s,
        }
        if any(not math.isfinite(value) or value <= 0 for value in numeric_values.values()):
            raise ValueError("WMS connect and read timeouts must be positive")
        if not math.isfinite(self.request_interval_s) or self.request_interval_s < 0:
            raise ValueError("WMS request_interval_s cannot be negative")
        if self.retry_total < 0:
            raise ValueError("WMS retry_total cannot be negative")
        if any(
            not math.isfinite(value) or value < 0
            for value in (self.retry_backoff_factor_s, self.retry_jitter_s)
        ):
            raise ValueError("WMS retry backoff and jitter cannot be negative")
        if self.max_width_px < 1 or self.max_height_px < 1:
            raise ValueError("WMS maximum dimensions must be positive")
        if not self.user_agent:
            raise ValueError("WMS user_agent cannot be blank")
        if not self.image_format:
            raise ValueError("WMS image_format cannot be blank")
        if not isinstance(self.transparent, bool):
            raise ValueError("WMS transparent must be boolean")
        self.session = session or _http_session(
            retry_total=self.retry_total,
            backoff_factor_s=self.retry_backoff_factor_s,
            backoff_jitter_s=self.retry_jitter_s,
            user_agent=self.user_agent,
        )
        with _ENDPOINT_LOCK_GUARD:
            self._request_lock = _ENDPOINT_LOCKS.setdefault(
                self.endpoint_identity, threading.Lock()
            )

    def describe(self) -> dict[str, Any]:
        """Return WMS source configuration metadata."""
        return {
            "name": self.name,
            "type": "wms",
            "service_url": redact_url(self.service_url),
            "layer": self.layer,
            "crs": self.crs.to_string(),
            "version": self.version,
            "request_interval_s": self.request_interval_s,
            "connect_timeout_s": self.connect_timeout_s,
            "read_timeout_s": self.read_timeout_s,
            "retry_total": self.retry_total,
            "retry_backoff_factor_s": self.retry_backoff_factor_s,
            "retry_jitter_s": self.retry_jitter_s,
            "max_width_px": self.max_width_px,
            "max_height_px": self.max_height_px,
            "offline": self.offline,
            "user_agent": self.user_agent,
            "cache_revision": self.cache_revision,
            "styles": self.styles,
            "image_format": self.image_format,
            "transparent": self.transparent,
        }

    def state(self, grid: RasterGrid) -> dict[str, Any]:
        """Return stable WMS configuration used for cache invalidation."""
        state: dict[str, Any] = {
            "name": self.name,
            "type": "wms",
            "service_url": redact_url(self.service_url),
            "service_identity": self.service_identity,
            "layer": self.layer,
            "crs": self.crs.to_string(),
            "version": self.version,
            "styles": self.styles,
            "image_format": self.image_format,
            "transparent": self.transparent,
        }
        if self.cache_revision:
            state["cache_revision"] = self.cache_revision
        return state

    def _request_params(self, grid: RasterGrid) -> dict[str, str]:
        """Build the canonical content-affecting WMS GetMap descriptor."""
        return {
            "SERVICE": "WMS",
            "VERSION": self.version,
            "REQUEST": "GetMap",
            "LAYERS": self.layer,
            "STYLES": self.styles,
            "CRS": self.crs.to_string(),
            "BBOX": ",".join(f"{value:.3f}" for value in grid.bounds),
            "WIDTH": str(grid.width),
            "HEIGHT": str(grid.height),
            "FORMAT": self.image_format,
            "TRANSPARENT": "TRUE" if self.transparent else "FALSE",
        }

    def _wait_for_request_slot(self) -> None:
        """Enforce a serial minimum interval between WMS request starts."""
        if self.rate_limit_path is not None:
            self.rate_limit_path.parent.mkdir(parents=True, exist_ok=True)
            with self.rate_limit_path.open("a+", encoding="utf-8") as stream:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
                stream.seek(0)
                raw_started = stream.read().strip()
                previous = float(raw_started) if raw_started else None
                now = time.time()
                if previous is not None:
                    remaining = self.request_interval_s - (now - previous)
                    if remaining > 0:
                        time.sleep(remaining)
                started = time.time()
                stream.seek(0)
                stream.truncate()
                stream.write(f"{started:.9f}\n")
                stream.flush()
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
            return
        with self._request_lock:
            now = time.monotonic()
            previous = _ENDPOINT_LAST_REQUEST.get(self.endpoint_identity)
            if previous is not None:
                remaining = self.request_interval_s - (
                    now - previous
                )
                if remaining > 0:
                    time.sleep(remaining)
            _ENDPOINT_LAST_REQUEST[self.endpoint_identity] = time.monotonic()

    def read(self, grid: RasterGrid) -> ImageryRead:
        """Request and validate one WMS GeoTIFF on the target grid."""
        if grid.crs != self.crs:
            raise ValueError(
                f"WMS source {self.name} requires {self.crs}, got {grid.crs}"
            )
        if grid.transform.b != 0 or grid.transform.d != 0:
            raise ValueError("WMS source requires a north-up target grid")
        if grid.width > self.max_width_px or grid.height > self.max_height_px:
            raise ValueError(
                f"WMS request {grid.width}x{grid.height} exceeds configured "
                f"maximum {self.max_width_px}x{self.max_height_px}"
            )
        if self.offline:
            raise RuntimeError(
                f"WMS source {self.name} is offline and the context was not cached"
            )
        params = self._request_params(grid)
        response = None
        for attempt in range(self.retry_total + 1):
            self._wait_for_request_slot()
            try:
                candidate = self.session.get(
                    self.service_url,
                    params=params,
                    timeout=(self.connect_timeout_s, self.read_timeout_s),
                )
            except requests.RequestException:
                if attempt >= self.retry_total:
                    raise
                self._wait_before_retry(attempt, None)
                continue
            status_code = int(getattr(candidate, "status_code", 200))
            if (
                status_code in {429, 500, 502, 503, 504}
                and attempt < self.retry_total
            ):
                self._wait_before_retry(attempt, candidate)
                close = getattr(candidate, "close", None)
                if callable(close):
                    close()
                continue
            response = candidate
            break
        if response is None:  # pragma: no cover - loop invariants guarantee this
            raise RuntimeError(f"WMS source {self.name} exhausted its retries")
        response.raise_for_status()
        if len(response.content) < 1024 or response.content.lstrip().startswith(b"<"):
            raise RuntimeError(
                f"WMS returned a non-raster response from {self.name}: "
                f"{response.text[:300]}"
            )
        with rasterio.io.MemoryFile(response.content) as memory_file:
            with memory_file.open() as dataset:
                if dataset.width != grid.width or dataset.height != grid.height:
                    raise ValueError(
                        f"WMS source {self.name} returned unexpected dimensions"
                    )
                if dataset.count < 3:
                    raise ValueError(
                        f"WMS source {self.name} returned fewer than three bands"
                    )
                if dataset.crs != grid.crs:
                    raise ValueError(
                        f"WMS source {self.name} returned unexpected CRS: "
                        f"{dataset.crs}"
                    )
                if not dataset.transform.almost_equals(grid.transform):
                    raise ValueError(
                        f"WMS source {self.name} returned an unexpected transform"
                    )
                data = dataset.read(indexes=(1, 2, 3))
                valid = dataset.dataset_mask() > 0
                valid &= np.all(
                    dataset.read_masks(indexes=(1, 2, 3)) > 0,
                    axis=0,
                )
                if dataset.count >= 4:
                    valid &= dataset.read(4) > 0
        contributor_index = np.full(
            (grid.height, grid.width), -1, dtype=np.int32
        )
        contributor_index[valid] = 0
        return ImageryRead(
            data=data,
            valid_mask=valid,
            contributor_index=contributor_index,
            contributors=(
                {
                    "source": self.name,
                    "type": "wms",
                    "service_url": redact_url(self.service_url),
                    "layer": self.layer,
                    "request_url": redact_url(response.url),
                },
            ),
            metadata={"request_url": redact_url(response.url)},
        )

    def _wait_before_retry(self, attempt: int, response: Any | None) -> None:
        """Apply Retry-After or configured exponential backoff."""
        retry_after = 0.0
        headers = getattr(response, "headers", {}) if response is not None else {}
        raw_retry_after = headers.get("Retry-After") if headers else None
        if raw_retry_after is not None:
            try:
                retry_after = max(0.0, float(raw_retry_after))
            except (TypeError, ValueError):
                try:
                    retry_at = parsedate_to_datetime(str(raw_retry_after))
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                    retry_after = max(
                        0.0,
                        (retry_at - datetime.now(timezone.utc)).total_seconds(),
                    )
                except (TypeError, ValueError, OverflowError):
                    retry_after = 0.0
        backoff = self.retry_backoff_factor_s * (2**attempt)
        jitter = (
            random.uniform(0, self.retry_jitter_s)
            if self.retry_jitter_s
            else 0.0
        )
        delay = max(retry_after, backoff) + jitter
        if delay > 0:
            time.sleep(delay)
