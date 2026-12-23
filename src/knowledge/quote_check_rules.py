"""Whether a quote appears word for word in its source (domain: pure, no input or output).

Domain services ring (tach layer `domain_services`). `fetch_address` says where a source is read from, `page_text`
turns what came back into the text a reader sees, and `quote_problem` compares. Only line breaks, runs of spaces and
Unicode composition are forgiven: a changed word, an ellipsis or a cut-off number is not a match. A match proves the
words are there, not that the statement built on them is right.
"""

__arbor__ = {"ring": "domain_services"}

import re
import unicodedata
from html.parser import HTMLParser

MIN_WORDS = 5
MIN_CHARS = 25
_EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db={}&retmode=xml&id={}"
_PUBMED = re.compile(r"https://(?:pubmed\.ncbi\.nlm\.nih\.gov|www\.ncbi\.nlm\.nih\.gov/pubmed)/(\d+)(?:[/?#].*)?$", re.I)
_PMC = re.compile(r"https://(?:pmc\.ncbi\.nlm\.nih\.gov|www\.ncbi\.nlm\.nih\.gov/pmc)/articles/PMC(\d+)(?:[/?#].*)?$", re.I)
# Markup inside a sentence; any other tag separates words, so text from two blocks is never joined into one.
_INLINE = frozenset({"a", "abbr", "b", "bold", "cite", "code", "em", "ext-link", "font", "i", "italic", "mark", "sc", "small",
                     "span", "strong", "sub", "sup", "u", "underline", "xref"})
_UNSEEN = frozenset({"script", "style", "template", "noscript"})


def fetch_address(url):
    """Where to read `url`: PubMed and PMC links through NCBI's interface for programs, which their pages point to."""
    for pattern, db in ((_PUBMED, "pubmed"), (_PMC, "pmc")):
        found = pattern.match(url)
        if found:
            return _EUTILS.format(db, found.group(1))
    return url


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.unseen = [], 0

    def _space(self, tag):
        if tag not in _INLINE:
            self.parts.append(" ")

    def handle_starttag(self, tag, attrs):
        self._space(tag)
        self.unseen += tag in _UNSEEN

    def handle_startendtag(self, tag, attrs):
        self._space(tag)

    def handle_endtag(self, tag):
        self._space(tag)
        if tag in _UNSEEN and self.unseen:
            self.unseen -= 1

    def handle_data(self, data):
        if not self.unseen:
            self.parts.append(data)


def page_text(body, content_type):
    """The readable text of a page: markup, scripts, styles and comments removed. Plain text is returned as it is."""
    if content_type == "text/plain":
        return body
    parser = _Text()
    parser.feed(body)
    parser.close()
    return "".join(parser.parts)


def _flat(text):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()


def quote_problem(quote, text):
    """Why `quote` does not count as found word for word in `text`, or None when it does."""
    wanted = _flat(quote)
    if len(wanted) < MIN_CHARS or len(wanted.split()) < MIN_WORDS:
        return f"the quote is too short to prove anything (at least {MIN_WORDS} words and {MIN_CHARS} characters)"
    # A match may not start or end inside a word or a number: "20 g" is not in "120 g", "1.20 g" or "-20 g".
    before = r"(?<!\w)" + (r"(?<!\d[.,])(?<![-\u2212\u2013])" if wanted[0].isdigit() else "") if wanted[0].isalnum() else ""
    after = r"(?!\w)" + (r"(?![.,]\d)" if wanted[-1].isdigit() else "") if wanted[-1].isalnum() else ""
    if re.search(before + re.escape(wanted) + after, _flat(text)):
        return None
    return "the quote was not found word for word in the source"
