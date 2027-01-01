# ReoWork

A local courtyard media browser with object detection, two-image change comparison,
and video tracking. Python/FastAPI serves a React UI; YOLO runs on your computer.
No images are uploaded to a cloud service and there is no face recognition.

## Search recent objects

Open **Search** to find people, animals, vehicles, or a specific detected type
(for example **dog**, **cat**, or **person**) across cameras. The default includes
today and the previous two calendar dates in each camera's timezone. Choose a
camera and inclusive from/through dates to narrow or extend the range. Filters,
pagination and the selected report survive refresh and browser navigation.

Search reads **already analyzed, retained results**; it never runs the model or
scans unprocessed files. Existing saved analyses are indexed on upgrade without
downloading weights. Image results include matching snapshots within multi-image
reports, not just the last picture. Repeated images show their most recent
completed analysis, so a newer result without that object suppresses older matches.
Video results appear once per clip, with object labels and recorded track offsets
that open the annotated video at the selected time. Invalid/missing frame-rate
metadata cannot provide reliable offsets. Track IDs are local to a clip, not
identities across cameras or recordings.

The result cards show camera-local capture time and its provenance. File
modification time is an estimate, not a confirmed upload or capture time.
Missing metadata and unavailable previews are indicated; dates cannot recover
analyses removed by retention. Failed/unprocessed media and object types excluded
by the original model/profile are not included. A search with no matches does not
prove the object was absent. Specific types are model labels, not descriptions
of appearance or identification of a particular person or animal.

## Start

Source setup requires uv, Python 3.11–3.14 (3.12 recommended), Node.js 20.19+ or 22.12+, and
**FFmpeg with libx264** on your PATH. On macOS: `brew install ffmpeg`.
The prebuilt Windows package below does **not** require Node.js.

From this repository:

```sh
uv sync --extra dev --python 3.12
test -f config.yaml || cp config.example.yaml config.yaml
# Edit config.yaml: workspace points to your images/videos or FTP upload folder.
cd web
npm ci
npm run build
cd ..
uv run reowork --config config.yaml serve
```

Open **http://127.0.0.1:8000**. In **Settings**, select the source folder on the
server, then explicitly enable watching if desired. Originals and generated
results are retained by default; configure cleanup only after reviewing its preview.
The app creates the workspace/output directories.
Alternatively, create a virtualenv and run `pip install -e '.[dev]'` instead of
`uv sync`; use `reowork` in that environment instead of `uv run reowork`.

The first analysis downloads `yolo26s.pt` (pretrained COCO detector).
Subsequent inference is offline. To run fully offline from the beginning, provision
weights beforehand and set `model` to their local path. Custom local YOLO detection
weights are supported. Only load trusted model files. Check Ultralytics' AGPL-3.0/
enterprise licensing terms before commercial distribution or deployment.

## Install or update on Windows

### Clean install: download, extract, double-click

1. On GitHub, open a successful **Tests and Windows package** Actions run and
   download the **reowork-windows** artifact (requires GitHub sign-in). Extract
   the artifact wrapper, then extract **reowork-windows.zip** to a new regular
   directory, for example `C:\Apps\Reo Work`. Do not run from inside a ZIP.
2. Install uv and FFmpeg (with libx264) on the Windows x64 computer:

```powershell
winget install --id astral-sh.uv --exact
winget install --id Gyan.FFmpeg --exact
```

3. Double-click **scripts\launch-windows.cmd**. On first launch it installs Python
   3.12 and locked Python dependencies, creates `config.yaml` only if missing,
   diagnoses prerequisites, then starts the app. Open **http://127.0.0.1:8000**.
   Keep the console open; Ctrl+C stops the server. Subsequent launches reuse the
   environment. Setup needs internet, disk space for PyTorch, and no administrator
   privileges for the app itself. FFmpeg installation may need elevation.

The launcher calls `powershell.exe -ExecutionPolicy Bypass` for this process only;
it does not change your saved execution policy and never runs `npm.ps1`.
Managed enterprise policies may still prohibit PowerShell; contact your administrator
instead of weakening policy globally. Paths containing spaces are supported.
Use regular directories: packaging/deployment rejects symlinks and junctions in
application paths to avoid writing outside the chosen destination.

The Windows scripts refresh the saved machine/user PATH, including when launched
from an older terminal or SSH session. Node.js is not needed on Windows. Python
and Python dependencies are installed by uv; internet access is required for setup.
Setup also encodes a tiny H.264 MP4 to verify that FFmpeg/libx264 actually works,
not just that an encoder is listed. Startup repeats this check and shows a warning
if videos are unavailable (image analysis remains usable). Missing model weights
are reported without downloading them during diagnostics. First analysis needs
internet unless trusted local weights were provisioned beforehand.

