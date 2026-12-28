import { expect, test } from "@playwright/test";

test("search explains a candidate-budget refusal and can retry in exact mode", async ({ page }) => {
  const api = "**/api/v1/repositories";
  const headers = { "access-control-allow-origin": "*" };
  const repository = {
    id: "large", owner: "example", name: "large", default_branch: "main",
    created_at: "2026-01-01T00:00:00Z", latest_status: "COMPLETED",
    version_id: "snapshot", files: [], language_breakdown: { python: 1 },
    total_files: 0, total_symbols: 0, total_dependencies: 0, total_chunks: 0, total_loc: 0,
  };
  const refusal = "Semantic search exceeds its 10,416-candidate budget. Narrow by file, language or symbol kind, or use exact search.";
  const modes: string[] = [];

  await page.route(api, (route) => route.fulfill({ json: [repository], headers }));
  await page.route(`${api}/large`, (route) => route.fulfill({ json: repository, headers }));
  await page.route(`${api}/large/graph`, (route) => route.fulfill({ json: { nodes: [], edges: [] }, headers }));
  await page.route(`${api}/large/search`, (route) => {
    const { mode } = route.request().postDataJSON();
    modes.push(mode);
    return mode === "exact"
      ? route.fulfill({ json: { version_id: "snapshot", results: [] }, headers })
      : route.fulfill({ status: 422, json: { detail: refusal }, headers });
  });

  await page.goto("/");
  await page.getByRole("button", { name: "Code Search", exact: true }).click();
  await page.getByPlaceholder("Search code by exact symbol", { exact: false }).fill("run");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  const budgetAlert = page.getByRole("alert").filter({ hasText: refusal });
  await expect(budgetAlert).toBeVisible();
  await expect(page.getByText("No matching code chunks found")).toHaveCount(0);

  await page.getByRole("button", { name: "Exact Symbol" }).click();
  const retry = page.waitForResponse((response) => response.url().endsWith("/large/search") && response.ok());
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await retry;
  await expect(page.getByText("No matching code chunks found")).toBeVisible();
  await expect(budgetAlert).toHaveCount(0);
  expect(modes).toEqual(["hybrid", "exact"]);
});
