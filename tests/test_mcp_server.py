"""The stdio shell (`mcp_server`) end to end: a real subprocess, a real throwaway private git repo, real lines on stdin.

The core never reads or writes; this proves the one module that does keeps the protocol's output stream clean
(only JSON replies) and that a fact added through it lands pending, private, with mcp provenance, and committed.
"""
from datetime import datetime, timedelta, timezone
import io
import json
import os
import subprocess
import sys
from threading import Thread
from types import SimpleNamespace
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from knowledge.app import mcp, mcp_server  # noqa: E402
from test_private_git import GitEnv  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FACT = {"statement": "Creatine monohydrate is 5 g a day.", "subject": "supplements", "trust_level": "medium",
        "recheck_by": "2027-01-01", "source_quote": "5 g daily is the standard dose"}


def lines(*messages):
    return "".join(json.dumps(m) + "\n" for m in messages)


def run_server(env, text):
    return subprocess.run([sys.executable, os.path.join(REPO, "mcp_server.py")], input=text, capture_output=True,
                          text=True, env=env.env, cwd=REPO, timeout=60)


def test_a_session_over_real_stdio_adds_a_pending_private_committed_fact(tmp_path):
    g = GitEnv(tmp_path)
    r = run_server(g, lines(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "add_fact", "arguments": FACT}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "search_facts", "arguments": {"terms": "creatine"}}},
    ))
    assert r.returncode == 0, r.stderr
    replies = [json.loads(line) for line in r.stdout.splitlines()]     # every stdout line is a JSON reply, nothing else
    assert [x["id"] for x in replies] == [1, 2, 3]                     # the notification got none
    assert replies[1]["result"]["isError"] is False, replies[1]
    assert replies[2]["result"]["isError"] is True and "build" in replies[2]["result"]["content"][0]["text"]  # no db yet
    (entry,) = json.load(open(g.facts))
    assert (entry["captured_via"], entry["status"], entry["visibility"]) == ("mcp", "pending", "private")
    assert entry["session_id"].startswith("mcp-") and entry["source_quote"] == FACT["source_quote"]
    assert g.status() == "" and g.log()[0] == "add-fact: supplements (medium)"


def test_local_one_shot_calls_use_the_same_review_and_mode_rules(tmp_path):
    g = GitEnv(tmp_path)
    command = [sys.executable, os.path.join(REPO, "mcp_server.py"), "--call", "add_fact"]
    refused = subprocess.run(command, input=json.dumps(FACT), capture_output=True, text=True,
                             env={**g.env, "KNOWLEDGE_MCP_MODE": "off"}, cwd=REPO, timeout=60)
    assert refused.returncode == 1 and json.loads(refused.stdout)["result"]["isError"] is True
    assert not os.path.exists(g.facts)
    accepted = subprocess.run(command, input=json.dumps(FACT), capture_output=True, text=True,
                              env=g.env, cwd=REPO, timeout=60)
    assert accepted.returncode == 0 and json.loads(accepted.stdout)["result"]["isError"] is False
    with open(g.facts, encoding="utf-8") as file:
        entry, = json.load(file)
    assert entry["status"] == "pending" and entry["visibility"] == "private"
    assert entry["captured_via"] == "mcp" and entry["session_id"].startswith("mcp-local-")
    assert g.status() == ""


def test_local_one_shot_refuses_a_cutover_marker_without_its_live_database(tmp_path):
    g = GitEnv(tmp_path)
    with open(os.path.join(g.data_dir, "source_of_truth.json"), "w", encoding="utf-8") as file:
        file.write("{}")
    r = subprocess.run([sys.executable, os.path.join(REPO, "mcp_server.py"), "--call", "add_fact"],
                       input=json.dumps(FACT), capture_output=True, text=True, env=g.env, cwd=REPO, timeout=60)
    assert r.returncode == 1
    reply = json.loads(r.stdout)
    assert (reply["jsonrpc"], reply["id"]) == ("2.0", 1)
    assert reply["result"]["isError"] is True and "source of truth" in reply["result"]["content"][0]["text"]
    assert not os.path.exists(g.facts)


def test_a_dirty_private_repo_is_refused_through_the_server_and_nothing_is_written(tmp_path):
    g = GitEnv(tmp_path)
    with open(os.path.join(g.data_dir, "other.json"), "w") as f:
        f.write('["edited"]\n')
    head = g.head()
    r = run_server(g, lines({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "add_fact", "arguments": FACT}}))
    (reply,) = [json.loads(line) for line in r.stdout.splitlines()]
    assert reply["result"]["isError"] is True and "Refused" in reply["result"]["content"][0]["text"]
    assert not os.path.exists(g.facts) and g.head() == head


def test_garbage_and_blank_lines_do_not_end_the_session(tmp_path):
    g = GitEnv(tmp_path)
    r = run_server(g, "\n{nope\n\x00\n" + lines({"jsonrpc": "2.0", "id": 9, "method": "ping"}))
    replies = [json.loads(line) for line in r.stdout.splitlines()]
    assert replies[-1] == {"jsonrpc": "2.0", "id": 9, "result": {}}
    assert all("error" in x for x in replies[:-1])