### Updates: preserve source media and application data

Stop ReoWork first. Back up `config.yaml`, your configured output directory
(normally `.reowork`, including SQLite history, masks and saved settings), OAuth
credentials, and source media. Extract the new inner application ZIP into a
**separate empty staging folder**, inspect it, then explicitly copy its allowlisted
application files over the existing installation. Do not replace or delete
`config.yaml`, `.reowork`, `.venv`, `local-config`, or your media workspace.
The package contains none of those local files. Run:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "C:\Apps\Reo Work\scripts\install-windows.ps1"
```

Then double-click the launcher again. Installation synchronizes dependencies
without rewriting existing configuration. Old unpackaged application files are
not automatically deleted. If you deliberately installed optional CUDA wheels,
rerun the installer with `-Cuda` after an update; lockfile synchronization may
restore the default PyTorch build. For an automated transfer/update, use explicit
`--update --install` below; there is no automatic destructive cleanup.

### Build a package or deploy from a source checkout

Build the frontend once on the packaging computer (Node.js required here only):

```sh
cd web && npm ci && npm run build && cd ..
python3 scripts/deploy_windows.py --package reowork-windows.zip --skip-build
```

The output path must not already exist. This works without SSH. The allowlisted
archive includes Python application source, the lockfile, example configuration,
README, Windows scripts and **prebuilt web/dist**; `yolo26s.pt` is included only
when present. No Node.js, private media, credentials, history or virtualenv is bundled.
This is an application package, **not a fully offline Python/FFmpeg installer**.

On Windows source checkouts, use `npm.cmd ci` and `npm.cmd run build` inside `web`
(not the PowerShell `npm.ps1` shim), then run `scripts\launch-windows.cmd`.

For SSH delivery, enable **OpenSSH Server** on Windows and allow SSH only through
the trusted-network firewall. From the packaging checkout:

From this Mac/Linux checkout, run:

```sh
python3 scripts/deploy_windows.py user@192.168.1.50 'C:\ReoWork' --install
```

Replace the SSH destination and target path. The target must be an **empty or new
directory**. SSH host-key confirmation and password/key authentication use your
normal SSH configuration. `--port 2222` selects another SSH port.

The script builds the web UI, creates an allowlisted archive, transfers it with
SCP, and extracts it on Windows. It includes `yolo26s.pt` if present; otherwise
the first analysis downloads the model. Credentials, local configuration, media,
analysis history, virtual environments, and node_modules are not transferred.
Run `cd web && npm ci` first if local frontend dependencies are missing.
`--skip-build` reuses an existing `web/dist`; omit `--install` to transfer without
running Windows setup.

To update an existing directory, **stop ReoWork on Windows first**, then run:

```sh
python3 scripts/deploy_windows.py user@192.168.1.50 'C:\ReoWork' --update --install
```

`--update` overwrites only the application files included in the package. It does
not delete other files or replace `config.yaml`, credentials, media, logs or
analysis history. `--install` synchronizes Python dependencies with the new lock
file while preserving existing configuration. Restart ReoWork after the update.
Without `--update`, a nonempty destination is rejected.

Start the app **on Windows**:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\ReoWork\scripts\start-windows.ps1
```

Open **http://127.0.0.1:8000 on Windows**. The app defaults to local-only; the transfer
does not enable LAN access or install an autostart service.
New installations copy the example configuration unchanged: watching, original
retention deletion, generated-output cleanup and Gmail are disabled by default.
Select a server-local source folder in **Settings**, then deliberately enable
watching. Configure your FTP server separately; ReoWork is not an FTP server.
For Gmail, securely provision a Desktop-app OAuth client JSON outside the media
workspace, configure the label and client-secret path in `config.yaml`, then run
`uv run reowork --config config.yaml gmail-auth` from the installation directory.
Enable `gmail.enabled` after setup; set `process_existing` deliberately to avoid
unexpectedly importing the entire labeled backlog.

### Windows video / FFmpeg troubleshooting

