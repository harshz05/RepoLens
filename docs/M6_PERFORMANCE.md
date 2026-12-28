# M6 Batch 2 performance validation

## Workload and reproduction

The application baseline is `26f07a9`. The harness starts a fresh file-backed SQLite database per repository and uses deterministic 768-dimensional embeddings. It runs two real Git ingestions and calls the FastAPI routes through ASGI. Cold impact runs remove the cached report in the disposable database before comparing the same commit pair. The only substituted production boundary allows Git to read the local benchmark fixture. No external provider is called. [Backend harness](../benchmarks/workload.py)

The synthetic fixtures are Python cross-module call chains. Each size uses the same source-generation rule and changes definitions across the chain. The 100-file fixture changes every file, so it measures comparison and serialization with zero downstream results. At 1,000 and 3,000 files roughly 143 files change, which exercises the 120-file detail cap and the consumer limit. The Flask case uses the two public commits already used in M5. Its local remote keeps public network fetch time outside the measurements.

Timings are wall-clock milliseconds. ASGI includes validation and JSON serialization but excludes HTTP network transfer. SQL counts are cursor executions, including an executemany call as one statement. Response bytes are the actual uncompressed bodies. RSS is the parent Python process's working set sampled every 10 ms. It can miss short peaks and excludes Git child processes and browser memory. Later phases reuse the same Python process, so compare both the initial RSS and the sampled peak. Database size is the main SQLite file after indexing two snapshots and saving the impact report. Cold impact has three samples. Warm routes have 20 samples for p50 and nearest-rank p95. Browser samples have no p95 with five runs.

Use Python 3.12 with `requirements.txt` and `psutil==7.1.0` installed. Run from the checkout to be measured. The original browser comparison used production builds of the respective code revisions. Use a fresh output directory for each run.

```powershell
$results = Join-Path $env:TEMP ('repolens-batch2-results-' + [guid]::NewGuid().ToString('N'))
$final = Join-Path $results 'final'
New-Item -ItemType Directory -Path $final -Force | Out-Null
foreach ($size in @(100, 1000, 3000)) {
    python -B -m benchmarks.workload --files $size --repeat 20 --artifacts $final |
        Set-Content -Encoding utf8 (Join-Path $final "run-$size.json")
}
python -B -m benchmarks.workload --files 5000 --repeat 1 --only ingestion |
    Set-Content -Encoding utf8 (Join-Path $final 'run-5000.json')

$flask = Join-Path $results 'flask'
git init -q $flask
git -C $flask fetch --depth=1 --no-tags https://github.com/pallets/flask.git 05e9c6bd630ecf4ec0ec884b1fc7901663737bc7 49943b5a94413a530761350f04e896f76e8d620e
$flaskArgs = @('--repo', $flask, '--base', '05e9c6bd630ecf4ec0ec884b1fc7901663737bc7', '--target', '49943b5a94413a530761350f04e896f76e8d620e', '--repeat', '20')
python -B -m benchmarks.workload @flaskArgs --artifacts $final |
    Set-Content -Encoding utf8 (Join-Path $final 'run-flask.json')
```

For cross-revision backend measurements, invoke the same current harness against clean archives. Keep the chosen revision as both the working directory and `PYTHONPATH` so imported application code comes from that revision. The intermediate revision isolates graph budget enforcement before partitioned reads.

```powershell
$harness = (Resolve-Path benchmarks/workload.py).Path
$originalPythonPath = $env:PYTHONPATH
foreach ($revision in @('26f07a9', '71b7053')) {
    $archive = Join-Path $results "$revision.zip"
    $checkout = Join-Path $results $revision
    git archive --format=zip --output=$archive $revision
    Expand-Archive -LiteralPath $archive -DestinationPath $checkout
    Push-Location -LiteralPath $checkout
    try {
        $env:PYTHONPATH = $checkout
        $isBaseline = $revision -eq '26f07a9'
        $variant = if ($isBaseline) { 'baseline' } else { 'bounded' }
        $sizes = if ($isBaseline) { @(100, 1000, 3000) } else { @(1000) }
        $only = if ($isBaseline) { 'all' } else { 'graph' }
        $output = Join-Path $results $variant
        New-Item -ItemType Directory -Path $output | Out-Null
        foreach ($size in $sizes) {
            python -B $harness --files $size --repeat 20 --only $only --artifacts $output |
                Set-Content -Encoding utf8 (Join-Path $output "run-$size.json")
        }
        if ($isBaseline) {
            python -B $harness @flaskArgs --artifacts $output |
                Set-Content -Encoding utf8 (Join-Path $output 'run-flask.json')
            python -B $harness --files 5000 --repeat 1 --only ingestion |
                Set-Content -Encoding utf8 (Join-Path $output 'run-5000.json')
        }
    } finally {
        Pop-Location
        $env:PYTHONPATH = $originalPythonPath
    }
}
```

