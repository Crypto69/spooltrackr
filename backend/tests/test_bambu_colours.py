"""Bambu catalog colours from SpoolmanDB."""
from sqlalchemy import select

from app.services import bambu_colours as bc
from app.services import photo_colour

SPOOLMANDB = {"filaments": [
    {"name": "{color_name}", "material": "PLA", "colors": [
        {"name": "Blue", "hex": "0a2989"}, {"name": "Blue Grey", "hex": "5B6579"}, {"name": "Jade White", "hex": "FFFFFF"}]},
    {"name": "{color_name}", "material": "PLA", "pattern": "marble", "colors": [{"name": "White Marble", "hex": "F7F3F0"}]},
    {"name": "Silk {color_name}", "material": "PLA", "multi_color_direction": "coaxial", "colors": [
        {"name": "Midnight Blaze (Blue-Red)", "hexes": ["0047BB", "7D1B49"]}]},
    {"name": "Silk {color_name}", "material": "PLA", "colors": [{"name": "Blue", "hex": "008BDA"}]},
    {"name": "{color_name} Metallic", "material": "PLA", "colors": [{"name": "Cobalt Blue", "hex": "39699E"}]},
    {"name": "Glow {color_name}", "material": "PLA", "colors": [{"name": "Blue", "hex": "7AC0E9"}]},
    {"name": "{color_name}", "material": "ASA", "colors": [{"name": "White", "hex": "FFFAF2"}]},
    {"name": "{color_name}", "material": "ASA", "colors": [{"name": "White Aero", "hex": "F5F5F5"}]},
    {"name": "{color_name}", "material": "PETG", "translucent": True, "colors": [{"name": "Translucent Gray", "hex": "8E8E8E"}]},
]}


def hx(product, colour):
    return bc.lookup(bc.colours_for(product, SPOOLMANDB), product, colour)


def test_store_names_find_spoolmandb_colours():
    assert hx("PLA Basic", "Blue") == "0A2989"
    assert hx("PLA Basic", "Blue Grey (10602)") == "5B6579"  # store code in brackets
    assert hx("PLA Basic", "Blue Gray") == "5B6579"  # either spelling
    assert hx("PLA Metal", "Cobalt Blue Metallic") == "39699E"  # line word in the colour name
    assert hx("PLA Glow", "Glow Blue") == "7AC0E9"
    assert hx("PLA Silk Dual Color", "Midnight Blaze") == "0047BB"  # first of a dual colour
    assert hx("PETG Translucent", "Gray") == "8E8E8E"


def test_lines_sharing_a_template_stay_apart():
    assert hx("PLA Basic", "White Marble") is None and hx("PLA Marble", "White Marble") == "F7F3F0"
    assert hx("PLA Silk+", "Blue") is None  # no Silk+ line in this data
    assert hx("ASA", "White") == "FFFAF2" and hx("ASA Aero", "White") == "F5F5F5"
    assert hx("Not A Line", "Blue") is None


async def test_fill_keeps_colours_already_set(client):
    from app.db import SessionLocal
    from app.models import FilamentProduct, FilamentVariant, Spool
    from app.services.catalog import fill_bambu_hex

    async with SessionLocal() as db:
        basic = (await db.execute(select(FilamentProduct).where(FilamentProduct.name == "PLA Basic"))).scalar_one()
        blue = FilamentVariant(product_id=basic.id, colour_name="Blue")
        db.add(blue)
        await db.flush()
        spool = Spool(brand="Bambu Lab", material="PLA", subtype="PLA Basic", colour_name="Blue", variant_id=blue.id,
                      product_id=basic.id, starting_weight_g=1000, remaining_g=1000)
        db.add(spool)
        await db.commit()
        assert await fill_bambu_hex(db, SPOOLMANDB) == 1
        await db.commit()

    by = {v["colour_name"]: v for p in (await client.get("/api/catalog/products")).json() if p["name"] == "PLA Basic" for v in p["variants"]}
    assert by["Blue"]["colour_hex"] == "0A2989"
    assert by["Jade White"]["colour_hex"] == "FFFFFF" and by["Black"]["colour_hex"] == "000000"  # seeded, kept
    assert (await client.get(f"/api/spools/{spool.id}")).json()["colour_hex"] == "0A2989"


def _picture(fill, size=(400, 400), mode="RGB", background=(240, 240, 240)):
    import io

    from PIL import Image, ImageDraw

    im = Image.new(mode, size, background + ((0,) if mode == "RGBA" else ()))
    ImageDraw.Draw(im).ellipse([size[0] * 0.2, size[1] * 0.15, size[0] * 0.8, size[1] * 0.85], fill=fill)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def test_photo_hex_reads_the_filament_not_the_background():
    assert photo_colour.photo_hex(_picture((10, 41, 137))) == "0A2989"
    assert photo_colour.photo_hex(_picture((200, 204, 203))) == "C8CCCB"  # light grey on the grey background
    assert photo_colour.photo_hex(_picture((46, 60, 99, 255), mode="RGBA")) == "2E3C63"  # transparent PNG
    assert photo_colour.photo_hex(_picture((240, 240, 240))) is None  # nothing there
    assert photo_colour.photo_hex(_picture((90, 60, 40), background=(255, 255, 255))) is None  # spool shot on white
    assert photo_colour.photo_hex(b"not a picture") is None


async def test_sync_falls_back_to_the_store_photo(client, monkeypatch):
    import httpx

    from app.db import SessionLocal
    from app.models import FilamentProduct, FilamentVariant
    from app.services.catalog import fill_bambu_hex, fill_hex_from_photos

    pictures = {"https://img.test/misty.png": _picture((86, 111, 126)), "https://img.test/blue.png": _picture((1, 2, 3))}
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=pictures[str(req.url)]) if str(req.url) in pictures else httpx.Response(404))
    monkeypatch.setattr("app.services.photo_colour.asyncio.sleep", lambda s: _nothing())

    async with SessionLocal() as db, httpx.AsyncClient(transport=transport) as http:
        basic = (await db.execute(select(FilamentProduct).where(FilamentProduct.name == "PLA Basic"))).scalar_one()
        db.add_all([
            FilamentVariant(product_id=basic.id, colour_name="Misty Blue", image_url="https://img.test/misty.png"),
            FilamentVariant(product_id=basic.id, colour_name="Blue", image_url="https://img.test/blue.png"),
            FilamentVariant(product_id=basic.id, colour_name="Gone", image_url="https://img.test/gone.png"),
        ])
        await db.commit()
        assert await fill_bambu_hex(db, SPOOLMANDB) == 1  # Blue: SpoolmanDB wins over the photo
        log: list[str] = []
        assert await fill_hex_from_photos(db, http, log, "Bambu Lab") == 1  # Misty Blue; Gone is a 404
        await db.commit()
    assert any("Gone: error" in line for line in log)

    by = {v["colour_name"]: v for p in (await client.get("/api/catalog/products")).json() if p["name"] == "PLA Basic" for v in p["variants"]}
    assert (by["Blue"]["colour_hex"], by["Misty Blue"]["colour_hex"], by["Gone"]["colour_hex"]) == ("0A2989", "566F7E", None)


async def _nothing():
    return None
