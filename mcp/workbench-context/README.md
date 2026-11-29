# WorkBench Context MCP

Scoped project, run, evidence and review tools for the
`workbench-assembler` role.

The server discovers the Smart Workbench root by walking upward from its current
directory. Set `SMART_WORKBENCH_ROOT` to an absolute path when discovery is not
appropriate.

It never controls physical hardware. Definition files are read-only. Runtime
writes are schema-validated, atomic where possible and confined to
`projects/<project>/runs/<run>`.

`create_run(project_id, run_id, mode)` accepts `cloud`, `hybrid` or `local`
(`hybrid` remains the compatibility default). It copies the canonical execution
profile into run state. Cloud-review tools reject any run whose profile does
not explicitly allow on-request review.
