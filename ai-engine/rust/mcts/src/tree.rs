//! Native tree statistics, with stable child identity for Python root quotas.
use pyo3::{
    class::{PyTraverseError, PyVisit},
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyList},
};

#[pyclass]
#[derive(Default)]
pub struct Node {
    #[pyo3(get, set)]
    parent: Option<Py<Node>>,
    #[pyo3(get)]
    r#move: Option<Py<PyAny>>,
    children: Vec<Py<Node>>,
    #[pyo3(get, set)]
    visit_count: i64,
    #[pyo3(get, set)]
    virtual_loss: i64,
    #[pyo3(get, set)]
    total_value: f64,
    #[pyo3(get, set)]
    prior: f64,
    #[pyo3(get, set)]
    is_expanded: bool,
}

impl Node {
    fn score(&self, c: f64, scale: f64) -> f64 {
        self.q_value() + c * self.prior * scale / (1 + self.visit_count + self.virtual_loss) as f64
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
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.parent)?;
        visit.call(&self.r#move)?;
        for child in &self.children {
            visit.call(child)?;
        }
        Ok(())
    }

    fn __clear__(&mut self) {
        self.parent = None;
        self.children.clear();
        self.r#move = None;
    }

    #[getter]
    fn children<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        PyList::new(py, self.children.iter().map(|c| c.bind(py)))
    }

    #[getter]
    fn q_value(&self) -> f64 {
        let n = self.visit_count + self.virtual_loss;
        if n == 0 {
            0.
        } else {
            (self.total_value - self.virtual_loss as f64) / n as f64
        }
    }

    #[pyo3(signature=(c_puct=1.5))]
    fn best_child(&self, py: Python<'_>, c_puct: f64) -> PyResult<Py<Node>> {
        let scale = ((self.visit_count + self.virtual_loss).max(1) as f64).sqrt();
        let mut best = self
            .children
            .first()
            .ok_or_else(|| PyValueError::new_err("No children"))?;
        let mut high = best.borrow(py).score(c_puct, scale);
        for child in self.children.iter().skip(1) {
            let score = child.borrow(py).score(c_puct, scale);
            if score > high {
                best = child;
                high = score;
            }
        }
        Ok(best.clone_ref(py))
    }

    #[getter]
    fn has_children(&self) -> bool {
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

    fn best_move_by_visits(&self, py: Python<'_>) -> Option<Py<PyAny>> {
        self.leaders(py, false)[0]
            .as_ref()?
            .borrow(py)
            .r#move
            .as_ref()
            .map(|m| m.clone_ref(py))
    }

    fn expand(slf: &Bound<'_, Self>, priors: &Bound<'_, PyDict>) -> PyResult<()> {
        let py = slf.py();
        let mut children = Vec::with_capacity(priors.len());
        for (mv, p) in priors.iter() {
            children.push(Py::new(
                py,
                Self {
                    parent: Some(slf.clone().unbind()),
                    r#move: Some(mv.unbind()),
                    prior: p.extract()?,
                    ..Self::default()
                },
            )?);
        }
        let mut n = slf.try_borrow_mut()?;
        n.children = children;
        n.is_expanded = true;
        Ok(())
    }

    fn adjust_loss(slf: &Bound<'_, Self>, delta: i32) {
        Self::update_path(slf, |n| {
            n.virtual_loss = (n.virtual_loss + delta as i64).max(0)
        });
    }

    fn backup(slf: &Bound<'_, Self>, mut value: f64) {
        Self::update_path(slf, |n| {
            n.visit_count += 1;
            n.total_value -= value;
            value = -value;
        });
    }

    #[pyo3(signature=(check_q=true))]
    fn leaders(&self, py: Python<'_>, check_q: bool) -> [Option<Py<Node>>; 3] {
        let mut leaders = [None, None, None];
        let (mut first, mut second) = (-1, -1);
        for c in &self.children {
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
                let minimum = ((self.visit_count as f64 * 0.025).ceil() as i64).max(8);
                for c in &self.children {
                    let child = c.borrow(py);
                    if child.visit_count >= minimum && child.q_value() > high {
                        high = child.q_value();
                        leaders[2] = Some(c.clone_ref(py));
                    }
                }
            }
        }
        leaders
    }
}
