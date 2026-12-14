"""Central Windows Authenticode deployment tier binds deployed bytes to the pin."""
import hashlib
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT / "tests"), str(ROOT / "scripts")):
    if entry not in sys.path:
        sys.path.insert(0, entry)
import test_delivery
import verify_signed_windows_artifact as signing


def deployment_evidence(signed_bytes, original_sha256, *, source_overrides=None,
                        file_overrides=None, signature_overrides=None):
    """Build central-service evidence binding signed bytes to pinned originals."""
    source = {
        "repository": signing.REPOSITORY,
        "repository_id": signing.REPOSITORY_ID,
        "owner_id": signing.OWNER_ID,
        "workflow_ref": signing.CALLER_WORKFLOWS[0],
        "service_workflow_ref": signing.CENTRAL_WORKFLOW,
        "ref": "refs/heads/main",
        "event": "workflow_dispatch",
        "commit": "b" * 40,
        "run_id": "123",
        "run_attempt": 1,
        "artifact_id": "789",
        "artifact_sha256": hashlib.sha256(b"unsigned-upload").hexdigest(),
        "policy_ref": signing.CENTRAL_POLICY,
        "policy_sha": "a" * 40,
    }
    source.update(source_overrides or {})
    signature = {
        "valid": True, "timestamped": True, "subject": signing.PUBLISHER_SUBJECT,
        "profile_eku": signing.PROFILE_EKU,
        "signer_root_sha256": signing.SIGNER_ROOT_SHA256,
        "timestamp_root_sha256": signing.TIMESTAMP_ROOT_SHA256,
    }
    signature.update(signature_overrides or {})
    item = {
        "path": signing.EXECUTABLE,
        "original_sha256": original_sha256,
        "signed_sha256": hashlib.sha256(signed_bytes).hexdigest(),
        "signature": signature,
    }
    item.update(file_overrides or {})
    return {"schema_version": 1, "source": source, "files": [item]}


def signed_fixture_bytes(original):
    """Synthetic PE the central service would emit from the pinned original."""
    return original + b"centrally-signed"


