"""Auction house prices (Auction.lua, the auction ping in Goals.lua, tools/auction.py).

The stub auction house (stub/apis/auction.lua) answers each search half a second later, one message at a time,
keeps what Blizzard's window shows, and sends a full scan (ReplicateItems) two seconds after it's asked for, at most
once per 15 minutes. The addon only asks for one when the player clicks its Full scan button under the window
(WowMCPAuctionScanButton; client.ClickFullScan). Listed: Medium Hide (4232) 30 at 45c, 12 at 52c (2 of them the player's), 40 at 60c; Salt (4289)
200 at 38c; Light Leather (2318) 80 at 30c; Gray Dye (4340) 3 at 2s 10c; no Fine Thread (2321); Light Hide (783) 5 at
20c; and Toughened Leather Gloves (4253) as single auctions: 1g 20s, 95s (bid 40s), a bid-only one and the player's
own at 80s. The player has 10 Light Leather in the bank, none in their bags. What they could sell from their bags
(stub/apis/inventory.lua), most valuable first: Raider's Legguards (9789), 7 Linen Cloth (2589), 2 Ruined Pelts
(4865), 5 Refreshing Spring Water (159).

The status panel under the window (WowMCPAuctionPanel) is read as text, without colours and icons, like the chat.
"""

import asyncio
import json
import sys
import time
import zlib
from datetime import datetime, timezone

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from wow_mcp import bridge, kinds, online_auctions, server
from wow_mcp.tools import auction, items
from wow_mcp.transport import Transport

PUBLISH_SCRIPT = """
import asyncio, json, sys
from wow_mcp import game
from wow_mcp.tools import auction, goals, plans
game.running_folders = lambda proc=None: set()  # the stub game waits for this script: it can't check item IDs
args = json.loads(sys.argv[1])
if "goals" in args:
    goals.set_goals([goals.Goal(**g) for g in args["goals"]])
elif "plan" in args:
    asyncio.run(plans.show_plan(args["plan"]["title"], [plans.Step(**s) for s in args["plan"]["steps"]]))
elif "watch" in args:
    auction.watch_auction_prices(args["watch"], replace=args.get("replace", False))
"""


def lua_json(value):
    return json.dumps(value).replace("'", "\\u0027")


GOALS = {"goals": [
    {"id": "medium-hide", "title": "6 Medium Hide", "target": {"have": 4232, "count": 6, "name": "Medium Hide"}},
    {"id": "salt", "title": "3 Salt", "target": {"have": 4289, "count": 3, "name": "Salt"}},
]}
PLAN = {"plan": {"title": "Dark Leather Belts", "steps": [
    {"text": "Get 2 Fine Thread", "conditions": [{"have": 2321, "count": 2, "name": "Fine Thread"}]},
    {"text": "Get 10 Light Leather", "conditions": [{"have": 2318, "count": 10}]},
    {"text": "Goal: 6 Medium Hide", "conditions": [{"goal": "medium-hide"}]},
]}}
WATCH = {"watch": [4253, 4340]}
# Everything on the priority list, in the order it's searched when nothing has a price yet; AI: what the AI tracks.
ALL = "4232,4289,2321,2318,4253,4340,9789,2589,4865,159"
AI = "4232,4289,2321,2318,4253,4340"

PRELUDE = (
    f"local GOALS, PLAN, WATCH, ALL, AI = [[{lua_json(GOALS)}]], [[{lua_json(PLAN)}]], [[{lua_json(WATCH)}]], '{ALL}', "
    f"'{AI}'\n"
    + r"""
    -- Text as read: no colours, icons or link codes (Core.lua renders {item:...} as icon plus link).
    local function plain(text)
        return (tostring(text or ""):gsub("|c%x%x%x%x%x%x%x%x", ""):gsub("|r", ""):gsub("|T%d+:0|t ", "")
            :gsub("|Hitem:[^|]*|h%[(.-)%]|h", "%1"))
    end
    local function chat() return plain(table.concat(client.chat, "\n")) end
    local function has(text) return chat():find(text, 1, true) ~= nil end
    local function searched() return table.concat(client.AddonSearches(), ",") end
    local function noErrors() assert(not has("error"), chat()) end
    local function realm() return WowMCPDB.auction.Firemaw end
    local function prices() return realm().items end
    -- The watch list's times are the server's clock; the game's runs a minute ahead here, so the goals' and the
    -- plan's items (refreshed at each visit) are the newest on the priority list, as they would be.
    client.epoch = client.epoch + 60
    -- The addon asked for a full scan five minutes ago, and its results never came: it won't ask again yet.
    local function scannedRecently() WowMCPDB.auctionScan = { asked = time() - 300 } end
    -- Everything the AI wants priced: two goals, two plan items, two watched items.
    local function setUp()
        local ns = client.LoadAddon()
        client.Wait()
        client.Publish(GOALS)
        client.Wait(4)
        client.Publish(PLAN)
        client.Wait(4)
        client.Publish(WATCH)
        client.Wait(4)
        return ns
    end
    -- The Full scan button under the window: its label, and whether it can be clicked.
    local function button() return WowMCPAuctionScanButton end
    local function scanButton()
        local b = button()
        return b and b:IsShown() and b:GetText() or nil, b ~= nil and b:IsShown() and b:IsEnabled()
    end
    -- The player opens the auction house and clicks Full scan, before the addon's first search can go out.
    local function openAndScan()
        client.OpenAuctionHouse()
        client.Tick()
        client.ClickFullScan()
    end
    -- Waits until the addon has read a full scan (and stored it), up to a few minutes.
    local function untilScanned(n)
        for _ = 1, 600 do
            if WowMCPDB.auction and realm().current == n then return end
            client.Tick()
        end
        error("no full scan " .. n)
    end
"""
)


@pytest.fixture
def game(addons, run_client, tmp_path, monkeypatch):
    script = tmp_path / "publish_auction.py"
    script.write_text(PUBLISH_SCRIPT)
    monkeypatch.setenv("WOWMCP_PUBLISH", f"{sys.executable} {script}")
    return lambda lua: run_client(PRELUDE + lua)


def test_full_scan_covers_everything_and_leaves_the_players_view_alone(game):
    game(r"""
        local ns = setUp()
        client.ah.favorites = { 783 }
        client.ah.missingInfo = { [4253] = true } -- the client hasn't loaded the gloves yet
        openAndScan()
        client.Wait(20)

        -- The full scan the player asked for, sent on the Browse view once the window's favourites search was
        -- answered; it covered every item, so nothing was searched.
        local scans = client.AddonScans()
        assert(#scans == 1 and scans[1].mode == "Buy" and scans[1].at >= 1, #scans)
        assert(searched() == "", searched())
        -- Every item listed: the cheapest buyout per item, how many and in how many auctions, as of scan 1; the
        -- player's own left out. The gloves were read before their data loaded.
        local r = realm()
        assert(r.current == 1 and #r.scans == 1 and r.scans[1].items == 6 and r.scans[1].zone == "Durotar")
        assert(r.scan[4232] == "45,80,3,1" and r.scan[4253] == "9500,3,3,1" and r.scan[783] == "20,5,1,1", r.scan[4253])
        assert(r.scan[2321] == nil)
        -- The priority items' cheapest price points come from the scan too, as a search would have had them.
        local hides, gloves = prices()[4232], prices()[4253]
        assert(hides.src == "scan" and hides.price == 45 and hides.listed == 80 and hides.n == 3 and #hides.tiers == 3)
        assert(hides.tiers[2].price == 52 and hides.tiers[2].count == 10 and hides.name == "Medium Hide")
        assert(gloves.price == 9500 and gloves.bidOnly == 1 and gloves.tiers[1].price == 9500 and gloves.tiers[2].price == 12000)
        assert(hides.at == r.scans[1].at and hides.zone == "Durotar" and hides.faction == "Alliance")
        -- Light Hide isn't a priority item: just the scan's entry. Fine Thread: none listed at the scan.
        assert(prices()[783] == nil)
        local light, thread = ns.Auction.Price(783), ns.Auction.Price(2321)
        assert(light.price == 20 and light.listed == 5 and light.src == "scan" and not light.tiers)
        assert(thread.price == nil and thread.listed == 0 and thread.src == "scan" and thread.at == r.scans[1].at)

        -- What the goals and the plan need is pointed out, with what buying it costs.
        assert(has("2 of your goal items are listed here: Medium Hide 80 listed from 45c, 6 for 2s 70c; "
            .. "Salt 200 listed from 38c, 3 for 1s 14c."), chat())
        assert(has("For your plan: Light Leather 80 listed from 30c, 10 for 3s."), chat())
        assert(has("Noted the auction prices of 6 items for your AI (a full scan of the auction house)."), chat())

        -- The window: its Browse view still lists the favourites; nothing reached another view. The scan's event
        -- came again once the gloves loaded: read again into the same scan.
        local browse = AuctionHouseFrame.browse
        assert(#browse == 1 and browse[1].itemKey.itemID == 783 and #client.ah.disturbed == 0)
        assert(client.ah.replicate.reads == 2 * 12 and #r.scans == 1 and r.scans[1].items == 6, client.ah.replicate.reads)
        noErrors()
    """)


