"""MCP server over stdio (#2): lets Claude search the knowledge repository and add researched facts to it.

    python3 mcp_server.py            (register it with Claude as a stdio server; see docs/mcp.md)

This is the only module of the feature that reads or writes: it reads one line from the input stream, hands it
to `mcp.handle_line` (the use case, which is pure text in, text out) and writes the reply. Diagnostics go to the
error stream, never the output stream, which belongs to the protocol. Newline-delimited JSON-RPC, as the MCP
stdio transport specifies.

The HTTP transport is a loopback-only stateless MCP endpoint protected by Cloudflare Access managed OAuth.
Every tool has a CLI twin (PARITY_ACTIONS).
"""

__arbor__ = {"ring": "serving"}

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import sys
import uuid

import jwt

from knowledge.app import container
from knowledge.app import mcp
from knowledge.mcp.mcp_rules import PARITY_ACTIONS, TOOL_NAMES  # noqa: F401  (the actions this layer exposes; tests/test_cli_parity.py)


def serve(app, reader, writer, session_id, errors):
    """Answer every line of `reader` on `writer` until it ends. A line that cannot be read or answered is
    reported on `errors` and skipped: the loop never ends because of one message."""
    handler = mcp.compose(app.mcp_capture, app.mcp_lookup, session_id, app.mcp_source_pages).handle_line
    for line in reader:
        try:
            reply = handler(line)
            if reply is not None:
                writer.write(reply + "\n")
                writer.flush()
        except Exception as e:    # the use case never raises; this is the stream failing (closed pipe, bad bytes)
            print(f"mcp_server: {type(e).__name__}: {e}", file=errors, flush=True)
            if isinstance(e, BrokenPipeError):
                return


MAX_REQUEST_BYTES = 256 * 1024


class AccessAssertion:
    """Validate the application-specific assertion issued by Cloudflare Access."""

    def __init__(self, issuer, audience):
        if not re.fullmatch(r"https://[a-z0-9-]+\.cloudflareaccess\.com", issuer):
            raise ValueError("Access issuer must be an HTTPS Cloudflare Access team URL")
        if not re.fullmatch(r"[a-f0-9]{64}", audience):
            raise ValueError("Access audience must be the application's AUD tag")
        self.issuer = issuer
        self.audience = audience
        self.keys = jwt.PyJWKClient(f"{issuer}/cdn-cgi/access/certs", timeout=5)

    def valid(self, assertion):
        if not assertion or len(assertion) > 16384:
            return False
        try:
            key = self.keys.get_signing_key_from_jwt(assertion)
            jwt.decode(assertion, key.key, algorithms=["RS256"], audience=self.audience,
                       issuer=self.issuer, options={"require": ["exp", "iss", "aud", "sub"]})
        except (jwt.PyJWTError, OSError, ValueError):
            return False
        return True


def http_server(app, assertion_validator, port=8790):
    """Serve the same tools via stateless Streamable HTTP, behind an HTTPS reverse proxy."""

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(30)

        def log_message(self, format, *args):
            # Never log request paths, headers or bodies containing personal data.
            return

        def reply(self, status, body=b"", headers=()):
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for key, value in headers:
                self.send_header(key, value)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def authorized(self):
            if self.path != "/mcp":
                self.reply(404)
                return False
            if self.headers.get("Origin") is not None:
                self.reply(403)
                return False
            if not assertion_validator.valid(self.headers.get("Cf-Access-Jwt-Assertion")):
                self.reply(401)
                return False
            return True

        def do_POST(self):
            if not self.authorized():
                return
            if self.headers.get_content_type() != "application/json":
                self.reply(415)
                return
            try:
                size = int(self.headers.get("Content-Length", ""))
            except ValueError:
                self.reply(411)
                return
            if not 0 < size <= MAX_REQUEST_BYTES:
                self.reply(413)
                return
            try:
                line = self.rfile.read(size).decode("utf-8")
            except (UnicodeError, OSError):
                self.reply(400)
                return
            handler = mcp.compose(app.mcp_capture, app.mcp_lookup, f"mcp-http-{uuid.uuid4().hex[:12]}",
                                  app.mcp_source_pages).handle_line
            reply = handler(line)
            if reply is None:
                self.reply(202)
            else:
                self.reply(200, reply.encode("utf-8"), (("Content-Type", "application/json"),))

        def do_GET(self):
            if self.authorized():
                self.reply(405, headers=(("Allow", "POST"),))

        do_DELETE = do_GET

    # Initialize the adapters before accepting concurrent requests.
    app.mcp_capture, app.mcp_lookup, app.mcp_source_pages
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description="Knowledge MCP server")
    transport = parser.add_mutually_exclusive_group()
    transport.add_argument("--http", action="store_true", help="serve loopback Streamable HTTP")
    transport.add_argument("--call", choices=TOOL_NAMES, help="call one tool locally with JSON arguments on stdin")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--access-issuer", help="Cloudflare Access team HTTPS URL")
    parser.add_argument("--access-audience", help="Cloudflare Access application AUD tag")
    args = parser.parse_args()
    app = container.Container()
    if args.call:
        try:
            arguments = json.load(sys.stdin.buffer)
        except ValueError:
            parser.error("--call expects a JSON object on stdin")
        if not isinstance(arguments, dict):
            parser.error("--call expects a JSON object on stdin")
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": args.call, "arguments": arguments}}
        try:
            app.check_local_mcp_storage()
            handler = mcp.compose(app.mcp_capture, app.mcp_lookup, f"mcp-local-{uuid.uuid4().hex[:12]}",
                                  app.mcp_source_pages).handle_line
            response = json.loads(handler(json.dumps(request)))
        except Exception as e:
            response = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32603, "message": str(e)}}
        print(json.dumps(response, ensure_ascii=True))
        return 1 if response.get("error") or response.get("result", {}).get("isError") else 0
    if not args.http:
        serve(app, sys.stdin, sys.stdout, f"mcp-{uuid.uuid4().hex[:12]}", sys.stderr)
        return
    if not args.access_issuer or not args.access_audience:
        parser.error("--http requires --access-issuer and --access-audience")
    with http_server(app, AccessAssertion(args.access_issuer, args.access_audience), args.port) as server:
        server.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
