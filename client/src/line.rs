//! The client's end of `ccbridge app dial` (docs/design/APP-ONLY.md, section 6): many streams over one pair of pipes. No socket is
//! opened here. One thread reads, one writes, one watches the time limits; the reader never blocks.
use std::collections::{HashMap, VecDeque};
use std::io::{Read, Write};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

pub const VERSION: u64 = 1;
const HELLO_MAX: usize = 65536;

pub(crate) const HELLO: u8 = 0;
pub(crate) const OPEN: u8 = 1;
pub(crate) const DATA: u8 = 2;
pub(crate) const END: u8 = 3;
pub(crate) const CREDIT: u8 = 4;
pub(crate) const RESET: u8 = 5;
pub(crate) const CHUNK: usize = 16384;
pub(crate) const WINDOW: usize = 262144;
pub(crate) const STREAMS: usize = 256;

/// What a stream's owner hears, on the reader's thread. `data` -> true: taken, the credit goes back at once.
pub trait Sink: Send {
    fn data(&mut self, line: &Line, id: u32, data: &[u8]) -> bool;
    fn end(&mut self, line: &Line, id: u32);
    /// Its time limit is over; `end` does not come any more.
    fn late(&mut self) {}
}

/// Why there is no line, before the first frame of the board.
#[derive(Debug, PartialEq)]
pub enum NoHello {
    Ended,
    Noise,
    Version(String),
}

struct Stream {
    credit: usize,  // what we may still send
    room: usize,    // what the other side may still send
    until: Option<Instant>,
    pend: VecDeque<Vec<u8>>,
    ended: bool,    // our side: no more input is taken
    sent_end: bool,
    got_end: bool,
}

#[derive(Default)]
struct State {
    streams: HashMap<u32, Stream>,
    sinks: HashMap<u32, Arc<Mutex<Box<dyn Sink>>>>,
    last: u32,
    control: VecDeque<Vec<u8>>,
    turn: VecDeque<u32>,
    down: Option<String>,
}

#[derive(Clone)]
pub struct Line(Arc<Inner>);
struct Inner {
    state: Mutex<State>,
    work: Condvar,
}

pub(crate) fn frame(id: u32, kind: u8, n: usize, data: &[u8]) -> Vec<u8> {
    let mut f = Vec::with_capacity(9 + data.len());
    f.extend_from_slice(&id.to_be_bytes());
    f.push(kind);
    f.extend_from_slice(&(n as u32).to_be_bytes());
    f.extend_from_slice(data);
    f
}

const DOWN: &str = "the line to the other machine is down";
const MALFORMED: &str = "the other machine sent a malformed frame";

pub(crate) fn read_frame(r: &mut impl Read) -> Result<(u32, u8, usize, Vec<u8>), String> {
    let mut h = [0u8; 9];
    r.read_exact(&mut h).map_err(|_| DOWN.to_string())?;
    let id = u32::from_be_bytes([h[0], h[1], h[2], h[3]]);
    let n = u32::from_be_bytes([h[5], h[6], h[7], h[8]]) as usize;
    let most = match h[4] {
        HELLO => HELLO_MAX,
        DATA => CHUNK,
        CREDIT => WINDOW,
        OPEN | END | RESET => 0,
        _ => return Err(MALFORMED.into()),
    };
    if n > most {
        return Err(MALFORMED.into());
    }
    let mut data = vec![0u8; if h[4] == DATA || h[4] == HELLO { n } else { 0 }];
    r.read_exact(&mut data).map_err(|_| DOWN.to_string())?;
    Ok((id, h[4], n, data))
}

/// The board's first frame -> the login. The login stays in this program: no error here carries what came.
pub fn hello(r: &mut impl Read) -> Result<String, NoHello> {
    let (id, kind, _, data) = read_frame(r).map_err(|e| if e == DOWN { NoHello::Ended } else { NoHello::Noise })?;
    if kind != HELLO || id != 0 {
        return Err(NoHello::Noise);
    }
    let doc: serde_json::Value = serde_json::from_slice(&data).map_err(|_| NoHello::Noise)?;
    match doc["v"].as_u64() {
        Some(VERSION) => doc["login"].as_str().filter(|s| !s.is_empty() && s.bytes().all(|c| c.is_ascii_graphic())).map(String::from).ok_or(NoHello::Noise),
        Some(v) => Err(NoHello::Version(v.to_string())),
        None => Err(NoHello::Noise),
    }
}

