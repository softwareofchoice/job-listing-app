"""Works out where a remote job can be done from, using the text that companies write."""

import re
from functools import lru_cache

# Code, part of the world, then names. In names, capitals only matter for short ones.
_COUNTRIES = """
US NA United States|USA|US|U.S.A.|U.S.|America
CA NA Canada
MX NA Mexico|México
AR LA Argentina
BR LA Brazil|Brasil
CL LA Chile
CO LA Colombia
CR LA Costa Rica
DO LA Dominican Republic
EC LA Ecuador
GT LA Guatemala
PE LA Peru
UY LA Uruguay
AT EU Austria
BE EU Belgium
BA EU Bosnia
BG EU Bulgaria
HR EU Croatia
CY EU Cyprus
CZ EU Czech Republic|Czechia
DK EU Denmark
EE EU Estonia
FI EU Finland
FR EU France
DE EU Germany|Deutschland
GR EU Greece
HU EU Hungary
IS EU Iceland
IE EU Ireland
IT EU Italy|Italia
LV EU Latvia
LT EU Lithuania
LU EU Luxembourg
MT EU Malta
NL EU Netherlands|Holland
NO EU Norway
PL EU Poland
PT EU Portugal
RO EU Romania
RS EU Serbia
SK EU Slovakia
SI EU Slovenia
ES EU Spain|España
SE EU Sweden
CH EU Switzerland
UA EU Ukraine
GB EU United Kingdom|Great Britain|England|Scotland|Wales|Northern Ireland|UK|U.K.
TR ME Turkey|Türkiye
IL ME Israel
SA ME Saudi Arabia
AE ME United Arab Emirates|UAE
EG ME Egypt
KE ME Kenya
NG ME Nigeria
ZA ME South Africa
AU AP Australia
CN AP China
HK AP Hong Kong
IN AP India
ID AP Indonesia
JP AP Japan
MY AP Malaysia
NZ AP New Zealand
PK AP Pakistan
PH AP Philippines
SG AP Singapore
KR AP South Korea|Korea
TW AP Taiwan
TH AP Thailand
VN AP Vietnam
"""
_REGIONS = {
    "North America": "NA",
    "Latin America|LATAM|South America": "LA",
    "Americas|AMER": "NA LA",
    "Europe|European Union|EU|DACH|Nordics": "EU",
    "EMEA": "EU ME",
    "Middle East|Africa|MENA": "ME",
    "APAC|Asia|Asia Pacific|ANZ": "AP",
}
_CITIES = {
    "US": "New York City|New York|NYC|San Francisco|SF|Bay Area|Los Angeles|Chicago|Boston|Seattle|"
    "Austin|Denver|Atlanta|Dallas|Houston|Miami|Philadelphia|Washington DC|Palo Alto|Mountain View",
    "CA": "Toronto|Vancouver|Montreal|Montréal|Ottawa|Calgary|Ontario|Quebec|British Columbia|"
    "Alberta|Nova Scotia|Manitoba|Saskatchewan",
    "GB": "London|Manchester|Edinburgh|Cambridge, UK",
    "IE": "Dublin",
    "DE": "Berlin|Munich|München|Hamburg",
    "FR": "Paris",
    "NL": "Amsterdam",
    "ES": "Madrid|Barcelona",
    "PT": "Lisbon",
    "PL": "Warsaw|Krakow|Kraków",
    "SE": "Stockholm",
    "CH": "Zurich|Zürich",
    "IT": "Milan|Rome",
    "UA": "Kyiv",
    "IL": "Tel Aviv",
    "AE": "Dubai",
    "IN": "Bangalore|Bengaluru|Hyderabad|Pune|Mumbai|Delhi|Chennai|Gurgaon|Gurugram|Noida",
    "AU": "Sydney|Melbourne",
    "JP": "Tokyo",
    "BR": "São Paulo|Sao Paulo",
    "PH": "Manila",
}
_STATES = (
    "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|"
    "Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|"
    "Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|"
    "New Mexico|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|"
    "South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|"
    "Wisconsin|Wyoming"
)
_STATE_CODES = (
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH "
    "NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY"
)
_PROVINCE_CODES = "ON QC BC AB NS MB SK NB"


def _pattern(names: str) -> re.Pattern:
    """Matches any of the names as whole words. Short ones, such as US, must be in capitals."""
    parts = [
        re.escape(name) if len(name) <= 4 else f"(?i:{re.escape(name)})"
        for name in names.split("|")
    ]
    return re.compile(rf"(?<!\w)(?:{'|'.join(parts)})(?!\w)")


def _codes(codes: str) -> re.Pattern:
    """Matches state codes only after punctuation, because OR and IN are also words."""
    return re.compile(rf"[,(/–-]\s*(?:{'|'.join(codes.split())})(?!\w)")


_ROWS = [line.split(" ", 2) for line in _COUNTRIES.strip().splitlines()]
_WORLD = {code: part for code, part, _ in _ROWS}
_NAMES = {name.casefold(): code for code, _, names in _ROWS for name in [code, *names.split("|")]}
_COUNTRY_PATTERNS = [(code, _pattern(names)) for code, _, names in _ROWS]
_REGION_PATTERNS = [
    ({code for code, part in _WORLD.items() if part in parts.split()}, _pattern(names))
    for names, parts in _REGIONS.items()
]
_LOCAL_PATTERNS = [(code, _pattern(names)) for code, names in _CITIES.items()] + [
    ("US", _pattern(_STATES))
]
_CODE_PATTERNS = [("CA", _codes(_PROVINCE_CODES)), ("US", _codes(_STATE_CODES))]
_CONTINENT = re.compile(r"(?i)\b(?:Latin|South|North) America\b")


def country_code(name: str) -> str | None:
    """Reads a country's code or name, in any case."""
    return _NAMES.get(name.strip().casefold())


@lru_cache(maxsize=20_000)
def _countries_in(text: str) -> frozenset[str]:
    """Every country the text covers. Empty when it names none."""
    # Without these, "Latin America" and "New Mexico" would name the wrong country.
    plain = _CONTINENT.sub(" ", re.sub(r"(?i)\bNew Mexico\b", "Texas", text))
    plain = re.sub(r"(?i)\bNorthern Ireland\b", "UK", plain)
    found = {code for code, pattern in _COUNTRY_PATTERNS if pattern.search(plain)}
    if not found:
        for countries, pattern in _REGION_PATTERNS:
            if pattern.search(text):
                found |= countries
    if not found:
        found = {code for code, pattern in _LOCAL_PATTERNS if pattern.search(text)}
    if not found:
        found = {code for code, pattern in _CODE_PATTERNS if pattern.search(text)}
    return frozenset(found)


def open_to(location: str, title: str, countries: tuple[str, ...], wanted: list[str]) -> bool:
    """Whether a remote job can be done from one of the wanted countries.

    `countries` are those the job board itself gives, if any. Jobs that do not say where
    count as open to everyone.
    """
    if location.casefold().count("remote") == 1:
        # Added when the whole job is marked as remote, so it is not about the last place.
        location = location.removesuffix("(Remote)")
    places = re.split(r"[;|]", location)
    # In "New York; Remote - Canada", only Canada is remote.
    remote = [place for place in places if "remote" in place.casefold()]
    named = frozenset().union(*map(_countries_in, places))
    codes = {code for name in countries if (code := country_code(name))}
    for allowed in (
        frozenset().union(*map(_countries_in, remote)),
        # In "Remote; London", remote can be anywhere that the board lists.
        named | codes if remote else named,
        codes,
        _countries_in(title),
    ):
        if allowed:
            return not allowed.isdisjoint(wanted)
    return True
