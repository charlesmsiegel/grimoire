#!/usr/bin/env bash
# The existing required Ubuntu domain check also runs the release comparisons and real browser.
set -euo pipefail
release=e4c4ec4abacd0beb87fc9f1cdd06e6787d5a88ce
previous=07a0a249f97eae4999f3ad99d8c8f1d5c3a41828
previous_state_and_history=afca6660803f0c3d9b32f1f3491313fa1362bfc1
previous_tracker=b8c2db88ce5cd8c9a96282a1b38d6c13e572c1d8
previous_scheduled_calendar=91be0d6b5bf4020b1d9ea6fe1ba92b24a52ca95e
previous_group_editor=84719f55dd21c8ee2f1ed891df0b34a2e9354297
previous_replay=4ea35c4e977ee75fe165c33d072f8bc74426573b
previous_tracker_history=91be0d6b5bf4020b1d9ea6fe1ba92b24a52ca95e
previous_tracker_fields=42525e8004d18450e9f443ec56e7510fcf5ec9a9
previous_response_writer=a4407783816d8c1dd34d847c49ff34551dc23735
for revision in "$release" "$previous" "$previous_state_and_history" "$previous_group_editor" "$previous_tracker" "$previous_tracker_history" "$previous_tracker_fields" "$previous_replay" "$previous_response_writer" "$previous_scheduled_calendar"; do
  if ! git cat-file -e "$revision^{commit}"; then
    git fetch --no-tags --depth=1 origin "$revision"
  fi
  git cat-file -e "$revision^{commit}"
done

scratch=$(mktemp -d "${RUNNER_TEMP:?}/portrayal.XXXXXX")
git archive "$release" backend | tar -x -C "$scratch"
python -m venv "$scratch/v1"
export GRIMOIRE_V021_PYTHON="$scratch/v1/bin/python"
"$GRIMOIRE_V021_PYTHON" -m pip install "$scratch/backend"
python -m pip install 'playwright==1.65.3'
python -m playwright install --with-deps chromium
CHROMIUM=$(python - <<'PY'
from playwright.sync_api import sync_playwright
with sync_playwright() as browser:
    print(browser.chromium.executable_path)
PY
)
export CHROMIUM
export GRIMOIRE_REQUIRE_RELEASED_READER=1
test -x "$CHROMIUM"
python -m pytest -q --junitxml="$scratch/comparisons.xml" \
  backend/tests/test_v1_portrayal_previous_client.py backend/tests/test_v1_portrayal_release.py \
  backend/tests/test_v1_portrayal_browser.py backend/tests/test_v1_portrayal_wire.py \
  backend/tests/test_v1_play_state_release.py backend/tests/test_v1_play_state_browser.py \
  backend/tests/test_v1_group_state_release.py backend/tests/test_v1_group_state_browser.py \
  backend/tests/test_v1_history_knowledge_release.py backend/tests/test_v1_history_knowledge_browser.py \
  backend/tests/test_v1_journal_transfer.py \
  backend/tests/test_v1_relationship_standing.py \
  backend/tests/test_v1_campaign_facts.py backend/tests/test_v1_campaign_clock.py \
  backend/tests/test_v1_tracker_layers.py backend/tests/test_v1_tracker_history.py backend/tests/test_v1_tracker_play.py \
  'backend/tests/test_import_v1_stage_art.py::test_imported_stage_matches_tagged_reader[private]' \
  backend/tests/test_v1_history_knowledge_grants.py \
  backend/tests/test_v1_response_lengths.py backend/tests/test_v1_response_lengths_browser.py \
  backend/tests/test_v1_response_lengths_previous_client.py \
  backend/tests/test_v1_scene_sampling.py \
  backend/tests/test_variant_reader_compatibility.py::test_played_response_choice_upgrade_refuses_the_preceding_v2_reader \
  backend/tests/test_v1_chronicle_release.py backend/tests/test_v1_scheduled_events.py \
  backend/tests/test_v1_quick_reply_release.py \
  backend/tests/test_v1_group_state_play.py \
  backend/tests/test_v1_commitment_release.py \
  backend/tests/test_v1_replay_release.py
python - "$scratch/comparisons.xml" <<'PY'
import sys
import xml.etree.ElementTree as ET

