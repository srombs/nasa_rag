"""Verify the offline container probe against fresh local API processes."""

import json
import os
import socket
import subprocess
import sys

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Unix server signals")


def test_container_probe_reuses_cache_across_two_offline_starts(tmp_path):
    cache = tmp_path / "cache"
    environment = {
        **os.environ,
        "NASA_RAG_CACHE_DIR": str(cache),
        "NASA_RAG_COST_LOG_PATH": str(tmp_path / "costs.jsonl"),
        "NASA_RAG_TRUSTED_PROXIES": "",
        "OPENAI_API_KEY": "must-never-be-used",
    }

    def invoke(mode, output, *command):
        result = subprocess.run(
            [
                sys.executable,
                "scripts/container_runtime_check.py",
                "--output", str(output), mode, *command,
            ],
            env=environment,
            capture_output=True,
            text=True,
            timeout=45,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(output.read_text())

    fixture = invoke("seed", tmp_path / "seed.json")
    for run_number in range(2):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            environment["PORT"] = str(listener.getsockname()[1])
        report = invoke(
            "run", tmp_path / f"run-{run_number}.json", "--",
            sys.executable, "-m", "uvicorn", "nasa_rag.web:app",
            "--host", "0.0.0.0", "--port", environment["PORT"],
            "--workers", "1", "--no-proxy-headers", "--no-access-log",
        )
        assert report["cache_reused"] is True
        assert report["startup_model_requests"] == 0
        assert report["health_model_requests"] == 0
        assert report["question_status"] == 200
        assert report["cache"] == fixture


def test_container_probe_rejects_missing_cache_before_starting_server(tmp_path):
    output = tmp_path / "report.json"
    result = subprocess.run(
        [
            sys.executable, "scripts/container_runtime_check.py",
            "--output", str(output), "run", "--",
            "this-command-must-not-be-executed",
        ],
        env={**os.environ, "NASA_RAG_CACHE_DIR": str(tmp_path / "missing")},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert "persisted document and FAISS caches" in result.stderr
    assert not output.exists()
