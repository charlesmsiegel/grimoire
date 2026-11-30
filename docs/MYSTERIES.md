# Fixed-answer mysteries

Sprint 092 supports a solo fixed-answer case in an existing chat through the local app API. The [ferry-ledger scenario](../backend/tests/test_mysterystore_scenarios.py) solves the same theft by investigating keys, inspecting physical traces, or comparing logs. It also follows a suspect outside those suggestions and finishes the proof after reopening the library.

## Author a case

Use the native [events and evidence service](EVIDENCE.md) to commit the incident and its traces under the exact chat before sealing. The incident event names one culprit as its sole participant. Its native moment is one of the case's declared windows. Keep the incident, motives and traces in objective records. A case accepts standalone 020 authored events with no table disclosure and no same-address 021 accepted effect, including a revoked one. Review the exact native bytes and pin each addressed event's etag.

The case submission contains these fields.

| Field | Shape |
| --- | --- |
| `title` | Public briefing title, up to 160 characters. |
| `suspects` | Two to six distinct director-controlled instance refs of the chat's campaign. An offstage candidate can remain in this list. |
| `windows` | Two to six `{id, sequence}` objects, ordered by increasing native sequence. IDs are distinct lowercase ID segments up to 48 characters. |
| `incident` | `{event, etag}` with the exact qualified native event ref and its reviewed byte revision. |
| `clues` | Each `{selector, source, observation, possible}` has a separate source event pin, a neutral description up to 1,000 characters, and a proper, nonempty subset of public `{suspect, window}` pairs that includes the fixed answer. |
| `approaches` | Exactly three `{label, selectors}` objects, each naming two distinct selectors. The six selectors refer to different source events. Neither clue in a suggested approach suffices alone, and their intersection must determine the incident. |

A selector is `{method, subject}`. Methods are `ask`, `inspect`, and `compare`. The subject is an exact public suspect instance. The director can author selectors beyond the public suggestions. Every authored selector must be reachable from the only live player-controlled actor at seal. In an explicitly staged scene, each subject must be visible through established staging. The author chooses which objective traces justify each proposed restriction. A witness's claim remains a report, and an unverified assertion cannot support a deduction.

## Local app API

Each request uses the same authenticated `POST /api/<op>` path as other app operations. Pass the exact qualified `chat` in all requests. Director and table functions use the admitted native library owner. Table functions additionally verify the exact current `actor` and their live control. Ordinary scene responses and navigation omit the case extension.

| Operation | Other request fields | Result |
| --- | --- | --- |
| `mystery.inspect` | `audience: "director"` | `{etag, sealed}` for native revision review. |
| `mystery.seal` | `audience: "director"`, `expected`, `case` | `{etag, sealed: true}` after a native CAS write. An identical retry returns the current revision without another write. |
| `mystery.inspect` | `audience: "table"`, `actor` | `{mystery: null}` or a briefing with `title`, `suspects`, ordered window IDs, `approaches` and the actor's `observations`. |
| `mystery.investigate` | `audience: "table"`, `actor`, `method`, `subject` | `{status: "observed", observation}` with the observation's `id`, `content` and `possible` pairs, or `{status: "no_evidence"}` for an accessible selector that matches no clue. |
| `mystery.deduce` | `audience: "table"`, `actor`, `suspect`, `window`, `receipts` | `{status, receipts}` with `inconclusive` for insufficient evidence, `contradicted` when one remaining pair conflicts with the proposed pair, or `supported` for a supported match. Receipts must be distinct and held by this actor. |

The actor can follow selectors in any order. The table response contains only their own recorded observations and what those observations permit. An unsupported guess never changes an event or produces a clue. A verdict is read-only. The app does not write narration, beliefs, effects, witness statements or world state through these operations.

## Native continuity

The optional `sealed_mystery` member in the chat payload uses `grimoire.mystery/0`. It holds the exact chat address, the reviewed submission, the seal-time staging mode and a private nonce for stable receipt identity. The fixed answer comes from the pinned native incident. The table uses the same implicit or explicit staging mode as at seal, so a restart without the explicit stage source cannot broaden visibility. Unresolved chat or knowledge versions, an unreadable scene or source, a changed pin or a later table disclosure hold case play.

An actual discovery appends a confirmed native `Perception` and its 020 batch. It uses the campaign's next sequence when the resulting observation fits 020's append range. If an independent turn effect is beyond that range, the private observation advances the evidence ledger one step. Replaying the same clue for the same actor returns the existing logical receipt. Paired devices use distinct native perception IDs for independent offline discoveries and project the merged observations as one clue. The receipt stays stable after ordinary reopening or device identification. Case storage and receipts follow the existing library backup and sync paths. Ordinary chat edits preserve the extension. A new copy has no playable case or inherited receipts. Existing case-free chats need no migration.

This slice provides authored structured questions, immutable fixed answers, and a headless interface. Model interpretation of open questions, deliberately ambiguous cases, story effects from verdicts, and dedicated UI remain later work.
