"""Shopping lists (Shopping.lua, its hooks in Auction.lua, tools/shopping.py).

The stub player has 12g 34s 56c. The stub auction house (stub/apis/auction.lua) lists Medium Hide (4232) 30 at 45c, 12
at 52c (2 of them the player's) and 40 at 60c; Salt (4289) 200 at 38c; no Fine Thread (2321); Gray Dye (4340) 3 at
2s 10c; and Toughened Leather Gloves (4253) one to an auction: 1g 20s, 95s, one with only a bid, and the player's own
at 80s. A purchase there needs the player's click (client.Click: a hardware event), like in the game; what's
forbidden is listed in client.ah.forbidden. The stub vendor (stub/apis/shopping.lua) sells as the test says.

The window (WowMCPShoppingFrame) is read as text, without colours and icons, like the chat.
"""

import asyncio
import json
import sys
import time

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

from wow_mcp import app, kinds, server
from wow_mcp.tools import shopping

PUBLISH_SCRIPT = """
import asyncio, json, sys
from wow_mcp import game
from wow_mcp.tools import shopping
game.running_folders = lambda proc=None: set()  # the stub game waits for this script: it can't be asked anything
args = json.loads(sys.argv[1])
if "delete" in args:
    asyncio.run(shopping.delete_shopping_lists(**args["delete"]))
else:
    items = [shopping.ShoppingItem(**i) for i in args.pop("items", [])]
    asyncio.run(shopping.set_shopping_list(items=items, **args))
"""


def lua_json(value):
    """JSON for client.Publish, which passes it through the shell in single quotes."""
    return json.dumps(value).replace("'", "\\u0027")


HIDES = {"item_id": 4232, "name": "Medium Hide", "count": 100, "max_price": 55, "source": "auction"}
SALT = {"item_id": 4289, "name": "Salt", "count": 4}
THREAD = {"item_id": 2321, "name": "Fine Thread", "count": 2, "source": "vendor"}
GLOVES = {"item_id": 4253, "name": "Toughened Leather Gloves", "count": 2, "max_price": 10000}
BELTS = {"name": "Dark Leather Belts", "note": "For 4 belts", "items": [HIDES, SALT, THREAD]}

PRELUDE = (
    f"local BELTS = [[{lua_json(BELTS)}]]\n"
    + r"""
    -- Text as read: no colours, icons or link codes (Core.lua renders {item:...} as icon plus link).
    local function plain(text)
        return (tostring(text or ""):gsub("|c%x%x%x%x%x%x%x%x", ""):gsub("|r", ""):gsub("|T%d+:0|t ", "")
            :gsub("|Hitem:[^|]*|h%[(.-)%]|h", "%1"))
    end
    local function chat() return plain(table.concat(client.chat, "\n")) end
    local function has(text) return chat():find(text, 1, true) ~= nil end
    local function noErrors() assert(not has("error"), chat()) end
    local function list(json) return "[[" .. json .. "]]" end
    -- The window: whether it shows, its rows as "name | what it says | bought/count", its button and the line over it.
    local function win() return WowMCPShoppingFrame end
    local function shown() return win() ~= nil and win():IsShown() end
    local function rows()
        assert(shown(), "the Shopping window isn't showing")
        local lines = {}
        for _, row in ipairs(win().Rows) do
            if row:IsShown() then
                lines[#lines + 1] = plain(row.Text:GetText()) .. " | " .. plain(row.Info:GetText()) .. " | "
                    .. plain(row.Count:GetText())
            end
        end
        return table.concat(lines, "\n")
    end
    local function label() return win().Buy:IsShown() and plain(win().Buy:GetText()) or nil end
    local function ready() return win().Buy:IsShown() and win().Buy:IsEnabled() end
    local function hint() return win().Hint:IsShown() and win().Hint:GetText() or nil end
    local function buy() client.Click(win().Buy) end
    -- Ticks until the Buy button can be clicked and says something matching pattern; what it says.
    local function untilOffer(pattern, ticks)
        for _ = 1, ticks or 40 do
            if shown() and ready() and label():find(pattern) then return label() end
            client.Tick()
        end
        error("no offer " .. pattern .. ": the button says " .. tostring(shown() and label()) .. "\n" .. (shown() and rows() or ""))
    end
    local function money() return client.stats.money end
    local function db() return WowMCPDB.shopping end
    -- What the game tells get_shopping_lists.
    local function Ask(ns)
        local reply
        ns.Stream.Send = function(_, value) reply = value end
        ns.Answer(5, ns.Kinds.STATE)
        return reply.shopping
    end
    local VENDOR = { name = "Wenna Silkbeard", npc = 3003, items = {
        { id = 2321, price = 100 }, { id = 4289, price = 250, stack = 5 }, { id = 4340, price = 350, stock = 1 },
        { id = 159, price = 25 },
    } }
    local function setUp()
        local ns = client.LoadAddon()
        client.Wait()
        client.Publish(BELTS)
        client.Wait(4)
        return ns
    end
"""
)


