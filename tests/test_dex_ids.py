"""Tests for the TCGdex ids build.py gives a set's card list (completeList), which the gray "missing" slots look their
price up by. Fake cards shaped like the Pokemon TCG API's and TCGdex's real ids; no network.

Run:  python3 -m unittest discover -s tests -v
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import build  # noqa: E402


def ptcg(card_id, name, number):
    return {"id": card_id, "name": name, "number": number, "source": "Pokemon TCG API"}


def dex(card_id, name, number):
    return {"id": card_id, "name": name, "number": number, "source": "TCGdex"}


def entries(cards):
    """completeList entries as main() makes them, before the TCGdex ids are added."""
    return [{"id": c["id"], "name": c["name"], "number": c["number"], "slot": build.slot_key(c["number"], c["name"])}
            for c in cards]


class DexIds(unittest.TestCase):
    def test_30th_celebration_cards_get_their_tcgdex_ids(self):
        # The Pokemon TCG API calls the set me55 and numbers its cards 1, 54; TCGdex calls it 30th and pads to 001, 054.
        cards = [ptcg("me55-1", "Bulbasaur", "1"), ptcg("me55-54", "Pikachu ex", "54")]
        dex_cards = [dex("30th-001", "Bulbasaur", "001"), dex("30th-054", "Pikachu ex", "054")]
        self.assertEqual(build.dex_ids(cards, dex_cards), ["30th-001", "30th-054"])

    def test_a_card_tcgdex_does_not_list_has_none(self):
        # me55-B is one of three lettered Mew cards TCGdex has no card for; it must not take Mew #65's id.
        cards = [ptcg("me55-65", "Mew", "65"), ptcg("me55-B", "Mew", "B"), ptcg("me55-G", "Mew", "G")]
        dex_cards = [dex("30th-065", "Mew", "065")]
        self.assertEqual(build.dex_ids(cards, dex_cards), ["30th-065", None, None])

    def test_a_parenthetical_in_the_name_still_pairs_by_number(self):
        cards = [ptcg("sv1-189", "Professor's Research (Professor Sada)", "189"),
                 ptcg("sv1-190", "Professor's Research (Professor Turo)", "190")]
        dex_cards = [dex("sv01-189", "Professor's Research", "189"), dex("sv01-190", "Professor's Research", "190")]
        self.assertEqual(build.dex_ids(cards, dex_cards), ["sv01-189", "sv01-190"])

    def test_a_name_left_once_on_each_side_pairs_across_numbering_schemes(self):
        # Celebrations Classic Collection: original printed numbers on the Pokemon TCG API, CC001.. on TCGdex.
        # Reshiram is also card 2 of the main set, which pairs by number first, so the classic one is the leftover.
        cards = [ptcg("cel25-2", "Reshiram", "2"), ptcg("cel25c-2_A", "Blastoise", "2"),
                 ptcg("cel25c-113_A", "Reshiram", "113"), ptcg("cel25c-54_A", "Mewtwo-EX", "54")]
        dex_cards = [dex("cel25-2", "Reshiram", "2"), dex("cel25cc-CC001", "Blastoise", "CC001"),
                     dex("cel25cc-CC020", "Reshiram", "CC020"), dex("cel25cc-CC022", "Mewtwo EX", "CC022")]
        self.assertEqual(build.dex_ids(cards, dex_cards), ["cel25-2", "cel25cc-CC001", "cel25cc-CC020", "cel25cc-CC022"])

    def test_a_name_shared_by_two_leftovers_stays_unpaired(self):
        cards = [ptcg("me55-B", "Mew", "B"), ptcg("me55-G", "Mew", "G")]
        dex_cards = [dex("30th-200", "Mew", "200")]
        self.assertEqual(build.dex_ids(cards, dex_cards), [None, None])

    def test_a_different_card_at_the_same_number_is_not_taken(self):
        cards = [ptcg("zsv10pt5-80", "Antique Cover Fossil", "60"), ptcg("zsv10pt5-60", "Escavalier", "60")]
        dex_cards = [dex("sv10.5b-060", "Escavalier", "060"), dex("sv10.5b-080", "Antique Cover Fossil", "080")]
        self.assertEqual(build.dex_ids(cards, dex_cards), ["sv10.5b-080", "sv10.5b-060"])

    def test_cards_already_from_tcgdex_keep_their_ids(self):
        cards = [dex("30th-001", "Bulbasaur", "001")]
        self.assertEqual(build.dex_ids(cards, cards), ["30th-001"])


class AddDexIds(unittest.TestCase):
    def test_dex_id_is_added_only_where_it_differs(self):
        cards = [ptcg("me55-1", "Bulbasaur", "1"), ptcg("me55-B", "Mew", "B")]
        full = entries(cards)
        build.add_dex_ids(full, cards, [dex("30th-001", "Bulbasaur", "001")])
        self.assertEqual(full[0]["dexId"], "30th-001")
        self.assertIsNone(full[1]["dexId"])   # TCGdex has no such card: the page says so instead of asking

    def test_same_ids_on_both_apis_add_nothing(self):
        cards = [ptcg("swsh7-1", "Pinsir", "1")]
        full = entries(cards)
        build.add_dex_ids(full, cards, [dex("swsh7-1", "Pinsir", "1")])
        self.assertNotIn("dexId", full[0])

    def test_no_tcgdex_list_adds_nothing(self):
        # A set only the Pokemon TCG API knows (or TCGdex was down): the page tries the card's own id, as before.
        cards = [ptcg("xy1-1", "Venusaur-EX", "1")]
        full = entries(cards)
        build.add_dex_ids(full, cards, [])
        self.assertNotIn("dexId", full[0])


if __name__ == "__main__":
    unittest.main()
