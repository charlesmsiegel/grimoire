"""Issue a turn's planned generation calls, one metered provider call per speaking NPC.

The plan decides which calls exist (``grimoire.generation.plan_generation_turn``); the briefs decide
what each call sees. The runtime only checks that they agree, issues the calls in plan order, lets
each later speaker hear the lines accepted before it, screens every accepted reply and stops at the
first call that does not end with a line. It returns proposals: nothing is committed or persisted.
No text reaches a consumer before it is accepted and screened.
"""

from __future__ import annotations

import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Literal

from grimoire.core.authority import DIRECTOR
from grimoire.core.identity import InstanceRef, SourceRef
from grimoire.core.inference import CallId, InferenceStage, PlannedCall
from grimoire.core.model import ControlAssignment
from grimoire.evals.text import contains_normalized_phrase, normalize
from grimoire.generation import (
    DirectorBrief, GenerationError, HeardLine, NpcBrief, checked_controls, controller,
    decision_messages, decision_options, npc_messages, read_pick, require_director, screen_reply,
)
from grimoire.generation.brief import fit_director_schedule
from grimoire.generation.presentation import (
    MAX_SUGGESTION_CHARS, PLANNING_MAX_OUTPUT_TOKENS, planning_messages, with_suggestion,
)
from grimoire.generation.delivery import ContributionMode
from grimoire.goals import Choice
from grimoire.providers.adapter import Approvals, CallResult, ProviderAdapter
from grimoire.providers.cancel import CancelToken
from grimoire.providers.config import RouteChoice
from grimoire.providers.meter import TurnMeter
from grimoire.providers.request import ModelRequest
from grimoire.security import WorkerHandle
from grimoire.voice import ResolvedVoice

from .fence import FenceToken, cancel_when_stale

#: What one planned call came to. Only ``accepted`` produced a line.
CallStatusLabel = Literal["accepted", "rejected", "incomplete", "failed", "cancelled", "refused", "not_issued"]
#: How the turn ended. Only ``complete`` means every planned call produced a line.
TurnStatus = Literal["complete", "halted", "cancelled", "stale"]
#: The display name of the scene-level reply in later speakers' transcripts.
NARRATOR = "Narrator"
DEFAULT_MAX_OUTPUT_TOKENS = 400
#: A pick is one number: a decision call never needs room to write.
DECISION_MAX_OUTPUT_TOKENS = 8
_SUPPORTED = frozenset({InferenceStage.NPC_GENERATION, InferenceStage.DIRECTOR_GENERATION})
PromptObserver = Callable[[CallId, NpcBrief, ModelRequest, RouteChoice], None]
_PROMPT_OBSERVER: ContextVar[tuple[TurnMeter, PromptObserver] | None] = ContextVar("npc_prompt_observer", default=None)
_TURN_SAMPLING = ContextVar("turn_sampling", default=None)


@contextmanager
def use_turn_sampling(meter: TurnMeter, sampling) -> Iterator[None]:
    """Scope reviewed sampling and its send guard to the current turn's meter."""
    token = _TURN_SAMPLING.set((meter, sampling))
    try:
        yield
    finally:
        _TURN_SAMPLING.reset(token)

_RESPONSE_OPTIONS = ContextVar("response_turn_options", default=None)


@contextmanager
def use_response_turn_options(meter: TurnMeter, options) -> Iterator[None]:
    """Apply reviewed length guidance and its fence without changing runtime overrides' call signature."""
    token = _RESPONSE_OPTIONS.set((meter, options))
    try:
        yield
    finally:
        _RESPONSE_OPTIONS.reset(token)



@dataclass(frozen=True, slots=True)
class NpcTrackerRequest:
    lines: tuple[str, ...]
    restricted: tuple[str, ...]
    public: tuple[str, ...]
    max_input_tokens: int
    write_guard: Callable

    def messages(self, original, limit):
        from grimoire.context import estimate_tokens

        role, system = original[0]
        block = "Tracker state available to this character:\n" + "\n".join(self.lines)
        with_tracker = ((role, system + "\n\n" + block), *original[1:])
        budget = self.max_input_tokens if limit is None else min(self.max_input_tokens, limit)
        if sum(estimate_tokens(value) + 4 for _, value in with_tracker) > budget:
            return None
        return with_tracker

    def exposes_private(self, text):
        reply = normalize(text)
        repeated = [phrase for phrase in map(normalize, self.restricted) if contains_normalized_phrase(reply, phrase)]
        if not repeated:
            return False
        public = tuple(normalize(prior) for prior in self.public)
        return any(not any(contains_normalized_phrase(prior, phrase) for prior in public) for phrase in repeated)


