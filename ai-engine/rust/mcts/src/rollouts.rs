//! One search owns these snapshots. Nodes are identified by object identity,
//! never by FEN: transpositions can have different repetition histories.
use crate::arena::ArenaNode;
use crate::{table::Predictions, tree::Node};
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
    #[cfg(feature = "syzygy")]
    syzygy: Option<Py<crate::syzygy::Syzygy>>,
    #[cfg(feature = "syzygy")]
    outcomes: HashMap<(crate::Position, u32), Option<i32>>,
    direct: Option<(
        Py<crate::policy::Policy>,
        Option<Py<crate::workers::LeafPool>>,
        bool,
    )>,
    #[cfg(all(target_os = "macos", feature = "buffer"))]
    coreml: Option<Py<crate::coreml::CoreML>>,
    #[cfg(all(target_os = "macos", feature = "buffer"))]
    buffers: crate::coreml::Buffers,
    fast: bool,
    workers: Option<crate::paths::Paths>,
    extension_origins: u64,
    promotions_only: bool,
    line: Option<crate::board::Line>,
    snapshots: HashMap<usize, (Py<PyAny>, Py<PyAny>)>,
}

#[pymethods]
impl Rollouts {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    #[cfg(feature = "syzygy")]
    fn set_syzygy(&mut self, tb: Py<crate::syzygy::Syzygy>) {
        self.syzygy = Some(tb);
        self.outcomes.clear();
    }

    fn enable_pipeline(&mut self, extension_origins: u64) {
        self.promotions_only = false;
        self.extension_origins = extension_origins;
        self.fast = self.line.is_some();
    }

    fn direct_batches(
        &mut self,
        policy: Py<crate::policy::Policy>,
        delta: bool,
        pool: Option<Py<crate::workers::LeafPool>>,
    ) {
        self.direct = Some((policy, pool, delta));
    }

    #[cfg(all(target_os = "macos", feature = "buffer"))]
    fn connect_coreml(&mut self, model: Py<crate::coreml::CoreML>) {
        self.coreml = Some(model);
    }

    #[cfg(all(target_os = "macos", feature = "buffer"))]
    fn coreml_chunk(&mut self, size: usize) -> PyResult<()> {
        if size > 128 {
            return Err(pyo3::exceptions::PyValueError::new_err(
                "CoreML chunk exceeds 128",
            ));
        }
        self.buffers.chunk = size;
        Ok(())
    }

    #[cfg(all(target_os = "macos", feature = "buffer"))]
    fn coreml_overlaps(&self) -> usize {
        self.buffers.overlaps
    }

    fn promotion_extension(&mut self, enabled: bool) {
        self.promotions_only = enabled;
    }

    fn parallel(&mut self, count: usize) -> PyResult<()> {
        if !(2..=8).contains(&count) || !self.fast {
            return Err(pyo3::exceptions::PyValueError::new_err(
                "Expected native board and 2..8 workers",
            ));
        }
        self.workers = Some(crate::paths::Paths::new(
            self.line
                .as_ref()
                .ok_or_else(|| pyo3::exceptions::PyValueError::new_err("Missing root"))?,
            count,
        )?);
        Ok(())
    }

    fn set_board(
        &mut self,
        keys: Vec<crate::Position>,
        half: u32,
        full: u32,
        promoted: u64,
        threefold: bool,
    ) -> bool {
        self.fast = false;
        self.workers = None;
        self.line = crate::board::Line::new(keys, half, full, promoted, threefold);
        self.line.is_some()
    }

    fn __len__(&self) -> usize {
        self.snapshots.len()
    }

