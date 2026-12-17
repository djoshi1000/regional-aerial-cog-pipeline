# Technical design

## Why COG and Web Mercator

A COG is a GeoTIFF arranged internally for efficient ranged reading: georeferencing, internal tiles, overview pyramids and mask are stored in the TIFF. Here JPEG is the compression inside GeoTIFF, not the output filename or container; the output is .tif, not .jpg or .sid. A cloud image server can use internal tile ranges and overview levels instead of downloading the native-resolution raster for every map request. Blob Storage is storage, not an image server by itself.

The source can be in Texas State Plane Central, South Central or another supported **projected** CRS. GDAL reads the embedded/georeferenced source CRS and transforms each tile into EPSG:3857. It does not relabel the coordinate system or change the original source. For other datasets the CRS must be correct; do not guess the CRS. A source whose georeferencing relies solely on an auxiliary file ignored by GDAL PAM-disabled mode must be resolved before this pipeline runs.

A common native-equivalent pixel size is calculated with GDAL's suggested warped VRT output for the selected reference. Source resolution is checked in inches from the affine transform and CRS linear unit factor (including US survey feet). Projected Web Mercator metres are not ground metres at a nonzero latitude. Resampling is unavoidable when warping to a new grid. The resulting grid is aligned to multiples of the frozen resolution, not an XYZ tile matrix. The output does not permanently change input pixels, nor does it guarantee source-level radiometric fidelity.

## Per-tile algorithm

1. Check source signatures (byte length, modification time), open GDAL read-only, disable PAM writes, verify projected CRS, 8-bit RGB band interpretation and expected pixel size.
2. Capture source dimensions, all band descriptions/nodata/metadata domains, source WKT/affine and associated recognized metadata files in a local archive.
3. Create a virtual RGB dataset using bands 1,2,3; clear stale band statistics. Embed processing details before final COG generation.
4. Warp using cubic resampling, base-resolution reads, EPSG:3857, the common X/Y resolution, pixel-aligned extent, and destination alpha converted by JPEG COG creation into an internal mask.
5. Write a temporary COG on staging storage with 512 pixel blocks, JPEG85, average JPEG85 internal overviews and BigTIFF when advisable. GDAL determines overview count from dimensions; six is common for large tiles but is not fixed.
6. Close output and validate CRS, dimensions/bands/byte/color, COG layout flag, JPEG, processing identifier, cell alignment, internal blocks, overviews, dataset mask, external sidecar absence, nonempty sampled mask and five sample pixel windows.
7. SHA-256 hash output, confirm unchanged source signature, rename temporary file into batch COG folder, write metadata record atomically. Controller commits tile PASS status to permanent batch registry after a successful worker exit. Upload only committed PASS records.
8. Assemble batch QA report, tile bounding index, per-file manifest and ready marker.

Structural/sample QA does not test every pixel, every possible COG byte-range rule, seam alignment, accuracy of source georeferencing or thematic correctness. Source unchanged is based on stat signature, not a full source hash; identical-duplicate policy hashes source content only when needed. Real acquisition/ISO metadata may be separate from per-tile files; archive separately with the dataset. This three-band derivative intentionally omits extra scientific bands and cannot recover the original five-band imagery. Keep originals.

## Local layout and records

```text
COG_Staging/
  Batch_0001/
    COGs/                          # Only final TIFF outputs
    Metadata/
      tile001.json                 # Tile provenance + output QA
      tile001_Source_Metadata/    # Recognized source metadata copies
    QA_Report.csv
    Batch_Tile_Index.geojson
    Batch_Metadata.json
    Batch_Manifest.json
    READY_FOR_TRANSFER.txt
  Batch_0002/
  _work/                          # In-flight jobs, failed job diagnostics
COG_Control/
  Run_Manifest.json                # Frozen inventory + imagery settings
  Source_Inventory.csv             # Latest discovery decisions
  Run_Manifest_before_append_*.json
  Batch_Registry/Batch_0001.json    # Authoritative durable PASS/FAIL state
  Batch_Progress.csv               # Latest exported batch snapshot
  Master_Tile_Registry.csv         # Latest exported tile snapshot
  Master_Tile_Index.geojson        # Completed-batch bounds only
  Collection_Metadata.json
  Logs/Batch_0001/
  Azure_Tile_Transfers/            # Per-tile upload receipts, pinned destination
  Transfer_Receipts/               # Full local/network-copy attestation (optional)
```

Tile index coordinates are WGS84 bounding rectangles, not exact valid-image footprints. Azure TIFF-only delivery uses a flat collection prefix, whereas local index assets are relative to staging folders. To build a cloud catalog, join receipts on tile/filename and use verified cloud blob URLs, not the local asset strings. The pipeline does not generate STAC or update the server catalog automatically.

## Concurrency and idempotency

A controller holds RUNNING.lock, assigns processes and writes persistent batch JSON atomically. Upload has a separate UPLOADER.lock and reads those JSON files, not incomplete files in _work/. No shared writable database is necessary. A tile in an unfinished batch may be re-opened and re-hashed to verify its existing COG rather than rewritten. Ready/confirmed batches are skipped. If output metadata or hash conflicts with an existing TIFF, the worker fails instead of silently overwriting.

A batch READY state means automated local QA complete. TRANSFER_CONFIRMED is a separate full-package operator attestation, not equivalent to individual TIFF upload. Controllers are scoped to one machine/collection; do not use simultaneous writers across different machines or duplicate control folders aimed at one staging directory. Atomic local FS semantics are assumed. Keep the permanent registry on a reliable volume and backed up.