_NPC_TRACKER: ContextVar[tuple[TurnMeter, Mapping[InstanceRef, NpcTrackerRequest]] | None] = ContextVar(
    "npc_tracker", default=None)


@contextmanager
def use_npc_tracker(meter: TurnMeter, requests: Mapping[InstanceRef, NpcTrackerRequest]) -> Iterator[None]:
    """Use reviewed Tracker projections only for this ordinary turn."""
    token = _NPC_TRACKER.set((meter, requests))
    try:
        yield
    finally:
        _NPC_TRACKER.reset(token)


@contextmanager
def observe_npc_prompts(meter: TurnMeter, observer: PromptObserver | None) -> Iterator[None]:
    """Observe accepted NPC requests on this run's meter, without changing the runtime call interface."""
    if observer is None:
        yield
        return
    token = _PROMPT_OBSERVER.set((meter, observer))
    try:
        yield
    finally:
        _PROMPT_OBSERVER.reset(token)


def _ordinary_guard(shared, ordinary):
    if ordinary is None:
        return shared

    @contextmanager
    def guarded():
        with shared() if shared is not None else nullcontext(), ordinary():
            yield

    return guarded


SendGuard = Callable[[], AbstractContextManager[None]]
ReviewedKnowledgeGuard = Callable[[NpcBrief], AbstractContextManager[None]]
_REVIEWED_KNOWLEDGE_GUARD: ContextVar[tuple[TurnMeter, ReviewedKnowledgeGuard] | None] = ContextVar(
    "reviewed_knowledge_guard", default=None)


@contextmanager
def use_reviewed_knowledge_guard(meter: TurnMeter, guard: ReviewedKnowledgeGuard) -> Iterator[None]:
    """Check reviewed knowledge only when a request on this meter carries it."""
    token = _REVIEWED_KNOWLEDGE_GUARD.set((meter, guard))
    try:
        yield
    finally:
        _REVIEWED_KNOWLEDGE_GUARD.reset(token)


def _knowledge_send_guard(
    meter: TurnMeter, brief: NpcBrief | DirectorBrief, previous: SendGuard | None,
) -> SendGuard | None:
    current = _REVIEWED_KNOWLEDGE_GUARD.get()
    if current is None or current[0] is not meter or not isinstance(brief, NpcBrief) or not brief.reviewed_entry_ids:
        return previous
    _, guard = current

    @contextmanager
    def check() -> Iterator[None]:
        with (previous() if previous is not None else nullcontext()), guard(brief):
            yield

    return check


@dataclass(frozen=True, slots=True)
class GeneratedLine:
    """One accepted, screened, unreviewed proposal. ``actor`` is ``None`` for the director reply."""

    call_id: CallId
    actor: InstanceRef | None
    speaker: str
    actor_revision: SourceRef | None  # the actor's own selected revision (a derived portrayal, say)
    voice_profile: SourceRef | None  # the profile revision its voice came from (maybe an ancestor's)
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class CallOutcome:
    """One planned call's end. ``reason`` is a rejection, refusal, error kind or finish reason."""

    call_id: CallId
    status: CallStatusLabel
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class TurnOutcome:
    """The turn's lines (none when stale) and every planned call's outcome, in plan order.

    ``meter_token`` is the ``token`` of the meter ``run_turn`` billed these calls to. Two meters on
    one plan have the same call ids, so only it ties the lines to their own bill
    (``record.recorded_turn``). It is a plain string, not the meter, so an outcome pickles and
    keeping one never keeps its meter alive (the adapter refuses a second live meter for a turn).
    """

    status: TurnStatus
    lines: tuple[GeneratedLine, ...]
    calls: tuple[CallOutcome, ...]
    meter_token: str | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class DecisionOutcome:
    """What one planned ``decision`` call came to (045).

    ``pick`` is the (goal id, approach id) the call chose among the brief's possible approaches, or
    ``None`` when it ended without a usable pick: then the policy's own order decides, and ``reason``
    says why (``unreadable_pick``, a provider refusal, an error kind, ``cancelled`` or ``stale``).
    ``status`` is the call's own status on the meter, and the call is billed either way. ``skipped``
    means no call was made, because there was nothing to offer: ``reason`` is ``no_intention``,
    ``nothing_to_decide``, ``too_many_options`` or ``option_leak``. ``basis`` is the choice the call
    decided on (``None`` for ``no_intention``): ``run_turn`` holds the narration brief to its agenda,
    knowledge and scene, so neither a pick nor the fallback can be rebound to another choice.
    """

    call_id: CallId
    actor: InstanceRef
    status: CallStatusLabel | Literal["skipped"]
    pick: tuple[str, str] | None = None
    reason: str | None = None
    meter_token: str | None = field(default=None, repr=False, compare=False)
    basis: Choice | None = field(default=None, repr=False, compare=False)