    #[allow(clippy::too_many_arguments)]
    #[pyo3(signature=(engine,root,history,key,budget,competitive,deadline,clock,cancel,callback))]
    fn run<'py>(
        &mut self,
        py: Python<'py>,
        engine: &Bound<'py, PyAny>,
        root: &Bound<'py, PyAny>,
        history: &Bound<'py, PyAny>,
        key: crate::Position,
        budget: usize,
        competitive: bool,
        deadline: Option<f64>,
        clock: &Bound<'py, PyAny>,
        cancel: Option<&Bound<'py, PyAny>>,
        callback: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<usize> {
        crate::control::run(
            self,
            py,
            engine,
            root,
            history,
            key,
            budget,
            competitive,
            deadline,
            clock,
            cancel,
            callback,
        )
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) fn batch<'py>(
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
        let arena = root.downcast::<ArenaNode>().ok().filter(|_| self.fast);
        let typed = self.fast && (arena.is_some() || root.is_instance_of::<Node>());
        let adjust = |node: &Bound<'py, PyAny>, delta: i32| -> PyResult<()> {
            if arena.is_some() {
                node.downcast::<ArenaNode>()?
                    .try_borrow()?
                    .adjust_loss(delta as i64);
            } else {
                Node::adjust_loss(node.downcast::<Node>()?, delta);
            }
            Ok(())
        };
        let apply = |node: &Bound<'py, PyAny>, p: &Bound<'py, PyAny>| -> PyResult<()> {
            if arena.is_some() {
                node.downcast::<ArenaNode>()?.try_borrow()?.apply(p)
            } else {
                Node::apply_prediction(node.downcast::<Node>()?, p)
            }
        };
        let root_c: f64 = root_puct.extract()?;
        let c: f64 = puct.extract()?;
        let select = |node: &Bound<'py, PyAny>, at_root: bool| -> PyResult<Bound<'py, PyAny>> {
            if typed {
                return Ok(Node::best_child(
                    node.downcast::<Node>()?,
                    if at_root { root_c } else { c },
                )?
                .into_bound(py)
                .into_any());
            }
            node.call_method1(
                intern!(py, "best_child"),
                (if at_root { &root_puct } else { &puct },),
            )
        };
        let cache = engine.getattr(intern!(py, "_cache"))?;
        let native_table = if typed && cache.hasattr(intern!(py, "table"))? {
            cache
                .getattr(intern!(py, "table"))?
                .downcast_into::<Predictions>()
                .ok()
        } else {
            None
        };
        let mut hits = 0usize;
        let forced_len = forced.len()?;
        let mut done = 0;
        let mut pending = Vec::new();
        let mut seen = HashSet::new();
        let config = self
            .direct
            .as_ref()
            .filter(|_| native_table.is_some())
            .map(|(p, w, d)| (p.clone_ref(py), w.as_ref().map(|x| x.clone_ref(py)), *d));
        let direct = config.as_ref();
        let mut keys = Vec::new();
        let mut unique = HashSet::new();
        let mut positions = direct.is_none().then(|| PyDict::new(py));
        let mut path = Vec::new();
        let mut reservations = Vec::new();
        let result = (|| -> PyResult<()> {
            let select_path =
                |state: &Self, slot: usize, path: &mut Vec<Bound<'py, PyAny>>| -> PyResult<_> {
                    let mut node = root.clone();
                    let mut base = history.clone();
                    path.clear();
                    let mut depth = 0;
                    loop {
                        let expanded = if typed {
                            node.downcast::<Node>()?.try_borrow()?.has_children()
                        } else {
                            node.getattr(intern!(py, "is_expanded"))?.is_truthy()?
                                && node.getattr(children)?.is_truthy()?
                        };
                        if !expanded {
                            break;
                        }
                        node = if depth == 0 && slot < forced_len {
                            forced.get_item(slot)?
                        } else if let (1, Some(c)) = (depth, coverage) {
                            let reply = c.call_method1(intern!(py, "select"), (&node,))?;
                            if reply.is_none() {
                                select(&node, false)?
                            } else {
                                reply
                            }
                        } else {
                            select(&node, depth == 0)?
                        };
                        depth += 1;
                        if state.line.is_some() {
                            path.push(node.clone());
                        } else if let Some((_, snapshot)) =
                            state.snapshots.get(&(node.as_ptr() as usize))
                        {
                            base = snapshot.bind(py).clone();
                            path.clear();
                        } else {
                            path.push(node.clone());
                        }
                    }
                    Ok((node, base, depth))
                };
            let arena_path = |slot: usize| -> PyResult<_> {
                let child = if slot < forced_len {
                    Some(forced.get_item(slot)?)
                } else {
                    None
                };
                let (leaf, moves) =
                    arena
                        .unwrap()
                        .try_borrow()?
                        .select(py, child.as_ref(), coverage, root_c, c)?;
                let id = leaf.index();
                Ok((Bound::new(py, leaf)?.into_any(), moves, id))
            };
            let mut reserved = Vec::new();
            let mut outcomes = Vec::new();
            if let Some(workers) = self.workers.as_ref().filter(|_| typed && count >= 16) {
                let can_split = arena.is_some()
                    && forced_len == 0
                    && match coverage {
                        None => true,
                        Some(q) => q.getattr(intern!(py, "allowance"))?.extract::<i64>()? <= 0,
                    };
                if can_split {
                    let root_handle = arena.unwrap().try_borrow()?.clone();
                    for (leaf, outcome) in workers.select(py, root_handle, count, root_c, c)? {
                        seen.insert(leaf.index());
                        let node = Bound::new(py, leaf)?.into_any();
                        adjust(&node, 1)?;
                        reservations.push(node.clone());
                        reserved.push(node);
                        outcomes.push(outcome);
                    }
                }
                // Root collisions are common. Fill remaining slots using the
                // actual leaf reservations before asking the network for a batch.
                if reserved.len() < count {
                    let mut steps = Vec::new();
                    for slot in reserved.len()..count {
                        let (node, moves, id) = if arena.is_some() {
                            arena_path(slot)?
                        } else {
                            let (node, _, _) = select_path(self, slot, &mut path)?;
                            let id = node.as_ptr() as usize;
                            (
                                node,
                                path.iter().map(Node::step).collect::<PyResult<Vec<_>>>()?,
                                id,
                            )
                        };
                        if !seen.insert(id) {
                            break;
                        }
                        steps.push(moves);
                        adjust(&node, 1)?;
                        reservations.push(node.clone());
                        reserved.push(node);
                    }
                    if !steps.is_empty() {
                        outcomes.extend(workers.run(py, steps)?);
                    }
                }
                seen.clear();
            }
            let parallel = !reserved.is_empty();
            for slot in 0..if parallel { reserved.len() } else { count } {
                let mut raw = None;
                let (node, base, depth) = if parallel {
                    (reserved[slot].clone(), history.clone(), 0)
                } else if arena.is_some() {
                    let (leaf, moves, _) = arena_path(slot)?;
                    raw = Some(moves);
                    (leaf, history.clone(), 0)
                } else {
                    select_path(self, slot, &mut path)?
                };
                let id = if arena.is_some() {
                    node.downcast::<ArenaNode>()?.try_borrow()?.index()
                } else {
                    node.as_ptr() as usize
                };
                let native = if parallel {
                    Some(outcomes[slot])
                } else if let Some(moves) = raw {
                    Some(self.line.as_mut().unwrap().replay(&moves)?)
                } else {
                    self.line
                        .as_mut()
                        .map(|line| line.follow(py, &path))
                        .transpose()?
                };
                let mut raw_key = None;
                let (board, key) = if let Some((key, half, full, promoted, terminal)) = native {
                    #[cfg(feature = "syzygy")]
                    let terminal = if terminal.is_none()
                        && key.9 == 0
                        && (key.6 | key.7).count_ones() <= 7
                    {
                        if let Some(tb) = &self.syzygy {
                            let tb = tb.get();
                            let exact = *self
                                .outcomes
                                .entry((key, half))
                                .or_insert_with(|| py.allow_threads(|| tb.outcome(key, half)));
                            if exact.is_some() {
                                let name = intern!(py, "last_table_hits");
                                engine
                                    .setattr(name, engine.getattr(name)?.extract::<usize>()? + 1)?;
                            }
                            exact.map(f64::from)
                        } else {
                            None
                        }
                    } else {
                        terminal
                    };
                    if let Some(value) = terminal {
                        if arena.is_some() {
                            node.downcast::<ArenaNode>()?.try_borrow()?.backup(value);
                        } else if typed {
                            Node::backup(node.downcast::<Node>()?, value);
                        } else {
                            engine.call_method1(intern!(py, "_backpropagate"), (&node, value))?;
                        }
                        done += 1;
                        continue;
                    }
                    // Preserve exact clocks and promoted bits for Syzygy and
                    // policy extensions that evaluate moves on a Python board.
                    let us = if key.8 { key.6 } else { key.7 };
                    // A missing promotion requires our pawn on the penultimate rank.
                    let candidates = if self.promotions_only {
                        us & key.0 & if key.8 { 0xff << 48 } else { 0xff << 8 }
                    } else {
                        us
                    };
                    let needs_board = !self.fast
                        || (key.6 | key.7).count_ones() <= 7
                        || self.extension_origins & candidates != 0;
                    // Preserve terminal and tablebase precedence over neural hits.
                    if let Some(table) = native_table.as_ref().filter(|_| !needs_board) {
                        let cached = table.try_borrow()?.get(py, key);
                        if let Some(prediction) = cached {
                            apply(&node, prediction.bind(py))?;
                            hits += 1;
                            done += 1;
                            continue;
                        }
                    }
                    if direct.is_some() && !needs_board {
                        raw_key = Some(key);
                        (py.None().into_bound(py), py.None().into_bound(py))
                    } else {
                        let key = key.into_pyobject(py)?;
                        let board = if needs_board {
                            engine.call_method1(
                                intern!(py, "_leaf_board"),
                                (&key, half, full, promoted),
                            )?
                        } else {
                            py.None().into_bound(py)
                        };
                        let resolved = if native_table.is_some() && !needs_board {
                            key.into_any()
                        } else {
                            engine.call_method1(
                                intern!(py, "_resolve_nonterminal"),
                                (&node, &board, tables, &key),
                            )?
                        };
                        (board, resolved)
                    }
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
                if raw_key.is_none() && key.is_none() {
                    done += 1;
                    continue;
                }
                if !seen.insert(id) {
                    break;
                }
                // Keep insertion order even when transpositions share a prediction.
                // A special board switches the whole batch back to the Python path.
                if let Some(k) = raw_key {
                    if let Some(dict) = &positions {
                        dict.call_method1(intern!(py, "setdefault"), (k, py.None()))?;
                    } else if unique.insert(k) {
                        keys.push(k);
                    }
                } else {
                    if positions.is_none() {
                        let dict = PyDict::new(py);
                        for k in keys.drain(..) {
                            dict.set_item(k, py.None())?;
                        }
                        positions = Some(dict);
                    }
                    positions
                        .as_ref()
                        .unwrap()
                        .call_method1(intern!(py, "setdefault"), (&key, &board))?;
                }
                if typed {
                    if !parallel {
                        adjust(&node, 1)?;
                        reservations.push(node.clone());
                    }
                } else {
                    engine.call_method1(intern!(py, "_apply_virtual_loss"), (&node,))?;
                }
                pending.push((node, key, raw_key));
            }
            if !pending.is_empty() {
                if let Some(event) = cancel {
                    if event.call_method0(intern!(py, "is_set"))?.is_truthy()? {
                        return Err(PyTimeoutError::new_err(()));
                    }
                }
                if let Some(positions) = positions {
                    let items = PyList::new(py, positions.iter().map(|(key, b)| (b, key)))?;
                    let evaluate = if self.fast {
                        intern!(py, "_evaluate_native")
                    } else {
                        intern!(py, "_evaluate_batch")
                    };
                    engine.call_method1(evaluate, (items,))?;
                } else if let (Some((policy, pool, delta)), Some(table)) = (direct, &native_table) {
                    let task = if let Some(pool) = pool.as_ref().filter(|_| keys.len() >= 16) {
                        Some(Py::new(
                            py,
                            pool.bind(py).try_borrow()?.submit(py, keys.clone())?,
                        )?)
                    } else {
                        None
                    };
                    #[cfg(all(target_os = "macos", feature = "buffer"))]
                    if let Some(model) = &self.coreml {
                        model.get().evaluate(py, &keys, *delta, &mut self.buffers)?;
                        let logits = &self.buffers.policy;
                        let values = &self.buffers.values;
                        let width = logits.len() / keys.len();
                        let task = task.as_ref().map(|t| t.bind(py).try_borrow()).transpose()?;
                        let mut cache = table.try_borrow_mut()?;
                        return policy.get().pack(
                            py,
                            &mut cache,
                            keys,
                            width,
                            |i| logits[i],
                            |i| f64::from(values[i]),
                            task.as_deref(),
                        );
                    }
                    let encode = if *delta {
                        crate::features::encode_delta
                    } else {
                        crate::features::encode_batch
                    };
                    let input = encode(py, keys.clone())?;
                    let output =
                        engine.call_method1(intern!(py, "_predict_planes"), (input, keys.len()))?;
                    let logits = output.get_item(0)?;
                    let values = output.get_item(1)?.extract()?;
                    let task = task.as_ref().map(|t| t.bind(py).try_borrow()).transpose()?;
                    policy
                        .get()
                        .store(py, table.try_borrow_mut()?, keys, &logits, values, task)?;
                }
            }
            Ok(())
        })();
        for node in reservations {
            adjust(&node, -1)?;
        }
        if !typed {
            for (node, _, _) in &pending {
                engine.call_method1(intern!(py, "_revert_virtual_loss"), (node,))?;
            }
        }
        if hits != 0 {
            let previous = engine
                .getattr(intern!(py, "cache_hits"))?
                .extract::<usize>()?;
            engine.setattr(intern!(py, "cache_hits"), previous + hits)?;
        }
        result?;
        let misses = engine
            .getattr(intern!(py, "cache_misses"))?
            .extract::<usize>()?;
        engine.setattr(intern!(py, "cache_misses"), misses + pending.len())?;
        for (node, key, raw_key) in &pending {
            let prediction = if let Some(table) = &native_table {
                table
                    .try_borrow()?
                    .get(
                        py,
                        match raw_key {
                            Some(k) => *k,
                            None => key.extract()?,
                        },
                    )
                    .ok_or_else(|| {
                        pyo3::exceptions::PyKeyError::new_err("Missing MCTS prediction")
                    })?
                    .into_bound(py)
            } else {
                cache.get_item(key)?
            };
            if typed {
                apply(node, &prediction)?;
                continue;
            }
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

// This entry point owns the runner for the entire call. None is returned
// exclusively before any simulation, when a history cannot be represented.
#[pyfunction]
#[pyo3(signature=(engine,root,history,budget,competitive,deadline,clock,cancel,callback,tables,policy,coreml))]
pub fn simulate<'py>(
    py: Python<'py>,
    engine: &Bound<'py, PyAny>,
    root: &Bound<'py, PyAny>,
    history: &Bound<'py, PyAny>,
    budget: usize,
    competitive: bool,
    deadline: Option<f64>,
    clock: &Bound<'py, PyAny>,
    cancel: Option<&Bound<'py, PyAny>>,
    callback: Option<&Bound<'py, PyAny>>,
    tables: &Bound<'py, PyAny>,
    policy: Option<Py<crate::policy::Policy>>,
    coreml: &Bound<'py, PyAny>,
) -> PyResult<Option<usize>> {
    let mut runner = Rollouts::default();
    let cursor = history.call_method0("copy")?;
    let key = engine
        .call_method1("_position_key", (history,))?
        .extract::<crate::Position>()?;
    let mut keys = vec![key];
    while cursor.getattr("move_stack")?.is_truthy()? {
        cursor.call_method0("pop")?;
        keys.push(
            engine
                .call_method1("_position_key", (&cursor,))?
                .extract()?,
        );
    }
    keys.reverse();
    if !runner.set_board(
        keys,
        history.getattr("halfmove_clock")?.extract()?,
        history.getattr("fullmove_number")?.extract()?,
        history.getattr("promoted")?.extract()?,
        engine.getattr("draw_on_threefold")?.is_truthy()?,
    ) {
        return Ok(None);
    }
    #[cfg(feature = "syzygy")]
    if !tables.is_none() {
        runner.set_syzygy(tables.extract()?);
    }
    #[cfg(not(feature = "syzygy"))]
    let _ = tables;
    let extension = engine.getattr("extension")?;
    let mut origins = 0;
    if extension.is_truthy()? {
        if !engine.call_method0("_native_promotions")?.is_truthy()? {
            origins = extension.getattr("origins")?.extract()?;
        }
        if engine.getattr("compact_policy")?.is_truthy()? {
            runner.promotion_extension(extension.getattr("promotions_only")?.is_truthy()?);
        }
    }
    runner.extension_origins = origins;
    runner.fast = true;
    if let Some(policy) = policy {
        runner.direct_batches(
            policy,
            engine.getattr("incremental")?.is_truthy()?,
            engine.getattr("leaf_pool")?.extract()?,
        );
        #[cfg(all(target_os = "macos", feature = "buffer"))]
        if !coreml.is_none() {
            runner.connect_coreml(coreml.extract()?);
            runner.coreml_chunk(engine.getattr("coreml_chunk")?.extract()?)?;
        }
        #[cfg(not(all(target_os = "macos", feature = "buffer")))]
        let _ = coreml;
    }
    let workers = engine.getattr("tree_workers")?.extract::<usize>()?;
    if workers > 1 {
        runner.parallel(workers)?;
    }
    for k in [
        "last_native_board",
        "last_native_pipeline",
        "last_native_control",
        "last_native_runner",
    ] {
        engine.setattr(k, true)?;
    }
    let count = crate::control::run(
        &mut runner,
        py,
        engine,
        root,
        history,
        key,
        budget,
        competitive,
        deadline,
        clock,
        cancel,
        callback,
    )?;
    #[cfg(all(target_os = "macos", feature = "buffer"))]
    engine.setattr("last_coreml_overlaps", runner.coreml_overlaps())?;
    Ok(Some(count))
}
