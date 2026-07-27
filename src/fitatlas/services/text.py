import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import jieba
from pypdf import PdfReader

CHUNK_VERSION = "heading-v1"

ALIASES = {
    "rdl": "罗马尼亚硬拉 romanian deadlift",
    "罗马尼亚硬拉": "罗马尼亚硬拉 romanian deadlift rdl",
    "romanian deadlift": "romanian deadlift 罗马尼亚硬拉 rdl",
    "深蹲": "深蹲 squat",
    "硬拉": "硬拉 deadlift",
    "卧推": "卧推 bench press",
}

MEDICAL_TERMS = re.compile(
    r"疼|痛|受伤|损伤|疾病|康复|诊断|骨折|炎症|麻木|眩晕|呼吸困难"
    r"|\b(?:pain(?:ful)?|injur(?:y|ies|ed)|disease|diagnos(?:is|e|ed)|"
    r"rehab(?:ilitation)?|fracture|inflamm(?:ation|ed)|numb(?:ness)?|"
    r"dizz(?:y|iness)|shortness of breath)\b",
    re.IGNORECASE,
)
TOKEN_RE = re.compile(r"[\u4e00-\u9fff]|[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)?")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
TIMECODE_RE = re.compile(r"\[(?P<time>(?:\d{1,2}:)?\d{2}:\d{2}(?:\.\d{1,3})?)\]")


@dataclass(slots=True)
class ExtractedSection:
    text: str
    heading_path: list[str]
    page_number: int | None = None


@dataclass(slots=True)
class TextChunk:
    content: str
    heading_path: list[str]
    page_number: int | None
    token_count: int
    start_time: str | None = None
    end_time: str | None = None


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def clean_text(text: str) -> str:
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_query(query: str) -> str:
    normalized = clean_text(query).lower()
    additions = [value for alias, value in ALIASES.items() if alias in normalized]
    if additions:
        normalized = f"{normalized} {' '.join(additions)}"
    return " ".join(dict.fromkeys(normalized.split()))


def tokenize_for_search(text: str) -> str:
    normalized = normalize_query(text)
    tokens = [token.strip().lower() for token in jieba.cut(normalized) if token.strip()]
    latin = re.findall(r"[a-z0-9]+", normalized)
    return " ".join(dict.fromkeys([*tokens, *latin]))


def approximate_tokens(text: str) -> list[str]:
    return TOKEN_RE.findall(text)


def extract_sections(path: Path, media_type: str) -> list[ExtractedSection]:
    suffix = path.suffix.lower()
    if media_type == "application/pdf" or suffix == ".pdf":
        reader = PdfReader(str(path))
        sections = []
        for index, page in enumerate(reader.pages, start=1):
            content = clean_text(page.extract_text() or "")
            if content:
                sections.append(ExtractedSection(content, [], index))
        if not sections:
            raise ValueError("PDF 中没有可提取文本；扫描版 PDF 请先进行 OCR")
        return sections

    text = clean_text(path.read_text(encoding="utf-8-sig"))
    if not text:
        raise ValueError("文件内容为空")
    if suffix != ".md" and media_type not in {"text/markdown", "text/x-markdown"}:
        return [ExtractedSection(text, [])]

    sections: list[ExtractedSection] = []
    headings: list[str] = []
    buffer: list[str] = []
    for line in text.splitlines():
        match = HEADING_RE.match(line)
        if match:
            if buffer and clean_text("\n".join(buffer)):
                sections.append(ExtractedSection(clean_text("\n".join(buffer)), headings.copy()))
            level, title = len(match.group(1)), match.group(2)
            headings = headings[: level - 1] + [title]
            buffer = []
        else:
            buffer.append(line)
    if buffer and clean_text("\n".join(buffer)):
        sections.append(ExtractedSection(clean_text("\n".join(buffer)), headings.copy()))
    return sections or [ExtractedSection(text, [])]


def chunk_sections(
    sections: list[ExtractedSection], target_tokens: int = 400, overlap_tokens: int = 60
) -> list[TextChunk]:
    chunks: list[TextChunk] = []
    for section in sections:
        raw_paragraphs = [
            item.strip() for item in re.split(r"\n\s*\n", section.text) if item.strip()
        ]
        paragraphs: list[str] = []
        for paragraph in raw_paragraphs:
            if len(approximate_tokens(paragraph)) <= target_tokens:
                paragraphs.append(paragraph)
                continue
            sentences = [item for item in re.split(r"(?<=[。！？.!?])\s*", paragraph) if item]
            for sentence in sentences:
                if len(approximate_tokens(sentence)) <= target_tokens:
                    paragraphs.append(sentence)
                else:
                    paragraphs.extend(
                        sentence[index : index + target_tokens]
                        for index in range(0, len(sentence), target_tokens)
                    )
        current: list[str] = []
        current_count = 0
        for paragraph in paragraphs:
            paragraph_count = len(approximate_tokens(paragraph))
            if current and current_count + paragraph_count > target_tokens:
                content = "\n\n".join(current)
                times = TIMECODE_RE.findall(content)
                chunks.append(
                    TextChunk(
                        content,
                        section.heading_path,
                        section.page_number,
                        current_count,
                        times[0] if times else None,
                        times[-1] if times else None,
                    )
                )
                overlap: list[str] = []
                overlap_count = 0
                for previous in reversed(current):
                    count = len(approximate_tokens(previous))
                    if overlap_count + count > overlap_tokens:
                        break
                    overlap.insert(0, previous)
                    overlap_count += count
                current, current_count = overlap, overlap_count
            current.append(paragraph)
            current_count += paragraph_count
        if current:
            content = "\n\n".join(current)
            times = TIMECODE_RE.findall(content)
            chunks.append(
                TextChunk(
                    content,
                    section.heading_path,
                    section.page_number,
                    current_count,
                    times[0] if times else None,
                    times[-1] if times else None,
                )
            )
    return chunks


def needs_medical_notice(query: str) -> bool:
    return bool(MEDICAL_TERMS.search(query))
