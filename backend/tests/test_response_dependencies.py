"""An enhanced scene reaches exactly its own immutable original files and refuses an incomplete replica."""
import hashlib
from grimoire.core.identity import SourceRef
from grimoire.sync.history import invalid_changes
from grimoire.store.layout import address_parts
from test_recovered_scene_import import CHAT
from test_variant_frozen_generation import replay_scene


def test_frozen_prompt_is_chat_pinned_owner_downloadable_and_required_at_transfer(tmp_path):
    screen, rid = replay_scene(tmp_path, [])
    args = {"chat": str(CHAT)}
    with screen:
        originals = screen("responses.sources", **args)["files"]
        snap = next(f for f in originals if f["family"] == "response_snapshot")
        assert "/response-prompts/" + rid + "/primary-" in snap["path"]
        assert snap["ref"] in screen.api.store.read(CHAT).record.extra["response_files"]
        import base64
        chunk = screen("responses.original", **args, ref=snap["ref"], page=1)
        assert hashlib.sha256(base64.b64decode(chunk["data"])).hexdigest() == snap["sha256"]
        loc = "/".join(address_parts(CHAT))
        pinloc = "/".join(address_parts(SourceRef.parse(snap["ref"])))
        store = screen.api.store
        files = store.scan().files
        # A fresh receiver lacks the chat's frozen source. A later change can also lose only the chunk.
        incomplete = {path: data for path, data in files.items() if path != pinloc}
        assert loc in invalid_changes({}, incomplete)
        assert not invalid_changes({}, files)
        index = store.check_definition(SourceRef.parse(snap["ref"])).envelope
        part = "/".join(address_parts(SourceRef.parse(index.payload["chunks"][0]["ref"])))
        assert part in invalid_changes(files, {}, (part,))
