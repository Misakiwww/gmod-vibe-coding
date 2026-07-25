#!/usr/bin/env python3
"""mapport - unified CLI for the CS:GO -> GMod BSP porting toolchain.

Subcommands
-----------
    config show              Show resolved config (paths + sources)
    config path              Print the user-global config file path
    config set KEY VALUE     Persist a setting to the user-global config
    config init              Interactive setup of CS:GO + CS:S VPK paths
    info BSP                 Print BSP info / lump table
    convert IN [OUT]         CS:GO BSP v21 -> GMod BSP v20
    pack BSP [-o OUT]        Resolve and pack assets into BSP pakfile
    repack BSP [-o OUT]      Full end-to-end repack of a v20 BSP
    port IN [-o OUT]         Convert v21 BSP and repack in one go

The ``--csgo-vpk`` / ``--css-vpk`` flags override config for one run.
Run ``mapport <subcommand> --help`` for per-command help.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# Make sibling modules importable when this file is run directly.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import mapport_config  # noqa: E402


def _resolve_paths(args, cfg, *, need_css: bool = True) -> tuple[str, str]:
    """Return (csgo_vpk, css_vpk), pulling from CLI flags or config."""
    csgo = getattr(args, "csgo_vpk", None) or cfg.get("csgo_vpk")
    css = getattr(args, "css_vpk", None) or cfg.get("css_vpk")
    if not csgo or not Path(csgo).exists():
        print(
            "Error: CS:GO VPK path not configured or missing.\n"
            "  Run: mapport config init\n"
            "  Or:  mapport config set csgo_vpk <path/to/pak01_dir.vpk>",
            file=sys.stderr,
        )
        sys.exit(2)
    if need_css:
        if not css or not Path(css).exists():
            print(
                "Error: CS:S VPK path not configured or missing.\n"
                "  Run: mapport config init\n"
                "  Or:  mapport config set css_vpk <path/to/cstrike_pak_dir.vpk>",
                file=sys.stderr,
            )
            sys.exit(2)
    return csgo, css or ""


def _default_output_for(input_path: str, suffix: str = "_packed") -> str:
    base, ext = os.path.splitext(input_path)
    return f"{base}{suffix}{ext}"


# ---------------------------------------------------------------------------
# config subcommand
# ---------------------------------------------------------------------------

def cmd_config_show(args) -> None:
    cfg = mapport_config.load_config()
    user_path = mapport_config.user_config_path()
    project_path = mapport_config.find_project_config()
    print(f"User config:    {user_path} {'(exists)' if user_path.is_file() else '(missing)'}")
    if project_path:
        print(f"Project config: {project_path}")
    else:
        print("Project config: (none found in cwd or parents)")
    print()
    print("Resolved settings:")
    if not cfg:
        print("  (empty - run 'mapport config init')")
    for key in mapport_config.CONFIG_KEYS:
        val = cfg.get(key, "")
        env_name = f"{mapport_config.ENV_PREFIX}{key.upper()}"
        source = ""
        if env_name in os.environ:
            source = f"  [from env {env_name}]"
        print(f"  {key:14s} = {val!r}{source}")


def cmd_config_path(args) -> None:
    print(mapport_config.user_config_path())


def cmd_config_set(args) -> None:
    if args.key not in mapport_config.CONFIG_KEYS:
        print(
            f"Error: unknown key {args.key!r}. "
            f"Valid keys: {', '.join(mapport_config.CONFIG_KEYS)}",
            file=sys.stderr,
        )
        sys.exit(2)
    cfg = mapport_config.load_config()
    cfg[args.key] = args.value
    path = mapport_config.save_user_config(cfg)
    print(f"Saved {args.key} = {args.value!r} to {path}")


def _prompt(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        ans = input(f"{label}{suffix}: ").strip()
    except EOFError:
        ans = ""
    return ans or default


def cmd_config_init(args) -> None:
    print("Interactive mapport config setup. Press Enter to keep the current value.\n")
    cfg = mapport_config.load_config()

    csgo = _prompt("CS:GO pak01_dir.vpk", cfg.get("csgo_vpk", ""))
    css = _prompt("CS:S cstrike_pak_dir.vpk", cfg.get("css_vpk", ""))
    gmod = _prompt(
        "GMod maps dir (optional, used as default output dir)",
        cfg.get("gmod_maps_dir", ""),
    )

    new_cfg = {}
    if csgo:
        new_cfg["csgo_vpk"] = csgo
    if css:
        new_cfg["css_vpk"] = css
    if gmod:
        new_cfg["gmod_maps_dir"] = gmod

    if not new_cfg:
        print("No values provided, nothing saved.")
        return

    path = mapport_config.save_user_config(new_cfg)
    print(f"\nWrote {path}")
    for k, v in new_cfg.items():
        ok = "OK" if Path(v).exists() else "MISSING"
        print(f"  {k}: {v}  [{ok}]")


# ---------------------------------------------------------------------------
# info / convert / pack / repack / port
# ---------------------------------------------------------------------------

def cmd_info(args) -> None:
    import bsp_converter
    with open(args.bsp, "rb") as f:
        data = f.read()
    bsp_converter.print_bsp_info(data)


def cmd_convert(args) -> None:
    """Wrap bsp_converter as a v21 -> v20 conversion step."""
    cfg = mapport_config.load_config()

    # Build argv for bsp_converter.main()
    argv = [args.input]
    if args.output:
        argv.append(args.output)
    # Always apply entity fixups for GMod compatibility
    argv.append("--fixup-entities")
    if args.analyze_assets:
        argv.append("--analyze-assets")
    css = args.css_vpk or cfg.get("css_vpk")
    if css:
        argv.extend(["--css-vpk", css])

    saved = sys.argv[:]
    try:
        sys.argv = ["bsp_converter.py", *argv]
        import bsp_converter
        bsp_converter.main()
    finally:
        sys.argv = saved


def cmd_pack(args) -> None:
    """Wrap bsp_asset_packer for the --pack flow."""
    cfg = mapport_config.load_config()
    csgo, css = _resolve_paths(args, cfg, need_css=False)

    argv = [args.bsp, "--csgo-vpk", csgo]
    if css:
        argv.extend(["--css-vpk", css])
    argv.append("--pack")
    if args.output:
        argv.extend(["-o", args.output])

    saved = sys.argv[:]
    try:
        sys.argv = ["bsp_asset_packer.py", *argv]
        import bsp_asset_packer
        bsp_asset_packer.main()
    finally:
        sys.argv = saved


def cmd_repack(args) -> None:
    """End-to-end repack of a v20 BSP."""
    cfg = mapport_config.load_config()
    csgo, css = _resolve_paths(args, cfg, need_css=True)

    output = args.output or _default_output_for(args.bsp, "_repacked")

    import full_repack
    full_repack.repack(args.bsp, output, csgo, css)


def cmd_port(args) -> None:
    """One-shot: convert v21 -> v20, then full repack."""
    cfg = mapport_config.load_config()
    csgo, css = _resolve_paths(args, cfg, need_css=True)

    # Pick output paths
    base, ext = os.path.splitext(args.input)
    v20_path = args.intermediate or f"{base}_v20{ext}"
    final_path = args.output or f"{base}_gmod{ext}"

    # Step 1: convert
    print(f"\n[1/2] Converting {args.input} -> {v20_path}", file=sys.stderr)
    saved = sys.argv[:]
    try:
        sys.argv = [
            "bsp_converter.py", args.input, v20_path,
            "--fixup-entities",
            "--css-vpk", css,
        ]
        import bsp_converter
        bsp_converter.main()
    finally:
        sys.argv = saved

    # Step 2: repack
    print(f"\n[2/2] Repacking {v20_path} -> {final_path}", file=sys.stderr)
    import full_repack
    full_repack.repack(v20_path, final_path, csgo, css)

    if args.cleanup_intermediate and not args.intermediate:
        try:
            os.remove(v20_path)
            print(f"  Removed intermediate {v20_path}", file=sys.stderr)
        except OSError as exc:
            print(f"  Could not remove {v20_path}: {exc}", file=sys.stderr)


# ---------------------------------------------------------------------------
# CLI parser
# ---------------------------------------------------------------------------

TOP_LEVEL_EPILOG = """\
Examples:
  Configure VPK paths once (interactive):
    mapport config init

  Show / change settings:
    mapport config show
    mapport config set csgo_vpk D:/.../csgo/pak01_dir.vpk

  Inspect a BSP:
    mapport info my_map.bsp

  Convert a CS:GO BSP v21 to GMod v20 (with entity fixups):
    mapport convert input.bsp output_v20.bsp

  Pack missing assets into an existing v20 BSP:
    mapport pack output_v20.bsp -o output_packed.bsp

  Full end-to-end repack of a v20 BSP (assets + $envmap + cubemap fix):
    mapport repack output_v20.bsp -o final.bsp

  One-shot CS:GO -> GMod-ready (convert + repack):
    mapport port input.bsp -o final.bsp --cleanup-intermediate

