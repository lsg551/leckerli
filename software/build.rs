use std::process::Command;

fn main() {
    // --- version ---

    let version = Command::new("git")
        .args(&["describe", "--tags", "2>/dev/null"])
        .output()
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
        .unwrap_or_else(|_| "n/a".to_string());

    let commit = Command::new("git")
        .args(&["rev-parse", "--short", "HEAD"])
        .output()
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
        .unwrap_or_else(|_| "n/a".to_string());

    let created = Command::new("date")
        .args(&["-u", "+%Y-%m-%dT%H:%M:%SZ"])
        .output()
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
        .unwrap_or_else(|_| "n/a".to_string());

    println!("cargo:rustc-env=VERSION={}", version);
    println!("cargo:rustc-env=COMMIT={}", commit);
    println!("cargo:rustc-env=CREATED={}", created);
}
