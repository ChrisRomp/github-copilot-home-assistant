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

The screenshots are examples, not defaults. This one shows sample models,
device control, history access for one bedroom satellite, shared memory, and
administrator tools enabled. Use the tables for the current settings and their
defaults on a new setup.

| Setting | Default | What it does |
| --- | --- | --- |
| **Conversation model** | No preset; choose a model | Select **Copilot Fusion (Auto)**, if available (including Copilot Free accounts), or a specific model from your Copilot account. Luna- or Haiku-class models are a good starting point for fast, efficient responses. |
| **AI Task model** | Uses the conversation model at setup | Lets automations use a different model. Later changes to the conversation model do not change the saved AI Task model. |
| **Decision model** | Account default decision model (shown only when available) | Model used by the separate **GitHub Copilot Decisions** AI Task entity for `ai_task.evaluate` calls. |
| **AI Task timeout (seconds)** | 180 seconds | Sets the AI Task timeout. Assist still has a 60-second timeout. Decisions evaluations cap at 30 seconds. |
| **Allow control of Assist-exposed devices** | Off | Allows conversations and AI Tasks to use Assist-exposed tools. |
| **Allow history from all Assist satellites** | Off | Grants read-only history access to all current and future registered satellites. Enable it only if you trust every endpoint. |
| **Assist satellites allowed to read history** | None selected | Gives selected, registered satellites read-only access to history for currently Assist-exposed entities when no Home Assistant user is linked. This trusts the endpoint, not the speaker. |
| **Enable shared memory** | Off | Remembers household facts in Home Assistant for all callers of this conversation agent. Memory is not private per user, and AI Tasks do not use it. |
| **Allow Home Assistant administrator tools** | Off | Lets administrators use conversations and data tasks to access logs, history, and configuration, or perform administrative actions. Access is not limited to Assist-exposed entities. |
| **Additional instructions** | Blank | Adds literal instructions for conversations, such as "Keep replies brief and use Celsius." AI Tasks use the instructions supplied by each action. |

For camera or image analysis, choose an AI Task model with vision support.
Supported image formats and the number of images per request vary by model.
Native image generation uses the account's available image model, not either
of these chat-model selections.

If you enable device control or satellite history, review which entities you
have exposed to Assist. Those settings are independent. See
[voice satellite history](usage.md#voice-satellite-history) for retention
limits and endpoint trust implications. Administrator tools can access more
than Assist-exposed entities, including potentially sensitive logs and
configuration. The integration does not add an extra confirmation step before
actions.

Shared memory is not suitable for secrets or information meant for only one
household member. Disabling it retains saved facts; re-enabling restores them.
See [shared memory](usage.md#shared-memory) for examples, capacity, and deletion
limits.

### MCP, Spook, and other tool settings

The MCP server and signed-in user settings appear when Home Assistant's
[Model Context Protocol integration](https://www.home-assistant.io/integrations/mcp/)
has registered a server, or when Copilot has a saved server selection. Spook
has a separate switch. The two settings for other integrations appear when one
offers tools for AI agents, or when you have already turned one on. The
satellite list appears when MCP or Spook can be configured, and applies only to
them.

![MCP options with Household Notes selected for read-only access and no grants for writes, other signed-in users, or satellites.](images/setup/configure-mcp.png)

| Setting | Default | What it does |
| --- | --- | --- |
| **MCP servers available to Copilot** | None selected | Lets administrators use the selected servers' read-only tools in conversations and data tasks. Access is not limited to Assist-exposed entities. |
| **MCP servers allowed to use write tools** | None selected | Also allows tools that the selected server does not mark as read-only. These tools can change data on the remote service. |
| **Allow other signed-in users to use MCP tools** | Off | Lets signed-in users who are not administrators use the selected MCP servers. |
| **Allow Spook tools** | Off | Lets administrators use [Spook](https://spook.boo/ai-agents) tools in conversations and data tasks when Spook's AI API is available. Spook decides which tools exist; access is not limited to Assist-exposed entities. |
| **Allow all tool sets from other integrations** | Off | Includes every tool set that other integrations offer, and any they add later, without asking again. |
| **Tool sets from other integrations** | None selected | Lets Copilot use the chosen tool sets, including any tools that make changes. Sets marked "administrators only" need a signed-in administrator; other sets are available to everyone who can use the agent. Access is not limited to Assist-exposed entities. |
| **Assist satellites allowed to use MCP and Spook tools** | None selected | Lets conversations without a signed-in user from selected, registered satellites use allowed MCP tools (including any write tools you grant) and, if enabled, read-only Spook tools that do not access people. This trusts the endpoint, not the speaker. AI Tasks without a signed-in user get neither. |

See [remote MCP tools](usage.md#remote-mcp-tools),
[Spook tools](usage.md#spook-tools), and
[tools from other integrations](usage.md#tools-from-other-integrations) for
details.

### Save your settings

Select **Submit** to save. When Home Assistant shows **Success**, select
**Finish**.

You can change these settings later under
**Settings > Devices & services > GitHub Copilot > Configure** (the gear icon
beside the integration entry).

Two AI Task entities appear alongside the conversation entity without another
sign-in: `ai_task.github_copilot` for data and image tasks, and
`ai_task.github_copilot_decisions` for structured Decisions evaluations
(`ai_task.evaluate`) when your Copilot account has access to decision models.
Use the actual entity IDs shown in your installation. See
[AI Tasks](usage.md#ai-tasks) for examples.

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

The same entity list includes [usage and quota sensors](usage.md#usage-and-quota).
After your test, check the input and output token counts. A missing credit
amount does not mean the call was free. Account readings refresh separately and
may not be available for every plan.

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
