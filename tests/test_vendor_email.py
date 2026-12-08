"""Tests for sources/vendor_email.py: a fake IMAP client stands in for aioimaplib."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Any

import pytest
from aioimaplib import Abort

from custom_components.event_scout.const import LOGGER
from custom_components.event_scout.sources.base import SourceContext, SourceValidationError
from custom_components.event_scout.sources.vendor_email import VendorEmailSource
from tests.conftest import load_fixture_text
from tests.fake_session import FakeSession

SEEN = "\\Seen"


@dataclass
class FakeImapResponse:
    """A minimal stand-in for aioimaplib's Response."""

    result: str
    lines: list[Any] = field(default_factory=list)


class FakeImapClient:
    """A stand-in for aioimaplib.IMAP4_SSL that enforces the same IMAP state machine.

    aioimaplib 2.x accepts SEARCH, FETCH and STORE only once the connection is
    in the SELECTED state, and only a successful select() puts it there:
    examine() is answered OK but leaves the connection in AUTH, so the next
    SEARCH raises Abort("command SEARCH illegal in state AUTH"). This fake
    raises the same Abort in the same cases, so a source that never reaches
    SELECTED fails here exactly as it would against a real server instead of
    passing against a fake that accepts any command in any state.

    It also keeps per-message flags the way a server opened with SELECT does:
    a FETCH of BODY[] or RFC822 sets \\Seen as a side effect (RFC 3501 section
    6.4.5), BODY.PEEK[] does not, and STORE +FLAGS adds flags. That is what
    lets the tests assert that mark_seen off really leaves the mailbox alone.
    """

    def __init__(
        self,
        messages: dict[str, bytes],
        *,
        login_ok: bool = True,
        select_ok: bool = True,
        store_ok: bool = True,
    ) -> None:
        """Store the fixture messages this fake mailbox will serve."""
        self.messages = messages
        self.flags: dict[str, set[str]] = {message_id: set() for message_id in messages}
        self.login_ok = login_ok
        self.select_ok = select_ok
        self.store_ok = store_ok
        self.state = "CONNECTED"
        self.store_calls: list[tuple[str, ...]] = []
        self.logged_out = False
        self.selected_folder: str | None = None
        self.last_search: str | None = None

    def _require_state(self, command: str, *states: str) -> None:
        """Raise the same Abort aioimaplib raises for a command sent in the wrong state."""
        if self.state not in states:
            raise Abort(f"command {command} illegal in state {self.state}")

    async def wait_hello_from_server(self) -> None:
        """Complete the greeting; like a real server, the connection is then NONAUTH."""
        self.state = "NONAUTH"

    async def login(self, username: str, password: str) -> FakeImapResponse:
        """Move to AUTH and return OK unless configured to fail."""
        self._require_state("LOGIN", "NONAUTH")
        if not self.login_ok:
            return FakeImapResponse("NO", [b"LOGIN failed"])
        self.state = "AUTH"
        return FakeImapResponse("OK")

    async def select(self, folder: str) -> FakeImapResponse:
        """Move to SELECTED and return OK unless configured to fail."""
        self._require_state("SELECT", "AUTH", "SELECTED")
        if not self.select_ok:
            return FakeImapResponse("NO", [b"Mailbox does not exist"])
        self.selected_folder = folder
        self.state = "SELECTED"
        return FakeImapResponse("OK")

    async def examine(self, folder: str) -> FakeImapResponse:
        """Answer OK without changing state, which is what aioimaplib's examine() does."""
        self._require_state("EXAMINE", "AUTH", "SELECTED")
        return FakeImapResponse("OK")

    async def search(self, criteria: str) -> FakeImapResponse:
        """Return every fixture message id, space-separated, like a real SEARCH response."""
        self._require_state("SEARCH", "SELECTED")
        self.last_search = criteria
        ids = " ".join(self.messages.keys()).encode()
        return FakeImapResponse("OK", [ids, b"SEARCH completed"])

    async def fetch(self, message_id: str, parts: str) -> FakeImapResponse:
        """Return one fixture message shaped like aioimaplib's FETCH response.

        aioimaplib hands the message literal back as a bytearray between the
        b'N FETCH (... {size}' marker line and the closing b')', so the fake
        does the same.
        """
        self._require_state("FETCH", "SELECTED")
        raw = self.messages.get(message_id)
        if raw is None:
            return FakeImapResponse("NO", [b"No such message"])
        if "PEEK" not in parts.upper() and ("BODY[" in parts.upper() or "RFC822" in parts.upper()):
            self.flags[message_id].add(SEEN)
        marker = b"%s FETCH (BODY[] {%d}" % (message_id.encode(), len(raw))
        return FakeImapResponse("OK", [marker, bytearray(raw), b")", b"FETCH completed"])

    async def store(self, *args: str) -> FakeImapResponse:
        """Record a STORE call and apply +FLAGS; the source must never call this unless mark_seen is set."""
        self._require_state("STORE", "SELECTED")
        self.store_calls.append(args)
        if not self.store_ok:
            return FakeImapResponse("NO", [b"STORE not permitted"])
        # aioimaplib joins the arguments with spaces, so split the same way.
        message_id, operation, *flag_list = " ".join(args).split()
        if operation.upper() == "+FLAGS":
            self.flags[message_id].update(" ".join(flag_list).strip("()").split())
        return FakeImapResponse("OK", [b"STORE completed"])

    async def logout(self) -> FakeImapResponse:
        """Record logout; LOGOUT is legal in every state after the greeting."""
        self.logged_out = True
        self.state = "LOGOUT"
        return FakeImapResponse("OK", [])


