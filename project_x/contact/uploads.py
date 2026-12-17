import os

from rest_framework.exceptions import ValidationError

from main.uploads import DOCUMENT_LABEL, document_type, image_type

MAX_FILES = 3
MAX_FILE_BYTES = 5 * 1024 * 1024
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".jfif", ".png", ".webp"}


def attachment_type(upload):
  """The file's content type if its name and its content are both an allowed image or document, else None"""
  # The name is checked for photos too: it reaches the inbox, where a real photo called `invoice.exe` is still a risk
  if os.path.splitext(upload.name or "")[1].lower() in IMAGE_EXTENSIONS:
    return image_type(upload)
  return document_type(upload)


def read_attachments(uploads):
  """(filename, bytes, content type) for each file, ready to email. Refuses them all if one isn't allowed."""
  if len(uploads) > MAX_FILES:
    raise ValidationError({"attachments": [f"You can attach up to {MAX_FILES} files."]})
  attachments = []
  for upload in uploads:
    if upload.size > MAX_FILE_BYTES:
      raise ValidationError({"attachments": [f"{upload.name} is too big. The limit is {MAX_FILE_BYTES // (1024 * 1024)} MB per file."]})
    content_type = attachment_type(upload)
    if not content_type:
      raise ValidationError({"attachments": [f"{upload.name} can't be attached. Use a JPG, PNG or WebP image, or a {DOCUMENT_LABEL} document."]})
    attachments.append((upload.name, upload.read(), content_type))
  return attachments
