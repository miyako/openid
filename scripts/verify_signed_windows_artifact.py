#!/usr/bin/env python3
"""Verify the exact central Windows signing artifact before assembly or release.

The published Windows executable is the reviewed upstream v0.2.0 bytes
AuthentICODE-signed by the owner's central signing service. This module
fail-closes unless the central artifact proves, for the exact run, that the
signed bytes were produced from the exact pinned upstream bytes by the pinned
central policy with the reviewed publisher identity and timestamp.

`verify_evidence_bytes` is the static core reused when only the deployed bytes
plus evidence are available (component resource, published bundle); the full
workflow verification additionally binds the current run, artifact metadata and
the unsigned upload-artifact digest.
"""

import hashlib
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

REPOSITORY = "miyako/openid"
REPOSITORY_ID = "1454174084"
OWNER_ID = "1725068"
CALLER_WORKFLOWS = (
    "miyako/openid/.github/workflows/publish.yml@refs/heads/main",
    "miyako/openid/.github/workflows/windows-signing.yml@refs/heads/main",
)
CALLER_WORKFLOW_PATHS = (
    ".github/workflows/publish.yml",
    ".github/workflows/windows-signing.yml",
)
CENTRAL_WORKFLOW = (
    "miyako/4d-windows-signing/.github/workflows/sign-windows.yml"
    "@64b109de5473650452815bffe045dc2006abfaf4"
)
CENTRAL_POLICY = "miyako/4d-windows-signing@refs/heads/main"
PUBLISHER_SUBJECT = (
    "CN=株式会社フォーディー・ジャパン, O=株式会社フォーディー・ジャパン, "
    "L=渋谷区, S=Tokyo-to, C=JP"
)
PROFILE_EKU = "1.3.6.1.4.1.311.97.463203905.194164305.189419576.777365369"
SIGNER_ROOT_SHA256 = "5367f20c7ade0e2bca790915056d086b720c33c1fa2a2661acf787e3292e1270"
TIMESTAMP_ROOT_SHA256 = SIGNER_ROOT_SHA256
EXECUTABLE = "oidc-cli.exe"


def _fail(message):
    raise ValueError(message)


def normalize_digest(value):
    match = re.fullmatch(r"(?:sha256:)?([0-9a-fA-F]{64})", str(value or ""))
    if match is None:
        _fail("SHA-256 digest is missing or malformed")
    return match.group(1).lower()


