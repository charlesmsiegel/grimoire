# Models and costs in the app (112)

First slice of [UI Inference, Prompts and Costs](roadmap/sprints/ui-inference-prompts-costs.md). The app's
**Models and costs** page sets up the model the table plays with, says which model calls a turn may make, and
shows what each chat's calls used. It is the `providers` page of 108's [app shell](APP_SHELL.md) (`#/providers`,
in the settings slot), and its ops are the shell's `providers` adapter (`providers.models`...), served beside 044's
[text API](TEXT_API.md) on the same loopback address and token ([MOBILE](MOBILE.md)). They are
`grimoire.app.inference.InferenceApi`'s, one per open library: `serve` gives it the settings file
(`grimoire.app.adapters.providers.configure`) before it listens, and runs it under the text API's lock.

The active model configuration and the saved provider list live on this device, outside the library. You can import several connections from a V1 archive, then select a connection and a model here. Switching takes effect on the next call. It keeps your optional-call budgets and NPC tactics and clears prices and fallback models tied to the previous route. A required credential must be available before the switch takes effect. Only **Send a test call** contacts a provider from this page. [Import saved providers](IMPORT_V1.md#import-saved-providers)

## Ops

Each is called as `providers.<op>`.

| Op | Arguments | Result |
|---|---|---|
| `models` | none | `settings` (the configuration, with `key_set`: whether the key variable is set where the app runs, never its value; `null` when none), `etag` (the file's revision, `null`: no file yet), `file` (`configured`: the app was served with a settings file; `exists`), `generation` (`available`, `problem` with `code` and `message`, `routes`: the route labels in the order attempts use them, `local`), `stages`, `limits`, `prices` (`set`: both prices are saved; `route`: the route they price), `test_call` (`available`, `reason` when not, `seconds`: its time limit), `unavailable`, `bounds` |
| `check_models` | `settings` (a draft) | `ok`, `problems` (each `field`, `message`), `routes`, `local`, `key_set`, `sent: false`. Nothing is saved or sent |
| `save_models` | `settings`, `expected` (the `etag` `models` gave; `null` when there was no file) | `models`' answer, after the file is written and the runner given what it configures |
| `activate_profile` | `id`, `model`, `expected` (the active settings revision) | Updated model settings, including the active `profile_id`. The `profiles` list in `models` gives each connection's label, endpoint, available models and authentication mode. |
| `usage` | `chat`, `limit` (turns listed, 1 to 1000, default 200), `skip` (the newest turns left out, default 0: how earlier turns are listed); the totals always cover every turn | `turns` (each `turn`, `number`, `set_aside`, `calls`), `skip`, `listed`, `of`, `total`, `by_stage`, `complete`, `problems` |
| `context` | `chat`, optional `actor` (full InstanceRef) | Present director-controlled NPCs; for the selected NPC, current brief, selected items/provenance, budget omissions/estimate, effective routes and editable tactics. No model call or write |
| `preview_context` | `chat`, `actor`, `draft` (1 to 20,000 characters), optional `mode` (`auto`, `speech` or `action`, as `play.post` takes; default `auto`) | 085: the NPC's likely context if the owner's player character posted `draft` now ([Draft preview](#draft-preview-085)): `draft` (`heard`, `kind`), `context` (the inspector's view), `recalls`, `shed_recalls`, `more_recalls`, `changes` (`added`, `removed`), `tokens` (`now`, `with_draft`), `estimated: true`, `sent: false`, `written: false`. Nothing is posted, kept, written or sent |
| `save_agenda` | `chat`, `actor`, `expected`, `aim`, `actions` (1–8 lines), or `remove: true` | Saves only this NPC’s simple tactics in the settings file; returns `models`. Refuses player/foreign actors and advanced policies |
| `diagnostics` | none | `available`, `traces`: this process's last runner calls and test calls, newest first |
| `test_call` | `expected` (the `etag` `models` gave) | How one test request to the saved model ended: see [The test call](#the-test-call) |

### Settings

The file is 044's model configuration ([MOBILE](MOBILE.md#answers-from-a-model)) with these further keys:

- `fallbacks`: other models **on the same endpoint**, at most one fewer than `attempts` (so up to 2). 013's
  adapter gives attempt *i* of a call the *i*-th route, so a fallback is tried only by a retry, and a model no
  attempt could reach would stop every call before it is sent: such a file is refused.
- `attempts`: attempts per planned call, 1 to 3 (004's `max_attempts_per_call`, default 1). Every attempt may
  be billed, and retries happen only before any text reached the table (013).

- `critique`: independent prose extraction calls per take, 0 or 1 (default 0, off). Existing file configuration is preserved by model and tactics saves; this page does not edit it.
- `decision`: optional decision calls per turn, 0–16 (default 0, off). A call is requested only for a speaking NPC with an authored agenda and no recorded decision for this scene turn.
- `preparation`: 0 or 1 (default 0, off). On, the Prep page may send one optional, billed `planning` call for each scene the director approves after its estimate (064, [PREP](PREP.md)); shown as the *Scene preparation* stage. It is never part of a turn.
- `authoring`: 0 or 1 (default 0, off). On, the Authoring page may send one optional, billed `planning` call for each world suggestion the owner approves after its estimate (087, [AUTHORING_PAGE](AUTHORING_PAGE.md)); shown as the *World suggestions* stage and traced as `world_authoring`. It is never part of a turn.
- `planning`: optional presentation planning calls per turn, 0–16 (default 0, off). 068: before a speaking NPC's own reply, one short call shows that NPC only its own brief and what it heard before the turn, and asks for a presentation note on its own voice; the screened note reaches only that NPC's reply prompt, labelled untrusted. It never chooses an action, is never stored, and is skipped for an NPC with a decided choice. Each take (a reroll included) plans again and is billed again ([ACTOR_INFERENCE](ACTOR_INFERENCE.md#runtime-adoption)).
- `agendas`: at most 64 actor-qualified, director-authored policies on this device. Each has `actor`, `goals` (`id`, `aim`, `priority`, `approaches` with `id`, `action`, `needs`, `tags`) and `limits` (`id`, `rule`, `forbids`, `when`). Conditions are `{"present": "<InstanceRef>"}` or `{"holds": "<proposition id>", "stances": [...]}`; existing 039 validation applies. The UI edits one simple goal with ordered actions and preserves unrelated policies. Policies with typed conditions/limits or custom priorities remain read-only in this simple editor, so no authored constraint is silently dropped.
- `price_prompt`, `price_reply` and `price_cached`: optional prices per million prompt tokens, reply tokens and
  cached prompt tokens ([Prices and costs](#prices-and-costs)).

`director` (0 or more; any count above 0 allows the one director reply a turn may make) is the optional
`director_generation` stage. `max_output_tokens` is 1 to 32,768.

The file carries no version number: every key beyond the endpoint and the model is optional with a default, and
a key the app does not know is refused. A file written before the price keys existed loads as it always did, and
saving a configuration with no prices writes no price key, so it is byte for byte the file it was.

**Saving** refuses a configuration over 64 KiB and paths inside V1 or the served V2 library, including aliases. It writes the whole file atomically, one writer at a time (an OS lock on `FILE.lock` beside it; a save that
waits more than 2 s for another is refused `busy`), only if it is still at `expected`: a file changed since it was read
(by another tab or by hand) is refused `changed`, and nothing is written. The revision is checked again just before the new file replaces the
old, so a hand edit made while it was written is refused too, not overwritten. A file edited or removed by hand while
the app runs is read again the next time `models` is asked, and played by from then on, so the page always shows
the file as it is. The runner then plays its **next** call
by the new runtime and policy; a call already running finishes as it began. A configuration whose key variable is
not set is saved, and generation stays off with `problem.code: key_missing`: the app reads its environment at
start, so set the variable and restart it.

**Key variables.** A configuration saved from the app may name only a key variable that looks like a provider
key: capitals, digits and `_`, ending `_API_KEY` (`OPENROUTER_API_KEY`). Otherwise whoever holds the serve's
token could have the app send any of its environment, a cloud credential say, to an endpoint of their choice. A
file the owner wrote by hand keeps whatever name it gives, and saving it again from the app with that name is
allowed for the endpoint it was written for, never with another `base_url`. A refused name is never echoed back,
in case it was a key pasted by mistake. A name that says whose key it is (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
`OPENROUTER_API_KEY` and the others in `OWNED_KEYS`) is sent from the app only to that provider's own hosts, a
subdomain of one, or an endpoint on this machine (a local proxy), so the token cannot point a well-known key at a
server of the holder's choosing; a hand-written file keeps such a name for the endpoint it names, as above. Any
other `_API_KEY` name can still be pointed at another https endpoint by whoever holds the token, and `check_models`
says whether such a variable is set: the token is the owner's, as for every other op, so name a key variable the
table owns when the token may be shared.

**Starting.** Open a library and choose **System → Models and costs**. The Windows shortcut and plain `serve`
read the library's settings on this device. Checking settings is local. Saving creates the file on first use.
For the standard `~/.grimoire-v2` library the file is `GrimoireV2-model.json` in the platform's settings folder.

| Platform | Settings folder |
| --- | --- |
| Windows | `%LOCALAPPDATA%`, falling back to `~/AppData/Local` |
| macOS | `~/Library/Application Support/GrimoireV2` |
| Linux and other platforms | `$XDG_CONFIG_HOME/grimoire-v2`, falling back to `~/.config/grimoire-v2` |

Other library folders, including a custom `GRIMOIRE_V2_HOME`, use a filename with a digest of the resolved
library path. This keeps actor agendas and optional call permissions specific to each location. Moving a
library selects a fresh settings file. Replacing a library in the same folder reuses its device settings.
To select an existing file explicitly, use `serve --model FILE`. Relative filenames resolve from the working
directory. This override also works with older versions.

A missing or unusable file leaves the library open with generation off. The page reports the reason,
including an invalid configuration or a missing key variable. Embedded apps that supply no settings
destination retain their own runtime and expose read-only settings. If the account has no discoverable
settings folder, `--model FILE` supplies a writable destination.

### Imported scene sampling

**Imported scene sampling presets** opens the reviewed catalogs by archive and scope. Each preset shows its stored controls and gives the owner an exact original download. The owner can review changes to its name, notes and temperature, and select it for a campaign or the library default. An explicit V2 campaign choice takes priority in that campaign. Otherwise the imported V1 campaign preference applies, including an explicit clear. Campaigns without a recorded preference can inherit the library default. Presets and owner changes travel with the paired library. Filenames with Unicode format characters display those characters as code points in source-derived labels. Each download supplies the approved bytes for the displayed library or campaign preset and suggests the original basename. The browser controls the final saved name. Source review checks whether V1 could run each attempt. A fallback that V1 could not run uses the destination fallback settings. Each device approves the exact portable proof it uses.

Approve the temperature range for each configured model on the device that runs it. To restore a V1 route's temperature, import its provider connections through device setup, configure the destination primary and fallback models, then review the V1 model mapping for the campaign. Approval binds each source attempt to its primary or fallback position, protocol, destination and configured model on this device. A receiving device can configure its own connection and review it using the synced source-model proof with V1 disconnected. Review the mapping again if the local model registry or the configured primary and fallback order changes. Opening the panel and approving any of these changes requires zero provider calls.

An explicit V2 choice keeps its reviewed preset edition when a newer V1 edition is imported. The earlier edition can still use its own reviewed source-model proof. A newly selected edition needs its own matching proof or a native temperature edit.

Ordinary actor replies and Director narration use the current reviewed temperature when the actual attempt supports it. A native temperature clear uses the configured default. Frozen requests keep their captured inputs. Openers, adaptations, offscreen actions and optional inference stages keep their existing policies. The panel shows when a V1 selection is cleared, contains no temperature, or needs model evidence. Additional controls and source overlays that require further review retain their original data.

### Stages

One entry per 004 stage: `stage`, `kind` (`baseline` or `optional`), `enabled`, `cap`, `available` and a `note`.
`npc_generation` is the baseline: one call per speaking NPC, never switched off. `director_generation` is the one
optional narrator stage. `decision` is independently opt-in and capped; its recorded choice is replayed on rerolls and after restart. `planning` is independently opt-in and capped per take; a failed, refused or screened-out suggestion leaves the reply as it would be with the stage off. `critique` is separately opt-in, bounded independent prose extraction; its findings do not commit canon. Every remaining optional stage is listed `available: false`, with the reason, because
the app wires no service that would make the call: a switch that changes nothing is never offered.

### Usage

`usage` reads the chat through 035's `SceneRunner.open`, and lists every planned call of every take and
labelling of its turns, the turns a fork choice set aside included (they were billed, though nobody heard them):

- `take` or `label`, its `state`, `phase`, `stage`, `kind`, `actor` (the instance id; `null` for the scene-level
  director reply) and `name` (the cast's display name), `status` and `reason`;
- `attempts`: each `attempt`, `outcome`, `measurement` (`provider_reported`, `estimated` or `synthetic`, as 013
  chose it), `route`, and `tokens`, each count `null` when the provider did not report it;
- a take's `declined` optional requests, as 035 recorded them.

`total` and each of `by_stage` are 004's sums: `sums`, `unreported` (attempts that left each count unreported) and
`lower_bound` (a sum is a lower bound while any of its counts is unreported, or a call was issued with no attempt
booked: a screen never shows it bare),
`measurements`, `unmetered_calls` (planned calls with no attempt booked, as 004 counts them) and `not_issued_calls`
(those of them never sent, so they used nothing; what the rest used is unknown, never free). `listed` and `of` say
how many turns are listed, of how many, after the `skip` newest.

Every attempt, `total` and each of `by_stage` also carry a cost at the prices set now (`cost`, `cost_state`,
`cost_lower_bound`, `unpriced_attempts`), and the answer's `prices` says whether both prices are set and for
which route: see [Prices and costs](#prices-and-costs).

**What is never shown.** A usage answer holds no prompt, reply, post or line text, and no brief: only what 013
booked. It names the NPC each call was for, which the owner, who directs the table, already sees in the cast.

### Diagnostics

`InferenceApi` gives the runner 048's tracer when it has none, and keeps the last 64 traces in memory: never
written, and gone when the app stops. Each is the runner call's `operation`, `status` and `seconds`, its span
`breakdown`, and its model calls per role, from 048's `call_costs`: `stage`, `actor` (`npc-1`, `npc-2`... in
plan order, never an id or a name), attempts, retries, failures, lost calls, `latency` (`measured` only over a
real provider on the real clock; `synthetic`, `partial` or `unreported` otherwise), `provider_seconds` and
`first_byte_seconds`, usage and its cost at the prices set now. A trace names no chat, so diagnostics are per
device, not per chat. A test call is traced here as the operation `test_call`.

### Prices and costs

**No prices ship (013).** A person may save three with the model, through `check_models` and `save_models` like
every other setting: `price_prompt`, `price_reply` and `price_cached`, each the price of a million tokens of that
kind on the configured `model`. No currency is recorded: the number is in whatever the provider bills in.

- A price is **decimal text** (`"3"`, `"0.25"`): up to six digits before the point and up to six after it, so 0
  to 999999.999999, and nothing else. A JSON number, a sign, an exponent, a space, `NaN` or an empty string is
  refused, naming the key, so no price ever passes through a float. An empty field in a draft leaves the key out.
- A cost exists only when **both** `price_prompt` and `price_reply` are set (`prices.set`). `price_cached` is
  optional: without it a cached prompt token is charged at the prompt price.
- The prices are the configured model's alone. An attempt booked under another route (a fallback model, or the
  model configured before) has no price: it is left out of the cost and counted in `unpriced_attempts`.

A cost is worked out when it is asked for, by 048's cost model (`grimoire.tracing.usage_cost`), from the token
counts 013 booked and the prices **as they are now**. No usage record stores a cost, so changing a price re-prices
every past call on that model, and removing one makes every cost unknown again. It is an **estimate, never a
bill**: `Decimal` arithmetic on whole token counts (tokens times price, divided by a million; uncached prompt
tokens at the prompt price, cached ones at the cached price, reasoning inside the reply), given as decimal text to
six places and never fewer than two. No record holds a cost a provider itself reported; were one to, it would be
shown instead of the estimate.

| `cost_state` | `cost` | Meaning |
|---|---|---|
| `unpriced` | `null` | Unknown, never zero: no prices are set, or every sent attempt went to a route with no price (`unpriced_attempts` above 0) |
| `priced` | text | Every count is the provider's own and nothing is missing |
| `estimated` | text | Some count was not the provider's own (a scripted or test transport, or an estimate) |
| `partial` | text | A lower bound |

`cost_lower_bound` is true whenever the number is a floor, whatever the state: a needed count went unreported (an
unknown cache share is charged at the cheaper rate), a call was issued with no attempt booked, or some attempts
had no price. A floor is rounded down, so it stays one; any other cost is rounded to the nearest millionth.

### The test call

`test_call` sends **one** small request to the saved model, and only when it is called: no other op, and nothing
the page does by itself, sends one. It goes the way a turn's reply goes, through the same 013 adapter the runner
plays with (so the same endpoint, key variable, authorization, redaction and booking), over the same routes in the
same order under the configuration's `attempts`: a retry is made, and a fallback model tried, exactly when a
turn's call would. It carries a fixed one-line prompt and asks for at most 32 reply tokens.

- It is planned on a turn of its own that belongs to **no chat**. Nothing in the library is read or written: no
  chat, no turn file, no story state. Its attempts are booked on that turn's meter and handed to 048's tracer, so
  it is among `diagnostics`' traces with its tokens, timing and cost. It is in no chat's `usage`, because it was
  no chat's call, and like every trace it is kept in memory only.
- `expected` must be the `etag` `models` gave (refused `changed` otherwise, nothing sent): what is tested is the
  saved configuration the screen showed, never a draft.
- Refused `no_model`, nothing sent, when no model answers (none configured, the key variable not set, or a model
  the app was started with and does not configure).
- Refused `key_destination`, nothing sent, when the key variable is one of `OWNED_KEYS` and the endpoint is
  neither that provider's own host nor this machine. A draft like that cannot be saved from the app at all; a
  file written by hand keeps its endpoint for turns, and a test call is still not sent there.
- The whole call, every attempt included, is cancelled after 30 seconds and answered as `status: "timeout"`.
  On Windows the cancel may not wake a read that is already waiting on the model (the transport's shutdown does
  not always interrupt a blocked `recv` there), so the answer can come later than the limit: when the read's own
  timeout or the server ends it. It is still answered as a timeout.
- Like every op it runs under the text API's lock, so no turn plays while it is under way.

The answer: `ok` (the model answered: `accepted`, or `incomplete` only because the test's own small reply bound
cut it short), `status` (`accepted`, `incomplete`, `failed`, `cancelled`, `refused`, `timeout`), `reason` (013's
error kind, the finish reason or the refusal), `http_status`, `code` and `detail` (the provider's own error, with
the key redacted by the adapter), `sent`, `local`, `model` (the model the provider says answered), `route`,
`seconds` and `limit_seconds`, `attempts` (each `attempt`, `outcome`, `route`, `measurement`, `reason`, `tokens`),
`tokens` (`sums`, `unreported`), `recorded` (a trace was kept) and the cost keys above. The reply's text is never
returned or kept, and the key is never shown, logged or returned.

## The page

`grimoire/app/static/pages/providers/` is the page: `page.json`, `page.css` and `page.js`, which exports the
shell's `mount(root, ctx)` and calls `providers.<op>` and the text API's `chats` through `ctx.api`. From the top:

- A **status card**: "Generating with *model*" or "No model is set up" with the app's reason, whether the endpoint
  is on this computer (no provider bills it) or hosted (every attempt may be billed, with the key's variable
  named), and the routes calls go to. **Send a test call** is offered while one can be sent, with a line under it
  saying it sends one small request to the saved model and that a hosted model may bill it. While the request is
  under way the button is off and reads "Calling…"; then one line gives the model that answered, the time and
  the tokens (and the estimate, when prices are set), or the failure with the provider's own reason. When a
  model answers but may not be tested from here, the card says why and offers no button.
- **Model**: the settings form with **Check** and **Save**. The presets (**OpenRouter**, **Local (Ollama)**,
  **Custom**) fill the provider name, the endpoint address and the key variable in the form and nothing else:
  the model is the person's to name, and a preset saves nothing until **Save**. The form holds no field for a
  key, only for the name of its environment variable. Three price fields (per million prompt, reply and cached
  prompt tokens) are sent as the text typed, and left out when empty.
- **Calls a turn may make**: each stage with its state and its reason.
- **Usage by chat**: the 100 most recent chats (**Show more chats** for up to 1,000;
  `#/providers?chat=<ChatRef>` opens one chat's usage directly), a tile for each total (a lower bound is always
  said to be one) and the chat's turns, 200 at a time, newest first, with **Earlier turns** and **Later turns**.
  Opening a turn lists its calls and attempts. The **Cost** tile reads "Set prices to see it" until both prices
  are saved; then the estimate, labelled "Estimate from your prices"; a lower bound reads "at least" with why;
  and "Unknown" when none of the chat's calls went to the priced model. With prices set, a line under the tiles
  says the costs are estimates at the prices set now, past calls included, and that the provider's bill is what
  counts.
- **Current context**: choose a chat and an NPC, then inspect its current brief, authorized source provenance and budget omissions. **Refresh context** rebuilds from saved state; it neither generates nor retains a prompt. Failed requests and changed selections clear the previous context. Under it, **Preview a draft** takes a draft and **Preview with draft** shows that NPC's likely context if the draft were posted now ([Draft preview](#draft-preview-085)); choosing another NPC or chat clears the preview but keeps the draft, so one draft can be compared across NPCs. The **NPC tactics** form sets one goal and ordered candidate actions for the selected actor on this device.
- **Recent calls on this device** and, folded away, **Not available yet**.

Every library and provider text is set as text, never markup. `backend/tests/test_app_inference_page.py` runs the
page in Node over a stand-in DOM and fake ops (skipped where Node is not installed);
`backend/tests/test_app_inference_shell.py` serves it through the shell, from `serve --model FILE` as a process too.

## Not available yet

Each is listed on the page with its reason (`unavailable` in `models`; the page leaves out `presets`, since it
fills its form from its own):

- **A separate director model.** 027's runtime calls one list of models for every call.
- **Other endpoints.** The app configures one endpoint; fallbacks are other models on it.
- **Prices for fallback models.** The prices are the configured model's; a fallback's attempts are left out of
  the cost, which is then a lower bound.
- **A kept record of test calls.** A test call is traced in memory like every runner call; no file keeps it.
- **Session budgets.** 004 caps calls per turn only.
- **A prompt history screen.** The inspector rebuilds current context and the [draft preview](#draft-preview-085) estimates future context. The running app API can separately [capture the exact messages from an NPC call](#historical-npc-prompts-093).
- **Provider presets** kept by the app. The page's own presets only fill its form.


## Historical NPC prompts (093)

The running app API lets the library owner inspect a completed NPC call's exact logical request messages while
the app session is open. Capture starts disabled for every chat. All four operations take the qualified chat
reference as `chat` and the explicit audience `"director"`.

1. `prompt_history.admit` verifies the native chat and reserves a place in this session.
2. `prompt_history.configure` with `enabled: true` starts capture for future calls in that chat.
3. `prompt_history.list` returns captured references newest first. Pass an entry's `turn`, `take`, `actor`
   and `call` back to `prompt_history.read` for its snapshot.
4. `prompt_history.configure` with `enabled: false` clears that chat's entries and discards any capture in flight.

The snapshot includes the message roles and text supplied to the provider adapter, the accepted provider ID and
model, portrayal and voice references, and that NPC's packing decisions. Selected rows show the packer's text
and provenance before rendering. Omitted rows show eligible provenance and the reason for shedding, with the
text excluded. A detail shed from a memory lane can still appear in the message history when the NPC heard it
in play. Each capture follows the NPC's own evidence and hearing boundaries.

The app holds up to 12 admitted chats and 24 snapshots of up to 128 KiB each. Admitting another chat can evict
the oldest disabled admission. New snapshots evict the oldest snapshot when full. Oversized snapshots are
skipped. Local revisions that preserve a captured take, such as keeping it after a reroll, preserve its
snapshot. Failed calls, held turns and peer replacements can leave a reference unavailable. The archive
ends with the session and does not enter native records, diagnostics, transfers or sync. Inspection does not
call a model or recreate a missing prompt.

## Draft preview (085)

First slice of [Live Context Preview](roadmap/sprints/live-context-preview.md): a player sees which of an NPC's
memories and which lore an unsent draft is likely to bring into that NPC's context, without paying for a turn.
`providers.preview_context` is `grimoire.play.preview.preview_context` behind the inspector's own checks. It runs
when the person presses **Preview with draft**, never per keystroke, and calls no provider and no embedding: it is
two or three runs of the deterministic packer generation itself uses ([CONTEXT](CONTEXT.md)).

- **The draft is read as a post.** Through the reading `SceneRunner.post` saves from, in its order: play not
  paused, the persona present and on stage, 035's `read_post` (008 routes it, 003 checks that the player
  controls the chat's persona, 032 says who would hear it), the last turn closed. What `post` would refuse (an
  open turn, an unknown addressee, a paused table, a persona off the stage) is refused with `post`'s own reason
  and words, and nothing is packed; a table request such as "Grimoire, pause", which `post` would run, is
  `table_request`; the open turn's own post retried is that saved turn, as `post` would return it. The preview
  acts as the owner's handle, as the app's `post` does.
- **The same assembly twice.** The NPC's context is packed from the saved turns (exactly the inspector's answer),
  then again with the draft as a new, unsaved turn after them, so the draft is in what the NPC heard and triggers
  lore just as a posted line does. With nothing changed in between, posting the draft gives the context the
  preview showed (`test_context_preview.py` proves it).
- **Privacy.** The answer is the inspector's safe view of the selected NPC's own pack. An NPC that would not hear
  the draft (a whisper to someone else, a note it cannot see) gets no second pack: `draft.heard` is `false`, its
  saved context is returned unchanged, and who would hear the draft is not said. Like the inspector it is the
  owner's tool on this device; a player who does not own the library is not offered it.
- **`changes`.** The packed lines that appear (`added`) and disappear (`removed`, with the budget's reason) with
  the draft.
- **`recalls`.** What the draft likely brings to mind, packed items first, then those the budget shed (`included:
  false`, with `reason` `lane_cap` or `over_budget`): a lore entry the draft triggers (`why: triggered`: exact, it
  was not a candidate without the draft), and a memory whose own words the draft shares (`why: shared_words`, with
  `words`). Memory is ranked by recency and by who is present, never by the draft, so shared words are an estimate
  that the NPC will hold both in view, not a ranking. Words of fewer than three letters and common English words
  are ignored; other languages match on every word of three letters or more. A shed recall is the preview's
  warning: the draft points at context the NPC will not get. Its line comes from one more pack of the same
  candidates without a budget limit, so it is still only the NPC's own authorized context. Shed recalls are
  listed first and `shed_recalls` counts them all; at most 50 recalls are listed, and `more_recalls` counts the
  rest.
- **An estimate.** The turn's prompt is rebuilt from saved state when it is generated: another post, a kept line,
  new knowledge, edited settings or sources change it, and token counts are the pack's estimate, not provider
  usage. The page says so above every preview. Previewing a draft records no submitted prompt. The director
  can separately opt in to [capture a completed NPC request](#historical-npc-prompts-093).

Not in this slice: deltas between two phrasings of a draft side by side (milestone 2), cheap incremental previews
as one types (milestone 3), the director's lore and player-character packs, and a combined turn's several drafts.
Sprint 116 also offers the preview beside the chat page's own composer (**Preview context**, in that panel's
director view; see [LISTEN](LISTEN.md#preview-context-085)).

## Runner integration and boundaries

`TextApi` constructs a `DecisionLibrary` on its trusted `app:decisions` handle and passes it to
`SceneRunner`. The additive `agendas=()` constructor input and `SceneRunner.set_agendas()` accept trusted
039 policies. `TextApi.startup_agendas` retains the validated immutable constructor policies from
`--campaign-config`; production `providers.configure` composes those with disjoint model-file policies.
Startup policies are read-only in the inspector: edit the campaign startup file and restart to change them.
Overlapping model settings are refused before saving. Missing, malformed or overlapping model files disable
narration and remove model-owned policies while preserving startup policies and stages. Missing credentials
disable generation but retain the composed policies. The campaign hub continues to show startup policy;
model-owned tactics are inspected here. Its separate labeling runtime, route, authority and call cap remain
independent of every narration-provider save. No campaign page is changed.
`SceneRunner.inspect_context(chat, actor)` shares generation's actor assembly, returning an explicit safe
view rather than serializing the snapshot or hidden/held secret markers. Source-wide diagnostics are omitted.
It refuses damaged knowledge and player/foreign actors, and works without a provider.

For generation, the runner plans a select phase only for undecided actors with agendas, sends bounded
`GenerationRuntime.decide` calls on the same meter as narration, records choices in the existing decision
ledger, and briefs each NPC with its own choice. Disabling the cap uses the deterministic policy on the next
new turn; a reroll retains its recorded choice. Removing or changing that choice's agenda refuses replay,
so finish/pass the pending turn or restore its policy. Invalid picks fall back to the deterministic choice;
no choice writes world facts or beliefs. When continuity extraction is enabled, it reviews the exact selected
or replayed choices used in narration while retaining the authoritative facts and freshness fingerprint captured
before any provider call. Decisions, narration and extraction all remain in usage and diagnostics. Paid attempts remain in usage after a recoverable ledger failure when the store and authority remain writable.
A stale/paused/passed/replaced take cannot record a new decision. The store's existing exclusive process
lease and shared authority/store lock protect the current-turn check and append.

A process crash or unusable storage/authority can leave a running take with planned calls and unknown usage; this does not promise exactly-once
billing. Persistent prompt retention, general goal editing, probability policies and scene-wide policy comparisons
remain later work. These device-local settings are not synchronized campaign canon.

Executable proofs include `test_app_inference_context.py`, `test_app_inference_decisions.py`,
`test_play_decisions.py`, `test_app_inference_campaign.py`, `test_app_inference_campaign_browser.py`
and `test_app_inference_browser.py` (actual CLI, AppServer and Chromium,
with synthetic fixtures and a loopback model). Browser coverage includes keyboard submission, narrow
viewport, restart and failed-request recovery; it is not a physical-phone or screen-reader certification.
