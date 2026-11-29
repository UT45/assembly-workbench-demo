# 🔧 Smart Assembly Workbench

**AI-first electronics assembly with evidence-driven validation.**

A scoped MCP context server supports structured assembly plans, image evidence, and deterministic run transitions while humans retain control of physical work.

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB)
![MCP](https://img.shields.io/badge/MCP-Integration-334155)
![JSON Schema](https://img.shields.io/badge/Contracts-JSON_Schema-334155)
[![Offline regression](https://github.com/UT45/assembly-workbench-demo/actions/workflows/offline-regression.yml/badge.svg)](https://github.com/UT45/assembly-workbench-demo/actions/workflows/offline-regression.yml)

## Capabilities

| | |
| --- | --- |
| ⚙️ **Hybrid execution** | Cloud, local and hybrid policy profiles |
| 📷 **Visual evidence** | Image records and structured observations |
| 🛡️ **Safety gates** | Revision checks and explicit confirmations |
| 🔄 **Assembly context** | Scoped MCP tools and advisory review |

## Workflow

```mermaid
flowchart LR
    A[Plan] --> B[Observe]
    B --> C[Validate]
    C --> D[Human confirmation]
    D --> E[Update run]
    E --> B
```

## Explore

- [Quick start & offline tests](docs/PROJECT_GUIDE.md#run-the-demonstration)
- [Architecture & scope](docs/PROJECT_GUIDE.md#architecture)
- [MCP implementation](mcp/workbench-context/) · [Project contracts](contracts/)

Independent R&D demonstration. Synthetic evidence tests require no hardware or LLM. This server does not control physical devices or certify assembly readiness. License and public distribution are pending owner review.
