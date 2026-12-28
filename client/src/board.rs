//! Tests only: the other end of a line, over two pipes of this process.
use crate::line::{frame, read_frame, Line, CREDIT, DATA, OPEN};
use std::io::{PipeWriter, Write};
use std::sync::mpsc::{channel, Receiver, RecvTimeoutError};
use std::time::Duration;

pub type Frame = (u32, u8, usize, Vec<u8>);
pub struct Board {
    out: PipeWriter,
    frames: Receiver<Frame>,
}

pub fn serve() -> (Line, Board) {
    let ((from, out), (mut inp, to)) = (std::io::pipe().unwrap(), std::io::pipe().unwrap());
    let (give, frames) = channel();
    std::thread::spawn(move || {
        while let Ok(f) = read_frame(&mut inp) {
            if give.send(f).is_err() {
                break;
            }
        }
    });
    (Line::over(from, to), Board { out, frames })
}

impl Board {
    pub fn send(&self, id: u32, kind: u8, n: usize, data: &[u8]) {
        let _ = (&self.out).write_all(&frame(id, kind, n, data));
    }
    pub fn data(&self, id: u32, data: &[u8]) {
        self.send(id, DATA, data.len(), data);
    }
    pub fn next(&self) -> Frame {
        self.frames.recv_timeout(Duration::from_secs(5)).expect("a frame of the client")
    }
    /// The next frame that is no credit.
    pub fn next_but_credit(&self) -> Frame {
        loop {
            let f = self.next();
            if f.1 != CREDIT {
                return f;
            }
        }
    }
    /// The first data of the next stream, as text.
    pub fn head(&self) -> String {
        assert_eq!(self.next_but_credit().1, OPEN);
        String::from_utf8(self.next_but_credit().3).unwrap()
    }
    pub fn quiet(&self, time: Duration) -> bool {
        self.frames.recv_timeout(time) == Err(RecvTimeoutError::Timeout)
    }
    pub fn ended(&self, time: Duration) -> bool {
        loop {
            match self.frames.recv_timeout(time) {
                Ok(_) => {}
                Err(e) => return e == RecvTimeoutError::Disconnected,
            }
        }
    }
}
