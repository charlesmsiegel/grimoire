# Roadmap implementation audit

**Historical snapshot:** [`b54b2bd898752684a2ad00b9fd7f1f02ff544326`](https://github.com/charlesmsiegel/grimoire/commit/b54b2bd898752684a2ad00b9fd7f1f02ff544326), branch `v2`, refreshed 2026-11-20. **62/119 scheduled slices; 4/12 scoped waves** (1, 3, 4, 5).

**Current reconciliation:** landed base [`0f7adcfb6d3e04401284f682773f07a6f5467bc5`](https://github.com/charlesmsiegel/grimoire/commit/0f7adcfb6d3e04401284f682773f07a6f5467bc5) supports **65/119 scheduled slices** after recognizing 047, 050 and 112. The additional 049/054 proofs in [PR #696](https://github.com/charlesmsiegel/grimoire/pull/696) bring this candidate’s rows to **67/119**; 056's shared-bestiary proof and 064's scenario preparation bring them to **69/119**; 053's consolidation and 063's delayed-rumor proofs bring them to **71/119**, and the 070, 067, 072, 061 and 058 proofs to **76/119**. Later proofs and 015's measured V0.2.1 baseline (2026-11-20) bring the rows to **80/119**, and the 073, 074, 077, 078, 079, 080, 081, 082, 083, 084, 085, 086 and 087 proofs to **93/119**, and 115's Wave 8 UI exit to **94/119**, and 069's live judge-panel proof to **95/119**, and 068's labelled sampled comparison to **96/119**; with Wave 2 **5/12 scoped waves** (1, 2, 3, 4, 5) are complete. This is a bounded follow-up audit of the entries below, not a new exhaustive audit or a claim that #696 was already merged.

Wave 9's UI exit brought the count to **97/119**. Campaign pacing in [PR #761](https://github.com/charlesmsiegel/grimoire/pull/761) brought it to **98/119**. Character growth in [PR #764](https://github.com/charlesmsiegel/grimoire/pull/764) brought it to **99/119**. Tactical encounters in [PR #765](https://github.com/charlesmsiegel/grimoire/pull/765) brought it to **100/119**. Spoken turn taking in [PR #766](https://github.com/charlesmsiegel/grimoire/pull/766) brought it to **101/119**. Fair mysteries in [PR #767](https://github.com/charlesmsiegel/grimoire/pull/767) brought it to **102/119**. Prompt inspection brings it to **103/119**. The scoped wave count is **5/12**.

The 2026-11-20 refresh inspected every merged change since the original [92144e17 audit](https://github.com/charlesmsiegel/grimoire/pull/678). It rechecked affected slice criteria and wave gates. Unchanged entries retain that original source/test audit. The follow-up refresh includes #691, #681 and #693 through the pinned snapshot.

| Merged change | Audit decision |
|---|---|
| [#679](https://github.com/charlesmsiegel/grimoire/pull/679) | Retain 113 checked: configured production services and CLI/Chromium consequence proof. Wave 7 remains open. |
| [#680](https://github.com/charlesmsiegel/grimoire/pull/680) | Retain 033 checked and reconcile Wave 4 to 10/10: native creature chat binding, reserve/control/memory proof. |
| [#683](https://github.com/charlesmsiegel/grimoire/pull/683) | Check 062: four incompatible family proposals, validation, no-mechanics path and documented hook boundaries. |
| [#686](https://github.com/charlesmsiegel/grimoire/pull/686) | Keep 015 and Wave 2 unchecked: prerequisite documentation supplies no measured provider baseline. |
| [#688](https://github.com/charlesmsiegel/grimoire/pull/688) | Check 059: persistent qualified topology, campaign road block, same-name/missing-place refusals. |
| [#689](https://github.com/charlesmsiegel/grimoire/pull/689) | Retain 055 checked: explicit 20-day advancement, deadline and retry proof. |
| [#691](https://github.com/charlesmsiegel/grimoire/pull/691) | Check 051: three-voice coordination, interruption, silence and privacy. Keep 068 open: synthetic comparison is not billed live V0.2.1 evidence. |
| [#681](https://github.com/charlesmsiegel/grimoire/pull/681) | Check 057/060: institutional dissent and mistaken second-order hypotheses with tactic revision. Persistence and UI remain deferred. |
| [#693](https://github.com/charlesmsiegel/grimoire/pull/693) | Keep 053/063 open: durable correction and delayed rumor foundations exist, but complete proving scenarios remain unestablished. |
| [#684](https://github.com/charlesmsiegel/grimoire/pull/684), [`ff3d0875`](https://github.com/charlesmsiegel/grimoire/commit/ff3d0875f5f24dee1778b195a1afc30456c73c16) | Keep 056 partial: pinned shared character/lore/gear across three worlds, exclusions, local creature, quick chats and 2,000 unselected records are proven; shared pinned bestiary creature across two settings is missing. |
| [#685](https://github.com/charlesmsiegel/grimoire/pull/685), [`b252c671`](https://github.com/charlesmsiegel/grimoire/commit/b252c671ee497ce787c7657fef6de855119d5e04) | Check 047: independent prose extraction and exact-text continuity/PC-authorship review with authority-preserving keep gate. Wave 6 has 6/6 rows; physical-phone exit remains open. |
| [#692](https://github.com/charlesmsiegel/grimoire/pull/692), [`e8e7188d`](https://github.com/charlesmsiegel/grimoire/commit/e8e7188d55cadadf32401043c316b27ec3315c0b) | Check 050: native named capture, one-ball retry/reopen, distinct same-species actor, reserve capacity, failed capture and crash recovery. 033 roster/UI and 115 remain separate. |
| [#695](https://github.com/charlesmsiegel/grimoire/pull/695), [`1a742e4b`](https://github.com/charlesmsiegel/grimoire/commit/1a742e4b67038d00140d6eab116055b005aa614c) | Retain open Wave 6/7 exits: [offline acceptance](../ACCEPTANCE.md) proves synthetic native voice, keyboard/focus and emulated-phone Chromium journeys, not physical devices, touch or real screen readers. |
| [#682](https://github.com/charlesmsiegel/grimoire/pull/682), [`0f7adcfb`](https://github.com/charlesmsiegel/grimoire/commit/0f7adcfb6d3e04401284f682773f07a6f5467bc5) | Check 112: actor-authorized current context and optional metered/replayed decisions in production CLI/Chromium. Wave 7 has 7/7 rows; global accessibility/device gate remains open. |
| [#704](https://github.com/charlesmsiegel/grimoire/pull/704) | Check 053: attributable dossiers over several scenes; a corrected identity survives a stale and an older-basis recap end to end through the inspector, a generated brief and NPC context packs. UI, write path and sync remain with 115. |

Historical refresh relative to #678: **+8 slices** (033, 051, 055, 057, 059, 060, 062, 113), **+1 wave** (4). At the refresh base, implementation PRs had already checked 033/055/113; this documentation diff adds 051/057/059/060/062 and reconciles stale summaries. Original scheduled scope and inherited first-proof obligations are unchanged.

This is a code-and-test audit of the 119 scheduled **first-useful slices**, including inherited first-proof additions. Requirements were not narrowed to match the code. A check does not close later milestones, certify a live model, or prove physical-phone/browser accessibility. Unchecked entries distinguish missing implementation from a proof not yet established. The [ordered roadmap](README.md#implementation-checkmarks) carries the same checkmarks.

The current reconciliation preserves the original proving obligations. Browser evidence is synthetic Chromium/loopback with keyboard, focus and emulated narrow viewport; it does not certify physical-phone touch, real screen-reader use or the global Wave 6/7 acceptance gates. 015 was checked on 2026-11-20 on a live provider-reported token baseline; see its entry for the limits.

## Wave results

| Wave | Checked slices | Wave complete | Exit / remaining limit |
|---|---:|:---:|---|
| [1](#wave-1) | 8/8 | ☑ | All eight scoped foundation contracts and their integration proof are present; this is not playable-product certification. |
| [2](#wave-2) | 8/8 | ☑ | 015's measured V0.2.1 baseline was captured on 2026-11-20 on a stand-in model; token counts are provider-reported, cost in money is not. |
| [3](#wave-3) | 10/10 | ☑ | All ten scheduled headless first slices are present. Later subject-validation and other milestones remain open. |
| [4](#wave-4) | 10/10 | ☑ | 033 follow-up adds public non-character chat rosters and scene-runner reserve proof; see its dated evidence below. |
| [5](#wave-5) | 8/8 | ☑ | All eight scheduled first slices are present, including both persistent text-play paths. Later milestones are not implied. |
| [6](#wave-6) | 6/6 | ☐ | Scheduled first slices are implemented; physical-phone validation remains unverified. |
| [7](#wave-7) | 7/7 | ☐ | 112 and 113 have real CLI/Chromium follow-up proofs. The full keyboard/screen-reader/touch acceptance gate remains unverified; scoped proofs do not close the global exit gate. |
| [8](#wave-8) | 22/24 | ☐ | 049, 050, 051, 053, 054, 055, 056, 057, 058, 059, 060, 061, 062, 063, 064, 066, 067, 068, 069, 070, 072 and UI exit 115 are complete at their bounded first-proof boundaries; 115's real-browser, screen-reader and phone pass is unverified. 071 remains incomplete. |
| [9](#wave-9) | 16/16 | ☐ | 073, 074, 075, 076, 077, 078, 079, 080, 081, 082, 083, 084, 085, 086 and 087 meet their bounded first slices (080 with a stand-in local recognizer), and UI exit 116 is complete at its bounded first-proof boundary; 116's real-browser, screen-reader and phone pass is unverified. |
| [10](#wave-10) | 7/13 | ☐ | 088 offers campaign-paced obstacles in the hub. 089 records fictional learning on individual actors. 090 runs two rounds through the admitted encounter API. 091 coordinates chat recording and sound interruption. 092 proves a fixed answer through several established evidence routes. 093 captures an opt-in historical NPC request. 095 meets the headless trade/craft proof. The remaining domain slices and UI exit 117 are open. |
| [11](#wave-11) | 0/6 | ☐ | Scheduled domain slices and UI exit 118 are not complete. |
| [12](#wave-12) | 0/3 | ☐ | Voice/immersion implementations and UI exit 119 are absent. |

## Verification

### Follow-up refresh verification (b54b2bd8, 2026-11-20)

- New-claim selection: **206 passed** in 24.81 seconds on Linux/Python 3.12. It covers ensemble, actor inference and reporting, institutions, social hypotheses, memory core/store/recovery, rumors/store/recovery and continuity actor-ID reservation. All providers are synthetic.
- The 051/057/060 checkmarks reflect complete bounded headless proofs. 068 retains the missing full-scenario evidence above; neither a partial API nor a passing unit selection closes those slices.
- The initial 160-test focused selection (159 plus the separately rerun Chromium test below) exercises the previously changed claims and real application composition. Together with source/requirements review, count/link reconciliation and `git diff --check`, this is a targeted documentation-only local gate, not a substitute for required full cross-platform CI. The follow-up PR records fresh combined results for its exact head and the independently reviewed diff.

### Initial refresh verification (1b4f247a, 2026-11-20)

Affected source and test bodies were inspected at the initial refresh snapshot `1b4f247a`. Local refresh results are recorded separately from historical runs below. No paid provider or private library was used. Exact documentation-head CI and independent review results belong on the refresh PR; this document does not certify pending checks.

- Focused Linux/Python 3.12 refresh run: **159 passed, 1 skipped** in 56.61 seconds. The selection covered rulesets, topology/index/store/chat/recovery, calendars/store/recovery/sync, native chat actors, party scenarios, campaign configuration/review/browser/page/inbox and V0.2.1 offline replay. These use synthetic inputs, never a paid provider.
- The sole skip was the optional browser dependency. After installing Playwright, `PYTHONPATH=backend/src python -m pytest backend/tests/test_app_campaign_browser.py -q -rs` with system Chromium: **1 passed** in 10.63 seconds. This is an actual CLI/Chromium proof with a synthetic local provider, not a physical-phone or screen-reader acceptance claim.
- One-off editorial verification found all 119 slice statuses identical between the audit and roadmap, all 12 per-wave totals consistent, and all local Markdown link targets present; `git diff --check` passed. No prose-parsing repository test or production change was added.
- These are targeted refresh results, not a new full-suite or cross-platform green claim. Exact final documentation-head reruns and CI witnesses are reported on the refresh PR.

### Historical verification (original 92144e17 audit)

The following are historical results, not current-head green evidence:

- Waves 1–4 focused/integration tests: **1,274 passed, 4 skipped** across 40 files.
- Counted-holdings, inference and source-API tests: **105 passed**; an additional synthetic real-store smoke confirmed two-resource barter, atomic craft, replay idempotence and insufficient-resource refusal.
- Paired offline-turn and TextApi tests: **18 passed**.
- Expanded sync/peer/ledger proof set: **734 passed, 6 skipped** in 360.73 seconds. These targeted counts overlap parts of other runs and should not be added as unique coverage.
- Linux/Python 3.12 `rest+app` shards (`PYTHONPATH=backend/src GRIMOIRE_TEST_SHARD=rest+app python -m pytest backend/tests -q`): **6,378 passed, 10 skipped, 1 failed** in 584.87 seconds. The failure is `test_migrate_v1_failures.py::test_a_socket_is_refused`: this environment denies creation of the test's `AF_UNIX` socket with `PermissionError` before the scanner runs. That negative case is unverified here; the run is **not green**. Other shards and supported operating systems were not covered by this broad run.
- Not claimed: full cross-platform CI, live V0.2.1 measurements, a paid-provider comparison, physical-phone execution, or manual keyboard/screen-reader/touch acceptance.

## Slice evidence

<a id="wave-1"></a>
## Wave 1

All eight scoped foundation contracts and their integration proof are present; this is not playable-product certification.

<a id="slice-001"></a>
### 001 — V2 Library Paths And Isolation

- [x] Scheduled first-useful slice ([requirements](sprints/v2-library-paths-and-isolation.md)).
- Evidence: [`backend/src/grimoire/library/paths.py`](../../backend/src/grimoire/library/paths.py); [`backend/tests/test_library_paths.py`](../../backend/tests/test_library_paths.py); V2 default, V1 isolation, write and migration-report destinations are checked.

<a id="slice-002"></a>
### 002 — Source Qualified Identity

- [x] Scheduled first-useful slice ([requirements](sprints/source-qualified-identity.md)).
- Evidence: [`backend/src/grimoire/core/identity.py`](../../backend/src/grimoire/core/identity.py); [`core/index.py`](../../backend/src/grimoire/core/index.py); [`backend/tests/test_identity.py`](../../backend/tests/test_identity.py); Qualified definitions/instances and immutable index preserve identity across same-name records.

<a id="slice-003"></a>
### 003 — Player Sovereignty

- [x] Scheduled first-useful slice ([requirements](sprints/player-sovereignty.md)).
- Evidence: [`backend/src/grimoire/core/authority.py`](../../backend/src/grimoire/core/authority.py); [`backend/tests/test_sovereignty_scenarios.py`](../../backend/tests/test_sovereignty_scenarios.py); Controller authority, explicit delegation and narration review/correction protect labelled PC contributions.
- Scope / gap: Does not promise perfect free-text authorship detection.

<a id="slice-004"></a>
### 004 — Turn Costs And Feature Flags

- [x] Scheduled first-useful slice ([requirements](sprints/turn-costs-and-feature-flags.md)).
- Evidence: [`backend/src/grimoire/core/inference/plan.py`](../../backend/src/grimoire/core/inference/plan.py); [`core/inference/usage.py`](../../backend/src/grimoire/core/inference/usage.py); [`backend/tests/test_inference_plan.py`](../../backend/tests/test_inference_plan.py); Planner emits one baseline generation per speaking NPC, with optional paid stages explicit and metered.

<a id="slice-005"></a>
### 005 — Story Quality Benchmarks

- [x] Scheduled first-useful slice ([requirements](sprints/story-quality-benchmarks.md)).
- Evidence: [`backend/src/grimoire/evals/checks.py`](../../backend/src/grimoire/evals/checks.py); [`backend/tests/test_evals_gate.py`](../../backend/tests/test_evals_gate.py); Offline story-quality gate checks agency, leakage, continuity, distinct voices, copied text and total cost.
- Scope / gap: Synthetic/offline first slice; no claim of live V1 parity or human quality validation.

<a id="slice-006"></a>
### 006 — Testing And Failure Injection

- [x] Scheduled first-useful slice ([requirements](sprints/testing-and-failure-injection.md)).
- Evidence: [`backend/src/grimoire/testing/faults.py`](../../backend/src/grimoire/testing/faults.py); [`backend/tests/test_fault_harness.py`](../../backend/tests/test_fault_harness.py); Confined deterministic fail/crash/interleave harness exercises synthetic writers and replicas.
- Scope / gap: Native writer and sync integration owned by 010/019.

<a id="slice-007"></a>
### 007 — Safe Tool Execution

- [x] Scheduled first-useful slice ([requirements](sprints/safe-tool-execution.md)).
- Evidence: [`backend/src/grimoire/security/policy.py`](../../backend/src/grimoire/security/policy.py); [`backend/tests/test_security_card_import.py`](../../backend/tests/test_security_card_import.py); Permissions/grants/approval enforce inspect/propose import and untrusted tool scopes.

<a id="slice-008"></a>
### 008 — Spoken Command And Intent

- [x] Scheduled first-useful slice ([requirements](sprints/spoken-command-and-intent.md)).
- Evidence: [`backend/src/grimoire/intent/router.py`](../../backend/src/grimoire/intent/router.py); [`backend/tests/test_intent_text.py`](../../backend/tests/test_intent_text.py); Typed utterances distinguish UI command and PC speech with ambiguity handling.
- Scope / gap: No microphone/audio integration in this slice.

<a id="wave-2"></a>
## Wave 2

All eight scheduled first slices are checked. 015's measured V0.2.1 baseline was captured on 2026-11-20 on a stand-in model; token counts are provider-reported, cost in money is not, and no cost parity is claimed.

<a id="slice-009"></a>
### 009 — Entity Facets And Instance Model

- [x] Scheduled first-useful slice ([requirements](sprints/entity-facets-and-instance-model.md)).
- Evidence: [`backend/src/grimoire/core/entity.py`](../../backend/src/grimoire/core/entity.py); [`backend/tests/test_entity.py`](../../backend/tests/test_entity.py); [`test_wave2_four_kinds.py`](../../backend/tests/test_wave2_four_kinds.py); Composable definitions, instances, facets and control roles preserve qualified identity independently of store.

<a id="slice-010"></a>
### 010 — Native File Store And Revisions

- [x] Scheduled first-useful slice ([requirements](sprints/native-file-store-and-revisions.md)).
- Evidence: [`backend/src/grimoire/store/library.py`](../../backend/src/grimoire/store/library.py); [`store/engine.py`](../../backend/src/grimoire/store/engine.py); [`store/journal.py`](../../backend/src/grimoire/store/journal.py); [`store/envelope.py`](../../backend/src/grimoire/store/envelope.py); [`backend/tests/test_store_recovery.py`](../../backend/tests/test_store_recovery.py); [`test_wave2_four_kinds.py`](../../backend/tests/test_wave2_four_kinds.py); Facet-agnostic revisions/envelopes, unknown fields, links and crash recovery interoperate with typed entities.

<a id="slice-011"></a>
### 011 — V1 To V2 Migration Skill

- [x] Scheduled first-useful slice ([requirements](sprints/v1-to-v2-migration-skill.md)).
- Evidence: [`backend/src/grimoire/migrate_v1/__init__.py`](../../backend/src/grimoire/migrate_v1/__init__.py); [`backend/tests/test_migrate_v1_scan.py`](../../backend/tests/test_migrate_v1_scan.py); Snapshot scanner inventories V0.2.1 identities/scenes/art and verifies unchanged sources without destination writes.
- Scope / gap: Apply is separate 026.

<a id="slice-012"></a>
### 012 — Knowledge And Perspective

- [x] Scheduled first-useful slice ([requirements](sprints/knowledge-and-perspective.md)).
- Evidence: [`backend/src/grimoire/core/knowledge.py`](../../backend/src/grimoire/core/knowledge.py); [`core/perspective.py`](../../backend/src/grimoire/core/perspective.py); [`backend/tests/test_knowledge_scenarios.py`](../../backend/tests/test_knowledge_scenarios.py); Events, propositions, reports and beliefs separate truth from actor evidence and perspective.

<a id="slice-013"></a>
### 013 — Model Routing And Budgeting

- [x] Scheduled first-useful slice ([requirements](sprints/model-routing-and-budgeting.md)).
- Evidence: [`backend/src/grimoire/providers/adapter.py`](../../backend/src/grimoire/providers/adapter.py); [`backend/tests/test_providers_adapter.py`](../../backend/tests/test_providers_adapter.py); Issued planned calls are metered; real HTTP and scripted adapters handle timeout, fallback and no replay of completed calls.

<a id="slice-014"></a>
### 014 — Characterization And Dialogue

- [x] Scheduled first-useful slice ([requirements](sprints/characterization-and-dialogue.md)).
- Evidence: [`backend/src/grimoire/voice/render.py`](../../backend/src/grimoire/voice/render.py); [`backend/tests/test_voice_scenarios.py`](../../backend/tests/test_voice_scenarios.py); Speaking actors receive separate voice bindings/fragments and generation calls.

<a id="slice-015"></a>
### 015 — V1 Cost And Voice Regression

- [x] Scheduled first-useful slice ([requirements](sprints/v1-cost-and-voice-regression.md)).
- Evidence: [`backend/src/grimoire/evals/v021.py`](../../backend/src/grimoire/evals/v021.py); [`docs/evals/V021_BASELINE.md`](../../docs/evals/V021_BASELINE.md); [`backend/tests/test_v021_replay.py`](../../backend/tests/test_v021_replay.py); capture conversion, receipt verification and deterministic replay. A live capture of the unmodified 0.2.1 app on 2026-11-20 (`anthropic`, `claude-sonnet-4-5-20250929`) wrote its evidence, and `grimoire.evals.story_quality` with evidence verification reports it **measured**: 6 calls, 15,618 input and 1,396 output tokens, cast distinguishability 0.833, 0 findings ([measured baseline](../evals/V021_BASELINE.md#measured-baseline-2026-11-20)).
- Scope / limit: one stand-in model chosen by the requester, not their play model, on the two-call profile (a lower bound). The provider reports no cost, so no cost in money and no cost parity is claimed. Choices are unlabelled. The capture came from a driver copy with one unexecuted diagnostic line, and two earlier live attempts that day failed. The evidence is consistent, not authenticated. The matched V2 comparison is 068's.

<a id="slice-016"></a>
### 016 — Session Zero Boundaries

- [x] Scheduled first-useful slice ([requirements](sprints/session-zero-boundaries.md)).
- Evidence: [`backend/src/grimoire/core/boundaries.py`](../../backend/src/grimoire/core/boundaries.py); [`backend/tests/test_session_zero_scenarios.py`](../../backend/tests/test_session_zero_scenarios.py); Typed session-zero policy and presentation/request decisions preserve canon and explicit intent.

<a id="wave-3"></a>
## Wave 3

All ten scheduled headless first slices are present. Later subject-validation and other milestones remain open.

<a id="slice-107"></a>
### 107 — World Optional Chat Scopes

- [x] Scheduled first-useful slice ([requirements](sprints/world-optional-chat-scopes.md)).
- Evidence: [`backend/src/grimoire/chatstore/library.py`](../../backend/src/grimoire/chatstore/library.py); [`backend/tests/test_chatstore_scenarios.py`](../../backend/tests/test_chatstore_scenarios.py); World-optional chats, source bindings, campaign-wide unique actor IDs and rebuilt navigation survive reopen.
- Scope / gap: Non-character reuse is owned by 033 and now implemented there; this earlier slice does not claim it independently.

<a id="slice-017"></a>
### 017 — Typed Relationship Graph

- [x] Scheduled first-useful slice ([requirements](sprints/typed-relationship-graph.md)).
- Evidence: [`backend/src/grimoire/graph/index.py`](../../backend/src/grimoire/graph/index.py); [`graphstore/library.py`](../../backend/src/grimoire/graphstore/library.py); [`backend/tests/test_graphstore_scenarios.py`](../../backend/tests/test_graphstore_scenarios.py); Typed relations preserve endpoints/time and director traversal; graph connectivity does not itself grant actor knowledge.
- Scope / gap: Actor views use evidence claims rather than unrestricted graph traversal.

<a id="slice-018"></a>
### 018 — Image Identity And Placements

- [x] Scheduled first-useful slice ([requirements](sprints/image-identity-and-placements.md)).
- Evidence: [`backend/src/grimoire/imagestore/library.py`](../../backend/src/grimoire/imagestore/library.py); [`backend/tests/test_imagestore_scenarios.py`](../../backend/tests/test_imagestore_scenarios.py); Shared image bytes and independent scoped placements/roles/crops survive reopen and failures.

<a id="slice-019"></a>
### 019 — Sync Revisions And Conflict Core

- [x] Scheduled first-useful slice ([requirements](sprints/sync-revisions-and-conflict-core.md)).
- Evidence: [`backend/src/grimoire/sync/session.py`](../../backend/src/grimoire/sync/session.py); [`backend/tests/test_sync_scenarios.py`](../../backend/tests/test_sync_scenarios.py); [`test_wave3_integration.py`](../../backend/tests/test_wave3_integration.py); Revision transfer and concurrent conflict preservation avoid wall-clock winner selection.
- Scope / gap: Transport separately 028; not every later record family is synchronized.

<a id="slice-020"></a>
### 020 — Durable Event Evidence

- [x] Scheduled first-useful slice ([requirements](sprints/durable-event-evidence.md)).
- Evidence: [`backend/src/grimoire/evidencestore/library.py`](../../backend/src/grimoire/evidencestore/library.py); [`backend/tests/test_evidencestore_scenarios.py`](../../backend/tests/test_evidencestore_scenarios.py); Private witness, false report and excluded bystander persist and rebuild correct actor perspectives.
- Scope / gap: Later 017 subject-validation obligation remains: append does not call check_subjects for definition/future-instance subjects.

<a id="slice-021"></a>
### 021 — Turn Effects And Wrap Up

- [x] Scheduled first-useful slice ([requirements](sprints/turn-effects-and-wrap-up.md)).
- Evidence: [`backend/src/grimoire/effectstore/library.py`](../../backend/src/grimoire/effectstore/library.py); [`backend/tests/test_effectstore_scenarios.py`](../../backend/tests/test_effectstore_scenarios.py); Proposed/accepted effects require authority endorsements and persist idempotent state changes.

<a id="slice-022"></a>
### 022 — Effective World Snapshots

- [x] Scheduled first-useful slice ([requirements](sprints/effective-world-snapshots.md)).
- Evidence: [`backend/src/grimoire/effective/library.py`](../../backend/src/grimoire/effective/library.py); [`core/portrayal.py`](../../backend/src/grimoire/core/portrayal.py); [`backend/tests/test_effective_store.py`](../../backend/tests/test_effective_store.py); Pinned/inherited effective source and portrayal snapshots include explicit clears and rebuildable derived state.

<a id="slice-023"></a>
### 023 — Counted Inventory

- [x] Scheduled first-useful slice ([requirements](sprints/counted-inventory.md)).
- Evidence: [`backend/src/grimoire/holdingstore/library.py`](../../backend/src/grimoire/holdingstore/library.py); [`backend/tests/test_holdingstore_scenarios.py`](../../backend/tests/test_holdingstore_scenarios.py); Exact holding changes preserve separate counted identities and durable idempotent updates.

<a id="slice-024"></a>
### 024 — Creature Individualization

- [x] Scheduled first-useful slice ([requirements](sprints/creature-individualization.md)).
- Evidence: [`backend/src/grimoire/core/individual.py`](../../backend/src/grimoire/core/individual.py); [`backend/tests/test_individual.py`](../../backend/tests/test_individual.py); Controller-authorized individualization preserves reference while assigning local identity and provenance.

<a id="slice-025"></a>
### 025 — Fictional Abilities

- [x] Scheduled first-useful slice ([requirements](sprints/fictional-abilities.md)).
- Evidence: [`backend/src/grimoire/core/abilities.py`](../../backend/src/grimoire/core/abilities.py); [`core/ability_use.py`](../../backend/src/grimoire/core/ability_use.py); [`backend/tests/test_ability_scenarios.py`](../../backend/tests/test_ability_scenarios.py); Fictional abilities express costs, limits and preconditions with explicit use rulings.

<a id="wave-4"></a>
## Wave 4

033 follow-up closes the non-character chat roster gap; the original snapshot lacked it.

<a id="slice-026"></a>
### 026 — V1 To V2 Import Apply

- [x] Scheduled first-useful slice ([requirements](sprints/v1-to-v2-import-apply.md)).
- Evidence: [`backend/src/grimoire/import_v1/_plan.py`](../../backend/src/grimoire/import_v1/_plan.py); [`backend/tests/test_import_v1.py`](../../backend/tests/test_import_v1.py); Verified unchanged inventory applies worlds, actors, scenes and shared art transactionally with idempotent receipts, preserving V2 edits.
- Scope / gap: Historical transcript import is later 036.

<a id="slice-027"></a>
### 027 — Per Npc Generation Runtime

- [x] Scheduled first-useful slice ([requirements](sprints/per-npc-generation-runtime.md)).
- Evidence: [`backend/src/grimoire/runtime/runtime.py`](../../backend/src/grimoire/runtime/runtime.py); generation; [`backend/tests/test_generation_runtime.py`](../../backend/tests/test_generation_runtime.py); [`test_wave4_integration.py`](../../backend/tests/test_wave4_integration.py); One metered call per speaking NPC uses sealed private, pinned/inherited actor briefs; scenario director generation and cancellation are supported.
- Scope / gap: Headless scripted proving cases; returns proposals rather than committing them.

<a id="slice-028"></a>
### 028 — App Managed Device Sync

- [x] Scheduled first-useful slice ([requirements](sprints/app-managed-device-sync.md)).
- Evidence: [`backend/src/grimoire/peersync/session.py`](../../backend/src/grimoire/peersync/session.py); [`peersync/server.py`](../../backend/src/grimoire/peersync/server.py); [`backend/tests/test_peersync.py`](../../backend/tests/test_peersync.py); Actual separate subprocesses pair/authenticate and transfer records and image bytes over loopback, reporting conflicts/incomplete states.; [`backend/src/grimoire/sync`](../../backend/src/grimoire/sync)/{units,ledger_resolve,deletion,dismiss,bookkeeping}.py; [`backend/src/grimoire/peersync/ledger.py`](../../backend/src/grimoire/peersync/ledger.py); backend/tests/test_{sync_knowledge,sync_ledger,sync_deletion,sync_dismiss,sync_shards,peersync_knowledge,peersync_ledger,peersync_resolve}.py; Inherited first-proof obligations also have implementation and tests: ledger/knowledge merges, dismissal, deletion propagation, sharding, remote resolution.
- Scope / gap: Loopback authenticated first transport; encrypted LAN/off-LAN, discovery, relays and background sync are later milestones.

<a id="slice-029"></a>
### 029 — Fiction First Adjudication

- [x] Scheduled first-useful slice ([requirements](sprints/fiction-first-adjudication.md)).
- Evidence: [`backend/src/grimoire/adjudicationstore/library.py`](../../backend/src/grimoire/adjudicationstore/library.py); adjudication; [`backend/tests/test_adjudication_store.py`](../../backend/tests/test_adjudication_store.py); Recorded frames/stakes, deterministic classification and cited factors produce authority-ledger decisions and effect handoffs.
- Scope / gap: Later graded contests/consequences and stronger source verification remain.

<a id="slice-030"></a>
### 030 — Durable Action Recovery

- [x] Scheduled first-useful slice ([requirements](sprints/durable-action-recovery.md)).
- Evidence: [`backend/src/grimoire/effectstore/recovery.py`](../../backend/src/grimoire/effectstore/recovery.py); [`backend/tests/test_effect_completion_recovery.py`](../../backend/tests/test_effect_completion_recovery.py); After real staged-write crash, complete/adopt/partial revoke validate receipts and finish or abort exactly once.
- Scope / gap: Startup partial detection, persisted proposal recovery and multi-transaction actions are later slices.

<a id="slice-031"></a>
### 031 — Context Retrieval

- [x] Scheduled first-useful slice ([requirements](sprints/context-retrieval.md)).
- Evidence: [`backend/src/grimoire/context/pack.py`](../../backend/src/grimoire/context/pack.py); contextstore; [`backend/tests/test_context_scenarios.py`](../../backend/tests/test_context_scenarios.py); Budgeted actor packs select evidence-safe bound source/common lore and reject stale packs in world/worldless chats.

<a id="slice-037"></a>
### 037 — Character Card Ingestion

- [x] Scheduled first-useful slice ([requirements](sprints/character-card-ingestion.md)).
- Evidence: [`backend/src/grimoire/cardstore/library.py`](../../backend/src/grimoire/cardstore/library.py); [`backend/tests/test_cardstore_scenarios.py`](../../backend/tests/test_cardstore_scenarios.py); Approved worldless character V3/lorebook/scenario ingestion retains authored roles, greeting/art provenance, idempotence and revisioned updates.
- Scope / gap: Not a claim that every container/card version in the eventual roadmap is done.

<a id="slice-032"></a>
### 032 — Diegetic Communication

- [x] Scheduled first-useful slice ([requirements](sprints/diegetic-communication.md)).
- Evidence: [`backend/src/grimoire/comms/transmit.py`](../../backend/src/grimoire/comms/transmit.py); [`backend/tests/test_comms_scenarios.py`](../../backend/tests/test_comms_scenarios.py); Whisper/telepathic/spoken receipts persist only for valid recipients, distinct from sent events.
- Scope / gap: Languages, setting-specific channels and expanded range/barrier handling are later slices.

<a id="slice-033"></a>
### 033 — Party And Presence

- [x] Scheduled first-useful slice ([requirements](sprints/party-and-presence.md)).
- Follow-up evidence ([#680](https://github.com/charlesmsiegel/grimoire/pull/680), rechecked 2026-11-20): [`chatstore/library.py`](../../backend/src/grimoire/chatstore/library.py), [`chats/model.py`](../../backend/src/grimoire/chats/model.py) and [`core/snapshot.py`](../../backend/src/grimoire/core/snapshot.py) support explicit native actors without changing their kind, including two same-species individuals in one chat. [`test_chatstore_actors.py`](../../backend/tests/test_chatstore_actors.py) proves public create/update/reopen, instance-targeted detach, qualified provenance, stale/unauthorized/paired-ID refusals and the real scene runner's boxed-speaker refusal. [`test_partystore_scenarios.py`](../../backend/tests/test_partystore_scenarios.py) retains the membership/release proof.
- Scope / gap: Headless scheduled slice complete. No new UI adapter, species voice-generation contract or controller-knowledge projection; later milestones are not certified by this check.

<a id="slice-034"></a>
### 034 — Unique Equipment

- [x] Scheduled first-useful slice ([requirements](sprints/unique-equipment.md)).
- Evidence: [`backend/src/grimoire/possessionstore/library.py`](../../backend/src/grimoire/possessionstore/library.py); [`possessions/plan.py`](../../backend/src/grimoire/possessions/plan.py); [`backend/tests/test_possessionstore_scenarios.py`](../../backend/tests/test_possessionstore_scenarios.py); Two same-name unique items keep distinct provenance/owner/holder/revisions and idempotent transfer/equipment state.
- Scope / gap: Ruleset effects, item abilities and authored artifacts are later slices.

<a id="wave-5"></a>
## Wave 5

All eight scheduled first slices are present, including both persistent text-play paths. Later milestones are not implied.

<a id="slice-035"></a>
### 035 — Minimal Text Scene Runner

- [x] Scheduled first-useful slice ([requirements](sprints/minimal-text-scene-runner.md)).
- Evidence: [`backend/src/grimoire/play/runner.py`](../../backend/src/grimoire/play/runner.py); [`backend/src/grimoire/scenestore`](../../backend/src/grimoire/scenestore); [`backend/tests/test_scene_proof.py`](../../backend/tests/test_scene_proof.py).
- Scope / gap: Play/save/reopen V1, card/lore and scenario with separate NPC voices; later canon/event milestones excluded.

<a id="slice-036"></a>
### 036 — Campaign Archaeology

- [x] Scheduled first-useful slice ([requirements](sprints/campaign-archaeology.md)).
- Evidence: [`backend/src/grimoire/archaeologystore/library.py`](../../backend/src/grimoire/archaeologystore/library.py); [`backend/tests/test_archaeologystore_scenarios.py`](../../backend/tests/test_archaeologystore_scenarios.py); [`backend/src/grimoire/archaeology/sillytavern.py`](../../backend/src/grimoire/archaeology/sillytavern.py); [`backend/tests/test_archaeology_st.py`](../../backend/tests/test_archaeology_st.py).
- Scope / gap: ST message/swipe import with explicit speakers and unknown audiences; V1 transcript provenance preserved.

<a id="slice-038"></a>
### 038 — Expression And Art Lineage

- [x] Scheduled first-useful slice ([requirements](sprints/expression-and-art-lineage.md)).
- Evidence: [`backend/src/grimoire/imagestore`](../../backend/src/grimoire/imagestore); [`backend/tests/test_imagestore_scenarios.py`](../../backend/tests/test_imagestore_scenarios.py).
- Scope / gap: Role/slot-qualified card placements with explicit unresolved/hide semantics.

<a id="slice-039"></a>
### 039 — NPC Goals And Autonomy

- [x] Scheduled first-useful slice ([requirements](sprints/npc-goals-and-autonomy.md)).
- Evidence: [`backend/src/grimoire/goals/policy.py`](../../backend/src/grimoire/goals/policy.py); [`backend/tests/test_goals_scenarios.py`](../../backend/tests/test_goals_scenarios.py).
- Scope / gap: Deterministic credible agenda/limit policy in ordinary NPC call; no extra default inference.

<a id="slice-040"></a>
### 040 — Obstacles And Agency

- [x] Scheduled first-useful slice ([requirements](sprints/obstacles-and-agency.md)).
- Evidence: [`backend/src/grimoire/obstacles`](../../backend/src/grimoire/obstacles); [`backend/tests/test_scene_obstacles.py`](../../backend/tests/test_scene_obstacles.py).
- Scope / gap: Novel approach allowed, adjudicated risk/cost/stakes supported; group/procedural later milestones excluded.

<a id="slice-041"></a>
### 041 — Scene Physical Continuity

- [x] Scheduled first-useful slice ([requirements](sprints/scene-physical-continuity.md)).
- Evidence: [`backend/src/grimoire/staging`](../../backend/src/grimoire/staging); [`backend/tests/test_staging_scenarios.py`](../../backend/tests/test_staging_scenarios.py).
- Scope / gap: Scene-local reach/see/hear, locations and custody transitions; persistent authored stage later.

<a id="slice-042"></a>
### 042 — Source Rebase And Semantic Merge

- [x] Scheduled first-useful slice ([requirements](sprints/source-rebase-and-semantic-merge.md)).
- Evidence: [`backend/src/grimoire/rebasestore/rebase.py`](../../backend/src/grimoire/rebasestore/rebase.py); [`backend/tests/test_rebasestore_scenarios.py`](../../backend/tests/test_rebasestore_scenarios.py); [`backend/src/grimoire/rebasestore/canon.py`](../../backend/src/grimoire/rebasestore/canon.py); [`backend/tests/test_rebasestore_history.py`](../../backend/tests/test_rebasestore_history.py).
- Scope / gap: Reviewed pinned-actor rebase and selected chat actors proposed as reusable world; history preserved.

<a id="slice-043"></a>
### 043 — World Change Sets

- [x] Scheduled first-useful slice ([requirements](sprints/world-change-sets.md)).
- Evidence: [`backend/src/grimoire/changesetstore/library.py`](../../backend/src/grimoire/changesetstore/library.py); [`backend/tests/test_changesetstore.py`](../../backend/tests/test_changesetstore.py).
- Scope / gap: Atomic two-record review/apply, exact-byte approval and stale abort.

<a id="wave-6"></a>
## Wave 6

Scheduled first slices are implemented; physical-phone validation remains unverified.

<a id="slice-044"></a>
### 044 — V2 Mobile Client

- [x] Scheduled first-useful slice ([requirements](sprints/v2-mobile-client.md)).
- Evidence: [`backend/src/grimoire/app`](../../backend/src/grimoire/app); [`backend/tests/test_textapi_proof.py`](../../backend/tests/test_textapi_proof.py); [`docs/MOBILE.md`](../../docs/MOBILE.md); [`backend/tests/test_app_release_proof.py`](../../backend/tests/test_app_release_proof.py).
- Scope / gap: Runnable responsive web/Termux client and paired loopback sync; physical-phone acceptance not verified, distinct from code completeness.
- Emulated-phone follow-up: a touch (Pixel 7 profile) Chromium journey taps through setup, import, play, review, a cast-panel picture, touch scrolling, an emulated on-screen keyboard, back navigation and a 24px target sweep; the paired sync and offline-fork journey runs its second client as the same touch phone ([acceptance](../ACCEPTANCE.md)). It found and fixed 13–23px touch targets. The numbered physical-phone script in [ACCEPTANCE](../ACCEPTANCE.md#manual-release-evidence-still-required) and the no-Termux USB path in [MOBILE](../MOBILE.md) are ready; the Wave 6 exit stays open until a physical-phone run is recorded.

<a id="slice-052"></a>
### 052 — Instant Campaign Creation

- [x] Scheduled first-useful slice ([requirements](sprints/instant-campaign-creation.md)).
- Evidence: [`backend/src/grimoire/quickstart`](../../backend/src/grimoire/quickstart); [`backend/tests/test_quickstart.py`](../../backend/tests/test_quickstart.py).
- Scope / gap: Character/scenario/bundle/premise quick start and later card add, real start page wiring.

<a id="slice-045"></a>
### 045 — Decision Policies

- [x] Scheduled first-useful slice ([requirements](sprints/decision-policies.md)).
- Evidence: [`backend/src/grimoire/decisionstore`](../../backend/src/grimoire/decisionstore); [`backend/tests/test_decision_store.py`](../../backend/tests/test_decision_store.py).
- Scope / gap: Bounded optional capped decision with evidence and retry replay; 112 now wires the service into the real app, with opt-in per-turn caps and reroll replay.

<a id="slice-046"></a>
### 046 — Live Inheritance And Overrides

- [x] Scheduled first-useful slice ([requirements](sprints/live-inheritance-and-overrides.md)).
- Evidence: [`backend/src/grimoire/imagestore/artpin.py`](../../backend/src/grimoire/imagestore/artpin.py); [`backend/tests/test_art_pin.py`](../../backend/tests/test_art_pin.py); [`backend/src/grimoire/core/inheritance.py`](../../backend/src/grimoire/core/inheritance.py); [`backend/src/grimoire/effective/inspect.py`](../../backend/src/grimoire/effective/inspect.py); [`backend/tests/test_inheritance.py`](../../backend/tests/test_inheritance.py); [`backend/tests/test_mediaapi_lineage.py`](../../backend/tests/test_mediaapi_lineage.py).
- Scope / gap: Inheritance inspector/clear/reset/override plus derived and pinned art. Later per-instance field overrides and old actor snapshot migration excluded.

<a id="slice-047"></a>
### 047 — Narration Continuity Referee

- [x] Scheduled first-useful slice ([requirements](sprints/narration-continuity-referee.md)).
- Evidence: [`backend/src/grimoire/narration_review`](../../backend/src/grimoire/narration_review); [`backend/src/grimoire/play/continuity.py`](../../backend/src/grimoire/play/continuity.py); [`backend/tests/test_narration_extraction.py`](../../backend/tests/test_narration_extraction.py); [`backend/tests/test_scene_continuity.py`](../../backend/tests/test_scene_continuity.py); [`backend/tests/test_app_continuity.py`](../../backend/tests/test_app_continuity.py); [current contract](../REFEREE.md).
- Scope / limit: separate non-narrator atomic extraction feeds the pure referee in production generation. Synthetic HTTP/provider proofs cover source anchors, durable owner-only evidence, optional-call accounting, cancellation/retry, freshness and exact acceptance tokens. Whole-take spends accumulate; mixed reviewed takes require an explicit owner exception because the aggregate is unchecked. Model completeness is an assertion, not semantic certification. Live-model quality and 112/113 graphical acceptance remain separate gates.

<a id="slice-048"></a>
### 048 — Performance And Tracing

- [x] Scheduled first-useful slice ([requirements](sprints/performance-and-tracing.md)).
- Evidence: [`backend/src/grimoire/tracing`](../../backend/src/grimoire/tracing); [`backend/tests/test_scene_bench.py`](../../backend/tests/test_scene_bench.py).
- Scope / gap: Cold/warm end-to-end benchmark spans, cost/usage; synthetic model benchmark is not a live-provider latency claim.

<a id="wave-7"></a>
## Wave 7

All seven scheduled first-useful slices are checked, including real CLI/Chromium follow-up proofs for 112 and 113. The full keyboard/screen-reader/touch acceptance gate remains unverified; scoped proofs do not close the global exit gate.

<a id="slice-108"></a>
### 108 — UI Shell, Onboarding and Navigation

- [x] Scheduled first-useful slice ([requirements](sprints/ui-shell-onboarding-navigation.md)).
- Evidence: [`backend/src/grimoire/app/static/shell`](../../backend/src/grimoire/app/static/shell); [`backend/tests/test_app_shell.py`](../../backend/tests/test_app_shell.py); [`backend/tests/test_app_shell_js.py`](../../backend/tests/test_app_shell_js.py); [`backend/tests/test_app_setup.py`](../../backend/tests/test_app_setup.py).
- Scope / gap: Real setup/routing/navigation/palette/drafts/theme shell. Actual keyboard/mobile browser acceptance not verified.

<a id="slice-109"></a>
### 109 — UI Library, Facets and Portrayals

- [x] Scheduled first-useful slice ([requirements](sprints/ui-library-facets-portrayals.md)).
- Evidence: [`backend/src/grimoire/app/static/pages/source`](../../backend/src/grimoire/app/static/pages/source); [`backend/tests/test_sourceapi.py`](../../backend/tests/test_sourceapi.py); [`backend/src/grimoire/app/adapters/sources.py`](../../backend/src/grimoire/app/adapters/sources.py).
- Scope / gap: Actual source authoring, provenance, revisions and field/art inheritance; native authored voice later/unavailable. Browser smoke unverified.

<a id="slice-110"></a>
### 110 — UI Import, Migration and Change Review

- [x] Scheduled first-useful slice ([requirements](sprints/ui-import-migration-review.md)).
- Evidence: [`backend/src/grimoire/app/static/pages/import/page.js`](../../backend/src/grimoire/app/static/pages/import/page.js); [`backend/tests/test_reviewapi.py`](../../backend/tests/test_reviewapi.py); [`backend/src/grimoire/app/adapters/imports.py`](../../backend/src/grimoire/app/adapters/imports.py).
- Scope / gap: Real V1/card/history/change-set/rebase exact preview/approval with stale protections; browser smoke unverified.

<a id="slice-111"></a>
### 111 — UI Chat Launch and Scene Play

- [x] Scheduled first-useful slice ([requirements](sprints/ui-chat-launch-play.md)).
- Evidence: [`backend/src/grimoire/app/static/pages/chat/page.js`](../../backend/src/grimoire/app/static/pages/chat/page.js); [`backend/tests/test_app_play.py`](../../backend/tests/test_app_play.py); [`backend/src/grimoire/app/static/pages/start/page.js`](../../backend/src/grimoire/app/static/pages/start/page.js); [`backend/src/grimoire/app/adapters/play.py`](../../backend/src/grimoire/app/adapters/play.py); [`backend/tests/test_app_play_js.py`](../../backend/tests/test_app_play_js.py).
- Scope / gap: Actual launches, typed intentions, separate speaker calls, takes/keep/skip/pause/resume and recovery; browser smoke unverified.

<a id="slice-112"></a>
### 112 — UI Inference, Prompts and Costs

- [x] Scheduled first-useful slice ([requirements](sprints/ui-inference-prompts-costs.md)); follow-up implementation and synthetic browser evidence below supersede the original snapshot's two integration gaps.
- Evidence: [`app/inference.py`](../../backend/src/grimoire/app/inference.py), [`play/runner.py`](../../backend/src/grimoire/play/runner.py), [`providers/context.js`](../../backend/src/grimoire/app/static/pages/providers/context.js); [`test_app_inference_context.py`](../../backend/tests/test_app_inference_context.py), [`test_app_inference_decisions.py`](../../backend/tests/test_app_inference_decisions.py), [`test_play_decisions.py`](../../backend/tests/test_play_decisions.py), and [`test_app_inference_browser.py`](../../backend/tests/test_app_inference_browser.py).
- Outcome: current actor-authorized brief, provenance and budget omissions through shared context assembly; optional bounded 045 choices in the production app with metering, durable replay and default-off settings. Actual CLI/Chromium proof configures a local model and tactics, runs separate NPC calls, disables optional calls, rerolls, recovers a failed inspection request and reopens after restart.
- Limits of the 112 proof: device-local authored tactics; advanced conditional policies are preserved but not edited by the simple form. Draft retrieval is tracked in 085. Historical inspection is tracked in 093. Chromium keyboard/narrow-viewport proof does not certify physical-phone or screen-reader acceptance for the full wave.

<a id="slice-113"></a>
### 113 — UI Campaign State and Canon Review

- [x] Scheduled first-useful slice ([requirements](sprints/ui-campaign-state-canon.md)); rechecked at the refresh snapshot.
- Evidence: [`app/campaign_config.py`](../../backend/src/grimoire/app/campaign_config.py) and [`app/campaign_services.py`](../../backend/src/grimoire/app/campaign_services.py) wire explicit startup stage/agenda and optional labeling configuration into CLI/chat/hub; [`test_app_campaign_config.py`](../../backend/tests/test_app_campaign_config.py) covers policy, authority, retries and usage; [`test_app_campaign_review.py`](../../backend/tests/test_app_campaign_review.py) covers stale turn and frame refusal; [`test_app_campaign_browser.py`](../../backend/tests/test_app_campaign_browser.py) runs actual CLI startup/restart and Chromium interactions over synthetic data.
- Scope / limits: browser proof includes keyboard cancellation, failed-label retry, stale second-tab review, separate player/director effect keys, actor-private evidence, absent-NPC exclusion, configured NPC choice, narrow viewport and exactly-once consequence after restart. 039 agendas and 041 stages remain authored startup configuration, not later persisted simulation/editors. Labeling has an explicit independent paid route; no effect follows automatically from narration. Full Wave 7 screen-reader/physical-phone acceptance remains unverified; this closes 113's scheduled first-useful slice only.

<a id="slice-114"></a>
### 114 — UI Media, Sync and Resilience

- [x] Scheduled first-useful slice ([requirements](sprints/ui-media-sync-resilience.md)).
- Evidence: [`backend/src/grimoire/app/static/pages/sync`](../../backend/src/grimoire/app/static/pages/sync); [`backend/tests/test_mediaapi.py`](../../backend/tests/test_mediaapi.py); [`backend/src/grimoire/app/static/pages/art`](../../backend/src/grimoire/app/static/pages/art); [`backend/src/grimoire/app/adapters/media.py`](../../backend/src/grimoire/app/adapters/media.py); [`backend/tests/test_app_release_proof.py`](../../backend/tests/test_app_release_proof.py).
- Scope / gap: Actual media placements/crop/reuse/hide plus pairing/sync/conflict/fork controls. Physical-phone keyboard/touch/screenreader acceptance unverified; no identified code gap in first slice.

<a id="wave-8"></a>
## Wave 8

049, 050, 051, 053, 054, 055, 056, 057, 058, 059, 060, 061, 062, 063, 064, 066, 067, 068, 069, 070, 072 and UI exit 115 are complete at their bounded first-proof boundaries; 115's real-browser, screen-reader and phone pass is unverified. 071 remains incomplete.

<a id="slice-049"></a>
### 049 — Offline Multi Device Sync

- [x] Scheduled first-useful slice ([requirements](sprints/offline-multi-device-sync.md)).
- Evidence: [`sync/semantic.py`](../../backend/src/grimoire/sync/semantic.py); [`test_sync_semantic.py`](../../backend/tests/test_sync_semantic.py); [`test_peersync_semantic.py`](../../backend/tests/test_peersync_semantic.py); [`test_continuity_forks.py`](../../backend/tests/test_continuity_forks.py). Actual compatible synthetic libraries detect relationship/event changes after a scene versus its offline edit, retain variants, block generic-resolution bypasses and stale/deletion races, and explicitly archive/restore compatible fiction before ordinary exactly-once ledger reconciliation. Interrupted resolution reopens and resumes under pinned premises.
- Scope / gap: Headless semantic reconciliation beyond earlier turn forks, documented in [CONTINUITY.md](../CONTINUITY.md). Uncertain ancestry and incompatible continuations refuse; remote fork controls and broad UI are 115. The scheduled conflicting-history proof is complete; arbitrary world-override/private-evidence semantic merging and long-period disconnected media/tombstone/retcon convergence are not claimed.

<a id="slice-050"></a>
### 050 — Capture And Trainer Links

- [x] Scheduled first-useful slice ([requirements](sprints/capture-and-trainer-links.md)).
- Evidence: [`companions`](../../backend/src/grimoire/companions), [`test_companions.py`](../../backend/tests/test_companions.py), [`test_companions_recovery.py`](../../backend/tests/test_companions_recovery.py) and [contract](../COMPANIONS.md). Native acceptance preserves the named actor and one-ball spend through retry/reopen, distinguishes a same-species individual, respects active/reserve capacity, creates no companion on failed capture and recovers native interrupted writes.
- Limits: accepted capture/trainer links are headless; 033 roster exposure and 115 broad UI are separate. No automatic NPC speech, control transfer or actor knowledge follows from the link. `grimoire.capture` remains external model usage capture.

<a id="slice-051"></a>
### 051 — Ensemble Conversation

- [x] Scheduled first-useful slice ([requirements](sprints/ensemble-conversation.md)).
- Evidence: [`ensemble/plan.py`](../../backend/src/grimoire/ensemble/plan.py) and [`ensemble/run.py`](../../backend/src/grimoire/ensemble/run.py); [`test_ensemble.py`](../../backend/tests/test_ensemble.py) exercises a direct question, grounded interjection, meaningful silence, three separately voiced contributions, audience-safe private remarks, player floor protection, stale cast/control, cancellation and retry accounting.
- Scope / gap: Headless scheduled exchange only: authored bids and private plan traces produce unaccepted proposals, not canonical dialogue. No app/UI (115), TTS or real-time overlap; marker screening is not semantic secrecy certification. See [contract](../ENSEMBLE.md).

<a id="slice-053"></a>
### 053 — Memory Consolidation

- [x] Scheduled first-useful slice ([requirements](sprints/memory-consolidation.md)).
- Evidence: [`memory/view.py`](../../backend/src/grimoire/memory/view.py), [`memorystore/library.py`](../../backend/src/grimoire/memorystore/library.py), [`test_memory.py`](../../backend/tests/test_memory.py) and [`test_memory_store.py`](../../backend/tests/test_memory_store.py) provide durable actor-scoped selections, corrections, stale-selection suppression, evidence provenance and bounded historical views; [`test_memory_recovery.py`](../../backend/tests/test_memory_recovery.py) covers local recovery. [`memory/dossier.py`](../../backend/src/grimoire/memory/dossier.py) consolidates authored, evidence-citing accounts into per-topic dossiers ([`test_memory_dossier.py`](../../backend/tests/test_memory_dossier.py)); [`test_memory_consolidation.py`](../../backend/tests/test_memory_consolidation.py) proves the scenario end to end: an NPC's perceptions across three scenes, a recap of the first two, the unmasking's correction and a backlog recap filed afterwards, through the durable ledger, `TextApi`'s runner wiring, the context inspector and a scripted generated brief. The corrected identity is the only account packed; the obsolete percept and both recaps never reach the pack or prompt; each remembered detail resolves to its exact evidence, scene and editor. [`test_context_memory.py`](../../backend/tests/test_context_memory.py) covers contested accounts, controller and moment mismatches.
- Scope / gap: Bounded first proof. Accounts are authored by the controller (no model or automatic summarization, the app write path is 115's Chronicle page); identity is a topic, not a structured field; no sync adapter; thousands-of-scenes scale (milestone 3) is unmeasured. See [contract](../MEMORY.md).

<a id="slice-054"></a>
### 054 — Scenes Forks And Retcons

- [x] Scheduled first-useful slice ([requirements](sprints/scenes-forks-and-retcons.md)).
- Evidence: [`continuitystore`](../../backend/src/grimoire/continuitystore); [`test_continuitystore.py`](../../backend/tests/test_continuitystore.py); [`test_effect_continuity.py`](../../backend/tests/test_effect_continuity.py); [`test_continuity_forks.py`](../../backend/tests/test_continuity_forks.py). The transferred-key scenario previews downstream possession, actions, declared dialogue, summary and evidence impacts without changing originals. Native source pins and potential scene/event ordering distinguish recorded causality from uncertainty. Bounded authored rehearsals are speculative and model-free; retained forks preserve exact scene envelopes without replaying accepted effects.
- Scope / gap: Director-only headless previews, explicit compatible-source restoration and pinned correction exports for 053; no automatic downstream repair, prose inference, generated continuations, alternative promotion or 115 UI. The scheduled fork/impact proof and original transferred-key proving scenario are met; authored rehearsal strings reuse the impact graph and do not simulate alternative causal futures or close the later promotion milestone. Missing/stale/legacy inputs remain incomplete or refused rather than inferred. See [CONTINUITY.md](../CONTINUITY.md).

<a id="slice-055"></a>
### 055 — Calendar And Clocks

- [x] Scheduled first-useful slice ([requirements](sprints/calendar-and-clocks.md)).
- Evidence: [`calendarstore/library.py`](../../backend/src/grimoire/calendarstore/library.py) and [`CALENDARS.md`](../CALENDARS.md); [`test_calendarstore.py`](../../backend/tests/test_calendarstore.py)::test_twenty_day_proof_preserves_old_scene_and_retries_after_reopen proves explicit 20-day advancement, one deadline flag and unchanged old transcript dates; arithmetic, offline conflict and crash/I/O retry proofs are in `test_calendars.py`, `test_calendarstore_sync.py` and `test_calendarstore_recovery.py`.
- Scope / gap: Headless Gregorian/Hebrew/fixed-year custom chronology with explicit uncertainty resolution and retained-lineage operation receipts. The UI is 115's Chronicle page. No V1 plugin/data import, complex fictional leap rules, parallel schedule engine, automatic trigger effects, downtime or offscreen simulation.

<a id="slice-056"></a>
### 056 — Catalog Composition

- [x] Scheduled first-useful slice ([requirements](sprints/catalog-composition.md)).
- Evidence: [`catalogs`](../../backend/src/grimoire/catalogs), [`test_catalog_scenarios.py`](../../backend/tests/test_catalog_scenarios.py) and [contract](../CATALOGS.md) prove shared pinned character/lore/gear in three worlds, gear exclusion, a setting-local creature, independent quick chats and stable context with 2,000 unselected records. `test_one_shared_bestiary_supports_two_settings_without_importing_a_card_set` proves the inherited bestiary scenario: one pinned shared creature, read from its single canonical file, is bound as a campaign creature actor in two world-attached settings, one through a setting-specific specialization that inherits the rest of the shared card; one setting excludes another shared creature from discovery, only the other campaign opts into a 2,002-record creator card set and binds one character and one lorebook selected from it; that lorebook's lore reaches its actual context pack, while none of the 2,000 unselected lorebooks, which the same scene text would trigger if bound, reaches either campaign's pack.
- Scope / gap: Headless only. No catalog UI (115), package distribution (103), follow-head source upgrades (079) or automatic world catalog attachment; a campaign's catalog opt-in is expressed only as its explicit chat bindings, and exclusions are availability, not access control; context costs are the existing deterministic estimates.

<a id="slice-057"></a>
### 057 — Faction Decision Making

- [x] Scheduled first-useful slice ([requirements](sprints/faction-decision-making.md)).
- Evidence: [`institutions/policy.py`](../../backend/src/grimoire/institutions/policy.py) and [`test_institutions.py`](../../backend/tests/test_institutions.py) prove conflicting groups, explicit canonical membership, leader rejection with retained member dissent, separate accepted assistance and local evidence without teaching a distant chapter. Retry, current membership and NPC-control checks fail closed.
- Scope / gap: Pure headless first slice: explicit leader choice, not autonomous political simulation. No persistent institution adapter, UI, resource/territory simulation, rumor delivery or strategic clock advancement. Acceptance and communication remain separate contracts; see [limits](../INSTITUTIONS.md).

<a id="slice-058"></a>
### 058 — Local Multi PC

- [x] Scheduled first-useful slice ([requirements](sprints/local-multi-pc.md)).
- Evidence: [`play/together.py`](../../backend/src/grimoire/play/together.py), [`play/drafts.py`](../../backend/src/grimoire/play/drafts.py), [`textapi/table.py`](../../backend/src/grimoire/textapi/table.py) and the combined turn in [`scene/model.py`](../../backend/src/grimoire/scene/model.py) (`grimoire.scene-turn/2`); [`test_local_multi_pc.py`](../../backend/tests/test_local_multi_pc.py). Two PCs under separate human controllers post one turn, the cast (or the narrator) answers once in one generation, each post keeps its submitter after reopening, and the NPC stays the director's. An NPC, an unseated or another player's character, a duplicate or empty contribution and an unauthenticated handle are refused with nothing written; a retry returns the same turn; per-post whisper audiences, the owner-only handover with control history, the no-revived-delegation rule, one player holding two PCs, editable/reorderable drafts and the text API's local table are covered.
- Scope / gap: Drafts are held in memory (persistence and interrupted-submission recovery are milestone 2); local players share the owner's screen; a combined turn takes no label, framing or effect; troupe play is milestone 3; the drafting UI is 115. See [contract](../LOCAL_MULTI_PC.md).

<a id="slice-059"></a>
### 059 — Location Topology

- [x] Scheduled first-useful slice ([requirements](sprints/location-topology.md)).
- Evidence: [`topology/index.py`](../../backend/src/grimoire/topology/index.py), [`topologystore/library.py`](../../backend/src/grimoire/topologystore/library.py); [`test_topology.py`](../../backend/tests/test_topology.py), [`test_topologystore.py`](../../backend/tests/test_topologystore.py), [`test_topology_chat.py`](../../backend/tests/test_topology_chat.py) and [`test_topologystore_recovery.py`](../../backend/tests/test_topologystore_recovery.py). Four-place save/reopen, containment, directed/conditional routes, isolated campaign block and same-named imported-town refusal are executable; stale dependencies, authorization, crash and retry are covered.
- Scope / gap: Headless director-only topology, not actor knowledge or scene staging. Weighted routes/hazards, movement/travel consumers, maps (097), semantic merge and UI exit 115 remain open; see [contract](../TOPOLOGY.md).

<a id="slice-060"></a>
### 060 — NPC Theory Of Mind

- [x] Scheduled first-useful slice ([requirements](sprints/npc-theory-of-mind.md)).
- Evidence: [`social_hypotheses/policy.py`](../../backend/src/grimoire/social_hypotheses/policy.py) and [`test_social_hypotheses.py`](../../backend/tests/test_social_hypotheses.py) prove an evidence-attributed mistaken second-order conjecture, bluff selection and confidence/tactic revision while director truth and the mayor’s actual belief remain unchanged. Exact-owner recall, depth/input bounds, evidence and authority refusals are covered.
- Scope / gap: Authored, in-memory hypotheses and proposed tactics only; no semantic inference oracle, persistent ledger adapter, runtime/UI wiring or live social-quality measurement. No provider calls; deeper intrigue is later work. See [contract](../SOCIAL_HYPOTHESES.md).

<a id="slice-061"></a>
### 061 — Private And Local Voice

- [x] Scheduled first-useful slice ([requirements](sprints/private-and-local-voice.md)).
- Evidence: [`speech`](../../backend/src/grimoire/speech), [`test_speech_privacy.py`](../../backend/tests/test_speech_privacy.py) and the [speech contract](../SPEECH.md) give separate STT/TTS selection, explicit unsupported fallback, upload/spending refusal, bounded ephemeral retention/export/deletion and duplicate suppression. [`speech/sphinx.py`](../../backend/src/grimoire/speech/sphinx.py) adds an installed local acoustic recognizer (optional PocketSphinx), validated by [`test_speech_local.py`](../../backend/tests/test_speech_local.py) on synthetic Flite speech under a Python socket guard (no connection, no retention, engine log silenced) and, in CI, in a process with no network at all and measured by [`speech/measure.py`](../../backend/src/grimoire/speech/measure.py) (load time, memory, latency, real-time factor, word error rate; a recorded container run is in the contract). The [`voice` adapter](../../backend/src/grimoire/app/adapters/voice.py) and the Voice settings page ([`pages/voice`](../../backend/src/grimoire/app/static/pages/voice)) offer off or this-device-only input, a separate microphone switch, launch-only transcript retention with delete (recordings are never kept), a recording limit and memory release; [`test_app_voice.py`](../../backend/tests/test_app_voice.py) and [`voice.e2e.mjs`](../../backend/tests/js/voice.e2e.mjs) prove the proving scenario: local-only recognition opens no connection and writes nothing, the microphone off recognizes nothing, and typed play is unaffected (voice ops run outside the library's writer lock, so a long recognition never stalls a core op).
- Scope / gap: First useful slice only. No real microphone, real speakers or phone were tested (the page's capture ran against a stand-in microphone; the engine against computer speech), so accuracy for people and a phone's budget are unmeasured; open dictation of synthetic speech is poor (42% word errors) while a command vocabulary is reliable. No speech output or streaming, and this backend is not yet installed into 067's chat voice strip or run through its `evaluate_audio` gate (the strip still starts unavailable).

<a id="slice-062"></a>
### 062 — Ruleset Action Contracts

- [x] Scheduled first-useful slice ([requirements](sprints/ruleset-action-contracts.md)).
- Evidence: [`rulesets/model.py`](../../backend/src/grimoire/rulesets/model.py), [`rulesets/families.py`](../../backend/src/grimoire/rulesets/families.py) and [`test_rulesets.py`](../../backend/tests/test_rulesets.py). Four concrete D20/WoD/PbtA/Ars action/result shapes validate through one pinned module envelope. Tests preserve the PbtA unresolved partial choice and Ars season/XP cap, reject mismatched families/editions, and prove no-mechanics emits no fake roll. [Research and deferred hooks](../RULESETS.md) distinguish opposed actions, clocks, seasonal conflicts and executable capabilities from universal fields.
- Scope / gap: Complete research/prototype first slice, with narrow reference profiles only. Results remain noncanonical proposals: no dice execution, durable resolution (075), executable hooks, combat (090) or UI (115). Pure repeatability is not an exactly-once stored receipt.

<a id="slice-063"></a>
### 063 — Rumors And Information Flow

- [x] Scheduled first-useful slice ([requirements](sprints/rumors-and-information-flow.md)).
- Evidence: [`test_rumor_scenarios.py`](../../backend/tests/test_rumor_scenarios.py) runs the proving scenario through the scene runner: a witness's faithful retelling, then a distorted letter to a distant director NPC timed 21 days on the campaign's 055 calendar and carried only by a courier route; once it arrives and her belief is admitted, her recorded intention changes from trading to the challenge her agenda gates on that proposition, her brief carries the letter's account and never the true insult, and the insult event, its witness's perception, rulings and the proposition's reported standing are unchanged. [`evidencestore/library.py`](../../backend/src/grimoire/evidencestore/library.py) and [`core/knowledge.py`](../../backend/src/grimoire/core/knowledge.py) give every library reader (scene runner, context packs, campaign API, memory) the queued sends as `Knowledge.dispatches`, so a sender's view never changes on delivery; [`test_rumor_store.py`](../../backend/tests/test_rumor_store.py), [`test_rumors.py`](../../backend/tests/test_rumors.py) and [`test_rumor_recovery.py`](../../backend/tests/test_rumor_recovery.py) prove calendar timing, the overlay's fail-closed cases (damaged or missing rumor ledger) and crash reconciliation.
- Scope / gap: Complete bounded first-useful slice. Belief admission on receipt is the director's explicit act, and delivery conditions are supplied explicitly rather than inferred. The rumor ledger is not synced (a peer without it shows no sends), faction/public-media spread at scale (milestone 3) and UI (115) remain pending. See [contract](../RUMORS.md).

<a id="slice-064"></a>
### 064 — Scenario Preparation

- [x] Scheduled first-useful slice ([requirements](sprints/scenario-preparation.md)).
- Evidence: [`preparation/generate.py`](../../backend/src/grimoire/preparation/generate.py) and [`test_preparation_generation.py`](../../backend/tests/test_preparation_generation.py) generate one scene through the real provider adapter (scripted transport): a metered, approved `planning` call grounded in secret, goal, calendar and choice evidence returns premise, cast, location, questions, clues, tensions, stakes and two directions. The reviewed meeting goes stale when the player decides to leave town; a new request after that choice prepares a different, roadside draft from the updated evidence, and the unplayed meeting never enters evidence (no writer exists). [`preparation/session.py`](../../backend/src/grimoire/preparation/session.py) and [`test_preparation.py`](../../backend/tests/test_preparation.py) own review, replay, rejection and staleness. Invented evidence, uncast or foreign instances, display-name matching, one direction, extra canon fields, truncated, refused, unbudgeted and unparseable replies fail closed.
- Scope / gap: Headless first slice. Callers assemble the evidence snapshot; no store reader, app service or UI (115) wires it. In-memory session only; no linked scenario sets, multi-session kits or durable notes. Credible stakes, open agency and respect for the latest choice are director review, not automatic checks (grounding is checked by evidence ID); one call per explicit request with no aggregate budget cap; no live-model quality or cost was measured. See [contract](../PREPARATION.md).

<a id="slice-065"></a>
### 065 — Scene Workspace

- [x] Scheduled first-useful slice ([requirements](sprints/scene-workspace.md)).
- Evidence: [`textapi/workspace.py`](../../backend/src/grimoire/textapi/workspace.py) (#694) pages the whole library's chats, sources and exact/validated-descendant portrayal comparisons with a continuation fingerprint, and lists campaign and world choosers; [`textapi/navcache.py`](../../backend/src/grimoire/textapi/navcache.py) reuses one validated navigation basis while a metadata stamp of the store is unchanged, shared with the legacy `chats` listing and the uncapped campaign list/hub. Source pages, the campaign hub and world entries link into Chats ([`source/page.js`](../../backend/src/grimoire/app/static/pages/source/page.js), [`campaign/hub.js`](../../backend/src/grimoire/app/static/pages/campaign/hub.js)); [`shell/drafts.js`](../../backend/src/grimoire/app/static/shell/drafts.js) keeps composer drafts. [`test_scene_workspace_js.py`](../../backend/tests/test_scene_workspace_js.py) runs [`workspace.e2e.mjs`](../../backend/tests/js/workspace.e2e.mjs) against a real app server: one campaign chat reached from Chats, its character's exact and derived-portrayal lists, its scenario, its campaign hub, its world (hub link, World chooser, world entry page), with the composer draft intact each time and the chat record unwritten; then a second draft in a chat of a portrayal derived from a catalog character, absent from that character's exact list, present under Include derived portrayals (a same-named unrelated character never is), and reached with its draft. Disabling descendant matching fails it. [`test_workspace.py`](../../backend/tests/test_workspace.py) checks that unchanged pages do not reload the store, that the reused basis equals a rebuild, that an in-process commit or an outside same-size, same-mtime rewrite rebuilds it, and that a load degraded by a one-off read failure is reloaded after its short retry window; [`library.e2e.mjs`](../../backend/tests/js/library.e2e.mjs) checks that a pinned revision's page browses by its pin.
- Scope / gap: First useful proof only, documented in [CHATS](../CHATS.md#scene-workspace-browsing-065) and [SCENE_WORKSPACE](../SCENE_WORKSPACE.md). The stamp walk stays linear in file count and the basis is per process (no cache persisted across restarts); a rewrite that keeps size, both timestamps and inode is not detected, and on Windows (ctime is creation time) nor is an in-place same-size rewrite that restores mtime. A library with a lasting load problem reloads after each two-second retry window. The campaign list reply now grows with the library. Saved filters are device-local and unsynced. Milestones 2–3 (compact status panels, configurable layouts/workspaces) and the sprint's keyboard-only missing-item correction scenario remain later work; no real screen reader or physical device was used.

<a id="slice-066"></a>
### 066 — Type And API Boundaries

- [x] Scheduled first-useful slice ([requirements](sprints/type-and-api-boundaries.md)).
- Evidence: [`textapi/errors.py`](../../backend/src/grimoire/textapi/errors.py) has one typed ApiRefused carrying machine-readable reason and HTTP 400/404/409; [`docs/TEXT_API.md`](../../docs/TEXT_API.md) documents the frozen op/error contract. [`app/static/shell/api.js`](../../backend/src/grimoire/app/static/shell/api.js) defines ApiError preserving reason/status and distinguishing network/bad_response; [`shell/ui.js`](../../backend/src/grimoire/app/static/shell/ui.js) displays the distinct reason without losing drafts. [`test_textapi.py`](../../backend/tests/test_textapi.py) checks invalid payload 400, missing chat 404, stale edits 409 and write-free rejection. Targeted text API and paired offline-turn tests: 18 passed in 33.27s.
- Scope / gap: First useful isolated-boundary proof is satisfied by existing 044/108 implementations regardless sprint attribution; not a claim of repository-wide type migration or generated schemas.

<a id="slice-067"></a>
### 067 — Voice Accessibility And Testing

- [x] Scheduled first-useful slice ([requirements](sprints/voice-accessibility-and-testing.md)).
- Evidence: false-command and noise tests now run on synthetic **audio** through a real offline recognizer, with no always-on microphone. [`speech/capture.py`](../../backend/src/grimoire/speech/capture.py) takes one gesture-opened window (keyboard, pointer or switch) and blocks speech already under way, late, cut-off, multi-segment or empty windows before recognition; [`speech/acoustic.py`](../../backend/src/grimoire/speech/acoustic.py) supplies deterministic quiet, noise, hum, far-talker and mixing degradations; [`evaluation.evaluate_audio`](../../backend/src/grimoire/speech/evaluation.py) measures unintended, wrong and bystander actions, completion and latency and refuses remote or paid backends. 37 synthetic espeak-ng/MBROLA clips ([`fixtures/speech_audio`](../../backend/tests/fixtures/speech_audio)) and 75 cases ([`speech_audio_corpus.py`](../../backend/tests/speech_audio_corpus.py)) run through PocketSphinx 5.0.4 ([`sphinx_recognizer.py`](../../backend/tests/sphinx_recognizer.py)): 0 unintended actions on 28 negatives, 0 wrong actions, 0 of 13 bystander utterances recognized, 72/75 tasks completed; background "delete scene" never acts; quiet and atypical (formant) speakers confirm a safe action by voice or Yes and return to typing ([`test_speech_acoustic.py`](../../backend/tests/test_speech_acoustic.py); unsafe mutants fail). The app's `speech.*` ops ([`adapters/speech.py`](../../backend/src/grimoire/app/adapters/speech.py), [`test_app_speech.py`](../../backend/tests/test_app_speech.py)) and the chat page's voice strip ([`voice.js`](../../backend/src/grimoire/app/static/pages/chat/voice.js), [`voice.test.mjs`](../../backend/tests/js/voice.test.mjs)) add captions, Yes/No review, Back to typing (Esc), Alt+V listen-once and read-aloud with pause and replay. Earlier transcript/event cases remain ([`test_speech_evaluation.py`](../../backend/tests/test_speech_evaluation.py)). See [speech contract](../SPEECH.md).
- Scope / gap: the first-useful proof is synthetic audio and one test recognizer, not real rooms, microphones, accents or disabilities. A bystander who starts promptly inside the person's window is attributed to the person (measured as known limits: an instant command can act, never delete, undo, reroll or post). Still unverified, needing people and devices: a real microphone/speaker run, hands-free campaign play with switch or keyboard-only input, accessibility-user testing (sprint milestone 3), and 061's product backend through `evaluate_audio`.

<a id="slice-068"></a>
### 068 — Actor Specific Inference

- [x] Scheduled first-useful slice ([requirements](sprints/actor-specific-inference.md)).
- Evidence: [`actor_inference`](../../backend/src/grimoire/actor_inference), [`test_actor_inference.py`](../../backend/tests/test_actor_inference.py) and [`test_actor_inference_report.py`](../../backend/tests/test_actor_inference_report.py) provide opt-in actor-private planner/critic calls, baseline generation, conservative budget/cancellation, usage/latency reports and an injected synthetic comparison.
- Runtime/UI adoption: the app's `planning` setting (0–16, off by default) runs one capped, untrusted presentation suggestion before each speaking NPC's reply through `GenerationRuntime`; with it off a turn is still one call per speaking NPC ([`test_presentation_planning.py`](../../backend/tests/test_presentation_planning.py)). `python -m grimoire.capture.v2` makes the billed V2-vs-V0.2.1 comparison one step on 015's capture ([`test_capture_v2.py`](../../backend/tests/test_capture_v2.py), dry run and loopback only).
- Live proof (2026-11-22, labelled): one fresh billed sampled comparison, five samples a side against five measured 0.2.1 captures on `claude-sonnet-4-5-20250929` (90 calls; 53,786 input and 12,594 output tokens), scored with a blind reader's labels, passes "V2 (one call per speaking NPC) against 0.2.1" with no findings ([results](../ACTOR_INFERENCE.md#labelled-comparison-2026-11-22)). Every hard check holds in every sample; each of the three choices is given effect in 5 of 5 samples on both sides; mean cast distinguishability is 0.800 for V2 against 0.667 for 0.2.1 (noise allowance 0.221); mean weighted billed tokens are 4,226.2 against 16,629. The planning experiment fails on `cost_regression` alone (4,226.2 to 9,049.8) and does not decide the slice.
- Scope / limit: the pass came after the choice rule was changed from phrase markers to a reader's labels; under markers this same comparison fails on `ask-ledger`. No label was `ignored` or `negated`, so the labelled choice check separated nothing here. The readers were model subagents, not people, and their blindness rests on how they were briefed. 0.2.1's side leaves out 10 rejected replies and is a lower bound; V2's usage has no capture evidence; five samples a side on one scenario and model is a small sample. History: One billed comparison was run on 2026-11-20 against 015's measured baseline (18 calls, `claude-sonnet-4-5-20250929`) and **the gate failed both ways** ([results](../ACTOR_INFERENCE.md#billed-comparison-2026-11-20)). V2 against 0.2.1: one choice unrealized and `usage_incomplete`, because V2 reached Anthropic through its OpenAI-compatible endpoint, which reports no cached-token counts. Planning against plain V2: a second unrealized choice and a voice regression (cast distinguishability 1.000 to 0.833) for about twice the tokens. Since then V2 calls Anthropic's Messages API, which reports cache counts, and the song choice's markers take its other forms ([what changed](../ACTOR_INFERENCE.md#what-changed-after-the-first-billed-run-2026-11-22)). The 2026-11-22 rerun (18 calls, same baseline) **failed V2 against 0.2.1 again**, on different findings: `choice_negated` on turn 1 (`ask-ledger`, unrealized) and `voice_regression` (cast distinguishability 0.833 to 0.667); `usage_incomplete` is gone ([results](../ACTOR_INFERENCE.md#billed-comparison-2026-11-22)). The planning experiment also failed (`cost_regression`, and the same turn-1 choice). Two single samples failing on different findings is sampling noise, so the comparison can now score several samples per side: every invariant in every sample, each choice by strict majority, voice by mean with a noise allowance of two standard errors at five or more samples a side ([sampled comparison](../ACTOR_INFERENCE.md#sampled-comparison)). The sampled rerun approved on 2026-11-22 **did not run**: the first of its four additional 0.2.1 captures failed in turn 1 with both calls completed, the same uncaptured failure as one 2026-11-20 attempt, and a failed billed step was not retried ([attempt](../evals/V021_BASELINE.md#sampled-capture-attempt-2026-11-22)). Offline, 0.2.1's own `empty_response` check on the second speaker reproduces the same observable failure; the live error kind was not recorded, so the cause is not confirmed. A failed capture now reports 0.2.1's error kind and the shape of each reply ([why](../evals/V021_BASELINE.md#why-turn-1-fails-offline-2026-11-22)). A second approval on 2026-11-22 allowed 10 attempts at the four missing captures: **one succeeded and nine failed with 0.2.1 error `empty_response`**, eight of them on a second speaker's reply with no prose, so the sampled comparison again did not run ([attempts](../evals/V021_BASELINE.md#capture-attempts-2026-11-22-with-the-failure-report)). Scored alone the one new capture has an unrealized choice, which the sampled gate would settle by majority across the side. The capture can now press 0.2.1's own Retry on a reply 0.2.1 rejects as empty, so a sample no longer needs a whole play with no rejection; the rejected replies are reported and kept out of the baseline (offline proof only, not yet run live; [how](../evals/V021_BASELINE.md#retrying-a-rejected-reply-offline-2026-11-22)). The Retry was then run live: three of three captures succeeded (10 Retries pressed), giving five baseline samples, and **the sampled comparison ran and failed** ([results](../ACTOR_INFERENCE.md#billed-comparison-2026-11-22-sampled)). V2 against 0.2.1 has two findings, both on `ask-ledger`: `baseline_invalid` (0.2.1 realizes it in 2 of 5 samples) and `choice_negated` (V2 in 1 of 5). Voice did not regress (mean distinguishability 0.667 to 0.867) and cost did not. The planning experiment failed on `baseline_invalid` and `cost_regression`. 0.2.1's side leaves out 10 rejected replies, so it is a lower bound. `ask-ledger` had been judged on the one phrase `guest ledger`; its markers now take the other names of the book and the acts that hand it to Wren, while a bare `ledger`, the coin taken and other acts a refusal uses still do not count, and `python -m grimoire.capture.v2 --rescore` scores a saved comparison again with no calls ([what changed](../ACTOR_INFERENCE.md#what-changed-after-the-sampled-run-2026-11-22)). The `ask-ledger` markers were then widened and the saved comparison rescored at no cost: 0.2.1 still realizes the choice in 2 of 5 samples and V2 in 2 of 5 (was 1), so the gate still fails on the same two findings, the markers do not explain the failure, and the fresh billed comparison was not run ([rescore](../ACTOR_INFERENCE.md#billed-comparison-2026-11-22-sampled-wider-ask-ledger-markers)). Reading the replies showed why: Oda answers Wren in all 15 plays and refuses in character in 14, as her card tells her to, so the markers tracked only whether a reply said "guest ledger". A choice is now given effect when the scene engages with the player's act, refusal included, and a comparison can be decided by a reader's blind labels (`honored`, `complicated`, `ignored`, `negated`) for every choice instead of by phrase markers, with every hard check unchanged (`--label-sheet`, then `--rescore --labels --label-key`; [why and how](../ACTOR_INFERENCE.md#choices-decided-by-labels-2026-11-22)). 068 is not yet decided under labels. The proving scenario is not established until a run passes V2 against 0.2.1; the planning comparison is an experiment and need not pass. Synthetic lexical quality and estimated/priced token usage cannot close the proving scenario; see [measurement limits](../ACTOR_INFERENCE.md).

<a id="slice-069"></a>
### 069 — Coding Skills Calibration

- [x] Scheduled first-useful slice ([requirements](sprints/coding-skills-calibration.md)).
- Evidence: [`grimoire.calibration`](../../backend/src/grimoire/calibration.py) runs a pinned external deterministic-specialist corpus with three repeat trials, unknown-analysis handling and structural confusion counts. [`grimoire.judgepanel`](../../backend/src/grimoire/judgepanel.py) runs three pinned judges × three trials over a behavior-confirmed labelled corpus, with per-call coverage canaries, served-model pin checks, defect false-positive/negative rates, repeatability and pinned-rubric theory scoring; it reproduces the pinned rubric awarding 100 to unread verdicts and refuses to score them ([calibration report and limits](../CALIBRATION.md)). **Live proof (2026-11-22, parser 6):** the sixth live capture, 109 billed calls (108 planned and one re-ask) on pinned `claude-opus-5-5`, `claude-sonnet-5-5` and `claude-haiku-5-5` judges, scores `proof.established` true with `captured_for_this_parser` true and `capture_parser_version` 6 ([results](../CALIBRATION.md#live-capture-2026-11-22-parser-6)). Defects: all 10 cases settled, panel false-positive rate 0.0 and false-negative rate 0.0, every judge repeatable on 10 of 10. Theory: `ledger_cohesive` 72.5, 95.0 and 67.5 (range 27.5; grades C-, A and D+ do not repeat), `ledger_scrambled` 32.5, 30.0 and 32.5 (range 2.5; F each time), every cohesive trial above every scrambled trial.
- Scope / limit: the proof was established on the sixth capture, after the answer reader and the judge prompt were revised between captures (parser versions 2 to 6) in response to each failure on this same 13-case synthetic corpus; one capture of three trials is a single sample, and the cohesive unit's grade ranged from D+ to A within it. The five earlier captures remain recorded as not established. History: One live, provider-reported capture was run on 2026-11-20 (108 calls; Opus 5.5, Sonnet 5.5 and Haiku 5.5 judges) and `proof.established` is false: `defect_panel_complete` and `theory_panel_scored_and_discriminates` failed ([results](../CALIBRATION.md#live-capture-2026-11-20)). The panel had no false positive or false negative on the 9 defect cases it settled, but one case is unknown, the Sonnet judge gave malformed answers in 13 of 30 defect trials, and the cohesive theory unit was scored in one of three trials. A second capture on 2026-11-22 under parser version 2 (108 calls, same panel) also left `proof.established` false, now on one key only: `theory_panel_scored_and_discriminates` ([results](../CALIBRATION.md#live-capture-2026-11-22)). The defect panel was complete, with all three judges repeatable on all 10 cases and no false positive or false negative, but the pinned rubric rejected the cohesive theory unit's verdicts in two of three trials, where the Sonnet judge gave a step of 0.75 that is not on the rubric's ladder. A third capture on 2026-11-22 under parser version 3 (110 billed calls: 108 planned and 2 re-asks of the Sonnet judge) again left `proof.established` false on `theory_panel_scored_and_discriminates` alone ([results](../CALIBRATION.md#live-capture-2026-11-22-parser-3)). The defect panel was complete with no false positive or false negative; the Haiku judge was inconsistent on one correct case. Both re-asks brought the Sonnet judge onto the ladder and those two cohesive trials scored 80.0 (B-) and 72.5 (C-), but the third cohesive trial was not scored (`citation`: the Haiku judge's lowered step kept no listed line), so the unit is unscored, its grade does not repeat and discrimination is not established. A fourth capture on 2026-11-22 under parser version 4 (110 billed calls: 108 planned and 2 re-asks, of the Haiku and Sonnet judges) again left `proof.established` false on `theory_panel_scored_and_discriminates` alone ([results](../CALIBRATION.md#live-capture-2026-11-22-parser-4)). The cohesive unit was scored in all three trials this time (72.5, 80.0, 72.5; range 7.5; grades C-, B-, C- do not repeat), but the scrambled unit's second trial was not scored (`malformed`: the Opus judge's answer), so that unit is unscored and discrimination is not established. The defect panel was complete with no false positive or false negative. A fifth capture on 2026-11-22 under parser version 5 (111 billed calls: 108 planned and 3 re-asks, two of the Sonnet judge and one of the Haiku judge) again left `proof.established` false on `theory_panel_scored_and_discriminates` alone ([results](../CALIBRATION.md#live-capture-2026-11-22-parser-5)). The scrambled unit was scored in all three trials (22.5, 22.5, 32.5; F each), but the cohesive unit's first trial was not scored (`citation`: the Haiku judge was re-asked and still cited no listed line for a lowered step), and its two scored trials were 62.5 (D-) and 87.5 (B+). The defect panel was complete with no false positive or false negative. Theory discrimination and grade repeatability are not established. Structural wrapper detection is not a defect verdict; no blocking grader is activated.

<a id="slice-070"></a>
### 070 — Multimodal Player Input

- [x] Scheduled first-useful slice ([requirements](sprints/multimodal-player-input.md)).
- Evidence: the chat page's [reference panel](../../backend/src/grimoire/app/static/pages/chat/reference-intent.js) lets a player import a sketch, circle a region with a pointer drag (or type it), name the spot and take the offered draft action ("I hide here (Reference: doorway)") into the composer; nothing is posted until they post. With the post, [attach.js](../../backend/src/grimoire/app/static/pages/chat/attach.js) carries the sketch with the outline drawn on it as the post's picture, with provenance origin `player reference intent` and a note saying it is not a world fact. [reference.e2e.mjs](../../backend/tests/js/reference.e2e.mjs) runs the proving scenario on the real page against a real app server, and [test_reference_intent_page.py](../../backend/tests/test_reference_intent_page.py) checks the library on disk gains only the turn and the post's picture, with no map, actor, scene or campaign record written; [reference_carry.test.mjs](../../backend/tests/js/reference_carry.test.mjs) covers circling, refusals, races and retries. Docs: [SCENE_WORKSPACE](../SCENE_WORKSPACE.md#local-reference-intent-070).
- Scope / gap: No image interpretation: the spot is the one the player circled and named, and no model reads the sketch. Inferred positions/objects needing confirmation (milestone 2), gesture and live multimodal participation (milestone 3), carrying private provenance/rights/corrections and sync of unposted annotations remain. Verified in fakedom only, not a real browser or device.

<a id="slice-071"></a>
### 071 — Theory Driven Simplification

- [ ] Scheduled first-useful slice ([requirements](sprints/theory-driven-simplification.md)).
- Evidence: [Opaque envelope schema policy](../STORAGE.md#opaque-record-schema-policy-071-bounded-slice) removes one repeated validation decision in a verified high-churn module; 51 behavior cases passed before/after, and an executed hypothetical NUL-policy rehearsal required three edits before versus one after with 45 passing cases per variant.
- Evidence (actor change): [Chat role rules](../CHATS.md#role-rules-one-owner-071) make `grimoire.chats.ROLES` the single owner of each role's definition kind and actor mode, removing six scattered decision sites. An executed rehearsal adding a hypothetical creature `companion` role took six edits in two modules before (the two obvious table edits silently wrote a character instance for a creature) and one table entry after; `test_chats_new_role.py` proves the new role's creature actors are created, reused and refused by the one chat writer in one commit, and that a build without the role refuses such chats. `test_chats_compat_071.py` reads, composes and edits a chat library written by the pre-071 code, passing before and after; a 1,152-outcome differential dump matched except doubly invalid hand-edited roster entries, which now report the role first, and unhashable roles, which now refuse instead of raising `TypeError`. V2 imports no Pydantic; the suites pass on CPython 3.11 with only `pyluach`.
- Scope / gap: Not yet run on an Android device or emulator (Termux), so the Android runtime part of the proving scenario remains unverified. Chat roles only: app adapters, quickstart, text API filters and 020's character-only projection keep their own role lists, and world lookup is unchanged.

<a id="slice-072"></a>
### 072 — VN Staging And Cues

- [x] Scheduled first-useful slice ([requirements](sprints/vn-staging-and-cues.md)).
- Evidence: [`app/static/pages/chat/cues.js`](../../backend/src/grimoire/app/static/pages/chat/cues.js); [`chat/staging.js`](../../backend/src/grimoire/app/static/pages/chat/staging.js); [`textapi/views.py`](../../backend/src/grimoire/textapi/views.py) `table_present`; [`backend/tests/js/staging_timeline.test.mjs`](../../backend/tests/js/staging_timeline.test.mjs); [`backend/tests/js/staging.test.mjs`](../../backend/tests/js/staging.test.mjs); [`backend/tests/test_textapi.py`](../../backend/tests/test_textapi.py). An authored cue timeline over kept turns carries blocking (place, outfit art, off stage) and background forward, with per-turn focus, none/fade/move transitions on arrival, reduced motion and plain-text stage directions. Staging is limited to each kept take's historical `present` (on a 041 stage only player characters and heard speakers). The proving scenario stages one character in two outfits and a portrait-only NPC with authored and automatic focus and historical arrival/departure, and switching to the transcript leaves its text and the scene payload unchanged with no library call.
- Scope / gap: Cues are device-local and unsynced; art is the current decorative art for the authored slot, not a historical snapshot. Rule-based or inferred cue suggestions, line-level cues and adaptive cinematic composition (milestones 2–3) are not implemented; real-browser motion and screen-reader output are not certified.

<a id="slice-115"></a>
### 115 — Wave 8 UI Exit: Reliable Campaign Play

- [x] Scheduled first-useful slice ([requirements](sprints/wave-8-ui-exit.md)).
- Evidence: [`app/adapters/chronicle.py`](../../backend/src/grimoire/app/adapters/chronicle.py) with [`test_app_chronicle.py`](../../backend/tests/test_app_chronicle.py), [`js/chronicle.e2e.mjs`](../../backend/tests/js/chronicle.e2e.mjs) and [`js/chronicle.test.mjs`](../../backend/tests/js/chronicle.test.mjs): a campaign's Chronicle page, linked from its hub, offers the director the 055 clock (start, schedule, advance; each change reviewed, a stale review refused, a retry a no-op, crossed deadlines flagged) and writes 053 accounts for a chat's cast, citing only evidence the hub shows for that character. Its coverage table ([CHRONICLE.md](../CHRONICLE.md)) maps every Wave 8 user-facing first slice to its screen, test and failure behavior, and every one is on a screen:
  - World ([WORLD.md](../WORLD.md); [`app/adapters/world`](../../backend/src/grimoire/app/adapters/world), [`test_app_world.py`](../../backend/tests/test_app_world.py), [`js/world.e2e.mjs`](../../backend/tests/js/world.e2e.mjs)): the director's places (059), rumors (063), faction decisions (057) and NPC minds (060).
  - Forks and retcons ([FORKS.md](../FORKS.md); [`app/adapters/forks.py`](../../backend/src/grimoire/app/adapters/forks.py), [`test_app_forks.py`](../../backend/tests/test_app_forks.py), [`js/forks.e2e.mjs`](../../backend/tests/js/forks.e2e.mjs)): divergent offline scenes kept side by side until the director picks one (049), and a fork or retcon previewed before it is committed, with no effect applied twice (054).
  - Prep ([PREP.md](../PREP.md); [`app/adapters/prep`](../../backend/src/grimoire/app/adapters/prep), `test_app_prep_*.py`, [`js/prep.e2e.mjs`](../../backend/tests/js/prep.e2e.mjs)): source catalogs and what each chat binds (056), a ruleset action checked against its contract (062) and one prepared scene that is never canon (064), off until the owner switches it on.
  - Table ([TABLE.md](../TABLE.md); [`app/adapters/table.py`](../../backend/src/grimoire/app/adapters/table.py), [`companions.py`](../../backend/src/grimoire/app/adapters/companions.py), [`ensemble.py`](../../backend/src/grimoire/app/adapters/ensemble.py), [`test_app_table.py`](../../backend/tests/test_app_table.py), [`test_app_companions.py`](../../backend/tests/test_app_companions.py), [`test_app_ensemble.py`](../../backend/tests/test_app_ensemble.py) and their `js/*.e2e.mjs`): captured companions (050), several NPCs answering at once (051) and two players at one screen (058).
- Scope / gap: every proof is synthetic: fakedom against a real app server and scripted transports, with no real provider called. Refused, stale-review, privacy and focus-on-redraw cases are tested there; a real browser, a screen reader and a phone are not, so the sprint's own acceptance pass is unverified and Wave 8 stays open on it and on 068, 069 and 071. Optional milestones each page names as not available (detaching a catalog binding, package distribution, running or accepting a multi-NPC exchange) are not implemented.

<a id="wave-9"></a>
## Wave 9

073 (a hypothetical NPC reply), 074 (downtime), 075 (recorded rolls), 076 (offscreen plan steps), 077 (a cited commitment ledger), 078 (private attitudes from each holder's own evidence), 079 (source upgrade previews), 080 (dictation into the composer with a stand-in recognizer), 081 (story threads from promise to canon ending), 082 (read-only world audits), 083 (cast voices reading accepted text), 084 (reviewed transcript transfer), 085 (draft context preview), 086 (validated module authoring with pinned revisions) and 087 (world authoring proposals accepted in part) meet their first slices, and UI exit 116 puts every one of them on a screen; 116's real-browser, screen-reader and phone pass is unverified, so the wave's exit gate stays open.

<a id="slice-073"></a>
### 073 — Auxiliary Writing Tools

- [x] Scheduled first-useful slice ([requirements](sprints/auxiliary-writing-tools.md)).
- Evidence: [`play/hypothetical.py`](../../backend/src/grimoire/play/hypothetical.py) `imagine`; [`app/adapters/play_imagine.py`](../../backend/src/grimoire/app/adapters/play_imagine.py) `play.imagine`; [`app/static/pages/chat/imagine.js`](../../backend/src/grimoire/app/static/pages/chat/imagine.js); [`backend/tests/test_play_hypothetical.py`](../../backend/tests/test_play_hypothetical.py); [`backend/tests/test_app_play_imagine.py`](../../backend/tests/test_app_play_imagine.py); [`backend/tests/js/imagine.test.mjs`](../../backend/tests/js/imagine.test.mjs); [`backend/tests/test_imagine_page.py`](../../backend/tests/test_imagine_page.py) with [`js/imagine.e2e.mjs`](../../backend/tests/js/imagine.e2e.mjs); [CHAT_PLAY](../CHAT_PLAY.md#a-hypothetical-reply). A hypothetical reply reads the player's line as the next post would be read, briefs one present NPC as the next turn's generation would (the same prompt a real post of that line gets: its own knowledge, only what it heard, the line included), makes one screened `npc_generation` call and writes nothing; the answer is marked `canonical: false`. It is refused as a real reply would be (paused, unseated, session-zero limits before and after the call, no model), and also while a turn is open, for a typed table request, and when the NPC would not hear the line. The proving scenario asks how an NPC might take a confession, copies the reply from a card marked "Hypothetical · not in the story", discards it, and posts the player's own line: the composer's draft is never touched, the library gains only that post's turn, and the next prompt holds neither the confession nor the reply.
- Scope / gap: The only way into the story is the player's own post: there is no explicit accept action that inserts a hypothetical as a post after review (milestone 2). Polishing the player's own draft (the rest of milestone 1) and multilingual or style variants (milestone 3) are not implemented. A hypothetical asks one NPC once, with no decision call, presentation suggestion or continuity review; its calls and tokens are shown on its card but not priced, and the per-chat cost totals (built from stored takes) leave them out. Tested under fakedom and against a scripted model only; no real browser, clipboard or billed provider run.

<a id="slice-074"></a>
### 074 — Downtime And Long Activities

- [x] Scheduled first-useful slice ([requirements](sprints/downtime-and-long-activities.md)).
- Evidence: [`downtimestore/library.py`](../../backend/src/grimoire/downtimestore/library.py) and [`DOWNTIME.md`](../DOWNTIME.md); [`test_downtimestore.py`](../../backend/tests/test_downtimestore.py)::test_twenty_day_study_completes_and_advances_time_once_even_after_reopen proves a 20-day study completing with its outcome, one calendar advance and deadline flag, and a retry after reopen that adds neither time nor progress; partial effort during travel, replay tampering, offline conflicts and crash/I/O-error recovery are in `test_downtimestore.py`, `test_downtimestore_sync.py` and `test_downtimestore_recovery.py`.
- Scope / gap: Headless milestone 1 only: compressed-narration activities with effort requirements, progress, completion and abandonment on the 055 calendar. Its screen is 116's Time page. No supplies or food checks, deadlines that interrupt a stretch, overlapping commitments, pauses, ruleset study tables (Ars Magica seasons), played-out interim scenes, or controller authority for the actor's choice.

<a id="slice-075"></a>
### 075 — Mechanical Resolution

- [x] Scheduled first-useful slice ([requirements](sprints/mechanical-resolution.md)).
- Evidence: [`rolls/model.py`](../../backend/src/grimoire/rolls/model.py), [`rolls/codec.py`](../../backend/src/grimoire/rolls/codec.py) and [`rollstore/library.py`](../../backend/src/grimoire/rollstore/library.py); [`test_rollstore.py`](../../backend/tests/test_rollstore.py), [`test_rollstore_recovery.py`](../../backend/tests/test_rollstore_recovery.py) and [`test_rolls.py`](../../backend/tests/test_rolls.py). Milestone 1: a 5e Stealth check by a player character, backed by the player's own action and handle, draws its d20 once and appends the faces to the `rolls/<campaign>` authority ledger before returning them. The roll's 003 resolution makes `review_narration` reject a narration retry that turns the failure into a success (`contradicts_resolution`); asking again, or after reopening, reads the same failure back and draws no die. The ledger stores faces only and replay re-derives each result with 062's profile, so a forged result or a second roll of one request is `LedgerInvalid`; the fault harness shows a roll is on record whole or not at all. WoD fixed-difficulty pools and PbtA moves roll through the same interface with their own result shapes. Docs: [ROLLS](../ROLLS.md).
- Scope / gap: Its screen is 116's Rules page; no scene-runner wiring (milestone 3). The action's DC, modifier and pool are the caller's, not read off a sheet, and legality is not checked; the selected module is passed by the caller. WoD opposed pools and a PbtA partial's recorded choice (milestone 2), durable effects, conditions and action journals (milestone 3) remain; 029 does not yet refuse to frame a rolled attempt, and nothing yet reviews narration against both libraries' resolutions; no-re-roll holds per attempt, not per turn (a new contribution or director request id is a new roll), until the milestone-3 runner derives attempts from the turn.

<a id="slice-076"></a>
### 076 — Offscreen World Events

- [x] Scheduled first-useful slice ([requirements](sprints/offscreen-world-events.md)).
- Evidence: [`offscreen/schedule.py`](../../backend/src/grimoire/offscreen/schedule.py), [`offscreenstore/library.py`](../../backend/src/grimoire/offscreenstore/library.py) and [`OFFSCREEN.md`](../OFFSCREEN.md); [`test_offscreen.py`](../../backend/tests/test_offscreen.py)::test_rival_plan_progresses_during_twenty_days_of_travel advances a guild plan adopted under its 057 decision across a 20-day calendar advance (two steps flagged at their own due moments, one pending); [`test_offscreenstore.py`](../../backend/tests/test_offscreenstore.py) proves the native once-only skip, reopen retry, fail-closed replay and crash/I/O recovery. Budget deferral, deadline outcomes, ordering and the no-roster/no-model boundary are in `test_offscreen.py`.
- Scope / gap: Headless first milestone: exact-duration plan steps only, director-facing developments that deliver no knowledge or accepted effect. Its screen is 116's Time page. No model-backed or narrated developments, causal branching/hidden-consequence trees, multi-process cost measurement, plan withdrawal or persistent institutions.

<a id="slice-077"></a>
### 077 — Quests And Commitments

- [x] Scheduled first-useful slice ([requirements](sprints/quests-and-commitments.md)).
- Evidence: [`commitments/`](../../backend/src/grimoire/commitments) (pure ledger, fold and codec), [`commitmentstore/library.py`](../../backend/src/grimoire/commitmentstore/library.py) and [`COMMITMENTS.md`](../COMMITMENTS.md); [`test_commitment_scenarios.py`](../../backend/tests/test_commitment_scenarios.py)::test_the_refusal_and_its_deadline_stay_on_the_record and ::test_later_narration_that_claims_the_mission_done_is_a_contradiction prove the proving scenario across three scenes and a reopened store: a player character's backed refusal and the 055 deadline stay recorded past the deadline, recording it fulfilled is refused, and the referee's new `fulfills` check reports a material contradiction. An accepted promise running overdue, a 021 retcon unwinding a step, a cited event still syncing (uncertain, never material), voids and every authority refusal are in `test_commitmentstore.py` and `test_commitments.py`.
- Scope / gap: Milestone 1 plus milestone 2's recorded fulfilment, partial completion and abandonment, each citing 020 objective events. Its screen is 116's Time page. No labeller or runner capture of `fulfills` claims (the extractor offers no commitment ids yet), no branching goals, quest stages, dependencies or planning aids (milestone 3), no delegation or transfer of a commitment, and no ledger compaction: the ledger shares `scope.json`'s native size cap with the calendar.

<a id="slice-078"></a>
### 078 — Relationships And Reputation

- [x] Scheduled first-useful slice ([requirements](sprints/relationships-and-reputation.md)).
- Evidence: [`relationships/policy.py`](../../backend/src/grimoire/relationships/policy.py) admits a director-authored NPC attitude (trust, affection, fear, rivalry, resentment or debt toward one actor or group, a narrative account and an optional degree) only from the holder's own confirmed evidence or beliefs at that moment, at least one of which overtly concerns the target; perceptions, participation, membership and other actors' evidence never count. [`test_relationships.py`](../../backend/tests/test_relationships.py) runs the proving scenario: an insulted envoy resents and distrusts the newcomer, a dockhand who overheard likes them, two absent guild members hold nothing, and one comes to resent them only after the envoy's letter arrives; admission writes no knowledge. Groups hold no attitudes, a player taking an NPC over does not inherit its attitudes as their own, and supersession history, idempotent retries, future-dated changes, authority refusals and bounds are covered. See [contract](../RELATIONSHIPS.md).
- Scope / gap: Authored, in-memory per-holder attitudes only: no community reputation with uncertainty (milestone 3), change of allegiance, persistence, brief/goal consumption or narrator proposals; 116's Attitudes page checks one, never saved. No provider calls.

<a id="slice-079"></a>
### 079 — Source Upgrades And Dependencies

- [x] Scheduled first-useful slice ([requirements](sprints/source-upgrades-and-dependencies.md)).
- Evidence: [`sourceupgrades`](../../backend/src/grimoire/sourceupgrades), [contract](../SOURCE_UPGRADES.md) and [`test_source_upgrades.py`](../../backend/tests/test_source_upgrades.py) prove read-only removal and update previews that resolve every reference to a source by its exact qualified id: removing a shared cast lists its chats, actors, portrayals, links and catalog references as missing and names neither of two namesake Maras (one in a lookalike source stored under the cast's folder); an update that swaps two catalogs' names and members keeps references from two world catalogs listing them in opposite orders on their own ids, pinned rows `unchanged` with the newer head offered, following chats and actors `follows_head`; edited bytes at a pinned revision and dropped revisions are flagged. Optional source dependencies are declared, pinned to a version digest, reported (`pinned`/`drifted`/`following`/`missing`) and re-pinned by a guarded manifest write.
- Scope / gap: Headless and preview-only: no applying an update or removal, rollback, re-pinning of non-actor bindings (042 rebases actors), recursive dependencies; its screen is 116's Authoring page.

<a id="slice-080"></a>
### 080 — Speech To Draft

- [x] Scheduled first-useful slice ([requirements](sprints/speech-to-draft.md)).
- Evidence: the chat page's **Dictate** ([`dictate.js`](../../backend/src/grimoire/app/static/pages/chat/dictate.js)) records through 061's on-device route (the `dictation.*` ops in [`adapters/dictation.py`](../../backend/src/grimoire/app/adapters/dictation.py) wrap `voice.*`'s session, capture token and recognizer) and puts what was heard in the composer as unsent text; only Post posts, and "post it" is answered, never acted on. [`speech/dictation.py`](../../backend/src/grimoire/speech/dictation.py) revises the draft with fidelity first: verbatim words always shown, a spoken correction ("no, I meant the west gate") replaces only the part of the last dictated passage it lines up with, "scratch that" removes it, each with the words-as-said reading one press away, Undo, and scene names only suggested ([`test_speech_dictation.py`](../../backend/tests/test_speech_dictation.py)). [`dictate.e2e.mjs`](../../backend/tests/js/dictate.e2e.mjs) runs the proving scenario on the real page against a real app server: an invented name dictated, corrected to the west gate, "post it" ignored, the name typed over, then Post; [`test_app_dictation.py`](../../backend/tests/test_app_dictation.py) checks the library on disk gained nothing until Post and then exactly the one turn, refusals and stale recordings, and the installed engine on synthetic speech. [`dictate.test.mjs`](../../backend/tests/js/dictate.test.mjs) covers Cancel/Esc/leaving, typing during recognition and stale offers. Docs: [SPEECH](../SPEECH.md#speech-to-draft-080).
- Scope / gap: verified with a stand-in recognizer and synthetic Flite speech only; a real microphone, room and voice are untried. US English only (the bundled model); no streaming partials, spoken punctuation, per-word confidence, recognizer vocabulary for scene names or mixed speech/typing (milestones 2–3). Corrections line up by shared words or sound, an untuned heuristic; the words-as-said reading and Undo are the safety net.

<a id="slice-081"></a>
### 081 — Story Graph And Navigation

- [x] Scheduled first-useful slice ([requirements](sprints/story-graph-and-navigation.md)).
- Evidence: [`story/`](../../backend/src/grimoire/story/) (pure, read-only threads over 020's ledger), [`app/adapters/story.py`](../../backend/src/grimoire/app/adapters/story.py) (`story.threads`, `story.thread`) and the [Story threads page](../../backend/src/grimoire/app/static/pages/story/), linked from the campaign hub; [`test_story_thread.py`](../../backend/tests/test_story_thread.py), [`test_app_story.py`](../../backend/tests/test_app_story.py), [`test_story_page.py`](../../backend/tests/test_story_page.py) with [`js/story.e2e.mjs`](../../backend/tests/js/story.e2e.mjs), and [`js/story.test.mjs`](../../backend/tests/js/story.test.mjs). An early promise (a proposition) is found by its words, by the event that ended it or by a character, and followed through every scene that records it to canon's ruling and the events it rests on; each entry is graded confirmed, belief, proposal or revoked and links back to its turn (a set-aside turn is said, not linked). Reversed rulings, beliefs against canon and rulings resting on revoked events are named contradictions. The table's view is built from the player's own knowledge alone (what their characters heard, passed on, saw and concluded): no standing, ruling, event, sender or other character's evidence, and a proposition it never heard of is refused like a missing one.
- Scope / gap: Associations are explicit ledger links only (no inference from text); no branch comparison, annotation or interactive causal timeline (milestones 2 and 3); 077's commitment ledger is not read yet (a promise is a ledger proposition). See [contract](../STORY.md).

<a id="slice-082"></a>
### 082 — Agentic Investigations

- [x] Scheduled first-useful slice ([requirements](sprints/agentic-investigations.md)).
- Evidence: [`investigations/job.py`](../../backend/src/grimoire/investigations/job.py)::run_job runs a worker's list/read/report actions within a step, read, finding and time budget, checks cancellation before every action, and keeps a finding only when every citation is a record the job read, at the same revision and etag, with a field that exists and a verbatim quote ([`evidence.py`](../../backend/src/grimoire/investigations/evidence.py)). [`investigationstore/service.py`](../../backend/src/grimoire/investigationstore/service.py)::InvestigationService grants the job `inspect` only over its source to its own principal, gives the read-only [`WorldToolbox`](../../backend/src/grimoire/investigationstore/toolbox.py) an untrusted handle that authorizes every read, revokes the grant however the job ends, and reviews findings for stale evidence. The deterministic [`ConsistencyAuditor`](../../backend/src/grimoire/investigations/auditor.py) reports dangling references, possible duplicates and missing links. [`test_investigation_store.py`](../../backend/tests/test_investigation_store.py) runs the proving scenario: a missing guild link and a possible duplicate, each cited, no file changed, and a cancelled run that keeps its finding and writes nothing; it also covers the audit trail, scope denials, lying workers and staleness. Docs: [INVESTIGATIONS](../INVESTIGATIONS.md).
- Scope / gap: No model worker, persistence or resumption, and no process boundary for outside workers; the auditor's checks are lexical, and review does not mark a dangling-reference finding stale when the missing target is created. Proposed repairs (milestone 2), resumable jobs and user permission policy (milestone 3) remain; its screen is 116's Authoring page.

<a id="slice-083"></a>
### 083 — Character Voice Performance

- [x] Scheduled first-useful slice ([requirements](sprints/character-voice-performance.md)).
- Evidence: a scene's **accepted** text is now performed in separate voices. [`voicecast`](../../backend/src/grimoire/voicecast) casts a local voice to the narrator (per campaign or every campaign), a character (any revision, or one pinned revision) or one campaign actor, with rights and consent recorded on each entry (`licensed`/`consented` need a note). [`plan_performance`](../../backend/src/grimoire/voicecast/plan.py) cues each non-private post and the kept take's table-heard lines, choosing each line's voice from the revision and voice profile the line **recorded** (never the source's head: an outfit cast on its own speaks in its own voice, otherwise in its base's), and lists every rule considered with a `why` sentence. An uncast speaker stays text, never another speaker's voice, and the accepted text and its digest are never changed. [`render_performance`](../../backend/src/grimoire/voicecast/render.py) makes one synthesis call per voiced cue with timings, and leaves a cue text when audio is off, the script is too long, or the engine, voice, synthesis or WAV fails; a fingerprint keeps windows in step and a forked chat is refused. The default engine is `ffmpeg`'s local Flite ([`flite.py`](../../backend/src/grimoire/voiceengines/flite.py)): no network, account or bill. The casting is one etag-checked file under `config/` ([`voicecaststore`](../../backend/src/grimoire/voicecaststore/__init__.py), crash-explored). The app's `voicecast.*` ops ([`adapters/voicecast.py`](../../backend/src/grimoire/app/adapters/voicecast.py)) read, cast, uncast, plan and render a chat. Proven by [`test_voice_performance.py`](../../backend/tests/test_voice_performance.py) (two NPCs and a narrator in their own voices, an outfit/revision switch, audio off, a disputed choice explained), [`test_voicecaststore.py`](../../backend/tests/test_voicecaststore.py) and [`test_app_voicecast.py`](../../backend/tests/test_app_voicecast.py), whose real Flite test runs in CI's voice job, including with no network. See [voice casting](../VOICE_CASTING.md).
- Scope / gap: a chat's Listen (116) plays a performance. Not yet built: author-controlled pronunciation, prosody and expression (milestone 2); mood and inflection cues (milestone 3); casting sync between devices; and an engine with licensed or consented voices. Still unverified, needing people: whether the Flite voices are told apart by ear in a real listening run.

<a id="slice-084"></a>
### 084 — Cross Campaign Scene Transfer

- [x] Scheduled first-useful slice ([requirements](sprints/cross-campaign-scene-transfer.md)).
- Evidence: [`scenetransfer/library.py`](../../backend/src/grimoire/scenetransfer/library.py) `SceneTransfer`; [`scenetransfer/history.py`](../../backend/src/grimoire/scenetransfer/history.py); [`backend/tests/test_scene_transfer.py`](../../backend/tests/test_scene_transfer.py); [SCENE_TRANSFER](../SCENE_TRANSFER.md). A scan lists every origin actor with the target's instances of the same definition entity as its only reuse candidates and same-named other entities as namesakes. A plan refuses an undecided actor, a namesake or other-entity reuse, two actors merged into one and a second persona. It then writes one new 107 chat in the target campaign, with new or reused actors, and copies the history as 036 transcript pages. A post is copied only when every carried-over origin actor heard it; whispers and struck or withdrawn lines are never copied, and accepted effects and rulings are reported as left in the origin. The commit re-checks the origin's chat, pages and turns. The proving scenario copies Mara Vell's played chat into another campaign: the copy gets a new chat id, Mara becomes a new actor while a same-named alternate portrayal there stays distinct and cannot be reused, the origin campaign's files are byte for byte unchanged, the target holds no accepted event, and the target's runner generates from the copied history without the whisper or the struck line (scripted fakes).
- Scope / gap: Transcript only. Reviewed state and asset transfer, chronology mapping beyond "the copy comes first" and missing-art presentation (milestone 3) are not implemented; private posts are omitted rather than carried with their audience. Its screen is 116's Copy into another campaign, from a chat's Details.

<a id="slice-085"></a>
### 085 — Live Context Preview

- [x] Scheduled first-useful slice ([requirements](sprints/live-context-preview.md)).
- Evidence: [`backend/src/grimoire/play/preview.py`](../../backend/src/grimoire/play/preview.py)::preview_context; [`backend/src/grimoire/play/context_view.py`](../../backend/src/grimoire/play/context_view.py)::context_view; [`backend/src/grimoire/app/inference.py`](../../backend/src/grimoire/app/inference.py) (`providers.preview_context`); [`backend/src/grimoire/app/static/pages/providers/context.js`](../../backend/src/grimoire/app/static/pages/providers/context.js); [`backend/tests/test_context_preview.py`](../../backend/tests/test_context_preview.py)::test_a_draft_previews_the_recalled_promise_and_triggered_lore_without_any_write; [`backend/tests/test_context_preview.py`](../../backend/tests/test_context_preview.py)::test_a_recalled_memory_the_budget_sheds_is_a_warning_with_its_line; [`backend/tests/test_context_preview.py`](../../backend/tests/test_context_preview.py)::test_an_npc_that_would_not_hear_the_draft_keeps_its_saved_context.
- Scope / gap: Milestone 1 at its bounded first-proof boundary: an explicit, owner-only, read-only preview of one NPC's context with an unsent draft read as `post` reads it, triggered lore (exact) and memories sharing the draft's words (an estimate, English stoplist), shed recalls flagged; the posted turn's context equals the preview. The preview records no submitted request. [Sprint 093](#slice-093) covers opt-in capture of a completed NPC request during generation. No director or player-character preview, no phrasing deltas (milestone 2), no incremental previews (milestone 3). The chat composer's Preview context (116) is its entry point.

<a id="slice-086"></a>
### 086 — Mechanics Module Authoring

- [x] Scheduled first-useful slice ([requirements](sprints/mechanics-module-authoring.md)).
- Evidence: [`mechanics/module.py`](../../backend/src/grimoire/mechanics/module.py), [`mechanics/sheet.py`](../../backend/src/grimoire/mechanics/sheet.py), [`mechanics/expr.py`](../../backend/src/grimoire/mechanics/expr.py) and [`mechanicsstore/store.py`](../../backend/src/grimoire/mechanicsstore/store.py), with [`test_mechanics_authoring.py`](../../backend/tests/test_mechanics_authoring.py), [`test_mechanicsstore.py`](../../backend/tests/test_mechanicsstore.py) and [`test_mechanicsstore_recovery.py`](../../backend/tests/test_mechanicsstore_recovery.py). An author drafts a module (sheet types, derived values, named checks) as an owned JSON file kept exactly as saved; validation lists the problems it finds by path with did-you-mean hints, checks every formula name and type statically, applies d20/pool family shapes and refuses executable hooks (007). Only a module with no problem publishes, as an immutable content-named revision; a malformed draft cannot publish, load or bind. Sheets and recorded-dice checks pin the revision: the proving scenario edits a module, a fresh check changes and the earlier record still confirms under its own revision and is never re-graded. V0.2.1's d20-basic/pool-basic ship as templates. [Contract](../MECHANICS_AUTHORING.md).
- Scope / gap: First slice. Its editor is 116's Rules page. No campaign selection of a published revision, compatibility/migration preview (milestone 2), interactive rule tests (3), rules compilation (4) or durable roll journal (075); `ref` fields, creation pools and advancement are not yet expressible.

<a id="slice-087"></a>
### 087 — World Authoring Assistant

- [x] Scheduled first-useful slice ([requirements](sprints/world-authoring-assistant.md)).
- Evidence: [`authoring`](../../backend/src/grimoire/authoring) holds bounded proposals of `location`/`organization` candidates with `individual`/`template`/`brainstorm` roles, `road`/`within` links grounded in pinned world refs, namesake keys and the metered, approved PLANNING proposer whose untrusted reply cannot invent records. [`authoringstore`](../../backend/src/grimoire/authoringstore) reviews a proposal for duplicates and broken links and writes only the accepted subset, as `grimoire.entity/0` records plus a world [topology](../TOPOLOGY.md) revision, through one reviewed [change set](../CHANGESETS.md) (which gains an optional create `schema`). [`test_authoringstore.py`](../../backend/tests/test_authoringstore.py) proves the scenario: of three suggested linked towns two are accepted and written with their road and containment links queryable both ways; the third and a brainstorm are not stored; the suggested guild is surfaced as a namesake of the existing one instead of created; stale reviews, moved endpoints, manifest races and an untrusted writer without approvals write nothing. [`test_authoring_generation.py`](../../backend/tests/test_authoring_generation.py) runs the same acceptance from a scripted provider reply over the real adapter. See [AUTHORING](../AUTHORING.md).
- Scope / gap: Milestone 3 (seeded larger regions), campaign individuals, other record kinds, persisted pending proposals, factual canon-conflict detection, catalog-composed retrieval remain; its screen is 116's Authoring page.

<a id="slice-116"></a>
### 116 — Wave 9 UI Exit: Mechanics, Authoring and Audio

- [x] Scheduled first-useful slice ([requirements](sprints/wave-9-ui-exit.md)).
- Evidence: five merges from #756, each over the merged domain services with no store of its own, every write reviewed first and made as reviewed. A campaign's Time page ([TIME.md](../TIME.md); [`app/adapters/time`](../../backend/src/grimoire/app/adapters/time), [`test_app_time.py`](../../backend/tests/test_app_time.py), [`js/time.e2e.mjs`](../../backend/tests/js/time.e2e.mjs), [`js/time.test.mjs`](../../backend/tests/js/time.test.mjs)) holds downtime (074), offscreen plans (076) and commitments (077), and its coverage table maps every Wave 9 user-facing first slice (073 to 087) to its screen, test and failure behavior; every one is on a screen:
  - In a chat ([LISTEN.md](../LISTEN.md); [`app/adapters/voices.py`](../../backend/src/grimoire/app/adapters/voices.py), [`test_app_listen.py`](../../backend/tests/test_app_listen.py), [`js/listen.e2e.mjs`](../../backend/tests/js/listen.e2e.mjs)): Listen, the kept lines in their cast voices with voices cast on Voices (083), and Preview context in the composer (085); Imagine (073), Dictate (080) and Story threads (081) were already on screens.
  - Rules ([RULES_PAGE.md](../RULES_PAGE.md); [`app/adapters/rules`](../../backend/src/grimoire/app/adapters/rules), [`test_app_rules.py`](../../backend/tests/test_app_rules.py), [`js/rules.e2e.mjs`](../../backend/tests/js/rules.e2e.mjs)): a mechanics module drafted, checked by path, saved and published as reviewed, with a revision's sheet filled and a check graded, never saved (086); and a campaign's rolls, reviewed, drawn once, recorded and read back on retry (075).
  - Authoring ([AUTHORING_PAGE.md](../AUTHORING_PAGE.md); [`app/adapters/authoring`](../../backend/src/grimoire/app/adapters/authoring), [`test_app_authoring.py`](../../backend/tests/test_app_authoring.py), [`js/authoring.e2e.mjs`](../../backend/tests/js/authoring.e2e.mjs)): two of three suggested linked towns accepted and written as reviewed, the suggestion behind the approved estimate and off unless switched on (087), the read-only audit (082) and upgrade previews with optional dependencies (079).
  - A chat's Details ([TRANSFER_PAGE.md](../TRANSFER_PAGE.md), [ATTITUDES_PAGE.md](../ATTITUDES_PAGE.md); [`app/adapters/transfer.py`](../../backend/src/grimoire/app/adapters/transfer.py), [`attitudes.py`](../../backend/src/grimoire/app/adapters/attitudes.py), [`test_app_transfer.py`](../../backend/tests/test_app_transfer.py), [`test_app_attitudes.py`](../../backend/tests/test_app_attitudes.py)): a chat's transcript copied into another campaign with every actor's identity reviewed (084), and an NPC's attitude checked against its own evidence, never saved (078).
- Scope / gap: every proof is synthetic: fakedom against a real app server and scripted transports, with no real provider called. Refused, stale-review, retry, privacy and focus cases are tested there; a real browser, a screen reader and a phone are not, so the sprint's own acceptance pass is unverified and Wave 9 stays open on it. 086 keeps no sheet, so a filled sheet and a graded check are shown as not saved. Optional milestones each page names as not available (previewing or applying a source update, a model auditor, persisted proposals, narration review of a roll) are not implemented.

<a id="wave-10"></a>
## Wave 10

088 provides a campaign setting for when the hub offers obstacles. 089 lets actors learn fictional abilities independently of their source. 090 records recoverable tactical turns under one reference module. 091 interrupts chat playback and keeps manual and pause-ended recordings editable before posting. 092 supports a sealed mystery with independently sufficient clues and a lead outside the suggestions. 095 meets the bounded headless trade/craft proof through counted holdings. The remaining domain slices and UI exit 117 are open.

<a id="slice-088"></a>
### 088 — Campaign Tuning

- [x] Scheduled first-useful slice ([requirements](sprints/campaign-tuning.md)).
- Evidence: [Obstacle pacing](../CAMPAIGN_HUB.md#obstacle-pacing-088) sets a campaign preference and offers 040 obstacles in the live hub. The [API proof](../../backend/tests/test_campaignapi_pacing.py) follows three actions through the fast and slow modes. Taking each offered obstacle produces three completed attempts versus one, and the same 075 roll yields the same result using the same 062 profile and die face. An existing roll survives a setting edit byte for byte. The [store tests](../../backend/tests/test_campaign_pacing_store.py) cover old scopes, repair, stale writes, and unresolved scope conflicts. The [page test](../../backend/tests/js/campaign.e2e.mjs) keeps the player's manual choice across a pacing save and exercises the existing labelling confirmation on an app server.
- Scope / gap: Cadence applies to solo public actions and offers only unused obstacles open at sequence zero. The proof uses synthetic data and scripted labelling. Additional controls, adaptive pacing, and the rest of UI exit 117 remain open.

<a id="slice-089"></a>
### 089 — Character Growth

- [x] Scheduled first-useful slice ([requirements](sprints/character-growth.md)).
- Evidence: [Personal growth](../ENTITIES.md#personal-growth-089) lets the admitted owner record a training note and fictional ability through the app API. The [native proof](../../backend/tests/test_character_growth.py) teaches two actors of one species different abilities, checks each through ordinary ability assessment after reopening, and compares the source, sibling and earlier scene bytes. It also exercises stale reviews, alternate pins, unreadable and held chat or actor records, and an idempotent retry after a compatible source change.
- Scope / gap: This proof covers fictional ability and personal history. Ruleset-priced progression, evolution, advancement through formal forks, generational history and UI exit 117 remain open.

<a id="slice-090"></a>
### 090 — Combat Encounter Orchestration

- [x] Scheduled first-useful slice ([requirements](sprints/combat-encounter-orchestration.md)).
- Evidence: [Tactical encounters](../ENCOUNTERS.md) and the [native proof](../../backend/tests/test_encounterstore_scenarios.py) run three participants through two complete rounds, reopen mid-encounter, refuse a prone press, and commit an explicitly accepted surrender. The tests also exercise stale requests, native write refusals, stage loss and a lost response after a durable roll.
- Scope / gap: One solo reference module and one retained encounter per chat. Advanced movement and cover, interrupts, persistent campaign injuries, alternate modules, narration and browser controls in 117 remain open.

<a id="slice-091"></a>
### 091 — Conversation Turn Taking

- [x] Scheduled first-useful slice ([requirements](sprints/conversation-turn-taking.md)).
- Evidence: [Spoken turn taking](../SPEECH.md#spoken-turn-taking-091) gives the mounted chat one capture owner. The [native browser proof](../../backend/tests/js/spoken-turn.e2e.mjs) interrupts kept NPC audio and a delayed Read aloud response, pauses through a manual recording, closes a second recording on an opted-in pause, preserves a pending effect, and records one Post. The [recorder tests](../../backend/tests/js/voice_page.test.mjs) cover the exact quiet boundary, initial quiet and permission cancellation.
- Scope / gap: The synthetic proof uses fixed browser thresholds and separately owned local speech capabilities. Real-device tuning, overlapping speakers, streaming and interruption of live generation remain open.

<a id="slice-092"></a>
### 092 — Fair Mysteries And Deduction

- [x] Scheduled first-useful slice ([requirements](sprints/fair-mysteries-and-deduction.md)).
- The [fixed-answer contract](../MYSTERIES.md) and [native proof](../../backend/tests/test_mysterystore_scenarios.py) solve the ferry-ledger theft by three disjoint evidence routes and by investigating an unsuggested suspect. The tests cover native reopening, actor-only receipts, paired offline discovery, established stage sight, corrupt or held sources, and recovery on both sides of an evidence commit.
- The headless proof supports structured queries over one authored case. Open-ended questions, intentionally ambiguous answers, long-horizon cases, story effects from verdicts, and UI exit 117 remain open.

<a id="slice-093"></a>
### 093 — Prompt Inspection And Evals

- [x] Scheduled first-useful slice ([requirements](sprints/prompt-inspection-and-evals.md)).
- The [headless app contract](../INFERENCE_UI.md#historical-npc-prompts-093) and [native scripted proof](../../backend/tests/test_app_prompt_history.py) capture an accepted NPC's exact logical request and packing decisions. The proof compares them to the provider request, updates evidence, and checks director-only access, actor-local hearing, same-address peer replacement, and cancellation of capture.
- The bounded archive lasts for one opt-in app session. A persistent history screen, replay and comparative evaluations remain open.

<a id="slice-094"></a>
### 094 — Provenance And Impact

- [ ] Scheduled first-useful slice ([requirements](sprints/provenance-and-impact.md)).
- Evidence: [`backend/src/grimoire/sourceapi/api.py`](../../backend/src/grimoire/sourceapi/api.py)::_read; [`backend/src/grimoire/sourceapi/api.py`](../../backend/src/grimoire/sourceapi/api.py)::_linked_chats; [`backend/tests/test_sourceapi.py`](../../backend/tests/test_sourceapi.py).
- Scope / gap: Inherited-field provenance and directly linked chats exist. Missing roadmap first-proof impact analysis showing downstream campaigns that inherit a changed record versus overrides; direct by_source lookup is not transitive source-change impact.

<a id="slice-095"></a>
### 095 — Economy And Crafting

- [x] Scheduled first-useful slice ([requirements](sprints/economy-and-crafting.md)).
- Evidence: [`backend/src/grimoire/holdingstore/library.py`](../../backend/src/grimoire/holdingstore/library.py)::HoldingsLibrary; [`backend/src/grimoire/holdingstore/library.py`](../../backend/src/grimoire/holdingstore/library.py)::HoldingsChange; [`backend/src/grimoire/holdings/plan.py`](../../backend/src/grimoire/holdings/plan.py); [`backend/tests/test_holdingstore_scenarios.py`](../../backend/tests/test_holdingstore_scenarios.py)::test_craft_and_trade_are_atomic; [`backend/tests/test_holdingstore_scenarios.py`](../../backend/tests/test_holdingstore_scenarios.py)::test_proving_scenario_survives_reopen.
- Scope / gap: Bounded headless first proof is implemented through 023 counted holdings: previewable atomic two-resource barter and consume/add craft with idempotent operation IDs and insufficient-resource refusal. No economy-specific recipe/pricing/market model, unique-item manufacture or trade UI; later milestones and Wave 10 UI exit remain open.

<a id="slice-096"></a>
### 096 — Image Generation

- [ ] Scheduled first-useful slice ([requirements](sprints/image-generation.md)).
- Evidence: [`backend/src/grimoire/mediaapi/api.py`](../../backend/src/grimoire/mediaapi/api.py); [`backend/src/grimoire/app/adapters/media.py`](../../backend/src/grimoire/app/adapters/media.py); [`backend/tests/test_mediaapi.py`](../../backend/tests/test_mediaapi.py).
- Scope / gap: Media API uploads/places existing image bytes; no selected image-provider job, cost/cancel flow or generated-portrait approval proof.

<a id="slice-097"></a>
### 097 — Maps And Exploration

- [ ] Scheduled first-useful slice ([requirements](sprints/maps-and-exploration.md)).
- Evidence: [`backend/src/grimoire/staging`](../../backend/src/grimoire/staging); [`backend/src/grimoire/app/static/pages/campaign`](../../backend/src/grimoire/app/static/pages/campaign); [`backend/src/grimoire/app/pages.py`](../../backend/src/grimoire/app/pages.py).
- Scope / gap: Local stage/relations and campaign state display exist; no four-node graph map renderer, manual coordinate/link editing or map-navigation proof.

<a id="slice-098"></a>
### 098 — Publishing And Anonymization

- [ ] Scheduled first-useful slice ([requirements](sprints/publishing-and-anonymization.md)).
- Evidence: [`backend/src/grimoire/transcripts`](../../backend/src/grimoire/transcripts); [`backend/src/grimoire/archaeologystore`](../../backend/src/grimoire/archaeologystore); [`backend/src/grimoire/app/adapters/play_story.py`](../../backend/src/grimoire/app/adapters/play_story.py).
- Scope / gap: Stored/imported transcripts and story timeline exist; no non-mutating EPUB writer or stable anonymized publication export.

<a id="slice-099"></a>
### 099 — Soundscapes And Audio Cues

- [ ] Scheduled first-useful slice ([requirements](sprints/soundscapes-and-audio-cues.md)).
- Evidence: [`backend/src/grimoire/app/static/pages/chat/page.js`](../../backend/src/grimoire/app/static/pages/chat/page.js); [`backend/src/grimoire/app/adapters/media.py`](../../backend/src/grimoire/app/adapters/media.py); [`backend/src/grimoire/voice/profile.py`](../../backend/src/grimoire/voice/profile.py).
- Scope / gap: No audio playback/ambience service or optional scene atmosphere/mute/cancellation proof. Existing voice package concerns written character voice, not sound.

<a id="slice-117"></a>
### 117 — Wave 10 UI Exit: Rich Interaction and Presentation

- [ ] Scheduled first-useful slice ([requirements](sprints/wave-10-ui-exit.md)).
- Evidence: [`backend/src/grimoire/app/pages.py`](../../backend/src/grimoire/app/pages.py); [`backend/src/grimoire/app/static/pages/campaign/page.json`](../../backend/src/grimoire/app/static/pages/campaign/page.json); [`backend/src/grimoire/app/static/pages/art/page.json`](../../backend/src/grimoire/app/static/pages/art/page.json).
- Scope / gap: The hub exposes 088's obstacle pacing. The encounter, map, growth, image-generation and publication flows, and the combined Wave 10 acceptance, remain open. 095 is headless.

<a id="wave-11"></a>
## Wave 11

Scheduled domain slices and UI exit 118 are not complete.

<a id="slice-100"></a>
### 100 — Narrative Arcs

- [ ] Scheduled first-useful slice ([requirements](sprints/narrative-arcs.md)).
- Evidence: [`backend/src/grimoire/goals`](../../backend/src/grimoire/goals); [`backend/src/grimoire/obstacles`](../../backend/src/grimoire/obstacles); [`backend/src/grimoire/app/adapters/play_story.py`](../../backend/src/grimoire/app/adapters/play_story.py).
- Scope / gap: NPC goals, obstacles and a retrospective story timeline are not narrative-arc plans; no replan-after-rejected-event implementation/proof.

<a id="slice-101"></a>
### 101 — Code Quality Gate

- [ ] Scheduled first-useful slice ([requirements](sprints/code-quality-gate.md)).
- Evidence: [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml); [`backend/src/grimoire/evals`](../../backend/src/grimoire/evals).
- Scope / gap: CI runs domain/compat tests; no report-only calibrated per-package B+ grader with pinned judge/tool identities, missing-judge handling and score evidence.

<a id="slice-102"></a>
### 102 — Collaborative Multiplayer

- [ ] Scheduled first-useful slice ([requirements](sprints/collaborative-multiplayer.md)).
- Evidence: [`backend/src/grimoire/campaignapi/api.py`](../../backend/src/grimoire/campaignapi/api.py); [`backend/src/grimoire/textapi/api.py`](../../backend/src/grimoire/textapi/api.py); [`backend/src/grimoire/peersync`](../../backend/src/grimoire/peersync).
- Scope / gap: Sync preserves copies across devices, but app APIs explicitly act for one library owner who is both player and director. No authenticated two-controller co-play authority/turn-exchange proof.

<a id="slice-103"></a>
### 103 — Content Publication

- [ ] Scheduled first-useful slice ([requirements](sprints/content-publication.md)).
- Evidence: [`backend/src/grimoire/cards`](../../backend/src/grimoire/cards); [`backend/src/grimoire/import_v1`](../../backend/src/grimoire/import_v1); [`backend/src/grimoire/reviewapi/api.py`](../../backend/src/grimoire/reviewapi/api.py).
- Scope / gap: Card and V1 import exist; no portable world/catalog package exporter plus validated round-trip of package versions/dependencies/provenance.

<a id="slice-104"></a>
### 104 — Multi Speaker Table Audio

- [ ] Scheduled first-useful slice ([requirements](sprints/multi-speaker-table-audio.md)).
- Evidence: [`backend/src/grimoire/intent`](../../backend/src/grimoire/intent); [`backend/src/grimoire/comms/reader.py`](../../backend/src/grimoire/comms/reader.py); [`backend/src/grimoire/app/static/pages/chat/page.js`](../../backend/src/grimoire/app/static/pages/chat/page.js).
- Scope / gap: Text intent/channel routing is not microphone capture. No two named audio channels producing independently attributed PC drafts or speaker-bound confirmation.

<a id="slice-118"></a>
### 118 — Wave 11 UI Exit: Collaboration and Publication

- [ ] Scheduled first-useful slice ([requirements](sprints/wave-11-ui-exit.md)).
- Evidence: [`backend/src/grimoire/app/pages.py`](../../backend/src/grimoire/app/pages.py); [`backend/src/grimoire/campaignapi/api.py`](../../backend/src/grimoire/campaignapi/api.py).
- Scope / gap: No arc replanning, content-package export or two-controller collaboration UI proof.

<a id="wave-12"></a>
## Wave 12

Voice/immersion implementations and UI exit 119 are absent.

<a id="slice-105"></a>
### 105 — Live Voice Roleplay

- [ ] Scheduled first-useful slice ([requirements](sprints/live-voice-roleplay.md)).
- Evidence: [`backend/src/grimoire/voice/profile.py`](../../backend/src/grimoire/voice/profile.py); [`backend/src/grimoire/play/runner.py`](../../backend/src/grimoire/play/runner.py); [`backend/src/grimoire/app/static/pages/chat/page.js`](../../backend/src/grimoire/app/static/pages/chat/page.js).
- Scope / gap: No STT/TTS or duplex audio session joining spoken NPC output to committed text. Existing voice is text characterization.

<a id="slice-106"></a>
### 106 — Immersive World Interface

- [ ] Scheduled first-useful slice ([requirements](sprints/immersive-world-interface.md)).
- Evidence: [`backend/src/grimoire/staging`](../../backend/src/grimoire/staging); [`backend/src/grimoire/app/pages.py`](../../backend/src/grimoire/app/pages.py).
- Scope / gap: No explorable single-room spatial renderer/avatar interface; stage semantics alone do not provide spatial presentation.

<a id="slice-119"></a>
### 119 — Wave 12 UI Exit: Voice and Immersion

- [ ] Scheduled first-useful slice ([requirements](sprints/wave-12-ui-exit.md)).
- Evidence: [`backend/src/grimoire/app/pages.py`](../../backend/src/grimoire/app/pages.py); [`backend/src/grimoire/app/static/pages/chat/page.js`](../../backend/src/grimoire/app/static/pages/chat/page.js).
- Scope / gap: No spoken exchange, mic consent/review, speech interruption recovery or spatial/text fallback proof.

## Complete V1 library transfer

[Campaign review history](../IMPORT_V1.md#imported-campaign-review-history) covers Chronicle save journals, retained send markers and archived continuity nominations. [Tagged reader and sync tests](../../backend/tests/test_v1_review_history.py) check historical evidence and withholding of local coordinates and approvals. Live restoration, reconciliation and interrupted-write recovery remain open.

[Roll history tests](../../backend/tests/test_v1_roll_history.py) compare saved outcomes to the released dice replay, preserve historical decisions and verify that partial approvals never release entire files. [Director review](../IMPORT_V1.md#imported-rolls-and-roll-proposals) leaves live decisions, projection recovery and narration pending.

[Library and world file tests](../../backend/tests/test_v1_reference_files.py) compare custom styles, rates, dismissed chores, world tags and world calendar defaults to 0.2.1 and check offline paired access, selection, original downloads and rejected JSON. [The saved report](../IMPORT_V1.md#imported-library-and-world-files) leaves live settings pending.

[Campaign choices](../../backend/tests/test_v1_campaign_marks.py) cover historical greeting memberships, occurrence acknowledgements, world update holds and a read-only context rule preview compared with V1. [Change and sheet evidence](../../backend/tests/test_v1_audit_history.py) covers rolling record changes, original field citations and raw scene-start sheets. Both include Director access, Chromium, offline paired reads and original downloads. Live adoption, field bindings, sheet defaults, automatic comparisons and undo remain open.

[Weather history](../../backend/tests/test_v1_weather_history.py) checks the selected campaign climate and per-axis overrides against V1, including a separate copy for V1's in-place repairs. Procedural generation and current climate resolution remain open.

[Continuity decisions](../IMPORT_V1.md#imported-plot-threads-and-scene-ideas) preserve reviewed links, aliases and dismissals in Director history. The [release and paired comparisons](../../backend/tests/test_v1_story_ledgers.py) cover chained and cyclic aliases, malformed sections, review-only access and exact portable originals. Current ledger resolution and candidate-only history remain open.

The [Director planning history](../IMPORT_V1.md#imported-plot-threads-and-scene-ideas) projects V1 plot threads and saved ideas from reviewed editions. [Tagged-reader, Chromium and paired tests](../../backend/tests/test_v1_story_ledgers.py) cover ordering, search, statuses, privacy, exact downloads, repeat import, malformed rows, damaged originals and use without V1. Live actions and scene bindings remain open.

[Milestone and acceptance](README.md#milestone-complete-v1-library-transfer) · [Import contract](../IMPORT_V1.md#campaign-group-state)

- [ ] Full transfer coverage for the released V1 library. Each portable file family needs evidence from its tagged reader and the corresponding V2 use and sync checks.
- The [reader matrix](../V1_TRANSFER.md) tracks fixed filename candidates and dynamic families. [Transfer accounting](../../backend/tests/test_v1_transfer_accounting.py) checks the pinned release against the matrix and exercises recognized omissions. [File coverage](../../backend/tests/test_v1_file_coverage.py) checks partial reports in Chromium, repeat previews and a paired library. These checks leave native conversion and field-level verification open wherever the matrix lists a gap.
- [Imported response preferences](../IMPORT_V1.md#imported-response-preferences) preserve scope defaults, editable presets and one-turn ceilings for ordinary play and generated Director openings. The [released reader and provider tests](../../backend/tests/test_v1_response_lengths.py) cover layout, speaker-specific correction, verified generations, earlier exact originals and dispatch refusals. The [Chromium and paired tests](../../backend/tests/test_v1_response_lengths_browser.py) cover the owner editor, one-turn controls, an offline V1 source and conflicting edits. Style text and general macros remain pending.
- Campaign group state has an owner editor and exact original download. The [tagged reader and prior V2 tests](../../backend/tests/test_v1_group_state_release.py) exercise overlay precedence, file spelling, exact bytes and the old app surface. The [cold paired browser](../../backend/tests/test_v1_group_state_browser.py), [conflict proof](../../backend/tests/test_peersync_v1_group_state.py) and [interruption proof](../../backend/tests/test_v1_group_state_recovery.py) exercise current edits, original custody and one recoverable receipt.
- The group file report still lists scene prompts, investigation, proposal review and undo as pending. Noncanonical case aliases need a verified binding before native editing is available. The tagged V1 coverage audit also identified world and campaign quick replies as a separate migration family.
- The [visibility ledger reader](../../backend/tests/test_v1_history_knowledge_release.py) and [actor playback tests](../../backend/tests/test_v1_history_knowledge_wire.py) cover direct withholding, everyone-except-author, stale and uncertain source evidence, and the current prompt. [Paired access](../../backend/tests/test_peersync_v1_history_knowledge.py) and the [preceding-reader check](../../backend/tests/test_variant_reader_compatibility.py) cover offline play, preserved native turns and the protected reader requirement.
- [Named post knowledge](../../backend/tests/test_v1_history_knowledge_grants.py) compares tagged decisions with V2 actor requests. Exact known and suspected text, atomic response parts, prompt filtering and held approval during dispatch have direct or paired evidence. Broader audiences and whole-scene grants remain pending.
- The [released journal comparison and Director browser](../../backend/tests/test_v1_journal_transfer.py) cover retained physical order, recorded reversals, exact source, archive pagination and provider privacy. [Paired and recovery tests](../../backend/tests/test_peersync_v1_journal.py) cover independent typed and raw custody, missing slots, concurrent approvals and interruption. Live targets and undo remain pending.
- The [relationship comparison and browser tests](../../backend/tests/test_v1_relationship_standing.py) cover directed feelings, shared bonds, the physical history window, qualified scene links, current authority, exact originals and refresh over local edits. [Paired and recovery tests](../../backend/tests/test_peersync_v1_relationships.py) cover cold reads, offline edits, competing revisions, independently missing evidence and interruption. Actor use, relationship proposals and undo remain pending.
- [Imported campaign facts](../IMPORT_V1.md#imported-campaign-facts) support Director browsing, replacement navigation, text and date corrections, earlier editions and exact originals. The [released-reader, real browser and paired tests](../../backend/tests/test_v1_campaign_facts.py) exercise source identity reuse, separate evidence checks, authenticated edits, conflicts and interrupted approvals. Lifecycle commands, absorb and undo remain pending.
- [Tracker layer comparisons](../../backend/tests/test_v1_tracker_layers.py) cover tagged inheritance, reactivation, archive defaults, scene lifetimes, owner review, exact downloads, provider request privacy, paired edits and a keep-both hold arriving after review. [Certified Stage tests](../../backend/tests/test_import_v1_stage_art.py) verify that later Tracker edits leave the projected historical presentation intact.
- The [Tracker history tests](../../backend/tests/test_v1_tracker_history.py) cover recorded and reconstructed statuses, private snapshots, split and inactive response variants, exact original custody, connected-source changes, and completed review with V1 disconnected. The historical Director view reopens on an authenticated cold device. Earlier approved editions remain independently readable during a current approval conflict. Actor context, native Tracker updates and snapshot editing remain pending.
- The [imported campaign clock](../IMPORT_V1.md#campaign-clock) initializes the existing native clock from a qualified stored V1 moment and keeps a separately browsable source history. The [tagged and paired tests](../../backend/tests/test_v1_campaign_clock.py) cover Gregorian and Hebrew dates, plugin lookup, exact custody and native advances. Chronicle fallback, weather and custom calendar conversion remain pending.
- The [scheduled-event comparison](../../backend/tests/test_v1_scheduled_events.py) exercises Gregorian and Hebrew fixed-day crossings, Director date and holiday ordering, exact originals, owner corrections, reintroduced IDs, paired clock custody and the preceding calendar writer. Native event creation, deletion, firing resets, backward corrections and scene-observation firing remain pending. [Time operation contract](../TIME.md#reading).
- [Imported V1 commitments](../IMPORT_V1.md#imported-v1-commitments) preserve the physical authored rows in Time. The [tagged commitment tests](../../backend/tests/test_v1_commitment_release.py) compare the physical and effective views, correct fields in Chromium independently of the V2 clock, and exercise source deletion, ID reuse, split custody, paired edits and interrupted review. Effective merges, actor context, native cited adoption, verified scene links and historical dates, aging, absorb proposals and undo remain pending.
- [Imported V1 replay history](../IMPORT_V1.md#imported-v1-replay-history) preserves held and staged posts for Director review. The [tagged replay transfer tests](../../backend/tests/test_v1_replay_release.py) cover an owner scene assignment in Chromium, ordinary actor and Director context, offline originals, earlier-client refusal, separate paired proofs, a sync conflict, and interrupted publication. Resuming replay generation, restoring staged originals, accepting proposals and applying linked effects remain pending.
- The [Tracker actor-play tests](../../backend/tests/test_v1_tracker_play.py) compare released certificates, scoped actor visibility, authenticated cold pairing with independent originals, privacy when a reply repeats a restricted phrase, and no provider writes after a change during connect. Live Tracker updates, Director prompt use and snapshot editing remain pending.
