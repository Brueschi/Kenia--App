"""Generate independently verified chapter MP3s and the full edition with existing free Piper."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.request

from validate_publication import ROOT, FILES, inspect_index, sha256

VOICE = "de_DE-thorsten-medium"
BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/medium/de_DE-thorsten-medium.onnx"
RETRIES = 2

def write_json(path, data):
    """Only replace changed content; no timestamp churn on repeated valid runs."""
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)

def status_file(out):
    try:
        data = json.loads((out/"status.json").read_text(encoding="utf-8"))
        return data if data.get("version")==1 else {}
    except (OSError, ValueError):
        return {}

def speech_text(body):
    body = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", body)
    body = re.sub(r"(?m)^#{1,6}\s*", "", body)
    body = re.sub(r"(?m)^\s*[-*]\s+", "", body)
    body = re.sub(r"[*_`|]", "", body)
    body = re.sub(r"https?://\S+", "", body)
    return re.sub(r"\n{3,}", "\n\n", body).strip()

def probe(path):
    """Return digest/size/duration only for a decodable, nonempty MP3."""
    if not path.is_file() or path.stat().st_size < 1024:
        return None
    try:
        result = subprocess.run(["ffprobe","-v","error","-show_entries","format=duration:stream=codec_name,codec_type","-of","json",str(path)],capture_output=True,text=True,check=True,timeout=30)
        data=json.loads(result.stdout)
        duration=float(data["format"]["duration"])
        if duration<=0 or not any(s.get("codec_type")=="audio" and s.get("codec_name")=="mp3" for s in data.get("streams",[])):
            return None
        # A complete decode rejects truncated or corrupt encoded frames.
        subprocess.run(["ffmpeg","-v","error","-xerror","-i",str(path),"-f","null","-"],capture_output=True,check=True,timeout=120)
        return {"sha256":sha256(path.read_bytes()), "bytes":path.stat().st_size,"duration":round(duration,3)}
    except (ValueError, subprocess.SubprocessError, OSError, KeyError):
        return None

def retry(action, attempts=RETRIES):
    for n in range(attempts):
        try:
            return action()
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            if n+1==attempts:
                raise
            print(f"Retry {n+1}/{attempts-1}: {type(e).__name__}",file=sys.stderr)
            time.sleep(1)

class Piper:
    def __init__(self, root):
        self.voice_dir = root/".voice-cache"
        self.model = self.voice_dir/(VOICE+".onnx")
        self.config = self.voice_dir/(VOICE+".onnx.json")
    def initialize(self):
        self.voice_dir.mkdir(exist_ok=True)
        for url,path in [(BASE,self.model),(BASE+".json",self.config)]:
            if path.is_file() and path.stat().st_size>100:
                continue
            tmp=path.with_suffix(".download")
            try:
                urllib.request.urlretrieve(url,tmp)
                if tmp.stat().st_size<100: raise RuntimeError("Incomplete Piper model download")
                os.replace(tmp,path)
            finally:
                tmp.unlink(missing_ok=True)
    def __call__(self, text, mp3):
        self.initialize()
        wav=mp3.with_suffix(".wav")
        try:
            subprocess.run(["piper","--model",str(self.model),"--config",str(self.config),"--output_file",str(wav)],input=text,text=True,check=True,timeout=600)
            subprocess.run(["ffmpeg","-y","-loglevel","error","-i",str(wav),"-codec:a","libmp3lame","-b:a","64k",str(mp3)],check=True,timeout=120)
        finally:
            wav.unlink(missing_ok=True)

def concat(parts, target):
    playlist=target.with_suffix(".txt")
    try:
        playlist.write_text("".join(f"file '{path.name}'\n" for path in parts),encoding="utf-8")
        subprocess.run(["ffmpeg","-y","-loglevel","error","-f","concat","-safe","0","-i",str(playlist),"-c","copy",str(target)],check=True,timeout=120)
    finally:
        playlist.unlink(missing_ok=True)

def produce(target, action, validate=lambda info: True):
    """Write to a temporary path; never replace working audio with corrupt output."""
    fd,temp = tempfile.mkstemp(prefix=".audio-",suffix=".mp3",dir=target.parent)
    os.close(fd)
    tmp=Path(temp)
    try:
        def attempt():
            tmp.unlink(missing_ok=True)
            action(tmp)
            info=probe(tmp)
            if not info or not validate(info): raise RuntimeError("Generated MP3 did not pass verification")
            return info
        info=retry(attempt)
        os.replace(tmp,target)
        return info
    finally:
        tmp.unlink(missing_ok=True)

def ready_existing(path, previous, fingerprint, adopt=False):
    if not adopt and (previous.get("state")!="ready" or previous.get("source_sha256")!=fingerprint):
        return None
    info=probe(path)
    if not info: return None
    if not adopt and previous.get("sha256")!=info["sha256"]:
        return None
    return {"state":"ready","source_sha256":fingerprint,**info,**({"legacy_verified":True} if adopt or previous.get("legacy_verified") else {})}

def error_asset(fingerprint, reason):
    # Stable, safe error category only; do not publish private paths or raw logs.
    return {"state":"error","source_sha256":fingerprint,"reason":reason}

def process_issue(root, issue, synth):
    issue_id=issue["id"]
    out=root/"audio"/issue_id
    out.mkdir(parents=True,exist_ok=True)
    previous=status_file(out)
    prev_assets=previous.get("assets",{})
    legacy=not (out/"status.json").exists()  # Existing historically published MP3s may be adopted once after verification.
    assets={}
    manifest={"version":1,"issue_id":issue_id,"source_sha256":sha256(issue["text"]),"voice":VOICE,"assets":assets}
    old_voice=previous.get("voice")
    for n in range(1,7):
        key=f"kapitel-{n}.mp3"
        target=out/key
        text=speech_text(issue["parts"][n]["body"])
        fingerprint=sha256((VOICE+"\0"+text).encode("utf-8"))
        prior=prev_assets.get(key,{})
        ready=ready_existing(target,prior,fingerprint,adopt=legacy and target.is_file()) if (legacy or old_voice==VOICE) else None
        if ready:
            assets[key]=ready
            print(f"Verified existing {issue_id}/{key}")
            continue
        try:
            info=produce(target,lambda tmp: synth(text,tmp))
            assets[key]={"state":"ready","source_sha256":fingerprint,**info}
            print(f"Generated {issue_id}/{key}")
        except (OSError,RuntimeError,subprocess.SubprocessError) as e:
            assets[key]=error_asset(fingerprint,"generation_failed")
            print(f"Audio failed {issue_id}/{key}: {e}",file=sys.stderr)
    key="gesamtausgabe.mp3"
    full=out/key
    if all(assets[f"kapitel-{n}.mp3"]["state"]=="ready" for n in range(1,7)):
        # Full recording fingerprint includes actual verified component bytes in playback order.
        fingerprint=sha256(("concat-v1\0"+"\0".join(assets[f"kapitel-{n}.mp3"]["sha256"] for n in range(1,7))).encode("ascii"))
        prior=prev_assets.get(key,{})
        # On migration only, adopt the old concatenation when all 6 chapters were also adopted.
        adopt_full=legacy and full.is_file() and all(assets[f"kapitel-{n}.mp3"].get("legacy_verified") for n in range(1,7))
        ready=ready_existing(full,prior,fingerprint,adopt=adopt_full)
        expected_duration=sum(assets[f"kapitel-{n}.mp3"]["duration"] for n in range(1,7))
        if ready and abs(ready["duration"]-expected_duration)>max(2,expected_duration*.02):
            ready=None
        if ready:
            assets[key]=ready
        else:
            try:
                info=produce(full,lambda tmp: concat([out/f"kapitel-{n}.mp3" for n in range(1,7)],tmp),lambda info: abs(info["duration"]-expected_duration)<=max(2,expected_duration*.02))
                assets[key]={"state":"ready","source_sha256":fingerprint,**info}
                print(f"Generated full audio {issue_id}")
            except (OSError,RuntimeError,subprocess.SubprocessError) as e:
                assets[key]=error_asset(fingerprint,"concatenation_failed")
                print(f"Audio failed {issue_id}/{key}: {e}",file=sys.stderr)
    else:
        assets[key]={"state":"pending","reason":"waiting_for_chapters"}
    manifest["state"]="ready" if all(a["state"]=="ready" for a in assets.values()) else "error" if any(a["state"]=="error" for a in assets.values()) else "pending"
    write_json(out/"status.json",manifest)
    return manifest

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=ROOT)
    parser.add_argument("--issue",help="Retry just one indexed issue (default: all indexed issues)")
    args=parser.parse_args(argv)
    root=args.root.resolve()
    try:
        issues, errors=inspect_index(root)
    except (OSError,ValueError) as e:
        print(f"Index validation failed: {e}",file=sys.stderr)
        return 1
    for e in errors: print(f"Text validation: {e}",file=sys.stderr)
    results=[]
    for issue in issues:
        if args.issue and issue["id"]!=args.issue: continue
        result=process_issue(root,issue,Piper(root))
        results.append({"id":issue["id"],"state":result["state"]})
    print(json.dumps(results,ensure_ascii=False))
    if args.issue and not results:
        print("Requested issue not valid/indexed",file=sys.stderr)
    return int(bool(errors) or not results or any(r["state"]!="ready" for r in results))

if __name__=="__main__":
    sys.exit(main())
