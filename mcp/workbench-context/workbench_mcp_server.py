from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import jsonschema
import yaml
from mcp.server.fastmcp import FastMCP, Image
from PIL import Image as PillowImage


mcp = FastMCP(
    "WorkBenchContext",
    instructions=(
        "Operate on one Smart Workbench project and run. Call bootstrap before "
        "assembly guidance. Treat definitions as read-only, separate visible "
        "facts from inference, use guarded transitions, and never approve "
        "power-on when any required gate is missing."
    ),
)

ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
STEP_PATTERN = re.compile(r"^S[0-9]{3}$")
EVIDENCE_PATTERN = re.compile(r"^E[0-9]{8}T[0-9]{6}Z-[a-f0-9]{6}$")
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
DECISIONS = {"pass", "fail", "uncertain", "blocked"}
EXECUTION_MODES = {"cloud", "hybrid", "local"}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return (value or _utc_now()).isoformat().replace("+00:00", "Z")


def _safe_id(value: str, label: str) -> str:
    normalized = value.strip()
    if not ID_PATTERN.fullmatch(normalized):
        raise ValueError(f"{label} must use lowercase letters, digits and hyphens: {value!r}")
    return normalized


def _root() -> Path:
    configured = os.environ.get("SMART_WORKBENCH_ROOT", "").strip()
    if configured:
        root = Path(configured).expanduser().resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"SMART_WORKBENCH_ROOT does not exist: {root}")
        return root

    current = Path.cwd().resolve()
    for candidate in (current, *current.parents):
        if (
            (candidate / "contracts" / "project.schema.json").is_file()
            and (candidate / "projects").is_dir()
        ):
            return candidate
    raise FileNotFoundError(
        "Smart Workbench root was not found. Start inside the project or set SMART_WORKBENCH_ROOT."
    )


def _project_dir(project_id: str) -> Path:
    project = _safe_id(project_id, "project_id")
    path = (_root() / "projects" / project).resolve()
    expected_parent = (_root() / "projects").resolve()
    if path.parent != expected_parent or not path.is_dir():
        raise FileNotFoundError(f"Assembly project does not exist: {project}")
    return path


def _run_dir(project_id: str, run_id: str, must_exist: bool = True) -> Path:
    run = _safe_id(run_id, "run_id")
    path = (_project_dir(project_id) / "runs" / run).resolve()
    runs_root = (_project_dir(project_id) / "runs").resolve()
    if path.parent != runs_root:
        raise ValueError("Run path escaped the project")
    if must_exist and not path.is_dir():
        raise FileNotFoundError(f"Assembly run does not exist: {run}")
    return path


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Required file does not exist: {path}")
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a YAML mapping: {path}")
    return value


def _load_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return value


def _write_yaml_atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = yaml.safe_dump(value, sort_keys=False, allow_unicode=True)
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    ) as handle:
        handle.write(payload)
        temporary = Path(handle.name)
    os.replace(temporary, path)


def _write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    ) as handle:
        handle.write(payload)
        temporary = Path(handle.name)
    os.replace(temporary, path)


