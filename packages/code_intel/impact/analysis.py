import asyncio
from collections import defaultdict
import json
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from packages.code_intel.impact.git_diff import (
    BLOB_BUDGET_EXCEEDED, MAX_FILES, MAX_HUNKS, MAX_LINES, GitChange, changed_ranges, compare_git, physical_lines,
)
from packages.code_intel.impact.schemas import (
    AffectedSymbol, FileChange, Hunk, ImpactReportSchema, ImpactStep, Location,
    SnapshotRef, SymbolChange, SymbolRef,
)
from packages.code_intel.parsers.registry import parser_registry
from packages.db.models import Dependency, File, FileContent, RepositoryVersion, Symbol

MAX_DEPTH = 4
MAX_ROOTS = 160
MAX_ROWS = 160
MAX_EDGES_PER_LEVEL = 2400
MAX_SYMBOLS_PER_FILE = 50
EDGE_TYPES = ("call", "method_call", "instantiates", "inheritance")
LINE_BUDGET_EXCEEDED = "Line count exceeds the comparison budget"


def snapshot_ref(version: RepositoryVersion) -> SnapshotRef:
    return SnapshotRef(id=version.id, commit_hash=version.commit_hash, branch=version.branch,
                       processed_at=version.processed_at)


def symbol_ref(symbol: Symbol, file: File) -> SymbolRef:
    try:
        metadata = json.loads(symbol.metadata_json or "{}")
    except ValueError:
        metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}
    entrypoint = symbol.kind == "api_endpoint" and bool(metadata.get("route"))
    return SymbolRef(
        id=symbol.id, name=symbol.name, fqn=symbol.fully_qualified_name, kind=symbol.kind,
        entrypoint=entrypoint, public_api=entrypoint or metadata.get("exported") is True,
        source=Location(version_id=file.repository_version_id, file_path=file.path,
                        start_line=symbol.start_line, end_line=min(symbol.end_line, file.line_count)),
    )


async def _indexed_files(session: AsyncSession, version_id: str, paths: set[str]):
    if not paths:
        return {}, {}
    rows = (await session.execute(
        select(File, FileContent.content).outerjoin(FileContent)
        .where(File.repository_version_id == version_id, File.path.in_(paths))
    )).all()
    files = {file.path: (file, content) for file, content in rows}
    symbols: dict[str, list[SymbolRef]] = defaultdict(list)
    if rows:
        by_id = {file.id: file for file, _ in rows}
        result = await session.scalars(
            select(Symbol).where(Symbol.file_id.in_(by_id)).order_by(Symbol.start_line, Symbol.end_line, Symbol.id)
        )
        for symbol in result:
            file = by_id[symbol.file_id]
            if 1 <= symbol.start_line <= min(symbol.end_line, file.line_count):
                symbols[file.path].append(symbol_ref(symbol, file))
    return files, symbols


def _hunk_location(version_id: str, path: str | None, start: int, end: int) -> Location | None:
    if path is None or start == end:
        return None
    return Location(version_id=version_id, file_path=path, start_line=start + 1, end_line=end)


def _symbols_at_hunks(symbols: list[SymbolRef], locations: list[Location | None]) -> dict[str, Location]:
    touched = {}
    for hunk in locations:
        if hunk is None:
            continue
        candidates = [
            symbol for symbol in symbols
            if symbol.source.start_line <= hunk.end_line and symbol.source.end_line >= hunk.start_line
        ]
        for symbol in candidates:
            start = max(hunk.start_line, symbol.source.start_line)
            end = min(hunk.end_line, symbol.source.end_line)
            if any(
                inner.id != symbol.id
                and symbol.source.start_line <= inner.source.start_line <= start
                and end <= inner.source.end_line <= symbol.source.end_line
                and (inner.source.start_line, inner.source.end_line) != (symbol.source.start_line, symbol.source.end_line)
                for inner in candidates
            ):
                continue
            touched.setdefault(symbol.id, hunk.model_copy(update={"start_line": start, "end_line": end}))
    return touched


def _lexical_symbols(symbols: list[SymbolRef]) -> dict[str, list[SymbolRef]]:
    grouped: dict[str, list[SymbolRef]] = defaultdict(list)
    for symbol in symbols:
        grouped[symbol.fqn.split("::", 1)[-1]].append(symbol)
    return grouped


