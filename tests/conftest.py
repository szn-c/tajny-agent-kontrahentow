"""Shared pytest fixtures including a pure-Python CFBF (.msg) writer."""

from __future__ import annotations

import math
import struct
from pathlib import Path

import pytest

from tak.config import DeadlinesConfig, PackageConfig, ProjectConfig


def _build_ole2_cfbf(tree: dict[str, bytes | dict[str, bytes]]) -> bytes:
    """Build a valid v3 OLE2 Compound File Binary Format container in memory.

    Supports one level of child storages (e.g. __recip_version1.0_00000000)
    containing binary/UTF-16 streams. Uses regular sectors (>= 4096 bytes)
    and mini-stream (< 4096 bytes) per the MS-CFB specification.
    """
    FREESECT = 0xFFFFFFFF
    ENDOFCHAIN = 0xFFFFFFFE
    FATSECT = 0xFFFFFFFD
    NOSTREAM = 0xFFFFFFFF
    SECTOR_SIZE = 512
    MINI_SECTOR_SIZE = 64
    MINI_CUTOFF = 4096

    def _entry(name: str, obj_type: int, data: bytes = b"") -> dict:
        return {
            "name": name,
            "type": obj_type,
            "data": data,
            "child": NOSTREAM,
            "left": NOSTREAM,
            "right": NOSTREAM,
        }

    entries: list[dict] = [_entry("Root Entry", 5)]

    top_indices: list[int] = []
    for name, val in tree.items():
        if isinstance(val, dict):
            dir_idx = len(entries)
            entries.append(_entry(name, 1))
            top_indices.append(dir_idx)
            child_indices: list[int] = []
            for sub_name, sub_data in val.items():
                sub_idx = len(entries)
                entries.append(_entry(sub_name, 2, sub_data))
                child_indices.append(sub_idx)
            if child_indices:
                entries[dir_idx]["child"] = child_indices[0]
                for i in range(len(child_indices) - 1):
                    entries[child_indices[i]]["right"] = child_indices[i + 1]
        else:
            stream_idx = len(entries)
            entries.append(_entry(name, 2, val))
            top_indices.append(stream_idx)

    if top_indices:
        entries[0]["child"] = top_indices[0]
        for i in range(len(top_indices) - 1):
            entries[top_indices[i]]["right"] = top_indices[i + 1]

    # Build mini-stream & mini-FAT for streams < MINI_CUTOFF
    mini_chunks: list[bytes] = []
    mini_fat: list[int] = []
    for entry in entries[1:]:
        if entry["type"] == 2 and 0 < len(entry["data"]) < MINI_CUTOFF:
            start_mini = len(mini_fat)
            entry["start_sector"] = start_mini
            entry["size"] = len(entry["data"])
            n_mini = math.ceil(len(entry["data"]) / MINI_SECTOR_SIZE)
            padded = entry["data"].ljust(n_mini * MINI_SECTOR_SIZE, b"\x00")
            for i in range(n_mini):
                mini_chunks.append(padded[i * MINI_SECTOR_SIZE : (i + 1) * MINI_SECTOR_SIZE])
                mini_fat.append(start_mini + i + 1 if i + 1 < n_mini else ENDOFCHAIN)
        else:
            entry["start_sector"] = ENDOFCHAIN
            entry["size"] = len(entry["data"])

    mini_stream_bytes = b"".join(mini_chunks)
    entries[0]["data"] = mini_stream_bytes
    entries[0]["size"] = len(mini_stream_bytes)

    # Regular sectors allocation
    data_sectors: list[bytes] = []
    fat: list[int] = []

    def _alloc_regular(raw: bytes) -> int:
        if not raw:
            return ENDOFCHAIN
        start = len(data_sectors)
        n_sec = math.ceil(len(raw) / SECTOR_SIZE)
        padded = raw.ljust(n_sec * SECTOR_SIZE, b"\x00")
        for i in range(n_sec):
            data_sectors.append(padded[i * SECTOR_SIZE : (i + 1) * SECTOR_SIZE])
            fat.append(start + i + 1 if i + 1 < n_sec else ENDOFCHAIN)
        return start

    # 1. Mini-stream (Root Entry)
    entries[0]["start_sector"] = (
        _alloc_regular(mini_stream_bytes) if mini_stream_bytes else ENDOFCHAIN
    )

    # 2. Large streams (>= MINI_CUTOFF)
    for entry in entries[1:]:
        if entry["type"] == 2 and len(entry["data"]) >= MINI_CUTOFF:
            entry["start_sector"] = _alloc_regular(entry["data"])

    # 3. Mini-FAT sectors
    if mini_fat:
        minifat_padded_len = math.ceil(len(mini_fat) / 128) * 128
        mini_fat_full = mini_fat + [FREESECT] * (minifat_padded_len - len(mini_fat))
        minifat_bytes = struct.pack(f"<{len(mini_fat_full)}I", *mini_fat_full)
        first_minifat_sec = _alloc_regular(minifat_bytes)
        num_minifat_secs = math.ceil(len(minifat_bytes) / SECTOR_SIZE)
    else:
        first_minifat_sec = ENDOFCHAIN
        num_minifat_secs = 0

    # 4. Directory sectors (4 entries per 512-byte sector)
    dir_bytes_list: list[bytes] = []
    padded_entries = len(entries) + ((-len(entries)) % 4)
    for idx in range(padded_entries):
        if idx < len(entries):
            e = entries[idx]
            name_u16 = (e["name"] + "\x00").encode("utf-16-le")[:64]
            name_len = len(name_u16)
            name_field = name_u16.ljust(64, b"\x00")
            rec = struct.pack(
                "<64sHBBIII16sIQQIII",
                name_field,
                name_len,
                e["type"],
                1,  # black
                e["left"],
                e["right"],
                e["child"],
                b"\x00" * 16,
                0,
                0,
                0,
                e["start_sector"] if e["size"] > 0 or e["type"] == 5 else 0,
                e["size"],
                0,
            )
            dir_bytes_list.append(rec)
        else:
            dir_bytes_list.append(b"\x00" * 128)

    dir_raw = b"".join(dir_bytes_list)
    first_dir_sec = _alloc_regular(dir_raw)

    # 5. FAT sectors
    # Compute how many FAT sectors we need (each holds 128 sector entries)
    total_pre_fat = len(data_sectors)
    num_fat_secs = max(1, math.ceil((total_pre_fat + 1) / 128))
    while math.ceil((total_pre_fat + num_fat_secs) / 128) > num_fat_secs:
        num_fat_secs += 1

    fat_sec_indices: list[int] = []
    for _ in range(num_fat_secs):
        fat_sec_indices.append(len(data_sectors) + len(fat_sec_indices))

    full_fat = fat + [FATSECT] * num_fat_secs
    while len(full_fat) % 128 != 0:
        full_fat.append(FREESECT)

    fat_bytes = struct.pack(f"<{len(full_fat)}I", *full_fat)
    for i in range(num_fat_secs):
        data_sectors.append(fat_bytes[i * SECTOR_SIZE : (i + 1) * SECTOR_SIZE])

    difat = fat_sec_indices + [FREESECT] * (109 - len(fat_sec_indices))
    header = struct.pack(
        "<8s16sHHHHH6sIIIIIIIII109I",
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
        b"\x00" * 16,
        0x003E,
        0x0003,
        0xFFFE,
        9,
        6,
        b"\x00" * 6,
        0,
        num_fat_secs,
        first_dir_sec,
        0,
        MINI_CUTOFF,
        first_minifat_sec,
        num_minifat_secs,
        ENDOFCHAIN,
        0,
        *difat,
    )
    # Header must be exactly 512 bytes
    assert len(header) == 512
    return header + b"".join(data_sectors)


