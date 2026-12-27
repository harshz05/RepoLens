import { expect, test } from "@playwright/test";

test("compares commits, opens a historical path, and follows chat evidence", async ({ page }) => {
  const api = "**/api/v1/repositories";
  const headers = { "access-control-allow-origin": "*" };
  const repo = {
    id: "comparison-repo", owner: "example", name: "service", default_branch: "main", version_id: "after",
    created_at: "2026-01-01T00:00:00Z", latest_status: "COMPLETED", total_files: 2, total_loc: 35,
    total_symbols: 2, total_dependencies: 1, total_chunks: 2, files: [],
  };
  const base = { id: "before", commit_hash: "a".repeat(40), branch: "(detached)" };
  const target = { id: "after", commit_hash: "b".repeat(40), branch: "main" };
  const rootLocation = { version_id: base.id, file_path: "old.ts", start_line: 8, end_line: 8 };
  const callerLocation = { version_id: base.id, file_path: "route.ts", start_line: 17, end_line: 17 };
  const root = { id: "old-method", name: "lookup", fqn: "old.ts::lookup", kind: "function", source: rootLocation };
  const caller = {
    id: "route", name: "handler", fqn: "route.ts::handler", kind: "api_endpoint",
    source: callerLocation, entrypoint: true, public_api: true,
  };
  const report = {
    id: "impact-report", base, target, total_files: 1, file_counts: { deleted: 1 }, truncated: false,
    max_depth: 4, notes: ["The score is heuristic."],
    files: [{
      status: "deleted", old_path: "old.ts", new_path: null, findings: [],
      hunks: [{ base: rootLocation, target: null, base_indexed: true, target_indexed: false }],
      symbols: [{ kind: "deleted", base: root, target: null }],
    }],
    impacts: [{
      side: "base", symbol: caller, root, change: rootLocation, distance: 1,
      basis: "symbol", risk: 75, reasons: ["Direct recorded dependency", "Recognized HTTP entry point"],
      path: [{ edge_id: "call", kind: "call", caller, callee: root, call_site: callerLocation }],
    }],
  };
  await page.route(api, (route) => route.fulfill({ json: [repo], headers }));
  await page.route(`${api}/comparison-repo`, (route) => route.fulfill({ json: repo, headers }));
  await page.route(`${api}/comparison-repo/graph`, (route) =>
    route.fulfill({ json: { nodes: [], edges: [] }, headers }),
  );
  await page.route(`${api}/comparison-repo/impact/snapshots?*`, (route) =>
    route.fulfill({ json: [target, base], headers }),
  );
  await page.route(`${api}/comparison-repo/impact`, (route) => {
    expect(route.request().postDataJSON()).toEqual({ base_version_id: base.id, target_version_id: target.id });
    return route.fulfill({ json: report, headers });
  });
  await page.route(`${api}/comparison-repo/graph?*`, (route) => {
    const params = new URL(route.request().url()).searchParams;
    expect(params.get("version_id")).toBe(base.id);
    expect(params.getAll("symbols")).toEqual(["old-method", "route"]);
    return route.fulfill({ headers, json: {
      version_id: base.id, total_nodes: 2, total_edges: 1,
      nodes: [root, caller].map((symbol) => ({
        ...symbol, label: symbol.name, file_path: symbol.source.file_path,
        line_range: [symbol.source.start_line, symbol.source.end_line],
      })),
      edges: [
        { id: "call", source: caller.id, target: root.id, label: "call" },
        { id: "extra", source: root.id, target: caller.id, label: "call" },
      ],
    } });
  });
  await page.route(`${api}/comparison-repo/impact/impact-report/explain`, (route) => {
    const payload = route.request().postDataJSON();
    if (payload.message === "Which API routes depend on this module?") {
      expect(payload).toEqual({ message: "Which API routes depend on this module?" });
    } else {
      expect(payload).toEqual({ message: "What could break if I change this function?", symbol_id: caller.id });
    }
    return route.fulfill({ headers, json: {
      message_id: "answer", response: "The old handler called lookup [E1].", generated_by: "evidence_summary",
      citations: [{ ...callerLocation, title: "Call site", evidence_id: "E1", kind: "dependency", snippet: "return lookup();" }],
    } });
  });
  await page.route(`${api}/comparison-repo/versions/before/source?*`, (route) => {
    const params = new URL(route.request().url()).searchParams;
    expect(params.get("file_path")).toBe("route.ts");
    const start = Number(params.get("start_line"));
    return route.fulfill({ headers, json: {
      commit_hash: base.commit_hash, total_lines: 17, start_line: start,
      lines: Array.from({ length: 18 - start }, (_, index) => index + start === 17 ? "return lookup();" : ""),
    } });
  });

  await page.goto("/");
  await expect(page.getByText("Active:")).toContainText("example/service");
  await page.getByRole("button", { name: "Change Impact", exact: true }).click();
  await expect(page.getByLabel("Target snapshot")).toHaveValue(target.id);
  await page.getByRole("button", { name: "Compare commits" }).click();
  await expect(page.getByRole("region", { name: "Comparison summary" })).toContainText("1 changed files");
  await expect(page.getByText("Historical base snapshot")).toBeVisible();
  await page.getByRole("button", { name: "Show path in graph" }).click();
  await expect(page.locator(".react-flow")).toBeVisible();
  await expect(page.getByText("1 Edges", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Ask about this comparison" }).click();
  await page.getByRole("button", { name: "What could break if I change this function?" }).click();
  await expect(page.getByText("The old handler called lookup [E1].")).toBeVisible();
  await page.getByRole("button", { name: "[E1] route.ts:17", exact: true }).click();
  const source = page.getByRole("region", { name: "Indexed source" });
  await expect(source).toContainText(base.commit_hash);
  await expect(source.locator('[aria-current="location"] code')).toHaveText("return lookup();");
  await page.getByRole("button", { name: "Change Impact", exact: true }).click();
  await expect(page.getByRole("region", { name: "Comparison summary" })).toBeVisible();
  await page.getByRole("checkbox", { name: "Focus on selected path" }).uncheck();
  await page.getByRole("button", { name: "Which API routes depend on this module?" }).click();
  await expect(page.getByText("The old handler called lookup [E1].")).toBeVisible();
});
