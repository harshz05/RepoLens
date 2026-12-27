import { expect, test } from "@playwright/test";

test("audit reports incomplete coverage and pages filtered findings", async ({ page }) => {
  const api = "**/api/v1/repositories";
  const headers = { "access-control-allow-origin": "*" };
  const repository = {
    id: "audit-repo", owner: "example", name: "audit", version_id: "snapshot", default_branch: "main",
    created_at: "2026-01-01T00:00:00Z", latest_status: "COMPLETED", files: [],
    total_files: 2, total_loc: 30, total_symbols: 0, total_dependencies: 0, total_chunks: 0,
  };
  const summary = {
    id: "audit-1", repository_id: repository.id, version_id: "snapshot", status: "COMPLETED",
    current_step: "COMPLETED", progress_percentage: 100, total_security_findings: 27,
    total_quality_findings: 0, health_score: null,
    dimensions_summary: {
      files_total: 2, files_scanned: 1, files_with_ast: 1, files_missing_source: 1,
      security_rule_errors: 1, scan_complete: false,
    },
  };
  const findings = Array.from({ length: 27 }, (_, index) => ({
    id: `finding-${index}`, title: `Finding ${index + 1}`, rule_id: "SEC-TEST",
    category: "Fixture", severity: "LOW", confidence: 0.75, detection_source: "STATIC_RULE",
    file_path: "code.py", start_line: 1, end_line: 1, description: "Review the evidence",
    evidence: "source excerpt", remediation: "Review", is_ai_assisted: false,
  }));
  await page.route(api, (route) => route.fulfill({ json: [repository], headers }));
  await page.route(`${api}/audit-repo`, (route) => route.fulfill({ json: repository, headers }));
  await page.route(`${api}/audit-repo/graph`, (route) =>
    route.fulfill({ json: { nodes: [], edges: [] }, headers }),
  );
  await page.route(`${api}/audit-repo/audit/latest`, (route) => route.fulfill({ json: summary, headers }));
  await page.route(`${api}/audit-repo/security/findings?*`, (route) => {
    const { searchParams } = new URL(route.request().url());
    expect(searchParams.get("audit_id")).toBe(summary.id);
    const query = searchParams.get("q");
    const offset = Number(searchParams.get("offset"));
    const limit = Number(searchParams.get("limit"));
    const results = query ? findings.filter((finding) => finding.title.includes(query)) : findings;
    return route.fulfill({ json: results.slice(offset, offset + limit), headers });
  });

  await page.goto("/");
  await expect(page.getByText("Active:")).toContainText("example/audit");
  await page.getByRole("button", { name: "Security & Quality" }).click();
  await expect(page.getByText("Incomplete coverage", { exact: true })).toBeVisible();
  await expect(page.getByText("Scanned 1 of 2 files.")).toContainText("1 rule errors");
  await expect(page.getByText("Health Score", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("checkbox", { name: /Send redacted finding evidence/ })).not.toBeChecked();
  await expect(page.getByText("Finding 25", { exact: true })).toBeVisible();
  await expect(page.getByText("Finding 26", { exact: true })).toHaveCount(0);

  await page.getByRole("button", { name: "Next page" }).click();
  await expect(page.getByText("Finding 27", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Next page" })).toBeDisabled();

  await page.getByPlaceholder("Search findings, rule ID, path...").fill("Finding 12");
  await expect(page.getByText("Finding 12", { exact: true })).toBeVisible();
  await expect(page.getByText("Finding 27", { exact: true })).toHaveCount(0);
});
