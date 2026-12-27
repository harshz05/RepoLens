"use client";

import { useEffect, useRef, useState } from "react";
import { ArrowRight, GitCompareArrows, Network } from "lucide-react";
import ChatAssistant from "./ChatAssistant";
import DependencyGraph from "./DependencyGraph";
import type { SourceLocation } from "./SourceExcerpt";

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const PAGE_SIZE = 50;
const field = "rounded-lg border border-obsidian-border bg-obsidian-base px-3 py-2 text-sm text-slate-100";
const button = "inline-flex items-center gap-2 rounded-lg border border-obsidian-border px-3 py-2 text-xs font-medium text-slate-200 hover:bg-obsidian-hover disabled:opacity-40";

type Snapshot = { id: string; commit_hash: string; branch: string; processed_at: string | null };
type Location = { version_id: string; file_path: string; start_line: number; end_line: number };
type SymbolRef = { id: string; name: string; fqn: string; kind: string; entrypoint: boolean; public_api: boolean; source: Location };
type FileChange = {
  status: string;
  old_path: string | null;
  new_path: string | null;
  similarity: number | null;
  findings: string[];
  hunks: { base: Location | null; target: Location | null; base_indexed: boolean; target_indexed: boolean }[];
  symbols: { kind: string; base: SymbolRef | null; target: SymbolRef | null }[];
};
type Affected = {
  side: "base" | "target"; symbol: SymbolRef; root: SymbolRef; change: Location | null;
  distance: number; basis: "symbol" | "file"; risk: number; reasons: string[];
  path: { edge_id: string; kind: string; caller: SymbolRef; callee: SymbolRef; call_site: Location }[];
};
type Report = {
  id: string; base: Snapshot; target: Snapshot; total_files: number;
  file_counts: Record<string, number>; files: FileChange[]; impacts: Affected[]; notes: string[];
  max_depth: number; truncated: boolean;
};

async function readResponse<T>(response: Response): Promise<T> {
  const body = await response.json().catch(() => null);
  if (!response.ok || body === null) {
    throw new Error(typeof body?.detail === "string" ? body.detail : "The comparison service could not complete the request.");
  }
  return body as T;
}