def _match_symbols(
    old: list[SymbolRef], new: list[SymbolRef], hunk_refs: list[Hunk],
    old_reliable: bool, new_reliable: bool,
) -> tuple[list[SymbolChange], dict[str, Location], dict[str, Location], bool]:
    old_touched = _symbols_at_hunks(old, [hunk.base for hunk in hunk_refs])
    new_touched = _symbols_at_hunks(new, [hunk.target for hunk in hunk_refs])
    old_names, new_names = _lexical_symbols(old), _lexical_symbols(new)
    changes = []
    ambiguous = False
    for name in sorted(old_names.keys() | new_names.keys()):
        left, right = old_names.get(name, []), new_names.get(name, [])
        if not any(s.id in old_touched for s in left) and not any(s.id in new_touched for s in right):
            continue
        if len(left) > 1 or len(right) > 1:
            ambiguous = True
            changes.extend(SymbolChange(kind="base_edit", base=s) for s in left if s.id in old_touched)
            changes.extend(SymbolChange(kind="target_edit", target=s) for s in right if s.id in new_touched)
        elif left and right:
            changes.append(SymbolChange(kind="modified", base=left[0], target=right[0]))
        elif left:
            changes.append(SymbolChange(kind="deleted" if new_reliable else "base_edit", base=left[0]))
        elif right:
            changes.append(SymbolChange(kind="added" if old_reliable else "target_edit", target=right[0]))
    return changes, old_touched, new_touched, ambiguous


def _git_lines(change: GitChange, blobs: dict[str, bytes], omitted: dict[str, str]):
    result = []
    for oid, mode in ((change.old_blob, change.old_mode), (change.new_blob, change.new_mode)):
        if oid is None:
            result.append([])
            continue
        if mode not in {"100644", "100755"}:
            return None, "Git entry is a symlink, submodule, or unsupported type"
        if oid not in blobs:
            return None, omitted.get(oid, "Git source unavailable")
        if b"\0" in blobs[oid]:
            return None, "Binary content has no source ranges"
        try:
            lines = physical_lines(blobs[oid].decode("utf-8"))
        except UnicodeDecodeError:
            return None, "Source is not UTF-8"
        if len(lines) > MAX_LINES:
            return None, LINE_BUDGET_EXCEEDED
        result.append(lines)
    return (result[0], result[1]), None


def _verify_source(
    path: str | None, lines: list[str], indexed: dict, findings: list[str], side: str,
) -> tuple[bool, bool]:
    """Return whether indexed source matches and whether symbols can be mapped."""
    if path is None:
        return False, True
    row = indexed.get(path)
    parsed_language = parser_registry.get_parser_for_path(path) is not None
    if not parsed_language:
        findings.append(f"{side}: no symbol parser for this file")
    if row is None or row[1] is None:
        findings.append(f"{side}: no stored source in this snapshot")
        return False, False
    if "\ufffd" in path or physical_lines(row[1]) != lines:
        findings.append(f"{side}: indexed source does not match the Git blob")
        return False, False
    if not parsed_language:
        return True, False
    context = parser_registry.parse_file(row[1].encode("utf-8"), path)
    if context is None or context.has_syntax_errors:
        findings.append(f"{side}: syntax errors prevent reliable symbol mapping")
        return True, False
    return True, True


def _assess(symbol: SymbolRef, depth: int, basis: str) -> tuple[int, list[str]]:
    reasons = [
        "Direct recorded dependency" if depth == 1 else f"Transitive recorded dependency at depth {depth}",
    ]
    score = max(12, 45 - (depth - 1) * 9)
    if symbol.entrypoint:
        score += 30
        reasons.append("Recognized HTTP entry point")
    elif symbol.public_api:
        score += 18
        reasons.append("Statically exported symbol")
    if basis == "file":
        score = min(28, score)
        reasons.append("Module-level evidence only. The specific changed definition is unknown.")
    reasons.append("Static graph evidence. Runtime dispatch and unresolved calls can be absent.")
    return score, reasons


