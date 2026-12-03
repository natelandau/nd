"""Rich hyperlinks into the Nomad web UI."""

from __future__ import annotations

import ipaddress
import re
from typing import TYPE_CHECKING
from urllib.parse import quote

from rich.style import Style
from rich.text import Text

from nd.ui.text import strip_terminal_controls, untrusted_markup

if TYPE_CHECKING:
    from pathlib import Path

_HOSTNAME_LABEL = r"[a-z0-9](?:[a-z0-9_-]*[a-z0-9])?"
# ASCII, because ignoring case alone also accepts non-ASCII letters that fold to k and s
_HOSTNAME_PATTERN = re.compile(
    rf"{_HOSTNAME_LABEL}(?:\.{_HOSTNAME_LABEL})*", re.ASCII | re.IGNORECASE
)
_HTTPS_PORT = 443


class WebUi:
    """Builds Rich hyperlinks into the Nomad web UI for one base URL.

    Bind it to a base URL (``NomadConfig.ui_base``) once, then build job and node
    links by id without re-threading the base through every call site. Pass labels as
    plain text: each helper escapes the label and percent-encodes the ID, so markup
    characters from the cluster show literally and cannot end the link early.
    """

    def __init__(self, base: str) -> None:
        self._base = base

    def job(self, job_id: str, label: str, *, namespace: str | None) -> str:
        """Wrap plain-text ``label``, escaped, in a Rich link to the job's web UI page.

        Pass None as ``namespace`` only when it is unknown: the web UI then looks for the
        job in the ``default`` namespace.
        """
        page = quote(job_id, safe="")
        if namespace is not None:
            page = f"{page}@{quote(namespace, safe='')}"
        return f"[link={self._base}/ui/jobs/{page}]{untrusted_markup(label)}[/link]"

    def node(self, node_id: str, label: str) -> str:
        """Wrap plain-text ``label``, escaped, in a Rich link to the client node's web UI page."""
        return (
            f"[link={self._base}/ui/clients/{quote(node_id, safe='')}]"
            f"{untrusted_markup(label)}[/link]"
        )


def file_link(path: Path, label: str) -> str:
    """Wrap ``label`` in a Rich link that opens ``path`` from a terminal that supports links.

    Args:
        path: The file's path; a relative path resolves against the working directory.
        label: Text to show, already escaped for Rich markup.

    Returns:
        str: The label as Rich link markup.
    """
    return f"[link={path.absolute().as_uri()}]{label}[/link]"


def is_hostname(value: str) -> bool:
    """Return whether ``value`` is a hostname: labels of ASCII letters and digits joined by dots.

    A label can also hold hyphens and underscores, but not at its edges.
    Use it to decide if a cluster-supplied host is safe to put in a link target.

    Args:
        value: The candidate host.

    Returns:
        bool: True when the whole value is a hostname.
    """
    return _HOSTNAME_PATTERN.fullmatch(value) is not None


def _linked_text(label: str, *, url: str) -> Text:
    # A style on the whole Text also covers the padding that fills a table cell or panel line
    return Text().append(label, style=Style(link=url))


def url_link(url: str) -> Text:
    """Return ``url`` as clickable text, with terminal control characters removed.

    The result is a ``Text`` rather than markup, so brackets in the URL, such as an
    IPv6 address, display literally and cannot end the link early.

    Args:
        url: The URL to show and open.

    Returns:
        Text: The linked URL.
    """
    clean_url = strip_terminal_controls(url)
    return _linked_text(clean_url, url=clean_url)


def address_link(host: str, port: int) -> Text:
    """Return ``host:port`` as clickable text that opens ``http://host:port``.

    Port 443 links with ``https``. IPv6 addresses show and link in brackets. A host
    that is neither an IP address nor a valid hostname, and any IPv6 address with a
    scope id, is shown without a link.

    Args:
        host: The IP address or hostname, as the cluster supplied it.
        port: The port on the host.

    Returns:
        Text: The address, linked when the host is safe in a URL.
    """
    try:
        ip_address = ipaddress.ip_address(host)
    except ValueError:
        is_ipv6 = False
        is_linkable = is_hostname(host)
    else:
        is_ipv6 = isinstance(ip_address, ipaddress.IPv6Address)
        # A scope id (fe80::1%eth0) is invalid in a URL host and can carry arbitrary text
        is_linkable = not (is_ipv6 and "%" in host)

    clean_host = strip_terminal_controls(host)
    label = f"[{clean_host}]:{port}" if is_ipv6 else f"{clean_host}:{port}"
    if not is_linkable:
        return Text(label)
    scheme = "https" if port == _HTTPS_PORT else "http"
    return _linked_text(label, url=f"{scheme}://{label}")
