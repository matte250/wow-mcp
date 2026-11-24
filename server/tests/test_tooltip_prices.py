"""Auction prices on item tooltips (Tooltips.lua): the newer of the game's own prices (Auction.lua) and the online
snapshot the server sends (payload key onlinePrices, online_auctions.sync_game).

The game's own, set up as saved: a full scan three hours ago that saw 40 Linen Cloth (2589) from 1s 20c and three
Raider's Legguards (9789) from 50s, two of them "of the Bear" (suffix 17) and one of suffix 21 at 70s; and searches a
minute ago: 9 Silk Cloth (4306) from 3s, and no Mageweave Cloth (4338). The backpack has 7 Linen Cloth in one slot.
"""

import sys

import pytest

# client.Publish() hands control to this script, which puts its argument into the payload as the server would.
PUBLISH_SCRIPT = """
import json, sys
from wow_mcp import app
args = json.loads(sys.argv[1])
app.transport().publish(lambda state, seq: state.update(args))
"""

PRELUDE = r"""
    local Item = Enum.TooltipDataType.Item
    local HOUR, DAY = 3600, 86400
    local function mcp(command) SlashCmdList.WOWMCP(command) end
    local function last() return client.chat[#client.chat] end
    -- Money as read: 1g 2s 3c for the coin icons.
    local function coins(text)
        return (tostring(text):gsub("|TInterface\\MoneyFrame\\UI%-(%a)%a*Icon[^|]*|t", function(c) return c:lower() end))
    end
    -- An item's tooltip: the lines after its own, as "left = right" (the price lines) or "left".
    local function tip(data, info)
        data.type, data.lines = Item, { { leftText = "The item" } }
        local lines, added = client.ShowTooltip(data, info), {}
        for i = 2, #lines do
            added[#added + 1] = lines[i].right and (lines[i].text .. " = " .. coins(lines[i].right)) or lines[i].text
        end
        return table.concat(added, " / "), lines
    end
    local function link(id, suffix) return "|cff1eff00|Hitem:" .. id .. "::::::" .. (suffix or "") .. ":77:12:::::|h[x]|h|r" end

    local scanned = time() - 3 * HOUR
    WowMCPDB = { auction = { Firemaw = {
        items = {
            [4306] = { price = 300, listed = 9, n = 2, at = time() - 60, src = "search", name = "Silk Cloth" },
            [4338] = { listed = 0, at = time() - 60, src = "search", name = "Mageweave Cloth" },
        },
        scan = { [2589] = "120,40,3,1", [9789] = "5000,3,3,1" },
        scans = { { at = scanned, items = 2, listings = 6, zone = "Stormwind City", faction = "Alliance" } },
        current = 1, tracked = {},
        variants = { [9789] = "1;17,5000,2;21,7000,1" },
    } } }
    -- The online snapshot, half an hour old: prices the game's own don't have, or has differently.
    local function snapshot(more)
        return string.format('{"onlinePrices":{"id":"eu:110:1:1","at":%d,"data":"%s","gone":"%s"%s}}', time() - HOUR / 2,
            ";2589,150,55;3031,,1;4232,279,15137;4306,500,2;4338,450,4;9789,4000,5;", ";2592,80," .. (time() - 3 * DAY) .. ";", more or "")
    end
"""


@pytest.fixture
def game(addons, run_client, tmp_path, monkeypatch):
    script = tmp_path / "publish_state.py"
    script.write_text(PUBLISH_SCRIPT)
    monkeypatch.setenv("WOWMCP_PUBLISH", f"{sys.executable} {script}")
    return lambda lua: run_client(PRELUDE + lua)


