//! Calls into the page. ONE thread makes them all, in the order the panes gave them: the window runs a call from its own thread at
//! once, before those of other threads that still wait for it, and a pane's bytes would change places (measured: 20 MB came whole
//! but in the wrong order).
use std::sync::mpsc;

/// Runs once: when the page has answered, or when it is dropped because the call failed or the window is gone. So a call always
/// gives its place in the queue back.
pub struct Done(Option<Box<dyn FnOnce() + Send>>);
impl Done {
    pub fn new(f: impl FnOnce() + Send + 'static) -> Done {
        Done(Some(Box::new(f)))
    }
}
impl Drop for Done {
    fn drop(&mut self) {
        if let Some(f) = self.0.take() {
            f()
        }
    }
}

/// `eval(script, done)` starts the script in the page; it drops `done` once that has run or cannot run.
pub fn caller(eval: impl Fn(String, Done) + Send + 'static) -> impl Fn(String, Done) + Send + Clone {
    let (give, calls) = mpsc::channel::<(String, Done)>();
    std::thread::spawn(move || {
        for (script, done) in calls {
            eval(script, done);
        }
    });
    move |script, done| {
        if let Err(back) = give.send((script, done)) {
            std::thread::spawn(move || drop(back)); // not here: the caller holds the lock that `done` takes
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Arc, Mutex};
    use std::time::Duration;

    #[test]
    fn calls_run_on_one_thread_in_order() {
        let ran = Arc::new(Mutex::new(Vec::new()));
        let seen = ran.clone();
        let (end, ended) = mpsc::channel();
        let give = caller(move |s, _done| seen.lock().unwrap().push((s, std::thread::current().id())));
        for i in 0..500 {
            let (g, i) = (give.clone(), i.to_string());
            std::thread::spawn(move || g(i, Done::new(|| {}))).join().unwrap(); // each from another thread
        }
        give(String::new(), Done::new(move || end.send(()).unwrap()));
        ended.recv_timeout(Duration::from_secs(5)).unwrap();
        let ran = ran.lock().unwrap();
        assert_eq!(ran.iter().take(500).map(|r| r.0.clone()).collect::<Vec<_>>(), (0..500).map(|i| i.to_string()).collect::<Vec<_>>());
        assert!(ran.iter().all(|r| r.1 == ran[0].1));
    }

    #[test]
    fn a_call_that_never_ran_is_done_once() {
        let n = Arc::new(Mutex::new(0));
        let m = n.clone();
        drop(Done::new(move || *m.lock().unwrap() += 1));
        assert_eq!(*n.lock().unwrap(), 1);
    }
}
