"""Library-owned settings for pictures in generation requests."""
from dataclasses import replace

from grimoire.store import RecordNotFound, SourceManifest

SOURCE = "library:post-images"
SCHEMA = "grimoire.post-image-settings.v1"


def read_settings(store, owner):
    try:
        record = store.read_source(SOURCE)
    except RecordNotFound:
        return {"send_images": "off", "send_images_limit": 3, "expected": None}
    meta = record.manifest.extra
    if record.manifest.owner != owner or meta.get("settings_schema") != SCHEMA:
        raise ValueError("A different source occupies the post image settings.")
    setting, limit = meta.get("send_images"), meta.get("send_images_limit")
    if setting not in ("on", "off") or type(limit) is not int or not 0 <= limit <= 20:
        raise ValueError("The saved library picture settings cannot be read.")
    return {"send_images": setting, "send_images_limit": limit, "expected": record.etag}


def update_settings(store, owner, handle, args):
    current = read_settings(store, owner)
    setting, limit = args.get("send_images"), args.get("send_images_limit")
    if set(args) != set(current) or setting not in ("on", "off") or type(limit) is not int or not 0 <= limit <= 20:
        raise ValueError("Choose whether to send pictures and a limit from 0 to 20.")
    if args["expected"] != current["expected"]:
        raise ValueError("Picture settings changed. Reopen them before editing.")
    old = (store.read_source(SOURCE).manifest if current["expected"] else
           SourceManifest(SOURCE, owner, "Post image settings"))
    manifest = replace(old, extra={**old.extra, "settings_schema": SCHEMA, "send_images": setting,
                                   "send_images_limit": limit})
    tx = store.transaction()
    tx.put(manifest, current["expected"])
    tx.commit(handle)
    return read_settings(store, owner)
