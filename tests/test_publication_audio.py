import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from validate_publication import chapter_parts, inspect_index, verify_live, FILES
from generate_audio import process_issue, probe

class PublicationAudioTest(unittest.TestCase):
    issue_id="2026-12-28"
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        (self.root/"briefings").mkdir()
        (self.root/"data").mkdir()
        self.source=self.root/"briefings"/f"{self.issue_id}.md"
        self.meta=self.root/"briefings"/f"{self.issue_id}.json"
        self.index=self.root/"data/issues.json"
        self.meta.write_text(json.dumps({"id":self.issue_id,"date":self.issue_id,"title":"Test fixture","test":False,"markdown_path":f"briefings/{self.issue_id}.md","chapters":[f"{i}. Chapter {i}" for i in range(1,7)],"status":"complete"}))
        self.row={"id":self.issue_id,"metadata":f"briefings/{self.issue_id}.json"}
        self.index.write_text(json.dumps({"issues":[self.row]}))
        self.source.write_text("# Test issue\n"+"".join(f"\n## {n}. Chapter {n}\n\nTest chapter body {n}.\n" for n in range(1,7))+"\n### Muhtasari kwa Kiswahili rahisi\n\n| Kiswahili | Deutsch |\n| jambo | Sache |\n")
        self.calls=[]
        self.error_on=None
        self.out=self.root/"audio"/self.issue_id
    def tearDown(self): self.temp.cleanup()
    def read(self):
        issues,errors=inspect_index(self.root)
        self.assertEqual(errors,[])
        return issues[0]
    def synth(self,text,target):
        self.calls.append(text)
        if self.error_on and self.error_on in text:
            raise RuntimeError("fixture simulated synth error")
        # Original neutral silence fixture; no external TTS/paid service.
        duration=0.55 if "CHANGED" in text else 0.4
        subprocess.run(["ffmpeg","-v","error","-y","-f","lavfi","-i","anullsrc=r=22050:cl=mono","-t",str(duration),"-codec:a","libmp3lame","-b:a","64k",str(target)],check=True)
    def test_validation_missing_and_duplicate(self):
        issue=self.read()
        self.assertEqual(len(issue["parts"]),6)
        self.assertNotIn("Muhtasari",issue["parts"][6]["body"])
        # Robust live verification uses actual bytes and flags missing audio separately.
        def fetch(url):
            relative=url.split("site.invalid/")[1]
            return (self.root/relative).read_bytes()
        results=verify_live(self.root,[issue],"https://site.invalid",self.issue_id,True,fetch)
        self.assertEqual(results["data/issues.json"]["state"],"ready")
        self.assertEqual(results[f"audio/{self.issue_id}/kapitel-1.mp3"]["state"],"pending")
        self.index.write_text(json.dumps({"issues":[self.row,self.row]}))
        self.assertTrue(inspect_index(self.root)[1])
        self.index.write_text(json.dumps({"issues":[self.row]}))
        self.source.write_text(self.source.read_text().replace("## 6. Chapter 6","## 5. Chapter 6"))
        self.assertTrue(inspect_index(self.root)[1])
        self.source.unlink()
        self.assertTrue(inspect_index(self.root)[1])
    @patch("generate_audio.time.sleep",return_value=None)
    def test_partial_retry_and_idempotency(self,_):
        self.error_on="body 2."
        result=process_issue(self.root,self.read(),self.synth)
        self.assertEqual(result["state"],"error")
        self.assertEqual(result["assets"]["kapitel-2.mp3"]["state"],"error")
        self.assertEqual(result["assets"]["gesamtausgabe.mp3"]["state"],"pending")
        self.assertEqual(sum(x["state"]=="ready" for x in result["assets"].values()),5)
        self.error_on=None; self.calls=[]
        result=process_issue(self.root,self.read(),self.synth)
        self.assertEqual(result["state"],"ready")
        self.assertEqual(len(self.calls),1)
        self.assertIn("body 2.",self.calls[0])
        self.assertTrue(all(probe(self.out/name) for name in FILES))
        previous=(self.out/"status.json").read_bytes()
        self.calls=[]
        process_issue(self.root,self.read(),self.synth)
        self.assertEqual(self.calls,[])
        self.assertEqual((self.out/"status.json").read_bytes(),previous)
        # A changed chapter alone requires new synthesis; corresponding full track rebuilt.
        self.source.write_text(self.source.read_text().replace("body 3.","body 3. CHANGED"))
        old_full=probe(self.out/"gesamtausgabe.mp3")["sha256"]
        self.calls=[]
        process_issue(self.root,self.read(),self.synth)
        self.assertEqual(len(self.calls),1)
        self.assertIn("CHANGED",self.calls[0])
        self.assertNotEqual(probe(self.out/"gesamtausgabe.mp3")["sha256"],old_full)
        # Corruption is repaired, not accepted merely because a file exists.
        (self.out/"kapitel-5.mp3").write_bytes(b"trash")
        self.calls=[]
        process_issue(self.root,self.read(),self.synth)
        self.assertEqual(len(self.calls),1)
        self.assertIn("body 5.",self.calls[0])
        self.assertTrue(probe(self.out/"kapitel-5.mp3"))
    def test_legacy_audio_adoption(self):
        process_issue(self.root,self.read(),self.synth)
        (self.out/"status.json").unlink()
        self.calls=[]
        result=process_issue(self.root,self.read(),self.synth)
        self.assertEqual(self.calls,[])
        self.assertTrue(all(a.get("legacy_verified") for a in result["assets"].values()))

if __name__=="__main__":unittest.main()