Full diagnostics (does not instantiate YOLO or download weights):

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\diagnose-windows.ps1
```

If the environment/dependencies are missing or damaged, rerun the installer.
If uv is missing, install it with WinGet and reopen the console. For a missing
model, provision trusted weights and set the absolute `model` path in config.
CPU operation is supported; a GPU is optional, not a startup prerequisite.

Video analysis requires FFmpeg with the `libx264` encoder, and **Application
settings → Analyze videos** must be enabled. If FFmpeg is not on the app's PATH,
ReoWork also searches the saved Windows machine/user PATH and WinGet link folders.
FFmpeg is a separate executable; Python dependencies alone do not install it.

After updating the app, run this diagnostic from its installation directory:

```powershell
.\.venv\Scripts\python.exe -m reowork.ffmpeg
```

It reports the selected executable and tests the same encoding command used for
video results. If FFmpeg is missing, install it, then **restart ReoWork**:

```powershell
winget install --id Gyan.FFmpeg --exact --source winget
```

For a portable or nonstandard FFmpeg installation, explicitly select its executable
before starting the app:

```powershell
$env:REOWORK_FFMPEG = 'C:\Tools\ffmpeg\bin\ffmpeg.exe'
.\.venv\Scripts\python.exe -m reowork.ffmpeg
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-windows.ps1
```

`REOWORK_FFMPEG` overrides automatic lookup and must point to a working executable
(do not include quote characters inside its value). The setting also works on other
platforms. The app preserves FFmpeg's error details when encoding fails, including
Windows closed-pipe errors, instead of only reporting “invalid argument”.
Retry failed video analyses after fixing FFmpeg; original media is unchanged.

### Access from a trusted local network

There is **no authentication**: anyone who can connect can view footage, submit
analyses and change application settings. Use this only on a trusted private
network; do not forward port 8000 through your router or expose it to the internet.
For access from elsewhere, use an SSH tunnel, VPN or authenticated HTTPS proxy.

For the Windows machine at `192.168.68.68`, either add to its `config.yaml`:

```yaml
listen_host: 0.0.0.0
allowed_hosts:
  - 192.168.68.68
```

Or pass these Windows launcher arguments:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-windows.ps1 -ListenAddress 0.0.0.0 -AllowedHosts 192.168.68.68
```

The equivalent CLI command is:

```sh
uv run reowork --config config.yaml serve --host 0.0.0.0 --allow-host 192.168.68.68
```

Add each IP or DNS name you intend to use. To explicitly accept **any Host
header**, set `allowed_hosts: ["*"]`, use CLI `--allow-host '*'`, or pass Windows
`-AllowedHosts '*'`. This disables Host-header protection (including protection
against DNS rebinding), so exact names are preferable. Keep the firewall
restricted to trusted devices. Same-origin browser checks still apply;
`"*"` does not enable cross-origin browser access. Partial wildcards such as
`*.example.com` are not supported.
Loopback addresses remain allowed. Host checks restrict request names, **not
client IPs**; use the firewall to restrict who can connect. On Windows, run this
once in **PowerShell as Administrator**, with the network set to Private:

```powershell
New-NetFirewallRule -DisplayName "ReoWork LAN" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8000 -Profile Private -RemoteAddress LocalSubnet
```

Restart the app, then open **http://192.168.68.68:8000** from the other computer.
`0.0.0.0` is a listen address, not the address to put in your browser. If the
server's LAN IP changes, update `allowed_hosts` or use a stable DNS name.
Browser-origin checks require the same scheme, host and port as the requested
service; unrelated websites are still rejected.

### Invalid HTTP requests in the server log

Port 8000 serves plain **HTTP**, not HTTPS. Use
`http://192.168.68.68:8000` (or your configured address), not `https://`.
HTTPS/TLS sent directly to that port, or other malformed traffic, can produce
`Invalid HTTP request received` warnings; the message alone does not identify
the sender or prove which protocol was sent. For HTTPS access, terminate TLS at
an authenticated proxy and forward plain HTTP to ReoWork.

The launcher rejects invalid requests with HTTP 400 and ignores late read
callbacks on connections already closing. This prevents a second error response
from triggering Uvicorn/h11's `SERVER ... MUST_CLOSE` traceback, including queued
Windows Proactor callbacks. Warnings remain visible; the fix does not hide them
or change camera processing. Launcher logs use plain text without ANSI colour
codes so they remain readable in Windows terminals and redirected logs.

## Using the UI

- **Cameras**, **History**, **Library** and **Settings** separate the main tasks.
  The mobile layout keeps touch-sized controls and stacks before/after images.
  Selection and navigation state are reflected in the URL for back/forward navigation.
- **Settings → Source folder** browses absolute folders on the **server computer**
  through `/api/source-folders`, not files on the browser's phone/laptop.
  Applying the folder updates `workspace_path`/`watch_enabled` through `PATCH /api/config`;
  source switching does not move or delete media. Resolve queued/running work
  before switching sources. Source paths and optional camera folder overrides must
  remain within the configured workspace where applicable. Connecting a new source
  disables source-retention deletion so it cannot inherit an old deletion policy.