class SignedWindowsTests(unittest.TestCase):
    def setUp(self):
        self.original = test_delivery.synthetic_pe()
        self.pinned = hashlib.sha256(self.original).hexdigest()
        self.signed = signed_fixture_bytes(self.original)

    def verify(self, evidence, signed_bytes=None, *, pinned=None):
        return signing.verify_evidence_bytes(
            evidence, self.signed if signed_bytes is None else signed_bytes,
            pinned_upstream_sha256=self.pinned if pinned is None else pinned)

    def test_valid_evidence_binds_deployed_bytes_to_the_pinned_original(self):
        item = self.verify(deployment_evidence(self.signed, self.pinned))
        self.assertEqual(item["signed_sha256"], hashlib.sha256(self.signed).hexdigest())
        self.assertEqual(item["original_sha256"], self.pinned)

    def test_deployed_bytes_are_bound_exactly(self):
        evidence = deployment_evidence(self.signed, self.pinned)
        for tampered in (b"resigned", self.signed[:-1], self.signed + b"\x00"):
            with self.subTest(tamper=tampered[:12]), self.assertRaises(ValueError):
                self.verify(evidence, tampered)
        with self.subTest("signed-equals-pinned"), self.assertRaises(ValueError):
            self.verify(deployment_evidence(self.original, self.pinned), self.original)

    def test_original_binding_must_equal_the_pinned_upstream_digest(self):
        evidence = deployment_evidence(self.signed, self.pinned)
        for original in ("0" * 64, hashlib.sha256(b"other").hexdigest()):
            with self.subTest(original=original[:16]), self.assertRaises(ValueError):
                self.verify(deployment_evidence(self.signed, original))
        with self.subTest("malformed"), self.assertRaises(ValueError):
            self.verify(deployment_evidence(self.signed, "not-a-digest"))

    def test_signature_and_source_fields_are_fail_closed(self):
        evidence = deployment_evidence(self.signed, self.pinned)
        for field, value in (("valid", False), ("timestamped", False),
                             ("subject", "CN=Attacker"), ("profile_eku", "1.2.3"),
                             ("signer_root_sha256", "0" * 64),
                             ("timestamp_root_sha256", "0" * 64)):
            with self.subTest(signature=field), self.assertRaises(ValueError):
                self.verify(deployment_evidence(
                    self.signed, self.pinned, signature_overrides={field: value}))
        for field, value in (
                ("repository", "miyako/other"), ("repository_id", "999"), ("owner_id", "999"),
                ("workflow_ref", "miyako/openid/.github/workflows/other.yml@refs/heads/main"),
                ("service_workflow_ref", "miyako/4d-windows-signing/.github/workflows/sign-windows.yml@main"),
                ("ref", "refs/heads/feature"), ("event", "push"),
                ("policy_ref", "miyako/other@refs/heads/main"), ("policy_sha", "short")):
            with self.subTest(source=field), self.assertRaises(ValueError):
                self.verify(deployment_evidence(
                    self.signed, self.pinned, source_overrides={field: value}))
        for mutation in ({"schema_version": 2}, {"files": []}, {"files": [evidence["files"][0]] * 2},
                         {"source": {}}, {"files": [dict(evidence["files"][0], path="other.exe")]}):
            with self.subTest(mutation=str(mutation)[:40]), self.assertRaises(ValueError):
                self.verify({**evidence, **mutation})

    def test_pe_recognition_stays_x64_pe32_plus_only(self):
        self.assertTrue(signing._is_pe(self.original))
        self.assertTrue(signing._is_pe(self.signed))
        for data in (b"", b"MZ", self.original[:64], b"PK\x03\x04" + self.original):
            with self.subTest(length=len(data)):
                self.assertFalse(signing._is_pe(data))
        corrupted = bytearray(self.original)
        struct.pack_into("<I", corrupted, 0x3C, 200)
        self.assertFalse(signing._is_pe(bytes(corrupted)))

    def artifact(self, expected_overrides=None, *, evidence_overrides=None):
        scratch = tempfile.TemporaryDirectory(prefix=".signing-test-", dir=ROOT)
        self.addCleanup(scratch.cleanup)
        base = Path(scratch.name) / "signed-artifact"
        (base / "original").mkdir(parents=True)
        (base / "signed").mkdir(parents=True)
        evidence = deployment_evidence(self.signed, self.pinned)
        evidence["source"].update(evidence_overrides or {})
        (base / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
        (base / "original" / signing.EXECUTABLE).write_bytes(self.original)
        (base / "signed" / signing.EXECUTABLE).write_bytes(self.signed)
        expected = {
            "run_id": "123", "run_attempt": "1", "head_sha": "b" * 40,
            "artifact_id": "456", "artifact_digest": "0" * 64,
            "unsigned_artifact_id": "789",
            "unsigned_artifact_digest": hashlib.sha256(b"unsigned-upload").hexdigest(),
        }
        expected.update(expected_overrides or {})
        return base, expected

    def test_artifact_layout_and_full_run_binding(self):
        base, expected = self.artifact()
        evidence = signing._verify_artifact_files(
            base, expected, pinned_upstream_sha256=self.pinned, artifact_attempt="1")
        self.assertEqual(evidence["source"]["commit"], "b" * 40)
        self.assertEqual(evidence["source"]["artifact_sha256"],
                         expected["unsigned_artifact_digest"])

    def test_evidence_attempt_binds_to_the_artifact_upload_attempt(self):
        base, expected = self.artifact()
        evidence = signing._verify_artifact_files(
            base, expected, pinned_upstream_sha256=self.pinned, artifact_attempt="1")
        self.assertEqual(evidence["source"]["run_attempt"], 1)
        for artifact_attempt in ("2", "3", "b", "", None):
            with self.subTest(artifact_attempt=artifact_attempt), \
                    self.assertRaises(ValueError):
                signing._verify_artifact_files(
                    base, expected, pinned_upstream_sha256=self.pinned,
                    artifact_attempt=artifact_attempt)

    def test_artifact_metadata_accepts_earlier_attempts_of_the_same_run(self):
        def metadata(name):
            return {
                "id": "456", "name": name, "expired": False, "digest": "0" * 64,
                "workflow_run": {"id": "123", "head_sha": "b" * 40,
                                 "repository_id": signing.REPOSITORY_ID},
            }

        self.assertEqual(signing._verify_artifact_metadata(
            metadata("windows-signed-123-2"),
            {"run_id": "123", "run_attempt": "3", "head_sha": "b" * 40,
             "artifact_id": "456", "artifact_digest": "0" * 64}), "2")
        for name in ("windows-signed-123-4", "windows-signed-999-2",
                     "windows-signed-123", "windows-unsigned-123-2", "other"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                signing._verify_artifact_metadata(
                    metadata(name),
                    {"run_id": "123", "run_attempt": "3", "head_sha": "b" * 40,
                     "artifact_id": "456", "artifact_digest": "0" * 64})

    def test_artifact_rejects_unbound_runs_and_tampered_layouts(self):
        for field, value in (("run_id", "999"), ("head_sha", "c" * 40),
                             ("unsigned_artifact_id", "999"),
                             ("unsigned_artifact_digest", hashlib.sha256(b"other").hexdigest())):
            base, expected = self.artifact({field: value})
            with self.subTest(binding=field), self.assertRaises(ValueError):
                signing._verify_artifact_files(
                    base, expected, pinned_upstream_sha256=self.pinned, artifact_attempt="1")
        base, expected = self.artifact()
        (base / "signed" / signing.EXECUTABLE).write_bytes(b"tampered")
        with self.subTest("signed-bytes"), self.assertRaises(ValueError):
            signing._verify_artifact_files(
                base, expected, pinned_upstream_sha256=self.pinned, artifact_attempt="1")
        (base / "signed" / signing.EXECUTABLE).write_bytes(self.signed)
        (base / "extra.txt").write_text("unexpected", encoding="utf-8")
        with self.subTest("layout"), self.assertRaises(ValueError):
            signing._verify_artifact_files(
                base, expected, pinned_upstream_sha256=self.pinned, artifact_attempt="1")
        (base / "extra.txt").unlink()
        (base / "original" / signing.EXECUTABLE).write_bytes(self.signed)
        with self.subTest("original-must-be-pinned"), self.assertRaises(ValueError):
            signing._verify_artifact_files(
                base, expected, pinned_upstream_sha256=self.pinned, artifact_attempt="1")

    def test_missing_environment_fails_closed(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(signing.main(), 1)


if __name__ == "__main__":
    unittest.main()
