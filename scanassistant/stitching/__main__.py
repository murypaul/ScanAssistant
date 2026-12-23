"""Ligne de commande : `analyse` (analyse seule), `align` (analyse, reprise sans recalcul, puis
ajustement global), `render` (analyse, alignement, puis image maître, avec sa fiche de traitement
et son projet rejouable) :
`python -m scanassistant.stitching render <dossier> --work <dossier> --out <fichier.tif>`, et
`replay` (régénère l'image maître d'un projet, sans réanalyse) :
`python -m scanassistant.stitching replay <projet.json> --out <fichier.tif>`."""

from __future__ import annotations

import argparse
import sys
from dataclasses import fields
from pathlib import Path

from scanassistant.core.longtask import (
    Cancelled,
    Heartbeat,
    StageFinished,
    StageStarted,
    TaskError,
    TaskEvent,
)
from scanassistant.journal.journal import Journal
from scanassistant.stitching.align import ALIGN_FILE, align, load_alignment
from scanassistant.stitching.deliverables import write_deliverables
from scanassistant.stitching.job import output_inside_views
from scanassistant.stitching.params import AlignParams, AnalysisParams, RenderParams
from scanassistant.stitching.pipeline import RESULT_FILE, analyse, load_result
from scanassistant.stitching.progress import (
    AdjustIteration,
    BandRendered,
    PhotometryEstimated,
)
from scanassistant.stitching.project import ProjectError, load_project, replay
from scanassistant.stitching.render import RENDER_FILE, render
from scanassistant.stitching.report import alignment_text, render_text, summary_text
from scanassistant.utils.atomic import atomic_write_text


def _parse_value(name: str, text: str, cls: type = AnalysisParams) -> object:
    """Valeur d'un paramètre scalaire (entier, réel ou booléen) d'après le type de son défaut."""
    default = getattr(cls(), name, None)
    if default is None and name not in {f.name for f in fields(cls)}:
        raise KeyError(f"unknown parameter {name!r}")
    if isinstance(default, bool):
        return text.lower() in {"1", "true", "yes"}
    if isinstance(default, int):
        return int(text)
    if isinstance(default, str):
        return text
    if isinstance(default, float) or default is None:
        return float(text) if "." in text or "e" in text.lower() else int(text)
    raise ValueError(f"{name} cannot be set from the command line")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scanassistant.stitching")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser(
        "analyse", help="find neighbours, grid and set-aside views of a folder of views"
    )
    run.add_argument("folder", type=Path, help="folder of views (never written to)")
    run.add_argument(
        "--work", type=Path, required=True, help="work folder, outside the views folder"
    )
    run.add_argument(
        "--workers", type=int, default=None, help="parallel processes (default: from memory)"
    )
    run.add_argument("--min-links", type=int, default=None, help="matches needed to link two views")
    run.add_argument("--no-refine", action="store_true", help="skip the sub-pixel refinement")
    run.add_argument(
        "--set", action="append", default=[], metavar="NAME=VALUE", help="any numeric parameter"
    )
    run.add_argument("--quiet", action="store_true")
    al = sub.add_parser(
        "align", help="analyse (resumed if already done), then adjust all views together"
    )
    al.add_argument("folder", type=Path, help="folder of views (never written to)")
    al.add_argument(
        "--work", type=Path, required=True, help="work folder, outside the views folder"
    )
    al.add_argument("--workers", type=int, default=None)
    al.add_argument(
        "--reuse-analysis", action="store_true", help="read analysis.json, skip analysis"
    )
    al.add_argument(
        "--model", choices=["auto", "similarity", "affine", "homography"], default="auto"
    )
    al.add_argument(
        "--px-per-mm", type=float, default=None, help="declared scale of the master image"
    )
    al.add_argument(
        "--place",
        action="append",
        default=[],
        metavar="VIEW=X,Y",
        help="centre of an unlinked view in master pixels of the previous alignment",
    )
    al.add_argument(
        "--set", action="append", default=[], metavar="NAME=VALUE", help="analysis parameter"
    )
    al.add_argument(
        "--align-set", action="append", default=[], metavar="NAME=VALUE", help="alignment parameter"
    )
    al.add_argument("--quiet", action="store_true")
    rd = sub.add_parser(
        "render", help="analyse, align (both resumed if already done), then render the master image"
    )
    rd.add_argument("folder", type=Path, help="folder of views (never written to)")
    rd.add_argument(
        "--work", type=Path, required=True, help="work folder, outside the views folder"
    )
    rd.add_argument("--out", type=Path, required=True, help="master TIFF to write")
    rd.add_argument(
        "--workers", type=int, default=None, help="threads and processes (default: memory)"
    )
    rd.add_argument("--band", type=int, default=None, help="block and band height in pixels")
    rd.add_argument(
        "--memory-gib", type=float, default=None, help="optional memory ceiling (default: none)"
    )
    rd.add_argument("--field-view", default=None, help="view id of a flat-field view")
    rd.add_argument("--field-mode", choices=["check", "apply"], default="check")
    rd.add_argument(
        "--model", choices=["auto", "similarity", "affine", "homography"], default="auto"
    )
    rd.add_argument("--px-per-mm", type=float, default=None)
    rd.add_argument(
        "--set", action="append", default=[], metavar="NAME=VALUE", help="analysis parameter"
    )
    rd.add_argument(
        "--align-set", action="append", default=[], metavar="NAME=VALUE", help="alignment parameter"
    )
    rd.add_argument(
        "--render-set", action="append", default=[], metavar="NAME=VALUE", help="render parameter"
    )
    rd.add_argument("--quiet", action="store_true")
    rp = sub.add_parser(
        "replay",
        help="regenerate the master image of a project (no analysis, no adjustment), checking "
        "the source views by SHA-256",
    )
    rp.add_argument("project", type=Path, help="<name>_project.json written next to a master image")
    rp.add_argument("--out", type=Path, required=True, help="master TIFF to write")
    rp.add_argument(
        "--folder", type=Path, default=None, help="views folder (default: the one in the project)"
    )
    rp.add_argument(
        "--work", type=Path, default=None, help="work folder (default: temporary, removed)"
    )
    rp.add_argument("--workers", type=int, default=None)
    rp.add_argument("--band", type=int, default=None, help="block and band height in pixels")
    rp.add_argument("--memory-gib", type=float, default=None)
    rp.add_argument("--overwrite", action="store_true", help="replace an existing output file")
    rp.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "align":
        return _align_command(args)
    if args.command == "render":
        return _render_command(args)
    if args.command == "replay":
        return _replay_command(args)

    changes: dict[str, object] = {"workers": args.workers, "refine": not args.no_refine}
    if args.min_links is not None:
        changes["link_min_inliers"] = args.min_links
    try:
        for item in args.set:
            name, _, text = item.partition("=")
            changes[name] = _parse_value(name, text)
        params = AnalysisParams(**changes)  # type: ignore[arg-type]
    except (KeyError, ValueError) as exc:
        print(f"Error: bad --set: {exc}", file=sys.stderr)
        return 2

    def show(event: TaskEvent) -> None:
        if args.quiet:
            return
        if isinstance(event, StageStarted):
            print(f"[{event.stage}] {event.total}", file=sys.stderr, flush=True)
        elif isinstance(event, Heartbeat):
            eta = f", about {event.eta_s:.0f}s left" if event.eta_s is not None else ""
            print(f"[{event.stage}] {event.done}/{event.total}{eta}", file=sys.stderr, flush=True)
        elif isinstance(event, StageFinished):
            print(f"[{event.stage}] done in {event.seconds:.0f}s", file=sys.stderr, flush=True)
        elif isinstance(event, TaskError):
            print(
                f"[{event.stage}] error {event.item}: {event.message}", file=sys.stderr, flush=True
            )

    try:
        result = analyse(args.folder, args.work, params, on_event=show)
    except Cancelled:
        print("Cancelled: the work done is kept; run the same command to resume.", file=sys.stderr)
        return 130
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - déjà journalisée par l'analyse
        print(f"Error: {type(exc).__name__}: {exc} (see {args.work}/LOGS)", file=sys.stderr)
        return 1
    text = summary_text(result)
    atomic_write_text(args.work / "summary.txt", text + "\n")
    print(text)
    print(f"\nFull result: {args.work / RESULT_FILE}")
    return 0


