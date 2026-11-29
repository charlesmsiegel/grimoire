# Tactical encounters

Sprint 090 adds a recoverable encounter to an existing world-optional or world-bound chat. The reference module defines the allowed actions. The encounter records turn order and tactical posture, while the chat supplies qualified participants and live control. A saved turn and its recorded result stay attached to the original encounter.

## Arena Skirmish reference module

Select `builtin:grimoire/ruleset/arena-skirmish@r1`. The director supplies the initiative order when opening an encounter. Play goes around that order once per round. The module supports two to four participants, exactly one of whom is controlled by the admitted owner in the table role. The director controls the other participants.

- `press` targets another upright participant. The acting participant must also be upright. A balance check at difficulty 11 uses the existing D20 arithmetic. A success commits the target's prone posture. A failure consumes the slot. [Recorded-roll arithmetic](ROLLS.md)
- `rise` clears the current actor's prone posture. `wait` explicitly passes the slot.
- `offer_surrender` uses the current slot and names a participant in the opposite role. The recipient can `accept_surrender` or `decline_surrender` while the encounter waits for the answer. Acceptance ends the encounter. Declining resumes the next scheduled slot.
- `abort` closes the encounter under director authority and preserves its committed history.

The scope is tactical posture within this encounter. Authored combat modules, advanced movement, cover, reactions, persistent injuries, alternative encounter branches, model narration, and browser controls remain future milestones.

## App operations

All four operations take the qualified `chat` and an explicit `audience` of `table` or `director`. An admitted owner acts for their table participant through the table role and for director-controlled participants through the director role.

| Operation | Additional fields and behavior |
|---|---|
| `encounter.inspect` | Returns the current native chat `etag`, module, seats, round, next actor, posture, pending surrender and committed receipts. An empty chat returns `encounter: null`. |
| `encounter.start` | Director supplies `module`, ordered `participants`, an `operation` ID and `expected` chat etag. One retained encounter is supported per chat. |
| `encounter.act` | Supply `actor`, `kind`, `operation`, reviewed `expected` etag, and `target` for `press` or `offer_surrender`. The committed decision returns a `receipt`. |
| `encounter.abort` | Director supplies `operation` and reviewed `expected` etag. The encounter remains available for inspection after closure. |

An operation ID is a 1–64 character lowercase identifier. A fresh write needs the reviewed etag. An exact retry returns the durable receipt after checking the applicable live authority and stage, with no new draw or effect. A known operation ID paired with different decision data refuses. The app draws the die after validating the action, the largest prospective native write, and the live write grant. The face, outcome, posture and turn progression become visible when the native chat commit succeeds.

## Scene eligibility and native records

Start with an empty chat or a readable active narrative line whose turns are all closed. An open turn anywhere on that line, a paused scene, a changed line, a held turn or an unresolved fork blocks tactical play. Live control and presence are checked on each action. An encounter opened against an explicit physical stage requires that mode across a reopen. Participants must have established visibility from the table seat. If the line or stage changes, director inspection and explicit abort remain available on the readable, conflict-free chat record.

The optional `tactical_encounter` member uses `grimoire.encounter/0` in the native chat payload. It stores the exact chat owner of the record, the module, the opening roster and stage mode, the active line digest, and ordered decisions with their authenticated provenance and any raw die face. Replay derives the current turn, result, posture and pending offer. Copies create a separate chat without copying playable encounter authority. Older readers that preserve opaque chat fields can retain the extension. An unknown occupied value or malformed recognized record prevents overwrite. Held chat versions use the ordinary native keep-both rule.

The native transaction journals the whole encounter update with one chat etag. Receipt count and native byte capacity reserve an authorized closing path, including a response to a pending offer. A retry after a lost response reads back the saved result. The tactical record does not generate prose, alter previous narrative turns or publish world facts.

The [native scenario](../backend/tests/test_encounterstore_scenarios.py) completes two rounds with three actors, reopens mid-encounter, handles posture and surrender, and verifies that the chat write preserves source, actor and narrative records.
