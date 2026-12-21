//! Exact position equality even on hash collisions. Only neural outputs belong
//! here: terminal outcomes and PUCT statistics depend on the path.
use crate::Position;
use pyo3::{
    class::{PyTraverseError, PyVisit},
    exceptions::PyValueError,
    prelude::*,
};
use std::collections::{HashMap, VecDeque};

#[pyclass]
pub struct Predictions {
    capacity: usize,
    entries: HashMap<Position, Py<PyAny>>,
    order: VecDeque<Position>,
}

#[pymethods]
impl Predictions {
    #[new]
    fn new(capacity: usize) -> PyResult<Self> {
        if capacity == 0 {
            return Err(PyValueError::new_err("Empty cache"));
        }
        Ok(Self {
            capacity,
            entries: HashMap::new(),
            order: VecDeque::new(),
        })
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        for entry in self.entries.values() {
            visit.call(entry)?;
        }
        Ok(())
    }

    fn __clear__(&mut self) {
        self.clear();
    }

    fn clear(&mut self) {
        self.entries.clear();
        self.order.clear();
    }

    fn __len__(&self) -> usize {
        self.entries.len()
    }

    pub(crate) fn get(&self, py: Python<'_>, key: Position) -> Option<Py<PyAny>> {
        self.entries.get(&key).map(|p| p.clone_ref(py))
    }

    pub(crate) fn put(&mut self, key: Position, value: Py<PyAny>) {
        if let Some(old) = self.entries.get_mut(&key) {
            *old = value;
            return;
        }
        // Incremental FIFO eviction avoids a full keys() allocation mid-search.
        if self.entries.len() == self.capacity {
            if let Some(old) = self.order.pop_front() {
                self.entries.remove(&old);
            }
        }
        self.order.push_back(key);
        self.entries.insert(key, value);
    }

    fn keys(&self) -> Vec<Position> {
        self.order.iter().copied().collect()
    }

    fn remove(&mut self, key: Position) -> bool {
        if self.entries.remove(&key).is_none() {
            return false;
        }
        self.order.retain(|p| *p != key);
        true
    }
}
