#!/usr/bin/env bash
# Static checks for the tag-triggered registry release workflow and its documentation.
#
# The helper never calls gh, a registry, or the network. It parses the workflow with PyYAML when
# available and falls back to structural text checks otherwise, then verifies that RELEASING.md
# documents the same tag prefix, signature secret, and manual command.
set -euo pipefail
cd "$(dirname "$0")/.."

command -v python3 >/dev/null || {
  printf 'check-release-workflow: python3 is required\n' >&2
  exit 1
}

exec python3 - <<'PY'
import pathlib
import re
import sys

workflow_path = pathlib.Path(".github/workflows/release.yml")
releasing_path = pathlib.Path("RELEASING.md")
gate_path = pathlib.Path("scripts/gate.sh")
harness_path = pathlib.Path("scripts/test-release-registry.sh")
errors = []


def require(condition, message):
    if not condition:
        errors.append(message)


if not workflow_path.is_file():
    sys.exit("check-release-workflow: .github/workflows/release.yml is missing")

text = workflow_path.read_text(encoding="utf-8")
releasing = releasing_path.read_text(encoding="utf-8") if releasing_path.is_file() else ""

# The offline gate must run both this static check and the end-to-end release harness, so a release
# regression fails pull requests instead of only the push that creates a tag.
require(gate_path.is_file(), "scripts/gate.sh is missing")
gate_text = gate_path.read_text(encoding="utf-8") if gate_path.is_file() else ""
require("./scripts/check-release-workflow.sh" in gate_text,
        "scripts/gate.sh does not invoke scripts/check-release-workflow.sh")
require("./scripts/test-release-registry.sh" in gate_text,
        "scripts/gate.sh does not invoke scripts/test-release-registry.sh")
require(harness_path.is_file(), "scripts/test-release-registry.sh is missing")

# CI runs this check directly as well, so it still executes if the gate wiring regresses. The
# harness proves the release behavior at runtime; this file only guards the wiring and the
# workflow/document contract.
ci_path = pathlib.Path(".github/workflows/ci.yml")
require(ci_path.is_file(), ".github/workflows/ci.yml is missing")
ci_text = ci_path.read_text(encoding="utf-8") if ci_path.is_file() else ""
require("./scripts/check-release-workflow.sh" in ci_text,
        ".github/workflows/ci.yml does not run scripts/check-release-workflow.sh directly")

# Text checks that hold whether or not a YAML parser is installed.
require("registry-v*" in text, "workflow does not trigger on the registry-v* tag")
require("secrets.REGISTRY_SIGNING_KEY" in text, "workflow does not read secrets.REGISTRY_SIGNING_KEY")
require("secrets.UPDATE_SIGNING_KEY" in text, "workflow does not read secrets.UPDATE_SIGNING_KEY")
require("secrets.UPDATE_PREVIOUS_SIGNING_KEY" in text,
        "workflow does not read secrets.UPDATE_PREVIOUS_SIGNING_KEY")
require("vars.UPDATE_PREVIOUS_ANCHOR_SHA256" in text,
        "workflow does not read vars.UPDATE_PREVIOUS_ANCHOR_SHA256")
require("repository: rookstudio/rook-modules" in text,
        "workflow does not check out rook-modules for the bundled base inventory")
require("Re.ReleaseInventory.csproj" in text,
        "workflow does not build the release inventory tool")
require("build-host-release-inventory.sh" in text,
        "workflow does not build the protected host release inventory")
require("--host-release \"$RUNNER_TEMP/host-release-inventory.json\"" in text,
        "workflow release does not pass the protected host release inventory")
require("--official-addons" in text, "workflow release does not enable official add-ons")
require("--official-addons-rid linux-x64" in text,
        "workflow release does not pin the default linux-x64 official feed")
require("--update-key \"$update_keyfile\"" in text,
        "workflow release does not pass the temporary update key path")
require("--update-public-key \"$update_anchor\"" in text,
        "workflow release does not pass the compiled update anchor")
