from mlp_tools.mlp_tools.fetcher_platform import BaseFetcher, CompetitorEntry, FetcherConfig

from mlp_tools.mlp_pg.mlp_pg.models.raw_source import RawSource
from mlp_tools.mlp_pg.mlp_pg.models.competitor import Competitor

from mlp_tools.mlp_tools.fetcher_platform.competitor.models import CompetitorShipment
from mlp_tools.mlp_tools.fetcher_platform.models import ParsingResult
from mlp_tools.mlp_tools.fetcher_platform.competitor.models import PriceVatStatus

from mlp_tools.mlp_pg.mlp_pg.models.product import Product
from mlp_tools.mlp_pg.mlp_pg.models.supplier_sku_mapping import SupplierSkuMapping
from mlp_tools.mlp_pg.mlp_pg.utils.connection import create_connection
from mlp_tools.mlp_tools.consts import STORE_CONFIG

from bs4 import BeautifulSoup
from decimal import Decimal
import math
import re
import time
from selenium import webdriver
import urllib.parse
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from seleniumbase import Driver
from sqlalchemy import text

from dotenv import load_dotenv
load_dotenv(override=True)


class TorqueGTBrandFetcher(BaseFetcher):
    CONFIG = FetcherConfig(
        name="bot_torque-gt.co.uk_crawl_raw",
        domain="torque-gt.co.uk",
        region="GB",
        mime="text/html",
    )

    BASE_URL = (
        "https://www.torque-gt.co.uk/"
    )

    brand = "Spoon Sports"

    def _scroll_and_load_all_products(self, max_scrolls=20, scroll_pause_time=3):
        """
        Scroll down to trigger lazy loading and wait until all products are loaded.
        Returns count of products loaded.
        """
        print("⏳ Loading all products by scrolling...")

        previous_product_count = 0
        scroll_count = 0
        no_new_products_count = 0

        while scroll_count < max_scrolls:
            # Get current product count
            soup = BeautifulSoup(self.driver.page_source, "html.parser")
            current_products = soup.select('.card__title')
            current_product_count = len(current_products)

            if current_product_count == previous_product_count:
                no_new_products_count += 1
                if no_new_products_count >= 5:  # Stop if no new products in 5 consecutive scrolls
                    print(f"✅ All products loaded! Total: {current_product_count}")
                    break
            else:
                no_new_products_count = 0
                print(f"📦 Products loaded: {current_product_count}")

            # Scroll down
            self.driver.execute_script("window.scrollBy(0, window.innerHeight);")
            time.sleep(5)  # Additional pause after scroll
            time.sleep(scroll_pause_time)

            previous_product_count = current_product_count
            scroll_count += 1

        return current_product_count

    def crawl(self):
        """
        Crawl pages for by brands:
            - Compute all pages
            - Load each page, dump HTML
        """
        self.driver = Driver(uc=True)
        self.driver.set_page_load_timeout(120)  # 3 minute timeout

        self._safe_get('https://chromewebstore.google.com/detail/free-vpn-for-chrome-vpn-p/majdfhpaihoncoakbjgbdhglocklcgno?hl=en-US&utm_source=ext_sidebar')
        input("Please solve the VPN in the browser and press Enter to continue...")
        time.sleep(1)

        # self._safe_get(self.BASE_URL)
        # input("Please solve the CAPTCHA in the browser and press Enter to continue...")

        url = 'https://torque-gt.co.uk/search?q=Spoon+Sports&type=article%2Cpage%2Cproduct&options%5Bprefix%5D=last&sort_by=relevance&filter.p.m.custom.brand=Spoon+Sports'
        self._safe_get(url)
        time.sleep(3)

        # input("Please scroll in the browser and press Enter to continue...")

        # Load all products by scrolling
        product_count = self._scroll_and_load_all_products(max_scrolls=20, scroll_pause_time=2)

        print(f"[Torque GT] Fetching {product_count} products from {url}")


        soup = BeautifulSoup(self.driver.page_source, "html.parser")
        products = soup.select('.card__title a.card-link')

        product_urls = []
        for a in products:
            href = a.get('href')
            if href:
                # Convert relative URLs to absolute
                if href.startswith('/'):
                    href = 'https://torque-gt.co.uk' + href
                elif not href.startswith('http'):
                    href = 'https://torque-gt.co.uk/' + href
                product_urls.append(href)
            
        for product_url in product_urls:
            self._safe_get(f'{product_url}?currency=GBP')
            time.sleep(2)

            self.dump_page(
                self.driver.page_source,
                url=product_url,
                meta={"page": 1},
            )   

    def parse_file(self, file_path: str, info: RawSource):
        """
        Parse the saved HTML page and extract prices (WITHOUT FITTING ONLY).
        """
        with open(file_path, "r", encoding="utf-8") as f:
            html = f.read()

        soup = BeautifulSoup(html, "lxml")

        entries = []

        #product_link
        page_url = info.url

        # Extract SKU (best-effort from URL slug, usually last part)
        sku_el = soup.select_one(".product-sku__value")
        sku0 = sku_el.get_text(strip=True) if sku_el else None
        # print(sku0)

        if not sku0:
            return ParsingResult()

        sku1 = sku0.replace(" ", "").strip()

        # Prices - with error handling
        price_text = soup.select_one('.product-info__block .price__default .price__current').get_text(strip=True)
        print(f"page_url: {page_url}, price_text: {price_text}")
        if not price_text:
            return ParsingResult()
        
        price = self._parse_price(price_text)

        # if price > Decimal("99"):
        ship_price = 0.0
        # else:
        #     ship_price = 5

        skus = [sku1]

        for sku in skus:
            entries.append(
                CompetitorEntry(
                    product_sku=sku,
                    match_quality=100,
                    price=price,
                    currency="GBP",
                    url=page_url,
                    domain="torque-gt.co.uk",
                    shipment=CompetitorShipment(
                        origin="GB",
                        destination="GB",
                        currency="GBP",
                        price=ship_price,
                    ),
                )
            )

        return ParsingResult(competitor_entries=entries)


    def _normalize_sku(self, sku: str) -> str:
        """Normalize SKUs to the form stored in `common.product.sku`."""
        if not sku or not isinstance(sku, str):
            return ""
        return (
            sku.upper()
            .replace("SPOON-", "")
            .replace(" ", "")
            .strip()
        )


    # ✅ ✅ ✅ THIS IS THE ONLY PLACE WHERE SKU FILTERING HAPPENS
    def _upsert_competitor_price_feed(self, session, price_feed_entries):
        """
        Override parent DB insert to SKIP invalid SKUs and entries without price.
        Uses case-insensitive SKU matching and filters by brand.
        """

        # ✅ Load SKU mapping: normalized -> (real stored SKU, brand_name)
        sku_mapping = {}
        for (sku, brand_name) in session.execute(text("SELECT sku, brand_name FROM common.product")):
            norm = self._normalize_sku(sku)
            if norm:
                sku_mapping[norm] = (sku, brand_name)

        filtered_entries = []
        skipped_entries = []

        for entry in price_feed_entries:
            # ✅ Skip if price is missing
            if entry.get("price_gross") is None:
                sku_display = entry.get("product_sku") or "<MISSING_SKU>"
                skipped_entries.append(f"{sku_display} (missing price)")
                continue

            # Validate SKU exists and is a string before calling .upper()
            sku = entry.get("product_sku")
            if not sku or not isinstance(sku, str):
                skipped_entries.append(f"{sku} (invalid sku)")
                continue

            norm = self._normalize_sku(sku)
            mapped = sku_mapping.get(norm)
            if mapped and isinstance(mapped[1], str) and self.brand.lower() in mapped[1].lower():
                # Use the canonical stored SKU so FK constraint passes
                entry["product_sku"] = mapped[0]
                filtered_entries.append(entry)
            else:
                skipped_entries.append(sku)

        # ✅ Log skipped SKUs
        if skipped_entries:
            print("⚠️ Skipped invalid SKUs:")
            for sku in skipped_entries:
                print("   ❌", sku)

        print(f"✅ Insertable entries: {len(filtered_entries)}")
        print(f"❌ Skipped entries: {len(skipped_entries)}")

        # ✅ Call ORIGINAL parent method with SAFE data only
        return super()._upsert_competitor_price_feed(session, filtered_entries)

    def _upsert_shipment(self, session, shipment_entries):
        """
        Override parent to filter out shipment entries with invalid SKUs.
        Prevents foreign key constraint violations.
        Also adds competitor_id for COMPETITOR shipper entries.
        """
        # ✅ Load SKU mapping: normalized -> (real stored SKU, brand_name)
        sku_mapping = {}
        for (sku, brand_name) in session.execute(text("SELECT sku, brand_name FROM common.product")):
            norm = self._normalize_sku(sku)
            if norm:
                sku_mapping[norm] = (sku, brand_name)

        # ✅ Filter shipment entries to only include valid SKUs (and normalize to actual stored SKU)
        filtered_entries = []
        skipped_entries = []
        for entry in shipment_entries:
            sku = entry.get("product_sku")
            if not sku or not isinstance(sku, str):
                skipped_entries.append(sku)
                continue

            norm = self._normalize_sku(sku)
            mapped = sku_mapping.get(norm)
            if mapped and isinstance(mapped[1], str) and self.brand.lower() in mapped[1].lower():
                entry["product_sku"] = mapped[0]
                filtered_entries.append(entry)
            else:
                skipped_entries.append(sku)

        if len(filtered_entries) < len(shipment_entries):
            skipped = len(shipment_entries) - len(filtered_entries)
            print(f"⚠️ Skipped {skipped} shipment entries with invalid SKUs")

        # ✅ Add competitor_id to COMPETITOR shipper entries

        for entry in filtered_entries:
            if entry.get("shipper") == "COMPETITOR" and "competitor_id" not in entry:
                competitor = session.query(Competitor).filter_by(
                    domain=self.CONFIG.domain
                ).first()
                if competitor:
                    entry["competitor_id"] = competitor.id
                else:
                    print(f"⚠️ No competitor found for domain: {self.CONFIG.domain}")

        # ✅ Call parent with filtered data only
        return super()._upsert_shipment(session, filtered_entries)


    def _parse_price(self, text: str):
        """
        Convert price text like '£290.00' into Decimal.
        """
        if not text:
            return None
        cleaned = text.replace("£", "").replace(",", "").strip()
        try:
            return Decimal(cleaned)
        except:
            return None

    def _safe_get(self, url: str, retries: int = 3):
        """
        Safely load a URL with retry logic for timeout errors.
        """
        for attempt in range(retries):
            try:
                self.driver.get(url)
                return
            except Exception as e:
                if attempt < retries - 1:
                    print(f"⚠️ Timeout loading {url}, retrying... (attempt {attempt + 1}/{retries})")
                    time.sleep(5)  # Wait before retry
                else:
                    print(f"❌ Failed to load {url} after {retries} attempts: {e}")
                    raise

if __name__ == "__main__":
    fetcher = TorqueGTBrandFetcher()
    # fetcher.crawl()
    fetcher.process_raw_sources(parse_all=False)