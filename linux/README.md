# Stoa (Linux edition)

The installable, everyday Stoa: the Stoa desktop and tools on top of the Linux kernel
(Ubuntu 24.04 LTS base, so you get its hardware support, drivers and security updates).

| Live session | Installer | Installed: login |
|---|---|---|
| ![](docs/live-desktop.png) | ![](docs/installer-summary.png) | ![](docs/login.png) |
| **First run** | **Stoa Store** | **Windows app installed with fpkg** |
| ![](docs/welcome-installed.png) | ![](docs/store.png) | ![](docs/windows-app.png) |

## Get the ISO

GitHub builds the ISO automatically:

1. Open **Actions → Build Stoa ISO** in this repository (or run it with **Run workflow**).
2. Open the latest successful run and download the **stoa-os-iso** artifact (a zip containing
   `stoa-<version>-amd64.iso` and its `.sha256`).
3. Pushing a tag like `v0.2.0` also publishes the ISO on the Releases page.

## Test it in a virtual machine

Give the VM **4 GB RAM (2 GB minimum), 2+ CPUs and a 25 GB+ disk**, attach the ISO as a CD/DVD, and boot it.
Choose **Try or Install Stoa**, then click **Install Stoa** on the bar or welcome screen.

| Hypervisor | Notes |
|---|---|
| **VirtualBox** | Type *Linux / Ubuntu (64-bit)*, 128 MB video memory. Graphics controller **VBoxVGA** is the most reliable; VMSVGA also works. Leave *View → Auto-resize Guest Display* on and Stoa follows the window size. |
| **VMware Workstation/Player/Fusion** | Guest OS *Ubuntu 64-bit*. |
| **Hyper-V** | Generation 2 VM: **turn off Secure Boot** (Settings → Security) - the v0.2 bootloader is not signed yet. Generation 1 also works. |
| **QEMU/KVM, virt-manager, GNOME Boxes, UTM (Intel Macs)** | `qemu-system-x86_64 -enable-kvm -m 4G -smp 2 -cdrom stoa-*.iso -drive file=disk.qcow2,if=virtio` |
| **Real PC** | Write the ISO to a USB stick with balenaEtcher or Rufus (DD mode). Disable Secure Boot. |

After installation remove the ISO and reboot; you'll get the Stoa login screen, then the welcome
app offers one-click installs of Google Chrome, Microsoft 365 and Google Drive.

## Stoa Shell

Stoa's desktop is its own: **Stoa Shell** (`overlay/usr/bin/stoa-shell`,
`overlay/usr/lib/stoa/shell/`) on the labwc compositor. It's designed to feel familiar to anyone coming from
another computer, with names and a look of its own:

- **Desktop** with Computer, Documents, Bin, Stoa Store and your Desktop folder; right-click for
  New folder / New text document / Display settings / Personalise.
- **Taskbar**: Start and Search on the left, pinned and running apps in the centre (click to switch or minimise,
  middle-click for a new window, right-click to pin or close), Quick Settings and the clock on the right. It steps
  behind games and videos that fill the screen; opening the Stoa menu (Super+Space) brings it back.
