#!/usr/bin/env python3
"""Complete BSP repack: v20 base -> add ALL missing assets -> output with correct name."""

import struct
import io
import re
import sys
import zipfile
import vpk

try:
    from srctools.vtf import VTF as _VTF, VTFFlags as _VTFFlags, CubeSide as _CubeSide
    _HAS_SRCTOOLS = True
except ImportError:
    _HAS_SRCTOOLS = False

# Generic repack tool: paths are NOT hardcoded. Two entry modes:
#   1. CLI flags:        python full_repack.py --v20-bsp <in.bsp> --output <out.bsp> \
#                                   --csgo-vpk <csgo.vpk> --css-vpk <css.vpk>
#   2. mapport CLI:      paths come from mapport config file (the --v20-bsp / --output
#                        flags here mirror mapport_config.V20_BSP / OUTPUT keys; see
#                        mapport.py for config-driven invocation).
# Module-level defaults are None: calling repack() directly requires explicit args,
# and running the script with no flags prints usage and exits.
V20_BSP = None
OUTPUT = None
CSGO_VPK_PATH = None
CSS_VPK_PATH = None

HEADER_SIZE = 1036
LUMP_COUNT = 64
LUMP_PAKFILE = 40
LUMP_GAME_LUMP = 35
SPRP_ID = 0x73707270


def parse_mdl_materials(mdl_data, vpk_index):
    """Parse MDL binary to get material VMT paths."""
    if len(mdl_data) < 220 or mdl_data[:4] != b"IDST":
        return []

    tc = struct.unpack_from("<i", mdl_data, 204)[0]
    to = struct.unpack_from("<i", mdl_data, 208)[0]
    dc = struct.unpack_from("<i", mdl_data, 212)[0]
    do = struct.unpack_from("<i", mdl_data, 216)[0]

    if tc < 0 or tc > 1024 or dc < 0 or dc > 64:
        return []

    names = []
    for i in range(tc):
        eo = to + i * 64
        if eo + 4 > len(mdl_data):
            break
        nr = struct.unpack_from("<i", mdl_data, eo)[0]
        ao = eo + nr
        if ao < 0 or ao >= len(mdl_data):
            continue
        null = mdl_data.find(b"\x00", ao)
        if null < 0:
            null = min(ao + 260, len(mdl_data))
        n = mdl_data[ao:null].decode("ascii", errors="replace")
        if n:
            names.append(n.replace("\\", "/").strip("/"))

    dirs = []
    for i in range(dc):
        deo = do + i * 4
        if deo + 4 > len(mdl_data):
            break
        dno = struct.unpack_from("<i", mdl_data, deo)[0]
        if dno < 0 or dno >= len(mdl_data):
            continue
        null = mdl_data.find(b"\x00", dno)
        if null < 0:
            null = min(dno + 260, len(mdl_data))
        d = mdl_data[dno:null].decode("ascii", errors="replace")
        dirs.append(d.replace("\\", "/").strip("/"))

    if not dirs:
        dirs = [""]

    found = []
    for name in names:
        resolved = False
        for d in dirs:
            cand = f"materials/{d}/{name}.vmt" if d else f"materials/{name}.vmt"
            if cand.lower() in vpk_index:
                found.append(cand)
                resolved = True
                break
        if not resolved:
            direct = f"materials/{name}.vmt"
            if direct.lower() in vpk_index:
                found.append(direct)
    return found