The canonical repository-detail digest includes file metadata and symbol evidence while excluding generated IDs and ordering differences. The controlled run alternated revisions at the larger sizes and ran workloads serially.

To isolate cursor overhead on the current code, run the following in the current checkout. This alternates strategies on the same database, reversing the order in every other pair, and asserts byte-for-byte identical responses before recording samples.

```powershell
python -B -m benchmarks.workload --files 1000 --repeat 20 --only graph --compare-graph-iteration |
    Set-Content -Encoding utf8 (Join-Path $results 'graph-iteration-1000.json')
```

In a separate shell at `apps/web`, build and start the production server with `npm.cmd run build` and `npm.cmd run start -- --hostname 127.0.0.1 --port 3120`. Change to `apps/web` in the capture shell and run the benchmark using the captured payloads.

```powershell
$env:PLAYWRIGHT_CHANNEL = 'chrome'
$fixtures = @('synthetic-100.json', 'synthetic-1000.json', 'synthetic-3000.json', 'flask.json') |
    ForEach-Object { Join-Path $final $_ }
node benchmarks/graph.cjs http://127.0.0.1:3120 5 @fixtures
```

The browser harness serves each captured response to the real production workspace. It measures from the graph response event until all nodes are attached and two animation frames have elapsed. This isolates browser layout and rendering from database latency and from WAN transfer. [Browser harness](../apps/web/benchmarks/graph.cjs)

## Original measurements

Reference system was Windows 11 build 26300 on an AMD Ryzen 5 5600H, 12 logical CPUs and 7,581 MiB reported RAM. The run used Python 3.12.4, SQLite 3.45.3, psutil 7.1.0, Git 2.51.0.windows.1, Next.js 15.5.23, and Chrome 159.0.8154.113. Requests were serial. This was a development laptop, not an isolated load-test host. The initial small baseline coincided with the production build, and the archived Flask baseline overlapped part of the large baseline. Unchanged impact timings provide a visible control for ambient variation.

| Fixture | Source MiB | Symbols / edges / chunks | SQLite MiB before → after |
| --- | ---: | ---: | ---: |
| Synthetic 100 files | 0.009 | 100 / 99 / 199 | 2.47 → 2.47 |
| Synthetic 1,000 files | 0.083 | 1,000 / 999 / 1,999 | 22.20 → 22.18 |
| Synthetic 3,000 files | 0.251 | 3,000 / 2,999 / 5,999 | 64.94 → 64.97 |
| Flask, 224 files | 1.370 | 1,622 / 1,212 / 2,040 | 36.29 → 36.30 |
| Synthetic 5,000 files, final only | 0.419 | 5,000 / 4,999 / 9,999 | 107.74 |

| Fixture | Detail p50/p95 ms before → after | Detail SQL before → after | Semantic p50/p95 ms before → after | Semantic SQL before → after | Graph API p50/p95 ms before → after |
| --- | ---: | ---: | ---: | ---: | ---: |
| Synthetic 100 | 227/344 → 40/44 | 106 → 7 | 274/464 → 120/135 | 10 → 8 | 67/108 → 45/54 |
| Synthetic 1,000 | 1,432/1,602 → 191/336 | 1,006 → 7 | 1,167/1,466 → 811/892 | 11 → 8 | 95/209 → 254/360 |
| Synthetic 3,000 | 4,038/4,504 → 662/746 | 3,006 → 7 | 4,431/5,829 → 1,963/3,070 | 15 → 8 | 421/514 → 270/376 |
| Flask | 495/715 → 191/288 | 230 → 7 | 2,101/2,283 → 1,161/1,299 | 13 → 8 | 147/223 → 221/304 |

