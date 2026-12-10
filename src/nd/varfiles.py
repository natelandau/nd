"""Discover and parse Nomad variable spec files from configured directories.

Each item value is decoded to what `nomad var put` stores from the same file. That command
parses spec files with HCL v1, whose strings and heredocs decode differently from HCL2. A file
with a value nd cannot decode with certainty is skipped, with a warning that points to the
``.nv.json`` form.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import hcl2
import msgspec
from lark.exceptions import LarkError
from nclutils import pp

from nd.constants import (
    DEFAULT_NAMESPACE,
    NAMESPACE_PATTERN,
    VARIABLE_FILE_GLOBS,
    VARIABLE_PATH_PATTERN,
)
from nd.hcl import first_block, is_quoted
from nd.jobfiles import find_spec_files
from nd.nomad.config import load_config_directories

if TYPE_CHECKING:
    from pathlib import Path

# python-hcl2 keeps the source text of a string, so the escapes and heredoc markers are decoded
# here, by the HCL v1 rules `nomad var put` parses spec files with
_HEREDOC_RE = re.compile(
    r"<<(?P<indent>-?)(?P<marker>\w+)\n(?:(?P<body>.*)\n)?(?P<marker_indent>[ \t]*)(?P=marker)",
    re.DOTALL,
)
_STRING_TOKEN_RE = re.compile(
    r"(?P<text>[^\\]+)"
    r'|\\(?:(?P<simple>["\\nrt])|u(?P<short>[0-9a-fA-F]{4})|U(?P<long>[0-9a-fA-F]{8}))'
    r"|(?P<unknown>\\)"
)
_SURROGATES = (0xD800, 0xDFFF)
_MAX_CODE_POINT = 0x10FFFF
_SIMPLE_ESCAPES = {'"': '"', "\\": "\\", "n": "\n", "r": "\r", "t": "\t"}
_TEMPLATE_MARKERS = ("${", "%{")
_HCL_BLOCK_MARKER_KEY = "__is_block__"


@dataclass(frozen=True)
class VariableSpec:
    """A parsed variable spec file: where to store the variable and its key-value items."""

    file: Path
    path: str
    namespace: str
    items: dict[str, str]


def _decode_hcl_string(raw: object) -> str | None:
    """Decode the source text python-hcl2 returns for a string into the value `nomad var put` stores.

    `nomad var put` parses spec files with HCL v1, not HCL2. It stores a quoted string with its
    escapes resolved outside ``${...}`` and a heredoc as written, without its markers. Template
    text such as ``${x}`` and ``$${x}`` is kept as written.

    HCL v1 resolves no escape inside ``${...}``, and python-hcl2 reads those differently, so a
    quoted string with a backslash inside ``${...}`` is not decoded.

    python-hcl2 can also rewrite a template, such as ``%{if x}`` into ``%{ if x }``, so
    `_read_hcl_fields` checks each decoded value that holds ``${`` or ``%{`` against the
    decoding of that item's own literal in the file text.

    Returns:
        str | None: The value, or None when `raw` is not a string literal, or holds an escape
            or a backslash inside ``${...}`` whose result is not certain.
    """
    if not is_quoted(raw):
        return None
    inner = raw[1:-1]
    if inner.startswith("<<"):
        return _decode_heredoc(inner)
    if _has_backslash_in_interpolation(inner):
        return None
    decoded: list[str] = []
    for token in _STRING_TOKEN_RE.finditer(inner):
        if token["text"] is not None:
            decoded.append(token["text"])
        elif token["simple"] is not None:
            decoded.append(_SIMPLE_ESCAPES[token["simple"]])
        elif token["unknown"] is None:
            code_point = int(token["short"] or token["long"], 16)
            if _SURROGATES[0] <= code_point <= _SURROGATES[1] or code_point > _MAX_CODE_POINT:
                return None
            decoded.append(chr(code_point))
        else:
            return None
    return "".join(decoded)


def _has_backslash_in_interpolation(inner: str) -> bool:
    """Check whether a backslash appears inside a ``${...}`` of a quoted string's text."""
    index = 0
    while index < len(inner):
        if inner[index] == "\\":
            index += 2
            continue
        if not inner.startswith("${", index):
            index += 1
            continue
        open_braces = 1
        index += 2
        while index < len(inner) and open_braces:
            character = inner[index]
            if character == "\\":
                return True
            open_braces += {"{": 1, "}": -1}.get(character, 0)
            index += 1
    return False


def _decode_heredoc(inner: str) -> str | None:
    """Decode a heredoc as HCL v1 does, keeping its text as written without the markers.

    ``<<-`` removes the closing marker's indentation from each line, but only when every line
    starts with it; otherwise no line changes. ``<<`` keeps the closing marker's indentation as
    trailing text.
    """
    match = _HEREDOC_RE.fullmatch(inner)
    if match is None:
        return None
    lines = match["body"].split("\n") if match["body"] is not None else []
    marker_indent = match["marker_indent"]
    body = "".join(f"{line}\n" for line in lines)
    if not match["indent"]:
        return body + marker_indent
    if all(line.startswith(marker_indent) for line in lines):
        return "".join(f"{line.removeprefix(marker_indent)}\n" for line in lines)
    return body


def _warn_skipped(file: Path, reason: str) -> None:
    """Warn that a spec file is skipped; `reason` must never contain an item value."""
    pp.warning(f"Skipping variable spec {file}: {reason}")


def _read_fields(file: Path) -> dict[str, Any] | None:
    """Parse a spec file into raw `path`, `namespace`, and `items` fields, or warn and return None.

    A parse failure is reported by error type and line only, since a library message can
    echo the source text, which holds secret values.
    """
    try:
        # hcl2 rejects a byte-order mark; utf-8-sig drops one when present
        text = file.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        _warn_skipped(file, f"not readable ({type(exc).__name__})")
        return None

    if file.name.endswith(".json"):
        try:
            decoded = msgspec.json.decode(text, type=dict[str, object])
        except msgspec.DecodeError as exc:
            _warn_skipped(file, f"not valid JSON ({type(exc).__name__})")
            return None
        fields: dict[str, Any] = {}
        # Go's JSON decoder, which `nomad var put` uses, matches field names in any case
        for field in ("path", "namespace", "items"):
            spellings = [key for key in decoded if key.casefold() == field]
            if len(spellings) > 1:
                _warn_skipped(file, f"`{field}` is set twice, as {' and '.join(spellings)}")
                return None
            fields[field] = decoded[spellings[0]] if spellings else None
        return fields

    return _read_hcl_fields(file, text)


def _matches_own_source(text: str, key: str, value: str) -> bool:
    """Check that the quoted literal assigned to `key` in the `items` block decodes to `value`.

    python-hcl2 can rewrite a template, so a parsed value is trusted only when its own source
    literal decodes to the same text. HCL forbids a repeated attribute name in a block, so the
    first assignment found after the `items` opener is the key's only one. A heredoc, or any
    other form that is not a single quoted literal, does not match.
    """
    opener = re.search(r"^[ \t]*items[ \t]*\{", text, re.MULTILINE)
    if opener is None:
        return False
    assignment = re.compile(
        rf'^[ \t]*"?{re.escape(key)}"?[ \t]*=[ \t]*"((?:[^"\\\n]|\\.)*)"[ \t]*(?:(?:#|//).*)?$',
        re.MULTILINE,
    )
    match = assignment.search(text, opener.end())
    return match is not None and _decode_hcl_string(f'"{match[1]}"') == value


def _read_hcl_fields(file: Path, text: str) -> dict[str, Any] | None:
    """Parse HCL spec text into raw fields, or warn and return None; see `_read_fields`."""
    try:
        data: dict[str, Any] = hcl2.loads(text)
    except (ValueError, LarkError) as exc:
        line = getattr(exc, "line", None)
        where = f" at line {line}" if line else ""
        _warn_skipped(file, f"not parseable as HCL ({type(exc).__name__}{where})")
        return None
    items = first_block(data.get("items"))
    if isinstance(items, dict):
        raw_items = {key: value for key, value in items.items() if key != _HCL_BLOCK_MARKER_KEY}
        decoded_items = {key: _decode_hcl_string(value) for key, value in raw_items.items()}
        uncertain_keys = [
            key
            for key, value in decoded_items.items()
            if (value is None and is_quoted(raw_items[key]))
            or (
                value is not None
                and any(marker in value for marker in _TEMPLATE_MARKERS)
                and not _matches_own_source(text, key, value)
            )
        ]
        if uncertain_keys:
            _warn_skipped(
                file,
                f"nd cannot read item(s) {', '.join(uncertain_keys)} exactly as "
                "`nomad var put` stores them; use the .nv.json form",
            )
            return None
        items = decoded_items
    return {
        "path": _decode_hcl_field(data.get("path")),
        "namespace": _decode_hcl_field(data.get("namespace")),
        "items": items,
    }


def _decode_hcl_field(raw: object) -> object:
    """Decode a top-level string field as item values are, keeping None when it is absent.

    A value that is not a decodable string literal is returned unchanged, so validation
    rejects it.
    """
    if raw is None:
        return None
    decoded = _decode_hcl_string(raw)
    return raw if decoded is None else decoded


def parse_variable_spec(file: Path) -> VariableSpec | None:
    """Parse a ``*.nv.hcl`` or ``*.nv.json`` file into a `VariableSpec`.

    Warns and returns None for a file that cannot be read or parsed, or that has a missing or
    invalid `path`, missing `items`, or an item value that is not a string. A missing
    `namespace` becomes ``"default"``. Warnings never include item values.

    Args:
        file: The spec file to parse.

    Returns:
        VariableSpec | None: The spec, or None when the file is skipped.
    """
    fields = _read_fields(file)
    if fields is None:
        return None

    path = fields["path"]
    if not isinstance(path, str) or not VARIABLE_PATH_PATTERN.fullmatch(path):
        _warn_skipped(
            file, "`path` is missing or not 1-128 characters of a-z, A-Z, 0-9, -, _, ~, /"
        )
        return None
    namespace = fields["namespace"]
    if namespace is None:
        namespace = DEFAULT_NAMESPACE
    if not isinstance(namespace, str) or not NAMESPACE_PATTERN.fullmatch(namespace):
        _warn_skipped(file, "`namespace` is not 1-128 characters of a-z, A-Z, 0-9, -")
        return None
    items = fields["items"]
    if not isinstance(items, dict) or not items:
        _warn_skipped(file, "`items` is missing or empty")
        return None
    bad_keys = [key for key, value in items.items() if not isinstance(value, str)]
    if bad_keys:
        _warn_skipped(file, f"item values must be string literals (keys: {', '.join(bad_keys)})")
        return None

    return VariableSpec(file=file, path=path, namespace=namespace, items=items)


def discover_variable_files(directories: list[Path]) -> list[VariableSpec]:
    """Find and parse the variable specs in the given directories, sorted by namespace and path.

    Two specs for the same namespace and path are ambiguous, so both are dropped with one warning
    naming both files.

    Args:
        directories: Directories to search, in configured order.

    Returns:
        list[VariableSpec]: The valid, unambiguous specs.
    """
    files = find_spec_files(directories, globs=VARIABLE_FILE_GLOBS, exclude_suffixes=())
    by_key: defaultdict[tuple[str, str], list[VariableSpec]] = defaultdict(list)
    for file in files:
        if spec := parse_variable_spec(file):
            by_key[spec.namespace, spec.path].append(spec)

    specs: list[VariableSpec] = []
    for (namespace, path), group in sorted(by_key.items()):
        if len(group) > 1:
            names = " and ".join(str(spec.file) for spec in group)
            pp.warning(f"Skipping variable {path} in namespace {namespace}: defined in {names}")
        else:
            specs.append(group[0])
    return specs


def load_variable_directories(config_path: Path | None = None) -> list[Path]:
    """Read the variable directories from the ``[variables]`` table of the nd config.

    See ``load_config_directories`` for the file format and errors.
    """
    return load_config_directories(section="variables", config_path=config_path)
