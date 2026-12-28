import { expect, test } from "@playwright/test";

test("ingestion reconnects and observes the current state of the same run", async ({ page }) => {
  const api = "**/api/v1/repositories";
  const headers = { "access-control-allow-origin": "*" };
  const repo = {
    id: "repo", owner: "example", name: "project", default_branch: "main",
    created_at: "2026-01-01T00:00:00Z", latest_status: "COMPLETED", version_id: "snapshot",
    total_files: 0, total_symbols: 0, total_dependencies: 0, total_chunks: 0, total_loc: 0, files: [],
  };
  let connections = 0;
  let submissions = 0;
  await page.route(api, (route) => route.fulfill({ headers, json: [] }));
  await page.route(`${api}/repo`, (route) => route.fulfill({ headers, json: repo }));
  await page.route(`${api}/repo/graph`, (route) => route.fulfill({ headers, json: { nodes: [], edges: [] } }));
  await page.route(`${api}/ingest`, (route) => {
    submissions++;
    return route.fulfill({ status: 201, headers, json: { repository_id: "repo", analysis_run_id: "original" } });
  });
  await page.route(`${api}/events/original`, (route) => {
    connections++;
    const state = connections === 1
      ? { step: "CLONING", progress: 10, details: "Cloning from worker A" }
      : { step: "COMPLETED", progress: 100, details: "Snapshot published by worker B" };
    return route.fulfill({ headers, contentType: "text/event-stream", body: `retry: 50\ndata: ${JSON.stringify(state)}\n\n` });
  });

  await page.goto("/");
  await page.getByRole("button", { name: "Run AST & Vector Pipeline" }).click();
  await expect(page.getByText("STEP: COMPLETED")).toBeVisible();
  await expect(page.getByRole("button", { name: "Run AST & Vector Pipeline" })).toBeEnabled();
  await expect(page.getByText("Active:")).toContainText("example/project");
  expect(connections).toBe(2);
  expect(submissions).toBe(1);
});
