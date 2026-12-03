"""A configured handle to the local `nomad` binary, used where the HTTP API can't serve.

The HTTP API cannot parse HCL2 and does not own the raw-TTY exec protocol, so some
operations shell out to the local `nomad` binary. `NomadBinary` binds the resolved
binary path and the connection-env overlay (which targets the same cluster as the API
client) to one object, so a multi-file deploy or a long exec/log session resolves the
binary and builds the env once rather than per call.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from nclutils import pp
from nclutils.sh import ShellCommandError, run_command, run_interactive

from nd.binary.env import NomadBinaryError, binary_env, ensure_nomad

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from nd.nomad.config import NomadConfig

# Nomad exits 1 when the plan creates or destroys allocations, which is not an error
_PLAN_SUCCESS_EXIT_CODES = (0, 1)


class NomadBinary:
    """The local `nomad` CLI, bound to one cluster's connection settings.

    Build it with :meth:`create`, which resolves the binary on PATH. The job-spec
    methods (`validate`/`plan`/`compile_to_json`) act on local HCL2 files; the
    allocation methods (`exec_command`) act on a running task.
    """

    def __init__(self, config: NomadConfig, path: Path) -> None:
        self._path = str(path)
        # Build the connection-env overlay once; it is invariant for this cluster.
        self._env = binary_env(config)

    @classmethod
    def create(cls, config: NomadConfig) -> NomadBinary:
        """Resolve the `nomad` binary on PATH and bind it to ``config``.

        Raises:
            NomadBinaryError: If the binary is not on PATH.
        """
        return cls(config, ensure_nomad())

    # --- job specs (HCL2 compile/validate) -------------------------------------------

    def validate(self, file: Path) -> None:
        """Validate a job file with `nomad job validate`.

        Raises:
            NomadBinaryError: If validation fails or the binary cannot run.
        """
        try:
            run_command([self._path, "job", "validate", str(file)], env=self._env)
        except ShellCommandError as exc:
            detail = _stderr(exc)
            msg = f"`nomad job validate {file}` failed: {detail}"
            raise NomadBinaryError(msg, detail=detail) from exc

    async def validate_all(self, paths: Iterable[Path]) -> None:
        """Validate every job file concurrently before acting on any of them.

        Use this to reject a batch up front, so a bad spec fails the command before any
        job is registered or stopped. Duplicate paths are validated once.

        Args:
            paths: Job files to validate, possibly with repeats.

        Raises:
            NomadBinaryError: The first failure in ``paths`` order, if any file is invalid.
        """
        # gather (without return_exceptions) would raise whichever failure finished first;
        # collecting all results keeps the reported failure deterministic.
        results = await asyncio.gather(
            *(asyncio.to_thread(self.validate, path) for path in dict.fromkeys(paths)),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result

    def plan(self, file: Path) -> int:
        """Preview a job with `nomad job plan`, streaming its output verbatim.

        Use the plan API (``client.jobs.plan``) instead to learn whether the job changes: an
        in-place change, such as a meta edit, creates no allocation and exits 0.

        Returns:
            int: The binary's exit code. 0 means no allocations created or destroyed, and 1
                means some are.

        Raises:
            NomadBinaryError: If the binary cannot be launched or cannot determine the plan.
        """
        try:
            result = run_command(
                [self._path, "job", "plan", str(file)], env=self._env, stream=True, check=False
            )
        except ShellCommandError as exc:
            detail = _stderr(exc)
            msg = f"`nomad job plan {file}` could not run: {detail}"
            raise NomadBinaryError(msg, detail=detail) from exc
        if result.returncode not in _PLAN_SUCCESS_EXIT_CODES:
            msg = f"`nomad job plan {file}` failed: expected exit code 0 or 1, got {result.returncode}"
            raise NomadBinaryError(msg)
        return result.returncode

    def compile_to_json(self, file: Path) -> bytes:
        """Compile a job file to its JSON register payload via `nomad job run -output`.

        Returns the ``{"Job": {...}}`` JSON bytes without submitting anything.

        Raises:
            NomadBinaryError: If compilation fails.
        """
        try:
            result = run_command([self._path, "job", "run", "-output", str(file)], env=self._env)
        except ShellCommandError as exc:
            detail = _stderr(exc)
            msg = f"`nomad job run -output {file}` failed: {detail}"
            raise NomadBinaryError(msg, detail=detail) from exc
        return result.stdout.encode("utf-8")

    async def compile_job(self, file: Path) -> bytes:
        """Compile a job file off the event loop so concurrent deploys keep progressing.

        Args:
            file: The job file to compile.

        Returns:
            bytes: The ``{"Job": {...}}`` JSON register payload.
        """
        return await asyncio.to_thread(self.compile_to_json, file)

    # --- allocations (interactive exec, log streaming) -------------------------------

    def exec_command(self, alloc_id: str, task: str, command: list[str], *, tty: bool) -> int:
        """Run a command inside a running task via `nomad alloc exec`.

        ``command`` is the in-container argv, e.g. ``["/bin/bash"]`` for a shell or
        ``["ps", "-ef"]`` for a one-shot. ``tty`` requests a pseudo-terminal; the caller
        owns that decision because it depends on the ``no_tty`` flag and the parent's
        streams. Inherits the parent terminal's stdio. Returns the exit code.

        Raises:
            NomadBinaryError: If the binary cannot be launched.
        """
        # nomad's own -t default is isTty(stdin) and isTty(stdout) in the child process,
        # which inherits nd's stdio, so omitting the flag does not mean "no pty" at a
        # real terminal. Pass it explicitly either way.
        argv = [self._path, "alloc", "exec", "-task", task, "-i", "-t" if tty else "-t=false"]
        argv += [alloc_id, *command]
        pp.debug("exec: " + " ".join(argv))
        try:
            # check=False so the container command's own exit code passes through.
            return run_interactive(argv, env=self._env, check=False)
        except ShellCommandError as exc:
            msg = f"`nomad alloc exec` could not run: {_stderr(exc)}"
            raise NomadBinaryError(msg) from exc


def _stderr(exc: ShellCommandError) -> str:
    """Extract stderr (or the message) from a shell error for a friendly report."""
    result = getattr(exc, "result", None)
    if result is not None and getattr(result, "stderr", ""):
        return result.stderr.strip()
    return str(exc)