def _same_ground(intention: Choice | None, basis: Choice | None) -> bool:
    """Whether a narration brief's choice was made on the very ground a decision call decided on: the
    same agenda, knowledge and scene. Only its selection may differ, and ``run_turn`` checks that apart."""
    if intention is None or basis is None:
        return intention is basis
    return ((intention.agenda, intention.knowledge, intention.present, intention.unrecognised)
            == (basis.agenda, basis.knowledge, basis.present, basis.unrecognised))


def _briefs(briefs: object) -> tuple[NpcBrief, ...]:
    if isinstance(briefs, (str, bytes)):
        raise GenerationError("bad_brief", "briefs must be a sequence of NpcBrief values")
    try:
        briefs = tuple(briefs)  # type: ignore[arg-type]
    except TypeError:
        raise GenerationError("bad_brief", "briefs must be a sequence of NpcBrief values") from None
    if not all(isinstance(brief, NpcBrief) for brief in briefs):
        raise GenerationError("bad_brief", "briefs must be NpcBrief values")
    return briefs


def _assign(meter: TurnMeter, briefs: tuple[NpcBrief, ...], director: DirectorBrief | None,
            controls: tuple[ControlAssignment, ...],
            decided: dict[CallId, DecisionOutcome]) -> list[tuple[PlannedCall, NpcBrief | DirectorBrief]]:
    """Each planned call with its brief, or a refusal before any call is issued.

    A ``decision`` call must already have run (or been skipped) on this meter through ``decide``
    (``decision_not_run``), and the NPC's brief must then carry what it decided: its pick as the
    choice's ``selection``, or no selection when it fell back to the policy (``decision_ignored``). A
    plan with two decision calls about one NPC is ``duplicate_decision``. Narration never re-decides.
    """
    plan = meter.ledger.plan
    by_actor: dict[str, NpcBrief] = {}
    for brief in briefs:
        if brief.actor.campaign_id != plan.campaign_id:
            raise GenerationError("extra_brief", f"{brief.actor} is not in campaign {plan.campaign_id}")
        if brief.actor.instance_id in by_actor:
            raise GenerationError("duplicate_brief", f"{brief.actor} has two briefs")
        if brief.cast is not None and brief.cast != plan.present_actor_ids:
            # 039: the intention was chosen for another scene. An approach may need an actor who has left,
            # and an arrival may switch on a limit that would forbid it: choose again for this turn.
            raise GenerationError("intention_cast_mismatch", f"the intention for {brief.actor} was chosen for "
                                  "another set of present actors than this turn's")
        by_actor[brief.actor.instance_id] = brief
    pairs: list[tuple[PlannedCall, NpcBrief | DirectorBrief]] = []
    used: set[str] = set()
    planners: set[str] = set()
    directed = False
    picks: dict[str, DecisionOutcome] = {}
    for call in plan.calls:
        if call.stage is InferenceStage.DECISION:
            if call.actor_id in picks:
                raise GenerationError("duplicate_decision", f"two decision calls are planned about {call.actor_id}")
            outcome = decided.get(call.call_id)
            ran = outcome is not None and (outcome.status == "skipped") == (meter.status(call.call_id) == "forgone")
            if outcome is None or outcome.meter_token != meter.token or not ran:
                raise GenerationError("decision_not_run", f"{call.call_id} must be decided before the turn runs")
            picks[call.actor_id] = outcome  # type: ignore[index]
            continue
        if call.stage is InferenceStage.PLANNING and call.actor_id is not None:
            # 068: an optional presentation suggestion, issued in plan order before its NPC's own reply.
            if meter.status(call.call_id) is not None:
                raise GenerationError("call_already_run", f"{call.call_id} already ran on this meter")
            if call.actor_id in planners:
                raise GenerationError("duplicate_planning", f"two planning calls are planned about {call.actor_id}")
            if call.actor_id in used or directed:
                raise GenerationError("planning_not_first", f"{call.call_id} is planned after a reply it would shape")
            brief = by_actor.get(call.actor_id)  # type: ignore[arg-type]
            if brief is None:
                raise GenerationError("missing_brief", f"{call.call_id} has no brief")
            planners.add(call.actor_id)  # type: ignore[arg-type]
            pairs.append((call, brief))
            continue
        if call.stage not in _SUPPORTED:
            raise GenerationError("unsupported_stage", f"{call.call_id} is a {call.stage} call; this "
                                  "runtime issues only npc_generation, director_generation and planning")
        if meter.status(call.call_id) is not None:
            raise GenerationError("call_already_run", f"{call.call_id} already ran on this meter")
        if call.stage is InferenceStage.DIRECTOR_GENERATION:
            if director is None:
                raise GenerationError("director_mismatch", "a director reply is planned but no director brief")
            owners = {actor_id: controller(plan.campaign_id, actor_id, controls)
                      for actor_id in plan.present_actor_ids}
            if None in owners.values():
                raise GenerationError("unassigned_actor", "every present actor needs a controller for a director reply")
            players = frozenset(actor_id for actor_id, owner in owners.items() if owner != DIRECTOR)
            # Both the plan's player characters and control now must agree with the brief.
            if (director.campaign_id != plan.campaign_id or director.players != players
                    or director.players != frozenset(plan.player_controlled_ids)):
                raise GenerationError("director_mismatch",
                                      "the director brief names other player characters than control does now")
            directed = True
            pairs.append((call, director))
            continue
        if directed:
            # Narration answers the speakers; it never runs mid-turn for a later NPC to build on.
            raise GenerationError("director_not_last", f"{call.call_id} is planned after the director reply")
        brief = by_actor.get(call.actor_id)  # type: ignore[arg-type]
        if brief is None:
            raise GenerationError("missing_brief", f"{call.call_id} has no brief")
        used.add(call.actor_id)  # type: ignore[arg-type]
        pairs.append((call, brief))
    for actor_id, brief in by_actor.items():
        selection = brief.intention.selection if brief.intention is not None else None
        # Without a decision call on this meter a selection is a reroll's replayed record (045), which
        # ``choose`` held to what is possible and permitted, as it holds any selection.
        decided = picks.get(actor_id)
        # A brief with no choice is fine only when there was none to decide on (``no_intention``).
        if decided is not None and (selection != decided.pick or not _same_ground(brief.intention, decided.basis)):
            raise GenerationError("decision_ignored", f"the brief for {brief.actor} does not carry what a "
                                  "decision call on this meter picked")
    if planners - used:
        # A suggestion only ever shapes the planner's own reply in the same turn.
        raise GenerationError("planner_not_speaking", f"planning for actors with no reply: {sorted(planners - used)}")
    extra = sorted(set(by_actor) - used)
    if extra:
        raise GenerationError("extra_brief", f"briefs for actors with no planned call: {extra}")
    if director is not None and not directed:
        raise GenerationError("director_mismatch", "a director brief was given but no director reply is planned")
    for actor_id in used:
        # A hand-built plan or brief cannot voice a player character.
        require_director(plan.campaign_id, actor_id, controls)
    return pairs


