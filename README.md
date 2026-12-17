# Aerial COG Pipeline

**A team handoff for producing regional aerial imagery COGs and delivering them to Azure Blob Storage.** Version 1.0.0.

This repository converts individual georeferenced aerial MrSID tiles (or explicitly selected RGB TIFF tiles) into independent, three-band Cloud Optimized GeoTIFFs. It supports mixed projected State Plane source CRSs, one common Web Mercator output grid, parallel conversion, persistent 100-tile batches, resumable QA, metadata preservation and an independent Azure upload process.

It does **not** mosaic, generate XYZ tiles or build a web tile cache. It does not create an Azure storage account, publish an ArcGIS Image Service or configure WMS. Those are separate administrator/developer tasks after delivery. The original source imagery and all local COGs are retained by default; there is no automatic deletion.

## Start here (Windows, ArcGIS Pro)

### 1. Prerequisites

- Access to the source imagery and enough free writable disk space. Keep the source, staging and permanent control directories separate.
- ArcGIS Pro Python environment with functioning `osgeo.gdal`, NumPy and the **MrSID**, **COG** and **GTiff** drivers. The original workflow used Esri GDAL 3.10.2e; run the environment check rather than assume the driver is available. A normal pip installation of GDAL may not include MrSID decoding.
- An approved AzCopy 10 executable and an authenticated account with permission to list/read and write blobs in the chosen collection prefix, only if uploading. No administrator installation is required by this repository; obtain approved software through local IT procedures.
- Python 3.10+ (the code is intended to be run from the repository root without installing new packages). No database server or Azure SDK is required.
- Review your imagery redistribution agreement and choose an authorized destination. Start with a separate test prefix.

### 2. Extract/clone the repository

Open **ArcGIS Pro Python Command Prompt** (Start menu) and navigate to the extracted folder:

```bat
cd /d C:\Projects\aerial-cog-pipeline
copy config.example.json config.json
notepad config.json
```

Alternatively open the folder in VS Code, choose the ArcGIS Pro Python interpreter, and use its terminal. If your office uses PowerShell, navigate using `Set-Location` and use `Copy-Item config.example.json config.json`.

No actual office path, account name, storage URL or credentials are included. The example Windows paths are fictitious. Use forward slashes inside JSON or escape backslashes as `\\`.

### 3. Edit your private configuration

Only `config.json` needs editing to begin. For example:

```json
{
  "collection_title": "2026 six-inch aerial imagery – pilot",
  "source_dirs": ["D:/Imagery/SID_Tiled"],
  "source_extensions": [".sid"],
  "staging_dir": "E:/COG_Staging",
  "control_dir": "D:/COG_Control",
  "reference_raster": null
}
```

This snippet shows only the first fields; **retain the remaining settings** from `config.example.json`. The source directory can contain any number of nested block/subfolders. A null reference uses the first selected input tile to calculate a common native-equivalent Web Mercator pixel size; choose a validated reference tile when consistent alignment across separate production collections is required. Separate data vintages/resolutions should use separate registries and Azure prefixes.

### 4. Check the environment and inventory

```bat
python -m cog_pipeline --config config.json doctor
python -m cog_pipeline --config config.json inventory
```

Open `<control_dir>/Source_Inventory.csv`. Review duplicate names before continuing. Choose the authoritative file or set a documented duplicate policy. The first lookup can take time when hashing duplicate SID files; the script prints progress for those comparisons.

### 5. Run a controlled pilot

For a first-time pilot use a small independent source folder (e.g. 3–10 tiles) or create a pilot configuration with a smaller initial batch size and its own staging/control directories. A full-production registry defaults to 100 tiles per batch; its batch size cannot change after registration.

```bat
python -m cog_pipeline --config config.json convert --max-batches 1
python -m cog_pipeline --config config.json status
```

Review the resulting COGs in ArcGIS Pro and inspect `QA_Report.csv`. The `--max-batches 1` option processes one **unfinished batch**, not one tile. For an all-region 100-tile registry this will produce up to 100 tiles. Visual QA checklist: [docs/QA_AND_PUBLISHING.md](docs/QA_AND_PUBLISHING.md).

### 6. Run conversion for the whole collection

```bat
python -m cog_pipeline --config config.json convert
```

Batches run sequentially; each batch converts several tiles concurrently in separate Python processes. With the default settings there are four workers and four configured GDAL threads per worker. The next tile starts when a worker becomes available. The program can stop on a failed batch or wait for sufficient disk space. It resumes existing assignments and does not reconvert completed batches. Never start two conversion controllers with the same control or staging directories.

