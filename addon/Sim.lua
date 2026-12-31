-- Milk's Raiding Companion: reads a WoWSims upgrades export and ranks the loot. Nothing here touches the screen.
local _, ns = ...

-- group: rings and trinkets are compared as a pair. codes: which items fit (see Items.lua).
ns.slots = {
    { key = "Head", codes = "H" }, { key = "Neck", codes = "N" }, { key = "Shoulders", codes = "S" },
    { key = "Back", codes = "B" }, { key = "Chest", codes = "C" }, { key = "Wrist", codes = "W" },
    { key = "Hands", codes = "G" }, { key = "Waist", codes = "A" }, { key = "Legs", codes = "L" },
    { key = "Feet", codes = "F" },
    { key = "Ring 1", group = "Ring", codes = "R" }, { key = "Ring 2", group = "Ring", codes = "R" },
    { key = "Trinket 1", group = "Trinket", codes = "T" }, { key = "Trinket 2", group = "Trinket", codes = "T" },
    { key = "Main hand", codes = "M2" }, { key = "Off hand", codes = "O" }, { key = "Ranged", codes = "X" },
}
for _, s in ipairs(ns.slots) do
    s.group = s.group or s.key
end

---------------------------------------------------------------- items

local cache = {}
-- What is known about an item, or nil. Items missing from Items.lua have only a name from the sim.
function ns.item(id)
    if not cache[id] and ns.items[id] then
        local name, codes, quality, phase, ilvl, classes, from, note =
            strsplit("|", ns.items[id])
        local sources = {}
        for n in from:gmatch("%d+") do
            table.insert(sources, tonumber(n))
        end
        table.sort(sources)          -- the three current raids come first
        cache[id] = { name = name, codes = codes, quality = tonumber(quality), phase = tonumber(phase),
            ilvl = tonumber(ilvl), classes = classes, sources = sources, note = note }
    end
    return cache[id]
end

function ns.itemName(id, sim)
    local known, simmed = ns.item(id), sim and sim.items[id]
    return known and known.name or simmed and simmed.name or C_Item.GetItemInfo(id) or "Item " .. id
end

-- "Sonya Darkhallow", or "Quests: Libram of Rapidity" for things that aren't from a boss. With
-- withPlace, bosses outside the current raids get their dungeon too: "Balnazzar, Stratholme".
function ns.itemSource(id, withPlace)
    local known = ns.item(id)
    local first = known and known.sources[1]
    if not first then
        return "Source unknown"
    end
    local kind, place, boss = strsplit("|", ns.sources[first])
    if boss == "Trash" then
        return place .. " trash"
    elseif boss == "World Drop" then
        return "World drop"
    elseif kind == "other" then
        return place == boss and boss or place .. ": " .. boss
    elseif withPlace then
        for _, current in pairs(ns.zones) do
            if current == place then
                return boss
            end
        end
        return boss .. ", " .. place
    end
    return boss
end

-- Whether an item suits the weapon setting: "two" leaves out one-handers, shields and off-hands,
-- "one" leaves out two-handers, and nil leaves out nothing.
function ns.fits(id, weapons)
    local known = weapons and ns.item(id)
    if not known then
        return true
    elseif known.codes == "2" then
        return weapons == "two"
    end
    return weapons == "one" or not known.codes:find("[MO]")
end

---------------------------------------------------------------- reading the export

