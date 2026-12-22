//! Search workers replay reserved branches of one tree without holding the GIL.
//! Only the coordinator writes PUCT statistics, in reservation order.
use crate::board::{Line, Outcome, Step};
use pyo3::{exceptions::PyRuntimeError, prelude::*};
use std::{sync::mpsc, thread};

use crate::arena::ArenaNode;
enum Job {
    Replay(Vec<Vec<Step>>, mpsc::Sender<PyResult<Vec<Outcome>>>),
    Select(
        Vec<ArenaNode>,
        f64,
        mpsc::Sender<PyResult<Vec<(ArenaNode, Outcome)>>>,
    ),
}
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
                        for job in rx {
                            match job {
                                Job::Select(branches, c, reply) => {
                                    let _ = reply.send(
                                        branches
                                            .into_iter()
                                            .map(|branch| {
                                                let (leaf, path) = branch.branch(c);
                                                Ok((leaf, line.replay(&path)?))
                                            })
                                            .collect(),
                                    );
                                }
                                Job::Replay(paths, reply) => {
                                    let _ = reply.send(
                                        paths.iter().map(|steps| line.replay(steps)).collect(),
                                    );
                                }
                            }
                        }
                    })?,
            );
            pool.senders.push(tx);
        }
        Ok(pool)
    }
    pub fn select(
        &self,
        py: Python<'_>,
        root: ArenaNode,
        count: usize,
        root_c: f64,
        c: f64,
    ) -> PyResult<Vec<(ArenaNode, Outcome)>> {
        py.allow_threads(move || {
            let branches = root.branches(count, root_c);
            if branches.len() < self.senders.len() {
                return Ok(Vec::new());
            }
            let width = branches.len().div_ceil(self.senders.len()).max(1);
            let stopped = || PyRuntimeError::new_err("MCTS selector unavailable");
            let mut replies = Vec::new();
            for (sender, part) in self.senders.iter().zip(branches.chunks(width)) {
                let (tx, rx) = mpsc::channel();
                sender
                    .send(Job::Select(part.to_vec(), c, tx))
                    .map_err(|_| stopped())?;
                replies.push(rx);
            }
            let mut output = Vec::new();
            for rx in replies {
                output.extend(rx.recv().map_err(|_| stopped())??);
            }
            Ok(output)
        })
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
                worker.send(Job::Replay(chunk, tx)).map_err(|_| stopped())?;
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
