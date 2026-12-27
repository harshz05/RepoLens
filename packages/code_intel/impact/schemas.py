from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ImpactRequest(BaseModel):
    base_version_id: str = Field(min_length=1, max_length=36)
    target_version_id: str = Field(min_length=1, max_length=36)


class SnapshotRef(BaseModel):
    id: str
    commit_hash: str
    branch: str
    processed_at: datetime | None = None


class Location(BaseModel):
    version_id: str
    file_path: str
    start_line: int
    end_line: int


class SymbolRef(BaseModel):
    id: str
    name: str
    fqn: str
    kind: str
    entrypoint: bool = False
    public_api: bool = False
    source: Location


class Hunk(BaseModel):
    base: Location | None
    target: Location | None
    base_indexed: bool = False
    target_indexed: bool = False


class SymbolChange(BaseModel):
    kind: Literal["modified", "added", "deleted", "base_edit", "target_edit"]
    base: SymbolRef | None = None
    target: SymbolRef | None = None


class FileChange(BaseModel):
    status: str
    old_path: str | None
    new_path: str | None
    similarity: int | None = None
    findings: list[str] = Field(default_factory=list)
    hunks: list[Hunk] = Field(default_factory=list)
    symbols: list[SymbolChange] = Field(default_factory=list)


class ImpactStep(BaseModel):
    edge_id: str = ""
    kind: str
    caller: SymbolRef
    callee: SymbolRef
    call_site: Location


class AffectedSymbol(BaseModel):
    side: Literal["base", "target"]
    symbol: SymbolRef
    root: SymbolRef
    change: Location | None
    distance: int
    basis: Literal["symbol", "file"]
    path: list[ImpactStep]
    risk: int
    reasons: list[str]


class ImpactReportSchema(BaseModel):
    id: str
    base: SnapshotRef
    target: SnapshotRef
    total_files: int
    file_counts: dict[str, int]
    files: list[FileChange]
    impacts: list[AffectedSymbol]
    notes: list[str]
    max_depth: int
    truncated: bool


class ExplainImpactRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    symbol_id: str | None = Field(default=None, max_length=36)


class ImpactCitation(Location):
    evidence_id: str
    kind: Literal["change", "dependency", "definition"]
    title: str
    snippet: str


class ExplainImpactResponse(BaseModel):
    message_id: str
    response: str
    citations: list[ImpactCitation]
    generated_by: Literal["gemini", "evidence_summary"]
