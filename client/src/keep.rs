//! Keeps the line to one host: connects, says why it cannot, connects again by itself when the line breaks. It knows the window
//! only as a `View`, so that all of this is tested without one.
use crate::line::Line;
use crate::panes::Shared;
use crate::ssh::{Failure, Hold, Ssh, Start};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

/// Seconds before each new try, then always the last. A line that held for `HELD` begins at the first again.
const PAUSES: [u64; 6] = [1, 2, 4, 8, 15, 30];
const HELD: Duration = Duration::from_secs(60);

#[derive(Debug, Clone, PartialEq)]
pub enum Phase {
    /// No host yet, or the person wants another one. The text: why the last answer was none.
    Ask(String),
    Connecting,
    Up,
    /// It broke; seconds until the next try, 0: it is trying.
    Broken(u64),
    Failed(Failure),
}

pub trait View: Send + Sync {
    /// The line is up: show the board of this host (or go on showing it).
    fn board(&self, host: &str);
    /// Show the start page, which reads `Keeper::look`.
    fn start(&self);
    /// The line of the board that is shown broke; seconds until the next try, 0: it is trying.
    fn broken(&self, host: &str, seconds: u64);
}

/// Connects to a host: `ssh::dial`, or a test's own.
pub type Connect = Box<dyn Fn(&str, Hold<'_>) -> Result<(Line, String, Arc<Ssh>), Failure> + Send + Sync>;

struct State {
    /// Counts what the person asked for: a thread of an older number has nothing to say any more.
    turn: u64,
    host: String,
    phase: Phase,
    up: Option<(Line, String)>,
}

/// The processes that were started and have not ended yet, each with its turn: at the end of the program none may stay.
#[derive(Default)]
struct Alive {
    closed: bool,
    list: Vec<(u64, Arc<Ssh>)>,
}

pub struct Keeper {
    state: Mutex<State>,
    /// Taken before `state` where both are.
    alive: Mutex<Alive>,
    changed: Condvar,
    connect: Connect,
    panes: Shared,
    view: Box<dyn View>,
    second: Duration,
}

impl Keeper {
    pub fn new(connect: Connect, panes: Shared, view: Box<dyn View>, second: Duration) -> Arc<Keeper> {
        let state = State { turn: 0, host: String::new(), phase: Phase::Ask(String::new()), up: None };
        Arc::new(Keeper { state: Mutex::new(state), alive: Mutex::default(), changed: Condvar::new(), connect, panes, view, second })
    }

    /// -> (host, phase): what the start page shows.
    pub fn look(&self) -> (String, Phase) {
        let st = self.state.lock().unwrap();
        (st.host.clone(), st.phase.clone())
    }

    /// The line and the login, while there is one.
    pub fn up(&self) -> Option<(Line, String)> {
        self.state.lock().unwrap().up.clone()
    }

    /// A new turn: what the one before had is ended. -> (its number, the processes that are to end)
    fn turn(&self, host: Option<String>, phase: Phase) -> (u64, Vec<Arc<Ssh>>) {
        let (turn, line) = {
            let mut st = self.state.lock().unwrap();
            st.turn += 1;
            st.phase = phase;
            if let Some(h) = host {
                st.host = h;
            }
            self.changed.notify_all();
            (st.turn, st.up.take())
        };
        let old: Vec<_> = self.alive.lock().unwrap().list.iter().filter(|(t, _)| *t < turn).map(|(_, ssh)| ssh.clone()).collect();
        match line {
            Some((line, _)) => line.stop("closed"),
            None => old.iter().for_each(|ssh| ssh.kill()), // still connecting, or its line is over
        }
        (turn, old)
    }

    /// Ends these processes; only then they are forgotten.
    fn end(&self, all: &[Arc<Ssh>]) {
        all.iter().for_each(|ssh| ssh.finish());
        self.alive.lock().unwrap().list.retain(|(_, ssh)| !ssh.ended());
    }

    /// Connects to `host` and stays connected. `came`: runs once, when the board has said hello.
    pub fn go(self: &Arc<Self>, host: String, came: impl FnOnce() + Send + 'static) {
        let (turn, old) = self.turn(Some(host.clone()), Phase::Connecting);
        let me = self.clone();
        std::thread::spawn(move || {
            me.end(&old);
            me.run(turn, host, came)
        });
    }

    /// Asks for a host; the line that is there ends.
    pub fn ask(&self, why: &str) {
        let (_, old) = self.turn(None, Phase::Ask(why.into()));
        self.end(&old);
    }

    /// The program ends: no process stays, also none that another thread is starting or ending just now.
    pub fn close(&self) {
        self.alive.lock().unwrap().closed = true;
        self.ask("");
        let rest: Vec<_> = self.alive.lock().unwrap().list.iter().map(|(_, ssh)| ssh.clone()).collect();
        self.end(&rest);
    }

    fn set(&self, turn: u64, phase: Phase) -> bool {
        let mut st = self.state.lock().unwrap();
        if st.turn == turn {
            st.phase = phase;
        }
        st.turn == turn
    }

    fn run(&self, turn: u64, host: String, came: impl FnOnce()) {
        let (mut came, mut tries, mut shown) = (Some(came), 0, false);
        loop {
            let hold = |start: Start<'_>| {
                let mut alive = self.alive.lock().unwrap(); // who ends this turn waits here until the process is known
                if alive.closed || self.state.lock().unwrap().turn != turn {
                    return Ok(None);
                }
                let ssh = start()?;
                alive.list.push((turn, ssh.clone()));
                Ok(Some(ssh))
            };
            match (self.connect)(&host, &hold) {
                Ok((line, login, ssh)) => {
                    {
                        let mut st = self.state.lock().unwrap();
                        if st.turn != turn {
                            drop(st);
                            line.stop("closed");
                            self.end(&[ssh]);
                            return;
                        }
                        self.panes.attach(line.clone(), vec![("X-CCB-Login".into(), login.clone())]);
                        st.up = Some((line.clone(), login));
                        st.phase = Phase::Up;
                    }
                    if let Some(f) = came.take() {
                        f()
                    }
                    self.view.board(&host);
                    shown = true;
                    let since = Instant::now();
                    line.wait();
                    {
                        let mut st = self.state.lock().unwrap();
                        if st.turn != turn {
                            return; // the new turn ends the process
                        }
                        st.up = None;
                        st.phase = Phase::Broken(0);
                    }
                    self.view.broken(&host, 0);
                    self.end(&[ssh]);
                    if since.elapsed() >= HELD {
                        tries = 0;
                    }
                }
                Err(f) => {
                    self.end(&[]); // its process has ended
                    if !shown || f.person {
                        if self.set(turn, Phase::Failed(f)) {
                            self.view.start();
                        }
                        return;
                    }
                }
            }
            for left in (1..=PAUSES[tries.min(PAUSES.len() - 1)]).rev() {
                if !self.set(turn, Phase::Broken(left)) {
                    return;
                }
                self.view.broken(&host, left);
                let st = self.state.lock().unwrap();
                drop(self.changed.wait_timeout_while(st, self.second, |s| s.turn == turn).unwrap());
            }
            tries += 1;
            if !self.set(turn, Phase::Broken(0)) {
                return;
            }
            self.view.broken(&host, 0);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::board::{serve, Board};
    use crate::web::{request, Trouble};
    use std::sync::mpsc::{channel, Receiver, Sender};

    #[derive(Debug, PartialEq)]
    enum Said {
        Board(String),
        Start,
        Broken(u64),
    }
    struct Page(Mutex<Sender<Said>>);
    impl View for Page {
        fn board(&self, host: &str) {
            self.0.lock().unwrap().send(Said::Board(host.into())).unwrap();
        }
        fn start(&self) {
            self.0.lock().unwrap().send(Said::Start).unwrap();
        }
        fn broken(&self, _: &str, seconds: u64) {
            self.0.lock().unwrap().send(Said::Broken(seconds)).unwrap();
        }
    }
    type Script = Vec<Result<(), Failure>>;

    /// A keeper whose connections follow `script`; after it every connection comes. -> (it, what the window heard, the boards)
    fn keeper(script: Script) -> (Arc<Keeper>, Receiver<Said>, Receiver<Board>) {
        keeper_of(script, Ssh::idle)
    }
    /// The same with processes of the test's own.
    fn keeper_of(script: Script, make: impl Fn() -> Arc<Ssh> + Send + Sync + 'static) -> (Arc<Keeper>, Receiver<Said>, Receiver<Board>) {
        let ((tell, heard), (give, boards)) = (channel(), channel());
        let (script, give) = (Mutex::new(script.into_iter()), Mutex::new(give));
        let connect: Connect = Box::new(move |_, hold| {
            script.lock().unwrap().next().unwrap_or(Ok(()))?;
            let ssh = hold(&mut || Ok(make())).unwrap().ok_or_else(|| fail(false).unwrap_err())?;
            let (line, board) = serve();
            give.lock().unwrap().send(board).unwrap();
            Ok((line, "secret-1".into(), ssh))
        });
        let panes = Shared::new(Box::new(|_, _| {}));
        (Keeper::new(connect, panes, Box::new(Page(Mutex::new(tell))), Duration::from_millis(3)), heard, boards)
    }
    fn next(heard: &Receiver<Said>) -> Said {
        heard.recv_timeout(Duration::from_secs(5)).unwrap()
    }
    fn fail(person: bool) -> Result<(), Failure> {
        Err(Failure { text: "no".into(), detail: String::new(), person })
    }

    #[test]
    fn a_first_failure_is_shown_and_not_tried_again() {
        let (k, heard, _boards) = keeper(vec![fail(false)]);
        k.go("box".into(), || panic!("nobody said hello"));
        assert_eq!(next(&heard), Said::Start);
        assert!(matches!(k.look(), (h, Phase::Failed(_)) if h == "box"));
        k.go("box".into(), || {}); // "Try again"
        assert_eq!(next(&heard), Said::Board("box".into()));
        k.close();
    }

    #[test]
    fn a_broken_line_comes_again_with_growing_pauses() {
        let (k, heard, boards) = keeper(vec![Ok(()), fail(false), fail(false), Ok(())]);
        k.go("box".into(), || {});
        assert_eq!(next(&heard), Said::Board("box".into()));
        drop(boards.recv().unwrap()); // the other side ends
        let mut said = Vec::new();
        loop {
            match next(&heard) {
                Said::Broken(n) => said.push(n),
                other => break assert_eq!(other, Said::Board("box".into())),
            }
        }
        assert_eq!(said, [0, 1, 0, 2, 1, 0, 4, 3, 2, 1, 0]);
        assert_eq!(k.look().1, Phase::Up);
        k.close();
    }

    #[test]
    fn what_a_person_has_to_do_stops_the_tries() {
        let (k, heard, boards) = keeper(vec![Ok(()), fail(true)]);
        k.go("box".into(), || {});
        next(&heard);
        drop(boards.recv().unwrap());
        while next(&heard) != Said::Start {}
        assert!(matches!(k.look().1, Phase::Failed(_)));
        assert!(k.up().is_none());
    }

    #[test]
    fn a_lost_action_is_not_sent_again() {
        let (k, heard, boards) = keeper(vec![]);
        k.go("box".into(), || {});
        next(&heard);
        let first = boards.recv().unwrap();
        let (tell, end) = channel();
        let (line, _) = k.up().unwrap();
        request(&line, "POST /api/x", vec![], b"{}".to_vec(), None, Box::new(move |r| tell.send(r.err()).unwrap()));
        assert!(first.head().starts_with("POST /api/x HTTP/1.1\r\n"));
        drop(first); // it has read the action and ends before it answers
        assert_eq!(end.recv_timeout(Duration::from_secs(5)).unwrap(), Some(Trouble::Lost));
        while !matches!(next(&heard), Said::Board(_)) {}
        let second = boards.recv().unwrap();
        assert!(second.quiet(Duration::from_millis(100)), "something was sent again");
        let (tell, end) = channel();
        request(&line, "POST /api/y", vec![], vec![], None, Box::new(move |r| tell.send(r.err()).unwrap()));
        assert!(matches!(end.recv().unwrap(), Some(Trouble::NotSent(_))));
        k.close();
    }

    #[test]
    fn another_host_ends_the_first_line() {
        let (k, heard, boards) = keeper(vec![]);
        k.go("box".into(), || {});
        assert_eq!(next(&heard), Said::Board("box".into()));
        let first = boards.recv().unwrap();
        k.go("other".into(), || {});
        assert_eq!(next(&heard), Said::Board("other".into()));
        assert!(first.ended(Duration::from_secs(5)));
        k.ask("");
        assert_eq!(k.look(), ("other".into(), Phase::Ask(String::new())));
        assert!(k.up().is_none());
        assert!(heard.recv_timeout(Duration::from_millis(100)).is_err(), "an old thread still speaks");
    }

    /// Closing leaves no process, whatever the other threads are at.
    #[cfg(unix)]
    mod closing {
        use super::*;
        use std::process::Command;

        type All = Arc<Mutex<Vec<Arc<Ssh>>>>;

        /// Processes that do not end by themselves, each `slow` to start. -> (what starts one, all that were started)
        fn stubborn(slow: Duration) -> (impl Fn() -> Arc<Ssh> + Send + Sync + 'static, All) {
            let all = All::default();
            let to = all.clone();
            let make = move || {
                std::thread::sleep(slow);
                let mut c = Command::new("sleep");
                c.arg("60");
                let ssh = Ssh::of(c);
                to.lock().unwrap().push(ssh.clone());
                ssh
            };
            (make, all)
        }
        fn none_left(all: &All, started: usize) {
            let all = all.lock().unwrap();
            assert_eq!(all.len(), started);
            assert!(all.iter().all(|ssh| ssh.ended()), "a process stays");
        }

        #[test]
        fn just_after_the_line_broke() {
            let (make, all) = stubborn(Duration::ZERO);
            let (k, heard, boards) = keeper_of(vec![], make);
            k.go("box".into(), || {});
            next(&heard);
            drop(boards.recv().unwrap());
            assert_eq!(next(&heard), Said::Broken(0)); // now its thread waits for the process, 1.5 s
            k.close();
            none_left(&all, 1);
        }

        #[test]
        fn while_the_process_starts() {
            let (make, all) = stubborn(Duration::from_millis(400));
            let (k, _heard, _boards) = keeper_of(vec![], make);
            k.go("box".into(), || {});
            std::thread::sleep(Duration::from_millis(100));
            k.close();
            none_left(&all, 1);
        }

        #[test]
        fn while_the_host_before_still_ends() {
            let (make, all) = stubborn(Duration::ZERO);
            let (k, heard, _boards) = keeper_of(vec![], make);
            k.go("box".into(), || {});
            next(&heard);
            k.go("other".into(), || {}); // its thread waits for the first process
            k.close();
            none_left(&all, 1);
            k.go("box".into(), || {}); // too late: nothing starts any more
            std::thread::sleep(Duration::from_millis(200));
            none_left(&all, 1);
        }
    }
}
