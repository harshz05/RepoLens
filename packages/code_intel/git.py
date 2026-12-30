import asyncio
import os
from pathlib import Path
import re


COMMIT_SHA = re.compile(r"[0-9a-f]{40}")


class GitError(RuntimeError):
    pass


async def run_git(
    *args: str, cwd: Path | None = None, timeout: float,
    input_data: bytes | None = None, output_limit: int | None = None,
) -> bytes:
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    config = ()
    if os.getenv("REPOLENS_ENV") == "production":
        environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        config = (
            "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
            "-c", "http.followRedirects=false", "-c", "credential.helper=",
        )
    process = await asyncio.create_subprocess_exec(
        "git", *config, *args, cwd=cwd, env=environment,
        stdin=asyncio.subprocess.PIPE if input_data is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    if output_limit is None:
        output = asyncio.create_task(process.communicate(input_data))
    else:
        async def bounded_output() -> tuple[bytes, bytes]:
            async def send_input() -> None:
                if process.stdin is not None:
                    try:
                        process.stdin.write(input_data or b"")
                        await process.stdin.drain()
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    finally:
                        process.stdin.close()

            async def read_stdout() -> bytes:
                data = bytearray()
                while chunk := await process.stdout.read(65536):
                    data.extend(chunk)
                    if len(data) > output_limit:
                        process.kill()
                        await process.stdout.read()
                        raise GitError("Git output exceeded the comparison budget")
                return bytes(data)

            stdout, stderr, _ = await asyncio.gather(
                read_stdout(), process.stderr.read(), send_input(), return_exceptions=True,
            )
            await process.wait()
            if isinstance(stdout, BaseException):
                raise stdout
            if isinstance(stderr, BaseException):
                raise stderr
            return stdout, stderr

        output = asyncio.create_task(bounded_output())

    try:
        stdout, stderr = await asyncio.wait_for(asyncio.shield(output), timeout)
    except (TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await asyncio.gather(output, return_exceptions=True)
        raise
    if process.returncode:
        if config:
            raise GitError(f"Git {args[0]} failed; check repository access and the requested ref")
        message = stderr.decode("utf-8", errors="replace").strip()
        raise GitError(message or f"git {args[0]} failed")
    return stdout


async def fetch_commits(directory: Path, remote: str, *shas: str) -> None:
    if not shas or any(not COMMIT_SHA.fullmatch(sha) for sha in shas):
        raise ValueError("Expected full Git commit IDs")
    await run_git(
        "fetch", "--quiet", "--depth", "1", "--no-tags", "--no-recurse-submodules",
        "--", remote, *dict.fromkeys(shas), cwd=directory, timeout=90,
    )
