"""Генератор аккуратного делового `.docx` (OOXML) на чистом stdlib Python без внешних зависимостей."""

from __future__ import annotations

import io
import re
import zipfile
from xml.sax.saxutils import escape

# Удаляем недопустимые в XML 1.0 управляющие символы, чтобы Word и ElementTree никогда не падали
_ILLEGAL_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")

_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*•▪◦])\s+(.*)$")
_NUMBERED_PREFIX_RE = re.compile(r"^\s*(\d+[.)])\s+(.*)$")
_MD_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*#*$")
_INLINE_BOLD_SPLIT_RE = re.compile(r"(\*\*[^*]+\*\*)")
_KEY_VALUE_LINE_RE = re.compile(r"^([A-Za-zА-Яа-яЁё0-9 /+.#-]{2,32}):\s+(.+)$")

_KNOWN_SECTION_TITLES: frozenset[str] = frozenset(
    {
        "желаемая должность",
        "целевая должность",
        "о себе",
        "кратко о себе",
        "профиль",
        "ключевые навыки",
        "навыки",
        "навыки и инструменты",
        "ключевые навыки и инструменты",
        "технологии и инструменты",
        "стек",
        "опыт работы",
        "опыт и достижения",
        "опыт",
        "проекты",
        "достижения",
        "ключевые проекты",
        "языки",
        "иностранные языки",
        "образование",
        "курсы и сертификаты",
        "сертификаты",
        "контакты",
        "дополнительно",
        "target role",
        "summary",
        "profile",
        "about",
        "key skills",
        "skills",
        "technical skills",
        "experience",
        "work experience",
        "experience and achievements",
        "projects",
        "achievements",
        "languages",
        "education",
        "certifications",
        "contacts",
    }
)

_CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>
"""

_ROOT_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""

_DOC_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>
"""

_STYLES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:docDefaults>
    <w:rPrDefault>
      <w:rPr>
        <w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri" w:eastAsia="Calibri"/>
        <w:color w:val="1F2937"/>
        <w:sz w:val="21"/>
        <w:szCs w:val="21"/>
      </w:rPr>
    </w:rPrDefault>
    <w:pPrDefault>
      <w:pPr>
        <w:spacing w:before="0" w:after="90" w:line="276" w:lineRule="auto"/>
      </w:pPr>
    </w:pPrDefault>
  </w:docDefaults>

  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
    <w:qFormat/>
    <w:pPr>
      <w:spacing w:before="0" w:after="90" w:line="276" w:lineRule="auto"/>
    </w:pPr>
    <w:rPr>
      <w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>
      <w:color w:val="1F2937"/>
      <w:sz w:val="21"/>
      <w:szCs w:val="21"/>
    </w:rPr>
  </w:style>

  <w:style w:type="paragraph" w:styleId="ResumeTitle">
    <w:name w:val="Resume Title"/>
    <w:basedOn w:val="Normal"/>
    <w:qFormat/>
    <w:pPr>
      <w:keepNext/>
      <w:spacing w:before="0" w:after="50" w:line="260" w:lineRule="auto"/>
    </w:pPr>
    <w:rPr>
      <w:rFonts w:ascii="Segoe UI" w:hAnsi="Segoe UI" w:cs="Segoe UI"/>
      <w:b/>
      <w:color w:val="0F172A"/>
      <w:sz w:val="40"/>
      <w:szCs w:val="40"/>
    </w:rPr>
  </w:style>

  <w:style w:type="paragraph" w:styleId="ResumeSubtitle">
    <w:name w:val="Resume Subtitle"/>
    <w:basedOn w:val="Normal"/>
    <w:qFormat/>
    <w:pPr>
      <w:spacing w:before="0" w:after="160" w:line="260" w:lineRule="auto"/>
      <w:pBdr>
        <w:bottom w:val="single" w:sz="12" w:space="8" w:color="2563EB"/>
      </w:pBdr>
    </w:pPr>
    <w:rPr>
      <w:rFonts w:ascii="Segoe UI" w:hAnsi="Segoe UI" w:cs="Segoe UI"/>
      <w:b/>
      <w:color w:val="1D4ED8"/>
      <w:sz w:val="24"/>
      <w:szCs w:val="24"/>
    </w:rPr>
  </w:style>

  <w:style w:type="paragraph" w:styleId="SectionHeading">
    <w:name w:val="Section Heading"/>
    <w:basedOn w:val="Normal"/>
    <w:qFormat/>
    <w:pPr>
      <w:keepNext/>
      <w:spacing w:before="220" w:after="90" w:line="260" w:lineRule="auto"/>
      <w:pBdr>
        <w:bottom w:val="single" w:sz="4" w:space="4" w:color="CBD5E1"/>
      </w:pBdr>
    </w:pPr>
    <w:rPr>
      <w:rFonts w:ascii="Segoe UI" w:hAnsi="Segoe UI" w:cs="Segoe UI"/>
      <w:b/>
      <w:color w:val="1D4ED8"/>
      <w:sz w:val="23"/>
      <w:szCs w:val="23"/>
    </w:rPr>
  </w:style>

  <w:style w:type="paragraph" w:styleId="ResumeBullet">
    <w:name w:val="Resume Bullet"/>
    <w:basedOn w:val="Normal"/>
    <w:pPr>
      <w:ind w:left="360" w:hanging="180"/>
      <w:spacing w:before="0" w:after="65" w:line="276" w:lineRule="auto"/>
    </w:pPr>
    <w:rPr>
      <w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>
      <w:color w:val="1F2937"/>
      <w:sz w:val="21"/>
      <w:szCs w:val="21"/>
    </w:rPr>
  </w:style>
