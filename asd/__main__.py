"""Ligne de commande : python3 -m asd {show,set,check,build,project} ..."""

from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Sequence

from . import AsdFile, AudioSource, ClipSettings, LiveSet, SampleAnalysis, build_clip, create_project


def describe(document: AsdFile) -> dict:
    """Résumé exploitable d'un .asd, sérialisable en JSON."""
    analysis = SampleAnalysis(document)
    summary = {
        "analyse": {
            "echantillons": analysis.frames,
            "canaux": analysis.channels,
            "tempo_estime": analysis.estimated_bpm,
            "transitoires": [position for position, _ in analysis.onsets],
        },
        "clip": None,
    }
    if document.header.has_clip_settings:
        clip = ClipSettings(document)
        summary["clip"] = {
            "debut_s": clip.start,
            "fin_s": clip.end,
            "boucle_s": clip.loop,
            "warp": clip.is_warped,
            "tempo": clip.tempo,
            "mode_warp": clip.warp_mode,
            "warp_markers": [asdict(marker) for marker in clip.warp_markers],
            "gain_db": clip.gain_db if math.isfinite(clip.gain_db) else None,
            "transposition": clip.transpose,
        }
    return summary


def show(args: argparse.Namespace) -> None:
    summary = describe(AsdFile.load(args.file))
    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return
    analysis, clip = summary["analyse"], summary["clip"]
    print(args.file.name)
    print(
        f"  analyse : {analysis['echantillons']} échantillons, {analysis['canaux']} canaux, "
        f"{len(analysis['transitoires'])} transitoires, tempo estimé {analysis['tempo_estime']:.2f} BPM"
    )
    if clip is None:
        print("  clip    : aucun réglage par défaut enregistré")
        return
    loop = "non" if clip["boucle_s"] is None else "{:.3f} s -> {:.3f} s".format(*clip["boucle_s"])
    warp = f"{clip['tempo']:.2f} BPM ({clip['mode_warp']})" if clip["warp"] else "non"
    print(f"  clip    : début {clip['debut_s']:.3f} s, fin {clip['fin_s']:.3f} s, boucle {loop}, warp {warp}")
    gain = "-inf" if clip["gain_db"] is None else f"{clip['gain_db']:.1f}"
    print(f"  réglages: gain {gain} dB, transposition {clip['transposition']:+g} demi-tons")


def edit(args: argparse.Namespace) -> None:
    document = AsdFile.load(args.file)
    clip = ClipSettings(document)
    if args.no_warp:
        clip.disable_warp()
    if args.tempo is not None:
        clip.set_tempo(args.tempo)
    if args.no_loop:
        clip.disable_loop()
    if args.start is not None or args.end is not None:
        clip.set_region(args.start, args.end)
    if args.loop is not None:
        clip.set_loop(*args.loop)
    if args.gain is not None:
        clip.set_gain_db(args.gain)
    if args.transpose is not None:
        clip.set_transpose(args.transpose)

    target = args.output or args.file
    if target.exists():
        back_up(target)
    document.save(target)
    print(f"écrit : {target}")


def back_up(path: Path) -> None:
    """Conserve l'original de Live ; une sauvegarde existante n'est jamais écrasée."""
    backup = path.with_name(f"{path.name}.bak")
    if not backup.exists():
        shutil.copy2(path, backup)
        print(f"sauvegarde : {backup}")


def check(args: argparse.Namespace) -> None:
    paths = asd_files(args.path)
    failures = 0
    for path in paths:
        try:
            AsdFile.load(path)
        except ValueError as error:
            failures += 1
            print(f"ÉCHEC {path} : {error}")
    print(f"{len(paths) - failures}/{len(paths)} fichiers lus et réécrits à l'identique")
    if failures:
        raise SystemExit(1)


