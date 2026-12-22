//! Process-independent leaf jobs. Threads own only Rust data and never
//! mutate Python trees. Results are collected in submission order.
use crate::{build, generate, Position};
use pyo3::{
    exceptions::{PyRuntimeError, PyValueError},
    prelude::*,
    types::PyList,
};
use std::{
    sync::{mpsc, Mutex},
    thread,
};

type Row = Option<Vec<(u8, u8, Option<u8>)>>;
type Task = (Vec<Position>, mpsc::Sender<Vec<Row>>);

#[pyclass]
pub struct LeafPool {
    senders: Vec<mpsc::SyncSender<Task>>,
    threads: Vec<thread::JoinHandle<()>>,
}

impl Drop for LeafPool {
    fn drop(&mut self) {
        self.senders.clear();
        for thread in self.threads.drain(..) {
            let _ = thread.join();
        }
    }
}

#[pyclass]
pub struct LeafBatch {
    receivers: Mutex<Option<Vec<mpsc::Receiver<Vec<Row>>>>>,
}

fn stopped() -> PyErr {
    PyRuntimeError::new_err("MCTS leaf worker stopped")
}

#[pymethods]
impl LeafPool {
    #[new]
    fn new(workers: usize) -> PyResult<Self> {
        if !(1..=16).contains(&workers) {
            return Err(PyValueError::new_err("Expected 1..16 leaf workers"));
        }
        let mut pool = Self {
            senders: Vec::new(),
            threads: Vec::new(),
        };
        for i in 0..workers {
            let (tx, rx) = mpsc::sync_channel::<Task>(2);
            let worker = thread::Builder::new()
                .name(format!("mcts-leaf-{i}"))
                .spawn(move || {
                    for (keys, reply) in rx {
                        let rows = keys
                            .into_iter()
                            .map(|key| build(key).map(|b| generate(&b, key.10)))
                            .collect();
                        let _ = reply.send(rows);
                    }
                })?;
            pool.senders.push(tx);
            pool.threads.push(worker);
        }
        Ok(pool)
    }

    pub(crate) fn submit(&self, py: Python<'_>, keys: Vec<Position>) -> PyResult<LeafBatch> {
        let width = keys.len().div_ceil(self.senders.len()).max(1);
        let receivers = py.allow_threads(|| {
            let mut replies = Vec::new();
            for (sender, part) in self.senders.iter().zip(keys.chunks(width)) {
                let (tx, rx) = mpsc::channel();
                sender.send((part.to_vec(), tx)).map_err(|_| stopped())?;
                replies.push(rx);
            }
            Ok::<_, PyErr>(replies)
        })?;
        Ok(LeafBatch {
            receivers: Mutex::new(Some(receivers)),
        })
    }
}

#[pymethods]
impl LeafBatch {
    fn collect<'py>(
        &self,
        py: Python<'py>,
        move_type: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyList>> {
        let parts = self.take(py)?;
        let result = PyList::empty(py);
        for moves in parts.into_iter().flatten() {
            if let Some(moves) = moves {
                let row = PyList::empty(py);
                for mv in moves {
                    row.append(move_type.call1(mv)?)?;
                }
                result.append(row)?;
            } else {
                result.append(py.None())?;
            }
        }
        Ok(result)
    }
}

impl LeafBatch {
    pub(crate) fn take(&self, py: Python<'_>) -> PyResult<Vec<Vec<Row>>> {
        let receivers = self
            .receivers
            .lock()
            .map_err(|_| stopped())?
            .take()
            .ok_or_else(|| PyRuntimeError::new_err("Batch already collected"))?;
        let parts = py
            .allow_threads(move || {
                receivers
                    .into_iter()
                    .map(|rx| rx.recv())
                    .collect::<Result<Vec<_>, _>>()
            })
            .map_err(|_| stopped())?;
        Ok(parts)
    }
}
