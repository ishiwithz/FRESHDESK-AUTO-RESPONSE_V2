"""Layer-4 backstop: capitalised words the spaCy vocabulary has never seen are taken for names.

Presidio misses a third of the Sri Lankan-style names in running text. A capitalised word with no
vector in `en_core_web_lg` ("Thusitha", "Hettiarachchi") is almost never an English word, so a run
of such words is masked as a person. Invented names and ordinary support sentences only.
"""

import re

import pytest

from kb_core.masking import names
from kb_core.masking.allowlist import Allowlist, file_terms
from kb_core.masking.engine import Span
from kb_core.masking.masker import PiiMasker

pytestmark = pytest.mark.usefixtures("name_analyzer")

# Invented names, most of them with no word in the model's vocabulary.
NAMES = [
    "Thusitha Ranasinghe",
    "Yasiru Kodithuwakku",
    "Dinesh Wickramage",
    "Kavinda Rathnayaka",
    "Ruwan Jayakody",
    "Sampath Weerakoon",
    "Isuru Hettiarachchi",
    "Chaminda Abeywardena",
    "Lasantha Pathirana",
    "Sandaruwan Gamlath",
    "Tharindu Bogahawatta",
    "Prasad Edirisinghe",
    "Hasitha Senanayake",
    "Nuwan Ekanayake",
    "Gihan Welikala",
]
SENTENCE = "I spoke to {} and Lakmini Herath in the payroll team yesterday, and they agreed."


def unknown(word: str) -> bool:
    return names.is_unknown_word(word)


def covered_words(text: str, spans: list[Span]) -> set[str]:
    words = set()
    for span in spans:
        words.update(re.findall(r"[^\W\d_]+", text[span.start : span.end]))
    return words


def test_the_model_vocabulary_does_not_know_these_names() -> None:
    assert all(unknown(w) for w in ("Thusitha", "Hettiarachchi", "Lakmini", "Herath"))
    assert not any(unknown(w) for w in ("Leave", "Balance", "Payroll", "Colombo", "Monday"))


@pytest.mark.parametrize("name", NAMES)
def test_every_unknown_word_of_a_name_in_running_text_is_found(name: str) -> None:
    text = SENTENCE.format(name)
    found = covered_words(text, names.find(text))
    for word in name.split():
        if unknown(word):
            assert word in found, "an unknown word of the name was not masked"


def test_recall_numbers_for_the_report() -> None:
    """Presidio alone against Presidio with the backstop; the backstop must not lose any."""
    model = combined = 0
    for name in NAMES:
        text = SENTENCE.format(name)
        words = name.split()
        by_model = covered_words(text, names._model_names(text))
        by_all = covered_words(text, names.find(text))
        model += all(w in by_model for w in words)
        combined += all(w in by_all for w in words if unknown(w))
        assert by_model <= by_all
    assert combined == len(NAMES)
    assert model < len(NAMES)  # the reason for the backstop


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("Thusitha cannot see the leave balance", ["Thusitha"]),
        ("Please ask Hasitha to check", ["Hasitha"]),
        ("This is Nimal's request", ["Nimal"]),
        ("Kavinda Rathnayaka's request is open", ["Kavinda Rathnayaka"]),
        (
            "Isuru Hettiarachchi Bogahawatta Gamlath wrote",
            ["Isuru Hettiarachchi Bogahawatta", "Gamlath"],
        ),
        ("Isuru Hettiarachchi\nBogahawatta wrote", ["Isuru Hettiarachchi", "Bogahawatta"]),
        ("Sampath, Nuwan and Gihan agreed", ["Sampath", "Nuwan", "Gihan"]),
        ("Isuru, Hettiarachchi", ["Isuru", "Hettiarachchi"]),
    ],
)
def test_runs_of_one_to_three_unknown_capitalised_words(text: str, masked: list[str]) -> None:
    spans = names.unknown_words(text)
    assert [text[s.start : s.end] for s in spans] == masked
    assert all(s.kind == "PERSON" and s.layer == 4 for s in spans)


@pytest.mark.parametrize(
    "text",
    [
        "The OTP never arrives",  # all capitals
        "SSHR and HRIS are down",
        "Windows11 and Win11 fail",  # digits
        "I am stuck, A B or C",  # single letters
        "thusitha wrote",  # not capitalised
        "Hi Team, thanks",  # stop words
        "Leave Balance and Payroll Run",  # words the model knows
        "",
        "   ",
    ],
)
def test_other_words_are_left_alone(text: str) -> None:
    assert names.unknown_words(text) == []