At 3,000 files, semantic search's sampled RSS rose from 170 to 333 MiB during the baseline phase and from 173 to 178 MiB in the final phase. The detail response remained 1,077,790 bytes. The graph response shrank from 1,343,932 to 447,984 bytes under the preview cap. At 1,000 files, the full graph payload was effectively unchanged and the bounded graph path took longer.

| Fixture | Target ingestion s before → after | Target ingestion SQL before → after | Target peak RSS MiB before → after | Chrome render p50 ms before → after | Graph nodes and bytes before → after |
| --- | ---: | ---: | ---: | ---: | ---: |
| Synthetic 100 | 1.68 → 2.59 | 28 → 28 | 106 → 106 | 337 → 461 | 100 / 44,727 → 100 / 44,769 |
| Synthetic 1,000 | 8.72 → 12.37 | 119 → 119 | 195 → 196 | 2,104 → 3,583 | 1,000 / 447,931 → 1,000 / 447,973 |
| Synthetic 3,000 | 22.90 → 33.01 | 325 → 125 | 370 → 367 | 10,041 → 1,993 | 3,000 / 1,343,932 → 1,000 / 447,984 |
| Flask | 8.93 → 11.88 | 44 → 44 | 205 → 204 | 4,579 → 1,894 | 1,622 / 923,690 → 1,000 / 627,516 |

At 3,000 files the target ingestion processed about 131 files/s before and 91 files/s after. The results establish fewer progress writes and bounded inputs without an ingestion throughput win. The graph preview reduced render time on the two truncated fixtures. The smaller complete graphs took longer to render in these runs.

### The 5,000-file boundary

Each accepted 5,000-file snapshot stored 9,999 chunks and 7,679,232 embedding values. The original pair took 3,179.37 and 65.98 seconds and sampled a 522.4 MiB ingestion peak. Windows Kernel-Power events place the laptop in Modern Standby from 15:40:14 to 16:31:59 local time on December 28, 2026, with a same-second transition at 15:44:59. The preceding 3,000-file capture had finished at 15:39:08 and the 5,000-file capture was written at 16:34:57. The standby interval accounts for about 51 minutes 45 seconds of the 53-minute first observation. The original run has no phase or CPU trace, so the excess cannot be assigned to a specific ingestion stage or precisely subtracted to estimate active runtime.

```powershell
Get-WinEvent -FilterHashtable @{ LogName='System'; StartTime=[datetime]'2026-12-28 15:35'; EndTime=[datetime]'2026-12-28 16:40'; ID=506,507 } |
    Where-Object ProviderName -EQ 'Microsoft-Windows-Kernel-Power' |
    Select-Object TimeCreated, Id, Message
```

A separate fresh-process repeat took 53.43 seconds for the first commit and 53.17 seconds for the second, with sampled peaks of 541.18 and 540.77 MiB. The second snapshot used the same index workload and the same process with a populated database. This isolates the practical size of warm-up effects in that repeat without asserting identical operating-system caches. The repository detail returned 5,000 files and 5,000 symbols in seven SQL statements and 1,795,790 bytes. A separate 5,001-file attempt hit the 5,000-indexable-file admission error without publishing a partial snapshot.

The serial diagnostic repeat added process CPU time, gaps between RSS samples, and timestamps for the first persisted event of each ingestion phase. This distinguishes time spent inside the Python process from wall time that includes I/O, Git subprocesses, and scheduling.

| 5,000-file diagnostic | Wall seconds | Parent CPU seconds | Time to filtering seconds | Longest sampler gap ms | Peak parent RSS MiB | SQL statements |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| First ingestion in fresh process | 34.57 | 23.20 | 11.09 | 313 | 542.40 | 131 |
| Second ingestion in same process | 31.03 | 21.92 | 8.91 | 306 | 542.65 | 131 |

