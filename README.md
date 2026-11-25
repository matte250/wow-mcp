# wow-mcp

An MCP server plus a WoW addon that let AI agents show you things inside World of Warcraft
while you play. Built for **WoW: Forever** (Interface 16001, retail client).

Ask your agent "where's a leatherworking trainer?" and within about a second the game:

- marks each place on the world map (numbered raid-icon pins with labels and tooltips, also projected onto the zone and continent maps around it),
- sets the game's own navigation waypoint on the first one (map pin, minimap edge arrow, on-screen marker with distance),
- opens the world map there (after combat, if you're fighting),
- prints the list in chat. Click an entry to navigate to it.

No `/reload` and no alt-tab.

Agents can also ask where you are (`get_player_location`: zone, subzone, coordinates,
faction, race, class, level). So "where's the closest leatherworking trainer?" works:
the agent sends every candidate for your faction with `nearest_first`, the game measures real
distances, puts the waypoint on the nearest one and lists them with distances in yards.

## How data gets into a running game

Addons can't use the network or read files while the game runs. Two client behaviours still
reach the disk on demand (technique from [wow-ai](https://github.com/chelinho139/wow-ai), measured on a live Forever client):

1. `C_AddOns.LoadAddOn()` reads a load-on-demand addon's Lua from disk when it's called.
   The installer creates 300 slot addons (`WowMCP_S001`-`S300`, grouped under WowMCP in the
   addon list). On each update the server writes the full current state once, and every slot's file
   is a hard link to it.
2. `PlaySoundFile()` streams a long sound from disk on every play; a short one it reads once and
   keeps for the rest of the launch, and an empty file returns a handle but never plays. So a file
   that's either 8 seconds of silence or empty is a bit the addon can read again and again: play it,
   and ask `C_Sound.IsPlaying()` a moment later. The server keeps a *frame* of 24 such bits in
   `bell/` (a valid file is a hard link to `bell/on.wav`, so setting a bit writes nothing). A frame
   says there's new data in the slots (the addon then loads one slot, which runs the update), asks
   for the player's state, or carries the `/ai` status line's news.

The same state goes into `WowMCP/Inbox.lua`, which the game reads on login and `/reload`, so
markers survive reloads and restarts.

A frame is 3 bits of type, 16 of payload and a 5-bit CRC, between two markers that carry its
parity: the server sets `lead.wav` first and `seal.wav` last, and the addon reads them the other way
round, so a frame read while the next one is written is read again. Reading costs about 0.1 ms per
file, so the addon reads as little as it can: only `seal.wav`, every 2 seconds while nothing happens
(the old doorbells read 18 files a second, always), and every quarter second for 90 seconds after the
server sent something or the game logged in, while an `/ai` answer is due, and while the auction house
or a mailbox is open. When `seal.wav` flips, it reads the whole frame (26 files, over a frame or two).
It confirms each frame it takes, and the server writes the next one only then. The client only knows
files that were there when it started, so the installer's new files need one full restart.

The other direction uses file opens. A request for the player's state is a frame of the bell (no
slot). The addon collects the answer as a Lua table, serializes
it to JSON and compresses it with zlib (both built into the client). Then it "plays" a sequence of
empty files `out/000.wav`–`out/fff.wav`, where each file name is 12 bits of the message. The client
opens each file on disk. The server watches that folder (`inotify` on Linux, oplocks on Windows) and reads
the sequence back. The addon's confirmation of each frame goes this way too.
Nothing is drawn or heard, and the game doesn't have to be on screen. Sending is paced at about
1.5 ms of frame time per frame: each open costs about 0.1 ms, and the client drops sound starts
beyond about 256 per frame.

Limits: each update of what the game shows (markers, plans, messages, ...) uses one slot, so you get
300 per UI session (`/reload` resets them); requests and the `/ai` status line use none. Updates that
arrive during combat are applied when combat ends. If the game's sound is fully disabled, the bell
can't work, so live updates turn off and new markers show after `/reload`. The addon checks this at
login, and with the server's first frames after it that the bell's files really are read afresh;
it says so in chat if not, and `get_status` passes on that the game doesn't confirm frames.

## Setup

Requires [uv](https://docs.astral.sh/uv/).

```sh
cd server
uv run wow-mcp-install "/path/to/World of Warcraft/_forever_/Interface/AddOns"
claude mcp add --scope user wow \
  -e WOW_MCP_ADDONS_DIR="/path/to/World of Warcraft/_forever_/Interface/AddOns" \
  -- uv run --directory "$PWD" wow-mcp
```

Then **fully quit and restart WoW once**. The game only discovers new addon files at startup.
Re-run the installer after changing the addon code. That only needs a `/reload`, unless it reports new files.

### Windows

The same, in PowerShell (the game on Windows, or on Linux under Wine or Proton: both work):

```powershell
cd server
uv run wow-mcp-install "D:\World of Warcraft\_forever_\Interface\AddOns"
claude mcp add --scope user wow `
  -e "WOW_MCP_ADDONS_DIR=D:\World of Warcraft\_forever_\Interface\AddOns" `
  "--" uv run --directory "$PWD" wow-mcp
```

The quotes around `"--"` matter: PowerShell drops a bare `--` before `claude` sees it.

Windows can't report file opens the way Linux's `inotify` does, so the server holds an oplock on each
`out/` file instead and is told when the game opens one (`server/wow_mcp/opens_windows.py`). One small
background process per game folder does that for every MCP server and the bridge. It starts on demand,
needs no administrator rights, and exits after five minutes without use. The game folder must be on an
NTFS drive.

## Asking from inside the game: `/ai`

Type `/ai <question>` (or `/ask`) in WoW chat, or just type in the **AI** chat tab. The question goes
to `wow-mcp-bridge`, a small background service. It runs Claude Code headless with these tools and
shows the answer in the AI tab, with map markers when useful. Shift-clicked item links work.

The conversation has its own chat tab, so answers don't drown in a city's chat: your question,
a status line like "Thinking… 1:24 · ↓ 3.4k tokens · checking auction prices" (how long it's been,
how many tokens the AI has written so far, and what it is doing), then the answer, with a grey line
under it: how long it took and how many tokens it wrote. With `--agent` there's no token count. The AI may take as long as it needs while it works. If wow-mcp-bridge
doesn't confirm a question within 15 seconds, the line says "No answer from wow-mcp-bridge. Is it
running?"; if it then goes quiet for too long, "The AI seems to have stopped responding." The tab is made the first time you ask and flashes when a new answer
arrives while you're in another one. In the AI tab, plain lines go to the AI; lines starting with `/`,
and replies with R, work as usual. `/mcp aitab both` also shows the conversation in your main chat
window, `/mcp aitab off` only there. If you close or rename the tab, the AI talks in the main window,
and `/mcp aitab` brings the tab back.

**Which model answers:** the AI tab has a picker at its top right: Default (what the bridge was started
with), Fable (the most capable, slowest), Opus, Sonnet (fast and strong) or Haiku (fastest, for simple
lookups). `/ai model` says which one answers; `/ai model sonnet` (or fable, opus, haiku, default) picks
one. The pick is kept per character and goes with each question. Answers are signed with the model,
e.g. [Claude Sonnet], and the conversation carries over when you switch.

**How hard it thinks:** the same picker has a Thinking group: Default (what the bridge was started
with, or Claude Code's own), Low (fastest), Medium, High, Extra high or Max (slowest, deepest).
`/ai thinking` (or `/ai effort`) says which; `/ai thinking high` (or low, medium, xhigh, max, default)
picks one. It's kept per character and goes with each question; answers then name it too, e.g.
[Claude Sonnet · high].

```sh
cd server && uv run wow-mcp-bridge --addons-dir "/path/to/World of Warcraft/_forever_/Interface/AddOns"
```

To keep it running, copy `server/systemd/wow-mcp-bridge.service` to `~/.config/systemd/user/`, fix the
two paths in it, and run `systemctl --user enable --now wow-mcp-bridge`. Its log is at
`journalctl --user -u wow-mcp-bridge -f`. `--model` is the model when you haven't picked one in game (only fable, opus, sonnet and haiku can be picked); `--effort` (low, medium, high, xhigh or max) how hard it thinks when you haven't picked a level; `--timeout` (default 120) stops an answer after that many seconds without any sign of life from Claude Code (thinking, tool calls, writing); `--max-time` (default 1800) stops any answer, as a guard against runaways, and is the only limit for `--agent`, whose output isn't watched; `--agent` changes how it answers (with `--agent`, picks are ignored). Each `/ai` answer costs a live-update slot; its acknowledgement and the status line's news (every second or two) cost none.

On Windows, run the same command in a terminal you leave open while you play. To start it at logon instead,
make a Task Scheduler task that runs `uv` with the arguments
`run --directory <checkout>\server wow-mcp-bridge --addons-dir "<AddOns folder>"`.

It remembers your recent questions (by default the last 8 from the past hour), so follow-ups
like "and the next one?" work, and it keeps every exchange for good in
`~/.local/share/wow-mcp/conversations.jsonl`, which it searches when you refer to an earlier
conversation. It also keeps notes about each character (preferences, projects, plans) in `notes.json`
there, and every question comes with them. `/ai new` starts a fresh conversation; the archive and notes
stay. `--history` and `--history-minutes` change the short-term part (`--history 0` turns it off).
`cd server && uv run wow-mcp-memory import-logs <logs>` adds exchanges from old bridge logs. Only one
bridge can answer for a game at a time; a second one refuses to start. Its log lines start with the time. A Refresh click on a named
visual costs like a question; a refresh on its own costs one slot (`--no-visual-refresh` stops those).

## Tools

Every tool that reads the game also returns the game version, so agents look things up for the right one.

| Area | Tools |
|---|---|
| Map | `show_on_map` (markers + waypoint; `nearest_first` sorts by real distance), `clear_map` (`all_waypoints` also removes yours) |
| Plans | `show_plan` (a checklist window that guides you step by step and ticks steps off itself: items in bags or bank, quests, places, level, skill, recipes; item IDs are checked in the game before a plan is shown; hovering a step shows the models of the NPCs it names; up to ten plans at once, each under a named tab above the window with an icon for its kind: questing, your class, its profession, or general; the x on a tab archives or removes its plan, and plans you removed stop counting), `get_plan_progress`, `clear_plan` (one tab's plan, or all) |
| Goals | `set_goals` (background goals next to the plan that track themselves and point out chances: zones and areas, a tooltip line on mobs, vendors and the auction house selling the item; a plan step can wait for one), `get_goals`, `clear_goals` |
| Spells and talents | `get_spells` (the spellbook as the game groups it: General, the class's tabs, professions, the pet's; spell IDs, ranks with the lower ranks known, passive, cooldown left; spells it lists as not learned yet, with their level), `get_talents` (each tree with its points; every talent's rank / max, tier, the points its tier needs, the talents it requires and whether a point can go in; unspent points, primary tree and role), `get_spell_details` (any spell's tooltip, cost, cast time, range, cooldown and description from the game; for a talent, what its current, next and max rank do) |
| Gear | `find_upgrades` (the best upgrades per slot this character can use, from the auction house's last full scan, quest rewards in the log and vendors seen: stats, required level, where to get it and what it costs, and the score change; random-suffix items priced per suffix; `item_ids` for "is X an upgrade"; auction prices brought up to date from the online snapshot when it's newer) |
| Auction house | `get_auction_prices` (online from Blizzard's API when set up: a snapshot of your auction house at most about an hour old, plus the game's own price when that's newer; otherwise the game's full scan or a search, with its age; `history` adds the usual price (7-day median) and price history; an item that's gone says when it was last listed and at what; an item never listed in all the history is flagged, since usually it can't be traded, and for items asked about the game says what it binds to), `watch_auction_prices` (puts items on the priority list checked at every visit), `get_my_auctions` (your own listings as of your last auction house visit, with whether others list them cheaper; what sold, expired or was cancelled in the last 7 days, from the game's notices wherever you are and the mail; money in listings and sale money in the mail), `get_auction_history` (your own sales with the money after the cut, expiries, cancellations, auctions won and listings, newest first with totals per item; kept for good in `~/.local/share/wow-mcp/auction-history.jsonl` from its first use, past the game's 7 days; with vendor and auction prices, the AI works out which flips work) |
| Routes | `show_route` (numbered stops, lines, navigator arrow; a plan's current step uses the same navigator), `clear_route` |
| Areas | `highlight_areas` (shaded circles, e.g. where a mob or herb is), `clear_areas` |
| Glow in the game's windows | `highlight_in_ui` (items, spells or UI frames glow like the game's proc glow until cleared: an item wherever it shows up, in bags and bank, at a vendor, in loot, quest rewards, the character frame, a trainer's recipes and on action bars, and in BetterBags' bags when that addon is installed; a spell, any rank, at a trainer, in the spellbook and on action bars; a frame by its global name; green, red, gold, blue or purple; hovering a glowing thing with the mouse stops that mark glowing until the AI sends new ones; `/mcp glow off` hides it all, `/mcp glow on` shows it all again), `clear_ui_highlights` |
| Where and who | `get_player_location` (zone, coordinates, faction, race, class, level) |
| Character | `get_character_stats` (money, XP, rested, hearthstone, /played), `get_reputations` |
| Professions | `get_professions` (skill levels), `get_known_recipes` (cached when you open a profession, plus recipes you learn as you learn them; each recipe's `item_id` is what it makes), `get_vendor_items` (vendors you've visited, with what each item binds to) |
| Items | `get_inventory` (bags, equipment with durability and stats, `include_bank` for the bank as last seen, `include_mail` for the mailbox as last seen: attachments, money, COD, expiry, auction house sales and the game's new-mail notice), `get_item_details` (stats and tooltip text of any item, read from the game, and what it binds to: whether it can be auctioned), `set_item_notes` / `clear_item_notes` (a line on item tooltips) |
| Quests | `get_quest_status` (done / in log / ready, for given quest IDs), `get_quest_log` (objective progress, and rewards: the XP this character gets, money and items, read from the game) |
| Travel | `get_flight_paths` (known flight masters) |
| Telling you things | `show_message` (chat or center screen), `set_reminder` / `list_reminders` / `cancel_reminder` (by time or place) |
| Memory | `search_conversations` (every earlier /ai conversation, kept for good: all words in any case, items by name or ID, by days or date; newest first, with how long ago), `remember` / `forget_note` / `list_notes` (lasting notes about each character, in every /ai prompt) |
| Visuals | `visualize` (a window of its own with a title and blocks: tables that sort by a click on a header and scroll, lists of things with values, short texts; items with their icon and tooltip, money with coin icons, gains green and losses red; the last 5 to flip back through; with a `name` it stays under a tab of its own until removed and the same name updates it in place, e.g. an auction tracker or flip list; `refresh` says how to rebuild it from live data, which the window's Refresh button runs through wow-mcp-bridge; `refresh_minutes` (at least 15) refreshes it on its own while the game runs; a named one is automatic, rebuilt freely from live data like Flip results or My auctions, or curated: it shows one of your lists, every entry, and only you decide what's on it; either way its columns and blocks stay as they were made, and refreshes change only the data in them, until you ask for a different layout), `list_visuals`, `remove_visual`, `clear_visuals` (the temporary ones; `include_named` also the named ones) |
| Lists | `get_lists`, `get_list`, `update_list`, `delete_list` (your own lists per character, kept for good in `~/.local/share/wow-mcp/lists.json`: items or anything else, each with your note on it and when and why it was added, e.g. 'Good flips' or a shopping list; the AI changes one only when you ask, and suggests additions for you to approve instead of making them; nothing is dropped because it's bad right now) |
| Shopping lists | `set_shopping_list` (a list of things to buy: item, how many, the most to pay for one, and whether it comes from the auction house or a vendor; the same name again changes the list, and item IDs are checked against the game's own names first), `get_shopping_lists` (the lists, with how many of each item you've bought), `delete_shopping_lists`. You buy with the Buy button of the Shopping window in game, never the AI: see below |
| Questing (Questie) | Offered when you have the [Questie](https://github.com/Questie/Questie) addon installed for this game version; they read its database from disk. `find_npc` (by name, title, role such as trainer or flight master, faction, zone), `find_object` (herbs, chests, quest objects), `find_item` (who drops or sells an item, what it's found in, which quests reward it), `find_quest` (who starts and ends it, objectives and where their mobs and objects are, prerequisites), `find_available_quests` (quests you can pick up in your zone now, closest first: your level, race, class and finished quests are checked in game), `get_quest_log_locations` (where each quest in your log is done, as areas for `highlight_areas`, and where to turn in the finished ones). Zone-map coordinates and map IDs for `show_on_map`. Without Questie these tools aren't offered and your AI looks places up on the web as before |
| Diagnostics | `get_status` (is the addon up to date, live updates, slots left; says when to /reload or reinstall) |

At the auction house the addon takes a full scan when you click **Full scan** under the window (or type
`/mcp prices scan`), never by itself: the game allows one every 15 minutes, so you choose when. It's
read a little per frame: a price for every item listed, kept per realm, also once it's gone.
A priority list of up to 100 items (what your goals, plan and AI track, then what you could sell from
your bags and bank) also gets the cheapest price points. At every visit, when an item's last price (full
scan or search) is over 10 minutes old, or 2 hours for what's only there from your bags and bank, it's
searched, one at a time, each as soon as the game can take it, at most 80 auction house messages a minute
counting yours, and only on the Browse view, so it never changes what you see. It also reads your own auctions
once a visit and after you post or cancel, only on the Browse view (when you open the Auctions tab,
Blizzard's own list is read too), and notes sales and expiries from the game's notices wherever you are.

While the auction house is open, a small panel under its window shows what's going on: the full scan
(waiting for the game, reading it, how many items), the searches (e.g. `watched 5/8 · bags 7/32`, the
item being checked, about how long is left), why they're paused (you're looking at an item or selling),
and the upgrade finder's progress. Hover it for what's still to check, in order. It says "Prices up to
date" for a moment, then fades out. The Full scan button beside it stays: greyed out while a scan is
under way and until the game allows the next one, which its label counts down to (`Full scan in 9 min`).

Shopping lists show in a Shopping window of their own, which comes up at a vendor that sells something
on a list and at the auction house (`/mcp shop` shows it anywhere). Nothing is ever bought by itself: only
its Buy button buys, when you click it. At a vendor one click buys everything on your lists that the vendor
sells, as far as your money and the vendor's stock go. At the auction house each click buys one thing,
because the game takes one purchase per click: the button says what the click buys and for how much (`Buy
40 Medium Hide · 18s 70c`), cheapest first and never over the list's price limit, then moves on to the
next. If a price went up between the look and your click, nothing is bought and the button shows the new
price. What you buy is counted per item, and a list removes itself once everything on it is bought.

The full scan also keeps, for gear with random suffixes ("of the Bear"), the cheapest price of each
suffix. Upgrades are searched in game, a little per frame: the slot and armor or weapon type of every
item from the scans, quest rewards and vendors seen, then level, stats and price, then the tooltip for
what this character can use. Stat weights are leveling defaults for the class and talent
specialization unless the agent passes its own.

The mailbox can only be read at a mailbox, so the addon saves it per character whenever one is open,
like the bank. Agents count mail items as yours (to collect), point out mail that's about to expire,
and away from a mailbox still see "new mail from the Auction House".

Zone names are resolved in game against the client's own map list, so the agent doesn't need
uiMapIDs. Unknown zones are reported in your chat.

Items in anything an agent shows in game (plans, messages, routes, areas, reminders, map labels,
item notes, `/ai` answers) appear with their icon and the game's own name in quality colour.
Agents write `{item:2318}` or `{item:2318:Light Leather}`; in chat it's a real item link you can
click or shift-click. Quests work the same way: `{quest:1053}` or `{quest:1053:In the Name of the
Light}` appears as the game's own name for the quest, and in chat as a quest link you can click.
So do spells, talents and recipes: `{spell:133}` or `{spell:133:Fireball}` appears with the spell's
icon and name, and in chat as a spell link.

The agent is told which game version you're on, so it looks up the right data. That's e.g.
"World of Warcraft: Forever 1.60.1 (build 70862, EU region, enUS client)", worked out at startup
from the install's `.build.info` and the running WoW processes. It's also told which sites cover
that version. If you're running a different WoW client than the one the addon is installed for,
the tools say so instead of failing silently.

## Online auction prices (optional)

Blizzard's API has had Forever's auction houses since 2026-11-06. Create a client at
https://develop.battle.net/access/clients and put its ID and secret in
`~/.config/wow-mcp/battlenet.env` (chmod 600):

```
BATTLENET_CLIENT_ID=...
BATTLENET_CLIENT_SECRET=...
```

`get_auction_prices` then answers from a snapshot of your auction house that's at most about an hour
old, even if you haven't been there lately, and keeps price history. The API has no realms, only 15
houses per region (five each called Alliance, Horde and Blackwater Auction House). wow-mcp works out
which one is yours by comparing them with the prices your game saw; `BATTLENET_AUCTION_HOUSE=<id>` in
the same file sets it instead. Every snapshot is kept in `~/.cache/wow-mcp/auctions.sqlite3` (about
0.7 MB an hour). `wow-mcp-bridge` fetches each new one in the background; `--no-auction-refresh` turns
that off. `cd server && uv run wow-mcp-auctions status` shows the house and how sure the match is, the
latest snapshot and how much history there is; `houses`, `refresh` and `match` do what they say.

Each new snapshot also goes into the game (about 100 KB: every item's cheapest price and how many are
listed, and the last price of what isn't listed any more), for the auction prices on item tooltips below.

## Auction prices on item tooltips

Every item's tooltip (bags, bank, loot, vendors, chat links, the auction house itself) has a line like
`Auction (55 listed)  1s 50c`: the cheapest buyout for one, and how many are listed. A stack in your
bags adds what all of it comes to. The price is the newer of two: what your game saw at the auction
house (its last full scan, or a search) and the online snapshot above, so with Blizzard's API set up
it's at most about an hour old wherever you are, and without it it's as of your last visit. A price
more than two hours old says how old it is. An item that isn't listed now shows the last price it had
and when, in grey; one never seen for sale has no line. Gear with a random suffix ("of the Bear") shows
its own suffix's price where a full scan kept it (`this suffix`), else the cheapest of any (`any
suffix`): the online snapshot numbers suffixes differently from the game. `/mcp prices tooltip off`
turns the lines off.

## In game

| Command | Does |
|---|---|
| `/ai <question>`, `/ask <question>` | Ask your AI (needs `wow-mcp-bridge` running); or just type in the AI chat tab |
| `/ai model [default, fable, opus, sonnet, haiku]` | Which Claude model answers your `/ai` questions (kept per character); the AI tab has a picker for it too |
| `/ai thinking [default, low, medium, high, xhigh, max]` (or `/ai effort`) | How hard the AI thinks before answering (kept per character); the AI tab's picker has it too |
| `/mcp visuals <name>`, `recent`, `refresh [<name>]`, `remove <name>` | The tables and lists your AI keeps, each under a tab at the window's top: one click switches, a dot marks one that changed while you looked at another; Refresh has your AI rebuild one; the x on a tab asks before removing it |
| `/mcp visuals [show, hide, minimize, clear, <n>]` (or `/mcp table`) | The window of tables and lists from your AI. Click a header to sort (right-click: as it came); the wheel scrolls; drag the corner to resize; the minus by the close button minimizes it to its title, where it stays until you click the plus or ask your AI for something new |
| `/mcp aitab [on, both, off]` | Where the AI conversation shows: its own chat tab (default), the tab and the main window, or only the main window; brings a closed tab back |
| `/ai new` | Start a fresh conversation with your AI |
| `/mcp` | List the current markers |
| `/mcp show`, `/mcp <n>`, `/mcp remove <n>`, `/mcp clear` | Open the map on them, navigate to marker n, remove marker n (or right-click or shift-click its pin on the map), hide them |
| `/mcp plan [show, hide, next, prev, <n>, reset, clear]` | The plan window. Click a step to make it current; right-click it or click its box to tick or un-tick it; the wheel scrolls; − collapses; hovering a step shows the models of its NPCs |
| `/mcp plan [tabs, tab <n or name>, name <text>]` | Several plans: list their tabs, show another (or click its tab), name the tab of the one showing. Only the plan showing guides you and ticks itself off; the others catch up when you open them |
| `/mcp plan [archive, archived, restore <n or name>]` | Put the plan showing away with its progress, list the archived ones, bring one back. The x on a tab asks: archive or remove; the box at the end of the tabs lists the archive (click one to bring it back, right-click to remove it) |
| `/mcp plan size <width> [steps]`, `/mcp plan size reset` | The plan window's width and how many steps it shows at once; or drag its bottom right corner |
| `/mcp goals [show, hide, mute <n>, unmute <n>, clear [<n>, all]]` | The goals list (docks under the plan window): right-click a goal to mute it; − collapses; `clear` removes the done ones |
| `/mcp shop [show, hide, remove <n or name>]` | Your AI's shopping lists: list them and show the Shopping window (its Buy button buys at a vendor or the auction house, only when you click it), hide it, remove a list |
| `/mcp prices [panel on, off]` | Auction prices your AI has: the last full scan, the priority list, searches left; at the auction house, look the list up again. `panel off` hides the status panel and the Full scan button under the auction house window (on by default) |
| `/mcp prices scan` | At the auction house: take a full scan now, like the Full scan button (the game allows one every 15 minutes) |
| `/mcp prices tooltip [on, off]` | The auction price on item tooltips (on by default); without on or off, says whether they're on and how old the online snapshot is |
| `/mcp route [show, next, prev, <n>, stop]` | The route and its navigator (right-click the navigator for the next stop) |
| `/mcp areas [show, clear]` | The highlighted areas (right-click or shift-click a circle on the map to remove it) |
| `/mcp messages` | Repeat the last messages from your AI |
| `/mcp reminders` | Reminders waiting to fire |
| `/mcp status` | Live-update status and slots left |

## Development

```sh
cd server && uv run pytest
```

Layout: one file per feature on each side, plugged into small registries.

- `addon/WowMCP/`: `Core.lua` (live channel, registries, `/mcp`, item tokens in AI text), `Requests.lua` (what the server
  can ask for), `Stream.lua` (sending to the server), then one file per feature (`Map.lua`,
  `Player.lua`, `Quests.lua`, ...).
- `server/wow_mcp/`: `app.py` (shared helpers), `item_text.py` (the item markup, shared by the tools and the bridge), `tools/` (one module per feature, picked up
  automatically), `transport.py` / `stream.py` (the two directions; `bell.py` is the format of the bell's frames, `opens_windows.py` is how Windows sees file opens, `locking.py` the file locks of both systems), `battlenet.py` (Blizzard's API), `memory.py` (the /ai conversation archive and notes, `wow-mcp-memory`), `online_auctions.py` (online prices: snapshots, history, house matching, `wow-mcp-auctions`), `game.py`, `install.py`.
- `server/tests/`: `stub/client.lua` runs the addon in Lua, with game APIs in `stub/apis/` (one file
  per area). There's one `test_<feature>.py` per feature, and `conftest.py` has the fixtures
  (`run_client` for scripted sessions, `live_game` for end-to-end runs against the real tools).

`docs/PLAN.md` describes the contracts and the planned features.