Run `mapport help <command>` or `mapport <command> --help` for details.

Environment variables:
  MAPPORT_CSGO_VPK / MAPPORT_CSS_VPK / MAPPORT_GMOD_MAPS_DIR override
  values from config files for the current run.
"""

CONFIG_EPILOG = """\
Examples:
  mapport config init                    # interactive setup
  mapport config show                    # print resolved settings + sources
  mapport config path                    # print user-global config path
  mapport config set csgo_vpk D:/.../pak01_dir.vpk

Config search order (later overrides earlier):
  1. user-global JSON file (mapport config path)
  2. ./mapport.json in cwd or any parent directory
  3. environment variables MAPPORT_<KEY_UPPER>
"""

INFO_EPILOG = """\
Examples:
  mapport info my_map.bsp
"""

CONVERT_EPILOG = """\
Examples:
  mapport convert de_dust2.bsp                       # output: de_dust2_v20.bsp
  mapport convert de_dust2.bsp de_dust2_v20.bsp
  mapport convert in.bsp out.bsp --analyze-assets    # print missing-asset report
"""

PACK_EPILOG = """\
Examples:
  mapport pack map_v20.bsp                           # output: map_v20_packed.bsp
  mapport pack map_v20.bsp -o map_final.bsp
  mapport pack map_v20.bsp --csgo-vpk D:/.../pak01_dir.vpk
