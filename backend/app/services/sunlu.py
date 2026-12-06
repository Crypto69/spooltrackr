"""Sunlu catalogue from two public sources, merged into one list of products.

* SpoolmanDB (github.com/Donkie/SpoolmanDB, filaments/sunlu.json) — the clean
  one: product lines with density, nozzle/bed temperatures and a hex per colour.
* store.sunlu.com — a Shopify shop, so /products.json lists everything in one
  request: picture, price, stock and SKU per colour. No specs, no hex.

The store's listings are a mess (one colour appears in several listings, once
per ship-to region, under several spellings), but its SKUs are regular:
    DLZ-<region>-SL-<line>-<colour>-1KG      e.g. DLZ-AU-SL-PLA+V2-BK-1KG
so the <line> code is what ties a store variant to a product here.

The store sits behind Cloudflare, which challenges a made-up browser
User-Agent (403) and lets an honest client through. Do not send store.UA.
"""
from __future__ import annotations

import asyncio
import re
from collections import Counter
from dataclasses import dataclass, field

import httpx

BRAND = "Sunlu"
SPOOLMANDB_URL = "https://raw.githubusercontent.com/Donkie/SpoolmanDB/main/filaments/sunlu.json"
STORE_URL = "https://store.sunlu.com"
STORE_CURRENCY = "USD"  # the shop's only currency, whatever the ship-to region (see /meta.json)

# Store SKU line code -> product name here. A name that SpoolmanDB also produces
# (see product_name) gets its specs and hex colours; the others are store-only.
STORE_LINES = {
    "PLA": "Sunlu PLA", "PLAFLU": "Sunlu PLA", "PLA+": "Sunlu PLA+", "PLA+V2": "Sunlu PLA+ 2.0",
    "PLAYG": "Sunlu Matte PLA", "PLAYG_DC": "Sunlu Matte PLA Dual-Color", "PLAMT": "Sunlu Meta PLA",
    "PLAMTL": "Sunlu PLA Metallic", "PLAGL": "Sunlu PLA Galaxy", "PLATK": "Sunlu PLA Twinkling",
    "PLANT": "Sunlu PLA Glow in the Dark", "PLACF": "Sunlu PLA-CF", "PLALW": "Sunlu Lightweight PLA",
    "APLA": "Sunlu Anti-string PLA", "OWOOD": "Sunlu Wood PLA", "WOOD": "Sunlu Wood PLA",
    "HSPLA": "Sunlu High Speed PLA", "HSPLA+": "Sunlu High Speed PLA+", "HSPLA+V2": "Sunlu High Speed PLA+ 2.0",
    "HSPLAYG": "Sunlu High Speed Matte PLA", "HSMPLA": "Sunlu High Speed Matte PLA",
    "HSPLA_MB": "Sunlu High Speed PLA Marble",
    "SILK": "Sunlu Silk PLA+", "SILK+2": "Sunlu Silk PLA+ 2.0",
    "SILKDC": "Sunlu Silk PLA+ Multi-Color", "SILKTC": "Sunlu Silk PLA+ Multi-Color", "SILKFC": "Sunlu Silk PLA+ Multi-Color",
    "PETG": "Sunlu PETG", "PETG2.0": "Sunlu PETG 2.0", "HSMPETG": "Sunlu High Speed Matte PETG",
    "PETGCF": "Sunlu PETG-CF", "PETGNOC": "Sunlu PETG Glow in the Dark",
    "ABS": "Sunlu ABS", "EABS": "Sunlu Easy ABS", "ABSFR": "Sunlu FR ABS", "ABSGF": "Sunlu ABS-GF", "ASA": "Sunlu ASA",
    "TPU": "Sunlu TPU-95A", "TPU90A": "Sunlu TPU-90A", "TPUSK": "Sunlu Silk TPU",
    "PA6CF": "Sunlu PA6-CF", "PA6GF": "Sunlu PA6-GF", "PA12CF": "Sunlu PA12-CF", "EPA": "Sunlu Easy PA",
    "PC": "Sunlu PC", "PCABS": "Sunlu PC+ABS", "PEEK": "Sunlu PEEK", "PP": "Sunlu PP", "PP2.0": "Sunlu PP 2.0", "PVB": "Sunlu PVB",
}
# The store sells these under the first line's code; SpoolmanDB lists them as a line of their own.
SIBLINGS = {"Sunlu PLA": ("Sunlu Transparent PLA",)}
# Codes with the same SKU shape that are not filament (resin, dryer) or not a single colour (rainbow).
SKIP_LINES = {"WASHABLE", "S2FD", "PLATPRB"}
REGIONS = {"au": "AU", "us": "US", "eu": "EU", "uk": "EU", "ca": "CA"}  # app store_region -> SKU region

