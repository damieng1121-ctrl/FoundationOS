//! stoa-toplevels: bridge between the compositor's window list
//! (wlr-foreign-toplevel-management) and Stoa Shell.
//!
//! stdout: one JSON object per line
//!   {"ev":"update","id":3,"app_id":"thunar","title":"Home","active":true,"minimized":false,"maximized":false,"fullscreen":false}
//!   {"ev":"closed","id":3}
//!   {"ev":"screens","filled":[false,true]}   on each screen: whether the window in front fills it (a game, a video)
//! stdin: commands, one per line: "activate <id>", "minimize <id>", "close <id>", "toggle <id>"
//!
//! A window can fill the screen without the compositor saying so: see x11.rs and edge.rs.
mod edge;
mod x11;

use std::collections::HashMap;
use std::io::{Read, Write};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::net::UnixStream;
use std::time::{Duration, Instant};

use wayland_client::protocol::{wl_output, wl_registry, wl_seat};
use wayland_client::{Connection, Dispatch, EventQueue, Proxy, QueueHandle};
use wayland_protocols_wlr::foreign_toplevel::v1::client::{
    zwlr_foreign_toplevel_handle_v1::{self, State as TlState, ZwlrForeignToplevelHandleV1},
    zwlr_foreign_toplevel_manager_v1::{self, ZwlrForeignToplevelManagerV1},
};

/// How long to wait for the rest of the news before drawing conclusions: a window is shown a moment before it's reported
/// as active, for example.
const SETTLE: Duration = Duration::from_millis(120);

#[derive(Default)]
struct Win {
    app_id: String,
    title: String,
    active: bool,
    minimized: bool,
    maximized: bool,
    fullscreen: bool,
    /// The screens that it's on. Empty if that isn't known.
    screens: Vec<u32>,
    /// When it was last activated. The window with the highest number is in front.
    raised: u64,
    /// It fills the screen, although the compositor doesn't say so.
    fills: bool,
    /// That is known because it covers the edge of this screen.
    edge: Option<u32>,
    /// Its number on the X server, if it's an X11 window.
    xid: Option<u32>,
    /// The last thing said about it.
    told: String,
}

impl Win {
    fn on(&self, screen: u32) -> bool {
        !self.minimized && (self.screens.is_empty() || self.screens.contains(&screen))
    }
    fn full(&self) -> bool {
        self.fullscreen || self.fills
    }
}

struct Screen {
    /// Its number in the registry.
    name: u32,
    output: wl_output::WlOutput,
    edge: Option<edge::Edge>,
    /// The window in front fills it.
    filled: bool,
    covered_since: Option<Instant>,
    empty_since: Option<Instant>,
}

struct App {
    seat: Option<wl_seat::WlSeat>,
    manager: Option<ZwlrForeignToplevelManagerV1>,
    wins: HashMap<u32, (ZwlrForeignToplevelHandleV1, Win)>,
    activations: u64,
    /// Windows with news, in the order in which it came.
    news: Vec<u32>,
    /// In the order of the registry, which is the same for all programs.
    screens: Vec<Screen>,
    screens_told: String,
    edges: edge::Tools,
    /// Tells the X11 side to look; readable when it has something to say.
    x11: Option<UnixStream>,
    x11_active: Option<x11::ActiveWindow>,
}

fn esc(s: &str) -> String {
    let mut o = String::with_capacity(s.len() + 2);
    for c in s.chars() {
        match c {
            '"' => o.push_str("\\\""),
            '\\' => o.push_str("\\\\"),
            '\n' => o.push_str("\\n"),
            c if (c as u32) < 0x20 => o.push_str(&format!("\\u{:04x}", c as u32)),
            c => o.push(c),
        }
    }
    o
}

fn emit(line: &str) {
    let out = std::io::stdout();
    let mut l = out.lock();
    let _ = writeln!(l, "{line}");
    let _ = l.flush();
}