-- Splits one line, allowing for "quoted, fields". Excel copies with tabs, so any separator will do.
local function split(line, sep)
    local out, pos = {}, 1
    while true do
        if line:byte(pos) == 34 then
            local from, text = pos + 1, ""
            while true do
                local q = line:find('"', from, true)
                if not q then
                    text, pos = text .. line:sub(from), #line + 1
                    break
                end
                text = text .. line:sub(from, q - 1)
                if line:byte(q + 1) ~= 34 then
                    pos = q + 1
                    break
                end
                text, from = text .. '"', q + 2          -- "" is a quote inside the field
            end
            out[#out + 1] = text
            if pos > #line then
                return out
            end
            pos = pos + 1
        else
            local stop = line:find(sep, pos, true)
            out[#out + 1] = line:sub(pos, (stop or 0) - 1)
            if not stop then
                return out
            end
            pos = stop + 1
        end
    end
end

local function plain(name)           -- without the enchant that follows it in brackets
    return (name or ""):gsub(" %([^()]*%)$", "") .. ""
end

local GROUP = { ["Main Hand"] = "Main hand", ["Off Hand"] = "Off hand" }

--[[ Every row is your current gear with one item swapped, and "diff" is the DPS that swap adds.
Returns { dps = , worn = {[id] = true}, items = {[id] = {name, slot, dps, hands}}, count = , skipped = },
or nil and what is wrong with it. ]]
function ns.readSim(text)
    text = text:gsub("^\239\187\191", "")
    if not text:find("[\r\n]") then
        -- The line breaks were lost on the way. Every row starts the same, such as "Custom,180,5,", and
        -- the first one is stuck to the end of the header, so put a line break before each.
        local start = text:match("Ranged enchant id%s*([^,;\t]+[,;\t][^,;\t]*[,;\t][^,;\t]*[,;\t])")
        if start then
            text = text:gsub(start:gsub("%p", "%%%0"), "\n%0")
        end
    end
    local lines = text:gmatch("[^\r\n]+")
    local first = lines() or ""
    local sep = first:find("\t", 1, true) and "\t" or first:find(";", 1, true) and ";" or ","
    local column, slots = {}, {}
    for i, name in ipairs(split(first, sep)) do
        column[name] = i
        local slot = name:match("^(.+) item id$")
        if slot then
            table.insert(slots, { name = slot, id = i, group = GROUP[slot] or slot:gsub(" %d$", "") .. "" })
        end
    end
    if not column.diff or not column.dps or not column.current_gear or #slots == 0 then
        return nil, "That isn't a WoWSims upgrades export. Copy the whole file, including its first line."
    end

    local rows, current = {}, nil
    for line in lines do
        local row = split(line, sep)
        rows[#rows + 1] = row
        if row[column.current_gear] == "yes" then
            if current then
                return nil, "That has more than one set of current gear in it. Export one setup at a time."
            end
            current = row
        end
    end
    if not current then
        return nil, "The row for your current gear is missing. Copy the whole file and try again."
    end

    local worn = {}
    for _, s in ipairs(slots) do
        local id = tonumber(current[s.id])
        if id then
            worn[id] = true
        end
    end
    local sim = { dps = tonumber(current[column.dps]), worn = worn, items = {}, count = 0, skipped = 0 }
    for _, row in ipairs(rows) do
        local new, more
        for _, s in ipairs(slots) do
            local id = tonumber(row[s.id])
            if id and not worn[id] then
                more, new = new, s
            end
        end
        local gain = tonumber(row[column.diff])
        if more or (new and not gain) then
            sim.skipped = sim.skipped + 1          -- several items changed at once: can't credit one
        elseif new then
            local id, group = tonumber(row[new.id]), new.group
            gain = math.floor(gain * 10 + 0.5) / 10
            local item = sim.items[id]
            if not item then
                item = { name = plain(row[column[new.name]]), slot = group, dps = gain }
                sim.items[id] = item
                sim.count = sim.count + 1
            elseif gain > item.dps then             -- rings and weapons: the better slot
                item.dps, item.slot = gain, group
            end
            if group == "Main hand" or group == "Off hand" then
                item.hands = item.hands or {}
                local old = item.hands[group]
                if not old or gain > old.dps then
                    local other = column[group == "Main hand" and "Off Hand" or "Main Hand"]
                    item.hands[group] = { dps = gain, with = plain(row[other]) }
                end
            end
        end
    end
    if sim.count == 0 then
        return nil, "There are no single item swaps in that export."
    end
    return sim
end

--[[ The sim with the items that were simmed on their own (ns.data.singles) added to it. The export wins
where it covers the same item. Their gains are over the gear they were simmed in, so once your gear or
settings change they are marked as older. ]]
function ns.withSingles(sim, singles)
    if not sim then
        return nil
    end
    local out, wearing = { items = {} }, 0
    for k, v in pairs(sim) do
        out[k] = out[k] or v
    end
    for id, got in pairs(sim.items) do
        out.items[id] = got
    end
    for _ in pairs(sim.worn) do
        wearing = wearing + 1
    end
    for _, x in ipairs(singles or {}) do
        if not sim.items[x.id] and not sim.worn[x.id] then
            local older = wearing ~= #x.gear or math.abs((sim.dps or 0) - x.gear_dps) > x.gear_dps / 100
            for _, id in ipairs(x.gear) do
                older = older or not sim.worn[id]
            end
            local got = out.items[x.id]
            if not got then
                got = { name = x.item, slot = x.slot, dps = x.gain, older = older }
                out.items[x.id] = got
            elseif x.gain > got.dps then
                got.dps, got.slot = x.gain, x.slot
            end
            if x.with then                              -- a weapon, with what was in the other hand
                got.hands = got.hands or {}
                got.hands[x.slot] = { dps = x.gain, with = x.with }
            end
        end
    end
    return out
end

---------------------------------------------------------------- ranking

-- An item's gain in a slot, or nil if it wasn't simmed there.
function ns.gain(sim, id, group)
    if not sim then
        return nil
    end
    local got = sim.items[id]
    if not got then
        return sim.worn[id] and 0 or nil
    end
    if got.hands then
        return got.hands[group] and got.hands[group].dps
    end
    return got.dps
end

-- {group: {name, gain}}: what a new item is measured against. Where a slot lists several, that's the
-- one that sims highest. Of two rings or trinkets it's the weaker, since that's the one you'd swap out.
local function targets(sim, bis)
    local out, used = {}, {}
    for _, s in ipairs(ns.slots) do
        local best, bestGain
        for _, id in ipairs(bis[s.key] or {}) do
            local gain = ns.gain(sim, id, s.group)
            -- Both ring slots may list the same rings, and one ring can't fill both.
            local better = not best or (gain and (not bestGain or gain > bestGain))
            if better and not (used[s.group] == id and #bis[s.key] > 1) then
                best, bestGain = id, gain
            end
        end
        if best then
            used[s.group] = best
            local old = out[s.group]
            if not old or not old.gain or (bestGain and bestGain < old.gain) then
                out[s.group] = { name = ns.itemName(best, sim):match("^[^,]+"), gain = bestGain }
            end
        end
    end
    return out
end

local function versus(target, gain)
    if not target then
        return nil, nil
    elseif not target.gain then
        return target.name .. " wasn't simmed", nil
    end
    return string.format("%+.1f vs %s", gain - target.gain, target.name),
        target.gain > 0 and gain > 0 and string.format("%.0f%%", gain / target.gain * 100) or nil
end

local function slotName(id, group)
    local known = ns.item(id)
    return group == "Main hand" and known and known.codes == "2" and "Two-hand" or group
end

-- Tooltip lines for a weapon: how it did in each hand, and what was in the other.
local function handLines(got)
    if not got or not (got.hands or got.older) then
        return nil
    end
    local out = { got.older and "Simmed on its own, in older gear" or nil }
    for _, hand in ipairs({ "Main hand", "Off hand" }) do
        local h = got.hands and got.hands[hand]
        if h then
            table.insert(out, string.format("%s: %+.1f DPS", hand, h.dps) .. (h.with ~= "" and ", with " .. h.with or ""))
        end
    end
    return out
end

local function byGain(a, b)
    if a.bis ~= b.bis then
        return a.bis
    elseif a.dps ~= b.dps then
        return (a.dps or -1e9) > (b.dps or -1e9)
    elseif a.item ~= b.item then
        return a.item < b.item
    end
    return a.id < b.id
end

--[[ Everything the windows show:
places: { {name, kind, bosses = { {name, loot = {...}} }} }, with each boss's loot BiS first
slots:  { {name, items = {...}} }, each slot's upgrades from everywhere, best first
bis is { [slot key] = {item id, ...} }. weapons: see ns.fits. ]]
function ns.rank(sim, bis, minimum, weapons)
    local vs = targets(sim, bis)
    local pinned = {}                -- [id] = { groups it is BiS in }
    for _, s in ipairs(ns.slots) do
        for _, id in ipairs(bis[s.key] or {}) do
            pinned[id] = pinned[id] or {}
            if not pinned[id][s.group] then
                pinned[id][s.group] = true
                table.insert(pinned[id], s.group)
            end
        end
    end

    local all, seen = {}, {}
    local function add(id)
        if seen[id] then
            return
        end
        seen[id] = true
        local got, known, groups = sim and sim.items[id], ns.item(id), pinned[id]
        local slot = groups and groups[1] or got.slot
        local e = { id = id, item = ns.itemName(id, sim), group = slot, slot = slotName(id, slot), bis = groups ~= nil,
            dps = got and ns.gain(sim, id, slot), note = known and known.note or "", sims = handLines(got) }
        if groups then
            for i = 2, #groups do
                e.slot = e.slot .. " and " .. groups[i]:lower()
            end
            if e.note == "" and sim and not e.dps then
                e.note = sim.worn[id] and "worn in your sim" or "not in your sim"
            end
        elseif e.dps >= minimum then
            e.vs, e.of = versus(vs[slot], e.dps)
        end
        e.up = e.bis or e.dps >= minimum
        if got and got.hands and not (groups and #groups > 1) then
            local other = slot == "Main hand" and "Off hand" or "Main hand"
            if got.hands[other] then
                e.alt = string.format("%s %+.1f", other:lower(), got.hands[other].dps)
            end
        end
        table.insert(all, e)
    end
    for id in pairs(pinned) do
        add(id)
    end
    for id in pairs(sim and sim.items or {}) do
        if ns.fits(id, weapons) then
            add(id)
        end
    end

    -- Each item's place in its slot: your BiS first, then everything else simmed there, by gain. The
    -- two hands are ranked apart; rings share one list, and so do trinkets.
    local rank = {}                  -- [group][id] = 1, 2, 3...
    for _, s in ipairs(ns.slots) do
        if not rank[s.group] then
            local list = {}
            for _, e in ipairs(all) do
                local got, isBis = sim and sim.items[e.id], pinned[e.id] and pinned[e.id][s.group] or false
                local gain = got and (got.hands or got.slot == s.group) and ns.gain(sim, e.id, s.group) or nil
                if isBis or gain then
                    table.insert(list, { id = e.id, item = e.item, bis = isBis, dps = gain or ns.gain(sim, e.id, s.group) })
                end
            end
            table.sort(list, byGain)
            rank[s.group] = {}
            for n, x in ipairs(list) do
                rank[s.group][x.id] = n
            end
        end
    end
    for _, e in ipairs(all) do
        e.rank = rank[e.group][e.id]
    end

    -- by where it drops
    local loot = {}
    for _, e in ipairs(all) do
        local known = ns.item(e.id)
        for _, n in ipairs(known and #known.sources > 0 and known.sources or { 0 }) do
            loot[n] = loot[n] or {}
            table.insert(loot[n], e)
        end
    end
    local current = {}
    for _, name in pairs(ns.zones) do
        current[name] = true
    end
    local places, byName = {}, {}
    for n = 1, #ns.sources + 1 do
        local list = loot[n <= #ns.sources and n or 0]
        local kind, place, boss = strsplit("|", ns.sources[n] or "other|Source unknown|Source unknown")
        if list or (current[place] and boss ~= "Trash") then
            local p = byName[place]
            if not p then
                p = { name = place, kind = kind, order = current[place] and n
                    or 1e4 * (kind == "raid" and 1 or kind == "dungeon" and 2 or 3), bosses = {} }
                byName[place] = p
                table.insert(places, p)
            end
            table.sort(list or {}, byGain)
            table.insert(p.bosses, { name = boss, loot = list or {} })
        end
    end
    table.sort(places, function(a, b)
        if a.order ~= b.order then
            return a.order < b.order
        end
        return a.name < b.name
    end)
    for _, p in ipairs(places) do
        if not current[p.name] then
            table.sort(p.bosses, function(a, b) return a.name < b.name end)
        end
    end

    -- by slot: a weapon counts in each hand it gains enough in
    local slots, bySlot = {}, {}
    for _, s in ipairs(ns.slots) do
        if not bySlot[s.group] and not (weapons == "two" and s.key == "Off hand") then
            bySlot[s.group] = { name = s.group, items = {} }
            table.insert(slots, bySlot[s.group])
        end
    end
    for _, e in ipairs(all) do
        local got = sim and sim.items[e.id]
        for group, slot in pairs(bySlot) do
            local isBis = pinned[e.id] and pinned[e.id][group] or false
            local gain = got and (got.hands or got.slot == group) and ns.gain(sim, e.id, group) or nil
            if isBis or (gain and gain >= minimum) then
                local _, of = nil, nil
                if gain and not isBis then
                    _, of = versus(vs[group], gain)
                end
                table.insert(slot.items, { id = e.id, item = e.item, boss = ns.itemSource(e.id, true), dps = gain,
                    bis = isBis, of = of, sims = e.sims, rank = rank[group][e.id] })
            end
        end
    end
    for _, s in ipairs(slots) do
        table.sort(s.items, function(a, b) return a.rank < b.rank end)
    end
    return places, slots
end

---------------------------------------------------------------- choosing BiS

--[[ What to offer for a slot: simmed items by gain, then every other item that fits, best item level
first. A search looks through all of them by name; a number is taken as an item ID, for anything
that isn't in Items.lua. ]]
function ns.choices(slot, search, sim, class, weapons)
    local out = {}
    search = strtrim(search or ""):lower()
    local id = search:match("^%d%d%d+$") and tonumber(search)
    if id then
        return { { id = id, name = ns.itemName(id, sim), dps = ns.gain(sim, id, slot.group) } }
    end
    local function offer(itemId, fits)
        local known = ns.item(itemId)
        local name = ns.itemName(itemId, sim)
        if fits and ns.fits(itemId, weapons) and (search == "" or name:lower():find(search, 1, true)) then
            table.insert(out, { id = itemId, name = name, dps = ns.gain(sim, itemId, slot.group),
                phase = known and known.phase or 1, ilvl = known and known.ilvl or 0 })
        end
    end
    for itemId in pairs(ns.items) do
        local known = ns.item(itemId)
        local fits = known.codes:find("[" .. slot.codes .. "]") ~= nil
        if fits and known.classes ~= "" and class then
            fits = ("," .. known.classes .. ","):find("," .. class .. ",", 1, true) ~= nil
        end
        offer(itemId, fits)
    end
    for itemId, got in pairs(sim and sim.items or {}) do
        if not ns.items[itemId] then
            offer(itemId, got.slot == slot.group or (got.hands and got.hands[slot.group] ~= nil))
        end
    end
    table.sort(out, function(a, b)
        if (a.dps == nil) ~= (b.dps == nil) then
            return a.dps ~= nil
        elseif a.dps ~= b.dps then
            return a.dps > b.dps
        elseif a.phase ~= b.phase then
            return a.phase < b.phase
        elseif a.ilvl ~= b.ilvl then
            return a.ilvl > b.ilvl
        elseif a.name ~= b.name then
            return a.name < b.name
        end
        return a.id < b.id
    end)
    return out
end

---------------------------------------------------------------- which boss is near

-- The raids' named areas, by the game's instance number, with their bosses in the order you meet them.
-- Room names are from the game's files; which boss is where is from raid guides, not checked in game.
local AREAS = {
    [2981] = {                       -- Hyjal Summit
        ["The Rootspire"] = { "Bandalar, Summit Guardian", "Council of Thorns", "Nythus the Dreambound" },
        ["The Undergrove"] = { "Old Gloomlurker", "Gharalis the Abyssal", "Kathris the Haunted" },
        ["The Sunken Monolith"] = { "Gharalis the Abyssal" },
        ["Burial Chamber"] = { "Kathris the Haunted" },
        ["Verdant Labyrinth"] = { "Ancient of Decay", "Time-Lost Battalion", "Sylvestris Dusksong" },
        ["Southern Peaks"] = { "Anara Chillwind", "Elder Minderel", "Tracker Stillwind" },
        ["Emerald Antechamber"] = { "Council of Thorns" },
        ["Dreambound Pinnacle"] = { "The Wild King" },
        ["Pinnacle of the Dream"] = { "The Wild King" },
    },
    [3052] = {                       -- The Barrow Deeps
        ["Shimmering Cavern"] = { "Chillhowl" },
        ["Lucent Grotto"] = { "Amethrax" },
        ["Blackmaw Den"] = { "Elder Tangleclaw" },
        ["Lair of the Seer"] = { "Elder Tangleclaw" },
        ["Silken Hollow"] = { "Khalith the Dreadspinner" },
        ["Fungi Forest"] = { "Well of Sorrow" },
        ["Vor'danaar Prison"] = { "Ravus and Darlissa", "Del'lynar Songwood" },
        ["Prison of Desire"] = { "Ravus and Darlissa" },
        ["Enfeeblement Chamber"] = { "Del'lynar Songwood" },
        ["The Shadow Expanse"] = { "Sonya Darkhallow", "Umbrinoth" },
        ["Seat of the Raven"] = { "Sonya Darkhallow" },
        ["Vault of Chains"] = { "Umbrinoth" },
    },
}
local SAME_LOCKOUT = 3 * 86400       -- a boss killed longer ago than this is taken to be back

-- "The Vor'danaar Prison" and "Vord'anaar Prison" are both written, so ignore everything but the letters.
local function areaKey(name)
    return (name:lower():gsub("^the ", ""):gsub("[%s%p]", ""))
end
local areas = {}
for zone, list in pairs(AREAS) do
    areas[zone] = {}
    for name, bosses in pairs(list) do
        areas[zone][areaKey(name)] = bosses
    end
end

-- The bosses of an area: the ones above, then any that were pulled there (see ns.learnArea).
local function bossesIn(zone, area, learned)
    local out, seen = {}, {}
    for _, list in ipairs({ areas[zone] and areas[zone][areaKey(area)] or {},
        learned[zone] and learned[zone][areaKey(area)] or {} }) do
        for _, boss in ipairs(list) do
            if not seen[boss] then
                seen[boss] = true
                table.insert(out, boss)
            end
        end
    end
    return out
end

-- The next boss of an area, or nil if it has none left. The one on show stays if it's one of them.
-- killed: [boss] = when, in seconds.
function ns.bossIn(zone, area, learned, killed, showing)
    local first
    for _, boss in ipairs(bossesIn(zone, area, learned)) do
        if not killed[boss] or time() - killed[boss] > SAME_LOCKOUT then
            if boss == showing then
                return boss
            end
            first = first or boss
        end
    end
    return first
end

-- Remembers where a boss was pulled, for areas that are missing above or in another language.
function ns.learnArea(zone, area, boss, learned)
    for _, known in ipairs(bossesIn(zone, area, learned)) do
        if known == boss then
            return
        end
    end
    learned[zone] = learned[zone] or {}
    local key = areaKey(area)
    learned[zone][key] = learned[zone][key] or {}
    table.insert(learned[zone][key], boss)
end