SKU_RE = re.compile(r"^DLZ-(?P<region>US|EU|AU|CA)-SL-(?P<line>[A-Z0-9+._]+)-(?P<colour>[A-Z0-9+]+)-(?:1KG|0\.8KG)$")
POLYMER_RE = re.compile(r"\b(PETG|PLA|ABS|ASA|TPU|PVB|PEEK|PP|PA|PC)")
LINE_WORDS_RE = re.compile(r"^(?:PLA\+?(?: 2\.0)?|PETG|Matte|Silk|Meta)\s+(?=\S)", re.I)
SIZE_RE = re.compile(r"\s*\(?\b(?:1|0\.8)\s?kg(?:/roll)?\b\)?\s*$", re.I)
SIZE_NOTE_RE = re.compile(r"\s*\([^)]*\d\s?k?g\b[^)]*\)", re.I)  # "(Removable Spool 900g/Ordinary Spool 1000g)"
SPELLING = {"oliver": "olive", "gray": "grey", "midnigh": "midnight", "transparen": "transparent"}


@dataclass
class SunluColour:
    name: str
    hex: str | None = None
    sku: str | None = None
    image_url: str | None = None
    price: float | None = None
    url: str | None = None
    in_stock: bool | None = None  # None: the store does not ship this colour to the chosen region


@dataclass
class SunluProduct:
    name: str
    material: str
    density: float | None = None
    nozzle: tuple[int, int] | None = None
    bed: tuple[int, int] | None = None
    store_url: str | None = None
    colours: list[SunluColour] = field(default_factory=list)


def base_material(text: str) -> str:
    """Base polymer for the app's material column: 'PLA+' -> PLA, 'PA6-CF' -> PA, 'Sunlu Easy ABS' -> ABS."""
    t = text.upper()
    if "PC+ABS" in t:
        return "PC+ABS"
    if "WOOD" in t:
        return "PLA"
    m = POLYMER_RE.search(t)
    return m.group(1) if m else (text.strip() or "Unknown")


def product_name(material: str, template: str, glow: bool = False) -> str:
    """SpoolmanDB (material, '<words> {color_name} <suffix>') -> 'Sunlu <words> <material> <version> <suffix>'.
    ('PLA+', 'Silk 2.0 {color_name}') -> 'Sunlu Silk PLA+ 2.0'."""
    before, _, after = template.partition("{color_name}")
    words = before.strip(" -").split()
    version = [w for w in words if re.fullmatch(r"\d+(\.\d+)?", w)]
    label = "Wood PLA" if material.upper() == "WOOD" else material
    parts = [BRAND, *(w for w in words if w not in version), label, *version, after.strip(), "Glow in the Dark" if glow else ""]
    return " ".join(p for p in parts if p)


def _range(f: dict, key: str) -> tuple[int, int] | None:
    r = f.get(f"{key}_range")
    if r and len(r) == 2:
        return int(r[0]), int(r[1])
    v = f.get(key)
    return (int(v), int(v)) if v is not None else None


def parse_spoolmandb(data: dict) -> dict[str, SunluProduct]:
    out: dict[str, SunluProduct] = {}
    for f in data.get("filaments", []):
        name = product_name(f["material"], f.get("name") or "{color_name}", bool(f.get("glow")))
        p = out.setdefault(name, SunluProduct(name=name, material=base_material(f["material"])))
        p.density = p.density or f.get("density")
        p.nozzle = p.nozzle or _range(f, "extruder_temp")
        p.bed = p.bed or _range(f, "bed_temp")
        have = {c.name.lower() for c in p.colours}
        for c in f.get("colors", []):
            if c["name"].lower() not in have:
                hx = (c.get("hex") or "")[:6].upper()  # drop an alpha channel ("ffffffaa")
                p.colours.append(SunluColour(name=c["name"], hex=hx or None))
    return out


