# Azure Blob delivery

## Access and authentication

Use the actual storage account, container and collection prefix confirmed by the storage owner. A configuration value looks like https://exampleaccount.blob.core.windows.net/imagery/2026/pilot (fictitious). The package does not accept a SAS query string, embedded password or non-HTTPS URL. It uses the currently authenticated AzCopy session. Obtain approved portable AzCopy and sign in with `azcopy login` under the same account that runs the uploader. Access must allow list/read and write to the chosen location; ask the storage administrator for the minimum authorized access. Do not share tokens, access keys, subscription or tenant identifiers, or real configuration in Git.

Use a separate prefix/control registry for a distinct collection. The uploader pins one destination in its local receipt directory after its first real run and rejects a destination change. If reusing legacy receipts, it checks that their stored URLs have the same destination prefix. Have a human confirm the destination before starting. This is not an automatic routing system for mixed regions.

## Two-terminal operating model

Terminal 1: `python -m cog_pipeline --config config.json convert`

Terminal 2: `python -m cog_pipeline --config config.json upload`

Start Terminal 2 once a manifest exists. Run `upload --dry-run` first and use `upload --once --limit 1` for the initial real transfer. If visual QA is mandatory before upload, do not start continuous upload until the batch has been reviewed; continuous operation only requires the automated PASS record. The uploader discovers new appended batches by re-reading the manifest and per-batch JSON each scan. With two workers it processes up to four pending checks per continuous scan, prioritizing files not already in Azure. `upload --once` without a limit checks all currently available candidates.

The uploader creates no image service. It copies only COG .tif payloads to a flat prefix. It skips intermediate files, vendor metadata and the master registry. No local outputs are deleted. No Azure blobs are deleted or overwritten.

## Duplication and verification

| Situation | Behavior |
|---|---|
| No blob with target filename | Check local output signature and SHA-256 against QA; upload with no overwrite, MD5 and length check |
| Matching remote filename, byte length and MD5 | No upload; write VERIFIED_SIZE_MD5 receipt |
| Matching name and length but no remote MD5 | Default: no overwrite, report unverified; can opt into EXISTING_SIZE_ONLY for historical blobs |
| Same name, different size or MD5 | Conflict; no overwrite |
| Existing case-only name variation | Conflict; no new blob |
| Local file missing without matching prior receipt | Report missing; do not infer successful transfer |
| Prior receipt and remote properties match | Skip transfer/recheck of unchanged local file; receipt remains usable |

The code compares a base64-encoded MD5 digest to Azure's Content-MD5 property; MD5 checks for accidental corruption, not authenticity. Local QA uses SHA-256. The remote check compares stored MD5 metadata and size; it is not a full independent download and rehash of the remote blob. A missing MD5 means byte identity has not been established. If full byte-level remote verification is required, independently download to a separate path and compare the SHA-256 against the original QA record.

Receipts in Azure_Tile_Transfers record batch/tile, filename, byte length, local SHA-256, remote MD5, destination, status and time. They are private operational records.

## List Azure before and after

```powershell
python -m cog_pipeline --config config.json azure-inventory
python -m cog_pipeline --config config.json upload --dry-run
```

The CSV export lists flat TIFFs in the configured prefix. Dry run does not calculate local/remote hashes or write upload receipts. The console distinguishes new uploads from existing-name checks and previous receipts. It does not count all QA-passed files as new uploads.

## Transfer errors

- Login or access errors: rerun the authorized AzCopy login and ask the storage administrator to confirm list/read/write permissions and network access. Do not broaden access or share tokens.
- InvalidBlobOrBlock: inspect the AzCopy job log. This package uses `--blob-type=BlockBlob --overwrite=false --put-md5 --put-blob-size-mb=256 --check-length=true`, matching the proven earlier single-PUT approach for files under the threshold. It is not a universal repair for block upload errors. For larger COGs or persistent failures, ask storage support to investigate the blob, SDK version and service limits. Do not delete or overwrite conflicting blobs to force success.
- An upload may finish while the local process stops before writing a receipt. Next run compares the remote properties and records a matching object.
- For transient list/auth failures the uploader exits with an error; fix the issue and rerun. Per-file transfer errors are reported and may be retried during continuous polling. Stop persistent failures instead of allowing endless error logs.

## Limited local storage

Because the uploader retains local files and copies only TIFFs, **Azure per-tile receipts do not certify that all batch files have been backed up**. Never delete an entire local batch on a TIFF-only Azure count. Copy metadata, QA reports, batch manifest and other required artifacts to an approved private archive, and verify the complete batch separately.

Full local/network archive verification:

```powershell
python -m cog_pipeline --config config.json verify-copy Batch_0001 "F:/VerifiedArchive/Batch_0001"
```

Only after visual QA and a verified full copy, optionally record the full-batch attestation as a file named Batch_0001.confirmed.txt under the control Transfer_Receipts folder:

```text
QA=PASS
TRANSFER=VERIFIED
DESTINATION=F:/VerifiedArchive/Batch_0001
```

The controller recognizes a fresh receipt when it next runs/polls. This is an explicit operator attestation, not independently checked by the receipt reader. Never use it for unverified transfers. Keep the receiver's complete copy and permanent control folder. Manual cleanup is outside the program; confirm your retention policy, back up the permanent control directory, verify the archive, then remove only the appropriate staged batch if authorized. Do not remove source imagery, in-flight folders or control files. If space is low but the batch cap is reached, inspect free-space reservations and untransferred batch count.
