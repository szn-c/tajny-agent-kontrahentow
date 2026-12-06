"""Local FastAPI server bound to 127.0.0.1 providing the TAK desktop UI and REST API."""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from tak.config import (
    DeadlinesConfig,
    NdaReferenceFile,
    PackageConfig,
    ProjectConfig,
    compute_bytes_sha256,
    initialize_project,
    list_projects,
    load_project_config,
    sanitize_project_code,
    save_project_config,
)
from tak.core.ai_harness import ProspectionBrief, test_ai_connection
from tak.core.contractor_service import ContractorService
from tak.core.msg_parser import MessageParseError, parse_message_bytes
from tak.core.nda_gate import approve_nda_and_unlock_stage2, inspect_nda_return
from tak.core.registry_client import (
    InvalidIdentifierError,
    RegistryClient,
    RegistryRateLimitError,
    RegistryUnavailableError,
)
from tak.core.rfq_auditor import audit_message
from tak.core.template_engine import (
    TemplateValidationError,
    generate_eml_draft,
    update_docx_deadlines,
)
from tak.core.web_prospector import WebProspector
from tak.core.xlsx_registry import (
    RegistryIntegrityError,
    RegistryLockedError,
    RfqRegistryRow,
    read_registry_rows,
    upsert_rfq_rows,
)
from tak.db import init_db
from tak.paths import get_app_root, get_db_path, get_projects_dir, get_static_dir
from tak.settings import (
    load_settings,
    merge_settings_update,
    save_settings,
    settings_to_public_dict,
)


class ProjectCreateRequest(BaseModel):
    project_code: str
    project_name: str
    requires_nda: bool = False
    sender_name: str = ""
    sender_email: str = ""
    sender_signature: str = ""
    offer_deadline: str = ""
    nda_deadline: str = ""
    packages: list[PackageConfig] = Field(default_factory=list)
    stage1_forbidden_terms: list[str] = Field(default_factory=list)


class RegistryVerifyRequest(BaseModel):
    nip: str = ""
    krs: str = ""
    force_refresh: bool = False


class RegistryCommitRow(BaseModel):
    package_code: str
    trade_name: str = ""
    company_name: str
    nip: str = ""
    email: str
    sent_at: str = ""
    stage: int = 1
    audit_status: str = "PASS"
    nda_status: str = "N/D"
    offer_received: str = "NIE"
    offer_amount_pln: float | None = None
    notes: str = ""


class RegistryCommitRequest(BaseModel):
    rows: list[RegistryCommitRow]


class DraftsGenerateRequest(BaseModel):
    package_code: str
    stage: int = 1
    contractor_ids: list[int] = Field(default_factory=list)
    extra_recipients: list[dict[str, str]] = Field(default_factory=list)


class DraftsZipRequest(BaseModel):
    filenames: list[str]


class NdaApproveRequest(BaseModel):
    package_code: str
    company_name: str
    recipient_email: str
    nip: str = ""
    representation_basis: str = "KRS"
    notes: str = ""


class SearchQueriesRequest(BaseModel):
    trade_name: str
    scope: str = ""
    voivodeship: str = ""
    city: str = ""


class StatusUpdateRequest(BaseModel):
    status: str


class HistoryUpdateRequest(BaseModel):
    offer_received: bool | None = None
    offer_amount_pln: float | None = None
    nda_status: str | None = None
    notes: str | None = None


class ProspectingSearchRequest(BaseModel):
    trade_code: str = ""
    trade_name: str = ""
    scope: str = ""
    voivodeship: str = ""
    city: str = ""
    company_profile: str = "dowolny"
    sources: list[str] = Field(
        default_factory=lambda: ["web_direct", "b2b_directories", "krs_registries"]
    )
    use_ai: bool = True


class ProspectingEnrichRequest(BaseModel):
    url: str = ""
    nip: str = ""
    krs: str = ""
    verify_registry: bool = True


def _safe_filename(name: str) -> str:
    cleaned = Path(name).name
    if not cleaned or cleaned in {".", ".."} or "/" in cleaned or "\\" in cleaned:
        raise HTTPException(status_code=400, detail="Nieprawidłowa nazwa pliku.")
    return cleaned


