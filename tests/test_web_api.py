"""End-to-end FastAPI TestClient and desktop launcher unit tests."""

from __future__ import annotations

import logging
import sys
from email.message import EmailMessage
from logging.handlers import RotatingFileHandler
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from test_pades_and_nda_gate import _build_signed_pdf, _generate_self_signed_rsa

from tak.core.registry_client import RegistryClient
from tak.launcher import (
    build_uvicorn_config,
    configure_launcher_logging,
    find_app_browser,
    find_free_port,
)
from tak.web.app import create_app


def _make_mock_registry(db_path: Path) -> RegistryClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "wykazpodatnikowvat.mf.gov.pl":
            return httpx.Response(
                200,
                json={
                    "result": {
                        "requestId": "req-web-1",
                        "subject": {
                            "name": "BUDPOL SP. Z O.O.",
                            "nip": "5252344078",
                            "statusVat": "Czynny",
                            "regon": "012345678",
                            "krs": "0000006865",
                            "workingAddress": "UL. PROSTA 1, 00-100 WARSZAWA",
                            "representatives": [{"firstName": "Jan", "lastName": "Kowalski"}],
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
                                    "nazwa": "BUDPOL SP. Z O.O.",
                                    "formaPrawna": "SPÓŁKA Z O.O.",
                                }
                            },
                            "dzial2": {
                                "reprezentacja": {
                                    "sposobReprezentacji": "JEDNOOSOBOWO PREZES ZARZĄDU."
                                }
                            },
                        },
                    }
                },
            )
        return httpx.Response(404)

    return RegistryClient(
        db_path=db_path, http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )


def test_full_non_nda_and_nda_web_flows(tmp_app_root: Path) -> None:
    shutdown_called = {"flag": False}
    reg_client = _make_mock_registry(tmp_app_root / "data" / "tak.db")
    app = create_app(
        app_root=tmp_app_root,
        registry_client=reg_client,
        shutdown_callback=lambda: shutdown_called.update({"flag": True}),
    )
    client = TestClient(app)

    # 1. Static UI & Health
    assert client.get("/api/health").status_code == 200
    idx_resp = client.get("/")
    assert idx_resp.status_code == 200
    assert "Tajny Agent Kontrahentów" in idx_resp.text
    assert client.get("/static/app.js").status_code == 200

    # 2. Trades list
    assert len(client.get("/api/trades").json()) >= 12

    # 3. Verify NIP/KRS & create contractor + search + export
    ver = client.post("/api/registry/verify", json={"nip": "5252344078"})
    assert ver.status_code == 200
    assert ver.json()["vat_status"] == "Czynny"

    created_c = client.post(
        "/api/contractors",
        json={
            "name": "BUDPOL SP. Z O.O.",
            "nip": "5252344078",
            "krs": "0000006865",
            "rating": 5,
            "trades": [{"trade_code": "KON-01", "scope_tags": "żelbet"}],
            "contacts": [
                {"full_name": "Jan Kowalski", "email": "oferty@budpol.pl", "is_primary": True}
            ],
        },
    )
    assert created_c.status_code == 200
    cid = created_c.json()["id"]

    listed = client.get("/api/contractors", params={"trade": "KON-01", "q": "żelbet"})
    assert len(listed.json()) == 1
    assert client.get("/api/contractors/export").status_code == 200

    # Anonymous query generator
    aq = client.post(
        "/api/contractors/search-queries",
        json={"trade_name": "Żelbet", "city": "Wrocław"},
    )
    assert aq.status_code == 200
    assert "Wrocław" in aq.json()["llm_prompt"]

    # 4. Create non-NDA project -> NDA endpoints must reject with 400
    proj_std = client.post(
        "/api/projects",
        json={
            "project_code": "STD-2026",
            "project_name": "Magazyn Wrocław",
            "requires_nda": False,
            "offer_deadline": "2026-12-22",
            "packages": [{"code": "KON-01", "name": "Żelbet", "doc_subfolders": ["01_K"]}],
        },
    )
    assert proj_std.status_code == 200
    assert client.post(
        "/api/projects/STD-2026/nda/inspect",
        files={"file": ("nda.pdf", b"%PDF-1.4", "application/pdf")},
    ).status_code == 400

    # Generate draft .eml for selected contractor & download
    drafts_resp = client.post(
        "/api/projects/STD-2026/drafts/generate",
        json={"package_code": "KON-01", "stage": 1, "contractor_ids": [cid]},
    )
    assert drafts_resp.status_code == 200
    dl_url = drafts_resp.json()["drafts"][0]["download_url"]
    assert client.get(dl_url).status_code == 200

    # Audit .eml and commit to Rejestr_RFQ.xlsx
    eml = EmailMessage()
    eml["Subject"] = "[KON-01] Zapytanie ofertowe"
    eml["To"] = "oferty@budpol.pl"
    eml.set_content("Termin składania ofert: 22.12.2026", charset="utf-8")

    audit_resp = client.post(
        "/api/projects/STD-2026/audit",
        data={"stage": "1"},
        files=[("files", ("zapytanie.eml", eml.as_bytes(), "message/rfc822"))],
    )
    assert audit_resp.status_code == 200
    report = audit_resp.json()["reports"][0]
    assert report["status"] == "PASS"

    commit_resp = client.post(
        "/api/projects/STD-2026/registry/commit",
        json={"rows": [report["suggested_row"]]},
    )
    assert commit_resp.status_code == 200
    assert commit_resp.json()["committed"] == 1
    assert client.get("/api/projects/STD-2026/registry").json()["rows"][0]["nip"] == "5252344078"
    assert client.get("/api/projects/STD-2026/registry/download").status_code == 200

    # Update contractor cooperation history
    c_detail = client.get(f"/api/contractors/{cid}").json()
    assert len(c_detail["history"]) == 1
    hid = c_detail["history"][0]["id"]
    assert client.patch(
        f"/api/history/{hid}",
        json={"offer_received": True, "offer_amount_pln": 99000.0},
    ).status_code == 200

    # Sync .docx deadlines
    assert client.post("/api/projects/STD-2026/templates/update-deadlines").status_code == 200

    # 5. NDA project flow (upload reference NDA, inspect signed PDF, approve Stage 2)
    proj_nda = client.post(
        "/api/projects",
        json={
            "project_code": "NDA-2026",
            "project_name": "Obiekt Poufny",
            "requires_nda": True,
            "offer_deadline": "2026-12-30",
            "nda_deadline": "2026-12-15",
            "packages": [{"code": "KON-01", "name": "Żelbet", "doc_subfolders": ["01_PZT"]}],
            "stage1_forbidden_terms": ["Obiekt Poufny"],
        },
    )
    assert proj_nda.status_code == 200
    assert (
        client.post(
            "/api/projects/NDA-2026/nda-reference",
            files={"file": ("NDA_Wzor.pdf", b"nda-ref-bytes", "application/pdf")},
        ).status_code
        == 200
    )

    key, cert = _generate_self_signed_rsa("Jan Kowalski")
    signed_pdf = _build_signed_pdf("NDA KRS 0000006865 NIP 5252344078", key, cert)
    insp = client.post(
        "/api/projects/NDA-2026/nda/inspect",
        data={"company_name": "BUDPOL"},
        files={"file": ("signed_nda.pdf", signed_pdf, "application/pdf")},
    )
    assert insp.status_code == 200
    assert insp.json()["has_valid_signature"] is True

    app_resp = client.post(
        "/api/projects/NDA-2026/nda/approve",
        json={
            "package_code": "KON-01",
            "company_name": "BUDPOL SP. Z O.O.",
            "recipient_email": "oferty@budpol.pl",
            "nip": "5252344078",
        },
    )
    assert app_resp.status_code == 200
    assert client.get(app_resp.json()["download_url"]).status_code == 200

    # Shutdown callback
    assert client.post("/api/shutdown").status_code == 200
    assert shutdown_called["flag"] is True


