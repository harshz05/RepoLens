# RepoLens

RepoLens indexes public Git repositories so you can inspect symbols, explore dependencies, search code, and review security and quality findings against the exact indexed source.

## Run locally

From the repository root, install the Python dependencies and start the API.

```bash
python -m pip install -r requirements.txt
python -m uvicorn apps.api.app.main:app --port 8000
```

In a second terminal at the repository root, start the worker. Use the same database configuration as the API.

```bash
python -m services.worker.runner
```

In a third terminal, start the web workspace.

```bash
cd apps/web
npm ci
npm run dev
```

Open [the workspace](http://localhost:3000), enter a GitHub or GitLab HTTPS URL and branch, and wait for indexing to finish. A local SQLite database is used by default. Git, Python 3.12+, and Node 22 are recommended. The [development guide](docs/DEVELOPMENT.md) describes environment variables and test commands.

## What to try

- Open a graph node or search result to inspect its indexed commit and exact source range.
- Run an audit to review detector evidence, optional static entrypoint paths, and measured scan coverage. Health scores are withheld when coverage is incomplete.
- Ask a codebase question and follow a citation into its producing snapshot. A Gemini key enables hosted embedding and chat requests. Without it, the local provider uses deterministic token vectors and template answers. Gemini audit advice is a separate opt-in.
- Index two full commit SHAs for the same repository, then open **Change Impact**. Compare the snapshots, inspect direct and transitive consumers, and open the exact source behind a path or an impact chat citation.

Tree-sitter symbol extraction supports Python, TypeScript, TSX, and JavaScript. Static graph resolution covers common local call and import patterns. Dynamic dispatch, package aliases, and data-flow analysis remain limited or unsupported. Ingestion and audit jobs wait in the database until a worker claims them. The API streams the current persisted progress.

[Architecture](docs/ARCHITECTURE.md) · [Engineering decisions](docs/ARCHITECTURE_DECISIONS.md) · [Learning guide](docs/PROJECT_LEARNING_GUIDE.md) · [Changelog](docs/CHANGELOG.md)
