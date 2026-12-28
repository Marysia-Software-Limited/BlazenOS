"""The spoken label for an incoming Telegram call: a contact's own name,
else the Telegram profile name, else "an unknown caller" — never a number
or a user id."""

import pytest

from blazend.domains.systems.adapters.rpi5.tgcall import (
    NAME_MAX,
    caller_label,
    kept_contacts,
)
from blazend.i18n import msg

ANIA = {"name": "Ania", "user": 111}
OLEK = {"name": "Olek", "user": 222}


@pytest.mark.parametrize(
    ("user", "profile", "contacts", "lang", "want"),
    [
        # a contact wins over the profile name
        (111, "Anna K", [ANIA], "pl", "Ania"),
        # no contact for this user → the profile name
        (222, "Zenon", [ANIA], "pl", "Zenon"),
        # no contact at all → the profile name
        (111, "Zenon", [], "pl", "Zenon"),
        # a contact for another user does not match
        (999, "Zenon", [ANIA, OLEK], "pl", "Zenon"),
        # no profile name to speak → the unknown-caller phrase
        (987654321, None, [], "pl", "nieznany numer"),
        (987654321, None, [], "en", "an unknown caller"),
        (987654321, "", [], "pl", "nieznany numer"),
        (987654321, "   ", [], "pl", "nieznany numer"),
        # a number is not a name
        (987654321, "12345", [], "pl", "nieznany numer"),
        (987654321, "+48 600 100 200", [], "pl", "nieznany numer"),
        (987654321, "12345", [], "en", "an unknown caller"),
        # control characters and line breaks are cleaned out of a profile name
        (222, "Ze\non\x07", [], "pl", "Zeon"),
        # a long name is cut to NAME_MAX
        (222, "Z" * 200, [], "pl", "Z" * NAME_MAX),
        (111, "O" * 200, [dict(ANIA, name="A" * 200)], "pl", "A" * NAME_MAX),
        # an unknown caller's label never carries the id
        (987654321, None, [], "pl", "nieznany numer"),
    ],
)
def test_caller_label(user, profile, contacts, lang, want):
    assert caller_label(user, profile, contacts, lang) == want


def test_unknown_caller_label_has_no_id():
    label = caller_label(987654321, None, [], "pl")
    assert "987654321" not in label


@pytest.mark.parametrize(
    "contacts",
    [
        None,
        "junk",
        [],
        ["Ania"],
        [{"user": 111}],
        [{"name": "  ", "user": 111}],
        [{"name": "Ania", "user": "abc"}],
        [{"name": None, "user": 111}],
        [{"name": 5, "user": 111}],
    ],
)
def test_kept_contacts_skips(contacts):
    assert kept_contacts(contacts) == []


def test_kept_contacts_cleans_and_keeps_order():
    assert kept_contacts(
        [
            {"name": " Ania ", "user": "111"},
            "junk",
            {"name": "Olek", "user": 222},
        ]
    ) == [
        {"name": "Ania", "user": 111},
        {"name": "Olek", "user": 222},
    ]


@pytest.mark.parametrize(
    ("lang", "want"), [("pl", "nieznany numer"), ("en", "an unknown caller")]
)
def test_phrase_exists(lang, want):
    # the call_* strings live under ``cues:``, so they are looked up as ``cues.*``
    assert msg("cues.call_unknown_caller", lang) == want