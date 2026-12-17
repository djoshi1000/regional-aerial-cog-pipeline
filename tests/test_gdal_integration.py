"""Optional real GDAL smoke test, no licensed SID imagery or Azure required."""
import json
from pathlib import Path
import tempfile
import unittest
from cog_pipeline.cli import main
try:
    from osgeo import gdal, osr
    import numpy as np
    HAS_GDAL=bool(gdal.GetDriverByName("COG"))
except ImportError:
    HAS_GDAL=False

@unittest.skipUnless(HAS_GDAL,"GDAL/NumPy with COG driver not installed")
class GDALIntegration(unittest.TestCase):
    def test_conversion_resume_and_append(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            src=root/"source"; src.mkdir()
            def make_source(name,x):
                p=src/(name+".tif")
                ds=gdal.GetDriverByName("GTiff").Create(str(p),768,768,3,gdal.GDT_Byte)
                crs=osr.SpatialReference(); crs.ImportFromEPSG(32615)
                ds.SetProjection(crs.ExportToWkt()); ds.SetGeoTransform([x,.1524,0,3300000,0,-.1524])
                vals=np.indices((768,768)).sum(axis=0).astype("uint8")
                for i,ci in enumerate([gdal.GCI_RedBand,gdal.GCI_GreenBand,gdal.GCI_BlueBand],1):
                    b=ds.GetRasterBand(i); b.SetColorInterpretation(ci); b.WriteArray(vals+i*20); b=None
                ds=None
                (src/(name+".xml")).write_text("<metadata>synthetic example</metadata>")
                return p
            s=make_source("tile001",300000); original=s.read_bytes()
            cfg=json.loads((Path(__file__).parents[1]/"config.example.json").read_text())
            cfg.update(source_dirs=[str(src)],source_extensions=[".tif"],staging_dir=str(root/"stage"),
                       control_dir=str(root/"control"),batch_size=1,workers=1,threads_per_worker=1,
                       cache_gib_per_worker=.05,warp_memory_mib=64,min_free_gib=0,temporary_gib_per_worker=.01,
                       estimated_cog_gib_per_tile=.01,wait_for_space=False,poll_seconds=1)
            p=root/"config.json"; p.write_text(json.dumps(cfg))
            args=["--config",str(p)]
            self.assertEqual(main(args+["doctor"]),0)
            self.assertEqual(main(args+["convert"]),0)
            batch=root/"stage"/"Batch_0001"
            f=batch/"COGs"/"tile001_RGB_Native_3857_JPEG85.tif"
            self.assertTrue(f.exists()); before=f.read_bytes()
            meta=json.loads((batch/"Metadata"/"tile001.json").read_text())
            self.assertEqual(meta["status"],"PASS"); self.assertGreater(meta["overviews"],0)
            self.assertEqual(meta["bands"],3); self.assertEqual(meta["epsg"],3857)
            self.assertEqual(s.read_bytes(),original)
            self.assertTrue((batch/"Metadata"/"tile001_Source_Metadata"/"tile001.xml").exists())
            self.assertEqual(main(args+["convert"]),0); self.assertEqual(f.read_bytes(),before)
            # Simulate interruption after tile publication but before batch completion.
            reg=root/"control"/"Batch_Registry"/"Batch_0001.json"
            state=json.loads(reg.read_text()); state["state"]="PROCESSING"
            reg.write_text(json.dumps(state)); (batch/"READY_FOR_TRANSFER.txt").unlink()
            self.assertEqual(main(args+["convert"]),0)
            self.assertEqual(f.read_bytes(),before)
            self.assertTrue(json.loads((batch/"Metadata"/"tile001.json").read_text())["resumed"])
            make_source("tile002",300117.0432)
            self.assertEqual(main(args+["convert","--append"]),0)
            self.assertTrue((root/"stage"/"Batch_0002"/"COGs"/"tile002_RGB_Native_3857_JPEG85.tif").exists())
            self.assertEqual(f.read_bytes(),before)
            self.assertEqual(main(args+["status"]),0)
            self.assertEqual(main(args+["verify-copy","Batch_0001",str(batch)]),0)
