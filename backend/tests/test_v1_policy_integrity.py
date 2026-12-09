"""A partially edited imported record cannot publish its protected authoring fields."""
from copy import deepcopy
import json

import pytest

from chat_fixtures import Clock, Ids
from import_fixtures import Env
from store_helpers import OWNER, authorizer
from test_sourceapi import edit
from grimoire.core.identity import SourceRef
from grimoire.sourceapi import SourceApi
from grimoire.store.layout import definition_parts
from grimoire.textapi import ApiRefused


def test_damaged_import_cannot_publish_protected_fields_through_native_editor(tmp_path):
    env = Env(tmp_path)
    for family in ("items", "lore", "greetings"):
        path = env.v1 / "worlds" / "saltmarch" / family / "glass.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text("---\nsecrecy: gm-only\n---\nPrivate history.", encoding="utf-8")
    env.rescan()
    rows = env.plan().apply().review["mapping"]["records"]
    api = SourceApi(env.store, authorizer("sources", "campaigns"), owner=OWNER, clock=Clock(), new_id=Ids())
    fields = {"item": ("description", "Edited history."),
              "lorebook": ("entries", [{"keys": ["glass"], "content": "Edited history."}]),
              "scenario": ("openings", [{"id": "first", "text": "Edited history."}])}
    for row in rows:
        if not row["legacy_id"].endswith("/glass.md"):
            continue
        ref = SourceRef.parse(row["ref"])
        key, edit_value = fields.pop(ref.kind)
        native = env.store.root.joinpath(*definition_parts(ref))
        original = json.loads(native.read_bytes())
        for damage in ("missing", "wrong_type", "public_copy"):
            document = deepcopy(original)
            slot = "authored_" + key
            payload = document["payload"]
            if damage == "missing":
                del payload["v1_access"][slot]
            elif damage == "wrong_type":
                payload["v1_access"][slot] = {"malformed": True}
            else:
                payload[key] = payload["v1_access"][slot]
            native.write_text(json.dumps(document), encoding="utf-8")
            head = env.store.read_source(ref.source).etag
            with pytest.raises(ApiRefused) as refused:
                edit(api, str(ref), "sources.save", fields={key: edit_value})
            assert refused.value.reason == "invalid_policy"
            assert env.store.read_source(ref.source).etag == head
            assert "Edited history." not in native.read_text(encoding="utf-8")
    assert not fields