@pytest.fixture
def game(addons, run_client, tmp_path, monkeypatch):
    script = tmp_path / "publish_shopping.py"
    script.write_text(PUBLISH_SCRIPT)
    monkeypatch.setenv("WOWMCP_PUBLISH", f"{sys.executable} {script}")
    return lambda lua: run_client(PRELUDE + lua)


def test_a_list_shows_and_nothing_is_bought_without_a_click(game):
    """A new list is said in the chat and listed by /mcp shop. At a vendor and at the auction house the window shows
    what a click would buy, and however long the player stands there, nothing is bought."""
    game(r"""
        local ns = setUp()
        assert(has("New shopping list: Dark Leather Belts (3 items). Its Buy button shows at a vendor or the auction "
            .. "house; /mcp shop lists it."), chat())
        assert(not shown(), "nowhere to buy yet")
        SlashCmdList.WOWMCP("shop")
        assert(has("1. Dark Leather Belts (3 of 3 items still to buy)") and has("Medium Hide 0/100 (max 55c each)")
            and has("Fine Thread 0/2"), chat())
        assert(shown() and label() == nil, "no Buy button away from a vendor and the auction house")
        assert(hint() == "Buy these at a vendor or the auction house: the Buy button shows there.", hint())
        assert(rows() == table.concat({
            "Dark Leather Belts |  | 0/3",
            "Medium Hide | max 55c each | 0/100",
            "Salt |  | 0/4",
            "Fine Thread | from a vendor | 0/2",
        }, "\n"), rows())
        -- Our own frame, with its position kept by us.
        assert(win().parent == UIParent and win().strata == "HIGH")
        SlashCmdList.WOWMCP("shop hide")
        assert(not shown())

        -- A vendor that sells two of them: there by itself, with what a click would cost. The salt comes five at a time.
        local before = money()
        client.OpenMerchant(VENDOR)
        client.Wait(40)
        assert(shown() and label() == "Buy from this vendor · 4s 50c" and ready(), label())
        assert(rows() == table.concat({
            "Dark Leather Belts |  | 0/3",
            "Medium Hide | auction house only | 0/100",
            "Salt | 50c each here | 0/4",
            "Fine Thread | 1s each here | 0/2",
        }, "\n"), rows())
        assert(#client.vendorBuys == 0 and money() == before, "bought without a click")
        client.CloseMerchant()
        client.Tick()
        assert(not shown())
        -- A vendor with nothing of the lists: no window.
        client.OpenMerchant({ name = "Innkeeper", npc = 6740, items = { { id = 159, price = 25 } } })
        client.Wait(4)
        assert(not shown())
        client.CloseMerchant()

        -- The auction house: what the next click would buy, and nothing more happens.
        client.OpenAuctionHouse()
        assert(untilOffer("Medium Hide") == "Buy 40 Medium Hide · 18s 70c", label())
        client.Wait(60)
        assert(label() == "Buy 40 Medium Hide · 18s 70c" and ready(), label())
        assert(hint() == "One purchase per click: the game takes no more.", hint())
        assert(#client.ah.purchases == 0 and #client.ah.forbidden == 0 and #client.ah.bought == 0 and money() == before)
        assert(next(db().lists[next(db().lists)].bought) == nil)
        noErrors()
    """)


def test_a_vendor_in_one_click(game):
    """One click buys everything of the lists the vendor sells, as far as the money, the stock and the price limits
    go; it's counted when it reaches the bags."""
    game(r"""
        local ns = setUp()
        local before = money()
        client.OpenMerchant(VENDOR)
        client.Wait(4)
        buy()
        -- Two threads, and five salt for the four wanted: it's sold five at a time.
        assert(#client.vendorBuys == 2 and client.vendorBuys[1].item == 4289 and client.vendorBuys[1].quantity == 5)
        assert(client.vendorBuys[2].item == 2321 and client.vendorBuys[2].quantity == 2)
        assert(label() == "Buying…" and not ready(), label())
        client.Wait(3)
        assert(money() == before - 450 and C_Item.GetItemCount(2321) == 2 and C_Item.GetItemCount(4289) == 5)
        assert(has("Bought 5 Salt.") and has("Bought 2 Fine Thread."), chat())
        assert(rows() == table.concat({
            "Dark Leather Belts |  | 2/3",
            "Medium Hide | auction house only | 0/100",
            "Salt | bought | 5/4",
            "Fine Thread | bought | 2/2",
        }, "\n"), rows())
        assert(label() == "Nothing to buy from this vendor" and not ready(), label())
        -- No second purchase from more clicks' worth of waiting, and the list stays: the hides are still to buy.
        client.Wait(20)
        assert(#client.vendorBuys == 2 and not has("everything's bought"))
        local told = Ask(ns)
        assert(told.at == "vendor" and #told.lists == 1 and #told.lists[1].bought == 2 and next(told.gone) == nil)
        client.CloseMerchant()
        noErrors()
    """)


