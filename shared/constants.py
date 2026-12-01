from __future__ import annotations

from enum import StrEnum


class ToolMode(StrEnum):
    COMPRESS_VIDEO = "Compress Video"
    REMOVE_BG = "Remove BG"
    PDF_TOOLS = "PDF Tools"


class PdfOperation(StrEnum):
    MERGE = "Merge PDFs"
    SPLIT_EXTRACT = "Split / Extract Pages"
    IMAGES_TO_PDF = "Images to PDF"
    PDF_TO_DOCX = "PDF to DOCX"
    DOCX_TO_PDF = "DOCX to PDF"


class ExtractFormat(StrEnum):
    SINGLE_PDF = "1 PDF"
    SPLIT_PDFS = "Split PDFs"
    PNG = "PNG"
    JPG = "JPG"


class UtilizationMode(StrEnum):
    BALANCED = "Balanced"
    MAX_SPEED = "Max Speed"
    ECO_COOL = "Eco / Cool"


OUTPUT_FORMATS: tuple[str, ...] = ("mp4", "mkv", "mov", "webm")
UTILIZATION_MODES: tuple[str, ...] = tuple(m.value for m in UtilizationMode)

NVENC_PRESET_MAP: dict[str, str] = {
    "ultrafast": "p1",
    "superfast": "p2",
    "veryfast": "p2",
    "faster": "p3",
    "fast": "p3",
    "medium": "p4",
    "slow": "p5",
    "slower": "p6",
    "veryslow": "p7",
}

AMF_QUALITY_MAP: dict[str, str] = {
    "ultrafast": "speed",
    "superfast": "speed",
    "veryfast": "speed",
    "faster": "speed",
    "fast": "speed",
    "medium": "balanced",
    "slow": "quality",
    "slower": "quality",
    "veryslow": "quality",
}

VP9_CPU_USED_MAP: dict[str, str] = {
    "ultrafast": "5",
    "superfast": "5",
    "veryfast": "4",
    "faster": "4",
    "fast": "4",
    "medium": "3",
    "slow": "2",
    "slower": "1",
    "veryslow": "0",
}

VALID_MAX_FPS: tuple[str, ...] = ("Auto (cap 60)", "Original", "60", "30", "24")
VALID_AUDIO_BITRATES: tuple[str, ...] = ("Auto", "192k", "128k", "96k", "64k", "48k", "Mute")
MAX_HEIGHT_OPTIONS: tuple[str, ...] = ("Auto", "2160", "1080", "720", "480", "360")

BG_MODELS: list[str] = ["u2netp", "u2net", "isnet-general-use", "birefnet-general-lite"]
BG_BACKDROP_OPTIONS: tuple[str, ...] = ("Transparent", "White", "Black", "Green")

PDF_MODES: list[str] = [op.value for op in PdfOperation]
EXTRACT_FORMATS: list[str] = [fmt.value for fmt in ExtractFormat]
EXTRACT_DPI_OPTIONS: list[str] = ["150", "200", "300"]

VIDEO_EXTS: set[str] = {
    ".mp4",
    ".mkv",
    ".mov",
    ".avi",
    ".webm",
    ".m4v",
    ".flv",
    ".wmv",
    ".ts",
    ".m2ts",
    ".mts",
    ".mpg",
    ".mpeg",
    ".3gp",
    ".ogv",
}
IMAGE_EXTS: set[str] = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}
PDF_EXTS: set[str] = {".pdf"}
DOCX_EXTS: set[str] = {".docx", ".doc"}

GITHUB_REPO = "Hakdoooooooooooog/media-utilities"
GITHUB_ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "api.github.com",
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)
