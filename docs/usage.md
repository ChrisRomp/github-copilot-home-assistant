# Using GitHub Copilot

For installation, sign-in, a test conversation, and voice assistant setup, see
the [setup guide](setup.md).

## Settings

Choose your models, optional device control, administrator tools, Spook tools,
MCP servers, tool sets from other integrations, shared memory, and **Additional
instructions** under **Settings > Devices & services > GitHub Copilot >
Configure**. These options are also available during initial setup.

You can ask Copilot about shared memory, Assist device control, or administrator
tools even when they are disabled. It can explain which settings are enabled
and where to enable a disabled feature, or why enabled administrator tools are
unavailable to the current caller or HA version. Copilot does not turn these
settings on for you.

Device control is disabled by default and is limited to entities exposed to
Home Assistant Assist. Additional instructions are literal text;
Home Assistant templates are not expanded.

**Allow Home Assistant administrator tools**
is a separate opt-in for conversations and data tasks. It allows access to logs,
history, configuration, and administrative actions such as reloading integrations.
This access is not limited to Assist-exposed entities, even if device control is
disabled.

Administrator tools require an authenticated Home Assistant administrator.
Other users can still chat and use enabled Assist tools, but administrator tools
are unavailable to them. Automations and voice requests may not identify an
administrator, so these tools may be unavailable there too.

Versions below 2026.12 are not supported. HA 2026.11 still has the
administrator API, so the option may keep working there. If HA is downgraded
below 2026.11 after enabling it, the agent continues without administrator tools
and reports the restriction; disable the option or upgrade HA to remove the
warning.

## Usage and quota

Open **Settings > Devices & services > GitHub Copilot** and select the entry's
entities. All six diagnostic sensors are enabled by default. Add the ones you
want to a dashboard or use a **Numeric state** trigger on **Account allowance
remaining** below `10` for a low-allowance alert. Do not convert an unknown or
unavailable state to zero.

### This Home Assistant entry

**Input tokens**, **Output tokens** and **Reported AI credits** are running
counters, not monthly balances. They start unknown, restore after a restart and
count only usage reported while enabled. Use the change in a counter to track a
day or month. They include conversation and AI Task calls, including sub-agents,
when the SDK sends usage. Decisions can report tokens but not credit amounts.
Image generation and failed or interrupted calls may not report usage.

The credit counter is a **reported subtotal**, not an invoice. An explicit zero
counts. If an amount is missing, the counter stays unknown or keeps the previous
subtotal. Its `last_call_status` attribute describes the latest usage report:
`reported`, `partial` (only the reported portion was added) or `unavailable`.
A credit is not necessarily an extra charge against your payment method.

### Whole account

**Account usage**, **Account allowance remaining** (%) and **Account quota
reset** are snapshots for this entry's GitHub account, including use outside
Home Assistant. Business and Enterprise credits may be pooled. Do not add the
account readings from entries using the same account.

- Account usage can be in AI credits, legacy requests or tokens. It has no unit
  until Copilot identifies one for this quota and a fresh snapshot arrives.
  This can require a conversation after startup or renewal. It has no long-term
  statistics because its unit can change. Check the unit before using a numeric
  threshold on this sensor.
- Unlimited plans show usage if reported, `unlimited: true` on usage and
  remaining, and **unknown** remaining. Plans without an included allowance
  also have no meaningful percentage. Zero percent on a limited plan means the
  included allowance is exhausted, not necessarily that further use is blocked.
- The reset sensor uses the reported time, or midnight UTC for a date-only
  reset. Partial data can leave individual readings unknown. The integration
  polls at startup and every 15 minutes if any account sensor is enabled.
  A missing quota or failed read makes these sensors unavailable without
  blocking chat. GitHub's billing page is authoritative; in particular, the
  SDK's usage count on credit-based plans has not been independently verified.

## Voice satellite history

**Assist satellites allowed to read history** grants selected satellite endpoints
read-only access to retained Recorder state for entities that are currently
exposed to Assist. It works independently of **Allow control of Assist-exposed
devices** and does not grant device control, administrator APIs, or access to
unexposed entities. Requests without an authenticated Home Assistant user can
receive this access only when they come through an allowed, registered Assist
satellite. Other requests are unchanged.

