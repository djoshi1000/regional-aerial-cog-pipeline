"""Recursive discovery, explicit name collision decisions, append-only assignment."""
from collections import defaultdict
from pathlib import Path
import re
from .engine import sig, sha, write_csv, require

SIDECARS = (".xml",".txt",".prj",".sdw",".aux",".met",".json",".wld",".pdf",".imd",".tfw")

def scan(config, previous=()):
    known = {e["tile"].casefold():e for e in previous}
    require(len(known)==len(previous),"Duplicate names in existing manifest")
    candidates=defaultdict(list)
    for source in config["source_dirs"]:
        root=Path(source)
        require(root.is_dir(),f"Source not found: {root}")
        print(f"Scanning {root} recursively...",flush=True)
        files=sorted((p for p in root.rglob("*") if p.is_file()),key=lambda p:(str(p).casefold(),str(p)))
        side=defaultdict(list)
        for p in files:
            if p.name.lower().endswith(SIDECARS): side[p.parent].append(p)
        for p in files:
            if p.suffix.lower() not in config["source_extensions"]: continue
            require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*",p.stem) is not None,
                    "Unsupported tile name (use letters, digits, underscore, dot, hyphen): "+p.name)
            entry={"tile":p.stem,"path":str(p),"relative_path":root.name+"/"+p.relative_to(root).as_posix(),
                   "signature":sig(p),"sidecars":[{"path":str(q),"signature":sig(q)} for q in side[p.parent]
                       if q.name.lower().startswith(p.stem.lower()+".")]}
            candidates[p.stem.casefold()].append(entry)
    require(candidates,"No input raster found")
    rows=[]; additions=[]; conflicts=[]
    def report(e,status,prior=None):
        rows.append({"tile":e["tile"],"path":e["path"],"status":status,"selected_or_registered_path":prior["path"] if prior else "",
                     "same_size":e["signature"][0]==prior["signature"][0] if prior else ""})
    def fingerprint(e):
        return sha(e["path"]),sorted((Path(s["path"]).name.casefold(),sha(s["path"])) for s in e["sidecars"])
    for key, choices in sorted(candidates.items()):
        choices.sort(key=lambda e:(e["path"].casefold(),e["path"]))
        if key in known:
            old=known[key]
            for e in choices:
                same=e["path"]==old["path"] and e["signature"]==old["signature"] and e["sidecars"]==old["sidecars"]
                if same: report(e,"ALREADY_REGISTERED",old)
                elif e["path"]==old["path"] or config["registered_name_policy"]=="error":
                    conflicts.append(key); report(e,"REGISTERED_NAME_CONFLICT",old)
                else: report(e,"SKIP_REGISTERED_NAME_UNVERIFIED",old)
            continue
        first=choices[0]
        if len(choices)>1:
            policy=config["duplicate_policy"]
            if policy=="identical":
                print(f"Comparing duplicate {first['tile']} ({len(choices)} copies); hashing source and sidecars",flush=True)
                expected=fingerprint(first)
                matched=all(fingerprint(e)==expected for e in choices[1:])
            else: matched=False
            if policy=="error" or (policy=="identical" and not matched):
                conflicts.append(key)
                for e in choices: report(e,"AMBIGUOUS_DUPLICATE")
                continue
            for e in choices[1:]: report(e,"SKIP_IDENTICAL" if matched else "SKIP_FIRST_COPY_POLICY_UNVERIFIED",first)
        additions.append(first); report(first,"NEW_SELECTED")
    return additions,rows,conflicts

def assignments(entries, size, start=1):
    return [{"id":f"Batch_{start+i//size:04d}","tiles":[e["tile"] for e in entries[i:i+size]]}
            for i in range(0,len(entries),size)]

def validate_manifest(m):
    names=[e["tile"].casefold() for e in m["inventory"]]
    assigned=[t.casefold() for b in m["batches"] for t in b["tiles"]]
    ids=[b["id"] for b in m["batches"]]
    require(len(names)==len(set(names)) and sorted(names)==sorted(assigned),"Inconsistent tile assignments")
    require(len(ids)==len(set(ids)) and all(re.fullmatch(r"Batch_\d+",i) for i in ids),"Invalid batch IDs")
    require(all(0<len(b["tiles"])<=m["tiles_per_batch"] for b in m["batches"]),"Invalid batch size")