def _printer(quiet: bool):  # noqa: ANN202
    def show(event: TaskEvent) -> None:
        if quiet:
            return
        if isinstance(event, StageStarted):
            print(f"[{event.stage}] {event.total}", file=sys.stderr, flush=True)
        elif isinstance(event, Heartbeat):
            eta = f", about {event.eta_s:.0f}s left" if event.eta_s is not None else ""
            print(f"[{event.stage}] {event.done}/{event.total}{eta}", file=sys.stderr, flush=True)
        elif isinstance(event, PhotometryEstimated):
            print(
                f"[photometry] {event.n_pairs} pairs, corner {event.corner_pct[1]:.1f} %, "
                f"pair gap median {event.pair_median_pct:.2f} %",
                file=sys.stderr,
                flush=True,
            )
        elif isinstance(event, BandRendered):
            eta = f", about {event.eta_s:.0f}s left" if event.eta_s is not None else ""
            print(
                f"[render] band {event.index + 1}/{event.n_bands}{eta}", file=sys.stderr, flush=True
            )
        elif isinstance(event, AdjustIteration):
            print(
                f"[adjust] {event.model} iteration {event.iteration}", file=sys.stderr, flush=True
            )
        elif isinstance(event, StageFinished):
            print(f"[{event.stage}] done in {event.seconds:.0f}s", file=sys.stderr, flush=True)
        elif isinstance(event, TaskError):
            print(
                f"[{event.stage}] error {event.item}: {event.message}", file=sys.stderr, flush=True
            )

    return show


def _build(cls: type, items: list[str], base: dict[str, object]) -> object:
    changes = dict(base)
    for item in items:
        name, _, text = item.partition("=")
        changes[name] = _parse_value(name, text, cls)
    return cls(**changes)


