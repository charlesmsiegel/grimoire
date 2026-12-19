# Grimoire 0.2.1 transfer matrix

Use this alongside the [import contract](IMPORT_V1.md) and [milestone](roadmap/README.md#milestone-complete-v1-library-transfer). Readers below are relative to [the released store](https://github.com/charlesmsiegel/grimoire/tree/e4c4ec4abacd0beb87fc9f1cdd06e6787d5a88ce/backend/src/grimoire/store). Test names refer to modules under [backend/tests](../backend/tests). Each test is evidence for its own assertions only.

**Gap** means a native consumer or its proof is missing. Treat its portable fields as outstanding on both devices. **Partial** identifies some working uses. A peer receives approved V2 library records, including private Director records, under [paired sync](SYNC.md). The receiving app must enforce the same audience rules. Never infer an actor's knowledge from library access. Exact original retention is identified separately. Where unspecified, exact recovery and peer behavior need verification. Keep the V1 backup.

## Authorship and effective campaign state

| Input | Released reader and significant values | Owner and audience | V2 use and custody | Evidence or remaining work |
|---|---|---|---|---|
| `world.md`, `campaign.md` | worlds, campaigns, overlay. Identity, parent, headers, settings and body | World or campaign owner | Partial. Scoped records, ancestry and selected settings | test_import_v1_authored_scope. Check every inherited override and control assignment |
| `character.md`, `pc.md`, version Markdown and card JSON | characters, pcs. Defaults, named versions, descriptions and card data | Standalone, world or campaign author | Partial. Qualified definitions, actors and locked versions | test_import_v1_campaign_versions, test_peersync_v1_authored. Verify all extension fields |
| Locations, lore, items, groups, creatures, greetings | entities, greetings. Body, secrets, keys, gates and links | Author, Director, qualified play audience | Partial. Native revisions, restricted fields and activation | test_import_v1_authored_records. Check earlier posts, gates and restricted activation |
| `plotmap.json`, `played.json` | greetings, overlay, playing. Prerequisites and greeting progress | World author and campaign Director | Partial. Plot map evidence and independent played, completed and skipped histories | test_v1_campaign_marks. Live greeting availability open |
| `tags.md` | tags. Tag identifiers and display labels | World owner | Searchable world vocabulary. Live tag resolution pending | test_v1_reference_files |
| `appearances.json`, `sync.md`, `deleted.json`, `detached.json` | appearances, overlay. Presence, sync policy, copy lineage and tombstones | Campaign owner and historical cast | Partial. Actor ancestry and effective local copies | test_import_v1_campaign_copies, test_import_v1_cast_ownership. Verify updates after sync and deletion |
| `state.md`, `dossier.md` | playstate, groupstate, dossiers. Actor, PC play and group fields | Director and eligible actor | Partial. Editors, approved originals and selected play context | test_peersync_v1_play_state, test_peersync_v1_group_state, test_v1_campaign_dossiers. Check investigation, proposals and undo |
| `voice_anchor.md`, `voice_drift.md`, `tagline.md` | voice, taglines. Local and inherited guidance, version scope | Author and authorized speaker | Partial. Portrayal guidance and original downloads | test_v1_portrayal_wire, test_peersync_v1_portrayal. Verify remaining precedence cases |
| `knowledge.json` | knowledge. Subject, grant or withholding, certainty, note and audience | Director and particular actors | Partial. Named post grants, suspicions and historical withholding | test_v1_history_knowledge_grants, test_peersync_v1_history_knowledge. Broader grants and whole scenes open |
| `relationships.json`, `relationship_history.json` | relationships, relationship_history. Directed feelings, bonds, changes | Director and eligible actors | Partial. Campaign standing, edits, history and originals | test_peersync_v1_relationships. Actor context, review and undo open |
| `pins.json`, `sync_pins.json` | pins, sync/_pins. Include or exclude, scope, expiry and update policy | Campaign Director | Partial. Inspect world update holds and preview context overrides by scene and post count | test_v1_campaign_marks. Live prompts and parent updates open |

## History, review and play

| Input | Released reader and significant values | Owner and audience | V2 use and custody | Evidence or remaining work |
|---|---|---|---|---|
| Scene Markdown and scene-history members | scenes, scene_history. Order, speakers, presence, IDs and exclusions | Campaign, original audiences | Partial. Single chat history and exact original scene bytes. Missing versions hold play | test_recovered_scene_import, test_v1_file_coverage. Verify all historical editions |
| `presentation.json` | vn/overrides. Revision, reset and asset selections | Scene owner | Partial. Stage projections | test_import_v1_stage_art. Verify every override and reset |
| `chronicle.json`, `timeline.md` | chronicle, search. Recaps, corrections and append-only lines | Director | Partial. Chronicle and timeline search | test_peersync_v1_chronicle. Recap in play open |
| `journal.json`, `changes.json` | journal, changes, undo. Reversals and rolling earlier values | Director | Partial. Read journal and inspect latest before and after values per record with exact originals | test_v1_journal_transfer, test_peersync_v1_journal, test_v1_audit_history. Targets and undo open |
| `provenance.json` | provenance. Field quotes, speaker, certainty, authority, band, scene and date | Director | Partial. Historical citations and original file | test_v1_audit_history. Verify current field links and retcon decisions |
| `commits.json` | commits._read. Completed and interrupted writes | Director | Save history with results, checkpoints and scene epochs. Membership leases and local paths withheld. Recovery pending | test_v1_review_history. No V1 write is retried |
| `facts.json` | facts. Text, date, supersession and earlier editions | Director | Partial. Browse, correct and retrieve originals | test_v1_campaign_facts. Review, undo and audience checks open |
| `plot.json` | plot. ID, title, status, last scene and ordered scene beats | Director | Partial. Chronicle search, status filters, exact historical editions | test_v1_story_ledgers. Live changes, prompt use and undo open |
| `scene_ideas.json` | scene_ideas. Premise, focus, cast, date, location, PC mode, source, status, creation, used scene, drivers and time anchor | Director | Partial. Chronicle search, all statuses and exact historical editions | test_v1_story_ledgers. Adoption and status changes open |
| `continuity.json` | continuity/doc, continuity/canon. Aliases, directed links, suppression fingerprints, notes and dates | Director | Partial. Search reviewed editions, inspect recorded alias chains and download originals | test_v1_story_ledgers. Live merges, suppression replay and undo open |
| `continuity_candidates.json` | continuity/candidates.records and pending.model_only, settled | Director | Portable historical proposals, signals, evidence and dismissal markers. Rebuildable basis excluded. Current verdicts and restoration pending | test_v1_review_history. No inference |
| `commitments.json` | commitments. Physical rows, deadlines, cancellation and supersession | Director | Partial. Time history and original | test_v1_commitment_release. Effective obligations and scene links open |
| `calendar.json`, `clock.json`, calendars | calendars/config, clock. World default, campaign override, current instant and fallback | World or campaign owner | Partial. Qualified clock initialization, originals, history and world defaults for inspection. Live inheritance pending | test_v1_campaign_clock and test_v1_reference_files. Verify reviewed provider replacements |
| `events.json`, `notices.json` | events, notices. Triggers, firing state and occurrence acknowledgements | Director | Partial. Scheduled events, originals and acknowledgement history | test_v1_scheduled_events, test_v1_campaign_marks. Live dismissals, resets and backward clock changes open |
| `climate.json`, `weather.json`, climates | campaign_climate, weather/overrides. Defaults and per-date override | Campaign owner | Partial. Configured climate ID and historical overrides with per-axis resolution | test_v1_weather_history. Registry and calendar bindings, procedural values, editing and play open |
| `tracker.json`, `fields.json`, Tracker `index.json` and snapshot files | tracker/paths, tracker/records. Layer, activation, directives and per-response slots | Director and authorized actor | Partial. Settings, history, originals and actor context | test_v1_tracker_layers, test_v1_tracker_history, test_v1_tracker_play. Live updates and Director prompts open |
| `replay.json` | replay. Cut posts, hidden choices, staged responses and position | Director | Partial. Archived steps and exact sources | test_v1_replay_release. Resume, restore and effect adoption open |
| `responses.json`, .alts.json, .steering.json, .review.json, rewrites | alternates, scenes, pending_reviews. Variants, approvals, directions and edits | Scene participants and Director | Partial. Selected response, comparison and restore evidence | Verify breaks, summaries and unfinished review with V1 disconnected |
| `rolls.json`, `proposals.json` | rolls.read and replay, proposals.get, scene routes. Results and decisions | Director | Historical review, seeded result comparison, original download and response witnesses. Live resolution pending | test_v1_roll_history and test_v1_replay_release |
| `membership_review_tokens.json` | group_proposals and pending_reviews. Review tokens | Director | Keep old approval tokens inactive | Verify historical review without authority reuse |
| `attempts.json` | attempts.retained. Combined scene and send markers | Campaign owner | Exact historical lookup. Live transport and rollback reconciliation remain separate | test_v1_review_history. No send is repeated |
| Prompt `index.json`, prompts and response-prompts | prompt_log, context. Captured inputs, primary and resume snapshots | Director | Partial. Response generation evidence | Audit frozen prompt history and redact device secrets before sync |

## Preferences, art and mechanics

| Input | Released reader and significant values | Owner and audience | V2 use and custody | Evidence or remaining work |
|---|---|---|---|---|
| `config.md`, sampler and response presets | config, inference, sampler_presets, response_presets. Scoped defaults, ceilings and controls | Library owner and selected scope | Partial. Native lengths and ordinary scene temperature. Device connection data stays local | test_v1_response_lengths, test_v1_scene_sampling. Check other controls, routes and mixed fields |
| `prompt_layout.json`, `regex.json`, styles, author notes, default prompts and macros | styles, regex, context. Order, replacements, defaults and private directions | Author and selected audience | Partial. Selected instructions and rendering. Custom style guides can be copied. Automatic use pending | test_v1_reference_files. Test every enabled and disabled rule, macro and inherited layout |
| `quick_replies.json` | quick_replies. Overrides, hides, action and text | World or campaign owner | Partial. Composer insert and send, edits and originals | test_v1_quick_reply_release. Director notes, rolls, tasks and openers open |
| `pricing.json`, `chores.json` | pricing, chores. User rates and dismissals | Library owner | Rate lookup and dismissal history. Live estimates and dismissals pending | test_v1_reference_files checks precedence and ignored entries |
| Image objects, focus, descriptions, subjects and expression `manifest.json` | image_store, image_refs, expressions, expression_library. Roles, crop, inheritance, hides and placements | Source owner and authorized stage | Partial. Art bytes, scoped placements and collections | test_import_v1_art_originals, test_v1_collection_release. Defaults, embedded assets and later repair open |
| `module.md`, `checks.json`, `layout.json`, `sheets.json`, sheet files | modules/pack, module_edit. Bindings, checks, layout, definitions and values | Pack author and campaign owner | Partial. Rules, scoped sheets and original members | test_v1_mechanics_release, test_v1_rules_offline. Verify custom fields and dependencies |
| `sheet_baselines.json`, audit `sheets.json` | audit/baselines. Scene-start values and comparison predicates | Director | Partial. Historical module, schema stamp, sheet generation and typed field values | test_v1_audit_history. Defaults, current comparisons and delta eligibility open |

## Separate disposition

| Input | Released reader and significant values | Owner and audience | V2 use and custody | Evidence or remaining work |
|---|---|---|---|---|
| `.grimoire.json`, provider connections, keys | paths, llm_connections. Machine paths and credentials | Device owner | Local only. Separate explicit provider setup | test_v1_provider_connections. Keep out of sync |
| `activity.txt`, `revision.txt` | campaigns/paths. Activity and revision markers | Campaign owner | Rebuild V2 revision state. Audit whether display ordering requires original activity | Confirm visible sort semantics before excluding fields |
| `map.json`, `maintenance.json`, `scene-identities.json`, `inference-migration.json` | image_migration, maintenance_reports, migrations, inference/migrate. V1 operation bookkeeping | Device owner | Local. Never resume a V1 migration in V2 | Check that completed decisions and identities survive in the source records |
| `actor.zip`, `expressions.zip` | routes/expressions. Generated export archives | Export recipient | Outside library. Transfer contributing assets | Verify expression library members separately |
| .git, logs, usage, caches, backups and staging | paths, backups, cache_sync. Repository history, diagnostics, metering and copies | Device owner | Excluded. Rebuild derived indexes from canonical inputs | Verify excluded paths and no credentials in paired fixtures |

## Limits of the inventory check

[The fixed-name test](../backend/tests/test_v1_transfer_accounting.py) walks Python division expressions with literal filenames in the tagged backend. It catches missing table entries for those candidates, including exports and migration artifacts. It cannot establish that a path was read, interpret computed paths, or verify a field's behavior. Dynamic families above require separate released-reader comparisons. Keep the milestone open until each portable field has a native use and paired proof, including interrupted upgrades and conflicts.
