"""HE-MCP 契约单元测试（覆盖 ≥5 种场景）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from harness.contracts.hemcp import (
    AgentResult,
    ArtifactRef,
    Blocker,
    HEMessage,
    compute_artifact_hash,
    compute_bytes_hash,
    new_message,
    verify_message,
)


def test_hemessage_roundtrip() -> None:
    msg = new_message(
        from_="Orchestrator",
        to="Planner",
        gate="G0_Intake",
        intent="ingest_requirement",
        payload={"requirement": "hello"},
    )
    dumped = msg.model_dump_json(by_alias=True)
    restored = HEMessage.model_validate_json(dumped)
    assert restored.msg_id == msg.msg_id
    assert restored.from_ == "Orchestrator"
    assert restored.payload["requirement"] == "hello"


def test_signature_verify_ok() -> None:
    msg = new_message(
        from_="Orchestrator",
        to="Planner",
        gate="G0_Intake",
        intent="ingest_requirement",
    )
    assert msg.signature is not None
    assert verify_message(msg) is True


def test_signature_tampered_fails() -> None:
    msg = new_message(
        from_="Orchestrator",
        to="Planner",
        gate="G0_Intake",
        intent="ingest_requirement",
    )
    msg.payload["tampered"] = True  # 改内容不改 signature
    assert verify_message(msg) is False


def test_artifact_hash(tmp_path: Path) -> None:
    p = tmp_path / "a.txt"
    p.write_bytes(b"hello harness")
    h1 = compute_artifact_hash(p)
    h2 = compute_bytes_hash(b"hello harness")
    assert h1 == h2
    assert len(h1) == 64


def test_blockers_require_fail_or_needs_changes() -> None:
    # blockers 非空 + verdict=PASS → 应被拒
    with pytest.raises(ValueError):
        AgentResult(
            status="ok",
            verdict="PASS",
            blockers=[Blocker(kind="spec_broken", detail="foo")],
        )

    # blockers 非空 + verdict=FAIL → OK
    r = AgentResult(
        status="fail",
        verdict="FAIL",
        blockers=[Blocker(kind="spec_broken", detail="foo")],
    )
    assert r.verdict == "FAIL"


def test_agent_result_with_artifact() -> None:
    r = AgentResult(
        status="ok",
        verdict="PASS",
        artifacts=[ArtifactRef(type="file", path="taskcard.json", hash="x" * 64)],
        reason_chain=["ok"],
    )
    assert r.artifacts[0].path == "taskcard.json"
