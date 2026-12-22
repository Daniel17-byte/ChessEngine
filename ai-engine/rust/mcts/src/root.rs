//! Root lifecycle and stable move ordering shared by play, pondering and self-play.
use crate::control::{prior, score, visits};
use pyo3::{
    prelude::*,
    types::{PyDict, PyList, PySet, PySlice},
};

#[pyfunction]
pub fn advance_root(engine: &Bound<'_, PyAny>, mv: &Bound<'_, PyAny>) -> PyResult<()> {
    let root = engine.getattr("_root")?;
    if root.is_none() || !engine.getattr("reuse_tree")?.is_truthy()? {
        return Ok(());
    }
    for child in root.getattr("children")?.try_iter()? {
        let child = child?;
        if !child.getattr("move")?.eq(mv)? {
            continue;
        }
        let next = if child.is_instance_of::<crate::arena::ArenaNode>() {
            if child.getattr("arena_size")?.extract::<usize>()? >= 32768 {
                child.call_method0("detached")?
            } else {
                child.call_method0("detach_parent")?;
                child
            }
        } else {
            child.setattr("parent", engine.py().None())?;
            child
        };
        engine.setattr("_root", next)?;
        return engine.setattr("_root_key", engine.py().None());
    }
    engine.call_method0("reset_tree")?;
    Ok(())
}

#[pyfunction]
pub fn acquire_root<'py>(
    py: Python<'py>,
    engine: &Bound<'py, PyAny>,
    board: &Bound<'py, PyAny>,
    noise: bool,
    arena: bool,
    add_noise: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let key = engine.call_method1("_position_key", (board,))?;
    let expected = engine.getattr("_expected")?;
    if !expected.is_none() {
        engine.setattr("_expected", py.None())?;
        let stack = board.getattr("move_stack")?;
        if !noise
            && stack.is_truthy()?
            && stack
                .get_item(PySlice::new(py, 0, -1, 1))?
                .eq(expected.getattr("move_stack")?)?
        {
            let reply = board.call_method0("peek")?;
            if expected.getattr("legal_moves")?.contains(&reply)? {
                expected.call_method1("push", (&reply,))?;
                if expected
                    .call_method0("fen")?
                    .eq(board.call_method0("fen")?)?
                    && expected
                        .call_method0("root")?
                        .call_method0("fen")?
                        .eq(board.call_method0("root")?.call_method0("fen")?)?
                {
                    engine.call_method1("advance", (reply,))?;
                    if !engine.getattr("_root")?.is_none() {
                        engine.setattr("_root_key", &key)?;
                    }
                }
            }
        }
    }
    let reuse = engine.getattr("reuse_tree")?.is_truthy()?;
    let old = engine.getattr("_root")?;
    let reused = reuse && !old.is_none() && engine.getattr("_root_key")?.eq(&key)?;
    let root = if reused {
        old
    } else {
        if reuse && !old.is_none() {
            engine.call_method0("reset_tree")?;
        }
        engine
            .getattr("rust")?
            .getattr(if arena { "ArenaNode" } else { "Node" })?
            .call0()?
    };
    if !root.getattr("is_expanded")?.is_truthy()? {
        let cache = engine.getattr("_cache")?;
        let table = cache
            .getattr("table")
            .ok()
            .and_then(|v| v.downcast_into::<crate::table::Predictions>().ok());
        let mut prediction = if let Some(t) = &table {
            t.try_borrow()?
                .get(py, key.extract()?)
                .map(|v| v.into_bound(py))
                .unwrap_or_else(|| py.None().into_bound(py))
        } else {
            cache.call_method1("get", (&key,))?
        };
        if !reused {
            let name = if prediction.is_none() {
                "cache_misses"
            } else {
                "cache_hits"
            };
            engine.setattr(name, engine.getattr(name)?.extract::<usize>()? + 1)?;
        }
        if prediction.is_none() {
            #[cfg(all(target_os = "macos", feature = "buffer"))]
            if let Some(t) = table.as_ref().filter(|_| !noise) {
                let model = engine.call_method1("_root_coreml", (board,))?;
                if let Ok(net) = model.downcast::<crate::coreml::CoreML>() {
                    let k = key.extract::<crate::Position>()?;
                    let mut buffers = crate::coreml::Buffers::default();
                    net.get().evaluate(py, &[k], false, &mut buffers)?;
                    let policy = engine
                        .call_method0("_policy")?
                        .downcast_into::<crate::policy::Policy>()?;
                    let mut data = t.try_borrow_mut()?;
                    policy.get().pack(
                        py,
                        &mut data,
                        vec![k],
                        buffers.policy.len(),
                        |i| buffers.policy[i],
                        |_| f64::from(buffers.values[0]),
                        None,
                    )?;
                    prediction = data
                        .get(py, k)
                        .ok_or_else(|| {
                            pyo3::exceptions::PyKeyError::new_err("Missing root prediction")
                        })?
                        .into_bound(py);
                }
            }
            if prediction.is_none() {
                engine.call_method1("_evaluate_batch", (PyList::new(py, [(board, &key)])?,))?;
                prediction = cache.get_item(&key)?;
            }
        }
        if !noise && prediction.is_instance_of::<crate::policy::Packed>() {
            let packed = prediction.downcast::<crate::policy::Packed>()?.get();
            if let Ok(node) = root.downcast::<crate::tree::Node>() {
                crate::tree::Node::expand_packed(node, packed)?;
            } else {
                root.downcast::<crate::arena::ArenaNode>()?
                    .try_borrow()?
                    .add(&packed.moves);
            }
        } else {
            if prediction.is_instance_of::<crate::policy::Packed>() {
                prediction = cache.get_item(&key)?;
            }
            let mut priors = prediction.get_item(0)?;
            if noise {
                priors = add_noise.call1((priors, 0.3, 0.25, engine.getattr("rng")?))?;
            }
            root.call_method1("expand", (priors,))?;
        }
    } else if noise {
        let children = root.getattr("children")?;
        let priors = PyDict::new(py);
        for child in children.try_iter()? {
            let child = child?;
            priors.set_item(child.getattr("move")?, prior(&child)?)?;
        }
        let noisy = add_noise.call1((priors, 0.3, 0.25, engine.getattr("rng")?))?;
        for child in children.try_iter()? {
            let child = child?;
            child.setattr("prior", noisy.get_item(child.getattr("move")?)?)?;
        }
    }
    if reuse && !reused {
        engine.setattr("_root", &root)?;
        engine.setattr("_root_key", key)?;
    }
    Ok(root)
}

