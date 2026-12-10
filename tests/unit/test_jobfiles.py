"""Tests for job-file discovery and the [jobs] config table."""

from __future__ import annotations

from pathlib import Path

import pytest

from nd.jobfiles import (
    JobFile,
    candidates_for,
    discover_job_files,
    find_spec_files,
    load_job_directories,
    match_jobs_to_files,
)
from tests.builders import job_stub


def test_discover_job_files_excludes_non_job_specs(tmp_path: Path) -> None:
    """Verify discovery keeps only files containing a job block, dropping volume specs."""
    # Given a directory holding a job file and a host-volume spec (both .hcl)
    d = tmp_path / "jobs"
    d.mkdir()
    (d / "web.hcl").write_text('job "web" {}', encoding="utf-8")
    (d / "vol-data.hcl").write_text('name = "data"\ntype = "host"', encoding="utf-8")
    (d / "binary.hcl").write_bytes(b"\xff\xfe")
    # When discovering
    files = discover_job_files([d])
    # Then only the job file is returned and the non-UTF-8 file is skipped
    assert {jf.path.name for jf in files} == {"web.hcl"}


def test_discover_job_files_scans_existing_dirs(tmp_path: Path) -> None:
    """Verify discovery finds .hcl/.nomad files in existing dirs and parses names."""
    # Given a directory with two job files and one non-job file
    d = tmp_path / "jobs"
    d.mkdir()
    (d / "web.hcl").write_text('job "web" {}', encoding="utf-8")
    (d / "batch.nomad").write_text("  job batch {}", encoding="utf-8")
    (d / "notes.txt").write_text("ignore me", encoding="utf-8")
    # When
    files = discover_job_files([d])
    # Then
    names = {jf.path.name: jf.job_name for jf in files}
    assert names == {"web.hcl": "web", "batch.nomad": "batch"}


def test_discover_job_files_accepts_byte_order_mark(tmp_path: Path) -> None:
    """Verify a job file saved with a byte-order mark is discovered."""
    # Given a job file that starts with a byte-order mark
    (tmp_path / "web.hcl").write_text('job "web" {}', encoding="utf-8-sig")

    # When discovering
    files = discover_job_files([tmp_path])

    # Then the job is found
    assert [jf.job_name for jf in files] == ["web"]


def test_find_spec_files_skips_variable_specs(tmp_path: Path) -> None:
    """Verify a variable spec (*.nv.hcl) is not listed as a job or volume spec."""
    # Given a directory with a job file and a variable spec
    (tmp_path / "web.hcl").write_text('job "web" {}\n', encoding="utf-8")
    (tmp_path / "web.nv.hcl").write_text('path = "nomad/jobs/web"\n', encoding="utf-8")
    # When listing spec files
    files = find_spec_files([tmp_path])
    # Then only the job file is returned
    assert files == [tmp_path / "web.hcl"]


def test_load_job_directories_reads_table(tmp_path: Path) -> None:
    """Verify the [jobs] directories list is read and ~ is expanded."""
    # Given an nd config file with a [jobs] table
    cfg = tmp_path / "config.toml"
    cfg.write_text('[jobs]\ndirectories = ["~/jobs", "/srv/nomad"]\n', encoding="utf-8")
    # When
    dirs = load_job_directories(cfg)
    # Then
    assert dirs[0] == Path.home() / "jobs"
    assert dirs[1] == Path("/srv/nomad")


def test_find_spec_files_scans_a_repeated_directory_once(tmp_path: Path) -> None:
    """Verify a directory listed twice yields each spec file once."""
    # Given a directory with one spec file, configured twice
    d = tmp_path / "jobs"
    d.mkdir()
    (d / "web.hcl").write_text('job "web" {}', encoding="utf-8")

    # When listing spec files
    files = find_spec_files([d, d])

    # Then the file appears once
    assert files == [d / "web.hcl"]


def test_find_spec_files_skips_missing_directory(tmp_path: Path) -> None:
    """Verify a configured directory that does not exist contributes no files."""
    # Given one existing directory with a spec file and one missing directory
    d = tmp_path / "jobs"
    d.mkdir()
    (d / "web.hcl").write_text('job "web" {}', encoding="utf-8")

    # When listing spec files
    files = find_spec_files([d, tmp_path / "missing"])

    # Then only the existing directory's file is listed
    assert files == [d / "web.hcl"]


def test_candidates_for_skips_unnamed_files() -> None:
    """Verify each named file becomes a candidate and an unnamed file does not."""
    # Given one file with a job name and one whose name is computed
    files = [
        JobFile(path=Path("/j/a.hcl"), job_name="web"),
        JobFile(path=Path("/j/b.hcl"), job_name=None),
    ]

    # When computing candidates
    cands = candidates_for(files)

    # Then only the named job is a candidate, tied to its file
    assert [(c.name, c.file.path.name) for c in cands] == [("web", "a.hcl")]


def test_candidates_for_excludes_running() -> None:
    """Verify already-running job names are filtered out of run candidates."""
    # Given two job files, one whose job is already running
    files = [
        JobFile(path=Path("/j/a.hcl"), job_name="web"),
        JobFile(path=Path("/j/b.hcl"), job_name="db"),
    ]

    # When computing candidates excluding running names
    cands = candidates_for(files, exclude_names={"web"})

    # Then only the not-running job names are returned
    assert [c.name for c in cands] == ["db"]


@pytest.mark.parametrize(
    ("cluster", "expected"),
    [
        pytest.param([("web", "web")], [("web", "web")], id="same-id-and-name"),
        pytest.param([("web", "other")], [("web", "web")], id="name-set-in-job"),
        pytest.param([("web-prod", "web")], [("web", "web-prod")], id="id-set-in-job"),
        pytest.param([("x", "web"), ("web", "other")], [("web", "web")], id="id-wins-over-name"),
        pytest.param([("api", "web")], [("api", "api")], id="job-belongs-to-one-file"),
        pytest.param([("x", "y")], [], id="no-file"),
    ],
)
def test_match_jobs_to_files(
    cluster: list[tuple[str, str]], expected: list[tuple[str, str]]
) -> None:
    """Verify a cluster job matches the file that declares its ID, or else its name."""
    # Given files that declare web and api, one unnamed file, and jobs with IDs and names
    files = [
        JobFile(path=Path("/j/web.hcl"), job_name="web"),
        JobFile(path=Path("/j/api.hcl"), job_name="api"),
        JobFile(path=Path("/j/unnamed.hcl"), job_name=None),
    ]
    jobs = [job_stub(name, job_id=job_id) for job_id, name in cluster]

    # When matching them
    matches = match_jobs_to_files(jobs=jobs, files=files)

    # Then each match pairs a declared name with one cluster job
    assert [(match.candidate.name, match.job.id) for match in matches] == expected