impl Line {
    /// The streams over two pipes whose hello was read. The line ends when either pipe does.
    pub fn over(out: impl Read + Send + 'static, mut inp: impl Write + Send + 'static) -> Line {
        let line = Line(Arc::new(Inner { state: Mutex::default(), work: Condvar::new() }));
        let (reader, writer, clock) = (line.clone(), line.clone(), line.clone());
        std::thread::spawn(move || {
            let mut out = std::io::BufReader::with_capacity(65536, out);
            let why = loop {
                match read_frame(&mut out).and_then(|(id, kind, n, data)| reader.take(id, kind, n, &data)) {
                    Ok(()) => {}
                    Err(e) => break e,
                }
            };
            reader.stop(&why);
        });
        std::thread::spawn(move || {
            while let Some(bytes) = writer.next() {
                if inp.write_all(&bytes).and_then(|_| inp.flush()).is_err() {
                    break;
                }
            }
            writer.stop(DOWN); // dropping `inp` ends the other side
        });
        std::thread::spawn(move || clock.watch());
        line
    }

    /// Ends the streams whose time limit is over.
    fn watch(&self) {
        let mut st = self.0.state.lock().unwrap();
        while st.down.is_none() {
            let now = Instant::now();
            let late: Vec<u32> = st.streams.iter().filter(|(_, s)| s.until.is_some_and(|t| t <= now)).map(|(id, _)| *id).collect();
            let mut sinks = Vec::new();
            for id in late {
                st.streams.remove(&id);
                sinks.extend(st.sinks.remove(&id));
                st.control.push_back(frame(id, RESET, 0, &[]));
            }
            if !sinks.is_empty() {
                self.0.work.notify_all();
                drop(st);
                for s in sinks {
                    s.lock().unwrap().late();
                }
                st = self.0.state.lock().unwrap();
                continue;
            }
            let next = st.streams.values().filter_map(|s| s.until).min().map_or(Duration::from_secs(1), |t| t.saturating_duration_since(now));
            st = self.0.work.wait_timeout(st, next.min(Duration::from_secs(1))).unwrap().0;
        }
    }

    /// Waits until the line is down.
    pub fn wait(&self) {
        let st = self.0.state.lock().unwrap();
        drop(self.0.work.wait_while(st, |s| s.down.is_none()).unwrap());
    }

    /// Bytes of a stream that still wait to be sent.
    pub fn waiting(&self, id: u32) -> usize {
        self.0.state.lock().unwrap().streams.get(&id).map_or(0, |s| s.pend.iter().map(Vec::len).sum())
    }

    pub fn stop(&self, why: &str) {
        let sinks: Vec<_> = {
            let mut st = self.0.state.lock().unwrap();
            if st.down.is_some() {
                return;
            }
            st.down = Some(why.to_string());
            st.streams.clear();
            self.0.work.notify_all();
            st.sinks.drain().collect()
        };
        for (id, s) in sinks {
            s.lock().unwrap().end(self, id);
        }
    }