def clean_colour(raw: str) -> str:
    """'PLA+ 2.0 | Blue(Klein Blue)' -> 'Blue (Klein Blue)', 'Walnut Wood 1KG' -> 'Walnut Wood'."""
    s = re.split(r"\s*\|\s*|\s+/\s+", raw.strip())[-1]
    s = SIZE_RE.sub("", SIZE_NOTE_RE.sub("", s))
    s = re.sub(r"\s+colou?r$|\bFilament\b", "", s, flags=re.I)  # "Natural color", "White Filament (Glow Blue)"
    while LINE_WORDS_RE.match(s):
        s = LINE_WORDS_RE.sub("", s)
    s = re.sub(r"[A-Za-z]+", lambda m: _respell(m[0]), s)
    return re.sub(r"\s+", " ", re.sub(r"\s*\(\s*", " (", s)).strip()


def _respell(word: str) -> str:
    fixed = SPELLING.get(word.lower())
    return word if fixed is None else (fixed.capitalize() if word[0].isupper() else fixed)


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[a-z]+", lambda m: SPELLING.get(m[0], m[0]), s.lower()).split())


def _parts(norm: str) -> tuple[str, ...]:
    """'blue (klein blue)' -> ('blue', 'klein blue'): Sunlu puts a colour's other name in brackets."""
    m = re.match(r"^(.+?)\s*\((.+)\)$", norm)
    return (m.group(1), m.group(2)) if m else ()


def match_colour(store_name: str, colours: list[SunluColour]) -> SunluColour | None:
    """Find the SpoolmanDB colour a store colour name means. Strict first; never one bracket to
    another, because 'Future Green (Glow Green)' is not 'White (Glow Green)'."""
    full: dict[str, SunluColour] = {}
    part: dict[str, SunluColour] = {}
    pair: dict[frozenset, SunluColour] = {}
    for c in colours:
        n = _norm(c.name)
        full.setdefault(n, c)
        for p in _parts(n):
            part.setdefault(p, c)
        if _parts(n):
            pair.setdefault(frozenset(_parts(n)), c)
    name = _norm(store_name)
    # "Cherry Wood" and "Brick Red Marble" carry the line's own word
    bare = " ".join(re.sub(r"\b(wood|marble)\b", "", name).split())
    spellings = [s for s in dict.fromkeys((name, bare)) if s]
    for s in spellings:
        if s in full:
            return full[s]
    for s in spellings:
        for p in _parts(s):
            if p in full:
                return full[p]
    for s in spellings:
        if s in part:
            return part[s]
        if frozenset(_parts(s)) in pair:  # "Klein Blue (Blue)" is "Blue (Klein Blue)"
            return pair[frozenset(_parts(s))]
    return None


@dataclass
class _Offer:
    """One (line code, colour code): every store variant that sells it, as (listing breadth, region, variant, listing).
    Breadth = how many lines the listing mixes; a listing for one line beats a "collection" of ten."""
    variants: list[tuple[int, str, dict, dict]] = field(default_factory=list)
    names: list[tuple[int, str]] = field(default_factory=list)

    def name(self) -> str | None:
        if not self.names:
            return None
        best = min(b for b, _ in self.names)
        return Counter(n for b, n in self.names if b == best).most_common(1)[0][0]

    def pick(self, region: str) -> tuple[dict, dict, bool]:
        """Best variant for the region, else for any region (then stock there is unknown)."""
        local = [x for x in self.variants if x[1] == region]
        _, _, v, listing = min(local or self.variants, key=lambda x: x[0])
        return v, listing, bool(local)


