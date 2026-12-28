//! The panes of the page (docs/design/APP-ONLY.md, sections 4 and 5): messages in, calls of `deliver` out. The rules and limits are
//! those of `ccbridge/deskapp_panes.py`. Everything runs under one lock; `call` only hands the script to the thread of `calls.rs`.
//! They outlive a line: when it breaks, the page hears that its panes closed (1006) and opens them again over the next one.
use crate::calls::Done;
use crate::line::Line;
use crate::web::{websocket, ws_frame, Event, Headers};
use base64::{engine::general_purpose::STANDARD, Engine};
use serde_json::{json, Value};
use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex};

const CALLS: usize = 2;
const FIRST: usize = 512 * 1024;
const CALLS_FIRST: usize = 16;
const SIZE: usize = 256 * 1024;
const UNREAD: usize = 32 * 1024 * 1024;
const STREAMS: usize = 64;
const MESSAGE: usize = 1024 * 1024;
const INPUT: usize = 4 * 1024 * 1024;

enum Out {
    Bytes(Vec<u8>),
    Text(String),
    Other(&'static str, Value),
}

struct Pane {
    out: VecDeque<Out>,
    size: usize,
    given: usize,
    held: bool,
    /// Its close is in `out`: nothing comes after it.
    closed: bool,
    ws: Option<Socket>,
}

/// A pane's stream, on the line it was opened on.
struct Socket {
    line: Line,
    id: u32,
    owed: Arc<Mutex<usize>>,
}

impl Socket {
    fn goodbye(self) {
        self.line.write(self.id, ws_frame(8, &[3, 232]));
        self.line.end(self.id);
    }
}

/// call(list, done): `ccbTransport.deliver(list)` in the page, then done()
pub type Call = Box<dyn Fn(String, Done) + Send>;

pub struct Panes {
    line: Option<(Line, Headers)>,
    call: Call,
    streams: HashMap<String, Pane>,
    flying: usize,
    page: u64,
}
#[derive(Clone)]
pub struct Shared(Arc<Mutex<Panes>>);

fn good_id(id: &str) -> bool {
    id.split_once('-').is_some_and(|(a, b)| {
        (8..=32).contains(&a.len())
            && a.bytes().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit())
            && (1..=9).contains(&b.len())
            && b.bytes().all(|c| c.is_ascii_digit())
    })
}

/// JavaScript's encodeURIComponent
fn quote(s: &str) -> String {
    s.bytes().map(|c| if c.is_ascii_alphanumeric() || b"-_.!~*'()".contains(&c) { (c as char).to_string() } else { format!("%{c:02X}") }).collect()
}

impl Shared {
    pub fn new(call: Call) -> Shared {
        Shared(Arc::new(Mutex::new(Panes { line: None, call, streams: HashMap::new(), flying: 0, page: 0 })))
    }

    /// From now on panes open over this line. Those of the line before have ended with it.
    pub fn attach(&self, line: Line, headers: Headers) {
        self.0.lock().unwrap().line = Some((line, headers));
    }

    /// Now and then, less than the 75 s after which the board gives up a silent client: a pong for every pane. A pane whose output
    /// the page does not take reads no ping.
    pub fn pong(&self) {
        for ws in self.0.lock().unwrap().streams.values().filter_map(|p| p.ws.as_ref()) {
            ws.line.write(ws.id, ws_frame(10, &[]));
        }
    }

    pub fn message(&self, text: &str) {
        let Ok(m) = serde_json::from_str::<Value>(text) else { return };
        let Some(id) = m["id"].as_str().filter(|id| good_id(id)) else { return };
        let mut g = self.0.lock().unwrap();
        let known = g.streams.contains_key(id);
        match m["op"].as_str().unwrap_or("") {
            "open" if !known => self.open(&mut g, id, &m["repo"], &m["pane"]),
            "send" => {
                if let (Some(p), Some(d)) = (g.streams.get_mut(id), m["data"].as_str()) {
                    let Some(ws) = p.ws.as_ref() else { return };
                    if d.len() <= MESSAGE && ws.line.waiting(ws.id) + d.len() <= INPUT {
                        ws.line.write(ws.id, ws_frame(1, d.as_bytes()));
                    } else {
                        p.close(1009, "too much input".into());
                        self.flush(&mut g);
                    }
                }
            }
            op @ ("hold" | "go") if known => {
                g.streams.get_mut(id).unwrap().held = op == "hold";
                self.flush(&mut g);
            }
            "close" => g.drop_pane(id),
            _ => {}
        }
    }

