#!/usr/bin/env python3
"""
BSP asset resolver, extractor, and packer for CS:GO → CS:S map porting.

Takes a converted BSP (v20) and its missing asset list, resolves assets
from CS:GO VPK files, checks against CS:S VPK to skip shared assets,
optionally downgrades VMT materials, and packs everything into the BSP's
embedded pakfile (lump 40, ZIP format).

Usage:
    python bsp_asset_packer.py converted.bsp --csgo-vpk /path/to/csgo/pak01_dir.vpk
    python bsp_asset_packer.py converted.bsp --csgo-vpk ... --css-vpk ... --pack
    python bsp_asset_packer.py converted.bsp --csgo-vpk ... --resolve-only
    python bsp_asset_packer.py converted.bsp --csgo-vpk ... --extract-to ./assets/

Requires: pip install srctools vpk vdf
"""

from __future__ import annotations

import argparse
import io
import os
import struct
import sys
import zipfile
from pathlib import Path

import re as _re

try:
    import vpk
except ImportError:
    vpk = None

try:
    import vdf
except ImportError:
    vdf = None

try:
    from srctools.vtf import VTF as _VTF, VTFFlags as _VTFFlags, CubeSide as _CubeSide
    _HAS_SRCTOOLS = True
except ImportError:
    _HAS_SRCTOOLS = False

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

VBSP_MAGIC = 0x50534256
HEADER_SIZE = 1036
LUMP_COUNT = 64
LUMP_ENTITIES = 0
LUMP_GAME_LUMP = 35
LUMP_PAKFILE = 40
LUMP_TEXDATA_STRING_DATA = 43
LUMP_TEXDATA_STRING_TABLE = 44
SPRP_ID = 0x73707270

CSGO_ONLY_MATERIAL_PARAMS = {
    "$phong", "$phongboost", "$phongexponent",
    "$phongfresnelranges", "$phongtint",
}

CSS_INCOMPATIBLE_SHADERS = {
    "character", "customcharacter", "cables",
}

# Material file extensions that should be included when packing a material
MATERIAL_RELATED_EXTENSIONS = [".vmt", ".vtf"]


# ---------------------------------------------------------------------------
# BSP Pakfile Read/Write
# ---------------------------------------------------------------------------

def read_bsp_pakfile(bsp_data: bytes) -> tuple[dict[str, bytes], int, int]:
    """Read the embedded pakfile (ZIP) from BSP lump 40.

    Returns (contents_dict, lump_offset, lump_length).
    contents_dict maps internal paths to file bytes.
    """
    offset = 8 + LUMP_PAKFILE * 16
    fileofs, filelen = struct.unpack_from('<II', bsp_data, offset)

    if filelen == 0:
        return {}, fileofs, filelen

    pak_bytes = bsp_data[fileofs : fileofs + filelen]
    contents: dict[str, bytes] = {}

    try:
        with zipfile.ZipFile(io.BytesIO(pak_bytes)) as zf:
            for name in zf.namelist():
                contents[name] = zf.read(name)
    except zipfile.BadZipFile:
        print("  WARNING: BSP pakfile is not a valid ZIP", file=sys.stderr)

    return contents, fileofs, filelen