- **Stoa menu** (the emblem button): search, pinned apps, All apps A–Z, Recommended (recent files), account and power.
- **Quick Settings**: Wi-Fi with network picker, Bluetooth, Airplane mode, volume, brightness, battery.
- **Plain names**: Files, Text Editor, Image Viewer, Document Viewer, System Monitor, Terminal.
- **Terminal** (`stoa-terminal`): copying and pasting work as they do on Windows. Right-click for Copy, Paste, Open link,
  tabs, Find and text size; Ctrl+V pastes, and Ctrl+C copies when text is selected (otherwise it stops what's running).
  It asks before it closes on something that's still running. The text is drawn by VTE; where that isn't installed yet,
  `foot` opens instead.
- `stoa-toplevels` (Rust, `shell/toplevels/`) feeds the bar the list of open windows, and says when one fills the
  screen. labwc 0.7 (the standard engine) doesn't report windows that open in full screen, and some games never ask for
  it, so the helper also looks at the window's size (X11) and at the edge of the screen (Wayland).

*Super* is the key with the logo, between Ctrl and Alt.

| Shortcut | Action |
|---|---|
| Super+Space or Ctrl+Esc, and with the new graphics engine also Super alone | Stoa menu |
| Super+S | Search |
| Super+E | Files |
| Super+R | Go To |
| Super+I | Settings |
| Super+A | Quick Settings |
| Super+L | Lock |
| Ctrl+Shift+Esc | System Monitor |
| Super+Shift+S / Print | Screenshot (area / full) |
| Super+←/→/↑/↓ | Snap left/right, maximise, minimise |
| Super+Shift+Enter | Full screen on/off, for any window |
| Ctrl+Alt+T or Super+Enter | Terminal |
| Alt+Tab, Alt+F4 | Switch / close windows |
| Volume, microphone and brightness keys | Change it, and show it for a moment |
| Play, stop, next and previous keys | For the app that's playing, or that played last (Spotify, a video in the browser …) |

## Stoa AI

Stoa AI (the ✦ button on the bar, **Super+C**, or the Stoa menu) is an assistant built into the OS. It works with
the AI you already use: **Claude** (Anthropic), **ChatGPT** (OpenAI), **Gemini** (Google AI Studio), a local model
through **Ollama** (nothing leaves the computer), or any other OpenAI-compatible service. Ask for what you need and it does it:

- **Builds apps on the spot.** "Make me a budget tracker", "build a Pomodoro timer", "I need a flashcard app
  for French verbs" - you watch it being written, it opens as soon as it's ready, and it's added to the Stoa menu.
  Ask for changes ("make the buttons bigger") and it updates the app. Apps are single HTML files run in a
  sandboxed web view (`stoa-ai-app`): they keep their own data and can't read your files.
- **Installs software** from the Stoa Store, Flathub, apt or a downloaded .exe/.msi - always after you
  approve, with your password where needed.
- **Opens apps, changes settings** (volume, Wi-Fi, Bluetooth, airplane mode, brightness) and answers
  questions about your system.
- **Works with your files.** "Find the invoice from March", "summarise this PDF", "what's in my budget
  spreadsheet?", "rewrite my CV for this job and save it": it finds, reads (text, PDF, Word, Excel, PowerPoint,
  OpenDocument) and writes files in your home folder. It asks before replacing a file and never touches keys,
  passwords or browser profiles.
- **Fixes problems.** "My computer is slow", "the Wi-Fi keeps dropping", "this app froze": it checks recent
  errors, failed services, disk, memory, the busiest programs and the internet connection, explains the cause
  and fixes what it can (closing a frozen app asks you first).

**Everywhere in Stoa:**
- **Search** - type a question or request ("how do I...", "make me a...") in the Stoa search and press Enter,
  or pick **Ask Stoa AI** under the results.
- **Files** - right-click any file → **Ask Stoa AI about this** (also **Scan for viruses**).
- **When something fails** - installs from the Store, the welcome screen or a Windows installer show **Ask
  Stoa AI to fix this**, which hands it the error.
- From scripts or other apps: `stoa-assistant --ask "..."`, `--file PATH`, `--help-with "error text"`.

Setup: when you first open it, pick a provider, paste its API key (the **Get a key** button opens the right
page) and optionally pick a model (**Load models** lists what your key can use). Change it later from the
⋯ menu → **Change AI provider**. Settings are stored in `~/.config/stoa/assistant.json` (readable only by
you); `ANTHROPIC_API_KEY` also works for Claude. What you type is sent to the provider you chose - the
setup screen says which - except with Ollama, which runs on your own machine.

| Provider | Default model | Key from |
|---|---|---|
| **Stoa AI Local** | best size for the PC (below) | nothing - runs on this PC, offline |
| Claude | `claude-opus-5-5` | console.anthropic.com |
| ChatGPT | `gpt-5` | platform.openai.com |
| Gemini | `gemini-2.5-flash` | aistudio.google.com |
| Ollama | `llama3.1` | no key - install Ollama, run `ollama pull llama3.1` |
| OpenRouter | a free model, picked after sign-in | sign in - no key |
| Hugging Face | picked after sign-in | sign in - no key (see below) |
| Custom | you choose | any OpenAI-compatible endpoint (base URL + key) |

### Stoa AI Local - AI on this PC

The default choice in the setup screen (and an option on the welcome screen and in the Store): Stoa AI
running entirely on the computer. **No account, no key, no internet needed, nothing you type leaves the PC.**