    /// The writer's next bytes: all control frames, then one chunk of one stream.
    fn next(&self) -> Option<Vec<u8>> {
        let mut st = self.0.state.lock().unwrap();
        loop {
            if st.down.is_some() {
                return None;
            }
            let mut out: Vec<u8> = Vec::new();
            for f in st.control.drain(..) {
                out.extend_from_slice(&f);
            }
            if let Some(id) = st.turn.pop_front() {
                let mut again = false;
                let mut over = false;
                if let Some(s) = st.streams.get_mut(&id) {
                    if let Some(mut b) = s.pend.pop_front() {
                        let n = b.len().min(CHUNK).min(s.credit);
                        s.credit -= n;
                        if n > 0 {
                            out.extend_from_slice(&frame(id, DATA, n, &b[..n]));
                        }
                        if n < b.len() {
                            b.drain(..n);
                            s.pend.push_front(b);
                        }
                        again = !s.pend.is_empty() && s.credit > 0;
                    }
                    if s.pend.is_empty() && s.ended && !s.sent_end {
                        s.sent_end = true;
                        out.extend_from_slice(&frame(id, END, 0, &[]));
                        over = s.got_end;
                    }
                }
                if over {
                    st.streams.remove(&id);
                    st.sinks.remove(&id);
                }
                if again {
                    st.turn.push_back(id);
                }
            }
            if !out.is_empty() {
                return Some(out);
            }
            if st.turn.is_empty() {
                st = self.0.work.wait(st).unwrap();
            }
        }
    }

    pub fn open(&self, sink: Box<dyn Sink>, limit: Option<Duration>) -> Result<u32, String> {
        let mut st = self.0.state.lock().unwrap();
        if let Some(why) = &st.down {
            return Err(why.clone());
        }
        if st.streams.len() >= STREAMS {
            return Err("too many streams to the other machine".into());
        }
        st.last += 1;
        let id = st.last;
        st.streams.insert(id, Stream { credit: WINDOW, room: WINDOW, until: limit.map(|t| Instant::now() + t), pend: VecDeque::new(), ended: false, sent_end: false, got_end: false });
        st.sinks.insert(id, Arc::new(Mutex::new(sink)));
        st.control.push_back(frame(id, OPEN, 0, &[]));
        self.0.work.notify_all();
        Ok(id)
    }

    fn queue(&self, id: u32, data: Option<Vec<u8>>) {
        let mut st = self.0.state.lock().unwrap();
        let Some(s) = st.streams.get_mut(&id) else { return };
        if s.ended {
            return;
        }
        match data {
            Some(d) if d.is_empty() => return,
            Some(d) => s.pend.push_back(d),
            None => s.ended = true,
        }
        if !st.turn.contains(&id) {
            st.turn.push_back(id);
        }
        self.0.work.notify_all();
    }
    pub fn write(&self, id: u32, data: Vec<u8>) {
        self.queue(id, Some(data))
    }
    pub fn end(&self, id: u32) {
        self.queue(id, None)
    }
    /// Ends a stream at once, both ways. Its sink hears nothing more, so the sink itself may call this.
    pub fn cancel(&self, id: u32) {
        let mut st = self.0.state.lock().unwrap();
        if st.streams.remove(&id).is_some() {
            st.sinks.remove(&id);
            st.control.push_back(frame(id, RESET, 0, &[]));
            self.0.work.notify_all();
        }
    }
    /// `n` bytes of the stream were taken: credit for the other side.
    pub fn took(&self, id: u32, n: usize) {
        let mut st = self.0.state.lock().unwrap();
        let Some(s) = st.streams.get_mut(&id) else { return };
        if n > 0 {
            s.room += n;
            st.control.push_back(frame(id, CREDIT, n, &[]));
            self.0.work.notify_all();
        }
    }

