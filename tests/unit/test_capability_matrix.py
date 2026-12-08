from pathlib import Path

import yaml

from agentproof.benchmarks.capability_matrix import (
    COLUMNS,
    capability_matrix,
    check_benchmark_configs,
    render_markdown,
)

ROOT = Path(__file__).resolve().parents[2]


def rows():
    return {r.adapter_id: r for r in capability_matrix()}


def test_matrix_covers_every_registered_adapter_with_all_columns():
    matrix = rows()
    assert {
        "ale",
        "custom",
        "gaia",
        "osworld",
        "swebench",
        "synthetic",
        "terminal",
        "tool_policy",
    } <= set(matrix)
    assert matrix["custom"].aliases == ("custom", "jsonl", "yaml")
    for row in matrix.values():
        assert set(row.values) == set(COLUMNS)


def test_matrix_reflects_declarations_not_guesses():
    m = rows()
    assert (
        m["synthetic"].values["reset"] == "yes" and m["synthetic"].values["recovery"] == "matched"
    )
    assert m["osworld"].values["reset"] == "no" and m["osworld"].values["recovery"] == "unmatched"
    assert m["swebench"].values["backend"] == "optional"
    assert m["ale"].values["backend"] == "optional" and m["gaia"].values["backend"] == "builtin"
    assert m["tool_policy"].values["write_tools"] == "yes"
    assert m["gaia"].values["write_tools"] == "no"
    assert m["tool_policy"].values["grading_details"] == "yes"


def test_generated_doc_is_current():
    doc = (ROOT / "docs/CAPABILITY_MATRIX.md").read_text(encoding="utf-8")
    assert doc == render_markdown(capability_matrix())


def test_all_benchmark_configs_match_registered_adapters():
    assert check_benchmark_configs(ROOT / "configs/benchmarks", ROOT) == []


def test_config_check_reports_unknown_adapter_and_over_claims(tmp_path):
    (tmp_path / "configs/benchmarks").mkdir(parents=True)
    (tmp_path / "configs/benchmarks/a.yaml").write_text(
        yaml.safe_dump({"benchmark_id": "a", "adapter": "nope", "enabled": False})
    )
    (tmp_path / "configs/benchmarks/b.yaml").write_text(
        yaml.safe_dump(
            {
                "benchmark_id": "b",
                "adapter": "osworld",
                "enabled": False,
                "capabilities": {"deterministic_reset": True},
            }
        )
    )
    problems = check_benchmark_configs(tmp_path / "configs/benchmarks", tmp_path)
    assert len(problems) == 2
    assert "not registered" in problems[0] and "deterministic_reset" in problems[1]
