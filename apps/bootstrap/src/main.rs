mod cancellation;
mod cli;
mod configuration;
mod docker;
mod host;
mod installation;
mod journal;
mod lifecycle;
mod network;
mod ports;
mod preflight;
mod provisioning;
mod registry;
mod release_channel;
mod update_transaction;
#[cfg(all(test, target_os = "linux"))]
mod update_journal;
mod apply_update;
mod update_agent;
mod verification;
mod web;

fn main() -> std::process::ExitCode {
    std::process::ExitCode::from(cli::run())
}
