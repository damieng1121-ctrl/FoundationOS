# Stoa

**The computer that builds what you need.**

A *stoa* was the covered colonnade at the heart of an ancient Greek city: a public place built to serve the
people inside it, where they met, traded and learned (the Stoic philosophers took their name from one in
Athens). Stoa the operating system has the same aim: a calm, trustworthy computer that works for the person
using it, and builds what they need when they ask.

Stoa has three tracks:

| Track | What it is | Status |
|---|---|---|
| **[Stoa](linux/)** (`linux/`) | The everyday OS: Stoa desktop, store, package manager and installer on the Linux kernel (Ubuntu 24.04 LTS base). Runs Chrome, Microsoft 365, Google Drive, Flatpak apps and Windows `.exe`/`.msi` programs. | v0.2, installable ISO |
| **[Stoa kernel](kernel/)** (`kernel/`) | Stoa's own Linux 7.0 build: desktop-tuned (full preemption, 1000 Hz, NTSYNC for Windows games, MGLRU, BBR), Stoa identity and boot screen, rebuilt weekly from Ubuntu's security-maintained HWE source. | Default kernel of Stoa |
| **[Research kernel](research/)** (`research/`) | A from-scratch x86_64 kernel and GUI written in Rust - our own kernel, drivers, filesystem, network stack, window manager and apps. | v0.2, boots in QEMU (BIOS + UEFI) |

## Stoa (installable)

- **Bootable ISO** with a live session and a graphical installer (Calamares): BIOS + UEFI, ext4/btrfs/xfs, full-disk or manual partitioning.
- **Stoa desktop**: labwc compositor, the Stoa bar and Stoa menu, Stoa Store, Settings, welcome app.
- **`fpkg`**, one package manager for everything:
  - `stoa install google-chrome` / `microsoft-365` / `google-drive` / `zoom` / ... (130+ app catalog: vendor apt repos, Flathub, web apps, game set-ups)
  - `stoa install setup.exe` / `installer.msi` - Windows programs, each in its own Windows folder: games run with Proton, others with Wine
  - `stoa pack setup.exe --name "My App" --args /S` - wrap any Windows installer as a `.fpkg` Stoa package
  - `stoa install app.fpkg | file.deb | App.AppImage | flatpak:<id>`
  - `stoa update` - OS, apps, Flatpaks and Stoa packages; security updates also install automatically
- **Networking**: NetworkManager (Ethernet, Wi-Fi, VPN), Bluetooth, PipeWire audio.
- **VM friendly**: guest tools for QEMU/KVM, VirtualBox and VMware.

See **[linux/README.md](linux/README.md)** for downloading the ISO, testing it in a VM and building it yourself.

### Can't sign in, or the desktop won't start?

Stoa can be repaired without reinstalling it. Files, apps and settings stay as they are.

**With recovery mode** (nothing else needed): in the start-up menu choose **Advanced options**, then an entry ending in **(recovery mode)**, and press Enter at "Press Enter for maintenance". (No start-up menu? Tap Esc once as the PC starts. If that leaves you at a `grub>` prompt, type `normal`, press Enter and tap Esc once.) Then type these, one at a time:

```bash
systemctl start NetworkManager
```

```bash
/usr/lib/stoa/fpkg-helper os-update
```

- If it can't reach the update service, join your Wi-Fi first: `nmcli --ask device wifi connect 'NETWORK NAME'`
- Wi-Fi won't join? Plug in an Android phone by USB and switch on USB tethering. It connects by itself.
- No internet at all, and signing in only brings you back to the login screen (versions before 0.2.0+77)? This makes the desktop wait until the login screen has closed, so you can sign in and update from there: `sed -i '2i sleep 8' /usr/bin/stoa-session`
- `ls /home` lists the usernames, `passwd USERNAME` sets a new password and `reboot` restarts the PC.

**With a Stoa USB stick** (any version): start the PC from the stick, connect to the internet, open the Terminal and run these two commands. They find the Stoa on the PC's drives, show its usernames, install the newest update and offer to set a new password.

```bash
curl -O https://raw.githubusercontent.com/damieng1121-ctrl/foundationos/HEAD/rescue.sh
```

```bash
sudo bash rescue.sh
```

## Research kernel

![Stoa research kernel desktop](docs/desktop-paint.png)

