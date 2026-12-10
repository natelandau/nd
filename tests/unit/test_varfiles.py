"""Tests for variable spec file discovery and parsing."""

from collections.abc import Callable
from pathlib import Path

import pytest

from nd.varfiles import (
    VariableSpec,
    discover_variable_files,
    load_variable_directories,
    parse_variable_spec,
)


def _hcl(
    *, path: str | None = "nomad/jobs/web", namespace: str | None = None, items: str | None = None
) -> str:
    lines = []
    if path is not None:
        lines.append(f'path = "{path}"')
    if namespace is not None:
        lines.append(f'namespace = "{namespace}"')
    if items is not None:
        lines.append(f"items {{\n{items}\n}}")
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize(
    ("filename", "content", "expected"),
    [
        pytest.param(
            "a.nv.hcl",
            _hcl(namespace="prod", items='  KEY = "value"\n  OTHER = "two"'),
            ("nomad/jobs/web", "prod", {"KEY": "value", "OTHER": "two"}),
            id="hcl-full",
        ),
        pytest.param(
            "a.nv.json",
            '{"Path": "nomad/jobs/web", "Namespace": "prod", "Items": {"KEY": "value"}}',
            ("nomad/jobs/web", "prod", {"KEY": "value"}),
            id="json-capitalized-keys",
        ),
        pytest.param(
            "a.nv.json",
            '{"path": "nomad/jobs/web", "namespace": "prod", "items": {"KEY": "value"}}',
            ("nomad/jobs/web", "prod", {"KEY": "value"}),
            id="json-lowercase-keys",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items='  KEY = "value"'),
            ("nomad/jobs/web", "default", {"KEY": "value"}),
            id="missing-namespace-defaults",
        ),
        pytest.param("a.nv.hcl", _hcl(path=None, items='  KEY = "v"'), None, id="missing-path"),
        pytest.param(
            "a.nv.hcl", _hcl(path="bad path!", items='  KEY = "v"'), None, id="invalid-path"
        ),
        pytest.param("a.nv.hcl", _hcl(), None, id="missing-items"),
        pytest.param("a.nv.hcl", "path = = {\n", None, id="unparsable-hcl"),
        pytest.param("a.nv.json", "{not json", None, id="unparsable-json"),
        pytest.param(
            "a.nv.hcl",
            _hcl(items='  KEY = "${file:/x}"'),
            None,
            id="hcl-interpolation-unparsable",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items='  KEY = "$${file:/x}"'),
            ("nomad/jobs/web", "default", {"KEY": "$${file:/x}"}),
            id="hcl-escaped-interpolation-kept-literal",
        ),
        pytest.param(
            "a.nv.json",
            '{"path": "nomad/jobs/web", "items": {"KEY": "${file:/x}"}}',
            ("nomad/jobs/web", "default", {"KEY": "${file:/x}"}),
            id="json-interpolation-kept-literal",
        ),
        pytest.param(
            "a.nv.json",
            '{"path": "nomad/jobs/web", "items": {"KEY": "$${file:/x}"}}',
            ("nomad/jobs/web", "default", {"KEY": "$${file:/x}"}),
            id="json-escaped-interpolation-kept-literal",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items="  K = <<EOT\nline1\nline2\nEOT"),
            ("nomad/jobs/web", "default", {"K": "line1\nline2\n"}),
            id="hcl-heredoc",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items="  K = <<-EOT\n    line1\n      line2\n    EOT"),
            ("nomad/jobs/web", "default", {"K": "line1\n  line2\n"}),
            id="hcl-indented-heredoc",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items="  K = <<-EOT\n    secret\n  EOT"),
            ("nomad/jobs/web", "default", {"K": "  secret\n"}),
            id="hcl-heredoc-marker-indented-less-than-body",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items="  K = <<-EOT\n    a\n  b\n    EOT"),
            ("nomad/jobs/web", "default", {"K": "    a\n  b\n"}),
            id="hcl-heredoc-body-indented-less-than-marker",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items="  K = <<-EOT\n    a\n\n    b\n    EOT"),
            ("nomad/jobs/web", "default", {"K": "    a\n\n    b\n"}),
            id="hcl-heredoc-empty-line-keeps-indentation",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items="  K = <<-EOT\n\t  a\n\t  b\n\tEOT"),
            ("nomad/jobs/web", "default", {"K": "  a\n  b\n"}),
            id="hcl-heredoc-tab-marker-strips-tab-only",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items="  K = <<-EOT\n\ta\n  b\n  EOT"),
            ("nomad/jobs/web", "default", {"K": "\ta\n  b\n"}),
            id="hcl-heredoc-tab-body-space-marker-unchanged",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items="  K = <<EOT\n    a\n  EOT"),
            ("nomad/jobs/web", "default", {"K": "    a\n  "}),
            id="hcl-plain-heredoc-keeps-marker-indentation",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items='  K = "${f(\\"a\\\\nb\\")}"'),
            None,
            id="hcl-backslash-inside-interpolation-skipped",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items="  K = <<EOT\na $${x} ${y}\nEOT"),
            None,
            id="hcl-heredoc-with-templates-skipped",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(
                items='  A = "a\\"b"\n  B = "a\\nb"\n  C = "a\\\\b"\n  D = "a\\tb"\n  E = "\\u00e9"'
            ),
            (
                "nomad/jobs/web",
                "default",
                {"A": 'a"b', "B": "a\nb", "C": "a\\b", "D": "a\tb", "E": "\u00e9"},
            ),
            id="hcl-escapes-resolved",
        ),
        pytest.param(
            "a.nv.hcl", _hcl(items='  K = "a\\qb"'), None, id="hcl-unknown-escape-skipped"
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items='  K = "a%{x}b%%{y}"'),
            None,
            id="hcl-percent-directive-unparsable",
        ),
        pytest.param("a.nv.hcl", _hcl(items="  K = var.name"), None, id="hcl-expression-skipped"),
        pytest.param(
            "a.nv.hcl",
            _hcl(items='  __x = "v"'),
            ("nomad/jobs/web", "default", {"__x": "v"}),
            id="hcl-double-underscore-key-kept",
        ),
        pytest.param(
            "a.nv.hcl", _hcl(namespace="*", items='  K = "v"'), None, id="hcl-wildcard-namespace"
        ),
        pytest.param(
            "a.nv.json",
            '{"path": "nomad/jobs/web", "namespace": "*", "items": {"K": "v"}}',
            None,
            id="json-wildcard-namespace",
        ),
        pytest.param(
            "a.nv.json",
            '{"Path": "a/b", "path": "c/d", "items": {"K": "v"}}',
            None,
            id="json-duplicate-key-spellings",
        ),
        pytest.param(
            "a.nv.json",
            '{"PATH": "nomad/jobs/web", "nameSpace": "prod", "ITEMS": {"KEY": "value"}}',
            ("nomad/jobs/web", "prod", {"KEY": "value"}),
            id="json-keys-match-any-case",
        ),
        pytest.param(
            "a.nv.json",
            '{"path": "a/b", "ITEMS": {"K": "v"}, "items": {"K": "w"}}',
            None,
            id="json-duplicate-key-casings",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(namespace="pro\\u0064", items='  K = "v"'),
            ("nomad/jobs/web", "prod", {"K": "v"}),
            id="hcl-namespace-escapes-resolved",
        ),
        pytest.param(
            "a.nv.hcl", _hcl(namespace="my_ns", items='  K = "v"'), None, id="hcl-invalid-namespace"
        ),
        pytest.param(
            "a.nv.json",
            '{"path": "nomad/jobs/web", "namespace": "", "items": {"K": "v"}}',
            None,
            id="json-empty-namespace",
        ),
        pytest.param(
            "a.nv.json",
            '{"path": "nomad/jobs/web", "items": {"K": "a\\"b\\nc\\\\d\\u00e9"}}',
            ("nomad/jobs/web", "default", {"K": 'a"b\nc\\d\u00e9'}),
            id="json-escapes-resolved",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items='  K1 = "${ x }"\n  K2 = "${x}"'),
            None,
            id="hcl-rewritten-value-matching-another-key",
        ),
        pytest.param(
            "a.nv.hcl", _hcl(items='  K = "%{if x}y%{endif}"'), None, id="hcl-directive-rewritten"
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items='  K = "%%{x}"'),
            ("nomad/jobs/web", "default", {"K": "%%{x}"}),
            id="hcl-escaped-directive-verbatim",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items='  K = "${ x }"'),
            None,
            id="hcl-interpolation-with-spaces-rewritten",
        ),
        pytest.param(
            "a.nv.hcl",
            _hcl(items='  K = "${var.x}"'),
            ("nomad/jobs/web", "default", {"K": "${var.x}"}),
            id="hcl-interpolation-reference",
        ),
    ],
)
def test_parse_variable_spec(
    tmp_path: Path, filename: str, content: str, expected: tuple[str, str, dict[str, str]] | None
) -> None:
    """Verify a spec file parses to its path, namespace, and items, or to None when invalid."""
    # Given a spec file
    spec_file = tmp_path / filename
    spec_file.write_text(content, encoding="utf-8")
    # When parsing
    spec = parse_variable_spec(spec_file)
    # Then the fields match, or the file is skipped
    if expected is None:
        assert spec is None
    else:
        assert spec == VariableSpec(
            file=spec_file, path=expected[0], namespace=expected[1], items=expected[2]
        )


