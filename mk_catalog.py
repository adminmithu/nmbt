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
                if not s or s.lower() in seen or s.lower() in ("all platforms", "all", "other", "-") or (s.isdigit() and len(s) >= 6):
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
                result.append(CountryRange(c.label, c.country, c.range_code, c.services))

    # Append live ranges discovered from MK, MiahSMS (MS:), StexSMS (SX:), or VoltxSMS (VX:)
    # Group by base_country so multiple ranges for the same country show as (1), (2), (3)
    pending_dyn: list[tuple[str, str, str, str, str, tuple[str, ...]]] = []
    panel_country_counts: dict[str, int] = {}
    if include_mk:
        for c in result:
            k = c.country.strip().lower()
            panel_country_counts[k] = panel_country_counts.get(k, 0) + 1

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

            panel = "sx" if is_sx else ("ms" if is_ms else ("vx" if is_vx else "mk"))
            raw_code = code[3:] if (is_vx or is_ms or is_sx) else code
            raw_country = str(row.get("country") or "").strip()
            base_country = raw_country.replace("💠", "").replace("🔹", "").replace("⚡", "").replace("🔸", "").replace("❇️", "").strip()
            if not base_country or base_country.lower() == "unknown" or any(ch.isdigit() for ch in base_country):
                resolved = country_for_range(raw_code)
                if resolved != "Unknown":
                    base_country = resolved
            if not base_country or base_country.lower() == "unknown":
                base_country = raw_code

            svcs_raw = str(row.get("services") or "All Platforms")
            if "all" in svcs_raw.lower():
                svcs = _ALL
            else:
                svcs = tuple(s.strip() for s in svcs_raw.split(",") if s.strip()) or _ALL
            if not (service_name == "All Platforms" or any(s.lower() == service_name.lower() for s in svcs)):
                continue

            dedup_key = base_country.lower()
            panel_country_counts[dedup_key] = panel_country_counts.get(dedup_key, 0) + 1
            pending_dyn.append((dedup_key, base_country, code, raw_code, panel, svcs))

    panel_country_idx: dict[str, int] = {}
    if include_mk:
        for c in result:
            k = c.country.strip().lower()
            panel_country_idx[k] = panel_country_idx.get(k, 0) + 1

    for dedup_key, base_country, code, raw_code, _panel, svcs in pending_dyn:
        total = panel_country_counts.get(dedup_key, 1)
        idx = panel_country_idx.get(dedup_key, 0) + 1
        panel_country_idx[dedup_key] = idx
        num_suffix = f" ({idx})" if total > 1 else ""
        country_disp = f"{base_country}{num_suffix}"
        flag, _ = format_country_with_flag(base_country, raw_code)
        result.append(CountryRange(f"{flag} {country_disp}", country_disp, code, svcs))

    return result