def test_a_known_word_ends_the_run() -> None:
    text = "Thusitha Perera Hasitha"  # Perera is a word the model knows
    assert [text[s.start : s.end] for s in names.unknown_words(text)] == ["Thusitha", "Hasitha"]


def test_find_includes_the_backstop_once_per_span() -> None:
    text = "Please ask Hasitha to check"
    spans = names.find(text)
    assert [text[s.start : s.end] for s in spans] == ["Hasitha"]


def test_the_masker_masks_them_and_keeps_allow_listed_terms() -> None:
    masker = PiiMasker(Allowlist.from_terms([*file_terms(), "Timesheet"]))
    text = "Hasitha says the Timesheet and Freshdesk fail"
    assert masker.mask(text).text == "<PERSON_1> says the Timesheet and Freshdesk fail"


# ordinary support sentences: nothing in them may be taken for a name

PRODUCT_SENTENCES = [
    "Leave Balance is not showing for the new joiners.",
    "The Shift Roster for Monday does not save.",
    "Attendance report shows the wrong in time.",
    "Payroll Run failed with an error on the last step.",
    "Employee Self Service does not open in Google Chrome.",
    "Please Approve the leave request so that it moves forward.",
    "Submit button is greyed out on the claim screen.",
    "Monday to Friday is the working week for the Colombo office.",
    "January payroll is stuck at the approval step.",
    "The Sri Lanka holiday calendar is missing Poya days.",
    "Microsoft Excel opens the export with garbled columns.",
    "Google Chrome shows a blank page after login.",
    "Dear Support, the Overtime report is empty for February.",
    "Kindly check why the Leave Application cannot be cancelled.",
    "Unable to upload the Medical Claim attachment.",
    "Regarding the Bonus Run, the amounts look different in March.",
    "Thanks for the update on the Cost Centre mapping.",
    "Timesheet entries disappear when I press Save.",
    "Payslip is not generated for the Manila branch.",
    "Dashboard widgets load slowly on Mobile.",
    "Manager cannot see the Reportees in the Approval screen.",
    "After the upgrade the Login page redirects to Home again.",
    "Sync with the Biometric device stopped on Tuesday.",
    "Export to PDF fails with a timeout in Firefox.",
    "Provident Fund contribution is calculated on Basic Salary only.",
    "Please Reset the password of the Admin account.",
    "Notification emails go to the Spam folder in Outlook.",
    "Dhaka and Jakarta offices use a different Pay Cycle.",
    "The Gratuity statement shows the wrong Date of Joining.",
    "Holiday Calendar for Maldives needs the new Friday rule.",
    "Workflow Delegation does not work when the Supervisor is on leave.",
    "Tax slab for the new financial year is not loaded.",
    "Approver cannot see the pending requests.",
    "Loan Settlement shows a negative balance in December.",
    "Onboarding fails at the last step for contract staff.",
    "Edge and Safari both show the same error message.",
    "Our Windows laptops cannot reach the Server since Sunday.",
    "Attendance Regularisation is pending with the Reporting Manager.",
    "Salary Revision for July must be backdated to April.",
    "Please Escalate this ticket to the Integration team.",
]


def test_there_are_enough_support_sentences() -> None:
    assert len(PRODUCT_SENTENCES) >= 30


@pytest.mark.parametrize("text", PRODUCT_SENTENCES)
def test_ordinary_support_sentences_have_no_backstop_span(text: str) -> None:
    masker_terms = Allowlist.from_terms(file_terms())
    spans = [s for s in names.unknown_words(text) if not masker_terms.covers(text, s)]
    assert [text[s.start : s.end] for s in spans] == []


@pytest.mark.parametrize(
    "text",
    [
        "Tks for the update",
        "Thx, the report works",
        "Rgds, the team",
        "Regds, the team",
        "Pls check the roster",
        "Plz check the roster",
        "Inbox is full again",
        "Fyi the roster changed",
    ],
)
def test_common_shorthand_is_not_taken_for_a_name(text: str) -> None:
    assert names.unknown_words(text) == []


def test_the_word_cache_is_bounded() -> None:
    assert names._has_vector.cache_info().maxsize == 50_000
