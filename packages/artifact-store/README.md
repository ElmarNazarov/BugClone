# bugclone-artifacts

Content-addressed artifact storage for BugClone (guide §6 `bugclone_artifacts`; Master FR-01,
FR-04, NFR-08, NFR-17, NFR-25, TH-06, TH-07, TH-12, TH-14, T-01, T-25). The store owns bytes only;
artifact metadata rows live in the API database.

## Public API (`bugclone_artifacts`)

```python
class FilesystemCAS:            # implements bugclone_domain.protocols.ArtifactStore
    def __init__(self, root: Path) -> None
    async def put_quarantined(self, project_id, stream, media_type, max_bytes) -> ArtifactRef
    async def put_bytes(self, project_id, data: bytes, media_type, classification) -> ArtifactRef
    async def publish(self, artifact_id, review: ScanReceipt) -> ArtifactRef
    async def get_stream(self, project_id, artifact_id, principal) -> AsyncIterator[bytes]
    async def read_bytes(self, ref) -> bytes
    def local_path(self, ref) -> Path | None
    async def delete(self, ref) -> bool
    # helpers: get_ref, get_quarantined, copy_to_path, usage_bytes, wipe_project, purge_quarantine (fs)
class S3CAS:                    # same interface on an S3-compatible bucket (boto3; AWS S3, MinIO)
def make_store(settings=None) -> FilesystemCAS | S3CAS
def sign_download(key: bytes, *, artifact_id, project_id, principal_id, ttl_s=300) -> str
def verify_download(key: bytes, token: str) -> DownloadClaims
def load_or_create_signing_key(path) -> bytes;  def signing_key(settings=None) -> bytes
def long_path(path: Path, *, force=False) -> Path      # Windows extended-length (\\?\) form near MAX_PATH
def translate_path_errors() -> ContextManager[None]   # "path too long" OSError -> StoragePathTooLongError
def is_path_too_long_error(exc: OSError) -> bool
class StoragePathTooLongError(BackendUnavailableError)  # 503 BACKEND_UNAVAILABLE + remediation
```

`stream` may be bytes, a sync/async iterable of bytes, or a sync/async file-like object
(`read(n)`, e.g. Starlette `UploadFile`).

### Layout

```
{root}/tmp/<random>.part                                  uploads in progress
{root}/quarantine/<artifact_id>.bin|.json                 raw bytes + metadata (PROJECT_RESTRICTED)
{root}/projects/<pid>/<classification>/<sha[:2]>/<sha>    published blob
{root}/projects/<pid>/<classification>/<sha[:2]>/<sha>.refs/<artifact_id>   reference markers
{root}/refs/<pid>/<artifact_id>.json                      artifact -> blob reference
```

S3 uses the same keys below an optional prefix. `ArtifactRef.storage_key` is the relative key
(`quarantine/<id>` or `projects/...`).

### Guarantees

* **Streaming limits** — `max_bytes` is enforced while streaming; the partial file is deleted and
  `PayloadTooLargeError` (`PAYLOAD_TOO_LARGE`, HTTP 413) is raised (NFR-08).
* **Integrity** — SHA-256 is computed while streaming, re-verified at publish, on `read_bytes` and
  while streaming downloads (`IntegrityError` on mismatch). A damaged blob is replaced by verified
  bytes on the next identical publish. `ArtifactRef.storage_key` must match the key derived from the
  reference fields, so a manipulated reference cannot point elsewhere (TH-12).
* **Atomicity** — temp file + `os.replace` (retried on Windows sharing violations); publish is
  restartable after a crash between moving the blob and writing the reference.
* **Dedup** — only within the same project *and* classification; never across privacy levels or
  projects. Blobs are deleted when their last reference is deleted.
* **Safe paths** — project and artifact ids must match `[A-Za-z0-9][A-Za-z0-9_-]{0,127}` and must
  not be Windows device names; digests must be lowercase hex; classifications are enum values.
* **Access** — `get_stream` raises `ArtifactNotFoundError` for principals without a role in the
  project (no cross-project existence disclosure, T-01) and `ArtifactAccessDeniedError` when a
  member lacks `artifact:restricted-read` (or the owner role) for `PROJECT_RESTRICTED`/`SECRET_REF`.
  Quarantined artifacts are never served by `get_stream`.
* **Private bucket** — objects are written without ACLs; when `create_bucket=True` the store creates
  the bucket and enables the public-access block where supported. Outages raise
  `BackendUnavailableError` without credentials in the message (NFR-17).
