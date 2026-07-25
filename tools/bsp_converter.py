#!/usr/bin/env python3
"""
CS:GO BSP v21 to GMod BSP v20 converter.

Handles LZMA decompression, static prop downgrade (any version -> v6),
entity fixup for CS:S/GMod compatibility, and asset dependency analysis.

Usage:
    python bsp_converter.py input.bsp output.bsp
    python bsp_converter.py input.bsp --info
    python bsp_converter.py output.bsp --verify
    python bsp_converter.py input.bsp output.bsp --fixup-entities --analyze-assets
"""

from __future__ import annotations

import argparse
import io
import lzma
import os
import re
import struct
import sys
import zipfile
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

VBSP_MAGIC = 0x50534256       # b'VBSP' as little-endian uint32
LZMA_MAGIC = 0x414D5A4C       # b'LZMA' as little-endian uint32
SPRP_ID = 0x73707270          # b'sprp' as little-endian int32
HEADER_SIZE = 1036
LUMP_COUNT = 64

LUMP_ENTITIES = 0
LUMP_GAME_LUMP = 35
LUMP_PAKFILE = 40
LUMP_TEXDATA_STRING_DATA = 43
LUMP_TEXDATA_STRING_TABLE = 44

# Lumps that exist only in v21 and must be stripped for v20
V21_STRIP_LUMPS = {22, 23, 49, 59, 60, 61, 62, 63}

STATIC_PROP_V6_SIZE = 64

LUMP_NAMES = {
    0: "ENTITIES", 1: "PLANES", 2: "TEXDATA", 3: "VERTEXES",
    4: "VISIBILITY", 5: "NODES", 6: "TEXINFO", 7: "FACES",
    8: "LIGHTING", 9: "OCCLUSION", 10: "LEAFS", 11: "FACEIDS",
    12: "EDGES", 13: "SURFEDGES", 14: "MODELS", 15: "WORLDLIGHTS",
    16: "LEAFFACES", 17: "LEAFBRUSHES", 18: "BRUSHES", 19: "BRUSHSIDES",
    20: "AREAS", 21: "AREAPORTALS", 22: "PROPCOLLISION", 23: "PROPHULLS",
    24: "FAKEENTITIES/PROPHULLVERTS", 25: "PROPTRIS/PHYSDISP",
    26: "DISP_VERTS", 27: "DISP_LIGHTMAP_ALPHAS",
    28: "DISP_TRIS", 29: "DISP_LIGHTMAP_SAMPLE_POS",
    30: "GAME_LUMP_PLACEHOLDER", 31: "LEAFWATERDATA",
    32: "PRIMITIVES", 33: "PRIMVERTS", 34: "PRIMINDICES",
    35: "GAME_LUMP", 36: "LIGHTMAPPAGES/PAKFILE_ALT",
    37: "LIGHTMAPPAGEINFOS", 38: "LEAFAMBIENTINDEX_HDR",
    39: "LEAFAMBIENTINDEX", 40: "PAKFILE",
    41: "CLIPPORTALVERTS", 42: "CUBEMAPS",
    43: "TEXDATA_STRING_DATA", 44: "TEXDATA_STRING_TABLE",
    45: "OVERLAYS", 46: "LEAFMINDISTTOWATER",
    47: "FACE_MACRO_TEXTURE_INFO", 48: "DISP_TRIS_TAG",
    49: "PHYSCOLLIDESURFACE/PROP_BLOB", 50: "WATEROVERLAYS",
    51: "LEAF_AMBIENT_INDEX_HDR_2/LIGHTMAPPAGE_INFOS",
    52: "LEAF_AMBIENT_INDEX_2/DISP_LIGHTMAP_HEADERS",
    53: "LIGHTING_HDR", 54: "WORLDLIGHTS_HDR",
    55: "LEAF_AMBIENT_LIGHTING_HDR", 56: "LEAF_AMBIENT_LIGHTING",
    57: "XZIPPAKFILE/FACES_HDR", 58: "MAP_FLAGS",
    59: "OVERLAY_FADES", 60: "OVERLAY_SYS_LEVELS",
    61: "PHYSLEVEL", 62: "DISP_MULTIBLEND",
    63: "UNKNOWN_63",
}

# ---------------------------------------------------------------------------
# Entity fixup constants
# ---------------------------------------------------------------------------

REMOVE_CLASSNAMES = {
    "env_cs_place", "func_instance_io_proxy", "func_nav_blocker",
    "hostage_entity", "info_hostage_spawn",
    "info_game_event_proxy", "func_survival_c4_target",
    "env_screenoverlay", "game_round_end",
    "env_instructor_hint", "point_give_ammo",
}

REMOVE_CLASSNAME_PREFIXES = ["point_dz_"]

ENTITY_REPLACEMENTS = {
    "point_viewcontrol_multiplayer": "point_viewcontrol",
}

REMOVE_KEYVALUES = {"allowct", "allowt", "hazardtype", "uselandmarkangles", "filtername2"}

# I/O Output names that reference CS:GO-only entity inputs (cleaned during fixup)
CSGO_ONLY_INPUTS = {"ShowHint", "EndHint", "GiveAmmo"}

WEAPON_MAP = {
    "weapon_hkp2000": "weapon_usp",
    "weapon_p250": "weapon_p228",
    "weapon_ssg08": "weapon_scout",
    "weapon_scar20": "weapon_sg550",
    "weapon_mp9": "weapon_tmp",
    "weapon_mp7": "weapon_mp5navy",
    "weapon_mag7": "weapon_m3",
    "weapon_nova": "weapon_m3",
    "weapon_sawedoff": "weapon_xm1014",
    "weapon_negev": "weapon_m249",
    "weapon_bizon": "weapon_p90",
    "weapon_tec9": "weapon_elite",
    "weapon_cz75a": "weapon_fiveseven",
    "weapon_molotov": "weapon_hegrenade",
    "weapon_incgrenade": "weapon_hegrenade",
    "weapon_revolver": "weapon_deagle",
    "weapon_mp5sd": "weapon_mp5navy",
    "weapon_m4a1_silencer": "weapon_m4a1",
    "weapon_usp_silencer": "weapon_usp",
}

