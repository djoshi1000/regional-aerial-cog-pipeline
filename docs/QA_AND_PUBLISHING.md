# QA and publishing handoff

## Automated QA vs manual QA

Every PASS record means the worker opened the source, generated or revalidated a COG, checked its metadata/layout and sampled blocks, hashed the output and confirmed that source file size and modification time did not change. It does **not** mean an imagery specialist inspected all pixels.

Before publishing, review the batch QA_Report.csv, Source_Inventory.csv, and the original acquisition metadata. Verify the tile count agrees with the authorized coverage list. Investigate all missing, duplicate or ambiguous tile IDs.

### ArcGIS Pro visual QA

1. Open a new ArcGIS Pro map. Choose WGS 1984 Web Mercator (Auxiliary Sphere) to inspect COG display; use the authoritative projected CRS when measuring ground distance.
2. Add representative original MrSID rasters and output COGs in the same map, plus authoritative coverage boundaries if available. Keep the original and derivative layers separate.
3. Open layer properties > Source and check CRS, dimensions, pixel size, RGB band count and raster format. Other software may report masks separately from visible bands.
4. Select RGB 1,2,3 for both, use comparable rendering and stretch settings, and turn off inconsistent dynamic range adjustments. Set the same map extent and scale for each comparison (e.g. a 35 m or 100 m neighborhood with roads, building roofs and vegetation).
5. Toggle between originals and derivatives or swipe. Compare fine linear features, roof edges, shadows, colors, JPEG artifacts, blurry features and any shift against independent reference data. For an accurate comparison, inspect near the output raster pixel size; note that display resampling and stretch may change apparent sharpness.
6. Load adjacent output tiles together. Check shared seams, missing strips, unexpected overlap, black collars, valid-mask coverage, and imagery from both original State Plane zones. An aligned output pixel grid does not by itself ensure seamless source imagery.
7. Zoom from the full region to building level. Confirm that the raster remains readable and that internal overviews or display behavior are appropriate. The overview count is determined by GDAL from raster dimensions.
8. Record reviewer, date, sample tile IDs, observed issues and acceptance decision privately. If issues arise, do not modify an existing COG in place; a new product/registry is safer when processing settings change.

## Cloud mosaic and service

The developer needs a cloud-access-capable imagery architecture that can read the COGs from Azure. Confirm product/version, supported cloud data access, raster catalog/mosaic configuration, credentials/identity, image service licensing and appropriate access rules with the enterprise GIS administrator. This package does not assume that simply storing TIFFs is enough to expose WMS.

Suggested handoff:
- Approved collection title, year and coverage; source-resolution and acquisition details.
- Azure prefix and count, verified tile receipts and exception list.
- All COGs are EPSG:3857, aligned on a common reference-derived grid within the collection; internal 512-pixel blocks and pyramids are present. Some tiles differ in dimensions/overview count.
- RGB display-only derivative (JPEG85, cubic); additional source bands remain in original imagery.
- Tile-to-blob mapping from receipts with WGS84 bounding rectangles from the master geographic index. Build the real cloud catalog/footprints using the actual raster masks and service tools; local asset paths do not match flat Azure paths.
- Private vendor metadata and QA report archive.
- Agree on service permissions and external client authentication. Do not publish imagery publicly unless its contract permits that.

## WMS acceptance checklist

1. Create/publish the configured mosaic/image service with WMS support enabled according to the approved platform and version.
2. Obtain the externally reachable **service WMS endpoint**, not the storage URL and not an internal admin endpoint. The actual server/adaptor determines the URL.
3. Test GetCapabilities from the intended client network; example request structure: `https://example.org/imagery/wms?SERVICE=WMS&REQUEST=GetCapabilities` (not a real endpoint).
4. Check available layer name, CRS list, formats and expected geographic coverage. Validate coordinate axis order for the negotiated WMS version.
5. Request a small GetMap through the client's GIS software; compare coverage, alignment, display and zoom behavior. Verify internal overviews are used efficiently by the service where applicable.
6. Check authorization, response latency, regional coverage and error handling. Test as the intended recipient, rather than only the administrator.
7. Deliver the verified client-facing link and access instructions to the partner. Keep the source metadata and lineage with the dataset.

This pipeline only supplies the validated input rasters and operational records for steps above. Actual server creation and WMS publication must be tested by the responsible administrator.
