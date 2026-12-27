"use client";

import { useEffect, useRef, useState } from "react";

export interface SourceLocation {
  versionId: string;
  filePath: string;
  startLine: number;
  endLine: number;
}

interface SourceWindow {
  commit_hash: string;
  start_line: number;
  total_lines: number;
  lines: string[];
}

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const PAGE_SIZE = 100;

export default function SourceExcerpt({ repositoryId, location }: {
  repositoryId: string;
  location: SourceLocation;
}) {
  const { versionId, filePath, startLine, endLine } = location;
  const [firstLine, setFirstLine] = useState(Math.max(1, startLine - 8));
  const [source, setSource] = useState<SourceWindow | null>(null);
  const [error, setError] = useState<string | null>(null);
  const markedLine = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const request = new AbortController();
    const query = new URLSearchParams({ file_path: filePath, start_line: String(firstLine), limit: String(PAGE_SIZE) });
    async function loadSource() {
      setSource(null);
      setError(null);
      try {
        const response = await fetch(
          `${API_BASE}/api/v1/repositories/${repositoryId}/versions/${versionId}/source?${query}`,
          { signal: request.signal },
        );
        if (!response.ok) {
          const body = await response.json().catch(() => null);
          throw new Error(typeof body?.detail === "string" ? body.detail : "Source is unavailable.");
        }
        const data: SourceWindow = await response.json();
        if (!request.signal.aborted) setSource(data);
      } catch (failure) {
        if (!request.signal.aborted) {
          setError(failure instanceof Error ? failure.message : "Could not load source.");
        }
      }
    }
    void loadSource();
    return () => request.abort();
  }, [repositoryId, versionId, filePath, firstLine]);

  useEffect(() => {
    markedLine.current?.scrollIntoView({ block: "nearest" });
  }, [source]);

  const lastLine = source ? source.start_line + source.lines.length - 1 : firstLine;
  return (
    <section aria-label="Indexed source" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="break-all font-mono text-sm font-bold text-white">{filePath}</h3>
          {source && (
            <p className="text-xs text-gray-400">
              Commit <code>{source.commit_hash}</code> · Lines {source.start_line}–{lastLine} of {source.total_lines}
            </p>
          )}
        </div>
        {source && (
          <div className="flex gap-2 text-xs">
            <button className="rounded border border-obsidian-border px-2 py-1 disabled:opacity-40"
              disabled={firstLine === 1} onClick={() => setFirstLine(Math.max(1, firstLine - PAGE_SIZE))}>
              Previous lines
            </button>
            <button className="rounded border border-obsidian-border px-2 py-1 disabled:opacity-40"
              disabled={lastLine >= source.total_lines} onClick={() => setFirstLine(lastLine + 1)}>
              Next lines
            </button>
          </div>
        )}
      </div>
      {error && <p role="alert" className="text-sm text-electric-rose">{error}</p>}
      {!source && !error && <p role="status" className="text-sm text-gray-400">Loading indexed source...</p>}
      {source && (
        <div className="max-h-96 overflow-auto rounded-lg border border-obsidian-border bg-obsidian-base font-mono text-xs">
          {source.lines.map((text, offset) => {
            const line = source.start_line + offset;
            const highlighted = line >= startLine && line <= endLine;
            return (
              <div key={line} ref={line === startLine ? markedLine : undefined}
                aria-current={line === startLine ? "location" : undefined}
                className={`grid min-w-max grid-cols-[4rem_1fr] ${highlighted ? "bg-electric-indigo/20 text-white" : "text-gray-300"}`}>
                <span aria-hidden="true" className="select-none px-3 text-right text-gray-400">{line}</span>
                <code className="whitespace-pre pr-4">{text || " "}</code>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
