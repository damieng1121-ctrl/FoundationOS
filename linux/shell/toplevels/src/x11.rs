//! Whether the active X11 window fills a screen. Most games are X11 programs, and many of them open a borderless window
//! as big as the screen without ever asking for full screen.
use std::io::{Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::net::UnixStream;
use std::sync::mpsc::{Receiver, Sender};

use x11rb::connection::Connection;
use x11rb::errors::{ConnectionError, ReplyError};
use x11rb::protocol::randr::ConnectionExt as _;
use x11rb::protocol::xproto::{AtomEnum, ChangeWindowAttributesAux, ConnectionExt as _, EventMask, MapState};
use x11rb::protocol::Event;
use x11rb::rust_connection::RustConnection;

use crate::{poll, PollFd};

/// The active window, if it's an X11 one. After a switch to a Wayland window it may still be the previous one: the
/// compositor can take a while to tell the X server.
#[derive(Clone, PartialEq)]
pub struct ActiveWindow {
    pub id: u32,
    /// Its WM_CLASS. The compositor uses one of the two names as the app id.
    pub names: Vec<String>,
    pub fills: bool,
}

/// Starts watching. Write a byte to the socket whenever a window is activated. It becomes readable when there's news in the
/// channel. All of this happens in a thread of its own, so a slow X server never holds up the taskbar.
pub fn watch() -> std::io::Result<(UnixStream, Receiver<Option<ActiveWindow>>)> {
    let (ours, theirs) = UnixStream::pair()?;
    let (tx, rx) = std::sync::mpsc::channel();
    theirs.set_nonblocking(false)?;
    std::thread::spawn(move || {
        let mut wake = theirs;
        // Connecting would start Xwayland, so wait until a program uses it.
        while wake.read(&mut [0; 64]).is_ok_and(|n| n > 0) {
            if in_use() {
                let _ = follow(&mut wake, &tx); // until the last X11 window has closed
                let _ = tx.send(None);
                let _ = wake.write_all(&[1]);
            }
        }
    });
    Ok((ours, rx))
}

/// Whether some program is connected to the X server.
fn in_use() -> bool {
    let Ok(display) = std::env::var("DISPLAY") else { return false };
    let number = display.trim_start_matches(':').split('.').next().unwrap_or("0").to_owned();
    let path = format!("/tmp/.X11-unix/X{number}");
    std::fs::read_to_string("/proc/net/unix")
        .is_ok_and(|t| t.lines().any(|l| l.ends_with(&path) && l.split_whitespace().nth(5) == Some("03")))
}

fn follow(wake: &mut UnixStream, tx: &Sender<Option<ActiveWindow>>) -> Result<(), Box<dyn std::error::Error>> {
    let (conn, screen) = RustConnection::connect(None)?;
    let root = conn.setup().roots[screen].root;
    let active = conn.intern_atom(false, b"_NET_ACTIVE_WINDOW")?.reply()?.atom;
    let list = conn.intern_atom(false, b"_NET_CLIENT_LIST")?.reply()?.atom;
    let select = |window, mask| conn.change_window_attributes(window, &ChangeWindowAttributesAux::new().event_mask(mask));
    select(root, EventMask::PROPERTY_CHANGE)?.check()?;
    let (mut watched, mut told, mut asked) = (x11rb::NONE, None, true);
    loop {
        let reply = conn.get_property(false, root, active, AtomEnum::WINDOW, 0, 1)?.reply()?;
        let window = reply.value32().and_then(|mut v| v.next()).unwrap_or(x11rb::NONE);
        if window != watched {
            if watched != x11rb::NONE {
                select(watched, EventMask::NO_EVENT)?.ignore_error();
            }
            if window != x11rb::NONE {
                select(window, EventMask::STRUCTURE_NOTIFY)?.ignore_error();
            }
            watched = window;
        }
        let now = if window == x11rb::NONE { None } else { look(&conn, root, window)? };
        if asked || told != now {
            tx.send(now.clone())?;
            wake.write_all(&[1])?;
            (told, asked) = (now, false);
        }
        let windows = conn.get_property(false, root, list, AtomEnum::WINDOW, 0, 0)?.reply()?.bytes_after;
        if window == x11rb::NONE && windows == 0 {
            return Ok(()); // staying connected would keep Xwayland running
        }
        // Wait until a window opens, closes or is activated, or until this one changes.
        loop {
            let mut news = false;
            while let Some(event) = conn.poll_for_event()? {
                news |= match event {
                    Event::PropertyNotify(e) => e.atom == active || e.atom == list,
                    Event::ConfigureNotify(_) | Event::MapNotify(_) | Event::UnmapNotify(_) | Event::DestroyNotify(_) => true,
                    _ => false,
                };
            }
            if news {
                break;
            }
            let mut fds = [PollFd::new(conn.stream().as_raw_fd()), PollFd::new(wake.as_raw_fd())];
            poll(&mut fds, -1);
            if fds[1].ready() {
                if wake.read(&mut [0; 64])? == 0 {
                    return Ok(()); // the taskbar has gone
                }
                asked = true;
                break;
            }
        }
    }
}

/// None if the window has just closed.
fn look(conn: &RustConnection, root: u32, window: u32) -> Result<Option<ActiveWindow>, ConnectionError> {
    let attributes = conn.get_window_attributes(window)?;
    let class = conn.get_property(false, window, AtomEnum::WM_CLASS, AtomEnum::STRING, 0, 256)?;
    let geometry = conn.get_geometry(window)?;
    let origin = conn.translate_coordinates(window, root, 0, 0)?;
    let monitors = conn.randr_get_monitors(root, true)?;
    let all = (|| {
        let shown = attributes.reply()?.map_state == MapState::VIEWABLE;
        Ok::<_, ReplyError>((shown, class.reply()?, geometry.reply()?, origin.reply()?, monitors.reply()?))
    })();
    let (class, geometry, origin, monitors) = match all {
        Ok((true, class, geometry, origin, monitors)) => (class, geometry, origin, monitors),
        Ok(_) => return Ok(None),
        Err(ReplyError::ConnectionError(e)) => return Err(e),
        Err(ReplyError::X11Error(_)) => return Ok(None),
    };
    let names: Vec<String> =
        class.value.split(|b| *b == 0).take(2).map(|n| String::from_utf8_lossy(n).into_owned()).collect();
    let proton = names.iter().any(|n| n.starts_with("steam_app_"));
    let (left, top) = (i32::from(origin.dst_x), i32::from(origin.dst_y));
    let (right, bottom) = (left + i32::from(geometry.width), top + i32::from(geometry.height));
    let fills = monitors.monitors.iter().any(|m| {
        let (l, t) = (i32::from(m.x), i32::from(m.y));
        let (r, b) = (l + i32::from(m.width), t + i32::from(m.height));
        // Windows games also count if they only leave room for a title bar and frame: the taskbar would cover their
        // lower edge otherwise.
        let (side, head) = if proton { (16, 64) } else { (0, 0) };
        left <= l + side && right >= r - side && top <= t + head && bottom >= b
    });
    Ok(Some(ActiveWindow { id: window, names, fills }))
}
