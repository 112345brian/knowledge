"""Reads the web page a fact cites, so its quote can be checked (`sources_port.SourcePages`).

Infrastructure ring (tach layer `infrastructure`). The link comes from an assistant that reads untrusted pages, so only
https on a public address is fetched, redirects included, with a size and a time limit. Every way it can go wrong is
`SourceUnreadable`: the caller then leaves the fact for a person. A site that refuses programs is not worked around.
"""

__arbor__ = {"ring": "infrastructure"}

import ipaddress
import socket
import time
import urllib.parse
import urllib.request

from knowledge.privacy import modes
from knowledge.sources import quote_check_rules
from knowledge.sources.sources_port import SourceUnreadable

MAX_BYTES = 8_000_000
SECONDS = 20
READABLE = ("text/html", "application/xhtml+xml", "text/plain", "text/xml", "application/xml")
USER_AGENT = "knowledge-quote-check/1.0"


def _addresses(host):
    return [info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]


def _check_link(url, resolve):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.port not in (None, 443):
        raise SourceUnreadable("only a plain https link can be checked")
    if not all(ipaddress.ip_address(ip.split("%")[0]).is_global for ip in resolve(parts.hostname)):
        raise SourceUnreadable("the link does not lead to a public website")


class CheckedRedirects(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to a link that would have been accepted in the first place."""

    def __init__(self, resolve):
        self._resolve = resolve

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """The request for `newurl`, or `SourceUnreadable`."""
        _check_link(newurl, self._resolve)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url, timeout):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.build_opener(CheckedRedirects(_addresses)).open(request, timeout=timeout)


class SourcePages:
    """`sources_port.SourcePages` over https, refused while the mode is `off`."""

    def __init__(self, session, open_url=_open, resolve=_addresses):
        self._session = session
        self._open = open_url
        self._resolve = resolve

    def read(self, url):
        """The readable text at `url`; `SourceUnreadable` when it cannot be read, `modes.ModeOff` when the mode is off."""
        modes.readable(self._session, "checking a source")
        try:
            address = quote_check_rules.fetch_address(url)
            _check_link(address, self._resolve)
            return self._fetch(address)
        except SourceUnreadable:
            raise
        except (OSError, ValueError) as e:   # refused, unreachable, too slow, or a malformed link
            raise SourceUnreadable(f"the source could not be read ({type(e).__name__}: {e})") from e

    def _fetch(self, address):
        deadline = time.monotonic() + SECONDS
        response = self._open(address, SECONDS)
        try:
            if response.status != 200:
                raise SourceUnreadable(f"the source answered with status {response.status}")
            kind, _, rest = (response.headers.get("Content-Type") or "").partition(";")
            kind = kind.strip().lower()
            if kind not in READABLE:
                raise SourceUnreadable(f"the source is not a readable page ({kind or 'unknown type'})")
            body = b""
            while chunk := response.read(65536):
                body += chunk
                if len(body) > MAX_BYTES or time.monotonic() > deadline:
                    raise SourceUnreadable("the source is too large or too slow")
        finally:
            response.close()
        charset = rest.partition("charset=")[2].split(";")[0].strip(" \"'") or "utf-8"
        try:
            text = body.decode(charset, "replace")
        except LookupError:
            text = body.decode("utf-8", "replace")
        return quote_check_rules.page_text(text, kind)
