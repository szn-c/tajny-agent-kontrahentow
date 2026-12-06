"""Tests for bulk .docx deadline updates, OOXML validation, and .eml draft generation."""

from __future__ import annotations

from email import policy
from email.parser import BytesParser
from pathlib import Path

import pytest
from docx import Document

from tak.config import ProjectConfig
from tak.core.template_engine import (
    TemplateValidationError,
    create_starter_docx_templates,
    generate_eml_draft,
    update_docx_deadlines,
)


def test_update_docx_deadlines_preserves_tables_and_updates_dates(
    tmp_path: Path, sample_nda_config: ProjectConfig
) -> None:
    templates_dir = tmp_path / "templates"
    created = create_starter_docx_templates(templates_dir, sample_nda_config)
    assert len(created) == 1

    sample_nda_config.deadlines.offer_deadline = "2027-01-15"
    sample_nda_config.deadlines.nda_deadline = "2027-01-05"

    res = update_docx_deadlines(templates_dir, sample_nda_config)
    assert len(res) == 1
    assert res[0]["valid"] is True
    assert res[0]["changes"] >= 2

    doc = Document(created[0])
    full_text = "\n".join(p.text for p in doc.paragraphs)
    assert "15.01.2027" in full_text
    assert "05.01.2027" in full_text
    assert doc.tables[0].cell(1, 1).text == "05.01.2027"
    assert doc.tables[0].cell(2, 1).text == "15.01.2027"


def test_update_docx_rejects_stage1_leak_in_nda_mode(
    tmp_path: Path, sample_nda_config: ProjectConfig
) -> None:
    templates_dir = tmp_path / "templates"
    templates_dir.mkdir(parents=True)
    bad_doc = Document()
    bad_doc.add_heading("ETAP 1 – Zaproszenie", level=2)
    bad_doc.add_paragraph("Inwestycja Tajny Obiekt – termin składania ofert: 20.12.2026")
    bad_doc.save(templates_dir / "leak.docx")

    sample_nda_config.deadlines.offer_deadline = "2027-01-20"
    with pytest.raises(TemplateValidationError):
        update_docx_deadlines(templates_dir, sample_nda_config)


def test_generate_eml_draft_omits_project_name_in_nda_stage1(
    tmp_path: Path, sample_nda_config: ProjectConfig, sample_non_nda_config: ProjectConfig
) -> None:
    nda_att = tmp_path / "NDA_Wzor.pdf"
    nda_att.write_bytes(b"%PDF-1.4")

    draft1 = generate_eml_draft(
        config=sample_nda_config,
        package_code="KON-01",
        recipient_email="oferty@betonpol.pl",
        company_name="BetonPol",
        stage=1,
        attachments=[nda_att],
        output_dir=tmp_path / "drafts",
    )
    msg1 = BytesParser(policy=policy.default).parsebytes(draft1.read_bytes())
    assert msg1["X-Unsent"] == "1"
    assert msg1["To"] == "oferty@betonpol.pl"
    assert "Tajny Obiekt" not in msg1["Subject"]
    assert "Tajny Obiekt" not in msg1.get_body(preferencelist=("plain",)).get_content()
    assert len(list(msg1.iter_attachments())) == 1

    # Stage 2 NDA includes project name and subfolders
    draft2 = generate_eml_draft(
        config=sample_nda_config,
        package_code="KON-01",
        recipient_email="oferty@betonpol.pl",
        company_name="BetonPol",
        stage=2,
        output_dir=tmp_path / "drafts",
    )
    msg2 = BytesParser(policy=policy.default).parsebytes(draft2.read_bytes())
    body2 = msg2.get_body(preferencelist=("plain",)).get_content()
    assert "Tajny Obiekt Przemysłowy XYZ" in msg2["Subject"]
    assert "01_PZT" in body2

    # Non-NDA Stage 1 includes project name and link right away
    draft_std = generate_eml_draft(
        config=sample_non_nda_config,
        package_code="KON-01",
        recipient_email="oferty@betonpol.pl",
        company_name="BetonPol",
        stage=1,
        output_dir=tmp_path / "drafts_std",
    )
    msg_std = BytesParser(policy=policy.default).parsebytes(draft_std.read_bytes())
    body_std = msg_std.get_body(preferencelist=("plain",)).get_content()
    assert "Hala Magazynowa Poznań" in msg_std["Subject"]
    assert "01_Konstrukcja" in body_std