    /// One frame of the other side. Err: it breaks the protocol, the line ends.
    fn take(&self, id: u32, kind: u8, n: usize, data: &[u8]) -> Result<(), String> {
        let sink = {
            let mut st = self.0.state.lock().unwrap();
            if kind == HELLO || kind == OPEN || id == 0 || id > st.last {
                return Err(MALFORMED.into());
            }
            // over here: the other side did not know yet
            let Some(s) = st.streams.get_mut(&id) else { return Ok(()) };
            if kind == CREDIT {
                s.credit += n;
                if s.credit > WINDOW {
                    return Err(MALFORMED.into());
                }
                if !s.pend.is_empty() && !st.turn.contains(&id) {
                    st.turn.push_back(id);
                    self.0.work.notify_all();
                }
                return Ok(());
            }
            if s.got_end && kind == RESET {
                st.streams.remove(&id); // it took no more of ours after its own end
                return Ok(());
            }
            if s.got_end || n > s.room {
                return Err(MALFORMED.into());
            }
            s.room -= n;
            st.sinks.get(&id).cloned()
        };
        let Some(sink) = sink else { return Ok(()) };
        if kind == DATA {
            if sink.lock().unwrap().data(self, id, data) {
                self.took(id, n);
            }
            return Ok(());
        }
        sink.lock().unwrap().end(self, id);
        self.end(id);
        let mut st = self.0.state.lock().unwrap();
        st.sinks.remove(&id);
        if let Some(s) = st.streams.get_mut(&id) {
            s.got_end = true;
            s.until = None;
            if kind == RESET || s.sent_end {
                st.streams.remove(&id);
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::board::serve;
    use std::sync::mpsc::{channel, Sender};

    #[derive(Debug, PartialEq)]
    enum Got {
        Data(Vec<u8>),
        End,
        Late,
    }
    struct Tell(Sender<Got>, bool);
    impl Sink for Tell {
        fn data(&mut self, _: &Line, _: u32, data: &[u8]) -> bool {
            self.0.send(Got::Data(data.to_vec())).unwrap();
            self.1
        }
        fn end(&mut self, _: &Line, _: u32) {
            self.0.send(Got::End).unwrap();
        }
        fn late(&mut self) {
            self.0.send(Got::Late).unwrap();
        }
    }
    const S: Duration = Duration::from_secs(5);

    /// The same file is held against `boarddial.py` by `tests/test_client_source.py`.
    #[test]
    fn frames_are_those_of_boarddial() {
        let doc: serde_json::Value = serde_json::from_str(include_str!("../tests/frames.json")).unwrap();
        for (name, value) in [("version", VERSION as usize), ("chunk", CHUNK), ("window", WINDOW), ("streams", STREAMS), ("hello_max", HELLO_MAX)] {
            assert_eq!(doc[name], value, "{name}");
        }
        let bytes = |v: &serde_json::Value| -> Vec<u8> {
            let s = v.as_str().unwrap();
            (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap()).collect()
        };
        for f in doc["good"].as_array().unwrap() {
            let (id, kind, n, data) = (f["id"].as_u64().unwrap() as u32, f["type"].as_u64().unwrap() as u8, f["number"].as_u64().unwrap() as usize, bytes(&f["data"]));
            let raw = bytes(&f["frame"]);
            assert_eq!(frame(id, kind, n, &data), raw, "{f}");
            assert_eq!(read_frame(&mut &raw[..]).unwrap(), (id, kind, n, data), "{f}");
        }
        for f in doc["malformed"].as_array().unwrap() {
            assert_eq!(read_frame(&mut &bytes(f)[..]).unwrap_err(), MALFORMED, "{f}");
        }
        for f in doc["hello"].as_array().unwrap() {
            let raw = bytes(&f["frame"]);
            let said = match hello(&mut &raw[..]) {
                Ok(_) => "ok",
                Err(NoHello::Version(_)) => "version",
                Err(NoHello::Noise) => "noise",
                Err(NoHello::Ended) => "ended",
            };
            assert_eq!(said, f["said"], "{f}");
        }
    }

    #[test]
    fn no_more_is_sent_than_the_credit() {
        let (line, board) = serve();
        let (tell, _got) = channel();
        let id = line.open(Box::new(Tell(tell, true)), None).unwrap();
        line.write(id, vec![7; WINDOW + 1000]);
        assert_eq!(board.next().1, OPEN);
        let mut n = 0;
        while n < WINDOW {
            let f = board.next();
            assert!(f.1 == DATA && f.2 <= CHUNK);
            n += f.2;
        }
        assert_eq!(n, WINDOW);
        assert!(board.quiet(Duration::from_millis(100)));
        assert_eq!(line.waiting(id), 1000);
        board.send(id, CREDIT, 600, &[]);
        assert_eq!(board.next().2, 600);
        board.send(id, CREDIT, 5000, &[]);
        assert_eq!(board.next().2, 400);
        line.end(id);
        assert_eq!(board.next().1, END);
    }

    #[test]
    fn a_stream_without_credit_holds_up_no_other() {
        let (line, board) = serve();
        let (tell, _got) = channel();
        let (a, b) = (line.open(Box::new(Tell(tell.clone(), true)), None).unwrap(), line.open(Box::new(Tell(tell, true)), None).unwrap());
        line.write(a, vec![1; WINDOW * 2]);
        line.write(b, vec![2; 10]);
        let mut n = 0;
        while n < WINDOW + 10 {
            let f = board.next();
            n += if f.1 == DATA { f.2 } else { 0 };
        }
        line.write(b, vec![3; 10]);
        let f = board.next();
        assert_eq!((f.0, f.3), (b, vec![3; 10]));
    }

    #[test]
    fn credit_goes_back_only_for_what_was_taken() {
        let (line, board) = serve();
        let (tell, got) = channel();
        let id = line.open(Box::new(Tell(tell, false)), None).unwrap();
        board.next();
        board.data(id, b"abc");
        assert_eq!(got.recv_timeout(S).unwrap(), Got::Data(b"abc".to_vec()));
        assert!(board.quiet(Duration::from_millis(100)));
        line.took(id, 3);
        let f = board.next();
        assert_eq!((f.0, f.1, f.2), (id, CREDIT, 3));
    }

    #[test]
    fn what_came_before_a_reset_is_given() {
        let (line, board) = serve();
        let (tell, got) = channel();
        let id = line.open(Box::new(Tell(tell, true)), None).unwrap();
        board.next();
        board.data(id, b"abc");
        board.send(id, RESET, 0, &[]);
        assert_eq!(got.recv_timeout(S).unwrap(), Got::Data(b"abc".to_vec()));
        assert_eq!(got.recv_timeout(S).unwrap(), Got::End);
        board.data(id, b"late"); // over here, no harm
        board.send(id, END, 0, &[]);
        let (tell, got) = channel();
        let id = line.open(Box::new(Tell(tell, true)), None).unwrap();
        board.send(id, END, 0, &[]);
        board.send(id, RESET, 0, &[]); // the board's end, then: it takes no more
        assert_eq!(got.recv_timeout(S).unwrap(), Got::End);
        assert!(line.open(Box::new(Tell(channel().0, true)), None).is_ok());
    }

    #[test]
    fn a_malformed_frame_ends_the_line_and_every_stream() {
        for bad in [(1, DATA, CHUNK + 1), (1, 9, 0), (7, END, 0), (0, HELLO, 0), (1, CREDIT, 1), (2, OPEN, 0)] {
            let (line, board) = serve();
            let (tell, got) = channel();
            line.open(Box::new(Tell(tell, true)), None).unwrap();
            board.next();
            board.send(bad.0, bad.1, bad.2, &[]);
            assert_eq!(got.recv_timeout(S).unwrap(), Got::End, "{bad:?}");
            line.wait();
            assert!(line.open(Box::new(Tell(channel().0, true)), None).is_err());
        }
    }

    #[test]
    fn a_time_limit_ends_one_stream_only() {
        let (line, board) = serve();
        let ((tell, got), (tell2, got2)) = (channel(), channel());
        let id = line.open(Box::new(Tell(tell, true)), Some(Duration::from_millis(50))).unwrap();
        let other = line.open(Box::new(Tell(tell2, true)), None).unwrap();
        assert_eq!(got.recv_timeout(S).unwrap(), Got::Late);
        assert_eq!([board.next().1, board.next().1], [OPEN, OPEN]);
        let f = board.next();
        assert_eq!((f.0, f.1), (id, RESET));
        board.data(id, b"late");
        board.data(other, b"x");
        assert_eq!(got2.recv_timeout(S).unwrap(), Got::Data(b"x".to_vec()));
        assert!(got.try_recv().is_err());
    }

    #[test]
    fn at_most_so_many_streams() {
        let (line, _board) = serve();
        for _ in 0..STREAMS {
            line.open(Box::new(Tell(channel().0, true)), None).unwrap();
        }
        assert!(line.open(Box::new(Tell(channel().0, true)), None).is_err());
    }
}