Throughput was 145 and 161 files/s in the diagnostic pair. The difference was chiefly before filtering, when each run prepared a new Git checkout. Normal first-versus-second differences were seconds across the two uninterrupted pairs. The capacity-only database was 107.17 MiB without a cached impact report. Detail again used seven statements and returned 1,795,790 bytes.

The same capacity-only command against `26f07a9` produced the same aggregate counts and the same file and symbol evidence digest. Detail changed from 5,006 statements and 5,575.46 ms to seven statements and 826.39 ms, with 1,795,790 bytes in both single observations. Baseline first/second ingestion measured 33.66/31.63 seconds. Target ingestion statements changed from 531 to 131.

Run `python -B -m benchmarks.workload --files 5001 --repeat 1 --only ingestion` to reproduce the file-count rejection. The harness exits with the worker's failure message on an unpublishable fixture. The backend regression additionally starts with a completed snapshot and asserts a failed budget attempt retains the old snapshot.

### Change impact

| Fixture | Cold impact median ms before → after | Cached impact p50/p95 ms before → after | Changed / detailed / consumers | Payload bytes |
| --- | ---: | ---: | ---: | ---: |
| Synthetic 100 | 2,593 → 1,789 | 23/33 → 20/22 | 100 / 100 / 0 | 88,046 |
| Synthetic 1,000 | 1,669 → 2,643 | 41/51 → 64/76 | 143 / 120 / 320 | 622,300 |
| Synthetic 3,000 | 4,385 → 4,248 | 60/67 → 45/52 | 143 / 120 / 320 | 622,300 |
| Flask | 2,529 → 2,376 | 37/43 → 35/41 | 19 / 19 / 156 | 319,863 |

The unchanged impact path preserved result counts, payload sizes, and its truncation status. The synthetic 1,000- and 3,000-file cases reached the detail and consumer caps. Flask also reported truncation. The latency differences on this path reflect the run conditions and do not establish an impact optimization.

## Controlled backend repeat

The repeat used the same machine and fixture generator, fresh databases, and serial workload processes. Each route had 20 samples and each cold impact comparison had three. The baseline was `26f07a9` and the final run used partitioned graph reads. Wall-clock results still show laptop variability, especially the 3,000-file baseline detail tail.

| Fixture | Detail p50/p95 ms | Detail SQL | Semantic p50/p95 ms | Graph p50/p95 ms | Graph bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
| Synthetic 100 | 123/175 → 17/21 | 106 → 7 | 90/102 → 49/53 | 16/20 → 17/23 | 44,727 → 44,769 |
| Synthetic 1,000 | 1,308/1,452 → 84/160 | 1,006 → 7 | 1,046/1,232 → 401/451 | 95/181 → 81/137 | 447,931 → 447,973 |
| Synthetic 3,000 | 4,949/9,732 → 351/407 | 3,006 → 7 | 2,696/3,209 → 1,124/1,851 | 319/464 → 113/164 | 1,343,932 → 447,984 |
| Flask, 224 files | 312/369 → 107/172 | 230 → 7 | 1,029/1,284 → 447/479 | 103/174 → 71/124 | 923,690 → 627,516 |

Every row matched the baseline file and symbol evidence digest, aggregate counts, and detail response bytes. At 3,000 files, semantic ranking went from 15 SQL statements to eight. Sampled process RSS during that phase rose from 122.05 to 330.34 MiB on the baseline and from 175.62 to 180.93 MiB with bounded ranking.

| Fixture | Target ingestion seconds | Ingestion SQL | Ingestion peak RSS MiB | SQLite MiB | Impact cold median ms | Impact cached p50/p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Synthetic 100 | 1.33 → 1.23 | 28 → 28 | 106.83 → 106.51 | 2.47 → 2.47 | 962 → 947 | 9/10 → 9/10 |
| Synthetic 1,000 | 7.37 → 6.43 | 119 → 119 | 196.02 → 196.93 | 22.20 → 22.19 | 1,612 → 1,763 | 39/45 → 27/30 |
| Synthetic 3,000 | 15.84 → 17.36 | 325 → 125 | 372.39 → 373.70 | 64.96 → 64.97 | 2,583 → 2,155 | 34/36 → 26/29 |
| Flask, 224 files | 5.44 → 5.79 | 44 → 44 | 204.50 → 204.39 | 36.29 → 36.32 | 1,277 → 1,212 | 19/21 → 17/20 |

