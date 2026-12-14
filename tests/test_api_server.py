import http.client
import json
import threading
import time
from pathlib import Path

import pytest

from api.run_manager import ActiveRun, BroadcastEventSink, RunManager
from api.server import create_server


@pytest.fixture()
def api_server(tmp_path):
    runs_dir = tmp_path / "runs"
    versions_dir = tmp_path / "versions"
    manager = RunManager(runs_dir=runs_dir, versions_dir=versions_dir)
    server = create_server(host="127.0.0.1", port=0, run_manager=manager)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, manager
    server.shutdown()
    server.server_close()


def _request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    hdrs = dict(headers or {})
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=payload, headers=hdrs)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp.status, raw


def test_refuses_non_loopback_bind(tmp_path):
    manager = RunManager(runs_dir=tmp_path / "runs", versions_dir=tmp_path / "versions")
    with pytest.raises(ValueError, match="127.0.0.1"):
        create_server(host="0.0.0.0", port=0, run_manager=manager)


def test_serves_frontend_and_blocks_traversal(api_server):
    server, _ = api_server
    status, body = _request(server.server_port, "GET", "/")
    assert status == 200
    assert b"Agent Framework Console" in body

    status, _ = _request(server.server_port, "GET", "/static/../README.md")
    assert status == 400


def test_blocks_forbidden_host_and_origin(api_server):
    server, _ = api_server
    status, _ = _request(server.server_port, "GET", "/api/runs", headers={"Host": "evil.example:8765"})
    assert status == 403

    status, _ = _request(
        server.server_port,
        "POST",
        "/api/runs",
        body={"kind": "research", "query": "test"},
        headers={"Origin": "https://evil.example"},
    )
    assert status == 403


def test_optional_bearer_token_enforcement(tmp_path):
    manager = RunManager(runs_dir=tmp_path / "runs", versions_dir=tmp_path / "versions")
    server = create_server(host="127.0.0.1", port=0, run_manager=manager, api_token="secret-token")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _ = _request(server.server_port, "GET", "/api/runs")
        assert status == 401
        status, body = _request(
            server.server_port,
            "GET",
            "/api/runs",
            headers={"Authorization": "Bearer secret-token"},
        )
        assert status == 200
        assert json.loads(body)["runs"] == []
    finally:
        server.shutdown()
        server.server_close()


def test_runs_list_and_detail_for_checkpoint_and_research(api_server):
    server, manager = api_server
    run_id = "20261214T120000_abcdef123456"
    run_dir = manager.runs_dir / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "research_meta.json").write_text(json.dumps({
        "run_id": run_id,
        "kind": "research",
        "task": "Compare ACT and RTC",
        "phase": "finished",
        "status": "passed",
        "created_at": "2026-12-14T12:00:00+00:00",
        "updated_at": "2026-12-14T12:01:00+00:00",
    }), encoding="utf-8")
    (run_dir / "research_report.json").write_text(json.dumps({
        "question": "Compare ACT and RTC",
        "summary": "Summary text",
        "findings": [],
        "sources": [],
        "limitations": ["No live search"],
    }), encoding="utf-8")

    status, body = _request(server.server_port, "GET", "/api/runs")
    assert status == 200
    runs = json.loads(body)["runs"]
    assert len(runs) == 1
    assert runs[0]["run_id"] == run_id
    assert runs[0]["kind"] == "research"

    status, body = _request(server.server_port, "GET", f"/api/runs/{run_id}")
    assert status == 200
    detail = json.loads(body)
    assert detail["research_report"]["summary"] == "Summary text"


def test_live_sse_stream_and_interactive_approval(api_server):
    server, manager = api_server
    sink = BroadcastEventSink()
    cancel = threading.Event()
    run_id = "20261214T120500_live12345678"
    active = ActiveRun(
        run_id=run_id,
        kind="research",
        project=None,
        mode="research",
        task="Live test",
        sink=sink,
        cancel_event=cancel,
    )
    with manager._lock:
        manager._active[run_id] = active

    sink.on_phase("research_running", "Starting")
    sink.on_stream_delta("content", "Hello UI")

    decision = []

    def wait_approval():
        decision.append(active.request_approval({"id": "call_42", "function": {"name": "search_web", "arguments": "{}"}}))
        sink.close()

    t = threading.Thread(target=wait_approval, daemon=True)
    t.start()
    time.sleep(0.05)

    status, body = _request(
        server.server_port,
        "POST",
        f"/api/runs/{run_id}/approvals/call_42",
        body={"approved": True},
    )
    assert status == 200
    assert json.loads(body)["approved"] is True
    t.join(timeout=2)
    assert decision == [True]

    status, raw = _request(server.server_port, "GET", f"/api/runs/{run_id}/stream")
    assert status == 200
    text = raw.decode("utf-8")
    assert "event: phase" in text
    assert "Hello UI" in text
    assert "event: approval_required" in text
    assert "event: done" in text
