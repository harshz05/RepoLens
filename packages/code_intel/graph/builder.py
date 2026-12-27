from pathlib import Path
import posixpath
from typing import List, Dict, Optional, Tuple, Set, Any
from packages.code_intel.models import (
    ExtractedSymbol,
    ExtractedFileContext,
    RawCallReference,
    RawImportReference,
    ResolvedDependency,
)

class DependencyGraphBuilder:
    """
    Constructs multi-file dependency call-graphs from extracted file contexts.
    Performs two-pass static resolution across intra-file and imported symbols.
    """

    def __init__(self, contexts: List[ExtractedFileContext]):
        self.contexts = contexts
        self.fqn_index: Dict[str, ExtractedSymbol] = {}
        self.name_index: Dict[str, List[ExtractedSymbol]] = {}
        self.file_symbols: Dict[str, List[ExtractedSymbol]] = {}
        self.file_imports: Dict[str, List[RawImportReference]] = {}
        self.file_exports: Dict[str, Dict[str, str]] = {}
        self.class_methods: Dict[str, Dict[str, ExtractedSymbol]] = {}

        self._build_indexes()

    def _normalize_path(self, path_str: str) -> str:
        return Path(path_str).as_posix()

    def _build_indexes(self) -> None:
        """Index all extracted symbols and imports for O(1) resolution."""
        for ctx in self.contexts:
            norm_file = self._normalize_path(ctx.file_path)
            self.file_symbols[norm_file] = ctx.symbols
            self.file_imports[norm_file] = ctx.imports
            self.file_exports[norm_file] = ctx.framework_metadata.get("exports", {})

            for sym in ctx.symbols:
                self.fqn_index[sym.fully_qualified_name] = sym

                if sym.name not in self.name_index:
                    self.name_index[sym.name] = []
                self.name_index[sym.name].append(sym)

                # Index class methods
                if sym.kind == "method" and sym.parent_fqn:
                    if sym.parent_fqn not in self.class_methods:
                        self.class_methods[sym.parent_fqn] = {}
                    self.class_methods[sym.parent_fqn][sym.name] = sym

    def _resolve_module_to_file(self, module_str: str, source_file: str, language: str) -> Optional[str]:
        """Convert an import module string (e.g. 'utils.crypto' or './helpers') to a project file path."""
        if language in {"typescript", "javascript"}:
            if not module_str.startswith(("./", "../")):
                return None
            base = posixpath.normpath(posixpath.join(posixpath.dirname(source_file), module_str))
            if base == ".." or base.startswith("../"):
                return None
            stem, extension = posixpath.splitext(base)
            alternatives = {
                ".js": (".ts", ".tsx", ".jsx"),
                ".mjs": (".mts",),
                ".cjs": (".cts",),
                ".jsx": (".tsx",),
            }
            extensions = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
            candidates = [base]
            candidates.extend(stem + suffix for suffix in alternatives.get(extension, ()))
            candidates.extend(base + suffix for suffix in extensions)
            candidates.extend(f"{base}/index{suffix}" for suffix in extensions)
            return next((path for path in candidates if path in self.file_symbols), None)

        source_dir = Path(source_file).parent

        # 1. Handle relative imports ('./foo', '../bar', '.utils')
        if module_str.startswith("."):
            dots = len(module_str) - len(module_str.lstrip("."))
            clean_mod = module_str.lstrip(".").replace(".", "/")

            target_dir = source_dir
            for _ in range(dots - 1):
                target_dir = target_dir.parent

            candidate = (target_dir / clean_mod).as_posix() if clean_mod else target_dir.as_posix()
            for ext in (".py", ".ts", ".tsx", ".js", ".jsx", "/index.ts", "/index.js", "/__init__.py"):
                test_path = candidate + ext
                if test_path in self.file_symbols:
                    return test_path

        # Prefer the exact module or package. A source-root prefix is valid only
        # when there is one complete path match, independent of scan order.
        module_path = module_str.replace(".", "/")
        candidates = (f"{module_path}.py", f"{module_path}/__init__.py")
        for candidate in candidates:
            if candidate in self.file_symbols:
                return candidate
        suffixes = tuple(f"/{candidate}" for candidate in candidates)
        matches = [path for path in self.file_symbols if path.endswith(suffixes)]
        return matches[0] if len(matches) == 1 else None

    def resolve_dependencies(
        self,
        symbol_db_map: Optional[Dict[str, str]] = None,
        file_db_map: Optional[Dict[str, str]] = None,
    ) -> List[ResolvedDependency]:
        """
        Resolve all raw call references across files into verified ResolvedDependency objects.
        Optionally links to existing database primary key IDs.
        """
        resolved: List[ResolvedDependency] = []
        seen_edges: Set[Tuple[str, str, str, int]] = set()

        for ctx in self.contexts:
            source_file = self._normalize_path(ctx.file_path)
            file_id = file_db_map.get(source_file) if file_db_map else None
            imports = self.file_imports.get(source_file, [])
            local_symbols = self.file_symbols.get(source_file, [])
            local_symbol_names = {s.name: s for s in local_symbols}
            strict_modules = ctx.language in {"typescript", "javascript"}

            # Map imported names to target files/symbols
            import_symbol_map: Dict[str, Tuple[Optional[str], str]] = {}
            for imp in imports:
                target_file = self._resolve_module_to_file(imp.module_name, source_file, ctx.language)
                name_key = imp.alias or imp.imported_symbol
                if name_key or not strict_modules:
                    name_key = name_key or imp.module_name
                    target_sym = imp.imported_symbol or "*"
                    import_symbol_map[name_key] = (target_file, target_sym)

            for call in ctx.calls:
                caller_fqn = call.caller_fqn
                callee_name = call.callee_name
                callee_module = call.callee_module
                line_no = call.line_number
                call_type = call.call_type

                target_sym: Optional[ExtractedSymbol] = None
                explicit_binding = import_symbol_map.get(callee_module or callee_name)

                # Strategy 1: Intra-Class method call (self.foo(), this.foo())
                if callee_module in ("self", "this") and caller_fqn:
                    parent_class_fqn = caller_fqn.rsplit(".", 1)[0]
                    if parent_class_fqn in self.class_methods:
                        target_sym = self.class_methods[parent_class_fqn].get(callee_name)

                # Qualified JS calls require a recognized receiver or module binding.
                allow_local_lookup = not strict_modules or not callee_module
                if target_sym is None and explicit_binding is None and allow_local_lookup and callee_name in local_symbol_names:
                    candidate = local_symbol_names[callee_name]
                    # Avoid self-referencing loop unless recursive
                    if candidate.fully_qualified_name != caller_fqn:
                        target_sym = candidate

                if target_sym is None and explicit_binding:
                    target_file, imported_name = explicit_binding
                    if target_file and (not callee_module or imported_name == "*"):
                        export_name = callee_name if callee_module else imported_name
                        local_name = self.file_exports[target_file].get(export_name, export_name)
                        target_sym = self.fqn_index.get(f"{target_file}::{local_name}")

                # Strategy 5: Class Inheritance
                if not target_sym and not strict_modules and not explicit_binding and call_type == "inheritance":
                    if callee_name in local_symbol_names:
                        target_sym = local_symbol_names[callee_name]
                    elif callee_name in self.name_index and len(self.name_index[callee_name]) == 1:
                        target_sym = self.name_index[callee_name][0]

                # Strategy 6: Unique Unambiguous Global Match (Confidence 0.85)
                if not target_sym and not strict_modules and not explicit_binding and callee_name in self.name_index:
                    candidates = self.name_index[callee_name]
                    # If exactly one symbol with this name exists project-wide
                    if len(candidates) == 1:
                        target_sym = candidates[0]

                # If target was resolved, emit dependency edge
                if target_sym and caller_fqn:
                    callee_fqn = target_sym.fully_qualified_name

                    # Deduplicate edge
                    edge_key = (caller_fqn, callee_fqn, call_type, line_no)
                    if edge_key not in seen_edges:
                        seen_edges.add(edge_key)

                        caller_sym_id = symbol_db_map.get(caller_fqn) if symbol_db_map else None
                        callee_sym_id = symbol_db_map.get(callee_fqn) if symbol_db_map else None

                        resolved.append(
                            ResolvedDependency(
                                caller_symbol_id=caller_sym_id,
                                callee_symbol_id=callee_sym_id,
                                caller_fqn=caller_fqn,
                                callee_fqn=callee_fqn,
                                dependency_type=call_type,
                                file_id=file_id,
                                file_path=source_file,
                                line_number=line_no,
                                confidence=1.0,
                            )
                        )

        return resolved

    def build_graph_payload(
        self,
        symbol_db_map: Optional[Dict[str, str]] = None,
        dependencies: Optional[List[ResolvedDependency]] = None,
    ) -> Dict[str, Any]:
        """
        Build React Flow compatible JSON payload with styled nodes and directed edges.
        """
        if dependencies is None:
            dependencies = self.resolve_dependencies(symbol_db_map=symbol_db_map)

        nodes = []
        edges = []

        # 1. Create Nodes from all extracted symbols
        for fqn, sym in self.fqn_index.items():
            sym_id = symbol_db_map.get(fqn, fqn) if symbol_db_map else fqn
            nodes.append({
                "id": sym_id,
                "fqn": fqn,
                "label": sym.name,
                "kind": sym.kind,
                "file_path": sym.file_path or "",
                "line_range": [sym.start_line, sym.end_line],
                "signature": sym.signature or "",
                "docstring": sym.docstring or "",
                "metadata": sym.metadata,
            })

        # 2. Create Directed Edges from resolved dependencies
        for idx, dep in enumerate(dependencies):
            source_id = dep.caller_symbol_id or dep.caller_fqn
            target_id = dep.callee_symbol_id or dep.callee_fqn

            edges.append({
                "id": f"edge-{idx}-{source_id}-{target_id}",
                "source": source_id,
                "target": target_id,
                "type": dep.dependency_type,
                "label": dep.dependency_type,
                "line_number": dep.line_number,
                "file_path": dep.file_path,
            })

        return {
            "total_nodes": len(nodes),
            "total_edges": len(edges),
            "nodes": nodes,
            "edges": edges,
        }
