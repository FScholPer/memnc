"""Shell tool implementation. Full shell by policy; container is the sandbox."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import time
from pathlib import Path

from ..fsutil import PathEscapeError, safe_path

log = logging.getLogger(__name__)

_ENV_KEYS = ("PATH", "HOME", "LANG", "TERM", "TMPDIR")
_READER_GRACE_S = 2


async def _wait_for_exit(process) -> None:
    """Return when the shell exits. Process.wait() also waits for the pipes to
    close, and a background child can keep them open after the shell is gone."""
    while process.returncode is None:
        await asyncio.sleep(0.05)


class _Capture:
    """Bounded incremental reader: keeps at most ``limit`` bytes of a stream.

    Output read so far stays on the object, so a reader cancelled while a
    stray child still holds the pipe keeps its partial output.
    """

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.chunks: list[bytes] = []
        self.kept = 0
        self.truncated = False

    async def read(self, stream) -> None:
        while True:
            chunk = await stream.read(65536)
            if not chunk:
                break
            room = max(self.limit - self.kept, 0)
            piece = chunk[:room]
            self.chunks.append(piece)
            self.kept += len(piece)
            if len(chunk) > room:
                self.truncated = True
            # keep draining to EOF, discarding beyond the cap

    @property
    def data(self) -> bytes:
        return b"".join(self.chunks)


def minimal_env(extra: tuple[str, ...] | list[str] = ()) -> dict[str, str]:
    """Allow-listed environment for model-driven child processes.

    Model-authored commands and scripts must not inherit secrets such as
    NATS_TOKEN or INFERENCE_API_KEY from the worker's environment. ``extra``
    names variables an operator explicitly chose to pass through.
    """
    return {k: os.environ[k] for k in (*_ENV_KEYS, *extra) if k in os.environ}


def harness_env(pass_var: str) -> dict[str, str]:
    """minimal_env plus the comma-separated names in the ``pass_var`` env var."""
    extra = [k.strip() for k in os.environ.get(pass_var, "").split(",") if k.strip()]
    return minimal_env(extra)


async def run_shell(
    root: Path,
    cmd: str,
    *,
    cwd: str = ".",
    timeout_s: int = 120,
    max_output_bytes: int = 65_536,
    allow_shell: bool = True,
) -> str:
    if not allow_shell:
        return json.dumps({"ok": False, "error": "shell disabled by configuration"})

    started = time.monotonic()
    try:
        workdir = safe_path(root, cwd)
        if not workdir.is_dir():
            workdir = Path(root).resolve()
        timeout = min(timeout_s if timeout_s > 0 else 120, 3600)

        process = await asyncio.create_subprocess_exec(
            "bash",
            "-c",
            cmd,
            cwd=str(workdir),
            env=minimal_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )

        def _kill() -> None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        stdout_cap = _Capture(max_output_bytes)
        stderr_cap = _Capture(max_output_bytes)
        readers = asyncio.gather(stdout_cap.read(process.stdout), stderr_cap.read(process.stderr))
        timed_out = False
        try:
            await asyncio.wait_for(_wait_for_exit(process), timeout=timeout)
        except TimeoutError:
            timed_out = True
        finally:
            # kill on timeout AND on task cancellation, and always after the
            # shell exits: a background child may still hold the pipes open.
            _kill()
            try:
                await asyncio.wait_for(process.wait(), timeout=_READER_GRACE_S)
            except Exception:  # noqa: BLE001
                pass
        try:
            await asyncio.wait_for(readers, timeout=_READER_GRACE_S)
        except TimeoutError:
            # a process that left the group still holds the pipe: keep what was read
            pass
        stdout, out_truncated = stdout_cap.data, stdout_cap.truncated
        stderr, err_truncated = stderr_cap.data, stderr_cap.truncated

        duration_ms = int((time.monotonic() - started) * 1000)
        log.info(
            "shell",
            extra={
                "cmd": cmd[:200],
                "cwd": str(workdir),
                "exit_code": process.returncode,
                "duration_ms": duration_ms,
                "timed_out": timed_out,
            },
        )
        return json.dumps(
            {
                "ok": not timed_out,
                "exit_code": process.returncode,
                "stdout": stdout.decode("utf-8", errors="replace"),
                "stderr": stderr.decode("utf-8", errors="replace"),
                "truncated": out_truncated or err_truncated,
                "timed_out": timed_out,
                "duration_ms": duration_ms,
            }
        )
    except PathEscapeError as exc:
        return json.dumps({"ok": False, "error": str(exc)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"ok": False, "error": str(exc)})