require("update-anchor-public-key.sh" in text,
        "workflow does not extract the compiled update public anchor")
require("update-anchor-fingerprint.sh" in text,
        "workflow does not verify the extracted anchor fingerprint")
require("--update-previous-key \"$previous_keyfile\"" in text,
        "workflow release does not support the previous update key for rotation")
require("--update-previous-anchor-sha256" in text,
        "workflow release does not bind the rotated previous key to its anchor")
require("--official-addons-builder" in text,
        "workflow release does not pass the official-addons builder")
require("--inventory-tool" in text,
        "workflow release does not pass the release inventory tool")
require("GH_TOKEN" in text, "workflow does not set GH_TOKEN for gh")
require("revocations.json" in text, "preflight does not check revocations.json")
require("*/packages/*.tar.gz" in text, "preflight does not check staged packages")
require("mktemp" in text, "workflow does not create a temporary key file")
require("chmod 600" in text, "temporary key file is not chmod 600")
require("umask 077" in text, "temporary key file is not created under a restrictive umask")
require("trap cleanup EXIT" in text, "temporary key file is not removed by an EXIT trap")
require("rm -f \"$keyfile\"" in text, "temporary key file is not removed")
require("rm -f \"$keyfile\" \"$update_keyfile\"" in text,
        "temporary update key file is not removed")
require("set -x" not in text, "workflow enables shell tracing near the signing key")
require(
    not re.search(
        r"(?im)^[ \t]*(?:echo|printf)\b(?![^\n]*>\s*\"\$(?:keyfile|update_keyfile|previous_keyfile)\")[^\n]*\$\{?(?:REGISTRY_SIGNING_KEY|UPDATE_SIGNING_KEY|UPDATE_PREVIOUS_SIGNING_KEY)",
        text,
    ),
    "workflow appears to echo a signing key",
)
require("--key" in text, "workflow does not pass --key to the release script")
require(
    'scripts/release-registry.sh "$GITHUB_REF_NAME"' in text,
    "workflow does not run release-registry.sh with $GITHUB_REF_NAME",
)
# The recipe-pack feed is signed pack data copied to the registry branch. A tagged release must
# name its pin and the module public key, or it could publish an unverified or missing feed.
require("feeds/recipes.json" in text, "workflow does not reference feeds/recipes.json")
require("--pack-feed feeds/recipes.json" in text,
        "workflow does not pass --pack-feed feeds/recipes.json")
require("keys/official-module-public.pem" in text,
        "workflow does not check keys/official-module-public.pem")
require("recipe-packs" in text, "workflow does not mention the recipe-packs feed")

for required_path in (
    pathlib.Path("feeds/recipes.json"),
    pathlib.Path("keys/official-module-public.pem"),
    pathlib.Path("scripts/verify-pack-feed.py"),
):
    require(required_path.is_file(), f"{required_path} is missing")

doc = None
try:
    import yaml
except ImportError:  # pragma: no cover - environment dependent
    print("check-release-workflow: PyYAML unavailable; YAML parse checks skipped", file=sys.stderr)
else:
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as error:
        errors.append(f"workflow YAML does not parse: {error}")

