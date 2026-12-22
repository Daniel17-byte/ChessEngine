//! Contiguous sibling blocks. Handles retain a whole search, never a parent
//! Python reference. Re-rooting copies just the surviving subtree.
use crate::{
    board::Step,
    policy::{Packed, RawMove},
};
use pyo3::{exceptions::PyValueError, intern, prelude::*, types::PyDict};
use std::sync::{Arc, RwLock, RwLockReadGuard, RwLockWriteGuard};

#[derive(Default, Clone)]
struct Entry {
    parent: Option<usize>,
    mv: RawMove,
    prior: f64,
    visits: i64,
    loss: i64,
    total: f64,
    start: usize,
    len: usize,
    expanded: bool,
}
impl Entry {
    fn q(&self) -> f64 {
        let n = self.visits + self.loss;
        if n == 0 {
            0.
        } else {
            (self.total - self.loss as f64) / n as f64
        }
    }
    fn children(&self) -> std::ops::Range<usize> {
        self.start..self.start + self.len
    }
    fn step(&self) -> Step {
        (self.mv.0 as usize, self.mv.1 as usize, self.mv.2)
    }
}
fn best(nodes: &[Entry], id: usize, c: f64) -> usize {
    let n = &nodes[id];
    let scale = ((n.visits + n.loss).max(1) as f64).sqrt();
    let mut selected = n.start;
    let mut high = f64::NEG_INFINITY;
    for i in n.children() {
        let child = &nodes[i];
        let score = child.q() + c * child.prior * scale / (1 + child.visits + child.loss) as f64;
        if score > high {
            selected = i;
            high = score;
        }
    }
    selected
}

#[pyclass]
pub struct ArenaNode {
    // Only Python-visible children need stable wrapper identity. Native
    // selection handles never retain Python objects or their ancestors.
    handles: Vec<Py<ArenaNode>>,
    nodes: Arc<RwLock<Vec<Entry>>>,
    id: usize,
}
impl Clone for ArenaNode {
    fn clone(&self) -> Self {
        self.at(self.id)
    }
}
impl ArenaNode {
    fn lock(&self) -> RwLockReadGuard<'_, Vec<Entry>> {
        self.nodes.read().unwrap_or_else(|e| e.into_inner())
    }
    fn write(&self) -> RwLockWriteGuard<'_, Vec<Entry>> {
        self.nodes.write().unwrap_or_else(|e| e.into_inner())
    }
    fn at(&self, id: usize) -> Self {
        Self {
            handles: Vec::new(),
            nodes: self.nodes.clone(),
            id,
        }
    }
    pub(crate) fn add(&self, moves: &[(RawMove, f64)]) {
        let mut a = self.write();
        if a[self.id].expanded {
            return;
        }
        let start = a.len();
        a.extend(moves.iter().map(|&(mv, prior)| Entry {
            parent: Some(self.id),
            mv,
            prior,
            ..Default::default()
        }));
        let n = &mut a[self.id];
        n.start = start;
        n.len = moves.len();
        n.expanded = true;
    }
    pub fn apply(&self, result: &Bound<'_, PyAny>) -> PyResult<()> {
        if let Ok(p) = result.downcast::<Packed>() {
            self.add(&p.get().moves);
            self.backup(p.get().value);
        } else {
            self.expand(result.get_item(0)?.downcast::<PyDict>()?)?;
            self.backup(result.get_item(1)?.extract()?);
        }
        Ok(())
    }
    fn descend(&self, first: Option<usize>, root_c: f64, c: f64) -> (Self, Vec<Step>) {
        let a = self.lock();
        let mut id = self.id;
        let mut path = Vec::with_capacity(12);
        while a[id].len > 0 {
            id = if id == self.id {
                first.unwrap_or_else(|| best(&a, id, root_c))
            } else {
                best(&a, id, c)
            };
            path.push(a[id].step());
        }
        (self.at(id), path)
    }
    pub fn select(
        &self,
        py: Python<'_>,
        forced: Option<&Bound<'_, PyAny>>,
        coverage: Option<&Bound<'_, PyAny>>,
        root_c: f64,
        c: f64,
    ) -> PyResult<(Self, Vec<Step>)> {
        let mut first = None;
        if let Some(f) = forced {
            let child = f.extract::<PyRef<Self>>()?;
            if !Arc::ptr_eq(&self.nodes, &child.nodes)
                || !self.lock()[self.id].children().contains(&child.id)
            {
                return Err(PyValueError::new_err("Foreign root quota"));
            }
            first = Some(child.id);
        }
        if let Some(coverage) = coverage {
            if self.has_children()
                && coverage
                    .getattr(intern!(py, "allowance"))?
                    .extract::<i64>()?
                    > 0
            {
                let parent = py.allow_threads(|| {
                    self.at(first.unwrap_or_else(|| best(&self.lock(), self.id, root_c)))
                });
                first = Some(parent.id);
                let reply = coverage.call_method1(intern!(py, "select"), (parent.clone(),))?;
                if !reply.is_none() {
                    let reply = reply.extract::<PyRef<Self>>()?;
                    if !Arc::ptr_eq(&self.nodes, &reply.nodes)
                        || !self.lock()[parent.id].children().contains(&reply.id)
                    {
                        return Err(PyValueError::new_err("Foreign reply quota"));
                    }
                    let child = reply.clone();
                    return Ok(py.allow_threads(move || {
                        let (leaf, tail) = child.descend(None, c, c);
                        let a = parent.lock();
                        let mut path = vec![a[parent.id].step(), a[child.id].step()];
                        path.extend(tail);
                        (leaf, path)
                    }));
                }
            }
        }
        Ok(py.allow_threads(|| self.descend(first, root_c, c)))
    }
    // Reserve distinct root branches, then let independent workers descend
    // concurrently under read guards. The coordinator commits in slot order.
    pub fn branches(&self, count: usize, c: f64) -> Vec<Self> {
        let mut a = self.write();
        let mut result = Vec::new();
        if a[self.id].len == 0 {
            return result;
        }
        for _ in 0..count {
            let id = best(&a, self.id, c);
            if a[id].loss != 0 {
                break;
            }
            a[id].loss += 1;
            a[self.id].loss += 1;
            result.push(self.at(id));
        }
        for child in &result {
            a[child.id].loss -= 1;
            a[self.id].loss -= 1;
        }
        result
    }
    pub fn branch(&self, c: f64) -> (Self, Vec<Step>) {
        let (leaf, mut path) = self.descend(None, c, c);
        path.insert(0, self.lock()[self.id].step());
        (leaf, path)
    }
    pub fn index(&self) -> usize {
        self.id
    }
}

