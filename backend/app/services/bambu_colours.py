"""Hex colours for Bambu Lab catalog variants, from SpoolmanDB.

The Bambu store gives names, codes, pictures and prices but no colour value, so without this the
colour picker has no swatch and AMS reports cannot be matched by colour. SpoolmanDB lists Bambu's
filaments with hex values. It names a line by a template ('Matte {color_name}', '{color_name}
Metallic') plus its material, not by our product names, so LINES maps one to the other.
A colour SpoolmanDB does not list is read off its store picture instead; see photo_colour.
"""
from __future__ import annotations

import re

import httpx

SPOOLMANDB_URL = "https://raw.githubusercontent.com/Donkie/SpoolmanDB/main/filaments/bambulab.json"

# Flags SpoolmanDB uses to tell apart lines that share a template and material.
_FLAGS = ("pattern", "multi_color_direction", "translucent", "glow")


def _plain(f: dict) -> bool:
    return not any(f.get(k) for k in _FLAGS)


# Our product name -> (SpoolmanDB name template, material, which of the matching entries).
LINES: dict[str, tuple[str, str, object]] = {
    "PLA Basic": ("{color_name}", "PLA", _plain),
    "PLA Matte": ("Matte {color_name}", "PLA", _plain),
    "PLA Tough+": ("Tough+ {color_name}", "PLA", _plain),
    "PLA Silk": ("Silk {color_name}", "PLA", _plain),
    "PLA Silk+": ("Silk+ {color_name}", "PLA", _plain),
    "PLA Silk Dual Color": ("Silk {color_name}", "PLA", lambda f: f.get("multi_color_direction") == "coaxial"),
    "PLA Basic Gradient": ("{color_name}", "PLA", lambda f: f.get("multi_color_direction") == "longitudinal"),
    "PLA Metal": ("{color_name} Metallic", "PLA", _plain),
    "PLA Galaxy": ("{color_name} Galaxy", "PLA", None),
    "PLA Sparkle": ("{color_name} Sparkle", "PLA", None),
    "PLA Marble": ("{color_name}", "PLA", lambda f: f.get("pattern") == "marble"),
    "PLA Glow": ("Glow {color_name}", "PLA", None),
    "PLA Translucent": ("Translucent {color_name}", "PLA", None),
    "PLA Lite": ("Lite {color_name}", "PLA", None),
    "PLA Aero": ("Aero {color_name}", "PLA", None),
    "PLA Pure": ("Pure {color_name}", "PLA", None),
    "PLA Palette": ("Palette {color_name}", "PLA", None),
    "PLA Wood": ("{color_name}", "PLA+WOOD", None),
    "PLA-CF": ("{color_name}", "PLA-CF", None),
    "PETG Basic": ("{color_name}", "PETG", _plain),
    "PETG Translucent": ("{color_name}", "PETG", lambda f: bool(f.get("translucent"))),
    "PETG Matte": ("Matte {color_name}", "PETG", None),
    "PETG HF": ("HF {color_name}", "PETG", None),
    "PETG-CF": ("{color_name}", "PETG-CF", None),
    "PET-CF": ("{color_name}", "PET-CF", None),
    "ABS": ("{color_name}", "ABS", None),
    "ABS-GF": ("{color_name}", "ABS-GF", None),
    "ASA": ("{color_name}", "ASA", lambda f: not _is_aero(f)),
    "ASA Aero": ("{color_name}", "ASA", lambda f: _is_aero(f)),
    "ASA-CF": ("{color_name}", "ASA-CF", None),
    "PC": ("{color_name}", "PC", None),
    "PC FR": ("FR {color_name}", "PC", None),
    "PA6-GF": ("{color_name}", "PA6-GF", None),
    "PA6-CF": ("{color_name}", "PA6-CF", None),
    "PAHT-CF": ("{color_name}", "PAHT-CF", None),
    "PPS-CF": ("{color_name}", "PPS-CF", None),
    "TPU for AMS": ("For AMS {color_name}", "TPU", None),
    "TPU 95A HF": ("HF {color_name}", "TPU-95A", None),
    "Support for PLA/PETG": ("Support for PLA/PETG {color_name}", "PLA", None),
}


def _is_aero(f: dict) -> bool:
    return any(c.get("name", "").endswith(" Aero") for c in f.get("colors", []))


_SPELLING = {"grey": "gray", "colour": "color"}


def _key(name: str, drop: set[str]) -> str:
    """'Blue Grey (10602)' -> 'blue gray'; 'Cobalt Blue Metallic' -> 'cobalt blue' when 'metallic'
    is a word of the line itself. A bracket is dropped: the store puts codes there, SpoolmanDB
    the two colours of a dual-colour silk, and the name before it is the colour either way."""
    name = re.sub(r"\s*\(.*?\)\s*", " ", name.lower())
    words = [_SPELLING.get(w, w) for w in re.findall(r"[a-z0-9+]+", name)]
    kept = [w for w in words if w not in drop]
    return " ".join(kept or words)


def _drop(product_name: str) -> set[str]:
    """Words that name the line, not the colour: 'PLA Glow' + 'Glow {color_name}' -> pla, glow."""
    template = LINES.get(product_name, ("",))[0].replace("{color_name}", "")
    return set(re.findall(r"[a-z0-9+]+", f"{product_name} {template}".lower()))


def colours_for(product_name: str, data: dict) -> dict[str, str]:
    """Colour key -> 'RRGGBB' for one of our Bambu products; empty when SpoolmanDB has no such line."""
    line = LINES.get(product_name)
    if not line:
        return {}
    template, material, pick = line
    drop = _drop(product_name)
    out: dict[str, str] = {}
    for f in data.get("filaments", []):
        if f.get("name") != template or f.get("material") != material or (pick and not pick(f)):
            continue
        for c in f.get("colors", []):
            hx = (c.get("hex") or (c.get("hexes") or [""])[0]).upper()  # a dual colour: its first
            if re.fullmatch(r"[0-9A-F]{6}", hx):
                out.setdefault(_key(c["name"], drop), hx)
    return out


def lookup(table: dict[str, str], product_name: str, colour_name: str) -> str | None:
    """The hex for one of our colour names in a colours_for table."""
    return table.get(_key(colour_name, _drop(product_name)))


async def fetch(client: httpx.AsyncClient) -> dict:
    r = await client.get(SPOOLMANDB_URL)
    r.raise_for_status()
    return r.json()

