//! One search owns these snapshots. Nodes are identified by object identity,
//! never by FEN: transpositions can have different repetition histories.
use pyo3::{
    exceptions::PyTimeoutError,
    intern,
    prelude::*,
    types::{PyDict, PyList},
};
use std::collections::{HashMap, HashSet};

#[pyclass]
#[derive(Default)]
pub struct Rollouts {
    // Keep a strong reference to each node so its address cannot be recycled.
    line: Option<crate::board::Line>,
    snapshots: HashMap<usize, (Py<PyAny>, Py<PyAny>)>,
}

#[pymethods]
impl Rollouts {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn set_board(
        &mut self,
        keys: Vec<crate::Position>,
        half: u32,
        full: u32,
        promoted: u64,
        threefold: bool,
    ) -> bool {
        self.line = crate::board::Line::new(keys, half, full, promoted, threefold);
        self.line.is_some()
    }

    fn __len__(&self) -> usize {
        self.snapshots.len()
    }

    #[allow(clippy::too_many_arguments)]
    fn batch<'py>(
        &mut self,
        py: Python<'py>,
        engine: &Bound<'py, PyAny>,
        root: &Bound<'py, PyAny>,
        history: &Bound<'py, PyAny>,
        count: usize,
        forced: &Bound<'py, PyAny>,
        coverage: Option<&Bound<'py, PyAny>>,
        tables: &Bound<'py, PyDict>,
        cancel: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<(usize, bool)> {
        let root_puct = engine.getattr(intern!(py, "last_puct"))?;
        let puct = engine.getattr(intern!(py, "c_puct"))?;
        let resolve = engine.getattr(intern!(py, "_resolve_leaf"))?;
        let children = if root.is_instance_of::<crate::tree::Node>() {
            intern!(py, "has_children")
        } else {
            intern!(py, "children")
        };
        let forced_len = forced.len()?;
        let mut done = 0;
        let mut pending = Vec::new();
        let mut seen = HashSet::new();
        let positions = PyDict::new(py);
        let mut path = Vec::new();
        let result = (|| -> PyResult<()> {
            for slot in 0..count {
                let mut node = root.clone();
                let mut base = history;
                path.clear();
                let mut depth = 0;
                while node.getattr(intern!(py, "is_expanded"))?.is_truthy()?
                    && node.getattr(children)?.is_truthy()?
                {
                    node = if depth == 0 && slot < forced_len {
                        forced.get_item(slot)?
                    } else if let (1, Some(c)) = (depth, coverage) {
                        let reply = c.call_method1(intern!(py, "select"), (&node,))?;
                        if reply.is_none() {
                            node.call_method1(intern!(py, "best_child"), (&puct,))?
                        } else {
                            reply
                        }
                    } else {
                        node.call_method1(
                            intern!(py, "best_child"),
                            (if depth == 0 { &root_puct } else { &puct },),
                        )?
                    };
                    depth += 1;
                    if self.line.is_some() {
                        path.push(node.clone());
                    } else if let Some((_, snapshot)) =
                        self.snapshots.get(&(node.as_ptr() as usize))
                    {
                        base = snapshot.bind(py);
                        path.clear();
                    } else {
                        path.push(node.clone());
                    }
                }
                let id = node.as_ptr() as usize;
                let native = self
                    .line
                    .as_mut()
                    .map(|line| line.follow(py, &path))
                    .transpose()?;
                let (board, key) = if let Some((key, half, full, promoted, terminal)) = native {
                    if let Some(value) = terminal {
                        engine.call_method1(intern!(py, "_backpropagate"), (&node, value))?;
                        done += 1;
                        continue;
                    }
                    let key = key.into_pyobject(py)?;
                    let board = engine
                        .call_method1(intern!(py, "_leaf_board"), (&key, half, full, promoted))?;
                    let resolved = engine.call_method1(
                        intern!(py, "_resolve_nonterminal"),
                        (&node, &board, tables, &key),
                    )?;
                    (board, resolved)
                } else {
                    let board = if path.is_empty() {
                        base.clone()
                    } else {
                        let b = base.call_method0(intern!(py, "copy"))?;
                        for child in &path {
                            b.call_method1(
                                intern!(py, "push"),
                                (child.getattr(intern!(py, "move"))?,),
                            )?;
                        }
                        // Bound retained history even in long searches.
                        if depth <= 12 && self.snapshots.len() < 512 {
                            self.snapshots
                                .insert(id, (node.clone().unbind(), b.clone().unbind()));
                        }
                        b
                    };
                    let key = resolve.call1((&node, &board, tables))?;
                    (board, key)
                };
                if key.is_none() {
                    done += 1;
                    continue;
                }
                if !seen.insert(id) {
                    break;
                }
                positions.call_method1(intern!(py, "setdefault"), (&key, &board))?;
                engine.call_method1(intern!(py, "_apply_virtual_loss"), (&node,))?;
                pending.push((node, key));
            }
            if !pending.is_empty() {
                if let Some(event) = cancel {
                    if event.call_method0(intern!(py, "is_set"))?.is_truthy()? {
                        return Err(PyTimeoutError::new_err(()));
                    }
                }
                let items = PyList::new(py, positions.iter().map(|(key, b)| (b, key)))?;
                engine.call_method1(intern!(py, "_evaluate_batch"), (items,))?;
            }
            Ok(())
        })();
        for (node, _) in &pending {
            engine.call_method1(intern!(py, "_revert_virtual_loss"), (node,))?;
        }
        result?;
        let misses = engine
            .getattr(intern!(py, "cache_misses"))?
            .extract::<usize>()?;
        engine.setattr(intern!(py, "cache_misses"), misses + pending.len())?;
        let cache = engine.getattr(intern!(py, "_cache"))?;
        for (node, key) in &pending {
            let prediction = cache.get_item(key)?;
            engine.call_method1(
                intern!(py, "_expand_from_cached"),
                (node, prediction.get_item(0)?),
            )?;
            engine.call_method1(
                intern!(py, "_backpropagate"),
                (node, prediction.get_item(1)?),
            )?;
        }
        Ok((done + pending.len(), !pending.is_empty()))
    }
}
