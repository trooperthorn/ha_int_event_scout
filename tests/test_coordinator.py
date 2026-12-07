"""Tests for coordinator.py."""

from __future__ import annotations

import errno
import logging
import socket
import ssl
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import aiohttp
import pytest
from homeassistant.helpers.update_coordinator import UpdateFailed, UpdateFailedUnreachable
from pytest_homeassistant.common import MockConfigEntry

from custom_components.event_scout.const import DOMAIN, LOGGER
from custom_components.event_scout.coordinator import EventScoutCoordinator
from custom_components.event_scout.sources.vendor_email import VendorEmailSource
from tests.fake_session import FakeResponse

SESSION_PATCH = "custom_components.event_scout.coordinator.async_get_clientsession"
ICS_A = "https://calendar.example.com/a.ics"
ICS_B = "https://feeds.example.org/b.ics"
# aiohttp's connector errors read only these fields of the connection key.
_CONN_KEY = SimpleNamespace(host="calendar.example.com", port=443, is_ssl=True, ssl=True)


async def test_coordinator_marks_source_failure_without_failing_others(hass) -> None:  # noqa: ANN001
    # distance_limit=0 disables the area filter's distance criterion so this
    # test isn't affected by the legacy radius_miles seeding (coordinate-less
    # manual events only match by city otherwise; see area.py and
    # docs/design-area-filter.md section 1).
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="loc", data={"name": "Loc", "horizon_days": 90, "radius_miles": 50}, options={"distance_limit": 0}
    )
    entry.add_to_hass(hass)
    entry.runtime_data = None

    coordinator = EventScoutCoordinator(hass, entry, update_interval=timedelta(hours=6))
    await coordinator._async_setup()

    good_day = date.today() + timedelta(days=10)
    entry.subentries = {
        "sub1": _FakeSubentry("source", {"source_kind": "manual", "title": "Bad", "month": "1"}, "Bad manual"),
        "sub2": _FakeSubentry(
            "source",
            {"source_kind": "manual", "title": "Good Event", "month": good_day.month, "day": good_day.day},
            "Good manual",
        ),
    }

    with patch.object(hass.config, "latitude", 30.0), patch.object(hass.config, "longitude", -97.0):
        data = await coordinator._async_update_data()

    assert data.source_status["sub1"].ok is False
    assert data.source_status["sub2"].ok is True
    assert len(data.events) == 1


async def test_coordinator_raises_update_failed_when_every_source_fails(hass) -> None:  # noqa: ANN001
    entry = MockConfigEntry(domain=DOMAIN, unique_id="loc-fail", data={"name": "LocFail", "horizon_days": 90, "radius_miles": 50})
    entry.add_to_hass(hass)

    coordinator = EventScoutCoordinator(hass, entry, update_interval=timedelta(hours=6))
    await coordinator._async_setup()

    entry.subentries = {
        "sub1": _FakeSubentry("source", {"source_kind": "manual", "title": "Bad", "month": "1"}, "Bad manual"),
    }

    with pytest.raises(UpdateFailed) as excinfo:
        await coordinator._async_update_data()
    # A misconfigured source is not an unreachable one.
    assert not isinstance(excinfo.value, UpdateFailedUnreachable)


async def test_coordinator_raises_unreachable_when_no_source_can_be_reached(hass) -> None:  # noqa: ANN001
    coordinator, entry = await _coordinator(hass, "loc-offline")
    entry.subentries = {
        "sub1": _FakeSubentry("source", {"source_kind": "ics", "url": ICS_A}, "DNS failure"),
        "sub2": _FakeSubentry("source", {"source_kind": "ics", "url": ICS_B}, "Timeout"),
        "sub3": _FakeSubentry("source", _vendor_email_data(), "Network down"),
    }
    session = _ScriptedSession({ICS_A: _dns_error(), ICS_B: TimeoutError()})
    imap_error = OSError(errno.ENETUNREACH, "Network is unreachable")

    with (
        patch(SESSION_PATCH, return_value=session),
        patch.object(VendorEmailSource, "client_factory", staticmethod(lambda server, port: _FailingImapClient(imap_error))),
        pytest.raises(UpdateFailedUnreachable),
    ):
        await coordinator._async_update_data()


