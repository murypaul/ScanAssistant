"""English catalog — reference language."""

STRINGS: dict[str, str] = {
    "cli.description": "ScanAssistant — heritage photographic negative digitization assistant",
    "cli.version_help": "Show the application version and exit",
    "cli.debug_help": "Enable verbose debug logging (written to LOGS/debug.log)",
    "app.version_line": "ScanAssistant {version}",
    "cli.create_campaign_help": "Create a campaign from a CSV inventory (headless, M2)",
    "cli.capture_help": "Run a headless capture session against a watched folder (M2)",
    "cli.create_campaign_done": "Campaign created at {root}",
    "cli.create_campaign_failed": "Could not create the campaign: {error}",
    "cli.no_header_help": "The CSV has no title line: its first line is a name",
    "cli.create_campaign_no_header_hint": "First CSV line is a name? Add --no-header",
    "cli.create_campaign_title_taken": (
        'Warning: first CSV line "{column}" read as the column title, not as a name. '
        "If it is a name, create again in a new --root with --no-header"
    ),
    "cli.capture_missing_watched_folder": (
        "No watched folder: pass --watched-folder or set it in campaign.json"
    ),
    "cli.recenter_help": (
        "Recenter every square frame of a master campaign on its coin, then regenerate the exports"
    ),
    "cli.recenter_margin_help": (
        "Margin on each side of the coin, in %% of its diameter (default: the campaign's)"
    ),
    "cli.recenter_force_help": "Regenerate even the frames that do not move",
    "cli.recenter_include_corrected_help": "Also recenter the frames corrected in Check frames",
    "cli.recenter_listed": "  {status}: {name} {reason}",
    "cli.recenter_refused": "Recentering refused: {reason}",
    "cli.recenter_summary": (
        "Recentered {changed} of {total} images ({unchanged} already right, {kept} coin not found, "
        "{corrected} corrected by hand kept, {failed} failed), {assemblies} views rebuilt, "
        "{seconds} s."
    ),
    "capture.status_coin_not_found": "Coin not found ({reason}): previous frame kept",
    "cli.capture_open_failed": "Could not open the campaign: {error}",
    "cli.capture_idle": "Capture finished — no more names to assign, nothing pending.",
    "cli.capture_interrupted": "Capture interrupted — finalizing the current image…",
    "cli.capture_recovery_report": "Recovery after interruption:",
    # --- CSV viewer ---
    "csv.column_line": "#",
    "csv.column_name": "Name",
    "csv.column_status": "Status",
    "csv.column_source_file": "Source file",
    # --- Log tab ---
    "log.column_ts": "Time",
    "log.column_level": "Level",
    "log.column_type": "Type",
    "log.column_action": "Action",
    "log.column_image": "Image",
    "log.column_details": "Details",
    "log.column_result": "Result",
    # --- Home screen ---
    "home.title": "ScanAssistant",
    "home.new_campaign": "New campaign",
    "home.open_campaign": "Open campaign",
    "home.recent_projects": "Recent campaigns",
    "home.recent_empty": "No recent campaign yet.",
    "home.recent_entry": "{path}  —  last opened {date}",
    "home.recent_unavailable": "{path}  —  unavailable",
    "home.recent_unknown_date": "unknown date",
    "home.open_failed_title": "Could not open the campaign",
    # --- Menus (normative labels) ---
    "menu.file": "File",
    "menu.file_new": "New campaign",
    "menu.file_open": "Open…",
    "menu.file_recent": "Recent campaigns",
    "menu.file_preferences": "Preferences…",
    "menu.file_quit": "Quit",
    "menu.project": "Project",
    "menu.project_settings": "Campaign settings…",
    "menu.project_csv": "CSV",
    "menu.project_csv_view": "View",
    "menu.project_csv_reload": "Reload",
    "menu.project_csv_export": "Export to…",
    "menu.project_statistics": "Statistics…",
    "menu.project_check_frames": "Check frames…",
    "menu.project_positive_review": "Positive calibration…",
    "statistics.title": "Statistics",
    "statistics.total": "Total: {count}",
    "statistics.done": "Done: {count}",
    "statistics.remaining": "Remaining: {count}",
    "statistics.rejected": "Rejected: {count}",
    "statistics.errors": "Errors: {count}",
    "statistics.explanation": (
        "Completeness check compares every image marked done against the files "
        "actually on disk (TIFF/JPEG master/JPEG positive) and lists anything "
        "missing. Regenerate selection re-exports the checked rows from their "
        "last known framing and rotation — it runs in the background and can "
        "take from a few seconds to over a minute per image, so it's normal "
        "for the list to keep showing an image for a while after starting."
    ),
    "statistics.completeness_check": "Completeness check",
    "statistics.regenerate_selection": "Regenerate selection",
    "statistics.column_name": "Name",
    "statistics.column_missing": "Missing",
    "statistics.raw_missing": "RAW file missing",
    "statistics.no_gaps": "No gaps found — every completed image has all its files.",
    "statistics.unavailable": "Statistics are unavailable: no campaign is open.",
    "statistics.regenerating": (
        "Regenerating {remaining} of {total} — please wait, this runs in the background."
    ),
    "statistics.recenter_margin": "Margin around the coin (%)",
    "statistics.recenter_button": "Recenter all frames",
    "statistics.recenter_cancel": "Cancel",
    "statistics.recenter_include_corrected": "Also frames corrected by hand",
    "statistics.recenter_running": "Recentering {done} of {total}: {name}",
    "statistics.recenter_done": (
        "Recentered {changed} of {total} images, {assemblies} views rebuilt "
        "({seconds} s). Coin not found: {kept}. Corrected by hand, kept: {corrected}. "
        "Failed: {failed}{names}."
    ),
    "statistics.recenter_cancelled": (
        "Recentering cancelled after {done} of {total}. Images already done keep their new frame."
    ),
    "recenter.refused.not_master": "Recentering only applies to coin (master) campaigns.",
    "recenter.refused.capture_active": "Pause the capture and finish the image first.",
    "recenter.refused.exports_pending": "Wait for the exports in progress to finish.",
    "recenter.refused.other": "Recentering not possible now ({reason}).",
    "statistics.recenter_failed_list": " ({names}; see the journal)",
    "statistics.recenter_more": " and {count} more",
    "capture.status_frame_failed": "Frame not applied ({error}): adjust it by hand",
    "capture.blocked_recentering": (
        "Recentering in progress: wait for it to end, or cancel it in Statistics."
    ),
    "cli.recenter_view_failed": "view failed",
    "check_frames.title": "Check frames",
    "check_frames.filter_to_check": "To check ({count})",
    "check_frames.filter_all": "All ({count})",
    "check_frames.hint": "Enter or double-click: open. Esc: back to the project.",
    "check_frames.reading": "Reading images: {done} of {total}.",
    "check_frames.nothing_to_check": "Nothing to check.",
    "check_frames.empty": "No finished image.",
    "check_frames.regenerating": "Redoing files: {count} image(s) left.",
    "check_frames.regenerate_failed": (
        "Files not redone: {names}. Open the image and leave it to retry."
    ),
    "check_frames.doubt.not_found": "coin not found",
    "check_frames.doubt.low_confidence": "coin uncertain",
    "check_frames.doubt.off_centre": "off centre",
    "check_frames.doubt.coin_cut": "coin cut",
    "check_frames.doubt.sizes_differ": "faces differ in size",
    "check_frames.doubt.interrupted": "files to redo",
    "check_frames.doubt.failed": "files not redone",
    "check_frames.doubt.no_frame": "no frame on record",
    "check_frames.doubt.no_raw": "RAW missing",
    "check_frames.corrected": "corrected",
    "check_frames.pending": "redoing files",
    "check_frames.position": "{name} ({index}/{total})",
    "check_frames.keys": "Arrows: move (Shift: x10). +/-: size, for all faces of the number.",
    "check_frames.changed": "Changed: files are redone when you leave the image.",
    "check_frames.loading": "Loading {name}…",
    "check_frames.unreadable": "Image unreadable: {error}",
    "check_frames.not_editable": "Cannot be corrected: {reason}.",
    "check_frames.coin_not_found": "Coin not found: move the frame by hand.",
    "check_frames.center_button": "Center on coin ({shortcut})",
    "check_frames.previous_button": "Previous (PgUp)",
    "check_frames.next_button": "Next (PgDn)",
    "check_frames.confirm_button": "Frame is right (O)",
    "check_frames.confirmed": "checked",
    "check_frames.confirm_failed": "Not recorded: {error}",
    "check_frames.doubt.narrow_margin": "narrow margin",
    "check_frames.doubt.enlarged": "enlarged to keep the coin whole",
    "check_frames.undo_button": "Undo changes (Ctrl+Z)",
    "check_frames.grid_button": "Back to grid (Esc)",
    "check_frames.busy": "Files of corrected frames are being redone: wait for it to end.",
    "check_frames.refused.capture_active": "Finish the current image in capture first.",
    "check_frames.refused.exports_pending": "Wait for the exports in progress to finish.",
    "check_frames.refused.recentering": (
        "Recentering in progress: wait for it to end, or cancel it in Statistics."
    ),
    "check_frames.refused.other": "Check frames not possible now ({reason}).",
    "cli.recenter_margin_refused": "Margin refused: {error}",
    "statistics.recenter_failed": "Recentering failed: {error}",
    "statistics.regeneration_complete": "Regeneration complete.",
    "statistics.regeneration_stopped_with_gaps_left": (
        "Regeneration stopped: {remaining} of {total} could not be produced — check the "
        "RAW files and framing history for those rows."
    ),
    "positive_review.title": "Positive calibration",
    "positive_review.back_hint": "Positive calibration — Esc: back to the project",
    "positive_review.category_deferred": "Needs review",
    "positive_review.category_applied": "Applied automatically",
    "positive_review.category_manual": "Already confirmed manually",
    "positive_review.nothing_to_review": "Nothing to review.",
    "positive_review.reviewing": "{name} — {index}/{total}",
    "positive_review.master_unavailable": "Master image unavailable for {name}.",
    "positive_review.unavailable": "Positive calibration is unavailable: no campaign is open.",
    "positive_review.apply_to_selection": "Apply to selection (Ctrl+Enter)",
    "positive_review.include_dmin": "Include Dmin",
    "positive_review.confirm_propagation_title": "Apply to selection",
    "positive_review.confirm_propagation_body": (
        "{count} image(s) will be regenerated with the current image's settings. Apply?"
    ),
    "positive_review.propagation_done": "Applied to {count} image(s).",
    "positive_review.propagation_empty": "Select at least one other image first.",
    "positive_review.undo": "Undo (Ctrl+Z)",
    "positive_review.loading": "Loading {name}…",
    "positive_review.rendering": "Updating preview for {name}…",
    "positive_review.regenerating": "Regenerating {name}…",
    "positive_review.rotating": "Rotating {name}…",
    "positive_review.redetect_frame": "Redetect frame",
    "positive_review.picking_dmin": "Click an unexposed border area of the negative…",
    "positive_review.picking_dmin_cancelled": "Dmin pick cancelled",
    "positive_calibration.auto": "Auto",
    "positive_calibration.group_dmin": "Film base (Dmin)",
    "positive_calibration.pick_dmin": "Pick from image",
    "positive_calibration.dmin_r": "Red",
    "positive_calibration.dmin_g": "Green",
    "positive_calibration.dmin_b": "Blue",
    "positive_calibration.group_exposure": "Scan exposure",
    "positive_calibration.exposure_shift": "Exposure shift",
    "positive_calibration.group_film_model": "Film model",
    "positive_calibration.film_model_caption": (
        "Not configurable yet: every image uses the same fixed toe/shoulder"
        " response curve, regardless of film stock — there is currently no"
        " per-campaign or per-image film selection."
    ),
    "positive_calibration.group_paper": "Paper model",
    "positive_calibration.contrast": "Contrast",
    "positive_calibration.advanced": "Advanced",
    "positive_calibration.paper_black": "Black point",
    "positive_calibration.paper_soft_clip": "Highlight soft-clip",
    "export_queue.title": "Export queue",
    "export_queue.column_name": "Name",
    "export_queue.column_kind": "Kind",
    # --- Shutdown while exports are pending (processing.drain_on_exit) ---
    "busy.recentering": "Wait for the recentering to end.",
    "busy.frame_check": "Leave Check frames first.",
    "busy.copy": "Wait for the campaign copy to finish.",
    "busy.positive_review": "Leave the positive review first.",
    "shutdown.recentering": "Finalizing: the recentering stops after this image…",
    "shutdown.title": "Finalizing",
    "shutdown.pending": "Finalizing: {count} export(s) pending…",
    "shutdown.quit_without_waiting": "Quit without waiting",
    "shutdown.frames_pending": "Finalizing: files of {count} corrected image(s) to redo…",
    # --- Preferences dialog (global config.json, File ▸ Preferences…) ---
    "preferences.title": "Preferences",
    "preferences.tab_general": "General",
    "preferences.tab_processing": "Processing",
    "preferences.tab_thresholds": "Thresholds",
    "preferences.tab_updates": "Updates",
    "preferences.tab_camera": "Camera",
    "preferences.tab_shortcuts": "Shortcuts",
    "preferences.reopen_last": "Reopen last project on startup",
    "preferences.exiftool": "exiftool path",
    "preferences.exiftool_tooltip": (
        "Leave empty to search automatically on PATH. Only needed if exiftool"
        " isn't found there — without it, exports still work but carry no"
        " EXIF/IPTC/XMP metadata."
    ),
    "preferences.test": "Test",
    "preferences.drain_on_exit": "Wait for pending exports before closing",
    "preferences.drain_on_exit_tooltip": (
        "On: closing waits for TIFF/JPEG conversions still in progress,"
        " showing their count, with a Quit without waiting option. Off:"
        " closes immediately — nothing is lost, pending conversions simply"
        " resume the next time this campaign is opened."
    ),
    "preferences.max_name_length": "Maximum name length",
    "preferences.max_name_length_tooltip": (
        "Longest negative name accepted when importing a new CSV. Existing"
        " campaigns stay readable regardless of this setting."
    ),
    "preferences.positive_finalize_workers": "Positive finalize workers",
    "preferences.positive_finalize_workers_tooltip": (
        "Dedicated worker threads for the density-domain positive render"
        " during capture — never affects the TIFF/JPEG master export,"
        " which always runs on its own path."
    ),
    "preferences.disk_warn": "Disk space warning",
    "preferences.disk_warn_tooltip": (
        "Below this much free space, a warning banner appears — capture keeps running."
    ),
    "preferences.disk_critical": "Disk space critical",
    "preferences.disk_critical_tooltip": (
        "Below this much free space, processing is suspended until space is"
        " freed and the operator resumes it. Must be lower than the warning"
        " threshold."
    ),
    "preferences.export_queue_warn": "Export queue warning size",
    "preferences.export_queue_warn_tooltip": (
        "Above this many pending exports, a warning banner appears — the"
        " queue keeps draining normally, this is an early warning only."
    ),
    "preferences.updates_check_enabled": "Check for updates at startup",
    "preferences.updates_check_enabled_tooltip": (
        "The only network access this app ever makes: a single git fetch"
        " when the app opens, to compare against the tracked remote. Nothing"
        " is sent beyond that; a manual check (Help ▸ Check for updates…) is"
        " always available regardless of this setting."
    ),
    "preferences.camera_enabled": "Enable tethered camera (remote trigger + live view)",
    "preferences.camera_enabled_tooltip": (
        "Nikon D750 over USB, first supported body. Adds a remote-trigger"
        " shortcut and a live view vignette to capture mode — the RAW still"
        " arrives through the watched folder like any other capture. Off by"
        " default: leaves everything else unaffected."
    ),
    "preferences.camera_enabled_restart_note": (
        "Takes effect the next time ScanAssistant is started."
    ),
    "preferences.camera_rotate_photos_180": "Rotate photos 180° like the live view",
    "preferences.camera_rotate_photos_180_tooltip": (
        "Master mode: each new photo starts rotated by 180° (V still turns it)."
    ),
    "preferences.camera_rotate_180": "Rotate live view 180°",
    "preferences.camera_rotate_180_tooltip": (
        "For a camera mounted upside-down over the negative (a common copy-stand"
        " setup) — only affects the on-screen live view image, never the RAW file"
        " itself."
    ),
    "preferences.camera_guide_visible": "Live view centering symbol",
    "preferences.camera_guide_visible_tooltip": (
        "Drawn at the centre of the live view. Quick toggle: X, or the + button on the live view."
    ),
    "preferences.camera_guide_symbol": "Symbol",
    "preferences.camera_guide_symbol_auto": "Automatic (full cross in master mode)",
    "preferences.camera_guide_symbol_full": "Full cross (light, semi-transparent)",
    "preferences.camera_guide_symbol_cross": "Cross",
    "preferences.camera_guide_symbol_reticle": "Reticle (empty centre)",
    "preferences.camera_guide_symbol_dot": "Dot",
    "preferences.camera_guide_color": "Colour",
    "preferences.camera_guide_color_red": "Red",
    "preferences.camera_guide_color_yellow": "Yellow",
    "preferences.camera_guide_color_green": "Green",
    "preferences.camera_guide_color_cyan": "Cyan",
    "preferences.camera_guide_color_white": "White",
    "preferences.camera_install_title": "Tethered camera support",
    "preferences.camera_install_question": (
        "Tethered capture needs an extra Python package (gphoto2) that isn't"
        " installed yet. Install it now? This downloads it from PyPI into"
        " ScanAssistant's own virtual environment — nothing else changes."
    ),
    "preferences.camera_install_success": ("Installed. Tethered camera support is now enabled."),
    "preferences.camera_install_failed": ("Could not install the camera package: {error}"),
    "capture.camera_unavailable": (
        "Tethered camera is enabled but its package isn't installed in this"
        " environment — capture continues without it. Install it from"
        " Preferences ▸ Camera."
    ),
    "preferences.export_settings": "Export settings…",
    "preferences.import_settings": "Import settings…",
    "preferences.restart_notice": "Settings imported. Restart ScanAssistant to fully apply them.",
    "preferences.shortcuts_press_key": "Press a key…",
    "preferences.shortcuts_reset": "Reset",
    "preferences.shortcuts_reset_all": "Reset all to defaults",
    "preferences.shortcuts_invalid_key": (
        "{shortcut} can't be used — only letters, digits, function keys, arrows,"
        " Enter, Escape, Space, Tab (with modifiers) are allowed, and Ctrl+S never is."
    ),
    "preferences.shortcuts_conflict": "{shortcut} is already used by “{action}” in this context.",
    "preferences.shortcuts_conflict_book": "{shortcut} already used by “{action}” (book mode).",
    "preferences.shortcuts_context_capture": "Capture",
    "preferences.shortcuts_context_name_conflict": "Name conflict",
    "preferences.shortcuts_context_global": "Global",
    "preferences.shortcuts_context_book": "Book mode",
    "shortcuts_window.shot": "Shot",
    "shortcuts_window.view": "View",
    "shortcuts_window.frame": "Frame",
    "shortcuts_window.book": "Book",
    "shortcuts_window.application": "Application",
    "shortcuts_window.conflict": "Name conflict",
    "shortcuts_window.unassigned": "not set",
    "shortcuts_window.greyed": "Grey: not used in this campaign.",
    "shortcuts_window.frame_move": "Move",
    "shortcuts_window.frame_move_fast": "Move 10 times faster",
    "shortcuts_window.frame_resize": "Resize",
    "shortcuts_window.frame_resize_fast": "Resize in larger steps",
    "shortcuts_window.frame_turn": "Straighten",
    "shortcuts_window.frame_drag": "Move or resize",
    "shortcuts_window.next_field": "Next field",
    "shortcuts_window.stitching": "Post-processing, Image step",
    "shortcuts_window.stitching_fit": "Fit the image",
    "shortcuts_window.stitching_full_size": "Show at 100 %",
    "shortcuts_window.stitching_zoom": "Zoom",
    "shortcuts_window.stitching_pan": "Pan",
    "shortcuts_window.stitching_rotate": "Rotate 90°",
    "shortcuts_window.stitching_straighten": "Straighten (Shift: 10 times faster)",
    "shortcuts_window.stitching_grid": "Next crop grid",
    "shortcuts_window.stitching_line": "Straighten along a line",
    "shortcuts_window.stitching_save": "Save",
    "shortcuts_window.stitching_cancel": "Cancel",
    "shortcuts_window.keys_wheel": "Wheel",
    "shortcuts_window.keys_right_drag": "Right drag",
    "preferences.shortcut_toggle_live_view_zoom": "Live view zoom 100 %",
    "preferences.shortcut_finalize": "Finalize the current image",
    "preferences.shortcut_reject": "Reject the current image",
    "preferences.shortcut_rotate": "Rotate 90°",
    "preferences.shortcut_recompute_frame": "Recompute frame",
    "preferences.shortcut_master_preview": "Master preview",
    "preferences.shortcut_cycle_preview": "Cycle preview",
    "preferences.shortcut_go_to_name": "Go to name",
    "preferences.shortcut_rename_current": "Rename (simple capture)",
    "preferences.shortcut_trigger_capture": "Trigger the camera",
    "preferences.shortcut_pause_resume": "Pause / Resume",
    "preferences.shortcut_toggle_live_view": "Live view on / off",
    "preferences.shortcut_toggle_live_view_panel": "Live view panel",
    "preferences.shortcut_book_piece": "Insert",
    "preferences.shortcut_book_same": "Same subject",
    "preferences.shortcut_book_keep_open": "Keep insert open / back to pages",
    "preferences.shortcut_book_later": "Later",
    "preferences.shortcut_book_alert": "Alert",
    "preferences.shortcut_book_double": "Double page",
    "preferences.shortcut_book_resume": "Resume sequence",
    "preferences.shortcut_book_previous_view": "Previous view",
    "preferences.shortcut_book_next_view": "Next view",
    "preferences.shortcut_book_side": "Change side (left or right pages)",
    "preferences.shortcut_book_swap_view": "Swap live view and photo",
    "preferences.shortcut_pick_white_balance": "Pick white balance",
    "preferences.shortcut_stop_capture": "Stop capture",
    "preferences.shortcut_toggle_center_cross": "Live view framing marks",
    "preferences.shortcut_cycle_live_view_gain": "Live view gain",
    "preferences.shortcut_toggle_guides": "Rule-of-thirds guides",
    "preferences.shortcut_option_1": "Rename current image",
    "preferences.shortcut_option_2": "Replace existing",
    "preferences.shortcut_option_3": "Rename existing",
    "preferences.shortcut_new_campaign": "New campaign",
    "preferences.shortcut_open_campaign": "Open a campaign",
    "preferences.shortcut_quit": "Quit",
    "preferences.shortcut_search_csv": "Search in the CSV viewer",
    "preferences.shortcut_start_capture": "Start capture",
    "preferences.shortcut_shortcuts_help": "Keyboard shortcuts help",
    "preferences.shortcut_fullscreen": "Full screen",
    "history.title": "Session history",
    "menu.project_open_folder": "Open campaign folder",
    "menu.project_today_log": "Today's log",
    "menu.capture": "Capture",
    "menu.capture_start": "Start capture",
    "menu.capture_stop": "Stop",
    "menu.capture_pause_resume": "Pause / Resume",
    "menu.capture_finalize": "Finalize current image",
    "menu.capture_reject": "Reject current image",
    "menu.capture_rename": "Rename current image…",
    "menu.capture_go_to_name": "Go to name…",
    "menu.capture_release_camera": "Release camera from file manager",
    "menu.view_live_view": "Show/hide live view panel",
    "menu.processing": "Processing",
    "menu.processing_recompute_frame": "Recompute frame",
    "menu.processing_rotate": "Rotate 90°",
    "menu.processing_master_preview": "Master preview",
    "menu.processing_regenerate": "Regenerate current image exports",
    "menu.metadata": "Metadata",
    "menu.metadata_campaign_iptc": "Campaign IPTC…",
    "menu.metadata_check_exiftool": "Check exiftool",
    "metadata.exiftool_available": "exiftool is available — derivatives will carry metadata.",
    "metadata.exiftool_unavailable": (
        "exiftool not found — exports will be written without metadata."
    ),
    "menu.view": "View",
    "menu.view_fullscreen": "Full screen",
    "menu.view_brightness": "Interface brightness",
    "menu.view_brightness_normal": "Normal",
    "menu.view_brightness_dimmed": "Dimmed",
    "menu.view_brightness_minimal": "Minimal",
    "menu.view_export_queue": "Export queue",
    "menu.view_history": "Session history",
    "menu.mode": "Mode",
    "menu.mode_capture": "Capture",
    "menu.mode_postprocessing": "Post-processing",
    "mode.switch_refused": "Stop the capture session to switch to Post-processing",
    "postprocessing.tools": "Tools",
    "tool.stitching": "Stitching",
    "stitching.step_views": "Views",
    "stitching.step_stitching": "Stitching",
    "stitching.step_image": "Image",
    "stitching.open_image": "Open a stitched image…",
    "stitching.open_file": "TIFF file…",
    "stitching.open_folder": "Work folder…",
    "stitching.open_file_title": "Open a stitched image",
    "stitching.open_folder_title": "Open a work folder",
    "stitching.open_failed": "Cannot open {name}: {error}",
    "msg.stitch.no_render": "no {file} in {name}",
    "msg.stitch.no_master": "master image not found: {name}",
    "msg.stitch.not_openable": "not a TIFF image or a work folder: {name}",
    "msg.stitch.not_tiled": "TIFF is not tiled",
    "image.layer_seams": "Seams",
    "image.fit": "Fit",
    "image.zoom_100": "100 %",
    "image.hint": "Drag a side or a corner to crop · Right-drag along an edge to straighten",
    "image.megapixels": "{value} Mpx",
    "image.pixels": "{width} × {height} px",
    "image.real_size_cm": "{width} × {height} cm",
    "image.real_size_mm": "{width} × {height} mm",
    "image.views_stitched": "{count} views stitched",
    "image.views_stitched_aside": "{count} views stitched, {aside} set aside",
    "image.rotate": "Rotate",
    "image.rotate_left": "90° left",
    "image.rotate_right": "90° right",
    "image.straighten": "Straighten",
    "image.grid": "Grid",
    "image.grid_none": "None",
    "image.grid_5": "5 × 5",
    "image.grid_10": "10 × 10",
    "image.equal_margins": "Equal margins",
    "image.margin_off": "off",
    "image.margin_px": "{px} px",
    "image.margin_px_mm": "{px} px · {mm} mm",
    "image.edges": "Edges",
    "image.edges_crop": "Crop",
    "image.edges_keep": "Keep edges",
    "image.alignment_good": "Alignment good",
    "image.alignment_check": "Alignment to check",
    "image.alignment_poor": "Alignment poor",
    "image.seams_one": "1 seam to check",
    "image.seams_many": "{count} seams to check",
    "image.seam_link": "Seam {a} / {b}",
    "image.line_horizontal": "{angle} horizontal",
    "image.line_vertical": "{angle} vertical",
    "image.focus_softer_top_left": "Focus softer toward the top left of each view",
    "image.focus_softer_top_right": "Focus softer toward the top right of each view",
    "image.focus_softer_bottom_left": "Focus softer toward the bottom left of each view",
    "image.focus_softer_bottom_right": "Focus softer toward the bottom right of each view",
    "image.report": "Report",
    "image.report_back": "Image",
    "image.report_title": "Processing sheet · {name}",
    "image.report_error": "The report cannot be read: {error}",
    "image.save": "Save",
    "image.save_exists": "{name} already exists",
    "image.save_as": "Save as {name}",
    "image.replace": "Replace",
    "image.cancel": "Cancel",
    "image.saving": "Saving · {percent} %",
    "image.saved": "Saved {name}",
    "image.save_failed": "Not saved: {error}. The master image is unchanged.",
    "image.save_cancelled": "Save cancelled. Nothing written.",
    "image.tile_error": "Part of the image cannot be read: {error}",
    # --- Stitching: Views step ---
    "views.open_folder": "Open folder…",
    "views.open_folder_title": "Open a folder of views",
    "views.hint": "Open a folder of views, or drop one here",
    "views.empty": "No view in this folder",
    "views.reading": "Reading previews · {done} / {total}",
    "views.read": "{total} previews read",
    "views.none": "No folder",
    "views.count": "{count} views",
    "views.count_one": "1 view",
    "views.same_settings": "Same settings on all views",
    "views.gap": "{name} differs on {count} views",
    "views.gap_exposure": "Exposure",
    "views.gap_aperture": "Aperture",
    "views.gap_iso": "ISO",
    "views.gap_focal_length": "Focal length",
    "views.gap_lens": "Lens",
    "views.gap_camera": "Camera",
    "views.gap_white_balance_mode": "White balance mode",
    "views.gap_camera_white_balance": "White balance",
    "views.wb_ignored": "Ignored: stitching uses one white balance for all views.",
    "views.unreadable": "{count} files cannot be read",
    "views.output": "Output",
    "views.output_change": "Change…",
    "views.output_title": "Choose the output folder",
    "views.output_inside": "The output folder cannot be the views folder or inside it.",
    "views.output_unwritable": "The output folder cannot be written. Change it.",
    "views.grid": "Grid (optional)",
    "views.grid_rows": "Rows",
    "views.grid_cols": "Columns",
    "views.order_rows": "Rows, same direction",
    "views.order_serpentine_rows": "Rows, alternating",
    "views.order_columns": "Columns, same direction",
    "views.order_serpentine_columns": "Columns, alternating",
    "views.grid_note": "Found automatically from the views. This is only a hint.",
    "views.stitch": "Stitch",
    "views.running": "Stitching in progress",
    # --- Stitching: Stitching step ---
    "stitch.step_read": "Reading views",
    "stitch.step_overlaps": "Finding overlaps",
    "stitch.step_placing": "Placing views",
    "stitch.step_aligning": "Aligning",
    "stitch.step_developing": "Developing views",
    "stitch.step_rendering": "Rendering",
    "stitch.step_levels": "Preview levels",
    "stitch.title": "Stitching {kept} of {total} views",
    "stitch.title_total": "Stitching {total} views",
    "stitch.detail_views": "{count} views",
    "stitch.detail_progress": "{done} of {total}",
    "stitch.detail_overlaps": "{count} overlaps",
    "stitch.detail_grid": "grid {rows} × {cols}",
    "stitch.detail_aside": "{count} set aside",
    "stitch.detail_bands": "{done} of {total} bands",
    "stitch.detail_balanced": "exposure balanced",
    "stitch.reused": "reused",
    "stitch.eta": "about {time} left",
    "stitch.seconds": "{n} s",
    "stitch.minutes": "{n} min",
    "stitch.minutes_seconds": "{m} min {s:02d} s",
    "stitch.hours_minutes": "{h} h {m:02d} min",
    "stitch.starting": "Starting",
    "stitch.stopping": "Stopping…",
    "stitch.cancel": "Cancel",
    "stitch.resume": "Resume",
    "stitch.place": "Place",
    "stitch.aside_duplicate": "duplicate",
    "stitch.aside_blank": "blank",
    "stitch.aside_saturated": "saturated",
    "stitch.aside_unlinked": "unlinked",
    "stitch.aside_unreadable": "unreadable",
    "stitch.aside_left_out": "left out",
    "stitch.range": "{first} to {last}",
    "stitch.unplaced_no_overlap": "no overlap with the others",
    "stitch.unplaced_no_correlation": "no reliable match",
    "stitch.unplaced_no_hint": "no position to start from",
    "stitch.unplaced_no_image": "image missing",
    "stitch.unplaced_not_requested": "not placed",
    "stitch.place_manually": "Place manually",
    "stitch.leave_out": "Leave out",
    "stitch.placing_hint": "Drag the views onto the mosaic · Enter places · Esc leaves out",
    "stitch.fact_grid": "Grid",
    "stitch.fact_declared": "Declared",
    "stitch.fact_overlaps": "Overlaps",
    "stitch.fact_model": "Model",
    "stitch.fact_size": "Final size",
    "stitch.grid_value": "{rows} × {cols} · {order}",
    "stitch.order_rows": "rows",
    "stitch.order_serpentine_rows": "alternating rows",
    "stitch.order_columns": "columns",
    "stitch.order_serpentine_columns": "alternating columns",
    "stitch.order_free": "free order",
    "stitch.overlaps_value": "{count} found",
    "stitch.model_translation": "Translation",
    "stitch.model_similarity": "Similarity",
    "stitch.model_affine": "Affine",
    "stitch.model_homography": "Homography",
    "stitch.fit_good": "tight",
    "stitch.fit_check": "loose",
    "stitch.fit_bad": "poor",
    "stitch.fit_px": "{rms} px",
    "stitch.size_value": "about {mpx} Mpx",
    "stitch.stopped": "Stopped at {step}. Work kept.",
    "stitch.failed": "Stopped at {step}: {error}. Views unchanged, work kept.",
    "stitch.status_step": "Stitching · {step}",
    "stitch.status_done": "Stitched {name}",
    "stitch.deliverables_failed": (
        "Image written, but not its report and project: {error}. See the work folder log."
    ),
    "stitch.status_stopped": "Stitching stopped. The work done is kept.",
    "menu.help": "Help",
    "menu.help_shortcuts": "Keyboard shortcuts",
    "menu.help_check_updates": "Check for updates…",
    "menu.help_about": "About",
    # --- Updates (manual or opt-in-at-startup only, never periodic) ---
    "update.check_title": "Check for updates",
    "update.up_to_date": "ScanAssistant is up to date.",
    "update.not_git": (
        "This installation wasn't set up with git — reinstall using "
        "install.sh/install.ps1 to update."
    ),
    "update.check_failed": "Could not check for updates: {error}",
    "update.available_question": "An update is available ({local} → {remote}). Update now?",
    "update.apply_success": "Update applied. Restart ScanAssistant to use the new version.",
    "update.apply_failed": "Update failed: {error}",
    "update.local_changes_blocking": (
        "The update was blocked by uncommitted local changes to:\n\n{files}\n\n"
        "Discard them and update anyway? This cannot be undone.\n\n{error}"
    ),
    "home.update_available": (
        "An update is available ({local} → {remote}) — Help ▸ Check for updates."
    ),
    # --- Capture screen ---
    "book.over_limit": "Extra digit in number",
    "book.insert": "Insert",
    "book.same_subject": "Same subject",
    "book.keep_open": "Keep insert open",
    "book.back_to_pages": "Back to pages",
    "book.double_page": "Double page",
    "book.piece_later": "Insert later",
    "book.page_later": "Page {page} later",
    "book.cancel_later": "Cancel later",
    "book.alert": "Alert",
    "book.remove_alert": "Remove alert",
    "book.resume": "Resume sequence",
    "book.shoot": "Capture",
    "book.next_photo": "Next photo",
    "book.next_double": "Double page {left} | {right}",
    "book.next_view_number": ", view {number}",
    "book.next_page_number": ", page {number}",
    "book.page_left": "Page {page}, left",
    "book.page_right": "Page {page}, right",
    "book.piece_of": "Insert {piece} of page {page}",
    "book.jump_taken": "Page {page} taken. Next: page {next}",
    "book.jump_later": "Page {page} later. Next: page {next}",
    "book.left_pages": "Left pages",
    "book.right_pages": "Right pages",
    "book.column_left": "Left",
    "book.column_right": "Right",
    "book.filter_all": "All",
    "book.filter_later": "Later ({count})",
    "book.filter_alerts": "Alerts ({count})",
    "book.photos_one": "1 photo",
    "book.photos": "{count} photos",
    "book.views_one": "1 view",
    "book.views": "{count} views",
    "book.empty": "empty",
    "book.to_take": "to take",
    "book.later_state": "later",
    "book.in_double": "in double page",
    "book.receiving": "receiving",
    "book.unreadable": "no preview",
    "book.nothing_here": "Nothing here.",
    "book.last": "last",
    "book.cover_front": "cover",
    "book.cover_inside": "inside cover",
    "book.alert_badge": "Alert",
    "book.alert_reason": "Alert: {reason}",
    "book.alert_on": "Alert on {name}",
    "book.alert_placeholder": "Why? (optional)",
    "book.alert_ok": "OK",
    "book.double_caption": "{name}: double page",
    "book.subject_views": "{subject}: {views}",
    "book.close": "Close",
    "book.all_views": "All views",
    "book.previous_view": "Previous view",
    "book.next_view": "Next view",
    "book.open_piece": "{piece} kept open: each photo is added",
    "book.open_piece_view": "{piece} kept open (view {view} shown)",
    "book.open_simple": "Single views",
    "book.live_view": "Live view",
    "book.key.space": "Space",
    "book.key.backspace": "Backspace",
    "book.key.left": "Left",
    "book.key.right": "Right",
    "book.key.enter": "Enter",
    "book.key.escape": "Esc",
    "book.shot_no_camera": (
        "Camera not driven: {stop}, then File > Preferences > Camera. Or fire it from the camera."
    ),
    "book.fix_insert": "Missed page before {page}",
    "book.fix_close": "Close the gap at {page}",
    "book.fix_cote": "Correct call number",
    "book.fix_confirm": "Rename",
    "book.fix_cancel": "Cancel",
    "book.fix_cote_placeholder": "Right call number",
    "book.fix_cote_hint": "Type the right call number, then Enter.",
    "book.fix_pages": "{first} to {last} ({photos}) become {new_first} to {new_last}.",
    "book.fix_one_page": "{first} ({photos}) becomes {new_first}.",
    "book.fix_names": "{idno} becomes {new_idno}: {photos} renamed ({new_first} to {new_last}).",
    "book.fix_no_names": "{idno} becomes {new_idno}: no photo to rename.",
    "book.fix_done": "Renamed: {photos}.",
    "book.fix_done_missing": "Renamed, but not found in RAW: {names}.",
    "book.fix_undone": "Nothing changed, names put back ({error}).",
    "book.fix_blocked": (
        "Renaming of {idno} half done, book_renaming.json unreadable: no photo. Match the names"
        " in RAW/ to inventory.csv, or delete that file."
    ),
    "book.fix_plan_dropped": ("Unreadable renaming plan set aside: the names are whole."),
    "book.fix_stuck": (
        "Renaming unfinished ({error}). No photo until it is done; it is retried by itself."
    ),
    "book.shot_renaming": "Renaming unfinished: no photo yet, it is retried by itself.",
    "book.fix_refused_receiving": "A photo is being received: wait, then click again.",
    "book.fix_refused_suspended": "Processing is paused or suspended: resume first.",
    "book.fix_refused_inventory": "inventory.csv is not saved: solve that first.",
    "book.fix_refused_unfinished": "Another renaming is not finished: try again shortly.",
    "book.fix_refused_taken": "Refused: “{name}” already exists.",
    "book.fix_refused_missing": "Refused: “{name}” is not in RAW.",
    "book.fix_refused_unreadable": "Refused: cannot read “{name}”.",
    "book.fix_refused_limit": "Refused: pages would go beyond {top}.",
    "book.fix_refused_not_empty": "Refused: page {page} is not empty.",
    "book.fix_refused_open_piece": "Go back to pages first.",
    "book.fix_refused_nothing": "Nothing to renumber here.",
    "book.fix_refused_changed": "The pages have changed: check the sentence again.",
    "book.fix_refused_same_cote": "This is already the call number.",
    "book.fix_refused_cote_taken": "Refused: “{cote}” is another book of this campaign.",
    "book.fix_refused_no_book": "No book open.",
    "book.fix_refused_plan_unwritten": "Refused, nothing changed: campaign folder not writable.",
    "book.shot_paused": "Paused: {pause} to resume, then {key}.",
    "book.camera_off": (
        "Camera not driven: {stop}, then File > Preferences > Camera, tick “Enable tethered "
        "camera”, then restart ScanAssistant."
    ),
    "book.reject": "Reject",
    "book.reject_name": "Reject {name}",
    "book.skip": "Skip {name}",
    "book.skipped": "{name} skipped: left empty.",
    "book.rejected_note": "{name} rejected. {key}: shoot it again. {back}: skip.",
    "book.reject_again": "{name} already rejected. {shoot}: shoot it again. {back}: skip.",
    "book.reject_receiving": "Photo still being received: {key} again once stored.",
    "book.reject_paused": "Paused with a photo waiting: {pause} to resume, then {key}.",
    "book.reject_pending": "Photo still being received: {key} again once stored.",
    "book.reject_choose": (
        "{subject}: {count} views. Click the one to reject, then {key}. Nothing rejected."
    ),
    "book.reject_empty": "{subject}: no photo to reject.",
    "book.reject_none": "No photo to reject: click its page, then {key}.",
    "book.reject_failed": "{name} not rejected, file untouched: {error}",
    "book.remove_piece": "Remove insert {piece}",
    "book.cote_refused": "Call number “{cote}” refused: {reason}",
    "book.first_page": "First page",
    "book.alert_resume_hint": "{key}: back to capture",
    "book.inset_receiving": "Receiving: {name}",
    "book.shot_not_connected": (
        "Camera not detected: plug it in, switch it on, then {key}. No page used up."
    ),
    "book.shot_suspended": "Processing suspended: no photo until it resumes.",
    "book.recovered": "Stopped unexpectedly: photo {name} is stored.",
    "book.shot_no_cote": "No call number: scan or type it ({cote}), then {key}.",
    "book.shot_typing_cote": "Call number not validated: Enter, then {key}.",
    "book.shot_bad_cote": "Call number refused: fix it ({cote}, then Enter), then {key}.",
    "book.shot_no_book": ("Page sequence unreadable (book.json): no photo asked. See debug.log."),
    "book.no_cote": "Call number? ({key})",
    "book.cote_placeholder": "Call number: scan, or {shortcut} to type",
    "book.cote_tooltip": "Call number of the book being photographed ({shortcut} to type it)",
    "book.dropped": "Not saved: {names} ({reason}). Click the empty page, then {key}.",
    "book.dropped_next": "Not saved: {names} ({reason}). Shoot it again: {key}.",
    "book.drop_camera": "nothing received from the camera",
    "book.drop_timeout": "no file within 60 s",
    "book.drop_operator": "given up",
    "book.drop_stopped": "capture stopped before it arrived",
    "book.drop_restarted": "application stopped before it arrived",
    "book.drop_not_ingested": "copy not verified, file left in the watched folder",
    "book.drop_vanished": "file gone from the watched folder",
    "book.extra_files": (
        "{name}: several files for one shot. {kept} stored, {left} left in the watched folder. "
        "Which is right is not known: check the page."
    ),
    "book.left_on_card": (
        "Left on the camera card: {names}. Not asked for, or arrived too late: check the last page."
    ),
    "book.and_more": " and {count} more",
    "book.leftover": (
        '{count} file(s) not stored in watched folder "{folder}": shoot the missing pages '
        "again, then move these files out."
    ),
    "book.rename_refused": "{old} keeps its name: cannot rename it to {new}.",
    "book.name_taken": "{name} already existed: photo stored as {used}.",
    "book.check_names": "{count} files received for {name}: check the names (click the page).",
    "book.number_too_long": "{name}: number longer than {digits} digits, name kept whole.",
    "book.loaded_backup": "book.json damaged: backup copy used.",
    "book.loaded_rebuilt": (
        'book.json lost: pages rebuilt from RAW. Alerts and "later" marks are lost.'
    ),
    "book.loaded_repaired": (
        "book.json matched with RAW: {added} view(s) added, {missing} without a file."
    ),
    "book.loaded_lost": '{count} note(s) lost: check the alerts and "later" marks.',
    "book.screen_error": "Book screen: {error}. Capture goes on; see debug.log.",
    "book.receiving_last": "Receiving the last photo before stopping…",
    "book.inset_last": "Last: {name}",
    "book.inset_chosen": "Chosen: {name}",
    "book.swap_tooltip": "Swap live view and photo ({key})",
    "book.no_live": "Live view closed: {key} to open it.",
    "book.photo_unreadable": "{name}: preview unreadable (file kept in RAW).",
    "book.reject_not_shown": "Only the last photo can be rejected: {key}, then try again.",
    "shortcuts_window.focus_cote": "Call number field",
    "capture.preview_ready_next": "Ready — next: {name}",
    "capture.preview_copying": "{name} — copying…",
    "capture.preview_processing": "{name} — processing…",
    "capture.preview_unavailable": "Preview unavailable (unreadable RAW): {error}",
    "capture.highlights_ok": "RAW highlights: OK",
    "capture.highlights_clipped": "RAW highlights clipped: {channels}",
    "capture.highlights_unmeasured": "RAW highlights: not measured, RAW safe",
    "capture.progress": "{done}/{total} · {pct}%",
    "capture.next": "next: {name}",
    "capture.queue": "export queue: {count}",
    "capture.mode_capture": "● CAPTURE",
    "capture.mode_pause": "● PAUSE",
    "capture.status_rejected": "Rejected {name}",
    "capture.status_conflict": "Name conflict: {name} already exists",
    "capture.conflict_title": "Name conflict: {name} already exists — choose 1, 2, or 3.",
    "capture.conflict_option1": "1 — Rename current image",
    "capture.conflict_use_next_free": "Use next free name",
    "capture.conflict_option2": "2 — Replace existing",
    "capture.conflict_option3": "3 — Rename existing file",
    "capture.status_export_done": "Exports complete ({name})",
    "capture.status_rotation": "Rotation: {rotation_deg}°",
    "capture.status_validation_waiting": "Validating as soon as the frame is detected",
    "capture.status_validation_dropped": "Not validated: press {key} again",
    "capture.frame_missed_title": "Frame not detected",
    "capture.frame_missed": "{name} saved without its frame: reopen it, then press {key}",
    "capture.held_export_failed": (
        "{name} not exported yet, RAW safe. Project > Statistics > Completeness check"
    ),
    "capture.status_reopened": "Reopened {name} for correction",
    "capture.status_reopen_busy": "Finalize or reject the current image before reopening another",
    "capture.status_unknown_name": "Unknown or already-used name: {name}",
    "capture.dismiss_warning": "Dismiss",
    "capture.status_image_errored": "{name} flagged as error ({code}) — see Statistics to retry.",
    "capture.status_white_balance_pick": (
        "Click a neutral point in the preview to set white balance…"
    ),
    "capture.status_white_balance_cancelled": "White balance pick cancelled",
    "capture.status_white_balance_set": "White balance set for the rest of the session",
    "capture.status_white_balance_error": "Could not read that RAW to set white balance",
    "capture.camera_release_status": "Released camera from file manager, reconnecting…",
    "capture.campaign_folder_lost": (
        "Cannot write to {folder}. Reconnect the disk or restore write access; "
        "capture resumes by itself."
    ),
    "capture.watched_folder_lost": (
        "Watched folder unreachable: {folder}. Reconnect it; capture resumes by itself."
    ),
    "capture.folder_unwritable": (
        "Cannot write to {folder}. Restore write access or free space; held in memory."
    ),
    "capture.stopped_unsaved": "{folder} not written: check the last photos when reopening.",
    "capture.suspended_no_shot": "No photo: processing suspended. Fix the red banner, then {key}.",
    "capture.processing_resumed": "Capture resumed.",
    "project.state_rebuilt": (
        "state.json was damaged: rebuilt, old file kept as {name}. Check the last photo."
    ),
    "project.open_failed": ("Cannot open {folder}: a campaign file is damaged.\n{error}"),
    "project.open_unwritable": (
        "Cannot write to {folder}. Reconnect the disk or restore write access, "
        "then open again.\n{error}"
    ),
    "capture.resume_processing": "Resume processing",
    "capture.photo_set_aside": "Earlier photo saved in UNNAMED, without a name: {names}.",
    "capture.photo_left_on_card": "Earlier photo left on the camera card: {names}.",
    "capture.card_not_checked": "Camera card not checked for earlier photos.",
    "capture.left_on_card_at_stop": (
        "Photo left on the camera card, not stored: {names}. Copy it from the card."
    ),
    "capture.check_last_names": "Check the last names.",
    "capture.overwrite_inventory": "Overwrite CSV with current state",
    "capture.recovery_report_title": "Recovery after interruption",
    "capture.go_to_name_placeholder": "Go to name… (Enter to jump, Escape to cancel)",
    "capture.exhaustion_name_placeholder": (
        "No name left in the inventory — type one (Enter to confirm, Escape to cancel)"
    ),
    "capture.confidence_reliable": "● RELIABLE {score}",
    "capture.confidence_review": "● TO CHECK {score}",
    "capture.confidence_impossible": "● IMPOSSIBLE {score}",
    "capture.confidence_manual": "● MANUAL",
    "capture.frame_detecting": "Detecting frame…",
    "capture.frame_veil": "Detecting frame",
    "capture.frame_late_title": "Frame not detected",
    "capture.frame_late": "Detection is taking too long: press {key} to try again",
    "history.frame_unseen": "Frame not seen",
    "history.frame_unseen_tooltip": "{name}: left before its frame was found. Click to check it.",
    "preferences.veil_until_framed": "Veil the photo until its frame is found",
    "capture.frame_square": "Square frame {side} px",
    "capture.cannot_start_title": "Cannot start capture",
    "capture.error_csv_exhausted": (
        "No name left in the inventory. Add rows to the CSV or finish the campaign."
    ),
    "capture.error_watched_folder_missing": "The watched folder is not set or does not exist.",
    "capture.error_watched_folder_inaccessible": "The watched folder is not accessible: {error}",
    # --- Live view / remote trigger (tethered camera) ---
    "live_view.live_badge": "LIVE",
    "live_view.capturing": "Capturing…",
    "live_view.no_image": "NO IMAGE",
    "live_view.recovering": "Live view: no image, restarting ({attempt}/{total})",
    "live_view.fps_unlimited": "Unlimited",
    "live_view.fps_label": "FPS",
    "live_view.fps_measured": "{fps:.0f} fps",
    "live_view.fps_measured_pending": "— fps",
    "live_view.opacity_label": "Opacity",
    "live_view.toggle_tooltip": "Toggle live view (L)",
    "live_view.expand_tooltip": "Click to enlarge",
    "live_view.guide_tooltip": "Framing marks (X)",
    "live_view.gain_tooltip": "Brighten the live view only, the shot is unchanged (B)",
    "live_view.gain_button": "Gain x{gain}",
    "live_view.focus_zoom_tooltip": "Camera zoom 100% to check focus",
    "live_view.collapse_tooltip": "Back to thumbnail",
    "live_view.close_tooltip": "Hide the live view panel (View menu to bring it back)",
    # --- New campaign wizard ---
    "wizard.title": "New campaign",
    "wizard.browse": "Browse…",
    "wizard.creation_failed_title": "Could not create the campaign",
    "common.horizontal": "Horizontal",
    "common.vertical": "Vertical",
    "common.pin_on_top": "Keep on top",
    "wizard.step1.title": "Identity",
    "wizard.step1.subtitle": "Name and describe this campaign.",
    "wizard.step1.name": "Name",
    "wizard.step1.description": "Description",
    "wizard.step1.operator": "Operator",
    "wizard.step1.institution": "Institution",
    "wizard.step1.negative_format": "Negative format (documentary label)",
    "wizard.step1.mode": "Capture mode",
    "wizard.step1.mode_negative": "Negative (inverted positive)",
    "wizard.step1.mode_master": "Master (TIFF + JPEG, no inversion)",
    "wizard.step1.mode_simple": "Simple (RAW only)",
    "wizard.step1.mode_book": "Book",
    "wizard.step1.hint_negative": "Frame detection, inverted positive, TIFF and JPEG exports.",
    "wizard.step1.hint_master": (
        "Objects, coins: TIFF and JPEG masters, no inversion. The square frame is "
        "centered on the coin."
    ),
    "wizard.step1.hint_simple": (
        "Only renames and files the RAWs: no frame, no positive, no exports. "
        "The Framing and Exports steps are skipped."
    ),
    "wizard.step1.hint_book": (
        "Book or register, one side then the other. RAW only, named by call number and page."
    ),
    "wizard.step1.clone_button": "Clone settings from an existing campaign…",
    "wizard.step1.clone_browse_title": "Select an existing campaign folder",
    "wizard.step1.clone_failed_title": "Could not clone settings",
    "wizard.step1.clone_applied": "Settings cloned from {name}.",
    "wizard.step2.title": "Folders",
    "wizard.step2.subtitle": "Where the campaign is stored, and where the camera drops files.",
    "wizard.step2.location": "Campaign location",
    "wizard.step2.campaign_folder_preview": "Campaign folder: {root}",
    "wizard.step2.watched_folder": "Watched folder",
    "wizard.step2.watched_folder_help": (
        "Files dropped here are moved into the campaign once verified "
        "(single copy, never duplicated)."
    ),
    "wizard.step3.title": "Naming",
    "wizard.step3.subtitle": (
        "Choose where the names of the images come from: an ordered CSV list, or the idno "
        "read on each label."
    ),
    "wizard.step3.book_subtitle": "Call number typed or scanned for each register.",
    "wizard.step3.csv_path": "CSV file",
    "wizard.step3.csv_browse": "Select a CSV file",
    "wizard.step3.name_column": "Name column",
    "wizard.step3.has_header": "First row is a header (uncheck for a plain list of names)",
    "wizard.step3.preview_label": "Preview (first 20 rows):",
    "wizard.step3.validation_ok": "{rows} row(s) ready to import.",
    "wizard.step3.validation_warnings": " ({count} warning(s))",
    "wizard.step3.validation_errors": "{count} problem(s) found — fix the CSV and retry:",
    "wizard.master.title": "Square frame",
    "wizard.master.subtitle": "The frame is centered on the coin; C centers it again.",
    "wizard.master.square_side": "Square side (% of the short side)",
    "wizard.master.assembly": "Obverse + reverse view",
    "wizard.master.blend_seam": "Blend the seam",
    "wizard.master.blend_seam_tooltip": (
        "Evens out the background where the two faces meet; the coin is not touched"
    ),
    "wizard.master.assembly_tooltip": (
        "One JPEG per idno with the first two images side by side, in ASSEMBLY. "
        "Needs naming from an idno."
    ),
    "wizard.step4.title": "Shooting and cropping",
    "wizard.step4.subtitle": "Default orientation and cropping behavior for this campaign.",
    "wizard.step4.framing_enabled": "Automatic frame detection enabled",
    "wizard.step4.default_orientation": "Default orientation",
    "wizard.step4.size_mode": "Dimensions mode",
    "wizard.step4.size_mode_native": "Native (each negative keeps its detected size)",
    "wizard.step4.size_mode_fixed": "Fixed (constant final size)",
    "wizard.step4.final_width": "Final width (px)",
    "wizard.step4.final_height": "Final height (px)",
    "wizard.step4.margin_pct": "Margin",
    "wizard.step4.detection_budget": "Frame detection quality/time budget",
    "wizard.step4.detection_budget_hint": (
        "More time buys a higher-resolution, more-iterated detection pass "
        "(imaging.framing.BUDGET_TIERS_S) — the default (4s) already covers "
        "the vast majority of real negatives well; raise it if a specific "
        "campaign's detections need more care and capture cadence allows it."
    ),
    "wizard.step5.title": "Exports",
    "wizard.step5.subtitle": "Master and positive export settings.",
    "wizard.step5.enabled": "Enabled",
    "wizard.step5.tiff_group": "TIFF master",
    "wizard.step5.jpeg_master_group": "JPEG master",
    "wizard.step5.jpeg_positive_group": "JPEG reading positive",
    "wizard.step5.bits": "Bit depth",
    "wizard.step5.compression": "Compression",
    "wizard.step5.compression_none": "None",
    "wizard.step5.compression_lzw": "LZW",
    "wizard.step5.colorspace": "Color space",
    "wizard.step5.colorspace_srgb": "sRGB (color)",
    "wizard.step5.colorspace_gray": "Grayscale",
    "wizard.step5.quality": "JPEG quality",
    "wizard.step5.long_edge": "Long edge (px)",
    "wizard.step5.long_edge_full": "Full size",
    "wizard.step5.horizontal_flip": "Flip horizontally (reading orientation)",
    "wizard.step5.suffix": "Filename suffix",
    "wizard.step6.title": "IPTC metadata",
    "wizard.step6.subtitle": "Written to every export.",
    "wizard.step6.creator": "Creator",
    "wizard.step6.institution": "Institution",
    "wizard.step6.copyright": "Copyright",
    "wizard.step6.collection": "Collection",
    "wizard.step6.keywords": "Keywords",
    "wizard.step6.keywords_placeholder": "Comma-separated",
    "wizard.step7.title": "Summary",
    "wizard.step7.subtitle": "Review before creating the campaign.",
    "wizard.step7.create_button": "Create campaign",
    # --- Project screen ---
    "project.tab_summary": "Summary",
    "project.tab_folders": "Folders",
    "project.tab_capture": "Capture",
    "project.tab_framing": "Framing",
    "project.tab_exports": "Exports",
    "project.tab_metadata": "Metadata",
    "project.tab_csv": "CSV",
    "project.tab_export_queue": "Export queue",
    "project.tab_log": "Log",
    "project.invalid_setting_title": "Invalid setting",
    "project.summary_counts": "{done} done · {remaining} remaining · {total} total",
    "project.summary_root": "Campaign folder: {root}",
    "project.reset_campaign_button": "Reset campaign…",
    "project.reset_campaign_title": "Reset this campaign?",
    "project.reset_campaign_confirm": (
        "Every row goes back to todo and the cursor returns to the start. "
        "TIFF/JPEG exports produced so far are deleted (they can always be "
        "regenerated). Captured negatives are never deleted — they're moved "
        "into a dated folder under BACKUP/ instead. Campaign settings are "
        "not affected. This cannot be undone from within the app."
    ),
    "project.open_campaign_folder": "Open campaign folder",
    "project.open_watched_folder": "Open watched folder",
    "project.export_group": "Export copies",
    "project.export_destination": "Destination folder",
    "project.export_layout": "Layout",
    "project.export_layout_flat": "All files in one folder",
    "project.export_layout_by_type": "One subfolder per file type",
    "project.export_button": "Export now",
    "project.export_no_destination_title": "No destination",
    "project.export_no_destination": "Choose a destination folder first.",
    "project.export_done_title": "Export complete",
    "project.export_done": "{copied} file(s) copied, {skipped} already present (skipped).",
    "project.extensions": "RAW extensions",
    "project.watch_mode": "Watch mode",
    "project.watch_mode_auto": "Automatic",
    "project.watch_mode_native": "Native (watchdog)",
    "project.watch_mode_polling": "Polling",
    "project.stabilization_delay": "Stabilization delay",
    "project.stabilization_timeout": "Stabilization timeout",
    "project.verify_checksum": "Verify SHA-256 on cross-volume ingestion",
    "project.extra_ignored_suffixes": "Additional ignored file suffixes",
    "project.extra_ignored_suffixes_tooltip": (
        "Added on top of the built-in ignore list (.tmp, .part, .crdownload,"
        " hidden files) — never replaces it. Use only for a junk-file pattern"
        " your camera or card software actually produces: a suffix that"
        " matches a real capture would hide it from the watched folder."
    ),
    "project.csv_search_placeholder": "Search by name (Ctrl+F)",
    "project.csv_filter_all": "All statuses",
    "project.csv_filter_todo": "Todo",
    "project.csv_filter_done": "Done",
    "project.csv_set_cursor_here": "Set cursor here",
    "project.csv_redo_image": "Redo this image…",
    "project.redo_image_title": "Redo this image",
    "project.redo_unavailable_while_capturing": (
        "Can't redo an image while capture is running. Stop or pause capture first."
    ),
    "project.log_filter_all_types": "All types",
    "project.log_filter_all_levels": "All levels",
    "project.open_logs_folder": "Open LOGS folder",
    # --- Error catalog (normative wording) ---
    "error.E-01_warning": "Low disk space: {free_gb:.1f} GB free.",
    "error.E-01_critical": (
        "Insufficient disk space ({free_gb:.1f} GB). "
        "Processing suspended: free up space, it resumes by itself."
    ),
    "error.E-02": "The campaign folder is unreachable. Check the storage, then resume.",
    "error.E-03": (
        "File {path} never stabilized (interrupted copy?). It will be retried on its next change."
    ),
    "error.E-04": "Integrity check failed for {name}. Copy restarted.",
    "error.E-07": "The watched folder is unreachable. Capture suspended.",
    "error.E-08": (
        "Could not remove {name} from the watched folder. "
        "It was marked as processed and will be skipped."
    ),
    "error.E-09": (
        "An unexpected internal error interrupted automatic capture processing. "
        "Nothing captured so far was lost, but new negatives may no longer be "
        "picked up automatically — save your work and restart the application."
    ),
    "error.E-10": "Invalid campaign file: {field} — {detail}.",
    "capture.recovery_incomplete": (
        "Recovery incomplete, RAW files are safe. Check the last image, then "
        "Project > Statistics > Completeness check."
    ),
    "error.E-11": "The CSV cannot be imported: {count} problem(s).",
    "error.E-12": (
        "No name left in the inventory. Type one for this image, or add rows to the"
        " CSV and finish the campaign."
    ),
    "error.E-13": "The inventory was modified by another program.",
    "error.E-14": "This campaign is already open (host {host}, PID {pid}).",
    "project.name_column_fallback": (
        'Names read from column "{column}". If "{column}" is a name, not a title, '
        "it is missing from the list: check before capturing."
    ),
    "project.csv_reload_failed": (
        "inventory.csv not reloaded, previous list kept: {problem}\n"
        "Fix the file, then Project > CSV > Reload."
    ),
    "project.csv_export_failed": (
        "CSV not exported: {problem}\nFix this, then Project > CSV > Export to… again."
    ),
    "project.export_failed": (
        "Copy stopped: {problem}\nCampaign files are untouched. Check the destination, "
        "remove a partly copied file, then Export now."
    ),
    "project.reset_refused_csv_changed": (
        "Reset not done: inventory.csv was changed outside the app.\n"
        "Project > CSV > Reload, then reset again."
    ),
    "project.unwritten_not_saved": (
        "inventory.csv not updated: no copy could be made in BACKUP/.\n"
        "Free space or check the folder, then Project > CSV > Reload."
    ),
    "project.unwritten_no_image": (
        "Status not written, no image in RAW/: {names}. Check these rows in inventory.csv."
    ),
    "project.unwritten_missing": (
        "Captured but no longer in inventory.csv: {names}. Not added; image files untouched."
    ),
    "project.csv_file_missing": "the file is no longer in the campaign folder",
    "project.foreign_lock": (
        "This campaign was open on {host}. Check that it is closed there before capturing."
    ),
    "error.E-15": "The processing queue is growing ({queue_size} pending).",
    "error.E-16": "The inventory file (inventory.csv) is missing from this campaign folder.",
    "error.E-16_backup_hint": (
        " A backup exists (inventory.csv.bak), but it reflects an earlier state, "
        "before any progress was recorded — check it before restoring it."
    ),
    "error.E-17": "Camera not detected. Check the USB cable and that it is powered on.",
    "error.E-18": (
        "The camera's USB connection is in use by another program "
        "(on Linux Mint, check whether gvfs is holding it) — close it and try again."
    ),
    "error.E-19": (
        "The camera looks like a USB drive rather than a camera — "
        "switch its USB mode to PTP/MTP in its Setup menu."
    ),
    "error.E-20": "The remote trigger failed. Check the camera and try again.",
    "error.E-21": "Live view could not be started. Turn the camera off and on, then try again.",
    "error.E-21_stopped": (
        "Live view stopped: the camera sends no readable image. "
        "Press L to restart it, or turn the camera off and on."
    ),
    "error.E-21_fault": (
        "Camera control error, retrying. Photos stay on the card. "
        "If it lasts: Capture ▸ Release camera from file manager."
    ),
    "error.E-22": (
        "The camera reported a capture, but no file arrived (memory card full or missing?)."
    ),
    "error.A-16": (
        "Camera not set to RAW only: its JPEG stays on the card, not in the campaign. "
        "Set image quality to RAW in the camera menu."
    ),
    "error.A-03": (
        "EXIF/IPTC metadata could not be written to the {kind} export of {name}. "
        "The image itself is exported. See the event log (METADATA/missing) for the "
        "cause, then re-export this image."
    ),
    "error.E-27": (
        "{file} is waiting for an idno. Nothing was lost. "
        "Scan the label or press F2 and type the idno."
    ),
    "error.E-28": (
        "Cannot build a name for idno {idno}: {reason}. Edit the idno or the naming settings."
    ),
    "error.E-29": (
        "Restarting {idno} at 001 was interrupted: {n} of {m} images were moved to BACKUP. "
        "Nothing was lost. Repeat the restart to finish."
    ),
    "error.E-30": (
        "Cannot restart {idno} now: {reason}. "
        "Finalize the current image or wait for the exports, then try again."
    ),
    "error.A-10": "Idno {idno} already has {n} image(s). New images continue at {next}.",
    "error.A-11": (
        "Idno {idno} gives the same name as {other}. Check the character transformations."
    ),
    "error.A-12": "Idno {idno} does not match the expected pattern {pattern}.",
    "error.A-15": (
        "No obverse + reverse view for {idno}: the two faces have different frame sizes."
    ),
    "error.E-32": ("Disk trouble in {folder} ({error}). Retried by itself, or do it again."),
    "error.E-33": (
        "book.json comes from a newer ScanAssistant: update to photograph this campaign. "
        "Nothing was changed."
    ),
    "error.E-34": ("Unfinished copy kept: RAW/{name}. Its original is gone: check that photo."),
    "error.E-31": (
        "The obverse + reverse view of {idno} could not be written: {reason}. "
        "The two faces are safe."
    ),
    # --- naming by idno ---
    "naming.template": "Name formula",
    "naming.template_tooltip": (
        "Must contain {{idno}} and exactly one counter made of # signs, for example {{idno}}-###."
    ),
    "naming.counter_start": "First number",
    "naming.transforms": "Character replacements",
    "naming.transform_old": "Replace",
    "naming.transform_new": "By",
    "naming.transform_add": "Add a replacement",
    "naming.transform_remove": "Remove the selected replacement",
    "naming.advanced_kept": "{count} advanced replacement rule(s) are kept as they are.",
    "naming.idno_pattern": "Expected idno pattern",
    "naming.idno_pattern_tooltip": (
        "Optional regular expression the whole idno should match. "
        "A mismatch only shows a warning, the idno is accepted."
    ),
    "naming.chart_template": "Colour chart name",
    "naming.chart_template_tooltip": (
        "Must contain {{idno}} and no counter, for example {{idno}}-000. "
        "It must never look like a numbered image."
    ),
    "naming.example_idno": "Example idno",
    "naming.preview": "Example: {name} (colour chart: {chart})",
    "naming.preview_problem": "Example: no name can be built ({problem}).",
    "naming.restart_menu": "Restart numbering of the current idno",
    "naming.source": "Names come from",
    "naming.source_csv": "CSV list",
    "naming.source_idno": "Idno labels",
    "naming.idno_help": (
        "Each series is named after the idno read on its label, for example "
        "2024_5_4-001, 2024_5_4-002. No CSV file is needed."
    ),
    "naming.book_help": "Pages, inserts and views are numbered after the call number. No CSV file.",
    "naming.book_digits": "Page number digits",
    "naming.book_idno_pattern": "Expected call number pattern",
    "naming.book_idno_pattern_tooltip": (
        "Optional regular expression the whole call number should match. Otherwise: warning only, "
        "call number accepted."
    ),
    "naming.book_example_idno": "Example call number",
    "naming.book_preview": "Page 45: {page}; its insert: {insert}",
    "capture.idno_placeholder": "Scan the label or press {shortcut} to type",
    "capture.idno_tooltip": "Idno of the object photographed next (press {shortcut} to type it)",
    "capture.idno_next_name": "Next name: {name}",
    "capture.idno_next_waiting": "Next name: (waiting for an idno)",
    "capture.idno_next_problem": "Next name: cannot be built ({problem})",
    "capture.idno_confirmed": "Idno confirmed",
    "capture.chart_button": "Chart",
    "capture.chart_tooltip": "The next photo is a colour chart, named without a number",
    "capture.chart_armed": "Next photo: colour chart",
    "capture.series_restart_button": "Restart at 001",
    "capture.series_restart_question": (
        "Restart {idno} at 001? {count} image(s) with all their files go to BACKUP."
    ),
    "capture.series_restart_confirm": "Confirm restart",
    "capture.series_restart_cancel": "Cancel",
    "capture.series_restart_expired": "The restart of {idno} was not confirmed. Nothing was moved.",
    "capture.series_restart_cancelled": "Restart cancelled. Nothing was moved.",
    "capture.series_restart_done": (
        "{idno} restarted: {count} image(s), {files} file(s) moved to BACKUP."
    ),
    "capture.idno_internal_error": "Idno entry failed unexpectedly, see LOGS/debug.log.",
    "menu.capture_mark_chart": "Mark the next photo as a colour chart",
    "preferences.shortcut_focus_idno": "Idno field",
    "preferences.shortcut_mark_chart": "Next photo is a colour chart",
    "project.tab_images": "Images",
    "project.naming_group": "Names from idno labels",
    "project.naming_locked": "Naming settings are locked while a capture is running.",
    "project.naming_group_book": "Names from the call number",
    "project.naming_fixed_book": "Photos taken: digits and replacements are locked.",
    "project.naming_invalid": "These naming settings were not applied: {problem}",
    "project.book_none": "No photo yet.",
    "project.book_cote_ok": "{cote}: {photos} photo(s), nothing missing",
    "project.book_cote_check": "{cote}: {photos} photo(s), to check",
    "project.book_last": "Last page: right {right}, left {left}",
    "project.book_empty": "Pages without a photo: {pages}",
    "project.book_left_after": "Left pages: nothing after {page}",
    "project.book_left_none": "Left pages: no photo",
    "project.book_right_after": "Right pages: nothing after {page}",
    "project.book_right_none": "Right pages: no photo",
    "project.book_later": "Later: {items}",
    "project.book_page": "page {page}",
    "project.book_piece": "insert {piece} of page {page}",
    "project.book_redo": "To shoot again: {names}",
    "project.book_waiting": "Asked for, never received: {names}",
    "project.book_alerts": "Alerts: {items}",
    "project.book_no_reason": "no reason given",
    "project.book_more": "and {count} more",
    "project.book_missing": "Photos listed but no longer in RAW/: {names}",
    "project.book_ignored": "Files of RAW/ in no book: {names}",
    "project.book_lost": "{count} note(s) could not be read.",
    "project.book_rebuilt": "Book file missing or damaged: read from the photos, notes unknown.",
    "project.book_backup": "Book file read from its backup copy.",
    "project.book_newer": "Book file written by a newer version: update the software.",
    "project.book_unreadable": "Summary unreadable, see LOGS/debug.log. Capture still works.",
    "project.column_cote": "Call number",
    "project.book_search_placeholder": "Find a call number or a name (Ctrl+F)",
    "project.reset_campaign_confirm_book": (
        "All photos are moved into a dated folder under BACKUP/, never deleted. The books "
        "start again from nothing. Settings are kept. This cannot be undone in the app."
    ),
    "project.idno_table_hint": (
        "One row per image taken. Names are built from the idno, there is no list to follow."
    ),
    "error.generic": "Internal error — see LOGS/debug.log.",
    "menu.project_copy": "Export results…",
    "copy.title": "Export results",
    "copy.campaign": "Campaign: {name}",
    "copy.destination": "Destination (disk or folder)",
    "copy.browse": "Browse…",
    "copy.section_results": "Results",
    "copy.section_backup": "Backup",
    "copy.group.jpeg": "JPEG (master and positive)",
    "copy.group.tiff": "TIFF",
    "copy.group.assembly": "Assemblies",
    "copy.group.logs": "Logs and campaign files",
    "copy.group.raw": "RAW",
    "copy.group.rejected": "Rejected",
    "copy.group.backup": "Backups",
    "copy.group_size": "{label}  ({count} files, {size})",
    "copy.target": "Export to: {path}",
    "copy.space": "To write: {needed}. Free on destination: {free}.",
    "copy.start": "Export and verify",
    "copy.cancel": "Cancel",
    "copy.choose_destination": "Choose a destination.",
    "copy.not_allowed": (
        "{count} file names cannot be written to this disk and will be left out, e.g. {first}"
    ),
    "copy.unreadable": "{count} items cannot be read and will be left out, e.g. {first}",
    "copy.preparing": "Listing files…",
    "copy.progress": "{done} of {total} files, {bytes_done} of {bytes_total}",
    "copy.speed": "{rate}/s, {eta} left",
    "copy.speed_pending": "Estimating time left…",
    "copy.cancelling": "Cancelling…",
    "copy.still_stopping": "The export is still stopping. Close again in a moment.",
    "copy.busy_open": "An export is running: wait for it, or cancel it, before opening a campaign.",
    "copy.failed": "Export stopped: {error}. Press Export and verify to resume.",
    "copy.summary": "{verified} of {total} files verified on the destination.",
    "copy.summary_report": "Report: {path}",
    "copy.summary_no_report": "Report not written: {error}",
    "copy.summary_no_raw": "RAW files not included.",
    "copy.summary_resume": "Press Export and verify to resume.",
    "copy.blocked_capture": "Stop the capture first (Esc).",
    "copy.quit_question": "An export is running. Stop it and quit? Running it again resumes it.",
    "capture.blocked_copy": (
        "An export is running: wait for it, or cancel it in Project > Export results…"
    ),
    "copy.refused.source_missing": "Not a campaign folder: {path}",
    "copy.refused.nothing_selected": "Tick at least one folder.",
    "copy.refused.dest_missing": "Destination not found: is the disk plugged in?",
    "copy.refused.dest_inside_source": "The destination cannot be inside the campaign.",
    "copy.refused.campaign_name": "This disk cannot hold a folder named {name}.",
    "copy.refused.dest_not_writable": "Cannot write to the destination: {error}",
    "copy.refused.no_space": "Not enough space: {needed} to write, {free} free.",
    "copy.status.complete": "Export complete",
    "copy.status.source_empty": "Export done, but some campaign files are empty",
    "copy.status.incomplete": "EXPORT INCOMPLETE",
    "copy.status.cancelled": "Export cancelled",
    "copy.reason.forbidden_character": "name has a forbidden character",
    "copy.reason.trailing_dot_or_space": "name ends with a dot or a space",
    "copy.reason.reserved_name": "name reserved by Windows",
    "copy.reason.name_too_long": "name too long",
    "copy.reason.same_name_other_case": "same name as another file, upper/lower case apart",
    "copy.reason.read_error": "cannot read the original",
    "copy.reason.write_error": "cannot write the copy",
    "copy.reason.copy_empty": "copy was empty",
    "copy.reason.size_differs": "copy had a different size",
    "copy.reason.content_differs": "copy had different content",
    "copy.reason.destination_lost": "destination disconnected",
    "copy.reason.broken_link": "broken link",
    "copy.reason.linked_folder": "link to a folder, not followed",
    "copy.reason.not_a_file": "not a regular file",
    "copy.reason.missing_at_end": "copy missing or changed at the final check",
    "copy.reason.error": "unexpected error",
    "copy.report.title": "ScanAssistant export report",
    "copy.report.result": "Result: {result}",
    "copy.report.source": "Source: {path}",
    "copy.report.dest": "Destination: {path}",
    "copy.report.folders": "Selection: {folders}",
    "copy.report.time": "Started: {started}, duration {duration}",
    "copy.report.selected": "Files selected: {count} ({size})",
    "copy.report.copied": "  copied and verified: {count}",
    "copy.report.identical": "  already there and identical: {count}",
    "copy.report.failed": "  not copied: {count}",
    "copy.report.source_empty_count": "  of which source file is empty: {count}",
    "copy.report.not_processed": "  not processed (cancelled): {count}",
    "copy.report.per_folder": "Verified files per folder:",
    "copy.report.root_files": "campaign files",
    "copy.report.destination_lost": "The destination was disconnected during the export.",
    "copy.report.failed_title": "Not copied ({count}):",
    "copy.report.source_empty_title": (
        "Source file is empty ({count}): the copy is faithful, the original holds nothing:"
    ),
    "copy.report.replaced_title": "Wrong copies already on the destination, replaced ({count}):",
    "copy.report.retried_title": "Refused at the first attempt, copied again ({count}):",
    "cli.copy_help": "Copy a campaign to a disk and verify every file",
    "cli.copy_dest_help": "Existing destination folder; the campaign folder is created inside",
    "cli.copy_only_help": "Comma-separated groups among {groups}. Default: {default}",
    "cli.copy_unknown_group": "Unknown group: {name}",
    "cli.copy_refused": "Copy refused: {reason}",
    "cli.copy_in_use": "Campaign open in ScanAssistant (process {pid}): close it first.",
    "cli.copy_progress": "{done}/{total} files, {bytes_done} of {bytes_total}, {speed}",
    # --- language, units, key names ---
    "preferences.language": "Language",
    "preferences.language_fr": "Français",
    "preferences.language_en": "English",
    "preferences.language_restart_note": "Applied at next start.",
    "csv.status_todo": "todo",
    "csv.status_done": "done",
    "kind.tiff": "tiff",
    "kind.jpeg_master": "jpeg_master",
    "kind.jpeg_positive": "jpeg_positive",
    "kind.assembly": "assembly",
    "units.percent_suffix": " %",
    "units.gb_suffix": " GB",
    "unit.GB": "GB",
    "unit.MB": "MB",
    "unit.kB": "kB",
    "unit.B": "B",
    "key.Return": "Return",
    "key.Enter": "Enter",
    "key.Esc": "Esc",
    "key.Escape": "Escape",
    "key.Space": "Space",
    "key.Shift": "Shift",
    "key.Left": "Left",
    "key.Right": "Right",
    "key.Up": "Up",
    "key.Down": "Down",
    "key.PgUp": "PgUp",
    "key.PgDown": "PgDown",
    "key.Del": "Del",
    "key.Backspace": "Backspace",
    "shortcuts_window.keys_arrows": "Arrows",
    "shortcuts_window.keys_shift_arrows": "Shift+Arrows",
    "shortcuts_window.keys_resize": "+  -",
    "shortcuts_window.keys_resize_fast": "Shift++  Shift+-",
    "shortcuts_window.keys_turn": "Ctrl+Arrows",
    "shortcuts_window.keys_drag": "Mouse drag",
    "update.more_files": "  … and {count} more",
    # --- Recovery summary ---
    "msg.recovery.finalized": "1 image to finalize: {name}",
    "msg.recovery.regenerate": "{count} export(s) to regenerate",
    "msg.recovery.duplicates": "{count} duplicate source file(s) marked as processed",
    "msg.recovery.temp_files": "{count} orphaned temp file(s) removed",
    "msg.recovery.nothing": "Nothing to recover.",
    # --- CSV import ---
    "msg.csv.no_header": "the CSV file has no header row",
    "msg.csv.empty": "the CSV file is empty",
    "msg.csv.extension": "line {line}: name must not include a file extension: {name!r}",
    "msg.csv.too_long": "line {line}: name exceeds {max} characters: {name!r}",
    "msg.csv.invalid_characters": "line {line}: invalid characters in name: {name!r}",
    "msg.csv.duplicate": "line {line}: duplicate name {name!r} (first seen at line {first})",
    "msg.csv.managed_column": "the column {column!r} is reserved, it cannot hold the names",
    "msg.csv.no_name_column": "no column matches {requested!r} or the known aliases {aliases}",
    # --- Names (CSV list and typed names) ---
    "msg.name.unknown": "Unknown inventory name: {name!r}",
    "msg.name.not_todo": "Cannot set cursor on a non-todo row: {name!r}",
    "msg.name.exists": "Name already exists in the inventory: {name!r}",
    "msg.name.extension": "Name must not include a file extension: {name!r}",
    "msg.name.empty": "Name must not be empty",
    "msg.name.too_long": "Name exceeds {max} characters: {name!r}",
    "msg.name.invalid_characters": "Invalid characters in name: {name!r}",
    "msg.session.not_a_row": "{name!r} is not a row in this inventory",
    "msg.session.not_done": "{name!r} is not done — nothing to redo",
    "msg.session.same_name": "new name is identical to the current name",
    "msg.session.name_in_use": "Name already in use: {name!r}",
    "msg.session.not_in_history": "{name!r} is not in this session's history",
    "msg.session.raw_missing": "RAW file for {name!r} is missing",
    "msg.reset.no_idno": "no idno is set",
    "msg.reset.no_image": "this idno has no image yet",
    "msg.reset.under_review": "an image of this series is under review",
    "msg.reset.file_waiting": "a file is waiting for this idno",
    "msg.reset.exports_pending": "exports of this series are not finished",
    # --- Coin centering ---
    "msg.coin.image_too_small": "image too small",
    "msg.coin.no_object": "no object",
    "msg.coin.over_budget": "over budget",
    "msg.coin.no_detection": "no detection",
    "msg.coin.low_single": "low single",
    "msg.coin.low_contrast": "low contrast",
    "msg.coin.low_solidity": "low solidity",
    "msg.coin.low_size": "low size",
    "msg.coin.low_border": "low border",
    # --- Naming formulas ---
    "msg.naming.at_position": "{reason} (position {position} of {template!r})",
    "msg.naming.invalid_name": "Invalid name {name!r}: {reasons}",
    "msg.naming.problem_with_code": "{message} ({code})",
    "msg.naming.invalid_reasons": "{reasons}",
    "msg.naming.idno_control_characters": "the idno contains control characters",
    "msg.naming.idno_too_long": "the idno is longer than {max} characters",
    "msg.internal_error": "internal error, see LOGS/debug.log",
    "capture.highlights_channel": "{channel} {share} %",
    "msg.naming.counter_start_negative": "Counter start must not be negative",
    "msg.naming.counter_step_zero": "Counter step must not be zero",
    "msg.naming.counter_settings": (
        "{count} counter settings for {counters} counters in the template"
    ),
    "msg.naming.counter_below_zero": "Counter went below zero",
    "msg.naming.invalid_reference": "Invalid field reference {ref!r}",
    "msg.naming.date_letter": "Unknown date letter {char!r} (use Y y m d H M S)",
    "msg.naming.unknown_format": "Unknown format {format!r} (use ###, upper or lower)",
    "msg.naming.empty_field_name": "Empty field name",
    "msg.naming.invalid_field_name": "Invalid field name {name!r}",
    "msg.naming.invalid_field_name_access": (
        "Invalid field name {name!r}: attribute access, indexing and conversions are not allowed"
    ),
    "msg.naming.col_needs_name": "{{col:...}} needs a column name",
    "msg.naming.empty_format": "Empty format after ':'",
    "msg.naming.dangling_backslash": "Dangling backslash",
    "msg.naming.unknown_escape": "Unknown escape \\{char} (use \\{{ \\}} \\# or \\\\)",
    "msg.naming.unmatched_brace": "Unmatched '}}' (write \\}} or }}}} for a literal brace)",
    "msg.naming.unclosed_brace": "Unclosed '{{'",
    "msg.naming.nested_brace": "Nested '{{' (write \\{{ for a literal brace)",
    "msg.naming.no_date": "No date available: the context carries no reference time",
    "msg.naming.unknown_column": "Unknown CSV column {column!r} (available: {available})",
    "msg.naming.missing_field": "No value for field {name!r} (available: {available})",
    "msg.naming.empty_field": "Field {label!r} is empty",
    "msg.naming.not_a_number": "Format {format!r} needs a number, got {value!r}",
    "msg.naming.no_free_number": "No free number within {ceiling} tries for {base!r}",
    "msg.naming.transform_empty": "Transform source must not be empty",
    "msg.naming.transform_scope": "Unknown transform scope {scope!r}",
    "msg.naming.pattern_too_long": "Pattern longer than {max} characters",
    "msg.naming.invalid_regex": "Invalid regular expression: {error}",
    "msg.naming.invalid_replacement": "Invalid replacement: {error}",
    "msg.naming.forbidden_characters": "Forbidden characters: {characters}",
    "msg.naming.reserved_name": "Reserved name under Windows: {name}",
    "msg.naming.trailing_dot_or_space": "Name must not end with . or space",
    "msg.naming.too_many_bytes": "Name is {size} bytes in UTF-8 (maximum {max})",
    "msg.naming.duplicate": "Name already used (case-insensitive): {name}",
    # --- Settings values (campaign.json, state.json, config.json) ---
    "msg.value.unsupported_schema": "unsupported schema version {version}",
    "msg.value.folder_name": "not a valid folder name: {name!r}",
    "msg.value.one_of": "must be one of {choices}",
    "msg.value.one_of_got": "must be one of {choices}: {value!r}",
    "msg.value.within": "must be within [{low}, {high}]",
    "msg.value.zero_or_within": "must be 0 or within [{low}, {high}]",
    "msg.value.at_least": "must be at least {low}",
    "msg.value.false_when_mode": "must be false when mode is {mode!r}",
    "msg.value.true_when_mode": "must be true when mode is {mode!r}",
    "msg.value.value_when_mode": "must be {value!r} when mode is {mode!r}",
    "msg.value.simple_no_exports": "every export kind must be disabled when mode is 'simple'",
    "msg.book.idno_required": "a book campaign is named from the call number: {value!r}",
    "msg.book.no_exports": "every export kind must be disabled when mode is 'book'",
    "msg.campaign.exists": "A campaign already exists in {folder}. Choose another name.",
    "msg.book.cote_resumed": "Call number already started as “{cote}”: same book.",
    "msg.book.cote_near": "Close to “{other}”, already started.",
    "msg.book.cote_close": "“{cote}” looks like “{other}”: safe, their photo names differ.",
    "msg.book.cote_same_name": (
        "Call number refused: same file name as “{other}”. Type a different one."
    ),
    "msg.book.renaming": "Renaming unfinished: keep the call number for now.",
    "msg.book.cote_mixed": (
        "Call number refused: its names would mix with “{other}”. Add “bis”, for example."
    ),
    "msg.book.cote_unusable": "Call number refused: add letters or digits.",
    "msg.book.cote_too_long": "Call number refused: shorten it to {max} characters or fewer.",
    "msg.book.cote_invisible": "Call number refused: invisible character. Type it again.",
    "msg.value.master_exports": (
        "the TIFF and JPEG master exports must be enabled when mode is 'master'"
    ),
    "msg.value.not_empty": "must not be empty",
    "msg.value.suffixes_not_empty": "suffixes must not be empty",
    "msg.value.extension_dot": "extension must start with '.': {extension!r}",
    "msg.value.suffix_is_raw": "{suffix!r} matches a RAW extension — would hide captured files",
    "msg.value.thresholds_order": (
        "reliable_threshold must be > review_threshold, both within [0, 1]"
    ),
    "msg.value.dimensions": "each dimension must be within [512, 20000]",
    "msg.value.path_separators": "must not contain path separators or control characters",
    "msg.value.four_multipliers": "must have exactly 4 multipliers [R, G1, B, G2]",
    "msg.value.multiplier_range": "each multiplier must be within [0.1, 10]",
    "msg.value.needs_idno": "needs names built from an idno (naming.source 'idno')",
    "msg.value.series_name": (
        "gives {name!r} for idno {idno!r}, a name the series counter can produce"
    ),
    "msg.value.chart_name": (
        "gives {name!r} for idno {idno!r}, the name of the chart image "
        "(set naming.chart_template to another name)"
    ),
    "msg.value.managed_column": "must not be one of the managed columns: {columns}",
    "msg.value.type": "must be of type {kind}",
    "msg.value.type_got": "must be of type {kind}: {value!r}",
    "msg.value.regex_too_long": "must not be longer than {max} characters",
    "msg.value.only_idno_field": "only the {{idno}} field is allowed, found: {fields}",
    "msg.value.contains_idno": "must contain {{idno}}",
    "msg.value.one_counter": "must contain exactly one counter (#)",
    "msg.value.no_counter": "must contain no counter (#)",
    "msg.value.list": "must be a list",
    "msg.value.object": "must be an object",
    "msg.value.string_list": "must be a list of strings",
    "msg.value.map_objects": "must map file names to objects",
    "msg.value.invalid_json": "not valid JSON: {error}",
    "msg.value.top_level": "top level must be a JSON object",
    "msg.value.missing_field": "missing required field: {error}",
    "msg.value.malformed_section": "malformed section: {error}",
    "msg.value.newer_version": (
        "written by a newer version of ScanAssistant (schema {found}, "
        "this version reads up to {supported}); update the application"
    ),
    "msg.config.rule": "{key} {rule}",
    "msg.config.disk_order": "thresholds.disk_critical_gb must be < thresholds.disk_warn_gb",
}
