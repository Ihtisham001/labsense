"""Local PyMuPDF + Pillow + Tesseract OCR extraction engine (no external API calls)."""

import hashlib
import io
import math
import time
from dataclasses import dataclass
from decimal import Decimal

import fitz
import pytesseract
from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.config import Settings


class OcrExtractionError(Exception):
    """Sanitized OCR extraction failure carrying a safe error code and non-PHI message."""

    def __init__(self, error_code: str, safe_message: str) -> None:
        super().__init__(safe_message)
        self.error_code = error_code
        self.safe_message = safe_message


@dataclass(frozen=True)
class PageTextResult:
    """Extracted text, extraction method, and engine OCR confidence for one page.

    ``ocr_confidence`` stores the mean word-level Tesseract confidence in ``[0, 1]`` for OCR
    pages and is strictly ``None`` for embedded-text PDF pages where OCR did not execute.
    """

    page_number: int
    method: str  # "embedded_text" | "ocr"
    text: str
    ocr_confidence: Decimal | None = None


@dataclass(frozen=True)
class DocumentExtractionResult:
    """Complete page-indexed text extraction result for a document."""

    extraction_method: str  # "pymupdf_text" | "pymupdf_ocr" | "hybrid" | "tesseract_image" | "none"
    page_count: int
    pages: list[PageTextResult]
    full_text: str


def verify_document_integrity(*, data: bytes, expected_sha256: str) -> None:
    """Verify stored bytes match recorded SHA-256 digest before OCR processing."""
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected_sha256.lower():
        raise OcrExtractionError(
            "file_integrity_mismatch",
            "Document integrity verification failed prior to OCR processing.",
        )