    fn open(&self, g: &mut Panes, id: &str, repo: &Value, pane: &Value) {
        let Some(repo) = repo.as_str() else { return };
        let pane = match pane {
            Value::String(s) => s.clone(),
            Value::Number(n) => n.to_string(),
            _ => return,
        };
        let full = g.streams.values().filter(|p| !p.closed).count() >= STREAMS;
        let mut p = Pane { out: VecDeque::new(), size: 0, given: 0, held: false, closed: false, ws: None };
        if full {
            p.close(1013, "too many panes are open".into());
        } else if let Some((line, headers)) = &g.line {
            let (me, name, page) = (self.clone(), id.to_string(), g.page);
            let path = format!("/api/term/ws?repo={}&pane={}", quote(repo), quote(&pane));
            // called on the line's reader thread; while this function holds the lock it waits
            match websocket(line, &path, headers.clone(), Box::new(move |e| me.event(&name, page, e))) {
                Ok((sid, owed)) => p.ws = Some(Socket { line: line.clone(), id: sid, owed }),
                Err(e) => p.close(1006, e),
            }
        } else {
            p.close(1006, "no connection".into());
        }
        g.streams.insert(id.to_string(), p);
        self.flush(g);
    }

    /// -> false: the page has too much unread
    fn event(&self, id: &str, page: u64, e: Event) -> bool {
        let mut g = self.0.lock().unwrap();
        if g.page != page {
            return true;
        }
        let Some(p) = g.streams.get_mut(id).filter(|p| !p.closed) else { return true };
        match e {
            Event::Open => p.out.push_back(Out::Other("o", "".into())),
            Event::Text(t) => {
                p.size += t.len();
                p.out.push_back(Out::Text(t));
            }
            Event::Bytes(b) => {
                p.size += b.len();
                p.out.push_back(Out::Bytes(b));
            }
            Event::Close(code, reason) => p.close(code, reason),
        }
        self.flush(&mut g);
        g.streams.get(id).is_none_or(|p| p.size <= UNREAD)
    }

    /// A new page: nothing of the old one goes on.
    pub fn reset(&self) {
        let mut g = self.0.lock().unwrap();
        g.page += 1;
        g.flying = 0;
        for id in g.streams.keys().cloned().collect::<Vec<_>>() {
            g.drop_pane(&id);
        }
    }

    fn flush(&self, g: &mut Panes) {
        loop {
            let young = g.flying >= CALLS;
            let mut ready: Vec<(usize, String)> = g.streams.iter()
                .filter(|(_, p)| !p.out.is_empty() && !p.held && (!young || (g.flying < CALLS_FIRST && p.given < FIRST)))
                .map(|(id, p)| (p.size, id.clone())).collect();
            if ready.is_empty() {
                return;
            }
            ready.sort();
            let (mut list, mut left, n) = (Vec::new(), SIZE, ready.len());
            for (i, (_, id)) in ready.iter().enumerate() {
                let share = (left / (n - i)).max(1);
                let given = g.streams[id].given;
                left = left.saturating_sub(g.take(id, if young { share.min(FIRST - given) } else { share }, &mut list));
            }
            g.flying += 1;
            let (me, page) = (self.clone(), g.page);
            (g.call)(Value::Array(list).to_string(), Done::new(move || {
                let mut g = me.0.lock().unwrap();
                if g.page == page {
                    g.flying -= 1;
                    me.flush(&mut g);
                }
            }));
        }
    }
}

impl Pane {
    /// The last that the page hears of it. What came before is still given.
    fn close(&mut self, code: u16, reason: String) {
        self.closed = true;
        self.out.push_back(Out::Other("c", json!({"code": code, "reason": reason})));
        if let Some(ws) = self.ws.take() {
            ws.goodbye();
        }
    }
}

impl Panes {
    fn drop_pane(&mut self, id: &str) {
        if let Some(ws) = self.streams.remove(id).and_then(|p| p.ws) {
            ws.goodbye();
        }
    }

