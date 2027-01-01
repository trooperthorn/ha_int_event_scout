# Design decisions

## 2026-10-08: Minimum Home Assistant is 2026.10.0, schemas use probatio

Core 2026.10 types flow, service and websocket schemas as probatio, so the
voluptuous schemas failed mypy (developer blog 2026-09-30, "Probatio is our
validation engine"). The integration now imports `probatio` directly, as core
does; runtime behavior is unchanged because core has validated with probatio
since 2026.9. The suite runs on core 2026.10.0 and `hacs.json` follows the
tested core. "Today" now comes from `dt_util.now()` (Home Assistant's
configured time zone) instead of `date.today()`/`datetime.now()` (the host's,
usually UTC in a container), and the test suite pins today to 2026-09-20 so the
fixed fixture dates stay inside the horizon. Rejected: aliasing `probatio as
vol`, which core's lint config bans.

## 2026-11-23: pyjwt and cryptography come from core, not the manifest

Core 2026.10 pins `cryptography==50.0.1` and `PyJWT==2.15.1`
(`package_constraints.txt`), and hassfest rejects a custom integration whose
manifest lists a requirement that is a dependency of Home Assistant itself.
The optional-sources branch was written against core 2026.9 and declared
`pyjwt>=2.13.0,<3` and `cryptography>=48.0.1,<49` in `manifest.json`; both are
removed there, so the Meetup source uses whatever core ships. This supersedes
the "declare ranges" note in `docs/design-optional-sources.md`. `aioimaplib` is
not a core dependency and stays in the manifest. `requirements_test.txt` keeps
all three as ranges, with cryptography widened to `<51` so it installs next to
core 2026.10.

## 2026-12-07: Minimum Home Assistant is 2026.12.0, tests run on pytest-homeassistant

The community `pytest-homeassistant-custom-component` harness stopped at
0.13.375, which pins core 2026.10.4, so it cannot test a later core. Core now
publishes its own harness, `pytest-homeassistant`, from
`packages/pytest-homeassistant` with the same version number as core, and each
release on PyPI pins `homeassistant` to that version. The suite runs on
`pytest-homeassistant` 2026.12.0, so `requirements_test.txt` no longer pins
`homeassistant` separately, and `hacs.json` follows the tested core under the
2026-10-08 rule above. The harness and core 2026.12 both need Python 3.14.2 or
later, and the CI version step fails unless the installed core and harness
equal the pin on that Python. The `hass` fixture enables custom integrations by
default, so the autouse wrapper that only requested `enable_custom_integrations`
is gone, and `pytest.ini` carries the settings the harness README asks for,
including `-p no:respx`, which lets core install its httpx alias before respx
is imported. Core 2026.12.0 pins `cryptography==50.0.2` and `PyJWT==2.15.1`
(`package_constraints.txt`), both inside the ranges `requirements_test.txt`
already keeps, so those ranges stay. Rejected: keeping the community harness,
which cannot test current core, and installing both packages, which the
harness README forbids because they supply the same fixtures.

## 2026-12-07: An update that reaches no source logs at info, not error

Core 2026.12 adds `UpdateFailedUnreachable`, a subclass of `UpdateFailed`
that the coordinator logs once at info level instead of at error level
(developer blog 2026-11-13, "Log unreachable devices at info level with
UpdateFailedUnreachable"). The coordinator raises it only when every source
failed and every failure was a timeout or a connection error (a failed DNS
lookup, a refused, unreachable or dropped connection), so a network outage no
longer logs an error on every refresh. A failed TLS handshake, certificate
verification included, keeps `UpdateFailed`: the host answered and failed
verification. aiohttp's TLS errors are connection errors and `ssl.SSLError` is
an `OSError`, so the check rules TLS out first, and judges a source's
`SourceValidationError` by its direct cause, the aiohttp error it wrapped. It
looks no deeper: a TLS error after the handshake arrives as a `ClientOSError`
raised from the `ssl.SSLError`, which is a dropped connection and counts as
unreachable. HTTP error statuses, unparsable bodies, misconfigured sources,
and any mix of unreachable and other failures keep `UpdateFailed` as well.
Each failed source still logs its own warning and raises its repair issue, as
before. Rejected: raising `UpdateFailedUnreachable` when only some failures
were unreachable, which would hide a broken feed's error behind an info line.

## 2026-12-07: Marketplace metadata, and why the brands check stays off

The manifest lists the optional `categories` and `connectivity` keys that the
Marketplace browses and filters on (developer blog 2026-10-20, "Integrations
have categories now", and 2026-12-03, "Filter the Marketplace on
connectivity"). `categories` is `productivity_information.calendars_todos`,
because the integration turns calendar feeds and event listings into event
and deadline calendars, as core's `remote_calendar` does, and
`local_services`, because what it scouts is local, city-level information:
festivals, markets, and city open-data listings. `connectivity` is `cloud` and
`network`: Ticketmaster, Eventbrite, Meetup, the Census geocoder, and Socrata
portals are internet services, while ICS feeds, JSON-LD pages, the IMAP
server, and the OSRM server are hosts the user enters, which can be on the
local network. Core's `remote_calendar`, `caldav`, and `imap` list the same
two values.

The README's GitHub-only install text sits between the
`ha-marketplace:exclude` markers and gives the Marketplace path, because
Home Assistant blocks the HACS custom integration from 2026.11
(`marketplace/reference/repository-structure.md`). The HACS action still
skips `brands`: the repository has no `brand/icon.png`, which is artwork only
the owner can supply, and the Marketplace's install checks have no brand check
(`marketplace/reference/validation.md`). Drop the ignore once the icon is
added. The `license` ignore that applied off the default branch is gone,
because the docs do not list `license` among the checks you can skip.

## 2026-12-07: vendor_email selects the folder and fetches with BODY.PEEK[], not EXAMINE

The `vendor_email` source opened its folder with IMAP `EXAMINE` so that the
connection could not modify the mailbox. aioimaplib answers `examine()` with
OK but leaves the connection in the AUTH state; only `select()` moves it to
SELECTED, and aioimaplib accepts SEARCH, FETCH and STORE in no other state
(its `Commands` table, version 2.0.3, which core also pins). Every refresh
therefore failed with "command SEARCH illegal in state AUTH", and the tests
did not notice because their fake client accepted any command in any state.
Two more defects sat behind the first: aioimaplib returns the FETCH literal
as a `bytearray`, which the payload finder skipped because it kept only
`bytes`, and the `RFC822` fetch would have set `\Seen` on every message it
read once the folder was opened read-write. Core's own `imap` integration
does the same: it calls `select()` and fetches with `BODY.PEEK[]`.

The source now selects the folder and fetches each message with
`BODY.PEEK[]`, which returns the same bytes as `RFC822` without setting
`\Seen` (RFC 3501 section 6.4.5). The mailbox is read-only in effect, no
longer by protocol: with `mark_seen` off the source sends no command that
changes a message, and with it on the only write is `STORE +FLAGS (\Seen)`
on a message a parser matched. The STORE response is now checked; a refusal
is logged as a warning that names the message, and the parsed events are
kept because they were read correctly. One side effect of SELECT remains
that a peek fetch cannot avoid: on an IMAP4rev1 server, messages this session is
the first to see lose `\Recent` for later sessions (RFC 3501 section
2.3.2); IMAP4rev2 (RFC 9051) drops that flag. The fake client in
`tests/test_vendor_email.py` now enforces aioimaplib's state machine,
returns the literal as a `bytearray`, and tracks flags, and
`tests/test_vendor_email_mock_server.py` drives the real aioimaplib client
against aioimaplib's own `MockImapServer`, so a fake that drifts from the
library cannot hide this class of failure again. This supersedes "select
the folder read-only" in `docs/design-optional-sources.md` section 2.
Rejected: keeping
`EXAMINE` and sending commands beneath aioimaplib's state check, which
would depend on the library's internal protocol object; and the standard
library's `imaplib`, whose `select(readonly=True)` does send `EXAMINE` but
blocks, so every command would need an executor thread.

## Why the dead or paywalled sources are excluded

Per `docs/research.md` section 1 and 2:

- **Eventbrite discovery** (public event search) ended 2019-12-12 and
  whitelisted creator keys were cut off in 2020. Only the organization-scoped
  endpoint still works, so Eventbrite ships as a curated-organizer source
  (`eventbrite`), never as discovery.
- **PredictHQ, SeatGeek, Yelp Fusion Events, AllEvents.in** are commercial,
  gated behind partner approval, or of unverified current availability, with
  no confirmed free tier. None are viable for a single-household MVP.
- **Meetup** has been GraphQL-only since February 2025 and OAuth client
  creation requires an active Meetup Pro subscription. Left as a phase 2 item
  in `docs/unverified.md`, not built, because it is a real recurring cost
  Sean has not committed to.
- **Facebook and Meta Events** are effectively unavailable: public event
  search was removed and the Events API permission is no longer granted.
  This is a genuine coverage ceiling, called out in the README, not a gap
  this integration can close.
- **ZAPP, FestivalNet, Sunshine Artist** are the best sources for vendor
  application data but have no public API and (for FestivalNet and Sunshine
  Artist) are paywalled. Scraping a paywalled member area was explicitly
  ruled a non-goal in `docs/design.md` section 1. ZAPP's weekly digest email
  is a terms-clean path (IMAP ingestion) but is phase 2 work, not build here.

## Why no BeautifulSoup

The only HTML parsing this integration needs is: collecting the text content
of `<script type="application/ld+json">` blocks (`sources/jsonld.py`), and
extracting visible text from a vendor page to search for deadline and fee
patterns (`vendor.py`). Both are done with the standard library's
`html.parser.HTMLParser`, the same approach the Catholic Calendar repository
uses for its own text extraction. Adding BeautifulSoup would be a dependency
for a job two small, auditable parser subclasses already do, and
`manifest.json` requirements should stay to what genuinely is not standard
library plus what core already ships (`ical`, `aiohttp`).

## Why difflib instead of a fuzzy-matching library

`dedup.py` needs one thing: a similarity ratio between two normalized event
titles, used only to decide whether two candidate events in the same
blocking group are the same event. `difflib.SequenceMatcher.ratio()` on a
token-sorted, stopword-stripped string does this well enough at the scale of
a few hundred events per refresh, and it ships in every Python install. A
dedicated library (rapidfuzz, fuzzywuzzy) would add a compiled dependency for
a comparison this integration only runs during deduplication, not on a hot
path, and design.md section 6 specifies this approach directly.

## Why `ical` is a range, not a pin

`check_stale.py` flags `ical>=14.1.1,<15` in `manifest.json` as an
unpinned requirement (review-level, not structural). This is intentional and
matches design.md section 12: `ical==14.1.1` is what core's own
`local_calendar` and `remote_calendar` pin in 2026.9.2, but `ical` is not
listed in core's `package_constraints.txt`, so a custom integration pinning
the exact same version core happens to use today would break the next time
core moves to `ical` 14.2 or 14.3 while this integration's own release
cadence lags behind it. A `<15` range accepts any compatible 14.x release
without requiring a manifest bump merely to track a dependency core already
manages independently.

2027-01-01: the range is now `ical>=14.1.1,<17`. Core moved to `ical==16.0.0`
and hassfest rejects a requirement that cannot be met alongside it, so the
`<15` cap failed validation. The lower bound stays so Home Assistant releases
that still ship 14.x install unchanged. The integration uses only
`IcsCalendarStream.calendar_from_ics`, `CalendarParseError` and
`calendar.timeline.overlapping`, all of which behave the same in 16.1.0.

## Why the vendor probe is opt-in and narrow

`vendor.py`'s `probe_vendor_pages` only runs when a `jsonld` source has
`vendor_probe` enabled, only requests four fixed candidate paths
(`/vendors`, `/vendor-application`, `/exhibitors`, `/apply`), and honors
`robots.txt` disallow rules for `User-agent: *` before requesting any of
them. This keeps the integration's own network footprint small, predictable,
and easy to explain in `SECURITY.md`, at the cost of missing vendor pages at
paths outside that fixed list; `docs/sources.md` documents the limitation.

## Why the US Census geocoder for county resolution

`docs/design-area-filter.md` section 1 requires that county never be
guessed from a city name. The US Census Bureau's geocoder
(`geocoding.geo.census.gov`) resolves coordinates to their containing
county, is free, requires no API key, and is authoritative for US
addresses because it is the source the Census Bureau itself uses for
geography assignment. Its coverage is United States only, which is an
acceptable limit for a household in Texas and is called out in the README.
Every resolved coordinate is cached forever in the Store (`county_cache`,
rounded to three decimal places, about 100 meters), so a given event is
geocoded once across its lifetime, not once per refresh.

## Why OSRM's table service for routed distance

The routed distance tier (`geo.py: OSRMClient`) uses OSRM's `/table`
endpoint rather than repeated `/route` calls. The table service accepts one
origin and many destinations in a single request and returns a full
distance and duration matrix, so a refresh with a few hundred candidate
events costs one HTTP request per batch of 50 destinations instead of one
request per event. OSRM is also the only router with a public,
no-registration demo server (`router.project-osrm.org`), which keeps the
routed tier usable without asking Sean to run infrastructure before trying
it, provided the demo's lack of an availability guarantee is documented
(README, `docs/unverified.md`) and every routed failure falls back to the
estimate tier rather than failing the refresh.

## Why the estimate tier is the default

`distance_metric` defaults to `straight_line`, and even the driving metrics
never call OSRM unless `osrm_url` is explicitly set. A straight-line
distance, or a road-factor estimate of it, requires no network call at all,
so the area filter always works, even with no OSRM server configured and
even when a self-hosted one is temporarily down. Making a routed lookup the
default would mean the area filter's behavior for every user without an
OSRM server depends on the public demo's availability, which
`docs/design-area-filter.md` explicitly says carries no service guarantee.
Every estimated figure is labeled `estimated` (calendar descriptions,
sensor attributes, diagnostics) so the estimate is never presented as a
measured fact.

## Legacy radius_miles seeding excludes coordinate-less events by default

Because `distance_limit` seeds itself from the existing `radius_miles` hub
data key (default 50) when no area options have been set, an upgraded hub
has the distance criterion enabled out of the box. Per
`docs/design-area-filter.md` section 1, an event with no coordinates cannot
be distance- or county-filtered, so with only the seeded distance criterion
enabled and no cities configured, such an event (for example, a `manual`
source city birthday, which never carries coordinates) is excluded rather
than passed through unfiltered as it was before this feature. This is a
real behavior change on upgrade, not an incidental side effect: anyone
relying on coordinate-less sources should add at least one city to
`cities`, or set `distance_limit` to `0`, to keep those events included.
The README's "Choosing an area" section and this note are how that trade-off
is surfaced; there is no way to make "match nothing extra by default" and
"seed the existing radius as a working distance filter" both true at once.

## Manual events always pass the area filter; include_unlocated controls the rest

PR #10's first cut excluded any coordinate-less event once a county or
distance criterion was enabled, with no way to opt back in except adding a
matching city. Two problems: a `manual` source event (a city birthday, a
known recurring festival) is user curated, entered by hand specifically
because Sean wants to see it, and should never be silently dropped by a
filter meant for automatically discovered events. And for every other
source, defaulting to "excluded" on upgrade was a worse default than
"included, but counted" (`excluded_counts.no_coordinates`), since most
households would rather see an event they have to double check than lose it
without noticing. `area.py: AreaFilter.decide` now special-cases
`source_kind == "manual"` to always include, and adds `include_unlocated`
(default `True`) for every other source: on, a coordinate-less event is
always included; off, it is excluded and counted, unless the city criterion
is enabled and the event's city matches, which is always honored regardless
of `include_unlocated` since city needs no coordinates to test.

## Release versioning

`manifest.json` versions are CalVer, `YYYY.MM.DD.N`, and `scripts/release_config.py`'s
`CALVER_RE` requires the daily counter `N` to start at `1`, not `0`; a
placeholder of `.0` fails release with "Invalid release version". Once the
release App's credentials are set on this repository, the Prepare release
workflow will own bumping this counter on every release day; until then it
is set by hand and must start at `1`.

## Why Meetup uses the JWT (server to server) OAuth flow

Meetup's GraphQL API supports two OAuth flows for a server-side integration:
an authorization-code flow that needs a human to click through a consent
screen (and refresh a token that expires), and a JWT (server to server)
flow where a registered OAuth client signs its own short-lived assertion
and exchanges it for an access token with no human interaction, ever. Event
Scout's coordinator refreshes on a schedule with no one watching, so only
the JWT flow works unattended; the authorization-code flow would eventually
fail silently the first time its refresh token expired or was revoked. The
cost is that creating a JWT OAuth client requires an active Meetup Pro
subscription (`docs/decisions.md`, "dead or paywalled sources" above), a
real recurring cost the README states plainly. The integration never asks
for a Meetup account password; the private key it does ask for is scoped to
one OAuth client that can be revoked independently of the Meetup account.

## Why the vendor_email source is IMAP, read-only, and TLS-only

ZAPP and FestivalNet have no public API and scraping their paywalled member
areas is a non-goal (`docs/design.md` section 1, and the "dead or
paywalled sources" note above). Both vendors already email their deadline
digests to members who ask for them, so reading that mail the member
already receives, in a mailbox the member already controls, is the one
terms-clean path to that data. `sources/vendor_email.py` connects with
`aioimaplib` over TLS only (no STARTTLS or plaintext option, since the
credentials on the wire are the member's real mailbox login), selects the
configured folder with IMAP `SELECT`, and fetches each message with
`BODY.PEEK[]` so that reading it never marks it as read. The mailbox is
read-only in effect: the only write path the source has at all is an
explicit `STORE +FLAGS (\Seen)` call, gated behind `mark_seen`, which
defaults off. Nothing is ever deleted, moved, or copied. The source first
used `EXAMINE` so that the protocol itself would forbid writes, but
aioimaplib allows no search after `EXAMINE`; see the 2026-12-07 entry
above. The README recommends a dedicated app password specifically so a
compromise of Event Scout's stored credential can be revoked without
touching the member's real account password.

## Why the vendor_email parsers tolerate mismatch instead of raising

`sources/vendor_email_parsers.py`'s `zapp`, `festivalnet`, and `generic`
parsers were written from the vendors' own help-page descriptions of their
digest layout, not from a real captured email, because no ZAPP or
FestivalNet membership was available at build time
(`docs/unverified.md`). A layout description is not a guarantee: vendors
change their templates, and Home Assistant users who do have a real mailbox
will see real mail whose exact wording drifts from this design doc over
time. If a parser raised on a line it didn't expect, one unexpected email
would take down the entire `vendor_email` source's refresh (every other
message in the same fetch, every other source's own refresh is unaffected
either way per the coordinator's per-source isolation, but this source's
own events for that cycle would be lost). Instead, every parser is written
to fail closed: no match returns an empty list, a match is only ever a net
addition, and the source logs the miss once at debug level
(`sources/vendor_email.py`) so the gap is diagnosable without being fatal.

## Why no paid routing API

A paid routing API (Google Distance Matrix, Mapbox, HERE) would give exact
driving distances without asking Sean to run OSRM himself, but it would
also mean the area filter, a feature meant to run unattended on a schedule,
depends on a billed, keyed, rate-limited third-party service by default.
That contradicts `docs/design.md`'s own non-goal list, which already
excludes paid APIs wherever a free path exists, and the two free tiers
(no-network estimate, self-hosted or demo OSRM) cover the stated
requirement well enough for a single household's use.
