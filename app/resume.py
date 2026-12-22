"""Reads the text of a resume."""

from pathlib import Path

import docx
import pypdf

from app.config import ConfigError


def read_resume(path: Path) -> str:
    if not path.is_file():
        raise ConfigError(f"Resume {path} not found. Check 'resume' in config.yaml.")
    try:
        match path.suffix.lower():
            case ".pdf":
                text = "\n".join(page.extract_text() for page in pypdf.PdfReader(path).pages)
            case ".docx":
                text = docx_text(path)
            case ".txt" | ".md":
                text = path.read_text(encoding="utf-8")
            case _:
                raise ConfigError(f"Resume {path.name} must be a .pdf, .docx, .txt or .md file.")
    except ConfigError:
        raise
    except Exception as error:  # The parsers raise many types for damaged files.
        raise ConfigError(f"Could not read resume {path.name}: {error}") from error

    text = text.strip()
    if len(text) < 100:
        raise ConfigError(
            f"Found almost no text in {path.name}. A scanned resume has no readable text; "
            "export it from your word processor instead."
        )
    return text


def docx_text(path: Path) -> str:
    """Text of paragraphs and tables, in reading order. Many resumes use tables for layout."""

    def walk(container):
        for block in container.iter_inner_content():
            if isinstance(block, docx.table.Table):
                for row in block.rows:
                    seen = set()
                    for cell in row.cells:
                        if cell._tc not in seen:  # Merged cells are repeated.
                            seen.add(cell._tc)
                            yield from walk(cell)
            else:
                yield block.text

    return "\n".join(walk(docx.Document(str(path))))