def build_synthetic_msg(
    subject: str,
    sender: str,
    to: list[str],
    cc: list[str] | None = None,
    body_text: str = "",
    body_html: str = "",
    attachments: list[tuple[str, bytes]] | None = None,
) -> bytes:
    """Build a realistic CFBF .msg message readable by olefile and msg_parser."""
    tree: dict[str, bytes | dict[str, bytes]] = {
        "__substg1.0_0037001F": subject.encode("utf-16-le"),
        "__substg1.0_0C1F001F": sender.encode("utf-16-le"),
        "__substg1.0_0E04001F": "; ".join(to).encode("utf-16-le"),
    }
    if cc:
        tree["__substg1.0_0E03001F"] = "; ".join(cc).encode("utf-16-le")
    if body_text:
        tree["__substg1.0_1000001F"] = body_text.encode("utf-16-le")
    if body_html:
        tree["__substg1.0_10130102"] = body_html.encode("utf-8")

    recip_idx = 0
    for addr in to:
        props = b"\x00" * 8 + struct.pack("<IIII", 0x0C150003, 0, 1, 0)
        tree[f"__recip_version1.0_{recip_idx:08X}"] = {
            "__substg1.0_39FE001F": addr.encode("utf-16-le"),
            "__properties_version1.0": props,
        }
        recip_idx += 1

    for addr in cc or []:
        props = b"\x00" * 8 + struct.pack("<IIII", 0x0C150003, 0, 2, 0)
        tree[f"__recip_version1.0_{recip_idx:08X}"] = {
            "__substg1.0_39FE001F": addr.encode("utf-16-le"),
            "__properties_version1.0": props,
        }
        recip_idx += 1

    for att_idx, (fname, data) in enumerate(attachments or []):
        tree[f"__attach_version1.0_{att_idx:08X}"] = {
            "__substg1.0_3707001F": fname.encode("utf-16-le"),
            "__substg1.0_37010102": data,
        }

    return _build_ole2_cfbf(tree)


