# UX flows — one team across the web, Discord and Slack (30/11)

Decision: DECISIONS.md, 30/11. Code: MULCA branch `group17/one-team-channels`,
MUCA-Server branch `group17/one-team-channels`.

**Promise to the user.** Your group keeps talking where it already talks.
Whoever writes on the web, on Discord or on Slack, everyone sees the same
conversation, each message under the name and face of the person who wrote it.
You are yourself everywhere, so your tasks and Cadence's questions follow you.

**What it is not.** Not a second chat to keep in sync by hand, not a thread
per problem (rejected 30/11: an endless side chat stops Cadence from closing
questions), not a bot that speaks for everyone.

## Before → after

| Moment | Before (27/11) | After |
|---|---|---|
| A web message seen on Discord | Cadence's bot posts `**Ada** · Web: text` | `Ada Rossi · web` posts it, with Ada's picture (webhook) |
| Same on Slack | Cadence posts the line | `Ada Rossi · web` with picture (`chat:write.customize`) |
| Being the same person | Ask a 6-letter code on the web, type `/coordinator me CODE` in the channel within 15 min | **Connect Discord** on the web profile, one click on Discord's page; done for every space, also later ones |
| Two people called Luca | "Luca (Web)", "Luca (Discord)" (could be the same person) | Once connected they are one member; two different Luca keep distinct names (names.py) |
| What Cadence reads | not said in the channel | Said in the greeting and in the link answer: only linked channels, never DMs, how to stop it |

## Flow 1 — the group adds Cadence (whoever manages the server/workspace)

| Step | Sees | Does | Gets | If it fails |
|---|---|---|---|---|
| 1 | Console → **Connect Slack or Discord** | picks Discord or Slack, **Add Cadence to …** | the platform's own "add app" page | button hidden when the server has no keys: "not turned on for this Cadence server yet" |
| 2 | Discord: server picker + permissions (incl. Manage Webhooks) | Authorize | Cadence greets the server: 3 steps, what it reads | without Manage Webhooks everything works, copies stay one line |
| 3 | the dialog's link | **Copy link**, paste in the group's channel | "Linked to the web space: one conversation…" | a wrong link is explained, nothing linked (existing) |

## Flow 2 — each member: "you here = you there"

| Step | Sees | Does | Gets | If it fails |
|---|---|---|---|---|
| 1 | Home → **My profile** → *You on Discord and Slack* (also in the Connect dialog, for the platform picked) | **Connect Discord** | Discord's consent page: only name and picture (`identify`) | "Not available on this Cadence server yet" when the server lacks the secret |
| 2 | consent page | Authorize | back on the home, profile open: "Discord connected: you are yourself there too." and the pair *your initials = your Discord picture* | Cancel → "Nothing was connected"; after 10 min → "Press Connect again"; platform error → "Try again in a minute" |
| 3 | — | — | every space of the person learns it (`account` command); in the channel your messages and tasks are yours | best effort; the next join or connect sends it again |
| later | the same row | **Disconnect** | "Discord disconnected." everywhere | — |

A guest of a space (no web account) keeps the personal code, folded under
"Be yourself there: your personal code".

## Flow 3 — talking from everywhere

1. Sara writes on the web. Discord shows `Sara Neri · web` with her picture;
   Slack the same. Luca answers on Discord: the web shows it with the Discord
   badge, Slack as `Luca · Discord`.
2. Cadence reads every linked channel (existing). A card appears in every
   channel; a click anywhere closes it everywhere (existing).
3. A copy is never copied back (Discord: the webhook's id is ignored;
   Slack: bot messages are ignored).

## Acceptance tests

| Id | Check | Where |
|---|---|---|
| U1 | A web message shows on Discord under "Name · web" with a picture, not as Cadence | `tests/test_mirror_look.py` (fake), LIVE L-W1 |
| U2 | Without Manage Webhooks / customize: the old line, once per channel, no error loop | `test_mirror_look.py` |
| U3 | Connect Discord: state signed, 10 minutes, bound to the person and platform | `test_linked_accounts.py`, `test_identity_routes.py` |
| U4 | After connecting, a task taken on Discord is the web member's | MUCA `test_coordinator_links.py::test_an_account_linked_on_the_web_is_the_same_member_on_discord` |
| U5 | One account, one person; disconnect only by its owner | both suites |
| U6 | Guest: no panel, personal code still works | `LinkedAccountsPanel.test.tsx`, existing `me` tests |
| U7 | Keyboard: every action is a button; result announced (`role=status/alert`) | `LinkedAccountsPanel.test.tsx`; axe NOT RUN |

## Live checklist (needs the real keys: NOT RUN on 30/11)

1. Render: `DISCORD_CLIENT_SECRET`; Discord portal OAuth2 redirect
   `https://cadence-coordinator.onrender.com/api/me/accounts/discord/callback`.
2. Slack app: add `chat:write.customize`, user scopes `openid profile`, the
   redirect `…/api/me/accounts/slack/callback`; reinstall in the test workspace.
3. Discord: re-authorize the bot with the new button (Manage Webhooks).
4. `python -m mulca_discord.brand --apply` (bot name, picture, description).
5. Two browsers + Discord + Slack on one space: run U1, U4, U5 by hand and
   `python run_live_tests.py` with `CADENCE_LIVE_MODEL=1` (Azure).