def test_searches_leave_the_players_view_alone(game):
    game(r"""
        setUp()
        client.ah.favorites = { 783 }
        client.ah.replicate.at = time() - 300 -- another addon took the account's full scan five minutes ago
        openAndScan()
        client.Wait(60)

        -- The full scan was asked for, on the Browse view, but the game didn't send it. So one search per item: the
        -- goals', the plan's, the watch list, then what the player could sell from their bags (not the Hearthstone,
        -- the quest item or the arrows); one at a time, all on the Browse view, none sent while another message was
        -- out (the window's favourites search).
        local scans = client.AddonScans()
        assert(#scans == 1 and scans[1].mode == "Buy" and client.ah.replicate.refused == 1)
        assert(searched() == ALL, searched())
        for _, s in ipairs(client.ah.searches) do
            if s.by == "addon" then assert(s.mode == "Buy" and not s.queued, s.item) end
        end
        -- Item searches use the window's own sorts, so its later refresh of one looks the same.
        assert(client.ah.searches[5].item == 4253 and client.ah.searches[5].sorts.mark == "window")
        -- The Browse view still lists the player's favourites; nothing reached another view.
        local browse = AuctionHouseFrame.browse
        assert(#browse == 1 and browse[1].itemKey.itemID == 783 and #client.ah.disturbed == 0)

        -- Cached for this realm: the player's own auctions left out.
        local hides, gloves, thread = prices()[4232], prices()[4253], prices()[2321]
        assert(hides.price == 45 and hides.listed == 80 and hides.commodity and #hides.tiers == 3, hides.listed)
        assert(hides.tiers[2].price == 52 and hides.tiers[2].count == 10 and hides.name == "Medium Hide")
        assert(hides.zone == "Durotar" and hides.faction == "Alliance" and time() - hides.at < 30 and hides.src == "search")
        assert(gloves.price == 9500 and gloves.listed == 3 and gloves.n == 3 and gloves.bidOnly == 1 and not gloves.commodity)
        assert(gloves.tiers[1].price == 9500 and gloves.tiers[2].price == 12000 and #gloves.tiers == 2)
        assert(thread.price == nil and thread.listed == 0)

        -- What the goals and the plan need is pointed out, with what buying it costs.
        assert(has("2 of your goal items are listed here: Medium Hide 80 listed from 45c, 6 for 2s 70c; "
            .. "Salt 200 listed from 38c, 3 for 1s 14c."), chat())
        assert(has("For your plan: Light Leather 80 listed from 30c, 10 for 3s."), chat())
        assert(has("Noted the auction prices of 10 items for your AI."))
        noErrors()
    """)


def test_searches_follow_the_answers_not_the_ticker(game):
    """Each search goes out as soon as the one before is answered (or the channel is free), not at the addon's next
    half-second tick: with the ticker stopped once the first search is out, the rest still follow."""
    game(r"""
        setUp()
        scannedRecently()
        client.OpenAuctionHouse()
        for _ = 1, 20 do
            if #client.AddonSearches() > 0 then break end
            client.Tick()
        end
        assert(#client.AddonSearches() == 1, #client.AddonSearches())
        local tickers = client.tickers
        client.tickers = {}
        client.Wait(30)
        client.tickers = tickers
        assert(searched() == ALL, searched())
        for _, s in ipairs(client.ah.searches) do
            if s.by == "addon" then assert(s.mode == "Buy" and not s.queued, s.item) end
        end
        noErrors()
    """)


def test_the_bags_items_are_looked_up_less_often(game):
    """What the AI tracks is searched again once its price is 10 minutes old; what's on the list only from the bags
    and bank, once it's 2 hours old. /mcp prices still looks up everything."""
    game(r"""
        setUp()
        scannedRecently()
        local function sorted(list)
            local t = {}
            for id in list:gmatch("%d+") do t[#t + 1] = tonumber(id) end
            table.sort(t)
            return table.concat(t, ",")
        end
        local function priced(list, ago)
            for id in list:gmatch("%d+") do
                realm().items[tonumber(id)] = { price = 100, listed = 1, n = 1, at = time() - ago, src = "search" }
            end
        end
        -- Everything was searched half an hour ago: only the AI's items again.
        priced(ALL, 30 * 60)
        client.OpenAuctionHouse()
        client.Wait(30)
        assert(searched() == AI, searched())
        client.CloseAuctionHouse()

        -- Three hours on (with no full scan allowed again): the bags' too, the stalest first.
        client.epoch = client.epoch + 3 * 60 * 60
        scannedRecently()
        client.OpenAuctionHouse()
        client.Wait(40)
        local now = searched():sub(#AI + 2)
        local bags, rest = now:match("^(%d+,%d+,%d+,%d+),(.*)$")
        assert(sorted(bags) == sorted(ALL:sub(#AI + 2)) and rest == AI, now)

        -- Asked for: all of it, fresh or not.
        local before = #client.AddonSearches()
        SlashCmdList.WOWMCP("prices")
        client.Wait(40)
        assert(#client.AddonSearches() - before == 10 and sorted(searched():sub(-#ALL)) == sorted(ALL), searched())
        noErrors()
    """)


def test_auctions_that_are_alike_share_a_row_of_a_search(game):
    """As seen in game: five bags at 4g 81s each came as one search result with quantity 5 and that buyout, and were
    read as five at 96s 20c. A result's buyout is what one item costs; its quantity is how many auctions it stands
    for. The full scan, which has every auction by itself, says the same."""
    bags = r"""
        client.ah.listings[4253] = { results = {
            { buyout = 48100, quantity = 5 }, { buyout = 47776, quantity = 2 }, { buyout = 25576, quantity = 1 },
            { bid = 3000, quantity = 2 }, { buyout = 25000, quantity = 1, own = true } } }
    """
    game(bags + r"""
        setUp()
        client.OpenAuctionHouse() -- no full scan asked for: the priority items are searched
        client.Wait(60)
        local found = prices()[4253]
        assert(found.src == "search" and found.price == 25576 and found.listed == 10 and found.n == 10, found.price)
        assert(found.bidOnly == 2 and #found.tiers == 3)
        assert(found.tiers[1].price == 25576 and found.tiers[1].count == 1)
        assert(found.tiers[2].price == 47776 and found.tiers[2].count == 2)
        assert(found.tiers[3].price == 48100 and found.tiers[3].count == 5)
        noErrors()
    """)
    game(bags + r"""
        setUp()
        openAndScan()
        untilScanned(1)
        assert(realm().scan[4253] == "25576,10,10,1", realm().scan[4253])
        local found = prices()[4253]
        assert(found.src == "scan" and found.price == 25576 and found.listed == 10 and found.n == 10)
        assert(found.tiers[2].price == 47776 and found.tiers[2].count == 2 and found.tiers[3].count == 5)
        noErrors()
    """)


def test_lookups_wait_while_the_player_looks_at_an_item_or_sells(game):
    game(r"""
        setUp()
        scannedRecently()
        client.OpenAuctionHouse()
        client.Wait(3)
        local before = #client.AddonSearches()
        assert(before >= 1)

        -- The player opens an item from the browse list: no more lookups until they're back.
        client.ViewAuctionItem(783)
        client.Wait(10)
        local n = #client.AddonSearches()
        assert(n <= before + 1, "at most the one already out")
        client.Wait(10)
        assert(#client.AddonSearches() == n and AuctionHouseFrame.view.loaded)
        client.BackToBrowse()
        client.Wait(3)
        assert(#client.AddonSearches() > n)

        -- Selling: nothing either.
        client.SellAuctionItem(4232)
        client.Wait(4)
        n = #client.AddonSearches()
        client.Wait(10)
        assert(#client.AddonSearches() == n)
        client.BackToBrowse()
        client.Wait(20)
        assert(searched() == ALL, searched())
        assert(#client.ah.disturbed == 0 and #client.AddonScans() == 0)
        for _, s in ipairs(client.ah.searches) do
            if s.by == "addon" then assert(s.mode == "Buy") end
        end
        -- The player's own searches are noted too.
        assert(prices()[783].price == 20 and prices()[783].listed == 5)

        -- A full scan asked for while the player is selling waits for the Browse view too.
        client.epoch = client.epoch + 16 * 60
        client.SellAuctionItem(4232)
        client.Wait(2)
        client.ClickFullScan()
        client.Wait(10)
        assert(#client.AddonScans() == 0 and scanButton() == "Scanning…")
        client.BackToBrowse()
        client.Wait(4)
        assert(#client.AddonScans() == 1 and client.AddonScans()[1].mode == "Buy")
        noErrors()
    """)


def test_searches_stay_under_the_games_limit(game):
    game(r"""
        client.LoadAddon()
        client.Wait()
        scannedRecently()
        local many = {}
        for i = 1, 45 do many[i] = 50000 + i end
        client.Publish('{"watch": [' .. table.concat(many, ",") .. ']}')
        client.Wait(4)
        client.OpenAuctionHouse()
        client.Wait(120)
        -- The whole priority list in one visit: the 45 watched items and the four from the bags.
        assert(#client.AddonSearches() == 49, #client.AddonSearches())
        assert(has("Noted the auction prices of 49 items for your AI."), chat())

        -- Again, while the player searches too: never more than 80 messages a minute, counting the player's, so
        -- theirs never hit the game's limit of 100.
        SlashCmdList.WOWMCP("prices")
        assert(has("Looking up the auction prices of 49 items."), chat())
        assert(has("Priority list: 49 items (45 your AI tracks, 4 from your bags and bank); 49 searches left this visit."), chat())
        client.Wait(20)
        for i = 1, 30 do client.PlayerBrowse({ 783 }) end
        client.Wait(300)
        assert(#client.AddonSearches() == 98, #client.AddonSearches())
        for _, m in ipairs(client.ah.log) do
            if m.by == "addon" then
                local within = 0
                for _, other in ipairs(client.ah.log) do
                    if other.at <= m.at and m.at - other.at < 60 then within = within + 1 end
                end
                assert(within <= 80, within)
            end
        end
        assert(client.ah.dropped == 0)

        -- A search the game drops is tried once more, a little later.
        client.CloseAuctionHouse()
        client.Publish('{"watch": [4232], "replace": true}')
        client.Wait(4)
        client.OpenAuctionHouse()
        client.Wait(2) -- the player's own auctions are asked for first
        client.ah.dropNext = true
        client.Wait(30)
        assert(client.ah.dropped == 1 and prices()[4232].price == 45)
        local tries = 0
        for _, item in ipairs(client.AddonSearches()) do
            if item == 4232 then tries = tries + 1 end
        end
        assert(tries == 2, tries)
        -- The watch list was replaced: the 45 others are off the priority list.
        assert(#client.AddonSearches() == 100, #client.AddonSearches())
        noErrors()
    """)


