from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
import tempfile

from packages.code_intel.git import fetch_commits, run_git

MAX_FILES = 120
MAX_FILE_BYTES = 256 * 1024
MAX_BLOB_BYTES = 16 * 1024 * 1024
MAX_LINES = 8000
MAX_HUNKS = 120
BLOB_BUDGET_EXCEEDED = "Source exceeds the comparison budget"


@dataclass(frozen=True)
class GitChange:
    status: str
    old_path: str | None
    new_path: str | None
    old_blob: str | None
    new_blob: str | None
    old_mode: str
    new_mode: str
    similarity: int | None


def _raw_changes(raw: bytes) -> list[GitChange]:
    parts = iter(raw.split(b"\0"))
    changes = []
    for header in parts:
        if not header:
            break
        old_mode, new_mode, old_oid, new_oid, status = header[1:].decode("ascii").split()
        first = next(parts).decode("utf-8", errors="replace")
        code = status[0]
        second = next(parts).decode("utf-8", errors="replace") if code in {"R", "C"} else first
        changes.append(GitChange(
            status={"A": "added", "D": "deleted", "M": "modified", "R": "renamed",
                    "C": "copied", "T": "type_changed"}.get(code, "other"),
            old_path=None if code == "A" else first,
            new_path=None if code == "D" else second,
            old_blob=None if old_mode == "000000" else old_oid,
            new_blob=None if new_mode == "000000" else new_oid,
            old_mode=old_mode, new_mode=new_mode,
            similarity=int(status[1:]) if code in {"R", "C"} and status[1:] else None,
        ))
    return changes


def physical_lines(text: str) -> list[str]:
    # Normalize Git's LF and checkout CRLF without treating vertical whitespace as newlines.
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def changed_ranges(old: list[str], new: list[str]) -> list[tuple[int, int, int, int]]:
    """Return half-open, zero-based edit ranges for both sides."""
    return [
        (old_start, old_end, new_start, new_end)
        for tag, old_start, old_end, new_start, new_end in SequenceMatcher(None, old, new).get_opcodes()
        if tag != "equal"
    ]


async def _read_blobs(directory: Path, changes: list[GitChange]) -> tuple[dict[str, bytes], dict[str, str]]:
    wanted = dict.fromkeys(
        oid for change in changes
        for oid, mode in ((change.old_blob, change.old_mode), (change.new_blob, change.new_mode))
        if oid and mode in {"100644", "100755"}
    )
    if not wanted:
        return {}, {}
    input_data = ("\n".join(wanted) + "\n").encode()
    metadata = await run_git("cat-file", "--batch-check", cwd=directory, timeout=15,
                             input_data=input_data, output_limit=64_000)
    eligible = []
    remaining = MAX_BLOB_BYTES
    omitted: dict[str, str] = {}
    for record in metadata.decode().splitlines():
        oid, kind, *fields = record.split()
        if kind != "blob":
            omitted[oid] = "Git blob unavailable"
            continue
        size = int(fields[0])
        if size > MAX_FILE_BYTES or size > remaining:
            omitted[oid] = BLOB_BUDGET_EXCEEDED
            continue
        eligible.append(oid)
        remaining -= size
    if not eligible:
        return {}, omitted

    result = await run_git("cat-file", "--batch", cwd=directory, timeout=20,
                           input_data=("\n".join(eligible) + "\n").encode(),
                           output_limit=MAX_BLOB_BYTES + 64_000)
    blobs: dict[str, bytes] = {}
    cursor = 0
    for oid in eligible:
        end = result.index(b"\n", cursor)
        actual, kind, size = result[cursor:end].decode().split()
        if actual != oid or kind != "blob":
            raise RuntimeError("Invalid Git blob response")
        cursor = end + 1
        length = int(size)
        blobs[oid] = result[cursor:cursor + length]
        cursor += length + 1
    return blobs, omitted


async def compare_git(remote: str, base: str, target: str) -> tuple[list[GitChange], dict[str, bytes], dict[str, str]]:
    if base == target:
        return [], {}, {}
    with tempfile.TemporaryDirectory(prefix="repolens_impact_") as directory:
        path = Path(directory)
        await run_git("init", "--bare", "--quiet", cwd=path, timeout=10)
        await fetch_commits(path, remote, base, target)
        output = await run_git(
            "diff", "--raw", "-z", "--no-abbrev", "--no-ext-diff", "--no-textconv",
            "--find-renames=50%", "-l500", base, target, "--", cwd=path, timeout=30,
            output_limit=8 * 1024 * 1024,
        )
        changes = _raw_changes(output)
        blobs, omitted = await _read_blobs(path, changes[:MAX_FILES])
    return changes, blobs, omitted