REMOVE_WEAPONS = {
    "weapon_decoy", "weapon_taser", "weapon_healthshot", "weapon_shield",
}

# Asset analysis prefixes
CSGO_ONLY_PREFIXES = [
    "csgo/", "models/props_survival/", "models/props_junk/",
    "models/weapons/v_models/",
]

SHARED_PREFIXES = ["tools/", "sprites/", "effects/"]


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class LumpHeader:
    fileofs: int
    filelen: int
    version: int
    fourCC: bytes  # 4 bytes

@dataclass
class BSPHeader:
    magic: int
    version: int
    lumps: list  # list[LumpHeader], 64 entries
    map_revision: int

@dataclass
class GameLumpEntry:
    id: int
    flags: int
    version: int
    fileofs: int
    filelen: int


# ---------------------------------------------------------------------------
# Core BSP functions
# ---------------------------------------------------------------------------

def parse_header(data: bytes) -> BSPHeader:
    """Parse the 1036-byte BSP header."""
    if len(data) < HEADER_SIZE:
        raise ValueError(f"File too small for BSP header: {len(data)} bytes")
    magic, version = struct.unpack_from('<II', data, 0)
    lumps: list[LumpHeader] = []
    for i in range(LUMP_COUNT):
        offset = 8 + i * 16
        fileofs, filelen, ver = struct.unpack_from('<IIi', data, offset)
        fourCC = data[offset + 12 : offset + 16]
        lumps.append(LumpHeader(fileofs=fileofs, filelen=filelen, version=ver, fourCC=fourCC))
    map_revision = struct.unpack_from('<I', data, 8 + LUMP_COUNT * 16)[0]
    return BSPHeader(magic=magic, version=version, lumps=lumps, map_revision=map_revision)


def decompress_valve_lzma(raw: bytes) -> bytes:
    """Decompress Valve's custom LZMA format (17-byte header + payload)."""
    if len(raw) < 17:
        raise ValueError(f"LZMA data too short: {len(raw)} bytes")
    magic, actual_size, lzma_size = struct.unpack_from('<III', raw, 0)
    if magic != LZMA_MAGIC:
        raise ValueError(f"Bad LZMA magic: 0x{magic:08X}")
    properties = raw[12:17]
    payload = raw[17 : 17 + lzma_size]
    # Build LZMA FORMAT_ALONE header: 5 bytes props + 8 bytes uncompressed size (uint64 LE)
    header = properties + struct.pack('<Q', actual_size)
    result = lzma.decompress(header + payload, format=lzma.FORMAT_ALONE)
    if len(result) != actual_size:
        print(f"  WARNING: LZMA decompressed {len(result)} bytes, expected {actual_size}",
              file=sys.stderr)
    return result


def read_all_lumps(data: bytes, header: BSPHeader) -> list[bytes]:
    """Read and decompress all 64 lumps from the BSP data."""
    lumps_data: list[bytes] = []
    for i in range(LUMP_COUNT):
        lh = header.lumps[i]
        if lh.filelen == 0:
            lumps_data.append(b"")
        elif lh.fourCC != b'\x00\x00\x00\x00':
            raw = data[lh.fileofs : lh.fileofs + lh.filelen]
            try:
                decompressed = decompress_valve_lzma(raw)
                lumps_data.append(decompressed)
                print(f"  Lump {i:2d}: decompressed {lh.filelen} -> {len(decompressed)} bytes",
                      file=sys.stderr)
            except Exception as e:
                print(f"  WARNING: Failed to decompress lump {i}: {e}", file=sys.stderr)
                lumps_data.append(raw)
        else:
            lumps_data.append(data[lh.fileofs : lh.fileofs + lh.filelen])
    return lumps_data


def _parse_game_lump_entries(game_lump_data: bytes) -> tuple[int, list[GameLumpEntry]]:
    """Parse the game lump container header and return (lumpCount, entries)."""
    lump_count = struct.unpack_from('<i', game_lump_data, 0)[0]
    entries: list[GameLumpEntry] = []
    for i in range(lump_count):
        off = 4 + i * 16
        gid, flags, version, fileofs, filelen = struct.unpack_from('<iHHii', game_lump_data, off)
        entries.append(GameLumpEntry(id=gid, flags=flags, version=version,
                                     fileofs=fileofs, filelen=filelen))
    return lump_count, entries


