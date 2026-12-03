"""Tests for finding the job block in HCL text."""

from __future__ import annotations

import pytest

from nd.hcl import JobBlock, find_job_block


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param('job "web" {}', "web", id="quoted-name"),
        pytest.param('  job "web" {\n}', "web", id="indented"),
        pytest.param("job web-1 {\n}", "web-1", id="unquoted-name"),
        pytest.param('/* c */ job "web" {\n}', "web", id="comment-before-job"),
        pytest.param('job /* c */ "web" {\n}', "web", id="comment-before-name"),
        pytest.param('job "web"\n{\n}', "web", id="brace-on-next-line"),
        pytest.param('job "web" {\n}\njob "api" {\n}', "web", id="first-of-two-jobs"),
        pytest.param('job "${var.name}" {\n}', None, id="interpolated-name"),
        pytest.param('job "${var.names["a"]}" {\n}', None, id="interpolated-name-with-quotes"),
        pytest.param('/*\njob "old" {\n}\n*/\njob "web" {}', "web", id="block-comment"),
        pytest.param('# cat <<EOF\njob "web" {}\n# EOF', "web", id="heredoc-marker-in-comment"),
        pytest.param('// it\'s "\njob "web" {}', "web", id="quote-in-comment"),
        pytest.param(
            'locals {\n  v = <<EOF\n}\njob "x" {\n  EOF\n}\njob "web" {}', "web", id="heredoc"
        ),
        pytest.param(
            'locals {\n  v = <<-E-1\n  job "x" {\n  E-1\n}\njob "web" {}',
            "web",
            id="indented-heredoc",
        ),
        pytest.param('locals {\n  v = "/* {"\n}\njob "web" {}', "web", id="syntax-in-string"),
        pytest.param('locals {\n  v = "a\\"{"\n}\njob "web" {}', "web", id="escaped-quote"),
        pytest.param('locals {\n  v = "$${"\n}\njob "web" {}', "web", id="escaped-template"),
        pytest.param(
            'locals {\n  v = "${replace("x", "{", "")}"\n}\njob "web" {}',
            "web",
            id="brace-in-nested-string",
        ),
        pytest.param(
            'locals {\r\n  v = <<EOF\r\njob "x" {\r\nEOF\r\n}\r\njob "web" {\r\n}',
            "web",
            id="crlf-heredoc",
        ),
        pytest.param(
            f'locals {{\n  v = {'"${' * 5000}1{'}"' * 5000}\n}}\njob "web" {{}}',
            "web",
            id="deeply-nested-templates",
        ),
        pytest.param(
            'locals {\n  v = "${<<EOF\n{ "\nEOF\n}"\n}\njob "web" {}',
            "web",
            id="heredoc-in-template",
        ),
        pytest.param(
            'locals {\n  v = <<EOF\n${<<EOF\ninner\nEOF\n}\njob "x" {\nEOF\n}\njob "web" {}',
            "web",
            id="heredoc-in-heredoc-template",
        ),
        pytest.param(
            'locals {\n  v = <<EOF\n$${ \\\nEOF\n}\njob "web" {}',
            "web",
            id="escaped-template-in-heredoc",
        ),
        pytest.param('job "" {}', None, id="empty-name"),
        pytest.param('locals {\n  v = <<EOF\n}\njob "web" {}', None, id="unclosed-heredoc"),
        pytest.param('/*\njob "web" {}', None, id="unclosed-block-comment"),
        pytest.param('v = "${\njob web {\n}', None, id="unclosed-template"),
        pytest.param(
            '  job "web-${var.a" {\n  b {\n  }\n}\n', None, id="unclosed-template-in-name"
        ),
        pytest.param(
            'locals {\n  v = <<EOF\n}\njob "web" {\n  a {\n    b = <<EOF\nEOF\n  }\n}',
            None,
            id="unclosed-heredoc-ended-by-a-later-one",
        ),
        pytest.param(
            '/*\njob "web" {\n  /* c */\n}', None, id="unclosed-comment-ended-by-a-later-one"
        ),
        pytest.param(
            'locals {\n  v = <<EOF\n{\n\fEOF\u00a0\n}\njob "web" {}',
            "web",
            id="heredoc-marker-spacing",
        ),
        pytest.param('v = "a\\\njob "web" {}', "web", id="unclosed-string-ends-with-backslash"),
        pytest.param('locals {\n  v = 1\n\njob "web" {\n}', "web", id="unclosed-block-before-job"),
        pytest.param('a {\n  job "x" {}\n}\njob "web" {}', "web", id="nested-block-before-job"),
    ],
)
def test_find_job_block_returns_the_job_name(*, text: str, expected: str | None) -> None:
    """Verify the first top-level job block is found, with None for a computed name."""
    # Given HCL text with a top-level job block
    # When finding the job block
    # Then its name is returned
    assert find_job_block(text) == JobBlock(name=expected)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("", id="empty"),
        pytest.param('type = "host"\nname = "data"', id="volume-spec"),
        pytest.param('job = "web"', id="attribute"),
        pytest.param('jobs "web" {}', id="longer-identifier"),
        pytest.param('job "web" "api" {}', id="two-labels"),
        pytest.param('config {\n  job "web" {}\n}', id="nested-block"),
        pytest.param('# job "web" {}', id="line-comment"),
        pytest.param('note = <<EOF\njob "web" {\n}\nEOF', id="heredoc-only"),
        pytest.param(
            'a = <<EOF\njob "x" {\nEOF\nb = <<EOF\nc', id="job-text-before-unclosed-heredoc"
        ),
        pytest.param('/*\njob "x" {\n*/ /* c', id="job-text-before-unclosed-comment"),
        pytest.param('job "web\n{\n}', id="unclosed-name"),
        pytest.param("job <<EOF\nweb\nEOF\n{\n}", id="heredoc-as-name"),
        pytest.param('"${' * 5000, id="unclosed-nested-templates"),
    ],
)
def test_find_job_block_returns_none_without_a_top_level_job(text: str) -> None:
    """Verify text that only resembles a top-level job block is not a job."""
    # Given text without a top-level job block
    # When finding the job block
    # Then nothing is found
    assert find_job_block(text) is None
