"""Lower a bounded set of already selected references for one provider attempt."""
import base64
import io
from dataclasses import dataclass
from typing import Callable

from PIL import Image, ImageOps

from grimoire.store.media import MAX_BLOB_BYTES

from .config import RouteChoice
from .request import ModelRequest, PostImage, compose_images


def send_limit(setting, value=3):
    if setting != "on":
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return 3
    return min(number, 20) if number >= 0 else 3


def encode_post_picture(data: bytes) -> tuple[str, bytes] | None:
    """Encode only pixels from the eligible native image for one approved request."""
    if not data or len(data) > MAX_BLOB_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(data)) as source:
            if source.format not in {"PNG", "JPEG", "GIF", "WEBP"}:
                return None
            source.draft(None, (1024, 1024))
            if source.width * source.height > 24_000_000:
                return None
            source.seek(0)
            frame = ImageOps.exif_transpose(source)
            frame.thumbnail((1024, 1024))
            alpha = "A" in frame.getbands() or "transparency" in frame.info
            pixels = frame.convert("RGBA" if alpha else "RGB")
            pixels.info.clear()
            buffer = io.BytesIO()
            if alpha:
                pixels.save(buffer, "PNG", optimize=True)
            else:
                pixels.save(buffer, "JPEG", quality=85)
            encoded = buffer.getvalue()
            if len(encoded) <= 3_750_000:
                return ("image/png" if alpha else "image/jpeg"), encoded
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        pass
    return None


@dataclass(frozen=True)
class PostImages:
    budget: Callable[[RouteChoice], int]
    load: Callable[[PostImage], tuple[str, bytes] | None]

    def messages(self, request: ModelRequest, route: RouteChoice):
        selected = compose_images(request, self.budget(route))
        lowered = []
        count = 0
        for message in selected.messages:
            parts = []
            offset = 0
            for ref in message.images:
                try:
                    picture = self.load(ref)
                except (OSError, ValueError):
                    continue
                if picture is None:
                    continue
                mime, data = picture
                if mime not in ("image/png", "image/jpeg") or not data or len(data) > 3_750_000:
                    continue
                position = len(message.content) if ref.after is None else ref.after
                if not offset <= position <= len(message.content):
                    continue
                if position > offset:
                    parts.append({"type": "text", "text": message.content[offset:position]})
                offset = position
                if ref.carried_alt is not None:
                    parts.append({"type": "text", "text": f"[Image from the previous reply: {ref.carried_alt}]"})
                encoded = base64.b64encode(data).decode("ascii")
                parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}})
                count += 1
            if not parts and message.carrier:
                continue
            if parts and offset < len(message.content):
                parts.append({"type": "text", "text": message.content[offset:]})
            content = parts or message.content
            lowered.append({"role": message.role, "content": content})
        return lowered, count
