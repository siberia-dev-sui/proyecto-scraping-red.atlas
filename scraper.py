import json
import logging
import urllib.parse
from typing import AsyncGenerator, Optional

from scrapling.spiders import Spider, Request, Response
from scrapling.spiders.session import SessionManager, AsyncStealthySession

import config
import database as db
import parser as p

logger = logging.getLogger(__name__)


# ── URL builder ────────────────────────────────────────────────────────────────

def _build_search_url(is_rent: bool, page_num: int = 1) -> str:
    if is_rent:
        # Full filter state that Zillow uses for /pr/rentals/ (confirmed from live response)
        filter_state: dict = {
            "isForRent": {"value": True},
            "isForSaleByAgent": {"value": False},
            "isForSaleByOwner": {"value": False},
            "isNewConstruction": {"value": False},
            "isComingSoon": {"value": False},
            "isAuction": {"value": False},
            "isForSaleForeclosure": {"value": False},
            "beds": {"min": config.MIN_BEDROOMS},
            "isSingleFamily": {"value": True},
            "isApartment": {"value": True},
            "isCondo": {"value": False},
            "isTownhouse": {"value": False},
            "isMultiFamily": {"value": False},
            "isLotLand": {"value": False},
            "isManufactured": {"value": False},
        }
    else:
        filter_state = {
            "beds": {"min": config.MIN_BEDROOMS},
            "isSingleFamily": {"value": True},
            "isApartment": {"value": True},
            "isCondo": {"value": False},
            "isTownhouse": {"value": False},
            "isMultiFamily": {"value": False},
            "isLotLand": {"value": False},
            "isManufactured": {"value": False},
        }

    state = {
        "pagination": {"currentPage": page_num},
        "isMapVisible": True,
        "mapBounds": config.PR_BOUNDS,
        "usersSearchTerm": "Puerto Rico",
        "regionSelection": [
            {"regionId": config.PR_REGION_ID, "regionType": config.PR_REGION_TYPE}
        ],
        "filterState": filter_state,
        "isListVisible": True,
    }
    encoded = urllib.parse.quote(json.dumps(state, separators=(",", ":")))
    base = "https://www.zillow.com/pr/rentals/" if is_rent else "https://www.zillow.com/pr/"
    return f"{base}?searchQueryState={encoded}"


def _current_page(url: str) -> int:
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        raw = qs.get("searchQueryState", ["{}"])[0]
        return json.loads(urllib.parse.unquote(raw)).get("pagination", {}).get("currentPage", 1)
    except Exception:
        return 1


# ── Spider ─────────────────────────────────────────────────────────────────────

