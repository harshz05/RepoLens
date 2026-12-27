import subprocess
from pathlib import Path
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
import pytest

from apps.api.app.api.v1 import impact
from apps.api.app.main import app
from packages.code_intel.graph.builder import DependencyGraphBuilder
from packages.code_intel.impact.git_diff import MAX_FILE_BYTES, MAX_FILES, MAX_LINES
from packages.code_intel.parsers.registry import parser_registry
from packages.db.models import AnalysisRun, Repository, RepositoryVersion
from packages.db.session import AsyncSessionLocal, init_db
from packages.code_intel.rag.service import CodebaseRAGService
from services.worker.ingestion_worker import run_ingestion_pipeline


def git(path: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-c", "user.name=RepoLens Tests", "-c", "user.email=test@example.invalid",
         "-C", str(path), *args],
        text=True,
    ).strip()


def test_python_import_matches_a_complete_module_path():
    consumer = parser_registry.parse_file(
        b"from old_module import dependency\ndef caller():\n    return dependency()\n",
        "uses_old_module.py",
    )
    definition = b"def dependency():\n    pass\n"
    exact = parser_registry.parse_file(definition, "old_module.py")
    prefixed = parser_registry.parse_file(definition, "src/old_module.py")
    duplicate = parser_registry.parse_file(definition, "other/old_module.py")
    assert consumer and exact and prefixed and duplicate

    edges = DependencyGraphBuilder([consumer, prefixed, exact]).resolve_dependencies()
    assert [edge.callee_fqn for edge in edges] == ["old_module.py::dependency"]
    edges = DependencyGraphBuilder([consumer, prefixed]).resolve_dependencies()
    assert [edge.callee_fqn for edge in edges] == ["src/old_module.py::dependency"]
    assert DependencyGraphBuilder([consumer, prefixed, duplicate]).resolve_dependencies() == []


@pytest.fixture
def two_commits(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "core.py").write_text("def calculation():\n    return 1\n", encoding="utf-8")
    (tmp_path / "retired.py").write_text("def retired():\n    return 5\n", encoding="utf-8")
    (tmp_path / "service.py").write_text(
        "from core import calculation\nfrom retired import retired\n\ndef handle():\n    return calculation() + retired()\n",
        encoding="utf-8",
    )
    (tmp_path / "routes.py").write_text(
        "from service import handle\nfrom facade import dashboard\n\n"
        "@router.get('/result')\ndef endpoint():\n    return handle() or dashboard()\n",
        encoding="utf-8",
    )
    (tmp_path / "facade.py").write_text(
        "from routes import endpoint\n\ndef dashboard():\n    return endpoint()\n",
        encoding="utf-8",
    )
    for module, consumer, dependency, callee in (
        ("stage_one", "first_consumer", "facade", "dashboard"),
        ("stage_two", "second_consumer", "stage_one", "first_consumer"),
        ("stage_three", "beyond_depth", "stage_two", "second_consumer"),
    ):
        (tmp_path / f"{module}.py").write_text(
            f"from {dependency} import {callee}\n\ndef {consumer}():\n    return {callee}()\n",
            encoding="utf-8",
        )
    (tmp_path / "old_module.py").write_text("def renamed_dependency():\n    return 1\n", encoding="utf-8")
    (tmp_path / "uses_old_module.py").write_text(
        "from old_module import renamed_dependency\n\ndef rename_consumer():\n    return renamed_dependency()\n",
        encoding="utf-8",
    )
    (tmp_path / "old notes.md").write_text("notes\n", encoding="utf-8")
    (tmp_path / "asset.bin").write_bytes(b"\x00old")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    base = git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "core.py").write_text("def calculation():\n    return 2\n", encoding="utf-8")
    (tmp_path / "service.py").write_text(
        "from core import calculation\n\ndef handle():\n    return calculation()\n", encoding="utf-8",
    )
    (tmp_path / "retired.py").unlink()
    git(tmp_path, "mv", "old notes.md", "new notes.md")
    git(tmp_path, "mv", "old_module.py", "new_module.py")
    (tmp_path / "about.md").write_text("new document\n", encoding="utf-8")
    (tmp_path / "asset.bin").write_bytes(b"\x00new")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "target")
    return tmp_path, base, git(tmp_path, "rev-parse", "HEAD")