def test_a_vendor_within_stock_price_limit_money_and_bags(game):
    """What the vendor has too few of, sells for more than the list allows or not for money isn't bought; with too
    little money the click buys what it can; and what doesn't fit in the bags isn't counted."""
    game(r"""
        local ns = client.LoadAddon()
        client.Wait()
        client.Publish([[{"name": "Odds", "items": [
            {"item_id": 4340, "name": "Gray Dye", "count": 3},
            {"item_id": 2321, "name": "Fine Thread", "count": 2, "max_price": 90},
            {"item_id": 5976, "name": "Guild Tabard", "count": 1},
            {"item_id": 159, "name": "Refreshing Spring Water", "count": 300}]}]])
        client.Wait(4)
        client.stats.money = 2000
        client.OpenMerchant({ name = "Wenna Silkbeard", npc = 3003, items = {
            { id = 2321, price = 100 }, { id = 4340, price = 350, stock = 1 },
            { id = 5976, price = 0, locked = true, costs = { { 2, "Honor Token" } } }, { id = 159, price = 25 },
        } })
        client.Wait(4)
        assert(rows() == table.concat({
            "Odds |  | 0/4",
            "Gray Dye | 3s 50c each here | 0/3",
            "Fine Thread | 1s each: over your max | 0/2",
            "Guild Tabard | not for money here | 0/1",
            "Refreshing Spring Water | 25c each here | 0/300",
        }, "\n"), rows())
        -- The one dye in stock, and the water the rest of the money buys (66 of 300), 20 at a time.
        assert(label() == "Buy from this vendor · 20s" and hint() == "You can't afford all of it: this buys what you can.")
        buy()
        client.Wait(3)
        assert(money() == 0 and C_Item.GetItemCount(4340) == 1 and C_Item.GetItemCount(2321) == 0, money())
        assert(C_Item.GetItemCount(159) - 5 == 66, C_Item.GetItemCount(159))
        for _, b in ipairs(client.vendorBuys) do assert(b.quantity <= 20 and b.item ~= 2321 and b.item ~= 5976) end
        assert(label() == "Not enough money" and not ready(), label())
        client.CloseMerchant()

        -- Full bags: the vendor takes no money, nothing is counted, and the chat says so.
        client.stats.money = 5000
        client.bagsFull = true
        client.OpenMerchant({ name = "Wenna Silkbeard", npc = 3003, items = { { id = 2321, price = 80 } } })
        client.Wait(4)
        assert(label() == "Buy from this vendor · 1s 60c", label())
        buy()
        client.Wait(12)
        assert(money() == 5000 and has("Only 0 of 2 Fine Thread reached your bags (are they full?)."), chat())
        assert(label() == "Buy from this vendor · 1s 60c" and ready(), label())
        noErrors()
    """)


def test_the_auction_house_a_click_a_purchase(game):
    """Each click buys one thing, the cheapest of what's still to buy and never over the list's price: a stackable
    item as many as go at once, another item one auction. Everything goes out on the Browse view, on a click."""
    game(r"""
        local ns = client.LoadAddon()
        client.Wait()
        client.Publish([[{"name": "Leather", "items": [
            {"item_id": 4232, "name": "Medium Hide", "count": 100, "max_price": 55},
            {"item_id": 2321, "name": "Fine Thread", "count": 2},
            {"item_id": 4253, "name": "Toughened Leather Gloves", "count": 2, "max_price": 12000},
            {"item_id": 4289, "name": "Salt", "count": 4}]}]])
        client.Wait(4)
        local before = money()
        client.OpenAuctionHouse()
        -- The hides under 55c: 30 at 45c and the 10 at 52c that aren't the player's own.
        assert(untilOffer("Medium Hide") == "Buy 40 Medium Hide · 18s 70c", label())
        assert(rows():find("Medium Hide | 40 for 18s 70c | 0/100", 1, true), rows())
        buy()
        assert(label() == "Buying…" and not ready(), label())
        -- Looked up again after it: what's left costs 60c, over the limit. No thread is listed. On to the gloves:
        -- the cheapest with a buyout that isn't the player's own.
        assert(untilOffer("Gloves") == "Buy Toughened Leather Gloves · 95s", label())
        assert(money() == before - 1870 and has("Bought 40 Medium Hide for 18s 70c."), chat())
        assert(rows() == table.concat({
            "Leather |  | 0/4",
            "Medium Hide | 60c each: over your max | 40/100",
            "Fine Thread | none listed | 0/2",
            "Toughened Leather Gloves | 95s | 0/2",
            "Salt |  | 0/4",
        }, "\n"), rows())
        buy()
        assert(untilOffer("Gloves") == "Buy Toughened Leather Gloves · 1g 20s", label())
        assert(has("Bought 1 Toughened Leather Gloves for 95s."), chat())
        buy()
        assert(untilOffer("Salt") == "Buy 4 Salt · 1s 52c", label())
        buy()
        client.Wait(8)
        assert(money() == before - 1870 - 9500 - 12000 - 152, before - money())
        assert(label() == "Nothing more to buy here" and not ready(), label())
        assert(rows() == table.concat({
            "Leather |  | 2/4",
            "Medium Hide | 60c each: over your max | 40/100",
            "Fine Thread | none listed | 0/2",
            "Toughened Leather Gloves | bought | 2/2",
            "Salt | bought | 4/4",
        }, "\n"), rows())

        -- Four clicks, four purchases: each started by a click on the Browse view; only a stackable item's price
        -- is confirmed without one, as the game allows. Nothing was forbidden, and nothing went out twice.
        local kinds = {}
        for _, p in ipairs(client.ah.purchases) do
            kinds[#kinds + 1] = p.kind
            assert(p.mode == "Buy", p.kind)
        end
        assert(table.concat(kinds, ",") == "start,confirm,bid,bid,start,confirm", table.concat(kinds, ","))
        assert(#client.ah.forbidden == 0 and #client.ah.bought == 4 and client.ah.dropped == 0)
        assert(client.ah.bought[1].count == 40 and client.ah.bought[1].paid == 1870)
        -- What the game tells the server.
        local told = Ask(ns)
        assert(told.at == "auction" and #told.lists == 1 and #told.lists[1].bought == 3)
        noErrors()
    """)


