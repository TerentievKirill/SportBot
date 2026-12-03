import unittest

from names import NameAlias, NameAliases, cross_script_equal, normalize_name, transliterated_name


class NameTests(unittest.TestCase):
    def test_case_punctuation_and_latin_accents(self):
        self.assertEqual(normalize_name("  São-Paulo  F.C. "), "sao paulo f c")
        self.assertEqual(normalize_name("Sa\u0303o Paulo F.C"), "sao paulo f c")
        self.assertEqual(normalize_name("КЛУБ—ЁЖ"), "клуб ёж")
        self.assertNotEqual(normalize_name("Край"), normalize_name("Краи"))
        self.assertNotEqual(normalize_name("दिल्ली"), normalize_name("दलल"))

    def test_entity_qualifiers_are_preserved(self):
        self.assertNotEqual(normalize_name("Club"), normalize_name("Club II"))
        self.assertNotEqual(normalize_name("Club U19"), normalize_name("Club U21"))
        self.assertNotEqual(normalize_name("Club"), normalize_name("Club (Women)"))
        self.assertNotEqual(normalize_name("Liga 1"), normalize_name("Liga 2"))

    def test_romanization_is_separate_and_only_exact_across_scripts(self):
        self.assertEqual(transliterated_name("НОРИЛЬСК U19"), "norilsk u19")
        self.assertTrue(cross_script_equal("Norilsk U19", "Норильск U19"))
        self.assertTrue(cross_script_equal("Челси", "Chelsi"))
        self.assertFalse(cross_script_equal("Норилск", "Норильск"))
        self.assertFalse(cross_script_equal("Norilsk", "Norilsk"))
        self.assertFalse(cross_script_equal("Norilsk U21", "Норильск U19"))

    def test_romanization_rejects_mixed_script_words_and_unsupported_scripts(self):
        self.assertIsNone(transliterated_name("Норилcк"))
        self.assertIsNone(transliterated_name("Αθήνα"))
        self.assertIsNone(transliterated_name("---"))

    def test_alias_requires_exact_context(self):
        aliases = NameAliases((NameAlias(
            kind="participants",
            sport="football",
            context=("england", "senior", "men"),
            canonical="Manchester United",
            variants=("Man Utd", "Манчестер Юнайтед"),
        ),))
        self.assertEqual(aliases.resolve(
            "Man Utd", kind="participants", sport="football",
            context=("england", "senior", "men"),
        ), "manchester united")
        self.assertEqual(aliases.resolve(
            "Man Utd", kind="participants", sport="football",
            context=("england", "senior", "women"),
        ), "man utd")
        self.assertEqual(aliases.resolve(
            "Man Utd", kind="participants", sport="basketball",
            context=("england", "senior", "men"),
        ), "man utd")

    def test_conflicting_aliases_raise(self):
        with self.assertRaises(ValueError):
            NameAliases((
                NameAlias("participants", "football", ("england",), "Club A", ("Club",)),
                NameAlias("participants", "football", ("england",), "Club B", ("Club",)),
            ))


if __name__ == "__main__":
    unittest.main()
