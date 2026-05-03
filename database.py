import json
import logging
from typing import Optional

import aiosqlite

logger = logging.getLogger(__name__)

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS listings (
    zpid           TEXT PRIMARY KEY,
    url            TEXT,
    listing_status TEXT,
    property_type  TEXT,
    latitude       REAL,
    longitude      REAL,
    price          INTEGER,
    bedrooms       INTEGER,
    bathrooms      REAL,
    living_area    INTEGER,
    address        TEXT,
    description    TEXT,
    photo_url      TEXT,
    data           TEXT,
    scraped_at     TEXT,
    status         TEXT DEFAULT 'pending'
);
"""


async def init_db(path: str) -> None:
    async with aiosqlite.connect(path) as db:
        await db.execute("PRAGMA journal_mode=WAL;")
        await db.execute(_CREATE_TABLE)
        await db.commit()
    logger.info("Database ready at %s", path)


async def upsert_listing(path: str, record: dict) -> None:
    """
    Insert a new listing or update an existing one.
    A listing with status='done' is never overwritten.
    """
    async with aiosqlite.connect(path) as db:
        # Check current status
        async with db.execute(
            "SELECT status FROM listings WHERE zpid = ?", (record["zpid"],)
        ) as cur:
            row = await cur.fetchone()

        if row and row[0] == "done":
            logger.debug("Skipping zpid=%s — already done", record["zpid"])
            return

        await db.execute(
            """
            INSERT INTO listings
                (zpid, url, listing_status, property_type, latitude, longitude,
                 price, bedrooms, bathrooms, living_area, address, description,
                 photo_url, data, scraped_at, status)
            VALUES
                (:zpid, :url, :listing_status, :property_type, :latitude, :longitude,
                 :price, :bedrooms, :bathrooms, :living_area, :address, :description,
                 :photo_url, :data, :scraped_at, :status)
            ON CONFLICT(zpid) DO UPDATE SET
                url            = excluded.url,
                listing_status = excluded.listing_status,
                property_type  = excluded.property_type,
                latitude       = COALESCE(excluded.latitude,    listings.latitude),
                longitude      = COALESCE(excluded.longitude,   listings.longitude),
                price          = COALESCE(excluded.price,       listings.price),
                bedrooms       = COALESCE(excluded.bedrooms,    listings.bedrooms),
                bathrooms      = COALESCE(excluded.bathrooms,   listings.bathrooms),
                living_area    = COALESCE(excluded.living_area, listings.living_area),
                address        = COALESCE(excluded.address,     listings.address),
                description    = COALESCE(excluded.description, listings.description),
                photo_url      = COALESCE(excluded.photo_url,   listings.photo_url),
                data           = excluded.data,
                scraped_at     = excluded.scraped_at,
                status         = excluded.status
            WHERE listings.status != 'done'
            """,
            {
                "zpid": record.get("zpid"),
                "url": record.get("url"),
                "listing_status": record.get("listing_status"),
                "property_type": record.get("property_type"),
                "latitude": record.get("latitude"),
                "longitude": record.get("longitude"),
                "price": record.get("price"),
                "bedrooms": record.get("bedrooms"),
                "bathrooms": record.get("bathrooms"),
                "living_area": record.get("living_area"),
                "address": record.get("address"),
                "description": record.get("description"),
                "photo_url": record.get("photo_url"),
                "data": record.get("data"),
                "scraped_at": record.get("scraped_at"),
                "status": record.get("status", "pending"),
            },
        )
        await db.commit()


async def get_pending(path: str) -> list[dict]:
    async with aiosqlite.connect(path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM listings WHERE status = 'pending' ORDER BY scraped_at ASC"
        ) as cur:
            rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def mark_status(path: str, zpid: str, status: str) -> None:
    async with aiosqlite.connect(path) as db:
        await db.execute(
            "UPDATE listings SET status = ? WHERE zpid = ?", (status, zpid)
        )
        await db.commit()


async def update_detail(path: str, zpid: str, description: Optional[str], photo_url: Optional[str], data: Optional[str]) -> None:
    """Apply detail-page enrichment and mark listing done."""
    async with aiosqlite.connect(path) as db:
        await db.execute(
            """
            UPDATE listings SET
                description = COALESCE(:description, description),
                photo_url   = COALESCE(:photo_url, photo_url),
                data        = COALESCE(:data, data),
                status      = 'done'
            WHERE zpid = :zpid
            """,
            {"zpid": zpid, "description": description, "photo_url": photo_url, "data": data},
        )
        await db.commit()


async def count_by_status(path: str) -> dict:
    async with aiosqlite.connect(path) as db:
        result = {}
        for status in ("pending", "done", "failed"):
            async with db.execute(
                "SELECT COUNT(*) FROM listings WHERE status = ?", (status,)
            ) as cur:
                row = await cur.fetchone()
                result[status] = row[0] if row else 0
    return result