def test_a_bought_list_removes_itself(game):
    """Everything on a list bought: it's gone from the window, with a line in the chat, and the server is told."""
    game(r"""
        local ns = client.LoadAddon()
        client.Wait()
        client.Publish([[{"name": "Dyes", "items": [{"item_id": 4340, "name": "Gray Dye", "count": 3},
            {"item_id": 2321, "name": "Fine Thread", "count": 1}]}]])
        client.Wait(4)
        client.OpenMerchant({ name = "Wenna Silkbeard", npc = 3003, items = { { id = 2321, price = 100 } } })
        client.Wait(4)
        buy()
        client.Wait(3)
        client.CloseMerchant()
        assert(not has("everything's bought"))
        client.OpenAuctionHouse()
        assert(untilOffer("Gray Dye") == "Buy 3 Gray Dye · 6s 30c", label())
        local sounds = #client.sounds
        buy()
        client.Wait(6)
        assert(has("Shopping list Dyes: everything's bought. The list is removed."), chat())
        assert(not shown() and #client.sounds == sounds + 1)
        local told = Ask(ns)
        assert(next(told.lists) == nil and #told.gone == 1 and told.gone[1].how == "bought" and told.gone[1].id > 0)
        SlashCmdList.WOWMCP("shop")
        assert(has("No shopping lists. Ask your AI to make one!"), chat())
        -- The auction house's own lookups go on once nothing is on offer.
        client.Wait(30)
        assert(#client.AddonSearches() > 3, #client.AddonSearches())
        noErrors()
    """)


def test_a_price_that_moved_is_never_paid(game):
    """Between the look and the click the cheap ones sell: the game quotes more than the button said, so the purchase
    is given up and offered again at the price it is now, or not at all if that's over the limit. An auction that's
    gone is the same."""
    game(r"""
        local ns = client.LoadAddon()
        client.Wait()
        client.Publish([[{"name": "Leather", "items": [
            {"item_id": 4232, "name": "Medium Hide", "count": 20, "max_price": 55},
            {"item_id": 4253, "name": "Toughened Leather Gloves", "count": 1}]}]])
        client.Wait(4)
        local before = money()
        client.OpenAuctionHouse()
        assert(untilOffer("Medium Hide") == "Buy 20 Medium Hide · 9s", label())
        -- Someone buys 25 of the 30 at 45c.
        client.ah.listings[4232].results[1].quantity = 5
        buy()
        assert(untilOffer("Medium Hide") == "Buy 15 Medium Hide · 7s 45c", label())
        assert(money() == before and #client.ah.bought == 0, "paid a price the button didn't say")
        -- Now the rest at 45c and 52c go too: 60c is over the limit, so no hides. The gloves' cheapest auction is
        -- bought by someone else after the look: the click finds it gone, and the next one is offered.
        client.ah.listings[4232].results = { { price = 60, quantity = 40 } }
        buy()
        assert(untilOffer("Gloves") == "Buy Toughened Leather Gloves · 95s", label())
        assert(rows():find("Medium Hide | 60c each: over your max | 0/20", 1, true), rows())
        table.remove(client.ah.listings[4253].results, 2)
        buy()
        assert(untilOffer("Gloves") == "Buy Toughened Leather Gloves · 1g 20s", label())
        assert(money() == before and #client.ah.bought == 0)
        buy()
        client.Wait(6)
        assert(money() == before - 12000 and #client.ah.bought == 1 and rows():find("Gloves | bought | 1/1", 1, true))
        assert(#client.ah.forbidden == 0)
        noErrors()
    """)


