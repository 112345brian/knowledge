"""Validate the application-specific assertion issued by Cloudflare Access, for the MCP server's HTTP transport.

Infrastructure ring (tach layer `infrastructure`): it may fetch the team's signing keys over https.
Every failure, a bad token or signing keys that cannot be fetched, is a refusal. The key client is handed in
(`jwt.PyJWKClient` in the running server), so nothing here needs patching to be tested."""

__arbor__ = {"ring": "infrastructure"}

import re

import jwt


class AccessAssertion:
    """The check for one Access application: its team URL and AUD tag."""

    def __init__(self, issuer, audience, key_client):
        """`key_client(url, timeout=...)` builds the source of signing keys; it is only called for a valid issuer."""
        if not re.fullmatch(r"https://[a-z0-9-]+\.cloudflareaccess\.com", issuer):
            raise ValueError("Access issuer must be an HTTPS Cloudflare Access team URL")
        if not re.fullmatch(r"[a-f0-9]{64}", audience):
            raise ValueError("Access audience must be the application's AUD tag")
        self.issuer = issuer
        self.audience = audience
        self.keys = key_client(f"{issuer}/cdn-cgi/access/certs", timeout=5)

    def valid(self, assertion):
        """True only for a current RS256 assertion signed by the team for this application."""
        if not assertion or len(assertion) > 16384:
            return False
        try:
            key = self.keys.get_signing_key_from_jwt(assertion)
            jwt.decode(assertion, key.key, algorithms=["RS256"], audience=self.audience,
                       issuer=self.issuer, options={"require": ["exp", "iss", "aud", "sub"]})
        except (jwt.PyJWTError, OSError, ValueError):
            return False
        return True
