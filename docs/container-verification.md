# Linux container smoke test and CI

The **Tests and Linux container** [workflow](../.github/workflows/checks.yml)
runs on pull requests and pushes to `main`. It runs the regular tests, builds
our production Docker image, then sends HTTP requests to the packaged API.
It uses locked `web` and `dev` dependencies. It does not deploy the application.

## What is being tested?

| Command | What it tests |
| --- | --- |
| `uv run --extra web --extra dev python -m pytest -q` | Application behavior, API contracts, streaming, failure handling, and the smoke-test helpers. |
| `uv run --extra web --extra dev python -m pytest -q tests/test_container_check.py` | The smoke-test helper against two real local API processes. It does not build or start Docker. |
| `python3 scripts/check_container.py --output /tmp/container-check.json` | The production Linux image and its running API. Requires Docker and a running Docker engine. |

The main container check tests the application through `/health` and `/ask`.
The scripts provide the setup, requests, assertions, and cleanup.
The separate pytest tests verify that this tooling works and rejects missing caches.

## Container flow

1. Build the root Dockerfile and inspect the image's startup command.
2. Import the installed package and FAISS inside the image. Check the bundled
   documents and confirm imports did not create caches or model-cost logs.
3. Create a temporary volume. Seed synthetic document embeddings and a FAISS
   index through the application's normal cache interfaces.
4. Start the packaged API with the image's startup command and a supplied port.
   Wait for `/health` to return `200` and `{"status": "ok"}`.
   Startup and health must make zero model calls.
5. Send one `POST /ask` request. Require `200`, a nonempty answer, and no new
   document embeddings. Stop the server and require Uvicorn's shutdown completion.
6. Start a second fresh container against the same volume and repeat the checks.
   Both starts must retain the embedding contents and the FAISS file's hash and
   modification time. Write the JSON report and remove temporary resources.

The built image remains available for inspection. The `--image TAG` argument
changes its tag. `--skip-build --image TAG` checks an existing image.
Failures exit nonzero. CI uploads the report when one was produced.

## Model calls and test isolation

The API receives real HTTP requests. Its actual retrieval and answer pipeline runs.
A [small provider substitute](../scripts/container_mock_provider.py) supplies fake
OpenAI responses, so the check needs no credentials or paid model calls.
It permits different reranking counts and corpus sizes; detailed pipeline
expectations belong in the regular tests.

The startup hook only installs the fake provider transport. It does not modify
application initialization, pause requests, or replace the application lifespan.
Test scripts are mounted read-only and are excluded from the production image.
The running test containers have external networking disabled.

## Limits

This checks packaging, startup, one successful request, shutdown, and cache reuse.
Detailed busy, validation, request-ID, streaming, and failure cases remain in
[API tests](../tests/test_web.py) and [stream tests](../tests/test_web_stream.py).
Synthetic embeddings and model responses do not establish answer quality or live
OpenAI compatibility. Local container HTTP does not establish Railway networking
or deployed credentials.

The controller launches the image command as a child process and sends SIGTERM
to that child. It does not test the image's normal PID 1 behavior under `docker stop`.
CI tests an image built from the source; Railway builds its image separately.
The check does not prove that the same image digest is deployed.

## Verification and deployment

The earlier, more extensive container check passed in historical
[GitHub Actions run 41704044621](https://github.com/srombs/nasa_rag/actions/runs/41704044621).
That result applies to its recorded commit, not the revised checker.
Docker is unavailable on this workstation. The revised probe can be exercised
locally through pytest; the revised image check requires a Linux CI run.

The workflow can act as a deployment gate when Railway's **Wait for CI** setting
is enabled. The configured `/health` readiness check remains a separate runtime
gate. See the [deployment guide](railway-deployment.md#wait-for-ci).
