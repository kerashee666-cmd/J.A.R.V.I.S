"""
tests/test_ladder.py — how a control is found.

Four rungs, and the one that worked is reported: name, role+ordinal, OCR,
keys. The tests here check the second and third, and that the first still
wins when it can.

unittest, like the rest of this project's tests.
"""
from __future__ import annotations

import unittest

from core import agency
from core.screenview import Element


class _View:
    """A stand-in for a screenview.View."""

    def __init__(self, elements, source="uia"):
        self.elements = elements
        self.source = source

    def find(self, want, roles=(), limit=6):
        out = []
        for el in self.elements:
            if roles and el.role not in roles:
                continue
            if str(want).casefold() in str(el.name or "").casefold():
                out.append(el)
            if len(out) >= limit:
                break
        return out


def _el(name, role="button", eid=1):
    return Element(eid, role, name, "", 10, 10, 60, 20)


class OrdinalTests(unittest.TestCase):
    """"The third button" is a position, not a name."""

    def test_a_word_ordinal(self):
        self.assertEqual((3, "button"), agency._ordinal("the third button"))

    def test_a_number_ordinal(self):
        self.assertEqual((2, "field"), agency._ordinal("2nd field"))

    def test_the_last_one(self):
        self.assertEqual((-1, "button"), agency._ordinal("the last button"))

    def test_an_ordinary_name_is_not_an_ordinal(self):
        self.assertEqual((0, ""), agency._ordinal("Send"))


class LadderTests(unittest.TestCase):
    """The rungs, in order."""

    def test_a_name_wins(self):
        view = _View([_el("Send"), _el("Cancel")])
        element, _candidates, rung = agency.resolve_rung(view, "Send")
        self.assertIsNotNone(element)
        self.assertEqual("name", rung)

    def test_position_is_the_second_rung(self):
        view = _View([_el("First", eid=1), _el("Second", eid=2), _el("Third", eid=3)])
        element, _candidates, rung = agency.resolve_rung(view, "the second button")
        self.assertIsNotNone(element)
        self.assertEqual("Second", element.name)
        self.assertEqual("role+ordinal", rung)

    def test_a_role_filters_the_position(self):
        view = _View([_el("One", "button", 1), _el("Two", "edit", 2),
                      _el("Three", "button", 3)])
        element, _candidates, rung = agency.resolve_rung(view, "the second button")
        self.assertIsNotNone(element)
        self.assertEqual("Three", element.name)
        self.assertEqual("role+ordinal", rung)

    def test_a_picture_says_so(self):
        view = _View([_el("482913")], source="ocr")
        _element, _candidates, rung = agency.resolve_rung(view, "nothing")
        self.assertEqual("ocr", rung)

    def test_nothing_found_says_no_rung(self):
        view = _View([_el("Send")])
        element, candidates, rung = agency.resolve_rung(view, "nothing at all")
        self.assertIsNone(element)
        self.assertEqual([], candidates)
        self.assertEqual("", rung)


if __name__ == "__main__":
    unittest.main()