def _append_jsonl(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError(f"Expected object at {path}:{line_number}")
        rows.append(value)
    return rows


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _schema(name: str) -> dict[str, Any]:
    return _load_json(_root() / "contracts" / name)


def _validate(value: dict[str, Any], schema_name: str) -> list[str]:
    validator = jsonschema.Draft202012Validator(
        _schema(schema_name),
        format_checker=jsonschema.FormatChecker(),
    )
    return [
        f"{'/'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
        for error in sorted(validator.iter_errors(value), key=lambda item: list(item.absolute_path))
    ]


def _state(project_id: str, run_id: str) -> tuple[Path, dict[str, Any]]:
    path = _run_dir(project_id, run_id) / "CURRENT_STATE.yaml"
    return path, _load_yaml(path)


def _step(project_id: str, step_id: str) -> dict[str, Any]:
    if not STEP_PATTERN.fullmatch(step_id):
        raise ValueError(f"Invalid step ID: {step_id}")
    return _load_yaml(_project_dir(project_id) / "plan" / "steps" / f"{step_id}.yaml")


def _plan(project_id: str) -> dict[str, Any]:
    return _load_yaml(_project_dir(project_id) / "plan" / "manifest.yaml")


def _project(project_id: str) -> dict[str, Any]:
    return _load_yaml(_project_dir(project_id) / "project.yaml")


def _execution_profile(mode: str) -> dict[str, Any]:
    normalized = mode.strip().lower()
    if normalized not in EXECUTION_MODES:
        raise ValueError(
            f"mode must be one of {sorted(EXECUTION_MODES)}: {mode!r}"
        )
    profile = _load_yaml(_root() / "execution-profiles" / f"{normalized}.yaml")
    errors = _validate(profile, "execution-profile.schema.json")
    if errors:
        raise ValueError(f"Execution profile is invalid ({normalized}): {errors}")
    if profile.get("id") != normalized:
        raise ValueError(f"Execution profile ID does not match filename: {normalized}")
    return profile


def _require_cloud_review(state: dict[str, Any]) -> None:
    execution = state.get("execution", {})
    if execution.get("cloudReview") != "on-request":
        raise PermissionError(
            f"Cloud review is disabled for execution mode {execution.get('id')!r}"
        )


def _wiring_slice(project_id: str, references: list[str]) -> dict[str, Any]:
    wiring = _load_yaml(_project_dir(project_id) / "wiring.yaml")
    nets = wiring.get("nets", [])
    if not references or not isinstance(nets, list):
        return {"references": references, "nets": []}
    tokens = {item.lower() for item in references}
    matches: list[Any] = []
    for net in nets:
        serialized = json.dumps(net, ensure_ascii=False).lower()
        if any(token in serialized for token in tokens):
            matches.append(net)
    return {"references": references, "nets": matches}


def _latest_evidence(project_id: str, run_id: str) -> dict[str, Any] | None:
    rows = _read_jsonl(_run_dir(project_id, run_id) / "evidence" / "index.jsonl")
    return rows[-1] if rows else None


def _record_log(run_path: Path, record: dict[str, Any]) -> None:
    log_path = run_path / "ASSEMBLY_LOG.md"
    visible = record.get("visible", [])
    inferred = record.get("inferred", [])
    unknown = record.get("unknown", [])
    lines = [
        "",
        f"## {record['id']} — {record['step']} — {record['createdAt']}",
        "",
        f"Evidence: {record.get('evidenceId') or 'none'}",
        "",
        "Visible:",
        *[f"- {item}" for item in visible],
        "",
        "Inferred:",
        *[f"- {item}" for item in inferred],
        "",
        "Unknown:",
        *[f"- {item}" for item in unknown],
        "",
        f"Decision: {record['decision']}",
        "",
        f"Next action: {record['nextAction']}",
        "",
    ]
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines))


def _review_summaries(directory: Path) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    if not directory.is_dir():
        return summaries
    for path in sorted(directory.glob("*.json")):
        value = _load_json(path)
        step = value.get("step")
        step_id = step.get("id") if isinstance(step, dict) else step
        summaries.append(
            {
                "id": value.get("id"),
                "step": step_id,
                "stateRevision": value.get("stateRevision"),
                "question": value.get("question"),
                "confidence": value.get("confidence"),
                "recommendation": value.get("recommendation"),
                "file": path.name,
            }
        )
    return summaries


def _publish_cloud_context(project_id: str, run_id: str) -> dict[str, Any]:
    """Publish an atomic, read-only cloud snapshot and its incremental sync manifest."""
    run_path = _run_dir(project_id, run_id)
    project_value = _project(project_id)
    _, state = _state(project_id, run_id)
    step_value = _step(project_id, state["currentStep"])
    evidence = _read_jsonl(run_path / "evidence" / "index.jsonl")
    timeline = _read_jsonl(run_path / "observations.jsonl")
    confirmations = _read_jsonl(run_path / "confirmations.jsonl")
    requests = _review_summaries(run_path / "reviews" / "cloud" / "requests")
    responses = _review_summaries(run_path / "reviews" / "cloud" / "responses")
    response_ids = {item["id"] for item in responses}
    open_requests = [item for item in requests if item["id"] not in response_ids]
    generated_at = _iso()

    context = {
        "schemaVersion": 1,
        "generatedAt": generated_at,
        "project": {
            "id": project_value["id"],
            "title": project_value["title"],
            "goal": project_value["goal"],
            "status": project_value["status"],
            "planVersion": project_value["planVersion"],
            "source": project_value["source"],
        },
        "run": {
            "id": run_id,
            "revision": state["revision"],
            "status": state["status"],
            "power": state["power"],
            "completedSteps": state["completedSteps"],
            "execution": state["execution"],
        },
        "activeStep": step_value,
        "relevantWiring": _wiring_slice(
            project_id,
            step_value.get("relevantWiring", []),
        ),
        "blockers": state["blockers"],
        "confirmations": state["confirmations"],
        "confirmationAudit": confirmations[-8:],
        "latestEvidence": evidence[-1] if evidence else None,
        "recentEvidence": evidence[-12:],
        "recentTimeline": timeline[-12:],
        "cloudReview": {
            "openRequests": open_requests[-8:],
            "responses": responses[-8:],
            "boundary": "advisory-only-no-state-mutation",
        },
    }
    _write_json_atomic(run_path / "CLOUD_CONTEXT.json", context)

    relative_files: set[str] = {
        "CLOUD_CONTEXT.json",
        "CURRENT_STATE.yaml",
        "ASSEMBLY_LOG.md",
    }
    for optional in [
        "observations.jsonl",
        "confirmations.jsonl",
        "evidence/index.jsonl",
    ]:
        if (run_path / optional).is_file():
            relative_files.add(optional)
    for record in evidence:
        relative = record.get("file")
        if isinstance(relative, str) and (run_path / relative).is_file():
            relative_files.add(relative)
    for directory in [
        run_path / "reviews" / "cloud" / "requests",
        run_path / "reviews" / "cloud" / "responses",
    ]:
        if directory.is_dir():
            for path in directory.glob("*.json"):
                relative_files.add(path.relative_to(run_path).as_posix())

    evidence_digests = {
        record["file"]: record["sha256"]
        for record in evidence
        if isinstance(record.get("file"), str) and isinstance(record.get("sha256"), str)
    }
    files = []
    for relative in sorted(relative_files):
        path = run_path / relative
        if not path.is_file():
            continue
        files.append(
            {
                "path": relative,
                "size": path.stat().st_size,
                "sha256": evidence_digests.get(relative) or _sha256(path),
            }
        )
    manifest = {
        "schemaVersion": 1,
        "generatedAt": generated_at,
        "project": project_id,
        "run": run_id,
        "executionMode": state["execution"]["id"],
        "stateRevision": state["revision"],
        "planVersion": state["planVersion"],
        "files": files,
    }
    _write_json_atomic(run_path / "sync-manifest.json", manifest)
    return manifest