def test_buying_waits_for_the_browse_view_and_the_other_lookups_wait_for_it(game):
    """While the player looks at an item or sells, the button can't be clicked. While a purchase is on offer, the
    auction house's other lookups wait, so the click's message can go; they go on when the window is closed."""
    game(r"""
        local ns = setUp()
        client.OpenAuctionHouse()
        untilOffer("Medium Hide")
        client.Wait(20)
        -- Only the hides were looked up (and maybe one more that was already on its way): the rest waits.
        local n = #client.AddonSearches()
        assert(n <= 2 and client.AddonSearches()[1] == 4232, table.concat(client.AddonSearches(), ","))
        local panel = plain(WowMCPAuctionPanel.Text:GetText())
        assert(panel:find("^Waiting for your shopping list's Buy button · %d prices? left$"), panel)

        client.ViewAuctionItem(783)
        client.Wait(4)
        assert(label() == "Buy 40 Medium Hide · 18s 70c" and not ready(), label())
        assert(hint() == "Go back to the Browse view to buy.", hint())
        assert(not pcall(buy) and #client.ah.purchases == 0)
        client.BackToBrowse()
        client.Wait(2)
        assert(ready())

        -- Closed with its X: nothing is looked up for it, and the other lookups go on.
        client.Click(win().Close)
        assert(not shown())
        client.Wait(30)
        assert(#client.AddonSearches() > n + 2 and #client.ah.purchases == 0, #client.AddonSearches())
        -- /mcp shop brings it back, with the offer.
        SlashCmdList.WOWMCP("shop show")
        assert(untilOffer("Medium Hide") == "Buy 40 Medium Hide · 18s 70c")
        buy()
        client.Wait(6)
        assert(#client.ah.bought == 1 and #client.ah.disturbed == 0 and #client.ah.forbidden == 0)
        noErrors()
    """)


def test_lists_change_and_keep_what_is_bought(game):
    """The AI changes a list: what's bought of an item stays counted. Lowering a count to what's bought finishes the
    list; the player can remove one; the server deleting one takes it away. A /reload changes nothing."""
    game(r"""
        local function Reload()
            for _, t in ipairs({ client.loaded, client.tickers, client.timers, client.frames, client.chat,
                                 client.fontStrings }) do
                wipe(t)
            end
            WowMCPShoppingFrame, WowMCPAuctionPanel, WowMCPAuctionScanButton, AuctionHouseFrame = nil, nil, nil, nil
            return client.LoadAddon()
        end
        local ns = setUp()
        client.OpenMerchant(VENDOR)
        client.Wait(4)
        buy()
        client.Wait(3)
        client.CloseMerchant()
        -- More thread, fewer hides, and a second list.
        client.Publish([[{"name": "dark leather belts", "items": [
            {"item_id": 2321, "name": "Fine Thread", "count": 5, "source": "vendor"},
            {"item_id": 4232, "name": "Medium Hide", "count": 10, "max_price": 55, "source": "auction"}]}]])
        client.Wait(4)
        client.Publish([[{"name": "Dyes", "items": [{"item_id": 4340, "name": "Gray Dye", "count": 1}]}]])
        client.Wait(4)
        assert(has("Shopping list changed: Dark Leather Belts (2 of 3 items still to buy)") and has("New shopping list: Dyes"))
        SlashCmdList.WOWMCP("shop")
        assert(rows() == table.concat({
            "Dark Leather Belts |  | 1/3",
            "Medium Hide | max 55c each | 0/10",
            "Salt | bought | 5/4",
            "Fine Thread | from a vendor | 2/5",
            "Dyes |  | 0/1",
            "Gray Dye |  | 0/1",
        }, "\n"), rows())

        -- A /reload: the same lists, the same counts, and not a word.
        ns = Reload()
        client.Wait(4)
        assert(not has("shopping list"), chat())
        SlashCmdList.WOWMCP("shop show")
        assert(rows():find("Fine Thread | from a vendor | 2/5", 1, true) and rows():find("Dyes |  | 0/1", 1, true), rows())

        -- The player removes the second list; the server still sends it, and is told it's gone.
        SlashCmdList.WOWMCP("shop remove dyes")
        assert(has("Shopping list removed: Dyes") and not rows():find("Dyes"), rows())
        local told = Ask(ns)
        assert(#told.lists == 1 and #told.gone == 1 and told.gone[1].how == "removed")
        -- Taking the hides off and asking for no more thread than there is: nothing left, so the list is done.
        client.Publish([[{"name": "Dark Leather Belts", "remove_item_ids": [4232], "items": [
            {"item_id": 2321, "name": "Fine Thread", "count": 2, "source": "vendor"}]}]])
        client.Wait(4)
        assert(has("Shopping list Dark Leather Belts: everything's bought. The list is removed."), chat())
        assert(not shown())
        -- Deleted by the server: gone without a word, and forgotten here.
        client.Publish([[{"delete": {"all": true}}]])
        client.Wait(4)
        assert(next(db().lists) == nil and next(Ask(ns).gone) == nil)
        noErrors()
    """)


