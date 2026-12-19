from trenes.monitoring import _process


def test_run_reports_a_missing_program():
    assert _process.run(["/nonexistent/program"]).returncode == 127
    assert _process.run(["/bin/cat"], "a\r\n\udcff").stdout == "a\r\n\udcff"