impl App {
    /// Works out on which screens the window in front fills the screen. If that isn't clear yet, returns how long to wait
    /// before trying again.
    fn reckon(&mut self) -> Option<Duration> {
        let mut wait = None;
        let mut settled = |since: &mut Option<Instant>| {
            let left = SETTLE.saturating_sub(since.get_or_insert_with(Instant::now).elapsed());
            if !left.is_zero() {
                wait = Some(wait.map_or(left, |w: Duration| w.min(left)));
            }
            left.is_zero()
        };
        // The size of an X11 window is known. If the compositor has just switched to one, the two sides still have to be
        // matched.
        if let Some(x) = &self.x11_active {
            let known = self.wins.values().any(|(_, w)| w.xid == Some(x.id));
            let named = |w: &Win| x.names.iter().any(|n| n.eq_ignore_ascii_case(&w.app_id));
            for (_, w) in self.wins.values_mut() {
                if !known && w.active && w.xid.is_none() && named(w) {
                    w.xid = Some(x.id);
                }
                if w.xid == Some(x.id) {
                    (w.fills, w.edge) = (x.fills, None);
                }
            }
        }
        for s in &mut self.screens {
            let covered = s.edge.as_ref().is_some_and(|e| e.covered());
            let mut here: Vec<_> = self.wins.values_mut().map(|(_, w)| w).filter(|w| w.on(s.name)).collect();
            if !covered {
                for w in here.iter_mut().filter(|w| w.edge == Some(s.name)) {
                    (w.fills, w.edge) = (false, None);
                }
            }
            let explained = here.iter().any(|w| w.full());
            let mut filled = false;
            if let Some(w) = here.into_iter().max_by_key(|w| w.raised) {
                if !covered || explained || w.xid.is_some() {
                    s.covered_since = None;
                } else if settled(&mut s.covered_since) && !locked() {
                    (w.fills, w.edge) = (true, Some(s.name));
                }
                filled = w.full();
            }
            // One full-screen window may make room for the next, so don't rush to say that there's none.
            if filled {
                s.empty_since = None;
            }
            if filled || (s.filled && settled(&mut s.empty_since)) {
                s.filled = filled;
                s.empty_since = None;
            }
        }
        wait
    }

    /// Tells the shell what's new.
    fn tell(&mut self) {
        let mut ids = std::mem::take(&mut self.news);
        ids.extend(self.wins.iter().filter(|(_, (_, w))| !w.told.is_empty()).map(|(id, _)| *id));
        for id in ids {
            let Some((_, w)) = self.wins.get_mut(&id) else { continue };
            let line = format!(
                "{{\"ev\":\"update\",\"id\":{id},\"app_id\":\"{}\",\"title\":\"{}\",\"active\":{},\"minimized\":{},\"maximized\":{},\"fullscreen\":{}}}",
                esc(&w.app_id), esc(&w.title), w.active, w.minimized, w.maximized, w.full()
            );
            if line != w.told {
                emit(&line);
                w.told = line;
            }
        }
        let filled: Vec<_> = self.screens.iter().map(|s| s.filled.to_string()).collect();
        let line = format!("{{\"ev\":\"screens\",\"filled\":[{}]}}", filled.join(","));
        if line != self.screens_told {
            emit(&line);
            self.screens_told = line;
        }
    }

    fn command(&self, line: &str) {
        let mut it = line.split_whitespace();
        let (Some(op), Some(id)) = (it.next(), it.next().and_then(|s| s.parse::<u32>().ok())) else { return };
        let Some((h, w)) = self.wins.get(&id) else { return };
        match op {
            "activate" => {
                if let Some(seat) = &self.seat {
                    if w.minimized {
                        h.unset_minimized();
                    }
                    h.activate(seat);
                }
            }
            "minimize" => h.set_minimized(),
            "close" => h.close(),
            "toggle" => {
                if w.active && !w.minimized {
                    h.set_minimized();
                } else if let Some(seat) = &self.seat {
                    h.unset_minimized();
                    h.activate(seat);
                }
            }
            "maximize" => h.set_maximized(),
            "unmaximize" => h.unset_maximized(),
            _ => {}
        }
    }
}

