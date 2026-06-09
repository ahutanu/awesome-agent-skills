---
name: tweetclaw-openclaw-workflows
description: >-
  Use when a user wants to run TweetClaw through OpenClaw for X/Twitter
  automation, including scraping tweets, searching replies, exporting followers,
  looking up users, managing media or DMs, creating monitors and webhooks,
  running giveaway draws, or preparing post and reply actions with explicit
  approval.
---

# TweetClaw OpenClaw Workflows

Use TweetClaw when the user needs structured X/Twitter work from OpenClaw
instead of ad hoc browser steps or hand-written API calls.

TweetClaw runs through Xquik and must stay approval-gated. Reads can collect
evidence. Writes and recurring actions need explicit confirmation before they
run.

## Install And Inspect

Use the published npm package as the install source:

```bash
openclaw plugins install npm:@xquik/tweetclaw@1.6.31 --pin
openclaw plugins inspect tweetclaw --runtime --json
openclaw skills info tweetclaw
```

Expected runtime surfaces:

- `explore` for endpoint discovery before credentials are configured.
- `tweetclaw` for live X/Twitter workflows after configuration.
- `before_tool_call` approval hook for sensitive, paid, visible, or recurring
  actions.
- `xtrends` command for current trend checks.

If inspection does not show the runtime surfaces, restart the OpenClaw Gateway
and inspect again.

## Credential Boundaries

Keep credentials in OpenClaw plugin config or environment. Do not paste values
into chat or generated files.

Use `XQUIK_API_KEY` for account-backed workflows. If a user only has read-only
payment signing configured, do not attempt writes, DMs, monitors, webhooks, or
media uploads.

Before showing private data, confirm the user owns or is authorized to access
the account.

## Workflow: Scrape Tweets Or Search Replies

Use TweetClaw for latest source material when a user asks for current tweets,
thread replies, conversation evidence, or source packets.

Example:

```text
Task: Search recent replies for this tweet and summarize recurring objections.
Action: Use TweetClaw to search replies with a narrow limit, return source
links and quoted snippets, then summarize only supported claims.
Safety: Do not post, reply, follow, or message anyone.
```

Keep the output grounded:

- Include source tweet URLs or IDs where useful.
- Separate direct evidence from interpretation.
- Redact private or account-scoped fields unless specifically requested.

## Workflow: Export Followers Or Look Up Users

Use this path for audience review, follower export, user lookup, or account
research.

Example:

```text
Task: Export followers for @example into a compact CSV-ready table.
Action: Use a bounded follower export, include user id, handle, display name,
bio, and public counts when available.
Safety: Do not enrich with private data or contact users.
```

Default to small limits. Ask again if the user expands the scope materially.

## Workflow: Media, DMs, Monitors, Webhooks, And Draws

Treat these as higher-sensitivity workflows:

- Media upload or download can expose private or copyrighted content.
- DMs are private account-scoped data.
- Monitors and webhooks create recurring behavior.
- Giveaway draws affect a public outcome.

Example:

```text
Task: Monitor a keyword for 24 hours and send webhook events to the existing
endpoint.
Action: Summarize the keyword, account scope, webhook destination label, event
types, duration, and estimated spend.
Safety: Wait for explicit confirmation before creating the monitor or webhook.
```

## Workflow: Post Or Reply

Never let the agent silently publish. Show the final content first.

Example:

```text
Task: Draft and publish a reply to this tweet.
Action: Draft the reply, list the target tweet, selected account, media, and
estimated spend.
Safety: Wait for the user to say publish, send, or an equally explicit
confirmation before calling TweetClaw.
```

Do not add links, mentions, hashtags, claims, or media that the user did not
request.

## Handoff Pattern For Other Skills

When another skill handles analysis or writing, keep TweetClaw responsible only
for source collection and gated X/Twitter actions.

Example:

```text
Task: Use TweetClaw to collect 20 recent posts about the launch, then hand the
source packet to the writing skill. The writing skill drafts, but TweetClaw
still handles any final post only after explicit confirmation.
```

This keeps drafting, scoring, scheduling, and analytics decisions in the target
skill while TweetClaw provides current source evidence and the approval boundary
for account actions.

## Gotchas

- **Install source drift**: prefer `npm:@xquik/tweetclaw@1.6.31 --pin` for
  reproducible setup.
- **Gateway state**: after install or update, inspect runtime JSON before live
  work.
- **Private data**: account-scoped timelines, bookmarks, notifications, DMs, and
  usage data need ownership confirmation before display.
- **Recurring actions**: monitors and webhooks need a scope, duration, and
  confirmation before creation.
- **Write actions**: posting, replying, deleting, liking, following, DMs, profile
  edits, and uploads need final user approval every time.