The 3,000-file target processed 189 files/s on baseline and 173 files/s with budgets. Ingestion has fewer progress writes at this size and throughput still varies. Impact sizes, counts and truncation behavior matched the original measurements.

At 1,000 files, the intermediate `71b7053` graph returned the same 447,973 bytes as the final version and measured 114/169 ms p50/p95. This repeats the median penalty of the initial bounded path under a different run, with a smaller gap. In SQLAlchemy, per-row async iteration enters the driver adapter for every row even when the cursor already fetches in batches. Reading partitions amortizes those transitions. The per-item JSON encode remains necessary for byte accounting, and the current API still performs final response serialization.

| Same 1,000-file snapshot, 20 requests per variant | p50/p95 wall ms | p50 parent CPU ms | SQL | Response bytes |
| --- | ---: | ---: | ---: | ---: |
| One async iterator transition per row | 111.84/164.07 | 109.38 | 5 | 447,973 |
| One async iterator transition per partition | 79.50/134.30 | 78.12 | 5 | 447,973 |

Partitioned iteration was faster in 18 of the 20 pairs and lowered the median wall time by 29%. All 40 responses matched byte-for-byte, including the response metadata. This experiment isolates iterator overhead while retaining exactly the same payload guard and SQL. It leaves the independent cost of byte accounting and final serialization in both variants.

### Chrome payload comparison

The repeat served each pair of captures to the same production build. Start it with `npm.cmd run start -- --hostname 127.0.0.1 --port 3121`. The test did five fresh pages per capture. This compares the payloads using one graph UI version and excludes HTTP transfer and backend latency.

```powershell
$fixtures = foreach ($name in 'synthetic-100.json','synthetic-1000.json','synthetic-3000.json','flask.json') {
    foreach ($variant in 'baseline','final') { Join-Path $results "$variant/$name" }
}
$env:PLAYWRIGHT_CHANNEL = 'chrome'
node benchmarks/graph.cjs http://127.0.0.1:3121 5 @fixtures
```

| Fixture | Nodes before → after | Chrome p50 ms before → after |
| --- | ---: | ---: |
| Synthetic 100 | 100 → 100 | 377 → 318 |
| Synthetic 1,000 | 1,000 → 1,000 | 1,889 → 4,282 |
| Synthetic 3,000 | 3,000 → 1,000 | 13,076 → 1,917 |
| Flask | 1,622 → 1,000 | 5,153 → 1,782 |

The 3,000-file and Flask previews reduced median render time. The 1,000-file complete graph regressed in both full comparison series. That pair had equal node and edge counts and just 42 bytes of payload difference. Its node evidence matched after removing IDs and sorting by path, while the baseline sent the nodes in a different order.

An isolated order check kept the final payload's IDs and contents and arranged the same rows in baseline order. It matched nodes by path and edges by source and target paths, type, file path, and line. The command `node benchmarks/graph.cjs http://127.0.0.1:3121 5 $ordered $reordered $reordered $ordered` ran five fresh pages per group using those two payloads. The final order measured 2,001 and 2,004 ms group medians. The baseline order measured 1,960 and 1,911 ms. All payloads were 447,973 bytes. The isolated run did not reproduce the 4,282 ms median or establish ordering as its cause. A 1,000-node graph still takes about two seconds to render in the isolated run. The API's partitioned-read gain is independent of browser timing from an already-captured response.

## Work budgets and compatibility

