"""One HTTP round trip for the venues that speak REST without an SDK.

Standard library only. A transport takes ``(method, url, headers, body,
timeout)`` and returns ``(status, bytes)``; tests pass their own, so no test
opens a socket. Redirects are refused: a signed request is never replayed to a
host the caller did not name.
"""

from __future__ import annotations

import urllib.error
import urllib.request

from ..errors import TransportError

__all__ = ['send']


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def send(method, url, headers, body, timeout):
    """Return ``(status, body)``. A response with an error status is returned,
    not raised, so the venue can read the exchange's own error payload."""
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        try:
            payload = exc.read()
        except OSError:
            payload = b''
        return exc.code, payload
    except (urllib.error.URLError, OSError, EOFError) as exc:
        raise TransportError(
            'request to %s did not complete: %s' % (url.split('?')[0], exc),
            ambiguous=method != 'GET',
        ) from exc
