"""Source fingerprints, WFS requests and atomic spatial cache publication."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any, Mapping
import requests
from requests.adapters import HTTPAdapter
from urllib.parse import parse_qsl, urlsplit, urlunsplit
from urllib3.util.retry import Retry


def sha256_file(path: Path) -> str:
    """Calculate a file SHA-256 without loading the whole file into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _dataset_files(path: Path) -> tuple[Path, ...]:
    if path.suffix.lower() != ".shp":
        return (path,)
    supported_suffixes = {
        ".shp",
        ".shx",
        ".dbf",
        ".prj",
        ".cpg",
        ".qpj",
        ".sbn",
        ".sbx",
    }
    sidecars = {
        candidate
        for candidate in path.parent.iterdir()
        if candidate.is_file()
        and candidate.stem.casefold() == path.stem.casefold()
        and candidate.suffix.lower() in supported_suffixes
    }
    sidecars.add(path)
    return tuple(
        sorted(sidecars, key=lambda candidate: candidate.name.casefold())
    )


def _dataset_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    for asset in _dataset_files(path):
        digest.update(asset.name.encode("utf-8"))
        digest.update(bytes.fromhex(sha256_file(asset)))
    return digest.hexdigest()


def _http_session(
    *,
    retry_total: int = 3,
    backoff_factor: float = 1.0,
) -> requests.Session:
    if (
        isinstance(retry_total, bool)
        or not isinstance(retry_total, int)
        or retry_total < 0
    ):
        raise ValueError("HTTP retry_total must be a non-negative integer")
    if not math.isfinite(backoff_factor) or backoff_factor < 0:
        raise ValueError("HTTP retry backoff_factor cannot be negative")
    retry = Retry(
        total=retry_total,
        backoff_factor=backoff_factor,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
    )
    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.headers["User-Agent"] = "salabret/0.1"
    return session


def _wfs_endpoint(value: str) -> tuple[str, dict[str, str]]:
    parsed = urlsplit(value)
    controlled = {
        "service",
        "request",
        "version",
        "typenames",
        "typename",
        "outputformat",
        "srsname",
        "bbox",
    }
    preserved = {
        key: item
        for key, item in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in controlled
    }
    endpoint = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    return endpoint, preserved


def _redacted_request_descriptor(
    endpoint: str,
    params: Mapping[str, str],
) -> dict[str, object]:
    secret_fragments = ("token", "key", "secret", "password", "signature")
    return {
        "service_url": endpoint,
        "params": {
            key: (
                "<redacted>"
                if any(fragment in key.lower() for fragment in secret_fragments)
                else value
            )
            for key, value in params.items()
        },
    }


def _geojson_features(
    data: object,
    source_name: str,
) -> list[Mapping[str, Any]]:
    if not isinstance(data, Mapping):
        raise ValueError(
            f"{source_name} response is not a GeoJSON FeatureCollection"
        )
    if data.get("type") != "FeatureCollection":
        raise ValueError(
            f"{source_name} response is not a GeoJSON FeatureCollection"
        )
    features = data.get("features")
    if not isinstance(features, list) or any(
        not isinstance(feature, Mapping) for feature in features
    ):
        raise ValueError(
            f"{source_name} response is not a GeoJSON FeatureCollection"
        )
    return features


def _remove_cache_pair(cache_path: Path, descriptor_path: Path) -> None:
    cache_path.unlink(missing_ok=True)
    descriptor_path.unlink(missing_ok=True)


def _publish_cache_pair(
    cache_path: Path,
    cache_content: bytes,
    descriptor_path: Path,
    descriptor_content: bytes,
) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_cache = cache_path.with_name(f"{cache_path.name}.part")
    temporary_descriptor = descriptor_path.with_name(
        f"{descriptor_path.name}.part"
    )
    try:
        temporary_cache.write_bytes(cache_content)
        temporary_descriptor.write_bytes(descriptor_content)
        temporary_cache.replace(cache_path)
        temporary_descriptor.replace(descriptor_path)
    finally:
        temporary_cache.unlink(missing_ok=True)
        temporary_descriptor.unlink(missing_ok=True)