def test_the_games_own_prices(game):
    game(r"""
        client.LoadAddon()
        client.Wait()
        -- The cheapest for one and how many are listed, with its age once it's more than two hours old.
        local text, lines = tip({ id = 2589 })
        assert(text == "Auction (40 listed, 3 hours ago) = 1s 20c", text)
        local l = lines[2]
        assert(l.r == 0.4 and l.g == 0.8 and l.b == 1 and l.rr == 1 and l.rg == 1 and l.rb == 1)
        assert(tip({ id = 4306 }) == "Auction (9 listed) = 3s", "a search a minute ago")
        -- A link will do; a spell with the same number isn't an item.
        assert(tip({ hyperlink = link(4306) }) == "Auction (9 listed) = 3s")
        assert(#client.ShowTooltip({ type = Enum.TooltipDataType.Spell, id = 2589, lines = {} }) == 0)
        -- None listed and never seen for sale (most of what can't be sold): no line. That's the Hearthstone, which
        -- the full scan didn't see, and Mageweave, which a search didn't find.
        assert(tip({ id = 6948 }) == "" and tip({ id = 4338 }) == "")

        -- A stack in the bags: what all of it comes to. The game says which slot the tooltip is of.
        local slot = { getterName = "GetBagItem", getterArgs = { 0, 2 } }
        text = tip({ id = 2589 }, slot)
        assert(text == "Auction (40 listed, 3 hours ago) = 1s 20c / Auction, stack of 7 = 8s 40c", text)
        -- Not for one item, another slot's item, or a tooltip that isn't of a bag slot.
        assert(tip({ id = 4306 }, slot) == "Auction (9 listed) = 3s")
        assert(tip({ id = 2589 }, { getterName = "GetBagItem", getterArgs = { 0, 1 } }) == "Auction (40 listed, 3 hours ago) = 1s 20c")
        assert(tip({ id = 2589 }, { getterName = "GetInventoryItem", getterArgs = { "player", 2 } }) == "Auction (40 listed, 3 hours ago) = 1s 20c")

        -- Gear with a random suffix: its own suffix's price where the full scan kept it, else any suffix's.
        assert(tip({ id = 9789 }) == "Auction (3 listed, 3 hours ago) = 50s")
        text = tip({ id = 9789, hyperlink = link(9789, 21) })
        assert(text == "Auction (this suffix, 1 listed, 3 hours ago) = 70s", text)
        text = tip({ id = 9789, hyperlink = link(9789, 1102) })
        assert(text == "Auction (any suffix, 3 listed, 3 hours ago) = 50s", text)

        -- /mcp prices tooltip off: no lines, kept over a /reload; on brings them back.
        mcp("prices tooltip off")
        assert(last():find("Auction prices on item tooltips are off. /mcp prices tooltip on brings them back.", 1, true), last())
        assert(tip({ id = 2589 }, slot) == "" and WowMCPDB.tooltipPrices == false)
        wipe(client.loaded); wipe(client.tickers); wipe(client.timers); wipe(client.frames); wipe(client.tooltipPostCalls)
        client.LoadAddon()
        assert(tip({ id = 2589 }) == "")
        mcp("prices tooltip")
        assert(last():find("are off", 1, true))
        mcp("prices tooltip on")
        assert(last():find("are on: the newer of what the game saw at the auction house and no online snapshot", 1, true), last())
        assert(tip({ id = 4306 }) == "Auction (9 listed) = 3s" and WowMCPDB.tooltipPrices == nil)
        assert(not table.concat(client.chat, "\n"):find("error", 1, true), table.concat(client.chat, "\n"))
    """)


def test_the_online_snapshot(game):
    game(r"""
        client.LoadAddon()
        client.Wait()
        client.Publish(snapshot())
        client.Wait()
        -- Newer than the full scan: its prices show, and it says so no more than the game's own would.
        local text, lines = tip({ id = 2589 }, { getterName = "GetBagItem", getterArgs = { 0, 2 } })
        assert(text == "Auction (55 listed) = 1s 50c / Auction, stack of 7 = 10s 50c", text)
        -- The search a minute ago is newer than the snapshot: the game's own price.
        assert(tip({ id = 4306 }) == "Auction (9 listed) = 3s")
        assert(tip({ id = 4232 }) == "Auction (15,137 listed) = 2s 79c", tip({ id = 4232 }))
        -- Listed with bids only.
        assert(tip({ id = 3031 }) == "Auction (1 listed) = only bids")
        -- None listed now: the last price it had and when, greyed; nothing for what it never had.
        text, lines = tip({ id = 2592 })
        assert(text == "Auction (none listed, last 3 days ago) = 80c", text)
        assert(lines[2].rr == 0.7 and lines[2].rg == 0.7 and lines[2].rb == 0.7)
        assert(tip({ id = 6948 }) == "")
        -- The search found no Mageweave a minute ago; the snapshot before it had some.
        text = tip({ id = 4338 })
        assert(text == "Auction (none listed, last 30 min ago) = 4s 50c", text)
        -- Suffixes are the game's own: this suffix from the full scan, any suffix from the newer snapshot.
        assert(tip({ id = 9789, hyperlink = link(9789, 17) }) == "Auction (this suffix, 2 listed, 3 hours ago) = 50s")
        text = tip({ id = 9789, hyperlink = link(9789, 1102) })
        assert(text == "Auction (any suffix, 5 listed) = 40s", text)

        -- A note from the AI comes after the price.
        client.Publish('{"itemNotes":{"id":1,"notes":[{"item":4306,"text":"Keep for tailoring"}]}}')
        client.Wait()
        text = tip({ id = 4306 })
        assert(text == "Auction (9 listed) = 3s / |cff33ff99AI:|r Keep for tailoring", text)
        mcp("prices tooltip")
        assert(last():find("and the online snapshot of your auction house (30 min ago). /mcp prices tooltip off hides them.", 1, true), last())

        -- /reload: the snapshot comes back with the payload.
        wipe(client.loaded); wipe(client.tickers); wipe(client.timers); wipe(client.frames); wipe(client.tooltipPostCalls)
        client.LoadAddon()
        assert(tip({ id = 3031 }) == "Auction (1 listed) = only bids")
        client.Wait()

        -- Another realm's auction house, or the other faction's, isn't this character's: the game's own prices.
        client.Publish(snapshot(',"realm":"Gehennas","faction":"Alliance"'))
        client.Wait()
        assert(tip({ id = 2589 }) == "Auction (40 listed, 3 hours ago) = 1s 20c" and tip({ id = 3031 }) == "")
        client.Publish(snapshot(',"realm":"Firemaw","faction":"Horde"'))
        client.Wait()
        assert(tip({ id = 3031 }) == "")
        client.Publish(snapshot(',"realm":"Firemaw","faction":"Alliance"'))
        client.Wait()
        assert(tip({ id = 3031 }) == "Auction (1 listed) = only bids")
        assert(not table.concat(client.chat, "\n"):find("error", 1, true), table.concat(client.chat, "\n"))
    """)
