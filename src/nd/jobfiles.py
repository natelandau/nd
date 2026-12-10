"""Discover Nomad job files from configured directories and read their names."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from nclutils import pp
from nclutils.fs import find_files

from nd.constants import JOB_FILE_EXCLUDED_SUFFIXES, JOB_FILE_GLOBS
from nd.hcl import find_job_block
from nd.nomad.config import load_config_directories

if TYPE_CHECKING:
    from collections.abc import Set as AbstractSet
    from pathlib import Path

    from nd.nomad.models.job import JobListStub


@dataclass(frozen=True)
class JobFile:
    """A discovered job file and the job name it declares."""

    path: Path
    # The job block's label. None when it is computed, such as `${var.x}`, or unreadable, so the
    # job cannot be selected by name.
    job_name: str | None


@dataclass(frozen=True)
class JobCandidate:
    """A selectable job: one job name bound to the file that declares it."""

    name: str
    file: JobFile


def candidates_for(
    files: list[JobFile], exclude_names: AbstractSet[str] = frozenset()
) -> list[JobCandidate]:
    """Build one candidate per job file that declares a literal name.

    Names in ``exclude_names`` (e.g. jobs already running in the cluster) are
    omitted, so ``nd run`` can offer only not-running jobs while ``nd plan`` passes
    no exclusions and gets every named job.

    Args:
        files: Discovered job files and the job name each declares.
        exclude_names: Job names to leave out of the result.

    Returns:
        One candidate per included job file.
    """
    return [
        JobCandidate(name=jf.job_name, file=jf)
        for jf in files
        if jf.job_name is not None and jf.job_name not in exclude_names
    ]


@dataclass(frozen=True)
class JobFileMatch:
    """A job in the cluster paired with the local file that declares it."""

    candidate: JobCandidate
    job: JobListStub


def match_jobs_to_files(*, jobs: list[JobListStub], files: list[JobFile]) -> list[JobFileMatch]:
    """Pair cluster jobs with the files that declare them, by ID and then by name.

    A job block's label is the job's ID and its name, but the block can set either one to
    something else. An ID match wins, so a job never takes a file that belongs to another job.
    A job that sets both cannot be matched.

    Args:
        jobs: Every job in the cluster, whatever its status. Leaving some out can match a file
            to a job that only shares its name.
        files: Discovered job files.

    Returns:
        list[JobFileMatch]: The matches, in file order, then in the order of `jobs`.
    """
    candidates = candidates_for(files)
    declared_names = {candidate.name for candidate in candidates}
    job_ids = {job.id for job in jobs}
    jobs_by_declared_name: dict[str, list[JobListStub]] = {}
    for job in jobs:
        if job.id in declared_names:
            jobs_by_declared_name.setdefault(job.id, []).append(job)
        elif job.name not in job_ids:
            jobs_by_declared_name.setdefault(job.name, []).append(job)
    return [
        JobFileMatch(candidate=candidate, job=job)
        for candidate in candidates
        for job in jobs_by_declared_name.get(candidate.name, [])
    ]


def find_spec_files(
    directories: list[Path],
    *,
    globs: list[str] = JOB_FILE_GLOBS,
    exclude_suffixes: tuple[str, ...] = JOB_FILE_EXCLUDED_SUFFIXES,
) -> list[Path]:
    """List the Nomad spec files in the given directories.

    The defaults find job and volume files (``*.hcl``/``*.nomad``), which share these
    extensions and are told apart by content, and leave out variable specs. A directory
    listed twice, or a file found through two directories, is listed once, and a missing
    directory contributes no files.

    Args:
        directories: Directories to search, in configured order.
        globs: File name patterns to match.
        exclude_suffixes: File name endings to leave out.

    Returns:
        list[Path]: Matching files, sorted by path.
    """
    return sorted(
        {
            path
            for directory in dict.fromkeys(directories)
            for path in find_files(path=directory, globs=globs)
            if not path.name.endswith(exclude_suffixes)
        }
    )


def discover_job_files(directories: list[Path]) -> list[JobFile]:
    """Find the job files in the given directories and read the job name each declares.

    Args:
        directories: Directories to search for Nomad job files.

    Returns:
        list[JobFile]: Every readable file containing a ``job`` block, sorted by path.
    """
    files: list[JobFile] = []
    for path in find_spec_files(directories):
        try:
            # utf-8-sig drops a byte-order mark when present
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            pp.warning(f"Skipping {path}: expected a readable UTF-8 file ({exc})")
            continue
        job_block = find_job_block(text)
        if job_block is not None:
            files.append(JobFile(path=path, job_name=job_block.name))
    return files


def load_job_directories(config_path: Path | None = None) -> list[Path]:
    """Read the job directories from the ``[jobs]`` table of the nd config.

    See ``load_config_directories`` for the file format and errors.
    """
    return load_config_directories(section="jobs", config_path=config_path)
