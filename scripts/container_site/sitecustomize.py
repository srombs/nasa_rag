"""Test-only hook, mounted outside the image and enabled only for its child."""

import json
import os
from pathlib import Path


def install() -> None:
    from container_mock_provider import install_provider

    directory = Path(os.environ["NASA_RAG_CONTAINER_CHECK_DIR"])

    def write(name, value):
        target = directory / name
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(value))
        temporary.replace(target)

    def count(kind):
        write("provider.json", dict(requests))

    requests = install_provider(1536, on_request=count)
    write("provider.json", {})


if os.environ.get("NASA_RAG_CONTAINER_CHECK_DIR"):
    try:
        install()
    except Exception:
        # Python normally ignores sitecustomize errors; a broken check must fail.
        import traceback

        traceback.print_exc()
        os._exit(1)
