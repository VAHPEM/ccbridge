//! HTTP requests and WebSocket streams over the streams of a `Line`: the board's own HTTP/1.0 answers and pane frames.
use crate::line::{Line, Sink};
use std::sync::{Arc, Mutex};
use std::time::Duration;

/// A frame of the board larger than this is none of its own.
const FRAME_MAX: usize = 32 * 1024 * 1024;
/// An answer larger than this is none of its own either: its JSON ends at 16 MB.
const ANSWER_MAX: usize = 64 * 1024 * 1024;
/// The head of a pane's answer, or a refusal as a whole.
const HEAD_MAX: usize = 64 * 1024;

pub type Headers = Vec<(String, String)>;
pub struct Answer {
    pub status: u16,
    pub headers: Headers,
    pub body: Vec<u8>,
}

fn head(first: &str, headers: &Headers) -> Vec<u8> {
    let mut t = format!("{first}\r\nHost: localhost\r\n");
    for (k, v) in headers {
        t += &format!("{k}: {v}\r\n");
    }
    (t + "\r\n").into_bytes()
}

/// -> (status, headers, where the body begins); None: not whole yet
fn parse_head(buf: &[u8]) -> Option<(u16, Headers, usize)> {
    let end = buf.windows(4).position(|w| w == b"\r\n\r\n")?;
    let text = String::from_utf8_lossy(&buf[..end]).into_owned();
    let mut lines = text.split("\r\n");
    let status = lines.next()?.split(' ').nth(1)?.parse().ok()?;
    let headers = lines.filter_map(|l| l.split_once(':')).map(|(k, v)| (k.trim().to_string(), v.trim().to_string())).collect();
    Some((status, headers, end + 4))
}

fn header<'a>(h: &'a Headers, name: &str) -> Option<&'a str> {
    h.iter().find(|(k, _)| k.eq_ignore_ascii_case(name)).map(|(_, v)| v.as_str())
}

/// Why a request has no answer.
#[derive(Debug, PartialEq)]
pub enum Trouble {
    NotSent(String),
    /// It was sent, or a part of it: what it asked for may have happened.
    Lost,
    Late,
    TooLong,
}
pub type Done = Box<dyn FnOnce(Result<Answer, Trouble>) + Send>;
struct Request {
    got: Vec<u8>,
    done: Option<Done>,
}
impl Sink for Request {
    fn data(&mut self, line: &Line, id: u32, data: &[u8]) -> bool {
        if self.got.len() + data.len() > ANSWER_MAX {
            self.got = Vec::new();
            line.cancel(id);
            if let Some(done) = self.done.take() {
                done(Err(Trouble::TooLong))
            }
            return false;
        }
        self.got.extend_from_slice(data);
        true
    }
    fn end(&mut self, _: &Line, _: u32) {
        let Some(done) = self.done.take() else { return };
        let got = std::mem::take(&mut self.got);
        done(match parse_head(&got) {
            Some((status, headers, at))
                if header(&headers, "content-length").and_then(|l| l.parse().ok()).is_none_or(|l: usize| got.len() - at >= l) =>
            {
                Ok(Answer { status, headers, body: got[at..].to_vec() })
            }
            _ => Err(Trouble::Lost),
        });
    }
    fn late(&mut self) {
        if let Some(done) = self.done.take() {
            done(Err(Trouble::Late))
        }
    }
}

/// One HTTP request on one stream; the board (HTTP/1.0) ends it after its answer. It is sent once and never again.
/// `done` runs once: on a thread of the line, or here when nothing can be sent.
pub fn request(line: &Line, first: &str, mut headers: Headers, body: Vec<u8>, limit: Option<Duration>, done: Done) {
    if !body.is_empty() {
        headers.push(("Content-Length".into(), body.len().to_string()));
    }
    // `open` drops the sink when it fails: `done` must outlive it
    let cell = Arc::new(Mutex::new(Some(done)));
    let inner = cell.clone();
    let once: Done = Box::new(move |r| {
        let done = inner.lock().unwrap().take();
        if let Some(d) = done {
            d(r)
        }
    });
    match line.open(Box::new(Request { got: Vec::new(), done: Some(once) }), limit) {
        Ok(id) => {
            line.write(id, head(&format!("{first} HTTP/1.1"), &headers));
            line.write(id, body);
        }
        Err(e) => {
            let done = cell.lock().unwrap().take();
            if let Some(d) = done {
                d(Err(Trouble::NotSent(e)))
            }
        }
    }
}

