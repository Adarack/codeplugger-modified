from codeplug.builder import make_channel_name, make_zone_name, town_name
from web.app import _analog_names


def test_all_capitals_become_normal_capitals():
    assert town_name("OTIS") == "Otis"
    assert town_name("NORTH ADAMS") == "North Adams"
    assert town_name("Otis") == "Otis"


def test_short_capitals_stay():
    assert town_name("NYC") == "NYC"
    assert town_name("Bloomfield - Talcott Mtn") == "Bloomfield - Talcott Mtn"


def test_northampton_is_noho():
    assert town_name("Northampton") == "NoHo"
    assert town_name("NORTHAMPTON") == "NoHo"
    assert town_name("Northampton - Mt Tom") == "NoHo - Mt Tom"
    assert town_name("Northamptonville") == "Northamptonville"


def test_springfield_is_spfld():
    assert town_name("Springfield") == "Spfld" and town_name("SPRINGFIELD") == "Spfld"
    assert town_name("West Springfield") == "West Spfld"


def test_names_in_the_codeplug():
    assert make_zone_name("OTIS", "447", "BrandMeister") == "Otis447 BM"
    assert make_zone_name("Northampton", "145", "NEDECN") == "NoHo145 NE"
    assert make_channel_name("Northampton", "449", 3125, 1).startswith("NoHo449 ")


def test_analog_names():
    raw = [{"city": "NORTHAMPTON", "rx": 146.34}, {"city": "Northampton", "rx": 444.1}, {"city": "OTIS", "rx": 147.0}]
    assert _analog_names(raw) == ["NoHo146", "NoHo444", "Otis"]