def asd_files(path: Path) -> list[Path]:
    """Le fichier donné, ou tous les .asd du dossier. N'en trouver aucun est une erreur, jamais un succès."""
    paths = [path] if path.is_file() else sorted(path.rglob("*.asd"))
    if not paths:
        raise FileNotFoundError(f"aucun .asd trouvé : {path}")
    return paths


def build(args: argparse.Namespace) -> None:
    if args.output.suffix != ".als":
        raise ValueError("le fichier de sortie doit porter l'extension .als")
    live_set = LiveSet.load(args.base) if args.base else LiveSet.empty()
    sources = [AudioSource.read(path) for path in audio_paths(args)]
    directory = args.output.resolve().parent
    live_set.append_clips([build_clip(source, directory) for source in sources])
    live_set.save(args.output)
    print(f"écrit : {args.output} ({len(sources)} clips ajoutés)")


def project(args: argparse.Namespace) -> None:
    paths = audio_paths(args)
    print(f"écrit : {create_project(args.name, paths, args.into)} ({len(paths)} clips)")


def audio_paths(args: argparse.Namespace) -> list[Path]:
    """Chemins audio demandés, sans les lignes vides d'une éventuelle @liste."""
    return [Path(name) for name in args.audio if name.strip()]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="asd", description="Lire et modifier les .asd, créer des Sets et des projets")
    commands = parser.add_subparsers(required=True)

    show_parser = commands.add_parser("show", help="afficher le contenu d'un fichier")
    show_parser.add_argument("file", type=Path)
    show_parser.add_argument("--json", action="store_true", help="sortie JSON détaillée (transitoires, warp markers)")
    show_parser.set_defaults(run=show)

    set_parser = commands.add_parser("set", help="modifier les réglages de clip (positions en secondes)")
    set_parser.add_argument("file", type=Path)
    set_parser.add_argument("-o", "--output", type=Path, help="écrire ailleurs que dans le fichier source")
    set_parser.add_argument("--start", type=float, help="début de lecture")
    set_parser.add_argument("--end", type=float, help="fin de lecture")
    set_parser.add_argument("--gain", type=float, help="gain en dB")
    set_parser.add_argument("--transpose", type=float, help="demi-tons (ex. -1.5)")
    loop = set_parser.add_mutually_exclusive_group()
    loop.add_argument("--loop", type=float, nargs=2, metavar=("DEBUT", "FIN"))
    loop.add_argument("--no-loop", action="store_true")
    warp = set_parser.add_mutually_exclusive_group()
    warp.add_argument("--tempo", type=float, help="active le warp à ce tempo constant")
    warp.add_argument("--no-warp", action="store_true")
    set_parser.set_defaults(run=edit)

    check_parser = commands.add_parser("check", help="contrôler un .asd, ou tous ceux d'un dossier")
    check_parser.add_argument("path", type=Path, help="fichier .asd ou dossier")
    check_parser.set_defaults(run=check)

    build_command = commands.add_parser(
        "build", help="créer un Set à partir de fichiers audio", fromfile_prefix_chars="@"
    )
    build_command.add_argument("output", type=Path, help="Set à créer (.als)")
    build_command.add_argument("audio", nargs="+", help="fichiers audio, ou @liste.txt (un chemin par ligne)")
    build_command.add_argument("--base", type=Path, help="Set existant à compléter, laissé intact (défaut : Set vide)")
    build_command.set_defaults(run=build)

    project_command = commands.add_parser(
        "project", help="créer un dossier de projet complet, samples copiés", fromfile_prefix_chars="@"
    )
    project_command.add_argument("name", help="nom du Set")
    project_command.add_argument("audio", nargs="*", help="fichiers audio, ou @liste.txt (un chemin par ligne)")
    project_command.add_argument("--into", type=Path, default=Path("."), help="dossier parent (défaut : dossier courant)")
    project_command.set_defaults(run=project)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.run(args)
    except (OSError, ValueError) as error:
        print(f"erreur : {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