def expand_vmt_deps(vmt_path, csgo_pak, csgo_idx, collected):
    """Read a VMT, extract texture deps and $include targets recursively."""
    real = csgo_idx.get(vmt_path.lower())
    if not real:
        return
    try:
        data = csgo_pak[real].read()
    except Exception:
        return

    collected[vmt_path.lower()] = (vmt_path, data)

    text = data.decode("utf-8", errors="replace")
    for line in text.split("\n"):
        stripped = line.strip()
        # Skip comments
        if stripped.startswith("//"):
            continue
        pairs = re.findall(r'"([^"]+)"', line)
        if len(pairs) >= 2:
            key = pairs[0].lower().strip()
            val = pairs[1].replace("\\", "/").strip()
            # Skip values that are clearly not file paths
            if val.startswith("[") or val.startswith("{"):
                continue
            # Texture references (VTF files)
            if key in (
                "$basetexture", "$basetexture2",
                "$bumpmap", "$bumpmap2",
                "$detail", "$selfillummask", "$normalmap",
                "$envmapmask", "$blendmodulatetexture",
                "$tintmasktexture", "$envmap",
            ) or (key.startswith("$") and "texture" in key):
                # $envmap "env_cubemap" is a special engine keyword, not a file
                if key == "$envmap" and val.lower() == "env_cubemap":
                    continue
                if val.endswith(".vtf"):
                    val = val[:-4]
                vtf = f"materials/{val}.vtf"
                if vtf.lower() not in collected:
                    vtf_real = csgo_idx.get(vtf.lower())
                    if vtf_real:
                        try:
                            collected[vtf.lower()] = (vtf, csgo_pak[vtf_real].read())
                        except Exception:
                            pass

        # $include handling
        stripped = line.strip()
        if stripped.lower().startswith('"include"') or stripped.lower().startswith("include"):
            inc_pairs = re.findall(r'"([^"]+)"', stripped)
            for inc in inc_pairs:
                if inc.lower() == "include":
                    continue
                inc_clean = inc.replace("\\", "/")
                if not inc_clean.lower().startswith("materials/"):
                    inc_clean = f"materials/{inc_clean}"
                if inc_clean.lower() not in collected:
                    expand_vmt_deps(inc_clean, csgo_pak, csgo_idx, collected)


# ---------------------------------------------------------------------------
# Cubemap VTF Fix (v7.5 → v7.4 with spheremap face)
# ---------------------------------------------------------------------------

_CUBEMAP_RE = re.compile(
    r'^materials/maps/[^/]+/'
    r'(?:c-?\d+_-?\d+_-?\d+|cubemapdefault)'
    r'(?:\.hdr)?\.vtf$',
    re.IGNORECASE,
)


def _is_vtf75_cubemap(data: bytes) -> bool:
    """Check if raw bytes are a VTF v7.5 cubemap."""
    if len(data) < 24 or data[:4] != b'VTF\x00':
        return False
    ver_major, ver_minor = struct.unpack_from('<II', data, 4)
    if ver_major != 7 or ver_minor != 5:
        return False
    flags = struct.unpack_from('<I', data, 20)[0]
    return bool(flags & 0x4000)  # TEXTUREFLAGS_ENVMAP


def convert_vtf75_cubemap(vtf_data: bytes):
    """Convert a VTF v7.5 cubemap to v7.4 (add spheremap face).

    Returns converted bytes, or None on failure/not applicable.
    """
    if not _HAS_SRCTOOLS:
        return None
    if not _is_vtf75_cubemap(vtf_data):
        return None

    try:
        vtf_in = _VTF.read(io.BytesIO(vtf_data))
        vtf_in.load()

        vtf_out = _VTF(
            vtf_in.width, vtf_in.height,
            fmt=vtf_in.format,
            flags=vtf_in.flags,
            version=(7, 4),
        )
        vtf_out.reflectivity = vtf_in.reflectivity
        vtf_out.bumpmap_scale = vtf_in.bumpmap_scale

        mip_count = min(vtf_in.mipmap_count, vtf_out.mipmap_count)
        for mip in range(mip_count):
            for side in (
                _CubeSide.RIGHT, _CubeSide.LEFT, _CubeSide.BACK,
                _CubeSide.FRONT, _CubeSide.UP, _CubeSide.DOWN,
            ):
                src_frame = vtf_in.get(side=side, mipmap=mip)
                src_frame.load()
                dst_frame = vtf_out.get(side=side, mipmap=mip)
                dst_frame.copy_from(src_frame)

        buf = io.BytesIO()
        vtf_out.save(buf, version=(7, 4))
        return buf.getvalue()
    except Exception as exc:
        print(f"  WARNING: VTF conversion failed: {exc}")
        return None