def test_serve_keeps_going_after_the_output_stream_raises_once_and_stops_on_a_closed_pipe():
    class Boom(io.StringIO):
        def __init__(self, exc):
            super().__init__()
            self.exc, self.calls = exc, 0

        def write(self, s):
            self.calls += 1
            raise self.exc

    import appctx
    app = appctx.app()
    err = io.StringIO()
    w = Boom(ValueError("bad bytes"))
    mcp_server.serve(app, io.StringIO(lines({"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "id": 2, "method": "ping"})), w, "s", err)
    assert w.calls == 2 and "bad bytes" in err.getvalue()
    w = Boom(BrokenPipeError())
    mcp_server.serve(app, io.StringIO(lines({"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "id": 2, "method": "ping"})), w, "s", err)
    assert w.calls == 1


ISSUER, AUDIENCE = "https://test.cloudflareaccess.com", "a" * 64


class Keys:
    """A key client that returns `key`, or raises `error`, and records what it was asked."""

    def __init__(self, key=None, error=None):
        self.key, self.error, self.built, self.asked = key, error, [], []

    def __call__(self, url, timeout):
        self.built.append((url, timeout))
        return self

    def get_signing_key_from_jwt(self, assertion):
        self.asked.append(assertion)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(key=self.key)


def signed(key, **changes):
    claims = {"iss": ISSUER, "aud": [AUDIENCE], "sub": "user", "exp": datetime.now(timezone.utc) + timedelta(minutes=5)}
    claims.update(changes)
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm="RS256")


@pytest.fixture(scope="module")
def private_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def test_the_access_check_fetches_keys_from_the_team_url_and_requires_every_claim(private_key):
    keys = Keys(private_key.public_key())
    check = mcp.access_assertion(ISSUER, AUDIENCE, keys)
    assert keys.built == [(f"{ISSUER}/cdn-cgi/access/certs", 5)]
    assert check.valid(signed(private_key))
    for missing in ("iss", "aud", "sub", "exp"):
        assert not check.valid(signed(private_key, **{missing: None})), missing


@pytest.mark.parametrize("assertion", [None, "", "x" * 16385], ids=["missing", "blank", "oversized"])
def test_a_missing_blank_or_oversized_assertion_is_refused_without_asking_for_a_key(assertion):
    keys = Keys()
    assert not mcp.access_assertion(ISSUER, AUDIENCE, keys).valid(assertion)
    assert keys.asked == []


@pytest.mark.parametrize("assertion", [" ", "garbage", "a.b.c", "\x00"])
def test_a_garbage_assertion_is_refused_by_the_real_key_client_without_a_fetch(assertion):
    assert not mcp.access_assertion(ISSUER, AUDIENCE, jwt.PyJWKClient).valid(assertion)


@pytest.mark.parametrize("error", [jwt.PyJWKClientConnectionError("down"), jwt.PyJWKClientError("no key"),
                                   OSError("network"), ValueError("not json")])
def test_a_failed_key_fetch_refuses_the_request_and_the_next_one_tries_again(private_key, error):
    keys = Keys(private_key.public_key(), error)
    check = mcp.access_assertion(ISSUER, AUDIENCE, keys)
    token = signed(private_key)
    assert not check.valid(token) and not check.valid(token)
    keys.error = None
    assert check.valid(token)


@pytest.mark.parametrize("issuer,audience", [("", AUDIENCE), ("http://test.cloudflareaccess.com", AUDIENCE),
                                             (ISSUER + "/", AUDIENCE), ("https://evil.example", AUDIENCE),
                                             (ISSUER, ""), (ISSUER, "a" * 63)])
def test_a_bad_issuer_or_audience_is_refused_before_a_key_client_is_built(issuer, audience):
    keys = Keys()
    with pytest.raises(ValueError):
        mcp.access_assertion(issuer, audience, keys)
    assert keys.built == []


def test_every_http_request_in_one_server_run_records_under_one_session_id():
    class Recorder:
        def __init__(self):
            self.sessions = []

        def record_fact(self, fact, data_path=None, db_path=None, allow_dirty=False):
            self.sessions.append(fact.session_id)
            raise ValueError("recorded")

    recorder = Recorder()
    app = SimpleNamespace(mcp_capture=recorder, mcp_source_pages=SimpleNamespace(read=lambda url: ""),
                          mcp_lookup=SimpleNamespace(search_facts=lambda terms, **filters: [],
                                                     list_subjects=lambda include_pending=False: []))
    check = SimpleNamespace(valid=lambda assertion: True)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "add_fact", "arguments": FACT}}).encode()
    for _ in range(2):
        with mcp_server.http_server(app, check, port=0) as server:
            assert server.server_address[0] == "127.0.0.1"
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/mcp"
                for _ in range(2):
                    with urlopen(Request(url, body, {"Content-Type": "application/json"}), timeout=5) as response:
                        assert response.status == 200
            finally:
                server.shutdown()
                worker.join()
    first, again, second, second_again = recorder.sessions
    assert first == again and second == second_again and first != second
    assert first.startswith("mcp-http-")