### 7. Upload continually in a separate terminal (optional)

Use an authorized Azure collection prefix and AzCopy's approved interactive sign-in. First edit the existing `azure` object within the private configuration:

```json
"azure": {
  "destination": "https://exampleaccount.blob.core.windows.net/imagery/2026/pilot",
  "azcopy": "C:/Tools/AzCopy/azcopy.exe",
  "workers": 2,
  "poll_seconds": 5,
  "allow_size_only_existing": false,
  "put_blob_size_mib": 256
}
```

The example destination is fictitious. Confirm the correct account, container, region/vintage prefix, and access with your colleague; use a different registry for a different collection destination. The placeholder cannot be used to upload real data.

In PowerShell (same Windows user as the conversion session), make sure `python` resolves to the approved ArcGIS Pro interpreter. If necessary, use the full executable path, e.g. `& 'C:/Path/To/ArcGIS/Python/python.exe' -m cog_pipeline --config config.json doctor`. Do not use a generic base Conda environment unless doctor passes.

```powershell
Set-Location C:\Projects\aerial-cog-pipeline

# Replace this example path with the approved AzCopy executable.
$azcopy = "C:\Tools\AzCopy\azcopy.exe"
& $azcopy login
& $azcopy --version

# Use the exact ArcGIS Pro Python executable/environment from step 4.
# If already in the ArcGIS Pro Python prompt, 'python' is sufficient.
python -m cog_pipeline --config config.json azure-inventory
python -m cog_pipeline --config config.json upload --dry-run
python -m cog_pipeline --config config.json upload --once --limit 1
```

After one TIFF uploads and the console reports `VERIFIED_SIZE_MD5`, confirm the blob in the Azure portal. Then start the continuous uploader:

```powershell
python -m cog_pipeline --config config.json upload
```

Run conversion and upload in **two separate terminals**. The uploader reloads the permanent registry during each scan and picks up individual PASS files as soon as their records are committed, even while the rest of the batch is converting. The uploader only sends TIFFs (not sidecars or batch folders), never overwrites and never deletes local files. If the team requires visual approval **before** cloud delivery, wait until visual review is complete before starting the uploader. This package distinguishes automated QA from visual QA; continuous upload is not a substitute for visual approval before publishing.

Azure instructions, MD5 checks, upload conflict handling and safe use of storage are documented in [docs/AZURE_UPLOAD.md](docs/AZURE_UPLOAD.md).

### 8. Extend the registry when more areas arrive

Stop the conversion controller normally (Ctrl+C) or let it finish. Add new source directories to `source_dirs`, keep the same staging/control settings and run:

```bat
python -m cog_pipeline --config config.json inventory
python -m cog_pipeline --config config.json convert --append
```

Previously registered tile names are never assigned to new batches. New unique names are appended to the end of the existing batch sequence in groups of 100. Older unfinished jobs retain their original paths. Review previously registered names that match a new folder: they could be identical coverage or different imagery with the same tile ID. If those IDs represent different images or dates, use a dedicated collection rather than skipping them.

### 9. Hand off imagery to the publishing team

Give the authorized developer:
- The verified Azure collection prefix, without credentials/SAS query strings.
- Tile count and transfer inventory/receipts.
- The master geographic index, QA reports and copied source metadata via an approved private channel.
- Source capture year, native GSD, raster CRS and any imagery licensing/redistribution restrictions.
- Evidence of visual seam/edge QA, then ask the developer to create the cloud mosaic and publish the image service/WMS.

Do not send internal reports via a public GitHub repository. For ArcGIS publishing and WMS verification see [docs/QA_AND_PUBLISHING.md](docs/QA_AND_PUBLISHING.md).

## What the pipeline produces

```mermaid
flowchart TD
    A[Read-only aerial source tiles] --> B[Recursive inventory and duplicate decisions]
    B --> C[Permanent manifest: batches of 100]
    C --> D[Parallel Python GDAL workers]
    D --> E[RGB extraction, cubic warp, JPEG85 COG]
    E --> F[Internal overviews, mask and automated QA]
    F --> G[Persist tile QA record and metadata]
    G --> H[Local batch folders and hashes]
    G --> I[Independent AzCopy uploader]
    I --> J[Azure flat TIFF prefix]
    J --> K[Developer: mosaic, image service, WMS]
    H --> L[Visual QA and metadata handoff]
    L --> K
```

