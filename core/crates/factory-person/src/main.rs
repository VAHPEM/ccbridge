//! The per-person process of the factory. For now it only says its version.

use std::io::Write;

fn version_line() -> String {
    format!("{} {}", env!("CARGO_PKG_NAME"), env!("CARGO_PKG_VERSION"))
}

fn main() -> std::io::Result<()> {
    writeln!(std::io::stdout(), "{}", version_line())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn version_line_names_the_program() {
        assert_eq!(
            version_line(),
            concat!("factory-person ", env!("CARGO_PKG_VERSION"))
        );
    }
}
