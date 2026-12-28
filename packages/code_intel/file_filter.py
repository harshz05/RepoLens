import os
from pathlib import Path
from typing import Dict, List, Set, Tuple

MAX_FILE_SIZE_BYTES = 1024 * 1024  # 1 MB limit per file

IGNORED_DIRECTORIES: Set[str] = {
    ".git",
    "node_modules",
    ".next",
    "dist",
    "build",
    "out",
    ".cache",
    ".turbo",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    "env",
    "ENV",
    ".idea",
    ".vscode",
    "target",
    "vendor",
    "coverage",
    "htmlcov",
    ".eggs",
}

IGNORED_EXTENSIONS: Set[str] = {
    ".exe", ".dll", ".so", ".dylib", ".bin", ".o", ".a", ".pyc", ".pyo", ".pyd", ".class",
    ".zip", ".tar", ".gz", ".7z", ".rar", ".bz2", ".xz", ".iso",
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg", ".webp", ".mp3", ".mp4", ".mov", ".wav", ".pdf",
    ".ttf", ".otf", ".woff", ".woff2", ".eot",
    ".db", ".sqlite", ".sqlite3", ".dump", ".sql.gz", ".parquet",
}

EXTENSION_TO_LANGUAGE: Dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".json": "json",
    ".md": "markdown",
    ".sql": "sql",
    ".html": "html",
    ".css": "css",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "c",
    ".hpp": "cpp",
    ".sh": "bash",
    ".ps1": "powershell",
}

def is_text_file(file_path: Path) -> bool:
    try:
        with open(file_path, "rb") as f:
            chunk = f.read(1024)
            if b"\x00" in chunk:
                return False
            return True
    except Exception:
        return False

def get_file_language(file_path: Path) -> str:
    ext = file_path.suffix.lower()
    return EXTENSION_TO_LANGUAGE.get(ext, "text")

class RepositoryBudgetExceeded(RuntimeError):
    """The index would be incomplete under the active ingestion budgets."""


def scan_repository_files(
    repo_dir: Path, *, max_files: int | None = None, max_source_bytes: int | None = None,
) -> List[Tuple[Path, str, int, int]]:
    scanned_files: List[Tuple[Path, str, int, int]] = []
    source_bytes = 0
    repo_dir = repo_dir.resolve()

    for root, dirs, files in os.walk(repo_dir):
        dirs[:] = [
            name for name in dirs
            if name not in IGNORED_DIRECTORIES
            and not (Path(root) / name).is_symlink()
            and (Path(root) / name).resolve().is_relative_to(repo_dir)
        ]

        for file_name in files:
            full_path = Path(root) / file_name
            ext = full_path.suffix.lower()

            if ext in IGNORED_EXTENSIONS:
                continue

            try:
                if full_path.is_symlink() or not full_path.resolve().is_relative_to(repo_dir):
                    continue
                stat = full_path.stat()
                byte_size = stat.st_size

                if byte_size > MAX_FILE_SIZE_BYTES or byte_size == 0:
                    continue

                if not is_text_file(full_path):
                    continue

                if max_files is not None and len(scanned_files) >= max_files:
                    raise RepositoryBudgetExceeded(f"Repository exceeds {max_files} indexable files")
                if max_source_bytes is not None and source_bytes + byte_size > max_source_bytes:
                    raise RepositoryBudgetExceeded(f"Repository exceeds {max_source_bytes} source bytes")
                rel_path = full_path.relative_to(repo_dir)
                language = get_file_language(full_path)

                with open(full_path, "r", encoding="utf-8", errors="ignore") as f:
                    line_count = sum(1 for _ in f)

                scanned_files.append((rel_path, language, line_count, byte_size))
                source_bytes += byte_size

            except RepositoryBudgetExceeded:
                raise
            except Exception:
                continue

    return scanned_files
