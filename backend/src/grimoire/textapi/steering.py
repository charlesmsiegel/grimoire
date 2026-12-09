"""The table owner's explicit director-generation actions."""
from grimoire.play import steering


def target(api, args):
    with api.store.lock:
        return steering.target(api.runner, api.runner._context(api._chat(args)), api.player_handle)


def direct(api, args):
    return steering.direct(api.runner, api._chat(args), api.player_handle, turn=args.get("turn"),
                           expected=args.get("expected"), request_id=args.get("request_id"), text=args.get("text"))


OPS = {"play.direct_target": target, "play.direct": direct}
