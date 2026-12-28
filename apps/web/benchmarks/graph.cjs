// Render API payloads captured by benchmarks.workload in the production workspace.
const { chromium } = require("playwright");
const { readFile } = require("node:fs/promises");
const { performance } = require("node:perf_hooks");

async function main() {
  const [baseURL, repeatArgument, ...fixturePaths] = process.argv.slice(2);
  const repeats = Number(repeatArgument);
  if (!baseURL || !Number.isInteger(repeats) || repeats < 1 || !fixturePaths.length) {
    throw new Error("Usage: node benchmarks/graph.cjs URL REPEATS FIXTURE.json...");
  }
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || undefined });
  try {
    for (const path of fixturePaths) {
      const { repo, graph } = JSON.parse((await readFile(path, "utf8")).replace(/^\uFEFF/, ""));
      const samples = [];
      for (let index = 0; index < repeats; index++) {
        const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
        try {
          await page.route(/\/api\/v1\/repositories(?:[/?]|$)/, async (route) => {
            const url = new URL(route.request().url());
            if (url.pathname.endsWith("/graph")) {
              await route.fulfill({ json: graph, headers: { "access-control-allow-origin": "*" } });
              return;
            }
            const data = url.pathname.endsWith("/repositories") ? [{ ...repo, latest_status: "COMPLETED" }] : repo;
            await route.fulfill({ json: data, headers: { "access-control-allow-origin": "*" } });
          });
          let start = 0;
          page.on("response", (response) => {
            if (new URL(response.url()).pathname.endsWith("/graph")) start = performance.now();
          });
          await page.goto(baseURL);
          await page.waitForFunction(
            (count) => document.querySelectorAll(".react-flow__node").length === count,
            graph.nodes.length,
            { timeout: 90_000 },
          );
          await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
          if (!start) throw new Error("No graph response was intercepted");
          samples.push(Math.round((performance.now() - start) * 10) / 10);
        } finally {
          await page.close();
        }
      }
      const ordered = [...samples].sort((left, right) => left - right);
      const middle = Math.floor(ordered.length / 2);
      console.log(JSON.stringify({
        fixture: path, browser: browser.version(), nodes: graph.nodes.length, edges: graph.edges.length,
        graph_bytes: Buffer.byteLength(JSON.stringify(graph)), samples_ms: samples,
        p50_ms: ordered.length % 2 ? ordered[middle] : (ordered[middle - 1] + ordered[middle]) / 2,
        p95_ms: ordered.length >= 20 ? ordered[Math.ceil(0.95 * repeats) - 1] : null,
      }));
    }
  } finally {
    await browser.close();
  }
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