class ZillowSpider(Spider):
    """
    Zillow PR scraper.

    Two sessions:
      "search" — AsyncStealthySession with capture_xhr="GetSearchPageState"
                  Captures Zillow's internal API call and returns its JSON directly.
                  Falls back to __NEXT_DATA__ if capture misses.  (★ differentiator)
      "detail" — AsyncStealthySession without capture_xhr.
                  Used for listing detail pages to extract description.

    listing_status is stamped into Request.meta at creation time so it survives
    any URL rewriting that capture_xhr may introduce.
    """

    name = "zillow_pr"

    # ── Scrapling Spider settings ──────────────────────────────────────────
    concurrent_requests = config.DETAIL_CONCURRENCY
    concurrent_requests_per_domain = 1          # avoid bursting same domain
    download_delay = config.NAV_DELAY_MIN
    max_blocked_retries = config.MAX_RETRIES

    def __init__(self, db_path: str = config.DB_PATH) -> None:
        self.db_path = db_path
        super().__init__()

    # ── Sessions ───────────────────────────────────────────────────────────

    def configure_sessions(self, manager: SessionManager) -> None:
        # "search" session: captures Zillow's internal GetSearchPageState XHR
        # response.json() then returns the API payload directly (★ API-over-DOM tier)
        manager.add(
            "search",
            AsyncStealthySession(
                headless=config.HEADLESS,
                network_idle=True,
                block_ads=True,
                timeout=config.PAGE_TIMEOUT_MS,
                capture_xhr="GetSearchPageState",
            ),
            default=True,
        )
        # "detail" session: plain stealthy fetch, no XHR capture needed
        manager.add(
            "detail",
            AsyncStealthySession(
                headless=config.HEADLESS,
                network_idle=True,
                block_ads=True,
                timeout=config.PAGE_TIMEOUT_MS,
            ),
        )

    # ── Block detection ────────────────────────────────────────────────────

    async def is_blocked(self, response: Response) -> bool:
        """
        Detect Zillow bot-detection pages so the Spider can retry them.
        Covers: HTTP 403/429, "Access Denied" / CAPTCHA pages, and silent
        blocks that return 200 but serve neither API JSON nor __NEXT_DATA__.
        """
        if getattr(response, "status", 200) in (403, 429):
            logger.warning("Block detected: HTTP %s — %s", response.status, response.url[:80])
            return True

        title_el = response.find("title")
        if title_el:
            title = (title_el.text or "").lower()
            if any(kw in title for kw in ("access denied", "robot", "captcha", "blocked")):
                logger.warning("Block detected: title=%r — %s", title_el.text, response.url[:80])
                return True

        # Silent block: 200 but no usable data source
        has_json = False
        try:
            response.json()
            has_json = True
        except Exception:
            pass

        has_next_data = response.find("#__NEXT_DATA__") is not None
        if not has_json and not has_next_data:
            logger.warning("Block detected: no data source on %s", response.url[:80])
            return True

        return False

    # ── Initial requests ───────────────────────────────────────────────────

    async def start_requests(self):
        """
        Override to stamp listing_status + is_rent into meta so parse()
        doesn't need to infer it from the URL (which may change when capture_xhr
        substitutes the XHR URL for the page URL).
        """
        for cfg in config.SEARCH_CONFIGS:
            url = _build_search_url(cfg["is_rent"], page_num=1)
            logger.info("Queuing start URL: %s (%s)", url[:80], cfg["listing_status"])
            yield Request(
                url,
                callback=self.parse,
                sid="search",
                meta={
                    "listing_status": cfg["listing_status"],
                    "is_rent": cfg["is_rent"],
                },
            )

    # ── Phase 1 — Search pages ─────────────────────────────────────────────

    async def parse(self, response: Response) -> AsyncGenerator:
        listing_status: str = response.meta.get("listing_status", "FOR_SALE")
        is_rent: bool = response.meta.get("is_rent", False)
        logger.info("[search] %s — %s", listing_status, response.url[:100])

        # ── Strategy 1: captured XHR JSON (★ API-over-DOM) ────────────────
        # When capture_xhr="GetSearchPageState" fires, response.json() returns
        # the Zillow internal API payload directly — no HTML parsing needed.
        payload: Optional[dict] = None
        try:
            payload = response.json()
            if not isinstance(payload, dict):
                payload = None
        except Exception:
            pass

        # ── Strategy 2: __NEXT_DATA__ fallback ────────────────────────────
        if payload is None:
            el = response.find("#__NEXT_DATA__")
            if not el:
                logger.warning("No data source on page — blocked or empty: %s", response.url[:80])
                return
            try:
                payload = json.loads(el.text)
            except json.JSONDecodeError as exc:
                logger.error("JSON parse error: %s", exc)
                return

        listings, has_next = p.extract_search_listings(payload, listing_status)
        source = "XHR" if payload and "cat1" in payload and "props" not in payload else "__NEXT_DATA__"
        logger.info("  [%s] %d listings (has_next=%s)", source, len(listings), has_next)

        for listing in listings:
            await db.upsert_listing(self.db_path, listing)
            if listing.get("url"):
                yield Request(
                    listing["url"],
                    callback=self.parse_detail,
                    sid="detail",
                    meta={"zpid": listing["zpid"]},
                )

        # Pagination
        if has_next:
            next_page = _current_page(response.url) + 1
            if next_page <= config.MAX_PAGES:
                yield Request(
                    _build_search_url(is_rent, next_page),
                    callback=self.parse,
                    sid="search",
                    meta={"listing_status": listing_status, "is_rent": is_rent},
                )

    # ── Phase 2 — Detail pages ─────────────────────────────────────────────

    async def parse_detail(self, response: Response) -> AsyncGenerator:
        zpid: str = response.meta.get("zpid", "")
        logger.info("  [detail] zpid=%s", zpid)

        el = response.find("#__NEXT_DATA__")
        if not el:
            logger.warning("No __NEXT_DATA__ on detail page zpid=%s — marking done", zpid)
            await db.mark_status(self.db_path, zpid, "done")
            return

        try:
            detail = p.parse_listing_detail(json.loads(el.text))
            merged_data: Optional[str] = None
            if detail.get("raw_data"):
                merged_data = json.dumps(detail["raw_data"], ensure_ascii=False)

            await db.update_detail(
                self.db_path,
                zpid,
                detail.get("description"),
                detail.get("photo_url"),
                merged_data,
            )
            yield {"zpid": zpid, "status": "done"}

        except Exception as exc:
            logger.error("Detail parse error zpid=%s: %s", zpid, exc)
            await db.mark_status(self.db_path, zpid, "failed")


# ── Runner ─────────────────────────────────────────────────────────────────────

async def run(db_path: str = config.DB_PATH) -> None:
    import database as db_mod
    await db_mod.init_db(db_path)

    spider = ZillowSpider(db_path=db_path)
    done = failed = 0

    async for item in spider.stream():
        if item.get("status") == "done":
            done += 1
        elif item.get("status") == "failed":
            failed += 1

    counts = await db_mod.count_by_status(db_path)
    logger.info("Crawl complete — done=%d failed=%d | DB: %s", done, failed, counts)
