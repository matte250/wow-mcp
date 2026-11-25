-- Shopping lists (Shopping.lua): the player's clicks, and buying from a vendor. (Buying at the auction house is
-- in auction.lua, with the rest of its window.)
--
-- client.Click(frame) is the player clicking a button of the addon's: only one that's on show and enabled takes
-- it, like the client's, and for as long as its OnClick runs the call has a hardware event behind it
-- (client.hardware), which the auction house's purchase functions need.
--
-- BuyMerchantItem(index, quantity), as Blizzard's MerchantFrame.lua calls it: so many of the item, a multiple of
-- what the vendor sells at a time (stackCount) and at most GetMerchantItemMaxStack; without a quantity, one lot.
-- It needs no hardware event; client.vendorBuys lists every call: { item, quantity, hardware, at }. The money goes
-- at once (PLAYER_MONEY), a limited stock shrinks (numAvailable counts lots), and the items reach the bags a
-- moment later (BAG_UPDATE_DELAYED), onto a stack of theirs or into a free slot. Nothing is bought, without a word
-- to the addon, when the player can't pay, the stock has run out, the item isn't for money, or the bags are full
-- (client.bagsFull).

client.vendorBuys = {}
client.bagsFull = false

-- Whether a frame is on show: itself and everything it's in.
local function Visible(frame)
	while frame do
		if not frame:IsShown() then return false end
		frame = frame.parent
	end
	return true
end

function client.Click(frame, button)
	assert(frame, "nothing to click")
	assert(Visible(frame), "it isn't showing: " .. tostring(frame:GetText()))
	assert(frame:IsEnabled(), "it's disabled: " .. tostring(frame:GetText()))
	client.hardware = true
	local ok, err = pcall(frame.OnClick, frame, button or "LeftButton")
	client.hardware = false
	if not ok then error(err, 0) end
end

function GetMerchantItemMaxStack(index)
	local item = client.merchant and client.merchant.items[index]
	return item and (item.maxStack or 20) or 0
end

local function Stow(itemID, count)
	for bag = 0, 4 do
		for _, s in pairs(client.bags[bag] and client.bags[bag].slots or {}) do
			if s.id == itemID then
				s.count = (s.count or 1) + count
				client.Fire("BAG_UPDATE", bag)
				client.Fire("BAG_UPDATE_DELAYED")
				return
			end
		end
	end
	client.AddItem(itemID, count)
end

function BuyMerchantItem(index, quantity)
	local item = assert(client.merchant and client.merchant.items[index], "no such merchant item")
	local lot = item.stack or 1
	quantity = quantity or lot
	assert(quantity > 0 and quantity % lot == 0, "not a multiple of what's sold at a time: " .. quantity)
	assert(quantity <= math.max(GetMerchantItemMaxStack(index), lot), "more than a stack at a time: " .. quantity)
	table.insert(client.vendorBuys, { item = item.id, quantity = quantity, hardware = client.hardware == true, at = client.now })
	local lots = quantity / lot
	local cost = lots * item.price
	if item.locked or item.costs or client.bagsFull or client.stats.money < cost then return end
	if item.stock and item.stock < lots then return end
	client.stats.money = client.stats.money - cost
	if item.stock then item.stock = item.stock - lots end
	client.Fire("PLAYER_MONEY")
	local vendor = client.merchant
	C_Timer.After(0.2, function()
		Stow(item.id, quantity)
		if client.merchant == vendor then client.Fire("MERCHANT_UPDATE") end
	end)
end