def _make_message(*, from_addr: str, message_id: str, body: str, html: bool = False) -> bytes:
    message = EmailMessage()
    message["From"] = from_addr
    message["To"] = "me@example.com"
    message["Subject"] = "Deadline digest"
    message["Message-Id"] = message_id
    if html:
        message.add_header("Content-Type", "text/html", charset="utf-8")
        message.set_payload(body, charset="utf-8")
    else:
        message.set_content(body)
    return bytes(message)


def _source(**overrides) -> VendorEmailSource:  # noqa: ANN003
    data = dict(
        name="Vendor mail",
        server="imap.example.com",
        port=993,
        username="user@example.com",
        password="app-password",
        folder="INBOX",
        senders=["zapplication.org", "festivalnet.com"],
        lookback_days=14,
        parsers=["zapp", "festivalnet", "generic"],
        mark_seen=False,
        category="festival",
    )
    data.update(overrides)
    return VendorEmailSource(data)


def _ctx() -> SourceContext:
    return SourceContext(subentry_id="s1", name="Vendor mail", category="festival")


async def test_fake_client_refuses_search_after_examine_like_aioimaplib() -> None:
    # Guards the fake itself: if it ever accepted SEARCH after examine(), the
    # tests below could pass against a source that fails on every real server.
    client = FakeImapClient({})
    await client.wait_hello_from_server()
    await client.login("user@example.com", "app-password")
    await client.examine("INBOX")

    with pytest.raises(Abort, match="illegal in state AUTH"):
        await client.search("ALL")


async def test_validate_selects_folder_and_never_writes() -> None:
    source = _source()
    client = FakeImapClient({})
    source.client_factory = lambda server, port: client

    await source.async_validate(FakeSession(), _ctx())

    assert client.selected_folder == "INBOX"
    assert client.store_calls == []
    assert client.logged_out is True


async def test_validate_raises_on_login_failure() -> None:
    source = _source()
    client = FakeImapClient({}, login_ok=False)
    source.client_factory = lambda server, port: client

    with pytest.raises(SourceValidationError):
        await source.async_validate(FakeSession(), _ctx())


async def test_validate_raises_when_folder_cannot_be_selected() -> None:
    source = _source(folder="Missing")
    client = FakeImapClient({}, select_ok=False)
    source.client_factory = lambda server, port: client

    with pytest.raises(SourceValidationError, match="Missing"):
        await source.async_validate(FakeSession(), _ctx())
    assert client.logged_out is True


