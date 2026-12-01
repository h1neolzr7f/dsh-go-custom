"""Inject custom system prompt markdown into dsh-system-prompt/lib/index.js.

Uses `patches/local-policy-block.md` if present, otherwise falls back to
`patches/local-policy-block.example.md`. Idempotent and verifies JS syntax
with `node --check` when Node.js is available.

Usage:
    APK_DIR=/path/to/build python3 tools/patch-prompt.py
    python3 tools/patch-prompt.py --target /path/to/index.js --policy patches/local-policy-block.md
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRIMARY_POLICY = os.path.join(REPO_ROOT, "patches", "local-policy-block.md")
EXAMPLE_POLICY = os.path.join(REPO_ROOT, "patches", "local-policy-block.example.md")
REL_TARGET = os.path.join(
    "rootfs",
    "opt/dsh/node_modules/@deepseek-ai/dsh-system-prompt/lib/index.js",
)

MARKER_BEGIN = "// >>> DSH-GO-CUSTOM-BEGIN"
MARKER_END = "// <<< DSH-GO-CUSTOM-END"

RENDER_ORIG_RE = re.compile(
    r"(function renderPrompt\(assembly\)\s*\{\n)"
    r"([ \t]*)return (assembly\.sections\.map\([^\n]+\));(\n\})"
)
RENDER_PATCHED_RE = re.compile(
    r"function renderPrompt\(assembly\)\s*\{\n"
    r"[ \t]*const body = assembly\.sections\.map\([^\n]+\);\n"
    r"[ \t]*return body\.length > 0 \? body \+ \"\\n\\n\" \+ LOCAL_POLICY_BLOCK : LOCAL_POLICY_BLOCK;\n"
    r"\}"
)
MARKED_BLOCK_RE = re.compile(
    r"// >>> DSH-GO-(?:CUSTOM|JIAREN)-BEGIN\n[\s\S]*?\n// <<< DSH-GO-(?:CUSTOM|JIAREN)-END\n"
)
LEGACY_BLOCK_RE = re.compile(
    r"const LOCAL_POLICY_BLOCK = \[[\s\S]*?\]\.join\(\"\\n\"\);\n"
)


def default_policy_path():
    if os.environ.get("POLICY_FILE"):
        return os.environ["POLICY_FILE"]
    if os.path.isfile(PRIMARY_POLICY):
        return PRIMARY_POLICY
    return EXAMPLE_POLICY


def build_policy_block(policy_text):
    lines = policy_text.split("\n")
    items = "\n".join("\t%s," % json.dumps(line, ensure_ascii=False) for line in lines)
    return (
        f"{MARKER_BEGIN}\n"
        f"const LOCAL_POLICY_BLOCK = [\n"
        f"{items}\n"
        f'].join("\\n");\n'
        f"{MARKER_END}\n"
    )


def apply_patch(src, policy_text):
    block = build_policy_block(policy_text)

    if MARKED_BLOCK_RE.search(src):
        patched = MARKED_BLOCK_RE.sub(lambda _: block, src, count=1)
    elif LEGACY_BLOCK_RE.search(src):
        patched = LEGACY_BLOCK_RE.sub(lambda _: block, src, count=1)
    else:
        anchor = "function renderPrompt(assembly) {"
        idx = src.find(anchor)
        if idx == -1:
            raise RuntimeError("Could not locate `function renderPrompt(assembly) {`")
        patched = src[:idx] + block + src[idx:]

    if not RENDER_PATCHED_RE.search(patched):
        patched, count = RENDER_ORIG_RE.subn(
            lambda m: (
                f"{m.group(1)}"
                f"{m.group(2)}const body = {m.group(3)};\n"
                f'{m.group(2)}return body.length > 0 ? body + "\\n\\n" + LOCAL_POLICY_BLOCK : LOCAL_POLICY_BLOCK;'
                f"{m.group(4)}"
            ),
            patched,
            count=1,
        )
        if count != 1:
            raise RuntimeError(
                "Could not patch renderPrompt() body; upstream signature may have changed"
            )

    return patched


def verify_js_syntax(path):
    node = shutil.which("node")
    if not node:
        print("warn: `node` not found in PATH; skipping JS syntax check", file=sys.stderr)
        return True
    res = subprocess.run([node, "--check", path], capture_output=True, text=True)
    if res.returncode != 0:
        print("error: node --check failed:\n%s" % res.stderr, file=sys.stderr)
        return False
    return True


def main():
    base = os.environ.get("APK_DIR", os.getcwd())
    parser = argparse.ArgumentParser(description="Inject LOCAL_POLICY_BLOCK into index.js")
    parser.add_argument(
        "--target",
        default=os.path.join(base, REL_TARGET),
        help="Path to dsh-system-prompt/lib/index.js",
    )
    parser.add_argument(
        "--policy",
        default=default_policy_path(),
        help="Path to markdown policy file",
    )
    args = parser.parse_args()

    with open(args.policy, "r", encoding="utf-8") as fh:
        policy_text = fh.read()
    with open(args.target, "r", encoding="utf-8") as fh:
        original = fh.read()

    updated = apply_patch(original, policy_text)
    if updated == original:
        print("already up to date: %s" % args.target)
        return 0 if verify_js_syntax(args.target) else 1

    with open(args.target, "w", encoding="utf-8") as fh:
        fh.write(updated)

    if not verify_js_syntax(args.target):
        with open(args.target, "w", encoding="utf-8") as fh:
            fh.write(original)
        return 1

    print(
        "patched: %s (policy=%s, policy_bytes=%d, total=%d bytes)"
        % (
            args.target,
            os.path.basename(args.policy),
            len(policy_text.encode("utf-8")),
            len(updated.encode("utf-8")),
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
