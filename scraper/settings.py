# See https://docs.scrapy.org/en/latest/topics/settings.html#project-settings
import os

LOG_LEVEL = "INFO"

BOT_NAME = "jobsensai"
USER_AGENT = "JobSensaiBot/1.0 (+https://github.com/oberpierre/JobSensai)"
ROBOTSTXT_OBEY = True
ROBOTSTXT_USER_AGENT = "JobSensaiBot"
# Eightfold answers a first request 429 while setting the cookies its retry needs.
COOKIES_ENABLED = True
RETRY_ENABLED = True
RETRY_HTTP_CODES = [429, 500, 502, 503, 504, 522, 524, 408]
AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 1.0
AUTOTHROTTLE_MAX_DELAY = 10.0
AUTOTHROTTLE_TARGET_CONCURRENCY = 1.0

# Off by default as in production, a scheduled run is expected to be a fresh pod,
# so the cache is written and never read. Opt in by setting SCRAPY_HTTPCACHE.
HTTPCACHE_ENABLED = os.getenv("SCRAPY_HTTPCACHE", "").lower() in {"1", "true", "yes"}
HTTPCACHE_EXPIRATION_SECS = 86400  # 1 day
# Absolute so Scrapy's data_path() skips joining under .scrapy: the image's
# non-root user can't create that directory under workdir /app.
HTTPCACHE_DIR = "/tmp/jobsensai-httpcache"
# A cached 429 would answer the retry that carries the cookie.
HTTPCACHE_IGNORE_HTTP_CODES = [429]
HTTPCACHE_STORAGE = "scrapy.extensions.httpcache.FilesystemCacheStorage"

# A request marked playwright=True is rendered, and any other is fetched as before.
TWISTED_REACTOR = "twisted.internet.asyncioreactor.AsyncioSelectorReactor"
DOWNLOAD_HANDLERS = {
    "http": "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler",
    "https": "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler",
}
PLAYWRIGHT_BROWSER_TYPE = "chromium"
PLAYWRIGHT_LAUNCH_OPTIONS = {"headless": True}
PLAYWRIGHT_WAIT_UNTIL = os.getenv("PLAYWRIGHT_WAIT_UNTIL", "networkidle")
PLAYWRIGHT_MAX_CONTEXTS = int(os.getenv("PLAYWRIGHT_MAX_CONTEXTS", 1))
PLAYWRIGHT_MAX_PAGES_PER_CONTEXT = int(os.getenv("PLAYWRIGHT_MAX_PAGES_PER_CONTEXT", 1))
# Without this the browser announces itself as Chrome instead of as the crawler.
PLAYWRIGHT_CONTEXTS = {"default": {"user_agent": USER_AGENT}}

ITEM_PIPELINES = {
    "scraper.pipelines.BronzeLayerPipeline": 300,
}

# Redis
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = int(os.getenv("REDIS_PORT", 6379))
