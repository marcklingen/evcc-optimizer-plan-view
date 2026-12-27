mod archive;
mod compare;
mod config;
mod http;
mod jsonutil;
mod timeutil;

use std::fs;
use std::net::SocketAddr;
use std::sync::{Arc, Mutex};

use archive::{log, minute_scheduler, read_version, resource_root, scheduler, AppState, ArchiveStatus, MinuteStatus};
use config::load_config;

#[tokio::main]
async fn main() {
    let cfg = match load_config() {
        Ok(cfg) => cfg,
        Err(err) => {
            eprintln!("{err}");
            std::process::exit(1);
        }
    };
    let resource_root = resource_root();
    let version = read_version(&resource_root);
    let _ = fs::create_dir_all(&cfg.archive_dir);
    let state = Arc::new(AppState {
        cfg: cfg.clone(),
        version,
        resource_root,
        status: Mutex::new(ArchiveStatus::default()),
        minute_status: Mutex::new(MinuteStatus::default()),
    });

    {
        let state = Arc::clone(&state);
        std::thread::Builder::new()
            .name("archiver".into())
            .spawn(move || scheduler(state))
            .expect("archiver thread");
    }
    if cfg.minute_archive_enabled {
        let state = Arc::clone(&state);
        std::thread::Builder::new()
            .name("minute-archiver".into())
            .spawn(move || minute_scheduler(state))
            .expect("minute archiver thread");
    } else {
        log(cfg.tz, "minute archive: disabled");
    }

    let addr: SocketAddr = format!("{}:{}", cfg.listen_address, cfg.listen_port)
        .parse()
        .unwrap_or_else(|_| SocketAddr::from(([0, 0, 0, 0], cfg.listen_port)));
    log(
        cfg.tz,
        &format!(
            "optimizer plan view on http://{}:{}  archive={}  evcc={}  interval={}min  retention={}d",
            cfg.listen_address,
            cfg.listen_port,
            cfg.archive_dir,
            cfg.evcc_url,
            cfg.archive_interval_minutes,
            cfg.retention_days
        ),
    );
    let listener = tokio::net::TcpListener::bind(addr).await.expect("bind");
    axum::serve(listener, http::router(state)).await.expect("serve");
}
