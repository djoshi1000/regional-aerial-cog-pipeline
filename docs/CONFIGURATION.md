# Configuration reference

Make a private copy of `config.example.json` named `config.json`. All relative paths resolve against the directory containing that JSON, not the current shell working directory. Absolute Windows paths may use forward slashes. Path pairs must be separate and non-nested. Use readable source directories and writable staging/control drives.

| Key | Default/example | What it controls |
|---|---|---|
| collection_title | Regional aerial imagery | Local descriptive title embedded in the COG at creation; frozen in manifest |
| source_dirs | [D:/Imagery/MrSID] | One or more recursive scan roots; no overlapping roots |
| source_extensions | [".sid"] | Choose .sid for MrSID, .tif/.tiff for RGB TIFF; if both exist under one name, the duplicate policy applies |
| staging_dir | E:/COG_Staging | Large temporary and permanent output files; local or approved fast storage |
| control_dir | D:/COG_Control | Authoritative records, checksums, metadata summaries, logs; back up often |
| reference_raster | null | First selected input if null; otherwise specify an approved projected reference with matching GSD |
| expected_native_inches | 6 | Expected source pixel size in inches; validation tolerance 1%; change only for a different, separate resolution collection |
| batch_size | 100 | Unique names per batch; frozen once manifest exists |
| workers | 4 | Number of simultaneous tile conversion processes |
| threads_per_worker | 4 | GDAL thread requests for warp and compression; actual CPU use varies |
| cache_gib_per_worker | 2 | GDAL raster cache limit per worker, not total process RAM |
| warp_memory_mib | 1024 | GDAL warp memory limit per worker, additional process memory may be used |
| min_free_gib | 30 | Staging free-space safety reserve |
| temporary_gib_per_worker | 5 | Estimated working-space reservation per active worker |
| estimated_cog_gib_per_tile | 0.30 | Planning estimate per unproduced tile (set from representative measurements) |
| wait_for_space | true | Wait and print capacity status, or exit when false and resume later |
| poll_seconds | 30 | Controller status, disk and receipt polling interval |
| max_untransferred_batches | 10000 | Upper limit on READY_FOR_TRANSFER batches; intentionally large for independent TIFF upload and local retention |
| duplicate_policy | error | Handling of repeated NEW tile names: error, identical, or first |
| registered_name_policy | skip | Handling of a previously registered tile ID at a different path: skip or error |
| azure.destination | empty | Credential-free HTTPS blob endpoint, container and a collection prefix |
| azure.azcopy | empty | Path to approved executable (otherwise search PATH) |
| azure.workers | 2 | Number of concurrent AzCopy copy subprocesses |
| azure.poll_seconds | 5 | Delay between upload waves |
| azure.allow_size_only_existing | false | Default strict policy; optionally record a legacy existing blob with matching size but no MD5 as weaker evidence |
| azure.put_blob_size_mib | 256 | AzCopy single-PUT threshold; prior workflow used this as a workaround for certain block-staging errors |

## Duplicate decision guide

Tile identity is the case-insensitive filename stem, within **one collection**. Different filenames with overlapping geographic footprints are not detected as duplicates. Do not combine different acquisition years or incompatible products in the same control folder.

- `error`: stops registration when two newly discovered files share a tile name. Recommended.
- `identical`: computes SHA-256 for duplicate source contents and matching associated metadata names/content; collapses only identical copies. Hashing multiple large sources can be slow.
- `first`: selects the first path in deterministic case-insensitive lexical order and reports skipped alternatives, explicitly **without** verifying equality. Use only after your data owner has confirmed the copies are interchangeable or the selected source is authoritative.
- `registered_name_policy: skip`: a name already present in the registry is not converted again. Matching different paths are recorded as UNVERIFIED even if file sizes match. A changed signature on the exact existing source path is an error. Choose `error` if ambiguous previously registered names should block an append.

Read `Source_Inventory.csv` before conversion. The report contains private local paths; keep it off GitHub.

## Frozen imagery settings

EPSG:3857, RGB 1/2/3, 8-bit, cubic warp, JPEG85, 512 blocks, average internal overviews, source overview NONE. They are fixed in this release. Reference-derived pixel size, native GSD, title, batch size and GDAL version are recorded in the manifest. Changes can invalidate existing QA/processing IDs, so use a new collection or a reviewed migration, not an in-place hand edit.

## Performance and disk sizing

A 100-tile batch with four workers and default estimates reserves 30 + 4 x 5 + 100 x 0.30 = **80 GiB** of free staging space before starting. This is an estimate, not an OS quota. Actual COG sizes depend on spatial extent, scene detail, resolution, nodata and compression. Metadata and temporary files may require additional space. Measure a pilot on the real hardware.

For a 16-core, 32-logical-thread workstation, begin with four workers x four configured threads. Compare one batch with 2x4, 4x4, or 8x4. Higher worker counts can slow external drives and increase memory contention. Report wall-clock time per batch and tiles/hour, not the sum of individual elapsed conversion times. `workers x threads` is a configuration, not a strict total-thread or memory cap.

Estimate storage: number of tiles x representative mean output MiB / 1024 = GiB. Estimate sequential hours: tiles x representative seconds / 3600. For parallel production use measured batch throughput; do not assume linear scaling.
