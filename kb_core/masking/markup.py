"""HTML that reaches the masker (final review M1): plain text before any layer runs.

Freshdesk's `*_text` fields are plain text, but an HTML body can still arrive, and an entity or a
tag splits a value so no pattern sees it ("077&nbsp;123&nbsp;4567", "<b>Emp No:</b> 204561").
`to_plain` therefore:
* replaces common formatting tags: a line break for br and where a p, div, tr or li starts and
  around a table, ul or ol, so signatures and table rows keep their lines (a row is never split
  from the next by a blank line); a tab where a td or th cell starts, so a table is read as one;
  nothing for the ends of those and for thead, tbody, tfoot; a space for b, i, u, strong, em,
  span, a and font (their attributes, such as a mailto link, go with them);
* then decodes HTML entities ("&nbsp;", "&amp;", "&lt;", "&#39;").
Anything else stays as it is: a `<KIND_N>` placeholder is not one of these tags, and a lone "<" or
"&" in plain text is not an entity. The result is the text that is masked and sent.
"""

import html
import re

# tag -> (what its start becomes, what its end becomes)
_REPLACEMENTS = {
    "br": ("\n", "\n"),
    **dict.fromkeys(("p", "div", "tr", "li"), ("\n", "")),
    **dict.fromkeys(("table", "ul", "ol"), ("\n", "\n")),
    **dict.fromkeys(("thead", "tbody", "tfoot"), ("", "")),
    **dict.fromkeys(("td", "th"), ("\t", "")),
    **dict.fromkeys(("b", "i", "u", "strong", "em", "span", "a", "font"), (" ", " ")),
}
_TAG = re.compile(rf"<(?P<close>/?)(?P<name>{'|'.join(_REPLACEMENTS)})\b[^<>]*>", re.IGNORECASE)
_ENTITY = re.compile(r"&(?:#\d+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);")


def _replacement(tag: re.Match[str]) -> str:
    start, end = _REPLACEMENTS[tag["name"].lower()]
    return end if tag["close"] else start


def to_plain(text: str) -> str:
    """`text` with formatting tags replaced and entities decoded (see the module doc)."""
    if "<" not in text and "&" not in text:
        return text
    stripped = _TAG.sub(_replacement, text)
    return _ENTITY.sub(lambda m: html.unescape(m.group()), stripped)