cases = ET.parse(sys.argv[1]).findall(".//testcase")
required = {"test_v1_portrayal_" + group for group in ("previous_client", "release", "browser", "wire")}
required.update({"test_v1_group_state_release", "test_v1_group_state_browser"})
required.update({"test_v1_history_knowledge_release", "test_v1_history_knowledge_browser", "test_v1_history_knowledge_grants",
                 "test_variant_reader_compatibility", "test_v1_chronicle_release", "test_v1_journal_transfer",
                 "test_v1_relationship_standing", "test_v1_campaign_facts",
                 "test_v1_quick_reply_release",
                 "test_v1_campaign_clock",
                 "test_v1_group_state_play",
                 "test_v1_tracker_layers",
                 "test_v1_tracker_history",
                 "test_import_v1_stage_art",
                 "test_v1_scheduled_events",
                 "test_v1_commitment_release",
                 "test_v1_replay_release",
                 "test_v1_tracker_play",
                 "test_v1_response_lengths",
                 "test_v1_response_lengths_browser",
                 "test_v1_response_lengths_previous_client",
                 "test_v1_scene_sampling"})
required_cases = {"test_pending_sampler_review_keeps_the_rendered_archive_and_scope",
                  "test_duplicate_sampler_path_download_uses_its_exact_approved_scope",
                  "test_tagged_effective_temperature_follows_only_approved_attempts[reordered-primary-and-fallback]",
                  "test_configured_sampler_keeps_the_current_director_schedule_guard[defaults]",
                  "test_configured_sampler_keeps_the_current_director_schedule_guard[native-preset]",
                  "test_tracker_history_cold_paired_browser_uses_exact_tagged_variants",
                  "test_native_secret_screen_withholds_all_parts_of_an_atomic_grant[False]",
                  "test_native_secret_screen_withholds_all_parts_of_an_atomic_grant[True]",
                  "test_knowledge_reports_credit_only_the_exact_grant_that_fits[1470]",
                  "test_knowledge_reports_credit_only_the_exact_grant_that_fits[2898]",
                  "test_knowledge_reports_use_the_brief_rebuilt_to_fit_standing_instructions",
                  "test_failed_native_stage_and_standalone_review_leave_positive_coverage_pending",
                  "test_native_stage_change_withholds_a_prepared_actor_knowledge_request[actor]",
                  "test_native_stage_change_withholds_a_prepared_actor_knowledge_request[decision]",
                  "test_native_stage_change_withholds_a_prepared_actor_knowledge_request[planning]",
                  "test_native_stage_change_withholds_a_prepared_actor_knowledge_request[retry]",
                  "test_native_stage_change_withholds_a_prepared_actor_knowledge_request[fallback]",
                  "test_knowledge_reports_wait_for_the_whole_cast_to_be_seated",
                  "test_knowledge_reports_wait_for_a_framed_action_to_be_decided",
                  "test_knowledge_reports_validate_another_actors_open_turn_decision[removed]",
                  "test_knowledge_reports_validate_another_actors_open_turn_decision[same-id-edit]",
                  "test_actor_knowledge_coverage_waits_when_the_open_turn_has_no_take_room",
                  "test_named_grants_use_only_proven_accepted_replay_response_parts[accepted]",
                  "test_named_grants_use_only_proven_accepted_replay_response_parts[waiting]",
                  "test_named_grants_use_only_proven_accepted_replay_response_parts[changed-digest]",
                  "test_named_grants_use_only_proven_accepted_replay_response_parts[proof-at-connect]",
                  "test_cold_paired_actor_reads_labeled_knowledge_then_a_held_receipt_prevents_dispatch[manifest-title]",
                  "test_cold_paired_actor_reads_labeled_knowledge_then_a_held_receipt_prevents_dispatch[manifest-metadata]",
                  "test_cold_paired_actor_reads_labeled_knowledge_then_a_held_receipt_prevents_dispatch[manifest-type]",
                  "test_cold_paired_actor_reads_labeled_knowledge_then_a_held_receipt_prevents_dispatch[receipt-head]",
                  "test_tracker_coverage_observes_the_native_narration_hold[campaign consent-held_by_boundary]",
                  "test_tracker_coverage_observes_the_native_narration_hold[paused-paused]",
                  "test_tracker_coverage_observes_the_native_narration_hold[assumed room-rests_on_assumption]",
                  "test_tracker_coverage_observes_the_native_narration_hold[unreadable consent-session_zero_unreadable]",
                  "test_tracker_coverage_uses_the_prospectively_seated_table_audience",
                  "test_tracker_file_coverage_waits_for_native_framed_action_resolution",
                  "test_tracker_consent_change_at_connection_holds_the_ordinary_request",
                  "test_tracker_coverage_revalidates_the_saved_decision_on_the_open_turn[removed]",
                  "test_tracker_coverage_revalidates_the_saved_decision_on_the_open_turn[same-id-edit]",
                  "test_tracker_coverage_revalidates_the_saved_decision_on_the_open_turn[unseated]",
                  "test_tracker_saved_decision_is_rechecked_at_connection[removed]",
                  "test_tracker_saved_decision_is_rechecked_at_connection[same-id-edit]",
                  "test_tracker_saved_decision_is_rechecked_at_connection[decision-unavailable]",
                  "test_tracker_saved_decision_is_rechecked_at_connection[unchanged]",
                  "test_cold_tracker_requires_the_decision_used_by_a_played_native_take[cold-narrowed]",
                  "test_cold_tracker_requires_the_decision_used_by_a_played_native_take[cold-same-actor]",
                  "test_cold_tracker_requires_the_decision_used_by_a_played_native_take[cold-after-later-failure]",
                  "test_cold_tracker_requires_the_decision_used_by_a_played_native_take[no-intention]",
                  "test_cold_tracker_requires_the_decision_used_by_a_played_native_take[failed-intention]",
                  "test_tracker_coverage_waits_when_the_open_turn_has_no_take_room",
                  "test_tracker_speaking_room_is_rechecked_at_connection[assumed]",
                  "test_tracker_speaking_room_is_rechecked_at_connection[closed]",
                  "test_tracker_speaking_room_is_rechecked_at_connection[unchanged]",
                  "test_tracker_ordinary_actor_uses_the_verified_accepted_replay_snapshot[accepted]",
                  "test_tracker_ordinary_actor_uses_the_verified_accepted_replay_snapshot[unprotected]",
                  "test_tracker_ordinary_actor_uses_the_verified_accepted_replay_snapshot[waiting]",
                  "test_tracker_ordinary_actor_uses_the_verified_accepted_replay_snapshot[missing-newer]",
                  "test_tracker_ordinary_actor_uses_the_verified_accepted_replay_snapshot[pending]",
                  "test_tracker_ordinary_actor_uses_the_verified_accepted_replay_snapshot[failed]",
                  "test_tracker_ordinary_actor_uses_the_verified_accepted_replay_snapshot[expiry]",
                  "test_tracker_ordinary_actor_uses_the_verified_accepted_replay_snapshot[proof-at-connect]",
                  "test_tracker_snapshot_follows_the_effective_replay_scope[unresolved]",
                  "test_tracker_snapshot_follows_the_effective_replay_scope[reopened]",
                  "test_unstaged_present_tracker_reply_requires_independent_shared_prose[new-controller]",
                  "test_unstaged_present_tracker_reply_requires_independent_shared_prose[unchanged-controller]",
                  "test_unstaged_present_tracker_reply_requires_independent_shared_prose[public-post]",
                  "test_unstaged_present_tracker_reply_requires_independent_shared_prose[whisper]",
                  "test_unstaged_present_tracker_reply_requires_independent_shared_prose[safe-reply]",
                  "test_waiting_replay_conflict_preserves_accepted_player_tracker_context[before-request-waiting replay]",
                  "test_waiting_replay_conflict_preserves_accepted_player_tracker_context[at-connect-waiting replay]",
                  "test_tracker_coverage_uses_the_fitted_response_guidance[base-ceiling]",
                  "test_tracker_coverage_uses_the_fitted_response_guidance[correction-only]",
                  "test_held_response_preference_leaves_tracker_custody_available[response ceiling]",
                  "test_imported_drift_uses_only_verified_accepted_replay_parts[accepted]",
                  "test_imported_drift_uses_only_verified_accepted_replay_parts[unprotected]",
                  "test_imported_drift_uses_only_verified_accepted_replay_parts[waiting]",
                  "test_imported_drift_uses_only_verified_accepted_replay_parts[missing-frozen]",
                  "test_imported_drift_uses_only_verified_accepted_replay_parts[frozen-at-connect]",
                  "test_imported_drift_uses_only_verified_accepted_replay_parts[unrelated-at-connect]",
                  "test_imported_drift_uses_only_verified_accepted_replay_parts[within-target-at-connect]",
                  "test_imported_drift_uses_only_verified_accepted_replay_parts[restored-at-connect]",
                  "test_imported_drift_uses_ordinary_history_in_a_reopened_replay_sibling",
                  "test_response_coverage_tracks_the_current_approved_file_editions",
                  "test_clearing_the_last_response_opinion_updates_file_coverage",
                  "test_response_coverage_preserves_other_proof_for_the_same_scene_edition",
                  "test_campaign_only_sampler_verification_keeps_unselected_receipts[scoped]",
                  "test_campaign_only_sampler_verification_keeps_unselected_receipts[full]",
                  "test_sampler_native_choice_reads_only_the_qualified_scope_of_a_paired_manifest[before-request]",
                  "test_sampler_native_choice_reads_only_the_qualified_scope_of_a_paired_manifest[at-connect]",
                  "test_sampler_native_choice_reads_only_the_qualified_scope_of_a_paired_manifest[library]",
                  "test_sampler_native_choice_reads_only_the_qualified_scope_of_a_paired_manifest[selected-at-connect]",
                  "test_sampler_native_choice_reads_only_the_qualified_scope_of_a_paired_manifest[missing-kept]",
                  "test_sampler_native_choice_reads_only_the_qualified_scope_of_a_paired_manifest[metadata]",
                  "test_sampler_native_choice_reads_only_the_qualified_scope_of_a_paired_manifest[metadata-type]",
                  "test_sampler_v1_source_proof_survives_an_unrelated_native_scope_conflict",
                  "test_full_verification_preserves_selected_sampler_diagnostics[missing]",
                  "test_full_verification_preserves_selected_sampler_diagnostics[malformed]",
                  "test_incomplete_native_evidence_withholds_only_the_reviewed_grant[before]",
                  "test_incomplete_native_evidence_withholds_only_the_reviewed_grant[connect]",
                  "test_healthy_native_memory_correction_at_connect_revokes_prepared_grant",
                  "test_one_actors_reviewed_grant_does_not_hold_unrelated_requests[first-actor]",
                  "test_one_actors_reviewed_grant_does_not_hold_unrelated_requests[director]",
                  "test_tracker_history_upgrades_exact_predecessor_writer_and_reader",
                  "test_tracker_upgrade_uses_a_receipt_from_the_actual_previous_v2_importer",
                  "test_approved_schedule_matches_the_released_reader_and_an_existing_native_clock",
                  "test_time_browser_opens_schedule_and_download_even_when_native_clock_witness_is_missing",
                  "test_director_browser_reviews_a_correction_and_then_the_clock_crosses_it",
                  "test_time_browser_ignores_failed_superseded_reads[events]",
                  "test_time_browser_ignores_failed_superseded_reads[originals]",
                  "test_time_browser_waits_for_current_rows_before_editing_on_reopen",
                  "test_cold_receiving_browser_corrects_event_and_advances_it_back_to_desktop",
                  "test_released_schedule_arms_an_existing_clock_and_downtime_crossings_pair",
                  "test_clock_retry_accepts_only_the_committed_schedule_review[advance]",
                  "test_clock_retry_accepts_only_the_committed_schedule_review[pursue]",
                  "test_actual_preceding_calendar_writer_refuses_protected_scope[False]",
                  "test_actual_preceding_calendar_writer_refuses_protected_scope[True]",
                  "test_tagged_literal_events_win_over_a_second_same_inode_spelling[manifest]",
                  "test_tagged_literal_events_win_over_a_second_same_inode_spelling[catalog]",
                  "test_tagged_event_days_and_numeric_holiday_rules_survive_transfer[fixed]",
                  "test_tagged_event_days_and_numeric_holiday_rules_survive_transfer[weekday]",
                  "test_saved_scheduled_correction_expires_with_campaign_origin",
                  "test_native_event_retirement_after_correction_keeps_earlier_crossing_visible",
                  "test_time_reads_clock_and_schedule_in_one_pass_during_inbound_sync",
                  "test_imported_commitment_scope_and_private_rows_share_one_read_during_sync",
                  "test_general_sources_cannot_bypass_commitment_history_scope[fixture]",
                  "test_general_sources_cannot_bypass_commitment_history_scope[cmt]",
                  "test_commitment_edits_and_reimport_keep_the_native_source_title",
                  "test_first_replay_assignment_requires_tagged_generation_boundary[forged]",
                  "test_first_replay_assignment_requires_tagged_generation_boundary[multipart]",
                  "test_first_replay_assignment_requires_tagged_generation_boundary[splits_group]",
                  "test_first_replay_assignment_requires_tagged_generation_boundary[untracked]",
                  "test_first_replay_assignment_requires_tagged_generation_boundary[cut_through]",
                  "test_first_replay_assignment_requires_tagged_generation_boundary[waiting_player_post]",
                  "test_replay_split_response_uses_only_exact_active_approved_parts[accepted]",
                  "test_replay_split_response_uses_only_exact_active_approved_parts[earlier-different-part]",
                  "test_replay_split_response_uses_only_exact_active_approved_parts[gap]",
                  "test_replay_split_response_uses_only_exact_active_approved_parts[forged-group-tail]",
                  "test_replay_uses_the_actual_tagged_proposal_continuation_prefix[resolved]",
                  "test_replay_uses_the_actual_tagged_proposal_continuation_prefix[declined]",
                  "test_replay_uses_the_actual_tagged_proposal_continuation_prefix[declined-no-origin]",
                  "test_replay_uses_the_actual_tagged_proposal_continuation_prefix[no-intro-declined]",
                  "test_replay_uses_the_actual_tagged_proposal_continuation_prefix[no-intro-resolved]",
                  "test_replay_uses_the_actual_tagged_proposal_continuation_prefix[no-intro-fake-roll]",
                  "test_waiting_response_originals_require_director_in_the_affected_campaign",
                  "test_empty_replay_scope_can_be_reapproved_when_a_deleted_scene_returns",
                  "test_returning_scene_after_replay_cancellation_holds_waiting_history[current]",
                  "test_returning_scene_after_replay_cancellation_holds_waiting_history[previous]",
                  "test_outside_replay_scene_requires_evidence_for_each_observed_queue[direct]",
                  "test_outside_replay_scene_requires_evidence_for_each_observed_queue[unreadable]",
                  "test_outside_replay_scene_requires_evidence_for_each_observed_queue[unlinked]",
                  "test_outside_replay_scene_requires_evidence_for_each_observed_queue[skipped]",
                  "test_a_late_paired_receipt_hold_refuses_outside_replay_reapproval",
                  "test_paired_unreadable_queue_refuses_prepared_outside_request",
                  "test_replay_uses_the_actual_tagged_proposal_continuation_prefix[roll-tier]",
                  "test_replay_uses_the_actual_tagged_proposal_continuation_prefix[duplicated-roll]",
                  "test_replay_uses_the_actual_tagged_proposal_continuation_prefix[fake-slot]",
                  "test_replay_uses_the_actual_tagged_proposal_continuation_prefix[wrong-origin]",
                  "test_replay_uses_the_actual_tagged_proposal_continuation_prefix[nonplayer-origin]",
                  "test_replay_uses_the_actual_tagged_proposal_continuation_prefix[nonexistent-origin]",
                  "test_replay_uses_the_actual_tagged_proposal_continuation_prefix[forged-roll-role]",
                  "test_paired_split_response_approval_hold_refuses_the_prepared_request[initial]",
                  "test_paired_split_response_approval_hold_refuses_the_prepared_request[retry]",
                  "test_paired_split_response_approval_hold_refuses_the_prepared_request[fallback]",
                  "test_paired_split_response_approval_hold_refuses_the_prepared_request[initial-proposal]",
                  "test_paired_split_response_approval_hold_refuses_the_prepared_request[initial-roll]",
                  "test_cold_replay_reader_withholds_legacy_approval_without_grouped_evidence",
                  "test_prior_tracker_reader_keeps_director_history_and_never_briefs_actor_from_play_witness",
                  "test_prior_tracker_writer_cannot_reuse_upgraded_field_identity[field-writer]",
                  "test_actor_leaving_stage_at_connection_prevents_private_tracker_send",
                  "test_offscreen_actor_request_excludes_imported_private_tracker",
                  "test_tracker_receipt_requires_a_drawable_value_from_the_selected_snapshot",
                  "test_held_tracker_subject_instance_updates_file_coverage_without_losing_history",
                  "test_reserved_tracker_subject_is_pending_until_return_to_live_cast",
                  "test_tracker_receipt_requires_an_eligible_npc_to_receive_private_values",
                  "test_tracker_receipt_uses_the_ordinary_actor_brief_privacy_filter",
                  "test_tracker_receipt_rejects_an_impossible_budget_before_continue",
                  "test_exclusion_applies_to_tracker_receipt_and_ordinary_actor_wire[expires]",
                  "test_exclusion_applies_to_tracker_receipt_and_ordinary_actor_wire[permanent]",
                  "test_format_character_response_preset_preserves_each_tagged_selection_and_original",
                  "test_format_character_response_preset_uses_witnessed_mixed_case_path",
                  "test_literal_response_preset_names_download_and_apply_on_cold_peer",
                  "test_switching_archive_discards_the_pending_response_preference_review",
                  "test_first_native_response_preference_holds_the_prepared_director_request",
                  "test_director_fits_schedule_with_the_approved_response_ceiling[185]",
                  "test_director_fits_schedule_with_the_approved_response_ceiling[200]",
                  "test_paired_response_preset_conflict_shows_distinct_literal_filename_choices[plain]",
                  "test_paired_response_preset_conflict_shows_distinct_literal_filename_choices[inherit]",
                  "test_native_response_revisions_preserve_independent_source_metadata[preset]",
                  "test_native_response_revisions_preserve_independent_source_metadata[scene]",
                  "test_director_reserves_the_one_shot_response_limit_before_fitting_groups[225]",
                  "test_director_reserves_the_one_shot_response_limit_before_fitting_groups[228]",
                  "test_unselected_format_character_preset_has_distinct_review_labels_and_exact_bytes",
                  "test_sampler_import_diagnostics_distinguish_format_character_filenames",
                  "test_saved_sampler_receipt_distinguishes_declined_format_character_filename",
                  "test_only_eligible_tagged_source_attempts_restore_temperature[no-fallback-key-eligible0]",
                  "test_only_eligible_tagged_source_attempts_restore_temperature[fallback-embeddings-eligible1]",
                  "test_only_eligible_tagged_source_attempts_restore_temperature[valid-eligible4]",
                  "test_only_eligible_tagged_source_attempts_restore_temperature[malformed-facts-eligible9]",
                  "test_only_eligible_tagged_source_attempts_restore_temperature[malformed-probe-eligible10]",
                  "test_only_eligible_tagged_source_attempts_restore_temperature[malformed-outputs-eligible11]",
                  "test_only_eligible_tagged_source_attempts_restore_temperature[no-fallback-url-eligible12]",
                  "test_only_eligible_tagged_source_attempts_restore_temperature[no-primary-url-eligible13]",
                  "test_only_eligible_tagged_source_attempts_restore_temperature[unselected-subscription-eligible14]",
                  "test_only_eligible_tagged_source_attempts_restore_temperature[unselected-large-facts-eligible15]",
                  "test_only_eligible_tagged_source_attempts_restore_temperature[selected-subscription-eligible16]",
                  "test_only_eligible_tagged_source_attempts_restore_temperature[owner-no-mixed-case-eligible17]",
                  "test_only_eligible_tagged_source_attempts_restore_temperature[credential-overlap-eligible18]",
                  "test_format_character_preset_keeps_observed_directory_and_extension_spelling",
                  "test_format_character_preset_does_not_fall_back_to_visually_similar_file[absent]",
                  "test_format_character_preset_does_not_fall_back_to_visually_similar_file[skipped]"}
executed = {case.attrib["classname"].rsplit(".", 1)[-1] for case in cases}
skipped = [case.attrib["name"] for case in cases if case.find("skipped") is not None]
passed = {case.attrib["name"] for case in cases if all(case.find(tag) is None for tag in ("failure", "error", "skipped"))}
missing = (required - executed) | (required_cases - passed)
if skipped or missing:
    raise SystemExit(f"Portrayal verification incomplete: skipped={skipped}, missing={missing}")
PY
