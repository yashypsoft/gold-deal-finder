import html as html_lib
import json
import os
import socket
import requests
import time
import re
import random
import urllib.parse
from typing import Dict, List, Optional, Tuple, Any
from config import (
    AJIO_API_URL, MYNTRA_PROXY, SEARCH_PARAMS, REQUEST_DELAY, GST_RATE,
    PLAUSIBLE_PRICE_RATIO_MIN, PLAUSIBLE_PRICE_RATIO_MAX, MAX_PRODUCT_WEIGHT_G,
)
from price_calculator import GoldPriceCalculator, expected_price_with_gst, normalize_purity
import math
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

_EXCLUDE_PATTERNS = [
    r'gold[- ]plated',
    r'gold plated',
    r'american diamond',
    r'multi[- ]piece set',
    r'\d+[- ]piece\s+(?:suit|spread|collar|set)',
    r'embellished\s+\d+[- ]piece',
    r'mangalsutra',
    r'necklace',
    r'lobster closure',
    r'stone[- ]studded',
    r'beaded multi',
    r'e[- ]?gift\s*card',
    r'gift\s*card',
    r'gift\s*voucher',
    r'bangladeshi',
    r'rough\s*coin',
    r'imitation',
    r'artificial',
    r'replica',
    r'\bbrass\b',
    r'\bcopper\b',
    r'\balloy\b',
    r'rolled\s*gold',
    r'micro\s*gold',
    r'(?:one|1)\s*gram\s*gold',
    r'panchdhatu',
    r'ashtadhatu',
]
_EXCLUDE_RE = re.compile('|'.join(_EXCLUDE_PATTERNS), re.IGNORECASE)
 
 
def is_real_gold_product(title: str) -> bool:
    """Return False for gold-plated / fashion / non-coin products."""
    return not bool(_EXCLUDE_RE.search(title))


def is_plausible_gold_price(selling_price: float, expected_price: float) -> bool:
    """Reject fake/imitation listings priced below 50% of expected gold melt value."""
    return selling_price >= 1000 and expected_price > 0 and (selling_price / expected_price) >= 0.50


_TRACKING_PARAMS = re.compile(r'^(utm_|ref|fbclid|gclid|affid|affExtParam|tag$)', re.IGNORECASE)


def clean_url(url: str) -> str:
    """Remove whitespace/control characters (DATA-2: Bhima slugs contained \r\n) and tracking params."""
    if not url:
        return ''
    url = re.sub(r'\s+', '', str(url))
    try:
        parts = urllib.parse.urlsplit(url)
        query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                 if not _TRACKING_PARAMS.match(k)]
        return urllib.parse.urlunsplit((
            parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip('/') or '/',
            urllib.parse.urlencode(query), '',
        ))
    except ValueError:
        return url


def validate_and_clean_products(products: List[Dict], rate_24k: float, rate_22k: float) -> Tuple[List[Dict], List[Dict]]:
    """Single plausibility gate applied to every source (DATA-1/2/3).

    Re-prices each listing against the benchmark (pre-GST board rate + GST) and quarantines
    listings whose price is implausible for their parsed weight and purity: these are almost
    always parse errors (e.g. a 0.5 g coin read as 500 g). Duplicates by URL keep the lowest price.
    Returns (valid, rejected); rejected rows carry a 'reject_reason'.
    """
    valid_by_url: Dict[str, Dict] = {}
    rejected: List[Dict] = []

    def reject(item: Dict, reason: str) -> None:
        bad = dict(item)
        bad['reject_reason'] = reason
        rejected.append(bad)

    for item in products:
        try:
            weight = float(item.get('weight_grams') or 0)
            price = float(item.get('selling_price') or 0)
        except (TypeError, ValueError):
            reject(item, 'non_numeric_weight_or_price')
            continue
        purity = normalize_purity(item.get('purity'))
        if purity is None:
            reject(item, 'unknown_purity')
            continue
        if weight <= 0 or weight > MAX_PRODUCT_WEIGHT_G:
            reject(item, 'weight_out_of_range')
            continue
        if price < 1000:
            reject(item, 'price_too_low')
            continue
        expected = expected_price_with_gst(weight, purity, rate_24k, rate_22k)
        ratio = price / expected if expected > 0 else 0
        if not (PLAUSIBLE_PRICE_RATIO_MIN <= ratio <= PLAUSIBLE_PRICE_RATIO_MAX):
            reject(item, f'implausible_price_ratio_{ratio:.3f}')
            continue

        clean = dict(item)
        clean['purity'] = purity
        clean['url'] = clean_url(item.get('url', ''))
        clean['expected_price'] = expected
        clean['spot_price'] = round(expected / weight / (1 + GST_RATE / 100.0), 2)
        clean['gst_percent'] = GST_RATE
        clean['price_per_gram'] = round(price / weight, 2)
        discount = round(((expected - price) / expected) * 100, 2)
        clean['discount_percent'] = discount
        clean['premium_percent'] = round(-discount, 2)

        key = clean['url'] or f"{clean.get('source')}|{clean.get('title')}|{weight}"
        existing = valid_by_url.get(key)
        if existing is None or price < float(existing.get('selling_price') or 0):
            valid_by_url[key] = clean

    return list(valid_by_url.values()), rejected

