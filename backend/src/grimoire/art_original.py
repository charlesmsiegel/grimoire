"""Owner-qualified V1 artwork originals, independent of renderability."""
from __future__ import annotations

import base64
import hashlib
import io
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PIL import Image

from grimoire.core.identity import ImageRef, SourceRef
from grimoire.store import RecordEnvelope, StoredDefinition, StoredSource
from grimoire.store.media import MAX_BLOB_BYTES, sniff

if TYPE_CHECKING:
    from grimoire.import_v1._art_capture import CapturedBytes

CHUNK_BYTES = 48 * 1024
CHUNK_SCHEMA = "grimoire.art-original-chunk.v1"
MAX_FRAME_PIXELS = 16_777_216
MAX_TOTAL_PIXELS = 67_108_864
MAX_FRAMES = 512


def decoded_extension(data: bytes) -> str | None:
    """Only expose verified encoded images whose complete frames fit the import budget."""
    ext = sniff(data)
    if not ext or len(data) > MAX_BLOB_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.format != {"png": "PNG", "jpg": "JPEG", "gif": "GIF", "webp": "WEBP"}[ext]:
                return None
            if probe.width * probe.height > MAX_FRAME_PIXELS:
                return None
            probe.verify()
        with Image.open(io.BytesIO(data)) as image:
            pixels = 0
            for frame in range(MAX_FRAMES + 1):
                try:
                    image.seek(frame)
                except EOFError:
                    return ext
                count = image.width * image.height
                pixels += count
                if frame == MAX_FRAMES or count > MAX_FRAME_PIXELS or pixels > MAX_TOTAL_PIXELS:
                    return None
                image.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None
    return None


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def original_pin(archive: str, scope: str, path: str, digest: str) -> SourceRef:
    coordinate = json.dumps([scope, path, digest], ensure_ascii=True, separators=(",", ":")).encode()
    return SourceRef("import:" + archive, "art-original", "a-" + _digest(coordinate)[:32], "r1")


def _page(pin, index):
    return SourceRef(pin.source, "art-bytes", f"{pin.entity_id}-{index}", pin.revision)


@dataclass
class Original:
    archive: str
    scope: str
    path: str
    sha256: str
    data: CapturedBytes
    image: ImageRef | None

    @property
    def pin(self):
        return original_pin(self.archive, self.scope, self.path, self.sha256)

    def row(self):
        return {"pin": str(self.pin), "scope": self.scope, "path": self.path, "sha256": self.sha256,
                "size": self.data.size, "status": "image" if self.image else "opaque",
                "image": str(self.image) if self.image else None}

    def records(self, owner):
        if self.image:
            return
        data = self.data.read()
        for offset in range(0, len(data), CHUNK_BYTES):
            seq = offset // CHUNK_BYTES
            part = data[offset:offset + CHUNK_BYTES]
            yield RecordEnvelope(_page(self.pin, seq), {
                "original": str(self.pin), "ordinal": seq, "data": base64.b64encode(part).decode("ascii"),
            }, owner=owner, extra={"schema": CHUNK_SCHEMA})


class OriginalUnavailable(ValueError):
    pass


def read_original(store, pin: str, scope: str, owner: str) -> bytes:
    sink = io.BytesIO()
    copy_original(store, pin, scope, owner, sink)
    return sink.getvalue()


def copy_original(store, pin: str, scope: str, owner: str, sink) -> int:
    """Resolve an admitted original by scope and receipt, then verify its exact bytes."""
    from grimoire.import_v1 import read_receipts
    ref = SourceRef.parse(pin)
    namespace, _, archive = ref.source.partition(":")
    if namespace != "import" or ref.kind != "art-original" or ref.revision != "r1":
        raise OriginalUnavailable("Unknown original")
    with store.read_pass():
        source = store.check_source(ref.source)
        if not isinstance(source, StoredSource) or source.manifest.owner != owner:
            raise OriginalUnavailable("Original owner unavailable")
        if scope.startswith("campaign:"):
            if store.campaign_presence(scope.split(":", 1)[1]) == "absent":
                raise OriginalUnavailable("Missing campaign")
        elif not isinstance(store.check_source(scope), StoredSource):
            raise OriginalUnavailable("Source unavailable")
        rows = read_receipts(store, archive).mapping.get("art_originals", ())
        row = next((r for r in rows if r.get("pin") == pin and r.get("scope") == scope), None)
        if not row or original_pin(archive, scope, row["path"], row["sha256"]) != ref:
            raise OriginalUnavailable("Original unavailable in this scope")
        size = row["size"]
        if type(size) is not int or not 0 <= size <= MAX_BLOB_BYTES:
            raise OriginalUnavailable("Invalid original size")
        digest = hashlib.sha256()
        written = 0
        if row["status"] == "image":
            from grimoire.images.codec import image_from_payload
            image = ImageRef.parse(row["image"])
            if image.scope != scope:
                raise OriginalUnavailable("Image belongs to another scope")
            stored = store.read(image)
            blob = image_from_payload(stored.record.payload).blob
            if blob.sha256 != row["sha256"] or blob.size != size:
                raise OriginalUnavailable("Image no longer matches the original")
            data = store.read_blob(blob.sha256, blob.ext)
            sink.write(data)
            digest.update(data)
            written = len(data)
        else:
            for offset in range(0, size, CHUNK_BYTES):
                seq = offset // CHUNK_BYTES
                page = store.check_definition(_page(ref, seq))
                if (not isinstance(page, StoredDefinition) or page.envelope.owner != owner
                        or page.envelope.extra.get("schema") != CHUNK_SCHEMA):
                    raise OriginalUnavailable("Original page unavailable")
                payload = page.envelope.payload
                if payload.get("original") != pin or payload.get("ordinal") != seq:
                    raise OriginalUnavailable("Original page does not match")
                part = base64.b64decode(payload["data"], validate=True)
                if len(part) != min(CHUNK_BYTES, size - offset):
                    raise OriginalUnavailable("Original page size does not match")
                sink.write(part)
                digest.update(part)
                written += len(part)
        if written != size or digest.hexdigest() != row["sha256"]:
            raise OriginalUnavailable("Original digest does not match")
        return written