def test_full_scans_only_when_the_player_asks(game):
    """Opening the auction house takes no full scan, however long ago the last one was: the priority items are
    searched, and the Full scan button under the window waits for a click. /mcp prices scan does the same."""
    game(r"""
        setUp()
        -- Away from the auction house there's nothing to scan.
        SlashCmdList.WOWMCP("prices scan")
        assert(has("A full scan needs the auction house open: click Full scan under its window, or use /mcp prices "
            .. "scan there."), chat())
        SlashCmdList.WOWMCP("prices")
        assert(has("Auction prices: no full scan yet, next one when you click Full scan at the auction house."), chat())

        client.OpenAuctionHouse()
        client.Wait(60)
        assert(#client.AddonScans() == 0 and searched() == ALL and realm().current == nil, searched())
        assert(has("Noted the auction prices of 10 items for your AI."), chat())
        -- The button: ours, in the corner under the window, the status panel to its left.
        local b = button()
        local point, to, relative, x, y = b:GetPoint()
        assert(b.parent == UIParent and point == "TOPRIGHT" and to == AuctionHouseFrame and relative == "BOTTOMRIGHT")
        assert(x < 0 and y < 0 and b.strata == "MEDIUM" and b.motionWhileDisabled == true)
        local _, _, _, panelX, panelY = WowMCPAuctionPanel:GetPoint()
        assert(panelX <= x - b.width and panelY == y, panelX)
        local label, enabled = scanButton()
        assert(label == "Full scan" and enabled, label)

        -- A click: one full scan, read; greyed out meanwhile, and until the game allows the next.
        client.ClickFullScan()
        client.Tick()
        label, enabled = scanButton()
        assert(label == "Scanning…" and not enabled and #client.AddonScans() == 1, label)
        untilScanned(1)
        client.Wait(4)
        label, enabled = scanButton()
        assert(label == "Full scan in 15 min" and not enabled, label)
        assert(realm().scan[4232] == "45,80,3,1" and prices()[4232].src == "scan")
        assert(has("Noted the auction prices of 10 items for your AI (a full scan of the auction house, and 10 "
            .. "lookups)."), chat())
        -- Asked for again too soon, in words: said why not.
        SlashCmdList.WOWMCP("prices scan")
        assert(has("The game allows a full scan every 15 minutes: the next one is possible in 15 min."), chat())
        client.CloseAuctionHouse()
        assert(scanButton() == nil)

        -- Twenty minutes later: allowed again, and not taken until asked for, here in words while the player sells.
        client.epoch = client.epoch + 20 * 60
        client.OpenAuctionHouse()
        client.Wait(30)
        label, enabled = scanButton()
        assert(label == "Full scan" and enabled and #client.AddonScans() == 1, label)
        client.SellAuctionItem(4232)
        client.Wait(4)
        SlashCmdList.WOWMCP("prices scan")
        assert(has("Taking a full scan of the auction house (waiting for the Browse view, so the lookups don't change "
            .. "what you're looking at)."), chat())
        SlashCmdList.WOWMCP("prices scan")
        assert(has("A full scan is under way already."), chat())
        client.Wait(6)
        assert(#client.AddonScans() == 1)
        client.BackToBrowse()
        untilScanned(2)
        assert(#client.AddonScans() == 2 and client.AddonScans()[2].mode == "Buy" and #client.ah.disturbed == 0)
        noErrors()
    """)


def test_the_full_scan_button_tooltip(game):
    """Hovering the button: what a full scan is, when the last one was, and whether one can be taken now; also while
    the button is greyed out."""
    game(r"""
        setUp()
        local tip
        GameTooltip.SetOwner = function(_, owner, anchor) tip = { owner = owner, anchor = anchor } end
        GameTooltip.SetText = function(_, text) tip[#tip + 1] = plain(text) end
        GameTooltip.AddLine = function(_, text) tip[#tip + 1] = plain(text) end
        local WHAT = "Reads every auction at once, so your AI has the price of every item. Only when you click here: "
            .. "the game allows one every 15 minutes."
        local function hover()
            local b = button()
            b.OnEnter(b)
            return table.concat(tip, "\n")
        end
        client.OpenAuctionHouse()
        client.Tick()
        assert(hover() == "Full scan\n" .. WHAT .. "\nNo full scan yet.\nClick to take one now.", hover())
        assert(tip.owner == button() and tip.anchor == "ANCHOR_TOP")

        -- Asked for while the player looks at an item: it waits, and says so, kept up to date under the mouse.
        client.ViewAuctionItem(783)
        client.Wait(4)
        client.ClickFullScan()
        client.Wait(2)
        assert(tip[4] == "It starts once you're back on the Browse view." and #tip == 4, table.concat(tip, "\n"))
        client.BackToBrowse()
        client.Wait(4)
        assert(tip[4] == "A new one is under way.", table.concat(tip, "\n"))
        untilScanned(1)
        client.Wait(4)
        assert(tip[3] == "Last full scan just now (6 items)." and tip[4] == "The next one is possible in 15 min.",
            table.concat(tip, "\n"))
        button().OnLeave(button())
        tip = nil
        client.Wait(2)
        assert(tip == nil, "redrawn after the mouse left")
        noErrors()
    """)


def test_full_scans_come_at_most_every_15_minutes(game):
    game(r"""
        local ns = setUp()
        openAndScan()
        client.Wait(20)
        client.CloseAuctionHouse()
        assert(#client.AddonScans() == 1 and searched() == "")
        local first = realm().scans[1].at

        -- Five minutes later: no full scan allowed, and the last one's prices are recent, so nothing at all.
        client.epoch = client.epoch + 300
        client.OpenAuctionHouse()
        client.Wait(30)
        assert(#client.AddonScans() == 1 and searched() == "", searched())
        local label, enabled = scanButton()
        assert(label == "Full scan in 10 min" and not enabled, label)
        SlashCmdList.WOWMCP("prices")
        assert(has("Auction prices: last full scan 5 min ago (6 items), next one possible in 10 min. Priority list: "
            .. "10 items (6 your AI tracks, 4 from your bags and bank); 10 searches left this visit."), chat())
        client.CloseAuctionHouse()

        -- Twelve minutes after the scan: still none allowed, but what the AI tracks is looked up again (the scan is
        -- over ten minutes old); the bags' items not for two hours.
        client.ah.listings[4340] = { commodity = true, results = { { price = 199, quantity = 2 } } }
        client.epoch = client.epoch + 420
        client.OpenAuctionHouse()
        client.Wait(40)
        assert(#client.AddonScans() == 1 and searched() == AI, searched())
        assert(prices()[4340].price == 199 and prices()[4340].src == "search")
        client.CloseAuctionHouse()

        -- Sixteen minutes after the first: a new full scan can be asked for, and there's nothing to search. Gray
        -- Dye and Light Hide have gone since: they keep their last price, as not listed at the latest scan.
        client.ah.listings[4340], client.ah.listings[783] = nil, nil
        client.epoch = client.epoch + 240
        openAndScan()
        untilScanned(2)
        client.Wait(10)
        assert(#client.AddonScans() == 2 and searched() == AI, searched())
        local r = realm()
        assert(r.scan[783] == "20,5,1,1" and r.scan[4340] == "210,3,1,1" and r.scan[4232] == "45,80,3,2", r.scan[4340])
        local dye, light = ns.Auction.Price(4340), ns.Auction.Price(783)
        assert(dye.listed == 0 and dye.price == nil and dye.at == r.scans[2].at and dye.src == "scan")
        assert(dye.last.price == 199 and dye.last.listed == 2 and dye.last.at < r.scans[2].at, "the later search")
        assert(light.listed == 0 and light.last.price == 20 and light.last.at == first)
        client.CloseAuctionHouse()
        SlashCmdList.WOWMCP("prices")
        assert(has("Gray Dye: none listed, last "), chat())
        noErrors()
    """)