def _preprocess_image_for_ocr(
    image: Image.Image,
    *,
    max_pixels: int,
    max_dimension: int,
) -> Image.Image:
    """Normalize orientation, validate pixel bounds, grayscale, and enhance contrast."""
    width, height = image.size
    if width <= 0 or height <= 0:
        raise OcrExtractionError("malformed_image", "Image dimensions are invalid or empty.")
    if width > max_dimension or height > max_dimension or (width * height) > max_pixels:
        raise OcrExtractionError(
            "image_dimensions_exceeded",
            "Image dimensions exceed configured OCR safety limits.",
        )

    transposed = ImageOps.exif_transpose(image)
    grayscale = transposed.convert("L")
    if grayscale.width < 900:
        scale = min(2, max_dimension // max(grayscale.width, 1))
        if scale >= 2 and (grayscale.width * scale * grayscale.height * scale) <= max_pixels:
            grayscale = grayscale.resize(
                (grayscale.width * scale, grayscale.height * scale),
                Image.Resampling.BICUBIC,
            )
    return ImageOps.autocontrast(grayscale)


def _reconstruct_lines_and_confidence(
    tsv_data: dict[str, list[object]],
) -> tuple[str, Decimal | None]:
    """Reconstruct line-ordered text and compute mean Tesseract word confidence (0..1)."""
    texts = tsv_data.get("text") or []
    confs = tsv_data.get("conf") or []
    blocks = tsv_data.get("block_num") or []
    pars = tsv_data.get("par_num") or []
    lines = tsv_data.get("line_num") or []

    grouped_lines: dict[tuple[int, int, int], list[str]] = {}
    ordered_keys: list[tuple[int, int, int]] = []
    valid_confs: list[float] = []

    for idx, raw_word in enumerate(texts):
        word = str(raw_word or "").strip()
        if not word:
            continue
        key = (
            int(blocks[idx]) if idx < len(blocks) else 0,
            int(pars[idx]) if idx < len(pars) else 0,
            int(lines[idx]) if idx < len(lines) else idx,
        )
        if key not in grouped_lines:
            grouped_lines[key] = []
            ordered_keys.append(key)
        grouped_lines[key].append(word)

        if idx < len(confs):
            try:
                conf_val = float(confs[idx])  # type: ignore[arg-type]
                if 0.0 <= conf_val <= 100.0:
                    valid_confs.append(conf_val / 100.0)
            except (TypeError, ValueError):
                pass

    reconstructed = "\n".join(" ".join(grouped_lines[k]) for k in ordered_keys).strip()
    if not valid_confs:
        return reconstructed, None
    mean_conf = Decimal(str(round(sum(valid_confs) / len(valid_confs), 4))).quantize(
        Decimal("0.0001")
    )
    return reconstructed, mean_conf


def _run_tesseract_ocr(image: Image.Image, *, timeout_seconds: float) -> tuple[str, Decimal | None]:
    """Execute local Tesseract OCR and return extracted text plus mean engine word confidence."""
    remaining = max(int(round(timeout_seconds)), 1)
    try:
        tsv_data = pytesseract.image_to_data(
            image,
            lang="eng",
            config="--psm 6",
            timeout=remaining,
            output_type=pytesseract.Output.DICT,
        )
        text, mean_conf = _reconstruct_lines_and_confidence(tsv_data)
        return text, mean_conf
    except pytesseract.TesseractNotFoundError as exc:
        raise OcrExtractionError(
            "ocr_engine_unavailable",
            "Local Tesseract OCR engine is not installed or unavailable.",
        ) from exc
    except RuntimeError as exc:
        raise OcrExtractionError(
            "ocr_timeout",
            "OCR processing exceeded the configured maximum execution time.",
        ) from exc
    except pytesseract.TesseractError as exc:
        raise OcrExtractionError(
            "ocr_processing_failed",
            "OCR engine could not extract text from the rendered page.",
        ) from exc


def _extract_image_document(
    data: bytes,
    *,
    settings: Settings,
) -> DocumentExtractionResult:
    """Validate, preprocess, and run Tesseract OCR on a single JPEG or PNG upload."""
    Image.MAX_IMAGE_PIXELS = settings.ocr_max_image_pixels
    try:
        with Image.open(io.BytesIO(data)) as verified_probe:
            verified_probe.verify()
        with Image.open(io.BytesIO(data)) as loaded:
            loaded.load()
            processed = _preprocess_image_for_ocr(
                loaded,
                max_pixels=settings.ocr_max_image_pixels,
                max_dimension=settings.ocr_max_image_dimension,
            )
    except OcrExtractionError:
        raise
    except Image.DecompressionBombError as exc:
        raise OcrExtractionError(
            "image_dimensions_exceeded",
            "Image size exceeds configured OCR decompression safety limits.",
        ) from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise OcrExtractionError(
            "malformed_image",
            "Image file is corrupted or cannot be decoded safely.",
        ) from exc

    text, ocr_conf = _run_tesseract_ocr(
        processed, timeout_seconds=float(settings.ocr_job_timeout_seconds)
    )
    page = PageTextResult(page_number=1, method="ocr", text=text, ocr_confidence=ocr_conf)
    return DocumentExtractionResult(
        extraction_method="tesseract_image" if text else "none",
        page_count=1,
        pages=[page],
        full_text=text,
    )


def _extract_pdf_document(
    data: bytes,
    *,
    settings: Settings,
) -> DocumentExtractionResult:
    """Extract embedded text with PyMuPDF first; fall back per page to Tesseract OCR."""
    Image.MAX_IMAGE_PIXELS = settings.ocr_max_image_pixels
    deadline = time.monotonic() + float(settings.ocr_job_timeout_seconds)

    try:
        pdf = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise OcrExtractionError(
            "malformed_pdf",
            "PDF document is corrupted or could not be parsed safely.",
        ) from exc

    try:
        if getattr(pdf, "is_encrypted", False):
            raise OcrExtractionError(
                "encrypted_pdf_unsupported",
                "Password-protected PDFs cannot be processed by automated OCR.",
            )

        page_count = len(pdf)
        if page_count <= 0:
            raise OcrExtractionError("empty_pdf", "PDF document contains zero pages.")
        if page_count > settings.ocr_max_pages:
            raise OcrExtractionError(
                "page_limit_exceeded",
                (
                    f"Document has {page_count} pages, exceeding the "
                    f"{settings.ocr_max_pages}-page limit."
                ),
            )

        pages: list[PageTextResult] = []
        used_embedded = False
        used_ocr = False
        total_chars = 0
        max_total_chars = 2_000_000
        scale = settings.ocr_render_dpi / 72.0
        matrix = fitz.Matrix(scale, scale)

        for idx in range(page_count):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OcrExtractionError(
                    "ocr_timeout",
                    "PDF OCR processing exceeded the configured maximum execution time.",
                )

            page = pdf.load_page(idx)
            embedded_text = (page.get_text("text") or "").strip()
            if (total_chars + len(embedded_text)) > max_total_chars:
                raise OcrExtractionError(
                    "ocr_text_limit_exceeded",
                    "Extracted PDF text exceeds maximum allowed cumulative character limit.",
                )

            if len(embedded_text) >= settings.ocr_min_embedded_text_chars:
                used_embedded = True
                total_chars += len(embedded_text)
                pages.append(
                    PageTextResult(
                        page_number=idx + 1,
                        method="embedded_text",
                        text=embedded_text,
                        ocr_confidence=None,
                    )
                )
                continue

            # Pre-check expected rasterized page dimensions BEFORE MuPDF allocates pixmap buffer
            rect = page.rect
            est_w = int(math.ceil(abs(rect.width) * scale))
            est_h = int(math.ceil(abs(rect.height) * scale))
            if (
                est_w <= 0
                or est_h <= 0
                or max(est_w, est_h) > settings.ocr_max_image_dimension
                or (est_w * est_h) > settings.ocr_max_image_pixels
            ):
                raise OcrExtractionError(
                    "image_dimensions_exceeded",
                    "Rendered PDF page dimensions exceed configured OCR pixel limits.",
                )

            # Scanned or low-text page: render raster pixmap and execute local Tesseract OCR.
            pixmap = page.get_pixmap(matrix=matrix, alpha=False)
            if (pixmap.width * pixmap.height) > settings.ocr_max_image_pixels:
                raise OcrExtractionError(
                    "image_dimensions_exceeded",
                    "Rendered PDF page dimensions exceed configured OCR pixel limits.",
                )

            mode = "RGB" if pixmap.n >= 3 else "L"
            rendered = Image.frombytes(mode, (pixmap.width, pixmap.height), pixmap.samples)
            processed = _preprocess_image_for_ocr(
                rendered,
                max_pixels=settings.ocr_max_image_pixels,
                max_dimension=settings.ocr_max_image_dimension,
            )
            ocr_text, ocr_conf = _run_tesseract_ocr(processed, timeout_seconds=remaining)
            if len(ocr_text) >= len(embedded_text) and ocr_text:
                used_ocr = True
                pages.append(
                    PageTextResult(
                        page_number=idx + 1,
                        method="ocr",
                        text=ocr_text,
                        ocr_confidence=ocr_conf,
                    )
                )
            else:
                if embedded_text:
                    used_embedded = True
                pages.append(
                    PageTextResult(
                        page_number=idx + 1,
                        method="embedded_text",
                        text=embedded_text,
                        ocr_confidence=None,
                    )
                )
    finally:
        pdf.close()

    if used_embedded and used_ocr:
        overall_method = "hybrid"
    elif used_ocr:
        overall_method = "pymupdf_ocr"
    elif used_embedded:
        overall_method = "pymupdf_text"
    else:
        overall_method = "none"

    full_text = "\n\n".join(p.text for p in pages if p.text).strip()
    return DocumentExtractionResult(
        extraction_method=overall_method,
        page_count=len(pages),
        pages=pages,
        full_text=full_text,
    )


def extract_document_text(
    *,
    data: bytes,
    mime_type: str,
    expected_sha256: str,
    settings: Settings,
) -> DocumentExtractionResult:
    """Verify integrity and extract page-indexed text locally without calling external APIs."""
    verify_document_integrity(data=data, expected_sha256=expected_sha256)

    if mime_type == "application/pdf":
        return _extract_pdf_document(data, settings=settings)
    if mime_type in {"image/jpeg", "image/png"}:
        return _extract_image_document(data, settings=settings)

    raise OcrExtractionError(
        "unsupported_document_format",
        "Document format is not supported for OCR extraction.",
    )
