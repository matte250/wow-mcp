-- WowMCP tooltips: on item tooltips, what the item goes for at the auction house, and notes from the AI
-- (payload key "itemNotes").
--
-- Every tooltip built from tooltip data (bags, character frame, vendors, loot, chat links,
-- comparison tooltips) runs the post-calls registered for its data type after its own lines,
-- so one hook covers them all.
--
-- The price is the newer of two: what the game itself saw (Auction.lua: a full scan or a search, at the
-- player's last visits) and the online snapshot of the player's auction house (payload key "onlinePrices":
-- with Blizzard's API set up, the server sends each new one, about hourly). It shows the cheapest buyout
-- for one and how many are listed; with none listed, the last price either of them had and when; and for a
-- stack in the bags, what all of it comes to. Prices older than STALE say how old they are. Gear with a
-- random suffix ("of the Bear") has the price of its own suffix where a full scan kept it (the online
-- snapshot numbers suffixes differently), else the cheapest of any suffix, saying so.
-- /mcp prices tooltip off turns the lines off (WowMCPDB.tooltipPrices, for the account).

local _, ns = ...

local STALE = 2 * 3600 -- seconds: a snapshot is about an hour old at most while the server runs
local LABEL, PRICE, PAST = { 0.4, 0.8, 1 }, { 1, 1, 1 }, { 0.7, 0.7, 0.7 }

local notes = {} -- itemID -> text
local online     -- the payload: { id, at, realm, faction, data = ";item,price,listed;...", gone = ";item,price,at;..." }

local function ItemID(data)
	if type(data.id) == "number" then return data.id end
	local link = data.hyperlink
	return type(link) == "string" and tonumber(link:match("item:(%d+)")) or nil
end

-- Copper as the game shows money: with coin icons (or as it shows it in colourblind mode).
local function Coins(copper)
	copper = math.floor(copper + 0.5)
	if GetMoneyString then
		local ok, text = pcall(GetMoneyString, copper, true)
		if ok and type(text) == "string" then return text end
	end
	return ns.Goals.Money(copper)
end

-- An item's two fields in one of the payload's lists, as written (the first may be empty). The lists stay as
-- they came: thousands of items, of which a tooltip wants one.
local function Find(list, itemID)
	if type(list) ~= "string" then return nil end
	local _, comma = list:find(";" .. itemID .. ",", 1, true)
	if not comma then return nil end
	return list:match("^(%d*),(%d+);", comma + 1)
end

-- The online snapshot's price, shaped like Auction.Price's. It covers the whole auction house: an item it
-- doesn't have wasn't listed then.
local function OnlinePrice(itemID)
	if not online then return nil end
	local price, listed = Find(online.data, itemID)
	if listed then return { price = tonumber(price), listed = tonumber(listed), at = online.at, src = "online" } end
	local entry = { listed = 0, at = online.at, src = "online" }
	local last, when = Find(online.gone, itemID)
	if when then entry.last = { price = tonumber(last), at = tonumber(when) } end
	return entry
end

-- What's known of an item's price: the newer of the game's own and the online one. With none listed, last
-- is the latest price either of them had.
local function Price(itemID)
	local a, b = ns.Auction.Price(itemID), OnlinePrice(itemID)
	if not a or (b and b.at > a.at) then a, b = b, a end
	if a and b and (a.listed or 0) == 0 then
		local last = b.price and b or b.last
		if last and last.price and not (a.last and a.last.at >= last.at) then
			a.last = { price = last.price, at = last.at }
		end
	end
	return a
end

-- How many the tooltip's item is a stack of, for one in the bags or the bank (the game says which slot the
-- tooltip is of); 1 anywhere else.
local function StackCount(tooltip, itemID)
	local info = tooltip.GetProcessingTooltipInfo and tooltip:GetProcessingTooltipInfo()
	if type(info) ~= "table" or info.getterName ~= "GetBagItem" or type(info.getterArgs) ~= "table" then return 1 end
	local item = C_Container.GetContainerItemInfo(info.getterArgs[1], info.getterArgs[2])
	return item and item.itemID == itemID and tonumber(item.stackCount) or 1
end

local function AddPrice(tooltip, itemID, link)
	local entry, details = nil, {}
	local suffix = ns.Auction.SuffixKey(link)
	if suffix then
		entry = ns.Auction.SuffixPrice(itemID, suffix)
		details[1] = entry and "this suffix" or "any suffix"
	end
	entry = entry or Price(itemID)
	if not entry then return end
	local listed, value, color = entry.listed or 0, nil, PRICE
	if listed > 0 then
		details[#details + 1] = ns.Auction.Thousands(listed) .. " listed"
		if time() - entry.at > STALE then details[#details + 1] = ns.Auction.Ago(entry.at) end
		value = entry.price and Coins(entry.price) or "only bids"
	elseif entry.last and entry.last.price then
		details[#details + 1] = "none listed, last " .. ns.Auction.Ago(entry.last.at)
		value, color = Coins(entry.last.price), PAST
	else
		return -- never seen for sale: most of what can't be sold
	end
	tooltip:AddDoubleLine("Auction (" .. table.concat(details, ", ") .. ")", value, LABEL[1], LABEL[2], LABEL[3],
		color[1], color[2], color[3])
	local count = listed > 0 and entry.price and StackCount(tooltip, itemID) or 1
	if count > 1 then
		tooltip:AddDoubleLine("Auction, stack of " .. count, Coins(entry.price * count), LABEL[1], LABEL[2], LABEL[3],
			PRICE[1], PRICE[2], PRICE[3])
	end
end

local function AddLines(tooltip, data)
	-- pcall: restricted content can hand out secret values that can't be used as keys.
	local ok, itemID, text = pcall(function()
		local id = type(data) == "table" and ItemID(data) or nil
		return id, id and notes[id]
	end)
	if not (ok and itemID) then return end
	if WowMCPDB.tooltipPrices ~= false then pcall(AddPrice, tooltip, itemID, data.hyperlink) end
	if text then
		tooltip:AddLine("|cff33ff99AI:|r " .. ns.ItemText(text), 0.4, 0.8, 1, true)
	end
end

local function Receive(payload)
	if type(payload) ~= "table" then return end
	wipe(notes)
	local count = 0
	for _, note in ipairs(type(payload.notes) == "table" and payload.notes or {}) do
		if type(note) == "table" and type(note.item) == "number" and note.text then
			if not notes[note.item] then count = count + 1 end
			notes[note.item] = tostring(note.text)
		end
	end
	-- Announce each update once; a /reload restores the notes quietly.
	if payload.id == WowMCPDB.itemNotesId then return end
	WowMCPDB.itemNotesId = payload.id
	if count == 0 then
		ns.Print("Item notes cleared.")
	else
		ns.Print(string.format("Item notes updated: %d item(s) have a note on their tooltip.", count))
	end
end

-- Every payload carries the snapshot the server last sent. One of another realm's house, or the other
-- faction's, isn't this character's.
local function ReceivePrices(payload)
	online = nil
	if type(payload) ~= "table" or type(payload.data) ~= "string" or type(payload.at) ~= "number" then return end
	if payload.realm and payload.realm ~= GetRealmName() then return end
	if payload.faction and payload.faction ~= UnitFactionGroup("player") then return end
	online = payload
end

-- /mcp prices tooltip [on, off]
function ns.TooltipPrices(arg)
	if arg == "off" then
		WowMCPDB.tooltipPrices = false
	elseif arg == "on" then
		WowMCPDB.tooltipPrices = nil
	end
	if WowMCPDB.tooltipPrices == false then
		ns.Print("Auction prices on item tooltips are off. /mcp prices tooltip on brings them back.")
		return
	end
	local source = online and ("the online snapshot of your auction house (" .. ns.Auction.Ago(online.at) .. ")")
		or "no online snapshot (your AI's server sends one about hourly once Blizzard's API is set up)"
	ns.Print("Auction prices on item tooltips are on: the newer of what the game saw at the auction house and "
		.. source .. ". /mcp prices tooltip off hides them.")
end

if TooltipDataProcessor and TooltipDataProcessor.AddTooltipPostCall and Enum.TooltipDataType then
	TooltipDataProcessor.AddTooltipPostCall(Enum.TooltipDataType.Item, AddLines)
end

ns.RegisterReceiver("itemNotes", Receive)
ns.RegisterReceiver("onlinePrices", ReceivePrices)
