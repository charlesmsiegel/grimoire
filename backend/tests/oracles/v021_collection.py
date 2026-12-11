"""Execute the collection reader and world exporter from the pinned product in a separate process.

This script runs with only the released package on its import path. Every library it receives
is created by the test or copied into a new temporary directory for this single exporter.
"""
import hashlib
import io
import json
import os
import sys
import zipfile
from pathlib import Path

from PIL import Image
from grimoire.store import image_collections, image_store, proclock, world_bundle, worlds


def build(collection):
    result = []
    for label in ("Pool", "Meadow"):
        worlds.create_world(label)
    for color in ("red", "green", "blue", "yellow"):
        output = io.BytesIO()
        Image.new("RGB", (4, 4), color).save(output, format="PNG")
        obj = image_store.ingest(output.getvalue(), "png")
        image_store.update(obj.id, lambda raw: {**raw, "description": "Source picture " + color})
        if color == "green":
            from grimoire.store import image_subjects
            image_store.update(obj.id, image_subjects._tagged("world:pool", ["blue-reef"]))
        result.append(obj.id)
    image_collections.publish("pool", collection, result[:3])
    image_collections.publish("meadow", collection, result[3:])
    return {}


def observe(world, collection):
    root = Path(os.environ["GRIMOIRE_HOME"])
    manifest = image_collections.read(world, collection)
    available = image_collections.available(world, collection)
    served = []
    for i, member in enumerate(manifest["members"]):
        path = image_collections.member_path(world, collection, i)
        served.append(None if path is None else {
            "id": member, "index": i, "path": path.relative_to(root).as_posix(),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
    assert [(row["index"], row["image_id"]) for row in available] == [
        (row["index"], row["id"]) for row in served if row]
    target = Path.cwd() / "world.zip"
    try:
        world_bundle.write_bundle(world, target)
    except world_bundle.BundleError as exc:
        assert not target.exists()
        bundle = {"error": str(exc)}
    else:
        with zipfile.ZipFile(target) as archive:
            digest = {name: hashlib.sha256(archive.read(name)).hexdigest() for name in archive.namelist()}
            bundle = {"entries": digest, "format": json.loads(archive.read(world_bundle.MANIFEST_NAME))["format"]}
    return {"members": manifest["members"], "served": served, "bundle": bundle}


def joint_seed(collection, red, blue):
    from grimoire.store import image_subjects
    stream = io.BytesIO()
    Image.new("RGB", (4, 4), "lime").save(stream, format="PNG")
    green = image_store.ingest(stream.getvalue(), "png")
    scopes = ["world:saltmarch", "world:realm", "campaign:the-drowned-ledger"]
    subjects = ["mara", "realm-subject", "campaign-subject"]

    def claims(raw):
        for scope, subject in zip(scopes, subjects):
            raw = image_subjects._tagged(scope, [subject])(raw)
        return {**raw, "description": "Tidal glass in morning light.",
                "sources": [{"url": "https://synthetic.invalid/claim"}],
                "description_conflicts": [{"text": "Archive-only disputed caption."}]}

    image_store.update(red, claims)
    image_collections.publish("saltmarch", collection, [red, green.id, blue])
    image_collections.publish("realm", collection, [red])
    return {"middle": image_store.blob_path(green.blob_sha256, green.ext).relative_to(Path(os.environ["GRIMOIRE_HOME"])).as_posix(),
            "id": green.id}


def joint_observe(world, red):
    from grimoire.store import assets, image_subjects
    from grimoire.store.overlay import _images
    obj = image_store.read(red)
    cid = "the-drowned-ledger"
    rows = _images.list_images(cid, "mara", "default")
    avatar = next((r for r in rows if r["name"] == "avatar"), {})
    root = _images.image_root(cid, "mara", "default", "avatar")
    file = assets.image_path(root, "mara", "default", "avatar")
    scope = "world:" + world
    target = Path.cwd() / "world.zip"
    try:
        world_bundle.write_bundle(world, target)
    except world_bundle.BundleError as exc:
        packed = {"error": str(exc)}
    else:
        with zipfile.ZipFile(target) as archive:
            packed = json.loads(archive.read(f"image-store/objects/{red[4:6]}/{red}.json"))
    return {"focus": _images.read_focus(cid, "mara", "default"), "image_id": avatar.get("image_id"),
            "sha": hashlib.sha256(file.read_bytes()).hexdigest() if file else None,
            "description": _images.read_description(cid, "mara", "default", "avatar"),
            "projection": image_store.project(obj.raw, scope), "subjects": image_subjects._object_subjects(red, scope),
            "packed": packed}


if __name__ == "__main__":
    # POSIX locks deliberately ignore HOME in the product. Give the isolated process its test account.
    proclock._user_home = lambda: Path(os.environ["HOME"])
    action, world, collection = sys.argv[1:]
    if action == "slot-metadata":
        from grimoire.store import image_descriptions, image_subjects
        root = Path(os.environ["GRIMOIRE_HOME"]) / "worlds" / world
        directory = root / "characters/mara/assets/default"
        result = {"captions": image_descriptions.read_in(directory),
                  "shared": image_store.read(collection).raw["description"],
                  "subjects": image_subjects.read_subjects(root, "harbour-dawn")}
    elif action == "joint-seed":
        red, blue = world.split(",")
        result = joint_seed(collection, red, blue)
    elif action == "projected-file":
        target = Path.cwd() / "scope.zip"
        world_bundle.write_bundle(world, target)
        with zipfile.ZipFile(target) as archive:
            result = json.loads(archive.read(f"image-store/objects/{collection[4:6]}/{collection}.json"))
    elif action == "joint-observe":
        result = joint_observe(world, collection)
    else:
        result = build(collection) if action == "build" else observe(world, collection)
    print(json.dumps(result))
