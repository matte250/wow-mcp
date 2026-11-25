"""Shopping lists: lists of things to buy that the AI makes, changes and deletes (payload key "shopping",
Shopping.lua). In game a window shows them, and its Buy button buys what's there at a vendor (everything the vendor
sells of them, in one click) or at the auction house (one purchase per click: the game takes no more). Nothing is
ever bought without the player's click.

The game counts what's bought and removes a list once everything on it is; it says so in the "shopping" section of
request kind STATE, and the server then forgets that list (nothing is sent for it: the game already has it gone).
"""

from typing import Annotated, Literal

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from wow_mcp import kinds
from wow_mcp.app import as_list, guidance, request, tool, transport
from wow_mcp.tools import items as item_tools
from wow_mcp.tools.messages import delivery_note
from wow_mcp.tools.stats import format_money

guidance(
    "When the player wants to buy several things (materials for a craft or a plan, stock for a flip, 'put that on a "
    "shopping list'), make a shopping list with set_shopping_list: what to buy by item ID and name, how many, and "
    "the most to pay per item (max_price, in copper) when it comes from the auction house. First check what they "
    "already have (get_inventory with include_bank=True) and what it costs (get_auction_prices, get_vendor_items), "
    "so the list is only what's missing and the price limits are sensible; say what the whole list will cost. The "
    "list shows in a Shopping window in game, and the player buys with its Buy button: at a vendor one click buys "
    "everything of the list that vendor sells; at the auction house each click buys one thing, cheapest first (the "
    "game takes one purchase per click). Nothing is ever bought without their click, so tell them where to go and to "
    "click Buy, and never say it buys by itself. A list removes itself in game once everything on it is bought. "
    "The same name again changes that list (items merge by item ID; remove_item_ids drops some; replace=True swaps "
    "them all), delete_shopping_lists deletes lists, and get_shopping_lists shows the lists with what's bought.",
    order=15,
)

MAX_LISTS = 10
MAX_ITEMS = 40  # per list
MAX_NAME = 40
SOURCES = {"auction": "the auction house", "vendor": "a vendor"}
HOW = (
    "The player buys with the Buy button of the Shopping window, which shows at a vendor that sells something of a "
    "list and at the auction house (/mcp shop shows it anywhere): one click at a vendor buys all of it that's sold "
    "there; at the auction house each click buys one thing, cheapest first. Nothing is bought without their click. "
    "A list removes itself once everything on it is bought."
)


class ShoppingItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: Annotated[int, Field(gt=0, description="The item's ID for this game version, e.g. 4232 for Medium Hide.")]
    name: Annotated[
        str,
        Field(min_length=1, max_length=80, description="The item's name. The game checks the ID against it, so a "
              "wrong ID can't buy another item."),
    ]
    count: Annotated[
        int,
        Field(ge=1, le=10000, description="How many to buy in all (not how many the player should end up with: take "
              "off what they already have)."),
    ]
    max_price: Annotated[
        int | None,
        Field(gt=0, description="The most to pay for one, in copper (10000 = 1g). It's never passed: what costs "
              "more isn't bought. Set it for auction house items, with some room over the current price; without "
              "it, the cheapest is bought whatever it costs."),
    ] = None
    source: Annotated[
        Literal["auction", "vendor"] | None,
        Field(description="Where to buy it: only at the auction house, or only from a vendor. Leave out to buy it "
              "wherever the player is."),
    ] = None


Name = Annotated[str, Field(min_length=1, max_length=MAX_NAME, description="The list's name, e.g. 'Dark Leather "
                            "Belts'. Names match in any case.")]


def _same(a: object, b: str) -> bool:
    return isinstance(a, str) and a.strip().casefold() == b.strip().casefold()


def _sent(state: dict) -> list[dict]:
    """The shopping lists as last sent: [{id, rev, name, note, items: [{item, name, count, max, from}]}]."""
    return [x for x in (state.get("shopping") or {}).get("lists") or [] if isinstance(x, dict)]


def _payload_item(i: ShoppingItem) -> dict:
    return {"item": i.item_id, "name": " ".join(i.name.split()), "count": i.count, "max": i.max_price, "from": i.source}