#: The longest fallback reason a decision record keeps (``grimoire.decisions``).
_MAX_REASON = 64
#: ``decision_messages``' refusals that mean there is nothing to offer: no call is made, the policy decides.
_NOTHING_TO_OFFER = frozenset({"no_intention", "nothing_to_decide", "too_many_options", "option_leak"})


def _reason(result: CallResult) -> str | None:
    if result.status == "refused":
        return result.refusal_reason
    if result.status == "incomplete":
        return result.finish_reason or "incomplete"
    return result.error.kind if result.error is not None else None


class GenerationRuntime:
    """Fixed provider routing for a turn's generation calls; the handle and approvals pass through."""

    def __init__(self, adapter: ProviderAdapter, routes: Sequence[RouteChoice], handle: WorkerHandle, *,
                 approvals: Approvals | None = None, max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
                 temperature: float | None = None) -> None:
        routes = tuple(routes)
        if not routes or not all(isinstance(route, RouteChoice) for route in routes):
            raise ValueError("routes must be a nonempty sequence of RouteChoice")
        if isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int) or max_output_tokens < 1:
            raise ValueError("max_output_tokens must be an int >= 1")
        self._adapter = adapter
        self._routes = routes
        self._handle = handle
        self._approvals = approvals
        self._max_output_tokens = max_output_tokens
        self._temperature = temperature
        self.reads_post_images = lambda route: False
        # Per meter: two meters on one plan share call ids, and a finished turn's outcomes go with it.
        self._decided: weakref.WeakKeyDictionary[TurnMeter, dict[CallId, DecisionOutcome]] = \
            weakref.WeakKeyDictionary()

    def _request(self, messages: tuple[ChatMessage | tuple[str, str], ...],
                 max_output_tokens: int | None = None) -> ModelRequest:
        return ModelRequest.from_generation_messages(messages, max_output_tokens or self._max_output_tokens,
                                                     temperature=self._temperature)

    def critique_offer(self, messages):
        """Quote the first configured route and its exact wire bytes for one bounded, optional critique."""
        from hashlib import sha256
        from grimoire.context import estimate_tokens
        from grimoire.providers import envelope, request_body

        route = self._routes[0]
        endpoint = self._adapter._registry.get(route.provider_id)
        request = self._request(messages, min(320, self._max_output_tokens))
        payload = envelope(endpoint.completions_url, request_body(request, endpoint, route.model))
        return {"provider": route.provider_id, "host": endpoint.host_label, "model": route.model,
                "calls": 1, "input_tokens": sum(estimate_tokens(text) for _, text in messages),
                "max_output_tokens": request.max_output_tokens, "wire_digest": sha256(payload).hexdigest()}

    def issue_critique(self, meter, call, messages, wire_digest):
        if call.stage != InferenceStage.CRITIQUE or self.critique_offer(messages)["wire_digest"] != wire_digest:
            raise GenerationError("critique_mismatch", "The approved voice check changed.")
        request = self._request(messages, min(320, self._max_output_tokens))
        return self._adapter.execute(meter, call, request, self._routes[:1], self._handle, approvals=self._approvals)

    def prepare_frozen(self, build, pictures=None):
        """Resolve and freeze each configured serving attempt, including its protocol-specific tail."""
        prepared = {}
        modes = {}
        retained = None
        for route in self._routes:
            endpoint = self._adapter._registry.get(route.provider_id)
            messages, mode = build(route.model, endpoint.assistant_prefill)
            request = self._request(messages)
            if pictures is not None:
                from dataclasses import replace
                from grimoire.providers.request import compose_images
                if retained is not None:
                    request = replace(request, messages=tuple(replace(m, images=tuple(
                        r for r in m.images if (r.chat, r.post, r.image, r.audience) in retained)) for m in request.messages))
                request = compose_images(request, pictures.budget(route))
                if retained is None:
                    retained = {(r.chat, r.post, r.image, r.audience) for m in request.messages for r in m.images}
            prepared[route] = request
            modes[route] = mode
        return prepared, modes

    def send_frozen(self, meter, call, prepared, dispatch, pictures=None, *, cancel=None, send_guard=None):
        """Use the same per-attempt authorization, credentials, billing and fallback as fresh calls."""
        guard = {"send_guard": send_guard} if send_guard is not None else {}
        return self._adapter.execute(meter, call, prepared[self._routes[0]], self._routes, self._handle,
                                     approvals=self._approvals, request_variants=prepared, before_dispatch=dispatch,
                                     post_images=pictures, cancel=cancel, **guard)

    def decide(self, meter: TurnMeter, call: PlannedCall, brief: NpcBrief, *, controls: Iterable[ControlAssignment],
               token: FenceToken | None = None, cancel: CancelToken | None = None, send_guard=None) -> DecisionOutcome:
        """Issue one planned ``decision`` call (045): the NPC picks among its brief's possible approaches.

        Refused before the call: a call that is not a planned ``decision`` about ``brief``'s actor
        (``decision_mismatch``) or that already ran or was skipped on ``meter`` (``call_already_run``), a
        brief whose choice was made for another set of present actors (``intention_cast_mismatch``) or
        already carries a selection (``already_selected``), an actor that is not director-controlled now,
        and whatever the adapter refuses before sending (it raises, and nothing is recorded). With nothing
        to offer (no choice on the brief, fewer than two possible approaches, too many, or an option that
        would state a secret) no call is made: the outcome is ``skipped`` with that reason, and the
        policy's order decides. Otherwise the call is billed to ``meter`` and the outcome's ``pick`` is the
        option it named, or ``None`` (the policy's order decides) when the reply names none, the call
        failed or was cancelled, or the run went stale. Build the NPC's generation brief with
        ``choose(..., selected=pick)`` when there is a pick; ``run_turn`` on this runtime and meter then
        checks it does.
        """
        if not isinstance(meter, TurnMeter):
            raise GenerationError("bad_meter", "decide needs the turn's TurnMeter")
        if not isinstance(brief, NpcBrief):
            raise GenerationError("bad_brief", "decide needs the NPC's NpcBrief")
        if token is not None and not isinstance(token, FenceToken):
            raise GenerationError("bad_token", "token must be a FenceToken from RunFence.claim")
        if cancel is not None and not isinstance(cancel, CancelToken):
            raise GenerationError("bad_cancel", "cancel must be a CancelToken")
        plan = meter.ledger.plan
        if (not isinstance(call, PlannedCall) or call not in plan.calls or call.stage is not InferenceStage.DECISION
                or call.actor_id != brief.actor.instance_id or plan.campaign_id != brief.actor.campaign_id):
            raise GenerationError("decision_mismatch", f"no planned decision call about {brief.actor} on this meter")
        decided = self._decided.setdefault(meter, {})
        if meter.status(call.call_id) is not None or call.call_id in decided:
            raise GenerationError("call_already_run", f"{call.call_id} already ran on this meter")
        if brief.intention is not None and brief.cast != plan.present_actor_ids:
            raise GenerationError("intention_cast_mismatch", f"the choice for {brief.actor} was made for another "
                                  "set of present actors than this turn's")
        if brief.intention is not None and brief.intention.selection is not None:
            raise GenerationError("already_selected", f"the choice for {brief.actor} was already selected")
        require_director(plan.campaign_id, brief.actor.instance_id, checked_controls(controls))

        def ended(status: CallStatusLabel | Literal["skipped"], pick: tuple[str, str] | None = None,
                  reason: str | None = None) -> DecisionOutcome:
            if token is not None and token.stale and status != "skipped":
                pick, reason = None, "stale"
            reason = reason[:_MAX_REASON] if reason is not None else None  # a record keeps a short reason
            outcome = DecisionOutcome(call.call_id, brief.actor, status, pick, reason, meter_token=meter.token,
                                      basis=brief.intention)
            decided[call.call_id] = outcome
            return outcome

        try:
            options = decision_options(brief)
            messages = decision_messages(brief)
        except GenerationError as error:
            if error.reason in _NOTHING_TO_OFFER:
                meter.forgo(call)  # nothing sent, nothing spent, and the turn's usage stays complete
                return ended("skipped", reason=error.reason)
            raise
        cancel = cancel if cancel is not None else CancelToken()
        unwatch = cancel_when_stale(token, cancel)
        try:
            try:
                send_guard = _knowledge_send_guard(meter, brief, send_guard)
                guard = {"send_guard": send_guard} if send_guard is not None else {}
                result = self._adapter.execute(meter, call, self._request(messages, DECISION_MAX_OUTPUT_TOKENS),
                                               self._routes, self._handle, approvals=self._approvals, cancel=cancel, **guard)
            except Exception as error:
                if meter.status(call.call_id) is None:
                    raise  # refused before anything was sent: nothing is billed, and nothing is decided
                return ended(meter.status(call.call_id), reason=getattr(error, "reason", type(error).__name__))  # type: ignore[arg-type]
            if result.status != "accepted":
                return ended(result.status, reason=_reason(result) or result.status)
            pick = read_pick(result.reply, options)
            if pick is None:
                return ended("accepted", reason="unreadable_pick")
            return ended("accepted", pick)
        finally:
            unwatch()

    def _plan(self, meter: TurnMeter, call: PlannedCall, brief: NpcBrief, cancel: CancelToken,
              voices: tuple[ResolvedVoice, ...], outcomes: list[CallOutcome],
              suggestions: dict[InstanceRef, str], send_guard=None) -> CallStatusLabel | Literal["error"]:
        """Issue one optional ``planning`` call (068) and record its outcome; never halts the turn.

        The call sees only the NPC's own brief (no line of this turn). An NPC whose brief carries a
        choice (039/045) gets no call: a suggestion may never compete with a decided intention, so the
        call is forgone (``not_issued``, ``has_choice``) and nothing is billed. A refused, failed,
        incomplete or screened-out suggestion is recorded and the NPC speaks without one, exactly as
        it would with the stage off. A cancellation stops the turn, and so does an exception from the
        adapter (an approvals callback or adapter bug), as it does for a reply: ``failed`` is returned.
        """
        if brief.intention is not None:
            meter.forgo(call)
            outcomes.append(CallOutcome(call.call_id, "not_issued", "has_choice"))
            return "not_issued"
        request = self._request(planning_messages(brief), min(self._max_output_tokens, PLANNING_MAX_OUTPUT_TOKENS))
        try:
            send_guard = _knowledge_send_guard(meter, brief, send_guard)
            guard = {"send_guard": send_guard} if send_guard is not None else {}
            result = self._adapter.execute(meter, call, request, self._routes, self._handle,
                                           approvals=self._approvals, cancel=cancel, **guard)
        except Exception as error:  # a bug, not a provider answer: halt as a reply's call does
            outcomes.append(CallOutcome(call.call_id, "failed", getattr(error, "reason", type(error).__name__)))
            return "error"
        if result.status != "accepted":
            outcomes.append(CallOutcome(call.call_id, result.status, _reason(result)))
            return result.status
        text = (result.reply or "").strip()
        rejected = ("too_long" if len(text) > MAX_SUGGESTION_CHARS
                    else screen_reply(brief, text, voices=voices))
        outcomes.append(CallOutcome(call.call_id, "rejected" if rejected else "accepted", rejected))
        if rejected is None:
            suggestions[brief.actor] = text
            return "accepted"
        return "rejected"

    def run_turn(self, meter: TurnMeter, briefs: Iterable[NpcBrief], *, controls: Iterable[ControlAssignment],
                 director: DirectorBrief | None = None, token: FenceToken | None = None,
                 cancel: CancelToken | None = None, scene_voices: Iterable[ResolvedVoice] = (),
                 hears: Callable[[InstanceRef | None, InstanceRef | None], bool] | None = None,
                 modes: Mapping[InstanceRef, ContributionMode] | None = None, picture_reader=None,
                 send_guard=None, director_schedule_guard=None) -> TurnOutcome:
        """Issue every planned call in order; see the module docstring and docs/GENERATION.md.

        Refused before any call: a ``decision`` call ``decide`` has not run on ``meter``
        (``decision_not_run``) or whose pick the NPC's brief does not carry (``decision_ignored``), a plan
        with any other stage, a call without its brief or a brief
        without its call, a director brief without a planned director reply (or the reverse), a call
        that already ran on ``meter``, any brief actor that is not director-controlled now, and a brief
        whose 039 intention was chosen for another set of present actors than this plan's.
        ``token`` (from ``RunFence.claim``) makes the run stale when a newer run claims the same key:
        a stale run returns no lines. ``cancel`` cancels the in-flight call; nothing runs after it.
        ``scene_voices`` are the other voices present (silent NPCs): a line reproducing one of their
        authored examples is rejected as ``copied_example`` too, as 014 asks for every scene voice.
        ``hears(listener, speaker)`` decides which earlier lines of this turn each later call is given (its
        ``spoken``, also what its reply is screened against): ``listener`` is the brief's actor, ``None`` for
        the director; ``speaker`` the line's actor, ``None`` for a narrator line. Without it every call hears
        every earlier line, as before; a stage (041) gives a rule, so a line never crosses a shut door.
        """
        if not isinstance(meter, TurnMeter):
            raise GenerationError("bad_meter", "run_turn needs the turn's TurnMeter")
        observer = _PROMPT_OBSERVER.get()
        observe_prompt = observer[1] if observer is not None and observer[0] is meter else None
        scoped_options = _RESPONSE_OPTIONS.get()
        options = scoped_options[1] if scoped_options is not None and scoped_options[0] is meter else {}
        response_guidance = options.get("response_guidance")
        ordinary_send_guard = options.get("ordinary_send_guard")
        turn_sampling = _TURN_SAMPLING.get()
        sampling = turn_sampling[1] if turn_sampling is not None and turn_sampling[0] is meter else None
        if director is not None and not isinstance(director, DirectorBrief):
            raise GenerationError("bad_brief", "director must be a DirectorBrief")
        if token is not None and not isinstance(token, FenceToken):
            raise GenerationError("bad_token", "token must be a FenceToken from RunFence.claim")
        if cancel is not None and not isinstance(cancel, CancelToken):
            raise GenerationError("bad_cancel", "cancel must be a CancelToken")
        if hears is not None and not callable(hears):
            raise GenerationError("bad_hears", "hears must be a callable rule")
        briefs = _briefs(briefs)
        pairs = _assign(meter, briefs, director, checked_controls(controls), self._decided.get(meter, {}))
        scene_voices = tuple(scene_voices)
        if not all(isinstance(voice, ResolvedVoice) for voice in scene_voices):
            raise GenerationError("bad_voice", "scene_voices must be ResolvedVoice values")
        modes = {} if modes is None else modes
        if (not isinstance(modes, Mapping)
                or not set(modes) <= {brief.actor for brief in briefs}
                or not all(isinstance(mode, ContributionMode) for mode in modes.values())):
            raise GenerationError("bad_mode", "modes must name only planned actors and fixed contribution modes")
        modes = dict(modes)
        turn_tracker = _NPC_TRACKER.get()
        tracker = turn_tracker[1] if turn_tracker is not None and turn_tracker[0] is meter else {}
        if (not isinstance(tracker, Mapping) or not set(tracker) <= {brief.actor for brief in briefs}
                or not all(isinstance(item, NpcTrackerRequest) for item in tracker.values())):
            raise GenerationError("bad_tracker_context", "Tracker context must name only ordinary actor requests.")
        voices = tuple(brief.voice for brief in briefs) + scene_voices
        cancel = cancel if cancel is not None else CancelToken()
        unwatch = cancel_when_stale(token, cancel)
        outcomes: list[CallOutcome] = []
        lines: list[GeneratedLine] = []
        suggestions: dict[InstanceRef, str] = {}  # 068: each planner's own screened suggestion, never stored

        def ended(status: TurnStatus) -> TurnOutcome:
            issued = {outcome.call_id for outcome in outcomes}
            rest = [CallOutcome(call.call_id, "not_issued") for call, _brief in pairs if call.call_id not in issued]
            if token is not None and token.stale:
                status = "stale"
            return TurnOutcome(status, () if status == "stale" else tuple(lines), tuple(outcomes + rest),
                               meter_token=meter.token)

        @contextmanager
        def combined_guard(base_guard):
            with ExitStack() as stack:
                if base_guard is not None:
                    stack.enter_context(base_guard())
                stack.enter_context(sampling[1]())
                yield

        try:
            for call, brief in pairs:
                if token is not None and token.stale:
                    return ended("stale")
                if cancel.cancelled:
                    return ended("cancelled")
                if call.stage is InferenceStage.PLANNING:
                    status = self._plan(meter, call, brief, cancel, voices, outcomes, suggestions, send_guard)  # type: ignore[arg-type]
                    if status == "cancelled":
                        return ended("cancelled")
                    if status == "error":
                        return ended("halted")
                    continue
                listener = brief.actor if isinstance(brief, NpcBrief) else None
                tracker_request = tracker.get(listener) if call.stage is InferenceStage.NPC_GENERATION else None
                spoken = tuple(HeardLine(line.speaker, line.text, line.actor) for line in lines
                               if hears is None or hears(listener, line.actor) is True)
                length_guard = partial(ordinary_send_guard, listener) if ordinary_send_guard is not None else None
                guard = _ordinary_guard(send_guard, length_guard)
                # No on_delta: nothing is shown before acceptance, and a consumer would block retries.
                try:
                    if isinstance(brief, NpcBrief):
                        messages = npc_messages(brief, spoken, mode=modes.get(brief.actor))
                        if brief.actor in suggestions:
                            messages = with_suggestion(messages, suggestions[brief.actor])
                        if response_guidance is not None:
                            messages = response_guidance(messages, brief)
                        if tracker_request is not None:
                            fitted = tracker_request.messages(messages, brief.standing.budget if brief.standing else None)
                            if fitted is None:
                                tracker_request = None
                            else:
                                messages = fitted
                    else:
                        messages, uses_schedule = fit_director_schedule(brief, spoken, response_guidance=response_guidance)
                        if uses_schedule and director_schedule_guard is not None:
                            guard = _ordinary_guard(director_schedule_guard, length_guard)
                    request = self._request(messages)
                    if tracker_request is not None:
                        guard = _ordinary_guard(tracker_request.write_guard, length_guard)
                    guard = _knowledge_send_guard(meter, brief, guard)
                    options = {"send_guard": guard} if guard is not None else {}
                    if picture_reader and any(line.pictures for line in brief.heard):
                        reader = picture_reader(listener)
                        request = reader.prepare(request, brief.heard, self._routes[0])
                        if any(message.images for message in request.messages):
                            options["post_images"] = reader
                    variants = None
                    if sampling is not None:
                        temperatures = sampling[0]
                        options["send_guard"] = lambda base_guard=guard: combined_guard(base_guard)
                        if temperatures:
                            variants = {route: replace(request, temperature=temperatures[route]) if route in temperatures
                                        else request for route in self._routes}
                            options["request_variants"] = variants
                    result = self._adapter.execute(meter, call, request, self._routes,
                                                   self._handle, approvals=self._approvals, cancel=cancel, **options)
                except Exception as error:  # keep earlier lines when a later call cannot complete
                    outcomes.append(CallOutcome(call.call_id, "failed", getattr(error, "reason", type(error).__name__)))
                    return ended("halted")
                if result.status != "accepted":
                    outcomes.append(CallOutcome(call.call_id, result.status, _reason(result)))
                    return ended("cancelled" if result.status == "cancelled" else "halted")
                rejected = screen_reply(brief, result.reply or "", spoken=spoken, voices=voices)
                if rejected is None and tracker_request is not None and tracker_request.exposes_private(result.reply or ""):
                    rejected = "unlearned_secret"
                if rejected is not None:
                    outcomes.append(CallOutcome(call.call_id, "rejected", rejected))
                    return ended("halted")
                outcomes.append(CallOutcome(call.call_id, "accepted"))
                if isinstance(brief, NpcBrief):
                    lines.append(GeneratedLine(call.call_id, brief.actor, brief.name, brief.voice.actor_revision,
                                               brief.voice.portrayal, result.reply.strip()))  # type: ignore[union-attr]
                    if tracker_request is None and observe_prompt is not None and result.accepted_route is not None:
                        try:
                            sent_request = request if variants is None else variants[result.accepted_route]
                            observe_prompt(call.call_id, brief, sent_request, result.accepted_route)
                        except Exception:
                            pass  # an optional observer never changes an accepted provider result
                else:
                    lines.append(GeneratedLine(call.call_id, None, NARRATOR, None, None,
                                               result.reply.strip()))  # type: ignore[union-attr]
            return ended("complete")
        finally:
            unwatch()