async def test_fetch_selects_the_folder_so_search_and_fetch_are_legal() -> None:
    # Regression: the source used examine(), which aioimaplib answers OK but
    # which leaves the connection in AUTH, so the SEARCH that followed raised
    # Abort and every refresh failed.
    messages = {"1": _make_message(from_addr="digest@zapplication.org", message_id="<z1>", body=load_fixture_text("zapp_digest.txt"))}
    source = _source(senders=["zapplication.org"], folder="Vendors")
    client = FakeImapClient(messages)
    source.client_factory = lambda server, port: client

    events = await source.async_fetch(FakeSession(), _ctx())

    assert client.selected_folder == "Vendors"
    assert len(events) == 2
    assert client.logged_out is True


async def test_sender_filtering_excludes_non_matching_domains() -> None:
    messages = {
        "1": _make_message(from_addr="digest@zapplication.org", message_id="<z1@zapplication.org>", body=load_fixture_text("zapp_digest.txt")),
        "2": _make_message(from_addr="newsletter@unrelated.example", message_id="<u1@unrelated.example>", body="Deadline: January 1, 2027"),
    }
    source = _source()
    client = FakeImapClient(messages)
    source.client_factory = lambda server, port: client

    events = await source.async_fetch(FakeSession(), _ctx())

    assert len(events) == 2  # both ZAPP events from message 1
    assert all(e.source_event_id.startswith("<z1@zapplication.org>") for e in events)


async def test_lookback_days_used_in_search_since_clause() -> None:
    source = _source(lookback_days=7)
    client = FakeImapClient({})
    source.client_factory = lambda server, port: client

    await source.async_fetch(FakeSession(), _ctx())

    assert client.last_search.startswith("SINCE ")


async def test_zapp_parser_via_full_fetch() -> None:
    messages = {"1": _make_message(from_addr="digest@zapplication.org", message_id="<z1>", body=load_fixture_text("zapp_digest.txt"))}
    source = _source(senders=["zapplication.org"])
    client = FakeImapClient(messages)
    source.client_factory = lambda server, port: client

    events = await source.async_fetch(FakeSession(), _ctx())
    assert len(events) == 2
    assert events[0].vendor.origin == "explicit"
    assert events[0].vendor.confidence == 0.8


async def test_zapp_html_parser_via_full_fetch() -> None:
    messages = {
        "1": _make_message(from_addr="digest@zapplication.org", message_id="<z1>", body=load_fixture_text("zapp_digest.html"), html=True)
    }
    source = _source(senders=["zapplication.org"])
    client = FakeImapClient(messages)
    source.client_factory = lambda server, port: client

    events = await source.async_fetch(FakeSession(), _ctx())
    assert len(events) == 2


async def test_festivalnet_parser_via_full_fetch() -> None:
    messages = {"1": _make_message(from_addr="news@festivalnet.com", message_id="<f1>", body=load_fixture_text("festivalnet_newsletter.txt"))}
    source = _source(senders=["festivalnet.com"])
    client = FakeImapClient(messages)
    source.client_factory = lambda server, port: client

    events = await source.async_fetch(FakeSession(), _ctx())
    assert len(events) == 2
    assert events[0].city == "Georgetown"


async def test_generic_parser_via_full_fetch() -> None:
    messages = {"1": _make_message(from_addr="team@cedarcreekmarket.example", message_id="<g1>", body=load_fixture_text("generic_email.txt"))}
    source = _source(senders=[], parsers=["generic"])
    client = FakeImapClient(messages)
    source.client_factory = lambda server, port: client

    events = await source.async_fetch(FakeSession(), _ctx())
    assert len(events) == 1
    assert events[0].vendor.confidence == 0.5


async def test_message_id_based_idempotence_across_two_refreshes() -> None:
    messages = {"1": _make_message(from_addr="digest@zapplication.org", message_id="<z1>", body=load_fixture_text("zapp_digest.txt"))}
    source = _source(senders=["zapplication.org"])
    client = FakeImapClient(messages)
    source.client_factory = lambda server, port: client

    events_first = await source.async_fetch(FakeSession(), _ctx())
    events_second = await source.async_fetch(FakeSession(), _ctx())

    assert {e.source_event_id for e in events_first} == {e.source_event_id for e in events_second}


async def test_mark_seen_off_never_issues_a_store_call() -> None:
    messages = {"1": _make_message(from_addr="digest@zapplication.org", message_id="<z1>", body=load_fixture_text("zapp_digest.txt"))}
    source = _source(senders=["zapplication.org"], mark_seen=False)
    client = FakeImapClient(messages)
    source.client_factory = lambda server, port: client

    await source.async_fetch(FakeSession(), _ctx())
    assert client.store_calls == []