@mcp.tool()
def list_projects() -> dict[str, Any]:
    """List Smart Workbench assembly definitions available under projects."""
    projects: list[dict[str, Any]] = []
    for path in sorted((_root() / "projects").iterdir()):
        if not path.is_dir() or not (path / "project.yaml").is_file():
            continue
        value = _load_yaml(path / "project.yaml")
        projects.append(
            {
                "id": value.get("id", path.name),
                "title": value.get("title"),
                "status": value.get("status"),
                "planVersion": value.get("planVersion"),
            }
        )
    return {"ok": True, "projects": projects}


@mcp.tool()
def validate_project(project_id: str) -> dict[str, Any]:
    """Validate an assembly definition and all declared steps without changing it."""
    errors: list[str] = []
    project_path = _project_dir(project_id)
    required = [
        "project.yaml",
        "bom.yaml",
        "wiring.yaml",
        "safety.yaml",
        "acceptance.yaml",
        "plan/manifest.yaml",
    ]
    for relative in required:
        if not (project_path / relative).is_file():
            errors.append(f"missing: {relative}")

    if errors:
        return {"ok": False, "project": project_id, "errors": errors}

    project_value = _project(project_id)
    plan_value = _plan(project_id)
    errors.extend(_validate(project_value, "project.schema.json"))
    errors.extend(_validate(plan_value, "assembly-plan.schema.json"))
    for relative, schema_name in [
        ("bom.yaml", "bom.schema.json"),
        ("wiring.yaml", "wiring.schema.json"),
        ("safety.yaml", "safety.schema.json"),
        ("acceptance.yaml", "acceptance.schema.json"),
    ]:
        value = _load_yaml(project_path / relative)
        errors.extend(
            f"{relative}: {message}" for message in _validate(value, schema_name)
        )
        if value.get("project") != project_id:
            errors.append(f"{relative}: project does not match the project directory")
        if (
            project_value.get("status") in {"approved", "ready-for-run"}
            and value.get("status") != "approved"
        ):
            errors.append(f"{relative}: status is not approved")
    if project_value.get("id") != project_id:
        errors.append("project.yaml id does not match the project directory")
    if plan_value.get("project") != project_id:
        errors.append("plan manifest project does not match the project directory")
    if plan_value.get("version") != project_value.get("planVersion"):
        errors.append("plan version does not match project planVersion")
    if (
        project_value.get("status") in {"approved", "ready-for-run"}
        and project_value.get("openQuestions")
    ):
        errors.append("approved project has unresolved openQuestions")
    if (
        project_value.get("status") in {"approved", "ready-for-run"}
        and plan_value.get("status") != "approved"
    ):
        errors.append("approved project has a plan that is not approved")

    declared_steps = plan_value.get("steps", [])
    for index, step_id in enumerate(declared_steps if isinstance(declared_steps, list) else []):
        try:
            step_value = _step(project_id, str(step_id))
            if step_value.get("id") != step_id:
                errors.append(f"{step_id}: step id does not match its filename")
            errors.extend(
                f"{step_id}: {message}"
                for message in _validate(step_value, "assembly-step.schema.json")
            )
            expected_next = (
                declared_steps[index + 1] if index + 1 < len(declared_steps) else None
            )
            if step_value.get("nextStep") != expected_next:
                errors.append(
                    f"{step_id}: nextStep must be {expected_next!r} for the linear MVP plan"
                )
        except Exception as exc:
            errors.append(f"{step_id}: {exc}")

    return {
        "ok": not errors,
        "project": project_id,
        "status": project_value.get("status"),
        "planStatus": plan_value.get("status"),
        "errors": errors,
    }


