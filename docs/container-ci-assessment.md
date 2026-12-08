# Container CI assessment

Research date: 2026-12-08. Scope: the current offline container checks and their value for this small NASA RAG demo.

## Assessment

The approach is valid backend engineering. Building an image, starting the packaged service, and replacing external services during tests are documented practices.
Docker explicitly demonstrates building an image and running it before publication. Testcontainers demonstrates testing an application's HTTP endpoint against a mocked external HTTP API.
These examples establish credible precedent, not adoption rates or one universal company standard.
Sources: [Docker image testing](https://docs.docker.com/build/ci/github-actions/test-before-push/), [Testcontainers MockServer guide](https://testcontainers.com/guides/testing-rest-api-integrations-using-mockserver/).

The custom Python controller is an implementation choice. A framework is optional; its value depends on clear checks, reliable cleanup, useful failures, and maintenance effort.
This is an assessment of this repository, rather than a requirement from either source.

## What each layer establishes

| Layer | Evidence it provides | Limits |
| --- | --- | --- |
| Image build and package smoke check | The production image builds; installed imports, native FAISS dependencies, and bundled files work inside Linux. | A successful build alone does not establish runtime behavior. |
| Current offline service/component check | The actual API process uses a synthetic cache and completes requests with mocked provider responses. | It does not establish compatibility with the live provider or deployed hosting environment. |
| Hosted/live end-to-end check | A representative request crosses the deployed configuration, network, credentials, and real provider. | External outages, latency, and variable model answers can complicate diagnosis. |
| Monitoring | Observations of the deployed service reveal current availability, errors, latency, and resource pressure. | A past CI result cannot establish ongoing service health. |

The distinctions follow Docker's separate build/run steps, Testcontainers' external HTTP substitution, and Google's guidance on test scope and operational monitoring.
Sources: [Docker](https://docs.docker.com/build/ci/github-actions/test-before-push/), [Testcontainers](https://testcontainers.com/guides/testing-rest-api-integrations-using-mockserver/),
[Google testing guidance](https://testing.googleblog.com/2015/04/just-say-no-to-more-end-to-end-tests.html?showComment=1430929132458),
[Google SRE monitoring](https://sre.google/sre-book/monitoring-distributed-systems/).

## Value and costs in this repository

The image check covers risks that local Python API tests cannot establish: Linux native libraries, the installed package, bundled corpus, and container filesystem behavior.
The two fresh containers also exercise a persisted volume and compatible cache reuse. These are concrete reasons to retain some container coverage.
Evidence: [Docker packaging](docker.md), [image controller](../scripts/check_container.py), [runtime probe](../scripts/container_runtime_check.py).

The provider substitute uses an in-process HTTP transport, rather than a separate mock server.
It exercises SDK request serialization and response parsing, but does not exercise outbound sockets, DNS, TLS, credentials, or live provider behavior.
The Testcontainers guide supports HTTP-level substitution; its separate mock server exercises a broader network boundary.
Evidence: [provider substitute](../scripts/container_mock_provider.py), [Testcontainers HTTP mocking](https://testcontainers.com/guides/testing-rest-api-integrations-using-mockserver/).

The simplified startup hook only replaces the SDK client constructor to install fake HTTP responses.
It does not modify the app's lifespan or pause startup and requests.
The checker requires a successful answer and cache reuse, without fixed question-call or chunk counts.
Detailed busy-request and request-ID assertions remain in the regular API tests.
Evidence: [startup hook](../scripts/container_site/sitecustomize.py), [runtime probe](../scripts/container_runtime_check.py), [probe regression test](../tests/test_container_check.py).

Shutdown coverage has a specific boundary: the controller replaces the container entrypoint, then launches the inspected production command as a child.
The probe sends SIGTERM to that child and observes lifespan completion.
It does not directly prove signal delivery through the image's normal PID 1 startup under `docker stop` or hosted termination.
Evidence: [image controller](../scripts/check_container.py), [runtime probe](../scripts/container_runtime_check.py).

## Applied scope for this demo

The checker now builds the image, imports FAISS and the installed package, checks bundled files, starts the service, and runs one mocked question.
It retains a cache restart check because persisted embeddings are part of the deployment's expected behavior.
Outcome assertions and zero startup/document-embedding calls replace fixed pipeline-call expectations.
Detailed busy, request-ID, and API contract cases stay in [API tests](../tests/test_web.py) and [lifecycle tests](../tests/test_web_lifecycle.py).

Google recommends fast, reliable tests that isolate failures, with fewer broad end-to-end checks.
It explicitly says the mix differs by team; its illustrative percentages are not a target for this project.
Source: [Google testing guidance](https://testing.googleblog.com/2015/04/just-say-no-to-more-end-to-end-tests.html?showComment=1430929132458).

Use a separate occasional hosted check for deployment and live-provider confidence, plus simple operational health observations.
Avoid expanding this demo into a large staging system solely to match larger-company processes.
The appropriate scope is an engineering judgment; Google SRE likewise emphasizes understandable monitoring and avoiding unnecessary complexity.
Source: [Google SRE monitoring](https://sre.google/sre-book/monitoring-distributed-systems/).

## Verification limits

This assessment reviewed documentation and source code. It did not execute Docker or hosted checks.
Docker is unavailable on this workstation. Earlier local regression results do not replace a successful run of the revised Linux container check.
The historical CI result recorded in [container verification](container-verification.md) applies to its recorded commit, not automatically to subsequent edits.
The workflow tests a local image ID but does not publish or promote that image to deployment.
The documented deployment builds the Dockerfile separately, so CI does not establish that the exact tested image digest is deployed.
Evidence: [workflow](../.github/workflows/checks.yml), [deployment guide](railway-deployment.md).
