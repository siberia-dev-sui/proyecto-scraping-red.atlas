import json
import logging
import re
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Zillow homeType → our canonical property_type (None = skip this listing)
_PROPERTY_TYPE_MAP = {
    "SINGLE_FAMILY": "HOUSE",
    "APARTMENT": "APARTMENT",
    "CONDO": None,
    "TOWNHOUSE": None,
    "MULTI_FAMILY": None,
    "LOT": None,
    "LAND": None,
    "MANUFACTURED": None,
    "MOBILE": None,
    "COOPERATIVE": None,
    "OTHER": None,
}


def safe_get(obj: Any, *keys: Any, default: Any = None) -> Any:
    for k in keys:
        if obj is None:
            return default
        try:
            obj = obj[k] if isinstance(obj, (dict, list)) else getattr(obj, k)
        except (KeyError, IndexError, TypeError, AttributeError):
            return default
    return obj if obj is not None else default


def _parse_price(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        v = int(raw)
        return v if v > 0 else None
    if isinstance(raw, str):
        cleaned = re.sub(r"[^\d]", "", raw)
        return int(cleaned) if cleaned else None
    return None


def _parse_int(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    try:
        return int(float(str(raw).strip()))
    except (ValueError, TypeError):
        return None


def _parse_float(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    try:
        return float(str(raw).strip())
    except (ValueError, TypeError):
        return None


def _photo_from_item(item: dict) -> Optional[str]:
    """Try multiple paths Zillow uses for the first photo URL."""
    # Search result: imgSrc
    if item.get("imgSrc"):
        return item["imgSrc"]
    # Search result: miniCardPhotos array
    mini = item.get("miniCardPhotos")
    if mini and isinstance(mini, list) and mini:
        return safe_get(mini, 0, "url")
    # hdpData
    photos = safe_get(item, "hdpData", "homeInfo", "photos")
    if photos and isinstance(photos, list) and photos:
        return (
            safe_get(photos, 0, "mixedSources", "jpeg", 0, "url")
            or safe_get(photos, 0, "url")
        )
    return None


def parse_listing_from_search(item: dict, listing_status: str) -> Optional[dict]:
    """
    Parse a single entry from Zillow's listResults / mapResults array.
    Returns None if the listing should be filtered out (wrong property type,
    fewer than MIN_BEDROOMS, etc.).
    """
    from utils import now_iso

    try:
        zpid = str(item.get("zpid") or "").strip()
        if not zpid:
            return None

        home_info: dict = safe_get(item, "hdpData", "homeInfo") or {}

        # ── Property type ──────────────────────────────────────────────────
        raw_type = (
            home_info.get("homeType")
            or item.get("homeType")
            or ""
        ).upper()
        prop_type = _PROPERTY_TYPE_MAP.get(raw_type)
        if prop_type is None:
            logger.debug("Skip zpid=%s homeType=%r", zpid, raw_type)
            return None

        # ── Coordinates (required per spec) ───────────────────────────────
        lat = _parse_float(
            safe_get(item, "latLong", "latitude")
            or home_info.get("latitude")
        )
        lon = _parse_float(
            safe_get(item, "latLong", "longitude")
            or home_info.get("longitude")
        )
        if lat is None or lon is None:
            logger.debug("Skip zpid=%s — missing coordinates", zpid)
            return None

        # ── Price ──────────────────────────────────────────────────────────
        price = _parse_price(
            home_info.get("price")
            or item.get("unformattedPrice")
            or item.get("price")
        )

        # ── Bedrooms / bathrooms ───────────────────────────────────────────
        bedrooms = _parse_int(
            home_info.get("bedrooms") or item.get("beds")
        )
        bathrooms = _parse_float(
            home_info.get("bathrooms") or item.get("baths")
        )

        # ── Living area ────────────────────────────────────────────────────
        living_area = _parse_int(
            home_info.get("livingArea") or item.get("area")
        )

        # ── Address ────────────────────────────────────────────────────────
        parts = [
            item.get("addressStreet") or home_info.get("streetAddress", ""),
            item.get("addressCity") or home_info.get("city", ""),
            item.get("addressState") or home_info.get("state", ""),
            item.get("addressZipcode") or home_info.get("zipcode", ""),
        ]
        address = ", ".join(p for p in parts if p) or None

        # ── URL ────────────────────────────────────────────────────────────
        detail_url = item.get("detailUrl") or home_info.get("hdpUrl") or ""
        if detail_url and not detail_url.startswith("http"):
            detail_url = f"https://www.zillow.com{detail_url}"

        return {
            "zpid": zpid,
            "url": detail_url or None,
            "listing_status": listing_status,
            "property_type": prop_type,
            "latitude": lat,
            "longitude": lon,
            "price": price,
            "bedrooms": bedrooms,
            "bathrooms": bathrooms,
            "living_area": living_area,
            "address": address,
            "description": None,  # fetched in phase 2
            "photo_url": _photo_from_item(item),
            "data": json.dumps(item, ensure_ascii=False),
            "scraped_at": now_iso(),
            "status": "pending",
        }

    except Exception as exc:
        logger.warning("Error parsing listing zpid=%s: %s", item.get("zpid"), exc)
        return None


def extract_search_listings(payload: dict, listing_status: str) -> tuple[list[dict], bool]:
    """
    Works on both __NEXT_DATA__ search pages and direct API JSON responses.
    Returns (listings, has_next_page).
    """
    list_results: list = []
    has_next = False

    # ── Path A: Zillow API JSON (GetSearchPageState response) ──────────────
    # Structure: {cat1: {searchResults: {listResults: [...], mapResults: [...]},
    #                    searchList: {pagination: {nextUrl: ...}}}}
    cat1 = payload.get("cat1") or {}
    search_results = cat1.get("searchResults") or {}
    if search_results:
        list_results = (
            search_results.get("listResults")
            or search_results.get("mapResults")
            or []
        )
        next_url = safe_get(cat1, "searchList", "pagination", "nextUrl")
        has_next = bool(next_url)

    # ── Path B: __NEXT_DATA__ on a search page ─────────────────────────────
    if not list_results:
        sps = safe_get(payload, "props", "pageProps", "searchPageState") or {}
        cat1_b = sps.get("cat1") or {}
        sr_b = cat1_b.get("searchResults") or {}
        list_results = sr_b.get("listResults") or sr_b.get("mapResults") or []
        next_url_b = safe_get(cat1_b, "searchList", "pagination", "nextUrl")
        has_next = bool(next_url_b)

    # ── Path C: flat mapResults at top level ──────────────────────────────
    if not list_results:
        list_results = payload.get("listResults") or payload.get("mapResults") or []

    listings = []
    for item in list_results:
        parsed = parse_listing_from_search(item, listing_status)
        if parsed:
            listings.append(parsed)

    logger.debug(
        "Extracted %d/%d listings (has_next=%s)",
        len(listings),
        len(list_results),
        has_next,
    )
    return listings, has_next


def parse_listing_detail(next_data: dict) -> dict:
    """
    Extract description + photo from a listing detail page's __NEXT_DATA__.
    Returns a dict with keys: description, photo_url, raw_data.
    """
    result: dict = {"description": None, "photo_url": None, "raw_data": None}
    try:
        page_props = safe_get(next_data, "props", "pageProps") or {}

        # Newer Zillow layout stores property data inside gdpClientCache (JSON string)
        gdp_cache = page_props.get("componentProps", {}).get("gdpClientCache")
        if isinstance(gdp_cache, str):
            try:
                gdp_cache = json.loads(gdp_cache)
            except json.JSONDecodeError:
                gdp_cache = None

        prop: dict = {}
        if isinstance(gdp_cache, dict):
            key = next(iter(gdp_cache), None)
            if key:
                prop = gdp_cache[key].get("property") or {}

        if not prop:
            prop = page_props.get("homeDetails") or page_props.get("property") or {}

        result["raw_data"] = prop

        description = prop.get("description") or ""
        if description:
            result["description"] = description[:2000]

        # Photos: try originalPhotos, then photos
        for key in ("originalPhotos", "photos"):
            photos = prop.get(key)
            if photos and isinstance(photos, list) and photos:
                url = (
                    safe_get(photos, 0, "mixedSources", "jpeg", 0, "url")
                    or safe_get(photos, 0, "url")
                )
                if url:
                    result["photo_url"] = url
                    break

    except Exception as exc:
        logger.warning("Error parsing detail __NEXT_DATA__: %s", exc)

    return result