* **Long paths** — on Windows every store path of `WINDOWS_LONG_PATH_THRESHOLD` (240) characters or
  more, including the `.refs` marker directories and temp files, is used in its extended-length form
  (`\\?\C:\...`, UNC as `\\?\UNC\...`), so a long `BUGCLONE_HOME` works without the
  LongPathsEnabled policy. A path the host still refuses (`ENAMETOOLONG`, `WinError 206`, or
  `WinError 3` on a long path) raises `StoragePathTooLongError` (HTTP 503, `details.path_length`,
  `details.remediation`) instead of an unhandled `OSError` (500). Other packages that build long
  paths under the home (`bugclone_api.snapshots.build_git_snapshot`) use `long_path` and
  `translate_path_errors` too.
* **Download tokens** — `bcd1.<payload>.<mac>`: HMAC-SHA256 over the base64url canonical JSON claims
  (`aid`, `pid`, `sub`, `iat`, `exp`, `jti`), constant-time comparison before parsing, default TTL
  300 s, maximum 3600 s, `DownloadTokenInvalidError` / `DownloadTokenExpiredError` (HTTP 403,
  `details.reason`). Keys must be >= 32 bytes.

## Configuration (`make_store`, guide §4)

| Env var | Meaning | Default |
|---|---|---|
| `BUGCLONE_HOME` | home directory | `~/.bugclone` |
| `BUGCLONE_ARTIFACT_BACKEND` | `fs` or `s3` | `fs` |
| `BUGCLONE_CAS_ROOT` | filesystem store root | `{BUGCLONE_HOME}/cas` |
| `BUGCLONE_S3_BUCKET` | bucket (required for `s3`) | — |
| `BUGCLONE_S3_ENDPOINT_URL` | e.g. `http://minio:9000` | AWS |
| `BUGCLONE_S3_REGION` | region | boto3 default |
| `BUGCLONE_S3_ACCESS_KEY_ID`, `BUGCLONE_S3_SECRET_ACCESS_KEY` (`_FILE`) | credentials | boto3 credential chain |
| `BUGCLONE_S3_PREFIX` | key prefix | none |
| `BUGCLONE_S3_ADDRESSING_STYLE` | `path`, `virtual`, `auto` | `path` |
| `BUGCLONE_S3_CREATE_BUCKET` | create a private bucket if missing | `false` |
| `BUGCLONE_SIGNING_KEY_FILE` | download signing key | `{BUGCLONE_HOME}/signing.key` (generated, hex) |

`make_store` also accepts an `ArtifactStoreSettings`, an env-style mapping, or any settings object
exposing `artifact_backend`, `home`/`bugclone_home`, `cas_root` and `s3_*` attributes.

## Decisions

* Quarantined uploads are classified `PROJECT_RESTRICTED` (Master §9.3: raw imports are restricted);
  the final classification comes from the `ScanReceipt` at publish.
* `publish` requires `review.passed` (`PolicyDeniedError` otherwise) and a matching `artifact_id`;
  re-publishing with the same classification is idempotent, a different one is a `ConflictError`.
* `ScanReceipt.sanitized_sha256` is informational for the store: a sanitized derivative is stored
  separately (usually `put_bytes(..., PROJECT_SANITIZED)`).
* Store-level authorization is defence in depth only; full RBAC stays in the API.
* S3 uploads spool to a temporary file (8 MiB in memory, then disk) so limits are enforced before
  any byte reaches the bucket; `copy_object` limits single objects to 5 GiB (far above NFR-08).
* Extended-length paths are applied only near the limit (not to every path), so error messages and
  `local_path()` stay ordinary paths in the common case; `long_path(..., force=True)` is for tree walks
  (`rmtree`, backups) whose depth is unknown up front.
* The token `principal_id` is limited to 256 characters; tokens issued more than 60 s in the future
  are rejected (clock skew allowance).

## Contract gaps

* `DownloadClaims` and `ArtifactStoreSettings` are local models (not in `bugclone_domain`).
* `ArtifactStore` protocol in `bugclone_domain.protocols` covers only `put_quarantined`, `publish`,
  `get_stream`; `put_bytes`, `read_bytes`, `local_path`, `delete` and the helpers are additional.

## Limitations

* Concurrency control is per process (a lock around publish/delete). Several processes writing the
  same filesystem store are safe for distinct content; for identical content the last writer wins
  with identical bytes. Use S3 for multi-host deployments.
* `usage_bytes` walks the tree / lists the bucket; it is meant for periodic metrics, not hot paths.

## Tests

`uv run pytest packages/artifact-store -q`. The contract suite runs against `FilesystemCAS`, `S3CAS`
with an in-memory fake client, and — marked `docker` — `S3CAS` against an ephemeral MinIO container
(`bitnamilegacy/minio:2025.4.22`, override with `BUGCLONE_TEST_MINIO_IMAGE`; the upstream
`minio/minio` Docker Hub repository is no longer available). The container is named
`bctest-minio-*`, bound to a random loopback port and always removed. Without Docker those tests skip.
