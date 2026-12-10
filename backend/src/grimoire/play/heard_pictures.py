"""Look up pictures only for a heard line from the exact historical chat and listener."""
import json
from dataclasses import replace

from grimoire.generation.brief import HeardPicture
from grimoire.imagestore import ImageLibrary
from grimoire.migrate_v1._text import image_occurrences
from grimoire.providers.post_images import PostImages, encode_post_picture, send_limit
from grimoire.providers.request import PostImage
from grimoire.store import StoreError

from .historical_pages import history_record, story_pages
from .picture_settings import read_settings
from .post_art import CampaignArtwork


class HeardPictures:
    def __init__(self, runner, chat, listener):
        self.store, self.owner, self.chat = runner.store, runner.owner, chat
        self.library = ImageLibrary(runner.store, runner.handle, owner=runner.owner)
        self.listener = listener
        self.audience = str(listener) if listener else "director"
        self.capable = runner.runtime.reads_post_images

    def budget(self, route):
        if not self.capable(route):
            return 0
        try:
            cfg = read_settings(self.store, self.owner)
            return send_limit(cfg["send_images"], cfg["send_images_limit"])
        except (OSError, ValueError, StoreError):
            return 0

    def _available(self, wanted, *, before=None, by_url=False):
        stored = self.store.read(self.chat).record
        if stored.owner != self.owner:
            return {}
        history = history_record(stored, self.chat)
        if history is None:
            return {}
        art = CampaignArtwork(self.store, self.library, history, self.owner)
        available = {}
        for page in story_pages(self.store, self.chat, phase="prompt") or ():
            for post, witnesses in zip(page.posts, page.witnesses, strict=True):
                if not post.text or (self.listener and self.listener not in witnesses):
                    continue
                if self.listener and (post.speaker.role == "narrator" or post.extras.get("v1_narrator")):
                    continue
                for index, (_, _, _, url) in enumerate(image_occurrences(post.text)):
                    picture = HeardPicture.from_post(page, post, index, url)
                    if picture is None:
                        continue
                    key = picture.key()
                    if before is not None and picture.ordinal >= before:
                        continue
                    if by_url:
                        key = url
                    if wanted is not None and key not in wanted:
                        continue
                    # Repeated ordinals in a multipart response without an exact part witness are ambiguous.
                    if key in available:
                        available[key] = None
                        continue
                    image = art.image(url)
                    available[key] = (picture, image) if by_url and image else image
        return available

    def frozen_resolver(self, before):
        """Bind only unambiguous preceding actor-visible occurrences in this exact scene."""
        if type(before) is not int or before < 1:
            return lambda _: None
        try:
            with self.store.read_pass():
                allowed = self._available(None, before=before, by_url=True)
        except (OSError, ValueError, StoreError):
            allowed = {}

        def resolve(url):
            match = allowed.get(url)
            if match:
                picture, image = match
                return PostImage(str(self.chat), json.dumps(picture.key(), separators=(",", ":")), str(image), self.audience)
            return None

        return resolve

    def prepare(self, request, heard, route):
        limit = self.budget(route)
        if not limit:
            return request
        try:
            with self.store.read_pass():
                allowed = self._available({p.key() for line in heard for p in line.pictures})
        except (OSError, ValueError, StoreError):
            return request
        refs = []
        for line in heard:
            for picture in line.pictures:
                key = picture.key()
                image = allowed.get(key)
                if image:
                    refs.append(PostImage(str(self.chat), json.dumps(key, separators=(",", ":")), str(image), self.audience))
        messages = list(request.messages)
        if refs and messages[-1].role == "user":
            messages[-1] = replace(messages[-1], images=tuple(refs[-limit:]))
        return replace(request, messages=tuple(messages))

    def messages(self, request, route):
        budget = self.budget(route)
        if not budget:
            return PostImages(lambda _: 0, lambda _: None).messages(request, route)
        try:
            with self.store.read_pass():
                wanted = {tuple(json.loads(ref.post)) for message in request.messages for ref in message.images
                          if ref.chat == str(self.chat) and ref.audience == self.audience}
                allowed = self._available(wanted)
                def load(ref):
                    if ref.chat != str(self.chat) or ref.audience != self.audience:
                        return None
                    try:
                        image = allowed.get(tuple(json.loads(ref.post)))
                        if image is None or str(image) != ref.image:
                            return None
                        return encode_post_picture(self.library.read_image_bytes(image))
                    except (ValueError, OSError, StoreError):
                        return None
                return PostImages(lambda _: budget, load).messages(request, route)
        except (ValueError, OSError, StoreError):
            return PostImages(lambda _: 0, lambda _: None).messages(request, route)
