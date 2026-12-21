import datetime as dt
import re
from pathlib import Path
from auto_mode import TZ, digest, require, write

HEADER = "{color:#de350b}*【以下由 CC（Claude Code，AI 輔助）代筆｜轉發使用者："


def attach(api, path, check):
    require(re.fullmatch(r"[\w .()-]+\.(?:zip|xlsx|png)",path.name,re.I),"unsupported attachment")
    data=path.read_bytes()
    matches=[a for a in api.snapshot()["attachment"] if a["filename"]==path.name]
    for a in matches:
        if digest(api.get(a["content"]).content)==digest(data):
            return a["id"]
    require(not matches,"attachment name conflict")
    check()
    result=api.http.post(api.url+"/attachments",headers={"X-Atlassian-Token":"no-check"},
                         files={"file":(path.name,data)},allow_redirects=False,timeout=90)
    require(result.status_code in (200,201),"upload failed")
    item=result.json()[0]
    require(item["filename"]==path.name and digest(api.get(item["content"]).content)==digest(data),
            "attachment readback failed")
    return item["id"]


def comment(api, folder, text, check):
    me=api.get(api.base+"/rest/api/2/myself").json()["name"]
    def today():
        data=api.snapshot()["comment"]
        require(data["total"]==len(data["comments"]),"incomplete comment history")
        return [x for x in data["comments"] if x["author"]["name"]==me and HEADER in x["body"]
                and dt.datetime.fromisoformat(x["created"]).astimezone(TZ).date()==dt.datetime.now(TZ).date()]
    rows=today()
    if any(text in x["body"] for x in rows):
        return next(x["id"] for x in rows if text in x["body"])
    url=api.url+"/comment"
    backup=None
    if rows:
        prior=rows[-1]
        url+="/"+prior["id"]
        backup=folder/("before-"+prior["id"]+".json")
        write(backup,prior)
        body=prior["body"].rstrip()+"\n\n----\n\n"+text
        method=api.http.put
    else:
        body=text
        method=api.http.post
    check()
    if rows:
        require(api.get(url).json()["body"]==prior["body"],"comment changed")
    result=method(url,json={"body":body},allow_redirects=False,timeout=30)
    require(result.status_code in (200,201),"comment failed")
    key=result.json()["id"]
    actual=api.get(api.url+"/comment/"+key).json()["body"]
    require(actual.strip().replace("\r\n","\n")==body.strip().replace("\r\n","\n"),"comment readback failed")
    if backup:
        backup.unlink()
    return key


def packages(w, paths, text):
    from auto_mode import read
    import zipfile
    root=Path(w.cfg["cwd"])
    found={}
    zips=[x for x in paths if x.suffix.lower()==".zip"]
    require(zips,"no release")
    for path in zips:
        require("[^"+path.name+"]" in text,"missing Jira attachment link")
        sha=digest(path.read_bytes())
        if w.cfg.get("dual_jed"):
            require(path.parent==(root/"deliverables").resolve(),"release directory")
            records=list((root/"ai_agent/_handoff").glob("*/PACKAGE_SBOM/*/"+path.name+".record.json"))
            require(len(records)==1,"need unique SBOM record")
            record=read(records[0])
            kind="TEST_MODE" if record["sim_waiver"] else "normal"
            verdict="PASS_WITH_WAIVER" if kind=="TEST_MODE" else "PASS"
            require(record["zip_sha256_raw"]==sha and record["result"]==verdict,"package record mismatch")
            require(dt.datetime.fromisoformat(record["utc"])>=dt.datetime.fromisoformat(w.s["cursor"]),
                    "outdated package")
            def passed(v):
                return v.get("result")==verdict and any(x.get("sha256")==sha for x in v.get("inputs",[]))
            require(any(passed(read(p)) for p in (root/"ai_agent/verdicts").glob("*_SBOM_*.json")),
                    "missing SBOM verdict")
            with zipfile.ZipFile(path) as z:
                names=[x for x in z.namelist() if x.lower().endswith(".jed")]
                require(len(names)==1 and z.getinfo(names[0]).file_size>0,"no JED")
                jed=digest(z.read(names[0]))
                require(any(m["name"]==names[0] and m["sha256_raw"]==jed for m in record["members"]),
                        "JED mismatch")
            require(kind not in found and jed not in found.values(),"duplicate build")
            found[kind]=jed
    if w.cfg.get("dual_jed"):
        require(set(found)=={"TEST_MODE","normal"},"both builds required")
    return found


def confirm(w):
    r=w.s.get("receipt",{})
    require(r.get("generation")==w.s["generation"] and r.get("issue")==w.cfg["issue"]
            and r.get("sha")==w.s["sha"] and r.get("files"),"no verified delivery")
    data=w.api.snapshot()
    actual=w.api.get(w.api.url+"/comment/"+r["comment"]).json()["body"]
    require(w.s["sha"] in actual,"missing source in Jira")
    for name,item in r["files"].items():
        a=next(x for x in data["attachment"] if x["id"]==item["id"] and x["filename"]==name)
        require(digest(w.api.get(a["content"]).content)==item["sha"],"Jira artifact changed")
        if name.lower().endswith(".zip"):
            require("[^"+name+"]" in actual,"missing download link")


def publish(w, gen, session, files):
    def guard():
        w.action("guard",gen,session)
    guard()
    require(files and len(files)>=2,"supply comment.txt and release files")
    paths=[Path(f).resolve(strict=True) for f in files]
    require(paths[0].suffix==".txt" and any(p.suffix.lower()==".zip" for p in paths[1:]),"missing release")
    text=paths[0].read_text(encoding="utf-8-sig").strip()
    require(text.startswith(HEADER) and w.s["sha"] in text and w.s["latest"] in text,"missing source")
    for path in paths[1:]:
        require(path.name in text,"missing filename in comment")
        if path.suffix.lower()==".xlsx":
            require(digest(path.read_bytes())==w.s["sha"],"wrong workbook")
        else:
            require(path.suffix.lower() in (".zip",".png"),"unexpected type")
    builds=packages(w,paths[1:],text)
    receipt=dict(generation=gen,sha=w.s["sha"],issue=w.cfg["issue"],files={},builds=builds)
    for path in paths[1:]:
        sha=digest(path.read_bytes())
        key=attach(w.api,path,guard)
        receipt["files"][path.name]=dict(id=key,sha=sha)
    receipt["comment"]=comment(w.api,w.dir,text,guard)
    w.s["receipt"]=receipt
    w.save()
    confirm(w)
    print("verified",receipt["comment"],list(builds))