class GoldScraper:
    def __init__(self):
        self.price_calculator = GoldPriceCalculator()
        self.last_rejected: List[Dict] = []
        self.ajio_headers = {
            'authority': 'www.ajio.com',
            'accept': 'application/json, text/plain, */*',
            'accept-language': 'en-US,en;q=0.9',
            'referer': 'https://www.ajio.com/',
            'sec-ch-ua': '"Not(A:Brand";v="8", "Chromium";v="144", "Google Chrome";v="144"',
            'sec-ch-ua-mobile': '?0',
            'sec-ch-ua-platform': '"macOS"',
            'sec-fetch-dest': 'empty',
            'sec-fetch-mode': 'cors',
            'sec-fetch-site': 'same-origin',
            'user-agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36',
        }

    def _get_warp_proxies(self) -> Optional[Dict[str, str]]:
        """Return local Cloudflare WARP SOCKS5 proxy dict if listening on 127.0.0.1:40000."""
        try:
            with socket.create_connection(("127.0.0.1", 40000), timeout=0.3):
                return {"http": "socks5h://127.0.0.1:40000", "https": "socks5h://127.0.0.1:40000"}
        except OSError:
            return None
    
    def create_myntra_session(self):
        """Create and prepare a session for Myntra with proper cookies"""
        s = requests.Session()
        
        base_headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/120.0.0.0 Safari/537.36",
            "Accept-Language": "en-GB,en;q=0.9",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Connection": "keep-alive",
        }
        
        # First visit to generate cookies
        s.get("https://www.myntra.com", headers=base_headers, timeout=15)
        time.sleep(random.uniform(1, 2))
        
        # Visit gold coins page
        s.get("https://www.myntra.com/gold-coin", headers=base_headers, timeout=15)
        time.sleep(random.uniform(1, 2))
        
        # Set pincode cookie
        s.cookies.set(
            "mynt-ulc",
            "pincode:384345|addressId:",
            domain=".myntra.com"
        )
        
        return s, base_headers
    
    # def extract_purity_and_weight(self, title: str) -> Tuple[Optional[str], Optional[float]]:
    #     """
    #     Extract purity and weight from product title
    #     Returns: (purity, weight_in_grams)
    #     """
    #     title_lower = title.lower()
        
    #     # Extract purity
    #     purity = None
    #     purity_patterns = [
    #         (r'24\s*kt|24\s*karat|999|24k', '24K'),
    #         (r'22\s*kt|22\s*karat|916|22k', '22K'),
    #         (r'18\s*kt|18\s*karat|750|18k', '18K'),
    #         (r'14\s*kt|14\s*karat|585|14k', '14K'),
    #     ]
        
    #     for pattern, purity_value in purity_patterns:
    #         if re.search(pattern, title_lower):
    #             purity = purity_value
    #             break
        
    #     # SPECIAL CASE 1: Handle parentheses with plus signs (like "4.5 Gm (0.5 Gm + 2 Gm + 2 Gm)")
    #     # First, check if there's a weight outside parentheses and a sum inside parentheses
    #     parentheses_pattern = r'(\d+\.?\d*)\s*gm?\s*\(([^)]+)\)'
    #     parentheses_match = re.search(parentheses_pattern, title_lower)
        
    #     if parentheses_match:
    #         # We have a pattern like "4.5 Gm (0.5 Gm + 2 Gm + 2 Gm)"
    #         outside_weight = float(parentheses_match.group(1))
    #         inside_content = parentheses_match.group(2)
            
    #         # Extract all weights from inside parentheses
    #         inside_weights = re.findall(r'(\d+\.?\d*)\s*gm?', inside_content)
    #         if inside_weights:
    #             # Sum the inside weights
    #             inside_sum = sum(float(w) for w in inside_weights)
                
    #             # If outside weight matches the sum, return the outside weight
    #             if abs(outside_weight - inside_sum) < 0.01:
    #                 return purity, outside_weight
        
    #     # SPECIAL CASE 2: Handle plus signs (these should ALWAYS be summed)
    #     if '+' in title_lower:
    #         parts = re.split(r'\s*\+\s*', title_lower)
    #         plus_weights = []
            
    #         for part in parts:
    #             weight_match = re.search(r'(\d+\.?\d*)\s*gm?', part)
    #             if weight_match:
    #                 try:
    #                     weight = float(weight_match.group(1))
    #                     if 0.001 <= weight <= 1000:
    #                         plus_weights.append(weight)
    #                 except:
    #                     continue
            
    #         if plus_weights:
    #             # Return the SUM of all weights found with plus signs
    #             total_weight = sum(plus_weights)
    #             return purity, total_weight
        
    #     # SPECIAL CASE 3: Handle hyphen pattern
    #     hyphen_pattern = r'-\s*(\d+\.?\d*)\s*gm?'
    #     hyphen_match = re.search(hyphen_pattern, title_lower)
    #     if hyphen_match:
    #         try:
    #             weight = float(hyphen_match.group(1))
    #             return purity, weight
    #         except:
    #             pass
        
    #     # SPECIAL CASE 4: Handle patterns where weight is explicitly stated first
    #     # (like "4.5 Gm" at the beginning)
    #     first_weight_pattern = r'^.*?(\d+\.?\d*)\s*gm?'
    #     first_match = re.search(first_weight_pattern, title_lower)
        
    #     # Find all weights
    #     weight_patterns = [
    #         r'(\d+\.?\d*)\s*gm\b',
    #         r'(\d+\.?\d*)\s*gram\b',
    #         r'(\d+\.?\d*)\s*g\b(?!\w)',
    #         r'(\d+\.?\d*)\s*grams\b',
    #         r'(\d+\.?\d*)\s*gr\b',
    #     ]
        
    #     all_weights = []
    #     for pattern in weight_patterns:
    #         matches = re.finditer(pattern, title_lower)
    #         for match in matches:
    #             try:
    #                 num_float = float(match.group(1))
    #                 # Filter out purity numbers
    #                 if num_float not in [24, 22, 18, 14, 999, 916, 750, 585]:
    #                     if 0.001 <= num_float <= 1000:
    #                         all_weights.append(num_float)
    #             except:
    #                 continue
        
    #     if all_weights:
    #         # Check if all weights are the same
    #         if all(w == all_weights[0] for w in all_weights):
    #             # All weights are identical, return that weight
    #             return purity, all_weights[0]
    #         else:
    #             # Different weights, sum them
    #             return purity, sum(all_weights)
        
    #     return purity, None
    def extract_purity(self, text: str) -> Optional[str]:
        """
        Extract gold purity (24K, 22K, 18K, 14K, 995) from text.
        """
        if not text:
            return None
        text_lower = text.lower()
        purity_patterns = [
            (r'24\s*(?:\([^)]*\)\s*)?(?:kt|karat|carat|ct|k)\b|\b999(?:\.?9)?\b|\b99\.9\d?\s*%', '24K'),
            (r'22\s*(?:\([^)]*\)\s*)?(?:kt|karat|carat|ct|k)\b|\b916\b|\b91\.6\d?\s*%', '22K'),
            (r'18\s*(?:\([^)]*\)\s*)?(?:kt|karat|carat|ct|k)\b|\b750\b|\b75(?:\.0)?\s*%', '18K'),
            (r'14\s*(?:\([^)]*\)\s*)?(?:kt|karat|carat|ct|k)\b|\b585\b|\b58\.5\s*%', '14K'),
            (r'\b995\b', '995'),
        ]
        for pattern, purity_value in purity_patterns:
            if re.search(pattern, text_lower):
                return purity_value
        return None

    def extract_purity_and_weight(self, title: str, default_purity: Optional[str] = None) -> Tuple[Optional[str], Optional[float]]:
        """
        Extract purity and weight from a gold product title.
        Returns: (purity, weight_in_grams)
    
        Purity can be None for items labelled 'Pure Gold' without explicit karat.
        Weight can be None if no weight info is present in the title.
        """
        title_lower = title.lower()
    
        # Quick exclusion
        if not is_real_gold_product(title):
            return None, None
    
        # ── PURITY ───────────────────────────────────────────────────────────────
        purity = self.extract_purity(title)

        def resolve_purity(current: Optional[str]) -> Optional[str]:
            if current:
                return current
            if default_purity:
                return default_purity
            if 'gold' in title_lower or any(k in title_lower for k in ['coin', 'bar', 'biscuit', 'ingot', 'bullion', 'sovereign', 'lakshmi', 'ganesh', 'victoria', 'pamp']):
                return '22K'
            return None

        # ── WEIGHT ───────────────────────────────────────────────────────────────
        PURITY_NUMBERS = {24, 22, 18, 14, 999, 9999, 916, 750, 585, 995}
    
        def is_valid_weight(n: float) -> bool:
            return n not in PURITY_NUMBERS and 0.001 <= n <= 10_000
    
        # Parentheses resolving (e.g., "(2gm x 3)", "(2gm + 1gm)")
        for paren_content in re.findall(r'\(([^)]+)\)', title_lower):
            # Check if it has a multiplication pattern like "2gm x 3" or "2g * 3"
            mult_match = re.search(r'(\d+\.?\d*)\s*(?:grams?|gms?|gm|gr|gg|g)?\s*(?:x|\*)\s*(\d+)', paren_content)
            if mult_match:
                each_w = float(mult_match.group(1))
                count = int(mult_match.group(2))
                calculated_total = each_w * count
                
                # Check for a matching outside weight
                title_without_paren = re.sub(r'\([^)]+\)', ' ', title_lower)
                outside_weights = []
                for w_match in re.finditer(r'(\d+\.?\d*)\s*(?:grams?|gms?|gm|gr|gg|g(?!\w))\b', title_without_paren):
                    w = float(w_match.group(1))
                    if is_valid_weight(w):
                        outside_weights.append(w)
                
                for ow in outside_weights:
                    if abs(ow - calculated_total) < 0.01:
                        return resolve_purity(purity), ow
                
                if is_valid_weight(calculated_total):
                    return resolve_purity(purity), calculated_total
    
            # Check if it has an addition pattern like "2gm + 1gm"
            if '+' in paren_content:
                inside_weights = [float(w) for w in re.findall(r'(\d+\.?\d*)\s*(?:grams?|gms?|gm|gr|gg|g(?!\w))\b', paren_content)]
                if inside_weights:
                    calculated_total = sum(inside_weights)
                    title_without_paren = re.sub(r'\([^)]+\)', ' ', title_lower)
                    outside_weights = []
                    for w_match in re.finditer(r'(\d+\.?\d*)\s*(?:grams?|gms?|gm|gr|gg|g(?!\w))\b', title_without_paren):
                        w = float(w_match.group(1))
                        if is_valid_weight(w):
                            outside_weights.append(w)
                    
                    for ow in outside_weights:
                        if abs(ow - calculated_total) < 0.01:
                            return resolve_purity(purity), ow
                    
                    if is_valid_weight(calculated_total):
                        return resolve_purity(purity), calculated_total
    
        # Check for multiplication pattern outside parentheses (e.g. "2gm x 3")
        mult_match = re.search(r'(\d+\.?\d*)\s*(?:grams?|gms?|gm|gr|gg|g)?\s*(?:x|\*)\s*(\d+)', title_lower)
        if mult_match:
            each_w = float(mult_match.group(1))
            count = int(mult_match.group(2))
            calculated_total = each_w * count
            
            span = mult_match.span()
            title_stripped = title_lower[:span[0]] + " " + title_lower[span[1]:]
            other_weights = []
            for w_match in re.finditer(r'(\d+\.?\d*)\s*(?:grams?|gms?|gm|gr|gg|g(?!\w))\b', title_stripped):
                w = float(w_match.group(1))
                if is_valid_weight(w):
                    other_weights.append(w)
            
            for ow in other_weights:
                if abs(ow - calculated_total) < 0.01:
                    return resolve_purity(purity), ow
            
            if is_valid_weight(calculated_total):
                return resolve_purity(purity), calculated_total
    
        # CASE 2: Contiguous plus sums outside parentheses (e.g., "2g+1g" or "1gm + 1gm")
        plus_expr = re.search(
            r'(\d+\.?\d*\s*(?:grams?|gms?|gm|gr|gg|g(?!\w))\s*(?:\+\s*\d+\.?\d*\s*(?:grams?|gms?|gm|gr|gg|g(?!\w)))+)',
            title_lower,
        )
        if plus_expr:
            plus_weights = [
                float(w)
                for w in re.findall(r'(\d+\.?\d*)\s*(?:grams?|gms?|gm|gr|gg|g(?!\w))', plus_expr.group(1))
                if is_valid_weight(float(w))
            ]
            if len(plus_weights) >= 2:
                return resolve_purity(purity), sum(plus_weights)
    
        # CASE 3: Hyphen before weight "Coin-1gm" "Coin- 0.500 gm"
        hyphen_match = re.search(r'-\s*(\d+\.?\d*)\s*(?:grams?|gms?|gm|gr|gg|g(?!\w))\b', title_lower)
        if hyphen_match:
            w = float(hyphen_match.group(1))
            if is_valid_weight(w):
                return resolve_purity(purity), w
    
        # CASE 4: Milligrams "100 Mg"
        mg_match = re.search(r'(\d+\.?\d*)\s*mg\b', title_lower)
        if mg_match:
            w_mg = float(mg_match.group(1))
            if 0.001 <= w_mg <= 10_000:
                return resolve_purity(purity), round(w_mg / 1000, 6)
    
        # CASE 5: General patterns
        weight_patterns = [
            r'(\d+\.?\d*)\s*(?:grams?|gms?|gm|gr|gg)\b',   # "1 Gms", "5 Gram", "0.5 gm", "10GG"
            r'(\d+\.?\d*)\s*g(?!\w)',                      # "1G", "0.3g", "0.25G"
        ]
        all_weights = []
        seen_pos: set = set()
        for pat in weight_patterns:
            for m in re.finditer(pat, title_lower):
                if m.start() in seen_pos:
                    continue
                try:
                    w = float(m.group(1))
                    if is_valid_weight(w):
                        all_weights.append(w)
                        seen_pos.add(m.start())
                except ValueError:
                    continue
    
        if all_weights:
            # Return first weight as total weight
            return resolve_purity(purity), all_weights[0]

        return resolve_purity(purity), None
    
    
    def determine_product_type(self, title: str, description: str = "") -> str:
        """
        Determine if product is jewellery or coin/bar
        """
        text = (title + " " + description).lower()
        
        coin_keywords = ['coin', 'sovereign', 'bar', 'biscuit', 'ingot', 'bullion', 'investment']
        jewellery_keywords = ['chain', 'pendant', 'ring', 'bangle', 'bracelet', 'earring', 
                             'necklace', 'mangalsutra', 'jewellery', 'jewelry', 'ornament']
        
        coin_count = sum(1 for keyword in coin_keywords if keyword in text)
        jewellery_count = sum(1 for keyword in jewellery_keywords if keyword in text)
        
        if coin_count > jewellery_count:
            return 'coin'
        else:
            return 'jewellery'
    
    def scrape_ajio(self) -> List[Dict]:
        print("🔄 Scraping AJIO...")
        products = []

        headers = {
            'accept': 'application/json, text/plain, */*',
            'accept-language': 'en-GB,en-US;q=0.9,en;q=0.8',
            'referer': 'https://www.ajio.com/search/?text=gold%20coin',
            'user-agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36'
        }

        def build_ajio_session(proxies: Optional[Dict[str, str]] = None):
            try:
                from curl_cffi import requests as cffi_requests
                s = cffi_requests.Session(impersonate='chrome136', proxies=proxies)
                try:
                    s.get('https://www.ajio.com/search/?text=gold%20coin', headers=headers, timeout=20)
                except Exception as warm_err:
                    print(f"AJIO warmup warning (proxy={bool(proxies)}): {warm_err}")
                return s, dict(s.cookies)
            except Exception as e:
                print(f"AJIO cffi init warning: {e}")
                return requests.Session(), {}

        warp = self._get_warp_proxies()
        proxy_candidates: List[Optional[Dict[str, str]]] = [None] + ([warp] if warp else [])

        active_cookies: Dict[str, str] = {}
        active_proxy: Optional[Dict[str, str]] = None
        p0_products: List[Dict] = []

        def fetch_page_data(page: int, cookies: Dict[str, str], proxies: Optional[Dict[str, str]]) -> Tuple[int, List[Dict]]:
            params = {
                'fields': 'SITE',
                'currentPage': page,
                'pageSize': 45,
                'format': 'json',
                'query': 'gold coin:relevance',
                'gridDensity': '3'
            }
            try:
                from curl_cffi import requests as cffi_requests
                s = cffi_requests.Session(impersonate='chrome136', proxies=proxies)
                for k, v in cookies.items():
                    s.cookies.set(k, v, domain='.ajio.com')
                r = s.get(AJIO_API_URL, params=params, headers=headers, timeout=20)
                if r.status_code != 200:
                    print(f"Page {page} failed: {r.status_code}")
                    return r.status_code, []
                data = r.json()
                page_products = []
                for p in data.get("products", []):
                    parsed = self._parse_ajio_product(p)
                    if parsed:
                        page_products.append(parsed)
                print(f"Page {page}: {len(page_products)} valid")
                return 200, page_products
            except Exception as e:
                print(f"Page {page} error: {e}")
                return 0, []

        # Probe page 0 across direct -> WARP until we get 200
        for px in proxy_candidates:
            _, cookies = build_ajio_session(proxies=px)
            status, p0_items = fetch_page_data(0, cookies, px)
            if status == 200:
                active_cookies = cookies
                active_proxy = px
                p0_products = p0_items
                if px:
                    print("✅ AJIO using WARP proxy fallback")
                break

        if p0_products or active_cookies is not None:
            products.extend(p0_products)
            if p0_products:
                with ThreadPoolExecutor(max_workers=3) as ex:
                    futures = [ex.submit(fetch_page_data, p, active_cookies, active_proxy) for p in range(1, 12)]
                    for f in as_completed(futures):
                        _, res = f.result()
                        products.extend(res)

        print(f"✅ AJIO total: {len(products)}")
        return products
    
    def _parse_ajio_product(self, product: Dict) -> Optional[Dict]:
        """Parse AJIO product data"""
        try:
            title = product.get('name', '')
            description = product.get('description', '')
            
            # Skip non-gold products
            # if 'gold' not in title.lower() and 'gold' not in description.lower():
            #     print('Skipping non-gold product    :', title)
            #     return None

            if 'silver' in title.lower():
                # print('Skipping silver product    :', title)
                return None
            
            # Skip out of stock items
            fnl = product.get('fnlColorVariantData', {})
            if product.get('inStock') is False or fnl.get('outOfStock') is True or product.get('stockStatus') == 'OUT_OF_STOCK':
                return None
            
            # Extract purity and weight
            purity, weight = self.extract_purity_and_weight(title)
            
            if not purity or not weight:
                # print(product)
                print('AJIO>Skipping invalid purity/weight product :', title)
                return None
            
            # Skip very small items
            if weight < 0.3:
                print('Skipping <0.3 product    :', title)
                return None
            
            # Determine product type
            product_type = self.determine_product_type(title, description)
            is_jewellery = (product_type == 'jewellery')
            
            # Extract price
            price_data = product.get('price', {})
            selling_price2 = price_data.get('value', 0)

            price_data = product.get('offerPrice', {})
            selling_price = price_data.get('value', 0)
            selling_price = selling_price if selling_price > 0 else selling_price2
            
            # Skip if price is too low
            if selling_price < 1000:
                print('Skipping <1000 price product    :', title)
                return None
            
            # Calculate expected price
            expected_price_info = self.price_calculator.calculate_expected_price(
                weight, purity, is_jewellery
            )
            # print(weight, purity, is_jewellery)
            # print(expected_price_info);
            expected_price = expected_price_info['total_expected']
            
            # Calculate discount
            discount_percent = self.price_calculator.calculate_discount_percentage(
                selling_price, expected_price
            )
            
            # Calculate price per gram
            price_per_gram = selling_price / weight
            # print({
            #     'source': 'AJIO',
            #     'title': title,
            #     'description': description[:200] if description else '',
            #     'weight_grams': weight,
            #     'purity': purity,
            #     'product_type': product_type,
            #     'is_jewellery': is_jewellery,
            #     'selling_price': selling_price,
            #     'expected_price': round(expected_price, 2),
            #     'discount_percent': discount_percent,
            #     'price_per_gram': round(price_per_gram, 2),
            #     'url': f"https://www.ajio.com{product.get('url', '')}",
            #     'image_url': product.get('images', [{}])[0].get('url', '') if product.get('images') else '',
            #     'brand': product.get('fnlColorVariantData', {}).get('brandName', 'Unknown'),
            #     'spot_price': expected_price_info['spot_price_per_gram'],
            #     'making_charges_percent': expected_price_info['making_charges_percent'],
            #     'gst_percent': expected_price_info['gst_percent'],
            #     'timestamp': datetime.now().isoformat()
            # })
            return {
                'source': 'AJIO',
                'title': title,
                'description': description[:200] if description else '',
                'weight_grams': weight,
                'purity': purity,
                'product_type': product_type,
                'is_jewellery': is_jewellery,
                'selling_price': selling_price,
                'expected_price': round(expected_price, 2),
                'discount_percent': discount_percent,
                'price_per_gram': round(price_per_gram, 2),
                'url': f"https://www.ajio.com{product.get('url', '')}",
                'image_url': product.get('images', [{}])[0].get('url', '') if product.get('images') else '',
                'brand': product.get('fnlColorVariantData', {}).get('brandName', 'Unknown'),
                'spot_price': expected_price_info['spot_price_per_gram'],
                'making_charges_percent': expected_price_info['making_charges_percent'],
                'gst_percent': expected_price_info['gst_percent'],
                'timestamp': datetime.now().isoformat()
            }
            
        except Exception as e:
            print(f"Error parsing AJIO product: {e}")
            return None
    
    def scrape_myntra(self) -> List[Dict]:
        print("🔄 Scraping Myntra (Browser-level TLS)...")
        products = []
        seen_ids = set()

        browser_headers = {
            'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
            'accept-language': 'en-US,en;q=0.9',
            'referer': 'https://www.myntra.com/',
            'sec-ch-ua': '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
            'sec-ch-ua-mobile': '?0',
            'sec-ch-ua-platform': '"macOS"',
            'sec-fetch-dest': 'document',
            'sec-fetch-mode': 'navigate',
            'sec-fetch-site': 'same-origin',
            'sec-fetch-user': '?1',
            'upgrade-insecure-requests': '1',
            'user-agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
        }

        def extract_products_from_myntra_html(html_text: str) -> Tuple[List[Dict], int]:
            start_tag = 'window.__myx = '
            idx = html_text.find(start_tag)
            if idx == -1:
                return [], 0
            content = html_text[idx + len(start_tag):]
            end_idx = content.find('</script>')
            if end_idx == -1:
                return [], 0
            try:
                data = json.loads(content[:end_idx].rstrip().rstrip(';'))
                search_res = data.get('searchData', {}).get('results', {})
                return search_res.get('products', []), search_res.get('totalCount', 0)
            except Exception as e:
                print(f"Myntra JSON decode error: {e}")
                return [], 0

        # Build ordered list of proxy candidates: configured MYNTRA_PROXY first,
        # otherwise direct connection followed by local WARP SOCKS5 proxy if listening.
        proxy_candidates: List[Optional[str]] = []
        configured_proxy = (MYNTRA_PROXY or os.getenv("MYNTRA_PROXY", "")).strip()
        if configured_proxy:
            proxy_candidates.append(configured_proxy)
        proxy_candidates.append(None)
        if configured_proxy != "socks5h://127.0.0.1:40000":
            try:
                with socket.create_connection(("127.0.0.1", 40000), timeout=0.3):
                    proxy_candidates.append("socks5h://127.0.0.1:40000")
            except OSError:
                pass

        # Fetch page 1 across proxy candidates until products are found
        raw_products = []
        total_count = 0
        active_proxies: Optional[Dict[str, str]] = None
        for proxy_url in proxy_candidates:
            proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
            try:
                from curl_cffi import requests as cffi_requests
                session = cffi_requests.Session(impersonate='chrome120', proxies=proxies)
                r1 = session.get('https://www.myntra.com/gold-coin?p=1', headers=browser_headers, timeout=15)
                if r1.status_code == 200:
                    p1_items, total_count = extract_products_from_myntra_html(r1.text)
                    if p1_items:
                        raw_products.extend(p1_items)
                        active_proxies = proxies
                        if proxy_url:
                            print(f"✅ Myntra using proxy: {proxy_url}")
                        break
                    else:
                        print(f"Myntra page 1 returned 0 products (len={len(r1.text)}, proxy={proxy_url or 'direct'})")
                else:
                    print(f"Myntra page 1 status: {r1.status_code} (proxy={proxy_url or 'direct'})")
            except Exception as e:
                print(f"Myntra cffi page 1 error (proxy={proxy_url or 'direct'}): {e}")

        # Fetch remaining pages concurrently using the working proxy (if any)
        if total_count > 0 and len(raw_products) > 0:
            total_pages = min(12, math.ceil(total_count / 40))
            def fetch_myntra_page(page_num: int):
                try:
                    from curl_cffi import requests as cffi_requests
                    s = cffi_requests.Session(impersonate='chrome120', proxies=active_proxies)
                    r = s.get(f'https://www.myntra.com/gold-coin?p={page_num}', headers=browser_headers, timeout=15)
                    if r.status_code == 200:
                        items, _ = extract_products_from_myntra_html(r.text)
                        return items
                except Exception as ex:
                    print(f"Myntra page {page_num} error: {ex}")
                return []

            if total_pages > 1:
                with ThreadPoolExecutor(max_workers=5) as ex:
                    futures = [ex.submit(fetch_myntra_page, p) for p in range(2, total_pages + 1)]
                    for f in as_completed(futures):
                        raw_products.extend(f.result())

        # Fallback to Playwright if curl_cffi returned nothing
        if not raw_products:
            print("⚠️ Attempting Playwright fallback for Myntra...")
            try:
                from playwright.sync_api import sync_playwright
                with sync_playwright() as p:
                    browser = p.chromium.launch(
                        headless=True,
                        args=['--disable-blink-features=AutomationControlled', '--no-sandbox']
                    )
                    context = browser.new_context(
                        user_agent='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
                    )
                    page = context.new_page()
                    page.goto('https://www.myntra.com/gold-coin', wait_until='domcontentloaded', timeout=20000)
                    html_content = page.content()
                    pw_items, _ = extract_products_from_myntra_html(html_content)
                    raw_products.extend(pw_items)
                    browser.close()
            except Exception as pw_err:
                print(f"Playwright Myntra fallback error: {pw_err}")

        # Parse and deduplicate
        for p in raw_products:
            pid = p.get('productId') or p.get('landingPageUrl')
            if pid and pid in seen_ids:
                continue
            if pid:
                seen_ids.add(pid)
            parsed = self._parse_myntra_product(p)
            if parsed:
                products.append(parsed)

        print(f"✅ Myntra total: {len(products)} products parsed from {len(raw_products)} raw items")
        return products
    
    def _extract_myntra_price(self, price_data: Any) -> Tuple[float, float]:
        """
        Extract prices from Myntra product data
        Returns: (selling_price, original_price)
        """
        try:
            if isinstance(price_data, dict):
                selling_price = price_data.get('discountedPrice') or price_data.get('sellingPrice') or price_data.get('price', 0)
                original_price = price_data.get('mrp', selling_price)
                return float(selling_price or 0), float(original_price or 0)
            elif isinstance(price_data, (int, float)):
                return float(price_data), float(price_data)
            elif isinstance(price_data, str):
                try:
                    price = float(price_data)
                    return price, price
                except:
                    return 0, 0
            else:
                return 0, 0
        except Exception as e:
            print(f"Error extracting Myntra price: {e}")
            return 0, 0
    
    def _parse_myntra_product(self, product: Dict) -> Optional[Dict]:
        """Parse Myntra product data with improved price and brand handling"""
        try:
            title = product.get('productName', '') or product.get('product', '')
            if not title:
                return None
            
            if 'silver' in title.lower():
                return None
            
            # Skip out of stock items
            if product.get('outOfStock') is True or product.get('inStock') is False or product.get('inventory', 1) <= 0:
                return None
            
            # Extract purity and weight
            purity, weight = self.extract_purity_and_weight(title)
            if not purity or not weight or weight < 0.3:
                return None
            
            # Determine product type from title
            product_type = self.determine_product_type(title)
            is_jewellery = (product_type == 'jewellery')
            
            # Extract price
            selling_price = float(product.get('price', 0) or 0)
            original_price = float(product.get('mrp', 0) or selling_price)
            if selling_price < 1000:
                price_data = product.get('price')
                selling_price, original_price = self._extract_myntra_price(price_data)
            
            if selling_price < 1000:
                return None
            
            # Calculate expected price
            expected_price_info = self.price_calculator.calculate_expected_price(
                weight, purity, is_jewellery
            )
            expected_price = expected_price_info['total_expected']
            discount_percent = self.price_calculator.calculate_discount_percentage(
                selling_price, expected_price
            )
            price_per_gram = selling_price / weight
            
            # URL and image
            landing_url = product.get('landingPageUrl', '')
            if landing_url and not landing_url.startswith('http'):
                landing_url = f"https://www.myntra.com/{landing_url.lstrip('/')}"
            elif not landing_url and product.get('productId'):
                landing_url = f"https://www.myntra.com/{product.get('productId')}"
            
            img_url = product.get('searchImage', '')
            if not img_url and product.get('images'):
                img_url = product.get('images', [{}])[0].get('src', '')
            
            # Brand
            brand = product.get('brand') or product.get('brandName') or 'Unknown'
            
            return {
                'source': 'Myntra',
                'title': title,
                'weight_grams': weight,
                'purity': purity,
                'product_type': product_type,
                'is_jewellery': is_jewellery,
                'selling_price': selling_price,
                'original_price': original_price,
                'expected_price': round(expected_price, 2),
                'discount_percent': discount_percent,
                'price_per_gram': round(price_per_gram, 2),
                'url': landing_url,
                'image_url': img_url,
                'brand': brand,
                'spot_price': expected_price_info['spot_price_per_gram'],
                'making_charges_percent': expected_price_info['making_charges_percent'],
                'gst_percent': expected_price_info['gst_percent'],
                'timestamp': datetime.now().isoformat()
            }
            
        except Exception as e:
            print(f"Error parsing Myntra product '{product.get('productName', 'Unknown')}': {e}")
            return None

    def scrape_candere(self) -> List[Dict]:
        print("🔄 Scraping Candere / Kalyan Jewellers...")
        products = []
        headers = {
            'Accept': 'application/json, text/javascript, */*; q=0.01',
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'X-Requested-With': 'XMLHttpRequest',
            'referer': 'https://www.candere.com/tsearch/?q=Gold+Coin'
        }

        def fetch_page(page: int):
            url = f'https://www.candere.com/tsearch/?q=Gold+Coin&p={page}&is_scroll=1'
            try:
                r = requests.get(url, headers=headers, timeout=15)
                if r.status_code != 200:
                    return []
                html = r.json().get('categoryProducts', '')
                if not html:
                    return []

                blocks = html.split('class="item product product-item"')
                if len(blocks) <= 1:
                    blocks = html.split('class=\\"item product product-item\\"')

                page_products = []
                for b in blocks[1:]:
                    opts_match = re.search(r"data-options='([^']+)'", b)
                    if not opts_match:
                        opts_match = re.search(r'data-options="([^"]+)"', b)
                    if not opts_match:
                        continue

                    try:
                        data = json.loads(opts_match.group(1).replace('&quot;', '"'))
                    except Exception:
                        continue

                    title = data.get('name', '')
                    if not title or not is_real_gold_product(title):
                        continue

                    if 'silver' in title.lower():
                        continue

                    # Skip out of stock
                    if 'out of stock' in b.lower() or 'out-of-stock' in b.lower() or data.get('is_in_stock') == 0 or data.get('is_salable') is False:
                        continue

                    purity, weight = self.extract_purity_and_weight(title)
                    if not purity or not weight or weight < 0.3:
                        continue

                    selling_price = float(data.get('price', 0) or 0)
                    if selling_price < 1000:
                        continue

                    product_type = self.determine_product_type(title)
                    is_jewellery = (product_type == 'jewellery')

                    expected_price_info = self.price_calculator.calculate_expected_price(weight, purity, is_jewellery)
                    expected_price = expected_price_info['total_expected']
                    discount_percent = self.price_calculator.calculate_discount_percentage(selling_price, expected_price)
                    price_per_gram = selling_price / weight

                    img_match = re.search(r'data-src=\"([^\"]+)\"', b)
                    if not img_match:
                        img_match = re.search(r'src=\"([^\"]+)\"', b)
                    img_url = img_match.group(1) if img_match else ''
                    if img_url:
                        img_url = img_url.replace('&amp;', '&')

                    landing_url = data.get('url', '')

                    page_products.append({
                        'source': 'Candere',
                        'title': title,
                        'weight_grams': weight,
                        'purity': purity,
                        'product_type': product_type,
                        'is_jewellery': is_jewellery,
                        'selling_price': selling_price,
                        'original_price': selling_price,
                        'expected_price': round(expected_price, 2),
                        'discount_percent': discount_percent,
                        'price_per_gram': round(price_per_gram, 2),
                        'url': landing_url,
                        'image_url': img_url,
                        'brand': data.get('brand', 'Kalyan/Candere'),
                        'spot_price': expected_price_info['spot_price_per_gram'],
                        'making_charges_percent': expected_price_info['making_charges_percent'],
                        'gst_percent': expected_price_info['gst_percent'],
                        'timestamp': datetime.now().isoformat()
                    })

                return page_products
            except Exception as e:
                print(f"Candere Page {page} error: {e}")
                return []

        with ThreadPoolExecutor(max_workers=5) as ex:
            futures = [ex.submit(fetch_page, p) for p in range(1, 10)]
            for f in as_completed(futures):
                products.extend(f.result())

        print(f"✅ Candere total: {len(products)}")
        return products

    def scrape_bhima(self) -> List[Dict]:
        print("🔄 Scraping Bhima Gold...")
        session = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=40, pool_maxsize=40)
        session.mount('https://', adapter)

        headers = {
            'Accept': 'application/json, text/plain, */*',
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
        }
        search_terms = ['gold+coin', 'gold+bar', '24k', '22k', 'coin', 'bar']
        unique_map = {}

        def parse_weight_val(val) -> Optional[float]:
            if not val:
                return None
            m = re.search(r'(\d+\.?\d*)', str(val))
            if m:
                w = float(m.group(1))
                if 0.3 <= w <= 5000:
                    return w
            return None

        def process_product(p: Dict) -> List[Dict]:
            title = p.get('title', '').strip()
            if not title or not is_real_gold_product(title) or 'silver' in title.lower():
                return []

            title_purity, title_weight = self.extract_purity_and_weight(title)

            slug = re.sub(r'\s+', '', p.get('slug', '') or '')
            landing_url = f"https://www.bhimagold.com/products/{slug}" if slug else "https://www.bhimagold.com"

            pdp_variants = {}
            pdp_variants_list = []
            datass = {}
            if slug:
                try:
                    r_pdp = session.get(landing_url, headers=headers, timeout=6)
                    if r_pdp.status_code == 200:
                        m_next = re.search(r'<script id=\"__NEXT_DATA__\"[^>]*>(.*?)</script>', r_pdp.text)
                        if m_next:
                            pdp_json = json.loads(m_next.group(1))
                            datass = pdp_json.get('props', {}).get('pageProps', {}).get('datass', {})
                            pdp_variants_list = datass.get('variantItems', [])
                            for v in pdp_variants_list:
                                sku = str(v.get('extSKUId') or (v.get('_eattrs', {}).get('sku') if isinstance(v.get('_eattrs'), dict) else '') or '').strip()
                                if sku:
                                    pdp_variants[sku] = v
                except Exception:
                    pass

            v_list = p.get('variantItems', [])
            if not v_list and pdp_variants_list:
                v_list = pdp_variants_list
            if not v_list:
                v_list = [{}]

            has_multiple_variants = len(v_list) > 1
            results = []

            for v_prod in v_list:
                sku = str(v_prod.get('extSKUId') or (v_prod.get('_eattrs', {}).get('sku') if isinstance(v_prod.get('_eattrs'), dict) else '') or '').strip()
                v_pdp = pdp_variants.get(sku) if sku else (pdp_variants_list[0] if len(pdp_variants_list) == 1 else {})
                if not v_pdp and pdp_variants_list:
                    v_pdp = pdp_variants_list[0]

                weight = None

                # PRIORITY 1: Current variant from PDP (__NEXT_DATA__)
                if v_pdp:
                    eattrs = v_pdp.get('_eattrs', {}) if isinstance(v_pdp, dict) else {}
                    # Exact metal weight of this current variant
                    weight = parse_weight_val(eattrs.get('metal_weight')) or parse_weight_val(v_pdp.get('metal_weight'))
                    # Exact gold_data weight of this current variant
                    if not weight and eattrs.get('gold_data'):
                        gd = eattrs.get('gold_data')
                        if isinstance(gd, list) and gd and isinstance(gd[0], dict) and gd[0].get('weight'):
                            try:
                                w_gd = float(gd[0]['weight'])
                                if 0.3 <= w_gd <= 5000:
                                    weight = w_gd
                            except Exception:
                                pass
                    # Variant weight / gross weight of this current variant
                    if not weight:
                        for k in ['weight', 'gross_weight', 'Weight(gram)', 'GrossWeight', 'NetWeight']:
                            weight = parse_weight_val(eattrs.get(k)) or parse_weight_val(v_pdp.get(k))
                            if weight:
                                break

                # PRIORITY 2: Current variant from API product list
                if not weight and v_prod:
                    eattrs = v_prod.get('_eattrs', {}) if isinstance(v_prod, dict) else {}
                    for k in ['metal_weight', 'weight', 'gross_weight', 'Weight(gram)']:
                        weight = parse_weight_val(eattrs.get(k)) or parse_weight_val(v_prod.get(k))
                        if weight:
                            break

                # PRIORITY 3: Product-level / datass-level weight
                if not weight:
                    for k in ['metal_weight', 'gross_weight', 'grossWeight', 'gross_wt', 'grossWt', 'weight', 'GrossWeight', 'NetWeight']:
                        weight = parse_weight_val(p.get(k)) or parse_weight_val(datass.get(k)) or parse_weight_val(datass.get('_eattrs', {}).get(k) if isinstance(datass.get('_eattrs'), dict) else None)
                        if weight:
                            break

                # PRIORITY 4: Title weight
                if not weight and title_weight and title_weight >= 0.3:
                    weight = title_weight

                # Selling price for current variant
                selling_price = 0.0
                if v_pdp:
                    eattrs = v_pdp.get('_eattrs', {}) if isinstance(v_pdp, dict) else {}
                    sp = eattrs.get('special_price')
                    if sp:
                        try:
                            selling_price = float(str(sp).replace(',', ''))
                        except Exception:
                            pass
                    if selling_price <= 0 and v_pdp.get('priceDiscounted'):
                        selling_price = float(v_pdp.get('priceDiscounted')) / 100.0

                if selling_price <= 0 and v_prod:
                    # The product-list API reports special_price in PAISE (it equals priceDiscounted).
                    # Reading it as rupees inflated price and estimated weight 100x (DATA-2).
                    eattrs = v_prod.get('_eattrs', {}) if isinstance(v_prod, dict) else {}
                    sp = eattrs.get('special_price')
                    if sp:
                        try:
                            selling_price = float(str(sp).replace(',', '')) / 100.0
                        except Exception:
                            pass
                    if selling_price <= 0 and v_prod.get('priceDiscounted'):
                        selling_price = float(v_prod.get('priceDiscounted')) / 100.0

                if selling_price <= 0:
                    raw_price = float(p.get('converted_special_price', 0) or 0)
                    selling_price = raw_price / 100.0 if raw_price > 100000 else raw_price

                if selling_price < 1000:
                    continue

                # Purity detection
                purity = title_purity
                if v_pdp and isinstance(v_pdp, dict) and v_pdp.get('_eattrs', {}).get('purity'):
                    pur_str = str(v_pdp['_eattrs']['purity']).upper()
                    if '24' in pur_str or '999' in pur_str:
                        purity = '24K'
                    elif '22' in pur_str or '916' in pur_str:
                        purity = '22K'
                    elif '18' in pur_str or '750' in pur_str:
                        purity = '18K'
                    elif '14' in pur_str or '585' in pur_str:
                        purity = '14K'
                if not purity:
                    purity = '22K'

                product_type = self.determine_product_type(title)
                is_jewellery = (product_type == 'jewellery')

                # No weight → skip. Estimating weight from the price made every such item show a
                # fabricated ~0% premium, so it is no longer done.
                if not weight or weight < 0.3:
                    continue

                expected_price_info = self.price_calculator.calculate_expected_price(weight, purity, is_jewellery)
                expected_price = expected_price_info['total_expected']
                discount_percent = self.price_calculator.calculate_discount_percentage(selling_price, expected_price)
                price_per_gram = selling_price / weight

                variant_title = title
                if has_multiple_variants and weight and f"{weight}g" not in title.lower() and f"{weight} g" not in title.lower():
                    variant_title = f"{title} ({weight}g)"

                item_url = f"{landing_url}?sku={sku}" if (has_multiple_variants and sku) else landing_url
                img_url = v_prod.get('image') or p.get('image') or ''

                results.append({
                    'source': 'Bhima Gold',
                    'title': variant_title,
                    'weight_grams': weight,
                    'purity': purity,
                    'product_type': product_type,
                    'is_jewellery': is_jewellery,
                    'selling_price': selling_price,
                    'original_price': selling_price,
                    'expected_price': round(expected_price, 2),
                    'discount_percent': discount_percent,
                    'price_per_gram': round(price_per_gram, 2),
                    'url': item_url,
                    'image_url': img_url,
                    'brand': 'Bhima Gold',
                    'spot_price': expected_price_info['spot_price_per_gram'],
                    'making_charges_percent': expected_price_info['making_charges_percent'],
                    'gst_percent': expected_price_info['gst_percent'],
                    'timestamp': datetime.now().isoformat()
                })

            return results

        def fetch_term(term: str):
            term_products = []
            page = 1
            while True:
                url = f'https://prod-apis.bhimagold.com/api/app/product/products?stateStock=INSTOCK&sortBy=&searchTerm[]={term}&pageNumber={page}&country=en-IN'
                try:
                    r = session.get(url, headers=headers, timeout=8)
                    if r.status_code != 200:
                        break
                    data = r.json().get('data', {})
                    pl = data.get('productList', [])
                    if not pl:
                        break

                    for p in pl:
                        items = process_product(p)
                        term_products.extend(items)
                    page += 1
                except Exception as e:
                    print(f"Bhima Gold error term {term} page {page}: {e}")
                    break
            return term_products

        def fetch_slug_page(page: int):
            slug_products = []
            url = f'https://prod-apis.bhimagold.com/api/app/product/products?stateStock=INSTOCK&metal=Gold&country=En-in&urlSlug=gold&pageNumber={page}'
            try:
                r = session.get(url, headers=headers, timeout=8)
                if r.status_code != 200:
                    return []
                data = r.json().get('data', {})
                pl = data.get('productList', [])
                for p in pl:
                    items = process_product(p)
                    slug_products.extend(items)
            except Exception:
                pass
            return slug_products

        # Dynamically determine total pages for urlSlug=gold category
        total_pages = 165
        try:
            r1 = session.get('https://prod-apis.bhimagold.com/api/app/product/products?stateStock=INSTOCK&metal=Gold&country=En-in&urlSlug=gold&pageNumber=1', headers=headers, timeout=8)
            if r1.status_code == 200:
                count = r1.json().get('data', {}).get('count', 0)
                if count > 0:
                    total_pages = (count + 17) // 18
        except Exception as e:
            print(f"Bhima Gold error fetching page count: {e}")

        with ThreadPoolExecutor(max_workers=25) as ex:
            futures = [ex.submit(fetch_term, term) for term in search_terms]
            futures.extend([ex.submit(fetch_slug_page, p) for p in range(1, total_pages + 1)])
            for f in as_completed(futures):
                for item in f.result():
                    key = (item['title'], item['url'])
                    if key not in unique_map:
                        unique_map[key] = item

        products = list(unique_map.values())
        print(f"✅ Bhima Gold total: {len(products)}")
        return products

    def scrape_tanishq(self) -> List[Dict]:
        print("🔄 Scraping Tanishq (Titan)...")
        products = []
        seen_urls = set()
        url = "https://www.tanishq.co.in/on/demandware.store/Sites-Tanishq-Site/en_IN/Search-UpdateGrid?cgid=tq-gold-coins&start=0&sz=100"

        attempts: List[Tuple[str, Optional[Dict[str, str]]]] = [("chrome136", None), ("chrome120", None)]
        try:
            with socket.create_connection(("127.0.0.1", 40000), timeout=0.3):
                warp = {"http": "socks5h://127.0.0.1:40000", "https": "socks5h://127.0.0.1:40000"}
                attempts.extend([("chrome136", warp), ("safari18_0", warp)])
        except OSError:
            pass

        html = ""
        try:
            from curl_cffi import requests as c_requests
            for imp, proxies in attempts:
                try:
                    session = c_requests.Session(impersonate=imp, proxies=proxies)
                    r = session.get(url, timeout=12)
                    if r.status_code == 200 and r.text and "Just a moment" not in r.text:
                        html = r.text
                        break
                except Exception:
                    continue
        except Exception:
            r = requests.Session().get(url, timeout=12)
            if r.status_code == 200 and r.text:
                html = r.text

        try:
            if html:
                tiles = html.split('data-productpositioninplp=')
                if len(tiles) <= 1:
                    tiles = html.split('class="col-6 col-sm-4')
                if len(tiles) <= 1:
                    tiles = html.split('class="product-tile"')

                for tile in tiles[1:]:
                    if 'out of stock' in tile.lower() or 'plp-notify-me-text' in tile.lower() or 'data-availabilitystatus="out of stock"' in tile.lower():
                        continue
                    m1 = re.search(r'class=\"link[^\"]*\"[^\>]*title=\"([^\"]+)\"', tile)
                    m2 = re.search(r'class=\"pdp-link[^\"]*\"[^\>]*>\s*<a[^\>]*>([^<]+)</a>', tile)
                    m3 = re.search(r'title=\"([^\"]+)\"', tile)
                    raw_title = ''
                    if m1 and m1.group(1):
                        raw_title = m1.group(1).strip()
                    elif m2 and m2.group(1):
                        raw_title = m2.group(1).strip()
                    elif m3 and m3.group(1):
                        raw_title = m3.group(1).strip()

                    title = re.sub(r'<[^>]+>', '', raw_title).strip()
                    title = ' '.join(title.split())
                    if not title or 'silver' in title.lower() or not is_real_gold_product(title):
                        continue

                    p_match = re.search(r'&quot;price&quot;:\s*([\d.]+)', tile) or re.search(r'\"price\":\s*([\d.]+)', tile) or re.search(r'class=\"sales[^\"]*\"[^\>]*>[^₹]*₹?\s*([\d,]+(?:\.\d+)?)', tile) or re.search(r'₹\s*([\d,]+(?:\.\d+)?)', tile)
                    if not p_match:
                        continue
                    selling_price = float(p_match.group(1).replace(',', ''))
                    if selling_price < 1000:
                        continue

                    purity, weight = self.extract_purity_and_weight(title)
                    if not purity or not weight or weight < 0.3:
                        continue

                    product_type = self.determine_product_type(title)
                    is_jewellery = (product_type == 'jewellery')

                    expected_price_info = self.price_calculator.calculate_expected_price(weight, purity, is_jewellery)
                    expected_price = expected_price_info['total_expected']
                    discount_percent = self.price_calculator.calculate_discount_percentage(selling_price, expected_price)

                    u_match = re.search(r'href=\"([^\"]+)\"', tile)
                    landing_url = u_match.group(1) if u_match else 'https://www.tanishq.co.in/shop/gold-coin'
                    if not landing_url.startswith('http'):
                        landing_url = f"https://www.tanishq.co.in{landing_url}"
                    key = (title, landing_url)
                    if key in seen_urls:
                        continue
                    seen_urls.add(key)

                    i_match = re.search(r'src=\"([^\"]+)\"', tile) or re.search(r'data-src=\"([^\"]+)\"', tile)
                    img_url = i_match.group(1) if i_match else ''
                    if img_url.startswith('//'):
                        img_url = 'https:' + img_url

                    products.append({
                        'source': 'Tanishq',
                        'title': title,
                        'weight_grams': weight,
                        'purity': purity,
                        'product_type': product_type,
                        'is_jewellery': is_jewellery,
                        'selling_price': selling_price,
                        'original_price': selling_price,
                        'expected_price': round(expected_price, 2),
                        'discount_percent': discount_percent,
                        'price_per_gram': round(selling_price / weight, 2),
                        'url': landing_url,
                        'image_url': img_url,
                        'brand': 'Tanishq',
                        'spot_price': expected_price_info['spot_price_per_gram'],
                        'making_charges_percent': expected_price_info['making_charges_percent'],
                        'gst_percent': expected_price_info['gst_percent'],
                        'timestamp': datetime.now().isoformat()
                    })
        except Exception as e:
            print(f"Tanishq scraping error: {e}")

        print(f"✅ Tanishq total: {len(products)}")
        return products

    def scrape_mmtc(self) -> List[Dict]:
        print("🔄 Scraping MMTC-PAMP...")
        products = []
        headers = {
            'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'accept-language': 'en-GB,en-US;q=0.9,en;q=0.8',
            'user-agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36'
        }
        seen_urls = set()
        try:
            try:
                from curl_cffi import requests as c_requests
                session = c_requests.Session(impersonate='chrome136')
                r = session.get('https://www.mmtcpamp.com/shop/gold', headers=headers, timeout=12)
            except Exception:
                session = requests.Session()
                r = session.get('https://www.mmtcpamp.com/shop/gold', headers=headers, timeout=12)
            if r.status_code == 200:
                m = re.search(r'<script id=\"__NEXT_DATA__\"[^>]*>(.*?)</script>', r.text)
                if m:
                    data = json.loads(m.group(1))
                    raw_prods = data.get('props', {}).get('pageProps', {}).get('shopGoldProducts', [])
                    for p in raw_prods:
                        base_name = p.get('name', '')
                        for sku in p.get('skus', []):
                            try:
                                weight_val = float(sku.get('weight', 0))
                                if weight_val < 0.3:
                                    continue

                                # Skip out of stock
                                if sku.get('inStock') is False or sku.get('stockStatus') == 'OUT_OF_STOCK' or sku.get('availableQty', 1) <= 0:
                                    continue
                                selling_price = float(sku.get('postTaxAmount', 0))
                                if selling_price < 1000:
                                    continue
                                original_price = float(sku.get('mrpAmount', selling_price))

                                purity_raw = sku.get('purity', '999.9')
                                purity = '24K' if '999' in str(purity_raw) else '22K'

                                prod_name = sku.get('productName') or f"{base_name} {weight_val}g"
                                slug = sku.get('slug', '')
                                url = f"https://www.mmtcpamp.com/shop/gold/{slug}" if slug else 'https://www.mmtcpamp.com/shop/gold'

                                if url in seen_urls:
                                    continue
                                seen_urls.add(url)

                                images = sku.get('images', [])
                                img_url = images[0].get('src', '') if images else ''

                                p_type = 'coin' if 'coin' in prod_name.lower() else ('bar' if 'bar' in prod_name.lower() else 'jewellery')
                                expected_info = self.price_calculator.calculate_expected_price(weight_val, purity, False)
                                exp_price = expected_info['total_expected']
                                disc = self.price_calculator.calculate_discount_percentage(selling_price, exp_price)

                                products.append({
                                    'source': 'MMTC-PAMP',
                                    'title': prod_name,
                                    'weight_grams': weight_val,
                                    'purity': purity,
                                    'product_type': p_type,
                                    'is_jewellery': False,
                                    'selling_price': selling_price,
                                    'original_price': original_price,
                                    'expected_price': round(exp_price, 2),
                                    'discount_percent': disc,
                                    'price_per_gram': round(selling_price / weight_val, 2),
                                    'url': url,
                                    'image_url': img_url,
                                    'brand': 'MMTC-PAMP',
                                    'spot_price': expected_info['spot_price_per_gram'],
                                    'making_charges_percent': expected_info['making_charges_percent'],
                                    'gst_percent': expected_info['gst_percent'],
                                    'timestamp': datetime.now().isoformat()
                                })
                            except Exception:
                                pass
        except Exception as e:
            print(f"MMTC-PAMP scraping error: {e}")

        print(f"✅ MMTC-PAMP total: {len(products)}")
        return products

    def scrape_josalukkas(self) -> List[Dict]:
        print("🔄 Scraping Jos Alukkas...")
        headers = {
            'accept': 'application/json',
            'content-type': 'application/json',
            'origin': 'https://www.josalukkasonline.com',
            'referer': 'https://www.josalukkasonline.com/',
            'user-agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36'
        }
        url = 'https://backend.josalukkasonline.com/api/Master/GetAllProductByFilters/'

        products = []
        seen_urls = set()
        page_index = 1

        while True:
            payload = {
                'CategoryName': 'Gold',
                'SubCategoryName': ['Gold Coin'],
                'PageIndex': page_index,
                'PageSize': 24
            }
            try:
                r = requests.post(url, json=payload, headers=headers, timeout=12)
                if r.status_code != 200:
                    break
                data = r.json()
                items = data.get('Data', []) if isinstance(data, dict) else []
                if not items:
                    break

                new_items_on_page = 0
                for p in items:
                    title = p.get('ProductName', '').strip()
                    if not title or not is_real_gold_product(title):
                        continue
                    # Skip out of stock
                    if p.get('Quantity', 0) <= 0 or p.get('IsOutofStock') is True or p.get('StockStatus') == 'Out of Stock':
                        continue
                    selling_price = float(p.get('SellingPrice', 0))
                    if selling_price < 1000:
                        continue
                    discount = float(p.get('Discount', 0))
                    original_price = selling_price + discount

                    purity, weight = self.extract_purity_and_weight(title)
                    if not purity or not weight or weight < 0.3:
                        continue

                    prod_id = p.get('Id')
                    sku = p.get('Sku', '')
                    price_id = p.get('ProductPriceId', '')
                    cat_name = p.get('CategoryName', 'Gold')
                    sub_cat = p.get('SubCategoryName', 'Gold Coin')
                    if isinstance(sub_cat, list):
                        sub_cat = sub_cat[0] if sub_cat else 'Gold Coin'

                    sub_cat_slug = re.sub(r'[^a-zA-Z0-9]+', '-', sub_cat.lower()).strip('-')
                    title_slug = re.sub(r'[^a-zA-Z0-9]+', '-', title).strip('-')
                    p_param = f"{title_slug}-{sku}" if sku else title_slug
                    cs_param = f"{cat_name}_{urllib.parse.quote(str(sub_cat))}"

                    if prod_id and price_id:
                        prod_url = f"https://www.josalukkasonline.com/{sub_cat_slug}/detail/{prod_id}/?P={p_param}&Prd={prod_id}&Pri={price_id}&CS={cs_param}"
                    elif sku:
                        prod_url = f"https://www.josalukkasonline.com/product/{sku}"
                    else:
                        prod_url = 'https://www.josalukkasonline.com/'

                    if prod_url in seen_urls:
                        continue
                    seen_urls.add(prod_url)
                    new_items_on_page += 1

                    img = p.get('ProductImage', '')
                    img_url = f"https://www.josalukkasmedia.com/Media/large_{img}" if img and not img.startswith('http') else img

                    product_type = self.determine_product_type(title)
                    is_jewellery = (product_type == 'jewellery')
                    expected_info = self.price_calculator.calculate_expected_price(weight, purity, is_jewellery)
                    exp_price = expected_info['total_expected']
                    disc = self.price_calculator.calculate_discount_percentage(selling_price, exp_price)

                    products.append({
                        'source': 'Jos Alukkas',
                        'title': title,
                        'weight_grams': weight,
                        'purity': purity,
                        'product_type': product_type,
                        'is_jewellery': is_jewellery,
                        'selling_price': selling_price,
                        'original_price': original_price,
                        'expected_price': round(exp_price, 2),
                        'discount_percent': disc,
                        'price_per_gram': round(selling_price / weight, 2),
                        'url': prod_url,
                        'image_url': img_url,
                        'brand': 'Jos Alukkas',
                        'spot_price': expected_info['spot_price_per_gram'],
                        'making_charges_percent': expected_info['making_charges_percent'],
                        'gst_percent': expected_info['gst_percent'],
                        'timestamp': datetime.now().isoformat()
                    })

                if new_items_on_page == 0 and page_index > 5:
                    break
                page_index += 1
                if page_index > 30:
                    break
            except Exception as e:
                print(f"Jos Alukkas scraping error page {page_index}: {e}")
                break

        print(f"✅ Jos Alukkas total: {len(products)}")
        return products

    def scrape_joyalukkas(self) -> List[Dict]:
        print("🔄 Scraping Joyalukkas Official...")
        products = []
        seen_urls = set()
        headers = {
            'accept': '*/*',
            'content-type': 'application/json',
            'store': 'default',
            'user-agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36',
            'x-app-version': '0.0.1',
            'x-channel-id': 'WEB',
            'x-device-type': 'Desktop',
            'x-platform': 'WEB'
        }

        query_raw = 'https://www.joyalukkas.in/graphql?query=fragment+AmGiftCardPricesFragment+on+ProductInterface%7B...on+AmGiftCardProduct%7Bam_giftcard_type+...GiftCardPrices+__typename%7D__typename%7Dfragment+GiftCardPrices+on+AmGiftCardProduct%7Bam_allow_open_amount+am_open_amount_min%7Bcurrency+value+__typename%7Dam_open_amount_max%7Bcurrency+value+__typename%7Dam_giftcard_prices%7Bprice_id+attribute_id+value%7Bcurrency+value+default+__typename%7D__typename%7D__typename%7Dquery+GetCategories%28%24id%3AString%21%2C%24pageSize%3AInt%21%2C%24currentPage%3AInt%21%2C%24filters%3AProductAttributeFilterInput%21%2C%24sort%3AProductAttributeSortInput%29%7Bcategories%28filters%3A%7Bcategory_uid%3A%7Bin%3A%5B%24id%5D%7D%7D%29%7Bitems%7Buid+name+path+cms_block_list+meta_description+thumbnail_image+menu_image+image+similar_collection_block+cms_block_position+footer_block_content+cms_block%7Bcontent+identifier+title+__typename%7Dcms_list%7Bcontent+identifier+title+__typename%7D...CategoryFragment+__typename%7D__typename%7Dproducts%28pageSize%3A%24pageSize+currentPage%3A%24currentPage+filter%3A%24filters+sort%3A%24sort%29%7B...ProductsFragment+__typename%7D%7Dfragment+CategoryFragment+on+CategoryTree%7Bid+uid+meta_title+meta_keywords+meta_description+__typename%7Dfragment+ProductsFragment+on+Products%7Bitems%7Bid+uid+name+jas_product_video_url+is_retail_product+on_hover_image+engrave+offer_message+bestseller+new_arrival+ready_to_ship+krishna_leela+special_price+offer_label+occasion_label+secondary_category_label+metal_label+material_label+color_label+...AmGiftCardPricesFragment+price_range%7Bmaximum_price%7Bfinal_price%7Bcurrency+value+__typename%7Dregular_price%7Bcurrency+value+__typename%7Ddiscount%7Bamount_off+percent_off+__typename%7D__typename%7D__typename%7Dsku+small_image%7Burl+__typename%7Dthumbnail%7Burl+__typename%7Dmedia_gallery_entries%7Buid+label+position+disabled+file+types+__typename%7Dstock_status+rating_summary+__typename+url_key+...on+ConfigurableProduct%7Bconfigurable_options%7Battribute_code+attribute_id+uid+label+values%7Bdefault_label+label+store_label+use_default_value+value_index+swatch_data%7B...on+ImageSwatchData%7Bthumbnail+__typename%7Dvalue+__typename%7D__typename%7D__typename%7Dvariants%7Battributes%7Bcode+value_index+__typename%7Dproduct%7Buid+small_image%7Burl+__typename%7Dthumbnail%7Burl+__typename%7Dmedia_gallery_entries%7Buid+label+position+disabled+file+types%7Dprice%7BregularPrice%7Bamount%7Bcurrency+value+__typename%7D__typename%7D__typename%7Dprice_range%7Bmaximum_price%7Bfinal_price%7Bcurrency+value+__typename%7D__typename%7D__typename%7Doffer_label+sku+stock_status+jas_product_video_url+__typename%7D__typename%7D__typename%7D%7Dpage_info%7Btotal_pages+__typename%7Dtotal_count+__typename%7D&operationName=GetCategories&variables=%7B%22currentPage%22%3A'

        for page in range(1, 5):
            url = query_raw + str(page) + '%2C%22id%22%3A%22NTI4%22%2C%22filters%22%3A%7B%22category_uid%22%3A%7B%22eq%22%3A%22NTI4%22%7D%7D%2C%22pageSize%22%3A35%2C%22sort%22%3A%7B%22position%22%3A%22ASC%22%7D%7D'
            try:
                r = requests.get(url, headers=headers, timeout=12)
                if r.status_code != 200:
                    continue
                res_json = r.json() or {}
                data = (res_json.get('data') or {}).get('products') or {}
                items = data.get('items', [])
                if not items:
                    break

                for item in items:
                    title = item.get('name', '').strip()
                    if not title or 'silver' in title.lower() or not is_real_gold_product(title):
                        continue

                    if item.get('stock_status') != 'IN_STOCK':
                        continue

                    final_price = item.get('price_range', {}).get('maximum_price', {}).get('final_price', {}).get('value', 0) or 0
                    selling_price = float(final_price)
                    if selling_price < 1000:
                        continue

                    metal_label = item.get('metal_label', '') or ''
                    sku = item.get('sku', '') or ''
                    url_key = item.get('url_key', '') or ''
                    material_label = item.get('material_label', '') or ''

                    # Purity / Carat mapping for Joyalukkas:
                    # 1. Check metal_label (Joyalukkas API specifies e.g. "22 KT Yellow Gold")
                    purity = self.extract_purity(metal_label)
                    # 2. Check title
                    if not purity:
                        purity = self.extract_purity(title)
                    # 3. Check SKU and URL key
                    if not purity:
                        purity = self.extract_purity(f"{sku} {url_key} {material_label}")
                    # 4. Fallback: If carat is not found, default to 22K (NOT 24K)
                    if not purity:
                        purity = '22K'

                    # Extract weight from title, using identified purity as fallback
                    _, weight = self.extract_purity_and_weight(title, default_purity=purity)

                    if not weight or weight < 0.3:
                        continue

                    product_type = self.determine_product_type(title)
                    is_jewellery = (product_type == 'jewellery')
                    expected_info = self.price_calculator.calculate_expected_price(weight, purity, is_jewellery)
                    expected_price = expected_info['total_expected']
                    if not is_plausible_gold_price(selling_price, expected_price):
                        continue
                    discount_percent = self.price_calculator.calculate_discount_percentage(selling_price, expected_price)

                    url_key = item.get('url_key', '')
                    prod_url = f"https://www.joyalukkas.in/{url_key}.html" if url_key else 'https://www.joyalukkas.in/'
                    if prod_url in seen_urls:
                        continue
                    seen_urls.add(prod_url)

                    img_url = item.get('small_image', {}).get('url', '') or item.get('thumbnail', {}).get('url', '')

                    products.append({
                        'source': 'Joyalukkas',
                        'title': title,
                        'weight_grams': weight,
                        'purity': purity,
                        'product_type': product_type,
                        'is_jewellery': is_jewellery,
                        'selling_price': selling_price,
                        'original_price': selling_price,
                        'expected_price': round(expected_price, 2),
                        'discount_percent': discount_percent,
                        'price_per_gram': round(selling_price / weight, 2),
                        'url': prod_url,
                        'image_url': img_url,
                        'brand': 'Joyalukkas',
                        'spot_price': expected_info['spot_price_per_gram'],
                        'making_charges_percent': expected_info['making_charges_percent'],
                        'gst_percent': expected_info['gst_percent'],
                        'timestamp': datetime.now().isoformat()
                    })
            except Exception as e:
                print(f"Joyalukkas error page {page}: {e}")
                break

        print(f"✅ Joyalukkas total: {len(products)}")
        return products

    def scrape_malabar(self) -> List[Dict]:
        print("🔄 Scraping Malabar Gold & Diamonds...")
        products = []
        seen_skus = set()
        headers = {
            'accept': '*/*',
            'accept-language': 'en-GB,en-US;q=0.9,en;q=0.8',
            'referer': 'https://www.malabargoldanddiamonds.com/in/pan-india/en/product-list.html?malabar_product_type=126',
            'user-agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36'
        }

        query_prefix = 'https://www.malabargoldanddiamonds.com/graphql-magento?query=query%20products(%20%24filter%3A%20ProductAttributeFilterInput%20%24pageSize%3A%20Int%20%24currentPage%3A%20Int%20%24sort%3A%20ProductAttributeSortInput%20%24search%3A%20String%20%24last_applied_filter%3A%20String%20)%20%7B%20products(%20filter%3A%20%24filter%20pageSize%3A%20%24pageSize%20currentPage%3A%20%24currentPage%20sort%3A%20%24sort%20search%3A%20%24search%20last_applied_filter%3A%20%24last_applied_filter%20)%20%7B%20suggestions%20%7B%20search%20%7D%20aggregations%20%7B%20attribute_code%20count%20label%20options%20%7B%20label%20value%20count%20%7D%20%7D%20items%20%7B%20name%20sku%20default_combination%20...%20on%20BundleProduct%20%7B%20items%20%7B%20uid%20options%20%7B%20uid%20product%20%7B%20sku%20price_breakup%20%7B%20barcode%20variant_code%20selected_options%20%7B%20uid%20label%20code%20value_index%20%7D%20%7D%20%7D%20%7D%20%7D%20%7D%20promotions_label%20__typename%20categories%20%7B%20name%20%7D%20malabar_product_type_label%20id%20design_code%20store_values%20%7B%20store_name%20pickup_timing%20delivery_mode%20%7B%20boss%20ropis%20bopis%20express%20%7D%20%7D%20review_count%20rating_summary%20price_breakup%20%7B%20exp_delivery_date%20metal_charges%20total%20max_price%20barcode%20variant_code%20variant_dam_images%20selected_options%20%7B%20uid%20%7D%20%7D%20popular%20bestseller%20is_new_arrival%20%7D%20total_count%20page_info%20%7B%20page_size%20current_page%20total_pages%20%7D%20%7D%20%7D&variables='

        page = 1
        total_pages = 1
        std_weights = [0.5, 1, 1.5, 2, 3, 4, 5, 8, 10, 20, 50, 100]

        while page <= total_pages:
            vars_dict = {
                'pageSize': 18,
                'currentPage': page,
                'filter': {'malabar_product_type': {'in': ['126']}},
                'last_applied_filter': 'malabar_product_type',
                'sort': {'latitude': '28.56', 'longitude': '77.22'}
            }
            v_str = urllib.parse.quote(json.dumps(vars_dict))
            try:
                r = requests.get(query_prefix + v_str, headers=headers, timeout=12)
                if r.status_code != 200:
                    break
                data = r.json().get('data', {}).get('products', {})
                total_pages = data.get('page_info', {}).get('total_pages', 1)
                items = data.get('items', [])
                if not items:
                    break

                for item in items:
                    raw_title = item.get('name', '').strip()
                    if not raw_title or 'silver' in raw_title.lower() or not is_real_gold_product(raw_title):
                        continue

                    sku = item.get('sku', '')
                    if not sku or sku in seen_skus:
                        continue
                    seen_skus.add(sku)

                    price_info = item.get('price_breakup', {}) or {}
                    total_price = price_info.get('total', 0) or 0
                    selling_price = float(total_price)
                    if selling_price < 1000:
                        continue

                    purity, weight = self.extract_purity_and_weight(raw_title)
                    if not purity:
                        if '24k' in raw_title.lower() or '999' in raw_title.lower():
                            purity = '24K'
                        elif '22k' in raw_title.lower() or '916' in raw_title.lower():
                            purity = '22K'
                        else:
                            purity = '24K'

                    if not weight:
                        rate_per_g = 16600.38 if purity == '24K' else 14939.53
                        est_w = selling_price / rate_per_g
                        weight = min(std_weights, key=lambda w: abs(w - est_w))

                    if not weight or weight < 0.3:
                        continue

                    title = f"{raw_title} ({weight}g)" if f"{weight}g" not in raw_title and f"{weight} g" not in raw_title else raw_title

                    product_type = self.determine_product_type(title)
                    is_jewellery = (product_type == 'jewellery')
                    expected_info = self.price_calculator.calculate_expected_price(weight, purity, is_jewellery)
                    expected_price = expected_info['total_expected']
                    if not is_plausible_gold_price(selling_price, expected_price):
                        continue
                    discount_percent = self.price_calculator.calculate_discount_percentage(selling_price, expected_price)

                    dam_images = price_info.get('variant_dam_images', '') or ''
                    img_url = dam_images.split('|')[0] if dam_images else ''

                    prod_url = f"https://www.malabargoldanddiamonds.com/in/pan-india/en/product-list.html?sku={sku}"

                    products.append({
                        'source': 'Malabar Gold',
                        'title': title,
                        'weight_grams': weight,
                        'purity': purity,
                        'product_type': product_type,
                        'is_jewellery': is_jewellery,
                        'selling_price': round(selling_price, 2),
                        'original_price': round(selling_price, 2),
                        'expected_price': round(expected_price, 2),
                        'discount_percent': discount_percent,
                        'price_per_gram': round(selling_price / weight, 2),
                        'url': prod_url,
                        'image_url': img_url,
                        'brand': 'Malabar Gold',
                        'spot_price': expected_info['spot_price_per_gram'],
                        'making_charges_percent': expected_info['making_charges_percent'],
                        'gst_percent': expected_info['gst_percent'],
                        'timestamp': datetime.now().isoformat()
                    })
                page += 1
            except Exception as e:
                print(f"Malabar error page {page}: {e}")
                break

        print(f"✅ Malabar Gold total: {len(products)}")
        return products

    def _parse_flipkart_product(self, val: Dict, source: str, base_domain: str) -> Optional[Dict]:
        """Parse a Flipkart/Shopsy productInfo.value dict into a normalized deal dict."""
        try:
            titles = val.get('titles') or {}
            title = (titles.get('title') or titles.get('newTitle') or '').strip()
            brand = (titles.get('superTitle') or val.get('productBrand') or source).strip()
            if not title or 'silver' in title.lower() or not is_real_gold_product(title):
                return None

            availability = val.get('availability') or {}
            buyability = val.get('buyability') or {}
            if availability.get('intent') == 'OUT_OF_STOCK' or buyability.get('intent') == 'OUT_OF_STOCK':
                return None

            pricing = val.get('pricing') or {}
            selling_price = float((pricing.get('finalPrice') or {}).get('value') or 0)
            original_price = float((pricing.get('mrp') or {}).get('value') or 0)
            for p_item in pricing.get('prices') or []:
                p_type = p_item.get('priceType')
                p_val = float(p_item.get('value') or 0)
                if p_type in ('SPECIAL_PRICE', 'FINAL_PRICE') and p_val > 0:
                    selling_price = p_val
                elif p_type in ('FSP', 'MRP') and p_val > original_price:
                    original_price = p_val
            if selling_price < 1000:
                return None
            if original_price < selling_price:
                original_price = selling_price

            purity, weight = self.extract_purity_and_weight(title)
            if not purity or not weight or weight < 0.3:
                return None

            product_type = self.determine_product_type(title)
            is_jewellery = (product_type == 'jewellery')
            expected_info = self.price_calculator.calculate_expected_price(weight, purity, is_jewellery)
            expected_price = expected_info['total_expected']
            if not is_plausible_gold_price(selling_price, expected_price):
                return None
            discount_percent = self.price_calculator.calculate_discount_percentage(selling_price, expected_price)

            base_url = val.get('baseUrl') or ''
            prod_url = base_url if base_url.startswith('http') else f"{base_domain}{base_url}"
            images = (val.get('media') or {}).get('images') or []
            img_url = ''
            if images and isinstance(images[0], dict):
                img_url = (images[0].get('url') or '').replace('{@width}', '400').replace('{@height}', '400').replace('{@quality}', '80')

            return {
                'source': source,
                'title': title,
                'weight_grams': weight,
                'purity': purity,
                'product_type': product_type,
                'is_jewellery': is_jewellery,
                'selling_price': round(selling_price, 2),
                'original_price': round(original_price, 2),
                'expected_price': round(expected_price, 2),
                'discount_percent': discount_percent,
                'price_per_gram': round(selling_price / weight, 2),
                'url': prod_url,
                'image_url': img_url,
                'brand': brand,
                'spot_price': expected_info['spot_price_per_gram'],
                'making_charges_percent': expected_info['making_charges_percent'],
                'gst_percent': expected_info['gst_percent'],
                'timestamp': datetime.now().isoformat()
            }
        except Exception:
            return None

    def _fetch_flipkart_style_pages(
        self,
        url_template: str,
        extract_slots_fn,
        source: str,
        base_domain: str,
        max_pages: int = 20,
    ) -> List[Dict]:
        """Shared paginated concurrent fetcher for Shopsy and Flipkart."""
        products: List[Dict] = []
        seen_urls = set()
        try:
            from curl_cffi import requests as c_requests
            warp = self._get_warp_proxies()
            proxies_list: List[Optional[Dict[str, str]]] = [None] + ([warp] if warp else [])

            active_proxy: Optional[Dict[str, str]] = None
            p1_slots: List[Dict] = []
            detected_pages = max_pages

            for px in proxies_list:
                try:
                    r = c_requests.Session(impersonate='chrome136', proxies=px).get(url_template.format(page=1), timeout=15)
                    if r.status_code == 200:
                        slots = extract_slots_fn(r.text)
                        if slots:
                            p1_slots = slots
                            active_proxy = px
                            m_tot = re.search(r'Page\s+\d+\s+of\s+(\d+)', r.text)
                            if m_tot:
                                detected_pages = min(max_pages, int(m_tot.group(1)))
                            break
                except Exception:
                    continue

            if not p1_slots:
                return products

            all_slots: List[List[Dict]] = [p1_slots]

            def fetch_page(page_num: int) -> List[Dict]:
                try:
                    r = c_requests.Session(impersonate='chrome136', proxies=active_proxy).get(url_template.format(page=page_num), timeout=15)
                    if r.status_code == 200:
                        return extract_slots_fn(r.text)
                except Exception:
                    pass
                return []

            if detected_pages > 1:
                with ThreadPoolExecutor(max_workers=5) as ex:
                    futures = [ex.submit(fetch_page, p) for p in range(2, detected_pages + 1)]
                    for f in as_completed(futures):
                        slots = f.result()
                        if slots:
                            all_slots.append(slots)

            for slots in all_slots:
                for slot in slots:
                    for item in slot.get('widget', {}).get('data', {}).get('products', []) or []:
                        val = (item.get('productInfo') or {}).get('value') or {}
                        parsed = self._parse_flipkart_product(val, source, base_domain)
                        if parsed and parsed['url'] not in seen_urls:
                            seen_urls.add(parsed['url'])
                            products.append(parsed)
        except Exception as e:
            print(f"{source} scraping error: {e}")

        return products

    def scrape_shopsy(self) -> List[Dict]:
        print("🔄 Scraping Shopsy...")
        def extract_shopsy_slots(html_text: str) -> List[Dict]:
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html_text)
            if not m:
                return []
            data = json.loads(m.group(1))
            return data.get('props', {}).get('pageProps', {}).get('initialState', {}).get('pageData', {}).get('RESPONSE', {}).get('slots', [])

        products = self._fetch_flipkart_style_pages(
            "https://www.shopsy.in/search?q=gold%20coin&page={page}",
            extract_shopsy_slots,
            "Shopsy",
            "https://www.shopsy.in",
            max_pages=15,
        )
        print(f"✅ Shopsy total: {len(products)}")
        return products

    def scrape_flipkart(self) -> List[Dict]:
        print("🔄 Scraping Flipkart...")
        def extract_flipkart_slots(html_text: str) -> List[Dict]:
            m = re.search(r'window\.__INITIAL_STATE__\s*=\s*(\{.*?\});\s*</script>', html_text, re.DOTALL)
            if not m:
                return []
            data = json.loads(m.group(1))
            return data.get('pageDataV4', {}).get('page', {}).get('data', {}).get('10003', [])

        products = self._fetch_flipkart_style_pages(
            "https://www.flipkart.com/search?q=gold%20coin&otracker=search&otracker1=search&marketplace=FLIPKART&as-show=on&as=off&page={page}",
            extract_flipkart_slots,
            "Flipkart",
            "https://www.flipkart.com",
            max_pages=20,
        )
        print(f"✅ Flipkart total: {len(products)}")
        return products

    def scrape_amazon(self) -> List[Dict]:
        print("🔄 Scraping Amazon India...")
        products = []
        seen_asins = set()
        try:
            from curl_cffi import requests as c_requests
            warp = self._get_warp_proxies()
            proxies_list: List[Optional[Dict[str, str]]] = [None] + ([warp] if warp else [])
            headers = {
                'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'accept-language': 'en-IN,en-GB;q=0.9,en;q=0.8',
            }
            base_url = "https://www.amazon.in/s?k=gold+coin&crid=398ZN2L1A9EDN&sprefix=gold+coin%2Caps%2C296&ref=nb_sb_noss_2&page={page}"

            active_proxy: Optional[Dict[str, str]] = None
            html_pages: List[str] = []
            total_pages = 1
            for px in proxies_list:
                try:
                    r = c_requests.Session(impersonate='chrome136', proxies=px).get(base_url.format(page=1), headers=headers, timeout=20)
                    if r.status_code == 200 and 'data-component-type="s-search-result"' in r.text:
                        html_pages.append(r.text)
                        active_proxy = px
                        page_nums = [int(p) for p in re.findall(r'class="s-pagination-item[^"]*"[^>]*>(\d+)<', r.text)]
                        if page_nums:
                            total_pages = min(20, max(page_nums))
                        break
                except Exception:
                    continue

            if total_pages > 1 and html_pages:
                def fetch_amazon_page(page_num: int) -> str:
                    try:
                        r = c_requests.Session(impersonate='chrome136', proxies=active_proxy).get(base_url.format(page=page_num), headers=headers, timeout=20)
                        if r.status_code == 200 and 'data-component-type="s-search-result"' in r.text:
                            return r.text
                    except Exception:
                        pass
                    return ""

                with ThreadPoolExecutor(max_workers=2) as ex:
                    futures = [ex.submit(fetch_amazon_page, p) for p in range(2, total_pages + 1)]
                    for f in as_completed(futures):
                        res_html = f.result()
                        if res_html:
                            html_pages.append(res_html)

            for html in html_pages:
                blocks = html.split('data-component-type="s-search-result"')
                for idx in range(1, len(blocks)):
                    block = blocks[idx]
                    asin_match = re.search(r'data-asin="([A-Z0-9]{10})"', blocks[idx - 1][-300:] + block[:300])
                    if not asin_match:
                        continue
                    asin = asin_match.group(1)
                    if asin in seen_asins or 'currently unavailable' in block.lower():
                        continue

                    h2_texts = [re.sub(r'<[^>]+>', '', h).strip() for h in re.findall(r'<h2[^>]*>(.*?)</h2>', block, re.DOTALL)]
                    h2_texts = [t for t in h2_texts if t and t.lower() not in ('more results', 'sponsored')]
                    if not h2_texts:
                        continue
                    if len(h2_texts) >= 2:
                        brand = h2_texts[0]
                        title = f"{brand} {h2_texts[1]}" if brand.lower() not in h2_texts[1].lower() else h2_texts[1]
                    else:
                        brand = 'Amazon'
                        title = h2_texts[0]

                    title = html_lib.unescape(' '.join(title.split()))
                    if 'silver' in title.lower() or not is_real_gold_product(title):
                        continue

                    price_match = re.search(r'class="a-price-whole">([\d,]+)', block)
                    if not price_match:
                        continue
                    selling_price = float(price_match.group(1).replace(',', ''))
                    if selling_price < 1000:
                        continue

                    purity, weight = self.extract_purity_and_weight(title)
                    if not purity or not weight or weight < 0.3:
                        continue

                    seen_asins.add(asin)
                    product_type = self.determine_product_type(title)
                    is_jewellery = (product_type == 'jewellery')
                    expected_info = self.price_calculator.calculate_expected_price(weight, purity, is_jewellery)
                    expected_price = expected_info['total_expected']
                    if not is_plausible_gold_price(selling_price, expected_price):
                        continue
                    discount_percent = self.price_calculator.calculate_discount_percentage(selling_price, expected_price)

                    img_match = re.search(r'<img[^>]+class="s-image"[^>]+src="([^"]+)"', block)
                    img_url = img_match.group(1) if img_match else ''

                    products.append({
                        'source': 'Amazon',
                        'title': title,
                        'weight_grams': weight,
                        'purity': purity,
                        'product_type': product_type,
                        'is_jewellery': is_jewellery,
                        'selling_price': round(selling_price, 2),
                        'original_price': round(selling_price, 2),
                        'expected_price': round(expected_price, 2),
                        'discount_percent': discount_percent,
                        'price_per_gram': round(selling_price / weight, 2),
                        'url': f"https://www.amazon.in/dp/{asin}",
                        'image_url': img_url,
                        'brand': brand,
                        'spot_price': expected_info['spot_price_per_gram'],
                        'making_charges_percent': expected_info['making_charges_percent'],
                        'gst_percent': expected_info['gst_percent'],
                        'timestamp': datetime.now().isoformat()
                    })
        except Exception as e:
            print(f"Amazon scraping error: {e}")

        print(f"✅ Amazon total: {len(products)}")
        return products

    def scrape_tatacliq(self) -> List[Dict]:
        print("🔄 Scraping Tata CLiQ...")
        products = []
        seen_urls = set()
        headers = {
            'accept': 'application/json',
            'origin': 'https://www.tatacliq.com',
            'referer': 'https://www.tatacliq.com/',
        }
        api_template = (
            "https://searchbff.tatacliq.com/products/mpl/search"
            "?searchText=coins%2C%20bars%2C%20stones-gold%3Arelevance%3Alist%3AlistId_9b76631e219841459f507c6d3c376cc6%3AinStockFlag%3Atrue%3Acategory%3AMSH2010102"
            "&isKeywordRedirect=false&isKeywordRedirectEnabled=true&channel=WEB&isMDE=true&isTextSearch=false&isFilter=false&qc=false&page={page}&pageSize=40"
        )
        try:
            from curl_cffi import requests as c_requests
            r0 = c_requests.Session(impersonate='chrome136').get(api_template.format(page=0), headers=headers, timeout=15)
            if r0.status_code != 200:
                print(f"✅ Tata CLiQ total: 0")
                return products

            d0 = r0.json()
            all_items: List[Dict] = list(d0.get('searchresult', []))
            total_pages = min(30, int((d0.get('pagination') or {}).get('totalPages') or 1))

            if total_pages > 1:
                def fetch_tatacliq_page(page_num: int) -> List[Dict]:
                    try:
                        r = c_requests.Session(impersonate='chrome136').get(api_template.format(page=page_num), headers=headers, timeout=15)
                        if r.status_code == 200:
                            return r.json().get('searchresult', [])
                    except Exception:
                        pass
                    return []

                with ThreadPoolExecutor(max_workers=5) as ex:
                    futures = [ex.submit(fetch_tatacliq_page, p) for p in range(1, total_pages)]
                    for f in as_completed(futures):
                        all_items.extend(f.result())

            for item in all_items:
                    if item.get('inStockFlag') is False:
                        continue
                    title = (item.get('productname') or '').strip()
                    if not title or 'silver' in title.lower() or not is_real_gold_product(title):
                        continue

                    price_obj = item.get('price') or {}
                    selling_price = float((price_obj.get('sellingPrice') or {}).get('doubleValue') or 0)
                    original_price = float((price_obj.get('mrpPrice') or {}).get('doubleValue') or selling_price)
                    if selling_price < 1000:
                        continue

                    purity, weight = self.extract_purity_and_weight(title)
                    if not purity or not weight or weight < 0.3:
                        continue

                    web_url = item.get('webURL') or ''
                    prod_url = web_url if web_url.startswith('http') else f"https://www.tatacliq.com{web_url}"
                    if prod_url in seen_urls:
                        continue
                    seen_urls.add(prod_url)

                    img_url = item.get('imageURL') or ''
                    if img_url.startswith('//'):
                        img_url = f"https:{img_url}"

                    product_type = self.determine_product_type(title)
                    is_jewellery = (product_type == 'jewellery')
                    expected_info = self.price_calculator.calculate_expected_price(weight, purity, is_jewellery)
                    expected_price = expected_info['total_expected']
                    if not is_plausible_gold_price(selling_price, expected_price):
                        continue
                    discount_percent = self.price_calculator.calculate_discount_percentage(selling_price, expected_price)

                    products.append({
                        'source': 'Tata CLiQ',
                        'title': title,
                        'weight_grams': weight,
                        'purity': purity,
                        'product_type': product_type,
                        'is_jewellery': is_jewellery,
                        'selling_price': round(selling_price, 2),
                        'original_price': round(original_price, 2),
                        'expected_price': round(expected_price, 2),
                        'discount_percent': discount_percent,
                        'price_per_gram': round(selling_price / weight, 2),
                        'url': prod_url,
                        'image_url': img_url,
                        'brand': item.get('brandname') or 'Tata CLiQ',
                        'spot_price': expected_info['spot_price_per_gram'],
                        'making_charges_percent': expected_info['making_charges_percent'],
                        'gst_percent': expected_info['gst_percent'],
                        'timestamp': datetime.now().isoformat()
                    })
        except Exception as e:
            print(f"Tata CLiQ scraping error: {e}")

        print(f"✅ Tata CLiQ total: {len(products)}")
        return products

    def scrape_all(self, progress_callback=None, sites: Optional[List[str]] = None) -> List[Dict]:
        """
        Scrapes all or selected sources concurrently with live progress reporting.
        progress_callback: Callable[[site_key, status, count, message], None]
        sites: Optional list of site keys to scrape (e.g. ['ajio', 'joyalukkas']).
               If None or empty, all sources are scraped.
        """
        all_tasks = [
            ('ajio', 'AJIO', self.scrape_ajio),
            ('myntra', 'Myntra', self.scrape_myntra),
            ('candere', 'Candere / Kalyan', self.scrape_candere),
            ('bhima', 'Bhima Gold', self.scrape_bhima),
            ('tanishq', 'Tanishq', self.scrape_tanishq),
            ('mmtc', 'MMTC-PAMP', self.scrape_mmtc),
            ('josalukkas', 'Jos Alukkas', self.scrape_josalukkas),
            ('joyalukkas', 'Joyalukkas', self.scrape_joyalukkas),
            ('malabar', 'Malabar Gold', self.scrape_malabar),
            ('shopsy', 'Shopsy', self.scrape_shopsy),
            ('flipkart', 'Flipkart', self.scrape_flipkart),
            ('amazon', 'Amazon', self.scrape_amazon),
            ('tatacliq', 'Tata CLiQ', self.scrape_tatacliq),
        ]

        if sites:
            site_set = {s.lower().strip() for s in sites if s.strip()}
            tasks = [t for t in all_tasks if t[0] in site_set]
            if not tasks:
                tasks = all_tasks
        else:
            tasks = all_tasks

        all_products = []

        def run_scraper(key: str, name: str, scraper_fn):
            t_start = time.time()
            if progress_callback:
                progress_callback(key, 'running', 0, f"Scraping {name}...")
            try:
                res = scraper_fn() or []
                duration = round(time.time() - t_start, 1)
                if progress_callback:
                    progress_callback(key, 'completed', len(res), f"Found {len(res)} items from {name} ({duration}s)")
                return res
            except Exception as exc:
                duration = round(time.time() - t_start, 1)
                print(f"Error scraping {name}: {exc}")
                if progress_callback:
                    progress_callback(key, 'error', 0, f"Failed scraping {name}: {exc}")
                return []

        with ThreadPoolExecutor(max_workers=4) as ex:
            futures = {ex.submit(run_scraper, key, name, fn): (key, name) for key, name, fn in tasks}
            for f in as_completed(futures):
                key, name = futures[f]
                try:
                    site_prods = f.result()
                    all_products.extend(site_prods)
                except Exception as e:
                    print(f"Unhandled error in future {name}: {e}")

        print(f"\n📊 Total products aggregated across all sources: {len(all_products)}")

        # Plausibility gate + re-pricing against the current benchmark, for every source
        gold = self.price_calculator.get_live_gold_price()
        per_gram = gold['gold']['per_gram']
        valid, rejected = validate_and_clean_products(
            all_products, float(per_gram['999_landed']), float(per_gram.get('22k_landed') or 0)
        )
        self.last_rejected = rejected
        print(f"✅ Valid: {len(valid)} | 🚫 Quarantined: {len(rejected)}")
        return valid

    def scrape_all_with_cache(self, force_refresh=False):
        """Scrape all sources with caching"""
        cache_file = "data/latest_scan.json"
        
        # Check cache if not forcing refresh
        if not force_refresh and os.path.exists(cache_file):
            cache_age = time.time() - os.path.getmtime(cache_file)
            if cache_age < 300:  # 5 minutes cache
                with open(cache_file, 'r') as f:
                    return json.load(f)
        
        # Perform fresh scrape
        products = self.scrape_all()
        
        # Save to cache
        with open(cache_file, 'w') as f:
            json.dump(products, f)
        
        return products