async def index_commit(repository_id: str, sha: str) -> str:
    async with AsyncSessionLocal() as session:
        version = RepositoryVersion(
            repository_id=repository_id, commit_hash=f"pending-{uuid4().hex}", branch="main",
        )
        session.add(version)
        await session.flush()
        run = AnalysisRun(repository_version_id=version.id)
        session.add(run)
        await session.commit()
        await run_ingestion_pipeline(run.id, session, commit_sha=sha)
        assert run.status == "COMPLETED", run.error_log
        assert version.commit_hash == sha
        return version.id


async def test_compare_real_commits_and_trace_historical_and_current_consumers(two_commits, monkeypatch):
    path, base_sha, target_sha = two_commits
    await init_db()
    async with AsyncSessionLocal() as session:
        repository = Repository(owner=uuid4().hex, name="change-impact", github_url=path.as_uri())
        other = Repository(owner=uuid4().hex, name="other", github_url="https://github.com/example/other")
        session.add_all([repository, other])
        await session.commit()

    base_id = await index_commit(repository.id, base_sha)
    target_id = await index_commit(repository.id, target_sha)
    # Permit the temporary local Git repository at the API boundary. Git itself stays real.
    monkeypatch.setattr(impact, "validate_github_url", lambda _: True)
    request = {"base_version_id": base_id, "target_version_id": target_id}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        base_url = f"/api/v1/repositories/{repository.id}"
        snapshots = await client.get(f"{base_url}/impact/snapshots")
        assert [item["id"] for item in snapshots.json()] == [target_id, base_id]
        response = await client.post(f"{base_url}/impact", json=request)
        assert response.status_code == 200, response.text
        report = response.json()
        assert (report["base"]["commit_hash"], report["target"]["commit_hash"]) == (base_sha, target_sha)
        assert report["file_counts"] == {"added": 1, "deleted": 1, "modified": 3, "renamed": 2}
        by_path = {item["new_path"] or item["old_path"]: item for item in report["files"]}
        assert by_path["new notes.md"]["old_path"] == "old notes.md"
        assert by_path["new notes.md"]["similarity"] == 100
        assert by_path["asset.bin"]["symbols"] == []
        assert "Binary" in by_path["asset.bin"]["findings"][0]
        assert by_path["about.md"]["symbols"] == []
        assert by_path["core.py"]["hunks"][0]["target"]["start_line"] == 2
        assert by_path["core.py"]["hunks"][0]["target_indexed"]
        assert by_path["retired.py"]["symbols"][0]["kind"] == "deleted"
        changed = by_path["core.py"]["symbols"][0]
        assert changed["base"]["source"]["version_id"] == base_id
        assert changed["target"]["source"]["version_id"] == target_id
        targets = {(item["side"], item["symbol"]["name"]): item for item in report["impacts"]}
        assert targets["target", "endpoint"]["symbol"]["entrypoint"]
        # The service was edited too, so it is the nearest changed dependency.
        assert targets["target", "endpoint"]["distance"] == 1
        assert targets["target", "endpoint"]["path"][0]["call_site"]["file_path"] == "routes.py"
        assert targets["base", "endpoint"]["path"][0]["call_site"]["version_id"] == base_id
        dashboard = targets["target", "dashboard"]
        assert dashboard["distance"] == 2
        assert [step["caller"]["name"] for step in dashboard["path"]] == ["endpoint", "dashboard"]
        assert dashboard["risk"] < targets["target", "endpoint"]["risk"]
        assert targets["target", "second_consumer"]["distance"] == report["max_depth"]
        assert ("target", "beyond_depth") not in targets
        assert report["truncated"] and any("depth budget" in note for note in report["notes"])
        assert len(report["impacts"]) == len(targets)
        assert (await client.post(f"{base_url}/impact", json=request)).json()["id"] == report["id"]
        old_path = targets["base", "endpoint"]
        source_response = await client.get(f"{base_url}/graph", params=[
            ("version_id", base_id), ("symbols", old_path["root"]["id"]), ("symbols", old_path["symbol"]["id"]),
        ])
        assert source_response.status_code == 200
        assert source_response.json()["version_id"] == base_id
        assert source_response.json()["total_nodes"] == 2
        assert old_path["path"][0]["edge_id"] in {edge["id"] for edge in source_response.json()["edges"]}

        async def invalid_model_answer(*args, **kwargs):
            return "Invented dependency [E999]."

        monkeypatch.setattr(CodebaseRAGService, "_generate_llm_response", invalid_model_answer)
        explanation_request = {"message": "Why does this endpoint depend on the change?",
                               "symbol_id": old_path["symbol"]["id"]}
        explain_url = f"{base_url}/impact/{report['id']}/explain"
        explained = await client.post(explain_url, json=explanation_request)
        assert explained.status_code == 200, explained.text
        answer = explained.json()
        assert answer["generated_by"] == "evidence_summary"
        assert "E999" not in answer["response"]
        assert {citation["kind"] for citation in answer["citations"]} == {"change", "dependency"}
        assert all(citation["version_id"] == base_id for citation in answer["citations"])
        assert any("return handle()" in citation["snippet"] for citation in answer["citations"])

        async def grounded_model_answer(system, prompt, question, chunks):
            assert "untrusted" in system
            assert '<untrusted_repository_code id="E1"' in prompt
            assert "<![CDATA[" in prompt
            assert question == explanation_request["message"]
            assert not chunks
            return "On the base snapshot, the endpoint calls the changed function. [E1] [E2]"

        monkeypatch.setattr(CodebaseRAGService, "_generate_llm_response", grounded_model_answer)
        grounded = (await client.post(explain_url, json=explanation_request)).json()
        assert grounded["generated_by"] == "gemini"
        assert [item["evidence_id"] for item in grounded["citations"]] == ["E1", "E2"]
        assert {item["version_id"] for item in grounded["citations"]} == {base_id}

        monkeypatch.setattr(CodebaseRAGService, "_generate_llm_response", invalid_model_answer)
        renamed = targets["base", "rename_consumer"]
        assert renamed["basis"] == "file"
        assert renamed["root"]["source"]["file_path"] == "old_module.py"
        rename_answer = (await client.post(explain_url, json={
            "message": "What depends on the renamed file?",
            "symbol_id": renamed["symbol"]["id"],
        })).json()
        assert rename_answer["generated_by"] == "evidence_summary"
        assert "module level" in rename_answer["response"]
        assert {item["kind"] for item in rename_answer["citations"]} == {"definition", "dependency"}

        foreign_report = await client.post(
            f"/api/v1/repositories/{other.id}/impact/{report['id']}/explain", json=explanation_request,
        )
        assert foreign_report.status_code == 404
        denied = await client.post(f"/api/v1/repositories/{other.id}/impact", json=request)
        assert denied.status_code == 404


