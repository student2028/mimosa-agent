use std::process::Command;
use std::sync::Mutex;
use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    Emitter, Manager, RunEvent, WindowEvent,
};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};

/// Read the auth token from .cortex/auth_token
#[tauri::command]
fn get_auth_token() -> Result<String, String> {
    let mut path = std::env::current_dir().map_err(|e| e.to_string())?;
    if path.ends_with("src-tauri") {
        path.pop();
    }
    path.push(".cortex");
    path.push("auth_token");
    std::fs::read_to_string(&path)
        .map(|s| s.trim().to_string())
        .map_err(|e| format!("Failed to read {}: {}", path.display(), e))
}

/// Check if port 8000 is in use (backend running)
fn is_backend_running() -> bool {
    std::net::TcpStream::connect("127.0.0.1:8000").is_ok()
}

/// State for tracking the spawned backend process
struct BackendProcess(Mutex<Option<std::process::Child>>);

/// Start the Python backend via cortexd.py
#[tauri::command]
fn start_backend(state: tauri::State<'_, BackendProcess>) -> Result<String, String> {
    if is_backend_running() {
        return Ok("Backend already running on port 8000".to_string());
    }

    // Try cortexd.py first, fall back to direct server.py
    let project_dir = std::env::current_dir().map_err(|e| e.to_string())?;
    let project_dir = if project_dir.ends_with("src-tauri") {
        project_dir.parent().unwrap().to_path_buf()
    } else {
        project_dir
    };

    let child = Command::new("python3")
        .arg(project_dir.join("server.py").to_str().unwrap())
        .current_dir(&project_dir)
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .spawn()
        .map_err(|e| format!("Failed to start backend: {}", e))?;

    let pid = child.id();
    *state.0.lock().unwrap() = Some(child);
    Ok(format!("Backend started (PID {})", pid))
}

/// Stop the backend process
#[tauri::command]
fn stop_backend(state: tauri::State<'_, BackendProcess>) -> Result<String, String> {
    let mut guard = state.0.lock().unwrap();
    if let Some(ref mut child) = *guard {
        let _ = child.kill();
        let _ = child.wait();
        *guard = None;
        Ok("Backend stopped".to_string())
    } else {
        Ok("No managed backend process".to_string())
    }
}

