from mlp_tools.mlp_tools.fetcher_platform import (
    BaseFetcher,
    CompetitorEntry,
    FetcherConfig,
)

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


class AutodocBrandFetcher(BaseFetcher):
    CONFIG = FetcherConfig(
        name="bot_autodoc.co.uk_crawl_raw",
        domain="autodoc.co.uk",
        region="GB",
        mime="text/html",
    )

    BASE_URL = (
        "https://www.autodoc.co.uk/"
    )

    brand = "k&n"

    def crawl(self):
        """
        Crawl ALL tyres pages for all brands:
            - browse brand list to get all brand URLs
            - Compute all pages
            - Load each page, dump HTML
        """

        self.driver = Driver(uc=True)
        self.driver.set_page_load_timeout(120)  # 3 minute timeout

        # self._safe_get('https://chromewebstore.google.com/detail/free-vpn-for-chrome-vpn-p/majdfhpaihoncoakbjgbdhglocklcgno?hl=en-US&utm_source=ext_sidebar')
        # input("Please solve the VPN in the browser and press Enter to continue...")
        # time.sleep(1)

        self._safe_get(self.BASE_URL)
        input("Please solve the CAPTCHA in the browser and press Enter to continue...")
        time.sleep(1)
        
        pages = 437

        for page in range(1, pages):
            if page == 1:
                url = f"https://www.autodoc.co.uk/v2/spares-search?keyword=Denso"
            else:
                url = f"https://www.autodoc.co.uk/v2/spares-search?keyword=Denso&page={page}"
            self._safe_get(url)
            time.sleep(3)  # Increased sleep for lazy-loaded content
        
            soup = BeautifulSoup(self.driver.page_source, "html.parser")

            print(f"[Autodoc] Fetching page {page} -> {url}")

            self.dump_page(
                self.driver.page_source,
                url=url,
                meta={"page": page},
            )   

    def parse_file(self, file_path: str, info: RawSource):
        """
        Parse the saved HTML page and extract tyres prices (WITHOUT FITTING ONLY).
        """
        with open(file_path, "r", encoding="utf-8") as f:
            html = f.read()

        soup = BeautifulSoup(html, "lxml")

        entries = []

        products = soup.select('.listing-item')
        print(len(products))

        if not products:
            return ParsingResult()
        
        for prod in products:
            #product_link
            url_el = prod.select_one(".listing-item__name")
            page_url = url_el.get("href", "") if url_el else None

            if page_url == None:
                url_el = prod.select_one(".listing-item .btn--md")
                page_url = url_el.get("data-link", "") if url_el else None      

            # Extract SKU (best-effort from URL slug, usually last part)
            sku_el = prod.select_one(".listing-item__article-item") if prod.select_one(".listing-item__article-item") else prod.select(".listing-item__article")[-1]
            sku0 = sku_el.get_text(strip=True).split(':')[-1].strip() if sku_el else None
            # print(sku0)
            if not sku0:
                continue

            sku1 = sku0.replace(' ', '').strip()

            # row_list_el = prod.select(".product-description__item")
            # row_list = [el.get_text(strip=True) for el in row_list_el]
            # ean_list = [s.split(':')[-1].strip() for s in row_list if 'EAN' in s]

            # if ean_list == []:
            #     ean_list = [prod.select_one(".listing-item__article").get_text(strip=True).replace("EAN: ", "").strip()]

            # Prices - with error handling
            price_text = prod.select_one('.listing-item__price-new').get_text(strip=True)
                
            price = self._parse_price(price_text)
            if price > Decimal("140"):
                ship_price = 0.0
            else:
                ship_price = 8.45

            skus = [f'{sku1}']

            for sku in skus:
                entries.append(
                    CompetitorEntry(
                        product_sku=sku,
                        match_quality=100,
                        price=price,
                        currency="GBP",
                        url= page_url,
                        domain="autodoc.co.uk",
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
            .replace("K&N-", "")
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

    # # ✅ ✅ ✅ THIS IS THE ONLY PLACE WHERE EAN FILTERING HAPPENS
    # def _upsert_competitor_price_feed(self, session, price_feed_entries):
    #     """
    #     Override parent DB insert to SKIP invalid EANs safely.
    #     Maps EAN -> SKU for the foreign key constraint.
    #     """

    #     # ✅ Load EAN -> SKU mapping ONCE per batch
    #     ean_to_sku = {
    #         row[0]: row[1]
    #         for row in session.execute(
    #             text("SELECT barcode, sku FROM common.product WHERE barcode IS NOT NULL")
    #         )
    #     }

    #     filtered_entries = []
    #     skipped_entries = []

    #     for entry in price_feed_entries:
    #         ean = entry["product_sku"]
    #         if ean in ean_to_sku:
    #             # Replace EAN with actual SKU for the database constraint
    #             print("   ✅ Valid EAN:", ean)
    #             entry["product_sku"] = ean_to_sku[ean]
    #             filtered_entries.append(entry)
    #         else:
    #             skipped_entries.append(ean)

    #     # ✅ Log skipped EANs
    #     if skipped_entries:
    #         print("⚠️ Skipped invalid EANs:")
    #         for ean in skipped_entries:
    #             print("   ❌", ean)

    #     print(f"✅ Insertable entries: {len(filtered_entries)}")
    #     print(f"❌ Skipped entries: {len(skipped_entries)}")

    #     # ✅ Call ORIGINAL parent method with SAFE data only
    #     return super()._upsert_competitor_price_feed(session, filtered_entries)

    # def _upsert_shipment(self, session, shipment_entries):
    #     """
    #     Override parent to filter out shipment entries with invalid SKUs.
    #     Maps barcode (EAN) -> SKU for the foreign key constraint.
    #     Also adds competitor_id for COMPETITOR shipper entries.
    #     """
    #     # ✅ Load barcode -> SKU mapping ONCE per batch
    #     barcode_to_sku = {
    #         row[0]: row[1]
    #         for row in session.execute(
    #             text("SELECT barcode, sku FROM common.product WHERE barcode IS NOT NULL")
    #         )
    #     }

    #     filtered_entries = []
    #     skipped_entries = []

    #     for entry in shipment_entries:
    #         barcode = entry["product_sku"]
    #         if barcode in barcode_to_sku:
    #             # Replace barcode with actual SKU for the database constraint
    #             entry["product_sku"] = barcode_to_sku[barcode]
    #             filtered_entries.append(entry)
    #         else:
    #             skipped_entries.append(barcode)

    #     if skipped_entries:
    #         print(f"⚠️ Skipped {len(skipped_entries)} shipment entries with invalid barcodes")

    #     # ✅ Add competitor_id to COMPETITOR shipper entries

    #     for entry in filtered_entries:
    #         if entry.get("shipper") == "COMPETITOR" and "competitor_id" not in entry:
    #             competitor = session.query(Competitor).filter_by(
    #                 domain=self.CONFIG.domain
    #             ).first()
    #             if competitor:
    #                 entry["competitor_id"] = competitor.id
    #             else:
    #                 print(f"⚠️ No competitor found for domain: {self.CONFIG.domain}")

    #     # ✅ Call parent with filtered data only
    #     return super()._upsert_shipment(session, filtered_entries)
    

    def _parse_price(self, text: str):
        """
        Convert price text like '£290.00' into Decimal.
        """
        if not text:
            return None
        cleaned = text.replace("£", "").replace(",", "").strip()
        try:
            return Decimal(cleaned)
        except Exception:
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
    fetcher = AutodocBrandFetcher()
    fetcher.crawl()
    # fetcher.process_raw_sources(parse_all=False)

 