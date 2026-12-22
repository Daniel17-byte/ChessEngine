//! Per-search alpha-beta caches. Position equality and the entire reversible
//! suffix are checked even on hash collisions. Never share bounds with probes.
use crate::Position;
use cozy_chess::Move;
use pyo3::{
    class::{PyTraverseError, PyVisit},
    prelude::*,
};
use std::collections::HashMap;

#[derive(Clone, Hash, Eq, PartialEq)]
pub struct Key {
    pub position: Position,
    pub half: u8,
    pub ply: usize,
    pub path: Box<[Option<Move>]>,
    pub probe: bool,
    pub extended: bool,
}
pub struct Entry {
    pub depth: i32,
    pub value: f64,
    pub kind: &'static str,
    pub mv: Py<PyAny>,
}

#[pyclass]
#[derive(Default)]
pub struct AlphaTable {
    pub values: HashMap<Key, Entry>,
    pub orders: HashMap<Key, Vec<(Py<PyAny>, Move)>>,
}
#[pymethods]
impl AlphaTable {
    #[new]
    fn new() -> Self {
        Self::default()
    }
    fn sizes(&self) -> (usize, usize) {
        (self.values.len(), self.orders.len())
    }
    fn clear_values(&mut self) {
        self.values.clear();
    }
    fn clear_orders(&mut self) {
        self.orders.clear();
    }
    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        for entry in self.values.values() {
            visit.call(&entry.mv)?;
        }
        for row in self.orders.values() {
            for (mv, _) in row {
                visit.call(mv)?;
            }
        }
        Ok(())
    }
    fn __clear__(&mut self) {
        self.clear_values();
        self.clear_orders();
    }
}
