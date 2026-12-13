import difflib
import functools
import logging
import os
import traceback
from collections.abc import Iterator
from typing import Any

import pytest
from vcr import matchers as _vcr_matchers
from vcr.cassette import Cassette
from vcr.config import VCR
from vcr.request import Request as VCRRequest
from vcr.util import read_body as _vcr_read_body

logger = logging.getLogger(__name__)

UNREACHABLE_IP_ADDRESS = "192.0.2.1"  # RFC 5737 TEST-NET-1
IGNORED_HOSTS = [
    "testserver",  # Skip recording any requests to our own server - let them run live
    UNREACHABLE_IP_ADDRESS,  # allow this through VCR in order to be able to test network failure handling
]
ALLOWED_HOSTS: list[str] = []

CUSTOM_IGNORED_HOSTS: tuple[str, ...] = ()

IGNORED_HOSTS.extend(CUSTOM_IGNORED_HOSTS)
if (
    os.name == "nt"
):  # on Windows (in CI), the network calls happen at a lower level socket connection even to our FastAPI test client, and can get automatically blocked. This disables that automatic network guard, which isn't great...but since it's still in place on Linux, any actual problems would hopefully get caught before pushing to CI.
    ALLOWED_HOSTS.extend(["127.0.0.1", "localhost", "::1"])


@pytest.fixture(autouse=True)
def vcr_config() -> dict[str, list[str]]:
    cfg: dict[str, list[str]] = {
        "ignore_hosts": IGNORED_HOSTS,
        "filter_headers": ["User-Agent"],
    }
    if len(ALLOWED_HOSTS) > 0:
        cfg["allowed_hosts"] = ALLOWED_HOSTS
    return cfg


_TEST_BODY_RETURNED = pytest.StashKey[bool]()
_CASSETTE_CHECK_REGISTERED = pytest.StashKey[bool]()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    # Wrapping the test call means the line after the yield runs only when the test body returned: a test that failed, or skipped at runtime, raises out of the yield first.
    yield
    item.stash[_TEST_BODY_RETURNED] = True


def _fail_if_cassette_not_fully_played(node: pytest.Item, cassette: Cassette) -> None:
    # The test failed or skipped at runtime, so it never made all its requests.
    if not node.stash.get(_TEST_BODY_RETURNED, False):
        return
    # A cassette being recorded (record_mode new_episodes or all, or once on a new cassette file): only a replay-only cassette must be fully played.
    if not cassette.write_protected:
        return
    if not cassette.all_played:
        num_recorded = len(cassette)
        num_unplayed = num_recorded - len(cassette.play_counts)
        pytest.fail(
            f"{num_unplayed} of {num_recorded} recorded interactions in cassette {cassette._path} were never replayed. "  # noqa: SLF001 # pyrefly: ignore[unknown-attribute-access] # vcrpy exposes no public accessor for the cassette's path, and leaves _path unannotated
            "Re-record the cassette if the test no longer makes those requests.",
            pytrace=False,
        )


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(fixturedef: pytest.FixtureDef[object], request: pytest.FixtureRequest) -> Iterator[object]:
    # Neither vcrpy nor pytest-recording can fail a test whose cassette holds interactions it never replayed, so a test that stops making a recorded request (e.g. now answers from a cache) would still pass. Requested upstream in https://github.com/kiwicom/pytest-recording/issues/235
    # Registered on pytest-recording's `vcr` fixture right after it opens the cassette, the check runs just before the cassette closes: pytest runs a fixture's finalizers last-in-first-out, and every fixture that requests `vcr` registers its own teardown there later, so the requests all those fixtures make in their teardown have replayed by then.
    fixture_value = yield
    if fixturedef.argname == "vcr" and isinstance(fixture_value, Cassette) and isinstance(request.node, pytest.Item):
        # Only on the first `vcr` fixture to finish setting up, pytest-recording's own: a project's `vcr` override that requests it is set up after it, so the override's teardown (which may still replay requests) runs before this finalizer.
        if not request.node.stash.get(_CASSETTE_CHECK_REGISTERED, False):
            request.node.stash[_CASSETTE_CHECK_REGISTERED] = True
            fixturedef.addfinalizer(functools.partial(_fail_if_cassette_not_fully_played, request.node, fixture_value))
    return fixture_value


