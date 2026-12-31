# Milk's Raiding Companion planner

A small Windows app that tells Fury warriors in WoW Forever when to press **Death Wish** on each boss.

It reads your guild's raid logs from Warcraft Logs, works out the best boss health % to press it at, and sends that to
the **Milk's Raiding Companion** add-on in game. It covers Hyjal Summit, The Barrow Deeps and Onyxia's Lair.

![The timings in the add-on, and the same window shrunk to a bar](docs/addon.png)

> **Not a Fury warrior?** You only need the add-on, which shows loot upgrades, BiS lists and gear sets for any class.
> **[Get it from CurseForge](https://www.curseforge.com/wow/addons/milks-raid-companion/)**.

Setting up has two parts, and you only do them once:

1. [Get your Warcraft Logs key](#part-1-get-your-warcraft-logs-key)
2. [Set up the app](#part-2-set-up-the-app)

After that, [every setting is explained here](#what-every-setting-does).

---

## Part 1: Get your Warcraft Logs key

The key lets the app read your guild's logs. It's free. You'll collect **four things** in this part, so open Notepad
and paste each one in as you go.

**Make the key**

Warcraft Logs calls this a "client".

1. Go to **[forever.warcraftlogs.com/api/clients](https://forever.warcraftlogs.com/api/clients/)** and sign in, or
   make a free account.
2. Press **Create Client**.
3. Fill in the form:

   | On the form | What to put |
   | --- | --- |
   | Name | Anything you like, such as `Death Wish` |
   | Redirect URL | `http://localhost` |
   | Public Client | Leave it **unticked** |

4. Create it. A message pops up with your **client ID** and your **client secret**. **Don't close it yet.**

> [!IMPORTANT]
> **This is the only time you'll see the secret.** Copy both into Notepad before you close the message.

5. Copy the **client ID** into Notepad. It has dashes in it, like `1a2b3c4d-0000-0000-0000-1a2b3c4d5e6f`. ✅ *Thing 1*
6. Copy the **client secret** into Notepad. It's one long run of letters and numbers with no dashes. ✅ *Thing 2*
7. Now you can close the message.

**Closed it too soon?** You can't get the secret back. Delete that client and make a new one. The code with dashes that
you still see in your list of clients is the ID, not the secret.

**Switch the key on**

8. Go to **[your Warcraft Logs profile](https://forever.warcraftlogs.com/profile)**.
9. Find the **Web API** part and press **Use New Limits**.

**Find your guild**

10. Open your guild's page on [Warcraft Logs](https://forever.warcraftlogs.com).
11. Copy the address from the top of your browser into Notepad. ✅ *Thing 3*
    It looks like `https://forever.warcraftlogs.com/guild/eu/normal/your-guild`.
12. Write down your **character's name**, exactly as Warcraft Logs shows it. If it has two words, use a space:
    `Bob Smashface`, not `Bob-Smashface`. Leave out the realm. ✅ *Thing 4*

> Keep the client secret to yourself, like a password.
> Your guild's logs need to be public, because the app can't see private ones.

---

## Part 2: Set up the app

**Install Python**

The app needs Python, which is free.

1. Go to **[python.org/downloads](https://www.python.org/downloads/)** and press the big download button.
2. Run the file and keep the normal options. If you see **Add python.exe to PATH**, tick it.

**Download the app**

3. **[Download the app](https://github.com/tomdurell/Milks-Raiding-Companion/archive/refs/heads/main.zip)**.
4. Right-click the zip and choose **Extract All**. Put it somewhere easy to find, such as Documents.

**Fill in your settings**

5. Open the folder and double-click **Start Planner.bat**. If Windows shows a warning, that's because the file came
   from the internet. Press **More info**, then **Run anyway**.
6. The Settings window opens by itself, on the **Setup** tab. Copy your four things in from Notepad:

   | From Notepad | Goes in this box |
   | --- | --- |
   | 1. Client ID | **Client ID** |
   | 2. Client secret | **Client secret** |
   | 3. Your guild's address | **Guild page address** |
   | 4. Your character's name | **Your character** |

7. Leave everything else as it is and press **Save and update**. The first time can take a few minutes, so let it finish.
   The bottom of the window says what it's doing.

**See it in game**

8. Restart WoW and log in on your warrior. If you don't have the add-on yet, the app has installed it for you.
9. Type `/rcomp` if you can't see the window.

That's it. You can delete the Notepad file now.

---

## After each raid

1. Wait for your guild's log to be on Warcraft Logs.
2. Open **Start Planner.bat**. It gets the new log by itself.
3. Type `/reload` in game.

---

## If something's wrong

| Problem | Fix |
| --- | --- |
| It says to press **Use New Limits** | Do steps 8 and 9 in Part 1. |
| It says the client ID or secret was refused | Copy both again. The ID has dashes and the secret doesn't, so check they're not swapped. |
| You've lost the secret | It can't be shown again. Delete the client on Warcraft Logs, make a new one and put both new codes in Settings. |
| It says no logs were found | Check the guild address. The logs must be public and from the last 60 days. |
| The list is empty | Check **Your character**. It must match Warcraft Logs exactly, with a space and no hyphen. Then press **Save and update**. |
| You changed a setting and nothing happened | It was probably still downloading. Wait for it to finish, then press **Get latest logs**. |
| It can't find WoW's AddOns folder | In Settings, press **Browse** and choose your AddOns folder: `World of Warcraft\_forever_\Interface\AddOns`. |
| The window is there, but there are no timings | In the add-on, open **Settings**, then **General**, and turn on **Death Wish timing**. |
| The timings went away after the add-on updated | Open the app again, then type `/reload` in game. |
| It says Python isn't installed | Do steps 1 and 2 in Part 2, then try again. |

---

## What every setting does

Press **Settings** in the app. It has two tabs, **Setup** and **Boss timings**. Nothing changes until you press
**Save and update**. If you save while it's still downloading, wait for it to finish and then press **Get latest logs**.

![The app's list of logs and its timing options](docs/planner.png)

### Setup

| Setting | What it's for |
| --- | --- |
| **Client ID** and **Client secret** | Your key from Part 1. |
| **Guild page address** | Which guild's logs to read. |
| **Your character** | Finds the logs you were in, and your parses. |
| **WoW Forever AddOns folder** | Where the timings are sent. The app finds it by itself. If it's empty or wrong, press **Browse** and choose the folder called `AddOns`, not one inside it. |

### Boss timings

This tab decides which kills your Death Wish timings come from.

**All raids, or just one**

- **All raids** sets them for every raid. Most people only need this tab.
- To make one raid different, open its tab and tick **Give (raid) its own options**. Untick it to go back to following
  **All raids**.

**How to time each boss (pick one)**

| Choice | What it does | Good for |
| --- | --- | --- |
| **Latest kill** | Uses your newest kill of each boss. | Most people. Start with this. |
| **Average of the last** ... **raids** | Averages your newest few kills of each boss. Type how many, such as `5`. | Smoothing out one odd raid. |
| **Average of every raid since** ... | Averages every kill from that date until now. Click the date to pick it from a calendar. | Starting from a nerf, or from when your raid got better gear. |
| **Perfect log** | Uses one log that you've marked as the one to copy. | When one raid went just right. |
| **Pick from the last** ... **raids** | Lists that many raids with a tick box on each, and averages the ones you leave ticked. | Choosing the raids yourself. This is the only choice with tick boxes. |

**To mark a perfect log:**

1. In the list, right-click the log and choose **Mark as perfect log**. It gets a gold star. You can mark one for each raid.
2. In Settings, under **Boss timings**, choose **Perfect log** and press **Save and update**. Marking a log does nothing until you do this.

**Extra switches**

| Switch | Ticked | Unticked |
| --- | --- | --- |
| **Only healthy kills** | Skips messy kills: more than 1 death per 10 players, or slower than half of all guilds on Warcraft Logs. Your perfect log always counts. | Every kill can count. |
| **Only logs with me in** | Lists and uses only logs your character was in. | Lists and uses the whole guild's logs. |

If your choices leave a boss with no kills, the app uses its newest kill, and the add-on tells you.

---

## Using the list of logs

- Each raid has a banner. Click it to open or close it. Click a log to see its bosses.
- **Logs listed under a raid are the ones its timings use.** You don't need to pick anything. If you chose
  **Pick from the last** ... **raids**, tick or untick them there. The new timings are sent straight away.
- **The filter symbol** next to a raid's name shows its options when you point at it: which kills it uses, and
  whether that's set for all raids or just that one. Click it to change them.
- A boss in **grey** isn't timed from that log, because your options took that boss from another log or left the kill out.
- **Logs not included** is at the bottom, with every other log the app found. You can still mark one as your perfect log there.
- Logs from **before a nerf** are only used for a boss with nothing newer, unless you tick them yourself.
- **How it went** at the top only changes what you see, not your timings.
- Parses use the Warcraft Logs colours.

After any change, type `/reload` in game to see it.

---

## Good to know

**Your sim**

- **Load sim CSV** sends a [WoWSims](https://wowsims.com/forever) upgrades export to the add-on, so you don't have to
  paste it in game. The steps to get one are in the add-on, under **Settings**, then **About**.

**Your data**

- Your key is saved in `config.json` in the app's folder. Don't share that file.
- The app only talks to Warcraft Logs.
- If you already have the same or a newer version of the add-on, the app leaves it alone and only updates your timings.
