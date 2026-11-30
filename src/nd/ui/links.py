"""Rich hyperlinks into the Nomad web UI."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote

from nd.ui.text import untrusted_markup

if TYPE_CHECKING:
    from pathlib import Path


class WebUi:
    """Builds Rich hyperlinks into the Nomad web UI for one base URL.

    Bind it to a base URL (``NomadConfig.ui_base``) once, then build job and node
    links by id without re-threading the base through every call site. Pass labels as
    plain text: each helper escapes the label and percent-encodes the ID, so markup
    characters from the cluster show literally and cannot end the link early.
    """

    def __init__(self, base: str) -> None:
        self._base = base

    def job(self, job_id: str, label: str) -> str:
        """Wrap plain-text ``label``, escaped, in a Rich link to the job's web UI page."""
        return (
            f"[link={self._base}/ui/jobs/{quote(job_id, safe='')}]{untrusted_markup(label)}[/link]"
        )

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
