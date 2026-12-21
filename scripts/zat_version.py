"""Compare the local ZAT CLI with the tagged release. Read-only."""
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def run(*cmd):
    return subprocess.check_output(cmd, cwd=ROOT, encoding="utf-8").strip()


def main():
    cli = run(sys.executable, "-B", "zat/zat.py", "--version")
    match = re.fullmatch(r"ZAT (\d+\.\d+\.\d+)", cli)
    if not match:
        sys.exit("Unexpected ZAT version: " + cli)
    version = match[1]
    tag = "zat-v" + version
    head = run("git", "rev-parse", "HEAD")
    base = (run("git", "rev-parse", "--verify", "refs/tags/" + tag + "^{commit}")
            if run("git", "tag", "--list", tag) else None)
    dirty = bool(run("git", "status", "--porcelain", "--untracked-files=normal"))
    notes = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    documented = bool(re.search(r"^## " + re.escape(version) + r"(?=\s|（|$)", notes, re.M))
    aligned = base == head and not dirty and documented
    print(json.dumps(dict(version=version, tag=tag, tag_commit=base, head=head,
                          dirty=dirty, documented=documented, aligned=aligned), indent=2))
    return 0 if aligned else 1


if __name__ == "__main__":
    sys.exit(main())