Selecting a satellite trusts the endpoint, not the speaker. Anyone or any
integration able to send a request through that endpoint may ask about the
eligible entities' history. This also applies to software satellites that can be
used remotely or by automations. Use **Allow history from all Assist satellites**
only if every current and future satellite endpoint should receive the same
access; otherwise leave it off and select only the endpoints you trust. Both
options are off by default.

The history tool can look up current Assist-exposed entities and read a bounded
time range or the latest retained value at or before a specified time. It
reports recorded values, timestamps, requested and covered intervals, and
whether a range is complete. Each call accepts up to four entities and a range
of at most 31 days; per-turn query, row, and output limits can make results
incomplete, including a point lookup when the bounded search cannot establish
the latest state. Point lookups report the actual time of the value they find,
or that no value is retained. An unchanged range includes its latest retained
observation at or before the range start when one is found. Recorder's current
inclusion setting is reported separately and does not prove older retained rows are
absent. Exposure is checked again when history is read, so removing an entity
from Assist exposure prevents new reads. Disabling satellite access or removing
an endpoint also prevents new reads; it does not erase results already delivered
in earlier conversation history.

## Shared memory

**Enable shared memory** is off by default. Turn it on to let Copilot remember
lasting household preferences across conversations, such as how you like your
reading lights. It may remember clearly stated facts automatically; you do not
have to say "remember this."

Everyone using the same GitHub Copilot integration entry shares its memories
and can change or forget them. Separate entries keep separate memories. Copilot
does not identify individual voices or keep private memories for each person.

Memory works without enabling device control or administrator tools. Remembering
a preference does not create an automation or give Copilot permission to act.
AI Tasks do not use shared memory.

| Say | What to expect |
| --- | --- |
| "We prefer warm lighting for reading." | Remember the preference. |
| "Set the lights to warm tonight." | Treat it as a request for tonight, not something to remember. |
| "What do you remember?" | Show the saved memories. |
| "Actually, use brighter reading lights from now on." | Replace the old preference. |
| "Forget our reading-light preference." | Forget that preference. |
| "Forget everything you have remembered." | Clear all saved memories. |

Copilot can remember up to **50 facts**, each up to **300 characters**. When
memory is full, it can update a preference you have changed or ask what to
forget. It should not discard unrelated facts to make room, and memories do not
expire with age. Changes made in another chat are available on your next turn.
Copilot can make mistakes, so ask what it remembers and correct anything wrong.

Memories are stored locally in Home Assistant, not in GitHub's native memory
service. Do not store secrets or information intended for only one household member.
Memories survive restarts and integration reloads. Turning memory off stops its
use but keeps your saved facts; turning it back on restores them. Removing the
integration entry deletes its saved memories.