#[pymethods]
impl ArenaNode {
    #[new]
    fn new() -> Self {
        let mut nodes = Vec::with_capacity(1024);
        nodes.push(Entry::default());
        Self {
            handles: Vec::new(),
            nodes: Arc::new(RwLock::new(nodes)),
            id: 0,
        }
    }
    fn __hash__(&self) -> usize {
        Arc::as_ptr(&self.nodes) as usize ^ self.id
    }
    fn __eq__(&self, other: &Self) -> bool {
        self.id == other.id && Arc::ptr_eq(&self.nodes, &other.nodes)
    }
    #[getter]
    fn children(&mut self, py: Python<'_>) -> PyResult<Vec<Py<Self>>> {
        if self.handles.is_empty() {
            let ids = self.lock()[self.id].children();
            self.handles = ids
                .map(|id| Py::new(py, self.at(id)))
                .collect::<PyResult<_>>()?;
        }
        Ok(self.handles.iter().map(|h| h.clone_ref(py)).collect())
    }
    #[setter]
    fn set_visit_count(&self, v: i64) {
        self.write()[self.id].visits = v;
    }
    #[setter]
    fn set_virtual_loss(&self, v: i64) {
        self.write()[self.id].loss = v;
    }
    #[setter]
    fn set_total_value(&self, v: f64) {
        self.write()[self.id].total = v;
    }
    #[setter]
    fn set_is_expanded(&self, v: bool) {
        self.write()[self.id].expanded = v;
    }
    fn detach_parent(&self) {
        self.write()[self.id].parent = None;
    }
    #[getter]
    fn has_children(&self) -> bool {
        self.lock()[self.id].len > 0
    }
    #[getter]
    fn is_expanded(&self) -> bool {
        self.lock()[self.id].expanded
    }
    #[getter]
    fn prior(&self) -> f64 {
        self.lock()[self.id].prior
    }
    #[setter]
    fn set_prior(&self, v: f64) {
        self.write()[self.id].prior = v;
    }
    #[getter]
    fn visit_count(&self) -> i64 {
        self.lock()[self.id].visits
    }
    #[getter]
    fn virtual_loss(&self) -> i64 {
        self.lock()[self.id].loss
    }
    #[getter]
    fn total_value(&self) -> f64 {
        self.lock()[self.id].total
    }
    #[getter]
    fn q_value(&self) -> f64 {
        self.lock()[self.id].q()
    }
    #[getter]
    fn arena_size(&self) -> usize {
        self.lock().len()
    }
    #[getter]
    fn parent(&self) -> Option<Self> {
        self.lock()[self.id].parent.map(|i| self.at(i))
    }
    #[getter]
    fn r#move(&self, py: Python<'_>) -> PyResult<Option<Py<PyAny>>> {
        let mv = self.lock()[self.id].mv;
        if mv.0 == mv.1 {
            return Ok(None);
        }
        Ok(Some(
            py.import("chess")?.getattr("Move")?.call1(mv)?.unbind(),
        ))
    }
    fn detached(&self, py: Python<'_>) -> Self {
        py.allow_threads(|| {
            let a = self.lock();
            let mut out = vec![a[self.id].clone()];
            out[0].parent = None;
            let mut i = 0;
            while i < out.len() {
                let range = out[i].children();
                out[i].start = out.len();
                out.extend(a[range].iter().cloned().map(|mut n| {
                    n.parent = Some(i);
                    n
                }));
                i += 1;
            }
            Self {
                handles: Vec::new(),
                nodes: Arc::new(RwLock::new(out)),
                id: 0,
            }
        })
    }
    fn expand(&self, priors: &Bound<'_, PyDict>) -> PyResult<()> {
        let mut moves = Vec::with_capacity(priors.len());
        for (m, p) in priors.iter() {
            moves.push((
                (
                    m.getattr("from_square")?.extract()?,
                    m.getattr("to_square")?.extract()?,
                    m.getattr("promotion")?.extract()?,
                ),
                p.extract()?,
            ));
        }
        self.add(&moves);
        Ok(())
    }
    pub fn backup(&self, mut value: f64) {
        let mut a = self.write();
        let mut current = Some(self.id);
        while let Some(i) = current {
            let n = &mut a[i];
            n.visits += 1;
            n.total -= value;
            value = -value;
            current = n.parent;
        }
    }
    pub fn adjust_loss(&self, delta: i64) {
        let mut a = self.write();
        let mut current = Some(self.id);
        while let Some(i) = current {
            let n = &mut a[i];
            n.loss = (n.loss + delta).max(0);
            current = n.parent;
        }
    }
    #[pyo3(signature=(c_puct=1.5))]
    fn best_child(&self, py: Python<'_>, c_puct: f64) -> PyResult<Self> {
        if !self.has_children() {
            return Err(PyValueError::new_err("No children"));
        }
        Ok(py.allow_threads(|| self.at(best(&self.lock(), self.id, c_puct))))
    }
    fn best_move_by_visits(&self, py: Python<'_>) -> PyResult<Option<Py<PyAny>>> {
        match self.leaders(false)[0].as_ref() {
            Some(n) => n.r#move(py),
            None => Ok(None),
        }
    }
    #[pyo3(signature=(check_q=true))]
    fn leaders(&self, check_q: bool) -> [Option<Self>; 3] {
        let a = self.lock();
        let root = &a[self.id];
        let mut ids = [None; 3];
        let (mut first, mut second) = (-1, -1);
        for id in root.children() {
            let v = a[id].visits;
            if v > first {
                ids[1] = ids[0];
                ids[0] = Some(id);
                second = first;
                first = v;
            } else if v > second {
                ids[1] = Some(id);
                second = v;
            }
        }
        if let Some(top) = ids[0].filter(|_| check_q) {
            let mut high = a[top].q() + 0.01;
            let minimum = ((root.visits as f64 * 0.025).ceil() as i64).max(8);
            for id in root.children() {
                if a[id].visits >= minimum && a[id].q() > high {
                    high = a[id].q();
                    ids[2] = Some(id);
                }
            }
        }
        ids.map(|id| id.map(|i| self.at(i)))
    }
}