def _forget(gone: set[int]) -> None:
    """Drops the lists that are gone in game (bought, or removed by the player) from the server's state, so their
    names are free again. Nothing is sent for it: the game already has them gone."""
    if not gone:
        return
    t = transport()
    with t._locked():
        state = t.load_state()
        current = _sent(state)
        kept = [x for x in current if x.get("id") not in gone]
        if len(kept) != len(current):
            state["shopping"] = {"id": (state.get("shopping") or {}).get("id"), "lists": kept}
            t._save(state)


def _gone(game: dict) -> dict[int, str]:
    """The lists the game no longer has, though the server still sends them: id -> how they went."""
    return {int(g["id"]): str(g.get("how") or "removed") for g in as_list(game.get("gone"))
            if isinstance(g, dict) and isinstance(g.get("id"), (int, float))}


def _bought(game: dict) -> dict[int, dict[int, int]]:
    """What's bought per list and item, as the game counts it."""
    found: dict[int, dict[int, int]] = {}
    for entry in as_list(game.get("lists")):
        if isinstance(entry, dict) and isinstance(entry.get("id"), (int, float)):
            found[int(entry["id"])] = {
                int(b["item"]): int(b.get("n") or 0) for b in as_list(entry.get("bought"))
                if isinstance(b, dict) and isinstance(b.get("item"), (int, float))
            }
    return found


async def _ask() -> tuple[dict | None, str | None, str | None]:
    """The game's shopping section, its version, and why it couldn't be asked (then the section is None)."""
    if note := delivery_note():
        return None, None, note.strip()
    try:
        reply, version = await request(kinds.STATE)
    except ToolError as e:
        return None, None, str(e)
    game = reply.get("shopping")
    if not isinstance(game, dict):
        return None, version, ("The WowMCP addon in game doesn't know shopping lists yet: the player should install "
                               "the update and restart the game once.")
    return game, version, None


async def _check_items(items: list[ShoppingItem]) -> str:
    """Checks the item IDs against the game's own names (one lookup) and raises a ToolError listing the ones that are
    another item: a wrong ID would buy the wrong thing. Returns a note when they couldn't be checked."""
    if not items:
        return ""
    if delivery_note():  # not running, or another version: it can't answer
        return "The item IDs weren't checked against the game."
    named = {i.item_id: i.name for i in items}
    ids = list(named)
    try:
        found = (await item_tools.look_up(ids[:item_tools.MAX_ITEMS])).items
    except ToolError as e:
        return f"The item IDs weren't checked against the game: {e}"
    wrong = []
    for item in found:
        name = named[item.item_id]
        if item.status == "unknown":
            wrong.append(f"item {item.item_id} ({name}) isn't in this game")
        elif item.name and not _same(item.name, name):
            wrong.append(f"item {item.item_id} is {item.name}, not {name}")
    if wrong:
        raise ToolError(
            "Nothing was sent: these items have another item's ID in this game.\n" + "\n".join(wrong)
            + "\nFix the IDs and send the list again: get_inventory, get_vendor_items and get_auction_prices have the "
            "IDs of items the player has or has seen for sale, and get_item_details looks up any ID."
        )
    unchecked = [i.item_id for i in found if not i.name and i.status != "unknown"] + ids[item_tools.MAX_ITEMS:]
    return f"Item {', '.join(map(str, unchecked))} couldn't be checked against the game." if unchecked else ""


def _line(item: dict, bought: int | None) -> str:
    text = f"- {item['count']} x {{item:{item['item']}:{item.get('name') or ''}}}"
    if item.get("max"):
        text += f", at most {format_money(item['max'])} each"
    if item.get("from"):
        text += f", from {SOURCES.get(item['from'], item['from'])} only"
    if bought:
        text += f" ({bought} bought)"
    return text


