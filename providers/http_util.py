"""Shared resilient HTTP helper for ALL external network calls in CreatorGap AI.

Why this exists: on real machines (especially Windows, with antivirus / proxies /
flaky Wi-Fi) a remote server or an intermediary can drop a connection mid-request.
Python surfaces that as ``http.client.RemoteDisconnected`` ("Remote end closed
connection without response"), which ``requests`` wraps in
``requests.exceptions.ConnectionError``. An unhandled one used to crash the app /
kill a research run with a raw traceback.

This module gives every provider:
  * a ``requests.Session`` with a urllib3 ``Retry`` adapter
    (total=3, backoff_factor=1, retries on 429/500/502/503/504),
  * sensible timeouts (connect 10s, read 30s by default; callers may override),
  * a normal browser-like User-Agent,
  * and — most importantly — conversion of every connection-level failure
    (RemoteDisconnected, ConnectionResetError, timeouts, SSL errors, generic
    requests ConnectionError) into :class:`FriendlyNetworkError`, whose message
    is safe and clear for a non-technical user. Tracebacks are logged
    server-side only, never shown in the UI.
"""
import http.client
import logging
import re
import socket
import ssl
import time

import requests
import urllib3.exceptions
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger("creatorgap.http")

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 CreatorGapAI/1.2")

CONNECT_TIMEOUT = 10
READ_TIMEOUT = 30
DEFAULT_TIMEOUT = (CONNECT_TIMEOUT, READ_TIMEOUT)

# Exception types that all mean "the connection died / never completed".
# requests' ConnectionError already wraps http.client.RemoteDisconnected and
# ConnectionResetError, but we list them explicitly so a raw one raised by any
# underlying library (e.g. pytrends' internals) is recognised too.
CONNECTION_EXCEPTIONS = (
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    http.client.RemoteDisconnected,
    ConnectionResetError,
    ConnectionError,
    ssl.SSLError,
    BrokenPipeError,
)


def friendly_message(service="the remote server"):
    """The single user-facing message for an interrupted connection."""
    return (f"Connection to {service} was interrupted (the remote server closed the "
            f"connection). Your work so far is saved — please check your internet "
            f"connection and try again.")


def dns_message(service="the remote server"):
    """User-facing message for a DNS failure — the user's computer could not
    even find the server's address (e.g. Windows Errno 11001 'getaddrinfo
    failed' for www.googleapis.com). This is a local internet/DNS problem,
    not an app or API problem, so the message says exactly that and gives
    concrete steps."""
    host = " for www.googleapis.com" if ("google" in service.lower() or "youtube" in service.lower()) else ""
    return (f"Your computer could not reach {service} (DNS lookup failed{host} — your "
            f"computer could not find the server's internet address). This is an "
            f"internet connection problem on your computer/network, not a problem "
            f"with your API key. Check your Wi-Fi/internet connection, turn off any "
            f"VPN, or restart your router, then press Retry Research.")


# ---------------------------------------------------------------------------
# Sanitization — an API key must NEVER reach the screen.
# Raw transport exceptions embed the full request URL, which for some APIs
# contains "?key=AIza..." — rendering str(exception) once leaked a real key
# into the progress page. Every user-facing string passes through sanitize():
# URLs are removed wholesale and any key/token-shaped value is redacted.
# ---------------------------------------------------------------------------
_URL_RE = re.compile(r"https?://\S+")
_SECRET_RES = [
    (re.compile(r"AIza[0-9A-Za-z_\-]{10,}"), "[redacted]"),                       # Google API key shape
    (re.compile(r"\bEAA[A-Za-z0-9]{10,}"), "[redacted]"),                          # Facebook access token shape (EAA...)
    (re.compile(r"(?i)\b(key|api_key|apikey|access_token|token|secret|password)\s*=\s*[^\s&\"']+"), r"\1=[redacted]"),
    (re.compile(r"(?i)Bearer\s+[A-Za-z0-9._\-]+"), "Bearer [redacted]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{10,}"), "[redacted]"),                      # OpenAI-style key shape
]


def sanitize(text):
    """Make an arbitrary string safe to show the user: strip URLs entirely
    (they can contain keys in the query string) and redact key/token values."""
    if text is None:
        return ""
    t = _URL_RE.sub("[link removed]", str(text))
    for rx, rep in _SECRET_RES:
        t = rx.sub(rep, t)
    return t


_DNS_MARKERS = ("nameresolutionerror", "failed to resolve", "getaddrinfo failed",
                "name or service not known", "temporary failure in name resolution",
                "nodename nor servname", "errno 11001", "errno -2", "errno -3",
                "failed to establish a new connection")


