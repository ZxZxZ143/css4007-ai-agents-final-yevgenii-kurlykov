import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "token_compare", Path(__file__).resolve().parents[1] / "evaluation" / "token_compare.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def create_run(path, tokens=3):
    path.mkdir()
    manifest = {
        "source_hash": "src",
        "shared_hash": "shared",
        "scenario_hash": "sc",
        "commit": "abc",
        "model": "m",
        "strong_model": "strong",
        "scenarios": ["s"],
        "budget": 100,
        "max_output": 20,
    }
    (path / "manifest.json").write_text(json.dumps(manifest))
    (path / "budget.json").write_text(
        json.dumps({"limit": 100, "reserved": 3, "stopped": False, "invoked_models": ["m"]})
    )
    row = {
        "commit": "abc",
        "model_id": "m",
        "scenario": "s",
        "repeat": 1,
        "tokens": tokens,
        "model_calls": 1,
    }
    (path / "results.jsonl").write_text(json.dumps(row) + "\n")
    return manifest, row


def test_paired_aggregate_and_unknown(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    create_run(a)
    create_run(b, None)
    result = module.compare(a, b)
    assert result["runs"][0]["baseline"]["tokens"] == 3
    assert result["aggregate"]["candidate"]["tokens"] is None


def test_rejects_manifest_and_invocation_mismatch(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    create_run(a)
    manifest, row = create_run(b)
    manifest["shared_hash"] = "different"
    (b / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="manifest mismatch"):
        module.compare(a, b)
    manifest["shared_hash"] = "shared"
    (b / "manifest.json").write_text(json.dumps(manifest))
    (b / "budget.json").write_text(
        json.dumps({"limit": 100, "reserved": 3, "stopped": False, "invoked_models": ["other"]})
    )
    with pytest.raises(ValueError, match="model identities"):
        module.compare(a, b)
    (b / "results.jsonl").write_text((json.dumps(row) + "\n") * 2)
    with pytest.raises(ValueError, match="duplicate"):
        module.read_rows(b / "results.jsonl")