def _align_command(args: argparse.Namespace) -> int:
    try:
        analysis_params = _build(AnalysisParams, args.set, {"workers": args.workers})
        align_params = _build(
            AlignParams, args.align_set, {"model": args.model, "px_per_mm": args.px_per_mm}
        )
        manual = {}
        for item in args.place:
            name, _, text = item.partition("=")
            x, _, y = text.partition(",")
            manual[name] = (float(x), float(y))
    except (KeyError, ValueError) as exc:
        print(f"Error: bad option: {exc}", file=sys.stderr)
        return 2
    show = _printer(args.quiet)
    previous = None
    try:
        if manual:
            previous = load_alignment(args.work)
        if args.reuse_analysis and (args.work / RESULT_FILE).is_file():
            analysis = load_result(args.work)
        else:
            analysis = analyse(args.folder, args.work, analysis_params, on_event=show)  # type: ignore[arg-type]
            atomic_write_text(args.work / "summary.txt", summary_text(analysis) + "\n")
        result = align(
            analysis,
            args.work,
            align_params,
            manual=manual or None,
            previous=previous,  # type: ignore[arg-type]
            on_event=show,
        )
    except Cancelled:
        print("Cancelled: the work done is kept; run the same command to resume.", file=sys.stderr)
        return 130
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - déjà journalisée
        print(f"Error: {type(exc).__name__}: {exc} (see {args.work}/LOGS)", file=sys.stderr)
        return 1
    text = alignment_text(result)
    atomic_write_text(args.work / "alignment_summary.txt", text + "\n")
    print(text)
    print(f"\nFull result: {args.work / ALIGN_FILE}")
    return 0


def _render_command(args: argparse.Namespace) -> int:
    try:
        analysis_params = _build(AnalysisParams, args.set, {"workers": args.workers})
        align_params = _build(
            AlignParams, args.align_set, {"model": args.model, "px_per_mm": args.px_per_mm}
        )
        render_params = _build(
            RenderParams,
            args.render_set,
            {
                "workers": args.workers,
                "band_px": args.band,
                "memory_target_gib": args.memory_gib,
                "field_view": args.field_view,
                "field_mode": args.field_mode,
            },
        )
    except (KeyError, ValueError) as exc:
        print(f"Error: bad option: {exc}", file=sys.stderr)
        return 2
    if output_inside_views(args.folder, args.out.parent):
        print(
            f"Error: the master image must not be written in the views folder: {args.out}",
            file=sys.stderr,
        )
        return 2
    show = _printer(args.quiet)
    try:
        analysis = analyse(args.folder, args.work, analysis_params, on_event=show)  # type: ignore[arg-type]
        alignment = align(analysis, args.work, align_params, on_event=show)  # type: ignore[arg-type]
        result = render(
            analysis,
            alignment,
            args.work,
            args.out,
            render_params,  # type: ignore[arg-type]
            folder=args.folder,
            on_event=show,
        )
    except Cancelled:
        print("Cancelled: the work done is kept; run the same command to resume.", file=sys.stderr)
        return 130
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - déjà journalisée
        print(f"Error: {type(exc).__name__}: {exc} (see {args.work}/LOGS)", file=sys.stderr)
        return 1
    print(render_text(result))
    print(f"\nFull result: {args.work / RENDER_FILE}")
    try:
        delivered = write_deliverables(
            analysis,
            alignment,
            result,
            analysis_params=analysis_params,  # type: ignore[arg-type]
            align_params=align_params,  # type: ignore[arg-type]
            render_params=render_params,  # type: ignore[arg-type]
            journal=Journal(args.work / "LOGS"),
        )
    except Exception as exc:  # noqa: BLE001 - l'image maître est écrite
        print(
            f"Error: master image written, but not its report and project: "
            f"{type(exc).__name__}: {exc} (see {args.work}/LOGS)",
            file=sys.stderr,
        )
        return 1
    print(f"Report: {delivered.report_md}\nProject: {delivered.project}")
    return 0


def _replay_command(args: argparse.Namespace) -> int:
    show = _printer(args.quiet)
    try:
        project = load_project(args.project)
        outcome = replay(
            project,
            args.out,
            folder=args.folder,
            work=args.work,
            workers=args.workers,
            band_px=args.band,
            memory_target_gib=args.memory_gib,
            overwrite=args.overwrite,
            on_event=show,
        )
    except ProjectError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except Cancelled:
        print("Cancelled: nothing was left half written.", file=sys.stderr)
        return 130
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - déjà journalisée par le rendu
        print(f"Error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    for line in outcome.version_differences:
        print(f"Warning: {line}", file=sys.stderr)
    if outcome.identical:
        print(
            f"Identical: {args.out} has the pixels of the original "
            f"(SHA-256 {outcome.expected_sha256})."
        )
        return 0
    print(
        f"Different: the pixels of {args.out} differ from the original "
        f"(expected {outcome.expected_sha256}, got {outcome.render.pixels_sha256}).",
        file=sys.stderr,
    )
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