# The tools, without a game: what's sent, and what's made of the game's answers.


def run(coro):
    return asyncio.run(coro)


def item(**fields):
    return shopping.ShoppingItem(**fields)


def sent():
    return app.transport().load_state()["shopping"]


def test_lists_are_made_changed_and_deleted(addons):
    """The game isn't running here: nothing can be asked or checked, and everything is still sent for later."""
    text = run(shopping.set_shopping_list("Dark Leather Belts", [item(**HIDES), item(**SALT)], note="For 4  belts"))
    assert text.startswith("Made the shopping list 'Dark Leather Belts': 2 item(s), 2 still to buy; 1 list(s) in game "
                           "now.\n- 100 x {item:4232:Medium Hide}, at most 55c each, from the auction house only\n"
                           "- 4 x {item:4289:Salt}\n"), text
    assert "Nothing is bought without their click." in text and "one click at a vendor" in text
    assert "The item IDs weren't checked against the game." in text and "isn't running" in text
    first = sent()
    assert first["lists"] == [{"id": first["id"], "rev": first["id"], "name": "Dark Leather Belts", "note": "For 4 belts",
                               "items": [{"item": 4232, "name": "Medium Hide", "count": 100, "max": 55, "from": "auction"},
                                         {"item": 4289, "name": "Salt", "count": 4, "max": None, "from": None}]}]
    inbox = (addons / "WowMCP" / "Inbox.lua").read_text()
    assert "shopping = {" in inbox and 'from = "auction"' in inbox and "max = 55" in inbox

    # The same name in another case: that list. Items merge by ID, in place; new ones go at the end.
    text = run(shopping.set_shopping_list("dark leather belts", [item(item_id=4289, name="Salt", count=8), item(**THREAD)]))
    assert text.startswith("Changed the shopping list 'Dark Leather Belts': 3 item(s), 3 still to buy; 1 list(s)"), text
    belts = sent()["lists"][0]
    assert [(i["item"], i["count"]) for i in belts["items"]] == [(4232, 100), (4289, 8), (2321, 2)]
    assert belts["id"] == first["id"] and belts["rev"] == sent()["id"] and belts["note"] == "For 4 belts"
    # Sent again as it is: the same rev, so the game takes nothing up again.
    run(shopping.set_shopping_list("Dark Leather Belts", [item(**THREAD)]))
    assert sent()["lists"][0]["rev"] == belts["rev"] and sent()["id"] > belts["rev"]
    # Items taken off, the note removed; then all of them swapped.
    run(shopping.set_shopping_list("Dark Leather Belts", remove_item_ids=[4232, 9999], note=""))
    belts = sent()["lists"][0]
    assert [i["item"] for i in belts["items"]] == [4289, 2321] and belts["note"] is None and belts["rev"] == sent()["id"]
    run(shopping.set_shopping_list("Dark Leather Belts", [item(**GLOVES)], replace=True))
    assert [i["item"] for i in sent()["lists"][0]["items"]] == [4253]

    # A second list; deleting by name, in any case; then all.
    run(shopping.set_shopping_list("Dyes", [item(item_id=4340, name="Gray Dye", count=3)]))
    assert [x["name"] for x in sent()["lists"]] == ["Dark Leather Belts", "Dyes"]
    assert run(shopping.delete_shopping_lists(["dyes"])).startswith("Deleted 1 shopping list(s): Dyes.")
    assert [x["name"] for x in sent()["lists"]] == ["Dark Leather Belts"]
    assert run(shopping.delete_shopping_lists(all=True)).startswith("Deleted 1 shopping list(s): Dark Leather Belts.")
    assert sent()["lists"] == []