def find_country_by_label(
    label: str,
    dynamic_rows: list[dict] | None = None,
    service_name: str | None = None,
) -> CountryRange | None:
    clean = label.replace("🔥", "").strip().lower()
    clean_no_badge = clean.replace("💠", "").replace("🔹", "").replace("⚡", "").replace("🔸", "").replace("❇️", "").strip()
    for c in MK_CATALOG:
        if c.label.lower() in (clean, clean_no_badge) or c.country.lower() in (clean, clean_no_badge) or c.range_code.lower() == clean:
            return c
    if dynamic_rows:
        # Check numbered labels per base_country as well as direct labels
        panel_counts: dict[str, int] = {}
        parsed: list[tuple[str, str, str, str]] = []
        for row in dynamic_rows:
            if not row.get("is_active", 1):
                continue
            if service_name and service_name != "All Platforms":
                svcs_raw = str(row.get("services") or "All Platforms")
                if "all" not in svcs_raw.lower():
                    svcs_list = [s.strip().lower() for s in svcs_raw.split(",") if s.strip()]
                    if service_name.lower() not in svcs_list:
                        continue
            code = str(row["range_code"])
            has_pref = code.startswith(("S2:", "VX:", "MS:", "SX:"))
            raw_code = code[3:] if has_pref else code
            raw_country = str(row.get("country") or "Unknown").strip()
            base_country = raw_country.replace("💠", "").replace("🔹", "").replace("⚡", "").replace("🔸", "").replace("❇️", "").strip()
            if not base_country or base_country.lower() == "unknown" or any(ch.isdigit() for ch in base_country):
                resolved = country_for_range(raw_code)
                if resolved != "Unknown":
                    base_country = resolved
            if not base_country or base_country.lower() == "unknown":
                base_country = raw_code
            k = base_country.lower()
            panel_counts[k] = panel_counts.get(k, 0) + 1
            parsed.append((k, base_country, code, raw_code))

        panel_idx: dict[str, int] = {}
        for k, base_country, code, raw_code in parsed:
            total = panel_counts.get(k, 1)
            idx = panel_idx.get(k, 0) + 1
            panel_idx[k] = idx
            flag, _ = format_country_with_flag(base_country, raw_code)
            lbl_plain = f"{flag} {base_country}"
            lbl_num = f"{flag} {base_country} ({idx})" if total > 1 else lbl_plain
            if clean_no_badge in (
                lbl_num.lower(),
                lbl_plain.lower(),
                f"{base_country} ({idx})".lower(),
                base_country.lower(),
                code.lower(),
                raw_code.lower(),
            ):
                return CountryRange(lbl_num, base_country, code, _ALL)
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
    "andorra": ("🇦🇩", "AD"), "belize": ("🇧🇿", "BZ"), "bhutan": ("🇧🇹", "BT"),
    "botswana": ("🇧🇼", "BW"), "brunei": ("🇧🇳", "BN"), "cape verde": ("🇨🇻", "CV"),
    "central african republic": ("🇨🇫", "CF"), "comoros": ("🇰🇲", "KM"), "dr congo": ("🇨🇩", "CD"),
    "equatorial guinea": ("🇬🇶", "GQ"), "eritrea": ("🇪🇷", "ER"), "eswatini": ("🇸🇿", "SZ"),
    "fiji": ("🇫🇯", "FJ"), "gibraltar": ("🇬🇮", "GI"), "guinea-bissau": ("🇬🇼", "GW"),
    "guyana": ("🇬🇾", "GY"), "iceland": ("🇮🇸", "IS"), "kosovo": ("🇽🇰", "XK"),
    "lesotho": ("🇱🇸", "LS"), "luxembourg": ("🇱🇺", "LU"), "macau": ("🇲🇴", "MO"),
    "maldives": ("🇲🇻", "MV"), "malta": ("🇲🇹", "MT"), "mauritius": ("🇲🇺", "MU"),
    "monaco": ("🇲🇨", "MC"), "montenegro": ("🇲🇪", "ME"), "namibia": ("🇳🇦", "NA"),
    "north korea": ("🇰🇵", "KP"), "papua new guinea": ("🇵🇬", "PG"), "reunion": ("🇷🇪", "RE"),
    "samoa": ("🇼🇸", "WS"), "sao tome": ("🇸🇹", "ST"), "seychelles": ("🇸🇨", "SC"),
    "slovakia": ("🇸🇰", "SK"), "solomon islands": ("🇸🇧", "SB"), "suriname": ("🇸🇷", "SR"),
    "timor-leste": ("🇹🇱", "TL"), "tonga": ("🇹🇴", "TO"), "vanuatu": ("🇻🇺", "VU"),
    "zambia": ("🇿🇲", "ZM"), "zimbabwe": ("🇿🇼", "ZW"),
}

