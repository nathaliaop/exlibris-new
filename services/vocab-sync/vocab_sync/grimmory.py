from __future__ import annotations

import logging
import xml.etree.ElementTree as ET

import httpx

from .models import normalize_language_tag
from .state import StateStore

logger = logging.getLogger(__name__)

ATOM_NS = "http://www.w3.org/2005/Atom"
DC_NS = "http://purl.org/dc/elements/1.1/"
DCTERMS_NS = "http://purl.org/dc/terms/"

# Common full names and ISO 639-2/B codes mapped to ISO 639-1 / BCP 47
_LANGUAGE_ALIASES: dict[str, str] = {
    "english": "en",
    "eng": "en",
    "portuguese": "pt",
    "portugues": "pt",
    "português": "pt",
    "por": "pt",
    "brazilian portuguese": "pt-BR",
    "portuguese (brazil)": "pt-BR",
    "french": "fr",
    "français": "fr",
    "fra": "fr",
    "fre": "fr",
    "spanish": "es",
    "español": "es",
    "spa": "es",
    "german": "de",
    "deutsch": "de",
    "deu": "de",
    "ger": "de",
    "italian": "it",
    "italiano": "it",
    "ita": "it",
    "japanese": "ja",
    "jpn": "ja",
    "chinese": "zh",
    "zho": "zh",
    "chi": "zh",
    "korean": "ko",
    "kor": "ko",
    "russian": "ru",
    "rus": "ru",
    "dutch": "nl",
    "nld": "nl",
    "dut": "nl",
}


def canonicalize_book_language(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    alias = _LANGUAGE_ALIASES.get(cleaned.lower())
    if alias:
        return alias
    return normalize_language_tag(cleaned)


def _strip_author_suffix(title: str) -> str:
    """Handle KOReader titles like 'Die with Zero - Bill Perkins'."""
    if " - " in title:
        return title.split(" - ", 1)[0].strip()
    return title.strip()


class GrimmoryLanguageResolver:
    """Resolves deterministic book languages from Grimmory's OPDS catalog."""

    def __init__(
        self,
        state: StateStore,
        opds_url: str = "",
        username: str = "",
        password: str = "",
        miss_ttl_days: int = 1,
        timeout: float = 10.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.state = state
        self.opds_url = opds_url.rstrip("/")
        self.username = username
        self.password = password
        self.miss_ttl_seconds = miss_ttl_days * 86400
        self._client = client or httpx.Client(timeout=timeout)
        self._owns_client = client is None

    @property
    def enabled(self) -> bool:
        return bool(self.opds_url)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def resolve(self, book_title: str | None) -> str | None:
        if not self.enabled or not book_title:
            return None
        title_clean = book_title.strip()
        if not title_clean:
            return None

        cache_key = title_clean.lower()
        hit, cached_lang = self.state.get_cached_book_language(cache_key, self.miss_ttl_seconds)
        if hit:
            return cached_lang

        lang, cacheable = self._fetch_language(title_clean)
        if cacheable:
            self.state.cache_book_language(cache_key, lang)
        return lang

    def _fetch_language(self, book_title: str) -> tuple[str | None, bool]:
        query = _strip_author_suffix(book_title)
        url = f"{self.opds_url}/catalog"
        auth = (self.username, self.password) if self.username else None
        try:
            response = self._client.get(
                url,
                params={"q": query, "size": 10},
                auth=auth,
            )
        except httpx.HTTPError as exc:
            logger.warning("Grimmory OPDS lookup failed for %r: %s", book_title, exc)
            return None, False

        if response.status_code >= 400:
            logger.warning(
                "Grimmory OPDS returned HTTP %d for %r",
                response.status_code,
                book_title,
            )
            return None, False

        try:
            lang = self._extract_language_from_feed(response.text, book_title)
        except ET.ParseError as exc:
            logger.warning("Failed parsing Grimmory OPDS XML for %r: %s", book_title, exc)
            return None, False

        return lang, True

    @staticmethod
    def _extract_language_from_feed(xml_text: str, book_title: str) -> str | None:
        root = ET.fromstring(xml_text)
        target_full = book_title.strip().lower()
        target_short = _strip_author_suffix(book_title).lower()

        exact_langs: set[str] = set()
        short_langs: set[str] = set()

        for entry in root.findall(f"{{{ATOM_NS}}}entry"):
            title_el = entry.find(f"{{{ATOM_NS}}}title")
            if title_el is None or not title_el.text:
                continue
            entry_title = title_el.text.strip().lower()
            entry_short = _strip_author_suffix(entry_title)

            lang_el = entry.find(f"{{{DCTERMS_NS}}}language")
            if lang_el is None:
                lang_el = entry.find(f"{{{DC_NS}}}language")
            if lang_el is None or not lang_el.text:
                continue
            lang = canonicalize_book_language(lang_el.text)
            if not lang:
                continue

            if entry_title == target_full:
                exact_langs.add(lang)
            elif entry_title == target_short or entry_short == target_short:
                short_langs.add(lang)

        # Only return a language when it's deterministic (unambiguous).
        if len(exact_langs) == 1:
            return next(iter(exact_langs))
        if not exact_langs and len(short_langs) == 1:
            return next(iter(short_langs))
        return None
