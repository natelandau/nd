"""Tests for the WebUi hyperlink builder."""

from __future__ import annotations

import functools
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from rich.console import Console
from rich.style import Style
from rich.text import Text

from nd.ui.links import WebUi, address_link, file_link, is_hostname, url_link

if TYPE_CHECKING:
    from collections.abc import Callable


def _link_target(text: Text) -> str | None:
    """Read the URL that the first character of a text opens, or None when it opens nothing."""
    return text.get_style_at_offset(Console(), 0).link


def test_webui_job_links_jobs_route() -> None:
    """Verify a job link points at the Nomad jobs UI route and wraps the label."""
    # Given a WebUi bound to a base URL
    web = WebUi("http://192.0.2.95:4646")

    # When building a job link
    markup = web.job(job_id="jackett", label="Jackett", namespace=None)

    # Then it is Rich link markup targeting the jobs route
    assert markup == "[link=http://192.0.2.95:4646/ui/jobs/jackett]Jackett[/link]"


def test_webui_job_links_namespace() -> None:
    """Verify a job link names its namespace, which the web UI otherwise takes as default."""
    # Given a WebUi bound to a base URL
    web = WebUi("http://192.0.2.95:4646")

    # When building a link to a job in a namespace
    markup = web.job(job_id="a/b", label="b", namespace="apps")

    # Then the route holds the encoded ID and the namespace
    assert markup == "[link=http://192.0.2.95:4646/ui/jobs/a%2Fb@apps]b[/link]"


def test_webui_node_links_clients_route() -> None:
    """Verify a node link points at the Nomad clients UI route and wraps the label."""
    # Given a WebUi bound to a base URL
    web = WebUi("https://nomad.example.org")

    # When building a node link
    markup = web.node(node_id="ebd78455", label="worker-1")

    # Then it is Rich link markup targeting the clients route
    assert markup == "[link=https://nomad.example.org/ui/clients/ebd78455]worker-1[/link]"


@pytest.mark.parametrize(
    ("build", "route"),
    [
        pytest.param(functools.partial(WebUi.job, namespace=None), "jobs", id="job"),
        pytest.param(WebUi.node, "clients", id="node"),
    ],
)
def test_webui_link_shows_markup_characters_literally(
    build: Callable[[WebUi, str, str], str], route: str
) -> None:
    """Verify markup characters in the ID and label neither break the link nor style the label."""
    # Given a WebUi, and an ID and a label holding markup characters
    web = WebUi("http://nomad:4646")

    # When building a link and parsing it as Rich markup
    rendered = Text.from_markup(build(web, "a]b [x", "[red]x"))

    # Then the label shows literally and the link targets the percent-encoded ID
    assert rendered.plain == "[red]x"
    link = Style.parse(str(rendered.spans[0].style)).link
    assert link == f"http://nomad:4646/ui/{route}/a%5Db%20%5Bx"


def test_file_link_resolves_relative_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify a relative job file path links to its absolute file URI."""
    # Given a working directory and a path relative to it
    monkeypatch.chdir(tmp_path)

    # When building a file link
    markup = file_link(Path("jobs/web.hcl"), "web.hcl")

    # Then it links to the absolute file
    assert markup == f"[link={(tmp_path / 'jobs/web.hcl').as_uri()}]web.hcl[/link]"


@pytest.mark.parametrize(
    ("host", "port", "label", "url"),
    [
        pytest.param("192.0.2.6", 29360, "192.0.2.6:29360", "http://192.0.2.6:29360", id="ipv4"),
        pytest.param("192.0.2.6", 443, "192.0.2.6:443", "https://192.0.2.6:443", id="https-port"),
        pytest.param("fd00::1", 80, "[fd00::1]:80", "http://[fd00::1]:80", id="ipv6"),
        pytest.param("nas.lan", 80, "nas.lan:80", "http://nas.lan:80", id="hostname"),
        pytest.param("a/b\x1b[31m", 80, "a/b:80", None, id="unsafe-host-has-no-link"),
        pytest.param("fe80::1%eth0", 80, "[fe80::1%eth0]:80", None, id="scoped-ipv6-has-no-link"),
        pytest.param(
            "fe80::1%\x1b]8;;x\x07", 80, "[fe80::1%]:80", None, id="scoped-ipv6-strips-controls"
        ),
    ],
)
def test_address_link(host: str, port: int, label: str, url: str | None) -> None:
    """Verify an address links to its URL, brackets IPv6, and leaves unsafe hosts unlinked."""
    # Given a host and port from the cluster
    # When building the address link
    link = address_link(host, port)

    # Then the label is plain text and the link target matches the expected URL
    assert link.plain == label
    assert _link_target(link) == url


def test_url_link_links_visible_text_without_markup_parsing() -> None:
    """Verify a URL becomes a link whose text is literal, even with markup characters."""
    # Given a URL containing square brackets and a control sequence
    # When building the link
    link = url_link("http://[fd00::1]:80/[x]\x1b[31m")

    # Then the text is literal with controls removed and the link targets the stripped URL
    assert link.plain == "http://[fd00::1]:80/[x]"
    assert _link_target(link) == "http://[fd00::1]:80/[x]"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("books.example.org", True),
        ("localhost", True),
        ("a b.org", False),
        ("x]y", False),
        ("a_b.org", True),
        ("_a.org", False),
        ("a_.org", False),
        ("-a.org", False),
        # Without ASCII matching, ignoring case accepts these as "k" and "s"
        ("\u212a.org", False),
        ("\u017f.org", False),
        ("a..b", False),
        ("", False),
    ],
)
def test_is_hostname(value: str, expected: bool) -> None:  # noqa: FBT001
    """Verify hostname validation accepts dotted labels and rejects unsafe values."""
    # Given a candidate value
    # When validating it
    # Then only well-formed hostnames pass
    assert is_hostname(value) is expected