</w:styles>
"""


def _xml_text(value: str) -> str:
    """Очищает недопустимые управляющие символы и экранирует XML-спецсимволы `&`, `<`, `>`."""
    clean = _ILLEGAL_XML_CHARS_RE.sub("", str(value or ""))
    return escape(clean)


def _run_xml(text: str, *, bold: bool = False, color: str | None = None, size_half_pt: int | None = None) -> str:
    """Собирает валидный OOXML-фрагмент `<w:r>` с сохранением пробелов."""
    rpr_parts: list[str] = []
    if bold:
        rpr_parts.append("<w:b/>")
    if color:
        rpr_parts.append(f'<w:color w:val="{color}"/>')
    if size_half_pt is not None:
        rpr_parts.append(f'<w:sz w:val="{int(size_half_pt)}"/><w:szCs w:val="{int(size_half_pt)}"/>')
    rpr = f"<w:rPr>{''.join(rpr_parts)}</w:rPr>" if rpr_parts else ""
    return f'<w:r>{rpr}<w:t xml:space="preserve">{_xml_text(text)}</w:t></w:r>'


def _inline_runs_xml(text: str) -> str:
    """Конвертирует строку (с поддержкой `**жирного**` и `Ключ: значение`) в последовательность `<w:r>`."""
    if "**" in text:
        runs: list[str] = []
        for token in _INLINE_BOLD_SPLIT_RE.split(text):
            if not token:
                continue
            if token.startswith("**") and token.endswith("**") and len(token) > 4:
                runs.append(_run_xml(token[2:-2], bold=True, color="0F172A"))
            else:
                runs.append(_run_xml(token))
        if runs:
            return "".join(runs)

    m_kv = _KEY_VALUE_LINE_RE.match(text)
    if m_kv and not m_kv.group(1).lower().startswith(("http", "https")):
        label = f"{m_kv.group(1).strip()}: "
        val = m_kv.group(2).strip()
        return _run_xml(label, bold=True, color="0F172A") + _run_xml(val)

    return _run_xml(text)


def _is_section_header(line: str) -> tuple[bool, str]:
    """Определяет, является ли строка заголовком секции резюме, и возвращает очищенный текст заголовка."""
    m_md = _MD_HEADING_RE.match(line)
    if m_md:
        title = m_md.group(2).strip(" :*").strip()
        return True, title

    stripped = line.strip()
    if not stripped or len(stripped) > 55:
        return False, stripped

    no_colon = stripped.rstrip(":").strip()
    norm = no_colon.lower().replace("ё", "е")
    if norm in _KNOWN_SECTION_TITLES:
        return True, no_colon

    # Короткая строка полностью в ВЕРХНЕМ РЕГИСТРЕ (без точки в конце и без маркеров списка)
    if (
        3 <= len(no_colon) <= 36
        and no_colon.isupper()
        and any(ch.isalpha() for ch in no_colon)
        and not stripped.endswith(".")
        and not _BULLET_PREFIX_RE.match(stripped)
    ):
        return True, no_colon

    return False, stripped


def _build_document_xml(resume_text: str, full_name: str = "", target_role: str = "") -> str:
    """Формирует `word/document.xml` с аккуратной деловой типографикой и валидным экранированием."""
    paragraphs: list[str] = []

    clean_name = _ILLEGAL_XML_CHARS_RE.sub("", str(full_name or "")).strip()
    clean_role = _ILLEGAL_XML_CHARS_RE.sub("", str(target_role or "")).strip()
    raw_text = _ILLEGAL_XML_CHARS_RE.sub("", str(resume_text or "")).replace("\r\n", "\n").replace("\r", "\n")

    lines = raw_text.splitlines()
    start_idx = 0

    # Если full_name не передан, но резюме начинается с `# Заголовок`, поднимаем его в шапку документа
    if not clean_name and lines:
        first_non_empty = next((i for i, ln in enumerate(lines) if ln.strip()), None)
        if first_non_empty is not None:
            m_h1 = re.match(r"^#\s+(.+?)\s*#*$", lines[first_non_empty].strip())
            if m_h1:
                clean_name = m_h1.group(1).strip()
                start_idx = first_non_empty + 1

    # Шапка документа с крупным заголовком и тонким акцентным разделителем
    if clean_name and clean_role:
        paragraphs.append(
            f'<w:p><w:pPr><w:pStyle w:val="ResumeTitle"/></w:pPr>{_run_xml(clean_name)}</w:p>'
        )
        paragraphs.append(
            f'<w:p><w:pPr><w:pStyle w:val="ResumeSubtitle"/></w:pPr>{_run_xml(clean_role)}</w:p>'
        )
    elif clean_name:
        paragraphs.append(
            '<w:p><w:pPr><w:pStyle w:val="ResumeTitle"/>'
            '<w:spacing w:before="0" w:after="160"/>'
            '<w:pBdr><w:bottom w:val="single" w:sz="12" w:space="8" w:color="2563EB"/></w:pBdr>'
            f"</w:pPr>{_run_xml(clean_name)}</w:p>"
        )
    elif clean_role:
        paragraphs.append(
            '<w:p><w:pPr><w:pStyle w:val="ResumeTitle"/>'
            '<w:spacing w:before="0" w:after="160"/>'
            '<w:pBdr><w:bottom w:val="single" w:sz="12" w:space="8" w:color="2563EB"/></w:pBdr>'
            f"</w:pPr>{_run_xml(clean_role)}</w:p>"
        )

    for raw_ln in lines[start_idx:]:
        stripped = raw_ln.strip()
        if not stripped:
            continue

        # Горизонтальный разделитель markdown (`---` / `___`)
        if re.fullmatch(r"[-_=*]{3,}", stripped):
            paragraphs.append(
                '<w:p><w:pPr><w:spacing w:before="80" w:after="100"/>'
                '<w:pBdr><w:bottom w:val="single" w:sz="6" w:space="2" w:color="CBD5E1"/></w:pBdr>'
                "</w:pPr></w:p>"
            )
            continue

        is_hdr, hdr_text = _is_section_header(stripped)
        if is_hdr and hdr_text:
            paragraphs.append(
                f'<w:p><w:pPr><w:pStyle w:val="SectionHeading"/></w:pPr>{_run_xml(hdr_text)}</w:p>'
            )
            continue

        m_bullet = _BULLET_PREFIX_RE.match(raw_ln)
        if m_bullet:
            bullet_body = m_bullet.group(1).strip()
            if bullet_body:
                bullet_marker = _run_xml("• ", bold=True, color="2563EB")
                paragraphs.append(
                    '<w:p><w:pPr><w:pStyle w:val="ResumeBullet"/></w:pPr>'
                    f"{bullet_marker}{_inline_runs_xml(bullet_body)}</w:p>"
                )
            continue

        m_num = _NUMBERED_PREFIX_RE.match(raw_ln)
        if m_num:
            num_prefix = _run_xml(f"{m_num.group(1)} ", bold=True, color="1D4ED8")
            num_body = m_num.group(2).strip()
            if num_body:
                paragraphs.append(
                    '<w:p><w:pPr><w:pStyle w:val="ResumeBullet"/></w:pPr>'
                    f"{num_prefix}{_inline_runs_xml(num_body)}</w:p>"
                )
            continue

        paragraphs.append(
            f'<w:p><w:pPr><w:pStyle w:val="Normal"/></w:pPr>{_inline_runs_xml(stripped)}</w:p>'
        )

    if not paragraphs:
        paragraphs.append("<w:p/>")

    body_xml = "\n    ".join(paragraphs)
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">\n'
        "  <w:body>\n"
        f"    {body_xml}\n"
        "    <w:sectPr>\n"
        '      <w:pgSz w:w="11906" w:h="16838"/>\n'
        '      <w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" '
        'w:header="708" w:footer="708" w:gutter="0"/>\n'
        "    </w:sectPr>\n"
        "  </w:body>\n"
        "</w:document>\n"
    )


def render_resume_docx_bytes(
    resume_text: str,
    full_name: str = "",
    target_role: str = "",
) -> bytes:
    """Генерирует валидный OOXML `.docx` в памяти на чистом stdlib Python (0 внешних зависимостей)."""
    document_xml = _build_document_xml(resume_text, full_name=full_name, target_role=target_role)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML.encode("utf-8"))
        zf.writestr("_rels/.rels", _ROOT_RELS_XML.encode("utf-8"))
        zf.writestr("word/_rels/document.xml.rels", _DOC_RELS_XML.encode("utf-8"))
        zf.writestr("word/styles.xml", _STYLES_XML.encode("utf-8"))
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))

    return buf.getvalue()