async def _walk(
    session: AsyncSession,
    version_id: str,
    side: Literal["base", "target"],
    roots: dict[str, tuple[SymbolRef, Location | None]],
    file_seeds: set[str],
) -> tuple[list[AffectedSymbol], bool]:
    caller = aliased(Symbol)
    callee = aliased(Symbol)
    caller_file = aliased(File)
    callee_file = aliased(File)
    stmt = (
        select(Dependency, caller, caller_file, callee, callee_file)
        .join(caller, Dependency.caller_symbol_id == caller.id)
        .join(caller_file, caller.file_id == caller_file.id)
        .join(callee, Dependency.callee_symbol_id == callee.id)
        .join(callee_file, callee.file_id == callee_file.id)
        .where(
            caller_file.repository_version_id == version_id, callee_file.repository_version_id == version_id,
            Dependency.file_id == caller_file.id, Dependency.dependency_type.in_(EDGE_TYPES),
        )
        .order_by(caller_file.path, caller.start_line, callee_file.path, callee.start_line,
                  Dependency.line_number, Dependency.id)
        .limit(MAX_EDGES_PER_LEVEL + 1)
    )
    frontier = {key: (root, change, []) for key, (root, change) in list(roots.items())[:MAX_ROOTS]}
    seen = set(roots)
    results = []
    truncated = len(roots) > MAX_ROOTS
    for depth in range(1, MAX_DEPTH + 1):
        if not frontier:
            break
        rows = (await session.execute(stmt.where(callee.id.in_(frontier)))).all()
        truncated |= len(rows) > MAX_EDGES_PER_LEVEL
        next_frontier = {}
        for dependency, caller_row, origin, callee_row, destination in rows[:MAX_EDGES_PER_LEVEL]:
            if caller_row.id in seen:
                continue
            if len(results) >= MAX_ROWS:
                return results, True
            seen.add(caller_row.id)
            root, change, prior_path = frontier[callee_row.id]
            step = _step(dependency, caller_row, origin, callee_row, destination)
            path = [*prior_path, step]
            score, reasons = _assess(step.caller, depth, "symbol")
            results.append(AffectedSymbol(side=side, symbol=step.caller, root=root, change=change,
                                          distance=depth, basis="symbol", path=path, risk=score, reasons=reasons))
            next_frontier[caller_row.id] = (root, change, path)
        frontier = next_frontier

    if frontier and not truncated:
        remaining = await session.execute(
            stmt.where(callee.id.in_(frontier), caller.id.not_in(seen)).order_by(None).limit(1)
        )
        truncated = remaining.first() is not None
    if file_seeds:
        rows = (await session.execute(stmt.where(callee_file.id.in_(file_seeds), caller_file.id != callee_file.id))).all()
        truncated |= len(rows) > MAX_EDGES_PER_LEVEL
        for dependency, caller_row, origin, callee_row, destination in rows[:MAX_EDGES_PER_LEVEL]:
            if caller_row.id in seen:
                continue
            if len(results) >= MAX_ROWS:
                return results, True
            seen.add(caller_row.id)
            step = _step(dependency, caller_row, origin, callee_row, destination)
            score, reasons = _assess(step.caller, 1, "file")
            results.append(AffectedSymbol(side=side, symbol=step.caller, root=step.callee, change=None, distance=1,
                                          basis="file", path=[step], risk=score, reasons=reasons))
    return results, truncated


def _step(edge: Dependency, caller: Symbol, origin: File, callee: Symbol, destination: File) -> ImpactStep:
    return ImpactStep(
        edge_id=f"edge-{edge.id}", kind=edge.dependency_type,
        caller=symbol_ref(caller, origin), callee=symbol_ref(callee, destination),
        call_site=Location(version_id=origin.repository_version_id, file_path=origin.path,
                           start_line=edge.line_number, end_line=edge.line_number),
    )