| Path | Enforced bound | How callers see it |
| --- | --- | --- |
| Ingestion | Existing 1 MiB per source file, plus 5,000 indexable files, 32 MiB total indexed source, 60,000 extracted symbol/call/import records, 12,000 chunks, and 8 million embedding values. At 768 dimensions the vector budget admits 10,416 chunks. | The attempt fails with the exceeded budget in the persisted run and SSE status. The previous completed snapshot remains readable. |
| Semantic search | Up to 12,000 filtered candidates or 8 million vector values, whichever comes first. Vectors are read in batches of 128. | A broader request receives HTTP 422 with its candidate limit and advice to narrow scope. An accepted request ranks the entire eligible set. |
| Dependency graph | Up to 1,000 nodes, 2,500 edges, and 1 MiB of serialized node and edge items. Edges connect only returned nodes. | The API returns `truncated` and `truncation_reasons`. The workspace labels the preview and can request a file against the same snapshot, including paths outside the overview. |
| Change impact | Existing limits remain in force: 120 detailed files, 16 MiB of candidate blobs, 256 KiB and 8,000 physical lines per file, and per-snapshot graph limits of four hops, 160 roots, 160 results and 2,400 edge rows per level. | Full Git file counts remain separate from the detail returned. Report notes and `truncated` describe the omitted work. |

The ingestion budgets constrain indexed work and staging inputs. Git checkout disk usage, process RSS, and aggregate memory across concurrent jobs remain unbounded by these limits. A single file can still be expensive to parse. Exact and keyword search and the complete repository detail payload remain separate optimization opportunities. Repository detail retains its existing response shape. The graph file picker uses the loaded repository detail, while the file request stays pinned to the overview snapshot. Concurrent publication between those reads can require refreshing repository detail to see the new snapshot's complete file list.

Semantic ranking is exhaustive for accepted, compatible embedded chunks in the selected snapshot and scope. The top-k heap retains the requested number of results and breaks equal scores by chunk ID within the snapshot. API results follow the existing top-k and hybrid fusion rules. Source excluded at ingestion, chunks without embeddings, and paths outside explicit filters are outside that candidate set. Over-budget search and chat raise a candidate-budget error without returning partial evidence. The code search panel surfaces the refusal. Search accepts file, language, and kind filters. The chat request has no equivalent candidate filters. The backend regression compares one-row batches and a one-result heap against a scalar cosine calculation, verifies an over-budget refusal, and confirms a file-filtered request succeeds. Deterministic vectors make these checks reproducible. Retrieval quality on natural queries, live Gemini, approximate indexing, and PostgreSQL query-plan tuning require separate measurements.

## Regression commands

Run the SQLite suite from the checkout root on Windows.

```powershell
$env:DATABASE_URL = 'sqlite+aiosqlite:///:memory:'
$env:GEMINI_API_KEY = ''
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
python -B -m pytest -p no:cacheprovider -p asyncio -q
```

The final local SQLite suite passed 125 tests in 34.00 seconds. Six PostgreSQL-specific tests skipped in that invocation.

Run frontend validation from `apps/web` with Node 22 and the installed Chrome channel.

```powershell
$env:NEXT_TELEMETRY_DISABLED = '1'
npm.cmd run build
node_modules\.bin\tsc.cmd --noEmit --incremental false
$env:PLAYWRIGHT_CHANNEL = 'chrome'
npm.cmd run test:e2e -- --workers=2
```

The final Next.js 15.5.23 production build and standalone TypeScript check passed. Chrome passed all ten browser regressions in 20.8 seconds. The preview regression selected a file absent from the overview, verified the request used the overview snapshot, rendered the file, and returned to the overview. The existing graph regression still verified filters, edge line references, and indexed-source navigation. The search regression distinguished an over-budget refusal from a successful empty exact-search result.

The hosted PostgreSQL integration command is `python -m pytest -q -s tests/test_postgres_storage.py`. The workflow uses a disposable `pgvector/pgvector:0.8.2-pg16` service. The timed workloads in this report use SQLite and do not characterize PostgreSQL latency, plans, or capacity. [CI workflow](../.github/workflows/ci.yml)

Hosted CI passed on `25b4ddd`. The SQLite job reported 125 passed and six skipped in 2.73 seconds. The PostgreSQL job reported six passed in 2.13 seconds. The frontend job passed the production build and TypeScript check and reported ten Chromium regressions passed in 5.6 seconds. The earlier `71b7053` run passed its backend and PostgreSQL jobs and failed its browser step. The new preview fixture had omitted fields required by the workspace's repository summary. The follow-up populated those fields and retained the preview navigation assertions. [Final code CI run](https://github.com/harshz05/RepoLens/actions/runs/52333151916) · [Initial CI run](https://github.com/harshz05/RepoLens/actions/runs/52281942994)
