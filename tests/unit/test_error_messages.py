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


def test_whole_words_only() -> None:
    line = "Date cannot be later than To date."
    assert matching_message_lines(line, "the update cannot be later than to date") == []
    assert matching_message_lines(line, "the date cannot be later than to date.") != []


def test_duplicate_lines_counted_once() -> None:
    content = "operation could not be completed\noperation could not be completed"
    assert matching_message_lines(content, "operation could not be completed") == [
        "operation could not be completed"
    ]


def test_curly_apostrophe_and_en_dash_in_ticket_match_straight_message() -> None:
    content = "Can't apply leave - balance is insufficient for this leave type."
    ticket = (
        "Client sees: Can\N{RIGHT SINGLE QUOTATION MARK}t apply leave "
        "\N{EN DASH} balance is insufficient for this leave type."
    )
    assert matching_message_lines(content, ticket) == [
        "can't apply leave - balance is insufficient for this leave type"
    ]
