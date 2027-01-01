#!/usr/bin/env python3
"""Validate the inherited CI/Publish contract without running release operations."""
import argparse
import json
from pathlib import Path, PurePosixPath
import re
import shlex


ROOT = Path(__file__).resolve().parents[1]
CENTRAL_SIGNING_WORKFLOW = (
    "miyako/4d-windows-signing/.github/workflows/sign-windows.yml"
    "@64b109de5473650452815bffe045dc2006abfaf4"
)
SECRETS = {
    "APPLE_DEVELOPER_ID_CERTIFICATE", "APPLE_DEVELOPER_ID_CERTIFICATE_PASSWORD",
    "KEYCHAIN_PASSWORD", "NOTARYTOOL_APPLE_ID", "NOTARYTOOL_TEAM_ID",
    "NOTARYTOOL_PASSWORD", "CODESIGN_APPLE_ID",
}
COMMANDS = {
    "workflow_contract.py": "python scripts/workflow_contract.py",
    "generate_icons.py": "python scripts/generate_icons.py --check",
    "unittest discover": "python -m unittest discover -s tests -v",
    "ci_config.py matrix": "python scripts/ci_config.py matrix",
    "test_cli.py": "python -m unittest discover -s tests -p test_cli.py -v",
    "scripts/build_cli.py": 'python scripts/build_cli.py --target "$CLI_TARGET" --language "$CLI_LANGUAGE"',
    "ci_config.py assemble": "python scripts/ci_config.py assemble",
    "ci_config.py download-tool4d": "python scripts/ci_config.py download-tool4d",
    "bump_info_plist.py": 'python scripts/bump_info_plist.py --mode "$MODE"',
    "bump_release.py apply": 'python scripts/bump_release.py apply --version "$VERSION" --stage',
    "sign_release.py": "python scripts/sign_release.py policy --root .",
    "ci_config.py validate": 'python scripts/ci_config.py validate --release --tag "$RELEASE_TAG"',
    "release_ref.py available": 'python scripts/release_ref.py available --repository "$GITHUB_REPOSITORY" --tag "$RELEASE_TAG"',
    "pip install -r tooling/requirements-workflow.txt": "python -m pip install -r tooling/requirements-workflow.txt",
    "git commit": '''
git add Info.plist || true
if ! git diff --cached --quiet; then
  git config user.name "github-actions[bot]"
  git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
  git commit -m "Release $VERSION"
  git push origin HEAD:refs/heads/main
fi
echo "sha=$(git rev-parse HEAD)" >> "$GITHUB_OUTPUT"
''',
    "scripts/release_assets.py": '''
signing=()
if [ "$APPLE_SIGNING" = "true" ]; then signing+=(--require-apple-signing); fi
python scripts/release_assets.py --repository "$GH_REPO" --tag "$RELEASE_TAG" \\
  --sha "$RELEASE_SHA" "${signing[@]}" --create-tag --publish
''',
}
def shell_tokens(text):
    tokens = shlex.split(text.replace("\\\n", ""), comments=True)
    if tokens and tokens[0] == "python3":
        tokens[0] = "python"
    return tokens


def invocation(step, expected, label):
    require(shell_tokens(step["run"]) == shell_tokens(expected),
            "required executable invocation: " + label)


def require(condition, message):
    if not condition:
        raise ValueError("workflow contract: " + message)


def regular(root, relative):
    path = root / relative
    require(path.is_file() and not any(p.is_symlink() for p in (path, *path.parents)),
            "required regular file: " + str(relative))
    return path


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate configuration key: " + str(key))
        result[key] = value
    return result


