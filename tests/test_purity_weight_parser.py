import unittest
from gold_scraper import GoldScraper


class TestPurityAndWeightParser(unittest.TestCase):
    def setUp(self):
        self.scraper = GoldScraper()

    def test_real_world_titles(self):
        cases = [
            ("10GG 22KT (916) PMJ Jewels Rose Gold Bar", ("22K", 10.0)),
            ("Bangalore Refinery 1g Gold Bar 24 (9999) K 1 g Gold Bar", ("24K", 1.0)),
            ("Aspect Bullion shopsy_Rose2 24 (999) K 2 g Gold Bar", ("24K", 2.0)),
            ("Kalyan Jewellers 22 Carat 2g Gold Coin", ("22K", 2.0)),
            ("Gold Coin - Embossed Banyan Tree Design | 25mg Gold Weight", ("22K", 0.025)),
            ("MMTC-PAMP MMTC PAMP 1g 24K (999.9+) Purest Rose Gold Oval Coin, 1g Gold Coin", ("24K", 1.0)),
            ("Bangalore Refinery 24kt 999 Purity 3g Gold Pendants - 2g+1g Combo", ("24K", 3.0)),
            ("Bangladeshi Red Gold 10g Rough Coin", (None, None)),
            ("Malabar 22K 916 1gm + 1gm Gold Coin", ("22K", 2.0)),
            ("Joyalukkas 24KT Gold Coin (2gm x 3)", ("24K", 6.0)),
            ("Tanishq - Gold Coin | E-Gift Card | Instant delivery", (None, None)),
            ("Philactibles 24Kt Gold Plated Bitcoin Coin 0.06 g", (None, None)),
        ]
        for title, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(self.scraper.extract_purity_and_weight(title), expected)


if __name__ == "__main__":
    unittest.main()