- **Engine:** llama.cpp's server, built by Stoa (`linux/build-llama.sh`, pinned release) with CPU code for
  every x86-64 generation from 2011's Sandy Bridge to Zen 4 (picked at run time) and a **Vulkan** backend
  that uses AMD, Intel or NVIDIA graphics when present - falling back to the CPU automatically if a graphics
  driver misbehaves. It listens on `127.0.0.1` only, starts when Stoa AI needs it and stops after 20 idle
  minutes so older PCs get their memory back (`stoa-ai-local.service`, a user service).
- **Models** (`/usr/share/stoa/ai-models.json`) - open models under Apache 2.0, so Stoa may ship and rebrand
  them. Stoa recommends a size from the PC's memory and graphics card:

  | Size | Model | Download | Suits |
  |---|---|---|---|
  | Small | Qwen3 1.7B | ~1.3 GB | 4 GB PCs: questions, settings, files |
  | Balanced | Qwen3 4B Instruct | ~2.5 GB | 8 GB PCs: everyday help, troubleshooting, small apps |
  | Large | Qwen3 8B | ~5 GB | 16 GB or a graphics card: best local quality |

  Downloads come from Hugging Face, resume if interrupted and are checked against Hugging Face's SHA-256.
- **Honest limits:** local models are smaller than Claude, GPT or Gemini - great for help, settings, files
  and troubleshooting, weaker at building big apps, and slower on old PCs without a graphics card. You can
  switch to a cloud provider any time from ⋯ → **Change AI provider**.
- Command line: `stoa-ai-local status | recommend | install [small|balanced|large] | use | remove | stop`.

**No API key? Sign in instead.** Two services officially let an app use your account through a normal
browser sign-in (OAuth with PKCE - Stoa never sees your password, and the key it receives stays on this
computer):

- **OpenRouter** - one account for hundreds of models, including free open models (Llama, Qwen, DeepSeek,
  gpt-oss, Mistral...). Sign in with Google, GitHub or email on OpenRouter's site; Stoa then picks a free
  model that supports the tools Stoa AI uses. Revoke access any time at openrouter.ai → Keys.
- **Hugging Face** - open models through Hugging Face's Inference Providers, billed to your Hugging Face
  account's monthly allowance. Needs a one-time setup by whoever builds Stoa: create an OAuth app at
  huggingface.co → Settings → Connected Apps (scopes `openid profile inference-api`, redirect URIs
  `http://127.0.0.1:3000/callback`, `http://127.0.0.1:3001/callback`, `http://127.0.0.1:8765/callback`)
  and put its public client id in `/etc/stoa/signin.json` as `{"huggingface": {"client_id": "..."}}`.

ChatGPT, Claude.ai and Gemini subscriptions can't be used this way - those companies only allow other apps
through API keys, so they're listed above with a key. Endpoints live in
`overlay/usr/lib/stoa/assistant/signin.py` and can be overridden with `STOA_SIGNIN_<SERVICE>_<FIELD>`.

Building apps needs a capable model; small local models can chat and run simple tools but may write
weaker apps.

Code: `overlay/usr/lib/stoa/assistant/agent.py` (agent loop and tools),
`overlay/usr/bin/stoa-assistant` (panel), `overlay/usr/bin/stoa-ai-app` (app runner).

## Games

Stoa runs Windows games the same way the Steam Deck does: through **Proton** (Valve's Windows
compatibility layer, built on Wine and DXVK/VKD3D, which turn DirectX into Vulkan).

| Get | For |
|---|---|
| **Steam** | Your Steam library. Most Windows games run through Proton (Steam → Settings → Compatibility → enable for all titles). |
| **Heroic Games Launcher** | Epic Games, GOG and Amazon Prime Gaming. |
| **Lutris** | Battle.net (World of Warcraft, Diablo, Overwatch), EA app, Ubisoft Connect, emulators. |
| **ProtonUp-Qt** | Newer Proton builds (GE-Proton) that fix specific games. |
| **Prism Launcher / RetroArch** | Minecraft Java Edition / classic consoles. |
| **Graphics drivers** | Installs NVIDIA's driver when you have an NVIDIA card (AMD and Intel work out of the box). Restart afterwards. |

All are in the Stoa Store (Games), `stoa install <id>`, or ask Stoa AI ("install Steam"). Vulkan, 32-bit
graphics libraries, GameMode and a higher `vm.max_map_count` (needed by some games) are already set up.

