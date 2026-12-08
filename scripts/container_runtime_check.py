"""Seed a test cache or smoke-test the packaged API with offline model responses."""

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

DOCUMENT_CACHE = Path("embeds/document_cache_100_20.json")
INDEX_CACHE = Path("faiss/document_100_20.index")


def cache_state(cache: Path) -> dict:
    """Record cache contents and whether the existing index was rewritten."""
    if not all((cache / path).is_file() for path in (DOCUMENT_CACHE, INDEX_CACHE)):
        raise ValueError("Provide persisted document and FAISS caches.")
    return {
        "embeddings_sha256": hashlib.sha256(
            (cache / DOCUMENT_CACHE).read_bytes()
        ).hexdigest(),
        "index_sha256": hashlib.sha256((cache / INDEX_CACHE).read_bytes()).hexdigest(),
        "index_mtime_ns": (cache / INDEX_CACHE).stat().st_mtime_ns,
    }


def seed(cache: Path) -> dict:
    """Build an isolated cache through the application's normal interfaces."""
    from nasa_rag.ingestion.chunkers import chunk_text
    from nasa_rag.ingestion.file_loader import save_document_cache
    from nasa_rag.models import DocumentChunk
    from nasa_rag.paths import data_directory
    from nasa_rag.retrieval.retriever import Retriever

    if cache.exists():
        raise RuntimeError("Fixture seeding requires a new, empty volume")
    documents = {
        source.name: [
            DocumentChunk(source.name, i, text, [1.0] + [0.0] * 1535)
            for i, text in enumerate(chunk_text(source.read_text(), 100, 20))
        ]
        for source in sorted(data_directory().glob("*.txt"))
    }
    save_document_cache(cache / DOCUMENT_CACHE, documents)
    Retriever(data_directory(), cache_directory=cache).load()
    return cache_state(cache)


def run(cache: Path, command: list[str]) -> dict:
    before = cache_state(cache)
    opener = build_opener(ProxyHandler({}))
    base_url = f"http://127.0.0.1:{int(os.environ['PORT'])}"

    def request(path, body=None):
        query = Request(
            base_url + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        with opener.open(query, timeout=10) as response:
            return response.status, json.load(response)

    with TemporaryDirectory(prefix="nasa-rag-container-") as temporary:
        directory = Path(temporary)
        environment = {
            **os.environ,
            "OPENAI_API_KEY": "offline-container-placeholder",
            "NASA_RAG_CONTAINER_CHECK_DIR": str(directory),
            "PYTHONPATH": os.pathsep.join([
                str(Path(__file__).with_name("container_site")),
                str(Path(__file__).parent),
            ]),
        }

        def counts():
            return json.loads((directory / "provider.json").read_text())

        with (directory / "server.log").open("w+") as log:
            process = subprocess.Popen(command, env=environment, stdout=log, stderr=log)
            try:
                deadline = time.monotonic() + 60
                while True:
                    if process.poll() is not None:
                        raise RuntimeError("Production command exited during startup")
                    try:
                        if request("/health") == (200, {"status": "ok"}):
                            break
                    except (URLError, TimeoutError, ConnectionError):
                        pass
                    if time.monotonic() >= deadline:
                        raise RuntimeError("API did not become healthy")
                    time.sleep(0.05)
                if counts():
                    raise RuntimeError("Startup or health made a model request")
                status, body = request("/ask", {"question": "What powers the ISS?"})
                if status != 200 or not isinstance(body.get("answer"), str):
                    raise RuntimeError("Question did not return an answer")
                if not body["answer"].strip() or counts().get("document_embedding"):
                    raise RuntimeError("Question failed or embedded documents again")
            except BaseException:
                log.seek(0)
                sys.stderr.write(log.read())
                raise
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise RuntimeError("API did not stop within ten seconds") from None
            log.seek(0)
            if (
                process.returncode not in (0, -signal.SIGTERM)
                or "Application shutdown complete." not in log.read()
            ):
                raise RuntimeError("API did not complete lifespan shutdown")
        after = cache_state(cache)
        if before != after:
            raise RuntimeError("Persisted embeddings or FAISS index were rewritten")
        return {
            "cache_reused": True,
            "startup_model_requests": 0,
            "health_model_requests": 0,
            "question_status": status,
            "cache": after,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["seed", "run"])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    cache = Path(os.environ["NASA_RAG_CACHE_DIR"])
    if args.mode == "seed":
        report = seed(cache)
    else:
        command = args.command
        if command[:1] == ["--"]:
            command = command[1:]
        if not command:
            parser.error("run requires the inspected image command")
        report = run(cache, command)
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
