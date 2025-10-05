use clap::{Parser, Subcommand};

/// Leckerli CLI
#[derive(Parser, Debug)]
#[command(author, version, about, long_about = None)]
pub struct CLI {
    #[command(subcommand)]
    pub command: Commands,
}

#[derive(Subcommand, Debug)]
pub enum Commands {
    /// Test utility for servos.
    Servo {
        /// Rotation speed
        #[arg(short, long)]
        speed: f32,
    },
    /// Start the Leckerli web server.
    Serve {},
}
