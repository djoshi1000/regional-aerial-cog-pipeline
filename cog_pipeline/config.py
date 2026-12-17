"""Configuration validation. Credentials are never accepted as configuration."""
from pathlib import Path
import json
import os
from urllib.parse import urlsplit

def need(condition, message):
    if not condition:
        raise ValueError(message)

def positive(value, name, integer=False, zero=False):
    import math
    need(type(value) in ((int,) if integer else (int, float)) and math.isfinite(value)
         and (value >= 0 if zero else value > 0), f"Invalid {name}: {value!r}")

def azure_destination(value):
    u = urlsplit(value)
    need(u.scheme == "https" and u.hostname and u.hostname.endswith(".blob.core.windows.net")
         and u.netloc == u.hostname and not u.query and not u.fragment
         and len([p for p in u.path.split("/") if p]) >= 2
         and all(p not in (".", "..") for p in u.path.split("/")),
         "Set azure.destination to a credential-free HTTPS Azure blob container plus collection prefix.")
    return value.rstrip("/")

def read_config(filename):
    p = Path(filename).resolve()
    data = json.loads(p.read_text(encoding="utf-8-sig"))
    def path(value):
        return str((p.parent / Path(os.path.expandvars(value)).expanduser()).resolve())
    need(isinstance(data["source_dirs"], list) and data["source_dirs"], "source_dirs must be a nonempty list")
    data["source_dirs"] = [path(s) for s in data["source_dirs"]]
    for k in ("staging_dir", "control_dir"):
        data[k] = path(data[k])
    if data.get("reference_raster"):
        data["reference_raster"] = path(data["reference_raster"])
    dirs = [Path(x) for x in data["source_dirs"] + [data["staging_dir"], data["control_dir"]]]
    for i,a in enumerate(dirs):
        for b in dirs[i+1:]:
            need(a != b and a not in b.parents and b not in a.parents,
                 f"Source, staging, control and source roots must be separate: {a} / {b}")
    need(set(data["source_extensions"]) <= {".sid", ".tif", ".tiff"} and data["source_extensions"],
         "source_extensions must contain .sid, .tif and/or .tiff")
    for k in ("batch_size","workers","threads_per_worker","warp_memory_mib","poll_seconds","max_untransferred_batches"):
        positive(data[k],k,integer=True)
    for k in ("cache_gib_per_worker","temporary_gib_per_worker","estimated_cog_gib_per_tile","expected_native_inches"):
        positive(data[k],k)
    positive(data["min_free_gib"],"min_free_gib",zero=True)
    need(type(data["wait_for_space"]) is bool, "wait_for_space must be true or false")
    need(data["duplicate_policy"] in ("error","identical","first"), "Invalid duplicate_policy")
    need(data["registered_name_policy"] in ("skip","error"), "Invalid registered_name_policy")
    az=data["azure"]
    if az.get("destination"): az["destination"]=azure_destination(az["destination"])
    for k in ("workers","poll_seconds","put_blob_size_mib"): positive(az[k],"azure."+k,integer=True)
    need(type(az["allow_size_only_existing"]) is bool, "allow_size_only_existing must be boolean")
    if az.get("azcopy"): az["azcopy"]=path(az["azcopy"])
    return data
