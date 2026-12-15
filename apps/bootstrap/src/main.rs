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
#[cfg(test)]
mod update_transaction;
mod verification;
mod web;

fn main() -> std::process::ExitCode {
    std::process::ExitCode::from(cli::run())
}