@tool(
    annotations=ToolAnnotations(
        title="Make or change a shopping list in game", read_only_hint=False, destructive_hint=False,
        open_world_hint=False,
    )
)
async def set_shopping_list(
    name: Name,
    items: Annotated[
        list[ShoppingItem],
        Field(max_length=MAX_ITEMS, description="What to buy. On a list that exists they're added to it; one that's "
              "on it already (the same item ID) is changed."),
    ] = [],
    remove_item_ids: Annotated[
        list[Annotated[int, Field(gt=0)]], Field(description="Items to take off the list, by item ID.")
    ] = [],
    replace: Annotated[
        bool, Field(description="Swap the list's items for these, instead of adding to them.")
    ] = False,
    note: Annotated[
        str | None,
        Field(max_length=200, description="Shown with the list, e.g. what it's for. An empty text removes it."),
    ] = None,
) -> str:
    """Make a shopping list in game, or change one: what to buy by item ID, how many, the most to pay per item and
    where. It shows in the Shopping window, whose Buy button buys it at a vendor (everything of it the vendor sells,
    in one click) or at the auction house (one purchase per click, cheapest first, never over max_price). Nothing is
    bought without the player's click. The game counts what's bought; what's already bought of an item stays counted
    when the list changes, and the list removes itself once everything is bought. Item IDs are checked against the
    game's names first."""
    ids = [i.item_id for i in items]
    if len(set(ids)) != len(ids):
        raise ToolError("Each item once: give the whole count in one entry.")
    game, _, unasked = await _ask()
    if game is not None:
        _forget(set(_gone(game)))  # finished or removed in game: the name makes a new list
    checked = await _check_items(items)
    result: dict = {}

    def change(state: dict, seq: int) -> None:
        current = _sent(state)
        found = next((x for x in current if _same(x.get("name"), name)), None)
        made = found is None
        if made:
            if not items:
                raise ToolError(f"There's no shopping list {name!r}: give its items to make it. "
                                + (f"The lists: {', '.join(repr(x.get('name')) for x in current)}." if current
                                   else "There are none yet."))
            if len(current) >= MAX_LISTS:
                raise ToolError(f"There are {len(current)} shopping lists already, the most there can be. "
                                "delete_shopping_lists removes some first.")
            found = {"id": seq, "rev": seq, "name": " ".join(name.split()), "items": []}
            current.append(found)
        before = [dict(i) for i in found.get("items") or [] if isinstance(i, dict)]
        new = {i.item_id: _payload_item(i) for i in items}
        if replace:
            merged = list(new.values())
        else:
            merged = [new.pop(i["item"], i) for i in before if i.get("item") not in remove_item_ids]
            merged += list(new.values())
        if not merged:
            raise ToolError("That leaves the list empty: delete_shopping_lists removes a list.")
        if len(merged) > MAX_ITEMS:
            raise ToolError(f"That makes {len(merged)} items; at most {MAX_ITEMS} a list. Make a second list.")
        old_note = found.get("note")
        if note is not None:
            found["note"] = " ".join(note.split()) or None
        if merged != before or found.get("note") != old_note:
            found["rev"] = seq  # the game takes a changed list up again, with what's bought of it
        found["items"] = merged
        state["shopping"] = {"id": seq, "lists": current}
        result.update(made=made, list=found, total=len(current))

    transport().publish(change)
    found = result["list"]
    bought = _bought(game).get(found["id"], {}) if game else {}
    left = sum(1 for i in found["items"] if bought.get(i["item"], 0) < i["count"])
    lines = [_line(i, bought.get(i["item"])) for i in found["items"]]
    notes = [n for n in (checked, None if game is not None or delivery_note() else
                         f"The game couldn't be asked what's bought already ({unasked}).") if n]
    return (
        f"{'Made' if result['made'] else 'Changed'} the shopping list {found['name']!r}: {len(found['items'])} item(s), "
        f"{left} still to buy; {result['total']} list(s) in game now.\n" + "\n".join(lines) + "\n" + HOW
        + (" " + " ".join(notes) if notes else "") + delivery_note()
    )


class ShoppingItemStatus(BaseModel):
    item_id: int
    name: str | None
    count: int = Field(description="How many to buy in all.")
    bought: int | None = Field(description="How many were bought with the list's Buy button. Null: the game couldn't "
                               "be asked.")
    left: int | None
    max_price: int | None = Field(description="The most to pay for one, in copper; null: no limit.")
    source: Literal["auction", "vendor"] | None = Field(description="Where it's bought; null: anywhere.")


class ShoppingListStatus(BaseModel):
    name: str
    note: str | None
    items: list[ShoppingItemStatus]
    items_left: int | None = Field(description="Items not fully bought yet.")


