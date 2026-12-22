//! Native tree statistics, with stable child identity for Python root quotas.
use pyo3::{
    class::{PyTraverseError, PyVisit},
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyList},
};

// Unvisited edges store only a move and a prior. A Python-visible node is
// allocated on first selection or when a caller inspects the full child list.
enum Edge {
    Pending(Py<PyAny>, f64),
    Compact(crate::policy::RawMove, f64),
    Active(Py<Node>),
}

impl Edge {
    fn activate(&mut self, parent: &Bound<'_, Node>) -> PyResult<Py<Node>> {
        let py = parent.py();
        match self {
            Self::Active(n) => Ok(n.clone_ref(py)),
            Self::Compact(mv, prior) => {
                let node = Py::new(
                    py,
                    Node {
                        parent: Some(parent.clone().unbind()),
                        raw: Some((mv.0 as usize, mv.1 as usize, mv.2)),
                        prior: *prior,
                        ..Node::default()
                    },
                )?;
                *self = Self::Active(node.clone_ref(py));
                Ok(node)
            }
            Self::Pending(mv, prior) => {
                let node = Py::new(
                    py,
                    Node {
                        parent: Some(parent.clone().unbind()),
                        r#move: Some(mv.clone_ref(py)),
                        prior: *prior,
                        ..Node::default()
                    },
                )?;
                *self = Self::Active(node.clone_ref(py));
                Ok(node)
            }
        }
    }
}

#[pyclass]
#[derive(Default)]
pub struct Node {
    #[pyo3(get, set)]
    parent: Option<Py<Node>>,
    raw: Option<crate::board::Step>,
    r#move: Option<Py<PyAny>>,
    children: Vec<Edge>,
    #[pyo3(get, set)]
    pub(crate) visit_count: i64,
    #[pyo3(get, set)]
    virtual_loss: i64,
    #[pyo3(get, set)]
    total_value: f64,
    #[pyo3(get, set)]
    pub(crate) prior: f64,
    #[pyo3(get, set)]
    is_expanded: bool,
}

impl Node {
    pub(crate) fn step(node: &Bound<'_, PyAny>) -> PyResult<crate::board::Step> {
        let mut n = node.downcast::<Node>()?.try_borrow_mut()?;
        if let Some(raw) = n.raw {
            return Ok(raw);
        }
        let py = node.py();
        let mv = n
            .r#move
            .as_ref()
            .ok_or_else(|| PyValueError::new_err("Missing edge"))?
            .bind(py);
        let step = (
            mv.getattr(pyo3::intern!(py, "from_square"))?.extract()?,
            mv.getattr(pyo3::intern!(py, "to_square"))?.extract()?,
            mv.getattr(pyo3::intern!(py, "promotion"))?.extract()?,
        );
        n.raw = Some(step);
        Ok(step)
    }

    fn score(&self, c: f64, scale: f64) -> f64 {
        self.q_value() + c * self.prior * scale / (1 + self.visit_count + self.virtual_loss) as f64
    }

    pub(crate) fn expand_packed(
        node: &Bound<'_, Self>,
        prediction: &crate::policy::Packed,
    ) -> PyResult<()> {
        let mut n = node.try_borrow_mut()?;
        if !n.is_expanded {
            n.children = prediction
                .moves
                .iter()
                .map(|&(mv, p)| Edge::Compact(mv, p))
                .collect();
            n.is_expanded = true;
        }
        Ok(())
    }

    pub(crate) fn apply_prediction(
        node: &Bound<'_, Self>,
        result: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        if let Ok(packed) = result.downcast::<crate::policy::Packed>() {
            let prediction = packed.get();
            Self::expand_packed(node, prediction)?;
            Self::backup(node, prediction.value);
            return Ok(());
        }
        if !node.try_borrow()?.is_expanded {
            Self::expand(node, result.get_item(0)?.downcast::<PyDict>()?)?;
        }
        Self::backup(node, result.get_item(1)?.extract()?);
        Ok(())
    }

    fn update_path(slf: &Bound<'_, Self>, mut update: impl FnMut(&mut Self)) {
        let py = slf.py();
        let mut current = Some(slf.clone());
        while let Some(node) = current {
            let mut n = node.borrow_mut();
            update(&mut n);
            current = n.parent.as_ref().map(|p| p.bind(py).clone());
        }
    }
}

