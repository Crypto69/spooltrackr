"""Sunlu catalogue: SpoolmanDB + store.sunlu.com merged, then synced through the API.

Fixtures are cut-down copies of the real files (2026-12-06): every SpoolmanDB
product line with a few colours each, and a dozen store listings.
"""
import json
from pathlib import Path

import httpx

from app.services import photo_colour, sunlu

HERE = Path(__file__).parent
SPOOLMANDB = json.loads((HERE / "fixtures_sunlu_spoolmandb.json").read_text(encoding="utf-8"))
STORE = json.loads((HERE / "fixtures_sunlu_store.json").read_text(encoding="utf-8"))["products"]

STORE_ONLY = {
    "Sunlu Easy ABS", "Sunlu High Speed PLA+", "Sunlu High Speed PLA+ 2.0", "Sunlu Matte PLA Dual-Color",
    "Sunlu PETG Glow in the Dark", "Sunlu PLA Galaxy", "Sunlu PLA Metallic", "Sunlu PLA Twinkling",
    "Sunlu PP", "Sunlu PVB", "Sunlu Silk PLA+ Multi-Color",
}


def test_product_names_from_spoolmandb():
    assert sunlu.product_name("PLA+", "{color_name}") == "Sunlu PLA+"
    assert sunlu.product_name("PLA+", "Silk 2.0 {color_name}") == "Sunlu Silk PLA+ 2.0"
    assert sunlu.product_name("PETG", "High Speed Matte - {color_name}") == "Sunlu High Speed Matte PETG"
    assert sunlu.product_name("PLA", "High Speed {color_name} Marble") == "Sunlu High Speed PLA Marble"
    assert sunlu.product_name("WOOD", "{color_name}") == "Sunlu Wood PLA"
    assert sunlu.product_name("PLA", "{color_name}", glow=True) == "Sunlu PLA Glow in the Dark"
    assert [sunlu.base_material(m) for m in ("PLA+", "PA6-CF", "TPU-95A", "WOOD", "PC+ABS", "Sunlu Easy ABS")] == ["PLA", "PA", "TPU", "PLA", "PC+ABS", "ABS"]


def test_store_line_table_agrees_with_spoolmandb():
    """A typo in STORE_LINES would silently turn a known line into a store-only one."""
    names = set(sunlu.parse_spoolmandb(SPOOLMANDB))
    assert set(sunlu.STORE_LINES.values()) - names == STORE_ONLY
    assert all(sib in names for sibs in sunlu.SIBLINGS.values() for sib in sibs)


def test_spoolmandb_specs():
    p = sunlu.parse_spoolmandb(SPOOLMANDB)
    plus2 = p["Sunlu PLA+ 2.0"]
    assert (plus2.material, plus2.density, plus2.nozzle, plus2.bed) == ("PLA", 1.21, (205, 245), (50, 60))
    assert p["Sunlu ABS"].nozzle == (250, 250)  # a single temperature becomes min = max
    assert p["Sunlu PA6-CF"].material == "PA"
    clear = next(c for c in p["Sunlu PLA"].colours if c.name == "Clear")
    assert clear.hex == "FFFFFF"  # "ffffffaa" loses its alpha
    assert {"Sunlu PLA", "Sunlu PLA Glow in the Dark"} <= set(p)  # same material + template, told apart by glow


def test_clean_store_colour_names():
    assert sunlu.clean_colour("PLA+ 2.0 | Blue(Klein Blue)") == "Blue (Klein Blue)"
    assert sunlu.clean_colour("PLA Matte White") == "White"
    assert sunlu.clean_colour("Walnut Wood 1KG") == "Walnut Wood"
    assert sunlu.clean_colour("Easy Nylon(PA) | Natural color 1KG") == "Natural"
    assert sunlu.clean_colour("Black (Removable Spool 900g/Ordinary Spool 1000g)") == "Black"
    assert sunlu.clean_colour("Anti-string PLA / Dark Green(Oliver Green)") == "Dark Green (Olive Green)"
    assert sunlu.clean_colour("White Filament (Glow Green)") == "White (Glow Green)"
    assert sunlu.clean_colour("Metallic Green") == "Metallic Green"  # "Meta " is a line word, "Metallic" is not


def test_match_colour_is_strict_about_brackets():
    C = sunlu.SunluColour
    cols = [C("Blue (Klein Blue)"), C("Cherry Red"), C("Walnut"), C("White (Glow Green)"), C("Olive Green")]
    m = lambda name: getattr(sunlu.match_colour(name, cols), "name", None)  # noqa: E731
    assert m("Blue (Klein Blue)") == m("Klein Blue") == m("Klein Blue (Blue)") == "Blue (Klein Blue)"
    assert m("Red (Cherry Red)") == "Cherry Red"
    assert m("Walnut Wood") == "Walnut"
    assert m("Dark Green (Olive Green)") == "Olive Green"
    assert m("Future Green (Glow Green)") is None  # shares only the bracket with "White (Glow Green)"
    assert m("Red") is None


