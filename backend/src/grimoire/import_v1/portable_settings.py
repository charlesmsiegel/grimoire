"""Portable V1 scalar preferences. Never store the mixed config file itself."""
from __future__ import annotations

import re

from grimoire.migrate_v1 import decode_v1_text
from grimoire.migrate_v1._text import parse_frontmatter

# Classify the complete 0.2.1 read_config key list. Routes and provider keys
# refer to device connections. The model name and preset are portable choices.
_ROUTES = "scene opener absorb dossier continuity summary tracker suggestions voice image tagline scenario".split()
_TASKS = [*_ROUTES, *"""speaker turn_plan history_check epistemic history_plan investigation investigation_decide
    scene_break expression-selection voice_drift capsule character_text""".split()]
_ROLES = "primary fast decision primary_fallback fast_fallback decision_fallback".split()
_MARKERS = {"inference_format", "inference_retired"}
LOCAL_KEYS = {
    *_MARKERS, "setup_done", "log_level", "active_connection_id", "fallback_connection_id",
    "embeddings_connection_id", "backup_enabled", "backup_dir", "backup_interval_hours", "backup_keep",
    "role_embedding_provider",
    *("role_" + name + "_provider" for name in _ROLES),
    *("use_" + name + "_provider" for name in _TASKS),
    *("route_" + name for name in _ROUTES),
}
PORTABLE = set("""
    character_response_mode theme context_scan_depth system_prompt quote_color recap_depth archive_depth
    context_budget user_label assistant_label default_style_id llm_timeout absorb_budget absorb_concurrency
    llm_retries prompt_log_depth rolling_summary_every scene_break_every llm_call_budget offscene_known_limit
    embeddings_model semantic_recall_depth semantic_recall_threshold history_recall_depth history_recall_budget
    history_recall_threshold history_recall_rerank history_plan history_plan_repair art_catalog_depth
    art_catalog_threshold prompt_layout_enabled speaker_turn_taking tracker perception_rider
    decide_speaker_sampling decide_turn_plan decide_play_tool epistemic_decide investigation_continuity
    investigation_question investigation_spend_ceiling send_images send_images_limit replay_fork_threshold
    advance_fork_threshold lore_recursion_depth response_preset length_reply_words length_blocks length_paragraphs
    length_speakers length_blocks_per_speaker response_opening_words response_opening_paragraphs
    response_continuation_words response_continuation_paragraphs role_embedding_model
""".split())
PORTABLE.update(f"role_{role}_{suffix}" for role in _ROLES for suffix in ("model", "preset"))
PORTABLE.update(prefix + task + suffix for task in _TASKS
                for prefix, suffix in (("preset_", ""), ("use_", ""), ("use_", "_model"), ("use_", "_preset")))

# Recognize declarations, including quoted mapping keys and Python assignments.
# Imported free text is still private and should be reviewed by its owner.
_DECLARATION = re.compile(
    r"""(?ix)(?<![a-z0-9])(?:api[ _-]?key|openrouter[ _-]?key|access[ _-]?token|refresh[ _-]?token|
    bearer[ _-]?token|auth[ _-]?token|authorization|password|passwd|client[ _-]?secret|private[ _-]?key|
    credentials|secret(?:[ _-]?key)?|provider[ _-]?key|cookie|base[ _-]?url|(?:store|world|campaign)[ _-]?root|
    backup[ _-]?dir|token|lease|connection[ _-]?id)
    ["']?\s*(?:[:=]|\]\s*=)|\bbearer\s+[a-z0-9._~+/=-]{8,}|-----BEGIN\s+(?:\w+\s+)?PRIVATE\s+KEY-----"""
)


def sensitive(text):
    return bool(_DECLARATION.search(text))


def settings(raw):
    text = decode_v1_text(raw).replace("\r\n", "\n").replace("\r", "\n")
    meta, body = parse_frontmatter(text)
    declarations = re.split(r"(?m)^---$", text[4:], maxsplit=1)[0].splitlines() if text.startswith("---\n") else []
    partial = bool(body.strip() or set(meta) - PORTABLE - LOCAL_KEYS
                   or len(meta) != sum(bool(line.strip()) for line in declarations))
    result = {}
    for key in sorted(meta.keys() & PORTABLE):
        if sensitive(meta[key]):
            partial = True
        else:
            result[key] = meta[key]
    return result, partial
