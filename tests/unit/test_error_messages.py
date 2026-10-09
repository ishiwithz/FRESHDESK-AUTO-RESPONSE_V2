from kb_core.search import matching_message_lines


def test_match_ignores_case_spacing_and_quotes() -> None:
    content = "Leave balance is insufficient for the selected leave type.\nInvalid."
    ticket = (
        'Client sees "LEAVE  balance is insufficient for the selected leave type" when applying'
    )
    assert matching_message_lines(content, ticket) == [
        "leave balance is insufficient for the selected leave type"
    ]


def test_short_lines_never_match() -> None:
    assert matching_message_lines("Invalid.\nSaved", "invalid saved") == []


def test_partial_message_does_not_match() -> None:
    assert (
        matching_message_lines("From date cannot be later than To date.", "from date cannot be")
        == []
    )