def convert_static_props(game_lump_data: bytes, original_gl_fileofs: int) -> bytes:
    """Convert static props to v6 format and rebuild the game lump."""
    if len(game_lump_data) < 4:
        return game_lump_data

    lump_count, entries = _parse_game_lump_entries(game_lump_data)
    container_header_size = 4 + lump_count * 16

    # Find sprp entry
    sprp_idx = -1
    for i, entry in enumerate(entries):
        if entry.id == SPRP_ID:
            sprp_idx = i
            break

    if sprp_idx < 0:
        print("  No sprp game lump found, skipping static prop conversion.", file=sys.stderr)
        return game_lump_data

    sprp = entries[sprp_idx]
    print(f"  Found sprp: version={sprp.version}, filelen={sprp.filelen}, "
          f"fileofs=0x{sprp.fileofs:X}", file=sys.stderr)

    if sprp.version <= 6:
        print(f"  Static props already v{sprp.version}, no conversion needed.", file=sys.stderr)
        # Still rebuild to fix offsets
    # Compute relative offset of sprp data within game lump bytes
    sprp_rel_offset = sprp.fileofs - original_gl_fileofs
    if sprp_rel_offset < 0 or sprp_rel_offset + sprp.filelen > len(game_lump_data):
        print(f"  WARNING: sprp data out of bounds (rel_offset={sprp_rel_offset}, "
              f"filelen={sprp.filelen}, gl_size={len(game_lump_data)}). "
              f"Attempting best effort.", file=sys.stderr)
        sprp_rel_offset = max(0, sprp_rel_offset)

    sprp_data = game_lump_data[sprp_rel_offset : sprp_rel_offset + sprp.filelen]

    # Parse sprp internal layout
    pos = 0
    dict_entries = struct.unpack_from('<i', sprp_data, pos)[0]
    pos += 4
    dict_data_start = 0
    dict_data_end = pos + dict_entries * 128
    names_raw = sprp_data[pos : dict_data_end]
    pos = dict_data_end

    leaf_entries = struct.unpack_from('<i', sprp_data, pos)[0]
    pos += 4
    leaf_data_end = pos + leaf_entries * 2
    leaves_raw = sprp_data[pos : leaf_data_end]
    pos = leaf_data_end

    prop_entries = struct.unpack_from('<i', sprp_data, pos)[0]
    pos += 4

    print(f"  sprp: {dict_entries} models, {leaf_entries} leaves, {prop_entries} props",
          file=sys.stderr)

    # Detect per-prop size
    dict_size = 4 + dict_entries * 128
    leaf_size = 4 + leaf_entries * 2
    prop_count_size = 4
    total_header = dict_size + leaf_size + prop_count_size
    props_total = sprp.filelen - total_header

    if prop_entries > 0:
        per_prop_size = props_total // prop_entries
        remainder = props_total % prop_entries
        if remainder != 0:
            print(f"  WARNING: prop data not evenly divisible "
                  f"({props_total} / {prop_entries} = {per_prop_size} remainder {remainder})",
                  file=sys.stderr)
    else:
        per_prop_size = 0

    print(f"  Detected per-prop size: {per_prop_size} bytes (v6 target: {STATIC_PROP_V6_SIZE})",
          file=sys.stderr)

    # Truncate or pad each prop to 64 bytes
    new_props = bytearray()
    props_start = pos
    for i in range(prop_entries):
        prop_offset = props_start + i * per_prop_size
        prop_raw = sprp_data[prop_offset : prop_offset + per_prop_size]
        if per_prop_size >= STATIC_PROP_V6_SIZE:
            new_props.extend(prop_raw[:STATIC_PROP_V6_SIZE])
        else:
            # Older/smaller version: copy what we have and pad with zeros
            padded = bytearray(STATIC_PROP_V6_SIZE)
            padded[:len(prop_raw)] = prop_raw
            new_props.extend(padded)

    # Rebuild sprp data
    new_sprp = bytearray()
    new_sprp.extend(struct.pack('<i', dict_entries))
    new_sprp.extend(names_raw)
    new_sprp.extend(struct.pack('<i', leaf_entries))
    new_sprp.extend(leaves_raw)
    new_sprp.extend(struct.pack('<i', prop_entries))
    new_sprp.extend(new_props)

    # Update sprp entry
    entries[sprp_idx] = GameLumpEntry(
        id=SPRP_ID, flags=sprp.flags, version=6,
        fileofs=0,  # placeholder, will be patched later
        filelen=len(new_sprp),
    )

    # Rebuild game lump: container header + sub-lump data blocks
    # Parse the original entries once to get the original offsets for non-sprp sub-lumps
    _, original_entries = _parse_game_lump_entries(game_lump_data)

    # Build mapping from entry index to its data
    sub_lump_data: dict[int, bytes] = {}
    for i in range(lump_count):
        if i == sprp_idx:
            sub_lump_data[i] = bytes(new_sprp)
        else:
            orig_e = original_entries[i]
            rel_off = orig_e.fileofs - original_gl_fileofs
            if rel_off >= 0 and orig_e.filelen > 0:
                sub_lump_data[i] = game_lump_data[rel_off : rel_off + orig_e.filelen]
            else:
                sub_lump_data[i] = b""

    # Build the output: container header then data blocks in entry order
    # The container header has placeholder fileofs values; they will be patched
    # by patch_game_lump_offsets after we know the absolute position.
    new_container_header_size = 4 + lump_count * 16
    data_section = bytearray()
    data_offsets: list[int] = []  # relative offset from start of game lump for each sub-lump

    for i in range(lump_count):
        data_offsets.append(new_container_header_size + len(data_section))
        data_section.extend(sub_lump_data[i])

    # Write container header with placeholder absolute offsets (will be patched)
    header_buf = bytearray()
    header_buf.extend(struct.pack('<i', lump_count))
    for i in range(lump_count):
        e = entries[i]
        # Store the relative offset as a placeholder; patch_game_lump_offsets will fix it
        header_buf.extend(struct.pack('<iHHii',
                                      e.id, e.flags, e.version,
                                      data_offsets[i],  # relative offset placeholder
                                      e.filelen if i == sprp_idx else len(sub_lump_data[i])))

    result = bytes(header_buf) + bytes(data_section)

    size_diff = len(result) - len(game_lump_data)
    print(f"  Game lump rebuilt: {len(game_lump_data)} -> {len(result)} bytes "
          f"(delta {size_diff:+d})", file=sys.stderr)
    return result