- Health/status shows compute/model, FFmpeg, watcher, queue and recent errors.
  Profiles **fast**, **balanced** and **quality** trade speed for inference detail;
  they are starting points, not accuracy guarantees. Existing explicit settings
  remain important: inspect the chosen profile before applying it.
- **Camera masks:** use **Mask** beside an NVR image in the library, **Edit mask**
  on a dashboard card, or **Edit camera mask** in the image viewer. The editor
  overlays the original image with red exclusion zones. Choose Paint or Erase,
  select a brush size, and draw with a finger, mouse or pen. Scroll outside the
  drawing surface on phones. Undo/redo retains up to 10 drawing steps; Clear
  drawing only clears the draft. Save mask commits it. Cancel leaves the saved
  mask unchanged and warns about unsaved edits. Delete mask removes it entirely.
  Existing masks reload for editing. **Settings → Camera masks** also
  lists known cameras and lets you edit or delete their masks.
  A mask is shared by **camera ID across all folders**, not by dashboard card.
  Supported IDs are 1–64 letters, numbers or hyphens in
  `NVR_<camera-id>_<timestamp>` image names. Red zones exclude detections whose
  **bounding-box center** lies inside them; the model still sees the full image.
  Partially overlapping objects whose centers are outside remain reportable.
  Pixel-change regions are still calculated over the whole image; masks filter
  object detections and object-based scene changes, not raw pixel differences.
  Applies to new FTP/NVR image and comparison jobs, including manual analyses of
  those files. Each comparison image uses its own camera's mask. Videos, Gmail
  attachments and generic filenames are unaffected.
  Masks scale to image dimensions; check alignment after moving a camera or
  changing its aspect ratio. The editor works at up to 1280 pixels on the longest
  side to limit phone memory usage. Saved masks are opaque black/white PNGs
  (white ignores, black includes), limited to 4 MB, 8192 pixels per side and
  16 million pixels.
  Edits take effect on new submissions without restarting. Already-running jobs
  finish with the mask they loaded; queued jobs fail visibly if the mask changes
  before they start and can be resubmitted. Changing a mask invalidates cached
  analyses for affected files, but **does not rewrite old results or remove old
  events from the dashboard**. Saved reports record the mask digests used.
  Masks live in `<output>/masks/` (normally `.reowork/masks/`) and survive restarts
  and deployment updates. Back up that folder with your application data;
  clean-install deployment packages do not copy it.