_PREFIX_FLAGS: tuple[tuple[str, str], ...] = (
    ("886", "🇹🇼"), ("880", "🇧🇩"), ("856", "🇱🇦"), ("855", "🇰🇭"), ("853", "🇲🇴"), ("852", "🇭🇰"), ("850", "🇰🇵"),
    ("998", "🇺🇿"), ("996", "🇰🇬"), ("995", "🇬🇪"), ("994", "🇦🇿"), ("993", "🇹🇲"), ("992", "🇹🇯"), ("977", "🇳🇵"),
    ("976", "🇲🇳"), ("975", "🇧🇹"), ("974", "🇶🇦"), ("973", "🇧🇭"), ("972", "🇮🇱"),
    ("971", "🇦🇪"), ("970", "🇵🇸"), ("968", "🇴🇲"), ("967", "🇾🇪"), ("966", "🇸🇦"),
    ("965", "🇰🇼"), ("964", "🇮🇶"), ("963", "🇸🇾"), ("962", "🇯🇴"), ("961", "🇱🇧"), ("960", "🇲🇻"),
    ("685", "🇼🇸"), ("679", "🇫🇯"), ("678", "🇻🇺"), ("677", "🇸🇧"), ("676", "🇹🇴"), ("675", "🇵🇬"), ("673", "🇧🇳"), ("670", "🇹🇱"),
    ("598", "🇺🇾"), ("597", "🇸🇷"), ("595", "🇵🇾"), ("593", "🇪🇨"), ("592", "🇬🇾"), ("591", "🇧🇴"), ("509", "🇭🇹"), ("508", "🇵🇲"),
    ("507", "🇵🇦"), ("506", "🇨🇷"), ("505", "🇳🇮"), ("504", "🇭🇳"), ("503", "🇸🇻"),
    ("502", "🇬🇹"), ("501", "🇧🇿"), ("421", "🇸🇰"), ("420", "🇨🇿"),
    ("389", "🇲🇰"), ("387", "🇧🇦"), ("386", "🇸🇮"), ("385", "🇭🇷"), ("383", "🇽🇰"), ("382", "🇲🇪"), ("381", "🇷🇸"),
    ("380", "🇺🇦"), ("377", "🇲🇨"), ("376", "🇦🇩"), ("375", "🇧🇾"), ("374", "🇦🇲"), ("373", "🇲🇩"), ("372", "🇪🇪"),
    ("371", "🇱🇻"), ("370", "🇱🇹"), ("359", "🇧🇬"), ("358", "🇫🇮"), ("357", "🇨🇾"), ("356", "🇲🇹"), ("355", "🇦🇱"),
    ("354", "🇮🇸"), ("353", "🇮🇪"), ("352", "🇱🇺"), ("351", "🇵🇹"), ("350", "🇬🇮"),
    ("297", "🇦🇼"), ("291", "🇪🇷"), ("269", "🇰🇲"), ("268", "🇸🇿"), ("267", "🇧🇼"), ("266", "🇱🇸"),
    ("265", "🇲🇼"), ("264", "🇳🇦"), ("263", "🇿🇼"), ("262", "🇷🇪"), ("261", "🇲🇬"), ("260", "🇿🇲"),
    ("258", "🇲🇿"), ("257", "🇧🇮"), ("256", "🇺🇬"), ("255", "🇹🇿"), ("254", "🇰🇪"), ("253", "🇩🇯"), ("252", "🇸🇴"),
    ("251", "🇪🇹"), ("250", "🇷🇼"), ("249", "🇸🇩"), ("248", "🇸🇨"), ("245", "🇬🇼"), ("244", "🇦🇴"),
    ("243", "🇨🇩"), ("242", "🇨🇬"), ("241", "🇬🇦"), ("240", "🇬🇶"), ("239", "🇸🇹"), ("238", "🇨🇻"),
    ("237", "🇨🇲"), ("236", "🇨🇫"), ("235", "🇹🇩"), ("234", "🇳🇬"), ("233", "🇬🇭"), ("232", "🇸🇱"), ("231", "🇱🇷"), ("230", "🇲🇺"),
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
    "886": "Taiwan", "880": "Bangladesh", "856": "Laos", "855": "Cambodia", "853": "Macau", "852": "Hong Kong", "850": "North Korea",
    "998": "Uzbekistan", "996": "Kyrgyzstan", "995": "Georgia", "994": "Azerbaijan", "993": "Turkmenistan", "992": "Tajikistan", "977": "Nepal",
    "976": "Mongolia", "975": "Bhutan", "974": "Qatar", "973": "Bahrain", "972": "Israel",
    "971": "UAE", "970": "Palestine", "968": "Oman", "967": "Yemen", "966": "Saudi Arabia",
    "965": "Kuwait", "964": "Iraq", "963": "Syria", "962": "Jordan", "961": "Lebanon", "960": "Maldives",
    "685": "Samoa", "679": "Fiji", "678": "Vanuatu", "677": "Solomon Islands", "676": "Tonga", "675": "Papua New Guinea", "673": "Brunei", "670": "Timor-Leste",
    "598": "Uruguay", "597": "Suriname", "595": "Paraguay", "593": "Ecuador", "592": "Guyana", "591": "Bolivia", "509": "Haiti", "508": "Saint Pierre",
    "507": "Panama", "506": "Costa Rica", "505": "Nicaragua", "504": "Honduras", "503": "El Salvador",
    "502": "Guatemala", "501": "Belize", "421": "Slovakia", "420": "Czechia",
    "389": "North Macedonia", "387": "Bosnia", "386": "Slovenia", "385": "Croatia", "383": "Kosovo", "382": "Montenegro", "381": "Serbia",
    "380": "Ukraine", "377": "Monaco", "376": "Andorra", "375": "Belarus", "374": "Armenia", "373": "Moldova", "372": "Estonia",
    "371": "Latvia", "370": "Lithuania", "359": "Bulgaria", "358": "Finland", "357": "Cyprus", "356": "Malta", "355": "Albania",
    "354": "Iceland", "353": "Ireland", "352": "Luxembourg", "351": "Portugal", "350": "Gibraltar",
    "297": "Aruba", "291": "Eritrea", "269": "Comoros", "268": "Eswatini", "267": "Botswana", "266": "Lesotho",
    "265": "Malawi", "264": "Namibia", "263": "Zimbabwe", "262": "Reunion", "261": "Madagascar", "260": "Zambia",
    "258": "Mozambique", "257": "Burundi", "256": "Uganda", "255": "Tanzania", "254": "Kenya", "253": "Djibouti", "252": "Somalia",
    "251": "Ethiopia", "250": "Rwanda", "249": "Sudan", "248": "Seychelles", "245": "Guinea-Bissau", "244": "Angola",
    "243": "DR Congo", "242": "Congo", "241": "Gabon", "240": "Equatorial Guinea", "239": "Sao Tome", "238": "Cape Verde",
    "237": "Cameroon", "236": "Central African Republic", "235": "Chad", "234": "Nigeria", "233": "Ghana", "232": "Sierra Leone", "231": "Liberia", "230": "Mauritius",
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
    digits = "".join(ch for ch in str(number or "") if ch.isdigit())
    for prefix, _flag in _PREFIX_FLAGS:
        if digits.startswith(prefix) and prefix in _PREFIX_COUNTRIES:
            return _PREFIX_COUNTRIES[prefix]
    return "Unknown"


def format_country_with_flag(country: str, number: str = "") -> tuple[str, str]:
    """Return (flag_emoji, 'Flag Country (CODE)') for a country name or phone number."""
    clean = str(country or "").strip()
    if (not clean or clean.lower() == "unknown" or any(ch.isdigit() for ch in clean)) and number:
        resolved = country_for_range(number)
        if resolved != "Unknown":
            clean = resolved
    if not clean:
        clean = "Unknown"
    meta = COUNTRY_META.get(clean.lower())
    if meta:
        flag, code = meta
        return flag, f"{flag} {clean} ({code})"
    # Fallback by number dialing prefix
    if number:
        flag = flag_for_number(number)
        return flag, f"{flag} {clean}"
    return "🌍", clean


# Prime's fallback when an API sends no provider rate:
# provider (admin) gets 1.53 tk/code, user gets 1 tk/code, profit 0.53.
# Admin can change both per country from Admin Panel -> Set Rate.
DEFAULT_PROVIDER_RATE_BDT = 1.53
DEFAULT_USER_RATE_BDT = 1.0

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
    return (DEFAULT_PROVIDER_RATE_BDT, round(DEFAULT_PROVIDER_RATE_BDT / 100.0, 5))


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
    # Known provider rate in the static table: user gets about half.
    # Unknown (e.g. Nigeria): Prime's default user rate is 1 tk/code.
    if rc in RANGE_RATES:
        return round(RANGE_RATES[rc][0] / 2.0, 2)
    digits = str(number or "").strip().lstrip("+")
    for code, rate in RANGE_RATES.items():
        prefix = code.rstrip("X")
        if prefix and digits.startswith(prefix):
            return round(rate[0] / 2.0, 2)
    return DEFAULT_USER_RATE_BDT