def configuration(root):
    value = json.loads(regular(root, "workflow-contract.json").read_text(),
                       object_pairs_hook=unique)
    require(isinstance(value, dict) and set(value) == {"schema", "profile", "version_surfaces"},
            "unsupported configuration fields")
    require(type(value["schema"]) is int and value["schema"] == 1
            and value["profile"] in {"cli-universal-v1", "external-oidc-cli-v1"}, "unsupported workflow profile")
    require(isinstance(value["version_surfaces"], list), "version_surfaces must be an array")
    identities = set()
    for surface in value["version_surfaces"]:
        require(isinstance(surface, dict), "version surface must be an object")
        kind = surface.get("kind")
        fields = ({"kind", "path", "pointer"} if kind == "json-pointer"
                  else {"kind", "path", "prefix", "suffix", "count"})
        require(kind in {"json-pointer", "literal"} and set(surface) == fields,
                "unsupported version surface")
        path = surface["path"]
        require(isinstance(path, str) and path and "\\" not in path and ":" not in path
                and not PurePosixPath(path).is_absolute()
                and all(part not in {"", ".", ".."} for part in path.split("/"))
                and path.split("/")[0] not in {".git", ".github", "build", "dist", ".tools"}
                and path not in {"workflow-contract.json", "release-policy.json"},
                "unsafe version surface path")
        if kind == "json-pointer":
            pointer = surface["pointer"]
            require(isinstance(pointer, str) and pointer.startswith("/")
                    and not re.search(r"~(?![01])", pointer), "invalid version JSON pointer")
            identity = (path, kind, pointer)
        else:
            require(all(isinstance(surface[field], str) and surface[field]
                        for field in ("prefix", "suffix"))
                    and type(surface["count"]) is int and surface["count"] > 0,
                    "literal surface requires delimiters and a positive exact count")
            identity = (path, kind, surface["prefix"], surface["suffix"])
        require(identity not in identities, "duplicate version surface")
        identities.add(identity)
    return value


def yaml_document(path):
    try:
        import yaml
    except ImportError as error:
        raise ValueError("install tooling/requirements-workflow.txt before workflow validation") from error

    class Loader(yaml.SafeLoader):
        pass

    Loader.yaml_implicit_resolvers = {
        key: [(tag, regex) for tag, regex in entries
              if tag != "tag:yaml.org,2002:bool"]
        for key, entries in Loader.yaml_implicit_resolvers.items()
    }
    Loader.add_implicit_resolver("tag:yaml.org,2002:bool",
                                 re.compile(r"^(?:true|false)$"), list("tf"))

    def mapping(loader, node):
        require(not any(key.value == "<<" for key, _ in node.value),
                "YAML merge keys are not supported")
        return unique([(loader.construct_object(key), loader.construct_object(value))
                       for key, value in node.value])

    Loader.add_constructor("tag:yaml.org,2002:map", mapping)
    try:
        value = yaml.load(path.read_text(encoding="utf-8"), Loader=Loader)
    except yaml.YAMLError as error:
        raise ValueError("invalid workflow YAML: " + str(error)) from error
    require(isinstance(value, dict), "workflow YAML must be an object")
    return value