def test_another_addons_full_scan(game):
    game(r"""
        local ns = setUp()
        -- Another auction addon took the account's full scan a minute ago: the game doesn't answer the addon's, so
        -- after ten seconds it searches instead.
        client.ah.replicate.at = time() - 60
        openAndScan()
        client.Wait(12)
        assert(#client.AddonScans() == 1 and searched() == "")
        client.Wait(40)
        assert(searched() == ALL and client.ah.replicate.refused == 1, searched())
        client.CloseAuctionHouse()

        -- Fourteen minutes later the other addon scans again as the player arrives: it's read as well, and it's
        -- the account's full scan for the next 15 minutes.
        client.epoch = client.epoch + 14 * 60
        client.ah.replicate.latency = 0.5
        client.OpenAuctionHouse()
        assert(client.OtherAddonScan())
        untilScanned(1)
        client.Wait(10)
        assert(#client.AddonScans() == 1 and searched() == ALL, searched())
        assert(realm().scan[4232] == "45,80,3,1" and time() - WowMCPDB.auctionScan.asked < 15)
        client.CloseAuctionHouse()
        client.epoch = client.epoch + 10 * 60
        client.OpenAuctionHouse()
        client.Wait(10)
        local label, enabled = scanButton()
        assert(#client.AddonScans() == 1 and label == "Full scan in 5 min" and not enabled, label)
        client.CloseAuctionHouse()

        -- Closed before the addon's next full scan arrived: the empty list isn't taken for an empty auction house.
        client.ah.replicate.latency = 2
        client.epoch = client.epoch + 6 * 60
        openAndScan()
        client.Wait(2)
        assert(#client.AddonScans() == 2)
        client.CloseAuctionHouse()
        client.Wait(10)
        assert(#realm().scans == 1 and realm().current == 1 and ns.Auction.Price(4232).listed == 80)
        noErrors()
    """)


def test_prices_cached_before_full_scans_are_kept(game):
    game(r"""
        WowMCPDB = { auction = { Firemaw = { [4232] = { price = 44, listed = 10, tiers = { { price = 44, count = 10 } },
            at = time() - 60, name = "Medium Hide", zone = "Durotar" } } } }
        local ns = client.LoadAddon()
        local hides = ns.Auction.Price(4232)
        assert(hides.price == 44 and hides.listed == 10 and hides.src == "search" and hides.name == "Medium Hide")
        assert(realm()[4232] == nil and realm().items[4232].price == 44)
    """)


SAVED = r"""
    -- WowMCPDB as the game writes SavedVariables: a key per line, tab-indented, array entries numbered.
    local function Saved(value, depth)
        depth = depth or 0
        if type(value) == "string" then return string.format("%q", value) end
        if type(value) ~= "table" then return tostring(value) end
        local lines, pad, n = { "{" }, string.rep("\t", depth + 1), #value
        for i = 1, n do lines[#lines + 1] = pad .. Saved(value[i], depth + 1) .. ", -- [" .. i .. "]" end
        for k, v in pairs(value) do
            if not (math.type(k) == "integer" and k >= 1 and k <= n) then
                local key = type(k) == "string" and string.format("[%q]", k) or "[" .. tostring(k) .. "]"
                lines[#lines + 1] = pad .. key .. " = " .. Saved(v, depth + 1) .. ","
            end
        end
        lines[#lines + 1] = string.rep("\t", depth) .. "}"
        return table.concat(lines, "\n")
    end
    local function SavedSize() return #("WowMCPDB = " .. Saved(WowMCPDB) .. "\n") end

    -- Every OnUpdate's time, in ms.
    local Frame = getmetatable(UIParent)
    local SetScript, frames, slowest = Frame.SetScript, 0, 0
    function Frame:SetScript(name, fn)
        if name == "OnUpdate" and fn then
            local inner = fn
            fn = function(...)
                local started = os.clock()
                inner(...)
                frames, slowest = frames + 1, math.max(slowest, (os.clock() - started) * 1000)
            end
        end
        SetScript(self, name, fn)
    end

    -- What the full scan should make of a FillAuctionHouse item: "price,listed,auctions".
    local function Expected(itemID)
        local cheapest, listed = nil, 0
        local listing = client.ah.listings[itemID]
        for _, r in ipairs(listing.results) do
            local each = r.price or r.buyout / r.quantity
            cheapest = math.min(cheapest or each, each)
            listed = listed + r.quantity
        end
        return string.format("%d,%d,%d", math.floor(cheapest + 0.5), listed, #listing.results)
    end
"""


def test_a_big_full_scan_is_read_in_small_chunks(game, tmp_path):
    """5,000 items in 20,000 auctions: read over many frames, none long; every item kept, also once it's gone."""
    out = tmp_path / "saved.json"
    game(SAVED + r"""
        client.FillAuctionHouse(100000, 5000, 4)
        local ns = setUp()
        local watch = {}
        for i = 0, 99 do watch[#watch + 1] = { item = 100000 + i * 50, at = time() - 3600 } end
        WowMCP_Receive({ seq = 1000, auctionWatch = { items = watch } })
        openAndScan()
        untilScanned(1)
        client.Wait(4)
        local r = realm()
        assert(frames >= 20 and slowest < 5, string.format("%d frames, the slowest %.2f ms", frames, slowest))
        local timing = string.format('"frames": %d, "slowest": %.3f', frames, slowest)
        assert(r.scans[1].items == 5006 and r.scans[1].listings == 20000 + 12, r.scans[1].items)
        for _, i in ipairs({ 0, 1, 2, 1234, 4999 }) do
            assert(r.scan[100000 + i] == Expected(100000 + i) .. ",1", r.scan[100000 + i] .. " " .. Expected(100000 + i))
        end
        -- The watched items have their price points; no searches were needed.
        local watched = prices()[100000 + 50]
        assert(watched.src == "scan" and #watched.tiers == 4 and watched.tiers[1].price <= watched.tiers[4].price)
        assert(searched() == "", searched())
        local first = SavedSize()
        local before = Expected(100000)
        client.CloseAuctionHouse()

        -- A day later 1,000 items are gone and 500 are new: every item is still there, the gone ones with their last
        -- price, from the first scan.
        for i = 0, 999 do client.ah.listings[100000 + i] = nil end
        client.FillAuctionHouse(200000, 500, 4)
        client.epoch = client.epoch + 86400
        frames, slowest = 0, 0
        openAndScan()
        untilScanned(2)
        assert(frames >= 20 and slowest < 5, string.format("%d frames, the slowest %.2f ms", frames, slowest))
        local count = 0
        for _ in pairs(r.scan) do count = count + 1 end
        assert(count == 5506 and r.scans[2].items == 4506, count)
        local gone = ns.Auction.Price(100000)
        assert(gone.listed == 0 and gone.src == "scan" and gone.at == r.scans[2].at)
        assert(gone.last.at == r.scans[1].at and string.format("%d,%d,4", gone.last.price, gone.last.listed) == before)
        local second = SavedSize()
        client.CloseAuctionHouse()

        -- Closed while a scan was being read: it's lost (the list went with the window), nothing half-read is kept,
        -- and the next one has to wait the 15 minutes.
        client.epoch = client.epoch + 16 * 60
        openAndScan()
        local reads = client.ah.replicate.reads
        for _ = 1, 20 do
            if client.ah.replicate.reads > reads then break end
            client.Tick()
        end
        client.Tick()
        assert(client.ah.replicate.reads > reads and client.ah.replicate.reads - reads < #client.ah.replicate.list,
            "still reading")
        client.CloseAuctionHouse()
        client.Wait(10)
        assert(r.current == 2 and #r.scans == 2 and #client.AddonScans() == 3)
        client.epoch = client.epoch + 5 * 60
        client.OpenAuctionHouse()
        client.Wait(10)
        local label, enabled = scanButton()
        assert(#client.AddonScans() == 3 and label == "Full scan in 10 min" and not enabled, label)

        local f = assert(io.open("OUT", "w"))
        f:write(string.format('{"first": %d, "second": %d, "items": %d, %s}', first, second, count, timing))
        f:close()
        noErrors()
    """.replace("OUT", out.as_posix()))
    sizes = json.loads(out.read_text())
    print(f"SavedVariables: {sizes}")
    # Size isn't capped (every item is kept); this just catches a format that grew by accident.
    assert sizes["second"] / sizes["items"] < 60, sizes


def test_the_priority_list(game):
    game(r"""
        -- Bags: a soulbound item, a quest item and one that bound when equipped (all with a vendor price) aren't for
        -- sale; an unbound one that binds when equipped is. The bank as last seen: another, and one that's bound.
        client.items[90001] = { name = "Bound Band", quality = 2, level = 20, class = 4, sell = 900, bind = "Binds when picked up" }
        client.items[90002] = { name = "Quest Thing", quality = 1, level = 20, class = 12, sell = 800 }
        client.items[90003] = { name = "Worn Cloak", quality = 2, level = 20, class = 4, sell = 700, bind = "Binds when equipped" }
        client.items[90004] = { name = "Fine Cloak", quality = 2, level = 20, class = 4, sell = 500, bind = "Binds when equipped" }
        client.items[90005] = { name = "Banked Ring", quality = 2, level = 20, class = 4, sell = 400, bind = "Binds when equipped" }
        client.items[90006] = { name = "Banked Bound", quality = 2, level = 20, class = 4, sell = 600, bind = "Binds when equipped" }
        client.bags[1].slots = { [1] = { id = 90001 }, [2] = { id = 90002 }, [3] = { id = 90003, bound = true }, [4] = { id = 90004 } }
        client.bags[6].slots[5], client.bags[6].slots[6] = { id = 90005 }, { id = 90006, bound = true }
        local ns = client.LoadAddon()
        client.Wait()
        client.OpenBank()
        client.CloseBank()
        scannedRecently()
        local now = time()
        WowMCP_Receive({ seq = 1000, auctionWatch = { items = { { item = 61001, at = now - 300 }, { item = 61002, at = now - 300 },
            { item = 61003, at = now - 300 } } } })

        -- The AI's three, then what the player could sell, most valuable first by what a vendor pays: the bags'
        -- unbound cloak, the bank's ring, Linen Cloth (7 in the bags, 20 in the bank), the legguards, the bank's
        -- Light Leather, and the rest.
        client.OpenAuctionHouse()
        client.Wait(40)
        local first = "61001,61002,61003,90004,90005,2589,9789,2318,4865,159"
        assert(searched() == first, searched())
        client.CloseAuctionHouse()

        -- The AI watches 100 more: past 100, the oldest go, and the bags' and bank's items have no room.
        local more = {}
        for i = 1, 100 do more[i] = { item = 62000 + i, at = now } end
        WowMCP_Receive({ seq = 1001, auctionWatch = { items = more } })
        SlashCmdList.WOWMCP("prices")
        assert(has("Priority list: 100 items (100 your AI tracks, 0 from your bags and bank)."), chat())
        -- Watching one of the first three again brings it back; the last of the 100 makes room.
        table.insert(more, { item = 61002, at = now + 10 })
        WowMCP_Receive({ seq = 1002, auctionWatch = { items = more } })
        local tracked = realm().tracked
        assert(tracked[61002] and not tracked[61001] and not tracked[61003] and tracked[62001] and not tracked[62100])

        -- Eleven minutes later the prices are stale: the never-priced first, then 61002; nothing from the bags.
        client.epoch = client.epoch + 660
        scannedRecently()
        client.OpenAuctionHouse()
        client.Wait(300)
        local second = {}
        for i = 1, 99 do second[i] = 62000 + i end
        second[100] = 61002
        assert(searched() == first .. "," .. table.concat(second, ","), searched())
        client.CloseAuctionHouse()

        -- Replacing the watch list drops what the AI watched before.
        WowMCP_Receive({ seq = 1003, auctionWatch = { items = {}, cleared = now + 20 } })
        assert(next(realm().tracked) == nil)
        noErrors()
    """)


