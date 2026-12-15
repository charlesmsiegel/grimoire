"""Upgrade an earlier partial import and keep ordinary history readable to its writer."""

import io
import subprocess
import zipfile

import pytest

from grimoire.import_v1 import read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.response_lengths.drift import KEPT_ORIGINS, native_window
from grimoire.response_lengths.library import imported_preferences
from grimoire.store import LibraryStore
from image_fixtures import handle
from import_fixtures import ARCHIVE, CAMPAIGN_ID, Env
from scene_fixtures import MARA, V1_CHAT, say, secure
from store_helpers import OWNER
from test_v1_play_state_wire import prompts, scenario
from test_v1_portrayal_previous_client import REPO, run_previous
from textapi_fixtures import Device
from v1_fixture import write


PREVIOUS_RESPONSE_WRITER = "a4407783816d8c1dd34d847c49ff34551dc23735"


@pytest.fixture(scope="module")
def response_writer(tmp_path_factory):
    if subprocess.run(["git", "cat-file", "-e", PREVIOUS_RESPONSE_WRITER + "^{commit}"], cwd=REPO,
                      capture_output=True).returncode:
        pytest.skip("The pinned previous response settings writer is unavailable in this checkout.")
    old = tmp_path_factory.mktemp("previous-response")
    exported = subprocess.check_output(
        ["git", "archive", "--format=zip", PREVIOUS_RESPONSE_WRITER, "--", "backend/src/grimoire"], cwd=REPO)
    with zipfile.ZipFile(io.BytesIO(exported)) as archive:
        archive.extractall(old)
    return old


def test_previous_partial_writer_then_response_lengths_preserves_preceding_history(tmp_path, response_writer):
    env = Env(tmp_path)
    write(env.v1, "config.md", "---\nresponse_continuation_words: 35\n---\n")
    source = env.v1
    root = env.store.root
    env.store.close()
    receipt_before = run_previous(response_writer, env, """
import json, sys
from pathlib import Path
from grimoire.core.identity import ChatRef
from grimoire.import_v1 import read_receipts
from grimoire.import_v1.catalog import Catalog
from grimoire.store import LibraryStore
from image_fixtures import handle
from import_fixtures import ARCHIVE
from store_helpers import OWNER
src, root, home = map(Path, sys.argv[1:4])
with LibraryStore.open(root) as store:
    catalogue = Catalog(store, home=home, environ={})
    inventory = catalogue.refresh(src, ARCHIVE)
    catalogue.plan(ARCHIVE, inventory["generation"], {"campaigns":[sys.argv[4]]}, handle=handle(), owner=OWNER).apply()
    receipt = read_receipts(store, ARCHIVE)
    print(json.dumps({"chat":store.read(ChatRef.parse(sys.argv[5])).etag,"run":receipt.run}))
""", source, root, env.home, CAMPAIGN_ID, V1_CHAT)
    with LibraryStore.open(root) as store:
        assert imported_preferences(store, V1_CHAT, OWNER) is None
        catalog = Catalog(store, home=env.home, environ={})
        inventory = catalog.refresh(source, ARCHIVE)
        plan = catalog.plan(ARCHIVE, inventory["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
        source.rename(tmp_path / "offline")
        plan.apply()
        assert read_receipts(store, ARCHIVE).run == receipt_before["run"] + 1
        assert store.read(V1_CHAT).etag == receipt_before["chat"]
        assert imported_preferences(store, V1_CHAT, OWNER).targets.continuation.words.count == 35
    secure(root)
    with Device(root, [say("Mara waits."), say("Dawn arrives."), say("Mara hears a knock."), say("A door opens.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text="Who is there?")
        for _ in range(2):
            device("generate", chat=chat, speakers=[str(MARA)], director=True)
        runner = device.table.runner
        pending = runner.open(V1_CHAT).pending
        lines = [pending.takes[0].shown()[0].line_id, pending.takes[1].shown()[1].line_id]
        kept = runner.keep_lines(V1_CHAT, device.table.owner, lines, turn=pending.turn_id)
        ref = kept.ref
        retained = dict(kept.extras[KEPT_ORIGINS])
        assert "At most 35 words" in prompts(device)[-1]
    actual = run_previous(response_writer, env, """
import json, sys
from dataclasses import replace
from grimoire.core.identity import TurnRef
from grimoire.scene import turn_from_payload, turn_to_payload
from grimoire.store.jsonfmt import thaw
from scene_fixtures import Table
from pathlib import Path
with Table(Path(sys.argv[1])) as table:
    ref = TurnRef.parse(sys.argv[2])
    turn = table.store.read(ref)
    parsed = turn_from_payload(ref, turn.record.schema, turn.record.payload)
    rewritten = replace(parsed, extras={**parsed.extras, "older_writer_check": True})
    txn = table.store.transaction()
    txn.put(replace(turn.record, payload=turn_to_payload(rewritten)), turn.etag)
    txn.commit(table.owner)
    print(json.dumps(thaw(table.store.read(ref).record.payload)))
""", root, ref)
    assert actual[KEPT_ORIGINS] == retained and actual["older_writer_check"] is True
    with Device(root) as renewed:
        parsed = renewed.table.runner.open(V1_CHAT).records[-1]
        assert [item.identity for item in native_window((parsed,), MARA)] == lines[:1]
        assert imported_preferences(renewed.table.store, V1_CHAT, OWNER).targets.continuation.words.count == 35
