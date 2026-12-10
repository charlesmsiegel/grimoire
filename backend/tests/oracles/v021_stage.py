"""Create and read a synthetic historical stage with the tagged V1 store."""
import json
import sys
from pathlib import Path

from grimoire import store
from grimoire.store.expression_library import contracts, read, write
from grimoire.store.tracker import fields, paths, provenance, records, walk
from grimoire.store.vn import read as vn


cid, sid, mode, casual, armor = sys.argv[1:]
ref = "characters:mara"
target = contracts.ExpressionTarget("world", "saltmarch", "characters", "mara", "default")
casual_art, armor_art = Path(casual).read_bytes(), Path(armor).read_bytes()
write.apply_effective(target, [
    {"op": "create-outfit", "outfit": "casual", "metadata": {"presentation": {"scale": 1.25}}},
    {"op": "put-expression", "outfit": "casual", "expression": "neutral", "data": casual_art},
    {"op": "put-expression", "outfit": "casual", "expression": "determined", "data": casual_art},
    {"op": "create-outfit", "outfit": "armor", "metadata": {"clothing_aliases": ["coat"]}},
    {"op": "put-expression", "outfit": "armor", "expression": "joy", "data": armor_art},
], expected_effective_revision=read.effective(target)["effective_revision"])

vn.scene(cid, sid)
initial = store.scenes.append_message(cid, sid, "user", "I wait for the gate.")
identity = store.scenes.scene_identity(cid, sid)
first_key = walk.key_at(cid, sid, initial)
proof = provenance.capture(cid, sid, first_key)
assert proof is not None
records.save(cid, identity, first_key, {}, changed=[], fields_digest=fields.digest(fields.effective(cid, sid)),
             model="test", provenance=proof)

at = store.scenes.append_message(cid, sid, "assistant", "The gate opens.", speaker="Mara")
vn.scene(cid, sid)
messages = store.scenes.read_scene(cid, sid)["messages"]
post = messages[at]
if mode == "multipart":
    store.responses.save_variant(cid, sid, post["response_id"], "The gate opens wider.", "complete", part="b")
    messages = store.scenes.read_scene(cid, sid)["messages"]
tracked = [message for message in messages if message.get("response_id") == post["response_id"]]
key = walk.ordered_keys(cid, sid)[-1][1]
assert key.startswith("r-" + post["response_id"])
if mode == "disabled":
    fields.write_world_layer("saltmarch", {"off": ["expression-mood"]})
snapshot = {ref: {"present": mode != "absent", "fields": {
    "clothing": {"value": "coat", "aware": "present"},
    "visible_mood": {"value": "joy", "aware": "present"},
    "expression-outfit": {"value": "casual", "aware": "present"},
    "expression-mood": {"value": "determined", "aware": "self" if mode == "private" else "present"},
    "true_mood": {"value": "private-synthetic", "aware": "self"},
}}}
proof = provenance.capture(cid, sid, key)
assert proof is not None
records.save(cid, identity, key, snapshot, changed=[], fields_digest=fields.digest(fields.effective(cid, sid)),
             model="test", provenance=proof, expressions={
                 "scene_identity": identity, "key": key, "post_id": tracked[-1]["post_id"],
                 "versions": {ref: "older" if mode == "wrong-version" else "default"}})
later = store.scenes.append_message(cid, sid, "assistant", "The lantern flickers.", speaker="Mara")
later_post = store.scenes.read_scene(cid, sid)["messages"][later]
if mode == "index-malformed":
    index_path = paths.scene_dir(cid, identity) / "index.json"
    index_path.write_text('{"entries": malformed}', encoding="utf-8")
elif mode == "index-pending":
    records.mark_pending(cid, identity, key)
result = {}
for message in [*tracked, later_post]:
    post_id = message["post_id"]
    stage = vn.post(cid, sid, post_id)
    actor = next(a for a in stage["actors"] if a["ref"] == ref)
    result[post_id] = {"outfit": actor["automatic_outfit"], "sprites": [
        [*row["url"].split("/image", 1)[0].split("/")[-2:], row["presentation"]["scale"]]
        for row in actor["candidates"] if "/expressions/" in row["url"]]}
print(json.dumps(result))
