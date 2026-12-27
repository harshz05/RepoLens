import { expect, test } from "@playwright/test";

test("graph renders API source locations and filters by repository path", async ({ page }) => {
  const api = "**/api/v1/repositories";
  const headers = { "access-control-allow-origin": "*" };
  const repository = {
    id: "graph-repo",
    owner: "example",
    name: "graph",
    default_branch: "main",
    created_at: "2026-01-01T00:00:00Z",
    latest_status: "COMPLETED",
    total_files: 2,
    total_loc: 18,
    total_symbols: 2,
    total_dependencies: 1,
    total_chunks: 0,
    version_id: "newer-snapshot",
    files: [],
  };
  await page.route(api, (route) => route.fulfill({ json: [repository], headers }));
  await page.route(`${api}/graph-repo`, (route) => route.fulfill({ json: repository, headers }));
  await page.route(`${api}/graph-repo/graph`, (route) => route.fulfill({
    headers,
    json: {
      repository_id: "graph-repo",
      version_id: "snapshot",
      total_nodes: 42,
      total_edges: 1,
      files_count: 42,
      languages: { typescript: 42 },
      nodes: [
        { id: "entry", label: "init", fqn: "src/entry.ts::init", kind: "function", file_path: "src/entry.ts", line_range: [5, 9] },
        { id: "worker", label: "run", fqn: "src/worker.ts::run", kind: "function", file_path: "src/worker.ts", line_range: [12, 18] },
        ...Array.from({ length: 40 }, (_, index) => ({
          id: `other-${index}`, label: "other", fqn: `src/other-${index}.ts::other`,
          kind: "function", file_path: `src/other-${index}.ts`, line_range: [1, 2],
        })),
      ],
      edges: [
        { id: "edge", source: "entry", target: "worker", type: "call", label: "call", file_path: "src/entry.ts", line_number: 7 },
      ],
    },
  }));
  await page.route(`${api}/graph-repo/symbols/worker/dependencies`, (route) =>
    route.fulfill({ json: { callers: [], callees: [] }, headers }),
  );
  await page.route(`${api}/graph-repo/versions/snapshot/source?*`, (route) => {
    const { searchParams } = new URL(route.request().url());
    expect(searchParams.get("file_path")).toBe("src/worker.ts");
    expect(searchParams.get("start_line")).toBe("4");
    return route.fulfill({ headers, json: {
      commit_hash: "indexed-commit",
      start_line: 4,
      total_lines: 18,
      lines: Array.from({ length: 15 }, (_, index) => index === 8 ? "export function run() {" : ""),
    } });
  });

  const browserErrors: string[] = [];
  page.on("pageerror", (error) => browserErrors.push(error.message));
  await page.goto("/");

  await expect(page.getByText("42 Nodes")).toBeVisible();
  await expect(page.getByText("1 Edges")).toBeVisible();
  await expect(page.getByText("L12", { exact: true })).toBeVisible();
  await expect(page.locator(".react-flow__node").getByText("src/worker.ts", { exact: true })).toBeVisible();

  const fileFilter = page.getByRole("combobox");
  await fileFilter.selectOption("src/entry.ts");
  await expect(page.getByText("1 Nodes")).toBeVisible();
  await expect(page.getByText("0 Edges")).toBeVisible();
  await expect(page.getByText("L12", { exact: true })).toHaveCount(0);

  await fileFilter.selectOption("ALL");
  await page.getByPlaceholder("Search symbols or files...").fill("worker.ts");
  await expect(page.getByText("1 Nodes")).toBeVisible();
  await expect(page.getByText("L12", { exact: true })).toBeVisible();
  await page.locator(".react-flow").scrollIntoViewIfNeeded();
  await expect(page.locator('.react-flow__node[data-id="worker"]')).toBeInViewport();
  expect(browserErrors).toEqual([]);
  await page.locator(".react-flow__node").getByText("run", { exact: true }).click();
  await page.getByRole("button", { name: "Open indexed source" }).click();
  const excerpt = page.getByRole("region", { name: "Indexed source" });
  await expect(excerpt.getByText("indexed-commit")).toBeVisible();
  await expect(excerpt.locator('[aria-current="location"] code')).toHaveText("export function run() {");
});
