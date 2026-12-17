"""Command line entry point for discovery, conversion, status, transfer and upload."""
import argparse
from contextlib import contextmanager
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid
from . import engine as e
from .config import read_config, need
from .inventory import scan, assignments, validate_manifest

@contextmanager
def exclusive_lock(path):
    path.parent.mkdir(parents=True,exist_ok=True)
    try:
        fd=os.open(str(path),os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    except FileExistsError as exc:
        raise RuntimeError(f"Lock exists: {path}. Stop old controller/workers and verify they are no longer running before removing a stale lock.") from exc
    try:
        with os.fdopen(fd,"w") as f: f.write(f"{os.getpid()} {e.now()}\n")
        yield
    finally:
        path.unlink(missing_ok=True)

def configure(c):
    for key,val in {
        "TILES_PER_BATCH":c["batch_size"],"WORKERS":c["workers"],"THREADS":c["threads_per_worker"],
        "MAX_UNTRANSFERRED_BATCHES":c["max_untransferred_batches"],"MIN_FREE_GIB":c["min_free_gib"],
        "TEMP_GIB_PER_WORKER":c["temporary_gib_per_worker"],"EST_COG_GIB_PER_TILE":c["estimated_cog_gib_per_tile"],
        "WAIT_SECONDS":c["poll_seconds"],"CACHE_GIB":c["cache_gib_per_worker"],
        "WARP_MEMORY_MB":c["warp_memory_mib"],"WAIT_FOR_SPACE":c["wait_for_space"]
    }.items(): setattr(e,key,val)

def check_gdal(c):
    from osgeo import gdal, osr
    gdal.UseExceptions()
    drivers={"COG","GTiff"}|({"MrSID"} if ".sid" in c["source_extensions"] else set())
    for d in sorted(drivers): need(gdal.GetDriverByName(d) is not None,f"GDAL {d} driver missing; use the approved ArcGIS Pro Python environment.")
    return gdal,osr

def worker_env(c):
    # Embedded ArcGIS notebooks can report ArcGISPro.exe instead of python.exe.
    py=Path(sys.prefix)/"python.exe" if os.name=="nt" else Path(sys.executable)
    if not py.is_file(): py=Path(sys.executable)
    need(py.is_file() and py.name.lower()!="arcgispro.exe","Use the ArcGIS Pro Python Command Prompt or python.exe in the approved environment")
    env=os.environ.copy()
    env["PATH"]=os.pathsep.join([str(py.parent),str(py.parent/"Library"/"bin"),str(py.parent/"Scripts"),env.get("PATH","")])
    worker=Path(__file__).with_name("worker.py")
    return py,env,worker

def inventory_report(c,previous):
    additions,rows,conflicts=scan(c,previous)
    target=Path(c["control_dir"])/"Source_Inventory.csv"
    e.write_csv(target,rows,["tile","path","status","selected_or_registered_path","same_size"])
    print("Discovered files:",len(rows),"| new unique tiles:",len(additions),"| existing registered:",len(previous),flush=True)
    for k,n in sorted(Counter(r["status"] for r in rows).items()): print(f"  {k}: {n}",flush=True)
    print("Inventory report:",target,flush=True)
    return additions,conflicts

def run_conversion(c,append=False,max_batches=0):
    gdal,osr=check_gdal(c)
    configure(c)
    stage,control=Path(c["staging_dir"]),Path(c["control_dir"])
    stage.mkdir(parents=True,exist_ok=True); control.mkdir(parents=True,exist_ok=True)
    with exclusive_lock(control/"RUNNING.lock"):
        mp=control/"Run_Manifest.json"
        new=not mp.exists()
        if new:
            need(not any(stage.glob("Batch_*")) and not any((control/"Batch_Registry").glob("Batch_*")),"Existing batch folders/records without manifest; restore original registry or use new directories.")
            additions,conflicts=inventory_report(c,[])
            need(not conflicts,"Duplicate name conflicts. Review Source_Inventory.csv before processing.")
            ref=Path(c.get("reference_raster") or additions[0]["path"])
            need(ref.is_file(),"Reference raster missing")
            pixel,inches=e.reference_info(gdal,osr,ref)
            import math
            need(math.isclose(inches,c["expected_native_inches"],rel_tol=.01),f"Reference resolution {inches:.5f} inches does not match expectation")
            cfg={"epsg":3857,"pixel_m":pixel,"native_inches":inches,"reference":str(ref),"reference_signature":e.sig(ref),
                 "quality":85,"resampling":"cubic","source_overviews":"NONE","overview_resampling":"AVERAGE","block":512,"gdal":gdal.VersionInfo("--version")}
            m={"title":c["collection_title"],"source":c["source_dirs"][0],"source_dirs":c["source_dirs"],"staging":str(stage),
               "tiles_per_batch":c["batch_size"],"imagery":cfg,"inventory":additions,
               "batches":assignments(additions,c["batch_size"]),"created_at":e.now()}
        else:
            m=e.load(mp); cfg=m["imagery"]; validate_manifest(m)
            import math
            need(Path(m["staging"]).resolve()==stage,"Staging path differs from manifest")
            need(m["tiles_per_batch"]==c["batch_size"],"Batch size is frozen; use original value")
            need(cfg["epsg"]==3857 and cfg["quality"]==85 and cfg["resampling"]=="cubic" and cfg["block"]==512
                 and cfg["gdal"]==gdal.VersionInfo("--version") and math.isclose(cfg["native_inches"],c["expected_native_inches"],rel_tol=.01),
                 "Frozen imagery settings/GDAL differ from current environment. Use original environment or a separate collection.")
            if append:
                additions,conflicts=inventory_report(c,m["inventory"])
                need(not conflicts,"Duplicate name conflicts; fix Source_Inventory.csv first")
                if additions:
                    start=max(int(b["id"][6:]) for b in m["batches"])+1
                    batches=assignments(additions,c["batch_size"],start)
                    for b in batches:
                        need(not (stage/b["id"]).exists() and not (control/"Batch_Registry"/(b["id"]+".json")).exists(),"Orphan batch path: "+b["id"])
                    # Save an immutable copy before replacing the manifest.
                    shutil.copy2(mp,control/("Run_Manifest_before_append_"+uuid.uuid4().hex[:10]+".json"))
                    m["inventory"].extend(additions); m["batches"].extend(batches)
                    m.setdefault("source_extensions",[]).append({"source_dirs":c["source_dirs"],"added":len(additions),"at":e.now()})
                    new=True
            else:
                print("Resuming existing manifest. Use --append to discover additional source tiles.",flush=True)
        validate_manifest(m)
        if new: e.save(mp,m)
        py,env,worker=worker_env(c)
        probe=subprocess.run([str(py),str(worker),"--probe"],env=env,capture_output=True,text=True,timeout=120)
        need(probe.returncode==0 and probe.stdout.strip().splitlines() and probe.stdout.strip().splitlines()[-1]==cfg["gdal"],
             "Worker environment check failed: "+probe.stderr)
        print(f"{len(m['inventory'])} tiles / {len(m['batches'])} batches | {c['workers']} workers x {c['threads_per_worker']} threads | {cfg['pixel_m']:.12f} m | cubic / JPEG85",flush=True)
        print("Staging:",stage,"\nControl:",control,flush=True)
        ctrl=e.Controller(control,stage,m,py,env,worker)
        # A resumed incomplete batch may not use a new source path; preserve earlier assignments.
        for b in ctrl.batches:
            if ctrl.states[b["id"]]["state"] in ("READY_FOR_TRANSFER","TRANSFER_CONFIRMED"): continue
            for tile in b["tiles"]:
                entry=ctrl.inputs[tile]; p=Path(entry["path"])
                need(p.is_file() and e.sig(p)==entry["signature"],f"Unfinished source unavailable or changed: {p}")
        try:
            ctrl.export_registry()
            ctrl.run(max_batches=max_batches)
        finally:
            ctrl.stop_workers()

def status(c):
    control=Path(c["control_dir"]); stage=Path(c["staging_dir"])
    m=e.load(control/"Run_Manifest.json")
    validate_manifest(m)
    totals=Counter()
    for b in m["batches"]:
        p=control/"Batch_Registry"/(b["id"]+".json")
        s=e.load(p) if p.exists() else {"state":"PENDING","records":{}}
        n=sum(r.get("status")=="PASS" for r in s["records"].values())
        totals["qa_pass"]+=n; totals[s["state"]]+=1
        print(f"{b['id']:12} {s['state']:23} {n:3}/{len(b['tiles']):3} | local folder: {(stage/b['id']).is_dir()}")
    print(f"QA-passed tiles: {totals['qa_pass']} / {len(m['inventory'])}")
    print("Batch states:",{k:v for k,v in totals.items() if k!="qa_pass"})
    receipts=Counter()
    for rp in (control/"Azure_Tile_Transfers").glob("Batch_*.json"):
        receipts[load(rp).get("status","UNKNOWN")]+=1
    print("Saved Azure receipt counts (not a live check):",dict(receipts))
    if stage.exists(): print(f"Free staging storage: {shutil.disk_usage(stage).free/e.GIB:.2f} GiB")
    # Transfer confirmation is full-package confirmation, not TIFF-only Azure verification.

def doctor(c):
    gdal,_=check_gdal(c)
    print("Python:",sys.version.split()[0],"| interpreter:",sys.executable)
    print("GDAL:",gdal.VersionInfo("--version"))
    print("MrSID driver:",bool(gdal.GetDriverByName("MrSID")),"| COG driver:",bool(gdal.GetDriverByName("COG")))
    py,env,worker=worker_env(c)
    r=subprocess.run([str(py),str(worker),"--probe"],capture_output=True,text=True,timeout=120,env=env)
    need(r.returncode==0 and r.stdout.strip().splitlines() and r.stdout.strip().splitlines()[-1]==gdal.VersionInfo("--version"),"Worker check failed: "+r.stderr)
    for d in c["source_dirs"]:
        print("Source",d,"exists:",Path(d).is_dir())
        need(Path(d).is_dir(),"Source directory unavailable: "+d)
    exe=c["azure"].get("azcopy") or shutil.which("azcopy") or ""
    print("AzCopy:",exe or "not configured (optional for conversion)")
    print("Environment checks passed; run inventory and a small pilot next.")

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",default="config.json",help="Path to private JSON configuration")
    sub=p.add_subparsers(dest="command",required=True)
    sub.add_parser("doctor")
    sub.add_parser("inventory")
    sub.add_parser("status")
    convert=sub.add_parser("convert")
    convert.add_argument("--append",action="store_true",help="Discover new names and keep previous assignments")
    convert.add_argument("--max-batches",type=int,default=0,help="Maximum unfinished batches to process; 0 = all")
    upload=sub.add_parser("upload")
    upload.add_argument("--once",action="store_true",help="One scan only")
    upload.add_argument("--limit",type=int,default=0,help="Maximum checks/uploads in a scan; 0 = all")
    upload.add_argument("--dry-run",action="store_true",help="List candidates, no upload or receipts; one scan")
    sub.add_parser("azure-inventory")
    verify=sub.add_parser("verify-copy")
    verify.add_argument("batch"); verify.add_argument("destination")
    args=p.parse_args(argv)
    try:
        c=read_config(args.config)
        if args.command=="doctor": doctor(c)
        elif args.command=="status": status(c)
        elif args.command=="inventory":
            mp=Path(c["control_dir"])/"Run_Manifest.json"
            _,conflicts=inventory_report(c,e.load(mp)["inventory"] if mp.exists() else [])
            if conflicts: raise RuntimeError("Inventory has unresolved duplicate conflicts")
        elif args.command=="convert":
            need(args.max_batches>=0,"--max-batches must be nonnegative")
            run_conversion(c,args.append,args.max_batches)
        elif args.command in ("upload","azure-inventory"):
            from .azure import uploader,list_inventory
            if args.command=="azure-inventory": list_inventory(c)
            else:
                need(args.limit>=0,"--limit must be nonnegative")
                return uploader(c,args.once,args.limit,args.dry_run)
        elif args.command=="verify-copy":
            e.verify_local_copy(c["control_dir"],args.batch,args.destination)
        return 0
    except KeyboardInterrupt:
        print("\nStopped. Completed outputs and registry retained; inspect status before restarting.",file=sys.stderr)
        return 130
    except Exception as exc:
        print("ERROR:",exc,file=sys.stderr)
        return 1

if __name__=="__main__": sys.exit(main())
