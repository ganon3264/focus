from focus.core.greetings import (
    clean_greetings_list,
    greetings_from_card,
    merge_greeting_into_list,
    parse_greetings_json,
)


class TestParseGreetingsJson:
    def test_none_returns_none(self):
        assert parse_greetings_json(None) is None

    def test_valid_list(self):
        assert parse_greetings_json('["a", "b"]') == ["a", "b"]

    def test_malformed_returns_empty(self):
        assert parse_greetings_json("{nope") == []

    def test_non_list_returns_empty(self):
        assert parse_greetings_json('"just a string"') == []

    def test_filters_non_strings(self):
        assert parse_greetings_json('[1, "a", null]') == ["a"]


class TestMergeGreetingIntoList:
    def test_typing_into_an_empty_list_seeds_it(self):
        assert merge_greeting_into_list([], 0, "Hello") == ["Hello"]

    def test_edited_value_lands_at_the_active_index(self):
        assert merge_greeting_into_list(["a", "b", "c"], 1, "B") == ["a", "B", "c"]

    def test_out_of_range_index_leaves_the_list_alone(self):
        assert merge_greeting_into_list(["a"], 5, "x") == ["a"]


class TestCleanGreetingsList:
    def test_drops_blanks_and_non_strings_keeping_order(self):
        assert clean_greetings_list(["", "a", "  ", None, 3, "b"]) == ["a", "b"]

    def test_none_is_empty(self):
        assert clean_greetings_list(None) == []


class TestGreetingsFromCard:
    def test_none_card(self):
        assert greetings_from_card(None) == []

    def test_first_mes_and_alts(self):
        card = {"first_mes": "Hi", "alternate_greetings": ["Yo", "Hey"]}
        assert greetings_from_card(card) == ["Hi", "Yo", "Hey"]

    def test_whitespace_filtered(self):
        card = {"first_mes": "  ", "alternate_greetings": ["ok", ""]}
        assert greetings_from_card(card) == ["ok"]
