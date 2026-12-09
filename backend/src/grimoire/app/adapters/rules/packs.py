"""Open the current, historical and original revisions of imported rules packs from the Rules page."""
import json

from grimoire.migrate_v1._text import parse_frontmatter
from grimoire.core.identity import SourceRef
from grimoire.mechanicsstore.v1_pack import edit_member, open_pack, original_chunk, read_member
from grimoire.mechanicsstore.v1_samples import instantiate_sample, sample_scopes
from grimoire.store import StoreError
from grimoire.textapi import ApiRefused


def available(ctx, *, source_id=None):
    rows = []
    with ctx.store.read_pass():
        for source in ctx.store.source_facts().prints:
            if source_id is not None and source != source_id:
                continue
            if not source.startswith("import:") or not source.endswith(":mechanics"):
                continue
            stored = ctx.store.check_source(source)
            if isinstance(stored, str) or stored.manifest.owner != ctx.owner:
                continue
            for ref, rev in stored.manifest.head_refs().items():
                if ref.kind == "rules-pack":
                    target = ref.at(rev)
                    try:
                        pack = open_pack(ctx.store, ref, owner=ctx.owner)
                        rows.append({"ref": str(pack.ref), "id": pack.id, "name": pack.name})
                    except (ValueError, KeyError, TypeError, StoreError):
                        rows.append({"ref": str(target), "name": target.entity_id, "problem": "pack_unavailable"})
    return rows


def sample(ctx, args, *, commit):
    if args.get("audience") != "director":
        raise ApiRefused("sample_unavailable", "Open the director view to create a pack sample.")
    try:
        keys = {"pack", "path", "scope", "id", "audience"} | ({"review"} if commit else set())
        if set(args) != keys:
            raise ValueError("provide the reviewed sample and destination")
        return instantiate_sample(ctx.store, ctx.handle, owner=ctx.owner, pin=SourceRef.parse(args["pack"]),
                                  path=args["path"], scope=args["scope"], holder=args["id"],
                                  review=args.get("review"), commit=commit)
    except (ValueError, KeyError, TypeError, StoreError) as error:
        raise ApiRefused("sample_unavailable", str(error)) from error


def _view(ctx, ref):
    pack = open_pack(ctx.store, ref, owner=ctx.owner)
    manifest = ctx.store.read_source(ref.source).manifest
    key = "rules-pack/" + ref.entity_id
    data = {"ref": str(pack.ref), "id": pack.id, "name": pack.name,
            "current": str(open_pack(ctx.store, ref.unpinned(), owner=ctx.owner).ref),
            "original": str(ref.at(manifest.extra["original_packs"][key]))}
    return pack, data


def _content(ctx, pack, path, text):
    # V1's native content reader uses universal newlines; the original download retains its exact bytes.
    meta, body = parse_frontmatter(text.replace("\r\n", "\n").replace("\r", "\n"))
    companion = path[:-3] + ".sheet.json"
    sheet = {}
    if companion in pack.members:
        try:
            raw = json.loads(read_member(ctx.store, pack, companion, owner=ctx.owner))
        except (UnicodeError, ValueError, RecursionError):
            raw = {}
        if isinstance(raw, dict):
            fields = raw.get("fields")
            sheet = {"type": raw.get("sheet_type"), "fields": fields if isinstance(fields, dict) else {}}
    return {"name": meta.pop("name", path.rpartition("/")[2][:-3]), "body": body,
            "properties": meta, "sheet": sheet, "sheet_path": companion if companion in pack.members else None}


def call(ctx, args, operation):
    try:
        ref = SourceRef.parse(args.get("ref"))
        if not ref.pinned:
            raise ValueError("choose a pinned rules pack")
        path = args.get("path")
        if operation == "save":
            text = args.get("text")
            if not isinstance(path, str) or not isinstance(text, str):
                raise ValueError("select an existing file and enter its text")
            ref = edit_member(ctx.store, ctx.handle, ref, path, text.encode("utf-8"), owner=ctx.owner)
        with ctx.store.read_pass():
            pack, data = _view(ctx, ref)
            if operation == "open":
                return {**data, "members": [{"path": path, "role": role} for path, (role, _) in pack.members.items()]}
            if not isinstance(path, str) or path not in pack.members:
                raise ValueError("select a file in the current pack")
            if operation == "original":
                return original_chunk(ctx.store, pack, path, args.get("part", 0), ctx.owner)
            raw = read_member(ctx.store, pack, path, owner=ctx.owner)
            try:
                text = raw.decode("utf-8")
            except UnicodeError:
                text = None
            role = pack.members[path][0]
            entry = _content(ctx, pack, path, text) if role == "content" and text is not None else None
            if entry is not None:
                try:
                    choices = sample_scopes(ctx.store, ref.source.split(":")[1], ctx.owner)
                    entry["scopes"] = [{"scope": key, "name": row[0]} for key, row in choices.items()]
                except (ValueError, KeyError, TypeError, StoreError):
                    entry["scope_problem"] = "The imported destinations could not be verified."
            return {**data, "path": path, "role": role, "text": text, "entry": entry}
    except (ValueError, KeyError, TypeError, StoreError) as error:
        raise ApiRefused("pack_unavailable", str(error)) from error
