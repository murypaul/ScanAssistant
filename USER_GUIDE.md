# User guide

*[Version française disponible ici](USER_GUIDE.fr.md).*

This guide covers the full workflow: creating a campaign, running a
capture session, and everything the interface can do. For installation,
see [`README.md`](README.md).

The interface is in French by default, and this guide gives the English
labels. To switch: **Fichier > Préférences… > Général > Langue**, choose
**English**, then restart the app.

## Overview

A **campaign** is one digitization run: a folder tree, a settings file, and
an inventory (a CSV list of names to assign, in order). Once a campaign is
open, **capture mode** does the rest of the work:

1. You drop a negative on the light table and shoot. The camera (or its
   transfer tool) writes the RAW file into a watched folder.
2. The app detects the new file, waits until it stops growing (the copy is
   finished), then moves and renames it against the next inventory entry.
3. A preview appears with the detected crop and a confidence indicator.
4. TIFF, JPEG master, and JPEG positive exports are generated in the
   background, with metadata attached.
5. You load the next object. The previous one is automatically accepted
   once the next one arrives — reject it first (`R`) if something was
   wrong.

Nothing is ever deleted: a rejected RAW is moved to `REJECTED/`, a replaced
file goes to `BACKUP/`, and the watched folder is only ever cleared of
files that have been safely ingested.