def test_what_cannot_be_a_list(addons):
    run(shopping.set_shopping_list("Dyes", [item(item_id=4340, name="Gray Dye", count=3)]))
    before = sent()
    for coro, said in (
        (shopping.set_shopping_list("Dyes", [item(**SALT), item(**SALT)]), "Each item once"),
        (shopping.set_shopping_list("Belts"), "There's no shopping list 'Belts': give its items to make it. The lists: 'Dyes'."),
        (shopping.set_shopping_list("Dyes", remove_item_ids=[4340]), "That leaves the list empty"),
        (shopping.set_shopping_list("Dyes", [item(item_id=i, name=f"Item {i}", count=1) for i in range(1, 41)]),
         "That makes 41 items; at most 40 a list."),
        (shopping.delete_shopping_lists(), "Give the names of the lists to delete, or all=True."),
        (shopping.delete_shopping_lists(["Belts"]), "No shopping list 'Belts'. The lists: 'Dyes'."),
    ):
        with pytest.raises(ToolError, match=said.replace("(", r"\(").replace(")", r"\)").replace(".", r"\.")):
            run(coro)
    assert sent() == before, "a refused change sent something"
    for n in range(2, 11):
        run(shopping.set_shopping_list(f"List {n}", [item(**SALT)]))
    with pytest.raises(ToolError, match="There are 10 shopping lists already"):
        run(shopping.set_shopping_list("One more", [item(**SALT)]))
    for bad in ({"count": 0}, {"count": 10001}, {"max_price": 0}, {"source": "bank"}, {"item_id": 0}, {"name": ""},
                {"price": 5}):
        with pytest.raises(ValidationError):
            item(**{**SALT, **bad})


def test_item_ids_are_checked_against_the_game(addons, monkeypatch):
    """A wrong item ID would buy the wrong thing: with the game running, each ID's name is looked up first."""
    names = {4232: "Medium Hide", 4289: "Rock Salt", 2321: None}

    class Found:
        def __init__(self, item_id):
            self.item_id, self.name = item_id, names.get(item_id)
            self.status = "unknown" if item_id not in names else ("ok" if self.name else "loading")

    class Reply:
        def __init__(self, ids):
            self.items = [Found(i) for i in ids]

    async def look_up(ids):
        return Reply(ids)

    async def request(kind):
        return {"shopping": {"lists": {}, "gone": {}}}, "World of Warcraft: Forever"

    monkeypatch.setattr(shopping, "delivery_note", lambda: "")
    monkeypatch.setattr(shopping, "request", request)
    monkeypatch.setattr(shopping.item_tools, "look_up", look_up)
    with pytest.raises(ToolError) as refused:
        run(shopping.set_shopping_list("Belts", [item(**HIDES), item(**SALT), item(item_id=77, name="Fine Thread", count=2)]))
    assert str(refused.value).startswith("Nothing was sent: these items have another item's ID in this game.\n"
                                         "item 4289 is Rock Salt, not Salt\nitem 77 (Fine Thread) isn't in this game\n")
    assert "shopping" not in app.transport().load_state()
    # The name in another case is the same item; one the game is still loading goes through, with a note.
    text = run(shopping.set_shopping_list("Belts", [item(item_id=4232, name="medium hide", count=5), item(**THREAD)]))
    assert text.startswith("Made the shopping list 'Belts': 2 item(s)") and text.endswith(
        "Item 2321 couldn't be checked against the game."), text


def test_what_the_game_says_is_bought(addons, monkeypatch):
    """get_shopping_lists: what's bought of each list, as the game counts it; a list that's gone there (everything
    bought, or removed by the player) is named once and forgotten, and its name then makes a new list."""
    run(shopping.set_shopping_list("Dark Leather Belts", [item(**HIDES), item(**SALT)]))
    run(shopping.set_shopping_list("Dyes", [item(item_id=4340, name="Gray Dye", count=3)]))
    run(shopping.set_shopping_list("Thread", [item(**THREAD)]))
    belts, dyes, thread = (x["id"] for x in sent()["lists"])
    latest = sent()["id"]
    # Not running: the lists as sent, without counts.
    asleep = run(shopping.get_shopping_lists())
    assert asleep.game is None and [x.name for x in asleep.lists] == ["Dark Leather Belts", "Dyes", "Thread"]
    assert asleep.lists[0].items[0].bought is None and asleep.lists[0].items_left is None
    assert asleep.note.startswith("As last sent, without what's bought: the game couldn't be asked (")

    answer = {"id": latest, "at": "auction", "lists": [{"id": belts, "rev": belts, "bought": [{"item": 4232, "n": 40}]}],
              "gone": [{"id": dyes, "how": "bought", "at": 1}, {"id": thread, "how": "removed", "at": 2}]}

    async def request(kind):
        assert kind == kinds.STATE
        return {"shopping": answer}, "World of Warcraft: Forever 1.60.1"

    monkeypatch.setattr(shopping, "delivery_note", lambda: "")
    monkeypatch.setattr(shopping, "request", request)
    result = run(shopping.get_shopping_lists())
    assert result.game.startswith("World of Warcraft: Forever") and result.player_at == "auction" and result.note is None
    assert result.finished == ["Dyes (everything bought)", "Thread (removed by the player)"]
    (only,) = result.lists
    assert (only.name, only.items_left) == ("Dark Leather Belts", 2)
    assert [(i.item_id, i.count, i.bought, i.left, i.max_price, i.source) for i in only.items] == [
        (4232, 100, 40, 60, 55, "auction"), (4289, 4, 0, 4, None, None)]
    # Forgotten without sending anything; asked again, they aren't news.
    assert [x["id"] for x in sent()["lists"]] == [belts] and sent()["id"] == latest
    assert run(shopping.get_shopping_lists()).finished == []

    # The finished list's name makes a new list, with nothing bought; a changed one says what's bought of it.
    async def look_up(ids):
        raise ToolError("the game is busy")

    monkeypatch.setattr(shopping.item_tools, "look_up", look_up)
    text = run(shopping.set_shopping_list("Dyes", [item(item_id=4340, name="Gray Dye", count=1)]))
    assert text.startswith("Made the shopping list 'Dyes': 1 item(s), 1 still to buy; 2 list(s) in game now."), text
    assert "The item IDs weren't checked against the game: the game is busy" in text
    assert sent()["lists"][1]["id"] not in (dyes, thread, belts)
    text = run(shopping.set_shopping_list("Dark Leather Belts", [item(item_id=4232, name="Medium Hide", count=40)]))
    assert "2 item(s), 1 still to buy" in text and "- 40 x {item:4232:Medium Hide} (40 bought)" in text, text

    # An older addon in game has no such section: said, and nothing is taken for gone.
    async def old(kind):
        return {"goals": {}}, "World of Warcraft: Forever 1.60.1"

    monkeypatch.setattr(shopping, "request", old)
    result = run(shopping.get_shopping_lists())
    assert len(result.lists) == 2 and "doesn't know shopping lists yet" in result.note and result.finished == []
    # The game has an older payload: said.
    answer.update(id=latest - 1, gone=[])
    monkeypatch.setattr(shopping, "request", request)
    assert "hasn't received the newest lists yet" in run(shopping.get_shopping_lists()).note


