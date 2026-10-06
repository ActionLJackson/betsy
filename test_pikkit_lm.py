import unittest

from pikkit_lm import lm_fraction_to_pct, oriented_line_movement_fractions, oriented_line_movement_pct


def _event(lm, odds):
    return {"line_movement": lm, "closing_line": [{"key": "full", "odds": odds}]}


class OrientedLineMovementTest(unittest.TestCase):
    def setUp(self):
        # Real shapes from cached responses (Pelicans @ Lakers 2026-01-07; Oilers @ Wild 2026-02-01)
        self.home_dog = _event(
            {
                "moneyline": {"outcome_id": "mlH", "change": 0.498},
                "spread": {"outcome_id": "spH", "change": 0.044},
                "total": {"outcome_id": "tO", "change": -0.271},
            },
            {
                "moneyline": {"home": {"_id": "mlH", "odds": 2.96}, "away": {"_id": "mlA", "odds": 1.437}},
                "spread": {"home": {"_id": "spH", "value": 5.5}, "away": {"_id": "spA", "value": -5.5}},
                "total": {"over": {"_id": "tO", "value": 245.5}, "under": {"_id": "tU", "value": 246.5}},
            },
        )
        self.away_dog = _event(
            {"moneyline": {"outcome_id": "mlA", "change": 0.923}, "spread": {"outcome_id": "spA", "change": 0.404}},
            {
                "moneyline": {"home": {"_id": "mlH", "odds": 1.769}, "away": {"_id": "mlA", "odds": 2.1}},
                "spread": {"home": {"_id": "spH", "value": -1.5}, "away": {"_id": "spA", "value": 1.5}},
            },
        )

    def test_tracked_home_price_lengthening_means_move_toward_away(self):
        sp, tot, ml = oriented_line_movement_pct(self.home_dog)
        self.assertEqual(ml, -49.8)
        self.assertEqual(sp, -4.4)
        # Over price shortened (-27.1%) => total moved toward the Over
        self.assertEqual(tot, 27.1)

    def test_tracked_away_price_lengthening_means_move_toward_home(self):
        sp, tot, ml = oriented_line_movement_pct(self.away_dog)
        self.assertEqual(ml, 92.3)
        self.assertEqual(sp, 40.4)
        self.assertIsNone(tot)

    def test_falls_back_to_underdog_when_outcome_id_missing(self):
        ev = _event(
            {"moneyline": {"change": 0.2}, "spread": {"change": -0.1}, "total": {"change": 0.05}},
            {
                "moneyline": {"home": {"odds": 1.5}, "away": {"odds": 2.6}},
                "spread": {"home": {"value": -4.5}, "away": {"value": 4.5}},
            },
        )
        sp, tot, ml = oriented_line_movement_fractions(ev)
        self.assertAlmostEqual(ml, 0.2)    # away dog tracked, lengthened => toward home
        self.assertAlmostEqual(sp, -0.1)   # away dog shortened => toward away
        self.assertAlmostEqual(tot, -0.05)  # over lengthened => toward under

    def test_unknown_side_and_bad_input(self):
        self.assertEqual(oriented_line_movement_fractions({"line_movement": {"moneyline": {"change": 0.3}}}), (None, None, None))
        self.assertEqual(oriented_line_movement_fractions(None), (None, None, None))
        self.assertIsNone(lm_fraction_to_pct(""))
        self.assertEqual(lm_fraction_to_pct(-0.11), -11.0)
        self.assertEqual(lm_fraction_to_pct(1.5), 150.0)


if __name__ == "__main__":
    unittest.main()