@mcp.tool()
def create_run(project_id: str, run_id: str, mode: str = "hybrid") -> dict[str, Any]:
    """Create one mutable physical assembly run from an approved definition."""
    validation = validate_project(project_id)
    if not validation["ok"]:
        raise ValueError(f"Project validation failed: {validation['errors']}")
    project_value = _project(project_id)
    plan_value = _plan(project_id)
    if project_value.get("status") not in {"approved", "ready-for-run"}:
        raise ValueError("Project must be approved before a run is created")
    if plan_value.get("status") != "approved":
        raise ValueError("Plan must be approved before a run is created")
    steps = plan_value.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("Approved plan has no steps")
    execution = _execution_profile(mode)

    run_path = _run_dir(project_id, run_id, must_exist=False)
    if run_path.exists():
        raise FileExistsError(f"Run already exists: {run_id}")
    for relative in [
        "evidence/inbox",
        "evidence/processed",
        "reviews/cloud/inbox",
        "reviews/cloud/requests",
        "reviews/cloud/responses",
    ]:
        (run_path / relative).mkdir(parents=True, exist_ok=True)

    state = {
        "schemaVersion": 1,
        "revision": 1,
        "project": project_id,
        "run": run_id,
        "execution": execution,
        "planVersion": plan_value["version"],
        "status": "created",
        "currentStep": steps[0],
        "power": "disconnected",
        "completedSteps": [],
        "evidence": [],
        "blockers": [],
        "confirmations": [],
        "latestEvidence": None,
    }
    errors = _validate(state, "current-state.schema.json")
    if errors:
        raise ValueError(f"Generated state is invalid: {errors}")
    _write_yaml_atomic(run_path / "CURRENT_STATE.yaml", state)
    (run_path / "ASSEMBLY_LOG.md").write_text(
        f"# Assembly log\n\nProject: {project_id}\nRun: {run_id}\n",
        encoding="utf-8",
    )
    _publish_cloud_context(project_id, run_id)
    return {"ok": True, "project": project_id, "run": run_id, "state": state}


@mcp.tool()
def validate_run(project_id: str, run_id: str) -> dict[str, Any]:
    """Validate run state and its relationship to the selected definition."""
    errors: list[str] = []
    _, state = _state(project_id, run_id)
    errors.extend(_validate(state, "current-state.schema.json"))
    execution = state.get("execution")
    if isinstance(execution, dict):
        errors.extend(
            f"execution: {message}"
            for message in _validate(execution, "execution-profile.schema.json")
        )
        mode = execution.get("id")
        if isinstance(mode, str) and mode in EXECUTION_MODES:
            if execution != _execution_profile(mode):
                errors.append("run execution profile does not match the canonical profile")
    project_value = _project(project_id)
    plan_value = _plan(project_id)
    if state.get("planVersion") != plan_value.get("version"):
        errors.append("run planVersion does not match current plan version")
    if state.get("project") != project_value.get("id"):
        errors.append("run project does not match project definition")
    return {"ok": not errors, "project": project_id, "run": run_id, "errors": errors}