def create_app(
    app_root: Path | None = None,
    registry_client: RegistryClient | None = None,
    shutdown_callback: Callable[[], None] | None = None,
    web_prospector: WebProspector | None = None,
) -> FastAPI:
    root = app_root.resolve() if app_root is not None else get_app_root()
    db_path = get_db_path(root)
    projects_dir = get_projects_dir(root)
    init_db(db_path)

    contractor_svc = ContractorService(db_path)
    reg_client = registry_client or RegistryClient(db_path=db_path)
    prospector = web_prospector or WebProspector(db_path=db_path, registry_client=reg_client)

    app = FastAPI(title="TAK – Tajny Agent Kontrahentów", version="0.1.0")
    static_dir = get_static_dir()
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    def _resolve_project(code: str) -> tuple[Path, ProjectConfig]:
        safe_code = sanitize_project_code(code)
        proj_dir = (projects_dir / safe_code).resolve()
        if not proj_dir.is_relative_to(projects_dir.resolve()):
            raise HTTPException(status_code=400, detail="Nieprawidłowy kod projektu.")
        try:
            cfg = load_project_config(proj_dir)
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=404, detail=f"Projekt '{safe_code}' nie istnieje."
            ) from exc
        return proj_dir, cfg

    @app.get("/", response_class=HTMLResponse)
    def serve_index() -> HTMLResponse:
        index_file = static_dir / "index.html"
        if not index_file.is_file():
            return HTMLResponse("<h1>TAK UI nie znaleziono</h1>", status_code=404)
        return HTMLResponse(index_file.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "version": "0.1.0", "app_root": str(root)}

    @app.post("/api/shutdown")
    def trigger_shutdown() -> dict[str, Any]:
        if shutdown_callback is not None:
            shutdown_callback()
        return {"ok": True}

    @app.get("/api/trades")
    def get_trades() -> list[dict[str, str]]:
        return contractor_svc.list_trades()

    # ── Projects & Templates ───────────────────────────────────────────────

    @app.get("/api/projects")
    def get_projects() -> list[dict[str, Any]]:
        return [p.model_dump(mode="json") for p in list_projects(projects_dir)]

    @app.post("/api/projects")
    def create_project(payload: ProjectCreateRequest) -> dict[str, Any]:
        try:
            code = sanitize_project_code(payload.project_code)
            if (projects_dir / code / "project_config.json").exists():
                raise HTTPException(status_code=409, detail=f"Projekt '{code}' już istnieje.")
            cfg = ProjectConfig(
                project_code=code,
                project_name=payload.project_name,
                requires_nda=payload.requires_nda,
                sender_name=payload.sender_name,
                sender_email=payload.sender_email,
                sender_signature=payload.sender_signature,
                deadlines=DeadlinesConfig(
                    offer_deadline=payload.offer_deadline,
                    nda_deadline=payload.nda_deadline if payload.requires_nda else "",
                ),
                packages=payload.packages,
                stage1_forbidden_terms=(
                    payload.stage1_forbidden_terms if payload.requires_nda else []
                ),
            )
            initialize_project(projects_dir, cfg)
            return cfg.model_dump(mode="json")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/projects/{code}")
    def get_project(code: str) -> dict[str, Any]:
        _proj_dir, cfg = _resolve_project(code)
        return cfg.model_dump(mode="json")

    @app.put("/api/projects/{code}")
    def update_project(code: str, updated: ProjectConfig) -> dict[str, Any]:
        proj_dir, existing = _resolve_project(code)
        if updated.project_code != existing.project_code:
            updated = updated.model_copy(update={"project_code": existing.project_code})
        save_project_config(proj_dir, updated)
        return updated.model_dump(mode="json")

    @app.post("/api/projects/{code}/nda-reference")
    async def upload_nda_reference(
        code: str, file: Annotated[UploadFile, File()]
    ) -> dict[str, Any]:
        proj_dir, cfg = _resolve_project(code)
        if not cfg.requires_nda:
            raise HTTPException(
                status_code=400, detail="Wzorce NDA dotyczą wyłącznie projektów z flagą NDA."
            )
        fname = _safe_filename(file.filename or "NDA_Wzor.pdf")
        data = await file.read()
        sha = compute_bytes_sha256(data)

        ref_dir = proj_dir / "nda_reference"
        ref_dir.mkdir(parents=True, exist_ok=True)
        (ref_dir / fname).write_bytes(data)

        refs = [r for r in cfg.nda_reference_files if r.filename.lower() != fname.lower()]
        refs.append(NdaReferenceFile(filename=fname, sha256=sha))
        cfg = cfg.model_copy(update={"nda_reference_files": refs})
        save_project_config(proj_dir, cfg)
        return {"filename": fname, "sha256": sha, "config": cfg.model_dump(mode="json")}

    @app.post("/api/projects/{code}/templates/update-deadlines")
    def sync_docx_deadlines(code: str) -> dict[str, Any]:
        proj_dir, cfg = _resolve_project(code)
        templates_path = proj_dir / cfg.templates_dir
        try:
            updated = update_docx_deadlines(templates_path, cfg)
            return {"ok": True, "files": updated}
        except TemplateValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ── RFQ Audit, Registry .xlsx & Drafts ─────────────────────────────────

    @app.get("/api/projects/{code}/registry")
    def get_registry(code: str) -> dict[str, Any]:
        proj_dir, cfg = _resolve_project(code)
        reg_path = proj_dir / cfg.registry_xlsx_path
        rows = read_registry_rows(reg_path)
        return {
            "project_code": cfg.project_code,
            "requires_nda": cfg.requires_nda,
            "xlsx_exists": reg_path.is_file(),
            "rows": rows,
        }

    @app.get("/api/projects/{code}/registry/download")
    def download_registry(code: str) -> FileResponse:
        proj_dir, cfg = _resolve_project(code)
        reg_path = proj_dir / cfg.registry_xlsx_path
        if not reg_path.is_file():
            raise HTTPException(status_code=404, detail="Brak pliku Rejestr_RFQ.xlsx.")
        return FileResponse(
            path=reg_path,
            filename=f"{cfg.project_code}_{reg_path.name}",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    @app.post("/api/projects/{code}/audit")
    async def audit_messages(
        code: str,
        files: Annotated[list[UploadFile], File()],
        stage: Annotated[int, Form()] = 1,
    ) -> dict[str, Any]:
        _proj_dir, cfg = _resolve_project(code)
        reports: list[dict[str, Any]] = []
        today_str = date.today().strftime("%Y-%m-%d")

        for up in files:
            fname = _safe_filename(up.filename or "message.eml")
            raw = await up.read()
            try:
                parsed = parse_message_bytes(raw, fname)
            except MessageParseError as exc:
                reports.append(
                    {
                        "source_filename": fname,
                        "status": "FAIL",
                        "requires_nda": cfg.requires_nda,
                        "package_code": None,
                        "recipients_to": [],
                        "recipients_cc": [],
                        "attachments": [],
                        "checks": [
                            {
                                "code": "parse",
                                "label": "Odczyt pliku",
                                "status": "FAIL",
                                "details": str(exc),
                            }
                        ],
                        "suggested_row": None,
                    }
                )
                continue

            report = audit_message(parsed, cfg, stage=stage)
            report_dict = report.to_dict()

            pkg_code = report.package_code or (cfg.packages[0].code if cfg.packages else "OGOLNY")
            pkg_obj = cfg.find_package(pkg_code)
            trade_name = pkg_obj.name if pkg_obj else pkg_code
            recipient = parsed.to[0] if parsed.to else ""
            company_guess = ""
            nip_guess = ""
            if recipient:
                cid = contractor_svc.find_contractor_by_email_or_nip(email=recipient)
                if cid is not None:
                    matched_c = contractor_svc.get_contractor(cid)
                    company_guess = matched_c["name"]
                    nip_guess = matched_c.get("nip", "")
                elif "@" in recipient:
                    domain_part = recipient.split("@", 1)[1].split(".", 1)[0]
                    company_guess = re.sub(r"[^A-Za-z0-9]+", " ", domain_part).strip().title()

            report_dict["suggested_row"] = {
                "package_code": pkg_code,
                "trade_name": trade_name,
                "company_name": company_guess or recipient or Path(fname).stem,
                "nip": nip_guess,
                "email": recipient,
                "sent_at": today_str,
                "stage": stage,
                "audit_status": report.status,
                "nda_status": "OCZEKUJE" if (cfg.requires_nda and stage == 1) else "N/D",
                "offer_received": "NIE",
                "offer_amount_pln": None,
                "notes": f"Plik: {fname}",
            }
            reports.append(report_dict)

        return {"reports": reports}

    @app.post("/api/projects/{code}/registry/commit")
    def commit_registry_rows(code: str, payload: RegistryCommitRequest) -> dict[str, Any]:
        proj_dir, cfg = _resolve_project(code)
        reg_path = proj_dir / cfg.registry_xlsx_path
        today_str = date.today().strftime("%Y-%m-%d")

        xlsx_rows = []
        for r in payload.rows:
            pkg = cfg.find_package(r.package_code)
            trade = r.trade_name or (pkg.name if pkg else r.package_code)
            xlsx_rows.append(
                RfqRegistryRow(
                    package_code=r.package_code,
                    trade_name=trade,
                    company_name=r.company_name,
                    nip=r.nip,
                    email=r.email,
                    sent_at=r.sent_at or today_str,
                    stage=r.stage,
                    audit_status=r.audit_status,
                    nda_status=r.nda_status,
                    offer_received=r.offer_received,
                    offer_amount_pln=r.offer_amount_pln,
                    notes=r.notes,
                )
            )

        try:
            xlsx_report = upsert_rfq_rows(reg_path, xlsx_rows, config=cfg)
        except RegistryLockedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except RegistryIntegrityError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        for r in xlsx_rows:
            cid = contractor_svc.find_contractor_by_email_or_nip(
                email=r.email, nip=r.nip, company_name=r.company_name
            )
            contractor_svc.record_rfq_interaction(
                project_code=cfg.project_code,
                package_code=r.package_code,
                company_name=r.company_name,
                email_sent_to=r.email,
                sent_at=r.sent_at,
                stage=r.stage,
                audit_status=r.audit_status,
                nda_status=r.nda_status,
                offer_received=r.offer_received == "TAK",
                offer_amount_pln=r.offer_amount_pln,
                notes=r.notes,
                contractor_id=cid,
            )

        return {"ok": True, "xlsx_report": xlsx_report, "committed": len(xlsx_rows)}

    @app.post("/api/projects/{code}/drafts/generate")
    def generate_drafts(code: str, payload: DraftsGenerateRequest) -> dict[str, Any]:
        proj_dir, cfg = _resolve_project(code)
        drafts_dir = proj_dir / cfg.drafts_dir
        drafts_dir.mkdir(parents=True, exist_ok=True)

        targets: list[tuple[str, str]] = []
        for cid in payload.contractor_ids:
            try:
                c = contractor_svc.get_contractor(cid)
            except KeyError:
                continue
            email_addr = next(
                (ct["email"] for ct in c["contacts"] if ct.get("email")), ""
            )
            if email_addr:
                targets.append((c["name"], email_addr))

        for extra in payload.extra_recipients:
            email_addr = str(extra.get("email") or "").strip()
            comp = str(extra.get("company_name") or "").strip() or email_addr
            if email_addr:
                targets.append((comp, email_addr))

        if not targets:
            raise HTTPException(
                status_code=400,
                detail="Wybrani kontrahenci nie mają przypisanego adresu e-mail.",
            )

        attachments: list[Path] = []
        if cfg.requires_nda and payload.stage == 1:
            ref_dir = proj_dir / "nda_reference"
            for ref in cfg.nda_reference_files:
                candidate = ref_dir / ref.filename
                if candidate.is_file():
                    attachments.append(candidate)

        generated: list[dict[str, str]] = []
        for comp_name, email_addr in targets:
            out_path = generate_eml_draft(
                config=cfg,
                package_code=payload.package_code,
                recipient_email=email_addr,
                company_name=comp_name,
                stage=payload.stage,
                attachments=attachments,
                output_dir=drafts_dir,
            )
            generated.append(
                {
                    "filename": out_path.name,
                    "company_name": comp_name,
                    "email": email_addr,
                    "download_url": (
                        f"/api/projects/{cfg.project_code}/drafts/download/{out_path.name}"
                    ),
                }
            )

        return {"ok": True, "drafts": generated}

    @app.get("/api/projects/{code}/drafts/download/{filename}")
    def download_draft(code: str, filename: str) -> FileResponse:
        proj_dir, cfg = _resolve_project(code)
        safe = _safe_filename(filename)
        drafts_dir = (proj_dir / cfg.drafts_dir).resolve()
        target = (drafts_dir / safe).resolve()
        if not target.is_relative_to(drafts_dir) or not target.is_file():
            raise HTTPException(status_code=404, detail="Brak wskazanego pliku szkicu .eml.")
        return FileResponse(path=target, filename=safe, media_type="message/rfc822")

    @app.post("/api/projects/{code}/drafts/zip")
    def download_drafts_zip(code: str, payload: DraftsZipRequest) -> StreamingResponse:
        proj_dir, cfg = _resolve_project(code)
        drafts_dir = (proj_dir / cfg.drafts_dir).resolve()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for fname in payload.filenames:
                safe = _safe_filename(fname)
                target = (drafts_dir / safe).resolve()
                if target.is_relative_to(drafts_dir) and target.is_file():
                    zf.write(target, arcname=safe)
        buf.seek(0)
        return StreamingResponse(
            buf,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{cfg.project_code}_szkice_eml.zip"'
            },
        )

    # ── NDA Gate (ONLY when requires_nda = True) ───────────────────────────

    @app.post("/api/projects/{code}/nda/inspect")
    async def nda_inspect(
        code: str,
        file: Annotated[UploadFile, File()],
        company_name: Annotated[str, Form()] = "",
    ) -> dict[str, Any]:
        proj_dir, cfg = _resolve_project(code)
        if not cfg.requires_nda:
            raise HTTPException(
                status_code=400, detail="Projekt działa w trybie bez NDA – zakładka nieaktywna."
            )
        fname = _safe_filename(file.filename or "nda.pdf")
        data = await file.read()
        try:
            return inspect_nda_return(
                file_bytes=data,
                filename=fname,
                project_dir=proj_dir,
                config=cfg,
                company_name=company_name,
                registry_client=reg_client,
                verify_registry=True,
            )
        except (ValueError, MessageParseError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/projects/{code}/nda/approve")
    def nda_approve(code: str, payload: NdaApproveRequest) -> dict[str, Any]:
        proj_dir, cfg = _resolve_project(code)
        if not cfg.requires_nda:
            raise HTTPException(
                status_code=400, detail="Projekt działa w trybie bez NDA – Etap 2 nie obowiązuje."
            )
        try:
            res = approve_nda_and_unlock_stage2(
                project_dir=proj_dir,
                config=cfg,
                db_path=db_path,
                package_code=payload.package_code,
                company_name=payload.company_name,
                recipient_email=payload.recipient_email,
                nip=payload.nip,
                representation_basis=payload.representation_basis,
                notes=payload.notes,
            )
            res["download_url"] = (
                f"/api/projects/{cfg.project_code}/drafts/download/{res['draft_filename']}"
            )
            return res
        except RegistryLockedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ── Contractors & Registry Verification ────────────────────────────────

    @app.get("/api/contractors")
    def list_contractors(
        q: str = "",
        trade: str = "",
        voivodeship: str = "",
        min_rating: int = 0,
        status: str = "active",
        only_with_offers: bool = False,
    ) -> list[dict[str, Any]]:
        return contractor_svc.search_contractors(
            query=q,
            trade_code=trade,
            voivodeship=voivodeship,
            min_rating=min_rating,
            status=status,
            only_with_offers=only_with_offers,
        )

    @app.post("/api/contractors")
    def create_contractor(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return contractor_svc.create_contractor(payload)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/contractors/export")
    def export_contractors(
        q: str = "",
        trade: str = "",
        voivodeship: str = "",
        min_rating: int = 0,
        status: str = "active",
        only_with_offers: bool = False,
    ) -> Response:
        items = contractor_svc.search_contractors(
            query=q,
            trade_code=trade,
            voivodeship=voivodeship,
            min_rating=min_rating,
            status=status,
            only_with_offers=only_with_offers,
        )
        csv_text = "\ufeff" + contractor_svc.export_contractors_csv(items)
        return Response(
            content=csv_text.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="TAK_kontrahenci.csv"'},
        )

    @app.post("/api/contractors/import")
    async def import_contractors(
        file: Annotated[UploadFile, File()],
        default_status: Annotated[str, Form()] = "quarantine",
    ) -> dict[str, Any]:
        fname = _safe_filename(file.filename or "import.csv")
        data = await file.read()
        try:
            return contractor_svc.import_contractors_from_table(
                file_bytes=data, filename=fname, default_status=default_status
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/contractors/search-queries")
    def search_queries(payload: SearchQueriesRequest) -> dict[str, Any]:
        return contractor_svc.generate_anonymous_search_queries(
            trade_name=payload.trade_name,
            scope=payload.scope,
            voivodeship=payload.voivodeship,
            city=payload.city,
        )

    @app.get("/api/contractors/{cid}")
    def get_contractor(cid: int) -> dict[str, Any]:
        try:
            return contractor_svc.get_contractor(cid)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.put("/api/contractors/{cid}")
    def update_contractor(cid: int, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return contractor_svc.update_contractor(cid, payload)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/contractors/{cid}")
    def delete_contractor(cid: int) -> dict[str, Any]:
        contractor_svc.delete_contractor(cid)
        return {"ok": True}

    @app.post("/api/contractors/{cid}/status")
    def update_contractor_status(cid: int, payload: StatusUpdateRequest) -> dict[str, Any]:
        try:
            return contractor_svc.set_status(cid, payload.status)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/registry/verify")
    def verify_registry(payload: RegistryVerifyRequest) -> dict[str, Any]:
        try:
            profile = reg_client.verify_company(
                nip=payload.nip or None,
                krs=payload.krs or None,
                force_refresh=payload.force_refresh,
            )
            return profile.model_dump(mode="json")
        except InvalidIdentifierError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RegistryRateLimitError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except RegistryUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.patch("/api/history/{interaction_id}")
    def patch_history(interaction_id: int, payload: HistoryUpdateRequest) -> dict[str, Any]:
        try:
            return contractor_svc.update_rfq_interaction(
                interaction_id=interaction_id,
                offer_received=payload.offer_received,
                offer_amount_pln=payload.offer_amount_pln,
                nda_status=payload.nda_status,
                notes=payload.notes,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # ── Settings & Web Prospector (AI Harness) ─────────────────────────────

    @app.get("/api/settings")
    def get_app_settings() -> dict[str, Any]:
        return settings_to_public_dict(load_settings(root))

    @app.put("/api/settings")
    def update_app_settings(payload: dict[str, Any]) -> dict[str, Any]:
        current = load_settings(root)
        try:
            updated = merge_settings_update(current, payload)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        save_settings(root, updated)
        return settings_to_public_dict(updated)

    @app.post("/api/settings/test-ai")
    def test_app_ai_settings(payload: dict[str, Any]) -> dict[str, Any]:
        current = load_settings(root)
        try:
            merged = merge_settings_update(current, {"ai": {**payload, "enabled": True}})
            return test_ai_connection(merged.ai, http_client=prospector.http_client)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/prospecting/search")
    def prospecting_search(payload: ProspectingSearchRequest) -> dict[str, Any]:
        current = load_settings(root)
        valid_sources = [
            s
            for s in payload.sources
            if s in {"web_direct", "b2b_directories", "krs_registries"}
        ]
        brief = ProspectionBrief(
            trade_code=payload.trade_code,
            trade_name=payload.trade_name,
            scope=payload.scope,
            voivodeship=payload.voivodeship,
            city=payload.city,
            company_profile=payload.company_profile,
            sources=valid_sources or ["web_direct", "b2b_directories", "krs_registries"],  # type: ignore[arg-type]
            use_ai=payload.use_ai,
        )
        return prospector.search(brief, settings=current)

    @app.post("/api/prospecting/enrich")
    def prospecting_enrich(payload: ProspectingEnrichRequest) -> dict[str, Any]:
        try:
            return prospector.enrich_candidate(
                url=payload.url,
                nip=payload.nip,
                krs=payload.krs,
                verify_registry=payload.verify_registry,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/prospecting/import-candidate")
    def prospecting_import_candidate(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return prospector.import_candidate(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app
