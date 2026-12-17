from pathlib import Path
from datetime import datetime, timezone
from osgeo import gdal, osr

import sys
import json
import math
import time
import shutil
import hashlib
import uuid

gdal.UseExceptions()

MIB = 1024 ** 2
GIB = 1024 ** 3


def require(condition, message):

    if not condition:
        raise RuntimeError(message)


def signature(path):

    s = Path(path).stat()

    return [s.st_size, s.st_mtime_ns]


def sha256(path):

    h = hashlib.sha256()

    with Path(path).open("rb") as f:

        for chunk in iter(lambda: f.read(8 * MIB), b""):
            h.update(chunk)

    return h.hexdigest()


def save_json(path, data):

    path = Path(path)
    tmp = path.with_suffix(".tmp")

    tmp.write_text(
        json.dumps(data, indent=2, default=str),
        encoding="utf-8"
    )

    tmp.replace(path)


def spatial_ref(epsg):

    sr = osr.SpatialReference()
    sr.ImportFromEPSG(epsg)

    sr.SetAxisMappingStrategy(
        osr.OAMS_TRADITIONAL_GIS_ORDER
    )

    return sr


def metadata_domains(obj):

    return {
        domain or "DEFAULT": obj.GetMetadata(domain)
        for domain in set(
            [""] + (obj.GetMetadataDomainList() or [])
        )
    }


