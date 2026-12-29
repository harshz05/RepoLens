import { expect, test, type Page } from "@playwright/test";

const repositories = ["alpha", "beta"].map((name) => ({
  id: name,
  owner: "example",
  name,
  default_branch: "main",
  created_at: "2026-01-01T00:00:00Z",
  latest_status: "COMPLETED",
  total_files: 0,
  total_loc: 0,
  total_symbols: 0,
  total_dependencies: 0,
  total_chunks: 0,
  files: [],
}));

const api = "**/api/v1/repositories";
const cors = { "access-control-allow-origin": "*" };

function prompt(page: Page) {
  return page.getByPlaceholder("Ask about architecture, functions, call graphs, or data models...");
}

async function send(page: Page, message: string) {
  await prompt(page).fill(message);
  await page.getByRole("button", { name: "Send", exact: true }).click();
}

function answer(sessionId: string, response: string) {
  return {
    session_id: sessionId,
    message_id: response,
    response,
    citations: [],
    retrieved_chunks: [],
  };
}

test.beforeEach(async ({ page }) => {
  await page.route(api, (route) => route.fulfill({ json: repositories, headers: cors }));
  for (const repository of repositories) {
    await page.route(`${api}/${repository.id}`, (route) =>
      route.fulfill({ json: repository, headers: cors }),
    );
  }
  await page.route(`${api}/*/graph`, (route) =>
    route.fulfill({ json: { nodes: [], edges: [] }, headers: cors }),
  );
  await page.goto("/");
  await expect(page.getByText("Active:")).toContainText("example/alpha");
  await page.getByRole("button", { name: "AI Assistant (RAG)" }).click();
});

test("switching repositories clears the transcript, draft, and session", async ({ page }) => {
  await page.route(`${api}/alpha/chat`, (route) =>
    route.fulfill({ json: { ...answer("alpha-session", "Alpha answer"), generated_by: "evidence_summary" }, headers: cors }),
  );
  await page.route(`${api}/beta/chat`, (route) =>
    route.fulfill({ json: { ...answer("beta-session", "Beta answer"), generated_by: "gemini" }, headers: cors }),
  );

  await send(page, "Question for alpha");
  await expect(page.getByText("Alpha answer")).toBeVisible();
  await expect(page.getByText("Local evidence summary")).toBeVisible();
  await prompt(page).fill("Unsent alpha draft");
  await page.getByRole("heading", { name: "example/beta" }).click();

  await expect(page.getByText("Hello! I am RepoLens AI")).toContainText("example/beta");
  await expect(page.getByText("Alpha answer")).toHaveCount(0);
  await expect(prompt(page)).toHaveValue("");

  const betaRequest = page.waitForRequest(`${api}/beta/chat`);
  await send(page, "Question for beta");
  expect((await betaRequest).postDataJSON()).toEqual({
    message: "Question for beta",
    session_id: null,
  });
  await expect(page.getByText("Beta answer")).toBeVisible();
  await expect(page.getByText("Evidence selected by Gemini")).toBeVisible();
});

test("switching repositories cancels an in-flight chat request", async ({ page }) => {
  const release = Promise.withResolvers<void>();
  await page.route(`${api}/alpha/chat`, async (route) => {
    await release.promise;
    await route.fulfill({ json: answer("alpha-session", "Late alpha answer"), headers: cors });
  });
  await page.route(`${api}/beta/chat`, (route) =>
    route.fulfill({ json: answer("beta-session", "Beta answer"), headers: cors }),
  );

  try {
    const started = page.waitForRequest(`${api}/alpha/chat`);
    await send(page, "Slow question for alpha");
    const request = await started;
    const canceled = page.waitForEvent("requestfailed", (failed) => failed === request);
    await page.getByRole("heading", { name: "example/beta" }).click();
    await canceled;
    await send(page, "Question for beta");
    await expect(page.getByText("Beta answer")).toBeVisible();
    await expect(page.getByText("Late alpha answer")).toHaveCount(0);
  } finally {
    release.resolve();
  }
});

test("a missing session retries the original message once and adopts the new session", async ({ page }) => {
  const sessions: (string | null)[] = [];
  await page.route(`${api}/alpha/chat`, async (route) => {
    const { message, session_id } = route.request().postDataJSON();
    sessions.push(session_id);
    if (session_id === "stale") {
      await route.fulfill({ status: 404, json: { detail: "Chat session not found" }, headers: cors });
      return;
    }
    const nextSessionId = message === "First question" ? "stale" : "replacement";
    await route.fulfill({ json: answer(nextSessionId, `Answer to ${message}`), headers: cors });
  });

  await send(page, "First question");
  await expect(page.getByText("Answer to First question")).toBeVisible();
  await send(page, "Recover this question");
  await expect(page.getByText("Answer to Recover this question")).toBeVisible();
  await expect(page.getByText("Recover this question", { exact: true })).toHaveCount(1);
  await send(page, "Follow-up");
  await expect(page.getByText("Answer to Follow-up")).toBeVisible();
  expect(sessions).toEqual([null, "stale", null, "replacement"]);
});

test("unrelated 404s are visible and preserve the session", async ({ page }) => {
  const sessions: (string | null)[] = [];
  await page.route(`${api}/alpha/chat`, async (route) => {
    const { message, session_id } = route.request().postDataJSON();
    sessions.push(session_id);
    if (message === "Unavailable snapshot") {
      await route.fulfill({
        status: 404,
        json: { detail: "No analyzed version found for this repository" },
        headers: cors,
      });
      return;
    }
    await route.fulfill({ json: answer("alpha-session", `Answer to ${message}`), headers: cors });
  });

  await send(page, "First question");
  await expect(page.getByText("Answer to First question")).toBeVisible();
  await send(page, "Unavailable snapshot");
  await expect(page.getByText("No analyzed version found for this repository")).toBeVisible();
  await send(page, "Next question");
  await expect(page.getByText("Answer to Next question")).toBeVisible();
  expect(sessions).toEqual([null, "alpha-session", "alpha-session"]);
});

test("a failed recovery exposes the retry error and leaves the old session cleared", async ({ page }) => {
  const sessions: (string | null)[] = [];
  await page.route(`${api}/alpha/chat`, async (route) => {
    const { message, session_id } = route.request().postDataJSON();
    sessions.push(session_id);
    if (session_id === "stale") {
      await route.fulfill({ status: 404, json: { detail: "Chat session not found" }, headers: cors });
      return;
    }
    if (message === "Fail the recovery") {
      await route.fulfill({ status: 503, json: { detail: "Provider unavailable" }, headers: cors });
      return;
    }
    await route.fulfill({ json: answer("stale", `Answer to ${message}`), headers: cors });
  });

  await send(page, "First question");
  await expect(page.getByText("Answer to First question")).toBeVisible();
  await send(page, "Fail the recovery");
  await expect(page.getByText("Provider unavailable")).toBeVisible();
  await send(page, "Next question");
  await expect(page.getByText("Answer to Next question")).toBeVisible();
  expect(sessions).toEqual([null, "stale", null, null]);
});
