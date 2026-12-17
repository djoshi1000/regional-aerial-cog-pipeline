"""Simulated Azure uploader test; never invokes live AzCopy."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from cog_pipeline.azure import hash_file, uploader
from cog_pipeline.engine import save, sig, load

class AzureWorkflowTest(unittest.TestCase):
    def test_upload_resume_and_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); stage=root/"stage"; control=root/"control"
            bid="Batch_0001"; tile="tile001"
            name=tile+"_RGB_Native_3857_JPEG85.tif"
            p=stage/bid/"COGs"/name; p.parent.mkdir(parents=True); p.write_bytes(b"test image data")
            sha,md5=hash_file(p)
            rec={"tile":tile,"batch":bid,"status":"PASS","file":name,"sha256":sha,"output_signature":sig(p)}
            save(control/"Run_Manifest.json",{"staging":str(stage),"tiles_per_batch":100,"inventory":[{"tile":tile}],"batches":[{"id":bid,"tiles":[tile]}]})
            save(control/"Batch_Registry"/(bid+".json"),{"id":bid,"state":"PROCESSING","records":{tile:rec}})
            config={"stage":str(stage),"staging_dir":str(stage),"control_dir":str(control),"azure":{
                "destination":"https://exampleaccount.blob.core.windows.net/imagery/pilot",
                "workers":1,"poll_seconds":1,"allow_size_only_existing":False,"put_blob_size_mib":256}}
            remote={}; copies=[]
            def fake_copy(exe,*args):
                self.assertEqual(args[0],"copy")
                self.assertIn("--overwrite=false",args)
                self.assertIn("--put-md5",args)
                copies.append(args); remote[name]=(p.stat().st_size,md5)
                return ""
            with patch("cog_pipeline.azure.connection",return_value=("not-a-real-azcopy",config["azure"]["destination"])), \
                 patch("cog_pipeline.azure.remote",side_effect=lambda *args:dict(remote)), \
                 patch("cog_pipeline.azure.azcmd",side_effect=fake_copy):
                self.assertEqual(uploader(config,True,1,True),0)
                self.assertEqual(copies,[])
                self.assertEqual(uploader(config,True,1,False),0)
                self.assertEqual(len(copies),1)
                receipt=control/"Azure_Tile_Transfers"/(bid+"_"+tile+".json")
                self.assertEqual(load(receipt)["status"],"VERIFIED_SIZE_MD5")
                self.assertEqual(uploader(config,True,1,False),0)
                self.assertEqual(len(copies),1)
                remote[name]=(999,"different")
                self.assertEqual(uploader(config,True,1,False),1)
                self.assertEqual(len(copies),1)
                self.assertTrue(p.exists())