export default function ImpactWorkspace({ repositoryId, repositoryName, onNavigateToSource }: {
  repositoryId: string;
  repositoryName: string;
  onNavigateToSource: (location: SourceLocation) => void;
}) {
  const api = `${API_BASE}/api/v1/repositories/${repositoryId}/impact`;
  const [snapshots, setSnapshots] = useState<Snapshot[]>([]);
  const [loadingSnapshots, setLoadingSnapshots] = useState(true);
  const [hasMoreSnapshots, setHasMoreSnapshots] = useState(false);
  const [snapshotPage, setSnapshotPage] = useState(0);
  const [snapshotRefresh, setSnapshotRefresh] = useState(0);
  const [baseId, setBaseId] = useState("");
  const [targetId, setTargetId] = useState("");
  const [report, setReport] = useState<Report | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [fileQuery, setFileQuery] = useState("");
  const [selectedFile, setSelectedFile] = useState(0);
  const [impactFilter, setImpactFilter] = useState("all");
  const [sideFilter, setSideFilter] = useState("both");
  const [selectedImpact, setSelectedImpact] = useState<Affected | null>(null);
  const [showGraph, setShowGraph] = useState(false);
  const [showChat, setShowChat] = useState(false);
  const [askAboutPath, setAskAboutPath] = useState(true);
  const comparisonRequest = useRef<AbortController | null>(null);

  useEffect(() => {
    const request = new AbortController();
    setLoadingSnapshots(true);
    setError("");
    async function load() {
      try {
        const data = await readResponse<Snapshot[]>(await fetch(
          `${api}/snapshots?offset=${snapshotPage * PAGE_SIZE}&limit=${PAGE_SIZE}`,
          { signal: request.signal },
        ));
        if (request.signal.aborted) return;
        setSnapshots((previous) => snapshotPage === 0 ? data : [...previous, ...data]);
        setHasMoreSnapshots(data.length === PAGE_SIZE);
        if (snapshotPage === 0 && data.length) {
          setTargetId(data[0].id);
          setBaseId(data.find((snapshot) => snapshot.commit_hash !== data[0].commit_hash)?.id ?? "");
        }
      } catch (failure) {
        if (!request.signal.aborted) setError(failure instanceof Error ? failure.message : "Could not load snapshots.");
      } finally {
        if (!request.signal.aborted) setLoadingSnapshots(false);
      }
    }
    void load();
    return () => request.abort();
  }, [api, snapshotPage, snapshotRefresh]);

  useEffect(() => () => comparisonRequest.current?.abort(), []);

  async function compare() {
    if (!baseId || !targetId || comparisonRequest.current) return;
    const request = new AbortController();
    comparisonRequest.current = request;
    setBusy(true);
    setError("");
    try {
      const result = await readResponse<Report>(await fetch(api, {
        method: "POST", signal: request.signal, headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ base_version_id: baseId, target_version_id: targetId }),
      }));
      if (request.signal.aborted) return;
      setReport(result);
      setFileQuery("");
      setSelectedFile(0);
      setImpactFilter("all");
      setSideFilter("both");
      setSelectedImpact(result.impacts[0] ?? null);
      setShowGraph(false);
      setShowChat(false);
      setAskAboutPath(true);
    } catch (failure) {
      if (!request.signal.aborted) setError(failure instanceof Error ? failure.message : "Could not compare these snapshots.");
    } finally {
      comparisonRequest.current = null;
      if (!request.signal.aborted) setBusy(false);
    }
  }

  function openSource(location: Location) {
    onNavigateToSource({
      versionId: location.version_id, filePath: location.file_path,
      startLine: location.start_line, endLine: location.end_line,
    });
  }

  const file = report?.files[selectedFile];
  const filteredFiles = report?.files.map((change, index) => ({ change, index })).filter(({ change }) =>
    `${change.old_path ?? ""} ${change.new_path ?? ""}`.toLowerCase().includes(fileQuery.toLowerCase()),
  ) ?? [];
  const visibleImpacts = report?.impacts.filter((item) =>
    (sideFilter === "both" || item.side === sideFilter) && (
      impactFilter === "all" || (impactFilter === "routes" && item.symbol.entrypoint) ||
      (impactFilter === "direct" && item.distance === 1) || (impactFilter === "transitive" && item.distance > 1)
    ),
  ) ?? [];
  const moduleCount = new Set(report?.impacts.map(({ symbol }) => symbol.source.file_path)).size;
  const tracedSymbols = selectedImpact
    ? [selectedImpact.root.id, ...selectedImpact.path.map((step) => step.caller.id)] : [];
  const chatSymbol = askAboutPath ? selectedImpact?.symbol : undefined;

  return (
    <section className="space-y-5" aria-label="Change impact workspace">
      <form className="glass-card space-y-4 rounded-xl border border-obsidian-border p-4"
        onSubmit={(event) => { event.preventDefault(); void compare(); }}>
        <h2 className="flex items-center gap-2 font-mono text-sm font-bold text-white">
          <GitCompareArrows className="h-4 w-4 text-electric-indigo" /> Compare indexed commits
        </h2>
        <div className="grid gap-3 sm:grid-cols-2">
          {[{ label: "Base snapshot", value: baseId, set: setBaseId },
            { label: "Target snapshot", value: targetId, set: setTargetId }].map(({ label, value, set }) => (
            <label key={label} className="flex min-w-0 flex-col gap-1 text-xs text-slate-400">
              {label}
              <select className={field} value={value} onChange={(event) => set(event.target.value)}
                disabled={loadingSnapshots && !snapshots.length}>
                <option value="">Select an indexed commit</option>
                {snapshots.map((snapshot) => (
                  <option key={snapshot.id} value={snapshot.id}>
                    {snapshot.commit_hash.slice(0, 12)} · {snapshot.branch}
                    {snapshot.processed_at ? ` · ${new Date(snapshot.processed_at).toLocaleString()}` : ""}
                  </option>
                ))}
              </select>
            </label>
          ))}
        </div>
        {snapshots.length < 2 && !loadingSnapshots && !hasMoreSnapshots && (
          <p className="text-xs text-slate-400">Index another commit using a branch or full SHA before comparing.</p>
        )}
        <div className="flex flex-wrap gap-2">
          <button type="submit" disabled={!baseId || !targetId || busy}
            className="rounded-lg bg-electric-indigo px-4 py-2 text-sm font-semibold text-white disabled:opacity-40">
            {busy ? "Comparing commits…" : "Compare commits"}
          </button>
          {hasMoreSnapshots && (
            <button type="button" className={button} disabled={loadingSnapshots}
              onClick={() => setSnapshotPage((page) => page + 1)}>Load older snapshots</button>
          )}
          <button type="button" className={button} disabled={loadingSnapshots}
            onClick={() => {
              setSnapshotPage(0);
              setSnapshotRefresh((value) => value + 1);
            }}>Refresh snapshots</button>
        </div>
        {error && <p role="alert" className="text-sm text-rose-300">{error}</p>}
        {busy && <p role="status" className="text-xs text-slate-400">Reading Git changes and tracing recorded dependencies.</p>}
      </form>

      {report && (
        <>
          <section className="glass-card rounded-xl border border-obsidian-border p-4" aria-label="Comparison summary">
            <div className="flex flex-wrap items-center gap-2 font-mono text-xs text-slate-400">
              <code>{report.base.commit_hash.slice(0, 12)}</code><ArrowRight className="h-3 w-3" />
              <code>{report.target.commit_hash.slice(0, 12)}</code>
            </div>
            <div className="mt-3 flex flex-wrap gap-x-6 gap-y-2 text-sm text-slate-300">
              <span><strong className="text-white">{report.total_files}</strong> changed files</span>
              <span><strong className="text-white">{report.impacts.length}</strong> snapshot-specific consumers</span>
              <span><strong className="text-white">{moduleCount}</strong> affected file paths</span>
              <span><strong className="text-white">{report.impacts.filter((item) => item.symbol.entrypoint).length}</strong> entry point results</span>
            </div>
            {Object.keys(report.file_counts).length > 0 && (
              <p className="mt-2 text-xs text-slate-400">{Object.entries(report.file_counts)
                .map(([status, count]) => `${count} ${status.replaceAll("_", " ")}`).join(" · ")}</p>
            )}
            {report.truncated && <p role="status" className="mt-2 text-xs text-amber-300">Some details exceeded the analysis budget.</p>}
            <details className="mt-3 text-xs text-slate-400">
              <summary className="cursor-pointer select-none text-slate-300">Coverage and scoring</summary>
              <ul className="mt-2 list-disc space-y-1 pl-4">{report.notes.map((note) => <li key={note}>{note}</li>)}</ul>
            </details>
          </section>

          <div className="grid items-start gap-4 xl:grid-cols-2">
            <section className="glass-card min-w-0 space-y-3 rounded-xl border border-obsidian-border p-4" aria-label="Changed files">
              <h3 className="text-sm font-semibold text-white">Changed files</h3>
              {report.files.length ? (
                <>
                  <input aria-label="Filter changed files" placeholder="Filter by path" value={fileQuery}
                    onChange={(event) => setFileQuery(event.target.value)} className={`w-full ${field}`} />
                  <div className="max-h-40 space-y-1 overflow-y-auto">
                    {filteredFiles.map(({ change, index }) => (
                      <button key={index} type="button" aria-pressed={selectedFile === index}
                        onClick={() => setSelectedFile(index)}
                        className="flex w-full items-start gap-2 rounded-md px-2 py-2 text-left text-xs text-slate-200 hover:bg-obsidian-hover aria-pressed:bg-electric-indigo/20">
                        <span className="shrink-0 text-electric-cyan">{change.status.replaceAll("_", " ")}</span>
                        <span className="min-w-0 break-all font-mono">{change.new_path ?? change.old_path}</span>
                      </button>
                    ))}
                    {!filteredFiles.length && <p className="p-2 text-xs text-slate-400">No paths match.</p>}
                  </div>
                </>
              ) : <p className="text-xs text-slate-400">These commits have no recorded file changes.</p>}
              {file && (
                <div className="space-y-3 border-t border-obsidian-border pt-3">
                  <h4 className="break-all font-mono text-xs text-white">{file.new_path ?? file.old_path}</h4>
                  {file.status === "renamed" && (
                    <p className="break-all text-xs text-slate-400">From {file.old_path} · {file.similarity}% Git similarity</p>
                  )}
                  {file.findings.map((finding) => <p key={finding} className="text-xs text-amber-300">{finding}</p>)}
                  <div className="max-h-52 space-y-2 overflow-y-auto">
                    {file.hunks.map((hunk, index) => (
                      <div key={index} className="flex flex-wrap gap-2">
                        {(["base", "target"] as const).map((side) => {
                          const source = hunk[side];
                          if (!source) return null;
                          const label = `${side === "base" ? "Base" : "Target"} lines ${source.start_line}–${source.end_line}`;
                          return hunk[`${side}_indexed`]
                            ? <button type="button" key={side} className={button} onClick={() => openSource(source)}>{label}</button>
                            : <span key={side} className="px-2 py-1 text-xs text-slate-400">{label} · Git range only</span>;
                        })}
                      </div>
                    ))}
                  </div>
                  <ul className="max-h-52 space-y-2 overflow-y-auto">
                    {file.symbols.map((symbol, index) => (
                      <li key={index} className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
                        <span>{symbol.kind.replaceAll("_", " ")}</span>
                        {symbol.base && <button type="button" className={button} onClick={() => openSource(symbol.base!.source)}>Base: {symbol.base.name}</button>}
                        {symbol.target && <button type="button" className={button} onClick={() => openSource(symbol.target!.source)}>Target: {symbol.target.name}</button>}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </section>

            <section className="glass-card min-w-0 space-y-3 rounded-xl border border-obsidian-border p-4" aria-label="Affected consumers">
              <h3 className="text-sm font-semibold text-white">Affected consumers</h3>
              <div className="flex flex-wrap gap-2">
                <select aria-label="Impact depth" className={field} value={impactFilter}
                  onChange={(event) => setImpactFilter(event.target.value)}>
                  <option value="all">All consumers</option><option value="direct">Direct</option>
                  <option value="transitive">Transitive</option><option value="routes">HTTP entry points</option>
                </select>
                <select aria-label="Impact snapshot" className={field} value={sideFilter}
                  onChange={(event) => setSideFilter(event.target.value)}>
                  <option value="both">Both snapshots</option><option value="base">Base snapshot</option>
                  <option value="target">Target snapshot</option>
                </select>
              </div>
              <div className="max-h-80 space-y-1 overflow-y-auto">
                {visibleImpacts.map((item) => (
                  <button key={item.symbol.id} type="button" aria-pressed={selectedImpact?.symbol.id === item.symbol.id}
                    onClick={() => { setSelectedImpact(item); setShowGraph(false); }}
                    className="block w-full rounded-md px-2 py-2 text-left hover:bg-obsidian-hover aria-pressed:bg-electric-indigo/20">
                    <span className="flex flex-wrap items-center justify-between gap-1 text-xs font-medium text-white">
                      <span>{item.symbol.name}</span><span className="text-amber-300">{item.risk}/100 review priority</span>
                    </span>
                    <span className="block break-all text-xs text-slate-400">
                      {item.side === "base" ? "Base" : "Target"} · {item.distance === 1 ? "Direct" : `${item.distance} edges`}
                      {item.symbol.entrypoint ? " · HTTP entry point" : item.symbol.public_api ? " · Exported" : ""}
                      {item.basis === "file" ? " · Module evidence" : ""} · {item.symbol.source.file_path}
                    </span>
                  </button>
                ))}
                {!visibleImpacts.length && <p className="text-xs text-slate-400">No recorded consumers match these filters.</p>}
              </div>
            </section>
          </div>

          {selectedImpact && (
            <section className="glass-card space-y-3 rounded-xl border border-obsidian-border p-4" aria-label="Impact path">
              <h3 className="break-all text-sm font-semibold text-white">Path to {selectedImpact.symbol.fqn}</h3>
              <p className="text-xs text-slate-400">{selectedImpact.side === "base" ? "Historical base snapshot" : "Target snapshot"}</p>
              <ul className="list-disc space-y-1 pl-4 text-xs text-slate-300">
                {selectedImpact.reasons.map((reason) => <li key={reason}>{reason}</li>)}
              </ul>
              <ol className="space-y-2 text-xs text-slate-300">
                {selectedImpact.path.map((step) => (
                  <li key={step.caller.id} className="flex flex-wrap items-center gap-2">
                    <span className="break-all font-mono">{step.caller.name} → {step.callee.name}</span>
                    <span className="text-slate-400">{step.kind.replaceAll("_", " ")}</span>
                    <button type="button" className={button} onClick={() => openSource(step.call_site)}>
                      {step.call_site.file_path}:{step.call_site.start_line}
                    </button>
                  </li>
                ))}
              </ol>
              <div className="flex flex-wrap gap-2">
                {selectedImpact.change && <button type="button" className={button} onClick={() => openSource(selectedImpact.change!)}>
                  Open changed lines
                </button>}
                <button type="button" className={button} onClick={() => openSource(selectedImpact.symbol.source)}>Open affected definition</button>
                <button type="button" className={button} onClick={() => setShowGraph((value) => !value)}>
                  <Network className="h-4 w-4" />{showGraph ? "Hide path graph" : "Show path in graph"}
                </button>
              </div>
              {showGraph && <DependencyGraph key={selectedImpact.symbol.id} repositoryId={repositoryId}
                versionId={selectedImpact.symbol.source.version_id} symbolIds={tracedSymbols}
                edgeIds={selectedImpact.path.map((step) => step.edge_id)}
                onNavigateToSource={onNavigateToSource} />}
            </section>
          )}

          <section className="space-y-3">
            <button type="button" className={button} onClick={() => setShowChat((value) => !value)}>
              {showChat ? "Hide impact chat" : "Ask about this comparison"}
            </button>
            {showChat && selectedImpact && (
              <label className="ml-3 inline-flex items-center gap-2 text-xs text-slate-300">
                <input type="checkbox" checked={askAboutPath} onChange={(event) => setAskAboutPath(event.target.checked)} />
                Focus on selected path
              </label>
            )}
            {showChat && (
              <div className="h-[560px]">
                <ChatAssistant key={`${report.id}:${chatSymbol?.id ?? "all"}`}
                  repositoryId={repositoryId} repositoryName={repositoryName} onSelectFile={onNavigateToSource}
                  impactContext={{ reportId: report.id, symbolId: chatSymbol?.id, subject: chatSymbol?.name }} />
              </div>
            )}
          </section>
        </>
      )}
    </section>
  );
}