**Games from anywhere else** (a download, a disc, a fan-made launcher): double-click the installer, or the game's
`.exe` if it needs no installing. Stoa recognises most games and runs them with GE-Proton, which it downloads the
first time (about 600 MB); see [Windows programs](#windows-programs).

**What works, honestly:**
- Most single-player and many online Windows games, including MMOs like *Final Fantasy XIV*, *Guild Wars 2*,
  *Elder Scrolls Online*, and *World of Warcraft* via Battle.net in Lutris.
  Check a specific game on [ProtonDB](https://www.protondb.com).
- **Won't run:** games whose anti-cheat blocks Linux, e.g. *Valorant*, *League of Legends* (Vanguard),
  *Fortnite*, *Destiny 2*, *Lost Ark*, *Rainbow Six Siege*, *Call of Duty* multiplayer, *Battlefield 2042*. This is the
  publisher's choice, not something Stoa can fix. Live status: [areweanticheatyet.com](https://areweanticheatyet.com).
- **Older hardware:** Proton needs a Vulkan-capable GPU - roughly Intel HD 500 series (Skylake, 2015) or
  newer, AMD GCN (HD 7000, 2012) or newer, NVIDIA GTX 600 or newer. Older GPUs run native Linux games and
  older DirectX 9 titles through Wine's OpenGL path, with lower performance.
- **NVIDIA with the Stoa kernel:** the driver is compiled for the Stoa kernel during install (DKMS), which
  needs the Stoa kernel's headers - included on ISOs built from now on. On older installs, or if it fails,
  choose the Ubuntu kernel under *Advanced options* at boot.
- Secure Boot must be off for NVIDIA's driver and the Stoa kernel.

### Game set-ups

- **Jedi Academy (OpenJK)** - install *Star Wars Jedi Knight: Jedi Academy* in Steam, then this from the
  Store. It downloads [OpenJK](https://github.com/JACoders/OpenJK) (modern engine, widescreen, bug fixes),
  links your Steam game files and adds *Jedi Academy*, *Jedi Academy Multiplayer* and *Jedi Academy Mods* to
  the menu. Mods: drop `.pk3` files into the mods folder (`~/.local/share/openjk/base`). Big multiplayer mods
  like Movie Battles II have their own installers. Also finds a GOG/disc copy if you point it at the folder.
- **Mod Organizer 2 (Fallout, Skyrim mods)** - pick a game (Fallout 3, New Vegas, 4, London, Skyrim,
  Oblivion, Morrowind, Starfield, Cyberpunk 2077, Baldur's Gate 3...) and it runs
  [MO2-LINT](https://github.com/Furglitch/modorganizer2-linux-installer), which installs Mod Organizer 2,
  the script extender (F4SE, NVSE, SKSE...) and Nexus Mods "Mod Manager Download" support. Start the game
  once from Steam first; afterwards set the game's Steam compatibility tool to the "MO2" one.
- Code: `overlay/usr/bin/stoa-game-setup`.

## Razer and other gaming hardware

- **Razer Synapse can't run on Stoa** (or any Linux): it relies on Razer's Windows drivers and services.
  Trying to install it shows an explanation instead of a confusing failure.
- **Store → Razer devices** (`stoa install razer`) installs **OpenRazer** (the open-source Razer driver,
  built for the running kernel with DKMS - verified against the Stoa 7.0 kernel: keyboards, mice, Kraken
  headsets, accessories) and **Polychromatic** (from its developers' PPA): lighting effects, per-key colours,
  brightness, DPI, polling rate and battery. **OpenRGB** (also in the Store) covers mixed brands (Corsair,
  Logitech, SteelSeries, motherboards, RAM).
- **A new installation starts without that driver**, so Stoa offers it when one of the Razer devices that
  OpenRazer knows is plugged in: in the welcome window, in Razer profiles, in Task Manager > Health, and in
  one notification. The code is in `/usr/lib/stoa/razer.py`. Without the driver these devices type and click
  as usual, but their lights stay as they are.
- **Razer profiles** (`stoa-razer-import`) opens a Synapse 2 export (`.RazerSynapse`), shows each profile and
  puts it on the keyboard, at every start-up if you like: basic effects as well as animated Chroma Studio
  layers. It looks for exports in the usual folders of this PC and of the other drives that are open, and for
  the profiles that a previous Stoa kept there.
- **Only the Stoa kernel gets the driver** (`/etc/dkms/openrazer-driver.conf`). Ubuntu's version of it doesn't
  build for all of Ubuntu's own kernels, and one failed build would make the whole installation fail.
- **No more freezing:** Razer devices (USB vendor 1532) are kept out of USB power saving
  (`/usr/lib/udev/rules.d/70-stoa-razer.rules`), the usual cause of a Razer keyboard or mouse freezing on
  Linux, and lighting apps can reach them without administrator rights. If an 8000 Hz "HyperPolling" mouse
  still stutters, set it to 1000 Hz in Polychromatic. Stoa AI's troubleshooting checks the kernel log for
  USB disconnects and resets.

## Wallpaper

**Settings → Wallpaper** (or right-click the desktop → Personalise) shows Stoa's six wallpapers and your
recent pictures - click one to apply it - plus **Browse…** for anything else. In Files, right-click a
picture → **Set as desktop wallpaper**, or ask Stoa AI ("make my wallpaper the ocean one"). Phone photos
work too (JPEG, PNG, WebP, HEIC/HEIF from iPhones, AVIF): Stoa turns them the right way up, scales them to at
most 4K and keeps its own copy, so the wallpaper stays even if the original is moved or was on a USB stick.
(Xfce's own "Set as wallpaper" option, which can't work on Stoa's desktop, is switched off.)

## Accounts

**Settings → Accounts** (or the account button in the Stoa menu): add people with a standard or
administrator account, change passwords, make someone an administrator, remove an account (keeping or
deleting their files) and turn on automatic sign-in. Everyone gets their own files, settings and apps. The
power menu has **Switch user**, which leaves your apps running while someone else signs in. Stoa always keeps at
least one administrator, and you can't remove or demote yourself.

## Backup

**Backup** (`stoa-backup`, also in Settings) keeps a copy of your files, or of the whole PC, on a NAS or another drive, by
itself:

- **To a NAS** such as a Synology: Stoa finds it on the network, or you type its name or address. You sign in with
  the user name and password of the NAS and choose a shared folder. Its file sharing (SMB) has to be on.
- **To another drive**: a USB drive, or another drive in the PC. It can stay unplugged between backups.
- **What's in it:** everything in your home folder with settings, saved games and Windows programs, without caches
  and the Bin. Steam games are left out unless you want them, because Steam can download them again. Folders from
  other drives can be added.
- **When:** every hour, day or week, but never during a game or on battery. Only what changed is sent.
- **Older versions stay:** every day for a month, then every month for two years. *Get files back* opens them as
  ordinary folders, or puts everything back, also on a new PC: Stoa then offers to install the missing apps.
- **If something's wrong**, Stoa says so: a notification, Task Manager > Health and the window itself. Once a week it
  checks that the backup can still be read, and repairs what was damaged.
- **The whole PC as well**, if you tick that: Stoa with its programs, settings and everyone's files, once a day at most.
  It shares what's in both with the backup of your files, so it takes less room than it seems.

**Putting a whole PC back** (after a dead drive, or to move to a new one): start from the Stoa USB stick, open **Backup** and
choose *Put a whole PC back*. It erases the drive that you choose, puts everything on it and makes it start by itself, in an
old (BIOS) or newer (UEFI) PC. It can encrypt the drive on the way, whether or not the old one was. The stick's Stoa has to
be 0.2.0+110 or later: with an older one, install the newest from **Updates** in the USB session first.

The copies are made by [restic](https://restic.net), always encrypted. The key is in the backup's folder, so whoever can
open that folder can read the backup, unless you lock it with a password of your own. That matters more for a whole PC: it
holds everyone's files and every saved password. `READ ME.txt` in there says how to get the files back without Stoa. The
code is in `/usr/lib/stoa/backup.py` and `/usr/lib/stoa/whole-pc`.

## Drives

**Drives** (`stoa-drives`, also in Settings) shows the drives of this PC, what's on them and how full they are. It opens
them, also at every start, makes a folder for games, formats USB sticks and shows which letter Windows programs see
(their C: is a folder on Stoa's own drive). **Disk Utility** and **Disk Space** open from there.

## VPN

**VPN** (`stoa-vpn`, also in Settings) hides your address from websites, and what you do from the network you're on. You don't
have to pay for one:

- **Proton VPN** has a free plan without a limit on how much you use, but with few countries to choose from. Stoa installs it
  from the Store.
- **A server of your own:** get a small server with Ubuntu or Debian in the cloud (some companies have a free one). Stoa signs
  in to it, sets WireGuard up with automatic security updates, adds this PC and shows a QR code for your phone. It hides where
  you are, but the address is yours alone, so websites can still tell that it's the same person each time. Some streaming
  services block servers like this.
- **From a VPN company:** choose the WireGuard file from your account there, or paste what's in it.

The **VPN** tile in Quick Settings switches it on and off, and the taskbar shows a sign while it's on. Everything goes through
it then, also IPv6 and the look-up of names: if the server can't be reached, nothing goes past it. Your own network (NAS,
printer) stays reachable. `stoa-vpn --status` says which one is on and what websites see.

The server's set-up is `/usr/lib/stoa/vpn-server.sh`. Only the public keys of your devices are kept there. The server restarts by
itself at 04:30 when a security update needs that. The cloud company's firewall has to let UDP port 51820 in.

## Printing and scanning

Printers on your network (Wi-Fi/Ethernet) and most USB printers appear automatically - modern printers
use driverless printing (IPP Everywhere/AirPrint), so there's nothing to install. For older models,
**Settings → Printers** (or Stoa AI: "add my printer") adds them, with about 14,500 models covered by the
included HP (HPLIP), Brother, Samsung, Gutenprint (Canon/Epson inkjets), Ricoh, Kyocera, Lexmark and Xerox
drivers. Scanning: **Settings → Scanner** (Simple Scan), including network scanners on all-in-ones.
A few printers (some Canon and Epson models, Brother label printers) need the manufacturer's Linux driver
`.deb` - double-click it or `stoa install ./driver.deb`.

## Security

No system is unhackable, but Stoa is built in layers, and **Stoa Protect** (Settings → Security, or the
Stoa menu) shows them in one place:

| Layer | What it does |
|---|---|
| **Antivirus** (ClamAV) | Scans programs, installers, archives, scripts and macro documents as they arrive in Downloads/Desktop, and every file before `stoa install`/the Store installs it (.exe, .msi, .deb, AppImage, .fpkg). Threats go to quarantine (restore or delete). Quick and full scans on demand. Signatures update daily. Especially useful because Stoa can run Windows programs, and ClamAV knows Windows malware well. |
| **Firewall** (ufw) | On by default: nothing on the network can connect in; everything you open works, and printer discovery is allowed. |
| **Drive encryption** (LUKS2) | Turn it on at any time in **Drive encryption** (Stoa Protect → *Turn on…*), without reinstalling, or tick **Encrypt system** in the installer. Everything on Stoa's drive except a small `/boot` (kernel and start-up files, no personal data) is encrypted; the PC asks for the password once at start-up. A stolen laptop's files are unreadable. |
| **TPM unlock** | On an encrypted install, Stoa Protect → *Unlock automatically with the TPM*: the TPM chip releases the key only on this PC with its firmware/Secure Boot settings unchanged (PCR 7, via Clevis), so the drive stays locked if moved to another computer. Kernel updates don't affect it. The password always works as the backup. |
| **Always on** | Automatic security updates, AppArmor app confinement, Flatpak sandboxing for Store apps, sandboxed Stoa AI apps. |

Honest limits: TPM-only unlock protects a stolen *drive*, but someone with the whole powered-off PC can boot
it to the login screen (the Stoa password then protects your account); for the highest protection keep
typing the disk password. ClamAV is signature-based - it catches known malware, not every brand-new threat,
so the usual care with unknown downloads and links still matters. Drive encryption covers Stoa's own drive only: other
drives in the PC, and a Windows next to Stoa, stay readable. If its password and its recovery key are both lost, so are the
files.

### Encrypting after installing

**Drive encryption** (`stoa-encrypt`) asks for a password, shows a recovery key and prepares the PC. At the next start, Stoa's
start-up screen asks for that password, makes 32 MB of room at the end of the drive and puts the encryption's header at its
beginning, which takes a minute or so. Stoa then starts as usual and encrypts the drive while you use it. Restarting,
switching off or a power cut in between does no harm: it carries on at the next start.

- It needs Stoa on an ordinary ext4 partition with a separate `/boot`, which is what the installer makes. For anything else,
  back up the whole PC and put it back encrypted from the USB stick.
- The same window changes the password and the recovery key later. To turn encryption off, put a backup of the whole PC back
  without a password.
- How it works is explained in `/usr/lib/stoa/encrypt`. The part that runs before Stoa starts is
  `/usr/share/initramfs-tools/scripts/init-premount/stoa-encrypt`.

## Updating Stoa without reinstalling

Every push builds **`stoa-update`** (GitHub → Actions → *Build Stoa ISO* → the run → Artifacts), a small
package (`stoa-desktop_<version>_amd64.deb`, ~4 MB) with the whole desktop, apps, Stoa AI and settings.
Download it on Stoa, then in a terminal:

    sudo apt install ~/Downloads/stoa-desktop_*.deb      # first time (unzip the download first)
    stoa-os-update                                       # every time after: finds the newest one in ~/Downloads, .zip or .deb

Sign out and back in to use the new version. The kernel and Ubuntu base update separately through
`stoa update` / the Updates app. Build it locally with `./linux/build-update.sh`. Removing the package
(`sudo apt remove stoa-desktop`) restores Ubuntu's own copies of the config files Stoa replaces.

## Installing software

Everything goes through **`fpkg`** (the Stoa Store is a graphical front end to it). The catalog has 130+
apps in 13 categories - browsers, Office and Microsoft 365, communication, streaming (Netflix, BBC iPlayer,
Disney+...), media and creative tools, games and game set-ups, education, cloud storage, development,
security (password managers, VPN) and utilities (remote help, USB writers, phone link). Searches match
familiar names too: "photoshop" finds Krita, "teamviewer" finds RustDesk, "airdrop" finds LocalSend. The
Store shows each app's real icon (from Flathub, or the website's own icon for web apps), cached offline.

```bash
stoa search office
stoa install google-chrome microsoft-365 google-drive
stoa install ~/Downloads/SomeSetup.exe      # Windows installer, own Windows folder, added to the menu
stoa install ~/Downloads/Product.msi
stoa install flatpak:org.gimp.GIMP
stoa install ./package.deb  ./App.AppImage
stoa list
stoa remove zoom
stoa update                                  # OS + apps + Flatpaks + Stoa packages
```

Double-clicking an `.exe`, `.msi`, `.fpkg`, `.deb` or AppImage in **Files** opens the Stoa App Installer.

### Windows programs

Every installed Windows program gets a Windows folder of its own and one of two engines:

| Engine | Used for |
|---|---|
| **Proton** (GE-Proton) | Games, and programs that need .NET. Downloaded the first time a program needs it, or taken from Steam if it's there. |
| **Wine** (Ubuntu's) | Everything else. Already installed. |

Stoa suggests one when you open the file, and says why. Right-click a program in the Stoa menu or on the Desktop to
try the other one (its settings and saved games stay) or to uninstall it (its saved games are kept unless you tick the
box). If a program stops working, Stoa says so and offers the other engine. In the Terminal:

```bash
stoa install ~/Downloads/Setup.exe --proton  # or --wine; without either, Stoa chooses
stoa install --in-place ~/Games/Game.exe     # a program that needs no installing: only adds it to the menu
stoa run ~/Games/Game.exe                    # open it without adding it
stoa engine my-game wine                     # change the engine; without one, it shows the current one
stoa remove my-game --delete-data            # uninstall, and delete the saved games too
```

Logs of the last run are in `~/.cache/stoa/windows`. The version of GE-Proton is set in
`overlay/usr/share/stoa/proton.json`: to move to a newer one, change its name, address, SHA-512 and sizes; the *Check
the Proton download* workflow then tests them, and PCs that have Stoa's Proton get the new one with their next app
update. Code: `overlay/usr/lib/stoa/winapps.py`.

### What runs, honestly

| Software | How it runs on Stoa |
|---|---|
| Google Chrome, Microsoft Edge, Firefox, VS Code | Official Linux builds from the vendors' own repositories (auto-updated) |
| Microsoft 365 (Word, Excel, PowerPoint, Outlook, OneNote, Teams) | Full Microsoft 365 web apps in their own windows. Microsoft does not make desktop Office for Linux; desktop Office under Wine is unreliable, so it isn't offered. ONLYOFFICE/LibreOffice are offline alternatives with good Office file compatibility. |
| Google Drive | Drive/Docs/Sheets/Slides apps, plus optional `~/Google Drive` folder sync (`stoa install google-drive-sync`) |
| OneDrive, Dropbox | Folder sync via rclone (`onedrive-sync`, `dropbox-sync`) |
| Zoom, Slack, Spotify, Discord, Steam, OBS... | Flathub |
| Other Windows `.exe` / `.msi` programs | Games and .NET programs with GE-Proton, others with Wine 9 (64- and 32-bit). Many work; programs with kernel drivers, anti-cheat or deep Windows integration won't. For tricky ones install **Bottles** from the Store. |

### Stoa packages (`.fpkg`)

A `.fpkg` is a gzip'd tar with an `fpkg.json` manifest and a `payload/` folder. It lets you package a
Windows installer (or a native Linux app) with everything needed to install it silently, an icon and an
update feed:

```bash
stoa pack npp.8.6.Installer.x64.exe --name "Notepad++" --version 8.6 --args "/S" \
     --exec "C:/Program Files/Notepad++/notepad++.exe" --icon npp.png \
     --update-url https://example.com/notepadpp/latest.json
stoa install notepad-8.6.fpkg
```

`update-url` points to a JSON document `{"version": "8.7", "url": "https://.../notepadpp-8.7.fpkg"}`;
`stoa update` installs newer versions automatically.

Manifest fields: `id`, `name`, `version`, `type` (`windows` | `native` | `webapp`), `description`,
`installer`, `args`, `exec`, `arch` (`win64`/`win32`), `engine` (`wine`/`proton`), `winetricks` (list of verbs, Wine only), `portable`, `icon`,
`update_url`, `url` (web apps).

## Updates

- Security updates install automatically in the background (unattended-upgrades).
- An update goes on when you sign out or close its window. If the PC goes off in the middle of one, Stoa finishes it by
  itself after the next start (`stoa-finish-update.service`); Health says so when that didn't work.
- A timer refreshes update information twice a day; the bar shows **⬆ N** when updates are waiting.
  Click it (or run `stoa update`) to install everything: OS packages, vendor apps (Chrome, Edge...),
  Flatpaks and `.fpkg` packages.

## Build the ISO yourself

On Ubuntu 24.04 (or in the GitHub workflow):

```bash
sudo apt install mmdebstrap squashfs-tools xorriso grub-pc-bin grub-efi-amd64-bin mtools python3-pip cargo
sudo ./build-iso.sh              # -> out/stoa-<version>-amd64.iso
sudo ./build-iso.sh customize    # re-apply overlay/ to the cached root filesystem
sudo ./build-iso.sh iso          # repack only
```

| Path | Purpose |
|---|---|
| `packages.txt` | Package set of the OS |
| `overlay/` | Stoa's own files, copied over the root filesystem |
| `setup-rootfs.sh` | Configuration run inside the root filesystem (branding, services, live user) |
| `iso/grub.cfg` | ISO boot menu |
| `overlay/etc/calamares/` | Installer configuration and branding |
| `overlay/usr/bin/fpkg`, `overlay/usr/lib/stoa/fpkg-helper` | Package manager (user part / privileged part) |
| `overlay/usr/share/stoa/catalog.yaml` | Store catalog |
| `overlay/usr/bin/stoa-*` | Launcher, Store, Settings, Welcome, App Installer, session |
| `tools/make-assets.py` | Regenerates the circular Stoa emblem, icons and wallpaper |

## Tested

Each release is install-tested in QEMU: boot ISO → live desktop → Calamares install (BIOS, erase disk,
ext4) → reboot from disk → graphical login → Stoa Store install (VLC) with polkit authentication →
Windows `.exe` installed via `fpkg` into a Wine bottle and listed in the start menu.

## Known issues (v0.2)

- If the graphics card has no Linux kernel driver (or you boot *safe graphics*), Stoa starts in
  **compatibility graphics** mode: the same desktop running inside a basic Xorg display. It works, but is
  slower and can't change resolution; pick another VM graphics controller for best results.
- Session problems are logged to `~/.cache/stoa-session.log`.

- Not Secure Boot signed yet: disable Secure Boot (Hyper-V Gen 2, most PCs).
- On BIOS installs the `grub-pc` package is not added, so GRUB itself isn't upgraded by package updates
  (kernel updates still regenerate the boot menu).
- In QEMU without KVM, use a named CPU model (e.g. `-cpu Nehalem`), not `-cpu max`: Wine crashes on
  the emulated experimental CPU features.
- Google Chrome/Edge/Flathub installs need internet access to those vendors' servers.

## Roadmap

- Signed bootloader (Secure Boot)
- Btrfs snapshots before every update, with rollback from the boot menu
- Stoa's own apt repository so Stoa components update like everything else
- Graphical Settings for displays, users and printers
- Built-in browser choice on first boot