async def build_report(session: AsyncSession, report_id: str, remote: str,
                       base: RepositoryVersion, target: RepositoryVersion) -> ImpactReportSchema:
    changes, blobs, omitted = await compare_git(remote, base.commit_hash, target.commit_hash)
    selected = changes[:MAX_FILES]
    old_files, old_symbols = await _indexed_files(
        session, base.id, {c.old_path for c in selected if c.old_path and c.old_blob in blobs},
    )
    new_files, new_symbols = await _indexed_files(
        session, target.id, {c.new_path for c in selected if c.new_path and c.new_blob in blobs},
    )
    counts: dict[str, int] = defaultdict(int)
    for change in changes:
        counts[change.status] += 1
    files = []
    old_roots: dict[str, tuple[SymbolRef, Location | None]] = {}
    new_roots: dict[str, tuple[SymbolRef, Location | None]] = {}
    old_modules, new_modules = set(), set()
    truncated = len(changes) > MAX_FILES
    for change in selected:
        row = FileChange(status=change.status, old_path=change.old_path, new_path=change.new_path,
                         similarity=change.similarity)
        files.append(row)
        if change.old_blob and change.old_blob == change.new_blob:
            row.findings.append("Content unchanged. Git recorded a path or mode change.")
            if change.status == "renamed":
                if change.old_path in old_files:
                    old_modules.add(old_files[change.old_path][0].id)
                if change.new_path in new_files:
                    new_modules.add(new_files[change.new_path][0].id)
            continue
        lines, issue = _git_lines(change, blobs, omitted)
        if lines is None:
            row.findings.append(issue)
            truncated |= issue in {BLOB_BUDGET_EXCEEDED, LINE_BUDGET_EXCEEDED}
            continue
        old_lines, new_lines = lines
        ranges = await asyncio.to_thread(changed_ranges, old_lines, new_lines)
        if not ranges:
            row.findings.append("Git detected a change without a changed physical line")
        if len(ranges) > MAX_HUNKS:
            row.findings.append("Some source ranges exceeded the per-file display budget")
            truncated = True
        old_indexed, old_ok = _verify_source(change.old_path, old_lines, old_files, row.findings, "Base")
        new_indexed, new_ok = _verify_source(change.new_path, new_lines, new_files, row.findings, "Target")
        row.hunks = [
            Hunk(base=_hunk_location(base.id, change.old_path, a, b),
                 target=_hunk_location(target.id, change.new_path, c, d),
                 base_indexed=old_indexed and a != b, target_indexed=new_indexed and c != d)
            for a, b, c, d in ranges[:MAX_HUNKS]
        ]
        old_items = old_symbols.get(change.old_path, []) if old_ok else []
        new_items = new_symbols.get(change.new_path, []) if new_ok else []
        symbols, old_touched, new_touched, ambiguous = _match_symbols(
            old_items, new_items, row.hunks, old_ok, new_ok,
        )
        if ambiguous:
            row.findings.append("Duplicate qualified names were not paired across snapshots")
        if len(symbols) > MAX_SYMBOLS_PER_FILE:
            row.findings.append("Some changed definitions exceeded the per-file display budget")
            truncated = True
        row.symbols = symbols[:MAX_SYMBOLS_PER_FILE]
        if not row.symbols and ranges:
            row.findings.append("No indexed definition intersects these edits")
        for symbol in row.symbols:
            if symbol.base is not None:
                old_roots[symbol.base.id] = (symbol.base, old_touched.get(symbol.base.id))
            if symbol.target is not None:
                new_roots[symbol.target.id] = (symbol.target, new_touched.get(symbol.target.id))
        if ranges and old_indexed and not any(symbol.base for symbol in row.symbols):
            old_modules.add(old_files[change.old_path][0].id)
        if ranges and new_indexed and not any(symbol.target for symbol in row.symbols):
            new_modules.add(new_files[change.new_path][0].id)

    older, old_truncated = await _walk(session, base.id, "base", old_roots, old_modules)
    newer, new_truncated = await _walk(session, target.id, "target", new_roots, new_modules)
    impacts = sorted(older + newer, key=lambda item: (
        -item.risk, item.distance, item.side != "target", item.symbol.fqn,
    ))
    notes = [
        "Paths run from the changed dependency to its recorded callers. Base paths show historical dependencies.",
        "Each affected symbol shows one shortest path per snapshot. An empty graph result is not evidence of no impact.",
        "The review priority is a heuristic, not a defect probability. Depth is capped at four edges.",
        "Git rename detection is heuristic and bounds exhaustive candidate matching on large diffs.",
    ]
    if not changes and base.commit_hash == target.commit_hash:
        notes.append("Both snapshots reference the same Git commit.")
    if len(changes) > MAX_FILES:
        notes.append(f"Changed-file totals cover the full diff. Only the first {MAX_FILES} files were analyzed.")
    if old_truncated or new_truncated:
        notes.append("The traversal reached a result, root, edge, or depth budget. Additional impacts may exist.")
    return ImpactReportSchema(
        id=report_id, base=snapshot_ref(base), target=snapshot_ref(target),
        total_files=len(changes), file_counts=counts, files=files, impacts=impacts,
        notes=notes, max_depth=MAX_DEPTH, truncated=truncated or old_truncated or new_truncated,
    )
