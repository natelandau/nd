"""Tests for reading service URLs from Traefik tags."""

import pytest

from nd.commands.status.traefik import traefik_urls

RULE = "traefik.http.routers.web.rule="


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        pytest.param(
            [RULE + "Host(`a.org`)", "traefik.http.routers.web.tls=true"],
            ["https://a.org"],
            id="tls",
        ),
        pytest.param(
            ["traefik.http.routers.web.tls=true", RULE + "Host(`a.org`)"],
            ["https://a.org"],
            id="tls-before-rule",
        ),
        pytest.param(
            [RULE + "Host(`a.org`)", "traefik.http.routers.web.tls.certresolver=cf"],
            ["https://a.org"],
            id="tls-option",
        ),
        pytest.param(
            [RULE + "Host(`a.org`)", "Traefik.HTTP.Routers.Web.TLS=true"],
            ["https://a.org"],
            id="key-case-insensitive",
        ),
        pytest.param(
            [RULE + "Host(`a.org`)", "traefik.http.routers.web.tls=false"],
            ["http://a.org"],
            id="tls-false",
        ),
        pytest.param(
            [RULE + "Host(`a.org`)", "traefik.http.routers.other.tls=true"],
            ["http://a.org"],
            id="other-router-tls",
        ),
        pytest.param(
            [RULE + "Host(`a.org`) || Host(`b.org`)"],
            ["http://a.org", "http://b.org"],
            id="two-hosts",
        ),
        pytest.param(
            [RULE + "Host(`a.org`, `b.org`)"],
            ["http://a.org", "http://b.org"],
            id="host-list",
        ),
        pytest.param(
            [RULE + "Host(`a.org`) || Host(`a.org`)"],
            ["http://a.org"],
            id="duplicates-removed",
        ),
        pytest.param(
            [RULE + "Host(`a.org`) && PathPrefix(`/x`)"], ["http://a.org"], id="path-ignored"
        ),
        pytest.param(
            [RULE + "Host(`A.org`) || Host(`a.org`)"],
            ["http://a.org"],
            id="duplicates-differ-in-case",
        ),
        pytest.param([RULE + "Host(`\u212a.org`)"], [], id="kelvin-sign-is-not-k"),
        pytest.param([RULE + "host(`a.org`)"], ["http://a.org"], id="lowercase-matcher"),
        pytest.param([RULE + "!HOST(`a.org`)"], [], id="negated-uppercase-matcher"),
        pytest.param([RULE + "Host( `a.org` )"], ["http://a.org"], id="spaced-host"),
        pytest.param([RULE + 'Host("a.org")'], ["http://a.org"], id="double-quoted-host"),
        pytest.param(
            [RULE + "Host(`a.org`)", "traefik.http.routers.web.tls="],
            ["https://a.org"],
            id="tls-empty",
        ),
        pytest.param(
            ["traefik.enable=true", RULE + "Host(`a.org`)"], ["http://a.org"], id="enabled"
        ),
        pytest.param([RULE + "!Host(`a.org`)"], [], id="negated"),
        pytest.param([RULE + "!(Host(`a.org`) || Host(`b.org`))"], [], id="negated-group"),
        pytest.param([RULE + "! (Host(`a.org`))"], [], id="negated-group-spaced"),
        pytest.param([RULE + "! Host(`a.org`)"], [], id="negated-host-spaced"),
        pytest.param(
            [RULE + "Host(`a.org`) && !Host(`b.org`)"],
            ["http://a.org"],
            id="positive-beside-negated-host",
        ),
        pytest.param(
            [RULE + "Host(`a.org`) && ! Host(`b.org`)"],
            ["http://a.org"],
            id="positive-beside-spaced-negated-host",
        ),
        pytest.param(
            [RULE + "Host(`a.org`) && !PathPrefix(`/x`)"],
            ["http://a.org"],
            id="negated-path-beside-host",
        ),
        pytest.param(
            [RULE + "Host(`a.org`) && !(PathPrefix(`/x`) || PathPrefix(`/y`))"],
            ["http://a.org"],
            id="positive-before-negated-group",
        ),
        pytest.param(
            [RULE + "!(Host(`b.org`) || (Path(`/)`) && !(Host(`c.org`)))) && Host(`a.org`)"],
            ["http://a.org"],
            id="positive-after-nested-negated-group",
        ),
        pytest.param(
            [RULE + "Host(`a.org`) && Path(`/!(x`) && Host(`b.org`)"],
            ["http://a.org", "http://b.org"],
            id="negated-group-only-in-quotes",
        ),
        pytest.param([RULE + "!(Host(`a.org`)"], [], id="unclosed-negated-group"),
        pytest.param([RULE + "HostRegexp(`.+`)"], [], id="regexp"),
        pytest.param(["traefik.tcp.routers.ssh.rule=HostSNI(`*`)"], [], id="tcp"),
        pytest.param(["traefik.enable=false", RULE + "Host(`a.org`)"], [], id="disabled"),
        pytest.param([RULE + "Host(`a.org/]x`)"], [], id="invalid-hostname"),
    ],
)
def test_traefik_urls(tags: list[str], expected: list[str]) -> None:
    """Verify URLs come from router Host rules, with https only for routers using TLS."""
    # Given the tags of one service, with its routers' rules and TLS settings
    # When reading the URLs that those routers serve
    urls = traefik_urls(tags)

    # Then each valid host that a rule matches is listed once, in tag order
    assert urls == expected