@mcp.tool()
def ingest_evidence(project_id: str, run_id: str) -> dict[str, Any]:
    """Register processed images uploaded to the run evidence inbox."""
    run_path = _run_dir(project_id, run_id)
    inbox = run_path / "evidence" / "inbox"
    processed = run_path / "evidence" / "processed"
    inbox.mkdir(parents=True, exist_ok=True)
    processed.mkdir(parents=True, exist_ok=True)
    index_path = run_path / "evidence" / "index.jsonl"
    existing = _read_jsonl(index_path)
    known_hashes = {row.get("sha256") for row in existing}
    imported: list[dict[str, Any]] = []

    for source in sorted(inbox.iterdir()):
        if not source.is_file() or source.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        metadata_path = source.with_suffix(".json")
        metadata = _load_json(metadata_path) if metadata_path.is_file() else {}
        if digest in known_hashes:
            source.unlink()
            metadata_path.unlink(missing_ok=True)
            continue
        stamp = datetime.fromtimestamp(source.stat().st_mtime, timezone.utc)
        candidate = source.stem
        evidence_id = (
            candidate
            if EVIDENCE_PATTERN.fullmatch(candidate)
            else f"E{stamp.strftime('%Y%m%dT%H%M%SZ')}-{digest[:6]}"
        )
        if metadata and metadata.get("id") != evidence_id:
            raise ValueError(
                f"Evidence metadata ID does not match its image: {metadata.get('id')!r}"
            )
        expected_digest = metadata.get("processedSha256")
        if expected_digest and expected_digest != digest:
            raise ValueError(f"Evidence digest does not match metadata: {evidence_id}")
        destination = processed / f"{evidence_id}{source.suffix.lower()}"
        if destination.exists():
            raise FileExistsError(f"Evidence ID already exists: {evidence_id}")
        with PillowImage.open(source) as image:
            width, height = image.size
        record = {
            "schemaVersion": 1,
            "id": evidence_id,
            "capturedAt": metadata.get("capturedAt", _iso(stamp)),
            "receivedAt": _iso(),
            "file": destination.relative_to(run_path).as_posix(),
            "source": metadata.get("source", "operator-bridge"),
            "sha256": digest,
            "width": width,
            "height": height,
        }
        errors = _validate(record, "evidence-record.schema.json")
        if errors:
            raise ValueError(f"Evidence record is invalid: {errors}")
        shutil.move(str(source), destination)
        _append_jsonl(index_path, record)
        metadata_path.unlink(missing_ok=True)
        known_hashes.add(digest)
        imported.append(record)

    if imported:
        state_path, state = _state(project_id, run_id)
        for record in imported:
            if record["id"] not in state["evidence"]:
                state["evidence"].append(record["id"])
        state["latestEvidence"] = imported[-1]["id"]
        state["revision"] += 1
        _write_yaml_atomic(state_path, state)
        _publish_cloud_context(project_id, run_id)

    return {"ok": True, "project": project_id, "run": run_id, "imported": imported}


@mcp.tool()
def get_latest_evidence(project_id: str, run_id: str) -> dict[str, Any]:
    """Return metadata and absolute path for the latest registered evidence."""
    record = _latest_evidence(project_id, run_id)
    if not record:
        return {"ok": False, "error": "No registered evidence"}
    image_path = (_run_dir(project_id, run_id) / record["file"]).resolve()
    return {**record, "ok": True, "absolutePath": str(image_path)}


@mcp.tool()
def get_latest_evidence_image(project_id: str, run_id: str) -> Image:
    """Return the latest registered evidence as model-visible image content."""
    record = _latest_evidence(project_id, run_id)
    if not record:
        raise FileNotFoundError("No registered evidence")
    image_path = (_run_dir(project_id, run_id) / record["file"]).resolve()
    if not image_path.is_file():
        raise FileNotFoundError(f"Evidence file is missing: {image_path}")
    return Image(path=str(image_path))


@mcp.tool()
def get_active_step(project_id: str, run_id: str) -> dict[str, Any]:
    """Return current step, relevant wiring and runtime blockers."""
    _, state = _state(project_id, run_id)
    step_value = _step(project_id, state["currentStep"])
    references = step_value.get("relevantWiring", [])
    return {
        "ok": True,
        "project": project_id,
        "run": run_id,
        "revision": state["revision"],
        "step": step_value,
        "wiring": _wiring_slice(project_id, references if isinstance(references, list) else []),
        "power": state["power"],
        "blockers": state["blockers"],
        "confirmations": state["confirmations"],
        "execution": state["execution"],
    }


@mcp.tool()
def bootstrap(project_id: str, run_id: str) -> dict[str, Any]:
    """Return one compact context bundle for resuming an assembly session."""
    validation = validate_run(project_id, run_id)
    if not validation["ok"]:
        return {"ok": False, "validation": validation}
    project_value = _project(project_id)
    _, state = _state(project_id, run_id)
    active = get_active_step(project_id, run_id)
    latest = _latest_evidence(project_id, run_id)
    allowed_actions = [
        "ingest_evidence",
        "review_evidence",
        "record_observation",
        "record_confirmation",
        "manage_blocker",
        "request_guarded_transition",
    ]
    if state["execution"]["cloudReview"] == "on-request":
        allowed_actions.extend(
            [
                "prepare_cloud_review",
                "ingest_cloud_reviews",
            ]
        )
    return {
        "ok": True,
        "project": {
            "id": project_value["id"],
            "title": project_value["title"],
            "goal": project_value["goal"],
            "status": project_value["status"],
            "planVersion": project_value["planVersion"],
            "source": project_value["source"],
        },
        "run": {
            "id": run_id,
            "revision": state["revision"],
            "status": state["status"],
            "power": state["power"],
            "completedSteps": state["completedSteps"],
            "execution": state["execution"],
        },
        "activeStep": active["step"],
        "relevantWiring": active["wiring"],
        "blockers": state["blockers"],
        "confirmations": state["confirmations"],
        "latestEvidence": latest,
        "allowedActions": allowed_actions,
    }