PANEL = r"""
    -- The status panel under the window: its line as read, and whether it shows.
    local function line() return WowMCPAuctionPanel and plain(WowMCPAuctionPanel.Text:GetText()) or "" end
    local function showing() return WowMCPAuctionPanel ~= nil and WowMCPAuctionPanel:IsShown() end
    -- Every line it showed, in order, and how many times it was drawn.
    local lines, draws = {}, 0
    local Region = getmetatable(UIParent:CreateFontString())
    local SetText = Region.SetText
    function Region:SetText(text)
        if WowMCPAuctionPanel and self == WowMCPAuctionPanel.Text then
            draws = draws + 1
            if lines[#lines] ~= plain(text) then lines[#lines + 1] = plain(text) end
        end
        return SetText(self, text)
    end
    -- Ticks until the panel shows a line matching pattern; that line.
    local function untilLine(pattern, ticks)
        for _ = 1, ticks or 200 do
            if showing() and line():find(pattern) then return line() end
            client.Tick()
        end
        error("the panel never showed " .. pattern .. "; it showed: " .. table.concat(lines, " / "))
    end
    -- None of it was a problem (Auction.lua's errors show as "Auction prices: ...").
    local function noProblems()
        for _, l in ipairs(lines) do assert(not l:find("^Auction prices:"), l) end
    end
"""


def test_the_status_panel_follows_the_full_scan(game):
    """A big full scan: asked for, waited for, read (in small chunks still, the panel redrawn at most once a tick), done;
    then it fades out, and the Full scan button stays. At a visit too soon for another full scan the button says when
    one can be."""
    game(SAVED + PANEL + r"""
        client.FillAuctionHouse(100000, 5000, 4)
        local ns = setUp()
        -- The panel redraws from a timer, due within a quarter of a second: those are timed too (not the stub's own
        -- auction house answering, half a second and more later).
        local After, slowestTimer = C_Timer.After, 0
        C_Timer.After = function(delay, fn)
            if delay > 0.25 then return After(delay, fn) end
            return After(delay, function()
                local started = os.clock()
                fn()
                slowestTimer = math.max(slowestTimer, (os.clock() - started) * 1000)
            end)
        end
        client.OpenAuctionHouse()
        local blizzard = {}
        for key in pairs(AuctionHouseFrame) do blizzard[key] = true end
        local opened = client.now
        client.Tick()
        client.ClickFullScan()
        untilScanned(1)
        client.Tick()
        local ticks = (client.now - opened) / 0.5

        -- Our own frame, under the window at its right (its tabs hang under the left side), only anchored to it.
        local f = WowMCPAuctionPanel
        local point, to, relative, x, y = f:GetPoint()
        assert(f.parent == UIParent and point == "TOPRIGHT" and to == AuctionHouseFrame and relative == "BOTTOMRIGHT")
        assert(x < 0 and y < 0 and f.width >= 220 and f.width <= 460 and f.strata == "MEDIUM", f.width)
        -- The searches were about to start; then the full scan: asked for, waited for, read (further each time it's
        -- drawn), done.
        local all = table.concat(lines, " / ")
        assert(lines[1]:find("^Checking prices: watched 0/6 · bags 0/4") and lines[2] == "Full scan: asking the game…"
            and lines[3] == "Full scan: waiting for the game…", all)
        local read = {}
        for _, l in ipairs(lines) do
            local percent = l:match("^Reading the full scan… (%d+)%%$")
            if percent then read[#read + 1] = tonumber(percent) end
        end
        assert(#read >= 5 and lines[4]:find("^Reading the full scan…"), all)
        for i = 2, #read do assert(read[i] > read[i - 1], all) end
        assert(line() == "Full scan: 5,006 items · prices up to date" and #lines == #read + 4, all)
        assert(searched() == "", searched())
        assert(f:GetAlpha() == 1 and f.Bar:GetValue() == 1 and f.Bar.barColor[2] == 0.8)
        -- At most one redraw a tick (two a second here, a few in the game), never one per frame; and the frames stay
        -- short, the redraws' too.
        assert(draws <= ticks, draws .. " redraws in " .. ticks .. " ticks")
        assert(frames >= 20 and slowest < 5, string.format("%d frames, the slowest %.2f ms", frames, slowest))
        assert(slowestTimer < 5, string.format("the slowest timer %.2f ms", slowestTimer))

        -- Shown for four seconds, then it fades out, and stays out.
        client.Wait(7)
        assert(showing() and f:GetAlpha() == 1)
        client.Wait(2)
        assert(showing() and f:GetAlpha() > 0 and f:GetAlpha() < 1, f:GetAlpha())
        client.Wait(3)
        assert(not showing())
        client.Wait(10)
        assert(not showing())
        -- The button stays for as long as the window does.
        assert(scanButton() == "Full scan in 15 min")
        -- Nothing was written on Blizzard's window.
        for key in pairs(AuctionHouseFrame) do assert(blizzard[key], key) end
        client.CloseAuctionHouse()
        assert(scanButton() == nil)

        -- Back six minutes after the account's last full scan: the prices are recent, and the next one can't be yet.
        WowMCPDB.auctionScan.asked = time() - 360
        client.OpenAuctionHouse()
        client.Tick()
        local label, enabled = scanButton()
        assert(showing() and line() == "Prices up to date" and label == "Full scan in 9 min" and not enabled, line())
        client.CloseAuctionHouse()
        assert(not showing() and scanButton() == nil)
        noProblems()
        noErrors()
    """)


def test_the_status_panel_while_searching(game):
    """The searches: how many of the AI's and of the bags' are done, which one is under way, about how long is left;
    paused while the player looks at an item, sells or looks at their auctions, or Blizzard's window isn't there."""
    game(PANEL + r"""
        setUp()
        scannedRecently()
        client.OpenAuctionHouse()
        client.Tick()
        -- All ten to go, the AI's six and the bags' four, at the pace the game allows (80 a minute).
        local f = WowMCPAuctionPanel
        assert(showing() and line() == "Checking prices: watched 0/6 · bags 0/4 · about 10 s left", line())
        assert(f.Bar:GetValue() == 0 and f.Bar.barColor[1] == 1)
        -- One at a time: the one under way counts, and is named.
        assert(untilLine("watched 3/6") == "Checking prices: watched 3/6 · bags 0/4 · Fine Thread · about 5 s left", line())
        assert(math.abs(f.Bar:GetValue() - 0.3) < 1e-9, f.Bar:GetValue())

        -- The player opens an item: paused, with how many are left, until they're back.
        client.ViewAuctionItem(783)
        assert(untilLine("^Paused") == "Paused while you look at an item · 6 prices left", line())
        assert(f.Bar.barColor[1] == 0.5)
        client.Wait(6)
        assert(line() == "Paused while you look at an item · 6 prices left", line())
        client.BackToBrowse()
        assert(untilLine("bags 1/4"):find("^Checking prices: watched 6/6 · bags 1/4 · Raider's Legguards · about 5 s left$"),
            line())
        -- Selling, and the player's own auctions.
        client.SellAuctionItem(4232)
        assert(untilLine("^Paused"):find("^Paused while you sell · %d prices? left$"), line())
        AuctionHouseFrame.mode = AuctionHouseFrameDisplayMode.Auctions
        client.Tick()
        assert(line():find("^Paused while you look at your auctions · %d prices? left$"), line())
        -- Another addon's window instead of Blizzard's: said, at the top of the screen.
        client.BackToBrowse()
        AuctionHouseFrame:Hide()
        client.Tick()
        assert(line():find("^Paused: the game's auction house window isn't showing %(another addon's instead%?%) · %d prices? left$"),
            line())
        local point, to = f:GetPoint()
        assert(point == "TOP" and to == UIParent)
        assert(scanButton() == nil, "no Full scan button without Blizzard's window: nothing could be sent")
        AuctionHouseFrame:Show()

        -- Many changes at once (the player's own searches, say) still make one redraw.
        local before = draws
        for _ = 1, 50 do client.Fire("COMMODITY_SEARCH_RESULTS_UPDATED", 783) end
        assert(draws == before)
        client.Tick()
        assert(draws - before <= 1, draws - before)

        -- All done: how things stand, back under the window; the chat has the summary, not a line per item.
        local done = untilLine("^Prices up to date")
        local wait = math.ceil((WowMCPDB.auctionScan.asked + 900 - time()) / 60)
        assert(done == "Prices up to date" and scanButton() == "Full scan in " .. wait .. " min", done)
        point, to = f:GetPoint()
        assert(point == "TOPRIGHT" and to == AuctionHouseFrame and f.Bar:GetValue() == 1)
        assert(searched() == ALL and has("Noted the auction prices of 10 items for your AI."), searched())
        assert(not has("Checking prices") and not has("Paused"), chat())
        -- Closed: gone at once; open again: there again.
        client.CloseAuctionHouse()
        assert(not showing())
        client.OpenAuctionHouse()
        client.Tick()
        assert(showing() and line():find("^Prices up to date"), line())
        noProblems()
        noErrors()
    """)


