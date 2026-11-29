"""089's native, mechanics-free learning decision through the admitted app API."""

from dataclasses import replace

import pytest

import party_fixtures
from chat_fixtures import chat_library
from party_fixtures import C, GRUB, MARA, SNIK, SPECIES
from scene_fixtures import ANA, secure
from store_helpers import OWNER
from sync_helpers import handles, make_pair, put as sync_put
from textapi_fixtures import Device

from grimoire.app.appapi import AppApi
from grimoire.chats import Launch
from grimoire.core import DIRECTOR
from grimoire.core.abilities import Abilities, Ability, Effect
from grimoire.core.ability_use import AbilityAttempt, assess_attempt
from grimoire.core.entity_codec import (
    ENTITY_SCHEMA, GROWTH_SCHEMA, ability_from_payload, definition_to_payload, instance_from_payload, instance_to_payload,
)
from grimoire.core.facets import FacetBundle, FacetSet
from grimoire.core.identity import InstanceRef, ScopeRef
from grimoire.effective import chat_snapshot
from grimoire.ledgers import ControlChange
from grimoire.scene import Post, TurnRecord
from grimoire.store import LibraryStore
from grimoire.store import jsonfmt
from grimoire.store.layout import address_parts
from grimoire.sync import sync
from grimoire.testing.fileops import snapshot
from grimoire.textapi import ApiRefused


def ability(key):
    return {"id": key, "name": key.capitalize(),
            "effects": [{"id": "act", "text": f"Use {key}", "tags": [key]}]}


def definition(revision, powers):
    traits = tuple(SPECIES.traits)
    if powers:
        traits += (Abilities(tuple(Ability(key, key.capitalize(), (Effect("act", f"Use {key}", {key}),))
                                   for key in powers)),)
    return replace(SPECIES, ref=SPECIES.ref.at(revision), traits=FacetSet(traits))


def new_chat(chats, *actors, source=SPECIES.ref.unpinned()):
    return chats.start_chat(Launch("premise", premise="A quiet camp"), scope=ScopeRef(C), follow=True,
                            actors=[(source, actor) for actor in actors]).commit().chat


@pytest.fixture
def campaign(tmp_path, monkeypatch):
    def start(*, common=("tracking",)):
        root = tmp_path / "growth"
        with monkeypatch.context() as fixtures:
            fixtures.setattr(party_fixtures, "SPECIES", definition("r1", common))
            with LibraryStore.create(root) as store:
                party_fixtures.seed(store)
                chat = new_chat(chat_library(store), SNIK, GRUB)
        secure(root)
        with Device(root, runtime=False) as device:
            for actor, principal in ((SNIK, OWNER), (GRUB, DIRECTOR)):
                device.api.runner.sovereignty.record(C, ControlChange(C, actor.instance_id, principal),
                                                     device.api.owner_handle)
        return root, chat
    return start


def subject(chat, actor=SNIK, audience="table"):
    return {"chat": str(chat), "actor": str(actor), "audience": audience}


def request(api, selection, key, history="Practiced beside the camp."):
    reviewed = api.call("growth.inspect", selection)
    return {**selection, "expected": reviewed["etag"], "basis": reviewed["basis"],
            "ability": ability(key), "history": history}


def power_ids(state):
    return {item["id"] for item in state["abilities"]}


def refusal(api, op, args, reason):
    with pytest.raises(ApiRefused) as caught:
        api.call(op, args)
    assert caught.value.reason == reason


def put(device, envelope, expected):
    txn = device.api.store.transaction()
    txn.put(envelope, expected)
    txn.commit(device.api.owner_handle)


def authored_revision(device, revision, *powers, follow=False):
    store = device.api.store
    authored = definition(revision, powers)
    old = store.read(SPECIES.ref)
    put(device, replace(old.envelope, address=authored.ref, payload=definition_to_payload(authored)), None)
    if follow:
        source = store.read_source(SPECIES.ref.source)
        put(device, replace(source.manifest, heads={"species/goblin": revision}), source.etag)
    return authored.ref


