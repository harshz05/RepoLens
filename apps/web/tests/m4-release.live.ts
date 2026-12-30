import { expect, test, type Page } from "@playwright/test";

const api = process.env.REPOLENS_SMOKE_URL
  ? new URL("/backend/api/v1/repositories", process.env.REPOLENS_SMOKE_URL).href
  : "http://127.0.0.1:8000/api/v1/repositories";
const repositories = [
  { namespace: "pallets/flask", language: "python", suffix: ".py" },
  { namespace: "sindresorhus/ky", language: "typescript", suffix: ".ts" },
];

interface GraphNode {
  id: string;
  file_path: string;
  line_range: [number, number];
}

async function ingest(page: Page, namespace: string, branch: string, outcome: "COMPLETED" | "FAILED") {
  await page.getByPlaceholder("https://github.com/pallets/flask").fill(`https://github.com/${namespace}`);
  await page.getByPlaceholder("main", { exact: true }).fill(branch);
  const posted = page.waitForResponse((response) =>
    response.url().endsWith("/api/v1/repositories/ingest") && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Run AST & Vector Pipeline" }).click();
  const response = await posted;
  expect(response.status()).toBe(201);
  const run = await response.json();
  expect(run.status).toBe("QUEUED");
  await expect(page.getByText(`STEP: ${outcome}`, { exact: true })).toBeVisible({ timeout: 150_000 });
  const progress = await page.request.get(`${api}/events/${run.analysis_run_id}`, { timeout: 10_000 });
  expect(progress.ok()).toBeTruthy();
  expect(await progress.text()).toContain(`"step": "${outcome}"`);
  return run;
}

for (const { namespace, language, suffix } of repositories) {
  test(`${namespace} publishes indexed source and completes a real audit`, async ({ page }) => {
    await page.goto("/");
    const run = await ingest(page, namespace, "main", "COMPLETED");
    const base = `${api}/${run.repository_id}`;
    await expect(page.getByText("Active:")).toContainText(namespace);
    if (process.env.REPOLENS_SMOKE_URL && language === "python") {
      const search = await page.request.post(`${base}/search`, {
        data: { query: "Flask", mode: "hybrid", limit: 5 },
      });
      expect(search.ok()).toBeTruthy();
      const results = await search.json();
      expect(results.version_id).toBe(run.repository_version_id);
      expect(results.results.length).toBeGreaterThan(0);

      const chat = await page.request.post(`${base}/chat`, { data: { message: "How does Flask handle routing?" } });
      expect(chat.ok()).toBeTruthy();
      const answer = await chat.json();
      expect(answer.generated_by).toBe("evidence_summary");
      expect(answer.version_id).toBe(run.repository_version_id);
      expect(answer.citations.length).toBeGreaterThan(0);

      const reindex = await page.request.post(`${base}/reindex`, { timeout: 90_000 });
      expect(reindex.ok()).toBeTruthy();
      expect((await reindex.json()).reindexed_chunks).toBeGreaterThan(0);
    }
    const graphResponse = await page.request.get(`${base}/graph`);
    expect(graphResponse.ok()).toBeTruthy();
    const graph = await graphResponse.json();
    expect(graph.version_id).toBe(run.repository_version_id);
    expect(graph.languages[language]).toBeGreaterThan(0);
    expect(graph.total_nodes).toBeGreaterThan(0);
    const files = new Map<string, string>(graph.nodes.map((node: GraphNode) => [node.id, node.file_path]));
    const crossFile = graph.edges.find((edge: { source: string; target: string; type: string }) => {
      const origin = files.get(edge.source);
      const target = files.get(edge.target);
      return origin?.endsWith(suffix) && target?.endsWith(suffix) && origin !== target
        && ["call", "method_call", "instantiates"].includes(edge.type);
    });
    expect(crossFile).toBeTruthy();
    await expect(page.locator(".react-flow")).toBeVisible({ timeout: 30_000 });
    const target: GraphNode = graph.nodes.find((node: GraphNode) => node.id === crossFile.target);
    await page.getByRole("combobox").selectOption(target.file_path);
    await page.locator(`.react-flow__node[data-id="${target.id}"]`).click();
    await page.getByRole("button", { name: "Open indexed source" }).click();
    const source = page.getByRole("region", { name: "Indexed source" });
    await expect(source.getByRole("heading", { name: target.file_path })).toBeVisible();
    const sourceLine = source.locator('[aria-current="location"]');
    await expect(sourceLine.locator("span")).toHaveText(String(target.line_range[0]));
    await expect(sourceLine.locator("code")).toHaveText(/\S/);
    const commit = await source.locator("p code").textContent();
    expect(commit).toMatch(/^[0-9a-f]{40}$/);

    await page.getByRole("button", { name: "Security & Quality", exact: true }).click();
    const auditPost = page.waitForResponse((response) =>
      response.url().endsWith(`/repositories/${run.repository_id}/audit`) && response.request().method() === "POST",
    );
    await page.getByRole("button", { name: "Run Security & Quality Audit" }).click();
    const accepted = await auditPost;
    expect(accepted.status()).toBe(202);
    const audit = await accepted.json();
    expect(audit.version_id).toBe(graph.version_id);
    await expect(page.getByText(/Scanned \d+ of \d+ files/)).toBeVisible({ timeout: 120_000 });

    const auditResponse = await page.request.get(`${base}/audit/${audit.audit_run_id}`);
    expect(auditResponse.ok()).toBeTruthy();
    const summary = await auditResponse.json();
    expect(summary.status).toBe("COMPLETED");
    expect(summary.dimensions_summary.files_scanned).toBe(summary.dimensions_summary.files_total);
    expect(summary.dimensions_summary.files_scanned).toBeGreaterThan(0);
    expect(summary.dimensions_summary.security_rule_errors).toBe(0);
    expect(summary.total_quality_findings).toBeGreaterThan(0);
    const quality = await page.request.get(`${base}/quality/findings`, {
      params: { audit_id: audit.audit_run_id, limit: 1 },
    });
    expect(quality.ok()).toBeTruthy();
    const [finding] = await quality.json();
    expect(finding.detection_source).toMatch(/^(STATIC_RULE|AST_ANALYSIS|GRAPH_ANALYSIS)$/);
    await page.getByRole("button", { name: /^Code Quality/ }).click();
    await page.getByText(finding.title, { exact: true }).first().click();
    await page.getByRole("button", { name: "Jump to Code" }).click();
    await expect(source.getByRole("heading", { name: finding.file_path })).toBeVisible();
    await expect(sourceLine.locator("span")).toHaveText(String(finding.start_line));
    await expect(source.locator("p code")).toHaveText(commit!);

    console.log(JSON.stringify({
      namespace, commit, snapshot: graph.version_id, nodes: graph.total_nodes, edges: graph.total_edges,
      coverage: summary.dimensions_summary, security: summary.total_security_findings,
      quality: summary.total_quality_findings,
    }));
  });
}

test("a failed clone keeps the published index and can be retried in the browser", async ({ page }) => {
  await page.goto("/");
  const first = await ingest(page, "sindresorhus/ky", "main", "COMPLETED");
  const failed = await ingest(page, "sindresorhus/ky", "repolens-m4-nonexistent-branch", "FAILED");
  expect(failed.repository_id).toBe(first.repository_id);
  expect(failed.repository_version_id).not.toBe(first.repository_version_id);
  const base = `${api}/${first.repository_id}`;
  const afterFailure = await (await page.request.get(base)).json();
  expect(afterFailure.version_id).toBe(first.repository_version_id);
  expect(afterFailure.latest_analysis_run.status).toBe("FAILED");
  const firstGraph = await (await page.request.get(`${base}/graph`)).json();
  const firstNode: GraphNode = firstGraph.nodes[0];

  const retry = await ingest(page, "sindresorhus/ky", "main", "COMPLETED");
  const afterRetry = await (await page.request.get(base)).json();
  expect(afterRetry.version_id).toBe(retry.repository_version_id);
  expect(afterRetry.latest_analysis_run.status).toBe("COMPLETED");
  expect(retry.repository_version_id).not.toBe(first.repository_version_id);
  const priorSource = await page.request.get(`${base}/versions/${first.repository_version_id}/source`, {
    params: { file_path: firstNode.file_path, start_line: firstNode.line_range[0], limit: 1 },
  });
  expect(priorSource.ok()).toBeTruthy();
  const replacementSource = await page.request.get(`${base}/versions/${retry.repository_version_id}/source`, {
    params: { file_path: firstNode.file_path, start_line: firstNode.line_range[0], limit: 1 },
  });
  expect(replacementSource.ok()).toBeTruthy();
  const [prior, replacement] = await Promise.all([priorSource.json(), replacementSource.json()]);
  expect(replacement.commit_hash).toBe(prior.commit_hash);
  expect(replacement.lines).toEqual(prior.lines);
});