async def test_mark_seen_off_leaves_every_flag_unchanged() -> None:
    # SELECT opens the folder read-write, so a FETCH of BODY[] or RFC822 would
    # set \Seen on its own. The source must fetch with BODY.PEEK[] so that,
    # with mark_seen off, nothing on the server changes at all.
    messages = {
        "1": _make_message(from_addr="digest@zapplication.org", message_id="<z1>", body=load_fixture_text("zapp_digest.txt")),
        "2": _make_message(from_addr="newsletter@unrelated.example", message_id="<u1>", body="Deadline: January 1, 2027"),
    }
    source = _source(senders=["zapplication.org"], mark_seen=False)
    client = FakeImapClient(messages)
    source.client_factory = lambda server, port: client

    events = await source.async_fetch(FakeSession(), _ctx())

    assert len(events) == 2
    assert client.flags == {"1": set(), "2": set()}


async def test_mark_seen_on_issues_a_store_call_for_matched_messages() -> None:
    messages = {"1": _make_message(from_addr="digest@zapplication.org", message_id="<z1>", body=load_fixture_text("zapp_digest.txt"))}
    source = _source(senders=["zapplication.org"], mark_seen=True)
    client = FakeImapClient(messages)
    source.client_factory = lambda server, port: client

    await source.async_fetch(FakeSession(), _ctx())
    assert client.store_calls == [("1", "+FLAGS", "(\\Seen)")]


async def test_mark_seen_on_sets_seen_only_on_matched_messages() -> None:
    messages = {
        "1": _make_message(from_addr="digest@zapplication.org", message_id="<z1>", body=load_fixture_text("zapp_digest.txt")),
        "2": _make_message(from_addr="newsletter@unrelated.example", message_id="<u1>", body="Deadline: January 1, 2027"),
    }
    source = _source(senders=["zapplication.org"], mark_seen=True)
    client = FakeImapClient(messages)
    source.client_factory = lambda server, port: client

    await source.async_fetch(FakeSession(), _ctx())

    assert client.flags == {"1": {SEEN}, "2": set()}


async def test_mark_seen_refused_by_server_is_logged_and_events_are_kept(caplog: pytest.LogCaptureFixture) -> None:
    # A NO to STORE (for example a shared folder without the seen right) used
    # to be ignored silently. The events were still read correctly, so they
    # are kept, but the refusal is logged so the user can see why mail is
    # not being marked as read.
    messages = {"1": _make_message(from_addr="digest@zapplication.org", message_id="<z1>", body=load_fixture_text("zapp_digest.txt"))}
    source = _source(senders=["zapplication.org"], mark_seen=True)
    client = FakeImapClient(messages, store_ok=False)
    source.client_factory = lambda server, port: client

    with caplog.at_level(logging.WARNING, logger=LOGGER.name):
        events = await source.async_fetch(FakeSession(), _ctx())

    assert len(events) == 2
    assert client.flags == {"1": set()}
    warnings = [r for r in caplog.records if r.name == LOGGER.name and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "<z1>" in warnings[0].getMessage()
    assert "STORE not permitted" in warnings[0].getMessage()


async def test_unparseable_message_is_skipped_without_raising() -> None:
    messages = {"1": _make_message(from_addr="digest@zapplication.org", message_id="<z1>", body="Nothing useful here.")}
    source = _source(senders=["zapplication.org"])
    client = FakeImapClient(messages)
    source.client_factory = lambda server, port: client

    events = await source.async_fetch(FakeSession(), _ctx())
    assert events == []


async def test_fake_client_never_exposes_copy_move_or_expunge() -> None:
    # FakeImapClient intentionally implements only the surface the source
    # needs (login, select, examine, search, fetch, store, logout), so a source that tried
    # to copy, move, or expunge a message would fail with AttributeError
    # rather than silently succeeding against a fake that allowed it.
    client = FakeImapClient({})
    assert not hasattr(client, "copy")
    assert not hasattr(client, "move")
    assert not hasattr(client, "expunge")
