-- Raiding Companion: the windows. Loot upgrades per boss and per slot, the BiS picker, gear sets and the import box.
-- It never reads boss health or combat data.
-- With Death Wish turned on in Settings (db.deathWish) it also shows the timings that the desktop planner writes to
-- Data.lua. That file is empty for everyone who doesn't use the planner.
local ADDON, ns = ...
if not (ns.bossIn and ns.items and ns.data) then       -- updated while the game was open: it hasn't found the new files yet
    print("Raiding Companion: restart WoW to finish the update.")
    return
end

local WIDTH, PAD, ROW, LEFT = 270, 8, 18, 78
local MAX_ITEMS = 8        -- loot rows on show at once; the mouse wheel moves through the rest
local MENU_ROWS = 16
local RED, GREY, WHITE, GOLD = { 1, 0.45, 0.35 }, { 0.64, 0.65, 0.69 }, { 0.93, 0.92, 0.90 }, { 1, 0.82, 0 }
local GREEN = { 0.45, 0.85, 0.45 }
local QUALITY = { [2] = { 0.12, 1, 0 }, [3] = { 0.25, 0.6, 1 }, [4] = { 0.75, 0.45, 1 }, [5] = { 1, 0.5, 0 } }
local QUESTION_MARK = 134400

local places, slots = {}, {}         -- see ns.rank in Sim.lua; with Death Wish on, the planner's raids
local sim                            -- the sim in use
local place, boss                    -- what is on show
local db
local show, showFull, showPicks, refresh, openSlot, follow          -- defined below

local function hidden(...)   -- true if the game is keeping any of these values secret
    for i = 1, select("#", ...) do
        if issecretvalue and issecretvalue((select(i, ...))) then
            return true
        end
    end
    return false
end

---------------------------------------------------------------- building blocks

local function panel(parent)
    local f = CreateFrame("Frame", nil, parent)
    local edge = f:CreateTexture(nil, "BACKGROUND")
    edge:SetPoint("TOPLEFT", -1, 1)
    edge:SetPoint("BOTTOMRIGHT", 1, -1)
    edge:SetColorTexture(0.28, 0.30, 0.34, 1)
    local fill = f:CreateTexture(nil, "BORDER")
    fill:SetAllPoints()
    fill:SetColorTexture(0.07, 0.08, 0.09, 0.94)
    f:SetClampedToScreen(true)
    f:EnableMouse(true)
    return f
end

local function label(parent, font, colour)
    local s = parent:CreateFontString(nil, "OVERLAY", font)
    s:SetJustifyH("LEFT")
    s:SetTextColor(unpack(colour))
    return s
end

local function button(parent, text, onClick, filled)
    local b = CreateFrame("Button", nil, parent)
    b.text = label(b, "GameFontNormal", WHITE)
    b.text:SetText(text)
    local glow = b:CreateTexture(nil, "HIGHLIGHT")
    glow:SetAllPoints()
    glow:SetColorTexture(1, 1, 1, 0.12)
    if filled then
        b.back = b:CreateTexture(nil, "BACKGROUND")
        b.back:SetAllPoints()
        b.back:SetColorTexture(1, 1, 1, 0.07)
    end
    b:SetScript("OnClick", onClick)
    return b
end

local function input(parent)
    local e = CreateFrame("EditBox", nil, parent)
    local back = e:CreateTexture(nil, "BACKGROUND")
    back:SetAllPoints()
    back:SetColorTexture(1, 1, 1, 0.12)
    e:SetFontObject("GameFontHighlightSmall")
    e:SetTextInsets(6, 6, 2, 2)
    e:SetAutoFocus(false)
    e:SetScript("OnEscapePressed", e.ClearFocus)
    return e
end

local function colourOf(id)
    local known = ns.item(id)
    return known and QUALITY[known.quality] or WHITE
end

local function iconOf(id)
    return C_Item.GetItemIconByID(id) or QUESTION_MARK
end

-- In your bags, bank or equipped.
local function owned(id)
    local count = C_Item.GetItemCount(id, true)
    return not hidden(count) and (count or 0) > 0
end

local function itemTooltip(owner, id, sims)
    GameTooltip:SetOwner(owner, "ANCHOR_RIGHT")
    GameTooltip:SetItemByID(id)
    if sims then
        GameTooltip:AddLine(" ")
        GameTooltip:AddLine("In your sim", unpack(GOLD))
        for _, text in ipairs(sims) do
            GameTooltip:AddLine(text, unpack(WHITE))
        end
    end
    GameTooltip:Show()
end
local function hideTooltip()
    GameTooltip:Hide()
end

local function gainText(dps)
    return dps and string.format("%+.1f", dps) or ""
end

-- 1st, 2nd, 3rd... in gold, silver, bronze and then grey.
local MEDALS = { { 1, 0.82, 0 }, { 0.85, 0.88, 0.93 }, { 0.9, 0.58, 0.32 } }
local function showRank(text, n)
    local ending = n and (n % 100 < 11 or n % 100 > 13) and ({ "st", "nd", "rd" })[n % 10] or "th"
    text:SetText(n and n .. ending or "")
    text:SetTextColor(unpack(MEDALS[n] or GREY))
end

-- Makes a window draggable and remembers where it was left, by its top left corner.
local windows = {}
local function movable(f, key, point, x, y)
    f:SetMovable(true)
    f:RegisterForDrag("LeftButton")
    function f.place()
        f:SetScale(db.scale or 1)
        f:ClearAllPoints()
        local at = db.at[key]
        if at then
            f:SetPoint("TOPLEFT", UIParent, "BOTTOMLEFT", at[1], at[2])
        else
            f:SetPoint(point, UIParent, point, x, y)
        end
    end
    function f.startDrag()
        f:StartMoving()
    end
    function f.stopDrag()
        f:StopMovingOrSizing()
        db.at[key] = { f:GetLeft(), f:GetTop() }
        f.place()
    end
    f:SetScript("OnDragStart", f.startDrag)
    f:SetScript("OnDragStop", f.stopDrag)
    f:Hide()
    table.insert(windows, f)
end

-- A second window: a title, a close button, and Escape closes it.
local function window(name, title, width, height)
    local f = panel(UIParent)
    f:SetSize(width, height)
    f:SetFrameStrata("HIGH")
    f:SetToplevel(true)
    movable(f, name, "CENTER", 0, 0)
    _G["RaidingCompanion" .. name] = f
    table.insert(UISpecialFrames, "RaidingCompanion" .. name)
    local t = label(f, "GameFontNormal", GOLD)
    t:SetPoint("TOPLEFT", PAD, -PAD)
    t:SetText(title)
    local x = button(f, "x", function() f:Hide() end)
    x:SetSize(20, 20)
    x:SetPoint("TOPRIGHT", -PAD + 2, -PAD + 2)
    x.text:SetPoint("CENTER")
    return f
end

---------------------------------------------------------------- the main window

local main = panel(UIParent)
main:SetWidth(WIDTH)
main:SetFrameStrata("MEDIUM")
movable(main, "Main", "TOP", 0, -180)

-- Drag the bottom right corner to make the whole window, text included, bigger or smaller.
local grip = CreateFrame("Button", nil, main)
grip:SetSize(16, 16)
grip:SetPoint("BOTTOMRIGHT", -1, 1)
grip:SetNormalTexture("Interface\\ChatFrame\\UI-ChatIM-SizeGrabber-Up")
grip:SetHighlightTexture("Interface\\ChatFrame\\UI-ChatIM-SizeGrabber-Highlight")
grip:SetScript("OnMouseDown", function()
    local scale = main:GetScale()
    local left, top = main:GetLeft() * scale, main:GetTop() * scale      -- the corner that stays put
    grip:SetScript("OnUpdate", function()
        local x = GetCursorPosition() / UIParent:GetEffectiveScale()
        db.scale = math.max(0.6, math.min(2, (x - left) / WIDTH))
        db.at.Main = { left / db.scale, top / db.scale }
        for _, f in ipairs(windows) do
            f.place()
        end
    end)
end)
local function endResize()
    grip:SetScript("OnUpdate", nil)
end
grip:SetScript("OnMouseUp", endResize)
grip:SetScript("OnHide", endResize)

---------------------------------------------------------------- dropdowns

local menu = panel(UIParent)
menu:SetFrameStrata("FULLSCREEN_DIALOG")
menu:Hide()
menu.rows, menu.offset = {}, 0

local search = input(menu)
search:SetHeight(20)
search:SetPoint("TOPLEFT", 4, -4)
search:SetPoint("TOPRIGHT", -4, -4)
local searchHint = label(search, "GameFontHighlightSmall", GREY)
searchHint:SetPoint("LEFT", 6, 0)
searchHint:SetText("Search by name or item ID")

local menuMore = label(menu, "GameFontHighlightSmall", GREY)
menuMore:SetPoint("BOTTOMLEFT", 8, 6)

local function fillMenu()
    local top = menu.searching and 28 or 4
    local count = #menu.entries
    menu.offset = math.max(0, math.min(menu.offset, count - MENU_ROWS))
    for i = 1, MENU_ROWS do
        local e, r = menu.entries[i + menu.offset], menu.rows[i]
        if e and not r then
            r = button(menu, "", nil)
            r:SetHeight(ROW)
            r.value = label(r, "GameFontHighlightSmall", RED)
            r.value:SetPoint("RIGHT", -4, 0)
            r.text:SetWordWrap(false)
            r.icon = r:CreateTexture(nil, "ARTWORK")
            r.icon:SetSize(16, 16)
            r.icon:SetPoint("LEFT", 2, 0)
            r:SetScript("OnEnter", function(self)
                if self.id then
                    itemTooltip(self, self.id)
                end
            end)
            r:SetScript("OnLeave", hideTooltip)
            menu.rows[i] = r
        end
        if r then
            r:SetShown(e ~= nil)
        end
        if e then
            r:SetPoint("TOPLEFT", 4, -top - (i - 1) * ROW)
            r:SetPoint("TOPRIGHT", -4, -top - (i - 1) * ROW)
            r.id = e.id
            r.icon:SetShown(e.id ~= nil)
            if e.id then
                r.icon:SetTexture(iconOf(e.id))
            end
            r.text:ClearAllPoints()
            r.text:SetPoint("LEFT", e.id and 22 or 4, 0)
            r.text:SetPoint("RIGHT", menu.searching and -52 or -70, 0)
            r.text:SetText(e.text)
            r.text:SetTextColor(unpack(e.colour or WHITE))
            r.value:SetText(e.value or "")
            r.value:SetTextColor(unpack(e.valueColour or GREY))
            r:SetScript("OnClick", function()
                menu:Hide()
                e.pick()
            end)
        end
    end
    -- The item list keeps its full height, so it doesn't jump about while you type.
    local rows = menu.searching and MENU_ROWS or math.min(MENU_ROWS, count)
    local scrolls = menu.searching or count > MENU_ROWS
    menuMore:SetShown(scrolls)
    menuMore:SetText(count == 0 and "Nothing found" or count > MENU_ROWS and menu.offset + 1 .. " to "
        .. menu.offset + MENU_ROWS .. " of " .. count .. ". Scroll for more." or "")
    menu:SetHeight(top + rows * ROW + (scrolls and 20 or 4))
