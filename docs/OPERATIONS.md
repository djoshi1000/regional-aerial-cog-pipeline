# Operations and troubleshooting

## Routine operator checklist

1. Confirm source products belong to one acquisition collection; verify file access and free disk.
2. Verify GDAL environment with doctor; inventory, review name collisions and confirm the chosen reference.
3. Convert a limited pilot and inspect actual outputs.
4. For production, start one controller; start an independent authorized uploader only when ready for Azure delivery.
5. Observe console PASS/FAIL status, Batch_Progress.csv and authoritative Batch_Registry JSON. The CSV/GeoJSON exports update at controller checkpoints and may lag individual tile commits.
6. Review images, monitor transfer receipts, record any conflicts and archive metadata with all required batch payloads.
7. Back up control data and preserve the original imagery. Only use approved, verified manual cleanup procedures.

## Stop and resume

Use Ctrl+C in the **conversion terminal** to stop. The controller attempts to terminate its child Python processes and releases its lock in a finally block. A killed computer/process may leave stale locks and unfinished job folders. The uploader has its own lock; Ctrl+C there stops polling and may wait for active AzCopy subprocesses to finish. Do not delete a lock merely because the notebook stopped displaying progress.

Before removing a stale lock:
- Confirm that the old conversion controller or uploader is no longer running (use Task Manager or PowerShell to inspect process IDs and command lines; lock contains its PID). Verify related worker Python processes and AzCopy transfers are also stopped. When in doubt, ask IT.
- Back up the control directory and inspect the last worker logs.
- If confirmed stale, remove only the appropriate RUNNING.lock or UPLOADER.lock, not the manifest/registries. Run the same command with the same config.
- Completed batches are skipped. An unfinished batch may verify existing files against embedded processing ID and recorded hashes; missing files may be produced. A mismatch fails instead of replacing data.

If a READY batch disappears locally, the controller warns and does not regenerate it automatically. Recover the verified archived copy or use a reviewed new collection; preserve history. Do not fabricate a receipt or modify a PASS state manually.

## Troubleshooting table

| Symptom | What to check |
|---|---|
| Python/GDAL import failure | Launch ArcGIS Pro Python Command Prompt or choose the existing approved Python environment in VS Code. No pip override of Esri GDAL is recommended. |
| MrSID false in doctor | GIS-installed MrSID decoder missing or wrong process environment. Ask admin; do not assume a generic GDAL distribution includes it. |
| ArcGIS Pro launches a new blank project | Wrong executable (ArcGISPro.exe rather than python.exe). Command-line runner selects environment python.exe. |
| Duplicate-name inventory error | Review Source_Inventory.csv; choose the authoritative copy, verify identical copies, or separate products by collection. |
| Changed source or existing COG hash mismatch | Restore original immutable inputs/outputs or create a new collection. Do not overwrite QA files to suppress errors. |
| Waiting despite free disk | Check estimated batch reserve, count of ready batches, temporary reserve, and max_untransferred_batches. Use 10000 for an independent TIFF uploader if enough disk exists; choose intentionally. |
| Staging fills up | Stop safely; review failed-job temporary folders; archive and verify complete batches according to retention policy; then manually free authorized staging space. |
| Child worker error | Read control Logs/Batch_XXXX logs. Correct the root cause and resume. |
| Source color order not RGB or native resolution differs | Inspect source bands/CRS; use a reviewed alternate configuration/product rather than silently treating NIR as red or mixing raster GSDs. |
| Mask edge or seam artifact | Verify source nodata/alpha/collars and coordinate transformation, compare overlapping source tiles. Pause publishing if coverage is wrong. |
| Missing overviews | Small rasters may legitimately fit entirely in a 512-pixel block; this release intentionally requires overviews for the large aerial tile workflow. Review and adapt QA for small rasters as a distinct case. |
| Permission error writing output/control | Ask storage owner for approved directories; do not write into source directories. |
| Azure reports existing name but not verified | Compare MD5 and size; some old blobs have no MD5. By default no overwrite. |
| Upload command fails | Review docs/AZURE_UPLOAD.md, the AzCopy job log and access. Resume rather than duplicate files. |

## Migration from older notebooks or scripts

For a fresh project, use brand-new staging/control folders. This is the recommended team handoff.

For a running or previously staged collection:
1. Stop both previous controllers (including uploader) and their workers. Preserve all original code and logs; make an independent backup of the permanent control directory and important output metadata.
2. Configure the actual original staging/control paths and original batch size. Ensure original GDAL **version string** and imagery settings are exactly the same (cubic/JPEG85, 512, EPSG:3857 and native GSD). This release retains the prior manifest and record schema and uses the same processing ID calculation. It intentionally refuses incompatible manifests.
3. Run status first, then doctor. Review a copied test registry/staging pair in an isolated workspace if practical; note the manifest contains absolute original staging paths, so a cloned registry will need a reviewed migration to new paths. Do not edit the only original copy.
4. Run convert without --append to resume recorded jobs. The prior source entries must still exist for unfinished jobs. Use inventory and --append only when adding new unique inputs. The manifest is backed up before append.
5. Review previously verified Azure receipts and pin the approved collection destination. The new uploader accepts prior size-only status only with the explicit compatibility flag, and otherwise does not treat missing MD5 as verified.
6. Validate the first old batch/receipt against the real environment before processing the rest. Legacy compatibility is based on the earlier code and schema; no real prior manifest was supplied for independent testing. If the schema differs, stop and arrange a migration, not a destructive registry reset.

## Share via GitHub

This ZIP contains source code, documentation, example configuration and tests, not actual imagery or private job state. Create a new authorized repository in GitHub, preferably **Private**, then extract this archive. Upload the **contents** of aerial-cog-pipeline using GitHub's Add file > Upload files, or use Git:

```powershell
Set-Location C:\Projects\aerial-cog-pipeline
git init
git add .
git status
# Review staged filenames for any private configs, imagery, manifests, metadata or logs.
git diff --cached --stat
git commit -m "Initial aerial COG production workflow"
git branch -M main
git remote add origin https://github.com/YOUR-ORG/YOUR-REPOSITORY.git
git push -u origin main
```

Create the repository first; use the actual repository URL when prompted. GitHub credentials should be handled by your approved identity mechanism, not committed to files. Add your colleague as an authorized collaborator through the private repository settings; send the repository URL and ask them to start at README.md. If your organization requires GitHub Enterprise, follow its repository governance and licensing process. Never commit operational config files, source images, location-linked metadata, exact storage accounts or runtime reports. Review git status and staged contents before each push. No license is asserted for organizational source code or vendor data; obtain the appropriate approval before public distribution.

## Optional notebook launch

Prefer the terminal for a long-running controller. In ArcGIS Pro Notebook the following approaches invoke the actual Python environment instead of ArcGISPro.exe. Use an extracted repository path you own and an existing private config:

```python
from pathlib import Path
import sys
import subprocess

repo = Path(r"C:\Projects\aerial-cog-pipeline")
python_exe = Path(sys.prefix) / "python.exe"
assert python_exe.is_file(), "Use the ArcGIS Pro Python Command Prompt"
subprocess.run(
    [str(python_exe), "-m", "cog_pipeline", "--config", "config.json", "convert"],
    cwd=repo, check=True
)
```

This blocks that cell until conversion finishes; notebook output behavior depends on the host. Use a separate terminal for uploader/status. Interrupting or restarting the kernel is not proof that child processes stopped; check for stale workers before touching locks.
