from __future__ import annotations

import importlib.util
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

import yaml
from PIL import Image


SERVER_PATH = Path(__file__).with_name("workbench_mcp_server.py")
SPEC = importlib.util.spec_from_file_location("workbench_mcp_server", SERVER_PATH)
assert SPEC and SPEC.loader
SERVER = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = SERVER
SPEC.loader.exec_module(SERVER)


class WorkBenchContextTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        source = Path(__file__).resolve().parents[2]
        shutil.copytree(source / "contracts", self.root / "contracts")
        shutil.copytree(
            source / "execution-profiles",
            self.root / "execution-profiles",
        )
        shutil.copytree(source / "templates" / "assembly-project", self.root / "projects" / "test-project")

        project_path = self.root / "projects" / "test-project" / "project.yaml"
        project = yaml.safe_load(project_path.read_text(encoding="utf-8"))
        project.update(
            {
                "id": "test-project",
                "title": "Test Project",
                "status": "approved",
                "goal": "Verify the deterministic workbench context lifecycle.",
                "board": "arduino-uno",
                "openQuestions": [],
            }
        )
        project_path.write_text(yaml.safe_dump(project, sort_keys=False), encoding="utf-8")

        manifest_path = self.root / "projects" / "test-project" / "plan" / "manifest.yaml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        manifest["project"] = "test-project"
        manifest["status"] = "approved"
        manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
        for filename in ["bom.yaml", "wiring.yaml", "safety.yaml", "acceptance.yaml"]:
            definition_path = self.root / "projects" / "test-project" / filename
            definition = yaml.safe_load(definition_path.read_text(encoding="utf-8"))
            definition["project"] = "test-project"
            definition["status"] = "approved"
            definition_path.write_text(
                yaml.safe_dump(definition, sort_keys=False),
                encoding="utf-8",
            )
        os.environ["SMART_WORKBENCH_ROOT"] = str(self.root)

    def tearDown(self) -> None:
        os.environ.pop("SMART_WORKBENCH_ROOT", None)
        self.temporary.cleanup()

    def test_run_evidence_observation_and_transition(self) -> None:
        validation = SERVER.validate_project("test-project")
        self.assertTrue(validation["ok"], validation)
        created = SERVER.create_run("test-project", "run-01")
        self.assertTrue(created["ok"])
        self.assertEqual(created["state"]["execution"]["id"], "hybrid")
        run_path = self.root / "projects" / "test-project" / "runs" / "run-01"
        self.assertTrue((run_path / "CLOUD_CONTEXT.json").is_file())
        self.assertTrue((run_path / "sync-manifest.json").is_file())

        inbox = (
            self.root
            / "projects"
            / "test-project"
            / "runs"
            / "run-01"
            / "evidence"
            / "inbox"
        )
        image = inbox / "photo.jpg"
        Image.new("RGB", (320, 240), color=(50, 100, 150)).save(image)
        old = time.time() - 5
        os.utime(image, (old, old))
        digest = hashlib.sha256(image.read_bytes()).hexdigest()
        metadata = image.with_suffix(".json")
        metadata.write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "id": f"E{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(old))}-{digest[:6]}",
                    "capturedAt": "2026-07-30T18:44:55Z",
                    "source": "fuji-x-m5",
                    "processedSha256": digest,
                }
            ),
            encoding="utf-8",
        )

        ingested = SERVER.ingest_evidence("test-project", "run-01")
        self.assertEqual(len(ingested["imported"]), 1)
        self.assertEqual(ingested["imported"][0]["source"], "fuji-x-m5")
        self.assertEqual(ingested["imported"][0]["capturedAt"], "2026-07-30T18:44:55Z")
        evidence_id = ingested["imported"][0]["id"]
        observed = SERVER.record_observation(
            "test-project",
            "run-01",
            evidence_id,
            ["board visible", "power disconnected"],
            [],
            [],
            "pass",
            "complete the step",
        )
        confirmation = SERVER.record_confirmation(
            "test-project",
            "run-01",
            "user_confirms_power_disconnected",
            "I confirm that the USB cable and external supply are disconnected.",
        )
        self.assertTrue(confirmation["ok"])

        transitioned = SERVER.transition_step(
            "test-project",
            "run-01",
            confirmation["revision"],
            [evidence_id],
            "pass",
        )
        self.assertEqual(transitioned["status"], "complete")
        self.assertIsNone(transitioned["nextStep"])
        context = json.loads((run_path / "CLOUD_CONTEXT.json").read_text(encoding="utf-8"))
        manifest = json.loads((run_path / "sync-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(context["run"]["revision"], transitioned["revision"])
        self.assertEqual(context["run"]["execution"]["id"], "hybrid")
        self.assertEqual(manifest["stateRevision"], transitioned["revision"])
        self.assertEqual(manifest["executionMode"], "hybrid")
        self.assertIn(
            f"evidence/processed/{evidence_id}.jpg",
            [item["path"] for item in manifest["files"]],
        )

    def test_power_gate_refuses_step_that_forbids_power(self) -> None:
        SERVER.create_run("test-project", "run-02")
        result = SERVER.check_power_on("test-project", "run-02")
        self.assertFalse(result["allowed"])
        self.assertIn(
            "step-permits-power",
            [gate["id"] for gate in result["gates"] if gate["status"] != "pass"],
        )

    def test_confirmation_must_be_required_and_explicit(self) -> None:
        SERVER.create_run("test-project", "run-03")
        with self.assertRaises(ValueError):
            SERVER.record_confirmation(
                "test-project",
                "run-03",
                "user_confirms_power_disconnected",
                " ",
            )
        with self.assertRaises(ValueError):
            SERVER.record_confirmation(
                "test-project",
                "run-03",
                "invented_confirmation",
                "I confirm an unrelated condition.",
            )

    def test_cloud_review_ingest_is_advisory_only(self) -> None:
        created = SERVER.create_run("test-project", "run-04")
        initial_revision = created["state"]["revision"]
        inbox = (
            self.root
            / "projects"
            / "test-project"
            / "runs"
            / "run-04"
            / "reviews"
            / "cloud"
            / "inbox"
        )
        review_id = "R20260730T184455Z-a1b2c3"
        review = {
            "schemaVersion": 1,
            "id": review_id,
            "project": "test-project",
            "run": "run-04",
            "stateRevision": initial_revision,
            "planVersion": 1,
            "step": "S001",
            "evidenceIds": [],
            "question": "Is the workspace ready?",
            "recommendation": "Request a closer overview before proceeding.",
            "confidence": "medium",
            "reviewedAt": "2026-07-30T18:44:55Z",
            "requiredFollowup": ["overview photo"],
            "stateMutationAllowed": False,
        }
        (inbox / f"{review_id}.json").write_text(
            json.dumps(review),
            encoding="utf-8",
        )

        imported = SERVER.ingest_cloud_reviews("test-project", "run-04")
        self.assertEqual(imported["imported"][0]["id"], review_id)
        self.assertFalse(imported["stateChanged"])
        self.assertFalse(imported["imported"][0]["stale"])
        state = SERVER.bootstrap("test-project", "run-04")
        self.assertEqual(state["run"]["revision"], initial_revision)

    def test_execution_modes_control_authority_and_cloud_review(self) -> None:
        cloud = SERVER.create_run("test-project", "run-cloud", "cloud")
        local = SERVER.create_run("test-project", "run-local", "local")

        self.assertEqual(cloud["state"]["execution"]["primaryAgent"], "cloud-codex")
        self.assertEqual(cloud["state"]["execution"]["stateOwner"], "operator")
        self.assertEqual(local["state"]["execution"]["primaryAgent"], "local-qwen")
        self.assertEqual(local["state"]["execution"]["internet"], "disabled")

        cloud_bootstrap = SERVER.bootstrap("test-project", "run-cloud")
        local_bootstrap = SERVER.bootstrap("test-project", "run-local")
        self.assertNotIn("prepare_cloud_review", cloud_bootstrap["allowedActions"])
        self.assertNotIn("prepare_cloud_review", local_bootstrap["allowedActions"])

        for run_id in ["run-cloud", "run-local"]:
            with self.assertRaises(PermissionError):
                SERVER.prepare_cloud_review(
                    "test-project",
                    run_id,
                    "Can a cloud reviewer help?",
                    "No local conclusion.",
                    [],
                )

    def test_run_rejects_unknown_execution_mode(self) -> None:
        with self.assertRaises(ValueError):
            SERVER.create_run("test-project", "run-invalid", "automatic")


if __name__ == "__main__":
    unittest.main()