def test_two_creatures_learn_independently_and_keep_the_same_source_and_history(campaign):
    root, chat = campaign()
    first, other = subject(chat), subject(chat, GRUB, "director")
    with Device(root) as device:
        api = AppApi(device.api)
        post = Post(OWNER, SNIK, "action", "I follow the hoofprints.", (SNIK, GRUB))
        device.api.runner.scenes.write(TurnRecord(chat, 1, "post", post), None)
        assert chat_snapshot(device.api.store.load(), chat).scope.world is None
        reviewed = api.call("growth.inspect", first)
        assert power_ids(reviewed) == {"tracking"}
        assert reviewed["learned"] == []
        before = snapshot(root)
        recorded = api.call("growth.learn", request(api, first, "knots", "Twisted a length of rope."))
        assert recorded["status"] == "learned"
        assert recorded["etag"] == device.api.store.read(SNIK).etag
        assert power_ids(recorded) == {"tracking", "knots"}
        after = snapshot(root)
        actor_path = "/".join(address_parts(SNIK))
        assert {path for path in before if before[path] != after.get(path)} == {actor_path}
        assert not {path for path in after.keys() - before.keys() if not path.startswith("authority/")}
        assert power_ids(api.call("growth.inspect", other)) == {"tracking"}
        api.call("growth.learn", request(api, other, "signals", "Learned the lookout's signal."))
        assert device.prompts() == []

    with Device(root, runtime=False) as reopened:
        api = AppApi(reopened.api)
        captured = chat_snapshot(reopened.api.store.load(), chat)
        scene = reopened.api.runner.read_scene(chat)
        assert scene.controller(SNIK) == OWNER and scene.controller(GRUB) == DIRECTOR
        assert scene.turns.last.record.post == post
        for actor, selection, key, history in ((SNIK, first, "knots", "Twisted a length of rope."),
                                                (GRUB, other, "signals", "Learned the lookout's signal.")):
            state = api.call("growth.inspect", selection)
            assert power_ids(state) == {"tracking", key}
            assert state["learned"][0]["history"] == history
            assert state["learned"][0]["chat"] == str(chat)
            effective = captured.snapshot.entity(actor)
            attempt = AbilityAttempt("learned-test", actor, key, {key}, "test", effect_id="act")
            assert effective.ref == actor
            assert assess_attempt(attempt, effective).classification == "known_capability"


def test_retry_observes_durable_learning_after_a_compatible_source_change(campaign):
    root, chat = campaign(common=())
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        first = subject(chat)
        old = request(api, first, "knots")
        api.call("growth.learn", old)
        authored_revision(device, "r2", "tracking", follow=True)
        before_retry = snapshot(root)
        again = api.call("growth.learn", old)
        assert again["status"] == "already_learned"
        assert power_ids(again) == {"knots", "tracking"}
        assert snapshot(root) == before_retry
        refusal(api, "growth.learn", {**old, "history": "Something else"}, "duplicate_ability")
        refusal(api, "growth.learn", {**old, "ability": ability("signals")}, "changed")
        assert snapshot(root) == before_retry

        alternate = new_chat(device.api.chats, SNIK)
        from_elsewhere = request(api, subject(alternate), "knots")
        refusal(api, "growth.learn", from_elsewhere, "duplicate_ability")
        device.api.runner.sovereignty.record(C, ControlChange(C, SNIK.instance_id, DIRECTOR), device.api.owner_handle)
        different_role = request(api, subject(chat, SNIK, "director"), "knots")
        before = snapshot(root)
        refusal(api, "growth.learn", different_role, "duplicate_ability")
        assert snapshot(root) == before


def test_only_the_current_controller_can_read_or_grant_learning(campaign):
    root, chat = campaign()
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        ready = request(api, subject(chat), "knots")
        for actor, audience, reason in ((GRUB, "table", "not_authorized"),
                                         (SNIK, "director", "not_authorized"),
                                         (MARA, "table", "not_present"),
                                         (InstanceRef("other", "creature", SNIK.instance_id), "table", "invalid_field")):
            selection = subject(chat, actor, audience)
            refusal(api, "growth.inspect", selection, reason)
            refusal(api, "growth.learn", {**ready, **selection}, reason)
        device.api.runner.sovereignty.record(C, ControlChange(C, SNIK.instance_id, ANA), device.api.owner_handle)
        before = snapshot(root)
        refusal(api, "growth.learn", ready, "not_authorized")
        refusal(api, "growth.inspect", subject(chat, SNIK, "director"), "not_authorized")
        assert snapshot(root) == before


