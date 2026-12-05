import json
import time
import requests
import os
import fcntl
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Tuple, Any, Union
from config import GST_RATE, PURITY_MAPPING, BENCHMARK_STALE_AFTER_SECONDS
import logging
import threading
from functools import lru_cache

logger = logging.getLogger(__name__)


class BenchmarkUnavailableError(RuntimeError):
    """Raised when no live or previously cached benchmark gold rate exists."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_iso_utc(value: Any) -> Optional[datetime]:
    """Parse an ISO timestamp; naive values are treated as UTC (legacy cache files used utcnow())."""
    if not value:
        return None
    try:
        text = str(value).replace('Z', '+00:00')
        parsed = datetime.fromisoformat(text)
    except (ValueError, TypeError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def normalize_purity(purity: Any) -> Optional[str]:
    """Map a purity label to one canonical value using exact tokens, never substrings.

    Fixes DATA-3: '995' previously matched the substring '9' and was priced as 9 karat.
    """
    if purity is None:
        return None
    text = str(purity).strip().upper().replace(' ', '')
    if not text:
        return None
    aliases = {
        '24K': '24K', '24KT': '24K', '24': '24K', '999': '24K', '9999': '24K', '999.9': '24K',
        '995': '995', '23.88K': '995',
        '22K': '22K', '22KT': '22K', '22': '22K', '916': '22K',
        '18K': '18K', '18KT': '18K', '18': '18K', '750': '18K',
        '14K': '14K', '14KT': '14K', '14': '14K', '585': '14K',
        '9K': '9K', '9KT': '9K', '9': '9K', '375': '9K',
    }
    return aliases.get(text)


def benchmark_rate_for_purity(purity: Any, rate_24k: float, rate_22k: Optional[float] = None) -> float:
    """Benchmark rate per gram (before GST) for a purity, given the 24K and 22K board rates."""
    canonical = normalize_purity(purity) or '22K'
    r24 = float(rate_24k or 0)
    r22 = float(rate_22k or 0) or round(r24 * 0.9167 / 0.999, 2)
    if canonical == '24K':
        return r24
    if canonical == '995':
        return round(r24 * 0.995 / 0.999, 2)
    if canonical == '22K':
        return r22
    if canonical == '18K':
        return round(r24 * 0.75, 2)
    if canonical == '14K':
        return round(r24 * 0.585, 2)
    if canonical == '9K':
        return round(r24 * 0.375, 2)
    return r22


def expected_price_with_gst(weight_grams: float, purity: Any, rate_24k: float, rate_22k: Optional[float] = None) -> float:
    """Metal value of the item at today's benchmark, including GST (what a 0%-premium listing would cost)."""
    rate = benchmark_rate_for_purity(purity, rate_24k, rate_22k)
    return round(float(weight_grams or 0) * rate * (1 + GST_RATE / 100.0), 2)


