"""Official AI APIs via the shared resilient HTTP helper (providers/http_util):
OpenAI, Anthropic, Google Gemini. API billing is separate from consumer
subscriptions.

Network rule: a dropped connection (RemoteDisconnected / ConnectionError /
timeout) is converted by http_util into FriendlyNetworkError with a clear,
user-safe message. test_key() returns it as a normal (False, message) result —
the UI shows "Connection Error", never a 500 page or raw traceback."""
import logging

from providers import http_util
from providers.http_util import FriendlyNetworkError

log = logging.getLogger("creatorgap.ai")

MODELS = {
    "openai": ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini"],
    "anthropic": ["claude-sonnet-4-5", "claude-haiku-4-5", "claude-opus-4-5"],
    "gemini": ["gemini-2.0-flash", "gemini-1.5-flash", "gemini-1.5-pro"],
}
NAMES = {"openai": "ChatGPT (OpenAI)", "anthropic": "Claude (Anthropic)", "gemini": "Gemini (Google)"}
SERVICE_NAMES = {"openai": "OpenAI (ChatGPT)", "anthropic": "Anthropic (Claude)", "gemini": "Google Gemini"}

TEST_TIMEOUT = (http_util.CONNECT_TIMEOUT, 20)
CHAT_TIMEOUT = (http_util.CONNECT_TIMEOUT, 90)

def test_key(provider, key):
    service = SERVICE_NAMES.get(provider, provider)
    try:
        if provider == "openai":
            r = http_util.get("https://api.openai.com/v1/models", headers={"Authorization": f"Bearer {key}"}, timeout=TEST_TIMEOUT, service=service)
        elif provider == "anthropic":
            r = http_util.post("https://api.anthropic.com/v1/messages", headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                              json={"model": MODELS["anthropic"][1], "max_tokens": 1, "messages": [{"role": "user", "content": "hi"}]}, timeout=TEST_TIMEOUT, service=service)
        else:
            r = http_util.get(f"https://generativelanguage.googleapis.com/v1beta/models?key={key}", timeout=TEST_TIMEOUT, service=service)
        if r.status_code in (200,):
            return True, "Connected"
        if provider == "anthropic" and r.status_code in (200, 400):
            return True, "Connected"
        return False, f"HTTP {r.status_code}: {http_util.sanitize(r.text[:200])}"
    except FriendlyNetworkError as e:
        # RemoteDisconnected etc. — friendly connection-error result, not a crash.
        return False, str(e)
    except Exception as e:
        log.warning("AI test_key(%s) failed (%s: %s)", provider, type(e).__name__, http_util.sanitize(e))
        return False, http_util.sanitize(str(e)[:200])

class AIProviderError(Exception):
    """An AI provider failure with a user-safe, sanitized message. Used instead
    of requests' raise_for_status(): an HTTPError's text embeds the full
    request URL — and Gemini's URL contains ?key=... — so the raw exception
    must never reach the UI."""

    def __init__(self, service, status, body=""):
        super().__init__(f"{service} returned an error (HTTP {status}). {http_util.sanitize(body[:200])}".strip())
        self.status = status


def _check(r, service):
    if r.status_code >= 400:
        raise AIProviderError(service, r.status_code, r.text or "")
    return r


def chat(provider, key, model, history):
    """history: list of {role, content}. Returns assistant text.
    Raises FriendlyNetworkError on a dropped connection (caller shows it as a
    friendly Connection Error); raises AIProviderError (sanitized) on an HTTP
    error status."""
    service = SERVICE_NAMES.get(provider, provider)
    if provider == "openai":
        r = http_util.post("https://api.openai.com/v1/chat/completions",
                          headers={"Authorization": f"Bearer {key}", "content-type": "application/json"},
                          json={"model": model, "messages": history}, timeout=CHAT_TIMEOUT, service=service)
        _check(r, service)
        return r.json()["choices"][0]["message"]["content"]
    if provider == "anthropic":
        msgs = [m for m in history if m["role"] != "system"]
        payload = {"model": model, "max_tokens": 2048, "messages": msgs}
        sysmsg = [m["content"] for m in history if m["role"] == "system"]
        if sysmsg: payload["system"] = sysmsg[0]
        r = http_util.post("https://api.anthropic.com/v1/messages",
                          headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                          json=payload, timeout=CHAT_TIMEOUT, service=service)
        _check(r, service)
        return "".join(b.get("text", "") for b in r.json().get("content", []))
    # gemini
    contents = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                for m in history if m["role"] != "system"]
    r = http_util.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}",
                      json={"contents": contents}, timeout=CHAT_TIMEOUT, service=service)
    _check(r, service)
    data = r.json()
    return data["candidates"][0]["content"]["parts"][0]["text"]
