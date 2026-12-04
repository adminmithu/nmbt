"""MK Network service-to-country-range catalog."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CountryRange:
    label: str
    country: str
    range_code: str
    services: tuple[str, ...]


# "All Platforms" applies to all listed services
_ALL = ("Facebook", "Instagram", "Imo", "Discord", "TikTok", "PayPal", "LinkedIn", "Viber", "All Platforms")

MK_CATALOG: tuple[CountryRange, ...] = (
    CountryRange("🇮🇹 Italy", "Italy", "393XXX", ("Facebook", "Instagram")),
    CountryRange("🇰🇭 Cambodia", "Cambodia", "855XXX", ("Facebook", "Instagram")),
    CountryRange("🇪🇹 Ethiopia", "Ethiopia", "251XXX", ("Facebook", "Instagram")),
    CountryRange("🇪🇹 Ethiopia (9)", "Ethiopia", "2519XXX", ("Facebook", "Instagram")),
    CountryRange("🇸🇾 Syria", "Syria", "963XXX", ("Facebook", "Imo", "Instagram")),
    CountryRange("🇸🇾 Syria (9)", "Syria", "9639XXX", ("Facebook", "Imo", "Instagram")),
    CountryRange("🇹🇿 Tanzania", "Tanzania", "255XXX", ("Facebook", "Instagram")),
    CountryRange("🇸🇩 Sudan", "Sudan", "2491XXX", ("Facebook", "Instagram")),
    CountryRange("🇦🇼 Aruba", "Aruba", "2977XXX", ("Facebook",)),
    CountryRange("🇬🇭 Ghana", "Ghana", "233XXX", ("Facebook", "Instagram")),
    CountryRange("🇨🇲 Cameroon", "Cameroon", "237XXX", ("Facebook", "Instagram")),
    CountryRange("🇲🇿 Mozambique", "Mozambique", "2588XXX", ("Discord", "Facebook", "Instagram")),
    CountryRange("🇳🇵 Nepal", "Nepal", "9779XXX", ("Discord", "Facebook")),
    CountryRange("🇬🇳 Guinea", "Guinea", "2246XXX", ("Facebook", "Instagram")),
    CountryRange("🇧🇾 Belarus", "Belarus", "3752XXX", ("Facebook",)),
    CountryRange("🇲🇦 Morocco", "Morocco", "2126XXX", ("Facebook", "PayPal", "TikTok")),
    CountryRange("🇲🇲 Myanmar", "Myanmar", "9596XXX", ("Facebook", "LinkedIn", "Viber")),
    CountryRange("🇪🇨 Ecuador", "Ecuador", "5939XXX", ("Facebook",)),
    CountryRange("🇱🇧 Lebanon", "Lebanon", "961XXX", ("Facebook", "Instagram")),
    CountryRange("🇲🇷 Mauritania", "Mauritania", "2222XXX", ("Facebook", "Instagram")),
    CountryRange("🇦🇫 Afghanistan", "Afghanistan", "937XXX", ("Facebook", "Instagram")),
    CountryRange("🇲🇾 Malaysia", "Malaysia", "601XXX", ("Facebook",)),
    CountryRange("🇧🇯 Benin", "Benin", "2290XXX", ("Facebook",)),
    CountryRange("🇮🇶 Iraq", "Iraq", "9647XXX", ("Facebook",)),
    CountryRange("🇮🇳 India", "India", "919XXX", ("Other", "All Platforms")),
    CountryRange("🇿🇲 Zambia", "Zambia", "260XXX", ("Facebook", "Instagram")),
    CountryRange("🇲🇼 Malawi", "Malawi", "2652XXX", ("Facebook",)),
    CountryRange("🇱🇾 Libya", "Libya", "2189XXX", ("Facebook", "Instagram")),
    CountryRange("🇦🇴 Angola", "Angola", "2449XXX", _ALL),
    CountryRange("🇲🇱 Mali", "Mali", "223XXX", _ALL),
    CountryRange("🇷🇺 Russia", "Russia", "79XXX", _ALL),
    CountryRange("🇺🇿 Uzbekistan", "Uzbekistan", "9989XXX", _ALL),
)

SERVICE_CHOICES: tuple[str, ...] = (
    "Facebook",
    "Instagram",
    "Imo",
    "Discord",
    "TikTok",
    "PayPal",
    "LinkedIn",
    "Viber",
    "All Platforms",
)


def get_all_services(dynamic_rows: list[dict] | None = None) -> list[str]:
    """Return base SERVICE_CHOICES merged with any new services from live MK dynamic_ranges."""
    base = [s for s in SERVICE_CHOICES if s != "All Platforms"]
    seen = {s.lower() for s in base}
    if dynamic_rows:
        for row in dynamic_rows:
            if not row.get("is_active", 1):
                continue
            svcs_raw = str(row.get("services") or "")
            for part in svcs_raw.split(","):
                s = part.strip()
                if not s or s.lower() in seen or s.lower() in ("all platforms", "all", "other", "-"):
                    continue
                seen.add(s.lower())
                base.append(s)
    base.append("All Platforms")
    return base


def get_countries_for_service(
    service_name: str,
    dynamic_rows: list[dict] | None = None,
    include_mk: bool = True,
    include_voltx: bool = True,
    include_miahsms: bool = False,
    include_stex: bool = False,
) -> list[CountryRange]:
    """Return CountryRange items for a service, merged with live MK/MiahSMS/StexSMS dynamic_ranges."""
    dyn_by_code: dict[str, dict] = {}
    if dynamic_rows:
        for row in dynamic_rows:
            dyn_by_code[str(row["range_code"])] = row

    result: list[CountryRange] = []
    seen_codes: set[str] = set()

    if include_mk:
        for c in MK_CATALOG:
            seen_codes.add(c.range_code)
            dyn = dyn_by_code.get(c.range_code)
            # If MK sync has run and explicitly marked this range inactive (removed), skip it
            if dyn is not None and not dyn.get("is_active", 1):
                continue
            if service_name == "All Platforms" or service_name in c.services:
                result.append(c)

    # Append live ranges discovered from MK, MiahSMS (MS:), or StexSMS (SX:)
    if dynamic_rows:
        for row in dynamic_rows:
            code = str(row["range_code"])
            is_ms = code.startswith("MS:")
            is_sx = code.startswith("SX:")
            is_vx = code.startswith("S2:") or code.startswith("VX:")
            if is_vx and not include_voltx:
                continue
            if is_ms and not include_miahsms:
                continue
            if is_sx and not include_stex:
                continue
            if not (is_vx or is_ms or is_sx) and not include_mk:
                continue
            if code in seen_codes or not row.get("is_active", 1):
                continue
            country = str(row.get("country") or "Unknown").strip()
            raw_code = code[3:] if (is_vx or is_ms or is_sx) else code
            flag, _ = format_country_with_flag(country.replace("💠", "").strip(), raw_code)
            svcs_raw = str(row.get("services") or "All Platforms")
            if "all" in svcs_raw.lower():
                svcs = _ALL
            else:
                svcs = tuple(s.strip() for s in svcs_raw.split(",") if s.strip()) or _ALL
            if service_name == "All Platforms" or any(s.lower() == service_name.lower() for s in svcs):
                result.append(CountryRange(f"{flag} {country}", country, code, svcs))

    return result


def find_country_by_label(
    label: str,
    dynamic_rows: list[dict] | None = None,
) -> CountryRange | None:
    clean = label.replace("🔥", "").strip().lower()
    for c in MK_CATALOG:
        if c.label.lower() == clean or c.country.lower() == clean or c.range_code.lower() == clean:
            return c
    if dynamic_rows:
        for row in dynamic_rows:
            code = str(row["range_code"])
            has_pref = code.startswith(("S2:", "VX:", "MS:", "SX:"))
            country = str(row.get("country") or "Unknown").strip()
            raw_code = code[3:] if has_pref else code
            flag, _ = format_country_with_flag(country.replace("💠", "").strip(), raw_code)
            lbl = f"{flag} {country}"
            if lbl.lower() == clean or country.lower() == clean or code.lower() == clean or raw_code.lower() == clean:
                return CountryRange(lbl, country, code, _ALL)
    return None


COUNTRY_META: dict[str, tuple[str, str]] = {
    "afghanistan": ("🇦🇫", "AF"), "albania": ("🇦🇱", "AL"), "algeria": ("🇩🇿", "DZ"),
    "angola": ("🇦🇴", "AO"), "argentina": ("🇦🇷", "AR"), "armenia": ("🇦🇲", "AM"),
    "aruba": ("🇦🇼", "AW"), "australia": ("🇦🇺", "AU"), "austria": ("🇦🇹", "AT"),
    "azerbaijan": ("🇦🇿", "AZ"), "bahrain": ("🇧🇭", "BH"), "bangladesh": ("🇧🇩", "BD"),
    "belarus": ("🇧🇾", "BY"), "belgium": ("🇧🇪", "BE"), "benin": ("🇧🇯", "BJ"),
    "bolivia": ("🇧🇴", "BO"), "bosnia": ("🇧🇦", "BA"), "botswana": ("🇧🇼", "BW"),
    "brazil": ("🇧🇷", "BR"), "bulgaria": ("🇧🇬", "BG"), "burkina faso": ("🇧🇫", "BF"),
    "burundi": ("🇧🇮", "BI"), "cambodia": ("🇰🇭", "KH"), "cameroon": ("🇨🇲", "CM"),
    "canada": ("🇨🇦", "CA"), "chad": ("🇹🇩", "TD"), "chile": ("🇨🇱", "CL"),
    "china": ("🇨🇳", "CN"), "colombia": ("🇨🇴", "CO"), "congo": ("🇨🇬", "CG"),
    "costa rica": ("🇨🇷", "CR"), "croatia": ("🇭🇷", "HR"), "cuba": ("🇨🇺", "CU"),
    "cyprus": ("🇨🇾", "CY"), "czechia": ("🇨🇿", "CZ"), "czech republic": ("🇨🇿", "CZ"),
    "denmark": ("🇩🇰", "DK"), "djibouti": ("🇩🇯", "DJ"), "dominican republic": ("🇩🇴", "DO"),
    "ecuador": ("🇪🇨", "EC"), "egypt": ("🇪🇬", "EG"), "el salvador": ("🇸🇻", "SV"),
    "estonia": ("🇪🇪", "EE"), "ethiopia": ("🇪🇹", "ET"), "finland": ("🇫🇮", "FI"),
    "france": ("🇫🇷", "FR"), "gabon": ("🇬🇦", "GA"), "gambia": ("🇬🇲", "GM"),
    "georgia": ("🇬🇪", "GE"), "germany": ("🇩🇪", "DE"), "ghana": ("🇬🇭", "GH"),
    "greece": ("🇬🇷", "GR"), "guatemala": ("🇬🇹", "GT"), "guinea": ("🇬🇳", "GN"),
    "haiti": ("🇭🇹", "HT"), "honduras": ("🇭🇳", "HN"), "hong kong": ("🇭🇰", "HK"),
    "hungary": ("🇭🇺", "HU"), "india": ("🇮🇳", "IN"), "indonesia": ("🇮🇩", "ID"),
    "iran": ("🇮🇷", "IR"), "iraq": ("🇮🇶", "IQ"), "ireland": ("🇮🇪", "IE"),
    "israel": ("🇮🇱", "IL"), "italy": ("🇮🇹", "IT"), "ivory coast": ("🇨🇮", "CI"),
    "jamaica": ("🇯🇲", "JM"), "japan": ("🇯🇵", "JP"), "jordan": ("🇯🇴", "JO"),
    "kazakhstan": ("🇰🇿", "KZ"), "kenya": ("🇰🇪", "KE"), "kuwait": ("🇰🇼", "KW"),
    "kyrgyzstan": ("🇰🇬", "KG"), "laos": ("🇱🇦", "LA"), "latvia": ("🇱🇻", "LV"),
    "lebanon": ("🇱🇧", "LB"), "liberia": ("🇱🇷", "LR"), "libya": ("🇱🇾", "LY"),
    "lithuania": ("🇱🇹", "LT"), "madagascar": ("🇲🇬", "MG"), "malawi": ("🇲🇼", "MW"),
    "malaysia": ("🇲🇾", "MY"), "mali": ("🇲🇱", "ML"), "mauritania": ("🇲🇷", "MR"),
    "mexico": ("🇲🇽", "MX"), "moldova": ("🇲🇩", "MD"), "mongolia": ("🇲🇳", "MN"),
    "morocco": ("🇲🇦", "MA"), "mozambique": ("🇲🇿", "MZ"), "myanmar": ("🇲🇲", "MM"),
    "namibia": ("🇳🇦", "NA"), "nepal": ("🇳🇵", "NP"), "netherlands": ("🇳🇱", "NL"),
    "new zealand": ("🇳🇿", "NZ"), "nicaragua": ("🇳🇮", "NI"), "niger": ("🇳🇪", "NE"),
    "nigeria": ("🇳🇬", "NG"), "north macedonia": ("🇲🇰", "MK"), "norway": ("🇳🇴", "NO"),
    "oman": ("🇴🇲", "OM"), "pakistan": ("🇵🇰", "PK"), "palestine": ("🇵🇸", "PS"),
    "panama": ("🇵🇦", "PA"), "paraguay": ("🇵🇾", "PY"), "peru": ("🇵🇪", "PE"),
    "philippines": ("🇵🇭", "PH"), "poland": ("🇵🇱", "PL"), "portugal": ("🇵🇹", "PT"),
    "qatar": ("🇶🇦", "QA"), "romania": ("🇷🇴", "RO"), "russia": ("🇷🇺", "RU"),
    "rwanda": ("🇷🇼", "RW"), "saudi arabia": ("🇸🇦", "SA"), "senegal": ("🇸🇳", "SN"),
    "serbia": ("🇷🇸", "RS"), "sierra leone": ("🇸🇱", "SL"), "singapore": ("🇸🇬", "SG"),
    "slovakia": ("🇸🇰", "SK"), "slovenia": ("🇸🇮", "SI"), "somalia": ("🇸🇴", "SO"),
    "south africa": ("🇿🇦", "ZA"), "south korea": ("🇰🇷", "KR"), "south sudan": ("🇸🇸", "SS"),
    "spain": ("🇪🇸", "ES"), "sri lanka": ("🇱🇰", "LK"), "sudan": ("🇸🇩", "SD"),
    "sweden": ("🇸🇪", "SE"), "switzerland": ("🇨🇭", "CH"), "syria": ("🇸🇾", "SY"),
    "taiwan": ("🇹🇼", "TW"), "tajikistan": ("🇹🇯", "TJ"), "tanzania": ("🇹🇿", "TZ"),
    "thailand": ("🇹🇭", "TH"), "togo": ("🇹🇬", "TG"), "tunisia": ("🇹🇳", "TN"),
    "turkey": ("🇹🇷", "TR"), "turkmenistan": ("🇹🇲", "TM"), "uganda": ("🇺🇬", "UG"),
    "ukraine": ("🇺🇦", "UA"), "united arab emirates": ("🇦🇪", "AE"), "uae": ("🇦🇪", "AE"),
    "united kingdom": ("🇬🇧", "GB"), "uk": ("🇬🇧", "GB"), "united states": ("🇺🇸", "US"),
    "usa": ("🇺🇸", "US"), "uruguay": ("🇺🇾", "UY"), "uzbekistan": ("🇺🇿", "UZ"),
    "venezuela": ("🇻🇪", "VE"), "vietnam": ("🇻🇳", "VN"), "yemen": ("🇾🇪", "YE"),
    "zambia": ("🇿🇲", "ZM"), "zimbabwe": ("🇿🇼", "ZW"),
}

_PREFIX_FLAGS: tuple[tuple[str, str], ...] = (
    ("880", "🇧🇩"), ("855", "🇰🇭"), ("856", "🇱🇦"), ("998", "🇺🇿"), ("996", "🇰🇬"),
    ("995", "🇬🇪"), ("994", "🇦🇿"), ("993", "🇹🇲"), ("992", "🇹🇯"), ("977", "🇳🇵"),
    ("976", "🇲🇳"), ("975", "🇧🇹"), ("974", "🇶🇦"), ("973", "🇧🇭"), ("972", "🇮🇱"),
    ("971", "🇦🇪"), ("970", "🇵🇸"), ("968", "🇴🇲"), ("967", "🇾🇪"), ("966", "🇸🇦"),
    ("965", "🇰🇼"), ("964", "🇮🇶"), ("963", "🇸🇾"), ("962", "🇯🇴"), ("961", "🇱🇧"),
    ("598", "🇺🇾"), ("595", "🇵🇾"), ("593", "🇪🇨"), ("591", "🇧🇴"), ("509", "🇭🇹"),
    ("507", "🇵🇦"), ("506", "🇨🇷"), ("505", "🇳🇮"), ("504", "🇭🇳"), ("503", "🇸🇻"),
    ("502", "🇬🇹"), ("380", "🇺🇦"), ("375", "🇧🇾"), ("373", "🇲🇩"), ("372", "🇪🇪"),
    ("371", "🇱🇻"), ("370", "🇱🇹"), ("358", "🇫🇮"), ("353", "🇮🇪"), ("351", "🇵🇹"),
    ("297", "🇦🇼"), ("265", "🇲🇼"), ("263", "🇿🇼"), ("260", "🇿🇲"), ("258", "🇲🇿"),
    ("257", "🇧🇮"), ("256", "🇺🇬"), ("255", "🇹🇿"), ("254", "🇰🇪"), ("252", "🇸🇴"),
    ("251", "🇪🇹"), ("250", "🇷🇼"), ("249", "🇸🇩"), ("244", "🇦🇴"), ("241", "🇬🇦"),
    ("237", "🇨🇲"), ("234", "🇳🇬"), ("233", "🇬🇭"), ("232", "🇸🇱"), ("231", "🇱🇷"),
    ("229", "🇧🇯"), ("228", "🇹🇬"), ("227", "🇳🇪"), ("226", "🇧🇫"), ("225", "🇨🇮"),
    ("224", "🇬🇳"), ("223", "🇲🇱"), ("222", "🇲🇷"), ("221", "🇸🇳"), ("220", "🇬🇲"),
    ("218", "🇱🇾"), ("216", "🇹🇳"), ("213", "🇩🇿"), ("212", "🇲🇦"), ("98", "🇮🇷"),
    ("95", "🇲🇲"), ("94", "🇱🇰"), ("93", "🇦🇫"), ("92", "🇵🇰"), ("91", "🇮🇳"),
    ("90", "🇹🇷"), ("86", "🇨🇳"), ("84", "🇻🇳"), ("82", "🇰🇷"), ("81", "🇯🇵"),
    ("66", "🇹🇭"), ("65", "🇸🇬"), ("64", "🇳🇿"), ("63", "🇵🇭"), ("62", "🇮🇩"),
    ("61", "🇦🇺"), ("60", "🇲🇾"), ("58", "🇻🇪"), ("57", "🇨🇴"), ("56", "🇨🇱"),
    ("55", "🇧🇷"), ("54", "🇦🇷"), ("53", "🇨🇺"), ("52", "🇲🇽"), ("51", "🇵🇪"),
    ("49", "🇩🇪"), ("48", "🇵🇱"), ("47", "🇳🇴"), ("46", "🇸🇪"), ("45", "🇩🇰"),
    ("44", "🇬🇧"), ("43", "🇦🇹"), ("41", "🇨🇭"), ("40", "🇷🇴"), ("39", "🇮🇹"),
    ("36", "🇭🇺"), ("34", "🇪🇸"), ("33", "🇫🇷"), ("32", "🇧🇪"), ("31", "🇳🇱"),
    ("30", "🇬🇷"), ("27", "🇿🇦"), ("20", "🇪🇬"), ("7", "🇷🇺"), ("1", "🇺🇸"),
)


def flag_for_number(number: str) -> str:
    digits = str(number or "").strip().lstrip("+")
    for prefix, flag in _PREFIX_FLAGS:
        if digits.startswith(prefix):
            return flag
    return "🌍"


_PREFIX_COUNTRIES: dict[str, str] = {
    "880": "Bangladesh", "855": "Cambodia", "856": "Laos", "998": "Uzbekistan", "996": "Kyrgyzstan",
    "995": "Georgia", "994": "Azerbaijan", "993": "Turkmenistan", "992": "Tajikistan", "977": "Nepal",
    "976": "Mongolia", "975": "Bhutan", "974": "Qatar", "973": "Bahrain", "972": "Israel",
    "971": "UAE", "970": "Palestine", "968": "Oman", "967": "Yemen", "966": "Saudi Arabia",
    "965": "Kuwait", "964": "Iraq", "963": "Syria", "962": "Jordan", "961": "Lebanon",
    "598": "Uruguay", "595": "Paraguay", "593": "Ecuador", "591": "Bolivia", "509": "Haiti",
    "507": "Panama", "506": "Costa Rica", "505": "Nicaragua", "504": "Honduras", "503": "El Salvador",
    "502": "Guatemala", "380": "Ukraine", "375": "Belarus", "373": "Moldova", "372": "Estonia",
    "371": "Latvia", "370": "Lithuania", "358": "Finland", "353": "Ireland", "351": "Portugal",
    "297": "Aruba", "265": "Malawi", "263": "Zimbabwe", "260": "Zambia", "258": "Mozambique",
    "257": "Burundi", "256": "Uganda", "255": "Tanzania", "254": "Kenya", "252": "Somalia",
    "251": "Ethiopia", "250": "Rwanda", "249": "Sudan", "244": "Angola", "241": "Gabon",
    "237": "Cameroon", "234": "Nigeria", "233": "Ghana", "232": "Sierra Leone", "231": "Liberia",
    "229": "Benin", "228": "Togo", "227": "Niger", "226": "Burkina Faso", "225": "Ivory Coast",
    "224": "Guinea", "223": "Mali", "222": "Mauritania", "221": "Senegal", "220": "Gambia",
    "218": "Libya", "216": "Tunisia", "213": "Algeria", "212": "Morocco", "98": "Iran",
    "95": "Myanmar", "94": "Sri Lanka", "93": "Afghanistan", "92": "Pakistan", "91": "India",
    "90": "Turkey", "86": "China", "84": "Vietnam", "82": "South Korea", "81": "Japan",
    "66": "Thailand", "65": "Singapore", "64": "New Zealand", "63": "Philippines", "62": "Indonesia",
    "61": "Australia", "60": "Malaysia", "58": "Venezuela", "57": "Colombia", "56": "Chile",
    "55": "Brazil", "54": "Argentina", "53": "Cuba", "52": "Mexico", "51": "Peru",
    "49": "Germany", "48": "Poland", "47": "Norway", "46": "Sweden", "45": "Denmark",
    "44": "United Kingdom", "43": "Austria", "41": "Switzerland", "40": "Romania", "39": "Italy",
    "36": "Hungary", "34": "Spain", "33": "France", "32": "Belgium", "31": "Netherlands",
    "30": "Greece", "27": "South Africa", "20": "Egypt", "7": "Russia", "1": "USA",
}


def country_for_range(number: str) -> str:
    digits = str(number or "").strip().lstrip("+")
    for prefix, _flag in _PREFIX_FLAGS:
        if digits.startswith(prefix) and prefix in _PREFIX_COUNTRIES:
            return _PREFIX_COUNTRIES[prefix]
    return "Unknown"


def format_country_with_flag(country: str, number: str = "") -> tuple[str, str]:
    """Return (flag_emoji, 'Flag Country (CODE)') for a country name or phone number."""
    clean = str(country or "Unknown").strip()
    meta = COUNTRY_META.get(clean.lower())
    if meta:
        flag, code = meta
        return flag, f"{flag} {clean} ({code})"
    # Fallback by number dialing prefix
    if number:
        flag = flag_for_number(number)
        return flag, f"{flag} {clean}"
    return "🌍", clean


RANGE_RATES: dict[str, tuple[float, float]] = {
    "393XXX": (0.32, 0.00315),
    "855XXX": (1.04, 0.01035),
    "251XXX": (1.13, 0.01125),
    "2519XXX": (0.0, 0.0),
    "963XXX": (1.13, 0.01125),
    "9639XXX": (1.13, 0.01125),
    "255XXX": (1.53, 0.0153),
    "2491XXX": (1.01, 0.01008),
    "2977XXX": (0.90, 0.009),
    "233XXX": (1.13, 0.01125),
    "237XXX": (0.81, 0.0081),
    "237": (0.81, 0.0081),
    "2588XXX": (1.13, 0.01125),
    "9779XXX": (1.01, 0.01008),
    "2246": (0.90, 0.009),
    "2246XXX": (0.90, 0.009),
    "3752XXX": (1.17, 0.0117),
    "2126XXX": (1.04, 0.01035),
    "9596XXX": (1.17, 0.0117),
    "5939XXX": (1.13, 0.01125),
    "961XXX": (1.04, 0.01035),
    "2222XXX": (1.00, 0.00999),
    "937XXX": (0.90, 0.009),
    "601XXX": (1.17, 0.0117),
    "2290XXX": (0.90, 0.009),
    "9647XXX": (1.22, 0.01215),
    "919XXX": (0.68, 0.00675),
    "260XXX": (0.90, 0.009),
    "2652XXX": (1.13, 0.01125),
    "2189XXX": (1.04, 0.01035),
    "2449XXX": (1.22, 0.01215),
    "223XXX": (1.01, 0.01008),
    "79XXX": (0.90, 0.009),
    "9989XXX": (1.00, 0.00999),
}


def get_rate_for_number(range_code: str = "", number: str = "") -> tuple[float, float]:
    """Return (rate_bdt, rate_usd) for a range_code or matching number prefix."""
    rc = str(range_code or "").strip().upper()
    if rc in RANGE_RATES:
        return RANGE_RATES[rc]
    digits = str(number or "").strip().lstrip("+")
    if digits:
        best_prefix = ""
        best_rate = (0.0, 0.0)
        for code, rate in RANGE_RATES.items():
            prefix = code.rstrip("X")
            if prefix and digits.startswith(prefix) and len(prefix) > len(best_prefix):
                best_prefix = prefix
                best_rate = rate
        if best_prefix:
            return best_rate
    return (0.0, 0.0)


DEFAULT_USER_RATES: dict[str, float] = {
    "393XXX": 0.16,
    "855XXX": 0.60,
    "251XXX": 0.60,
    "2519XXX": 0.00,
    "963XXX": 0.80,
    "9639XXX": 0.80,
    "255XXX": 1.00,
    "2491XXX": 0.50,
    "2977XXX": 0.50,
    "233XXX": 0.60,
    "237XXX": 0.40,
    "237": 0.40,
    "2588XXX": 0.56,
    "9779XXX": 0.50,
    "2246": 0.60,
    "2246XXX": 0.60,
    "3752XXX": 0.60,
    "2126XXX": 0.60,
    "9596XXX": 0.60,
    "5939XXX": 0.60,
    "961XXX": 0.60,
    "2222XXX": 0.60,
    "937XXX": 0.60,
    "601XXX": 0.60,
    "2290XXX": 0.50,
    "9647XXX": 0.50,
    "919XXX": 0.34,
    "260XXX": 0.45,
    "2652XXX": 0.60,
    "2189XXX": 0.50,
    "2449XXX": 0.60,
    "223XXX": 0.50,
    "79XXX": 0.45,
    "9989XXX": 0.50,
}


def get_default_user_rate(range_code: str = "", number: str = "") -> float:
    """Return configured default user BDT rate per OTP (fallback: half of MK rate)."""
    rc = str(range_code or "").strip().upper()
    if rc in DEFAULT_USER_RATES:
        return DEFAULT_USER_RATES[rc]
    digits = str(number or "").strip().lstrip("+")
    if digits:
        best_prefix = ""
        best_rate = -1.0
        for code, rate in DEFAULT_USER_RATES.items():
            prefix = code.rstrip("X")
            if prefix and digits.startswith(prefix) and len(prefix) > len(best_prefix):
                best_prefix = prefix
                best_rate = rate
        if best_prefix and best_rate >= 0.0:
            return best_rate
    mk_bdt, _ = get_rate_for_number(rc, number)
    return round(mk_bdt / 2.0, 2)