#[pymethods]
impl Node {
    #[getter]
    fn r#move(&mut self, py: Python<'_>) -> PyResult<Option<Py<PyAny>>> {
        if self.r#move.is_none() {
            if let Some(raw) = self.raw {
                self.r#move = Some(py.import("chess")?.getattr("Move")?.call1(raw)?.unbind());
            }
        }
        Ok(self.r#move.as_ref().map(|m| m.clone_ref(py)))
    }

    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.parent)?;
        visit.call(&self.r#move)?;
        for child in &self.children {
            match child {
                Edge::Compact(_, _) => {}
                Edge::Pending(mv, _) => visit.call(mv)?,
                Edge::Active(node) => visit.call(node)?,
            }
        }
        Ok(())
    }

    fn __clear__(&mut self) {
        self.parent = None;
        self.children.clear();
        self.r#move = None;
    }

    #[getter]
    fn children<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyList>> {
        let mut node = slf.try_borrow_mut()?;
        let result = PyList::empty(slf.py());
        for edge in &mut node.children {
            result.append(edge.activate(slf)?)?;
        }
        Ok(result)
    }

    #[getter]
    pub(crate) fn q_value(&self) -> f64 {
        let n = self.visit_count + self.virtual_loss;
        if n == 0 {
            0.
        } else {
            (self.total_value - self.virtual_loss as f64) / n as f64
        }
    }

    #[pyo3(signature=(c_puct=1.5))]
    pub(crate) fn best_child(slf: &Bound<'_, Self>, c_puct: f64) -> PyResult<Py<Node>> {
        let mut n = slf.try_borrow_mut()?;
        let scale = ((n.visit_count + n.virtual_loss).max(1) as f64).sqrt();
        let mut best = 0;
        let mut high = 0.;
        for (i, edge) in n.children.iter().enumerate() {
            let score = match edge {
                Edge::Compact(_, prior) | Edge::Pending(_, prior) => c_puct * prior * scale,
                Edge::Active(node) => node.borrow(slf.py()).score(c_puct, scale),
            };
            if i == 0 || score > high {
                best = i;
                high = score;
            }
        }
        n.children
            .get_mut(best)
            .ok_or_else(|| PyValueError::new_err("No children"))?
            .activate(slf)
    }

    #[getter]
    pub(crate) fn has_children(&self) -> bool {
        !self.children.is_empty()
    }

    #[pyo3(signature=(c_puct=1.5))]
    fn ucb_score(&self, py: Python<'_>, c_puct: f64) -> f64 {
        let Some(parent) = &self.parent else {
            return 0.;
        };
        let p = parent.borrow(py);
        self.score(
            c_puct,
            ((p.visit_count + p.virtual_loss).max(1) as f64).sqrt(),
        )
    }

    fn best_move_by_visits(slf: &Bound<'_, Self>) -> PyResult<Option<Py<PyAny>>> {
        let py = slf.py();
        match &Self::leaders(slf, false)?[0] {
            Some(n) => n.borrow_mut(py).r#move(py),
            None => Ok(None),
        }
    }

    pub(crate) fn expand(slf: &Bound<'_, Self>, priors: &Bound<'_, PyDict>) -> PyResult<()> {
        let mut children = Vec::with_capacity(priors.len());
        for (mv, p) in priors.iter() {
            children.push(Edge::Pending(mv.unbind(), p.extract()?));
        }
        let mut n = slf.try_borrow_mut()?;
        n.children = children;
        n.is_expanded = true;
        Ok(())
    }

    pub(crate) fn adjust_loss(slf: &Bound<'_, Self>, delta: i32) {
        Self::update_path(slf, |n| {
            n.virtual_loss = (n.virtual_loss + delta as i64).max(0)
        });
    }

    pub(crate) fn backup(slf: &Bound<'_, Self>, mut value: f64) {
        Self::update_path(slf, |n| {
            n.visit_count += 1;
            n.total_value -= value;
            value = -value;
        });
    }

    #[pyo3(signature=(check_q=true))]
    fn leaders(slf: &Bound<'_, Self>, check_q: bool) -> PyResult<[Option<Py<Node>>; 3]> {
        let py = slf.py();
        let mut root = slf.try_borrow_mut()?;
        let mut leaders = [None, None, None];
        let (mut first, mut second) = (-1, -1);
        for edge in &mut root.children {
            let c = edge.activate(slf)?;
            let visits = c.borrow(py).visit_count;
            if visits > first {
                leaders[1] = leaders[0].take();
                leaders[0] = Some(c.clone_ref(py));
                second = first;
                first = visits;
            } else if visits > second {
                leaders[1] = Some(c.clone_ref(py));
                second = visits;
            }
        }
        if check_q {
            if let Some(top) = &leaders[0] {
                let mut high = top.borrow(py).q_value() + 0.01;
                let minimum = ((root.visit_count as f64 * 0.025).ceil() as i64).max(8);
                for edge in &mut root.children {
                    let c = edge.activate(slf)?;
                    let child = c.borrow(py);
                    if child.visit_count >= minimum && child.q_value() > high {
                        high = child.q_value();
                        leaders[2] = Some(c.clone_ref(py));
                    }
                }
            }
        }
        Ok(leaders)
    }
}