end

-- list(text) returns { {text=, value=, colour=, id=, pick=function}, ... }
local function openMenu(owner, list, searching)
    if menu:IsShown() and menu.owner == owner then
        menu:Hide()
        return
    end
    menu.owner, menu.list, menu.searching, menu.offset = owner, list, searching, 0
    search:SetText("")
    search:SetShown(searching or false)
    menu.entries = list("")
    menu:SetScale(db.scale or 1)
    menu:SetWidth(math.max(owner:GetWidth(), searching and 300 or WIDTH))
    fillMenu()
    menu:ClearAllPoints()
    if (owner:GetBottom() or 1000) < menu:GetHeight() + 10 then     -- no room below: open upwards
        menu:SetPoint("BOTTOMLEFT", owner, "TOPLEFT", 0, 2)
    else
        menu:SetPoint("TOPLEFT", owner, "BOTTOMLEFT", 0, -2)
    end
    menu:Show()
    if searching then
        search:SetFocus()
    end
end
search:SetScript("OnTextChanged", function(self, typed)
    searchHint:SetShown(self:GetText() == "")
    if typed then
        menu.offset = 0
        menu.entries = menu.list(self:GetText())
        fillMenu()
    end
end)
search:SetScript("OnEscapePressed", function() menu:Hide() end)
menu:EnableMouseWheel(true)
menu:SetScript("OnMouseWheel", function(_, delta)
    menu.offset = menu.offset - 3 * delta                   -- fillMenu() keeps it within the list
    fillMenu()
    hideTooltip()
end)
local function closeMenu()
    menu:Hide()
end

local function dropdown(parent, onClick)
    local d = button(parent, "", onClick, true)
    d:SetHeight(20)
    local arrow = d:CreateTexture(nil, "ARTWORK")
    arrow:SetTexture("Interface\\Buttons\\UI-ScrollBar-ScrollDownButton-Up")
    arrow:SetSize(20, 20)
    arrow:SetPoint("RIGHT", 0, 0)
    d.text:SetPoint("LEFT", 6, 0)
    d.text:SetPoint("RIGHT", -22, 0)
    d.text:SetWordWrap(false)
    d:RegisterForDrag("LeftButton")        -- the window can be dragged by these too
    d:SetScript("OnDragStart", parent.startDrag)
    d:SetScript("OnDragStop", parent.stopDrag)
    return d
end

---------------------------------------------------------------- raid and boss

-- The boss last looked at in a place, or its first one.
local function remembered(p)
    for _, b in ipairs(p.bosses) do
        if b.name == db.last[p.name] then
            return b
        end
    end
    return p.bosses[1]
end

-- "27%  1:38": when to press for execute, and how far into the fight that was in the log.
local function pressShort(b)
    return db.deathWish and b.pct and b.pct .. "%" .. (b.at and "  " .. b.at or "") or ""
end

local function upgrades(b)
    local n = 0
    for _, item in ipairs(b.loot) do
        n = n + (item.up and 1 or 0)
    end
    return n
end

local placeMenu
placeMenu = dropdown(main, function()
    openMenu(placeMenu, function()
        local entries = {}
        for i, p in ipairs(places) do
            entries[i] = { text = p.name, colour = p == place and RED or WHITE,
                pick = function() show(p, remembered(p)) end }
        end
        return entries
    end)
end)

local bossMenu
bossMenu = dropdown(main, function()
    openMenu(bossMenu, function()
        local entries = {}
        for i, b in ipairs(place.bosses) do
            local n, timed = upgrades(b), db.deathWish and place.timed
            entries[i] = { text = b.name, value = timed and pressShort(b) or n > 0 and n or "",
                valueColour = timed and RED or GREEN,
                colour = b == boss and RED or ((timed and b.pct or not timed and n > 0) and WHITE or GREY),
                pick = function() show(place, b) end }
        end
        return entries
    end)
end)

local close = button(main, "x", function()
    main:Hide()
    db.hidden = true
end)
close:SetSize(20, 20)
close:SetPoint("TOPRIGHT", -PAD + 2, -PAD)
close.text:SetPoint("CENTER")

-- Creature types, from Wowhead's Forever data. The game hides them from add-ons in raids.
local TYPES = {
    ["Bandalar, Summit Guardian"] = "Humanoid", ["Old Gloomlurker"] = "Elemental",
    ["Gharalis the Abyssal"] = "Undead", ["Kathris the Haunted"] = "Undead", ["Anara Chillwind"] = "Humanoid",
    ["Elder Minderel"] = "Humanoid", ["Tracker Stillwind"] = "Humanoid", ["Ancient of Decay"] = "Elemental",
    ["Time-Lost Battalion"] = "Humanoid, Giant and Dragonkin", ["Sylvestris Dusksong"] = "Humanoid",
    ["Council of Thorns"] = "Humanoid", ["Nythus the Dreambound"] = "Dragonkin", ["The Wild King"] = "Humanoid",
    ["Chillhowl"] = "Beast", ["Amethrax"] = "Giant", ["Elder Tangleclaw"] = "Humanoid",
    ["Khalith the Dreadspinner"] = "Beast", ["Well of Sorrow"] = "Elemental", ["Ravus and Darlissa"] = "Demon",
    ["Del'lynar Songwood"] = "Humanoid", ["Sonya Darkhallow"] = "Humanoid", ["Umbrinoth"] = "Demon",
    ["Onyxia"] = "Dragonkin",
}
local KINDS = { "Undead", "Beast", "Demon", "Dragonkin", "Elemental", "Giant", "Humanoid" }

---------------------------------------------------------------- gear sets

-- One set per boss type, and "Default" for your normal gear. db.picked[type] is the id of one of the game's own
-- gear sets. With db.own[type] on, db.sets[type] = { [inventory slot] = item id } counts instead: only what to
-- swap in, the rest stays on.
-- db.back[inventory slot] = { was = item id, now = item id }: what the last Equip took off and put on.
local GEAR_SLOTS = {
    { 1, "Head" }, { 2, "Neck" }, { 3, "Shoulders" }, { 15, "Back" }, { 5, "Chest" }, { 9, "Wrists" },
    { 10, "Hands" }, { 6, "Waist" }, { 7, "Legs" }, { 8, "Feet" }, { 11, "Ring 1" }, { 12, "Ring 2" },
    { 13, "Trinket 1" }, { 14, "Trinket 2" }, { 16, "Main hand" }, { 17, "Off hand" }, { 18, "Ranged" },
}
local FITS = {       -- where the game says an item goes -> inventory slots
    INVTYPE_HEAD = { 1 }, INVTYPE_NECK = { 2 }, INVTYPE_SHOULDER = { 3 }, INVTYPE_CLOAK = { 15 },
    INVTYPE_CHEST = { 5 }, INVTYPE_ROBE = { 5 }, INVTYPE_WRIST = { 9 }, INVTYPE_HAND = { 10 }, INVTYPE_WAIST = { 6 },
    INVTYPE_LEGS = { 7 }, INVTYPE_FEET = { 8 }, INVTYPE_FINGER = { 11, 12 }, INVTYPE_TRINKET = { 13, 14 },
    INVTYPE_WEAPON = { 16, 17 }, INVTYPE_2HWEAPON = { 16 }, INVTYPE_WEAPONMAINHAND = { 16 },
    INVTYPE_WEAPONOFFHAND = { 17 }, INVTYPE_SHIELD = { 17 }, INVTYPE_HOLDABLE = { 17 },
    INVTYPE_RANGED = { 18 }, INVTYPE_RANGEDRIGHT = { 18 }, INVTYPE_THROWN = { 18 }, INVTYPE_RELIC = { 18 },
}
local PAIR = { [11] = 12, [12] = 11, [13] = 14, [14] = 13 }

local function equipLoc(id)
    return (select(4, C_Item.GetItemInfoInstant(id)))
end

local function worn(slot)
    local id = GetInventoryItemID("player", slot)
    return not hidden(id) and id or 0
end

local function carried(id)       -- in your bags or on you, but not in the bank
    local count = C_Item.GetItemCount(id)
    return not hidden(count) and (count or 0) > 0
end

-- The slots of a set that still have to change, in order.
local function missingFrom(set)
    local out = {}
    for _, s in ipairs(GEAR_SLOTS) do
        local id = set[s[1]]
        -- Rings and trinkets do the same job in either slot.
        if id and worn(s[1]) ~= id and not (PAIR[s[1]] and worn(PAIR[s[1]]) == id) then
            table.insert(out, s[1])
        end
    end
    return out
end

-- The gear sets saved in the game's own equipment manager -> { { id =, name = }, ... }
local function gameSets()
    local out = {}
    for _, id in ipairs(C_EquipmentSet and C_EquipmentSet.GetEquipmentSetIDs() or {}) do
        local name = C_EquipmentSet.GetEquipmentSetInfo(id)
        if name and not hidden(name) then
            table.insert(out, { id = id, name = name })
        end
    end
    return out
end

-- The set for a boss type or "Default", if there is one: the items by slot, its name, and its id if it's one of
-- the game's sets.
local function setOf(kind)
    if db.own[kind] then
        local set = db.sets[kind]
        if next(set or {}) then
            return set, "your " .. kind .. " set"
        end
        return nil
    end
    for _, x in ipairs(gameSets()) do
        if x.id == db.picked[kind] then
            local set = {}
            for slot, id in pairs(C_EquipmentSet.GetItemIDs(x.id) or {}) do
                if not hidden(id) and id > 0 then        -- 0 and below: an empty or ignored slot
                    set[slot] = id
                end
            end
            return next(set) and set, x.name, x.id
        end
    end
end

-- The first type of this boss that has a set -> the type, then what setOf() gives. Nothing if none has.
local function setFor(b)
    for _, kind in ipairs(KINDS) do
        if (TYPES[b.name] or ""):find(kind) and setOf(kind) then
            return kind, setOf(kind)
        end
    end
end

-- The slots still holding what Equip put there, leaving out any that this set uses.
local function leftOver(set)
    local out, normal = {}, setOf("Default") or {}
    for _, s in ipairs(GEAR_SLOTS) do
        local swap = db.back[s[1]]
        if swap and worn(s[1]) == swap.now and not (set and set[s[1]]) and normal[s[1]] ~= swap.now then
            table.insert(out, s[1])
        end
    end
    return out
end

local function canSwap()
    if InCombatLockdown() then
        print("Raiding Companion: you can't change gear in combat.")
        return false
    end
    return true
end

local returning         -- until when to keep putting gear back: an off hand has to wait for a two-hander to come off
local function putBack(set)
    for _, slot in ipairs(leftOver(set)) do
        local was = db.back[slot].was
        if was > 0 and carried(was) then
            C_Item.EquipItemByName(was, slot)
        end
    end
end