def fix_pakfile_cubemaps(contents: dict[str, bytes]) -> dict[str, bytes]:
    """Remove HDR cubemaps and convert LDR cubemaps v7.5→v7.4."""
    result = {}
    removed_hdr = 0
    converted_ldr = 0

    for path, data in contents.items():
        if _CUBEMAP_RE.match(path):
            if '.hdr.vtf' in path.lower():
                removed_hdr += 1
                continue
            else:
                converted = convert_vtf75_cubemap(data)
                if converted is not None:
                    result[path] = converted
                    converted_ldr += 1
                    continue
        result[path] = data

    print(f"  Cubemap fix: removed {removed_hdr} HDR, converted {converted_ldr} LDR")
    return result


def repack(
    v20_bsp: str,
    output: str,
    csgo_vpk: str,
    css_vpk: str,
) -> None:
    """End-to-end repack of a v20 BSP.

    Reads *v20_bsp*, scans for asset references, resolves them against
    *csgo_vpk* (skipping anything already provided by *css_vpk*), fixes
    embedded $envmap dependencies and CS:GO cubemap VTFs, then writes a
    repacked BSP to *output*.
    """
    print("Opening VPKs...")
    csgo_pak = vpk.open(csgo_vpk)
    csgo_idx = {p.lower(): p for p in csgo_pak}
    css_pak = vpk.open(css_vpk)
    css_idx = {p.lower() for p in css_pak}

    print(f"Reading {v20_bsp}...")
    with open(v20_bsp, "rb") as f:
        bsp_data = f.read()

    # Read existing pakfile
    off = 8 + LUMP_PAKFILE * 16
    fo, fl = struct.unpack_from("<II", bsp_data, off)
    zf = zipfile.ZipFile(io.BytesIO(bsp_data[fo : fo + fl]))
    existing = {n: zf.read(n) for n in zf.namelist()}
    zf.close()
    print(f"  Existing pakfile: {len(existing)} entries")

    embedded_lower = {k.lower() for k in existing}

    # ================================================================
    # PHASE 1: Collect ALL asset references from BSP
    # ================================================================
    print("Scanning BSP for asset references...")

    # 1a: Texdata materials
    materials = set()
    td_off = 8 + 43 * 16
    td_fo, td_fl = struct.unpack_from("<II", bsp_data, td_off)
    tt_off = 8 + 44 * 16
    tt_fo, tt_fl = struct.unpack_from("<II", bsp_data, tt_off)
    if td_fl > 0 and tt_fl > 0:
        sd = bsp_data[td_fo : td_fo + td_fl]
        st = bsp_data[tt_fo : tt_fo + tt_fl]
        for i in range(tt_fl // 4):
            so = struct.unpack_from("<i", st, i * 4)[0]
            if 0 <= so < len(sd):
                null = sd.find(b"\x00", so)
                if null < 0: null = len(sd)
                n = sd[so:null].decode("ascii", errors="replace")
                if n:
                    materials.add(n.lower())

    # 1b: Entity references
    models = set()
    sounds = set()
    ent_off = 8
    ent_fo, ent_fl = struct.unpack_from("<II", bsp_data, ent_off)
    if ent_fl > 0:
        ent_text = bsp_data[ent_fo : ent_fo + ent_fl].decode("ascii", errors="replace")
        classname = ""
        for line in ent_text.split("\n"):
            line = line.strip()
            m = re.match(r'"([^"]*)"[ \t]+"([^"]*)"', line)
            if not m:
                if line == "{": classname = ""
                continue
            k, v = m.group(1), m.group(2)
            if k == "classname": classname = v
            elif k == "model" and v.lower().startswith("models/"): models.add(v.lower())
            elif k == "message" and classname == "ambient_generic": sounds.add(v.lower())
            elif k == "skyname" and classname == "worldspawn":
                for sfx in ("bk", "dn", "ft", "lf", "rt", "up"):
                    materials.add(f"skybox/{v}{sfx}".lower())

    # 1c: Static prop models
    gl_off = 8 + LUMP_GAME_LUMP * 16
    gl_fo, gl_fl = struct.unpack_from("<II", bsp_data, gl_off)
    if gl_fl > 0:
        gld = bsp_data[gl_fo : gl_fo + gl_fl]
        if len(gld) >= 4:
            glc = struct.unpack_from("<i", gld, 0)[0]
            for j in range(glc):
                eo = 4 + j * 16
                gid = struct.unpack_from("<i", gld, eo)[0]
                if gid == SPRP_ID:
                    sfo = struct.unpack_from("<i", gld, eo + 8)[0]
                    sfl = struct.unpack_from("<i", gld, eo + 12)[0]
                    rel = sfo - gl_fo
                    if rel >= 0:
                        sprp = gld[rel : rel + sfl]
                        if len(sprp) >= 4:
                            de = struct.unpack_from("<i", sprp, 0)[0]
                            for k in range(de):
                                no = 4 + k * 128
                                if no + 128 <= len(sprp):
                                    raw = sprp[no : no + 128]
                                    null = raw.find(b"\x00")
                                    if null >= 0: raw = raw[:null]
                                    models.add(raw.decode("ascii", errors="replace").lower())
                    break

    print(f"  Materials: {len(materials)}, Models: {len(models)}, Sounds: {len(sounds)}")

    # ================================================================
    # PHASE 2: Resolve all assets
    # ================================================================
    print("Resolving assets...")
    to_extract = {}  # path_lower -> (original_path, bytes)

    # 2a: World materials
    for mat in materials:
        vmt = f"materials/{mat}.vmt"
        if vmt.lower() in embedded_lower:
            continue
        expand_vmt_deps(vmt, csgo_pak, csgo_idx, to_extract)
        # Also try direct VTF
        vtf = f"materials/{mat}.vtf"
        if vtf.lower() not in embedded_lower and vtf.lower() not in to_extract:
            real = csgo_idx.get(vtf.lower())
            if real:
                try:
                    to_extract[vtf.lower()] = (vtf, csgo_pak[real].read())
                except Exception:
                    pass

    # 2b: Models + their materials
    mdl_mat_count = 0
    for model in models:
        # Model files
        base = model.rsplit(".", 1)[0] if "." in model else model
        for ext in (".mdl", ".vvd", ".dx90.vtx", ".dx80.vtx", ".sw.vtx", ".phy", ".ani"):
            full = base + ext
            if full.lower() not in embedded_lower and full.lower() not in to_extract:
                real = csgo_idx.get(full.lower())
                if real:
                    try:
                        to_extract[full.lower()] = (full, csgo_pak[real].read())
                    except Exception:
                        pass

        # Parse MDL for materials
        mdl_path = model if model.endswith(".mdl") else model
        mdl_data = None
        for pk, pd in existing.items():
            if pk.lower() == mdl_path.lower():
                mdl_data = pd
                break
        if mdl_data is None:
            real = csgo_idx.get(mdl_path.lower())
            if real:
                try:
                    mdl_data = csgo_pak[real].read()
                except Exception:
                    pass
            # Also check if we just extracted it
            if mdl_data is None and mdl_path.lower() in to_extract:
                mdl_data = to_extract[mdl_path.lower()][1]

        if mdl_data and len(mdl_data) > 220:
            mdl_mats = parse_mdl_materials(mdl_data, csgo_idx)
            for mat_vmt in mdl_mats:
                mdl_mat_count += 1
                if mat_vmt.lower() not in embedded_lower:
                    expand_vmt_deps(mat_vmt, csgo_pak, csgo_idx, to_extract)
                    # Direct VTF
                    mat_name = mat_vmt
                    if mat_name.lower().startswith("materials/"):
                        mat_name = mat_name[10:]
                    if mat_name.lower().endswith(".vmt"):
                        mat_name = mat_name[:-4]
                    vtf = f"materials/{mat_name}.vtf"
                    if vtf.lower() not in embedded_lower and vtf.lower() not in to_extract:
                        real = csgo_idx.get(vtf.lower())
                        if real:
                            try:
                                to_extract[vtf.lower()] = (vtf, csgo_pak[real].read())
                            except Exception:
                                pass

    print(f"  Model material refs: {mdl_mat_count}")

    # 2c: Sounds
    for sound in sounds:
        sp = sound if sound.startswith("sound/") else f"sound/{sound}"
        if sp.lower() not in embedded_lower and sp.lower() not in to_extract:
            real = csgo_idx.get(sp.lower())
            if real:
                try:
                    to_extract[sp.lower()] = (sp, csgo_pak[real].read())
                except Exception:
                    pass

    # ================================================================
    # PHASE 3: Add hardcoded extras not caught by BSP scanning
    # ================================================================
    print("Adding extra materials (rope, particles, skybox embassy, $include targets)...")

    extras = [
        # Rope material (used by move_rope entities, not in BSP material refs)
        "materials/cable/rope2.vmt",
        "materials/cable/cable.vmt",
        "materials/cable/chain.vmt",
        # Embassy skybox (day alternative, referenced by skybox_swapper entity)
        "materials/skybox/embassyrt.vmt",
        "materials/skybox/embassybk.vmt",
        "materials/skybox/embassylf.vmt",
        "materials/skybox/embassyft.vmt",
        "materials/skybox/embassyup.vmt",
        "materials/skybox/embassydn.vmt",
        # CS:GO particle materials
        "materials/particle/particle_smokegrenade2.vmt",
        "materials/particle/impact/fleks.vmt",
        "materials/particle/impact/fleks2.vmt",
        "materials/particle/blood_splatter/blood_splatter.vmt",
        "materials/particle/fluidexplosions/fluidexplosion.vmt",
        "materials/particle/particle_ring_wave_12.vmt",
        "materials/particle/water_splash/water_splash.vmt",
        "materials/particle/particle_debris_burst/particle_debris_burst_001.vmt",
        "materials/particle/dirt_splash/dirt_splash.vmt",
        "materials/particle/particle_smokegrenade3.vmt",
        "materials/particle/star.vmt",
        "materials/particle/sparks/sparks.vmt",
        "materials/particle/fire_explosion_1/fire_explosion_1_oriented.vmt",
        "materials/particle/fire_explosion_1/fire_explosion_1_bright.vmt",
        "materials/particle/fire_explosion_1/fire_explosion_1b.vmt",
        "materials/particle/particle_modulate_01.vmt",
        "materials/particle/paper/paper.vmt",
        "materials/particle/particle_smokegrenade_sc.vmt",
        # Weapon shell materials
        "materials/models/weapons/shared/shells/shells.vmt",
        "materials/models/weapons/shared/shells/candycorn.vmt",
        # Overpass balloon
        "materials/models/props/de_overpass/balloon_color.vmt",
        # $include target VMTs (referenced by patch VMTs inside BSP)
        "materials/buildings/glass01_small.vmt",
        "materials/models/props_foliage/tree_include.vmt",
        "materials/models/hostage/hostage_shared.vmt",
    ]

    extra_count = 0
    for vmt_path in extras:
        if vmt_path.lower() not in embedded_lower and vmt_path.lower() not in to_extract:
            expand_vmt_deps(vmt_path, csgo_pak, csgo_idx, to_extract)
            # Also VTF
            vtf = vmt_path[:-4] + ".vtf"
            if vtf.lower() not in embedded_lower and vtf.lower() not in to_extract:
                real = csgo_idx.get(vtf.lower())
                if real:
                    try:
                        to_extract[vtf.lower()] = (vtf, csgo_pak[real].read())
                        extra_count += 1
                    except Exception:
                        pass

    print(f"  Extra assets added: {extra_count}")

    # ================================================================
    # PHASE 4: Filter out CS:S shared assets and merge
    # ================================================================
    # Remove assets that CS:S already provides
    shared = 0
    for key in list(to_extract.keys()):
        if key in css_idx and key not in embedded_lower:
            del to_extract[key]
            shared += 1

    print(f"  Skipped {shared} CS:S shared assets")
    print(f"  Total new assets to pack: {len(to_extract)}")

    # Merge into existing pakfile
    merged = dict(existing)
    added = 0
    for key, (path, data) in to_extract.items():
        if key not in {k.lower() for k in merged}:
            merged[path] = data
            added += 1

    print(f"  Added {added}, total pakfile entries: {len(merged)}")

    # ================================================================
    # PHASE 4b: Scan EMBEDDED VMTs for missing $envmap dependencies
    # ================================================================
    # Patch VMTs inside the BSP pakfile may reference CS:GO-specific
    # environment map cubemaps (e.g. "environment maps/metal_generic_001")
    # that are not caught by the VPK-only material scan above.
    print("Scanning embedded VMTs for missing $envmap dependencies...")
    merged_lower = {k.lower() for k in merged}
    envmap_added = 0
    for path, data in list(merged.items()):
        if not path.lower().endswith(".vmt"):
            continue
        try:
            text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
        except Exception:
            continue
        for line in text.split("\n"):
            pairs = re.findall(r'"([^"]+)"', line)
            if len(pairs) < 2:
                continue
            key = pairs[0].lower().strip()
            val = pairs[1].replace("\\", "/").strip()
            # Collect $envmap references that aren't env_cubemap or map-specific cubemaps
            if key == "$envmap" and val.lower() != "env_cubemap" and not val.lower().startswith("maps/"):
                if val.endswith(".vtf"):
                    val = val[:-4]
                vtf = f"materials/{val}.vtf"
                if vtf.lower() not in merged_lower:
                    vtf_real = csgo_idx.get(vtf.lower())
                    if vtf_real:
                        try:
                            vtf_data = csgo_pak[vtf_real].read()
                            merged[vtf] = vtf_data
                            merged_lower.add(vtf.lower())
                            envmap_added += 1
                        except Exception:
                            pass
    if envmap_added:
        print(f"  Added {envmap_added} missing envmap textures from CS:GO VPK")
    else:
        print(f"  No missing envmap textures found")

    # ================================================================
    # PHASE 5: Fix cubemaps, build pakfile, and patch BSP
    # ================================================================
    # Remove HDR cubemaps (.hdr.vtf) and convert LDR cubemaps v7.5→v7.4
    if _HAS_SRCTOOLS:
        print("Fixing cubemap VTFs (v7.5 → v7.4)...")
        merged = fix_pakfile_cubemaps(merged)
    else:
        print("WARNING: srctools not installed, skipping cubemap fix")

    print("Building pakfile...")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf_out:
        for path in sorted(merged.keys()):
            zf_out.writestr(path, merged[path])
    new_pak = buf.getvalue()
    print(f"  Pakfile: {len(new_pak):,} bytes, {len(merged)} entries")

    print("Patching BSP...")
    lumps = []
    for i in range(LUMP_COUNT):
        o = 8 + i * 16
        fo2, fl2, ver = struct.unpack_from("<IIi", bsp_data, o)
        fcc = bsp_data[o + 12 : o + 16]
        lumps.append((fo2, fl2, ver, fcc))

    sorted_lumps = sorted(
        [(i, ofs, ln) for i, (ofs, ln, _, _) in enumerate(lumps) if ln > 0],
        key=lambda x: x[1],
    )

    out = io.BytesIO()
    out.write(bsp_data[:HEADER_SIZE])
    new_lump_info = list(lumps)
    pv, pf = lumps[LUMP_PAKFILE][2], lumps[LUMP_PAKFILE][3]

    for idx, orig_ofs, orig_len in sorted_lumps:
        current = out.tell()
        padding = (4 - (current % 4)) % 4
        if padding:
            out.write(b"\x00" * padding)
        new_ofs = out.tell()
        if idx == LUMP_PAKFILE:
            out.write(new_pak)
            new_lump_info[idx] = (new_ofs, len(new_pak), pv, pf)
        else:
            d = bsp_data[orig_ofs : orig_ofs + orig_len]
            out.write(d)
            new_lump_info[idx] = (new_ofs, orig_len, lumps[idx][2], lumps[idx][3])

    result = bytearray(out.getvalue())
    for i in range(LUMP_COUNT):
        o = 8 + i * 16
        ofs, ln, ver, fcc = new_lump_info[i]
        struct.pack_into("<IIi4s", result, o, ofs, ln, ver, fcc)

    # Fix game lump offsets
    gl_new = new_lump_info[LUMP_GAME_LUMP]
    gl_old = lumps[LUMP_GAME_LUMP]
    if gl_new[1] > 0 and gl_new[0] != gl_old[0]:
        lc = struct.unpack_from("<i", result, gl_new[0])[0]
        delta = gl_new[0] - gl_old[0]
        for j in range(lc):
            eo = gl_new[0] + 4 + j * 16 + 8
            old_abs = struct.unpack_from("<i", result, eo)[0]
            struct.pack_into("<i", result, eo, old_abs + delta)

    print(f"Writing {output}...")
    with open(output, "wb") as f:
        f.write(result)
    print(f"  Output: {len(result):,} bytes")
    print("Done!")


def main():
    """CLI entry point.

    Parses flags (``--v20-bsp`` / ``--output`` / ``--csgo-vpk`` / ``--css-vpk``)
    and forwards them to :func:`repack`. Falls back to the module-level constants
    for any flag omitted, so callers that set ``full_repack.V20_BSP`` etc. before
    invoking still work (matches the historical direct-invocation contract).

    When no flags are given AND no module-level constant is set, prints usage
    and exits non-zero (paths are project-specific — this tool does not ship
    hardcoded defaults).
    """
    import argparse

    ap = argparse.ArgumentParser(
        prog="full_repack.py",
        description="Repack a v20 BSP with all missing assets (generic, no hardcoded paths).",
    )
    ap.add_argument("--v20-bsp", default=V20_BSP,
                    help="input v20 .bsp path (or set full_repack.V20_BSP)")
    ap.add_argument("--output", default=OUTPUT,
                    help="output .bsp path (or set full_repack.OUTPUT)")
    ap.add_argument("--csgo-vpk", default=CSGO_VPK_PATH,
                    help="CSGO pak01_dir.vpk path (or set full_repack.CSGO_VPK_PATH)")
    ap.add_argument("--css-vpk", default=CSS_VPK_PATH,
                    help="CS:S cstrike_pak_dir.vpk path (or set full_repack.CSS_VPK_PATH)")
    args = ap.parse_args()

    missing = [
        name for name, val in (
            ("--v20-bsp", args.v20_bsp),
            ("--output", args.output),
            ("--csgo-vpk", args.csgo_vpk),
            ("--css-vpk", args.css_vpk),
        ) if not val
    ]
    if missing:
        ap.error(
            "missing required path(s): "
            + ", ".join(missing)
            + " (pass them as CLI flags, or set the corresponding module constant)"
        )
    repack(args.v20_bsp, args.output, args.csgo_vpk, args.css_vpk)


if __name__ == "__main__":
    main()