@mcp.tool()
def get_timeline(project_id: str, run_id: str, limit: int = 10) -> dict[str, Any]:
    """Return the newest structured observations without loading the whole log."""
    bounded = max(1, min(int(limit), 50))
    rows = _read_jsonl(_run_dir(project_id, run_id) / "observations.jsonl")
    return {"ok": True, "items": rows[-bounded:]}


@mcp.tool()
def record_observation(
    project_id: str,
    run_id: str,
    evidence_id: str,
    visible: list[str],
    inferred: list[str],
    unknown: list[str],
    decision: str,
    next_action: str,
) -> dict[str, Any]:
    """Append a structured evidence observation without transitioning the step."""
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {sorted(DECISIONS)}")
    if decision == "pass" and unknown:
        raise ValueError("A pass observation cannot contain unresolved unknowns")
    state_path, state = _state(project_id, run_id)
    if evidence_id and evidence_id not in state["evidence"]:
        raise ValueError(f"Evidence is not registered in this run: {evidence_id}")
    record = {
        "schemaVersion": 1,
        "id": f"O{_utc_now().strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}",
        "createdAt": _iso(),
        "step": state["currentStep"],
        "evidenceId": evidence_id or None,
        "visible": list(visible),
        "inferred": list(inferred),
        "unknown": list(unknown),
        "decision": decision,
        "nextAction": next_action,
    }
    run_path = _run_dir(project_id, run_id)
    _append_jsonl(run_path / "observations.jsonl", record)
    _record_log(run_path, record)
    if decision == "blocked":
        state["status"] = "blocked"
    elif state["status"] == "created":
        state["status"] = "assembling"
    state["revision"] += 1
    _write_yaml_atomic(state_path, state)
    _publish_cloud_context(project_id, run_id)
    return {"ok": True, "observation": record, "revision": state["revision"]}


@mcp.tool()
def set_blocker(
    project_id: str,
    run_id: str,
    blocker_id: str,
    severity: str,
    message: str,
) -> dict[str, Any]:
    """Create or update a scoped run blocker."""
    if severity not in {"info", "warning", "critical"}:
        raise ValueError("severity must be info, warning or critical")
    state_path, state = _state(project_id, run_id)
    blockers = state["blockers"]
    existing = next((item for item in blockers if item["id"] == blocker_id), None)
    value = {
        "id": blocker_id,
        "severity": severity,
        "message": message,
        "resolved": False,
    }
    if existing:
        existing.update(value)
    else:
        blockers.append(value)
    state["status"] = "blocked"
    state["revision"] += 1
    _write_yaml_atomic(state_path, state)
    _publish_cloud_context(project_id, run_id)
    return {"ok": True, "blocker": value, "revision": state["revision"]}


@mcp.tool()
def resolve_blocker(project_id: str, run_id: str, blocker_id: str, resolution: str) -> dict[str, Any]:
    """Resolve a blocker with an explicit reason; never delete its history."""
    state_path, state = _state(project_id, run_id)
    blocker = next((item for item in state["blockers"] if item["id"] == blocker_id), None)
    if not blocker:
        raise KeyError(f"Unknown blocker: {blocker_id}")
    blocker["resolved"] = True
    blocker["resolution"] = resolution
    blocker["resolvedAt"] = _iso()
    if not any(not item["resolved"] for item in state["blockers"]):
        state["status"] = "assembling"
    state["revision"] += 1
    _write_yaml_atomic(state_path, state)
    _publish_cloud_context(project_id, run_id)
    return {"ok": True, "blocker": blocker, "revision": state["revision"]}


