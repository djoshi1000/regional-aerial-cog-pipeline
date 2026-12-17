"""Independent AzCopy delivery. Never overwrites remote blobs or deletes local payloads."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import base64
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import time
from urllib.parse import quote
from .engine import load, save, sig, now, write_csv
from .config import azure_destination, need
from .cli import exclusive_lock
from .inventory import validate_manifest

def azcmd(exe,*args):
    r=subprocess.run([exe,*args],capture_output=True,text=True,encoding="utf-8",errors="replace")
    if r.returncode:
        raise RuntimeError("AzCopy failed: "+(r.stdout+"\n"+r.stderr)[-2500:])
    return r.stdout

def parse_listing(output):
    """Parse AzCopy 10 JSON line envelopes, retaining only flat TIFF objects."""
    result={}
    for line in output.splitlines():
        try: msg=json.loads(line)
        except ValueError: continue
        if msg.get("MessageType")!="ListObject": continue
        obj=msg["MessageContent"]
        if isinstance(obj,str): obj=json.loads(obj)
        name=obj["Path"]
        if "/" in name or "\\" in name or not name.lower().endswith((".tif",".tiff")): continue
        size=int(str(obj["ContentLength"]).replace(",",""))
        md5=obj.get("ContentMD5") or ""
        if isinstance(md5,list): md5=base64.b64encode(bytes(md5)).decode("ascii")
        need(name not in result,"Ambiguous duplicate blob listing: "+name)
        result[name]=(size,md5)
    return result

def remote(exe,dest):
    return parse_listing(azcmd(exe,"list",dest,"--properties=ContentMD5","--machine-readable","--output-type=json"))

def connection(c):
    az=c["azure"]
    exe=az.get("azcopy") or shutil.which("azcopy")
    need(exe and Path(exe).is_file(),"Configure azure.azcopy or add AzCopy to PATH")
    dest=azure_destination(az["destination"])
    return str(exe),dest

def list_inventory(c):
    exe,dest=connection(c)
    blobs=remote(exe,dest)
    path=Path(c["control_dir"])/"Azure_Inventory.csv"
    write_csv(path,[{"filename":k,"bytes":v[0],"content_md5":v[1]} for k,v in sorted(blobs.items())],
              ["filename","bytes","content_md5"])
    print(f"Azure TIFF count: {len(blobs)} | inventory: {path}")

def hash_file(p):
    sha,md5=hashlib.sha256(),hashlib.md5()
    with p.open("rb") as f:
        for chunk in iter(lambda:f.read(8*1024*1024),b""):
            sha.update(chunk); md5.update(chunk)
    return sha.hexdigest(),base64.b64encode(md5.digest()).decode("ascii")

def comparison(props,size,md5,allow_size):
    if props is None: return "MISSING"
    if props[0]!=size or (props[1] and props[1]!=md5): return "CONFLICT"
    if props[1]==md5: return "VERIFIED_SIZE_MD5"
    return "EXISTING_SIZE_ONLY" if allow_size else "UNVERIFIED_NO_MD5"

def last_receipt_matches(old, rec, url, props, allow_size):
    if not old or old.get("azure_url")!=url or old.get("sha256")!=rec["sha256"]: return False
    if props!=(old.get("bytes"),old.get("content_md5")): return False
    return old.get("status")=="VERIFIED_SIZE_MD5" or (allow_size and old.get("status") in ("EXISTING_SIZE_ONLY","SKIPPED_EXISTING_SIZE_MATCH"))

def collect(control,stage,dest,blobs,allow_size):
    """Reload manifest on every scan; only durable PASS records are eligible."""
    m=load(control/"Run_Manifest.json"); validate_manifest(m)
    need(Path(m["staging"]).resolve()==stage,"Staging path differs from manifest")
    journal=control/"Azure_Tile_Transfers"
    tasks=[]; counts={"qa_pass":0,"already_verified":0,"missing_local":0,"case_conflict":0}
    names={k.casefold():k for k in blobs}
    # More than one remote case variant is ambiguous, including exact match.
    case_counts={}
    for k in blobs: case_counts[k.casefold()]=case_counts.get(k.casefold(),0)+1
    for b in m["batches"]:
        bid=b["id"]; reg=control/"Batch_Registry"/(bid+".json")
        if not reg.is_file(): continue
        st=load(reg)
        need(st["id"]==bid,"Registry batch mismatch: "+bid)
        for tile,rec in st["records"].items():
            if tile not in b["tiles"] or rec.get("status")!="PASS": continue
            need(rec.get("tile")==tile and rec.get("batch")==bid,"Invalid QA record")
            filename=rec["file"]
            need(filename==Path(filename).name and filename==f"{tile}_RGB_Native_3857_JPEG85.tif","Invalid or unexpected TIFF filename")
            counts["qa_pass"]+=1
            url=dest+"/"+quote(filename,safe="")
            p=stage/bid/"COGs"/filename
            receipt=journal/(bid+"_"+tile+".json")
            props=blobs.get(filename)
            if case_counts.get(filename.casefold(),0)>1 or (filename.casefold() in names and props is None):
                counts["case_conflict"]+=1
                print("CASE COLLISION - no upload:",filename,flush=True); continue
            old=load(receipt) if receipt.exists() else None
            if last_receipt_matches(old,rec,url,props,allow_size) and (not p.exists() or sig(p)==rec["output_signature"]):
                counts["already_verified"]+=1; continue
            if not p.is_file():
                counts["missing_local"]+=1
                print("LOCAL TIFF MISSING - cannot verify:",filename,flush=True); continue
            tasks.append((p,rec,receipt,url,props))
    return tasks,counts

def send_one(exe,task,az):
    p,rec,receipt,url,props=task
    need(sig(p)==rec["output_signature"],"Local file changed since QA")
    sha,md5=hash_file(p); size=p.stat().st_size
    need(sha==rec["sha256"] and sig(p)==rec["output_signature"],"Local SHA-256 differs from QA")
    before=comparison(props,size,md5,az["allow_size_only_existing"])
    need(before not in ("CONFLICT","UNVERIFIED_NO_MD5"),"Existing blob differs or has no MD5; no overwrite")
    if before=="MISSING":
        print("UPLOADING:",p.name,flush=True)
        azcmd(exe,"copy",str(p),url,"--overwrite=false","--blob-type=BlockBlob","--put-md5",
              f"--put-blob-size-mb={az['put_blob_size_mib']}","--check-length=true","--output-type=json")
    return task, size, sha, md5, before

def uploader(c,once,limit,dry_run):
    exe,dest=connection(c); az=c["azure"]
    control,stage=Path(c["control_dir"]),Path(c["staging_dir"])
    journal=control/"Azure_Tile_Transfers"
    need((control/"Run_Manifest.json").is_file() and stage.is_dir(),"Start conversion first or restore the existing registry")
    with exclusive_lock(journal/"UPLOADER.lock"):
        # A control registry must not be accidentally sent to the wrong region.
        marker=journal/"Destination.json"
        if marker.exists(): need(load(marker)["destination"]==dest,"Azure destination differs from this registry's pinned destination. Review routing before changing.")
        elif not dry_run:
            # Detect any legacy receipt to a different destination before pinning.
            for rp in journal.glob("Batch_*.json"):
                old=load(rp)
                need(str(old.get("azure_url","")).startswith(dest+"/"),"Existing legacy receipt for a different destination; review routing.")
        blobs=remote(exe,dest)
        if not dry_run and not marker.exists(): save(marker,{"destination":dest,"pinned_at":now()})
        print("Azure destination:",dest,"\nLocal retention: ON | Overwrite: OFF | Full batch wait: OFF",flush=True)
        rotation=0
        while True:
            blobs=remote(exe,dest); tasks,counts=collect(control,stage,dest,blobs,az["allow_size_only_existing"])
            new_count=sum(t[4] is None for t in tasks)
            print(f"Azure TIFFs: {len(blobs)} | QA records: {counts['qa_pass']} | verified receipts: {counts['already_verified']} | new uploads: {new_count} | existing checks: {len(tasks)-new_count} | local missing: {counts['missing_local']} | case conflicts: {counts['case_conflict']}",flush=True)
            tasks.sort(key=lambda t: t[4] is not None)
            if limit: tasks=tasks[:limit]
            elif not once and not dry_run and tasks:
                window=max(1,az["workers"]*2)
                # Prefer new blobs, then rotate through unresolved existing checks.
                pending=[t for t in tasks if t[4] is None]
                checks=[t for t in tasks if t[4] is not None]
                if checks:
                    offset=rotation % len(checks); checks=checks[offset:]+checks[:offset]
                tasks=(pending+checks)[:window]
                rotation+=max(1,window-len(pending))
            if dry_run:
                for p,_,_,_,props in tasks: print("NEW" if props is None else "CHECK_EXISTING",p.name)
                print("Dry run: no TIFF uploads or verification receipts written.")
                return int(bool(counts["missing_local"] or counts["case_conflict"]))
            errors=counts["missing_local"]+counts["case_conflict"]
            prepared=[]
            with ThreadPoolExecutor(max_workers=az["workers"]) as pool:
                futures={pool.submit(send_one,exe,t,az):t for t in tasks}
                for f in as_completed(futures):
                    try: prepared.append(f.result())
                    except Exception as exc:
                        errors+=1; print("NOT VERIFIED:",futures[f][0].name,str(exc),flush=True)
            # One fresh list per wave; no repeated full-container listing per file.
            if prepared:
                verified=remote(exe,dest)
                for task,size,sha,md5,before in prepared:
                    p,rec,receipt,url,_=task
                    try:
                        props=verified.get(p.name)
                        result=comparison(props,size,md5,az["allow_size_only_existing"] and before!="MISSING")
                        need(result in ("VERIFIED_SIZE_MD5","EXISTING_SIZE_ONLY"),"Post-transfer verification failed: "+result)
                        need(sig(p)==rec["output_signature"],"Local TIFF changed during transfer")
                        save(receipt,{"batch":rec["batch"],"tile":rec["tile"],"filename":p.name,
                             "azure_url":url,"bytes":size,"sha256":sha,"content_md5":props[1],
                             "checked_at_utc":now(),"status":result})
                        print(result,p.name,flush=True)
                    except Exception as exc:
                        errors+=1; print("NOT VERIFIED:",p.name,str(exc),flush=True)
            if once: return int(bool(errors))
            # A persistent collision is reported, not overwritten. Poll again for newer tiles.
            time.sleep(az["poll_seconds"])
