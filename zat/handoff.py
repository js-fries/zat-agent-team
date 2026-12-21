import json
import re
import subprocess
import sys
import time

import manifest
import recall


def conflicts(root):
    lead = (root / "ai_agent/status/focus_lead.txt").read_text(encoding="utf-8-sig")
    progress = (root / "md/progress.md").read_bytes()
    if not lead.strip() or not progress.strip() or len(progress) > 24576:
        yield "focus_lead 或 progress 空白，或 progress 超過 24 KiB"
    latest = {}
    for path in root.glob("ai_agent/verdicts/*.json"):
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        stage, rev = obj.get("stage"), str(obj.get("rev"))
        if stage and re.fullmatch(r"r\d+", rev):
            latest[stage] = max(int(rev[1:]), latest.get(stage, 0))
    for stage, rev in latest.items():
        refs = re.findall(r"\b" + re.escape(stage) + r"\s+r(\d+)\b", lead, re.I)
        if refs and max(map(int, refs)) < rev:
            yield f"focus_lead {stage} r{max(map(int, refs)):03} 落後正式紀錄 r{rev:03}"


def clean_head(root):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, timeout=10).strip()
    if git("status", "--porcelain"):
        raise ValueError("git 工作區未清理")
    return git("rev-parse", "HEAD").decode()


def check(session, verify=False):
    try:
        if not manifest.load(session).get("cwd"):
            return None
        root, epoch = recall.project(session)
        if not (root / "ai_agent/project.json").is_file() or not (root / "md/project_rules.md").is_file():
            return None
        errors = list(conflicts(root))
        for error in errors:
            print("[handoff]", error)
        if errors:
            return False
        head = clean_head(root)
        if verify:
            result = subprocess.run([sys.executable, "ai_agent/tools/check_docs.py"],
                                    cwd=root, timeout=120, stdout=subprocess.PIPE)
            print(result.stdout.decode("utf8", "replace"))
            if result.returncode or b"DOCS_VALID" not in result.stdout.splitlines() or clean_head(root) != head:
                return False
        with recall.database(root) as db:
            if verify:
                recall.put(db, "checkpoint", head, "DOCS_VALID " + head, time.time(), session, epoch)
            return bool(db.execute("SELECT 1 FROM entries WHERE kind='checkpoint' AND source=? AND session=? AND epoch=?",
                                   (head, session, epoch)).fetchone())
    except Exception as exc:
        print("[handoff] 未驗證", exc)
        return False


def command(session, verify):
    ok = check(session, verify)
    print("[handoff] 文件核對通過" if ok else "[handoff] 文件未驗證或不適用")
    return 0 if ok else 1