def test_launcher_port_and_browser_detection(monkeypatch) -> None:
    port = find_free_port(preferred=0, host="127.0.0.1")
    assert 1024 <= port <= 65535

    monkeypatch.setattr(
        "shutil.which",
        lambda name: "/usr/bin/google-chrome" if name == "google-chrome" else None,
    )
    assert find_app_browser() == "/usr/bin/google-chrome"

    monkeypatch.setattr(
        "shutil.which",
        lambda name: "C:\\Edge\\msedge.exe" if name == "msedge" else None,
    )
    assert find_app_browser() == "C:\\Edge\\msedge.exe"


def test_launcher_windowed_mode_without_stdio(monkeypatch, tmp_app_root: Path) -> None:
    app = create_app(app_root=tmp_app_root)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    log_path: Path | None = None
    try:
        # Must succeed even while sys.stdout and sys.stderr are None (console=False)
        cfg = build_uvicorn_config(app, port=0)
        cfg.load()
        assert cfg.loaded is True

        log_path = configure_launcher_logging(tmp_app_root)
        assert sys.stdout is not None and sys.stdout.isatty() is False
        assert sys.stderr is not None and sys.stderr.isatty() is False
        assert log_path == tmp_app_root / "data" / "tak.log"

        logging.getLogger("tak.test").info("windowed-smoke-ok")
        for handler in logging.getLogger().handlers:
            handler.flush()
        assert "windowed-smoke-ok" in log_path.read_text(encoding="utf-8")
    finally:
        for stream in (sys.stdout, sys.stderr):
            if stream is not None:
                stream.close()
        if log_path is not None:
            resolved_log = log_path.resolve()
            root_logger = logging.getLogger()
            for handler in list(root_logger.handlers):
                if (
                    isinstance(handler, RotatingFileHandler)
                    and Path(handler.baseFilename).resolve() == resolved_log
                ):
                    root_logger.removeHandler(handler)
                    handler.close()

