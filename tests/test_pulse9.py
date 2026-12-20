from evaluation.pulse_latency import benchmark


def test_benchmark_is_bounded_and_reports_actual_results():
    result = benchmark(repeats=1)
    rows = {row["scenario"]: row for row in result["rows"]}
    assert set(rows) == {"brightness", "pair", "catalog", "listing"}
    assert rows["brightness"]["steps"][0]["verified"]
    assert all(step["verified"] for step in rows["pair"]["steps"])
    assert rows["catalog"]["schema_counts"]
    assert len(rows["catalog"]["schema_counts"]) == len(rows["catalog"]["schema_bytes"])
    assert rows["listing"]["first_ok"] and rows["listing"]["query_ok"]
    assert rows["listing"]["scans"] >= 1


def test_integrated_reductions():
    result = benchmark(repeats=1)
    rows = {row["scenario"]: row for row in result["rows"]}
    assert rows["brightness"]["model_calls"] == 0
    assert rows["brightness"]["steps"][0]["verified"]
    assert rows["pair"]["model_calls"] == 0
    assert len(rows["pair"]["steps"]) == 2
    assert all(step["verified"] for step in rows["pair"]["steps"])
    assert rows["catalog"]["schema_counts"][-1] < 30
    assert "desktop__elements" in rows["catalog"]["schema_names"][-1]
    assert rows["listing"]["scans"] == 1
    assert rows["listing"]["prior_observation"]
