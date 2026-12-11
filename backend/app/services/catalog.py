"""Sync products/variants into the DB: Bambu from its store, Sunlu from SpoolmanDB + its store."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import httpx
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import FilamentProduct, FilamentVariant, Spool
from . import bambu_colours, photo_colour, store, sunlu
from .inventory import get_settings

log = logging.getLogger("catalog")


class SyncFailed(Exception):
    """Nothing could be fetched, so nothing was changed."""


def material_from_name(name: str) -> str:
    n = name.upper()
    for m in ("PLA", "PETG", "PET", "ABS", "ASA", "TPU", "PC", "PAHT", "PPA", "PPS", "PA6", "PA", "PVA", "SUPPORT"):
        if n.startswith(m):
            return "PA" if m in ("PAHT", "PA6") else m
    return n.split()[0] if n else "Unknown"


async def sync_catalog(db: AsyncSession, handles: list[str] | None = None) -> dict:
    s = await get_settings(db)
    region = s.store_region or "au"
    handles = handles or s.store_handles or store.DEFAULT_HANDLES
    log_lines: list[str] = []
    stats = {"products": 0, "variants_new": 0, "variants_updated": 0, "missing": [], "spools_linked": 0,
             "colours_filled": 0, "colours_from_photos": 0}
    now = datetime.now(timezone.utc)

    async with httpx.AsyncClient(follow_redirects=True, timeout=30, headers={"User-Agent": store.UA}) as client:
        try:
            spoolmandb = await bambu_colours.fetch(client)
        except Exception as e:  # colours are a nicety; the store sync goes on without them
            spoolmandb = None
            log_lines.append(f"SpoolmanDB colours: error {e}")
        discovered = await store.discover_handles(region, client)
        for h in discovered:
            if h not in handles:
                handles.append(h)
        for i, handle in enumerate(handles):
            if i:
                await asyncio.sleep(1.2)  # be polite; the store rate-limits bursts
            try:
                prod = await store.fetch_product(region, handle, client)
            except store.RateLimited:
                log_lines.append(f"{handle}: rate limited, giving up on this one")
                stats["missing"].append(handle)
                continue
            except Exception as e:
                log_lines.append(f"{handle}: error {e}")
                continue
            if prod is None or not prod.variants:
                stats["missing"].append(handle)
                log_lines.append(f"{handle}: not found / no variants")
                continue
            p = (await db.execute(select(FilamentProduct).where(FilamentProduct.name.ilike(prod.name)))).scalar_one_or_none()
            if p is None:
                p = (await db.execute(select(FilamentProduct).where(FilamentProduct.store_handle == handle))).scalar_one_or_none()
            if p is None:
                p = FilamentProduct(name=prod.name, material=material_from_name(prod.name), brand="Bambu Lab")
                db.add(p)
                await db.flush()
            p.store_handle = handle
            p.store_url = prod.url
            if prod.description and not p.description:
                p.description = prod.description
            p.last_synced_at = now
            stats["products"] += 1

            # Prefer "spool" variant images when both exist; colours are the unit.
            seen: dict[str, store.StoreVariant] = {}
            for v in prod.variants:
                cur = seen.get(v.colour_name)
                if cur is None or (cur.spool_type == "refill" and v.spool_type == "spool"):
                    seen[v.colour_name] = v
            for name, v in seen.items():
                row = (
                    await db.execute(select(FilamentVariant).where(FilamentVariant.product_id == p.id, FilamentVariant.colour_name == name))
                ).scalar_one_or_none()
                if row is None:
                    row = FilamentVariant(product_id=p.id, colour_name=name)
                    db.add(row)
                    stats["variants_new"] += 1
                else:
                    stats["variants_updated"] += 1
                row.colour_code = v.colour_code or row.colour_code
                row.image_url = v.image_url or row.image_url
                row.store_sku = v.sku
                row.store_price = v.price
                row.store_currency = v.currency
                row.store_url = v.url
                row.in_stock = v.in_stock
                row.last_synced_at = now
            log_lines.append(f"{handle}: {len(seen)} colours")
            await db.flush()

        if spoolmandb:
            stats["colours_filled"] = await fill_bambu_hex(db, spoolmandb)
            log_lines.append(f"SpoolmanDB colours: {stats['colours_filled']} filled")
        stats["colours_from_photos"] = await fill_hex_from_photos(db, client, log_lines, "Bambu Lab")

    stats["spools_linked"] = await link_spools(db)
    s.catalog_last_sync_at = now
    s.catalog_last_sync_log = "\n".join(log_lines)
    await db.commit()
    return stats


async def _without_colour(db: AsyncSession, brand: str) -> list:
    return (
        await db.execute(
            select(FilamentVariant, FilamentProduct.name)
            .join(FilamentProduct, FilamentVariant.product_id == FilamentProduct.id)
            .where(FilamentProduct.brand == brand, or_(FilamentVariant.colour_hex.is_(None), FilamentVariant.colour_hex == ""))
        )
    ).all()


async def _set_colour(db: AsyncSession, var: FilamentVariant, hx: str) -> None:
    var.colour_hex = hx
    # A spool added from this colour while it had none gets it too.
    for sp in (await db.execute(select(Spool).where(Spool.variant_id == var.id, or_(Spool.colour_hex.is_(None), Spool.colour_hex == "")))).scalars():
        sp.colour_hex = hx


async def fill_bambu_hex(db: AsyncSession, spoolmandb: dict) -> int:
    """Give Bambu variants with no colour the one SpoolmanDB lists. A colour already set (by
    hand on the Catalog page, or from an AMS report) is kept."""
    rows = await _without_colour(db, "Bambu Lab")
    tables: dict[str, dict[str, str]] = {}
    filled = 0
    for var, product_name in rows:
        if product_name not in tables:
            tables[product_name] = bambu_colours.colours_for(product_name, spoolmandb)
        hx = bambu_colours.lookup(tables[product_name], product_name, var.colour_name)
        if hx:
            await _set_colour(db, var, hx)
            filled += 1
    await db.flush()
    return filled


async def fill_hex_from_photos(db: AsyncSession, client: httpx.AsyncClient, log_lines: list[str], brand: str) -> int:
    """Last resort for a brand's variants still without a colour: read it off the store picture.
    Only colours still empty are fetched, so after the first sync this costs little."""
    filled = 0
    for var, product_name in await _without_colour(db, brand):
        if not (var.image_url or "").startswith("http"):
            continue
        try:
            hx = await photo_colour.fetch_photo_hex(client, var.image_url)
        except Exception as e:
            log_lines.append(f"photo colour {product_name} {var.colour_name}: error {e}")
            continue
        if hx:
            await _set_colour(db, var, hx)
            filled += 1
    await db.flush()
    if filled:
        log_lines.append(f"Photo colours: {filled} filled")
    return filled


async def link_spools(db: AsyncSession) -> int:
    """Link spools that have no variant yet, by product + colour name."""
    linked = 0
    spools = (await db.execute(select(Spool).where(Spool.variant_id.is_(None)))).scalars().all()
    for sp in spools:
        prod = None
        # A hand-entered Sunlu "PLA+" is the catalog's "Sunlu PLA+".
        for name in (sp.subtype, f"{sp.brand} {sp.subtype}"):
            prod = (await db.execute(select(FilamentProduct).where(FilamentProduct.name.ilike(name)))).scalar_one_or_none()
            if prod:
                break
        if not prod:
            continue
        var = (
            await db.execute(
                select(FilamentVariant).where(FilamentVariant.product_id == prod.id, FilamentVariant.colour_name.ilike(sp.colour_name))
            )
        ).scalar_one_or_none()
        if var:
            sp.variant_id = var.id
            sp.product_id = prod.id
            if not sp.image_url:
                sp.image_url = var.image_url
            if not sp.colour_hex:
                sp.colour_hex = var.colour_hex
            linked += 1
    return linked


async def sync_sunlu(db: AsyncSession, store_products: list[dict] | None = None) -> dict:
    """Sunlu: specs and hex colours from SpoolmanDB, pictures/prices/stock from store.sunlu.com.
    Either source may fail on its own; the other still lands.

    store_products: the store's /products.json "products" list, fetched by the caller. The store
    rate-limits some clients (the NAS container got 429 on every try while a Mac on the same
    line was served), so the feed can be fetched elsewhere and handed in."""
    s = await get_settings(db)
    now = datetime.now(timezone.utc)
    stats = {"products": 0, "variants_new": 0, "variants_updated": 0, "missing": [], "spools_linked": 0, "colours_from_photos": 0}
    log_lines: list[str] = []
    fetched: dict[str, object] = {} if store_products is None else {"Store": store_products}
    # No User-Agent override: the Sunlu store blocks a made-up browser name and accepts an honest client.
    async with httpx.AsyncClient(follow_redirects=True, timeout=60) as client:
        for source, fetch in (("SpoolmanDB", sunlu.fetch_spoolmandb), ("Store", sunlu.fetch_store)):
            if source in fetched:
                continue
            try:
                fetched[source] = await fetch(client)
            except (httpx.HTTPError, ValueError) as e:
                stats["missing"].append(source)
                log_lines.append(f"{source}: could not be read ({e})")
    if not fetched:
        raise SyncFailed("Sunlu sync failed: " + "; ".join(log_lines))
    store_ok = "Store" in fetched
    products, lines = sunlu.build_catalog(fetched.get("SpoolmanDB"), fetched.get("Store"), s.store_region or "au")
    log_lines += lines

    for sp in products:
        p = (await db.execute(select(FilamentProduct).where(func.lower(FilamentProduct.name) == sp.name.lower()))).scalars().first()
        if p is None:
            p = FilamentProduct(name=sp.name, material=sp.material)
            db.add(p)
            await db.flush()
        p.brand = sunlu.BRAND
        p.store_url = sp.store_url or p.store_url
        # Specs fill gaps only; whatever was typed into the Specs dialog stays.
        if sp.density and p.density_g_cm3 is None:
            p.density_g_cm3 = sp.density
        if sp.nozzle and p.nozzle_temp_min_c is None and p.nozzle_temp_max_c is None:
            p.nozzle_temp_min_c, p.nozzle_temp_max_c = sp.nozzle
        if sp.bed and p.bed_temp_min_c is None and p.bed_temp_max_c is None:
            p.bed_temp_min_c, p.bed_temp_max_c = sp.bed
        p.last_synced_at = now
        stats["products"] += 1

        rows = (await db.execute(select(FilamentVariant).where(FilamentVariant.product_id == p.id))).scalars().all()
        by_name = {v.colour_name.lower(): v for v in rows}
        for c in sp.colours:
            row = by_name.get(c.name.lower())
            if row is None:
                row = by_name[c.name.lower()] = FilamentVariant(product_id=p.id, colour_name=c.name)
                db.add(row)
                stats["variants_new"] += 1
            else:
                stats["variants_updated"] += 1
            row.colour_hex = row.colour_hex or c.hex
            if c.sku:
                row.image_url = c.image_url or row.image_url
                row.store_sku = c.sku
                row.store_price = c.price
                row.store_currency = sunlu.STORE_CURRENCY
                row.store_url = c.url
                row.in_stock = c.in_stock
            elif store_ok:
                row.in_stock = None  # no longer on the store
            row.last_synced_at = now
        await db.flush()

    # Pictures come from Shopify's CDN, not the store that rate-limits; a store User-Agent is not needed.
    async with httpx.AsyncClient(follow_redirects=True, timeout=30) as client:
        stats["colours_from_photos"] = await fill_hex_from_photos(db, client, log_lines, sunlu.BRAND)
    stats["spools_linked"] = await link_spools(db)
    s.catalog_last_sync_at = now
    s.catalog_last_sync_log = "Sunlu\n" + "\n".join(log_lines)
    await db.commit()
    return stats