def test_build_catalog_merges_store_into_spoolmandb():
    products, log = sunlu.build_catalog(SPOOLMANDB, STORE, "au")
    by = {p.name: p for p in products}
    col = lambda p, c: next(x for x in by[p].colours if x.name == c)  # noqa: E731
    assert len(log) == 2  # no unknown store lines

    black = col("Sunlu PLA+ 2.0", "Black")
    assert black.hex == "000000" and black.sku == "DLZ-AU-SL-PLA+V2-BK-1KG"
    assert black.image_url.startswith("https://cdn.shopify.com/") and black.price > 0
    assert black.url.startswith("https://store.sunlu.com/products/") and "?variant=" in black.url
    assert by["Sunlu PLA+ 2.0"].store_url.startswith("https://store.sunlu.com/products/")

    # one colour, however many listings/regions/spellings: no duplicates inside a product
    for p in products:
        assert len({c.name.lower() for c in p.colours}) == len(p.colours), p.name
    assert col("Sunlu PLA+", "Blue (Klein Blue)").sku.endswith("-PLA+-BL-1KG")  # "KB" is the same colour, dropped
    assert col("Sunlu PLA+", "Grass Green").sku  # named by the PLA+ listing, not the collection's "Gras Grün"

    assert col("Sunlu Wood PLA", "Walnut").sku  # store says "Walnut Wood 1KG"
    assert col("Sunlu Transparent PLA", "Orange Juice").sku  # sold under the PLA line code
    assert col("Sunlu Easy ABS", "Black").hex is None  # store-only line: no hex, no specs
    assert by["Sunlu Easy ABS"].material == "ABS" and by["Sunlu Easy ABS"].density is None
    assert col("Sunlu PLA", "Fluorescent Blue").in_stock is None  # not shipped to AU -> stock unknown

    skus = [c.sku for p in products for c in p.colours if c.sku]
    assert not any("-RF-" in s or "*" in s or "WASHABLE" in s for s in skus)  # refills, multi-packs, resin


def test_build_catalog_region_and_single_source():
    us = {p.name: p for p in sunlu.build_catalog(SPOOLMANDB, STORE, "us")[0]}
    assert next(c for c in us["Sunlu PLA+ 2.0"].colours if c.name == "Black").sku.startswith("DLZ-US-")
    only_db, log = sunlu.build_catalog(SPOOLMANDB, None)
    assert len(only_db) == 36 and len(log) == 1 and not any(c.sku for p in only_db for c in p.colours)
    only_store, _ = sunlu.build_catalog(None, STORE)
    assert {"Sunlu PLA+", "Sunlu Easy ABS"} <= {p.name for p in only_store}