/// What a pane's WebSocket tells.
pub enum Event {
    Open,
    Text(String),
    Bytes(Vec<u8>),
    Close(u16, String),
}
/// -> false: the page has too much unread, the credit waits for `took`
pub type OnEvent = Box<dyn FnMut(Event) -> bool + Send>;

fn mask4() -> [u8; 4] {
    // RandomState is seeded by the system: enough for a mask, whose reader is our own board
    use std::hash::{BuildHasher, Hasher};
    let h = std::collections::hash_map::RandomState::new().build_hasher().finish();
    (h as u32).to_be_bytes()
}

pub fn ws_frame(op: u8, data: &[u8]) -> Vec<u8> {
    let (n, mask) = (data.len(), mask4());
    let mut f = vec![0x80 | op];
    if n < 126 {
        f.push(0x80 | n as u8);
    } else if n < 65536 {
        f.push(0xfe);
        f.extend_from_slice(&(n as u16).to_be_bytes());
    } else {
        f.push(0xff);
        f.extend_from_slice(&(n as u64).to_be_bytes());
    }
    f.extend_from_slice(&mask);
    f.extend(data.iter().enumerate().map(|(i, b)| b ^ mask[i & 3]));
    f
}

pub struct Socket {
    pub on: OnEvent,
    buf: Vec<u8>,
    up: bool,
    refused: Option<(u16, usize)>,
    kind: u8,
    text: Vec<u8>,
    over: bool,
    pub owed: Arc<Mutex<usize>>,
}

impl Socket {
    fn close(&mut self, line: &Line, id: u32, code: u16, why: String) {
        if !self.over {
            self.over = true;
            (self.on)(Event::Close(code, why));
            line.end(id);
        }
    }
}

impl Sink for Socket {
    fn data(&mut self, line: &Line, id: u32, data: &[u8]) -> bool {
        if self.over {
            return true;
        }
        self.buf.extend_from_slice(data);
        if !self.up && self.buf.len() > HEAD_MAX {
            self.buf = Vec::new();
            self.close(line, id, 1009, "the board's answer is too long".into());
            line.cancel(id);
            return false;
        }
        if !self.up {
            if self.refused.is_some() {
                return true;
            }
            let Some((status, headers, at)) = parse_head(&self.buf) else { return true };
            if status != 101 {
                self.refused = Some((status, at));
                return true;
            }
            // the board is the other end of our own ssh: its Accept value is not recomputed (std has no SHA-1)
            if header(&headers, "sec-websocket-accept").is_none() {
                self.close(line, id, 1006, "the board's answer is no WebSocket".into());
                return true;
            }
            self.up = true;
            self.buf.drain(..at);
            (self.on)(Event::Open);
        }
        let (mut at, mut room) = (0, true);
        while !self.over && self.buf.len() - at >= 2 {
            let b = &self.buf[at..];
            let (op, fin) = (b[0] & 15, b[0] & 128 != 0);
            let (n, h) = match b[1] & 127 {
                126 if b.len() < 4 => break,
                126 => (u16::from_be_bytes([b[2], b[3]]) as usize, 4),
                127 if b.len() < 10 => break,
                127 => (u64::from_be_bytes(b[2..10].try_into().unwrap()) as usize, 10),
                n => (n as usize, 2),
            };
            if n > FRAME_MAX || self.text.len() > FRAME_MAX {
                self.close(line, id, 1009, "a frame of the board is too long".into());
                break;
            }
            if b.len() < h + n {
                break;
            }
            let part = b[h..h + n].to_vec();
            at += h + n;
            match op {
                9 => line.write(id, ws_frame(10, &part)),
                8 => {
                    let code = if n >= 2 { u16::from_be_bytes([part[0], part[1]]) } else { 1005 };
                    let why = String::from_utf8_lossy(part.get(2..).unwrap_or(&[])).into_owned();
                    self.close(line, id, code, why);
                }
                0..=7 => {
                    if op != 0 {
                        self.kind = op;
                    }
                    if self.kind == 1 {
                        self.text.extend_from_slice(&part);
                        if fin {
                            let t = std::mem::take(&mut self.text);
                            room = (self.on)(Event::Text(String::from_utf8_lossy(&t).into_owned()));
                        }
                    } else if n > 0 {
                        room = (self.on)(Event::Bytes(part));
                    }
                }
                _ => {}
            }
        }
        self.buf.drain(..at);
        if !room {
            *self.owed.lock().unwrap() += data.len();
        }
        room
    }
    fn end(&mut self, line: &Line, id: u32) {
        match self.refused {
            None => self.close(line, id, 1006, "connection lost".into()),
            Some((status, at)) => {
                let why = serde_json::from_slice::<serde_json::Value>(&self.buf[at..])
                    .ok()
                    .and_then(|d| d["error"].as_str().map(|s| s.chars().take(300).collect()))
                    .unwrap_or(format!("HTTP {status}"));
                self.close(line, id, 4000 + status, why)
            }
        }
    }
}

