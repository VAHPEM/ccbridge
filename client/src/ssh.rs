//! The one ssh process: how it is started, how it ends, and what its end means in a plain sentence.
use crate::line::{hello, Line, NoHello, VERSION};
use std::ffi::OsString;
use std::io::{self, Read};
#[cfg(any(windows, test))]
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};

/// From the start of ssh to the board's first frame.
const HELLO_S: Duration = Duration::from_secs(45);
/// Windows: the ssh of the system (9.5) now and then never ends when the command there ends at once (3 of 16 starts, measured), and
/// says nothing. A first try that is silent for so long is ended, and ssh is started once more.
const SILENT_S: Duration = Duration::from_secs(12);
/// From the end of our side to the end of ssh, before it is killed.
const GOODBYE: Duration = Duration::from_millis(1500);
/// So much of ssh's own words is kept, its end.
const SAID: usize = 4096;

/// ssh's arguments: no terminal, no question, no forwarding of ports, X11 or the agent, no shared connection that would outlive the
/// window, and a host whose key is not known is refused. A line that is silent for 30 s is over.
pub fn arguments(host: &str) -> Vec<String> {
    let mut a: Vec<&str> = vec!["-T", "-a", "-x"];
    for option in ["ClearAllForwardings=yes", "BatchMode=yes", "StrictHostKeyChecking=yes", "PermitLocalCommand=no", "RemoteCommand=none",
                   "ControlMaster=no", "ControlPath=none", "ConnectTimeout=15", "ServerAliveInterval=10", "ServerAliveCountMax=3"] {
        a.extend(["-o", option]);
    }
    a.extend(["--", host, "ccbridge", "app", "dial"]);
    a.into_iter().map(String::from).collect()
}

/// The ssh to start. Windows: the system's own, else the one of PATH, looked up here: left to itself, a start by the bare name looks
/// beside this program first (a downloads folder, say). None: there is no ssh.
#[cfg(windows)]
fn program() -> Option<OsString> {
    let root = std::env::var_os("SystemRoot").unwrap_or_else(|| "C:\\Windows".into());
    let own = PathBuf::from(root).join("System32\\OpenSSH\\ssh.exe");
    if own.is_file() {
        return Some(own.into());
    }
    let beside = std::env::current_exe().ok()?.parent()?.to_path_buf();
    let here = std::env::current_dir().ok();
    let not: Vec<&Path> = [Some(beside.as_path()), here.as_deref()].into_iter().flatten().collect();
    in_path(&std::env::var_os("PATH")?, "ssh.exe", &not).map(Into::into)
}
/// Elsewhere the system looks in PATH and nowhere else.
#[cfg(not(windows))]
fn program() -> Option<OsString> {
    Some("ssh".into())
}

/// The first `name` in the folders of `path` that are absolute and none of `not`, however they are written.
#[cfg(any(windows, test))]
fn in_path(path: &std::ffi::OsStr, name: &str, not: &[&Path]) -> Option<PathBuf> {
    let not: Vec<PathBuf> = not.iter().filter_map(|d| d.canonicalize().ok()).collect();
    std::env::split_paths(path).filter(|d| d.is_absolute())
        .filter(|d| d.canonicalize().is_ok_and(|real| !not.contains(&real)))
        .map(|d| d.join(name)).find(|p| p.is_file())
}

fn command(ssh: &OsString, host: &str) -> Command {
    let mut c = Command::new(ssh);
    c.args(arguments(host));
    c
}

/// A start or a line that failed.
#[derive(Debug, Clone, PartialEq)]
pub struct Failure {
    pub text: String,
    /// The last lines of ssh's own words.
    pub detail: String,
    /// A person has to do something first: trying again by itself is no use.
    pub person: bool,
}

