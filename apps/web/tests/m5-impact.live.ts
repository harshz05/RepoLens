import { expect, test, type Page } from "@playwright/test";

const pairs = [
  {
    namespace: "pallets/flask",
    base: "05e9c6bd630ecf4ec0ec884b1fc7901663737bc7",
    target: "49943b5a94413a530761350f04e896f76e8d620e",
  },
  {
    namespace: "sindresorhus/ky",
    base: "58233f13203747698c99cc94a8b1b20a6c9925bf",
    target: "1feef4d0774c3704a5bf1e36f3c9f4e10367b72a",
  },
];

async function indexCommit(page: Page, namespace: string, sha: string) {
  await page.getByPlaceholder("https://github.com/pallets/flask").fill(`https://github.com/${namespace}`);
  await page.getByLabel("Branch or full commit SHA").fill(sha);
  const posted = page.waitForResponse((response) =>
    response.url().endsWith("/repositories/ingest") && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Run AST & Vector Pipeline" }).click();
  const response = await posted;
  expect(response.status()).toBe(201);
  const run = await response.json();
  const outcome = page.getByText(/^STEP: (COMPLETED|FAILED)$/);
  await expect(outcome).toHaveText("STEP: COMPLETED", { timeout: 105_000 });
  return run;
}

for (const { namespace, base, target } of pairs) {
  test(`${namespace} compares pinned commits and opens grounded impact evidence`, async ({ page }) => {
    await page.goto("/");
    const before = await indexCommit(page, namespace, base);
    const after = await indexCommit(page, namespace, target);
    expect(after.repository_id).toBe(before.repository_id);
    await page.getByRole("button", { name: "Change Impact", exact: true }).click();
    await expect(page.getByLabel("Base snapshot")).toHaveValue(before.repository_version_id);
    await expect(page.getByLabel("Target snapshot")).toHaveValue(after.repository_version_id);

    const started = Date.now();
    const comparison = page.waitForResponse((response) =>
      response.url().endsWith("/impact") && response.request().method() === "POST",
      { timeout: 90_000 },
    );
    await page.getByRole("button", { name: "Compare commits" }).click();
    const compared = await comparison;
    expect(compared.ok()).toBeTruthy();
    const report = await compared.json();
    const elapsedMs = Date.now() - started;
    expect(report.base.commit_hash).toBe(base);
    expect(report.target.commit_hash).toBe(target);
    expect(report.total_files).toBeGreaterThan(0);
    const symbolChanges = report.files.reduce((count: number, file: { symbols: unknown[] }) =>
      count + file.symbols.length, 0);
    expect(symbolChanges).toBeGreaterThan(0);
    expect(report.impacts.length).toBeGreaterThan(0);
    const cachedAt = Date.now();
    const cached = await page.request.post(compared.url(), {
      data: { base_version_id: before.repository_version_id, target_version_id: after.repository_version_id },
    });
    expect(cached.ok()).toBeTruthy();
    expect((await cached.json()).id).toBe(report.id);
    const cachedMs = Date.now() - cachedAt;

    const path = page.getByRole("region", { name: "Impact path" });
    await path.getByRole("button", { name: "Show path in graph" }).click();
    await expect(path.locator(".react-flow__node")).toHaveCount(report.impacts[0].path.length + 1);
    await expect(path.getByText(`${report.impacts[0].path.length} Edges`, { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Ask about this comparison" }).click();
    const explanation = page.waitForResponse((response) => response.url().endsWith("/explain"));
    await page.getByRole("button", { name: "What could break if I change this function?" }).click();
    const explained = await explanation;
    expect(explained.ok()).toBeTruthy();
    const answer = await explained.json();
    expect(answer.generated_by).toBe("evidence_summary");
    expect(answer.citations.some((citation: { kind: string }) => citation.kind === "dependency")).toBe(true);
    const citation = answer.citations[0];
    const range = citation.end_line > citation.start_line ? `-${citation.end_line}` : "";
    await page.getByRole("button", {
      name: `[${citation.evidence_id}] ${citation.file_path}:${citation.start_line}${range}`, exact: true,
    }).click();
    const source = page.getByRole("region", { name: "Indexed source" });
    await expect(source).toContainText(citation.version_id === before.repository_version_id ? base : target);
    await expect(source.locator('[aria-current="location"] span')).toHaveText(String(citation.start_line));

    console.log(JSON.stringify({
      namespace, base, target, changedFiles: report.total_files, symbolChanges,
      consumers: report.impacts.length, truncated: report.truncated, elapsedMs, cachedMs,
    }));
  });
}