async def test_coordinator_treats_a_tls_error_after_the_handshake_as_unreachable(hass) -> None:  # noqa: ANN001
    coordinator, entry = await _coordinator(hass, "loc-tls-dropped")
    entry.subentries = {"sub1": _FakeSubentry("source", {"source_kind": "ics", "url": ICS_A}, "Feed")}

    with patch(SESSION_PATCH, return_value=_ScriptedSession({ICS_A: _dropped_tls_connection()})), pytest.raises(UpdateFailedUnreachable):
        await coordinator._async_update_data()


@pytest.mark.parametrize(
    "make_outcomes",
    [
        pytest.param(lambda: {ICS_A: FakeResponse(status=500)}, id="http-error-status"),
        pytest.param(lambda: {ICS_A: _certificate_error()}, id="certificate-failure"),
        pytest.param(lambda: {ICS_A: _dns_error(), ICS_B: FakeResponse(status=500)}, id="unreachable-and-http-error"),
    ],
)
async def test_coordinator_keeps_update_failed_when_a_host_answered(hass, make_outcomes) -> None:  # noqa: ANN001
    coordinator, entry = await _coordinator(hass, "loc-answered")
    outcomes = make_outcomes()
    entry.subentries = {f"sub{i}": _FakeSubentry("source", {"source_kind": "ics", "url": url}, f"Feed {i}") for i, url in enumerate(outcomes, 1)}

    with patch(SESSION_PATCH, return_value=_ScriptedSession(outcomes)), pytest.raises(UpdateFailed) as excinfo:
        await coordinator._async_update_data()
    assert not isinstance(excinfo.value, UpdateFailedUnreachable)


async def test_coordinator_keeps_update_failed_for_an_imap_certificate_failure(hass) -> None:  # noqa: ANN001
    coordinator, entry = await _coordinator(hass, "loc-imap-tls")
    entry.subentries = {"sub1": _FakeSubentry("source", _vendor_email_data(), "Vendor mail")}
    # aioimaplib raises the bare ssl error from the handshake; it is an OSError.
    tls_error = ssl.SSLCertVerificationError(1, "certificate verify failed: unable to get local issuer certificate")

    with (
        patch.object(VendorEmailSource, "client_factory", staticmethod(lambda server, port: _FailingImapClient(tls_error))),
        pytest.raises(UpdateFailed) as excinfo,
    ):
        await coordinator._async_update_data()
    assert not isinstance(excinfo.value, UpdateFailedUnreachable)


async def test_unreachable_sources_log_once_at_info(hass, caplog) -> None:  # noqa: ANN001
    coordinator, entry = await _coordinator(hass, "loc-offline-log")
    entry.subentries = {"sub1": _FakeSubentry("source", {"source_kind": "ics", "url": ICS_A}, "Feed")}
    caplog.set_level(logging.INFO)

    with patch(SESSION_PATCH, return_value=_ScriptedSession({ICS_A: _dns_error()})):
        await coordinator.async_refresh()
        await coordinator.async_refresh()

    assert coordinator.last_update_success is False
    assert isinstance(coordinator.last_exception, UpdateFailedUnreachable)
    unavailable = [r for r in _records(caplog, logging.INFO) if "is unavailable" in r.getMessage()]
    assert len(unavailable) == 1
    assert _records(caplog, logging.ERROR) == []


async def test_certificate_failure_still_logs_at_error(hass, caplog) -> None:  # noqa: ANN001
    coordinator, entry = await _coordinator(hass, "loc-tls-log")
    entry.subentries = {"sub1": _FakeSubentry("source", {"source_kind": "ics", "url": ICS_A}, "Feed")}
    caplog.set_level(logging.INFO)

    with patch(SESSION_PATCH, return_value=_ScriptedSession({ICS_A: _certificate_error()})):
        await coordinator.async_refresh()

    assert coordinator.last_update_success is False
    assert not isinstance(coordinator.last_exception, UpdateFailedUnreachable)
    errors = _records(caplog, logging.ERROR)
    assert len(errors) == 1
    assert "Every configured source failed" in errors[0].getMessage()
    assert not [r for r in _records(caplog, logging.INFO) if "is unavailable" in r.getMessage()]