def parse_store(products: list[dict]) -> tuple[dict[tuple[str, str], _Offer], set[str]]:
    """Group single-spool filament variants by (line code, colour code). Also returns unknown line codes."""
    offers: dict[tuple[str, str], _Offer] = {}
    unknown: set[str] = set()
    for listing in products:
        colour_opt = [i for i, o in enumerate(listing.get("options", []), 1) if "color" in o["name"].lower()]
        matched = [(m, v) for v in listing.get("variants", []) if (m := SKU_RE.match(v.get("sku") or ""))]
        breadth = len({m["line"] for m, _ in matched})
        for m, v in matched:
            line = m["line"]
            if line in SKIP_LINES:
                continue
            if line not in STORE_LINES:
                unknown.add(line)
                continue
            o = offers.setdefault((line, m["colour"]), _Offer())
            o.variants.append((breadth, m["region"], v, listing))
            raw = v.get(f"option{colour_opt[-1]}") if colour_opt else None
            if raw and (name := clean_colour(raw)):
                o.names.append((breadth, name))
    return offers, unknown


def build_catalog(spoolmandb: dict | None, store_products: list[dict] | None, region: str = "au") -> tuple[list[SunluProduct], list[str]]:
    """Merge both sources. Either may be None (that source failed). Returns products and log lines."""
    log: list[str] = []
    products = parse_spoolmandb(spoolmandb) if spoolmandb else {}
    if spoolmandb:
        log.append(f"SpoolmanDB: {len(products)} product lines, {sum(len(p.colours) for p in products.values())} colours")
    if store_products is None:
        return list(products.values()), log

    sku_region = REGIONS.get(region, "US")
    offers, unknown = parse_store(store_products)
    taken: set[int] = set()  # id() of colours already filled from the store
    added = matched = 0
    # Most-listed colour codes first, so the main SKU of a colour claims it before an alias does.
    for (line, _code), o in sorted(offers.items(), key=lambda kv: (-len(kv[1].variants), kv[0])):
        colour_name = o.name()
        if not colour_name:
            continue
        home = STORE_LINES[line]
        target = colour = None
        for pname in (home, *SIBLINGS.get(home, ())):
            if pname in products and (colour := match_colour(colour_name, products[pname].colours)):
                target = products[pname]
                break
        if colour is None:
            target = products.setdefault(home, SunluProduct(name=home, material=base_material(home)))
            colour = SunluColour(name=colour_name)
            target.colours.append(colour)
            added += 1
        elif id(colour) in taken:
            continue  # a second SKU for a colour we already have ("Blue" and "Klein Blue")
        else:
            matched += 1
        taken.add(id(colour))
        v, listing, local = o.pick(sku_region)
        page = f"{STORE_URL}/products/{listing['handle']}"
        colour.sku = v.get("sku")
        colour.image_url = (v.get("featured_image") or {}).get("src")
        colour.price = float(v["price"]) if v.get("price") not in (None, "") else None
        colour.url = f"{page}?variant={v['id']}"
        colour.in_stock = bool(v.get("available")) if local else None
        target.store_url = target.store_url or page
    log.append(f"Store: {matched} colours matched to SpoolmanDB, {added} store-only colours added (ship-to region {sku_region})")
    if unknown:
        log.append(f"Store lines this app does not know yet (skipped): {', '.join(sorted(unknown))}")
    return list(products.values()), log


async def _get_json(client: httpx.AsyncClient, url: str, params: dict | None = None, tries: int = 3):
    """GET that waits and tries again on a short 429 Too Many Requests. A long Retry-After (the
    store's "local_rate_limited" asks for 60 s and keeps asking) is not waited out: give up, do
    not keep knocking. The store feed can then be handed to the sync instead; see sync_sunlu."""
    delay = 5.0
    for attempt in range(tries):
        r = await client.get(url, params=params)
        if r.status_code != 429 or attempt == tries - 1:
            break
        try:
            wait = float(r.headers.get("retry-after", delay))
        except ValueError:  # Retry-After may be a date
            wait = delay
        if wait > 30:
            break
        await asyncio.sleep(wait)
        delay *= 2
    r.raise_for_status()
    return r.json()


async def fetch_spoolmandb(client: httpx.AsyncClient) -> dict:
    return await _get_json(client, SPOOLMANDB_URL)


async def fetch_store(client: httpx.AsyncClient) -> list[dict]:
    """Every product in the shop. One page of 250 covers it today; keep going until a short page."""
    out: list[dict] = []
    for page in range(1, 11):
        batch = (await _get_json(client, f"{STORE_URL}/products.json", {"limit": 250, "page": page})).get("products", [])
        out += batch
        if len(batch) < 250:
            break
    return out
