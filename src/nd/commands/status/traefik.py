"""Read the public URLs a service advertises through Traefik tags."""

import re

from nd.ui.links import is_hostname

_ROUTER_KEY = re.compile(r"traefik\.http\.routers\.(?P<router>[^.]+)\.(?P<setting>.+)")
# Traefik also accepts matcher names in lowercase and uppercase
_HOST_MATCHER = re.compile(r"(?<!\w)(?P<negation>!\s*)?(?:Host|host|HOST)\((?P<hosts>[^)]*)\)")
# A quoted argument, the start of a negated group, or any other character
_RULE_TOKEN = re.compile(r"""`[^`]*`|"[^"]*"|!\s*\(|.""", re.DOTALL)
_HOST_QUOTES = ' `"'


def traefik_urls(tags: list[str]) -> list[str]:
    """Return the URLs that Traefik host rules in ``tags`` route to the service.

    Use it to show where a service is reachable. A URL is ``https`` when its router has
    TLS configured, otherwise ``http``. Negated hosts and groups, regular-expression
    rules, and TCP rules are skipped. A host is used only when
    ``is_hostname`` accepts it, because tags are untrusted cluster text. URLs keep tag
    order and appear once.

    Args:
        tags: The service's tags.

    Returns:
        list[str]: The URLs, empty when no usable host rule is found.
    """
    rules: list[tuple[str, str]] = []
    tls_routers: set[str] = set()

    for tag in tags:
        key, _, value = tag.partition("=")
        key = key.strip().lower()
        if key == "traefik.enable" and value.strip().lower() == "false":
            return []

        match = _ROUTER_KEY.fullmatch(key)
        if match is None:
            continue
        router, setting = match["router"], match["setting"]
        if setting == "rule":
            rules.append((router, value))
        elif setting.startswith("tls.") or (setting == "tls" and value.strip().lower() != "false"):
            tls_routers.add(router)

    urls: list[str] = []
    for router, rule in rules:
        scheme = "https" if router in tls_routers else "http"
        for host in _positive_hosts(rule):
            url = f"{scheme}://{host}"
            if url not in urls:
                urls.append(url)
    return urls


def _without_negated_groups(rule: str) -> str:
    """Cut each ``!(...)`` out of a rule; an unclosed one is cut to the end of the rule."""
    kept: list[str] = []
    depth = 0
    for part in _RULE_TOKEN.findall(rule):
        opens_negated_group = part.startswith("!") and part.endswith("(")
        if opens_negated_group or (depth and part == "("):
            depth += 1
        elif depth and part == ")":
            depth -= 1
        elif not depth:
            kept.append(part)
    return "".join(kept)


def _positive_hosts(rule: str) -> list[str]:
    """Return the valid hostnames a router rule matches, leaving out the negated ones.

    Hostnames ignore case, so they are lowercased to compare equal.
    """
    hosts = (
        raw_host.strip(_HOST_QUOTES)
        for match in _HOST_MATCHER.finditer(_without_negated_groups(rule))
        if match["negation"] is None
        for raw_host in match["hosts"].split(",")
    )
    # Lowercase after the check, because lower() turns some non-ASCII letters into ASCII ones
    return [host.lower() for host in hosts if is_hostname(host)]
