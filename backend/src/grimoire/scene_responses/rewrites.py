"""Attribute V1 stored rewrites to the current qualified response part before offering restoration."""
from __future__ import annotations

import json

from grimoire.scene_material import read_file
from .library import source_files


def qualified(records, posts, rid, active):
    result, used = [], set()
    for index, post in enumerate(posts):
        if post.get("response_id") != rid or post.get("kind","text") != "text":
            continue
        part = post.get("response_part") or ""
        keys = (rid + "#" + part if part else rid, rid, post.get("post_id"))
        for key in dict.fromkeys(k for k in keys if k):
            row = records.get(key)
            if (key in used or not isinstance(row,dict) or not isinstance(row.get("original"),str)
                    or row.get("stored") != post["content"] or row.get("variant",active) != active
                    or key == rid and part and "part" in row):
                continue
            used.add(key)
            result.append({"key":key, "index":index, "original":row["original"], "stored":row["stored"],
                           "rules":[r for r in row.get("rules",[]) if isinstance(r,str)]})
            break
    return result


def originals(store, history, owner, group, posts):
    rid, active = group["id"], group.get("active")
    if not active or group["kind"] != "response":
        return []
    variant = next((v for v in group["variants"] if v["id"] == active),{})
    rewrites = variant.get("stored_rewrites")
    if variant.get("made_by",{}).get("kind") in ("restore","owner_edit","reroll","extend"):
        docs = rewrites if isinstance(rewrites,dict) else {}
    else:
        path = history.source.path.rsplit("/scenes/",1)[0] + "/rewrites/" + str(history.source.scene_id) + ".json"
        ref = source_files(store,history,owner).get(path)
        if not ref:
            return []
        try:
            docs = json.loads(read_file(store,ref,owner))
        except (ValueError, RecursionError):
            return []
        if not isinstance(docs,dict):
            return []
    return qualified(docs,posts,rid,active)


def joined_original(rows, posts, members, joiner, incoming, fired):
    by_index = {row["index"]:row for row in rows}
    if not by_index and not fired:
        return None
    prefix = "\n\n".join(by_index[i]["original"] if i in by_index else posts[i]["content"] for i in members)
    ids = [rid for i in members if i in by_index for rid in by_index[i]["rules"]]
    return prefix + joiner + incoming, list(dict.fromkeys([*ids,*fired]))