    /// At most `room` bytes of one pane as entries of a call; waiting pieces are joined. A text is never cut: one alone may be longer.
    fn take(&mut self, id: &str, room: usize, list: &mut Vec<Value>) -> usize {
        let Some(p) = self.streams.get_mut(id) else { return 0 };
        let (mut used, mut bytes, mut closed) = (0, Vec::new(), false);
        let join = |bytes: &mut Vec<u8>, list: &mut Vec<Value>| {
            if !bytes.is_empty() {
                list.push(json!([id, "b", STANDARD.encode(&*bytes)]));
                bytes.clear();
            }
        };
        while let Some(first) = p.out.pop_front() {
            match first {
                Out::Other(kind, data) => {
                    join(&mut bytes, list);
                    list.push(json!([id, kind, data]));
                    closed |= kind == "c";
                }
                Out::Text(t) if used > 0 && used + t.len() > room => {
                    p.out.push_front(Out::Text(t));
                    break;
                }
                Out::Text(t) => {
                    join(&mut bytes, list);
                    used += t.len();
                    list.push(json!([id, "t", t]));
                }
                Out::Bytes(mut b) => {
                    let n = room.saturating_sub(used).min(b.len());
                    let rest = b.split_off(n);
                    bytes.extend_from_slice(&b);
                    used += n;
                    if !rest.is_empty() {
                        p.out.push_front(Out::Bytes(rest));
                        break;
                    }
                }
            }
        }
        join(&mut bytes, list);
        p.size -= used;
        p.given += used;
        if let (Some(ws), true) = (&p.ws, p.size <= UNREAD) {
            ws.line.took(ws.id, std::mem::take(&mut *ws.owed.lock().unwrap()));
        }
        if closed {
            self.streams.remove(id);
        }
        used
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::board::{serve, Board};
    use crate::line::{CREDIT, DATA, OPEN};
    use std::sync::mpsc::{channel, Receiver};
    use std::time::Duration;

    const S: Duration = Duration::from_secs(5);
    const UP: &[u8] = b"HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: x\r\n\r\n";
    type Calls = Receiver<(String, Done)>;

    fn panes() -> (Shared, Board, Calls) {
        let (give, calls) = channel();
        let shared = Shared::new(Box::new(move |s, d| {
            if let Err(back) = give.send((s, d)) {
                std::thread::spawn(move || drop(back)); // as `calls.rs` does: a test that fails must not hang in its own end
            }
        }));
        let (line, board) = serve();
        shared.attach(line, vec![]);
        (shared, board, calls)
    }
    fn id(n: u32) -> String {
        format!("00112233aabbccdd-{n}")
    }
    fn open(p: &Shared, n: u32) {
        p.message(&json!({"op": "open", "id": id(n), "repo": "a b", "pane": 0}).to_string());
    }
    /// A binary frame of the board, in pieces of a line; credits are waited for.
    fn output(board: &Board, sid: u32, room: &mut usize, bytes: &[u8]) {
        let mut raw = vec![0x82, 0x7f];
        raw.extend((bytes.len() as u64).to_be_bytes());
        raw.extend(bytes);
        for part in raw.chunks(crate::line::CHUNK) {
            while *room < part.len() {
                let f = board.next();
                *room += if f.1 == CREDIT && f.0 == sid { f.2 } else { 0 };
            }
            *room -= part.len();
            board.data(sid, part);
        }
    }

    #[test]
    fn twenty_megabytes_come_whole_and_in_order_with_two_calls_in_flight() {
        let (p, board, calls) = panes();
        open(&p, 1);
        assert_eq!(board.next().1, OPEN);
        assert!(String::from_utf8(board.next().3).unwrap().starts_with("GET /api/term/ws?repo=a%20b&pane=0 HTTP/1.1\r\n"));
        let sent: Vec<u8> = (0..20_000_000u32).map(|i| (i * 7 + i / 251) as u8).collect();
        let want = sent.clone();
        std::thread::spawn(move || {
            let mut room = crate::line::WINDOW - UP.len();
            board.data(1, UP);
            for part in sent.chunks(100_000) {
                output(&board, 1, &mut room, part);
            }
            std::thread::sleep(S);
        });
        let (mut got, mut flying, mut most) = (Vec::new(), VecDeque::new(), 0);
        while got.len() < want.len() {
            let (script, done) = calls.recv_timeout(S).unwrap();
            flying.push_back(done);
            take(&script, &mut got);
            while let Ok((s, d)) = calls.try_recv() {
                flying.push_back(d);
                take(&s, &mut got);
            }
            if got.len() > FIRST + SIZE * 2 {
                most = most.max(flying.len());
            }
            while flying.len() >= CALLS {
                flying.pop_front(); // more were under way at the start: nothing new comes until fewer than two are
            }
        }
        assert!(got == want, "not whole or not in order");
        assert!(most <= CALLS, "{most} calls in flight");
    }
    fn take(script: &str, got: &mut Vec<u8>) {
        for m in serde_json::from_str::<Value>(script).unwrap().as_array().unwrap() {
            if m[1] == "b" {
                let b = STANDARD.decode(m[2].as_str().unwrap()).unwrap();
                assert!(b.len() <= SIZE);
                got.extend(b);
            }
        }
    }

    #[test]
    fn unread_texts_hold_the_board_back() {
        let (p, board, calls) = panes();
        open(&p, 1);
        board.data(1, UP);
        let _first = calls.recv_timeout(S).unwrap();
        p.message(&json!({"op": "hold", "id": id(1)}).to_string());
        let (text, page, mut held) = ("x".repeat(MESSAGE), p.0.lock().unwrap().page, 0);
        while p.event(&id(1), page, Event::Text(text.clone())) {
            held += text.len();
            assert!(held <= UNREAD, "texts are not counted");
        }
        assert_eq!(held, UNREAD);
        p.message(&json!({"op": "go", "id": id(1)}).to_string());
        let mut got = 0;
        while got < UNREAD + MESSAGE {
            let (s, _done) = calls.recv_timeout(S).unwrap();
            let list = serde_json::from_str::<Value>(&s).unwrap();
            assert_eq!(list.as_array().unwrap().len(), 1, "one such text is more than a call's share");
            got += list[0][2].as_str().unwrap().len();
        }
        assert_eq!(p.0.lock().unwrap().streams[&id(1)].size, 0);
    }

    #[test]
    fn a_failed_call_gives_its_place_back() {
        let (p, board, calls) = panes();
        open(&p, 1);
        board.data(1, UP);
        let first = calls.recv_timeout(S).unwrap();
        for _ in 0..CALLS_FIRST * 3 {
            board.data(1, b"\x81\x01x"); // one byte each, far from the limit of the first bytes
            drop(calls.recv_timeout(S).unwrap()); // the window did not run it
        }
        drop(first);
        assert_eq!(p.0.lock().unwrap().flying, 0);
    }

    #[test]
    fn panes_end_with_the_line_and_open_again_over_the_next() {
        let (p, board, calls) = panes();
        open(&p, 1);
        board.data(1, UP);
        assert!(calls.recv_timeout(S).unwrap().0.contains(r#""o""#));
        drop(board);
        let (s, _d) = calls.recv_timeout(S).unwrap();
        assert!(s.contains(r#""c",{"code":1006"#), "{s}");
        open(&p, 2);
        let (s, _d) = calls.recv_timeout(S).unwrap();
        assert!(s.contains("1006"), "{s}");
        let (line, board) = serve();
        p.attach(line, vec![("X-CCB-Login".into(), "second".into())]);
        open(&p, 3);
        assert!(board.head().contains("\r\nX-CCB-Login: second\r\n"));
        board.data(1, UP);
        let (s, _d) = calls.recv_timeout(S).unwrap();
        assert!(s.contains(&id(3)) && !s.contains(&id(1)), "{s}");
    }

    #[test]
    fn a_new_page_ends_the_panes_of_the_old_one() {
        let (p, board, calls) = panes();
        open(&p, 1);
        board.data(1, UP);
        let old = calls.recv_timeout(S).unwrap();
        board.head();
        p.reset();
        assert_eq!(board.next_but_credit().3[0], 0x88);
        open(&p, 2);
        drop(old); // the old page's call counts for nothing now
        assert!(p.0.lock().unwrap().flying <= CALLS);
    }

    #[test]
    fn limits_of_panes_and_input() {
        let (p, board, calls) = panes();
        for n in 1..=STREAMS as u32 + 1 {
            open(&p, n);
        }
        assert!(calls.recv_timeout(S).unwrap().0.contains("1013"));
        p.message(&json!({"op": "send", "id": id(1), "data": "x".repeat(MESSAGE + 1)}).to_string());
        assert!(calls.recv_timeout(S).unwrap().0.contains("1009"));
        p.pong();
        let mut pongs = 0;
        while pongs < STREAMS - 1 {
            let f = board.next();
            pongs += usize::from(f.1 == DATA && f.3[0] == 0x8a);
        }
        for bad in ["", "7", "[]", r#"{"op":"open","id":"x","repo":"a","pane":0}"#, r#"{"op":"send","id":"00112233aabbccdd-99","data":"x"}"#] {
            p.message(bad);
        }
        assert!(calls.try_recv().is_err());
    }
}