def _get_json(api_url, token, endpoint):
    request = urllib.request.Request(
        api_url.rstrip("/") + endpoint,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def _pinned_upstream_sha256(root):
    from external_cli import load_pin

    return load_pin(root)["assets"]["windows-x64"]["binary_sha256"]


def _is_pe(data):
    if len(data) < 64 or data[:2] != b"MZ":
        return False
    offset = int.from_bytes(data[0x3C:0x40], "little")
    if offset + 26 > len(data) or data[offset:offset + 4] != b"PE\0\0":
        return False
    machine = int.from_bytes(data[offset + 4:offset + 6], "little")
    optional_magic = int.from_bytes(data[offset + 24:offset + 26], "little")
    return machine == 0x8664 and optional_magic == 0x20B


def verify_evidence_bytes(evidence, signed_bytes, *, pinned_upstream_sha256):
    """Bind deployed bytes to static central evidence without run metadata."""
    if not isinstance(evidence, dict) or not isinstance(evidence.get("source"), dict):
        _fail("Central evidence source metadata is malformed")
    source = evidence["source"]
    if (
        evidence.get("schema_version") != 1
        or source.get("repository") != REPOSITORY
        or str(source.get("repository_id")) != REPOSITORY_ID
        or str(source.get("owner_id")) != OWNER_ID
        or source.get("workflow_ref") not in CALLER_WORKFLOWS
        or source.get("service_workflow_ref") != CENTRAL_WORKFLOW
        or source.get("ref") != "refs/heads/main"
        or source.get("event") != "workflow_dispatch"
        or source.get("policy_ref") != CENTRAL_POLICY
        or not re.fullmatch(r"[0-9a-f]{40}", str(source.get("policy_sha", "")))
    ):
        _fail("Central evidence does not bind the approved caller, ref, event or policy")
    files = evidence.get("files")
    if not isinstance(files, list) or len(files) != 1:
        _fail("Central evidence does not contain exactly one approved PE file")
    item = files[0]
    if not isinstance(item, dict) or not isinstance(item.get("signature"), dict):
        _fail("Central PE signature evidence is malformed")
    if item.get("path") != EXECUTABLE:
        _fail("Central evidence names an unexpected executable")

    signed_hash = hashlib.sha256(signed_bytes).hexdigest()
    signature = item["signature"]
    if (
        not _is_pe(signed_bytes)
        or normalize_digest(item.get("signed_sha256")) != signed_hash
        or normalize_digest(item.get("original_sha256")) != pinned_upstream_sha256
        or pinned_upstream_sha256 == signed_hash
        or signature.get("valid") is not True
        or signature.get("timestamped") is not True
        or signature.get("subject") != PUBLISHER_SUBJECT
        or signature.get("profile_eku") != PROFILE_EKU
        or str(signature.get("signer_root_sha256", "")).lower() != SIGNER_ROOT_SHA256
        or str(signature.get("timestamp_root_sha256", "")).lower() != TIMESTAMP_ROOT_SHA256
    ):
        _fail("Signed executable bytes or central Authenticode evidence failed verification")
    return item


def _verify_run(run, expected):
    if not isinstance(run, dict) or not isinstance(run.get("repository"), dict):
        _fail("GitHub run metadata is malformed")
    if (
        str(run.get("id")) != expected["run_id"]
        or run.get("run_attempt") != int(expected["run_attempt"])
        or run.get("event") != "workflow_dispatch"
        or run.get("path") not in CALLER_WORKFLOW_PATHS
        or run.get("head_branch") != "main"
        or run.get("head_sha") != expected["head_sha"]
        or str((run.get("repository") or {}).get("id")) != REPOSITORY_ID
    ):
        _fail("Current run is not an approved manual main Windows signing run")


def _verify_artifact_metadata(artifact, expected):
    """Return the run attempt the signed artifact was uploaded in.

    A "re-run failed jobs" attempt reuses the signing outputs of the earlier
    attempt that uploaded the artifact, so the artifact attempt may be lower
    than the current GITHUB_RUN_ATTEMPT. The attempt number carries no trust:
    the run id, head SHA, repository and digest bindings below keep the
    artifact pinned to this exact run, so any earlier attempt of this run is
    accepted and later ones are rejected.
    """
    if not isinstance(artifact, dict) or not isinstance(
        artifact.get("workflow_run"), dict
    ):
        _fail("Signed artifact metadata is malformed")
    name_match = re.fullmatch(
        rf"windows-signed-{re.escape(str(expected['run_id']))}-([0-9]+)",
        str(artifact.get("name") or ""),
    )
    workflow_run = artifact.get("workflow_run") or {}
    if (
        name_match is None
        or int(name_match.group(1)) > int(expected["run_attempt"])
        or str(artifact.get("id")) != expected["artifact_id"]
        or artifact.get("expired")
        or normalize_digest(artifact.get("digest"))
        != normalize_digest(expected["artifact_digest"])
        or str(workflow_run.get("id")) != expected["run_id"]
        or workflow_run.get("head_sha") != expected["head_sha"]
        or str(workflow_run.get("repository_id")) != REPOSITORY_ID
    ):
        _fail("Signed artifact metadata does not match this run and reusable-workflow output")
    return name_match.group(1)


def _verify_artifact_files(root, expected, *, pinned_upstream_sha256, artifact_attempt):
    root = Path(root)
    if not root.is_dir():
        _fail("Signed artifact download directory is missing")
    if any(path.is_symlink() for path in root.rglob("*")):
        _fail("Signed artifact contains a symbolic link")
    actual = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
    if actual != {
        "evidence.json",
        "original/" + EXECUTABLE,
        "signed/" + EXECUTABLE,
    }:
        _fail(f"Signed artifact has an unexpected file layout: {sorted(actual)}")

    evidence = json.loads((root / "evidence.json").read_text(encoding="utf-8"))
    source = evidence.get("source") if isinstance(evidence, dict) else None
    if (
        not isinstance(source, dict)
        or source.get("commit") != expected["head_sha"]
        or str(source.get("run_id")) != expected["run_id"]
        or str(source.get("run_attempt")) != str(artifact_attempt)
        or str(source.get("artifact_id")) != expected["unsigned_artifact_id"]
        or normalize_digest(source.get("artifact_sha256"))
        != normalize_digest(expected["unsigned_artifact_digest"])
    ):
        _fail("Central evidence does not bind this run or the unsigned artifact")

    original = (root / "original" / EXECUTABLE).read_bytes()
    original_hash = hashlib.sha256(original).hexdigest()
    if not _is_pe(original) or original_hash != pinned_upstream_sha256:
        _fail("Original executable bytes differ from the reviewed pinned upstream release")
    signed = (root / "signed" / EXECUTABLE).read_bytes()
    verify_evidence_bytes(
        evidence, signed, pinned_upstream_sha256=pinned_upstream_sha256
    )
    return evidence


def main():
    try:
        expected = {
            "run_id": os.environ["GITHUB_RUN_ID"],
            "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
            "head_sha": os.environ["GITHUB_SHA"],
            "artifact_id": os.environ["SIGNED_ARTIFACT_ID"],
            "artifact_digest": os.environ["SIGNED_ARTIFACT_DIGEST"],
            "unsigned_artifact_id": os.environ["UNSIGNED_ARTIFACT_ID"],
            "unsigned_artifact_digest": os.environ["UNSIGNED_ARTIFACT_DIGEST"],
        }
        caller_ref = os.environ.get("GITHUB_WORKFLOW_REF")
        if os.environ.get("GITHUB_REPOSITORY") != REPOSITORY:
            _fail("Workflow is running in an unexpected repository")
        if caller_ref not in CALLER_WORKFLOWS:
            _fail("Workflow is not running from an allowlisted main workflow")
        token = os.environ["GH_TOKEN"]
        api_url = os.environ["GITHUB_API_URL"]
        run = _get_json(
            api_url,
            token,
            f"/repos/{REPOSITORY}/actions/runs/{expected['run_id']}",
        )
        _verify_run(run, expected)
        artifact = _get_json(
            api_url,
            token,
            f"/repos/{REPOSITORY}/actions/artifacts/{expected['artifact_id']}",
        )
        artifact_attempt = _verify_artifact_metadata(artifact, expected)
        evidence = _verify_artifact_files(
            sys.argv[1],
            expected,
            pinned_upstream_sha256=_pinned_upstream_sha256(
                Path(__file__).resolve().parents[1]
            ),
            artifact_attempt=artifact_attempt,
        )
        item = evidence["files"][0]
        print(
            "Verified signed Windows executable:",
            f"original_sha256={item['original_sha256']}",
            f"signed_sha256={item['signed_sha256']}",
            f"publisher={item['signature']['subject']}",
            f"policy={evidence['source']['policy_sha']}",
        )
    except (KeyError, IndexError, OSError, ValueError, json.JSONDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
