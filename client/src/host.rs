//! The other machine: the text a person types, where it is kept, and one window for each.
use std::fs::{self, File, TryLockError};
use std::io;
use std::path::{Path, PathBuf};

const LONGEST: usize = 255;

/// What a person typed -> the host, or why not. It goes to ssh as one argument after `--`, and ssh puts it into commands of the
/// person's own configuration (`ProxyCommand ... %h`): so only what names of machines and users are made of.
pub fn check(text: &str) -> Result<String, &'static str> {
    let host = text.trim_matches(' ');
    if host.is_empty() {
        return Err("Type the name of the other machine.");
    }
    if host.len() > LONGEST {
        return Err("That is too long for the name of a machine.");
    }
    let (user, name) = host.split_once('@').map_or((None, host), |(u, n)| (Some(u), n));
    if name.is_empty() || user == Some("") {
        return Err("Type it as user@host, or only the host.");
    }
    if name.starts_with('-') || user.is_some_and(|u| u.starts_with('-')) {
        return Err("A name cannot begin with a hyphen.");
    }
    if !host.bytes().all(|c| c.is_ascii_alphanumeric() || b"._-:@".contains(&c)) || name.contains('@') {
        return Err("A name can have letters, digits, dots, hyphens, underscores, colons and one @ only.");
    }
    Ok(host.to_string())
}

/// A short name for a host in file names (FNV-1a, 64 bits).
pub fn tag(host: &str) -> String {
    format!("{:016x}", host.bytes().fold(0xcbf2_9ce4_8422_2325_u64, |h, b| (h ^ u64::from(b)).wrapping_mul(0x100_0000_01b3)))
}

fn kept(dir: &Path) -> PathBuf {
    dir.join("window.json")
}

/// The host of the last time; a file that was changed by hand is checked like a typed text.
pub fn load(dir: &Path) -> Option<String> {
    let doc: serde_json::Value = serde_json::from_slice(&fs::read(kept(dir)).ok()?).ok()?;
    check(doc["host"].as_str()?).ok()
}

pub fn save(dir: &Path, host: &str) -> io::Result<()> {
    fs::create_dir_all(dir)?;
    let part = dir.join(format!("window.json.{}", std::process::id()));
    fs::write(&part, serde_json::json!({ "host": host }).to_string())?;
    fs::rename(&part, kept(dir)).inspect_err(|_| {
        let _ = fs::remove_file(&part);
    })
}

/// This program has the window of a host, as long as this lives: the system gives the lock back however the program ends.
pub struct Claim {
    host: String,
    _lock: File,
    show: PathBuf,
}

/// None: another window has this host; it was asked to come to the front.
pub fn claim(dir: &Path, host: &str) -> io::Result<Option<Claim>> {
    fs::create_dir_all(dir)?;
    let (lock, show) = (dir.join(format!("{}.lock", tag(host))), dir.join(format!("{}.show", tag(host))));
    let file = File::options().create(true).truncate(false).write(true).open(lock)?;
    match file.try_lock() {
        Ok(()) => {
            let _ = fs::remove_file(&show);
            Ok(Some(Claim { host: host.into(), _lock: file, show }))
        }
        Err(TryLockError::WouldBlock) => {
            fs::write(&show, "")?;
            Ok(None)
        }
        Err(TryLockError::Error(e)) => Err(e),
    }
}

impl Claim {
    pub fn is(&self, host: &str) -> bool {
        self.host == host
    }

    /// Another start asked for this window since the last look.
    pub fn asked(&self) -> bool {
        self.show.exists() && fs::remove_file(&self.show).is_ok()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn folder(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("ccbridge-window-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        d
    }

    #[test]
    fn names_of_hosts() {
        for good in ["box", "me@box", "a.b-c_d.example", "me@192.0.2.7", "2001:db8::1", "x", &"a".repeat(255)] {
            assert_eq!(check(good).as_deref(), Ok(good));
        }
        assert_eq!(check("  box  ").as_deref(), Ok("box"));
        for bad in ["", "   ", "-oProxyCommand=x", "--", "me@-oProxyCommand=x", "-l@box", "@box", "me@", "a b", "a\tb", "a\nb", "box\n", "a\0b",
                    "a\u{7f}", "a;b", "$(id)", "`id`", "a|b", "a&b", "a'b", "a\"b", "a%b", "a\\b", "ssh://box", "a@b@c", "bücher", "a\u{202e}b",
                    &"a".repeat(256)] {
            assert!(check(bad).is_err(), "{bad:?}");
        }
    }

    #[test]
    fn the_host_is_kept_and_can_change() {
        let d = folder("kept");
        assert_eq!(load(&d), None);
        save(&d, "box").unwrap();
        save(&d, "me@other").unwrap();
        assert_eq!(load(&d).as_deref(), Some("me@other"));
        fs::write(kept(&d), r#"{"host": "-oProxyCommand=x"}"#).unwrap();
        assert_eq!(load(&d), None);
        assert_eq!(fs::read_dir(&d).unwrap().count(), 1);
        fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn one_window_for_each_host() {
        let d = folder("claim");
        let first = claim(&d, "box").unwrap().unwrap();
        assert!(!first.asked());
        assert!(claim(&d, "box").unwrap().is_none());
        assert!(first.asked() && !first.asked());
        assert!(claim(&d, "other").unwrap().is_some());
        drop(first);
        assert!(claim(&d, "box").unwrap().is_some());
        fs::remove_dir_all(&d).unwrap();
    }
}