def patch_game_lump_offsets(game_lump_bytes: bytes, new_gl_abs_offset: int) -> bytes:
    """
    Patch the absolute fileofs values in each dgamelump_t entry
    now that we know the game lump's position in the output BSP.
    """
    buf = bytearray(game_lump_bytes)
    lump_count = struct.unpack_from('<i', buf, 0)[0]
    for i in range(lump_count):
        entry_off = 4 + i * 16
        # Read the relative offset we stored as placeholder
        rel_offset = struct.unpack_from('<i', buf, entry_off + 8)[0]
        # Convert to absolute offset in the BSP file
        abs_offset = new_gl_abs_offset + rel_offset
        struct.pack_into('<i', buf, entry_off + 8, abs_offset)
    return bytes(buf)


def build_bsp(lumps: list[bytes], lump_headers: list[LumpHeader],
              map_revision: int) -> bytes:
    """Build a complete BSP file from lump data blobs."""
    out = io.BytesIO()
    # Write placeholder header
    out.write(b'\x00' * HEADER_SIZE)

    new_headers: list[LumpHeader] = []
    game_lump_fileofs = 0

    for i in range(LUMP_COUNT):
        data = lumps[i]
        if len(data) == 0:
            new_headers.append(LumpHeader(fileofs=0, filelen=0,
                                          version=lump_headers[i].version,
                                          fourCC=b'\x00\x00\x00\x00'))
            continue

        # Pad to 4-byte alignment
        current_pos = out.tell()
        padding = (4 - (current_pos % 4)) % 4
        if padding:
            out.write(b'\x00' * padding)

        fileofs = out.tell()
        out.write(data)
        filelen = len(data)

        new_headers.append(LumpHeader(fileofs=fileofs, filelen=filelen,
                                      version=lump_headers[i].version,
                                      fourCC=b'\x00\x00\x00\x00'))

        if i == LUMP_GAME_LUMP:
            game_lump_fileofs = fileofs

    # Patch game lump offsets now that we know the absolute position
    if game_lump_fileofs > 0 and len(lumps[LUMP_GAME_LUMP]) > 0:
        patched = patch_game_lump_offsets(lumps[LUMP_GAME_LUMP], game_lump_fileofs)
        out.seek(game_lump_fileofs)
        out.write(patched)

    # Write final header
    out.seek(0)
    out.write(struct.pack('<II', VBSP_MAGIC, 20))  # magic + version 20
    for i in range(LUMP_COUNT):
        h = new_headers[i]
        out.write(struct.pack('<IIi4s', h.fileofs, h.filelen, h.version, h.fourCC))
    out.write(struct.pack('<I', map_revision))

    return out.getvalue()


# ---------------------------------------------------------------------------
# Entity fixup
# ---------------------------------------------------------------------------

def parse_entity_lump(data: bytes) -> list[list[tuple[str, str]]]:
    """
    Parse the entity lump text into a list of entities.
    Each entity is a list of (key, value) tuples to preserve order and
    allow duplicate keys (needed for entity I/O like multiple OnTrigger).
    """
    text = data.decode('ascii', errors='replace')
    # Remove trailing null
    text = text.rstrip('\x00')

    entities: list[list[tuple[str, str]]] = []
    current_entity: list[tuple[str, str]] | None = None

    for line in text.split('\n'):
        line = line.strip()
        if line == '{':
            current_entity = []
        elif line == '}':
            if current_entity is not None:
                entities.append(current_entity)
            current_entity = None
        elif current_entity is not None and line.startswith('"'):
            # Parse "key" "value" pair
            # Use a regex that handles escaped quotes properly
            match = re.match(r'"([^"]*)"[ \t]+"([^"]*)"', line)
            if match:
                current_entity.append((match.group(1), match.group(2)))
            else:
                # Fallback: try splitting on first '" "'
                parts = line.split('" "', 1)
                if len(parts) == 2:
                    key = parts[0].strip('"')
                    value = parts[1].strip('"')
                    current_entity.append((key, value))

    return entities


def serialize_entity_lump(entities: list[list[tuple[str, str]]]) -> bytes:
    """Serialize entities back to BSP entity lump format."""
    lines: list[str] = []
    for ent in entities:
        lines.append('{')
        for key, value in ent:
            lines.append(f'"{key}" "{value}"')
        lines.append('}')
    text = '\n'.join(lines) + '\n\x00'
    return text.encode('ascii', errors='replace')


def _entity_has_outputs(ent: list[tuple[str, str]]) -> bool:
    """Check if an entity has any Output connections (OnX keyvalues)."""
    for key, value in ent:
        if key.startswith("On") and "," in value:
            return True
    return False