- The main-page **Latest detections** dashboard shows the latest picture with
  matching detected objects per FTP camera, newest filename capture time first.
  Single pictures and static/unchanged objects qualify; a comparison is not required.
  Use **People**, **Vehicles** or **Animals** to find that category's last detection
  independently for each camera; **All detections** includes all object classes. Vehicles include
  cars, trucks, buses, motorcycles and bicycles; animals use the detector's
  supported animal classes.
  The landing page has one section for every known camera, including cameras
  with no matching event. If a camera ID appears in several folders, its section
  shows the newest matching event across those folders; comparisons still never
  mix folders. The newest matching event overall keeps the **LATEST MATCH** badge.
  Use **Rename** on a camera section to save a friendly name (up to 80 characters),
  or save a blank name to restore **Camera 00**. Names follow the camera ID across
  folders, persist in the output SQLite database across restarts and deployment
  updates, and do not change filenames, masks or historical analyses.
  Enable **Build snapshot videos** on an individual camera section to generate a
  clip for new ten-minute investigations with at least two pictures. This is off
  by default, saved per camera ID across folders, and independent of the
  **Analyze videos** switch (it does not run video object recognition).
  Each annotated snapshot is held for **one second**, in capture order, including
  the window baseline: five snapshots make a five-second time-lapse. Actual gaps
  between captures are compressed, so this is not continuous footage.
  Clips are silent H.264 MP4s, scaled down without upscaling to fit **960x540**,
  using CRF 28 compression and fast-start playback. The viewer shows duration,
  dimensions and actual file size. Tap **Load snapshot video**, then play;
  clips are never loaded or played automatically. File size varies with image
  complexity and snapshot count; there is no fixed size guarantee.
  FFmpeg with libx264 is required (the same Windows installation used for video
  analysis). Enabling the setting checks the encoder and reports failures.
  Encoding failures appear as failed analyses rather than silently missing clips.
  Changing the setting invalidates affected investigation caches but reuses
  unchanged snapshot detections. Queued jobs reject a changed setting; running
  jobs finish with their submitted setting. Single-picture investigations,
  Gmail, generic filenames and explicit two-image comparisons do not generate
  clips. Existing results are not rewritten. MP4s are saved in the output
  directory with each analysis and follow the daily retention policy below.
  Cards identify the camera and picture folder, show an annotated thumbnail and
  object counts for that picture (not unique individuals across the window).
  Select a card to open its existing image/comparison analysis without submitting another job. Detection
  refreshes automatically about every five seconds.
  Use **All analyses** on a camera card, or the **Camera analyses** section below
  the dashboard, to browse every retained analysis for that camera ID across
  folders—not just scene changes or the global recent-50 list. This includes
  standalone/static images, ten-minute investigations, explicit comparisons,
  NVR-named uploaded videos, failed jobs and queued/running analyses. Rows show
  camera-local capture time, folder/filename, status, snapshot count and
  **Video available** when the saved result includes a clip. Open a row to view
  its saved analysis without rerunning recognition.
  History loads 20 compact rows at a time with **Load more analyses** for older
  pages and **Refresh analyses** for new results or updated status. It does not
  automatically download pictures or videos. Friendly names follow the camera
  selector. Gmail attachments and unidentified filenames are excluded; retired
  analyses disappear under the existing retention policy.
  The paginated endpoint is `/api/cameras/<id>/analyses?limit=20&cursor=<opaque-cursor>`
  (maximum page size 100).
  Completed `NVR_<camera>_<timestamp>` image analyses and explicit comparisons
  are included. Investigation snapshots are also eligible: the card opens the
  actual detected snapshot and its annotation, even if a later picture is empty.
  Pictures with no matching objects do not replace the last detection. Gmail,
  unidentified filenames, failed/pending jobs and uploaded videos are excluded.
  All retained history is searched, not just the latest 50 analyses. Existing
  saved detections appear immediately, without reanalysis. Capture times are
  camera-local; keep camera clocks synchronized. Detections are model estimates,
  not confirmed identities. The JSON endpoint is `/api/detections?category=all`
  (also `people`, `vehicles`, or `animals`). The existing `/api/activity` endpoint
  remains available for latest moved/appeared/disappeared scene changes.
  Dashboard reads use persistent, indexed detection summaries rather than parsing
  every saved report on each refresh. Each completed analysis atomically saves its
  newest matching snapshot for each category; deleting an analysis also deletes its
  summaries, allowing the next retained match to appear. On the first startup after
  this update, existing results are indexed once. That startup can take longer on a
  large history, but does not rerun YOLO or rewrite reports. Later restarts and
  refreshes reuse the index.
  **Recent analyses** loads lightweight job metadata through
  `/api/jobs?summary=true`; the full `/api/jobs/<id>` result is fetched only when
  selected. The existing `/api/jobs` response remains available for compatibility.
  Hidden/inactive views pause polling; slow polling requests finish before another
  is scheduled.
- Under **Application settings**, turn **Analyze videos** off to exclude videos
  from FTP watching, Gmail import and manual analysis. The switch takes effect
  immediately and is saved in the output SQLite database across restarts and
  deployments. `analyze_videos` in YAML supplies the initial default; a saved UI
  choice takes precedence, including for CLI analysis.
  Images continue processing normally. Existing files, emails and historical
  results are retained. A video already running finishes; queued videos fail
  explicitly if disabled before execution. Gmail emails containing skipped
  videos are retained (even with permanent deletion enabled), and retried when
  videos are enabled again, without reanalyzing their completed image attachments.
  FTP videos skipped while disabled require a new file change or manual selection
  after re-enabling; the watcher does not backfill old videos.
- Browse folders and subfolders using **Library** and breadcrumbs. The listing
  refreshes automatically. Select an image to see labels, confidence and boxes.
- Select a video to queue processing. Progress appears while frames are analyzed;
  the result is an H.264 MP4 with boxes, per-clip track IDs and trails, plus a track
  summary. Audio is omitted from the annotated copy; source files are not modified.
  Browsers may not preview AVI/MKV or some MOV codecs, but the processed MP4 is
  playable if OpenCV can decode the input.
- Choose **Compare images**, then select **A (before)** and **B (after)**.
  Results mark appeared, disappeared, unchanged and likely moved objects, with
  pixel-change regions and displacement arrows. Choose another image to start a
  new pair. The two pictures must show the same stationary camera view.
- Recent analyses include jobs created by the watcher. Select a history item to
  reopen its output. **Open JSON** exposes the full report, including trajectories.