def test_the_status_panel_tooltip(game):
    """Hovering the panel: the full scans, what's still to search in the order it goes, the AI's apart from the bags'
    and bank's, and the commands; kept up to date while the mouse is on it."""
    game(PANEL + r"""
        setUp()
        client.itemNames[4340], client.itemsLoaded[4340] = "Gray Dye", true
        -- Priced before, a while ago: they go after everything never priced, the stalest first.
        prices()[4253] = { price = 9500, listed = 3, at = time() - 3600, src = "search", name = "Toughened Leather Gloves" }
        prices()[2318] = { price = 30, listed = 80, at = time() - 1200, src = "search", name = "Light Leather" }
        prices()[9789] = { price = 5000, listed = 1, at = time() - 3 * 3600, src = "search", name = "Raider's Legguards" }
        scannedRecently()
        client.OpenAuctionHouse()
        untilLine("watched 3/6")
        local tip
        GameTooltip.SetOwner = function(_, owner, anchor) tip = { owner = owner, anchor = anchor } end
        GameTooltip.SetText = function(_, text) tip[#tip + 1] = plain(text) end
        GameTooltip.AddLine = function(_, text) tip[#tip + 1] = plain(text) end
        local f = WowMCPAuctionPanel
        f.OnEnter(f)
        local wait = math.ceil((WowMCPDB.auctionScan.asked + 900 - time()) / 60)
        local expected = {
            "Auction prices for your AI",
            "No full scan yet, next one possible in " .. wait .. " min.",
            "Checking now: Gray Dye",
            "For your AI (goals, plan, watched, asked about), 2 still to check:",
            "   Toughened Leather Gloves (watched)",
            "   Light Leather (plan)",
            "From your bags and bank, 4 still to check:",
            "   Linen Cloth (in your bags)",
            "   Ruined Pelt (in your bags)",
            "   Refreshing Spring Water (in your bags)",
            "   Raider's Legguards (in your bags)",
            "/mcp prices: the prices your AI has, and look the list up again. /mcp prices panel off: hide this.",
        }
        assert(tip.owner == f and tip.anchor == "ANCHOR_TOP")
        assert(table.concat(tip, "\n") == table.concat(expected, "\n"), table.concat(tip, "\n"))

        -- Redrawn as the searches go on, while the mouse is on it.
        client.Wait(2)
        assert(tip[3] == "Checking now: Linen Cloth" and tip[7] == "From your bags and bank, 3 still to check:",
            table.concat(tip, "\n"))
        f.OnLeave(f)
        tip = nil
        client.Wait(2)
        assert(tip == nil, "redrawn after the mouse left")
        -- Searched in that order.
        untilLine("^Prices up to date")
        assert(searched() == "4232,4289,2321,4340,2589,4865,159,9789,4253,2318", searched())
        noProblems()
        noErrors()
    """)


def test_the_status_panel_can_be_turned_off(game):
    """/mcp prices panel off: hidden at once and at later visits, the Full scan button too, also after a /reload; the
    lookups go on, and /mcp prices scan still takes a full scan. on brings them back."""
    game(PANEL + r"""
        -- /reload: Lua state, frames and loaded slots reset (Blizzard's window too); saved variables don't.
        local function Reload()
            for _, t in ipairs({ client.loaded, client.tickers, client.timers, client.frames, client.chat,
                                 client.fontStrings }) do
                wipe(t)
            end
            AuctionHouseFrame, WowMCPAuctionPanel, WowMCPAuctionScanButton = nil, nil, nil
            return client.LoadAddon()
        end
        setUp()
        scannedRecently()
        client.OpenAuctionHouse()
        client.Wait(2)
        assert(showing() and scanButton() ~= nil)
        SlashCmdList.WOWMCP("prices panel off")
        assert(not showing() and scanButton() == nil and WowMCPDB.auctionPanel.hidden == true)
        assert(has("The auction house status panel and its Full scan button are off (/mcp prices scan takes a full "
            .. "scan without it). /mcp prices panel on brings them back."), chat())
        client.Wait(20)
        assert(not showing() and scanButton() == nil and searched() == ALL, searched())
        client.CloseAuctionHouse()

        Reload()
        client.Wait()
        client.epoch = client.epoch + 16 * 60
        client.OpenAuctionHouse()
        client.Wait(4)
        assert(WowMCPAuctionPanel == nil and WowMCPAuctionScanButton == nil)
        SlashCmdList.WOWMCP("prices panel")
        assert(has("The auction house status panel and its Full scan button are off"), chat())
        -- Without the button, in words.
        SlashCmdList.WOWMCP("prices scan")
        assert(has("Taking a full scan of the auction house."), chat())
        untilScanned(1)
        assert(#client.AddonScans() == 1 and WowMCPAuctionPanel == nil and WowMCPAuctionScanButton == nil)

        SlashCmdList.WOWMCP("prices panel on")
        assert(WowMCPDB.auctionPanel.hidden == nil and has("The auction house status panel is on"), chat())
        client.Tick()
        assert(showing() and line():find("^Full scan: 6 items · prices up to date"), line())
        assert(scanButton() == "Full scan in 15 min")
        -- /mcp prices itself is as before: everything looked up again.
        SlashCmdList.WOWMCP("prices")
        assert(has("Looking up the auction prices of 10 items."), chat())
        client.Tick()
        assert(line():find("^Checking prices: watched 0/6 · bags 0/4"), line())
        noProblems()
        noErrors()
    """)


def test_the_status_panel_shows_the_upgrade_finder(game):
    """find_upgrades while the player is at the auction house, with nothing else going on there: how far it is."""
    game(PANEL + r"""
        client.LoadAddon()
        client.Wait()
        client.FillGear(100000, 5000)
        local ids = {}
        for i = 0, 19999 do ids[#ids + 1] = 100000 + i end
        client.Scanned(ids, function(id) return 100 + id % 997 end)
        scannedRecently()
        client.OpenAuctionHouse()
        untilLine("^Prices up to date")
        WowMCP_Receive({ seq = 1000, upgradeQuery = { id = 1000, at = time() } })
        untilLine("^Looking for upgrades")
        untilLine("^Prices up to date", 400)
        local found = {}
        for _, l in ipairs(lines) do
            local percent = l:match("^Looking for upgrades: (%d+)%%$")
            if percent then found[#found + 1] = tonumber(percent) end
        end
        assert(#found >= 3, table.concat(lines, " / "))
        for i = 2, #found do assert(found[i] > found[i - 1], table.concat(lines, " / ")) end
        noProblems()
        noErrors()
    """)


def test_the_reply_stays_small(game, tmp_path):
    """The priority list's 100 items, or 100 items asked for, from a full scan of 5,000 items: a few KB at most."""
    out = tmp_path / "replies.json"
    game(SAVED + r"""
        local words = { "Heavy", "Light", "Silk", "Wool", "Iron", "Mithril", "Elixir", "Potion", "Leather", "Scale",
            "Gloves", "Boots", "Belt", "Cloak", "Bracers", "of the Owl", "of the Bear", "of the Monkey", "Ore", "Bar" }
        client.FillAuctionHouse(100000, 5000, 6)
        local ns = client.LoadAddon()
        client.Wait()
        local watch = {}
        for i = 0, 99 do
            local itemID = 100000 + i * 7
            watch[#watch + 1] = { item = itemID, at = time() - i }
            client.itemNames[itemID] = words[i % 20 + 1] .. " " .. words[(i * 7) % 20 + 1] .. " " .. words[(i * 3) % 20 + 1]
            client.itemsLoaded[itemID] = true
        end
        WowMCP_Receive({ seq = 1, auctionWatch = { items = watch } })
        openAndScan()
        untilScanned(1)
        client.Wait(4)
        local reply
        ns.Stream.Send = function(_, value) reply = value end
        ns.Answer(5, ns.Kinds.KNOWLEDGE)
        local list = reply.auction
        assert(#list.prices == 100 and list.priority == 100 and list.tracked == 100 and list.scan.items == 5006)
        assert(#list.prices[1].tiers == 6 and list.prices[1].why == "watch" and list.lookup == nil)

        -- 100 asked for: 50 on the list, 40 only in the scan, 10 the scan didn't see.
        local asked = {}
        for i = 0, 49 do asked[#asked + 1] = 100000 + i * 7 end
        for i = 0, 39 do asked[#asked + 1] = 103001 + i end
        for i = 0, 9 do asked[#asked + 1] = 990000 + i end
        WowMCP_Receive({ seq = 2, auctionWatch = { items = watch, lookup = { id = 2, at = time(), items = asked } } })
        ns.Answer(13, ns.Kinds.KNOWLEDGE)
        local lookup = reply.auction
        assert(lookup.lookup == 2 and #lookup.prices == 100 and lookup.prices[51].item == 103001)
        assert(lookup.prices[100].listed == 0 and lookup.prices[100].price == nil and lookup.prices[100].src == "scan")
        local f = assert(io.open("OUT", "w"))
        f:write(C_EncodingUtil.SerializeJSON({ list = list, lookup = lookup }))
        f:close()
    """.replace("OUT", out.as_posix()))
    replies = json.loads(out.read_text())
    for name, reply in replies.items():
        body = json.dumps(reply, separators=(",", ":")).encode()
        size = len(zlib.compress(body, 9))
        print(f"{name}: {len(body)} bytes, {size} compressed")
        assert size < 5000, (name, size)
        result = auction.AuctionPrices(
            game="x", realm="Firemaw", prices=[auction._price(p, reply["places"]) for p in reply["prices"]], not_seen=[],
            last_full_scan=None, next_full_scan="now", priority_list=100, ai_tracked=100, at_auction_house=False,
            searches_left=None)
        assert len(result.prices) == 100


