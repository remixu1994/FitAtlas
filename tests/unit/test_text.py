from pathlib import Path

from fitatlas.services.text import (
    ExtractedSection,
    chunk_sections,
    clean_text,
    extract_sections,
    needs_medical_notice,
    normalize_query,
    sha256_bytes,
    tokenize_for_search,
)


def test_clean_text_normalizes_whitespace() -> None:
    assert clean_text("动作  要领\r\n\r\n\r\n保持中立位") == "动作 要领\n\n保持中立位"


def test_sha256_is_stable() -> None:
    assert (
        sha256_bytes(b"fitatlas")
        == "f1234162baa3dc75008944098122ee56017520956e77824e8450852583e9c793"
    )


def test_alias_expands_rdl_cross_language() -> None:
    normalized = normalize_query("RDL 怎么做")
    assert "罗马尼亚硬拉" in normalized
    assert "romanian" in normalized


def test_search_tokenizer_keeps_chinese_and_latin_alias() -> None:
    tokens = tokenize_for_search("RDL 常见错误")
    assert "rdl" in tokens
    assert "错误" in tokens


def test_markdown_heading_path_is_preserved(tmp_path: Path) -> None:
    path = tmp_path / "guide.md"
    path.write_text("# 硬拉\n\n概述\n\n## 常见错误\n\n弓背。", encoding="utf-8")
    sections = extract_sections(path, "text/markdown")
    assert sections[-1].heading_path == ["硬拉", "常见错误"]


def test_chunking_splits_large_sections_and_keeps_metadata() -> None:
    sections = [ExtractedSection("\n\n".join(["髋铰链动作要领"] * 10), ["硬拉"], 3)]
    chunks = chunk_sections(sections, target_tokens=20, overlap_tokens=4)
    assert len(chunks) > 1
    assert all(chunk.heading_path == ["硬拉"] for chunk in chunks)
    assert all(chunk.page_number == 3 for chunk in chunks)


def test_chunking_splits_a_single_long_paragraph() -> None:
    chunks = chunk_sections(
        [ExtractedSection("动作" * 100, [])], target_tokens=20, overlap_tokens=0
    )
    assert len(chunks) > 1


def test_chunking_preserves_transcript_timecodes() -> None:
    chunks = chunk_sections([ExtractedSection("[00:01] 起始动作。\n\n[00:20] 动作结束。", [])])
    assert chunks[0].start_time == "00:01"
    assert chunks[0].end_time == "00:20"


def test_medical_notice_detection() -> None:
    assert needs_medical_notice("硬拉时腰疼怎么办")
    assert needs_medical_notice("Shoulder pain after bench press")
    assert needs_medical_notice("How should I rehab this injury?")
    assert not needs_medical_notice("硬拉的握距怎么选")
    assert not needs_medical_notice("How do I train without a bench?")