def test_occupied_legacy_data_and_invalid_or_stale_grants_stay_unchanged(campaign):
    root, chat = campaign()
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        ready = request(api, subject(chat), "knots")
        before = snapshot(root)
        for change, reason in (({"history": " "}, "invalid_field"),
                               ({"history": "x" * 4001}, "invalid_field"),
                               ({"ability": {"id": "bad"}}, "invalid_field"),
                               ({"ability": ability("tracking")}, "duplicate_ability")):
            refusal(api, "growth.learn", {**ready, **change}, reason)
        assert snapshot(root) == before

        stored = device.api.store.read(SNIK)
        put(device, replace(stored.envelope, payload={**stored.envelope.payload, "other": {"value": 2}}),
            stored.etag)
        refusal(api, "growth.learn", ready, "changed")
        authored_revision(device, "r2", "new-tracking", follow=True)
        refreshed = request(api, subject(chat), "knots")
        authored_revision(device, "r3", "tracking", follow=True)
        refusal(api, "growth.learn", refreshed, "changed")

        occupied = device.api.store.read(SNIK)
        extra = {"unrelated": [1, 2]}
        put(device, replace(occupied.envelope, payload={**occupied.envelope.payload, "personal_growth": extra}),
            occupied.etag)
        ready = request(api, subject(chat), "knots")
        before = snapshot(root)
        refusal(api, "growth.learn", ready, "growth_slot_occupied")
        assert snapshot(root) == before


def test_alternate_pin_and_unreadable_chat_cannot_hide_a_conflicting_ability(campaign):
    root, chat = campaign()
    with Device(root, runtime=False) as device:
        store = device.api.store
        api = AppApi(device.api)
        second_pin = authored_revision(device, "r2", "tracking", "knots")
        alternate = new_chat(device.api.chats, SNIK, source=second_pin)
        assert chat_snapshot(store.load(), alternate).snapshot.entity(SNIK).resolved_source == second_pin
        ready = request(api, subject(chat), "knots")
        before = snapshot(root)
        refusal(api, "growth.learn", ready, "duplicate_ability")
        assert snapshot(root) == before

        stored = store.read(alternate)
        put(device, replace(stored.record, schema="grimoire.chat/999"), stored.etag)
        before = snapshot(root)
        refusal(api, "growth.learn", ready, "chats_unreadable")
        assert snapshot(root) == before


def test_later_source_collision_remains_an_explicit_conflict(campaign):
    root, chat = campaign()
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        first = subject(chat)
        old = request(api, first, "knots")
        api.call("growth.learn", old)
        authored_revision(device, "r2", "tracking", "knots", follow=True)
        before = snapshot(root)
        refusal(api, "growth.inspect", first, "growth_conflict")
        refusal(api, "growth.learn", old, "growth_conflict")
        assert snapshot(root) == before


def test_learning_uses_the_local_ability_replacement_and_keeps_its_extras(campaign):
    root, chat = campaign()
    with Device(root, runtime=False) as device:
        store = device.api.store
        original = store.read(SNIK)
        instance = instance_from_payload(SNIK, ENTITY_SCHEMA, original.envelope.payload)
        local = Abilities((ability_from_payload(ability("glide")),), extras={"opaque-local": {"keep": True}})
        revised = replace(instance, replaced=FacetBundle((local,)))
        put(device, replace(original.envelope, payload=instance_to_payload(revised)), original.etag)
        api = AppApi(device.api)
        first = subject(chat)
        before = snapshot(root)
        refusal(api, "growth.learn", request(api, first, "glide"), "duplicate_ability")
        assert snapshot(root) == before
        result = api.call("growth.learn", request(api, first, "knots"))
        assert power_ids(result) == {"glide", "knots"}
        resolved = chat_snapshot(store.load(), chat).snapshot.entity(SNIK).facets.get(Abilities)
        assert resolved.extras == local.extras


def test_basis_can_cover_multiple_bindings_larger_than_one_record(campaign, monkeypatch):
    root, chat = campaign()
    with Device(root, runtime=False) as device:
        store = device.api.store
        source = definition("r2", ("tracking",))
        payload = definition_to_payload(source)
        powers = next(facet for facet in payload["traits"] if facet["facet"] == "abilities")
        powers["abilities"][0]["opaque-author-metadata"] = "x" * 3500
        old = store.read(SPECIES.ref)
        put(device, replace(old.envelope, address=source.ref, payload=payload), None)
        manifest = store.read_source(source.ref.source)
        put(device, replace(manifest.manifest, heads={"species/goblin": "r2"}), manifest.etag)
        new_chat(device.api.chats, SNIK)

        # Each native file fits. The same authored metadata represented in two complete frames does not.
        limit = 6000
        assert len(store.read_exact("/".join(address_parts(source.ref)))) < limit
        monkeypatch.setattr(jsonfmt, "MAX_FILE_BYTES", limit)
        api = AppApi(device.api)
        grant = request(api, subject(chat), "knots")
        assert api.call("growth.learn", grant)["status"] == "learned"
        assert api.call("growth.learn", grant)["status"] == "already_learned"