/// Whether the lock screen is up. It covers everything, but it isn't a window.
fn locked() -> bool {
    std::fs::read_dir("/proc").is_ok_and(|mut all| {
        all.any(|p| p.is_ok_and(|p| std::fs::read(p.path().join("comm")).is_ok_and(|name| name == b"swaylock\n")))
    })
}

impl Dispatch<wl_registry::WlRegistry, ()> for App {
    fn event(st: &mut Self, reg: &wl_registry::WlRegistry, ev: wl_registry::Event, _: &(), _: &Connection, qh: &QueueHandle<Self>) {
        match ev {
            wl_registry::Event::Global { name, interface, version } => match interface.as_str() {
                "wl_seat" if st.seat.is_none() => st.seat = Some(reg.bind(name, version.min(7), qh, ())),
                "zwlr_foreign_toplevel_manager_v1" => st.manager = Some(reg.bind(name, version.min(3), qh, ())),
                "wl_output" => {
                    let output = reg.bind(name, version.min(3), qh, name);
                    let edge = st.edges.ready.then(|| edge::Edge::new(&st.edges, name, &output, qh)).flatten();
                    st.screens.push(Screen { name, output, edge, filled: false, covered_since: None, empty_since: None });
                }
                // labwc 0.8 and later, which reports all full-screen windows properly.
                "ext_foreign_toplevel_list_v1" => st.edges.needed = false,
                "wl_compositor" => st.edges.compositor = Some(reg.bind(name, version.min(4), qh, ())),
                "wl_shm" => st.edges.shm = Some(reg.bind(name, 1, qh, ())),
                "zwlr_layer_shell_v1" => st.edges.shell = Some(reg.bind(name, version.min(4), qh, ())),
                _ => {}
            },
            wl_registry::Event::GlobalRemove { name } => {
                for s in st.screens.iter().filter(|s| s.name == name && s.output.version() >= 3) {
                    s.output.release();
                }
                st.screens.retain(|s| s.name != name);
                for (_, w) in st.wins.values_mut() {
                    w.screens.retain(|n| *n != name);
                }
            }
            _ => {}
        }
    }
}

impl Dispatch<wl_seat::WlSeat, ()> for App {
    fn event(_: &mut Self, _: &wl_seat::WlSeat, _: wl_seat::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {}
}

impl Dispatch<ZwlrForeignToplevelManagerV1, ()> for App {
    fn event(st: &mut Self, _: &ZwlrForeignToplevelManagerV1, ev: zwlr_foreign_toplevel_manager_v1::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        if let zwlr_foreign_toplevel_manager_v1::Event::Toplevel { toplevel } = ev {
            let id = toplevel.id().protocol_id();
            st.wins.insert(id, (toplevel, Win::default()));
        }
    }

