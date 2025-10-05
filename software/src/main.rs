use std::time;

use clap::Parser;

mod hardware {
    pub mod servo;
}
use hardware::servo;

mod commands;
use commands::CLI;
use commands::Commands;

mod web;
use web::api;

fn main() {
    let args = CLI::parse();

    match args.command {
        Commands::Servo { speed } => {
            servo::rotate(speed, time::Duration::from_secs(2));
        }
        Commands::Serve {} => {
            println!("Starting server on port 80");
            api::run();
        }
    }
}
