-- WowMCP shopping lists: lists of things to buy, from the AI (payload key "shopping", set_shopping_list tool), e.g.
-- "Dark Leather Belts: 20 Medium Hide, 4 Salt, 2 Fine Thread". A window lists them with what's still to buy, and
-- at a vendor or the auction house its Buy button buys what's there:
--   * At a vendor, one click buys everything on the lists that the vendor sells (BuyMerchantItem).
--   * At the auction house, one click buys one thing, the cheapest first: the game takes one purchase per click
--     (C_AuctionHouse.PlaceBid and StartCommoditiesPurchase need the player's own click or key press). The
--     button says what the click buys and for how much, and moves on to the next once that's bought.
-- Nothing is ever bought without the player's click: not on opening a vendor or the auction house, and not
-- from a timer or an event. An item can have a highest price per item (max), which is never passed, and a place
-- to buy it (from: "auction" or "vendor"; otherwise wherever the player is).
--
-- What's bought through the button is counted per item (at a vendor: what reached the bags). When everything
-- on a list is bought, the list is removed; the server forgets it the next time it asks (STATE section
-- "shopping", which also says what's bought of the others).
--
-- At the auction house an item's auctions are looked up right before its purchase is offered, through
-- Auction.lua (so on the Browse view only, and counted with its other lookups), and its other lookups wait
-- while a purchase is on offer: the click needs the game's one message at a time. A stackable item
-- (commodity) is bought as the game's own window does it: the purchase is started, the game quotes the price,
-- and it's confirmed if that's no more than the button said, else given up and offered again at the new price.

local _, ns = ...

local Shopping = {}
ns.Shopping = Shopping

local TICK_EVERY = 0.5
local SEARCH_TIMEOUT = 8  -- seconds without an item's auctions: on to the next item
local BUY_TIMEOUT = 10    -- seconds without an answer to a purchase: it's given up
local PENDING_TIMEOUT = 4 -- seconds for what was bought from a vendor to reach the bags
local MAX_FAILS = 3       -- purchases of an item that may fail in a visit before it's left alone
local MAX_CALLS = 40      -- BuyMerchantItem calls per item and click
local MAX_ROWS = 14
local WIDTH, PAD, ROW, HEADER, BUTTON = 340, 8, 16, 20, 24
local INFO_WIDTH, COUNT_WIDTH, INDENT = 124, 46, 8
local GREEN, GREY, WHITE, GOLD, RED = "|cff33ff33", "|cff808080", "|cffffffff", "|cffffd100", "|cffff6060"
local DONE_SOUND = { "UI_AUTO_QUEST_COMPLETE", 23404 } -- SOUNDKIT name, ID

local lists = {}  -- parsed, in payload order: { id, rev, name, note, items = { { item, name, count, max, from } } }
local received    -- the payload being shown
local vendor      -- the vendor window open now: { sells = { [item ID] = { index, price, stack, stock, locked } },
                  -- pending = { { list, item, name, want, got, at } } (asked of the vendor, on its way to the bags),
                  -- had = { [item ID] = how many the bags had at the last look } }
local ah          -- the auction house open now: { skip, fails, searching, offer, buying }
local view = {}   -- byHand: shown with /mcp shop; at: the visit (vendor or ah) it came up at by itself; closed: the
                  -- visit the player closed it at
local window, problem, reported
local Layout

-- WowMCPDB.shopping: { id = the payload announced, lists = { [list id] = { rev, bought = { [item ID] = n },
-- done = unix time (everything bought: gone), removed = unix time (the player removed it) } },
-- window = { point, relativePoint, x, y } }
local function DB()
	local db = WowMCPDB.shopping or {}
	WowMCPDB.shopping = db
	db.lists, db.window = db.lists or {}, db.window or {}
	return db
end

local function State(list)
	local db = DB()
	local st = db.lists[list.id] or { rev = list.rev }
	db.lists[list.id] = st
	st.bought = st.bought or {}
	return st
end

local function Report(err)
	problem = tostring(err)
	if problem ~= reported then
		reported = problem
		ns.Print("|cffff6060Shopping list error:|r " .. ns.Escape(problem))
	end
end

local function Money(copper)
	return ns.Goals.Money(copper)
end

local function ItemName(e)
	local ok, name = pcall(C_Item.GetItemNameByID, e.item)
	return ok and type(name) == "string" and name ~= "" and name or e.name or ("item " .. e.item)
end

-- An item with its icon, in its quality colour (Core.lua); in chat, as a link.
local function ItemRef(e, forChat)
	local token = string.format("{item:%d:%s}", e.item, (tostring(e.name or ""):gsub("[{}|\n:]", "")))
	if forChat then return token end
	return ns.RenderItems(token)
end

-- The lists still to buy from.
local function Live()
	local live = {}
	for _, list in ipairs(lists) do
		local st = State(list)
		if not (st.done or st.removed) then live[#live + 1] = list end
	end
	return live
end

local function Bought(list, e)
	return State(list).bought[e.item] or 0
end

local function Left(list, e)
	return math.max(0, e.count - Bought(list, e))
end

local function ItemsLeft(list)
	local left = 0
	for _, e in ipairs(list.items) do
		if Left(list, e) > 0 then left = left + 1 end
	end
	return left
end

local function Finish(list)
	State(list).done = time()
	pcall(PlaySound, SOUNDKIT and SOUNDKIT[DONE_SOUND[1]] or DONE_SOUND[2], "Master")
	ns.Print(string.format("%sShopping list %s: everything's bought. The list is removed.|r", GREEN, ns.Escape(list.name)))
end

-- n more of an item are bought; the list goes when that was the last of it.
local function Credit(list, e, n)
	local st = State(list)
	if st.done or st.removed or n <= 0 then return end
	st.bought[e.item] = (st.bought[e.item] or 0) + n
	if ItemsLeft(list) == 0 then Finish(list) end
end

local function Find(listID, itemID)
	for _, list in ipairs(Live()) do
		if list.id == listID then
			for _, e in ipairs(list.items) do
				if e.item == itemID then return list, e end
			end
		end
	end
end

---------------------------------------------------------------------------
-- At a vendor
---------------------------------------------------------------------------

local function ReadVendor()
	local sells = {}
	for i = 1, GetMerchantNumItems() do
		local itemID = GetMerchantItemID(i)
		local ok, info = pcall(C_MerchantFrame.GetItemInfo, i)
		if itemID and ok and type(info) == "table" and not sells[itemID] then
			local costs = info.hasExtendedCost and (GetMerchantItemCostInfo(i) or 0) > 0
			sells[itemID] = {
				index = i, price = info.price or 0, stack = math.max(info.stackCount or 1, 1), stock = info.numAvailable or -1,
				locked = info.isPurchasable == false or costs or false,
			}
		end
	end
	vendor.sells = sells
end

-- What's on its way to the bags of an item of a list, from a click a moment ago.
local function Pending(list, e)
	local n = 0
	for _, p in ipairs(vendor and vendor.pending or {}) do
		if p.list == list.id and p.item == e.item then n = n + p.want - p.got end
	end
	return n
end

-- Why this vendor's item isn't bought for a list's entry; nil if it can be.
local function VendorRefuses(e, s)
	if s.locked then return "not for money here" end
	if e.max and s.price / s.stack > e.max then return Money(s.price / s.stack) .. " each: over your max" end
	if s.stock == 0 then return "sold out here" end
end

-- What a click buys here: { lines = { { list, entry, index, stack, qty, cost } }, total, short = { [entry] = true } }.
-- In the lists' order, each as far as the money and the vendor's stock go; sold in stacks, a stack more than
-- asked for rather than too few.
local function VendorPlan()
	local plan, money, used = { lines = {}, total = 0, short = {} }, GetMoney(), {}
	for _, list in ipairs(Live()) do
		for _, e in ipairs(list.items) do
			local s = vendor.sells[e.item]
			local left = Left(list, e) - Pending(list, e)
			if s and e.from ~= "auction" and left > 0 and not VendorRefuses(e, s) then
				local stacks = math.ceil(left / s.stack)
				if s.stock > 0 then stacks = math.min(stacks, s.stock - (used[e.item] or 0)) end
				local afford = s.price > 0 and math.floor((money - plan.total) / s.price) or stacks
				if afford < stacks then plan.short[e], stacks = true, afford end
				if stacks > 0 then
					used[e.item] = (used[e.item] or 0) + stacks
					plan.lines[#plan.lines + 1] = { list = list, entry = e, index = s.index, stack = s.stack, qty = stacks * s.stack,
						cost = stacks * s.price }
					plan.total = plan.total + stacks * s.price
				end
			end
		end
	end
	return plan
end

-- The Buy button's click at a vendor: everything of the plan, as the vendor's own window buys (so many at a
-- time as the item stacks to). Counted when it reaches the bags.
local function BuyFromVendor()
	if not vendor or vendor.pending[1] then return end
	local lines = VendorPlan().lines
	for _, line in ipairs(lines) do vendor.had[line.entry.item] = C_Item.GetItemCount(line.entry.item) end
	for _, line in ipairs(lines) do
		local most = math.max(tonumber(GetMerchantItemMaxStack(line.index)) or line.stack, line.stack)
		most = math.floor(most / line.stack) * line.stack
		local left, calls = line.qty, 0
		while left > 0 and calls < MAX_CALLS do
			local n = math.min(left, most)
			BuyMerchantItem(line.index, n)
			left, calls = left - n, calls + 1
		end
		table.insert(vendor.pending, { list = line.list.id, item = line.entry.item, name = line.entry.name,
			want = line.qty - left, got = 0, at = GetTime() })
	end
end

-- What was asked of the vendor as it reaches the bags, each purchase in turn; what hasn't after a while wasn't
-- bought (full bags, say).
local function CountPending()
	if not vendor or not vendor.pending[1] then return end
	local gained = {} -- item ID -> what reached the bags since the last look and isn't a purchase's yet
	for _, p in ipairs(vendor.pending) do
		if gained[p.item] == nil then
			local have = C_Item.GetItemCount(p.item)
			gained[p.item] = math.max(have - (vendor.had[p.item] or have), 0)
			vendor.had[p.item] = have
		end
		local n = math.min(gained[p.item], p.want - p.got)
		if n > 0 then
			gained[p.item], p.got = gained[p.item] - n, p.got + n
			local list, e = Find(p.list, p.item)
			if list then Credit(list, e, n) end
		end
	end
	for i = #vendor.pending, 1, -1 do
		local p = vendor.pending[i]
		if p.got >= p.want or GetTime() - p.at > PENDING_TIMEOUT then
			local item = ItemRef(p, true)
			if p.got > 0 then ns.Print(string.format("%sBought %d|r %s%s.|r", GREY, p.got, item, GREY)) end
			if p.got < p.want then
				ns.Print(string.format("%sOnly %d of %d|r %s%s reached your bags (are they full?).|r", RED, p.got, p.want,
					item, RED))
			end
			table.remove(vendor.pending, i)
		end
	end
end

-- Whether this vendor sells something still to buy.
local function VendorHasSome()
	for _, list in ipairs(Live()) do
		for _, e in ipairs(list.items) do
			if vendor.sells[e.item] and e.from ~= "auction" and Left(list, e) > 0 then return true end
		end
	end
	return false
end

---------------------------------------------------------------------------
-- At the auction house
---------------------------------------------------------------------------

-- The next item to buy there, in the lists' order: not one this visit couldn't get.
local function NextAuctionItem()
	for _, list in ipairs(Live()) do
		for _, e in ipairs(list.items) do
			if e.from ~= "vendor" and Left(list, e) > 0 and not ah.skip[e.item] then return list, e end
		end
	end
end

local function AuctionHasSome()
	for _, list in ipairs(Live()) do
		for _, e in ipairs(list.items) do
			if e.from ~= "vendor" and Left(list, e) > 0 then return true end
		end
	end
	return false
end

-- A stackable item: the cheapest of it, as many as are still to buy, under the entry's max and within the
-- player's money. The player's own auctions don't count: the game doesn't sell them their own.
local function CommodityOffer(e, left)
	local rows, listed = {}, 0
	for i = 1, C_AuctionHouse.GetNumCommoditySearchResults(e.item) do
		local r = C_AuctionHouse.GetCommoditySearchResultInfo(e.item, i)
		local available = r and r.quantity - (r.numOwnerItems or 0) or 0
		if available > 0 then
			rows[#rows + 1] = { price = r.unitPrice, count = available }
			listed = listed + available
		end
	end
	if listed == 0 then return nil, "none listed" end
	table.sort(rows, function(a, b) return a.price < b.price end)
	local qty, total, money, poor = 0, 0, GetMoney(), false
	for _, r in ipairs(rows) do
		if qty >= left or (e.max and r.price > e.max) then break end
		local take = math.min(r.count, left - qty)
		local afford = math.floor((money - total) / r.price)
		if afford < take then take, poor = afford, true end
		if take <= 0 then break end
		qty, total = qty + take, total + take * r.price
	end
	if qty == 0 then
		if poor then return nil, "not enough money" end
		return nil, Money(rows[1].price) .. " each: over your max"
	end
	return { kind = "commodity", item = e.item, qty = qty, total = total }
end

-- Another item, sold one to an auction: the cheapest buyout.
local function ItemOffer(e, key)
	local best, cheapest, listed = nil, nil, 0
	for i = 1, C_AuctionHouse.GetNumItemSearchResults(key) do
		local r = C_AuctionHouse.GetItemSearchResultInfo(key, i)
		if r and not r.containsOwnerItem and not r.containsAccountItem and (r.quantity or 0) > 0 then
			listed = listed + r.quantity
			local price = r.buyoutAmount
			if price and price > 0 then
				if not cheapest or price < cheapest then cheapest = price end
				if (not e.max or price <= e.max) and (not best or price < best.total) then
					best = { kind = "item", item = e.item, qty = 1, total = price, auctionID = r.auctionID }
				end
			end
		end
	end
	if listed == 0 then return nil, "none listed" end
	if not cheapest then return nil, "only bids, no buyout" end
	if not best then return nil, Money(cheapest) .. ": over your max" end
	if best.total > GetMoney() then return nil, "not enough money" end
	return best
end

local Advance

-- An item's auctions arrived (our lookup's, or the player's own search of it).
local function Found(itemID, commodity, key)
	if not ah or not ah.searching or ah.searching.item ~= itemID then return end
	ah.searching = nil
	local list, e = NextAuctionItem()
	if not (list and e.item == itemID) then return Advance() end
	local offer, why
	if commodity then
		offer, why = CommodityOffer(e, Left(list, e))
	else
		offer, why = ItemOffer(e, key)
	end
	if offer then
		offer.list, offer.name = list.id, ItemName(e)
		ah.offer = offer
	else
		ah.skip[itemID] = why
	end
	Advance()
end

-- A purchase that didn't go through: offered again from a fresh look, a few times.
local function Failed(why)
	local b = ah.buying
	ah.buying = nil
	if b.stage ~= "bid" then pcall(C_AuctionHouse.CancelCommoditiesPurchase) end
	ah.fails[b.item] = (ah.fails[b.item] or 0) + 1
	if ah.fails[b.item] >= MAX_FAILS then
		ah.skip[b.item] = why
		ns.Print(string.format("%sCouldn't buy|r %s%s: %s.|r", RED, ItemRef({ item = b.item, name = b.name }, true), RED, why))
	end
	Advance()
end

local function Succeeded()
	local b = ah.buying
	ah.buying = nil
	ah.fails[b.item] = nil
	ns.Print(string.format("%sBought %d|r %s%s for|r %s%s.|r", GREY, b.qty, ItemRef({ item = b.item, name = b.name }, true),
		GREY, Money(b.total), GREY))
	local list, e = Find(b.list, b.item)
	if list then Credit(list, e, b.qty) end
	Advance()
end

-- Looks up the next item to buy, when nothing is on offer or being bought. Sends nothing but a lookup.
function Advance()
	if not ns.Auction.IsOpen() then
		ah = nil
		return
	end
	ah = ah or { skip = {}, fails = {} }
	local now = GetTime()
	if view.closed == ah and not ah.buying then return end -- the player closed the window here: nothing is looked up
	if ah.buying then
		if now - ah.buying.at > BUY_TIMEOUT then Failed("the auction house didn't answer") end
		return
	end
	if ah.offer then
		-- Still wanted? The list may have changed, or gone.
		local list, e = NextAuctionItem()
		if list and list.id == ah.offer.list and e.item == ah.offer.item and Left(list, e) >= ah.offer.qty then return end
		ah.offer = nil
	end
	if ah.searching then
		-- Lookups wait while the player looks at an item or sells (Auction.lua): that's no missing answer.
		if not ns.Auction.Safe() then ah.searching.at = now end
		if now - ah.searching.at < SEARCH_TIMEOUT then return end
		if ah.searching.again then ah.skip[ah.searching.item] = "no answer from the auction house" end
		ah.searching = { item = ah.searching.item, again = true }
	end
	local list, e = NextAuctionItem()
	if list and ns.Auction.Search(e.item) then
		ah.searching = { item = e.item, at = now, again = ah.searching and ah.searching.item == e.item and ah.searching.again }
	else
		ah.searching = nil
	end
end

-- Whether a click can buy the offer now: the game takes one auction house message at a time, and ours only go
-- out while Blizzard's window shows its Browse view (Auction.lua).
local function CanBuy()
	return ah ~= nil and ah.offer ~= nil and not ah.buying and ns.Auction.Safe()
		and C_AuctionHouse.IsThrottledMessageSystemReady() and true or false
end

-- The Buy button's click at the auction house: the one purchase on offer.
local function BuyAtAuction()
	if not CanBuy() then return end
	local offer = ah.offer
	if offer.total > GetMoney() then
		ah.offer, ah.skip[offer.item] = nil, "not enough money"
		return
	end
	ah.offer, ah.buying = nil, offer
	offer.at = GetTime()
	if offer.kind == "commodity" then
		offer.stage = "quote"
		C_AuctionHouse.StartCommoditiesPurchase(offer.item, offer.qty)
	else
		offer.stage = "bid"
		C_AuctionHouse.PlaceBid(offer.auctionID, offer.total)
	end
end

-- The answers to a purchase of ours; the player's own purchases bring the same events, with none of ours out.
local function PurchaseEvent(event, arg1, arg2)
	local b = ah and ah.buying
	if not b then return end
	if event == "COMMODITY_PRICE_UPDATED" then
		if b.stage ~= "quote" then return end
		if (tonumber(arg2) or math.huge) <= b.total then
			b.stage, b.at = "confirm", GetTime()
			C_AuctionHouse.ConfirmCommoditiesPurchase(b.item, b.qty)
		else
			Failed("its price went up")
		end
	elseif event == "COMMODITY_PRICE_UNAVAILABLE" then
		if b.stage == "quote" then Failed("the auction house had no price for it") end
	elseif event == "COMMODITY_PURCHASE_SUCCEEDED" then
		if b.stage == "confirm" then Succeeded() end
	elseif event == "COMMODITY_PURCHASE_FAILED" then
		if b.stage == "confirm" then Failed("the purchase failed") end
	elseif event == "AUCTION_HOUSE_PURCHASE_COMPLETED" then
		if b.stage == "bid" and arg1 == b.auctionID then Succeeded() end
	elseif event == "AUCTION_HOUSE_SHOW_ERROR" then
		if b.stage == "bid" then Failed("the auction was gone") end
	end
end

---------------------------------------------------------------------------
-- The window
---------------------------------------------------------------------------

-- Where the player is buying: "vendor", "auction" or nil.
local function Where()
	return vendor and "vendor" or (ah and "auction") or nil
end

-- What a row says about its item here, with its colour.
local function Info(list, e)
	if Left(list, e) == 0 then return "bought", GREEN end
	if vendor then
		if Pending(list, e) > 0 then return "buying…", WHITE end
		if e.from == "auction" then return "auction house only", GREY end
		local s = vendor.sells[e.item]
		if not s then return "not sold here", GREY end
		local refused = VendorRefuses(e, s)
		if refused then return refused, RED end
		return Money(s.price / s.stack) .. " each here", WHITE
	end
	if ah then
		if e.from == "vendor" then return "vendor only", GREY end
		if ah.skip[e.item] then return ah.skip[e.item], RED end
		local offer = ah.offer or ah.buying
		if offer and offer.item == e.item and offer.list == list.id then
			return offer.qty > 1 and string.format("%d for %s", offer.qty, Money(offer.total)) or Money(offer.total), WHITE
		end
		if ah.searching and ah.searching.item == e.item then return "checking…", GREY end
		return "", GREY
	end
	if e.max then return "max " .. Money(e.max) .. " each", GREY end
	return e.from == "vendor" and "from a vendor" or (e.from == "auction" and "from the auction house") or "", GREY
end

-- The Buy button: its label, whether a click does something, and the line under the rows.
local function ButtonState()
	if vendor then
		if vendor.pending[1] then return "Buying…", false end
		local plan = VendorPlan()
		if #plan.lines == 0 then
			if next(plan.short) then return "Not enough money", false end
			return "Nothing to buy from this vendor", false
		end
		return "Buy from this vendor · " .. Money(plan.total), true,
			next(plan.short) and "You can't afford all of it: this buys what you can." or nil
	end
	if ah then
		if ah.buying then return "Buying…", false end
		if ah.offer then
			local o = ah.offer
			local label = string.format("Buy %s%s · %s", o.qty > 1 and (o.qty .. " ") or "", ns.Escape(o.name), Money(o.total))
			if not ns.Auction.Safe() then return label, false, "Go back to the Browse view to buy." end
			return label, CanBuy(), "One purchase per click: the game takes no more."
		end
		if ah.searching then return "Checking prices…", false end
		return "Nothing more to buy here", false
	end
end

local function Saved()
	return DB().window
end

-- Beside the vendor's or the auction house's window, until the player drags it somewhere of their own.
local function Anchor(f)
	local saved = Saved()
	local beside = (vendor and MerchantFrame) or (ah and AuctionHouseFrame) or nil
	if beside and not (beside.IsShown and beside:IsShown()) then beside = nil end
	local key = saved.point and "saved" or beside or "screen"
	if f.anchoredTo == key then return end
	f.anchoredTo = key
	f:ClearAllPoints()
	if saved.point then
		f:SetPoint(saved.point, UIParent, saved.relativePoint, saved.x, saved.y)
	elseif beside then
		f:SetPoint("TOPLEFT", beside, "TOPRIGHT", 8, -12)
	else
		f:SetPoint("RIGHT", UIParent, "RIGHT", -120, 60)
	end
end

local function TipLine(text, r, g, b)
	GameTooltip:AddLine(text, r or 0.8, g or 0.8, b or 0.8, true)
end

local function RowTooltip(row)
	local list, e = row.list, row.entry
	if not list then return end
	row.Hover:Show()
	GameTooltip:SetOwner(row, "ANCHOR_RIGHT")
	if not e then
		GameTooltip:SetText(ns.Escape(list.name), 1, 0.82, 0, 1, true)
		if list.note then TipLine(ns.ItemText(list.note), 1, 1, 1) end
		TipLine(string.format("%d of %d items still to buy. The list is removed when all are bought.", ItemsLeft(list),
			#list.items))
		TipLine("/mcp shop remove " .. row.number .. ": remove this list.", 0.4, 0.8, 1)
	else
		GameTooltip:SetText(ItemRef(e), 1, 1, 1, 1, true)
		TipLine(string.format("Buy %d: %d bought, %d to go.", e.count, Bought(list, e), Left(list, e)))
		if e.max then TipLine("Never for more than " .. Money(e.max) .. " each.") end
		if e.from then TipLine(e.from == "vendor" and "From a vendor only." or "From the auction house only.") end
		local info = Info(list, e)
		if info ~= "" and info ~= "bought" then TipLine((info:gsub("^%l", string.upper)) .. ".", 1, 1, 1) end
	end
	GameTooltip:Show()
end

local function CreateRow(f)
	local row = CreateFrame("Frame", nil, f)
	row:EnableMouse(true)
	row:SetSize(WIDTH - 2 * PAD, ROW)
	row.Hover = row:CreateTexture(nil, "BACKGROUND")
	row.Hover:SetAllPoints()
	row.Hover:SetColorTexture(1, 1, 1, 0.07)
	row.Hover:Hide()
	row.Text = row:CreateFontString(nil, "ARTWORK", "GameFontHighlightSmall")
	row.Text:SetJustifyH("LEFT")
	row.Text:SetWordWrap(false)
	row.Count = row:CreateFontString(nil, "ARTWORK", "GameFontHighlightSmall")
	row.Count:SetPoint("RIGHT", row, "RIGHT", 0, 0)
	row.Count:SetWidth(COUNT_WIDTH)
	row.Count:SetJustifyH("RIGHT")
	row.Count:SetWordWrap(false)
	row.Info = row:CreateFontString(nil, "ARTWORK", "GameFontHighlightSmall")
	row.Info:SetPoint("RIGHT", row.Count, "LEFT", -4, 0)
	row.Info:SetWidth(INFO_WIDTH)
	row.Info:SetJustifyH("RIGHT")
	row.Info:SetWordWrap(false)
	row:SetScript("OnEnter", RowTooltip)
	row:SetScript("OnLeave", function(self)
		self.Hover:Hide()
		GameTooltip:Hide()
	end)
	return row
end

local function CreateWindow()
	local f = CreateFrame("Frame", "WowMCPShoppingFrame", UIParent)
	f:SetSize(WIDTH, HEADER + PAD)
	f:SetFrameStrata("HIGH") -- over the vendor's and the auction house's windows when dragged onto them
	f:SetClampedToScreen(true)
	f:SetMovable(true)
	f:SetDontSavePosition(true) -- kept in WowMCPDB
	f:EnableMouse(true)
	f:RegisterForDrag("LeftButton")
	local bg = f:CreateTexture(nil, "BACKGROUND")
	bg:SetAllPoints()
	bg:SetColorTexture(0, 0, 0, 0.75)
	f.Title = f:CreateFontString(nil, "ARTWORK", "GameFontNormal")
	f.Title:SetPoint("TOPLEFT", f, "TOPLEFT", PAD, -PAD + 3)
	f.Title:SetText("Shopping")
	local ok, close = pcall(CreateFrame, "Button", nil, f, "UIPanelCloseButtonNoScripts")
	if not ok then
		close = CreateFrame("Button", nil, f)
		close:SetNormalTexture("Interface\\Buttons\\UI-Panel-MinimizeButton-Up")
	end
	close:SetSize(20, 20)
	close:SetPoint("TOPRIGHT", f, "TOPRIGHT", -2, 0)
	close:SetScript("OnClick", function() Shopping.Hide() end)
	f.Close = close
	f.More = f:CreateFontString(nil, "ARTWORK", "GameFontDisableSmall")
	f.Hint = f:CreateFontString(nil, "ARTWORK", "GameFontDisableSmall")
	f.Hint:SetWidth(WIDTH - 2 * PAD)
	f.Hint:SetJustifyH("LEFT")
	f.Hint:SetWordWrap(true)
	local made, buy = pcall(CreateFrame, "Button", nil, f, "UIPanelButtonTemplate")
	if not made then
		buy = CreateFrame("Button", nil, f)
		local box = buy:CreateTexture(nil, "BACKGROUND")
		box:SetAllPoints()
		box:SetColorTexture(0.5, 0.1, 0.1, 0.9)
	end
	buy:SetNormalFontObject("GameFontNormalSmall")
	buy:SetHighlightFontObject("GameFontHighlightSmall")
	buy:SetDisabledFontObject("GameFontDisableSmall")
	buy:SetSize(WIDTH - 2 * PAD, BUTTON)
	-- The only place anything is bought from: the player's click.
	buy:SetScript("OnClick", function()
		local run = vendor and BuyFromVendor or BuyAtAuction
		local done, err = pcall(run)
		if not done then Report(err) end
		Layout()
	end)
	f.Buy = buy
	f.Rows = {}
	f:SetScript("OnDragStart", function(self) self:StartMoving() end)
	f:SetScript("OnDragStop", function(self)
		self:StopMovingOrSizing()
		local point, _, relativePoint, x, y = self:GetPoint(1)
		local saved = Saved()
		saved.point, saved.relativePoint, saved.x, saved.y = point, relativePoint, x, y
		self.anchoredTo = nil
	end)
	return f
end

-- The lists' lines: a header per list, then its items.
local function Lines()
	local lines = {}
	for n, list in ipairs(Live()) do
		lines[#lines + 1] = { list = list, number = n }
		for _, e in ipairs(list.items) do lines[#lines + 1] = { list = list, entry = e, number = n } end
	end
	return lines
end

local function FillRow(row, line)
	local list, e = line.list, line.entry
	row.list, row.entry, row.number = list, e, line.number
	row.Text:ClearAllPoints()
	if not e then
		row.Text:SetPoint("LEFT", row, "LEFT", 0, 0)
		row.Text:SetWidth(WIDTH - 2 * PAD - COUNT_WIDTH - 4)
		row.Text:SetText(GOLD .. ns.Escape(list.name) .. "|r")
		row.Info:SetText("")
		row.Count:SetText(GREY .. (#list.items - ItemsLeft(list)) .. "/" .. #list.items .. "|r")
		return
	end
	local done = Left(list, e) == 0
	row.Text:SetPoint("LEFT", row, "LEFT", INDENT, 0)
	row.Text:SetWidth(WIDTH - 2 * PAD - INDENT - COUNT_WIDTH - INFO_WIDTH - 8)
	row.Text:SetText(done and (GREY .. ns.Escape(ItemName(e)) .. "|r") or ItemRef(e))
	local info, colour = Info(list, e)
	row.Info:SetText(colour .. info .. "|r")
	row.Count:SetText((done and GREEN or WHITE) .. Bought(list, e) .. "/" .. e.count .. "|r")
end

-- Shown at a vendor or the auction house that has something of the lists, for the rest of that visit (so what
-- was bought there can be seen) or until closed; and when asked for.
local function Wanted()
	if #Live() == 0 then return false end
	if view.byHand then return true end
	local here = vendor or ah
	if not here or view.closed == here then return false end
	if view.at ~= here and ((vendor and VendorHasSome()) or (ah and AuctionHasSome())) then view.at = here end
	return view.at == here
end

function Layout()
	if not Wanted() then
		if window then window:Hide() end
		return
	end
	window = window or CreateWindow()
	local f = window
	Anchor(f)
	f:Show()
	local lines = Lines()
	for _, row in ipairs(f.Rows) do row:Hide() end
	local y = PAD + HEADER
	local shown = math.min(#lines, MAX_ROWS)
	for i = 1, shown do
		local row = f.Rows[i] or CreateRow(f)
		f.Rows[i] = row
		FillRow(row, lines[i])
		row:ClearAllPoints()
		row:SetPoint("TOPLEFT", f, "TOPLEFT", PAD, -y)
		row:Show()
		y = y + ROW
	end
	f.More:SetShown(#lines > shown)
	if #lines > shown then
		f.More:SetText(string.format("%d more: /mcp shop", #lines - shown))
		f.More:ClearAllPoints()
		f.More:SetPoint("TOPLEFT", f, "TOPLEFT", PAD + INDENT, -y)
		y = y + 12
	end
	local label, enabled, hint = ButtonState()
	hint = hint or (not label and "Buy these at a vendor or the auction house: the Buy button shows there.") or nil
	f.Hint:SetShown(hint ~= nil)
	if hint then
		f.Hint:SetText(hint)
		f.Hint:ClearAllPoints()
		f.Hint:SetPoint("TOPLEFT", f, "TOPLEFT", PAD, -y - 4)
		y = y + 4 + math.max(12, f.Hint:GetStringHeight() or 12)
	end
	f.Buy:SetShown(label ~= nil)
	if label then
		f.Buy:SetText(label)
		f.Buy:SetEnabled(enabled)
		f.Buy:ClearAllPoints()
		f.Buy:SetPoint("TOPLEFT", f, "TOPLEFT", PAD, -y - 6)
		y = y + 6 + BUTTON
	end
	f:SetHeight(y + PAD)
end

local function Redraw()
	local ok, err = pcall(Layout)
	if not ok then Report(err) end
end

---------------------------------------------------------------------------
-- What the player does
---------------------------------------------------------------------------

function Shopping.Show()
	view.byHand, view.closed = true, nil
	Redraw()
end

function Shopping.Hide()
	view.byHand, view.closed = nil, vendor or ah or nil
	Redraw()
end

-- A list by its number (as /mcp shop lists them) or its name.
local function FindList(arg)
	local live = Live()
	local n = tonumber(arg)
	if n then return live[math.floor(n)] end
	for _, list in ipairs(live) do
		if list.name:lower() == arg then return list end
	end
end

function Shopping.List()
	local live = Live()
	if #live == 0 then
		ns.Print("No shopping lists. Ask your AI to make one!")
		return
	end
	for n, list in ipairs(live) do
		ns.Print(string.format("%s%d. %s|r %s(%d of %d items still to buy)|r", GOLD, n, ns.Escape(list.name), GREY,
			ItemsLeft(list), #list.items))
		for _, e in ipairs(list.items) do
			ns.Print(string.format("   %s %d/%d%s", ItemRef(e, true), Bought(list, e), e.count,
				e.max and (GREY .. " (max " .. Money(e.max) .. GREY .. " each)|r") or ""))
		end
	end
	ns.Print(GREY .. "The Buy button is in the Shopping window, at a vendor or the auction house.|r")
end

function Shopping.Remove(arg)
	local list = FindList(arg)
	if not list then
		ns.Print("No shopping list " .. ns.Escape(arg) .. ". /mcp shop lists them.")
		return
	end
	State(list).removed = time()
	if ah then ah.offer = nil end
	ns.Print("Shopping list removed: " .. ns.Escape(list.name))
	Redraw()
end

local USAGE = "/mcp shop [show, hide, remove <n or name>] - your AI's shopping lists: list them and show their "
	.. "window (its Buy button buys at a vendor or the auction house, only when you click it), hide it, remove a list"

function Shopping.Command(rest)
	local word, arg = strtrim(tostring(rest or "")):lower():match("^(%S*)%s*(.-)$")
	if word == "" or word == "list" or word == "show" then
		if word ~= "show" then Shopping.List() end
		if #Live() > 0 or word == "show" then Shopping.Show() end
		if word == "show" and #Live() == 0 then ns.Print("No shopping lists. Ask your AI to make one!") end
	elseif word == "hide" then
		Shopping.Hide()
	elseif word == "remove" and arg ~= "" then
		Shopping.Remove(arg)
	else
		ns.Print(USAGE)
	end
end

---------------------------------------------------------------------------
-- Payload
---------------------------------------------------------------------------

local function ParseList(raw)
	if type(raw) ~= "table" or not tonumber(raw.id) then return end
	local list = { id = tonumber(raw.id), rev = tonumber(raw.rev) or 0, name = tostring(raw.name or "Shopping"),
		note = raw.note and tostring(raw.note) or nil, items = {} }
	local seen = {}
	for _, r in ipairs(type(raw.items) == "table" and raw.items or {}) do
		local itemID, count = type(r) == "table" and tonumber(r.item), type(r) == "table" and tonumber(r.count)
		if itemID and count and count >= 1 and not seen[itemID] then
			seen[itemID] = true
			list.items[#list.items + 1] = {
				item = itemID, name = r.name and tostring(r.name) or nil, count = math.floor(count), max = tonumber(r.max),
				from = (r.from == "vendor" or r.from == "auction") and r.from or nil,
			}
		end
	end
	return list.items[1] and list or nil
end

-- The same payload again (a /reload, or another feature's update) changes nothing and says nothing.
function Shopping.Receive(payload)
	if payload == received then return end
	received = payload
	local db = DB()
	local isNew = db.id ~= payload.id
	db.id = payload.id
	lists = {}
	local seen, fresh, changed = {}, {}, {}
	for _, raw in ipairs(type(payload.lists) == "table" and payload.lists or {}) do
		local list = ParseList(raw)
		if list and not seen[list.id] then
			seen[list.id] = true
			lists[#lists + 1] = list
			local st = db.lists[list.id]
			if not st then
				fresh[#fresh + 1] = list
				st = State(list)
			elseif st.rev ~= list.rev then
				-- The AI changed it: one that was finished or removed here is back, with what was bought of it.
				st.rev, st.done, st.removed = list.rev, nil, nil
				changed[#changed + 1] = list
			end
			st.bought = st.bought or {}
			local on = {}
			for _, e in ipairs(list.items) do on[e.item] = true end
			for itemID in pairs(st.bought) do
				if not on[itemID] then st.bought[itemID] = nil end
			end
		end
	end
	for id in pairs(db.lists) do
		if not seen[id] then db.lists[id] = nil end
	end
	if isNew then
		for _, list in ipairs(fresh) do
			ns.Print(string.format("New shopping list: %s%s|r %s(%d item%s). Its Buy button shows at a vendor or the auction "
				.. "house; /mcp shop lists it.|r", GOLD, ns.Escape(list.name), GREY, #list.items, #list.items == 1 and "" or "s"))
		end
		for _, list in ipairs(changed) do
			ns.Print(string.format("Shopping list changed: %s%s|r %s(%d of %d items still to buy)|r", GOLD, ns.Escape(list.name),
				GREY, ItemsLeft(list), #list.items))
		end
	end
	-- Nothing left of one (the AI lowered a count below what's bought): done.
	for _, list in ipairs(Live()) do
		if ItemsLeft(list) == 0 then Finish(list) end
	end
	if ah then ah.offer, ah.skip, ah.fails = nil, {}, {} end -- prices and maxes may have changed
	if #fresh > 0 or #changed > 0 then view.closed = nil end
	Layout()
end

-- For get_shopping_lists: what's bought of each list, and the ones that are gone here (bought, or removed by the
-- player) though the server still sends them.
local function Progress()
	local live, gone = {}, {}
	for _, list in ipairs(lists) do
		local st = State(list)
		if st.done or st.removed then
			gone[#gone + 1] = { id = list.id, how = st.done and "bought" or "removed", at = st.done or st.removed }
		else
			local bought = {}
			for _, e in ipairs(list.items) do
				if Bought(list, e) > 0 then bought[#bought + 1] = { item = e.item, n = Bought(list, e) } end
			end
			live[#live + 1] = { id = list.id, rev = list.rev, bought = bought }
		end
	end
	return { id = DB().id, lists = live, gone = gone, at = Where(), problem = problem }
end

---------------------------------------------------------------------------

local function Tick()
	if vendor then CountPending() end
	Advance()
	Layout()
end

local function Safely(fn, ...)
	local ok, err = pcall(fn, ...)
	if not ok then Report(err) end
end

ns.RegisterReceiver("shopping", function(payload)
	if type(payload) == "table" then Safely(Shopping.Receive, payload) end
end)
ns.RegisterSection(ns.Kinds.STATE, "shopping", Progress)
ns.RegisterCommand("shop", USAGE, Shopping.Command)
ns.OnLogin(function()
	C_Timer.NewTicker(TICK_EVERY, function() Safely(Tick) end)
	-- Auction.lua's own lookups wait while a purchase is on offer in the window, so the click's message can go.
	ns.Auction.Hold(function()
		return ah ~= nil and (ah.offer ~= nil or ah.buying ~= nil) and window ~= nil and window:IsShown()
	end)
end)

local events = CreateFrame("Frame")
for _, event in ipairs({
	"MERCHANT_SHOW", "MERCHANT_UPDATE", "MERCHANT_CLOSED", "BAG_UPDATE_DELAYED", "PLAYER_MONEY",
	"COMMODITY_SEARCH_RESULTS_UPDATED", "ITEM_SEARCH_RESULTS_UPDATED", "COMMODITY_PRICE_UPDATED",
	"COMMODITY_PRICE_UNAVAILABLE", "COMMODITY_PURCHASE_SUCCEEDED", "COMMODITY_PURCHASE_FAILED",
	"AUCTION_HOUSE_PURCHASE_COMPLETED", "AUCTION_HOUSE_SHOW_ERROR", "AUCTION_HOUSE_CLOSED",
	"AUCTION_HOUSE_THROTTLED_SYSTEM_READY", "AUCTION_HOUSE_THROTTLED_MESSAGE_SENT",
}) do
	pcall(events.RegisterEvent, events, event)
end
events:SetScript("OnEvent", function(_, event, arg1, arg2)
	Safely(function()
		if event == "MERCHANT_SHOW" then
			vendor = { sells = {}, pending = {}, had = {} }
			ReadVendor()
		elseif event == "MERCHANT_UPDATE" then
			if vendor then ReadVendor() end
		elseif event == "MERCHANT_CLOSED" then
			if vendor then CountPending() end
			vendor = nil
		elseif event == "BAG_UPDATE_DELAYED" then
			CountPending()
		elseif event == "COMMODITY_SEARCH_RESULTS_UPDATED" then
			if tonumber(arg1) then Found(arg1, true) end
		elseif event == "ITEM_SEARCH_RESULTS_UPDATED" then
			if type(arg1) == "table" and arg1.itemID then Found(arg1.itemID, false, arg1) end
		elseif event == "AUCTION_HOUSE_CLOSED" then
			ah = nil
		elseif event:find("^COMMODITY_P") or event == "AUCTION_HOUSE_PURCHASE_COMPLETED" or event == "AUCTION_HOUSE_SHOW_ERROR" then
			PurchaseEvent(event, arg1, arg2)
		end
		Layout()
	end)
end)

ns.OnItemsLoaded(Redraw) -- names shown before they loaded
