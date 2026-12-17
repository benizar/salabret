use tauri::{WebviewUrl, WebviewWindowBuilder};

fn main() {
    // GTK uses the program name to match a Wayland window to its .desktop file.
    #[link(name = "glib-2.0")]
    extern "C" { fn g_set_prgname(name: *const std::ffi::c_char); }
    unsafe { g_set_prgname(b"salabret\0".as_ptr().cast()); }
    let port: u16 = std::env::args().nth(1).expect("missing local service port").parse().expect("invalid port");
    tauri::Builder::default()
        .setup(move |app| {
            let url = format!("http://127.0.0.1:{port}/").parse()?;
            let mut window = WebviewWindowBuilder::new(app, "main", WebviewUrl::External(url));
            // The dev window has a private D-Bus: forward only the host preference.
            let scheme = std::env::var("SALABRET_COLOR_SCHEME").unwrap_or_default();
            if let Some((theme, label)) = match scheme.as_str() {
                "prefer-dark" => Some((tauri::Theme::Dark, "dark")),
                "prefer-light" => Some((tauri::Theme::Light, "light")),
                _ => None,
            } {
                window = window.theme(Some(theme)).initialization_script(format!(
                    "document.addEventListener('DOMContentLoaded',()=>document.documentElement.dataset.desktopScheme='{label}');"
                ));
            }
            window.title("Salabret").maximized(true)
                .on_navigation(move |url| url.scheme() == "http" && url.host_str() == Some("127.0.0.1") && url.port_or_known_default() == Some(port))
                .build()?;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("unable to start Salabret");
}
