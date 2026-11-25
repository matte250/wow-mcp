"""Items, quests and spells in text sent to the game. {item:<id>}, or {item:<id>:<name>}, shows in game as
the item's icon and the game's own name for it in its quality colour, and in chat as an item link (Core.lua's
ns.ItemText). {quest:<id>}, or {quest:<id>:<name>}, shows as the game's own name for the quest in the
yellow of its quest links, and in chat as a quest link. {spell:<id>}, or {spell:<id>:<name>}, shows as the
spell's icon and the game's own name for it in the blue of its spell links, and in chat as a spell link.
The given name is only shown until the game has loaded the item or quest, or if it doesn't know the ID.
Shared by the tools and the bridge."""

import re

# As Core.lua reads a token: an ID, and maybe a name without braces, bars or line breaks.
ITEM = re.compile(r"\{item:\d+(?::[^{}|\n]*)?\}")
TOKEN = re.compile(r"\{(?:item|quest|spell):\d+(?::[^{}|\n]*)?\}")  # an item, a quest or a spell

HINT = ("Write items as {item:<id>} or {item:<id>:<name>}: the game shows them with their icon. Quests and spells "
        "the same way, as {quest:<id>:<name>} and {spell:<id>:<name>}.")

GUIDANCE = (
    "When you mention an item in any text you send to the game (show_message, show_plan titles and steps, "
    "labels and notes of show_route, show_on_map and highlight_areas, set_reminder, set_item_notes), write it as "
    "{item:<id>}, or {item:<id>:<name>}, with the item's ID for this game version, e.g. 'Craft 5 {item:2318:Light "
    "Leather}'. The game shows it with the item's icon and its own name for it, in the item's quality colour; in "
    "chat it's an item link the player can click or shift-click. The name is shown only until the game has loaded "
    "the item, so add it when you know it. Item IDs come with the player's bags and bank (get_inventory), recipes "
    "and their reagents (get_known_recipes), vendor items (get_vendor_items), quest rewards (get_quest_log) and "
    "get_item_details; otherwise look them up for this game version. Write items you have no ID for as plain text. "
    "Quests work the same way: write a quest you mention as {quest:<id>}, or {quest:<id>:<name>}, with the quest's ID "
    "for this game version, e.g. 'Turn in {quest:1053:In the Name of the Light}'. The game shows its own name for the "
    "quest; in chat it's a quest link the player can click. Quest IDs come with the player's quest log "
    "(get_quest_log) and the quest lookups, and are in a quest's Wowhead address (quest=<id>). And spells, also "
    "talents and recipes: write a spell you mention as {spell:<id>}, or {spell:<id>:<name>}, e.g. 'Train "
    "{spell:13549:Serpent Sting} at 10'. The game shows it with the spell's icon and its own name for it; in chat "
    "it's a spell link the player can click. Each rank of a spell has an ID of its own. Spell IDs come with the "
    "player's spells and talents (get_spells, get_talents), their recipes (get_known_recipes) and "
    "get_spell_details, and are in a spell's Wowhead address (spell=<id>). Write quests and spells you have no ID "
    "for as plain text, and never put anything else in braces: only items, quests and spells have markup."
)


def shorten(text: str, limit: int) -> str:
    """text in at most `limit` characters, ending in "…" if it was cut; never cut inside an item, quest or spell."""
    if len(text) <= limit:
        return text
    cut = limit - 1
    for match in TOKEN.finditer(text):
        if match.start() >= cut:
            break
        if match.end() > cut:
            cut = match.start()
    return text[:cut] + "…"