class ShoppingLists(BaseModel):
    game: str | None = Field(description="The WoW version being played. Null: the game couldn't be asked.")
    lists: list[ShoppingListStatus]
    finished: list[str] = Field(description="Lists that went since they were last asked about: everything on them "
                                "was bought (they remove themselves then), or the player removed them in game.")
    player_at: Literal["vendor", "auction"] | None = Field(default=None, description="Where the player is buying "
                                                           "right now, if anywhere.")
    note: str | None = None


@tool(annotations=ToolAnnotations(title="The shopping lists in game", read_only_hint=True, open_world_hint=False))
async def get_shopping_lists() -> ShoppingLists:
    """Get the shopping lists made with set_shopping_list: what's on each, and how many of each item the player has
    bought with the list's Buy button, live from the game. Lists that are finished (everything bought) remove
    themselves in game and are named once in finished, as are lists the player removed."""
    game, version, unasked = await _ask()
    state = transport().load_state()
    sent = state.get("shopping") or {}
    current = _sent(state)
    gone = _gone(game) if game else {}
    bought = _bought(game) if game else {}
    finished = [
        f"{x.get('name')} ({'everything bought' if gone[x['id']] == 'bought' else 'removed by the player'})"
        for x in current if x.get("id") in gone
    ]
    _forget(set(gone))
    lists = []
    for x in current:
        if x.get("id") in gone:
            continue
        have = bought.get(x.get("id"), {})
        entries = []
        for i in x.get("items") or []:
            n = have.get(i["item"], 0) if game else None
            entries.append(ShoppingItemStatus(
                item_id=i["item"], name=i.get("name"), count=i["count"], bought=n,
                left=max(0, i["count"] - n) if n is not None else None, max_price=i.get("max"), source=i.get("from"),
            ))
        lists.append(ShoppingListStatus(
            name=str(x.get("name")), note=x.get("note"), items=entries,
            items_left=sum(1 for e in entries if e.left) if game else None,
        ))
    notes = []
    if unasked:
        notes.append(f"As last sent, without what's bought: the game couldn't be asked ({unasked})")
    elif sent.get("id") and game.get("id") != sent["id"]:
        notes.append("The game hasn't received the newest lists yet (live updates off?): the player should /reload.")
    if not lists:
        notes.append("There are no shopping lists. set_shopping_list makes one.")
    if game and game.get("problem"):
        notes.append(f"A shopping list ran into a problem in game: {game['problem']}")
    return ShoppingLists(
        game=version, lists=lists, finished=finished,
        player_at=game.get("at") if game and game.get("at") in ("vendor", "auction") else None,
        note=" ".join(notes) or None,
    )


@tool(
    annotations=ToolAnnotations(
        title="Delete shopping lists", read_only_hint=False, destructive_hint=True, open_world_hint=False
    )
)
async def delete_shopping_lists(
    names: Annotated[list[Name] | None, Field(description="The lists to delete, by name.")] = None,
    all: Annotated[bool, Field(description="Delete every shopping list.")] = False,
) -> str:
    """Delete shopping lists made with set_shopping_list, bought from or not. What was bought stays bought."""
    if not names and not all:
        raise ToolError("Give the names of the lists to delete, or all=True.")
    game, _, _ = await _ask()
    if game is not None:
        _forget(set(_gone(game)))
    removed: list[str] = []

    def change(state: dict, seq: int) -> None:
        current = _sent(state)
        unknown = [n for n in names or [] if not any(_same(x.get("name"), n) for x in current)]
        if unknown and not all:
            raise ToolError(
                f"No shopping list {', '.join(map(repr, unknown))}. "
                + (f"The lists: {', '.join(repr(x.get('name')) for x in current)}." if current
                   else "There are none (a finished list removes itself).")
            )
        kept = [x for x in current if not (all or any(_same(x.get("name"), n) for n in names or []))]
        removed[:] = [str(x.get("name")) for x in current if x not in kept]
        state["shopping"] = {"id": seq, "lists": kept}

    transport().publish(change)
    return f"Deleted {len(removed)} shopping list(s): {', '.join(removed) or 'none'}." + delivery_note()