def _read_body_as_str(request: VCRRequest) -> str:
    raw = _vcr_read_body(request)
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8")
    return str(raw)


def _logging_body_matcher(r1: VCRRequest, r2: VCRRequest) -> None:
    try:
        _vcr_matchers.body(r1, r2)
    except AssertionError as err:
        tb_frames = traceback.extract_tb(err.__traceback__)
        if (
            len(tb_frames) == 0 or f"{os.sep}vcr{os.sep}" not in tb_frames[-1].filename
        ):  # if the assertion error came from something else in pytest, just rethrow it. Only log the diff if the assertion error came from within VCRpy itself
            raise
        try:
            b1 = _read_body_as_str(r1)
            b2 = _read_body_as_str(r2)
            diff = "\n".join(
                difflib.unified_diff(
                    b2.splitlines(),
                    b1.splitlines(),
                    fromfile="cassette",
                    tofile="actual",
                    lineterm="",
                )
            )
        except Exception:
            logger.exception("Error while logging VCR body mismatch")
            raise err from None  # if there's some failure generating the diff, just raise the original error unchanged
        # TODO: figure out why Body is the only VCRpy matcher that doesn't include an error message of the diff, and see about creating an issue in VCRpy repo itself
        raise AssertionError(f"Request body mismatch:\n{diff}") from err


# Applied to every recording by pytest_recording_configure. A test module that passes its own before_record_response
# through vcr_config replaces that default for its cassettes, so it should call this too.
def drop_unneeded_response_headers(response: dict[str, str | dict[str, Any]]) -> dict[str, str | dict[str, Any]]:  # pyrefly: ignore[explicit-any] # vcrpy hands this callback a recorded response whose sections (status/headers/body) hold different value types
    # None of these response headers matter when a recording is replayed: they describe the transport, the CDN or the
    # rate limit at recording time, and some (a rate limit's source address) identify the machine that recorded it.
    headers_to_filter = (
        "Transfer-Encoding",
        "Connection",
        "Date",
        "Server",
        "Strict-Transport-Security",
        "CF-Ray",
        "CF-Cache-Status",
        "X-Trace-Id",
        "X-Trace-Sampled",
        "RateLimit-Limit",
        "RateLimit-Remaining",
        "RateLimit-Reset",
        "X-RateLimit-Limit",
        "X-RateLimit-Remaining",
        "X-RateLimit-Reset",
        "Docker-RateLimit-Source",
        "X-GitHub-Request-Id",
        "X-GitHub-Edge-Region",
        "X-MSEdge-Ref",
        "X-Cache",
        "X-Ms-Request-Id",
        "X-Ms-Client-Request-Id",
        "X-Ms-Correlation-Request-Id",
        "X-Mcr-Env",
        "X-Mcr-Privacy",
    )
    headers = response["headers"]
    assert isinstance(headers, dict), (
        f"Expected response['headers'] to be a dict, got {type(headers)} with value {headers}"
    )
    # Servers spell header names in any case (Date, date, CF-RAY), and HTTP treats them all as the same header.
    lowercased_headers_to_filter = {header.lower() for header in headers_to_filter}
    for recorded_header in list(headers):
        if recorded_header.lower() in lowercased_headers_to_filter:
            del headers[recorded_header]
    return response


def pytest_recording_configure(
    config: pytest.Config,  # noqa: ARG001 # the config argument MUST be present (even when unused) or pytest-recording throws an error
    vcr: VCR,
):
    vcr.register_matcher("logging_body", _logging_body_matcher)
    vcr.match_on += ("logging_body",)  # body is not included by default, but it seems relevant

    vcr.before_record_response = drop_unneeded_response_headers