def is_dns_failure(exc):
    """True if exc is (or wraps, at any depth) a DNS resolution failure:
    socket.gaierror, urllib3 NameResolutionError / NewConnectionError caused
    by one, or a requests ConnectionError whose text shows it."""
    seen = 0
    cur = exc
    while cur is not None and seen < 8:
        if isinstance(cur, (socket.gaierror, urllib3.exceptions.NameResolutionError)):
            return True
        if isinstance(cur, urllib3.exceptions.NewConnectionError) and \
                any(m in str(cur).lower() for m in _DNS_MARKERS):
            return True
        if any(m in str(cur).lower() for m in _DNS_MARKERS):
            return True
        cur = getattr(cur, "__cause__", None) or getattr(cur, "__context__", None)
        seen += 1
    return False


class FriendlyNetworkError(Exception):
    """A connection failure with a user-safe message. ``original`` keeps the
    real exception for server-side logging; str(error) is UI-safe.
    ``kind`` is "connection" (dropped/interrupted) or "dns" (name resolution
    failed on the user's own network) — the two get different messages."""

    def __init__(self, service="the remote server", original=None, kind=None):
        self.service = service
        self.original = original
        self.kind = kind or ("dns" if (original is not None and is_dns_failure(original)) else "connection")
        super().__init__(dns_message(service) if self.kind == "dns" else friendly_message(service))


def is_connection_failure(exc):
    """True if exc is (or wraps) a dropped/interrupted connection."""
    if isinstance(exc, FriendlyNetworkError):
        return True
    if isinstance(exc, CONNECTION_EXCEPTIONS):
        return True
    # requests sometimes nests the cause; check the chain one level deep.
    cause = getattr(exc, "__cause__", None) or getattr(exc, "__context__", None)
    return cause is not None and isinstance(cause, CONNECTION_EXCEPTIONS + (FriendlyNetworkError,))


def make_session():
    session = requests.Session()
    retry = Retry(
        total=3, connect=3, read=3, status=3,
        backoff_factor=1,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET", "POST", "HEAD"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": USER_AGENT})
    return session


# One shared session for the whole app (thread-safe for requests use).
SESSION = make_session()


# Extra application-level retries for DNS-class failures only. Transient DNS
# hiccups are common on home networks; combined with the urllib3 adapter's own
# connect retries (3 attempts, backoff 1) the total retry window is roughly
# 20–30 seconds before the user is told. _sleep is module-level so tests can
# patch it out.
DNS_RETRY_DELAYS = (2, 4)
_sleep = time.sleep


def request(method, url, *, service="the remote server", timeout=DEFAULT_TIMEOUT,
            session=None, **kwargs):
    """Perform an HTTP request; connection failures become FriendlyNetworkError
    (kind="dns" with the DNS-specific message for name-resolution failures,
    which are retried a few extra times first). HTTP error statuses are NOT
    converted — the response is returned and the caller decides.
    Log lines are sanitized: a raw transport exception embeds the request URL,
    which can contain an API key — that must never be printed anywhere."""
    sess = session or SESSION
    dns_attempt = 0
    while True:
        try:
            return sess.request(method, url, timeout=timeout, **kwargs)
        except CONNECTION_EXCEPTIONS as e:
            if is_dns_failure(e) and dns_attempt < len(DNS_RETRY_DELAYS):
                log.warning("DNS lookup for %s failed — retrying in %ss (attempt %s)",
                            service, DNS_RETRY_DELAYS[dns_attempt], dns_attempt + 1)
                _sleep(DNS_RETRY_DELAYS[dns_attempt])
                dns_attempt += 1
                continue
            log.warning("Connection to %s interrupted (%s: %s)", service, type(e).__name__, sanitize(e))
            raise FriendlyNetworkError(service, e) from e
        except requests.exceptions.RequestException as e:
            # Any other transport-level failure (invalid URL, too many
            # redirects...) — still never leak a raw error to the UI.
            if is_dns_failure(e) and dns_attempt < len(DNS_RETRY_DELAYS):
                log.warning("DNS lookup for %s failed — retrying in %ss (attempt %s)",
                            service, DNS_RETRY_DELAYS[dns_attempt], dns_attempt + 1)
                _sleep(DNS_RETRY_DELAYS[dns_attempt])
                dns_attempt += 1
                continue
            log.warning("HTTP request to %s failed (%s: %s)", service, type(e).__name__, sanitize(e))
            raise FriendlyNetworkError(service, e) from e


def get(url, **kwargs):
    return request("GET", url, **kwargs)


def post(url, **kwargs):
    return request("POST", url, **kwargs)