/// Starts the process.
pub type Start<'a> = &'a mut dyn FnMut() -> io::Result<Arc<Ssh>>;
/// Lets a process start and knows it from then on, so that it can be ended while it still connects; None: nobody wants it any more.
pub type Hold<'a> = &'a dyn Fn(Start<'_>) -> io::Result<Option<Arc<Ssh>>>;

pub struct Ssh {
    child: Mutex<Child>,
    said: Arc<Mutex<Vec<u8>>>,
    heard: Mutex<Option<mpsc::Receiver<()>>>,
}

impl Ssh {
    /// Any process, for tests without ssh.
    #[cfg(test)]
    pub fn of(mut command: Command) -> Arc<Ssh> {
        let child = command.stdout(Stdio::null()).spawn().unwrap();
        Arc::new(Ssh { child: Mutex::new(child), said: Arc::default(), heard: Mutex::new(None) })
    }
    /// One that ends by itself.
    #[cfg(test)]
    pub fn idle() -> Arc<Ssh> {
        let mut c = Command::new(std::env::current_exe().unwrap());
        c.arg("--list");
        Ssh::of(c)
    }

    pub fn ended(&self) -> bool {
        matches!(self.child.lock().unwrap().try_wait(), Ok(Some(_)))
    }

    pub fn kill(&self) {
        let _ = self.child.lock().unwrap().kill();
    }

    /// Waits for its end, at most `most`, then kills it -> its exit code. No process is left.
    fn end(&self, most: Duration) -> Option<i32> {
        let until = Instant::now() + most;
        loop {
            let mut child = self.child.lock().unwrap();
            match child.try_wait() {
                Ok(Some(status)) => return status.code(),
                Ok(None) if Instant::now() < until => {}
                _ => {
                    let _ = child.kill();
                    return child.wait().ok().and_then(|s| s.code());
                }
            }
            drop(child);
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    /// After its line is down.
    pub fn finish(&self) {
        self.end(GOODBYE);
    }

    fn words(&self) -> String {
        if let Some(heard) = self.heard.lock().unwrap().take() {
            let _ = heard.recv_timeout(Duration::from_millis(500)); // a child of ssh may hold the pipe longer
        }
        plain(&self.said.lock().unwrap())
    }
}

/// Text without control characters and empty lines.
fn plain(bytes: &[u8]) -> String {
    let text = String::from_utf8_lossy(bytes);
    let lines: Vec<String> = text.lines().map(|l| l.chars().filter(|c| !c.is_control()).collect::<String>().trim().to_string())
        .filter(|l| !l.is_empty()).collect();
    lines.join("\n")
}

/// The last 8 lines: what a person sees of it.
fn last(said: &str) -> String {
    let lines: Vec<&str> = said.lines().collect();
    lines[lines.len().saturating_sub(8)..].join("\n")
}

/// `ccbridge app dial` on `host`.
pub fn dial(host: &str, hold: Hold<'_>) -> Result<(Line, String, Arc<Ssh>), Failure> {
    let ssh = program().ok_or_else(no_ssh)?;
    twice(&|| command(&ssh, host), host, cfg!(windows).then_some(SILENT_S), HELLO_S, hold)
}

fn twice(make: &dyn Fn() -> Command, host: &str, silent: Option<Duration>, limit: Duration, hold: Hold<'_>)
         -> Result<(Line, String, Arc<Ssh>), Failure> {
    if let Some(first) = silent {
        let since = Instant::now();
        match connect(make(), host, first, hold) {
            Err(f) if f.detail.is_empty() && since.elapsed() >= first => {} // a host that is only slow gets the whole time now
            other => return other,
        }
    }
    connect(make(), host, limit, hold)
}

fn no_ssh() -> Failure {
    Failure { text: "This computer has no ssh program. Install the OpenSSH client.".into(), detail: String::new(), person: true }
}

/// Starts `command` and waits for the board's hello -> (the line, the login, the process).
fn connect(mut command: Command, host: &str, limit: Duration, hold: Hold<'_>) -> Result<(Line, String, Arc<Ssh>), Failure> {
    command.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
    #[cfg(windows)]
    std::os::windows::process::CommandExt::creation_flags(&mut command, 0x0800_0000); // CREATE_NO_WINDOW
    let said = Arc::new(Mutex::new(Vec::new()));
    let (tell, heard) = mpsc::channel();
    let (mut heard, mut pipes) = (Some(heard), None);
    let held = hold(&mut || {
        let mut child = command.spawn()?;
        pipes = Some((child.stdout.take().unwrap(), child.stdin.take().unwrap(), child.stderr.take().unwrap()));
        Ok(Arc::new(Ssh { child: Mutex::new(child), said: said.clone(), heard: Mutex::new(heard.take()) }))
    });
    let ssh = match held {
        Ok(ssh) => ssh,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Err(no_ssh()),
        Err(e) => return Err(Failure { text: "The ssh program of this computer did not start.".into(), detail: e.to_string(), person: true }),
    };
    let (Some(ssh), Some((mut out, inp, mut err))) = (ssh, pipes) else {
        return Err(Failure { text: "Not wanted any more.".into(), detail: String::new(), person: false });
    };
    std::thread::spawn(move || {
        let mut part = [0u8; 1024];
        while let Ok(n) = err.read(&mut part) {
            if n == 0 {
                break;
            }
            let mut s = said.lock().unwrap();
            s.extend_from_slice(&part[..n]);
            let over = s.len().saturating_sub(SAID);
            s.drain(..over);
        }
        let _ = tell.send(());
    });
    let (came, wait) = mpsc::channel::<()>();
    let slow = ssh.clone();
    let clock = std::thread::spawn(move || {
        let late = wait.recv_timeout(limit) == Err(mpsc::RecvTimeoutError::Timeout);
        if late {
            slow.kill();
        }
        late
    });
    let first = hello(&mut out);
    drop(came);
    let late = clock.join().unwrap_or(false);
    match first {
        Ok(login) if !late => Ok((Line::over(out, inp), login, ssh)),
        first => {
            drop((out, inp));
            let code = ssh.end(GOODBYE);
            let why = first.err().unwrap_or(NoHello::Ended);
            Err(explain(host, &why, code, late, ssh.words()))
        }
    }
}

/// Why there is no line, in a sentence. ssh and the shell there say it in words only: `said`, all of them (the line that tells a
/// changed host key is far above the last ones).
fn explain(host: &str, why: &NoHello, code: Option<i32>, late: bool, said: String) -> Failure {
    let low = said.to_lowercase();
    let has = |words: &[&str]| words.iter().any(|w| low.contains(w));
    let (text, person) = if let NoHello::Version(v) = why {
        (format!("The ccbridge on {host} speaks version {v} of the protocol, this window speaks version {VERSION}. Update the older one."), true)
    } else if has(&["remote host identification has changed", "has changed and you have requested"]) {
        (format!("The key of {host} is not the one this computer knows. Either that machine was set up again, or another machine answers in \
                  its place. Ask its owner before you change anything in your known_hosts file."), true)
    } else if has(&["host key verification failed", "host key is known for"]) {
        (format!("This computer does not know the key of {host} yet. Connect once in a terminal with ssh, compare the key and accept it."), true)
    } else if has(&["permission denied (", "too many authentication failures", "no supported authentication methods"]) {
        (format!("{host} did not accept your key. This window never asks for a password: the key has to work with ssh alone, one with a \
                  passphrase through your ssh agent."), true)
    } else if has(&["no ccbridge board runs here"]) {
        (format!("ccbridge is on {host}, but no board runs there. Start it there with: ccbridge serve"), false)
    } else if matches!(code, Some(126 | 127 | 9009)) || has(&["command not found", "ccbridge: not found", "is not recognized as"]) {
        (format!("ssh reached {host}, but there is no ccbridge command for this login."), true)
    } else if late {
        (format!("{host} took the connection, but gave no answer in time."), false)
    } else if *why == NoHello::Noise {
        (format!("{host} answered with something else than ccbridge. Often a start file of the shell there prints a text: it must be silent \
                  without a terminal."), true)
    } else if has(&["could not resolve hostname"]) {
        (format!("No machine with the name {host} was found."), false)
    } else if has(&["timed out", "refused", "no route to host", "unreachable", "connection reset", "connection closed", "lost connection"]) {
        (format!("{host} was not reached. Is it on, and is your network or VPN connected?"), false)
    } else if code == Some(255) {
        (format!("ssh could not connect to {host}."), false)
    } else {
        (format!("ccbridge on {host} ended before it answered."), false)
    };
    Failure { text, detail: last(&said), person }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ssh_gets_the_host_as_one_argument_after_the_options() {
        let a = arguments("me@box");
        let at = a.iter().position(|x| x == "--").unwrap();
        assert_eq!(a[at..], ["--", "me@box", "ccbridge", "app", "dial"]);
        assert_eq!(a[..3], ["-T", "-a", "-x"]);
        for o in ["BatchMode=yes", "ClearAllForwardings=yes", "StrictHostKeyChecking=yes", "ControlPath=none"] {
            assert!(a[..at].windows(2).any(|w| w[0] == "-o" && w[1] == o), "{o}");
        }
        let c = command(&program().unwrap(), "me@box");
        assert_eq!(c.get_args().map(|x| x.to_str().unwrap().to_string()).collect::<Vec<_>>(), a);
        assert!(c.get_program().to_str().unwrap().trim_end_matches(".exe").ends_with("ssh"));
    }

    #[test]
    fn every_failure_has_its_sentence() {
        let e = NoHello::Ended;
        for (why, code, late, said, part, person) in [
            (&e, 255, false, "ssh: Could not resolve hostname nobox: Name or service not known", "No machine with the name", false),
            (&e, 255, false, "ssh: connect to host box port 22: Connection timed out", "was not reached", false),
            (&e, 255, false, "ssh: connect to host box port 22: Connection refused", "was not reached", false),
            (&e, 255, false, "me@box: Permission denied (publickey,password).", "did not accept your key", true),
            (&e, 255, false, "No ED25519 host key is known for box and you have requested strict checking.\nHost key verification failed.", "does not know the key", true),
            (&e, 255, false, "@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @\nHost key verification failed.", "is not the one", true),
            (&e, 127, false, "bash: line 1: ccbridge: command not found", "no ccbridge command", true),
            (&e, 1, false, "ccbridge: No ccbridge board runs here, and this command starts none: run `ccbridge serve` first.", "no board runs there", false),
            (&NoHello::Version("2".into()), 0, false, "", "speaks version 2", true),
            (&NoHello::Noise, 0, false, "", "something else than ccbridge", true),
            (&e, 1, true, "", "no answer in time", false),
            (&e, 255, false, "something new", "could not connect", false),
            (&e, 1, false, "", "ended before it answered", false),
        ] {
            let f = explain("box", why, Some(code), late, said.into());
            assert!(f.text.contains(part) && f.text.contains("box") && f.person == person, "{said:?} -> {f:?}");
            assert_eq!(f.detail, said);
        }
    }

    #[test]
    fn a_changed_host_key_is_told_from_an_unknown_one() {
        // as ssh prints it: the line that says it is not among the last 8
        let said = plain(b"@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\r\n@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\r\n@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\r\n\
            IT IS POSSIBLE THAT SOMEONE IS DOING SOMETHING NASTY!\r\nSomeone could be eavesdropping on you right now (man-in-the-middle attack)!\r\n\
            It is also possible that a host key has just been changed.\r\nThe fingerprint for the ED25519 key sent by the remote host is\r\nSHA256:x.\r\n\
            Please contact your system administrator.\r\nAdd correct host key in known_hosts to get rid of this message.\r\n\
            Offending ED25519 key in known_hosts:4\r\nHost key for box has changed and you have requested strict checking.\r\nHost key verification failed.\r\n");
        for text in [said.clone(), last(&said)] {
            let f = explain("box", &NoHello::Ended, Some(255), false, text);
            assert!(f.text.contains("is not the one this computer knows") && f.person, "{f:?}");
            assert!(f.detail.lines().count() == 8 && f.detail.ends_with("Host key verification failed."), "{f:?}");
        }
    }

    #[test]
    fn ssh_words_are_plain_text_and_short() {
        assert_eq!(plain(b"a\x1b[31mb\r\n\n  c\x07 \n"), "a[31mb\nc");
        assert_eq!(last(&(0..20).map(|i| format!("{i}\n")).collect::<String>()), (12..20).map(|i| i.to_string()).collect::<Vec<_>>().join("\n"));
    }

    /// Any process may start.
    fn any(start: Start<'_>) -> io::Result<Option<Arc<Ssh>>> {
        start().map(Some)
    }

    #[test]
    fn an_ssh_beside_the_program_or_in_the_current_folder_is_not_started() {
        let at = std::env::temp_dir().join(format!("ccbridge-window-path-{}", std::process::id()));
        let [beside, here, good, none] = ["beside", "here", "good", "none"].map(|n| at.join(n));
        for d in [&beside, &here, &good, &none] {
            std::fs::create_dir_all(d).unwrap();
        }
        for d in [&beside, &here, &good] {
            std::fs::write(d.join("ssh.exe"), "").unwrap();
        }
        let find = |dirs: &[PathBuf]| in_path(&std::env::join_paths(dirs).unwrap(), "ssh.exe", &[&beside, &here]);
        let other = none.join("..").join("beside"); // the same folder, written in another way
        let bad = [PathBuf::new(), ".".into(), "beside".into(), beside.clone(), here.clone(), other, none.clone(), at.join("not there")];
        assert_eq!(find(&bad), None);
        assert_eq!(find(&[&bad[..], &[good.clone()]].concat()), Some(good.join("ssh.exe")));
        std::fs::remove_dir_all(&at).unwrap();
    }

    #[test]
    fn no_ssh_program() {
        let f = connect(Command::new("ccbridge-no-such-program"), "box", HELLO_S, &any).err().unwrap();
        assert!(f.person && f.text.contains("no ssh program"), "{f:?}");
    }

    #[cfg(unix)]
    mod with_a_shell {
        use super::*;

        fn sh(script: &str) -> Command {
            let mut c = Command::new("sh");
            c.args(["-c", script]);
            c
        }
        const HELLO: &str = r#"printf '\000\000\000\000\000\000\000\000\036{"v": 1, "login": "secret-1"}\n'"#;

        #[test]
        fn a_hello_makes_a_line_and_its_end_ends_the_process() {
            let (line, login, ssh) = connect(sh(&format!("{HELLO}; cat > /dev/null")), "box", HELLO_S, &any).unwrap();
            assert_eq!(login, "secret-1");
            line.stop("closed");
            line.wait();
            let t = Instant::now();
            ssh.finish();
            assert!(ssh.child.lock().unwrap().try_wait().unwrap().is_some() && t.elapsed() < GOODBYE);
        }

        #[test]
        fn a_process_that_does_not_end_is_killed() {
            let (line, _, ssh) = connect(sh(&format!("{HELLO}; exec sleep 60")), "box", HELLO_S, &any).unwrap();
            line.stop("closed");
            ssh.finish();
            assert!(ssh.child.lock().unwrap().try_wait().unwrap().is_some());
        }

        #[test]
        fn a_silent_or_unwanted_process_is_killed() {
            let t = Instant::now();
            let f = connect(sh("exec sleep 60"), "box", Duration::from_millis(200), &any).err().unwrap();
            assert!(f.text.contains("no answer in time"), "{f:?}");
            assert!(connect(sh("exec sleep 60"), "box", HELLO_S, &|_| Ok(None)).is_err());
            assert!(t.elapsed() < Duration::from_secs(10));
        }

        #[test]
        fn a_silent_first_try_is_made_once_more() {
            let starts = std::cell::Cell::new(0);
            let short = Some(Duration::from_millis(300));
            let go = |first: &str, silent| {
                starts.set(0);
                let make = || {
                    starts.set(starts.get() + 1);
                    sh(if starts.get() == 1 { first } else { "echo no ccbridge board runs here >&2; exit 1" })
                };
                (twice(&make, "box", silent, HELLO_S, &any).err().unwrap().text, starts.get())
            };
            let (text, n) = go("exec sleep 60", short);
            assert!(n == 2 && text.contains("no board runs there"), "{n} {text}");
            let (text, n) = go("echo ccbridge: not found >&2; exec sleep 60", short); // it said why: once is enough
            assert!(n == 1 && text.contains("no ccbridge command"), "{n} {text}");
            assert_eq!(go("exit 3", short).1, 1);
        }

        #[test]
        fn a_failure_never_tells_the_login() {
            let f = connect(sh(r#"printf '\000\000\000\000\000\000\000\000\036{"v": 9, "login": "secret-1"}\n'"#), "box", HELLO_S, &any).err().unwrap();
            assert!(f.text.contains("version 9") && !format!("{f:?}").contains("secret-1"), "{f:?}");
            let f = connect(sh("echo Welcome to this machine; echo secret-1"), "box", HELLO_S, &any).err().unwrap();
            assert!(f.text.contains("something else") && !format!("{f:?}").contains("secret-1"), "{f:?}");
        }
    }
}