@pytest.mark.parametrize("invalid_entry", (
    {"chat": "campaign:another#chat/example"}, {"by": "director"}, {"by": "app:decision"}, {"by": "human:"},
))
def test_malformed_versioned_learning_is_kept_without_publishing_anything(campaign, invalid_entry):
    root, chat = campaign()
    with Device(root, runtime=False) as device:
        api = AppApi(device.api)
        ready = request(api, subject(chat), "knots")
        current = device.api.store.read(SNIK)
        wrong = {"schema": GROWTH_SCHEMA, "learned": [
            {"ability": ability("signals"), "history": "Practiced.", "by": OWNER, "audience": "table",
             "chat": str(chat), **invalid_entry}]}
        put(device, replace(current.envelope, payload={**current.envelope.payload, "personal_growth": wrong}),
            current.etag)
        before = snapshot(root)
        refusal(api, "growth.inspect", subject(chat), "growth_unreadable")
        refusal(api, "growth.learn", ready, "growth_unreadable")
        assert snapshot(root) == before


@pytest.mark.parametrize("existing", ({"future": ["note"]}, {"schema": "grimoire.growth/999", "learned": []}))
def test_older_and_future_occupied_payloads_survive_ordinary_instance_round_trips(existing):
    previous = {"local_name": "Snik", "personal_growth": existing, "a-note": {"keep": True}}
    instance = instance_from_payload(SNIK, ENTITY_SCHEMA, previous)
    assert instance.learned == ()
    assert instance_to_payload(instance) == previous


@pytest.mark.parametrize(("hold_chat", "reason"), ((True, "chat_conflict"), (False, "actor_conflict")))
def test_real_keep_both_refuses_learning_with_both_versions_preserved(tmp_path, hold_chat, reason):
    desktop, phone = make_pair(tmp_path)
    root = desktop.root
    try:
        party_fixtures.seed(desktop)
        chats = chat_library(desktop)
        chat = new_chat(chats, SNIK)
        other = new_chat(chats, GRUB)
        target = other if hold_chat else SNIK
        alternate = definition("r2", ("knots",))
        if hold_chat:
            old = desktop.read(SPECIES.ref)
            sync_put(desktop, replace(old.envelope, address=alternate.ref, payload=definition_to_payload(alternate)), None)
        pair = handles()
        sync(desktop, phone, pair)
        if hold_chat:
            phone_chats = chat_library(phone)
            phone_chats.attach_source(other, alternate.ref, "actor", actor=SNIK,
                                      expected=phone_chats.open_chat(other).etag).commit()
            assert chat_snapshot(phone.load(), other).snapshot.entity(SNIK).resolved_source == alternate.ref
        for store, note in ((desktop, "mine"), (phone, "theirs")):
            stored = store.read(target)
            record = stored.record if hold_chat else stored.envelope
            sync_put(store, replace(record, payload={**record.payload, "synthetic_note": note}), stored.etag)
        report = sync(desktop, phone, pair)
        assert report.conflict("/".join(address_parts(target))) is not None
    finally:
        desktop.close()
        phone.close()
    secure(root)
    with Device(root, runtime=False) as device:
        device.api.runner.sovereignty.record(C, ControlChange(C, SNIK.instance_id, OWNER), device.api.owner_handle)
        api = AppApi(device.api)
        held = device.api.store.conflicts()
        assert held
        before = snapshot(root)
        refusal(api, "growth.inspect", subject(chat), reason)
        refusal(api, "growth.learn", {**subject(chat), "expected": "sha256:" + "0" * 64,
                                      "basis": "sha256:" + "0" * 64,
                                      "ability": ability("knots"), "history": "Practiced."}, reason)
        assert snapshot(root) == before
        assert device.api.store.conflicts() == held
