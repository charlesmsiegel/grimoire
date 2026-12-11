"""The ported section parser against the released 0.2.1 ``playstate`` reader."""
import json

import pytest

from grimoire.import_v1.play_state import read_original
from import_fixtures import Env
from test_v1_portrayal_release import run_tagged, tagged  # noqa: F401
from v1_fixture import CAMPAIGN

BODIES = {
    "plain": b"Just a paragraph.\nAnd a second line.\n",
    "prose-with-heading": b"She waits.\n\n## Knows\nThis stays prose.\n",
    "structured": b"---\nupdated: 2026-01-02T03:04:05Z\n---\n## Current state\nAt the gate.\n\n## Knows\nA fact.\n\n## Suspects\nA doubt.\n",
    "crlf": b"---\r\nupdated: 2026-01-02\r\n---\r\n## Current State\r\nAt the gate.\r\n\r\n##  knows \r\nA fact.\r\n",
    "no-frontmatter": b"## Suspects\nOnly a doubt.\n",
    "empty": b"",
    "blank-lines-first": b"\n\n## Knows\nLeading blank lines.\n",
    "repeated": b"## Knows\nFirst.\n\n## Knows\nSecond.\n\n## Current state\nHere.\n\n## Knows\n",
    "unknown-heading": b"## Current state\nHere.\n\n## Mood\nStays inside current state.\n",
    "headings-only": b"## Current state\n\n## Knows\n",
    "indented": b"   ## Knows\nIndented heading.\n",
}


def test_sections_match_the_released_reader(tagged, tmp_path):
    env = Env(tmp_path)
    try:
        for kind, tail in (("characters", "state.md"), ("pcs", "play/state.md")):
            for name, raw in BODIES.items():
                path = env.v1 / CAMPAIGN / kind / name / tail
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
        expected = run_tagged(tagged, env, """
import json, sys
from pathlib import Path
from grimoire.store import playstate
root = Path(sys.argv[1]) / 'campaigns' / sys.argv[2]
names = sorted(p.name for p in (root / 'characters').iterdir() if (p / 'state.md').exists())
print(json.dumps({kind: {name: playstate.read_state(root, name, kind) for name in names} for kind in ('characters', 'pcs')}))
""")
    finally:
        env.store.close()
    assert set(expected["characters"]) == set(BODIES)
    for kind in ("characters", "pcs"):
        for name, raw in BODIES.items():
            ours = read_original(raw)
            assert {"current_state": ours.current_state, "knows": ours.knows, "suspects": ours.suspects,
                    "updated": ours.updated} == expected[kind][name], (kind, name)


@pytest.mark.parametrize("raw", [b"\xff\xfe", b"ok \x80"])
def test_bytes_the_released_reader_cannot_decode_are_not_guessed(raw):
    assert read_original(raw) is None
