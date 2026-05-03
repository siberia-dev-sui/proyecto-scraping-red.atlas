import os

# ── Database ──────────────────────────────────────────────────────────────────
DB_PATH = os.getenv("ZILLOW_DB_PATH", "listings.db")

# ── Retry policy ─────────────────────────────────────────────────────────────
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "3"))

# ── Browser ───────────────────────────────────────────────────────────────────
HEADLESS = os.getenv("HEADLESS", "true").lower() == "true"
PAGE_TIMEOUT_MS = int(os.getenv("PAGE_TIMEOUT_MS", "45000"))  # milliseconds

# ── Scraping behaviour ────────────────────────────────────────────────────────
MAX_PAGES = int(os.getenv("MAX_PAGES", "20"))
# Concurrency for phase-2 detail fetches (keep low — PerimeterX detects bursts)
DETAIL_CONCURRENCY = int(os.getenv("DETAIL_CONCURRENCY", "1"))

# Human-like delay between navigations (seconds)
NAV_DELAY_MIN = float(os.getenv("NAV_DELAY_MIN", "2.0"))
NAV_DELAY_MAX = float(os.getenv("NAV_DELAY_MAX", "4.5"))

# ── Filters ───────────────────────────────────────────────────────────────────
MIN_BEDROOMS = 2

# Puerto Rico bounding box (used in searchQueryState)
PR_BOUNDS = {
    "west": -67.998751,
    "east": -65.168503,
    "south": 17.831509,
    "north": 18.568002,
}

# Confirmed from live Zillow response (zillow.com/pr/ default queryState)
PR_REGION_ID = 48
PR_REGION_TYPE = 2

# ── Search configurations ─────────────────────────────────────────────────────
SEARCH_CONFIGS = [
    {"listing_status": "FOR_SALE", "is_rent": False},
    {"listing_status": "FOR_RENT", "is_rent": True},
]
