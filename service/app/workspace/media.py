"""Shared media sniffing and naming for bytes that cross the wire (M17/T17.2).

Lifted verbatim from :mod:`app.api.attachments` (T14.3) because the
workspace browse endpoints (T17.5) must call the same bytes "image" or
"not" with the same authority as the upload path: a second sniff table is
a second author of that verdict, and drift is guaranteed. Single-author
rule, same one that keeps :mod:`app.workspace.paths` the only path door.

Division of labor: this module answers *what kind are these bytes*
(magic-prefix sniff) and *what should a name imply* (conservative
extension table). Trusting a client self-report
(``_TRUSTED_CLAIMS`` in the upload route) stays upload-specific — the
workspace case has no client claim to weigh, only bytes on our own disk.

The extension table is for **naming** (``Content-Disposition`` and the
preview's displayed type), never for a render policy: whether bytes are
treated as an image comes from magic signatures only — SVG has no magic
by design and never earns the ``image/*`` label from sniffing, and no
label here authorizes inline rendering (routes stay
``Content-Disposition: attachment``, §8.6's audience rules).
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

#: Magic-bytes prefixes recognized as *images* — exactly the formats the
#: Chat Completions image modality is asked to carry (T14.6's data URLs) and
#: the only bytes allowed the ``image/*`` label. SVG is deliberately absent:
#: it is text with script capacity, gets no modality, and lands as its claim
#: or octet-stream like any non-sniffed type.
IMAGE_SIGNATURES: Final = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)

#: Bytes read up front for sniffing (12 covers the longest signature above
#: and RIFF+WEBP; more costs nothing and lets the text check see NULs).
SNIFF_HEAD_BYTES: Final = 32

#: The honest default for anything unclassifiable.
OCTET_STREAM: Final = "application/octet-stream"


def sniff_image_media_type(head: bytes) -> str | None:
    """The ``image/*`` type these bytes prove, or ``None``.

    Same verdict the upload path has made since T14.3 — webp is a
    container check (RIFF at 0, WEBP at 8), not a prefix, so it lives
    beside the table rather than inside it.
    """
    for signature, media in IMAGE_SIGNATURES:
        if head.startswith(signature):
            return media
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


#: Conservative extension → type map. Everything deliberately absent
#: (archives, binaries, exotic formats) lands as octet-stream, which is
#: the right silence: this table names downloads, it does not classify
#: content. ``.ts`` gets ``text/plain`` because in an agent workspace the
#: name almost always means TypeScript, and the label is naming only —
#: the MPEG transport-stream reading can do no harm through an
#: attachment-disposition response.
_EXT_MEDIA_TYPES: Final = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".text": "text/plain",
    ".log": "text/plain",
    ".tsv": "text/tab-separated-values",
    ".csv": "text/csv",
    ".json": "application/json",
    ".jsonl": "application/x-ndjson",
    ".yaml": "application/x-yaml",
    ".yml": "application/x-yaml",
    ".toml": "application/toml",
    ".ini": "text/plain",
    ".cfg": "text/plain",
    ".py": "text/x-python",
    ".sh": "text/x-shellscript",
    ".bash": "text/x-shellscript",
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".cjs": "text/javascript",
    ".ts": "text/plain",
    ".css": "text/css",
    ".html": "text/html",
    ".htm": "text/html",
    ".xml": "application/xml",
    ".svg": "image/svg+xml",
    ".sql": "text/plain",
}


def guess_media_type(name: str) -> str:
    """The type a *name* implies (download naming, preview display).

    Case-insensitive suffix lookup; no suffix or an unlisted one is
    octet-stream. Never call this a content verdict — bytes outrank
    names, and :func:`sniff_image_media_type` is the only ``image/*``
    authority.
    """
    return _EXT_MEDIA_TYPES.get(Path(name).suffix.lower(), OCTET_STREAM)
