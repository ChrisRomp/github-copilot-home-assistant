# GitHub Copilot for Home Assistant

<img src="custom_components/github_copilot/brand/icon.png" alt="GitHub Copilot for Home Assistant icon" width="96" height="96">

Use GitHub Copilot as your Home Assistant Assist conversation agent, with
streamed replies, follow-up conversations, and optional control of exposed
devices.

The integration also provides AI Task entities for text, structured data, camera
analysis, native image generation, and structured Decisions evaluations
(`ai_task.evaluate`) when available to your account. See
[AI Tasks](docs/usage.md#ai-tasks).

[Usage and quota sensors](docs/usage.md#usage-and-quota) show the tokens and AI
credits reported for Home Assistant calls, plus the account's usage, remaining
allowance and reset time. You can use them in dashboards and automations.

[![Open in Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ChrisRomp&repository=github-copilot-home-assistant&category=integration)

**[Get started: setup guide with screenshots](docs/setup.md)**

Walk through installation, sign-in, a test conversation, and optional voice setup.

**This is an unofficial, community-built project, not affiliated with GitHub or
the Home Assistant project.**

## Requirements

- Home Assistant 2026.12.0 or newer, with a supported 64-bit OS/runtime and
  outbound access to GitHub. Linux ARM64 and x86-64 are supported; 32-bit is not.
- A GitHub account with GitHub Copilot access. Organization policies and model
  availability apply, as do your plan's usage limits.

For voice, keep your existing speech-to-text and text-to-speech integrations.
This integration supplies the conversation agent, not a complete voice pipeline.

<!-- ha-marketplace:exclude-start -->
## Installation

Search for **GitHub Copilot** in **Settings > Marketplace**, then select the
integration and download or install it. It is included in the default catalog; no custom repository is needed.

The button above opens the repository directly in Marketplace or HACS.
Review and confirm the installation there, then **restart Home Assistant**
before continuing to setup.

For manual installation, copy `custom_components/github_copilot/` into
`<config>/custom_components/github_copilot/` and restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Setup

For a step-by-step walkthrough with screenshots, see the
[setup guide](docs/setup.md), including sign-in, a test chat, and voice setup.

1. Go to **Settings > Devices & services > Integrations > Add integration** and select
   **GitHub Copilot**.
2. Sign in with GitHub (recommended). Alternatively, use a fine-grained PAT
   with the **Copilot Requests** account permission. Classic PATs are not supported.
3. Choose a **Conversation model** and, optionally, a different **AI Task model**
   (and **Decision model** when decision models are available to your account).
   The task timeout defaults to 180 seconds. You can also enable
   **Allow control of Assist-exposed devices**, optionally enable administrator
   tools, and provide conversation-only
   **Additional instructions**.
4. Under **Settings > Voice assistants**, add or edit an assistant and select
   **GitHub Copilot** as its conversation agent.

Device control is off by default and applies to both conversations and AI Tasks.
It is limited to entities you expose to Assist. The separate administrator-tools
option is also off by default and requires an authenticated Home Assistant
administrator for each request. It provides access to logs, history,
configuration and administrative actions beyond Assist-exposed entities.
Change these settings under
**Settings > Devices & services > GitHub Copilot > Configure**.

**Enable shared memory** is a separate, disabled-by-default option for
conversations. It automatically remembers durable household facts in Home
Assistant, shared by everyone using that integration entry. It works without
device or administrator tools and never applies to AI Tasks. See
[shared memory](docs/usage.md#shared-memory) for limits and deletion.

**Assist satellites allowed to read history** is also off by default. It lets
selected voice satellites without a linked Home Assistant user read retained
history for Assist-exposed entities, without granting device control or
administrator tools. Selecting a satellite trusts the endpoint, not the speaker.
See [voice satellite history](docs/usage.md#voice-satellite-history).

**MCP servers available to Copilot** is empty by default. It lets Home Assistant
administrators use tools from servers that you set up with Home Assistant's
[Model Context Protocol](https://www.home-assistant.io/integrations/mcp/)
integration. These tools are not limited to Assist-exposed entities. Separate
options, off by default, allow other signed-in users and selected voice
satellites. Only tools that the server marks as read-only are used, unless you
also select the server under **MCP servers allowed to use write tools**.
With a server that provides the corresponding write tools and has permission
in Home Assistant, Copilot can edit automations, scripts, or template helpers. See
[remote MCP tools](docs/usage.md#remote-mcp-tools).

**Allow Spook tools** is off by default and appears only when
[Spook](https://spook.boo) is installed. It lets Home Assistant administrators
use Spook's tools. Selected voice satellites get only Spook's read-only tools
that are not about people. See [Spook tools](docs/usage.md#spook-tools).

**Tool sets from other integrations** lists tools that integrations such as MQTT
or KNX offer to AI agents. None are selected by default. You can choose sets one
by one or allow all of them, including ones added later. See
[tools from other integrations](docs/usage.md#tools-from-other-integrations).

An AI Task entity is created alongside the conversation entity without another
sign-in. Use it in scripts and automations, or choose it as your preferred provider
under **Settings > System > AI**. See the [AI Task usage guide](docs/usage.md#ai-tasks)
for a first task, structured data, camera analysis, and image-generation examples,
with links to Home Assistant's authoritative documentation.

## Privacy and limitations

Model inference runs through GitHub's cloud service. Prompts, relevant device
information, and tool results are sent to GitHub Copilot. Credentials and
temporary conversation files can be included in Home Assistant backups; treat
those backups as sensitive. Logs and configuration may contain sensitive data;
review the administrator-tools option before enabling it. Tool calls to an MCP
server send the tool arguments to that server. Results from Spook and other
integrations' tools are sent to GitHub Copilot like other tool results.

Optional shared memories also persist in HA storage and backups. Disabling
memory preserves them; removing the integration entry deletes its memory store.
Forgetting does not erase earlier chat messages, model requests, or backups.

Chats expire after five minutes of inactivity, and a Home Assistant restart
starts fresh conversations. AI Tasks use disposable sessions. Image requests are
subject to model limits and conservative host resource guards; oversized inputs
fail rather than being silently omitted. Native image generation depends on
account availability. Reference-image editing, local-model fallback, and remote
runtime hosting are not supported.

Abandoned SDK session data is cleaned up at startup and once daily, with bounded
work and protection for live sessions. Cleanup is best-effort, not a disk-usage
cap, and does not remove data from existing backups.

See the [user guide](docs/usage.md) for model fallback, data handling, and
troubleshooting.

## Updates and help

Install updates from **Settings > Updates**. Restart after updating an
already-loaded integration.

For model or quota errors, check **Settings > Repairs**. For other problems,
see [troubleshooting](docs/usage.md#troubleshooting) or
[open an issue](https://github.com/ChrisRomp/github-copilot-home-assistant/issues).

Developer setup and implementation notes are in the
[development guide](docs/development.md).

## License

Licensed under the [Apache License 2.0](LICENSE).