if doc is not None:
    require(isinstance(doc, dict), "workflow root is not a mapping")
    if isinstance(doc, dict):
        triggers = doc.get("on")
        if triggers is None:
            # YAML 1.1 parsers such as PyYAML resolve the bare key `on` to boolean true.
            triggers = doc.get(True)
        push = (triggers or {}).get("push") if isinstance(triggers, dict) else None
        tags = (push or {}).get("tags") if isinstance(push, dict) else None
        require(isinstance(tags, list) and "registry-v*" in tags,
                "workflow tag filter is not registry-v*")

        permissions = doc.get("permissions") or {}
        require(permissions.get("contents") == "read",
                "top-level permissions.contents must be read")

        concurrency = doc.get("concurrency") or {}
        require(concurrency.get("group") == "registry-release",
                "concurrency group must be registry-release")
        require(concurrency.get("cancel-in-progress") is False,
                "concurrency must not cancel an in-flight publication")

        jobs = doc.get("jobs") or {}
        publish = jobs.get("publish") or {}
        job_permissions = publish.get("permissions") or {}
        require(job_permissions.get("contents") == "write",
                "publish job needs contents: write")
        require(publish.get("environment") == "production",
                "publish job must use the protected production environment")

        steps = publish.get("steps") or []
        checkout = next(
            (step for step in steps
             if isinstance(step, dict) and str(step.get("uses", "")).startswith("actions/checkout@")),
            None,
        )
        require(checkout is not None, "workflow does not check out the repository")
        if checkout is not None:
            require((checkout.get("with") or {}).get("fetch-depth") == 0,
                    "checkout must use fetch-depth: 0")

        release_steps = [
            step for step in steps
            if isinstance(step, dict) and "scripts/release-registry.sh" in str(step.get("run", ""))
        ]
        require(len(release_steps) == 1, "workflow must have exactly one release step")
        if len(release_steps) == 1:
            step = release_steps[0]
            env = step.get("env") or {}
            run = str(step.get("run", ""))
            require(
                any("secrets.REGISTRY_SIGNING_KEY" in str(value) for value in env.values()),
                "release step does not receive secrets.REGISTRY_SIGNING_KEY",
            )
            require(
                any("secrets.UPDATE_SIGNING_KEY" in str(value) for value in env.values()),
                "release step does not receive secrets.UPDATE_SIGNING_KEY",
            )
            require(
                any("secrets.UPDATE_PREVIOUS_SIGNING_KEY" in str(value) for value in env.values()),
                "release step does not receive secrets.UPDATE_PREVIOUS_SIGNING_KEY",
            )
            require(
                any("vars.UPDATE_PREVIOUS_ANCHOR_SHA256" in str(value) for value in env.values()),
                "release step does not receive vars.UPDATE_PREVIOUS_ANCHOR_SHA256",
            )
            require("GH_TOKEN" in env, "release step does not set GH_TOKEN")
            require('release-registry.sh "$GITHUB_REF_NAME" --key "$keyfile"' in run,
                    "release step does not pass the tagged name and temporary key path")
            require("--pack-feed feeds/recipes.json" in run,
                    "release step does not pin the recipe-pack feed")
            require("--official-addons" in run,
                    "release step does not enable official add-ons")
            require('--host-release "$RUNNER_TEMP/host-release-inventory.json"' in run,
                    "release step does not pass the protected host release inventory")
            require('--update-key "$update_keyfile"' in run,
                    "release step does not pass the temporary update key")
            require('--update-public-key "$update_anchor"' in run,
                    "release step does not pass the compiled update anchor")
            require('--official-addons-rid linux-x64' in run,
                    "release step does not pin the linux-x64 official feed")

for needle in ("REGISTRY_SIGNING_KEY", "registry-v", "release-registry.sh", "--key",
               "test-release-registry.sh", "feeds/recipes.json", "--pack-feed",
               "recipe-packs", "official-module-public.pem", "modules-v", "feed-v",
               "check-registry-versions.py", "UPDATE_SIGNING_KEY", "UPDATE_PREVIOUS_SIGNING_KEY",
               "UPDATE_PREVIOUS_ANCHOR_SHA256", "--official-addons", "--host-release",
               "--update-key", "--update-public-key", "official-addons-inventory.sh",
               "host-release-inventory", "linux-x64", "RL_OFFICIAL_ADDONS_URL",
               "official-addons/<channel>/<rid>/inventory.v1.json", ".sig.next"):
    require(needle in releasing, f"RELEASING.md does not mention {needle}")
require(re.search(r"registry-v\d{4}-\d{2}-\d{2}\.\d+", releasing) is not None,
        "RELEASING.md has no registry-v<date>.<n> tag example")
require("contents: write" in releasing, "RELEASING.md does not state the write permission")

if errors:
    for message in errors:
        print(f"check-release-workflow: error: {message}", file=sys.stderr)
    sys.exit(1)

print("RELEASE WORKFLOW OK")
PY
