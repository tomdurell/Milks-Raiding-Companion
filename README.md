# Raiding Companion planner

A small Windows app for Fury warriors in WoW Forever. It reads your guild's raid logs from Warcraft Logs, works out
the boss health % to press Death Wish at, and sends the timings to the **Raiding Companion** add-on in game.

It covers Hyjal Summit, The Barrow Deeps and Onyxia's Lair.

![The planner's list of logs and its timing options](docs/planner.png)

## Do I need this?

Only if you're a Fury warrior and want Death Wish timings. The add-on works by itself for loot upgrades, BiS lists
and gear sets, for any class.

**Get the add-on:** CurseForge link coming soon <!-- Replace with the CurseForge page for Raiding Companion -->

## What it does

- Finds the best moment for Death Wish on each boss, so its 30 seconds cover as much of the execute phase as possible.
- Adds an extra, earlier cast when the fight is long enough for its 3 minute cooldown.
- Allows for fights that end before the boss reaches 0%.
- Shows how each kill went: your parse, the raid average, deaths, wipes and kill time.
- Marks logs from before a boss was nerfed, and leaves them out where there's something newer.

![The timings in the add-on, and the same window shrunk to a bar](docs/addon.png)

## What you need

- Windows, and [Python 3.9 or newer](https://www.python.org/downloads/). Nothing else to install.
- A free Warcraft Logs account.
- A guild whose logs are public. The planner can't see private logs.

## Set up

1. On this page, press **Code**, then **Download ZIP**. Extract it somewhere like Documents.
2. Double-click `Start Planner.bat`. Windows may warn you because it came from the internet. It's a short text file,
   so you can open it in Notepad to see what it does.
3. Settings opens by itself. Press **1. Create a client** and sign in to Warcraft Logs. Give it any name. If it asks
   for a redirect URL, `http://localhost` will do. Leave **Public Client** unticked.
4. Copy the client ID and client secret into Settings.
5. Press **2. Press 'Use New Limits' on your profile**, and do that in the Web API part of the page.
6. Open your guild on [Warcraft Logs](https://forever.warcraftlogs.com) and copy the page's address into Settings.
7. Type your character's name, then press **Save and update**. The first time can take a few minutes.
8. Restart WoW. If you don't have the add-on yet, the planner has installed it for you.

The timings show by themselves on your warrior. If they don't, turn on **Death Wish timing** in the add-on's
Settings, under General.

## After a raid

Open the planner. It gets the new logs by itself. Then type `/reload` in game.

## Choosing logs

- It lists the five newest logs for each raid. Ticked logs are used for your timings, and changing a tick sends the
  new timings straight away.
- **Logs with me in** and **All guild logs** switch between the two lists.
- **Latest**, in Settings, uses each boss's newest kill. **Average last 5** averages up to five kills that need the
  same number of casts.
- **Only healthy kills** skips kills with more than 1 death per 10 players, or a Warcraft Logs speed under 50. A boss
  with no healthy kill uses its newest one.
- Blue logs are from before a boss was last nerfed. They're only used for a boss with nothing newer, unless you tick
  **Include outdated logs**. The dates are in `nerfs.json`, which you can edit when the next nerf comes.

## Your sim

**Load sim CSV** takes a [WoWSims](https://wowsims.com/forever) upgrades export and sends it to the add-on, so you
don't have to paste it in game. The steps to get one are in the add-on, under Settings, About.

## The add-on and updates

The planner comes with a copy of the add-on, and installs it if it's missing or older. If you have the same or a newer
version, such as from CurseForge, it leaves the add-on alone and only updates the timings in `Data.lua`.

If timings disappear after the add-on updates, open the planner again and it'll send them back.

If it can't find WoW, set the AddOns folder in Settings. It's `World of Warcraft\_forever_\Interface\AddOns`.

## Your data

- Your Warcraft Logs key is saved as plain text in `config.json` in the planner's folder. Don't share that file.
- The planner only talks to Warcraft Logs. What it saves stays in its own folder and the add-on's folder.