async def test_coordinator_applies_heuristic_vendor_when_no_explicit(hass) -> None:  # noqa: ANN001
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="loc2", data={"name": "Loc2", "horizon_days": 120, "radius_miles": 50}, options={"distance_limit": 0}
    )
    entry.add_to_hass(hass)

    coordinator = EventScoutCoordinator(hass, entry, update_interval=timedelta(hours=6))
    await coordinator._async_setup()

    target_day = date.today() + timedelta(days=30)
    entry.subentries = {
        "sub1": _FakeSubentry(
            "source",
            {"source_kind": "manual", "title": "Local Fest", "category": "festival", "month": target_day.month, "day": target_day.day},
            "Local Fest",
        ),
    }

    data = await coordinator._async_update_data()
    assert len(data.events) == 1
    event = data.events[0]
    assert event.vendor is not None
    assert event.vendor.origin in ("heuristic", "manual")


class _FakeSubentry:
    """Minimal stand-in for a ConfigSubentry, just what the coordinator reads."""

    def __init__(self, subentry_type: str, data: dict, title: str) -> None:
        """Store the fields the coordinator uses."""
        self.subentry_type = subentry_type
        self.data = data
        self.title = title


async def _coordinator(hass, unique_id: str) -> tuple[EventScoutCoordinator, MockConfigEntry]:  # noqa: ANN001
    entry = MockConfigEntry(domain=DOMAIN, unique_id=unique_id, data={"name": unique_id, "horizon_days": 90, "radius_miles": 50})
    entry.add_to_hass(hass)
    coordinator = EventScoutCoordinator(hass, entry, update_interval=timedelta(hours=6))
    await coordinator._async_setup()
    return coordinator, entry


def _records(caplog: pytest.LogCaptureFixture, level: int) -> list[logging.LogRecord]:
    """Return the integration's log records at exactly this level."""
    return [r for r in caplog.records if r.name == LOGGER.name and r.levelno == level]


def _vendor_email_data() -> dict[str, Any]:
    return {
        "source_kind": "vendor_email",
        "server": "imap.example.com",
        "port": 993,
        "username": "user@example.com",
        "password": "app-password",
        "senders": ["zapplication.org"],
    }


def _dns_error() -> aiohttp.ClientConnectorDNSError:
    return aiohttp.ClientConnectorDNSError(_CONN_KEY, socket.gaierror(socket.EAI_NONAME, "Name or service not known"))


def _certificate_error() -> aiohttp.ClientConnectorCertificateError:
    return aiohttp.ClientConnectorCertificateError(
        _CONN_KEY, ssl.SSLCertVerificationError(1, "certificate verify failed: unable to get local issuer certificate")
    )


def _dropped_tls_connection() -> aiohttp.ClientOSError:
    """A TLS error after the handshake: aiohttp's connection_lost raises ClientOSError from the ssl.SSLError."""
    tls_error = ssl.SSLError(1, "[SSL: DECRYPTION_FAILED_OR_BAD_RECORD_MAC] decryption failed or bad record mac")
    error = aiohttp.ClientOSError(*tls_error.args)
    error.__cause__ = tls_error
    return error


class _RaisingRequest:
    """What session.get returns when the request fails: aiohttp raises on entering the context."""

    def __init__(self, error: Exception) -> None:
        """Store the error to raise."""
        self.error = error

    async def __aenter__(self) -> None:
        """Raise the stored error, as aiohttp does when it cannot complete the request."""
        raise self.error

    async def __aexit__(self, *exc_info: object) -> None:
        """No cleanup needed."""


class _ScriptedSession:
    """A stand-in for aiohttp.ClientSession: each URL either raises an error or returns a FakeResponse."""

    def __init__(self, outcomes: dict[str, Exception | FakeResponse]) -> None:
        """Store the outcome for each URL."""
        self.outcomes = outcomes

    def get(self, url: str, **kwargs: Any) -> FakeResponse | _RaisingRequest:
        """Return the response, or a request that raises, for this URL."""
        outcome = self.outcomes[str(url)]
        return outcome if isinstance(outcome, FakeResponse) else _RaisingRequest(outcome)


class _FailingImapClient:
    """A stand-in for aioimaplib.IMAP4_SSL whose connection fails before the server says hello."""

    def __init__(self, error: Exception) -> None:
        """Store the error the handshake raises."""
        self.error = error

    async def wait_hello_from_server(self) -> None:
        """Raise like aioimaplib does when the connection or the TLS handshake fails."""
        raise self.error