def fixup_entities(entity_bytes: bytes) -> bytes:
    """Apply CS:GO -> CS:S/GMod entity fixups."""
    entities = parse_entity_lump(entity_bytes)
    original_count = len(entities)

    removed_count = 0
    replaced_count = 0
    weapon_remapped = 0
    equip_kv_remapped = 0
    kv_removed = 0
    money_converted = 0

    new_entities: list[list[tuple[str, str]]] = []

    for ent in entities:
        # Get classname
        classname = ""
        for key, value in ent:
            if key == "classname":
                classname = value
                break

        # Check removal conditions
        if classname in REMOVE_CLASSNAMES:
            print(f"  Entity removed: {classname}", file=sys.stderr)
            removed_count += 1
            continue

        if classname in REMOVE_WEAPONS:
            print(f"  Weapon entity removed: {classname}", file=sys.stderr)
            removed_count += 1
            continue

        if any(classname.startswith(prefix) for prefix in REMOVE_CLASSNAME_PREFIXES):
            print(f"  Entity removed (prefix match): {classname}", file=sys.stderr)
            removed_count += 1
            continue

        # game_money: convert to logic_relay if it has outputs, otherwise delete
        if classname == "game_money":
            if _entity_has_outputs(ent):
                new_kvs = [(k, v) if k != "classname" else (k, "logic_relay") for k, v in ent]
                new_entities.append(new_kvs)
                money_converted += 1
                print(f"  game_money -> logic_relay (has outputs)", file=sys.stderr)
            else:
                removed_count += 1
                print(f"  game_money removed (no outputs)", file=sys.stderr)
            continue

        # Apply entity classname replacements
        if classname in ENTITY_REPLACEMENTS:
            new_classname = ENTITY_REPLACEMENTS[classname]
            print(f"  Entity replaced: {classname} -> {new_classname}", file=sys.stderr)
            replaced_count += 1
            classname = new_classname

        # Apply weapon remapping and keyvalue filtering
        new_kvs: list[tuple[str, str]] = []
        for key, value in ent:
            # Remove blacklisted keyvalues
            if key.lower() in REMOVE_KEYVALUES:
                kv_removed += 1
                continue

            # Remap classname (weapon entities or entity replacements)
            if key == "classname":
                if value in WEAPON_MAP:
                    old_name = value
                    value = WEAPON_MAP[value]
                    print(f"  Weapon remapped: {old_name} -> {value}", file=sys.stderr)
                    weapon_remapped += 1
                elif value in ENTITY_REPLACEMENTS:
                    value = ENTITY_REPLACEMENTS[value]

            # game_player_equip: weapon names are stored as keyvalue KEYS
            if classname == "game_player_equip" and key in WEAPON_MAP:
                old_key = key
                key = WEAPON_MAP[key]
                print(f"  game_player_equip key remapped: {old_key} -> {key}", file=sys.stderr)
                equip_kv_remapped += 1
            elif classname == "game_player_equip" and key in REMOVE_WEAPONS:
                print(f"  game_player_equip key removed: {key}", file=sys.stderr)
                kv_removed += 1
                continue

            new_kvs.append((key, value))

        new_entities.append(new_kvs)

    print(f"  Entity fixup: {removed_count} removed, {replaced_count} replaced, "
          f"{weapon_remapped} weapons remapped, {equip_kv_remapped} equip keys remapped, "
          f"{money_converted} game_money->logic_relay, "
          f"{kv_removed} keyvalues removed, {len(new_entities)}/{original_count} entities kept",
          file=sys.stderr)

    return serialize_entity_lump(new_entities)


# ---------------------------------------------------------------------------
# Asset analysis
# ---------------------------------------------------------------------------

def extract_texdata_strings(string_data: bytes, string_table: bytes) -> list[str]:
    """Extract material/texture names from texdata string data + table."""
    if len(string_table) == 0 or len(string_data) == 0:
        return []

    count = len(string_table) // 4
    strings: list[str] = []
    for i in range(count):
        offset = struct.unpack_from('<i', string_table, i * 4)[0]
        if offset < 0 or offset >= len(string_data):
            continue
        # Read null-terminated string
        end = string_data.index(b'\x00', offset) if b'\x00' in string_data[offset:] else len(string_data)
        s = string_data[offset:end].decode('ascii', errors='replace')
        strings.append(s)
    return strings


def extract_sprp_model_names(game_lump_data: bytes, gl_fileofs: int,
                             sprp_entry: GameLumpEntry) -> list[str]:
    """Extract model names from the sprp dictionary."""
    rel_offset = sprp_entry.fileofs - gl_fileofs
    if rel_offset < 0:
        return []
    sprp_data = game_lump_data[rel_offset : rel_offset + sprp_entry.filelen]
    if len(sprp_data) < 4:
        return []

    dict_entries = struct.unpack_from('<i', sprp_data, 0)[0]
    names: list[str] = []
    for i in range(dict_entries):
        offset = 4 + i * 128
        if offset + 128 > len(sprp_data):
            break
        raw = sprp_data[offset : offset + 128]
        # Null-terminated within the 128 bytes
        null_idx = raw.find(b'\x00')
        if null_idx >= 0:
            raw = raw[:null_idx]
        names.append(raw.decode('ascii', errors='replace'))
    return names


def extract_entity_references(entities: list[list[tuple[str, str]]]) -> dict:
    """Extract asset references from parsed entities."""
    models: set[str] = set()
    materials: set[str] = set()
    sounds: set[str] = set()
    skybox: str = ""

    for ent in entities:
        classname = ""
        for key, value in ent:
            if key == "classname":
                classname = value
                break

        for key, value in ent:
            if not value:
                continue

            # Model references
            if key == "model" and value.startswith("models/"):
                models.add(value)

            # Sound references (ambient_generic)
            if key == "message" and classname == "ambient_generic":
                sounds.add(value)

            # Material/texture references
            if key in ("texture", "material"):
                materials.add(value)

            # Skybox
            if key == "skyname" and classname == "worldspawn":
                skybox = value

    return {"models": models, "materials": materials, "sounds": sounds, "skybox": skybox}


def list_pakfile_contents(pakfile_data: bytes) -> set[str]:
    """List all file entries in the embedded pakfile (ZIP)."""
    if len(pakfile_data) == 0:
        return set()
    try:
        with zipfile.ZipFile(io.BytesIO(pakfile_data)) as zf:
            return set(zf.namelist())
    except zipfile.BadZipFile:
        print("  WARNING: Pakfile is not a valid ZIP.", file=sys.stderr)
        return set()