    wayland_client::event_created_child!(App, ZwlrForeignToplevelManagerV1, [
        zwlr_foreign_toplevel_manager_v1::EVT_TOPLEVEL_OPCODE => (ZwlrForeignToplevelHandleV1, ()),
    ]);
}

impl Dispatch<ZwlrForeignToplevelHandleV1, ()> for App {
    fn event(st: &mut Self, h: &ZwlrForeignToplevelHandleV1, ev: zwlr_foreign_toplevel_handle_v1::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        let id = h.id().protocol_id();
        use zwlr_foreign_toplevel_handle_v1::Event as E;
        let Some((_, w)) = st.wins.get_mut(&id) else { return };
        match ev {
            E::Title { title } => w.title = title,
            E::AppId { app_id } => w.app_id = app_id,
            E::State { state } => {
                let was_active = w.active;
                let has = |s: TlState| state.chunks_exact(4).any(|c| u32::from_ne_bytes([c[0], c[1], c[2], c[3]]) == s as u32);
                (w.active, w.minimized) = (has(TlState::Activated), has(TlState::Minimized));
                (w.maximized, w.fullscreen) = (has(TlState::Maximized), has(TlState::Fullscreen));
                if w.active && !was_active {
                    st.activations += 1;
                    w.raised = st.activations;
                    if let Some(x) = &mut st.x11 {
                        let _ = x.write(&[1]);
                    }
                }
            }
            E::OutputEnter { output } => w.screens.extend(output.data::<u32>()),
            E::OutputLeave { output } => w.screens.retain(|s| Some(s) != output.data::<u32>()),
            E::Done => st.news.push(id),
            E::Closed => {
                h.destroy();
                st.wins.remove(&id);
                emit(&format!("{{\"ev\":\"closed\",\"id\":{id}}}"));
            }
            _ => {}
        }
    }
}

fn main() {
    let conn = Connection::connect_to_env().expect("cannot connect to the Wayland compositor");
    let mut queue: EventQueue<App> = conn.new_event_queue();
    let qh = queue.handle();
    conn.display().get_registry(&qh, ());
    let (x11, x11_news) = x11::watch().map_or((None, None), |(s, r)| (s.set_nonblocking(true).ok().map(|_| s), Some(r)));
    let mut app = App {
        seat: None, manager: None, wins: HashMap::new(), activations: 0, news: Vec::new(),
        screens: Vec::new(), screens_told: String::new(), edges: Default::default(), x11, x11_active: None,
    };
    queue.roundtrip(&mut app).expect("roundtrip");
    if app.manager.is_none() {
        eprintln!("compositor does not support zwlr_foreign_toplevel_manager_v1");
        std::process::exit(2);
    }
    app.edges.ready = true;
    for s in &mut app.screens {
        s.edge = edge::Edge::new(&app.edges, s.name, &s.output, &qh);
    }
    emit("{\"ev\":\"ready\"}");

    // SAFETY: nothing else in this program uses standard input.
    let mut stdin = unsafe { std::fs::File::from_raw_fd(0) };
    let (mut typed, mut buf) = (Vec::new(), [0u8; 4096]);
    loop {
        queue.dispatch_pending(&mut app).expect("dispatch");
        let wait = app.reckon();
        app.tell();
        queue.flush().ok();
        let Some(guard) = queue.prepare_read() else { continue };
        let mut fds = [
            PollFd::new(guard.connection_fd().as_raw_fd()),
            PollFd::new(0),
            PollFd::new(app.x11.as_ref().map_or(-1, |s| s.as_raw_fd())),
        ];
        // Sleep until something happens.
        poll(&mut fds, wait.map_or(-1, |d| d.as_millis() as i32 + 1));
        if fds[0].ready() {
            let _ = guard.read(); // an error comes back from the next dispatch
        } else {
            drop(guard);
        }
        if fds[1].ready() {
            let n = stdin.read(&mut buf).unwrap_or(0);
            if n == 0 {
                std::process::exit(0); // shell went away
            }
            typed.extend_from_slice(&buf[..n]);
            while let Some(end) = typed.iter().position(|b| *b == b'\n') {
                let line: Vec<u8> = typed.drain(..=end).collect();
                app.command(&String::from_utf8_lossy(&line));
            }
        }
        if fds[2].ready() {
            if app.x11.as_mut().is_some_and(|s| matches!(s.read(&mut buf), Ok(0))) {
                app.x11 = None;
            }
            for active in x11_news.iter().flat_map(|r| r.try_iter()) {
                app.x11_active = active;
            }
        }
    }
}

// Minimal poll(2) binding (avoids pulling in the libc crate).
#[repr(C)]
struct PollFd {
    fd: i32,
    events: i16,
    revents: i16,
}
impl PollFd {
    fn new(fd: i32) -> Self {
        PollFd { fd, events: 1, revents: 0 }
    }
    fn ready(&self) -> bool {
        self.revents != 0
    }
}
extern "C" {
    #[link_name = "poll"]
    fn c_poll(fds: *mut PollFd, nfds: u64, timeout: i32) -> i32;
}
fn poll(fds: &mut [PollFd], timeout_ms: i32) -> i32 {
    unsafe { c_poll(fds.as_mut_ptr(), fds.len() as u64, timeout_ms) }
}