def test_parse_variable_spec_warning_omits_item_values(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify the warning for an unparsable file names the file but never an item value."""
    # Given a spec whose value cannot be parsed
    spec_file = tmp_path / "a.nv.hcl"
    spec_file.write_text(_hcl(items='  KEY = "s3cret${file:/x}"'), encoding="utf-8")
    # When parsing
    assert parse_variable_spec(spec_file) is None
    # Then the output names the file and omits the value
    captured = capsys.readouterr()
    assert "a.nv.hcl" in captured.err + captured.out
    assert "s3cret" not in captured.err + captured.out


def test_discover_variable_files_sorts_by_namespace_and_path(
    variable_files: Callable[[str, str, dict[str, str]], Path],
) -> None:
    """Verify discovery returns specs sorted by namespace, then path, not by file name."""
    # Given specs whose file name order (a, m, z) differs from the (namespace, path) order
    web = variable_files("a-web", "nomad/jobs/web", {"K": "v"})
    variable_files("z-db", "nomad/jobs/db", {"K": "v"})
    (web.parent / "m-admin.nv.json").write_text(
        '{"path": "z/last", "namespace": "admin", "items": {"K": "v"}}', encoding="utf-8"
    )
    # When discovering
    specs = discover_variable_files(load_variable_directories())
    # Then the namespace orders first, then the path
    assert [(s.namespace, s.path) for s in specs] == [
        ("admin", "z/last"),
        ("default", "nomad/jobs/db"),
        ("default", "nomad/jobs/web"),
    ]


def test_discover_variable_files_drops_duplicate_paths(
    variable_files: Callable[[str, str, dict[str, str]], Path],
) -> None:
    """Verify two specs for one (namespace, path) are both dropped."""
    # Given two files for web and one for db
    variable_files("web1", "nomad/jobs/web", {"K": "v"})
    variable_files("web2", "nomad/jobs/web", {"K": "w"})
    variable_files("db", "nomad/jobs/db", {"K": "v"})
    # When discovering
    specs = discover_variable_files(load_variable_directories())
    # Then only db remains
    assert [s.path for s in specs] == ["nomad/jobs/db"]
