"""Country configuration — the single source of truth for the 11 supported target countries.

The selected country is a CORE part of the research engine, not just a dropdown:
- trends research uses `code` as the geo parameter,
- YouTube search uses `code` as regionCode and `language` as relevanceLanguage,
- keyword expansion adds local-language seed terms,
- channel country evidence is classified against `code`.

Country display names are EXACTLY the 11 supported values. Exactly one country is
selected per research session. Creator locations are never invented: evidence comes
only from YouTube API metadata (snippet.country) and observable content signals.
"""

# Display name -> config. Order is the user-facing dropdown order.
COUNTRY_CONFIG = {
    "Pakistan": {
        "code": "PK", "region": "PK", "language": "ur",
        "local_terms": ["ویڈیو", "کہانی", "ٹپس", "اردو"],
        "script_ranges": [(0x0600, 0x06FF)],  # Arabic script (Urdu)
        "country_terms": ["pakistan", "pakistani", "urdu", "پاکستان"],
    },
    "India": {
        "code": "IN", "region": "IN", "language": "hi",
        "local_terms": ["वीडियो", "कहानी", "टिप्स", "हिंदी"],
        "script_ranges": [(0x0900, 0x097F)],  # Devanagari (Hindi)
        "country_terms": ["india", "indian", "hindi", "भारत"],
    },
    "United Arab Emirates (UAE)": {
        "code": "AE", "region": "AE", "language": "ar",
        "local_terms": ["فيديو", "قصص", "نصائح", "الإمارات"],
        "script_ranges": [(0x0600, 0x06FF)],  # Arabic
        "country_terms": ["uae", "emirates", "dubai", "abu dhabi", "الإمارات"],
    },
    "Saudi Arabia": {
        "code": "SA", "region": "SA", "language": "ar",
        "local_terms": ["فيديو", "قصص", "نصائح", "السعودية"],
        "script_ranges": [(0x0600, 0x06FF)],  # Arabic
        "country_terms": ["saudi", "saudi arabia", "riyadh", "jeddah", "السعودية"],
    },
    "Germany": {
        "code": "DE", "region": "DE", "language": "de",
        "local_terms": ["Videos", "Tipps", "Anleitung", "Erklärt", "Deutsch"],
        "script_ranges": [],
        "country_terms": ["germany", "german", "deutschland", "deutsch"],
    },
    "France": {
        "code": "FR", "region": "FR", "language": "fr",
        "local_terms": ["vidéos", "astuces", "histoire", "expliqué", "français"],
        "script_ranges": [],
        "country_terms": ["france", "french", "français", "paris"],
    },
    "Italy": {
        "code": "IT", "region": "IT", "language": "it",
        "local_terms": ["video", "consigli", "storia", "spiegato", "italiano"],
        "script_ranges": [],
        "country_terms": ["italy", "italian", "italia", "italiano"],
    },
    "United States (USA)": {
        "code": "US", "region": "US", "language": "en",
        "local_terms": ["videos", "tips", "story", "explained"],
        "script_ranges": [],
        "country_terms": ["usa", "united states", "america", "american"],
    },
    "United Kingdom (UK)": {
        "code": "GB", "region": "GB", "language": "en",
        "local_terms": ["videos", "tips", "story", "explained"],
        "script_ranges": [],
        "country_terms": ["uk", "united kingdom", "britain", "british", "england"],
    },
    "Australia": {
        "code": "AU", "region": "AU", "language": "en",
        "local_terms": ["videos", "tips", "story", "explained"],
        "script_ranges": [],
        "country_terms": ["australia", "australian", "aussie", "sydney", "melbourne"],
    },
    "New Zealand": {
        "code": "NZ", "region": "NZ", "language": "en",
        "local_terms": ["videos", "tips", "story", "explained"],
        "script_ranges": [],
        "country_terms": ["new zealand", "kiwi", "auckland", "wellington"],
    },
}

COUNTRIES = list(COUNTRY_CONFIG.keys())

# Backwards-compatible geo lookup (display name -> ISO code).
COUNTRY_GEO = {name: cfg["code"] for name, cfg in COUNTRY_CONFIG.items()}

# Country evidence classifications (stored per channel; never invented).
EVIDENCE_VERIFIED = "Verified country"
EVIDENCE_LIKELY = "Likely target audience"
EVIDENCE_UNCERTAIN = "Country relevance uncertain"
EVIDENCE_TYPES = [EVIDENCE_VERIFIED, EVIDENCE_LIKELY, EVIDENCE_UNCERTAIN]


def get_config(country):
    """Return the config dict for a display name, or None if unsupported."""
    return COUNTRY_CONFIG.get(country)


def code_for(country):
    cfg = COUNTRY_CONFIG.get(country)
    return cfg["code"] if cfg else ""


def classify_country_evidence(api_country, country, text="", matched_country_query=False):
    """Classify a channel's country evidence against the selected country.

    api_country: the channel's snippet.country from the YouTube API (ISO code) or None.
    country: the selected research country display name.
    text: observable channel text (name + description + recent video titles), lowercased
          by the caller or here.
    matched_country_query: True if the channel was discovered via a country-targeted query.

    Returns (evidence_type, country_relevance_score 0..1). Nothing is invented:
    - API country present and equal to the selected country -> Verified country (1.0).
    - API country present but different -> the creator's verified country is elsewhere;
      relevance to the selected country is low and the type stays uncertain (0.15).
      (The actual API country code is stored separately on the channel record.)
    - No API country: strong observable regional signals (country terms, local-language
      script/terms in content, country-targeted query match) -> Likely target audience.
      Weak/no signals -> Country relevance uncertain.
    """
    cfg = COUNTRY_CONFIG.get(country)
    if not cfg:
        return EVIDENCE_UNCERTAIN, 0.25
    selected_code = cfg["code"]
    if api_country:
        if str(api_country).upper() == selected_code:
            return EVIDENCE_VERIFIED, 1.0
        return EVIDENCE_UNCERTAIN, 0.15
    # No API country metadata — rely only on observable content signals.
    text = (text or "").lower()
    signals = 0
    if matched_country_query:
        signals += 1
    if any(term.lower() in text for term in cfg["country_terms"]):
        signals += 1
    raw_text = text or ""
    if cfg["script_ranges"] and any(lo <= ord(ch) <= hi for ch in raw_text for (lo, hi) in cfg["script_ranges"]):
        signals += 1
    elif any(term.lower() in text for term in cfg["local_terms"]):
        signals += 1
    if signals >= 2:
        return EVIDENCE_LIKELY, 0.7
    if signals == 1:
        return EVIDENCE_UNCERTAIN, 0.4
    return EVIDENCE_UNCERTAIN, 0.25
