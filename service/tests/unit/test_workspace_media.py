"""T17.2: the media sniff/naming module's own contract.

The attachment suite is the behavioral regression net for the extraction
(it must pass unchanged); these cases pin what the *future* consumers
(workspace browse, T17.5) lean on: SVG never sniffs as an image, short
heads are safe, and an unlisted name never guesses past octet-stream.
"""

from __future__ import annotations

from app.workspace.media import (
    IMAGE_SIGNATURES,
    OCTET_STREAM,
    SNIFF_HEAD_BYTES,
    guess_media_type,
    sniff_image_media_type,
)


class TestSniffImage:
    def test_the_four_rasters_and_webp(self) -> None:
        assert sniff_image_media_type(b"\x89PNG\r\n\x1a\n" + b"x" * 8) == "image/png"
        assert sniff_image_media_type(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
        assert sniff_image_media_type(b"GIF87a....") == "image/gif"
        assert sniff_image_media_type(b"GIF89a....") == "image/gif"
        assert sniff_image_media_type(b"RIFFxxxxWEBPxxxx") == "image/webp"

    def test_svg_never_sniffs(self) -> None:
        # Text with script capacity: no image label, no matter the name.
        assert (
            sniff_image_media_type(
                b"<svg xmlns='http://www.w3.org/2000/svg'>"
                b"<script>alert(1)</script></svg>"
            )
            is None
        )

    def test_signature_only_at_offset_zero(self) -> None:
        assert sniff_image_media_type(b"junk\x89PNG\r\n\x1a\n") is None

    def test_short_heads_are_safe_not_wrong(self) -> None:
        assert sniff_image_media_type(b"") is None
        assert sniff_image_media_type(b"RIFF") is None  # webp needs bytes 8:12
        assert sniff_image_media_type(b"\xff\xd8") is None  # jpeg wants the marker
        assert sniff_image_media_type(b"GIF87") is None  # one byte short of 87a


class TestGuessMediaType:
    def test_representative_names(self) -> None:
        assert guess_media_type("notes.md") == "text/markdown"
        assert guess_media_type("page.html") == "text/html"
        assert guess_media_type("data.jsonl") == "application/x-ndjson"
        assert guess_media_type("script.py") == "text/x-python"
        # Naming only: the *display* type may say svg, the image label
        # still comes from sniffing alone (nothing here renders inline).
        assert guess_media_type("logo.svg") == "image/svg+xml"

    def test_case_insensitive_suffix(self) -> None:
        assert guess_media_type("NOTES.MD") == "text/markdown"
        assert guess_media_type("Readme.Markdown") == "text/markdown"

    def test_unlisted_and_dotless_land_on_octet_stream(self) -> None:
        assert guess_media_type("notes") == OCTET_STREAM
        assert guess_media_type("archive.tar.gz") == OCTET_STREAM  # last suffix only
        assert guess_media_type("plot.bin") == OCTET_STREAM
        assert guess_media_type("file.") == OCTET_STREAM

    def test_head_size_covers_every_signature(self) -> None:
        # The 32-byte budget must keep covering the table it was sized for.
        longest = max(len(sig) for sig, _ in IMAGE_SIGNATURES)
        assert SNIFF_HEAD_BYTES >= 12  # RIFF at 0, WEBP at 8
        assert SNIFF_HEAD_BYTES >= longest
