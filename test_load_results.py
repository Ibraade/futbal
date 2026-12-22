import unittest
from datetime import date

from load_results import derive_season, parse_match_date, parse_numeric, parse_row


class LoadResultsTests(unittest.TestCase):
    def test_season_before_july(self):
        self.assertEqual(derive_season(date(2026, 6, 30)), "2526")

    def test_season_from_july(self):
        self.assertEqual(derive_season(date(2026, 7, 1)), "2627")

    def test_parse_match_date(self):
        self.assertEqual(parse_match_date("22/12/2026"), date(2026, 12, 22))

    def test_parse_missing_numeric_as_none(self):
        self.assertIsNone(parse_numeric(""))

    def test_parse_row_missing_optional_columns_as_none(self):
        parsed = parse_row({"FTHG": "2", "FTAG": "1"})
        self.assertEqual(parsed["home_goals"], 2)
        self.assertEqual(parsed["away_goals"], 1)
        self.assertIsNone(parsed["home_shots"])
        self.assertIsNone(parsed["referee"])


if __name__ == "__main__":
    unittest.main()
