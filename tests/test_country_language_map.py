"""国家语言映射回归测试：子串误匹配会让错误国家语言进入搜索。"""
import pytest

from app.services.country_language_map import get_language_info


@pytest.mark.parametrize(
    "country,language,hl,gl",
    [
        ("Romania", "Romanian", "ro", "ro"),
        ("Romania ", "Romanian", "ro", "ro"),
        ("Moldova", "Romanian", "ro", "md"),
        ("Czech Republic", "Czech", "cs", "cz"),
        ("Czechia", "Czech", "cs", "cz"),
        ("Denmark", "Danish", "da", "dk"),
        ("Greece", "Greek", "el", "gr"),
    ],
)
def test_new_european_countries(country, language, hl, gl):
    info = get_language_info(country)
    assert info is not None
    assert info["language"] == language
    assert info["hl"] == hl
    assert info["gl"] == gl


def test_oman_is_still_arabic():
    assert get_language_info("Oman")["language"] == "Arabic"
    assert get_language_info("Sultanate of Oman")["language"] == "Arabic"


def test_romania_is_not_matched_as_oman_substring():
    """Regression: 'oman' is a substring of 'romania'."""
    info = get_language_info("Romania")
    assert info["language"] != "Arabic"
    assert info["gl"] != "om"


def test_exact_lookup_disables_fuzzy_matching():
    assert get_language_info("Romania", exact=True)["language"] == "Romanian"
    assert get_language_info("Germany (EU)", exact=True) is None
    assert get_language_info("Germany (EU)")["language"] == "German"


def test_unknown_country_returns_none():
    assert get_language_info("Atlantis") is None
    assert get_language_info("") is None