def analyze_assets(lumps: list[bytes], lump_headers: list[LumpHeader],
                   entities: list[list[tuple[str, str]]]) -> None:
    """Analyze asset dependencies and print a report."""
    print("=" * 70)
    print("ASSET DEPENDENCY ANALYSIS")
    print("=" * 70)

    # Texdata strings (materials referenced by the BSP)
    texdata_strings = extract_texdata_strings(
        lumps[LUMP_TEXDATA_STRING_DATA],
        lumps[LUMP_TEXDATA_STRING_TABLE],
    )
    print(f"\nTexdata materials: {len(texdata_strings)}")

    # Static prop model names
    sprp_models: list[str] = []
    if len(lumps[LUMP_GAME_LUMP]) >= 4:
        gl_data = lumps[LUMP_GAME_LUMP]
        gl_fileofs = lump_headers[LUMP_GAME_LUMP].fileofs
        _, gl_entries = _parse_game_lump_entries(gl_data)
        for entry in gl_entries:
            if entry.id == SPRP_ID:
                sprp_models = extract_sprp_model_names(gl_data, gl_fileofs, entry)
                break
    print(f"Static prop models: {len(sprp_models)}")

    # Entity references
    ent_refs = extract_entity_references(entities)
    print(f"Entity model refs:  {len(ent_refs['models'])}")
    print(f"Entity sound refs:  {len(ent_refs['sounds'])}")
    print(f"Entity material refs: {len(ent_refs['materials'])}")
    if ent_refs['skybox']:
        print(f"Skybox: {ent_refs['skybox']}")

    # Pakfile contents
    pakfile_entries = list_pakfile_contents(lumps[LUMP_PAKFILE])
    print(f"Pakfile entries: {len(pakfile_entries)}")

    # Combine all referenced assets
    all_models = set(sprp_models) | ent_refs['models']
    all_materials = set(texdata_strings) | ent_refs['materials']

    # Classify assets
    csgo_only: list[str] = []
    shared: list[str] = []
    unknown: list[str] = []
    in_pakfile: list[str] = []

    all_refs = set()
    for m in all_models:
        all_refs.add(m)
    for m in all_materials:
        # Materials are typically referenced without extension; add .vmt path
        all_refs.add(f"materials/{m}.vmt")
        all_refs.add(m)

    for ref in sorted(all_refs):
        ref_lower = ref.lower()
        # Check if it's in the pakfile
        if ref_lower in {p.lower() for p in pakfile_entries}:
            in_pakfile.append(ref)
            continue

        is_csgo = any(ref_lower.startswith(p) for p in CSGO_ONLY_PREFIXES)
        is_shared = any(ref_lower.startswith(p) for p in SHARED_PREFIXES)

        if is_csgo:
            csgo_only.append(ref)
        elif is_shared:
            shared.append(ref)
        else:
            unknown.append(ref)

    print(f"\n--- Classification ---")
    print(f"In pakfile (embedded):     {len(in_pakfile)}")
    print(f"CS:GO-only (need porting): {len(csgo_only)}")
    print(f"Shared (likely in CS:S):   {len(shared)}")
    print(f"Unknown (check manually):  {len(unknown)}")

    if csgo_only:
        print(f"\n--- CS:GO-Only Assets ---")
        for a in sorted(csgo_only)[:50]:
            print(f"  {a}")
        if len(csgo_only) > 50:
            print(f"  ... and {len(csgo_only) - 50} more")

    # Write full missing list to file
    missing = sorted(csgo_only + unknown)
    if missing:
        missing_file = "bsp_missing_assets.txt"
        with open(missing_file, 'w') as f:
            f.write(f"# Missing/external assets ({len(missing)} total)\n")
            f.write(f"# CS:GO-only: {len(csgo_only)}, Unknown: {len(unknown)}\n\n")
            for a in missing:
                f.write(a + '\n')
        print(f"\nFull missing asset list written to: {missing_file}")

    print("=" * 70)


# ---------------------------------------------------------------------------
# Info mode
# ---------------------------------------------------------------------------

def print_bsp_info(data: bytes) -> None:
    """Print detailed BSP header information."""
    header = parse_header(data)

    magic_str = struct.pack('<I', header.magic).decode('ascii', errors='replace')
    print(f"BSP Magic:    0x{header.magic:08X} ({magic_str})")
    print(f"BSP Version:  {header.version}")
    print(f"Map Revision: {header.map_revision}")
    print(f"File Size:    {len(data):,} bytes ({len(data) / 1024 / 1024:.2f} MB)")
    print()

    # Lump table
    print(f"{'Idx':<4} {'Name':<35} {'Offset':>10} {'Size':>12} {'Ver':>4} {'Compressed'}")
    print("-" * 80)
    total_lump_size = 0
    compressed_count = 0
    for i in range(LUMP_COUNT):
        lh = header.lumps[i]
        name = LUMP_NAMES.get(i, f"LUMP_{i}")
        is_compressed = lh.fourCC != b'\x00\x00\x00\x00'
        comp_str = "LZMA" if is_compressed else ""
        if is_compressed:
            compressed_count += 1
        if lh.filelen > 0:
            print(f"{i:<4} {name:<35} {lh.fileofs:>10} {lh.filelen:>12,} {lh.version:>4} {comp_str}")
            total_lump_size += lh.filelen

    print("-" * 80)
    print(f"Total lump data: {total_lump_size:,} bytes, {compressed_count} compressed lumps")
    print()

    # Static prop info
    gl_lh = header.lumps[LUMP_GAME_LUMP]
    if gl_lh.filelen > 0:
        gl_data = data[gl_lh.fileofs : gl_lh.fileofs + gl_lh.filelen]
        # Decompress if needed
        if gl_lh.fourCC != b'\x00\x00\x00\x00':
            try:
                gl_data = decompress_valve_lzma(gl_data)
            except Exception as e:
                print(f"Could not decompress game lump: {e}")
                gl_data = b""

        if len(gl_data) >= 4:
            lump_count, gl_entries = _parse_game_lump_entries(gl_data)
            print(f"Game Lump: {lump_count} sub-lumps")
            for entry in gl_entries:
                id_bytes = struct.pack('<i', entry.id)
                id_str = id_bytes.decode('ascii', errors='replace')
                print(f"  {id_str} (0x{entry.id:08X}): version={entry.version}, "
                      f"size={entry.filelen:,}, offset=0x{entry.fileofs:X}")

                if entry.id == SPRP_ID:
                    # The sprp entry.fileofs is absolute in the BSP file.
                    # For both compressed and uncompressed game lumps,
                    # subtracting gl_lh.fileofs gives the relative offset
                    # into the (decompressed) game lump data.
                    rel_off = entry.fileofs - gl_lh.fileofs
                    sprp_data = gl_data[rel_off:rel_off + entry.filelen] if rel_off >= 0 else b""
                    if len(sprp_data) >= 4:
                        dict_entries = struct.unpack_from('<i', sprp_data, 0)[0]
                        pos = 4 + dict_entries * 128
                        if pos + 4 <= len(sprp_data):
                            leaf_entries = struct.unpack_from('<i', sprp_data, pos)[0]
                            pos += 4 + leaf_entries * 2
                            if pos + 4 <= len(sprp_data):
                                prop_entries = struct.unpack_from('<i', sprp_data, pos)[0]
                                print(f"    {prop_entries} static props, {dict_entries} models, "
                                      f"{leaf_entries} leaves")
    print()

    # Entity count
    ent_lh = header.lumps[LUMP_ENTITIES]
    if ent_lh.filelen > 0:
        ent_data = data[ent_lh.fileofs : ent_lh.fileofs + ent_lh.filelen]
        if ent_lh.fourCC != b'\x00\x00\x00\x00':
            try:
                ent_data = decompress_valve_lzma(ent_data)
            except Exception:
                ent_data = b""
        if ent_data:
            entities = parse_entity_lump(ent_data)
            print(f"Entities: {len(entities)}")


