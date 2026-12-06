"""Polish construction domain intelligence and optional AI/LLM prospection harness."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from tak.config import DEFAULT_TRADES
from tak.settings import AiSettings, is_ai_ready

TRADE_INTELLIGENCE: dict[str, dict[str, Any]] = {
    "ZEM-01": {
        "name": "Roboty ziemne i makroniwelacja",
        "synonyms": [
            "roboty ziemne wykopy niwelacja terenu",
            "makroniwelacja wymiana gruntu wywóz ziemi",
        ],
        "pkd_codes": ["43.12.Z", "43.11.Z"],
        "keywords": [
            "roboty ziemne",
            "wykopy",
            "niwelacja",
            "makroniwelacja",
            "wymiana gruntu",
            "koparki",
            "rozbiórki",
        ],
    },
    "GEO-01": {
        "name": "Geotechnika i fundamenty specjalne",
        "synonyms": [
            "roboty geotechniczne palowanie ściany szczelinowe",
            "fundamenty specjalne mikropale kolumny jet grouting",
        ],
        "pkd_codes": ["43.99.Z", "42.99.Z", "43.13.Z"],
        "keywords": [
            "geotechnika",
            "palowanie",
            "pale",
            "mikropale",
            "ściany szczelinowe",
            "larseny",
            "grodzice",
            "wzmacnianie podłoża",
            "kotwy gruntowe",
        ],
    },
    "KON-01": {
        "name": "Konstrukcja żelbetowa (monolityczna i prefabrykowana)",
        "synonyms": [
            "konstrukcje żelbetowe stan surowy wykonawca",
            "roboty żelbetowe szalunki zbrojenie betonowanie",
        ],
        "pkd_codes": ["41.20.Z", "43.99.Z"],
        "keywords": [
            "żelbet",
            "żelbetowe",
            "żelbetowych",
            "stan surowy",
            "szalunki",
            "zbrojenie",
            "betonowanie",
            "monolityczne",
            "prefabrykaty",
            "płyta fundamentowa",
        ],
    },
    "STA-01": {
        "name": "Konstrukcje stalowe i obudowy hal",
        "synonyms": [
            "konstrukcje stalowe montaż hal płyta warstwowa",
            "wytwórnia konstrukcji stalowych wykonawca",
        ],
        "pkd_codes": ["25.11.Z", "43.99.Z", "41.20.Z"],
        "keywords": [
            "konstrukcje stalowe",
            "stalowe",
            "hale stalowe",
            "płyta warstwowa",
            "obudowa hal",
            "montaż stali",
            "wytwórnia",
        ],
    },
    "MUR-01": {
        "name": "Roboty murowe i działowe",
        "synonyms": [
            "roboty murowe murowanie silka porotherm",
            "ściany murowane działowe stan surowy wykonawca",
        ],
        "pkd_codes": ["43.99.Z", "41.20.Z"],
        "keywords": [
            "roboty murowe",
            "murowe",
            "murowanie",
            "silka",
            "bloczki",
            "ściany działowe",
            "murarze",
        ],
    },
    "DAC-01": {
        "name": "Dachy, pokrycia i hydroizolacje",
        "synonyms": [
            "dachy płaskie papa membrana PVC hydroizolacje",
            "pokrycia dachowe blacha trapezowa wykonawca",
        ],
        "pkd_codes": ["43.91.Z", "43.99.Z"],
        "keywords": [
            "dachy",
            "dachowe",
            "dachy płaskie",
            "hydroizolacje",
            "membrana",
            "papa",
            "blacha trapezowa",
            "dekarskie",
        ],
    },
    "ELE-01": {
        "name": "Elewacje, fasady i ślusarka otworowa",
        "synonyms": [
            "elewacje ocieplenia ETICS fasady wentylowane",
            "stolarka aluminiowa fasady aluminiowe montaż",
        ],
        "pkd_codes": ["43.39.Z", "43.32.Z", "43.99.Z"],
        "keywords": [
            "elewacje",
            "fasady",
            "docieplenia",
            "etics",
            "ślusarka aluminiowa",
            "fasady wentylowane",
            "stolarka",
            "okna aluminiowe",
        ],
    },
    "WYK-01": {
        "name": "Roboty wykończeniowe, posadzki, sufity",
        "synonyms": [
            "posadzki przemysłowe jastrychy wykonawca",
            "zabudowy g-k sufity podwieszane wykończeniowe",
        ],
        "pkd_codes": ["43.33.Z", "43.31.Z", "43.34.Z", "43.39.Z"],
        "keywords": [
            "posadzki",
            "posadzki przemysłowe",
            "jastrychy",
            "sufity podwieszane",
            "g-k",
            "regipsy",
            "tynki",
            "wykończeniowe",
            "glazurnicze",
        ],
    },
    "SAN-01": {
        "name": "Instalacje sanitarne, wod-kan i HVAC",
        "synonyms": [
            "instalacje sanitarne HVAC wentylacja klimatyzacja wykonawca",
            "instalacje wod-kan c.o. kotłownie przemysłowe",
        ],
        "pkd_codes": ["43.22.Z"],
        "keywords": [
            "instalacje sanitarne",
            "hvac",
            "wentylacja",
            "klimatyzacja",
            "wod-kan",
            "centralne ogrzewanie",
            "pompy ciepła",
            "kotłownie",
        ],
    },
    "ELK-01": {
        "name": "Instalacje elektryczne SN/nN i oświetlenie",
        "synonyms": [
            "instalacje elektryczne SN nN rozdzielnice wykonawca",
            "roboty elektryczne oświetlenie przemysłowe stacje trafo",
        ],
        "pkd_codes": ["43.21.Z"],
        "keywords": [
            "instalacje elektryczne",
            "elektryczne",
            "sn/nn",
            "rozdzielnice",
            "stacje trafo",
            "oświetlenie",
            "okablowanie",
            "odgromowa",
        ],
    },
    "TEL-01": {
        "name": "Teletechnika, SSP, SSWiN i BMS",
        "synonyms": [
            "instalacje niskoprądowe teletechnika SSP SSWiN BMS",
            "systemy sygnalizacji pożaru CCTV kontrola dostępu wykonawca",
        ],
        "pkd_codes": ["43.21.Z", "80.20.Z"],
        "keywords": [
            "teletechnika",
            "niskoprądowe",
            "ssp",
            "sswin",
            "bms",
            "cctv",
            "kontrola dostępu",
            "okablowanie strukturalne",
            "ppoz",
        ],
    },
    "DRO-01": {
        "name": "Drogi, sieci zewnętrzne i zagospodarowanie terenu",
        "synonyms": [
            "roboty drogowe nawierzchnie asfaltowe kostka brukowa",
            "sieci zewnętrzne kanalizacja deszczowa wodociągowa",
        ],
        "pkd_codes": ["42.11.Z", "42.21.Z", "43.12.Z"],
        "keywords": [
            "roboty drogowe",
            "drogi",
            "kostka brukowa",
            "asfalt",
            "sieci zewnętrzne",
            "kanalizacja",
            "place manewrowe",
            "zagospodarowanie terenu",
        ],
    },
}

POLISH_VOIVODESHIPS: dict[str, list[str]] = {
    "dolnośląskie": ["wrocław", "wałbrzych", "legnica", "jelenia góra", "lubin"],
    "kujawsko-pomorskie": ["bydgoszcz", "toruń", "włocławek", "grudziądz"],
    "lubelskie": ["lublin", "zamość", "chełm", "biała podlaska"],
    "lubuskie": ["zielona góra", "gorzów wielkopolski", "nowa sól"],
    "łódzkie": ["łódź", "piotrków trybunalski", "pabianice", "tomaszów mazowiecki"],
    "małopolskie": ["kraków", "tarnów", "nowy sącz", "oświęcim"],
    "mazowieckie": ["warszawa", "radom", "płock", "siedlce", "pruszków", "piaseczno"],
    "opolskie": ["opole", "kędzierzyn-koźle", "nysa"],
    "podkarpackie": ["rzeszów", "przemyśl", "stalowa wola", "mielec"],
    "podlaskie": ["białystok", "suwałki", "łomża"],
    "pomorskie": ["gdańsk", "gdynia", "sopot", "słupsk", "trójmiasto", "tczew"],
    "śląskie": [
        "katowice",
        "gliwice",
        "zabrze",
        "sosnowiec",
        "bielsko-biała",
        "częstochowa",
        "tychy",
    ],
    "świętokrzyskie": ["kielce", "ostrowiec świętokrzyski", "starachowice"],
    "warmińsko-mazurskie": ["olsztyn", "elbląg", "ełk"],
    "wielkopolskie": ["poznań", "kalisz", "konin", "piła", "leszno"],
    "zachodniopomorskie": ["szczecin", "koszalin", "stargard", "świnoujście"],
}

NOISE_DOMAINS: frozenset[str] = frozenset(
    {
        "olx.pl",
        "allegro.pl",
        "allegrolokalnie.pl",
        "pracuj.pl",
        "indeed.com",
        "pl.indeed.com",
        "gowork.pl",
        "jooble.org",
        "pl.jooble.org",
        "aplikuj.pl",
        "praca.pl",
        "wikipedia.org",
        "pl.wikipedia.org",
        "youtube.com",
        "youtu.be",
        "facebook.com",
        "m.facebook.com",
        "instagram.com",
        "tiktok.com",
        "linkedin.com",
        "pl.linkedin.com",
        "pinterest.com",
        "castorama.pl",
        "leroymerlin.pl",
        "obi.pl",
        "bricomarche.pl",
        "mrowka.com.pl",
        "ceneo.pl",
        "otodom.pl",
        "domiporta.pl",
        "morizon.pl",
        "gratka.pl",
        "sprzedajemy.pl",
        "reddit.com",
        "wykop.pl",
        "forumbudowlane.pl",
        "muratordom.pl",
        "kb.pl",
        "budujemydom.pl",
    }
)

NOISE_URL_PATTERNS: tuple[str, ...] = (
    "/zlece-",
    "/zlecenia/",
    "/ogloszenia/",
    "/praca/",
    "/oferty-pracy",
    "/blog/",
    "/artykul/",
    "/poradnik/",
    "/wiadomosci/",
    "/akta",
    "/historia",
    "/powiazania",
    "/zarzad",
    "/wspolnicy",
    "/sprawozdania",
)

DISSOLVED_MARKERS: tuple[str, ...] = (
    "wykreślona z rejestru",
    "wykreślony z rejestru",
    "w likwidacji",
    "w upadłości",
    "zawieszona działalność",
    "zakończyła działalność",
)

EXECUTION_SIGNALS: tuple[str, ...] = (
    "wykonawca",
    "podwykonawca",
    "realizacje",
    "oferta",
    "wycena",
    "sp. z o.o.",
    "spółka",
    "zakład",
    "przedsiębiorstwo",
    "usługi budowlane",
    "budownictwo",
    "kontakt",
    "nip",
)

SourceBucket = Literal["web_direct", "b2b_directories", "krs_registries"]


class ProspectionBrief(BaseModel):
    trade_code: str = ""
    trade_name: str = ""
    scope: str = ""
    voivodeship: str = ""
    city: str = ""
    company_profile: str = "dowolny"
    sources: list[SourceBucket] = Field(
        default_factory=lambda: ["web_direct", "b2b_directories", "krs_registries"]
    )
    use_ai: bool = True


class PlannedQuery(BaseModel):
    query: str
    source_bucket: SourceBucket = "web_direct"
    label: str = ""


class SearchPlan(BaseModel):
    engine_mode: Literal["ai", "smart_rules"] = "smart_rules"
    strategy_notes: str = ""
    queries: list[PlannedQuery] = Field(default_factory=list)
    match_keywords: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def resolve_trade_info(trade_code: str, trade_name: str) -> dict[str, Any]:
    code = (trade_code or "").strip().upper()
    if code in TRADE_INTELLIGENCE:
        return {"code": code, **TRADE_INTELLIGENCE[code]}

    name_lower = (trade_name or "").strip().lower()
    if name_lower:
        for tcode, info in TRADE_INTELLIGENCE.items():
            if info["name"].lower() == name_lower or any(
                kw in name_lower for kw in info["keywords"][:3]
            ):
                return {"code": tcode, **info}

    fallback_name = (trade_name or "").strip() or next(
        (t["name"] for t in DEFAULT_TRADES if t["code"] == code),
        "Roboty budowlane",
    )
    tokens = [w for w in re.split(r"[\s,;/()]+", fallback_name.lower()) if len(w) >= 3]
    return {
        "code": code,
        "name": fallback_name,
        "synonyms": [fallback_name],
        "pkd_codes": ["41.20.Z", "43.99.Z"],
        "keywords": tokens or ["budowlane"],
    }


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Model AI zwrócił pustą odpowiedź.")

    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        parsed = json.loads(text[start : end + 1])
        if isinstance(parsed, dict):
            return parsed

    raise ValueError("Odpowiedź AI nie zawiera poprawnego obiektu JSON.")


def call_llm_json(
    ai_settings: AiSettings,
    system_prompt: str,
    user_prompt: str,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Call OpenAI-compatible, Gemini, or Ollama endpoint and parse JSON object."""
    provider = ai_settings.provider
    timeout = ai_settings.timeout_seconds
    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=timeout, follow_redirects=True)

    try:
        if provider == "openai_compatible":
            base = ai_settings.base_url or "https://api.openai.com/v1"
            url = f"{base}/chat/completions"
            headers = {"Content-Type": "application/json"}
            if ai_settings.api_key:
                headers["Authorization"] = f"Bearer {ai_settings.api_key}"
            body: dict[str, Any] = {
                "model": ai_settings.model,
                "temperature": 0.2,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "response_format": {"type": "json_object"},
            }
            resp = client.post(url, headers=headers, json=body, timeout=timeout)
            if resp.status_code == 400 and "response_format" in resp.text.lower():
                body.pop("response_format", None)
                resp = client.post(url, headers=headers, json=body, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            return _extract_json_object(content)

        if provider == "gemini":
            base = ai_settings.base_url or "https://generativelanguage.googleapis.com/v1beta"
            if "openai.com" in base:
                base = "https://generativelanguage.googleapis.com/v1beta"
            model = ai_settings.model or "gemini-2.0-flash"
            url = f"{base}/models/{model}:generateContent"
            resp = client.post(
                url,
                params={"key": ai_settings.api_key},
                headers={"Content-Type": "application/json"},
                json={
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                    "generationConfig": {
                        "temperature": 0.2,
                        "responseMimeType": "application/json",
                    },
                },
                timeout=timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(str(p.get("text", "")) for p in parts)
            return _extract_json_object(text)

        if provider == "ollama":
            base = ai_settings.base_url or "http://127.0.0.1:11434"
            if "openai.com" in base:
                base = "http://127.0.0.1:11434"
            url = f"{base}/api/chat"
            resp = client.post(
                url,
                headers={"Content-Type": "application/json"},
                json={
                    "model": ai_settings.model,
                    "stream": False,
                    "format": "json",
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
                timeout=timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            content = data["message"]["content"]
            return _extract_json_object(content)

        raise ValueError(f"Nieobsługiwany dostawca AI: {provider}")
    finally:
        if owns_client:
            client.close()


def test_ai_connection(
    ai_settings: AiSettings, http_client: httpx.Client | None = None
) -> dict[str, Any]:
    """Quick smoke check that configured LLM endpoint responds with valid JSON."""
    if ai_settings.provider != "ollama" and not ai_settings.api_key:
        raise ValueError("Podaj klucz API dla wybranego dostawcy AI (lub wybierz lokalną Ollamę).")
    if not ai_settings.model:
        raise ValueError("Podaj nazwę modelu AI.")

    res = call_llm_json(
        ai_settings,
        system_prompt="Odpowiadasz wyłącznie poprawnym JSON.",
        user_prompt='Zwróć dokładnie obiekt JSON: {"ok": true, "status": "ready"}',
        http_client=http_client,
    )
    return {"ok": True, "provider": ai_settings.provider, "model": ai_settings.model, "echo": res}


class ContractorSearchHarness:
    """Domain-aware query planner and candidate re-ranker for Polish construction sourcing."""

    def __init__(self, http_client: httpx.Client | None = None) -> None:
        self.http_client = http_client

    def build_deterministic_plan(
        self, brief: ProspectionBrief, max_queries: int = 4
    ) -> SearchPlan:
        trade_info = resolve_trade_info(brief.trade_code, brief.trade_name)
        scope_clean = (brief.scope or "").strip()
        city_clean = (brief.city or "").strip()
        woj_clean = (brief.voivodeship or "").strip().lower()

        region_terms = [p for p in (city_clean, woj_clean) if p]
        region_str = " ".join(region_terms) if region_terms else "Polska"

        primary_synonym = (
            trade_info["synonyms"][0] if trade_info["synonyms"] else trade_info["name"]
        )
        secondary_synonym = (
            trade_info["synonyms"][1]
            if len(trade_info["synonyms"]) > 1
            else primary_synonym
        )
        core_phrase = scope_clean or primary_synonym

        profile_hint = ""
        if brief.company_profile == "spolka_krs":
            profile_hint = '"sp. z o.o."'
        elif brief.company_profile == "duzy_wykonawca":
            profile_hint = "realizacje generalny wykonawca"

        enabled_sources: list[SourceBucket] = list(
            dict.fromkeys(brief.sources or ["web_direct", "b2b_directories", "krs_registries"])
        )

        queries: list[PlannedQuery] = []
        if "web_direct" in enabled_sources:
            q1_parts = [core_phrase, region_str, "wykonawca"]
            if profile_hint:
                q1_parts.append(profile_hint)
            queries.append(
                PlannedQuery(
                    query=" ".join(p for p in q1_parts if p),
                    source_bucket="web_direct",
                    label="Strony własne wykonawców (zapytanie główne)",
                )
            )
            if scope_clean or secondary_synonym != core_phrase:
                alt_term = (
                    f"{secondary_synonym} {scope_clean}".strip()
                    if scope_clean
                    else secondary_synonym
                )
                queries.append(
                    PlannedQuery(
                        query=f"{alt_term} {region_str} podwykonawca kontakt",
                        source_bucket="web_direct",
                        label="Strony własne wykonawców (synonimy branżowe)",
                    )
                )

        if "b2b_directories" in enabled_sources:
            b2b_sites = (
                "(site:aleo.com/pl/firma OR site:pkt.pl/firma "
                "OR site:firmy.net OR site:panoramafirm.pl OR site:oferteo.pl/firma)"
            )
            queries.append(
                PlannedQuery(
                    query=f"{b2b_sites} {core_phrase} {region_str}",
                    source_bucket="b2b_directories",
                    label="Katalogi B2B i portale budowlane",
                )
            )

        if "krs_registries" in enabled_sources:
            queries.append(
                PlannedQuery(
                    query=(
                        "(site:rejestr.io/krs OR site:bizraport.pl/krs) "
                        f"{core_phrase} {region_str}"
                    ),
                    source_bucket="krs_registries",
                    label="Profile spółek KRS / NIP (Rejestr.io, Bizraport)",
                )
            )

        if not queries:
            queries.append(
                PlannedQuery(
                    query=f"{core_phrase} {region_str} wykonawca budowlany",
                    source_bucket="web_direct",
                    label="Strony własne wykonawców",
                )
            )

        keywords: list[str] = []
        for token in re.split(r"[\s,;/()]+", f"{scope_clean} {trade_info['name']}".lower()):
            if len(token) >= 4 and token not in keywords:
                keywords.append(token)
        for kw in trade_info.get("keywords", []):
            if kw.lower() not in keywords:
                keywords.append(kw.lower())

        notes = (
            f"Strategia domenowa TAK dla branży „{trade_info['name']}” "
            f"(obszar: {region_str}, PKD: {', '.join(trade_info.get('pkd_codes', []))})."
        )
        return SearchPlan(
            engine_mode="smart_rules",
            strategy_notes=notes,
            queries=queries[:max_queries],
            match_keywords=keywords[:16],
        )

    def plan_search(
        self,
        brief: ProspectionBrief,
        ai_settings: AiSettings,
        max_queries: int = 4,
    ) -> SearchPlan:
        base_plan = self.build_deterministic_plan(brief, max_queries=max_queries)
        if not brief.use_ai or not is_ai_ready(ai_settings):
            return base_plan

        trade_info = resolve_trade_info(brief.trade_code, brief.trade_name)
        allowed_buckets = list(
            dict.fromkeys(brief.sources or ["web_direct", "b2b_directories", "krs_registries"])
        )

        system_prompt = (
            "Jesteś starszym inżynierem ofertowania i specjalistą ds. zakupów w polskim "
            "Generalnym Wykonawstwie. Tworzysz precyzyjne zapytania do wyszukiwarki internetowej "
            "w celu znalezienia realnych firm podwykonawczych w Polsce. "
            "Nie wymyślaj nazw firm. Zwracaj wyłącznie JSON."
        )
        user_prompt = (
            f"Przygotuj maksymalnie {max_queries} zapytań wyszukiwania (po polsku) dla:\n"
            f"- Branża: {trade_info['name']} (kod: {trade_info.get('code') or 'brak'})\n"
            f"- Szczegółowy zakres / technologia: {brief.scope or 'pełny zakres branży'}\n"
            f"- Miasto / powiat: {brief.city or 'brak'}\n"
            f"- Województwo: {brief.voivodeship or 'cała Polska'}\n"
            f"- Preferowany profil firmy: {brief.company_profile}\n"
            f"- Dozwolone koszyki źródeł (source_bucket): {', '.join(allowed_buckets)}\n\n"
            "Zasady:\n"
            "1. Dla `b2b_directories` użyj operatorów `site:aleo.com/pl/firma OR site:pkt.pl/firma "
            "OR site:firmy.net OR site:panoramafirm.pl`.\n"
            "2. Dla `krs_registries` użyj `site:rejestr.io/krs OR site:bizraport.pl/krs`.\n"
            "3. Unikaj słów dających ogłoszenia o pracę lub zlecenia prywatne (nie 'zlecę').\n"
            "4. Zwróć JSON o strukturze:\n"
            '{"strategy_notes": "krótkie uzasadnienie doboru fraz", '
            '"match_keywords": ["fraza1", "fraza2"], '
            '"queries": [{"query": "...", "source_bucket": "web_direct", "label": "..."}]}'
        )

        try:
            raw = call_llm_json(
                ai_settings,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                http_client=self.http_client,
            )
            ai_queries: list[PlannedQuery] = []
            for item in raw.get("queries") or []:
                if not isinstance(item, dict):
                    continue
                q_str = str(item.get("query") or "").strip()
                if not q_str:
                    continue
                bucket = str(item.get("source_bucket") or "web_direct").strip()
                if bucket not in allowed_buckets:
                    bucket = allowed_buckets[0]
                label = str(item.get("label") or "Zapytanie AI").strip()
                ai_queries.append(
                    PlannedQuery(
                        query=q_str,
                        source_bucket=bucket,  # type: ignore[arg-type]
                        label=label,
                    )
                )

            if not ai_queries:
                raise ValueError("AI nie zwróciło żadnego zapytania.")

            ai_keywords = [
                str(k).strip().lower()
                for k in (raw.get("match_keywords") or [])
                if str(k).strip()
            ]
            merged_keywords = list(dict.fromkeys(ai_keywords + base_plan.match_keywords))[:18]

            return SearchPlan(
                engine_mode="ai",
                strategy_notes=str(raw.get("strategy_notes") or base_plan.strategy_notes).strip(),
                queries=ai_queries[:max_queries],
                match_keywords=merged_keywords,
            )
        except Exception as exc:
            base_plan.warnings.append(
                f"AI Harness niedostępny ({exc}) – użyto inteligentnych reguł branżowych TAK."
            )
            return base_plan

    def qualify_candidates_with_ai(
        self,
        brief: ProspectionBrief,
        candidates: list[dict[str, Any]],
        ai_settings: AiSettings,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        if not brief.use_ai or not is_ai_ready(ai_settings) or not candidates:
            return candidates, []

        shortlist = candidates[:18]
        compact_items = [
            {
                "id": item["candidate_id"],
                "title": item["title"],
                "domain": item["domain"],
                "url": item["url"],
                "snippet": item["snippet"][:260],
                "nip": item.get("nip", ""),
                "krs": item.get("krs", ""),
                "city": item.get("city", ""),
                "result_type": item.get("result_type", ""),
            }
            for item in shortlist
        ]

        trade_info = resolve_trade_info(brief.trade_code, brief.trade_name)
        system_prompt = (
            "Jesteś analitykiem w dziale ofertowania polskiego Generalnego Wykonawcy. "
            "Oceniasz znalezione w internecie wyniki pod kątem przydatności jako podwykonawca "
            "budowlany. Zwracasz wyłącznie poprawny JSON."
        )
        user_prompt = (
            f"Szukana branża: {trade_info['name']}; zakres: {brief.scope or 'ogólny'}; "
            f"region: {brief.city or ''} {brief.voivodeship or 'Polska'}.\n"
            f"Oceń poniższych kandydatów (lista JSON):\n"
            f"{json.dumps(compact_items, ensure_ascii=False)}\n\n"
            "Zwróć JSON: "
            '{"evaluations": [{"id": "...", "is_real_contractor": true, '
            '"company_name": "oczyszczona nazwa firmy", "city": "miasto jeśli znane", '
            '"scope_summary": "krótki zakres wykonawstwa", "ai_score": 0, '
            '"ai_reason": "1 zdanie po polsku dlaczego pasuje lub nie"}]}. '
            "Daj niższy wynik agregatorom, sklepom DIY i spółkom wykreślonym z KRS."
        )

        try:
            raw = call_llm_json(
                ai_settings,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                http_client=self.http_client,
            )
            by_id: dict[str, dict[str, Any]] = {}
            for ev in raw.get("evaluations") or []:
                if isinstance(ev, dict) and ev.get("id"):
                    by_id[str(ev["id"])] = ev

            if not by_id:
                return candidates, []

            enriched: list[dict[str, Any]] = []
            for item in candidates:
                ev = by_id.get(item["candidate_id"])
                if not ev:
                    enriched.append(item)
                    continue
                item_copy = dict(item)
                ai_score = ev.get("ai_score")
                if isinstance(ai_score, (int, float)):
                    clamped = max(0, min(100, int(round(ai_score))))
                    blended = round(0.4 * item["score"] + 0.6 * clamped)
                    item_copy["score"] = max(0, min(100, blended))
                if ev.get("company_name"):
                    item_copy["company_name"] = str(ev["company_name"]).strip()
                if ev.get("city") and not item_copy.get("city"):
                    item_copy["city"] = str(ev["city"]).strip()
                if ev.get("scope_summary"):
                    item_copy["scope_hint"] = str(ev["scope_summary"]).strip()
                reason = str(ev.get("ai_reason") or "").strip()
                if reason:
                    item_copy["reasons"] = [f"AI: {reason}"] + list(item.get("reasons") or [])
                if ev.get("is_real_contractor") is False:
                    prev_warnings = list(item.get("warnings") or [])
                    item_copy["warnings"] = list(
                        dict.fromkeys(prev_warnings + ["AI: niska pewność wykonawcy"])
                    )
                    item_copy["score"] = min(item_copy["score"], 35)
                enriched.append(item_copy)

            enriched.sort(key=lambda c: (-c["score"], c["company_name"].lower()))
            return enriched, []
        except Exception as exc:
            return candidates, [f"Ocena AI pominięta ({exc}) – użyto punktacji deterministycznej."]