@mcp.tool()
def record_confirmation(
    project_id: str,
    run_id: str,
    confirmation: str,
    human_statement: str,
) -> dict[str, Any]:
    """Record an explicit human confirmation required by the active step."""
    statement = human_statement.strip()
    if not statement:
        raise ValueError("human_statement must preserve the user's explicit confirmation")
    state_path, state = _state(project_id, run_id)
    step_value = _step(project_id, state["currentStep"])
    required = set(step_value.get("safety", {}).get("requiredConfirmations", []))
    if confirmation not in required:
        raise ValueError(
            f"Confirmation is not required by active step {state['currentStep']}: {confirmation}"
        )
    already_recorded = confirmation in state["confirmations"]
    record = {
        "schemaVersion": 1,
        "createdAt": _iso(),
        "step": state["currentStep"],
        "confirmation": confirmation,
        "humanStatement": statement,
        "alreadyRecorded": already_recorded,
    }
    _append_jsonl(_run_dir(project_id, run_id) / "confirmations.jsonl", record)
    if not already_recorded:
        state["confirmations"].append(confirmation)
        state["revision"] += 1
        _write_yaml_atomic(state_path, state)
    _publish_cloud_context(project_id, run_id)
    return {
        "ok": True,
        "confirmation": confirmation,
        "alreadyRecorded": already_recorded,
        "revision": state["revision"],
    }


@mcp.tool()
def transition_step(
    project_id: str,
    run_id: str,
    expected_revision: int,
    evidence_ids: list[str],
    decision: str,
) -> dict[str, Any]:
    """Advance the active step only after evidence, blocker and confirmation gates pass."""
    state_path, state = _state(project_id, run_id)
    if state["revision"] != int(expected_revision):
        raise ValueError(
            f"State revision changed: expected {expected_revision}, actual {state['revision']}"
        )
    critical = [
        item for item in state["blockers"] if item["severity"] == "critical" and not item["resolved"]
    ]
    if critical:
        raise ValueError(f"Critical blockers remain: {[item['id'] for item in critical]}")
    unknown_evidence = [item for item in evidence_ids if item not in state["evidence"]]
    if unknown_evidence:
        raise ValueError(f"Evidence is not registered: {unknown_evidence}")

    current = _step(project_id, state["currentStep"])
    if current.get("requiredEvidence") and not evidence_ids:
        raise ValueError("The active step requires evidence")
    required_confirmations = set(current.get("safety", {}).get("requiredConfirmations", []))
    missing_confirmations = required_confirmations.difference(state["confirmations"])
    if missing_confirmations:
        raise ValueError(f"Required confirmations are missing: {sorted(missing_confirmations)}")
    if decision != "pass":
        raise ValueError("A step transition requires decision='pass'")
    observations = _read_jsonl(_run_dir(project_id, run_id) / "observations.jsonl")
    matching_observations = [
        item
        for item in observations
        if item.get("step") == state["currentStep"]
        and item.get("decision") == "pass"
        and item.get("evidenceId") in evidence_ids
    ]
    if not matching_observations:
        raise ValueError(
            "The active step requires a recorded pass observation tied to selected evidence"
        )

    completed = state["currentStep"]
    if completed not in state["completedSteps"]:
        state["completedSteps"].append(completed)
    next_step = current.get("nextStep")
    if next_step is None:
        state["status"] = "complete"
    else:
        _step(project_id, next_step)
        state["currentStep"] = next_step
        state["status"] = "assembling"
    state["confirmations"] = []
    state["revision"] += 1
    _write_yaml_atomic(state_path, state)
    _publish_cloud_context(project_id, run_id)
    return {
        "ok": True,
        "completedStep": completed,
        "nextStep": next_step,
        "status": state["status"],
        "revision": state["revision"],
    }


@mcp.tool()
def check_power_on(project_id: str, run_id: str) -> dict[str, Any]:
    """Evaluate every machine-checkable first-power gate without energizing hardware."""
    project_value = _project(project_id)
    plan_value = _plan(project_id)
    _, state = _state(project_id, run_id)
    step_value = _step(project_id, state["currentStep"])
    safety = step_value.get("safety", {})
    critical = [
        item["id"]
        for item in state["blockers"]
        if item["severity"] == "critical" and not item["resolved"]
    ]
    required = set(safety.get("requiredConfirmations", []))
    missing = sorted(required.difference(state["confirmations"]))
    gates = [
        {
            "id": "project-approved",
            "status": "pass"
            if project_value.get("status") in {"approved", "ready-for-run"}
            else "fail",
        },
        {
            "id": "plan-approved",
            "status": "pass" if plan_value.get("status") == "approved" else "fail",
        },
        {
            "id": "step-permits-power",
            "status": "pass" if safety.get("powerOnAllowed") is True else "fail",
        },
        {
            "id": "no-critical-blockers",
            "status": "pass" if not critical else "fail",
            "details": critical,
        },
        {
            "id": "required-confirmations",
            "status": "pass" if not missing else "missing",
            "details": missing,
        },
    ]
    return {
        "ok": True,
        "allowed": all(item["status"] == "pass" for item in gates),
        "gates": gates,
        "humanFinalConfirmationRequired": True,
    }


