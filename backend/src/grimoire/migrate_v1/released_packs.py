"""The two declarative packs delivered with the 0.2.1 release. No user paths are opened here."""
import hashlib
import json
from functools import lru_cache
from importlib.resources import files

RELEASE = "release-0.2.1"
PACK_IDS = ("d20-basic", "pool-basic")
BUNDLE_SHA256 = "1066524acca4d849970a1b7c8f929dfa7d472fd9b41490145b77f244446a96dd"


@lru_cache(maxsize=1)
def _bundle():
    data = json.loads(files(__package__).joinpath("released_packs.json").read_bytes())
    canonical = json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(canonical).hexdigest() != BUNDLE_SHA256 or sorted(data) != list(PACK_IDS):
        raise ValueError("the installed 0.2.1 rules bundle does not match the reviewed release")
    return data


def filenames(module):
    return tuple(_bundle()[module])


def read(path):
    release, module, member = path.split("/", 2)
    if release != RELEASE or module not in PACK_IDS:
        raise ValueError("unknown bundled V1 rules source")
    return _bundle()[module][member].encode("utf-8")