@pytest.fixture()
def sample_non_nda_config() -> ProjectConfig:
    return ProjectConfig(
        project_code="PRJ-STD-01",
        project_name="Hala Magazynowa Poznań",
        requires_nda=False,
        sender_name="Jan Kowalski",
        sender_email="j.kowalski@naszafirma.pl",
        sender_signature="Jan Kowalski\nDział Ofertowania",
        deadlines=DeadlinesConfig(offer_deadline="2026-12-20"),
        packages=[
            PackageConfig(
                code="KON-01",
                name="Konstrukcja żelbetowa",
                doc_subfolders=["01_Konstrukcja", "02_Przedmiar"],
                docs_url="https://example.invalid/docs/kon-01",
            ),
            PackageConfig(
                code="SAN-01",
                name="Instalacje sanitarne",
                doc_subfolders=["03_Sanitarne"],
                docs_url="https://example.invalid/docs/san-01",
            ),
        ],
    )


@pytest.fixture()
def sample_nda_config() -> ProjectConfig:
    return ProjectConfig(
        project_code="PRJ-NDA-02",
        project_name="Tajny Obiekt Przemysłowy XYZ",
        requires_nda=True,
        sender_name="Jan Kowalski",
        sender_email="j.kowalski@naszafirma.pl",
        sender_signature="Jan Kowalski\nDział Ofertowania",
        deadlines=DeadlinesConfig(
            offer_deadline="2026-12-28",
            nda_deadline="2026-12-14",
        ),
        packages=[
            PackageConfig(
                code="KON-01",
                name="Konstrukcja żelbetowa",
                doc_subfolders=["01_PZT", "02_Konstrukcja"],
                docs_url="https://example.invalid/nda-docs",
            ),
            PackageConfig(
                code="ELK-01",
                name="Instalacje elektryczne",
                doc_subfolders=["04_Elektryka"],
                docs_url="https://example.invalid/nda-docs",
            ),
        ],
        stage1_forbidden_terms=["Tajny Obiekt", "Inwestor Alfa", "dz. 123/4"],
    )


@pytest.fixture()
def tmp_app_root(tmp_path: Path) -> Path:
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "projects").mkdir(parents=True, exist_ok=True)
    return tmp_path
