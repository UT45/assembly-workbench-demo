# Smart Assembly Workbench — Context MCP Demo

**Evidence-driven AI assistance for electronics assembly, with deterministic state transitions and human-controlled physical work.**

This curated demonstration extracts the project-local context server from an independent AI-first engineering lab. It supports structured project definitions, assembly plans, evidence records, observations, blockers, and review decisions. It does not autonomously assemble electronics or control hardware.

## Architecture

```mermaid
flowchart TD
    A[Human operator and AI client] --> B[Scoped Context MCP]
    C[Project contracts and assembly plan] --> B
    D[Image evidence and observations] --> B
    B --> E[Schema validation and revision checks]
    E --> F[Run state and timeline]
    E --> G[Confirmation and safety gates]
    F --> H[Advisory cloud review]
    H --> B
```

## Engineering features

- JSON Schema contracts for project definitions, bills of materials, wiring, plans, safety, evidence, and acceptance.
- Explicit cloud, hybrid, and local execution profiles recorded in each run.
- Structured visible, inferred, and unknown observations.
- Evidence ingestion with content hashes and run-local state.
- Revision-checked step transitions, blockers, explicit human confirmations, and a first-power readiness gate.
- Mode-gated advisory cloud review that does not silently change assembly state.
- A project-local MCP interface with a real stdio handshake test.

## Run the demonstration

Requires Python 3.12. No printer, robot, camera, local LLM server, SSH connection, or API key is required for these tests.

```bash
sh operator/bootstrap.sh
operator/.runtime/venv/bin/python -m unittest discover -s mcp/workbench-context -p 'test_*.py' -v
operator/.runtime/venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
```

The tests construct temporary project definitions and synthetic image evidence. They exercise the run lifecycle, evidence handling, confirmation and power-gate behavior, cloud-review boundaries, and execution-mode policies.

To connect an MCP client, configure a local stdio server using `sh operator/run-workbench-mcp.sh` with the absolute path to the script. The server exposes context tools, not device-control tools. Project definitions can be started from `templates/assembly-project/`.

## Scope and limitations

The full private workbench also contains operator-side evidence transport, remote runtime synchronization, agent configuration, and real hardware project definitions. Those components and real photographs are intentionally excluded from this demo. Execution profiles describe the intended authority and transport boundaries; this snapshot does not provision remote hosts or execute an actual cloud review.

The underlying assembly project is an R&D effort. Passing software tests does not certify physical readiness, electrical safety, or completion of a real assembly.

## Repository layout

| Path | Purpose |
| --- | --- |
| mcp/workbench-context/ | Context server and integration tests |
| contracts/ | JSON Schema definitions |
| execution-profiles/ | Cloud, hybrid, and local policies |
| templates/ | Draft assembly project starter |
| operator/ | Standalone bootstrap and stdio launcher |
| tests/ | MCP handshake regression |

License and public distribution remain pending owner review.