/// Get backend status
#[tauri::command]
fn backend_status() -> Result<String, String> {
    if is_backend_running() {
        Ok("running".to_string())
    } else {
        Ok("stopped".to_string())
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let builder = tauri::Builder::default()
        .manage(BackendProcess(Mutex::new(None)))
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .plugin(tauri_plugin_shell::init())
        .invoke_handler(tauri::generate_handler![
            get_auth_token,
            start_backend,
            stop_backend,
            backend_status,
        ])
        .menu(|app| {
            use tauri::menu::*;

            let new_chat = MenuItem::with_id(app, "menu_new_chat", "New Chat", true, Some("CmdOrCtrl+N"))?;
            let new_agent = MenuItem::with_id(app, "menu_new_agent", "New Agent", true, Some("CmdOrCtrl+Shift+N"))?;
            let sep1 = PredefinedMenuItem::separator(app)?;
            let manage_agents = MenuItem::with_id(app, "menu_manage_agents", "Manage Agents", true, None::<&str>)?;
            let group_chat = MenuItem::with_id(app, "menu_group_chat", "New Group Chat", true, None::<&str>)?;
            let settings = MenuItem::with_id(app, "menu_settings", "Settings…", true, Some("CmdOrCtrl+,"))?;
            let sep2 = PredefinedMenuItem::separator(app)?;
            let restart_backend = MenuItem::with_id(app, "menu_restart_backend", "Restart Backend", true, None::<&str>)?;
            let sep3 = PredefinedMenuItem::separator(app)?;
            let quit = PredefinedMenuItem::quit(app, Some("Quit Mimosa"))?;

            let file_menu = Submenu::with_items(app, "File", true, &[
                &new_chat, &new_agent, &sep1,
                &manage_agents, &group_chat, &settings, &sep2,
                &restart_backend, &sep3, &quit,
            ])?;

            let edit_menu = Submenu::with_items(app, "Edit", true, &[
                &PredefinedMenuItem::undo(app, None)?,
                &PredefinedMenuItem::redo(app, None)?,
                &PredefinedMenuItem::separator(app)?,
                &PredefinedMenuItem::cut(app, None)?,
                &PredefinedMenuItem::copy(app, None)?,
                &PredefinedMenuItem::paste(app, None)?,
                &PredefinedMenuItem::select_all(app, None)?,
            ])?;

            let view_toggle_sidebar = MenuItem::with_id(app, "menu_toggle_sidebar_view", "Toggle Sidebar", true, Some("CmdOrCtrl+B"))?;
            let view_menu = Submenu::with_items(app, "View", true, &[
                &view_toggle_sidebar,
                &PredefinedMenuItem::separator(app)?,
                &PredefinedMenuItem::fullscreen(app, None)?,
            ])?;

            let window_menu = Submenu::with_items(app, "Window", true, &[
                &PredefinedMenuItem::minimize(app, None)?,
                &PredefinedMenuItem::maximize(app, None)?,
                &PredefinedMenuItem::close_window(app, Some("Close"))?,
            ])?;

            Menu::with_items(app, &[&file_menu, &edit_menu, &view_menu, &window_menu])
        })
        .on_menu_event(|app, event| {
            let id = event.id().as_ref();
            if let Some(window) = app.get_webview_window("main") {
                let js = match id {
                    "menu_new_chat" => Some("document.getElementById('new-chat-button')?.click()"),
                    "menu_new_agent" => Some("document.getElementById('new-agent-button')?.click()"),
                    "menu_manage_agents" => Some("document.getElementById('manage-agents-button')?.click()"),
                    "menu_group_chat" => Some("document.getElementById('new-arena-button')?.click()"),
                    "menu_toggle_sidebar" | "menu_toggle_sidebar_view" => Some("document.getElementById('sidebar-toggle')?.click()"),
                    "menu_settings" => Some("document.getElementById('settings-button')?.click()"),
                    _ => None,
                };
                if let Some(js) = js {
                    let _ = window.eval(js);
                }
            }
            if id == "menu_restart_backend" {
                let state = app.state::<BackendProcess>();
                let mut guard = state.0.lock().unwrap();
                if let Some(ref mut child) = *guard {
                    let _ = child.kill();
                    let _ = child.wait();
                    *guard = None;
                }
                drop(guard);
                let project_dir = std::env::current_dir().unwrap();
                let project_dir = if project_dir.ends_with("src-tauri") {
                    project_dir.parent().unwrap().to_path_buf()
                } else {
                    project_dir
                };
                if let Ok(child) = Command::new("python3")
                    .arg(project_dir.join("server.py").to_str().unwrap())
                    .current_dir(&project_dir)
                    .stdout(std::process::Stdio::null())
                    .stderr(std::process::Stdio::null())
                    .spawn()
                {
                    *app.state::<BackendProcess>().0.lock().unwrap() = Some(child);
                }
            }
        })
        .setup(|app| {
            // ── Logging (debug only) ──
            if cfg!(debug_assertions) {
                app.handle().plugin(
                    tauri_plugin_log::Builder::default()
                        .level(log::LevelFilter::Info)
                        .build(),
                )?;
            }

            // ── System Tray ──
            let show_i = MenuItem::with_id(app, "show", "Show Window", true, None::<&str>)?;
            let restart_i = MenuItem::with_id(app, "restart_backend", "Restart Backend", true, None::<&str>)?;
            let quit_i = MenuItem::with_id(app, "quit", "Quit Mimosa", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&show_i, &restart_i, &quit_i])?;

            let _tray = TrayIconBuilder::new()
                .icon(app.default_window_icon().unwrap().clone())
                .tooltip("Mimosa")
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "show" => {
                        if let Some(window) = app.get_webview_window("main") {
                            let _ = window.show();
                            let _ = window.unminimize();
                            let _ = window.set_focus();
                        }
                    }
                    "restart_backend" => {
                        // Kill existing and restart
                        let state = app.state::<BackendProcess>();
                        let mut guard = state.0.lock().unwrap();
                        if let Some(ref mut child) = *guard {
                            let _ = child.kill();
                            let _ = child.wait();
                            *guard = None;
                        }
                        drop(guard);
                        // Start fresh
                        let project_dir = std::env::current_dir().unwrap();
                        let project_dir = if project_dir.ends_with("src-tauri") {
                            project_dir.parent().unwrap().to_path_buf()
                        } else {
                            project_dir
                        };
                        if let Ok(child) = Command::new("python3")
                            .arg(project_dir.join("server.py").to_str().unwrap())
                            .current_dir(&project_dir)
                            .stdout(std::process::Stdio::null())
                            .stderr(std::process::Stdio::null())
                            .spawn()
                        {
                            *app.state::<BackendProcess>().0.lock().unwrap() = Some(child);
                            let _ = app.emit("backend_status", "restarted");
                        }
                    }
                    "quit" => {
                        // Clean up backend before quitting
                        let state = app.state::<BackendProcess>();
                        let mut guard = state.0.lock().unwrap();
                        if let Some(ref mut child) = *guard {
                            let _ = child.kill();
                            let _ = child.wait();
                            *guard = None;
                        }
                        app.exit(0);
                    }
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        let app = tray.app_handle();
                        if let Some(window) = app.get_webview_window("main") {
                            let _ = window.show();
                            let _ = window.unminimize();
                            let _ = window.set_focus();
                        }
                    }
                })
                .build(app)?;

            // ── Global Shortcut: Cmd+Shift+K ──
            app.global_shortcut().on_shortcut("CmdOrCtrl+Shift+K", move |app: &tauri::AppHandle, _shortcut, event| {
                if event.state == ShortcutState::Pressed {
                    if let Some(window) = app.get_webview_window("main") {
                        let visible: bool = window.is_visible().unwrap_or(false);
                        let focused: bool = window.is_focused().unwrap_or(false);
                        if visible && focused {
                            let _ = window.hide();
                        } else {
                            let _ = window.show();
                            let _ = window.unminimize();
                            let _ = window.set_focus();
                        }
                    }
                }
            })?;

            // ── Auto-start backend if not running ──
            if !is_backend_running() {
                let project_dir = std::env::current_dir().unwrap();
                let project_dir = if project_dir.ends_with("src-tauri") {
                    project_dir.parent().unwrap().to_path_buf()
                } else {
                    project_dir
                };
                if let Ok(child) = Command::new("python3")
                    .arg(project_dir.join("server.py").to_str().unwrap())
                    .current_dir(&project_dir)
                    .stdout(std::process::Stdio::null())
                    .stderr(std::process::Stdio::null())
                    .spawn()
                {
                    log::info!("Auto-started backend (PID {})", child.id());
                    *app.state::<BackendProcess>().0.lock().unwrap() = Some(child);

                    // Wait for backend to become ready (up to 10s)
                    for i in 0..50 {
                        if is_backend_running() {
                            log::info!("Backend ready after {}ms", i * 200);
                            break;
                        }
                        std::thread::sleep(std::time::Duration::from_millis(200));
                    }
                }
            } else {
                log::info!("Backend already running on port 8000");
            }

            Ok(())
        });

    let app = builder
        .build(tauri::generate_context!())
        .expect("error while building tauri application");

    // Run with custom event handling: hide on close instead of quit
    app.run(|app_handle, event| {
        match event {
            RunEvent::WindowEvent { label, event: WindowEvent::CloseRequested { api, .. }, .. } => {
                if label == "main" {
                    // Hide window instead of closing — app stays in tray
                    api.prevent_close();
                    if let Some(window) = app_handle.get_webview_window("main") {
                        let _ = window.hide();
                    }
                }
            }
            RunEvent::ExitRequested { api, .. } => {
                // Prevent exit when all windows are closed
                api.prevent_exit();
            }
            _ => {}
        }
    });
}
