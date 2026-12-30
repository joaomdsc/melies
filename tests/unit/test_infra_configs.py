"""Static verification of Terraform IaC, Dockerfile, CI workflows, and zero hardcoded secrets."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TF_DIR = REPO_ROOT / "infra" / "terraform"


def test_terraform_modules_exist_and_follow_least_privilege_secret_manager_design() -> None:
    expected_tf = {
        "providers.tf",
        "main.tf",
        "variables.tf",
        "apis.tf",
        "artifact_registry.tf",
        "firestore.tf",
        "secrets.tf",
        "iam.tf",
        "cloud_run.tf",
        "outputs.tf",
    }
    present_tf = {p.name for p in TF_DIR.glob("*.tf")}
    assert expected_tf.issubset(present_tf)

    # Cloud Run defaults to private IAM auth & injects keys from Secret Manager
    variables_hcl = (TF_DIR / "variables.tf").read_text(encoding="utf-8")
    assert 'variable "allow_unauthenticated"' in variables_hcl
    assert "default     = false" in variables_hcl

    cloud_run_hcl = (TF_DIR / "cloud_run.tf").read_text(encoding="utf-8")
    assert "secret_key_ref" in cloud_run_hcl
    assert "melies-gemini-api-key" in cloud_run_hcl
    assert "melies-tmdb-api-key" in cloud_run_hcl
    assert "melies-google-maps-api-key" in cloud_run_hcl
    assert "/healthz" in cloud_run_hcl
    assert "/readyz" in cloud_run_hcl

    iam_hcl = (TF_DIR / "iam.tf").read_text(encoding="utf-8")
    assert "roles/secretmanager.secretAccessor" in iam_hcl
    assert "roles/datastore.user" in iam_hcl
    assert "roles/cloudtrace.agent" in iam_hcl

    # Balanced braces sanity check across all .tf files
    for tf_file in TF_DIR.glob("*.tf"):
        text = tf_file.read_text(encoding="utf-8")
        assert text.count("{") == text.count("}"), f"Unbalanced braces in {tf_file.name}"


def test_dockerfile_and_github_workflows_are_valid() -> None:
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "USER melies" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "uvicorn melies.api.app:create_app" in dockerfile

    ci_cfg = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    assert "quality-and-tests" in ci_cfg["jobs"]
    assert "terraform-validate" in ci_cfg["jobs"]
    assert "docker-build" in ci_cfg["jobs"]

    live_eval_cfg = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "eval-live.yml").read_text("utf-8")
    )
    assert "live-adk-eval" in live_eval_cfg["jobs"]

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for required_doc in ("adk web", "adk eval", "adk deploy cloud_run", "terraform apply"):
        assert required_doc in readme, f"README.md missing documentation for '{required_doc}'"


def test_no_hardcoded_api_keys_anywhere_in_source_or_infra() -> None:
    google_key_re = re.compile(r"AIza[0-9A-Za-z_-]{20,}")
    sk_key_re = re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")

    scan_roots = [REPO_ROOT / "src", REPO_ROOT / "infra", REPO_ROOT / ".github"]
    for root in scan_roots:
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix in {".pyc", ".png"}:
                continue
            content = path.read_text(encoding="utf-8", errors="ignore")
            assert not google_key_re.search(content), f"Possible hardcoded Google key in {path}"
            assert not sk_key_re.search(content), f"Possible hardcoded sk- key in {path}"
