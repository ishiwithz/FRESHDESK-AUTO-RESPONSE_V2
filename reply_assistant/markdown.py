"""The small Markdown the drafts use, as HTML for a Freshdesk note: paragraphs, bold, lists."""

from __future__ import annotations

import html
import re

_BOLD = re.compile(r"\*\*(.+?)\*\*")
_BULLET = re.compile(r"^\s*[-*•]\s+(.*)$")
_NUMBER = re.compile(r"^\s*\d+[.)]\s+(.*)$")


def _inline(text: str) -> str:
    return _BOLD.sub(r"<strong>\1</strong>", html.escape(text, quote=False))


def to_html(markdown: str) -> str:
    """HTML for `markdown`; all text is escaped first, so values put back by unmask are safe."""
    out: list[str] = []
    para: list[str] = []
    items: list[str] = []
    list_tag = ""

    def flush_para() -> None:
        if para:
            out.append("<p>" + "<br>".join(_inline(line) for line in para) + "</p>")
            para.clear()

    def flush_list() -> None:
        nonlocal list_tag
        if items:
            out.append(f"<{list_tag}>" + "".join(f"<li>{i}</li>" for i in items) + f"</{list_tag}>")
            items.clear()
        list_tag = ""

    for line in markdown.splitlines():
        bullet, number = _BULLET.match(line), _NUMBER.match(line)
        if bullet or number:
            flush_para()
            tag = "ul" if bullet else "ol"
            if list_tag and list_tag != tag:
                flush_list()
            list_tag = tag
            items.append(_inline((bullet or number).group(1)))  # type: ignore[union-attr]
        elif not line.strip():
            flush_para()
            flush_list()
        elif items and line.startswith((" ", "\t")):
            items[-1] += "<br>" + _inline(line.strip())
        else:
            flush_list()
            para.append(line.strip())
    flush_para()
    flush_list()
    return "".join(out)
