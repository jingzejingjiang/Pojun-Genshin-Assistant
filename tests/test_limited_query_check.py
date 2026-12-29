from scripts.ci_gate import scan_compliance


def test_ctypes_declarations_and_limited_queries_only(tmp_path):
    code = """kernel.OpenProcess.restype = wt.HANDLE
kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
handle = kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
handle = kernel.OpenProcess(
    PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value
)
handle = kernel.OpenProcess(flags, False, pid)
ACCESS = PROCESS_QUERY_LIMITED_INFORMATION
handle = kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | flags, False, pid)
kernel.OpenProcess.restype = other()
"""
    (tmp_path/"sample.py").write_text(code, encoding="utf8")
    hits, _ = scan_compliance(tmp_path)
    assert [h.line for h in hits if h.rule_id == "BGI-01-MEM-RW"] == [7,9,10]
