"""Drive VendorEmailSource with the real aioimaplib client against aioimaplib's own mock IMAP server.

tests/test_vendor_email.py injects a fake client, and a fake is only as
faithful as its author's reading of aioimaplib: the original fake accepted
any command in any state, which is how a source that could never fetch mail
passed its whole suite. This module removes that assumption. The real
aioimaplib IMAP4 client speaks the IMAP wire protocol to
aioimaplib.imap_testing_server.MockImapServer on 127.0.0.1, so the protocol
state machine, the FETCH literal framing and the server-side message flags
all come from aioimaplib itself.

The connection is plain TCP rather than TLS. The source's default factory
builds IMAP4_SSL, which differs from IMAP4 only in wrapping the same
protocol in an SSL context, and TLS is not what this test is about.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from email.message import EmailMessage
from typing import Any

import pytest
from aioimaplib import IMAP4

from custom_components.event_scout.sources.base import SourceContext
from custom_components.event_scout.sources.vendor_email import VendorEmailSource
from tests.conftest import load_fixture_text
from tests.fake_session import FakeSession

USER = "user@example.com"
SEEN = "\\Seen"


def _search_with_since(original: Callable[..., Any]) -> Callable[..., Any]:
    """Teach the mock server SEARCH SINCE, the one search key the source sends.

    MockImapServer understands ALL, KEYWORD, UNKEYWORD, OLDER, YOUNGER and UID
    ranges, but answers SINCE with no matches at all, so without this every
    search the source sends would come back empty and the test would prove
    nothing. Per RFC 3501, SINCE compares the internal date only, ignoring
    the time of day.
    """

    def search(self: Any, tag: str, *args: str) -> None:
        upper = [arg.upper() for arg in args]
        if "SINCE" not in upper:
            original(self, tag, *args)
            return
        since = datetime.strptime(args[upper.index("SINCE") + 1], "%d-%b-%Y").date()
        messages = self.server_state.get_mailbox_messages(self.user_login, self.user_mailbox)
        ids = " ".join(str(message.id) for message in messages if message.date.date() >= since)
        self.send_untagged_line(f"SEARCH {ids}")
        self.send_tagged_line(tag, "OK SEARCH completed")

    return search


@pytest.fixture(autouse=True)
def frozen_today() -> None:
    """Run this module on the real clock instead of conftest's frozen one.

    With the clock frozen, the event loop spins in freezegun's time functions
    once real socket I/O is involved and the test never finishes. Nothing here
    needs a pinned date: the vendor_email parsers keep every deadline they
    find, and the delivered messages and the source's SEARCH SINCE date are
    both computed from the same real clock.
    """


@pytest.fixture
async def imap_server(socket_enabled: None, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[Any, int]]:
    """Run aioimaplib's MockImapServer on an ephemeral 127.0.0.1 port for one test.

    socket_enabled lifts pytest-socket's blanket block for this test only; the
    Home Assistant test plugin still restricts connections to 127.0.0.1.
    """
    # Imported here rather than at module level: imap_testing_server evaluates
    # asyncio.get_event_loop() as a default argument while it is being
    # imported, and on Python 3.14 that raises unless an event loop is
    # already running, which it is inside this async fixture.
    from aioimaplib import imap_testing_server

    monkeypatch.setattr(imap_testing_server.ImapProtocol, "search", _search_with_since(imap_testing_server.ImapProtocol.search))
    server = imap_testing_server.MockImapServer(loop=asyncio.get_running_loop())
    listener = await server.run_server(host="127.0.0.1", port=0)
    port = listener.sockets[0].getsockname()[1]
    try:
        yield server, port
    finally:
        server.reset()
        listener.close()
        await listener.wait_closed()


def _deliver(server: Any, *, from_addr: str, message_id: str, body: str) -> None:
    """Put one message in USER's INBOX on the mock server, dated now."""
    from aioimaplib import imap_testing_server

    message = EmailMessage()
    message["From"] = from_addr
    message["To"] = USER
    message["Subject"] = "Deadline digest"
    message["Message-Id"] = message_id
    message.set_content(body)
    server.receive(imap_testing_server.Mail(message, date=datetime.now(tz=UTC)), imap_user=USER)


def _inbox_flags(server: Any) -> list[list[str]]:
    """Return each INBOX message's flags as the server holds them, in sequence order.

    MockImapServer has no public accessor for stored messages, so this reads
    its server state directly; the flags there are what a later session on
    the same mailbox would see.
    """
    return [list(message.flags) for message in server._server_state.get_mailbox_messages(USER, "INBOX")]


def _source(port: int, *, mark_seen: bool) -> VendorEmailSource:
    source = VendorEmailSource(
        {
            "name": "Vendor mail",
            "server": "127.0.0.1",
            "port": port,
            "username": USER,
            "password": "app-password",
            "folder": "INBOX",
            "senders": ["zapplication.org"],
            "lookback_days": 14,
            "parsers": ["zapp", "generic"],
            "mark_seen": mark_seen,
            "category": "festival",
        }
    )
    source.client_factory = lambda server, port_number: IMAP4(host=server, port=port_number)
    return source


def _ctx() -> SourceContext:
    return SourceContext(subentry_id="s1", name="Vendor mail", category="festival")


async def test_real_client_fetches_events_and_only_mark_seen_changes_flags(imap_server: tuple[Any, int]) -> None:
    server, port = imap_server
    _deliver(server, from_addr="digest@zapplication.org", message_id="<z1@zapplication.org>", body=load_fixture_text("zapp_digest.txt"))
    _deliver(server, from_addr="newsletter@unrelated.example", message_id="<u1@unrelated.example>", body="Deadline: January 1, 2027")

    # The config flow's check: log in, select, log out.
    read_only = _source(port, mark_seen=False)
    await read_only.async_validate(FakeSession(), _ctx())

    # mark_seen off: both ZAPP events arrive and no flag changes on the server,
    # which requires both SELECT (so SEARCH and FETCH are legal at all) and a
    # BODY.PEEK[] fetch (so reading a message does not mark it as read).
    events = await read_only.async_fetch(FakeSession(), _ctx())
    assert len(events) == 2
    assert all(event.source_event_id.startswith("<z1@zapplication.org>") for event in events)
    assert _inbox_flags(server) == [[], []]

    # mark_seen on: the same events, and only the matched message gains \Seen.
    marking = _source(port, mark_seen=True)
    events = await marking.async_fetch(FakeSession(), _ctx())
    assert len(events) == 2
    assert _inbox_flags(server) == [[SEEN], []]