# ---------------------------------------------------------------------------
# Verify mode
# ---------------------------------------------------------------------------

def verify_bsp(data: bytes) -> bool:
    """Verify a converted BSP file for GMod compatibility."""
    header = parse_header(data)
    ok = True

    # Check version
    if header.version != 20:
        print(f"FAIL: Version is {header.version}, expected 20")
        ok = False
    else:
        print(f"OK: Version is 20")

    # Check magic
    if header.magic != VBSP_MAGIC:
        print(f"FAIL: Bad magic 0x{header.magic:08X}")
        ok = False
    else:
        print(f"OK: Magic is VBSP")

    # Check all fourCC are zero (no LZMA)
    compressed = []
    for i in range(LUMP_COUNT):
        if header.lumps[i].fourCC != b'\x00\x00\x00\x00':
            compressed.append(i)
    if compressed:
        print(f"FAIL: {len(compressed)} lumps still have non-zero fourCC (LZMA): {compressed}")
        ok = False
    else:
        print(f"OK: No LZMA-compressed lumps")

    # Check stripped lumps
    non_stripped = []
    for idx in V21_STRIP_LUMPS:
        if header.lumps[idx].filelen != 0:
            non_stripped.append(idx)
    if non_stripped:
        print(f"WARN: v21-only lumps still have data: {non_stripped}")
    else:
        print(f"OK: v21-only lumps are stripped")

    # Check static prop version
    gl_lh = header.lumps[LUMP_GAME_LUMP]
    if gl_lh.filelen > 0:
        gl_data = data[gl_lh.fileofs : gl_lh.fileofs + gl_lh.filelen]
        if len(gl_data) >= 4:
            _, gl_entries = _parse_game_lump_entries(gl_data)
            for entry in gl_entries:
                if entry.id == SPRP_ID:
                    if entry.version > 6:
                        print(f"FAIL: sprp version is {entry.version}, expected <= 6")
                        ok = False
                    else:
                        print(f"OK: sprp version is {entry.version}")

                    # Verify sprp data is readable
                    rel_off = entry.fileofs - gl_lh.fileofs
                    if rel_off >= 0 and rel_off + entry.filelen <= len(gl_data):
                        sprp_data = gl_data[rel_off : rel_off + entry.filelen]
                        if len(sprp_data) >= 4:
                            dict_entries = struct.unpack_from('<i', sprp_data, 0)[0]
                            pos = 4 + dict_entries * 128
                            if pos + 4 <= len(sprp_data):
                                leaf_entries = struct.unpack_from('<i', sprp_data, pos)[0]
                                pos2 = pos + 4 + leaf_entries * 2
                                if pos2 + 4 <= len(sprp_data):
                                    prop_entries = struct.unpack_from('<i', sprp_data, pos2)[0]
                                    expected_size = (4 + dict_entries * 128 +
                                                     4 + leaf_entries * 2 +
                                                     4 + prop_entries * STATIC_PROP_V6_SIZE)
                                    if entry.filelen == expected_size:
                                        print(f"OK: sprp data size matches v6 layout "
                                              f"({prop_entries} props)")
                                    else:
                                        print(f"WARN: sprp filelen={entry.filelen}, "
                                              f"expected {expected_size} for {prop_entries} v6 props")
                    break
    else:
        print(f"OK: No game lump (nothing to check)")

    # Check entity lump parseable
    ent_lh = header.lumps[LUMP_ENTITIES]
    if ent_lh.filelen > 0:
        ent_data = data[ent_lh.fileofs : ent_lh.fileofs + ent_lh.filelen]
        try:
            entities = parse_entity_lump(ent_data)
            print(f"OK: Entity lump parses correctly ({len(entities)} entities)")
        except Exception as e:
            print(f"FAIL: Entity lump parse error: {e}")
            ok = False

    # Check lump data bounds
    file_size = len(data)
    for i in range(LUMP_COUNT):
        lh = header.lumps[i]
        if lh.filelen > 0:
            end = lh.fileofs + lh.filelen
            if end > file_size:
                print(f"FAIL: Lump {i} extends beyond file "
                      f"(offset {lh.fileofs} + size {lh.filelen} = {end} > {file_size})")
                ok = False

    if ok:
        print("\nVERIFICATION PASSED")
    else:
        print("\nVERIFICATION FAILED")
    return ok


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="CS:GO BSP v21 to GMod BSP v20 converter",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Examples:
  %(prog)s de_map.bsp de_map_v20.bsp
  %(prog)s de_map.bsp --info
  %(prog)s de_map_v20.bsp --verify
  %(prog)s de_map.bsp de_map_v20.bsp --fixup-entities --analyze-assets