Detection supports common COCO categories such as people, cars, bicycles, cats
and dogs; it does **not** recognize every courtyard object. Two-image matching
uses class, position and overlap, not identity recognition. Objects moving too
far may appear as a disappearance plus an appearance. Occlusion, similar objects,
shadows, foliage, darkness and camera movement can cause misses or false changes.
Track IDs can switch under occlusion and reset for every video. This is an
observational prototype, not a security alarm or reliable person identification.

### Small objects and nighttime footage

The default is YOLO26s with a **1280-pixel inference size**, rather than the
earlier YOLO11n/640 setup. On the supplied 4K courtyard image `p1.jpg`, this
recognizes the cat at approximately 50% confidence while retaining the 35%
confidence cutoff. It is a verified improvement on that image, not a guarantee for
all lighting, poses, cameras, or objects. Overlapping tiles were evaluated but
misclassified this animal, so they are not enabled.

For an existing configuration, update both settings and restart the server:

```yaml
model: yolo26s.pt
inference_size: 1280
confidence: 0.35
```

Then select the image again. Model/inference-size changes invalidate cached
analyses; old history entries remain historical results. Inference size also
applies to video tracking. The larger model and resolution cost more CPU/GPU time;
reducing `inference_size` to 640 is faster but can miss distant animals. A zero
detection result is **not evidence that nothing was present**. Reducing confidence
alone exposes false positives and is not the fix for this image.

## FTP-folder watching

Configure your camera's FTP server separately and point `workspace` at its local
upload directory. ReoWork does not host an FTP service or poll a remote FTP server.
Prefer a protected FTPS/SFTP-capable ingest service rather than exposing plain FTP.

```sh
uv run reowork --config config.yaml serve --watch  # UI + automatic analysis
uv run reowork --config config.yaml watch         # headless
```

Alternatively, set `watch_enabled: true` in `config.yaml` to enable watching on
every normal `serve` startup, alongside Gmail intake if enabled.

The recursive watcher processes new/changed supported files. On startup it also
scans the **five newest NVR pictures per camera ID and folder**, ordered by filename
capture time, to recover recent activity after downtime. Each selected picture
uses the normal analysis path, including its own ten-minute lookback in previous
mode; that context can contain more than five pictures. Valid completed results
are reused, so repeated restarts do not create duplicate jobs or repeat inference
for unchanged cached snapshots. Failed recent analyses are retried.
This is a bounded catch-up scan, not a replay of the entire outage or library.
Gmail downloads, original videos, generic filenames and the configured fixed
reference are not included in the startup scan. When retention is enabled,
pictures already older than 48 hours by modification time are excluded.

A file must have a nonzero, unchanged size/mtime for
`stable_seconds` before submission. Configure this interval longer than upload
pauses; a temporary name followed by an atomic rename is preferable. The pipeline
also checks for changes during queuing/processing and records failures explicitly.
Failed files are retried on a new filesystem change, or by selecting them in the UI.

`reference_mode: previous` recognizes FTP names such as
`NVR_00_20261025202232.jpg`: `00` is the camera ID and `20261025202232` is its
`YYYYMMDDHHMMSS` capture timestamp (camera-local time, with no timezone assumed).
For each recognized NVR image, automatic FTP processing and manual image analysis
look at **all available earlier snapshots from the same folder + camera ID in the
preceding 600 seconds**, including one captured exactly ten minutes earlier.
The window ends at the selected image's filename capture time, not the current
clock or upload modification time. Future/equal-time files and other cameras or
folders are not used. There is no three-image limit.

Snapshots are analyzed in chronological order and **neighboring snapshots are
compared**, preserving movement that happened mid-window even if the latest frame
is unchanged. The UI shows the actual snapshot count, a timeline to select each
step, before/after images, annotations and per-step counts. These counts are not
unique individuals across the whole window. Camera masks apply throughout.
Unchanged snapshots reuse cached detections; changed files, inference settings or
masks invalidate that cache. New arrivals in an old window invalidate the overall
investigation cache when that image is selected again.
Overlapping windows share immutable annotated snapshots using hard links to avoid
duplicating the same JPEG for every investigation. On filesystems without hard-link
support, the app logs a warning and copies those annotations instead.

Context is discovered from files on disk, including after a restart. If no earlier
image falls inside the window, the image is analyzed alone, with an explicit
notice. Files missing from disk cannot be recovered from thumbnails. The window's
file set is captured at submission; changed/deleted/corrupt context files fail the
job visibly rather than silently using an incomplete window. As with other FTP
uploads, use temporary filenames followed by atomic rename to avoid partial files.
Late arrivals look back from their own capture time, never from a newer picture.
Existing history is not rewritten: saved two-minute results still display their
original window length. New ten-minute submissions do not reuse a two-minute job,
but still reuse unchanged snapshot detections. Startup submissions reuse valid cached results
or create new analyses if inputs, settings or camera masks/video preferences changed.

