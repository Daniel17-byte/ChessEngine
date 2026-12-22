//! Store legal priors without allocating a Python Move and dict entry per edge.
use crate::{build, generate, table::Predictions, Position};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyDict};
pub type RawMove = (u8, u8, Option<u8>);

#[pyclass(frozen)]
pub struct Packed {
    pub moves: Vec<(RawMove, f64)>,
    pub value: f64,
}

#[pymethods]
impl Packed {
    pub(crate) fn unpack<'py>(
        &self,
        py: Python<'py>,
        factory: &Bound<'py, PyAny>,
    ) -> PyResult<(Bound<'py, PyDict>, f64)> {
        let dict = PyDict::new(py);
        for &(mv, p) in &self.moves {
            dict.set_item(factory.call1(mv)?, p)?;
        }
        Ok((dict, self.value))
    }
}

fn index((from, to, p): RawMove) -> usize {
    (p.unwrap_or(0) as usize * 64 + from as usize) * 64 + to as usize
}
#[pyclass(frozen)]
pub struct Policy {
    mapping: Vec<usize>,
    #[pyo3(get)]
    trained: Option<usize>,
}

impl Policy {
    // Only synthesize entries explicitly appended to the trained mapping.
    // Calculate their logits relative to the best finite *legal* prediction.
    fn extend(
        &self,
        key: Position,
        width: usize,
        moves: &mut [(RawMove, f64)],
        peak: f64,
    ) -> PyResult<f64> {
        if self.trained != Some(width) {
            return Ok(peak);
        }
        let mut board = None;
        let base = if peak.is_finite() { peak } else { 0. };
        let mut high = peak;
        for (u, score) in moves {
            let idx = self.mapping[index(*u)];
            if idx < width || idx == usize::MAX {
                continue;
            }
            if board.is_none() {
                board = build(key);
            }
            let b = board
                .as_ref()
                .ok_or_else(|| PyValueError::new_err("Invalid extension board"))?;
            let m = crate::tactics::convert(b, *u)
                .filter(|m| b.is_legal(*m))
                .ok_or_else(|| PyValueError::new_err("Invalid extension move"))?;
            let child = crate::tactics::after(b, m);
            let delta = if !child.generate_moves(|_| true) {
                if child.checkers().is_empty() {
                    -8.
                } else {
                    12.
                }
            } else {
                (crate::tactics::see(b, m) as f64 / 400.).clamp(-4., 3.)
            };
            *score = (base + delta) as f32 as f64;
            high = high.max(*score);
        }
        Ok(high)
    }
}

#[pymethods]
impl Policy {
    #[new]
    #[pyo3(signature=(entries, trained=None))]
    fn new(entries: Vec<(RawMove, usize)>, trained: Option<usize>) -> PyResult<Self> {
        let mut mapping = vec![usize::MAX; 6 * 4096];
        for (mv, id) in entries {
            if mv.0 >= 64 || mv.1 >= 64 || mv.2.unwrap_or(0) > 5 {
                return Err(PyValueError::new_err("Invalid move mapping"));
            }
            mapping[index(mv)] = id;
        }
        Ok(Self { mapping, trained })
    }

