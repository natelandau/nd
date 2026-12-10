"""Find the Nomad job block in HCL text without a full HCL parser."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, TypeGuard

_IDENTIFIER_RE = re.compile(r"[^\W\d][\w-]*")
_SPACE_OR_COMMENT_RE = re.compile(
    r"(?:[^\S\n]|(?:#|//)[^\n]*|/\*.*?\*/|(?P<unclosed>/\*.*))+", re.DOTALL
)
_HEREDOC_START_RE = re.compile(r"<<-?([^\W\d][\w-]*)\r?\n")
# Approximate, for text that an unclosed token makes impossible to scan
_JOB_TEXT_RE = re.compile(r'^[^\S\n]*job[^\S\n]+(?:"[^"\n]*"|[^\W\d][\w-]*)\s*\{', re.MULTILINE)
_TEMPLATE_OPENERS = ("${", "%{")
_ESCAPED_TEMPLATE_OPENERS = ("$${", "%%{")
# Minimum length for a quoted string (opening quote + content + closing quote)
_MIN_QUOTED_LENGTH = 2


@dataclass(frozen=True)
class JobBlock:
    """A top-level job block; ``name`` is None when it is not a plain literal or is unreadable."""

    name: str | None


@dataclass(frozen=True)
class _LiteralText:
    """An open quoted string or heredoc, and the pattern that ends it."""

    end: re.Pattern[str]
    has_backslash_escapes: bool


# HCL strings hold no raw newline, so an unclosed one ends with its line
_QUOTED_STRING = _LiteralText(end=re.compile(r'"|(?=\n)'), has_backslash_escapes=True)


@dataclass
class _Template:
    """An open ``${...}`` or ``%{...}`` template and its count of open braces."""

    open_braces: int = 1


def first_block(value: Any) -> Any:  # noqa: ANN401
    """Unwrap python-hcl2's single-element block list into the block dict.

    python-hcl2 represents a `parameters {}` / `capability {}` block as a one-element
    list, so the actual mapping lives at index 0.
    """
    if isinstance(value, list):
        return value[0] if value else None
    return value


def is_quoted(value: object) -> TypeGuard[str]:
    """Check that python-hcl2 returned `value` as a quoted string's source text, quotes included.

    python-hcl2 returns a quoted string or heredoc wrapped in double quotes, and an expression
    or a non-string value without them, so this tells a literal from the rest.
    """
    return (
        isinstance(value, str) and len(value) >= _MIN_QUOTED_LENGTH and value[0] == value[-1] == '"'
    )


def unquote(value: Any) -> Any:  # noqa: ANN401
    """Unquote a string value parsed by hcl2, preserving non-strings.

    python-hcl2 represents quoted HCL strings with their quote characters included,
    so we strip them to get the actual string value.
    """
    return value[1:-1] if is_quoted(value) else value


def is_literal_name(name: str) -> bool:
    """Check that a name needs no HCL evaluation, so it can be matched or registered as is.

    Args:
        name: The text between the quotes of an HCL string, or an HCL identifier.

    Returns:
        bool: False for an empty name and for one with a template or a backslash escape.
    """
    return bool(name) and not any(marker in name for marker in (*_TEMPLATE_OPENERS, "\\"))


def find_job_block(text: str) -> JobBlock | None:
    """Find the first top-level ``job`` block, to classify a spec file and read its job name.

    Nomad allows one job block per file, so the scan stops there and never reads the job's
    body. Job text in comments, heredocs, strings, and nested blocks is ignored. If a bracket
    is never closed, the first nested job block counts, so a file with a missing brace above its
    job stays listed and the user sees Nomad's error. If a heredoc, comment, or string is never
    closed, job text after its opener counts as an unnamed job. So does job text anywhere in a
    file with an unmatched closing bracket, since an unclosed heredoc or comment can run on to
    the end marker of a later one and hide the job.

    Args:
        text: The content of an HCL file.

    Returns:
        JobBlock | None: The job block, or None when the text has none.
    """
    return _JobBlockScanner(text).find()


class _JobBlockScanner:
    """Step through HCL text, tracking the position and skipping whole tokens."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._position = 0
        # Where the text that cannot be scanned reliably starts
        self._unreliable_start: int | None = None

    def find(self) -> JobBlock | None:
        """Return the first job block at depth 0, or a nested one if a bracket is never closed."""
        depth = 0
        nested_job_block: JobBlock | None = None
        at_statement_start = True
        while self._position < len(self._text):
            if self._skip_space_or_comment():
                continue
            if self._text[self._position] == "\n":
                at_statement_start = True
                self._position += 1
                continue
            if at_statement_start:
                statement_start = self._position
                job_block = self._read_job_header()
                if job_block is not None and depth == 0:
                    return job_block
                nested_job_block = nested_job_block or job_block
                self._position = statement_start
            depth += self._skip_token()
            if depth < 0:
                self._mark_unreliable(0)
                depth = 0
            at_statement_start = False
        if depth > 0 and nested_job_block is not None:
            return nested_job_block
        if self._unreliable_start is not None and _JOB_TEXT_RE.search(
            self._text, self._unreliable_start
        ):
            return JobBlock(name=None)
        return None

    def _read_job_header(self) -> JobBlock | None:
        """Read ``job``, one label, and ``{``, or return None at the first mismatch."""
        line_start = self._text.rfind("\n", 0, self._position) + 1
        if self._read_identifier() != "job":
            return None
        self._skip_gap()
        label_is_quoted = self._text.startswith('"', self._position)
        name = self._read_quoted_string() if label_is_quoted else self._read_identifier()
        if name is None:
            if label_is_quoted:
                # An unclosed template in the label hides the rest of this same line
                self._mark_unreliable(line_start)
            return None
        # Nomad rejects a brace on the next line. Accepting it here keeps the file listed, so
        # the user sees Nomad's error.
        self._skip_gap()
        if not self._text.startswith("{", self._position):
            return None
        return JobBlock(name=name if is_literal_name(name) else None)

    def _read_identifier(self) -> str | None:
        """Move past the identifier at the position and return it, or None without one."""
        identifier = _IDENTIFIER_RE.match(self._text, self._position)
        if identifier is None:
            return None
        self._position = identifier.end()
        return identifier.group()

    def _read_quoted_string(self) -> str | None:
        """Move past the quoted string at the position and return its content, or None if unclosed."""
        self._position += 1
        start = self._position
        is_closed = self._skip_literal_text(_QUOTED_STRING)
        return self._text[start : self._position - 1] if is_closed else None

    def _skip_token(self) -> int:
        """Skip one identifier, heredoc, string, or symbol and return its change in depth."""
        if self._read_identifier() is not None:
            return 0
        if literal_text := self._open_literal_text():
            self._skip_literal_text(literal_text)
            return 0
        character = self._text[self._position]
        self._position += 1
        if character in "{[(":
            return 1
        return -1 if character in "}])" else 0

    def _skip_gap(self) -> None:
        """Skip any mix of whitespace, newlines, and comments."""
        while True:
            if self._text.startswith("\n", self._position):
                self._position += 1
            elif not self._skip_space_or_comment():
                return

    def _skip_space_or_comment(self) -> bool:
        """Skip spaces and comments, leaving a newline in place; return whether any were found."""
        if match := _SPACE_OR_COMMENT_RE.match(self._text, self._position):
            if match["unclosed"] is not None:
                self._mark_unreliable(match.start("unclosed"))
            self._position = match.end()
            return True
        return False

    def _mark_unreliable(self, start: int) -> None:
        """Record where unreliable text starts, keeping the earliest position."""
        if self._unreliable_start is None or start < self._unreliable_start:
            self._unreliable_start = start

    def _open_literal_text(self) -> _LiteralText | None:
        """Move past the opener of a quoted string or heredoc, or return None without one."""
        if self._text.startswith('"', self._position):
            self._position += 1
            return _QUOTED_STRING
        if opener := _HEREDOC_START_RE.match(self._text, self._position):
            self._position = opener.end()
            marker = re.escape(opener.group(1))
            end = re.compile(rf"(?<=\n)[^\S\n]*{marker}[^\S\n]*(?=\n|\Z)")
            return _LiteralText(end=end, has_backslash_escapes=False)
        return None

    def _skip_literal_text(self, literal_text: _LiteralText) -> bool:
        """Move past an opened string or heredoc; return whether its closing marker was found.

        Strings and templates nest in each other to any depth. A stack holds the open ones, so
        deep nesting cannot exhaust Python's call stack.
        """
        start = self._position
        open_contexts: list[_LiteralText | _Template] = [literal_text]
        is_closed = False
        while open_contexts and self._position < len(self._text):
            context = open_contexts[-1]
            if isinstance(context, _Template):
                self._step_in_template(template=context, open_contexts=open_contexts)
            else:
                is_closed = self._step_in_literal_text(
                    literal_text=context, open_contexts=open_contexts
                )
        if open_contexts:
            self._mark_unreliable(start)
        return is_closed and not open_contexts

    def _step_in_literal_text(
        self, *, literal_text: _LiteralText, open_contexts: list[_LiteralText | _Template]
    ) -> bool:
        """Advance inside a string or heredoc; return whether its closing marker was read."""
        if end := literal_text.end.match(self._text, self._position):
            self._position = end.end()
            open_contexts.pop()
            return bool(end.group())
        if self._text.startswith(_ESCAPED_TEMPLATE_OPENERS, self._position):
            self._position += 3
        elif self._text.startswith(_TEMPLATE_OPENERS, self._position):
            self._position += 2
            open_contexts.append(_Template())
        elif literal_text.has_backslash_escapes and self._text[self._position] == "\\":
            # A backslash cannot escape a newline, which must still end an unclosed string
            is_before_newline = self._text.startswith("\n", self._position + 1)
            self._position += 1 if is_before_newline else 2
        else:
            self._position += 1
        return False

    def _step_in_template(
        self, *, template: _Template, open_contexts: list[_LiteralText | _Template]
    ) -> None:
        """Advance inside a template, closing it at the brace that matches its opener."""
        if self._skip_space_or_comment():
            return
        if literal_text := self._open_literal_text():
            open_contexts.append(literal_text)
            return
        character = self._text[self._position]
        self._position += 1
        if character == "{":
            template.open_braces += 1
        elif character == "}":
            template.open_braces -= 1
            if template.open_braces == 0:
                open_contexts.pop()
