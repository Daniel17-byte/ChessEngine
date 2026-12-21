//! Search workers replay reserved branches of one tree without holding the GIL.
//! Only the coordinator writes PUCT statistics, in reservation order.
use crate::board::{Line, Outcome, Step};
use pyo3::{exceptions::PyRuntimeError, prelude::*};
use std::{sync::mpsc, thread};

type Job = (Vec<Vec<Step>>, mpsc::Sender<PyResult<Vec<Outcome>>>);
#[derive(Default)]
pub struct Paths {
    senders: Vec<mpsc::SyncSender<Job>>,
    handles: Vec<thread::JoinHandle<()>>,
}
impl Drop for Paths {
    fn drop(&mut self) {
        self.senders.clear();
        for h in self.handles.drain(..) {
            let _ = h.join();
        }
    }
}
impl Paths {
    pub fn new(base: &Line, count: usize) -> PyResult<Self> {
        let mut pool = Self::default();
        for i in 0..count {
            let (tx, rx) = mpsc::sync_channel::<Job>(1);
            let mut line = base.fork();
            pool.handles.push(
                thread::Builder::new()
                    .name(format!("mcts-path-{i}"))
                    .spawn(move || {
                        for (paths, reply) in rx {
                            let _ =
                                reply.send(paths.iter().map(|steps| line.replay(steps)).collect());
                        }
                    })?,
            );
            pool.senders.push(tx);
        }
        Ok(pool)
    }
    pub fn run(&self, py: Python<'_>, paths: Vec<Vec<Step>>) -> PyResult<Vec<Outcome>> {
        let width = paths.len().div_ceil(self.senders.len()).max(1);
        py.allow_threads(move || {
            let stopped = || PyRuntimeError::new_err("MCTS path worker unavailable");
            let mut replies = Vec::new();
            let mut iter = paths.into_iter();
            for worker in &self.senders {
                let chunk: Vec<_> = iter.by_ref().take(width).collect();
                if chunk.is_empty() {
                    break;
                }
                let (tx, rx) = mpsc::channel();
                worker.send((chunk, tx)).map_err(|_| stopped())?;
                replies.push(rx);
            }
            let mut output = Vec::new();
            for rx in replies {
                output.extend(rx.recv().map_err(|_| stopped())??);
            }
            Ok(output)
        })
    }
}
