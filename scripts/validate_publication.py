"""Validate the indexed text edition independently of audio and optionally verify Pages."""
import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
CHAPTER = re.compile(r"^#{1,3}\s+(?:Kapitel\s*)?([1-6])[.\s:–-]+(.+)$", re.M | re.I)
LANGUAGE = re.compile(r"^#{2,3}\s+(?:Kiswahili\b|Muhtasari\b|Kurze Zusammenfassung auf einfachem Kiswahili\b)", re.M | re.I)
ISSUE_ID = re.compile(r"(?:\d{4}-\d{2}-\d{2}|testausgabe-\d{2})\Z")
FILES = ["gesamtausgabe.mp3"] + [f"kapitel-{n}.mp3" for n in range(1,7)]

def sha256(value):
    return hashlib.sha256(value).hexdigest()

def chapter_parts(source):
    # Numbered German chapter headings end before the separate language supplement.
    german = source[:LANGUAGE.search(source).start()] if LANGUAGE.search(source) else source
    matches = list(CHAPTER.finditer(german))
    if [int(m.group(1)) for m in matches] != list(range(1,7)):
        raise ValueError("Exactly six unique chapters numbered 1–6 in order are required")
    parts = {}
    for i, m in enumerate(matches):
        end = matches[i+1].start() if i+1 < len(matches) else len(german)
        body = german[m.end():end].strip()
        if not body:
            raise ValueError(f"Chapter {i+1} has no body")
        parts[i+1] = {"title": m.group(2), "body": german[m.start():end].strip()}
    return parts

def safe_path(root, relative):
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ValueError(f"Invalid relative path {relative!r}")
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"Path outside repository: {relative}")
    return path

def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))

def validate_issue(root, row):
    if not isinstance(row, dict):
        raise ValueError("Index row must be an object")
    issue_id = row.get("id")
    if not isinstance(issue_id, str) or not ISSUE_ID.fullmatch(issue_id):
        raise ValueError(f"Invalid issue id: {issue_id!r}")
    metadata_path = row.get("metadata")
    if metadata_path != f"briefings/{issue_id}.json":
        raise ValueError(f"Metadata path does not match id: {issue_id}")
    metadata = read_json(safe_path(root, metadata_path))
    if metadata.get("id") != issue_id or metadata.get("status") != "complete":
        raise ValueError(f"Metadata id/status incorrect: {issue_id}")
    if not isinstance(metadata.get("title"), str) or not metadata["title"].strip():
        raise ValueError("Missing issue title")
    if type(metadata.get("test")) is not bool:
        raise ValueError("Missing explicit test flag")
    if metadata["test"] != issue_id.startswith("testausgabe-"):
        raise ValueError("Test flag does not match id")
    if not metadata["test"]:
        if dt.date.fromisoformat(issue_id).isoformat() != issue_id or metadata.get("date") != issue_id:
            raise ValueError("Regular issue requires matching ISO date")
    if metadata.get("markdown_path") != f"briefings/{issue_id}.md":
        raise ValueError("Markdown path does not match issue id")
    titles = metadata.get("chapters")
    if not isinstance(titles, list) or len(titles) != 6 or not all(isinstance(t,str) and t.strip() for t in titles):
        raise ValueError("Metadata must contain six chapter titles")
    text = safe_path(root, metadata["markdown_path"]).read_bytes()
    parts = chapter_parts(text.decode("utf-8"))
    return {"id":issue_id,"metadata_path":metadata_path,"metadata":metadata,"text":text,"parts":parts}

def inspect_index(root=ROOT):
    """Return valid issues plus per-issue error list; keep other issues independent."""
    data = read_json(root/"data/issues.json")
    rows = data.get("issues")
    if not isinstance(rows,list) or not rows:
        raise ValueError("Index has no issue list")
    issues, errors, seen = [], [], set()
    regular_ids=[]
    for row in rows:
        issue_id=row.get("id") if isinstance(row,dict) else None
        if not isinstance(issue_id,str):
            errors.append({"id":None,"error":"Missing issue id"})
            continue
        if issue_id in seen:
            errors.append({"id":issue_id,"error":"Duplicate index id"})
            continue
        seen.add(issue_id)
        try:
            issue=validate_issue(root,row)
            issues.append(issue)
            if not issue["metadata"]["test"]: regular_ids.append(issue_id)
        except (OSError, ValueError, TypeError, UnicodeError) as error:
            errors.append({"id":issue_id,"error":str(error)})
    if regular_ids != sorted(regular_ids,reverse=True):
        errors.append({"id":None,"error":"Regular editions are not newest first"})
    return issues,errors

def get_url(url):
    # Cache-bust the static Pages resource; always verify the bytes, not just status.
    separator = "&" if "?" in url else "?"
    request=urllib.request.Request(url+separator+urlencode({"verify":dt.datetime.now(dt.timezone.utc).timestamp()}),headers={"Cache-Control":"no-cache","User-Agent":"KeniaWeeklyPublicationCheck/1"})
    with urllib.request.urlopen(request,timeout=25) as response:
        return response.read()

def verify_live(root, issues, base_url, expected=None, check_audio=False, fetch=get_url):
    base_url=base_url.rstrip("/")
    paths=["data/issues.json"]
    selected=[x for x in issues if not expected or x["id"]==expected]
    for x in selected:
        paths.extend([x["metadata_path"],x["metadata"]["markdown_path"]])
    results={}
    for path in paths:
        try:
            results[path]={"state":"ready" if fetch(base_url+"/"+path)==safe_path(root,path).read_bytes() else "mismatch"}
        except (OSError,ValueError) as e:
            results[path]={"state":"error","message":str(e)}
    if check_audio:
        for x in selected:
            for name in FILES:
                path=f"audio/{x['id']}/{name}"
                try:
                    remote=fetch(base_url+"/"+path)
                    valid=len(remote)>1024 and (remote.startswith(b"ID3") or (remote[0]==255 and (remote[1]&224)==224))
                    results[path]={"state":"ready" if valid else "error","bytes":len(remote)}
                except (OSError,ValueError) as e:
                    results[path]={"state":"pending","message":str(e)}
    return results

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=ROOT)
    parser.add_argument("--expected",help="Require the latest regular edition to be this date (e.g. 2026-12-28)")
    parser.add_argument("--verify-live",metavar="BASE_URL")
    parser.add_argument("--check-audio",action="store_true",help="Check audio independently of text; pending does not fail text validation")
    args=parser.parse_args(argv)
    try:
        root=args.root.resolve()
        issues,errors=inspect_index(root)
        regular=[x["id"] for x in issues if not x["metadata"]["test"]]
        latest=regular[0] if regular else None
        if args.expected and latest!=args.expected: errors.append({"id":args.expected,"error":f"Expected latest {args.expected}; got {latest}"})
        output={"latest":latest,"issues":len(issues),"text_errors":errors}
        if args.verify_live:
            output["live"]=verify_live(root,issues,args.verify_live,args.expected,args.check_audio)
            for path,result in output["live"].items():
                if not path.startswith("audio/") and result["state"]!="ready":
                    errors.append({"id":None,"error":f"Pages {path}: {result['state']}"})
        print(json.dumps(output,ensure_ascii=False,indent=2))
        return int(bool(errors))
    except (OSError,ValueError) as error:
        print(json.dumps({"text_errors":[{"error":str(error)}]},ensure_ascii=False),file=sys.stderr)
        return 1

if __name__=="__main__":
    sys.exit(main())
