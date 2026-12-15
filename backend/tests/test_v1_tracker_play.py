"""Released Tracker certificates for the separately reviewed actor-play witness."""

import json
import re
from contextlib import closing
from pathlib import Path

import pytest

from grimoire.import_v1.tracker_history_projection import read_index
from grimoire.migrate_v1 import parse_frontmatter, parse_posts
from import_fixtures import Env
from test_v1_catalog_browser import browser, page_at, serve  # noqa: F401
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401

PREVIOUS_TRACKER_READER = "91be0d6b5bf4020b1d9ea6fe1ba92b24a52ca95e"
PREVIOUS_TRACKER_WRITER = "42525e8004d18450e9f443ec56e7510fcf5ec9a9"


@pytest.fixture(scope="module")
def previous_tracker(tmp_path_factory, request):
    import io
    import subprocess
    import zipfile

    from test_v1_portrayal_previous_client import REPO

    preceding = getattr(request, "param", PREVIOUS_TRACKER_READER)
    if subprocess.run(["git", "cat-file", "-e", preceding + "^{commit}"],
                      cwd=REPO, capture_output=True).returncode:
        pytest.skip("Fetch the exact V2 Tracker client before the actor-context upgrade.")
    archive = subprocess.check_output(["git", "archive", "--format=zip", preceding,
                                       "--", "backend/src/grimoire"], cwd=REPO)
    folder = tmp_path_factory.mktemp("previous-tracker")
    with zipfile.ZipFile(io.BytesIO(archive)) as files:
        files.extractall(folder)
    return folder


@pytest.fixture
def released_play(tmp_path, tagged, request):  # noqa: F811
    env = Env(tmp_path)
    many = getattr(request, "param", False)
    with closing(env.store):
        tagged_result = run_tagged(tagged, env, f"many = {many!r}\n" + """
import json, sys
from grimoire import store
from grimoire.store.scene_history import capture, records as history
from grimoire.store.scenes.paths import _scene_path
from grimoire.store.tracker import fields, paths, provenance, records, walk

cid = sys.argv[2]
sid = store.scenes.create_scene(cid, 'Tracker proof')
store.appearances.appear(cid, sid, 'characters', 'mara', 'default', 'npc', narrate=False)
if many:
    store.appearances.appear(cid, sid, 'pcs', 'winifred', 'default', 'player', narrate=False)
    lines = [f'I wait by lantern {number}.' for number in range(8)]
else:
    lines = ('The lantern is ready.', 'I wait.', 'We make for the quay.')
for text in lines:
    store.scenes.append_message(cid, sid, 'user', text)
lifetime = store.scenes.scene_identity(cid, sid)
definition = fields.digest(fields.effective(cid, sid))
posts = store.scenes.read_scene(cid, sid)['messages']
keys = walk.ordered_keys(cid, sid)
ordered = [key for _, key in keys]
written = ordered if many else (ordered[0], ordered[-1])
snap = {'characters:mara': {'present': True, 'fields': {
    'intent': {'value': ['Keep the lantern dark', 'Wait for the tide'], 'aware': [], 'set_by': 'user'},
}}}
for key in written:
    proof = provenance.capture(cid, sid, key)
    assert proof is not None
    records.save(cid, lifetime, key, snap, changed=[], fields_digest=definition, model='user', provenance=proof)
if not many:
    records.mark_pending(cid, lifetime, ordered[1])
    records.mark_failed(cid, lifetime, ordered[1], 'the scene was replaced before the update started')
assert all(provenance.valid(cid, sid, key, records.read_snapshot(cid, lifetime, key)['provenance']) for key in written)
print(json.dumps({'scene': str(_scene_path(cid, sid)), 'folder': str(paths.scene_dir(cid, lifetime)),
    'lifetime': lifetime, 'definition': definition, 'keys': keys, 'posts': posts,
    'present': [sorted(walk.present_at(cid, sid, ix)) for ix, _ in keys],
    'checkpoints': [history.checkpoint(cid, lifetime, posts[ix]['scene_state_token']) for ix, _ in keys],
    'inputs': {'characters:mara': capture.input_digest(cid, 'characters:mara')}}))
""")
    return {**tagged_result, "source": env.v1, "root": env.store.root, "home": env.home}


def _inputs(released):
    _, scene = parse_frontmatter(Path(released["scene"]).read_text(encoding="utf-8"))
    posts, _ = parse_posts(scene, [])
    lifetime = released["lifetime"]
    bindings = {key: {"post_id": released["posts"][i]["post_id"], "ordinal": i, "active": True, "hidden": False}
                for i, key in released["keys"]}
    folder = Path(released["folder"])
    snapshots = {key: json.loads(path.read_bytes()) for key in bindings if (path := folder / f"{key}.json").is_file()}
    index = read_index((folder / "index.json").read_bytes(), snapshots)
    return posts, lifetime, bindings, index, snapshots


def test_play_proof_matches_tagged_order_fields_and_exact_predecessor(released_play):
    from grimoire.import_v1.tracker_play_evidence import verified_snapshots

    posts, lifetime, bindings, index, snapshots = _inputs(released_play)
    first, failed, last = bindings
    verified = verified_snapshots(posts, lifetime, bindings, index, snapshots, released_play["definition"])
    assert list(verified) == [first, last]
    assert verified[last].certificate == snapshots[last]["provenance"]
    assert verified[last].certificate["predecessor"] == {"key": first, "fingerprint": verified[first].fingerprint}
    assert failed not in verified


@pytest.mark.parametrize("corrupt", ("prefix", "fields", "predecessor", "reconstructed", "missing_newer"))
def test_play_proof_does_not_reuse_older_baseline_after_unproved_success(released_play, corrupt):
    from grimoire.import_v1.tracker_play_evidence import verified_snapshots

    posts, lifetime, bindings, index, snapshots = _inputs(released_play)
    first, _, last = bindings
    if corrupt == "reconstructed":
        index = read_index(None, snapshots)
    elif corrupt == "missing_newer":
        del snapshots[last]
    else:
        snapshots[last]["provenance"][corrupt] = (None if corrupt == "predecessor" else
                                                  "f" * len(snapshots[last]["provenance"][corrupt]))
    assert last not in verified_snapshots(posts, lifetime, bindings, index, snapshots, released_play["definition"])
    if corrupt != "reconstructed":
        assert first in verified_snapshots(posts, lifetime, bindings, index, snapshots, released_play["definition"])


def test_checkpoint_requires_newcomer_inputs_and_retained_actor_version(released_play):
    from grimoire.import_v1.tracker_play_evidence import verified_checkpoint

    first, _, last = released_play["checkpoints"]
    actor, = released_play["present"][0]
    inputs = released_play["inputs"]
    assert verified_checkpoint({actor}, set(), first, None, inputs)
    assert not verified_checkpoint({actor}, set(), first, None, {actor: "a" * 64})
    assert not verified_checkpoint({actor}, set(), first, None, {})
    assert verified_checkpoint({actor}, {actor}, last, first, {})
    swapped = {**last, "actors": [{"ref": actor, "version_id": "replacement"}]}
    assert not verified_checkpoint({actor}, {actor}, swapped, first, {})