async def test_fetch_store_waits_out_a_rate_limit(monkeypatch):
    """The NAS got '429 Too Many Requests' on its first real sync and lost every store-only line."""
    waits, calls = [], []

    async def no_sleep(seconds):
        waits.append(seconds)

    def shop(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if len(calls) <= 2:
            return httpx.Response(429, headers={"retry-after": "2"} if len(calls) == 1 else {})
        return httpx.Response(200, json={"products": STORE})

    def shop_says_wait_a_minute(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(429, headers={"retry-after": "60"}, text="local_rate_limited")

    monkeypatch.setattr(sunlu.asyncio, "sleep", no_sleep)
    async with httpx.AsyncClient(transport=httpx.MockTransport(shop)) as client:
        assert len(await sunlu.fetch_store(client)) == len(STORE)
        assert waits == [2.0, 10.0] and len(calls) == 3  # Retry-After first, then our own growing pause

    # A long Retry-After is not waited out and not hammered: one request, then the error.
    calls.clear(), waits.clear()
    async with httpx.AsyncClient(transport=httpx.MockTransport(shop_says_wait_a_minute)) as client:
        try:
            await sunlu.fetch_store(client)
            raise AssertionError("expected the 429 to surface")
        except httpx.HTTPStatusError as e:
            assert e.response.status_code == 429
    assert len(calls) == 1 and waits == []


def _fake_sources(monkeypatch, spoolmandb=SPOOLMANDB, store=STORE):
    async def get(value):
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(sunlu, "fetch_spoolmandb", lambda client: get(spoolmandb))
    monkeypatch.setattr(sunlu, "fetch_store", lambda client: get(store))
    monkeypatch.setattr(photo_colour, "fetch_photo_hex", lambda client, url: get("123456"))  # no real downloads


async def test_sync_sunlu_through_api(client, monkeypatch):
    _fake_sources(monkeypatch)
    # A Sunlu spool typed in by hand before the catalog knew the brand.
    r = await client.post("/api/spools", json={"brand": "Sunlu", "material": "PLA", "subtype": "PLA+", "colour_name": "Black", "starting_weight_g": 1000})
    spool_id = r.json()["id"]

    stats = (await client.post("/api/catalog/sync?source=sunlu")).json()
    assert stats["products"] >= 36 and stats["variants_new"] > 200 and stats["variants_updated"] == 0
    assert stats["missing"] == [] and stats["spools_linked"] == 1
    from_photo = [v for p in (await client.get("/api/catalog/products")).json() for v in p["variants"] if v["colour_hex"] == "123456"]
    assert stats["colours_from_photos"] == len(from_photo) > 0  # colours SpoolmanDB has no value for
    assert all(v["image_url"] for v in from_photo)

    products = (await client.get("/api/catalog/products")).json()
    by = {p["name"]: p for p in products}
    assert products[0]["brand"] == "Bambu Lab" and by["PLA Basic"]["brand"] == "Bambu Lab"  # Bambu first, untouched
    p = by["Sunlu PLA+ 2.0"]
    assert (p["brand"], p["material"], p["density_g_cm3"]) == ("Sunlu", "PLA", 1.21)
    assert (p["nozzle_temp_min_c"], p["nozzle_temp_max_c"], p["bed_temp_min_c"], p["bed_temp_max_c"]) == (205, 245, 50, 60)
    assert p["shrinkage_rank"] == 1
    black = next(v for v in p["variants"] if v["colour_name"] == "Black")
    assert black["colour_hex"] == "000000" and black["store_sku"] == "DLZ-AU-SL-PLA+V2-BK-1KG"
    assert black["store_currency"] == "USD" and black["image_url"].startswith("https://cdn.shopify.com/")

    spool = (await client.get(f"/api/spools/{spool_id}")).json()
    plus_black = next(v for v in by["Sunlu PLA+"]["variants"] if v["colour_name"] == "Black")
    assert spool["variant_id"] == plus_black["id"] and spool["image_url"] == plus_black["image_url"]

    # Second run adds nothing and keeps what was edited by hand.
    await client.patch(f"/api/catalog/products/{p['id']}", json={"nozzle_temp_min_c": 215})
    await client.patch(f"/api/catalog/variants/{black['id']}", json={"colour_hex": "111111"})
    again = (await client.post("/api/catalog/sync?source=sunlu")).json()
    assert again["variants_new"] == 0 and again["variants_updated"] == stats["variants_new"]
    assert again["colours_from_photos"] == 0  # filled last time; nothing fetched again
    p2 = next(x for x in (await client.get("/api/catalog/products")).json() if x["id"] == p["id"])
    assert p2["nozzle_temp_min_c"] == 215
    assert next(v for v in p2["variants"] if v["id"] == black["id"])["colour_hex"] == "111111"
    assert (await client.get("/api/settings")).json()["catalog_last_sync_log"].startswith("Sunlu\n")


async def test_sync_sunlu_survives_one_source_failing(client, monkeypatch):
    down = httpx.ConnectError("no route")
    _fake_sources(monkeypatch, store=down)
    r = await client.post("/api/catalog/sync?source=sunlu")
    assert r.status_code == 200 and r.json()["missing"] == ["Store"] and r.json()["products"] == 36
    assert "Store: could not be read" in (await client.get("/api/settings")).json()["catalog_last_sync_log"]

    _fake_sources(monkeypatch, spoolmandb=down, store=down)
    r = await client.post("/api/catalog/sync?source=sunlu")
    assert r.status_code == 502 and "Sunlu sync failed" in r.json()["detail"]

    assert (await client.post("/api/catalog/sync?source=nope")).status_code == 422


async def test_sync_sunlu_accepts_a_store_feed_from_the_caller(client, monkeypatch):
    """Server cannot reach the store (rate-limited): the feed fetched elsewhere is posted as the body."""
    _fake_sources(monkeypatch, store=httpx.ConnectError("must not be called"))
    r = await client.post("/api/catalog/sync?source=sunlu", json={"products": STORE})
    assert r.status_code == 200 and r.json()["missing"] == []
    by = {p["name"]: p for p in (await client.get("/api/catalog/products")).json()}
    assert "Sunlu Easy ABS" in by  # a store-only line
    black = next(v for v in by["Sunlu PLA+ 2.0"]["variants"] if v["colour_name"] == "Black")
    assert black["colour_hex"] == "000000" and black["image_url"].startswith("https://cdn.shopify.com/")
    # the UI's plain click (empty body) still fetches for itself
    assert (await client.post("/api/catalog/sync?source=sunlu", json={})).json()["missing"] == ["Store"]