Names that do not match this format retain a separate folder-only previous-image
baseline; use one folder per camera for those names. Only these generic baselines
reset on restart. Explicit **Compare images** selections still compare exactly the
two chosen images, without a lookback window. Gmail and video behavior is unchanged.
Recognized camera IDs and capture timestamps are included in the processing log.
Use unique camera filenames. For generic names, if the previous file was
overwritten/deleted, the watcher warns and starts a new baseline.
`reference_mode: fixed` still uses `reference_image` for automatic FTP comparisons.
The fixed reference itself is excluded from watcher processing. Video tracking is
independent of still-image references.

## Gmail intake

The optional `gmail` configuration imports image/video attachments from an exact
user-label name, including spaces and capitalization. Set `gmail.client_secret`
to a local Google Desktop-app OAuth client JSON, then authorize:

```sh
uv run reowork --config config.yaml gmail-auth
uv run reowork --config config.yaml serve --gmail
```

Set `gmail.process_existing: true` to import existing labeled messages as well as
new arrivals; this omits the Gmail date query for the initial backlog.
Keep `gmail.permanent_delete: false` for read-only access that retains all emails.
The Gmail status panel reports the connected account, label and intake errors.

Newly processed Gmail attachments also write `<output>/gmail-detections.csv`.
Each row contains the email's **received timestamp in UTC** (not camera capture
time), the camera from the first `[bracketed name]` in the decoded subject, and
detected object counts, plus the local file and email/attachment identifiers.
Missing camera names are recorded as `Unknown` with a warning; empty detections
are recorded explicitly, not interpreted as proof that nothing was present.
Videos report counts of per-clip tracks. Retries and restarts do not duplicate
rows. The CSV is regenerated atomically from SQLite, including on startup.
Emails already marked processed before this feature are not backfilled.

## Configuration and storage

See [`config.example.yaml`](config.example.yaml). Save configuration as UTF-8;
a UTF-8 BOM from Windows PowerShell is also supported. Paths are relative to the YAML file;
without a config file, defaults are relative to the current working directory.
`REOWORK_CONFIG` can select the configuration file. Use absolute paths for custom
model weights. `inference_size` controls the longest input side in pixels (320–4096;
YOLO rounds up to its model stride). Thresholds control confidence, pixel differences, minimum region
area, centroid movement and maximum matching distance (fraction of image diagonal).
Comparison scales a same-aspect-ratio reference to the current image's resolution;
all reported boxes/displacements are in **current-image pixels**. It does not
register camera motion or perform optical flow.

Each analysis writes `<output>/<job-id>/result.json` and `annotated.jpg` or
`annotated.mp4`. `<output>/results.sqlite3` stores jobs, failures, progress, reports,
image detections and comparison changes; video trajectories are in the JSON report
and SQLite result JSON. Results are cached by source path/size/mtime and settings.
Deleting an artifact invalidates that cache. Jobs interrupted by a restart become
failed and can be resubmitted.

### Daily retention cleanup

**Original media deletion and generated-output cleanup are disabled by default.**
This intentionally changes earlier versions, whose single retention switch could
delete FTP originals automatically. Existing `config.yaml` is never rewritten:
review any previously enabled retention settings when updating.

`retention_enabled` controls generated analysis output/history cleanup.
`source_retention_enabled` separately permits eligible source-original deletion.
`retention_days` and `source_retention_days` configure their independent age limits
(each initially 2 days). Enabling output cleanup alone does **not** authorize
deleting originals. In Settings, preview candidates and explicitly confirm before
enabling source deletion. Back up originals outside the workspace first.
Preview is not a guarantee that files will remain unchanged before cleanup runs.

When explicitly enabled,
While the server or a watch command is running, it runs once per local calendar
day just after midnight. Startup catches up if cleanup has not run that day.
it applies the configured age limits, not dated folder names:

- Eligible FTP pictures are aged by file modification time, not the camera's filename
  clock. With source deletion enabled, pictures strictly older than `source_retention_days`
  are deleted; empty parent folders
  are removed without deleting the workspace itself.
- With output cleanup enabled, completed or failed non-Gmail analyses older than
  `retention_days` (job creation time)
  lose their generated JPEGs, JSON, MP4s, history rows and detection/change rows.
  Their events disappear from the dashboard. Old unreferenced shared annotations
  and old snapshot detection-cache entries are also pruned.
