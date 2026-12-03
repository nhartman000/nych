"""Canonical modality operator set approved 2026-12-01."""

import unittest

from nych.invariant import _MODALITY_EMOJI_MAP, _extract_modality_operators
from nych.types import Modality

CANONICAL = {
    "\U0001FAF6": Modality.KI,                # 🫶
    "\U0001F64C": Modality.KE,                # 🙌
    "\U0001F440": Modality.VE,                # 👀
    "\U0001F441️": Modality.VI,          # 👁️
    "\U0001F442": Modality.AI,                # 👂
    "\U0001F442\U0001F442": Modality.AE,      # 👂👂
    "\U0001F9E0\U0001F4AD": Modality.REM,     # 🧠💭
    "\U0001F9E0\U0001F5EF": Modality.IMG,     # 🧠🗯
    "\U0001F443": Modality.SME,               # 👃
    "\U0001F445": Modality.TAS,               # 👅
}


class TestCanonicalModalityOperators(unittest.TestCase):
    def test_map_is_exactly_canonical(self):
        self.assertEqual(_MODALITY_EMOJI_MAP, CANONICAL)

    def test_each_symbol_parses_alone(self):
        for glyph, modality in CANONICAL.items():
            with self.subTest(glyph=glyph):
                self.assertEqual(_extract_modality_operators(f"x {glyph} y"),
                                 (modality, [modality.value]))

    def test_longest_match_first(self):
        self.assertEqual(_extract_modality_operators("👂👂")[1], ["AE"])
        self.assertEqual(_extract_modality_operators("🧠🗯 🧠💭")[1], ["IMG", "REM"])

    def test_retired_symbols_are_not_operators(self):
        for old in ("💪", "💪🏼", "👂🏼👂🏼", "🧠", "💭", "🗯️"):
            with self.subTest(old=old):
                self.assertNotIn(_extract_modality_operators(old)[1],
                                 (["KE"], ["REM"], ["IMG"], ["MEN"]))


if __name__ == "__main__":
    unittest.main()
