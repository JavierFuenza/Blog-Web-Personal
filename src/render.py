"""Markdown rendering for the blog.

mistune with escape=True escapes raw inline HTML, so post bodies cannot inject
markup (no separate sanitizer needed on the Pyodide runtime).
"""

import html as _html
import re

import mistune

_TAG_RE = re.compile(r"<[^>]+>")

_md = mistune.create_markdown(escape=True)


# mistune 3 (pyproject.toml lo fija a >=3,<4: BLOG-03 en docs/seguridad.md) escapa el HTML
# crudo con escape=True y neutraliza los esquemas peligrosos en enlaces e imagenes
# (javascript:, vbscript:, data: -> "#harmful-link"). Con mistune 2 los enlaces
# javascript: pasaban. tests/test_seguridad.py lo verifica.
def to_html(body):
    """Render markdown `body` to safe HTML."""
    if not body:
        return ""
    return _md(body)


def make_excerpt(text, n=160):
    """Plain-text summary: collapse whitespace, trim to n chars."""
    if not text:
        return ""
    collapsed = " ".join(text.split())
    if len(collapsed) <= n:
        return collapsed
    return collapsed[:n].rstrip() + "…"


def excerpt_from_markdown(body, n=160):
    """Plain-text summary from a markdown body: render, strip tags, collapse,
    trim. Used for <meta description>/OG cards so markdown syntax never leaks."""
    if not body:
        return ""
    text = _TAG_RE.sub(" ", to_html(body))
    text = _html.unescape(text)
    return make_excerpt(text, n)