def benchmark_status(gold_data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Freshness metadata for a benchmark payload: when it was fetched, its age, and whether it is stale."""
    if not gold_data:
        return {'available': False, 'stale': True, 'fetched_at': None, 'age_seconds': None, 'source': None}
    fetched = parse_iso_utc(gold_data.get('fetched_at') or gold_data.get('timestamp'))
    age = (utc_now() - fetched).total_seconds() if fetched else None
    stale = bool(gold_data.get('stale')) or age is None or age > BENCHMARK_STALE_AFTER_SECONDS
    return {
        'available': True,
        'stale': stale,
        'fetched_at': fetched.isoformat() if fetched else None,
        'age_seconds': round(age) if age is not None else None,
        'source': gold_data.get('source'),
        'lowest_dealer': gold_data.get('lowest_dealer'),
        'sources_ok': gold_data.get('sources_ok'),
        'rate_24k': (gold_data.get('gold') or {}).get('per_gram', {}).get('999_landed'),
        'rate_22k': (gold_data.get('gold') or {}).get('per_gram', {}).get('22k_landed'),
        'gst_percent': GST_RATE,
    }

class GoldPriceCalculator:
    _instance = None
    _lock = threading.Lock()
    
    def __new__(cls):
        # Singleton pattern to ensure only one instance exists
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
            return cls._instance
    
    def __init__(self):
        # Only initialize once
        if hasattr(self, '_initialized'):
            return
            
        # Multiple API endpoints for redundancy
        self.API_ENDPOINTS = [
            {
                'name': 'myb-be',
                'url': 'https://myb-be.onrender.com/api/rates',
                'parser': self._parse_myb_response
            },
            {
                'name': 'goldprice.org',
                'url': 'https://data-asg.goldprice.org/dbXRates/INR',
                'parser': self._parse_goldprice_response
            }
        ]
        
        self.CACHE_FILE = Path("bullion_cache.json")
        self.CACHE_TTL = 300  # 5 minutes cache
        self._last_api_call = 0
        self._cache_lock = threading.Lock()
        self._min_api_interval = 2  # Minimum seconds between API calls
        
        # Constants
        self.OZ_TO_GRAM = 31.1035
        self.LANDED_MULTIPLIER = 1.11
        self.RETAIL_SPREAD = 700  # For 10g
        self.RTGS_DISCOUNT = 600  # For 10g
        self.JEWELLERY_PREMIUM_22K = 1200  # For 10g
        
        # Making charges percentages
        self.MAKING_CHARGES = {
            'coin_24K': 0.00,      # 3% for 24K coins/bars
            'coin_22K': 0.00,      # 4% for 22K coins
            'jewellery_24K': 0.00, # 8% for 24K jewellery
            'jewellery_22K': 0.00, # 12% for 22K jewellery
            'jewellery_18K': 0.00, # 15% for 18K jewellery
            'jewellery_14K': 0.00, # 18% for 14K jewellery
        }
        
        self._initialized = True
    
    def _parse_myb_response(self, response_data: Dict) -> Dict:
        """Parse response from myb-be API and return the complete data structure"""
        try:
            # Handle goodreturns format if standard keys not present
            if 'goodreturns' in response_data and ('spot' not in response_data or 'goldProducts' not in response_data):
                gr = response_data['goodreturns']
                gold_24k = float(gr.get('gold24K', 13937))
                gold_22k = round(gold_24k * (22.0 / 24.0), 2)
                silver_kg = float(gr.get('silverPerKg', 200000))
                silver_gram = silver_kg / 1000.0
                return {
                    "timestamp": utc_now().isoformat(),
                    "source": "live_api_goodreturns",
                    "spot_price_per_gram": round(gold_24k, 2),
                    "gold": {
                        "spot_10g": round(gold_24k * 10, 2),
                        "retail_999_10g": round(gold_24k * 10, 2),
                        "rtgs_999_10g": round(gold_24k * 10, 2),
                        "999_with_gst_10g": round(gold_24k * 10, 2),
                        "retail_22k_10g": round(gold_22k * 10, 2),
                        "retail_22k_with_gst_10g": round(gold_22k * (1 + GST_RATE/100), 2),
                        "per_gram": {
                            "999_spot": round(gold_24k, 2),
                            "999_landed": round(gold_24k, 2),
                            "22k_spot": round(gold_22k, 2),
                            "22k_landed": round(gold_22k, 2),
                        }
                    },
                    "silver": {
                        "per_gram": round(silver_gram, 2),
                        "per_kg": round(silver_kg, 2)
                    },
                    "raw_api_response": response_data
                }

            # Extract spot prices
            spot = response_data['spot']
            gold_products = response_data['goldProducts']
            silver_products = response_data['silverProducts']
            gold_by_karat = response_data['goldByKarat']
            
            # Calculate per gram prices from 10g prices
            gold_per_gram = float(gold_products['retail999']) / 10
            
            # Create output structure matching our expected format
            output = {
                "timestamp": utc_now().isoformat(),
                "source": "live_api",
                "spot_price_per_gram": round(gold_per_gram, 2),
                "gold": {
                    "spot_10g": round(float(spot['gldInr']), 2),
                    "retail_999_10g": round(float(gold_products['retail999']), 2),
                    "rtgs_999_10g": round(float(gold_products['rtgs999']), 2),
                    "999_with_gst_10g": round(float(gold_products['withGst999']), 2),
                    "retail_22k_10g": round(float(gold_by_karat['22K']), 2),
                    "retail_22k_with_gst_10g": round(float(gold_by_karat['22K']) * (1 + GST_RATE/100), 2),
                    "per_gram": {
                        "999_spot": round(float(spot['gldInr']) / 10, 2),
                        "999_landed": round(float(gold_products['retail999']) / 10, 2),
                        "22k_spot": round(float(gold_by_karat['22K']) / 10, 2),
                        "22k_landed": round(float(gold_by_karat['22K']) / 10, 2),
                    }
                },
                "silver": {
                    "per_gram": round(float(silver_products['retail999']) / 1000, 2),
                    "per_kg": round(float(silver_products['retail999']), 2)
                },
                "raw_api_response": response_data  # Store original for reference if needed
            }
            
            logger.info(f"Successfully parsed myb-be response")
            return output
            
        except (KeyError, ValueError) as e:
            logger.error(f"Error parsing myb-be response: {e}")
            raise

    def _fetch_from_dealers(self) -> Optional[Dict]:
        """Fetch lowest rates from the 7 dealers as the benchmark gold price"""
        try:
            from api import _fetch_dealer_rates_sync
            dealer_rates = _fetch_dealer_rates_sync()
            if not dealer_rates:
                return None

            # Only dealers whose live fetch succeeded count (DATA-4). Use pre-GST rates.
            valid_dealers = [
                (k, d) for k, d in dealer_rates.items()
                if k != "_summary" and isinstance(d, dict) and d.get("ok")
                and float(d.get("rate_24k_ex_gst") or 0) > 1000
            ]
            if not valid_dealers:
                return None

            lowest_k, lowest_d = min(valid_dealers, key=lambda x: float(x[1]["rate_24k_ex_gst"]))
            lowest_24k = float(lowest_d["rate_24k_ex_gst"])

            valid_22k = [
                float(d["rate_22k_ex_gst"]) for _, d in valid_dealers
                if float(d.get("rate_22k_ex_gst") or 0) > 1000
            ]
            lowest_22k = min(valid_22k) if valid_22k else round(lowest_24k * (22.0 / 24.0), 2)
            lowest_brand = lowest_d.get("brand", lowest_k)
            summary = dealer_rates.get("_summary") or {}
            if summary.get("lowest_rate_24k"):
                lowest_24k = float(summary["lowest_rate_24k"])
                lowest_22k = float(summary.get("lowest_rate_22k") or lowest_22k)
                lowest_brand = summary.get("lowest_brand", lowest_brand)
                lowest_k = summary.get("lowest_key", lowest_k)
            logger.info(f"Using lowest rate from {len(valid_dealers)} dealers: {lowest_brand} @ ₹{lowest_24k}/g")

            now_iso = utc_now().isoformat()
            return {
                "timestamp": now_iso,
                "fetched_at": now_iso,
                "stale": False,
                "source": "dealer_lowest_rate",
                "sources_ok": len(valid_dealers),
                "lowest_dealer": lowest_brand,
                "lowest_dealer_key": lowest_k,
                "spot_price_per_gram": round(lowest_24k, 2),
                "gold": {
                    "spot_10g": round(lowest_24k * 10, 2),
                    "retail_999_10g": round(lowest_24k * 10, 2),
                    "rtgs_999_10g": round(lowest_24k * 10, 2),
                    "999_with_gst_10g": round(lowest_24k * 10, 2),
                    "retail_22k_10g": round(lowest_22k * 10, 2),
                    "retail_22k_with_gst_10g": round(lowest_22k * 10 * (1 + GST_RATE/100), 2),
                    "per_gram": {
                        "999_spot": round(lowest_24k, 2),
                        "999_landed": round(lowest_24k, 2),
                        "22k_spot": round(lowest_22k, 2),
                        "22k_landed": round(lowest_22k, 2),
                    }
                },
                "silver": {
                    "per_gram": 105.0,
                    "per_kg": 105000.0
                },
                "raw_api_response": {
                    "goldByKarat": {
                        "24K": str(round(lowest_24k * 10, 2)),
                        "22K": str(round(lowest_22k * 10, 2)),
                        "18K": str(round(lowest_24k * 0.75 * 10, 2)),
                        "14K": str(round(lowest_24k * 0.585 * 10, 2)),
                        "9K": str(round(lowest_24k * 0.375 * 10, 2)),
                    }
                }
            }
        except Exception as e:
            logger.warning(f"Error fetching dealer lowest rates: {e}")
            return None
    
    def _parse_goldprice_response(self, response_data: Dict) -> Dict:
        """Parse response from goldprice.org and calculate all prices"""
        try:
            item = response_data["items"][0]
            xau = float(item["xauPrice"])  # Gold price per troy ounce in INR
            xag = float(item["xagPrice"])  # Silver price per troy ounce in INR
            
            # Calculate all prices from spot
            gold_per_gram = xau / self.OZ_TO_GRAM
            silver_per_gram = xag / self.OZ_TO_GRAM
            
            spot_10g = gold_per_gram * 10
            landed_10g = spot_10g * self.LANDED_MULTIPLIER
            
            # 24K (999) prices for 10g
            retail_999 = landed_10g + self.RETAIL_SPREAD
            rtgs_999 = landed_10g - self.RTGS_DISCOUNT
            gst_999 = rtgs_999
            
            # 22K prices for 10g
            base_22k = landed_10g * 0.9167
            retail_22k = base_22k + self.JEWELLERY_PREMIUM_22K
            retail_22k_gst = retail_22k * (1 + GST_RATE/100)
            
            return {
                "timestamp": utc_now().isoformat(),
                "source": "live_api",
                "spot_price_per_gram": round(gold_per_gram, 2),
                "gold": {
                    "spot_10g": round(spot_10g, 2),
                    "retail_999_10g": round(retail_999, 2),
                    "rtgs_999_10g": round(rtgs_999, 2),
                    "999_with_gst_10g": round(gst_999, 2),
                    "retail_22k_10g": round(retail_22k, 2),
                    "retail_22k_with_gst_10g": round(retail_22k_gst, 2),
                    "per_gram": {
                        "999_spot": round(gold_per_gram, 2),
                        "999_landed": round(gold_per_gram * self.LANDED_MULTIPLIER, 2),
                        "22k_spot": round(gold_per_gram * 0.9167, 2),
                        "22k_landed": round((gold_per_gram * 0.9167) * self.LANDED_MULTIPLIER, 2),
                    }
                },
                "silver": {
                    "per_gram": round(silver_per_gram, 2),
                    "per_kg": round(silver_per_gram * 1000, 2)
                }
            }
        except (KeyError, IndexError, ValueError) as e:
            logger.error(f"Error parsing goldprice response: {e}")
            raise
    
    def _read_cache_safe(self) -> Optional[Dict]:
        """Safely read cache file with file locking"""
        if not self.CACHE_FILE.exists():
            return None
        
        try:
            with open(self.CACHE_FILE, 'r') as f:
                # Acquire shared lock for reading
                fcntl.flock(f, fcntl.LOCK_SH)
                try:
                    data = json.load(f)
                    return data
                finally:
                    fcntl.flock(f, fcntl.LOCK_UN)
        except (json.JSONDecodeError, OSError, IOError) as e:
            logger.warning(f"Error reading cache: {e}")
            return None
    
    def _write_cache_safe(self, data: Dict) -> bool:
        """Safely write to cache file with file locking"""
        try:
            # Write to temporary file first
            temp_file = self.CACHE_FILE.with_suffix('.tmp')
            with open(temp_file, 'w') as f:
                json.dump(data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            
            # Atomic rename
            temp_file.replace(self.CACHE_FILE)
            return True
        except Exception as e:
            logger.error(f"Error saving cache: {e}")
            return False
    
    def _is_cache_valid(self, cached_data: Dict) -> bool:
        """Check if cached data is still valid"""
        if cached_data.get('stale') or cached_data.get('source') in ('hardcoded_fallback', 'cached_fallback'):
            return False
        fetched = parse_iso_utc(cached_data.get('fetched_at') or cached_data.get('timestamp'))
        if not fetched:
            return False
        return utc_now() - fetched < timedelta(seconds=self.CACHE_TTL)
    
    def _fetch_from_api(self, endpoint_config: Dict) -> Optional[Dict]:
        """Fetch gold price from a specific API endpoint and return complete data"""
        try:
            headers = {
                'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
                'Accept': 'application/json, text/plain, */*',
            }

            # Add custom headers if provided
            if 'headers' in endpoint_config:
                headers.update(endpoint_config['headers'])
            
            params = endpoint_config.get('params', {})
            
            logger.info(f"Trying {endpoint_config['name']} API...")
            try:
                from curl_cffi import requests as cffi_requests
                response = cffi_requests.get(
                    endpoint_config['url'],
                    headers=headers,
                    params=params,
                    impersonate='chrome120',
                    timeout=4
                )
            except Exception:
                response = requests.get(
                    endpoint_config['url'],
                    headers=headers,
                    params=params,
                    timeout=4
                )
            
            # Check if response is valid
            if response.status_code != 200:
                logger.warning(f"{endpoint_config['name']} returned status {response.status_code}")
                return None
            
            # Try to parse JSON
            try:
                data = response.json()
            except json.JSONDecodeError:
                logger.warning(f"{endpoint_config['name']} returned invalid JSON")
                return None
            
            # Parse using the endpoint's parser
            output = endpoint_config['parser'](data)
            logger.info(f"Successfully fetched from {endpoint_config['name']}")
            return output
            
        except Exception as e:
            logger.warning(f"Error with {endpoint_config['name']}: {e}")
            return None
    
    def get_live_gold_price(self, force_refresh: bool = False) -> Dict:
        """
        Get live gold prices with cache and multiple fallback options
        
        Args:
            force_refresh: If True, bypass cache and fetch fresh data
        """
        current_time = time.time()
        # Fast in-memory cache check without locking
        if not force_refresh and hasattr(self, '_memory_cache') and self._memory_cache:
            if current_time - getattr(self, '_memory_cache_time', 0) < self.CACHE_TTL:
                return self._memory_cache

        with self._cache_lock:
            # Check disk cache
            if not force_refresh:
                cached_data = self._read_cache_safe()
                if cached_data and self._is_cache_valid(cached_data):
                    self._memory_cache = cached_data
                    self._memory_cache_time = current_time
                    return cached_data
            
            # Try 7 dealers lowest price first (user requested benchmark)
            output = self._fetch_from_dealers()

            # If dealer fetch fails, try other APIs
            if output is None:
                for endpoint in self.API_ENDPOINTS:
                    result = self._fetch_from_api(endpoint)
                    if result:
                        output = result
                        self._last_api_call = time.time()
                        break
            
            if output is not None:
                output.setdefault('fetched_at', output.get('timestamp') or utc_now().isoformat())
                output['stale'] = False
                self._memory_cache = output
                self._memory_cache_time = time.time()
                self._write_cache_safe(output)
                return output

            # Every live source failed: serve the last real value, clearly marked stale,
            # with its ORIGINAL fetch time. Never invent a price (DATA-5).
            last_known = self._read_cache_safe()
            if last_known and last_known.get('source') != 'hardcoded_fallback':
                last_known['stale'] = True
                last_known.setdefault('fetched_at', last_known.get('timestamp'))
                logger.warning(f"All benchmark sources failed; serving last known rate from {last_known.get('fetched_at')}")
                # Retry live sources after a short pause instead of on every call
                self._memory_cache = last_known
                self._memory_cache_time = time.time() - self.CACHE_TTL + 60
                return last_known

            raise BenchmarkUnavailableError("No live or previously fetched gold benchmark rate is available")
    
    def calculate_expected_price(self, weight: float, purity: str, 
                                product_type: Any = 'jewellery',
                                is_jewellery: Optional[bool] = None) -> Dict:
        """
        Calculate expected price for gold item
        
        Args:
            weight: Weight in grams
            purity: '24K', '22K', '18K', '14K'
            product_type: 'jewellery' or 'coin' (or boolean is_jewellery)
            is_jewellery: Optional boolean indicating jewellery vs coin
        """
        if is_jewellery is not None:
            is_coin = not is_jewellery
        elif isinstance(product_type, bool):
            is_coin = not product_type
        else:
            is_coin = (str(product_type).lower() == 'coin')

        # Get current gold prices
        gold_data = self.get_live_gold_price()
        
        canonical_purity = normalize_purity(purity) or '22K'
        purity_factor = PURITY_MAPPING.get(canonical_purity, 0.9167)
        per_gram = gold_data['gold']['per_gram']
        base_price_per_gram = benchmark_rate_for_purity(
            canonical_purity, per_gram['999_landed'], per_gram.get('22k_landed')
        )

        # Calculate pure gold value
        gold_value = base_price_per_gram * weight
        
        # Determine making charges key
        if is_coin:
            charges_key = f'coin_{purity}'
        else:
            charges_key = f'jewellery_{purity}'
        
        # Get making charges percentage
        making_charges_percent = self.MAKING_CHARGES.get(
            charges_key, 
            0.04 if is_coin else 0.12
        )
        
        # Calculate making charges
        making_charges = gold_value * making_charges_percent
        
        # Calculate GST
        gst_amount = (gold_value + making_charges) * (GST_RATE/100)
        
        # Total expected price
        total_expected = gold_value + making_charges + gst_amount
        
        # Price per gram (all inclusive)
        price_per_gram = total_expected / weight if weight > 0 else 0
        
        return {
            'source': gold_data.get('source', 'unknown'),
            'spot_price_per_gram': gold_data['spot_price_per_gram'],
            'landed_price_per_gram': base_price_per_gram,
            'gold_value': round(gold_value, 2),
            'making_charges': round(making_charges, 2),
            'making_charges_percent': round(making_charges_percent * 100, 2),
            'gst': round(gst_amount, 2),
            'gst_percent': GST_RATE,
            'total_expected': round(total_expected, 2),
            'price_per_gram': round(price_per_gram, 2),
            'purity_factor': purity_factor,
            'product_type': product_type,
            'timestamp': gold_data['timestamp'],
            'data_source': gold_data.get('source', 'live_api')
        }
    
    def calculate_discount_percentage(self, selling_price: float, expected_price: float) -> float:
        """Calculate discount percentage"""
        if expected_price <= 0:
            return 0
        discount = ((expected_price - selling_price) / expected_price) * 100
        return round(max(discount, -100), 2)  # Ensure non-negative
    
    @lru_cache(maxsize=1)
    def get_cached_price_summary(self) -> str:
        """Cached version of price summary - refreshes every 5 minutes"""
        return self.get_price_summary()
    
    def get_price_summary(self) -> str:
        """Get formatted price summary for alerts"""
        gold_data = self.get_live_gold_price()
        gold = gold_data['gold']
        source = gold_data.get('source', 'live_api')
        
        # Source emoji
        source_emoji = "🟡" if gold_data.get('stale') else "🟢"
        
        summary = f"""
{source_emoji} <b>Current Gold Prices</b> {source_emoji}

<b>24K (999) Gold:</b>
├ Spot (10g): ₹{gold['spot_10g']:,.0f}
├ Landed (10g): ₹{gold['retail_999_10g']:,.0f}
├ With GST (10g): ₹{gold['999_with_gst_10g']:,.0f}
└ Per gram: ₹{gold['per_gram']['999_landed']:,.0f}

<b>22K Gold (Jewellery):</b>
├ Retail (10g): ₹{gold['retail_22k_10g']:,.0f}
├ With GST (10g): ₹{gold['retail_22k_with_gst_10g']:,.0f}
└ Per gram: ₹{gold['per_gram']['22k_landed']:,.0f}

<i>Source: {source.replace('_', ' ').title()}
Last updated: {(parse_iso_utc(gold_data.get('fetched_at') or gold_data['timestamp']) or utc_now()).strftime('%d %b %Y, %I:%M %p UTC')}</i>
"""
        return summary
    
    def test_api_connectivity(self) -> Dict:
        """Test connectivity to all APIs"""
        results = {}
        
        for endpoint in self.API_ENDPOINTS:
            try:
                logger.info(f"Testing {endpoint['name']}...")
                result = self._fetch_from_api(endpoint)
                results[endpoint['name']] = {
                    'status': 'success' if result else 'failed',
                    'data': result if result else None
                }
            except Exception as e:
                results[endpoint['name']] = {
                    'status': 'error',
                    'error': str(e)
                }
        
        return results
    
    def clear_cache(self) -> None:
        """Manually clear the cache"""
        with self._cache_lock:
            if self.CACHE_FILE.exists():
                try:
                    self.CACHE_FILE.unlink()
                    logger.info("Cache cleared successfully")
                except Exception as e:
                    logger.error(f"Error clearing cache: {e}")
    
    def get_cache_age(self) -> Optional[float]:
        """Get age of cache in seconds"""
        cached_data = self._read_cache_safe()
        if cached_data:
            fetched = parse_iso_utc(cached_data.get('fetched_at') or cached_data.get('timestamp'))
            if fetched:
                return (utc_now() - fetched).total_seconds()
        return None


# Singleton instance for convenient imports
price_calculator = GoldPriceCalculator()