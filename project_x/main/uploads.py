import os

from PIL import Image, UnidentifiedImageError

IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}

# Document types by extension: browsers often send an empty or generic content type for these,
# so the extension picks the type and the file's first bytes must match it
DOCUMENTS = {
    ".pdf": ("application/pdf", (b"%PDF-",)),
    ".doc": ("application/msword", (b"\xd0\xcf\x11\xe0",)),
    ".docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", (b"PK\x03\x04",)),
    ".odt": ("application/vnd.oasis.opendocument.text", (b"PK\x03\x04",)),
    ".rtf": ("application/rtf", (b"{\\rtf",)),
}
DOCUMENT_LABEL = "PDF, Word (DOC, DOCX), ODT or RTF"


def is_image(upload):
    """Pillow can open it, so the content matches an image type and not just the name"""
    try:
        Image.open(upload).verify()
        return True
    except (UnidentifiedImageError, OSError, SyntaxError):
        return False
    finally:
        upload.seek(0)


def document_type(upload):
    """The document's content type if its extension is a known document and its first bytes match, else None"""
    extension = os.path.splitext(upload.name or "")[1].lower()
    if extension not in DOCUMENTS:
        return None
    content_type, signatures = DOCUMENTS[extension]
    header = upload.read(8)
    upload.seek(0)
    return content_type if header.startswith(signatures) else None


def image_type(upload):
    """The image's content type if it's a JPG, PNG or WebP that Pillow can read, else None"""
    content_type = (getattr(upload, "content_type", "") or "").lower()
    return content_type if content_type in IMAGE_TYPES and is_image(upload) else None