- Gmail downloads and Gmail analysis history, original uploaded videos, configured
  fixed-reference images, camera masks/names/video preferences, OAuth credentials,
  model weights, configuration and unrelated files are preserved. Known cameras
  remain listed even when all their retained activity expires.
- Cleanup runs between analyses and protects every input of queued jobs.
  Symlinks are not followed for deletion, and unknown files in analysis directories
  are left alone. Failures are logged and retried; cleanup status/errors are
  exposed in `/api/config` and the settings panel on page reload.

Set **both** `retention_enabled: false` and `source_retention_enabled: false`
to disable both cleanup policies. YAML changes require a restart; Settings changes
are saved as application settings. Keep backups elsewhere if footage must survive
an explicitly enabled retention period.
SQLite reuses freed database pages; its file does not necessarily shrink after
old rows are deleted.

Only workspace media are browseable; traversal, output folders and symlinks leading
outside the workspace are rejected. The API is unauthenticated and defaults to
**127.0.0.1** with trusted Host and same-origin checks. Explicit LAN binding is
supported as described above. Do not expose it through a
public reverse proxy without adding authentication. Run one process/worker per
output directory: the model and video jobs use a single worker to isolate tracker
state. Both API and watcher share it. Large clips can take time and consume disk;
queued/running jobs can be cancelled through the job controls.

## CLI and development

```sh
uv run reowork --config config.yaml analyze camera/image.jpg
uv run reowork --config config.yaml analyze camera/before.jpg camera/after.jpg
uv run reowork --config config.yaml analyze camera/clip.mp4

# Backend on port 8000, Vite on port 5173 with /api proxy
uv run reowork --config config.yaml serve
cd web && npm run dev
```

All CLI paths refer to files inside the configured workspace.

```sh
uv run ruff check reowork tests
uv run ruff format --check reowork tests
uv run pytest -q
cd web && npm run build && npm run lint && npm test
```

The deterministic tests use synthetic media and a stub detector; video tests
exercise real FFmpeg encoding. To also run real YOLO detection and tracking against
the bundled Ultralytics sample image, supply downloaded local weights:

```sh
REOWORK_TEST_MODEL=/absolute/path/yolo26s.pt uv run pytest -q tests/test_model.py
```

An optional regression also checks the real cat through the full analysis pipeline,
without copying private courtyard pictures into the test suite:

```sh
REOWORK_TEST_MODEL="$PWD/yolo26s.pt" \
REOWORK_TEST_COURTYARD="$PWD/ftp_folder/p1.jpg" \
uv run pytest -q tests/test_model.py
```

### CI coverage versus real hardware validation

GitHub Actions runs Python lint/tests and frontend lint/tests/build on Linux,
macOS and Windows. Windows adds PowerShell syntax/parameter checks, paths with
spaces, unprivileged junction rejection, launcher preservation of existing config,
bundled UTC/Europe-Bucharest timezone data without system IANA files,
and real HTTP readiness with an injected dummy detector. CI creates the Windows
app artifact with prebuilt frontend. It uses CPU PyTorch; **it does not validate
CUDA, NVENC, real YOLO accuracy or unattended hardware reliability**.

On the intended Windows GPU machine, validate separately:

1. Run `nvidia-smi`; record driver, GPU and compute capability. Confirm sufficient
   VRAM and a driver compatible with the selected PyTorch CUDA build.
2. Explicitly run `install-windows.ps1 -Cuda` (large optional download). Confirm
   `torch.cuda.is_available()` and the reported device, then analyze representative
   daytime/nighttime images and a real clip with trusted local weights. Record
   timings, peak memory, misses and false positives for each profile.
   The installer selects CUDA 13.0 wheels for current GPUs and a pinned CUDA 12.6
   PyTorch/torchvision pair for Pascal/Volta (compute capability 6.x/7.0).
   `-CudaIndexUrl` permits an explicitly chosen compatible wheel index. Wheel
   availability, driver support and actual inference must be verified on your
   machine; these optional combinations are not exercised by CI.
3. Run the FFmpeg diagnostic for CPU libx264. For **NVENC**, check
   `ffmpeg -encoders` for `h264_nvenc` and actually encode a sample on that machine;
   encoder listing alone is insufficient. Test the configured NVENC path and its
   CPU fallback with video playback, seeking and output dimensions. Installing
   CUDA PyTorch does not install FFmpeg or prove NVENC works.
4. Start via the `.cmd` launcher from a path with spaces, test trusted LAN access
   only if configured, restart, and verify config/history/masks/source files persist.
   Test watcher reconnects, source switching, queue cancellation and long-running
   processing; preview retention on disposable copies before enabling deletion.

Later scope: alerts, cross-clip tracking and authenticated remote access.
