# Set up GitHub Copilot for Home Assistant

This guide walks you through installing the integration, connecting your GitHub
account, and testing a conversation. You can also configure GitHub Copilot as the
conversation agent for a Home Assistant voice assistant.

## Before you begin

You need:

- Home Assistant 2026.12.0 or newer on a supported 64-bit Linux runtime
  (ARM64 or x86-64), with outbound access to GitHub.
- A GitHub account with Copilot access. Your plan's usage limits, model
  availability, and organization policies still apply.

For data handling and retention details, see
[conversation data and privacy](usage.md#conversation-data-and-privacy).

## 1. Install the integration

**GitHub Copilot** is included in the default catalog; no custom repository is
needed.

1. Open **Settings > Marketplace**.
2. Search for **GitHub Copilot** and open its listing.
3. Select **Install** in Marketplace, or **Download** in HACS, and confirm.

Alternatively, use this button to open the repository directly, then confirm
the installation:

[![Open in Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ChrisRomp&repository=github-copilot-home-assistant&category=integration)

The button works with both HACS and Marketplace. Home Assistant's
[Marketplace migration guide](https://next.home-assistant.io/integrations/marketplace/#coming-from-hacs)
confirms that existing HACS buttons open the repository in Marketplace.

**Restart Home Assistant before continuing**, if you installed through HACS or if instructed to.

For manual installation instead, see the
[README](../README.md#installation).

## 2. Add GitHub Copilot

1. In Home Assistant, go to **Settings > Devices & services > Integrations**.
2. Select **+ Add integration**.
3. In the **Select brand** dialog, search for `GitHub Copilot`.
4. Select **GitHub Copilot**, not the separate **GitHub** integration.

![The Select brand dialog showing GitHub and GitHub Copilot as separate results.](images/setup/select-integration.png)

Home Assistant opens the integration's setup flow and asks how you want to
authenticate. Choose one of the following methods.

## 3. Connect your GitHub account

In the **GitHub authentication** dialog, choose **Sign in with GitHub** for
device activation (recommended), or **Use a fine-grained personal access token**.

![The GitHub authentication dialog offering Sign in with GitHub and Use a fine-grained personal access token.](images/setup/authentication-method.png)

### GitHub device activation (recommended)

1. Choose **Sign in with GitHub**.
2. In the **Authorize GitHub Copilot** dialog, open the **GitHub device
   activation** link. Leave the Home Assistant dialog open.
3. Sign in to the GitHub account that has Copilot access, enter the code shown
   in Home Assistant, and authorize the integration.
4. Return to Home Assistant. The dialog continues automatically after
   authorization.

![The authorization dialog with a GitHub device activation link and a redacted example code.](images/setup/device-activation.png)

Use the code from your own dialog. If the code expires, start sign-in again.
Closing the Home Assistant dialog cancels authorization.

### Fine-grained personal access token (PAT)

Use this option if you prefer to supply a token instead of using device
activation.

1. In GitHub, [create a fine-grained personal access token](https://github.com/settings/personal-access-tokens/new)
   owned by your personal account with Copilot access.
2. Grant the **Copilot Requests** account permission.
3. In Home Assistant, choose **Use a fine-grained personal access token**.
4. Paste the token into **Fine-grained personal access token** and select
   **Submit**.

![The Personal access token dialog with an empty fine-grained token field and the Copilot Requests permission requirement.](images/setup/personal-access-token.png)

**Classic personal access tokens are not supported.** The integration does not
renew PATs automatically; replace the token when it expires or is revoked.
Keep tokens private and out of screenshots, issue reports, and chat messages.

## 4. Choose your conversation and task settings

After authentication, the **Configure GitHub Copilot** dialog lets you choose
how the conversation agent and AI Task entity behave.

![GitHub Copilot options with separate conversation and AI Task model dropdowns, a 180-second task timeout, access settings, Additional instructions, and Submit.](images/setup/configure-integration.png)

This Home Assistant 2026.12 example uses an illustrative model list and a
registered bedroom satellite, with no MCP server configured. Your model list
comes from your Copilot account. The screenshot shows device control,
history access for one satellite, shared
memory, and administrator tools enabled; **Allow history from all Assist
satellites** is off. These optional capabilities are **off or empty by default**.

| Setting | What to choose |
| --- | --- |
| **Conversation model** | Select **Auto**, if available, or a specific model from your account's available models. Luna- or Haiku-class models are a good starting point for fast, efficient responses to many Home Assistant requests. |
| **AI Task model** | Optionally choose a different model for automations. Initially defaults to the conversation model, but later changes to the conversation model do not change it. |
| **AI Task timeout (seconds)** | Defaults to 180 seconds. This does not change Assist's 60-second timeout. |
| **Allow control of Assist-exposed devices** | Allows conversations and AI Tasks to use Assist-exposed tools. It is **off by default**. |
| **Allow Home Assistant administrator tools** | Allows administrator-authenticated conversations and data tasks to access logs, history and configuration, and perform administrative actions. Access is not restricted to Assist-exposed entities. It is **off by default**. |
| **Assist satellites allowed to read history** | Lets selected, registered satellite endpoints make read-only history requests for currently Assist-exposed entities when no Home Assistant user is linked. The endpoint does not identify the speaker; anyone or any integration able to use it can ask about that history. It is **empty by default**. |
| **Allow history from all Assist satellites** | Extends the same read-only access to all current and future satellite endpoints. Use only if every endpoint is trusted; it is **off by default**. |
| **MCP servers available to Copilot** | Lets Home Assistant administrators use the selected servers' read-only tools in conversations and data tasks. The tools are not limited to Assist-exposed entities. It is **empty by default**. |
| **MCP servers allowed to use write tools** | Also provides tools that a selected server does not mark as read-only. These tools can change data on the remote service. It is **empty by default**. |
| **Allow other signed-in users to use MCP tools** | Lets signed-in users who are not administrators use the selected servers. It is **off by default**. |
| **Assist satellites allowed to use MCP and Spook tools** | Lets requests without a signed-in user from these registered satellites use the selected servers, including any write tools you allow. This trusts the endpoint, not the speaker. AI Tasks without a signed-in user never get MCP tools. It is **empty by default**. |
| **Allow Spook tools** | Lets Home Assistant administrators use [Spook](https://spook.boo/ai-agents)'s tools in conversations and data tasks. Spook's own settings decide which tools exist. Not restricted to Assist-exposed entities. It is **off by default** and appears only when Spook is installed. |
| **Enable shared memory** | **Off by default.** Automatically remembers durable household facts for all callers of this entry's conversation agent. Stored in Home Assistant; not private per-user. Independent of device/admin tools; AI Tasks never receive memory. |
| **Additional instructions** | Instructions for conversations only, such as "Keep replies brief and use Celsius." AI Tasks use the instructions supplied by each action. |

The MCP settings appear when Home Assistant's
[Model Context Protocol integration](https://www.home-assistant.io/integrations/mcp/)
has registered a server, or when Copilot has a saved server selection. The
2026.12 example below shows a disposable **Household Notes** server selected
for read-only tools. Write access, other signed-in users, and voice satellites
are not enabled. For servers that can edit Home Assistant configuration, see
[remote MCP tools](usage.md#remote-mcp-tools).

The satellite list also applies to Spook. See [Spook tools](usage.md#spook-tools).

![MCP options with Household Notes selected for Copilot but not for write tools, other signed-in users switched off, and no allowed satellites.](images/setup/configure-mcp.png)

For camera or image analysis, choose an AI Task model with vision support.
Supported image formats and the number of images per request vary by model.
Native image generation uses the account's available image model, not either
of these chat-model selections.

Additional instructions are literal text, not Home Assistant templates. If you
enable device control or satellite history, review which entities you have
exposed to Assist. Satellite history is read-only and independently configurable
from device control. See [voice satellite history](usage.md#voice-satellite-history)
for its retention limits and endpoint trust implications.
Administrator tools can access more than those entities, including potentially
sensitive logs and configuration. The integration does not add an extra
confirmation step before actions.

Select **Submit** to save. When Home Assistant shows **Success**, select
**Finish**.

You can change these settings later under
**Settings > Devices & services > GitHub Copilot > Configure** (the gear icon
beside the integration entry).

Shared memory is not suitable for secrets or information meant for only one
household member. Disabling it retains saved facts; re-enabling restores them.
See [shared memory](usage.md#shared-memory) for examples, capacity, and deletion
limits.

An AI Task entity appears alongside the conversation entity without another
sign-in. It normally uses `ai_task.github_copilot`; use the actual entity ID shown
in your installation. See [AI Tasks](usage.md#ai-tasks) for examples.

## 5. Test a conversation

You can test the integration with text before configuring a voice assistant.

1. Under **Settings > Devices & services > Integrations**, open
   **GitHub Copilot**.
2. Select the **entity shortcut** under the integration entry to open its entity
   list.

![The GitHub Copilot integration page with an entity shortcut under the integration entry.](images/setup/integration-entry.png)

3. Select the **GitHub Copilot** conversation entity to open its chat dialog.
4. Enter a message, such as "Hello! What can you help me with?", and send it.

![The GitHub Copilot conversation entity's chat dialog showing a sample exchange and the request field.](images/setup/test-conversation.png)

A reply confirms that the conversation agent is working. If you enabled device
control, you can also try a request for a device you exposed to Assist, such as
"Turn on the living room light." Use a device name from your own home.
Device access depends on your settings; the example response in the screenshot
does not enable those capabilities.

## 6. Add a voice assistant (optional)

GitHub Copilot supplies the **conversation agent**. It does not provide
speech-to-text or text-to-speech services.

1. Go to **Settings > Voice assistants**.
2. In the **Assist** section, select **+ Add assistant**.
3. Give the assistant a name, such as **GitHub Copilot**, and choose its language.
4. Select **GitHub Copilot** as the **Conversation agent**.
5. Choose the appropriate **Speech-to-text** and **Text-to-speech** options
   from the services configured in your Home Assistant installation, if you
   want voice input and spoken replies.
6. Save the assistant.

![The Add assistant dialog with GitHub Copilot as the name and conversation agent, English as the language, and local command handling enabled.](images/setup/add-assistant.png)

The **Prefer handling commands locally** option sends commands to Home
Assistant's local conversation agent first. When enabled, GitHub Copilot handles
requests the local agent cannot handle, so not every command goes to Copilot.
Turn it off if you want requests through this assistant to go directly to
GitHub Copilot.

Language, speech-to-text, and text-to-speech settings belong to Home Assistant
and your chosen speech integrations, not this integration. Select your new
assistant when using Assist, or assign it to your voice device.

## Help and next steps

For tips on which entities to expose, naming devices and areas, and adding
aliases, see Home Assistant's
[best practices with Assist](https://www.home-assistant.io/voice_control/best_practices/).

For AI Tasks, Home Assistant's
[official documentation](https://www.home-assistant.io/integrations/ai_task/)
is the authoritative reference for task behavior and actions. Our
[AI Task usage guide](usage.md#ai-tasks) covers a first task, Copilot-specific
settings and limits, and examples for structured data, camera analysis, and
image generation.

See the [user guide](usage.md) for model fallback, changing settings, updates,
and data handling. If setup, a conversation, or an AI Task fails, start with
[troubleshooting](usage.md#troubleshooting).