def validate(path, job):

    ds = gdal.Open(str(path), gdal.GA_ReadOnly)

    require(ds is not None, "Cannot open COG")

    crs = ds.GetSpatialRef()

    require(crs is not None, "Missing CRS")

    crs.SetAxisMappingStrategy(
        osr.OAMS_TRADITIONAL_GIS_ORDER
    )

    require(
        crs.IsSame(spatial_ref(3857)),
        "Incorrect CRS"
    )

    require(ds.RasterCount == 3, "Incorrect band count")

    require(
        all(
            ds.GetRasterBand(i).DataType == gdal.GDT_Byte
            for i in (1, 2, 3)
        ),
        "Not 8-bit RGB"
    )

    colors = [
        gdal.GetColorInterpretationName(
            ds.GetRasterBand(i).GetColorInterpretation()
        )
        for i in (1, 2, 3)
    ]

    require(colors == ["Red", "Green", "Blue"], "RGB error")

    require(
        ds.GetMetadataItem("LAYOUT", "IMAGE_STRUCTURE") == "COG",
        "Invalid COG layout"
    )

    compression = ds.GetMetadataItem(
        "COMPRESSION", "IMAGE_STRUCTURE"
    ) or ""

    require("JPEG" in compression.upper(), "Compression error")

    require(
        ds.GetMetadataItem("PROCESSING_ID") == job["processing_id"],
        "Existing output does not match this production run"
    )

    gt = ds.GetGeoTransform()
    pixel = job["pixel"]

    require(
        abs(gt[1] - pixel) < 1e-8
        and abs(gt[5] + pixel) < 1e-8
        and abs(gt[2]) + abs(gt[4]) < 1e-10,
        "Pixel resolution or rotation error"
    )

    require(
        all(
            abs(v / pixel - round(v / pixel)) < 1e-5
            for v in (gt[0], gt[3])
        ),
        "Grid misalignment"
    )

    band = ds.GetRasterBand(1)

    require(
        list(band.GetBlockSize()) == [job["block"]] * 2,
        "Block size error"
    )

    require(
        band.GetOverviewCount() > 0,
        "Missing overviews"
    )

    require(
        band.GetMaskFlags() & gdal.GMF_PER_DATASET,
        "Missing internal mask"
    )

    require(
        not any(
            str(f).lower().endswith(
                (".msk", ".ovr", ".aux.xml")
            )
            for f in ds.GetFileList()
        ),
        "Unexpected external raster sidecar"
    )

    mask = band.GetMaskBand().ReadAsArray(
        buf_xsize=128,
        buf_ysize=128
    )

    require(
        mask is not None and bool(mask.any()),
        "No valid imagery"
    )

    # Check sample blocks at the center and corners.

    width = ds.RasterXSize
    height = ds.RasterYSize

    bw = min(512, width)
    bh = min(512, height)

    samples = [
        (0, 0),
        (width - bw, 0),
        (0, height - bh),
        (width - bw, height - bh),
        ((width - bw) // 2, (height - bh) // 2)
    ]

    for x, y in samples:

        require(
            ds.ReadRaster(x, y, bw, bh) is not None,
            "Unreadable sample block"
        )

    xmin = gt[0]
    ymax = gt[3]

    xmax = xmin + width * gt[1]
    ymin = ymax + height * gt[5]

    transform = osr.CoordinateTransformation(
        spatial_ref(3857),
        spatial_ref(4326)
    )

    west, south, _ = transform.TransformPoint(xmin, ymin)
    east, north, _ = transform.TransformPoint(xmax, ymax)

    result = {
        "width": width,
        "height": height,
        "bands": 3,
        "epsg": 3857,
        "crs_wkt": crs.ExportToWkt(),
        "geotransform": list(gt),
        "pixel_m": gt[1],
        "compression": compression,
        "overviews": band.GetOverviewCount(),
        "block_size": band.GetBlockSize(),
        "mask_flags": band.GetMaskFlags(),
        "bounds_3857": [xmin, ymin, xmax, ymax],
        "bbox_wgs84": [west, south, east, north],
        "sampled_valid_fraction": float(
            (mask > 0).mean()
        )
    }

    band = None
    ds = None

    return result


def run(job):

    source = Path(job["source"])
    output = Path(job["output"])
    metadata_file = Path(job["metadata"])
    temp = Path(job["temp"])

    temp.mkdir(parents=True, exist_ok=True)

    partial = temp / "partial.tif"

    vrt_name = f"/vsimem/{uuid.uuid4().hex}.vrt"

    src = rgb = result = None

    start = time.perf_counter()

    gdal.SetConfigOption("GDAL_PAM_ENABLED", "NO")
    gdal.SetConfigOption("GDAL_TIFF_INTERNAL_MASK", "YES")
    gdal.SetConfigOption("PHOTOMETRIC_OVERVIEW", None)
    gdal.SetConfigOption("COMPRESS_OVERVIEW", "JPEG")
    gdal.SetConfigOption("INTERLEAVE_OVERVIEW", "PIXEL")

    gdal.SetConfigOption(
        "JPEG_QUALITY_OVERVIEW",
        str(job["quality"])
    )

    gdal.SetConfigOption(
        "GDAL_NUM_THREADS",
        str(job["threads"])
    )

    gdal.SetConfigOption("CPL_TMPDIR", str(temp))

    gdal.SetCacheMax(int(job["cache_gib"] * GIB))

    try:

        require(
            signature(source) == job["source_signature"],
            "Source changed"
        )
        require(gdal.VersionInfo("--version") == job["gdal"], "GDAL version mismatch")

        require(
            shutil.disk_usage(temp).free >= job["min_free_gib"] * GIB,
            "Insufficient temporary storage"
        )

        src = gdal.Open(str(source), gdal.GA_ReadOnly)

        require(src is not None, "Cannot open source")

        require(src.RasterCount >= 3, "Missing RGB bands")

        colors = [
            gdal.GetColorInterpretationName(
                src.GetRasterBand(i).GetColorInterpretation()
            )
            for i in (1, 2, 3)
        ]

        require(
            colors == ["Red", "Green", "Blue"],
            "Unexpected source RGB order"
        )

        require(
            all(
                src.GetRasterBand(i).DataType == gdal.GDT_Byte
                for i in (1, 2, 3)
            ),
            "Source RGB is not 8-bit"
        )

        src_crs = src.GetSpatialRef()

        require(
            src_crs is not None and src_crs.IsProjected(),
            "Invalid source CRS"
        )

        gt = src.GetGeoTransform()

        source_inches = [
            math.hypot(gt[1], gt[4])
            * src_crs.GetLinearUnits() / 0.0254,

            math.hypot(gt[2], gt[5])
            * src_crs.GetLinearUnits() / 0.0254
        ]

        require(
            all(
                math.isclose(
                    v,
                    job["native_inches"],
                    rel_tol=0.01
                )
                for v in source_inches
            ),
            "Unexpected source resolution"
        )

        # ----------------------------------------------------
        # Capture original source metadata
        # ----------------------------------------------------

        source_metadata = {
            "filename": source.name,
            "source_relative_path": job["source_relative_path"],
            "format": src.GetDriver().ShortName,
            "width": src.RasterXSize,
            "height": src.RasterYSize,
            "bands": src.RasterCount,
            "crs_wkt": src_crs.ExportToWkt(),
            "geotransform": list(gt),
            "native_inches": source_inches,
            "metadata_domains": metadata_domains(src),
            "band_metadata": []
        }

        for i in range(1, src.RasterCount + 1):

            b = src.GetRasterBand(i)

            source_metadata["band_metadata"].append({
                "band": i,
                "description": b.GetDescription(),
                "data_type": gdal.GetDataTypeName(b.DataType),
                "color": gdal.GetColorInterpretationName(
                    b.GetColorInterpretation()
                ),
                "nodata": b.GetNoDataValue(),
                "metadata_domains": metadata_domains(b)
            })

        b = None

        # Preserve available original vendor metadata files.
        # They are kept separately from the output COGs.

        archive = metadata_file.parent / (
            source.stem + "_Source_Metadata"
        )

        archive.mkdir(exist_ok=True)

        copied = []

        for entry in job["sidecars"]:
            p = Path(entry["path"])
            require(signature(p) == entry["signature"],
                    "Source sidecar changed: " + str(p))
            shutil.copy2(p, archive / p.name)
            require(signature(p) == entry["signature"],
                    "Source sidecar changed during copy: " + str(p))
            copied.append(p.name)

        source_metadata["archived_sidecars"] = copied

        # ----------------------------------------------------
        # Resume existing outputs without overwriting
        # ----------------------------------------------------

        resumed = output.exists()

        if resumed:

            details = validate(output, job)

            output_hash = sha256(output)

            if metadata_file.exists():

                previous = json.loads(
                    metadata_file.read_text(encoding="utf-8")
                )

                require(
                    previous["sha256"] == output_hash,
                    "Existing COG checksum changed"
                )

                seconds = previous.get("seconds", 0)

            else:

                seconds = 0

        else:

            if partial.exists():
                partial.unlink()

            # Virtual RGB extraction.

            rgb = gdal.Translate(
                vrt_name,
                src,
                options=gdal.TranslateOptions(
                    format="VRT",
                    bandList=[1, 2, 3],
                    colorInterpretation="red,green,blue"
                )
            )

            # Embed production metadata BEFORE COG creation.
            # Original vendor metadata is preserved separately.

            rgb.SetMetadata({
                "TITLE": job["title"],
                "SOURCE_RELATIVE_PATH": job["source_relative_path"],
                "SOURCE_FILE": source.name,
                "SOURCE_FORMAT": src.GetDriver().ShortName,
                "PROCESSING_ID": job["processing_id"],
                "SOURCE_RESOLUTION_INCHES": str(
                    job["native_inches"]
                ),
                "OUTPUT_EPSG": "3857",
                "OUTPUT_PIXEL_SIZE_M": str(job["pixel"]),
                "RESAMPLING": job["resampling"],
                "JPEG_QUALITY": str(job["quality"]),
                "PROCESSING_DATE_UTC": datetime.now(
                    timezone.utc
                ).isoformat()
            })

            # Remove inherited band statistics that could
            # become invalid after reprojection.

            for i in (1, 2, 3):
                rgb.GetRasterBand(i).SetMetadata({})

            options = gdal.WarpOptions(
                format="COG",

                dstSRS="EPSG:3857",

                xRes=job["pixel"],
                yRes=job["pixel"],

                targetAlignedPixels=True,

                resampleAlg=job["resampling"],

                overviewLevel="NONE",

                dstAlpha=True,

                copyMetadata=True,

                multithread=True,

                warpMemoryLimit=job["warp_mb"],

                warpOptions=[
                    f"NUM_THREADS={job['threads']}"
                ],

                creationOptions=[
                    "COMPRESS=JPEG",
                    f"QUALITY={job['quality']}",
                    f"BLOCKSIZE={job['block']}",
                    "OVERVIEW_COMPRESS=JPEG",
                    f"OVERVIEW_QUALITY={job['quality']}",
                    "OVERVIEWS=IGNORE_EXISTING",
                    "OVERVIEW_RESAMPLING=AVERAGE",
                    f"NUM_THREADS={job['threads']}",
                    "BIGTIFF=IF_SAFER"
                ]
            )

            conversion_start = time.perf_counter()

            result = gdal.Warp(
                str(partial),
                rgb,
                options=options
            )

            require(result is not None, "Conversion failed")

            result = None
            rgb = None

            seconds = time.perf_counter() - conversion_start

            # Validate before making the output available.

            details = validate(partial, job)

            require(
                signature(source) == job["source_signature"],
                "Original source changed"
            )

            require(not output.exists(), "Output already exists")

            output_hash = sha256(partial)

            partial.rename(output)

        require(
            signature(source) == job["source_signature"],
            "Original source changed"
        )

        # ----------------------------------------------------
        # Final output metadata and integrity checksum
        # ----------------------------------------------------

        record = {
            "tile": job["tile"],
            "source_relative_path": job["source_relative_path"],
            "status": "PASS",
            "resumed": resumed,
            "batch": job["batch"],
            "file": output.name,
            "asset": "COGs/" + output.name,
            "metadata_asset": (
                "Metadata/" + metadata_file.name
            ),
            "size_mib": round(
                output.stat().st_size / MIB, 3
            ),
            "seconds": round(seconds, 2),
            "jpeg_quality": job["quality"],
            "resampling": job["resampling"],
            "sha256": output_hash,
            "output_signature": signature(output),
            "source_unchanged": True,
            "processing_id": job["processing_id"],
            "source_metadata": source_metadata,
            **details
        }

        save_json(metadata_file, record)

        print(
            "PASS",
            source.name,
            "|", record["size_mib"], "MiB",
            "|", record["seconds"], "sec",
            "|", "RESUMED" if resumed else "CONVERTED",
            flush=True
        )

    finally:

        result = rgb = src = None

        if gdal.VSIStatL(vrt_name):
            gdal.Unlink(vrt_name)

        if partial.exists():
            partial.unlink()


if __name__ == "__main__":

    if sys.argv[1] == "--probe":

        require(
            all(
                gdal.GetDriverByName(d)
                for d in ("COG", "GTiff")
            ),
            "Required GDAL drivers unavailable"
        )

        print(gdal.VersionInfo("--version"))

    else:

        job = json.loads(
            Path(sys.argv[1]).read_text(encoding="utf-8")
        )

        run(job)