def validate(root=ROOT):
    root = Path(root).resolve()
    profile = configuration(root)["profile"]
    external = profile == "external-oidc-cli-v1"
    folder = root / ".github/workflows"
    require(folder.is_dir() and not folder.is_symlink(), "missing workflow directory")
    require({p.name for p in folder.iterdir()} == {"ci.yml", "publish.yml", "windows-signing.yml"},
            "exactly ci.yml, publish.yml and windows-signing.yml are required")
    documents = {name: yaml_document(regular(root, ".github/workflows/" + name + ".yml"))
                 for name in ("ci", "publish")}
    canary = yaml_document(regular(root, ".github/workflows/windows-signing.yml"))
    ci, publish = documents["ci"], documents["publish"]
    require(ci.get("name") == "CI" and publish.get("name") == "Publish", "workflow names must be CI/Publish")
    ci_trigger = ci.get("on")
    require(isinstance(ci_trigger, dict), "CI triggers must be an object")
    reusable = ci_trigger.get("workflow_call")
    require(isinstance(reusable, dict) and set(reusable) == {"inputs"}, "unexpected reusable CI fields")
    calls = reusable["inputs"]
    require(isinstance(calls, dict) and all(isinstance(value, dict) for value in calls.values()),
            "reusable CI inputs must be objects")
    semantic_trigger = dict(ci_trigger, workflow_call={"inputs": {
        name: {key: value for key, value in fields.items() if key != "description"}
        for name, fields in calls.items()}})
    require(semantic_trigger == {
        "push": {"branches": ["**"]}, "pull_request": None, "workflow_dispatch": None,
        "workflow_call": {"inputs": {
            "source_sha": {"type": "string", "default": ""},
            "release_call": {"type": "boolean", "default": False}}},
    }, "CI triggers/reusable inputs must retain the canonical contract")
    trigger = publish.get("on")
    require(isinstance(trigger, dict) and set(trigger) == {"workflow_dispatch"},
            "Publish must be manual only")
    inputs = trigger["workflow_dispatch"]["inputs"]
    require(set(inputs) == {"mode"}, "unexpected Publish inputs: signing follows the version policy")
    mode = inputs["mode"]
    require(mode.get("type") == "choice" and mode.get("required") is True
            and mode.get("options") == ["patch", "minor", "major"] and mode.get("default") == "patch",
            "Publish requires patch/minor/major with default patch")
    require(publish.get("concurrency") == {"group": "publish", "cancel-in-progress": False},
            "Publish must not cancel an active publication")
    expected_jobs = {
        "ci": {"configuration": None, "native": "configuration", "assembly": ["configuration", "native"]},
        "publish": {"version": None, "native": "version", "stage-windows": ["version", "native"],
                    "sign-windows": "stage-windows",
                    "compile": ["version", "native", "stage-windows", "sign-windows"],
                    "publish": ["version", "compile"]},
    }
    for name, document in documents.items():
        require(document.get("permissions") == {"contents": "read"}, "default contents permission must be read")
        jobs = document["jobs"]
        require(set(jobs) == set(expected_jobs[name]), "unsupported job graph: " + name)
        for job_name, job in jobs.items():
            require(job.get("needs") == expected_jobs[name][job_name], "missing mandatory job dependency")
            permissions = None
            if name == "publish" and job_name in {"version", "publish"}:
                permissions = {"contents": "write"}
            elif name == "publish" and job_name == "sign-windows":
                permissions = {"contents": "read", "actions": "read", "id-token": "write"}
            require(job.get("permissions") == permissions, "unexpected job write permission")
            require(name != "publish" or "if" not in job, "Publish jobs cannot bypass acceptance")
            require("continue-on-error" not in job, "job failure bypass prohibited")
            for step in job.get("steps", []):
                require("continue-on-error" not in step, "step failure bypass prohibited")
                if step.get("uses") == "actions/checkout@v4":
                    expected_ref = ("${{ inputs.source_sha || github.sha }}" if name == "ci" else
                                    "main" if job_name == "version" else "${{ needs.version.outputs.source_sha }}")
                    require(step.get("with", {}).get("ref") == expected_ref, "checkout must use canonical source SHA")
    native = publish["jobs"]["native"]
    require(native.get("uses") == "./.github/workflows/ci.yml"
            and native.get("with") == {"source_sha": "${{ needs.version.outputs.source_sha }}", "release_call": True},
            "Publish must reuse CI at the version SHA without duplicate host acceptance")

    def command(job, needle, condition=None):
        steps = job["steps"]
        matches = [(index, step) for index, step in enumerate(steps) if needle in step.get("run", "")]
        require(len(matches) == 1, "required unique entry point: " + needle)
        require(matches[0][1].get("if") == condition, "required step cannot be skipped: " + needle)
        if needle in COMMANDS:
            invocation(matches[0][1], COMMANDS[needle], needle)
        return matches[0]

    version = publish["jobs"]["version"]
    guard = version["steps"][0]
    guard_commands = [tokens for line in guard.get("run", "").splitlines()
                      if (tokens := shell_tokens(line))]
    require(guard.get("if") == "github.ref != 'refs/heads/main'"
            and len(guard_commands) == 2 and guard_commands[0][0] == "echo"
            and guard_commands[1] == ["exit", "1"], "Publish requires a fail-closed main guard")
    order = [command(version, needle)[0] for needle in (
        "scripts/workflow_contract.py", "bump_info_plist.py", "bump_release.py apply",
        "ci_config.py validate", "release_ref.py available", "sign_release.py", "git commit")]
    require(order == sorted(order), "release preparation order changed")
    require('--stage' in command(version, "bump_release.py apply")[1]["run"], "stage only validated version changes")
    require("git push origin HEAD:refs/heads/main" in command(version, "git commit")[1]["run"],
            "version commit must precede the exact SHA handoff")
    require(version["outputs"] == {
        "source_sha": "${{ steps.commit.outputs.sha }}", "release_tag": "${{ steps.version.outputs.tag }}",
        "apple_signing": "${{ steps.signing_policy.outputs.apple_signing }}"},
        "version outputs must identify the accepted SHA/tag/policy")
    require(command(version, "bump_info_plist.py")[1].get("env", {}).get("MODE") == "${{ inputs.mode }}"
            and command(version, "bump_release.py apply")[1].get("env", {}).get("VERSION") == "${{ steps.version.outputs.version }}",
            "version calculation must consume the semantic selector")
    compile_job = publish["jobs"]["compile"]
    require(compile_job["env"].get("RELEASE_SHA") == "${{ needs.version.outputs.source_sha }}"
            and compile_job["env"].get("RELEASE_TAG") == "${{ needs.version.outputs.release_tag }}",
            "compiler/signing environment must use the version SHA/tag")
    command(compile_job, "ci_config.py validate")
    command(compile_job, "ci_config.py download-tool4d")
    acceptance = [step for step in compile_job["steps"] if "scripts/accept_hosted.py" in step.get("run", "")]
    require(len(acceptance) == 2, "require separate unsigned/signed acceptance branches")
    for step, enabled in zip(acceptance, ("false", "true")):
        require(step.get("if") == "needs.version.outputs.apple_signing == '" + enabled + "'",
                "acceptance must follow effective signing policy")
        require(("--require-apple-signing" in step["run"]) == (enabled == "true"),
                "signing cannot be downgraded")
        require(("--require-windows-signing" in step["run"]) == (enabled == "true"),
                "central Windows signing cannot be downgraded")
        expected = ('python scripts/accept_hosted.py --repository "$GITHUB_REPOSITORY" '
                    '--tool4d .tools/tool4d.app/Contents/MacOS/tool4d --tag "$RELEASE_TAG"'
                    + (" --require-apple-signing --require-windows-signing" if enabled == "true" else ""))
        invocation(step, expected, "final package acceptance")
        require(step.get("env", {}) == ({key: "${{ secrets." + key + " }}" for key in SECRETS}
                                       if enabled == "true" else {}), "signing secret contract changed")
    signed_download = [step for step in compile_job["steps"]
                       if step.get("uses") == "actions/download-artifact@v4"
                       and "artifact-ids" in step.get("with", {})]
    require(len(signed_download) == 1
            and signed_download[0]["with"].get("artifact-ids")
            == "${{ needs.sign-windows.outputs.signed-artifact-id }}"
            and signed_download[0]["with"].get("path") == "build/windows-signed-raw"
            and signed_download[0]["with"].get("merge-multiple") is True,
            "the central signed artifact must be downloaded by exact artifact ID")
    verification = command(compile_job, "scripts/verify_signed_windows_artifact.py")
    require(verification[1].get("env", {}).get("GH_TOKEN") == "${{ github.token }}"
            and verification[1].get("env", {}).get("SIGNED_ARTIFACT_ID")
            == "${{ needs.sign-windows.outputs.signed-artifact-id }}"
            and verification[1].get("env", {}).get("UNSIGNED_ARTIFACT_ID")
            == "${{ needs.stage-windows.outputs.artifact-id }}",
            "central Windows signing verification must bind the exact run artifacts")
    staging = [step for step in compile_job["steps"]
               if "build/windows-signed/" in step.get("run", "")]
    require(len(staging) == 1 and all(needle in staging[0]["run"] for needle in (
        "cp build/windows-signed-raw/signed/oidc-cli.exe build/windows-signed/oidc-cli.exe",
        "cp build/windows-signed-raw/evidence.json build/windows-signed/oidc-cli.exe.signing-evidence.json",
        "chmod 0755 build/windows-signed/oidc-cli.exe")),
        "staging must deploy the signed executable and evidence without modification")
    require(compile_job["steps"].index(signed_download[0]) < verification[0]
            and verification[0] < compile_job["steps"].index(staging[0])
            and compile_job["steps"].index(staging[0]) < compile_job["steps"].index(acceptance[0]),
            "Windows signing must be verified and staged before any acceptance")
    require(canary.get("name") == "Windows signing canary",
            "the canary workflow name must identify the manual Windows signing canary")
    require(canary.get("on") == {"workflow_dispatch": None},
            "the Windows signing canary must be manual dispatch only")
    require(canary.get("permissions") == {},
            "the Windows signing canary must not grant default workflow permissions")
    require(canary.get("concurrency") == {
                "group": "openid-windows-signing-${{ github.ref }}", "cancel-in-progress": False},
            "the Windows signing canary must not cancel an active signing run")
    canary_jobs = canary.get("jobs") or {}
    require(set(canary_jobs) == {"acquire", "sign", "verify"}, "unsupported canary job graph")
    require(canary_jobs["sign"].get("needs") == "acquire"
            and canary_jobs["verify"].get("needs") == ["acquire", "sign"],
            "canary jobs must follow the acquire/sign/verify dependency graph")
    guard = ("github.repository == 'miyako/openid' && github.repository_id == '1454174084' && "
             "github.repository_owner_id == '1725068' && github.ref == 'refs/heads/main'")
    for job_name, job in canary_jobs.items():
        require(job.get("if") == guard, "canary jobs must guard the reviewed repository identity")
        require("continue-on-error" not in job, "job failure bypass prohibited")
        for step in job.get("steps", []):
            require("continue-on-error" not in step, "step failure bypass prohibited")
    require(canary_jobs["acquire"].get("permissions") == {"contents": "read"}
            and canary_jobs["sign"].get("permissions")
            == {"contents": "read", "actions": "read", "id-token": "write"}
            and canary_jobs["verify"].get("permissions") == {"actions": "read", "contents": "read"},
            "canary job permissions must be least privilege")
    require(canary_jobs["acquire"].get("runs-on") == "windows-2022"
            and canary_jobs["sign"].get("uses") == CENTRAL_SIGNING_WORKFLOW
            and canary_jobs["verify"].get("runs-on") == "ubuntu-24.04",
            "canary acquisition must run on native Windows and sign through the pinned central workflow")
    require(canary_jobs["sign"].get("with") == {
                "unsigned-artifact-id": "${{ needs.acquire.outputs.artifact-id }}",
                "unsigned-artifact-digest": "${{ needs.acquire.outputs.artifact-digest }}"},
            "the central signing call must bind the exact unsigned artifact outputs")
    canary_acquire = canary_jobs["acquire"]["steps"]
    acquisition = [step for step in canary_acquire if "external_cli.py" in step.get("run", "")]
    require(len(acquisition) == 1 and acquisition[0].get("shell") == "bash"
            and acquisition[0].get("env", {}).get("CLI_TARGET") == "windows-x64",
            "canary acquisition must use the reviewed external CLI adapter")
    invocation(acquisition[0], 'python scripts/external_cli.py acquire --target "$CLI_TARGET"',
               "canary external acquisition")
    uploads = [step for step in canary_acquire if step.get("uses") == "actions/upload-artifact@v4"]
    require(len(uploads) == 1 and uploads[0].get("id") == "unsigned"
            and uploads[0]["with"].get("name") == "windows-unsigned-${{ github.run_id }}-${{ github.run_attempt }}"
            and uploads[0]["with"].get("path") == "build/windows-x64/oidc-cli.exe"
            and uploads[0]["with"].get("retention-days") == 1
            and uploads[0]["with"].get("compression-level") == 0
            and uploads[0]["with"].get("if-no-files-found") == "error",
            "the canary must upload the raw unsigned executable without recompression")
    require(canary_jobs["acquire"].get("outputs") == {
                "artifact-id": "${{ steps.unsigned.outputs.artifact-id }}",
                "artifact-digest": "${{ steps.unsigned.outputs.artifact-digest }}"},
            "canary acquisition must hand the exact artifact identity to signing")
    canary_verify = canary_jobs["verify"]
    require(canary_verify.get("env") == {
                "SIGNED_ARTIFACT_ID": "${{ needs.sign.outputs.signed-artifact-id }}",
                "SIGNED_ARTIFACT_DIGEST": "${{ needs.sign.outputs.signed-artifact-digest }}",
                "UNSIGNED_ARTIFACT_ID": "${{ needs.acquire.outputs.artifact-id }}",
                "UNSIGNED_ARTIFACT_DIGEST": "${{ needs.acquire.outputs.artifact-digest }}"},
            "canary verification must consume the reusable-workflow outputs")
    downloads = [step for step in canary_verify.get("steps", [])
                 if step.get("uses") == "actions/download-artifact@v4"]
    require(len(downloads) == 1 and downloads[0]["with"].get("artifact-ids")
            == "${{ needs.sign.outputs.signed-artifact-id }}"
            and downloads[0]["with"].get("path") == "signed-artifact"
            and downloads[0]["with"].get("merge-multiple") is True,
            "the canary must download the exact signed artifact by ID")
    final = [step for step in canary_verify.get("steps", [])
             if "verify_signed_windows_artifact.py" in step.get("run", "")]
    require(len(final) == 1 and final[0].get("run") == "python3 scripts/verify_signed_windows_artifact.py signed-artifact"
            and final[0].get("env", {}).get("GH_TOKEN") == "${{ github.token }}",
            "canary verification must run the fail-closed verification script")
    require(re.findall(r"secrets\.([A-Z_]+)", json.dumps(canary)) == [],
            "the Windows signing canary must never reference credentials")
    for name, document in documents.items():
        references = re.findall(r"secrets\.([A-Z_]+)", json.dumps(document))
        require(sorted(references) == (sorted(SECRETS) if name == "publish" else []),
                "secret references outside the signed acceptance step")
        for job in document["jobs"].values():
            for step in job.get("steps", []):
                text = json.dumps(step)
                require("set-release-secrets.sh" not in text and "gh secret set" not in text,
                        "credential setup is user-owned")
                if step is not acceptance[1]:
                    require("secrets." not in text, "secrets must only reach the gated signing stage")
    publication = command(publish["jobs"]["publish"], "scripts/release_assets.py")[1]
    require("--create-tag --publish" in publication["run"]
            and '"$RELEASE_SHA"' in publication["run"], "verify accepted assets before atomic tag/publication")
    require(publication["env"].get("RELEASE_SHA") == "${{ needs.version.outputs.source_sha }}"
            and publication["env"].get("RELEASE_TAG") == "${{ needs.version.outputs.release_tag }}"
            and publication["env"].get("APPLE_SIGNING") == "${{ needs.version.outputs.apple_signing }}",
            "publication environment must use the accepted SHA/tag/policy")
    for needle in ("workflow_contract.py", "generate_icons.py", "unittest discover", "ci_config.py matrix"):
        command(ci["jobs"]["configuration"], needle)
    native_job = ci["jobs"]["native"]
    require(native_job.get("runs-on") == "${{ matrix.runner }}"
            and native_job.get("strategy") == {
                "fail-fast": False, "matrix": "${{ fromJSON(needs.configuration.outputs.matrix) }}"},
            "native jobs must consume the configured target matrix")
    command(native_job, "test_cli.py")
    if external:
        acquire = command(native_job, "scripts/external_cli.py")[1]
        invocation(acquire, 'python scripts/external_cli.py acquire --target "$CLI_TARGET"', "external acquisition")
        require(command(native_job, "scripts/external_cli.py")[0] < command(native_job, "test_cli.py")[0],
                "native CLI contract tests must follow verified acquisition")
        preflight = command(version, "scripts/external_cli.py")[0]
        invocation(version["steps"][preflight], "python scripts/external_cli.py check-pin", "reviewed pin gate")
        require(preflight < command(version, "bump_info_plist.py")[0], "pin gate must precede mutation")
        require(not any("setup-go" in step.get("uses", "") or
                        any(text in step.get("run", "") for text in
                            ("rustup", "go build", "cargo build", "cmake", "build_cli.py"))
                        for step in native_job["steps"]), "external CLI must never be rebuilt")
        regular(root, "scripts/oidc-cli-pin.json")
        regular(root, "scripts/external_cli.py")
    else:
        command(native_job, "scripts/build_cli.py")
    command(ci["jobs"]["assembly"], "ci_config.py assemble")
    for job in (native_job, ci["jobs"]["assembly"]):
        require(job.get("if") == "needs.configuration.outputs.initialized == 'true'",
                "native/assembly jobs must require initialization")
    for name, jobs in documents.items():
        for job_name, job in jobs["jobs"].items():
            if not (name == "ci" and job_name == "native") and "uses" not in job:
                expected_runner = "macos-15" if job_name in {"assembly", "compile"} else "ubuntu-24.04"
                require(job.get("runs-on") == expected_runner, "unsupported runner for the canonical profile")
            for step in job.get("steps", []):
                if step.get("uses") == "actions/download-artifact@v4":
                    require("if" not in step, "mandatory artifact download cannot be skipped")
                run = step.get("run", "")
                require(not re.search(r"\bgh\s+release\s+(?:create|edit|upload)\b|\bgit\s+tag\b", run),
                        "release mutations belong only in the validated publication helper")
    optional = ("github.event_name == 'workflow_dispatch' && vars.FOURD_ENABLED == 'true' && !inputs.release_call"
                if external else "vars.FOURD_ENABLED == 'true' && github.ref_type != 'tag' && !inputs.release_call")
    if external:
        command(ci["jobs"]["assembly"], "ci_config.py download-tool4d", optional)
    host = command(ci["jobs"]["assembly"], "scripts/accept_hosted.py", optional)[1]
    require(host.get("if") == optional, "CI host acceptance must remain opt-in and nonduplicated")
    invocation(host, 'python scripts/accept_hosted.py --repository "$GITHUB_REPOSITORY" '
                     '--tool4d .tools/tool4d.app/Contents/MacOS/tool4d', "CI package acceptance")
    for name, job, artifacts in (
        ("ci", ci["jobs"]["assembly"], {"component-resources", "compiled-component", "component-acceptance-diagnostics"}),
        ("publish", compile_job, {"compiled-release", "release-acceptance-diagnostics"}),
    ):
        uploads = {step["with"]["name"]: step for step in job["steps"]
                   if step.get("uses") == "actions/upload-artifact@v4"}
        require(set(uploads) == artifacts, "missing canonical acceptance artifacts")
        for artifact, step in uploads.items():
            if artifact.endswith("diagnostics"):
                require(step.get("if", "").startswith("always()"), "diagnostics must survive failure")
            elif artifact != "component-resources":
                require("dist/*.zip" in step["with"]["path"]
                        and "dist/*.acceptance.json" in step["with"]["path"]
                        and step["with"].get("if-no-files-found") == "error",
                        "accepted ZIP and adjacent evidence are required")
    policy = command(version, "sign_release.py")[1]
    require(policy.get("env") is None and policy.get("shell") is None,
            "signing policy comes only from release-policy.json or the external CLI profile")
    for job in (ci["jobs"]["configuration"], version):
        install = command(job, "pip install -r tooling/requirements-workflow.txt")[0]
        require(install < command(job, "workflow_contract.py")[0],
                "install pinned parser before contract validation")
    for helper in ("workflow_contract.py", "bump_release.py", "ci_config.py", "build_cli.py",
                   "accept_hosted.py", "sign_release.py", "release_assets.py", "release_ref.py",
                   "verify_signed_windows_artifact.py", "set-release-secrets.sh"):
        regular(root, "scripts/" + helper)
    if (root / "release-policy.json").exists():
        regular(root, "release-policy.json")
    regular(root, "tooling/requirements-workflow.txt")
    return {"schema": 1, "profile": profile, "status": "passed"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    try:
        print(json.dumps(validate(args.root)))
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(2, f"workflow validation failed: {error}\n")


if __name__ == "__main__":
    main()