| Setting | Production value |
|---|---|
| Source | MrSID, or TIFF explicitly configured |
| Visible bands | 1=red, 2=green, 3=blue, unsigned 8-bit; require declared color order |
| Original source | Opened read-only; metadata/signatures tracked |
| Target CRS | EPSG:3857 (WGS 84 / Web Mercator) |
| Pixel size | Auto-derived from a reference raster's projected warp grid and frozen across the collection |
| Target alignment | Common pixel lattice, not a standard XYZ zoom grid |
| Warp resampling | Cubic |
| COG compression | JPEG quality 85, lossy |
| Internal blocks | 512 x 512 pixels |
| Internal overviews | JPEG85, average resampling, automatically selected count |
| Source overviews | NONE, warp from base resolution |
| Mask | Internal GDAL-generated validity mask; inspect edges |
| BigTIFF | IF_SAFER |
| Default batch size | 100 tiles |
| Default parallelism | 4 workers x 4 configured threads (adjust after benchmarking) |
| Output example | `tile001_RGB_Native_3857_JPEG85.tif` |

The output pixel size is approximately native-equivalent, not the exact native grid. Reprojection changes pixel geometry and introduces resampling; JPEG is lossy. The output TIFF contains three display bands only, not all original bands. Native-equivalent output is **not** synonymous with a web zoom level. Details in [docs/TECHNICAL_DESIGN.md](docs/TECHNICAL_DESIGN.md).

## Command reference

| Command (after `python -m cog_pipeline --config config.json`) | Purpose |
|---|---|
| `doctor` | GDAL driver check, worker interpreter/version check |
| `inventory` | Read-only source scan; writes inventory report to control directory |
| `convert` | Register a new run or resume immutable manifest |
| `convert --max-batches 1` | Process one unfinished batch |
| `convert --append` | Append new unique tile names, then run/resume |
| `status` | Show batch state, PASS counts and staging free space |
| `azure-inventory` | Export current flat remote TIFF names, sizes and available MD5 |
| `upload --dry-run` | Read registry and list candidates; no transfer or receipts |
| `upload --once --limit 1` | Verify/upload one candidate and exit |
| `upload --once` | Verify/upload all currently eligible candidates and exit |
| `upload` | Continuously scan and upload eligible files |
| `verify-copy Batch_0001 E:/Archive/Batch_0001` | Verify all files of a complete batch against saved hashes |

Return code 0 means the requested command completed without reported errors; 1 indicates failure/conflicts (dry run checks names and availability only); 130 indicates Ctrl+C. For a continuously running uploader inspect console and receipts, not just process status.

## Repository layout

```text
aerial-cog-pipeline/
  README.md                       # Read first
  config.example.json             # Copy to private config.json
  pyproject.toml                  # Optional packaging metadata
  .gitignore                      # Exclude local job data and credentials
  cog_pipeline/
    cli.py                        # Command-line orchestration
    config.py                     # Configuration validation
    inventory.py                  # Recursive discovery, duplication, append
    engine.py                     # Batch state, subprocesses, reports, checksums
    worker.py                     # GDAL conversion and QA
    azure.py                      # AzCopy delivery and verification
  docs/
    CONFIGURATION.md              # Every setting explained
    TECHNICAL_DESIGN.md           # Processing decisions and data model
    AZURE_UPLOAD.md               # Auth, listing, upload, receipts, disk limits
    QA_AND_PUBLISHING.md          # Visual QA, mosaic and WMS handoff
    OPERATIONS.md                 # Resume, failure recovery, legacy migration
    VALIDATION.md                 # Tests and known limitations
  tests/                          # Unit tests and synthetic GDAL integration
  .github/workflows/tests.yml     # GitHub Actions unit tests
```

## Tests and repository sharing

Run `python -m unittest discover -s tests -v` from the repository root. Ordinary unit tests use standard Python only. The integration smoke test runs when GDAL/NumPy and the COG driver are available, using a synthetic TIFF rather than proprietary imagery. No test connects to a live Azure account.

Create an authorized **private** GitHub repository unless your organization explicitly approves public release. Upload the contents of this folder (not runtime data). See [docs/OPERATIONS.md](docs/OPERATIONS.md) for Git commands and permission guidance. This handoff does not grant a license to distribute third-party imagery, vendor components or organizational data; confirm your organization's source-code licensing policy before releasing publicly.
