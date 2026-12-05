/* Gold Deal Finder 2026 Premium Fintech Application Engine */
(function () {
    const DEFAULT_FILTERS = Object.freeze({
        source: '',
        purity: '',
        search: '',
        min_discount: -100,
        max_discount: 100,
        min_weight: 0,
        max_weight: 100,
        onlyFavorites: false,
    });

    function cloneFilters() {
        return JSON.parse(JSON.stringify(DEFAULT_FILTERS));
    }

    function safeArray(value) {
        return Array.isArray(value) ? value : [];
    }

    function numeric(value, fallback = 0) {
        const parsed = Number(value);
        return Number.isFinite(parsed) ? parsed : fallback;
    }

    const GST_MULTIPLIER = 1.03; // GST on gold in India is 3%; board rates are quoted before GST
    const EXPERIMENTAL_TABS = ['arbitrage', 'buyback', 'sniper'];

    // Operator mode: visit /#admin to enter the ADMIN_TOKEN; /#admin-logout to clear it.
    function getAdminToken() {
        try { return localStorage.getItem('goldAdminToken') || ''; } catch (e) { return ''; }
    }
    axios.interceptors.request.use((config) => {
        const token = getAdminToken();
        if (token) {
            config.headers = config.headers || {};
            config.headers['X-Admin-Token'] = token;
        }
        return config;
    });

    window.app = new Vue({
        el: '#app',

        data: {
            activeTab: 'products',
            activeCalcTab: 'bill',
            sidebarCollapsed: localStorage.getItem('goldSidebarCollapsed') === 'true',
            commandPaletteOpen: false,
            paletteQuery: '',
            showFilterDrawer: false,
            showSourcesInfo: false,

            // SaaS Monetization & Financial Arbitrage State
            subSpotDeals: [],
            lowMakingDeals: [],
            arbitrageStats: {},
            sgbTranches: [],
            topSgbTranche: null,
            sgbLoading: false,
            sgbMinDiscount: -10,
            sgbLastFetchedAt: null,
            sgbNseTimestamp: null,
            sgbDataSource: '',
            // Feature flags come from /api/v1/config (subscriptions & experimental tools are off by default)
            features: { subscriptions: false, experimental_tools: false, admin_enabled: false },
            isAdmin: Boolean(getAdminToken()),
            benchmarkInfo: null,
            showMethodology: false,
            userIsPro: false,
            userTier: 'FREE',
            showProModal: false,
            proPlans: [],
            selectedPlan: 'pro_monthly',
            supportedCards: [],
            userSelectedCards: JSON.parse(localStorage.getItem('goldUserCards') || '["HDFC_INFINIA", "TATA_NEU_INFINITY", "AMEX_PLATINUM_TRAVEL"]'),
            cardOptimizerInput: {
                price: 74000,
                weight: 10,
                purity: '24K',
                coupon: 1000
            },
            cardOptimizerResult: null,
            optimizingCard: false,

            // Phase 3: Reverse Arbitrage Buyback & Sniper State
            buybackInput: {
                deliveredCost: 124345,
                weight: 10,
                purity: '24K',
                itemType: 'bar',
                turnoverDays: 5,
                paymentMode: 'RTGS',
                customSpot: null
            },
            buybackResult: null,
            buybackLoading: false,
            buybackLiveRates: { '24K': 15837.5, '22K': 14438.8, '18K': 11878.1 },
            subSpotBuybackDeals: [],
            sniperStatus: null,
            sniperPolling: false,
            sniperWatchList: [],
            whatsAppTestPhone: '+91 9876543210',
            whatsAppTestStatus: null,

            // Interactive Investment & Calculation Suite State
            calcBill: {
                weight: 10,
                unit: 'gram',
                karat: '22',
                makingPercent: 8,
                discountPerGram: 0,
                includeGst: true,
            },
            calcBudget: {
                amount: 50000,
                karat: '22',
            },
            calcWorth: {
                weight: 25,
                unit: 'gram',
                karat: '22',
                buyPricePerGram: 0,
                buyDate: '',
            },
            calcSip: {
                mode: 'budget',
                amount: 5000,
                weight: 1,
                karat: '24',
                durationMonths: 12,
                cagr: 10,
            },
            calcGoal: {
                mode: 'weight',
                targetWeight: 25,
                targetMoney: 200000,
                karat: '22',
                durationMonths: 24,
                cagr: 10,
            },

            // Market Signals & Cultural Tools State
            matrixUnit: '1g',
            muhuratDrawerOpen: false,
            muhuratFilter: 'upcoming',
            countdownNow: Date.now(),
            auspiciousDates: [
                {
                    name: 'Dhanteras (Diwali)',
                    date: '2026-11-06T18:14:00+05:30',
                    displayDate: '06 November 2026',
                    occasion: 'Prime Gold Buying Festival',
                    significance: 'Wealth & Prosperity',
                    auspiciousTime: '06:14 PM to 08:20 PM',
                    badge: 'FESTIVAL OF WEALTH'
                },
                {
                    name: 'Diwali (Lakshmi Puja)',
                    date: '2026-11-08T17:30:00+05:30',
                    displayDate: '08 November 2026',
                    occasion: 'Diwali Mahurat',
                    significance: 'Annual Family Jewelry Purchases',
                    auspiciousTime: '05:30 PM to 07:25 PM',
                    badge: 'MAHA LAKSHMI'
                },
                {
                    name: 'Guru Pushya Yoga (Nov)',
                    date: '2026-11-19T06:00:00+05:30',
                    displayDate: '19 November 2026',
                    occasion: 'Guru Pushya Nakshatra',
                    significance: 'Most Auspicious Nakshatra for Gold & Bullion',
                    auspiciousTime: 'Full Day Auspicious Tithi',
                    badge: 'HIGHLY AUSPICIOUS'
                },
                {
                    name: 'Pushya Nakshatra (Dec)',
                    date: '2026-12-16T07:05:00+05:30',
                    displayDate: '16 December 2026',
                    occasion: 'Pushya Nakshatra',
                    significance: 'Traditional Bullion Investment Day',
                    auspiciousTime: '07:05 AM to 03:40 PM',
                    badge: 'NAKSHATRA'
                },
                {
                    name: 'Makar Sankranti / Pongal',
                    date: '2027-01-14T08:30:00+05:30',
                    displayDate: '14 January 2027',
                    occasion: 'Harvest Festival',
                    significance: 'Auspicious Start for New Gold Investments',
                    auspiciousTime: '08:30 AM to 12:15 PM',
                    badge: 'FESTIVAL'
                },
                {
                    name: 'Vasant Panchami',
                    date: '2027-02-11T07:10:00+05:30',
                    displayDate: '11 February 2027',
                    occasion: 'Saraswati Puja',
                    significance: 'Shubh Muhurat for Gold Ornaments',
                    auspiciousTime: '07:10 AM to 12:35 PM',
                    badge: 'SHUBH MUHURAT'
                },
                {
                    name: 'Ugadi / Gudi Padwa',
                    date: '2027-04-07T06:05:00+05:30',
                    displayDate: '07 April 2027',
                    occasion: 'New Year Day',
                    significance: 'New Beginnings & Gold Coin Purchases',
                    auspiciousTime: '06:05 AM to 10:45 AM',
                    badge: 'NEW YEAR'
                },
                {
                    name: 'Akshaya Tritiya',
                    date: '2027-05-09T05:40:00+05:30',
                    displayDate: '09 May 2027',
                    occasion: 'Akshaya Tritiya (Akha Teej)',
                    significance: 'Highest Gold Buying Day in India (Eternal Wealth)',
                    auspiciousTime: '05:40 AM to 12:20 PM',
                    badge: 'GRAND MUHURAT'
                }
            ],

            loading: true,
            loadingProducts: false,
            refreshing: false,
            scanning: false,
            bootError: '',

            darkMode: localStorage.getItem('goldDarkMode') === 'true',
            windowWidth: window.innerWidth,
            mobileMenuOpen: false,

            showScanModal: false,
            showScanConfigModal: false,
            showExportModal: false,
            showFavoritesModal: false,
            selectedProduct: null,

            availableScanSites: [
                { key: 'joyalukkas', name: 'Joyalukkas', speed: 'fast', desc: 'Official API (~2s)', icon: 'fa-gem' },
                { key: 'ajio', name: 'AJIO', speed: 'fast', desc: 'Reliance Retail (~4s)', icon: 'fa-bag-shopping' },
                { key: 'myntra', name: 'Myntra', speed: 'fast', desc: 'Direct Catalog API (~3s)', icon: 'fa-shirt' },
                { key: 'candere', name: 'Candere / Kalyan', speed: 'fast', desc: 'Kalyan Jewellers (~4s)', icon: 'fa-ring' },
                { key: 'tanishq', name: 'Tanishq', speed: 'fast', desc: 'Tata Titan API (~5s)', icon: 'fa-crown' },
                { key: 'mmtc', name: 'MMTC-PAMP', speed: 'fast', desc: 'Pure 999.9 Bullion (~3s)', icon: 'fa-coins' },
                { key: 'josalukkas', name: 'Jos Alukkas', speed: 'fast', desc: 'Official Store (~3s)', icon: 'fa-sparkles' },
                { key: 'malabar', name: 'Malabar Gold', speed: 'fast', desc: 'Official Pan-India (~4s)', icon: 'fa-certificate' },
                { key: 'shopsy', name: 'Shopsy', speed: 'fast', desc: 'Flipkart Value Marketplace (~3s)', icon: 'fa-store' },
                { key: 'flipkart', name: 'Flipkart', speed: 'fast', desc: 'Flipkart Bullion (~3s)', icon: 'fa-cart-shopping' },
                { key: 'amazon', name: 'Amazon', speed: 'fast', desc: 'Amazon India Bullion (~5s)', icon: 'fa-box-open' },
                { key: 'tatacliq', name: 'Tata CLiQ', speed: 'fast', desc: 'Tata CLiQ Gold Coins & Bars (~3s)', icon: 'fa-award' },
                { key: 'bhima', name: 'Bhima Gold', speed: 'slow', desc: 'Slow Pagination (multi-page)', icon: 'fa-hourglass-half' }
            ],
            selectedScanSites: ['joyalukkas', 'ajio', 'myntra', 'candere', 'tanishq', 'mmtc', 'josalukkas', 'malabar', 'shopsy', 'flipkart', 'amazon', 'tatacliq'],

            scanProgress: {
                active: false,
                minimized: false,
                is_running: false,
                status: 'idle',
                scan_id: '',
                started_at: null,
                completed_at: null,
                elapsed_seconds: 0,
                progress_percent: 0,
                total_products: 0,
                current_site: '',
                error_message: null,
                sites: [],
                logs: [],
                pollTimer: null
            },

            selectedScanId: null,
            selectedScanTimestamp: null,
            selectedScanIsLatest: true,
            latestScanId: null,
            latestScanTimestamp: null,
            lastFetchedAt: null,

            allProducts: [],
            scans: [],
            summaryStats: {
                live: {},
                historical: {},
            },
            spotPrice: null,
            dealerRates: null,
            timeline: {
                timeline: {},
                total_scans: 0,
                total_products: 0,
            },

            filters: cloneFilters(),
            currentPage: 1,
            itemsPerPage: 24,
            pageSizeOptions: [24, 48, 96],
            sortBy: 'discount_percent',
            sortOrder: 'desc',

            favorites: JSON.parse(localStorage.getItem('goldFavorites') || '[]'),
            exportFormat: 'csv',

            notifications: [],
            notificationId: 0,

            distributionChart: null,
            scanTrendChart: null,

            shortcuts: [
                { key: 'Ctrl/Cmd + K', action: 'Command Palette' },
                { key: 'Ctrl/Cmd + F', action: 'Search products' },
                { key: 'Ctrl/Cmd + R', action: 'Refresh data' },
                { key: 'Ctrl/Cmd + D', action: 'Toggle theme' },
                { key: 'Esc', action: 'Close overlays' },
            ],
        },

        computed: {
            isDefaultPresetActive() {
                const defaultKeys = ['joyalukkas', 'ajio', 'myntra', 'candere', 'tanishq', 'mmtc', 'josalukkas', 'malabar', 'shopsy', 'flipkart', 'amazon', 'tatacliq'];
                if (this.selectedScanSites.length !== defaultKeys.length) return false;
                return defaultKeys.every(k => this.selectedScanSites.includes(k));
            },

            filteredProducts() {
                let products = [...this.allProducts];

                if (this.filters.source) {
                    products = products.filter((product) => product.source === this.filters.source);
                }
                if (this.filters.purity) {
                    products = products.filter((product) => product.purity === this.filters.purity);
                }
                if (this.filters.search) {
                    const term = this.filters.search.toLowerCase();
                    products = products.filter((product) => {
                        return [product.title, product.brand, product.source, product.purity]
                            .filter(Boolean)
                            .some((value) => String(value).toLowerCase().includes(term));
                    });
                }

                products = products.filter((product) => {
                    const discount = this.getProductDiscountPercent(product);
                    const weight = numeric(product.weight_grams);
                    return (
                        discount >= this.filters.min_discount &&
                        discount <= this.filters.max_discount &&
                        weight >= this.filters.min_weight &&
                        weight <= this.filters.max_weight
                    );
                });

                if (this.filters.onlyFavorites) {
                    products = products.filter((product) => this.favorites.includes(product.url));
                }

                return products;
            },

            sortedProducts() {
                const products = [...this.filteredProducts];
                const direction = this.sortOrder === 'desc' ? -1 : 1;
                products.sort((left, right) => {
                    let a, b;
                    if (this.sortBy === 'discount_percent') {
                        a = this.getProductDiscountPercent(left);
                        b = this.getProductDiscountPercent(right);
                    } else if (this.sortBy === 'expected_price') {
                        a = this.getProductExpectedPrice(left);
                        b = this.getProductExpectedPrice(right);
                    } else if (this.sortBy === 'timestamp') {
                        a = new Date(left.timestamp || 0).getTime();
                        b = new Date(right.timestamp || 0).getTime();
                    } else {
                        a = left[this.sortBy];
                        b = right[this.sortBy];
                        a = typeof a === 'string' ? a.toLowerCase() : numeric(a);
                        b = typeof b === 'string' ? b.toLowerCase() : numeric(b);
                    }

                    if (a < b) return -1 * direction;
                    if (a > b) return 1 * direction;
                    return 0;
                });
                return products;
            },

            paginatedProducts() {
                const start = (this.currentPage - 1) * this.itemsPerPage;
                return this.sortedProducts.slice(start, start + this.itemsPerPage);
            },

            totalPages() {
                return Math.max(1, Math.ceil(this.sortedProducts.length / this.itemsPerPage));
            },

            pageNumbers() {
                const total = this.totalPages;
                const current = this.currentPage;
                const start = Math.max(1, current - 2);
                const end = Math.min(total, start + 4);
                const pages = [];
                for (let page = start; page <= end; page += 1) {
                    pages.push(page);
                }
                return pages;
            },

            activeFilterCount() {
                let count = 0;
                if (this.filters.source) count += 1;
                if (this.filters.purity) count += 1;
                if (this.filters.search) count += 1;
                if (this.filters.min_discount !== DEFAULT_FILTERS.min_discount) count += 1;
                if (this.filters.max_discount !== DEFAULT_FILTERS.max_discount) count += 1;
                if (this.filters.min_weight !== DEFAULT_FILTERS.min_weight) count += 1;
                if (this.filters.max_weight !== DEFAULT_FILTERS.max_weight) count += 1;
                if (this.filters.onlyFavorites) count += 1;
                return count;
            },

            uniqueSources() {
                const ALL_KNOWN = ['AJIO', 'Myntra', 'Candere', 'Bhima Gold', 'Tanishq', 'MMTC-PAMP', 'Jos Alukkas', 'Joyalukkas', 'Malabar Gold'];
                const fromProducts = this.allProducts.map((product) => product.source).filter(Boolean);
                return [...new Set([...ALL_KNOWN, ...fromProducts])].sort();
            },

            uniquePurities() {
                return [...new Set(this.allProducts.map((product) => product.purity).filter(Boolean))].sort();
            },

            isDesktop() {
                return this.windowWidth >= 1024;
            },

            scanLabel() {
                if (!this.selectedScanId) return 'No scan loaded';
                return this.selectedScanIsLatest ? 'Latest market capture' : 'Archived scan selected';
            },

            scanTimeFormatted() {
                if (!this.selectedScanTimestamp) return 'No timestamp';
                return this.formatDateTime(this.selectedScanTimestamp);
            },

            liveSpotPrice() {
                if (this.lowestDealerRate && this.lowestDealerRate.rate_24k > 0) {
                    return this.lowestDealerRate.rate_24k;
                }
                return numeric(this.spotPrice?.gold?.per_gram?.['999_landed'], 0);
            },

            liveSilverPrice() {
                return numeric(this.spotPrice?.silver?.per_gram, 98);
            },

            gsrRatio() {
                if (!this.liveSilverPrice || this.liveSilverPrice <= 0) return 88.5;
                return Math.round((this.liveSpotPrice / this.liveSilverPrice) * 10) / 10;
            },

            gsrPointerPosition() {
                // Scale from ratio 50 to 100
                const percent = ((this.gsrRatio - 50) / 50) * 100;
                return Math.max(5, Math.min(95, Math.round(percent)));
            },

            gsrInsight() {
                const ratio = this.gsrRatio;
                if (ratio > 80) {
                    return {
                        zone: 'silver',
                        badge: 'SILVER FAVORED',
                        title: 'Silver is Historically Undervalued',
                        desc: `At ${ratio}:1, 1 gram of 24K gold buys ${ratio} grams of silver. Historical mean is ~65:1. Current ratio indicates silver offers strong relative upside.`
                    };
                } else if (ratio < 65) {
                    return {
                        zone: 'gold',
                        badge: 'GOLD FAVORED',
                        title: 'Gold is Historically Undervalued',
                        desc: `At ${ratio}:1, gold purchasing power is high relative to silver. Gold offers stronger relative stability.`
                    };
                }
                return {
                    zone: 'fair',
                    badge: 'FAIR BALANCE',
                    title: 'Fair Valuation Equilibrium',
                    desc: `At ${ratio}:1, gold and silver are trading within normal historical valuation parity (65 to 80 range).`
                };
            },

            multiKaratMatrix() {
                const unitMultipliers = {
                    '1g': { label: '1 Gram', mult: 1 },
                    '8g': { label: '8 Grams (Pavan)', mult: 8 },
                    '10g': { label: '10 Grams', mult: 10 },
                    'tola': { label: '1 Tola (11.66g)', mult: 11.6638 },
                    '100g': { label: '100 Grams Bar', mult: 100 }
                };

                const currentMult = unitMultipliers[this.matrixUnit]?.mult || 1;
                const rates = this.karatRates;

                return {
                    unitLabel: unitMultipliers[this.matrixUnit]?.label || '1 Gram',
                    '24k': Math.round(rates['24'] * currentMult),
                    '22k': Math.round(rates['22'] * currentMult),
                    '18k': Math.round(rates['18'] * currentMult),
                    '9k': Math.round(rates['9'] * currentMult),
                };
            },

            nextMuhurat() {
                const now = this.countdownNow;
                return this.auspiciousDates.find((item) => new Date(item.date).getTime() > now) || this.auspiciousDates[0];
            },

            nextMuhuratCountdownFormatted() {
                if (!this.nextMuhurat) return 'Upcoming';
                const diff = new Date(this.nextMuhurat.date).getTime() - this.countdownNow;
                if (diff <= 0) return 'Auspicious Muhurat Live Today!';
                const days = Math.floor(diff / (1000 * 60 * 60 * 24));
                const hours = Math.floor((diff % (1000 * 60 * 60 * 24)) / (1000 * 60 * 60));
                const mins = Math.floor((diff % (1000 * 60 * 60)) / (1000 * 60));
                const secs = Math.floor((diff % (1000 * 60)) / 1000);
                return `${days}d ${hours}h ${mins}m ${secs}s left`;
            },

            filteredMuhurats() {
                const now = this.countdownNow;
                if (this.muhuratFilter === 'upcoming') {
                    return this.auspiciousDates.filter((item) => new Date(item.date).getTime() >= now);
                } else if (this.muhuratFilter === 'passed') {
                    return this.auspiciousDates.filter((item) => new Date(item.date).getTime() < now);
                }
                return this.auspiciousDates;
            },

            karatRates() {
                const lowest = this.lowestDealerRate;
                const spot24 = (lowest && lowest.rate_24k > 0)
                    ? lowest.rate_24k
                    : (this.liveSpotPrice > 0 ? this.liveSpotPrice : 0);
                const spot22 = (lowest && numeric(lowest.data?.rate_22k_ex_gst) > 0)
                    ? numeric(lowest.data.rate_22k_ex_gst)
                    : Math.round(spot24 * (22 / 24));
                return {
                    '24': spot24,
                    '22': spot22,
                    '18': Math.round(spot24 * (18 / 24)),
                    '14': Math.round(spot24 * (14 / 24)),
                    '9': Math.round(spot24 * (9 / 24)),
                };
            },

            billResult() {
                const unitMultipliers = { gram: 1, pavan: 8, tola: 11.6638 };
                const mult = unitMultipliers[this.calcBill.unit] || 1;
                const weightGrams = (numeric(this.calcBill.weight) || 0) * mult;
                const rate = this.karatRates[this.calcBill.karat] || this.karatRates['22'];
                const goldValue = weightGrams * rate;
                const discount = (numeric(this.calcBill.discountPerGram) || 0) * weightGrams;
                const effectiveGoldValue = Math.max(0, goldValue - discount);
                const makingCharges = effectiveGoldValue * ((numeric(this.calcBill.makingPercent) || 0) / 100);
                const subtotal = effectiveGoldValue + makingCharges;
                const gst = this.calcBill.includeGst ? subtotal * 0.03 : 0;
                const total = subtotal + gst;

                return {
                    weightGrams: Math.round(weightGrams * 100) / 100,
                    ratePerGram: rate,
                    goldValue: Math.round(goldValue),
                    discount: Math.round(discount),
                    effectiveGoldValue: Math.round(effectiveGoldValue),
                    makingCharges: Math.round(makingCharges),
                    gst: Math.round(gst),
                    total: Math.round(total),
                };
            },

            budgetResult() {
                const amount = numeric(this.calcBudget.amount);
                const rate = this.karatRates[this.calcBudget.karat] || this.karatRates['22'];
                const grams = rate > 0 ? amount / rate : 0;
                const pavans = grams / 8;
                const tolas = grams / 11.6638;

                return {
                    ratePerGram: rate,
                    grams: Math.round(grams * 1000) / 1000,
                    pavans: Math.round(pavans * 100) / 100,
                    tolas: Math.round(tolas * 100) / 100,
                };
            },

            worthResult() {
                const unitMultipliers = { gram: 1, pavan: 8, tola: 11.6638 };
                const mult = unitMultipliers[this.calcWorth.unit] || 1;
                const weightGrams = (numeric(this.calcWorth.weight) || 0) * mult;
                const rate = this.karatRates[this.calcWorth.karat] || this.karatRates['22'];
                const currentWorth = weightGrams * rate;
                const buyPrice = numeric(this.calcWorth.buyPricePerGram);
                const invested = buyPrice > 0 ? weightGrams * buyPrice : 0;
                const profitLoss = invested > 0 ? currentWorth - invested : 0;
                const returnsPercent = invested > 0 ? (profitLoss / invested) * 100 : 0;

                return {
                    weightGrams: Math.round(weightGrams * 100) / 100,
                    ratePerGram: rate,
                    currentWorth: Math.round(currentWorth),
                    invested: Math.round(invested),
                    profitLoss: Math.round(profitLoss),
                    returnsPercent: Math.round(returnsPercent * 10) / 10,
                };
            },

            sipResult() {
                const rate = this.karatRates[this.calcSip.karat] || this.karatRates['24'];
                const months = numeric(this.calcSip.durationMonths, 12);
                const cagr = numeric(this.calcSip.cagr, 10);
                const isBudgetMode = this.calcSip.mode === 'budget';

                let monthlyAmount = 0;
                let monthlyWeight = 0;

                if (isBudgetMode) {
                    monthlyAmount = numeric(this.calcSip.amount, 5000);
                    monthlyWeight = rate > 0 ? monthlyAmount / rate : 0;
                } else {
                    monthlyWeight = numeric(this.calcSip.weight, 1);
                    monthlyAmount = monthlyWeight * rate;
                }

                const totalGoldAccumulated = monthlyWeight * months;
                const totalInvested = monthlyAmount * months;
                const futureGoldRate = rate * Math.pow(1 + (cagr / 100), months / 12);
                const projectedMaturityValue = totalGoldAccumulated * futureGoldRate;
                const wealthGain = projectedMaturityValue - totalInvested;

                return {
                    ratePerGram: rate,
                    monthlyAmount: Math.round(monthlyAmount),
                    monthlyWeight: Math.round(monthlyWeight * 100) / 100,
                    totalGoldGrams: Math.round(totalGoldAccumulated * 100) / 100,
                    totalInvested: Math.round(totalInvested),
                    futureGoldRate: Math.round(futureGoldRate),
                    projectedMaturityValue: Math.round(projectedMaturityValue),
                    wealthGain: Math.round(wealthGain),
                };
            },

            goalResult() {
                const rate = this.karatRates[this.calcGoal.karat] || this.karatRates['22'];
                const months = numeric(this.calcGoal.durationMonths, 24);
                const cagr = numeric(this.calcGoal.cagr, 10);
                const isWeightMode = this.calcGoal.mode === 'weight';

                let targetWeight = 0;
                let futureTargetCorpus = 0;

                const futureGoldRate = rate * Math.pow(1 + (cagr / 100), months / 12);

                if (isWeightMode) {
                    targetWeight = numeric(this.calcGoal.targetWeight, 25);
                    futureTargetCorpus = targetWeight * futureGoldRate;
                } else {
                    futureTargetCorpus = numeric(this.calcGoal.targetMoney, 200000);
                    targetWeight = futureGoldRate > 0 ? futureTargetCorpus / futureGoldRate : 0;
                }

                // SIP required formula with compounding: SIP = Target * r / [((1+r)^n - 1) * (1+r)]
                const monthlyRate = (cagr / 100) / 12;
                let requiredMonthlySip = 0;
                if (monthlyRate > 0) {
                    const compoundFactor = Math.pow(1 + monthlyRate, months);
                    requiredMonthlySip = futureTargetCorpus * (monthlyRate / ((compoundFactor - 1) * (1 + monthlyRate)));
                } else {
                    requiredMonthlySip = futureTargetCorpus / months;
                }

                const totalInvested = requiredMonthlySip * months;
                const gainFromAppreciation = Math.max(0, futureTargetCorpus - totalInvested);

                return {
                    ratePerGram: rate,
                    futureGoldRate: Math.round(futureGoldRate),
                    targetWeight: Math.round(targetWeight * 100) / 100,
                    futureTargetCorpus: Math.round(futureTargetCorpus),
                    requiredMonthlySip: Math.round(requiredMonthlySip),
                    totalInvested: Math.round(totalInvested),
                    gainFromAppreciation: Math.round(gainFromAppreciation),
                };
            },

            bestCurrentDeal() {
                if (!this.allProducts.length) return null;
                const valid = this.allProducts.filter((p) => {
                    const ppg = numeric(p.price_per_gram);
                    const disc = this.getProductDiscountPercent(p);
                    const wt = numeric(p.weight_grams);
                    const title = (p.title || '').toLowerCase();
                    const isOutOfStock = p.in_stock === false || p.stock_status === 'OUT_OF_STOCK' || p.is_available === false || title.includes('out of stock') || title.includes('sold out');
                    // Real gold listing criteria: valid stock, >0.3g weight, realistic gold price per gram (>= ₹3000/g) and sane discount (<40%)
                    return !isOutOfStock && ppg >= 3000 && wt >= 0.3 && disc < 40 && disc > -60;
                });
                if (!valid.length) return null;
                // Highest discount_percent == lowest premium over today's rate
                return [...valid].sort((a, b) => this.getProductDiscountPercent(b) - this.getProductDiscountPercent(a))[0];
            },

            favoriteProducts() {
                return this.allProducts.filter((product) => this.favorites.includes(product.url));
            },

            currentSourceDistribution() {
                const distribution = {};
                this.allProducts.forEach((product) => {
                    const source = product.source || 'Unknown';
                    distribution[source] = (distribution[source] || 0) + 1;
                });
                return distribution;
            },

            sortedDealerRates() {
                if (!this.dealerRates) return [];
                const keys = ['bhima', 'kalyan', 'tanishq', 'mmtc', 'josalukkas', 'joyalukkas', 'malabar'];
                const cardConfigs = {
                    kalyan: {
                        brand: 'Kalyan Jewellers',
                        card_class: 'kalyan-card',
                        title: 'Kalyan Jewellers Rates',
                        tag: 'OFFICIAL BOARD RATE',
                        badge_bg: 'rgba(197, 160, 89, 0.15)',
                        badge_color: 'var(--gold-primary)',
                        tag_bg: 'rgba(197, 160, 89, 0.12)',
                        tag_color: 'var(--gold-primary)',
                        tag_border: 'rgba(197, 160, 89, 0.25)',
                        icon: 'fa-solid fa-gem',
                        filter_source: '',
                        site_label: 'Kalyan Site'
                    },
                    joyalukkas: {
                        brand: 'Joyalukkas',
                        card_class: 'joyalukkas-card',
                        title: 'Joyalukkas Rates',
                        tag: 'OFFICIAL BOARD RATE',
                        badge_bg: 'rgba(198, 40, 40, 0.15)',
                        badge_color: '#c62828',
                        tag_bg: 'rgba(198, 40, 40, 0.12)',
                        tag_color: '#c62828',
                        tag_border: 'rgba(198, 40, 40, 0.25)',
                        icon: 'fa-solid fa-crown',
                        filter_source: 'Joyalukkas',
                        site_label: 'Joyalukkas Site'
                    },
                    malabar: {
                        brand: 'Malabar Gold',
                        card_class: 'malabar-card',
                        title: 'Malabar Gold Rates',
                        tag: 'OFFICIAL BOARD RATE',
                        badge_bg: 'rgba(183, 28, 28, 0.15)',
                        badge_color: '#b71c1c',
                        tag_bg: 'rgba(183, 28, 28, 0.12)',
                        tag_color: '#b71c1c',
                        tag_border: 'rgba(183, 28, 28, 0.25)',
                        icon: 'fa-solid fa-coins',
                        filter_source: 'Malabar Gold',
                        site_label: 'Malabar Site'
                    },
                    josalukkas: {
                        brand: 'Jos Alukkas',
                        card_class: 'josalukkas-card',
                        title: 'Jos Alukkas Rates',
                        tag: 'OFFICIAL BOARD RATE',
                        badge_bg: 'rgba(230, 81, 0, 0.15)',
                        badge_color: '#e65100',
                        tag_bg: 'rgba(230, 81, 0, 0.12)',
                        tag_color: '#e65100',
                        tag_border: 'rgba(230, 81, 0, 0.25)',
                        icon: 'fa-solid fa-gem',
                        filter_source: 'Jos Alukkas',
                        site_label: 'Jos Alukkas Site'
                    },
                    tanishq: {
                        brand: 'Tanishq (Titan)',
                        card_class: 'tanishq-card',
                        title: 'Tanishq Live Rates',
                        tag: 'TATA GOLD RATE',
                        badge_bg: 'rgba(216, 27, 96, 0.15)',
                        badge_color: '#d81b60',
                        tag_bg: 'rgba(216, 27, 96, 0.12)',
                        tag_color: '#d81b60',
                        tag_border: 'rgba(216, 27, 96, 0.25)',
                        icon: 'fa-solid fa-gem',
                        filter_source: 'Tanishq',
                        site_label: 'Tanishq Site'
                    },
                    mmtc: {
                        brand: 'MMTC-PAMP',
                        card_class: 'mmtc-card',
                        title: 'MMTC-PAMP Live Rates',
                        tag: 'LBMA REFINERY RATE',
                        badge_bg: 'rgba(197, 160, 89, 0.15)',
                        badge_color: 'var(--gold-primary)',
                        tag_bg: 'rgba(197, 160, 89, 0.12)',
                        tag_color: 'var(--gold-primary)',
                        tag_border: 'rgba(197, 160, 89, 0.25)',
                        icon: 'fa-solid fa-building-columns',
                        filter_source: 'MMTC-PAMP',
                        site_label: 'MMTC Site'
                    },
                    bhima: {
                        brand: 'Bhima Gold',
                        card_class: 'bhima-card',
                        title: 'Bhima Gold Live Rates',
                        tag: 'OFFICIAL DEALER RATE',
                        badge_bg: 'rgba(197, 160, 89, 0.15)',
                        badge_color: 'var(--gold-primary)',
                        tag_bg: 'rgba(197, 160, 89, 0.12)',
                        tag_color: 'var(--gold-primary)',
                        tag_border: 'rgba(197, 160, 89, 0.25)',
                        icon: 'fa-solid fa-gem',
                        filter_source: 'Bhima Gold',
                        site_label: 'Shop Bhima'
                    }
                };

                const list = [];
                keys.forEach((key) => {
                    const data = this.dealerRates[key];
                    if (data && cardConfigs[key]) {
                        const live = data.ok === true && !data.outlier;
                        list.push({
                            key,
                            ...cardConfigs[key],
                            data,
                            live,
                            sub_text: data.location ? `${data.location} Official Rate` : (data.tagline || 'Official Online Rate'),
                            // Rank on the pre-GST rate so GST-inclusive quotes (MMTC-PAMP) compare fairly
                            rate_24k: live ? numeric(data.rate_24k_ex_gst || data.rate_24k_per_g) : Infinity
                        });
                    }
                });

                // Sort LOW TO HIGH by 24K per gram rate; unavailable dealers go last
                list.sort((a, b) => a.rate_24k - b.rate_24k);

                // Assign Rank (#1 Lowest Rate, #2, etc.) to live dealers only
                list.forEach((item, index) => {
                    item.rank = item.live ? index + 1 : null;
                });

                return list;
            },

            lowestDealerRate() {
                const live = (this.sortedDealerRates || []).filter((item) => item.live);
                return live.length ? live[0] : null;
            },

            benchmarkIsStale() {
                return Boolean(this.benchmarkInfo && (this.benchmarkInfo.stale || !this.benchmarkInfo.available));
            },

            benchmarkAgeText() {
                const info = this.benchmarkInfo;
                if (!info || !info.fetched_at) return '';
                return this.formatRelativeTime(info.fetched_at);
            },

            scanTrendSeries() {
                return [...this.scans].slice(0, 10).reverse();
            },
        },

        watch: {
            filters: {
                handler() {
                    this.currentPage = 1;
                },
                deep: true,
            },
            sortBy() {
                this.currentPage = 1;
            },
            sortOrder() {
                this.currentPage = 1;
            },
            itemsPerPage() {
                this.currentPage = 1;
            },
            favorites: {
                handler(value) {
                    localStorage.setItem('goldFavorites', JSON.stringify(value));
                },
                deep: true,
            },
            darkMode(value) {
                localStorage.setItem('goldDarkMode', String(value));
                this.applyTheme();
                this.$nextTick(() => this.renderCharts());
            },
            activeTab() {
                this.$nextTick(() => this.renderCharts());
            },
            allProducts() {
                this.currentPage = 1;
                this.$nextTick(() => this.renderCharts());
            },
            scans() {
                this.$nextTick(() => this.renderCharts());
            },
            sidebarCollapsed(value) {
                localStorage.setItem('goldSidebarCollapsed', String(value));
            },
            commandPaletteOpen(value) {
                if (value) {
                    this.$nextTick(() => {
                        if (this.$refs.paletteInput) {
                            this.$refs.paletteInput.focus();
                        }
                    });
                }
            },
        },

        mounted() {
            this.applyTheme();
            try {
                const savedSites = localStorage.getItem('gold_selected_scan_sites');
                if (savedSites) {
                    const parsed = JSON.parse(savedSites);
                    if (Array.isArray(parsed) && parsed.length > 0) {
                        this.selectedScanSites = parsed;
                    }
                }
            } catch (e) {}
            window.addEventListener('resize', this.handleResize);
            this.initKeyboardShortcuts();
            this.boot();
            this.setupAutoRefresh();
            this.countdownInterval = setInterval(() => {
                this.countdownNow = Date.now();
            }, 1000);
        },

        beforeDestroy() {
            window.removeEventListener('keydown', this.handleKeyDown);
            window.removeEventListener('resize', this.handleResize);
            this.destroyCharts();
            if (this.countdownInterval) {
                clearInterval(this.countdownInterval);
            }
            if (this.scanProgress.pollTimer) {
                clearInterval(this.scanProgress.pollTimer);
            }
        },

        methods: {
            getWhatsAppShareText() {
                const spot24 = this.formatCurrency(this.liveSpotPrice);
                const spot22 = this.formatCurrency(this.karatRates['22']);
                const spot18 = this.formatCurrency(this.karatRates['18']);
                const silver = this.formatCurrency(this.liveSilverPrice);
                const gsr = this.gsrRatio;
                const best = this.bestCurrentDeal;

                let msg = `🪙 *GOLD DEAL FINDER — DAILY LIVE BRIEFING*\n\n`;
                msg += `📊 *Live Benchmark Rates:*\n`;
                msg += `• 24K (999 Pure): ${spot24}/g (₹${Math.round(this.liveSpotPrice * 10).toLocaleString('en-IN')}/10g)\n`;
                msg += `• 22K (916 Hallmark): ${spot22}/g (₹${Math.round(this.karatRates['22'] * 8).toLocaleString('en-IN')}/8g Pavan)\n`;
                msg += `• 18K (750): ${spot18}/g\n`;
                msg += `• Silver (999): ${silver}/g\n\n`;
                msg += `⚖️ *Gold-to-Silver Ratio:* ${gsr}:1 (${this.gsrInsight.badge})\n`;

                if (best) {
                    msg += `\n🏷️ *Lowest premium right now:*\n`;
                    msg += `• ${best.title}\n`;
                    msg += `• Vendor: ${best.source} | Purity: ${best.purity} | ${best.weight_grams}g\n`;
                    msg += `• Price: ${this.formatCurrency(best.selling_price)} (${this.formatPremium(best)}, incl. GST)\n`;
                    msg += `• Link: ${best.url}\n`;
                }

                if (this.nextMuhurat) {
                    msg += `\n✨ *Next Shubh Muhurat:* ${this.nextMuhurat.name} (${this.nextMuhurat.displayDate})\n`;
                }

                msg += `\nRates are jeweller board rates before GST. Compare live prices: ${window.location.origin}`;
                return msg;
            },

            shareOnWhatsApp() {
                const text = encodeURIComponent(this.getWhatsAppShareText());
                window.open(`https://api.whatsapp.com/send?text=${text}`, '_blank');
            },

            copyWhatsAppBriefing() {
                this.copyToClipboard(this.getWhatsAppShareText(), 'Daily Gold Deal Briefing copied to clipboard!');
            },

            getProductShareText(product) {
                if (!product) return this.getWhatsAppShareText();
                const ppg = this.formatCurrency(numeric(product.price_per_gram));
                const price = this.formatCurrency(numeric(product.selling_price));
                const exp = this.formatCurrency(this.getProductExpectedPrice(product));

                let msg = `🪙 *${product.source}: ${product.title}*\n\n`;
                msg += `• Purity: ${product.purity || '-'} | Weight: ${product.weight_grams}g\n`;
                msg += `• Price: *${price}* (${ppg}/g)\n`;
                msg += `• Metal value at today's rate incl. GST: ${exp}\n`;
                msg += `• ${this.formatPremium(product)}\n`;
                msg += `\n🛒 ${product.url}\n`;
                msg += `\nLive rates: 24K @ ${this.formatCurrency(this.liveSpotPrice)}/g | GSR @ ${this.gsrRatio}:1`;
                return msg;
            },

            shareProductOnWhatsApp(product) {
                const text = encodeURIComponent(this.getProductShareText(product));
                window.open(`https://api.whatsapp.com/send?text=${text}`, '_blank');
            },

            copyProductWhatsApp(product) {
                this.copyToClipboard(this.getProductShareText(product), 'Product deal briefing copied!');
            },

            onSortByChange() {
                if (this.sortBy === 'selling_price' || this.sortBy === 'price_per_gram') {
                    this.sortOrder = 'asc';
                } else if (this.sortBy === 'discount_percent' || this.sortBy === 'weight_grams') {
                    this.sortOrder = 'desc';
                }
                this.currentPage = 1;
            },

            toggleSidebar() {
                this.sidebarCollapsed = !this.sidebarCollapsed;
            },

            switchTab(tab) {
                if ((EXPERIMENTAL_TABS.includes(tab) && !this.features.experimental_tools)
                    || (tab === 'vip-plans' && !this.features.subscriptions)) {
                    tab = 'products';
                }
                this.activeTab = tab;
                this.mobileMenuOpen = false;
                this.showFilterDrawer = false;
                this.commandPaletteOpen = false;
                if (tab === 'insights') {
                    this.$nextTick(() => this.renderCharts());
                }
                if (tab === 'buyback' && this.features.experimental_tools) {
                    this.calculateBuyback();
                    this.fetchBuybackRates();
                }
                if (tab === 'sniper' && this.features.experimental_tools) {
                    this.fetchSniperStatus();
                }
            },

            setCalcTab(tab) {
                this.activeCalcTab = tab;
            },

            getPurityKaratNumber(purityStr) {
                const clean = String(purityStr || '').toUpperCase().replace(/\s+/g, '');
                const map = {
                    '24K': '24', '24KT': '24', '24': '24', '999': '24', '9999': '24',
                    '995': '995',
                    '22K': '22', '22KT': '22', '22': '22', '916': '22',
                    '18K': '18', '18KT': '18', '18': '18', '750': '18',
                    '14K': '14', '14KT': '14', '14': '14', '585': '14',
                    '9K': '9', '9KT': '9', '9': '9', '375': '9',
                };
                return map[clean] || '22';
            },

            getKaratRate(karat) {
                if (karat === '995') return Math.round((this.karatRates['24'] || 0) * 0.995 / 0.999);
                return this.karatRates[karat] || this.karatRates['22'];
            },

            getMeltBreakdown(product) {
                const weight = numeric(product.weight_grams);
                const karat = this.getPurityKaratNumber(product.purity);
                const rate = this.getKaratRate(karat);
                const meltValue = Math.round(weight * rate);
                const rawWithGst = Math.round(meltValue * 1.03);
                const sellingPrice = numeric(product.selling_price);
                const makingMarkup = Math.round(Math.max(0, sellingPrice - rawWithGst));
                const makingPercent = meltValue > 0 ? Math.round((makingMarkup / meltValue) * 100 * 10) / 10 : 0;

                return {
                    karat,
                    meltValue,
                    rawWithGst,
                    makingMarkup,
                    makingPercent,
                };
            },

            openProductInCalculator(product) {
                if (!product) return;
                const karat = this.getPurityKaratNumber(product.purity) === '995' ? '24' : this.getPurityKaratNumber(product.purity);
                this.calcBill.weight = numeric(product.weight_grams, 10);
                this.calcBill.unit = 'gram';
                this.calcBill.karat = karat;
                this.calcBill.discountPerGram = 0;
                this.calcBill.includeGst = true;

                // Estimate making %
                const melt = this.getMeltBreakdown(product);
                this.calcBill.makingPercent = melt.makingPercent > 0 ? melt.makingPercent : 8;

                this.switchTab('calculators');
                this.activeCalcTab = 'bill';
                this.notify(`Loaded "${product.title.slice(0, 30)}..." into Jewelry Bill Calculator`, 'info');
            },

            getProductBenchmarkRate(product) {
                if (!product) return this.liveSpotPrice;
                return this.getKaratRate(this.getPurityKaratNumber(product.purity)) || this.liveSpotPrice;
            },

            // Metal value at today's benchmark INCLUDING 3% GST (what a 0%-premium listing costs).
            // Prefer the server's value, which uses the same formula.
            getProductExpectedPrice(product) {
                if (!product) return 0;
                const serverValue = numeric(product.expected_price);
                if (serverValue > 0) return Math.round(serverValue);
                const wt = numeric(product.weight_grams);
                const rate = this.getProductBenchmarkRate(product);
                if (wt > 0 && rate > 0) {
                    return Math.round(wt * rate * GST_MULTIPLIER);
                }
                return 0;
            },

            getProductSavingsRupees(product) {
                if (!product) return 0;
                return this.getProductExpectedPrice(product) - numeric(product.selling_price);
            },

            getProductDiscountPercent(product) {
                if (!product) return 0;
                const exp = this.getProductExpectedPrice(product);
                const sell = numeric(product.selling_price);
                if (exp > 0 && sell > 0) {
                    return Math.round(((exp - sell) / exp) * 10000) / 100;
                }
                return numeric(product.discount_percent);
            },

            getProductSavingsFormatted(product) {
                const diff = this.getProductSavingsRupees(product);
                if (diff >= 0) {
                    return `₹${Math.round(diff).toLocaleString('en-IN')} below today's rate`;
                }
                return `₹${Math.abs(Math.round(diff)).toLocaleString('en-IN')} over today's rate`;
            },

            // Premium over today's benchmark incl. GST (positive = costs more than metal value)
            getProductPremiumPercent(product) {
                return Math.round(-this.getProductDiscountPercent(product) * 100) / 100;
            },

            formatPremium(product) {
                const premium = this.getProductPremiumPercent(product);
                if (premium <= 0) {
                    return `${Math.abs(premium).toFixed(1)}% below rate`;
                }
                return `+${premium.toFixed(1)}% over rate`;
            },

            premiumColor(product) {
                const premium = this.getProductPremiumPercent(product);
                if (premium <= 0) return 'var(--success)';
                if (premium <= 5) return 'var(--text-primary)';
                return 'var(--text-secondary)';
            },

            formatRelativeTime(iso) {
                const t = new Date(iso).getTime();
                if (!Number.isFinite(t)) return '';
                const mins = Math.max(0, Math.round((Date.now() - t) / 60000));
                if (mins < 1) return 'just now';
                if (mins < 60) return `${mins} min ago`;
                const hours = Math.round(mins / 60);
                if (hours < 48) return `${hours} h ago`;
                return `${Math.round(hours / 24)} days ago`;
            },

            getSavingsRupees(product) {
                return this.getProductSavingsRupees(product);
            },

            getSavingsRupeesFormatted(product) {
                return this.getProductSavingsFormatted(product);
            },

            // Only listings at or below today's rate (incl. GST) are flagged
            isTopTierDeal(product) {
                return this.getProductDiscountPercent(product) >= 0;
            },

            runScanCommand() {
                this.commandPaletteOpen = false;
                this.startNewScan();
            },

            async loadPublicConfig() {
                try {
                    const response = await axios.get('/api/v1/config');
                    this.features = Object.assign({}, this.features, (response.data && response.data.features) || {});
                } catch (e) {
                    // keep safe defaults (everything optional disabled)
                }
            },

            async initAdminMode() {
                const hash = (window.location.hash || '').toLowerCase();
                if (hash === '#admin-logout') {
                    localStorage.removeItem('goldAdminToken');
                    this.isAdmin = false;
                    history.replaceState(null, '', window.location.pathname);
                    return;
                }
                if (hash === '#admin' && !getAdminToken()) {
                    const token = window.prompt('Admin token');
                    if (token) localStorage.setItem('goldAdminToken', token.trim());
                    history.replaceState(null, '', window.location.pathname);
                }
                if (!getAdminToken()) {
                    this.isAdmin = false;
                    return;
                }
                try {
                    await axios.get('/api/v1/admin/verify');
                    this.isAdmin = true;
                } catch (e) {
                    localStorage.removeItem('goldAdminToken');
                    this.isAdmin = false;
                    this.showNotification('error', 'Admin token rejected.');
                }
            },

            async boot() {
                this.loading = true;
                this.bootError = '';
                await Promise.all([this.loadPublicConfig(), this.initAdminMode()]);
                if (this.isAdmin) this.checkInitialScanStatus();
                try {
                    await this.refreshDashboardData({ preserveSelection: false });
                } catch (error) {
                    this.bootError = this.getErrorMessage(error, 'Unable to load the dashboard.');
                } finally {
                    this.loading = false;
                }
            },

            async refreshDashboardData({ preserveSelection = true, clearCache = false } = {}) {
                const selectedScanId = preserveSelection ? this.selectedScanId : null;
                const selectedScanIsLatest = preserveSelection ? this.selectedScanIsLatest : true;

                if (clearCache && this.isAdmin) {
                    await axios.post('/api/v1/cache/clear').catch(() => {});
                }

                const tasks = [
                    this.fetchScans(),
                    this.fetchSummaryStats(),
                    this.fetchSpotPrice(),
                    this.fetchDealerRates(),
                    this.fetchTimeline(),
                    this.fetchSGBScreener(),
                    this.fetchCardCatalog(),
                ];
                if (this.features.subscriptions) {
                    tasks.push(this.fetchSaaSSubscriptions());
                }
                if (this.features.experimental_tools) {
                    tasks.push(this.fetchArbitrageRadar(), this.calculateBuyback(), this.fetchBuybackRates(), this.fetchSniperStatus());
                }
                if (!selectedScanId || selectedScanIsLatest) {
                    tasks.push(this.loadScanDetails('latest_scan', { isLatest: true, silent: true }));
                }
                await Promise.all(tasks);

                if (selectedScanId && !selectedScanIsLatest && this.scans.some((scan) => scan.scan_id === selectedScanId)) {
                    await this.loadScanDetails(selectedScanId, { keepTab: true, silent: true });
                }
            },

            async fetchScans() {
                const response = await axios.get('/api/v1/historical/scans?limit=30');
                this.scans = safeArray(response.data);
                if (this.scans.length) {
                    this.latestScanId = this.scans[0].scan_id;
                    this.latestScanTimestamp = this.scans[0].timestamp;
                } else {
                    this.latestScanId = null;
                    this.latestScanTimestamp = null;
                }
            },

            async fetchSummaryStats() {
                const response = await axios.get('/api/v1/stats/summary');
                this.summaryStats = response.data || { live: {}, historical: {} };
                if (this.summaryStats.last_fetched_at) {
                    this.lastFetchedAt = this.summaryStats.last_fetched_at;
                }
            },

            async fetchSpotPrice() {
                const response = await axios.get('/api/v1/spot-price');
                this.spotPrice = response.data || null;
            },

            async fetchDealerRates() {
                try {
                    const response = await axios.get('/api/v1/dealer-rates');
                    this.dealerRates = response.data || null;
                } catch (err) {
                    console.error('Failed to fetch dealer rates', err);
                }
            },

            async fetchTimeline() {
                const response = await axios.get('/api/v1/historical/timeline?days=30');
                this.timeline = response.data || { timeline: {}, total_scans: 0, total_products: 0 };
            },

            async loadLatestScan({ silent = false } = {}) {
                if (!this.scans.length) {
                    this.allProducts = [];
                    this.selectedScanId = null;
                    this.selectedScanTimestamp = null;
                    this.selectedScanIsLatest = true;
                    this.latestScanId = null;
                    this.latestScanTimestamp = null;
                    return;
                }
                await this.loadScanDetails(this.scans[0].scan_id, { isLatest: true, silent });
            },

            async loadScanDetails(scanId, { isLatest = false, keepTab = false, silent = false } = {}) {
                this.loadingProducts = true;
                if (!silent) {
                    this.bootError = '';
                }
                try {
                    const response = await axios.get(`/api/v1/historical/scan/${scanId}`);
                    const scanData = response.data || {};
                    this.allProducts = safeArray(scanData.products);
                    this.benchmarkInfo = scanData.benchmark || this.benchmarkInfo;
                    this.selectedScanId = scanData.scan_id || scanId;
                    if (scanData.last_fetched_at) {
                        this.lastFetchedAt = scanData.last_fetched_at;
                    }
                    this.selectedScanTimestamp = scanData.timestamp || null;
                    this.selectedScanIsLatest = Boolean(isLatest || this.latestScanId === this.selectedScanId);
                    if (!keepTab) {
                        this.activeTab = 'products';
                    }
                    this.mobileMenuOpen = false;
                    this.showFilterDrawer = false;
                    if (!silent) {
                        this.showNotification('info', this.selectedScanIsLatest ? 'Loaded latest scan dataset.' : `Loaded archived scan ${scanId}.`);
                    }
                } catch (error) {
                    const message = this.getErrorMessage(error, 'Unable to load scan details.');
                    this.bootError = message;
                    this.showNotification('error', message);
                } finally {
                    this.loadingProducts = false;
                }
            },

            async returnToLatest() {
                await this.loadLatestScan();
            },

            async refreshData() {
                this.refreshing = true;
                this.bootError = '';
                try {
                    await this.refreshDashboardData({ preserveSelection: true, clearCache: true });
                    this.showNotification('success', 'Dashboard refreshed successfully.');
                } catch (error) {
                    this.showNotification('error', this.getErrorMessage(error, 'Refresh failed.'));
                } finally {
                    this.refreshing = false;
                }
            },

            openScanModal() {
                if (this.scanning || this.scanProgress.is_running) {
                    this.maximizeScanModal();
                } else {
                    this.showScanConfigModal = true;
                }
            },

            openScanConfig() {
                if (this.scanning || this.scanProgress.is_running) {
                    this.showNotification('info', 'Scan is currently in progress.');
                    this.maximizeScanModal();
                } else {
                    this.showScanConfigModal = true;
                }
            },

            selectDefaultScanSites() {
                this.selectedScanSites = ['joyalukkas', 'ajio', 'myntra', 'candere', 'tanishq', 'mmtc', 'josalukkas', 'malabar', 'shopsy', 'flipkart', 'amazon', 'tatacliq'];
                this.saveSelectedScanSites();
            },

            selectAllScanSites() {
                this.selectedScanSites = this.availableScanSites.map(s => s.key);
                this.saveSelectedScanSites();
            },

            deselectAllScanSites() {
                this.selectedScanSites = [];
                this.saveSelectedScanSites();
            },

            toggleScanSite(key) {
                const idx = this.selectedScanSites.indexOf(key);
                if (idx > -1) {
                    this.selectedScanSites.splice(idx, 1);
                } else {
                    this.selectedScanSites.push(key);
                }
                this.saveSelectedScanSites();
            },

            isScanSiteSelected(key) {
                return this.selectedScanSites.includes(key);
            },

            saveSelectedScanSites() {
                try {
                    localStorage.setItem('gold_selected_scan_sites', JSON.stringify(this.selectedScanSites));
                } catch (e) {}
            },

            getEstimatedScanTime() {
                if (this.selectedScanSites.includes('bhima')) {
                    return 60;
                }
                return Math.max(8, this.selectedScanSites.length * 2);
            },

            async startNewScan(siteKeys) {
                const defaultSites = ['joyalukkas', 'ajio', 'myntra', 'candere', 'tanishq', 'mmtc', 'josalukkas', 'malabar', 'shopsy', 'flipkart', 'amazon', 'tatacliq'];
                const sitesToScrape = (Array.isArray(siteKeys) && siteKeys.length > 0)
                    ? siteKeys
                    : (this.selectedScanSites.length > 0 ? this.selectedScanSites : defaultSites);

                this.showScanConfigModal = false;
                this.scanProgress.active = true;
                this.scanProgress.minimized = false;
                this.scanProgress.status = 'running';
                this.scanProgress.is_running = true;
                this.scanProgress.progress_percent = 5;
                this.scanProgress.current_site = 'Initiating scan for ' + sitesToScrape.length + ' stores...';
                this.scanning = true;

                try {
                    const response = await axios.post('/api/v1/scan', { sites: sitesToScrape });
                    if (response.data && response.data.progress) {
                        this.updateScanProgressState(response.data.progress);
                    }
                    this.startScanPolling();
                } catch (error) {
                    console.error('Scan trigger error', error);
                    this.startScanPolling();
                }
            },

            startScanPolling() {
                if (this.scanProgress.pollTimer) {
                    clearInterval(this.scanProgress.pollTimer);
                }
                this.scanProgress.pollTimer = setInterval(async () => {
                    await this.pollScanStatus();
                }, 850);
            },

            async pollScanStatus() {
                try {
                    const response = await axios.get('/api/v1/scan/status');
                    const data = response.data;
                    const prevStatus = this.scanProgress.status;
                    this.updateScanProgressState(data);

                    if (data.status === 'completed' && prevStatus === 'running') {
                        clearInterval(this.scanProgress.pollTimer);
                        this.scanProgress.pollTimer = null;
                        this.scanning = false;
                        this.showNotification('success', `Scan complete! Found ${data.total_products || 0} products.`);
                        await this.refreshDashboardData({ preserveSelection: false, clearCache: true });
                        await this.loadLatestScan({ silent: true });
                    } else if (data.status === 'error' && prevStatus === 'running') {
                        clearInterval(this.scanProgress.pollTimer);
                        this.scanProgress.pollTimer = null;
                        this.scanning = false;
                        this.showNotification('error', `Scan error: ${data.error_message || 'Scan failed'}`);
                    }
                } catch (err) {
                    console.error('Polling status error', err);
                }
            },

            updateScanProgressState(data) {
                if (!data) return;
                this.scanProgress.status = data.status || 'idle';
                this.scanProgress.is_running = Boolean(data.is_running);
                this.scanProgress.scan_id = data.scan_id || this.scanProgress.scan_id;
                this.scanProgress.started_at = data.started_at;
                this.scanProgress.completed_at = data.completed_at;
                this.scanProgress.elapsed_seconds = data.elapsed_seconds || 0;
                this.scanProgress.progress_percent = data.progress_percent || 0;
                this.scanProgress.total_products = data.total_products || 0;
                this.scanProgress.current_site = data.current_site || '';
                this.scanProgress.error_message = data.error_message;
                this.scanProgress.sites = safeArray(data.sites);
                this.scanProgress.logs = safeArray(data.logs);
                this.scanning = (data.status === 'running');
            },

            minimizeScanModal() {
                this.scanProgress.minimized = true;
                this.showNotification('info', 'Scan minimized. Running in background.');
            },

            maximizeScanModal() {
                this.scanProgress.minimized = false;
                this.scanProgress.active = true;
            },

            closeScanModal() {
                if (this.scanProgress.is_running) {
                    this.minimizeScanModal();
                } else {
                    this.scanProgress.active = false;
                    this.scanProgress.minimized = false;
                }
            },

            async cancelActiveScan() {
                try {
                    await axios.post('/api/v1/scan/cancel');
                    if (this.scanProgress.pollTimer) {
                        clearInterval(this.scanProgress.pollTimer);
                        this.scanProgress.pollTimer = null;
                    }
                    this.scanProgress.status = 'idle';
                    this.scanProgress.is_running = false;
                    this.scanning = false;
                    this.showNotification('info', 'Scan reset.');
                } catch (e) {
                    console.error('Cancel scan error', e);
                }
            },

            async checkInitialScanStatus() {
                try {
                    const response = await axios.get('/api/v1/scan/status');
                    if (response.data && response.data.is_running) {
                        this.updateScanProgressState(response.data);
                        this.scanProgress.active = true;
                        this.scanProgress.minimized = true; // start minimized if already running
                        this.startScanPolling();
                    }
                } catch (e) {
                    // silently ignore on boot
                }
            },

            async checkForNewScan() {
                try {
                    const response = await axios.get('/api/v1/historical/scans?limit=1');
                    const latest = safeArray(response.data)[0];
                    if (latest && latest.scan_id !== this.latestScanId) {
                        this.showNotification('info', 'New scan detected. Updating dashboard.');
                        await this.refreshDashboardData({ preserveSelection: true, clearCache: false });
                    }
                } catch (error) {
                    console.error('Scan polling failed', error);
                }
            },

            handleResize() {
                this.windowWidth = window.innerWidth;
                if (this.isDesktop) {
                    this.showFilterDrawer = false;
                    this.mobileMenuOpen = false;
                }
            },

            exportData() {
                const rows = this.sortedProducts;
                const fileBase = this.selectedScanId ? `gold-deals-${this.selectedScanId}` : 'gold-deals';
                if (this.exportFormat === 'json') {
                    this.downloadBlob(JSON.stringify(rows, null, 2), `${fileBase}.json`, 'application/json');
                } else {
                    const headers = ['Source', 'Brand', 'Title', 'Purity', 'Weight (g)', 'Price', 'Metal value incl GST', 'Difference (INR)', 'Premium %', 'Price/g', 'URL'];
                    const csvRows = rows.map((product) => [
                        product.source,
                        product.brand,
                        String(product.title || '').replace(/,/g, ';'),
                        product.purity,
                        numeric(product.weight_grams),
                        numeric(product.selling_price),
                        this.getProductExpectedPrice(product),
                        this.getProductSavingsRupees(product),
                        this.getProductPremiumPercent(product),
                        numeric(product.price_per_gram),
                        product.url,
                    ]);
                    const csv = [headers, ...csvRows].map((row) => row.join(',')).join('\n');
                    this.downloadBlob(csv, `${fileBase}.csv`, 'text/csv;charset=utf-8');
                }
                this.showExportModal = false;
                this.showNotification('success', 'Export complete.');
            },

            downloadBlob(content, filename, mimeType) {
                const blob = new Blob([content], { type: mimeType });
                const url = URL.createObjectURL(blob);
                const link = document.createElement('a');
                link.href = url;
                link.download = filename;
                link.click();
                URL.revokeObjectURL(url);
            },

            resetFilters() {
                this.filters = cloneFilters();
                this.showNotification('info', 'Filters reset to default.');
            },

            toggleFavorite(product) {
                const index = this.favorites.indexOf(product.url);
                if (index === -1) {
                    this.favorites.push(product.url);
                    this.showNotification('success', 'Saved to shortlist.');
                } else {
                    this.favorites.splice(index, 1);
                    this.showNotification('info', 'Removed from shortlist.');
                }
            },

            isFavorite(product) {
                return this.favorites.includes(product.url);
            },

            closeAllPanels() {
                this.mobileMenuOpen = false;
                this.showFilterDrawer = false;
                this.commandPaletteOpen = false;
                this.showScanModal = false;
                this.showExportModal = false;
                this.showFavoritesModal = false;
                this.showSourcesInfo = false;
                this.selectedProduct = null;
            },

            copyToClipboard(text, successMessage = 'Copied.') {
                if (!text) return;
                navigator.clipboard.writeText(text);
                this.showNotification('success', successMessage);
            },

            handleImageError(event) {
                event.target.src = 'https://placehold.co/400x400/faf8f5/c5a059?text=Gold+Deal';
            },

            focusSearch() {
                const element = document.getElementById('search-input');
                if (element) {
                    element.focus();
                    element.select();
                }
            },

            goToPage(page) {
                if (page < 1 || page > this.totalPages) return;
                this.currentPage = page;
            },

            nextPage() {
                this.goToPage(this.currentPage + 1);
            },

            prevPage() {
                this.goToPage(this.currentPage - 1);
            },

            formatCurrency(value) {
                return `₹${numeric(value).toLocaleString('en-IN', { maximumFractionDigits: 0 })}`;
            },

            formatNumber(value) {
                return numeric(value).toLocaleString('en-IN', { maximumFractionDigits: 2 });
            },

            formatWeight(value) {
                const amount = numeric(value);
                if (amount >= 1000) {
                    return `${(amount / 1000).toFixed(2)} kg`;
                }
                return `${amount} g`;
            },

            formatPercent(value) {
                const amount = numeric(value);
                return `${amount > 0 ? '+' : ''}${amount.toFixed(1)}%`;
            },

            parseUtcAwareDate(value) {
                if (typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/.test(value) && !value.endsWith('Z') && !/[+-]\d{2}:\d{2}$/.test(value)) {
                    return new Date(value + 'Z');
                }
                return new Date(value);
            },

            formatDateTime(value) {
                if (!value) return 'Unknown time';
                return this.parseUtcAwareDate(value).toLocaleString('en-IN', {
                    day: '2-digit',
                    month: 'short',
                    year: 'numeric',
                    hour: '2-digit',
                    minute: '2-digit',
                });
            },

            formatDate(value) {
                if (!value) return 'Unknown';
                return this.parseUtcAwareDate(value).toLocaleDateString('en-IN', {
                    day: '2-digit',
                    month: 'short',
                });
            },

            getErrorMessage(error, fallback) {
                return (
                    error?.response?.data?.detail?.message ||
                    error?.response?.data?.detail ||
                    error?.message ||
                    fallback
                );
            },

            showNotification(type, message, duration = 3200) {
                const id = this.notificationId + 1;
                this.notificationId = id;
                this.notifications.push({ id, type, message });
                window.setTimeout(() => {
                    this.notifications = this.notifications.filter((notification) => notification.id !== id);
                }, duration);
            },

            notificationClass(type) {
                if (type === 'error') return 'toast toast-error';
                if (type === 'success') return 'toast toast-success';
                return 'toast toast-info';
            },

            setupAutoRefresh() {
                window.setInterval(() => this.fetchSpotPrice().catch(() => {}), 15 * 60 * 1000);
                window.setInterval(() => this.checkForNewScan(), 15 * 60 * 1000);
            },

            applyTheme() {
                document.documentElement.classList.toggle('dark', this.darkMode);
            },

            toggleTheme() {
                this.darkMode = !this.darkMode;
            },

            initKeyboardShortcuts() {
                window.addEventListener('keydown', this.handleKeyDown);
            },

            handleKeyDown(event) {
                if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
                    event.preventDefault();
                    this.commandPaletteOpen = !this.commandPaletteOpen;
                }
                if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'f') {
                    event.preventDefault();
                    this.focusSearch();
                }
                if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'r') {
                    event.preventDefault();
                    this.refreshData();
                }
                if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'd') {
                    event.preventDefault();
                    this.toggleTheme();
                }
                if (event.key === 'Escape') {
                    this.closeAllPanels();
                }
            },

            destroyCharts() {
                if (this.distributionChart) {
                    this.distributionChart.destroy();
                    this.distributionChart = null;
                }
                if (this.scanTrendChart) {
                    this.scanTrendChart.destroy();
                    this.scanTrendChart = null;
                }
            },

            renderCharts() {
                if (typeof Chart === 'undefined') return;
                this.renderDistributionChart();
                this.renderScanTrendChart();
            },

            renderDistributionChart() {
                const canvas = document.getElementById('distributionChart');
                if (!canvas) return;
                if (this.distributionChart) {
                    this.distributionChart.destroy();
                }
                const labels = Object.keys(this.currentSourceDistribution);
                const data = Object.values(this.currentSourceDistribution);
                if (!labels.length) return;
                this.distributionChart = new Chart(canvas.getContext('2d'), {
                    type: 'doughnut',
                    data: {
                        labels,
                        datasets: [{
                            data,
                            backgroundColor: ['#c5a059', '#8f6a20', '#3d6a80', '#7a3f29', '#5b7f58'],
                            borderWidth: 0,
                        }],
                    },
                    options: {
                        responsive: true,
                        maintainAspectRatio: false,
                        plugins: {
                            legend: {
                                labels: {
                                    color: this.darkMode ? '#f0f2f5' : '#1a1a1a',
                                    font: { family: 'Plus Jakarta Sans', size: 12 }
                                },
                            },
                        },
                    },
                });
            },

            renderScanTrendChart() {
                const canvas = document.getElementById('scanTrendChart');
                if (!canvas) return;
                if (this.scanTrendChart) {
                    this.scanTrendChart.destroy();
                }
                if (!this.scanTrendSeries.length) return;
                this.scanTrendChart = new Chart(canvas.getContext('2d'), {
                    type: 'line',
                    data: {
                        labels: this.scanTrendSeries.map((scan) => this.formatDate(scan.timestamp)),
                        datasets: [
                            {
                                label: 'Total Products',
                                data: this.scanTrendSeries.map((scan) => numeric(scan.total_products)),
                                borderColor: '#c5a059',
                                backgroundColor: 'rgba(197, 160, 89, 0.15)',
                                fill: true,
                                tension: 0.35,
                            },
                            {
                                label: 'At/Below Rate',
                                data: this.scanTrendSeries.map((scan) => numeric(scan.good_deals)),
                                borderColor: '#15803d',
                                backgroundColor: 'rgba(21, 128, 61, 0.1)',
                                fill: true,
                                tension: 0.35,
                            },
                        ],
                    },
                    options: {
                        responsive: true,
                        maintainAspectRatio: false,
                        plugins: {
                            legend: {
                                labels: {
                                    color: this.darkMode ? '#f0f2f5' : '#1a1a1a',
                                    font: { family: 'Plus Jakarta Sans', size: 12 }
                                },
                            },
                        },
                        scales: {
                            x: {
                                ticks: { color: this.darkMode ? '#9ca3af' : '#5e5953' },
                                grid: { color: this.darkMode ? 'rgba(255,255,255,0.06)' : 'rgba(0,0,0,0.05)' },
                            },
                            y: {
                                ticks: { color: this.darkMode ? '#9ca3af' : '#5e5953' },
                                grid: { color: this.darkMode ? 'rgba(255,255,255,0.06)' : 'rgba(0,0,0,0.05)' },
                            },
                        },
                    },
                });
            },

            // ==========================================
            // SAAS MONETIZATION & ARBITRAGE METHODS
            // ==========================================
            async fetchSaaSSubscriptions() {
                try {
                    const res = await axios.get('/api/v1/subscription/plans');
                    if (res.data && res.data.plans) {
                        this.proPlans = res.data.plans;
                    }
                    const profRes = await axios.get('/api/v1/user/profile');
                    if (profRes.data) {
                        this.userTier = profRes.data.user?.current_tier || 'FREE';
                        this.userIsPro = profRes.data.is_pro || false;
                        if (profRes.data.cards && profRes.data.cards.length) {
                            this.userSelectedCards = profRes.data.cards;
                        }
                    }
                } catch (e) {
                    console.error('Error fetching subscription data:', e);
                }
            },

            async fetchArbitrageRadar() {
                try {
                    const res = await axios.get('/api/v1/arbitrage/sub-spot');
                    if (res.data) {
                        this.subSpotDeals = safeArray(res.data.sub_spot_deals);
                        this.lowMakingDeals = safeArray(res.data.low_making_deals);
                        this.arbitrageStats = {
                            totalProfit: res.data.total_potential_arbitrage_inr || 0,
                            subSpotCount: res.data.sub_spot_count || 0,
                            lowMakingCount: res.data.low_making_count || 0,
                        };
                    }
                } catch (e) {
                    console.error('Error fetching arbitrage radar:', e);
                }
            },

            async fetchSGBScreener(forceRefresh = false) {
                this.sgbLoading = true;
                try {
                    const refreshParam = forceRefresh === true ? '&refresh=true' : '';
                    const res = await axios.get(`/api/v1/sgb/screener?min_discount=${this.sgbMinDiscount}${refreshParam}`);
                    if (res.data && res.data.tranches) {
                        this.sgbTranches = res.data.tranches;
                        this.topSgbTranche = res.data.top_discount_tranche || null;
                        this.sgbLastFetchedAt = res.data.last_fetched_at || null;
                        this.sgbNseTimestamp = res.data.nse_timestamp || null;
                        this.sgbDataSource = res.data.data_source || 'NSE India Live';
                    }
                    if (forceRefresh === true) {
                        this.showNotification('Live SGB market data refreshed', 'success');
                    }
                } catch (e) {
                    console.error('Error fetching SGB screener:', e);
                } finally {
                    this.sgbLoading = false;
                }
            },

            async fetchCardCatalog() {
                try {
                    const res = await axios.get('/api/v1/cards/catalog');
                    if (res.data && res.data.cards) {
                        this.supportedCards = res.data.cards;
                    }
                } catch (e) {
                    console.error('Error fetching card catalog:', e);
                }
            },

            async runCardOptimization() {
                this.optimizingCard = true;
                try {
                    const payload = {
                        selling_price: numeric(this.cardOptimizerInput.price),
                        weight_grams: numeric(this.cardOptimizerInput.weight),
                        purity: this.cardOptimizerInput.purity,
                        coupon_discount: numeric(this.cardOptimizerInput.coupon),
                        coupon_code: 'AUTO_PROMO',
                        card_ids: this.userSelectedCards
                    };
                    const res = await axios.post('/api/v1/cards/stack', payload);
                    if (res.data && res.data.stack) {
                        this.cardOptimizerResult = res.data.stack;
                    }
                } catch (e) {
                    console.error('Error optimizing cards:', e);
                } finally {
                    this.optimizingCard = false;
                }
            },

            toggleUserCard(cardId) {
                const idx = this.userSelectedCards.indexOf(cardId);
                if (idx > -1) {
                    this.userSelectedCards.splice(idx, 1);
                } else {
                    this.userSelectedCards.push(cardId);
                }
                // Card choices stay in this browser only (there are no user accounts yet)
                localStorage.setItem('goldUserCards', JSON.stringify(this.userSelectedCards));
                if (this.cardOptimizerResult) {
                    this.runCardOptimization();
                }
            },

            openProModal(planId = 'pro_monthly') {
                if (!this.features.subscriptions) return;
                this.selectedPlan = planId;
                this.showProModal = true;
            },

            async upgradePlan(planId) {
                if (!this.features.subscriptions) return;
                try {
                    const res = await axios.post('/api/v1/subscription/upgrade', {
                        user_id: 'user_default',
                        plan_id: planId,
                        payment_ref: 'PAY_' + Date.now()
                    });
                    if (res.data && res.data.status === 'success') {
                        this.userIsPro = true;
                        this.userTier = res.data.subscription.tier;
                        localStorage.setItem('goldUserIsPro', 'true');
                        localStorage.setItem('goldUserTier', this.userTier);
                        this.showProModal = false;
                        alert(`🎉 Welcome to Gold Deal Pro! You are now subscribed to ${planId.toUpperCase()}. Instant sub-second VIP alerts are now unlocked.`);
                    }
                } catch (e) {
                    alert('Error upgrading subscription: ' + (e.response?.data?.detail || e.message));
                }
            },

            // Phase 3: Reverse Arbitrage Buyback & Sniper Methods
            async calculateBuyback() {
                this.buybackLoading = true;
                try {
                    const params = {
                        delivered_cost: numeric(this.buybackInput.deliveredCost),
                        weight: numeric(this.buybackInput.weight),
                        purity: this.buybackInput.purity,
                        item_type: this.buybackInput.itemType,
                        turnover_days: numeric(this.buybackInput.turnoverDays),
                        payment_mode: this.buybackInput.paymentMode
                    };
                    const res = await axios.get('/api/v1/arbitrage/buyback-calculator', { params });
                    if (res.data) {
                        this.buybackResult = res.data;
                    }
                } catch (e) {
                    console.error('Error calculating buyback liquidation:', e);
                } finally {
                    this.buybackLoading = false;
                }
            },

            async fetchBuybackRates() {
                try {
                    const res = await axios.get('/api/v1/arbitrage/sub-spot-buybacks?limit=20');
                    if (res.data) {
                        this.subSpotBuybackDeals = res.data.deals || [];
                        if (res.data.live_rates) {
                            this.buybackLiveRates = res.data.live_rates;
                        }
                    }
                } catch (e) {
                    console.error('Error fetching sub-spot buybacks:', e);
                }
            },

            loadDealIntoBuyback(deal) {
                if (!deal) return;
                const weight = numeric(deal.weight_grams || deal.buyback_evaluation?.weight_grams || 1);
                const purity = deal.purity || deal.buyback_evaluation?.purity || '24K';
                const cost = numeric(deal.effective_net_price || deal.selling_price || 15000);

                this.buybackInput.deliveredCost = cost;
                this.buybackInput.weight = weight;
                this.buybackInput.purity = purity;
                this.calculateBuyback();
                window.scrollTo({ top: 100, behavior: 'smooth' });
            },

            async fetchSniperStatus() {
                try {
                    const res = await axios.get('/api/v1/sniper/status');
                    if (res.data) {
                        this.sniperStatus = res.data;
                        this.sniperWatchList = res.data.skus || [];
                    }
                } catch (e) {
                    console.error('Error fetching sniper status:', e);
                }
            },

            async pollSniperNow() {
                this.sniperPolling = true;
                try {
                    const res = await axios.post('/api/v1/sniper/poll-now');
                    if (res.data) {
                        await this.fetchSniperStatus();
                    }
                } catch (e) {
                    console.error('Error polling sniper:', e);
                } finally {
                    this.sniperPolling = false;
                }
            },

            async sendTestWhatsApp() {
                if (!this.whatsAppTestPhone) {
                    alert('Please enter a valid phone number');
                    return;
                }
                try {
                    const res = await axios.post('/api/v1/alerts/test-whatsapp', {
                        phone: this.whatsAppTestPhone
                    });
                    if (res.data) {
                        this.whatsAppTestStatus = res.data;
                    }
                } catch (e) {
                    alert('Error testing WhatsApp: ' + (e.response?.data?.detail || e.message));
                }
            }
        },
    });
})();