def test_agents_are_told_the_player_clicks(addons):
    instructions = server.create_server().instructions
    for said in ("set_shopping_list", "Nothing is ever bought without their click", "never say it buys by itself",
                 "at the auction house each click buys one thing", "max_price", "removes itself in game"):
        assert said in instructions, said
    names = {fn.__name__ for fn, _ in app.TOOLS}
    assert {"set_shopping_list", "get_shopping_lists", "delete_shopping_lists"} <= names


def test_shopping_tools_live(live_game, tmp_path):
    """Every tool against the game: a list is made, the player buys it from a vendor with one click, and the list is
    gone; then another is made and deleted."""
    visit = tmp_path / "visit"
    setup = f"""
        -- The player goes to the vendor once the test says so, and clicks Buy.
        C_Timer.NewTicker(0.5, function()
            local f = io.open([[{visit}]])
            if f and not client.visited then
                f:close()
                client.visited = true
                client.OpenMerchant({{ name = "Wenna Silkbeard", npc = 3003, items = {{ {{ id = 2321, price = 100 }},
                    {{ id = 4289, price = 50 }} }} }})
                C_Timer.After(1.5, function() client.Click(WowMCPShoppingFrame.Buy) end)
            end
        end)
    """
    with live_game(setup, seconds=25):
        text = run(shopping.set_shopping_list("Belts", [item(**SALT), item(**THREAD)], note="For 4 belts"))
        assert text.startswith("Made the shopping list 'Belts': 2 item(s), 2 still to buy; 1 list(s) in game now."), text
        assert "weren't checked" not in text and "couldn't be asked" not in text, text
        lists = run(shopping.get_shopping_lists())
        assert lists.game.startswith("World of Warcraft: Forever") and lists.note is None and lists.finished == []
        assert [(i.name, i.count, i.bought, i.left) for i in lists.lists[0].items] == [("Salt", 4, 0, 4), ("Fine Thread", 2, 0, 2)]
        assert lists.player_at is None and lists.lists[0].note == "For 4 belts"

        visit.write_text("")
        for _ in range(30):
            lists = run(shopping.get_shopping_lists())
            if lists.finished:
                break
            time.sleep(0.3)
        assert lists.finished == ["Belts (everything bought)"] and lists.lists == [], lists
        assert app.transport().load_state()["shopping"]["lists"] == []

        # A wrong ID is refused by the game's own name for it.
        with pytest.raises(ToolError, match="item 4289 is Salt, not Medium Hide"):
            run(shopping.set_shopping_list("Hides", [item(item_id=4289, name="Medium Hide", count=5)]))
        text = run(shopping.set_shopping_list("Hides", [item(**HIDES)]))
        assert text.startswith("Made the shopping list 'Hides'"), text
        assert run(shopping.delete_shopping_lists(["Hides"])) == "Deleted 1 shopping list(s): Hides."
        assert run(shopping.get_shopping_lists()).lists == []
