# Validation record and limitations

Release 1.0.0 was assembled from the prior working rolling-batch conversion and AzCopy delivery workflow, with a new configuration/CLI, duplicate policies and upload verification. The original project data, filenames, destinations and operational reports are not included.

## Checks completed during packaging

- Python module compilation and command-line help.
- Standard-library unit tests for configuration isolation, recursive discovery (205 synthetic filenames => 100/100/5), duplicate policies, previous-name skipping, changed-source conflict, atomic JSON writes, lock exclusivity, parsing a simulated AzCopy JSON listing and remote size/MD5 decisions.
- Simulated Azure upload test: start with a QA-passed tile in a batch still marked PROCESSING; dry run does not copy; first send records a verified receipt; second scan makes no copy; remote mismatch fails without overwrite or local deletion.
- Actual GDAL 3.10.3 synthetic test on Linux with Python 3.13: georeferenced 768 × 768 RGB GeoTIFF, expected six-inch source cell size, EPSG:3857 warp, JPEG COG with internal overview/mask, unchanged source TIFF bytes, copied XML metadata, local SHA verification, completed batch skip, interrupted batch revalidation without rewriting COG bytes, and append to new batch.
- All 10 test methods passed in the GDAL-enabled Python environment. Ordinary Python without GDAL can run the unit tests and skip the optional GDAL integration.
- Checked installed AzCopy 10.32.7 CLI help for the list and copy flags used. This does not exercise an authenticated live storage account.

Run yourself:

```bat
python -m compileall -q cog_pipeline
python -m unittest discover -s tests -v
```

## Required deployment checks

| Area | Status / required next action |
|---|---|
| Source MrSID | Original workflow used Esri GDAL MrSID successfully; the packaged release was not run against actual MrSID data (licensed driver unavailable in the test environment). Run doctor and real pilot in the approved ArcGIS Pro environment. |
| Azure storage | Only simulated upload tests and local CLI help verification were run. Test actual Azure JSON listing/MD5 properties, authentication, access and one real authorized TIFF upload before continuous mode. |
| Windows environment | Designed for ArcGIS Pro Python/Windows; the real conversion integration ran on Linux. Run the Windows CI and real Windows pilot. |
| Legacy migration | Supported schema based on prior code; no actual historic registry supplied for testing. Back up and validate before adoption. |
| Conversion fidelity | Structural/sample checks, no exhaustive block-by-block or geometric quality proof. Visual QA of detail, source datum transformations, masks and grid seams is required. |
| Pixel resolution | Common reference-derived output cell size approximately preserves native GSD; Web Mercator scale changes across latitudes. It is not an original native grid or XYZ zoom level. |
| Metadata | Supported associated per-tile metadata files are archived locally; all original collection-level metadata, exact masks, extra bands and source-product licensing must be managed separately. JPEG COG is intentionally lossy. |
| Disk and speed | No regional throughput guarantee, resource estimates not hard caps; measure on actual source and staging drives. |
| Security | No credentials or live addresses in distributed source. Private config, runtime reports and metadata may contain sensitive paths/locations; never commit them. Azure authorization and storage retention are managed externally. |
| Mosaic/WMS | Not implemented or published by the package; developer must configure and test the actual serving platform. |

## Decisions made for release

- Default four workers x four threads instead of assuming eight workers always improves speed.
- Default strict new-name collision behavior, with identical and deterministic first-copy modes as explicit choices. Existing registered names skip by default as required; no equivalence claim when different paths share the name.
- Strict remote MD5/length verification by default; allow legacy size-only receipts only by explicit preference.
- No automatic local deletion. Batch manifests and per-tile receipts are distinct; avoid equating a TIFF-only transfer with a verified complete archive.
- Explicit separate collection destination pinned in the uploader, to prevent accidental reuse of a regional registry with a different Azure collection.
- No public license or repository visibility choice on behalf of the organization; obtain approval before public release.