def test_watch_auction_prices_payload(addons):
    result = auction.watch_auction_prices([4232, 4253, 4232])
    assert result.startswith("Watching 3 item(s) (2 in all): they're on the priority list"), result
    state = Transport(addons).load_state()
    watch = state["auctionWatch"]
    assert watch["id"] == state["seq"] and [w["item"] for w in watch["items"]] == [4232, 4253]
    assert all(abs(w["at"] - time.time()) < 5 for w in watch["items"]) and "cleared" not in watch
    auction.watch_auction_prices([4340, 4232])
    assert [w["item"] for w in Transport(addons).load_state()["auctionWatch"]["items"]] == [4253, 4340, 4232]
    auction.watch_auction_prices(list(range(1, 101)))
    items = [w["item"] for w in Transport(addons).load_state()["auctionWatch"]["items"]]
    assert len(items) == 100 and items[0] == 1, "the oldest go first"
    # A lookup from get_auction_prices stays.
    auction._publish([4232])
    assert auction.watch_auction_prices([], replace=True).startswith("Stopped watching auction prices.")
    watch = Transport(addons).load_state()["auctionWatch"]
    assert watch["items"] == [] and abs(watch["cleared"] - time.time()) < 5 and watch["lookup"]["items"] == [4232]
    with pytest.raises(ToolError, match="Give the item IDs"):
        auction.watch_auction_prices([])
    with pytest.raises(ToolError, match="positive"):
        auction.watch_auction_prices([0])


def run(coro):
    return asyncio.run(coro)


def test_get_auction_prices_asks_for_what_it_needs(addons, monkeypatch):
    now = int(time.time())
    asked = []

    def answer(lookup):
        places = [{"zone": "Ironforge", "faction": "Alliance"}]
        base = {"realm": "Firemaw", "places": places, "nextScan": now + 300, "priority": 12, "tracked": 5,
                "scan": {"at": now - 720, "items": 4812, "listings": 19022, "place": 1}, "open": False}
        if lookup and lookup["items"]:
            prices = [
                {"item": 4232, "name": "Medium Hide", "price": 145, "listed": 80, "n": 3, "commodity": True,
                 "at": now - 720, "src": "scan", "place": 1, "why": "asked",
                 "tiers": [[145, 30], [152, 10]]},
                {"item": 2321, "listed": 0, "at": now - 720, "src": "scan", "place": 1,
                 "last": {"price": 450, "listed": 3, "at": now - 3 * 86400}},
                {"item": 783, "name": "Light Hide", "price": 20, "listed": 5, "n": 1, "at": now - 720, "src": "scan",
                 "place": 1},
            ]
            return {**base, "lookup": lookup["id"], "prices": prices}
        return {**base, **({"lookup": lookup["id"]} if lookup else {}),
                "prices": [{"item": 9789, "price": 4000, "listed": 1, "at": now - 60, "src": "search", "why": "bags",
                            "tiers": {}}]}

    async def request(kind):
        assert kind == kinds.KNOWLEDGE
        lookup = (Transport(addons).load_state().get("auctionWatch") or {}).get("lookup")
        asked.append(lookup)
        return {"auction": answer(lookup)}, "World of Warcraft: Forever 1.60.1"

    monkeypatch.setattr(auction, "request", request)
    monkeypatch.setattr(auction, "LIST_WAIT", 0)

    # The priority list: nothing asked before, so nothing to publish.
    result = run(auction.get_auction_prices())
    assert asked == [None] and Transport(addons).load_state()["seq"] == 0
    (legs,) = result.prices
    assert (legs.item_id, legs.source, legs.tracked, legs.cheapest, legs.where) == (9789, "search", "bags", [], None)
    scan = result.last_full_scan
    assert (scan.items, scan.auctions, scan.seen_ago, scan.where) == (4812, 19022, "12 minutes ago",
                                                                      "Ironforge (seen as Alliance)")
    assert result.next_full_scan == "in 5 minutes" and (result.priority_list, result.ai_tracked) == (12, 5)

    # Items asked for go to the game first; the reply has just those.
    result = run(auction.get_auction_prices([4232, 2321, 783, 4232, 9999]))
    lookup = Transport(addons).load_state()["auctionWatch"]["lookup"]
    assert lookup["items"] == [4232, 2321, 783, 9999] and abs(lookup["at"] - now) < 5
    hides, thread, light = result.prices
    assert (hides.min_price, hides.min_price_text, hides.listed, hides.auctions, hides.seen_ago) == (
        145, "1s 45c", 80, 3, "12 minutes ago")
    assert [p.model_dump() for p in hides.cheapest] == [{"price": 145, "quantity": 30}, {"price": 152, "quantity": 10}]
    assert hides.source == "full scan" and hides.tracked == "asked" and hides.seen_at.tzinfo == timezone.utc
    assert thread.min_price is None and thread.listed == 0 and thread.where == "Ironforge (seen as Alliance)"
    last = thread.last_listed
    assert (last.min_price, last.min_price_text, last.listed, last.seen_ago) == (450, "4s 50c", 3, "3 days ago")
    assert light.cheapest == [] and light.tracked is None
    assert result.not_seen == [9999]
    assert result.note.startswith("No price yet for item(s) 9999: the game checks them at the player's next")
    seq = Transport(addons).load_state()["seq"]

    # The same items again: no new list, so no live-update slot.
    run(auction.get_auction_prices([4232, 2321, 783, 9999]))
    assert Transport(addons).load_state()["seq"] == seq
    # The priority list now needs the lookup emptied.
    run(auction.get_auction_prices())
    assert Transport(addons).load_state()["auctionWatch"]["lookup"]["items"] == []

    # The game keeps answering an older list (e.g. in combat): asked again, then a clear error.
    async def stale(kind):
        return {"auction": {"lookup": 1, "prices": []}}, "World of Warcraft: Forever 1.60.1"

    monkeypatch.setattr(auction, "request", stale)
    with pytest.raises(ToolError, match="hasn't received the list"):
        run(auction.get_auction_prices([4340]))

    async def old(kind):
        return {}, "World of Warcraft: Forever 1.60.1"

    monkeypatch.setattr(auction, "request", old)
    with pytest.raises(ToolError, match="doesn't send auction yet"):
        run(auction.get_auction_prices())


def test_the_game_says_what_was_never_listed(game):
    game(r"""
        -- Two full scans four days apart: Medium Hide was listed at the first, Salt at both, Gray Dye only with bids;
        -- nothing ever had the pattern.
        local first = time() - 4 * 86400
        client.Scanned({ 4232, 4289 }, 45, first)
        client.Scanned({ 4289 }, 38, time() - 600)
        realm().scan[4340] = ",3,1,2"
        local ns = client.LoadAddon()
        client.Wait()
        WowMCP_Receive({ seq = 1, auctionWatch = { items = {}, lookup = { id = 1, at = time(), items = { 4232, 4289,
            4340, 7613 } } } })
        local reply
        ns.Stream.Send = function(_, value) reply = value end
        ns.Answer(5, ns.Kinds.KNOWLEDGE)
        local scan = reply.auction.scan
        assert(scan.first == first and scan.scans == 2 and scan.at > first)
        local hides, salt, dye, pattern = table.unpack(reply.auction.prices)
        assert(hides.listed == 0 and hides.last.price == 45 and hides.scanned)
        assert(salt.listed == 1 and salt.scanned)
        assert(dye.listed == 3 and dye.price == nil and dye.scanned)
        assert(pattern.listed == 0 and pattern.last == nil and pattern.scanned == nil and pattern.src == "scan")
    """)


