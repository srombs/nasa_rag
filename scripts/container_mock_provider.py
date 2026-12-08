"""Offline provider responses for functional container verification."""

import json
from collections import Counter
from collections.abc import Callable

import httpx2 as httpx
import openai


def install_provider(
    dimensions: int,
    on_request: Callable[[str], None] | None = None,
) -> Counter[str]:
    """Substitute only provider HTTP; reject document embedding requests."""
    requests: Counter[str] = Counter()
    real_openai = openai.OpenAI

    def count(request: httpx.Request) -> None:
        payload = json.loads(request.content)
        if request.url.path.endswith("/embeddings"):
            kind = (
                "query_embedding"
                if isinstance(payload["input"], str)
                else "document_embedding"
            )
        elif request.url.path.endswith("/responses"):
            kind = payload.get("text", {}).get("format", {}).get("name", "answer")
        else:
            raise RuntimeError("Unexpected provider endpoint")
        requests[kind] += 1
        if on_request is not None:
            on_request(kind)
        if kind == "document_embedding":
            raise RuntimeError("Container checks require persisted embeddings")

    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        if request.url.path.endswith("/embeddings"):
            body = {
                "object": "list",
                "model": payload["model"],
                "data": [
                    {
                        "object": "embedding",
                        "index": 0,
                        "embedding": [1.0] + [0.0] * (dimensions - 1),
                    }
                ],
            }
        else:
            kind = payload.get("text", {}).get("format", {}).get("name")
            if kind == "retrieval_plan":
                output = json.dumps(
                    {
                        "search_query": payload["input"],
                        "source_file_filter": None,
                    }
                )
            elif kind == "rerank_result":
                output = '{"score": 0.8, "reason": "Mock evidence score"}'
            elif kind is None:
                output = "Mock answer for container verification."
            else:
                raise RuntimeError("Unexpected provider response format")
            body = {
                "id": "resp_container_check",
                "object": "response",
                "created_at": 0,
                "model": payload["model"],
                "status": "completed",
                "output": [
                    {
                        "id": "msg_container_check",
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [
                            {"type": "output_text", "text": output, "annotations": []}
                        ],
                    }
                ],
            }
        return httpx.Response(200, json=body)

    def client(*args, **kwargs):
        kwargs["http_client"] = httpx.Client(
            transport=httpx.MockTransport(respond),
            event_hooks={"request": [count]},
        )
        return real_openai(*args, **kwargs)

    setattr(openai, "OpenAI", client)
    return requests