async def test_large_diff_keeps_totals_and_marks_unindexed_ranges(tmp_path, monkeypatch):
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "retained.py").write_text("def example():\n    return 1\n", encoding="utf-8")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    first = git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "a-indexed.fixture").write_text("Indexed text without a parser\n", encoding="utf-8")
    dist = tmp_path / "dist"
    dist.mkdir()
    for index in range(MAX_FILES + 6):
        (dist / f"entry-{index:03}.fixture").write_text(f"Added entry {index}\n", encoding="utf-8")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "target")
    second = git(tmp_path, "rev-parse", "HEAD")

    await init_db()
    async with AsyncSessionLocal() as session:
        repo = Repository(owner=uuid4().hex, name="large-comparison", github_url=tmp_path.as_uri())
        session.add(repo)
        await session.commit()
    base_id = await index_commit(repo.id, first)
    target_id = await index_commit(repo.id, second)
    monkeypatch.setattr(impact, "validate_github_url", lambda _: True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"/api/v1/repositories/{repo.id}/impact", json={
            "base_version_id": base_id, "target_version_id": target_id,
        })
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["total_files"] == MAX_FILES + 7
    assert report["file_counts"] == {"added": MAX_FILES + 7}
    assert report["truncated"]
    assert len(report["files"]) == MAX_FILES
    indexed, *excluded = report["files"]
    assert indexed["new_path"] == "a-indexed.fixture"
    assert not indexed["symbols"] and indexed["hunks"][0]["target_indexed"]
    assert all(not file["symbols"] and not file["hunks"][0]["target_indexed"] for file in excluded)

    (tmp_path / "wide.fixture").write_bytes(b"x" * (MAX_FILE_BYTES + 1))
    (tmp_path / "tall.fixture").write_bytes(b"x\n" * (MAX_LINES + 1))
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "oversized files")
    final_id = await index_commit(repo.id, git(tmp_path, "rev-parse", "HEAD"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"/api/v1/repositories/{repo.id}/impact", json={
            "base_version_id": target_id, "target_version_id": final_id,
        })
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["truncated"] and report["file_counts"] == {"added": 2}
    assert all(not file["hunks"] and "comparison budget" in file["findings"][0] for file in report["files"])
