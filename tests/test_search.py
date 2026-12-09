from __future__ import annotations

import pytest

from lean_server import search

ROWS3 = [
    ("Int.even_pow", "∀ {m : ℤ} {n : ℕ},\n  Even (m ^ n) ↔ Even m ∧ n ≠ 0"),
    ("Int.even_pow'", "∀ {m : ℤ} {n : ℕ}, n ≠ 0 → (Even (m ^ n) ↔ Even m)"),
    ("Int.negOnePow_even", "∀ (n : ℤ), Even n → n.negOnePow = 1"),
    ("irrational_sqrt_two", "Irrational √2"),
    ("Nat.Prime.dvd_of_dvd_pow", "∀ {p m n : ℕ}, Nat.Prime p → p ∣ m ^ n → p ∣ m"),
    (
        "Prime.dvd_of_dvd_pow",
        "∀ {α : Type u_1} [inst : CommMonoidWithZero α] {p a : α} {n : ℕ}, Prime p → p ∣ a ^ n → p ∣ a",
    ),
    ("dvdXof_thing", "True"),
    ("Real.pi_pos", "0 < Real.pi"),
    ("long_statement", "x" * 1000),
]


ROWS = [(name, statement, "Mathlib.Test") for name, statement in ROWS3]


@pytest.fixture
def index(tmp_path):
    path = str(tmp_path / "names.db")
    assert search.build(path, iter(ROWS)) == len(ROWS)
    return search.Index(path)


class TestSearch:
    def test_all_fragments_shortest_first(self, index):
        [hits] = index.search([["int", "even", "pow"]], 25)
        assert [h.split(" : ")[0] for h in hits] == ["Int.even_pow", "Int.even_pow'", "Int.negOnePow_even"]

    def test_entry_is_name_and_one_line_statement(self, index):
        [hits] = index.search([["even_pow"]], 1)
        assert hits == ["Int.even_pow : ∀ {m : ℤ} {n : ℕ}, Even (m ^ n) ↔ Even m ∧ n ≠ 0"]

    def test_several_queries(self, index):
        results = index.search([["irrational", "sqrt", "two"], ["dvd_of_dvd_pow"]], 25)
        assert results[0] == ["irrational_sqrt_two : Irrational √2"]
        assert [h.split(" : ")[0] for h in results[1]] == ["Prime.dvd_of_dvd_pow", "Nat.Prime.dvd_of_dvd_pow"]

    def test_underscore_is_literal(self, index):
        [hits] = index.search([["dvd_of"]], 25)
        assert not any(h.startswith("dvdXof") for h in hits)

    def test_case_ignored(self, index):
        assert index.search([["negonepow"]], 25)[0][0].startswith("Int.negOnePow_even")

    def test_short_fragment(self, index):
        assert index.search([["pi"]], 25)[0][0].startswith("Real.pi_pos")

    def test_limit(self, index):
        assert len(index.search([["int"]], 2)[0]) == 2

    def test_no_match(self, index):
        assert index.search([["no_such_name"]], 25) == [[]]

    def test_long_statement_truncated(self, index):
        [[hit]] = index.search([["long_statement"]], 25)
        assert len(hit.split(" : ", 1)[1]) == search.STATEMENT_CHARS and hit.endswith("…")

    def test_count(self, index):
        assert index.count() == len(ROWS)


class TestParse:
    def test_lowercases_and_defaults(self):
        assert search.parse({"queries": [["Int", "EVEN"]]}) == ([["int", "even"]], 25)

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"queries": []},
            {"queries": [[]]},
            {"queries": [["a", "b", "c", "d", "e"]]},
            {"queries": [["a b"]]},
            {"queries": [["%"]]},
            {"queries": [[1]]},
            {"queries": "int"},
            {"queries": [["x"]] * 11},
            {"queries": [["x"]], "limit": 0},
            {"queries": [["x"]], "limit": 101},
            {"queries": [["x"]], "limit": True},
        ],
    )
    def test_refused(self, body):
        with pytest.raises(search.Refused):
            search.parse(body)


class TestShortFragments:
    """SQLite 3.40.0 crashed on a LIKE of fewer than 3 characters ANDed with
    a longer one; short fragments are now matched without LIKE."""

    def test_short_and_long(self, index):
        assert index.search([["pi", "pos"]], 5)[0][0].startswith("Real.pi_pos")

    def test_short_and_long_with_underscore(self, index):
        assert [h.split(" : ")[0] for h in index.search([["e", "of_dvd"]], 5)[0]] == [
            "Prime.dvd_of_dvd_pow",
            "Nat.Prime.dvd_of_dvd_pow",
        ]

    def test_short_only(self, index):
        assert index.search([["pi", "re"]], 5)[0][0].startswith("Real.pi_pos")