### What's in v0.2 "Agora"

**Kernel** (`research/kernel/`, `no_std` Rust, no Linux code)
- Boots via BIOS or UEFI (the [`bootloader`](https://crates.io/crates/bootloader) crate) into a linear framebuffer
- GDT + TSS (per-task kernel stacks), IDT with exception handlers, 8259 PIC + PIT at 100 Hz, CMOS clock
- 4-level paging, physical frame allocator with reuse, 48 MiB kernel heap, MMIO mapping for devices
- **Preemptive multitasking**: round-robin scheduler switching kernel threads and processes on every timer
  tick, sleeping tasks, idle accounting (`tasks`)
- **User mode**: ring-3 processes, each in its own address space, loaded from **ELF** executables; system
  calls over `int 0x80` (write, exit, yield, time, getpid, sleep); a crashing program is ended and the
  system carries on
- **Drivers**: PCI bus enumeration, ATA/IDE disks (PIO), Intel e1000 Ethernet (DMA rings), PS/2 keyboard and
  mouse, COM1 serial log
- **StoaFS**: Stoa's own on-disk filesystem (superblock, 128-entry directory, contiguous extents). Files
  survive reboots; it only ever formats a completely blank disk
- **Networking**: Ethernet, ARP, IPv4, ICMP (ping out, answers pings), UDP and a **DHCP client**, in a
  `netd` kernel thread

**User programs** (`research/user/`): `libstoa` (system calls, `println!`) and `/bin` programs - `hello`,
`primes` (CPU-heavy, runs alongside the desktop), `crash` (proves isolation).

| Programs in ring 3 | Network + multitasking |
|---|---|
| ![](docs/research-v0.2-user-programs.png) | ![](docs/research-v0.2-network-tasks.png) |

**Desktop shell**
- Compositing window manager: drag, focus, minimise, close, drop shadows
- Taskbar with window list and live clock, start menu with restart/shut down
- Desktop icons, anti-aliased text (Noto Sans Mono)

**Apps:** Terminal (30+ commands: `ls`, `cat`, `write`, `edit`, `run`, `tasks`, `kill`, `lspci`, `lsblk`, `df`,
`ifconfig`, `ping`, `arp`, `neofetch`, `dmesg`, ...), Files, Editor, Paint, Clock, System Monitor, About.

| Start menu | Multitasking |
|---|---|
| ![](docs/start-menu.png) | ![](docs/many-windows.png) |

### Build and run

Requirements: [rustup](https://rustup.rs) (the pinned nightly toolchain installs automatically) and QEMU.

```bash
cd research
./run.sh          # build + boot in QEMU (BIOS), with a data disk for StoaFS and networking
./run.sh --uefi   # boot via OVMF instead
./build.sh        # only build target/stoa-{bios,uefi}.img
```

The disk images can also be written to a USB stick and booted on real hardware that supports PS/2 emulation (most PCs do for USB keyboards/mice via legacy mode).

### Layout

```
research/kernel/src/
  main.rs         entry point + main event loop
  gdt.rs          GDT/TSS
  interrupts.rs   IDT, PIC, PIT, IRQ handlers
  memory.rs       paging, frame allocator, MMIO, per-process address spaces
  allocator.rs    kernel heap
  sched.rs        scheduler, context switching, ELF loader, system calls
  pci.rs          PCI enumeration
  ata.rs          ATA/IDE disk driver
  e1000.rs        Intel e1000 network driver
  net.rs          ARP, IPv4, ICMP, UDP, DHCP (netd thread)
  programs.rs     /bin: user programs embedded in the kernel
  mouse.rs        PS/2 mouse
  rtc.rs          CMOS clock
  gfx.rs          canvas, primitives, text, framebuffer output
  wm.rs           window manager, taskbar, start menu
  apps.rs         built-in applications
  fs.rs           StoaFS (on disk)
  sys.rs          system state, power, CPU info
research/user/    libstoa + user programs (ring 3)
research/builder/ turns the kernel ELF into bootable disk images
```

### Roadmap

- [ ] Preemptive scheduler and processes
- [ ] User mode + system calls, ELF loader
- [ ] AHCI/NVMe storage + persistent on-disk filesystem, installer
- [ ] Networking (virtio-net / e1000 + TCP/IP)
- [ ] Package format, app store and updates