def test_items_never_listed(addons, monkeypatch):
    """Items no full scan or search ever saw listed are flagged, with how much history that is, and the game is asked
    what the ones asked about bind to, as get_item_details does: one lookup for at most 20, none if there are none."""
    now = int(time.time())
    scan = {"at": now - 600, "items": 4812, "listings": 19022, "place": 1, "first": now - 4 * 86400 - 900, "scans": 12}
    seen = {
        4232: {"price": 45, "listed": 80, "n": 3, "scanned": True},
        2321: {"last": {"price": 450, "listed": 3, "at": now - 3 * 86400}, "scanned": True},
        4340: {"scanned": True},  # only ever listed with bids, which last leaves out
    }

    async def prices(kind):
        assert kind == kinds.KNOWLEDGE
        lookup = (Transport(addons).load_state().get("auctionWatch") or {}).get("lookup")
        asked = lookup["items"] if lookup and lookup["items"] else [7613]
        return {"auction": {
            "realm": "Firemaw", "places": [{"zone": "Ironforge", "faction": "Alliance"}], "nextScan": now + 300,
            "priority": 12, "tracked": 5, "scan": scan, "open": False, "lookup": lookup and lookup["id"],
            "prices": [{"item": i, "listed": 0, "at": now - 600, "src": "scan", "place": 1, **seen.get(i, {})}
                       for i in asked],
        }}, "World of Warcraft: Forever 1.60.1"

    looked_up = []
    bind_types = {7613: 1, 7114: 1, 7560: 1, 4340: 0}

    async def details(kind):
        assert kind == kinds.ITEM_DETAILS
        lookup = Transport(addons).load_state()["itemLookup"]
        looked_up.append(lookup["items"])
        return {"itemDetails": {"lookup": lookup["id"], "items": [
            {"id": i, "name": f"Item {i}", "bind": bind_types.get(i, 0),
             "lines": [{"left": f"Item {i}"}, *([{"left": "Conjured Item"}] if i == 5350 else [])]}
            for i in lookup["items"]]}}, "World of Warcraft: Forever 1.60.1"

    monkeypatch.setattr(auction, "request", prices)
    monkeypatch.setattr(items, "request", details)
    monkeypatch.setattr(auction, "LIST_WAIT", 0)

    def seq():
        return Transport(addons).load_state()["seq"]

    result = run(auction.get_auction_prices([4232, 2321, 4340, 7613, 7114, 7560, 5350]))
    by_id = {p.item_id: p for p in result.prices}
    assert [i for i, p in by_id.items() if p.never_listed] == [7613, 7114, 7560, 5350]
    assert all(by_id[i].history_covers is None and by_id[i].binds is None for i in (4232, 2321, 4340))
    pattern = by_id[7613]
    assert (pattern.history_covers, pattern.binds, pattern.can_be_auctioned, pattern.name) == (
        "12 full scans in game over 4 days", "on pickup", False, "Item 7613")
    assert (by_id[5350].binds, by_id[5350].can_be_auctioned) == ("no", False)
    assert looked_up == [[7613, 7114, 7560, 5350]] and seq() == 2, "the prices' list, then the items' lookup"
    assert ("Never listed at any point in the price history (12 full scans in game over 4 days): item(s) 7613, 7114, "
            "7560, 5350. That usually means it can't be traded (e.g. it binds when picked up) or nobody sells it; it's "
            "not an empty market to exploit. The game says these can't be auctioned at all: 7613, 7114, 7560, 5350."
            ) in result.note
    assert "Check binds" not in result.note

    # The same again: both lists are in the game already, so no live-update slot.
    run(auction.get_auction_prices([4232, 2321, 4340, 7613, 7114, 7560, 5350]))
    assert seq() == 2 and len(looked_up) == 2

    # Nothing never listed: no lookup.
    result = run(auction.get_auction_prices([4232, 2321, 4340]))
    assert len(looked_up) == 2 and "Never listed" not in (result.note or "")

    # The priority list is flagged too, but not looked up.
    result = run(auction.get_auction_prices())
    assert [(p.item_id, p.never_listed, p.binds) for p in result.prices] == [(7613, True, None)]
    assert len(looked_up) == 2 and "Check binds and can_be_auctioned (get_item_details)" in result.note

    # At most 20 are looked up; the rest say to check.
    many = list(range(80001, 80026))
    result = run(auction.get_auction_prices(many))
    assert looked_up[-1] == many[:20] and [p.binds for p in result.prices] == ["no"] * 20 + [None] * 5
    assert "Check binds" in result.note

    # The game can't say: the prices still come, with why.
    async def no_list(kind):
        return {"itemDetails": {"lookup": None, "items": []}}, "World of Warcraft: Forever 1.60.1"

    monkeypatch.setattr(items, "request", no_list)
    monkeypatch.setattr(items, "LIST_WAIT", 0)
    result = run(auction.get_auction_prices([7114, 4232]))
    assert result.prices[0].never_listed and result.prices[0].binds is None
    assert "Couldn't look up whether they can be auctioned: The game hasn't received the list of items yet." in (
        result.note)


def test_how_much_history(monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(time, "time", lambda: now)
    scan = {"at": now - 600, "first": now - 3 * 3600, "scans": 9}
    assert auction._game_history(scan) == "9 full scans in game over 2 hours"
    assert auction._game_history({"at": now - 600, "first": now - 600, "scans": 1}) == "one full scan in game"
    assert auction._game_history({"at": now - 600}) == "full scans in game", "an addon from before it said"
    assert auction._game_history(None) == "one search in game"
    assert auction._online_history(online_auctions.Prices(since=now - 6 * 86400, at=now)) == \
        "online snapshots over 6 days"
    assert auction._online_history(online_auctions.Prices(since=now, at=now)) == "one online snapshot"
    assert [auction._duration(s) for s in (59, 60, 7199, 7200, 48 * 3600)] == [
        "0 minutes", "1 minute", "119 minutes", "2 hours", "2 days"]

    # Online and in game, both never: the history is both; the game saw one: not never listed.
    house = online_auctions.House(110, "Alliance Auction House")
    nothing = online_auctions.ItemPrice(7613, now - 600, None)
    never = auction._price({"item": 7613, "listed": 0, "at": now - 60, "src": "search"}, [], scan)
    online = auction._online_price(7613, nothing, house, never, False, "online snapshots over 6 days")
    assert online.never_listed and online.history_covers == "online snapshots over 6 days, 9 full scans in game over " \
        "2 hours"
    searched = auction._price({"item": 7613, "listed": 1, "price": 900, "at": now - 60, "src": "search"}, [], scan)
    assert not auction._online_price(7613, nothing, house, searched, False, "one online snapshot").never_listed
    gone = online_auctions.ItemPrice(7613, now - 600, None, last=(now - 86400, online_auctions.Listing(900, 1, 1)))
    assert not auction._online_price(7613, gone, house, None, False, "one online snapshot").never_listed


def test_agents_are_told_to_check_before_flipping(addons):
    instructions = server.create_server().instructions
    assert auction.TRADING_GUIDANCE in instructions
    for said in ("before you recommend buying anything to resell", "can_be_auctioned from get_item_details",
                 "get_vendor_items", "Never go by what you remember", "red flag", "untapped demand",
                 "listings that sell", "Say plainly when the evidence for a flip is thin"):
        assert said in auction.TRADING_GUIDANCE, said
    # Right after buying versus farming.
    assert instructions.index(auction.TRADING_GUIDANCE) > instructions.index("weigh buying them against farming")
    assert "can_be_auctioned" in bridge.SYSTEM_PROMPT


def test_auction_tools_live(live_game, tmp_path):
    visit = tmp_path / "visit"
    setup = f"""
        -- The player goes to the auction house once the test says so, and clicks Full scan there.
        C_Timer.NewTicker(0.5, function()
            local f = io.open([[{visit}]])
            if f and not client.visited then
                f:close()
                client.visited = true
                client.OpenAuctionHouse()
                C_Timer.After(0.75, client.ClickFullScan)
            end
        end)
    """
    with live_game(setup, seconds=20):
        result = auction.watch_auction_prices([4232, 4253])
        assert result.startswith("Watching 2 item(s) (2 in all)"), result
        time.sleep(0.5)
        prices = run(auction.get_auction_prices([4232]))
        assert prices.game.startswith("World of Warcraft: Forever") and prices.prices == [] and prices.not_seen == [4232]
        assert prices.last_full_scan is None and not prices.at_auction_house

        visit.write_text("")
        for _ in range(30):
            prices = run(auction.get_auction_prices([4232, 4253, 783, 9999, 7613]))
            if prices.last_full_scan:
                break
            time.sleep(0.3)
        by_id = {p.item_id: p for p in prices.prices}
        hides, gloves, light, nothing, pattern = by_id[4232], by_id[4253], by_id[783], by_id[9999], by_id[7613]
        assert (hides.name, hides.min_price, hides.listed, hides.source, len(hides.cheapest)) == (
            "Medium Hide", 45, 80, "full scan", 3)
        assert (gloves.min_price, gloves.listed, gloves.bid_only, gloves.tracked) == (9500, 3, 1, "watch")
        assert (light.min_price, light.listed, light.tracked) == (20, 5, "asked")
        assert nothing.listed == 0 and nothing.min_price is None and nothing.last_listed is None
        assert hides.where == "Razor Hill, Durotar (seen as Alliance)"
        assert abs((datetime.now(timezone.utc) - hides.seen_at).total_seconds()) < 600
        assert prices.not_seen == [] and prices.at_auction_house and prices.realm == "Firemaw"
        assert prices.last_full_scan.items == 6 and prices.next_full_scan.startswith("in ")
        # Never listed: the pattern binds when picked up, and the game doesn't know item 9999.
        assert [p.item_id for p in prices.prices if p.never_listed] == [9999, 7613]
        assert (pattern.history_covers, pattern.binds, pattern.can_be_auctioned) == (
            "one full scan in game", "on pickup", False)
        assert (nothing.binds, nothing.can_be_auctioned) == (None, None)

        everything = run(auction.get_auction_prices())
        listed = [p.item_id for p in everything.prices]
        assert listed == [4232, 4253, 783, 9999, 7613, 9789, 2589, 4865, 159], listed
        assert everything.priority_list == 9 and everything.ai_tracked == 5, everything
        assert [p.tracked for p in everything.prices[:6]] == ["watch", "watch", "asked", "asked", "asked", "bags"]