/// -> (stream, the bytes whose credit waits)
pub fn websocket(line: &Line, path: &str, mut headers: Headers, on: OnEvent) -> Result<(u32, Arc<Mutex<usize>>), String> {
    let owed = Arc::new(Mutex::new(0));
    let id = line.open(Box::new(Socket {
        on, buf: Vec::new(), up: false, refused: None, kind: 0, text: Vec::new(), over: false, owed: owed.clone(),
    }), None)?;
    for (k, v) in [("Upgrade", "websocket"), ("Connection", "Upgrade"), ("Sec-WebSocket-Key", "Y2NicmlkZ2Utd2luZG93MQ=="),
                   ("Sec-WebSocket-Version", "13")] {
        headers.push((k.into(), v.into()));
    }
    line.write(id, head(&format!("GET {path} HTTP/1.1"), &headers));
    Ok((id, owed))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::board::{serve, Board};
    use crate::line::{CHUNK, CREDIT, DATA, END, OPEN, RESET, WINDOW};
    use std::sync::mpsc::{channel, Receiver};

    const S: Duration = Duration::from_secs(5);
    fn ask(line: &Line, limit: Option<Duration>) -> Receiver<Result<(u16, Vec<u8>), Trouble>> {
        let (tell, got) = channel();
        request(line, "GET /x", vec![("X-CCB-Login".into(), "l".into())], vec![], limit, Box::new(move |r| tell.send(r.map(|a| (a.status, a.body))).unwrap()));
        got
    }

    /// Sends `part` again and again as fast as credit comes. -> the bytes sent when the client ends the stream
    fn flood(board: &Board, id: u32, mut room: usize, part: &[u8]) -> usize {
        let mut sent = 0;
        loop {
            while room < part.len() {
                match board.next() {
                    (i, RESET, ..) if i == id => return sent,
                    (i, CREDIT, n, _) if i == id => room += n,
                    _ => {}
                }
            }
            board.data(id, part);
            room -= part.len();
            sent += part.len();
        }
    }

    #[test]
    fn an_answer_without_end_is_ended() {
        let (line, board) = serve();
        let part = vec![b'x'; CHUNK];
        let got = ask(&line, None);
        assert!(flood(&board, 1, WINDOW, &part) <= ANSWER_MAX + WINDOW);
        assert_eq!(got.recv_timeout(S).unwrap(), Err(Trouble::TooLong));
        for (id, first) in [(2, &b"x"[..]), (3, b"HTTP/1.0 403 No\r\n\r\n")] { // a head without end, a refusal without end
            let (tell, said) = channel();
            websocket(&line, "/x", vec![], Box::new(move |e| {
                if let Event::Close(code, _) = e {
                    tell.send(code).unwrap();
                }
                true
            })).unwrap();
            board.data(id, first);
            assert!(flood(&board, id, WINDOW - first.len(), &part) <= HEAD_MAX + WINDOW);
            assert_eq!(said.recv_timeout(S).unwrap(), 1009);
            assert!(said.recv_timeout(Duration::from_millis(50)).is_err(), "closed twice");
        }
        let got = ask(&line, Some(S)); // the line goes on
        board.data(4, b"HTTP/1.0 200 OK\r\n\r\n");
        board.send(4, END, 0, &[]);
        assert_eq!(got.recv_timeout(S).unwrap(), Ok((200, vec![])));
    }

    #[test]
    fn a_request_and_its_answers() {
        let (line, board) = serve();
        let got = ask(&line, Some(S));
        assert_eq!(board.head(), "GET /x HTTP/1.1\r\nHost: localhost\r\nX-CCB-Login: l\r\n\r\n");
        board.data(1, b"HTTP/1.0 200 OK\r\nContent-Le");
        board.data(1, b"ngth: 5\r\n\r\nhello");
        board.send(1, END, 0, &[]);
        assert_eq!(got.recv_timeout(S).unwrap(), Ok((200, b"hello".to_vec())));
        let got = ask(&line, Some(S)); // refused early: an answer, then a reset
        board.data(2, b"HTTP/1.0 413 Too long\r\nContent-Length: 0\r\n\r\n");
        board.send(2, RESET, 0, &[]);
        assert_eq!(got.recv_timeout(S).unwrap(), Ok((413, vec![])));
        let got = ask(&line, Some(S)); // cut off
        board.data(3, b"HTTP/1.0 200 OK\r\nContent-Length: 5\r\n\r\nhel");
        board.send(3, END, 0, &[]);
        assert_eq!(got.recv_timeout(S).unwrap(), Err(Trouble::Lost));
        let got = ask(&line, Some(Duration::from_millis(30)));
        assert_eq!(got.recv_timeout(S).unwrap(), Err(Trouble::Late));
        line.stop("closed");
        assert_eq!(ask(&line, None).recv_timeout(S).unwrap(), Err(Trouble::NotSent("closed".into())));
    }

    fn pane() -> (Line, Board, Receiver<String>) {
        let (line, board) = serve();
        let (tell, got) = channel();
        websocket(&line, "/ws", vec![], Box::new(move |e| {
            tell.send(match e {
                Event::Open => "open".into(),
                Event::Text(t) => format!("t {t}"),
                Event::Bytes(b) => format!("b {}", b.len()),
                Event::Close(code, why) => format!("c {code} {why}"),
            }).unwrap();
            true
        })).ok().unwrap();
        assert!(board.head().contains("\r\nUpgrade: websocket\r\n"));
        (line, board, got)
    }
    const UP: &[u8] = b"HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: x\r\n\r\n";

    #[test]
    fn a_pane_opens_talks_and_closes() {
        let (_line, board, got) = pane();
        let mut raw = UP.to_vec();
        raw.extend(b"\x81\x02hi\x82\x7e\x01\x00"); // a text, a piece of 256 bytes
        raw.extend([9; 256]);
        raw.extend(b"\x89\x01p\x88\x04\x03\xe9by"); // a ping, a close
        for part in raw.chunks(7) {
            board.data(1, part);
        }
        for want in ["open", "t hi", "b 256", "c 1001 by"] {
            assert_eq!(got.recv_timeout(S).unwrap(), want);
        }
        let pong = board.next_but_credit();
        assert_eq!((pong.1, pong.3[0], pong.3[1]), (DATA, 0x8a, 0x81));
        assert_eq!(pong.3[6] ^ pong.3[2], b'p');
        assert_eq!(board.next_but_credit().1, END);
    }

    #[test]
    fn a_refused_a_broken_and_an_oversized_pane() {
        let (_line, board, got) = pane();
        board.data(1, b"HTTP/1.0 404 Not found\r\n\r\n{\"error\": \"unknown repo\"}");
        board.send(1, END, 0, &[]);
        assert_eq!(got.recv_timeout(S).unwrap(), "c 4404 unknown repo");
        let (line, board, got) = pane();
        board.data(1, UP);
        assert_eq!(got.recv_timeout(S).unwrap(), "open");
        line.stop("down");
        assert_eq!(got.recv_timeout(S).unwrap(), "c 1006 connection lost");
        let (_line, board, got) = pane();
        board.data(1, UP);
        board.data(1, b"\x82\x7f\xff\xff\xff\xff\xff\xff\xff\xff");
        assert_eq!(got.recv_timeout(S).unwrap(), "open");
        assert!(got.recv_timeout(S).unwrap().starts_with("c 1009"));
    }

    #[test]
    fn frames_of_every_length() {
        for (n, head) in [(0, 2), (125, 2), (126, 4), (65535, 4), (65536, 10)] {
            let f = ws_frame(1, &vec![5; n]);
            assert_eq!((f.len(), f[0], f[1] & 0x80), (head + 4 + n, 0x81, 0x80));
            assert!(f[head + 4..].iter().enumerate().all(|(i, b)| b ^ f[head + (i & 3)] == 5));
        }
        assert_eq!(OPEN, 1);
    }
}