""",
    )
    parser.add_argument("input", help="Input BSP file")
    parser.add_argument("output", nargs="?", help="Output BSP file (default: input_v20.bsp)")
    parser.add_argument("--info", action="store_true",
                        help="Print BSP info and exit (no conversion)")
    parser.add_argument("--verify", action="store_true",
                        help="Verify a converted BSP for GMod compatibility")
    parser.add_argument("--fixup-entities", action="store_true",
                        help="Apply CS:GO -> CS:S/GMod entity classname fixups")
    parser.add_argument("--analyze-assets", action="store_true",
                        help="Analyze asset dependencies after conversion")
    parser.add_argument("--css-vpk", metavar="PATH",
                        help="Path to CS:S VPK dir file for precise asset comparison")

    args = parser.parse_args()

    # Read input file
    input_path = args.input
    if not os.path.isfile(input_path):
        print(f"Error: File not found: {input_path}", file=sys.stderr)
        sys.exit(1)

    print(f"Reading {input_path}...", file=sys.stderr)
    with open(input_path, 'rb') as f:
        data = f.read()
    print(f"  File size: {len(data):,} bytes ({len(data) / 1024 / 1024:.2f} MB)", file=sys.stderr)

    # --info mode
    if args.info:
        print_bsp_info(data)
        return

    # --verify mode
    if args.verify:
        success = verify_bsp(data)
        sys.exit(0 if success else 1)

    # --- Conversion mode ---
    header = parse_header(data)

    # Validate input
    if header.magic != VBSP_MAGIC:
        print(f"Error: Not a BSP file (magic 0x{header.magic:08X})", file=sys.stderr)
        sys.exit(1)
    if header.version != 21:
        print(f"Warning: BSP version is {header.version}, expected 21. Proceeding anyway.",
              file=sys.stderr)

    print(f"BSP v{header.version}, map revision {header.map_revision}", file=sys.stderr)

    # Step 1: Read and decompress all lumps
    print("\nDecompressing lumps...", file=sys.stderr)
    lumps = read_all_lumps(data, header)

    # Step 2: Convert static props in game lump
    print("\nConverting static props...", file=sys.stderr)
    gl_lh = header.lumps[LUMP_GAME_LUMP]
    if len(lumps[LUMP_GAME_LUMP]) > 0:
        lumps[LUMP_GAME_LUMP] = convert_static_props(
            lumps[LUMP_GAME_LUMP], gl_lh.fileofs)
    else:
        print("  No game lump data, skipping.", file=sys.stderr)

    # Step 3: Fixup entities (optional)
    entities_fixed = 0
    if args.fixup_entities:
        print("\nFixing up entities...", file=sys.stderr)
        if len(lumps[LUMP_ENTITIES]) > 0:
            original_len = len(lumps[LUMP_ENTITIES])
            lumps[LUMP_ENTITIES] = fixup_entities(lumps[LUMP_ENTITIES])
            print(f"  Entity lump: {original_len} -> {len(lumps[LUMP_ENTITIES])} bytes",
                  file=sys.stderr)
            entities_fixed = 1

    # Step 4: Strip v21-only lumps
    print("\nStripping v21-only lumps...", file=sys.stderr)
    stripped_lumps = []
    for idx in sorted(V21_STRIP_LUMPS):
        if len(lumps[idx]) > 0:
            name = LUMP_NAMES.get(idx, f"LUMP_{idx}")
            print(f"  Stripping lump {idx} ({name}): {len(lumps[idx]):,} bytes", file=sys.stderr)
            lumps[idx] = b""
            header.lumps[idx] = LumpHeader(fileofs=0, filelen=0, version=0,
                                           fourCC=b'\x00\x00\x00\x00')
            stripped_lumps.append(idx)

    # Step 5: Build output BSP (version 20)
    print("\nBuilding output BSP...", file=sys.stderr)
    output_data = build_bsp(lumps, header.lumps, header.map_revision)

    # Step 6: Asset analysis (optional, on the converted lumps)
    if args.analyze_assets:
        print("", file=sys.stderr)
        # Parse entities from the (possibly fixed-up) entity lump
        ent_list = parse_entity_lump(lumps[LUMP_ENTITIES]) if len(lumps[LUMP_ENTITIES]) > 0 else []
        analyze_assets(lumps, header.lumps, ent_list)

    # Step 7: Write output file
    output_path = args.output
    if output_path is None:
        base, ext = os.path.splitext(input_path)
        output_path = f"{base}_v20{ext}"

    print(f"\nWriting {output_path}...", file=sys.stderr)
    with open(output_path, 'wb') as f:
        f.write(output_data)

    # Summary
    print(f"\n{'=' * 50}", file=sys.stderr)
    print(f"Conversion complete!", file=sys.stderr)
    print(f"  Input:  {input_path} ({len(data):,} bytes, v{header.version})", file=sys.stderr)
    print(f"  Output: {output_path} ({len(output_data):,} bytes, v20)", file=sys.stderr)
    size_change = len(output_data) - len(data)
    print(f"  Size change: {size_change:+,} bytes "
          f"({size_change / len(data) * 100:+.1f}%)", file=sys.stderr)
    if stripped_lumps:
        print(f"  Lumps stripped: {stripped_lumps}", file=sys.stderr)
    if entities_fixed:
        print(f"  Entity fixup: applied", file=sys.stderr)
    print(f"{'=' * 50}", file=sys.stderr)


if __name__ == '__main__':
    main()
