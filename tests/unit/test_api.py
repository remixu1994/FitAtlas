from io import BytesIO

import pytest
from fastapi import HTTPException, UploadFile

from fitatlas.api import _read_material


@pytest.mark.asyncio
async def test_read_material_accepts_pasted_text() -> None:
    content, filename, media_type = await _read_material(None, "深蹲动作要领", "深蹲指南", 25)

    assert content == "深蹲动作要领".encode()
    assert filename == "深蹲指南.txt"
    assert media_type == "text/plain; charset=utf-8"


@pytest.mark.asyncio
async def test_read_material_keeps_file_upload_behavior() -> None:
    upload = UploadFile(filename="guide.md", file=BytesIO(b"# Squat"))

    content, filename, media_type = await _read_material(upload, None, "深蹲", 25)

    assert content == b"# Squat"
    assert filename == "guide.md"
    assert media_type == "application/octet-stream"


@pytest.mark.asyncio
async def test_read_material_rejects_empty_pasted_text() -> None:
    with pytest.raises(HTTPException, match="粘贴文本不能为空"):
        await _read_material(None, "  \n", "空素材", 25)


@pytest.mark.asyncio
async def test_read_material_rejects_file_and_text_together() -> None:
    upload = UploadFile(filename="guide.txt", file=BytesIO(b"file content"))

    with pytest.raises(HTTPException, match="只能选择一种"):
        await _read_material(upload, "pasted content", "指南", 25)


@pytest.mark.asyncio
async def test_read_material_rejects_oversized_pasted_text() -> None:
    with pytest.raises(HTTPException, match="素材不能超过 1 MB"):
        await _read_material(None, "a" * (1024 * 1024 + 1), "超限素材", 1)
