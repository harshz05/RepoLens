from packages.code_intel.models import ResolvedDependency
from packages.code_intel.quality.coupling import CouplingAnalyzer


def test_circular_dependency_finding_links_to_a_real_dependency_line():
    dependencies = [
        ResolvedDependency(
            caller_symbol_id=None, callee_symbol_id=None, caller_fqn=f"{caller}::entry",
            callee_fqn=f"{callee}::entry", dependency_type="call", file_id=None,
            file_path=caller, line_number=line,
        )
        for caller, callee, line in [("a.py", "b.py", 7), ("b.py", "c.py", 13), ("c.py", "a.py", 22)]
    ]
    findings, _ = CouplingAnalyzer.analyze_symbol_coupling([], dependencies)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.detection_source == "GRAPH_ANALYSIS"
    assert (finding.file_path, finding.start_line, finding.end_line) == ("a.py", 7, 7)
    assert "a.py, b.py, c.py" in finding.description
