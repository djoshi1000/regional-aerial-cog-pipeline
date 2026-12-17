import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from cog_pipeline.config import read_config, azure_destination
from cog_pipeline.inventory import scan, assignments
from cog_pipeline.azure import parse_listing, comparison, last_receipt_matches
from cog_pipeline.engine import save, load
from cog_pipeline.cli import exclusive_lock

EXAMPLE=Path(__file__).resolve().parents[1]/"config.example.json"

class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.src=self.root/"source"; self.src.mkdir()
        self.c=json.loads(EXAMPLE.read_text())
        self.c.update(source_dirs=[str(self.src)],staging_dir=str(self.root/"stage"),control_dir=str(self.root/"control"))
    def tile(self,block,name,data=b"fake"):
        p=self.src/block/name; p.parent.mkdir(parents=True,exist_ok=True); p.write_bytes(data); return p
    def test_config(self):
        p=self.root/"config.json"; p.write_text(json.dumps(self.c))
        c=read_config(p); self.assertEqual(c["batch_size"],100)
        self.c["control_dir"]=str(self.src/"control")
        p.write_text(json.dumps(self.c))
        with self.assertRaises(ValueError): read_config(p)
    def test_recursive_batches(self):
        for i in range(205): self.tile("a/b",f"{i:04}.sid")
        entries,rows,conflicts=scan(self.c)
        self.assertFalse(conflicts); self.assertEqual(len(rows),205)
        self.assertEqual([len(b["tiles"]) for b in assignments(entries,100)],[100,100,5])
    def test_duplicates(self):
        self.tile("a","123.sid"); self.tile("b","123.SID",b"other")
        entries,_,conflicts=scan(self.c); self.assertEqual(conflicts,["123"])
        self.c["duplicate_policy"]="first"
        entries,rows,conflicts=scan(self.c); self.assertEqual(len(entries),1)
        self.assertTrue(any(r["status"]=="SKIP_FIRST_COPY_POLICY_UNVERIFIED" for r in rows))
        self.c["duplicate_policy"]="identical"
        _,_,conflicts=scan(self.c); self.assertTrue(conflicts)
        self.tile("b","123.SID")
        entries,rows,conflicts=scan(self.c); self.assertFalse(conflicts); self.assertEqual(len(entries),1)
    def test_existing_names(self):
        self.tile("a","123.sid")
        old,_,_=scan(self.c)
        self.tile("b","123.sid")
        self.tile("b","456.sid")
        additions,rows,conflicts=scan(self.c,old)
        self.assertFalse(conflicts); self.assertEqual([x["tile"] for x in additions],["456"])
        self.assertTrue(any(r["status"]=="SKIP_REGISTERED_NAME_UNVERIFIED" for r in rows))
        self.tile("a","123.sid",b"changed")
        _,_,conflicts=scan(self.c,old); self.assertTrue(conflicts)
    def test_azcopy_parser(self):
        line=lambda path,n,md5:json.dumps({"MessageType":"ListObject","MessageContent":json.dumps({"Path":path,"ContentLength":str(n),"ContentMD5":md5})})
        self.assertEqual(parse_listing("\n".join([line("1.tif",20,"abc"),line("child/2.tif",40,""),line("meta.json",2,"") ])),{"1.tif":(20,"abc")})
    def test_remote_comparison(self):
        self.assertEqual(comparison(None,20,"abc",False),"MISSING")
        self.assertEqual(comparison((20,"abc"),20,"abc",False),"VERIFIED_SIZE_MD5")
        self.assertEqual(comparison((20,""),20,"abc",False),"UNVERIFIED_NO_MD5")
        self.assertEqual(comparison((20,""),20,"abc",True),"EXISTING_SIZE_ONLY")
        self.assertEqual(comparison((21,"abc"),20,"abc",True),"CONFLICT")
        with self.assertRaises(ValueError): azure_destination("https://test.blob.core.windows.net/imagery/region?sig=secret")
    def test_lock(self):
        p=self.root/"lock"
        with exclusive_lock(p):
            self.assertTrue(p.exists())
            with self.assertRaises(RuntimeError):
                with exclusive_lock(p): pass
        self.assertFalse(p.exists())
    def test_atomic_json(self):
        p=self.root/"new"/"manifest.json"; save(p,{"x":1}); self.assertEqual(load(p),{"x":1})
        self.assertEqual(len(list(p.parent.iterdir())),1)

if __name__=="__main__": unittest.main()
