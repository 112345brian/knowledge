"""Auto-approval of a researched fact: only a quote found word for word in its source lets a fact skip review.

Every way the check can fail (blocked page, changed quote, private or personal fact, no link) must leave the fact
pending, and must say so in the reply.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from knowledge.sources import sources_port  # noqa: E402
from knowledge.privacy import modes  # noqa: E402
from knowledge.facts import new_fact  # noqa: E402
from knowledge.sources import quote_check_rules as q  # noqa: E402
from knowledge.sources import source_page_store  # noqa: E402
from appctx import app  # noqa: E402
from test_mcp_service import GOOD, FakeCapture, deps, tool  # noqa: E402

QUOTE = "20 g of whey protein consumed every 3 h was superior"
URL = "https://example.org/paper"
READY = {**GOOD, "source_quote": QUOTE, "source_url": URL, "visibility": "normal", "is_personal": False}


# ------------------------------------------------------------------ the match itself

@pytest.mark.parametrize("text", [
    f"In conclusion, {QUOTE} to either.", QUOTE,
    "20 g of whey\n   protein consumed\u00a0every 3 h was superior",
])
def test_a_verbatim_quote_is_found_whatever_the_line_breaks(text):
    assert q.quote_problem(QUOTE, text) is None


@pytest.mark.parametrize("quote,text", [
    (QUOTE, "20 g of whey protein consumed every 3 h was inferior"),
    (QUOTE, f"1{QUOTE}"),                                    # 120 g
    (QUOTE, f"1.{QUOTE}"),                                   # 1.20 g
    (QUOTE, f"-{QUOTE}"),
    (QUOTE, f"{QUOTE}ity"),
    ("lean mass gains were 1.4 vs 1", "lean mass gains were 1.4 vs 1.5 kg"),
    (QUOTE, QUOTE.upper()),
    (QUOTE, ""),
    ("20 g of whey ... was superior to", f"{QUOTE} to"),     # an elided quote is not verbatim
    ("the", "the"), ("", "anything"), ("   ", "   "),        # too short to prove anything
])
def test_anything_but_a_whole_verbatim_quote_is_a_problem(quote, text):
    assert q.quote_problem(quote, text)


def test_a_partial_number_earlier_in_the_page_does_not_hide_the_real_quote():
    assert q.quote_problem(QUOTE, f"1{QUOTE}. Later: {QUOTE}.") is None


def test_page_text_joins_inline_markup_splits_blocks_and_drops_scripts():
    page = ("<html><script>var a='hidden words here'</script><style>x{}</style><!-- a comment --><p>P &lt; 0.05 for "
            "<b>l</b>-[<sup>13</sup>C]</p><p>Next</p></html>")
    assert q.page_text(page, "text/html").split() == ["P", "<", "0.05", "for", "l-[13C]", "Next"]
    assert q.page_text("a < b <i>", "text/plain") == "a < b <i>"


@pytest.mark.parametrize("url,expected", [
    ("https://pubmed.ncbi.nlm.nih.gov/28903957/", "db=pubmed&retmode=xml&id=28903957"),
    ("https://www.ncbi.nlm.nih.gov/pubmed/28903957", "db=pubmed&retmode=xml&id=28903957"),
    ("https://pmc.ncbi.nlm.nih.gov/articles/PMC4985555/", "db=pmc&retmode=xml&id=4985555"),
    ("https://www.ncbi.nlm.nih.gov/pmc/articles/PMC4985555/", "db=pmc&retmode=xml&id=4985555"),
])
def test_pubmed_links_are_read_through_the_official_interface(url, expected):
    assert q.fetch_address(url).endswith(expected)


def test_other_links_are_read_as_given():
    assert q.fetch_address(URL) == URL
    assert q.fetch_address("https://evil.test/pubmed.ncbi.nlm.nih.gov/1/") == "https://evil.test/pubmed.ncbi.nlm.nih.gov/1/"


# ------------------------------------------------------------------ the service

class Pages:
    def __init__(self, text="", error=None):
        self.text, self.error, self.calls = text, error, []

    def read(self, url):
        self.calls.append(url)
        if self.error:
            raise self.error
        return self.text


def add(pages, **change):
    d = deps(source_pages=pages)
    reply = tool(d, "add_fact", {**READY, **change})
    return d.capture.calls[0][0] if d.capture.calls else None, reply["content"][0]["text"]


def test_a_verified_quote_asks_for_auto_approval_and_names_the_source():
    fact, _ = add(Pages(f"... {QUOTE} ..."))
    assert URL in fact.auto_approval and fact.status == "pending"   # append_fact decides, after the privacy rules


@pytest.mark.parametrize("pages,change", [
    (Pages("another page entirely"), {}),
    (Pages(error=sources_port.SourceUnreadable("HTTP 403")), {}),
    (Pages(error=RuntimeError("boom")), {}),
])
def test_a_failed_check_stores_the_fact_pending_and_says_why(pages, change):
    fact, text = add(pages, **change)
    assert fact.auto_approval is None and fact.status == "pending"
    assert "pending review" in text and "Not auto-approved" in text


@pytest.mark.parametrize("change", [
    {"is_personal": True}, {"visibility": "private"}, {"is_original_claim": True}, {"trust_level": "verified"},
])
def test_an_ineligible_fact_is_never_looked_up_or_auto_approved(change):
    pages = Pages(QUOTE)
    fact, text = add(pages, **change)
    assert pages.calls == [] and fact.auto_approval is None and "Not auto-approved" in text


@pytest.mark.parametrize("gone", ["source_url", "is_personal", "visibility"])
def test_the_defaults_never_auto_approve(gone):
    pages = Pages(QUOTE)
    d = deps(source_pages=pages)
    tool(d, "add_fact", {k: v for k, v in READY.items() if k != gone})
    assert pages.calls == [] and d.capture.calls[0][0].auto_approval is None


def test_the_reply_says_auto_approved_only_when_the_stored_fact_is_active():
    for status, word in (("active", "auto-approved"), ("pending", "pending review")):
        entry = {"source_key": "f-abc", "visibility": "normal", "status": status}
        capture = FakeCapture(added=new_fact.AddResult(ok=True, entry=entry, total=1))
        text = tool(deps(capture, source_pages=Pages(QUOTE)), "add_fact", READY)["content"][0]["text"]
        assert word in text.splitlines()[0]


def test_an_off_mode_reads_no_page():
    with pytest.raises(modes.ModeOff):
        source_page_store.SourcePages(modes.Session(mode="off"), open_url=None, resolve=None).read(URL)


# ------------------------------------------------------------------ what gets stored

def nf(**kw):
    base = dict(statement="Whey every 3 h beat 6 h.", subject="s", trust_level="low", no_decay=True, recheck_rationale="r",
                visibility="normal", is_personal=False, source_quote=QUOTE, captured_via="mcp", session_id="x",
                auto_approval="quote found")
    return new_fact.NewFact(**{**base, **kw})


def stored(tmp_path, fact, rules=None):
    if rules:
        (tmp_path / "privacy_rules.json").write_text(rules)
    r = app().add_fact.append_fact(fact, data_path=str(tmp_path / "f.json"), db_path=str(tmp_path / "none.db"))
    assert r.ok, r.errors
    return r


def test_an_eligible_fact_is_stored_active_and_labelled(tmp_path):
    e = stored(tmp_path, nf(notes="Source: Areta 2013")).entry
    assert e["status"] == "active" and e["notes"] == "Source: Areta 2013\nAuto-approved: quote found"
    assert "auto_approval" not in e


@pytest.mark.parametrize("change", [{"visibility": "private"}, {"is_personal": True}, {"is_original_claim": True},
                                    {"auto_approval": None}, {"auto_approval": "  "}])
def test_the_write_itself_refuses_to_auto_approve_an_ineligible_fact(tmp_path, change):
    e = stored(tmp_path, nf(**change)).entry
    assert e["status"] == "pending" and "Auto-approved" not in e.get("notes", "")


def test_a_fact_the_privacy_rules_make_private_waits_for_a_person(tmp_path):
    import json
    r = stored(tmp_path, nf(), json.dumps({"version": 1, "keywords": ["Whey"]}))
    if r.entry["visibility"] != "private":
        pytest.fail("fixture: the keyword rule did not apply")
    assert r.entry["status"] == "pending" and any("approve" in n for n in r.notes)


# ------------------------------------------------------------------ the adapter

class Response:
    def __init__(self, body=b"<p>hello</p>", status=200, ctype="text/html; charset=utf-8"):
        self.body, self.status, self.headers = body, status, {"Content-Type": ctype}

    def read(self, n):
        out, self.body = self.body[:n], self.body[n:]
        return out

    def close(self):
        pass


def pages(response=None, ip="93.184.216.34", error=None):
    def open_url(url, timeout):
        if error:
            raise error
        return response
    return source_page_store.SourcePages(modes.Session(mode="normal"), open_url=open_url, resolve=lambda host: [ip])


def test_the_adapter_returns_readable_text():
    assert pages(Response()).read(URL).strip() == "hello"


@pytest.mark.parametrize("p,url", [
    (pages(Response()), "http://example.org/x"), (pages(Response()), "file:///etc/passwd"), (pages(Response()), "https://"),
    (pages(Response()), "not a link"), (pages(Response()), "https://user:pw@example.org/"), (pages(Response()), "https://[bad/"),
    (pages(Response(), ip="127.0.0.1"), URL), (pages(Response(), ip="192.168.1.5"), URL), (pages(Response(), ip="::1"), URL),
    (pages(Response(status=203)), URL),                      # PubMed's robot check answers 203
    (pages(Response(ctype="application/pdf")), URL), (pages(Response(ctype="")), URL),
    (pages(Response(body=b"x" * (source_page_store.MAX_BYTES + 1))), URL),
    (pages(error=OSError("no route")), URL), (pages(error=TimeoutError()), URL), (pages(error=ValueError("bad")), URL),
])
def test_a_page_that_cannot_be_read_safely_is_unreadable(p, url):
    with pytest.raises(sources_port.SourceUnreadable):
        p.read(url)


def test_a_redirect_is_held_to_the_same_rules():
    handler = source_page_store.CheckedRedirects(lambda host: ["10.0.0.1"])
    with pytest.raises(sources_port.SourceUnreadable):
        handler.redirect_request(None, None, 302, "Found", {}, "https://internal.example/")
