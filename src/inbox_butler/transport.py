"""The one place that talks HTTP. Every caller passes a transport, so tests run without network.

A transport is a callable ``(method, url, headers, body=None, timeout=60) -> Response``. It returns HTTP error
statuses as responses (it does not raise on 4xx/5xx) and raises :class:`~inbox_butler.errors.InboxButlerError`
only when no response came back.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .errors import InboxButlerError


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict = field(default_factory=dict)
    body: bytes = field(default=b"", repr=False)  # may hold a token (token endpoint): never shown


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: a request goes where it was checked, nowhere else."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def urllib_transport(method: str, url: str, headers: dict, body: bytes | None = None, timeout: float = 60) -> Response:
    if not url.startswith("https://"):
        raise InboxButlerError("only HTTPS requests are sent")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return Response(resp.status, dict(resp.headers.items()), resp.read())
    except urllib.error.HTTPError as e:
        return Response(e.code, dict(e.headers.items()) if e.headers else {}, e.read() or b"")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        host = urllib.request.urlparse(url).hostname
        raise InboxButlerError(f"network error talking to {host}: {getattr(e, 'reason', e)}") from None