local function equipSet(set, gameId)
    if not canSwap() then
        return
    end
    returning = nil
    putBack(set)                                         -- anything on from another set
    for slot, swap in pairs(db.back) do
        if worn(slot) ~= swap.now then
            db.back[slot] = nil                          -- changed by hand since, so no longer ours to undo
        end
    end
    local missing = missingFrom(set)
    for _, slot in ipairs(missing) do
        gameId = carried(set[slot]) and gameId           -- something's missing: put on the rest one by one
    end
    for _, slot in ipairs(missing) do
        local id = set[slot]
        if carried(id) then
            db.back[slot] = { was = db.back[slot] and db.back[slot].was or worn(slot), now = id }
            if equipLoc(id) == "INVTYPE_2HWEAPON" and worn(17) > 0 then
                db.back[17] = { was = worn(17), now = 0 }
            end
            if not gameId then
                C_Item.EquipItemByName(id, slot)
            end
        else
            print("Raiding Companion: " .. ns.itemName(id, sim) .. " isn't in your bags.")
        end
    end
    if gameId and #missing > 0 then
        C_EquipmentSet.UseEquipmentSet(gameId)
    end
end

-- Shrinks the window to a bar with the boss and its upgrades, or when to press, and back.
local fold = button(main, "", function()
    db.small = not db.small or nil
    show(place, boss)
end)
fold:SetSize(20, 20)
fold:SetPoint("RIGHT", close, "LEFT")
fold.text:SetPoint("CENTER")
local barPress = label(main, "GameFontNormal", RED)
barPress:SetPoint("TOPRIGHT", -PAD - 42, -PAD - 3)
local barBoss = label(main, "GameFontHighlightSmall", WHITE)
barBoss:SetPoint("TOPLEFT", PAD, -PAD - 4)
barBoss:SetPoint("RIGHT", barPress, "LEFT", -6, 0)
barBoss:SetWordWrap(false)
local bar = button(main, "", function()                   -- a click anywhere on it opens the window again
    db.small = nil
    show(place, boss)
end)
bar:SetSize(WIDTH - 2 * PAD - 42, 20)
bar:SetPoint("TOPLEFT", PAD, -PAD)
bar:RegisterForDrag("LeftButton")
bar:SetScript("OnDragStart", main.startDrag)
bar:SetScript("OnDragStop", main.stopDrag)

-- The gear flag: glows until the set for this boss type is on, then goes green and faint.
local flag = CreateFrame("Frame", nil, main)
flag:SetSize(WIDTH - 2 * PAD, 22)
flag.glow = flag:CreateTexture(nil, "BACKGROUND")
flag.glow:SetAllPoints()
flag.glow:SetColorTexture(0.62, 0.30, 1, 1)
flag.act = button(flag, "", function() flag.run() end, true)
flag.act:SetSize(66, 18)
flag.act:SetPoint("RIGHT", -2, 0)
flag.act.text:SetPoint("CENTER")
flag.act.back:SetColorTexture(0, 0, 0, 0.55)
flag.act:SetScript("OnEnter", function(self)
    GameTooltip:SetOwner(self, "ANCHOR_RIGHT")
    GameTooltip:SetText(flag.act.text:GetText())
    if flag.note then
        GameTooltip:AddLine(flag.note, unpack(WHITE))
    end
    for _, id in ipairs(flag.ids) do
        GameTooltip:AddLine(ns.itemName(id, sim) .. (carried(id) and "" or " (not in your bags)"), unpack(WHITE))
    end
    GameTooltip:Show()
end)
flag.act:SetScript("OnLeave", hideTooltip)
flag.text = label(flag, "GameFontHighlightSmall", WHITE)
flag.text:SetPoint("LEFT", 5, 0)
flag.text:SetPoint("RIGHT", flag.act, "LEFT", -4, 0)
flag.text:SetWordWrap(false)
local function pulse()
    flag.glow:SetAlpha(0.45 + 0.35 * math.sin(GetTime() * 4))
end
-- To the Default set if there is one. Anything it doesn't cover goes back to what was on before.
local function toNormal()
    local normal, _, id = setOf("Default")
    if normal and not id then
        for _, slot in ipairs(missingFrom(normal)) do
            if carried(normal[slot]) then
                C_Item.EquipItemByName(normal[slot], slot)
            end
        end
    end
    putBack(normal)
end
local function swapBack()
    if canSwap() then
        returning = GetTime() + 3
        local _, _, id = setOf("Default")
        if id then
            C_EquipmentSet.UseEquipmentSet(id)
        end
        toNormal()
    end