def test_newcomer_digest_matches_tagged_locked_cards_personas_and_standing_state(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1.tracker_play_evidence import newcomer_digest

    env = Env(tmp_path)
    with closing(env.store):
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import campaigns, characters, overlay, pcs, playstate
from grimoire.store.appearances.versions import locked_version
from grimoire.store.scene_history.capture import input_digest

cid = sys.argv[2]
root = campaigns.campaign_root(cid)
out = []
for kind, actor, opens, directory in (('characters', 'mara', characters.require_version, overlay.char_root),
                                       ('pcs', 'winifred', pcs.require_version, overlay.pc_root)):
    ref = kind + ':' + actor
    vid = locked_version(cid, kind, actor)
    playstate.write_state(root, actor, '## Current state\\nThe lantern is dark.\\n\\n## Knows\\nThe bell is cracked.', kind)
    out.append({'ref': ref, 'version': vid, 'path': str(opens(directory(cid, actor), actor, vid)),
                'state': str(playstate.state_path(root, actor, kind)), 'digest': input_digest(cid, ref)})
print(json.dumps(out))
""")
        for item in expected:
            card = Path(item["path"]).read_bytes()
            state = Path(item["state"]).read_bytes()
            assert newcomer_digest(item["ref"], item["version"], card, state) == item["digest"]
            assert newcomer_digest(item["ref"], item["version"], card, state.replace(b"dark", b"lit")) != item["digest"]
            assert newcomer_digest(item["ref"], item["version"], card, state.replace(b"cracked", b"new")) == item["digest"]


def test_preview_stages_play_witness_and_refuses_a_later_standing_state(released_play):
    from grimoire.import_v1 import ImportRefused
    from grimoire.import_v1.catalog import Catalog
    from grimoire.store import LibraryStore
    from image_fixtures import handle
    from import_fixtures import ARCHIVE
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, write

    source = released_play["source"]
    with closing(LibraryStore.open(released_play["root"])) as store:
        catalog = Catalog(store, home=released_play["home"], environ={})
        scanned = catalog.refresh(source, ARCHIVE)
        plan = catalog.plan(ARCHIVE, scanned["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
        proofs = [path for path in plan.preview() if "/play-witness/" in path]
        assert len(proofs) == 2
        path = f"{CAMPAIGN}/characters/mara/state.md"
        write(source, path, "## Current state\nThe lantern was extinguished.\n")
        with pytest.raises(ImportRefused) as refused:
            plan.apply()
        assert refused.value.reason == "source_changed" and path in str(refused.value)
        assert all(store.read_exact(key) is None for key in proofs)


def test_offline_review_publishes_play_proof_without_requiring_it_for_director_history(released_play, tmp_path):
    from grimoire.app.appapi import AppApi
    from grimoire.import_v1.catalog import Catalog
    from grimoire.store import LibraryStore
    from image_fixtures import handle
    from import_fixtures import ARCHIVE
    from scene_fixtures import secure
    from store_helpers import OWNER
    from textapi_fixtures import Device

    source = released_play["source"]
    root = released_play["root"]
    lifetime = released_play["lifetime"]
    _, last = released_play["keys"][-1]
    with closing(LibraryStore.open(root)) as store:
        catalog = Catalog(store, home=released_play["home"], environ={})
        scanned = catalog.refresh(source, ARCHIVE)
        plan = catalog.plan(ARCHIVE, scanned["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)
        tracker, = [row for row in plan.tracker_history_mapping if row["lifetime"] == lifetime]
        proofs = [path for path in plan.preview() if "/play-witness/" in path]
        assert len(proofs) == 2
        source.rename(tmp_path / "offline")
        plan.apply()
        assert all(store.read_exact(path) is not None for path in proofs)
    for path in proofs:
        root.joinpath(*path.split("/")).rename(tmp_path / (path.split("/")[-2] + ".json"))
    secure(root)
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        args = {"chat": tracker["chat"], "lifetime": lifetime, "key": last, "audience": "director"}
        assert api.call("tracker_history.detail", args)["body"]["snapshot"]["characters:mara"]["fields"]["intent"]["value"] == [
            "Keep the lantern dark", "Wait for the tide",
        ]


def test_refresh_can_use_an_exact_prior_checkpoint_and_blocks_if_it_disappears(released_play, tmp_path):
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.catalog import Catalog
    from grimoire.import_v1.tracker_history_records import record_path
    from grimoire.import_v1.tracker_history_view import list_history, prior_play_witnesses
    from grimoire.store import LibraryStore, StaleWrite
    from image_fixtures import handle
    from import_fixtures import ARCHIVE
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, write

    source = released_play["source"]
    root = released_play["root"]
    first, _, last = [key for _, key in released_play["keys"]]
    with LibraryStore.open(root) as store:
        catalog = Catalog(store, home=released_play["home"], environ={})

        def preview():
            scanned = catalog.refresh(source, ARCHIVE)
            return catalog.plan(ARCHIVE, scanned["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)

        preview().apply()
        write(source, f"{CAMPAIGN}/characters/mara/state.md", "## Current state\nMara has moved to the quay.\n")
        changed = preview()
        (chat, earlier), = changed.tracker_prior_witnesses.items()
        (key, pin), = earlier.items()
        assert key == first
        saved = root.joinpath(*record_path(SourceRef.parse(pin)).split("/"))
        held = saved.rename(tmp_path / "previous-checkpoint.json")
        try:
            with pytest.raises(StaleWrite, match="Earlier Tracker play evidence changed"):
                changed.apply()
        finally:
            held.rename(saved)
        preview().apply()
        qualified = prior_play_witnesses(store, OWNER, chat, (first, last))
        newly_selected, proof = qualified[first]
        assert newly_selected != pin and proof["checkpoint_witness"] == pin
        later, proof = qualified[last]
        assert proof["proof"]["predecessor"]["key"] == first and later != newly_selected
        assert proof["checkpoint_parent"] == newly_selected and "checkpoint_dependencies" not in proof
        assert not [path for path in preview().preview() if "/play-witness/" in path]
        held = saved.rename(tmp_path / "previous-checkpoint.json")
        try:
            assert prior_play_witnesses(store, OWNER, chat, (last,)) == {}
            assert list_history(store, OWNER, chat.scope, chat)["status"] == "available"
        finally:
            held.rename(saved)


@pytest.mark.parametrize("released_play", (True,), indirect=True)
def test_tracker_reuses_one_checkpoint_link_per_post_across_many_approved_updates(released_play, tmp_path, monkeypatch):
    from grimoire.core.identity import ChatRef, SourceRef
    from grimoire.import_v1.catalog import Catalog
    from grimoire.import_v1.tracker_history_records import record_path
    from grimoire.import_v1 import tracker_history_view
    from grimoire.store import LibraryStore
    from image_fixtures import handle
    from import_fixtures import ARCHIVE
    from store_helpers import OWNER
    from v1_fixture import CAMPAIGN, frontmatter, write

    source, root = released_play["source"], released_play["root"]
    keys = [key for _, key in released_play["keys"]]
    with LibraryStore.open(root) as store:
        catalog = Catalog(store, home=released_play["home"], environ={})

        def preview():
            scanned = catalog.refresh(source, ARCHIVE)
            return catalog.plan(ARCHIVE, scanned["generation"], {"whole_library": True}, handle=handle(), owner=OWNER)

        reviewed = preview()
        reviewed.apply()
        approval, = [row for row in reviewed.tracker_history_mapping if row["lifetime"] == released_play["lifetime"]]
        chat = ChatRef.parse(approval["chat"])
        old = [pin for pin, _ in tracker_history_view.prior_play_witnesses(store, OWNER, chat, keys).values()]
        write(source, f"{CAMPAIGN}/pcs/winifred/play/state.md", "## Current state\nWinifred has put on a shawl.\n")
        preview().apply()
        new = list(tracker_history_view.prior_play_witnesses(store, OWNER, chat, keys).values())
        assert [proof["checkpoint_witness"] for _, proof in new] == old
        assert [proof.get("checkpoint_parent") for _, proof in new] == [None, *[pin for pin, _ in new[:-1]]]
        assert all("checkpoint_dependencies" not in proof for _, proof in new)

        def counts(original, operations):
            def checked(*args, **kwargs):
                operations.append(1)
                return original(*args, **kwargs)
            return checked

        editions, witnesses = [], []
        monkeypatch.setattr(tracker_history_view, "_read_edition", counts(tracker_history_view._read_edition, editions))
        monkeypatch.setattr(tracker_history_view, "_witness_body", counts(tracker_history_view._witness_body, witnesses))
        write(source, "worlds/lamps/world.md", frontmatter([("name", "Lamps")]))
        repeat = preview()
        assert len(editions) == 1 and len(witnesses) <= 2 * len(keys)
        assert repeat.tracker_prior_witnesses[chat].keys() == set(keys)
        assert len(repeat.preview()) and not any("/play-witness/" in path for path in repeat.preview())
        editions.clear()
        witnesses.clear()
        repeat.apply()
        assert len(editions) == 1 and len(witnesses) <= 2 * len(keys)

        pin, _ = new[len(new) // 2]
        checkpoint = root.joinpath(*record_path(SourceRef.parse(pin)).split("/"))
        checkpoint.rename(tmp_path / "unavailable-checkpoint.json")
        witnesses.clear()
        remaining = tracker_history_view.prior_play_witnesses(store, OWNER, chat, keys)
        assert keys[0] in remaining and keys[-1] not in remaining
        assert len(witnesses) <= 2 * len(keys)


def test_actor_subject_rule_expiry_matches_tagged_scope_and_rollback(tmp_path, tagged):  # noqa: F811
    from grimoire.import_v1.tracker_play_rules import excluded_subjects, rules_for_scene

    env = Env(tmp_path)
    with closing(env.store):
        expected = run_tagged(tagged, env, """
import json, sys
from grimoire.store import campaigns, pins, scenes

cid = sys.argv[2]
sid = scenes.create_scene(cid, 'Tracker rules')
other = scenes.create_scene(cid, 'Other scene')
pins.set_rule(cid, 'characters:mara', 'exclude', 'campaign')
pins.set_rule(cid, 'pcs:winifred', 'exclude', 'campaign')
pins.set_rule(cid, 'characters:mara', 'pin', 'scene', sid, ttl_posts=3, posts=2)
pins.set_rule(cid, 'pcs:winifred', 'pin', 'scene', other)
counts = (2, 4, 5, 1)
print(json.dumps({'scene': sid, 'path': str(campaigns.campaign_root(cid) / 'pins.json'),
    'excluded': {n: sorted(pins.active(cid, sid, n)['excluded']) for n in counts}}))
""")
        rules = rules_for_scene(Path(expected["path"]).read_bytes(), expected["scene"], {"characters:mara", "pcs:winifred"})
        assert {n: sorted(excluded_subjects(rules, int(n))) for n in expected["excluded"]} == expected["excluded"]
        assert excluded_subjects(rules, None) == {"characters:mara", "pcs:winifred"}


def test_unreadable_pin_rows_withhold_only_their_identifiable_subjects():
    from grimoire.import_v1.tracker_play_rules import excluded_subjects, rules_for_scene

    known = {"characters:mara", "characters:seraphine", "pcs:winifred", "characters:captain"}
    raw = json.dumps({
        "*:characters:mara": None,
        "quay:characters:seraphine": {"ref": "characters:seraphine", "scope": "scene", "mode": "pin", "sid": "other"},
        "quay:pcs:winifred": {"ref": "pcs:winifred", "scope": "scene", "mode": "later", "sid": "quay"},
        "other:characters:captain": {"ref": "characters:captain", "scope": "scene", "mode": "exclude", "sid": "other"},
    }).encode()
    assert excluded_subjects(rules_for_scene(raw, "quay", known), 3) == known - {"characters:captain"}


def test_repeated_native_field_removal_reuses_spelling_with_a_new_incarnation(tmp_path):
    from grimoire.app.appapi import AppApi
    from grimoire.core.identity import SourceRef
    from import_fixtures import ARCHIVE
    from scene_fixtures import secure
    from test_v1_tracker_layers import field
    from textapi_fixtures import Device
    from v1_fixture import write

    env = Env(tmp_path)
    badge = field("badge", "Badge")
    with closing(env.store):
        write(env.v1, "worlds/saltmarch/tracker.json", json.dumps({"fields": [badge]}))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    args = {"archive_id": ARCHIVE, "level": "world", "target": "world:saltmarch"}
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)

        def current():
            view = api.call("tracker.fields", args)
            pin = SourceRef.parse(view["edit"] or view["revision"])
            payload = device.api.store.check_definition(pin).envelope.payload
            return payload["field_lineage"]["owned"].get("badge")

        def edit(fields):
            view = api.call("tracker.fields", args)
            staged = api.call("tracker.layer_plan", {**args, "expected": view["expected"], "layer": {"fields": fields}})
            proposal = staged["proposal"]
            api.call("imports.proposal_apply", {"proposal": proposal["proposal"], "digest": proposal["digest"]})

        initial = current()
        edit([{**badge, "label": "Updated badge"}])
        assert current() == initial
        incarnations = {initial}
        for _ in range(2):
            edit([])
            assert current() is None
            edit([badge])
            arrived = current()
            assert arrived and arrived not in incarnations
            incarnations.add(arrived)


def test_actor_projection_uses_incarnation_presence_and_exact_named_awareness():
    from grimoire.import_v1.tracker_play_projection import TrackerValue, actor_lines

    owner, witness, bystander, absent = [f"characters:{name}" for name in ("owner", "witness", "bystander", "absent")]
    roster = {owner: "An NPC", witness: "Twin", bystander: "Twin", absent: "Returned"}
    fields = [{"key": key, "label": key.title(), "type": "text", "identity": key} for key in ("intent", "pose", "old")]
    proof = {"order": [owner, witness, bystander, absent], "present": {owner: "default", bystander: "default"},
             "fields": [*fields[:2], {**fields[2], "identity": "prior incarnation"}]}
    snapshot = {
        owner: {"present": True, "fields": {"intent": {"value": ["Wait", "Keep the map"], "aware": [witness]},
                                             "pose": {"value": "Kneeling", "aware": "present"},
                                             "old": {"value": "Removed field", "aware": "present"}}},
        absent: {"present": False, "fields": {"intent": {"value": "Absent source", "aware": [witness]}}},
    }
    args = {"roster": roster, "perceived": {owner, bystander}, "excluded": set(), "limit": 500}
    result = actor_lines(snapshot, proof, fields, viewer=witness, **args)
    assert result == (TrackerValue("An NPC", "Intent", "Wait, Keep the map", ("Wait", "Keep the map")),)
    result = actor_lines(snapshot, proof, fields, viewer=bystander, **args)
    assert result == (TrackerValue("An NPC", "Pose", "Kneeling", ("Kneeling",)),)
    assert not actor_lines(snapshot, proof, fields, viewer=bystander, **{**args, "perceived": {bystander}})
    assert not actor_lines(snapshot, proof, fields, viewer=witness, **{**args, "excluded": {owner}})


def test_earlier_npc_only_aside_cannot_become_public_when_the_stage_cast_changes():
    from types import SimpleNamespace

    from grimoire.play.runner import _tracker_public_prose
    from grimoire.runtime.runtime import NpcTrackerRequest
    from scene_fixtures import MARA, SERAPHINE, WINIFRED

    phrase = "The glove conceals a mark"
    line = SimpleNamespace(text=phrase, audience=(MARA, SERAPHINE))
    take = SimpleNamespace(on_stage=(MARA, SERAPHINE, WINIFRED), players=(WINIFRED,))
    turn = SimpleNamespace(posts=(), kept=take, visible=lambda _actor: (line,))
    current = SimpleNamespace(cast=(MARA, SERAPHINE), players=(), staged=True, problems=(), controls=(), imported=None,
                              records=(turn,))
    request = NpcTrackerRequest((), (phrase,), _tracker_public_prose(current), 600, None)
    assert request.exposes_private(phrase)
    line.audience += (WINIFRED,)
    request = NpcTrackerRequest((), (phrase,), _tracker_public_prose(current), 600, None)
    assert not request.exposes_private(phrase)


@pytest.fixture
def tracker_play_library(tmp_path, tagged, request, monkeypatch):  # noqa: F811
    from scene_fixtures import SERAPHINE_CARD, SERAPHINE_DIR, V1_CHAT, secure
    from test_v1_tracker_layers import field
    from v1_fixture import CAMPAIGN, SID, sha, write

    env = Env(tmp_path)
    with closing(env.store):
        for path in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
            write(env.v1, f"{path}/default.json", SERAPHINE_CARD)
        ledger = f"{CAMPAIGN}/appearances.json"
        appearances = json.loads((env.v1 / ledger).read_text(encoding="utf-8"))
        appearances["characters/seraphine"]["base"] = sha(SERAPHINE_CARD)
        write(env.v1, ledger, json.dumps(appearances))
        setting = getattr(request, "param", "")
        if setting in ("response ceiling", "response correction"):
            limit = 99 if setting == "response ceiling" else 9
            config = (env.v1 / "config.md").read_text(encoding="utf-8")
            write(env.v1, "config.md", config.replace(
                "---\n", f"---\nprompt_layout_enabled: on\nresponse_continuation_words: {limit}\n", 1))
            write(env.v1, "prompt_layout.json", json.dumps({
                "sections": [{"id": "response_budget", "enabled": setting == "response ceiling"}],
            }))
        expires_on_next_post = setting == "expiring pin"
        permanent_exclusion = setting == "permanent exclusion"
        variants = setting in ("variants", "frozen variant")
        frozen_variant = setting == "frozen variant"
        public_history = setting == "public history"
        custom_field = setting in ("custom field", "unqualified custom field", "unpublished history")
        unknown_status = setting == "unknown status"
        hidden_identity = setting == "hidden identity"
        if custom_field:
            write(env.v1, "worlds/saltmarch/tracker.json", json.dumps({"fields": [field("badge", "Badge")]}))
        expected = run_tagged(tagged, env, f"""
import json, sys
from grimoire import store
from grimoire.store.context.assemble._inputs import _tracker_read, _tracker_lines
from grimoire.store.scenes.write import set_excluded
from grimoire.store.tracker import fields, paths, provenance, records, walk

cid, sid = sys.argv[2], {SID!r}
if {public_history!r}:
    store.scenes.append_message(cid, sid, 'user', 'The glove conceals a mark.', speaker='Winifred')
at = store.scenes.append_message(cid, sid, 'user', 'I look out toward the boats.', speaker='Winifred')
key = walk.ordered_keys(cid, sid)[-1][1]
assert walk.index_of(cid, sid, key) == at
lifetime = store.scenes.scene_identity(cid, sid)
snapshot = {{'characters:mara': {{'present': True, 'fields': {{
    'intent': {{'value': 'The cargo holds blue stones', 'aware': []}},
    'pose': {{'value': 'Leaning on the rail', 'aware': 'present'}},
    'condition': {{'value': ['The glove conceals a mark', 'Tired'], 'aware': []}},
    'concealed': {{'value': 'A brass key is sewn into the coat', 'aware': ['characters:seraphine']}},
}}}}}}
if {hidden_identity!r}:
    snapshot['characters:mara']['fields']['true_mood'] = {{'value': 'Worried that Mara will be recognized',
                                                          'aware': ['characters:seraphine']}}
if {custom_field!r}:
    snapshot['characters:mara']['fields']['badge'] = {{'value': 'A seal shaped like a heron', 'aware': []}}
definition = fields.digest(fields.effective(cid, sid))
proof = provenance.capture(cid, sid, key)
assert proof is not None
records.save(cid, lifetime, key, snapshot, changed=[], fields_digest=definition, model='user', provenance=proof)
if {unknown_status!r}:
    store.scenes.append_message(cid, sid, 'user', 'A new update was recorded.', speaker='Winifred')
    unknown = walk.ordered_keys(cid, sid)[-1][1]
    records.mark_pending(cid, lifetime, unknown)
    index_path = paths.scene_dir(cid, lifetime) / 'index.json'
    recorded = json.loads(index_path.read_text(encoding='utf-8'))
    recorded['entries'][unknown]['status'] = 'unrecognized'
    index_path.write_text(json.dumps(recorded), encoding='utf-8')
if {variants!r}:
    from grimoire.store import responses
    appearance = 'characters:mara'
    turn = responses.new_round(cid, sid, eligible=[{{'ref': appearance}}], automatic=False, post=0,
                               run_id='synthetic', actor_ref=appearance)
    frozen = {{'version': 1, 'primary_model': 'model-a', 'profiles': {{}},
              'unprofiled': [[{{'role': 'system', 'content': 'Frozen lamp rule.'}},
                              {{'role': 'user', 'content': 'Wait at the quay.'}}], None]}}
    rid = responses.prepare(cid, sid, turn['id'], appearance, 'Mara', frozen)['id']
    responses.save_variant(cid, sid, rid, 'First response part.', 'incomplete', part='before')
    if {frozen_variant!r}:
        responses.save_resume_prompt(cid, sid, rid, frozen)
    active = responses.save_variant(cid, sid, rid, 'Last response part.', 'complete', part='after')
    draft = responses.save_variant(cid, sid, rid, 'Unfinished variant.', 'incomplete', activate=False)
    responses.save_variant(cid, sid, rid, 'A finished alternative.', 'complete', activate=False)
    responses.update_round(cid, sid, turn['id'], status='complete', completed_response=rid)
    assert len(active['posts']) == 2
    active_key = paths.response_key(rid, active['id'])
    active_proof = provenance.capture(cid, sid, active_key)
    assert active_proof is not None and active_proof['predecessor']['key'] == key
    assert active_proof['post_id'] == active['posts'][-1]['post_id']
    snapshot['characters:mara']['fields']['intent']['value'] = 'The active multipart reply put the cargo ashore'
    records.save(cid, lifetime, active_key, snapshot, changed=[], fields_digest=definition,
                 model='user', provenance=active_proof)
    snapshot['characters:mara']['fields']['intent']['value'] = 'A draft hides an extra crate'
    records.save(cid, lifetime, paths.response_key(rid, draft['id']), snapshot, changed=[],
                 fields_digest=definition, model='user')
if {variants and not frozen_variant!r}:
    hidden_at = store.scenes.append_message(cid, sid, 'user', 'A throwaway revision.', speaker='Winifred')
    hidden = walk.ordered_keys(cid, sid)[-1][1]
    snapshot['characters:mara']['fields']['intent']['value'] = 'The hidden post mentions an empty sack'
    records.save(cid, lifetime, hidden, snapshot, changed=[], fields_digest=definition,
                 model='user', provenance=provenance.capture(cid, sid, hidden))
    set_excluded(cid, sid, hidden_at, True)
    store.scenes.append_message(cid, sid, 'user', 'I wait at the railing.', speaker='Winifred')
    failed = walk.ordered_keys(cid, sid)[-1][1]
    records.mark_pending(cid, lifetime, failed)
    records.mark_failed(cid, lifetime, failed, 'The run was set aside.')
excluded = frozenset()
if {expires_on_next_post or permanent_exclusion!r}:
    from grimoire.store import pins
    count = len(store.scenes.read_scene(cid, sid)['messages'])
    pins.set_rule(cid, 'characters:mara', 'exclude', 'campaign')
    if {expires_on_next_post!r}:
        pins.set_rule(cid, 'characters:mara', 'pin', 'scene', sid, ttl_posts=2, posts=count)
        hidden = store.scenes.append_message(cid, sid, 'user', 'An excluded post about an unrelated clock.', speaker='Winifred')
        set_excluded(cid, sid, hidden, True)
        assert not pins.active(cid, sid, count + 1)['excluded']
        assert pins.active(cid, sid, count + 2)['excluded'] == {{'characters:mara'}}
    else:
        assert pins.active(cid, sid, count)['excluded'] == {{'characters:mara'}}
    excluded = pins.active(cid, sid, len(store.scenes.read_scene(cid, sid)['messages']))['excluded']
data = _tracker_read(cid, sid)
print(json.dumps({{role: _tracker_lines(cid, sid, data, role, excluded)
                  for role in ('characters:mara','characters:seraphine')}}))
""")
        if setting == "unqualified custom field":
            scene = (env.v1 / CAMPAIGN / "scenes" / f"{SID}.md").read_text(encoding="utf-8")
            header, body = parse_frontmatter(scene)
            posts, _ = parse_posts(body, ("Winifred",))
            checkpoint = Path(CAMPAIGN) / "scene-history" / header["identity"] / f"{posts[-1].stage_token}.json"
            (env.v1 / checkpoint).rename(tmp_path / "offline-checkpoint.json")
            expected["source_checkpoint"] = checkpoint.as_posix()
        if setting == "same name":
            from card_fixtures import encode, land

            alternative = json.loads(SERAPHINE_CARD)
            alternative["data"]["description"] = "A courier newly arrived at this quay."
            land(env.store, encode(alternative))
        if setting == "waiting replay":
            from test_v1_replay_release import _released_split_response

            waiting = _released_split_response(tagged, env, "waiting")
            expected["waiting_cut"] = waiting["saved"]["mark"]
        if setting != "browser import":
            env.rescan()
            with monkeypatch.context() as patch:
                if setting == "unpublished history":
                    from grimoire.import_v1 import _tracker_history_publish
                    from grimoire.import_v1.tracker_history_records import address, head_path
                    from import_fixtures import ARCHIVE

                    selector = head_path(address(ARCHIVE, str(V1_CHAT.scope), "00000000000000000000000000000001"))
                    native_held = _tracker_history_publish.held
                    patch.setattr(_tracker_history_publish, "held",
                                  lambda store, path, required=(): path == selector or native_held(store, path, required))
                approved = env.plan()
                if setting == "waiting replay":
                    from dataclasses import replace

                    from grimoire.import_v1 import Selection

                    choice, = approved.review()["replay_candidates"]
                    approved = env.plan(replace(Selection.proposed(env.manifest), replay_bindings=(choice,)))
                env.v1.rename(tmp_path / "offline")
                approved.apply()
        root = env.store.root
    secure(root)
    if setting == "browser import":
        chromium = request.getfixturevalue("browser")
        with serve(root) as url:
            page = page_at(chromium, url)
            try:
                page.get_by_label("Grimoire 0.2.1 library folder", exact=True).fill(str(env.v1))
                page.get_by_role("button", name="Scan library", exact=True).click()
                page.get_by_role("checkbox", name="Whole library", exact=True).check()
                page.get_by_role("button", name="Preview import").click()
                page.get_by_role("button", name="Approve and write").click()
                env.v1.rename(tmp_path / "offline")
                page.get_by_role("dialog").get_by_role("button", name=re.compile("^Write ")).click()
                page.get_by_role("heading", name="Import report: fixture, run 1").wait_for()
            finally:
                page.close()
    return root, expected


@pytest.mark.parametrize("tracker_play_library", ("unknown status",), indirect=True)
def test_unknown_newer_status_without_a_file_does_not_disclose_older_values(tracker_play_library):
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Mara nods.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        app = scenario(device, chat)
        args = {"chat": chat, "audience": "director"}
        opened = app.call("tracker_history.list", args)
        original, = [row for row in opened["rows"] if row["status"] == "readable"]
        shown = app.call("tracker_history.detail", {**args, "lifetime": opened["lifetime"], "key": original["key"]})
        assert "The cargo holds blue stones" in json.dumps(shown)
        device("post", chat=chat, text='"Any news?"')
        device("generate", chat=chat, speakers=[str(MARA)])
        request, = prompts(device)
        assert "Tracker state available" not in request and "The cargo holds blue stones" not in request


@pytest.mark.parametrize("blocked", ("history", "settings"))
def test_failed_newer_review_blocks_play_even_after_the_old_selector_is_readable(
        tracker_play_library, tmp_path, monkeypatch, blocked):
    from grimoire.import_v1 import _tracker_history_publish, _tracker_layers_publish
    from grimoire.import_v1.catalog import Catalog
    from grimoire.import_v1.tracker_history_records import head_path
    from grimoire.import_v1.tracker_history_view import list_history
    from grimoire.import_v1.tracker_layer_records import address as layer_address
    from grimoire.import_v1.tracker_play_context import _selected_witness
    from grimoire.core.identity import SourceRef
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, V1_CHAT, say
    from store_helpers import OWNER
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device
    from v1_fixture import CAMPAIGN, write

    root, _ = tracker_play_library
    source = (tmp_path / "offline").rename(tmp_path / "v1")
    with Device(root, [say("Mara nods.")]) as device:
        store = device.api.store
        previous = _selected_witness(store, OWNER, V1_CHAT)
        assert previous is not None
        pin = previous[-1][0]
        if blocked == "settings":
            header = f"{CAMPAIGN}/campaign.md"
            current = (source / header).read_text(encoding="utf-8")
            write(source, header, current.replace("---\n", "---\ntracker: off\n", 1))
            selector = head_path(layer_address(ARCHIVE, "campaign", str(V1_CHAT.scope)))
            publisher, reason = _tracker_layers_publish, "tracker_layer_conflict"
        else:
            selector = head_path(SourceRef.parse(pin))
            publisher, reason = _tracker_history_publish, "tracker_history_conflict"
        canonical = store.read_exact(selector)
        native_held = publisher.held
        catalog = Catalog(store, home=tmp_path / "home", environ={})
        scanned = catalog.refresh(source, ARCHIVE)
        with monkeypatch.context() as patch:
            patch.setattr(publisher, "held",
                          lambda store, path, required=(): path == selector or native_held(store, path, required))
            proposal = catalog.plan(ARCHIVE, scanned["generation"], {"whole_library": True},
                                    handle=device.api.owner_handle, owner=OWNER)
            assert any(row["reason"] == reason for row in proposal.review()["unresolved"])
            proposal.apply()
        assert store.read_exact(selector) == canonical
        assert list_history(store, OWNER, V1_CHAT.scope, V1_CHAT, selected=pin)["status"] == "available"
        if blocked == "history":
            assert _selected_witness(store, OWNER, V1_CHAT) is None
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text='"Any news?"')
        device("generate", chat=chat, speakers=[str(MARA)])
        assert "Tracker state available" not in prompts(device)[0]


@pytest.mark.parametrize(("tracker_play_library", "blocked"), (
    ("custom field", None),
    ("unqualified custom field", None),
    ("unqualified custom field", "fields"),
    ("unpublished history", "history"),
), indirect=("tracker_play_library",))
def test_source_removal_and_identical_readdition_does_not_relabel_old_tracker_values(
        tracker_play_library, tmp_path, monkeypatch, blocked):
    from grimoire.import_v1 import _tracker_history_publish, _tracker_layers_publish
    from grimoire.import_v1.catalog import Catalog
    from grimoire.import_v1.tracker_history_records import address as history_address
    from grimoire.import_v1.tracker_history_records import head_path
    from grimoire.import_v1.tracker_layer_records import address as layer_address
    from grimoire.import_v1.tracker_layer_view import play_settings
    from grimoire.import_v1.tracker_play_context import _selected_witness
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, V1_CHAT, say
    from store_helpers import OWNER
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, expected = tracker_play_library
    source = (tmp_path / "offline").rename(tmp_path / "v1")
    field = source / "worlds" / "saltmarch" / "tracker.json"
    with Device(root, [say("Mara nods.")]) as device:
        store = device.api.store
        catalog = Catalog(store, home=tmp_path / "home", environ={})

        def approve():
            scanned = catalog.refresh(source, ARCHIVE)
            proposal = catalog.plan(ARCHIVE, scanned["generation"], {"whole_library": True},
                                    handle=device.api.owner_handle, owner=OWNER)
            proposal.apply()
            return proposal.review()

        original = _selected_witness(store, OWNER, V1_CHAT)
        fields, _ = play_settings(store, OWNER, ARCHIVE, V1_CHAT)
        old = next(row["identity"] for row in fields if row["key"] == "badge")
        saved = field.rename(tmp_path / "removed-field.json")
        with monkeypatch.context() as patch:
            if blocked == "fields":
                ref = layer_address(ARCHIVE, "world", "world:saltmarch")
                publisher, reason = _tracker_layers_publish, "tracker_layer_conflict"
            elif blocked == "history":
                ref = history_address(ARCHIVE, str(V1_CHAT.scope), "00000000000000000000000000000001")
                publisher, reason = _tracker_history_publish, "tracker_history_conflict"
            if blocked is not None:
                path = head_path(ref)
                original_held = publisher.held
                patch.setattr(publisher, "held", lambda store, key, required=(): key == path or original_held(store, key, required))
            removal = approve()
            if blocked is not None:
                assert any(item["reason"] == reason for item in removal["unresolved"])
        saved.rename(field)
        checkpoint = expected.get("source_checkpoint")
        if checkpoint is not None:
            assert original is None
            (tmp_path / "offline-checkpoint.json").rename(source / checkpoint)
        elif blocked != "history":
            assert original is not None
        approve()
        restored = _selected_witness(store, OWNER, V1_CHAT)
        assert restored is not None
        if original is None:
            assert all(row["key"] != "badge" for row in restored[1]["fields"])
        else:
            assert restored[1]["field_witness"] == original[-1][1]
            assert next(row["identity"] for row in restored[1]["fields"] if row["key"] == "badge") == old
        fields, _ = play_settings(store, OWNER, ARCHIVE, V1_CHAT)
        assert next(row["identity"] for row in fields if row["key"] == "badge") != old
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        app = scenario(device, chat)
        args = {"chat": chat, "audience": "director"}
        opened = app.call("tracker_history.list", args)
        snapshot, = [row for row in opened["rows"] if row["status"] == "readable"]
        detail = app.call("tracker_history.detail", {**args, "lifetime": opened["lifetime"], "key": snapshot["key"]})
        assert "A seal shaped like a heron" in json.dumps(detail)
        device("post", chat=chat, text='"Any news?"')
        device("generate", chat=chat, speakers=[str(MARA)])
        request, = prompts(device)
        assert "The cargo holds blue stones" in request and "A seal shaped like a heron" not in request


@pytest.mark.parametrize("tracker_play_library", ("variants",), indirect=True)
def test_actor_uses_the_last_part_of_the_selected_variant_after_hidden_and_failed_updates(tracker_play_library):
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, expected = tracker_play_library
    active = "The active multipart reply put the cargo ashore"
    assert active in [row["text"] for row in expected["characters:mara"][0]["values"]]
    with Device(root, [say("Mara watches the water.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        app = scenario(device, chat)
        device("post", chat=chat, text='"Which crate should we move next?"')
        device("generate", chat=chat, speakers=[str(MARA)])
        request, = prompts(device)
        assert active in request and "Tracker state available" in request
        assert "A draft hides an extra crate" not in request
        assert "The hidden post mentions an empty sack" not in request
        assert "The cargo holds blue stones" not in request
        assert active not in json.dumps(app.call("history.page", {"chat": chat}))


@pytest.mark.parametrize("tracker_play_library", ("variants",), indirect=True)
def test_changed_selection_at_connect_cannot_send_the_old_tracker_variant(tracker_play_library, monkeypatch):
    from grimoire.import_v1.tracker_history_view import find_history
    from grimoire.import_v1.tracker_play_context import context
    from grimoire.scene_responses.library import load_choices
    from grimoire.scene_responses.selection import put_state, read_state
    from scene_fixtures import MARA, V1_CHAT, say
    from store_helpers import OWNER
    from test_v1_play_state_wire import scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Mara studies the water.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text='"What comes next?"')
        store = device.api.store
        runner = device.api.runner
        assert context(store, OWNER, runner.read_scene(V1_CHAT), MARA) is not None
        transport = device.table.harness.transport
        connect = transport.connect

        def select_competing_variant(*args):
            opened = connect(*args)
            history, current = find_history(store, V1_CHAT)
            groups, _ = load_choices(store, history, current, OWNER)
            (response, group), = groups.items()
            choice, = [row["id"] for row in group["variants"]
                       if row["status"] == "complete" and row["id"] != group["active"]]
            state = read_state(store, history, current.record)
            state["choices"][response] = choice
            put_state(store, history, current, state, device.api.owner_handle)
            return opened

        monkeypatch.setattr(transport, "connect", select_competing_variant)
        device("generate", chat=chat, speakers=[str(MARA)])
        assert len(transport.connects) == 1 and not transport.sends
        call, = runner.scenes.turns(V1_CHAT).last.record.takes[-1].calls
        assert call.attempts[-1].outcome == "not_sent"
        assert context(store, OWNER, runner.read_scene(V1_CHAT), MARA) is None


@pytest.mark.parametrize("tracker_play_library", ("frozen variant",), indirect=True)
def test_frozen_replay_keeps_the_recorded_prompt_even_when_live_tracker_proof_exists(tracker_play_library):
    from grimoire.import_v1.tracker_history_view import find_history
    from grimoire.import_v1.tracker_play_context import context
    from grimoire.scene_responses.library import load_choices
    from scene_fixtures import MARA, V1_CHAT, say
    from store_helpers import OWNER
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("A lamp glows.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        store = device.api.store
        current = device.api.runner.read_scene(V1_CHAT)
        assert context(store, OWNER, current, MARA) is not None
        history, saved = find_history(store, V1_CHAT)
        groups, _ = load_choices(store, history, saved, OWNER)
        group, = groups
        chosen = device("responses.compare", chat=chat, group=group)
        replay = device("responses.reroll", chat=chat, group=group, variant=chosen["active"],
                        expected=chosen["expected"], request_id="ordinary-frozen-replay")
        assert replay["status"] == "complete"
        request, = prompts(device)
        assert "Frozen lamp rule." in request and "Tracker state available" not in request
        assert "The active multipart reply put the cargo ashore" not in request


def test_prior_tracker_reader_keeps_director_history_and_never_briefs_actor_from_play_witness(
        tracker_play_library, tmp_path, previous_tracker):
    from types import SimpleNamespace

    from test_v1_portrayal_previous_client import run_previous

    root, _ = tracker_play_library
    assert run_previous(previous_tracker, SimpleNamespace(home=tmp_path), """
import json, sys
from pathlib import Path
from grimoire.app.appapi import AppApi
from scene_fixtures import MARA, V1_CHAT, say
from test_v1_play_state_wire import prompts, scenario
from textapi_fixtures import Device
with Device(Path(sys.argv[1]), [say("Mara studies the tide.")]) as device:
    chat = str(V1_CHAT)
    app = AppApi(device.api)
    args = {"chat": chat, "audience": "director"}
    history = app.call("tracker_history.list", args)
    rows = [row for row in history["rows"] if row["status"] == "readable"]
    assert len(rows) == 1
    detail = app.call("tracker_history.detail", {**args, "lifetime": history["lifetime"], "key": rows[0]["key"]})
    assert "The cargo holds blue stones" in json.dumps(detail)
    device("continue", chat=chat)
    scenario(device, chat)
    device("post", chat=chat, text='"Where is the cargo?"')
    device("generate", chat=chat, speakers=[str(MARA)])
    request, = prompts(device)
    print(json.dumps("The cargo holds blue stones" not in request and "Tracker state available" not in request))
""", root) is True


@pytest.mark.parametrize("previous_tracker", (PREVIOUS_TRACKER_WRITER,), indirect=True, ids=("field-writer",))
def test_prior_tracker_writer_cannot_reuse_upgraded_field_identity(tmp_path, previous_tracker):
    from grimoire.app.appapi import AppApi
    from import_fixtures import ARCHIVE
    from scene_fixtures import secure
    from test_v1_portrayal_previous_client import run_previous
    from test_v1_tracker_layers import field
    from textapi_fixtures import Device
    from v1_fixture import write

    env = Env(tmp_path)
    badge = field("badge", "Badge")
    with closing(env.store):
        write(env.v1, "worlds/saltmarch/tracker.json", json.dumps({"fields": [badge]}))
        env.rescan()
        env.plan().apply()
        root = env.store.root
    secure(root)
    args = {"archive_id": ARCHIVE, "level": "world", "target": "world:saltmarch"}
    driver = """
import json, sys
from pathlib import Path
from grimoire.app.appapi import AppApi
from grimoire.textapi import ApiRefused
from textapi_fixtures import Device
with Device(Path(sys.argv[1]), runtime=False) as device:
    app = AppApi(device.api)
    args = json.loads(sys.argv[2])
    try:
        view = app.call("tracker.fields", args)
        result = app.call("tracker.layer_plan", {**args, "expected": view["expected"], "layer": {"fields": []}})
    except ApiRefused:
        print(json.dumps(False))
    else:
        print(json.dumps(bool(result["proposal"])))
"""
    assert run_previous(previous_tracker, env, driver, root, json.dumps(args)) is True
    with Device(root, runtime=False) as device:
        app = AppApi(device.api)
        view = app.call("tracker.fields", args)
        proposal = app.call("tracker.layer_plan", {
            **args, "expected": view["expected"], "layer": {"fields": [{**badge, "label": "Updated badge"}]},
        })["proposal"]
        app.call("imports.proposal_apply", {"proposal": proposal["proposal"], "digest": proposal["digest"]})
        effective = app.call("tracker.fields", args)["effective"]
        assert next(row["label"] for row in effective if row["key"] == "badge") == "Updated badge"
    assert run_previous(previous_tracker, env, driver, root, json.dumps(args)) is False


@pytest.mark.parametrize("closed_door", (False, True))
def test_ordinary_actor_generation_uses_only_its_tagged_tracker_projection(tracker_play_library, closed_door):
    from grimoire.play.stages import StageBook
    from grimoire.staging import Area, Placement, Stage, Way
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, expected = tracker_play_library
    own = [row["text"] for row in expected["characters:mara"][0]["values"]]
    shared = [row["text"] for row in expected["characters:seraphine"][0]["values"]]
    assert shared == ["Leaning on the rail", "A brass key is sewn into the coat"]
    with Device(root, [say("Mara turns."), say("Seraphine listens."), say("The quay is still.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        if closed_door:
            runner = device.api.runner
            cast = runner.read_scene(V1_CHAT).cast
            runner.stages = StageBook()
            runner.stages.put(V1_CHAT, Stage(
                V1_CHAT.campaign_id, V1_CHAT.chat_id, 0, (Area("quay"), Area("store")),
                (Way("store-door", ("quay", "store"), "closed"),), cast,
                tuple(Placement(actor, area="store" if actor == MARA else "quay") for actor in cast),
            ))
        device("post", chat=chat, text="What comes next?")
        device("generate", chat=chat, director=True, speakers=[str(MARA), str(SERAPHINE)])
        mara, sera, director = prompts(device)
        assert all(value in mara for value in own)
        visible, named = shared
        assert (visible in sera) == (not closed_door)
        assert named in sera
        assert all(value not in sera for value in set(own) - set(shared))
        assert "Tracker state available" not in director


@pytest.mark.parametrize("tracker_play_library", ("hidden identity",), indirect=True)
def test_named_tracker_audience_receives_anonymous_values_and_never_receives_a_hidden_identity(tracker_play_library):
    from grimoire.voice import SecretFact
    from scene_fixtures import SERAPHINE, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Seraphine listens.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device.api.runner.secrets = (SecretFact("protected-identity", ("Mara",)),)
        device("post", chat=chat, text='"What happens on the quay?"')
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        request, = prompts(device)
        assert "Someone / Concealed: A brass key is sewn into the coat" in request
        assert "Mara" not in request and "Worried that" not in request


@pytest.mark.parametrize("change", ("identity", "control"))
def test_tracker_cast_authority_changes_at_connect_stop_stale_actor_requests(tracker_play_library, change, monkeypatch):
    from grimoire.ledgers import ControlChange
    from grimoire.voice import SecretFact
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_v1_play_state_wire import scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Seraphine listens.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        runner = device.api.runner
        device("post", chat=chat, text='"What happens on the quay?"')
        transport = device.table.harness.transport
        connect = transport.connect

        def alter_authority(*args):
            opened = connect(*args)
            if change == "identity":
                runner.secrets = (SecretFact("protected-identity", ("Mara",)),)
            else:
                scope = V1_CHAT.campaign_id
                runner.sovereignty.record(scope, ControlChange(scope, MARA.instance_id, "human:late-arrival"),
                                          device.api.owner_handle)
            return opened

        monkeypatch.setattr(transport, "connect", alter_authority)
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        call, = runner.scenes.turns(V1_CHAT).last.record.takes[-1].calls
        assert len(transport.connects) == 1 and not transport.sends
        assert call.reason == "tracker_changed" and call.attempts[-1].outcome == "not_sent"



def test_actor_leaving_stage_at_connection_prevents_private_tracker_send(tracker_play_library, monkeypatch):
    from dataclasses import replace

    from grimoire.play.stages import StageBook
    from grimoire.staging import Absence, Area, Placement, Stage, Way
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Mara listens.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        runner = device.api.runner
        cast = runner.read_scene(V1_CHAT).cast
        stage = Stage(
            V1_CHAT.campaign_id, V1_CHAT.chat_id, 0, (Area("quay"), Area("store")),
            (Way("store-door", ("quay", "store"), "closed"),), cast,
            tuple(Placement(actor, area="store" if actor == MARA else "quay") for actor in cast),
        )
        runner.stages = StageBook()
        runner.stages.put(V1_CHAT, stage)
        assert not runner.secrets and MARA in runner.read_scene(V1_CHAT).on_stage
        device("post", chat=chat, text="What's happening by the quay?")
        transport = device.table.harness.transport
        connect = transport.connect

        def depart(*args):
            opened = connect(*args)
            placements = tuple(place for place in stage.placements if place.who != MARA)
            runner.stages.put(V1_CHAT, replace(stage, as_of=1, placements=placements, absences=(Absence(MARA, since=1),)))
            return opened

        monkeypatch.setattr(transport, "connect", depart)
        device("generate", chat=chat, speakers=[str(MARA)])
        scene = runner.read_scene(V1_CHAT)
        assert scene.cast == cast and MARA not in scene.on_stage
        call, = runner.scenes.turns(V1_CHAT).last.record.takes[-1].calls
        assert len(transport.connects) == 1 and not transport.sends
        assert call.reason == "tracker_changed" and call.attempts[-1].outcome == "not_sent"


@pytest.mark.parametrize("departure", ("before-preparation", "at-connect"))
def test_departed_tracker_subject_cannot_reach_its_named_listener(tracker_play_library, monkeypatch, departure):
    from dataclasses import replace

    from grimoire.app.appapi import AppApi
    from grimoire.play.stages import StageBook
    from grimoire.staging import Absence, Area, Placement, Stage, Way
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Seraphine listens."), say("Seraphine looks back.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        runner = device.api.runner
        cast = runner.read_scene(V1_CHAT).cast
        stage = Stage(
            V1_CHAT.campaign_id, V1_CHAT.chat_id, 0, (Area("quay"), Area("store")),
            (Way("store-door", ("quay", "store"), "closed"),), cast,
            tuple(Placement(actor, area="store" if actor == MARA else "quay") for actor in cast),
        )
        runner.stages = StageBook()
        runner.stages.put(V1_CHAT, stage)
        app = AppApi(device.api)
        original, = [row for row in app.call("tracker_history.list", {"chat": chat, "audience": "director"})["originals"]
                     if "/p-" in row["path"]]

        def support():
            row, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": original["path"]})["rows"]
            return next(use["status"] for use in row["uses"] if use["operation"] == "use_tracker_history_in_play")

        assert support() == "supported"
        device("post", chat=chat, text="What's happening by the quay?")
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        private = "A brass key is sewn into the coat"
        initial, = prompts(device)
        assert private in initial and "Leaning on the rail" not in initial

        def depart():
            remains = tuple(placement for placement in stage.placements if placement.who != MARA)
            runner.stages.put(V1_CHAT, replace(stage, as_of=1, placements=remains, absences=(Absence(MARA, since=1),)))

        transport = device.table.harness.transport
        connect = transport.connect

        def connect_after_departure(*args, **kwargs):
            link = connect(*args, **kwargs)
            depart()
            return link

        if departure == "before-preparation":
            depart()
        else:
            monkeypatch.setattr(transport, "connect", connect_after_departure)
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        scene = runner.read_scene(V1_CHAT)
        assert MARA in scene.cast and MARA not in scene.on_stage
        assert support() == "pending"
        if departure == "before-preparation":
            assert len(prompts(device)) == 2 and private not in prompts(device)[1]
        else:
            assert len(transport.connects) == 2 and prompts(device) == [initial]
            call, = scene.records[-1].takes[-1].calls
            assert call.reason == "tracker_changed" and call.attempts[-1].outcome == "not_sent"


@pytest.mark.parametrize("tracker_play_library", ("same name",), indirect=True)
def test_reattached_same_named_character_does_not_acquire_the_original_tracker_audience(tracker_play_library):
    from grimoire.core.identity import SourceRef
    from scene_fixtures import SERAPHINE, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Seraphine watches the quay."), say("The courier holds out a sealed letter.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        app = scenario(device, chat)
        card = SourceRef("card:seraphine", "character", "seraphine")
        app.call("play.add_card", {"chat": chat, "ref": str(card), "role": "character"})
        scene = device.api.runner.read_scene(V1_CHAT)
        other, = [actor for actor in scene.npcs if actor != SERAPHINE and scene.names.get(actor) == "Seraphine"]
        assert scene.portrayals[SERAPHINE].source != scene.portrayals[other].source
        device("post", chat=chat, text='"Who has a key?"')
        device("generate", chat=chat, speakers=[str(SERAPHINE), str(other)])
        seen, bystander = prompts(device)
        assert "A brass key is sewn into the coat" in seen
        assert "A brass key is sewn into the coat" not in bystander and "Tracker state available" not in bystander


def test_reused_scene_filename_cannot_carry_tracker_values_into_a_new_lifetime(tracker_play_library, tagged, tmp_path):
    from types import SimpleNamespace

    from grimoire.app.appapi import AppApi
    from grimoire.core.identity import ChatRef
    from grimoire.import_v1.catalog import Catalog
    from grimoire.import_v1.tracker_play_context import _selected_witness
    from grimoire.recovered_history import chat_id_of
    from grimoire.textapi import ApiRefused
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, V1_CHAT, say
    from store_helpers import OWNER
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device
    from v1_fixture import CAMPAIGN, SCENE, SID, write

    root, _ = tracker_play_library
    source = (tmp_path / "offline").rename(tmp_path / "v1")
    home = tmp_path / "home"
    original_lifetime = "00000000000000000000000000000001"
    replacement_lifetime = "00000000000000000000000000000007"
    env = SimpleNamespace(v1=source, home=home)
    renamed = run_tagged(tagged, env, f"""
import json, sys
from grimoire.store.scenes.lifecycle import rename_scene
print(json.dumps(rename_scene(sys.argv[2], {SID!r}, 'The old quay scene')))
""")
    assert renamed != SID
    write(source, f"{CAMPAIGN}/scenes/{SID}.md", SCENE.replace(original_lifetime, replacement_lifetime))
    new_identity = run_tagged(tagged, env, f"""
import json, sys
from grimoire import store
cid, sid = sys.argv[2], {SID!r}
store.appearances.appear(cid, sid, 'pcs', 'winifred', 'default', 'player', narrate=False)
store.appearances.appear(cid, sid, 'characters', 'mara', 'default', 'npc', narrate=False)
print(json.dumps(store.scenes.scene_identity(cid, sid)))
""")
    assert new_identity == replacement_lifetime
    replacement = ChatRef(V1_CHAT.campaign_id, chat_id_of(f"v1:{ARCHIVE}:{CAMPAIGN}/campaign.md", new_identity))
    with Device(root, [say("Mara studies the new quay.")]) as device:
        store = device.api.store
        earlier = _selected_witness(store, OWNER, V1_CHAT)
        assert earlier is not None
        catalog = Catalog(store, home=home, environ={})

        def approve():
            scanned = catalog.refresh(source, ARCHIVE)
            review = catalog.plan(ARCHIVE, scanned["generation"], {"whole_library": True},
                                  handle=device.api.owner_handle, owner=OWNER)
            return review.apply().review

        first = approve()
        moved, = [row["chat"] for row in first["mapping"]["scenes"] if row["legacy_id"].endswith(f"/{renamed}.md")]
        original = {"chat": moved, "edition": earlier[-1][0], "audience": "director"}
        assert AppApi(device.api).call("tracker_history.list", original)["status"] == "available"
        chat = str(replacement)
        with pytest.raises(ApiRefused, match="cannot be opened"):
            device("continue", chat=chat)
        assert not prompts(device)

        # Give the new lifetime its own source pathname and approve its independent history.
        run_tagged(tagged, env, f"""
import json, sys
from grimoire.store.scenes.lifecycle import rename_scene
print(json.dumps(rename_scene(sys.argv[2], {SID!r}, 'A new quay scene')))
""")
        second = approve()
        assert any(row["chat"] == chat for row in second["mapping"]["scenes"])
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text='"What do you see?"')
        device("generate", chat=chat, speakers=[str(MARA)])
        request, = prompts(device)
        assert "Tracker state available" not in request and "The cargo holds blue stones" not in request



def test_offscreen_actor_request_excludes_imported_private_tracker(tracker_play_library):
    from grimoire.app.appapi import AppApi
    from grimoire.core import DIRECTOR
    from grimoire.play.stages import StageBook
    from grimoire.staging import Absence, Area, Placement, Stage
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, expected = tracker_play_library
    private, *_ = [row["text"] for row in expected["characters:mara"][0]["values"]]
    with Device(root, [say("Mara checks the quay.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        runner = device.api.runner
        scene = runner.read_scene(V1_CHAT)
        npc = tuple(actor for actor in scene.cast if scene.controller(actor) == DIRECTOR)
        assert MARA in npc and len(npc) < len(scene.cast)
        runner.stages = StageBook()
        runner.stages.put(V1_CHAT, Stage(
            V1_CHAT.campaign_id, V1_CHAT.chat_id, 0, (Area("quay"),), actors=scene.cast,
            placements=tuple(Placement(actor, area="quay") for actor in npc),
            absences=tuple(Absence(actor) for actor in scene.cast if actor not in npc),
        ))
        app = AppApi(device.api)
        app.call("scene.generate_offscreen", {"chat": chat, "speaker": str(MARA)})
        request, = prompts(device)
        assert "Tracker state available" not in request and private not in request



def test_tracker_receipt_requires_a_drawable_value_from_the_selected_snapshot(tracker_play_library):
    from grimoire.app.appapi import AppApi
    from grimoire.ledgers.codec import ControlChange
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, WINIFRED, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Mara checks the quay."), say("Seraphine watches."), say("Mara sighs."),
                       say("Seraphine waits.")]) as device:
        chat = str(V1_CHAT)
        app = AppApi(device.api)
        history = app.call("tracker_history.list", {"chat": chat, "audience": "director"})
        original, = [row for row in history["originals"] if "/p-" in row["path"]]
        args = {"archive_id": ARCHIVE, "level": "scene", "target": chat, "audience": "director"}

        def coverage():
            row, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": original["path"]})["rows"]
            return {item["operation"]: item["status"] for item in row["uses"]}

        def switch_off(fields):
            shown = app.call("tracker.fields", args)
            saved = app.call("tracker.layer_plan", {**args, "expected": shown["expected"], "layer": {"off": fields}})
            plan = saved["proposal"]
            app.call("imports.proposal_apply", {"proposal": plan["proposal"], "digest": plan["digest"]})

        campaign = V1_CHAT.campaign_id
        runner = device.api.runner
        runner.sovereignty.record(campaign, ControlChange(campaign, WINIFRED.instance_id, device.api.player),
                                  device.api.owner_handle)
        original_controls = runner.read_scene(V1_CHAT).controls
        assert len(original_controls) == 1
        assert coverage()["use_tracker_history_in_play"] == "supported"
        assert device.api.runner.read_scene(V1_CHAT).controls == original_controls
        switch_off(["intent", "pose", "condition", "concealed"])
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text='"Is the dock quiet?"')
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        assert [("Tracker state available" in body) for body in prompts(device)] == [False, False]
        uses = coverage()
        assert uses["use_tracker_history_in_play"] == "pending"
        assert uses["read_tracker_history_original"] == uses["read_tracker_history"] == "verified"

        switch_off(["pose", "condition", "concealed"])
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        assert [("Tracker state available" in body) for body in prompts(device)[-2:]] == [True, False]
        assert coverage()["use_tracker_history_in_play"] == "supported"


def test_tracker_context_does_not_enter_optional_stages_or_context_inspection(tracker_play_library):
    from grimoire.core.inference import InferencePolicy, InferenceStage
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_play_decisions import tactics
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    private = "The cargo holds blue stones"
    visible = "Leaning on the rail"
    with Device(root, [say("2"), say("The lamplighter speaks softly."), say("Mara nods."), say("Seraphine listens.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        app = scenario(device, chat)
        runner = device.api.runner
        runner.policy = InferencePolicy({"decision": 1, "planning": 1}, max_attempts_per_call=1)
        runner.set_agendas([tactics(MARA)])
        context = app.call("providers.context", {"chat": chat, "actor": str(MARA)})
        table = app.call("history.page", {"chat": chat})
        for view in (context, table):
            assert not any(value in json.dumps(view) for value in (private, visible))
        assert not prompts(device)
        device("post", chat=chat, text='"What comes next?"')
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        decision, plan, mara, sera = prompts(device)
        take = runner.scenes.turns(V1_CHAT).last.record.takes[-1]
        assert [call.stage for call in take.calls] == [
            InferenceStage.DECISION, InferenceStage.PLANNING, InferenceStage.NPC_GENERATION,
            InferenceStage.NPC_GENERATION,
        ]
        assert all(private not in wire and visible not in wire for wire in (decision, plan))
        assert private in mara and visible in mara
        assert private not in sera and visible in sera


def _set_tracker(app, setting):
    from import_fixtures import ARCHIVE
    from scene_fixtures import V1_CHAT

    selected = {"archive_id": ARCHIVE, "level": "campaign", "target": str(V1_CHAT.scope), "audience": "director"}
    before = app.call("tracker.fields", selected)
    proposal = app.call("tracker.setting_plan", {**selected, "expected": before["expected"], "setting": setting})["proposal"]
    app.call("imports.proposal_apply", {"proposal": proposal["proposal"], "digest": proposal["digest"]})


@pytest.mark.parametrize("shared", (False, True))
def test_tracker_reply_cannot_echo_a_list_item_heard_only_in_a_whisper(tracker_play_library, shared):
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    phrase = "The glove conceals a mark"
    with Device(root, [say(phrase + "."), say("Seraphine listens.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        speech = f'"{phrase}."' if shared else f'I whisper to Mara, "{phrase}."'
        device("post", chat=chat, text=speech)
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        sent = prompts(device)
        take = device.api.runner.scenes.turns(V1_CHAT).last.record.takes[-1]
        assert phrase in sent[0] and "Tracker state available" in sent[0]
        if shared:
            assert len(sent) == 2 and phrase in sent[1]
            assert take.lines[0].text == phrase + "."
        else:
            assert len(sent) == 1 and not take.lines
            assert take.calls[0].reason == "unlearned_secret"


@pytest.mark.parametrize("shared", (False, True))
def test_present_tracker_values_cannot_echo_a_v2_secret_known_only_to_the_speaker(tracker_play_library, shared):
    from grimoire.voice import SecretFact
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    phrase = "Leaning on the rail"
    with Device(root, [say(phrase + "."), say("Seraphine listens.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device.api.runner.secrets = (SecretFact("protected-position", (phrase,)),)
        speech = f'"{phrase}."' if shared else f'I whisper to Mara, "{phrase}."'
        device("post", chat=chat, text=speech)
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        sent = prompts(device)
        assert f"Pose: {phrase}" in sent[0]
        take = device.api.runner.scenes.turns(V1_CHAT).last.record.takes[-1]
        if shared:
            assert len(sent) == 2 and phrase in sent[1]
            assert take.lines[0].text == phrase + "."
        else:
            assert len(sent) == 1 and not take.lines
            assert take.calls[0].reason == "unlearned_secret"


@pytest.mark.parametrize("case", ("new-controller", "unchanged-controller", "public-post", "whisper", "safe-reply"))
def test_unstaged_present_tracker_reply_requires_independent_shared_prose(tracker_play_library, case):
    from grimoire.ledgers import ControlChange
    from grimoire.play.runner import _heard, _tracker_public_prose
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    phrase = "Leaning on the rail"
    reply = "Mara studies the wake." if case == "safe-reply" else phrase + "."
    principal = "human:new-listener"
    with Device(root, [say(reply), say("Seraphine awaits an answer.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        runner = device.api.runner
        speakers = [str(MARA)]
        if case == "unchanged-controller":
            speakers.append(str(SERAPHINE))
        else:
            campaign = V1_CHAT.campaign_id
            runner.sovereignty.record(campaign, ControlChange(campaign, SERAPHINE.instance_id, principal),
                                      device.api.owner_handle)
        speech = {"public-post": f'"{phrase}."', "whisper": f'I whisper to Mara, "{phrase}."'}
        device("post", chat=chat, text=speech.get(case, '"What do you see from here?"'))
        before = runner.read_scene(V1_CHAT)
        assert before.stage is None and not runner.secrets
        assert {MARA, SERAPHINE} <= set(before.on_stage)
        assert any(phrase in text for text in _tracker_public_prose(before)) is (case == "public-post")
        if case != "unchanged-controller":
            assert before.controller(SERAPHINE) == principal

        device("generate", chat=chat, speakers=speakers)
        sent = prompts(device)
        assert "Tracker state available" in sent[0] and f"Pose: {phrase}" in sent[0]
        after = runner.read_scene(V1_CHAT)
        take = after.records[-1].takes[-1]
        if case in ("public-post", "safe-reply"):
            line, = take.lines
            assert line.text == reply and _heard(after, take, line, principal)
        else:
            assert not take.lines and take.calls[0].reason == "unlearned_secret"
            assert len(sent) == 1


@pytest.mark.parametrize("seated_early", (False, True), ids=("new-listener", "prior-listener"))
def test_tracker_echo_needs_visible_prose_for_every_current_player(tracker_play_library, seated_early):
    from grimoire.app.appapi import AppApi
    from grimoire.ledgers import ControlChange
    from grimoire.play.runner import _heard
    from grimoire.play.stages import StageBook
    from grimoire.staging import Area, Placement, Stage
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device, keep

    root, _ = tracker_play_library
    phrase = "The glove conceals a mark."
    principal = "human:late-arrival"
    with Device(root, [say(phrase), say(phrase)]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        app = AppApi(device.api)
        runner = device.api.runner
        cast = runner.read_scene(V1_CHAT).cast
        campaign = V1_CHAT.campaign_id
        runner.stages = StageBook()
        runner.stages.put(V1_CHAT, Stage(campaign, V1_CHAT.chat_id, 0, (Area("quay"),), (), cast,
                                       tuple(Placement(actor, area="quay") for actor in cast)))

        def seat():
            runner.sovereignty.record(campaign, ControlChange(campaign, SERAPHINE.instance_id, principal),
                                      device.api.owner_handle)

        if seated_early:
            seat()
        _set_tracker(app, "off")
        device("post", chat=chat, text='"What did you see?"')
        device("generate", chat=chat, speakers=[str(MARA)])
        keep(device, chat)
        old = runner.read_scene(V1_CHAT).records[-1].kept
        line, = old.lines
        assert frozenset(line.audience) == frozenset(cast)
        if not seated_early:
            seat()
        assert _heard(runner.read_scene(V1_CHAT), old, line, principal) is seated_early

        _set_tracker(app, "on")
        device("post", chat=chat, text='"What can you share about the watch?"')
        device("generate", chat=chat, speakers=[str(MARA)])
        first, second = prompts(device)
        assert "Tracker state available" not in first and "Tracker state available" in second
        take = runner.read_scene(V1_CHAT).records[-1].takes[-1]
        if seated_early:
            line, = take.lines
            assert line.text == phrase and _heard(runner.read_scene(V1_CHAT), take, line, principal)
        else:
            assert not take.lines and take.calls[0].reason == "unlearned_secret"


@pytest.mark.parametrize("tracker_play_library", ("public history",), indirect=True)
def test_tracker_reply_can_repeat_independently_witnessed_imported_story(tracker_play_library):
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    phrase = "The glove conceals a mark."
    with Device(root, [say(phrase)]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        device("post", chat=chat, text='"What comes next?"')
        device("generate", chat=chat, speakers=[str(MARA)])
        request, = prompts(device)
        assert phrase in request and "Tracker state available" in request
        take = device.api.runner.scenes.turns(V1_CHAT).last.record.takes[-1]
        assert take.lines[0].text == phrase


@pytest.mark.parametrize("retry", (False, True))
def test_tracker_setting_changed_during_connect_stops_the_old_request(tracker_play_library, retry, monkeypatch):
    from dataclasses import replace

    from grimoire.testing.providers import ConnectFail
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    steps = [say("The quay is still.")]
    if retry:
        steps.insert(0, ConnectFail("timeout"))
    with Device(root, steps) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        app = scenario(device, chat)
        device("post", chat=chat, text="What comes next?")
        transport = device.table.harness.transport
        connect = transport.connect
        if retry:
            runner = device.api.runner
            runner.policy = replace(runner.policy, max_attempts_per_call=2)
            route, = runner.runtime._routes
            runner.runtime._routes = (route, replace(route, model="fallback"))

        def disable(*args):
            opened = connect(*args)
            _set_tracker(app, "off")
            return opened

        monkeypatch.setattr(transport, "connect", disable)
        device("generate", chat=chat, speakers=[str(MARA)])
        call, = device.api.runner.scenes.turns(V1_CHAT).last.record.takes[-1].calls
        assert not transport.sends
        assert len(transport.connects) == (2 if retry else 1)
        assert call.reason == "tracker_changed" and call.attempts[-1].outcome == "not_sent"
        assert call.attempts[-1].usage.input_tokens == call.attempts[-1].usage.output_tokens == 0


@pytest.mark.parametrize("tracker_play_library", ("browser import",), indirect=True)
def test_cold_pair_uses_typed_tracker_proof_with_the_exact_snapshot_chunk_missing(tracker_play_library, tmp_path):
    from grimoire.app.appapi import AppApi
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.tracker_history_records import record_path
    from grimoire.import_v1.tracker_play_context import _selected_witness
    from grimoire.scene_material import file_descriptors
    from grimoire.store.layout import address_parts
    from grimoire.textapi import ApiRefused
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, V1_CHAT, say
    from store_helpers import OWNER
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving

    root, _ = tracker_play_library
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    chat = str(V1_CHAT)
    with Device(root, runtime=False) as sender, serving(sender) as incoming:
        with Device(phone, [say("Mara studies the tide."), say("Mara shifts her footing.")],
                    peers={DESKTOP: incoming.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            api = AppApi(receiver.api)
            history = {"chat": chat, "audience": "director"}
            listed = api.call("tracker_history.list", history)
            raw, = [value for value in listed["originals"] if "/p-" in value["path"]]

            def coverage(path):
                results = api.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})
                return {use["operation"]: use["status"] for use in results["rows"][0]["uses"]}

            assert coverage(raw["path"]) == {
                "read_tracker_history": "verified", "read_tracker_history_original": "verified",
                "use_tracker_history_in_play": "supported", "run_tracker_updates": "pending",
            }
            index, = [value for value in listed["originals"] if value["path"].endswith("/index.json")]
            assert coverage(index["path"])["use_tracker_history_in_play"] == "supported"
            pin = SourceRef.parse(raw["ref"])
            source = receiver.api.store.check_definition(pin)
            chunk, = file_descriptors(pin, source.envelope)
            phone.joinpath(*address_parts(SourceRef.parse(chunk["ref"]))).rename(tmp_path / "offline-snapshot-chunk.json")
            with pytest.raises(ApiRefused):
                api.call("tracker_history.original", {**history, "lifetime": listed["lifetime"],
                                                       "path": raw["path"], "sha256": raw["sha256"]})
            assert coverage(raw["path"]) == {
                "read_tracker_history": "verified", "read_tracker_history_original": "unavailable",
                "use_tracker_history_in_play": "supported", "run_tracker_updates": "pending",
            }
            receiver("continue", chat=chat)
            scenario(receiver, chat)
            receiver("post", chat=chat, text='"What comes next?"')
            receiver("generate", chat=chat, speakers=[str(MARA)])
            prompt, = prompts(receiver)
            assert "The cargo holds blue stones" in prompt
            selected = _selected_witness(receiver.api.store, OWNER, V1_CHAT)
            assert selected is not None
            witness = record_path(SourceRef.parse(selected[-1][1]))
            phone.joinpath(*witness.split("/")).rename(tmp_path / "offline-typed-proof.json")
            receiver("generate", chat=chat, speakers=[str(MARA)])
            without_proof = prompts(receiver)[-1]
            assert "Tracker state available" not in without_proof and without_proof != prompt
            assert coverage(raw["path"])["read_tracker_history"] == "verified"
            assert coverage(raw["path"])["use_tracker_history_in_play"] == "pending"


def test_paired_tracker_witness_hold_during_connect_keeps_original_and_refuses_old_send(
        tracker_play_library, tmp_path, monkeypatch):
    from grimoire.import_v1.tracker_history_records import record_path
    from grimoire.import_v1.tracker_play_context import _selected_witness
    from grimoire.core.identity import SourceRef
    from grimoire.peersync import transfer
    from grimoire.sync.turns import open_conflicts
    from scene_fixtures import MARA, V1_CHAT, say
    from store_helpers import OWNER
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import DESKTOP, PHONE, Device, pair_devices, phone_library, serving

    root, _ = tracker_play_library
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    chat = str(V1_CHAT)
    with Device(root, runtime=False) as sender, serving(sender) as incoming:
        with Device(phone, [say("Mara studies the tide."), say("Mara studies the tide.")],
                    peers={DESKTOP: incoming.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            store = receiver.api.store
            selected = _selected_witness(store, OWNER, V1_CHAT)
            assert selected is not None
            path = record_path(SourceRef.parse(selected[-1][1]))
            original = store.read_exact(path)
            local_bytes, remote_bytes = original + b" \n", original + b"  \n"
            phone.joinpath(*path.split("/")).write_bytes(local_bytes)
            root.joinpath(*path.split("/")).write_bytes(remote_bytes)
            receiver("continue", chat=chat)
            app = scenario(receiver, chat)
            receiver("post", chat=chat, text='"What comes next?"')
            assert _selected_witness(store, OWNER, V1_CHAT) is not None
            transport = receiver.table.harness.transport
            connect = transport.connect

            def pull_competing_witness(*args):
                connected = connect(*args)
                report = transfer(store, receiver.api.authority, DESKTOP, incoming.address)
                assert report.status == "conflicts"
                conflict, = report.conflicts
                assert conflict.path == path and conflict.kept[PHONE]
                return connected

            with monkeypatch.context() as patch:
                patch.setattr(transport, "connect", pull_competing_witness)
                receiver("generate", chat=chat, speakers=[str(MARA)])
            call, = receiver.api.runner.scenes.turns(V1_CHAT).last.record.takes[-1].calls
            assert not transport.sends and len(transport.connects) == 1
            assert call.reason == "tracker_changed" and call.attempts[0].outcome == "not_sent"
            assert store.read_exact(path) == local_bytes
            kept, complete = open_conflicts(store, path, (path,), require_kept=True)
            assert complete and remote_bytes in kept[path]
            receiver("generate", chat=chat, speakers=[str(MARA)])
            reply, = prompts(receiver)
            assert "Tracker state available" not in reply
            args = {"chat": chat, "audience": "director"}
            listed = app.call("tracker_history.list", args)
            source, = [value for value in listed["originals"] if "/p-" in value["path"]]
            assert app.call("tracker_history.original", {
                **args, "lifetime": listed["lifetime"], "path": source["path"], "sha256": source["sha256"],
            })["data"]


def test_tracker_http_write_releases_store_before_provider_status(tracker_play_library):
    from concurrent.futures import ThreadPoolExecutor
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread

    from grimoire.providers import ProviderEndpoint, ProviderRegistry
    from grimoire.providers.transport import HttpTransport
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_play_state_wire import scenario
    from textapi_fixtures import Device

    written, release = Event(), Event()
    bodies = []

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(self.rfile.read(int(self.headers["Content-Length"])))
            written.set()
            if release.wait(20):
                content = b"".join(say("The quay is quiet.").lines())
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

        def log_message(self, *_args):
            pass

    root, _ = tracker_play_library
    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server, Device(root) as device:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        app = scenario(device, chat)
        device("post", chat=chat, text="What comes next?")
        adapter = device.table.harness.adapter
        adapter._registry = ProviderRegistry([ProviderEndpoint(
            "primary", f"http://127.0.0.1:{server.server_port}/v1", needs_key=False)])
        adapter._transport = HttpTransport()
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                response = pool.submit(device.api.runner.generate, V1_CHAT, device.api.owner_handle, speakers=(MARA,))
                try:
                    assert written.wait(12)
                    pool.submit(_set_tracker, app, 'off').result(timeout=8)
                    assert not response.done()
                finally:
                    release.set()
                assert response.result(timeout=12).outcome == "complete"
        finally:
            server.shutdown()
            thread.join(5)
    assert len(bodies) == 1 and b"The cargo holds blue stones" in bodies[0]


def test_prompt_capture_skips_only_actor_calls_that_used_tracker_values(tracker_play_library):
    from scene_fixtures import MARA, V1_CHAT, say
    from test_app_prompt_history import enable, history
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Mara studies the tide."), say("Mara shifts her footing.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        app = scenario(device, chat)
        enable(app, V1_CHAT)
        app.call("post", {"chat": chat, "text": '"What comes next?"'})
        first = app.call("generate", {"chat": chat, "speakers": [str(MARA)]})
        assert "The cargo holds blue stones" in prompts(device)[0]
        assert history(app, V1_CHAT, "list")["snapshots"] == []
        app.call("keep", {"chat": chat, "turn": first["state"]["open_turn"], "take": 1})
        _set_tracker(app, "off")
        app.call("post", {"chat": chat, "text": '"Is the tide coming in?"'})
        app.call("generate", {"chat": chat, "speakers": [str(MARA)]})
        item, = history(app, V1_CHAT, "list")["snapshots"]
        recorded = history(app, V1_CHAT, "read", **{name: item[name] for name in ("turn", "take", "actor", "call")})
        assert "The cargo holds blue stones" not in json.dumps(recorded)


@pytest.mark.parametrize(("tracker_play_library", "expiring"), (("expiring pin", True), ("permanent exclusion", False)),
                         indirect=["tracker_play_library"], ids=("expires", "permanent"))
def test_exclusion_applies_to_tracker_receipt_and_ordinary_actor_wire(tracker_play_library, expiring):
    from grimoire.app.appapi import AppApi
    from grimoire.import_v1.tracker_play_context import context
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from store_helpers import OWNER
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, tagged_values = tracker_play_library
    assert bool(tagged_values["characters:mara"]) == expiring
    with Device(root, [say("Mara listens."), say("Seraphine turns.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        app = AppApi(device.api)
        original, = [row for row in app.call("tracker_history.list", {"chat": chat, "audience": "director"})["originals"]
                     if "/p-" in row["path"]]

        def uses():
            row, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": original["path"]})["rows"]
            return {item["operation"]: item["status"] for item in row["uses"]}

        runner = device.api.runner
        before = context(device.api.store, OWNER, runner.read_scene(V1_CHAT), MARA)
        assert (before is not None) == expiring
        assert uses()["use_tracker_history_in_play"] == ("supported" if expiring else "pending")
        device("post", chat=chat, text='"Are we ready?"')
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        wire = prompts(device)
        assert len(wire) == 2 and all("Tracker state available" not in body for body in wire)
        after = uses()
        assert after["use_tracker_history_in_play"] == "pending"
        assert after["read_tracker_history"] == after["read_tracker_history_original"] == "verified"



def test_held_tracker_subject_instance_updates_file_coverage_without_losing_history(tracker_play_library, tmp_path):
    from grimoire.app.appapi import AppApi
    from grimoire.peersync import transfer
    from grimoire.store.layout import address_parts
    from grimoire.sync.turns import open_conflicts
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving

    root, _ = tracker_play_library
    phone = phone_library(tmp_path / "phone")
    pair_devices(root, phone)
    chat = str(V1_CHAT)
    with Device(root, runtime=False) as sender, serving(sender) as incoming:
        with Device(phone, [say("Mara watches the quay."), say("Seraphine looks away.")],
                    peers={DESKTOP: incoming.address}) as receiver:
            assert receiver("sync", peer=DESKTOP)["status"] == "synced"
            app = AppApi(receiver.api)
            director = {"chat": chat, "audience": "director"}
            history = app.call("tracker_history.list", director)
            original, = [row for row in history["originals"] if "/p-" in row["path"]]

            def coverage():
                row, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": original["path"]})["rows"]
                return {item["operation"]: item["status"] for item in row["uses"]}

            assert coverage()["use_tracker_history_in_play"] == "supported"
            receiver("continue", chat=chat)
            scenario(receiver, chat)
            receiver("post", chat=chat, text='"Are we ready?"')
            store = receiver.api.store
            parts = address_parts(MARA)
            path = "/".join(parts)
            source = store.read_exact(path)
            local, competing = source + b" \n", source + b"  \n"
            phone.joinpath(*parts).write_bytes(local)
            root.joinpath(*parts).write_bytes(competing)
            report = transfer(store, receiver.api.authority, DESKTOP, incoming.address)
            assert report.status == "conflicts"
            conflict, = report.conflicts
            assert conflict.path == path and store.read_exact(path) == local
            kept, complete = open_conflicts(store, path, (path,), require_kept=True)
            assert complete and competing in kept[path]
            receiver("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
            wire = prompts(receiver)
            assert len(wire) == 2 and all("Tracker state available" not in body for body in wire)
            uses = coverage()
            assert uses["use_tracker_history_in_play"] == "pending"
            assert uses["read_tracker_history"] == uses["read_tracker_history_original"] == "verified"
            assert app.call("tracker_history.original", {
                **director, "lifetime": history["lifetime"], "path": original["path"], "sha256": original["sha256"],
            })["data"]



def test_reserved_tracker_subject_is_pending_until_return_to_live_cast(tracker_play_library):
    from grimoire.app.appapi import AppApi
    from grimoire.core import Moment
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, WINIFRED, say
    from test_scene_cast import party
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Seraphine watches again."), say("Seraphine nods.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        app = AppApi(device.api)
        args = {"chat": chat, "audience": "director"}
        history = app.call("tracker_history.list", args)
        original, = [row for row in history["originals"] if "/p-" in row["path"]]

        def coverage():
            row, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": original["path"]})["rows"]
            return {item["operation"]: item["status"] for item in row["uses"]}

        assert coverage()["use_tracker_history_in_play"] == "supported"
        library = party(device.table)
        library.join(WINIFRED, MARA, at=Moment(1), provenance="director").commit()
        library.store_in_reserve(MARA, at=Moment(2), provenance="director").commit()
        assert MARA not in device.api.runner.read_scene(V1_CHAT).cast
        assert coverage()["use_tracker_history_in_play"] == "pending"
        device("post", chat=chat, text='"Can you see the quay?"')
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        assert "Tracker state available" not in prompts(device)[0]
        uses = coverage()
        assert uses["read_tracker_history_original"] == uses["read_tracker_history"] == "verified"

        library.withdraw(MARA, at=Moment(3), provenance="director").commit()
        assert MARA in device.api.runner.read_scene(V1_CHAT).cast
        assert coverage()["use_tracker_history_in_play"] == "supported"
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        assert "Tracker state available" in prompts(device)[1]



def test_tracker_receipt_requires_an_eligible_npc_to_receive_private_values(tracker_play_library):
    from grimoire.app.appapi import AppApi
    from grimoire.ledgers.codec import ControlChange
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Mara waits."), say("Seraphine checks the water.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        app = AppApi(device.api)
        args = {"chat": chat, "audience": "director"}
        history = app.call("tracker_history.list", args)
        original, = [row for row in history["originals"] if "/p-" in row["path"]]

        def coverage():
            row, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": original["path"]})["rows"]
            return {item["operation"]: item["status"] for item in row["uses"]}

        scope = {"archive_id": ARCHIVE, "level": "scene", "target": chat, "audience": "director"}
        fields = app.call("tracker.fields", scope)
        review = app.call("tracker.layer_plan", {
            **scope, "expected": fields["expected"], "layer": {"off": ["pose", "condition", "concealed"]},
        })["proposal"]
        app.call("imports.proposal_apply", {"proposal": review["proposal"], "digest": review["digest"]})
        assert coverage()["use_tracker_history_in_play"] == "supported"
        device("post", chat=chat, text='"What lies below the quay?"')
        device("generate", chat=chat, speakers=[str(MARA)])
        assert "The cargo holds blue stones" in prompts(device)[0]

        runner = device.api.runner
        campaign = V1_CHAT.campaign_id
        runner.sovereignty.record(campaign, ControlChange(campaign, MARA.instance_id, "human:reviewer-two"),
                                  device.api.owner_handle)
        current = runner.read_scene(V1_CHAT)
        assert MARA in current.cast and current.npcs == (SERAPHINE,)
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        assert "Tracker state available" not in prompts(device)[1]
        uses = coverage()
        assert uses["use_tracker_history_in_play"] == "pending"
        assert uses["read_tracker_history_original"] == uses["read_tracker_history"] == "verified"



def test_tracker_receipt_uses_the_ordinary_actor_brief_privacy_filter(tracker_play_library):
    from grimoire.app.appapi import AppApi
    from grimoire.voice import SecretFact
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Mara waits."), say("Seraphine nods."), say("Mara listens."),
                       say("Seraphine watches.")]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        scenario(device, chat)
        app = AppApi(device.api)
        history = app.call("tracker_history.list", {"chat": chat, "audience": "director"})
        original, = [row for row in history["originals"] if "/p-" in row["path"]]

        def coverage():
            row, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": original["path"]})["rows"]
            return {item["operation"]: item["status"] for item in row["uses"]}

        scope = {"archive_id": ARCHIVE, "level": "scene", "target": chat, "audience": "director"}
        fields = app.call("tracker.fields", scope)
        review = app.call("tracker.layer_plan", {
            **scope, "expected": fields["expected"], "layer": {"off": ["intent", "condition", "concealed"]},
        })["proposal"]
        app.call("imports.proposal_apply", {"proposal": review["proposal"], "digest": review["digest"]})
        runner = device.api.runner
        assert coverage()["use_tracker_history_in_play"] == "supported"
        runner.secrets = (SecretFact("protected-local-position", ("Leaning on the rail",)),)
        device("post", chat=chat, text='"Has anyone seen the tide change?"')
        assert coverage()["use_tracker_history_in_play"] == "pending"
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        assert all("Tracker state available" not in wire and "Leaning on the rail" not in wire
                   for wire in prompts(device))
        uses = coverage()
        assert uses["read_tracker_history_original"] == uses["read_tracker_history"] == "verified"

        runner.secrets = ()
        assert coverage()["use_tracker_history_in_play"] == "supported"
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        assert len(prompts(device)) == 4
        assert all("Tracker state available" in wire and "Leaning on the rail" in wire for wire in prompts(device)[2:])



def test_tracker_receipt_rejects_an_impossible_budget_before_continue(tracker_play_library):
    from grimoire.app.appapi import AppApi
    from grimoire.context.model import Budget
    from grimoire.ledgers.codec import ControlChange
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, WINIFRED, say
    from test_v1_play_state_wire import prompts
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Mara watches."), say("Seraphine waits."), say("Mara listens."),
                       say("Seraphine returns.")]) as device:
        chat = str(V1_CHAT)
        app = AppApi(device.api)
        history = app.call("tracker_history.list", {"chat": chat, "audience": "director"})
        original, = [row for row in history["originals"] if "/p-" in row["path"]]

        def coverage():
            row, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": original["path"]})["rows"]
            return {item["operation"]: item["status"] for item in row["uses"]}

        settings = {"scope": chat}
        opened = app.call("response_lengths.read", settings)
        edits = {**settings, "edits": {"budget_enabled": False}, "expected": opened["expected"]}
        reviewed = app.call("response_lengths.preview", edits)
        app.call("response_lengths.apply", {**edits, "digest": reviewed["digest"]})
        runner = device.api.runner
        previous_budget = runner.budget
        runner.budget = Budget(32)
        assert coverage()["use_tracker_history_in_play"] == "pending"
        campaign = V1_CHAT.campaign_id
        runner.sovereignty.record(campaign, ControlChange(campaign, WINIFRED.instance_id, device.api.player),
                                  device.api.owner_handle)
        before = runner.read_scene(V1_CHAT).controls
        assert coverage()["use_tracker_history_in_play"] == "pending"
        assert runner.read_scene(V1_CHAT).controls == before
        device("continue", chat=chat)
        assert coverage()["use_tracker_history_in_play"] == "pending"
        device("post", chat=chat, text='"What comes next?"')
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        assert len(prompts(device)) == 2 and all("Tracker state available" not in wire for wire in prompts(device))

        runner.budget = previous_budget
        assert coverage()["use_tracker_history_in_play"] == "supported"
        device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)])
        assert len(prompts(device)) == 4 and any("Tracker state available" in wire for wire in prompts(device)[2:])
        uses = coverage()
        assert uses["read_tracker_history"] == uses["read_tracker_history_original"] == "verified"


@pytest.mark.parametrize("timing", ("before-preparation", "at-connect"))
def test_tracker_withholds_values_when_the_evidence_ledger_is_incomplete(tracker_play_library, monkeypatch, timing):
    from grimoire.app.appapi import AppApi
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_v1_play_state_wire import prompts
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    replies = [say("Mara listens."), say("Seraphine waits."), say("Mara watches."), say("Seraphine returns.")]
    with Device(root, replies) as device:
        chat = str(V1_CHAT)
        app = AppApi(device.api)
        history = app.call("tracker_history.list", {"chat": chat, "audience": "director"})
        original, = [row for row in history["originals"] if "/p-" in row["path"]]

        def coverage():
            row, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": original["path"]})["rows"]
            return {item["operation"]: item["status"] for item in row["uses"]}

        runner = device.api.runner
        transport = device.table.harness.transport
        connect = transport.connect
        existing_run_turn = runner.runtime.run_turn

        def prior_runtime(meter, briefs, *, controls, director=None, token=None, cancel=None, scene_voices=(),
                          hears=None, modes=None, picture_reader=None, send_guard=None, director_schedule_guard=None):
            return existing_run_turn(meter, briefs, controls=controls, director=director, token=token, cancel=cancel,
                                     scene_voices=scene_voices, hears=hears, modes=modes, picture_reader=picture_reader,
                                     send_guard=send_guard, director_schedule_guard=director_schedule_guard)

        monkeypatch.setattr(runner.runtime, "run_turn", prior_runtime)
        device("continue", chat=chat)
        device("post", chat=chat, text='"What comes next?"')
        assert coverage()["use_tracker_history_in_play"] == "supported"
        stray = root / "campaigns" / V1_CHAT.campaign_id / "evidence" / "belief" / "notes.txt"

        def add_incomplete_entry():
            stray.parent.mkdir(parents=True, exist_ok=True)
            stray.write_text("Unclassified synthetic file.", encoding="utf-8")

        def connect_with_incomplete_entry(*args, **kwargs):
            connection = connect(*args, **kwargs)
            add_incomplete_entry()
            return connection

        if timing == "before-preparation":
            add_incomplete_entry()
        else:
            monkeypatch.setattr(transport, "connect", connect_with_incomplete_entry)
        speakers = [str(MARA), str(SERAPHINE)]
        result = device("generate", chat=chat, speakers=speakers)
        if timing == "before-preparation":
            assert len(prompts(device)) == 2
            assert all("Tracker state available" not in body for body in prompts(device))
        else:
            assert "tracker_changed" in json.dumps(result)
            assert not prompts(device)
        uses = coverage()
        assert uses["use_tracker_history_in_play"] == "pending"
        assert uses["read_tracker_history"] == uses["read_tracker_history_original"] == "verified"

        stray.unlink()
        monkeypatch.setattr(transport, "connect", connect)
        assert coverage()["use_tracker_history_in_play"] == "supported"
        device("generate", chat=chat, speakers=speakers)
        assert all("Tracker state available" in body for body in prompts(device)[-2:])


def _reviewed_tracker_uses(api):
    from grimoire.app.appapi import AppApi
    from import_fixtures import ARCHIVE
    from scene_fixtures import V1_CHAT

    app = AppApi(api)
    original, = [row for row in app.call("tracker_history.list", {
        "chat": str(V1_CHAT), "audience": "director",
    })["originals"] if "/p-" in row["path"]]
    coverage, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": original["path"]})["rows"]
    statuses = {item["operation"]: item["status"] for item in coverage["uses"]}
    assert statuses["read_tracker_history"] == statuses["read_tracker_history_original"] == "verified"
    return statuses["use_tracker_history_in_play"]


@pytest.mark.parametrize(("hold", "reason"), [
    ("campaign consent", "held_by_boundary"), ("paused", "paused"),
    ("assumed room", "rests_on_assumption"), ("unreadable consent", "session_zero_unreadable"),
])
def test_tracker_coverage_observes_the_native_narration_hold(tracker_play_library, hold, reason):
    from dataclasses import replace

    from grimoire.core.identity import InstanceRef
    from grimoire.play.scene import _perceived, _room
    from grimoire.play.stages import StageBook
    from grimoire.scene import SceneRefused
    from grimoire.staging import Area, Placement, Stage, Way
    from grimoire.testing.fileops import snapshot
    from grimoire.textapi import ApiRefused
    from scene_fixtures import MARA, V1_CHAT, WINIFRED, say
    from store_helpers import OWNER
    from test_scene_session_zero import setting, stored, withdrawing, write_raw
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Mara watches the tide.")]) as device:
        chat = str(V1_CHAT)
        runner = device.api.runner
        owner = device.api.owner_handle
        device("continue", chat=chat)
        device("post", chat=chat, text="What do you see?")
        assert _reviewed_tracker_uses(device.api) == "supported"

        if hold == "campaign consent":
            limit = setting(OWNER, "sea-fog", "storms", "check_in",
                            scope="campaign", scope_id=V1_CHAT.campaign_id)
            assert runner.change_boundaries(V1_CHAT, owner, limit).held
        elif hold == "paused":
            device("pause", chat=chat)
            assert runner.read_scene(V1_CHAT).paused
        elif hold == "assumed room":
            runner.stages = book = StageBook()
            cast = runner.read_scene(V1_CHAT).cast
            locker = InstanceRef(V1_CHAT.campaign_id, "item", "locker")
            way = Way("hatch", ("hall", "hold"), state="open", basis="assumed")
            placements = tuple(Placement(actor, area="hall") for actor in cast if actor != WINIFRED)
            stage = Stage(V1_CHAT.campaign_id, V1_CHAT.chat_id, 1, (Area("hall"), Area("hold")),
                          (way,), cast, (*placements, Placement(locker, area="hold"), Placement(WINIFRED, holder=locker)))
            book.put(V1_CHAT, stage)
            scene = runner.read_scene(V1_CHAT)
            assert scene.stage == stage and WINIFRED not in _perceived(scene, MARA)
            with pytest.raises(SceneRefused, match="assumed staging"):
                _room(scene, MARA)
        else:
            runner.change_boundaries(V1_CHAT, owner, setting(OWNER, "sea-fog", "storms", "allow"))
            consent = stored(root, V1_CHAT)
            write_raw(device.table, V1_CHAT, {"lines": []})

        before = snapshot(root)
        assert _reviewed_tracker_uses(device.api) == "pending"
        with pytest.raises(ApiRefused) as refused:
            device("generate", chat=chat, speakers=[str(MARA)])
        assert refused.value.reason == reason
        assert not device.table.harness.transport.connects and not device.prompts()
        assert snapshot(root) == before

        if hold == "campaign consent":
            assert not runner.change_boundaries(V1_CHAT, owner, withdrawing(OWNER, "sea-fog")).held
        elif hold == "paused":
            device("resume", chat=chat)
        elif hold == "assumed room":
            book.put(V1_CHAT, replace(stage, as_of=2, ways=(replace(way, basis="established"),)))
        else:
            write_raw(device.table, V1_CHAT, consent)
        assert _reviewed_tracker_uses(device.api) == "supported"
        device("generate", chat=chat, speakers=[str(MARA)])
        reply, = device.prompts()
        assert "The cargo holds blue stones" in reply


def test_tracker_coverage_uses_the_prospectively_seated_table_audience(tracker_play_library):
    from grimoire.testing.fileops import snapshot
    from grimoire.textapi import ApiRefused
    from scene_fixtures import BOB, MARA, V1_CHAT, WINIFRED, say
    from test_scene_session_zero import hand, setting, withdrawing
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Mara watches the tide.")]) as device:
        chat = str(V1_CHAT)
        runner = device.api.runner
        hand(device.table, V1_CHAT, WINIFRED, BOB)
        bob = device.table.player(BOB)
        assert runner.read_scene(V1_CHAT).controller(MARA) is None
        assert _reviewed_tracker_uses(device.api) == "supported"
        runner.change_boundaries(V1_CHAT, bob, setting(BOB, "seated-storms", "storms", "check_in"))
        before = snapshot(root)
        assert _reviewed_tracker_uses(device.api) == "pending"
        assert snapshot(root) == before and not device.table.harness.transport.connects
        device("continue", chat=chat)
        assert runner.read_scene(V1_CHAT).controller(WINIFRED) == BOB
        assert _reviewed_tracker_uses(device.api) == "pending"
        with pytest.raises(ApiRefused) as refused:
            device("generate", chat=chat, speakers=[str(MARA)])
        assert refused.value.reason == "held_by_boundary" and not device.table.harness.transport.connects
        runner.change_boundaries(V1_CHAT, bob, withdrawing(BOB, "seated-storms"))
        assert _reviewed_tracker_uses(device.api) == "supported"
        device("generate", chat=chat, speakers=[str(MARA)])
        reply, = device.prompts()
        assert "The cargo holds blue stones" in reply


def test_tracker_file_coverage_waits_for_native_framed_action_resolution(tracker_play_library):
    from grimoire.core import Event, Moment, Perception
    from grimoire.evidencestore import EvidenceLibrary
    from grimoire.testing.fileops import snapshot
    from grimoire.textapi import ApiRefused, TextApi
    from import_fixtures import CAMPAIGN_ID
    from scene_fixtures import SERAPHINE, V1_CHAT, say
    from store_helpers import OWNER
    from test_scene_labelling import HINDERED, judged

    root, _ = tracker_play_library
    with judged(root, HINDERED, steps=[say("Seraphine looks up.")]) as table:
        api = TextApi(table.store, table.authority, owner=OWNER, runtime=table.harness.runtime)
        api.runner = table.runner
        chat = str(V1_CHAT)
        api.call("continue", {"chat": chat})
        assert _reviewed_tracker_uses(api) == "supported"
        player = table.runner.read_scene(V1_CHAT).persona
        records = []
        for number, description in enumerate(("The lowest rope holds weight.", "The upper rigging is wet."), 1):
            event, moment = f"e-rigging-{number}", Moment(number)
            records.extend((Event(CAMPAIGN_ID, event, description, moment, "director"),
                            Perception(CAMPAIGN_ID, f"p-rigging-{number}", player, event, "witnessed",
                                       description, moment, "director", confirmed=True)))
        EvidenceLibrary(table.store, table.owner, owner=OWNER).append(CAMPAIGN_ID, records).commit()
        table.runner.post(V1_CHAT, table.owner, "*I climb the rigging*")
        label = table.runner.label(V1_CHAT, table.owner)
        assert label.state == "proposed", label.reason
        assert table.runner.confirm(V1_CHAT, table.owner) is None
        before = snapshot(root)
        assert _reviewed_tracker_uses(api) == "pending"
        args = {"chat": chat, "speakers": [str(SERAPHINE)]}
        with pytest.raises(ApiRefused) as refused:
            api.call("generate", args)
        assert refused.value.reason == "undecided_attempt"
        assert snapshot(root) == before and not table.harness.transport.connects
        table.runner.decide(V1_CHAT, table.owner, "partial", cites=("f1", "f2"), consequences=("s1",))
        assert _reviewed_tracker_uses(api) == "supported"
        api.call("generate", args)
        reply, = table.harness.prompts()
        assert "A brass key is sewn into the coat" in reply


def test_tracker_consent_change_at_connection_holds_the_ordinary_request(tracker_play_library, monkeypatch):
    from scene_fixtures import MARA, V1_CHAT, say
    from store_helpers import OWNER
    from test_scene_session_zero import setting, withdrawing
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Mara looks out."), say("Mara watches the tide.")]) as device:
        chat = str(V1_CHAT)
        runner, owner = device.api.runner, device.api.owner_handle
        device("continue", chat=chat)
        device("post", chat=chat, text="What do you see?")
        assert _reviewed_tracker_uses(device.api) == "supported"
        transport = device.table.harness.transport
        connect = transport.connect

        def hold_on_connect(*args, **kwargs):
            connection = connect(*args, **kwargs)
            runner.change_boundaries(V1_CHAT, owner, setting(OWNER, "late-storm", "storms", "check_in"))
            return connection

        with monkeypatch.context() as patch:
            patch.setattr(transport, "connect", hold_on_connect)
            device("generate", chat=chat, speakers=[str(MARA)])
        assert len(transport.connects) == 1 and not device.prompts()
        assert _reviewed_tracker_uses(device.api) == "pending"
        runner.change_boundaries(V1_CHAT, owner, withdrawing(OWNER, "late-storm"))
        assert _reviewed_tracker_uses(device.api) == "supported"
        device("generate", chat=chat, speakers=[str(MARA)])
        reply, = device.prompts()
        assert "The cargo holds blue stones" in reply


@pytest.mark.parametrize(
    ("tracker_play_library", "correction"),
    (("response ceiling", False), ("response correction", True)),
    indirect=["tracker_play_library"], ids=("base-ceiling", "correction-only"),
)
def test_tracker_coverage_uses_the_fitted_response_guidance(tracker_play_library, correction):
    from grimoire.app.appapi import AppApi
    from grimoire.context.model import Budget, estimate_tokens
    from grimoire.generation import npc_messages
    from grimoire.import_v1.tracker_play_context import context
    from grimoire.import_v1.tracker_play_projection import prompt_lines
    from grimoire.response_lengths.library import imported_preferences
    from grimoire.runtime.runtime import NpcTrackerRequest
    from grimoire.testing.fileops import snapshot
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from store_helpers import OWNER
    from test_v1_play_state_wire import prompts, scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    long_actor = "I remember the pale markers carved into every post along the river before the docks were built."
    long_sibling = "A cold wind carries the sound of distant bells across the gray water toward the empty harbor."
    replies = [long_sibling, long_actor] if correction else []
    replies.extend(("Mara looks up.", "Mara listens.", "Mara waits.", "Mara nods."))
    with Device(root, [say(reply) for reply in replies]) as device:
        chat = str(V1_CHAT)
        runner, store = device.api.runner, device.api.store
        app = AppApi(device.api)
        device("continue", chat=chat)
        scenario(device, chat)
        active = imported_preferences(store, V1_CHAT, OWNER)
        assert active.show_budget is not correction
        assert active.targets.continuation.words.count == (9 if correction else 99)
        original, = [row for row in app.call("tracker_history.list", {"chat": chat, "audience": "director"})["originals"]
                     if "/p-" in row["path"]]

        def coverage():
            before = snapshot(root)
            transport = device.table.harness.transport
            connections, sent = len(transport.connects), len(transport.sends)
            row, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": original["path"]})["rows"]
            assert (len(transport.connects), len(transport.sends)) == (connections, sent)
            assert snapshot(root) == before
            return {item["operation"]: item["status"] for item in row["uses"]}

        if correction:
            for actor in (SERAPHINE, MARA):
                device("post", chat=chat, text="What did you see?")
                device("generate", chat=chat, speakers=[str(actor)])
                assert "recent contributions have run long" not in prompts(device)[-1]
                pending = runner.read_scene(V1_CHAT).pending
                device("keep", chat=chat, turn=pending.turn_id, take=pending.takes[-1].take)

        device("post", chat=chat, text="What comes next?")
        if correction:
            with store.read_pass():
                current = runner._context(V1_CHAT)
                brief = runner._reviewed_actor_brief(current, MARA, response={"response_continuation_words": 99})
                tracker = context(store, OWNER, current.scene, MARA)
                lines, restricted = prompt_lines(tracker.projection, brief, runner.secrets)
                request = NpcTrackerRequest(lines, restricted, (), runner.budget.max_tokens, None)
                messages = request.messages(npc_messages(brief), None)
                small = sum(estimate_tokens(text) + 4 for _, text in messages)
        else:
            small = 300
        runner.budget = Budget(small)
        uses = coverage()
        device("generate", chat=chat, speakers=[str(MARA)])
        first = prompts(device)[-1]
        body = "recent contributions have run long" if correction else "At most 99 words"
        assert body in first and "Tracker state available" not in first
        assert uses["use_tracker_history_in_play"] == "pending"
        assert uses["read_tracker_history"] == uses["read_tracker_history_original"] == "verified"

        if correction:
            device("generate", chat=chat, speakers=[str(MARA)], response={"response_continuation_words": "99"})
            override = prompts(device)[-1]
            assert body not in override and "At most 99 words" not in override
            assert "The cargo holds blue stones" in override
            assert coverage()["use_tracker_history_in_play"] == "pending"
            assert imported_preferences(store, V1_CHAT, OWNER) == active
            device("generate", chat=chat, speakers=[str(MARA)])
            assert body in prompts(device)[-1] and "Tracker state available" not in prompts(device)[-1]

            runner.budget = Budget(small + 80)
        else:
            settings = {"scope": chat}
            opened = app.call("response_lengths.read", settings)
            edits = {**settings, "edits": {"budget_enabled": False}, "expected": opened["expected"]}
            reviewed = app.call("response_lengths.preview", edits)
            app.call("response_lengths.apply", {**edits, "digest": reviewed["digest"]})
        assert coverage()["use_tracker_history_in_play"] == "supported"
        device("generate", chat=chat, speakers=[str(MARA)])
        current = prompts(device)[-1]
        assert (body in current) is correction
        assert "The cargo holds blue stones" in current


@pytest.mark.parametrize("tracker_play_library", ("response ceiling",), indirect=True)
def test_held_response_preference_leaves_tracker_custody_available(tracker_play_library, tmp_path):
    from grimoire.app.appapi import AppApi
    from grimoire.response_lengths.editing import scope_field
    from grimoire.store.layout import manifest_parts
    from grimoire.sync.turns import open_conflicts
    from grimoire.textapi import ApiRefused
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, V1_CHAT, say
    from store_helpers import OWNER
    from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving

    root, _ = tracker_play_library
    phone_root = phone_library(tmp_path / "phone")
    pair_devices(root, phone_root)
    chat = str(V1_CHAT)
    with Device(root, runtime=False) as desktop, serving(desktop) as sender:
        with Device(phone_root, [say("Mara watches.")], peers={DESKTOP: sender.address}) as phone:
            def approve(device, words):
                prefs = {"scope": chat}
                opened = device("response_lengths.read", **prefs)
                args = {**prefs, "edits": {"response_continuation_words": words}, "expected": opened["expected"]}
                reviewed = device("response_lengths.preview", **args)
                device("response_lengths.apply", **args, digest=reviewed["digest"])

            approve(desktop, 70)
            assert phone("sync", peer=DESKTOP)["status"] == "synced"
            phone("continue", chat=chat)
            phone("post", chat=chat, text="What comes next?")
            app = AppApi(phone.api)
            original, = [row for row in app.call("tracker_history.list", {"chat": chat, "audience": "director"})["originals"]
                         if "/p-" in row["path"]]

            def coverage():
                row, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": original["path"]})["rows"]
                return {item["operation"]: item["status"] for item in row["uses"]}

            assert coverage()["use_tracker_history_in_play"] == "supported"
            approve(phone, 72)
            approve(desktop, 71)
            store = phone.api.store
            field, _ = scope_field(store, OWNER, V1_CHAT)
            path = "/".join(manifest_parts(field.ref.source))
            before = store.read_exact(path)
            assert phone("sync", peer=DESKTOP)["status"] == "conflicts"
            conflicts, complete = open_conflicts(store, path, (path,), require_kept=True)
            assert complete and path in conflicts and store.read_exact(path) == before
            uses = coverage()
            assert uses["use_tracker_history_in_play"] == "pending"
            assert uses["read_tracker_history"] == uses["read_tracker_history_original"] == "verified"
            with pytest.raises(ApiRefused) as refused:
                phone("generate", chat=chat, speakers=[str(MARA)])
            assert refused.value.reason == "response_lengths_conflict"
            assert not phone.prompts()


@pytest.mark.parametrize("change", ("removed", "same-id-edit", "unseated"))
def test_tracker_coverage_revalidates_the_saved_decision_on_the_open_turn(tracker_play_library, monkeypatch, change):
    from dataclasses import replace

    from grimoire.ledgers.codec import ControlChange
    from grimoire.testing.fileops import snapshot
    from grimoire.textapi import ApiRefused
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_play_decisions import tactics
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Mara considers the cargo."), say("Seraphine watches the tide.")]) as device:
        chat = str(V1_CHAT)
        runner = device.api.runner
        device("continue", chat=chat)
        device("post", chat=chat, text="What happens in the harbor?")
        agenda = tactics(MARA)
        runner.set_agendas([agenda])
        device("generate", chat=chat, speakers=[str(MARA)])
        turn = runner.read_scene(V1_CHAT).pending.ref
        saved = runner.decisions.get(turn, MARA).record
        assert saved.method == "policy"
        assert _reviewed_tracker_uses(device.api) == "supported"
        reason = "agenda_changed"
        if change == "removed":
            runner.set_agendas([])
        elif change == "same-id-edit":
            runner.set_agendas([replace(agenda, goals=(replace(agenda.goals[0], aim="Find another course"),))])
        else:
            runner.sovereignty.record(V1_CHAT.campaign_id, ControlChange(V1_CHAT.campaign_id, MARA.instance_id, None),
                                      device.api.owner_handle)
            assert runner.read_scene(V1_CHAT).controller(MARA) is None
            reason = "unassigned_actor"

        dossier_reads = []
        original_dossier = runner._dossier

        def watched(*args, **kwargs):
            dossier_reads.append(args[0])
            return original_dossier(*args, **kwargs)

        before = snapshot(root)
        transport = device.table.harness.transport
        count = len(transport.connects), len(transport.sends)
        with monkeypatch.context() as patch:
            patch.setattr(runner, "_dossier", watched)
            for actor in (MARA, SERAPHINE):
                with pytest.raises(ApiRefused) as refused:
                    device("generate", chat=chat, speakers=[str(actor)])
                assert refused.value.reason == reason
            assert _reviewed_tracker_uses(device.api) == "pending"
        if change == "unseated":
            assert not dossier_reads
        assert snapshot(root) == before and (len(transport.connects), len(transport.sends)) == count
        assert runner.decisions.get(turn, MARA).record == saved

        if change == "unseated":
            device("continue", chat=chat)
        else:
            runner.set_agendas([agenda])
        assert _reviewed_tracker_uses(device.api) == "supported"
        device("generate", chat=chat, speakers=[str(SERAPHINE)])
        assert "A brass key is sewn into the coat" in device.prompts()[-1]
        assert runner.decisions.get(turn, MARA).record == saved


def test_tracker_coverage_waits_when_the_open_turn_has_no_take_room(tracker_play_library):
    from base64 import b64decode
    from hashlib import sha256

    from grimoire.app.appapi import AppApi
    from grimoire.scene import MAX_TAKES
    from grimoire.testing.fileops import snapshot
    from grimoire.textapi import ApiRefused
    from scene_fixtures import MARA, V1_CHAT, say
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Mara studies the quay.") for _ in range(MAX_TAKES + 1)]) as device:
        chat = str(V1_CHAT)
        device("continue", chat=chat)
        device("post", chat=chat, text='"What do you see?"')
        args = {"chat": chat, "speakers": [str(MARA)]}
        for _ in range(MAX_TAKES - 1):
            device("generate", **args)
        assert _reviewed_tracker_uses(device.api) == "supported"
        device("generate", **args)
        pending = device.api.runner.read_scene(V1_CHAT).pending
        assert len(pending.takes) == MAX_TAKES
        assert "The cargo holds blue stones" in device.prompts()[-1]

        before = snapshot(root)
        transport = device.table.harness.transport
        issued = len(transport.connects), len(transport.sends)
        with pytest.raises(ApiRefused) as refused:
            device("generate", **args)
        assert refused.value.reason == "too_many_takes"
        assert _reviewed_tracker_uses(device.api) == "pending"
        app = AppApi(device.api)
        director = {"chat": chat, "audience": "director"}
        listed = app.call("tracker_history.list", director)
        original, = [row for row in listed["originals"] if "/p-" in row["path"]]
        saved = app.call("tracker_history.original", {
            **director, "lifetime": listed["lifetime"], "path": original["path"], "sha256": original["sha256"],
        })
        assert sha256(b64decode(saved["data"])).hexdigest() == original["sha256"]
        assert snapshot(root) == before and (len(transport.connects), len(transport.sends)) == issued

        device("keep", chat=chat, turn=pending.turn_id, take=MAX_TAKES)
        device("post", chat=chat, text='"What do you notice now?"')
        assert _reviewed_tracker_uses(device.api) == "supported"
        device("generate", **args)
        assert len(transport.sends) == MAX_TAKES + 1
        assert "The cargo holds blue stones" in device.prompts()[-1]


@pytest.mark.parametrize("change", ("assumed", "closed", "unchanged"))
def test_tracker_speaking_room_is_rechecked_at_connection(tracker_play_library, tmp_path, monkeypatch, change):
    from base64 import b64decode
    from dataclasses import replace

    from grimoire.app.appapi import AppApi
    from grimoire.core.identity import InstanceRef
    from grimoire.import_v1.tracker_play_context import context as tracker_context
    from grimoire.play.scene import _perceived, _room
    from grimoire.play.stages import StageBook
    from grimoire.scene import SceneRefused
    from grimoire.staging import Area, Placement, Stage, Way
    from grimoire.textapi import ApiRefused
    from scene_fixtures import MARA, V1_CHAT, WINIFRED, say
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    with Device(root, [say("Mara studies the quay."), say("Mara looks toward the tide.")]) as device:
        chat = str(V1_CHAT)
        args = {"chat": chat, "speakers": [str(MARA)]}
        runner = device.api.runner
        device("continue", chat=chat)
        device("post", chat=chat, text="What do you see?")
        runner.stages = book = StageBook()
        cast = runner.read_scene(V1_CHAT).cast
        locker = InstanceRef(V1_CHAT.campaign_id, "item", "locker")
        hatch = Way("hatch", ("hall", "hold"), state="open", basis="established")
        placements = tuple(Placement(actor, area="hall") for actor in cast if actor != WINIFRED)
        stage = Stage(V1_CHAT.campaign_id, V1_CHAT.chat_id, 1, (Area("hall"), Area("hold")), (hatch,), cast,
                      (*placements, Placement(locker, area="hold"), Placement(WINIFRED, holder=locker)))
        book.put(V1_CHAT, stage)
        scene = runner.read_scene(V1_CHAT)
        room = _room(scene, MARA)
        basis = tracker_context(runner.store, runner.owner, scene, MARA)
        assert WINIFRED in room and WINIFRED not in _perceived(scene, MARA)
        assert basis is not None and _reviewed_tracker_uses(device.api) == "supported"
        app = AppApi(device.api)
        director = {"chat": chat, "audience": "director"}
        listed = app.call("tracker_history.list", director)
        original, = [row for row in listed["originals"] if "/p-" in row["path"]]
        original_args = {
            **director, "lifetime": listed["lifetime"], "path": original["path"], "sha256": original["sha256"],
        }
        source_bytes = (tmp_path / "offline" / original["path"]).read_bytes()
        assert b64decode(app.call("tracker_history.original", original_args)["data"]) == source_bytes

        changed = {
            "assumed": replace(hatch, basis="assumed"), "closed": replace(hatch, state="closed"), "unchanged": hatch,
        }[change]
        transport = device.table.harness.transport
        connect = transport.connect

        def change_room_on_connect(*args, **kwargs):
            connection = connect(*args, **kwargs)
            book.put(V1_CHAT, replace(stage, as_of=2, ways=(changed,)))
            current = runner.read_scene(V1_CHAT)
            assert tracker_context(runner.store, runner.owner, current, MARA) == basis
            if change == "assumed":
                with pytest.raises(SceneRefused) as refused:
                    _room(current, MARA)
                assert refused.value.reason == "rests_on_assumption"
            else:
                actual_room = _room(current, MARA)
                assert actual_room == tuple(actor for actor in room if change != "closed" or actor != WINIFRED)
            return connection

        with monkeypatch.context() as patch:
            patch.setattr(transport, "connect", change_room_on_connect)
            device("generate", **args)
        take = runner.read_scene(V1_CHAT).pending.takes[-1]
        assert len(transport.connects) == 1
        if change == "unchanged":
            line, = take.lines
            assert line.audience == room
        else:
            assert not transport.sends and not take.lines
            call, = take.calls
            attempt = call.attempts[-1]
            assert call.reason == "tracker_changed" and attempt.outcome == "not_sent"
            assert attempt.usage.input_tokens == attempt.usage.output_tokens == 0
            if change == "assumed":
                assert _reviewed_tracker_uses(device.api) == "pending"
                with pytest.raises(ApiRefused) as refused:
                    device("generate", **args)
                assert refused.value.reason == "rests_on_assumption"
                assert len(transport.connects) == 1 and not transport.sends
                book.put(V1_CHAT, replace(stage, as_of=3))
            assert _reviewed_tracker_uses(device.api) == "supported"
            device("generate", **args)
            line, = runner.read_scene(V1_CHAT).pending.takes[-1].lines
            assert line.audience == _room(runner.read_scene(V1_CHAT), MARA)

        reply, = device.prompts()
        assert "The cargo holds blue stones" in reply and len(transport.sends) == 1
        assert _reviewed_tracker_uses(device.api) == "supported"
        assert b64decode(app.call("tracker_history.original", original_args)["data"]) == source_bytes


@pytest.mark.parametrize("mode", ("accepted", "unprotected", "waiting", "missing-newer", "pending", "failed",
                                  "expiry", "proof-at-connect"))
def test_tracker_ordinary_actor_uses_the_verified_accepted_replay_snapshot(tmp_path, tagged, monkeypatch, mode):
    from base64 import b64decode
    from contextlib import ExitStack
    from dataclasses import replace

    from grimoire.app.appapi import AppApi
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1 import Selection
    from grimoire.import_v1.replay_safety import dispatch_basis
    from grimoire.import_v1.tracker_history_view import _evidence, _read_edition
    from grimoire.scene_material import file_descriptors
    from grimoire.store.layout import address_parts
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, SERAPHINE, SERAPHINE_CARD, SERAPHINE_DIR, V1_CHAT, say, secure
    from test_v1_play_state_wire import scenario
    from test_v1_replay_release import REPLAY, SPLIT_AFTER, SPLIT_BEFORE, _released_split_response
    from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving
    from v1_fixture import CAMPAIGN, SID, sha, write

    first = "Mara keeps the silver compass hidden."
    latest = "Mara hides the lantern behind the rope."
    env = Env(tmp_path)
    with closing(env.store):
        for folder in (SERAPHINE_DIR, f"{CAMPAIGN}/characters/seraphine"):
            write(env.v1, folder + "/default.json", SERAPHINE_CARD)
        appearances_path = f"{CAMPAIGN}/appearances.json"
        appearances = json.loads((env.v1 / appearances_path).read_bytes())
        appearances["characters/seraphine"]["base"] = sha(SERAPHINE_CARD)
        write(env.v1, appearances_path, json.dumps(appearances))
        split_case = ("earlier-waiting" if mode in ("waiting", "expiry") else
                      "earlier-approved" if mode in ("missing-newer", "pending", "failed") else "accepted")
        split = _released_split_response(tagged, env, split_case)
        observed = run_tagged(tagged, env, f"""
import json, sys
from grimoire import store
from grimoire.store.context.assemble._inputs import _tracker_lines, _tracker_read
from grimoire.store.tracker import fields, paths, provenance, records
cid, sid = sys.argv[2], {SID!r}
identity = store.scenes.scene_identity(cid, sid)
variants = store.responses.variants_by_response(cid, sid, token=identity)
keys = []
for rid, text in (({split['previous']!r}, {first!r}), ({split['rid']!r}, {latest!r})):
    if rid is None:
        continue
    key = paths.response_key(rid, variants[rid][0])
    keys.append(key)
    if rid == {split['rid']!r} and {mode in ('pending', 'failed')!r}:
        records.mark_pending(cid, identity, key)
        if {mode == 'failed'!r}:
            records.mark_failed(cid, identity, key, 'The update failed.')
        continue
    proof = provenance.capture(cid, sid, key)
    assert proof is not None
    if rid == {split['rid']!r}:
        assert proof['post_id'] == {split['parts'][-1]['post_id']!r}
    snapshot = {{'characters:mara':{{'present':True,'fields':{{'intent':{{'value':text,'aware':[]}}}}}}}}
    records.save(cid, identity, key, snapshot, changed=[], fields_digest=fields.digest(fields.effective(cid,sid)),
                 model='user', provenance=proof)
if {mode == 'expiry'!r}:
    cut = {split['saved']['mark']!r}
    store.pins.set_rule(cid, 'characters:mara', 'exclude', 'scene', sid, ttl_posts=2, posts=cut)
    assert 'characters:mara' in store.pins.active(cid, sid, cut+1)['excluded']
    assert 'characters:mara' not in store.pins.active(cid, sid, cut+2)['excluded']
lines = _tracker_lines(cid, sid, _tracker_read(cid, sid), 'characters:mara', frozenset())
print(json.dumps({{'identity':identity,'keys':keys,'lines':str(lines)}}))
""")
        if mode in ("accepted", "unprotected", "proof-at-connect"):
            assert latest in observed["lines"]
        if mode in ("pending", "failed"):
            assert first in observed["lines"]
        inputs = {key: f"{CAMPAIGN}/tracker/{observed['identity']}/{key}.json" for key in observed["keys"]}
        originals = {path: (env.v1 / path).read_bytes() for path in inputs.values() if (env.v1 / path).exists()}
        if mode == "unprotected":
            (env.v1 / REPLAY).unlink()
        env.rescan()
        selection = Selection.proposed(env.manifest)
        if mode != "unprotected":
            choice, = env.plan().review()["replay_candidates"]
            selection = replace(selection, replay_bindings=(choice,))
        env.plan(selection).apply()
        root = env.store.root
        env.v1.rename(tmp_path / "offline")
    secure(root)

    with ExitStack() as stack:
        steps = [say("Mara studies the harbor.") for _ in range(5)]
        if mode == "accepted":
            phone = phone_library(tmp_path / "phone")
            pair_devices(root, phone)
            desktop = stack.enter_context(Device(root, runtime=False))
            server = stack.enter_context(serving(desktop))
            device = stack.enter_context(Device(phone, steps, peers={DESKTOP: server.address}))
            assert device("sync", peer=DESKTOP)["status"] == "synced"
        else:
            device = stack.enter_context(Device(root, steps))
        chat = str(V1_CHAT)
        store = device.api.store
        replay = dispatch_basis(store, V1_CHAT)
        if mode != "unprotected":
            assert replay.qualified and replay.accepted == split["saved"]["mark"]
        history = device("history.page", chat=chat)["posts"]
        waiting = mode in ("waiting", "expiry")
        visible = [row["text"] for row in history if row["text"] in (SPLIT_BEFORE, SPLIT_AFTER)]
        assert visible == ([] if waiting else [SPLIT_BEFORE, SPLIT_AFTER])
        device("continue", chat=chat)
        if mode == "accepted":
            scenario(device, chat)
        device("post", chat=chat, text='"What happens by the water?"')
        args = {"chat": chat, "speakers": [str(MARA)]}
        owner = device.api.owner
        app = AppApi(device.api)
        director = {"chat": chat, "audience": "director"}

        def uses(path):
            row, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})["rows"]
            assert row["sha256"] == sha(originals[path])
            return {use["operation"]: use["status"] for use in row["uses"]}

        current_path = inputs[observed["keys"][-1]]
        first_path = inputs[observed["keys"][0]]
        if mode == "missing-newer":
            identity, _, approved, held = _evidence(store, owner, V1_CHAT.scope, V1_CHAT)
            assert not held
            episode, _ = _read_edition(store, owner, identity, approved, observed["identity"], None)
            witness = SourceRef.parse(episode["rows"][observed["keys"][-1]]["play_witness"])
            store.root.joinpath(*address_parts(witness)).rename(tmp_path / "offline-tracker-witness")
        if waiting:
            assert uses(current_path)["use_tracker_history_in_play"] == "pending"

        expected = (None if mode in ("missing-newer", "expiry") else
                    first if mode in ("waiting", "pending", "failed") else latest)
        current_source = first_path if expected == first else current_path
        assert uses(current_source)["use_tracker_history_in_play"] == ("supported" if expected else "pending")

        def check_custody():
            listed = app.call("tracker_history.list", director)
            key, = [key for key, path in inputs.items() if path == current_source]
            detail = app.call("tracker_history.detail", {**director, "lifetime": listed["lifetime"], "key": key})
            snapshot_value = first if current_source == first_path and split["previous"] else latest
            assert snapshot_value in str(detail["body"])
            downloaded, = [row for row in listed["originals"] if row["path"] == current_source]
            raw = app.call("tracker_history.original", {
                **director, "lifetime": listed["lifetime"], "path": current_source, "sha256": downloaded["sha256"],
            })
            assert b64decode(raw["data"]) == originals[current_source]

        transport = device.table.harness.transport
        if mode == "proof-at-connect":
            chunk, = file_descriptors(replay.response_file, store.check_definition(replay.response_file).envelope)
            path = store.root.joinpath(*address_parts(SourceRef.parse(chunk["ref"])))
            parked = tmp_path / "offline-accepted-response"
            connect = transport.connect

            def withdraw_approved_response(*args, **kwargs):
                connection = connect(*args, **kwargs)
                path.rename(parked)
                return connection

            with monkeypatch.context() as patch:
                patch.setattr(transport, "connect", withdraw_approved_response)
                device("generate", **args)
            call, = device.api.runner.read_scene(V1_CHAT).pending.takes[-1].calls
            assert not transport.sends and call.attempts[-1].outcome == "not_sent"
            assert call.attempts[-1].usage.input_tokens == call.attempts[-1].usage.output_tokens == 0
            assert uses(current_path)["use_tracker_history_in_play"] == "pending"
            check_custody()
            parked.rename(path)
        if mode == "accepted":
            device("generate", chat=chat, speakers=[str(MARA), str(SERAPHINE)], director=True)
            mara, = (body for body in device.prompts() if "You are Mara" in body)
            assert len(transport.sends) == 3
            assert all(latest not in body for body in device.prompts() if body != mara)
        else:
            device("generate", **args)
            mara, = device.prompts()
        assert (first in mara) == (expected == first)
        assert (latest in mara) == (expected == latest)
        if mode == "expiry":
            pending = device.api.runner.read_scene(V1_CHAT).pending
            device("keep", chat=chat, turn=pending.turn_id, take=pending.takes[-1].take)
            device("post", chat=chat, text='"What changes now?"')
            assert uses(first_path)["use_tracker_history_in_play"] == "supported"
            device("generate", **args)
            assert first in device.prompts()[-1] and latest not in device.prompts()[-1]
        check_custody()


@pytest.mark.parametrize("reopened", (False, True), ids=("unresolved", "reopened"))
def test_tracker_snapshot_follows_the_effective_replay_scope(tmp_path, tagged, reopened):
    from dataclasses import replace

    from grimoire.app.appapi import AppApi
    from grimoire.chats.schemas import replay_protected
    from grimoire.core.identity import ChatRef
    from grimoire.import_v1 import Selection
    from grimoire.import_v1.replay_safety import dispatch_basis
    from import_fixtures import ARCHIVE
    from scene_fixtures import MARA, say, secure
    from test_v1_replay_release import SCENE, _released_replay
    from textapi_fixtures import Device
    from v1_fixture import CAMPAIGN, SID

    story = "Mara ties the skiff to the southern pier."
    intent = "Mara intends to leave before the bells."
    env = Env(tmp_path)
    with closing(env.store):
        branch = run_tagged(tagged, env, f"""
import json, sys
from grimoire import store
from grimoire.store.branch import branch_scene
from grimoire.store.tracker import fields, paths, provenance, records
cid = sys.argv[2]
sid = branch_scene(cid, {SID!r}, 1, title='Separate watch')
actor = 'characters:mara'
frozen = {{'version':1,'primary_model':'model-a','profiles':{{}},
           'unprofiled':[[{{'role':'system','content':'Act as Mara.'}},{{'role':'user','content':'Speak.'}}],None]}}
turn = store.responses.new_round(cid, sid, eligible=[{{'ref':actor}}], automatic=False,
                                 post=len(store.scenes.read_scene(cid, sid)['messages']), run_id='synthetic', actor_ref=actor)
rid = store.responses.prepare(cid, sid, turn['id'], actor, 'Mara', frozen)['id']
store.responses.save_variant(cid, sid, rid, {story!r}, 'complete')
store.responses.update_round(cid, sid, turn['id'], status='complete', completed_response=rid)
identity = store.scenes.scene_identity(cid, sid)
key = paths.response_key(rid, store.responses.variants_by_response(cid, sid, token=identity)[rid][0])
proof = provenance.capture(cid, sid, key)
assert proof is not None
snapshot = {{actor:{{'present':True,'fields':{{'intent':{{'value':{intent!r},'aware':[]}}}}}}}}
records.save(cid, identity, key, snapshot, changed=[], fields_digest=fields.digest(fields.effective(cid, sid)),
             model='user', provenance=proof)
print(json.dumps({{'scene':sid, 'lifetime':identity, 'key':key}}))
""")
        _released_replay(tagged, env)
        env.rescan()
        source = f"{CAMPAIGN}/scenes/{branch['scene']}.md"
        first = env.plan().apply().review["mapping"]["scenes"]
        row, = [row for row in first if row["legacy_id"].endswith(source)]
        sibling = ChatRef.parse(row["chat"])
        assert dispatch_basis(env.store, sibling).accepted == 0
        if reopened:
            env.rescan()
            selection = Selection.proposed(env.manifest)
            choice, = [entry for entry in env.plan().review()["replay_candidates"] if entry["scene_path"] == SCENE]
            env.plan(replace(selection, replay_bindings=(choice,))).apply()
        assert replay_protected(env.store.read(sibling).record.schema)
        assert dispatch_basis(env.store, sibling).accepted == (None if reopened else 0)
        env.v1.rename(tmp_path / "offline")
        root = env.store.root
    secure(root)

    with Device(root, [say("Mara waits.")]) as device:
        chat = str(sibling)
        assert (story in str(device("history.page", chat=chat))) is reopened
        device("continue", chat=chat)
        device("post", chat=chat, text='"What happens at the quay?"')
        app = AppApi(device.api)
        path = f"{CAMPAIGN}/tracker/{branch['lifetime']}/{branch['key']}.json"
        row, = app.call("imports.v1_file_coverage", {"archive_id": ARCHIVE, "path": path})["rows"]
        assert {use["operation"]: use["status"] for use in row["uses"]}["use_tracker_history_in_play"] == (
            "supported" if reopened else "pending"
        )
        device("generate", chat=chat, speakers=[str(MARA)])
        request, = device.prompts()
        assert (intent in request) is reopened
        director = {"chat": chat, "audience": "director"}
        listed = app.call("tracker_history.list", director)
        detail = app.call("tracker_history.detail", {
            **director, "lifetime": listed["lifetime"], "key": branch["key"],
        })
        assert intent in str(detail)


@pytest.mark.parametrize("tracker_play_library", ("waiting replay",), indirect=True)
@pytest.mark.parametrize("phase", ("before-request", "at-connect"))
def test_waiting_replay_conflict_preserves_accepted_player_tracker_context(
        tracker_play_library, tmp_path, monkeypatch, phase):
    from base64 import b64decode

    from grimoire.app.appapi import AppApi
    from grimoire.core.identity import SourceRef
    from grimoire.import_v1.replay_safety import dispatch_basis
    from grimoire.import_v1.tracker_history_view import find_history
    from grimoire.peersync import transfer
    from grimoire.scene_material import file_descriptors
    from grimoire.scene_responses.library import pinned_files
    from grimoire.store.layout import address_parts
    from grimoire.sync.turns import open_conflicts
    from scene_fixtures import MARA, V1_CHAT, say
    from test_v1_replay_release import SPLIT_AFTER, SPLIT_BEFORE
    from textapi_fixtures import DESKTOP, Device, pair_devices, phone_library, serving

    root, expected = tracker_play_library
    intent = "The cargo holds blue stones"
    assert intent in str(expected["characters:mara"])
    phone_root = phone_library(tmp_path / "phone")
    pair_devices(root, phone_root)
    with Device(root, runtime=False) as desktop, serving(desktop) as peer:
        with Device(phone_root, [say("Mara listens."), say("Mara considers the tide.")],
                    peers={DESKTOP: peer.address}) as phone:
            assert phone("sync", peer=DESKTOP)["status"] == "synced"
            chat = str(V1_CHAT)
            store = phone.api.store
            replay = dispatch_basis(store, V1_CHAT)
            assert replay.qualified and replay.accepted == expected["waiting_cut"] and replay.response_file is None
            history, current = find_history(store, V1_CHAT)
            candidates = pinned_files(store, history, current.record, phone.api.owner)
            pin, = [pin for path, (pin, _) in candidates.items() if path.endswith("/responses.json")]
            chunk, = file_descriptors(pin, store.check_definition(pin).envelope)
            parts = address_parts(SourceRef.parse(chunk["ref"]))
            path = "/".join(parts)
            local = store.read_exact(path)
            disputed = local + b"  \n"

            app = AppApi(phone.api)
            director = {"chat": chat, "audience": "director"}
            listed = app.call("tracker_history.list", director)
            row, = [row for row in listed["rows"] if row["status"] == "readable"]
            original, = [item for item in listed["originals"] if "/p-" in item["path"]]
            raw_args = {**director, "lifetime": listed["lifetime"], "path": original["path"],
                        "sha256": original["sha256"]}
            detail_args = {**director, "lifetime": listed["lifetime"], "key": row["key"]}
            raw = b64decode(app.call("tracker_history.original", raw_args)["data"])
            phone("continue", chat=chat)
            phone("post", chat=chat, text='"What do you make of the harbor?"')
            args = {"chat": chat, "speakers": [str(MARA)]}
            assert _reviewed_tracker_uses(phone.api) == "supported"
            phone("generate", **args)
            prompt, = phone.prompts()
            assert intent in prompt and SPLIT_BEFORE not in prompt and SPLIT_AFTER not in prompt

            pending = phone.api.runner.read_scene(V1_CHAT).pending
            phone("keep", chat=chat, turn=pending.turn_id, take=pending.takes[-1].take)
            phone("post", chat=chat, text='"What should we do now?"')
            root.joinpath(*parts).write_bytes(disputed)

            def hold_waiting_response():
                report = transfer(store, phone.api.authority, DESKTOP, peer.address)
                assert report.status == "conflicts" and any(item.path == path for item in report.conflicts)
                kept, complete = open_conflicts(store, path, (path,), require_kept=True)
                assert complete and disputed in kept[path]
                assert store.read_exact(path) == local
                assert dispatch_basis(store, V1_CHAT) == replay
                assert intent in str(app.call("tracker_history.detail", detail_args)["body"])
                assert b64decode(app.call("tracker_history.original", raw_args)["data"]) == raw

            transport = phone.table.harness.transport
            if phase == "before-request":
                hold_waiting_response()
                assert _reviewed_tracker_uses(phone.api) == "supported"
                phone("generate", **args)
            else:
                connect = transport.connect

                def connect_with_conflict(*args):
                    connection = connect(*args)
                    hold_waiting_response()
                    return connection

                with monkeypatch.context() as patch:
                    patch.setattr(transport, "connect", connect_with_conflict)
                    phone("generate", **args)

            assert len(transport.sends) == 2
            assert _reviewed_tracker_uses(phone.api) == "supported"
            prompt = phone.prompts()[-1]
            assert intent in prompt and SPLIT_BEFORE not in prompt and SPLIT_AFTER not in prompt


@pytest.mark.parametrize("change", ("removed", "same-id-edit", "decision-unavailable", "unchanged"))
def test_tracker_saved_decision_is_rechecked_at_connection(tracker_play_library, tmp_path, monkeypatch, change):
    from dataclasses import replace

    from grimoire.decisionstore.library import ledger_for
    from grimoire.store.layout import ledger_parts
    from grimoire.textapi import ApiRefused
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_play_decisions import tactics
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    replies = [say("Mara watches the boats."), say("Seraphine looks up."),
               say("Seraphine checks the shore."), say("Seraphine waits for the tide.")]
    with Device(root, replies) as device:
        chat = str(V1_CHAT)
        runner = device.api.runner
        device("continue", chat=chat)
        device("post", chat=chat, text="How does the cargo look?")
        agenda = tactics(MARA)
        runner.set_agendas([agenda])
        device("generate", chat=chat, speakers=[str(MARA)])
        turn = runner.read_scene(V1_CHAT).pending.ref
        saved = runner.decisions.get(turn, MARA).record
        assert saved.method == "policy"
        assert "The cargo holds blue stones" in device.prompts()[0]
        assert _reviewed_tracker_uses(device.api) == "supported"

        name = ledger_for(V1_CHAT.campaign_id)
        batch, = device.api.store.read_ledger(name).batches
        physical = root.joinpath(*ledger_parts(name, batch.seq))
        parked = tmp_path / "parked-decision"
        if change == "removed":
            updated = []
        elif change == "same-id-edit":
            goal = replace(agenda.goals[0], aim="Find another course")
            updated = [replace(agenda, goals=(goal,))]
        else:
            updated = [replace(agenda)]
        transport = device.table.harness.transport
        connect = transport.connect

        def revise_at_connection(*args, **kwargs):
            connection = connect(*args, **kwargs)
            if change == "decision-unavailable":
                physical.rename(parked)
                assert not device.api.store.read_ledger(name).entries
            else:
                runner.set_agendas(updated)
            return connection

        args = {"chat": chat, "speakers": [str(SERAPHINE)]}
        with monkeypatch.context() as patch:
            patch.setattr(transport, "connect", revise_at_connection)
            device("generate", **args)
        assert len(transport.connects) == 2
        assert runner.decisions.get(turn, MARA).record == saved
        if change != "unchanged":
            call, = runner.read_scene(V1_CHAT).pending.takes[-1].calls
            assert call.reason == "tracker_changed" and call.attempts[-1].outcome == "not_sent"
            assert call.attempts[-1].usage.input_tokens == call.attempts[-1].usage.output_tokens == 0
            assert len(transport.sends) == 1
            if change == "decision-unavailable":
                assert _reviewed_tracker_uses(device.api) == "pending"
                device("generate", **args)
                assert len(transport.connects) == 3 and len(transport.sends) == 1
                retry, = runner.read_scene(V1_CHAT).pending.takes[-1].calls
                assert retry.reason == "tracker_changed" and retry.attempts[-1].outcome == "not_sent"
                assert retry.attempts[-1].usage.input_tokens == retry.attempts[-1].usage.output_tokens == 0
                parked.rename(physical)
                assert device.api.store.read_ledger(name).batches == (batch,)
            else:
                assert _reviewed_tracker_uses(device.api) == "pending"
                with pytest.raises(ApiRefused) as refused:
                    device("generate", **args)
                assert refused.value.reason == "agenda_changed"
                assert len(transport.connects) == 2
                assert runner.decisions.get(turn, MARA).record == saved
                runner.set_agendas([agenda])
            assert _reviewed_tracker_uses(device.api) == "supported"
            device("generate", **args)
        assert len(transport.sends) == 2
        assert "A brass key is sewn into the coat" in device.prompts()[-1]
        assert runner.decisions.get(turn, MARA).record == saved




@pytest.mark.parametrize("case", (
    "cold-narrowed", "cold-same-actor", "cold-after-later-failure", "no-intention", "failed-intention",
))
def test_cold_tracker_requires_the_decision_used_by_a_played_native_take(tracker_play_library, tmp_path, case):
    from dataclasses import replace

    from grimoire.core.inference import InferenceStage
    from grimoire.decisionstore.library import ledger_for
    from grimoire.store.layout import ledger_parts
    from grimoire.testing.providers import ConnectFail
    from grimoire.textapi import ApiRefused
    from scene_fixtures import MARA, SERAPHINE, V1_CHAT, say
    from test_play_decisions import tactics
    from test_v1_play_state_wire import scenario
    from textapi_fixtures import Device

    root, _ = tracker_play_library
    chat = str(V1_CHAT)
    mara = {"chat": chat, "speakers": [str(MARA)]}
    seraphine = {"chat": chat, "speakers": [str(SERAPHINE)]}
    agenda = tactics(MARA)
    prior_played_decision = case.startswith("cold-")
    name = ledger_for(V1_CHAT.campaign_id)
    steps = [ConnectFail("timeout")] if case == "failed-intention" else [say("Mara watches the boats.")]
    if case == "cold-after-later-failure":
        steps.append(ConnectFail("timeout"))
    with Device(root, steps) as first:
        first("continue", chat=chat)
        scenario(first, chat)
        first("post", chat=chat, text="How does the cargo look?")
        runner = first.api.runner
        runner.policy = replace(runner.policy, max_attempts_per_call=1)
        if case != "no-intention":
            runner.set_agendas([agenda])
        initial = {"chat": chat, "speakers": [str(MARA), str(SERAPHINE)]} if case == "cold-after-later-failure" else mara
        first("generate", **initial)
        before = runner.read_scene(V1_CHAT).pending
        completed, = before.takes
        accepted = [call.actor_id for call in completed.calls
                    if call.stage is InferenceStage.NPC_GENERATION and call.status == "accepted"]
        assert accepted == ([] if case == "failed-intention" else [MARA.instance_id])
        assert [line.actor for line in completed.lines] == ([] if case == "failed-intention" else [MARA])
        if case in ("failed-intention", "cold-after-later-failure"):
            assert completed.outcome == "halted"
        assert [intent.actor for intent in before.intentions] == ([] if case == "no-intention" else [MARA])
        ledger = first.api.store.read_ledger(name)
        if case == "no-intention":
            assert not ledger.entries
        else:
            stored = runner.decisions.get(before.ref, MARA).record
            assert stored.method == "policy"
            batch, = ledger.batches
            batch_path = root.joinpath(*ledger_parts(name, batch.seq))
            exact_batch = batch_path.read_bytes()

    if prior_played_decision:
        with Device(root, [say("Seraphine waits.")]) as intact:
            assert intact.api.runner.read_scene(V1_CHAT).pending == before
            assert _reviewed_tracker_uses(intact.api) == "pending"
            with pytest.raises(ApiRefused) as refused:
                intact("generate", **seraphine)
            assert refused.value.reason == "agenda_changed"
            assert not intact.table.harness.transport.connects

    if case != "no-intention":
        parked = tmp_path / "offline-native-choice"
        batch_path.rename(parked)
    with Device(root, [say("Seraphine looks at the boats."), say("The tide is coming in.")]) as cold:
        runner = cold.api.runner
        transport = cold.table.harness.transport
        assert runner.read_scene(V1_CHAT).pending == before
        assert not cold.api.store.read_ledger(name).entries
        if case == "cold-same-actor":
            runner.set_agendas([agenda])
            with pytest.raises(ApiRefused) as refused:
                cold("generate", **mara)
            assert refused.value.reason == "decision_changed"
            assert not transport.connects and not transport.sends
            assert runner.read_scene(V1_CHAT).pending == before
        elif prior_played_decision:
            cold("generate", **seraphine)
            attempted, = runner.read_scene(V1_CHAT).pending.takes[-1].calls
            assert attempted.reason == "tracker_changed" and attempted.attempts[-1].outcome == "not_sent"
            assert attempted.attempts[-1].usage.input_tokens == attempted.attempts[-1].usage.output_tokens == 0
            assert not transport.sends
        else:
            assert _reviewed_tracker_uses(cold.api) == "supported"
            cold("generate", **seraphine)
            wire, = cold.prompts()
            assert "A brass key is sewn into the coat" in wire
        if prior_played_decision:
            assert not cold.api.store.read_ledger(name).entries
            assert _reviewed_tracker_uses(cold.api) == "pending"
            cold("generate", chat=chat, speakers=[], director=True)
            director, = cold.prompts()
            assert "A brass key is sewn into the coat" not in director
            assert "The cargo holds blue stones" not in director

    if prior_played_decision:
        parked.rename(batch_path)
        with Device(root, [say("Mara watches the harbor.")]) as recovered:
            runner = recovered.api.runner
            runner.set_agendas([agenda])
            assert _reviewed_tracker_uses(recovered.api) == "supported"
            recovered("generate", **mara)
            wire, = recovered.prompts()
            assert "The cargo holds blue stones" in wire
            assert runner.decisions.get(before.ref, MARA).record == stored
            assert batch_path.read_bytes() == exact_batch
            assert recovered.api.store.read_ledger(name).batches == (batch,)
