"""French catalog, the default screen language. Same keys and parameters as `en.py`.

The non-breaking spaces of French typography are added once, below: the strings
are written with ordinary spaces.
"""

from __future__ import annotations

import re

_STRINGS: dict[str, str] = {
    "cli.description": "ScanAssistant : assistant de numérisation de négatifs photographiques",
    "cli.version_help": "Affiche la version et quitte",
    "cli.debug_help": "Journal technique détaillé (LOGS/debug.log)",
    "app.version_line": "ScanAssistant {version}",
    "cli.create_campaign_help": "Crée une campagne depuis un inventaire CSV (sans interface)",
    "cli.capture_help": "Prise de vue sans interface sur un dossier surveillé",
    "cli.create_campaign_done": "Campagne créée : {root}",
    "cli.create_campaign_failed": "Campagne non créée : {error}",
    "cli.no_header_help": "Le CSV n'a pas de ligne de titres : la première ligne est un nom",
    "cli.create_campaign_no_header_hint": (
        "La première ligne du CSV est un nom ? Ajouter --no-header"
    ),
    "cli.create_campaign_title_taken": (
        "Attention : première ligne du CSV « {column} » lue comme titre de colonne, "
        "pas comme nom. Si c'est un nom, recréer dans un nouveau --root avec --no-header"
    ),
    "cli.capture_missing_watched_folder": (
        "Aucun dossier surveillé : ajoutez --watched-folder ou réglez-le dans campaign.json"
    ),
    "cli.recenter_help": (
        "Recentre chaque cadre carré d'une campagne master sur sa pièce, puis refait les exports"
    ),
    "cli.recenter_margin_help": (
        "Marge autour de la pièce, en %% de son diamètre (par défaut : celle de la campagne)"
    ),
    "cli.recenter_force_help": "Refait aussi les cadres qui ne bougent pas",
    "cli.recenter_include_corrected_help": (
        "Recentre aussi les cadres corrigés dans Vérifier les cadres"
    ),
    "cli.recenter_listed": "  {status} : {name} {reason}",
    "cli.recenter_refused": "Recentrage refusé : {reason}",
    "cli.recenter_summary": (
        "{changed} images recentrées sur {total} ({unchanged} déjà justes, {kept} pièce "
        "introuvable, {corrected} corrigées à la main conservées, {failed} en échec), "
        "{assemblies} vues refaites, {seconds} s."
    ),
    "capture.status_coin_not_found": "Pièce introuvable ({reason}) : cadre précédent gardé",
    "cli.capture_open_failed": "Campagne non ouverte : {error}",
    "cli.capture_idle": "Prise de vue terminée : plus de nom à attribuer, rien en attente.",
    "cli.capture_interrupted": "Prise de vue interrompue : validation de l'image en cours...",
    "cli.capture_recovery_report": "Reprise après interruption :",
    # --- CSV viewer ---
    "csv.column_line": "#",
    "csv.column_name": "Nom",
    "csv.column_status": "État",
    "csv.column_source_file": "Fichier source",
    # --- Log tab ---
    "log.column_ts": "Heure",
    "log.column_level": "Niveau",
    "log.column_type": "Type",
    "log.column_action": "Action",
    "log.column_image": "Image",
    "log.column_details": "Détails",
    "log.column_result": "Résultat",
    # --- Home screen ---
    "home.title": "ScanAssistant",
    "home.new_campaign": "Nouvelle campagne",
    "home.open_campaign": "Ouvrir une campagne",
    "home.recent_projects": "Campagnes récentes",
    "home.recent_empty": "Aucune campagne récente.",
    "home.recent_entry": "{path}  -  ouverte le {date}",
    "home.recent_unavailable": "{path}  -  introuvable",
    "home.recent_unknown_date": "date inconnue",
    "home.open_failed_title": "Campagne non ouverte",
    # --- Menus ---
    "menu.file": "Fichier",
    "menu.file_new": "Nouvelle campagne",
    "menu.file_open": "Ouvrir…",
    "menu.file_recent": "Campagnes récentes",
    "menu.file_preferences": "Préférences…",
    "menu.file_quit": "Quitter",
    "menu.project": "Campagne",
    "menu.project_settings": "Réglages de la campagne…",
    "menu.project_csv": "CSV",
    "menu.project_csv_view": "Afficher",
    "menu.project_csv_reload": "Recharger",
    "menu.project_csv_export": "Exporter vers…",
    "menu.project_statistics": "Statistiques…",
    "menu.project_check_frames": "Vérifier les cadres…",
    "menu.project_positive_review": "Réglage des positifs…",
    "statistics.title": "Statistiques",
    "statistics.total": "Total : {count}",
    "statistics.done": "Faites : {count}",
    "statistics.remaining": "Restantes : {count}",
    "statistics.rejected": "Rejetées : {count}",
    "statistics.errors": "Erreurs : {count}",
    "statistics.explanation": (
        "Vérifier les fichiers : compare chaque image faite aux fichiers présents sur le disque "
        "(TIFF, JPEG master, JPEG positif). Régénérer la sélection refait les exports cochés, en "
        "arrière-plan : quelques secondes à plus d'une minute par image."
    ),
    "statistics.completeness_check": "Vérifier les fichiers",
    "statistics.regenerate_selection": "Régénérer la sélection",
    "statistics.column_name": "Nom",
    "statistics.column_missing": "Manquant",
    "statistics.raw_missing": "Fichier RAW manquant",
    "statistics.no_gaps": "Rien ne manque : toutes les images faites ont leurs fichiers.",
    "statistics.unavailable": "Statistiques indisponibles : aucune campagne ouverte.",
    "statistics.regenerating": "Régénération : {remaining} sur {total} restantes, patientez.",
    "statistics.recenter_margin": "Marge autour de la pièce (%)",
    "statistics.recenter_button": "Recentrer tous les cadres",
    "statistics.recenter_cancel": "Annuler",
    "statistics.recenter_include_corrected": "Aussi les cadres corrigés à la main",
    "statistics.recenter_running": "Recentrage {done} sur {total} : {name}",
    "statistics.recenter_done": (
        "{changed} images recentrées sur {total}, {assemblies} vues refaites ({seconds} s). "
        "Pièce introuvable : {kept}. Corrigées à la main, gardées : {corrected}. "
        "En échec : {failed}{names}."
    ),
    "statistics.recenter_cancelled": (
        "Recentrage annulé après {done} sur {total}. Les images faites gardent leur nouveau cadre."
    ),
    "recenter.refused.not_master": "Recentrage réservé aux campagnes master.",
    "recenter.refused.capture_active": "Mettez la prise de vue en pause et validez l'image.",
    "recenter.refused.exports_pending": "Attendez la fin des exports en cours.",
    "recenter.refused.other": "Recentrage impossible pour l'instant ({reason}).",
    "statistics.recenter_failed_list": " ({names}, voir le journal)",
    "statistics.recenter_more": " et {count} autres",
    "capture.status_frame_failed": "Cadre non appliqué ({error}) : ajustez-le à la main",
    "capture.blocked_recentering": (
        "Recentrage en cours : attendez la fin, ou annulez-le dans Statistiques."
    ),
    "cli.recenter_view_failed": "vue en échec",
    "check_frames.title": "Vérifier les cadres",
    "check_frames.filter_to_check": "À vérifier ({count})",
    "check_frames.filter_all": "Toutes ({count})",
    "check_frames.hint": "Entrée ou double-clic : ouvrir. Échap : retour à la campagne.",
    "check_frames.reading": "Lecture des images : {done} sur {total}.",
    "check_frames.nothing_to_check": "Rien à vérifier.",
    "check_frames.empty": "Aucune image terminée.",
    "check_frames.regenerating": "Mise à jour des fichiers : {count} image(s).",
    "check_frames.regenerate_failed": (
        "Fichiers non refaits : {names}. Ouvrez l'image puis quittez-la pour réessayer."
    ),
    "check_frames.doubt.not_found": "pièce introuvable",
    "check_frames.doubt.low_confidence": "pièce incertaine",
    "check_frames.doubt.off_centre": "décentrée",
    "check_frames.doubt.coin_cut": "pièce coupée",
    "check_frames.doubt.sizes_differ": "faces de tailles différentes",
    "check_frames.doubt.interrupted": "fichiers à refaire",
    "check_frames.doubt.failed": "fichiers non refaits",
    "check_frames.doubt.no_frame": "aucun cadre enregistré",
    "check_frames.doubt.no_raw": "RAW manquant",
    "check_frames.corrected": "corrigé",
    "check_frames.pending": "fichiers en cours",
    "check_frames.position": "{name} ({index}/{total})",
    "check_frames.keys": "Flèches : déplacer (Maj : x10). +/- : taille, pour toutes les faces.",
    "check_frames.changed": "Modifié : les fichiers sont refaits quand vous quittez l'image.",
    "check_frames.loading": "Chargement de {name}…",
    "check_frames.unreadable": "Image illisible : {error}",
    "check_frames.not_editable": "Correction impossible : {reason}.",
    "check_frames.coin_not_found": "Pièce introuvable : déplacez le cadre à la main.",
    "check_frames.center_button": "Centrer sur la pièce ({shortcut})",
    "check_frames.previous_button": "Précédente (Page préc.)",
    "check_frames.next_button": "Suivante (Page suiv.)",
    "check_frames.confirm_button": "Cadre juste (O)",
    "check_frames.confirmed": "vérifié",
    "check_frames.confirm_failed": "Non enregistré : {error}",
    "check_frames.doubt.narrow_margin": "marge étroite",
    "check_frames.doubt.enlarged": "agrandi pour garder la pièce entière",
    "check_frames.undo_button": "Annuler (Ctrl+Z)",
    "check_frames.grid_button": "Retour à la grille (Échap)",
    "check_frames.busy": "Mise à jour des fichiers corrigés : attendez la fin.",
    "check_frames.refused.capture_active": "Validez d'abord l'image en cours de la prise de vue.",
    "check_frames.refused.exports_pending": "Attendez la fin des exports en cours.",
    "check_frames.refused.recentering": (
        "Recentrage en cours : attendez la fin, ou annulez-le dans Statistiques."
    ),
    "check_frames.refused.other": "Vérification des cadres impossible pour l'instant ({reason}).",
    "cli.recenter_margin_refused": "Marge refusée : {error}",
    "statistics.recenter_failed": "Recentrage en échec : {error}",
    "statistics.regeneration_complete": "Régénération terminée.",
    "statistics.regeneration_stopped_with_gaps_left": (
        "Régénération arrêtée : {remaining} sur {total} non produites. Vérifiez les RAW et "
        "l'historique de cadrage de ces lignes."
    ),
    "positive_review.title": "Réglage des positifs",
    "positive_review.back_hint": "Réglage des positifs - Échap : retour à la campagne",
    "positive_review.category_deferred": "À revoir",
    "positive_review.category_applied": "Appliqué automatiquement",
    "positive_review.category_manual": "Déjà confirmé à la main",
    "positive_review.nothing_to_review": "Rien à revoir.",
    "positive_review.reviewing": "{name} - {index}/{total}",
    "positive_review.master_unavailable": "Image master indisponible pour {name}.",
    "positive_review.unavailable": "Réglage des positifs indisponible : aucune campagne ouverte.",
    "positive_review.apply_to_selection": "Appliquer à la sélection (Ctrl+Entrée)",
    "positive_review.include_dmin": "Inclure Dmin",
    "positive_review.confirm_propagation_title": "Appliquer à la sélection",
    "positive_review.confirm_propagation_body": (
        "{count} image(s) seront régénérées avec les réglages de l'image en cours. Appliquer ?"
    ),
    "positive_review.propagation_done": "Appliqué à {count} image(s).",
    "positive_review.propagation_empty": "Sélectionnez d'abord au moins une autre image.",
    "positive_review.undo": "Annuler (Ctrl+Z)",
    "positive_review.loading": "Chargement de {name}…",
    "positive_review.rendering": "Mise à jour de l'aperçu de {name}…",
    "positive_review.regenerating": "Régénération de {name}…",
    "positive_review.rotating": "Rotation de {name}…",
    "positive_review.redetect_frame": "Redétecter le cadre",
    "positive_review.picking_dmin": "Cliquez une bordure non exposée du négatif…",
    "positive_review.picking_dmin_cancelled": "Choix de Dmin annulé",
    "positive_calibration.auto": "Auto",
    "positive_calibration.group_dmin": "Base du film (Dmin)",
    "positive_calibration.pick_dmin": "Prélever sur l'image",
    "positive_calibration.dmin_r": "Rouge",
    "positive_calibration.dmin_g": "Vert",
    "positive_calibration.dmin_b": "Bleu",
    "positive_calibration.group_exposure": "Exposition du scan",
    "positive_calibration.exposure_shift": "Décalage",
    "positive_calibration.group_film_model": "Modèle de film",
    "positive_calibration.film_model_caption": (
        "Non réglable pour l'instant : même courbe de réponse fixe pour toutes les images."
    ),
    "positive_calibration.group_paper": "Modèle de papier",
    "positive_calibration.contrast": "Contraste",
    "positive_calibration.advanced": "Avancé",
    "positive_calibration.paper_black": "Point noir",
    "positive_calibration.paper_soft_clip": "Adoucir les hautes lumières",
    "export_queue.title": "Traitements en cours",
    "export_queue.column_name": "Nom",
    "export_queue.column_kind": "Type",
    # --- Shutdown while exports are pending ---
    "busy.recentering": "Attendez la fin du recentrage.",
    "busy.frame_check": "Quittez d'abord Vérifier les cadres.",
    "busy.copy": "Attendez la fin de la copie de la campagne.",
    "busy.positive_review": "Quittez d'abord le réglage des positifs.",
    "shutdown.recentering": "Fermeture : le recentrage s'arrête après cette image…",
    "shutdown.title": "Fermeture",
    "shutdown.pending": "Fermeture : {count} export(s) en cours…",
    "shutdown.quit_without_waiting": "Quitter sans attendre",
    "shutdown.frames_pending": "Fermeture : fichiers de {count} image(s) corrigée(s) à refaire…",
    # --- Preferences dialog ---
    "preferences.title": "Préférences",
    "preferences.tab_general": "Général",
    "preferences.tab_processing": "Traitement",
    "preferences.tab_thresholds": "Seuils",
    "preferences.tab_updates": "Mises à jour",
    "preferences.tab_camera": "Appareil",
    "preferences.tab_shortcuts": "Raccourcis",
    "preferences.reopen_last": "Rouvrir la dernière campagne au démarrage",
    "preferences.exiftool": "Chemin d'exiftool",
    "preferences.exiftool_tooltip": (
        "Vide : recherche automatique. Sans exiftool, les exports sont écrits sans métadonnées."
    ),
    "preferences.test": "Tester",
    "preferences.drain_on_exit": "Attendre les exports en cours avant de fermer",
    "preferences.drain_on_exit_tooltip": (
        "Coché : la fermeture attend les conversions, avec « Quitter sans attendre ». Décoché : "
        "fermeture immédiate, les conversions reprennent à la prochaine ouverture."
    ),
    "preferences.max_name_length": "Longueur maximale d'un nom",
    "preferences.max_name_length_tooltip": (
        "Nom le plus long accepté à l'import d'un CSV. Les campagnes existantes restent lisibles."
    ),
    "preferences.positive_finalize_workers": "Calculs simultanés (positifs)",
    "preferences.positive_finalize_workers_tooltip": (
        "Calcul des positifs pendant la prise de vue ; sans effet sur les exports TIFF et JPEG."
    ),
    "preferences.disk_warn": "Alerte d'espace disque",
    "preferences.disk_warn_tooltip": (
        "Sous cet espace libre, une alerte s'affiche ; la prise de vue continue."
    ),
    "preferences.disk_critical": "Espace disque critique",
    "preferences.disk_critical_tooltip": (
        "Sous cet espace libre, le traitement est suspendu jusqu'à libération et reprise. "
        "Doit être inférieur au seuil d'alerte."
    ),
    "preferences.export_queue_warn": "Alerte de traitements en attente",
    "preferences.export_queue_warn_tooltip": (
        "Au-delà de ce nombre d'exports en attente, une alerte s'affiche."
    ),
    "preferences.updates_check_enabled": "Chercher les mises à jour au démarrage",
    "preferences.updates_check_enabled_tooltip": (
        "Seul accès réseau de l'application : un git fetch à l'ouverture. La recherche manuelle "
        "(Aide > Chercher les mises à jour…) reste toujours possible."
    ),
    "preferences.camera_enabled": "Activer l'appareil relié (déclenchement et live view)",
    "preferences.camera_enabled_tooltip": (
        "Nikon D750 en USB. Ajoute le déclenchement à distance et le live view à la prise de "
        "vue ; le RAW arrive toujours par le dossier surveillé."
    ),
    "preferences.camera_enabled_restart_note": "Pris en compte au prochain démarrage.",
    "preferences.camera_rotate_photos_180": "Tourner les photos de 180° comme le live view",
    "preferences.camera_rotate_photos_180_tooltip": (
        "Mode Master : chaque nouvelle photo démarre tournée de 180° (V la tourne encore)."
    ),
    "preferences.camera_rotate_180": "Tourner le live view de 180°",
    "preferences.camera_rotate_180_tooltip": (
        "Appareil monté à l'envers au-dessus du négatif : seule l'image du live view est "
        "tournée, jamais le RAW."
    ),
    "preferences.camera_guide_visible": "Repère de centrage du live view",
    "preferences.camera_guide_visible_tooltip": (
        "Dessiné au centre du live view. Bascule rapide : X, ou le bouton + du live view."
    ),
    "preferences.camera_guide_symbol": "Repère",
    "preferences.camera_guide_symbol_auto": "Automatique (grande croix en mode Master)",
    "preferences.camera_guide_symbol_full": "Grande croix (claire, translucide)",
    "preferences.camera_guide_symbol_cross": "Croix",
    "preferences.camera_guide_symbol_reticle": "Réticule (centre vide)",
    "preferences.camera_guide_symbol_dot": "Point",
    "preferences.camera_guide_color": "Couleur",
    "preferences.camera_guide_color_red": "Rouge",
    "preferences.camera_guide_color_yellow": "Jaune",
    "preferences.camera_guide_color_green": "Vert",
    "preferences.camera_guide_color_cyan": "Cyan",
    "preferences.camera_guide_color_white": "Blanc",
    "preferences.camera_install_title": "Prise en charge de l'appareil relié",
    "preferences.camera_install_question": (
        "Il manque le paquet Python gphoto2. L'installer maintenant ? Il est téléchargé de PyPI "
        "dans l'environnement de ScanAssistant, sans autre changement."
    ),
    "preferences.camera_install_success": "Installé. L'appareil relié est activé.",
    "preferences.camera_install_failed": "Paquet appareil non installé : {error}",
    "capture.camera_unavailable": (
        "Appareil relié activé mais paquet absent : la prise de vue continue sans lui. "
        "Installez-le dans Préférences > Appareil."
    ),
    "preferences.export_settings": "Exporter les réglages…",
    "preferences.import_settings": "Importer des réglages…",
    "preferences.restart_notice": "Réglages importés. Redémarrez ScanAssistant.",
    "preferences.shortcuts_press_key": "Appuyez sur une touche…",
    "preferences.shortcuts_reset": "Par défaut",
    "preferences.shortcuts_reset_all": "Tout remettre par défaut",
    "preferences.shortcuts_invalid_key": (
        "{shortcut} impossible : seules les lettres, chiffres, touches F, flèches, Entrée, "
        "Échap, Espace, Tab (avec Ctrl, Maj, Alt) sont permis, jamais Ctrl+S."
    ),
    "preferences.shortcuts_conflict": "{shortcut} déjà utilisé par « {action} » ici.",
    "preferences.shortcuts_conflict_book": "{shortcut} déjà utilisé par « {action} » (mode Livre).",
    "preferences.shortcuts_context_capture": "Prise de vue",
    "preferences.shortcuts_context_name_conflict": "Conflit de nom",
    "preferences.shortcuts_context_global": "Général",
    "preferences.shortcuts_context_book": "Mode Livre",
    "shortcuts_window.shot": "Photo",
    "shortcuts_window.view": "Affichage",
    "shortcuts_window.frame": "Cadre",
    "shortcuts_window.book": "Livre",
    "shortcuts_window.application": "Application",
    "shortcuts_window.conflict": "Conflit de nom",
    "shortcuts_window.unassigned": "non défini",
    "shortcuts_window.greyed": "Grisé : sans effet dans cette campagne.",
    "shortcuts_window.frame_move": "Déplacer",
    "shortcuts_window.frame_move_fast": "Déplacer 10 fois plus vite",
    "shortcuts_window.frame_resize": "Redimensionner",
    "shortcuts_window.frame_resize_fast": "Redimensionner par grands pas",
    "shortcuts_window.frame_turn": "Redresser",
    "shortcuts_window.frame_drag": "Déplacer ou redimensionner",
    "shortcuts_window.next_field": "Champ suivant",
    "preferences.shortcut_toggle_live_view_zoom": "Zoom 100 % du live view",
    "preferences.shortcut_finalize": "Valider l'image en cours",
    "preferences.shortcut_reject": "Rejeter l'image en cours",
    "preferences.shortcut_rotate": "Tourner de 90°",
    "preferences.shortcut_recompute_frame": "Recalculer le cadre",
    "preferences.shortcut_master_preview": "Aperçu master",
    "preferences.shortcut_cycle_preview": "Changer d'aperçu",
    "preferences.shortcut_go_to_name": "Aller au nom",
    "preferences.shortcut_rename_current": "Renommer (prise de vue simple)",
    "preferences.shortcut_trigger_capture": "Déclencher l'appareil",
    "preferences.shortcut_pause_resume": "Pause / Reprendre",
    "preferences.shortcut_toggle_live_view": "Live view marche / arrêt",
    "preferences.shortcut_toggle_live_view_panel": "Panneau du live view",
    "preferences.shortcut_book_piece": "Pièce jointe",
    "preferences.shortcut_book_same": "Même sujet",
    "preferences.shortcut_book_keep_open": "Garder la pièce ouverte / retour aux pages",
    "preferences.shortcut_book_later": "Plus tard",
    "preferences.shortcut_book_alert": "Alerte",
    "preferences.shortcut_book_double": "Double page",
    "preferences.shortcut_book_resume": "Reprendre la suite",
    "preferences.shortcut_book_previous_view": "Vue précédente",
    "preferences.shortcut_book_next_view": "Vue suivante",
    "preferences.shortcut_book_side": "Changer de côté (pages gauches ou droites)",
    "preferences.shortcut_book_swap_view": "Échanger live view et photo",
    "preferences.shortcut_pick_white_balance": "Choisir la balance des blancs",
    "preferences.shortcut_stop_capture": "Arrêter la prise de vue",
    "preferences.shortcut_toggle_center_cross": "Repères de cadrage du live view",
    "preferences.shortcut_cycle_live_view_gain": "Gain du live view",
    "preferences.shortcut_toggle_guides": "Repères des tiers",
    "preferences.shortcut_option_1": "Renommer l'image en cours",
    "preferences.shortcut_option_2": "Remplacer l'existante",
    "preferences.shortcut_option_3": "Renommer le fichier existant",
    "preferences.shortcut_new_campaign": "Nouvelle campagne",
    "preferences.shortcut_open_campaign": "Ouvrir une campagne",
    "preferences.shortcut_quit": "Quitter",
    "preferences.shortcut_search_csv": "Chercher dans le CSV",
    "preferences.shortcut_start_capture": "Démarrer la prise de vue",
    "preferences.shortcut_shortcuts_help": "Aide des raccourcis",
    "preferences.shortcut_fullscreen": "Plein écran",
    "history.title": "Historique de séance",
    "menu.project_open_folder": "Ouvrir le dossier de la campagne",
    "menu.project_today_log": "Journal du jour",
    "menu.capture": "Prise de vue",
    "menu.capture_start": "Démarrer la prise de vue",
    "menu.capture_stop": "Arrêter",
    "menu.capture_pause_resume": "Pause / Reprendre",
    "menu.capture_finalize": "Valider l'image en cours",
    "menu.capture_reject": "Rejeter l'image en cours",
    "menu.capture_rename": "Renommer l'image en cours…",
    "menu.capture_go_to_name": "Aller au nom…",
    "menu.capture_release_camera": "Libérer l'appareil du gestionnaire de fichiers",
    "menu.view_live_view": "Afficher / masquer le live view",
    "menu.processing": "Traitement",
    "menu.processing_recompute_frame": "Recalculer le cadre",
    "menu.processing_rotate": "Tourner de 90°",
    "menu.processing_master_preview": "Aperçu master",
    "menu.processing_regenerate": "Régénérer les exports de l'image",
    "menu.metadata": "Métadonnées",
    "menu.metadata_campaign_iptc": "IPTC de la campagne…",
    "menu.metadata_check_exiftool": "Vérifier exiftool",
    "metadata.exiftool_available": "exiftool présent : les exports porteront les métadonnées.",
    "metadata.exiftool_unavailable": (
        "exiftool introuvable : les exports seront écrits sans métadonnées."
    ),
    "menu.view": "Affichage",
    "menu.view_fullscreen": "Plein écran",
    "menu.view_brightness": "Luminosité de l'interface",
    "menu.view_brightness_normal": "Normale",
    "menu.view_brightness_dimmed": "Atténuée",
    "menu.view_brightness_minimal": "Minimale",
    "menu.view_export_queue": "Traitements en cours",
    "menu.view_history": "Historique de séance",
    "menu.help": "Aide",
    "menu.help_shortcuts": "Raccourcis clavier",
    "menu.help_check_updates": "Chercher les mises à jour…",
    "menu.help_about": "À propos",
    # --- Updates ---
    "update.check_title": "Mises à jour",
    "update.up_to_date": "ScanAssistant est à jour.",
    "update.not_git": (
        "Installation faite sans git : réinstallez avec install.sh ou install.ps1 pour mettre à "
        "jour."
    ),
    "update.check_failed": "Recherche de mise à jour impossible : {error}",
    "update.available_question": "Mise à jour disponible ({local} -> {remote}). L'installer ?",
    "update.apply_success": "Mise à jour installée. Redémarrez ScanAssistant.",
    "update.apply_failed": "Mise à jour en échec : {error}",
    "update.local_changes_blocking": (
        "Mise à jour bloquée par des modifications locales non enregistrées dans git :\n\n"
        "{files}\n\nLes abandonner et mettre à jour ? Action irréversible.\n\n{error}"
    ),
    "home.update_available": (
        "Mise à jour disponible ({local} -> {remote}) : Aide > Chercher les mises à jour."
    ),
    # --- Capture screen ---
    "book.over_limit": "Numéro plus long que prévu",
    "book.insert": "Pièce jointe",
    "book.same_subject": "Même sujet",
    "book.keep_open": "Garder la pièce ouverte",
    "book.back_to_pages": "Retour aux pages",
    "book.double_page": "Double page",
    "book.piece_later": "Pièce plus tard",
    "book.page_later": "Page {page} plus tard",
    "book.cancel_later": "Annuler plus tard",
    "book.alert": "Alerte",
    "book.remove_alert": "Retirer l'alerte",
    "book.resume": "Reprendre la suite",
    "book.shoot": "Photographier",
    "book.next_photo": "Prochaine photo",
    "book.next_double": "Double page {left} | {right}",
    "book.next_view_number": ", vue {number}",
    "book.next_page_number": ", page {number}",
    "book.page_left": "Page {page}, gauche",
    "book.page_right": "Page {page}, droite",
    "book.piece_of": "Pièce jointe {piece} de la page {page}",
    "book.jump_taken": "Page {page} prise. Suite : page {next}",
    "book.jump_later": "Page {page} plus tard. Suite : page {next}",
    "book.left_pages": "Pages gauches",
    "book.right_pages": "Pages droites",
    "book.column_left": "Gauches",
    "book.column_right": "Droites",
    "book.filter_all": "Tout",
    "book.filter_later": "Plus tard ({count})",
    "book.filter_alerts": "Alertes ({count})",
    "book.photos_one": "1 photo",
    "book.photos": "{count} photos",
    "book.views_one": "1 vue",
    "book.views": "{count} vues",
    "book.empty": "vide",
    "book.to_take": "à prendre",
    "book.later_state": "plus tard",
    "book.in_double": "en double page",
    "book.receiving": "réception",
    "book.unreadable": "sans aperçu",
    "book.nothing_here": "Rien ici.",
    "book.last": "dernière",
    "book.cover_front": "plat",
    "book.cover_inside": "contreplat",
    "book.alert_badge": "Alerte",
    "book.alert_reason": "Alerte : {reason}",
    "book.alert_on": "Alerte sur {name}",
    "book.alert_placeholder": "Pourquoi ? (facultatif)",
    "book.alert_ok": "Valider",
    "book.double_caption": "{name} : double page",
    "book.subject_views": "{subject} : {views}",
    "book.close": "Fermer",
    "book.all_views": "Toutes les vues",
    "book.previous_view": "Vue précédente",
    "book.next_view": "Vue suivante",
    "book.open_piece": "{piece} gardée ouverte : chaque photo s'y ajoute",
    "book.open_piece_view": "{piece} gardée ouverte (vue {view} affichée)",
    "book.open_simple": "Vues simples",
    "book.live_view": "Live view",
    "book.key.space": "Espace",
    "book.key.backspace": "Retour arrière",
    "book.key.left": "Gauche",
    "book.key.right": "Droite",
    "book.key.enter": "Entrée",
    "book.key.escape": "Échap",
    "book.shot_no_camera": (
        "Appareil non piloté : {stop}, puis Fichier > Préférences > Appareil. "
        "Ou déclenchez au boîtier."
    ),
    "book.fix_insert": "Page oubliée avant {page}",
    "book.fix_close": "Refermer le vide {page}",
    "book.fix_cote": "Corriger la cote",
    "book.fix_confirm": "Renommer",
    "book.fix_cancel": "Annuler",
    "book.fix_cote_placeholder": "La bonne cote",
    "book.fix_cote_hint": "Tapez la bonne cote, puis Entrée.",
    "book.fix_pages": "{first} à {last} ({photos}) deviennent {new_first} à {new_last}.",
    "book.fix_one_page": "{first} ({photos}) devient {new_first}.",
    "book.fix_names": (
        "{idno} devient {new_idno} : {photos} à renommer ({new_first} à {new_last})."
    ),
    "book.fix_no_names": "{idno} devient {new_idno} : aucune photo à renommer.",
    "book.fix_done": "Renommé : {photos}.",
    "book.fix_done_missing": "Renommé, mais introuvable dans RAW : {names}.",
    "book.fix_undone": "Rien n'a changé, les noms sont remis ({error}).",
    "book.fix_blocked": (
        "Renommage de {idno} à moitié fait, book_renaming.json illisible : pas de photo. "
        "Accordez les noms de RAW/ avec inventory.csv, ou supprimez ce fichier."
    ),
    "book.fix_plan_dropped": ("Plan de renommage illisible mis de côté : les noms sont entiers."),
    "book.fix_stuck": (
        "Renommage inachevé ({error}). Pas de photo avant la fin ; nouvel essai tout seul."
    ),
    "book.shot_renaming": "Renommage inachevé : pas encore de photo, nouvel essai tout seul.",
    "book.fix_refused_receiving": "Photo en réception : attendez, puis cliquez de nouveau.",
    "book.fix_refused_suspended": "Traitement en pause ou suspendu : reprenez d'abord.",
    "book.fix_refused_inventory": "inventory.csv n'est pas enregistré : réglez cela d'abord.",
    "book.fix_refused_unfinished": "Un autre renommage n'est pas fini : réessayez bientôt.",
    "book.fix_refused_taken": "Refusé : « {name} » existe déjà.",
    "book.fix_refused_missing": "Refusé : « {name} » n'est pas dans RAW.",
    "book.fix_refused_unreadable": "Refusé : « {name} » illisible.",
    "book.fix_refused_limit": "Refusé : les pages dépasseraient {top}.",
    "book.fix_refused_not_empty": "Refusé : la page {page} n'est pas vide.",
    "book.fix_refused_open_piece": "Revenez d'abord aux pages.",
    "book.fix_refused_nothing": "Rien à renuméroter ici.",
    "book.fix_refused_changed": "Les pages ont changé : relisez la phrase.",
    "book.fix_refused_same_cote": "C'est déjà la cote.",
    "book.fix_refused_cote_taken": "Refusé : « {cote} » est un autre registre de la campagne.",
    "book.fix_refused_no_book": "Aucun registre ouvert.",
    "book.fix_refused_plan_unwritten": (
        "Refusé, rien n'a changé : dossier de campagne non inscriptible."
    ),
    "book.shot_paused": "En pause : {pause} pour reprendre, puis {key}.",
    "book.camera_off": (
        "Appareil non piloté : {stop}, puis Fichier > Préférences > Appareil, cocher "
        "« Activer l'appareil relié », puis relancer ScanAssistant."
    ),
    "book.reject": "Rejeter",
    "book.reject_name": "Rejeter {name}",
    "book.skip": "Passer {name}",
    "book.skipped": "{name} passée : la place reste vide.",
    "book.rejected_note": "{name} rejetée. {key} : la refaire. {back} : passer.",
    "book.reject_again": "{name} déjà rejetée. {shoot} : la refaire. {back} : passer.",
    "book.reject_receiving": "Photo en cours de réception : {key} quand elle est rangée.",
    "book.reject_paused": "En pause, une photo en attente : {pause} pour reprendre, puis {key}.",
    "book.reject_pending": "Photo en cours de réception : {key} quand elle est rangée.",
    "book.reject_choose": (
        "{subject} : {count} vues. Cliquez celle à rejeter, puis {key}. Rien de rejeté."
    ),
    "book.reject_empty": "{subject} : aucune photo à rejeter.",
    "book.reject_none": "Aucune photo à rejeter : cliquez la page, puis {key}.",
    "book.reject_failed": "{name} non rejetée, fichier intact : {error}",
    "book.remove_piece": "Retirer la pièce {piece}",
    "book.cote_refused": "Cote « {cote} » refusée : {reason}",
    "book.first_page": "Première page",
    "book.alert_resume_hint": "{key} : reprendre la prise",
    "book.inset_receiving": "Réception : {name}",
    "book.shot_not_connected": (
        "Boîtier non détecté : branchez-le, allumez-le, puis {key}. Aucune page prise."
    ),
    "book.shot_suspended": "Traitement suspendu : pas de photo avant la reprise.",
    "book.recovered": "Après l'arrêt brutal : photo {name} reprise.",
    "book.shot_no_cote": "Aucune cote : scannez-la ou tapez-la ({cote}), puis {key}.",
    "book.shot_typing_cote": "Cote non validée : Entrée, puis {key}.",
    "book.shot_bad_cote": "Cote refusée : corrigez-la ({cote}, puis Entrée), puis {key}.",
    "book.shot_no_book": (
        "Suite des pages illisible (book.json) : aucune photo demandée. Détail dans debug.log."
    ),
    "book.no_cote": "Cote ? ({key})",
    "book.cote_placeholder": "Cote : scanner, ou {shortcut} pour taper",
    "book.cote_tooltip": "Cote du livre photographié ({shortcut} pour la taper)",
    "book.dropped": "Non enregistrée : {names} ({reason}). Clic sur la case vide, puis {key}.",
    "book.dropped_next": "Non enregistrée : {names} ({reason}). Reprenez-la : {key}.",
    "book.drop_camera": "rien reçu du boîtier",
    "book.drop_timeout": "aucun fichier en 60 s",
    "book.drop_operator": "abandonnée",
    "book.drop_stopped": "prise arrêtée avant son arrivée",
    "book.drop_restarted": "application arrêtée avant son arrivée",
    "book.drop_not_ingested": "copie non vérifiée, fichier resté dans le dossier surveillé",
    "book.drop_vanished": "fichier disparu du dossier surveillé",
    "book.extra_files": (
        "{name} : plusieurs fichiers pour une photo. {kept} rangé, {left} resté dans le dossier "
        "surveillé. Le bon n'est pas connu : vérifiez la page."
    ),
    "book.left_on_card": (
        "Resté sur la carte de l'appareil : {names}. "
        "Photo non demandée ou arrivée trop tard : vérifiez la dernière page."
    ),
    "book.and_more": " et {count} autres",
    "book.leftover": (
        "{count} fichier(s) non rangé(s) dans le dossier surveillé « {folder} » : reprenez les "
        "pages manquantes, puis sortez ces fichiers du dossier."
    ),
    "book.rename_refused": "{old} garde son nom : renommage en {new} impossible.",
    "book.name_taken": "{name} existait déjà : photo rangée sous {used}.",
    "book.check_names": (
        "{count} fichiers reçus pour {name} : vérifiez les noms (clic sur la page)."
    ),
    "book.number_too_long": "{name} : numéro de plus de {digits} chiffres, nom gardé entier.",
    "book.loaded_backup": "book.json abîmé : copie de secours reprise.",
    "book.loaded_rebuilt": (
        "book.json perdu : pages reconstruites depuis RAW. Alertes et « plus tard » perdus."
    ),
    "book.loaded_repaired": (
        "book.json accordé avec RAW : {added} vue(s) ajoutée(s), {missing} sans fichier."
    ),
    "book.loaded_lost": (
        "{count} annotation(s) perdue(s) : vérifiez les alertes et les « plus tard »."
    ),
    "book.screen_error": "Écran Livre : {error}. La prise continue ; détail dans debug.log.",
    "book.receiving_last": "Réception de la dernière photo avant l'arrêt…",
    "book.inset_last": "Dernière : {name}",
    "book.inset_chosen": "Choisie : {name}",
    "book.swap_tooltip": "Échanger live view et photo ({key})",
    "book.no_live": "Live view fermé : {key} pour l'ouvrir.",
    "book.photo_unreadable": "{name} : aperçu illisible (fichier gardé dans RAW).",
    "book.reject_not_shown": "Rejet de la dernière photo seulement : {key}, puis recommencez.",
    "shortcuts_window.focus_cote": "Champ cote",
    "capture.preview_ready_next": "Prêt - suivant : {name}",
    "capture.preview_copying": "{name} - copie…",
    "capture.preview_processing": "{name} - traitement…",
    "capture.preview_unavailable": "Aperçu indisponible (RAW illisible) : {error}",
    "capture.highlights_ok": "Hautes lumières RAW : OK",
    "capture.highlights_clipped": "Hautes lumières RAW brûlées : {channels}",
    "capture.highlights_unmeasured": "Hautes lumières RAW : non mesurées, RAW intact",
    "capture.progress": "{done}/{total} · {pct} %",
    "capture.next": "suivant : {name}",
    "capture.queue": "exports en attente : {count}",
    "capture.mode_capture": "● PRISE DE VUE",
    "capture.mode_pause": "● PAUSE",
    "capture.status_rejected": "{name} rejetée",
    "capture.status_conflict": "Conflit de nom : {name} existe déjà",
    "capture.conflict_title": "Conflit de nom : {name} existe déjà - choisissez 1, 2 ou 3.",
    "capture.conflict_option1": "1 - Renommer l'image en cours",
    "capture.conflict_use_next_free": "Prendre le prochain nom libre",
    "capture.conflict_option2": "2 - Remplacer l'existante",
    "capture.conflict_option3": "3 - Renommer le fichier existant",
    "capture.status_export_done": "Exports terminés ({name})",
    "capture.status_rotation": "Rotation : {rotation_deg}°",
    "capture.status_validation_waiting": "Validation dès que le cadre est détecté",
    "capture.status_validation_dropped": "Non validée : appuyez de nouveau sur {key}",
    "capture.frame_missed_title": "Cadre non détecté",
    "capture.frame_missed": "{name} enregistrée sans cadre : rouvrez-la puis appuyez sur {key}",
    "capture.held_export_failed": (
        "{name} pas encore exportée, RAW intact. Campagne > Statistiques > Vérifier les fichiers"
    ),
    "capture.status_reopened": "{name} rouverte pour correction",
    "capture.status_reopen_busy": "Validez ou rejetez l'image en cours avant d'en rouvrir une",
    "capture.status_unknown_name": "Nom inconnu ou déjà utilisé : {name}",
    "capture.dismiss_warning": "Fermer",
    "capture.status_image_errored": (
        "{name} en erreur ({code}) : voir Statistiques pour réessayer."
    ),
    "capture.status_white_balance_pick": (
        "Cliquez un point neutre de l'aperçu pour la balance des blancs…"
    ),
    "capture.status_white_balance_cancelled": "Choix de la balance des blancs annulé",
    "capture.status_white_balance_set": "Balance des blancs réglée pour le reste de la séance",
    "capture.status_white_balance_error": "RAW illisible : balance des blancs non réglée",
    "capture.camera_release_status": "Appareil libéré du gestionnaire de fichiers, reconnexion…",
    "capture.campaign_folder_lost": (
        "Écriture impossible dans {folder}. Rebranchez le disque ou rétablissez l'écriture ; "
        "la prise reprend seule."
    ),
    "capture.watched_folder_lost": (
        "Dossier surveillé inaccessible : {folder}. Rebranchez-le ; la prise reprend seule."
    ),
    "capture.folder_unwritable": (
        "Écriture impossible dans {folder}. Rétablissez l'écriture ou libérez de la place ; "
        "gardé en mémoire en attendant."
    ),
    "capture.stopped_unsaved": (
        "{folder} non écrit : vérifiez les dernières photos à la réouverture."
    ),
    "capture.suspended_no_shot": (
        "Pas de photo : traitement suspendu. Réglez le bandeau rouge, puis {key}."
    ),
    "capture.processing_resumed": "Prise reprise.",
    "project.state_rebuilt": (
        "state.json était abîmé : refait, ancien gardé sous {name}. Vérifiez la dernière photo."
    ),
    "project.open_failed": (
        "Impossible d'ouvrir {folder} : un fichier de la campagne est abîmé.\n{error}"
    ),
    "project.open_unwritable": (
        "Écriture impossible dans {folder}. Rebranchez le disque ou rétablissez l'écriture, "
        "puis rouvrez.\n{error}"
    ),
    "capture.resume_processing": "Reprendre le traitement",
    "capture.photo_set_aside": "Photo antérieure rangée dans UNNAMED, sans nom : {names}.",
    "capture.photo_left_on_card": "Photo antérieure restée sur la carte : {names}.",
    "capture.card_not_checked": "Photos antérieures sur la carte non vérifiées.",
    "capture.left_on_card_at_stop": (
        "Photo restée sur la carte, non enregistrée : {names}. Copiez-la depuis la carte."
    ),
    "capture.check_last_names": "Vérifiez les derniers noms.",
    "capture.overwrite_inventory": "Écraser le CSV avec l'état actuel",
    "capture.recovery_report_title": "Reprise après interruption",
    "capture.go_to_name_placeholder": "Aller au nom… (Entrée : y aller, Échap : annuler)",
    "capture.exhaustion_name_placeholder": (
        "Plus de nom dans l'inventaire : tapez-en un (Entrée : valider, Échap : annuler)"
    ),
    "capture.confidence_reliable": "● FIABLE {score}",
    "capture.confidence_review": "● À VÉRIFIER {score}",
    "capture.confidence_impossible": "● IMPOSSIBLE {score}",
    "capture.confidence_manual": "● MANUEL",
    "capture.frame_veil": "Détection du cadre",
    "capture.frame_late_title": "Cadre non détecté",
    "capture.frame_late": "Détection trop longue : appuyez sur {key} pour relancer",
    "history.frame_unseen": "Cadre non vu",
    "history.frame_unseen_tooltip": "{name} : partie avant son cadre. Cliquez pour vérifier.",
    "preferences.veil_until_framed": "Photo voilée tant que le cadre n'est pas détecté",
    "capture.frame_detecting": "Détection du cadre…",
    "capture.frame_square": "Cadre carré {side} px",
    "capture.cannot_start_title": "Prise de vue impossible",
    "capture.error_csv_exhausted": (
        "Plus de nom dans l'inventaire. Ajoutez des lignes au CSV ou clôturez la campagne."
    ),
    "capture.error_watched_folder_missing": "Dossier surveillé non réglé ou introuvable.",
    "capture.error_watched_folder_inaccessible": "Dossier surveillé inaccessible : {error}",
    # --- Live view / remote trigger ---
    "live_view.live_badge": "DIRECT",
    "live_view.capturing": "Déclenchement…",
    "live_view.no_image": "PAS D'IMAGE",
    "live_view.recovering": "Live view sans image, redémarrage ({attempt}/{total})",
    "live_view.fps_unlimited": "Illimité",
    "live_view.fps_label": "i/s",
    "live_view.fps_measured": "{fps:.0f} i/s",
    "live_view.fps_measured_pending": "- i/s",
    "live_view.opacity_label": "Opacité",
    "live_view.toggle_tooltip": "Live view marche / arrêt (L)",
    "live_view.expand_tooltip": "Cliquer pour agrandir",
    "live_view.guide_tooltip": "Repères de cadrage (X)",
    "live_view.gain_tooltip": "Éclaircit le live view seulement, la photo est inchangée (B)",
    "live_view.gain_button": "Gain x{gain}",
    "live_view.focus_zoom_tooltip": "Zoom 100 % de l'appareil pour la mise au point",
    "live_view.collapse_tooltip": "Revenir en vignette",
    "live_view.close_tooltip": "Masquer le live view (menu Affichage pour le retrouver)",
    # --- New campaign wizard ---
    "wizard.title": "Nouvelle campagne",
    "wizard.browse": "Parcourir…",
    "wizard.creation_failed_title": "Campagne non créée",
    "common.horizontal": "Horizontale",
    "common.vertical": "Verticale",
    "common.pin_on_top": "Toujours devant",
    "wizard.step1.title": "Identité",
    "wizard.step1.subtitle": "Nom et description de la campagne.",
    "wizard.step1.name": "Nom",
    "wizard.step1.description": "Description",
    "wizard.step1.operator": "Opérateur",
    "wizard.step1.institution": "Institution",
    "wizard.step1.negative_format": "Format du négatif (indicatif)",
    "wizard.step1.mode": "Mode de prise de vue",
    "wizard.step1.mode_negative": "Négatif (positif inversé)",
    "wizard.step1.mode_master": "Master (TIFF + JPEG, sans inversion)",
    "wizard.step1.mode_simple": "Simple (RAW seul)",
    "wizard.step1.mode_book": "Livre",
    "wizard.step1.hint_negative": "Détection du cadre, positif inversé, exports TIFF et JPEG.",
    "wizard.step1.hint_master": (
        "Objets, monnaies : masters TIFF et JPEG, sans inversion. Cadre carré centré sur la pièce."
    ),
    "wizard.step1.hint_simple": (
        "Renomme et range les RAW seulement : ni cadre, ni positif, ni export."
    ),
    "wizard.step1.hint_book": (
        "Livre ou registre, un côté puis l'autre. RAW seuls, nommés par la cote et la page."
    ),
    "wizard.step1.clone_button": "Copier les réglages d'une campagne…",
    "wizard.step1.clone_browse_title": "Choisir le dossier d'une campagne",
    "wizard.step1.clone_failed_title": "Réglages non copiés",
    "wizard.step1.clone_applied": "Réglages copiés depuis {name}.",
    "wizard.step2.title": "Dossiers",
    "wizard.step2.subtitle": "Où ranger la campagne, et où l'appareil dépose les fichiers.",
    "wizard.step2.location": "Emplacement de la campagne",
    "wizard.step2.campaign_folder_preview": "Dossier de la campagne : {root}",
    "wizard.step2.watched_folder": "Dossier surveillé",
    "wizard.step2.watched_folder_help": (
        "Les fichiers déposés ici sont déplacés dans la campagne après vérification (un seul "
        "exemplaire)."
    ),
    "wizard.step3.title": "Nommage",
    "wizard.step3.subtitle": (
        "Origine des noms d'images : une liste CSV ordonnée, ou l'idno lu sur chaque étiquette."
    ),
    "wizard.step3.book_subtitle": "Cote saisie ou lue à la douchette pour chaque registre.",
    "wizard.step3.csv_path": "Fichier CSV",
    "wizard.step3.csv_browse": "Choisir un fichier CSV",
    "wizard.step3.name_column": "Colonne des noms",
    "wizard.step3.has_header": "Première ligne = en-têtes (décocher pour une liste de noms seuls)",
    "wizard.step3.preview_label": "Aperçu (20 premières lignes) :",
    "wizard.step3.validation_ok": "{rows} ligne(s) prêtes à importer.",
    "wizard.step3.validation_warnings": " ({count} avertissement(s))",
    "wizard.step3.validation_errors": "{count} problème(s) : corrigez le CSV puis recommencez :",
    "wizard.master.title": "Cadre carré",
    "wizard.master.subtitle": "Cadre centré sur la pièce ; C la recentre.",
    "wizard.master.square_side": "Côté du carré (% du petit côté)",
    "wizard.master.assembly": "Vue assemblée avers + revers",
    "wizard.master.blend_seam": "Fondre la jointure",
    "wizard.master.blend_seam_tooltip": (
        "Unifie le fond à la rencontre des deux faces ; la pièce n'est pas touchée"
    ),
    "wizard.master.assembly_tooltip": (
        "Un JPEG par idno avec les deux premières images côte à côte, dans ASSEMBLY. "
        "Demande un nommage par idno."
    ),
    "wizard.step4.title": "Prise de vue et cadrage",
    "wizard.step4.subtitle": "Orientation et cadrage par défaut de la campagne.",
    "wizard.step4.framing_enabled": "Détection automatique du cadre",
    "wizard.step4.default_orientation": "Orientation par défaut",
    "wizard.step4.size_mode": "Dimensions",
    "wizard.step4.size_mode_native": "Natives (taille détectée de chaque négatif)",
    "wizard.step4.size_mode_fixed": "Fixes (taille finale constante)",
    "wizard.step4.final_width": "Largeur finale (px)",
    "wizard.step4.final_height": "Hauteur finale (px)",
    "wizard.step4.margin_pct": "Marge",
    "wizard.step4.detection_budget": "Temps de détection du cadre",
    "wizard.step4.detection_budget_hint": (
        "Plus de temps : détection plus fine. 4 s convient à presque tous les négatifs."
    ),
    "wizard.step5.title": "Exports",
    "wizard.step5.subtitle": "Réglages des masters et du positif.",
    "wizard.step5.enabled": "Activé",
    "wizard.step5.tiff_group": "Master TIFF",
    "wizard.step5.jpeg_master_group": "Master JPEG",
    "wizard.step5.jpeg_positive_group": "Positif de lecture JPEG",
    "wizard.step5.bits": "Profondeur (bits)",
    "wizard.step5.compression": "Compression",
    "wizard.step5.compression_none": "Aucune",
    "wizard.step5.compression_lzw": "LZW",
    "wizard.step5.colorspace": "Espace colorimétrique",
    "wizard.step5.colorspace_srgb": "sRGB (couleur)",
    "wizard.step5.colorspace_gray": "Niveaux de gris",
    "wizard.step5.quality": "Qualité JPEG",
    "wizard.step5.long_edge": "Grand côté (px)",
    "wizard.step5.long_edge_full": "Taille réelle",
    "wizard.step5.horizontal_flip": "Miroir horizontal (sens de lecture)",
    "wizard.step5.suffix": "Suffixe du nom",
    "wizard.step6.title": "Métadonnées IPTC",
    "wizard.step6.subtitle": "Écrites dans chaque export.",
    "wizard.step6.creator": "Auteur",
    "wizard.step6.institution": "Institution",
    "wizard.step6.copyright": "Droits",
    "wizard.step6.collection": "Collection",
    "wizard.step6.keywords": "Mots-clés",
    "wizard.step6.keywords_placeholder": "Séparés par des virgules",
    "wizard.step7.title": "Récapitulatif",
    "wizard.step7.subtitle": "Vérifiez avant de créer la campagne.",
    "wizard.step7.create_button": "Créer la campagne",
    # --- Project screen ---
    "project.tab_summary": "Résumé",
    "project.tab_folders": "Dossiers",
    "project.tab_capture": "Prise de vue",
    "project.tab_framing": "Cadrage",
    "project.tab_exports": "Exports",
    "project.tab_metadata": "Métadonnées",
    "project.tab_csv": "CSV",
    "project.tab_export_queue": "Traitements en cours",
    "project.tab_log": "Journal",
    "project.invalid_setting_title": "Réglage non valide",
    "project.summary_counts": "Faites : {done} · restantes : {remaining} · total : {total}",
    "project.summary_root": "Dossier de la campagne : {root}",
    "project.reset_campaign_button": "Réinitialiser la campagne…",
    "project.reset_campaign_title": "Réinitialiser cette campagne ?",
    "project.reset_campaign_confirm": (
        "Toutes les lignes repassent à faire et le curseur revient au début. Les exports TIFF et "
        "JPEG sont supprimés (régénérables). Les négatifs ne sont jamais supprimés : ils vont "
        "dans un dossier daté de BACKUP/. Les réglages sont gardés. Annulation impossible dans "
        "l'application."
    ),
    "project.open_campaign_folder": "Ouvrir le dossier de la campagne",
    "project.open_watched_folder": "Ouvrir le dossier surveillé",
    "project.export_group": "Copies des exports",
    "project.export_destination": "Dossier de destination",
    "project.export_layout": "Rangement",
    "project.export_layout_flat": "Tous les fichiers dans un dossier",
    "project.export_layout_by_type": "Un sous-dossier par type de fichier",
    "project.export_button": "Exporter",
    "project.export_no_destination_title": "Pas de destination",
    "project.export_no_destination": "Choisissez d'abord un dossier de destination.",
    "project.export_done_title": "Export terminé",
    "project.export_done": "{copied} fichier(s) copiés, {skipped} déjà présents (ignorés).",
    "project.extensions": "Extensions RAW",
    "project.watch_mode": "Surveillance",
    "project.watch_mode_auto": "Automatique",
    "project.watch_mode_native": "Native (watchdog)",
    "project.watch_mode_polling": "Par interrogation",
    "project.stabilization_delay": "Délai de stabilisation",
    "project.stabilization_timeout": "Délai maximal de stabilisation",
    "project.verify_checksum": "Vérifier le SHA-256 entre deux disques",
    "project.extra_ignored_suffixes": "Autres suffixes ignorés",
    "project.extra_ignored_suffixes_tooltip": (
        "Ajoutés à la liste intégrée (.tmp, .part, .crdownload, fichiers cachés). Un suffixe de "
        "vraie prise de vue cacherait les fichiers du dossier surveillé."
    ),
    "project.csv_search_placeholder": "Chercher un nom (Ctrl+F)",
    "project.csv_filter_all": "Tous les états",
    "project.csv_filter_todo": "À faire",
    "project.csv_filter_done": "Faites",
    "project.csv_set_cursor_here": "Placer le curseur ici",
    "project.csv_redo_image": "Refaire cette image…",
    "project.redo_image_title": "Refaire cette image",
    "project.redo_unavailable_while_capturing": (
        "Impossible pendant la prise de vue : arrêtez-la ou mettez-la en pause."
    ),
    "project.log_filter_all_types": "Tous les types",
    "project.log_filter_all_levels": "Tous les niveaux",
    "project.open_logs_folder": "Ouvrir le dossier LOGS",
    # --- Error catalog ---
    "error.E-01_warning": "Espace disque faible : {free_gb:.1f} Go libres.",
    "error.E-01_critical": (
        "Espace disque insuffisant ({free_gb:.1f} Go). "
        "Traitement suspendu : libérez de la place, il reprend seul."
    ),
    "error.E-02": "Dossier de la campagne inaccessible. Vérifiez le support, puis reprenez.",
    "error.E-03": (
        "Le fichier {path} ne s'est pas stabilisé (copie interrompue ?). Nouvel essai à son "
        "prochain changement."
    ),
    "error.E-04": "Contrôle d'intégrité en échec pour {name}. Copie relancée.",
    "error.E-07": "Dossier surveillé inaccessible. Prise de vue suspendue.",
    "error.E-08": ("{name} non retiré du dossier surveillé. Marqué comme traité, il sera ignoré."),
    "error.E-09": (
        "Erreur interne du traitement automatique. Rien de pris n'est perdu, mais les nouvelles "
        "photos peuvent ne plus être reprises : redémarrez l'application."
    ),
    "error.E-10": "Fichier de campagne non valide : {field} - {detail}.",
    "capture.recovery_incomplete": (
        "Reprise incomplète, RAW intacts. Vérifiez la dernière image, puis "
        "Campagne > Statistiques > Vérifier les fichiers."
    ),
    "error.E-11": "CSV non importé : {count} problème(s).",
    "error.E-12": (
        "Plus de nom dans l'inventaire. Tapez-en un pour cette image, ou ajoutez des lignes au "
        "CSV et clôturez la campagne."
    ),
    "error.E-13": "L'inventaire a été modifié par un autre programme.",
    "error.E-14": "Campagne déjà ouverte (poste {host}, PID {pid}).",
    "project.name_column_fallback": (
        "Noms lus dans la colonne « {column} ». Si « {column} » est un nom et non un titre, "
        "il manque dans la liste : vérifier avant la prise de vue."
    ),
    "project.csv_reload_failed": (
        "inventory.csv non rechargé, ancienne liste gardée : {problem}\n"
        "Corriger le fichier, puis Campagne > CSV > Recharger."
    ),
    "project.csv_export_failed": (
        "CSV non exporté : {problem}\nCorriger, puis refaire Campagne > CSV > Exporter vers…"
    ),
    "project.export_failed": (
        "Copie interrompue : {problem}\nLes fichiers de la campagne sont intacts. "
        "Vérifier la destination, retirer un fichier copié en partie, puis Exporter."
    ),
    "project.reset_refused_csv_changed": (
        "Remise à zéro non faite : inventory.csv a été modifié hors de l'application.\n"
        "Campagne > CSV > Recharger, puis recommencer."
    ),
    "project.unwritten_not_saved": (
        "inventory.csv non mis à jour : copie impossible dans BACKUP/.\n"
        "Libérer de la place ou vérifier le dossier, puis Campagne > CSV > Recharger."
    ),
    "project.unwritten_no_image": (
        "Statut non écrit, aucune image dans RAW/ : {names}. "
        "Vérifiez ces lignes dans inventory.csv."
    ),
    "project.unwritten_missing": (
        "Photographiés mais absents d'inventory.csv : {names}. "
        "Non ajoutés ; fichiers image intacts."
    ),
    "project.csv_file_missing": "le fichier n'est plus dans le dossier de la campagne",
    "project.foreign_lock": (
        "Campagne restée ouverte sur {host}. Vérifiez qu'elle y est fermée avant la prise de vue."
    ),
    "error.E-15": "La file de traitement s'allonge ({queue_size} en attente).",
    "error.E-16": "Fichier inventory.csv absent du dossier de la campagne.",
    "error.E-16_backup_hint": (
        " Une sauvegarde existe (inventory.csv.bak), antérieure à la progression : vérifiez-la "
        "avant de la restaurer."
    ),
    "error.E-17": "Appareil non détecté. Vérifiez le câble USB et l'alimentation.",
    "error.E-18": (
        "La liaison USB de l'appareil est prise par un autre programme (sous Linux Mint, "
        "vérifiez gvfs) : fermez-le et réessayez."
    ),
    "error.E-19": (
        "L'appareil se présente comme une clé USB : passez son mode USB en PTP/MTP dans son menu."
    ),
    "error.E-20": "Déclenchement en échec. Vérifiez l'appareil et réessayez.",
    "error.E-21": "Live view non démarré. Éteignez et rallumez l'appareil, puis réessayez.",
    "error.E-21_stopped": (
        "Live view arrêté : aucune image lisible. L pour le relancer, ou éteignez et rallumez "
        "l'appareil."
    ),
    "error.E-21_fault": (
        "Erreur de commande de l'appareil, nouvel essai. Les photos restent sur la carte. Si ça "
        "dure : Prise de vue > Libérer l'appareil du gestionnaire de fichiers."
    ),
    "error.E-22": (
        "L'appareil a signalé une photo mais aucun fichier n'est arrivé (carte pleine ou "
        "absente ?)."
    ),
    "error.A-16": (
        "Appareil non réglé sur RAW seul : son JPEG reste sur la carte, pas dans la campagne. "
        "Réglez la qualité d'image sur RAW dans le menu de l'appareil."
    ),
    "error.A-03": (
        "Métadonnées EXIF/IPTC non écrites dans l'export {kind} de {name}. L'image est exportée. "
        "Voir la cause au journal (METADATA/missing), puis réexportez."
    ),
    "error.E-27": (
        "{file} attend un idno. Rien n'est perdu. Scannez l'étiquette, ou F2 et tapez l'idno."
    ),
    "error.E-28": ("Nom impossible pour l'idno {idno} : {reason}. Corrigez l'idno ou le nommage."),
    "error.E-29": (
        "Redémarrage de {idno} à 001 interrompu : {n} images sur {m} déplacées dans BACKUP. "
        "Rien n'est perdu. Relancez pour terminer."
    ),
    "error.E-30": (
        "Redémarrage de {idno} impossible : {reason}. Validez l'image en cours ou attendez les "
        "exports, puis réessayez."
    ),
    "error.A-10": "L'idno {idno} a déjà {n} image(s). Les suivantes continuent à {next}.",
    "error.A-11": (
        "L'idno {idno} donne le même nom que {other}. Vérifiez les remplacements de caractères."
    ),
    "error.A-12": "L'idno {idno} ne suit pas le motif attendu {pattern}.",
    "error.A-15": (
        "Pas de vue avers + revers pour {idno} : les deux faces n'ont pas la même taille de cadre."
    ),
    "error.E-32": (
        "Problème de disque dans {folder} ({error}). Nouvel essai tout seul, sinon refaites le "
        "geste."
    ),
    "error.E-33": (
        "book.json vient d'un ScanAssistant plus récent : mettez à jour pour photographier "
        "cette campagne. Rien n'a été changé."
    ),
    "error.E-34": (
        "Copie inachevée gardée : RAW/{name}. Son original a disparu : vérifiez cette photo."
    ),
    "error.E-31": (
        "Vue avers + revers de {idno} non écrite : {reason}. Les deux faces sont intactes."
    ),
    # --- naming by idno ---
    "naming.template": "Formule du nom",
    "naming.template_tooltip": (
        "Doit contenir {{idno}} et un seul compteur fait de signes #, par exemple {{idno}}-###."
    ),
    "naming.counter_start": "Premier numéro",
    "naming.transforms": "Remplacements de caractères",
    "naming.transform_old": "Remplacer",
    "naming.transform_new": "Par",
    "naming.transform_add": "Ajouter un remplacement",
    "naming.transform_remove": "Supprimer le remplacement choisi",
    "naming.advanced_kept": "{count} règle(s) de remplacement avancée(s) gardées telles quelles.",
    "naming.idno_pattern": "Motif attendu de l'idno",
    "naming.idno_pattern_tooltip": (
        "Expression régulière facultative que l'idno entier doit suivre. Sinon : simple alerte, "
        "idno accepté."
    ),
    "naming.chart_template": "Nom de la charte couleur",
    "naming.chart_template_tooltip": (
        "Doit contenir {{idno}} sans compteur, par exemple {{idno}}-000. Ne doit jamais "
        "ressembler à une image numérotée."
    ),
    "naming.example_idno": "Idno d'exemple",
    "naming.preview": "Exemple : {name} (charte couleur : {chart})",
    "naming.preview_problem": "Exemple : aucun nom possible ({problem}).",
    "naming.restart_menu": "Redémarrer la numérotation de l'idno",
    "naming.source": "Origine des noms",
    "naming.source_csv": "Liste CSV",
    "naming.source_idno": "Étiquettes idno",
    "naming.idno_help": (
        "Chaque série porte l'idno lu sur son étiquette, par exemple 2024_5_4-001, "
        "2024_5_4-002. Aucun CSV."
    ),
    "naming.book_help": (
        "Pages, pièces jointes et vues numérotées après la cote. Aucun fichier CSV."
    ),
    "naming.book_digits": "Chiffres du numéro de page",
    "naming.book_idno_pattern": "Motif attendu de la cote",
    "naming.book_idno_pattern_tooltip": (
        "Expression régulière facultative que la cote entière doit suivre. Sinon : simple alerte, "
        "cote acceptée."
    ),
    "naming.book_example_idno": "Cote d'exemple",
    "naming.book_preview": "Page 45 : {page} ; sa pièce jointe : {insert}",
    "capture.idno_placeholder": "Scanner l'étiquette ou {shortcut} pour taper",
    "capture.idno_tooltip": "Idno du prochain objet photographié ({shortcut} pour le taper)",
    "capture.idno_next_name": "Prochain nom : {name}",
    "capture.idno_next_waiting": "Prochain nom : (en attente d'un idno)",
    "capture.idno_next_problem": "Prochain nom : impossible ({problem})",
    "capture.idno_confirmed": "Idno confirmé",
    "capture.chart_button": "Charte",
    "capture.chart_tooltip": "La prochaine photo est une charte couleur, nommée sans numéro",
    "capture.chart_armed": "Prochaine photo : charte couleur",
    "capture.series_restart_button": "Redémarrer à 001",
    "capture.series_restart_question": (
        "Redémarrer {idno} à 001 ? {count} image(s) et leurs fichiers vont dans BACKUP."
    ),
    "capture.series_restart_confirm": "Confirmer",
    "capture.series_restart_cancel": "Annuler",
    "capture.series_restart_expired": ("Redémarrage de {idno} non confirmé. Rien n'a été déplacé."),
    "capture.series_restart_cancelled": "Redémarrage annulé. Rien n'a été déplacé.",
    "capture.series_restart_done": (
        "{idno} redémarré : {count} image(s), {files} fichier(s) déplacés dans BACKUP."
    ),
    "capture.idno_internal_error": "Saisie de l'idno en échec, voir LOGS/debug.log.",
    "menu.capture_mark_chart": "Prochaine photo = charte couleur",
    "preferences.shortcut_focus_idno": "Champ idno",
    "preferences.shortcut_mark_chart": "Prochaine photo = charte couleur",
    "project.tab_images": "Images",
    "project.naming_group": "Noms tirés des étiquettes idno",
    "project.naming_locked": "Nommage verrouillé pendant une prise de vue.",
    "project.naming_group_book": "Noms tirés de la cote",
    "project.naming_fixed_book": "Prise commencée : chiffres et remplacements verrouillés.",
    "project.naming_invalid": "Nommage non appliqué : {problem}",
    "project.book_none": "Aucune photo pour l'instant.",
    "project.book_cote_ok": "{cote} : {photos} photo(s), rien ne manque",
    "project.book_cote_check": "{cote} : {photos} photo(s), à voir",
    "project.book_last": "Dernière page : droite {right}, gauche {left}",
    "project.book_empty": "Pages sans photo : {pages}",
    "project.book_left_after": "Gauches : rien après {page}",
    "project.book_left_none": "Gauches : aucune photo",
    "project.book_right_after": "Droites : rien après {page}",
    "project.book_right_none": "Droites : aucune photo",
    "project.book_later": "Plus tard : {items}",
    "project.book_page": "page {page}",
    "project.book_piece": "pièce {piece} de la page {page}",
    "project.book_redo": "À refaire : {names}",
    "project.book_waiting": "Demandées, jamais reçues : {names}",
    "project.book_alerts": "Alertes : {items}",
    "project.book_no_reason": "sans motif",
    "project.book_more": "et {count} autres",
    "project.book_missing": "Photos notées mais absentes de RAW/ : {names}",
    "project.book_ignored": "Fichiers de RAW/ hors de tout registre : {names}",
    "project.book_lost": "{count} annotation(s) illisible(s).",
    "project.book_rebuilt": (
        "Fichier des registres absent ou abîmé : lu depuis les photos, sans notes."
    ),
    "project.book_backup": "Fichier des registres lu depuis sa copie de secours.",
    "project.book_newer": "Registres écrits par une version plus récente : mettez à jour.",
    "project.book_unreadable": "Résumé illisible, voir LOGS/debug.log. La prise reste possible.",
    "project.column_cote": "Cote",
    "project.book_search_placeholder": "Chercher une cote ou un nom (Ctrl+F)",
    "project.reset_campaign_confirm_book": (
        "Toutes les photos vont dans un dossier daté de BACKUP/, rien n'est supprimé. Les "
        "registres repartent de zéro. Les réglages sont gardés. Annulation impossible."
    ),
    "project.idno_table_hint": (
        "Une ligne par image prise. Les noms viennent de l'idno, sans liste à suivre."
    ),
    "error.generic": "Erreur interne : voir LOGS/debug.log.",
    "menu.project_copy": "Exporter les résultats…",
    "copy.title": "Exporter les résultats",
    "copy.campaign": "Campagne : {name}",
    "copy.destination": "Destination (disque ou dossier)",
    "copy.browse": "Parcourir…",
    "copy.section_results": "Résultats",
    "copy.section_backup": "Sauvegarde",
    "copy.group.jpeg": "JPEG (master et positif)",
    "copy.group.tiff": "TIFF",
    "copy.group.assembly": "Vues assemblées",
    "copy.group.logs": "Journaux et fichiers de campagne",
    "copy.group.raw": "RAW",
    "copy.group.rejected": "Rejetées",
    "copy.group.backup": "Sauvegardes",
    "copy.group_size": "{label}  ({count} fichier(s), {size})",
    "copy.target": "Export vers : {path}",
    "copy.space": "À écrire : {needed}. Libre sur la destination : {free}.",
    "copy.start": "Exporter et vérifier",
    "copy.cancel": "Annuler",
    "copy.choose_destination": "Choisissez une destination.",
    "copy.not_allowed": (
        "{count} noms de fichiers impossibles sur ce disque, non copiés, ex. {first}"
    ),
    "copy.unreadable": "{count} élément(s) illisible(s), non copié(s), ex. {first}",
    "copy.preparing": "Liste des fichiers…",
    "copy.progress": "{done} fichiers sur {total}, {bytes_done} sur {bytes_total}",
    "copy.speed": "{rate}/s, reste {eta}",
    "copy.speed_pending": "Estimation du temps restant…",
    "copy.cancelling": "Annulation…",
    "copy.still_stopping": "L'export s'arrête encore. Refermez dans un instant.",
    "copy.busy_open": "Export en cours : attendez ou annulez avant d'ouvrir une campagne.",
    "copy.failed": "Export arrêté : {error}. Exporter et vérifier pour reprendre.",
    "copy.summary": "{verified} fichiers sur {total} vérifiés sur la destination.",
    "copy.summary_report": "Rapport : {path}",
    "copy.summary_no_report": "Rapport non écrit : {error}",
    "copy.summary_no_raw": "Fichiers RAW non compris.",
    "copy.summary_resume": "Exporter et vérifier pour reprendre.",
    "copy.blocked_capture": "Arrêtez d'abord la prise de vue (Échap).",
    "copy.quit_question": "Export en cours. L'arrêter et quitter ? Le relancer le reprend.",
    "capture.blocked_copy": (
        "Export en cours : attendez, ou annulez dans Campagne > Exporter les résultats…"
    ),
    "copy.refused.source_missing": "Pas un dossier de campagne : {path}",
    "copy.refused.nothing_selected": "Cochez au moins un dossier.",
    "copy.refused.dest_missing": "Destination introuvable : le disque est-il branché ?",
    "copy.refused.dest_inside_source": "La destination ne peut pas être dans la campagne.",
    "copy.refused.campaign_name": "Ce disque ne peut pas contenir un dossier nommé {name}.",
    "copy.refused.dest_not_writable": "Écriture impossible sur la destination : {error}",
    "copy.refused.no_space": "Place insuffisante : {needed} à écrire, {free} libres.",
    "copy.status.complete": "Export terminé",
    "copy.status.source_empty": "Export terminé, mais certains fichiers de la campagne sont vides",
    "copy.status.incomplete": "EXPORT INCOMPLET",
    "copy.status.cancelled": "Export annulé",
    "copy.reason.forbidden_character": "caractère interdit dans le nom",
    "copy.reason.trailing_dot_or_space": "nom terminé par un point ou une espace",
    "copy.reason.reserved_name": "nom réservé par Windows",
    "copy.reason.name_too_long": "nom trop long",
    "copy.reason.same_name_other_case": "même nom qu'un autre fichier, à la casse près",
    "copy.reason.read_error": "original illisible",
    "copy.reason.write_error": "copie impossible à écrire",
    "copy.reason.copy_empty": "copie vide",
    "copy.reason.size_differs": "taille de la copie différente",
    "copy.reason.content_differs": "contenu de la copie différent",
    "copy.reason.destination_lost": "destination débranchée",
    "copy.reason.broken_link": "lien cassé",
    "copy.reason.linked_folder": "lien vers un dossier, non suivi",
    "copy.reason.not_a_file": "pas un fichier ordinaire",
    "copy.reason.missing_at_end": "copie absente ou modifiée au contrôle final",
    "copy.reason.error": "erreur inattendue",
    "copy.report.title": "Rapport d'export ScanAssistant",
    "copy.report.result": "Résultat : {result}",
    "copy.report.source": "Source : {path}",
    "copy.report.dest": "Destination : {path}",
    "copy.report.folders": "Sélection : {folders}",
    "copy.report.time": "Début : {started}, durée {duration}",
    "copy.report.selected": "Fichiers choisis : {count} ({size})",
    "copy.report.copied": "  copiés et vérifiés : {count}",
    "copy.report.identical": "  déjà présents et identiques : {count}",
    "copy.report.failed": "  non copiés : {count}",
    "copy.report.source_empty_count": "  dont fichier source vide : {count}",
    "copy.report.not_processed": "  non traités (annulation) : {count}",
    "copy.report.per_folder": "Fichiers vérifiés par dossier :",
    "copy.report.root_files": "fichiers de la campagne",
    "copy.report.destination_lost": "La destination a été débranchée pendant l'export.",
    "copy.report.failed_title": "Non copiés ({count}) :",
    "copy.report.source_empty_title": (
        "Fichier source vide ({count}) : copie fidèle, l'original ne contient rien :"
    ),
    "copy.report.replaced_title": "Copies fautives déjà présentes, remplacées ({count}) :",
    "copy.report.retried_title": "Refusés au premier essai, recopiés ({count}) :",
    "cli.copy_help": "Copie une campagne sur un disque et vérifie chaque fichier",
    "cli.copy_dest_help": "Dossier de destination existant ; le dossier de campagne y est créé",
    "cli.copy_only_help": "Groupes parmi {groups}, séparés par des virgules. Défaut : {default}",
    "cli.copy_unknown_group": "Groupe inconnu : {name}",
    "cli.copy_refused": "Copie refusée : {reason}",
    "cli.copy_in_use": "Campagne ouverte dans ScanAssistant (processus {pid}) : fermez-la d'abord.",
    "cli.copy_progress": "{done}/{total} fichiers, {bytes_done} sur {bytes_total}, {speed}",
    # --- language, units, key names ---
    "preferences.language": "Langue",
    "preferences.language_fr": "Français",
    "preferences.language_en": "English",
    "preferences.language_restart_note": "Appliqué au redémarrage.",
    "csv.status_todo": "à faire",
    "csv.status_done": "fait",
    "kind.tiff": "TIFF",
    "kind.jpeg_master": "JPEG master",
    "kind.jpeg_positive": "JPEG positif",
    "kind.assembly": "vue assemblée",
    "units.percent_suffix": " %",
    "units.gb_suffix": " Go",
    "unit.GB": "Go",
    "unit.MB": "Mo",
    "unit.kB": "ko",
    "unit.B": "o",
    "key.Return": "Entrée",
    "key.Enter": "Entrée",
    "key.Esc": "Échap",
    "key.Escape": "Échap",
    "key.Space": "Espace",
    "key.Shift": "Maj",
    "key.Left": "Gauche",
    "key.Right": "Droite",
    "key.Up": "Haut",
    "key.Down": "Bas",
    "key.PgUp": "Page préc.",
    "key.PgDown": "Page suiv.",
    "key.Del": "Suppr",
    "key.Backspace": "Retour arrière",
    "shortcuts_window.keys_arrows": "Flèches",
    "shortcuts_window.keys_shift_arrows": "Maj+Flèches",
    "shortcuts_window.keys_resize": "+  -",
    "shortcuts_window.keys_resize_fast": "Maj++  Maj+-",
    "shortcuts_window.keys_turn": "Ctrl+Flèches",
    "shortcuts_window.keys_drag": "Glisser à la souris",
    "update.more_files": "  … et {count} autres",
    # --- Recovery summary ---
    "msg.recovery.finalized": "1 image à valider : {name}",
    "msg.recovery.regenerate": "{count} export(s) à régénérer",
    "msg.recovery.duplicates": "{count} fichier(s) source en double marqués comme traités",
    "msg.recovery.temp_files": "{count} fichier(s) temporaire(s) orphelin(s) supprimés",
    "msg.recovery.nothing": "Rien à reprendre.",
    # --- CSV import ---
    "msg.csv.no_header": "le fichier CSV n'a pas de ligne d'en-têtes",
    "msg.csv.empty": "le fichier CSV est vide",
    "msg.csv.extension": "ligne {line} : le nom ne doit pas avoir d'extension : {name!r}",
    "msg.csv.too_long": "ligne {line} : nom de plus de {max} caractères : {name!r}",
    "msg.csv.invalid_characters": "ligne {line} : caractères interdits dans le nom : {name!r}",
    "msg.csv.duplicate": "ligne {line} : nom en double {name!r} (déjà ligne {first})",
    "msg.csv.managed_column": "colonne {column!r} réservée, elle ne peut pas porter les noms",
    "msg.csv.no_name_column": "aucune colonne ne correspond à {requested!r} ni à {aliases}",
    # --- Names ---
    "msg.name.unknown": "Nom absent de l'inventaire : {name!r}",
    "msg.name.not_todo": "Curseur impossible sur une image déjà faite : {name!r}",
    "msg.name.exists": "Nom déjà dans l'inventaire : {name!r}",
    "msg.name.extension": "Le nom ne doit pas avoir d'extension : {name!r}",
    "msg.name.empty": "Le nom est vide",
    "msg.name.too_long": "Nom de plus de {max} caractères : {name!r}",
    "msg.name.invalid_characters": "Caractères interdits dans le nom : {name!r}",
    "msg.session.not_a_row": "{name!r} n'est pas dans l'inventaire",
    "msg.session.not_done": "{name!r} n'est pas faite : rien à refaire",
    "msg.session.same_name": "le nouveau nom est identique à l'actuel",
    "msg.session.name_in_use": "Nom déjà utilisé : {name!r}",
    "msg.session.not_in_history": "{name!r} n'est pas dans l'historique de la séance",
    "msg.session.raw_missing": "Fichier RAW de {name!r} manquant",
    "msg.reset.no_idno": "aucun idno saisi",
    "msg.reset.no_image": "cet idno n'a pas encore d'image",
    "msg.reset.under_review": "une image de la série est en cours de contrôle",
    "msg.reset.file_waiting": "un fichier attend cet idno",
    "msg.reset.exports_pending": "les exports de la série ne sont pas finis",
    # --- Coin centering ---
    "msg.coin.image_too_small": "image trop petite",
    "msg.coin.no_object": "aucun objet",
    "msg.coin.over_budget": "temps dépassé",
    "msg.coin.no_detection": "aucune détection",
    "msg.coin.low_single": "plusieurs objets",
    "msg.coin.low_contrast": "contraste faible",
    "msg.coin.low_solidity": "contour flou",
    "msg.coin.low_size": "taille inattendue",
    "msg.coin.low_border": "touche le bord",
    # --- Naming formulas ---
    "msg.naming.at_position": "{reason} (position {position} de {template!r})",
    "msg.naming.invalid_name": "Nom refusé {name!r} : {reasons}",
    "msg.naming.problem_with_code": "{message} ({code})",
    "msg.naming.invalid_reasons": "{reasons}",
    "msg.naming.idno_control_characters": "l'idno contient des caractères de contrôle",
    "msg.naming.idno_too_long": "l'idno dépasse {max} caractères",
    "msg.internal_error": "erreur interne, voir LOGS/debug.log",
    "capture.highlights_channel": "{channel} {share} %",
    "msg.naming.counter_start_negative": "Le premier numéro ne doit pas être négatif",
    "msg.naming.counter_step_zero": "Le pas du compteur ne doit pas être nul",
    "msg.naming.counter_settings": (
        "{count} réglages de compteur pour {counters} compteurs dans la formule"
    ),
    "msg.naming.counter_below_zero": "Le compteur est passé sous zéro",
    "msg.naming.invalid_reference": "Référence de champ non valide {ref!r}",
    "msg.naming.date_letter": "Lettre de date inconnue {char!r} (Y y m d H M S)",
    "msg.naming.unknown_format": "Format inconnu {format!r} (###, upper ou lower)",
    "msg.naming.empty_field_name": "Nom de champ vide",
    "msg.naming.invalid_field_name": "Nom de champ non valide {name!r}",
    "msg.naming.invalid_field_name_access": (
        "Nom de champ non valide {name!r} : ni attribut, ni index, ni conversion"
    ),
    "msg.naming.col_needs_name": "{{col:...}} demande un nom de colonne",
    "msg.naming.empty_format": "Format vide après « : »",
    "msg.naming.dangling_backslash": "Barre oblique inverse isolée",
    "msg.naming.unknown_escape": ("Échappement inconnu \\{char} (utiliser \\{{ \\}} \\# ou \\\\)"),
    "msg.naming.unmatched_brace": "« }} » en trop (écrire \\}} ou }}}} pour une accolade seule)",
    "msg.naming.unclosed_brace": "« {{ » non fermée",
    "msg.naming.nested_brace": "« {{ » imbriquée (écrire \\{{ pour une accolade seule)",
    "msg.naming.no_date": "Aucune date disponible",
    "msg.naming.unknown_column": "Colonne CSV inconnue {column!r} (disponibles : {available})",
    "msg.naming.missing_field": "Pas de valeur pour le champ {name!r} (disponibles : {available})",
    "msg.naming.empty_field": "Champ {label!r} vide",
    "msg.naming.not_a_number": "Le format {format!r} demande un nombre, reçu {value!r}",
    "msg.naming.no_free_number": "Aucun numéro libre en {ceiling} essais pour {base!r}",
    "msg.naming.transform_empty": "Le texte à remplacer est vide",
    "msg.naming.transform_scope": "Portée de remplacement inconnue {scope!r}",
    "msg.naming.pattern_too_long": "Motif de plus de {max} caractères",
    "msg.naming.invalid_regex": "Expression régulière non valide : {error}",
    "msg.naming.invalid_replacement": "Remplacement non valide : {error}",
    "msg.naming.forbidden_characters": "Caractères interdits : {characters}",
    "msg.naming.reserved_name": "Nom réservé par Windows : {name}",
    "msg.naming.trailing_dot_or_space": "Le nom ne doit pas finir par un point ou une espace",
    "msg.naming.too_many_bytes": "Nom de {size} octets en UTF-8 (maximum {max})",
    "msg.naming.duplicate": "Nom déjà utilisé (à la casse près) : {name}",
    # --- Settings values ---
    "msg.value.unsupported_schema": "version de format non prise en charge {version}",
    "msg.value.folder_name": "nom de dossier non valide : {name!r}",
    "msg.value.one_of": "doit valoir l'une de ces valeurs : {choices}",
    "msg.value.one_of_got": "doit valoir l'une de ces valeurs : {choices} (reçu {value!r})",
    "msg.value.within": "doit être entre {low} et {high}",
    "msg.value.zero_or_within": "doit valoir 0 ou être entre {low} et {high}",
    "msg.value.at_least": "doit valoir au moins {low}",
    "msg.value.false_when_mode": "doit être désactivé en mode {mode!r}",
    "msg.value.true_when_mode": "doit être activé en mode {mode!r}",
    "msg.value.value_when_mode": "doit valoir {value!r} en mode {mode!r}",
    "msg.value.simple_no_exports": "tous les exports doivent être désactivés en mode 'simple'",
    "msg.book.idno_required": "une campagne Livre est nommée par la cote : {value!r}",
    "msg.book.no_exports": "tous les exports doivent être désactivés en mode 'book'",
    "msg.campaign.exists": "Une campagne existe déjà dans {folder}. Choisissez un autre nom.",
    "msg.book.cote_resumed": "Cote déjà commencée sous « {cote} » : même registre.",
    "msg.book.cote_near": "Proche de « {other} », déjà commencée.",
    "msg.book.cote_close": "Cote « {cote} » proche de « {other} » : sans risque, noms distincts.",
    "msg.book.cote_same_name": (
        "Cote refusée : même nom de fichier que « {other} ». Tapez une cote différente."
    ),
    "msg.book.renaming": "Renommage inachevé : gardez la cote pour l'instant.",
    "msg.book.cote_mixed": (
        "Cote refusée : ses noms se mêleraient à ceux de « {other} ». Ajoutez « bis », par exemple."
    ),
    "msg.book.cote_unusable": "Cote refusée : ajoutez des lettres ou des chiffres.",
    "msg.book.cote_too_long": "Cote refusée : raccourcissez-la à {max} caractères au plus.",
    "msg.book.cote_invisible": "Cote refusée : caractère invisible. Retapez-la.",
    "msg.value.master_exports": (
        "les exports TIFF et JPEG master doivent être activés en mode 'master'"
    ),
    "msg.value.not_empty": "ne doit pas être vide",
    "msg.value.suffixes_not_empty": "les suffixes ne doivent pas être vides",
    "msg.value.extension_dot": "l'extension doit commencer par '.' : {extension!r}",
    "msg.value.suffix_is_raw": "{suffix!r} est une extension RAW : les photos seraient cachées",
    "msg.value.thresholds_order": (
        "reliable_threshold doit dépasser review_threshold, les deux entre 0 et 1"
    ),
    "msg.value.dimensions": "chaque dimension doit être entre 512 et 20000",
    "msg.value.path_separators": (
        "ne doit contenir ni séparateur de chemin ni caractère de contrôle"
    ),
    "msg.value.four_multipliers": "doit avoir exactement 4 multiplicateurs [R, G1, B, G2]",
    "msg.value.multiplier_range": "chaque multiplicateur doit être entre 0,1 et 10",
    "msg.value.needs_idno": "demande des noms tirés d'un idno (naming.source 'idno')",
    "msg.value.series_name": (
        "donne {name!r} pour l'idno {idno!r}, un nom que le compteur peut produire"
    ),
    "msg.value.chart_name": (
        "donne {name!r} pour l'idno {idno!r}, le nom de la charte (changez naming.chart_template)"
    ),
    "msg.value.managed_column": "ne doit pas être une colonne réservée : {columns}",
    "msg.value.type": "doit être de type {kind}",
    "msg.value.type_got": "doit être de type {kind} : {value!r}",
    "msg.value.regex_too_long": "ne doit pas dépasser {max} caractères",
    "msg.value.only_idno_field": "seul le champ {{idno}} est permis, trouvé : {fields}",
    "msg.value.contains_idno": "doit contenir {{idno}}",
    "msg.value.one_counter": "doit contenir un seul compteur (#)",
    "msg.value.no_counter": "ne doit contenir aucun compteur (#)",
    "msg.value.list": "doit être une liste",
    "msg.value.object": "doit être un objet",
    "msg.value.string_list": "doit être une liste de textes",
    "msg.value.map_objects": "doit associer des noms de fichiers à des objets",
    "msg.value.invalid_json": "JSON non valide : {error}",
    "msg.value.top_level": "le contenu doit être un objet JSON",
    "msg.value.missing_field": "champ obligatoire absent : {error}",
    "msg.value.malformed_section": "section mal formée : {error}",
    "msg.value.newer_version": (
        "écrit par une version plus récente de ScanAssistant (format {found}, cette version lit "
        "jusqu'à {supported}) : mettez l'application à jour"
    ),
    "msg.config.rule": "{key} {rule}",
    "msg.config.disk_order": "Le seuil critique doit être inférieur au seuil d'alerte disque",
    # --- Stitching: keys ---
    "shortcuts_window.stitching": "Post-traitement, étape Image",
    "shortcuts_window.stitching_fit": "Image entière",
    "shortcuts_window.stitching_full_size": "Afficher à 100 %",
    "shortcuts_window.stitching_zoom": "Zoom",
    "shortcuts_window.stitching_pan": "Déplacer l'image",
    "shortcuts_window.stitching_rotate": "Pivoter de 90°",
    "shortcuts_window.stitching_straighten": "Redresser (Maj : 10 fois plus vite)",
    "shortcuts_window.stitching_grid": "Grille de cadrage suivante",
    "shortcuts_window.stitching_line": "Redresser le long d'un trait",
    "shortcuts_window.stitching_save": "Enregistrer",
    "shortcuts_window.stitching_cancel": "Annuler",
    "shortcuts_window.keys_wheel": "Molette",
    "shortcuts_window.keys_right_drag": "Glisser au bouton droit",
    # --- Application modes ---
    "menu.mode": "Mode",
    "menu.mode_capture": "Prise de vue",
    "menu.mode_postprocessing": "Post-traitement",
    "mode.switch_refused": "Arrêtez la prise de vue pour passer en post-traitement",
    "postprocessing.tools": "Outils",
    "tool.stitching": "Assemblage",
    "stitching.step_views": "Vues",
    "stitching.step_stitching": "Assemblage",
    "stitching.step_image": "Image",
    "stitching.open_image": "Ouvrir un assemblage…",
    "stitching.open_file": "Fichier TIFF…",
    "stitching.open_folder": "Dossier de travail…",
    "stitching.open_file_title": "Ouvrir un assemblage",
    "stitching.open_folder_title": "Ouvrir un dossier de travail",
    "stitching.open_failed": "Impossible d'ouvrir {name} : {error}",
    "msg.stitch.no_render": "aucun {file} dans {name}",
    "msg.stitch.no_master": "image maître introuvable : {name}",
    "msg.stitch.not_openable": "ni une image TIFF ni un dossier de travail : {name}",
    "msg.stitch.not_tiled": "le TIFF n'est pas tuilé",
    # --- Stitching: Image step ---
    "image.layer_seams": "Jointures",
    "image.fit": "Ajuster",
    "image.zoom_100": "100 %",
    "image.hint": (
        "Glisser un côté ou un coin : recadrer · Bouton droit le long d'un bord : redresser"
    ),
    "image.megapixels": "{value} Mpx",
    "image.pixels": "{width} × {height} px",
    "image.real_size_cm": "{width} × {height} cm",
    "image.real_size_mm": "{width} × {height} mm",
    "image.views_stitched": "{count} vues assemblées",
    "image.views_stitched_aside": "{count} vues assemblées, {aside} écartées",
    "image.rotate": "Pivoter",
    "image.rotate_left": "90° à gauche",
    "image.rotate_right": "90° à droite",
    "image.straighten": "Redresser",
    "image.grid": "Grille",
    "image.grid_none": "Aucune",
    "image.grid_5": "5 × 5",
    "image.grid_10": "10 × 10",
    "image.equal_margins": "Marges égales",
    "image.margin_off": "non",
    "image.margin_px": "{px} px",
    "image.margin_px_mm": "{px} px · {mm} mm",
    "image.edges": "Bords",
    "image.edges_crop": "Recadrer",
    "image.edges_keep": "Garder les bords",
    "image.alignment_good": "Alignement bon",
    "image.alignment_check": "Alignement à vérifier",
    "image.alignment_poor": "Alignement mauvais",
    "image.seams_one": "1 jointure à vérifier",
    "image.seams_many": "{count} jointures à vérifier",
    "image.seam_link": "Jointure {a} / {b}",
    "image.line_horizontal": "{angle} à l'horizontale",
    "image.line_vertical": "{angle} à la verticale",
    "image.focus_softer_top_left": "Netteté moindre en haut à gauche de chaque vue",
    "image.focus_softer_top_right": "Netteté moindre en haut à droite de chaque vue",
    "image.focus_softer_bottom_left": "Netteté moindre en bas à gauche de chaque vue",
    "image.focus_softer_bottom_right": "Netteté moindre en bas à droite de chaque vue",
    "image.report": "Fiche",
    "image.report_back": "Image",
    "image.report_title": "Fiche de traitement · {name}",
    "image.report_error": "Fiche illisible : {error}",
    "image.save": "Enregistrer",
    "image.save_exists": "{name} existe déjà",
    "image.save_as": "Enregistrer sous {name}",
    "image.replace": "Remplacer",
    "image.cancel": "Annuler",
    "image.saving": "Enregistrement · {percent} %",
    "image.saved": "{name} enregistré",
    "image.save_failed": "Non enregistré : {error}. L'image maître est inchangée.",
    "image.save_cancelled": "Enregistrement annulé. Rien n'a été écrit.",
    "image.tile_error": "Une partie de l'image est illisible : {error}",
    # --- Stitching: Views step ---
    "views.open_folder": "Ouvrir un dossier…",
    "views.open_folder_title": "Ouvrir un dossier de vues",
    "views.hint": "Ouvrez un dossier de vues, ou déposez-le ici",
    "views.empty": "Aucune vue dans ce dossier",
    "views.reading": "Lecture des aperçus · {done} / {total}",
    "views.read": "{total} aperçus lus",
    "views.none": "Aucun dossier",
    "views.count": "{count} vues",
    "views.count_one": "1 vue",
    "views.same_settings": "Mêmes réglages sur toutes les vues",
    "views.gap": "{name} : différent sur {count} vues",
    "views.gap_exposure": "Vitesse",
    "views.gap_aperture": "Ouverture",
    "views.gap_iso": "ISO",
    "views.gap_focal_length": "Focale",
    "views.gap_lens": "Objectif",
    "views.gap_camera": "Appareil",
    "views.gap_white_balance_mode": "Mode de balance des blancs",
    "views.gap_camera_white_balance": "Balance des blancs",
    "views.wb_ignored": "Ignoré : l'assemblage règle toutes les vues sur la même balance.",
    "views.unreadable": "{count} fichiers illisibles",
    "views.output": "Sortie",
    "views.output_change": "Changer…",
    "views.output_title": "Choisir le dossier de sortie",
    "views.output_inside": "La sortie ne peut pas être dans le dossier des vues.",
    "views.output_unwritable": "Écriture impossible dans le dossier de sortie. Changez-le.",
    "views.grid": "Grille (facultatif)",
    "views.grid_rows": "Lignes",
    "views.grid_cols": "Colonnes",
    "views.order_rows": "Lignes, même sens",
    "views.order_serpentine_rows": "Lignes, sens alterné",
    "views.order_columns": "Colonnes, même sens",
    "views.order_serpentine_columns": "Colonnes, sens alterné",
    "views.grid_note": "Trouvée d'après les vues. La saisie n'est qu'une indication.",
    "views.stitch": "Assembler",
    "views.running": "Assemblage en cours",
    # --- Stitching: Stitching step ---
    "stitch.step_read": "Lecture des vues",
    "stitch.step_overlaps": "Recherche des recouvrements",
    "stitch.step_placing": "Placement des vues",
    "stitch.step_aligning": "Alignement",
    "stitch.step_developing": "Développement des vues",
    "stitch.step_rendering": "Rendu",
    "stitch.step_levels": "Niveaux d'aperçu",
    "stitch.title": "Assemblage de {kept} vues sur {total}",
    "stitch.title_total": "Assemblage de {total} vues",
    "stitch.detail_views": "{count} vues",
    "stitch.detail_progress": "{done} sur {total}",
    "stitch.detail_overlaps": "{count} recouvrements",
    "stitch.detail_grid": "grille {rows} × {cols}",
    "stitch.detail_aside": "{count} écartées",
    "stitch.detail_bands": "{done} bandes sur {total}",
    "stitch.detail_balanced": "exposition équilibrée",
    "stitch.reused": "repris",
    "stitch.eta": "encore {time} environ",
    "stitch.seconds": "{n} s",
    "stitch.minutes": "{n} min",
    "stitch.minutes_seconds": "{m} min {s:02d} s",
    "stitch.hours_minutes": "{h} h {m:02d} min",
    "stitch.starting": "Démarrage",
    "stitch.stopping": "Arrêt…",
    "stitch.cancel": "Annuler",
    "stitch.resume": "Reprendre",
    "stitch.place": "Placer",
    "stitch.aside_duplicate": "doublon",
    "stitch.aside_blank": "vide",
    "stitch.aside_saturated": "saturée",
    "stitch.aside_unlinked": "non reliée",
    "stitch.aside_unreadable": "illisible",
    "stitch.aside_left_out": "écartée",
    "stitch.range": "{first} à {last}",
    "stitch.unplaced_no_overlap": "aucun recouvrement avec les autres",
    "stitch.unplaced_no_correlation": "aucune correspondance fiable",
    "stitch.unplaced_no_hint": "aucune position de départ",
    "stitch.unplaced_no_image": "image manquante",
    "stitch.unplaced_not_requested": "non placée",
    "stitch.place_manually": "Placer à la main",
    "stitch.leave_out": "Écarter",
    "stitch.placing_hint": "Glissez les vues sur la mosaïque · Entrée : placer · Échap : écarter",
    "stitch.fact_grid": "Grille",
    "stitch.fact_declared": "Saisie",
    "stitch.fact_overlaps": "Recouvrements",
    "stitch.fact_model": "Modèle",
    "stitch.fact_size": "Taille finale",
    "stitch.grid_value": "{rows} × {cols} · {order}",
    "stitch.order_rows": "en lignes",
    "stitch.order_serpentine_rows": "lignes alternées",
    "stitch.order_columns": "en colonnes",
    "stitch.order_serpentine_columns": "colonnes alternées",
    "stitch.order_free": "ordre libre",
    "stitch.overlaps_value": "{count} trouvés",
    "stitch.model_translation": "Translation",
    "stitch.model_similarity": "Similitude",
    "stitch.model_affine": "Affine",
    "stitch.model_homography": "Homographie",
    "stitch.fit_good": "précis",
    "stitch.fit_check": "approximatif",
    "stitch.fit_bad": "mauvais",
    "stitch.fit_px": "{rms} px",
    "stitch.size_value": "environ {mpx} Mpx",
    "stitch.stopped": "Arrêté à l'étape « {step} ». Travail conservé.",
    "stitch.failed": "Arrêt à l'étape « {step} » : {error}. Vues inchangées, travail conservé.",
    "stitch.status_step": "Assemblage · {step}",
    "stitch.status_done": "{name} assemblé",
    "stitch.deliverables_failed": (
        "Image écrite, mais ni sa fiche ni son projet : {error}. "
        "Voir le journal du dossier de travail."
    ),
    "stitch.status_stopped": "Assemblage arrêté. Le travail fait est conservé.",
}


def _typography(text: str) -> str:
    """Non-breaking spaces before : ; ! ? % and inside « », curly apostrophes."""
    text = re.sub(r" (?=[:;!?%»])", "\u00a0", text)
    text = text.replace("« ", "«\u00a0")
    # An apostrophe between letters only: quoted values keep their straight quotes.
    return re.sub(r"(?<=[A-Za-zÀ-ÿ])'(?=[A-Za-zÀ-ÿ])", "’", text)


STRINGS: dict[str, str] = {key: _typography(text) for key, text in _STRINGS.items()}