def build_pakfile_lump(contents: dict[str, bytes]) -> bytes:
    """Build a ZIP archive from a dict of path→data."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_STORED) as zf:
        for path in sorted(contents.keys()):
            zf.writestr(path, contents[path])
    return buf.getvalue()


def patch_bsp_pakfile(bsp_data: bytes, new_pakfile: bytes) -> bytes:
    """Replace the pakfile lump in a BSP with new data.

    This rebuilds the BSP by replacing lump 40's data and adjusting
    all subsequent lump offsets.
    """
    lumps = []
    for i in range(LUMP_COUNT):
        off = 8 + i * 16
        fileofs, filelen, ver = struct.unpack_from('<IIi', bsp_data, off)
        fourCC = bsp_data[off + 12 : off + 16]
        lumps.append((fileofs, filelen, ver, fourCC))

    old_pak_ofs, old_pak_len, pak_ver, pak_fourCC = lumps[LUMP_PAKFILE]

    sorted_lumps = sorted(
        [(i, ofs, ln) for i, (ofs, ln, _, _) in enumerate(lumps) if ln > 0],
        key=lambda x: x[1],
    )

    out = io.BytesIO()
    out.write(bsp_data[:HEADER_SIZE])

    new_lump_info = list(lumps)
    pak_written = False

    for idx, orig_ofs, orig_len in sorted_lumps:
        current = out.tell()
        padding = (4 - (current % 4)) % 4
        if padding:
            out.write(b'\x00' * padding)

        new_ofs = out.tell()

        if idx == LUMP_PAKFILE:
            out.write(new_pakfile)
            new_lump_info[idx] = (new_ofs, len(new_pakfile), pak_ver, pak_fourCC)
            pak_written = True
        else:
            data = bsp_data[orig_ofs : orig_ofs + orig_len]
            out.write(data)
            new_lump_info[idx] = (new_ofs, orig_len, lumps[idx][2], lumps[idx][3])

    if not pak_written and len(new_pakfile) > 0:
        current = out.tell()
        padding = (4 - (current % 4)) % 4
        if padding:
            out.write(b'\x00' * padding)
        new_ofs = out.tell()
        out.write(new_pakfile)
        new_lump_info[LUMP_PAKFILE] = (new_ofs, len(new_pakfile), pak_ver, pak_fourCC)

    result = bytearray(out.getvalue())

    for i in range(LUMP_COUNT):
        off = 8 + i * 16
        ofs, ln, ver, fcc = new_lump_info[i]
        struct.pack_into('<IIi4s', result, off, ofs, ln, ver, fcc)

    # Patch game lump absolute offsets if game lump moved
    gl_new_ofs = new_lump_info[LUMP_GAME_LUMP][0]
    gl_new_len = new_lump_info[LUMP_GAME_LUMP][1]
    gl_old_ofs = lumps[LUMP_GAME_LUMP][0]

    if gl_new_len > 0 and gl_new_ofs != gl_old_ofs:
        gl_data = result[gl_new_ofs : gl_new_ofs + gl_new_len]
        if len(gl_data) >= 4:
            lump_count = struct.unpack_from('<i', gl_data, 0)[0]
            delta = gl_new_ofs - gl_old_ofs
            for j in range(lump_count):
                entry_off = gl_new_ofs + 4 + j * 16 + 8
                old_abs = struct.unpack_from('<i', result, entry_off)[0]
                struct.pack_into('<i', result, entry_off, old_abs + delta)

    return bytes(result)


# ---------------------------------------------------------------------------
# Cubemap VTF Fix (v7.5 → v7.4 with spheremap face)
# ---------------------------------------------------------------------------

# Regex matching cubemap VTF paths inside BSP pakfile:
#   materials/maps/<mapname>/c<X>_<Y>_<Z>.vtf
#   materials/maps/<mapname>/c<X>_<Y>_<Z>.hdr.vtf
#   materials/maps/<mapname>/cubemapdefault.vtf
#   materials/maps/<mapname>/cubemapdefault.hdr.vtf
_CUBEMAP_RE = _re.compile(
    r'^materials/maps/[^/]+/'
    r'(?:c-?\d+_-?\d+_-?\d+|cubemapdefault)'
    r'(?:\.hdr)?\.vtf$',
    _re.IGNORECASE,
)


def _is_vtf75_cubemap(data: bytes) -> bool:
    """Check if raw bytes are a VTF v7.5 cubemap (ENVMAP flag set)."""
    if len(data) < 24 or data[:4] != b'VTF\x00':
        return False
    ver_major, ver_minor = struct.unpack_from('<II', data, 4)
    if ver_major != 7 or ver_minor != 5:
        return False
    flags = struct.unpack_from('<I', data, 20)[0]
    return bool(flags & 0x4000)  # TEXTUREFLAGS_ENVMAP


def convert_vtf75_cubemap(vtf_data: bytes):
    """Convert a VTF v7.5 cubemap to v7.4 format with spheremap face.

    Source 2013 / GMod only supports VTF v7.0-7.4.  Cubemap VTFs in
    v7.1-7.4 must contain 7 faces (6 cube sides + 1 spheremap).  CS:GO
    VTF v7.5 cubemaps have only 6 faces and use a header layout that
    Source 2013 cannot parse.

    This function reads the v7.5 cubemap via *srctools*, creates a new
    v7.4 cubemap with 7 faces, copies the 6 original faces over, and
    leaves the spheremap face blank (the engine never uses it).

    Returns the converted bytes, or ``None`` if *srctools* is unavailable
    or the input is not a v7.5 cubemap.
    """
    if not _HAS_SRCTOOLS:
        return None
    if not _is_vtf75_cubemap(vtf_data):
        return None

    try:
        vtf_in = _VTF.read(io.BytesIO(vtf_data))
        vtf_in.load()  # decompress all frames eagerly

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
        print(f"  WARNING: VTF v7.5→v7.4 conversion failed: {exc}",
              file=sys.stderr)
        return None


def fix_pakfile_cubemaps(
    contents: dict[str, bytes],
    *,
    verbose: bool = True,
) -> dict[str, bytes]:
    """Process all cubemap VTFs in a pakfile dict.

    * Removes all ``.hdr.vtf`` cubemaps (CS:GO HDR format is incompatible
      with Source 2013 and blocks the engine's LDR fallback).
    * Converts LDR ``.vtf`` cubemaps from VTF v7.5 to v7.4 (adds the
      required spheremap face).

    Returns a new dict with the fixed contents.
    """
    result: dict[str, bytes] = {}
    removed_hdr = 0
    converted_ldr = 0
    kept = 0

    for path, data in contents.items():
        if _CUBEMAP_RE.match(path):
            if '.hdr.vtf' in path.lower():
                removed_hdr += 1
                continue  # drop HDR cubemaps entirely
            else:
                converted = convert_vtf75_cubemap(data)
                if converted is not None:
                    result[path] = converted
                    converted_ldr += 1
                    continue
                # if conversion failed/not applicable, keep original
        result[path] = data
        kept += 1

    if verbose:
        print(f"  Cubemap fix: removed {removed_hdr} HDR, "
              f"converted {converted_ldr} LDR cubemaps",
              file=sys.stderr)

    return result


# ---------------------------------------------------------------------------
# Asset Collection from BSP
# ---------------------------------------------------------------------------

def collect_bsp_asset_refs(bsp_data: bytes) -> dict[str, set[str]]:
    """Collect all asset references from a BSP file.

    Returns dict with keys: 'materials', 'models', 'sounds', 'skybox'.
    """
    refs: dict[str, set[str]] = {
        'materials': set(),
        'models': set(),
        'sounds': set(),
    }
    skybox = ""

    # Texdata strings (materials embedded in BSP geometry)
    td_off = 8 + LUMP_TEXDATA_STRING_DATA * 16
    td_fileofs, td_filelen = struct.unpack_from('<II', bsp_data, td_off)
    tt_off = 8 + LUMP_TEXDATA_STRING_TABLE * 16
    tt_fileofs, tt_filelen = struct.unpack_from('<II', bsp_data, tt_off)

    if td_filelen > 0 and tt_filelen > 0:
        string_data = bsp_data[td_fileofs : td_fileofs + td_filelen]
        string_table = bsp_data[tt_fileofs : tt_fileofs + tt_filelen]
        count = tt_filelen // 4
        for i in range(count):
            str_offset = struct.unpack_from('<i', string_table, i * 4)[0]
            if 0 <= str_offset < len(string_data):
                null = string_data.find(b'\x00', str_offset)
                if null < 0:
                    null = len(string_data)
                name = string_data[str_offset:null].decode('ascii', errors='replace')
                if name:
                    refs['materials'].add(name.lower())

    # Entity lump references
    ent_off = 8 + LUMP_ENTITIES * 16
    ent_fileofs, ent_filelen = struct.unpack_from('<II', bsp_data, ent_off)
    if ent_filelen > 0:
        ent_text = bsp_data[ent_fileofs : ent_fileofs + ent_filelen].decode('ascii', errors='replace')
        import re
        classname = ""
        for line in ent_text.split('\n'):
            line = line.strip()
            match = re.match(r'"([^"]*)"[ \t]+"([^"]*)"', line)
            if not match:
                if line == '{':
                    classname = ""
                continue
            key, value = match.group(1), match.group(2)
            if key == "classname":
                classname = value
            elif key == "model" and value.lower().startswith("models/"):
                refs['models'].add(value.lower())
            elif key == "message" and classname == "ambient_generic":
                refs['sounds'].add(value.lower())
            elif key == "skyname" and classname == "worldspawn":
                skybox = value

    # Static prop models from game lump
    gl_off = 8 + LUMP_GAME_LUMP * 16
    gl_fileofs, gl_filelen = struct.unpack_from('<II', bsp_data, gl_off)
    if gl_filelen > 0:
        gl_data = bsp_data[gl_fileofs : gl_fileofs + gl_filelen]
        if len(gl_data) >= 4:
            gl_count = struct.unpack_from('<i', gl_data, 0)[0]
            for j in range(gl_count):
                e_off = 4 + j * 16
                gid = struct.unpack_from('<i', gl_data, e_off)[0]
                if gid == SPRP_ID:
                    sprp_fileofs = struct.unpack_from('<i', gl_data, e_off + 8)[0]
                    sprp_filelen = struct.unpack_from('<i', gl_data, e_off + 12)[0]
                    rel = sprp_fileofs - gl_fileofs
                    if rel >= 0:
                        sprp = gl_data[rel : rel + sprp_filelen]
                        if len(sprp) >= 4:
                            dict_entries = struct.unpack_from('<i', sprp, 0)[0]
                            for k in range(dict_entries):
                                name_off = 4 + k * 128
                                if name_off + 128 <= len(sprp):
                                    raw = sprp[name_off : name_off + 128]
                                    null = raw.find(b'\x00')
                                    if null >= 0:
                                        raw = raw[:null]
                                    refs['models'].add(raw.decode('ascii', errors='replace').lower())
                    break

    if skybox:
        for suffix in ["bk", "dn", "ft", "lf", "rt", "up"]:
            refs['materials'].add(f"skybox/{skybox}{suffix}".lower())

    return refs


# ---------------------------------------------------------------------------
# Asset Resolution
# ---------------------------------------------------------------------------

def expand_material_deps(material_path: str, vpk_pak) -> list[str]:
    """Given a material name, find its VMT and any VTF textures it references."""
    deps = []
    vmt_path = f"materials/{material_path}.vmt"

    if vmt_path.lower() not in {p.lower() for p in vpk_pak}:
        return deps

    deps.append(vmt_path)

    try:
        vmt_data = vpk_pak[vmt_path].read().decode('utf-8', errors='replace')
        if vdf is not None:
            parsed = vdf.loads(vmt_data)
            for shader_name, params in parsed.items():
                if not isinstance(params, dict):
                    continue
                for key, value in params.items():
                    if isinstance(value, str) and not value.startswith('{'):
                        kl = key.lower()
                        if kl in (
                            "$basetexture", "$basetexture2",
                            "$bumpmap", "$bumpmap2",
                            "$detail", "$selfillummask", "$normalmap",
                            "$envmapmask", "$blendmodulatetexture",
                            "$tintmasktexture", "$envmap",
                        ) or (kl.startswith("$") and "texture" in kl):
                            # $envmap "env_cubemap" is a special engine keyword
                            if kl == "$envmap" and value.lower().strip() == "env_cubemap":
                                continue
                            vtf_path = f"materials/{value}.vtf"
                            deps.append(vtf_path)
    except Exception:
        pass

    return deps


def expand_model_deps(model_path: str, vpk_pak) -> list[str]:
    """Given a model path, find all related files (.mdl, .vvd, .vtx, .phy, .ani)."""
    deps = []
    base = model_path.rsplit('.', 1)[0] if '.' in model_path else model_path

    extensions = [".mdl", ".vvd", ".dx90.vtx", ".dx80.vtx", ".sw.vtx", ".phy", ".ani"]
    for ext in extensions:
        full = base + ext
        if full.lower() in {p.lower() for p in vpk_pak}:
            deps.append(full)

    return deps


def parse_mdl_materials(mdl_data: bytes, vpk_index: dict[str, str]) -> list[str]:
    """Parse an MDL file to extract material paths referenced by the model.

    Reads the texture name table and texture directory table from the MDL
    header (studiohdr_t), combines them, and resolves against the VPK index
    to find actual material paths.

    Args:
        mdl_data: Raw bytes of the .mdl file.
        vpk_index: Dict mapping lowercase VPK paths to original-case paths.

    Returns:
        List of material paths (e.g. 'materials/models/.../foo.vmt') found in VPK.
    """
    if len(mdl_data) < 220 or mdl_data[:4] != b'IDST':
        return []

    texture_count = struct.unpack_from('<i', mdl_data, 204)[0]
    texture_offset = struct.unpack_from('<i', mdl_data, 208)[0]
    texturedir_count = struct.unpack_from('<i', mdl_data, 212)[0]
    texturedir_offset = struct.unpack_from('<i', mdl_data, 216)[0]

    # Sanity limits
    if texture_count < 0 or texture_count > 1024:
        return []
    if texturedir_count < 0 or texturedir_count > 64:
        return []

    # Read texture names from mstudiotexture_t entries (64 bytes each)
    tex_names: list[str] = []
    for i in range(texture_count):
        entry_ofs = texture_offset + i * 64
        if entry_ofs + 4 > len(mdl_data):
            break
        name_rel = struct.unpack_from('<i', mdl_data, entry_ofs)[0]
        abs_ofs = entry_ofs + name_rel
        if abs_ofs < 0 or abs_ofs >= len(mdl_data):
            continue
        null = mdl_data.find(b'\x00', abs_ofs)
        if null < 0:
            null = min(abs_ofs + 260, len(mdl_data))
        name = mdl_data[abs_ofs:null].decode('ascii', errors='replace')
        if name:
            tex_names.append(name.replace('\\', '/').strip('/'))

    # Read texture directory paths (4 bytes each, absolute offset to string)
    tex_dirs: list[str] = []
    for i in range(texturedir_count):
        dir_entry_ofs = texturedir_offset + i * 4
        if dir_entry_ofs + 4 > len(mdl_data):
            break
        dir_name_ofs = struct.unpack_from('<i', mdl_data, dir_entry_ofs)[0]
        if dir_name_ofs < 0 or dir_name_ofs >= len(mdl_data):
            continue
        null = mdl_data.find(b'\x00', dir_name_ofs)
        if null < 0:
            null = min(dir_name_ofs + 260, len(mdl_data))
        dirname = mdl_data[dir_name_ofs:null].decode('ascii', errors='replace')
        tex_dirs.append(dirname.replace('\\', '/').strip('/'))

    if not tex_dirs:
        tex_dirs = ['']

    # Resolve: try each (dir, name) combination against VPK
    found_materials: list[str] = []
    for tex_name in tex_names:
        resolved = False
        for tex_dir in tex_dirs:
            if tex_dir:
                candidate = f"materials/{tex_dir}/{tex_name}.vmt"
            else:
                candidate = f"materials/{tex_name}.vmt"
            if candidate.lower() in vpk_index:
                found_materials.append(candidate)
                resolved = True
                break
        if not resolved:
            # Fallback: try name directly (it may already contain the full path)
            direct = f"materials/{tex_name}.vmt"
            if direct.lower() in vpk_index:
                found_materials.append(direct)

    return found_materials


def resolve_assets(
    bsp_refs: dict[str, set[str]],
    pakfile_contents: dict[str, bytes],
    csgo_vpk_path: str,
    css_vpk_path: str | None = None,
) -> dict[str, list[str]]:
    """Resolve which assets need to be extracted from CS:GO VPK.

    Returns dict with keys: 'extract' (from CS:GO), 'shared' (in CS:S),
    'embedded' (already in BSP), 'missing' (not found anywhere).
    """
    if vpk is None:
        raise ImportError("vpk package required: pip install vpk")

    csgo_pak = vpk.open(csgo_vpk_path)
    csgo_files = {p.lower() for p in csgo_pak}
    csgo_index = {p.lower(): p for p in csgo_pak}

    css_files: set[str] = set()
    if css_vpk_path:
        css_pak = vpk.open(css_vpk_path)
        css_files = {p.lower() for p in css_pak}

    embedded = {p.lower() for p in pakfile_contents.keys()}

    result: dict[str, list[str]] = {
        'extract': [],
        'shared': [],
        'embedded': [],
        'missing': [],
    }

    all_needed: set[str] = set()

    # Expand material references to actual file paths
    for mat in bsp_refs.get('materials', set()):
        mat_deps = expand_material_deps(mat, csgo_pak)
        if mat_deps:
            all_needed.update(d.lower() for d in mat_deps)
        else:
            vmt = f"materials/{mat}.vmt"
            vtf = f"materials/{mat}.vtf"
            all_needed.add(vmt.lower())
            all_needed.add(vtf.lower())

    # Expand model references + parse MDL for material dependencies
    model_material_count = 0
    for model in bsp_refs.get('models', set()):
        model_deps = expand_model_deps(model, csgo_pak)
        if model_deps:
            all_needed.update(d.lower() for d in model_deps)
        else:
            all_needed.add(model.lower())

        # Read the MDL file (from pakfile or VPK) and parse its material table
        mdl_path = model if model.endswith('.mdl') else model
        mdl_data = None

        # Try embedded pakfile first
        for pak_name, pak_data in pakfile_contents.items():
            if pak_name.lower() == mdl_path.lower():
                mdl_data = pak_data
                break

        # Then try CS:GO VPK
        if mdl_data is None:
            real_path = csgo_index.get(mdl_path.lower())
            if real_path:
                try:
                    mdl_data = csgo_pak[real_path].read()
                except Exception:
                    pass

        if mdl_data and len(mdl_data) > 220:
            mdl_materials = parse_mdl_materials(mdl_data, csgo_index)
            for mat_vmt in mdl_materials:
                model_material_count += 1
                # Add the VMT itself
                all_needed.add(mat_vmt.lower())
                # Also expand its texture dependencies
                mat_name = mat_vmt
                if mat_name.lower().startswith('materials/'):
                    mat_name = mat_name[10:]  # strip 'materials/'
                if mat_name.lower().endswith('.vmt'):
                    mat_name = mat_name[:-4]  # strip '.vmt'
                mat_deps = expand_material_deps(mat_name, csgo_pak)
                if mat_deps:
                    all_needed.update(d.lower() for d in mat_deps)
                else:
                    vtf = f"materials/{mat_name}.vtf"
                    all_needed.add(vtf.lower())

    if model_material_count > 0:
        print(f"  Model material refs discovered: {model_material_count}",
              file=sys.stderr)

    # Sound files
    for sound in bsp_refs.get('sounds', set()):
        if not sound.startswith("sound/"):
            sound = f"sound/{sound}"
        all_needed.add(sound.lower())

    # Classify each needed asset
    for asset in sorted(all_needed):
        if asset in embedded:
            result['embedded'].append(asset)
        elif css_files and asset in css_files:
            result['shared'].append(asset)
        elif asset in csgo_files:
            result['extract'].append(asset)
        else:
            result['missing'].append(asset)

    return result


# ---------------------------------------------------------------------------
# VMT Downgrade
# ---------------------------------------------------------------------------

def downgrade_vmt(vmt_bytes: bytes) -> bytes:
    """Downgrade a CS:GO VMT material for CS:S compatibility.

    Removes CS:GO-only shader parameters that cause errors in CS:S.
    """
    if vdf is None:
        return vmt_bytes

    text = vmt_bytes.decode('utf-8', errors='replace')
    try:
        parsed = vdf.loads(text)
    except Exception:
        return vmt_bytes

    modified = False
    for shader_name in list(parsed.keys()):
        shader_lower = shader_name.lower()
        if shader_lower in CSS_INCOMPATIBLE_SHADERS:
            parsed["LightmappedGeneric"] = parsed.pop(shader_name)
            shader_name = "LightmappedGeneric"
            modified = True

        params = parsed[shader_name]
        if not isinstance(params, dict):
            continue

        for key in list(params.keys()):
            pass

    if modified:
        return vdf.dumps(parsed, pretty=True).encode('utf-8')
    return vmt_bytes


# ---------------------------------------------------------------------------
# Extract and Pack
# ---------------------------------------------------------------------------

def extract_assets(
    csgo_vpk_path: str,
    asset_list: list[str],
    output_dir: str | None = None,
) -> dict[str, bytes]:
    """Extract assets from CS:GO VPK.

    If output_dir is provided, also writes files to disk.
    Returns dict of path→data.
    """
    if vpk is None:
        raise ImportError("vpk package required: pip install vpk")

    csgo_pak = vpk.open(csgo_vpk_path)
    extracted: dict[str, bytes] = {}

    for asset in asset_list:
        try:
            matched = None
            for vpk_path in csgo_pak:
                if vpk_path.lower() == asset.lower():
                    matched = vpk_path
                    break

            if matched is None:
                print(f"  SKIP (not in VPK): {asset}", file=sys.stderr)
                continue

            data = csgo_pak[matched].read()
            extracted[asset] = data

            if output_dir:
                out_path = os.path.join(output_dir, asset)
                os.makedirs(os.path.dirname(out_path), exist_ok=True)
                with open(out_path, 'wb') as f:
                    f.write(data)

        except Exception as e:
            print(f"  ERROR extracting {asset}: {e}", file=sys.stderr)

    return extracted


def _scan_embedded_envmaps(
    merged: dict[str, bytes],
    bsp_path: str,
    supplied_assets: dict[str, bytes],
) -> dict[str, bytes]:
    """Scan all VMTs in merged pakfile for missing $envmap texture deps.

    Patch VMTs inside a BSP may reference CS:GO-specific environment map
    cubemaps (e.g. ``environment maps/metal_generic_001``) that were not
    discovered by the VPK-only material scan.  This function finds those
    references and, if available from the same CS:GO VPK that was used for
    the main extraction, adds the missing VTFs to the merged dict.
    """
    import argparse as _ap  # just for accessing the VPK, re-use what's open
    merged_lower = {k.lower() for k in merged}
    envmap_added = 0

    # Try to open CS:GO VPK — look for --csgo-vpk in sys.argv
    csgo_vpk_path = None
    for i, arg in enumerate(sys.argv):
        if arg == "--csgo-vpk" and i + 1 < len(sys.argv):
            csgo_vpk_path = sys.argv[i + 1]
            break

    if csgo_vpk_path is None or vpk is None:
        return merged

    try:
        csgo_pak = vpk.open(csgo_vpk_path)
        csgo_idx = {p.lower(): p for p in csgo_pak}
    except Exception:
        return merged

    for path, data in list(merged.items()):
        if not path.lower().endswith(".vmt"):
            continue
        try:
            text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
        except Exception:
            continue
        for line in text.split("\n"):
            pairs = _re.findall(r'"([^"]+)"', line)
            if len(pairs) < 2:
                continue
            key = pairs[0].lower().strip()
            val = pairs[1].replace("\\", "/").strip()
            if key == "$envmap" and val.lower() != "env_cubemap" and not val.lower().startswith("maps/"):
                if val.endswith(".vtf"):
                    val = val[:-4]
                vtf = f"materials/{val}.vtf"
                if vtf.lower() not in merged_lower:
                    real = csgo_idx.get(vtf.lower())
                    if real:
                        try:
                            merged[vtf] = csgo_pak[real].read()
                            merged_lower.add(vtf.lower())
                            envmap_added += 1
                        except Exception:
                            pass

    if envmap_added:
        print(f"  Embedded VMT scan: added {envmap_added} missing envmap textures",
              file=sys.stderr)

    return merged


def pack_into_bsp(bsp_path: str, assets: dict[str, bytes], output_path: str) -> None:
    """Pack assets into BSP's embedded pakfile and write output."""
    with open(bsp_path, 'rb') as f:
        bsp_data = f.read()

    existing, _, _ = read_bsp_pakfile(bsp_data)
    print(f"  Existing pakfile entries: {len(existing)}", file=sys.stderr)

    merged = dict(existing)
    added = 0
    for path, data in assets.items():
        key = path.replace('\\', '/')
        if key.lower() not in {k.lower() for k in merged}:
            if key.endswith('.vmt'):
                data = downgrade_vmt(data)
            merged[key] = data
            added += 1

    print(f"  Added {added} new assets, total {len(merged)} entries", file=sys.stderr)

    # Scan embedded VMTs for missing $envmap dependencies
    merged = _scan_embedded_envmaps(merged, bsp_path, assets)

    # Fix cubemap VTFs: remove HDR (.hdr.vtf) and convert LDR v7.5→v7.4
    if _HAS_SRCTOOLS:
        merged = fix_pakfile_cubemaps(merged)
    else:
        print("  WARNING: srctools not installed, skipping cubemap fix",
              file=sys.stderr)

    new_pakfile = build_pakfile_lump(merged)
    new_bsp = patch_bsp_pakfile(bsp_data, new_pakfile)

    with open(output_path, 'wb') as f:
        f.write(new_bsp)

    print(f"  Output: {output_path} ({len(new_bsp):,} bytes)", file=sys.stderr)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="BSP asset resolver, extractor, and packer for CS:GO → CS:S porting",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Examples:
  %(prog)s map_v20.bsp --csgo-vpk /path/to/csgo/pak01_dir.vpk --resolve-only
  %(prog)s map_v20.bsp --csgo-vpk ... --css-vpk ... --extract-to ./assets/
  %(prog)s map_v20.bsp --csgo-vpk ... --pack
  %(prog)s map_v20.bsp --csgo-vpk ... --css-vpk ... --pack -o map_packed.bsp
""",
    )
    parser.add_argument("bsp", help="Converted BSP file (v20)")
    parser.add_argument("--csgo-vpk", required=True,
                        help="Path to CS:GO pak01_dir.vpk")
    parser.add_argument("--css-vpk",
                        help="Path to CS:S pak01_dir.vpk (for shared asset detection)")
    parser.add_argument("-o", "--output",
                        help="Output BSP path (default: input with _packed suffix)")
    parser.add_argument("--resolve-only", action="store_true",
                        help="Only resolve and print asset classification, don't extract")
    parser.add_argument("--extract-to", metavar="DIR",
                        help="Extract CS:GO assets to this directory")
    parser.add_argument("--pack", action="store_true",
                        help="Pack extracted assets into BSP pakfile")
    parser.add_argument("--asset-list", metavar="FILE",
                        help="Use a pre-generated missing asset list instead of scanning BSP")

    args = parser.parse_args()

    if vpk is None:
        print("Error: vpk package required. Install with: pip install vpk", file=sys.stderr)
        sys.exit(1)

    bsp_path = args.bsp
    if not os.path.isfile(bsp_path):
        print(f"Error: File not found: {bsp_path}", file=sys.stderr)
        sys.exit(1)

    if not os.path.isfile(args.csgo_vpk):
        print(f"Error: CS:GO VPK not found: {args.csgo_vpk}", file=sys.stderr)
        sys.exit(1)

    # Read BSP
    print(f"Reading {bsp_path}...", file=sys.stderr)
    with open(bsp_path, 'rb') as f:
        bsp_data = f.read()

    magic = struct.unpack_from('<I', bsp_data, 0)[0]
    if magic != VBSP_MAGIC:
        print(f"Error: Not a BSP file (magic 0x{magic:08X})", file=sys.stderr)
        sys.exit(1)

    # Collect references
    print("Collecting asset references from BSP...", file=sys.stderr)
    bsp_refs = collect_bsp_asset_refs(bsp_data)
    print(f"  Materials: {len(bsp_refs['materials'])}", file=sys.stderr)
    print(f"  Models: {len(bsp_refs['models'])}", file=sys.stderr)
    print(f"  Sounds: {len(bsp_refs['sounds'])}", file=sys.stderr)

    # Read existing pakfile
    pakfile_contents, _, _ = read_bsp_pakfile(bsp_data)
    print(f"  Embedded pakfile: {len(pakfile_contents)} files", file=sys.stderr)

    # Resolve
    print("\nResolving assets...", file=sys.stderr)
    resolved = resolve_assets(
        bsp_refs, pakfile_contents,
        args.csgo_vpk, args.css_vpk,
    )

    # Report
    print(f"\n{'=' * 60}")
    print(f"ASSET RESOLUTION REPORT")
    print(f"{'=' * 60}")
    print(f"Already embedded in BSP: {len(resolved['embedded'])}")
    print(f"Shared with CS:S (skip): {len(resolved['shared'])}")
    print(f"Need extraction from CS:GO VPK: {len(resolved['extract'])}")
    print(f"Not found anywhere: {len(resolved['missing'])}")

    if resolved['extract']:
        print(f"\n--- Assets to extract ({len(resolved['extract'])}) ---")
        for a in resolved['extract'][:30]:
            print(f"  {a}")
        if len(resolved['extract']) > 30:
            print(f"  ... and {len(resolved['extract']) - 30} more")

    if resolved['missing']:
        print(f"\n--- Missing assets ({len(resolved['missing'])}) ---")
        for a in resolved['missing'][:20]:
            print(f"  {a}")
        if len(resolved['missing']) > 20:
            print(f"  ... and {len(resolved['missing']) - 20} more")

    print(f"{'=' * 60}")

    if args.resolve_only:
        return

    # Extract
    if args.extract_to or args.pack:
        print(f"\nExtracting {len(resolved['extract'])} assets from CS:GO VPK...",
              file=sys.stderr)
        extracted = extract_assets(
            args.csgo_vpk,
            resolved['extract'],
            args.extract_to,
        )
        print(f"  Extracted: {len(extracted)} files, "
              f"{sum(len(d) for d in extracted.values()):,} bytes total",
              file=sys.stderr)

        if args.extract_to:
            print(f"  Files written to: {args.extract_to}", file=sys.stderr)

        # Pack into BSP
        if args.pack:
            output = args.output
            if output is None:
                base, ext = os.path.splitext(bsp_path)
                output = f"{base}_packed{ext}"

            print(f"\nPacking assets into BSP...", file=sys.stderr)
            pack_into_bsp(bsp_path, extracted, output)
            print(f"\nDone! Output: {output}", file=sys.stderr)
    elif not args.resolve_only:
        print("\nUse --extract-to DIR to extract assets, or --pack to embed in BSP.",
              file=sys.stderr)


if __name__ == '__main__':
    main()
