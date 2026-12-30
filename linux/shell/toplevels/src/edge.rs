//! Notices when a window covers the bottom edge of a screen. Only for labwc 0.7, which doesn't report windows that open in
//! full screen: a see-through strip lies along the edge, below all windows, and the compositor says when none of it can be
//! seen any more.
use std::fs::File;
use std::os::fd::AsFd;

use wayland_client::protocol::{
    wl_buffer, wl_callback, wl_compositor, wl_output, wl_region, wl_shm, wl_shm_pool, wl_surface,
};
use wayland_client::{delegate_noop, Connection, Dispatch, QueueHandle};
use wayland_protocols_wlr::layer_shell::v1::client::{zwlr_layer_shell_v1, zwlr_layer_surface_v1};

use crate::App;

const HEIGHT: u32 = 2;

pub struct Tools {
    pub compositor: Option<wl_compositor::WlCompositor>,
    pub shm: Option<wl_shm::WlShm>,
    pub shell: Option<zwlr_layer_shell_v1::ZwlrLayerShellV1>,
    pub needed: bool,
    /// All of the above is known.
    pub ready: bool,
}

impl Default for Tools {
    fn default() -> Self {
        Tools { compositor: None, shm: None, shell: None, needed: true, ready: false }
    }
}

pub struct Edge {
    surface: wl_surface::WlSurface,
    layer: zwlr_layer_surface_v1::ZwlrLayerSurfaceV1,
    drawn: bool,
    visible: bool,
}

impl Edge {
    pub fn new(tools: &Tools, screen: u32, output: &wl_output::WlOutput, qh: &QueueHandle<App>) -> Option<Self> {
        let (true, Some(compositor), Some(shell)) = (tools.needed, &tools.compositor, &tools.shell) else { return None };
        let surface = compositor.create_surface(qh, screen);
        let region = compositor.create_region(qh, ()); // empty: clicks go through
        surface.set_input_region(Some(&region));
        region.destroy();
        let layer = shell.get_layer_surface(
            &surface, Some(output), zwlr_layer_shell_v1::Layer::Bottom, "stoa-edge".into(), qh, screen,
        );
        use zwlr_layer_surface_v1::Anchor;
        layer.set_anchor(Anchor::Bottom | Anchor::Left | Anchor::Right);
        layer.set_size(0, HEIGHT);
        layer.set_exclusive_zone(-1); // at the very edge, not above the taskbar's space
        surface.commit();
        Some(Edge { surface, layer, drawn: false, visible: false })
    }

    pub fn covered(&self) -> bool {
        self.drawn && !self.visible
    }
}

impl Drop for Edge {
    fn drop(&mut self) {
        self.layer.destroy();
        self.surface.destroy();
    }
}

impl App {
    fn edge(&mut self, screen: u32) -> Option<&mut Edge> {
        self.screens.iter_mut().find(|s| s.name == screen)?.edge.as_mut()
    }
}

/// An unnamed file of zeros: a see-through picture.
fn blank(size: u64) -> std::io::Result<File> {
    let dir = std::env::var_os("XDG_RUNTIME_DIR").unwrap_or_else(|| "/tmp".into());
    let path = std::path::Path::new(&dir).join(format!("stoa-edge-{}", std::process::id()));
    let file = File::options().read(true).write(true).create_new(true).open(&path)?;
    std::fs::remove_file(&path)?;
    file.set_len(size)?;
    Ok(file)
}

impl Dispatch<zwlr_layer_surface_v1::ZwlrLayerSurfaceV1, u32> for App {
    fn event(st: &mut Self, layer: &zwlr_layer_surface_v1::ZwlrLayerSurfaceV1, ev: zwlr_layer_surface_v1::Event, name: &u32, conn: &Connection, qh: &QueueHandle<Self>) {
        match ev {
            zwlr_layer_surface_v1::Event::Configure { serial, width, height } => {
                layer.ack_configure(serial);
                let Some(shm) = st.edges.shm.clone() else { return };
                let Some(edge) = st.edge(*name) else { return };
                let size = width * height * 4;
                let Ok(file) = blank(size.into()) else { return };
                if size == 0 {
                    return;
                }
                let pool = shm.create_pool(file.as_fd(), size as i32, qh, ());
                let buffer = pool.create_buffer(
                    0, width as i32, height as i32, width as i32 * 4, wl_shm::Format::Argb8888, qh, (),
                );
                pool.destroy();
                edge.surface.attach(Some(&buffer), 0, 0);
                edge.surface.damage(0, 0, width as i32, height as i32);
                edge.surface.commit();
                conn.display().sync(qh, *name); // by the answer to this, it's known whether the strip can be seen
            }
            zwlr_layer_surface_v1::Event::Closed => st.screens.iter_mut().filter(|s| s.name == *name).for_each(|s| s.edge = None),
            _ => {}
        }
    }
}

impl Dispatch<wl_callback::WlCallback, u32> for App {
    fn event(st: &mut Self, _: &wl_callback::WlCallback, _: wl_callback::Event, name: &u32, _: &Connection, _: &QueueHandle<Self>) {
        if let Some(e) = st.edge(*name) {
            e.drawn = true;
        }
    }
}

impl Dispatch<wl_surface::WlSurface, u32> for App {
    fn event(st: &mut Self, _: &wl_surface::WlSurface, ev: wl_surface::Event, name: &u32, _: &Connection, _: &QueueHandle<Self>) {
        if let Some(e) = st.edge(*name) {
            match ev {
                wl_surface::Event::Enter { .. } => e.visible = true,
                wl_surface::Event::Leave { .. } => e.visible = false,
                _ => {}
            }
        }
    }
}

impl Dispatch<wl_buffer::WlBuffer, ()> for App {
    fn event(_: &mut Self, buffer: &wl_buffer::WlBuffer, ev: wl_buffer::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        if let wl_buffer::Event::Release = ev {
            buffer.destroy();
        }
    }
}

delegate_noop!(App: wl_compositor::WlCompositor);
delegate_noop!(App: wl_region::WlRegion);
delegate_noop!(App: wl_shm_pool::WlShmPool);
delegate_noop!(App: zwlr_layer_shell_v1::ZwlrLayerShellV1);
delegate_noop!(App: ignore wl_shm::WlShm);

impl Dispatch<wl_output::WlOutput, u32> for App {
    fn event(_: &mut Self, _: &wl_output::WlOutput, _: wl_output::Event, _: &u32, _: &Connection, _: &QueueHandle<Self>) {}
}
