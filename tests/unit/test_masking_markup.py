"""HTML that reaches the masker (final review M1): entities and formatting tags (synthetic)."""

import pytest

from kb_core.masking.allowlist import Allowlist, file_terms
from kb_core.masking.markup import to_plain
from kb_core.masking.masker import PiiMasker

pytestmark = pytest.mark.usefixtures("name_analyzer")


@pytest.mark.parametrize(
    ("html", "plain"),
    [
        ("Hi&nbsp;Kasun", "Hi\u00a0Kasun"),
        ("<b>Emp No:</b> 204561", " Emp No:  204561"),
        ("Rs.&nbsp;85,000 &amp; more", "Rs.\u00a085,000 & more"),
        ("Regards,<br>Nimesh<BR/>HR", "Regards,\nNimesh\nHR"),
        ('<a href="mailto:np@example.com">mail</a>', " mail "),
        ("<p>one</p><div>two</div>", "\none\ntwo"),
        ("<tr><th>Emp No</th><th>Name</th></tr>", "\n\tEmp No\tName"),
        ("R&D and 5 < 6 > 4", "R&D and 5 < 6 > 4"),
        ("<PERSON_1> and <EMAIL_2>", "<PERSON_1> and <EMAIL_2>"),
        ("&lt;PERSON_1&gt;", "<PERSON_1>"),
        ("plain text", "plain text"),
    ],
)
def test_to_plain(html: str, plain: str) -> None:
    assert to_plain(html) == plain


@pytest.fixture
def masker(name_analyzer: object) -> PiiMasker:
    return PiiMasker(Allowlist.from_terms(file_terms()))


@pytest.mark.parametrize(
    ("html", "gone"),
    [
        ("Hi&nbsp;Kasun, please check", ["Kasun"]),
        ("<b>Emp No:</b> 204561", ["204561"]),
        ("Rs.&nbsp;85,000 paid", ["85,000"]),
        ("call 077&nbsp;123&nbsp;4567", ["123", "4567"]),
        (
            "<table><tr><th>Emp No</th><th>Name</th><th>Basic</th></tr>"
            "<tr><td>1045</td><td>Pradeep Kumara</td><td>85000</td></tr>"
            "<tr><td>1046</td><td>Sachini Perera</td><td>92500</td></tr></table>",
            ["1045", "1046", "Pradeep", "Kumara", "Sachini", "Perera", "85000", "92500"],
        ),
        ("Thanks &amp; Regards,<br>Nimesh Fernando<br>HR Officer", ["Nimesh", "Fernando"]),
    ],
)
def test_html_values_are_masked(masker: PiiMasker, html: str, gone: list[str]) -> None:
    out = masker.mask(html).text
    assert [g for g in gone if g in out] == [], out
    assert "&nbsp;" not in out and "<b>" not in out


def test_a_placeholder_in_html_keeps_its_meaning(masker: PiiMasker) -> None:
    s = masker.session()
    assert s.mask("&lt;PERSON_1&gt; asked <b>Kasun</b>").text == "<PERSON_1> asked  <PERSON_2> "