"""

REPACK_EPILOG = """\
Examples:
  mapport repack map_v20.bsp                         # output: map_v20_repacked.bsp
  mapport repack map_v20.bsp -o final.bsp

Performs:
  - resolve world / model / sound / $include / $envmap dependencies
  - extract from CS:GO VPK, skip CS:S-shared assets
  - delete .hdr.vtf cubemaps, convert v7.5 LDR cubemaps -> v7.4
"""

PORT_EPILOG = """\
Examples:
  mapport port de_dust2.bsp -o de_dust2_gmod.bsp
  mapport port in.bsp -o out.bsp --cleanup-intermediate
  mapport port in.bsp --intermediate /tmp/in_v20.bsp -o final.bsp
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mapport",
        description="Unified CLI for the CS:GO -> GMod BSP porting toolchain.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=TOP_LEVEL_EPILOG,
    )
    # Subcommand is optional so that bare `mapport` prints help instead of erroring.
    sub = parser.add_subparsers(dest="cmd", metavar="<command>")

    # config
    p_cfg = sub.add_parser(
        "config",
        help="View or modify mapport config",
        description="View or modify the persisted CS:GO / CS:S / GMod paths.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=CONFIG_EPILOG,
    )
    cfg_sub = p_cfg.add_subparsers(dest="cfg_cmd", required=True, metavar="<action>")

    p_show = cfg_sub.add_parser("show", help="Show resolved config and sources")
    p_show.set_defaults(func=cmd_config_show)

    p_path = cfg_sub.add_parser("path", help="Print the user-global config path")
    p_path.set_defaults(func=cmd_config_path)

    p_set = cfg_sub.add_parser("set", help="Set a config key in the user-global config")
    p_set.add_argument("key", choices=mapport_config.CONFIG_KEYS,
                       help="Config key to set: " + ", ".join(mapport_config.CONFIG_KEYS))
    p_set.add_argument("value", help="Value to assign to the key")
    p_set.set_defaults(func=cmd_config_set)

    p_init = cfg_sub.add_parser("init", help="Interactive config setup")
    p_init.set_defaults(func=cmd_config_init)

    # info
    p_info = sub.add_parser(
        "info",
        help="Print BSP info / lump table",
        description="Print magic, version, map revision, and lump table for a BSP.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=INFO_EPILOG,
    )
    p_info.add_argument("bsp", help="Path to a .bsp file")
    p_info.set_defaults(func=cmd_info)

    # convert
    p_conv = sub.add_parser(
        "convert",
        help="Convert CS:GO BSP v21 -> GMod BSP v20 (with entity fixups)",
        description="Convert a CS:GO BSP (v21) to a GMod-compatible v20 BSP.\n"
                    "Performs LZMA decompression, static prop downgrade, v21-only lump\n"
                    "stripping, and CS:GO -> CS:S/GMod entity classname fixups.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=CONVERT_EPILOG,
    )
    p_conv.add_argument("input", help="Input CS:GO v21 BSP file")
    p_conv.add_argument("output", nargs="?",
                        help="Output v20 BSP file (default: <input>_v20.bsp)")
    p_conv.add_argument("--analyze-assets", action="store_true",
                        help="Print missing-asset analysis after conversion")
    p_conv.add_argument("--css-vpk", help="Override CS:S VPK path for this run")
    p_conv.set_defaults(func=cmd_convert)

    # pack
    p_pack = sub.add_parser(
        "pack",
        help="Resolve and pack missing assets into a BSP pakfile",
        description="Resolve material/model/sound dependencies referenced by a BSP,\n"
                    "extract them from the CS:GO VPK, and embed them in the BSP\n"
                    "pakfile lump (lump 40).  Skips assets already provided by\n"
                    "Counter-Strike: Source if --css-vpk is configured.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=PACK_EPILOG,
    )
    p_pack.add_argument("bsp", help="Input v20 BSP file to pack assets into")
    p_pack.add_argument("-o", "--output",
                        help="Output BSP file (default: <input>_packed.bsp)")
    p_pack.add_argument("--csgo-vpk", help="Override CS:GO VPK path for this run")
    p_pack.add_argument("--css-vpk", help="Override CS:S VPK path for this run")
    p_pack.set_defaults(func=cmd_pack)

    # repack
    p_re = sub.add_parser(
        "repack",
        help="Full end-to-end repack of a v20 BSP (asset+envmap+cubemap)",
        description="End-to-end repack of a v20 BSP.  Combines asset packing with\n"
                    "embedded VMT $envmap dependency scanning, MDL material parsing,\n"
                    "extra-material seeding (rope/particles/skybox), and cubemap VTF\n"
                    "v7.5 -> v7.4 conversion.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=REPACK_EPILOG,
    )
    p_re.add_argument("bsp", help="Input v20 BSP file")
    p_re.add_argument("-o", "--output",
                      help="Output BSP file (default: <input>_repacked.bsp)")
    p_re.add_argument("--csgo-vpk", help="Override CS:GO VPK path for this run")
    p_re.add_argument("--css-vpk", help="Override CS:S VPK path for this run")
    p_re.set_defaults(func=cmd_repack)

    # port
    p_port = sub.add_parser(
        "port",
        help="One-shot: convert v21 BSP and repack assets into a GMod-ready file",
        description="One-shot pipeline: convert a CS:GO v21 BSP to v20 and then run\n"
                    "the full repack in a single command.  Equivalent to running\n"
                    "`mapport convert` followed by `mapport repack`.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=PORT_EPILOG,
    )
    p_port.add_argument("input", help="Input CS:GO v21 BSP file")
    p_port.add_argument("-o", "--output",
                        help="Final BSP output (default: <input>_gmod.bsp)")
    p_port.add_argument("--intermediate", metavar="PATH",
                        help="Path for the intermediate v20 BSP (default: <input>_v20.bsp)")
    p_port.add_argument("--cleanup-intermediate", action="store_true",
                        help="Delete the intermediate v20 BSP after repack")
    p_port.add_argument("--csgo-vpk", help="Override CS:GO VPK path for this run")
    p_port.add_argument("--css-vpk", help="Override CS:S VPK path for this run")
    p_port.set_defaults(func=cmd_port)

    # help (alias: `mapport help <cmd>`)
    p_help = sub.add_parser(
        "help",
        help="Show help for the CLI or a specific subcommand",
        description="Show top-level help, or detailed help for a specific subcommand.",
    )
    p_help.add_argument("topic", nargs="?",
                        help="Subcommand to show help for (e.g. config, port, repack)")
    p_help.set_defaults(func=lambda a: cmd_help(a, parser))

    return parser


def cmd_help(args, root_parser: argparse.ArgumentParser) -> None:
    """Implement the `mapport help [<topic>]` subcommand."""
    if not args.topic:
        root_parser.print_help()
        return
    # Find the matching subparser by walking the action tree.
    for action in root_parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            sp = action.choices.get(args.topic)
            if sp is not None:
                sp.print_help()
                return
    print(f"Unknown topic: {args.topic!r}", file=sys.stderr)
    root_parser.print_help(sys.stderr)
    sys.exit(2)


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    # Bare `mapport` (no subcommand) prints help and exits 0.
    if getattr(args, "cmd", None) is None:
        parser.print_help()
        return
    args.func(args)


if __name__ == "__main__":
    main()