Forgetting a fact does **not** erase it from earlier chats, requests already sent
to GitHub, Home Assistant debug traces, or backups. See
[conversation data and privacy](#conversation-data-and-privacy).
If Copilot reports that memory is unavailable, see
[shared memory errors](#shared-memory-errors).

## Spook tools

[Spook](https://spook.boo) adds tools for inspecting and managing Home
Assistant. Since Spook 6, they are an API of their own, so an assistant must
select it. Copilot offers it as **Allow Spook tools**, which is off by default
and shown only when Spook is installed. If Spook shows the repair "GitHub
Copilot has assistants without Spook's tools", turn this option on, or ignore
the repair. See Spook's page on
[AI agents](https://spook.boo/ai-agents) for what its tools do and how to
choose them.

Spook allows its tools only for administrators, and the same rules apply here:

- **Home Assistant administrators:** conversations and AI Tasks that they start.
- **Other signed-in users:** never. Spook refuses them, and
  **Allow other signed-in users to use MCP tools** does not change that.
- **Voice satellites without a signed-in user:** only the satellites selected in
  **Assist satellites allowed to use MCP and Spook tools**, and only Spook's
  read-only tools that are not about people. Selecting a satellite trusts the
  endpoint, not the speaker.
- **AI Tasks without a signed-in user:** never.

When enabled, Spook also marks this as a control-capable Assist agent so Home
Assistant's local-intent filtering can route matching requests to Copilot. This
does not grant additional tools; the caller and tool limits above still apply.

Spook's own settings still apply, such as look-only mode or tools you switched
off. The integration checks the caller and the option again before each call.
If Spook is temporarily unavailable, chat and device control keep working.
When Spook returns, Copilot can use its tools again without losing the messages
you exchanged during the outage. Turning the option off stops new Spook calls.

Spook has hundreds of tools, so Copilot searches for the ones it needs
instead of loading them all. If some tools cannot be offered
because they are unsupported or over the limits, Copilot is told how many were
skipped. Results larger than 16 KB are cut short and marked as incomplete.
Administrators also give Copilot the guidance Spook writes for its tools,
including the instructions you set in Spook's AI agent settings. It is cut at
8 KB and marked incomplete if it is longer. Satellites do not get it, because it
covers tools they cannot use.

Spook's guidance reaches Copilot as tool data, so it is treated as untrusted
and may not override this integration's rules. Do not rely on it for
restrictions. Use Spook's own settings to switch tools off, and put rules Copilot
must follow in **Additional instructions** for chat, or in the AI Task's own
instructions.

A failed Spook action may already have taken effect, so Copilot is told to check
before it repeats one. If a Spook call raises an error, its details are not
passed on or logged, only the kind of error. If a tool returns its own error
result, Copilot sees that result, because Spook writes it for the model.

Spook's `camera_look` tool asks a vision model to describe a camera. If an AI
Task in this integration calls it and Spook uses this same entry as the vision
provider, the nested request fails because the entry is already busy. Pick a
different AI Task entry as Spook's vision provider.

## Tools from other integrations

Other integrations can offer their own tools to AI agents. In Home Assistant
2027.1, for example, MQTT and KNX do. Copilot lists whatever your integrations
offer, so a new one needs no update here. Everything is off until you choose:

- **Tool sets from other integrations** allows only the sets you select. Tools
  that the integration later adds to a selected set are included.
- **Allow all tool sets from other integrations** allows every set, including
  ones from integrations you install later. Turn it on only if you trust every
  integration you install.

Choosing a set allows all of its tools, including any that make changes. They
are not limited to Assist-exposed entities. MCP servers and Spook keep their own
settings and are never part of these two.

Each integration decides whether its set is for administrators only:

- **Sets marked "administrators only":** conversations and AI Tasks started by a
  signed-in Home Assistant administrator.
- **Other sets:** everyone who can use the agent, including other signed-in
  users, voice satellites, and AI Tasks without a signed-in user.

The caller and your selection are checked again before each call. If a set is
unavailable, or some tools are unsupported or too large, chat keeps working and
Copilot is told how many are missing. Results larger than 16 KB are cut short and
marked as incomplete. A failed action may already have taken effect, so Copilot
is told to check before it repeats one.

When the tools are too many to load at once, Copilot searches for the ones it
needs. The same applies to Home Assistant's administrator tools. Assist's own
device tools always load.

## Remote MCP tools

Home Assistant's
[Model Context Protocol](https://www.home-assistant.io/integrations/mcp/)
integration connects Home Assistant to remote MCP servers, such as a notes,
calendar, or search service. To let Copilot use a server's tools:

1. Set up the server with the Model Context Protocol integration.
2. Go to **Settings > Devices & services > GitHub Copilot > Configure**.
3. Select the server in **MCP servers available to Copilot**.
4. Optional: select the server in **MCP servers allowed to use write tools**.
   A server must also be selected in step 3; otherwise its write permission is
   not saved.
5. Optional: turn on **Allow other signed-in users to use MCP tools**, or select
   voice satellites in **Assist satellites allowed to use MCP and Spook tools**.

Copilot does not get MCP tools automatically, and it does not use HA's other
LLM API settings for them. MCP tools are **not limited to Assist-exposed
entities**. A server can reach anything that it is set up to reach, so read the
server's own setup and security documentation, for example
[ha-mcp](https://github.com/homeassistant-ai/ha-mcp), before you select it.

**Editing automations, scripts, and helpers:** Copilot can draft YAML without
an editing tool. A YAML reply does not save anything in Home Assistant.
For requests like "Change my porch-light automation to run at sunset" or
"Create a template helper that sums these two sensors," choose a server that
provides that specific editing tool. The server's credentials must permit the change,
you must grant it write access in Copilot, and the caller must be allowed to
use it. MCP connects those tools; it does not supply an editor of its own.

Who can use the selected servers:

- **Home Assistant administrators:** always, in conversations and in AI Tasks
  that they start.
- **Other signed-in users:** only when **Allow other signed-in users to use MCP
  tools** is on.
- **Voice satellites without a signed-in user:** only the satellites selected in
  **Assist satellites allowed to use MCP and Spook tools**. Selecting a
  satellite trusts the endpoint, not the speaker. Anyone or any integration
  that can use that satellite can use the tools, including any write tools you
  allow.
- **AI Tasks without a signed-in user**, for example from an automation: never.

The integration checks the caller again before each tool call.

By default, Copilot gets only the tools that the server marks as read-only. Write
tools can change data on the remote service. The read-only label comes from the
server and is not a guarantee, so select only servers that you trust.

The integration checks the settings again before each tool call. If you remove a
server, its write permission, or the caller's access, or the MCP integration
unloads, new calls fail. If a selected server is unavailable or some of its
tools are skipped, Copilot gets a short notice and tells you when it matters for
your request.
If you remove a server from the Model Context Protocol integration and add it
again, select it again in the GitHub Copilot settings. Its earlier permissions
do not apply to the new entry.

If a write fails, its result cannot be read, or a conversation times out after
sending it, the remote service may already have applied the change. Check the
automation, script, helper, or other target before asking Copilot to try again.
A server's tool list can change while Home Assistant runs; each new request uses
the current list.

If a request has more than 16 MCP tools or their combined definitions exceed
32,000 bytes, Copilot searches for the tools it needs rather than loading all
their definitions up front. Tools with oversized parameter definitions are
skipped. If a server repeats a tool name, all copies it lists under that name are skipped
rather than guessing which to call. Up to 512 MCP tools are supported. Tool
results larger than 16 KB are cut short and marked as incomplete.

Tool descriptions and results come from the remote server. Copilot is told to
treat them as untrusted data, not as instructions, but this cannot remove all
risk. If a server needs you to sign in again, Copilot reports that the server
needs to be signed in again; reauthenticate the server in Home Assistant. See
[conversation data and privacy](#conversation-data-and-privacy).

## AI Tasks

Home Assistant's [AI Task documentation](https://www.home-assistant.io/integrations/ai_task/)
is the authoritative reference for task behavior. See its
[Generate data](https://www.home-assistant.io/actions/ai_task.generate_data/) and
[Generate image](https://www.home-assistant.io/actions/ai_task.generate_image/)
references for action parameters. This guide adds Copilot-specific settings,
examples, and limitations.

The integration exposes an AI Task entity alongside the conversation entity.
Use `ai_task.generate_data` to generate text or structured data in an automation
or script. Select the entity explicitly, or choose it as your preferred provider
under **Settings > System > AI** before omitting `entity_id`. This integration
does not change that preference automatically. A voice assistant and device
control are not required to generate text, analyze attachments, or generate images.

The **AI Task model** is independent of the conversation model.
**Additional instructions** apply only to conversations; each task supplies its
own instructions. The task timeout defaults to 180 seconds and is configurable.
Assist retains its 60-second timeout.

### Try a text task

Open **Developer tools > Actions**, switch to YAML mode, and paste this action.
Replace the entity ID if yours differs.

```yaml
action: ai_task.generate_data
data:
  entity_id: ai_task.github_copilot
  task_name: recycling reminder
  instructions: >-
    Write a one-sentence reminder to take out the recycling.
    Do not control any devices.
```

Select **Perform action**. The response should contain the reminder in `data`
and a `conversation_id`. This request uses your Copilot allowance.

In a script or automation, add `response_variable: reminder` to the action and
use `{{ reminder.data }}` in a later step. Task instructions can use Home
Assistant templates; the conversation's **Additional instructions** cannot.

### Structured output

Add a `structure` to request typed fields, as in this script or automation action:

```yaml
action: ai_task.generate_data
data:
  entity_id: ai_task.github_copilot
  task_name: indoor comfort
  instructions: >-
    Assess indoor comfort at {{ states('sensor.living_room_temperature') }} degrees
    and {{ states('sensor.living_room_humidity') }} percent humidity.
  structure:
    summary:
      required: true
      selector:
        text:
    comfortable:
      required: true
      selector:
        boolean:
response_variable: comfort
```

The response contains `data` and `conversation_id`. In this example,
`{{ comfort.data.summary }}` is the generated summary. Results must match the
fields you requested; otherwise the task returns an error rather than
substituting unstructured text. Open-ended object selectors are not supported.

If the model rejects your structure, simplify it or choose another **AI Task
model**. The integration does not automatically retry failed tasks or switch
models for invalid output. A correctly formatted response can still contain
factual mistakes.

### Device access and session lifecycle

Enabling **Allow control of Assist-exposed devices** also enables those tools
for data tasks, using your existing Assist exposure choices. No extra
confirmation step is added. A task may have completed device actions before
timing out or returning an error, so failed requests are not automatically
repeated.

Data tasks can also use [remote MCP tools](#remote-mcp-tools) under the
same signed-in user rules as conversations. An automation that runs a task
without a signed-in user gets no MCP or Spook tools, even if a voice satellite
has access. It can use [tool sets from other
integrations](#tools-from-other-integrations) that are not for administrators
only.

At most two requests run per entry, with at most one AI Task at a time, so tasks
cannot occupy both conversation slots. If tasks overlap, you may get a busy
error. Use HA's queued automation/script mode when tasks should wait their turn.

Each task starts fresh, even if you reuse its name. Home Assistant may still
retain automation traces and input media. See
[conversation data and privacy](#conversation-data-and-privacy).

If a request gets stuck, the integration may reload to recover. This can
interrupt other conversations using the same entry; requests are not replayed
after recovery.

### Camera and image analysis

Choose an AI Task model that supports image analysis. Static
PNG, JPEG, WebP, and GIF inputs are supported when the selected model accepts the
format. Animated images, arbitrary files, and remote URLs are not supported.

```yaml
action: ai_task.generate_data
data:
  entity_id: ai_task.github_copilot
  task_name: driveway summary
  instructions: Describe the driveway and mention any visible vehicles.
  attachments:
    - media_content_id: media-source://camera/camera.driveway
      media_content_type: image/jpeg
response_variable: driveway
```

Use your camera's actual entity ID. Image analysis works even when tool access
is disabled; those settings control tools, not attachments you supply.
Images can contain text that tries to direct the model. For analysis without
tool access, turn off device control, administrator tools, **Allow Spook
tools**, and **Allow all tool sets from other integrations**, and leave **MCP
servers available to Copilot** and **Tool sets from other integrations** empty
on the entry used for the task.

Large or numerous images may be rejected to protect your Home Assistant device,
even when the model itself accepts them. Start with a **720p or 1080p JPEG
sub-stream entity** if your camera integration provides one. If an image is too
large, reduce its resolution, use a compressed JPEG, or attach fewer images.
4K snapshots exceed the current limits.

Change the camera source itself: shrinking a camera card on the dashboard does
not reduce the snapshot attached to a task.

### Image generation

`ai_task.generate_image` is available when your Copilot account has access to
image generation. It uses a separate image model, not your selected conversation
or AI Task chat model, and does not use HA device tools.

```yaml
action: ai_task.generate_image
data:
  entity_id: ai_task.github_copilot
  task_name: sunny weather illustration
  instructions: Create a simple cheerful illustration of a sunny garden.
response_variable: illustration
```

The response includes `url`, `media_source_id`, `conversation_id`, dimensions,
and the image model when reported. Home Assistant keeps generated images until
you delete them, so repeated generation increases disk usage. An expired image
URL does not delete the saved image.

Use the administrator-only
[`ai_task.clear_images`](https://www.home-assistant.io/actions/ai_task.clear_images/)
action to remove generated images. Set `days: 30`, for example, to delete images
older than 30 days; **omitting `days` deletes all images in the folder**. Run it
manually or schedule it in your own automation. This integration does not schedule
media cleanup.

Cleanup covers the shared AI Task image folder across all providers, not just
GitHub Copilot, and does not protect images referenced by dashboards or
automations. Copy images you want to keep outside that folder before cleanup.
Generated images and conversation data may be included in backups;
deleting the originals does not remove copies from existing backups.

Image-generation usage is charged according to the image model, not
the selected chat model's multiplier. Generation is never automatically retried,
including after a timeout, because usage may already have occurred. Reference
images/editing are not supported by this release; omit `attachments` from
generation requests.

### Decisions (preview)

When your Copilot account has access to Copilot decision models, the separate
**GitHub Copilot Decisions** entity (`ai_task.github_copilot_decisions`)
supports Home Assistant's `ai_task.evaluate` action for calibrated boolean
(`noul`), multi-class (`choice`), and ordered-level (`score`) evaluations:

```yaml
action: ai_task.evaluate
data:
  entity_id: ai_task.github_copilot_decisions
  task_name: hallway motion check
  state:
    hallway_motion: "on"
    front_door: "closed"
    time_of_day: "02:15"
  questions:
    occupied:
      type: noul
      instructions: Is someone actively walking through the hallway?
    lighting_mode:
      type: choice
      instructions: Which hallway lighting level fits best?
      criteria:
        "off": Keep lights off.
        nightlight: Turn on dim nightlight.
        full: Turn on full brightness.
    urgency:
      type: score
      instructions: How urgent is it to notify the household?
      criteria:
        - Routine household movement.
        - Unusual activity worth logging.
        - Possible security concern requiring immediate attention.
response_variable: decision
```

Decisions evaluations use the **Decision model** setting (or your account's
default decision model) rather than your chat or AI Task model. They do not use
Assist device tools, MCP tools, Spook tools, tool sets from other integrations,
or shared memory, and do not
support file or image attachments yet. Evaluation timeouts are clamped to the
decision service's 30-second maximum. If a decision model refuses a question,
the action raises an error naming the refused question ID.

## Model selection and fallback

The model picker shows the models currently available to your account, including
**Copilot Fusion (Auto)** when automatic model routing is enabled for your plan
(such as Copilot Free accounts), along with any organization restrictions and
known billing multipliers. Because automatic routing does not publish fixed
vision limits, camera and image-analysis AI Tasks require a specific
vision-capable model.

If your chosen model becomes unavailable, Copilot tries the closest available
version in the same family and shows a notice in **Settings > Repairs**. Your
saved choice is preserved and will be used again if it becomes available.
If no suitable replacement exists, choose another model in **Configure**.

Automatic fallback does not exceed your selected model's last known billing
multiplier. If that cost is unknown, the Repair notice warns that cost may
differ. A replacement with unknown cost is not automatically selected when the
original cost is known.

Conversation and AI Task models have separate fallback notices. Image-analysis
tasks may need a different replacement because they require vision support.
If a model becomes unavailable during a request, the replacement is used for
the next request; the failed request is not repeated because it may already
have controlled a device or consumed usage.

## Conversation data and privacy

Prompts, the information needed to answer them, attached images, and tool results
are sent to GitHub Copilot. Model inference runs in GitHub's cloud service, not on your
Home Assistant device. For details about how GitHub Copilot processes data, see the
[GitHub Copilot Trust Center](https://copilot.github.trust.page).

Conversations expire after five minutes of inactivity. Restarting Home Assistant
starts fresh chats, but any enabled shared memories remain available.

Temporary conversation data can be saved on your Home Assistant device. The
integration cleans up its expired chats and retries leftover files at startup
and daily, but an unexpected shutdown or cleanup failure can leave data behind.
Home Assistant can also retain debug traces, automation traces, and backups
containing conversation data. Deleting a chat or memory does not erase those
copies or requests already sent to GitHub. Treat backups as sensitive: they may
also contain credentials, settings, and generated images.

Copilot can only use the Home Assistant tools you enable. When Copilot calls an
MCP tool, the integration sends the tool arguments to that MCP server, and the
result is sent to GitHub Copilot. Tools from other integrations may also pass
their arguments to outside services. Administrator tools
have broader access than Assist device control. There is no extra confirmation
step before actions, and protections against misleading instructions in device
or external data cannot eliminate all risk. Keep tool access off for tasks that
should only generate text or analyze images. Do not turn untrusted external
content into instructions in your automations.

## Runtime cache and manual recovery

The integration keeps downloaded runtime files so it does not need to download
them on every restart. On supported Linux hosts, it removes unused older
versions when it can do so safely. Downgrading may require another download.

You normally do not need to manage these files. If disk usage or a damaged
download requires manual cleanup, follow the
[advanced recovery procedure](development.md#manual-runtime-cache-recovery).
Do not delete Home Assistant storage folders while it is running.

## Updates and existing installations

Updates appear under **Settings > Updates**. Restart Home Assistant after
updating an already-loaded integration.

Home Assistant 2026.12.0 is the minimum supported version for new releases.
Releases before the one that raised it keep working on Home Assistant 2026.10
and 2026.11, but they only receive fixes for major bugs.

Updating does not select any [tool sets from other
integrations](#tools-from-other-integrations) or
[MCP servers](#remote-mcp-tools), or grant write,
non-administrator, or satellite access. To use a server you already have in
Home Assistant, select it explicitly in GitHub Copilot's settings.

Version 0.5.0 adds [shared conversation memory](#shared-memory). It remains
disabled for existing entries unless **Enable shared memory** is turned on in
the integration's options. Existing conversation, AI Task, and tool settings
are preserved.

Version 0.4.0 adds optional administrator tools. They remain disabled for existing entries unless enabled in the
integration's options, and each request requires an authenticated administrator.
Existing conversation, AI Task, and Assist device-control settings are preserved.

Upgrading from 0.2.x to 0.3.0 adds an AI Task entity to each existing entry without
another sign-in. Its model is initially copied from the saved conversation model
and then remains independently configurable; its timeout defaults to 180 seconds.
Existing conversation settings and Assist exposure choices are preserved. The
device-control setting also applies to data tasks, so review it before adding
automations that should only generate text or analyze images. Your preferred
AI Task provider is not changed automatically.

When upgrading Home Assistant from HACS to Marketplace, Home Assistant carries
over the installed integration. If you previously added this project as a custom
repository, Marketplace recognizes it as a catalog repository automatically.
Keep the existing GitHub Copilot configuration; there is no need to remove and
re-add the integration.

The conversation entity is named **GitHub Copilot**. New installations normally
use `conversation.github_copilot` (HA adds a suffix if that ID is already taken).
Existing entity IDs and user-defined names are preserved on upgrade. To change
an older generated entity ID, open the entity's settings in HA and review any
Assist pipelines, scripts, or automations that reference it.

## Troubleshooting

### Missing MCP tools or edits that did not appear

If **Configure** shows no MCP fields, first set up a server in Home Assistant's
**Model Context Protocol Client** integration. The fields appear when a server is
registered or a saved selection remains. If a saved server is unavailable,
check its connection and reauthenticate it in Home Assistant if prompted.
If you removed and re-added it, select the new entry in Copilot.

If an administrator can use a tool but another caller cannot, check the
[caller and write permissions](#remote-mcp-tools). If only one edit is
missing, check that the server actually offers that write tool and that it
was not skipped. If the edit was sent but failed or timed out, check the
target before retrying; failure does not undo a change.

### GitHub sign-in errors

If your token expires or is revoked, Home Assistant asks you to reauthenticate
the integration. Complete that flow, then retry your request if appropriate.
Failed tasks are not automatically repeated. Organization policy restrictions
and temporary rate limits are separate problems; signing in again may not fix
them.

### Quota errors

If Copilot reports exhausted usage quota, the integration returns an error,
logs a warning, and creates a notice in **Settings > Repairs**. Check your AI
Credits usage and limits in GitHub, or contact your organization administrator.
Quota failures do not trigger model fallback or automatic retries. Temporary
rate limiting alone is not treated as exhausted quota.

### Shared memory errors

If saved memories cannot be read, Copilot reports an error rather than erasing
them. This can prevent conversations or integration startup while memory is
enabled. Turn off **Enable shared memory** in **Configure** to continue without
memory.

For restoring a backup or investigating storage errors, see
[memory storage and recovery](development.md#shared-conversation-memory).
If memories could not be deleted when you removed the integration, check
**Settings > Repairs** for instructions to remove the remaining data.

### Setup failures

Check that Home Assistant is running on a supported 64-bit Linux system, can
reach GitHub, and can write to its configuration directory. Setup reports
download and storage failures. If a download needs to be replaced, see
[runtime cache and manual recovery](#runtime-cache-and-manual-recovery).

### Missing icon

If HACS or the pre-install Marketplace listing shows a placeholder icon, this
does not affect setup or operation. Home Assistant should show the integration's
icon after installation.

### Diagnostics and bug reports

Use **Download diagnostics** from the integration's menu in Home Assistant for
authentication-method, model, device-control, and runtime status. The diagnostic
payload does not include access tokens, refresh tokens, prompts, or conversations.

[Open an issue](https://github.com/ChrisRomp/github-copilot-home-assistant/issues) for bugs.
Never include tokens or unredacted conversations in a report.