pub struct Row<'py> {
    pub node: Bound<'py, PyAny>,
    pub mv: Bound<'py, PyAny>,
    pub count: usize,
    pub q: f64,
    pub p: f64,
}
pub fn rows<'py>(root: &Bound<'py, PyAny>) -> PyResult<Vec<Row<'py>>> {
    root.getattr("children")?
        .try_iter()?
        .map(|n| {
            let node = n?;
            Ok(Row {
                mv: node.getattr("move")?,
                count: visits(&node)?,
                q: score(&node)?,
                p: prior(&node)?,
                node,
            })
        })
        .collect()
}
pub fn order<'py>(r: &[Row<'py>]) -> Vec<Bound<'py, PyAny>> {
    let mut ids: Vec<_> = (0..r.len()).collect();
    ids.sort_by(|&i, &j| {
        r[j].count.cmp(&r[i].count).then_with(|| {
            r[j].p
                .partial_cmp(&r[i].p)
                .unwrap_or(std::cmp::Ordering::Equal)
        })
    });
    ids.into_iter().map(|i| r[i].mv.clone()).collect()
}
#[pyfunction]
pub fn root_order<'py>(root: &Bound<'py, PyAny>) -> PyResult<Vec<Bound<'py, PyAny>>> {
    Ok(order(&rows(root)?))
}
#[pyfunction]
pub fn visit_policy<'py>(root: &Bound<'py, PyAny>) -> PyResult<(Bound<'py, PyDict>, f64)> {
    let d = PyDict::new(root.py());
    for r in rows(root)? {
        d.set_item(r.mv, r.count)?;
    }
    Ok((d, -score(root)?))
}
pub fn rejected<'py>(py: Python<'py>, r: &[Row<'py>]) -> PyResult<Bound<'py, PySet>> {
    let set = PySet::empty(py)?;
    for v in r {
        if v.count > 0 && v.q < 0. {
            set.add(&v.mv)?;
        }
    }
    Ok(set)
}
pub fn report<'py>(
    py: Python<'py>,
    r: &[Row<'py>],
    candidates: &Bound<'py, PyAny>,
    stats: &Bound<'py, PyAny>,
) -> PyResult<()> {
    let worst = PyDict::new(py);
    let votes = PyDict::new(py);
    let round = py.import("builtins")?.getattr("round")?;
    for v in r {
        if !candidates.contains(&v.mv)? {
            continue;
        }
        let uci = v.mv.call_method0("uci")?;
        votes.set_item(&uci, (v.count, round.call1((v.q, 3))?))?;
        let mut high = f64::NEG_INFINITY;
        let mut selected = None;
        for child in v.node.getattr("children")?.try_iter()? {
            let child = child?;
            if visits(&child)? < 3 {
                continue;
            }
            let q = score(&child)?;
            if q > high {
                high = q;
                selected = Some(child);
            }
        }
        if let Some(reply) = selected.filter(|_| high + v.q >= 0.10) {
            worst.set_item(
                uci,
                (
                    reply.getattr("move")?.call_method0("uci")?,
                    round.call1((-high, 4))?,
                ),
            )?;
        }
    }
    stats.set_item("root", votes)?;
    stats.set_item("worst", worst)
}
