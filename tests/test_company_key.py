"""company_key(): one key per company, and aliases feeding the manual-only check.
All names are made up."""
import pytest

import manual_only
from company_key import company_key, normalize, split_dba


@pytest.mark.parametrize("raw,want", [
    ("Globex", "globex"),
    ("Globex, Inc.", "globex"),
    ("GLOBEX L.L.C.", "globex"),
    ("Globex Corporation", "globex"),
    ("The Globex Co., Ltd.", "globex"),
    ("Globex & Co., L.P.", "globex"),
    ("Initech Holdings PLC", "initech holdings"),
    ("Hooli Labs, Inc.", "hooli labs"),               # "labs" carries meaning: kept
    ("Hooli AI", "hooli ai"),
    ("Hooli Technologies LLP", "hooli technologies"),
    ("Vandelay Industries U.S., Inc.", "vandelay industries us"),
    ("Vandelay's Imports", "vandelays imports"),
    ("Pied Piper, PBC d.b.a. PiedPiper", "pied piper"),
    ("Pied Piper Inc. D/B/A PiedPiper", "pied piper"),
    ("The", "the"),                                    # never strip to nothing
    ("Co", "co"),
    ("", ""),
])
def test_normalize(raw, want):
    assert normalize(raw) == want


def test_split_dba():
    assert split_dba("Pied Piper Inc DBA PiedPiper") == ["Pied Piper Inc", "PiedPiper"]
    assert split_dba("Pied Piper Inc. d/b/a PiedPiper") == ["Pied Piper Inc.", "PiedPiper"]
    assert split_dba("Globex") == ["Globex"]


def test_aliases_map_variant_to_canonical():
    aliases = {normalize("GWS"): normalize("Globex Web Services"), "initech": "initech holdings"}
    assert company_key("GWS", aliases) == "globex web services"
    assert company_key("Initech, Inc.", aliases) == "initech holdings"
    assert company_key("Hooli", aliases) == "hooli"


def test_example_alias_file_is_loaded():
    # profile.example/company_aliases.json: "ia" -> "initech labs"; "_comment" is skipped
    assert company_key("IA") == "initech labs"
    assert company_key("_comment") == "comment"


def test_manual_only_uses_aliases():
    names = ["Initech Labs"]
    assert manual_only.matches_any("IA", names)          # via the example alias
    assert manual_only.matches_any("Initech Labs, Inc.", names)
    assert not manual_only.matches_any("Initech", names)  # alias goes to "initech holdings"
    assert not manual_only.matches_any("Hooli", names)
    assert not manual_only.matches_any("", names)


def test_manual_only_word_matches_the_alias_target():
    # "globex" -> "globex web services", which word-matches the listed "Globex Web"
    assert manual_only.matches_any("Globex", ["Globex Web"])
