import pytest

from lakehouse import java


@pytest.mark.parametrize(
    "text,expected",
    [
        ('openjdk version "17.0.9" 2023-10-17', 17),
        ('Picked up JAVA_TOOL_OPTIONS: -Dx=1\nopenjdk version "25" 2025-09-16', 25),
        ('java version "1.8.0_392"', 8),
        ("Unable to locate a Java Runtime.", None),
    ],
)
def test_parse_major(text, expected):
    assert java.parse_major(text) == expected


@pytest.mark.parametrize("found,message", [(25, "found Java 25"), (None, "none was found")])
def test_unusable_java_gets_a_clear_message(monkeypatch, found, message):
    monkeypatch.setattr(java, "installed_java", lambda: found)
    with pytest.raises(SystemExit, match=message):
        java.require_java()


def test_java_17_is_accepted(monkeypatch):
    monkeypatch.setattr(java, "installed_java", lambda: 17)
    java.require_java()