end
local function setFlag(b)
    local kind, set, name, gameId, text
    if b then
        kind, set, name, gameId = setFor(b)
    end
    local missing, left = set and missingFrom(set) or {}, b and leftOver(set) or {}
    local glow, faint = #missing > 0, false
    flag.ids, flag.run, flag.note = {}, swapBack, nil
    if glow then
        local here = 0
        for i, slot in ipairs(missing) do
            flag.ids[i] = set[slot]
            here = here + (carried(set[slot]) and 1 or 0)
        end
        local one = #missing == 1 and ns.itemName(flag.ids[1], sim)
        if here == 0 then
            text = kind .. ": " .. (one or #missing .. " items") .. " not in bags"
        else
            text = kind .. ": put on " .. (gameId and name or one or #missing .. " items")
        end
        flag.act:SetShown(here > 0)
        flag.act.text:SetText("Equip")
        flag.run = function() equipSet(set, gameId) end
    else
        if set then
            left, faint = leftOver(), true
            text = kind .. " set is on"
        elseif #left > 0 then
            text = "Your swapped gear is still on"
        end
        local normal, called = setOf("Default")
        flag.note = #left > 0 and normal and "Puts on " .. called or nil
        for _, slot in ipairs(left) do
            local was = normal and normal[slot] or db.back[slot].was
            if was > 0 and not flag.note then
                table.insert(flag.ids, was)
            end
        end
        flag.act:SetShown(#flag.ids > 0 or flag.note ~= nil)
        flag.act.text:SetText("Swap back")
    end
    flag:SetShown(text ~= nil and not (faint and db.small))
    flag.text:SetText(text or "")
    flag.text:SetTextColor(unpack(faint and GREEN or WHITE))
    flag:SetAlpha(faint and 0.6 or 1)
    flag.glow:SetShown(glow)
    flag:SetScript("OnUpdate", glow and pulse or nil)
end

local function step(by)
    if not place then
        return
    end
    for i, b in ipairs(place.bosses) do
        if b == boss then
            show(place, place.bosses[(i - 1 + by) % #place.bosses + 1])
            return
        end
    end
end
local prev = button(main, "<", function() step(-1) end)
local nxt = button(main, ">", function() step(1) end)
for _, b in ipairs({ prev, nxt }) do
    b:SetSize(18, 20)
    b.text:SetPoint("CENTER")
end

placeMenu:SetPoint("TOPLEFT", PAD, -PAD)
placeMenu:SetWidth(WIDTH - 2 * PAD - 42)
prev:SetPoint("TOPLEFT", PAD - 2, -PAD - 24)
bossMenu:SetPoint("LEFT", prev, "RIGHT", 2, 0)
bossMenu:SetWidth(WIDTH - 2 * PAD - 36)
nxt:SetPoint("LEFT", bossMenu, "RIGHT", 2, 0)

---------------------------------------------------------------- timings

local function line(title)
    local k = label(main, "GameFontHighlightSmall", GREY)
    k:SetText(title)
    local v = label(main, "GameFontNormal", WHITE)
    v:SetWidth(WIDTH - LEFT - PAD)
    v:SetWordWrap(true)
    return k, v
end
local pressKey, press = line("Execute")
local extraKey, extra = line("Extra cast")
press:SetTextColor(unpack(RED))

---------------------------------------------------------------- loot

local function lootOpen()                              -- only folds away when there are timings above it
    return db.loot or not db.deathWish
end
local lootButton = button(main, "", function()
    if not db.deathWish then
        return
    end
    db.loot = not db.loot
    show(place, boss)
end, true)
lootButton:SetSize(WIDTH - 2 * PAD, 20)
lootButton.text:SetPoint("LEFT", 4, 0)

-- Upgrades and Junk. ns.rank decides which is which and puts them in order, BiS first.
local offset = 0           -- how far down the list has been scrolled
local tabs = {}
for i, name in ipairs({ "up", "junk" }) do
    local t = button(main, "", function()
        db.tab, offset = name, 0
        show(place, boss)
    end)
    t:SetSize((WIDTH - 2 * PAD - 4) / 2, 20)
    t.text:SetPoint("CENTER")
    t.back = t:CreateTexture(nil, "BACKGROUND")
    t.back:SetAllPoints()
    t.name = name
    tabs[i] = t
end
local more = label(main, "GameFontHighlightSmall", GREY)
more:SetWidth(WIDTH - 2 * PAD)
main:EnableMouseWheel(true)
main:SetScript("OnMouseWheel", function(_, delta)
    if boss and lootOpen() and not db.small and not menu:IsShown() then
        offset = offset - delta      -- show() keeps it within the list
        show(place, boss)
    end
end)

local items = {}
local function itemRow(i)
    if not items[i] then
        local r = button(main, "", function(self)          -- an upgrade opens its slot in the full loot view
            if self.up then
                openSlot(self.group, self.id)
            end
        end)
        r:SetSize(WIDTH - 2 * PAD, 30)
        r.icon = r:CreateTexture(nil, "ARTWORK")
        r.icon:SetSize(26, 26)
        r.icon:SetPoint("LEFT", 2, 0)
        r.text:SetPoint("TOPLEFT", 34, -2)
        r.text:SetPoint("TOPRIGHT", -52, -2)
        r.dps = label(r, "GameFontNormal", GREEN)
        r.dps:SetPoint("TOPRIGHT", -2, -2)
        r.text:SetWordWrap(false)
        r.sub = label(r, "GameFontHighlightSmall", GREY)
        r.sub:SetPoint("TOPLEFT", 34, -16)
        r.of = label(r, "GameFontHighlightSmall", GREY)       -- against your BiS for that slot
        r.of:SetPoint("TOPRIGHT", -2, -16)
        r.vs = label(r, "GameFontHighlightSmall", GREY)
        r.vs:SetPoint("TOPLEFT", 34, -28)
        r.vs:SetPoint("TOPRIGHT", -2, -28)
        r.vs:SetWordWrap(false)
        r.tick = r:CreateTexture(nil, "OVERLAY")
        r.tick:SetTexture("Interface\\RaidFrame\\ReadyCheck-Ready")
        r.tick:SetSize(22, 22)
        r.tick:SetPoint("CENTER", r.icon, "CENTER")
        r.badge = r:CreateTexture(nil, "OVERLAY", nil, 1)   -- a strip along the bottom of the icon
        r.badge:SetPoint("TOPLEFT", r.icon, "BOTTOMLEFT", 0, 12)
        r.badge:SetPoint("BOTTOMRIGHT", r.icon, "BOTTOMRIGHT")
        r.badge:SetColorTexture(0, 0, 0, 0.8)
        r.rank = label(r, "GameFontHighlightSmall", GREY)
        r.rank:SetDrawLayer("OVERLAY", 2)
        r.rank:SetPoint("CENTER", r.badge, "CENTER")
        r:SetScript("OnEnter", function(self)
            itemTooltip(self, self.id, self.sims)
        end)
        r:SetScript("OnLeave", hideTooltip)
        items[i] = r
    end
    return items[i]
end

local ready = label(main, "GameFontNormal", GOLD)              -- only while there's nothing to show
ready:SetWidth(WIDTH - 2 * PAD)
local status = label(main, "GameFontHighlightSmall", GREY)
status:SetWidth(WIDTH - 2 * PAD)
status:SetWordWrap(true)

-- Along the bottom, clear of the resize corner. The windows they open are further down.
local buttons = {}
for i, text in ipairs({ "Full loot", "My BiS", "Settings" }) do
    local b = button(main, text, nil, true)
    b:SetSize((WIDTH - 2 * PAD - 14 - 8) / 3, 20)
    b.text:SetPoint("CENTER")
    buttons[i] = b
end

local function layout()
    local y = -PAD - 24 - (boss and 20 or 0) - 8
    local function put(widget, x, gap)
        widget:ClearAllPoints()
        widget:SetPoint("TOPLEFT", main, "TOPLEFT", x, y)
        y = y - gap
    end
    if flag:IsShown() then
        put(flag, PAD, 28)
    end
    for _, pair in ipairs({ { pressKey, press }, { extraKey, extra } }) do
        if pair[2]:IsShown() then
            put(pair[1], PAD, 0)
            put(pair[2], LEFT, math.max(14, pair[2]:GetStringHeight()) + 5)
        end
    end
    if lootButton:IsShown() then
        put(lootButton, PAD, 23)
    end
    if tabs[1]:IsShown() then
        put(tabs[1], PAD, 0)
        put(tabs[2], PAD + tabs[1]:GetWidth() + 4, 24)
    end
    for _, r in ipairs(items) do
        if r:IsShown() then
            put(r, PAD, r:GetHeight() + 2)
        end
    end
    if more:IsShown() then
        put(more, PAD, math.max(11, more:GetStringHeight()) + 3)
    end
    y = y - 4
    if ready:IsShown() then
        put(ready, PAD, math.max(14, ready:GetStringHeight()) + 6)
    end
    if status:IsShown() then
        put(status, PAD, math.max(11, status:GetStringHeight()) + 6)
    end
    local x = PAD
    for i, b in ipairs(buttons) do
        put(b, x, i == #buttons and 20 or 0)
        x = x + b:GetWidth() + 4
    end
    main:SetHeight(-y + PAD)
end

function show(p, b)
    if b ~= boss then
        offset = 0
    end
    place, boss = p, b
    menu:Hide()
    for _, w in ipairs({ prev, nxt, bossMenu, lootButton }) do
        w:SetShown(boss ~= nil)
    end
    for _, w in ipairs({ pressKey, press, extraKey, extra }) do
        w:SetShown(boss ~= nil and not boss.trash and db.deathWish == true)
    end
    setFlag(boss)
    for _, w in ipairs({ tabs[1], tabs[2], more }) do
        w:Hide()
    end
    for _, row in ipairs(items) do
        row:Hide()
    end
    for _, w in ipairs({ placeMenu, buttons[1], buttons[2], buttons[3], grip }) do
        w:SetShown(not db.small)
    end
    ready:SetShown(not boss and not db.small)
    status:SetShown(not (boss and sim) and not db.small)
    buttons[3].back:SetColorTexture(unpack((sim or boss) and { 1, 1, 1, 0.07 } or { 0.2, 0.5, 0.2, 1 }))
    fold.text:SetText(db.small and "+" or "-")
    barBoss:SetShown(db.small or false)
    barPress:SetShown(db.small or false)
    bar:SetShown(db.small or false)
    placeMenu:SetEnabled(boss ~= nil)
    if boss then
        db.raid = place.name
        db.last[place.name] = boss.name
    end
    if db.small then
        for _, w in ipairs({ prev, nxt, bossMenu, lootButton, pressKey, press, extraKey, extra }) do
            w:Hide()
        end
        barBoss:SetText(boss and boss.name or "Raiding Companion")
        local n = boss and upgrades(boss) or 0
        barPress:SetTextColor(unpack(db.deathWish and RED or GREEN))
        barPress:SetText(boss and (db.deathWish and pressShort(boss) or n > 0 and n .. (n == 1 and " upgrade" or " upgrades")) or "")
        flag:ClearAllPoints()
        flag:SetPoint("TOPLEFT", PAD, -PAD - 22)
        main:SetHeight(2 * PAD + (flag:IsShown() and 44 or 20))
        return
    end
    if not boss then
        placeMenu.text:SetText("Raiding Companion")
        ready:SetText("Start here: add your sim CSV")
        status:SetText("1. Press the green Settings button. About has the steps to get one, and Import is where you paste it.\n"
            .. "2. Press My BiS and pick your best item for each slot.")
        layout()
        return
    end
    placeMenu.text:SetText(place.name)
    bossMenu.text:SetText(boss.name)
    status:SetText("No sim yet. Open Import in Settings to see DPS gains.")
    press:SetText(not boss.press and (place.timed and "No kill logged yet" or "No timing for this one")
        or boss.press .. (boss.at and " at " .. boss.at .. " (kill " .. boss.length .. ")" or "")
        .. ((boss.ends or "") ~= "" and "\nFight ends at " .. boss.ends or "")
        .. (boss.press and (boss.basis or "") ~= "" and "\n|cffa3a6b0" .. boss.basis .. "|r" or ""))
    extra:SetText(boss.extra or "-")

    local lists, bis, got = { up = {}, junk = {} }, 0, 0
    for _, item in ipairs(boss.loot) do
        table.insert(item.up and lists.up or lists.junk, item)
        if item.bis then
            bis = bis + 1
            got = got + (owned(item.id) and 1 or 0)
        end
    end
    lootButton.text:SetText((db.deathWish and (db.loot and "- " or "+ ") .. "Loot: " or "")
        .. (#lists.up == 1 and "1 upgrade" or #lists.up .. " upgrades")
        .. (bis > 0 and ", BiS " .. got .. " of " .. bis or ""))
    lootButton.text:SetTextColor(unpack(#lists.up == 0 and GREY or bis > 0 and got == bis and GREEN or GOLD))

    if lootOpen() then
        local list = db.tab == "junk" and lists.junk or lists.up
        for _, t in ipairs(tabs) do
            local on = lists[t.name] == list
            t:Show()
            t.text:SetText((t.name == "up" and "Upgrades (" or "Junk (") .. #lists[t.name] .. ")")
            t.text:SetTextColor(unpack(on and WHITE or GREY))
            t.back:SetColorTexture(1, 1, 1, on and 0.16 or 0.05)
        end
        offset = math.max(0, math.min(offset, #list - MAX_ITEMS))
        for i = 1, math.min(MAX_ITEMS, #list) do
            local item, row = list[i + offset], itemRow(i)
            local have = owned(item.id)
            row.id, row.sims, row.group, row.up = item.id, item.sims, item.group, item.up
            row.text:SetText(item.item)
            row.text:SetTextColor(unpack(have and GREY or colourOf(item.id)))
            row.dps:SetText(gainText(item.dps))
            row.badge:SetShown(item.rank ~= nil)
            showRank(row.rank, item.rank)
            row.dps:SetTextColor(unpack(have and GREY or (item.dps or 0) > 0 and GREEN or RED))
            local sub = item.bis and "BiS " .. item.slot:lower() or item.slot
            local third = item.vs
            if item.alt then      -- how the weapon did in the other hand
                sub = sub .. " (" .. item.alt .. ")"
            end
            if have then
                sub = sub .. ", achieved"
            elseif item.note ~= "" and item.alt and not third then
                third = item.note:sub(1, 1):upper() .. item.note:sub(2)      -- too long for one line
            elseif item.note ~= "" then
                sub = sub .. ", " .. item.note
            end
            row.sub:SetText(sub)
            row.of:SetText(item.of and item.of .. " of BiS" or "")
            row.vs:SetText(third or "")
            row:SetHeight(third and 42 or 30)
            row.sub:SetTextColor(unpack(have and GREEN or item.bis and GOLD or GREY))
            row.icon:SetTexture(iconOf(item.id))
            row.icon:SetDesaturated(have)
            row.icon:SetAlpha(have and 0.5 or 1)
            row.tick:SetShown(have)
            row:Show()
        end
        if #list == 0 then
            more:SetText(#boss.loot == 0 and "Nothing from here is in your sim or My BiS."
                or list == lists.up and "No upgrades here." or "Nothing here.")
            more:Show()
        elseif #list > MAX_ITEMS then
            more:SetText(offset + 1 .. " to " .. offset + MAX_ITEMS .. " of " .. #list .. ". Scroll for more.")
            more:Show()
        end
    end
    layout()
end

---------------------------------------------------------------- the full loot view

-- Every slot's upgrades from everywhere, best first.
local FULL, SIDE, LINES, LINE = 700, 104, 18, 20      -- width, slot list width, rows on show, row height
local full = window("FullLoot", "Full loot", FULL, 52 + LINES * LINE + 22)

-- Columns, measured from the left of a row.
local rowWidth = FULL - SIDE - 3 * PAD
local BOSS, GAIN = 206, rowWidth - 136
for _, c in ipairs({ { "Item", 22 }, { "From", BOSS }, { "DPS", GAIN }, { "Of BiS", GAIN + 50 }, { "Rank", GAIN + 98 } }) do
    local head = label(full, "GameFontHighlightSmall", GREY)
    head:SetPoint("TOPLEFT", SIDE + 2 * PAD + c[2], -34)
    head:SetText(c[1])
end
local fullMore = label(full, "GameFontHighlightSmall", GREY)
fullMore:SetPoint("BOTTOMLEFT", SIDE + 2 * PAD, 7)

local picked, fullOffset = nil, 0          -- picked: the one slot on show, by name, or nil for all
local focus                                -- the item that was clicked to get here, picked out in the list
local sideRows, fullRows = {}, {}

local function sideRow(i)
    if not sideRows[i] then
        local r = button(full, "", nil)
        r:SetSize(SIDE, LINE)
        r:SetPoint("TOPLEFT", PAD, -30 - (i - 1) * LINE)
        r.text:SetPoint("LEFT", 4, 0)
        r.count = label(r, "GameFontHighlightSmall", GREY)
        r.count:SetPoint("RIGHT", -4, 0)
        r.back = r:CreateTexture(nil, "BACKGROUND")
        r.back:SetAllPoints()
        r.back:SetColorTexture(1, 1, 1, 0.12)
        sideRows[i] = r
    end
    return sideRows[i]
end

local function fullRow(i)
    if not fullRows[i] then
        local r = button(full, "", function(self)       -- a click opens that boss in the main window
            for _, p in ipairs(places) do
                for _, b in ipairs(p.bosses) do
                    for _, item in ipairs(b.loot) do
                        if self.item and item.id == self.item.id then
                            show(p, b)
                            main:Show()
                            db.hidden = nil
                            return
                        end
                    end
                end
            end
        end)
        r:SetSize(rowWidth, LINE)
        r:SetPoint("TOPLEFT", SIDE + 2 * PAD, -50 - (i - 1) * LINE)
        r.back = r:CreateTexture(nil, "BACKGROUND")
        r.back:SetAllPoints()
        r.back:SetColorTexture(1, 1, 1, 0.12)
        r.icon = r:CreateTexture(nil, "ARTWORK")
        r.icon:SetSize(16, 16)
        r.icon:SetPoint("LEFT", 0, 0)
        r.tick = r:CreateTexture(nil, "OVERLAY")
        r.tick:SetTexture("Interface\\RaidFrame\\ReadyCheck-Ready")
        r.tick:SetSize(14, 14)
        r.tick:SetPoint("CENTER", r.icon, "CENTER")
        r.text:SetWordWrap(false)
        r.boss = label(r, "GameFontHighlightSmall", GREY)
        r.boss:SetPoint("LEFT", BOSS, 0)
        r.boss:SetWidth(GAIN - BOSS - 6)
        r.boss:SetWordWrap(false)
        r.dps = label(r, "GameFontNormal", GREEN)
        r.dps:SetPoint("LEFT", GAIN, 0)
        r.of = label(r, "GameFontHighlightSmall", GREY)
        r.of:SetPoint("LEFT", GAIN + 50, 0)
        r.rank = label(r, "GameFontHighlightSmall", GREY)
        r.rank:SetPoint("LEFT", GAIN + 98, 0)
        r:SetScript("OnEnter", function(self)
            if self.item then
                itemTooltip(self, self.item.id, self.item.sims)
            end
        end)
        r:SetScript("OnLeave", hideTooltip)
        fullRows[i] = r
    end
    return fullRows[i]
end

function showFull()
    local found = false
    for _, s in ipairs(slots) do
        found = found or s.name == picked
    end
    picked = found and picked or nil                    -- two-hand only has no off hand
    for i = #slots + 2, #sideRows do
        sideRows[i]:Hide()
    end
    for i = 0, #slots do
        local s, r = slots[i], sideRow(i + 1)
        r:Show()
        r.text:SetText(s and s.name or "All slots")
        r.text:SetTextColor(unpack(picked == (s and s.name) and GOLD or WHITE))
        r.count:SetText(s and #s.items or "")
        r.back:SetShown(picked == (s and s.name))
        r:SetScript("OnClick", function()
            picked, fullOffset, focus = s and s.name, 0, nil
            showFull()
        end)
    end

    local list = {}
    for _, s in ipairs(slots) do
        if not picked or picked == s.name then
            table.insert(list, { head = s.name })
            for _, item in ipairs(s.items) do
                table.insert(list, { item = item })
            end
            if #s.items == 0 then
                table.insert(list, { none = "No upgrades" })
            end
        end
    end
    fullOffset = math.max(0, math.min(fullOffset, #list - LINES))
    for i = 1, LINES do
        local e, r = list[i + fullOffset], fullRow(i)
        r:SetShown(e ~= nil)
        r.item = e and e.item
        if e then
            local item = e.item
            local have = item and owned(item.id) or false
            r:EnableMouse(item ~= nil)
            r.back:SetShown(item ~= nil and item.id == focus)
            r.icon:SetShown(item ~= nil)
            r.tick:SetShown(have)
            r.text:ClearAllPoints()
            r.text:SetPoint("LEFT", item and 22 or 0, 0)
            r.text:SetWidth(item and BOSS - 28 or rowWidth)
            r.text:SetText(item and item.item or e.head or e.none)
            r.text:SetTextColor(unpack(e.head and GOLD or (not item or have) and GREY or colourOf(item.id)))
            r.boss:SetText(item and item.boss or "")
            showRank(r.rank, item and item.rank)
            r.dps:SetText(item and (item.dps and gainText(item.dps) or "-") or "")
            r.dps:SetTextColor(unpack((not item or have or not item.dps) and GREY or item.dps > 0 and GREEN or RED))
            r.of:SetText(item and (item.bis and "BiS" or item.of) or "")
            r.of:SetTextColor(unpack(item and item.bis and GOLD or GREY))
            if item then
                r.icon:SetTexture(iconOf(item.id))
                r.icon:SetDesaturated(have)
                r.icon:SetAlpha(have and 0.5 or 1)
            end
        end
    end
    fullMore:SetText(not sim and "Import your sim CSV first."
        or #list > LINES and "Scroll for more. Click an item to open its boss." or "Click an item to open its boss.")
end

function openSlot(name, id)
    picked, fullOffset, focus = name, 0, id
    full:Show()
    full.place()
    full:Raise()
    showFull()
end

full:EnableMouseWheel(true)
full:SetScript("OnMouseWheel", function(_, delta)
    fullOffset = fullOffset - 3 * delta                 -- showFull() keeps it within the list
    showFull()
end)

---------------------------------------------------------------- My BiS

local PICK, PICK_LINE, PICK_ROWS = 582, 23, 24          -- width, line height, most lines on show
local COL = { Slot = PAD, Several = 80, Item = 126, DPS = 376, From = 430 }
local picks = window("Picks", "My BiS", PICK, 100)
picks:SetScript("OnHide", closeMenu)
local pickCount = label(picks, "GameFontHighlightSmall", GREY)
pickCount:SetPoint("TOPLEFT", 64, -PAD - 1)
for text, x in pairs(COL) do
    local head = label(picks, "GameFontHighlightSmall", GREY)
    head:SetPoint("TOPLEFT", x, -30)
    head:SetText(text)
end

-- The picks that count. db.bis holds a list for each slot; without "several" only its first item is
-- used, but the rest are kept in case it's switched back on.
local function activeBis()
    local out = {}
    for key, ids in pairs(db.bis) do
        local list = {}
        for n = 1, db.several[key] and #ids or 1 do
            if ns.fits(ids[n], db.weapons) then
                table.insert(list, ids[n])
            end
        end
        out[key] = list[1] and list or nil
    end
    return out
end

local function setPick(slot, n, id)                      -- no id: take the nth item out
    local ids = db.bis[slot.key] or {}
    for _, other in ipairs(ids) do
        if id and other == id then
            return                                       -- already in this slot's list
        end
    end
    if id then
        ids[n] = id
    elseif ids[n] then
        table.remove(ids, n)
    end
    db.bis[slot.key] = ids[1] and ids or nil
    refresh()
end

-- What the dropdown on line r offers.
local function pickChoices(r, text)
    local slot, n, entries = r.slot, r.n, {}
    local _, _, class = UnitClass("player")
    local function add(id, name, value, colour)
        table.insert(entries, { id = id, text = name, colour = colourOf(id), value = value,
            valueColour = colour, pick = function() setPick(slot, n, id) end })
    end
    if text == "" then
        table.insert(entries, { text = "None", colour = GREY, pick = function() setPick(slot, n, nil) end })
        local worn = GetInventoryItemID("player", slot.inventory)
        if worn and not hidden(worn) and ns.fits(worn, db.weapons) then
            add(worn, ns.itemName(worn, sim), "wearing", GREY)
        end
    end
    for _, c in ipairs(ns.choices(slot, text, sim, class, db.weapons)) do
        add(c.id, c.name, c.dps and (c.dps == 0 and "in sim" or gainText(c.dps)),
            (c.dps or 0) > 0 and GREEN or (c.dps or 0) < 0 and RED or GREY)
    end
    return entries
end

local pickRows = {}
local function pickRow(i)
    if pickRows[i] then
        return pickRows[i]
    end
    local y = -46 - (i - 1) * PICK_LINE
    local r = {}
    r.name = label(picks, "GameFontNormal", WHITE)
    r.name:SetPoint("TOPLEFT", COL.Slot, y - 3)
    r.several = button(picks, "", function()
        db.several[r.slot.key] = not db.several[r.slot.key] or nil
        refresh()
    end, true)
    r.several:SetSize(18, 18)
    r.several:SetPoint("TOPLEFT", COL.Several + 8, y - 1)
    r.several.tick = r.several:CreateTexture(nil, "OVERLAY")
    r.several.tick:SetTexture("Interface\\Buttons\\UI-CheckBox-Check")
    r.several.tick:SetSize(20, 20)
    r.several.tick:SetPoint("CENTER")
    r.several:SetScript("OnEnter", function(self)
        GameTooltip:SetOwner(self, "ANCHOR_RIGHT")
        GameTooltip:SetText("Tick to list several BiS items in this slot")
        GameTooltip:Show()
    end)
    r.several:SetScript("OnLeave", hideTooltip)
    r.drop = dropdown(picks, function(self)
        openMenu(self, function(text) return pickChoices(r, text) end, true)
    end)
    r.drop:SetPoint("TOPLEFT", COL.Item, y)
    r.drop:SetWidth(242)
    r.icon = r.drop:CreateTexture(nil, "ARTWORK")
    r.icon:SetSize(16, 16)
    r.icon:SetPoint("LEFT", 3, 0)
    r.tick = r.drop:CreateTexture(nil, "OVERLAY")
    r.tick:SetTexture("Interface\\RaidFrame\\ReadyCheck-Ready")
    r.tick:SetSize(14, 14)
    r.tick:SetPoint("CENTER", r.icon, "CENTER")
    r.drop:SetScript("OnEnter", function(self)
        if r.id then
            itemTooltip(self, r.id)
        end
    end)
    r.drop:SetScript("OnLeave", hideTooltip)
    r.dps = label(picks, "GameFontNormal", GREEN)
    r.dps:SetPoint("TOPLEFT", COL.DPS, y - 3)
    r.from = label(picks, "GameFontHighlightSmall", GREY)
    r.from:SetPoint("TOPLEFT", COL.From, y - 4)
    r.from:SetWidth(PICK - COL.From - PAD)
    r.from:SetWordWrap(false)
    pickRows[i] = r
    return r
end

local cutoffText = label(picks, "GameFontHighlightSmall", GREY)
cutoffText:SetPoint("BOTTOMLEFT", PAD, 13)
cutoffText:SetText("Smallest DPS gain that counts as an upgrade:")
local cutoff = input(picks)
cutoff:SetSize(44, 20)
cutoff:SetPoint("LEFT", cutoffText, "RIGHT", 8, 0)
cutoff:SetScript("OnEnterPressed", cutoff.ClearFocus)
cutoff:SetScript("OnEditFocusLost", function(self)
    db.minimum = tonumber(self:GetText()) or db.minimum
    refresh()
end)

local pickMore = label(picks, "GameFontHighlightSmall", GREY)
pickMore:SetPoint("BOTTOMRIGHT", -PAD, 13)
local pickOffset = 0

function showPicks()
    -- One line per pick. A slot with "several" ticked ends with an empty line to add another.
    local lines, chosen, got, active = {}, 0, 0, activeBis()
    for _, slot in ipairs(ns.slots) do
        local ids, several, have = db.bis[slot.key] or {}, db.several[slot.key], false
        if not (db.weapons == "two" and slot.key == "Off hand") then
            for n = 1, several and #ids + 1 or 1 do
                table.insert(lines, { slot = slot, n = n, id = ids[n] })
            end
        end
        for _, id in ipairs(active[slot.key] or {}) do
            have = have or owned(id)
        end
        if active[slot.key] then
            chosen, got = chosen + 1, got + (have and 1 or 0)
        end
    end
    local count = math.min(PICK_ROWS, #lines)
    pickOffset = math.max(0, math.min(pickOffset, #lines - count))
    for i = 1, math.max(count, #pickRows) do
        local r, e = pickRow(i), i <= count and lines[i + pickOffset]
        for _, w in ipairs({ r.name, r.several, r.drop, r.dps, r.from }) do
            w:SetShown(e and true or false)
        end
        if e then
            local slot, id = e.slot, e.id
            r.slot, r.n, r.id = slot, e.n, id
            r.name:SetText(slot.key)
            r.name:SetShown(e.n == 1)
            r.several:SetShown(e.n == 1)
            r.several.tick:SetShown(db.several[slot.key] or false)
            r.icon:SetShown(id ~= nil)
            r.tick:SetShown(id ~= nil and owned(id))
            r.drop.text:SetPoint("LEFT", id and 24 or 6, 0)
            r.drop.text:SetText(id and ns.itemName(id, sim) or e.n > 1 and "Add another" or "Choose")
            r.drop.text:SetTextColor(unpack(id and colourOf(id) or GREY))
            r.dps:SetText("")
            r.from:SetText("")
            if id then
                r.icon:SetTexture(iconOf(id))
                local gain = ns.gain(sim, id, slot.group)
                r.dps:SetText(gain and gain ~= 0 and gainText(gain) or "-")
                r.dps:SetTextColor(unpack((not gain or gain == 0) and GREY or gain > 0 and GREEN or RED))
                r.from:SetText(ns.itemSource(id))
                if not ns.fits(id, db.weapons) then
                    r.drop.text:SetTextColor(unpack(GREY))
                    r.dps:SetText("")
                    r.from:SetText(db.weapons == "two" and "Off: two-hand only" or "Off: one-hand only")
                end
            end
        end
    end
    picks:SetHeight(48 + count * PICK_LINE + 34)
    pickMore:SetText(#lines > count and "Scroll for more" or "")
    pickCount:SetText(chosen == 0 and "Pick your best item for each slot"
        or "You have " .. got .. " of " .. chosen .. " slots")
    if not cutoff:HasFocus() then
        cutoff:SetText(tostring(db.minimum))
    end
end
picks:EnableMouseWheel(true)
picks:SetScript("OnMouseWheel", function(_, delta)
    if not menu:IsShown() then
        pickOffset = pickOffset - 2 * delta             -- showPicks() keeps it within the list
        showPicks()
    end
end)

---------------------------------------------------------------- Settings, and its Import tab

local NAV, IMPORT = 98, 488                             -- the tabs down the left, and the page beside them
local settings = window("Settings", "Settings", NAV + IMPORT, 300)
settings:SetScript("OnHide", closeMenu)
local pages, navTabs = {}, {}
local showSettings                                       -- (name) or () for the tab that's open
for i, name in ipairs({ "General", "Gear sets", "Import", "About" }) do
    local page = CreateFrame("Frame", nil, settings)
    page:SetPoint("TOPLEFT", NAV, 0)
    page:SetPoint("BOTTOMRIGHT")
    page.startDrag, page.stopDrag = settings.startDrag, settings.stopDrag
    page:Hide()
    pages[name] = page
    local t = button(settings, name, function() showSettings(name) end, true)
    t:SetSize(NAV - 2 * PAD, 22)
    t:SetPoint("TOPLEFT", PAD, -36 - (i - 1) * 26)
    t.text:SetPoint("LEFT", 6, 0)
    navTabs[name] = t
end
local import = pages.Import
local function importText(font, colour, y, text)
    local t = label(import, font, colour)
    t:SetPoint("TOPLEFT", PAD, y)
    t:SetWidth(IMPORT - 2 * PAD)
    t:SetWordWrap(true)
    t:SetSpacing(3)
    t:SetText(text)
    return t
end
importText("GameFontNormal", GOLD, -36, "Paste your CSV")
importText("GameFontHighlight", WHITE, -54, "Open the CSV in Notepad, press Ctrl+A then Ctrl+C. The steps to get one are in About.")
importText("GameFontNormal", RED, -78, "The game will freeze for 10 to 30 seconds after you paste.\n"
    .. "That's normal while it imports, so wait for it. Don't do it in a fight.")
local paste = input(import)
paste:SetMultiLine(true)
paste:SetSize(IMPORT - 2 * PAD, 40)
paste:SetPoint("TOPLEFT", PAD, -120)
local pasteHint = label(paste, "GameFontHighlightSmall", GREY)
pasteHint:SetPoint("CENTER")
pasteHint:SetText("Click here, then press Ctrl+V")
local result = importText("GameFontHighlight", WHITE, -170, "")
import.planner = importText("GameFontHighlight", WHITE, -222, "Or press Load sim CSV in the planner on your PC, then type /reload here.")
local toPicks = button(import, "Pick my BiS", nil, true)
toPicks:SetSize(110, 20)
toPicks:SetPoint("BOTTOMLEFT", PAD, PAD)
toPicks.text:SetPoint("CENTER")

-- A sim export can be over a megabyte, and the game freezes if a text box has to draw that. So the
-- box first holds only a little, and the rest is caught one character at a time as it's pasted. Some
-- versions of the game cut those off at the box's limit too. If that happens the limit is lifted
-- (db.wholeBox, so it's remembered) and the export has to be pasted once more.
local LIMIT = 2500                                  -- a real export is always longer than this
local buffer, count, bytes, pastedAt = {}, 0, 0, nil
local function readCsv(text)
    local new, problem = ns.readSim(text)
    if not new then
        result:SetTextColor(unpack(RED))
        result:SetText(problem .. " " .. BreakUpLargeNumbers(#text) .. " characters arrived. Copy the whole file and paste it again.")
        return
    end
    new.date, new.at = date("%d %b"):gsub("^0", "") .. "", time()
    db.sim = new
    refresh()
    follow()                                        -- with no sim there was nothing to switch to
    result:SetTextColor(unpack(GREEN))
    result:SetText("Imported " .. new.count .. " items." .. (new.skipped > 0 and " Left out " .. new.skipped
        .. " results that change more than one item at once." or "")
        .. (next(db.bis) and "" or " Now pick your BiS."))
end
local function readPaste(text)
    paste:SetText("")
    paste:ClearFocus()
    readCsv(text)
end
local function liftLimit()
    db.wholeBox = true
    paste:SetText("")
    paste:SetMaxBytes(0)
    paste:SetFocus()
    result:SetTextColor(unpack(GOLD))
    result:SetText("Only the start of that arrived. Press Ctrl+V once more. The game will freeze for 10 to 30 seconds.")
end
paste:SetMaxBytes(LIMIT)
paste:SetScript("OnChar", function(self, c)
    if db.wholeBox then
        return
    end
    if pastedAt ~= GetTime() then
        buffer, count, bytes, pastedAt = {}, 0, 0, GetTime()
        self:SetScript("OnUpdate", function()
            self:SetScript("OnUpdate", nil)
            local text = table.concat(buffer)
            buffer, count, bytes, pastedAt = {}, 0, 0, nil
            if #text >= 10 and #text <= LIMIT then  -- less than 10 was typed, not pasted
                liftLimit()
            elseif #text > LIMIT then
                readPaste(text)
            end
        end)
    end
    count, bytes = count + 1, bytes + #c
    buffer[count] = c
end)
paste:SetScript("OnTextChanged", function(self, typed)
    local text = self:GetText()
    if not typed or #text < 10 then
        return
    elseif db.wholeBox then
        readPaste(text)
    elseif bytes == 0 then                          -- OnChar reported nothing at all
        liftLimit()
    end
end)
paste:SetScript("OnEditFocusGained", function() pasteHint:Hide() end)
paste:SetScript("OnEditFocusLost", function() pasteHint:Show() end)
import:SetScript("OnShow", function() result:SetText("") end)

---------------------------------------------------------------- opening things

---------------------------------------------------------------- Settings: General

local general = pages.General
do
    local head = label(general, "GameFontNormal", GOLD)
    head:SetPoint("TOPLEFT", PAD, -40)
    head:SetText("Weapons to show")
    local note = label(general, "GameFontHighlightSmall", GREY)
    note:SetPoint("TOPLEFT", PAD, -86)
    note:SetWidth(IMPORT - 2 * PAD)
    note:SetWordWrap(true)
    note:SetText("Applies to loot, ranks and My BiS. Picks that don't fit are kept, but don't count.")
end
local weaponTabs = {}
for i, choice in ipairs({ { "All weapons" }, { "Two-hand", "two" }, { "One-hand", "one" } }) do
    local t = button(general, choice[1], function()
        db.weapons = choice[2]
        refresh()
    end, true)
    t:SetSize(96, 20)
    t:SetPoint("TOPLEFT", PAD + (i - 1) * 100, -60)
    t.text:SetPoint("CENTER")
    t.weapons = choice[2]
    weaponTabs[i] = t
end
do
    local head = label(general, "GameFontNormal", GOLD)
    head:SetPoint("TOPLEFT", PAD, -118)
    head:SetText("Death Wish timing")
end
general.wish = button(general, "", function()
    db.deathWish = not db.deathWish
    refresh()
end, true)
general.wish:SetSize(96, 20)
general.wish:SetPoint("TOPLEFT", PAD, -138)
general.wish.text:SetPoint("CENTER")
general.wishNote = label(general, "GameFontHighlightSmall", GREY)
general.wishNote:SetPoint("TOPLEFT", PAD, -164)
general.wishNote:SetWidth(IMPORT - 2 * PAD)
general.wishNote:SetWordWrap(true)
local function showGeneral()
    general.wish.text:SetText(db.deathWish and "On" or "Off")
    general.wish.text:SetTextColor(unpack(db.deathWish and GREEN or GREY))
    general.wishNote:SetText("For Fury warriors. Shows the boss health to press Death Wish at, and the times from your logs."
        .. (db.deathWish and #ns.data.raids == 0 and " There are no timings yet: they come from the planner app on your PC." or ""))
    for _, t in ipairs(weaponTabs) do
        local on = db.weapons == t.weapons
        t.text:SetTextColor(unpack(on and GOLD or GREY))
        t.back:SetColorTexture(1, 1, 1, on and 0.16 or 0.05)
    end
    return 200
end

---------------------------------------------------------------- Settings: About

local aboutText = label(pages.About, "GameFontHighlight", WHITE)
aboutText:SetPoint("TOPLEFT", PAD, -40)
aboutText:SetWidth(IMPORT - 2 * PAD)
aboutText:SetWordWrap(true)
aboutText:SetSpacing(4)
local function showAbout()
    -- The names of the buttons are the ones in the sim's own source, github.com/wowsims/forever.
    local guide = "|cffffd100How to get your upgrades CSV|r\n"
        .. "1. Go to wowsims.com/forever and choose your class and spec.\n"
        .. "2. Use Import to load your character. Check the talents, buffs and fight settings.\n"
        .. "3. Open Upgrades, then the Drops tab.\n"
        .. "4. Press Browse all and tick Raids, and anything else you want compared.\n"
        .. "5. Press Find next upgrade and wait for it to finish.\n"
        .. "6. On the Results tab, press Export CSV.\n"
        .. "7. Open that file in Notepad, press Ctrl+A then Ctrl+C, and paste it under Import here.\n"
        .. "    The game freezes for 10 to 30 seconds while it imports. That's normal.\n"
        .. "Do it again when your gear changes, since every gain is measured against what you wear.\n"
    local lines, fights = {}, 0
    for _, p in ipairs(db.deathWish and ns.data.raids or {}) do
        local dates, seen, none, n = {}, {}, {}, 0
        for _, b in ipairs(p.bosses) do
            if b.date then
                n = n + 1
                if not seen[b.date] then
                    seen[b.date] = true
                    table.insert(dates, b.date)
                end
            else
                table.insert(none, b.name)
            end
        end
        fights = fights + n
        table.insert(lines, "|cffffd100" .. p.name .. ":|r " .. n .. " of " .. #p.bosses .. " bosses"
            .. (n > 0 and ", from " .. table.concat(dates, " and ") or ""))
        if n > 0 and #none > 0 then
            table.insert(lines, "    No kill yet: " .. table.concat(none, ", "))
        end
    end
    if #lines > 0 then
        table.insert(lines, 1, "You have timings for " .. fights .. " bosses, each from " .. (ns.data.method or "the newest kill") .. " in your logs.\n")
        table.insert(lines, "")
    end
    table.insert(lines, 1, guide)
    table.insert(lines, "|cffffd100Sim:|r " .. (sim and string.format("%.0f DPS, loaded %s", sim.dps or 0, sim.date)
        or "none loaded yet"))
    local version = C_AddOns and C_AddOns.GetAddOnMetadata and C_AddOns.GetAddOnMetadata(ADDON, "Version")
    if version then
        table.insert(lines, "|cffffd100Version:|r " .. version)
    end
    aboutText:SetText(table.concat(lines, "\n"))
    return 60 + aboutText:GetStringHeight()
end

---------------------------------------------------------------- Settings: Gear sets

local SETS = IMPORT
local sets = pages["Gear sets"]
local setKind = "Default"
local kindTabs, setRows = {}, {}
local showSets
for i, kind in ipairs({ "Default", unpack(KINDS) }) do
    local t = button(sets, "", function()
        setKind = kind
        menu:Hide()
        showSettings()
    end, true)
    t:SetSize((SETS - 2 * PAD - 21) / 8, 20)
    t:SetPoint("TOPLEFT", PAD + (i - 1) * (t:GetWidth() + 3), -36)
    t.text:SetFontObject("GameFontHighlightSmall")
    t.text:SetPoint("CENTER")
    t.text:SetText(kind)
    t.kind = kind
    kindTabs[i] = t
end
local setNote = label(sets, "GameFontHighlightSmall", GREY)
setNote:SetPoint("TOPLEFT", PAD, -64)
setNote:SetWidth(SETS - 2 * PAD)
setNote:SetWordWrap(true)

local function setItem(slot, id)
    db.sets[setKind] = db.sets[setKind] or {}
    db.sets[setKind][slot] = id
    show(place, boss)
    showSettings()
end

-- Everything you're carrying that can be worn, by name.
local function setChoices(text)
    local entries, seen = {}, {}
    local set = db.sets[setKind] or {}
    local function add(id)
        local spots = id and not hidden(id) and not seen[id] and FITS[equipLoc(id) or ""]
        if not spots then
            return
        end
        seen[id] = true
        local name = ns.itemName(id, sim)
        if not name:lower():find(text:lower(), 1, true) and tostring(id) ~= text then
            return
        end
        local isOn = false
        for _, slot in ipairs(spots) do
            if set[slot] == id then
                return                                   -- already in this set
            end
            isOn = isOn or worn(slot) == id
        end
        table.insert(entries, { id = id, text = name, colour = colourOf(id), value = isOn and "wearing" or "",
            pick = function()
                -- A second ring, trinket or weapon goes in the other slot if the first is taken.
                setItem(set[spots[1]] and spots[2] and not set[spots[2]] and spots[2] or spots[1], id)
            end })
    end
    for bag = 0, 4 do
        for n = 1, C_Container.GetContainerNumSlots(bag) or 0 do
            add(C_Container.GetContainerItemID(bag, n))
        end
    end
    for _, s in ipairs(GEAR_SLOTS) do
        add(worn(s[1]) > 0 and worn(s[1]) or nil)
    end
    local id = tonumber(text)                            -- something that's in the bank, by its number
    if id and not seen[id] then
        add(id)
    end
    table.sort(entries, function(a, b) return a.text < b.text end)
    return entries
end

local addItem = dropdown(sets, function(self) openMenu(self, setChoices, true) end)
addItem:SetWidth(250)
addItem.text:SetText("Add an item from your bags")

-- One of the game's own sets, or a custom one.
local gameSet = dropdown(sets, function(self)
    openMenu(self, function()
        local entries = { { text = setKind == "Default" and "None: put back what I had on" or "None", colour = GREY, pick = function()
            db.picked[setKind] = nil
            show(place, boss)
            showSettings()
        end } }
        for _, x in ipairs(gameSets()) do
            table.insert(entries, { text = x.name, pick = function()
                db.picked[setKind] = x.id
                show(place, boss)
                showSettings()
            end })
        end
        return entries
    end)
end)
gameSet:SetWidth(250)
gameSet:SetPoint("TOPLEFT", PAD, -98)
local ownTick = button(sets, "", function()
    db.own[setKind] = not db.own[setKind] or nil
    menu:Hide()
    show(place, boss)
    showSettings()
end, true)
ownTick:SetSize(18, 18)
ownTick:SetPoint("TOPLEFT", PAD + 262, -99)
ownTick.tick = ownTick:CreateTexture(nil, "OVERLAY")
ownTick.tick:SetTexture("Interface\\Buttons\\UI-CheckBox-Check")
ownTick.tick:SetSize(20, 20)
ownTick.tick:SetPoint("CENTER")
local ownText = label(sets, "GameFontHighlightSmall", WHITE)
ownText:SetPoint("LEFT", ownTick, "RIGHT", 6, 0)
ownText:SetText("Don't use a gear set")
local wearing = button(sets, "Fill with what I'm wearing", function()
    db.sets[setKind] = {}
    for _, s in ipairs(GEAR_SLOTS) do
        if worn(s[1]) > 0 then
            db.sets[setKind][s[1]] = worn(s[1])
        end
    end
    show(place, boss)
    showSettings()
end, true)
wearing:SetSize(180, 20)
wearing.text:SetPoint("CENTER")

local function setRow(i)
    if setRows[i] then
        return setRows[i]
    end
    local r = CreateFrame("Frame", nil, sets)
    r:SetSize(SETS - 2 * PAD, 22)
    r.where = button(r, "", function()                   -- rings, trinkets and weapons: the other slot
        local set, other = db.sets[setKind], r.other
        if other then
            set[r.slot], set[other] = set[other], set[r.slot]
            show(place, boss)
            showSettings()
        end
    end, true)
    r.where:SetSize(84, 20)
    r.where:SetPoint("LEFT")
    r.where.text:SetPoint("LEFT", 6, 0)
    r.item = button(r, "", nil)
    r.item:SetSize(228, 20)
    r.item:SetPoint("LEFT", 92, 0)
    r.icon = r.item:CreateTexture(nil, "ARTWORK")
    r.icon:SetSize(16, 16)
    r.icon:SetPoint("LEFT", 2, 0)
    r.item.text:SetPoint("LEFT", 22, 0)
    r.item.text:SetPoint("RIGHT", -2, 0)
    r.item.text:SetWordWrap(false)
    r.item:SetScript("OnEnter", function(self) itemTooltip(self, r.id) end)
    r.item:SetScript("OnLeave", hideTooltip)
    r.state = label(r, "GameFontHighlightSmall", GREY)
    r.state:SetPoint("LEFT", 326, 0)
    r.drop = button(r, "x", function() setItem(r.slot, nil) end)
    r.drop:SetSize(20, 20)
    r.drop:SetPoint("RIGHT")
    r.drop.text:SetPoint("CENTER")
    setRows[i] = r
    return r
end

-- The slot this item could move to: the other ring, trinket or hand, if what's there can take its place.
local function otherSlot(set, slot)
    for _, other in ipairs(FITS[equipLoc(set[slot]) or ""] or {}) do
        if other ~= slot then
            for _, fits in ipairs(set[other] and FITS[equipLoc(set[other]) or ""] or { slot }) do
                if fits == slot then
                    return other
                end
            end
        end
    end
end

function showSets()                                      -- returns the height it needs
    for _, t in ipairs(kindTabs) do
        local on, filled = t.kind == setKind, setOf(t.kind)
        t.text:SetTextColor(unpack(on and GOLD or filled and GREEN or GREY))
        t.back:SetColorTexture(1, 1, 1, on and 0.16 or 0.05)
    end
    local listed, top = db.own[setKind], 128
    ownTick.tick:SetShown(listed or false)
    gameSet:SetEnabled(not listed)
    gameSet:SetAlpha(listed and 0.4 or 1)
    addItem:SetShown(listed or false)
    wearing:SetShown(listed or false)
    local set, count, moves = listed and db.sets[setKind] or {}, 0, false
    for _, s in ipairs(GEAR_SLOTS) do
        local id = set[s[1]]
        if id then
            count = count + 1
            local r = setRow(count)
            r.slot, r.id, r.other = s[1], id, otherSlot(set, s[1])
            moves = moves or r.other ~= nil
            r:SetPoint("TOPLEFT", PAD, -top - (count - 1) * 24)
            r.where.text:SetText(s[2])
            r.where.text:SetTextColor(unpack(r.other and WHITE or GREY))
            r.icon:SetTexture(iconOf(id))
            r.item.text:SetText(ns.itemName(id, sim))
            r.item.text:SetTextColor(unpack(colourOf(id)))
            local on = worn(s[1]) == id or PAIR[s[1]] and worn(PAIR[s[1]]) == id
            r.state:SetText(on and "wearing" or carried(id) and "in bags" or owned(id) and "in bank" or "don't have it")
            r.state:SetTextColor(unpack(on and GREEN or carried(id) and GREY or RED))
            r:Show()
        end
    end
    for i = count + 1, #setRows do
        setRows[i]:Hide()
    end
    local chosen, name = setOf(setKind)
    gameSet.text:SetText(not listed and chosen and name or #gameSets() == 0 and "No gear sets saved" or "Choose a gear set")
    if setKind == "Default" then
        setNote:SetText("Your normal gear. Swap back puts this on after a boss that needed another set. "
            .. "Without one, it puts back what you had on before.")
    elseif not chosen then
        setNote:SetText(listed and "Add only the items to swap in on " .. setKind .. " bosses, or fill it with everything you're wearing."
            or "Choose a gear set to put on for " .. setKind .. " bosses. The add-on shows nothing for a type without one.")
    else
        setNote:SetText("On " .. setKind .. " bosses, Equip " .. (listed
            and "swaps these in and leaves the rest of your gear on." or "puts on this gear set.")
            .. (moves and " Click a slot's name to use the other slot." or ""))
    end
    addItem:SetPoint("TOPLEFT", PAD, -top - 4 - count * 24)
    wearing:SetPoint("LEFT", addItem, "RIGHT", 12, 0)
    return top + (listed and 36 + count * 24 or 0)
end

local openTab = "General"
function showSettings(name)
    openTab = name or openTab
    if name then
        menu:Hide()
    end
    for key, page in pairs(pages) do
        local on = key == openTab
        page:SetShown(on)
        navTabs[key].text:SetTextColor(unpack(on and GOLD or WHITE))
        navTabs[key].back:SetColorTexture(1, 1, 1, on and 0.16 or 0.05)
    end
    local height = openTab == "General" and showGeneral() or openTab == "Gear sets" and showSets()
        or openTab == "About" and showAbout() or 290
    import.planner:SetShown(db.deathWish == true)
    settings:SetHeight(math.max(150, height))
end

local function toggle(f, fill)
    return function()
        f:SetShown(not f:IsShown())
        if f:IsShown() then
            f.place()
            f:Raise()
            if fill then
                fill()
            end
        end
    end
end
buttons[1]:SetScript("OnClick", toggle(full, function() showFull() end))
buttons[2]:SetScript("OnClick", toggle(picks, showPicks))

buttons[3]:SetScript("OnClick", toggle(settings, function()
    showSettings(not (sim or boss) and "Import" or nil)       -- the first thing to do
end))
toPicks:SetScript("OnClick", function()
    settings:Hide()
    picks:Show()
    picks.place()
    showPicks()
end)
main:SetScript("OnHide", closeMenu)

local function redraw()
    if main:IsShown() then
        show(place, boss)
    end
    if full:IsShown() then
        showFull()
    end
    if picks:IsShown() then
        showPicks()
    end
    if settings:IsShown() then
        showSettings()
    end
end

-- The CSV pasted in game or the one loaded in the planner, whichever is newer. Fetching logs doesn't make
-- the planner's one any newer.
local isWarrior                      -- the planner's sim is a warrior's, and its file is there on every character
local function newestSim()
    local mine, planned = db.sim, isWarrior and ns.data.sim or nil
    if mine and planned then
        return (planned.at or 0) > (mine.at or 0) and planned or mine
    end
    return mine or planned
end

-- The planner's raids in its own order, with each boss's timing and loot.
local function withTimings(ranked)
    local out = {}
    for i, r in ipairs(ns.data.raids) do
        local loot = {}
        for _, p in ipairs(ranked) do
            for _, b in ipairs(p.name == r.name and p.bosses or {}) do
                loot[b.name] = b.loot
            end
        end
        local p = { name = r.name, zone = r.zone, ready = r.ready, timed = true, bosses = {} }
        for n, b in ipairs(r.bosses) do
            p.bosses[n] = { name = b.name, id = b.id, pct = b.pct, at = b.at, length = b.length, press = b.press, extra = b.extra, ends = b.ends, date = b.date, basis = b.basis,
                loot = loot[b.name] or {} }
        end
        if loot.Trash then
            table.insert(p.bosses, { name = "Trash", trash = true, loot = loot.Trash })
        end
        out[i] = p
    end
    return out
end

-- Works everything out again, after an import or a new pick, and stays on the same boss if it can.
function refresh()
    sim = ns.withSingles(newestSim(), isWarrior and ns.data.singles)
    local timed = db.deathWish and #ns.data.raids > 0
    if sim or timed or next(db.bis) then
        places, slots = ns.rank(sim, activeBis(), db.minimum, db.weapons)
        places = timed and withTimings(places) or places
    else
        places, slots = {}, {}                      -- nothing imported or picked yet
    end
    local p = places[1]
    for _, x in ipairs(places) do
        if x.name == db.raid then
            p = x
        end
    end
    local spot = offset
    show(p, p and remembered(p))
    offset = spot                                   -- the boss is a new table, so show() went to the top
    redraw()
end

---------------------------------------------------------------- events and /rcomp

-- Where the player is: the raid or dungeon in the list, if it's there, its number and the area's name.
local function whereabouts()
    local name, _, _, _, _, _, _, zone = GetInstanceInfo()
    local area = GetSubZoneText()
    if not hidden(area) and (area or "") == "" then
        area = GetMinimapZoneText()
    end
    if hidden(name, zone) or not zone then
        return
    end
    for _, p in ipairs(places) do
        if p.zone == zone or p.name == ns.zones[zone] or p.name == name then
            return p, zone, not hidden(area) and area or ""
        end
    end
end

-- Shows the boss of the area the player is standing in, or failing that the raid. Only when the area
-- changes, so a boss picked by hand stays until then. again: work it out once more in the same area.
local fighting = false               -- a boss: walking about the room mustn't change what's on show
function follow(again)
    if fighting then
        return
    end
    local p, zone, area = whereabouts()
    if not p then
        db.area = nil
        return
    elseif not again and db.area == zone .. area then
        return
    end
    db.area = zone .. area
    local name = ns.bossIn(zone, area, db.learned, db.killed, p == place and boss.name)
    for _, b in ipairs(p.bosses) do
        if b.name == name then
            if b ~= boss then
                show(p, b)
            end
            return
        end
    end
    if p ~= place then
        show(p, remembered(p))
    end
end

local function encounter(id, name)
    if hidden(id, name) then
        return
    end
    for _, p in ipairs(places) do
        for _, b in ipairs(p.bosses) do
            if (b.id and b.id == id) or b.name == name then
                return p, b
            end
        end
    end
end

local INVENTORY = { Head = 1, Neck = 2, Shoulders = 3, Back = 15, Chest = 5, Wrist = 9, Hands = 10, Waist = 6, Legs = 7,
    Feet = 8, ["Ring 1"] = 11, ["Ring 2"] = 12, ["Trinket 1"] = 13, ["Trinket 2"] = 14, ["Main hand"] = 16,
    ["Off hand"] = 17, Ranged = 18 }
for _, s in ipairs(ns.slots) do
    s.inventory = INVENTORY[s.key]
end

-- What this character had saved, brought up to date. Before 3.1 warriors had an add-on of their own, Raiding Companion
-- Warrior, once called Death Wish Planner, which kept one set of picks for the whole account. If its folder is still
-- there it loads first, and what it saved goes to the warriors, over whatever was picked here, and turns Death Wish on.
function ns.startingDB(own)
    local old = RaidingCompanionWarriorDB or DeathWishPlannerDB
    if isWarrior and old and not own.fromWarrior then
        local merged = {}
        for k, v in pairs(own) do
            merged[k] = v
        end
        for k, v in pairs(old) do
            merged[k] = v
        end
        if merged.sets and own.sets then
            merged.sets = {}
            for _, from in ipairs({ own.sets, old.sets }) do
                for kind, set in pairs(from) do
                    merged.sets[kind] = set
                end
            end
        end
        merged.fromWarrior, merged.deathWish = true, true
        own = merged
    elseif isWarrior and own.deathWish == nil and #ns.data.raids > 0 then
        own.deathWish = true                        -- the planner is in use, but the old folder is gone
    end
    own.last, own.several, own.bis = own.last or {}, own.several or {}, own.bis or {}
    own.learned, own.killed, own.back = own.learned or {}, own.killed or {}, own.back or {}
    if not own.at then                              -- window places saved by the planner's add-on 1.6 or older
        own.at = { Main = own.left and own.top and { own.left, own.top } or nil,
            FullLoot = own.fullLeft and own.fullTop and { own.fullLeft, own.fullTop } or nil }
        own.left, own.top, own.fullLeft, own.fullTop = nil, nil, nil, nil
    end
    if not own.sets then
        own.sets = {}
        if own.kinds and own.kinds.Undead then      -- the tick box in 2.5 and 2.6, which meant this trinket
            own.sets.Undead = { [worn(14) == 13209 and 14 or 13] = 13209 }
        end
        own.kinds = nil
    end
    for key, id in pairs(own.bis) do
        if type(id) == "number" then                -- one item a slot, before Several
            own.bis[key] = { id }
        end
    end
    own.raid, own.small = own.raid or own.place, own.small or own.folded       -- renamed
    own.place, own.folded = nil, nil
    return own
end

local events = CreateFrame("Frame")
events:RegisterEvent("ADDON_LOADED")
events:RegisterEvent("PLAYER_ENTERING_WORLD")
events:RegisterEvent("BAG_UPDATE_DELAYED")          -- loot picked up, banked or equipped
events:RegisterEvent("PLAYER_EQUIPMENT_CHANGED")
for _, name in ipairs({ "ZONE_CHANGED", "ZONE_CHANGED_INDOORS", "ZONE_CHANGED_NEW_AREA", "ENCOUNTER_START",
    "ENCOUNTER_END", "EQUIPMENT_SETS_CHANGED" }) do
    pcall(events.RegisterEvent, events, name)       -- may not be offered to add-ons
end

events:SetScript("OnEvent", function(_, event, first, second, _, _, success)
    if event == "ADDON_LOADED" then
        if first ~= ADDON then
            return
        end
        local _, class = UnitClass("player")
        isWarrior = class == "WARRIOR"
        RaidingCompanionDB = ns.startingDB(RaidingCompanionDB or {})
        db = RaidingCompanionDB
        if not db.own then                                          -- before 3.4 only Default could use the game's sets
            db.own, db.picked = { Default = db.ownDefault }, { Default = db.gameSet }
            for _, kind in ipairs(KINDS) do
                db.own[kind] = next(db.sets[kind] or {}) and true or nil
            end
            db.ownDefault, db.gameSet = nil, nil
        end
        if not db.started and db.deathWish and ns.data.bis then     -- the first time: start from the planner's bis.json
            db.started = true
            for _, x in ipairs(ns.data.bis) do
                db.bis[x.slot] = db.bis[x.slot] or { x.id }
            end
        end
        db.minimum = db.minimum or db.deathWish and ns.data.min_dps or 3
        if db.wholeBox then
            paste:SetMaxBytes(0)
        end
        main.place()
        refresh()
        main:SetShown(not db.hidden)
        events:UnregisterEvent("ADDON_LOADED")
    elseif not db then
        return
    elseif event == "BAG_UPDATE_DELAYED" or event == "PLAYER_EQUIPMENT_CHANGED" or event == "EQUIPMENT_SETS_CHANGED" then
        if returning and (GetTime() > returning or #leftOver() == 0) then
            returning = nil
        elseif returning and not InCombatLockdown() then
            toNormal()
        end
        if not menu:IsShown() then
            redraw()
        end
    elseif event == "ENCOUNTER_START" then
        fighting = true
        local p, b = encounter(first, second)
        if b then
            local here, zone, area = whereabouts()
            if here == p and area ~= "" then
                ns.learnArea(zone, area, b.name, db.learned)
            end
            show(p, b)
        end
    elseif event == "ENCOUNTER_END" then
        fighting = false
        local _, b = encounter(first, second)
        local killed = b and not hidden(success) and success == 1
        if killed then
            db.killed[b.name] = time()
        end
        follow(killed and b == boss)                -- after a kill, on to the next one in this area
    else
        fighting = fighting and event ~= "PLAYER_ENTERING_WORLD"
        follow()                                    -- the player went somewhere
    end
end)

for i, command in ipairs({ "/rcomp", "/rcw", "/dw", "/deathwish" }) do
    _G["SLASH_RAIDINGCOMPANION" .. i] = command
end
SlashCmdList.RAIDINGCOMPANION = function(msg)
    if (msg or ""):lower():match("^%s*reset") then      -- bring a lost window back
        db.at, db.scale = {}, nil
        for _, f in ipairs(windows) do
            f.place()
        end
        main:Show()
    else
        main:SetShown(not main:IsShown())
    end
    if main:IsShown() then
        show(place, boss)
    end
    db.hidden = not main:IsShown() or nil
end