A **Book** campaign, for registers, has no list: names come from the call
number and the page. See [Book mode](#book-mode-registers).

## Creating a campaign

From the home screen, **New campaign** opens a short wizard:

1. **Identity** — name, description, operator, institution, medium, and
   the **Capture mode**: **Negative (inverted positive)** (the workflow
   most of this guide describes), **Master (TIFF + JPEG, no inversion)**
   for objects such as coins (see [Master mode](#master-mode-objects-coins)),
   **Simple (RAW only)**, or **Book** for registers, whose wizard has only
   three pages (see [Book mode](#book-mode-registers)).
2. **Folders** — where the campaign lives, and which folder to watch for
   incoming files (files dropped there get moved into the campaign once
   verified).
3. **Naming** — choose where the names of the images come from. **CSV
   list**: pick the inventory file; the app detects its dialect and lets
   you confirm which column holds the names, with a preview and a
   validation report before anything is imported. **Idno labels**: no
   file is needed, each series is named after the idno read on its label
   — see [Naming by idno](#naming-by-idno).
4. **Shooting and cropping** — default orientation, output size mode,
   margins, whether automatic framing is on. In *Simple* mode (RAW only,
   files renamed and moved with no crop detection and no TIFF/JPEG/positive
   exports at all) the Framing and Exports wizard steps are skipped, since
   neither applies. In *Master* mode this step becomes **Square frame**.
5. **Exports** — settings for TIFF, JPEG master, and JPEG positive. The
   positive is rendered by a density-domain engine that reconstructs the
   darkroom print process (film base, then film response, then paper
   response) instead of stretching an already-inverted image — see
   [Positive calibration](#positive-calibration).
6. **Metadata** — IPTC fields written to every export (creator, institution,
   copyright, collection, keywords).
7. **Summary** — review, then create. Everything here stays editable later
   from the project screen.

A campaign that already exists is never overwritten: the wizard asks for
another name.

## The project screen

Opened outside capture mode. A **Start capture** button sits below the
tabs at all times — faster to reach than the menu or the shortcut.
Tabs: **Summary**, **Folders**, **Capture**, **Framing**, **Exports**,
**Metadata**, **CSV** (called **Images** for an idno campaign, where it
lists one row per image taken; a table of the inventory — search, filter by
status, jump the cursor to a `todo` row, or right-click a `done` row and
choose **Redo this image…** to send it back to waiting for a fresh
capture under the same name — nothing already produced for it is touched
until the new shot actually arrives, at which point the usual
name-conflict prompt lets you decide what happens to the old files;
available here or while paused, never during active capture),
**Export queue** (same
read-only list as the capture screen's own dock — name and derivative
kind for every task still pending, live even outside of an active
capture session, e.g. while Statistics' "Regenerate selection" is still
draining in the background), and **Log** (today's events, filterable,
with a shortcut to the log folder).

Every setting change is applied and saved immediately — there's no separate
save step.

For an idno campaign, the naming settings sit in the **Capture** tab under
**Names from idno labels**; they are read-only while a capture is running.

The **Summary** tab has a **Reset campaign…** button (confirmation
required) to start the campaign over: every row goes back to todo, the
cursor returns to the start, and the TIFF/JPEG exports produced so far are
deleted (they're always regenerable from the RAW). Captured negatives are
never deleted — they're moved into a dated folder under `BACKUP/` instead,
so the RAW folder becomes empty and ready for new captures under the same
names without losing anything. The `UNNAMED/` folder, if any, is moved
there too. Campaign settings themselves aren't touched.

For a Book campaign, the screen differs: see
[After the session](#after-the-session).

## Capture mode

Menu entries show their key; unavailable ones are greyed out. Operations
that cannot run together (capture, recentering, Check frames, copy) are
refused with a message.

Full-screen-capable, one image at a time:

```
┌──────────────────────────────────────────────────────────────────┐
│ File  Project  Capture  Processing  Metadata  View  Help          │
├──────────────────────────────────────────────────────────────────┤
│  NEG_00125            ● RELIABLE 0.94                              │
├──────────────────────────────────────────────────────────────────┤
│                                                                    │
│                  [ current image preview ]                        │
│              detected crop overlaid, color-coded                  │
│                                                                    │
├──────────────────────────────────────────────────────────────────┤
│  next: NEG_00126   export queue: 2   127/842 · 15%                │
│  TIFF written (NEG_00124)                            ● CAPTURE    │
└──────────────────────────────────────────────────────────────────┘
```

Nothing is ever drawn on top of the image itself except the crop overlay
— name, confidence, and progress live in bars above and below the
preview. The crop overlay is green (reliable), orange (needs a look), or
red (couldn't be determined — falls back to the full frame); it carries
a dark keyline on both sides of its color so it stays visible whatever
the negative's own cast happens to be. Press `T` to preview the crop
actually applied instead of the raw frame with an overlay.

In a negative campaign, the photo appears as soon as it arrives, under a
grey veil until its frame is found. `R` rejects it at once. `Enter` accepts
it as soon as the frame is found. If the next photo arrives first, the
previous one is kept and its exports wait for the frame. If no frame is
found within 30 seconds, the veil lifts and a banner says so: press `C`, or
reopen the image and press `C`. The history marks an image left before its
frame was shown as **Frame not seen**: click it to check. To turn the veil
off, untick **File > Preferences > General > Veil the photo until its frame
is found**.

A small, translucent luminance histogram sits in a corner of the preview
— a quick read on exposure at a glance. It follows the plain negative
view only, not the master preview toggle above. There is no positive
preview during capture: judging tone belongs to the dedicated
[Positive calibration](#positive-calibration) screen, after capture — see
below. Capture itself is judged on the raw negative and its histogram,
which is enough to catch an exposure problem at a glance.

After each RAW shot, the information bar reports blown highlights,
measured on the sensor data (not on the preview), about half a second
after the preview appears: **RAW highlights: OK**, or **RAW highlights
clipped: R 0.40 %, G 0.15 %** (the channels above the threshold). If the
measurement fails, it reads **RAW highlights: not measured, RAW safe**:
the shot is intact. Nothing is shown for a TIFF, PNG or JPEG file. The
histogram carries a red mark at its top right when the RAW is clipped, and
a blue mark at its top left when more than the threshold of the preview's
pixels are pure black. The threshold is 0.1 % of the photosites; change it
with `thresholds.highlight_clip_pct` (0.01 to 50) in `config.json`
(no field in the preferences).

**Capture ▸ Rename current image…** renames the image currently in
review — its RAW, sidecar, and any already-produced exports all move
together, in place. In *Simple* mode, where renaming on the fly is the
main way an operator corrects a name, it's bound to a dedicated key (`N`)
instead of living menu-only. Renaming onto a name that's already in use
opens the same [name conflict](#name-conflicts) panel a naming clash on
an incoming file gets — reusing a name on purpose (redoing a bad shot)
is a normal thing to do, not a dead end.

If a capture arrives once every inventory row has already been used, the
same rename field opens automatically, empty, right on the capture
screen — type a name and press Enter to file that image under it, no
need to add a row to the CSV and wait. Escape leaves it stuck waiting;
it reopens on the next capture attempt.

## Naming by idno

An idno campaign has no CSV list: images are named after the **idno**
(inventory number) of the object photographed, read from its label. Pick
**Idno labels** in the **Naming** step of the new campaign wizard. The
settings, all with a live preview of the resulting names on an **Example
idno**:

- **Name formula** — must contain `{idno}` and exactly one counter made of
  `#` signs; default `{idno}-###`, which gives `2024_5_4-001`,
  `2024_5_4-002`…
- **First number** of the series.
- **Character replacements** — by default a `.` in the idno becomes `_`.
- **Expected idno pattern** — optional regular expression. An idno that
  does not match only raises a warning; it is accepted.
- **Colour chart name** — default `{idno}-000`, no counter.

On the capture screen, an **idno field** sits next to the image name. A
barcode or DataMatrix reader in keyboard mode simply types the idno into it
followed by Enter; you can also press `F2` and type it. Enter validates
the idno and does **not** accept the current image; Esc puts back the
previous idno and does not stop the capture. Under the field, **Next
name** shows the name the next image will get.

- Each image takes the idno that was current when it arrived: changing the
  idno while a file waits does not change that file.
- A file that arrives before any idno was entered stays untouched in the
  watched folder, the banner asks for the idno, and the file is named as
  soon as you enter it. Nothing is lost while it waits.
- An idno that already has images continues at the first free number, and
  the banner tells how many images it already has. Scanning the same
  label twice changes nothing.
- A name that cannot be built (for example because of the formula) leaves
  the image waiting and says why in the banner; edit the idno or the
  naming settings.
- A photo taken under the wrong idno is rejected (`R`); enter the right
  idno and shoot again. **Capture ▸ Rename current image…** still
  works and keeps the idno of the object photographed.

**Colour chart.** Press the **Chart** button (or **Capture ▸ Mark the next
photo as a colour chart**) before the first photo of a series: the next
photo is named `{idno}-000`, takes no number of the series, and is marked
`colour-chart` in its metadata. Press the button again or Esc to disarm.
It is optional and has no default key (assign one in Preferences if you
want).

**Restart at 001.** When an idno already has images, the banner offers
**Restart at 001**; the same action is in **Capture ▸ Restart numbering
of the current idno**. Pressing it asks, in the banner, "Restart … at 001?
n image(s) with all their files go to BACKUP." — press **Confirm restart**
(or **Cancel**; it expires after 30 seconds, and Enter does not confirm).
The old series, colour chart included, goes to `BACKUP/` and the next image
is `-001` again; nothing is deleted. It is refused while an image of the
series is in review or still being exported — finalize it or wait, then
try again. If it is interrupted, repeat it to finish.

The raw idno, exactly as typed or scanned, is written to the XMP field
`AOSourceInvNo` (shown by exiftool as `ArtworkSourceInventoryNo`) of the TIFF, JPEG master and JPEG positive files and of the
RAW sidecar.

## Master mode (objects, coins)

For objects photographed face up, such as coins and medals, not negatives.
Nothing is inverted; the square frame follows the coin. Each image gives a
16-bit TIFF (uncompressed), a full-size JPEG master (4:4:4, exact sRGB
curve) and no positive.

**Photographing coins, step by step**

1. **New campaign**. On the first page, set **Capture mode** to **Master
   (TIFF + JPEG, no inversion)**.
2. **Naming**: pick **Idno labels** (see [Naming by idno](#naming-by-idno)).
   With the default `{idno}-###`, the obverse is `-001` and the reverse
   `-002`: the order you shoot them in.
3. **Square frame** page: **Square side (% of the short side)** sets the
   first frame (default 100). Tick **Obverse + reverse view** if you want
   the combined image (below). The **Exports** page only offers the TIFF
   and the JPEG master.
4. Start capture. Enter the idno, shoot the obverse, turn the coin, shoot
   the reverse. Enter the next idno for the next coin. Optional: press
   **Chart** before the first photo to shoot a colour chart.

**Square frame.** At each shot the frame is centred on the coin, with a
margin of 10 % by default. All faces of a number get the same size. When a
coin is close to the edge of the photo, the frame is tightened, down to a
5 % margin. If the coin is not found, the previous frame is kept and the
status bar says so. To adjust: arrows move it by 1 preview pixel (Shift:
10), `+` / `-` resize it, or drag it or its borders. It always stays
square. `C` centres it on the coin. Frame rotation (Ctrl+arrows) is off;
`V` still rotates the image.

**Obverse + reverse view.** With the box ticked, once `-001` and `-002` of
an idno are exported, `ASSEMBLY/{idno}-000.jpg` is written: obverse on the
left, reverse on the right, at the same scale, with no background added
and no rotation. With **Blend the seam** (on by default), the background
is evened out where the two faces meet; the coins are not touched. It is redone automatically when a face is rejected,
renamed, redone or re-exported. The colour chart photo is then named
`{idno}-C` (not `{idno}-000`). Only `-001` and `-002` are used. The file
records both faces in its metadata.

If the two frames have a different size, no view is made and a banner says
"No obverse + reverse view for <idno>: the two faces have different frame
sizes." Give both faces the same frame size, then redo one of them. If the
file cannot be written, the banner says "The obverse + reverse view of
<idno> could not be written: <reason>. The two faces are safe."

**End of a coin campaign**

1. Stop the capture, open **Project ▸ Statistics**, check **Margin around
   the coin (%)** and click **Recenter all frames**. Needed for campaigns
   shot before 1.26.0: their frames and views only change then. RAW files
   are never touched; frames corrected by hand are kept unless **Also
   frames corrected by hand** is ticked.
2. Open **Project ▸ Check frames**. **To check** lists the doubtful images.
   Enter or double-click opens one: arrows move the frame (Shift: ×10),
   `+` / `-` resize it for all faces of the number, `C` centres it on the
   coin, `Ctrl+Z` undoes, `O` (**Frame is right**) takes it off the list,
   PgUp / PgDn change image, Esc goes back. The files are redone when you
   leave the image.
3. **Project ▸ Export results…** (see [Exporting the results](#exporting-the-results)).

From a terminal: `python -m scanassistant recenter --project <campaign>`
(`--force` redoes every file, `--include-corrected` also moves the frames
corrected by hand).

On the project screen, framing and exports are locked in this mode. A
version older than 1.23.0 refuses to open a master campaign.

## Book mode (registers)

For books and registers photographed one side of the sheets at a time: all
the right pages, then all the left pages. The RAW files are named from the
call number and the page. A Book campaign keeps RAW files only: no crop, no
TIFF or JPEG, no export, no CSV list.

This mode is new: check the first files in `RAW/` against their pages.

### Before the first register

1. Enable the camera: **File > Preferences > Camera**, tick **Enable
   tethered camera (remote trigger + live view)**, then restart the app. See
   [Tethered capture](#tethered-capture-live-view--remote-trigger).
2. On the camera, set image quality to RAW. Plug it in and switch it on.
3. Have an empty folder ready as the watched folder.

### Creating the campaign

**New campaign**, three pages:

1. **Identity**: name, **Capture mode** set to **Book**, and **Page number
   digits** (3 or 4).
2. **Folders**: campaign location and watched folder. The app proposes those
   of the last campaign, the watched folder only if it is empty.
3. **Summary**: check, then **Create campaign**.

Then press **Start capture** (`F5`).

### Photographing a register

1. Press `F2`, type the call number and press `Enter`, or scan its barcode.
   Type it as it is written, for example `5 MI 12`: the file names use
   `5_MI_12`. `Esc` puts back the previous call number.
2. Press `L` for the live view.
3. To start a new register further than page 1, type the page in **First
   page** (shown while the call number has no photo) and press `Enter`.
4. Check the next name, shown large under the image, then press `Space` (or
   click **Capture**). Photograph with `Space`, not with the camera's button.
5. Turn the sheet and press `Space` again: the next photo is the next empty
   page of the same side (1, 3, 5...).
6. Press `S` to change side, or click **Left pages** / **Right pages**. Right
   pages are odd, left pages even.

The covers are part of the sequence: page 1 is the front cover, page 2 the
inside cover. The last photo is shown in a corner of the live view; `I` or a
click exchanges them. The left column shows the pages of the register.

To change register, scan or type another call number. Each register keeps
its own pages. A call number that differs only by case or spaces is the same
register. A call number whose file names would collide with another's is
refused.

### Names

| Case | Name |
| --- | --- |
| Page | `5_MI_12-045` |
| Page with several views | `5_MI_12-045-001`, `-002` |
| First insert of page 45 | `5_MI_12-045_1`, views `-001`, `-002` |
| Double page | a further view of the current page, or the page number if it has no photo |

When a second view is added to a page, the first one is renamed from `-045`
to `-045-001`.

### Gestures

Press the key, or click the button, before the photo it applies to.

| Key | Button | Effect |
| --- | --- | --- |
| J | **Insert** | The next photo is a loose document attached to the current page |
| M | **Same subject** | The next photo is one more view of the last page or insert, or of the chosen one |
| O | **Keep insert open** | Each photo is added to the insert until **Back to pages** (`O` again). `S` changes side inside a bound insert |
| D | **Double page** | The next photo covers both pages of the opening; the facing page is still to take |
| P | **Insert later** / **Page N later** | With an empty page chosen: skip it for now (click it later to take it). Otherwise: reserve an insert number on the current page. `P` again cancels |
| A | **Alert** | Flags the photo, with an optional reason. `Enter` closes the reason. With an empty reason, `Space` keeps the alert and takes the next photo |
| Backspace | **Resume sequence** | Drops the pending gesture or choice |

Alerts and "later" marks are kept in the campaign; they are not written into
the image files.

Click an empty page to fill it with the next photo. Click a page or an insert
to see its views; `Left` and `Right` move between them, **Close** returns.
The filters **All**, **Later** and **Alerts** limit the column.

### Taking a photo again

1. Click the page, insert or view. With nothing chosen, `R` applies to the
   last photo.
2. Press `R`. The file goes to `REJECTED/`, and the alert is removed.
3. Press `Space` to take it again under the same name, or `Backspace` to
   leave the place empty.

`R` is refused while a photo is still being received: press it again once the
photo is stored.

### Correcting names

No photo is taken again. Each action shows a sentence saying what changes;
click **Rename** to do it, or **Cancel**.

- A sheet was skipped: click the first wrongly numbered page, then **Missed
  page before N**. That side moves on by one sheet from there, and N is the
  next to take.
- A page was taken in excess and rejected: click the empty place, then
  **Close the gap at N**.
- Wrong call number: **Correct call number**, next to the call number, type
  the right one and press `Enter`.

### Stopping and resuming

`Esc` closes what is open or chosen; with nothing open, it stops the capture,
after the last photo has arrived. Reopen the campaign and press **Start
capture**: the pages are as you left them. Check the next name before the
first photo. A banner names any photo that was not stored or is left on the
camera card.

### Messages

| Banner | What to do |
| --- | --- |
| **Camera not driven** | Stop, enable the camera in the preferences, restart the app |
| **Camera not detected** | Plug it in, switch it on, press `Space`. No page was used up |
| **Not saved** | Click the empty page, then `Space` |
| **Left on the camera card** | Check the last page |
| **No call number** | Scan or type it, then `Space` |
| **Renaming unfinished** | Wait: it is retried by itself |

If the camera is not driven by the app, each file that arrives in the watched
folder takes the next page, in order of arrival.

### After the session

On the project screen, **Summary** shows one block per call number: photos,
last right and left pages, pages without a photo, a side left behind, "later"
items, pages to shoot again and alerts. The **Images** tab lists one row per
photo; search by call number or name (`Ctrl+F`). The framing and exports
settings are not shown. Once photos are taken, the digits and replacements
are locked. To copy the campaign, see
[Exporting the results](#exporting-the-results).

## Keyboard shortcuts

Everything below works without touching the mouse; the mouse remains
available everywhere too. Shortcuts are letter-based (not tied to a
keyboard layout). These are the defaults — remap any of them from
**File ▸ Preferences ▸ Shortcuts** (click the current key, then press the
new one). The crop's arrow/+/− moves and Ctrl+arrow rotation stay fixed —
they're a spatial gesture, not a pick-a-key shortcut — and so does Esc's
role as cancel in the name conflict panel. Tab is remappable in Capture
(below) but always keeps its usual field/option navigation role in the
name conflict panel, since only one of the two contexts is ever active at
a time.

### Capture

| Key | Action |
| --- | --- |
| Enter | Accept the current image (same as the next one arriving) |
| R | Reject the current image |
| V | Rotate 90° (cycles 0°→90°→180°→270°) — Shift+V rotates the other way |
| Ctrl+G | Go to an existing pending name (autocompletes as you type) |
| C | Recompute the frame (rerun automatic detection). In master mode: centre the square frame on the coin |
| T | Toggle master (applied-crop) preview |
| K | Cycle preview (negative → master), same toggle as T — Shift+K cycles the other way |
| Tab | Pause / resume |
| Space | Trigger a remote capture (tethered camera only, see [Tethered capture](#tethered-capture-live-view--remote-trigger) below) |
| L | Toggle live view on/off (tethered camera only) |
| H | Show/hide the live view panel |
| X | Show/hide the live view framing marks (centering symbol) |
| B | Brighten the live view (display only) |
| Z | Live view zoom 100 % (camera) |
| W | Pick white balance from a neutral point in the preview (click after pressing W) — applies to the rest of the session, both the preview and the exports; Esc cancels |
| F2 | Focus the idno field and select its text (idno campaigns only; Enter validates, Esc puts back the previous idno) |
| (none) | Mark the next photo as a colour chart (idno campaigns only; unassigned by default, set it in Preferences) |
| F11 | Full screen |
| Esc | Stop capture (returns to preparation; exports keep processing) |

### Book mode

`Space`, `R`, `F2`, `L`, `H`, `X`, `B`, `Z`, `Tab` and `Esc` work as above
(`F2` goes to the call number). The crop, white balance and rename keys do
nothing. If a key chosen earlier for capture is one of these, the Book action
keeps its default or has no key: see Preferences.

| Key | Action |
| --- | --- |
| J | Insert |
| M | Same subject |
| O | Keep insert open / back to pages |
| P | Later |
| A | Alert |
| D | Double page |
| S | Change side (left or right pages) |
| Backspace | Resume sequence, or skip a rejected photo |
| Left / Right | Previous / next view |
| I | Swap live view and photo |

### Adjusting the crop

No mode to enter — always available on the plain negative view (switches
you back to it automatically if the master preview was open):

| Input | Action |
| --- | --- |
| Arrows | Move the frame by 1 preview pixel (Shift: ×10) |
| + / − | Grow / shrink by 1% (Shift: 5%), centered |
| Ctrl+← / Ctrl+→ | Rotate ∓0.1° (Shift: ×10), clamped to ±45° |
| G | Toggle rule-of-thirds guide lines |
| Drag a border or corner (mouse) | Resize from that side/corner |
| Drag the interior (mouse) | Move the whole frame |

No need to confirm or cancel anything — the preview updates immediately,
and the actual export (TIFF/JPEG master/reading positive) is produced once,
from whatever crop you've settled on, when you move on to the next image
or accept/reject the current one. Adjusting a crop several times before
moving on never produces more than that one final export. If an edit goes
wrong, drag it back or press `C` to fall back to the automatic detection.
In [master mode](#master-mode-objects-coins) the frame stays square and
follows the coin; Ctrl+← / Ctrl+→ do nothing.

### White balance

The camera's own automatic white balance drifts from shot to shot
depending on what's in the frame — but the light table underneath stays
the same for the whole session, so a fixed balance chosen once reads more
consistently than a fresh guess on every negative.

Press `W` on the first capture of the session (a shot of the bare light
table works well) — the cursor becomes a crosshair — then click a neutral
point in the preview. That balance applies from then on to both the
on-screen preview and every export, for the rest of the time the campaign
stays open (stopping and restarting capture mode doesn't reset it). `W`
again or `Esc` cancels the pick without changing anything.

### Name conflict panel

| Key | Action |
| --- | --- |
| 1 / 2 / 3 | Pick the matching option |
| Tab / Shift+Tab | Move between options and fields |
| Enter | Confirm the selected option |
| Esc | Same as option 1 with an empty field |

### Positive calibration screen

Mouse Ctrl+click/Shift+click also multi-selects thumbnails in the grid.

| Key | Action |
| --- | --- |
| Enter | Applies the current image's settings and advances right away, without waiting for you to navigate off it — leaving an image any other way (clicking another thumbnail, Esc) already reviews it on its own |
| V / Shift+V | Rotate the image 90° clockwise / counter-clockwise — for an orientation missed during Capture, corrected once you're judging tone here. Re-exports the TIFF/JPEG master as well as the positive |
| Ctrl+Left / Ctrl+Right | Rotate the content-frame crop by 0.1° (Shift: 1.0°), bounded to ±45° — same convention as the support-frame rotation in Capture |
| Arrows | Move the content-frame crop by 1 px (Shift: 10 px) — same convention as the support-frame nudge in Capture |
| Space | Next image in the filtered list — without confirming. Ignored if pressed again before the previous image has actually appeared, so an impatient double-press can't skip one |
| Page Up / Page Down | Previous / next image, jumping further in the same list |
| Ctrl+A | Select every image in the active filter |
| Ctrl+Enter | Apply to selection — copies the current image's tone settings to the selection (Dmin excluded by default) |
| Ctrl+Z / Ctrl+Y | Undo / redo the last confirmed change or propagation |
| Esc | Close the screen, back to the project |

### Everywhere else

| Key | Action |
| --- | --- |
| Ctrl+N | New campaign |
| Ctrl+O | Open a campaign |
| Ctrl+Q | Quit |
| F5 | Start capture |
| Ctrl+F | Search in the CSV viewer |
| F1 | This shortcut list, as a table (grey: not used in this campaign) |
| F11 | Full screen |
| Alt+letter | Open the matching menu |

## Tethered capture (live view & remote trigger)

Optional, off by default (enable it in **File ▸ Preferences ▸ Camera** —
takes effect the next time the app starts). Nikon's own firmware turns
off the camera's rear screen while it's connected over USB, so there's no
way to see what you're framing on the camera itself — this feature
displays a live view feed on screen instead, and lets you fire the
shutter from the keyboard. It does not replace loading film and framing
by hand, and it doesn't remotely control exposure, ISO, aperture, or
autofocus — only the live feed and the shutter.

**Changing the exposure during a session**

1. Press `L` to close the live view.
2. Set the camera with its own dials and menus.
3. Press `L` to reopen the live view.

The first photo after the camera is switched on can be slower when the
memory card is full.

The **Nikon D750** is the first supported body (USB/PTP). Before
connecting:

- On the camera, set **Setup menu ▸ USB** to **PTP/MTP** (not *Mass
  Storage*) — otherwise the OS mounts it as a regular USB drive instead of
  a camera.
- On Linux Mint (and other Cinnamon/GNOME desktops), the OS's own
  `gvfs`/`gvfsd-gphoto2` service tries to claim the camera first and can
  block the app with a "USB connection in use" message — close it (or
  disable `gvfsd-gphoto2` and `gvfs-gphoto2-volume-monitor`'s autostart)
  before opening capture mode.
- The camera can only hold one USB connection at a time, so the
  campaign's watched folder can't be the camera's own memory-card mount
  point while tethered capture is on — point it at a regular local
  folder instead (the captured file gets downloaded there automatically).

Once enabled and the camera is connected:

- **`Space`** always takes the photo, also after a click in the live view
  panel.
- A photo taken with the camera's own button is not stored at once. At the
  next `Space`, it is saved in the campaign's `UNNAMED/` folder under its
  camera name, or left on the card, and the banner names it. In a Book
  campaign it stays on the card. A photo still on the card when the capture
  stops is named too: copy it from the card.
- A photo already waiting in the watched folder is never overwritten by a
  download.
- **`L`** toggles the live view vignette on/off, in the corner of the
  preview area. It never starts on its own — turning it on keeps the
  camera's mirror raised, so switch it off again once you're done
  checking the frame.
- **`Space`** fires the shutter remotely and downloads the resulting RAW
  straight into the watched folder over the same connection — nothing to
  plug, unplug, or remount between shots. From there it's picked up
  exactly like a manually transferred file: naming, preview, and exports
  all work the same way. The negative also stays on the memory card, so
  a dropped connection or a failed download doesn't lose the shot.
- Drag the opacity slider on the vignette down to see the last accepted
  preview through it; click the vignette to expand it and use the mouse
  wheel/drag to zoom and pan, click again (or the shrink icon) to go back
  to the small vignette. Enlarging does not zoom the camera: press `Z` or
  **100%** to check focus.
- Drag an edge or a corner of the small vignette to stretch it.
- Drag the collapsed vignette itself to reposition it anywhere over the
  preview (a plain click still expands it) — it stays put across restarts.
- **`X`** or the **+** button shows the centering symbol. **File ▸
  Preferences ▸ Camera** sets **Symbol** (**Automatic** is the full cross
  in master mode, the small cross otherwise) and **Colour**. In master mode,
  dashed margin lines show how close to the edge a coin may go, and once the
  first face of a number is shot, its outline helps place the second.
- **`B`** brightens the live view only (x1 to x8): the shot and the
  highlight alert are unchanged.
- **Rotate photos 180° like the live view** (same tab, off by default): in
  master mode each new photo starts rotated by 180°.
- An unreadable image is skipped and the last one stays on screen. The live
  view restarts by itself if nothing readable arrives; if it stops, the
  banner says to press `L`.
- The fps setting is a ceiling, not a guarantee — USB 2.0 live view
  typically tops out around 10-20 fps regardless of what's selected; the
  vignette shows the fps actually being achieved next to the setting.

- If the camera is set to RAW+JPEG or JPEG, a yellow banner says **Camera
  not set to RAW only: its JPEG stays on the card, not in the campaign.
  Set image quality to RAW in the camera menu.** The RAW is ingested as
  usual; the JPEG stays on the card, never in the watched folder.
- If the camera is held by the file manager (gvfs), the app frees it and
  retries by itself. A camera switched off, unplugged or no longer
  answering is noticed within seconds and reconnected without restarting
  the app; the live view comes back if it was open. No shot is fired again.

## Framing & confidence

The crop is detected automatically on the embedded preview using classic
computer vision (no ratio or size assumed — it works on mixed formats).
Each detection gets a confidence score from five independent checks:
how well the rectangle fills the frame, how rectangular it is, its
plausible size, whether it touches the image border, and its solidity.

- **Reliable** (green) — used as-is.
- **Needs review** (orange) — worth a glance before moving on.
- **Impossible** (red) — a severely underexposed negative (near-zero
  contrast against the light table) gets a second, more thorough attempt
  automatically before giving up; if that also fails, falls back to the
  full, uncropped frame — fix it manually if needed (see *Adjusting the
  crop* above).

Manual edits and re-detections regenerate the exports for that image only;
already-finalized images are untouched (use completeness check +
regenerate to fix those instead).

## Positive calibration

There's no positive preview during capture — judging tone happens entirely
after capture, in **Project ▸ Positive calibration** (also reachable
outside capture), a dedicated screen that takes over the main window, same
as capture mode rather than a separate floating window. Capture itself is
judged on the raw negative and its histogram.

A density-domain engine reconstructs the darkroom print process itself
instead of stretching an already-inverted curve: a per-channel film base
(Dmin, sampled from the negative's own unexposed border by default — this
is what absorbs a yellowed or stained base into a neutral result, and can
also be set by hand, see *Picking the film base* below), a fixed film
response curve, and a paper response (exposure, contrast, black point,
highlight soft-clip). A dedicated RAW decode and a real render (several
seconds to tens of seconds per image, depending on your machine) — during
capture it runs on a separate worker pool sized by **Preferences ▸
Processing ▸ Positive finalize workers**, so it never slows down the
TIFF/JPEG master export.

The reading positive also automatically excludes the negative's unexposed
border from its crop whenever it can confidently tell the two apart — the
master TIFF and JPEG keep the full framed negative regardless, border
included, for archival fidelity. Automatic exposure is never thrown off by
that border either way, whether or not the extra crop above succeeds. An
image the engine isn't confident about — crop or tone — is left flagged
for review rather than silently accepted.

### The calibration screen

A grid of thumbnails (reusing the already-exported JPEG files, no extra
decode) on the left, filterable by checkable category — flagged for review
by default, but also already applied confidently or already confirmed
manually, if you want to double-check either — with multi-select (click,
Ctrl/Shift-click, or `Ctrl+A` for everything in the current filter). The
right-hand panel shows a draggable crop rectangle on the full (uncropped)
preview, with a **Redetect frame** button for the rare case where you want a
fresh automatic detection instead of the one already computed during
capture, and four tone groups — film base (Dmin), scan exposure, film model
(fixed, shown for reference only — not adjustable here, it's a single
response curve applied to every image regardless of film stock, not a
per-image or per-campaign choice), and paper model (contrast, with black
point/soft-clip under an **Advanced** toggle that stays open or closed as
you move between images). Each group starts on **Auto** — its own switch
(labeled *Auto*, on by default) takes it to manual when switched off,
without disturbing the others, and back to the automatic estimate when
switched on again.

#### Picking the film base

Deciding the film base (Dmin) by eye on three RGB sliders is hard to get
right. The **Pick from image** button next to the Dmin group arms a
crosshair: click anywhere on the negative — ideally its own unexposed border
— and the three sliders are set from the actual color sampled there,
switching that group to manual. Fine-tune with the sliders afterwards if
needed.

Because a real render is expensive, the preview only updates once a change
is committed (released a slider or the crop handle, toggled a switch,
pressed Enter in a field, or a pick), not continuously while dragging —
the screen locks with a status message for that one render, but the window
itself stays responsive throughout rather than freezing. The first RAW
decode of a given image is the only genuinely slow step, and it never
blocks browsing: move to another image right away and this one's decode
keeps going quietly in the background, landing on that image only if
you're still looking at it once it's done. Revisiting an image already
opened earlier in this screen session, or committing a further change to
it, reuses that decode and only re-runs the much cheaper tone math — and a
campaign already fully processed usually has nothing left to decode, or
even to detect a crop for, at all: capture itself already did both in the
background, on the same worker pool that renders the positive, so opening
the calibration screen for it goes straight to a ready preview instead of
redetecting the crop from scratch. The next image in the filtered list is
also quietly decoded in the background while you're still looking at the
current one, so moving on often finds it already waiting.

There's no separate "Confirm" step: an image you've looked at counts as
reviewed as soon as you leave it — moving to another image, or closing the
screen — whether or not you actually changed anything. Any real edit
(dragging the crop, changing a tone setting) is applied and re-rendered in
the background at that point, the same behavior as adjusting the frame
during capture, and never blocks you from moving on to the next image even
though the render itself takes real time. Leaving an image you didn't
touch at all is instant — nothing is re-rendered, only the "reviewed" flag
is recorded, so browsing through an already-good campaign to spot-check it
costs nothing per image. `Enter` still applies the current image's
settings and jumps to the next one in the filtered list right away,
without waiting for you to navigate off it yourself — handy when you do
want to move fast through a batch of real edits. **Apply to selection**
(button, or `Ctrl+Enter`) copies
the current image's tone settings to every other selected image at once —
useful for a whole roll shot under the same conditions. Dmin is excluded
from that propagation by default (tick **Include Dmin** to override): it's
a physical measurement specific to that one negative's own border, not an
aesthetic choice to copy blindly across a whole selection. The crop is
never propagated either way — it's specific to each negative's own
physical framing, not something to copy across images. A confirmation
shows how many images are affected before anything is regenerated.

`Ctrl+Z` / `Ctrl+Y` undo and redo the last confirmed change or
propagation — never an in-progress drag — for the current screen session
(the stack doesn't persist once you leave the screen). `Esc` returns to
the project screen. A confirmed choice sticks even if the image is
reprocessed later (after a crash, a retry).

The master TIFF and JPEG are never touched by any of this — only the
reading positive is affected.

## Exporting the results

**Project ▸ Export results…** copies files of the open campaign to a disk
or a folder, then reads every file back and compares it with the original.
Tick what you want: **Results** (JPEG, TIFF, assemblies; ticked at first) or
**Backup** (RAW, logs...). To back up a whole campaign, tick **RAW** and
**Logs and campaign files** too. Choose the
**Destination (disk or folder)** and click **Export and verify**. Missing,
different or empty files are listed in a report left next to the copy. If
the disk is unplugged, plug it back in and click **Export and verify** again:
the copy resumes and checks what is already there. The campaign is never
modified. **RAW** includes the `UNNAMED/` folder. A Book campaign has no
JPEG or TIFF: tick **RAW** and **Logs and campaign files**. Stop the capture
first. From a terminal:
`python -m scanassistant copy --project <campaign> --dest <folder>`
(everything but **Rejected** and **Backups**, RAW included; `--only` to choose).

## Name conflicts

If the name the app is about to assign already exists on disk, capture
pauses on that file (later shots keep queuing up behind it) and a panel
appears. The same panel also opens if you manually rename the current
image (**Rename current image…**/`N`) onto a name already in use:

- **Rename current image** — give the incoming (or being-renamed) file a
  different name (defaults to `<NAME>_BIS`); the original inventory row
  stays pending.
- **Replace existing** — move every existing file under that name (RAW and
  exports, including the positive JPEG) into `BACKUP/`, then ingest (or rename) the new one under the
  original name.
- **Rename existing file** — rename the existing files instead (defaults to
  `<NAME>_OLD`) and ingest (or rename) the new one under the original name.

Nothing is ever silently overwritten.

## Alerts, errors, and recovery

Three levels, always non-blocking:

- **Info** — status line, disappears after 5 seconds. Routine events only;
  nothing that needs acknowledging.
- **Warning** — a banner above the status line, click for details or the
  × to dismiss it. Doesn't stop anything (e.g. missing metadata tool,
  metadata that couldn't be written to an export (the image itself is
  exported, and the event log, `METADATA/missing`, gives the cause so you
  can re-export it), a leftover file that couldn't be cleaned up, the
  export queue growing).
- **Critical** — a red banner and the pipeline pauses (e.g. disk nearly
  full, a folder became inaccessible). If another program modified the
  inventory CSV, **Overwrite CSV with current state** copies that file to
  `BACKUP/` first, then replaces it with the app's state; nothing is
  overwritten if the copy fails. Detections keep queuing; nothing is
  lost. Resolve the cause, then click **Resume processing**.
- A missing disk or folder, or no room to write: the banner names the folder.
  Reconnect it or free space; capture resumes by itself. What could not be
  written is held in memory until then, so keep the app open.
- To keep your own edits of the inventory, use **Project > CSV > Reload**:
  statuses not yet written are added to your file, after a copy to `BACKUP/`.

A campaign that was open on another computer shows **This campaign was
open on {host}. Check that it is closed there before capturing.** on the
project screen.

If the app was closed forcefully (crash, power loss), reopening the
campaign shows a short recovery report: the image that was in progress
gets finalized, orphaned temporary files are cleaned up, and any export
that didn't finish is queued again — automatically, nothing to redo by
hand. A log line cut short by the power failure is skipped. If the banner
says **Recovery incomplete**, check the last image, then run **Project ▸
Statistics ▸ Completeness check**.

A damaged `state.json` is set aside and rebuilt: check the last photo. A
campaign whose files cannot be read or written is not opened, and the message
says why. A banner **Unfinished copy kept** names a file of `RAW/` whose
original is gone: check that photo.

If the app closes abruptly, a crash report, `faulthandler.log`, is written
in the application's log folder, next to `debug.log`.

Closing normally while exports are still processing shows a small
"Finalizing: N export(s) pending" panel instead of freezing the window —
wait it out, or click **Quit without waiting** to close immediately (those
exports pick up automatically next time the campaign opens, same as after
a crash). Whether to wait at all is set in File ▸ Preferences ▸
Processing.

A positive setting changed just before closing is saved. If a positive is
still being written, the campaign stays locked until it is done: reopening it
right away may report it as already open. Wait a few seconds and try again.

## Statistics & completeness

**Project ▸ Statistics** (also available outside capture, once a campaign
has entries) shows totals, done/pending/rejected/error counts, and a
**completeness check**: for every entry marked done, it confirms the
renamed RAW and every expected export actually exist on disk, lists what's
missing, and can regenerate the selection in one action.

## Configuration

Campaign settings live in `campaign.json` inside the campaign folder and
are edited from the project screen — no manual editing needed.

Machine-wide preferences live in **File ▸ Preferences** (disabled during
capture, like most menus), applied and saved as soon as you change them:

- **General** — reopen the last project on startup, and **Language**
  (**Français**, the default, or **English**), applied at the next start.
- **Processing** — the exiftool path (with a browse/test button), whether
  closing waits for exports still in progress, the maximum negative name
  length accepted when importing a new CSV, and the number of worker
  threads dedicated to the density-domain positive engine during capture
  (see [Positive calibration](#positive-calibration)).
- **Thresholds** — the disk-space warning/critical levels and the export
  queue's early-warning size.
- **Updates** — the opt-in startup check (see [Updating](README.md#updating)
  in the README) and a manual check button.
- **Camera** — enables tethered capture (see
  [Tethered capture](#tethered-capture-live-view--remote-trigger) below)
  and sets the live view centering symbol and rotations. Off by default; tethered
  capture takes effect the next time the app is started.
- **Shortcuts** — every remappable key (see above), with per-key and
  global reset.

**Export settings…**/**Import settings…**, at the bottom of that dialog,
save or load the whole file (including your shortcut remaps) as JSON — a
quick way to move your setup to another machine or keep a backup before
experimenting. An invalid value in the file goes back to its default, and
the original is kept as `config.json.invalid.bak`. Everything here also lives in a plain JSON file managed by
the OS (`platformdirs` — e.g. `~/.config/scanassistant/config.json` on
Linux), for anyone who prefers editing it directly.