@mcp.tool()
def prepare_cloud_review(
    project_id: str,
    run_id: str,
    question: str,
    local_conclusion: str,
    evidence_ids: list[str],
) -> dict[str, Any]:
    """Write a focused review request without mutating the assembly state."""
    run_path = _run_dir(project_id, run_id)
    _, state = _state(project_id, run_id)
    _require_cloud_review(state)
    step_value = _step(project_id, state["currentStep"])
    all_evidence = _read_jsonl(run_path / "evidence" / "index.jsonl")
    selected = [item for item in all_evidence if item["id"] in set(evidence_ids)]
    unknown = sorted(set(evidence_ids).difference(item["id"] for item in selected))
    if unknown:
        raise ValueError(f"Unknown evidence IDs: {unknown}")
    review_id = f"R{_utc_now().strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"
    packet = {
        "schemaVersion": 1,
        "id": review_id,
        "createdAt": _iso(),
        "project": project_id,
        "run": run_id,
        "stateRevision": state["revision"],
        "planVersion": state["planVersion"],
        "step": step_value,
        "relevantWiring": _wiring_slice(project_id, step_value.get("relevantWiring", [])),
        "evidence": selected,
        "evidenceIds": evidence_ids,
        "recentTimeline": get_timeline(project_id, run_id, 8)["items"],
        "question": question,
        "localConclusion": local_conclusion,
        "reviewerBoundary": "advisory-only-no-state-mutation",
    }
    destination = run_path / "reviews" / "cloud" / "requests" / f"{review_id}.json"
    _write_json_atomic(destination, packet)
    _publish_cloud_context(project_id, run_id)
    return {"ok": True, "reviewId": review_id, "path": str(destination), "packet": packet}


@mcp.tool()
def record_cloud_review(
    project_id: str,
    run_id: str,
    review: dict[str, Any],
) -> dict[str, Any]:
    """Store an advisory cloud review; this tool cannot change run state."""
    _, state = _state(project_id, run_id)
    _require_cloud_review(state)
    errors = _validate(review, "cloud-review.schema.json")
    if errors:
        raise ValueError(f"Cloud review is invalid: {errors}")
    if review.get("project") != project_id or review.get("run") != run_id:
        raise ValueError("Cloud review targets a different project or run")
    destination = (
        _run_dir(project_id, run_id)
        / "reviews"
        / "cloud"
        / "responses"
        / f"{review['id']}.json"
    )
    if destination.exists():
        raise FileExistsError(f"Cloud review already exists: {review['id']}")
    _write_json_atomic(destination, review)
    _publish_cloud_context(project_id, run_id)
    return {
        "ok": True,
        "path": str(destination),
        "stateChanged": False,
        "stale": review["stateRevision"] != state["revision"]
        or review["planVersion"] != state["planVersion"],
    }


@mcp.tool()
def ingest_cloud_reviews(project_id: str, run_id: str) -> dict[str, Any]:
    """Validate cloud reviews uploaded to the advisory inbox and archive them."""
    run_path = _run_dir(project_id, run_id)
    _, state = _state(project_id, run_id)
    _require_cloud_review(state)
    inbox = run_path / "reviews" / "cloud" / "inbox"
    responses = run_path / "reviews" / "cloud" / "responses"
    inbox.mkdir(parents=True, exist_ok=True)
    responses.mkdir(parents=True, exist_ok=True)
    imported: list[dict[str, Any]] = []
    for source in sorted(inbox.glob("*.json")):
        review = _load_json(source)
        errors = _validate(review, "cloud-review.schema.json")
        if errors:
            raise ValueError(f"Cloud review is invalid ({source.name}): {errors}")
        if review.get("project") != project_id or review.get("run") != run_id:
            raise ValueError(f"Cloud review targets a different project or run: {source.name}")
        destination = responses / f"{review['id']}.json"
        if destination.exists():
            raise FileExistsError(f"Cloud review already exists: {review['id']}")
        os.replace(source, destination)
        imported.append(
            {
                "id": review["id"],
                "step": review["step"],
                "confidence": review["confidence"],
                "path": str(destination),
                "stale": review["stateRevision"] != state["revision"]
                or review["planVersion"] != state["planVersion"],
            }
        )
    if imported:
        _publish_cloud_context(project_id, run_id)
    return {"ok": True, "imported": imported, "stateChanged": False}


@mcp.tool()
def publish_cloud_context(project_id: str, run_id: str) -> dict[str, Any]:
    """Rebuild the read-only cloud snapshot and sync manifest for one run."""
    return {
        "ok": True,
        "manifest": _publish_cloud_context(project_id, run_id),
        "stateChanged": False,
    }


if __name__ == "__main__":
    mcp.run()
