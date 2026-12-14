"""The app's adapters (108): one module per Wave 7 sprint, all imported here once so no sprint edits a shared
list. Add ops to your own sprint's module; see ``grimoire.app.adapter``."""

from __future__ import annotations

from . import campaign, imports, inbox, media, play, providers, shell, sources
from . import dictation  # 080's speech to draft, over 061's local voice (docs/SPEECH.md)

#: Every adapter the app serves, in name order.
ADAPTERS = tuple(module.ADAPTER for module in (campaign, imports, inbox, media, play, providers, shell, sources))

from . import shelf  # noqa: E402 -- tags, pins and saved filters (docs/SHELF.md)
from . import speech  # noqa: E402 -- voice status, one listening window, captions, read-aloud (067, docs/SPEECH.md)

ADAPTERS = tuple(sorted((*ADAPTERS, shelf.ADAPTER, speech.ADAPTER), key=lambda adapter: adapter.name))

from . import voice  # noqa: E402 -- 061's private local voice input (docs/SPEECH.md)

ADAPTERS = tuple(sorted((*ADAPTERS, voice.ADAPTER), key=lambda adapter: adapter.name))

from . import chronicle  # noqa: E402 -- 115's campaign clock and sourced memory (docs/CHRONICLE.md)

ADAPTERS = tuple(sorted((*ADAPTERS, chronicle.ADAPTER, dictation.ADAPTER), key=lambda adapter: adapter.name))

from . import world  # noqa: E402 -- 115's places, rumors, faction decisions and NPC minds (docs/WORLD.md)

ADAPTERS = tuple(sorted((*ADAPTERS, world.ADAPTER), key=lambda adapter: adapter.name))

from . import voicecast  # noqa: E402 -- 083's voice casting and character voice performance (docs/VOICE_CASTING.md)

ADAPTERS = tuple(sorted((*ADAPTERS, voicecast.ADAPTER), key=lambda adapter: adapter.name))

from . import forks  # noqa: E402 -- 115's divergent offline scenes (049) and fork/retcon review (054) (docs/FORKS.md)

ADAPTERS = tuple(sorted((*ADAPTERS, forks.ADAPTER), key=lambda adapter: adapter.name))

from . import story  # noqa: E402 -- 081's story explorer: threads of the ledger and their outcomes (docs/STORY.md)

ADAPTERS = tuple(sorted((*ADAPTERS, story.ADAPTER), key=lambda adapter: adapter.name))

from . import prep  # noqa: E402 -- 115's campaign preparation: catalogs, ruleset contracts, scene prep (docs/PREP.md)

ADAPTERS = tuple(sorted((*ADAPTERS, prep.ADAPTER), key=lambda adapter: adapter.name))

from . import companions, ensemble, table  # noqa: E402 -- 115's play at the table: 058, 051, 050 (docs/TABLE.md)

ADAPTERS = tuple(sorted((*ADAPTERS, companions.ADAPTER, ensemble.ADAPTER, table.ADAPTER),
                        key=lambda adapter: adapter.name))

from . import voices  # noqa: E402 -- 116's review of a voice casting change (docs/LISTEN.md)

ADAPTERS = tuple(sorted((*ADAPTERS, voices.ADAPTER), key=lambda adapter: adapter.name))

from . import time  # noqa: E402 -- 116's downtime, offscreen plans and commitments on campaign time (docs/TIME.md)

ADAPTERS = tuple(sorted((*ADAPTERS, time.ADAPTER), key=lambda adapter: adapter.name))

from . import rules  # noqa: E402 -- 116's Rules page: mechanics authoring (086) and recorded rolls (075) (docs/RULES_PAGE.md)

ADAPTERS = tuple(sorted((*ADAPTERS, rules.ADAPTER), key=lambda adapter: adapter.name))

from . import authoring  # noqa: E402 -- 116's Authoring page: 087 proposals, 082 audits, 079 upgrades (docs/AUTHORING_PAGE.md)

ADAPTERS = tuple(sorted((*ADAPTERS, authoring.ADAPTER), key=lambda adapter: adapter.name))

from . import attitudes, transfer  # noqa: E402 -- 116: a chat copied into another campaign (084), an NPC attitude (078)

ADAPTERS = tuple(sorted((*ADAPTERS, attitudes.ADAPTER, transfer.ADAPTER), key=lambda adapter: adapter.name))

from . import encounter, growth, mystery

ADAPTERS = tuple(sorted((*ADAPTERS, encounter.ADAPTER, growth.ADAPTER, mystery.ADAPTER), key=lambda adapter: adapter.name))

from . import prompt_history, quick_replies, tracker  # noqa: E402

ADAPTERS = tuple(sorted((*ADAPTERS, prompt_history.ADAPTER, quick_replies.ADAPTER, tracker.ADAPTER),
                        key=lambda adapter: adapter.name))

from . import tracker_history  # noqa: E402

ADAPTERS = tuple(sorted((*ADAPTERS, tracker_history.ADAPTER), key=lambda adapter: adapter.name))

__all__ = ["ADAPTERS"]
