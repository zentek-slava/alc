"""Adapters to external systems."""

from __future__ import annotations

from urllib.parse import urlsplit

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def url_problem(url: str | None) -> str | None:
    """Why a configured service URL cannot be used, or None (checklist B6).

    Remote calls go over TLS only; plain http is accepted for a service on this host
    (local development), nothing else.
    """
    if not url:
        return "not configured"
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return None
    if parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS:
        return None
    return "URL must use https"