    // Return a full ranking once per position. For exact ties defer to the
    // originating backend because torch.topk tie order depends on k and device.
    fn rank<'py>(
        &self,
        py: Python<'py>,
        key: Position,
        logits: &Bound<'_, PyAny>,
        factory: &Bound<'_, PyAny>,
    ) -> PyResult<Option<(Bound<'py, pyo3::types::PyList>, Vec<usize>)>> {
        let Some(board) = build(key) else {
            return Ok(None);
        };
        let bytes = logits
            .downcast::<pyo3::types::PyBytes>()
            .ok()
            .map(|b| b.as_bytes());
        #[cfg(feature = "buffer")]
        let view = if bytes.is_none() {
            Some(pyo3::buffer::PyBuffer::<f32>::get(logits)?)
        } else {
            None
        };
        #[cfg(feature = "buffer")]
        let floats = view.as_ref().and_then(|v| v.as_slice(py));
        let width = bytes.map_or(0, |data| data.len() / 4);
        #[cfg(feature = "buffer")]
        let width = floats.map_or(width, |data| data.len());
        if width == 0 || bytes.is_some_and(|b| b.len() % 4 != 0) {
            return Ok(None);
        }
        let mut moves = Vec::new();
        let mut peak = f64::NEG_INFINITY;
        for mv in generate(&board, key.10) {
            let i = self.mapping[index(mv)];
            let mut score = f64::NEG_INFINITY;
            if i < width {
                let read = || {
                    #[cfg(feature = "buffer")]
                    if let Some(data) = floats {
                        return data[i].get();
                    }
                    f32::from_ne_bytes(bytes.unwrap()[i * 4..i * 4 + 4].try_into().unwrap())
                };
                score = read() as f64;
                if !score.is_finite() {
                    return Ok(None);
                }
                peak = peak.max(score);
            }
            moves.push((mv, score));
        }
        self.extend(key, width, &mut moves, peak)?;
        let mut order: Vec<usize> = (0..moves.len())
            .filter(|&i| moves[i].1.is_finite())
            .collect();
        order.sort_unstable_by(|&a, &b| moves[b].1.total_cmp(&moves[a].1));
        if order.windows(2).any(|p| moves[p[0]].1 == moves[p[1]].1) {
            return Ok(None);
        }
        let legal = pyo3::types::PyList::empty(py);
        for (mv, _) in moves {
            legal.append(factory.call1(mv)?)?;
        }
        Ok(Some((legal, order)))
    }

    pub(crate) fn store(
        &self,
        py: Python<'_>,
        mut table: PyRefMut<'_, Predictions>,
        keys: Vec<Position>,
        logits: &Bound<'_, PyAny>,
        values: Vec<f64>,
        task: Option<PyRef<'_, crate::workers::LeafBatch>>,
    ) -> PyResult<()> {
        let n = keys.len();
        let bytes = logits
            .downcast::<pyo3::types::PyBytes>()
            .ok()
            .map(|b| b.as_bytes());
        #[cfg(feature = "buffer")]
        let view = if bytes.is_none() {
            Some(pyo3::buffer::PyBuffer::<f32>::get(logits)?)
        } else {
            None
        };
        #[cfg(feature = "buffer")]
        let floats = match &view {
            Some(buf) => Some(
                buf.as_slice(py)
                    .ok_or_else(|| PyValueError::new_err("Expected contiguous logits"))?,
            ),
            None => None,
        };
        let size = bytes.map_or(0, |b| b.len());
        #[cfg(feature = "buffer")]
        let size = floats.map_or(size, |data| data.len() * 4);
        if n == 0 || size == 0 || values.len() != n || size % (4 * n) != 0 {
            return Err(PyValueError::new_err("Invalid prediction shape"));
        }
        let width = size / n;
        let read = |offset: usize| {
            #[cfg(feature = "buffer")]
            if let Some(data) = floats {
                return data[offset / 4].get();
            }
            f32::from_ne_bytes(bytes.unwrap()[offset..offset + 4].try_into().unwrap())
        };
        self.pack(
            py,
            &mut table,
            keys,
            width / 4,
            |i| read(i * 4),
            |i| values[i],
            task.as_deref(),
        )
    }
}

impl Policy {
    // Both the PyTorch buffer and native CoreML heads share the same legal softmax.
    pub(crate) fn pack(
        &self,
        py: Python<'_>,
        table: &mut Predictions,
        keys: Vec<Position>,
        width: usize,
        read: impl Fn(usize) -> f32,
        value: impl Fn(usize) -> f64,
        task: Option<&crate::workers::LeafBatch>,
    ) -> PyResult<()> {
        let mut ready = if let Some(batch) = task {
            Some(batch.take(py)?.into_iter().flatten())
        } else {
            None
        };
        for (i, key) in keys.into_iter().enumerate() {
            let legal = match &mut ready {
                Some(it) => it.next().flatten(),
                None => build(key).map(|b| generate(&b, key.10)),
            }
            .ok_or_else(|| PyValueError::new_err("Invalid native policy position"))?;
            let mut peak = f64::NEG_INFINITY;
            let mut moves: Vec<_> = legal
                .into_iter()
                .map(|mv| {
                    let j = self.mapping[index(mv)];
                    let mut v = f64::NEG_INFINITY;
                    if j < width {
                        let offset = i * width + j;
                        let raw = read(offset);
                        if raw.is_finite() {
                            v = raw as f64;
                        }
                    }
                    peak = peak.max(v);
                    (mv, v)
                })
                .collect();
            peak = self.extend(key, width, &mut moves, peak)?;
            if peak.is_finite() {
                let mut sum = 0.;
                for (_, p) in &mut moves {
                    *p = (*p - peak).exp();
                    sum += *p;
                }
                for (_, p) in &mut moves {
                    *p = (*p / sum) as f32 as f64;
                }
            } else if !moves.is_empty() {
                let uniform = 1. / moves.len() as f64;
                for (_, p) in &mut moves {
                    *p = uniform;
                }
            }
            table.put(
                key,
                Py::new(
                    py,
                    Packed {
                        moves,
                        value: value(i),
                    },
                )?
                .into_any(),
            );
        }
        Ok(())
    }
}
