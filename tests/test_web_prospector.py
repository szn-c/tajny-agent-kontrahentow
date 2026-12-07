"""Tests for Phase 5 web prospector, contact enricher, AI harness, and settings API."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote_plus

import httpx
import pytest
from fastapi.testclient import TestClient

from tak.core.ai_harness import (
    TRADE_INTELLIGENCE,
    ContractorSearchHarness,
    ProspectionBrief,
)
from tak.core.contractor_service import ContractorService
from tak.core.registry_client import RegistryClient
from tak.core.web_prospector import (
    WebProspector,
    search_ddgs,
    search_duckduckgo_html,
    search_duckduckgo_lite,
)
from tak.db import init_db
from tak.settings import AiSettings, AppSettings, SearchSettings
from tak.web.app import create_app


def _make_mock_registry(db_path: Path) -> RegistryClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "wykazpodatnikowvat.mf.gov.pl":
            return httpx.Response(
                200,
                json={
                    "result": {
                        "requestId": "req-prosp-1",
                        "subject": {
                            "name": "ŻELBET WROCŁAW SP. Z O.O.",
                            "nip": "5261040828",
                            "statusVat": "Czynny",
                            "regon": "123456789",
                            "krs": "0001045981",
                            "workingAddress": "UL. BETONOWA 5, 50-100 WROCŁAW",
                            "representatives": [{"firstName": "Adam", "lastName": "Nowak"}],
                        },
                    }
                },
            )
        if request.url.host == "api-krs.ms.gov.pl":
            return httpx.Response(
                200,
                json={
                    "odpis": {
                        "rodzaj": "Aktualny",
                        "dane": {
                            "dzial1": {
                                "danePodmiotu": {
                                    "nazwa": "ŻELBET WROCŁAW SP. Z O.O.",
                                    "formaPrawna": "SPÓŁKA Z O.O.",
                                }
                            },
                            "dzial2": {
                                "reprezentacja": {
                                    "sposobReprezentacji": "PREZES ZARZĄDU SAMODZIELNIE."
                                }
                            },
                        },
                    }
                },
            )
        return httpx.Response(404)

    return RegistryClient(
        db_path=db_path,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_ddg_html_and_lite_parsing_and_deduplication(tmp_path: Path) -> None:
    db_path = tmp_path / "tak.db"
    init_db(db_path)
    svc = ContractorService(db_path)
    existing = svc.create_contractor(
        {
            "name": "ISTNIEJĄCA BUDOWA SP. Z O.O.",
            "nip": "5252344078",
            "status": "active",
        }
    )

    u1 = quote_plus("https://zelbet-wroclaw.pl/oferta")
    u2 = quote_plus("https://zelbet-wroclaw.pl/realizacje")
    u_noise_olx = quote_plus("https://www.olx.pl/oferta/ekipa-zelbetowa")
    u_noise_oferteo = quote_plus("https://www.oferteo.pl/zlece-roboty-zelbetowe")
    u_krs_main = quote_plus("https://rejestr.io/krs/1045981/zelbet-wroclaw")
    u_krs_akta = quote_plus("https://rejestr.io/krs/1045981/zelbet-wroclaw/akta")
    u_dissolved = quote_plus("https://www.bizraport.pl/krs/0000415432/stara-spolka")
    u_existing = quote_plus("https://istniejaca-budowa.pl/")

    ddg_html = f"""
    <html><body>
      <div class="result results_links results_links_deep web-result">
        <a class="result__a" href="//duckduckgo.com/l/?uddg={u1}">
          Żelbet Wrocław - konstrukcje żelbetowe i stan surowy
        </a>
        <a class="result__snippet">
          Wykonawca konstrukcji żelbetowych we Wrocławiu. Szalunki, zbrojenia, NIP 5261040828.
        </a>
      </div>
      <div class="result results_links results_links_deep web-result">
        <a class="result__a" href="//duckduckgo.com/l/?uddg={u2}">
          Realizacje Żelbet Wrocław
        </a>
        <a class="result__snippet">Płyty fundamentowe Wrocław.</a>
      </div>
      <div class="result results_links results_links_deep web-result">
        <a class="result__a" href="//duckduckgo.com/l/?uddg={u_noise_olx}">
          Ekipa szuka pracy OLX
        </a>
        <a class="result__snippet">Ogłoszenie OLX.</a>
      </div>
      <div class="result results_links results_links_deep web-result">
        <a class="result__a" href="//duckduckgo.com/l/?uddg={u_noise_oferteo}">
          Zlecę roboty żelbetowe - Oferteo
        </a>
        <a class="result__snippet">Zlecenia od klientów.</a>
      </div>
      <div class="result results_links results_links_deep web-result">
        <a class="result__a" href="//duckduckgo.com/l/?uddg={u_existing}">
          ISTNIEJĄCA BUDOWA SP. Z O.O.
        </a>
        <a class="result__snippet">Konstrukcje żelbetowe Wrocław NIP 5252344078.</a>
      </div>
    </body></html>
    """

    ddg_lite = f"""
    <html><body><table>
      <tr><td>
        <a class="result-link" href="//duckduckgo.com/l/?uddg={u_krs_main}">
          ŻELBET WROCŁAW SP. Z O.O. | Rejestr.io
        </a>
      </td></tr>
      <tr><td class="result-snippet">
        KRS 0001045981, NIP 8992965330, Wrocław, roboty żelbetowe.
      </td></tr>
      <tr><td>
        <a class="result-link" href="//duckduckgo.com/l/?uddg={u_krs_akta}">
          ŻELBET WROCŁAW | Akta rejestrowe | Rejestr.io
        </a>
      </td></tr>
      <tr><td class="result-snippet">Akta rejestrowe MS.</td></tr>
      <tr><td>
        <a class="result-link" href="//duckduckgo.com/l/?uddg={u_dissolved}">
          STARA SPÓŁKA Z O.O. - BizRaport
        </a>
      </td></tr>
      <tr><td class="result-snippet">
        Spółka wykreślona z rejestru w 2024 r. Konstrukcje żelbetowe Wrocław.
      </td></tr>
    </table></body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "html.duckduckgo.com":
            q = request.content.decode("utf-8")
            if "rejestr.io" in q:
                return httpx.Response(200, text="<html><body></body></html>")
            return httpx.Response(200, text=ddg_html)
        if request.url.host == "lite.duckduckgo.com":
            return httpx.Response(200, text=ddg_lite)
        return httpx.Response(404)

    prosp = WebProspector(
        db_path=db_path,
        registry_client=_make_mock_registry(db_path),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    res = prosp.search(
        ProspectionBrief(
            trade_code="KON-01",
            trade_name="Konstrukcja żelbetowa",
            scope="konstrukcje żelbetowe, stan surowy",
            city="Wrocław",
            voivodeship="dolnośląskie",
            sources=["web_direct", "krs_registries"],
            use_ai=False,
        )
    )

    assert res["engine_mode"] == "smart_rules"
    assert "duckduckgo_html" in res["search_provider"]
    assert "duckduckgo_lite" in res["search_provider"]
    cands = res["candidates"]

    urls = [c["url"] for c in cands]
    assert not any("olx.pl" in u or "/zlece-" in u for u in urls)
    # Domain zelbet-wroclaw.pl deduplicated across two URLs
    assert sum(1 for c in cands if c["domain"] == "zelbet-wroclaw.pl") == 1
    # KRS 0001045981 collapsed across /krs and /akta
    assert sum(1 for c in cands if c["krs"] == "0001045981") == 1

    existing_cand = next(c for c in cands if c["nip"] == "5252344078")
    assert existing_cand["already_in_db"] is True
    assert existing_cand["existing_contractor_id"] == existing["id"]

    dissolved_cand = next(c for c in cands if c["krs"] == "0000415432")
    assert any("wykreślona" in w.lower() for w in dissolved_cand["warnings"])
    assert dissolved_cand["score"] < 40

    assert any(p["id"] == "google" for p in res["portal_links"])
    assert any(p["id"] == "panoramafirm" for p in res["portal_links"])


def test_serper_and_brave_search_providers(tmp_path: Path) -> None:
    db_path = tmp_path / "tak.db"
    init_db(db_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "google.serper.dev":
            assert request.headers.get("X-API-KEY") == "serper-secret"
            return httpx.Response(
                200,
                json={
                    "organic": [
                        {
                            "title": "SERPER BUD SP. Z O.O. - Żelbet Kraków",
                            "link": "https://serper-bud.pl/",
                            "snippet": "Konstrukcje żelbetowe Kraków NIP 5261040828.",
                        }
                    ]
                },
            )
        if request.url.host == "api.search.brave.com":
            assert request.headers.get("X-Subscription-Token") == "brave-secret"
            return httpx.Response(
                200,
                json={
                    "web": {
                        "results": [
                            {
                                "title": "BRAVE KONSTRUKCJE Kraków",
                                "url": "https://brave-konstrukcje.pl/",
                                "description": "Stan surowy i żelbet Kraków.",
                            }
                        ]
                    }
                },
            )
        return httpx.Response(404)

    prosp = WebProspector(
        db_path=db_path,
        registry_client=_make_mock_registry(db_path),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    brief = ProspectionBrief(
        trade_code="KON-01",
        city="Kraków",
        sources=["web_direct"],
        use_ai=False,
    )
    serper_res = prosp.search(
        brief,
        settings=AppSettings(search=SearchSettings(serper_api_key="serper-secret", max_queries=1)),
    )
    assert serper_res["search_provider"] == "serper_google"
    assert serper_res["candidates"][0]["domain"] == "serper-bud.pl"

    brave_res = prosp.search(
        brief,
        settings=AppSettings(search=SearchSettings(brave_api_key="brave-secret", max_queries=1)),
    )
    assert brave_res["search_provider"] == "brave_search"
    assert brave_res["candidates"][0]["domain"] == "brave-konstrukcje.pl"


def test_contact_enricher_extracts_nip_krs_email_phone_jsonld_and_subpages(tmp_path: Path) -> None:
    db_path = tmp_path / "tak.db"
    init_db(db_path)

    homepage_html = """
    <html><head>
      <title>Żelbet Wrocław - Strona główna</title>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Organization",
        "name": "ŻELBET WROCŁAW SP. Z O.O.",
        "address": {
          "@type": "PostalAddress",
          "streetAddress": "ul. Betonowa 5",
          "postalCode": "50-100",
          "addressLocality": "Wrocław"
        }
      }
      </script>
    </head><body>
      <nav>
        <a href="/kontakt">Kontakt i wyceny</a>
        <a href="/polityka-prywatnosci">Polityka prywatności</a>
      </nav>
      <p>Nr zlecenia 1234567890 nie jest poprawnym NIP-em.</p>
    </body></html>
    """
    contact_html = """
    <html><body>
      <h1>Dział Ofertowania</h1>
      <a href="mailto:info@zelbet-wroclaw.pl">info</a>
      <a href="mailto:oferty@zelbet-wroclaw.pl">oferty</a>
      <a href="tel:+48713001122">71 300 11 22</a>
    </body></html>
    """
    privacy_html = """
    <html><body>
      <p>Administratorem danych jest ŻELBET WROCŁAW Sp. z o.o., NIP: 526-104-08-28,
      KRS: 0001045981, REGON: 123456789, 50-100 Wrocław.</p>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path in {"", "/"}:
            return httpx.Response(200, text=homepage_html)
        if path == "/kontakt":
            return httpx.Response(200, text=contact_html)
        if path == "/polityka-prywatnosci":
            return httpx.Response(200, text=privacy_html)
        return httpx.Response(404)

    prosp = WebProspector(
        db_path=db_path,
        registry_client=_make_mock_registry(db_path),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    enriched = prosp.enrich_candidate(url="https://zelbet-wroclaw.pl/", verify_registry=True)

    assert enriched["nip"] == "5261040828"  # rejected invalid 1234567890
    assert enriched["krs"] == "0001045981"
    assert enriched["email"] == "oferty@zelbet-wroclaw.pl"  # prioritized over info@
    assert enriched["phone"] == "+48 713 001 122"
    assert enriched["city"] == "Wrocław"
    assert enriched["vat_status"] == "Czynny"
    assert enriched["krs_status"].upper() == "AKTYWNA"
    assert len(enriched["pages_checked"]) == 3


def test_contact_enricher_ssrf_guard_and_antibot_handling(tmp_path: Path) -> None:
    db_path = tmp_path / "tak.db"
    init_db(db_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text='<html><head><script id="anubis_challenge">{}</script></head></html>',
        )

    prosp = WebProspector(
        db_path=db_path,
        registry_client=_make_mock_registry(db_path),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    with pytest.raises(ValueError, match="lokalnym|prywatnym"):
        prosp.enrich_candidate(url="http://127.0.0.1:8080/admin", verify_registry=False)

    with pytest.raises(ValueError, match="http://"):
        prosp.enrich_candidate(url="file:///etc/passwd", verify_registry=False)

    antibot_res = prosp.enrich_candidate(
        url="https://chroniony-portal.pl/firma", verify_registry=False
    )
    assert any("anty-bot" in w.lower() for w in antibot_res["warnings"])


def test_ai_harness_openai_gemini_and_fallback() -> None:
    def openai_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/completions"):
            body = json.loads(request.content.decode("utf-8"))
            user_msg = body["messages"][1]["content"]
            if "Oceń poniższych kandydatów" in user_msg:
                payload = {
                    "evaluations": [
                        {
                            "id": "cand1",
                            "is_real_contractor": True,
                            "company_name": "BETONEX SP. Z O.O.",
                            "city": "Gdańsk",
                            "scope_summary": "Roboty żelbetowe i płyty fundamentowe",
                            "ai_score": 92,
                            "ai_reason": (
                                "Bezpośredni wykonawca konstrukcji żelbetowych "
                                "na Pomorzu."
                            ),
                        }
                    ]
                }
            else:
                payload = {
                    "strategy_notes": "Dobór fraz wykonawczych dla żelbetu na Pomorzu.",
                    "match_keywords": ["żelbetowe", "szalunki", "betonex"],
                    "queries": [
                        {
                            "query": "konstrukcje żelbetowe Gdańsk wykonawca sp. z o.o.",
                            "source_bucket": "web_direct",
                            "label": "Zapytanie AI (strony własne)",
                        }
                    ],
                }
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": json.dumps(payload)}}]},
            )
        return httpx.Response(404)

    harness_oai = ContractorSearchHarness(
        http_client=httpx.Client(transport=httpx.MockTransport(openai_handler))
    )
    ai_cfg = AiSettings(
        enabled=True,
        provider="openai_compatible",
        base_url="https://api.openai.com/v1",
        model="gpt-4o-mini",
        api_key="sk-test-123456",
    )
    brief = ProspectionBrief(trade_code="KON-01", city="Gdańsk", voivodeship="pomorskie")
    plan = harness_oai.plan_search(brief, ai_cfg, max_queries=3)
    assert plan.engine_mode == "ai"
    assert plan.queries[0].query == "konstrukcje żelbetowe Gdańsk wykonawca sp. z o.o."

    ranked, warn = harness_oai.qualify_candidates_with_ai(
        brief,
        [
            {
                "candidate_id": "cand1",
                "company_name": "Betonex",
                "title": "Betonex - żelbet",
                "domain": "betonex.pl",
                "url": "https://betonex.pl/",
                "snippet": "Konstrukcje żelbetowe Gdańsk.",
                "score": 60,
                "reasons": [],
                "warnings": [],
                "result_type": "contractor_site",
            }
        ],
        ai_cfg,
    )
    assert warn == []
    assert ranked[0]["company_name"] == "BETONEX SP. Z O.O."
    assert ranked[0]["score"] > 70
    assert any(r.startswith("AI:") for r in ranked[0]["reasons"])

    # Gemini provider
    def gemini_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "strategy_notes": "Gemini plan",
                                            "match_keywords": ["hvac"],
                                            "queries": [
                                                {
                                                    "query": "instalacje HVAC Poznań wykonawca",
                                                    "source_bucket": "web_direct",
                                                    "label": "Gemini AI",
                                                }
                                            ],
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ]
            },
        )

    harness_gem = ContractorSearchHarness(
        http_client=httpx.Client(transport=httpx.MockTransport(gemini_handler))
    )
    gem_plan = harness_gem.plan_search(
        ProspectionBrief(trade_code="SAN-01", city="Poznań"),
        AiSettings(enabled=True, provider="gemini", model="gemini-2.0-flash", api_key="AIza-test"),
    )
    assert gem_plan.engine_mode == "ai"
    assert "HVAC Poznań" in gem_plan.queries[0].query

    # Graceful fallback on HTTP 500
    harness_fail = ContractorSearchHarness(
        http_client=httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(500)))
    )
    fallback_plan = harness_fail.plan_search(brief, ai_cfg)
    assert fallback_plan.engine_mode == "smart_rules"
    assert len(fallback_plan.queries) >= 1
    assert any("AI Harness niedostępny" in w for w in fallback_plan.warnings)


def test_settings_persistence_and_secret_masking(tmp_app_root: Path) -> None:
    app = create_app(app_root=tmp_app_root)
    client = TestClient(app)

    initial = client.get("/api/settings").json()
    assert initial["ai"]["enabled"] is False
    assert initial["ai"]["has_api_key"] is False

    saved = client.put(
        "/api/settings",
        json={
            "ai": {
                "enabled": True,
                "provider": "openai_compatible",
                "model": "gpt-4o-mini",
                "api_key": "sk-super-secret-9876",
            },
            "search": {
                "serper_api_key": "serp-secret-4321",
                "max_queries": 3,
            },
        },
    ).json()
    assert saved["ai"]["ready"] is True
    assert saved["ai"]["has_api_key"] is True
    assert saved["ai"]["api_key_masked"] == "••••9876"
    assert "api_key" not in saved["ai"]
    assert saved["search"]["serper_key_masked"] == "••••4321"
    assert "serper_api_key" not in saved["search"]

    # Empty key on subsequent PUT preserves existing secrets
    updated = client.put(
        "/api/settings",
        json={"ai": {"model": "gpt-4.1-mini", "api_key": ""}, "search": {"max_queries": 2}},
    ).json()
    assert updated["ai"]["model"] == "gpt-4.1-mini"
    assert updated["ai"]["api_key_masked"] == "••••9876"
    assert updated["search"]["serper_key_masked"] == "••••4321"
    assert updated["search"]["max_queries"] == 2


def test_prospecting_web_api_end_to_end(tmp_app_root: Path) -> None:
    db_path = tmp_app_root / "data" / "tak.db"
    init_db(db_path)
    reg_client = _make_mock_registry(db_path)

    site_u = quote_plus("https://zelbet-pro.pl/")
    ddg_html = f"""
    <html><body>
      <div class="result results_links">
        <a class="result__a" href="//duckduckgo.com/l/?uddg={site_u}">
          ZELBET PRO SP. Z O.O. - Konstrukcje żelbetowe Wrocław
        </a>
        <a class="result__snippet">Wykonawca konstrukcji żelbetowych.</a>
      </div>
    </body></html>
    """
    site_html = """
    <html><head><title>ZELBET PRO SP. Z O.O.</title></head><body>
      <p>E-mail: oferty@zelbet-pro.pl, tel. +48 600 700 800, NIP 5261040828, 50-100 Wrocław.</p>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "html.duckduckgo.com":
            return httpx.Response(200, text=ddg_html)
        if request.url.host == "zelbet-pro.pl":
            return httpx.Response(200, text=site_html)
        return httpx.Response(404)

    prosp = WebProspector(
        db_path=db_path,
        registry_client=reg_client,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    app = create_app(app_root=tmp_app_root, registry_client=reg_client, web_prospector=prosp)
    client = TestClient(app)

    search_resp = client.post(
        "/api/prospecting/search",
        json={
            "trade_code": "KON-01",
            "trade_name": "Konstrukcja żelbetowa",
            "scope": "żelbet",
            "city": "Wrocław",
            "sources": ["web_direct"],
            "use_ai": False,
        },
    )
    assert search_resp.status_code == 200
    cands = search_resp.json()["candidates"]
    assert len(cands) == 1
    assert cands[0]["already_in_db"] is False

    enrich_resp = client.post(
        "/api/prospecting/enrich",
        json={"url": cands[0]["url"], "verify_registry": True},
    )
    assert enrich_resp.status_code == 200
    enriched = enrich_resp.json()
    assert enriched["nip"] == "5261040828"
    assert enriched["email"] == "oferty@zelbet-pro.pl"
    assert enriched["vat_status"] == "Czynny"

    imp_resp = client.post(
        "/api/prospecting/import-candidate",
        json={
            "name": enriched["company_name"],
            "nip": enriched["nip"],
            "krs": enriched["krs"],
            "regon": enriched["regon"],
            "legal_form": enriched["legal_form"],
            "voivodeship": enriched["voivodeship"],
            "city": enriched["city"],
            "address": enriched["address"],
            "website": enriched["website"],
            "email": enriched["email"],
            "phone": enriched["phone"],
            "trade_code": "KON-01",
            "scope_tags": "żelbet",
            "vat_status": enriched["vat_status"],
            "krs_status": enriched["krs_status"],
            "status": "active",
        },
    )
    assert imp_resp.status_code == 200
    assert imp_resp.json()["created"] is True

    listed = client.get("/api/contractors", params={"q": "5261040828"}).json()
    assert len(listed) == 1
    assert listed[0]["website"] == "https://zelbet-pro.pl/"
    assert listed[0]["contacts"][0]["email"] == "oferty@zelbet-pro.pl"


def test_ddg_http_202_and_captcha_raise_and_surface_warnings(tmp_path: Path) -> None:
    db_path = tmp_path / "tak.db"
    init_db(db_path)

    def blocked_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "html.duckduckgo.com":
            return httpx.Response(202, text="<html><body>Rate limited</body></html>")
        if request.url.host == "lite.duckduckgo.com":
            return httpx.Response(
                200,
                text='<div class="anomaly-modal">Bots use DuckDuckGo too</div>',
            )
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(blocked_handler))

    with pytest.raises(RuntimeError, match="202"):
        search_duckduckgo_html("dachy płaskie Poznań", mock_client)

    with pytest.raises(RuntimeError, match="CAPTCHA"):
        search_duckduckgo_lite("dachy płaskie Poznań", mock_client)

    prosp = WebProspector(
        db_path=db_path,
        registry_client=_make_mock_registry(db_path),
        http_client=mock_client,
    )
    res = prosp.search(
        ProspectionBrief(
            trade_code="DAC-01",
            city="Poznań",
            sources=["web_direct"],
            use_ai=False,
        )
    )
    assert res["candidates"] == []
    assert res["search_provider"] == "brak"
    assert any("202" in w for w in res["warnings"])
    assert any("CAPTCHA" in w for w in res["warnings"])


def test_build_deterministic_plan_concise_queries_and_single_region() -> None:
    for code, info in TRADE_INTELLIGENCE.items():
        for syn in info["synonyms"]:
            assert len(syn.split()) <= 4, f"{code} synonym too long: {syn}"

    harness = ContractorSearchHarness()
    plan_city = harness.build_deterministic_plan(
        ProspectionBrief(
            trade_code="DAC-01",
            scope="dachy płaskie membrana PVC papa termozgrzewalna obróbki blacharskie attyki",
            city="Poznań",
            voivodeship="wielkopolskie",
            sources=["web_direct", "b2b_directories", "krs_registries"],
            use_ai=False,
        ),
        max_queries=4,
    )
    queries_by_bucket = {q.source_bucket: [] for q in plan_city.queries}
    for q in plan_city.queries:
        queries_by_bucket[q.source_bucket].append(q.query)
        assert "wielkopolskie" not in q.query
        assert "Poznań" in q.query

    assert "termozgrzewalna" not in queries_by_bucket["web_direct"][0]
    assert "dachy płaskie membrana PVC" in queries_by_bucket["web_direct"][0]
    assert queries_by_bucket["b2b_directories"][0].startswith(
        "(site:panoramafirm.pl OR site:aleo.com) "
    )
    assert queries_by_bucket["krs_registries"][0].startswith("site:rejestr.io/krs ")

    plan_woj = harness.build_deterministic_plan(
        ProspectionBrief(
            trade_code="KON-01",
            city="",
            voivodeship="wielkopolskie",
            sources=["web_direct"],
            use_ai=False,
        ),
        max_queries=2,
    )
    assert all("wielkopolskie" in q.query for q in plan_woj.queries)


def test_search_ddgs_mapping_and_prospector_priority(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, object] = {}

    class FakeDDGS:
        def __init__(self, timeout: int = 12) -> None:
            captured["timeout"] = timeout

        def text(self, query: str, **kwargs: object) -> list[dict[str, str]]:
            captured["query"] = query
            captured["kwargs"] = kwargs
            return [
                {
                    "title": "  BETON-BUD   Wrocław ",
                    "href": "https://beton-bud.pl/oferta",
                    "body": "  Konstrukcje   żelbetowe   Wrocław. ",
                },
                {
                    "title": "Invalid entry",
                    "href": "javascript:void(0)",
                    "body": "skip",
                },
            ]

    monkeypatch.setattr("ddgs.DDGS", FakeDDGS)
    mapped = search_ddgs("konstrukcje żelbetowe Wrocław", limit=5, region="pl-pl")
    assert captured["query"] == "konstrukcje żelbetowe Wrocław"
    assert captured["kwargs"] == {"region": "pl-pl", "max_results": 5, "backend": "auto"}
    assert mapped == [
        {
            "title": "BETON-BUD Wrocław",
            "url": "https://beton-bud.pl/oferta",
            "snippet": "Konstrukcje żelbetowe Wrocław.",
        }
    ]

    db_path = tmp_path / "tak.db"
    init_db(db_path)

    # 1. ddgs_fn succeeds -> provider is 'ddgs' without hitting HTTP mock
    prosp_ddgs = WebProspector(
        db_path=db_path,
        registry_client=_make_mock_registry(db_path),
        http_client=httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(500))),
        ddgs_fn=lambda q, limit=10, region="pl-pl": [
            {
                "title": "DDGS ŻELBET SP. Z O.O.",
                "url": "https://ddgs-zelbet.pl/",
                "snippet": "Roboty żelbetowe Wrocław NIP 5261040828.",
            }
        ],
    )
    res_ok = prosp_ddgs.search(
        ProspectionBrief(trade_code="KON-01", city="Wrocław", sources=["web_direct"], use_ai=False)
    )
    assert res_ok["search_provider"] == "ddgs"
    assert res_ok["candidates"][0]["domain"] == "ddgs-zelbet.pl"

    # 2. ddgs_fn fails -> graceful fallback to DDG HTML with warning
    site_u = quote_plus("https://fallback-zelbet.pl/")
    fallback_html = f"""
    <html><body>
      <div class="result results_links">
        <a class="result__a" href="//duckduckgo.com/l/?uddg={site_u}">FALLBACK ŻELBET</a>
        <a class="result__snippet">Konstrukcje żelbetowe Wrocław.</a>
      </div>
    </body></html>
    """

    def failing_ddgs(q: str, limit: int = 10, region: str = "pl-pl") -> list[dict[str, str]]:
        raise RuntimeError("DDGS timeout")

    prosp_fb = WebProspector(
        db_path=db_path,
        registry_client=_make_mock_registry(db_path),
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, text=fallback_html))
        ),
        ddgs_fn=failing_ddgs,
    )
    res_fb = prosp_fb.search(
        ProspectionBrief(trade_code="KON-01", city="Wrocław", sources=["web_direct"], use_ai=False)
    )
    assert res_fb["search_provider"] == "duckduckgo_html"
    assert any("DDGS niedostępny" in w for w in res_fb["warnings"])
    assert res_fb["candidates"][0]["domain"] == "fallback-zelbet.pl"

